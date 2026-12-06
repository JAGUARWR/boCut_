"""Автоматический предрелизный QA-фильтр boCut Studio перед сборкой .exe.

Запуск вручную:
    .venv\\Scripts\\python.exe build\\qa_gate.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Консоль Windows по умолчанию cp1252: русский вывод в лог/файл иначе
# падает с UnicodeEncodeError при неинтерактивном запуске сборки.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def _banner(title: str) -> None:
    print(f"\n[qa-gate] === {title} ===")


def check_static_lint() -> None:
    _banner("1/5 Статический аудит ruff (E9,F821,F822,F823,F811) + tsc --noEmit")
    venv_ruff = REPO_ROOT / ".venv" / "Scripts" / "ruff.exe"
    ruff_cmd = [str(venv_ruff)] if venv_ruff.is_file() else [sys.executable, "-m", "ruff"]
    proc = subprocess.run(
        [*ruff_cmd, "check", "--select", "E9,F821,F822,F823,F811", "core", "studio", "bot", "utils", "build"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ruff нашёл критические ошибки:\n{proc.stdout}\n{proc.stderr}")
    print("[qa-gate] ruff: 0 критических ошибок")

    web_dir = REPO_ROOT / "studio" / "web"
    npx_exe = shutil.which("npx.cmd") or shutil.which("npx")
    if npx_exe and web_dir.is_dir():
        ts_proc = subprocess.run(
            [npx_exe, "tsc", "--noEmit"],
            cwd=str(web_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if ts_proc.returncode != 0:
            raise RuntimeError(f"TypeScript tsc --noEmit упал:\n{ts_proc.stdout}\n{ts_proc.stderr}")
        print("[qa-gate] tsc --noEmit: 0 ошибок")


def check_import_smoke() -> None:
    _banner("2/5 Чистый импорт всех модулей core.*, studio.*, bot.*, utils.*")
    modules = [
        "core.ai",
        "core.banner_timing",
        "core.downloader",
        "core.hardware",
        "core.local_analyze",
        "core.paths",
        "core.pipeline",
        "core.processor",
        "core.publisher",
        "core.reframe",
        "core.retention_bg",
        "core.runtime",
        "core.splitter",
        "core.transcriber",
        "core.webcam_detect",
        "core.youtube_auth",
        "studio.desktop",
        "studio.server.app",
        "studio.server.auth",
        "studio.server.config_bridge",
        "studio.server.db",
        "studio.server.jobs",
        "studio.server.scheduler",
        "studio.server.streamers",
        "studio.server.tg_export",
        "bot.clips_store",
        "bot.config",
        "bot.handlers",
        "bot.keyboards",
        "bot.main",
        "bot.middlewares",
        "bot.worker",
        "utils.env_file",
        "utils.system_check",
    ]
    code = "import importlib\nfor m in " + repr(modules) + ":\n    importlib.import_module(m)\nprint('IMPORT_SMOKE_OK', len(" + repr(modules) + "))"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or "IMPORT_SMOKE_OK" not in proc.stdout:
        raise RuntimeError(f"Ошибка чистого импорта:\n{proc.stdout}\n{proc.stderr}")
    print(f"[qa-gate] {proc.stdout.strip()}")


def check_downloader_sanity() -> None:
    _banner("3/5 Реальный код core/downloader.py (прокси, куки, threading, --continue, отмена)")
    from core import downloader, paths, runtime

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ff_dir = tmp_path / "bin"
        ff_dir.mkdir()
        seen_cmds: list[list[str]] = []
        reg_calls: list[str] = []

        class _FakeProc:
            def __init__(self, cmd: list[str], hang: bool = False) -> None:
                self.pid = 99999
                self.cmd = cmd
                self._hang = hang
                self._killed = False
                out_file = None
                for i, tok in enumerate(cmd):
                    if tok == "-o" and i + 1 < len(cmd):
                        tmpl = cmd[i + 1]
                        out_file = Path(tmpl.replace("%(id)s", "vid123").replace("%(ext)s", "mp4"))
                if not hang and out_file is not None:
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_bytes(b"FAKE_MP4_STREAM" * 100)
                self.stdout = (
                    ["[download]  50.0% of 10.00MiB at 2.00MiB/s ETA 00:02\n",
                     "[download] 100.0% of 10.00MiB at 2.00MiB/s ETA 00:00\n",
                     f"{out_file}\n"]
                    if (not hang and out_file is not None)
                    else []
                )

            def poll(self):
                return 0 if (not self._hang or self._killed) else None

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self._killed = True

        def _fake_popen(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            hang = any("cancel_case" in c for c in cmd)
            return _FakeProc(cmd, hang=hang)

        for proxy_val in ("http://127.0.0.1:10808", None):
            seen_cmds.clear()
            dl_dir = tmp_path / ("with_proxy" if proxy_val else "no_proxy")
            progress_vals: list[float] = []
            with (
                mock.patch.object(runtime, "is_frozen", return_value=True),
                mock.patch.object(paths, "find_ytdlp", return_value="yt-dlp.exe"),
                mock.patch.object(runtime, "find_ytdlp", return_value="yt-dlp.exe"),
                mock.patch.object(runtime, "find_deno", return_value="deno.exe"),
                mock.patch.object(runtime, "kill_process_tree", side_effect=lambda p: p.kill() if hasattr(p, "kill") else None),
                mock.patch.object(downloader, "_system_proxy", return_value=proxy_val),
                mock.patch.object(downloader.subprocess, "Popen", side_effect=_fake_popen),
            ):
                out = downloader.download_video(
                    "https://www.youtube.com/watch?v=vid123",
                    dl_dir,
                    ff_dir,
                    progress=progress_vals.append,
                    register_process=lambda p: reg_calls.append("reg"),
                    unregister_process=lambda p: reg_calls.append("unreg"),
                )
                assert out.is_file() and out.stat().st_size > 0
                assert seen_cmds, "yt-dlp CLI не вызван"
                cmd0 = seen_cmds[0]
                assert "--continue" in cmd0
                assert "--concurrent-fragments" in cmd0 and "8" in cmd0
                assert "--force-ipv4" in cmd0
                assert "--http-chunk-size" in cmd0 and "10M" in cmd0
                assert "--sleep-interval-requests" not in cmd0
                assert "--sleep-requests" not in cmd0
                assert "--limit-rate" not in cmd0
                if proxy_val:
                    assert "--proxy" in cmd0 and proxy_val in cmd0
                else:
                    assert "--proxy" not in cmd0
                assert "reg" in reg_calls and "unreg" in reg_calls

        # Проверка немедленной отмены (cancel_event.set())
        ev = threading.Event()
        ev.set()
        with (
            mock.patch.object(runtime, "is_frozen", return_value=True),
            mock.patch.object(paths, "find_ytdlp", return_value="yt-dlp.exe"),
            mock.patch.object(runtime, "find_ytdlp", return_value="yt-dlp.exe"),
            mock.patch.object(runtime, "find_deno", return_value=None),
            mock.patch.object(downloader, "_system_proxy", return_value=None),
            mock.patch.object(downloader.subprocess, "Popen", side_effect=_fake_popen),
        ):
            raised = False
            try:
                downloader.download_video("https://www.youtube.com/watch?v=cancel_case", tmp_path / "c", ff_dir, cancel_event=ev)
            except downloader.DownloadCancelled:
                raised = True
            assert raised, "cancel_event не вызвал DownloadCancelled"
    print("[qa-gate] downloader sanity (прокси, без прокси, --continue, threading, отмена): OK")


def _generate_test_video(ffmpeg: str, out_mp4: Path, duration: float = 8.0) -> Path:
    from utils.system_check import run_hidden

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    proc = run_hidden(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc=size=1280x720:rate=30:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            str(out_mp4),
        ],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size < 10_000:
        raise RuntimeError(f"Не удалось сгенерировать тестовое видео: {proc.stderr}")
    return out_mp4


def _ffprobe_assert_valid_1080x1920(ffprobe: str, mp4_path: Path) -> None:
    from utils.system_check import run_hidden

    assert mp4_path.is_file() and mp4_path.stat().st_size > 20_000, f"Некорректный файл {mp4_path}"
    proc = run_hidden(
        [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height", "-of", "json", str(mp4_path)],
        capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    streams = json.loads(proc.stdout or "{}").get("streams") or []
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    assert v_streams and v_streams[0].get("codec_name") == "h264", v_streams
    assert (v_streams[0].get("width"), v_streams[0].get("height")) == (1080, 1920), v_streams
    assert a_streams and a_streams[0].get("codec_name") == "aac", a_streams


def check_real_e2e_pipeline() -> None:
    _banner("4/5 Real E2E Pipeline (обычный + сплит+залипалка + Фильмы + Stop->Resume)")
    from core import paths, pipeline, transcriber
    from studio.server.config_bridge import build_job_config, default_studio_config
    from studio.server.db import StudioDB
    from studio.server.jobs import JobManager
    from utils.system_check import check_system

    sysinfo = check_system()
    fake_words = [
        transcriber.Word(0.2, 0.9, "Тест"),
        transcriber.Word(1.0, 1.8, "живых"),
        transcriber.Word(2.0, 3.0, "субтитров"),
        transcriber.Word(4.2, 5.1, "Вторая"),
        transcriber.Word(5.2, 6.4, "часть"),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        orig_st, orig_out = os.environ.get("STORAGE_ROOT"), os.environ.get("OUTPUT_DIR")
        os.environ["STORAGE_ROOT"] = str(root / "storage")
        os.environ["OUTPUT_DIR"] = str(root / "output")
        paths.configure()
        try:
            src_mp4 = _generate_test_video(sysinfo.ffmpeg, root / "src_12s.mp4", duration=12.0)

            with mock.patch.object(pipeline, "transcribe_words", return_value=fake_words):
                # 4a) Обычный ролик: blur + субтитры
                cfg_blur = dict(default_studio_config())
                cfg_blur.update({"mode": "duration", "clip_len": 6.0, "crop_mode": "blur", "sub_style": "Караоке", "ai_count": 2})
                out_a = root / "out_blur"
                res_a = pipeline.run_job(
                    build_job_config(str(src_mp4), cfg_blur, sysinfo, out_a),
                    work_dir=root / "work_blur",
                )
                assert len(res_a.paths) == 2
                _ffprobe_assert_valid_1080x1920(sysinfo.ffprobe, res_a.paths[0])

                # 4b) Сплит + залипалка ring_escape
                cfg_split = dict(default_studio_config())
                cfg_split.update({"mode": "duration", "clip_len": 6.0, "crop_mode": "split", "retention_preset": "ring_escape", "sub_style": "Выкл"})
                out_b = root / "out_split_ret"
                res_b = pipeline.run_job(
                    build_job_config(str(src_mp4), cfg_split, sysinfo, out_b),
                    work_dir=root / "work_split_ret",
                )
                assert len(res_b.paths) >= 1
                _ffprobe_assert_valid_1080x1920(sysinfo.ffprobe, res_b.paths[0])

                # 4c) Режим Фильмы (По порядку -> 2 части; config_bridge clamp min movie_part_len = 45.0с)
                src_mov = _generate_test_video(sysinfo.ffmpeg, root / "src_mov_92s.mp4", duration=92.0)
                cfg_mov = dict(default_studio_config())
                cfg_mov.update({"source_mode": "movies", "movie_split_mode": "parts", "movie_part_len": 45.0, "movie_autocrop": False, "sub_style": "Выкл", "movie_part_badge": True})
                out_c = root / "out_movies"
                res_c = pipeline.run_job(
                    build_job_config(str(src_mov), cfg_mov, sysinfo, out_c),
                    work_dir=root / "work_movies",
                )
                assert len(res_c.paths) == 2, f"Expected 2 movie parts, got {len(res_c.paths)}"
                for cp in res_c.paths:
                    _ffprobe_assert_valid_1080x1920(sysinfo.ffprobe, cp)

                # 4d) Отмена -> Продолжить с места остановки через JobManager
                db = StudioDB(root / "studio.db")
                mgr = JobManager(db)
                cfg_res = dict(default_studio_config())
                cfg_res.update({"mode": "duration", "clip_len": 6.0, "crop_mode": "center", "sub_style": "Выкл"})
                proj = db.create_project("QA Resume Test", str(src_mp4), "video", cfg_res, output_dir=str(root / "out_resume"))
                mgr.enqueue_project(proj["id"])
                # Ждём появления хотя бы 1 клипа и отменяем
                deadline = time.monotonic() + 25.0
                got_first = False
                while time.monotonic() < deadline:
                    cur_clips = db.list_clips(proj["id"])
                    if any(c.get("status") == "ready" for c in cur_clips):
                        got_first = True
                        break
                    cur_p = db.get_project(proj["id"])
                    if cur_p and cur_p["status"] in ("ready", "error"):
                        break
                    time.sleep(0.1)
                assert got_first, "Не дождались готовности первого клипа перед отменой"
                mgr.cancel_project(proj["id"])
                time.sleep(0.2)
                mgr.resume_project(proj["id"], restart=False)
                deadline2 = time.monotonic() + 30.0
                final_p = None
                while time.monotonic() < deadline2:
                    cur_p = db.get_project(proj["id"])
                    if cur_p and cur_p["status"] in ("ready", "error"):
                        final_p = cur_p
                        break
                    time.sleep(0.15)
                assert final_p and final_p["status"] == "ready", f"Resume failed: {final_p}"
                final_clips = db.list_clips(proj["id"])
                assert len(final_clips) >= 2
                _ffprobe_assert_valid_1080x1920(sysinfo.ffprobe, Path(final_clips[0]["mp4_path"]))
        finally:
            if orig_st is None:
                os.environ.pop("STORAGE_ROOT", None)
            else:
                os.environ["STORAGE_ROOT"] = orig_st
            if orig_out is None:
                os.environ.pop("OUTPUT_DIR", None)
            else:
                os.environ["OUTPUT_DIR"] = orig_out
            paths.configure()
    print("[qa-gate] Real E2E pipeline (blur+subs, split+retention, movies, cancel->resume): OK")


def check_cyrillic_spaces_paths() -> None:
    _banner("5/5 Пути с кириллицей и пробелами: Тест папка (1)")
    from core import pipeline, transcriber
    from studio.server.config_bridge import build_job_config, default_studio_config
    from utils.system_check import check_system

    sysinfo = check_system()
    fake_words = [transcriber.Word(0.2, 1.5, "Привет"), transcriber.Word(1.6, 3.0, "мир")]
    with tempfile.TemporaryDirectory() as tmp:
        cdir = Path(tmp) / "Тест папка (1)"
        cdir.mkdir(parents=True)
        src_mp4 = _generate_test_video(sysinfo.ffmpeg, cdir / "Исходник (тест).mp4", duration=4.0)
        out_dir = cdir / "Выходные клипы (1)"
        cfg = dict(default_studio_config())
        cfg.update({"mode": "duration", "clip_len": 4.0, "crop_mode": "blur", "sub_style": "Караоке"})
        with mock.patch.object(pipeline, "transcribe_words", return_value=fake_words):
            res = pipeline.run_job(
                build_job_config(str(src_mp4), cfg, sysinfo, out_dir),
                work_dir=cdir / "Рабочая (temp)",
            )
        assert len(res.paths) == 1
        _ffprobe_assert_valid_1080x1920(sysinfo.ffprobe, res.paths[0])
    print("[qa-gate] Кириллица + пробелы + скобки (Тест папка (1)): OK")


def run_all() -> None:
    t0 = time.monotonic()
    check_static_lint()
    check_import_smoke()
    check_downloader_sanity()
    check_real_e2e_pipeline()
    check_cyrillic_spaces_paths()
    print(f"\n[qa-gate] ВСЕ 5 ПРОВЕРОК ПРОЙДЕНЫ УСПЕШНО за {time.monotonic() - t0:.1f}с!")


if __name__ == "__main__":
    run_all()
