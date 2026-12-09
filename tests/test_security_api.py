"""Тесты безопасности локального сервера boCut Studio: X-API-Token, CORS, Host, CSRF, HttpOnly-cookie, маскировка."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.server import app as studio_app  # noqa: E402
from studio.server import auth as server_auth  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestSecurityApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.token = "test-secret-token-xyz-1234567890"
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "no_dist",
            api_token=self.token,
            server_port=8765,
        )
        self.anon_client = TestClient(self.app)
        self.auth_client = TestClient(self.app, headers={"X-API-Token": self.token})

    def tearDown(self):
        self._tmp.cleanup()

    def test_requires_token_for_api_endpoints_and_rejects_wrong_token(self):
        for ep in ("/api/ping", "/api/health", "/api/settings", "/api/projects"):
            r_missing = self.anon_client.get(ep)
            self.assertEqual(r_missing.status_code, 401, f"{ep} без токена вернул {r_missing.status_code}")
            self.assertEqual(r_missing.json(), {"detail": "Unauthorized"})

            r_bad = self.anon_client.get(ep, headers={"X-API-Token": "wrong-token"})
            self.assertEqual(r_bad.status_code, 401, f"{ep} с неверным токеном вернул {r_bad.status_code}")
            self.assertEqual(r_bad.json(), {"detail": "Unauthorized"})

    def test_cors_blocks_wildcard_and_evil_origin(self):
        r = self.anon_client.get(
            "/api/health",
            headers={"Origin": "https://evil.example", "X-API-Token": self.token},
        )
        self.assertEqual(r.status_code, 200)
        acao = r.headers.get("access-control-allow-origin")
        self.assertNotEqual(acao, "*")
        self.assertNotEqual(acao, "https://evil.example")
        self.assertIsNone(acao)

        r_pre = self.anon_client.options(
            "/api/settings",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        acao_pre = r_pre.headers.get("access-control-allow-origin")
        self.assertNotEqual(acao_pre, "*")
        self.assertNotEqual(acao_pre, "https://evil.example")

    def test_dns_rebinding_host_and_cross_site_csrf_blocked_with_403(self):
        r_host = self.anon_client.get(
            "/api/health",
            headers={"Host": "evil.example", "X-API-Token": self.token},
        )
        self.assertEqual(r_host.status_code, 403)

        r_csrf = self.anon_client.get(
            "/api/health",
            headers={"Sec-Fetch-Site": "cross-site", "X-API-Token": self.token},
        )
        self.assertEqual(r_csrf.status_code, 403)

        r_post_csrf = self.anon_client.post(
            "/api/projects",
            headers={"Sec-Fetch-Site": "cross-site", "X-API-Token": self.token},
            json={"source": "x.mp4"},
        )
        self.assertEqual(r_post_csrf.status_code, 403)

    def test_auth_session_cookie_allows_media_get_but_not_settings_or_mutations(self):
        # Выдаём сессионную HttpOnly; SameSite=Strict cookie через /api/auth/session
        r_sess = self.auth_client.post("/api/auth/session")
        self.assertEqual(r_sess.status_code, 200)
        set_cookie = r_sess.headers.get("set-cookie", "")
        self.assertIn("bocut_session=", set_cookie)
        self.assertIn("httponly", set_cookie.lower())
        self.assertIn("samesite=strict", set_cookie.lower())

        # Новый клиент только с cookie (без заголовка X-API-Token):
        # 1) GET медиа (/api/retention/preview/...) работает по cookie
        cookie_only = TestClient(self.app, cookies={"bocut_session": self.token})
        r_media = cookie_only.get("/api/retention/preview/ring_escape?size=thumb")
        self.assertEqual(r_media.status_code, 200)
        self.assertTrue(r_media.content.startswith(b"\x89PNG"))

        # 2) Чувствительные JSON и мутации по-прежнему требуют X-API-Token
        self.assertEqual(cookie_only.get("/api/settings").status_code, 401)
        self.assertEqual(cookie_only.get("/api/health").status_code, 401)
        self.assertEqual(cookie_only.post("/api/settings", json={"PERFORMANCE_MODE": "max"}).status_code, 401)

    def test_auth_session_cookie_allows_retention_media_for_video_tag(self):
        # Регрессия (аудит C-1): <video src="/api/retentions/<file>"> в живом превью
        # «Фулл + Залипалка» не может отправить X-API-Token, поэтому файл залипалки
        # должен отдаваться по HttpOnly-cookie, иначе вместо превью чёрный прямоугольник.
        self.assertTrue(server_auth.is_cookie_media_route("GET", "/api/retentions/x.mp4"))
        self.assertTrue(server_auth.is_cookie_media_route("HEAD", "/api/retentions/x.mp4"))
        self.assertFalse(server_auth.is_cookie_media_route("POST", "/api/retentions/x.mp4"))

        ret_dir = self.tmp / "retentions_media"
        ret_dir.mkdir(parents=True, exist_ok=True)
        (ret_dir / "parkour.mp4").write_bytes(b"0123456789ABCDEF")

        cookie_only = TestClient(self.app, cookies={"bocut_session": self.token})
        with mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            r_ok = cookie_only.get("/api/retentions/parkour.mp4")
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.content, b"0123456789ABCDEF")

        # Без cookie и без заголовка маршрут по-прежнему закрыт.
        with mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            self.assertEqual(self.anon_client.get("/api/retentions/parkour.mp4").status_code, 401)
            self.assertEqual(cookie_only.delete("/api/retentions/parkour.mp4").status_code, 401)

    def test_open_url_allowlist_rejects_unknown_hosts(self):
        # Аудит M-8: /api/open-url открывает только хосты из allowlist.
        with mock.patch("webbrowser.open") as m_open:
            for bad in (
                "https://evil.example/steal",
                "https://donationalerts.com.evil.example/r/x",
                "file:///C:/Windows/system.ini",
            ):
                r_bad = self.auth_client.post("/api/open-url", json={"url": bad})
                self.assertEqual(r_bad.status_code, 400, bad)
            m_open.assert_not_called()

            r_ok = self.auth_client.post(
                "/api/open-url", json={"url": "https://www.donationalerts.com/r/bobipubg77"}
            )
            self.assertEqual(r_ok.status_code, 200)
            m_open.assert_called_once_with("https://www.donationalerts.com/r/bobipubg77")

    def test_settings_masks_all_secrets_and_preserves_them_on_resave(self):
        env_file = self.tmp / ".env"
        env_file.write_text(
            "DASHSCOPE_API_KEY=sk-real-secret-dash-9988\n"
            "TG_BOT_TOKEN=123456:ABC-REAL-BOT-TOKEN-7766\n"
            "BOT_TOKEN=987654:XYZ-ALIAS-BOT-3322\n"
            "OPENAI_API_KEY=sk-openai-real-5544\n"
            "ZERNIO_API_KEY=zk_live_real_1122\n"
            "PERFORMANCE_MODE=auto\n",
            encoding="utf-8",
        )
        with (
            mock.patch.object(studio_app.runtime, "env_path", return_value=env_file),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            # Убираем возможные переменные из окружения процесса, чтобы читал наш temp .env
            for k in ("DASHSCOPE_API_KEY", "TG_BOT_TOKEN", "BOT_TOKEN", "OPENAI_API_KEY", "ZERNIO_API_KEY"):
                os.environ.pop(k, None)

            r_get = self.auth_client.get("/api/settings")
            self.assertEqual(r_get.status_code, 200)
            body_text = r_get.text
            for raw_secret in ("sk-real-secret-dash-9988", "ABC-REAL-BOT-TOKEN-7766", "XYZ-ALIAS-BOT-3322", "sk-openai-real-5544", "zk_live_real_1122"):
                self.assertNotIn(raw_secret, body_text)

            s = r_get.json()["settings"]
            self.assertEqual(s["DASHSCOPE_API_KEY"], "••••9988")
            self.assertEqual(s["TG_BOT_TOKEN"], "••••7766")
            self.assertEqual(s["BOT_TOKEN"], "••••3322")
            self.assertEqual(s["OPENAI_API_KEY"], "••••5544")
            self.assertEqual(s["ZERNIO_API_KEY"], "••••1122")
            self.assertTrue(s["DASHSCOPE_API_KEY_configured"])
            self.assertTrue(s["TG_BOT_TOKEN_configured"])

            # Повторное сохранение с замаскированными значениями не портит реальные ключи
            r_put = self.auth_client.post(
                "/api/settings",
                json={
                    "DASHSCOPE_API_KEY": s["DASHSCOPE_API_KEY"],
                    "TG_BOT_TOKEN": s["TG_BOT_TOKEN"],
                    "ZERNIO_API_KEY": "",
                    "PERFORMANCE_MODE": "balanced",
                },
            )
            self.assertEqual(r_put.status_code, 200)
            raw_after = env_file.read_text(encoding="utf-8")
            self.assertIn("sk-real-secret-dash-9988", raw_after)
            self.assertIn("123456:ABC-REAL-BOT-TOKEN-7766", raw_after)
            self.assertIn("zk_live_real_1122", raw_after)
            self.assertIn("PERFORMANCE_MODE=balanced", raw_after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
