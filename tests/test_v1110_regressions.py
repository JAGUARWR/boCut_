"""Регрессионные тесты для хотфикса v1.1.10."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, network, processor, splitter
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestV1110Regressions(unittest.TestCase):
    def test_render_clips_rejects_audio_only_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            audio = tmp_path / "audio.m4a"
            audio.write_bytes(b"fake-m4a")
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            segs = [splitter.Segment(0.0, 5.0)]
            with mock.patch("core.processor.has_video_stream", return_value=False):
                with self.assertRaises(RuntimeError) as ctx:
                    processor.render_clips(
                        "ffmpeg",
                        audio,
                        segs,
                        out_dir,
                        crop_mode="split_webcam",
                        encoder="libx264",
                        split=processor.SplitSettings(cam_top=True, cam_pct=35),
                    )
            self.assertIn("видеопотока", str(ctx.exception))

    def test_resolve_or_restore_skips_audio_only_project_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = StudioDB(tmp_path / "studio.db")
            jm = JobManager(db)
            audio = tmp_path / "audio.m4a"
            audio.write_bytes(b"a" * 20000)

            proj = db.create_project("test-proj", "https://twitch.tv/videos/123", "stream_vod", {})
            work_dir = tmp_path / "work"
            work_dir.mkdir()
            real_vid = work_dir / "clip_01.mp4"
            real_vid.write_bytes(b"v" * 25000)
            db.update_project(proj["id"], source_media_path=str(audio))
            proj_loaded = db.get_project(proj["id"])
            assert proj_loaded is not None

            sysinfo = mock.MagicMock(ffprobe="ffprobe", ffmpeg="ffmpeg")

            def _fake_has_video(_ffprobe: str, path: Path) -> bool:
                return Path(path).suffix.lower() == ".mp4"

            with (
                mock.patch("studio.server.jobs.processor.has_video_stream", side_effect=_fake_has_video),
                mock.patch("studio.server.jobs.source_cache.find_cached_video_for_project", return_value=None),
                mock.patch("studio.server.jobs._project_work_dir", return_value=work_dir),
            ):
                resolved = jm._resolve_or_restore_project_source(proj_loaded, sysinfo)
            self.assertEqual(resolved, real_vid)

    def test_custom_proxy_and_local_probe(self) -> None:
        with mock.patch.dict(os.environ, {"CUSTOM_PROXY": "127.0.0.1:7890"}, clear=False):
            self.assertEqual(network.resolve_active_proxy(), "http://127.0.0.1:7890")

        with (
            mock.patch.dict(
                os.environ,
                {"CUSTOM_PROXY": "", "BOCUT_PROXY": "", "HTTPS_PROXY": "", "HTTP_PROXY": ""},
                clear=False,
            ),
            mock.patch("core.network.sys.platform", "linux"),
            mock.patch("core.network.detect_local_proxy", return_value="http://127.0.0.1:10808") as probe_mock,
        ):
            self.assertIsNone(network.resolve_active_proxy(probe_local=False))
            self.assertEqual(network.resolve_active_proxy(probe_local=True), "http://127.0.0.1:10808")
            probe_mock.assert_called_once()

    def test_dns_error_triggers_force_ipv4_and_local_proxy(self) -> None:
        exc = RuntimeError("ERROR: [youtube] Failed to resolve 'www.youtube.com' ([Errno 11001] getaddrinfo failed)")
        logs: list[str] = []
        with mock.patch("core.downloader.network.resolve_active_proxy", return_value="http://127.0.0.1:7890"):
            nxt = downloader._maybe_retry_recoverable(exc, {"force_ipv4": False}, logs.append)
        self.assertIsNotNone(nxt)
        assert nxt is not None
        self.assertTrue(nxt["force_ipv4"])
        self.assertEqual(nxt["proxy"], "http://127.0.0.1:7890")
        self.assertTrue(nxt["_dns_retried"])
        # Повторный вызов с тем же _dns_retried не зацикливается
        self.assertIsNone(downloader._maybe_retry_recoverable(exc, nxt, logs.append))

    def test_diagnostics_report_scrubs_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            logs_dir = tmp_path / "logs"
            logs_dir.mkdir()
            (logs_dir / "studio.log").write_text(
                "TG_BOT_TOKEN=1234567890:ABCdefGHIjklMNOpqrsTUVwxyz12345\n"
                "BOCUT_API_TOKEN=super_secret_token_value\n"
                "Proxy http://myuser:mypass@127.0.0.1:7890\n",
                encoding="utf-8",
            )
            with (
                mock.patch("studio.server.app.runtime.logs_dir", return_value=logs_dir),
                mock.patch("studio.server.app.runtime.user_data_dir", return_value=tmp_path),
                mock.patch("studio.server.app.network.resolve_active_proxy", return_value="http://alice:secret@127.0.0.1:7890"),
                mock.patch("studio.server.app.network.detect_local_proxy", return_value=None),
                mock.patch("studio.server.app.check_system", side_effect=RuntimeError("skip")),
            ):
                report = studio_app._build_diagnostics_report()
            self.assertNotIn("ABCdefGHIjklMNOpqrsTUVwxyz12345", report)
            self.assertNotIn("super_secret_token_value", report)
            self.assertNotIn("mypass", report)
            self.assertNotIn("alice:secret", report)


if __name__ == "__main__":
    unittest.main()
