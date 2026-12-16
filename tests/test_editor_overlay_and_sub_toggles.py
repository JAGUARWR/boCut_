"""Офлайн-тесты: Telegram ID, флаги субтитров и картинка поверх клипа."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from bot import config as bot_config
from core import processor, transcriber
from core.splitter import Segment
from studio.server import app as studio_app
from studio.server import config_bridge, tg_export
from studio.server.db import StudioDB


def _png_bytes(width: int = 4, height: int = 4) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (255, 0, 0, 128)).save(buf, format="PNG")
    return buf.getvalue()


def _write_png(path: Path, width: int = 4, height: int = 4) -> Path:
    path.write_bytes(_png_bytes(width, height))
    return path


BOT_ID_MESSAGE = (
    "Указан ID самого бота, а не ваш личный Telegram ID. "
    "Узнайте свой ID через @userinfobot и вставьте его в поле Telegram ID."
)


class TestTelegramBotId(unittest.TestCase):
    def test_extract_bot_id(self) -> None:
        self.assertEqual(config_bridge.extract_bot_id("123456:ABC"), "123456")
        self.assertEqual(config_bridge.extract_bot_id(" 987 :x"), "987")
        self.assertIsNone(config_bridge.extract_bot_id("not-a-token"))
        self.assertIsNone(config_bridge.extract_bot_id("abc:def"))

    def test_save_rejects_bot_id(self) -> None:
        token = "123456789:ABCdefGHIjklMNOpqrSTUvwx7890"
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                for key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS", "BOT_TOKEN"):
                    os.environ.pop(key, None)
                with self.assertRaises(ValueError) as ctx:
                    config_bridge.save_settings_payload(
                        {
                            "TG_BOT_TOKEN": token,
                            "TG_ALLOWED_USER_IDS": "123456789",
                        },
                        env_path=env_path,
                    )
            self.assertEqual(str(ctx.exception), BOT_ID_MESSAGE)

    def test_save_allows_personal_id(self) -> None:
        token = "123456789:ABCdefGHIjklMNOpqrSTUvwx7890"
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                for key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS", "BOT_TOKEN"):
                    os.environ.pop(key, None)
                res = config_bridge.save_settings_payload(
                    {
                        "TG_BOT_TOKEN": token,
                        "TG_ALLOWED_USER_IDS": "987654321, 555",
                    },
                    env_path=env_path,
                )
            self.assertTrue(res["TG_BOT_TOKEN_SET"])
            self.assertEqual(res["TG_ALLOWED_USER_IDS"], "987654321, 555")

    def test_bot_config_rejects_bot_id(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "TG_BOT_TOKEN": "123456789:ABCdefGHIjklMNOpqrSTUvwx7890",
                "TG_ALLOWED_USER_IDS": "123456789",
            },
            clear=False,
        ):
            with self.assertRaises(bot_config.BotConfigError) as ctx:
                bot_config.load_bot_config()
        self.assertEqual(str(ctx.exception), BOT_ID_MESSAGE)

    def test_settings_endpoint_returns_400_for_bot_id(self) -> None:
        token = "123456789:ABCdefGHIjklMNOpqrSTUvwx7890"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            app = studio_app.create_app(db=db, web_dist=root / "no_dist")
            client = TestClient(app, headers={"X-API-Token": app.state.api_token})
            with mock.patch.dict(os.environ, {}, clear=False):
                for key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS", "BOT_TOKEN"):
                    os.environ.pop(key, None)
                resp = client.put(
                    "/api/settings",
                    json={
                        "TG_BOT_TOKEN": token,
                        "TG_ALLOWED_USER_IDS": "123456789",
                    },
                )
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertEqual(resp.json()["detail"], BOT_ID_MESSAGE)

    def test_telegram_403_messages(self) -> None:
        self.assertEqual(
            tg_export._telegram_error_message(
                403, "Forbidden: bot can't send messages to the bot"
            ),
            BOT_ID_MESSAGE,
        )
        self.assertIn(
            "/start",
            tg_export._telegram_error_message(
                403, "Forbidden: bot can't initiate conversation with a user"
            ),
        )


class TestSubtitleToggles(unittest.TestCase):
    def _style(self, path: Path) -> str:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("Style: Karaoke") or line.startswith("Style: Shorts"):
                return line
        raise AssertionError("style not found")

    def test_karaoke_outline_and_highlight_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cues = [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "words": [
                        {"word": "a", "start": 0.0, "end": 0.5},
                        {"word": "b", "start": 0.5, "end": 1.0},
                    ],
                }
            ]
            ass = Path(tmp) / "karaoke.ass"
            transcriber.write_ass_karaoke(
                cues,
                ass,
                outline_enabled=False,
                highlight_enabled=False,
            )
            style = self._style(ass)
            self.assertIn(",1,0,0,2,", style)
            text = ass.read_text(encoding="utf-8")
            dialogue = [line for line in text.splitlines() if line.startswith("Dialogue:")][0]
            self.assertNotIn("\\k", dialogue)
            self.assertIn("A B", dialogue)

    def test_defaults_keep_outline_and_karaoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cues = [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "words": [{"word": "a", "start": 0.0, "end": 1.0}],
                }
            ]
            ass = Path(tmp) / "karaoke.ass"
            transcriber.write_ass_karaoke(cues, ass)
            self.assertIn(",1,7,0,2,", self._style(ass))
            self.assertIn("\\k", ass.read_text(encoding="utf-8"))

    def test_phrases_outline_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ass = Path(tmp) / "phrases.ass"
            transcriber.write_ass_events(
                [{"start": 0.0, "end": 1.0, "text": "hello"}],
                0.0,
                1.0,
                ass,
                outline_enabled=False,
            )
            self.assertIn(",1,0,0,2,", self._style(ass))


class TestConfigBridgeFlags(unittest.TestCase):
    def test_sub_and_overlay_flags_reach_job_config(self) -> None:
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            image = _write_png(Path(tmp) / "overlay.png")
            cfg = config_bridge.build_job_config(
                "src.mp4",
                {
                    "sub_outline_enabled": False,
                    "sub_highlight_enabled": False,
                    "overlay_image_path": str(image),
                    "overlay_x": 0.2,
                    "overlay_y": 0.7,
                    "overlay_scale": 0.4,
                    "overlay_start": 1.5,
                    "overlay_end": 4.5,
                },
                sysinfo,
                Path(tmp),
            )
        self.assertFalse(cfg.sub_outline_enabled)
        self.assertFalse(cfg.sub_highlight_enabled)
        self.assertEqual(cfg.overlay_image_path, str(image))
        self.assertEqual(cfg.overlay_x, 0.2)
        self.assertEqual(cfg.overlay_y, 0.7)
        self.assertEqual(cfg.overlay_scale, 0.4)
        self.assertEqual(cfg.overlay_start, 1.5)
        self.assertEqual(cfg.overlay_end, 4.5)

    def test_flags_default_true(self) -> None:
        defaults = config_bridge.default_studio_config()
        self.assertTrue(defaults["sub_outline_enabled"])
        self.assertTrue(defaults["sub_highlight_enabled"])
        self.assertIsNone(defaults["overlay_image_path"])

    def test_null_override_clears_overlay(self) -> None:
        merged = config_bridge.merge_studio_config(
            {"overlay_image_path": "C:/old.png", "overlay_start": 1.0},
            {"overlay_image_path": None, "overlay_start": None},
        )
        self.assertIsNone(merged["overlay_image_path"])
        self.assertIsNone(merged["overlay_start"])


class TestClipOverlay(unittest.TestCase):
    def test_overlay_ffmpeg_input_scale_and_enable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = _write_png(Path(tmp) / "overlay.png")
            cmd = processor.build_command(
                "ffmpeg",
                "in.mp4",
                Segment(0.0, 10.0),
                "out.mp4",
                "center",
                "libx264",
                overlay_image_path=str(image),
                overlay_x=0.5,
                overlay_y=0.65,
                overlay_scale=0.65,
                overlay_start=1.0,
                overlay_end=5.0,
            )
            graph = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn(str(image), cmd)
            self.assertIn(
                "scale=w='min(702,iw)':h='min(1920,ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2,format=rgba",
                graph,
            )
            self.assertIn("overlay=x='max(0\\,min(W-w\\,540-w/2))'", graph)
            self.assertIn("enable='between(t,1.000,5.000)'", graph)
            self.assertNotIn("shortest", graph)

    def test_overlay_defaults_and_no_shortest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = _write_png(Path(tmp) / "overlay.webp")
            cmd = processor.build_command(
                "ffmpeg",
                "in.mp4",
                Segment(0.0, 4.0),
                "out.mp4",
                "blur",
                "libx264",
                overlay_image_path=str(image),
            )
            graph = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn(
                "scale=w='min(702,iw)':h='min(1920,ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2,format=rgba",
                graph,
            )
            self.assertNotIn("enable=", graph)
            overlay_part = graph[graph.index("[base][ov_img]overlay="):]
            self.assertNotIn("shortest=1", overlay_part)

    def test_overrides_roundtrip_and_upload_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = StudioDB(root / "studio.db")
            app = studio_app.create_app(db=db, web_dist=root / "no_dist")
            client = TestClient(app, headers={"X-API-Token": app.state.api_token})
            proj = db.create_project(
                "Overlay",
                "src.mp4",
                "video",
                {},
                output_dir=str(root / "project"),
            )
            clips = db.replace_project_clips(
                proj["id"],
                [
                    {
                        "index_num": 0,
                        "title": "Clip",
                        "start_sec": 0.0,
                        "end_sec": 5.0,
                        "status": "ready",
                    }
                ],
            )
            clip_id = clips[0]["id"]
            payload = {
                "sub_outline_enabled": False,
                "sub_highlight_enabled": False,
                "overlay_x": 0.2,
                "overlay_y": 0.8,
                "overlay_scale": 0.4,
                "overlay_start": 1.0,
                "overlay_end": 3.0,
            }
            resp = client.patch(f"/api/clips/{clip_id}", json={"overrides": payload})
            self.assertEqual(resp.status_code, 200, resp.text)

            payload = _png_bytes(4, 4)
            upload = client.post(
                f"/api/projects/{proj['id']}/clips/{clip_id}/overlay-image",
                files={"file": ("shot.png", payload, "image/png")},
            )
            self.assertEqual(upload.status_code, 200, upload.text)
            uploaded = upload.json()
            self.assertTrue(Path(uploaded["path"]).is_file())
            self.assertIn("/api/media/clip-overlay/", uploaded["url"])
            media = client.get(uploaded["url"])
            self.assertEqual(media.status_code, 200, media.text)
            self.assertEqual(media.content, payload)

            data = client.get(f"/api/clips/{clip_id}/editor-data")
            self.assertEqual(data.status_code, 200, data.text)
            body = data.json()
            ov = body["overrides"]
            self.assertFalse(ov["sub_outline_enabled"])
            self.assertFalse(ov["sub_highlight_enabled"])
            self.assertEqual(ov["overlay_x"], 0.2)
            self.assertEqual(ov["overlay_y"], 0.8)
            self.assertEqual(ov["overlay_scale"], 0.4)
            self.assertEqual(ov["overlay_start"], 1.0)
            self.assertEqual(ov["overlay_end"], 3.0)
            self.assertEqual(ov["overlay_image_path"], uploaded["path"])
            self.assertTrue(body["overlay_image_url"])


if __name__ == "__main__":
    unittest.main()
