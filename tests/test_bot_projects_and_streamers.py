"""Юнит-тесты для экспорта проектов в Telegram-бота («📂 Мои проекты») и трекера стримеров."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from bot import handlers as bot_handlers
from bot import keyboards as kb
from core import paths
from studio.server import streamers
from studio.server.app import create_app
from studio.server.db import StudioDB
from studio.server.tg_export import TgExporter


class _DummyJobs:
    """Лёгкая заглушка очереди проектов без запуска реального пайплайна."""

    def __init__(self) -> None:
        self.enqueued: list[str] = []
        self.lock = threading.Lock()

    def enqueue_project(self, project_id: str) -> None:
        with self.lock:
            self.enqueued.append(project_id)

    def get_logs(self, project_id: str) -> list[str]:
        return []


class TestBotProjectsAndStreamers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_storage = os.environ.get("STORAGE_ROOT")
        self.orig_output = os.environ.get("OUTPUT_DIR")
        self.orig_min_free = os.environ.get("MIN_FREE_GB")
        os.environ["STORAGE_ROOT"] = str(self.root / "storage")
        os.environ["OUTPUT_DIR"] = str(self.root / "output")
        # Тест проверяет логику очереди, а не свободное место: порог обнуляем,
        # чтобы результат не зависел от заполненности системного диска.
        os.environ["MIN_FREE_GB"] = "0"
        paths.configure()
        self.db = StudioDB(self.root / "studio.db")

    def tearDown(self) -> None:
        if self.orig_storage is None:
            os.environ.pop("STORAGE_ROOT", None)
        else:
            os.environ["STORAGE_ROOT"] = self.orig_storage
        if self.orig_output is None:
            os.environ.pop("OUTPUT_DIR", None)
        else:
            os.environ["OUTPUT_DIR"] = self.orig_output
        if self.orig_min_free is None:
            os.environ.pop("MIN_FREE_GB", None)
        else:
            os.environ["MIN_FREE_GB"] = self.orig_min_free
        paths.configure()
        self.tmp.cleanup()

    def _make_ready_project(self, title: str = "Evelone — Лучшие моменты") -> tuple[dict, list[dict]]:
        proj = self.db.create_project(
            title=title,
            source_url_or_path="https://twitch.tv/videos/999",
            source_mode="stream",
            config={"ai_count": 2},
            output_dir=str(self.root / "out_proj"),
        )
        clips_dir = self.root / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        c1 = clips_dir / "clip_1.mp4"
        c2 = clips_dir / "clip_2.mp4"
        c1.write_bytes(b"FAKE_MP4_DATA_1" * 16)
        c2.write_bytes(b"FAKE_MP4_DATA_2" * 16)
        clips = self.db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Первый хайлайт",
                    "start_sec": 0.0,
                    "end_sec": 15.0,
                    "duration_sec": 15.0,
                    "status": "ready",
                    "mp4_path": str(c1),
                },
                {
                    "index_num": 1,
                    "title": "Второй хайлайт",
                    "start_sec": 20.0,
                    "end_sec": 35.0,
                    "duration_sec": 15.0,
                    "status": "ready",
                    "mp4_path": str(c2),
                },
            ],
        )
        return proj, clips

    def test_tg_export_saves_file_ids_and_header(self) -> None:
        proj, clips = self._make_ready_project()
        calls: list[tuple[str, str]] = []
        counter = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            method = request.url.path.rsplit("/", 1)[-1]
            body_preview = ""
            if method == "sendMessage":
                raw = request.content.decode("utf-8", errors="ignore")
                body_preview = raw
                calls.append(("sendMessage", raw))
                return httpx.Response(200, json={"ok": True, "result": {"message_id": 100}})
            if method == "sendDocument":
                raw = request.content.decode("utf-8", errors="ignore")
                counter["n"] += 1
                fid = f"BAACAgIAA_mock_{counter['n']}"
                calls.append(("sendDocument", raw))
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "result": {"message_id": 100 + counter["n"], "document": {"file_id": fid}},
                    },
                )
            return httpx.Response(404, json={"ok": False})

        transport = httpx.MockTransport(handler)
        exporter = TgExporter(
            self.db,
            client_factory=lambda: httpx.Client(transport=transport),
        )

        with patch.dict(os.environ, {"TG_BOT_TOKEN": "123:ABC", "TG_ALLOWED_USER_IDS": "777888"}):
            job = exporter.start_export(
                project_id=proj["id"],
                project_name="Стрим века",
                clip_ids=[c["id"] for c in clips],
                hashtags_template="#clips #twitch",
            )

        deadline = time.time() + 5.0
        while time.time() < deadline:
            st = exporter.get_status(job["job_id"])
            if st and st["status"] != "running":
                job = st
                break
            time.sleep(0.05)

        self.assertEqual(job["status"], "done")
        self.assertEqual(job["done"], 2)
        self.assertTrue(job["tag"].startswith("#проект_"))

        # Заголовок отправлен первым сообщением с #проект_<id>
        self.assertEqual(calls[0][0], "sendMessage")
        self.assertIn("Стрим века", httpx.QueryParams(calls[0][1]).get("text", ""))
        self.assertIn(job["tag"], httpx.QueryParams(calls[0][1]).get("text", ""))
        self.assertEqual(calls[1][0], "sendDocument")
        self.assertEqual(calls[2][0], "sendDocument")
        for _method, raw_doc in calls[1:3]:
            self.assertIn('name="disable_content_type_detection"', raw_doc)
            self.assertIn("true", raw_doc)
            self.assertIn('name="document"', raw_doc)
            self.assertNotIn('name="video"', raw_doc)
            self.assertIn('filename="clip_', raw_doc)

        tg_projs, total = self.db.list_tg_projects()
        self.assertEqual(total, 1)
        self.assertEqual(tg_projs[0]["name"], "Стрим века")
        self.assertEqual(tg_projs[0]["clip_count"], 2)

        saved_clips = self.db.list_tg_project_clips(tg_projs[0]["id"])
        self.assertEqual([c["file_id"] for c in saved_clips], ["BAACAgIAA_mock_1", "BAACAgIAA_mock_2"])

    def test_bot_menu_resend_by_file_id_and_delete(self) -> None:
        tg_proj = self.db.create_tg_project("proj_1", "Мои хайлайты", chat_id="555")
        self.db.add_tg_project_clip(
            tg_proj["id"], "clip_1", "Момент 1", "Описание 1\n#проект_1", "FID_ALPHA", "", 0
        )
        self.db.add_tg_project_clip(
            tg_proj["id"], "clip_2", "Момент 2", "Описание 2\n#проект_1", "FID_BETA", "", 1
        )

        # Проверяем клавиатуры
        menu = kb.main_menu_keyboard()
        self.assertEqual(menu.keyboard[0][0].text, "📂 Мои проекты")
        projs, total = self.db.list_tg_projects()
        self.assertEqual(total, 1)
        ikb = kb.projects_list_keyboard(projs, 0, 1)
        self.assertIn("Мои хайлайты", ikb.inline_keyboard[0][0].text)

        # Мокаем вызов Telegram-бота: клик по проекту пересылает оба клипа по file_id
        msg = SimpleNamespace(
            answer=AsyncMock(),
            answer_document=AsyncMock(),
            edit_text=AsyncMock(),
        )
        cb = SimpleNamespace(
            data=f"pj:{tg_proj['id']}:0",
            answer=AsyncMock(),
            message=msg,
        )

        with patch.object(bot_handlers, "_projects_db", return_value=self.db):
            handled = asyncio.run(bot_handlers._project_callback(cb, ["pj", str(tg_proj["id"]), "0"]))
            self.assertTrue(handled)
            self.assertEqual(msg.answer_document.await_count, 2)
            sent_fids = [kw.kwargs["document"] for kw in msg.answer_document.await_args_list]
            self.assertEqual(sent_fids, ["FID_ALPHA", "FID_BETA"])

            # Удаление проекта из каталога
            del_cb = SimpleNamespace(
                data=f"pdel:{tg_proj['id']}:0",
                answer=AsyncMock(),
                message=msg,
            )
            handled_del = asyncio.run(
                bot_handlers._project_callback(del_cb, ["pdel", str(tg_proj["id"]), "0"])
            )
            self.assertTrue(handled_del)

        _, total_after = self.db.list_tg_projects()
        self.assertEqual(total_after, 0)

    def test_youtube_rss_and_non_duplicate_auto_queue(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns="http://www.w3.org/2005/Atom">
          <title>TestStreamer</title>
          <entry>
            <yt:videoId>short1</yt:videoId>
            <title>Шортс пропускаем</title>
            <link rel="alternate" href="https://www.youtube.com/shorts/short1"/>
          </entry>
          <entry>
            <yt:videoId>vod_101</yt:videoId>
            <title>Большой стрим 5 часов</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=vod_101"/>
            <published>2026-12-04T12:00:00+00:00</published>
          </entry>
        </feed>
        """

        def yt_handler(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if "youtube.com/@teststreamer" in u:
                return httpx.Response(
                    200,
                    text='<meta itemprop="channelId" content="UC_TEST_1234567890"><meta property="og:title" content="TestStreamer">',
                )
            if "feeds/videos.xml" in u:
                return httpx.Response(200, text=rss_xml)
            return httpx.Response(404)

        client_factory = lambda: httpx.Client(transport=httpx.MockTransport(yt_handler))
        st = streamers.create_streamer_entry(
            self.db,
            url="https://www.youtube.com/@teststreamer",
            auto_start=True,
            check_interval_min=15,
            preset={"crop_mode": "split", "ai_count": 7, "retention_preset": "ring_escape"},
            client_factory=client_factory,
        )
        self.assertEqual(st["platform"], "youtube")
        self.assertEqual(st["channel_id"], "UC_TEST_1234567890")
        self.assertEqual(st["name"], "TestStreamer")

        jobs = _DummyJobs()
        # 1-я проверка: находит vod_101 и ставит в очередь
        res1 = streamers.check_streamer(
            self.db, jobs, st["id"], client_factory=client_factory
        )
        self.assertTrue(res1["is_new"])
        self.assertIsNotNone(res1["queued_project"])
        self.assertEqual(len(jobs.enqueued), 1)
        self.assertEqual(res1["streamer"]["last_vod_id"], "vod_101")

        # 2-я проверка с тем же RSS: НЕ должна повторно запускать старый стрим
        res2 = streamers.check_streamer(
            self.db, jobs, st["id"], client_factory=client_factory
        )
        self.assertFalse(res2["is_new"])
        self.assertIsNone(res2["queued_project"])
        self.assertEqual(len(jobs.enqueued), 1)

    def test_twitch_skips_live_and_queues_sequentially(self) -> None:
        st = streamers.create_streamer_entry(
            self.db,
            url="https://www.twitch.tv/evelone192",
            auto_start=False,
        )
        self.assertEqual(st["platform"], "twitch")
        self.assertEqual(st["name"], "evelone192")

        fake_json = json.dumps({
            "uploader": "evelone192",
            "entries": [
                {"id": "live999", "title": "Сейчас онлайн", "is_live": True, "url": "https://www.twitch.tv/evelone192"},
                {"id": "v222333", "title": "Запись вчерашнего стрима", "live_status": "was_live", "url": "https://www.twitch.tv/videos/222333"},
            ],
        })

        def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(cmd, 0, stdout=fake_json, stderr="")

        latest = streamers.fetch_twitch_latest_vod(st["url"], subprocess_runner=fake_runner)
        self.assertIsNotNone(latest)
        self.assertEqual(latest["vod_id"], "v222333")
        self.assertEqual(latest["title"], "Запись вчерашнего стрима")

        # При auto_start=False выставляет new_vod_found=True, не запуская нарезку автоматически
        jobs = _DummyJobs()
        res = streamers.check_streamer(self.db, jobs, st["id"], subprocess_runner=fake_runner)
        self.assertTrue(res["is_new"])
        self.assertIsNone(res["queued_project"])
        self.assertTrue(res["streamer"]["new_vod_found"])
        self.assertEqual(len(jobs.enqueued), 0)

        # Ручной запуск «▶ Нарезать новый» ставит в очередь и сбрасывает флаг
        queued = streamers.enqueue_streamer_vod(self.db, jobs, res["streamer"])
        self.assertIn(queued["id"], jobs.enqueued)
        after = self.db.get_streamer(st["id"])
        self.assertFalse(after["new_vod_found"])

    def test_studio_api_streamers_and_export_endpoints(self) -> None:
        jobs = _DummyJobs()
        app = create_app(db=self.db, job_manager=jobs)
        with TestClient(app, headers={"X-API-Token": app.state.api_token}) as client:
            r_list = client.get("/api/streamers")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(r_list.json()["streamers"], [])

            r_add = client.post(
                "/api/streamers",
                json={
                    "url": "https://www.youtube.com/channel/UC9876543210ABC",
                    "name": "Channel One",
                    "auto_start": True,
                    "check_interval_min": 30,
                    "preset": {"ai_count": 5, "crop_mode": "split"},
                },
            )
            self.assertEqual(r_add.status_code, 200)
            sid = r_add.json()["streamer"]["id"]

            r_patch = client.patch(f"/api/streamers/{sid}", json={"auto_start": False, "check_interval_min": 60})
            self.assertEqual(r_patch.status_code, 200)
            self.assertFalse(r_patch.json()["streamer"]["auto_start"])
            self.assertEqual(r_patch.json()["streamer"]["check_interval_min"], 60)

            r_del = client.delete(f"/api/streamers/{sid}")
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["streamers"], [])


if __name__ == "__main__":
    unittest.main()
