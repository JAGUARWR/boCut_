"""Офлайн-тесты v1.7.6: мониторинг стримов, LiveCaptureManager и API захвата эфира."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.studio_client import StudioClient  # noqa: E402
from core import paths  # noqa: E402
from studio.server import live_capture, streamers  # noqa: E402
from studio.server.app import create_app  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402


class _DummyJobs:
    def __init__(self) -> None:
        self.enqueued: list[str] = []
        self._lock = threading.Lock()

    def enqueue_project(self, project_id: str) -> None:
        with self._lock:
            self.enqueued.append(project_id)

    def is_busy(self) -> bool:
        return False

    def get_logs(self, project_id: str) -> list[str]:
        return []


class _FakeStdin:
    def __init__(self, proc: _FakeFFmpeg) -> None:
        self.proc = proc
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.append(bytes(data))
        if data == b"q" and self.proc.exit_on_q:
            self.proc.rc = 0
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeFFmpeg:
    def __init__(self, cmd: list[str], *, exit_on_q: bool = True, write_ts: bool = True) -> None:
        self.cmd = list(cmd)
        self.exit_on_q = exit_on_q
        self.rc: int | None = None
        self.ts_path = Path(cmd[-1])
        if write_ts:
            self.ts_path.parent.mkdir(parents=True, exist_ok=True)
            self.ts_path.write_bytes(b"FAKE_MPEGTS_DATA" * 256)
        self.stdin = _FakeStdin(self)
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.rc

    def terminate(self) -> None:
        self.terminated = True
        self.rc = -15

    def kill(self) -> None:
        self.killed = True
        self.rc = -9

    def wait(self, timeout: float | None = None) -> int | None:
        return self.rc


def _make_remux_runner(created: list[Path] | None = None):
    def _runner(cmd: list[str]):
        ts_path = Path(cmd[cmd.index("-i") + 1])
        out_path = Path(cmd[-1])
        if not ts_path.is_file() or ts_path.stat().st_size <= 0:
            raise RuntimeError("fake remux: missing ts input")
        out_path.write_bytes(b"FAKE_REMUXED_MP4" * 512)
        if created is not None:
            created.append(out_path)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return _runner


class TestV176StreamersMigrationAndApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_env = {
            key: os.environ.get(key)
            for key in ("STORAGE_ROOT", "OUTPUT_DIR", "TEMP_DIR", "MIN_FREE_GB")
        }
        os.environ["STORAGE_ROOT"] = str(self.root / "storage")
        os.environ["OUTPUT_DIR"] = str(self.root / "output")
        os.environ["TEMP_DIR"] = str(self.root / "temp")
        os.environ["MIN_FREE_GB"] = "0"
        paths.configure()
        self.db = StudioDB(self.root / "studio.db")
        self.jobs = _DummyJobs()

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        paths.configure()
        self._tmp.cleanup()

    def _client(self, app) -> TestClient:
        return TestClient(app, headers={"X-API-Token": app.state.api_token})

    def test_db_migration_adds_live_fields_without_losing_streamers(self) -> None:
        db_path = self.root / "legacy_streamers.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE streamers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                platform TEXT NOT NULL,
                channel_id TEXT NOT NULL DEFAULT '',
                last_vod_id TEXT NOT NULL DEFAULT '',
                last_vod_title TEXT NOT NULL DEFAULT '',
                last_vod_url TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT NOT NULL DEFAULT '',
                auto_start INTEGER NOT NULL DEFAULT 0,
                check_interval_min INTEGER NOT NULL DEFAULT 30,
                preset_json TEXT NOT NULL DEFAULT '{}',
                new_vod_found INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO streamers
                (id, name, url, platform, channel_id, last_vod_id, last_vod_title,
                 last_vod_url, last_checked_at, auto_start, check_interval_min,
                 preset_json, new_vod_found, last_error, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 30, ?, 0, '', ?)
            """,
            (
                "legacy1",
                "Старый канал",
                "https://www.twitch.tv/legacy",
                "twitch",
                "",
                "vod_1",
                "Старый VOD",
                "https://www.twitch.tv/videos/1",
                "",
                json.dumps({"ai_count": 7}),
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()
        conn.close()

        migrated = StudioDB(db_path)
        check_conn = sqlite3.connect(str(db_path))
        try:
            cols = {row[1] for row in check_conn.execute("PRAGMA table_info(streamers)").fetchall()}
        finally:
            check_conn.close()
        for col in (
            "is_live",
            "live_title",
            "live_url",
            "live_checked_at",
            "live_capture_minutes",
            "notify_live",
            "auto_capture_live",
            "enabled",
            "live_stream_id",
            "live_started_at",
        ):
            self.assertIn(col, cols)
        st = migrated.get_streamer("legacy1")
        self.assertIsNotNone(st)
        assert st is not None
        self.assertEqual(st["name"], "Старый канал")
        self.assertEqual(st["last_vod_id"], "vod_1")
        self.assertEqual(st["preset"], {"ai_count": 7})
        self.assertFalse(st["is_live"])
        self.assertEqual(st["live_title"], "")
        self.assertEqual(st["live_url"], "")
        self.assertEqual(st["live_checked_at"], "")
        self.assertEqual(st["live_capture_minutes"], 10)
        self.assertTrue(st["notify_live"])
        self.assertFalse(st["auto_capture_live"])
        self.assertTrue(st["enabled"])
        self.assertTrue(st["auto_start"])
        self.assertTrue(st["auto_clip"])

    def test_create_and_patch_streamer_live_settings_and_pause(self) -> None:
        app = create_app(db=self.db, job_manager=self.jobs, web_dist=self.root / "no_dist")
        with self._client(app) as client:
            created = client.post(
                "/api/streamers",
                json={
                    "url": "https://www.twitch.tv/evelone192",
                    "name": "Evelone",
                    "auto_start": False,
                    "check_interval_min": 30,
                    "preset": {"ai_count": 5, "crop_mode": "split"},
                    "live_capture_minutes": 15,
                    "notify_live": True,
                    "auto_capture_live": False,
                },
            )
            self.assertEqual(created.status_code, 200, created.text)
            body = created.json()
            sid = body["streamer"]["id"]
            self.assertEqual(body["streamer"]["live_capture_minutes"], 15)
            self.assertTrue(body["streamer"]["notify_live"])
            self.assertFalse(body["streamer"]["auto_capture_live"])
            self.assertTrue(body["streamer"]["enabled"])

            patched = client.patch(
                f"/api/streamers/{sid}",
                json={
                    "enabled": False,
                    "auto_clip": True,
                    "check_interval_min": 45,
                    "live_capture_minutes": 30,
                    "notify_live": False,
                    "auto_capture_live": True,
                    "preset": {"ai_count": 9, "crop_mode": "webcam_retention"},
                },
            )
            self.assertEqual(patched.status_code, 200, patched.text)
            st = patched.json()["streamer"]
            self.assertFalse(st["enabled"])
            self.assertTrue(st["auto_start"])
            self.assertTrue(st["auto_clip"])
            self.assertEqual(st["check_interval_min"], 45)
            self.assertEqual(st["live_capture_minutes"], 30)
            self.assertFalse(st["notify_live"])
            self.assertTrue(st["auto_capture_live"])
            self.assertEqual(st["preset"]["ai_count"], 9)
            self.assertEqual(st["preset"]["crop_mode"], "webcam_retention")

            bad = client.patch(
                f"/api/streamers/{sid}", json={"live_capture_minutes": 4}
            )
            self.assertEqual(bad.status_code, 400, bad.text)
            bad_create = client.post(
                "/api/streamers",
                json={"url": "https://www.twitch.tv/other", "live_capture_minutes": 90},
            )
            self.assertEqual(bad_create.status_code, 400, bad_create.text)
            missing = client.patch(
                "/api/streamers/nope", json={"enabled": False}
            )
            self.assertEqual(missing.status_code, 404, missing.text)

    def test_check_all_streamers_isolates_live_online_offline_and_errors(self) -> None:
        live_st = self.db.create_streamer(
            name="B_Live", url="https://www.twitch.tv/livechan", platform="twitch",
            notify_live=True,
        )
        offline_st = self.db.create_streamer(
            name="C_Offline", url="https://www.twitch.tv/offlinechan", platform="twitch",
        )
        fail_st = self.db.create_streamer(
            name="A_Fail", url="https://www.twitch.tv/failchan", platform="twitch",
        )
        livefail_st = self.db.create_streamer(
            name="D_LiveFail", url="https://www.twitch.tv/livefailchan", platform="twitch",
        )
        calls: list[list[str]] = []

        def runner(cmd: list[str]) -> subprocess.CompletedProcess:
            calls.append(list(cmd))
            target = cmd[-1]
            is_live_probe = "--dump-single-json" in cmd
            if "failchan" in target and "livefail" not in target:
                raise RuntimeError("channel unavailable")
            if is_live_probe:
                if "livefailchan" in target:
                    return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"live probe timeout")
                if "livechan" in target:
                    payload = {
                        "id": "live-1",
                        "title": "Играем в игру",
                        "is_live": True,
                        "live_status": "is_live",
                        "webpage_url": "https://www.twitch.tv/livechan",
                    }
                else:
                    payload = {"id": "off-1", "title": "Offline", "is_live": False, "live_status": "not_live"}
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps(payload).encode("utf-8"), stderr=b""
                )
            # VOD-запросы (-J)
            if "livefailchan" in target:
                payload = {
                    "entries": [
                        {"id": "vod4", "title": "VOD 4", "live_status": "was_live",
                         "url": "https://www.twitch.tv/videos/4"}
                    ]
                }
            else:
                num = "1" if "livechan" in target else "2"
                payload = {
                    "entries": [
                        {"id": f"vod{num}", "title": f"VOD {num}", "live_status": "was_live",
                         "url": f"https://www.twitch.tv/videos/{num}"}
                    ]
                }
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps(payload).encode("utf-8"), stderr=b""
            )

        notified: list[dict] = []
        results = streamers.check_all_streamers(
            self.db,
            self.jobs,
            subprocess_runner=runner,
            notify_live_cb=notified.append,
        )
        self.assertEqual(len(results), 4)
        by_id = {r["streamer"]["id"]: r for r in results}
        live_res = by_id[live_st["id"]]
        self.assertTrue(live_res["streamer"]["is_live"])
        self.assertEqual(live_res["streamer"]["live_title"], "Играем в игру")
        self.assertEqual(live_res["streamer"]["last_vod_id"], "vod1")
        self.assertEqual(live_res["error"], "")
        self.assertTrue(live_res["is_new"])
        self.assertIsNone(live_res["queued_project"])  # auto_start=False
        self.assertTrue(live_res["streamer"]["new_vod_found"])
        self.assertTrue(live_res["streamer"]["live_checked_at"])

        off_res = by_id[offline_st["id"]]
        self.assertFalse(off_res["streamer"]["is_live"])
        self.assertEqual(off_res["streamer"]["live_title"], "")
        self.assertEqual(off_res["streamer"]["last_vod_id"], "vod2")
        self.assertEqual(off_res["error"], "")

        fail_res = by_id[fail_st["id"]]
        self.assertIn("channel unavailable", fail_res["error"])
        self.assertIn("channel unavailable", fail_res["streamer"]["last_error"])
        self.assertTrue(fail_res["streamer"]["last_checked_at"])

        # Ошибка live-проверки не мешает VOD-проверке.
        lf_res = by_id[livefail_st["id"]]
        self.assertIsNotNone(lf_res["latest_vod"])
        self.assertEqual(lf_res["streamer"]["last_vod_id"], "vod4")
        self.assertIn("live probe timeout", lf_res["streamer"]["last_error"])
        self.assertFalse(lf_res["streamer"]["is_live"])

        self.assertEqual(len(notified), 1)
        self.assertEqual(notified[0]["name"], "B_Live")

        # Повторная проверка того же эфира не вызывает повторное уведомление/автозахват.
        auto_starts: list[dict] = []

        class _FakeLiveCapture:
            def start_capture(self, **kwargs):
                auto_starts.append(kwargs)
                return {"capture_id": "auto1", "status": "starting"}

        self.db.update_streamer(live_st["id"], auto_capture_live=True)
        res_live_2 = streamers.check_streamer(
            self.db, self.jobs, live_st["id"], subprocess_runner=runner, live_capture=_FakeLiveCapture()
        )
        self.assertEqual(len(auto_starts), 0)
        self.assertFalse(res_live_2["is_new"])
        self.db.update_streamer(live_st["id"], is_live=False, live_stream_id="")
        notified.clear()
        res_live_3 = streamers.check_streamer(
            self.db, self.jobs, live_st["id"], subprocess_runner=runner,
            live_capture=_FakeLiveCapture(), notify_live_cb=notified.append,
        )
        self.assertEqual(len(auto_starts), 1)
        self.assertEqual(auto_starts[0]["streamer_id"], live_st["id"])
        self.assertIsNotNone(res_live_3["live_capture"])


