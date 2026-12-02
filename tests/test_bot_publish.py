"""Тесты автопостинга через zernio CLI: парсинг, сессия, юникод, отложка, реестр.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_bot_publish -v
"""
from __future__ import annotations

import json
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
        with mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                mock.patch.object(publisher.subprocess, "run", return_value=_proc(payload)) as run:
            accounts = publisher.list_accounts(force_refresh=True)
            self.assertEqual([a["_id"] for a in accounts], ["a1", "a2"])
            self.assertEqual(run.call_count, 1)
            publisher.list_accounts()
            self.assertEqual(run.call_count, 1)  # кэш
            publisher.list_accounts(force_refresh=True)
            self.assertEqual(run.call_count, 2)
            ids = publisher.account_ids_for(["instagram", "youtube"])
            self.assertEqual(ids, {"instagram": ["a1"], "youtube": ["a2"]})

    def test_expired_session_message(self):
        payload = json.dumps({"error": True, "message": 'No API key configured. Run "zernio auth:set".'})
        with mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                mock.patch.object(publisher.subprocess, "run", return_value=_proc(payload, 1)):
            with self.assertRaises(publisher.SessionExpiredError) as ctx:
                publisher.list_accounts(force_refresh=True)
        self.assertIn("zernio auth:login", str(ctx.exception))

    def test_missing_binary_error(self):
        with mock.patch.object(publisher.shutil, "which", return_value=None):
            with self.assertRaises(publisher.PublisherError):
                publisher.list_accounts(force_refresh=True)


class TestPublisherPublish(unittest.TestCase):
    def test_unicode_caption_and_schedule_utc(self):
        upload = json.dumps({"success": True, "url": "https://media.zernio.com/v.mp4"})
        post = json.dumps({"_id": "post1"})
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"0" * 100)
            caption = "Привет 🎬\nвторая строка #тест"
            when = datetime(2026, 11, 26, 15, 0, tzinfo=timezone(timedelta(hours=3)))
            with mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                    mock.patch.object(publisher.subprocess, "run",
                                      side_effect=[_proc(upload), _proc(post)]) as run:
                result = publisher.publish_clip(
                    clip, ["a1", "a2"], caption, schedule_at=when, title="Топ момент"
                )
            self.assertEqual(result["_id"], "post1")
            self.assertEqual(run.call_count, 2)
            upload_args = run.call_args_list[0].args[0]
            self.assertIn("media:upload", upload_args)
            self.assertIn(str(clip), upload_args)
            args = run.call_args_list[1].args[0]
            self.assertIn("posts:create", args)
            self.assertEqual(args[args.index("--text") + 1], caption)
            self.assertEqual(args[args.index("--title") + 1], "Топ момент")
            self.assertEqual(args[args.index("--accounts") + 1], "a1,a2")
            self.assertEqual(args[args.index("--media") + 1], "https://media.zernio.com/v.mp4")
            self.assertEqual(args[args.index("--scheduledAt") + 1], "2026-11-26T12:00:00Z")
            pdata = json.loads(args[args.index("--platform-data") + 1])
            self.assertEqual(pdata["youtube"]["visibility"], "public")

    def test_publish_now_has_no_schedule(self):
        upload = json.dumps({"success": True, "url": "https://media.zernio.com/v.mp4"})
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"0" * 100)
            with mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"), \
                    mock.patch.object(publisher.subprocess, "run",
                                      side_effect=[_proc(upload), _proc("{}")]) as run:
                publisher.publish_clip(clip, ["a1"], "текст")
            args = run.call_args_list[1].args[0]
            self.assertNotIn("--scheduledAt", args)

    def test_missing_file_error(self):
        with mock.patch.object(publisher.shutil, "which", return_value="C:/tools/zernio.exe"):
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
            kb.clip_keyboard(clip_id, {"instagram", "youtube"}),
            kb.clip_keyboard(clip_id, {"instagram", "tiktok"}),
            kb.clip_keyboard(clip_id, {"youtube"}),
            kb.clip_keyboard(clip_id, {"instagram"}),
            kb.schedule_keyboard(clip_id),
            kb.caption_keyboard(clip_id),
            kb.accounts_keyboard(),
            kb.yes_no_keyboard(f"pubf:all:{clip_id}", f"back:{clip_id}"),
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
        self.assertIn("#shorts", caption)


if __name__ == "__main__":
    unittest.main(verbosity=2)
