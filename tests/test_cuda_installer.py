"""Офлайн-тесты докачки CUDA DLL и автодокачки при транскрибации.

Сеть полностью подменяется: ни PyPI, ни CDN не вызываются.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import cuda_installer, transcriber  # noqa: E402


def _wheel_bytes(dlls: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in dlls.items():
            zf.writestr(f"nvidia/lib/bin/{name}", body)
        zf.writestr("nvidia/lib-1.0.dist-info/METADATA", "Name: test")
        zf.writestr("nvidia/lib/bin/readme.txt", "not a dll")
    return buf.getvalue()


class _Resp:
    def __init__(self, payload: bytes, headers: dict | None = None) -> None:
        self._buf = io.BytesIO(payload)
        self.headers = headers or {"Content-Length": str(len(payload))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestSelectWheel(unittest.TestCase):
    def test_picks_win_amd64_and_skips_other_platforms(self):
        payload = {
            "urls": [
                {"filename": "x-1.0-cp312-cp312-manylinux_x86_64.whl", "url": "u1", "digests": {"sha256": "a" * 64}},
                {"filename": "x-1.0-py3-none-win_amd64.whl", "url": "u2", "digests": {"sha256": "b" * 64}},
                {"filename": "x-1.0-py3-none-win_amd64.whl", "url": "u3", "digests": {"sha256": "c" * 64}, "yanked": True},
                {"filename": "x-1.0.tar.gz", "url": "u4", "digests": {"sha256": "d" * 64}},
            ]
        }
        wheel = cuda_installer.select_wheel(payload)
        self.assertIsNotNone(wheel)
        self.assertEqual(wheel["url"], "u2")
        self.assertEqual(wheel["sha256"], "b" * 64)

    def test_returns_none_without_win_wheels(self):
        self.assertIsNone(cuda_installer.select_wheel({"urls": [
            {"filename": "x.tar.gz", "url": "u", "digests": {"sha256": "a" * 64}}
        ]}))

    def test_skips_versions_without_windows_wheel(self):
        # Реальный кейс: у свежего nvidia-cublas-cu12 нет win_amd64 — берём предыдущий.
        payload = {
            "info": {"version": "13.0.0"},
            "urls": [
                {"filename": "x-13.0.0-py3-none-manylinux_2_27_x86_64.whl", "url": "linux", "digests": {"sha256": "a" * 64}}
            ],
            "releases": {
                "13.0.0": [
                    {"filename": "x-13.0.0-py3-none-manylinux_2_27_x86_64.whl", "url": "linux", "digests": {"sha256": "a" * 64}}
                ],
                "12.9.2.10": [
                    {"filename": "x-12.9.2.10-py3-none-win_amd64.whl", "url": "win-new", "digests": {"sha256": "b" * 64}}
                ],
                "12.8.4.1": [
                    {"filename": "x-12.8.4.1-py3-none-win_amd64.whl", "url": "win-old", "digests": {"sha256": "c" * 64}}
                ],
            },
        }
        wheel = cuda_installer.select_wheel(payload)
        self.assertIsNotNone(wheel)
        self.assertEqual(wheel["url"], "win-new")
        self.assertEqual(wheel["version"], "12.9.2.10")


class TestInstall(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.data_dir = Path(self.tmp.name) / "boCut"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _payload(self, wheel: bytes) -> dict:
        return {
            "info": {"version": "12.4.5"},
            "urls": [{
                "filename": "nvidia-test-py3-none-win_amd64.whl",
                "url": "https://files.example/test.whl",
                "digests": {"sha256": hashlib.sha256(wheel).hexdigest()},
                "size": len(wheel),
            }],
        }

    def _run_install(self, wheel: bytes, *, sha: str | None = None, cancel_event=None):
        payload = self._payload(wheel)
        if sha is not None:
            payload["urls"][0]["digests"]["sha256"] = sha

        def fake_open(url: str, proxy, timeout: float = 60.0):
            if url.endswith("/json"):
                return _Resp(json.dumps(payload).encode("utf-8"))
            return _Resp(wheel)

        problems = iter([None, None, None, None, None])
        with (
            mock.patch.object(cuda_installer.runtime, "user_data_dir", return_value=self.data_dir),
            mock.patch.object(cuda_installer, "_open_url", side_effect=fake_open),
            mock.patch.object(cuda_installer.network, "resolve_active_proxy", return_value=None),
            mock.patch.object(transcriber, "_cuda_runtime_problem", side_effect=lambda: next(problems, None)),
            mock.patch.object(transcriber, "refresh_cuda_dll_dirs") as refresh,
        ):
            result = cuda_installer.install_cuda_dlls(cancel_event=cancel_event, force=True)
        return result, refresh

    def test_extracts_only_dlls_and_removes_temp_wheel(self):
        wheel = _wheel_bytes({
            "cublas64_12.dll": b"MZ" + b"0" * 128,
            "cublasLt64_12.dll": b"MZ" + b"1" * 64,
        })
        result, refresh = self._run_install(wheel)
        self.assertTrue(result["ok"], result)
        bin_dir = self.data_dir / "bin"
        names = sorted(p.name for p in bin_dir.glob("*.dll"))
        self.assertEqual(names, ["cublas64_12.dll", "cublasLt64_12.dll"])
        self.assertEqual(list(bin_dir.glob("*.whl*")), [], "временный .whl должен удаляться")
        refresh.assert_called_once()

    def test_bad_sha_does_not_write_dlls(self):
        wheel = _wheel_bytes({"cublas64_12.dll": b"MZ" + b"0" * 32})
        result, refresh = self._run_install(wheel, sha="0" * 64)
        self.assertFalse(result["ok"])
        self.assertIn("SHA-256", result["error"])
        self.assertEqual(list((self.data_dir / "bin").glob("*.dll")) if (self.data_dir / "bin").is_dir() else [], [])
        refresh.assert_not_called()

    def test_cancel_during_download(self):
        wheel = _wheel_bytes({"cublas64_12.dll": b"MZ" + b"0" * 32})
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(cuda_installer.CudaInstallCancelled):
            self._run_install(wheel, cancel_event=cancel)


class _FakeModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, media, **kwargs):
        self.calls.append(kwargs)
        seg = SimpleNamespace(end=5.0, words=[SimpleNamespace(word="тест", start=0.5, end=1.0)])
        return [seg], SimpleNamespace(duration=5.0, language="ru", language_probability=0.9)


class TestAutoInstallInTranscribe(unittest.TestCase):
    def setUp(self) -> None:
        transcriber._CUDA_AUTO_INSTALL_TRIED = False
        self.model = _FakeModel()

    def tearDown(self) -> None:
        transcriber._CUDA_AUTO_INSTALL_TRIED = False

    def _run(self, *, install_result, problems, install_side_effect=None, logs=None):
        ctor_devices: list[tuple[str, str]] = []

        def fake_ctor(*args, **kwargs):
            device = args[2] if len(args) > 2 else kwargs.get("device")
            compute = args[3] if len(args) > 3 else kwargs.get("compute_type")
            ctor_devices.append((device, compute))
            return self.model

        problems_iter = iter(problems)
        kwargs = {"side_effect": install_side_effect} if install_side_effect else {"return_value": install_result}
        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", side_effect=lambda: next(problems_iter, None)),
            mock.patch.object(transcriber, "_nvidia_gpu_present", return_value=True),
            mock.patch.object(cuda_installer, "install_cuda_dlls", **kwargs) as install_mock,
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch.object(transcriber, "_load_whisper_model", side_effect=fake_ctor),
        ):
            words = transcriber.transcribe_words(
                "audio.wav", model_size="small", device="cuda",
                compute_type="int8_float16", duration=30.0,
                log=(logs.append if logs is not None else None),
            )
        return ctor_devices, words, install_mock

    def test_success_keeps_cuda(self):
        logs: list[str] = []
        ctor, words, install_mock = self._run(
            install_result={"ok": True, "error": "", "installed": []},
            problems=["cublas64_12.dll", None],
            logs=logs,
        )
        install_mock.assert_called_once()
        self.assertEqual(ctor[0][0], "cuda")
        self.assertEqual(len(words), 1)
        self.assertTrue(any("Ускорение NVIDIA CUDA установлено" in m for m in logs), logs)

    def test_network_error_falls_back_to_cpu_and_is_not_repeated(self):
        logs: list[str] = []
        ctor, words, install_mock = self._run(
            install_result={"ok": False, "error": "нет сети", "installed": []},
            problems=["cublas64_12.dll", "cublas64_12.dll"],
            logs=logs,
        )
        self.assertEqual(ctor[0], ("cpu", "int8"))
        self.assertEqual(len(words), 1)
        self.assertTrue(any("Не удалось загрузить CUDA" in m for m in logs), logs)
        self.assertTrue(any("нет сети" in m for m in logs), logs)
        self.assertTrue(transcriber._CUDA_AUTO_INSTALL_TRIED)

        # Второй проект в этой же сессии не должен снова ходить в сеть.
        ctor2, _w2, install_mock2 = self._run(
            install_result={"ok": True}, problems=["cublas64_12.dll"], logs=logs,
        )
        install_mock2.assert_not_called()
        self.assertEqual(ctor2[0], ("cpu", "int8"))

    def test_cancel_during_autoinstall_raises_cancelled(self):
        with self.assertRaises(transcriber.CancelledError):
            self._run(
                install_result=None,
                problems=["cublas64_12.dll"],
                install_side_effect=cuda_installer.CudaInstallCancelled("отменено"),
            )

    def test_no_gpu_goes_cpu_without_install(self):
        ctor_devices: list[tuple[str, str]] = []

        def fake_ctor(*args, **kwargs):
            device = args[2] if len(args) > 2 else kwargs.get("device")
            compute = args[3] if len(args) > 3 else kwargs.get("compute_type")
            ctor_devices.append((device, compute))
            return self.model

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value="cublas64_12.dll"),
            mock.patch.object(transcriber, "_nvidia_gpu_present", return_value=False),
            mock.patch.object(cuda_installer, "install_cuda_dlls") as install_mock,
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch.object(transcriber, "_load_whisper_model", side_effect=fake_ctor),
        ):
            transcriber.transcribe_words("audio.wav", model_size="small", device="cuda", duration=30.0)
        install_mock.assert_not_called()
        self.assertEqual(ctor_devices[0], ("cpu", "int8"))


class TestCudaApi(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        db = StudioDB(Path(self.tmp.name) / "studio.db")
        self.app = studio_app.create_app(db=db, job_manager=JobManager(db), api_token="tok")
        self.client = TestClient(self.app, headers={"X-API-Token": "tok"})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_status_reports_missing_lib(self):
        with (
            mock.patch.object(cuda_installer, "has_nvidia_gpu", return_value=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value="cublas64_12.dll"),
        ):
            resp = self.client.get("/api/cuda/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["has_nvidia_gpu"])
        self.assertFalse(body["cuda_ready"])
        self.assertEqual(body["missing_lib"], "cublas64_12.dll")
        self.assertIn("dll_dir", body)

    def test_install_starts_background_job(self):
        started = threading.Event()

        def fake_install(**kwargs):
            started.set()
            return {"ok": True, "error": "", "installed": []}

        with (
            mock.patch.object(cuda_installer, "has_nvidia_gpu", return_value=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value="cublas64_12.dll"),
            mock.patch.object(cuda_installer, "install_cuda_dlls", side_effect=fake_install),
        ):
            resp = self.client.post("/api/cuda/install")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["ok"])
            self.assertTrue(started.wait(5.0), "фоновая установка не запустилась")
        self.assertFalse(transcriber._CUDA_AUTO_INSTALL_TRIED, "кнопка должна сбрасывать флаг повторной попытки")

    def test_install_returns_ready_without_download(self):
        with (
            mock.patch.object(cuda_installer, "has_nvidia_gpu", return_value=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(cuda_installer, "install_cuda_dlls") as install_mock,
        ):
            resp = self.client.post("/api/cuda/install")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["cuda_ready"])
        install_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
