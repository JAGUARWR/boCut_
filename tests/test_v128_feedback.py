"""Регрессии по фидбеку пользователей: YouTube-фолбэки, залипалки, позиция субтитров."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, processor, transcriber  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import config_bridge  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestYoutubeFallbackChain(unittest.TestCase):
    def test_chain_has_tv_web_safari_and_web_fallbacks(self):
        chain = downloader._youtube_video_attempts()
        clients = [tuple(a.get("player_client") or ()) for a in chain]
        flat = {c for group in clients for c in group}
        self.assertNotIn("ios", flat, "ios даёт Requested format is not available")
        self.assertEqual(clients[0], ("tv", "android_vr"))
        self.assertEqual(clients[1], ("android_vr",))
        self.assertIn(("web_safari",), clients)
        self.assertIn(("web", "default"), clients)
        self.assertIsNone(chain[-1]["player_client"], "последний шаг — нативный дефолт yt-dlp")
        self.assertEqual(chain[0]["format"], "bv*+ba/b")
        # Последний шаг тоже мердж: одиночный «best» отдавал 360p (format 18).
        self.assertEqual(chain[-1]["format"], "bv*+ba/b")

    def test_triggers_recognised(self):
        for msg in (
            "ERROR: cannot access local variable 'new_player_ytcfg' where it is not associated with a value",
            "ERROR: Requested format is not available",
            "HTTP Error 403: Forbidden",
        ):
            self.assertTrue(downloader._is_youtube_client_failure(msg), msg)
        self.assertFalse(downloader._is_youtube_client_failure("Failed to resolve host"))
        # Антибот идёт своим контуром (куки/браузер), иначе теряется подсказка про вход.
        self.assertTrue(downloader._is_bot_check_error("ERROR: Sign in to confirm you're not a bot"))
        self.assertFalse(downloader._is_youtube_client_failure("ERROR: Sign in to confirm you're not a bot"))

    def test_download_video_walks_chain_and_drops_format_on_last_step(self):
        calls: list[list[str]] = []

        def fake_cli(exe, args, **kwargs):
            calls.append(list(args))
            if len(calls) < 3:
                raise RuntimeError(
                    "ERROR: cannot access local variable 'new_player_ytcfg' where it is not associated with a value"
                )
            out = Path(tempfile.mkdtemp()) / "video.mp4"
            out.write_bytes(b"x" * 4096)
            return str(out)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with (
                mock.patch.object(downloader.runtime, "is_frozen", return_value=True),
                mock.patch.object(downloader, "_find_ytdlp_exe_or_none", return_value=Path("yt-dlp.exe")),
                mock.patch.object(downloader, "_run_ytdlp_cli", side_effect=fake_cli),
                mock.patch.object(downloader, "_ensure_ffmpeg_path"),
                mock.patch("core.runtime.find_ffprobe", return_value=None),
                mock.patch.object(downloader, "_cached_youtube_clients", return_value=None),
            ):
                downloader.download_video(
                    "https://www.youtube.com/watch?v=abc",
                    tmp,
                    tmp,
                    use_cache=False,
                    log=lambda _m: None,
                )

        self.assertEqual(len(calls), 3)
        self.assertIn("tv,android_vr", " ".join(calls[0]))
        self.assertIn("android_vr", " ".join(calls[1]))
        # Формат остаётся мердж-селектором качества с обязательным видео-потоком,
        # а не одиночным 360p «best»/audio-only.
        fmt_idx = calls[2].index("-f") + 1
        self.assertNotEqual(calls[2][fmt_idx], "best")
        self.assertIn("bestvideo", calls[2][fmt_idx])
        self.assertIn("vcodec!=none", calls[2][fmt_idx])


class TestRetentionFeedback(unittest.TestCase):
    def test_default_base_preset_when_full_retention_and_empty(self):
        cfg = config_bridge.merge_studio_config(
            {"crop_mode": "full_retention", "retention_enabled": True, "retention_videos": []}
        )
        self.assertEqual(cfg["retention_preset"], config_bridge.DEFAULT_RETENTION_PRESET)
        self.assertEqual(cfg["retention_videos"], [config_bridge.DEFAULT_RETENTION_PRESET])

    def test_user_selection_is_preserved(self):
        cfg = config_bridge.merge_studio_config(
            {"crop_mode": "full_retention", "retention_enabled": True, "retention_videos": ["my clip.mp4"]}
        )
        self.assertEqual(cfg["retention_videos"], ["my clip.mp4"])

    def test_pool_mixes_base_presets_and_user_files(self):
        rendered: list[str] = []

        def fake_renderer(pid: str) -> Path:
            rendered.append(pid)
            return Path(tempfile.gettempdir()) / f"{pid}.mp4"

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            user_file = base / "своя залипалка.mp4"
            user_file.write_bytes(b"mp4")
            with mock.patch("core.runtime.retentions_dir", return_value=base):
                pool = processor.resolve_retention_videos_pool(
                    ["ring_escape", "своя залипалка.mp4"], shuffle=False, preset_renderer=fake_renderer
                )
        self.assertEqual(rendered, ["ring_escape"])
        self.assertEqual([p.name for p in pool], ["ring_escape.mp4", "своя залипалка.mp4"])

    def test_multi_upload_with_cyrillic_and_spaces(self):
        ret_dir = Path(tempfile.mkdtemp()) / "retentions"
        ret_dir.mkdir(parents=True)
        db = StudioDB(Path(tempfile.mkdtemp()) / "studio.db")
        app = studio_app.create_app(db=db, job_manager=JobManager(db), api_token="tok")

        from fastapi.testclient import TestClient

        client = TestClient(app)
        with (
            mock.patch("core.runtime.retentions_dir", return_value=ret_dir),
            mock.patch.object(studio_app, "_validate_uploaded_content", return_value=None),
        ):
            resp = client.post(
                "/api/retentions",
                headers={"X-API-Token": "tok"},
                files=[
                    ("files", ("Моя залипалка.mp4", b"a" * 32, "video/mp4")),
                    ("files", ("clip two.mov", b"b" * 32, "video/quicktime")),
                ],
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(len(body["uploaded_items"]), 2)
            names = sorted(item["name"] for item in body["retentions"])
            self.assertEqual(names, ["clip two.mov", "Моя залипалка.mp4"])
            self.assertEqual(body["errors"], [])

            single = client.post(
                "/api/retentions",
                headers={"X-API-Token": "tok"},
                files={"file": ("one.webm", b"c" * 16, "video/webm")},
            )
            self.assertEqual(single.status_code, 200)
            self.assertEqual(single.json()["uploaded"]["name"], "one.webm")

    def test_invalid_extension_reported_not_swallowed(self):
        ret_dir = Path(tempfile.mkdtemp()) / "retentions"
        ret_dir.mkdir(parents=True)
        db = StudioDB(Path(tempfile.mkdtemp()) / "studio.db")
        app = studio_app.create_app(db=db, job_manager=JobManager(db), api_token="tok")

        from fastapi.testclient import TestClient

        client = TestClient(app)
        with mock.patch("core.runtime.retentions_dir", return_value=ret_dir):
            resp = client.post(
                "/api/retentions",
                headers={"X-API-Token": "tok"},
                files={"file": ("notes.txt", b"text", "text/plain")},
            )
        self.assertEqual(resp.status_code, 400)


class TestSubtitlePosition(unittest.TestCase):
    def test_manual_position_lands_in_ass(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub.ass"
            transcriber.write_ass_events(
                [(0.5, 1.5, "Привет")], 0.0, 10.0, out, subtitle_y_pct=50
            )
            text = out.read_text(encoding="utf-8")
        self.assertIn("\\an5\\pos(540,960)", text)

    def test_auto_keeps_old_positioning(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub.ass"
            transcriber.write_ass_events(
                [(0.5, 1.5, "Привет")], 0.0, 10.0, out, margin_v=400, subtitle_y_pct=None
            )
            text = out.read_text(encoding="utf-8")
        self.assertNotIn("\\an5\\pos(540,960)", text)
        self.assertNotIn("subtitle", text.lower())

    def test_karaoke_uses_manual_center(self):
        words = [transcriber.Word(0.5, 1.0, "привет")]
        cues = transcriber.build_karaoke_cues(words, 0.0, 5.0)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "karaoke.ass"
            transcriber.write_ass_karaoke(cues, out, subtitle_y_pct=22)
            text = out.read_text(encoding="utf-8")
        self.assertIn("\\an5\\pos(540,422)", text)

    def test_karaoke_auto_unchanged(self):
        words = [transcriber.Word(0.5, 1.0, "привет")]
        cues = transcriber.build_karaoke_cues(words, 0.0, 5.0)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "karaoke.ass"
            transcriber.write_ass_karaoke(cues, out, margin_v=400)
            text = out.read_text(encoding="utf-8")
        self.assertIn("\\an2\\pos(540,1520)", text)

    def test_old_preset_without_field_normalises_to_auto(self):
        cfg = config_bridge.merge_studio_config({"sub_style": "Караоке"})
        self.assertIsNone(cfg["subtitle_y_pct"])

    def test_preset_value_is_clamped(self):
        self.assertEqual(config_bridge.merge_studio_config({"subtitle_y_pct": 150})["subtitle_y_pct"], 92.0)
        self.assertEqual(config_bridge.merge_studio_config({"subtitle_y_pct": 1})["subtitle_y_pct"], 10.0)
        self.assertEqual(config_bridge.merge_studio_config({"subtitle_y_pct": "50.0"})["subtitle_y_pct"], 50.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
