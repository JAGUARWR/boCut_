"""Регрессионные тесты PR 9: фиксы P0/P1 багов v1.2.8 (360p, CUDA, Whisper VOD, audit)."""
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

from core import cuda_installer, downloader, source_cache, transcriber  # noqa: E402
from scripts import audit_public_export  # noqa: E402


class TestYoutube360pAndShortsFixes(unittest.TestCase):
    def test_video_height_uses_short_side_for_shorts_and_custom_ffprobe(self):
        fake_proc = SimpleNamespace(returncode=0, stdout="360,640\n", stderr="")
        with mock.patch("utils.system_check.run_hidden", return_value=fake_proc) as run_mock:
            h = downloader._video_height(Path("short.mp4"), ffprobe="C:/custom/ffprobe.exe")
        self.assertEqual(h, 360)
        cmd = run_mock.call_args[0][0]
        self.assertEqual(cmd[0], "C:/custom/ffprobe.exe")
        self.assertIn("stream=width,height", cmd)

    def test_low_quality_file_and_part_are_removed_before_next_client(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "vid123.mp4"
            part_file = tmp_dir / "vid123.mp4.part"
            attempt_snapshots: list[tuple[bool, bool]] = []
            call_idx = {"n": 0}

            def fake_run_cli(exe, cli_args, **kwargs):
                attempt_snapshots.append((out_file.exists(), part_file.exists()))
                call_idx["n"] += 1
                out_file.write_bytes(b"video" * 500)
                if call_idx["n"] == 1:
                    part_file.write_bytes(b"part")
                return str(out_file) + "\n"

            def fake_height(path, ffprobe=None):
                return 360 if call_idx["n"] == 1 else 1080

            with (
                mock.patch.object(downloader.runtime, "is_frozen", return_value=True),
                mock.patch.object(downloader, "_find_ytdlp_exe_or_none", return_value="yt-dlp.exe"),
                mock.patch.object(downloader, "_run_ytdlp_cli", side_effect=fake_run_cli),
                mock.patch.object(downloader, "_video_height", side_effect=fake_height),
                mock.patch.object(downloader, "build_ytdlp_opts", return_value={"format": "bv*+ba/b"}),
            ):
                res = downloader.download_video(
                    "https://www.youtube.com/watch?v=vid123",
                    tmp_dir,
                    tmp_dir,
                    max_quality="1080p",
                    use_cache=False,
                )

        self.assertEqual(res, out_file)
        self.assertEqual(call_idx["n"], 2)
        self.assertEqual(
            attempt_snapshots,
            [(False, False), (False, False)],
            "Перед 2-й попыткой 360p файл и .part обязаны быть удалены",
        )

    def test_pure_360p_video_falls_back_after_first_round_without_network_error(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "only360.mp4"
            calls = {"n": 0}
            logs: list[str] = []

            def fake_run_cli(exe, cli_args, **kwargs):
                calls["n"] += 1
                out_file.write_bytes(b"360p" * 500)
                return str(out_file) + "\n"

            with (
                mock.patch.object(downloader.runtime, "is_frozen", return_value=True),
                mock.patch.object(downloader, "_find_ytdlp_exe_or_none", return_value="yt-dlp.exe"),
                mock.patch.object(downloader, "_run_ytdlp_cli", side_effect=fake_run_cli),
                mock.patch.object(downloader, "_video_height", return_value=360),
                mock.patch.object(downloader, "build_ytdlp_opts", return_value={"format": "bv*+ba/b"}),
            ):
                res = downloader.download_video(
                    "https://www.youtube.com/watch?v=only360",
                    tmp_dir,
                    tmp_dir,
                    max_quality="1080p",
                    use_cache=False,
                    log=logs.append,
                )

        self.assertEqual(res, out_file)
        self.assertEqual(calls["n"], 3, "Должен пройти 1 раунд из 3 клиентов без 2-го раунда (6 скачиваний)")
        self.assertTrue(any("только в 360p" in m for m in logs), logs)

    def test_source_cache_accepts_480p_and_rejects_360p(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "cache"
            key = "k" * 16
            entry = root / key
            entry.mkdir(parents=True)
            (entry / "video.mp4").write_bytes(b"x" * 4096)
            (entry / "meta.json").write_text(
                json.dumps({
                    "key": key,
                    "source_url": "https://youtu.be/abc",
                    "title": "t",
                    "height": 480,
                    "requested_height": 1080,
                    "duration": 10.0,
                    "is_full": True,
                }),
                encoding="utf-8",
            )
            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache, "canonical_source_key", return_value=key),
                mock.patch.object(source_cache, "_probe_video_info", return_value=(10.0, 480)),
            ):
                self.assertIsNotNone(source_cache.lookup_cached_video("https://youtu.be/abc", max_quality="1080p"))
            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache, "canonical_source_key", return_value=key),
                mock.patch.object(source_cache, "_probe_video_info", return_value=(10.0, 360)),
            ):
                self.assertIsNone(source_cache.lookup_cached_video("https://youtu.be/abc", max_quality="1080p"))


