"""Офлайн-регрессии очереди Studio, редактора, Live Capture и диагностики."""
from __future__ import annotations

import io
import logging
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image

from studio.server import jobs, live_capture, streamers
from studio.server.app import _clean_temp_dir, create_app
from studio.server.config_bridge import validate_overlay_config
from studio.server.db import StudioDB
from utils.diagnostics import SafeFormatter


class AuditServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = StudioDB(self.root / "studio.db")
        self.manager = jobs.JobManager(self.db)
        self.addCleanup(self.manager.stop)
        self.src = self.root / "source.mp4"
        self.src.write_bytes(b"source")
        self.project = self.db.create_project("test", str(self.src), "video", {}, output_dir=str(self.root))
        self.pid = self.project["id"]
        self.clip = self.db.replace_project_clips(
            self.pid, [dict(index_num=0, title="ABC", start_sec=0., end_sec=6., status="ready")]
        )[0]
        self.cid = self.clip["id"]

    def client(self):
        app = create_app(self.db, self.manager)
        return TestClient(app, headers={"X-API-Token": app.state.api_token})

    def test_draft_does_not_replace_shared_file_or_previous_selection(self):
        client = self.client()
        url = f"/api/projects/{self.pid}/clips/{self.cid}/overlay-image"

        def upload(path, color):
            buf = io.BytesIO()
            Image.new("RGB", (4, 4), color).save(buf, "PNG")
            response = client.post(path, files={"file": ("file.png", buf.getvalue(), "image/png")})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["path"], buf.getvalue()

        old, red = upload(url, "red")
        draft, blue = upload(url + "?draft=true", "blue")
        self.assertNotEqual(draft, old)
        self.assertEqual(Path(old).read_bytes(), red)
        self.assertEqual(Path(draft).read_bytes(), blue)
        self.assertEqual(self.db.get_clip(self.cid)["overrides"]["overlay_image_path"], old)
        response = client.patch(f"/api/clips/{self.cid}", json={"overrides": {"overlay_image_path": draft}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get(f"/api/media/clip-overlay/{self.cid}").content, blue)

    def test_invalid_times_do_not_corrupt_database(self):
        client = self.client()
        for value in ("nan", "inf", "bad", []):
            with self.assertRaises(ValueError):
                validate_overlay_config({"overlay_start": value})
            response = client.patch(f"/api/clips/{self.cid}", json={"words": [{"word": "x", "start": value}]})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.get_clip(self.cid)["words"], [])

    def test_filmstrip_stays_in_its_directory(self):
        client = self.client()
        folder = self.root / "studio_filmstrips" / "frames"
        folder.mkdir(parents=True)
        (self.root / "a.jpg").write_bytes(b"outside")
        (folder / "a.jpg").write_bytes(b"frame")
        with patch("studio.server.app.paths.TEMP_DIR", self.root):
            self.assertEqual(client.get("/api/media/filmstrip/%2e%2e/a.jpg").status_code, 404)
            self.assertEqual(client.get("/api/media/filmstrip/frames/a.jpg").content, b"frame")

    def test_batch_nulls_conflict_and_clear_queue(self):
        mgr = self.manager
        reset = {"overlay_image_path": None, "overlay_start": None, "overlay_end": None}
        self.db.update_project(self.pid, status="ready", config={"overlay_image_path": "old.png"})
        with mgr._cond:
            mgr.start_batch_rerender(self.pid, overrides=reset)
            mgr.rerender_clip_async(self.cid)
            with self.assertRaises(RuntimeError):
                mgr.start_batch_rerender(self.pid, overrides={"overlay_image_path": "wrong.png"})
            self.assertEqual(self.db.get_project(self.pid)["config"], reset)
            self.assertEqual(next(iter(mgr._batch_rerender_payloads.values()))[1], reset)
            before = list(mgr._pending_queue)
            self.assertEqual(mgr.clear_queued_jobs(), [])
            self.assertEqual(mgr._pending_queue, before)
            mgr.cancel_batch_rerender(self.pid)
            mgr.cancel_clip_rerender(self.cid)

    def test_batch_reset_persists_after_render_without_reverting_edits(self):
        patch_data = {"overlay_image_path": None, "overlay_end": None, "webcam_locked": False}
        clip = self.db.update_clip(self.cid, overrides={
            "overlay_image_path": "old.png", "overlay_end": 4.0, "webcam_locked": True, "sub_size": 30,
        })

        def render(_ffmpeg, _src, _segments, work, *args, **kwargs):
            self.assertIsNone(kwargs["overlay_image_path"])
            self.db.update_clip(self.cid, overrides_patch={"sub_size": 44})
            kwargs["on_measured_loudness"](0, {"input_i": -15.0})
            file = Path(work) / "new.mp4"
            file.write_bytes(b"render")
            return [file]

        sysinfo = Mock(ffprobe="ffprobe", ffmpeg="ffmpeg", encoder="libx264", hardware=None)
        with (
            patch.object(jobs.paths, "TEMP_DIR", self.root),
            patch.object(jobs.processor, "has_video_stream", return_value=True),
            patch.object(jobs, "render_clips", side_effect=render),
            patch.object(jobs, "_make_thumb", return_value=""),
            patch.object(jobs, "_build_clip_ass", return_value=(None, None)),
        ):
            self.manager._rerender_single_clip_atomic(
                self.project, clip, self.src, sysinfo, config_overrides=patch_data,
            )
        saved = self.db.get_clip(self.cid)["overrides"]
        for key, value in patch_data.items():
            self.assertEqual(saved[key], value)
        self.assertEqual(saved["sub_size"], 44)
        self.assertEqual(saved["cached_loudness"], {"input_i": -15.0})

    def test_repeat_priority_does_not_deadlock_active_project(self):
        started, release = threading.Event(), threading.Event()

        def run(*args):
            started.set()
            release.wait(5)

        with patch.object(self.manager, "_run_project", side_effect=run):
            self.db.update_project(self.pid, status="running")
            self.manager.enqueue_project(self.pid)
            self.assertTrue(started.wait(2))
            try:
                for method in (self.manager.run_now, self.manager.move_to_front):
                    result = []
                    thread = threading.Thread(
                        target=lambda fn=method, out=result: out.append(fn(self.pid)), daemon=True,
                    )
                    thread.start()
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(result[0]["queue_position"], 0)
            finally:
                release.set()

    def test_replaced_worker_exits_and_queue_order_failure_does_not_lose_job(self):
        mgr = self.manager
        old = mgr._worker
        ran = threading.Event()
        with (
            patch.object(mgr, "_run_project", side_effect=lambda *args: ran.set()),
            patch.object(self.db, "sync_queue_orders", side_effect=RuntimeError("busy")),
            self.assertLogs("studio.jobs", level="ERROR"),
        ):
            with mgr._cond:
                mgr._start_worker_thread()
                mgr._allocate_queued_item_locked(self.pid)
            self.assertTrue(ran.wait(2))
            old.join(2)
            self.assertFalse(old.is_alive())

    def test_replaced_clip_render_cannot_reset_new_job(self):
        old = threading.Event()
        old.set()
        with self.manager._cond:
            self.manager.rerender_clip_async(self.cid)
            self.manager._do_rerender_clip(self.cid, old)
            self.assertEqual(self.db.get_clip(self.cid)["status"], "rendering")
            self.manager.cancel_clip_rerender(self.cid)
            self.assertNotIn(self.cid, self.manager._single_rerender_targets)

    def test_shutdown_stops_bot_and_live_once(self):
        app = create_app(self.db, self.manager)
        bot = Mock()
        bot.poll.return_value = None
        app.state.bot_proc = bot
        with patch.object(app.state.live_capture, "stop_all") as live:
            app.state.shutdown_services()
            app.state.shutdown_services()
            live.assert_called_once()
            bot.terminate.assert_called_once()
            bot.wait.assert_called_once()

    def test_live_source_survives_temp_clean(self):
        cap = self.root / "temp" / "live_captures"
        cap.mkdir(parents=True)
        for name in ("source.mp4", "unused.ts"):
            (cap / name).write_bytes(b"data")
        _clean_temp_dir(cap.parent)
        self.assertTrue((cap / "source.mp4").is_file())
        self.assertFalse((cap / "unused.ts").exists())

    def test_cancel_during_live_helper_stops_tree(self):
        cancel = threading.Event()
        proc = Mock()
        proc.poll.return_value = None

        def communicate(timeout):
            cancel.set()
            raise subprocess.TimeoutExpired("fake", timeout)

        proc.communicate.side_effect = communicate
        with (
            patch.object(subprocess, "Popen") as popen,
            patch.object(live_capture.runtime, "kill_process_tree") as stop,
        ):
            popen.return_value.__enter__.return_value = proc
            with self.assertRaises(InterruptedError):
                live_capture.LiveCaptureManager._run_helper(["fake"], 30, cancel)
            stop.assert_called_once_with(proc)

    def test_poller_stops_after_probe_and_rejects_bad_hosts(self):
        for url in ("https://twitch.tv.invalid", "https://invalid/?youtube.com", "file://twitch.tv/name"):
            with self.assertRaises(ValueError):
                streamers.detect_platform(url)
        self.assertEqual(streamers.detect_platform("https://www.twitch.tv/name"), "twitch")
        streamers.create_streamer_entry(self.db, "https://www.twitch.tv/name", auto_start=True)
        cancel = threading.Event()

        def probe(*args, **kwargs):
            cancel.set()
            return {}

        with (
            patch.object(streamers, "fetch_streamer_live_status", side_effect=probe),
            patch.object(streamers, "fetch_twitch_latest_vod") as fetch,
        ):
            self.assertEqual(streamers.check_all_streamers(self.db, self.manager, stop_event=cancel), [])
            fetch.assert_not_called()

    def test_pause_during_probe_prevents_auto_start(self):
        st = streamers.create_streamer_entry(self.db, "https://www.twitch.tv/name", auto_start=True)

        def probe(*args, **kwargs):
            self.db.update_streamer(st["id"], enabled=False)
            return {"vod_id": "id", "url": "https://www.twitch.tv/videos/12", "title": "test"}

        with (
            patch.object(streamers, "fetch_streamer_live_status", return_value={}),
            patch.object(streamers, "fetch_twitch_latest_vod", side_effect=probe),
            patch.object(streamers, "enqueue_streamer_vod") as enqueue,
        ):
            streamers.check_streamer(self.db, self.manager, st["id"])
            enqueue.assert_not_called()

    def test_formatter_masks_tokens_in_traceback_and_message(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(SafeFormatter())
        logger = logging.Logger("audit")
        logger.addHandler(handler)
        try:
            raise RuntimeError("https://api.telegram.org/bot123456:secret_token_123/sendDocument")
        except RuntimeError:
            logger.exception(
                "Authorization: Bearer secret_header, X-API-Token: secret_api, "
                "https://host/path?sig=secret_sig&token=secret_token http://user:secret_pass@host"
            )
        output = stream.getvalue()
        self.assertIn("RuntimeError", output)
        for sensitive in (
            "123456:secret_token_123",
            "secret_header",
            "secret_api",
            "secret_sig",
            "secret_token",
            "secret_pass",
        ):
            self.assertNotIn(sensitive, output)
