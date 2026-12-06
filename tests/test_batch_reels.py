"""Тесты планировщика и пакетной отложенной автозагрузки в Instagram Reels.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_batch_reels -v
"""
from __future__ import annotations

import os
import random
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from core import publisher  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import config_bridge, db as db_mod  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402
from studio.server.scheduler import build_reels_schedule  # noqa: E402


class TestReelsScheduler(unittest.TestCase):
    def test_interval_mode_and_avoid_round_hours(self):
        start = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        clip_ids = [f"c{i}" for i in range(8)]
        items = build_reels_schedule(
            clip_ids,
            mode="interval",
            start_at=start,
            min_hours=5.0,
            max_hours=7.0,
            active_hours_enabled=False,
            rng=random.Random(42),
        )
        self.assertEqual(len(items), 8)
        dts = [datetime.fromisoformat(it["scheduled_at"]) for it in items]
        for idx in range(len(dts)):
            self.assertNotEqual(dts[idx].minute, 0)
            if idx > 0:
                gap_h = (dts[idx] - dts[idx - 1]).total_seconds() / 3600.0
                # Небольшой запас +-2 мин на уход с :00
                self.assertGreaterEqual(gap_h, 4.9)
                self.assertLessEqual(gap_h, 7.1)

    def test_spread_days_30_clips_over_4_days(self):
        start = datetime(2026, 12, 10, 10, 15, tzinfo=timezone.utc)
        clip_ids = [f"c{i}" for i in range(30)]
        items = build_reels_schedule(
            clip_ids,
            mode="spread_days",
            start_at=start,
            days=4,
            active_hours_enabled=False,
            rng=random.Random(7),
        )
        self.assertEqual(len(items), 30)
        dts = [datetime.fromisoformat(it["scheduled_at"]) for it in items]
        for i in range(len(dts)):
            self.assertNotEqual(dts[i].minute, 0)
            if i > 0:
                self.assertGreater(dts[i], dts[i - 1])
        total_span_hours = (dts[-1] - dts[0]).total_seconds() / 3600.0
        self.assertGreater(total_span_hours, 70.0)
        self.assertLess(total_span_hours, 110.0)

    def test_active_hours_excludes_night_window(self):
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        night_start = datetime(2026, 12, 10, 23, 30, tzinfo=local_tz)
        items = build_reels_schedule(
            [f"c{i}" for i in range(15)],
            mode="interval",
            start_at=night_start,
            min_hours=4.0,
            max_hours=6.0,
            active_hours_enabled=True,
            active_start_hour=9,
            active_end_hour=23,
            rng=random.Random(123),
        )
        self.assertEqual(len(items), 15)
        first_local = datetime.fromisoformat(items[0]["scheduled_at"]).astimezone(local_tz)
        self.assertEqual(first_local.hour, 9)
        self.assertIn(first_local.minute, range(5, 26))
        for it in items:
            loc = datetime.fromisoformat(it["scheduled_at"]).astimezone(local_tz)
            self.assertGreaterEqual(loc.hour, 9)
            self.assertLess(loc.hour, 23)


class TestBatchReelsApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = db_mod.StudioDB(self.tmp / "studio.db")
        self.jm = JobManager(self.db)
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jm,
            web_dist=self.tmp / "no_dist",
        )
        self._space_patch = mock.patch.object(studio_app.paths, "check_free_space", return_value=[])
        self._space_patch.start()
        self.client = TestClient(self.app, headers={"X-API-Token": self.app.state.api_token})

    def tearDown(self):
        self._space_patch.stop()
        self._tmp.cleanup()

    def _create_clips(self, count: int = 3):
        vid = self.tmp / "clip.mp4"
        vid.write_bytes(b"fake-mp4")
        proj = self.db.create_project("Reels Proj", str(vid), "video", {})
        specs = []
        for i in range(count):
            specs.append({
                "index_num": i,
                "title": f"Момент #{i + 1}",
                "start_sec": float(i * 30),
                "end_sec": float((i + 1) * 30),
                "status": "ready",
                "mp4_path": str(vid),
            })
        return self.db.replace_project_clips(proj["id"], specs)

    def test_schedule_preview_endpoint(self):
        clips = self._create_clips(5)
        start = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
        resp = self.client.post("/api/publish/schedule-preview", json={
            "clip_ids": [c["id"] for c in clips],
            "mode": "interval",
            "start_at": start.isoformat(),
            "min_hours": 5,
            "max_hours": 7,
            "days": 4,
            "active_hours_enabled": False,
        })
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["items"]
        self.assertEqual(len(items), 5)
        self.assertEqual([it["clip_id"] for it in items], [c["id"] for c in clips])

    def test_batch_reels_sequential_duplicate_skip_and_persist(self):
        clips = self._create_clips(3)
        # Первый клип уже запланирован ранее в Instagram
        self.db.update_clip(clips[0]["id"], published=[{
            "platforms": ["instagram"],
            "account_id": "ig_1",
            "scheduled_at": "2026-12-20T12:00:00Z",
            "post_id": "old_post",
            "title": clips[0]["title"],
            "status": "scheduled",
            "created_at": "2026-12-01T10:00:00Z",
        }])
        future1 = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
        future2 = (datetime.now(timezone.utc) + timedelta(hours=10)).isoformat()
        future3 = (datetime.now(timezone.utc) + timedelta(hours=16)).isoformat()

        orig_start = self.jm.start_batch_reels
        fast_start = lambda *a, **kw: orig_start(*a, **{**kw, "pause_sec": 0.01})

        fake_ig = [{"_id": "ig_1", "platform": "instagram", "username": "myreels", "isActive": True}]
        with (
            mock.patch.object(publisher, "instagram_accounts", return_value=fake_ig),
            mock.patch.object(publisher, "publish_clip", side_effect=[{"_id": "p2"}, {"_id": "p3"}]) as m_pub,
            mock.patch.object(self.jm, "start_batch_reels", side_effect=fast_start),
        ):
            resp = self.client.post("/api/publish/batch-reels", json={
                "account_id": "ig_1",
                "caption_mode": "template",
                "hashtags_template": "#reels #тест",
                "force": False,
                "items": [
                    {"clip_id": clips[0]["id"], "scheduled_at": future1, "caption": ""},
                    {"clip_id": clips[1]["id"], "scheduled_at": future2, "caption": ""},
                    {"clip_id": clips[2]["id"], "scheduled_at": future3, "caption": "Своя подпись #custom"},
                ],
            })
            self.assertEqual(resp.status_code, 200)
            job_id = resp.json()["job_id"]

            for _ in range(50):
                st = self.client.get(f"/api/publish/batch/{job_id}").json()
                if st["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(st["status"], "done")
        self.assertEqual(st["skipped"], 1)
        self.assertEqual(st["done"], 2)
        self.assertEqual(st["failed"], 0)
        self.assertEqual(m_pub.call_count, 2)
        # Проверим сохранение статуса в SQLite сразу после публикации
        c1 = self.db.get_clip(clips[1]["id"])
        self.assertEqual(c1["published"][0]["post_id"], "p2")
        self.assertEqual(c1["published"][0]["platforms"], ["instagram"])
        self.assertIn("#reels #тест", c1["published"][0]["caption"])
        c2 = self.db.get_clip(clips[2]["id"])
        self.assertEqual(c2["published"][0]["caption"], "Своя подпись #custom")

    def test_batch_reels_cancel(self):
        clips = self._create_clips(4)
        fake_ig = [{"_id": "ig_1", "platform": "instagram", "username": "myreels", "isActive": True}]
        future = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()

        def slow_publish(*_a, **_kw):
            time.sleep(0.05)
            return {"_id": "ok"}

        orig_start = self.jm.start_batch_reels
        short_start = lambda *a, **kw: orig_start(*a, **{**kw, "pause_sec": 0.25})

        with (
            mock.patch.object(publisher, "instagram_accounts", return_value=fake_ig),
            mock.patch.object(publisher, "publish_clip", side_effect=slow_publish),
            mock.patch.object(self.jm, "start_batch_reels", side_effect=short_start),
        ):
            resp = self.client.post("/api/publish/batch-reels", json={
                "account_id": "ig_1",
                "caption_mode": "title",
                "items": [
                    {"clip_id": c["id"], "scheduled_at": future, "caption": "cap"}
                    for c in clips
                ],
            })
            job_id = resp.json()["job_id"]
            time.sleep(0.06)
            cancel_resp = self.client.post(f"/api/publish/batch/{job_id}/cancel")
            self.assertEqual(cancel_resp.status_code, 200)
            for _ in range(40):
                st = self.client.get(f"/api/publish/batch/{job_id}").json()
                if st["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(st["status"], "cancelled")
        self.assertLess(st["done"], 4)

    def test_zernio_api_key_masked_and_clears_cache(self):
        env_path = self.tmp / ".env"
        env_path.write_text("ZERNIO_API_KEY=zk_super_secret_1234\n", encoding="utf-8")
        publisher._accounts_cache = [{"_id": "stale"}]
        with mock.patch.dict(os.environ, {"ZERNIO_API_KEY": "zk_super_secret_1234"}):
            masked = config_bridge.get_masked_settings(env_path)
            self.assertTrue(masked["ZERNIO_API_KEY_SET"])
            self.assertIn("••••", masked["ZERNIO_API_KEY"])
            self.assertNotIn("super_secret", masked["ZERNIO_API_KEY"])

            config_bridge.save_settings_payload(
                {"ZERNIO_API_KEY": "zk_brand_new_9999"},
                env_path=env_path,
            )
            self.assertIsNone(publisher._accounts_cache)
            self.assertIn("ZERNIO_API_KEY=zk_brand_new_9999", env_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
