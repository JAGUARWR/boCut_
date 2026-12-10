"""Тесты PR 6: TTL-кэш probe_media_metadata, прокси в publisher, FFmpeg socks5h фильтр,
неблокирующий cancel/stall в _run_ytdlp_cli, cap.grab()/retrieve() в reframe, пауза StreamerPoller и приоритет sub_model.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from core import downloader, processor, publisher, reframe, runtime_rules
from studio.server import config_bridge, streamers
from studio.server.db import StudioDB


class TestPr6DownloaderPerfAndProxy(unittest.TestCase):
    def setUp(self) -> None:
        with downloader._probe_meta_lock:
            downloader._probe_meta_cache.clear()

    def test_twitch_default_is_native_and_explicit_ffmpeg_rule_honored(self) -> None:
        self.assertEqual(runtime_rules.DEFAULT_RULES["ytdlp"]["twitch_m3u8_downloader"], "native")
        with mock.patch("core.runtime_rules.load_runtime_rules", return_value=runtime_rules.DEFAULT_RULES):
            self.assertFalse(downloader._should_use_twitch_ffmpeg())
        ff_rules = {
            "schema_version": 1,
            "ytdlp": {"twitch_m3u8_downloader": "ffmpeg"},
        }
        with mock.patch("core.runtime_rules.load_runtime_rules", return_value=ff_rules):
            self.assertTrue(downloader._should_use_twitch_ffmpeg())

    def test_probe_media_metadata_ttl_cache_avoids_duplicate_network_calls(self) -> None:
        calls = {"n": 0}

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                calls["n"] += 1
                return {"title": "Cached Title", "uploader": "Chan", "duration": 185.0}

        with (
            mock.patch("core.downloader.runtime.is_frozen", return_value=False),
            mock.patch("yt_dlp.YoutubeDL", FakeYDL),
        ):
            m1 = downloader.probe_media_metadata("https://www.youtube.com/watch?v=abc12345")
            m2 = downloader.probe_media_metadata("https://www.youtube.com/watch?v=abc12345")

        self.assertEqual(calls["n"], 1)
        self.assertEqual(m1["title"], "Cached Title")
        self.assertEqual(m2["duration"], 185.0)

    def test_ffmpeg_http_proxy_filters_socks_and_keeps_http(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "sec.mp4"
            out_path.write_bytes(b"mp4" * 5000)
            seen_cmds: list[list[str]] = []

            class FakeProc:
                def __init__(self):
                    self.pid = 4242
                    self.stderr = None

                def poll(self):
                    return 0

                def wait(self, timeout=None):
                    return 0

            def fake_popen(cmd, **_kw):
                seen_cmds.append(list(cmd))
                return FakeProc()

            with (
                mock.patch("core.downloader._system_proxy", return_value="socks5h://127.0.0.1:1080"),
                mock.patch("core.downloader.subprocess.Popen", side_effect=fake_popen),
            ):
                downloader._cut_direct_section("https://example.com/a.mp4", out_path, 0.0, 5.0, Path(td))
            self.assertNotIn("-http_proxy", seen_cmds[0])

            seen_cmds.clear()
            with (
                mock.patch("core.downloader._system_proxy", return_value="http://127.0.0.1:10809"),
                mock.patch("core.downloader.subprocess.Popen", side_effect=fake_popen),
            ):
                downloader._cut_direct_section("https://example.com/a.mp4", out_path, 0.0, 5.0, Path(td))
            self.assertIn("-http_proxy", seen_cmds[0])
            self.assertIn("http://127.0.0.1:10809", seen_cmds[0])

    def test_run_ytdlp_cli_unblocks_and_kills_on_silent_stall_or_cancel(self) -> None:
        class HungPipe:
            def __init__(self, first_line: bytes, release_ev: threading.Event):
                self._first = first_line
                self._sent = False
                self._release = release_ev

            def __iter__(self):
                return self

            def __next__(self):
                if not self._sent:
                    self._sent = True
                    return self._first
                self._release.wait(timeout=5.0)
                raise StopIteration

            def close(self):
                self._release.set()

        release = threading.Event()
        fake_proc = types.SimpleNamespace(
            pid=9001,
            stdout=HungPipe(b"[download]  10.0% of  100.0MiB at   10.0KiB/s ETA 99:00\n", release),
        )
        fake_proc.poll = lambda: 1 if release.is_set() else None
        fake_proc.wait = lambda timeout=None: 1

        def fake_kill(_p):
            release.set()

        with (
            mock.patch.object(downloader, "STALL_SECONDS", 0.25),
            mock.patch("core.downloader.subprocess.Popen", return_value=fake_proc),
            mock.patch("core.downloader.runtime.kill_process_tree", side_effect=fake_kill) as m_kill,
        ):
            t0 = time.monotonic()
            with self.assertRaises(downloader.StalledDownload):
                downloader._run_ytdlp_cli("yt-dlp.exe", ["https://example.com"])
            elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 3.0)
        self.assertGreaterEqual(m_kill.call_count, 1)

        # Cancel path even while pipe outputs nothing at all
        release2 = threading.Event()
        ev = threading.Event()
        fake_proc2 = types.SimpleNamespace(
            pid=9002,
            stdout=HungPipe(b"[info] Downloading\n", release2),
        )
        fake_proc2.poll = lambda: 1 if release2.is_set() else None
        fake_proc2.wait = lambda timeout=None: 1
        t = threading.Timer(0.15, ev.set)
        t.start()
        try:
            with (
                mock.patch("core.downloader.subprocess.Popen", return_value=fake_proc2),
                mock.patch("core.downloader.runtime.kill_process_tree", side_effect=lambda _p: release2.set()),
            ):
                t0 = time.monotonic()
                with self.assertRaises(downloader.DownloadCancelled):
                    downloader._run_ytdlp_cli("yt-dlp.exe", ["https://example.com"], cancel_event=ev)
                self.assertLess(time.monotonic() - t0, 3.0)
        finally:
            t.cancel()
            release2.set()


class TestPr6PublisherProxy(unittest.TestCase):
    def test_publisher_passes_active_proxy_to_httpx_client(self) -> None:
        seen_client_kwargs: list[dict] = []

        class FakeResp:
            status_code = 200
            content = json.dumps({"accounts": []}).encode("utf-8")
            text = ""

            def json(self):
                return {"accounts": []}

        class FakeClient:
            def __init__(self, **kwargs):
                seen_client_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def request(self, *args, **kwargs):
                return FakeResp()

        with (
            mock.patch("core.publisher.get_api_key", return_value="zk_test_123"),
            mock.patch("core.publisher.network.resolve_active_proxy", return_value="http://127.0.0.1:7890"),
            mock.patch("core.publisher.httpx.Client", FakeClient),
        ):
            publisher._http_request("GET", "/accounts")

        self.assertEqual(len(seen_client_kwargs), 1)
        self.assertEqual(seen_client_kwargs[0].get("proxy"), "http://127.0.0.1:7890")


class TestPr6RenderAndConfig(unittest.TestCase):
    def test_blur_downscale_and_bicubic_in_filter_complex(self) -> None:
        g_blur = processor.build_filter_complex("blur", None)
        self.assertIn("scale=270:480", g_blur)
        self.assertIn("gblur=sigma=5", g_blur)
        self.assertIn("scale=1080:1920:flags=fast_bilinear", g_blur)

    def test_reframe_uses_grab_and_retrieve_instead_of_read(self) -> None:
        grab_calls = {"grab": 0, "retrieve": 0, "read": 0}
        dummy_frame = np.zeros((108, 192, 3), dtype=np.uint8)

        class FakeCap:
            def __init__(self):
                self._idx = 0

            def isOpened(self):
                return True

            def set(self, *_args):
                return True

            def grab(self):
                grab_calls["grab"] += 1
                self._idx += 1
                return self._idx <= 12

            def retrieve(self):
                grab_calls["retrieve"] += 1
                return True, dummy_frame

            def read(self):
                grab_calls["read"] += 1
                return False, None

            def get(self, _prop):
                return (self._idx - 1) * (1000.0 / 30.0)

            def release(self):
                pass

        with (
            mock.patch("core.reframe._probe_dims", return_value=(1920, 1080, 30.0)),
            mock.patch("core.reframe.runtime.cv2_video_capture_unicode", return_value=FakeCap()),
            mock.patch("core.reframe._make_detector", return_value=("haar", object())),
            mock.patch("core.reframe._detect", return_value=[]),
        ):
            res = reframe.build_crop_path(Path("dummy.mp4"), 0.0, 2.0, sample_fps=3.0)

        self.assertIsNotNone(res)
        self.assertEqual(grab_calls["read"], 0)
        self.assertGreater(grab_calls["grab"], grab_calls["retrieve"])

    def test_streamer_poller_skips_when_is_busy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = StudioDB(Path(td) / "studio.db")
            busy_flag = {"val": True}
            with mock.patch("studio.server.streamers.check_all_streamers") as m_chk:
                poller = streamers.StreamerPoller(
                    db,
                    mock.MagicMock(),
                    tick_sec=5.0,
                    is_busy=lambda: busy_flag["val"],
                )
                poller._stop = mock.MagicMock()
                poller._stop.wait.side_effect = [False, False, True]
                poller._stop.is_set.return_value = False
                # Cycle 1: busy=True -> skipped
                # Cycle 2: busy=False -> called once
                def flip_on_wait(_t):
                    if m_chk.call_count == 0 and poller._stop.wait.call_count >= 2:
                        busy_flag["val"] = False
                    return poller._stop.wait.call_count >= 3

                poller._stop.wait.side_effect = flip_on_wait
                poller._loop()
            m_chk.assert_called_once()

    def test_sub_model_in_project_config_overrides_env_whisper_model(self) -> None:
        old_val = os.environ.get("WHISPER_MODEL")
        os.environ["WHISPER_MODEL"] = "auto"
        try:
            sysinfo = types.SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
            job_cfg = config_bridge.build_job_config(
                "clip.mp4",
                {"sub_model": "medium"},
                sysinfo,
                Path("out"),
            )
            self.assertEqual(job_cfg.sub_model, "medium")

            job_cfg_default = config_bridge.build_job_config(
                "clip.mp4",
                {"sub_model": ""},
                sysinfo,
                Path("out"),
            )
            self.assertEqual(job_cfg_default.sub_model, "auto")
        finally:
            if old_val is None:
                os.environ.pop("WHISPER_MODEL", None)
            else:
                os.environ["WHISPER_MODEL"] = old_val
