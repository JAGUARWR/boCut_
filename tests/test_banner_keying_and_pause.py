from __future__ import annotations

import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from core import banner_utils, processor
from core.splitter import Segment
from studio.server.jobs import _build_clip_ass
from utils.system_check import check_system, run_hidden


class TestBannerKeyingAndPause(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_banner_kp_"))
        self.sysinfo = check_system()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_filter_graph_modes(self) -> None:
        g_green = processor.build_filter_complex(
            "center",
            processor.BannerSettings(path="b.mp4", key_mode="green", key_color="0x14C832"),
            banner_key_color="0x14C832",
        )
        self.assertIn("colorkey=0x14C832", g_green)
        self.assertIn("format=rgba,colorkey=", g_green)

        g_black = processor.build_filter_complex(
            "center",
            processor.BannerSettings(path="b.mp4", key_mode="black"),
        )
        self.assertIn("colorkey=0x000000:", g_black)

        g_screen = processor.build_filter_complex(
            "center",
            processor.BannerSettings(path="b.mp4", key_mode="black_screen"),
        )
        self.assertIn("colorkey=0x000000:", g_screen)

        g_none = processor.build_filter_complex(
            "center",
            processor.BannerSettings(path="b.png", key_mode="none"),
        )
        self.assertNotIn("chromakey", g_none)
        self.assertNotIn("lumakey", g_none)

    def test_auto_detect_green_corner_color_cyrillic_path(self) -> None:
        # Синтетический кадр: зелёный фон (RGB 0x14, 0xC8, 0x32 -> BGR 0x32, 0xC8, 0x14) + белый квадрат в центре
        img = np.zeros((120, 160, 3), dtype=np.uint8)
        img[:, :] = (0x32, 0xC8, 0x14)
        img[40:80, 50:110] = (255, 255, 255)
        cyril_dir = self.tmp / "баннеры_тест"
        cyril_dir.mkdir(parents=True, exist_ok=True)
        img_path = cyril_dir / "тест_баннер.png"
        ok, buf = cv2.imencode(".png", img)
        self.assertTrue(ok)
        img_path.write_bytes(buf.tobytes())

        detected = banner_utils.detect_green_key_color(img_path, ffmpeg=self.sysinfo.ffmpeg)
        self.assertEqual(detected, "0x14C832")

    def test_subtitle_ass_shift_on_banner_pause(self) -> None:
        words_data = [
            {"word": "ДоПаузы", "start": 0.5, "end": 1.2},
            {"word": "ПослеПаузы", "start": 2.5, "end": 3.2},
        ]
        job_cfg = SimpleNamespace(
            hook_enabled=False,
            hook_text="",
            hook_size=64,
            hook_color="#FFFFFF",
            hook_y=220,
            sub_margin_v=400,
            sub_font="Arial",
            sub_style="Фразы",
            sub_accent="Жёлтый",
            sub_caps=False,
            sub_size=72,
            subs_enabled=True,
            split=None,
            banner=processor.BannerSettings(path="b.mp4", key_mode="green", pause_video=True),
        )
        ass_path = self.tmp / "shifted.ass"
        out_ass, _ = _build_clip_ass(
            words_data,
            0.0,
            4.0,
            ass_path,
            job_cfg,
            timed_plan=(2.0, 4.0),  # t_insert=2.0s, banner_dur=2.0s
        )
        self.assertIsNotNone(out_ass)
        text = ass_path.read_text(encoding="utf-8")
        # ДоПаузы остаётся на 0:00:00.50, ПослеПаузы сдвигается с 2.5->4.5 (+2.0с)
        self.assertIn("0:00:00.50", text)
        self.assertIn("0:00:04.50", text)

    def test_e2e_ffmpeg_pause_video_and_keying_duration(self) -> None:
        if not self.sysinfo.ffmpeg:
            self.skipTest("FFmpeg недоступен")

        main_mp4 = self.tmp / "main_4s.mp4"
        banner_mp4 = self.tmp / "banner_2s.mp4"
        out_mp4 = self.tmp / "out_6s.mp4"

        # 4s основное видео (1280x720 + звук 440 Гц)
        p1 = run_hidden(
            [
                self.sysinfo.ffmpeg, "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=navy:s=1280x720:d=4",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "48000", "-ac", "2",
                str(main_mp4),
            ],
            capture_output=True, text=True, timeout=30.0,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)

        # 2s зелёный баннер (320x180 + звук 880 Гц)
        p2 = run_hidden(
            [
                self.sysinfo.ffmpeg, "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=0x14C832:s=320x180:d=2",
                "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "48000", "-ac", "2",
                str(banner_mp4),
            ],
            capture_output=True, text=True, timeout=30.0,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)

        banner_cfg = processor.BannerSettings(
            path=str(banner_mp4),
            position="center",
            offset_y=0,
            scale_pct=50,
            key_mode="green",
            pause_video=True,
        )
        cmd = processor.build_command(
            self.sysinfo.ffmpeg,
            main_mp4,
            Segment(0.0, 4.0),
            out_mp4,
            "blur",
            "libx264",
            banner=banner_cfg,
            timed_plan=(2.0, 4.0),  # вставка на 2.0с длиной 2.0с -> итого ~6.0с
            banner_has_audio=True,
            ffmpeg_preset="ultrafast",
        )
        res = run_hidden(cmd, capture_output=True, text=True, timeout=45.0)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(out_mp4.is_file() and out_mp4.stat().st_size > 5000)

        dur, has_audio = processor.probe_banner_media(self.sysinfo.ffprobe, str(out_mp4))
        self.assertTrue(has_audio)
        self.assertGreaterEqual(dur, 5.7)
        self.assertLessEqual(dur, 6.4)

    def test_zombie_clip_recovery_on_restart_and_error(self) -> None:
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        db_path = self.tmp / "zombies.db"
        db = StudioDB(db_path)
        proj = db.create_project("Zombie", "src.mp4", "video", {})
        mp4_ok = self.tmp / "ready_clip.mp4"
        mp4_ok.write_bytes(b"ok")
        clips = db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "С файлом",
                    "start_sec": 0.0,
                    "end_sec": 5.0,
                    "status": "rendering",
                    "mp4_path": str(mp4_ok),
                },
                {
                    "index_num": 1,
                    "title": "Без файла",
                    "start_sec": 5.0,
                    "end_sec": 10.0,
                    "status": "queued",
                    "mp4_path": "",
                },
            ],
        )
        # Имитируем перезапуск: JobManager.__init__ вызывает recover_zombie_projects()
        _mgr = JobManager(db)
        c0 = db.get_clip(clips[0]["id"])
        c1 = db.get_clip(clips[1]["id"])
        self.assertEqual(c0["status"], "ready")
        self.assertEqual(c1["status"], "error")
        self.assertIn("перезапуск", c1["error_text"].lower())

    def test_finite_ffmpeg_graph_and_rerender_all_banner_overrides(self) -> None:
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager
        from studio.server import app as studio_app
        from fastapi.testclient import TestClient

        db = StudioDB(self.tmp / "rerender_all.db")
        mgr = JobManager(db)
        app = studio_app.create_app(db=db, job_manager=mgr, api_token="tok")
        client = TestClient(app)

        src = self.tmp / "src.mp4"
        src.write_bytes(b"src")
        proj = db.create_project("RR", str(src), "video", {"crop_mode": "center"})
        db.update_project(proj["id"], source_media_path=str(src), status="ready")
        clips = db.replace_project_clips(
            proj["id"],
            [{"index_num": 0, "title": "C1", "start_sec": 0.0, "end_sec": 5.0, "status": "ready"}],
        )

        # Проверяем конечность графа (trim на [bn] + -nostdin в build_command)
        cmd = processor.build_command(
            self.sysinfo.ffmpeg,
            src,
            Segment(0.0, 5.0),
            self.tmp / "out.mp4",
            "blur",
            "libx264",
            banner=processor.BannerSettings(path="b.gif", key_mode="green", pause_video=True),
            timed_plan=(1.0, 3.0),
            banner_has_audio=False,
        )
        self.assertIn("-nostdin", cmd)
        self.assertIn("trim=0:2.000", " ".join(cmd))

        # Проверяем, что POST /api/projects/{id}/rerender-all сохраняет/прокидывает все новые поля баннера
        with unittest.mock.patch.object(mgr, "start_batch_rerender", return_value={"status": "queued"}) as m_rr:
            resp = client.post(
                f"/api/projects/{proj['id']}/rerender-all",
                headers={"X-API-Token": "tok"},
                json={
                    "clip_ids": [clips[0]["id"]],
                    "overrides": {
                        "banner_bg_mode": "green",
                        "banner_key_similarity": 0.25,
                        "banner_key_blend": 0.10,
                        "banner_pause_video": True,
                        "banner_scale": 70,
                        "banner_y": 400,
                    },
                },
            )
            self.assertEqual(resp.status_code, 200)
            m_rr.assert_called_once()
            passed_ov = m_rr.call_args.kwargs.get("overrides") if m_rr.call_args.kwargs else m_rr.call_args[0][2]
            self.assertEqual(passed_ov["banner_bg_mode"], "green")
            self.assertTrue(passed_ov["banner_pause_video"])
            self.assertEqual(passed_ov["banner_scale"], 70)

    def test_filter_graph_custom_chromakey_sliders(self) -> None:
        g_green = processor.build_filter_complex(
            "center",
            processor.BannerSettings(
                path="b.mp4",
                key_mode="green",
                key_color="0x14C832",
                key_similarity=0.11,
                key_blend=0.04,
            ),
            banner_key_color="0x14C832",
        )
        self.assertIn("colorkey=0x14C832:0.110:0.040", g_green)
        self.assertIn("format=rgba,colorkey=", g_green)

    def test_filter_graph_custom_black_key_sliders(self) -> None:
        g_black = processor.build_filter_complex(
            "center",
            processor.BannerSettings(
                path="b.mp4",
                key_mode="black",
                key_similarity=0.07,
                key_blend=0.03,
            ),
        )
        self.assertIn("colorkey=0x000000:0.070:0.030", g_black)

    def test_rerender_single_clip_preserves_custom_key_sliders(self) -> None:
        import unittest.mock
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        db = StudioDB(self.tmp / "rerender_sliders.db")
        mgr = JobManager(db)

        src = self.tmp / "src.mp4"
        src.write_bytes(b"src")
        banner_file = self.tmp / "banner.mp4"
        banner_file.write_bytes(b"banner")
        out_dir = self.tmp / "clips"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = out_dir / "clip_00.mp4"
        out_mp4.write_bytes(b"out")

        proj = db.create_project(
            "SliderTest",
            str(src),
            "video",
            {
                "crop_mode": "center",
                "banner_file": str(banner_file),
                "banner_bg_mode": "green",
                "banner_key_similarity": 0.20,
                "banner_key_blend": 0.08,
            },
        )
        db.update_project(proj["id"], source_media_path=str(src), status="ready")
        clips = db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Clip 1",
                    "start_sec": 0.0,
                    "end_sec": 5.0,
                    "rel_start_sec": 0.0,
                    "rel_end_sec": 5.0,
                    "status": "ready",
                    "mp4_path": str(out_mp4),
                    "overrides": {
                        "banner_bg_mode": "green",
                        "banner_key_similarity": 0.11,
                        "banner_key_blend": 0.04,
                    },
                }
            ],
        )

        captured_banners = []

        def fake_render_clips(*args, **kwargs):
            work_dir = Path(args[3])
            out_file = work_dir / "clip_001.mp4"
            out_file.write_bytes(b"rendered")
            captured_banners.append(kwargs.get("banner"))
            return [out_file]

        with (
            unittest.mock.patch("studio.server.jobs.processor.has_video_stream", return_value=True),
            unittest.mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips),
            unittest.mock.patch("studio.server.jobs._make_thumb", return_value=""),
        ):
            mgr._rerender_single_clip_atomic(
                db.get_project(proj["id"]),
                db.get_clip(clips[0]["id"]),
                src,
                self.sysinfo,
            )

        self.assertEqual(len(captured_banners), 1)
        banner_cfg = captured_banners[0]
        self.assertIsNotNone(banner_cfg)
        self.assertEqual(banner_cfg.key_mode, "green")
        self.assertAlmostEqual(banner_cfg.key_similarity, 0.11, places=3)
        self.assertAlmostEqual(banner_cfg.key_blend, 0.04, places=3)

        banner_cfg.key_color = "0x14C832"
        cmd = processor.build_command(
            self.sysinfo.ffmpeg,
            src,
            Segment(0.0, 5.0),
            out_mp4,
            "center",
            "libx264",
            banner=banner_cfg,
        )
        self.assertIn(":0.110:0.040", " ".join(cmd))
