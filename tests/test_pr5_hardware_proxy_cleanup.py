"""Тесты PR 5: fallback-детект AMD/Intel GPU, потокобезопасный прокси моделей, отмена _cut_direct_section и StalledDownload."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, hardware, models_manager, transcriber


class TestPr5HardwareFallback(unittest.TestCase):
    def test_detect_hardware_amd_and_intel_fallback_without_nvidia(self) -> None:
        cim_payload = json.dumps([
            {"Name": "Microsoft Basic Display Adapter", "AdapterRAM": 0},
            {"Name": "Intel(R) UHD Graphics 770", "AdapterRAM": 1073741824},
            {"Name": "AMD Radeon RX 6700 XT", "AdapterRAM": 4293918720},
        ])
        with (
            mock.patch.object(hardware.os, "name", "nt"),
            mock.patch("core.hardware._detect_cpu", return_value=("Ryzen 7", 8, 16)),
            mock.patch("core.hardware._detect_ram", return_value=(32.0, 20.0)),
            mock.patch("core.hardware._detect_nvidia_gpu", return_value=("", 0.0, 0.0)),
            mock.patch("core.hardware._probe_encoders_cached", return_value=(["h264_amf", "libx264"], "ffmpeg 7")),
            mock.patch("core.hardware.shutil.which", return_value="powershell.exe"),
            mock.patch(
                "core.hardware._run_quiet",
                return_value=types.SimpleNamespace(returncode=0, stdout=cim_payload),
            ),
        ):
            prof_amd = hardware.detect_hardware(ffmpeg="ffmpeg_amf", force_refresh=True)

        self.assertEqual(prof_amd.gpu_name, "AMD Radeon RX 6700 XT")
        self.assertFalse(prof_amd.whisper_cuda_ok)
        plan_amd = hardware.resolve_execution_plan(prof_amd, "auto")
        self.assertEqual(plan_amd.encoder, "h264_amf")
        self.assertEqual(plan_amd.whisper_device, "cpu")
        self.assertEqual(
            transcriber.resolve_whisper_model("auto", cuda_available=prof_amd.whisper_cuda_ok, vram_mb=0),
            "small",
        )

        cim_intel = json.dumps({"Name": "Intel(R) Arc A750 Graphics", "AdapterRAM": 4293918720})
        with (
            mock.patch.object(hardware.os, "name", "nt"),
            mock.patch("core.hardware._detect_cpu", return_value=("Core i5", 6, 12)),
            mock.patch("core.hardware._detect_ram", return_value=(16.0, 10.0)),
            mock.patch("core.hardware._detect_nvidia_gpu", return_value=("", 0.0, 0.0)),
            mock.patch("core.hardware._probe_encoders_cached", return_value=(["h264_qsv", "libx264"], "ffmpeg 7")),
            mock.patch("core.hardware.shutil.which", return_value="powershell.exe"),
            mock.patch(
                "core.hardware._run_quiet",
                return_value=types.SimpleNamespace(returncode=0, stdout=cim_intel),
            ),
        ):
            prof_intel = hardware.detect_hardware(ffmpeg="ffmpeg_qsv", force_refresh=True)

        self.assertEqual(prof_intel.gpu_name, "Intel(R) Arc A750 Graphics")
        self.assertFalse(prof_intel.whisper_cuda_ok)


class TestPr5ModelsProxyLock(unittest.TestCase):
    def test_hf_download_file_serializes_proxy_env_and_restores_in_finally(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seen_proxies: list[tuple[str | None, str | None]] = []
            active = {"count": 0, "overlap": False}
            count_lock = threading.Lock()

            def fake_hf_hub_download(repo_id, filename, cache_dir, force_download=False):
                with count_lock:
                    active["count"] += 1
                    if active["count"] > 1:
                        active["overlap"] = True
                try:
                    seen_proxies.append((os.environ.get("HTTP_PROXY"), os.environ.get("HTTPS_PROXY")))
                    time.sleep(0.05)
                    if os.environ.get("HTTP_PROXY") == "http://fail-proxy:9999":
                        raise RuntimeError("proxy failed")
                    src = Path(cache_dir) / "model.bin"
                    src.parent.mkdir(parents=True, exist_ok=True)
                    src.write_bytes(b"weights")
                    return str(src)
                finally:
                    with count_lock:
                        active["count"] -= 1

            old_http = os.environ.get("HTTP_PROXY")
            old_https = os.environ.get("HTTPS_PROXY")
            old_ep = os.environ.get("HF_ENDPOINT")
            os.environ["HTTP_PROXY"] = "http://orig:1111"
            os.environ["HTTPS_PROXY"] = "http://orig:1111"
            os.environ["HF_ENDPOINT"] = "https://orig-ep.local"
            try:
                fake_mod = types.SimpleNamespace(hf_hub_download=fake_hf_hub_download)
                errors: list[Exception] = []

                def run_ok(idx: int, proxy: str):
                    try:
                        models_manager._hf_download_file(
                            "repo/ok",
                            f"file_{idx}.bin",
                            root / f"out_{idx}.bin",
                            proxy=proxy,
                        )
                    except Exception as exc:
                        errors.append(exc)

                def run_fail():
                    try:
                        models_manager._hf_download_file(
                            "repo/fail",
                            "fail.bin",
                            root / "fail.bin",
                            proxy="http://fail-proxy:9999",
                        )
                    except RuntimeError:
                        pass

                with mock.patch.dict("sys.modules", {"huggingface_hub": fake_mod}):
                    t1 = threading.Thread(target=run_ok, args=(1, "http://p1:8080"))
                    t2 = threading.Thread(target=run_ok, args=(2, "http://p2:8080"))
                    t3 = threading.Thread(target=run_fail)
                    t1.start()
                    t2.start()
                    t3.start()
                    t1.join(timeout=10.0)
                    t2.join(timeout=10.0)
                    t3.join(timeout=10.0)

                self.assertEqual(errors, [])
                self.assertFalse(active["overlap"], "_hf_download_file не синхронизировал доступ к os.environ")
                self.assertEqual(os.environ.get("HTTP_PROXY"), "http://orig:1111")
                self.assertEqual(os.environ.get("HTTPS_PROXY"), "http://orig:1111")
                self.assertEqual(os.environ.get("HF_ENDPOINT"), "https://orig-ep.local")
                self.assertTrue((root / "out_1.bin").is_file())
                self.assertTrue((root / "out_2.bin").is_file())
            finally:
                for key, val in (("HTTP_PROXY", old_http), ("HTTPS_PROXY", old_https), ("HF_ENDPOINT", old_ep)):
                    if val is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = val


class TestPr5DownloaderCancelAndStall(unittest.TestCase):
    def test_cut_direct_section_cancels_and_registers_process(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "sec.mp4"
            ev = threading.Event()
            registered: list[object] = []
            unregistered: list[object] = []

            class FakeProc:
                def __init__(self) -> None:
                    self.pid = 77777
                    self.stderr = io.BytesIO(b"")
                    self._killed = False

                def poll(self):
                    return 1 if self._killed else None

                def wait(self, timeout=None):
                    return 1

                def kill(self):
                    self._killed = True

            fake_proc = FakeProc()

            def fake_kill(p):
                if p is fake_proc:
                    fake_proc.kill()

            timer = threading.Timer(0.15, ev.set)
            timer.start()
            try:
                with (
                    mock.patch("core.downloader.subprocess.Popen", return_value=fake_proc),
                    mock.patch("core.downloader.runtime.kill_process_tree", side_effect=fake_kill) as m_kill,
                ):
                    with self.assertRaises(downloader.DownloadCancelled):
                        downloader._cut_direct_section(
                            "https://example.com/video.mp4",
                            out_path,
                            10.0,
                            20.0,
                            Path(td),
                            cancel_event=ev,
                            register_process=registered.append,
                            unregister_process=unregistered.append,
                        )
            finally:
                timer.cancel()

            self.assertEqual(registered, [fake_proc])
            self.assertEqual(unregistered, [fake_proc])
            self.assertGreaterEqual(m_kill.call_count, 1)

    def test_download_video_retries_on_stalled_download(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = {"n": 0}
            logs: list[str] = []

            class FakeYDL:
                def __init__(self, opts) -> None:
                    self.opts = opts

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def extract_info(self, url, download=True):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise downloader.StalledDownload("скорость ниже 45 КБ/с больше 90 с")
                    out_file = root / "vid123.mp4"
                    out_file.write_bytes(b"v" * 2048)
                    return {"requested_downloads": [{"filepath": str(out_file)}]}

            with (
                mock.patch("core.downloader.runtime.is_frozen", return_value=False),
                mock.patch("core.downloader._effective_client_attempts", return_value=(None,)),
                mock.patch("core.downloader.time.sleep"),
                mock.patch("yt_dlp.YoutubeDL", FakeYDL),
            ):
                got = downloader.download_video(
                    "https://example.com/watch?v=1",
                    root,
                    root,
                    log=logs.append,
                    use_cache=False,
                )

            self.assertTrue(got.is_file())
            self.assertEqual(calls["n"], 2)
            self.assertTrue(any("зависла" in m.lower() for m in logs))
