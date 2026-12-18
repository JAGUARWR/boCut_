"""Offline tests for Studio, Telegram and repair boundaries."""
import asyncio
import logging
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from aiogram.exceptions import TelegramBadRequest

from bot import handlers, keyboards, worker
from bot.studio_client import StudioApiError, StudioClient
from studio.server import repair, tg_export
from utils.diagnostics import SafeFormatter


class TelegramAudit(unittest.TestCase):
    def client(self, handler):
        return StudioClient("http://studio.invalid", "secret123", transport=httpx.MockTransport(handler))

    def test_redirect_never_forwards_token_and_invalid_json_is_not_success(self):
        requests = []

        def redirect(req):
            requests.append(req)
            return httpx.Response(307, headers={"Location": "http://other.invalid/"})

        with self.assertRaises(StudioApiError):
            self.client(redirect)._sync_request("POST", "/test")
        self.assertEqual(len(requests), 1)
        for response in (httpx.Response(200, text="html"), httpx.Response(403, text="secret123")):
            with self.assertRaises(StudioApiError) as error:
                self.client(lambda req, response=response: response)._sync_request("GET", "/test")
            self.assertNotIn("secret123", str(error.exception))

    def test_failed_download_preserves_previous_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "clip.mp4"
            dest.write_bytes(b"old")
            for code in (404, 200, 307):
                client = self.client(lambda req, code=code: httpx.Response(code))
                with self.assertRaises(StudioApiError):
                    client._download_clip_sync("1", dest)
                self.assertEqual(dest.read_bytes(), b"old")
                self.assertEqual(list(dest.parent.iterdir()), [dest])
            self.client(lambda req: httpx.Response(200, content=b"new"))._download_clip_sync("1", dest)
            self.assertEqual(dest.read_bytes(), b"new")

    def test_log_formatter_masks_proxy_and_telegram_httpx_url(self):
        record = logging.makeLogRecord({"msg": "http://u:pass@proxy/ https://example.invalid/bot123456789:abcdefghijklm/sendDocument"})
        text = SafeFormatter().format(record)
        self.assertNotIn("pass", text)
        self.assertNotIn("abcdefghijklm", text)

    def test_delete_prompt_and_legacy_video(self):
        msg = AsyncMock()
        callback = SimpleNamespace(message=msg, answer=AsyncMock())
        msg.answer_document.side_effect = TelegramBadRequest(method=Mock(), message="wrong type of file")
        with patch.object(handlers, "_projects_db") as factory:
            db = factory.return_value
            db.get_tg_project.return_value = {"name": "Demo"}
            db.list_tg_project_clips.return_value = [{"file_id": "old"}]
            button = keyboards.project_actions_keyboard(4, 2).inline_keyboard[0][0]
            asyncio.run(handlers._project_callback(callback, button.callback_data.split(":")))
            db.delete_tg_project.assert_not_called()
            confirm = msg.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(confirm.callback_data, "pdel:4:2")
            self.assertIn("Удалить", confirm.text)
            asyncio.run(handlers._project_callback(callback, ["pj", "4", "2"]))
            msg.answer_document.assert_awaited_once()
            msg.answer_video.assert_awaited_once_with(video="old", caption="")

    def test_export_cancel_after_compression_does_not_send_document(self):
        ev = threading.Event()
        client = Mock()
        factory = Mock()
        factory.return_value.__enter__ = Mock(return_value=client)
        factory.return_value.__exit__ = Mock(return_value=False)
        db = Mock()
        db.create_tg_project.return_value = {"id": 1, "tag": "demo"}
        exp = tg_export.TgExporter(db, factory)
        exp._cancels["j"] = ev
        state = exp._jobs["j"] = {"items": [{}], "status": "running", "failed": 0, "done": 0}

        def compress(path, duration, directory):
            ev.set()
            return path, False

        with tempfile.TemporaryDirectory() as tmp, patch.object(tg_export.paths, "TEMP_DIR", Path(tmp)), \
                patch.object(tg_export, "_tg_request_json") as send, \
                patch.object(tg_export, "_prepare_upload_file", side_effect=compress):
            exp._run_export("j", "p", "n", "42", "tok", [{"id": "c", "mp4_path": "ignored"}], "")
            self.assertEqual(state["status"], "cancelled")
            self.assertEqual([call.args[2] for call in send.call_args_list], ["sendMessage"])

    def test_failure_does_not_get_overwritten_by_success(self):
        bot = AsyncMock()
        cfg = SimpleNamespace(max_upload_mb=1, auto_clean=False)
        w = worker.Worker(bot, cfg, Mock())
        job = worker.Job(SimpleNamespace(mode="local", ai_count=1), 1)
        job.failed = 1
        job.last_error = "upload failed"
        with patch.object(worker.runtime, "render_lock"), \
                patch.object(worker, "run_job", return_value=SimpleNamespace(paths=["c"])):
            asyncio.run(w._process(job))
        self.assertIn("upload failed", bot.edit_message_text.await_args.args[0])

    def test_repair_does_not_match_unrelated_command_lines(self):
        with patch.object(repair.sys, "platform", "win32"), patch.object(repair.subprocess, "run") as run:
            run.return_value.stdout = "0"
            repair._kill_orphaned_bocut_tools()
        script = run.call_args.args[0][-1]
        self.assertIn("!$parent", script)
        self.assertIn("$allowed -contains $_.ExecutablePath", script)
        self.assertNotIn("CommandLine", script)

    def test_repair_thread_start_failure_is_retryable(self):
        with patch.object(repair, "_REPAIR_STATE", dict(repair._REPAIR_STATE)), \
                patch.object(threading.Thread, "start", side_effect=RuntimeError("busy")):
            status = repair.start_system_repair(None)
            self.assertFalse(status["running"])
            self.assertEqual(status["error"], "busy")
