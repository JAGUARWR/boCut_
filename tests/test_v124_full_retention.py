from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from fastapi.testclient import TestClient

from core import paths, processor, runtime
from core.splitter import Segment
from studio.server import app as studio_app
from studio.server.config_bridge import build_job_config
from studio.server.db import StudioDB
from studio.server.jobs import JobManager
from utils.system_check import check_system


class TestV124FullRetention(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_v124_ret_"))
        self.sysinfo = check_system()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_filter_graph_full_retention_all_four_combinations(self) -> None:
        sub_path = self.tmp / "sub.ass"
        sub_path.write_text("[Script Info]\nScriptType: v4.00+\n", encoding="utf-8")
        banner = processor.BannerSettings(path="b.mp4", key_mode="green", key_color="0x14C832")

        for has_sub in (False, True):
            for has_banner in (False, True):
                g = processor.build_filter_complex(
                    "full_retention",
                    banner if has_banner else None,
                    subtitles=sub_path if has_sub else None,
                    retention_video="ret.mp4",
                    retention_input_idx=1,
                    banner_input_idx=2,
                    banner_key_color="0x14C832",
                    retention_height_pct=50,
                    layout="full_retention",
                )
                self.assertIn("vstack=inputs=2", g)
                self.assertIn("force_original_aspect_ratio=decrease", g)
                self.assertIn("boxblur=5:2", g)
                self.assertIn("scale=270:240:force_original_aspect_ratio=increase:flags=fast_bilinear", g)
                self.assertIn(
                    "scale=1080:960:force_original_aspect_ratio=decrease,pad=1080:960:(ow-iw)/2:(oh-ih)/2:color=#0a0c10",
                    g,
                )
                self.assertEqual(g.count("[vout]"), 1)
                if has_banner:
                    self.assertIn("[2:v]format=rgba", g)
                if has_sub:
                    self.assertIn("ass=", g)

        # Безопасный откат при отсутствии файла залипалки
        g_fallback = processor.build_filter_complex(
            "full_retention",
            None,
            retention_video=None,
            retention_height_pct=50,
        )
        self.assertNotIn("vstack=inputs=2", g_fallback)
        self.assertEqual(g_fallback.count("[vout]"), 1)

    def test_random_retention_and_build_command_stream_loop(self) -> None:
        ret_dir = self.tmp / "data" / "retentions"
        ret_dir.mkdir(parents=True, exist_ok=True)
        r1 = ret_dir / "satisfying_1.mp4"
        r2 = ret_dir / "satisfying_2.mp4"
        r1.write_bytes(b"ret1")
        r2.write_bytes(b"ret2")

        with unittest.mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            chosen = processor.resolve_retention_video_for_clip("random")
            self.assertIsNotNone(chosen)
            self.assertIn(chosen.name, {"satisfying_1.mp4", "satisfying_2.mp4"})

            with unittest.mock.patch("core.processor.probe_banner_media", return_value=(12.0, True)):
                cmd = processor.build_command(
                    self.sysinfo.ffmpeg,
                    self.tmp / "main.mp4",
                    Segment(0.0, 5.0),
                    self.tmp / "out.mp4",
                    "full_retention",
                    "libx264",
                    retention_video=chosen,
                    retention_height_pct=45,
                    retention_random_start=True,
                )
            cmd_str = " ".join(cmd)
            self.assertIn("-stream_loop -1", cmd_str)
            self.assertIn("-ss ", cmd_str)
            # Аудио берётся только с основного клипа (0:a), не с залипалки (1:a)
            self.assertNotIn("1:a", cmd_str)

    def test_config_bridge_full_retention_fields(self) -> None:
        cfg = build_job_config(
            str(self.tmp / "src.mp4"),
            {
                "layout": "full_retention",
                "retention_enabled": True,
                "retention_video": "random",
                "retention_height_pct": 60,
            },
            self.sysinfo,
            self.tmp / "out",
        )
        self.assertEqual(cfg.crop_mode, "full_retention")
        self.assertEqual(cfg.retention_video, "random")
        self.assertEqual(cfg.retention_height_pct, 60)

    def test_api_retentions_crud_and_range(self) -> None:
        ret_dir = self.tmp / "retentions_api"
        ret_dir.mkdir(parents=True, exist_ok=True)
        db = StudioDB(self.tmp / "studio.db")
        mgr = JobManager(db)
        app = studio_app.create_app(db=db, job_manager=mgr, api_token="tok")
        client = TestClient(app)

        with unittest.mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            # Upload
            payload = b"0123456789ABCDEF" * 16
            with unittest.mock.patch.object(studio_app, "_validate_uploaded_content", return_value=None):
                resp_up = client.post(
                    "/api/retentions",
                    headers={"X-API-Token": "tok"},
                    files={"file": ("parkour.mp4", payload, "video/mp4")},
                )
            self.assertEqual(resp_up.status_code, 200, resp_up.text)
            up_data = resp_up.json()
            self.assertTrue(up_data["ok"])
            self.assertEqual(up_data["uploaded"]["name"], "parkour.mp4")

            # List
            resp_list = client.get("/api/retentions", headers={"X-API-Token": "tok"})
            self.assertEqual(resp_list.status_code, 200)
            names = [item["name"] for item in resp_list.json()["retentions"]]
            self.assertEqual(names, ["parkour.mp4"])

            # Serve with Range
            resp_range = client.get(
                "/api/retentions/parkour.mp4",
                headers={"X-API-Token": "tok", "Range": "bytes=0-3"},
            )
            self.assertEqual(resp_range.status_code, 206)
            self.assertEqual(resp_range.content, b"0123")

            # Delete
            resp_del = client.delete("/api/retentions/parkour.mp4", headers={"X-API-Token": "tok"})
            self.assertEqual(resp_del.status_code, 200)
            self.assertEqual(resp_del.json()["retentions"], [])

            resp_404 = client.get("/api/retentions/parkour.mp4", headers={"X-API-Token": "tok"})
            self.assertEqual(resp_404.status_code, 404)

    def test_retention_videos_multiselect_excludes_unselected(self) -> None:
        ret_dir = self.tmp / "retentions_multi"
        ret_dir.mkdir(parents=True, exist_ok=True)
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            (ret_dir / name).write_bytes(b"ret")

        with unittest.mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            pool = processor.resolve_retention_videos_pool(["a.mp4", "b.mp4"], shuffle=False)
            self.assertEqual([p.name for p in pool], ["a.mp4", "b.mp4"])

            chosen_names = [
                processor.resolve_retention_video_for_clip(
                    retention_video="c.mp4",
                    retention_videos=["a.mp4", "b.mp4"],
                    clip_index=i,
                    shuffled_pool=pool,
                ).name
                for i in range(6)
            ]
            self.assertNotIn("c.mp4", chosen_names)
            self.assertEqual(chosen_names, ["a.mp4", "b.mp4", "a.mp4", "b.mp4", "a.mp4", "b.mp4"])

    def test_clip_limit_50_in_config_bridge_and_analyzer(self) -> None:
        from core import local_analyze
        from core.transcriber import Word

        cfg40 = build_job_config(
            str(self.tmp / "src.mp4"),
            {"ai_count": 40, "retention_enabled": True, "retention_videos": ["a.mp4", "b.mp4"]},
            self.sysinfo,
            self.tmp / "out",
        )
        self.assertEqual(cfg40.ai_count, 40)
        self.assertEqual(cfg40.retention_videos, ["a.mp4", "b.mp4"])

        cfg50 = build_job_config(
            str(self.tmp / "src.mp4"),
            {"clips_count": 50},
            self.sysinfo,
            self.tmp / "out",
        )
        self.assertEqual(cfg50.ai_count, 50)

        # Синтетический транскрипт из 45 независимых фрагментов по ~25 сек на 3600с видео
        vocab = [f"{a}{b}{c}{d}" for a in "абвг" for b in "дежз" for c in "иклм" for d in "нопр"]
        words: list[Word] = []
        v_idx = 0
        for idx in range(45):
            base = idx * 75.0 + 1.0
            for w_i in range(50):
                token = vocab[v_idx % len(vocab)] + ("." if w_i in (12, 24, 36, 49) else "")
                v_idx += 1
                t0 = base + w_i * 0.7
                words.append(Word(text=token, start=t0, end=t0 + 0.5))

        candidates = local_analyze.find_local(
            words,
            duration=3600.0,
            count=45,
            min_dur=20.0,
            max_dur=55.0,
        )
        self.assertGreater(len(candidates), 15)
        self.assertLessEqual(len(candidates), 45)
