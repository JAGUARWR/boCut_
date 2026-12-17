"""Офлайн-тесты хотфикса v1.7.5: надёжная обработка ссылок Telegram-ботом."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import config as bot_config  # noqa: E402
from bot import handlers as bot_handlers  # noqa: E402
from bot.main import handle_bot_error  # noqa: E402
from bot.studio_client import (  # noqa: E402
    STUDIO_UNAVAILABLE_MESSAGE,
    StudioClient,
)
from studio.server import app as studio_app  # noqa: E402
from studio.server import auth as server_auth  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402

TARGET_URL = "https://youtu.be/fXtEg-OEO94?si=lYBFwVtA1Pv-x3h8"


def _make_bot():
    bot = mock.MagicMock()
    bot.id = 999
    bot.username = "bocut_bot"
    bot.edit_message_text = mock.AsyncMock()
    bot.send_message = mock.AsyncMock(return_value=SimpleNamespace(message_id=902))
    bot.send_document = mock.AsyncMock(return_value=SimpleNamespace(message_id=903))
    bot.send_video = mock.AsyncMock(return_value=SimpleNamespace(message_id=904))
    return bot


def _make_message(text: str, events: list | None = None, user_id: int = 111, chat_id: int = 555):
    bot = _make_bot()
    if events is None:
        events = []
    msg = SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=chat_id),
        bot=bot,
        message_id=500,
        edit_text=mock.AsyncMock(),
    )

    async def answer(body, **kwargs):
        events.append(("message.answer", body))
        return SimpleNamespace(message_id=501)

    bot.send_message.side_effect = lambda *a, **k: _async_return(SimpleNamespace(message_id=902))
    msg.answer = mock.AsyncMock(side_effect=answer)
    return msg, bot, events


async def _async_return(value):
    return value


def _make_callback(data: str, user_id: int = 111, chat_id: int = 555, message_id: int = 500, events=None):
    bot = _make_bot()
    msg = SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        message_id=message_id,
        edit_text=mock.AsyncMock(),
        answer=mock.AsyncMock(return_value=SimpleNamespace(message_id=902)),
    )
    if events is None:
        events = []

    async def answer_cb(*args, **kwargs):
        events.append(("callback.answer", args[0] if args else ""))

    cb = SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=msg,
        bot=bot,
        answer=mock.AsyncMock(side_effect=answer_cb),
    )
    return cb, msg, bot


def _edit_calls(bot) -> list[tuple[str, object]]:
    return [
        (str(call.args[0]) if call.args else "", call.kwargs.get("reply_markup"))
        for call in bot.edit_message_text.await_args_list
    ]


def _callback_set(markup) -> set[str]:
    if markup is None:
        return set()
    return {
        str(button.callback_data)
        for row in markup.inline_keyboard
        for button in row
    }


class UrlFakeStudio:
    configured = True

    def __init__(
        self,
        *,
        fail_presets: BaseException | None = None,
        fail_assets: BaseException | None = None,
        fail_retentions: BaseException | None = None,
        delay_presets: float = 0.0,
        delay_assets: float = 0.0,
        delay_retentions: float = 0.0,
        events: list | None = None,
    ) -> None:
        self.fail_presets = fail_presets
        self.fail_assets = fail_assets
        self.fail_retentions = fail_retentions
        self.delay_presets = delay_presets
        self.delay_assets = delay_assets
        self.delay_retentions = delay_retentions
        self.events = events if events is not None else []
        self.timeouts: dict[str, float | None] = {}
        self.calls: list[tuple] = []
        self.created: list[tuple] = []

    async def list_presets(self, *, timeout: float | None = None):
        self.timeouts["presets"] = timeout
        self.calls.append(("presets", timeout))
        self.events.append(("api.presets", timeout))
        if self.delay_presets:
            await asyncio.sleep(self.delay_presets)
        if self.fail_presets is not None:
            raise self.fail_presets
        return {
            "presets": [
                {
                    "id": "p_game",
                    "name": "Игровой",
                    "config": {"crop_mode": "split", "sub_style": "Караоке"},
                },
                {
                    "id": "p_podcast",
                    "name": "Подкаст",
                    "config": {"crop_mode": "blur", "sub_style": "Фразы"},
                },
            ]
        }

    async def list_assets(self, *, timeout: float | None = None):
        self.timeouts["assets"] = timeout
        self.calls.append(("assets", timeout))
        self.events.append(("api.assets", timeout))
        if self.delay_assets:
            await asyncio.sleep(self.delay_assets)
        if self.fail_assets is not None:
            raise self.fail_assets
        return {
            "default_config": {
                "source_mode": "video",
                "mode": "local",
                "search_engine": "smart",
                "crop_mode": "webcam_retention",
                "sub_style": "Караоке",
                "ai_count": 5,
                "sub_outline_enabled": True,
                "sub_highlight_enabled": True,
            }
        }

    async def list_retentions(self, *, timeout: float | None = None):
        self.timeouts["retentions"] = timeout
        self.calls.append(("retentions", timeout))
        self.events.append(("api.retentions", timeout))
        if self.delay_retentions:
            await asyncio.sleep(self.delay_retentions)
        if self.fail_retentions is not None:
            raise self.fail_retentions
        return {"retentions": [{"name": "neon_gen.mp4", "size": 1024}]}

    async def create_project(self, source, config=None, title=None):
        self.events.append(("api.create_project", source))
        self.created.append((source, config or {}, title))
        return {
            "project": {
                "id": "proj_hotfix",
                "title": title or "Нарезка",
                "status": "queued",
            }
        }

    async def get_project(self, project_id):
        return {"project": {"id": project_id, "title": "Нарезка", "status": "ready"}, "clips": []}

    async def cancel_project(self, project_id):
        return {"cancelled": True}


class TestV175BotUrlHotfix(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.settings_path = self.tmp / "bot_last_settings.json"
        self._path_patch = mock.patch.object(bot_config, "LAST_SETTINGS_PATH", self.settings_path)
        self._path_patch.start()
        self.bot_cfg = SimpleNamespace(max_upload_mb=48, auto_clean=True, banners_dir=self.tmp)
        self.sysinfo = SimpleNamespace(
            ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", nvenc=False
        )
        bot_handlers.REMOTE_DRAFTS.clear()
        bot_handlers._REMOTE_RETENTION_CHOICES.clear()
        bot_handlers._REMOTE_TRACK_TASKS.clear()

    def tearDown(self) -> None:
        bot_handlers.REMOTE_DRAFTS.clear()
        bot_handlers._REMOTE_RETENTION_CHOICES.clear()
        for task in list(bot_handlers._REMOTE_TRACK_TASKS.values()):
            task.cancel()
        bot_handlers._REMOTE_TRACK_TASKS.clear()
        self._path_patch.stop()
        self._tmp.cleanup()

    def test_router_dispatches_exact_youtu_be_instant_progress_and_card(self) -> None:
        self.settings_path.write_text(
            json.dumps({"remote_crop_mode": "webcam_retention"}),
            encoding="utf-8",
        )
        events: list = []
        studio = UrlFakeStudio(events=events)
        msg, bot, _events = _make_message(TARGET_URL, events)

        async def scenario():
            result = await bot_handlers.router.message.trigger(
                msg,
                bot=bot,
                worker=None,
                bot_cfg=self.bot_cfg,
                sysinfo=self.sysinfo,
                studio=studio,
            )
            self.assertIsNone(result)

        asyncio.run(scenario())

        # Первый ответ уходит до обращения к Studio API (никакой тишины/ожидания).
        self.assertGreaterEqual(msg.answer.await_count, 1)
        self.assertEqual(msg.answer.await_args_list[0].args[0], "⏳ Открываю карточку нарезки...")
        first_answer_index = next(i for i, e in enumerate(events) if e[0] == "message.answer")
        first_api_index = min(i for i, e in enumerate(events) if e[0].startswith("api.") and e[0] != "api.create_project")
        self.assertLess(first_answer_index, first_api_index, "ответ ожидания должен быть раньше Studio API")
        self.assertEqual(len(studio.calls), 3)
        for label, timeout in studio.calls:
            self.assertIsNotNone(timeout, f"{label}: не передан короткий timeout")
            self.assertLessEqual(float(timeout), 5.0)

        edits = _edit_calls(bot)
        self.assertEqual(len(edits), 1, "карточка должна редактировать сообщение ожидания")
        card_text, markup = edits[0]
        self.assertIn("Черновик нарезки", card_text)
        self.assertIn(TARGET_URL, card_text)
        self.assertIn("Пресет:", card_text)
        callbacks = _callback_set(markup)
        self.assertIn("rcard:presets", callbacks)
        self.assertIn("rcard:retention", callbacks)
        self.assertIn("rcard:go", callbacks)

        draft = bot_handlers.REMOTE_DRAFTS[111]
        self.assertEqual(draft.src, TARGET_URL)
        self.assertEqual(draft.message_id, 501)
        self.assertEqual([p["name"] for p in draft.presets[:2]], ["Игровой", "Подкаст"])
        self.assertEqual([r["name"] for r in draft.retentions], ["neon_gen.mp4"])

        # Ссылка уходит в POST /api/projects без обрезки query-параметра ?si=...
        cb, _m, _cb_bot = _make_callback("rcard:go", events=events)
        spawned: list = []

        def fake_spawn(key, coro):
            spawned.append((key, coro))
            coro.close()

        with mock.patch.object(bot_handlers, "_spawn_remote_tracker", side_effect=fake_spawn):
            asyncio.run(
                bot_handlers.on_callback(
                    cb,
                    worker=None,
                    bot_cfg=self.bot_cfg,
                    sysinfo=self.sysinfo,
                    studio=studio,
                )
            )
        self.assertEqual(len(studio.created), 1)
        self.assertEqual(studio.created[0][0], TARGET_URL)
        self.assertEqual(len(spawned), 1)
        self.assertGreaterEqual(cb.answer.await_count, 1)
        cb_answer_index = next(i for i, e in enumerate(events) if e[0] == "callback.answer")
        create_index = next(i for i, e in enumerate(events) if e[0] == "api.create_project")
        self.assertLess(cb_answer_index, create_index, "callback должен отвечать до POST /api/projects")

    def test_url_variants_text_around_links_and_whitespace(self) -> None:
        variants = [
            ("https://www.youtube.com/shorts/abc123?si=short", "https://www.youtube.com/shorts/abc123?si=short"),
            ("https://youtube.com/live/def456?feature=share", "https://youtube.com/live/def456?feature=share"),
            ("https://m.youtube.com/watch?v=ghi789", "https://m.youtube.com/watch?v=ghi789"),
            ("https://www.youtube.com/watch?v=jkl012&t=42s", "https://www.youtube.com/watch?v=jkl012&t=42s"),
            ("https://www.twitch.tv/videos/987654321", "https://www.twitch.tv/videos/987654321"),
            ("https://clips.twitch.tv/AbcDef?tt_content=clip", "https://clips.twitch.tv/AbcDef?tt_content=clip"),
            ("https://cdn.example.com/video/clip.mp4?token=abc", "https://cdn.example.com/video/clip.mp4?token=abc"),
            (
                f"Смотрите тут: {TARGET_URL} — это тот самый ролик",
                TARGET_URL,
            ),
            (
                f"  \n первая строка\n{TARGET_URL}\nвторая строка  ",
                TARGET_URL,
            ),
            (
                "ссылка в скобках (https://youtu.be/abc-XYZ_123?si=token).",
                "https://youtu.be/abc-XYZ_123?si=token",
            ),
            (
                "без схемы: www.youtube.com/watch?v=noScheme1",
                "https://www.youtube.com/watch?v=noScheme1",
            ),
        ]
        for raw_text, expected in variants:
            with self.subTest(raw_text=raw_text):
                self.assertEqual(bot_handlers.extract_url(raw_text), expected)
                bot_handlers.REMOTE_DRAFTS.clear()
                studio = UrlFakeStudio()
                msg, bot, _events = _make_message(raw_text)
                asyncio.run(
                    bot_handlers.router.message.trigger(
                        msg,
                        bot=bot,
                        worker=None,
                        bot_cfg=self.bot_cfg,
                        sysinfo=self.sysinfo,
                        studio=studio,
                    )
                )
                self.assertEqual(msg.answer.await_args_list[0].args[0], "⏳ Открываю карточку нарезки...")
                card_text, markup = _edit_calls(bot)[0]
                self.assertIn("Черновик нарезки", card_text)
                self.assertIn(expected, card_text)
                self.assertIn("rcard:go", _callback_set(markup))
                self.assertEqual(bot_handlers.REMOTE_DRAFTS[111].src, expected)

    def test_presets_or_retentions_failure_or_timeout_still_opens_card(self) -> None:
        # /api/presets падает: карточка открывается с дефолтными пресетами.
        studio = UrlFakeStudio(fail_presets=RuntimeError("presets boom"))
        msg, bot, _events = _make_message(TARGET_URL)
        asyncio.run(
            bot_handlers.on_url(
                msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=studio
            )
        )
        self.assertEqual(msg.answer.await_args_list[0].args[0], "⏳ Открываю карточку нарезки...")
        card_text, markup = _edit_calls(bot)[0]
        self.assertIn("Черновик нарезки", card_text)
        self.assertIn("presets boom", card_text)
        self.assertIn("настройки по умолчанию", card_text)
        self.assertIn("rcard:go", _callback_set(markup))
        draft = bot_handlers.REMOTE_DRAFTS[111]
        self.assertEqual(draft.src, TARGET_URL)
        self.assertEqual(draft.presets[0]["id"], "builtin_game")
        self.assertEqual([r["name"] for r in draft.retentions], ["neon_gen.mp4"])

        # /api/retentions падает: карточка всё равно открывается, кастомных залипалок нет.
        bot_handlers.REMOTE_DRAFTS.clear()
        studio2 = UrlFakeStudio(fail_retentions=KeyError("retentions boom"))
        msg2, bot2, _e2 = _make_message(TARGET_URL)
        asyncio.run(
            bot_handlers.on_url(
                msg2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=studio2
            )
        )
        card_text2, markup2 = _edit_calls(bot2)[0]
        self.assertIn("Черновик нарезки", card_text2)
        self.assertIn("retentions boom", card_text2)
        self.assertIn("rcard:go", _callback_set(markup2))
        self.assertEqual(bot_handlers.REMOTE_DRAFTS[111].retentions, [])

        # Таймаут /api/presets и /api/retentions: короткий таймаут, без тишины.
        bot_handlers.REMOTE_DRAFTS.clear()
        slow_events: list = []
        slow = UrlFakeStudio(
            delay_presets=5.0,
            delay_retentions=5.0,
            events=slow_events,
        )
        msg3, bot3, _e3 = _make_message(TARGET_URL, slow_events)
        started = time.monotonic()
        with mock.patch.object(bot_handlers, "REMOTE_CARD_FETCH_TIMEOUT", 0.05):
            asyncio.run(
                bot_handlers.on_url(
                    msg3, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=slow
                )
            )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5, f"карточка ждала зависший API слишком долго: {elapsed:.2f}s")
        self.assertEqual(msg3.answer.await_args_list[0].args[0], "⏳ Открываю карточку нарезки...")
        card_text3, markup3 = _edit_calls(bot3)[0]
        self.assertIn("Черновик нарезки", card_text3)
        self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, card_text3)
        self.assertIn("rcard:go", _callback_set(markup3))
        self.assertEqual(bot_handlers.REMOTE_DRAFTS[111].src, TARGET_URL)
        self.assertTrue(bot_handlers.REMOTE_DRAFTS[111].presets)

    def test_unexpected_exception_notifies_user_and_logs(self) -> None:
        studio = UrlFakeStudio()
        msg, bot, _events = _make_message(TARGET_URL)
        with (
            mock.patch.object(bot_handlers.kb, "remote_draft_keyboard", side_effect=RuntimeError("boom-card")),
            self.assertLogs("bot.handlers", level="ERROR") as logs,
        ):
            asyncio.run(
                bot_handlers.on_url(
                    msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=studio
                )
            )
        self.assertEqual(msg.answer.await_args_list[0].args[0], "⏳ Открываю карточку нарезки...")
        edits = _edit_calls(bot)
        self.assertTrue(edits, "ошибка должна редактировать сообщение ожидания")
        error_text = edits[-1][0]
        self.assertIn("❌ Не удалось открыть карточку", error_text)
        self.assertIn("boom-card", error_text)
        self.assertTrue(any("boom-card" in line for line in logs.output))

        # Глобальный error-handler aiogram тоже не даёт боту молчать.
        msg2, _bot2, _e2 = _make_message("падение")
        event = SimpleNamespace(
            exception=RuntimeError("global boom"),
            update=SimpleNamespace(message=msg2, callback_query=None),
        )
        with self.assertLogs("bot", level="ERROR") as global_logs:
            handled = asyncio.run(handle_bot_error(event))
        self.assertTrue(handled)
        self.assertIn("❌ Не удалось обработать сообщение", msg2.answer.await_args.args[0])
        self.assertIn("global boom", msg2.answer.await_args.args[0])
        self.assertTrue(any("global boom" in line for line in global_logs.output))

    def test_studio_client_short_timeout_is_passed_to_http(self) -> None:
        seen: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, dict(request.extensions.get("timeout") or {})))
            if request.url.path == "/api/presets":
                return httpx.Response(200, json={"presets": []})
            if request.url.path == "/api/assets":
                return httpx.Response(200, json={"default_config": {}})
            if request.url.path == "/api/retentions":
                return httpx.Response(200, json={"retentions": []})
            return httpx.Response(404, json={"detail": "not found"})

        client = StudioClient(
            base_url="http://127.0.0.1:8765",
            token="tok",
            timeout=15.0,
            transport=httpx.MockTransport(handler),
        )

        async def scenario():
            await client.list_presets(timeout=1.25)
            await client.list_assets(timeout=1.5)
            await client.list_retentions(timeout=1.75)

        asyncio.run(scenario())
        self.assertEqual(
            [path for path, _ in seen],
            ["/api/presets", "/api/assets", "/api/retentions"],
        )
        for path, timeout_ext in seen:
            self.assertIn("read", timeout_ext, path)
            self.assertLessEqual(float(timeout_ext["read"]), 2.0, path)

    def test_bot_start_env_uses_nonstandard_port_and_host_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            jobs = mock.MagicMock()
            app = studio_app.create_app(
                db=db,
                job_manager=jobs,
                web_dist=root / "no_dist",
                api_token="studio-token-hotfix",
                server_port=43917,
            )
            client = TestClient(app, headers={"X-API-Token": "studio-token-hotfix"})
            captured: dict = {}

            def make_fake_proc():
                return SimpleNamespace(
                    pid=7777,
                    poll=lambda: None,
                    terminate=lambda: None,
                    wait=lambda timeout=None: 0,
                    kill=lambda: None,
                )

            def fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return make_fake_proc()

            with (
                mock.patch.dict(
                    os.environ,
                    {"TG_BOT_TOKEN": "123:token", "TG_ALLOWED_USER_IDS": "111"},
                ),
                mock.patch.object(studio_app.subprocess, "Popen", side_effect=fake_popen),
                mock.patch("utils.env_file.load_env_map", return_value={}),
                mock.patch.object(studio_app.runtime, "logs_dir", return_value=root / "logs"),
            ):
                resp = client.post("/api/bot/start")
                try:
                    self.assertEqual(resp.status_code, 200, resp.text)
                    env = captured["kwargs"]["env"]
                    self.assertEqual(env["BOCUT_STUDIO_URL"], "http://127.0.0.1:43917")
                    self.assertEqual(env["BOCUT_STUDIO_TOKEN"], "studio-token-hotfix")
                finally:
                    if app.state.bot_proc is not None:
                        client.post("/api/bot/stop")

            # Без server_port порт берётся из Host/URL реального запроса, а не 8000.
            with tempfile.TemporaryDirectory() as tmp2:
                root2 = Path(tmp2)
                db2 = StudioDB(root2 / "studio.db")
                app2 = studio_app.create_app(
                    db=db2,
                    job_manager=mock.MagicMock(),
                    web_dist=root2 / "no_dist",
                    api_token="tok-host-port",
                )
                self.assertTrue(server_auth.is_valid_local_host("127.0.0.1:43917"))
                client2 = TestClient(
                    app2,
                    base_url="http://127.0.0.1:43917",
                    headers={"X-API-Token": "tok-host-port"},
                )
                captured2: dict = {}

                def fake_popen2(cmd, **kwargs):
                    captured2["kwargs"] = kwargs
                    return make_fake_proc()

                with (
                    mock.patch.dict(
                        os.environ,
                        {
                            "TG_BOT_TOKEN": "123:token",
                            "TG_ALLOWED_USER_IDS": "111",
                            "STUDIO_PORT": "",
                        },
                    ),
                    mock.patch.object(studio_app.subprocess, "Popen", side_effect=fake_popen2),
                    mock.patch("utils.env_file.load_env_map", return_value={}),
                    mock.patch.object(studio_app.runtime, "logs_dir", return_value=root2 / "logs"),
                ):
                    resp2 = client2.post("/api/bot/start")
                    try:
                        self.assertEqual(resp2.status_code, 200, resp2.text)
                        self.assertEqual(
                            captured2["kwargs"]["env"]["BOCUT_STUDIO_URL"],
                            "http://127.0.0.1:43917",
                        )
                    finally:
                        if app2.state.bot_proc is not None:
                            client2.post("/api/bot/stop")


if __name__ == "__main__":
    unittest.main()
