"""Offline regression tests for the extended clip timeline editor."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestExtendedClipTimeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_dir.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "no_dist",
        )
        self.client = TestClient(self.app, headers={"X-API-Token": self.app.state.api_token})
        self.source = self.tmp / "source.mp4"
        self.source.write_bytes(b"video")
        project = self.db.create_project("timeline", str(self.source), "video", {})
        self.project_id = project["id"]
        self.db.update_project(
            self.project_id,
            source_media_path=str(self.source),
            transcript=[
                {"word": "до", "start": 1.0, "end": 1.5},
                {"word": "начало", "start": 30.0, "end": 30.5},
                {"word": "середина", "start": 45.0, "end": 45.5},
                {"word": "после", "start": 69.0, "end": 69.5},
                {"word": "дальше", "start": 95.0, "end": 95.5},
            ],
        )
        clips = self.db.replace_project_clips(
            self.project_id,
            [{
                "index_num": 0,
                "title": "clip",
                "start_sec": 30.0,
                "end_sec": 40.0,
                "source_media_path": str(self.source),
                "rel_start_sec": 30.0,
                "rel_end_sec": 40.0,
                "status": "ready",
                "words": [{"word": "начало", "start": 30.0, "end": 30.5}],
            }],
        )
        self.clip_id = clips[0]["id"]

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_expands_by_thirty_seconds_and_refreshes_transcript_words(self) -> None:
        fake_info = mock.Mock(ffmpeg="ffmpeg", ffprobe="ffprobe")
        with (
            mock.patch.object(studio_app, "check_system", return_value=fake_info),
            mock.patch.object(studio_app.splitter, "probe_duration", return_value=100.0),
        ):
            editor = self.client.get(f"/api/clips/{self.clip_id}/editor")
            self.assertEqual(editor.status_code, 200)
            self.assertEqual(editor.json()["min_start"], 0.0)
            self.assertEqual(editor.json()["max_end"], 100.0)

            response = self.client.patch(
                f"/api/clips/{self.clip_id}",
                json={"start_sec": 0.0, "end_sec": 70.0},
            )
        self.assertEqual(response.status_code, 200)
        clip = response.json()["clip"]
        self.assertEqual(clip["start_sec"], 0.0)
        self.assertEqual(clip["end_sec"], 70.0)
        self.assertGreaterEqual(clip["duration_sec"], 3.0)
        self.assertEqual(
            [word["word"] for word in clip["words"]],
            ["до", "начало", "середина", "после"],
        )

    def test_clamps_to_source_and_music_limit_without_short_clip(self) -> None:
        fake_info = mock.Mock(ffmpeg="ffmpeg", ffprobe="ffprobe")
        with (
            mock.patch.object(studio_app, "check_system", return_value=fake_info),
            mock.patch.object(studio_app.splitter, "probe_duration", return_value=100.0),
        ):
            response = self.client.patch(
                f"/api/clips/{self.clip_id}",
                json={"start_sec": -30.0, "end_sec": 200.0, "overrides": {"music_file": "music.mp3"}},
            )
        self.assertEqual(response.status_code, 200)
        clip = response.json()["clip"]
        self.assertEqual(clip["start_sec"], 0.0)
        self.assertEqual(clip["end_sec"], 59.0)
        self.assertGreaterEqual(clip["duration_sec"], 3.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
