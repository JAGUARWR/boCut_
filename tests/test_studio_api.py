"""Юнит-тесты FastAPI + SQLite бэкенда boCut Studio (через TestClient).

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_studio_api -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, processor, runtime, transcriber  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import config_bridge  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestStudioApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.app = studio_app.create_app(db=self.db, job_manager=self.jobs, web_dist=self.tmp / "no_dist")
        self.client = TestClient(self.app, headers={"X-API-Token": self.app.state.api_token})
        self._space_patch = mock.patch.object(studio_app.paths, "check_free_space", return_value=[])
        self._space_patch.start()

    def tearDown(self):
        self._space_patch.stop()
        self._tmp.cleanup()

    def test_health_endpoint(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertIn("ffmpeg_ok", data)
        self.assertIn("js_runtime", data)

    def test_project_and_clips_with_words_json(self):
        vid = self.tmp / "sample.mp4"
        vid.write_bytes(b"0" * 100)
        resp = self.client.post("/api/projects", json={
            "source": str(vid),
            "title": "Демо проект",
            "config": {"mode": "local", "ai_count": 3, "banner_y": 420},
        })
        self.assertEqual(resp.status_code, 200)
        pid = resp.json()["project"]["id"]
        self.jobs.enqueue_project.assert_called_once_with(pid)

        # Эмулируем запись плана клипов с words_json до рендера
        words = [{"word": "Привет", "start": 10.1, "end": 10.5}, {"word": "мир", "start": 10.6, "end": 11.0}]
        self.db.replace_project_clips(pid, [{
            "index_num": 0,
            "title": "Хук #1",
            "start_sec": 10.0,
            "end_sec": 35.0,
            "virality_score": 8.6,
            "words": words,
            "status": "ready",
        }])

        self.jobs.get_logs.return_value = ["[12:00:00] Старт"]
        detail = self.client.get(f"/api/projects/{pid}")
        self.assertEqual(detail.status_code, 200)
        body = detail.json()
        self.assertEqual(body["project"]["title"], "Демо проект")
        self.assertEqual(body["logs"], ["[12:00:00] Старт"])
        self.assertEqual(len(body["clips"]), 1)
        self.assertEqual(body["clips"][0]["words"], words)
        self.assertEqual(body["clips"][0]["virality_score"], 8.6)

        listing = self.client.get("/api/projects").json()["projects"]
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["clip_count"], 1)

    def test_presets_save_and_load(self):
        cfg = config_bridge.default_studio_config()
        cfg["sub_accent"] = "Голубой"
        cfg["banner_y"] = 510
        put_resp = self.client.put("/api/presets", json={"name": "Игровой канал", "config": cfg})
        self.assertEqual(put_resp.status_code, 200)
        presets = self.client.get("/api/presets").json()["presets"]
        user_presets = [p for p in presets if not p.get("builtin")]
        self.assertEqual(len(presets), 4)
        self.assertEqual(len(user_presets), 1)
        self.assertEqual(user_presets[0]["name"], "Игровой канал")
        self.assertEqual(user_presets[0]["config"]["sub_accent"], "Голубой")
        self.assertEqual(user_presets[0]["config"]["banner_y"], 510)

    def test_settings_masks_secrets_and_does_not_overwrite_masked(self):
        env_path = self.tmp / ".env"
        env_path.write_text(
            "DASHSCOPE_API_KEY=sk-secret-9876543210\n"
            "TG_BOT_TOKEN=123456:ABCDEF_SECRET_TOKEN\n"
            "YTDLP_COOKIES_BROWSER=firefox\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {
            "DASHSCOPE_API_KEY": "sk-secret-9876543210",
            "TG_BOT_TOKEN": "123456:ABCDEF_SECRET_TOKEN",
            "YTDLP_COOKIES_BROWSER": "firefox",
        }):
            masked = config_bridge.get_masked_settings(env_path)
            self.assertTrue(masked["DASHSCOPE_API_KEY_SET"])
            self.assertNotIn("9876543210", masked["DASHSCOPE_API_KEY"])
            self.assertIn("••••", masked["DASHSCOPE_API_KEY"])
            self.assertNotIn("ABCDEF_SECRET_TOKEN", masked["TG_BOT_TOKEN"])

            # Сохранение с замаскированными полями не затирает реальные ключи
            config_bridge.save_settings_payload({
                "DASHSCOPE_API_KEY": masked["DASHSCOPE_API_KEY"],
                "TG_BOT_TOKEN": masked["TG_BOT_TOKEN"],
                "YTDLP_COOKIES_BROWSER": "edge",
            }, env_path=env_path)

        raw_text = env_path.read_text(encoding="utf-8")
        self.assertIn("DASHSCOPE_API_KEY=sk-secret-9876543210", raw_text)
        self.assertIn("TG_BOT_TOKEN=123456:ABCDEF_SECRET_TOKEN", raw_text)
        self.assertIn("YTDLP_COOKIES_BROWSER=edge", raw_text)

    def test_wysiwyg_coords_convert_to_job_config_and_ffmpeg_filter(self):
        banner_file = self.tmp / "demo.png"
        banner_file.write_bytes(b"png")
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        studio_cfg = {
            "crop_mode": "split",
            "cam_top": False,
            "cam_pct": 40,
            "webcam_region": [0.1, 0.2, 0.3, 0.3],
            "banner_file": str(banner_file),
            "banner_y": 460,          # 460 - 960 = -500 в center-режиме
            "banner_scale": 75,
            "banner_key_mode": "green",
            "sub_style": "Караоке",
            "sub_size": 88,
            "sub_margin_v": 520,
            "hook_enabled": True,
            "hook_text": "ХУК!",
            "hook_size": 70,
            "hook_color": "#FF5C8A",
            "hook_y": 190,
        }
        job_cfg = config_bridge.build_job_config(str(banner_file), studio_cfg, sysinfo, self.tmp)
        self.assertEqual(job_cfg.banner.position, "center")
        self.assertEqual(job_cfg.banner.offset_y, -500)
        self.assertEqual(job_cfg.banner.scale_pct, 75)
        self.assertEqual(job_cfg.sub_size, 88)
        self.assertEqual(job_cfg.sub_margin_v, 520)
        self.assertTrue(job_cfg.hook_enabled)
        self.assertEqual(job_cfg.hook_y, 190)

        graph = processor.build_filter_complex("split", job_cfg.banner, split=job_cfg.split)
        self.assertIn("overlay=x=(W-w)/2:y=(H-h)/2-500:format=rgb:alpha=straight", graph)
        self.assertIn("scale=810:-2", graph)
        self.assertIn("colorkey=", graph)
        self.assertIn("format=rgba,colorkey=", graph)

    def test_progress_speed_formatting(self):
        msg, frac = downloader._format_dl_status(
            "Скачивание:",
            {
                "downloaded_bytes": 5 * 1024 * 1024,
                "total_bytes": 20 * 1024 * 1024,
                "speed": 2.5 * 1024 * 1024,
                "eta": 6,
            },
        )
        self.assertAlmostEqual(frac, 0.25)
        self.assertIn("25%", msg)
        self.assertIn("2.5 МБ/с", msg)
        self.assertIn("5.0/20.0 МБ", msg)
        self.assertIn("~6 с", msg)

        fake_segs = [
            SimpleNamespace(
                end=30.0,
                words=[SimpleNamespace(start=1.0, end=2.0, word=" Привет")],
            ),
            SimpleNamespace(
                end=60.0,
                words=[SimpleNamespace(start=55.0, end=56.0, word=" мир")],
            ),
        ]
        fake_model = mock.MagicMock()
        fake_model.transcribe.return_value = (fake_segs, SimpleNamespace(duration=120.0, language="ru", language_probability=0.99))

        events: list[tuple[str, float]] = []
        with mock.patch.dict(transcriber._MODELS, {"small": fake_model}, clear=False):
            # Force progress emission even on ultra-fast mocked iteration
            orig_mono = transcriber.time.monotonic
            ticks = iter([0.0, 1.0, 2.0, 3.0, 4.0])
            with mock.patch.object(transcriber.time, "monotonic", side_effect=lambda: next(ticks, orig_mono() + 5.0)):
                words = transcriber.transcribe_words(
                    self.tmp / "audio.wav",
                    model_size="small",
                    duration=120.0,
                    progress=lambda m, f: events.append((m, f)),
                )

        self.assertEqual([w.text for w in words], ["Привет", "мир"])
        speech_msgs = [m for m, _ in events if m.startswith("Речь (")]
        self.assertTrue(speech_msgs, f"Ожидались обновления 'Речь (...)', получено: {events}")
        self.assertIn("×", speech_msgs[0])
        self.assertEqual(events[-1][1], 1.0)

    def test_split_autodetect_flag_and_webcam_frame_endpoint(self):
        import numpy as np

        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        cfg_unlocked = config_bridge.build_job_config(
            "video.mp4", {"crop_mode": "split", "webcam_locked": False}, sysinfo, self.tmp
        )
        self.assertTrue(cfg_unlocked.auto_detect_webcam)

        cfg_locked = config_bridge.build_job_config(
            "video.mp4", {"crop_mode": "split", "webcam_locked": True}, sysinfo, self.tmp
        )
        self.assertFalse(cfg_locked.auto_detect_webcam)

        local_vid = self.tmp / "downloaded.mp4"
        local_vid.write_bytes(b"123")
        proj = self.db.create_project("YT", "https://youtu.be/abc", "video", {"crop_mode": "split"})
        self.db.update_project(proj["id"], source_media_path=str(local_vid))

        fake_frame = np.zeros((180, 320, 3), dtype=np.uint8)
        with (
            mock.patch.object(studio_app, "check_system", return_value=sysinfo),
            mock.patch.object(studio_app.paths, "TEMP_DIR", self.tmp),
            mock.patch.object(studio_app.webcam_detect, "grab_probe_frames", return_value=[fake_frame]) as m_grab,
        ):
            resp = self.client.post(
                "/api/webcam/frame",
                json={"source": "https://youtu.be/abc", "project_id": proj["id"]},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data["frame_url"].startswith("/api/media/probe/"))
            self.assertEqual(data["width"], 320)
            self.assertEqual(data["height"], 180)
            # Должен взять уже скачанный локальный файл проекта вместо ссылки YouTube
            self.assertEqual(m_grab.call_args[0][0], str(local_vid))
            media_resp = self.client.get(data["frame_url"])
            self.assertEqual(media_resp.status_code, 200)

    def test_publish_instagram_reels_and_schedule(self):
        from datetime import datetime, timedelta, timezone

        vid = self.tmp / "clip_ready.mp4"
        vid.write_bytes(b"mp4bytes")
        proj = self.db.create_project("Demo", str(vid), "video", {})
        clips = self.db.replace_project_clips(proj["id"], [{
            "index_num": 0,
            "title": "Жёсткий момент",
            "start_sec": 0.0,
            "end_sec": 25.0,
            "status": "ready",
            "mp4_path": str(vid),
        }])
        clip_id = clips[0]["id"]

        fake_accounts = [
            {"_id": "acc_ig", "platform": "instagram", "username": "poli.nagym", "displayName": "Полина", "isActive": True},
            {"_id": "acc_yt", "platform": "youtube", "username": "jaguar7263", "displayName": "JAGUAR", "isActive": True},
        ]
        future_dt = (datetime.now(timezone.utc) + timedelta(hours=4)).replace(microsecond=0)
        past_dt = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0)

        with (
            mock.patch.object(studio_app.publisher, "instagram_accounts", return_value=[fake_accounts[0]]),
            mock.patch.object(studio_app.publisher, "list_accounts", return_value=fake_accounts),
            mock.patch.object(studio_app.publisher, "publish_clip", return_value={"_id": "post_99"}) as m_pub,
        ):
            acc_resp = self.client.get("/api/publish/accounts")
            self.assertEqual(acc_resp.status_code, 200)
            self.assertEqual(acc_resp.json()["platforms"], ["instagram"])
            self.assertEqual([a["id"] for a in acc_resp.json()["accounts"]], ["acc_ig"])

            bad_resp = self.client.post(f"/api/clips/{clip_id}/publish", json={
                "platforms": ["instagram"],
                "title": "Прошедшее время",
                "caption": "#reels",
                "schedule_at": past_dt.isoformat(),
            })
            self.assertEqual(bad_resp.status_code, 400)

            pub_resp = self.client.post(f"/api/clips/{clip_id}/publish", json={
                "platforms": ["instagram"],
                "account_id": "acc_ig",
                "title": "Reels Title",
                "caption": "Смотреть до конца #reels",
                "schedule_at": future_dt.isoformat(),
            })
            self.assertEqual(pub_resp.status_code, 200)
            body = pub_resp.json()
            self.assertTrue(body["ok"])
            self.assertIsNotNone(body["scheduled_at"])
            self.assertEqual(len(body["clip"]["published"]), 1)
            self.assertEqual(body["clip"]["published"][0]["platforms"], ["instagram"])
            self.assertEqual(body["clip"]["published"][0]["account_id"], "acc_ig")
            self.assertEqual(m_pub.call_args.args[1], ["acc_ig"])
            self.assertIsNotNone(m_pub.call_args.kwargs["schedule_at"])

    def test_clip_count_up_to_100_plus_and_ai_chunking(self):
        from core import ai, splitter

        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        job_cfg = config_bridge.build_job_config("v.mp4", {"ai_count": 100}, sysinfo, self.tmp)
        self.assertEqual(job_cfg.ai_count, 100)
        job_cfg_max = config_bridge.build_job_config("v.mp4", {"ai_count": 250}, sysinfo, self.tmp)
        self.assertEqual(job_cfg_max.ai_count, 200)

        cands = [
            SimpleNamespace(
                start=float(i * 40),
                end=float(i * 40 + 30),
                segment=splitter.Segment(float(i * 40), float(i * 40 + 30)),
                score=1.0 - i * 0.001,
                title=f"Cand {i}",
                text="фрагмент текста",
            )
            for i in range(120)
        ]
        # Заставляем первый батч вернуть всё по индексу 1..40, проверяя чанкинг при >45 кандидатах
        with mock.patch.object(ai, "_chat", side_effect=RuntimeError("mock-fallback")) as m_chat:
            picked = ai.select_highlights(cands, 80, {"api_key": "k", "base_url": ai.DEFAULT_BASE_URL, "model": "m"})
        self.assertGreater(m_chat.call_count, 1)
        self.assertEqual(len(picked), 80)

    @unittest.skipUnless(runtime.find_ffmpeg(), "нужен ffmpeg (на чистом раннере ставится prepare_vendor)")
    def test_youtube_login_logout_and_webcam_auth_required(self):
        from studio import desktop as desktop_mod
        from core import youtube_auth

        with mock.patch("studio.server.app.webcam_detect.grab_probe_frames", side_effect=downloader.YouTubeAuthRequiredError()):
            bad = self.client.post("/api/webcam/frame", json={"source": "https://youtu.be/abc"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json().get("code"), "youtube_auth_required")

        with mock.patch.object(desktop_mod, "launch_youtube_login_process", return_value={"ok": True, "logged_in": True, "cookies_count": 12}):
            ok_resp = self.client.post("/api/youtube/login")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.json()["logged_in"])
        self.assertEqual(ok_resp.json()["cookies_count"], 12)

        with mock.patch.object(desktop_mod, "launch_youtube_login_process", return_value={"ok": False, "logged_in": False, "cookies_count": 0}):
            cancel_resp = self.client.post("/api/youtube/login")
        self.assertEqual(cancel_resp.status_code, 200)
        self.assertFalse(cancel_resp.json()["ok"])
        self.assertFalse(cancel_resp.json()["logged_in"])
        self.assertTrue(cancel_resp.json()["error"])

        with mock.patch.object(youtube_auth, "logout_youtube") as m_logout:
            out_resp = self.client.post("/api/youtube/logout")
        self.assertEqual(out_resp.status_code, 200)
        m_logout.assert_called_once()

    def test_banners_scan_upload_and_open_folder(self):
        from core import paths

        bdir = self.tmp / "banners_writable"
        app_bdir = self.tmp / "app_banners"
        bdir.mkdir()
        app_bdir.mkdir()
        (bdir / "manual_drop.jpg").write_bytes(b"jpgbytes")
        (app_bdir / "builtin.webp").write_bytes(b"webpbytes")

        with (
            mock.patch.object(paths.runtime, "banners_dir", return_value=bdir),
            mock.patch.object(paths.runtime, "app_dir", return_value=self.tmp / "no_app"),
        ):
            # Проверяем динамическое сканирование + frozen-папку app_dir
            with mock.patch.object(paths.runtime, "app_dir", return_value=self.tmp / "app_root"):
                (self.tmp / "app_root" / "assets" / "banners").mkdir(parents=True)
                (self.tmp / "app_root" / "assets" / "banners" / "builtin.webp").write_bytes(b"webpbytes")

                r = self.client.get("/api/banners")
                self.assertEqual(r.status_code, 200)
                names = [b["name"] for b in r.json()["banners"]]
                self.assertEqual(names, ["builtin.webp", "manual_drop.jpg"])

                # Проверка отдачи медиа из secondary/writable папок
                self.assertEqual(self.client.get("/api/media/banner/manual_drop.jpg").status_code, 200)
                self.assertEqual(self.client.get("/api/media/banner/builtin.webp").status_code, 200)

                # Плохое расширение -> 400
                bad_up = self.client.post(
                    "/api/banners/upload",
                    files={"file": ("virus.exe", b"mz", "application/octet-stream")},
                )
                self.assertEqual(bad_up.status_code, 400)

                # Успешная загрузка .mp4 баннера
                with mock.patch.object(studio_app, "_validate_uploaded_content", return_value=None):
                    up = self.client.post(
                        "/api/banners/upload",
                        files={"file": ("promo🔥banner.mp4", b"mp4data", "video/mp4")},
                    )
                self.assertEqual(up.status_code, 200)
                body = up.json()
                self.assertTrue(body["ok"])
                up_name = body["uploaded"]["name"]
                self.assertTrue((bdir / up_name).is_file())
                self.assertIn(up_name, [b["name"] for b in self.client.get("/api/banners").json()["banners"]])

                with mock.patch("core.runtime.os.startfile", create=True) as m_start:
                    open_resp = self.client.post("/api/banners/open-folder")
                    self.assertEqual(open_resp.status_code, 200)
                    expected_bdir = os.path.normpath(str(bdir.resolve()))
                    self.assertEqual(open_resp.json()["opened_path"], expected_bdir)
                    if sys.platform.startswith("win"):
                        m_start.assert_called_once_with(expected_bdir)

    def test_readable_project_names_folders_and_rename(self):
        from core import paths

        long_title = "Супер длинное название стрима про программирование игр 🎮🔥🚀 <test>: финальная версия без обрезки"
        sanitized = paths.build_project_title(
            "https://youtu.be/abc",
            {"uploader": "Evelone192", "title": long_title},
            is_url=True,
        )
        self.assertTrue(sanitized.startswith("Evelone192 — "))
        self.assertLessEqual(len(sanitized), 65)
        for ch in '<>:"/\\|?*🔥🎮🚀':
            self.assertNotIn(ch, sanitized)

        root = self.tmp / "studio_projects"
        d1 = paths.allocate_project_dir("Evelone192 — Стрим", base_root=root)
        d2 = paths.allocate_project_dir("Evelone192 — Стрим", base_root=root)
        d3 = paths.allocate_project_dir("Evelone192 — Стрим", base_root=root)
        self.assertEqual(d1.name, "Evelone192 — Стрим")
        self.assertEqual(d2.name, "Evelone192 — Стрим (2)")
        self.assertEqual(d3.name, "Evelone192 — Стрим (3)")

        with (
            mock.patch.object(paths, "OUTPUT_DIR", self.tmp),
            mock.patch.object(studio_app.downloader, "probe_media_metadata", return_value={
                "uploader": "bratishkinoff",
                "title": "Смотрим смешные клипы! 🔥",
            }),
        ):
            resp1 = self.client.post("/api/projects", json={"source": "https://www.twitch.tv/videos/12345", "config": {}})
            resp2 = self.client.post("/api/projects", json={"source": "https://www.twitch.tv/videos/12345", "config": {}})
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp2.status_code, 200)
        p1 = resp1.json()["project"]
        p2 = resp2.json()["project"]
        self.assertEqual(p1["title"], "bratishkinoff — Смотрим смешные клипы!")
        self.assertEqual(p2["title"], "bratishkinoff — Смотрим смешные клипы! (2)")
        self.assertTrue(Path(p1["output_dir"]).is_dir())
        self.assertIn("bratishkinoff", Path(p1["output_dir"]).name)

        patch_resp = self.client.patch(f"/api/projects/{p1['id']}", json={"title": "Новое имя: стрим?"})
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["project"]["title"], "Новое имя стрим")

    def test_resume_endpoint_and_pipeline_checkpoints(self):
        from core import paths, pipeline, splitter

        vid = self.tmp / "video.mp4"
        vid.write_bytes(b"v" * 2048)
        proj = self.db.create_project("Тест resume", str(vid), "video", {}, output_dir=str(self.tmp / "out"))
        self.db.update_project(proj["id"], status="cancelled", stage="Отменено")

        self.jobs.resume_project.return_value = self.db.get_project(proj["id"])
        res = self.client.post(f"/api/jobs/{proj['id']}/resume", json={"restart": False})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["resumed"])
        self.jobs.resume_project.assert_called_once_with(proj["id"], restart=False)

        # Проверяем реальный skip этапов в core.pipeline.run_job при наличии чекпоинта
        work = self.tmp / "work"
        out = self.tmp / "out"
        work.mkdir()
        out.mkdir()
        tfile = work / "transcript.json"
        tfile.write_text('[{"word":"Привет","start":1.0,"end":1.5},{"word":"мир","start":2.0,"end":2.5}]', encoding="utf-8")
        clip1 = out / "clip_001.mp4"
        clip1.write_bytes(b"x" * 20000)

        checkpoint = {
            "downloaded": True,
            "media_path": str(vid),
            "transcribed": True,
            "transcript_path": str(tfile),
            "segments_ready": True,
            "segments_plan": [
                {"start": 0.0, "end": 5.0, "title": "К1", "score": 9.0},
                {"start": 6.0, "end": 11.0, "title": "К2", "score": 8.0},
            ],
        }
        rendered_cmds = []

        def fake_render_clips(ffmpeg, input_path, segments, out_dir, crop_mode, encoder, **kw):
            self.assertTrue(kw.get("skip_existing"))
            out_files = []
            for idx, _seg in enumerate(segments):
                target = Path(out_dir) / f"clip_{idx + 1:03d}.mp4"
                if kw.get("skip_existing") and target.is_file() and target.stat().st_size > 10000:
                    out_files.append(target)
                    continue
                rendered_cmds.append(idx)
                target.write_bytes(b"r" * 20000)
                out_files.append(target)
            return out_files

        cfg = pipeline.JobConfig(
            src="https://www.youtube.com/watch?v=test123",
            mode="local",
            subs_enabled=False,
            out_dir=out,
            ffmpeg="ffmpeg",
            ffprobe="ffprobe",
        )
        with (
            mock.patch.object(pipeline, "download_video", side_effect=AssertionError("download_video не должен вызываться!")),
            mock.patch.object(pipeline, "transcribe_words", side_effect=AssertionError("transcribe_words не должен вызываться!")),
            mock.patch.object(splitter, "probe_duration", return_value=30.0),
            mock.patch.object(pipeline, "render_clips", side_effect=fake_render_clips),
        ):
            job_res = pipeline.run_job(
                cfg,
                checkpoint=checkpoint,
                work_dir=work,
                skip_existing_clips=True,
            )
        self.assertEqual(rendered_cmds, [1])
        self.assertEqual(len(job_res.paths), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
