"""Офлайн-тесты v1.7.4 pass 2: удалённая починка с ИИ, обслуживание и выбор залипалок в боте."""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from bot import config as bot_config
from bot import handlers as bot_handlers
from bot import keyboards as kb
from bot.middlewares import AccessMiddleware
from bot.studio_client import (
    STUDIO_UNAVAILABLE_MESSAGE,
    StudioApiError,
    StudioApiUnavailable,
    StudioClient,
)
from core import downloader
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


def _make_bot():
    bot = mock.MagicMock()
    bot.edit_message_text = mock.AsyncMock()
    bot.send_message = mock.AsyncMock(return_value=SimpleNamespace(message_id=901))
    bot.send_document = mock.AsyncMock(return_value=SimpleNamespace(message_id=902))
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


def _callbacks(markup) -> set[str]:
    if markup is None:
        return set()
    return {
        str(btn.callback_data)
        for row in getattr(markup, "inline_keyboard", [])
        for btn in row
        if getattr(btn, "callback_data", None)
    }


def _last_edit_text(bot) -> str:
    return str(bot.edit_message_text.await_args.args[0])


def _last_edit_markup(bot):
    kwargs = bot.edit_message_text.await_args.kwargs
    if "reply_markup" in kwargs:
        return kwargs["reply_markup"]
    args = bot.edit_message_text.await_args.args
    return args[1] if len(args) > 1 else None


class FakeRepairStudio:
    configured = True

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.projects = [
            {
                "id": "bad",
                "title": "Упавший проект",
                "status": "error",
                "stage": "Ошибка загрузки",
                "progress": 0.0,
                "clip_count": 0,
                "created_at": "2026-12-16T10:00:00+00:00",
                "error_text": "YouTube bot check failed",
            }
        ]
        self.retentions = [
            {
                "name": "neon_gen.mp4",
                "ext": "mp4",
                "size": 12345,
                "path": "/ret/neon_gen.mp4",
                "url": "/api/retentions/neon_gen.mp4",
            }
        ]
        self.retention_presets = [
            {"id": "ring_escape", "name": "Побег из колец"},
            {"id": "neon_rings", "name": "Неоновые кольца"},
        ]
        self.created_payloads: list[dict] = []
        self.ai_start_response: dict = {
            "ok": True,
            "job_id": "rj1",
            "status": "running",
            "project_id": "bad",
            "project_title": "Упавший проект",
        }
        self.ai_status_sequence: list[dict] = [
            {
                "job_id": "rj1",
                "status": "done",
                "project_id": "bad",
                "project_title": "Упавший проект",
                "title": "YouTube требует проверку бота",
                "explanation": "yt-dlp устарел, а сеть требует свежий клиент.",
                "actions": ["switch_cpu_render", "change_storage_dir"],
                "action_items": [
                    {"id": "switch_cpu_render", "label": "Переключить рендер на CPU", "safe": True},
                    {"id": "change_storage_dir", "label": "Сменить папку хранения", "safe": False},
                ],
                "remaining": 5,
                "limit": 12,
                "error": "",
            }
        ]
        self.ai_start_error: Exception | None = None
        self.ai_poll_error: Exception | None = None
        self.update_result: dict = {
            "ok": True,
            "updated": True,
            "already_latest": False,
            "version": "2026.12.01",
            "previous_version": "2026.11.01",
            "message": "yt-dlp обновлён до версии 2026.12.01",
        }
        self.update_error: Exception | None = None
        self.clean_result: dict = {
            "ok": True,
            "freed_bytes": 12 * 1024 * 1024,
            "freed_mb": 12.0,
            "removed_files": 3,
            "message": "Временные файлы очищены: освобождено 12.0 МБ",
        }
        self.clean_error: Exception | None = None
        self.resume_error: Exception | None = None

    async def health(self):
        self.calls.append(("health",))
        return {
            "ok": True,
            "app_version": "1.7.3",
            "ffmpeg_ok": True,
            "ffmpeg_path": "ffmpeg.exe",
            "nvenc": False,
            "encoder_badge": "CPU",
            "ytdlp_version": "2026.12.01",
            "free_storage_gb": 123.4,
            "free_system_gb": 50.0,
        }

    async def get_projects_state(self):
        self.calls.append(("get_projects_state",))
        return {"projects": list(self.projects), "queue_total": 0, "queued_jobs": []}

    async def get_project(self, project_id):
        self.calls.append(("get_project", project_id))
        proj = next((p for p in self.projects if str(p.get("id")) == str(project_id)), None)
        if proj is None:
            return {}
        return {"project": dict(proj), "clips": []}

    async def list_presets(self):
        self.calls.append(("list_presets",))
        return {"presets": [{"id": "p1", "name": "Пресет", "config": {}}]}

    async def list_assets(self):
        self.calls.append(("list_assets",))
        return {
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

    async def create_project(self, source, config=None, title=None):
        payload = {"source": source, "config": config or {}, "title": title}
        self.calls.append(("create_project", payload))
        self.created_payloads.append(payload)
        proj = {
            "id": "newproj",
            "title": title or "Новый проект",
            "status": "queued",
            "stage": "В очереди",
            "progress": 0.0,
            "clip_count": 0,
            "created_at": "2026-12-16T12:00:00+00:00",
        }
        return {"project": proj, "clips": []}

    async def list_retentions(self):
        self.calls.append(("list_retentions",))
        return {"retentions": [dict(r) for r in self.retentions]}

    async def list_retention_presets(self):
        self.calls.append(("list_retention_presets",))
        return {"presets": [dict(p) for p in self.retention_presets]}

    async def start_ai_repair(self, project_id=None, error=None, logs=None):
        self.calls.append(("start_ai_repair", project_id))
        if self.ai_start_error is not None:
            raise self.ai_start_error
        return dict(self.ai_start_response)

    async def get_ai_repair_status(self, job_id):
        self.calls.append(("get_ai_repair_status", job_id))
        if self.ai_poll_error is not None:
            raise self.ai_poll_error
        if self.ai_status_sequence:
            if len(self.ai_status_sequence) > 1:
                return dict(self.ai_status_sequence.pop(0))
            return dict(self.ai_status_sequence[0])
        return {"job_id": job_id, "status": "done", "title": "", "explanation": "", "actions": []}

    async def apply_ai_action(self, action_id, job_id=None):
        self.calls.append(("apply_ai_action", action_id, job_id))
        return {
            "ok": True,
            "action_id": action_id,
            "safe": action_id in ("switch_whisper_small", "switch_cpu_render", "clear_cache", "disable_retention", "retry_job"),
            "message": "Рендер переключён на CPU (libx264)",
        }

    async def update_ytdlp(self):
        self.calls.append(("update_ytdlp",))
        if self.update_error is not None:
            raise self.update_error
        return dict(self.update_result)

    async def clean_temp_files(self):
        self.calls.append(("clean_temp_files",))
        if self.clean_error is not None:
            raise self.clean_error
        return dict(self.clean_result)

    async def resume_project(self, project_id, restart=False):
        self.calls.append(("resume_project", project_id, restart))
        if self.resume_error is not None:
            raise self.resume_error
        proj = next((p for p in self.projects if str(p.get("id")) == str(project_id)), {"id": project_id})
        updated = dict(proj)
        updated.update({"status": "queued", "stage": "Возобновление с места остановки…", "error_text": ""})
        return {"ok": True, "resumed": True, "restart": restart, "project": updated}


class FakeDownStudio:
    configured = True

    def _raise(self):
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)

    async def health(self):
        self._raise()

    async def get_projects_state(self):
        self._raise()

    async def get_project(self, *_args, **_kwargs):
        self._raise()

    async def list_presets(self):
        self._raise()

    async def list_assets(self):
        self._raise()

    async def list_retentions(self):
        self._raise()

    async def list_retention_presets(self):
        self._raise()

    async def start_ai_repair(self, *_args, **_kwargs):
        self._raise()

    async def get_ai_repair_status(self, *_args, **_kwargs):
        self._raise()

    async def apply_ai_action(self, *_args, **_kwargs):
        self._raise()

    async def update_ytdlp(self):
        self._raise()

    async def clean_temp_files(self):
        self._raise()

    async def resume_project(self, *_args, **_kwargs):
        self._raise()


