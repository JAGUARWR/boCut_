"""Регрессионные тесты PR 14: вкладка «Загрузчик» (probe, yt-dlp args, cancel/.part cleanup)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from studio.server import media_loader
from studio.server.app import create_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


def test_probe_media_extracts_metadata_and_qualities(monkeypatch) -> None:
    sample = {
        "title": "Тестовый ролик",
        "uploader": "ChannelName",
        "duration": 185,
        "thumbnail": "https://i.ytimg.com/vi/abc/maxresdefault.jpg",
        "formats": [
            {"vcodec": "none", "acodec": "mp4a"},
            {"vcodec": "avc1", "height": 720},
            {"vcodec": "vp9", "height": 1080},
        ],
    }
    monkeypatch.setattr("core.downloader._require_ytdlp_exe", lambda: "yt-dlp.exe")
    monkeypatch.setattr("core.network.resolve_active_proxy", lambda probe_local=True: None)
    monkeypatch.setattr(
        media_loader.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=json.dumps(sample) + "\n", stderr=""),
    )

    res = media_loader.probe_media("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert res["title"] == "Тестовый ролик"
    assert res["duration"] == 185.0
    assert res["thumbnail"].startswith("https://")
    q_ids = [q["id"] for q in res["qualities"]]
    assert q_ids == ["max", "1080p", "720p", "480p", "360p"]


def test_build_download_args_for_video_audio_thumbnail_and_trim(tmp_path: Path) -> None:
    vid_max = media_loader.build_download_args(
        "https://example.com/v",
        tmp_path,
        mode="video",
        quality="max",
        start_time="00:10",
        end_time="01:25",
        filename="../../Привет Мир!.mp4",
    )
    assert "--merge-output-format" in vid_max
    assert "mp4" in vid_max
    assert "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best" in vid_max
    assert "--download-sections" in vid_max
    assert "*10.000-85.000" in vid_max
    out_val = vid_max[vid_max.index("-o") + 1]
    assert out_val.startswith(str(tmp_path))
    assert "Привет Мир" in out_val
    assert ".." not in out_val

    vid_720 = media_loader.build_download_args(
        "https://example.com/v",
        tmp_path,
        mode="video",
        quality="720p",
    )
    assert "height<=720" in vid_720[vid_720.index("-f") + 1]

    aud = media_loader.build_download_args(
        "https://example.com/v",
        tmp_path,
        mode="audio",
    )
    assert "-x" in aud
    assert "--audio-format" in aud
    assert "mp3" in aud
    assert "--embed-thumbnail" in aud

    th = media_loader.build_download_args(
        "https://example.com/v",
        tmp_path,
        mode="thumbnail",
    )
    assert "--write-thumbnail" in th
    assert "--skip-download" in th
    assert "jpg" in th


def test_downloader_endpoints_and_cancel_cleans_part_files(monkeypatch, tmp_path: Path) -> None:
    dl_root = tmp_path / "downloads"
    monkeypatch.setenv("BOCUT_DOWNLOADS_DIR", str(dl_root))
    monkeypatch.setattr("core.downloader._require_ytdlp_exe", lambda: "yt-dlp.exe")
    monkeypatch.setattr("core.network.resolve_active_proxy", lambda probe_local=True: None)

    killed: list[bool] = []
    started_ev = threading.Event()
    release_ev = threading.Event()

    class _FakeStdout:
        def __iter__(self):
            yield b"[download]  24.5% of ~ 50.00MiB at 2.10MiB/s ETA 00:18\n"
            started_ev.set()
            release_ev.wait(timeout=5.0)
            return
            yield b""  # pragma: no cover

        def close(self) -> None:
            pass

    class _FakeProc:
        def __init__(self, cmd, **_kw) -> None:
            out_tmpl = cmd[cmd.index("-o") + 1]
            stage_dir = Path(out_tmpl).parent
            (stage_dir / "video.mp4.part").write_bytes(b"partial")
            self.stdout = _FakeStdout()
            self.pid = 99999

        def wait(self) -> int:
            return 1

    monkeypatch.setattr(media_loader.subprocess, "Popen", _FakeProc)
    monkeypatch.setattr(
        media_loader.runtime,
        "kill_process_tree",
        lambda _p: (killed.append(True), release_ev.set()),
    )

    db = StudioDB(tmp_path / "studio.db")
    app = create_app(
        db=db,
        job_manager=mock.MagicMock(spec=JobManager),
        web_dist=tmp_path / "no_dist",
        api_token="tok-dl-test",
    )
    client = TestClient(app, headers={"X-API-Token": "tok-dl-test"})

    bad_probe = client.post("/api/downloader/probe", json={"url": "ftp://bad.host/x"})
    assert bad_probe.status_code == 400

    res = client.post(
        "/api/downloader/start",
        json={"url": "https://www.youtube.com/watch?v=abc", "mode": "video", "quality": "1080p"},
    )
    assert res.status_code == 200
    task_id = res.json()["task"]["id"]

    assert started_ev.wait(timeout=3.0)
    time.sleep(0.05)

    tasks_res = client.get("/api/downloader/tasks")
    assert tasks_res.status_code == 200
    cur = next(t for t in tasks_res.json()["tasks"] if t["id"] == task_id)
    assert cur["progress_pct"] >= 24.0
    assert cur["speed"] == "2.10MiB/s"

    cancel_res = client.post(f"/api/downloader/cancel/{task_id}")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["task"]["status"] == "cancelled"
    assert killed

    # Временная папка и недокачанные .part файлы должны быть удалены
    assert list(dl_root.rglob("*.part")) == []
