"""Exercise the manager with a real storage root and an offline downloader."""
from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import horizontal_cutter as cutter
from core import paths
from studio.server.horizontal import HorizontalManager


class HorizontalStorage(unittest.TestCase):
    def test_workspace_proxy_restart_and_live_storage_switch(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        first, second = base / "Диск A", base / "Диск B"
        self.enterContext(patch.object(paths, "STORAGE_ROOT", first))
        self.enterContext(patch.object(paths, "projects_root_dir", return_value=base / "output"))
        self.enterContext(patch.object(cutter, "_ffmpeg", return_value="ffmpeg"))
        self.enterContext(patch.object(cutter.Operation, "probe", return_value={
            "streams": [{"codec_type": "video", "codec_name": "hevc", "width": 640, "height": 360}],
            "format": {"duration": "5000", "format_name": "matroska"},
        }))
        work_paths = []

        def download(_url, directory, *_args, **_kwargs):
            work_paths.append(directory)
            movie = directory / "stream.mkv"
            movie.write_bytes(b"movie")
            return movie

        def encode(cmd, *_args):
            proxy = Path(cmd[-1])
            work_paths.append(proxy)
            proxy.write_bytes(b"proxy")

        fetch = self.enterContext(patch.object(cutter.downloader, "download_video", side_effect=download))
        self.enterContext(patch.object(cutter.Operation, "encode", side_effect=encode))
        url = "https://youtu.be/AbC-123?t=20"

        def load(manager):
            started = manager.start_source(url)
            for _ in range(500):
                status = manager.status(started["job"]["job_id"])
                if status["job"]["status"] != "running":
                    self.assertEqual(status["job"]["status"], "done", status)
                    return status["source"]
                time.sleep(0.01)
            self.fail("source timeout")

        manager = HorizontalManager()
        try:
            src = load(manager)
            self.assertEqual(len(work_paths), 2)
            self.assertTrue(all(p.is_relative_to(first / "temp") for p in work_paths))
            draft = [{"start": 2, "end": 9, "title": "Вступление"}]
            manager.save_cache_draft(src["cache_id"], draft)
            entry, = manager.list_cache()
            for field in ("video_path", "preview_path"):
                self.assertTrue(Path(entry[field]).is_relative_to(first / "horizontal_cache"))
        finally:
            manager.shutdown()
        self.assertFalse(any(p.exists() for p in work_paths))
        manager = HorizontalManager()
        self.addCleanup(manager.shutdown)
        reopened = manager.start_source("https://www.youtube.com/live/AbC-123?si=xyz")
        self.assertTrue(reopened["source"]["cached"])
        self.assertEqual(reopened["segments"], draft)
        self.assertEqual(manager.media(reopened["source"]["id"]).read_bytes(), b"proxy")
        manager.media(reopened["source"]["id"]).unlink()
        repaired = load(manager)
        self.assertEqual(manager.media(repaired["id"]).read_bytes(), b"proxy")
        self.assertEqual(manager.status()["segments"], draft)
        fetch.assert_called_once()
        paths.STORAGE_ROOT = second
        self.assertFalse(manager.status()["source"]["cache_id"])
        self.assertEqual(manager.list_cache(), [])
        work_paths.clear()
        load(manager)
        self.assertTrue(all(p.is_relative_to(second / "temp") for p in work_paths))
        self.assertTrue((second / "horizontal_cache/cache_index.json").is_file())
        paths.STORAGE_ROOT = first
        self.assertEqual(manager.start_source(url)["segments"], draft)
        self.assertEqual(fetch.call_count, 2)
        moved = base / "Перенос"
        shutil.copytree(first / "horizontal_cache", moved / "horizontal_cache")
        paths.STORAGE_ROOT = moved
        restored = manager.start_source(url)["source"]
        self.assertTrue(restored["cached"])
        self.assertTrue(manager.media(restored["id"]).is_relative_to(moved))
