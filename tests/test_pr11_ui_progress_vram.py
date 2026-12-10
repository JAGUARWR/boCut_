"""Регрессионные тесты PR 11: живой прогресс моделей, пошаговая починка и >4 ГБ VRAM."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hardware, models_manager  # noqa: E402
from studio.server import repair as server_repair  # noqa: E402


class TestModelDownloadLiveProgress(unittest.TestCase):
    def tearDown(self) -> None:
        models_manager._downloading_keys.discard("whisper_large_v3_turbo")
        models_manager._clear_download_progress("whisper_large_v3_turbo")

    def test_record_model_byte_progress_updates_status_fields(self):
        models_manager._downloading_keys.add("whisper_large_v3_turbo")
        models_manager._record_model_byte_progress(
            "whisper_large_v3_turbo",
            544 * 1024 * 1024,
            1600 * 1024 * 1024,
            "model.bin",
        )
        # Мелкий файл (<1 МБ) не должен перебивать проценты и МБ основного файла.
        models_manager._record_model_byte_progress(
            "whisper_large_v3_turbo",
            2048,
            2048,
            "config.json",
        )
        with (
            mock.patch.object(models_manager, "is_bundled_model", return_value=False),
            mock.patch.object(models_manager, "is_model_installed", return_value=False),
        ):
            st = models_manager.get_model_status("whisper_large_v3_turbo")
        self.assertEqual(st["status"], "downloading")
        self.assertAlmostEqual(st["progress_pct"], 34.0, delta=0.2)
        self.assertAlmostEqual(st["downloaded_mb"], 544.0, delta=0.5)
        self.assertAlmostEqual(st["total_mb"], 1600.0, delta=0.5)
        self.assertEqual(st["stage"], "config.json")


class TestRepairLiveProgress(unittest.TestCase):
    def test_background_repair_reports_step_progress_and_api_endpoints(self):
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        step1_entered = threading.Event()
        release_step2 = threading.Event()

        def fake_run_repair(job_manager, on_step=None):
            s1 = {"id": "processes", "label": "Остановка процессов", "ok": True, "detail": "0"}
            if on_step:
                on_step(1, 6, "Остановка зависших процессов…", None)
                on_step(1, 6, s1["label"], s1)
                on_step(2, 6, "Обновление yt-dlp.exe…", None)
            step1_entered.set()
            release_step2.wait(timeout=5.0)
            s2 = {"id": "ytdlp", "label": "Обновление yt-dlp.exe", "ok": True, "detail": "2026.12"}
            if on_step:
                on_step(2, 6, s2["label"], s2)
            return {"ok": True, "steps": [s1, s2]}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = StudioDB(Path(tmp) / "studio.db")
            client = TestClient(
                studio_app.create_app(db=db, job_manager=JobManager(db), api_token="tok"),
                headers={"X-API-Token": "tok"},
            )
            with mock.patch.object(server_repair, "run_system_repair", side_effect=fake_run_repair):
                start_resp = client.post("/api/system/repair/start")
                self.assertEqual(start_resp.status_code, 200)
                self.assertTrue(step1_entered.wait(timeout=3.0))

                mid_resp = client.get("/api/system/repair/status")
                self.assertEqual(mid_resp.status_code, 200)
                mid = mid_resp.json()
                self.assertTrue(mid["running"])
                self.assertEqual(mid["current_step_index"], 2)
                self.assertEqual(mid["total_steps"], 6)
                self.assertEqual(len(mid["steps"]), 1)
                self.assertGreater(mid["progress_pct"], 0.0)

                release_step2.set()
                deadline = time.monotonic() + 3.0
                done = mid
                while time.monotonic() < deadline and done["running"]:
                    time.sleep(0.02)
                    done = client.get("/api/system/repair/status").json()

        self.assertFalse(done["running"])
        self.assertTrue(done["ok"])
        self.assertEqual(done["progress_pct"], 100.0)
        self.assertEqual(len(done["steps"]), 2)


class TestWindowsRegistry64BitVram(unittest.TestCase):
    def test_lookup_registry_reads_qw_memory_size_above_4gb(self):
        rx6600_bytes = 8573157376  # ~7.98 GiB (> 4 GiB limit of WMI AdapterRAM)

        class FakeKey:
            def __init__(self, sub: str | None = None) -> None:
                self.sub = sub

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open_key(root, subkey):
            if subkey.endswith("0000"):
                return FakeKey("0000")
            return FakeKey(None)

        def fake_enum_key(key, idx):
            if idx == 0:
                return "0000"
            raise OSError("no more")

        def fake_query(key, name):
            if name == "DriverDesc":
                return ("AMD Radeon RX 6600", 1)
            if name == "HardwareInformation.AdapterString":
                return ("AMD Radeon RX 6600".encode("utf-16-le"), 3)
            if name == "HardwareInformation.qwMemorySize":
                return (rx6600_bytes, 11)
            raise OSError("missing")

        fake_winreg = SimpleNamespace(
            HKEY_LOCAL_MACHINE=1,
            OpenKey=fake_open_key,
            EnumKey=fake_enum_key,
            QueryValueEx=fake_query,
        )
        fake_ps = SimpleNamespace(
            returncode=0,
            stdout=json.dumps([{"Name": "AMD Radeon RX 6600", "AdapterRAM": 4293918720}]),
        )
        with (
            mock.patch.dict(sys.modules, {"winreg": fake_winreg}),
            mock.patch.object(hardware.os, "name", "nt"),
            mock.patch.object(hardware.shutil, "which", return_value="powershell.exe"),
            mock.patch.object(hardware, "_run_quiet", return_value=fake_ps),
        ):
            name, total_gb, free_gb = hardware._detect_windows_gpu_fallback(["h264_amf", "libx264"])

        self.assertEqual(name, "AMD Radeon RX 6600")
        self.assertAlmostEqual(total_gb, 7.98, places=2)
        self.assertEqual(free_gb, 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