class TestV176LiveCapture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_env = {
            key: os.environ.get(key)
            for key in ("STORAGE_ROOT", "OUTPUT_DIR", "TEMP_DIR", "MIN_FREE_GB")
        }
        os.environ["STORAGE_ROOT"] = str(self.root / "storage")
        os.environ["OUTPUT_DIR"] = str(self.root / "output")
        os.environ["TEMP_DIR"] = str(self.root / "temp")
        os.environ["MIN_FREE_GB"] = "0"
        paths.configure()
        self.db = StudioDB(self.root / "studio.db")
        self.jobs = _DummyJobs()
        self.processes: list[_FakeFFmpeg] = []
        self.ytdlp_cmds: list[list[str]] = []
        self.remux_cmds: list[list[str]] = []

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        paths.configure()
        self._tmp.cleanup()

    def _make_manager(
        self,
        *,
        clock=None,
        process_factory=None,
        ytdlp_fail: bool = False,
        min_record_sec: float | None = None,
    ) -> live_capture.LiveCaptureManager:
        def _ytdlp_runner(cmd: list[str]):
            self.ytdlp_cmds.append(list(cmd))
            if ytdlp_fail:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="extractor failed")
            return subprocess.CompletedProcess(
                cmd, 0, stdout="https://cdn.example.test/live.m3u8?token=abc\n", stderr=""
            )

        def _factory(cmd: list[str]):
            if process_factory is not None:
                proc = process_factory(cmd)
            else:
                proc = _FakeFFmpeg(cmd)
            self.processes.append(proc)
            return proc

        def _remux_runner(cmd: list[str]):
            self.remux_cmds.append(list(cmd))
            return _make_remux_runner()(cmd)

        return live_capture.LiveCaptureManager(
            self.db,
            self.jobs,
            temp_dir=self.root / "live_captures",
            ytdlp_runner=_ytdlp_runner,
            process_factory=_factory,
            remux_runner=_remux_runner,
            check_space=lambda: [],
            clock=clock,
            poll_interval=0.01,
            stop_grace_sec=0.05,
            min_record_sec=min_record_sec,
        )

    def _make_app(self, manager: live_capture.LiveCaptureManager):
        app = create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.root / "no_dist",
            api_token="tok-v176",
            live_capture_manager=manager,
        )
        return app, TestClient(app, headers={"X-API-Token": "tok-v176"})

    def _wait_capture(self, manager_or_client, capture_id: str, pred, timeout: float = 6.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            if hasattr(manager_or_client, "get_capture"):
                last = manager_or_client.get_capture(capture_id)
            else:
                resp = manager_or_client.get("/api/live-capture")
                if resp.status_code == 200:
                    last = next(
                        (c for c in resp.json().get("captures", []) if c["capture_id"] == capture_id),
                        None,
                    )
            if last is not None and pred(last):
                return last
            time.sleep(0.02)
        self.fail(f"Захват {capture_id} не достиг состояния за {timeout} с: {last}")

    def test_live_capture_manager_timer_full_cycle_remux_and_enqueue(self) -> None:
        ticks = [0.0]

        def fake_clock() -> float:
            ticks[0] += 5.0
            return ticks[0]

        manager = self._make_manager(clock=fake_clock)
        snap = manager.start_capture(
            "https://www.twitch.tv/livechan",
            duration_minutes=1,
            streamer_id="s1",
            streamer_name="Стример",
            live_title="Турнир",
            config={"ai_count": 3, "crop_mode": "split"},
        )
        cid = snap["capture_id"]
        final = self._wait_capture(manager, cid, lambda c: c["status"] in ("queued", "done"))

        self.assertEqual(final["status"], "queued")
        self.assertTrue(final["project_id"])
        self.assertEqual(final["error"], "")
        self.assertGreater(final["bytes_written"], 0)
        self.assertEqual(len(self.jobs.enqueued), 1)
        self.assertEqual(self.jobs.enqueued[0], final["project_id"])

        project = self.db.get_project(final["project_id"])
        self.assertIsNotNone(project)
        assert project is not None
        self.assertTrue(project["title"].startswith("[LIVE] Стример — Турнир"))
        self.assertEqual(project["source_mode"], "video")
        self.assertEqual(project["config"]["ai_count"], 3)
        mp4_path = Path(project["source_url_or_path"])
        self.assertTrue(mp4_path.is_file())
        self.assertEqual(mp4_path.suffix, ".mp4")
        self.assertEqual(mp4_path, self.root / "live_captures" / f"{cid}.mp4")
        self.assertFalse((self.root / "live_captures" / f"{cid}.ts").exists())

        # Команды yt-dlp -g и FFmpeg: прямой поток -> .ts с -c copy и лимитом -t.
        self.assertEqual(len(self.ytdlp_cmds), 1)
        ytdlp_cmd = self.ytdlp_cmds[0]
        self.assertIn("-g", ytdlp_cmd)
        self.assertIn("--no-playlist", ytdlp_cmd)
        self.assertIn("best[height<=1080]/best", ytdlp_cmd)
        self.assertEqual(ytdlp_cmd[-1], "https://www.twitch.tv/livechan")
        self.assertEqual(len(self.processes), 1)
        ff_cmd = self.processes[0].cmd
        self.assertIn("-i", ff_cmd)
        self.assertEqual(ff_cmd[ff_cmd.index("-i") + 1], "https://cdn.example.test/live.m3u8?token=abc")
        self.assertIn("-c", ff_cmd)
        self.assertEqual(ff_cmd[ff_cmd.index("-c") + 1], "copy")
        self.assertIn("-t", ff_cmd)
        self.assertEqual(ff_cmd[ff_cmd.index("-t") + 1], "60")
        self.assertTrue(ff_cmd[-1].endswith(f"{cid}.ts"))
        self.assertEqual(len(self.remux_cmds), 1)
        self.assertIn("+faststart", self.remux_cmds[0])

    def test_stop_and_clip_early_finishes_remuxes_and_queues_project(self) -> None:
        now = [1000.0]
        manager = self._make_manager(clock=lambda: now[0])
        app, client = self._make_app(manager)
        st = self.db.create_streamer(
            name="LiveOne",
            url="https://www.twitch.tv/liveone",
            platform="twitch",
            is_live=True,
            live_title="Сейчас в эфире",
            live_url="https://www.twitch.tv/liveone",
            preset={"ai_count": 4, "crop_mode": "center"},
            live_capture_minutes=10,
        )
        started = client.post(
            f"/api/streamers/{st['id']}/live-capture/start",
            json={"duration_minutes": 10},
        )
        self.assertEqual(started.status_code, 200, started.text)
        cid = started.json()["capture_id"]
        rec = self._wait_capture(client, cid, lambda c: c["status"] == "recording")
        self.assertTrue(rec["active"])
        self.assertEqual(rec["target_sec"], 600.0)
        # Сдвигаем часы: записано уже более 10 секунд, но меньше таймера.
        now[0] += 15.0
        stopped = client.post(f"/api/live-capture/{cid}/stop")
        self.assertEqual(stopped.status_code, 200, stopped.text)
        final = stopped.json()["capture"]
        self.assertEqual(final["status"], "queued", final)
        self.assertTrue(final["project_id"])
        self.assertFalse(final["active"])
        self.assertTrue(self.processes[0].stdin.written)
        self.assertEqual(self.processes[0].stdin.written[0], b"q")
        self.assertEqual(len(self.jobs.enqueued), 1)
        project = self.db.get_project(final["project_id"])
        self.assertIsNotNone(project)
        assert project is not None
        self.assertTrue(project["title"].startswith("[LIVE] LiveOne — Сейчас в эфире"))
        self.assertEqual(project["config"]["ai_count"], 4)
        self.assertEqual(project["config"]["crop_mode"], "center")
        mp4 = Path(project["source_url_or_path"])
        self.assertTrue(mp4.is_file())
        self.assertFalse((self.root / "live_captures" / f"{cid}.ts").exists())

    def test_cancel_stops_ffmpeg_cleans_files_and_creates_no_project(self) -> None:
        manager = self._make_manager()
        app, client = self._make_app(manager)
        st = self.db.create_streamer(
            name="CancelMe",
            url="https://www.twitch.tv/cancelme",
            platform="twitch",
            is_live=True,
            live_url="https://www.twitch.tv/cancelme",
        )
        started = client.post(
            f"/api/streamers/{st['id']}/live-capture/start",
            json={"duration_minutes": 10},
        )
        self.assertEqual(started.status_code, 200, started.text)
        cid = started.json()["capture_id"]
        self._wait_capture(client, cid, lambda c: c["status"] == "recording")
        projects_before = len(self.db.list_projects())
        cancelled = client.post(f"/api/live-capture/{cid}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        snap = cancelled.json()["capture"]
        self.assertEqual(snap["status"], "cancelled", snap)
        self.assertEqual(snap["project_id"], "")
        self.assertFalse(snap["active"])
        self.assertTrue(
            self.processes[0].terminated or self.processes[0].killed,
            "FFmpeg-процесс должен быть остановлен при отмене",
        )
        self.assertEqual(len(self.db.list_projects()), projects_before)
        self.assertEqual(len(self.jobs.enqueued), 0)
        self.assertFalse((self.root / "live_captures" / f"{cid}.ts").exists())
        self.assertFalse((self.root / "live_captures" / f"{cid}.mp4").exists())

    def test_duplicate_capture_409_busy_flag_and_shutdown(self) -> None:
        manager = self._make_manager()
        app, client = self._make_app(manager)
        st = self.db.create_streamer(
            name="BusyStreamer",
            url="https://www.twitch.tv/busystreamer",
            platform="twitch",
            is_live=True,
            live_url="https://www.twitch.tv/busystreamer",
        )
        first = client.post(
            f"/api/streamers/{st['id']}/live-capture/start",
            json={"duration_minutes": 10},
        )
        self.assertEqual(first.status_code, 200, first.text)
        cid = first.json()["capture_id"]
        self._wait_capture(client, cid, lambda c: c["status"] == "recording")

        dup = client.post(
            f"/api/streamers/{st['id']}/live-capture/start",
            json={"duration_minutes": 5},
        )
        self.assertEqual(dup.status_code, 409, dup.text)

        # Захват по произвольной live-ссылке тоже ограничен и виден в списке.
        arbitrary = client.post(
            "/api/live-capture/start",
            json={
                "url": "https://www.twitch.tv/otherlive",
                "duration_minutes": 10,
                "config": {"ai_count": 2},
                "live_title": "Чужой эфир",
                "streamer_name": "Любой",
            },
        )
        self.assertEqual(arbitrary.status_code, 200, arbitrary.text)
        cid2 = arbitrary.json()["capture_id"]
        self._wait_capture(client, cid2, lambda c: c["status"] == "recording")
        listed = client.get("/api/live-capture")
        self.assertEqual(listed.status_code, 200, listed.text)
        body = listed.json()
        self.assertEqual(len(body["active"]), 2)
        self.assertTrue(all(c["target_sec"] == 600.0 for c in body["active"]))
        self.assertTrue(app.state.jobs_busy(), "_jobs_busy должен учитывать активный захват")
        self.assertTrue(manager.has_active())

        # Отменяем оба и проверяем, что shutdown корректно останавливает захват.
        client.post(f"/api/live-capture/{cid2}/cancel")
        app.state.shutdown_services()
        self.assertFalse(manager.has_active())
        snap = manager.get_capture(cid)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap["status"], "cancelled")
        self.assertEqual(len(self.jobs.enqueued), 0)
        self.assertFalse((self.root / "live_captures" / f"{cid}.ts").exists())
        self.assertFalse((self.root / "live_captures" / f"{cid}.mp4").exists())

    def test_capture_errors_too_short_and_limit_are_reported(self) -> None:
        # Ошибка yt-dlp -g переводит захват в status=error с понятным текстом.
        manager = self._make_manager(ytdlp_fail=True)
        snap = manager.start_capture("https://www.twitch.tv/fail", duration_minutes=1)
        final = self._wait_capture(manager, snap["capture_id"], lambda c: not c["active"])
        self.assertEqual(final["status"], "error")
        self.assertIn("yt-dlp", final["error"].lower())
        self.assertEqual(len(self.jobs.enqueued), 0)

        # Досрочный стоп при записи < 10 сек не создаёт проект.
        now = [500.0]
        manager2 = self._make_manager(clock=lambda: now[0])
        snap2 = manager2.start_capture(
            "https://www.twitch.tv/short", duration_minutes=10, streamer_id="short1"
        )
        cid = snap2["capture_id"]
        self._wait_capture(manager2, cid, lambda c: c["status"] == "recording")
        now[0] += 2.0
        res = manager2.stop_and_clip(cid)
        self.assertEqual(res["status"], "error", res)
        self.assertIn("мало", res["error"].lower())
        self.assertEqual(len(self.jobs.enqueued), 0)
        self.assertFalse((self.root / "live_captures" / f"{cid}.mp4").exists())

        # Лимит одновременных захватов (2) возвращает 409.
        manager3 = self._make_manager()
        a = manager3.start_capture("https://www.twitch.tv/a", duration_minutes=10, streamer_id="a")
        b = manager3.start_capture("https://www.twitch.tv/b", duration_minutes=10, streamer_id="b")
        self._wait_capture(manager3, a["capture_id"], lambda c: c["status"] == "recording")
        self._wait_capture(manager3, b["capture_id"], lambda c: c["status"] == "recording")
        with self.assertRaises(live_capture.LiveCaptureLimitError):
            manager3.start_capture("https://www.twitch.tv/c", duration_minutes=10, streamer_id="c")
        manager3.stop_all(timeout=3.0)


class TestV176BotStudioClient(unittest.TestCase):
    def test_studio_client_streamers_and_live_capture_helpers(self) -> None:
        seen: list[tuple[str, str, dict | None]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = None
            if request.content:
                try:
                    body = json.loads(request.content.decode("utf-8"))
                except ValueError:
                    body = None
            seen.append((request.method, request.url.path, body))
            if request.url.path == "/api/streamers":
                return httpx.Response(200, json={"streamers": [{"id": "s1", "name": "Live"}]})
            if request.url.path == "/api/streamers/s1/live-capture/start":
                return httpx.Response(200, json={"ok": True, "capture": {"capture_id": "cap1"}})
            if request.url.path == "/api/live-capture":
                return httpx.Response(200, json={"captures": [{"capture_id": "cap1"}]})
            return httpx.Response(404, json={"detail": "not found"})

        client = StudioClient(
            base_url="http://127.0.0.1:8765",
            token="tok",
            transport=httpx.MockTransport(handler),
        )

        async def scenario():
            st = await client.list_streamers()
            cap = await client.start_live_capture("s1", 15)
            caps = await client.list_live_captures()
            return st, cap, caps

        streamers_list, started, captures_list = asyncio.run(scenario())
        self.assertEqual(streamers_list[0]["name"], "Live")
        self.assertEqual(started["capture"]["capture_id"], "cap1")
        self.assertEqual(captures_list[0]["capture_id"], "cap1")
        self.assertIn(("POST", "/api/streamers/s1/live-capture/start", {"duration_minutes": 15}), seen)
        self.assertIn(("GET", "/api/live-capture", None), seen)


if __name__ == "__main__":
    unittest.main()
