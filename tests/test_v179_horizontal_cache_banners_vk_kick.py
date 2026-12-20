"""Офлайн-тесты v1.7.9: кэш 16:9, баннеры в горизонтальной нарезке, VK Video и Kick."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core import horizontal_cutter as cutter
from core import paths
from studio.server.app import create_app
from studio.server.db import StudioDB

PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
         "width": 1920, "height": 1080},
        {"codec_type": "audio", "codec_name": "aac"},
    ],
    "format": {"duration": "2.0", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
}
URL = "https://www.twitch.tv/videos/7770001?utm_source=test&t=12"


class TestHorizontalPersistentCache(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.projects = self.root / "projects"
        self.cache_dir = self.root / "horizontal_cache"
        self.enterContext(patch.object(paths, "projects_root_dir", return_value=self.projects))
        self.enterContext(patch.object(paths, "horizontal_cache_dir", return_value=self.cache_dir))
        self.enterContext(patch.object(cutter.Operation, "probe", return_value=json.loads(json.dumps(PROBE))))
        self.enterContext(patch.object(cutter, "_ffmpeg", return_value="ffmpeg"))
        self.download = self.enterContext(patch.object(cutter.downloader, "download_video"))
        self.download.side_effect = self._fake_download
        self.download_calls = 0
        self._start_app()

    def _fake_download(self, url, work, binary, **kwargs):
        self.download_calls += 1
        dest = Path(work) / "vod.mp4"
        dest.write_bytes(b"V" * 24000)
        return dest

    def _start_app(self):
        self.app = create_app(
            db=StudioDB(self.root / "studio.db"),
            job_manager=Mock(is_busy=lambda: False),
            web_dist=self.root, api_token="cache-test",
        )
        self.manager = self.app.state.horizontal
        self.client = TestClient(self.app, headers={"X-API-Token": "cache-test"})

    def _shutdown(self):
        self.client.close()
        self.app.state.shutdown_services()

    def tearDown(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass
        try:
            self.manager.shutdown()
        except Exception:
            pass

    def _wait(self, client, job_id, status="done"):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = client.get(f"/api/horizontal/jobs/{job_id}").json()
            job = state.get("job") or {}
            if job.get("status") not in ("running", "cancelling"):
                self.assertEqual(job.get("status"), status, state)
                return state
            time.sleep(0.02)
        self.fail("horizontal job timeout")

    def _entry(self, cache_id):
        index = self.cache_dir / "cache_index.json"
        self.assertTrue(index.is_file())
        data = json.loads(index.read_text(encoding="utf-8"))
        return next(item for item in data if item["cache_id"] == cache_id)

    def test_cache_persists_reopens_instantly_draft_select_and_delete_conflict(self):
        started = self.client.post("/api/horizontal/source", json={"source": URL})
        self.assertEqual(started.status_code, 202, started.text)
        state = self._wait(self.client, started.json()["job"]["job_id"])
        source = state["source"]
        self.assertFalse(source["cached"])
        self.assertTrue(source["cache_id"])
        self.assertEqual(self.download_calls, 1)

        entry = self._entry(source["cache_id"])
        for key in (
            "cache_key", "source_url", "title", "video_path", "preview_path", "duration",
            "has_audio", "video_copy_ok", "size_bytes", "created_at", "last_used_at", "segments",
        ):
            self.assertIn(key, entry)
        self.assertNotIn("utm_source", entry["cache_key"])
        self.assertTrue(Path(entry["video_path"]).is_file())
        self.assertTrue(Path(entry["preview_path"]).is_file())
        self.assertEqual(entry["size_bytes"], 24000)
        self.assertEqual(entry["duration"], 2.0)
        self.assertTrue(entry["has_audio"])

        draft = {"segments": [
            {"start": 0.1, "end": 0.6, "title": "Первый"},
            {"start": 0.8, "end": 1.5, "title": "Второй"},
        ]}
        saved = self.client.post(f"/api/horizontal/cache/{source['cache_id']}/draft", json=draft)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["segments"], draft["segments"])
        self.assertEqual(self._entry(source["cache_id"])["segments"], draft["segments"])

        listed = self.client.get("/api/horizontal/cache")
        self.assertEqual(listed.status_code, 200, listed.text)
        items = listed.json()["cache"]
        self.assertEqual(listed.json()["items"], items)
        item = next(x for x in items if x["cache_id"] == source["cache_id"])
        self.assertEqual(item["segments_count"], 2)
        self.assertEqual(item["size_bytes"], 24000)
        self.assertTrue(item["video_exists"])

        cached_video = Path(entry["video_path"])
        self._shutdown()
        self.assertTrue(cached_video.is_file(), "кэш не должен удаляться при shutdown")
        self.assertFalse(list(self.root.rglob("*.part")))
        stale_part = self.cache_dir / "interrupted.part"
        stale_tmp = self.cache_dir / "entries" / "left.tmp"
        stale_tmp.parent.mkdir(parents=True, exist_ok=True)
        stale_part.write_bytes(b"incomplete")
        stale_tmp.write_bytes(b"temp")

        # Второй запуск приложения: моментальное открытие по нормализованному URL без yt-dlp.
        self.download.side_effect = AssertionError("yt-dlp не должен вызываться для кэша")
        self._start_app()
        reopened = self.client.post("/api/horizontal/source", json={"source": "https://www.twitch.tv/videos/7770001"})
        self.assertFalse(stale_part.exists())
        self.assertFalse(stale_tmp.exists())
        self.assertTrue(cached_video.is_file())
        self.assertEqual(reopened.status_code, 202, reopened.text)
        body = reopened.json()
        self.assertEqual(body["job"]["status"], "done")
        self.assertEqual(body["source"]["id"], self.manager.status()["source"]["id"])
        self.assertTrue(body["source"]["cached"])
        self.assertTrue(body["cached"])
        self.assertEqual(body["segments"], draft["segments"])
        self.assertEqual(self.download_calls, 1)
        self.assertEqual(self.client.get(body["source"]["url"]).content, b"V" * 24000)

        # Открытие локального файла меняет источник; select из кэша возвращает сохранённые отрезки.
        local = self.root / "local.mp4"
        local.write_bytes(b"L" * 100)
        local_job = self.client.post("/api/horizontal/source", json={"source": str(local)}).json()["job"]["job_id"]
        self._wait(self.client, local_job)
        selected = self.client.post(f"/api/horizontal/cache/{source['cache_id']}/select")
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertTrue(selected.json()["source"]["cached"])
        self.assertEqual(selected.json()["segments"], draft["segments"])

        # Активный экспорт занятого кэша блокирует удаление (409), затем удаление проходит.
        import threading
        entered = threading.Event()

        def blocking_export(operation, src, segments, work, **kwargs):
            entered.set()
            operation.cancelled.wait(5)
            return []

        with patch.object(cutter.Operation, "export", blocking_export):
            exported = self.client.post("/api/horizontal/export", json={
                "source_id": selected.json()["source"]["id"],
                "segments": draft["segments"], "merge": False,
            })
            self.assertEqual(exported.status_code, 202, exported.text)
            export_id = exported.json()["job"]["job_id"]
            for _ in range(100):
                if entered.is_set():
                    break
                time.sleep(0.02)
            self.assertTrue(entered.is_set())
            conflict = self.client.delete(f"/api/horizontal/cache/{source['cache_id']}")
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.client.post(f"/api/horizontal/jobs/{export_id}/cancel")
            self._wait(self.client, export_id, "cancelled")
        missing = self.client.post("/api/horizontal/cache/bad-id/select")
        self.assertEqual(missing.status_code, 404)

        deleted = self.client.delete(f"/api/horizontal/cache/{source['cache_id']}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(cached_video.exists())
        self.assertEqual(self.client.get("/api/horizontal/cache").json()["cache"], [])

    def test_force_redownload_bypasses_cache_and_preserves_draft(self):
        first = self.client.post("/api/horizontal/source", json={"source": URL})
        state = self._wait(self.client, first.json()["job"]["job_id"])
        cid = state["source"]["cache_id"]
        segs = [{"start": 0.2, "end": 0.9, "title": "Черновик"}]
        self.assertEqual(self.client.post(f"/api/horizontal/cache/{cid}/draft", json={"segments": segs}).status_code, 200)

        again = self.client.post("/api/horizontal/source", json={"source": URL, "force_redownload": True})
        self.assertEqual(again.status_code, 202, again.text)
        redownload_state = self._wait(self.client, again.json()["job"]["job_id"])
        self.assertEqual(self.download_calls, 2)
        self.assertEqual(redownload_state["segments"], segs)
        self.assertEqual(self._entry(cid)["segments"], segs)



def _ffprobe_json(path: Path) -> dict:
    proc = subprocess.run(
        [
            runtime.find_ffprobe(), "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        [runtime.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)




if __name__ == "__main__":
    unittest.main()
