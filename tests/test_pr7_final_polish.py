"""Тесты PR 7: stream copy + fallback в _cut_direct_section и download_audio,
отмена grab_frame по cancel_event, probe_local=True в transcriber и удаление лишнего scale в processor.
"""
from __future__ import annotations

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, processor, transcriber


class TestPr7FinalPolish(unittest.TestCase):
    def test_cut_direct_section_stream_copy_then_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "sec.mp4"
            cmds: list[list[str]] = []

            class FakeProc:
                def __init__(self, rc: int):
                    self.pid = 101
                    self.stderr = io.BytesIO(b"copy failed\n" if rc != 0 else b"")
                    self._rc = rc

                def poll(self):
                    return self._rc

            def fake_popen(cmd, **_kw):
                cmds.append(list(cmd))
                if "-c" in cmd and "copy" in cmd:
                    return FakeProc(1)
                Path(cmd[-1]).write_bytes(b"v" * 15000)
                return FakeProc(0)

            with mock.patch("core.downloader.subprocess.Popen", side_effect=fake_popen):
                downloader._cut_direct_section("https://example.com/a.mp4", out_path, 1.0, 6.0, Path(td))

            self.assertEqual(len(cmds), 2)
            self.assertIn("copy", cmds[0])
            self.assertIn("make_zero", cmds[0])
            self.assertIn("libx264", cmds[1])
            self.assertTrue(out_path.is_file())

    def test_download_audio_fallback_uses_stream_copy_when_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cmds: list[list[str]] = []

            def fake_extract(url, opts, log, cancel_event, *args, **kwargs):
                if len(cmds) == 0 and opts.get("format") != "worst[acodec!=none]/bestaudio/best":
                    raise RuntimeError("audio only unavailable")
                (tmp / "audio_src.mp4").write_bytes(b"aac" * 500)
                return {}

            def fake_subproc_run(cmd, **_kw):
                cmds.append(list(cmd))
                Path(cmd[-1]).write_bytes(b"a" * 2048)
                return mock.Mock(returncode=0, stderr="")

            with (
                mock.patch("core.downloader._extract_with_retries", side_effect=fake_extract),
                mock.patch("core.downloader.subprocess.run", side_effect=fake_subproc_run),
            ):
                out = downloader.download_audio("https://www.twitch.tv/videos/12345", tmp, tmp)

            self.assertEqual(out, tmp / "audio.m4a")
            self.assertEqual(len(cmds), 1)
            self.assertIn("-c:a", cmds[0])
            self.assertIn("copy", cmds[0])

    def test_grab_frame_respects_cancel_event_and_registers_process(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_png = Path(td) / "frame.png"
            ev = threading.Event()
            registered: list[object] = []
            unregistered: list[object] = []

            class HungProc:
                def __init__(self):
                    self.pid = 55555
                    self.stderr = io.BytesIO(b"")
                    self._killed = False

                def poll(self):
                    return 1 if self._killed else None

                def kill(self):
                    self._killed = True

            hp = HungProc()
            timer = threading.Timer(0.15, ev.set)
            timer.start()
            try:
                with (
                    mock.patch("core.downloader.subprocess.Popen", return_value=hp),
                    mock.patch("core.downloader.runtime.kill_process_tree", side_effect=lambda p: p.kill()),
                ):
                    with self.assertRaises(downloader.DownloadCancelled):
                        downloader.grab_frame(
                            "local.mp4",
                            1.0,
                            out_png,
                            Path(td),
                            cancel_event=ev,
                            register_process=registered.append,
                            unregister_process=unregistered.append,
                        )
            finally:
                timer.cancel()

            self.assertEqual(registered, [hp])
            self.assertEqual(unregistered, [hp])

    def test_transcriber_load_whisper_model_uses_probe_local_true(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch("core.transcriber.paths.MODELS_CACHE_DIR", Path(td)),
                mock.patch("core.models_manager.resolve_bundled_whisper_dir", return_value=None),
                mock.patch("core.transcriber._find_valid_cached_snapshot", return_value=None),
                mock.patch("core.transcriber.network.resolve_active_proxy", return_value=None) as m_proxy,
                mock.patch("core.transcriber._download_whisper_snapshot", return_value=Path(td)),
            ):
                transcriber._load_whisper_model(lambda *_a, **_kw: "ok", "small", "cpu", "int8", 2, lambda _m: None)
            m_proxy.assert_called_once_with(probe_local=True)

    def test_build_filter_complex_omits_redundant_trunc_scale(self) -> None:
        g_plain = processor.build_filter_complex("center", None)
        self.assertNotIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", g_plain)
        self.assertTrue(g_plain.endswith(",format=yuv420p[vout]") or g_plain.endswith("[base];[base]format=yuv420p[vout]"))

        g_sub = processor.build_filter_complex("blur", None, subtitles=Path("sub.ass"))
        self.assertNotIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", g_sub)
        self.assertIn(",format=yuv420p[vout]", g_sub)
