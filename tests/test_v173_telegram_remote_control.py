"""Офлайн-тесты v1.7.3 pass 2: пульт boCut Studio в Telegram-боте."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import config as bot_config  # noqa: E402
from bot import handlers as bot_handlers  # noqa: E402
from bot import keyboards as kb  # noqa: E402
from bot.middlewares import AccessMiddleware  # noqa: E402
from bot.studio_client import (  # noqa: E402
    STUDIO_UNAVAILABLE_MESSAGE,
    StudioApiUnavailable,
    StudioClient,
)
from studio.server import app as studio_app  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402


def _make_bot():
    bot = mock.MagicMock()
    bot.edit_message_text = mock.AsyncMock()
    bot.send_message = mock.AsyncMock(return_value=SimpleNamespace(message_id=901))
    bot.send_document = mock.AsyncMock(return_value=SimpleNamespace(message_id=902))
    bot.send_video = mock.AsyncMock(return_value=SimpleNamespace(message_id=903))
    return bot


def _make_message(text: str, user_id: int = 111, chat_id: int = 555):
    bot = _make_bot()
    msg = SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=chat_id),
        bot=bot,
        message_id=500,
        edit_text=mock.AsyncMock(),
        answer=mock.AsyncMock(return_value=SimpleNamespace(message_id=500)),
    )
    return msg, bot


def _make_callback(data: str, user_id: int = 111, chat_id: int = 555, message_id: int = 500):
    bot = _make_bot()
    msg = SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        message_id=message_id,
        edit_text=mock.AsyncMock(),
        answer=mock.AsyncMock(return_value=SimpleNamespace(message_id=902)),
    )
    cb = SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=msg,
        bot=bot,
        answer=mock.AsyncMock(),
    )
    return cb, msg, bot


class FakeStudio:
    configured = True

    def __init__(self, tmp: Path):
        self.tmp = tmp
        clip1 = tmp / "clip1.mp4"
        clip2 = tmp / "clip2.mp4"
        clip1.write_bytes(b"FAKE_MP4_1" * 32)
        clip2.write_bytes(b"FAKE_MP4_2" * 32)
        self.presets = [
            {
                "id": "p_game",
                "name": "Игровой",
                "config": {"crop_mode": "split", "sub_style": "Караоке", "hook_enabled": True},
            },
            {
                "id": "p_podcast",
                "name": "Подкаст",
                "config": {"crop_mode": "blur", "sub_style": "Фразы", "hook_enabled": False},
            },
        ]
        self.assets = {
            "default_config": {
                "source_mode": "video",
                "mode": "local",
                "search_engine": "smart",
                "crop_mode": "blur",
                "sub_style": "Караоке",
                "ai_count": 5,
                "sub_outline_enabled": True,
                "sub_highlight_enabled": True,
            }
        }
        self.projects = [
            {
                "id": "proj1",
                "title": "Стрим века",
                "status": "ready",
                "stage": "Готово",
                "progress": 1.0,
                "clip_count": 2,
                "ready_count": 2,
                "created_at": "2026-12-16T10:00:00+00:00",
                "source_url_or_path": "https://youtu.be/demo",
            },
            {
                "id": "proj2",
                "title": "Рендер сейчас",
                "status": "rendering",
                "stage": "Рендер клипов 50%",
                "progress": 0.5,
                "clip_count": 3,
                "created_at": "2026-12-16T11:00:00+00:00",
            },
        ]
        self.clips = [
            {
                "id": "clip1",
                "project_id": "proj1",
                "index_num": 0,
                "title": "Первый хайлайт",
                "hook_text": "Хук 1",
                "duration_sec": 15.0,
                "start_sec": 0.0,
                "end_sec": 15.0,
                "status": "ready",
                "mp4_path": str(clip1),
            },
            {
                "id": "clip2",
                "project_id": "proj1",
                "index_num": 1,
                "title": "Второй хайлайт",
                "hook_text": "Хук 2",
                "duration_sec": 22.0,
                "start_sec": 20.0,
                "end_sec": 42.0,
                "status": "ready",
                "mp4_path": str(clip2),
            },
        ]
        self.calls: list[tuple] = []
        self.created_payloads: list[dict] = []
        self.batch_status = {
            "status": "running",
            "stage": "Перерендер клипа 1 из 2",
            "done": 0,
            "total": 2,
            "progress": 0.0,
        }
        self.project_status_seq: list[dict] | None = None

    async def health(self):
        self.calls.append(("health",))
        return {
            "ok": True,
            "app_version": "1.7.2",
            "free_storage_gb": 123.4,
            "ffmpeg_ok": True,
            "nvenc": False,
        }

    async def list_presets(self):
        self.calls.append(("list_presets",))
        return {"presets": self.presets}

    async def list_assets(self):
        self.calls.append(("list_assets",))
        return self.assets

    async def get_projects_state(self):
        self.calls.append(("get_projects_state",))
        return {
            "projects": self.projects,
            "queue_total": 1,
            "queued_jobs": [{"id": "proj3"}],
            "blocking_job": {"id": "proj2", "title": "Рендер сейчас", "progress": 0.5},
        }

    async def create_project(self, source, config=None, title=None):
        payload = {"source": source, "config": config or {}, "title": title}
        self.calls.append(("create_project", payload))
        self.created_payloads.append(payload)
        proj = {
            "id": "newproj",
            "title": title or "Новая нарезка",
            "status": "queued",
            "stage": "В очереди",
            "progress": 0.0,
            "clip_count": 0,
            "created_at": "2026-12-16T12:00:00+00:00",
        }
        self.projects.insert(0, proj)
        return {"project": proj, "clips": []}

    async def get_project(self, project_id):
        self.calls.append(("get_project", project_id))
        if self.project_status_seq:
            proj = dict(self.projects[0] if self.projects else {"id": project_id, "title": "Задача"})
            proj.update(self.project_status_seq.pop(0))
            clips = self.clips if str(proj.get("status")) == "ready" else []
            return {"project": proj, "clips": clips}
        proj = next((p for p in self.projects if str(p.get("id")) == str(project_id)), None)
        if proj is None:
            return {}
        clips = self.clips if str(project_id) == "proj1" else []
        return {"project": dict(proj), "clips": clips}

    async def cancel_project(self, project_id):
        self.calls.append(("cancel_project", project_id))
        for p in self.projects:
            if str(p.get("id")) == str(project_id):
                p["status"] = "cancelled"
                p["stage"] = "Отменено"
        return {"cancelled": True}

    async def delete_project(self, project_id):
        self.calls.append(("delete_project", project_id))
        self.projects = [p for p in self.projects if str(p.get("id")) != str(project_id)]
        return {"deleted": True}

    async def randomize_styles(self, project_id, rerender=True):
        self.calls.append(("randomize_styles", project_id, rerender))
        return {
            "ok": True,
            "updated": len(self.clips),
            "rerender": bool(rerender),
            "batch": dict(self.batch_status),
        }

    async def get_batch_rerender_status(self, project_id):
        self.calls.append(("get_batch_rerender_status", project_id))
        return {"batch": dict(self.batch_status)}

    async def cancel_batch_rerender(self, project_id):
        self.calls.append(("cancel_batch_rerender", project_id))
        self.batch_status["status"] = "cancelled"
        return {"ok": True, "cancelled": True}


class FakeDownStudio:
    configured = True

    async def health(self):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def list_presets(self):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def list_assets(self):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def get_projects_state(self):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def create_project(self, *args, **kwargs):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def get_project(self, *args, **kwargs):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def cancel_project(self, *args, **kwargs):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def randomize_styles(self, *args, **kwargs):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def delete_project(self, *args, **kwargs):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)


class TestV173BotEnvInjection(unittest.TestCase):
    def test_start_bot_passes_studio_url_and_token_to_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            app = studio_app.create_app(
                db=db,
                web_dist=root / "no_dist",
                api_token="studio-token-173",
                server_port=8765,
            )
            client = TestClient(app, headers={"X-API-Token": "studio-token-173"})
            captured: dict = {}
            fake_proc = SimpleNamespace(
                pid=4242,
                poll=lambda: None,
                terminate=lambda: None,
                wait=lambda timeout=None: 0,
                kill=lambda: None,
            )

            def fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return fake_proc

            with (
                mock.patch.dict(
                    os.environ,
                    {"TG_BOT_TOKEN": "123:token", "TG_ALLOWED_USER_IDS": "111"},
                ),
                mock.patch.object(
                    studio_app.subprocess, "Popen", side_effect=fake_popen
                ),
                mock.patch(
                    "utils.env_file.load_env_map",
                    return_value={},
                ),
                mock.patch.object(
                    studio_app.runtime, "logs_dir", return_value=root / "logs"
                ),
            ):
                resp = client.post("/api/bot/start")
                try:
                    self.assertEqual(resp.status_code, 200, resp.text)
                    env = captured["kwargs"]["env"]
                    self.assertEqual(env["BOCUT_STUDIO_URL"], "http://127.0.0.1:8765")
                    self.assertEqual(env["BOCUT_STUDIO_TOKEN"], "studio-token-173")
                    self.assertEqual(env["TG_BOT_TOKEN"], "123:token")
                finally:
                    if app.state.bot_proc is not None:
                        client.post("/api/bot/stop")


class TestV173StudioClient(unittest.TestCase):
    def test_client_headers_crud_and_unavailable(self) -> None:
        seen: list[tuple[str, str, str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = {}
            if request.content:
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except ValueError:
                    body = {}
            seen.append(
                (
                    request.method,
                    request.url.path,
                    request.headers.get("X-API-Token", ""),
                    body,
                )
            )
            if request.url.path == "/api/health":
                return httpx.Response(200, json={"ok": True, "app_version": "1.7.2"})
            if request.url.path == "/api/projects" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={"projects": [{"id": "p1"}], "queue_total": 2},
                )
            if request.url.path == "/api/projects" and request.method == "POST":
                return httpx.Response(200, json={"project": {"id": "new1"}})
            if request.url.path == "/api/presets":
                return httpx.Response(200, json={"presets": [{"id": "pr1", "name": "Игровой"}]})
            if request.url.path == "/api/projects/p1/cancel":
                return httpx.Response(200, json={"cancelled": True})
            if request.url.path == "/api/projects/p1/randomize-styles":
                return httpx.Response(200, json={"ok": True, "updated": 2, "rerender": True})
            if request.url.path == "/api/projects/p1" and request.method == "DELETE":
                return httpx.Response(200, json={"deleted": True})
            return httpx.Response(404, json={"detail": "not found"})

        transport = httpx.MockTransport(handler)
        client = StudioClient(
            base_url="http://studio.local:8765/",
            token="secret-173",
            transport=transport,
        )

        async def scenario():
            health = await client.get_status()
            projects = await client.list_projects()
            presets = await client.list_presets()
            created = await client.create_project(
                "https://youtu.be/demo", {"ai_count": 5}, title="Тест"
            )
            cancelled = await client.cancel_project("p1")
            randomized = await client.randomize_styles("p1", rerender=True)
            deleted = await client.delete_project("p1")
            return health, projects, presets, created, cancelled, randomized, deleted

        health, projects, presets, created, cancelled, randomized, deleted = asyncio.run(scenario())
        self.assertEqual(health["app_version"], "1.7.2")
        self.assertEqual(projects[0]["id"], "p1")
        self.assertEqual(projects["queue_total"], 2)
        self.assertEqual(presets[0]["name"], "Игровой")
        self.assertEqual(created["project"]["id"], "new1")
        self.assertTrue(cancelled["cancelled"])
        self.assertTrue(randomized["rerender"])
        self.assertTrue(deleted["deleted"])
        self.assertTrue(all(token == "secret-173" for _m, _p, token, _b in seen))
        methods_paths = [(m, p) for m, p, _t, _b in seen]
        self.assertIn(("GET", "/api/health"), methods_paths)
        self.assertIn(("POST", "/api/projects"), methods_paths)
        self.assertIn(("POST", "/api/projects/p1/randomize-styles"), methods_paths)
        post_create = next(b for m, p, _t, b in seen if m == "POST" and p == "/api/projects")
        self.assertEqual(post_create["source"], "https://youtu.be/demo")
        self.assertEqual(post_create["title"], "Тест")
        rand_call = next(
            b for m, p, _t, b in seen
            if m == "POST" and p == "/api/projects/p1/randomize-styles"
        )
        self.assertEqual(rand_call, {"rerender": True})

        missing = StudioClient(base_url="", token="")
        with self.assertRaises(StudioApiUnavailable) as ctx:
            asyncio.run(missing.health())
        self.assertIn("Studio API недоступен", str(ctx.exception))


class TestV173TimeRangeParsing(unittest.TestCase):
    def test_parse_valid_and_invalid_ranges(self) -> None:
        parse = bot_handlers.parse_time_range
        self.assertEqual(parse("01:00:00-02:00:00"), ("01:00:00", "02:00:00"))
        self.assertEqual(parse("10:00-20:00"), ("00:10:00", "00:20:00"))
        self.assertEqual(parse(" 01:00:00 - 01:05:00 "), ("01:00:00", "01:05:00"))
        for bad in ("просто текст", "10:00", "20:00-10:00", "01:00:00-01:00:02"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse(bad)


class TestV173RemoteControl(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.settings_path = self.tmp / "bot_last_settings.json"
        self._path_patch = mock.patch.object(bot_config, "LAST_SETTINGS_PATH", self.settings_path)
        self._path_patch.start()
        self.studio = FakeStudio(self.tmp)
        self.bot_cfg = SimpleNamespace(max_upload_mb=48, auto_clean=True, banners_dir=self.tmp)
        self.sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", nvenc=False)
        bot_handlers.REMOTE_DRAFTS.clear()

    def tearDown(self) -> None:
        bot_handlers.REMOTE_DRAFTS.clear()
        for task in list(bot_handlers._REMOTE_TRACK_TASKS.values()):
            task.cancel()
        bot_handlers._REMOTE_TRACK_TASKS.clear()
        self._path_patch.stop()
        self._tmp.cleanup()

    def test_main_menu_and_hint_and_tips(self) -> None:
        from bot import main as bot_main

        menu = kb.main_menu_keyboard()
        labels = {b.text for row in menu.keyboard for b in row}
        self.assertTrue(
            {"➕ Новая нарезка", "📋 Проекты и очередь", "⚙️ Настройки", "📊 Статус", "❓ Памятка"}
            <= labels
        )
        msg, _bot = _make_message("/start")
        asyncio.run(
            bot_handlers.cmd_start(
                msg, worker=None, sysinfo=self.sysinfo, studio=self.studio
            )
        )
        text = msg.answer.await_args.args[0]
        self.assertIn("пульт управления нарезкой", text)
        self.assertIn("ПК и boCut Studio должны быть включены", text)
        self.assertIn("VPN", text)
        self.assertIn("файлом (документом)", text)
        self.assertIn("отправьте ссылку", text.lower())
        self.assertIsNotNone(msg.answer.await_args.kwargs.get("reply_markup"))

        tips_msg, _ = _make_message("/tips")
        asyncio.run(bot_handlers.cmd_tips(tips_msg))
        tips_text = tips_msg.answer.await_args.args[0]
        self.assertIn("Памятка", tips_text)
        self.assertIn("ПК и boCut Studio должны быть включены", tips_text)
        self.assertIn("Проверьте VPN на компьютере", tips_text)
        self.assertIn("выберите пресет и режим кадра", tips_text)
        self.assertIn("файлом (документом)", tips_text)

        hint_msg, _ = _make_message("➕ Новая нарезка")
        asyncio.run(bot_handlers.cmd_new_cut_hint(hint_msg))
        hint_text = hint_msg.answer.await_args.args[0]
        self.assertIn("отправьте ссылку", hint_text.lower())
        self.assertIn("YouTube", hint_text)

        fake_bot = mock.MagicMock()
        fake_bot.set_my_description = mock.AsyncMock()
        fake_bot.set_my_short_description = mock.AsyncMock()
        asyncio.run(bot_main.set_bot_descriptions(fake_bot))
        long_desc = fake_bot.set_my_description.await_args.kwargs["description"]
        short_desc = fake_bot.set_my_short_description.await_args.kwargs["short_description"]
        self.assertIn("boCut Studio", long_desc)
        self.assertIn("VPN", long_desc)
        self.assertIn("файлом", long_desc)
        self.assertIn("компьютер и программа boCut Studio должны быть включены", long_desc)
        self.assertLessEqual(len(short_desc), 120)
        self.assertIn("boCut Studio", short_desc)

        broken_bot = mock.MagicMock()
        broken_bot.set_my_description = mock.AsyncMock(side_effect=RuntimeError("network down"))
        broken_bot.set_my_short_description = mock.AsyncMock(side_effect=RuntimeError("rate limit"))
        asyncio.run(bot_main.set_bot_descriptions(broken_bot))
        broken_bot.set_my_description.assert_awaited_once()
        broken_bot.set_my_short_description.assert_awaited_once()

    def test_draft_card_drilldown_preset_crop_count_toggles_and_launch(self) -> None:
        msg, bot = _make_message("https://youtu.be/demo123")
        asyncio.run(
            bot_handlers.on_url(
                msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
        )
        self.assertTrue(msg.answer.await_count >= 1)
        self.assertIn("⏳ Открываю карточку нарезки...", msg.answer.await_args_list[0].args[0])
        card_text = bot.edit_message_text.await_args.args[0]
        self.assertIn("Черновик нарезки", card_text)
        self.assertIn("https://youtu.be/demo123", card_text)
        self.assertIn("Пресет", card_text)
        self.assertIn("Режим кадра", card_text)
        keyboard = bot.edit_message_text.await_args.kwargs["reply_markup"]
        callbacks = {
            btn.callback_data for row in keyboard.inline_keyboard for btn in row
        }
        self.assertIn("rcard:presets", callbacks)
        self.assertIn("rcard:crops", callbacks)
        self.assertIn("rcard:counts", callbacks)
        self.assertIn("rcard:range", callbacks)
        self.assertIn("rcard:range_reset", callbacks)
        self.assertIn("rcard:t:subs_enabled", callbacks)
        self.assertIn("rcard:t:hook_enabled", callbacks)
        self.assertIn("rcard:t:ai_search", callbacks)
        self.assertIn("rcard:t:randomize_style_per_clip", callbacks)
        self.assertIn("rcard:go", callbacks)

        async def scenario():
            # Пресеты: drill-down списком и возврат в карточку после выбора
            cb_presets, _m, bot_presets = _make_callback("rcard:presets")
            await bot_handlers.on_callback(
                cb_presets, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            presets_text = bot_presets.edit_message_text.await_args.args[0]
            self.assertIn("Выбор пресета", presets_text)
            self.assertIn("Игровой", presets_text)
            self.assertIn("Подкаст", presets_text)
            kb_presets = bot_presets.edit_message_text.await_args.kwargs["reply_markup"]
            preset_cbs = {b.callback_data for row in kb_presets.inline_keyboard for b in row}
            self.assertIn("rcard:psel:0", preset_cbs)
            self.assertIn("rcard:psel:1", preset_cbs)
            self.assertIn("rcard:back", preset_cbs)

            cb_psel, _m, bot_psel = _make_callback("rcard:psel:0")
            await bot_handlers.on_callback(
                cb_psel, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Черновик нарезки", bot_psel.edit_message_text.await_args.args[0])
            self.assertIn("Игровой", bot_psel.edit_message_text.await_args.args[0])

            # Режим кадра: экран со всеми 6 описаниями и возврат в карточку
            cb_crops, _m, bot_crops = _make_callback("rcard:crops")
            await bot_handlers.on_callback(
                cb_crops, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            crops_text = bot_crops.edit_message_text.await_args.args[0]
            for phrase in (
                "Игра + вебка", "Вебка + залипалка", "Вебка на размытом фоне",
                "Центр 9:16", "16:9 на размытом фоне", "Только залипалка",
            ):
                self.assertIn(phrase, crops_text)
            kb_crops = bot_crops.edit_message_text.await_args.kwargs["reply_markup"]
            crop_cbs = {b.callback_data for row in kb_crops.inline_keyboard for b in row}
            self.assertIn("rcard:csel:webcam_retention", crop_cbs)
            self.assertIn("rcard:back", crop_cbs)

            cb_csel, _m, bot_csel = _make_callback("rcard:csel:webcam_retention")
            await bot_handlers.on_callback(
                cb_csel, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Вебка + залипалка", bot_csel.edit_message_text.await_args.args[0])

            # Количество клипов: отдельный экран выбора
            cb_counts, _m, bot_counts = _make_callback("rcard:counts")
            await bot_handlers.on_callback(
                cb_counts, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            counts_text = bot_counts.edit_message_text.await_args.args[0]
            self.assertIn("Сколько клипов", counts_text)
            kb_counts = bot_counts.edit_message_text.await_args.kwargs["reply_markup"]
            count_cbs = {b.callback_data for row in kb_counts.inline_keyboard for b in row}
            for n in (5, 10, 15, 20, 30):
                self.assertIn(f"rcard:cset:{n}", count_cbs)
            self.assertIn("rcard:back", count_cbs)

            cb_cset, _m, bot_cset = _make_callback("rcard:cset:15")
            await bot_handlers.on_callback(
                cb_cset, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Клипов: 15", bot_cset.edit_message_text.await_args.args[0])

            cb_style, _m, _b = _make_callback("rcard:t:randomize_style_per_clip")
            await bot_handlers.on_callback(
                cb_style, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_ai, _m, _b = _make_callback("rcard:t:ai_search")
            await bot_handlers.on_callback(
                cb_ai, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_hook, _m, _b = _make_callback("rcard:t:hook_enabled")
            await bot_handlers.on_callback(
                cb_hook, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_range, _m, _b = _make_callback("rcard:range")
            await bot_handlers.on_callback(
                cb_range, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            range_msg, _ = _make_message("10:00-20:00")
            await bot_handlers.on_plain_text(range_msg, worker=None, studio=self.studio)
            bad_msg, _ = _make_message("неверный диапазон")
            await bot_handlers.on_plain_text(bad_msg, worker=None, studio=self.studio)

        asyncio.run(scenario())
        draft = bot_handlers.REMOTE_DRAFTS[111]
        self.assertEqual(draft.preset_id, "p_game")
        self.assertEqual(draft.preset_name, "Игровой")
        # Пресет p_game: crop=split, hook=true; затем выбран webcam_retention и hook -> false.
        self.assertEqual(draft.crop_mode, "webcam_retention")
        self.assertEqual(draft.ai_count, 15)
        self.assertTrue(draft.randomize_style_per_clip)
        self.assertTrue(draft.ai_search)
        self.assertFalse(draft.hook_enabled)
        self.assertEqual(draft.range_start, "00:10:00")
        self.assertEqual(draft.range_end, "00:20:00")
        self.assertFalse(draft.awaiting_range)

        spawned: list = []

        def fake_spawn(key, coro):
            spawned.append((key, coro))
            coro.close()

        async def launch():
            with mock.patch.object(bot_handlers, "_spawn_remote_tracker", side_effect=fake_spawn):
                cb_go, _m, bot = _make_callback("rcard:go")
                await bot_handlers.on_callback(
                    cb_go, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
                )
                return cb_go, bot

        cb_go, launch_bot = asyncio.run(launch())
        cb_go.answer.assert_awaited()
        self.assertEqual(len(self.studio.created_payloads), 1)
        payload = self.studio.created_payloads[0]
        self.assertEqual(payload["source"], "https://youtu.be/demo123")
        cfg = payload["config"]
        self.assertEqual(cfg["ai_count"], 15)
        self.assertEqual(cfg["crop_mode"], "webcam_retention")
        self.assertEqual(cfg["range_start"], "00:10:00")
        self.assertEqual(cfg["range_end"], "00:20:00")
        self.assertEqual(cfg["search_engine"], "ai")
        self.assertFalse(cfg["hook_enabled"])
        self.assertTrue(cfg["randomize_style_per_clip"])
        self.assertEqual(cfg["retention_preset"], "ring_escape")
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][0][0], "job")
        launch_bot.send_message.assert_awaited()
        self.assertNotIn(111, bot_handlers.REMOTE_DRAFTS)

    def test_cancel_project_callback(self) -> None:
        cb, _msg, _bot = _make_callback("rjob:cancel:proj2")
        asyncio.run(
            bot_handlers.on_callback(
                cb, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
        )
        cb.answer.assert_awaited()
        self.assertIn(("cancel_project", "proj2"), self.studio.calls)

    def test_project_list_card_clips_send_randomize_and_delete(self) -> None:
        msg, _bot = _make_message("/projects")
        asyncio.run(bot_handlers.cmd_projects(msg, studio=self.studio, worker=None))
        projects_text = msg.answer.await_args.args[0]
        self.assertIn("Проекты и очередь", projects_text)
        self.assertIn("Активная задача: Рендер сейчас", projects_text)
        self.assertIn("В очереди: 1", projects_text)
        self.assertIn("Стрим века", projects_text)

        sent_messages: list[str] = []

        async def scenario():
            cb_open, _m, bot_open = _make_callback("rproj:open:proj1:0")
            await bot_handlers.on_callback(
                cb_open, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            opened = bot_open.edit_message_text.await_args.args[0]
            self.assertIn("Стрим века", opened)
            self.assertIn("Клипов: 2", opened)
            kb_open = bot_open.edit_message_text.await_args.kwargs["reply_markup"]
            open_cbs = {b.callback_data for row in kb_open.inline_keyboard for b in row}
            self.assertIn("rsendall:proj1", open_cbs)
            self.assertIn("rclips:proj1:0", open_cbs)
            self.assertIn("rrand:proj1", open_cbs)
            self.assertIn("rdel:proj1:0", open_cbs)

            cb_clips, _m, bot_clips = _make_callback("rclips:proj1:0")
            await bot_handlers.on_callback(
                cb_clips, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            clips_text = bot_clips.edit_message_text.await_args.args[0]
            self.assertIn("#1", clips_text)
            self.assertIn("15 с", clips_text)
            self.assertIn("Первый хайлайт", clips_text)
            self.assertIn("Второй хайлайт", clips_text)
            kb_clips = bot_clips.edit_message_text.await_args.kwargs["reply_markup"]
            clip_cbs = {b.callback_data for row in kb_clips.inline_keyboard for b in row}
            self.assertIn("rclip:proj1:0", clip_cbs)
            self.assertIn("rclip:proj1:1", clip_cbs)

            cb_clip, _m, bot_clip = _make_callback("rclip:proj1:0")
            await bot_handlers.on_callback(
                cb_clip, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertEqual(bot_clip.send_document.await_count, 1)
            clip_kwargs = bot_clip.send_document.await_args.kwargs
            self.assertIn("Клип #1", clip_kwargs["caption"])
            self.assertIn("document", clip_kwargs)
            self.assertNotIn("supports_streaming", clip_kwargs)

            cb_all, _m, bot_all = _make_callback("rsendall:proj1")
            await bot_handlers.on_callback(
                cb_all, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertEqual(bot_all.send_document.await_count, 2)
            self.assertEqual(bot_all.send_video.await_count, 0)
            bot_all.send_message.assert_awaited()
            sent_messages.append(bot_all.send_message.await_args.args[1])
            self.assertIn("Отправлено клипов: 2/2", sent_messages[-1])

            cb_rand, _m, bot_rand = _make_callback("rrand:proj1")
            await bot_handlers.on_callback(
                cb_rand, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn(("randomize_styles", "proj1", True), self.studio.calls)
            rand_text = bot_rand.send_message.await_args.args[1]
            self.assertIn("Случайные стили", rand_text)
            self.assertIn("перерендер", rand_text.lower())

            cb_del, _m, bot_del = _make_callback("rdel:proj1:0")
            await bot_handlers.on_callback(
                cb_del, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            kb_del = bot_del.send_message.await_args.kwargs["reply_markup"]
            del_cbs = {b.callback_data for row in kb_del.inline_keyboard for b in row}
            self.assertIn("rdelyes:proj1:0", del_cbs)
            self.assertIn("rdelno:proj1:0", del_cbs)
            self.assertNotIn(("delete_project", "proj1"), self.studio.calls)

            cb_no, _m, _bot = _make_callback("rdelno:proj1:0")
            await bot_handlers.on_callback(
                cb_no, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertNotIn(("delete_project", "proj1"), self.studio.calls)

            cb_yes, _m, bot_yes = _make_callback("rdelyes:proj1:0")
            await bot_handlers.on_callback(
                cb_yes, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn(("delete_project", "proj1"), self.studio.calls)
            self.assertTrue(bot_yes.send_message.await_count >= 1)

        asyncio.run(scenario())

    def test_settings_show_drilldown_toggles_preset_and_crop(self) -> None:
        msg, _bot = _make_message("/settings")
        asyncio.run(bot_handlers.cmd_settings(msg, studio=self.studio))
        text = msg.answer.await_args.args[0]
        self.assertIn("Настройки пульта Studio", text)
        self.assertIn("Пресет по умолчанию", text)
        self.assertIn("Режим кадра по умолчанию", text)
        self.assertIn("Субтитры", text)
        self.assertIn("Обводка субтитров", text)
        self.assertIn("Подсветка слова", text)
        self.assertIn("Хуки", text)
        self.assertIn("ИИ-отбор", text)
        self.assertIn("Разный стиль на клип", text)
        self.assertIn("Случайный старт залипалки", text)
        self.assertIn("Автоотправка клипов в чат", text)
        settings_kb = msg.answer.await_args.kwargs["reply_markup"]
        main_cbs = {b.callback_data for row in settings_kb.inline_keyboard for b in row}
        self.assertIn("rset:presets", main_cbs)
        self.assertIn("rset:crops", main_cbs)
        self.assertNotIn("rset:preset:0", main_cbs)

        async def scenario():
            cb_toggle, _m, bot_toggle = _make_callback("rset:t:randomize_style_per_clip")
            await bot_handlers.on_callback(
                cb_toggle, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["randomize_style_per_clip"])
            self.assertIn("Разный стиль на клип", bot_toggle.edit_message_text.await_args.args[0])

            # Drill-down списка пресетов из настроек
            cb_presets, _m, bot_presets = _make_callback("rset:presets")
            await bot_handlers.on_callback(
                cb_presets, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            presets_text = bot_presets.edit_message_text.await_args.args[0]
            self.assertIn("Пресет по умолчанию", presets_text)
            self.assertIn("Игровой", presets_text)
            self.assertIn("Подкаст", presets_text)
            kb_presets = bot_presets.edit_message_text.await_args.kwargs["reply_markup"]
            preset_cbs = {b.callback_data for row in kb_presets.inline_keyboard for b in row}
            self.assertIn("rset:psel:1", preset_cbs)
            self.assertIn("rset:back", preset_cbs)

            cb_psel, _m, bot_psel = _make_callback("rset:psel:1")
            await bot_handlers.on_callback(
                cb_psel, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["preset_id"], "p_podcast")
            self.assertEqual(saved["preset_name"], "Подкаст")
            self.assertIn("Настройки пульта Studio", bot_psel.edit_message_text.await_args.args[0])
            self.assertIn("Подкаст", bot_psel.edit_message_text.await_args.args[0])

            # Drill-down выбора режима кадра по умолчанию
            cb_crops, _m, bot_crops = _make_callback("rset:crops")
            await bot_handlers.on_callback(
                cb_crops, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            crops_text = bot_crops.edit_message_text.await_args.args[0]
            self.assertIn("Режим кадра по умолчанию", crops_text)
            self.assertIn("Игра + вебка", crops_text)
            self.assertIn("Только залипалка", crops_text)
            kb_crops = bot_crops.edit_message_text.await_args.kwargs["reply_markup"]
            crop_cbs = {b.callback_data for row in kb_crops.inline_keyboard for b in row}
            self.assertIn("rset:csel:split", crop_cbs)
            self.assertIn("rset:back", crop_cbs)

            cb_csel, _m, bot_csel = _make_callback("rset:csel:split")
            await bot_handlers.on_callback(
                cb_csel, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["remote_crop_mode"], "split")
            self.assertIn("Игра + вебка", bot_csel.edit_message_text.await_args.args[0])

        asyncio.run(scenario())

    def test_status_online_and_graceful_unavailable(self) -> None:
        msg, _bot = _make_message("/status")
        asyncio.run(
            bot_handlers.cmd_status(
                msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
        )
        text = msg.answer.await_args.args[0]
        self.assertIn("Версия: 1.7.2", text)
        self.assertIn("Studio API: online", text)
        self.assertIn("Активная задача: Рендер сейчас", text)
        self.assertIn("В очереди: 1", text)
        self.assertIn("Всего проектов: 2", text)
        self.assertIn("123.4 ГБ", text)

        down = FakeDownStudio()
        msg2, _ = _make_message("/status")
        asyncio.run(
            bot_handlers.cmd_status(
                msg2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
        )
        down_text = msg2.answer.await_args.args[0]
        self.assertIn("Studio API: offline", down_text)
        self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, down_text)

        url_msg, url_bot = _make_message("https://youtu.be/down")
        asyncio.run(
            bot_handlers.on_url(
                url_msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
        )
        self.assertIn("⏳ Открываю карточку нарезки...", url_msg.answer.await_args.args[0])
        self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, url_bot.edit_message_text.await_args.args[0])

        proj_msg, _ = _make_message("/projects")
        asyncio.run(bot_handlers.cmd_projects(proj_msg, studio=down, worker=None))
        self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, proj_msg.answer.await_args.args[0])

        cb, _m, _bot = _make_callback("rproj:open:proj1:0")
        asyncio.run(
            bot_handlers.on_callback(
                cb, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
        )
        answered = " ".join(str(a) for a in cb.answer.await_args.args if a is not None)
        self.assertIn("Studio API недоступен", answered)

    def test_tracking_progress_cancel_and_auto_send(self) -> None:
        async def scenario():
            msg, bot = _make_message("tracking")
            self.studio.project_status_seq = [
                {"status": "queued", "stage": "В очереди", "progress": 0.0},
                {"status": "rendering", "stage": "Рендер клипов", "progress": 0.5},
                {"status": "ready", "stage": "Готово", "progress": 1.0},
            ]
            await bot_handlers.track_remote_project(
                bot,
                self.studio,
                555,
                "proj1",
                msg.message_id,
                bot_cfg=self.bot_cfg,
                sysinfo=self.sysinfo,
                auto_send=True,
                poll_interval=0.0,
            )
            self.assertGreaterEqual(bot.edit_message_text.await_count, 2)
            self.assertGreaterEqual(bot.send_document.await_count, 2)
            self.assertEqual(bot.send_video.await_count, 0)
            bot.send_message.assert_awaited()

            # Отмена активного проекта
            cb, _m, bot_cb = _make_callback("rproj:cancel:proj2")
            await bot_handlers.on_callback(
                cb, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn(("cancel_project", "proj2"), self.studio.calls)

            # Прогресс пакетного перерендера
            self.studio.batch_status = {"status": "running", "stage": "1 из 2", "done": 0, "total": 2}
            batch_msg, batch_bot = _make_message("batch")
            stop_task = asyncio.create_task(
                bot_handlers.track_remote_batch(
                    batch_bot, self.studio, 555, "proj1", batch_msg.message_id, poll_interval=0.0
                )
            )
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.studio.batch_status = {"status": "done", "stage": "Готово", "done": 2, "total": 2}
            await asyncio.wait_for(stop_task, timeout=2.0)
            edited_texts = [
                str(call.args[0]) if call.args else ""
                for call in batch_bot.edit_message_text.await_args_list
            ]
            self.assertTrue(any("Перерендер завершён" in t for t in edited_texts), edited_texts)

        asyncio.run(scenario())


class TestV173AccessMiddleware(unittest.TestCase):
    def test_blocks_stranger_for_new_commands_and_callbacks(self) -> None:
        mw = AccessMiddleware({111})
        calls: list[str] = []

        async def handler(event, data):
            calls.append(data["event_from_user"].id)
            return "ok"

        async def scenario():
            allowed_msg = await mw(
                handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=111)}
            )
            blocked_msg = await mw(
                handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=999)}
            )
            blocked_cb = await mw(
                handler, SimpleNamespace(), {"event_from_user": SimpleNamespace(id=999)}
            )
            no_user = await mw(handler, SimpleNamespace(), {})
            return allowed_msg, blocked_msg, blocked_cb, no_user

        allowed, blocked, blocked_cb, no_user = asyncio.run(scenario())
        self.assertEqual(allowed, "ok")
        self.assertIsNone(blocked)
        self.assertIsNone(blocked_cb)
        self.assertIsNone(no_user)
        self.assertEqual(calls, [111])


if __name__ == "__main__":
    unittest.main(verbosity=2)
