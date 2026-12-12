"""Офлайн-тесты AI-помощника: санитизация, клиент Worker и API действий."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from core import ai_assistant
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager

GOOD_DIAG = {
    "title": "Не хватает VRAM",
    "explanation": "Модель не помещается в память видеокарты.",
    "actions": ["switch_whisper_small", "unknown_action", "clear_cache", "switch_whisper_small"],
    "remaining": 7,
}


class _FakeResponse:
    def __init__(self, status_code: int = 200, data: dict | None = None) -> None:
        self.status_code = status_code
        self._data = data or {}

    def json(self) -> dict:
        if self.status_code >= 400 and not self._data:
            raise ValueError("no json")
        return self._data


class _FakeClient:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.payloads: list[dict] = []

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def post(self, _url: str, json: dict | None = None) -> _FakeResponse:
        self.payloads.append(json or {})
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _patch_client(response: _FakeResponse | Exception):
    holder = _FakeClient(response)

    def _factory(*_args, **_kwargs):
        return holder

    return mock.patch.object(ai_assistant.httpx, "Client", _factory), holder


class TestSanitize(unittest.TestCase):
    def test_masks_user_paths_and_tokens(self) -> None:
        raw = (
            r"Путь C:\Users\Ivan\AppData\Local\boCut\studio.db "
            "AQ.Ab8RN6LioqXwErTyUiOpAsDfGhJkLzXc "
            "AIzaSyA1234567890abcdefghijklmnop "
            "Bearer abcdef1234567890 "
            "ghp_1234567890abcdefghijklmnopqrstuvwxyz "
            "bot123456:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
        )
        out = ai_assistant.sanitize_for_ai(raw)
        self.assertNotIn("Ivan", out)
        self.assertIn(r"C:\Users\<user>", out)
        self.assertNotIn("AQ.Ab8", out)
        self.assertNotIn("AIzaSy", out)
        self.assertNotIn("Bearer abc", out)
        self.assertNotIn("ghp_", out)
        self.assertNotIn("bot123456:", out)
        self.assertIn("<hidden>", out)

    def test_truncates_long_log_tail(self) -> None:
        raw = "old\n" * 5000 + "ПОСЛЕДНЯЯ СТРОКА"
        out = ai_assistant.sanitize_for_ai(raw, max_chars=6000)
        self.assertLessEqual(len(out), 6005)
        self.assertTrue(out.endswith("ПОСЛЕДНЯЯ СТРОКА"))
        self.assertTrue(out.startswith("…"))


class TestAiClient(unittest.TestCase):
    def test_diagnose_parses_and_filters_actions(self) -> None:
        patch, holder = _patch_client(_FakeResponse(200, GOOD_DIAG))
        with patch:
            result = ai_assistant.diagnose_error(
                "CUDA out of memory",
                ["строка 1", "строка 2"],
                {"os": "Windows"},
                proxy_url="https://worker.test",
            )
        self.assertEqual(result["title"], "Не хватает VRAM")
        self.assertEqual(result["actions"], ["switch_whisper_small", "clear_cache"])
        self.assertEqual(result["remaining"], 7)
        body = holder.payloads[0]
        self.assertIn("CUDA out of memory", body["error"])
        self.assertEqual(body["app_version"], ai_assistant.APP_VERSION)

    def test_rate_limit_429(self) -> None:
        patch, _ = _patch_client(_FakeResponse(429))
        with patch, self.assertRaises(ai_assistant.AIAssistantError) as ctx:
            ai_assistant.diagnose_error("err", [], {})
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("часовой лимит", str(ctx.exception))

    def test_bad_gateway_502(self) -> None:
        patch, _ = _patch_client(_FakeResponse(502))
        with patch, self.assertRaises(ai_assistant.AIAssistantError) as ctx:
            ai_assistant.diagnose_error("err", [], {})
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("временно недоступен", str(ctx.exception))

    def test_connect_error(self) -> None:
        patch, _ = _patch_client(httpx.ConnectError("no network"))
        with patch, self.assertRaises(ai_assistant.AIAssistantError) as ctx:
            ai_assistant.generate_clip_copy("достаточно длинный текст клипа для генерации")
        self.assertIn("временно недоступен", str(ctx.exception))

    def test_clip_copy_response(self) -> None:
        payload = {
            "hooks": ["Хук 1", "Хук 2", "Хук 3", "Хук 4"],
            "title": "Заголовок",
            "description": "Описание",
            "hashtags": ["#shorts", "reels"],
            "remaining": 5,
        }
        patch, holder = _patch_client(_FakeResponse(200, payload))
        with patch:
            result = ai_assistant.generate_clip_copy("текст клипа " * 10)
        self.assertEqual(result["hooks"], ["Хук 1", "Хук 2", "Хук 3"])
        self.assertEqual(result["title"], "Заголовок")
        self.assertEqual(result["description"], "Описание")
        self.assertEqual(result["hashtags"], ["#shorts", "reels"])
        self.assertEqual(result["remaining"], 5)
        self.assertIn("transcript", holder.payloads[0])


class TestAiApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.manager = JobManager(self.db)
        self.addCleanup(self.manager.stop_all_active_processes)
        app = studio_app.create_app(
            db=self.db,
            job_manager=self.manager,
            web_dist=self.tmp,
            api_token="tok",
        )
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"X-API-Token": "tok"}

    def test_unknown_action_is_rejected(self) -> None:
        resp = self.client.post(
            "/api/ai/action",
            headers=self.headers,
            json={"action_id": "run_shell_command"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_switch_whisper_small(self) -> None:
        with mock.patch.object(studio_app, "save_settings_payload") as save:
            resp = self.client.post(
                "/api/ai/action",
                headers=self.headers,
                json={"action_id": "switch_whisper_small"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        save.assert_called_once_with({"WHISPER_MODEL": "small"})

    def test_disable_retention_updates_project_config(self) -> None:
        proj = self.db.create_project(
            "p",
            "src.mp4",
            "video",
            {"crop_mode": "split", "retention_enabled": True, "retention_preset": "ring_escape"},
        )
        resp = self.client.post(
            "/api/ai/action",
            headers=self.headers,
            json={"action_id": "disable_retention", "job_id": proj["id"]},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        cfg = self.db.get_project(proj["id"])["config"]
        self.assertFalse(cfg["retention_enabled"])
        self.assertEqual(cfg["retention_preset"], "")

    def test_change_storage_dir_returns_flag(self) -> None:
        resp = self.client.post(
            "/api/ai/action",
            headers=self.headers,
            json={"action_id": "change_storage_dir"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json().get("open_settings_storage"))

    def test_clear_cache_uses_safe_cache(self) -> None:
        with mock.patch(
            "studio.server.app.source_cache.clear_source_cache",
            return_value={"cleared_count": 1, "freed_bytes": 2048},
        ) as clear:
            resp = self.client.post(
                "/api/ai/action",
                headers=self.headers,
                json={"action_id": "clear_cache"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(clear.called)


if __name__ == "__main__":
    unittest.main()
