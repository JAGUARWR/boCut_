"""Тесты автопостинга через zernio CLI: парсинг, сессия, юникод, отложка, реестр.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_bot_publish -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import clips_store, keyboards as kb  # noqa: E402
from core import ai, publisher  # noqa: E402


def _proc(stdout: str, returncode: int = 0):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")


class TestPublisherAccounts(unittest.TestCase):
    def setUp(self):
        publisher._accounts_cache = None

    def tearDown(self):
        publisher._accounts_cache = None

    def test_parse_and_cache(self):
        payload = json.dumps({"accounts": [
            {"_id": "a1", "platform": "instagram", "username": "poli", "isActive": True},
            {"_id": "a2", "platform": "youtube", "username": "jaguar", "isActive": True},
        ]})
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                mock.patch.object(publisher, "_cli_config_key", return_value=""), \
                mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                mock.patch.object(publisher.subprocess, "run", return_value=_proc(payload)) as run:
            accounts = publisher.list_accounts(force_refresh=True)
            self.assertEqual([a["_id"] for a in accounts], ["a1", "a2"])
            self.assertEqual(run.call_count, 1)
            publisher.list_accounts()
            self.assertEqual(run.call_count, 1)  # кэш
            publisher.list_accounts(force_refresh=True)
            self.assertEqual(run.call_count, 2)
            # По умолчанию выбирается только Instagram (Reels)
            ids = publisher.account_ids_for()
            self.assertEqual(ids, {"instagram": ["a1"]})
            self.assertEqual([a["_id"] for a in publisher.instagram_accounts()], ["a1"])

    def test_expired_session_message(self):
        payload = json.dumps({"error": True, "message": 'No API key configured. Run "zernio auth:set".'})
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                mock.patch.object(publisher, "_cli_config_key", return_value=""), \
                mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                mock.patch.object(publisher.subprocess, "run", return_value=_proc(payload, 1)):
            with self.assertRaises(publisher.SessionExpiredError) as ctx:
                publisher.list_accounts(force_refresh=True)
        self.assertIn("ZERNIO_API_KEY", str(ctx.exception))

    def test_missing_binary_and_key_error(self):
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                mock.patch.object(publisher, "_cli_config_key", return_value=None), \
                mock.patch.object(publisher.shutil, "which", return_value=None):
            with self.assertRaises(publisher.PublisherError):
                publisher.list_accounts(force_refresh=True)

    def test_http_api_with_env_key_without_node(self):
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'{"accounts": []}'
        mock_resp.json.return_value = {
            "accounts": [
                {"_id": "ig_1", "platform": "instagram", "username": "myreels", "displayName": "My Reels", "isActive": True},
                {"_id": "yt_1", "platform": "youtube", "username": "myyt", "isActive": True},
            ]
        }
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "zk_test_123"}, clear=False), \
                mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                mock.patch("core.publisher.httpx.Client.request", return_value=mock_resp) as m_req:
            # Когда задан ZERNIO_API_KEY — всегда используется HTTP API даже при наличии CLI
            accs = publisher.instagram_accounts(force_refresh=True)
            self.assertEqual(len(accs), 1)
            self.assertEqual(accs[0]["id"], "ig_1")
            self.assertEqual(accs[0]["display_name"], "My Reels")
            self.assertTrue(accs[0]["is_active"])
            self.assertEqual(m_req.call_args.kwargs["headers"]["Authorization"], "Bearer zk_test_123")
            self.assertEqual(m_req.call_args.kwargs["params"], {"platform": "instagram"})

    def test_http_accounts_direct_list_and_frozen_no_key_error(self):
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b'[{"id": "ig_2", "platform": "instagram", "username": "direct_ig"}]'
        mock_resp.json.return_value = [
            {"id": "ig_2", "platform": "instagram", "username": "direct_ig"}
        ]
        with mock.patch.dict(os.environ, {"LATE_API_KEY": "late_key_1", "ZERNIO_API_KEY": ""}, clear=False), \
                mock.patch("core.publisher.httpx.Client.request", return_value=mock_resp):
            accs = publisher.list_accounts(platform="instagram", force_refresh=True)
            self.assertEqual(len(accs), 1)
            self.assertEqual(accs[0]["id"], "ig_2")
            self.assertEqual(accs[0]["display_name"], "direct_ig")
            self.assertTrue(accs[0]["is_active"])

        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "", "LATE_API_KEY": ""}, clear=False), \
                mock.patch.object(publisher, "_cli_config_key", return_value=""), \
                mock.patch.object(publisher.sys, "frozen", True, create=True), \
                mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"):
            with self.assertRaises(publisher.SessionExpiredError) as ctx:
                publisher.list_accounts(force_refresh=True)
            self.assertIn("ZERNIO_API_KEY", str(ctx.exception))

    def test_cli_config_key_picks_up_appdata_and_uses_http_without_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "zernio" / "config.json"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps({"apiKey": "zk_from_appdata_777"}), encoding="utf-8")

            mock_resp = mock.MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b'{"accounts": []}'
            mock_resp.json.return_value = {"accounts": [{"_id": "ig_9", "platform": "instagram", "username": "z_user"}]}
            with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "", "LATE_API_KEY": "", "APPDATA": tmp}, clear=False), \
                    mock.patch.object(Path, "home", return_value=Path(tmp) / "no_home"), \
                    mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.cmd"), \
                    mock.patch.object(publisher.subprocess, "run") as m_sub, \
                    mock.patch("core.publisher.httpx.Client.request", return_value=mock_resp) as m_req:
                accs = publisher.list_accounts(force_refresh=True)
                self.assertEqual(len(accs), 1)
                self.assertEqual(accs[0]["id"], "ig_9")
                m_sub.assert_not_called()
                self.assertEqual(m_req.call_args.kwargs["headers"]["Authorization"], "Bearer zk_from_appdata_777")


class TestPublisherHttpUploadAndPublish(unittest.TestCase):
    def setUp(self):
        publisher._accounts_cache = None
        publisher._accounts_cache_platform = "__unset__"

    def test_upload_media_streaming_put_without_auth_and_publish_post(self):
        presign_resp = mock.MagicMock()
        presign_resp.status_code = 200
        presign_resp.content = b'{"uploadUrl": "https://s3.example/up", "publicUrl": "https://cdn.example/clip.mp4"}'
        presign_resp.json.return_value = {
            "uploadUrl": "https://s3.example/up",
            "publicUrl": "https://cdn.example/clip.mp4",
        }
        post_resp = mock.MagicMock()
        post_resp.status_code = 200
        post_resp.content = b'{"_id": "post_http_1"}'
        post_resp.json.return_value = {"_id": "post_http_1"}

        put_resp = mock.MagicMock()
        put_resp.status_code = 200
        captured_put = {}

        def fake_put(self_client, url, headers=None, content=None, **_kw):
            captured_put["url"] = url
            captured_put["headers"] = dict(headers or {})
            captured_put["bytes"] = b"".join(content) if not isinstance(content, (bytes, bytearray)) else bytes(content)
            return put_resp

        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "reel.mp4"
            clip.write_bytes(b"abc12345" * 16)
            when = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
            with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "zk_live_999"}, clear=False), \
                    mock.patch("core.publisher.httpx.Client.request", side_effect=[presign_resp, post_resp]) as m_req, \
                    mock.patch("core.publisher.httpx.Client.put", new=fake_put):
                res = publisher.publish_clip(clip, ["ig_1"], "Мой Reels #reels", schedule_at=when)

        self.assertEqual(res["_id"], "post_http_1")
        self.assertEqual(captured_put["url"], "https://s3.example/up")
        self.assertNotIn("Authorization", captured_put["headers"])
        self.assertEqual(captured_put["headers"]["Content-Type"], "video/mp4")
        self.assertEqual(captured_put["bytes"], b"abc12345" * 16)

        presign_call, post_call = m_req.call_args_list
        self.assertEqual(presign_call.args[1], "https://zernio.com/api/v1/media/presign")
        self.assertEqual(post_call.args[1], "https://zernio.com/api/v1/posts")
        self.assertIn("Idempotency-Key", post_call.kwargs["headers"])
        payload = post_call.kwargs["json"]
        self.assertEqual(payload["content"], "Мой Reels #reels")
        self.assertEqual(payload["mediaItems"], [{"type": "video", "url": "https://cdn.example/clip.mp4"}])
        self.assertEqual(
            payload["platforms"],
            [{"platform": "instagram", "accountId": "ig_1", "platformSpecificData": {"shareToFeed": True}}],
        )
        self.assertEqual(payload["scheduledFor"], "2026-12-20T18:00:00Z")

    def test_http_errors_401_409_429(self):
        for status, exc_cls, expected_substr in [
            (401, publisher.SessionExpiredError, "Неверный ZERNIO_API_KEY"),
            (409, publisher.PublisherError, "409"),
            (429, publisher.PublisherError, "429"),
        ]:
            err_resp = mock.MagicMock()
            err_resp.status_code = status
            err_resp.content = b'{"message": "oops"}'
            err_resp.json.return_value = {"message": "oops"}
            with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "zk_live_999"}, clear=False), \
                    mock.patch("core.publisher.httpx.Client.request", return_value=err_resp):
                with self.assertRaises(exc_cls) as ctx:
                    publisher.list_accounts(force_refresh=True)
                self.assertIn(expected_substr, str(ctx.exception))


class TestPublisherPublish(unittest.TestCase):
    def test_unicode_caption_and_schedule_utc(self):
        upload = json.dumps({"success": True, "url": "https://media.zernio.com/v.mp4"})
        post = json.dumps({"_id": "post1"})
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"0" * 100)
            caption = "Привет 🎬\nвторая строка #reels"
            when = datetime(2026, 11, 26, 15, 0, tzinfo=timezone(timedelta(hours=3)))
            with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                    mock.patch.object(publisher, "_cli_config_key", return_value=""), \
                    mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                    mock.patch.object(publisher.subprocess, "run",
                                      side_effect=[_proc(upload), _proc(post)]) as run:
                result = publisher.publish_clip(
                    clip, ["a1"], caption, schedule_at=when, title="Топ момент"
                )
            self.assertEqual(result["_id"], "post1")
            self.assertEqual(run.call_count, 2)
            upload_args = run.call_args_list[0].args[0]
            self.assertIn("media:upload", upload_args)
            self.assertIn(str(clip), upload_args)
            args = run.call_args_list[1].args[0]
            self.assertIn("posts:create", args)
            self.assertEqual(args[args.index("--text") + 1], caption)
            self.assertEqual(args[args.index("--accounts") + 1], "a1")
            self.assertEqual(args[args.index("--media") + 1], "https://media.zernio.com/v.mp4")
            self.assertEqual(args[args.index("--scheduledAt") + 1], "2026-11-26T12:00:00Z")

    def test_publish_now_has_no_schedule(self):
        upload = json.dumps({"success": True, "url": "https://media.zernio.com/v.mp4"})
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"0" * 100)
            with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                    mock.patch.object(publisher, "_cli_config_key", return_value=""), \
                    mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                    mock.patch.object(publisher.subprocess, "run",
                                      side_effect=[_proc(upload), _proc("{}")]) as run:
                publisher.publish_clip(clip, ["a1"], "текст")
            args = run.call_args_list[1].args[0]
            self.assertNotIn("--scheduledAt", args)

    def test_missing_file_error(self):
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": ""}, clear=False), \
                mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"):
            with self.assertRaises(publisher.PublisherError):
                publisher.publish_clip(Path("C:/nope/clip.mp4"), ["a1"], "x")


class TestClipsStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.object(
            clips_store, "REGISTRY_PATH", Path(self._tmp.name) / "reg.json")
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_register_publish_guard_and_update(self):
        clip_id = clips_store.register_clip("C:/out/clip_001.mp4", "Заголовок", "подпись 🎬")
        self.assertEqual(len(clip_id), 8)
        self.assertTrue(clip_id.isascii())
        entry = clips_store.get_clip(clip_id)
        self.assertEqual(entry["caption"], "подпись 🎬")
        self.assertFalse(clips_store.is_published(clip_id, "instagram"))
        clips_store.mark_published(clip_id, "instagram", "post1")
        self.assertTrue(clips_store.is_published(clip_id, "instagram"))
        self.assertFalse(clips_store.is_published(clip_id, "tiktok"))
        clips_store.update_clip(clip_id, caption="новая")
        self.assertEqual(clips_store.get_clip(clip_id)["caption"], "новая")
        self.assertIn("C:/out/clip_001.mp4", clips_store.referenced_paths())

    def test_purge_old_entries(self):
        fresh = clips_store.register_clip("C:/out/new.mp4", "t", "c")
        old = clips_store.register_clip("C:/out/old.mp4", "t", "c")
        data = json.loads(clips_store.REGISTRY_PATH.read_text(encoding="utf-8"))
        data[old]["created_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        clips_store.REGISTRY_PATH.write_text(json.dumps(data), encoding="utf-8")
        removed = clips_store.purge_old()
        self.assertEqual(removed, 1)
        self.assertIsNone(clips_store.get_clip(old))
        self.assertIsNotNone(clips_store.get_clip(fresh))

    def test_thread_safe_register(self):
        ids = []
        lock = threading.Lock()

        def worker():
            cid = clips_store.register_clip("C:/out/x.mp4", "t", "c")
            with lock:
                ids.append(cid)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(ids)), 8)
        data = json.loads(clips_store.REGISTRY_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 8)


class TestPublishKeyboards(unittest.TestCase):
    def test_callback_data_within_64_bytes(self):
        clip_id = "abcd1234"
        markups = [
            kb.clip_keyboard(clip_id, {"instagram"}),
            kb.clip_keyboard(
                clip_id,
                {"instagram"},
                ig_accounts=[
                    {"_id": "acc1", "username": "acc_one"},
                    {"_id": "acc2", "username": "acc_two"},
                ],
            ),
            kb.clip_keyboard(clip_id, set()),
            kb.schedule_keyboard(clip_id),
            kb.caption_keyboard(clip_id),
            kb.accounts_keyboard(),
            kb.yes_no_keyboard(f"pubf:instagram:{clip_id}", f"back:{clip_id}"),
        ]
        for markup in markups:
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode("utf-8")), 64,
                                         button.callback_data)
                    self.assertTrue(button.callback_data.isascii())


class TestSocialCaption(unittest.TestCase):
    CFG = {"api_key": "sk-test", "base_url": ai.DEFAULT_BASE_URL}

    def test_caption_from_model(self):
        with mock.patch.object(ai, "_chat", return_value='{"caption": "Цепляем 🎬 #reels #кино"}'):
            caption = ai.generate_social_caption("Заголовок", "расшифровка", cfg=self.CFG)
        self.assertEqual(caption, "Цепляем 🎬 #reels #кино")

    def test_fallback_on_api_error(self):
        with mock.patch.object(ai, "_chat", side_effect=RuntimeError("401")):
            caption = ai.generate_social_caption("Заголовок", "расшифровка", cfg=self.CFG)
        self.assertIn("Заголовок", caption)
        self.assertIn("#reels", caption)


if __name__ == "__main__":
    unittest.main(verbosity=2)
