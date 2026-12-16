"""Офлайн-тесты Retention Generator 2.0 (v1.7.4 pass 1)."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
from fastapi.testclient import TestClient

from core import retention_bg, retention_generator
from core.fs_utils import safe_replace_file
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager
from utils import system_check

EXPECTED_SCENES = [
    "ring_escape",
    "growing_bounce",
    "territory_clash",
    "pendulum_wave",
    "marble_cascade",
]
EXPECTED_PALETTES = ["cyberpunk", "synthwave", "acid", "ice", "gold", "pastel"]


class TestRetentionGeneratorScenes(unittest.TestCase):
    def test_preview_frames_for_all_scenes_and_palettes(self) -> None:
        for scene in EXPECTED_SCENES:
            for palette in EXPECTED_PALETTES:
                png = retention_generator.render_preview_png_bytes(
                    scene, palette, seed=11, width=240, height=200, warmup_frames=12
                )
                self.assertGreater(len(png), 1000, f"{scene}/{palette}")
                img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(img, f"{scene}/{palette}")
                assert img is not None
                self.assertEqual(img.shape, (200, 240, 3), f"{scene}/{palette}")
                self.assertGreater(int(img.max()), 40, f"чёрный кадр {scene}/{palette}")
                self.assertGreater(float(img.mean()), 2.0, f"чёрный кадр {scene}/{palette}")
                self.assertGreater(len(np.unique(img.reshape(-1, 3), axis=0)), 12, f"{scene}/{palette}")

    def test_all_five_scenes_frames_animate_and_match_size(self) -> None:
        for scene in EXPECTED_SCENES:
            sim = retention_generator.create_scene_sim(
                scene, "cyberpunk", width=180, height=160, seed=7, sound_enabled=True
            )
            frames = [sim.step(1.0 / 30.0).copy() for _ in range(12)]
            self.assertEqual(len(frames), 12)
            for frame in frames:
                self.assertEqual(frame.shape, (160, 180, 3), scene)
                self.assertEqual(frame.dtype, np.uint8, scene)
            self.assertGreater(int(frames[-1].max()), 30, scene)
            self.assertFalse(np.array_equal(frames[0], frames[-1]), f"{scene} не анимируется")

    def test_legacy_preview_uses_new_scene_and_keeps_dimensions(self) -> None:
        hd = retention_bg.render_preview_png("ring_escape", "hd")
        hd_img = cv2.imdecode(np.frombuffer(hd, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(hd_img)
        assert hd_img is not None
        self.assertEqual(hd_img.shape[:2], (640, 720))
        thumb = retention_bg.render_preview_png("ring_escape", "thumb")
        thumb_img = cv2.imdecode(np.frombuffer(thumb, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(thumb_img)
        assert thumb_img is not None
        self.assertEqual(thumb_img.shape[:2], (180, 240))
        self.assertEqual(len(retention_bg.list_retention_presets()), 8)

    def test_validate_generation_params(self) -> None:
        p = retention_generator.validate_generation_params(
            scene="growing_bounce",
            palette="acid",
            duration_sec=15,
            fps=60,
            speed="fast",
            aspect="full",
            sound_enabled=False,
            sound_volume=0.5,
            seed=123,
            name="my clip",
        )
        self.assertEqual(p["scene"], "growing_bounce")
        self.assertEqual(p["palette"], "acid")
        self.assertEqual(p["duration_sec"], 15.0)
        self.assertEqual(p["fps"], 60)
        self.assertEqual(p["aspect"], "full")
        self.assertFalse(p["sound_enabled"])
        self.assertEqual(p["seed"], 123)
        for bad in (
            {"scene": "unknown"},
            {"palette": "unknown"},
            {"duration_sec": 5},
            {"duration_sec": 91},
            {"fps": 24},
            {"speed": "warp"},
            {"aspect": "square"},
            {"sound_volume": 1.5},
            {"seed": "abc"},
        ):
            with self.assertRaises(ValueError, msg=str(bad)):
                retention_generator.validate_generation_params(**bad)


class TestRetentionGeneratorPipelineAndSound(unittest.TestCase):
    def test_frame_pipeline_and_procedural_wav_without_clipping(self) -> None:
        sim = retention_generator.create_scene_sim(
            "marble_cascade", "ice", width=192, height=160, seed=5, sound_enabled=True
        )
        frames = [sim.step(1.0 / 30.0) for _ in range(10)]
        self.assertEqual(frames[-1].shape, (160, 192, 3))
        self.assertEqual(frames[-1].dtype, np.uint8)

        # Даже при громкости 1.0 и плотном потоке событий пик остаётся ниже клиппинга.
        events = [
            {"t": i * 0.02, "pan": ((i % 5) - 2) / 2.0, "step": i % 10, "strength": 1.5}
            for i in range(120)
        ]
        audio = retention_generator.synthesize_soundtrack(events, 1.0, 1.0)
        self.assertEqual(audio.shape, (retention_generator.SOUND_SAMPLE_RATE, 2))
        self.assertEqual(audio.dtype, np.float32)
        peak = float(np.max(np.abs(audio)))
        self.assertGreater(peak, 0.05)
        self.assertLessEqual(peak, 0.941)
        silent = retention_generator.synthesize_soundtrack(events, 1.0, 0.0)
        self.assertEqual(float(np.max(np.abs(silent))), 0.0)

        with tempfile.TemporaryDirectory() as td:
            wav_path = retention_generator.write_soundtrack_wav(
                events, 1.0, 0.35, Path(td) / "sound.wav"
            )
            with wave.open(str(wav_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 2)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertEqual(wf.getframerate(), retention_generator.SOUND_SAMPLE_RATE)
                raw = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(raw, dtype="<i2")
            self.assertGreater(int(np.max(np.abs(pcm.astype(np.int32)))), 100)
            self.assertLessEqual(int(np.max(np.abs(pcm.astype(np.int32)))), 32767)

    def test_scenes_emit_sound_events_when_enabled(self) -> None:
        sim = retention_generator.create_scene_sim(
            "growing_bounce", "gold", width=200, height=176, seed=3, sound_enabled=True
        )
        for _ in range(90):
            sim.step(1.0 / 30.0)
        self.assertTrue(sim.sound_events, "сцена не записала ни одного звукового события")
        sample = sim.sound_events[0]
        self.assertIn("t", sample)
        self.assertIn("step", sample)
        self.assertIn("pan", sample)

    def test_short_clip_render_if_ffmpeg_available(self) -> None:
        try:
            sysinfo = system_check.check_system()
        except Exception:
            self.skipTest("FFmpeg не найден")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "short_neon.mp4"
            progress: list[float] = []
            res = retention_generator.render_scene_video(
                "ring_escape",
                "cyberpunk",
                out,
                duration_sec=1.0,
                fps=30,
                aspect="half",
                sound_enabled=True,
                sound_volume=0.3,
                seed=9,
                ffmpeg=sysinfo.ffmpeg,
                progress_cb=progress.append,
                width=192,
                height=160,
            )
            self.assertEqual(res, out)
            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 1500)
            self.assertEqual(progress[-1], 100.0)
            self.assertTrue(any(p > 0 for p in progress))
            self.assertFalse(list(Path(td).glob("*.part*")))


class TestRetentionGeneratorApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ret_dir = self.root / "retentions"
        self.ret_dir.mkdir(parents=True, exist_ok=True)
        self.db = StudioDB(self.root / "studio.db")
        self.token = "tok-v174"
        self.jobs = mock.MagicMock(spec=JobManager)
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.root / "no_dist",
            api_token=self.token,
        )
        self.client = TestClient(self.app, headers={"X-API-Token": self.token})
        self._patches = [
            mock.patch.object(studio_app.runtime, "retentions_dir", return_value=self.ret_dir),
            mock.patch.object(studio_app, "check_system", return_value=SimpleNamespace(ffmpeg="ffmpeg")),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _wait_status(self, job_id: str, *, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            resp = self.client.get(f"/api/retentions/generator/status/{job_id}")
            self.assertEqual(resp.status_code, 200, resp.text)
            last = resp.json()
            if last.get("status") != "running":
                return last
            time.sleep(0.03)
        self.fail(f"Задача не завершилась за {timeout} с: {last}")

    def test_meta_lists_scenes_palettes_and_ranges(self) -> None:
        resp = self.client.get("/api/retentions/generator/meta")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual([s["id"] for s in body["scenes"]], EXPECTED_SCENES)
        self.assertEqual([p["id"] for p in body["palettes"]], EXPECTED_PALETTES)
        for pal in body["palettes"]:
            self.assertEqual(len(pal["preview_colors"]), 3)
            for color in pal["preview_colors"]:
                self.assertTrue(color.startswith("#") and len(color) == 7)
        params = body["params"]
        self.assertEqual(params["duration_sec"]["min"], 10.0)
        self.assertEqual(params["duration_sec"]["max"], 90.0)
        self.assertEqual(params["duration_sec"]["default"], 30.0)
        self.assertEqual(params["fps"]["options"], [30, 60])
        self.assertEqual(params["sound_volume"]["default"], 0.35)
        self.assertEqual(params["sound_enabled"]["default"], True)

    def test_preview_endpoint_and_validation(self) -> None:
        r1 = self.client.get(
            "/api/retentions/generator/preview",
            params={"scene": "pendulum_wave", "palette": "pastel", "seed": "7", "aspect": "half"},
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r1.headers["content-type"], "image/png")
        img = cv2.imdecode(np.frombuffer(r1.content, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(img)
        assert img is not None
        self.assertEqual(img.shape[:2], (640, 720))
        self.assertGreater(int(img.max()), 40)
        r2 = self.client.get(
            "/api/retentions/generator/preview",
            params={"scene": "pendulum_wave", "palette": "pastel", "seed": "7", "aspect": "half"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.content, r2.content)

        full = self.client.get(
            "/api/retentions/generator/preview",
            params={"scene": "ring_escape", "palette": "gold", "seed": "3", "aspect": "full"},
        )
        self.assertEqual(full.status_code, 200)
        full_img = cv2.imdecode(np.frombuffer(full.content, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(full_img)
        assert full_img is not None
        self.assertEqual(full_img.shape[:2], (960, 540))

        for bad in (
            {"scene": "nope"},
            {"palette": "nope"},
            {"seed": "not-int"},
            {"aspect": "square"},
        ):
            r = self.client.get("/api/retentions/generator/preview", params=bad)
            self.assertEqual(r.status_code, 400, f"{bad}: {r.text}")

    def test_start_validation_returns_400(self) -> None:
        for bad in (
            {"scene": "nope", "palette": "cyberpunk", "duration_sec": 30},
            {"scene": "ring_escape", "palette": "nope", "duration_sec": 30},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 5},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 91},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "fps": 25},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "sound_volume": 2},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": "abc"},
        ):
            resp = self.client.post("/api/retentions/generator/start", json=bad)
            self.assertEqual(resp.status_code, 400, f"{bad}: {resp.text}")

    def test_start_status_done_persists_video(self) -> None:
        def fake_render(scene, palette, out_path, **kwargs):
            out = Path(out_path)
            part = out.with_name(out.name + ".part")
            part.write_bytes(b"part")
            progress_cb = kwargs.get("progress_cb")
            if progress_cb:
                progress_cb(40)
            part.write_bytes(b"fake-mp4" * 400)
            safe_replace_file(part, out)
            if progress_cb:
                progress_cb(100)
            return out

        with mock.patch.object(retention_generator, "render_scene_video", side_effect=fake_render):
            resp = self.client.post(
                "/api/retentions/generator/start",
                json={
                    "scene": "growing_bounce",
                    "palette": "acid",
                    "duration_sec": 15,
                    "fps": 60,
                    "speed": "fast",
                    "aspect": "half",
                    "sound_enabled": True,
                    "sound_volume": 0.4,
                    "seed": 77,
                    "name": "my_neon",
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["job_id"])
            self.assertEqual(body["name"], "my_neon.mp4")
            final = self._wait_status(body["job_id"])
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["progress"], 100)
        self.assertEqual(final["name"], "my_neon.mp4")
        self.assertEqual(Path(final["path"]), self.ret_dir / "my_neon.mp4")
        self.assertEqual(final["url"], "/api/retentions/my_neon.mp4")
        self.assertTrue((self.ret_dir / "my_neon.mp4").is_file())
        self.assertFalse(list(self.ret_dir.glob("*.part*")))
        self.assertIn("my_neon.mp4", [r["name"] for r in self.client.get("/api/retentions").json()["retentions"]])

    def test_cancel_removes_part_file_and_marks_cancelled(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def fake_cancel_render(scene, palette, out_path, **kwargs):
            out = Path(out_path)
            part = out.with_name(out.name + ".part")
            part.write_bytes(b"unfinished")
            started.set()
            cancel_event = kwargs.get("cancel_event")
            deadline = time.time() + 10.0
            while time.time() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    release.set()
                    raise retention_generator.RetentionGenerationCancelled("cancelled")
                time.sleep(0.01)
            raise RuntimeError("timeout")

        with mock.patch.object(retention_generator, "render_scene_video", side_effect=fake_cancel_render):
            resp = self.client.post(
                "/api/retentions/generator/start",
                json={"scene": "marble_cascade", "palette": "ice", "duration_sec": 30, "seed": 1, "name": "cancel_me"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            job_id = resp.json()["job_id"]
            self.assertTrue(started.wait(2.0))
            self.assertTrue((self.ret_dir / "cancel_me.mp4.part").is_file())
            cancel = self.client.post(f"/api/retentions/generator/cancel/{job_id}")
            self.assertEqual(cancel.status_code, 200, cancel.text)
            body = cancel.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["job_id"], job_id)
            self.assertEqual(body["status"], "cancelled")
            self.assertTrue(release.is_set())
        self.assertEqual(self._wait_status(job_id)["status"], "cancelled")
        self.assertFalse((self.ret_dir / "cancel_me.mp4").exists())
        self.assertFalse(list(self.ret_dir.glob("*.part*")))

    def test_shutdown_cancels_active_generator(self) -> None:
        started = threading.Event()

        def fake_block(scene, palette, out_path, **kwargs):
            out = Path(out_path)
            out.with_name(out.name + ".part").write_bytes(b"partial")
            started.set()
            cancel_event = kwargs.get("cancel_event")
            if cancel_event is not None:
                cancel_event.wait(5.0)
            raise retention_generator.RetentionGenerationCancelled("cancelled")

        with mock.patch.object(retention_generator, "render_scene_video", side_effect=fake_block):
            resp = self.client.post(
                "/api/retentions/generator/start",
                json={"scene": "pendulum_wave", "palette": "gold", "duration_sec": 30, "name": "shutdown_me"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertTrue(started.wait(2.0))
            self.app.state.shutdown_services()
            self.assertFalse(list(self.ret_dir.glob("*.part*")))
            deadline = time.time() + 3.0
            while time.time() < deadline:
                status = self.client.get(f"/api/retentions/generator/status/{resp.json()['job_id']}").json()
                if status["status"] != "running":
                    break
                time.sleep(0.03)
            self.assertEqual(status["status"], "cancelled")


if __name__ == "__main__":
    unittest.main(verbosity=2)
