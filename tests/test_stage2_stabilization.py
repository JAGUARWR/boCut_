"""Регрессионные тесты Этапа 2: socks= прокси (network.py + install.ps1), очередь batch_rerender и единый _do_rerender_clip."""
from __future__ import annotations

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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import network, paths, runtime  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestNetworkAndInstallerProxy(unittest.TestCase):
    def test_resolve_active_proxy_parses_socks_from_winreg(self):
        if not sys.platform.startswith("win"):
            self.skipTest("Winreg тест только для Windows")
        import winreg

        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "", "https_proxy": "", "HTTP_PROXY": "", "http_proxy": ""}), \
                mock.patch.object(winreg, "OpenKey", return_value=FakeKey()), \
                mock.patch.object(winreg, "QueryValueEx", side_effect=[(1, 1), ("socks=127.0.0.1:7890", 1)]):
            self.assertEqual(network.resolve_active_proxy(), "socks5h://127.0.0.1:7890")

    def test_install_ps1_proxy_parser_handles_socks_and_ps51_parse(self):
        install_ps1 = REPO_ROOT / "install.ps1"
        raw = install_ps1.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        if not sys.platform.startswith("win"):
            return
        ps_script = (
            f"$src = [System.IO.File]::ReadAllText('{install_ps1}', [System.Text.Encoding]::UTF8); "
            "$m = [regex]::Match($src, 'function Resolve-SystemProxyUrl[\\s\\S]*?^\\}', 'Multiline'); "
            "if (-not $m.Success) { exit 2 }; "
            ". ([scriptblock]::Create($m.Value)); "
            "$r1 = Resolve-SystemProxyUrl 'socks=127.0.0.1:7890'; "
            "$r2 = Resolve-SystemProxyUrl 'http=127.0.0.1:8080;https=127.0.0.1:8443'; "
            "Write-Output \"$r1|$r2\""
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            **runtime.subprocess_hidden_kwargs(),
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertEqual(res.stdout.strip(), "socks5h://127.0.0.1:7890|http://127.0.0.1:8443")


class TestJobQueueSerializationAndSingleRerender(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.orig_storage = os.environ.get("STORAGE_ROOT")
        os.environ["STORAGE_ROOT"] = str(self.tmp / "storage")
        paths.configure()
        self.db = StudioDB(self.tmp / "studio.db")
        self.mgr = JobManager(self.db)

    def tearDown(self):
        if self.orig_storage is None:
            os.environ.pop("STORAGE_ROOT", None)
        else:
            os.environ["STORAGE_ROOT"] = self.orig_storage
        paths.configure()
        self._tmp.cleanup()

    def test_batch_rerender_waits_in_queue_until_active_project_finishes(self):
        proj_main = self.db.create_project("MainProj", "vid.mp4", "local", {}, output_dir=str(self.tmp / "p_main"))
        p_rr_dir = paths.allocate_project_dir("RrProj")
        mp4 = p_rr_dir / "clips" / "clip_001.mp4"
        mp4.write_bytes(b"OLD")
        src_rr = self.tmp / "src_rr.mp4"
        src_rr.write_bytes(b"SRC" * 1000)
        proj_rr = self.db.create_project("RrProj", str(src_rr), "local", {}, output_dir=str(p_rr_dir))
        self.db.replace_project_clips(
            proj_rr["id"],
            [{"index_num": 0, "title": "C1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4), "status": "ready"}],
        )

        main_entered = threading.Event()
        release_main = threading.Event()
        events: list[str] = []

        def fake_run_job(job_cfg, **kwargs):
            events.append("main_start")
            main_entered.set()
            release_main.wait(timeout=5.0)
            events.append("main_end")
            return SimpleNamespace(paths=[], metas=[], temp_files=[], duration=5.0)

        def fake_render_clips(ffmpeg, src_media, segments, work_dir, *args, **kwargs):
            events.append("batch_rerender")
            out = Path(work_dir) / "rr.mp4"
            out.write_bytes(b"NEW" * 1000)
            return [out]

        fake_sys = mock.MagicMock(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        with mock.patch("studio.server.jobs.check_system", return_value=fake_sys), \
                mock.patch("studio.server.jobs.run_job", side_effect=fake_run_job), \
                mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
                mock.patch("studio.server.jobs._make_thumb", return_value=""):
            self.mgr.enqueue_project(proj_main["id"])
            self.assertTrue(main_entered.wait(timeout=3.0))

            st = self.mgr.start_batch_rerender(proj_rr["id"])
            self.assertEqual(st["status"], "queued")
            time.sleep(0.15)
            # Пока основной проект активен, пакетный перерендер не должен стартовать
            self.assertNotIn("batch_rerender", events)

            release_main.set()
            deadline = time.time() + 5.0
            while time.time() < deadline:
                cur = self.mgr.get_batch_rerender_status(proj_rr["id"])
                if cur and cur["status"] == "done":
                    break
                time.sleep(0.05)

        self.assertEqual(events, ["main_start", "main_end", "batch_rerender"])
        self.assertEqual(mp4.read_bytes(), b"NEW" * 1000)

    def test_single_rerender_restores_from_source_url_and_replaces_atomically(self):
        p_dir = paths.allocate_project_dir("SingleRr")
        clips_dir = p_dir / "clips"
        mp4 = clips_dir / "clip_001.mp4"
        mp4.write_bytes(b"OLD_SINGLE")
        proj = self.db.create_project(
            "SingleRr",
            "https://youtu.be/singleRrKey1",
            "video",
            {"crop_mode": "blur"},
            output_dir=str(p_dir),
        )
        clips = self.db.replace_project_clips(
            proj["id"],
            [{"index_num": 0, "title": "C1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4), "status": "ready"}],
        )
        clip = clips[0]

        restored = self.tmp / "restored_single.mp4"
        restored.write_bytes(b"RESTORED" * 1000)

        def fake_render_clips(ffmpeg, src_media, segments, work_dir, *args, **kwargs):
            out = Path(work_dir) / "single.mp4"
            out.write_bytes(b"NEW_SINGLE" * 100)
            return [out]

        fake_sys = mock.MagicMock(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        with mock.patch("studio.server.jobs.check_system", return_value=fake_sys), \
                mock.patch("studio.server.jobs.downloader.download_video", return_value=restored) as m_dl, \
                mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
                mock.patch("studio.server.jobs._make_thumb", return_value=""):
            self.mgr._do_rerender_clip(clip["id"])

        m_dl.assert_called_once()
        self.assertEqual(mp4.read_bytes(), b"NEW_SINGLE" * 100)
        # Никаких дублей clip_001_v*.mp4
        self.assertEqual([p.name for p in clips_dir.glob("*.mp4")], ["clip_001.mp4"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