class TestV174StudioClientAndApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db = StudioDB(self.root / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.jobs.is_busy.return_value = False
        self.jobs.get_logs.return_value = ["log line from project"]
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.root / "no_dist",
            api_token="tok-v174p2",
        )
        self.client = TestClient(self.app, headers={"X-API-Token": "tok-v174p2"})

    def test_studio_client_new_methods_and_token(self) -> None:
        seen: list[tuple[str, str, str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = {}
            if request.content:
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except ValueError:
                    body = {}
            seen.append((request.method, request.url.path, request.headers.get("X-API-Token", ""), body))
            path = request.url.path
            if path == "/api/retentions":
                return httpx.Response(200, json={"retentions": [{"name": "neon_gen.mp4", "url": "/api/retentions/neon_gen.mp4"}]})
            if path == "/api/retention/presets":
                return httpx.Response(200, json={"presets": [{"id": "ring_escape", "name": "Побег из колец"}]})
            if path == "/api/ai/repair/start":
                return httpx.Response(200, json={"ok": True, "job_id": "j1", "status": "running"})
            if path == "/api/ai/repair/status/j1":
                return httpx.Response(200, json={"job_id": "j1", "status": "done", "title": "ok"})
            if path == "/api/ai/action":
                return httpx.Response(200, json={"ok": True, "message": "done"})
            if path == "/api/ytdlp/update":
                return httpx.Response(200, json={"ok": True, "updated": True, "version": "2026.12"})
            if path == "/api/system/clean-temp":
                return httpx.Response(200, json={"ok": True, "freed_mb": 1.5})
            if path == "/api/projects/p1/resume":
                return httpx.Response(200, json={"ok": True, "resumed": True})
            if path == "/api/health":
                return httpx.Response(200, json={"ok": True, "app_version": "1.7.3"})
            if path == "/api/projects" and request.method == "GET":
                return httpx.Response(200, json={"projects": [], "queue_total": 0})
            return httpx.Response(404, json={"detail": "not found"})

        client = StudioClient(
            base_url="http://studio.local:8765",
            token="secret-v174",
            transport=httpx.MockTransport(handler),
        )

        async def scenario():
            retentions = await client.list_retentions()
            presets = await client.list_retention_presets()
            started = await client.start_ai_repair(project_id="p1")
            status = await client.get_ai_repair_status("j1")
            applied = await client.apply_ai_action("clear_cache", "p1")
            updated = await client.update_ytdlp()
            cleaned = await client.clean_temp_files()
            resumed = await client.resume_project("p1", restart=False)
            diag = await client.get_pc_diagnostics()
            return retentions, presets, started, status, applied, updated, cleaned, resumed, diag

        retentions, presets, started, status, applied, updated, cleaned, resumed, diag = asyncio.run(scenario())
        self.assertEqual(retentions[0]["name"], "neon_gen.mp4")
        self.assertEqual(retentions["retentions"][0]["name"], "neon_gen.mp4")
        self.assertEqual(presets[0]["id"], "ring_escape")
        self.assertEqual(started["job_id"], "j1")
        self.assertEqual(status["status"], "done")
        self.assertTrue(applied["ok"])
        self.assertTrue(updated["updated"])
        self.assertEqual(cleaned["freed_mb"], 1.5)
        self.assertTrue(resumed["resumed"])
        self.assertEqual(diag["health"]["app_version"], "1.7.3")
        self.assertTrue(all(token == "secret-v174" for _m, _p, token, _b in seen))
        by_path = {(m, p): b for m, p, _t, b in seen}
        self.assertEqual(by_path[("POST", "/api/ai/repair/start")], {"project_id": "p1"})
        self.assertEqual(by_path[("POST", "/api/ai/action")], {"action_id": "clear_cache", "job_id": "p1"})
        self.assertEqual(by_path[("POST", "/api/projects/p1/resume")], {"restart": False})

    def test_ai_repair_endpoints_structured_status_and_action_items(self) -> None:
        proj = self.db.create_project(
            "Упавший", "src.mp4", "video", {}, output_dir=str(self.root / "p1")
        )
        self.db.update_project(
            proj["id"], status="error", stage="Ошибка загрузки", error_text="YouTube bot check"
        )
        diagnosis = {
            "title": "YouTube требует проверку бота",
            "explanation": "Обновите клиент yt-dlp или проверьте VPN.",
            "actions": ["switch_cpu_render", "change_storage_dir"],
            "remaining": 4,
            "limit": 12,
        }
        with mock.patch.object(studio_app.ai_assistant, "diagnose_error", return_value=diagnosis) as diag_mock:
            resp = self.client.post(
                "/api/ai/repair/start", json={"project_id": proj["id"]}
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"])
            job_id = body["job_id"]
            self.assertEqual(body["status"], "running")
            final = {}
            deadline = time.time() + 3.0
            while time.time() < deadline:
                st = self.client.get(f"/api/ai/repair/status/{job_id}")
                self.assertEqual(st.status_code, 200, st.text)
                final = st.json()
                if final.get("status") != "running":
                    break
                time.sleep(0.02)
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["project_id"], proj["id"])
        self.assertEqual(final["title"], diagnosis["title"])
        self.assertEqual(final["explanation"], diagnosis["explanation"])
        self.assertEqual(final["actions"], diagnosis["actions"])
        self.assertEqual(final["remaining"], 4)
        items = {item["id"]: item for item in final["action_items"]}
        self.assertTrue(items["switch_cpu_render"]["safe"])
        self.assertFalse(items["change_storage_dir"]["safe"])
        self.assertEqual(final["result"]["title"], diagnosis["title"])
        diag_mock.assert_called_once()
        args, kwargs = diag_mock.call_args
        self.assertIn("YouTube bot check", args[0])
        self.assertEqual(args[1], ["log line from project"])
        # Неизвестный job_id -> 404
        self.assertEqual(self.client.get("/api/ai/repair/status/missing").status_code, 404)
        # Применение безопасного действия возвращает safe=true
        with mock.patch.object(studio_app, "save_settings_payload") as save:
            act = self.client.post(
                "/api/ai/action",
                json={"action_id": "switch_cpu_render", "job_id": proj["id"]},
            )
        self.assertEqual(act.status_code, 200, act.text)
        self.assertTrue(act.json()["safe"])
        save.assert_called_once_with({"FORCE_CPU_RENDER": "1"})

    def test_update_ytdlp_structured_and_parallel_lock_and_legacy_response(self) -> None:
        with (
            mock.patch.object(downloader, "get_ytdlp_version", side_effect=["2026.11.01", "2026.12.01"]),
            mock.patch.object(downloader, "update_ytdlp_binary", return_value="2026.12.01"),
        ):
            r1 = self.client.post("/api/ytdlp/update")
        self.assertEqual(r1.status_code, 200, r1.text)
        b1 = r1.json()
        self.assertTrue(b1["ok"])
        self.assertTrue(b1["updated"])
        self.assertFalse(b1["already_latest"])
        self.assertEqual(b1["version"], "2026.12.01")
        self.assertEqual(b1["previous_version"], "2026.11.01")
        self.assertIn("обновлён до версии 2026.12.01", b1["message"])

        with (
            mock.patch.object(downloader, "get_ytdlp_version", return_value="2026.12.01"),
            mock.patch.object(downloader, "update_ytdlp_binary", return_value="2026.12.01"),
        ):
            r2 = self.client.post("/api/ytdlp/update")
        self.assertEqual(r2.status_code, 200, r2.text)
        b2 = r2.json()
        self.assertFalse(b2["updated"])
        self.assertTrue(b2["already_latest"])
        self.assertIn("актуален", b2["message"])

        # Захваченный лок -> понятный 409 при параллельном запуске
        self.assertTrue(studio_app._YTDLP_UPDATE_LOCK.acquire(blocking=False))
        try:
            busy = self.client.post("/api/ytdlp/update")
        finally:
            studio_app._YTDLP_UPDATE_LOCK.release()
        self.assertEqual(busy.status_code, 409, busy.text)
        self.assertIn("уже выполняется", busy.json()["detail"])

        with mock.patch.object(downloader, "update_ytdlp_binary", return_value="2026.12.01"):
            legacy = self.client.post("/api/tools/update-ytdlp")
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.json(), {"ok": True, "version": "2026.12.01"})

    def test_clean_temp_success_and_409_when_busy(self) -> None:
        temp_dir = self.root / "temp-clean"
        (temp_dir / "sub").mkdir(parents=True, exist_ok=True)
        f1 = temp_dir / "one.tmp"
        f2 = temp_dir / "sub" / "two.part"
        f1.write_bytes(b"a" * 2048)
        f2.write_bytes(b"b" * 4096)
        with mock.patch.object(studio_app.paths, "TEMP_DIR", temp_dir):
            self.jobs.is_busy.return_value = False
            resp = self.client.post("/api/system/clean-temp")
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertGreater(body["freed_bytes"], 6000)
            self.assertGreater(body["freed_mb"], 0)
            self.assertEqual(body["removed_files"], 2)
            self.assertIn("МБ", body["message"])
            self.assertFalse(f1.exists())
            self.assertFalse(f2.exists())

            keep = temp_dir / "keep.tmp"
            temp_dir.mkdir(parents=True, exist_ok=True)
            keep.write_bytes(b"keep")
            self.jobs.is_busy.return_value = True
            busy = self.client.post("/api/system/clean-temp")
            self.assertEqual(busy.status_code, 409, busy.text)
            self.assertIn("активная задача", busy.json()["detail"].lower())
            self.assertTrue(keep.exists())

    def test_restart_failed_project_uses_resume_same_config(self) -> None:
        proj = self.db.create_project(
            "Упал", "src.mp4", "video", {"crop_mode": "split"}, output_dir=str(self.root / "p2")
        )
        self.db.update_project(proj["id"], status="error", error_text="boom", stage="Ошибка")
        updated = dict(self.db.get_project(proj["id"]))
        updated.update({"status": "queued", "stage": "Возобновление с места остановки…"})
        self.jobs.resume_project.return_value = updated
        resp = self.client.post(
            f"/api/projects/{proj['id']}/restart", json={"restart": False}
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["resumed"])
        self.assertFalse(body["restart"])
        self.jobs.resume_project.assert_called_once_with(proj["id"], restart=False)


class TestV174BotRepairAndMaintenance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.settings_path = self.tmp / "bot_last_settings.json"
        self._path_patch = mock.patch.object(bot_config, "LAST_SETTINGS_PATH", self.settings_path)
        self._path_patch.start()
        self.studio = FakeRepairStudio()
        self.bot_cfg = SimpleNamespace(max_upload_mb=48, auto_clean=True, banners_dir=self.tmp)
        self.sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", nvenc=False)
        bot_handlers.REMOTE_DRAFTS.clear()
        bot_handlers._REPAIR_STATES.clear()
        bot_handlers._REMOTE_RETENTION_CHOICES.clear()

    def tearDown(self) -> None:
        bot_handlers.REMOTE_DRAFTS.clear()
        bot_handlers._REPAIR_STATES.clear()
        bot_handlers._REMOTE_RETENTION_CHOICES.clear()
        for task in list(bot_handlers._REMOTE_TRACK_TASKS.values()):
            task.cancel()
        bot_handlers._REMOTE_TRACK_TASKS.clear()
        self._path_patch.stop()

    def test_entry_points_main_menu_repair_status_and_failed_project(self) -> None:
        menu = kb.main_menu_keyboard()
        labels = {b.text for row in menu.keyboard for b in row}
        self.assertIn("🛠 Починить с ИИ", labels)

        msg, _ = _make_message("/repair")
        asyncio.run(bot_handlers.cmd_repair(msg, studio=self.studio))
        text = msg.answer.await_args.args[0]
        self.assertIn("Починка и обслуживание", text)
        self.assertIn("Статус API: online", text)
        self.assertIn("FFmpeg/GPU", text)
        self.assertIn("yt-dlp", text)
        self.assertIn("Свободно на диске", text)
        markup = msg.answer.await_args.kwargs.get("reply_markup")
        cbs = _callbacks(markup)
        self.assertTrue({"rep:ai:main", "rep:ytdlp:main", "rep:clean:main", "rep:info:main", "rep:back:main"} <= cbs)

        msg2, _ = _make_message("🛠 Починить с ИИ")
        asyncio.run(bot_handlers.cmd_repair(msg2, studio=self.studio))
        self.assertIn("Починка и обслуживание", msg2.answer.await_args.args[0])

        status_msg, _ = _make_message("/status")
        asyncio.run(
            bot_handlers.cmd_status(
                status_msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
        )
        status_markup = status_msg.answer.await_args.kwargs.get("reply_markup")
        self.assertIn("rep:open:status", _callbacks(status_markup))

        # Карточка упавшего проекта в «Проекты и очередь»
        async def card_flow():
            cb_open, _m, bot_open = _make_callback("rproj:open:bad:0")
            await bot_handlers.on_callback(
                cb_open, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            opened = _last_edit_text(bot_open)
            self.assertIn("Ошибка: YouTube bot check failed", opened)
            open_cbs = _callbacks(_last_edit_markup(bot_open))
            self.assertIn("rep:open:p.bad.0", open_cbs)
            self.assertIn("rep:restart:p.bad.0", open_cbs)

            # Уведомление трекера о завершении проекта с ошибкой
            msg_track, bot_track = _make_message("track")
            await bot_handlers.track_remote_project(
                bot_track,
                self.studio,
                555,
                "bad",
                msg_track.message_id,
                poll_interval=0.0,
            )
            track_markup = bot_track.edit_message_text.await_args.kwargs.get("reply_markup")
            track_cbs = _callbacks(track_markup)
            self.assertIn("rep:open:p.bad.0", track_cbs)
            self.assertIn("rep:restart:p.bad.0", track_cbs)

        asyncio.run(card_flow())

    def test_ai_repair_full_cycle_summary_apply_safe_fix_and_restart(self) -> None:
        self.studio.ai_status_sequence = [
            {"job_id": "rj1", "status": "running"},
            {
                "job_id": "rj1",
                "status": "done",
                "project_id": "bad",
                "project_title": "Упавший проект",
                "title": "YouTube требует проверку бота",
                "explanation": "yt-dlp устарел, а сеть требует свежий клиент.",
                "actions": ["switch_cpu_render", "change_storage_dir"],
                "action_items": [
                    {"id": "switch_cpu_render", "label": "Переключить рендер на CPU", "safe": True},
                    {"id": "change_storage_dir", "label": "Сменить папку хранения", "safe": False},
                ],
                "remaining": 5,
                "limit": 12,
                "error": "",
            },
        ]

        async def scenario():
            with mock.patch.object(bot_handlers, "REPAIR_POLL_INTERVAL", 0.0):
                cb_ai, _m, bot_ai = _make_callback("rep:ai:p.bad.0")
                await bot_handlers.on_callback(
                    cb_ai, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
                )
            edits = [str(c.args[0]) for c in bot_ai.edit_message_text.await_args_list]
            self.assertTrue(any("Анализирую логи и причину сбоя" in e for e in edits), edits)
            summary = edits[-1]
            self.assertIn("Починка с ИИ — результат", summary)
            self.assertIn("Что именно сломалось", summary)
            self.assertIn("YouTube требует проверку бота", summary)
            self.assertIn("yt-dlp устарел", summary)
            self.assertIn("Переключить рендер на CPU", summary)
            self.assertIn("безопасный автофикс", summary)
            self.assertIn("требует ручного действия", summary)
            summary_cbs = _callbacks(_last_edit_markup(bot_ai))
            self.assertIn("rep:apply:p.bad.0:switch_cpu_render", summary_cbs)
            self.assertNotIn("rep:apply:p.bad.0:change_storage_dir", summary_cbs)
            self.assertIn("rep:restart:p.bad.0", summary_cbs)
            self.assertIn(("start_ai_repair", "bad"), self.studio.calls)
            self.assertIn(("get_ai_repair_status", "rj1"), self.studio.calls)

            # Клик по кнопке фикса показывает подтверждение и НИЧЕГО не применяет
            cb_apply, _m, bot_apply = _make_callback("rep:apply:p.bad.0:switch_cpu_render")
            await bot_handlers.on_callback(
                cb_apply, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            confirm_text = _last_edit_text(bot_apply)
            self.assertIn("Применить фикс ИИ?", confirm_text)
            self.assertIn("Переключить рендер на CPU", confirm_text)
            confirm_cbs = _callbacks(_last_edit_markup(bot_apply))
            self.assertIn("rep:applyyes:p.bad.0:switch_cpu_render", confirm_cbs)
            self.assertNotIn(("apply_ai_action", "switch_cpu_render", "bad"), self.studio.calls)

            # Опасное действие нельзя применить даже поддельным callback'ом
            cb_bad, _m, _bot_bad = _make_callback("rep:apply:p.bad.0:change_storage_dir")
            await bot_handlers.on_callback(
                cb_bad, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertFalse(any(c[0] == "apply_ai_action" for c in self.studio.calls))
            alert = " ".join(str(a) for a in cb_bad.answer.await_args.args if a is not None)
            self.assertIn("Опасное", alert)

            # Подтверждение -> безопасный фикс применён
            cb_yes, _m, bot_yes = _make_callback("rep:applyyes:p.bad.0:switch_cpu_render")
            await bot_handlers.on_callback(
                cb_yes, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            applied_text = _last_edit_text(bot_yes)
            self.assertIn("Фикс ИИ применён", applied_text)
            self.assertIn("Рендер переключён на CPU", applied_text)
            self.assertIn(("apply_ai_action", "switch_cpu_render", "bad"), self.studio.calls)
            self.assertIn("rep:restart:p.bad.0", _callbacks(_last_edit_markup(bot_yes)))

            # Перезапуск проекта после починки
            cb_restart, _m, bot_restart = _make_callback("rep:restart:p.bad.0")
            await bot_handlers.on_callback(
                cb_restart, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            restart_text = _last_edit_text(bot_restart)
            self.assertIn("Проект перезапущен", restart_text)
            self.assertIn("Упавший проект", restart_text)
            self.assertIn(("resume_project", "bad", False), self.studio.calls)

        asyncio.run(scenario())

    def test_ytdlp_clean_confirm_busy_and_pc_diagnostics(self) -> None:
        async def scenario():
            # Обновление yt-dlp: обновлён
            cb_upd, _m, bot_upd = _make_callback("rep:ytdlp:main")
            await bot_handlers.on_callback(
                cb_upd, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("обновлён до версии 2026.12.01", _last_edit_text(bot_upd))
            self.assertIn(("update_ytdlp",), self.studio.calls)
            self.assertIn("rep:back:main", _callbacks(_last_edit_markup(bot_upd)))

            # Уже актуальная версия
            self.studio.update_result = {
                "ok": True,
                "updated": False,
                "already_latest": True,
                "version": "2026.12.01",
                "previous_version": "2026.12.01",
                "message": "yt-dlp уже актуален: 2026.12.01",
            }
            cb_upd2, _m, bot_upd2 = _make_callback("rep:ytdlp:main")
            await bot_handlers.on_callback(
                cb_upd2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("уже актуальной версии: 2026.12.01", _last_edit_text(bot_upd2))

            # Очистка temp: сначала подтверждение
            cb_clean, _m, bot_clean = _make_callback("rep:clean:main")
            await bot_handlers.on_callback(
                cb_clean, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Очистить временные файлы", _last_edit_text(bot_clean))
            clean_cbs = _callbacks(_last_edit_markup(bot_clean))
            self.assertIn("rep:cleanyes:main", clean_cbs)
            self.assertNotIn(("clean_temp_files",), self.studio.calls)

            cb_clean_yes, _m, bot_clean_yes = _make_callback("rep:cleanyes:main")
            await bot_handlers.on_callback(
                cb_clean_yes, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("освобождено 12.0 МБ", _last_edit_text(bot_clean_yes))
            self.assertIn(("clean_temp_files",), self.studio.calls)

            # Занятость: 409 -> понятное сообщение без исключения
            self.studio.clean_error = StudioApiError(
                "Studio API 409: Сейчас выполняется активная задача или рендер — очистка временных файлов недоступна.",
                status_code=409,
            )
            cb_busy, _m, bot_busy = _make_callback("rep:cleanyes:main")
            await bot_handlers.on_callback(
                cb_busy, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            busy_text = _last_edit_text(bot_busy)
            self.assertIn("Не удалось очистить временные файлы", busy_text)
            self.assertIn("активная задача", busy_text)

            # Подробная диагностика ПК
            cb_info, _m, bot_info = _make_callback("rep:info:main")
            await bot_handlers.on_callback(
                cb_info, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            info_text = _last_edit_text(bot_info)
            for phrase in (
                "Подробная диагностика ПК",
                "Версия Studio: 1.7.3",
                "Энкодер: CPU",
                "FFmpeg: OK",
                "yt-dlp: 2026.12.01",
                "Свободно на диске",
                "Последние ошибки",
            ):
                self.assertIn(phrase, info_text)

            # Назад из сервисного экрана: статус, проект, главное меню
            cb_back_status, _m, bot_back_status = _make_callback("rep:back:status")
            await bot_handlers.on_callback(
                cb_back_status, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Статус boCut Studio", _last_edit_text(bot_back_status))
            self.assertIn("rep:open:status", _callbacks(_last_edit_markup(bot_back_status)))

            cb_back_proj, _m, bot_back_proj = _make_callback("rep:back:p.bad.0")
            await bot_handlers.on_callback(
                cb_back_proj, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Проект: Упавший проект", _last_edit_text(bot_back_proj))
            self.assertIn("rep:open:p.bad.0", _callbacks(_last_edit_markup(bot_back_proj)))

            cb_back_main, _m, bot_back_main = _make_callback("rep:back:main")
            await bot_handlers.on_callback(
                cb_back_main, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            bot_back_main.send_message.assert_awaited()
            main_text = bot_back_main.send_message.await_args.args[1]
            self.assertIn("Главное меню", main_text)

        asyncio.run(scenario())

    def test_retention_picker_draft_generated_and_builtin(self) -> None:
        async def open_draft():
            msg, _bot = _make_message("https://youtu.be/demo-ret")
            await bot_handlers.on_url(
                msg, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            return msg

        async def scenario():
            await open_draft()
            self.assertIn(111, bot_handlers.REMOTE_DRAFTS)

            # Включаем режим с залипалкой: в карточке появляется кнопка выбора
            cb_crop, _m, bot_crop = _make_callback("rcard:csel:full_retention")
            await bot_handlers.on_callback(
                cb_crop, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            card_text = _last_edit_text(bot_crop)
            self.assertIn("Залипалка", card_text)
            card_cbs = _callbacks(_last_edit_markup(bot_crop))
            self.assertIn("rcard:retention", card_cbs)

            # Проваливаемся в список: сначала сгенерированный MP4, ниже встроенные стили
            cb_pick, _m, bot_pick = _make_callback("rcard:retention")
            await bot_handlers.on_callback(
                cb_pick, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            pick_text = _last_edit_text(bot_pick)
            self.assertIn("Выбор залипалки", pick_text)
            self.assertIn("Свои и сгенерированные", pick_text)
            self.assertIn("neon_gen.mp4", pick_text)
            self.assertIn("Встроенные стили", pick_text)
            self.assertIn("Побег из колец", pick_text)
            self.assertIn("✅ Побег из колец", pick_text)
            pick_cbs = _callbacks(_last_edit_markup(bot_pick))
            self.assertIn("rcard:rsel:0", pick_cbs)
            self.assertIn("rcard:rsel:1", pick_cbs)
            self.assertIn("rcard:back", pick_cbs)

            # Выбираем сгенерированный ролик
            cb_sel, _m, bot_sel = _make_callback("rcard:rsel:0")
            await bot_handlers.on_callback(
                cb_sel, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            draft = bot_handlers.REMOTE_DRAFTS[111]
            self.assertEqual(draft.retention_selected, "neon_gen.mp4")
            self.assertEqual(draft.retention_selected_name, "neon_gen.mp4")
            self.assertIn("neon_gen.mp4", _last_edit_text(bot_sel))
            self.assertIn("rcard:retention", _callbacks(_last_edit_markup(bot_sel)))

            # Запуск: выбранный ролик уходит в POST /api/projects
            spawned: list = []

            def fake_spawn(key, coro):
                spawned.append((key, coro))
                coro.close()

            with mock.patch.object(bot_handlers, "_spawn_remote_tracker", side_effect=fake_spawn):
                cb_go, _m, _bot = _make_callback("rcard:go")
                await bot_handlers.on_callback(
                    cb_go, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
                )
            self.assertEqual(len(self.studio.created_payloads), 1)
            cfg = self.studio.created_payloads[0]["config"]
            self.assertTrue(cfg["retention_enabled"])
            self.assertEqual(cfg["retention_preset"], "")
            self.assertEqual(cfg["retention_videos"], ["neon_gen.mp4"])
            self.assertEqual(cfg["retention_video"], "neon_gen.mp4")

            # Второй черновик: выбор встроенного стиля
            await open_draft()
            cb_crop2, _m, _bot = _make_callback("rcard:csel:webcam_retention")
            await bot_handlers.on_callback(
                cb_crop2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_pick2, _m, _bot = _make_callback("rcard:retention")
            await bot_handlers.on_callback(
                cb_pick2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_sel_builtin, _m, bot_sel_builtin = _make_callback("rcard:rsel:1")
            await bot_handlers.on_callback(
                cb_sel_builtin, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            draft2 = bot_handlers.REMOTE_DRAFTS[111]
            self.assertEqual(draft2.retention_selected, "ring_escape")
            self.assertIn("Побег из колец", _last_edit_text(bot_sel_builtin))
            cfg2 = bot_handlers.build_remote_job_config(draft2)
            self.assertTrue(cfg2["retention_enabled"])
            self.assertEqual(cfg2["retention_preset"], "ring_escape")
            self.assertEqual(cfg2["retention_videos"], ["ring_escape"])
            self.assertEqual(cfg2["retention_video"], "")

            # /settings: выбор залипалки по умолчанию сохраняется в профиль
            msg_settings, _bot_settings = _make_message("/settings")
            await bot_handlers.cmd_settings(msg_settings, studio=self.studio)
            settings_text = msg_settings.answer.await_args.args[0]
            self.assertIn("Залипалка", settings_text)
            settings_cbs = _callbacks(msg_settings.answer.await_args.kwargs.get("reply_markup"))
            self.assertIn("rset:retention", settings_cbs)

            cb_set_pick, _m, bot_set_pick = _make_callback("rset:retention")
            await bot_handlers.on_callback(
                cb_set_pick, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            self.assertIn("Залипалка по умолчанию", _last_edit_text(bot_set_pick))
            self.assertIn("neon_gen.mp4", _last_edit_text(bot_set_pick))
            self.assertIn("rset:rsel:0", _callbacks(_last_edit_markup(bot_set_pick)))
            self.assertIn("rset:back", _callbacks(_last_edit_markup(bot_set_pick)))

            cb_set_custom, _m, bot_set_custom = _make_callback("rset:rsel:0")
            await bot_handlers.on_callback(
                cb_set_custom, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["retention_selected"], "neon_gen.mp4")
            self.assertEqual(saved["retention_selected_name"], "neon_gen.mp4")
            self.assertIn("Настройки пульта Studio", _last_edit_text(bot_set_custom))

            # Встроенный стиль в настройках
            cb_set_pick2, _m, _bot = _make_callback("rset:retention")
            await bot_handlers.on_callback(
                cb_set_pick2, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            cb_set_builtin, _m, _bot = _make_callback("rset:rsel:2")
            await bot_handlers.on_callback(
                cb_set_builtin, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=self.studio
            )
            saved2 = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.assertEqual(saved2["retention_selected"], "neon_rings")
            self.assertEqual(saved2["retention_selected_name"], "Неоновые кольца")

        asyncio.run(scenario())

    def test_access_middleware_blocks_stranger_on_new_commands_and_callbacks(self) -> None:
        mw = AccessMiddleware({111})
        allowed_calls: list[str] = []

        async def handler(event, data):
            allowed_calls.append(str(getattr(event, "text", "") or getattr(event, "data", "")))
            return "ok"

        new_events = [
            SimpleNamespace(text="/repair"),
            SimpleNamespace(text="🛠 Починить с ИИ"),
            SimpleNamespace(data="rep:open:main"),
            SimpleNamespace(data="rep:open:status"),
            SimpleNamespace(data="rep:open:p.bad.0"),
            SimpleNamespace(data="rep:ai:p.bad.0"),
            SimpleNamespace(data="rep:applyyes:p.bad.0:switch_cpu_render"),
            SimpleNamespace(data="rep:restart:p.bad.0"),
            SimpleNamespace(data="rep:ytdlp:main"),
            SimpleNamespace(data="rep:clean:main"),
            SimpleNamespace(data="rep:cleanyes:main"),
            SimpleNamespace(data="rep:info:main"),
            SimpleNamespace(data="rcard:retention"),
            SimpleNamespace(data="rcard:rsel:0"),
            SimpleNamespace(data="rset:retention"),
            SimpleNamespace(data="rset:rsel:1"),
        ]

        async def scenario():
            for ev in new_events:
                stranger = await mw(
                    handler, ev, {"event_from_user": SimpleNamespace(id=999)}
                )
                self.assertIsNone(stranger, f"чужой прошёл: {ev}")
            for ev in new_events:
                allowed = await mw(
                    handler, ev, {"event_from_user": SimpleNamespace(id=111)}
                )
                self.assertEqual(allowed, "ok", f"свой заблокирован: {ev}")

        asyncio.run(scenario())
        self.assertEqual(len(allowed_calls), len(new_events))

    def test_graceful_unavailable_studio_for_service_actions(self) -> None:
        down = FakeDownStudio()

        async def scenario():
            msg, _bot = _make_message("/repair")
            await bot_handlers.cmd_repair(msg, studio=down)
            text = msg.answer.await_args.args[0]
            self.assertIn("Починка и обслуживание", text)
            self.assertIn("Статус API: offline", text)
            self.assertTrue(STUDIO_UNAVAILABLE_MESSAGE in text)

            # AI repair start при недоступном Studio
            cb_ai, _m, bot_ai = _make_callback("rep:ai:main")
            await bot_handlers.on_callback(
                cb_ai, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            ai_text = _last_edit_text(bot_ai)
            self.assertIn("Не удалось запустить диагностику ИИ", ai_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, ai_text)

            # yt-dlp
            cb_yt, _m, bot_yt = _make_callback("rep:ytdlp:main")
            await bot_handlers.on_callback(
                cb_yt, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            yt_text = _last_edit_text(bot_yt)
            self.assertIn("Не удалось обновить yt-dlp", yt_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, yt_text)

            # temp
            cb_clean, _m, bot_clean = _make_callback("rep:cleanyes:main")
            await bot_handlers.on_callback(
                cb_clean, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            clean_text = _last_edit_text(bot_clean)
            self.assertIn("Не удалось очистить временные файлы", clean_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, clean_text)

            # диагностика ПК
            cb_info, _m, bot_info = _make_callback("rep:info:main")
            await bot_handlers.on_callback(
                cb_info, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            info_text = _last_edit_text(bot_info)
            self.assertIn("Подробная диагностика ПК", info_text)
            self.assertIn("Статус API: offline", info_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, info_text)

            # перезапуск
            cb_restart, _m, bot_restart = _make_callback("rep:restart:p.bad.0")
            await bot_handlers.on_callback(
                cb_restart, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            restart_text = _last_edit_text(bot_restart)
            self.assertIn("Не удалось перезапустить проект", restart_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, restart_text)

            # выбор залипалки в настройках при недоступном API: fallback на встроенные стили
            cb_ret, _m, bot_ret = _make_callback("rset:retention")
            await bot_handlers.on_callback(
                cb_ret, worker=None, bot_cfg=self.bot_cfg, sysinfo=self.sysinfo, studio=down
            )
            ret_text = _last_edit_text(bot_ret)
            self.assertIn("Залипалка по умолчанию", ret_text)
            self.assertIn("Побег из колец", ret_text)
            self.assertIn(STUDIO_UNAVAILABLE_MESSAGE, ret_text)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main(verbosity=2)