class TestCudaInstallerSocksAndProgress(unittest.TestCase):
    def test_open_url_passes_socks5h_proxy_to_httpx(self):
        seen_kwargs: dict = {}

        class FakeResp:
            headers = {"Content-Length": "5"}

            def raise_for_status(self):
                return None

            def iter_bytes(self, chunk_size=1024):
                yield b"hello"

        class FakeStreamCM:
            def __enter__(self):
                return FakeResp()

            def __exit__(self, *a):
                return False

        class FakeClient:
            def __init__(self, **kwargs):
                seen_kwargs.update(kwargs)

            def stream(self, method, url):
                return FakeStreamCM()

            def close(self):
                pass

        with mock.patch("httpx.Client", FakeClient):
            with cuda_installer._open_url("https://pypi.org/pypi/test/json", "socks5h://127.0.0.1:1080") as r:
                data = r.read()

        self.assertEqual(data, b"hello")
        self.assertEqual(seen_kwargs.get("proxy"), "socks5h://127.0.0.1:1080")

    def test_install_updates_state_progress_without_on_progress_callback(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("nvidia/lib/bin/cublas64_12.dll", b"MZ" + b"0" * 4096)
        wheel = buf.getvalue()
        payload = {
            "info": {"version": "12.4.5"},
            "urls": [{
                "filename": "nvidia-test-py3-none-win_amd64.whl",
                "url": "https://files.example/test.whl",
                "digests": {"sha256": hashlib.sha256(wheel).hexdigest()},
                "size": len(wheel),
            }],
        }

        class FakeResp:
            def __init__(self, data: bytes):
                self._b = io.BytesIO(data)
                self.headers = {"Content-Length": str(len(data))}

            def read(self, n: int = -1) -> bytes:
                return self._b.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        observed_pcts: list[float] = []

        def fake_open(url: str, proxy, timeout: float = 60.0):
            if url.endswith("/json"):
                return FakeResp(json.dumps(payload).encode("utf-8"))
            observed_pcts.append(cuda_installer.get_state()["progress_pct"])
            return FakeResp(wheel)

        orig_set_state = cuda_installer._set_state

        def spy_set_state(**kwargs):
            orig_set_state(**kwargs)
            if "progress_pct" in kwargs:
                observed_pcts.append(float(kwargs["progress_pct"]))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp) / "boCut"
            with (
                mock.patch.object(cuda_installer.runtime, "user_data_dir", return_value=data_dir),
                mock.patch.object(cuda_installer, "_open_url", side_effect=fake_open),
                mock.patch.object(cuda_installer.network, "resolve_active_proxy", return_value=None),
                mock.patch.object(cuda_installer, "_set_state", side_effect=spy_set_state),
                mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
                mock.patch.object(transcriber, "refresh_cuda_dll_dirs"),
            ):
                res = cuda_installer.install_cuda_dlls(force=True)

        self.assertTrue(res["ok"])
        self.assertTrue(any(0.0 < p < 98.0 for p in observed_pcts), observed_pcts)

    def test_cuda_status_skips_windll_check_without_nvidia_gpu(self):
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = StudioDB(Path(tmp) / "studio.db")
            client = TestClient(
                studio_app.create_app(db=db, job_manager=JobManager(db), api_token="tok"),
                headers={"X-API-Token": "tok"},
            )
            with (
                mock.patch.object(cuda_installer, "has_nvidia_gpu", return_value=False),
                mock.patch.object(transcriber, "_cuda_runtime_problem") as prob_mock,
            ):
                resp = client.get("/api/cuda/status")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["has_nvidia_gpu"])
        prob_mock.assert_not_called()


