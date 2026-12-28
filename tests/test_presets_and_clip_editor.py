from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from core import paths, runtime
from studio.server import app as studio_app
from studio.server import config_bridge
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestPresetsAndClipEditor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_preset_editor_"))
        self.db_path = self.tmp / "studio.db"
        self.db = StudioDB(self.db_path)
        self.token = "test-api-token-presets-editor"
        self.headers = {"X-API-Token": self.token}

        self.patchers = [
            mock.patch.object(runtime, "user_data_dir", return_value=self.tmp),
            mock.patch.object(paths, "TEMP_DIR", self.tmp / "temp"),
        ]
        for p in self.patchers:
            p.start()

        (self.tmp / "projects").mkdir(parents=True, exist_ok=True)
        (self.tmp / "temp").mkdir(parents=True, exist_ok=True)

        self.manager = JobManager(self.db)
        self.app = studio_app.create_app(db=self.db, job_manager=self.manager, api_token=self.token)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        for p in reversed(self.patchers):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_auth_required_without_token(self) -> None:
        for method, url in [
            ("GET", "/api/presets"),
            ("POST", "/api/presets"),
            ("PUT", "/api/presets/p1"),
            ("DELETE", "/api/presets/p1"),
            ("GET", "/api/clips/c1/editor-data"),
            ("POST", "/api/clips/c1/edit-and-rerender"),
            ("GET", "/api/source-cache/check?url=https://youtu.be/dQw4w9WgXcQ"),
        ]:
            resp = self.client.request(method, url)
            self.assertEqual(resp.status_code, 401, f"{method} {url} must require token")

    def test_presets_crud_and_builtin_protection(self) -> None:
        r_list = self.client.get("/api/presets", headers=self.headers)
        self.assertEqual(r_list.status_code, 200)
        presets = r_list.json()["presets"]
        builtin_names = {p["name"] for p in presets if p.get("builtin")}
        self.assertEqual(
            builtin_names,
            {"Стрим + залипалка", "Подкаст / Интервью", "Фильм (По порядку)"},
        )

        # Встроенный пресет защищён от удаления
        r_del_builtin = self.client.delete(
            "/api/presets/builtin_stream_retention",
            headers=self.headers,
        )
        self.assertEqual(r_del_builtin.status_code, 403)

        # Создание пользовательского пресета (POST)
        r_create = self.client.post(
            "/api/presets",
            headers=self.headers,
            json={"name": "Мой пресет", "config": {"crop_mode": "auto", "sub_style": "Фразы"}},
        )
        self.assertEqual(r_create.status_code, 200)
        created = r_create.json()["preset"]
        self.assertFalse(created["builtin"])
        pid = created["id"]

        # Обновление (PUT /api/presets/{id})
        r_upd = self.client.put(
            f"/api/presets/{pid}",
            headers=self.headers,
            json={"name": "Мой обновлённый пресет", "config": {"crop_mode": "blur", "sub_style": "Караоке"}},
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["preset"]["name"], "Мой обновлённый пресет")
        self.assertEqual(r_upd.json()["preset"]["config"]["crop_mode"], "blur")

        # Удаление пользовательского пресета
        r_del = self.client.delete(f"/api/presets/{pid}", headers=self.headers)
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.json()["deleted"])

    def test_clip_editor_data_and_edit_and_rerender_writes_edited_ass(self) -> None:
        src_mp4 = self.tmp / "source.mp4"
        src_mp4.write_bytes(b"fake-video-bytes")
        proj = self.db.create_project(
            "Test Project",
            str(src_mp4),
            "video",
            {"crop_mode": "center", "sub_style": "Фразы"},
        )
        self.db.update_project(proj["id"], source_media_path=str(src_mp4), status="ready")

        out_mp4 = self.tmp / "projects" / proj["id"] / "clips" / "clip_001.mp4"
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        out_mp4.write_bytes(b"old-clip")

        clips = self.db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Клип 1",
                    "start_sec": 10.0,
                    "end_sec": 20.0,
                    "rel_start_sec": 10.0,
                    "rel_end_sec": 20.0,
                    "words": [
                        {"word": "Старый", "start": 11.0, "end": 12.0},
                        {"word": "текст", "start": 12.1, "end": 13.0},
                    ],
                    "status": "ready",
                    "mp4_path": str(out_mp4),
                }
            ],
        )
        clip = clips[0]

        r_ed = self.client.get(f"/api/clips/{clip['id']}/editor-data", headers=self.headers)
        self.assertEqual(r_ed.status_code, 200)
        data = r_ed.json()
        self.assertEqual(data["start_sec"], 10.0)
        self.assertEqual(data["end_sec"], 20.0)
        self.assertEqual(data["duration"], 10.0)
        self.assertEqual(len(data["words"]), 2)

        captured_ass_texts: list[str] = []

        def fake_render_clips(*args, **kwargs):
            edits = kwargs["edits"]
            self.assertEqual(edits.speed, 1.25)
            self.assertEqual(edits.text_layers[0]["text"], "Старт")
            self.assertAlmostEqual(edits.camera.scale, .7)
            self.assertEqual(kwargs["hyperframes_events"][0][0]["x"], 37)
            sub_paths = kwargs.get("subtitle_paths") or []
            if sub_paths and Path(sub_paths[0]).is_file():
                captured_ass_texts.append(Path(sub_paths[0]).read_text(encoding="utf-8"))
            work_dir = args[3]
            out_file = Path(work_dir) / "clip_001.mp4"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(b"new-rerendered-clip")
            return [out_file]

        with mock.patch("studio.server.jobs.rerender_single_clip_fn", create=True), \
             mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
             mock.patch("studio.server.jobs._make_thumb", return_value=""), \
             mock.patch("studio.server.jobs.check_system") as m_sys:
            m_sys.return_value = mock.MagicMock(
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                best_encoder="libx264",
                nvenc=False,
                hardware=None,
                whisper_device="cpu",
                whisper_compute="int8",
            )
            r_rerender = self.client.post(
                f"/api/clips/{clip['id']}/edit-and-rerender",
                headers=self.headers,
                json={
                    "start_sec": 11.0,
                    "end_sec": 19.0,
                    "custom_subtitles": [
                        {"text": "Исправленный субтитр", "start": 12.0, "end": 14.0}
                    ],
                    "overrides": {"crop_mode": "blur", "sub_style": "Фразы",
                                  "subtitle_x_pct": 25, "subtitle_y_pct": 50,
                                  "camera_box": {"x": 20, "y": 45, "scale": .7},
                                  "clip_speed": 1.25, "text_layers": [{"text": "Старт"}],
                                  "hf_overlay_events": [{"type": "callout", "manual": True,
                                                         "title": "Счёт", "x": 37}]},
                },
            )
            self.assertEqual(r_rerender.status_code, 200)

            # Ждём завершения очереди одиночного перерендера
            import time
            for _ in range(50):
                cur = self.db.get_clip(clip["id"])
                if cur and cur["status"] == "ready":
                    break
                time.sleep(0.05)

        cur_clip = self.db.get_clip(clip["id"])
        self.assertIsNotNone(cur_clip)
        self.assertEqual(cur_clip["status"], "ready")
        self.assertEqual(cur_clip["start_sec"], 11.0)
        self.assertEqual(cur_clip["end_sec"], 19.0)
        self.assertTrue(captured_ass_texts, "Ожидалась генерация .ass с отредактированными субтитрами")
        self.assertIn(r"\pos(270,960)", captured_ass_texts[0])
        self.assertIn("Исправленный", captured_ass_texts[0])
        self.assertIn("субтитр", captured_ass_texts[0])

class TestConfigBridgeNormalization(unittest.TestCase):
    """Аудит M-9/M-10: дефолты полные, типы старых пресетов нормализуются мягко."""

    def test_defaults_include_quality_vod_and_badge_number(self):
        cfg = config_bridge.default_studio_config()
        self.assertEqual(cfg["max_quality"], "1080p")
        self.assertEqual(cfg["auto_vod_minutes"], 25)
        self.assertIsNone(cfg["part_badge_number"])

    def test_merge_normalizes_legacy_string_types(self):
        cfg = config_bridge.merge_studio_config({
            "retention_height_pct": "60",
            "hybrid": "false",
            "hook_enabled": "0",
            "sub_size": "96.0",
            "max_clips": "10",
            "clip_len": "45.5",
            "cam_pct": "not-a-number",
        })
        self.assertEqual(cfg["retention_height_pct"], 60)
        self.assertIs(cfg["hybrid"], False)
        self.assertIs(cfg["hook_enabled"], False)
        self.assertEqual(cfg["sub_size"], 96)
        self.assertEqual(cfg["max_clips"], 10)
        self.assertEqual(cfg["clip_len"], 45.5)
        self.assertEqual(cfg["cam_pct"], 35)  # нечисловое значение -> дефолт
