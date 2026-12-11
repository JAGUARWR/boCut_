"""Юнит-тесты Этапа 2: 8 залипалок (retention_bg) и режим «Фильмы».

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_retention_and_movies -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import pipeline, processor, retention_bg, splitter, transcriber  # noqa: E402
from core.processor import BannerSettings, SplitSettings  # noqa: E402
from core.splitter import Segment  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import config_bridge  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402
from utils import system_check  # noqa: E402


EXPECTED_RETENTION_IDS = [
    "ring_escape",
    "duplicator_traps",
    "spike_shaft",
    "spiral_pipe",
    "breaker_cluster",
    "laser_battle",
    "core_rings",
    "neon_rings",
]


class TestRetentionBackgrounds(unittest.TestCase):
    def test_all_8_presets_smoke_render_15_frames(self):
        presets = retention_bg.list_retention_presets()
        self.assertEqual([p["id"] for p in presets], EXPECTED_RETENTION_IDS)

        for pid in EXPECTED_RETENTION_IDS:
            frames = retention_bg.generate_frames(pid, count=15, width=270, height=240, fps=30, seed=123)
            self.assertEqual(len(frames), 15, pid)
            for f in frames:
                self.assertEqual(f.shape, (240, 270, 3), pid)
                self.assertEqual(f.dtype, np.uint8, pid)
            # Кадры реально анимируются и не полностью чёрные
            self.assertGreater(int(frames[-1].max()), 30, pid)
            self.assertFalse(np.array_equal(frames[0], frames[-1]), pid)

        with self.assertRaises(ValueError):
            retention_bg.create_simulation("unknown_preset")

    def test_all_8_presets_dynamics_preview_540x480_and_render_1080x960(self):
        for w, h in ((540, 480), (1080, 960)):
            for pid in EXPECTED_RETENTION_IDS:
                sim = retention_bg.create_simulation(pid, width=w, height=h, seed=77)
                dt = 1.0 / 30.0
                sampled: dict[int, np.ndarray] = {}
                for f_idx in range(91):
                    frame = sim.step(dt)
                    if f_idx in (0, 30, 90):
                        self.assertEqual(frame.shape, (h, w, 3), f"{pid} {w}x{h}")
                        self.assertEqual(frame.dtype, np.uint8)
                        sampled[f_idx] = frame.copy()

                diff_0_30 = int(np.count_nonzero(np.any(sampled[0] != sampled[30], axis=-1)))
                diff_30_90 = int(np.count_nonzero(np.any(sampled[30] != sampled[90], axis=-1)))
                diff_0_90 = int(np.count_nonzero(np.any(sampled[0] != sampled[90], axis=-1)))
                self.assertGreater(diff_0_30, 200, f"{pid} {w}x{h} кадры 0 и 30 не отличаются")
                self.assertGreater(diff_30_90, 200, f"{pid} {w}x{h} кадры 30 и 90 не отличаются")
                self.assertGreater(diff_0_90, 200, f"{pid} {w}x{h} кадры 0 и 90 не отличаются")

    def test_processor_filter_and_command_with_retention_and_banner(self):
        split = SplitSettings(region=(0.6, 0.6, 0.3, 0.3), cam_top=True, cam_pct=40, separator=True)
        banner = BannerSettings(path="demo_banner.png", position="center", offset_y=-300, scale_pct=60)
        cmd = processor.build_command(
            "ffmpeg",
            "stream.mp4",
            Segment(10.0, 25.0),
            "out.mp4",
            crop_mode="split",
            encoder="libx264",
            banner=banner,
            split=split,
            retention_video=Path("ret_bg.mp4"),
            pre_crop="crop=1920:800:0:140",
            audio_stream_index=2,
        )
        raw = " ".join(cmd)
        self.assertIn("ret_bg.mp4", raw)
        self.assertIn("[1:v]scale=1080:1152", raw)  # 40% cam => top=768, bot=1152
        self.assertIn("[2:v]format=rgba", raw)      # баннер сдвигается на [2:v]
        self.assertIn("vstack=inputs=2", raw)
        self.assertIn("[0:v]crop=1920:800:0:140[v_precrop]", raw)
        self.assertIn("0:a:2?", cmd)

    def test_real_ffmpeg_retention_render_if_available(self):
        try:
            sysinfo = system_check.check_system()
        except Exception:
            self.skipTest("FFmpeg не найден")
        with tempfile.TemporaryDirectory() as tmp:
            out_mp4 = Path(tmp) / "ring.mp4"
            res = retention_bg.render_retention_video(
                "ring_escape",
                duration=1.2,
                out_path=out_mp4,
                ffmpeg=sysinfo.ffmpeg,
                width=270,
                height=240,
                fps=30,
            )
            self.assertTrue(res.is_file())
            self.assertGreater(res.stat().st_size, 1500)


class TestMoviesMode(unittest.TestCase):
    def test_build_movie_parts_sequential_and_start_offsets(self):
        parts = splitter.build_movie_parts(
            duration=230.0,
            part_len=75.0,
            start_minute=0.0,
            start_part=1,
            movie_title="Интерстеллар",
        )
        # 230 / 75 -> 0..75, 75..150, 150..225, хвост 5с -> 4 части? 225..230 == 5.0с >= MIN_TAIL_SECONDS (5.0)
        # Если 229с -> хвост 4с приклеится к 3-й части! Проверим 229.0 и 230.0.
        self.assertEqual([p["start"] for p in parts], [0.0, 75.0, 150.0, 225.0])
        self.assertEqual([p["badge"] for p in parts], ["Часть 1", "Часть 2", "Часть 3", "Часть 4"])
        self.assertEqual([p["title"] for p in parts], [
            "Интерстеллар — Часть 1",
            "Интерстеллар — Часть 2",
            "Интерстеллар — Часть 3",
            "Интерстеллар — Часть 4",
        ])

        merged_tail = splitter.build_movie_parts(
            duration=229.0,
            part_len=75.0,
            start_minute=0.0,
            start_part=1,
            movie_title="Матрица",
        )
        self.assertEqual([(p["start"], p["end"]) for p in merged_tail], [(0.0, 75.0), (75.0, 150.0), (150.0, 229.0)])

        from_min = splitter.build_movie_parts(
            duration=400.0,
            part_len=80.0,
            start_minute=3.0,   # 180 сек
            start_part=5,
            movie_title="Дюна",
        )
        self.assertEqual(from_min[0]["start"], 180.0)
        self.assertEqual(from_min[0]["badge"], "Часть 5")
        self.assertEqual(from_min[1]["badge"], "Часть 6")

        from_part = splitter.build_movie_parts(
            duration=500.0,
            part_len=60.0,
            start_minute=0.0,
            start_part=4,       # (4-1)*60 = 180 сек
            movie_title="Начало",
        )
        self.assertEqual(from_part[0]["start"], 180.0)
        self.assertEqual(from_part[0]["badge"], "Часть 4")

    def test_ffprobe_audio_tracks_prefers_russian_by_default(self):
        payload_multi = {
            "streams": [
                {"index": 1, "codec_name": "aac", "channels": 2, "tags": {"language": "eng", "title": "Original"}},
                {"index": 2, "codec_name": "ac3", "channels": 6, "tags": {"language": "rus", "title": "Дубляж"}},
                {"index": 3, "codec_name": "aac", "channels": 2, "tags": {"language": "jpn"}},
            ]
        }
        parsed = splitter.parse_ffprobe_audio_tracks(payload_multi)
        self.assertEqual(len(parsed["tracks"]), 3)
        self.assertEqual(parsed["default_track"], 1)
        self.assertTrue(parsed["tracks"][1]["is_russian"])
        self.assertIn("RUS", parsed["tracks"][1]["label"])

        # Выбор по названию «Русский», если language-тег отсутствует
        payload_title_only = {
            "streams": [
                {"index": 1, "codec_name": "aac", "channels": 2, "tags": {"language": "eng"}},
                {"index": 2, "codec_name": "aac", "channels": 2, "tags": {"title": "Русский дубляж LostFilm"}},
            ]
        }
        self.assertEqual(splitter.parse_ffprobe_audio_tracks(payload_title_only)["default_track"], 1)

        # Fallback на дорожку 0, если русской нет
        payload_no_ru = {"streams": [{"index": 1, "codec_name": "aac", "channels": 2, "tags": {"language": "eng"}}]}
        self.assertEqual(splitter.parse_ffprobe_audio_tracks(payload_no_ru)["default_track"], 0)

    def test_cropdetect_parser_strips_letterbox_bars(self):
        stderr = (
            "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1919 y1:140 y2:939 w:1920 h:800 x:0 y:140 crop=1920:800:0:140\n"
            "[Parsed_cropdetect_0 @ 0x1] x1:0 x2:1919 y1:142 y2:937 w:1920 h:796 x:0 y:142 crop=1920:796:0:142\n"
        )
        # Union объединяет [140..940], чтобы не обрезать полезный кадр -> 1920x800
        self.assertEqual(processor.parse_cropdetect_output(stderr, src_w=1920, src_h=1080), "crop=1920:800:0:140")

        # Если чёрных полос почти нет (>=96% площади) — None
        no_bars = "[Parsed_cropdetect_0 @ 0x1] w:1920 h:1076 x:0 y:2 crop=1920:1076:0:2\n"
        self.assertIsNone(processor.parse_cropdetect_output(no_bars, src_w=1920, src_h=1080))

    def test_movies_pipeline_end_to_end_parts_and_ass_badge(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            movie_file = tpath / "Inception.mkv"
            movie_file.write_bytes(b"mkv_bytes")
            out_dir = tpath / "out"
            work_dir = tpath / "work"

            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            job_cfg = config_bridge.build_job_config(
                str(movie_file),
                {
                    "source_mode": "movies",
                    "crop_mode": "split",  # В фильмах сплит принудительно сбрасывается
                    "retention_enabled": True,
                    "retention_preset": "ring_escape",  # В фильмах залипалка отключается
                    "sub_style": "Выкл",
                    "audio_stream_index": 1,
                    "movie_autocrop": True,
                    "movie_split_mode": "parts",
                    "movie_part_len": 75,
                    "movie_start_min": 0,
                    "movie_start_part": 1,
                    "movie_part_badge": True,
                },
                sysinfo,
                out_dir,
            )
            self.assertEqual(job_cfg.crop_mode, "blur")
            self.assertIsNone(job_cfg.split)
            self.assertEqual(job_cfg.retention_preset, "ring_escape")
            self.assertTrue(job_cfg.movie_autocrop)

            captured_render: dict = {}

            def fake_render(ffmpeg, inp, segs, outd, cm, enc, **kw):
                captured_render["inp"] = Path(inp)
                captured_render["segs"] = segs
                captured_render["kw"] = kw
                res_paths = []
                for idx in range(len(segs)):
                    p = Path(outd) / f"clip_{idx + 1:03d}.mp4"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"rendered" * 3000)
                    res_paths.append(p)
                return res_paths

            with (
                mock.patch.object(splitter, "probe_duration", return_value=154.0),
                mock.patch.object(pipeline, "transcribe_words", side_effect=AssertionError("Whisper не нужен!")),
                mock.patch.object(pipeline, "detect_letterbox_crop", return_value="crop=1920:800:0:140"),
                mock.patch.object(pipeline, "render_clips", side_effect=fake_render),
            ):
                job_res = pipeline.run_job(job_cfg, work_dir=work_dir)

            # Исходник читается напрямую без копирования
            self.assertEqual(captured_render["inp"], movie_file)
            self.assertEqual(captured_render["kw"]["pre_crop"], "crop=1920:800:0:140")
            self.assertEqual(captured_render["kw"]["audio_stream_index"], 1)
            self.assertEqual(len(job_res.metas), 2)
            self.assertEqual(job_res.metas[0]["title"], "Inception — Часть 1")
            self.assertEqual(job_res.metas[1]["title"], "Inception — Часть 2")
            ass_files = captured_render["kw"]["subtitle_paths"]
            self.assertEqual(len(ass_files), 2)
            self.assertIn("Часть 1", ass_files[0].read_text(encoding="utf-8"))
            self.assertIn("Часть 2", ass_files[1].read_text(encoding="utf-8"))


class TestStage2Api(unittest.TestCase):
    def test_audio_tracks_and_retention_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            jobs = mock.MagicMock(spec=JobManager)
            app = studio_app.create_app(db=db, job_manager=jobs, web_dist=root / "no_dist")
            client = TestClient(app, headers={"X-API-Token": app.state.api_token})

            mkv = root / "film.mkv"
            mkv.write_bytes(b"fake_mkv")
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            fake_tracks = {
                "tracks": [
                    {"audio_index": 0, "stream_index": 1, "language": "eng", "title": "Orig", "codec": "aac", "channels": 2, "is_russian": False, "label": "Дорожка 1 · ENG"},
                    {"audio_index": 1, "stream_index": 2, "language": "rus", "title": "Дубляж", "codec": "ac3", "channels": 6, "is_russian": True, "label": "Дорожка 2 · RUS · Дубляж"},
                ],
                "default_track": 1,
            }
            with (
                mock.patch.object(studio_app, "check_system", return_value=sysinfo),
                mock.patch.object(studio_app.splitter, "probe_audio_tracks", return_value=fake_tracks),
            ):
                tr = client.post("/api/media/audio-tracks", json={"source": str(mkv)})
            self.assertEqual(tr.status_code, 200)
            self.assertEqual(tr.json()["default_track"], 1)

            rp = client.get("/api/retention/presets")
            self.assertEqual(rp.status_code, 200)
            self.assertEqual(len(rp.json()["presets"]), 8)

            prev = client.get("/api/retention/preview/ring_escape")
            self.assertEqual(prev.status_code, 200)
            self.assertEqual(prev.headers["content-type"], "image/png")
            hd_img = cv2.imdecode(np.frombuffer(prev.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(hd_img)
            assert hd_img is not None
            self.assertGreaterEqual(hd_img.shape[1], 480)
            self.assertEqual(hd_img.shape[:2], (640, 720))

            prev_thumb = client.get("/api/retention/preview/ring_escape?size=thumb")
            self.assertEqual(prev_thumb.status_code, 200)
            thumb_img = cv2.imdecode(np.frombuffer(prev_thumb.content, dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(thumb_img)
            assert thumb_img is not None
            self.assertEqual(thumb_img.shape[:2], (180, 240))

            # В режиме «Фильмы» ссылка отклоняется с понятным 400
            bad_movie = client.post("/api/projects", json={
                "source": "https://www.youtube.com/watch?v=abc",
                "config": {"source_mode": "movies"},
            })
            self.assertEqual(bad_movie.status_code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
