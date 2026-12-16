"""Офлайн-тесты пакета 3: оверлей, ASS-экранирование, upload-лимиты, audit_public_export."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from core import paths, processor, transcriber
from core.splitter import Segment
from scripts import audit_public_export
from studio.server import app as studio_app
from studio.server import config_bridge
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


def _png_bytes(width: int = 4, height: int = 4) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (255, 0, 0, 128)).save(buf, format="PNG")
    return buf.getvalue()


def _write_png(path: Path, width: int = 4, height: int = 4) -> Path:
    path.write_bytes(_png_bytes(width, height))
    return path


class TestOverlayValidation(unittest.TestCase):
    def _api(self, root: Path):
        db = StudioDB(root / "studio.db")
        manager = mock.MagicMock(spec=JobManager)
        app = studio_app.create_app(
            db=db, job_manager=manager, web_dist=root / "no_dist", api_token="tok"
        )
        client = TestClient(app, headers={"X-API-Token": "tok"})
        proj = db.create_project(
            title="Overlay",
            source_url_or_path="src.mp4",
            source_mode="video",
            config={},
            output_dir=str(root / "project"),
        )
        clips = db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Clip",
                    "start_sec": 0.0,
                    "end_sec": 10.0,
                    "status": "ready",
                }
            ],
        )
        return db, manager, client, proj, clips[0]

    def test_overlay_interval_validation_http_400(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db, manager, client, proj, clip = self._api(root)
            clip_id = clip["id"]
            for start, end in ((5.0, 5.0), (6.0, 3.0), (-1.0, 3.0)):
                with self.subTest(start=start, end=end):
                    resp = client.patch(
                        f"/api/clips/{clip_id}",
                        json={"overrides": {"overlay_start": start, "overlay_end": end}},
                    )
                    self.assertEqual(resp.status_code, 400, resp.text)
                    self.assertIn("оверле", resp.json()["detail"].lower())
            rer = client.post(
                f"/api/clips/{clip_id}/rerender",
                json={"overrides": {"overlay_start": 7.0, "overlay_end": 2.0}},
            )
            self.assertEqual(rer.status_code, 400, rer.text)

            with self.assertRaises(ValueError):
                config_bridge.validate_overlay_config(
                    {"overlay_start": 4.0, "overlay_end": 4.0}
                )
            with tempfile.TemporaryDirectory() as t2:
                sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
                with self.assertRaises(ValueError):
                    config_bridge.build_job_config(
                        "src.mp4",
                        {"overlay_start": 8.0, "overlay_end": 1.0},
                        sysinfo,
                        Path(t2),
                    )

    def test_missing_overlay_file_logs_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            missing = root / "missing_overlay.png"
            with self.assertLogs("studio.config_bridge", level="WARNING") as logs:
                with self.assertRaises(ValueError) as ctx:
                    config_bridge.validate_overlay_config(
                        {"overlay_image_path": str(missing)}
                    )
            self.assertIn("не найдена", str(ctx.exception))
            self.assertTrue(any("missing_overlay" in line for line in logs.output))

            db, manager, client, proj, clip = self._api(root / "api")
            resp = client.patch(
                f"/api/clips/{clip['id']}",
                json={"overrides": {"overlay_image_path": str(missing)}},
            )
            self.assertEqual(resp.status_code, 400, resp.text)
            self.assertIn("не найдена", resp.json()["detail"])

            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            with self.assertRaises(ValueError):
                config_bridge.build_job_config(
                    "src.mp4",
                    {"overlay_image_path": str(missing)},
                    sysinfo,
                    root / "out",
                )
            with self.assertLogs("core.processor", level="WARNING") as logs2:
                with self.assertRaises(ValueError) as ctx2:
                    processor.build_command(
                        "ffmpeg",
                        "in.mp4",
                        Segment(0.0, 5.0),
                        "out.mp4",
                        "center",
                        "libx264",
                        overlay_image_path=str(missing),
                    )
            self.assertIn("не найдена", str(ctx2.exception))
            self.assertTrue(any("missing_overlay" in line for line in logs2.output))

    def test_corrupt_overlay_file_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.png"
            bad.write_bytes(b"not-a-png")
            with self.assertLogs("studio.config_bridge", level="WARNING"):
                with self.assertRaises(ValueError) as ctx:
                    config_bridge.validate_overlay_config(
                        {"overlay_image_path": str(bad)}
                    )
            self.assertIn("прочитать", str(ctx.exception))
            with self.assertLogs("core.processor", level="WARNING"):
                with self.assertRaises(ValueError):
                    processor.build_command(
                        "ffmpeg", "in.mp4", Segment(0.0, 1.0), "out.mp4",
                        "center", "libx264", overlay_image_path=str(bad),
                    )

    def test_tall_png_overlay_height_capped_in_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            image = _write_png(root / "tall.png", 80, 4000)
            cmd = processor.build_command(
                "ffmpeg",
                "in.mp4",
                Segment(0.0, 10.0),
                "out.mp4",
                "center",
                "libx264",
                overlay_image_path=str(image),
                overlay_scale=0.65,
                overlay_x=0.5,
                overlay_y=0.65,
            )
            graph = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn(
                "scale=w='min(702,iw)':h='min(1920,ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2,format=rgba",
                graph,
            )
            self.assertIn("scale=w='min(702,iw)'", graph)
            self.assertIn("h='min(1920,ih)'", graph)


class TestAssEscaping(unittest.TestCase):
    def test_events_with_newlines_and_dialogue_injection_do_not_break_structure(self) -> None:
        events = [
            {
                "start": 0.0,
                "end": 1.0,
                "text": "слово\nDialogue: 0,0:00:00.00,0:00:05.00,Shorts,,0,0,0,,HACK\r\nещё",
            },
            {
                "start": 1.0,
                "end": 2.0,
                "words": [
                    {"word": "a\\Nb", "start": 1.0, "end": 1.4},
                    {"word": "c\\hd", "start": 1.4, "end": 1.8},
                    {"word": "{тег}слово\r\nDialogue: 0,0:00:00.00,0:00:01.00,Shorts,,0,0,0,,X",
                     "start": 1.8, "end": 2.0},
                ],
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            ass = Path(td) / "events.ass"
            transcriber.write_ass_events(events, 0.0, 2.0, ass)
            text = ass.read_text(encoding="utf-8")
        lines = text.splitlines()
        dialogues = [line for line in lines if line.startswith("Dialogue:")]
        self.assertEqual(len(dialogues), 2)
        joined = "\n".join(dialogues)
        self.assertNotIn("\\N", joined)
        self.assertNotIn("\\h", joined)
        self.assertNotIn("{тег}", joined)
        # Пользовательский перевод строки не создал отдельное событие HACK.
        self.assertEqual(sum(1 for line in lines if line.startswith("Dialogue: 0,")), 2)
        self.assertEqual(
            sum(1 for line in lines if line.startswith("Dialogue:")), 2
        )

    def test_karaoke_sanitizes_words_and_preserves_layout(self) -> None:
        cues = [
            {
                "start": 0.0,
                "end": 2.0,
                "words": [
                    {"word": "слово\nDialogue: bad", "start": 0.0, "end": 0.5},
                    {"word": "a\\N", "start": 0.5, "end": 1.0},
                    {"word": "{x}", "start": 1.0, "end": 1.5},
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            ass = Path(td) / "karaoke.ass"
            transcriber.write_ass_karaoke(cues, ass)
            text = ass.read_text(encoding="utf-8")
        lines = text.splitlines()
        dialogues = [line for line in lines if line.startswith("Dialogue:")]
        self.assertEqual(len(dialogues), 1)
        dialogue = dialogues[0]
        self.assertNotIn("Dialogue: bad", dialogue)
        self.assertNotIn("{x}", dialogue)
        self.assertIn("СЛОВО", dialogue)
        self.assertIn("A＼N", dialogue)
        self.assertNotIn("A\\N", dialogue)

    def test_hook_intentional_linebreak_and_badge_sanitized(self) -> None:
        self.assertEqual(
            transcriber.wrap_hook_text("Первая строка\nВторая строка"),
            "Первая строка\\NВторая строка",
        )
        self.assertNotIn("\\N", transcriber.wrap_hook_text("a\\Nb"))
        hook = {
            "enabled": True,
            "text": "Первая строка\nВторая строка\nDialogue: 0,0:00:00.00,0:00:01.00,Shorts,,0,0,0,,BAD",
            "font_size": 58,
            "font_name": "Arial",
            "uppercase": False,
        }
        badge = "Бейдж\nDialogue: 0,0:00:00.00,0:00:01.00,Shorts,,0,0,0,,BAD2 {x} \\N"
        with tempfile.TemporaryDirectory() as td:
            ass = Path(td) / "hook.ass"
            transcriber.write_ass_hook(5.0, ass, hook=hook, font_name="Arial", top_badge=badge)
            text = ass.read_text(encoding="utf-8")
        dialogues = [line for line in text.splitlines() if line.startswith("Dialogue:")]
        self.assertEqual(len(dialogues), 2)
        hook_lines = [line for line in dialogues if ",Hook," in line]
        self.assertEqual(len(hook_lines), 1)
        self.assertIn("Первая строка\\NВторая строка", hook_lines[0])
        badge_lines = [line for line in dialogues if ",PartBadge," in line]
        self.assertEqual(len(badge_lines), 1)
        self.assertTrue(badge_lines[0].startswith("Dialogue: 2,"))
        self.assertIn("Бейдж Dialogue:", badge_lines[0])
        self.assertNotIn("{x}", "\n".join(dialogues))


class TestUploadEndpointsStreaming(unittest.TestCase):
    def _make_app(self, root: Path):
        old_temp = paths.TEMP_DIR
        paths.TEMP_DIR = root / "temp"
        self.addCleanup(setattr, paths, "TEMP_DIR", old_temp)
        paths.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        db = StudioDB(root / "studio.db")
        manager = mock.MagicMock(spec=JobManager)
        app = studio_app.create_app(
            db=db, job_manager=manager, web_dist=root / "no_dist", api_token="tok"
        )
        client = TestClient(app, headers={"X-API-Token": "tok"})
        proj = db.create_project(
            title="Uploads",
            source_url_or_path="src.mp4",
            source_mode="video",
            config={},
            output_dir=str(root / "project"),
        )
        clips = db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Clip",
                    "start_sec": 0.0,
                    "end_sec": 10.0,
                    "status": "ready",
                }
            ],
        )
        return db, client, proj, clips[0]

    def _temp_uploads(self, root: Path) -> list[Path]:
        upload_dir = root / "temp" / "uploads"
        return [p for p in upload_dir.rglob("*") if p.is_file()] if upload_dir.exists() else []

    def test_overlay_upload_limit_413_and_bad_png_400_without_garbage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db, client, proj, clip = self._make_app(root)
            clip_id = clip["id"]
            url = f"/api/projects/{proj['id']}/clips/{clip_id}/overlay-image"

            with mock.patch.object(studio_app, "MAX_OVERLAY_UPLOAD_BYTES", 100):
                too_big = client.post(
                    url, files={"file": ("big.png", b"x" * 200, "image/png")}
                )
            self.assertEqual(too_big.status_code, 413, too_big.text)
            self.assertEqual(self._temp_uploads(root), [])

            bad = client.post(
                url, files={"file": ("broken.png", b"not-a-png", "image/png")}
            )
            self.assertEqual(bad.status_code, 400, bad.text)
            overlay_dir = root / "project" / "overlays"
            self.assertEqual(
                [p for p in overlay_dir.glob("*") if p.is_file()] if overlay_dir.exists() else [],
                [],
            )
            self.assertEqual(self._temp_uploads(root), [])
            self.assertIsNone((db.get_clip(clip_id) or {}).get("overrides", {}).get("overlay_image_path"))

            good_bytes = _png_bytes(4, 4)
            good = client.post(
                url, files={"file": ("good.png", good_bytes, "image/png")}
            )
            self.assertEqual(good.status_code, 200, good.text)
            uploaded = good.json()
            self.assertTrue(Path(uploaded["path"]).is_file())
            self.assertEqual(self._temp_uploads(root), [])

    def test_banner_upload_limit_413_and_bad_png_400_without_garbage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bdir = root / "banners"
            bdir.mkdir()
            db, client, proj, clip = self._make_app(root)
            with mock.patch.object(paths.runtime, "banners_dir", return_value=bdir):
                with mock.patch.object(studio_app, "MAX_BANNER_UPLOAD_BYTES", 100):
                    too_big = client.post(
                        "/api/banners/upload",
                        files={"file": ("big.png", b"x" * 200, "image/png")},
                    )
                self.assertEqual(too_big.status_code, 413, too_big.text)
                self.assertEqual(self._temp_uploads(root), [])

                bad = client.post(
                    "/api/banners/upload",
                    files={"file": ("broken.png", b"not-a-png", "image/png")},
                )
                self.assertEqual(bad.status_code, 400, bad.text)
                self.assertEqual(list(bdir.glob("*")), [])
                self.assertEqual(self._temp_uploads(root), [])

                good = client.post(
                    "/api/banners/upload",
                    files={"file": ("ok.png", _png_bytes(4, 4), "image/png")},
                )
                self.assertEqual(good.status_code, 200, good.text)
                self.assertEqual(len(list(bdir.glob("ok.png"))), 1)
                self.assertEqual(self._temp_uploads(root), [])

    def test_retention_upload_limit_413_and_bad_bytes_400_without_garbage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rdir = root / "retentions"
            rdir.mkdir()
            db, client, proj, clip = self._make_app(root)
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            with mock.patch.object(paths.runtime, "retentions_dir", return_value=rdir):
                with mock.patch.object(studio_app, "MAX_RETENTION_UPLOAD_BYTES", 100):
                    too_big = client.post(
                        "/api/retentions",
                        files={"file": ("big.mp4", b"x" * 200, "video/mp4")},
                    )
                self.assertEqual(too_big.status_code, 413, too_big.text)
                self.assertEqual(self._temp_uploads(root), [])

                with (
                    mock.patch.object(studio_app, "check_system", return_value=sysinfo),
                    mock.patch.object(
                        studio_app,
                        "run_hidden",
                        return_value=SimpleNamespace(returncode=1, stdout=""),
                    ),
                ):
                    bad = client.post(
                        "/api/retentions",
                        files={"file": ("broken.mp4", b"not-a-video", "video/mp4")},
                    )
                self.assertEqual(bad.status_code, 400, bad.text)
                self.assertEqual(list(rdir.glob("*")), [])
                self.assertEqual(self._temp_uploads(root), [])


class TestAuditPublicExport(unittest.TestCase):
    def _run(self, root: Path) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = audit_public_export.main(["--dir", str(root)])
        return code, buf.getvalue()

    def test_dir_mode_detects_gitignored_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ok.txt").write_text("hello\n", encoding="utf-8")
            code, out = self._run(root)
            self.assertEqual(code, 0, out)
            (root / ".env").write_text("TG_BOT_TOKEN=x\n", encoding="utf-8")
            code, out = self._run(root)
            self.assertEqual(code, 1)
            self.assertIn(".env", out)
            self.assertIn("ЗАПРЕЩ", out.upper())

    def test_dir_mode_rejects_symlink_without_reading_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "export"
            root.mkdir()
            outside = Path(td) / "outside_secret.txt"
            secret = "sk-" + "a" * 30
            outside.write_text(f"secret={secret}\n", encoding="utf-8")
            link = root / "leak.txt"
            try:
                os.symlink(outside, link)
                used_mock = False
            except (OSError, NotImplementedError):
                # Windows без прав на symlink: эмулируем lstat симлинка для проверки логики.
                link.write_text("safe-looking file\n", encoding="utf-8")
                original_lstat = Path.lstat

                def fake_lstat(self_path: Path):
                    if self_path == link:
                        return SimpleNamespace(st_mode=0o120777)
                    return original_lstat(self_path)

                used_mock = True
            if used_mock:
                with mock.patch.object(Path, "lstat", fake_lstat):
                    code, out = self._run(root)
            else:
                code, out = self._run(root)
            self.assertEqual(code, 1, out)
            self.assertIn("symlink", out.lower())
            self.assertIn("leak.txt", out)
            self.assertNotIn(secret, out)

    def test_default_export_files_still_works(self) -> None:
        files = audit_public_export.export_files()
        self.assertTrue(files)
        self.assertTrue(any(p.name == "audit_public_export.py" for p in files))


if __name__ == "__main__":
    unittest.main()
