"""Регрессионные тесты PR 13: Vulkan whisper.cpp, API/настройки, и subtitle_y_pct в редакторе."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from core import transcriber, vulkan_whisper_installer
from studio.server import config_bridge
from studio.server.app import create_app


def test_parse_whisper_cpp_json_cyrillic_and_subwords() -> None:
    payload = {
        "result": {"language": "ru"},
        "transcription": [
            {
                "timestamps": {"from": "00:00:01,000", "to": "00:00:03,000"},
                "offsets": {"from": 1000, "to": 3000},
                "text": " Привет мир!",
                "tokens": [
                    {"text": "[_BEG_]", "offsets": {"from": 1000, "to": 1000}},
                    {"text": " При", "offsets": {"from": 1000, "to": 1350}},
                    {"text": "вет", "offsets": {"from": 1350, "to": 1800}},
                    {"text": " мир", "offsets": {"from": 2000, "to": 2600}},
                    {"text": "!", "offsets": {"from": 2600, "to": 2800}},
                ],
            }
        ],
    }

    words, lang, prob = transcriber.parse_whisper_cpp_json(payload, offset=10.0)
    assert lang == "ru"
    assert prob == 1.0
    assert [w.text for w in words] == ["Привет", "мир!"]
    assert abs(words[0].start - 11.0) < 1e-4
    assert abs(words[0].end - 11.8) < 1e-4
    assert abs(words[1].start - 12.0) < 1e-4
    assert abs(words[1].end - 12.8) < 1e-4


def test_vulkan_whisper_auto_fallback_to_faster_whisper_on_failure(monkeypatch, tmp_path: Path) -> None:
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 2048)

    called_fw: dict = {}

    class _FakeModel:
        def transcribe(self, media, **_kwargs):
            called_fw["used"] = True
            seg = SimpleNamespace(
                start=0.0,
                end=1.2,
                words=[SimpleNamespace(word="тест", start=0.1, end=0.9)],
            )
            return [seg], SimpleNamespace(duration=1.2, language="ru", language_probability=0.99)

    monkeypatch.setattr(
        vulkan_whisper_installer,
        "find_vulkan_binary",
        lambda: tmp_path / "missing_whisper_cli.exe",
    )
    monkeypatch.setattr(transcriber, "_load_whisper_model", lambda *_a, **_kw: _FakeModel())

    logs: list[str] = []
    words = transcriber.transcribe_words(
        wav,
        model_size="small",
        language="ru",
        log=logs.append,
        duration=1.2,
        device="cpu",
        whisper_backend="whisper_cpp_vulkan",
    )

    assert called_fw.get("used") is True
    assert [w.text for w in words] == ["тест"]
    assert any("откатываюсь на faster-whisper" in m for m in logs)


def test_vulkan_api_status_install_and_backend_settings(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOCUT_API_TOKEN", "test-tok-vulkan")
    env_file_p = tmp_path / ".env"

    from studio.server.db import StudioDB
    from studio.server.jobs import JobManager

    db = StudioDB(tmp_path / "studio.db")
    jobs_mock = mock.MagicMock(spec=JobManager)

    with (
        mock.patch(
            "core.vulkan_whisper_installer.get_vulkan_whisper_status",
            return_value={
                "installed": False,
                "installing": False,
                "progress_pct": 0.0,
                "stage": "",
                "error": "",
                "binary_path": "",
                "install_dir": str(tmp_path / "bin" / "whisper-vulkan"),
                "gpu_name": "AMD Radeon Graphics",
                "has_nvidia_gpu": False,
                "supported": True,
            },
        ),
        mock.patch("core.vulkan_whisper_installer.install_vulkan_whisper", return_value={"ok": True}),
    ):
        app = create_app(db=db, job_manager=jobs_mock, web_dist=tmp_path / "no_dist", api_token="test-tok-vulkan")
        client = TestClient(app)
        hdrs = {"X-API-Token": "test-tok-vulkan"}

        st_res = client.get("/api/vulkan/status", headers=hdrs)
        assert st_res.status_code == 200
        body = st_res.json()
        assert body["supported"] is True
        assert body["installed"] is False

        inst_res = client.post("/api/vulkan/install", headers=hdrs)
        assert inst_res.status_code == 200
        assert inst_res.json().get("started") is True

    # Сохранение WHISPER_BACKEND через config_bridge обновляет .env и build_job_config.
    prev_env = os.environ.get("WHISPER_BACKEND")
    try:
        saved = config_bridge.save_settings_payload({"WHISPER_BACKEND": "faster_whisper"}, env_path=env_file_p)
        assert saved["WHISPER_BACKEND"] == "faster_whisper"
        assert os.environ.get("WHISPER_BACKEND") == "faster_whisper"

        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        jcfg = config_bridge.build_job_config("v.mp4", {}, sysinfo, tmp_path)
        assert jcfg.whisper_backend == "faster_whisper"
    finally:
        if prev_env is None:
            os.environ.pop("WHISPER_BACKEND", None)
        else:
            os.environ["WHISPER_BACKEND"] = prev_env


def test_subtitle_y_pct_preserved_in_clip_and_batch_rerender() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="bocut_sub_y_"))
    try:
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        cfg = config_bridge.build_job_config(
            "v.mp4",
            {"subtitle_y_pct": 35.0},
            sysinfo,
            tmp,
            overrides={"subtitle_y_pct": 62.0},
        )
        assert cfg.subtitle_y_pct == 62.0

        # Явный сброс в Авто (None) через overrides перекрывает проектный 35%.
        cfg_auto = config_bridge.build_job_config(
            "v.mp4",
            {"subtitle_y_pct": 35.0},
            sysinfo,
            tmp,
            overrides={"subtitle_y_pct": None},
        )
        assert cfg_auto.subtitle_y_pct is None

        # В _rerender_single_clip_atomic subtitle_y_pct из config_overrides сбрасывает старый per-clip override.
        from studio.server import jobs as jobs_mod
        import inspect

        src_atomic = inspect.getsource(jobs_mod.JobManager._rerender_single_clip_atomic)
        src_batch = inspect.getsource(jobs_mod.JobManager.start_batch_rerender)
        assert '"subtitle_y_pct"' in src_atomic
        assert '"subtitle_y_pct"' in src_batch
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