class TestWhisperChunkingAndFallbackFixes(unittest.TestCase):
    def test_cuda_fallback_preserves_chunked_mode_on_long_vod(self):
        class BrokenCudaModel:
            def transcribe(self, media, **kwargs):
                raise RuntimeError("cuda runtime failure")

        class GoodCpuModel:
            def transcribe(self, media, **kwargs):
                seg = SimpleNamespace(
                    end=5.0,
                    words=[SimpleNamespace(word="слово", start=1.0, end=1.4)],
                )
                return [seg], SimpleNamespace(duration=5.0, language="ru", language_probability=0.95)

        chunk_calls: list[tuple[float, float]] = []

        def fake_read(ffmpeg_bin, src, start, dur):
            chunk_calls.append((start, dur))
            return [0.0] * 1600

        def fake_load(cls, model_size, device, compute_type, cpu_threads, log, **kwargs):
            return BrokenCudaModel() if device == "cuda" else GoodCpuModel()

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_ffmpeg_bin", return_value="ffmpeg"),
            mock.patch.object(transcriber, "_read_chunk_audio", side_effect=fake_read),
            mock.patch.object(transcriber, "_load_whisper_model", side_effect=fake_load),
            mock.patch.object(
                transcriber, "_extract_whisper_wav", side_effect=AssertionError("не должен вызывать полный WAV")
            ),
        ):
            words = transcriber.transcribe_words(
                "long_vod.mp4",
                model_size="small",
                duration=2400.0,
                device="cuda",
                compute_type="int8_float16",
            )

        self.assertGreater(len(chunk_calls), 3, "после fallback на CPU длинный VOD должен идти чанками")
        self.assertTrue(len(words) >= 1)

    def test_dedupe_chunk_boundary_removes_duplicates_and_rescues_edge_word(self):
        existing = [
            transcriber.Word(899.00, 899.45, "Раз"),
            transcriber.Word(899.86, 899.98, "привет"),
        ]
        chunk1 = [
            transcriber.Word(898.20, 898.60, "мусор"),
            transcriber.Word(899.87, 900.01, "Привет"),
            transcriber.Word(900.10, 900.50, "мир"),
        ]
        filtered = transcriber._dedupe_chunk_boundary(existing, chunk1, prev_end=900.0)
        self.assertEqual([w.text for w in filtered], ["мир"])

        # Граничное слово, которое потерял первый чанк на самом срезе 900.0, спасается.
        existing2 = [transcriber.Word(899.10, 899.50, "до")]
        chunk2 = [transcriber.Word(899.65, 899.98, "после")]
        filtered2 = transcriber._dedupe_chunk_boundary(existing2, chunk2, prev_end=900.0)
        self.assertEqual([w.text for w in filtered2], ["после"])

    def test_read_chunk_audio_respects_cancel_event(self):
        cancel = threading.Event()
        fake_proc = mock.Mock()
        fake_proc.stdout = io.BytesIO(b"")
        fake_proc.poll.return_value = None
        fake_proc.returncode = None
        cancel.set()
        with (
            mock.patch("subprocess.Popen", return_value=fake_proc),
            mock.patch.object(transcriber.runtime, "kill_process_tree") as kill_mock,
        ):
            with self.assertRaises(transcriber.CancelledError):
                transcriber._read_chunk_audio("ffmpeg", Path("v.mp4"), 0.0, 900.0, cancel_event=cancel)
        # При уже выставленном cancel_event отмена происходит мгновенно ещё до Popen.
        kill_mock.assert_not_called()

        cancel_mid = threading.Event()

        def poll_then_cancel():
            cancel_mid.set()
            return None

        fake_proc2 = mock.Mock()
        fake_proc2.stdout = io.BytesIO(b"")
        fake_proc2.poll.side_effect = poll_then_cancel
        with (
            mock.patch("subprocess.Popen", return_value=fake_proc2),
            mock.patch.object(transcriber.runtime, "kill_process_tree") as kill_mock2,
        ):
            with self.assertRaises(transcriber.CancelledError):
                transcriber._read_chunk_audio("ffmpeg", Path("v.mp4"), 0.0, 900.0, cancel_event=cancel_mid)
        kill_mock2.assert_called()


class TestAuditPublicExportFix(unittest.TestCase):
    def test_does_not_falsely_flag_bocut_build_or_default_dir_but_catches_home_path(self):
        violations: list[str] = []
        audit_public_export.check_personal_paths(
            "build/build_common.py",
            'return Path(r"D:\\boCut_build")\n',
            violations,
        )
        audit_public_export.check_personal_paths(
            "install.ps1",
            '$custom = Read-Host "Введите полный путь (например D:\\boCut)"\n',
            violations,
        )
        self.assertEqual(violations, [], violations)

        home_sample = f'secret_path = r"{Path.home()}\\secret.txt"\n'
        audit_public_export.check_personal_paths("core/demo.py", home_sample, violations)
        self.assertTrue(len(violations) == 1 and "ПУТЬ ЭТОЙ МАШИНЫ" in violations[0], violations)


if __name__ == "__main__":
    unittest.main(verbosity=2)
