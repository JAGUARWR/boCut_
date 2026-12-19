"""Регрессионные тесты найденных падений и зависаний boCut v1.1.3.

Покрывают:
- cv2.CascadeClassifier (удалён в OpenCV 5.x -> пин requirements на 4.x);
- haar-fallback умного кропа (каскад строится один раз, detect не падает);
- дедлок stderr-пайпа FFmpeg в Renderer.render_clip (многочасовой stall);
- дедлок stderr-пайпа при генерации залипалки (вечное зависание);
- зависание бота из-за нечитаемого stderr=PIPE у /api/bot/start;
- frozen-совместимый selftest cv2 (studio.desktop --selftest).

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m pytest tests/test_crash_hang_regressions.py -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from core import processor, reframe, retention_bg  # noqa: E402
from utils import system_check  # noqa: E402

# Реальный дочерний процесс: сначала >4 КБ в stderr (переполнение pipe-буфера),
# затем прогресс в stdout. Воспроизводит дедлок нечитаемого stderr.
_STDERR_FLOOD_THEN_PROGRESS = (
    "import sys\n"
    "sys.stderr.write('E' * 200000 + '\\n')\n"
    "sys.stderr.flush()\n"
    "sys.stdout.write('out_time_us=500000\\nout_time_us=1000000\\nprogress=end\\n')\n"
    "sys.stdout.flush()\n"
)

_STDERR_FLOOD_THEN_FAIL = (
    "import sys\n"
    "sys.stderr.write('E' * 200000 + '\\n')\n"
    "sys.stderr.write('boom: encoder failed\\n')\n"
    "sys.stderr.flush()\n"
    "sys.exit(3)\n"
)

# Реальный дочерний процесс вместо ffmpeg: льёт stderr, затем вычитывает stdin
# и создаёт staged-файл. Воспроизводит взаимную блокировку пайпов залипалки.
_RETENTION_CHILD = (
    "import sys\n"
    "sys.stderr.write('E' * 200000 + '\\n')\n"
    "sys.stderr.flush()\n"
    "sys.stdin.buffer.read()\n"
    "with open(sys.argv[1], 'wb') as fh:\n"
    "    fh.write(b'x' * 2048)\n"
)


class TestOpenCvApi(unittest.TestCase):
    def test_cascade_classifier_import_and_call(self):
        """Прямой импорт и вызов cv2.CascadeClassifier (краш в OpenCV 5.1)."""
        self.assertTrue(hasattr(cv2, "CascadeClassifier"))
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        self.assertFalse(cascade.empty())
        gray = np.zeros((240, 320), dtype=np.uint8)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
        self.assertEqual(len(faces), 0)

    def test_requirements_pin_opencv_below_5(self):
        text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        line = next(ln for ln in text.splitlines() if ln.strip().startswith("opencv-python"))
        self.assertIn("<5", line.replace(" ", ""))


class TestReframeHaarFallback(unittest.TestCase):
    def test_haar_detector_built_once_and_detect_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp)
            with mock.patch.object(reframe.runtime, "models_dir", return_value=empty), \
                    mock.patch.object(reframe, "_MODEL", empty / "yunet.onnx"):
                kind, det = reframe._make_detector()
            self.assertEqual(kind, "haar")
            self.assertIsInstance(det, cv2.CascadeClassifier)
            frame = np.zeros((180, 320, 3), dtype=np.uint8)
            self.assertEqual(reframe._detect((kind, det), frame), [])
            # Повторный detect использует тот же каскад (без пересборки на кадр).
            self.assertEqual(reframe._detect((kind, det), frame), [])

    @unittest.skipUnless(system_check._find_binary("ffprobe"), "FFmpeg не найден")
    def test_build_crop_path_with_haar_fallback_real_video(self):
        """Полный умный кроп на реальном видео без YuNet-модели (haar-путь)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vid = root / "sample.avi"
            writer = cv2.VideoWriter(
                str(vid), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (320, 180))
            self.assertTrue(writer.isOpened())
            for i in range(30):
                writer.write(np.full((180, 320, 3), i * 8, dtype=np.uint8))
            writer.release()
            with mock.patch.object(reframe.runtime, "models_dir", return_value=root), \
                    mock.patch.object(reframe, "_MODEL", root / "yunet.onnx"):
                path = reframe.build_crop_path(vid, 0.0, 2.5)
            self.assertIsNotNone(path)
            self.assertEqual(path["faces"], 0)
            self.assertEqual(path["coverage"], 0.0)
            self.assertGreaterEqual(len(path["times"]), 2)


