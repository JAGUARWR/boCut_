"""Офлайн-тесты AI-помощника: санитизация, клиент прокси и API действий."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from core import ai_assistant, pipeline
from core.transcriber import Word
from studio.server import app as studio_app
from studio.server import config_bridge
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
    def __init__(self, response: _FakeResponse | Exception, init_kwargs: dict | None = None) -> None:
        self._response = response
        self.payloads: list[dict] = []
        self.init_kwargs = dict(init_kwargs or {})
        self.headers = dict(self.init_kwargs.get("headers") or {})
        self.trust_env = self.init_kwargs.get("trust_env")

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

    def _factory(*_args, **kwargs):
        holder.init_kwargs = dict(kwargs)
        holder.headers = dict(kwargs.get("headers") or {})
        holder.trust_env = kwargs.get("trust_env")
        return holder

    return mock.patch.object(ai_assistant.httpx, "Client", _factory), holder


class _ClientSequence:
    """Возвращает заранее заданные ответы/ошибки для последовательных Client()."""

    def __init__(self, outcomes: list[_FakeResponse | Exception]) -> None:
        self.outcomes = outcomes
        self.clients: list[_FakeClient] = []

    def __call__(self, *_args, **kwargs):
        index = min(len(self.clients), len(self.outcomes) - 1)
        client = _FakeClient(self.outcomes[index], kwargs)
        self.clients.append(client)
        return client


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
        self.assertIn("12 запросов/час", str(ctx.exception))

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


class TestSelectMoments(unittest.TestCase):
    def test_formats_segments_and_filters_moments(self) -> None:
        payload = {
            "moments": [
                {"start": 0.0, "end": 10.0, "title": "Яркий момент", "hook": "Хук", "score": 74, "reason": "смешно"},
                {"start": 5.0, "end": 15.0, "title": "Пересечение", "hook": "h2", "score": 60},
                {"start": 20.0, "end": 18.0, "title": "Битые таймкоды"},
                {"start": -3.0, "end": 4.0, "title": "Отрицательный старт"},
            ],
            "remaining": 9,
            "limit": 12,
        }
        patch, holder = _patch_client(_FakeResponse(200, payload))
        with patch:
            result = ai_assistant.select_moments_with_ai(
                [
                    {"start": 0.04, "end": 1.54, "text": "Привет"},
                    {"start": 2.0, "end": 4.0, "text": "Мир"},
                ],
                num_clips=3,
            )
        transcript = holder.payloads[0]["transcript"]
        self.assertIn("[0.0-4.0] Привет Мир", transcript)
        self.assertEqual(result["limit"], 12)
        self.assertEqual(result["remaining"], 9)
        self.assertEqual(len(result["moments"]), 1)
        moment = result["moments"][0]
        self.assertEqual(moment["title"], "Яркий момент")
        self.assertEqual(moment["hook"], "Хук")
        self.assertEqual(moment["reason"], "смешно")
        self.assertEqual(moment["score"], 74.0)
        self.assertEqual(moment["end"], 4.0)

    def test_select_moments_rate_limit(self) -> None:
        patch, _ = _patch_client(_FakeResponse(429))
        with patch, self.assertRaises(ai_assistant.AIAssistantError) as ctx:
            ai_assistant.select_moments_with_ai([{"start": 0, "end": 5, "text": "текст"}])
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("12 запросов/час", str(ctx.exception))

    def test_short_moment_expands_to_min_duration(self) -> None:
        payload = {
            "moments": [{"start": 20.0, "end": 26.0, "title": "Панчлайн", "score": 90}],
            "remaining": 11,
            "limit": 12,
        }
        segments = [
            {"start": float(i * 5), "end": float(i * 5 + 5), "text": f"фраза {i}"}
            for i in range(10)
        ]
        patch, _ = _patch_client(_FakeResponse(200, payload))
        with patch:
            result = ai_assistant.select_moments_with_ai(
                segments,
                num_clips=3,
                min_duration=25,
                max_duration=60,
            )
        self.assertEqual(len(result["moments"]), 1)
        moment = result["moments"][0]
        duration = moment["end"] - moment["start"]
        self.assertGreaterEqual(duration, 25)
        self.assertLessEqual(duration, 60)
        self.assertEqual(moment["start"] % 5, 0)
        self.assertEqual(moment["end"] % 5, 0)

    def test_long_moment_is_trimmed_to_max_duration(self) -> None:
        payload = {
            "moments": [{"start": 0.0, "end": 95.0, "title": "Слишком длинный", "score": 80}],
            "remaining": 10,
            "limit": 12,
        }
        segments = [
            {"start": float(i * 10), "end": float(i * 10 + 10), "text": f"фраза {i}"}
            for i in range(10)
        ]
        patch, _ = _patch_client(_FakeResponse(200, payload))
        with patch:
            result = ai_assistant.select_moments_with_ai(
                segments,
                num_clips=3,
                min_duration=25,
                max_duration=60,
            )
        self.assertEqual(len(result["moments"]), 1)
        moment = result["moments"][0]
        duration = moment["end"] - moment["start"]
        self.assertLessEqual(duration, 60)
        self.assertGreaterEqual(duration, 25)
        self.assertEqual(moment["end"] % 10, 0)

    def test_two_short_moments_expand_without_overlap(self) -> None:
        payload = {
            "moments": [
                {"start": 10.0, "end": 16.0, "title": "Первый", "score": 90},
                {"start": 30.0, "end": 36.0, "title": "Второй", "score": 85},
            ],
            "remaining": 10,
            "limit": 12,
        }
        segments = [
            {"start": float(i * 5), "end": float(i * 5 + 5), "text": f"фраза {i}"}
            for i in range(12)
        ]
        patch, _ = _patch_client(_FakeResponse(200, payload))
        with patch:
            result = ai_assistant.select_moments_with_ai(
                segments,
                num_clips=3,
                min_duration=25,
                max_duration=60,
            )
        moments = result["moments"]
        self.assertEqual(len(moments), 2)
        for moment in moments:
            self.assertGreaterEqual(moment["end"] - moment["start"], 25)
            self.assertLessEqual(moment["end"] - moment["start"], 60)
        self.assertLessEqual(moments[0]["end"], moments[1]["start"] + 0.2)

    def test_long_transcript_is_merged_into_blocks(self) -> None:
        segments = [
            {"start": float(i * 3), "end": float(i * 3 + 3), "text": f"фраза {i}"}
            for i in range(20)
        ]
        patch, holder = _patch_client(_FakeResponse(200, {"moments": [], "remaining": 12}))
        with patch:
            ai_assistant.select_moments_with_ai(segments, num_clips=3, min_duration=25, max_duration=60)
        lines = holder.payloads[0]["transcript"].splitlines()
        self.assertEqual(len(lines), 5)
        self.assertTrue(lines[0].startswith("[0.0-12.0]"))
        for line in lines:
            start, end = line[1 : line.index("]")].split("-")
            self.assertLessEqual(float(end) - float(start), 15)


class TestPipelineAiMoments(unittest.TestCase):
    def _config(self):
        return SimpleNamespace(
            search_engine="ai",
            ai_count=2,
            clip_len=45.0,
            source_mode="video",
            smart_fill_mode="strict",
        )

    def _words(self) -> list[Word]:
        return [
            Word(text="Начало", start=0.0, end=2.0),
            Word(text="истории", start=2.1, end=4.0),
            Word(text="Финал", start=5.0, end=7.0),
        ]

    def test_ai_moments_get_hook_without_local_fallback(self) -> None:
        ai_result = {
            "moments": [
                {"start": 0.0, "end": 6.0, "title": "История", "hook": "Смотри до конца", "score": 80, "reason": "инсайт"}
            ],
            "remaining": 10,
            "limit": 12,
        }
        logs: list[str] = []
        progress: list[tuple[str, float | None]] = []
        with (
            mock.patch("core.ai_assistant.select_moments_with_ai", return_value=ai_result) as select,
            mock.patch("core.local_analyze.find_local", side_effect=AssertionError("нельзя фолбэкать")),
        ):
            candidates, used_smart = pipeline._find_moment_candidates(
                self._words(),
                10.0,
                self._config(),
                Path("video.mp4"),
                on_progress=lambda stage, frac: progress.append((stage, frac)),
                log=logs.append,
            )
        select.assert_called_once()
        self.assertEqual(select.call_args.kwargs["min_duration"], 30)
        self.assertEqual(select.call_args.kwargs["max_duration"], 60)
        self.assertTrue(used_smart)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].hook_text, "Смотри до конца")
        self.assertEqual(candidates[0].parts.get("engine"), "ai")
        self.assertIn("инсайт", candidates[0].parts.get("reason", ""))
        self.assertTrue(any("[50%] AI-отбор моментов" in line for line in logs))
        self.assertTrue(any("[60%] AI-отбор завершён" in line for line in logs))
        self.assertIn(("Моменты найдены (AI)…", 0.6), progress)

    def test_ai_rate_limit_stops_without_local_fallback(self) -> None:
        with (
            mock.patch(
                "core.ai_assistant.select_moments_with_ai",
                side_effect=ai_assistant.AIAssistantError(
                    "Достигнут лимит ИИ (12 запросов/час).", status=429
                ),
            ),
            mock.patch("core.local_analyze.find_local") as fallback,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                pipeline._find_moment_candidates(
                    self._words(),
                    10.0,
                    self._config(),
                    Path("video.mp4"),
                    on_progress=lambda *_a: None,
                    log=lambda _m: None,
                )
        self.assertIn("12 запросов/час", str(ctx.exception))
        self.assertFalse(fallback.called)


class TestClientTransport(unittest.TestCase):
    def test_client_id_is_stable_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(ai_assistant.runtime, "user_data_dir", return_value=Path(tmp)),
                mock.patch.object(ai_assistant, "_CLIENT_ID_CACHE", ""),
            ):
                first = ai_assistant.get_client_id()
                with mock.patch.object(ai_assistant, "_CLIENT_ID_CACHE", ""):
                    second = ai_assistant.get_client_id()
            self.assertEqual(first, second)
            self.assertTrue(first)
            self.assertEqual((Path(tmp) / "ai_client_id.txt").read_text(encoding="utf-8").strip(), first)

    def test_client_id_header_is_sent(self) -> None:
        patch, holder = _patch_client(_FakeResponse(200, GOOD_DIAG))
        with mock.patch.dict(os.environ, {"AI_CLIENT_ID": "test-client-id"}), patch:
            ai_assistant.diagnose_error("err", [], {})
        self.assertEqual(holder.headers.get("X-BoCut-Client-Id"), "test-client-id")
        self.assertIn("X-BoCut-Client", holder.headers)

    def test_retries_without_env_on_proxy_error(self) -> None:
        for error in (httpx.ProxyError("bad proxy"), httpx.ConnectTimeout("timeout")):
            with self.subTest(error=type(error).__name__):
                sequence = _ClientSequence([error, _FakeResponse(200, GOOD_DIAG)])
                with mock.patch.object(ai_assistant.httpx, "Client", sequence):
                    result = ai_assistant.diagnose_error("err", [], {})
                self.assertEqual(result["title"], GOOD_DIAG["title"])
                self.assertEqual([client.trust_env for client in sequence.clients], [True, False])


class TestProxyUrlMigration(unittest.TestCase):
    LEGACY = "https://cold-firefly-7e8c.jaguarwrlol77.workers.dev"

    def test_normalize_replaces_legacy_worker(self) -> None:
        self.assertEqual(ai_assistant.normalize_proxy_url(self.LEGACY), ai_assistant.DEFAULT_AI_PROXY_URL)
        self.assertEqual(ai_assistant.normalize_proxy_url(self.LEGACY + "/"), ai_assistant.DEFAULT_AI_PROXY_URL)
        self.assertEqual(
            ai_assistant.normalize_proxy_url("https://example.com/proxy/"),
            "https://example.com/proxy",
        )

    def test_settings_load_migrates_saved_legacy_proxy(self) -> None:
        previous = os.environ.get("AI_PROXY_URL")
        self.addCleanup(
            lambda: os.environ.__setitem__("AI_PROXY_URL", previous)
            if previous is not None
            else os.environ.pop("AI_PROXY_URL", None)
        )
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"AI_PROXY_URL={self.LEGACY}\n", encoding="utf-8")
            settings = config_bridge.get_masked_settings(env_path)
            self.assertEqual(settings["AI_PROXY_URL"], ai_assistant.DEFAULT_AI_PROXY_URL)
            self.assertIn("AI_PROXY_URL=https://bocut-ai-proxy.vercel.app", env_path.read_text(encoding="utf-8"))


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