class TestRendererStderrDrain(unittest.TestCase):
    def test_render_clip_survives_stderr_flood(self):
        """Рендер не зависает, когда ffmpeg пишет >4 КБ в stderr до прогресса."""
        renderer = processor.Renderer()
        t0 = time.monotonic()
        renderer.render_clip(
            [sys.executable, "-c", _STDERR_FLOOD_THEN_PROGRESS], duration=1.0)
        self.assertLess(time.monotonic() - t0, 60.0)

    def test_render_clip_failure_still_reports_stderr(self):
        renderer = processor.Renderer()
        with self.assertRaises(RuntimeError) as ctx:
            renderer.render_clip(
                [sys.executable, "-c", _STDERR_FLOOD_THEN_FAIL], duration=1.0)
        self.assertIn("кодом 3", str(ctx.exception))
        self.assertIn("boom:", str(ctx.exception))


class TestRetentionStderrDrain(unittest.TestCase):
    def test_render_retention_video_survives_stderr_flood(self):
        """Генерация залипалки не зависает на взаимной блокировке stdin/stderr."""
        real_popen = subprocess.Popen
        sentinel = "fake-ffmpeg-stderr-flood"

        def popen_wrapper(cmd, **kwargs):
            if cmd and cmd[0] == sentinel:
                return real_popen([sys.executable, "-c", _RETENTION_CHILD, cmd[-1]], **kwargs)
            return real_popen(cmd, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ret.mp4"
            result: list[Path] = []
            errors: list[BaseException] = []

            def target():
                try:
                    with mock.patch.object(retention_bg.subprocess, "Popen", side_effect=popen_wrapper):
                        result.append(retention_bg.render_retention_video(
                            "ring_escape", duration=1.0, out_path=out,
                            ffmpeg=sentinel, width=64, height=64, fps=15))
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=target, daemon=True)
            worker.start()
            worker.join(timeout=60)
            self.assertFalse(worker.is_alive(), "render_retention_video завис (дедлок пайпов)")
            self.assertFalse(errors, f"render_retention_video упал: {errors}")
            self.assertEqual(result, [out])
            self.assertTrue(out.is_file())


class TestBotStartNoPipe(unittest.TestCase):
    def test_bot_stderr_goes_to_file_not_pipe(self):
        from fastapi.testclient import TestClient
        from studio.server import app as studio_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            app = studio_app.create_app(db=db, web_dist=root / "no_dist")
            client = TestClient(app, headers={"X-API-Token": app.state.api_token})
            captured: dict = {}
            fake_proc = SimpleNamespace(
                pid=4242,
                poll=lambda: None,
                terminate=lambda: None,
                wait=lambda timeout=None: 0,
                kill=lambda: None,
            )

            def fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return fake_proc

            with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": "t", "TG_ALLOWED_USER_IDS": "1"}), \
                    mock.patch.object(studio_app.runtime, "logs_dir", return_value=root / "logs"), \
                    mock.patch.object(studio_app.subprocess, "Popen", side_effect=fake_popen):
                resp = client.post("/api/bot/start")
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.json()["running"])
                stderr = captured["kwargs"]["stderr"]
                self.assertNotEqual(stderr, subprocess.PIPE)
                self.assertTrue(hasattr(stderr, "fileno"))
                log_handle = app.state.bot_log
                self.assertIsNotNone(log_handle)
                stop = client.post("/api/bot/stop")
                self.assertEqual(stop.status_code, 200)
                self.assertTrue(log_handle.closed)
                self.assertTrue((root / "logs" / "bot.log").is_file())


class TestDesktopSelftest(unittest.TestCase):
    def test_selftest_subprocess_ok(self):
        """Тот же selftest, что вызывается у frozen boCut.exe, в реальном процессе."""
        with tempfile.TemporaryDirectory() as tmp:
            res_path = Path(tmp) / "selftest.json"
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            # Exercise the same OpenCV checks without starting the desktop entry point when prohibited.
            module = "studio.selftest" if env.get("BOCUT_NO_DESKTOP") == "1" else "studio.desktop"
            proc = subprocess.run(
                [sys.executable, "-m", module, "--selftest", "--result-file", str(res_path)],
                cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120, env=env,
            )
            self.assertTrue(res_path.is_file(), proc.stderr[-500:])
            data = json.loads(res_path.read_text(encoding="utf-8"))
            self.assertEqual(proc.returncode, 0, data)
            self.assertTrue(data["ok"], data)
            self.assertTrue(data["cascade_ok"], data)
            self.assertTrue(data["yunet_ok"], data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
