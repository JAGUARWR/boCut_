"""FastAPI-сервер boCut Studio: REST API, медиа-стриминг и статика фронтенда."""
from __future__ import annotations

import collections
import hashlib
import json
import logging
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import (
    ai,
    ai_assistant,
    downloader,
    hardware,
    models_manager,
    network,
    paths,
    publisher,
    retention_bg,
    retention_generator,
    runtime,
    runtime_rules,
    source_cache,
    splitter,
    style_randomizer,
    time_range,
    transcriber,
    webcam_detect,
    youtube_auth,
)
from core import (
    updater as core_updater,
)
from core.pipeline import CLIP_BOUNDARY_ADJUST_LIMIT, MIN_EDITABLE_CLIP_DURATION
from core.processor import MAX_MUSIC_CLIP_DURATION
from core.transcriber import KARAOKE_ACCENTS, SUBTITLE_FONTS
from studio.server import auth as server_auth
from studio.server import horizontal, live_capture, scheduler, streamers
from studio.server import repair as server_repair
from studio.server.config_bridge import (
    default_studio_config,
    get_masked_settings,
    merge_studio_config,
    save_settings_payload,
    validate_overlay_config,
    validate_retention_config,
)
from studio.server.db import StudioDB
from studio.server.jobs import JobManager, sanitize_diagnostic_text
from studio.server.tg_export import TgExporter
from utils.system_check import PROJECT_ROOT, SystemCheckError, check_system, run_hidden

log = logging.getLogger("studio.app")
WEB_DIST_DIR = runtime.web_dist_dir()

UPLOAD_CHUNK_BYTES = 1024 * 1024
MAX_OVERLAY_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_BANNER_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_RETENTION_UPLOAD_BYTES = 500 * 1024 * 1024
MAX_RETENTION_UPLOAD_FILES = 8
MAX_RETENTION_UPLOAD_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_COOKIES_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_MUSIC_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_AI_ERROR_CHARS = 8000
MAX_AI_LOG_LINES = 100
MAX_AI_LOG_CHARS = 120000
RETENTION_PREVIEW_CACHE_MAX = 64
MAX_RETENTION_GENERATOR_JOBS = 2
_UPLOAD_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{1,8}$")
OVERLAY_UPLOAD_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
IMAGE_UPLOAD_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
VIDEO_UPLOAD_SUFFIXES = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi"})

AI_ACTION_LABELS: dict[str, str] = {
    "switch_whisper_small": "Переключить Whisper на small",
    "switch_cpu_render": "Переключить рендер на CPU",
    "clear_cache": "Очистить временный кэш",
    "disable_retention": "Выключить залипалку",
    "disable_hyperframes": "Отключить моушн-графику",
    "change_storage_dir": "Сменить папку хранения (вручную в настройках)",
    "retry_job": "Перезапустить задачу",
}
AI_SAFE_ACTIONS = frozenset({
    "switch_whisper_small",
    "switch_cpu_render",
    "clear_cache",
    "disable_retention",
    "disable_hyperframes",
    "retry_job",
})
_YTDLP_UPDATE_LOCK = threading.Lock()


def _ai_action_items(actions: list[str] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in actions or []:
        action_id = str(raw or "").strip()
        if not action_id:
            continue
        out.append({
            "id": action_id,
            "label": AI_ACTION_LABELS.get(action_id, action_id),
            "safe": action_id in AI_SAFE_ACTIONS,
        })
    return out


def _clean_temp_dir(root: Path) -> dict[str, Any]:
    """Удаляет файлы/пустые папки внутри temp-каталога; возвращает статистику."""
    removed_files = 0
    freed_bytes = 0
    root = Path(root)
    if root.is_dir():
        try:
            entries = sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True)
        except OSError:
            entries = []
        for path in entries:
            # MP4 захвата — единственный исходник проекта, в т.ч. после сбоя очереди.
            if path.parent == root / "live_captures" and path.suffix.lower() == ".mp4":
                continue
            # uploads/ принадлежат активным HTTP-загрузкам (могут идти параллельно).
            try:
                if path.is_relative_to(root / "uploads"):
                    continue
            except (OSError, ValueError):
                continue
            try:
                if path.is_file() or path.is_symlink():
                    size = path.stat().st_size
                    path.unlink(missing_ok=True)
                    removed_files += 1
                    freed_bytes += max(0, int(size))
                elif path.is_dir():
                    try:
                        path.rmdir()
                    except OSError:
                        pass
            except OSError:
                continue
    freed_mb = round(freed_bytes / (1024 * 1024), 2)
    return {
        "ok": True,
        "freed_bytes": freed_bytes,
        "freed_mb": freed_mb,
        "removed_files": removed_files,
        "message": f"Временные файлы очищены: освобождено {freed_mb:.1f} МБ",
    }


async def _stream_upload_to_temp(
    file: UploadFile,
    max_bytes: int,
    *,
    prefix: str = "upload_",
) -> tuple[Path, int]:
    """Читает UploadFile чанками в временный файл, жёстко проверяя лимит по ходу чтения."""
    raw_suffix = Path((file.filename or "").replace("\\", "/")).suffix.lower()
    suffix = raw_suffix if _UPLOAD_SUFFIX_RE.match(raw_suffix) else ".bin"
    try:
        problems = list(paths.check_free_space() or [])
    except Exception:
        problems = []
    if problems:
        raise HTTPException(status_code=507, detail="; ".join(problems))
    upload_dir = paths.TEMP_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(upload_dir))
    tmp_path = Path(raw_path)
    total = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    limit_mb = max_bytes // (1024 * 1024)
                    raise HTTPException(
                        status_code=413,
                        detail=f"Файл превышает лимит загрузки ({limit_mb} МБ).",
                    )
                fh.write(chunk)
        if total <= 0:
            raise HTTPException(status_code=400, detail="Пустой файл")
        return tmp_path, total
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _validate_image_upload(path: Path) -> None:
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.load()
            if int(img.width) <= 0 or int(img.height) <= 0:
                raise ValueError("нулевые размеры изображения")
    except Exception as exc:
        raise ValueError(f"Файл не является корректным изображением: {exc}") from exc


def _validate_video_upload(path: Path) -> None:
    try:
        sysinfo = check_system()
        ffprobe = str(sysinfo.ffprobe)
        proc = run_hidden(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                str(path),
            ],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=25.0,
        )
    except Exception as exc:
        raise ValueError(f"Не удалось проверить видео через ffprobe: {exc}") from exc
    if proc.returncode != 0 or "video" not in (proc.stdout or "").lower():
        raise ValueError("Файл не является корректным видео (видеопоток не найден).")


def _validate_audio_upload(path: Path) -> None:
    try:
        sysinfo = check_system()
        ffprobe = str(sysinfo.ffprobe)
        proc = run_hidden(
            [
                ffprobe, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                str(path),
            ],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=25.0,
        )
    except Exception as exc:
        raise ValueError(f"Не удалось проверить аудио через ffprobe: {exc}") from exc
    if proc.returncode != 0 or "audio" not in (proc.stdout or "").lower():
        raise ValueError("Файл не содержит аудиопоток (это не музыкальный трек).")


def _validate_uploaded_content(path: Path, suffix: str) -> None:
    suffix = suffix.lower()
    if suffix in IMAGE_UPLOAD_SUFFIXES:
        _validate_image_upload(path)
    elif suffix in VIDEO_UPLOAD_SUFFIXES:
        _validate_video_upload(path)
    elif suffix in paths.MUSIC_EXTENSIONS:
        _validate_audio_upload(path)
    else:
        raise ValueError(f"Неподдерживаемый тип файла: {suffix or '?'}")


class ProjectCreateReq(BaseModel):
    title: str | None = None
    source: str
    config: dict[str, Any] = Field(default_factory=dict)


class ProjectPatchReq(BaseModel):
    title: str


class ResumeReq(BaseModel):
    restart: bool = False


class OpenFolderReq(BaseModel):
    path: str | None = None


class BatchRerenderReq(BaseModel):
    clip_ids: list[str] | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)


class RandomizeStylesReq(BaseModel):
    rerender: bool = False


class ClipRerenderReq(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    words: list[dict[str, Any]] | None = None
    custom_subtitles: list[dict[str, Any]] | None = None


class ClipPatchReq(BaseModel):
    title: str | None = None
    hook_text: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    words: list[dict[str, Any]] | None = None
    overrides: dict[str, Any] | None = None


class OpenUrlReq(BaseModel):
    url: str


class ClipPublishReq(BaseModel):
    platforms: list[str] = Field(default_factory=lambda: ["instagram"])
    account_id: str | None = None
    title: str = ""
    caption: str = ""
    schedule_at: str | None = None


class SchedulePreviewReq(BaseModel):
    clip_ids: list[str]
    mode: str = "interval"              # interval | spread_days
    start_at: str | None = None
    min_hours: float = 5.0
    max_hours: float = 7.0
    days: float = 4.0
    active_hours_enabled: bool = True
    active_start_hour: int = 9
    active_end_hour: int = 23


class BatchReelsItemReq(BaseModel):
    clip_id: str
    scheduled_at: str | None = None
    caption: str = ""


class BatchReelsReq(BaseModel):
    items: list[BatchReelsItemReq]
    account_id: str | None = None
    caption_mode: str = "template"      # title | template | ai
    hashtags_template: str = "#reels #видео"
    force: bool = False


class TestRenderReq(BaseModel):
    clip_id: str | None = None
    source: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    start_sec: float | None = None


class AiDiagnoseReq(BaseModel):
    job_id: str | None = None
    error: str | None = None
    logs: list[str] | None = None


class AiActionReq(BaseModel):
    action_id: str
    job_id: str | None = None


class AiRepairStartReq(BaseModel):
    project_id: str | None = None
    job_id: str | None = None
    error: str | None = None
    logs: list[str] | None = None


class AiClipCopyReq(BaseModel):
    transcript: str | None = None
    style: str | None = None
    job_id: str | None = None
    clip_id: str | None = None


class WebcamDetectReq(BaseModel):
    source: str
    base_time: float | None = None
    project_id: str | None = None


class AudioTracksReq(BaseModel):
    source: str


class PresetSaveReq(BaseModel):
    name: str
    config: dict[str, Any]


class PresetUpdateReq(BaseModel):
    name: str | None = None
    config: dict[str, Any] | None = None


class BotExportProjectReq(BaseModel):
    project_id: str
    project_name: str = ""
    clip_ids: list[str] = Field(default_factory=list)
    hashtags_template: str = ""
    chat_id: str | None = None


class StreamerCreateReq(BaseModel):
    url: str
    name: str = ""
    auto_start: bool = False
    check_interval_min: int = 30
    preset: dict[str, Any] = Field(default_factory=dict)
    live_capture_minutes: int = 10
    notify_live: bool = True
    auto_capture_live: bool = False
    enabled: bool = True


class StreamerPatchReq(BaseModel):
    name: str | None = None
    url: str | None = None
    auto_start: bool | None = None
    auto_clip: bool | None = None
    check_interval_min: int | None = None
    preset: dict[str, Any] | None = None
    new_vod_found: bool | None = None
    enabled: bool | None = None
    live_capture_minutes: int | None = None
    notify_live: bool | None = None
    auto_capture_live: bool | None = None


class StreamerCheckReq(BaseModel):
    streamer_id: str | None = None


class LiveCaptureStartReq(BaseModel):
    duration_minutes: int | None = None
    live_title: str = ""


class LiveCaptureUrlReq(BaseModel):
    url: str
    duration_minutes: int = 10
    config: dict[str, Any] = Field(default_factory=dict)
    live_title: str = ""
    streamer_name: str = ""


class PrioritizeReq(BaseModel):
    force_now: bool = False


class HorizontalSourceReq(BaseModel):
    source: str = Field(min_length=1, max_length=8192)
    force_redownload: bool = Field(default=False, strict=True)


class HorizontalDraftReq(BaseModel):
    segments: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


class HorizontalExportReq(BaseModel):
    source_id: str
    segments: list[dict[str, Any]]
    merge: bool = Field(default=False, strict=True)
    stream_copy: bool = Field(default=False, strict=True)
    censor_profanity: bool = Field(default=False, strict=True)
    censor_mode: Literal["beep", "mute"] = "beep"
    banner_file: str | None = Field(default=None, max_length=255)
    banner_mode: Literal["overlay", "midroll_pause"] | None = None
    banner_timing: Literal["middle", "start", "end", "custom"] | None = None
    banner_at_sec: float | None = None
    banner_duration_sec: float | None = None
    banner_scale: float | None = Field(default=None, ge=0.1, le=1.0)
    banner_position: Literal["bottom", "top", "center", "bottom_right", "bottom_left"] | None = None
    banner_chromakey: bool = False
    banner_bg_mode: Literal["none", "green", "black", "black_screen"] | None = None
    banner_audio: bool = False


class DownloaderProbeReq(BaseModel):
    url: str


class DownloaderStartReq(BaseModel):
    url: str
    mode: str = "video"
    quality: str = "max"
    start_time: str | None = None
    end_time: str | None = None
    filename: str | None = None
    title: str | None = None
    thumbnail: str | None = None


class DownloaderOpenFolderReq(BaseModel):
    path: str | None = None


class RetentionGeneratorReq(BaseModel):
    scene: Any = "ring_escape"
    palette: Any = "cyberpunk"
    duration_sec: Any = 30.0
    fps: Any = 30
    speed: Any = "normal"
    aspect: Any = "half"
    sound_enabled: Any = True
    sound_volume: Any = 0.35
    speed_mult: Any = None
    gravity: Any = 1.0
    object_scale: Any = 1.0
    density: Any = 1.0
    trail_length: Any = 0.65
    glow_intensity: Any = 1.0
    seed: Any = None
    name: Any = None


def _tail_text_file(path: Path, max_lines: int = 120) -> str:
    if not path.is_file():
        return ""
    try:
        tail = collections.deque(maxlen=max(1, int(max_lines)))
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                tail.append(line.rstrip("\r\n"))
        return "\n".join(tail)
    except Exception as exc:
        return f"<не удалось прочитать {path.name}: {exc}>"


def _build_diagnostics_report() -> str:
    """Собирает диагностический отчёт с обязательным скрытием всех токенов и секретов."""
    import re as _re

    lines: list[str] = [
        f"boCut Studio Diagnostic Report ({datetime.now(UTC).isoformat()})",
        f"Version: {runtime.APP_VERSION} | Frozen: {bool(getattr(sys, 'frozen', False))}",
        f"OS: {platform.platform()} | Python: {platform.python_version()}",
    ]
    try:
        sysinfo = check_system()
        enc = getattr(sysinfo, "encoder", None) or ("h264_nvenc" if getattr(sysinfo, "nvenc", False) else "libx264")
        lines.append(f"FFmpeg: {sysinfo.ffmpeg} | Encoder: {enc}")
    except Exception as exc:
        lines.append(f"System check error: {exc}")

    active_proxy = network.resolve_active_proxy(probe_local=False)
    local_proxy = network.detect_local_proxy()
    lines.append(
        f"Proxy (configured): {network.mask_proxy_url(active_proxy) or 'none'} | "
        f"Local VPN port: {local_proxy or 'none'}"
    )

    for log_name, log_path in (
        ("studio.log", runtime.logs_dir() / "studio.log"),
        ("last_error.log", runtime.logs_dir() / "last_error.log"),
    ):
        tail = _tail_text_file(log_path, max_lines=100)
        if tail:
            lines.append(f"\n--- {log_name} (tail) ---")
            lines.append(tail)

    raw_report = "\n".join(lines)
    scrubbed = sanitize_diagnostic_text(raw_report)
    scrubbed = _re.sub(
        r"(TG_BOT_TOKEN|ZERNIO_API_KEY|BOCUT_API_TOKEN|OPENAI_API_KEY|GEMINI_API_KEY|API_KEY|TOKEN|PASSWORD)\s*[:=]\s*[^\s\r\n]+",
        r"\1=***",
        scrubbed,
        flags=_re.IGNORECASE,
    )
    scrubbed = _re.sub(r"\b\d{8,12}:[A-Za-z0-9_-]{20,}\b", "<TG_TOKEN_MASKED>", scrubbed)
    scrubbed = _re.sub(r"(://)([^:/@\s]+):([^/@\s]+)@", r"\1***:***@", scrubbed)
    return scrubbed


def _schedule_process_exit(app: FastAPI, delay: float = 0.8) -> None:
    """Гарантированно завершает приложение после ответа API установки обновления."""

    def _do_exit() -> None:
        callback = getattr(app.state, "shutdown_cb", None)
        if not callable(callback):
            callback = getattr(app.state, "shutdown_services", None)
        if callable(callback):
            done = threading.Event()

            def _run_callback() -> None:
                try:
                    callback()
                except Exception:
                    log.exception("Не удалось мягко завершить приложение после обновления")
                finally:
                    done.set()

            worker = threading.Thread(target=_run_callback, daemon=True, name="bocut-update-exit")
            worker.start()
            if not done.wait(timeout=8.0):
                log.warning("Мягкое завершение не уложилось в 8 с — завершаю процесс принудительно")
        # Штатный webview/uvicorn может зависнуть в трее — выходим принудительно
        # только после остановки сервисов и WAL-checkpoint БД.
        os._exit(0)

    timer = threading.Timer(delay, _do_exit)
    timer.daemon = True
    timer.start()


def _web_dist_diagnostic_html(dist_dir: Path) -> str:
    """Понятная HTML-страница вместо сырого JSON, если фронтенд не собран."""
    import html as _html

    shown = _html.escape(str(dist_dir))
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>boCut Studio — фронтенд не найден</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      background: #09090B; color: #F4F4F5; font: 15px/1.6 system-ui, Segoe UI, sans-serif; }}
    main {{ max-width: 720px; padding: 32px; border: 1px solid #2A3045; border-radius: 16px; background: #111113; }}
    h1 {{ margin: 0 0 12px; font-size: 20px; }}
    code, pre {{ font-family: Consolas, ui-monospace, monospace; color: #E4E4E7; }}
    pre {{ padding: 12px 14px; border-radius: 10px; background: #09090B; border: 1px solid #27272A; overflow-x: auto; }}
    p {{ margin: 10px 0; color: #A1A1AA; }}
  </style>
</head>
<body>
  <main>
    <h1>boCut Studio: не найден собранный интерфейс</h1>
    <p>Сервер API запущен, но по пути <code>{shown}</code> отсутствует <code>index.html</code>.
       Поэтому вместо интерфейса открылась эта диагностика.</p>
    <p>Соберите фронтенд и перезапустите приложение:</p>
    <pre>cd studio/web
npm ci
npm run build</pre>
    <p>Для сборки PyInstaller убедитесь, что <code>studio/web/dist</code> существует до запуска
       <code>pyinstaller packaging/bocut.spec</code>: спецификация падает с ошибкой, если
       <code>index.html</code> не найден, и не позволяет выпустить пустой бандл.</p>
  </main>
</body>
</html>"""


def create_app(
    db: StudioDB | None = None,
    job_manager: JobManager | None = None,
    web_dist: Path | None = None,
    tg_exporter: TgExporter | None = None,
    api_token: str | None = None,
    server_port: int | None = None,
    update_manager: core_updater.UpdateManager | None = None,
    instance_id: str | None = None,
    live_capture_manager: live_capture.LiveCaptureManager | None = None,
) -> FastAPI:
    paths.configure()
    studio_db = db or StudioDB()
    manager = job_manager or JobManager(studio_db)
    exporter = tg_exporter or TgExporter(studio_db)
    horizontal_jobs = horizontal.HorizontalManager(studio_db.db_path.parent)
    updater = update_manager or core_updater.UpdateManager()
    live_captures = live_capture_manager or live_capture.LiveCaptureManager(studio_db, manager)

    def _streamer_poll_busy() -> bool:
        try:
            busy = bool(manager.is_busy()) if hasattr(manager, "is_busy") else (
                getattr(manager, "_active_project_id", None) is not None
            )
        except Exception:
            busy = False
        if not busy:
            try:
                busy = bool(live_captures.has_active())
            except Exception:
                busy = False
        return busy

    poller = streamers.StreamerPoller(
        studio_db,
        manager,
        is_busy=_streamer_poll_busy,
        live_capture=live_captures,
    )
    dist_dir = Path(web_dist) if web_dist is not None else runtime.web_dist_dir()
    launch_instance_id = str(
        instance_id if instance_id is not None else os.environ.get("BOCUT_INSTANCE_ID") or ""
    ).strip()
    resolved_token = server_auth.resolve_api_token(api_token)
    eff_port = server_port
    if eff_port is None:
        raw_port = (os.environ.get("STUDIO_PORT") or "").strip()
        if raw_port.isdigit() and int(raw_port) > 0:
            eff_port = int(raw_port)

    # Фоновые генераторы залипалок (Retention Generator 2.0)
    ret_gen_lock = threading.Lock()
    ret_gen_jobs: dict[str, dict[str, Any]] = {}
    ret_gen_preview_cache: collections.OrderedDict[str, bytes] = collections.OrderedDict()
    ret_gen_preview_sem = threading.BoundedSemaphore(2)

    # Фоновые задачи «Починки с ИИ» (удалённая диагностика из Telegram-бота)
    ai_repair_lock = threading.Lock()
    ai_repair_jobs: dict[str, dict[str, Any]] = {}

    def _ai_repair_public(job: dict[str, Any]) -> dict[str, Any]:
        result = {
            "title": str(job.get("title") or ""),
            "explanation": str(job.get("explanation") or ""),
            "actions": list(job.get("actions") or []),
            "action_items": list(job.get("action_items") or []),
            "remaining": job.get("remaining"),
            "limit": job.get("limit"),
        }
        return {
            "job_id": str(job.get("job_id") or ""),
            "status": str(job.get("status") or "running"),
            "running": str(job.get("status") or "running") == "running",
            "project_id": str(job.get("project_id") or ""),
            "project_title": str(job.get("project_title") or ""),
            "error_text": str(job.get("error_text") or ""),
            "title": result["title"],
            "explanation": result["explanation"],
            "actions": result["actions"],
            "action_items": result["action_items"],
            "remaining": result["remaining"],
            "limit": result["limit"],
            "error": str(job.get("error") or ""),
            "created_at": job.get("created_at"),
            "finished_at": job.get("finished_at"),
            "result": result,
        }

    def _ai_repair_worker(job_id: str) -> None:
        with ai_repair_lock:
            job = ai_repair_jobs.get(job_id)
            if job is None:
                return
            job_copy = dict(job)
        try:
            proj_ctx = None
            pid_ctx = str(job_copy.get("project_id") or "").strip()
            if pid_ctx:
                try:
                    proj_ctx = studio_db.get_project(pid_ctx)
                except Exception:
                    proj_ctx = None
            res = ai_assistant.diagnose_error(
                str(job_copy.get("error_text") or ""),
                list(job_copy.get("logs") or []),
                json.dumps(_ai_system_info(proj_ctx), ensure_ascii=False),
                app_version=runtime.APP_VERSION,
                proxy_url=_ai_proxy_url(),
            )
            actions = [str(a).strip() for a in (res.get("actions") or []) if str(a).strip()]
            action_items = _ai_action_items(actions)
            with ai_repair_lock:
                cur = ai_repair_jobs.get(job_id)
                if cur is not None:
                    cur["status"] = "done"
                    cur["title"] = str(res.get("title") or "Не удалось определить причину").strip()
                    cur["explanation"] = str(res.get("explanation") or "").strip()
                    cur["actions"] = actions
                    cur["action_items"] = action_items
                    cur["remaining"] = res.get("remaining")
                    cur["limit"] = res.get("limit")
                    cur["error"] = ""
                    cur["finished_at"] = time.time()
        except Exception as exc:
            with ai_repair_lock:
                cur = ai_repair_jobs.get(job_id)
                if cur is not None:
                    cur["status"] = "error"
                    cur["error"] = str(exc)[:400] or exc.__class__.__name__
                    cur["finished_at"] = time.time()

    def _retgen_has_active() -> bool:
        with ret_gen_lock:
            return any(j.get("status") == "running" for j in ret_gen_jobs.values())

    def _retgen_cancel_all(timeout: float = 3.0) -> None:
        with ret_gen_lock:
            active = [j for j in ret_gen_jobs.values() if j.get("status") == "running"]
        deadline = time.monotonic() + max(0.0, float(timeout))
        for job in active:
            ev = job.get("cancel_event")
            if ev is not None:
                try:
                    ev.set()
                except Exception:
                    pass
        for job in active:
            thread = job.get("thread")
            if thread is not None and thread.is_alive():
                remaining = max(0.0, deadline - time.monotonic())
                if remaining > 0.0:
                    thread.join(timeout=remaining)

    def _retgen_public_job(job: dict[str, Any]) -> dict[str, Any]:
        return {
            "job_id": str(job.get("job_id") or ""),
            "status": str(job.get("status") or "running"),
            "progress": int(max(0.0, min(100.0, float(job.get("progress") or 0.0)))),
            "scene": str(job.get("scene") or ""),
            "palette": str(job.get("palette") or ""),
            "duration_sec": float(job.get("duration_sec") or 0.0),
            "fps": int(job.get("fps") or 30),
            "speed": str(job.get("speed") or "normal"),
            "aspect": str(job.get("aspect") or "half"),
            "sound_enabled": bool(job.get("sound_enabled", True)),
            "sound_volume": float(job.get("sound_volume") or 0.0),
            "speed_mult": float(job.get("speed_mult") or 1.0),
            "gravity": float(job.get("gravity") or 1.0),
            "object_scale": float(job.get("object_scale") or 1.0),
            "density": float(job.get("density") or 1.0),
            "trail_length": float(job.get("trail_length") if job.get("trail_length") is not None else 0.65),
            "glow_intensity": float(job.get("glow_intensity") if job.get("glow_intensity") is not None else 1.0),
            "seed": job.get("seed"),
            "name": str(job.get("name") or ""),
            "path": str(job.get("path") or ""),
            "url": str(job.get("url") or ""),
            "error": str(job.get("error") or ""),
            "created_at": job.get("created_at"),
            "finished_at": job.get("finished_at"),
            "retentions": job.get("retentions") or [],
        }

    def _retgen_worker(job_id: str) -> None:
        with ret_gen_lock:
            job = ret_gen_jobs.get(job_id)
            if job is None:
                return
            job_copy = dict(job)
        target = Path(str(job_copy["target_path"]))
        try:
            try:
                sysinfo = check_system()
                ffmpeg_bin = str(sysinfo.ffmpeg)
            except Exception as exc:
                raise RuntimeError(f"FFmpeg не найден: {exc}") from exc

            def _on_progress(value: float) -> None:
                with ret_gen_lock:
                    cur = ret_gen_jobs.get(job_id)
                    if cur is not None and cur.get("status") == "running":
                        cur["progress"] = max(float(cur.get("progress") or 0.0), float(value))

            retention_generator.render_scene_video(
                str(job_copy["scene"]),
                str(job_copy["palette"]),
                target,
                duration_sec=float(job_copy["duration_sec"]),
                fps=int(job_copy["fps"]),
                speed=str(job_copy["speed"]),
                aspect=str(job_copy["aspect"]),
                sound_enabled=bool(job_copy["sound_enabled"]),
                sound_volume=float(job_copy["sound_volume"]),
                seed=job_copy.get("seed"),
                speed_mult=job_copy.get("speed_mult"),
                gravity=float(job_copy.get("gravity") if job_copy.get("gravity") is not None else 1.0),
                object_scale=float(
                    job_copy.get("object_scale") if job_copy.get("object_scale") is not None else 1.0
                ),
                density=float(job_copy.get("density") if job_copy.get("density") is not None else 1.0),
                trail_length=float(
                    job_copy.get("trail_length") if job_copy.get("trail_length") is not None else 0.65
                ),
                glow_intensity=float(
                    job_copy.get("glow_intensity") if job_copy.get("glow_intensity") is not None else 1.0
                ),
                ffmpeg=ffmpeg_bin,
                cancel_event=job_copy.get("cancel_event"),
                progress_cb=_on_progress,
            )
            cancel_ev = job_copy.get("cancel_event")
            if cancel_ev is not None and cancel_ev.is_set():
                raise retention_generator.RetentionGenerationCancelled("Генерация отменена")
            items = paths.scan_retentions()
            with ret_gen_lock:
                cur = ret_gen_jobs.get(job_id)
                if cur is not None:
                    if cancel_ev is not None and cancel_ev.is_set():
                        cur["status"] = "cancelled"
                        cur["error"] = "Генерация отменена"
                        cur["finished_at"] = time.time()
                        return
                    cur["status"] = "done"
                    cur["progress"] = 100.0
                    cur["name"] = target.name
                    cur["path"] = str(target)
                    cur["url"] = f"/api/retentions/{target.name}"
                    cur["error"] = ""
                    cur["retentions"] = items
                    cur["finished_at"] = time.time()
        except retention_generator.RetentionGenerationCancelled:
            retention_generator.cleanup_partial_outputs(target)
            paths.cleanup_retention_parts(target)
            with ret_gen_lock:
                cur = ret_gen_jobs.get(job_id)
                if cur is not None:
                    cur["status"] = "cancelled"
                    cur["error"] = "Генерация отменена"
                    cur["finished_at"] = time.time()
        except Exception as exc:
            retention_generator.cleanup_partial_outputs(target)
            paths.cleanup_retention_parts(target)
            with ret_gen_lock:
                cur = ret_gen_jobs.get(job_id)
                if cur is not None:
                    cur["status"] = "error"
                    cur["error"] = str(exc)
                    cur["finished_at"] = time.time()

    shutdown_lock = threading.Lock()
    shutdown_started = threading.Event()
    bot_lock = threading.Lock()

    def _shutdown_services() -> None:
        # WebView и lifespan могут завершаться параллельно. Оба ждут checkpoint.
        with shutdown_lock:
            if shutdown_started.is_set():
                return
            shutdown_started.set()
            _stop_services()

    def _stop_services() -> None:
        """Штатно гасит фоновые сервисы, worker, экспортёр и чекпоинтит SQLite WAL."""
        try:
            stop_bot()
        except Exception:
            log.exception("shutdown: ошибка остановки Telegram-бота")
        try:
            poller.stop()
        except Exception:
            log.exception("shutdown: ошибка остановки streamer poller")
        try:
            if hasattr(exporter, "stop_all"):
                exporter.stop_all(timeout=3.0)
        except Exception:
            log.exception("shutdown: ошибка остановки TgExporter")
        try:
            from studio.server import media_loader

            media_loader.stop_all_downloads(wait_timeout=3.0)
        except Exception:
            log.exception("shutdown: ошибка остановки media_loader")
        try:
            horizontal_jobs.shutdown()
        except Exception:
            log.exception("shutdown: ошибка остановки горизонтальной нарезки")
        try:
            _retgen_cancel_all(timeout=3.0)
        except Exception:
            log.exception("shutdown: ошибка остановки генераторов залипалок")
        try:
            live_captures.stop_all(timeout=5.0)
        except Exception:
            log.exception("shutdown: ошибка остановки захватов эфира")
        try:
            if hasattr(manager, "stop_all_active_processes"):
                manager.stop_all_active_processes()
        except Exception:
            log.exception("shutdown: ошибка остановки активных процессов")
        try:
            if hasattr(manager, "stop"):
                stop_fn = manager.stop
                if callable(stop_fn):
                    stop_fn(timeout=5.0)
        except Exception:
            log.exception("shutdown: ошибка остановки JobManager")
        try:
            if hasattr(studio_db, "checkpoint"):
                studio_db.checkpoint("TRUNCATE")
            elif hasattr(studio_db, "close"):
                studio_db.close()
        except Exception:
            log.exception("shutdown: ошибка checkpoint/close БД")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if sys.platform.startswith("win"):
            try:
                import asyncio

                loop = asyncio.get_running_loop()
                prev_handler = loop.get_exception_handler()

                def _win_exc_handler(lp, context):
                    exc = context.get("exception")
                    if (
                        isinstance(exc, ConnectionResetError)
                        and getattr(exc, "winerror", None) == 10054
                        and "_ProactorBasePipeTransport" in str(context.get("message", "") or context.get("handle", ""))
                    ):
                        return
                    if prev_handler is not None:
                        prev_handler(lp, context)
                    else:
                        lp.default_exception_handler(context)

                loop.set_exception_handler(_win_exc_handler)
            except Exception:
                pass
        try:
            active_keys = manager.active_source_cache_keys() if hasattr(manager, "active_source_cache_keys") else set()
            source_cache.cleanup_source_cache(active_keys=active_keys if isinstance(active_keys, set) else set())
        except Exception:
            pass
        poller.start()
        try:
            yield
        finally:
            _shutdown_services()

    app = FastAPI(title="boCut Studio API", version=runtime.APP_VERSION, lifespan=lifespan)
    app.state.shutdown_services = _shutdown_services

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        if not server_auth.is_valid_local_host(request.headers.get("host")):
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})

        path = request.url.path or "/"
        is_api = path == "/api" or path.startswith("/api/")
        if is_api:
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Forbidden"})
            if request.method.upper() != "OPTIONS":
                hdr_ok = server_auth.verify_token(request.headers.get("x-api-token"), resolved_token)
                cookie_ok = (
                    server_auth.is_cookie_media_route(request.method, path)
                    and server_auth.verify_token(request.cookies.get(server_auth.SESSION_COOKIE_NAME), resolved_token)
                )
                if not (hdr_ok or cookie_ok):
                    return JSONResponse(status_code=401, content={"detail": "Unauthorized"})

        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=server_auth.build_allowed_origins(eff_port),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-API-Token"],
    )
    app.state.api_token = resolved_token
    app.state.instance_id = launch_instance_id
    app.state.db = studio_db
    app.state.jobs = manager
    app.state.updater = updater
    app.state.tg_exporter = exporter
    app.state.horizontal = horizontal_jobs
    app.state.streamer_poller = poller
    app.state.bot_proc = None
    app.state.bot_log = None
    app.state.server_port = eff_port
    app.state.studio_port = eff_port
    app.state.live_capture = live_captures
    app.state.live_capture_manager = live_captures

    @app.post("/api/auth/session")
    def create_auth_session() -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            key=server_auth.SESSION_COOKIE_NAME,
            value=resolved_token,
            httponly=True,
            samesite="strict",
            path="/api",
        )
        return resp

    # --------------------------------------------------------------- health
    @app.get("/api/ping")
    def ping() -> dict:
        return {"ok": True, "app_version": runtime.APP_VERSION}

    @app.get("/api/health")
    def health(refresh_hw: bool = False) -> dict:
        sysinfo = None
        ffmpeg_err = ""
        try:
            sysinfo = check_system(force_refresh=refresh_hw)
        except TypeError:
            sysinfo = check_system()
        except SystemCheckError as exc:
            ffmpeg_err = str(exc)

        hw = getattr(sysinfo, "hardware", None)
        if hw is None and sysinfo is not None:
            try:
                hw = hardware.detect_hardware(sysinfo.ffmpeg, force_refresh=refresh_hw)
            except Exception:
                hw = None
        hw_dict = hardware.hardware_to_dict(hw) if hw is not None else None
        active_encoder = (
            hw_dict["plan"]["encoder"]
            if hw_dict is not None
            else (sysinfo.encoder if sysinfo else "none")
        )
        encoder_badge = (
            hardware.ENCODER_BADGES.get(active_encoder, active_encoder)
            if sysinfo
            else "CPU"
        )

        zernio = shutil.which("zernio")
        zernio_ok = publisher.is_configured()
        js_runtime = downloader.detect_js_runtime()
        try:
            free_storage_gb = round(paths.free_gb(paths.STORAGE_ROOT), 2)
        except OSError:
            free_storage_gb = 0.0
        sys_drive = Path(PROJECT_ROOT.drive + "/") if PROJECT_ROOT.drive else PROJECT_ROOT
        try:
            free_system_gb = round(paths.free_gb(sys_drive), 2)
        except OSError:
            free_system_gb = 0.0

        ytdlp_ver = downloader.get_ytdlp_version()

        bot_proc = app.state.bot_proc
        bot_running = bool(bot_proc is not None and bot_proc.poll() is None)
        yt_auth = youtube_auth.youtube_auth_status()
        needs_onboarding = (
            not (os.environ.get("STORAGE_ROOT") or "").strip()
            and (os.environ.get("ONBOARDING_DONE") or "").strip() != "1"
        )

        return {
            "ok": True,
            "app_version": runtime.APP_VERSION,
            "instance_id": app.state.instance_id,
            "frozen": runtime.is_frozen(),
            "needs_onboarding": needs_onboarding,
            "youtube_auth_ok": yt_auth["youtube_auth_ok"],
            "youtube_auth": yt_auth,
            "ffmpeg_ok": sysinfo is not None,
            "ffmpeg_path": sysinfo.ffmpeg if sysinfo else "",
            "ffmpeg_error": ffmpeg_err,
            "nvenc": bool(sysinfo and sysinfo.nvenc),
            "encoder": active_encoder,
            "encoder_badge": encoder_badge,
            "hardware": hw_dict,
            "whisper_backend": (os.environ.get("WHISPER_BACKEND") or "auto").strip().lower() or "auto",
            "js_runtime": js_runtime,
            "ytdlp_version": ytdlp_ver,
            "zernio_ok": zernio_ok,
            "zernio_key_set": bool(publisher.get_api_key()),
            "zernio_path": zernio or "",
            "bot_running": bot_running,
            "storage_root": str(paths.STORAGE_ROOT),
            "output_dir": str(paths.OUTPUT_DIR),
            "free_storage_gb": free_storage_gb,
            "free_system_gb": free_system_gb,
            "ai_enabled": ai_assistant.is_enabled(),
            "ai_proxy_url": network.mask_proxy_url(
                ai_assistant.resolve_proxy_url(os.environ.get("AI_PROXY_URL"))
            ),
        }

    # ------------------------------------------------------------- projects
    def _queue_snapshot() -> dict[str, Any]:
        if hasattr(manager, "get_queue_snapshot"):
            snap = manager.get_queue_snapshot()
            if isinstance(snap, dict):
                return snap
        return {"queue_total": 0, "blocking_job": None, "queued_jobs": []}

    def _enrich_proj(proj: dict, snap: dict[str, Any] | None = None) -> dict:
        if hasattr(manager, "enrich_project"):
            enriched = manager.enrich_project(proj, snap)
            if isinstance(enriched, dict):
                return enriched
        out = dict(proj)
        out.setdefault("queue_position", 0 if proj.get("status") == "running" else (1 if proj.get("status") == "queued" else None))
        out.setdefault("queue_total", 0)
        out.setdefault("blocking_job", None)
        return out

    def _validate_retention_or_400(cfg: dict) -> None:
        try:
            validate_retention_config(cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _validate_overlay_or_400(cfg: dict) -> None:
        try:
            validate_overlay_config(cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _effective_clip_config(
        clip: dict,
        proj: dict | None,
        extra_overrides: dict[str, Any] | None = None,
    ) -> dict:
        base = dict((proj or {}).get("config") or {})
        ov = dict(clip.get("overrides") or {})
        if extra_overrides:
            for k, v in extra_overrides.items():
                if v is not None or k in (
                    "subtitle_y_pct", "overlay_image_path", "overlay_start", "overlay_end",
                    "music_file", "hf_overlay_events", "screen_region",
                ):
                    ov[k] = v
        return merge_studio_config(base, ov)

    @app.get("/api/jobs")
    @app.get("/api/projects")
    def list_projects() -> dict:
        snap = _queue_snapshot()
        items = [_enrich_proj(p, snap) for p in studio_db.list_projects()]
        return {
            "projects": items,
            "jobs": items,
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    @app.post("/api/jobs/clear-queue")
    @app.post("/api/projects/clear-queue")
    def clear_queue() -> dict:
        cleared = manager.clear_queued_jobs() if hasattr(manager, "clear_queued_jobs") else []
        snap = _queue_snapshot()
        items = [_enrich_proj(p, snap) for p in studio_db.list_projects()]
        return {
            "ok": True,
            "cleared": len(cleared),
            "cleared_ids": cleared,
            "projects": items,
            "jobs": items,
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    @app.post("/api/projects")
    def create_project(req: ProjectCreateReq) -> dict:
        src = req.source.strip()
        if not src:
            raise HTTPException(status_code=400, detail="Укажите ссылку или путь к видеофайлу")
        is_url = src.lower().startswith(("http://", "https://"))
        if is_url:
            try:
                src = downloader.normalize_platform_url(src)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        cfg = merge_studio_config({}, req.config or {})
        _validate_retention_or_400(cfg)
        _validate_overlay_or_400(cfg)
        banner_raw = str(cfg.get("banner_file") or "").strip()
        if banner_raw:
            banner_resolved = paths.resolve_banner_file(banner_raw)
            suspicious = (
                Path(banner_raw).is_absolute()
                or "/" in banner_raw
                or "\\" in banner_raw
                or ".." in Path(banner_raw).parts
                or ":" in banner_raw
            )
            if suspicious:
                allowed_roots: list[Path] = []
                for d in paths.banner_search_dirs():
                    try:
                        allowed_roots.append(d.resolve())
                    except OSError:
                        continue
                try:
                    resolved_b = banner_resolved.resolve() if banner_resolved else None
                except OSError:
                    resolved_b = None
                if resolved_b is None or not any(resolved_b.is_relative_to(root) for root in allowed_roots):
                    raise HTTPException(
                        status_code=400,
                        detail="Баннер должен находиться в папке баннеров Studio.",
                    )
        music_raw = str(cfg.get("music_file") or "").strip()
        if music_raw:
            try:
                mp = Path(music_raw)
                if mp.is_absolute():
                    if paths.resolve_music_path(music_raw, must_exist=True) is None:
                        raise ValueError("Музыкальный файл должен находиться в папке музыки Studio.")
                else:
                    paths.validate_music_filename(music_raw)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        overlay_raw = str(cfg.get("overlay_image_path") or "").strip()
        if overlay_raw:
            try:
                op = Path(overlay_raw).resolve()
                roots = [
                    runtime.user_data_dir(),
                    runtime.app_dir(),
                    paths.STORAGE_ROOT,
                    paths.OUTPUT_DIR,
                    paths.projects_root_dir(),
                ]
                allowed_overlay = False
                for root in roots:
                    try:
                        if op.is_relative_to(Path(root).resolve()):
                            allowed_overlay = True
                            break
                    except OSError:
                        continue
                if not allowed_overlay:
                    raise ValueError("Картинка оверлея должна находиться в папке проекта или данных Studio.")
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            time_range.normalize_time_range(cfg.get("range_start"), cfg.get("range_end"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        source_mode = str(cfg.get("source_mode") or "video")
        if source_mode == "movies" and is_url:
            raise HTTPException(status_code=400, detail="В режиме «Фильмы» выберите локальный видеофайл с ПК")
        if not is_url and not Path(src).is_file():
            raise HTTPException(status_code=400, detail=f"Файл не найден: {src}")
        problems = paths.check_free_space()
        if problems:
            raise HTTPException(status_code=400, detail="; ".join(problems))

        raw_title = (req.title or "").strip()
        probe_done = threading.Event()
        probe_meta: dict[str, Any] = {}
        if raw_title:
            desired_title = paths.sanitize_windows_name(raw_title, max_len=65)
        else:
            if is_url:
                def _bg_probe() -> None:
                    try:
                        m = downloader.probe_media_metadata(src, timeout=6.0)
                        if isinstance(m, dict):
                            probe_meta.update(m)
                    except Exception:
                        pass
                    finally:
                        probe_done.set()

                threading.Thread(target=_bg_probe, daemon=True, name="studio-meta-probe").start()
                probe_done.wait(timeout=0.35)
            desired_title = paths.build_project_title(src, probe_meta, is_url=is_url, max_len=65)
        existing_titles = [p.get("title", "") for p in studio_db.list_projects()]
        unique_title = paths.unique_project_name(desired_title, existing_titles, max_len=65)
        proj_dir = paths.allocate_project_dir(unique_title)
        project = studio_db.create_project(
            title=unique_title[:120],
            source_url_or_path=src,
            source_mode=source_mode,
            config=cfg,
            output_dir=str(proj_dir),
        )
        if is_url and not raw_title and not probe_done.is_set():
            pid = project["id"]
            initial_title = unique_title[:120]

            def _bg_update_title() -> None:
                if probe_done.wait(timeout=7.0) and probe_meta:
                    cur = studio_db.get_project(pid)
                    if cur and cur.get("title") == initial_title:
                        better = paths.build_project_title(src, probe_meta, is_url=True, max_len=65)
                        if better and better != initial_title:
                            others = [p.get("title", "") for p in studio_db.list_projects() if p.get("id") != pid]
                            studio_db.update_project(pid, title=paths.unique_project_name(better, others, max_len=65)[:120])

            threading.Thread(target=_bg_update_title, daemon=True, name="studio-title-sync").start()
        manager.enqueue_project(project["id"])
        snap = _queue_snapshot()
        enriched = _enrich_proj(studio_db.get_project(project["id"]) or project, snap)
        return {
            "project": enriched,
            "clips": [],
            "queue_position": enriched.get("queue_position"),
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    @app.patch("/api/projects/{project_id}")
    def patch_project(project_id: str, req: ProjectPatchReq) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        clean_title = paths.sanitize_windows_name(req.title, max_len=120, fallback="")
        if not clean_title:
            raise HTTPException(status_code=400, detail="Название проекта не может быть пустым")
        updated = studio_db.update_project(project_id, title=clean_title)
        return {"project": _enrich_proj(updated or proj)}

    @app.post("/api/jobs/{project_id}/prioritize")
    @app.post("/api/projects/{project_id}/prioritize")
    def prioritize_project(project_id: str, req: PrioritizeReq | None = Body(default=None)) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        force_now = bool(req.force_now) if req is not None else False
        try:
            if force_now:
                updated = manager.run_now(project_id)
            else:
                updated = manager.move_to_front(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Проект не найден")
        snap = _queue_snapshot()
        return {
            "ok": True,
            "force_now": force_now,
            "project": _enrich_proj(updated, snap),
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    @app.post("/api/jobs/{project_id}/resume")
    @app.post("/api/projects/{project_id}/resume")
    @app.post("/api/jobs/{project_id}/restart")
    @app.post("/api/projects/{project_id}/restart")
    def resume_project(project_id: str, req: ResumeReq | None = Body(default=None)) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        if proj["status"] in ("queued", "running", "downloading", "transcribing", "rendering"):
            raise HTTPException(status_code=400, detail="Проект уже выполняется")
        restart = bool(req.restart) if req is not None else False
        updated = manager.resume_project(project_id, restart=restart)
        snap = _queue_snapshot()
        enriched = _enrich_proj(updated or proj, snap)
        return {"ok": True, "resumed": True, "restart": restart, "project": enriched}

    @app.get("/api/jobs/{project_id}")
    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        raw_logs = manager.get_logs(project_id) if hasattr(manager, "get_logs") else []
        logs = raw_logs if isinstance(raw_logs, list) else []
        snap = _queue_snapshot()
        enriched = _enrich_proj(proj, snap)
        raw_batch = manager.get_batch_rerender_status(project_id) if hasattr(manager, "get_batch_rerender_status") else None
        batch_rerender = raw_batch if isinstance(raw_batch, dict) else None
        return {
            "project": enriched,
            "clips": studio_db.list_clips(project_id),
            "logs": logs,
            "batch_rerender": batch_rerender,
            "queue_position": enriched.get("queue_position"),
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    @app.post("/api/projects/{project_id}/randomize-styles")
    def randomize_project_styles(
        project_id: str,
        req: RandomizeStylesReq | None = Body(default=None),
    ) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        clips = studio_db.list_clips(project_id)
        if not clips:
            raise HTTPException(status_code=400, detail="В проекте нет клипов для смены стиля")
        fonts = list(SUBTITLE_FONTS)
        styles = style_randomizer.pick_text_style_sequence(len(clips), fonts=fonts)
        updated_clips: list[dict] = []
        for clip, style in zip(clips, styles):
            merged_ov = style_randomizer.apply_text_style(clip.get("overrides"), style)
            updated = studio_db.update_clip(clip["id"], overrides=merged_ov)
            if updated:
                updated_clips.append(updated)
        result: dict[str, Any] = {
            "ok": True,
            "updated": len(updated_clips),
            "clips": updated_clips,
            "styles": styles,
            "rerender": False,
        }
        if req is not None and req.rerender:
            try:
                batch = manager.start_batch_rerender(project_id)
            except KeyError:
                raise HTTPException(status_code=404, detail="Проект не найден")
            except (ValueError, FileNotFoundError) as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except RuntimeError as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            result["rerender"] = True
            result["batch"] = batch
        return result

    @app.post("/api/projects/{project_id}/rerender-all")
    def rerender_all_clips(project_id: str, req: BatchRerenderReq | None = Body(default=None)) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        clip_ids = req.clip_ids if req is not None else None
        overrides = req.overrides if req is not None else {}
        proj = studio_db.get_project(project_id) or {}
        effective_cfg = merge_studio_config(proj.get("config") or {}, overrides)
        _validate_retention_or_400(effective_cfg)
        _validate_overlay_or_400(effective_cfg)
        try:
            batch = manager.start_batch_rerender(
                project_id,
                clip_ids=clip_ids,
                overrides=overrides,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Проект не найден")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return {"ok": True, "batch": batch}

    @app.get("/api/projects/{project_id}/rerender-all/status")
    def rerender_all_status(project_id: str) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        st = manager.get_batch_rerender_status(project_id) if hasattr(manager, "get_batch_rerender_status") else None
        return {"batch": st if isinstance(st, dict) else None}

    @app.post("/api/projects/{project_id}/rerender-all/cancel")
    def cancel_rerender_all(project_id: str) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        cancelled = manager.cancel_batch_rerender(project_id) if hasattr(manager, "cancel_batch_rerender") else False
        st = manager.get_batch_rerender_status(project_id) if hasattr(manager, "get_batch_rerender_status") else None
        return {"ok": True, "cancelled": bool(cancelled), "batch": st if isinstance(st, dict) else None}

    @app.post("/api/jobs/{project_id}/cancel")
    @app.post("/api/projects/{project_id}/cancel")
    def cancel_project(project_id: str) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        cancelled = manager.cancel_project(project_id)
        snap = _queue_snapshot()
        p = studio_db.get_project(project_id)
        return {
            "cancelled": cancelled,
            "project": _enrich_proj(p, snap) if p else None,
            "queue_total": snap["queue_total"],
            "blocking_job": snap["blocking_job"],
            "queued_jobs": snap["queued_jobs"],
        }

    def _allowed_open_roots() -> list[Path]:
        return [
            runtime.user_data_dir(),
            runtime.user_data_dir() / "storage",
            runtime.default_storage_root(),
            paths.STORAGE_ROOT,
            paths.OUTPUT_DIR,
            paths.projects_root_dir(),
            source_cache.source_cache_dir(),
            studio_db.db_path.parent,
        ]

    def _is_within_roots(target: Path, roots: list[Path]) -> bool:
        try:
            resolved = target.resolve(strict=False)
        except OSError:
            return False
        for root in roots:
            try:
                r_res = root.resolve(strict=False)
                if resolved == r_res or resolved.is_relative_to(r_res):
                    return True
            except OSError:
                continue
        return False

    @app.post("/api/projects/{project_id}/open-folder")
    def open_project_folder(project_id: str, req: OpenFolderReq | None = Body(default=None)) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        roots = _allowed_open_roots()

        if req is not None and req.path is not None and req.path.strip():
            raw_req = req.path.strip()
            req_p = Path(raw_req)
            if ".." in req_p.parts:
                raise HTTPException(status_code=403, detail="Доступ к указанному пути запрещён")
            cand = req_p if req_p.is_absolute() else (runtime.user_data_dir() / req_p)
            if not _is_within_roots(cand, roots):
                raise HTTPException(status_code=403, detail="Доступ к указанному пути запрещён")

        target: Path | None = None
        raw_out = str(proj.get("output_dir") or "").strip()
        if raw_out:
            proj_dir = paths.resolve_project_dir(raw_out, project_id)
            if not _is_within_roots(proj_dir, roots):
                raise HTTPException(status_code=403, detail="Путь проекта вне разрешённых директорий")
            target = paths.resolve_open_folder_target(proj_dir)
        else:
            proj_dir = paths.resolve_project_dir("", project_id)
            if _is_within_roots(proj_dir, roots):
                target = paths.resolve_open_folder_target(proj_dir)

        # Главный fallback для старых проектов: первый существующий mp4_path из таблицы clips
        if target is None:
            for clip in studio_db.list_clips(project_id):
                raw_mp4 = str(clip.get("mp4_path") or "").strip()
                if not raw_mp4:
                    continue
                mp4_p = Path(raw_mp4)
                if not mp4_p.is_absolute():
                    mp4_p = runtime.user_data_dir() / mp4_p
                if mp4_p.is_file() and _is_within_roots(mp4_p.parent, roots):
                    target = mp4_p.parent
                    break

        if target is None or not target.is_dir():
            log.warning("open-folder: папка проекта %s не найдена (output_dir=%r)", project_id, raw_out)
            raise HTTPException(
                status_code=404,
                detail="Папка проекта не найдена на диске (возможно, была перемещена или удалена)",
            )
        try:
            norm_path = runtime.open_folder_native(target)
        except Exception as exc:
            log.exception("open-folder: ошибка открытия папки %s для %s", target, project_id)
            raise HTTPException(status_code=500, detail=f"Не удалось открыть папку: {exc}")
        log.info("open-folder: project_id=%s opened_path=%s", project_id, norm_path)
        return {"ok": True, "folder": norm_path, "opened_path": norm_path}

    @app.post("/api/clips/{clip_id}/reveal")
    def reveal_clip_file(clip_id: str) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        raw_mp4 = str(clip.get("mp4_path") or "").strip()
        if not raw_mp4:
            log.warning("reveal: у клипа %s пустой mp4_path", clip_id)
            raise HTTPException(status_code=404, detail="Файл клипа ещё не создан")
        mp4 = Path(raw_mp4)
        if not mp4.is_absolute():
            mp4 = runtime.user_data_dir() / mp4
        if not _is_within_roots(mp4, _allowed_open_roots()):
            log.warning("reveal: запрещённый путь для clip_id=%s path=%s", clip_id, mp4)
            raise HTTPException(status_code=403, detail="Путь клипа вне разрешённых директорий")
        if not mp4.is_file():
            log.warning("reveal: файл не найден clip_id=%s path=%s", clip_id, mp4)
            raise HTTPException(status_code=404, detail="Файл клипа не найден на диске")
        try:
            norm_path = runtime.reveal_file_native(mp4)
        except Exception as exc:
            log.exception("reveal: ошибка открытия %s для clip_id=%s", mp4, clip_id)
            raise HTTPException(status_code=500, detail=f"Не удалось открыть файл в папке: {exc}")
        log.info("reveal: clip_id=%s opened_path=%s", clip_id, norm_path)
        return {"ok": True, "path": norm_path, "opened_path": norm_path}

    @app.get("/api/error-report")
    @app.get("/api/projects/{project_id}/error-report")
    def get_error_report(project_id: str | None = None) -> dict:
        proj = studio_db.get_project(project_id) if project_id else None
        hw_summary = "CPU"
        try:
            hw = hardware.detect_hardware(force_refresh=False)
            perf_mode = hardware.get_performance_mode()
            plan = hardware.resolve_execution_plan(hw, mode=perf_mode)
            hw_summary = f"{plan.summary} (encoder={plan.encoder}, whisper={plan.whisper_device}/{plan.whisper_compute})"
        except Exception:
            pass

        raw_proxy = downloader._system_proxy() or ""
        if raw_proxy:
            try:
                pu = urlparse(raw_proxy)
                host = pu.hostname or "proxy"
                port_s = f":{pu.port}" if pu.port else ""
                proxy_status = f"active ({pu.scheme or 'http'}://{host}{port_s})"
            except Exception:
                proxy_status = "active"
        else:
            proxy_status = "direct (no system proxy)"

        logs_tail: list[str] = []
        if project_id and hasattr(manager, "get_logs"):
            raw_logs = manager.get_logs(project_id)
            if isinstance(raw_logs, list):
                logs_tail = [sanitize_diagnostic_text(str(x)) for x in raw_logs[-30:]]
        if not logs_tail:
            studio_log = runtime.logs_dir() / "studio.log"
            if studio_log.is_file():
                try:
                    lines = studio_log.read_text(encoding="utf-8", errors="replace").splitlines()
                    logs_tail = [sanitize_diagnostic_text(ln) for ln in lines[-30:]]
                except OSError:
                    pass

        tb_text = ""
        last_err_file = runtime.logs_dir() / "last_error.log"
        if last_err_file.is_file():
            try:
                tb_text = sanitize_diagnostic_text(
                    last_err_file.read_text(encoding="utf-8", errors="replace")
                )[-3500:]
            except OSError:
                pass

        mode_str = (
            f"{proj.get('source_mode') or 'video'} / {(proj.get('config') or {}).get('mode') or '-'}"
            if proj
            else "-"
        )
        err_short = str((proj or {}).get("error_text") or "")
        report_lines = [
            f"boCut Studio v{runtime.APP_VERSION} ({'frozen .exe' if runtime.is_frozen() else 'dev'})",
            f"OS: {platform.platform()}",
            f"Профиль GPU/CPU: {hw_summary}",
            f"Прокси/VPN: {proxy_status}",
            f"Режим: {mode_str}",
        ]
        if err_short:
            report_lines.append(f"Ошибка: {sanitize_diagnostic_text(err_short)}")
        if logs_tail:
            report_lines.append("\n--- Последние строки лога ---")
            report_lines.extend(logs_tail[-30:])
        if tb_text:
            report_lines.append("\n--- Traceback (last_error.log) ---")
            report_lines.append(tb_text.strip())

        return {
            "app_version": runtime.APP_VERSION,
            "os": platform.platform(),
            "hardware": hw_summary,
            "proxy_status": proxy_status,
            "mode": mode_str,
            "logs_tail": logs_tail,
            "traceback": tb_text,
            "report_text": "\n".join(report_lines),
        }

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str) -> dict:
        manager.cancel_project(project_id)
        if not studio_db.delete_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        return {"deleted": True}

    # ---------------------------------------------------------------- clips
    def _clip_editor_context(self_clip: dict, proj: dict | None) -> tuple[Path | None, float, float, float, float]:
        raw_src = str(
            self_clip.get("source_media_path")
            or (proj.get("source_media_path") if proj else "")
            or (proj.get("source_url_or_path") if proj else "")
            or ""
        ).strip()
        src_media = Path(raw_src) if raw_src else None
        if src_media is not None and not src_media.is_file():
            src_media = None

        start_sec = float(self_clip["start_sec"])
        end_sec = float(self_clip["end_sec"])
        frag_offset = start_sec - float(self_clip.get("rel_start_sec", start_sec))
        if proj and not self_clip.get("source_media_path") and not bool((proj.get("checkpoint") or {}).get("range_trimmed")):
            try:
                range_start, _range_end = time_range.normalize_time_range(
                    (proj.get("config") or {}).get("range_start"),
                    (proj.get("config") or {}).get("range_end"),
                )
            except (TypeError, ValueError):
                range_start = None
            if range_start:
                frag_offset += float(range_start)
        src_dur: float | None = None
        if src_media is not None:
            try:
                sysinfo = check_system()
                src_dur = float(splitter.probe_duration(sysinfo.ffprobe, src_media))
            except Exception:
                src_dur = None

        min_limit = frag_offset
        max_limit = (
            frag_offset + src_dur
            if src_dur is not None
            else end_sec + CLIP_BOUNDARY_ADJUST_LIMIT
        )
        min_start = round(max(min_limit, start_sec - CLIP_BOUNDARY_ADJUST_LIMIT), 3)
        max_end = round(min(max_limit, end_sec + CLIP_BOUNDARY_ADJUST_LIMIT), 3)
        if max_end <= min_start:
            max_end = round(min_start + max(MIN_EDITABLE_CLIP_DURATION, end_sec - start_sec), 3)
        return src_media, frag_offset, min_start, max_end, max_limit

    def _merged_editor_words(clip: dict, project_id: str, min_start: float, max_end: float) -> list[dict]:
        existing = [dict(w) for w in (clip.get("words") or []) if str(w.get("word") or "").strip()]
        transcript = studio_db.get_project_transcript(project_id)
        if not transcript:
            return existing
        # The stored clip words may contain manual text edits and flags.  Use
        # the project transcript as the source of truth for the complete
        # editor window, while carrying those edits over by timestamp.
        def find_existing(tw: dict) -> dict | None:
            ts, te = float(tw["start"]), float(tw["end"])
            for ew in existing:
                if (
                    abs(float(ew.get("start", 0.0)) - ts) <= 0.03
                    and abs(float(ew.get("end", 0.0)) - te) <= 0.03
                ):
                    return ew
            return None

        merged: list[dict] = []
        seen: set[tuple[float, float, str]] = set()
        for tw in transcript:
            try:
                ts, te = float(tw["start"]), float(tw["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if te <= min_start or ts >= max_end:
                continue
            ew = find_existing(tw)
            item = dict(tw)
            if ew:
                item.update({k: ew[k] for k in ("word", "hidden", "censored") if k in ew})
            key = (round(ts, 3), round(te, 3), str(item.get("word") or ""))
            if key not in seen:
                merged.append(item)
                seen.add(key)
        # Preserve manually inserted words that are not in the transcript.
        for ew in existing:
            try:
                ts, te = float(ew.get("start", 0.0)), float(ew.get("end", 0.0))
            except (TypeError, ValueError):
                continue
            if te <= min_start or ts >= max_end:
                continue
            key = (round(ts, 3), round(te, 3), str(ew.get("word") or ""))
            if key not in seen:
                merged.append(dict(ew))
                seen.add(key)
        merged.sort(key=lambda x: (float(x.get("start", 0.0)), float(x.get("end", 0.0))))
        return merged

    def _merge_clip_words_with_transcript(
        clip: dict,
        project_id: str,
        words: list[dict[str, Any]] | None,
        start_sec: float,
        end_sec: float,
    ) -> list[dict[str, Any]]:
        """Return all transcript words in the new interval with edit flags kept."""
        provided = [dict(w) for w in (words or []) if isinstance(w, dict)]
        current = [dict(w) for w in (clip.get("words") or []) if isinstance(w, dict)]
        transcript = studio_db.get_project_transcript(project_id)
        # New values from the editor take precedence over the previously
        # stored clip flags when timestamps are the same.
        source = current + provided

        def matching(tw: dict) -> dict | None:
            try:
                ts, te = float(tw["start"]), float(tw["end"])
            except (KeyError, TypeError, ValueError):
                return None
            for ew in reversed(source):
                try:
                    if abs(float(ew.get("start", 0.0)) - ts) <= 0.03 and abs(float(ew.get("end", 0.0)) - te) <= 0.03:
                        return ew
                except (TypeError, ValueError):
                    continue
            return None

        merged: list[dict[str, Any]] = []
        seen: set[tuple[float, float, str]] = set()
        for tw in transcript:
            try:
                ts, te = float(tw["start"]), float(tw["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if te <= start_sec or ts >= end_sec:
                continue
            item = {"word": str(tw.get("word") or "").strip(), "start": ts, "end": te}
            old = matching(tw)
            if old:
                item.update({k: old[k] for k in ("word", "hidden", "censored") if k in old})
            if not item["word"]:
                continue
            key = (round(ts, 3), round(te, 3), str(item["word"]))
            if key not in seen:
                merged.append(item)
                seen.add(key)
        # Keep manually inserted words that overlap the selected interval.
        for ew in source:
            try:
                ts, te = float(ew.get("start", 0.0)), float(ew.get("end", 0.0))
            except (TypeError, ValueError):
                continue
            text = str(ew.get("word") or "").strip()
            if not text or te <= start_sec or ts >= end_sec:
                continue
            key = (round(ts, 3), round(te, 3), text)
            if key not in seen:
                merged.append(dict(ew))
                seen.add(key)
        merged.sort(key=lambda x: (float(x.get("start", 0.0)), float(x.get("end", 0.0))))
        return merged

    def _clip_time(value: Any) -> float:
        try:
            result = float(value)
        except (ValueError, TypeError, OverflowError):
            result = math.nan
        if not math.isfinite(result):
            raise HTTPException(status_code=400, detail="Некорректное время клипа или субтитров")
        return result

    def _sanitize_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for w in words:
            text = str(w.get("word") or "").strip()
            if not text:
                continue
            s = max(0.0, _clip_time(w.get("start", 0.0)))
            e = max(s + 0.02, _clip_time(w.get("end", s + 0.2)))
            item: dict[str, Any] = {
                "word": text,
                "start": round(s, 3),
                "end": round(e, 3),
            }
            if w.get("hidden"):
                item["hidden"] = True
            if w.get("censored"):
                item["censored"] = True
            cleaned.append(item)
        cleaned.sort(key=lambda x: (x["start"], x["end"]))
        return cleaned

    def _apply_clip_patch(
        clip: dict,
        *,
        title: str | None = None,
        hook_text: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        words: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict:
        proj = studio_db.get_project(clip["project_id"])
        _src_media, frag_offset, _min_s, _max_e, max_limit = _clip_editor_context(clip, proj)
        cur_start = float(clip["start_sec"])
        cur_end = float(clip["end_sec"])
        new_start = _clip_time(start_sec) if start_sec is not None else cur_start
        new_end = _clip_time(end_sec) if end_sec is not None else cur_end

        # Clamp both edges to the real source interval.  A malformed request
        # cannot produce a negative or too-short render window.
        source_span = max(0.0, max_limit - frag_offset)
        if source_span < MIN_EDITABLE_CLIP_DURATION - 1e-6:
            raise HTTPException(status_code=400, detail="Исходное видео короче минимальной длительности клипа")
        min_duration = MIN_EDITABLE_CLIP_DURATION
        new_start = min(max(new_start, frag_offset), max_limit - min_duration)
        new_end = min(max(new_end, frag_offset + min_duration), max_limit)
        if new_end - new_start < min_duration:
            if start_sec is not None and end_sec is None:
                new_end = min(max_limit, new_start + min_duration)
            else:
                new_start = max(frag_offset, new_end - min_duration)
        if new_end - new_start < min_duration - 1e-6:
            raise HTTPException(status_code=400, detail="Длительность клипа должна быть не меньше 3 секунд")
        try:
            effective_cfg = _effective_clip_config(clip, proj, overrides or {})
            if (
                str(effective_cfg.get("music_file") or "").strip()
                and new_end - new_start > MAX_MUSIC_CLIP_DURATION + 1e-6
            ):
                new_end = min(max_limit, round(new_start + MAX_MUSIC_CLIP_DURATION, 3))
                if new_end - new_start < min_duration:
                    new_start = max(frag_offset, new_end - min_duration)
        except Exception:
            pass

        fields: dict[str, Any] = {
            "start_sec": round(new_start, 3),
            "end_sec": round(new_end, 3),
            "duration_sec": round(new_end - new_start, 3),
            "rel_start_sec": round(new_start - frag_offset, 3),
            "rel_end_sec": round(new_end - frag_offset, 3),
        }
        if title is not None:
            fields["title"] = title.strip()[:140]
        if hook_text is not None:
            fields["hook_text"] = hook_text.strip()[:140]
        elif overrides is not None and "hook_text" in overrides:
            fields["hook_text"] = str(overrides.get("hook_text") or "").strip()[:140]
        if words is not None or start_sec is not None or end_sec is not None:
            # Always refresh from the full project transcript when the time
            # window changes.  This prevents a stale narrow cache from dropping
            # subtitles and HyperFrames in newly added context.
            sanitized_input = _sanitize_words(words) if words is not None else None
            fields["words"] = _sanitize_words(
                _merge_clip_words_with_transcript(
                    clip,
                    clip["project_id"],
                    sanitized_input,
                    new_start,
                    new_end,
                )
            )
        if overrides is not None:
            fields["overrides_patch"] = overrides

        updated = studio_db.update_clip(clip["id"], **fields)
        if not updated:
            raise HTTPException(status_code=404, detail="Клип не найден")
        return updated

    @app.get("/api/clips/{clip_id}/editor")
    @app.get("/api/clips/{clip_id}/editor-data")
    def get_clip_editor(clip_id: str) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        proj = studio_db.get_project(clip["project_id"])
        src_media, frag_offset, min_start, max_end, _max_limit = _clip_editor_context(clip, proj)
        words = _merged_editor_words(clip, clip["project_id"], min_start, max_end)
        mp4 = Path(clip["mp4_path"]) if clip.get("mp4_path") else None
        video_url = (
            f"/api/media/clip/{clip_id}?v={os.path.basename(clip['mp4_path'])}"
            if mp4 is not None and mp4.is_file()
            else None
        )
        source_video_url = f"/api/media/clip-source/{clip_id}" if src_media is not None else None
        overlay_path = str((clip.get("overrides") or {}).get("overlay_image_path") or "").strip()
        overlay_image_url = None
        if overlay_path:
            overlay_file = Path(overlay_path)
            if overlay_file.is_file():
                overlay_image_url = (
                    f"/api/media/clip-overlay/{clip_id}?v={overlay_file.stat().st_mtime_ns}"
                )
            else:
                log.warning(
                    "Картинка оверлея для клипа %s не найдена на диске: %s",
                    clip_id, overlay_path,
                )
        start_s = float(clip["start_sec"])
        end_s = float(clip["end_sec"])
        return {
            "clip": clip,
            "start_sec": start_s,
            "end_sec": end_s,
            "duration": round(max(0.0, end_s - start_s), 3),
            "min_start": min_start,
            "max_end": max_end,
            "frag_offset": round(frag_offset, 3),
            "words": words,
            "overrides": clip.get("overrides") or {},
            "video_url": video_url,
            "source_video_url": source_video_url,
            "overlay_image_url": overlay_image_url,
        }

    @app.get("/api/clips/{clip_id}/filmstrip")
    def get_clip_filmstrip(clip_id: str) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        proj = studio_db.get_project(clip["project_id"])
        src_media, frag_offset, min_start, max_end, _max_limit = _clip_editor_context(clip, proj)
        if src_media is None:
            raise HTTPException(status_code=404, detail="Исходный видеофайл для раскадровки не найден")

        rel_min = max(0.0, min_start - frag_offset)
        span = max(1.0, max_end - min_start)
        digest = hashlib.sha1(f"{src_media}|{rel_min:.2f}|{span:.2f}".encode()).hexdigest()[:12]
        folder_name = f"{clip_id}_{digest}"
        out_dir = paths.TEMP_DIR / "studio_filmstrips" / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(out_dir.glob("frame_*.jpg"))
        if len(existing) < 5:
            sysinfo = check_system()
            fps_val = max(0.05, 10.0 / span)
            proc = run_hidden(
                [
                    sysinfo.ffmpeg,
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{rel_min:.3f}",
                    "-t",
                    f"{span:.3f}",
                    "-i",
                    str(src_media),
                    "-vf",
                    f"fps={fps_val:.6f},scale=160:-2",
                    "-frames:v",
                    "10",
                    "-q:v",
                    "5",
                    str(out_dir / "frame_%02d.jpg"),
                ],
                capture_output=True,
                text=True,
                timeout=45.0,
            )
            if proc.returncode != 0:
                raise HTTPException(status_code=500, detail=f"Ошибка генерации раскадровки: {(proc.stderr or '')[-200:]}")
            existing = sorted(out_dir.glob("frame_*.jpg"))

        return {
            "frames": [f"/api/media/filmstrip/{folder_name}/{p.name}" for p in existing],
            "min_start": min_start,
            "max_end": max_end,
        }

    @app.patch("/api/clips/{clip_id}")
    def patch_clip(clip_id: str, req: ClipPatchReq) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        if req.overrides is not None:
            proj = studio_db.get_project(clip["project_id"])
            effective_cfg = _effective_clip_config(clip, proj, req.overrides)
            _validate_retention_or_400(effective_cfg)
            _validate_overlay_or_400(effective_cfg)
        updated = _apply_clip_patch(
            clip,
            title=req.title,
            hook_text=req.hook_text,
            start_sec=req.start_sec,
            end_sec=req.end_sec,
            words=req.words,
            overrides=req.overrides,
        )
        return {"clip": updated}

    @app.post("/api/projects/{project_id}/clips/{clip_id}/overlay-image")
    async def upload_clip_overlay_image(
        project_id: str,
        clip_id: str,
        file: UploadFile = File(...),
        draft: bool = False,
    ) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip or clip.get("project_id") != project_id:
            raise HTTPException(status_code=404, detail="Клип не найден")
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in OVERLAY_UPLOAD_SUFFIXES:
            raise HTTPException(
                status_code=400,
                detail="Поддерживаются только PNG, JPG и WEBP",
            )
        tmp_path, _total = await _stream_upload_to_temp(
            file, MAX_OVERLAY_UPLOAD_BYTES, prefix="overlay_"
        )
        try:
            try:
                _validate_uploaded_content(tmp_path, suffix)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            proj_dir = paths.resolve_project_dir(str(proj.get("output_dir") or ""), project_id)
            overlay_dir = proj_dir / "overlays"
            overlay_dir.mkdir(parents=True, exist_ok=True)
            # Один файл может использоваться несколькими клипами после пакетного рендера.
            dest = overlay_dir / f"clip_{Path(clip_id).name}_{secrets.token_hex(8)}{suffix}"
            shutil.move(str(tmp_path), str(dest))
        finally:
            tmp_path.unlink(missing_ok=True)
        if not draft:
            studio_db.update_clip(clip_id, overrides_patch={"overlay_image_path": str(dest)})
        version = dest.stat().st_mtime_ns
        return {
            "path": str(dest),
            "url": f"/api/media/clip-overlay/{clip_id}?v={version}",
        }

    @app.post("/api/clips/{clip_id}/cancel")
    def cancel_clip_rerender(clip_id: str) -> dict:
        clip = manager.cancel_clip_rerender(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        return {"clip": clip}

    @app.post("/api/clips/{clip_id}/rerender")
    @app.post("/api/clips/{clip_id}/edit-and-rerender")
    def rerender_clip(clip_id: str, req: ClipRerenderReq) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        proj = studio_db.get_project(clip["project_id"])
        effective_cfg = _effective_clip_config(clip, proj, req.overrides or {})
        _validate_retention_or_400(effective_cfg)
        _validate_overlay_or_400(effective_cfg)
        words_payload = req.words
        if words_payload is None and req.custom_subtitles is not None:
            # Преобразуем редактируемые фразы [{ text, start, end }] в список слов для .ass
            converted: list[dict[str, Any]] = []
            for seg in req.custom_subtitles:
                text = str(seg.get("text") or "").strip()
                if not text:
                    continue
                s = _clip_time(seg.get("start") or 0.0)
                e = max(s + 0.2, _clip_time(seg.get("end") or (s + 1.0)))
                tokens = text.split()
                step = (e - s) / max(1, len(tokens))
                for idx_tok, tok in enumerate(tokens):
                    w_start = round(s + idx_tok * step, 3)
                    w_end = round(s + (idx_tok + 1) * step, 3)
                    converted.append({"word": tok, "start": w_start, "end": max(w_start + 0.05, w_end)})
            words_payload = converted

        if any(v is not None for v in (req.title, req.start_sec, req.end_sec, words_payload)):
            _apply_clip_patch(
                clip,
                title=req.title,
                start_sec=req.start_sec,
                end_sec=req.end_sec,
                words=words_payload,
                overrides=req.overrides or None,
            )
        try:
            updated = manager.rerender_clip_async(clip_id, overrides=req.overrides)
        except KeyError:
            raise HTTPException(status_code=404, detail="Клип не найден")
        return {"clip": updated}

    @app.get("/api/publish/accounts")
    def list_publish_accounts(refresh: bool = False) -> dict:
        try:
            raw = publisher.instagram_accounts(force_refresh=refresh)
            accounts = [
                {
                    "id": str(a.get("_id") or a.get("id") or ""),
                    "platform": "instagram",
                    "username": str(a.get("username") or ""),
                    "display_name": str(a.get("displayName") or a.get("username") or ""),
                }
                for a in raw
            ]
            platforms = ["instagram"] if accounts else []
            return {"ok": True, "accounts": accounts, "platforms": platforms, "error": ""}
        except publisher.PublisherError as exc:
            return {"ok": False, "accounts": [], "platforms": [], "error": str(exc)}

    @app.post("/api/clips/{clip_id}/caption")
    def generate_clip_caption(clip_id: str) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        transcript = " ".join(str(w.get("word") or "") for w in (clip.get("words") or []))
        title = str(clip.get("title") or f"Клип #{int(clip.get('index_num', 0)) + 1}")
        caption = ai.generate_social_caption(title, transcript)
        return {"caption": caption}

    @app.post("/api/clips/{clip_id}/publish")
    def publish_clip(clip_id: str, req: ClipPublishReq) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip or not clip.get("mp4_path"):
            raise HTTPException(status_code=404, detail="Готовый клип не найден")
        mp4 = Path(clip["mp4_path"])
        if not mp4.is_file():
            raise HTTPException(status_code=404, detail="Файл клипа отсутствует на диске")
        try:
            sched_dt = publisher.parse_schedule_at(req.schedule_at)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        try:
            if req.account_id and req.account_id.strip():
                ids = [req.account_id.strip()]
            else:
                ig = publisher.instagram_accounts()
                ids = [str(ig[0]["_id"])] if ig else []
            if not ids:
                raise HTTPException(status_code=400, detail="Нет подключённого Instagram-аккаунта в Zernio")
            title = req.title.strip() or str(clip.get("title") or "")
            caption = req.caption.strip() or title or "#reels"
            res = publisher.publish_clip(mp4, ids, caption, schedule_at=sched_dt)
            post_id = str(res.get("_id") or res.get("id") or "")
            sched_iso = sched_dt.astimezone(UTC).isoformat(timespec="seconds") if sched_dt else None
            history = list(clip.get("published") or [])
            history.append({
                "platforms": ["instagram"],
                "account_id": ids[0],
                "scheduled_at": sched_iso,
                "post_id": post_id,
                "status": "scheduled" if sched_iso else "published",
                "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            })
            updated = studio_db.update_clip(clip_id, published=history)
            return {
                "ok": True,
                "result": res,
                "scheduled_at": sched_iso,
                "clip": updated,
            }
        except publisher.PublisherError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/publish/schedule-preview")
    def schedule_preview(req: SchedulePreviewReq) -> dict:
        start_dt = None
        if req.start_at and req.start_at.strip():
            try:
                raw_s = req.start_at.strip()
                if raw_s.endswith("Z"):
                    raw_s = raw_s[:-1] + "+00:00"
                start_dt = datetime.fromisoformat(raw_s)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Некорректная дата старта: {exc}")
        schedule = scheduler.build_reels_schedule(
            req.clip_ids,
            mode=req.mode,
            start_at=start_dt,
            min_hours=req.min_hours,
            max_hours=req.max_hours,
            days=req.days,
            active_hours_enabled=req.active_hours_enabled,
            active_start_hour=req.active_start_hour,
            active_end_hour=req.active_end_hour,
        )
        return {"items": schedule}

    @app.post("/api/publish/batch-reels")
    def start_batch_reels(req: BatchReelsReq) -> dict:
        if not req.items:
            raise HTTPException(status_code=400, detail="Не выбрано ни одного клипа для загрузки")
        if not req.account_id and not publisher.instagram_accounts():
            raise HTTPException(status_code=400, detail="Нет подключённого Instagram-аккаунта в Zernio")
        job = manager.start_batch_reels(
            [it.model_dump() for it in req.items],
            account_id=req.account_id,
            caption_mode=req.caption_mode,
            hashtags_template=req.hashtags_template,
            force=req.force,
        )
        return job

    @app.get("/api/publish/batch/{job_id}")
    def get_batch_reels(job_id: str) -> dict:
        st = manager.get_batch_status(job_id)
        if not st:
            raise HTTPException(status_code=404, detail="Задача пакетной загрузки не найдена")
        return st

    @app.post("/api/publish/batch/{job_id}/cancel")
    def cancel_batch_reels(job_id: str) -> dict:
        st = manager.cancel_batch_job(job_id)
        if not st:
            raise HTTPException(status_code=404, detail="Задача пакетной загрузки не найдена")
        return st

    # -------------------------------------------------------------- preview
    @app.post("/api/preview/test-render")
    def test_render(req: TestRenderReq) -> dict:
        try:
            res = manager.test_render_preview(
                clip_id=req.clip_id,
                source=req.source,
                config_dict=req.config,
                start_sec=req.start_sec,
            )
            return res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Ошибка тест-рендера: {exc}")

    # --------------------------------------------------------------- webcam
    def _resolve_probe_source(raw_source: str, project_id: str | None) -> str:
        src = raw_source.strip()
        if project_id:
            proj = studio_db.get_project(project_id)
            if proj and proj.get("source_media_path"):
                local_media = Path(proj["source_media_path"])
                if local_media.is_file():
                    return str(local_media)
        if not src:
            raise HTTPException(status_code=400, detail="Укажите источник видео")
        return src

    def _encode_probe_frame(frame) -> tuple[Path, str, int, int]:
        import cv2

        probe_dir = paths.TEMP_DIR / "studio_probes"
        probe_dir.mkdir(parents=True, exist_ok=True)
        fname = f"probe_{secrets.token_hex(4)}.png"
        out_png = probe_dir / fname
        ok, buf = cv2.imencode(".png", frame)
        if not ok:
            raise RuntimeError("Ошибка кодирования стоп-кадра")
        out_png.write_bytes(buf.tobytes())
        h, w = frame.shape[:2]
        return out_png, fname, int(w), int(h)

    @app.post("/api/webcam/frame")
    def webcam_grab_frame(req: WebcamDetectReq) -> dict:
        src = _resolve_probe_source(req.source, req.project_id)
        try:
            sysinfo = check_system()
            ff_dir = Path(sysinfo.ffmpeg).parent
            frames = webcam_detect.grab_probe_frames(
                src, count=1, ffmpeg_location=ff_dir, base_time=req.base_time,
                log=lambda m: log.info("webcam: %s", m),
            )
            if not frames:
                raise RuntimeError("Не удалось захватить стоп-кадр")
            _png, fname, w, h = _encode_probe_frame(frames[0])
            return {
                "frame_url": f"/api/media/probe/{fname}",
                "width": w,
                "height": h,
            }
        except downloader.YouTubeBotCheckError as exc:
            return JSONResponse(
                status_code=400,
                content={"detail": str(exc), "code": "youtube_auth_required"},
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/webcam/auto-detect")
    def webcam_auto_detect(req: WebcamDetectReq) -> dict:
        src = _resolve_probe_source(req.source, req.project_id)
        try:
            sysinfo = check_system()
            ff_dir = Path(sysinfo.ffmpeg).parent
            frames = webcam_detect.grab_probe_frames(
                src, count=4, ffmpeg_location=ff_dir, base_time=req.base_time,
                log=lambda m: log.info("webcam: %s", m),
            )
            if not frames:
                raise RuntimeError("Не удалось захватить кадры")
            out_png, fname, w, h = _encode_probe_frame(frames[0])

            res = webcam_detect.detect_webcam_with_fallback(
                frames, image_path=out_png, log=lambda m: log.info("webcam: %s", m)
            )
            return {
                "found": res is not None,
                "bbox": [res["cx"], res["cy"], res["cw"], res["ch"]] if res else None,
                "method": res.get("method") if res else None,
                "source": res.get("source") if res else None,
                "confidence": res.get("confidence") if res else None,
                "frame_url": f"/api/media/probe/{fname}",
                "width": w,
                "height": h,
            }
        except downloader.YouTubeBotCheckError as exc:
            return JSONResponse(
                status_code=400,
                content={"detail": str(exc), "code": "youtube_auth_required"},
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---------------------------------------------------------------- media
    @app.get("/api/media/clip/{clip_id}")
    def media_clip(clip_id: str):
        clip = studio_db.get_clip(clip_id)
        if not clip or not clip.get("mp4_path"):
            raise HTTPException(status_code=404, detail="Клип не найден")
        p = Path(clip["mp4_path"])
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Файл клипа не найден")
        return FileResponse(p, media_type="video/mp4")

    @app.get("/api/media/clip-source/{clip_id}")
    def media_clip_source(clip_id: str):
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        proj = studio_db.get_project(clip["project_id"])
        raw = str(
            clip.get("source_media_path")
            or (proj.get("source_media_path") if proj else "")
            or ""
        ).strip()
        p = Path(raw) if raw else None
        if p is None or not p.is_file():
            raise HTTPException(status_code=404, detail="Исходный видеофайл не найден")
        return FileResponse(p, media_type="video/mp4")

    @app.get("/api/media/clip-overlay/{clip_id}")
    def media_clip_overlay(clip_id: str):
        import mimetypes

        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        raw = str((clip.get("overrides") or {}).get("overlay_image_path") or "").strip()
        p = Path(raw) if raw else None
        if (
            p is None
            or not p.is_file()
            or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")
        ):
            raise HTTPException(status_code=404, detail="Картинка не найдена")
        proj = studio_db.get_project(clip["project_id"])
        if proj:
            proj_dir = paths.resolve_project_dir(
                str(proj.get("output_dir") or ""), clip["project_id"]
            )
            try:
                if not p.resolve().is_relative_to(proj_dir.resolve()):
                    raise HTTPException(status_code=403, detail="Недопустимый путь картинки")
            except OSError:
                raise HTTPException(status_code=404, detail="Картинка не найдена")
        media_type, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=media_type or "application/octet-stream")

    @app.get("/api/media/filmstrip/{folder}/{filename}")
    def media_filmstrip(folder: str, filename: str):
        root = paths.TEMP_DIR / "studio_filmstrips"
        p = root / folder / filename
        if (
            folder in ("", ".", "..") or Path(folder).name != folder
            or Path(filename).name != filename or ":" in filename
            or p.suffix.lower() != ".jpg" or not p.resolve().is_relative_to(root.resolve())
            or not p.is_file()
        ):
            raise HTTPException(status_code=404, detail="Кадр раскадровки не найден")
        return FileResponse(p, media_type="image/jpeg")

    @app.get("/api/media/thumb/{clip_id}")
    def media_thumb(clip_id: str):
        clip = studio_db.get_clip(clip_id)
        if not clip or not clip.get("thumb_path"):
            raise HTTPException(status_code=404, detail="Миниатюра не найдена")
        p = Path(clip["thumb_path"])
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Файл миниатюры не найден")
        return FileResponse(p, media_type="image/png")

    def _safe_resolve_banner(filename: str) -> Path:
        raw = (filename or "").strip()
        if not raw or ".." in raw or "/" in raw or "\\" in raw:
            raise HTTPException(status_code=400, detail="Некорректное имя баннера")
        for folder in paths.banner_search_dirs():
            try:
                base = folder.resolve()
                cand = (folder / raw).resolve()
            except OSError:
                continue
            if cand.is_relative_to(base) and cand.is_file() and cand.suffix.lower() in paths.BANNER_EXTENSIONS:
                return cand
        raise HTTPException(status_code=404, detail="Баннер не найден")

    @app.get("/api/media/banner/{filename}")
    @app.get("/api/banners/{filename}/media")
    def media_banner(filename: str):
        import mimetypes

        p = _safe_resolve_banner(filename)
        media_type, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=media_type or "application/octet-stream")

    _banner_preview_cache: dict[tuple[str, int, str, str, float, float], bytes] = {}

    @app.get("/api/banners/{filename}/preview")
    def banner_preview_png(
        filename: str,
        bg_mode: str = "green",
        key_color: str = "",
        similarity: float = 0.22,
        blend: float = 0.08,
    ):
        from fastapi.responses import Response

        from core import banner_utils

        p = _safe_resolve_banner(filename)
        mode = banner_utils.normalize_bg_mode(bg_mode)
        sim = max(0.01, min(0.80, round(float(similarity), 3)))
        bld = max(0.0, min(0.50, round(float(blend), 3)))
        try:
            mtime_ns = int(p.stat().st_mtime_ns)
        except OSError:
            mtime_ns = 0
        color = banner_utils.normalize_key_color(key_color) if mode == "green" and key_color else ""
        ckey = (str(p), mtime_ns, mode, color, sim, bld)
        cached_png = _banner_preview_cache.get(ckey)
        if cached_png is None:
            sysinfo = check_system()
            try:
                cached_png = banner_utils.render_banner_preview_png(
                    p,
                    sysinfo.ffmpeg,
                    sysinfo.ffprobe,
                    bg_mode=mode,
                    key_color=color,
                    similarity=sim,
                    blend=bld,
                )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Ошибка генерации превью баннера: {exc}")
            if len(_banner_preview_cache) >= 64:
                _banner_preview_cache.pop(next(iter(_banner_preview_cache)))
            _banner_preview_cache[ckey] = cached_png
        return Response(
            content=cached_png,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=300"},
        )

    @app.get("/api/media/preview/{filename}")
    def media_preview(filename: str):
        root = paths.TEMP_DIR / "studio_previews"
        p = root / filename
        if (Path(filename).name != filename or ":" in filename or p.suffix.lower() != ".mp4"
                or not p.resolve().is_relative_to(root.resolve()) or not p.is_file()):
            raise HTTPException(status_code=404, detail="Превью не найдено")
        return FileResponse(p, media_type="video/mp4")

    @app.get("/api/media/probe/{filename}")
    def media_probe(filename: str):
        root = paths.TEMP_DIR / "studio_probes"
        p = root / filename
        if (Path(filename).name != filename or ":" in filename or p.suffix.lower() != ".png"
                or not p.resolve().is_relative_to(root.resolve()) or not p.is_file()):
            raise HTTPException(status_code=404, detail="Стоп-кадр не найден")
        return FileResponse(p, media_type="image/png")

    @app.post("/api/media/audio-tracks")
    def media_audio_tracks(req: AudioTracksReq) -> dict:
        src = req.source.strip()
        if not src:
            raise HTTPException(status_code=400, detail="Укажите путь к видеофайлу")
        p = Path(src)
        if not p.is_file():
            raise HTTPException(status_code=404, detail=f"Файл не найден: {src}")
        sysinfo = check_system()
        return splitter.probe_audio_tracks(sysinfo.ffprobe, p)

    # --------------------------------------------------------------- assets
    @app.get("/api/retention/presets")
    def list_retention_presets() -> dict:
        return {
            "presets": retention_bg.list_retention_presets(),
            "preview_version": retention_bg.RETENTION_PREVIEW_VERSION,
        }

    _ret_preview_cache: dict[str, bytes] = {}

    @app.get("/api/retention/preview/{preset_id}")
    def retention_preset_preview(preset_id: str, size: str = "hd"):
        from fastapi.responses import Response

        if preset_id not in retention_bg.RETENTION_PRESET_IDS:
            raise HTTPException(status_code=404, detail="Пресет залипалки не найден")
        size_mode = "thumb" if str(size or "").strip().lower() == "thumb" else "hd"
        cache_key = f"{preset_id}:{size_mode}:v{retention_bg.RETENTION_PREVIEW_VERSION}"
        if cache_key not in _ret_preview_cache:
            try:
                _ret_preview_cache[cache_key] = retention_bg.render_preview_png(
                    preset_id, size_mode=size_mode
                )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Ошибка генерации превью: {exc}")
        return Response(
            content=_ret_preview_cache[cache_key],
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    def _enrich_banners(raw_banners: list[dict]) -> list[dict]:
        from core import banner_utils, processor
        sysinfo = check_system()
        out: list[dict] = []
        for b in raw_banners:
            item = dict(b)
            p_str = str(item.get("path") or "")
            ext = str(item.get("ext") or "").lower()
            item["is_video"] = ext in ("mp4", "webm", "mov", "mkv", "avi")
            try:
                dur, has_audio = processor.probe_banner_media(sysinfo.ffprobe, p_str)
                item["duration"] = round(float(dur), 2)
                item["has_audio"] = bool(has_audio)
            except Exception:
                item["duration"] = 0.0
                item["has_audio"] = False
            try:
                w, h = banner_utils.probe_banner_dimensions(sysinfo.ffprobe, p_str)
                item["width"] = w
                item["height"] = h
            except Exception:
                item["width"] = 0
                item["height"] = 0
            out.append(item)
        return out

    @app.get("/api/banners")
    def list_banners() -> dict:
        return {
            "banners": _enrich_banners(paths.scan_banners()),
            "folder": str(paths.primary_banners_dir()),
        }

    @app.post("/api/banners/upload")
    async def upload_banner(file: UploadFile = File(...)) -> dict:
        original_name = file.filename or "banner.png"
        suffix = Path(original_name.replace("\\", "/")).suffix.lower()
        if suffix not in paths.BANNER_EXTENSIONS:
            allowed = ", ".join(sorted(paths.BANNER_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"Недопустимый формат файла '{suffix or '?'}'. Допустимо: {allowed}",
            )
        tmp_path, _total = await _stream_upload_to_temp(
            file, MAX_BANNER_UPLOAD_BYTES, prefix="banner_"
        )
        try:
            try:
                _validate_uploaded_content(tmp_path, suffix)
                saved = paths.save_uploaded_banner_file(tmp_path, original_name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        banners = _enrich_banners(paths.scan_banners())
        uploaded = next((b for b in banners if b["name"] == saved.name), {
            "name": saved.name,
            "ext": saved.suffix.lower().lstrip("."),
            "size": saved.stat().st_size if saved.is_file() else _total,
            "path": str(saved),
            "url": f"/api/media/banner/{saved.name}",
            "duration": 0.0,
            "has_audio": False,
        })
        return {"ok": True, "uploaded": uploaded, "banners": banners}

    @app.post("/api/banners/open-folder")
    def open_banners_folder() -> dict:
        bdir = paths.primary_banners_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        norm_path = runtime.open_folder_native(bdir)
        return {"ok": True, "folder": norm_path, "opened_path": norm_path}

    @app.post("/api/open-url")
    def open_external_url(req: OpenUrlReq) -> dict:
        import webbrowser
        from urllib.parse import urlparse

        target = str(req.url or "").strip()
        if not (target.startswith("https://") or target.startswith("http://")):
            raise HTTPException(status_code=400, detail="Разрешены только http/https ссылки")
        # Аудит M-8: открываем только известные хосты (кнопка «Поддержать проект»),
        # а не произвольную ссылку, присланную в локальный API.
        host = urlparse(target).hostname
        if not server_auth.is_allowed_external_host(host):
            raise HTTPException(status_code=400, detail=f"Хост вне списка разрешённых: {host or '?'}")
        webbrowser.open(target)
        return {"ok": True}

    @app.get("/api/retentions/generator/meta")
    def retention_generator_meta() -> dict:
        return retention_generator.generator_meta()

    @app.get("/api/retentions/generator/preview")
    def retention_generator_preview(
        scene: str = "ring_escape",
        palette: str = "cyberpunk",
        seed: str = "42",
        aspect: str = "half",
    ):
        from fastapi.responses import Response

        raw_seed = str(seed if seed is not None else "").strip()
        seed_value: int = 42
        if raw_seed:
            try:
                seed_value = int(raw_seed)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="Seed должен быть целым числом") from exc
        try:
            params = retention_generator.validate_generation_params(
                scene=scene,
                palette=palette,
                duration_sec=retention_generator.DEFAULT_DURATION_SEC,
                fps=retention_generator.DEFAULT_FPS,
                speed=retention_generator.DEFAULT_SPEED,
                aspect=aspect,
                seed=seed_value,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cache_key = (
            f"{params['scene']}:{params['palette']}:{seed_value}:{params['aspect']}:"
            f"v{retention_generator.GENERATOR_VERSION}"
        )
        with ret_gen_lock:
            cached = ret_gen_preview_cache.get(cache_key)
            if cached is not None:
                ret_gen_preview_cache.move_to_end(cache_key)
        if cached is None:
            try:
                with ret_gen_preview_sem:
                    cached = retention_generator.render_preview_png_bytes(
                        params["scene"], params["palette"], seed=seed_value, aspect=params["aspect"],
                    )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Ошибка генерации превью: {exc}") from exc
            with ret_gen_lock:
                ret_gen_preview_cache[cache_key] = cached
                ret_gen_preview_cache.move_to_end(cache_key)
                while len(ret_gen_preview_cache) > RETENTION_PREVIEW_CACHE_MAX:
                    ret_gen_preview_cache.popitem(last=False)
        return Response(
            content=cached,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.post("/api/retentions/generator/start")
    def retention_generator_start(req: RetentionGeneratorReq) -> dict:
        with ret_gen_lock:
            active_jobs = sum(1 for j in ret_gen_jobs.values() if j.get("status") == "running")
        if active_jobs >= MAX_RETENTION_GENERATOR_JOBS:
            raise HTTPException(
                status_code=409,
                detail="Уже идёт генерация залипалок — дождитесь завершения текущей",
            )
        try:
            params = retention_generator.validate_generation_params(**req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        effective_seed = (
            int(params["seed"])
            if params["seed"] is not None
            else int(time.time_ns() & 0x7FFFFFFF)
        )
        base_name = str(params["name"] or "").strip() or f"{params['scene']}_{params['palette']}"
        try:
            target = paths.unique_retention_output_path(base_name, fallback="retention")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Не удалось подготовить папку залипалок: {exc}") from exc
        job_id = secrets.token_hex(8)
        cancel_event = threading.Event()
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "progress": 0.0,
            "scene": params["scene"],
            "palette": params["palette"],
            "duration_sec": params["duration_sec"],
            "fps": params["fps"],
            "speed": params["speed"],
            "aspect": params["aspect"],
            "sound_enabled": params["sound_enabled"],
            "sound_volume": params["sound_volume"],
            "speed_mult": params["speed_mult"],
            "gravity": params["gravity"],
            "object_scale": params["object_scale"],
            "density": params["density"],
            "trail_length": params["trail_length"],
            "glow_intensity": params["glow_intensity"],
            "seed": effective_seed,
            "name": target.name,
            "target_path": str(target),
            "path": "",
            "url": "",
            "error": "",
            "created_at": time.time(),
            "finished_at": None,
            "cancel_event": cancel_event,
            "thread": None,
            "retentions": [],
        }
        worker = threading.Thread(target=_retgen_worker, args=(job_id,), daemon=True, name=f"retgen-{job_id}")
        job["thread"] = worker
        with ret_gen_lock:
            ret_gen_jobs[job_id] = job
            if len(ret_gen_jobs) > 80:
                done_ids = [
                    jid for jid, j in ret_gen_jobs.items()
                    if j.get("status") != "running" and jid != job_id
                ]
                for jid in done_ids[: max(0, len(ret_gen_jobs) - 80)]:
                    ret_gen_jobs.pop(jid, None)
        worker.start()
        return {
            "ok": True,
            "job_id": job_id,
            "status": "running",
            "seed": effective_seed,
            "name": target.name,
        }

    @app.get("/api/retentions/generator/status/{job_id}")
    def retention_generator_status(job_id: str) -> dict:
        with ret_gen_lock:
            job = ret_gen_jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Задача генерации не найдена")
            return _retgen_public_job(job)

    @app.post("/api/retentions/generator/cancel/{job_id}")
    def retention_generator_cancel(job_id: str) -> dict:
        with ret_gen_lock:
            job = ret_gen_jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Задача генерации не найдена")
            status_now = str(job.get("status") or "running")
            if status_now != "running":
                return {"ok": True, **_retgen_public_job(job)}
            cancel_event = job.get("cancel_event")
            thread = job.get("thread")
            target = Path(str(job.get("target_path") or ""))
        if cancel_event is not None:
            try:
                cancel_event.set()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=15.0)
        if thread is not None and thread.is_alive():
            # Воркер ещё пишет файл — не удаляем частичные данные под ним; статус обновит сам воркер.
            with ret_gen_lock:
                cur = ret_gen_jobs.get(job_id)
                if cur is None:
                    raise HTTPException(status_code=404, detail="Задача генерации не найдена")
                return {"ok": True, **_retgen_public_job(cur)}
        if target != Path("."):
            retention_generator.cleanup_partial_outputs(target)
            paths.cleanup_retention_parts(target)
            with ret_gen_lock:
                cur = ret_gen_jobs.get(job_id)
                if cur is not None and cur.get("status") == "running":
                    cur["status"] = "cancelled"
                    cur["error"] = "Генерация отменена"
                    cur["finished_at"] = time.time()
        with ret_gen_lock:
            cur = ret_gen_jobs.get(job_id)
            if cur is None:
                raise HTTPException(status_code=404, detail="Задача генерации не найдена")
            payload = _retgen_public_job(cur)
        return {"ok": True, **payload}

    @app.get("/api/retentions")
    def list_retentions() -> dict:
        return {
            "retentions": paths.scan_retentions(),
            "folder": str(paths.retentions_dir()),
        }

    @app.post("/api/retentions")
    async def upload_retention(
        file: UploadFile | None = File(None),
        files: list[UploadFile] | None = File(None),
    ) -> dict:
        """Загрузка залипалок: одиночный `file` (совместимость) или мульти `files`."""
        incoming: list[UploadFile] = [f for f in (files or []) if f is not None]
        if file is not None:
            incoming.insert(0, file)
        if not incoming:
            raise HTTPException(status_code=400, detail="Файлы не переданы")
        if len(incoming) > MAX_RETENTION_UPLOAD_FILES:
            raise HTTPException(
                status_code=400,
                detail=f"За один раз можно загрузить не более {MAX_RETENTION_UPLOAD_FILES} файлов",
            )

        saved_names: list[str] = []
        saved_paths: list[Path] = []
        errors: list[str] = []
        total_bytes = 0
        for up in incoming:
            original_name = up.filename or "retention.mp4"
            suffix = Path(original_name.replace("\\", "/")).suffix.lower()
            if suffix not in paths.RETENTION_EXTENSIONS:
                allowed = ", ".join(sorted(paths.RETENTION_EXTENSIONS))
                errors.append(
                    f"{original_name}: недопустимый формат '{suffix or '?'}'; допустимо: {allowed}"
                )
                continue
            tmp_path: Path | None = None
            try:
                tmp_path, file_total = await _stream_upload_to_temp(
                    up, MAX_RETENTION_UPLOAD_BYTES, prefix="retention_"
                )
                total_bytes += int(file_total)
                if total_bytes > MAX_RETENTION_UPLOAD_TOTAL_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Суммарный размер загружаемых залипалок превышает лимит.",
                    )
                _validate_uploaded_content(tmp_path, suffix)
                saved = paths.save_uploaded_retention_file(tmp_path, original_name)
                saved_names.append(saved.name)
                saved_paths.append(saved)
            except HTTPException as exc:
                if exc.status_code == 413:
                    for p in saved_paths:
                        try:
                            p.unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise
                errors.append(f"{up.filename or '?'}: {exc.detail}")
            except ValueError as exc:
                errors.append(f"{original_name}: {exc}")
            except OSError as exc:
                errors.append(f"{original_name}: ошибка записи ({exc})")
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
        if not saved_names:
            raise HTTPException(status_code=400, detail="; ".join(errors) or "Не удалось сохранить файлы")

        items = paths.scan_retentions()
        uploaded_items = [r for r in items if r["name"] in saved_names]
        uploaded = uploaded_items[0] if uploaded_items else {
            "name": saved_names[0],
            "ext": Path(saved_names[0]).suffix.lower().lstrip("."),
            "size": 0,
            "path": str(paths.retentions_dir() / saved_names[0]),
            "url": f"/api/retentions/{saved_names[0]}",
        }
        return {
            "ok": True,
            "uploaded": uploaded,
            "uploaded_items": uploaded_items,
            "retentions": items,
            "errors": errors,
        }

    @app.delete("/api/retentions/{filename}")
    def remove_retention(filename: str) -> dict:
        if not paths.delete_retention(filename):
            raise HTTPException(status_code=404, detail="Залипалка не найдена")
        return {"ok": True, "retentions": paths.scan_retentions()}

    @app.get("/api/retentions/{filename}")
    def media_retention(filename: str):
        import mimetypes

        p = paths.resolve_retention_path(filename)
        if p is None:
            raise HTTPException(status_code=404, detail="Залипалка не найдена")
        media_type, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=media_type or "video/mp4")

    @app.get("/api/cache/stats")
    def cache_stats() -> dict:
        return source_cache.get_cache_stats()

    @app.post("/api/cache/clear")
    def cache_clear() -> dict:
        active_keys = manager.active_source_cache_keys() if hasattr(manager, "active_source_cache_keys") else set()
        res = source_cache.clear_source_cache(active_keys=active_keys if isinstance(active_keys, set) else set())
        return {"ok": True, **res, "stats": source_cache.get_cache_stats()}

    @app.get("/api/music")
    def list_music() -> dict:
        items = paths.scan_music()
        return {"music": items, "items": items, "folder": str(paths.music_dir())}

    @app.post("/api/music/upload")
    async def upload_music(file: UploadFile = File(...)) -> dict:
        original_name = file.filename or "track.mp3"
        suffix = Path(original_name.replace("\\", "/")).suffix.lower()
        if suffix not in paths.MUSIC_EXTENSIONS:
            allowed = ", ".join(sorted(paths.MUSIC_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"Недопустимый формат аудио '{suffix or '?'}'. Допустимо: {allowed}",
            )
        tmp_path, _total = await _stream_upload_to_temp(
            file, MAX_MUSIC_UPLOAD_BYTES, prefix="music_"
        )
        try:
            try:
                _validate_uploaded_content(tmp_path, suffix)
                saved = paths.save_uploaded_music_file(tmp_path, original_name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        items = paths.scan_music()
        uploaded = next((m for m in items if m["name"] == saved.name), {
            "name": saved.name,
            "ext": saved.suffix.lower().lstrip("."),
            "size": saved.stat().st_size if saved.is_file() else _total,
            "path": str(saved),
            "url": f"/api/music/{saved.name}",
            "duration": 0.0,
        })
        return {"ok": True, "uploaded": uploaded, "music": items, "items": items}

    @app.delete("/api/music/{filename:path}")
    def remove_music(filename: str) -> dict:
        try:
            safe_name = paths.validate_music_filename(filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not paths.delete_music(safe_name):
            raise HTTPException(status_code=404, detail="Музыкальный трек не найден")
        items = paths.scan_music()
        return {"ok": True, "deleted": True, "music": items, "items": items}

    @app.get("/api/music/{filename:path}")
    def media_music(filename: str):
        import mimetypes

        try:
            safe_name = paths.validate_music_filename(filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        p = paths.resolve_music_path(safe_name, must_exist=True)
        if p is None:
            raise HTTPException(status_code=404, detail="Музыкальный трек не найден")
        media_type, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=media_type or "application/octet-stream")

    @app.get("/api/assets")
    def list_assets() -> dict:
        return {
            "banners": paths.scan_banners(),
            "retentions": paths.scan_retentions(),
            "music": paths.scan_music(),
            "fonts": list(SUBTITLE_FONTS),
            "accents": [{"name": k, "hex": f"#{v}"} for k, v in KARAOKE_ACCENTS.items()],
            "retention_presets": retention_bg.list_retention_presets(),
            "retention_preview_version": retention_bg.RETENTION_PREVIEW_VERSION,
            "default_config": default_studio_config(),
        }

    # -------------------------------------------------------------- presets
    @app.get("/api/presets")
    def get_presets() -> dict:
        return {"presets": studio_db.list_presets()}

    @app.post("/api/presets")
    @app.put("/api/presets")
    def put_preset(req: PresetSaveReq) -> dict:
        try:
            preset = studio_db.save_preset(req.name, req.config)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"preset": preset, "presets": studio_db.list_presets()}

    @app.put("/api/presets/{preset_id}")
    def update_preset(preset_id: str, req: PresetUpdateReq) -> dict:
        try:
            preset = studio_db.update_preset(preset_id, name=req.name, config=req.config)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not preset:
            raise HTTPException(status_code=404, detail="Пресет не найден")
        return {"preset": preset, "presets": studio_db.list_presets()}

    @app.delete("/api/presets/{preset_id}")
    def remove_preset(preset_id: str) -> dict:
        try:
            deleted = studio_db.delete_preset(preset_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not deleted:
            raise HTTPException(status_code=404, detail="Пресет не найден")
        return {"deleted": True, "presets": studio_db.list_presets()}

    # --------------------------------------------------------- source cache
    @app.get("/api/source-cache/check")
    def check_source_cache(url: str, max_quality: str = "1080p") -> dict:
        clean = (url or "").strip()
        if not clean or not clean.lower().startswith(("http://", "https://")):
            return {"cached": False, "height": 0, "title": ""}
        try:
            from core import source_cache
            hit = source_cache.lookup_cached_video(clean, max_quality=max_quality)
            if hit:
                return {
                    "cached": True,
                    "height": int(hit.meta.get("height") or 0),
                    "title": str(hit.meta.get("title") or ""),
                    "key": hit.key,
                }
        except Exception:
            pass
        return {"cached": False, "height": 0, "title": ""}

    # ------------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings() -> dict:
        return {"settings": get_masked_settings()}

    @app.post("/api/settings/cookies-file")
    async def upload_cookies_file(file: UploadFile = File(...)) -> dict:
        """Сохраняет загруженный Netscape cookies.txt в DATA_DIR атомарно, не логируя содержимое."""
        tmp_path, _total = await _stream_upload_to_temp(
            file, MAX_COOKIES_UPLOAD_BYTES, prefix="cookies_"
        )
        dest = runtime.cookies_txt_path()
        try:
            try:
                text = tmp_path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                raise HTTPException(status_code=400, detail="Не удалось прочитать cookies.txt.") from exc
            if not youtube_auth.validate_netscape_cookies_text(text):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Файл не похож на Netscape cookies.txt. Установите расширение "
                        "«Get cookies.txt LOCALLY», экспортируйте cookies с youtube.com и загрузите файл снова."
                    ),
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_dest_name = tempfile.mkstemp(
                prefix=".cookies_", suffix=".tmp", dir=str(dest.parent)
            )
            tmp_dest = Path(tmp_dest_name)
            try:
                with os.fdopen(fd, "wb") as out_fh, tmp_path.open("rb") as in_fh:
                    shutil.copyfileobj(in_fh, out_fh, UPLOAD_CHUNK_BYTES)
                os.replace(tmp_dest, dest)
            except BaseException:
                tmp_dest.unlink(missing_ok=True)
                raise
            return {
                "ok": True,
                "cookies_file_exists": True,
                "cookies_count": int(youtube_auth.count_netscape_cookies(dest)),
            }
        finally:
            tmp_path.unlink(missing_ok=True)

    @app.delete("/api/settings/cookies-file")
    def delete_cookies_file() -> dict:
        youtube_auth.delete_cookies_file()
        return {"ok": True, "cookies_file_exists": False}

    @app.put("/api/settings")
    @app.post("/api/settings")
    def put_settings(payload: dict[str, Any]) -> dict:
        try:
            return {"settings": save_settings_payload(payload)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --------------------------------------------------------------- updates
    def _jobs_busy() -> bool:
        if horizontal_jobs.busy():
            return True
        try:
            busy = bool(manager.is_busy()) if hasattr(manager, "is_busy") else (
                getattr(manager, "_active_project_id", None) is not None
            )
            if not busy and hasattr(exporter, "has_active_jobs"):
                try:
                    busy = bool(exporter.has_active_jobs())
                except Exception:
                    busy = False
            if not busy:
                try:
                    from studio.server import media_loader

                    busy = bool(media_loader.has_active_downloads())
                except Exception:
                    busy = False
            if not busy:
                busy = _retgen_has_active()
            if not busy:
                try:
                    busy = bool(live_captures.has_active())
                except Exception:
                    busy = False
            return busy
        except Exception:
            return False

    app.state.jobs_busy = _jobs_busy

    def _update_payload() -> dict[str, Any]:
        state = updater.snapshot()
        busy = _jobs_busy()
        state["busy"] = busy
        state["can_install"] = state.get("status") == "ready" and not busy
        return state

    @app.get("/api/update/status")
    def update_status() -> dict[str, Any]:
        return _update_payload()

    @app.post("/api/update/check")
    def update_check() -> dict[str, Any]:
        updater.check()
        return _update_payload()

    @app.post("/api/update/download")
    def update_download() -> dict[str, Any]:
        try:
            updater.start_download()
        except core_updater.UpdateError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _update_payload()

    @app.post("/api/update/install")
    def update_install() -> dict[str, Any]:
        if _jobs_busy():
            raise HTTPException(
                status_code=409,
                detail="Дождитесь завершения текущей задачи перед обновлением",
            )
        try:
            updater.install()
        except core_updater.UpdateError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        _schedule_process_exit(app)
        return {"ok": True, "installing": True}

    # ------------------------------------------------------------------- AI
    def _ai_proxy_url() -> str:
        return ai_assistant.resolve_proxy_url(os.environ.get("AI_PROXY_URL"))

    def _ai_hyperframes_context(proj: dict[str, Any] | None = None) -> dict[str, Any]:
        """Контекст HyperFrames для ИИ-диагностики (включённость, скорость, совет)."""
        ctx: dict[str, Any] = {"enabled_default": True}
        try:
            from core import hyperframes_manager

            st = hyperframes_manager.get_status()
            ctx.update(
                {
                    "installed": bool(st.get("installed")),
                    "ready": bool(st.get("ready")),
                    "runtime_source": str(st.get("runtime_source") or ""),
                    "performance_advice": st.get("performance_advice"),
                }
            )
        except Exception:
            pass
        if isinstance(proj, dict):
            cfg = proj.get("config") if isinstance(proj.get("config"), dict) else {}
            cp = proj.get("checkpoint") if isinstance(proj.get("checkpoint"), dict) else {}
            stats = cp.get("hyperframes_stats") if isinstance(cp.get("hyperframes_stats"), list) else []
            max_sec = 0.0
            for item in stats:
                if isinstance(item, dict):
                    try:
                        max_sec = max(max_sec, float(item.get("hf_render_sec") or 0.0))
                    except (TypeError, ValueError):
                        continue
            ctx.update(
                {
                    "project_enabled": bool(cfg.get("hf_enabled", True)),
                    "subtitle_style": str(cfg.get("hf_subtitle_style") or "pop"),
                    "slow_motion_hint": cp.get("slow_motion_hint"),
                    "hf_render_sec_max": round(max_sec, 2),
                    "stats": stats[-10:],
                }
            )
            if ctx.get("project_enabled"):
                ctx["recommendation"] = (
                    "Если рендер замедлен или упал по таймауту, рекомендуй отключить "
                    "моушн-графику HyperFrames (действие disable_hyperframes) — "
                    "классические ASS-субтитры останутся и рендер ускорится."
                )
            if isinstance(cp.get("slow_motion_hint"), dict):
                ctx["recommendation"] = (
                    "Моушн-графика уже замедлила рендер (slow_motion_hint): рекомендуй "
                    "отключить её (действие disable_hyperframes) — классические "
                    "ASS-субтитры останутся, рендер ускорится."
                )
        return ctx

    def _ai_system_info(proj: dict[str, Any] | None = None) -> dict[str, Any]:
        info: dict[str, Any] = {
            "os": platform.platform(),
            "python": platform.python_version(),
            "app_version": runtime.APP_VERSION,
            "whisper_model": (os.environ.get("WHISPER_MODEL") or "auto").strip() or "auto",
            "whisper_backend": (os.environ.get("WHISPER_BACKEND") or "auto").strip() or "auto",
        }
        try:
            sysinfo = check_system()
            hw = getattr(sysinfo, "hardware", None)
            if hw is not None:
                info["gpu"] = getattr(hw, "gpu_name", "") or ""
                info["vram_gb"] = getattr(hw, "gpu_vram_total_gb", 0) or 0
            info["encoder"] = getattr(sysinfo, "encoder", "") or ""
        except Exception:
            pass
        try:
            info["free_storage_gb"] = round(paths.free_gb(paths.STORAGE_ROOT), 2)
        except Exception:
            info["free_storage_gb"] = 0
        info["hyperframes"] = _ai_hyperframes_context(proj)
        return info

    def _raise_ai_error(exc: Exception) -> None:
        status = int(getattr(exc, "status", 0) or 0)
        if status == 429:
            raise HTTPException(status_code=429, detail=str(exc))
        if status in (400, 403):
            raise HTTPException(status_code=status, detail=str(exc))
        raise HTTPException(status_code=502, detail=str(exc))

    def _require_ai() -> None:
        if not ai_assistant.is_enabled():
            raise HTTPException(status_code=403, detail="ИИ-помощник выключен в настройках")

    @app.get("/api/ai/status")
    def ai_status() -> dict:
        return {
            "enabled": ai_assistant.is_enabled(),
            "proxy_url": network.mask_proxy_url(_ai_proxy_url()),
        }

    @app.post("/api/ai/repair/start")
    def ai_repair_start(req: AiRepairStartReq | None = Body(default=None)) -> dict:
        _require_ai()
        payload = req or AiRepairStartReq()
        project_id = str(payload.project_id or payload.job_id or "").strip()
        error_text = str(payload.error or "").strip()[:MAX_AI_ERROR_CHARS]
        logs: list[str] = [str(x)[:2000] for x in (payload.logs or [])[-MAX_AI_LOG_LINES:]]
        proj: dict[str, Any] | None = None
        if project_id:
            proj = studio_db.get_project(project_id)
            if not proj:
                raise HTTPException(status_code=404, detail="Задача не найдена")
        if proj is not None:
            if hasattr(manager, "get_logs"):
                try:
                    job_logs = manager.get_logs(project_id)
                    if isinstance(job_logs, list) and job_logs:
                        logs = [str(x) for x in job_logs]
                except Exception:
                    pass
            if not error_text:
                error_text = str(proj.get("error_text") or proj.get("stage") or "").strip()
            if not error_text and not logs:
                error_text = f"Ошибка проекта «{proj.get('title') or project_id}»: статус {proj.get('status') or 'error'}"
        elif not error_text and not logs:
            # Плановая диагностика из главного меню: ищем последний упавший проект.
            projects = studio_db.list_projects()
            failed = next(
                (
                    p for p in projects
                    if str(p.get("status") or "") in ("error", "failed", "interrupted")
                ),
                None,
            )
            if failed is not None:
                proj = failed
                project_id = str(failed.get("id") or "")
                error_text = str(failed.get("error_text") or failed.get("stage") or "").strip()
                if not error_text:
                    error_text = f"Проект «{failed.get('title') or project_id}» завершился ошибкой"
                if hasattr(manager, "get_logs"):
                    try:
                        job_logs = manager.get_logs(project_id)
                        if isinstance(job_logs, list) and job_logs:
                            logs = [str(x) for x in job_logs]
                    except Exception:
                        pass
            else:
                error_text = str(payload.error or "").strip() or "Плановая диагностика: явных ошибок в очереди нет"
        if proj is None and not project_id:
            # Если ошибка передана без project_id — всё равно пробуем привязать
            # последний упавший проект, чтобы бот мог предложить перезапуск.
            projects = studio_db.list_projects()
            failed = next(
                (
                    p for p in projects
                    if str(p.get("status") or "") in ("error", "failed", "interrupted")
                ),
                None,
            )
            if failed is not None:
                proj = failed
                project_id = str(failed.get("id") or "")
        if not error_text and not logs:
            raise HTTPException(status_code=400, detail="Нет текста ошибки для разбора")
        job_id = secrets.token_hex(8)
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "project_id": project_id,
            "project_title": str((proj or {}).get("title") or ""),
            "error_text": error_text[:2000],
            "logs": logs[-100:],
            "title": "",
            "explanation": "",
            "actions": [],
            "action_items": [],
            "remaining": None,
            "limit": None,
            "error": "",
            "created_at": time.time(),
            "finished_at": None,
        }
        with ai_repair_lock:
            ai_repair_jobs[job_id] = job
            if len(ai_repair_jobs) > 80:
                done_ids = [
                    jid for jid, j in ai_repair_jobs.items()
                    if j.get("status") != "running" and jid != job_id
                ]
                for jid in done_ids[: max(0, len(ai_repair_jobs) - 80)]:
                    ai_repair_jobs.pop(jid, None)
        threading.Thread(
            target=_ai_repair_worker, args=(job_id,), daemon=True, name=f"ai-repair-{job_id}"
        ).start()
        return {
            "ok": True,
            "job_id": job_id,
            "status": "running",
            "project_id": project_id,
            "project_title": str((proj or {}).get("title") or ""),
        }

    @app.get("/api/ai/repair/status")
    def ai_repair_latest_status() -> dict:
        with ai_repair_lock:
            if not ai_repair_jobs:
                raise HTTPException(status_code=404, detail="Задач починки с ИИ ещё нет")
            latest = max(ai_repair_jobs.values(), key=lambda j: float(j.get("created_at") or 0.0))
            return _ai_repair_public(latest)

    @app.get("/api/ai/repair/status/{job_id}")
    def ai_repair_status(job_id: str) -> dict:
        with ai_repair_lock:
            job = ai_repair_jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Задача починки с ИИ не найдена")
            return _ai_repair_public(job)

    @app.post("/api/ai/diagnose")
    def ai_diagnose(req: AiDiagnoseReq) -> dict:
        _require_ai()
        error_text = (req.error or "").strip()[:MAX_AI_ERROR_CHARS]
        raw_logs = list(req.logs or [])[-MAX_AI_LOG_LINES:]
        logs = [str(x)[:2000] for x in raw_logs]
        if sum(len(x) for x in logs) > MAX_AI_LOG_CHARS:
            logs = logs[-max(1, MAX_AI_LOG_LINES // 2):]
        proj_ctx: dict[str, Any] | None = None
        if req.job_id:
            proj_ctx = studio_db.get_project(req.job_id)
            if not proj_ctx:
                raise HTTPException(status_code=404, detail="Задача не найдена")
            if hasattr(manager, "get_logs"):
                job_logs = manager.get_logs(req.job_id)
                if isinstance(job_logs, list) and job_logs:
                    logs = [str(x)[:2000] for x in job_logs[-MAX_AI_LOG_LINES:]]
            if not error_text:
                error_text = str(proj_ctx.get("error_text") or proj_ctx.get("stage") or "").strip()[:MAX_AI_ERROR_CHARS]
        if not error_text and not logs:
            raise HTTPException(status_code=400, detail="Нет текста ошибки для разбора")
        try:
            return ai_assistant.diagnose_error(
                error_text,
                logs,
                json.dumps(_ai_system_info(proj_ctx), ensure_ascii=False),
                app_version=runtime.APP_VERSION,
                proxy_url=_ai_proxy_url(),
            )
        except ai_assistant.AIAssistantError as exc:
            _raise_ai_error(exc)
            raise

    @app.post("/api/ai/action")
    def ai_action(req: AiActionReq) -> dict:
        action = (req.action_id or "").strip()
        if action not in ai_assistant.ALLOWED_ACTIONS:
            raise HTTPException(status_code=400, detail="Неизвестное действие ИИ-помощника")
        job_id = (req.job_id or "").strip()

        if action == "switch_whisper_small":
            save_settings_payload({"WHISPER_MODEL": "small"})
            return {
                "ok": True, "action_id": action, "safe": True,
                "message": "Модель Whisper переключена на small",
            }

        if action == "switch_cpu_render":
            save_settings_payload({"FORCE_CPU_RENDER": "1"})
            return {
                "ok": True, "action_id": action, "safe": True,
                "message": "Рендер переключён на CPU (libx264)",
            }

        if action == "clear_cache":
            active = manager.active_source_cache_keys() if hasattr(manager, "active_source_cache_keys") else set()
            stats = source_cache.clear_source_cache(active_keys=active if isinstance(active, set) else set())
            freed_mb = round(int(stats.get("freed_bytes", 0)) / (1024 * 1024), 1)
            return {
                "ok": True,
                "action_id": action,
                "safe": True,
                "message": f"Временный кэш очищен ({freed_mb} МБ)",
                "stats": stats,
            }

        if action == "disable_retention":
            if not job_id:
                return {
                    "ok": True,
                    "action_id": action,
                    "safe": True,
                    "message": "Залипалка будет выключена в настройках нового проекта",
                }
            proj = studio_db.get_project(job_id)
            if not proj:
                raise HTTPException(status_code=404, detail="Задача не найдена")
            cfg = dict(proj.get("config") or {})
            cfg.update(
                {
                    "retention_enabled": False,
                    "retention_preset": "",
                    "retention_video": "",
                    "retention_videos": [],
                }
            )
            studio_db.update_project(job_id, config=cfg)
            return {
                "ok": True, "action_id": action, "safe": True,
                "message": "Залипалка выключена в конфиге задачи",
            }

        if action == "disable_hyperframes":
            if not job_id:
                return {
                    "ok": True,
                    "action_id": action,
                    "safe": True,
                    "message": "Моушн-графика будет выключена в настройках нового проекта",
                }
            proj = studio_db.get_project(job_id)
            if not proj:
                raise HTTPException(status_code=404, detail="Задача не найдена")
            cfg = dict(proj.get("config") or {})
            cfg["hf_enabled"] = False
            cp = dict(proj.get("checkpoint") or {})
            cp["slow_motion_hint"] = None
            studio_db.update_project(job_id, config=cfg, checkpoint=cp)
            return {
                "ok": True, "action_id": action, "safe": True,
                "message": "Моушн-графика выключена — останутся классические субтитры",
            }

        if action == "change_storage_dir":
            return {
                "ok": True,
                "action_id": action,
                "safe": False,
                "open_settings_storage": True,
                "message": "Откройте настройки и выберите папку хранения",
            }

        if action == "retry_job":
            retried = False
            if job_id:
                proj = studio_db.get_project(job_id)
                if proj and proj.get("status") in ("error", "failed", "cancelled", "interrupted"):
                    try:
                        manager.resume_project(job_id, restart=False)
                        retried = True
                    except RuntimeError as exc:
                        raise HTTPException(status_code=409, detail=str(exc))
            return {
                "ok": True,
                "action_id": action,
                "safe": True,
                "can_retry": True,
                "retried": retried,
                "message": "Задача перезапущена" if retried else "Задачу можно перезапустить",
            }

        raise HTTPException(status_code=400, detail="Неизвестное действие ИИ-помощника")

    @app.post("/api/ai/clip-copy")
    def ai_clip_copy(req: AiClipCopyReq) -> dict:
        _require_ai()
        transcript = (req.transcript or "").strip()
        if not transcript and req.clip_id:
            clip = studio_db.get_clip(req.clip_id)
            if not clip:
                raise HTTPException(status_code=404, detail="Клип не найден")
            proj = studio_db.get_project(clip["project_id"])
            if not proj:
                raise HTTPException(status_code=404, detail="Проект не найден")
            _src, _frag, min_start, max_end, _limit = _clip_editor_context(clip, proj)
            words = _merged_editor_words(clip, clip["project_id"], min_start, max_end)
            transcript = " ".join(str(w.get("word") or "").strip() for w in words).strip()
        if not transcript and req.job_id:
            words = studio_db.get_project_transcript(req.job_id)
            transcript = " ".join(
                str(w.get("word") or w.get("text") or "").strip() for w in words
            ).strip()
        if not transcript:
            raise HTTPException(status_code=400, detail="Нет текста клипа для генерации")
        try:
            return ai_assistant.generate_clip_copy(
                transcript,
                style=(req.style or "динамичный Shorts/Reels"),
                proxy_url=_ai_proxy_url(),
            )
        except ai_assistant.AIAssistantError as exc:
            _raise_ai_error(exc)
            raise

    @app.get("/api/onboarding/drives")
    def onboarding_drives() -> dict:
        return {"drives": runtime.list_storage_drives()}

    @app.post("/api/onboarding/complete")
    def complete_onboarding(payload: dict[str, Any]) -> dict:
        storage_root = str(payload.get("storage_root") or "").strip()
        if storage_root:
            try:
                Path(storage_root).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(status_code=400, detail=f"Не удалось создать папку хранения: {exc}")
        updates: dict[str, Any] = {"ONBOARDING_DONE": "1"}
        if storage_root:
            updates["STORAGE_ROOT"] = storage_root
        settings = save_settings_payload(updates)
        return {"ok": True, "settings": settings}

    @app.post("/api/network/test-proxy")
    def test_network_proxy(payload: dict[str, Any] = Body(default={})) -> dict:
        raw_proxy = str(payload.get("proxy") or "").strip()
        effective = network.normalize_proxy_url(raw_proxy) or network.resolve_active_proxy(probe_local=True)
        ok, detail = network.test_youtube_reachability(effective)
        return {
            "ok": ok,
            "proxy": network.mask_proxy_url(effective),
            "detail": sanitize_diagnostic_text(network.mask_proxy_url(detail)),
        }

    @app.get("/api/diagnostics/report")
    def get_diagnostics_report() -> dict:
        return {"report": _build_diagnostics_report()}

    @app.post("/api/system/repair")
    def repair_system() -> dict:
        if _jobs_busy() or server_repair.get_repair_status().get("running"):
            raise HTTPException(
                status_code=409,
                detail="Дождитесь завершения активной задачи или ремонта перед запуском самовосстановления",
            )
        if not server_repair._REPAIR_LOCK.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Самовосстановление уже выполняется")
        try:
            return server_repair.run_system_repair(manager)
        finally:
            server_repair._REPAIR_LOCK.release()

    @app.post("/api/system/repair/start")
    def start_repair_system() -> dict:
        if _jobs_busy():
            raise HTTPException(
                status_code=409,
                detail="Дождитесь завершения активной задачи перед запуском самовосстановления",
            )
        return server_repair.start_system_repair(manager)

    @app.get("/api/system/repair/status")
    def get_repair_system_status() -> dict:
        return server_repair.get_repair_status()

    @app.post("/api/system/clean-temp")
    @app.post("/api/temp-files/clear")
    @app.post("/api/system/temp-files/clear")
    def clean_temp_files() -> dict:
        if _jobs_busy():
            raise HTTPException(
                status_code=409,
                detail=(
                    "Сейчас выполняется активная задача или рендер — очистка временных файлов "
                    "недоступна. Дождитесь завершения и повторите."
                ),
            )
        try:
            if runtime.is_render_locked(paths.STORAGE_ROOT):
                raise HTTPException(
                    status_code=409,
                    detail="Сейчас выполняется активная задача или рендер — очистка временных файлов недоступна.",
                )
        except HTTPException:
            raise
        except Exception:
            pass
        return _clean_temp_dir(paths.TEMP_DIR)

    @app.get("/api/runtime-rules")
    def get_runtime_rules() -> dict:
        return runtime_rules.get_rules_status()

    @app.post("/api/runtime-rules/refresh")
    def refresh_runtime_rules() -> dict:
        runtime_rules.load_runtime_rules(force_refresh=True)
        return runtime_rules.get_rules_status()

    @app.get("/api/cuda/status")
    def cuda_status() -> dict:
        """Состояние ускорения NVIDIA CUDA (для карточки в Настройках)."""
        from core import cuda_installer

        state = cuda_installer.get_state()
        has_gpu = cuda_installer.has_nvidia_gpu()
        missing = transcriber._cuda_runtime_problem() if has_gpu else None
        return {
            "has_nvidia_gpu": has_gpu,
            "cuda_ready": bool(has_gpu and missing is None),
            "missing_lib": missing or "",
            "installing": bool(state.get("installing")),
            "progress_pct": float(state.get("progress_pct") or 0.0),
            "stage": str(state.get("stage") or ""),
            "error": str(state.get("error") or ""),
            "dll_dir": str(cuda_installer.dll_dir()),
        }

    @app.post("/api/cuda/install")
    def cuda_install() -> dict:
        """Запускает докачку CUDA в фоне (без дублей и без сети в тестах)."""
        from core import cuda_installer

        state = cuda_installer.get_state()
        has_gpu = cuda_installer.has_nvidia_gpu()
        missing = transcriber._cuda_runtime_problem() if has_gpu else None
        if has_gpu and missing is None:
            return {
                "ok": True,
                "already_ready": True,
                "has_nvidia_gpu": has_gpu,
                "cuda_ready": True,
                "installing": False,
                "progress_pct": 100.0,
                "stage": "Готово",
                "error": "",
                "dll_dir": str(cuda_installer.dll_dir()),
            }
        if state.get("installing"):
            return {"ok": True, "already_running": True, **cuda_status()}

        # Ручная кнопка сбрасывает «уже пробовали в этой сессии», иначе
        # автодокачка в воркере больше не повторится.
        transcriber._CUDA_AUTO_INSTALL_TRIED = False

        def _worker() -> None:
            try:
                cuda_installer.install_cuda_dlls(force=False)
            except Exception:
                log.exception("Сбой установки CUDA")

        threading.Thread(target=_worker, name="cuda-install", daemon=True).start()
        return {"ok": True, "started": True, **cuda_status()}

    @app.get("/api/vulkan/status")
    def vulkan_status() -> dict:
        """Состояние ускорения AMD / Intel GPU (whisper.cpp Vulkan)."""
        from core import vulkan_whisper_installer

        st = vulkan_whisper_installer.get_vulkan_whisper_status()
        st["whisper_backend"] = (os.environ.get("WHISPER_BACKEND") or "auto").strip().lower() or "auto"
        return st

    @app.post("/api/vulkan/install")
    def vulkan_install() -> dict:
        """Запускает скачивание и установку whisper.cpp (Vulkan) в фоне."""
        from core import vulkan_whisper_installer

        st = vulkan_whisper_installer.get_vulkan_whisper_status()
        if st.get("installed"):
            return {"ok": True, "already_ready": True, **st}
        if st.get("installing"):
            return {"ok": True, "already_running": True, **st}

        def _worker() -> None:
            try:
                vulkan_whisper_installer.install_vulkan_whisper(force=False)
            except Exception:
                log.exception("Сбой установки Vulkan whisper.cpp")

        threading.Thread(target=_worker, name="vulkan-install", daemon=True).start()
        return {"ok": True, "started": True, **vulkan_status()}

    @app.get("/api/hyperframes/status")
    def hyperframes_status() -> dict:
        """Статус локального рантайма моушн-графики HyperFrames."""
        from core import hyperframes_manager

        return hyperframes_manager.get_status()

    @app.post("/api/hyperframes/install")
    def hyperframes_install(payload: dict[str, Any] | None = Body(default=None)) -> dict:
        """Запускает установку портативного Node + HyperFrames в фоне."""
        from core import hyperframes_manager

        st = hyperframes_manager.get_status()
        if st.get("installing"):
            raise HTTPException(
                status_code=409,
                detail="Установка модуля моушн-графики уже выполняется",
            )
        force = bool(payload.get("force")) if isinstance(payload, dict) else False
        if st.get("ready") and not force:
            return {"ok": True, "already_ready": True, **st}
        res = hyperframes_manager.start_install(force=force)
        if res.get("already_running"):
            raise HTTPException(
                status_code=409,
                detail="Установка модуля моушн-графики уже выполняется",
            )
        return res

    @app.post("/api/hyperframes/cancel")
    def hyperframes_cancel() -> dict:
        """Отменяет текущую установку модуля моушн-графики."""
        from core import hyperframes_manager

        return {"ok": True, **hyperframes_manager.cancel_install()}

    @app.delete("/api/hyperframes")
    def hyperframes_remove() -> dict:
        """Удаляет установленный рантайм HyperFrames."""
        from core import hyperframes_manager

        try:
            return hyperframes_manager.remove_hyperframes()
        except hyperframes_manager.HyperframesError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/hyperframes/disable")
    def disable_project_hyperframes(project_id: str) -> dict:
        """Один клик «Отключить моушн-графику» для проекта (из подсказки)."""
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        cfg = dict(proj.get("config") or {})
        cfg["hf_enabled"] = False
        cp = dict(proj.get("checkpoint") or {})
        cp["slow_motion_hint"] = None
        updated = studio_db.update_project(project_id, config=cfg, checkpoint=cp)
        return {"ok": True, "project": _enrich_proj(updated or proj)}

    # ------------------------------------------------------ horizontal editor
    @app.post("/api/horizontal/source", status_code=202)
    def horizontal_source(req: HorizontalSourceReq) -> dict:
        try:
            return horizontal_jobs.start_source(req.source, force_redownload=req.force_redownload)
        except horizontal.BusyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/horizontal/cache")
    def horizontal_cache_list() -> dict:
        items = horizontal_jobs.list_cache()
        return {"cache": items, "items": items}

    @app.post("/api/horizontal/cache/{cache_id}/select")
    def horizontal_cache_select(cache_id: str) -> dict:
        try:
            return horizontal_jobs.select_cache(cache_id)
        except horizontal.BusyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "Видео не найдено в кэше.") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/api/horizontal/cache/{cache_id}")
    def horizontal_cache_delete(cache_id: str) -> dict:
        try:
            return horizontal_jobs.delete_cache(cache_id)
        except horizontal.BusyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "Видео не найдено в кэше.") from exc

    @app.post("/api/horizontal/cache/{cache_id}/draft")
    def horizontal_cache_draft(cache_id: str, req: HorizontalDraftReq) -> dict:
        try:
            return horizontal_jobs.save_cache_draft(cache_id, req.segments)
        except KeyError as exc:
            raise HTTPException(404, "Видео не найдено в кэше.") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.api_route("/api/media/horizontal/{source_id}", methods=["GET", "HEAD"])
    def horizontal_media(source_id: str) -> FileResponse:
        try:
            video = horizontal_jobs.media(source_id)
        except (KeyError, OSError, ValueError) as exc:
            raise HTTPException(404, "Видео недоступно. Откройте источник заново.") from exc
        # FileResponse handles byte ranges, If-Range, HEAD and 416 without buffering the VOD.
        mime = "video/webm" if video.suffix.lower() == ".webm" else "video/mp4"
        return FileResponse(video, media_type=mime, headers={"Cache-Control": "private, no-store"})

    @app.post("/api/horizontal/export", status_code=202)
    def horizontal_export(req: HorizontalExportReq) -> dict:
        banner = None
        if req.banner_file:
            banner = {
                "banner_file": req.banner_file,
                "banner_mode": req.banner_mode or "overlay",
                "banner_timing": req.banner_timing or "middle",
                "banner_at_sec": req.banner_at_sec,
                "banner_duration_sec": req.banner_duration_sec,
                "banner_scale": req.banner_scale if req.banner_scale is not None else 0.35,
                "banner_position": req.banner_position or "bottom",
                "banner_chromakey": req.banner_chromakey,
                "banner_bg_mode": req.banner_bg_mode,
                "banner_audio": req.banner_audio,
            }
        try:
            return horizontal_jobs.start_export(
                req.source_id, req.segments, merge=req.merge, copy=req.stream_copy,
                censor_profanity=req.censor_profanity, censor_mode=req.censor_mode,
                banner=banner,
            )
        except KeyError as exc:
            raise HTTPException(404, "Откройте источник заново.") from exc
        except horizontal.BusyError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/horizontal/state")
    def horizontal_state() -> dict:
        return horizontal_jobs.status()

    @app.get("/api/horizontal/jobs/{job_id}")
    def horizontal_status(job_id: str) -> dict:
        try:
            return horizontal_jobs.status(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Задача не найдена.") from exc

    @app.post("/api/horizontal/jobs/{job_id}/cancel")
    def horizontal_cancel(job_id: str) -> dict:
        try:
            return horizontal_jobs.cancel(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Задача не найдена.") from exc

    @app.post("/api/horizontal/jobs/{job_id}/open-folder")
    def horizontal_folder(job_id: str) -> dict:
        try:
            folder = horizontal_jobs.folder(job_id)
        except (KeyError, OSError) as exc:
            raise HTTPException(404, "Папка экспорта не найдена.") from exc
        try:
            return {"path": runtime.open_folder_native(folder)}
        except OSError as exc:
            raise HTTPException(500, "Не удалось открыть папку экспорта.") from exc

    # ------------------------------------------------------ standalone loader
    @app.post("/api/downloader/probe")
    def downloader_probe(req: DownloaderProbeReq) -> dict:
        from studio.server import media_loader

        try:
            return media_loader.probe_media(req.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)[-400:])

    @app.post("/api/downloader/start")
    def downloader_start(req: DownloaderStartReq) -> dict:
        from studio.server import media_loader

        try:
            task = media_loader.start_download(
                url=req.url,
                mode=req.mode,
                quality=req.quality,
                start_time=req.start_time,
                end_time=req.end_time,
                filename=req.filename,
                title=req.title,
                thumbnail=req.thumbnail,
            )
            return {"ok": True, "task": task, "downloads_dir": str(paths.downloads_dir())}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)[-400:])

    @app.get("/api/downloader/tasks")
    def downloader_tasks() -> dict:
        from studio.server import media_loader

        return {
            "tasks": media_loader.list_tasks(),
            "downloads_dir": str(paths.downloads_dir()),
        }

    @app.post("/api/downloader/cancel/{task_id}")
    def downloader_cancel(task_id: str) -> dict:
        from studio.server import media_loader

        task = media_loader.cancel_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Задача загрузки не найдена")
        return {"ok": True, "task": task}

    @app.post("/api/downloader/open-folder")
    def downloader_open_folder(req: DownloaderOpenFolderReq | None = Body(default=None)) -> dict:
        from studio.server import media_loader

        target = req.path if req is not None else None
        opened = media_loader.open_downloads_folder(target)
        return {"ok": True, "folder": str(paths.downloads_dir()), "opened_path": opened}

    @app.get("/api/models")
    def list_local_models() -> dict:
        sysinfo = check_system()
        hw = getattr(sysinfo, "hardware", None)
        cuda_ok = bool(getattr(hw, "whisper_cuda_ok", False))
        vram_mb = runtime.get_nvidia_vram_mb()
        requested = (os.environ.get("WHISPER_MODEL") or "auto").strip().lower() or "auto"
        effective_whisper = transcriber.resolve_whisper_model(
            requested, cuda_available=cuda_ok, vram_mb=vram_mb
        )
        return {
            "models": models_manager.list_models_status(),
            "whisper": {
                "requested": requested,
                "effective": effective_whisper,
                "cuda_available": cuda_ok,
                "gpu_name": getattr(hw, "gpu_name", "") if hw is not None else "",
                "vram_mb": vram_mb,
            },
        }

    @app.post("/api/models/{model_key}/download")
    def download_local_model(model_key: str) -> dict:
        if model_key not in models_manager.MODEL_REGISTRY:
            raise HTTPException(status_code=404, detail="Модель не найдена")
        return {"model": models_manager.start_background_download(model_key)}

    @app.delete("/api/models/{model_key}")
    def delete_local_model(model_key: str) -> dict:
        if model_key not in models_manager.MODEL_REGISTRY:
            raise HTTPException(status_code=404, detail="Модель не найдена")
        try:
            removed = models_manager.delete_model(model_key)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return {"ok": True, "removed": removed, "model": models_manager.get_model_status(model_key)}

    def _acquire_ytdlp_update() -> None:
        if not _YTDLP_UPDATE_LOCK.acquire(blocking=False):
            raise HTTPException(
                status_code=409,
                detail="Обновление yt-dlp уже выполняется. Дождитесь завершения.",
            )

    @app.post("/api/tools/update-ytdlp")
    def update_ytdlp() -> dict:
        """Совместимый эндпоинт: точный старый ответ {ok, version}, но под защитой от параллельного запуска."""
        _acquire_ytdlp_update()
        try:
            try:
                ver = downloader.update_ytdlp_binary()
            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Не удалось обновить yt-dlp: {str(exc)[-300:]}",
                ) from exc
            return {"ok": True, "version": ver}
        finally:
            _YTDLP_UPDATE_LOCK.release()

    @app.post("/api/ytdlp/update")
    def update_ytdlp_structured() -> dict:
        """Структурированное обновление yt-dlp для пульта/бота: обновлён / уже актуален."""
        _acquire_ytdlp_update()
        try:
            try:
                prev = str(downloader.get_ytdlp_version() or "").strip()
            except Exception:
                prev = ""
            try:
                ver = downloader.update_ytdlp_binary()
            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Не удалось обновить yt-dlp: {str(exc)[-300:]}",
                ) from exc
            new_ver = str(ver or "").strip()
            if not new_ver:
                try:
                    new_ver = str(downloader.get_ytdlp_version() or "").strip()
                except Exception:
                    new_ver = ""
            already_latest = bool(prev and new_ver and prev == new_ver)
            updated = bool(new_ver and not already_latest)
            if already_latest:
                message = f"yt-dlp уже актуален: {new_ver}"
            elif new_ver:
                message = f"yt-dlp обновлён до версии {new_ver}"
            else:
                message = "yt-dlp обновлён"
            return {
                "ok": True,
                "updated": updated,
                "already_latest": already_latest,
                "version": new_ver,
                "previous_version": prev,
                "message": message,
            }
        finally:
            _YTDLP_UPDATE_LOCK.release()

    @app.post("/api/youtube/login")
    def youtube_login() -> dict:
        from studio import desktop as desktop_mod

        res = desktop_mod.launch_youtube_login_process()
        logged_in = bool(res.get("logged_in"))
        ok = bool(res.get("ok")) and logged_in
        err = str(res.get("error") or "")
        if not logged_in and not err:
            err = "Вход в YouTube не завершён — авторизуйтесь в открытом окне перед закрытием."
        return {
            "ok": ok,
            "logged_in": logged_in,
            "cookies_count": int(res.get("cookies_count") or 0),
            "error": err,
        }

    @app.post("/api/youtube/logout")
    def youtube_logout() -> dict:
        youtube_auth.logout_youtube()
        return {"ok": True, "youtube_auth_ok": False}

    def _resolve_studio_self_port(request: Request) -> int:
        """Порт, на котором реально слушает этот Studio API (для BOCUT_STUDIO_URL бота)."""
        host = (request.headers.get("host") or "").strip()
        host_port = ""
        if host.startswith("["):
            if "]:" in host:
                host_port = host.rsplit("]:", 1)[1].strip()
        elif ":" in host:
            host_port = host.rsplit(":", 1)[1].strip()
        candidates: list[Any] = [
            eff_port,
            getattr(app.state, "server_port", None),
            getattr(app.state, "studio_port", None),
            host_port,
        ]
        try:
            candidates.append(request.url.port)
        except Exception:
            pass
        candidates.append(os.environ.get("STUDIO_PORT"))
        for candidate in candidates:
            if candidate is None or isinstance(candidate, bool):
                continue
            raw = str(candidate).strip()
            if not raw.isdigit():
                continue
            value = int(raw)
            if 1 <= value <= 65535:
                return value
        return 8000

    @app.post("/api/bot/start")
    def start_bot(request: Request) -> dict:
        with bot_lock:
            if shutdown_started.is_set():
                raise HTTPException(status_code=409, detail="Studio завершает работу")
            return _start_bot_locked(request)

    def _start_bot_locked(request: Request) -> dict:
        proc = app.state.bot_proc
        if proc is not None and proc.poll() is None:
            return {"running": True, "pid": proc.pid}
        # .env — источник истины: bot.main делает load_dotenv(override=True).
        # Синхронизируем TG_* до проверки и до Popen, иначе сохранённый в UI
        # токен не виден в os.environ текущего процесса.
        try:
            from utils import env_file

            env_map = env_file.load_env_map()
            for key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS"):
                if key not in env_map:
                    continue
                val = (env_map.get(key) or "").strip()
                if val:
                    os.environ[key] = val
                else:
                    os.environ.pop(key, None)
        except Exception:
            log.debug("bot env sync failed", exc_info=True)
        token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
        users = (os.environ.get("TG_ALLOWED_USER_IDS") or "").strip()
        if not token or not users:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Бот не запущен: заполните TG_BOT_TOKEN и TG_ALLOWED_USER_IDS "
                    "в настройках и нажмите «Сохранить»."
                ),
            )
        if runtime.is_frozen():
            cmd = [sys.executable, "--run-bot"]
            cwd = str(runtime.user_data_dir())
        else:
            cmd = [sys.executable, "-m", "bot.main"]
            cwd = str(PROJECT_ROOT)
        # stderr бота пишется в файл: нечитаемый PIPE переполняется на 4 КБ
        # логов, и процесс бота блокируется навсегда (зависание бота).
        _close_bot_log()
        logs_dir = runtime.logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / "bot.log"
        try:
            log_offset = log_path.stat().st_size if log_path.is_file() else 0
        except OSError:
            log_offset = 0
        bot_log = open(log_path, "a", encoding="utf-8", errors="replace")
        # Пробрасываем боту адрес и токен именно этого запущенного Studio API:
        # так Telegram-бот работает с той же БД/очередью/пресетами, без дублей.
        bot_port = _resolve_studio_self_port(request)
        bot_extra = {
            "BOCUT_STUDIO_URL": f"http://127.0.0.1:{int(bot_port)}",
            "BOCUT_STUDIO_TOKEN": str(resolved_token),
        }
        # Дочерний процесс бота — доверенный потребитель своего токена Telegram
        # (нужен для запуска без .env в тестах/портативном режиме).
        for env_key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS"):
            env_val = (os.environ.get(env_key) or "").strip()
            if env_val:
                bot_extra[env_key] = env_val
        bot_env = runtime.clean_subprocess_env(bot_extra)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=bot_env,
                stdout=subprocess.DEVNULL,
                stderr=bot_log,
                **runtime.subprocess_hidden_kwargs(),
            )
        except BaseException:
            bot_log.close()
            raise
        app.state.bot_proc = proc
        app.state.bot_log = bot_log
        # Даём боту время упасть на конфиге/сети и возвращаем понятную
        # ошибку в UI вместо молчаливого «не запустился».
        time.sleep(0.45)
        if proc.poll() is not None:
            _close_bot_log()
            tail = ""
            try:
                raw = log_path.read_text(encoding="utf-8", errors="replace")
                tail = raw[log_offset:][-900:].strip()
            except OSError:
                pass
            import re as _re

            tail = _re.sub(r"\b\d{6,}:[A-Za-z0-9_-]{10,}\b", "<TG_TOKEN>", tail)
            detail = (
                "Бот не запустился. Проверьте TG_BOT_TOKEN, TG_ALLOWED_USER_IDS "
                "и доступ к api.telegram.org."
            )
            if tail:
                detail = f"{detail}\n{sanitize_diagnostic_text(tail)}"
            raise HTTPException(status_code=500, detail=detail)
        return {"running": True, "pid": proc.pid}

    def _close_bot_log() -> None:
        handle = getattr(app.state, "bot_log", None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
            app.state.bot_log = None

    @app.post("/api/bot/stop")
    def stop_bot() -> dict:
        with bot_lock:
            return _stop_bot_locked()

    def _stop_bot_locked() -> dict:
        proc = app.state.bot_proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        app.state.bot_proc = None
        _close_bot_log()
        return {"running": False}

    # ---------------------------------------------- экспорт проектов в бота
    @app.post("/api/bot/export-project")
    def bot_export_project(req: BotExportProjectReq) -> dict:
        try:
            job = exporter.start_export(
                project_id=req.project_id,
                project_name=req.project_name,
                clip_ids=req.clip_ids or None,
                hashtags_template=req.hashtags_template,
                chat_id=req.chat_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"job": job}

    @app.get("/api/bot/export/{job_id}")
    def bot_export_status(job_id: str) -> dict:
        job = exporter.get_status(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Задача экспорта не найдена")
        return {"job": job}

    @app.post("/api/bot/export/{job_id}/cancel")
    def bot_export_cancel(job_id: str) -> dict:
        job = exporter.cancel(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Задача экспорта не найдена")
        return {"job": job}

    # ------------------------------------------------------------- streamers
    @app.get("/api/streamers")
    def list_streamers() -> dict:
        return {"streamers": studio_db.list_streamers()}

    def _validate_live_minutes(value: Any, *, lo: int = 1, hi: int = 60) -> int:
        try:
            minutes = int(value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"Длительность захвата должна быть от {lo} до {hi} минут"
            ) from exc
        if minutes < lo or minutes > hi:
            raise HTTPException(
                status_code=400, detail=f"Длительность захвата должна быть от {lo} до {hi} минут"
            )
        return minutes

    def _live_capture_http_error(exc: BaseException) -> HTTPException:
        if isinstance(exc, live_capture.LiveCaptureNotFound):
            return HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, (live_capture.LiveCaptureConflict, live_capture.LiveCaptureLimitError)):
            return HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, live_capture.LiveCaptureError):
            return HTTPException(status_code=400, detail=str(exc))
        return HTTPException(status_code=400, detail=str(exc) or "Ошибка захвата эфира")

    def _start_capture_response(snap: dict[str, Any]) -> dict:
        return {"ok": True, "capture": snap, "capture_id": snap.get("capture_id", "")}

    @app.post("/api/streamers")
    def create_streamer(req: StreamerCreateReq) -> dict:
        live_minutes = _validate_live_minutes(req.live_capture_minutes, lo=5, hi=60)
        try:
            st = streamers.create_streamer_entry(
                studio_db,
                url=req.url,
                name=req.name,
                auto_start=req.auto_start,
                check_interval_min=req.check_interval_min,
                preset=req.preset,
                live_capture_minutes=live_minutes,
                notify_live=req.notify_live,
                auto_capture_live=req.auto_capture_live,
                enabled=req.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Не удалось добавить канал: {exc}")
        return {"streamer": st, "streamers": studio_db.list_streamers()}

    @app.patch("/api/streamers/{streamer_id}")
    def patch_streamer(streamer_id: str, req: StreamerPatchReq) -> dict:
        st = studio_db.get_streamer(streamer_id)
        if not st:
            raise HTTPException(status_code=404, detail="Стример не найден")
        updates: dict[str, Any] = {}
        if req.name is not None:
            updates["name"] = req.name.strip() or st["name"]
        if req.url is not None and req.url.strip():
            new_url = req.url.strip()
            try:
                plat = streamers.detect_platform(new_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            updates["url"] = new_url
            updates["platform"] = plat
            if plat == "youtube":
                try:
                    cid, _ = streamers.resolve_youtube_channel(new_url)
                    updates["channel_id"] = cid
                except Exception as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
            else:
                updates["channel_id"] = ""
        if req.auto_start is not None:
            updates["auto_start"] = req.auto_start
        if req.auto_clip is not None:
            updates["auto_start"] = req.auto_clip
        if req.check_interval_min is not None:
            updates["check_interval_min"] = max(1, int(req.check_interval_min))
        if req.preset is not None:
            updates["preset"] = req.preset
        if req.new_vod_found is not None:
            updates["new_vod_found"] = req.new_vod_found
        if req.enabled is not None:
            updates["enabled"] = req.enabled
        if req.live_capture_minutes is not None:
            updates["live_capture_minutes"] = _validate_live_minutes(
                req.live_capture_minutes, lo=5, hi=60
            )
        if req.notify_live is not None:
            updates["notify_live"] = req.notify_live
        if req.auto_capture_live is not None:
            updates["auto_capture_live"] = req.auto_capture_live
        updated = studio_db.update_streamer(streamer_id, **updates)
        return {"streamer": updated, "streamers": studio_db.list_streamers()}

    @app.delete("/api/streamers/{streamer_id}")
    def delete_streamer(streamer_id: str) -> dict:
        if not studio_db.delete_streamer(streamer_id):
            raise HTTPException(status_code=404, detail="Стример не найден")
        return {"deleted": True, "streamers": studio_db.list_streamers()}

    def _check_streamers_impl(req: StreamerCheckReq | None) -> dict:
        sid = (req.streamer_id if req else None) or ""
        if sid.strip():
            try:
                res = streamers.check_streamer(
                    studio_db, manager, sid.strip(), live_capture=live_captures
                )
            except KeyError:
                raise HTTPException(status_code=404, detail="Стример не найден")
            return {"results": [res], "streamers": studio_db.list_streamers()}
        results = streamers.check_all_streamers(
            studio_db, manager, due_only=False, live_capture=live_captures
        )
        return {"results": results, "streamers": studio_db.list_streamers()}

    @app.post("/api/streamers/check")
    def check_streamers(req: StreamerCheckReq | None = Body(default=None)) -> dict:
        return _check_streamers_impl(req)

    @app.post("/api/streamers/{streamer_id}/check")
    def check_one_streamer(streamer_id: str) -> dict:
        if not studio_db.get_streamer(streamer_id):
            raise HTTPException(status_code=404, detail="Стример не найден")
        return _check_streamers_impl(StreamerCheckReq(streamer_id=streamer_id))

    @app.post("/api/streamers/{streamer_id}/cut-latest")
    def cut_latest_streamer_vod(streamer_id: str) -> dict:
        st = studio_db.get_streamer(streamer_id)
        if not st:
            raise HTTPException(status_code=404, detail="Стример не найден")
        if not st.get("last_vod_url"):
            check_res = streamers.check_streamer(
                studio_db, None, streamer_id, live_capture=live_captures
            )
            st = check_res.get("streamer") or st
        if not st.get("last_vod_url"):
            raise HTTPException(status_code=400, detail="На канале не найден ни один завершённый VOD")
        try:
            proj = streamers.enqueue_streamer_vod(studio_db, manager, st)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"project": proj, "streamer": studio_db.get_streamer(streamer_id)}

    @app.post("/api/streamers/{streamer_id}/live-capture/start")
    def start_streamer_live_capture(
        streamer_id: str, req: LiveCaptureStartReq | None = Body(default=None)
    ) -> dict:
        st = studio_db.get_streamer(streamer_id)
        if not st:
            raise HTTPException(status_code=404, detail="Стример не найден")
        raw_duration = (
            req.duration_minutes
            if req is not None and req.duration_minutes is not None
            else st.get("live_capture_minutes", 10)
        )
        duration = _validate_live_minutes(raw_duration, lo=1, hi=60)
        live_url = str(st.get("live_url") or st.get("url") or "").strip()
        live_title = str(
            (req.live_title if req is not None and req.live_title else "")
            or st.get("live_title")
            or ""
        ).strip()
        try:
            snap = live_captures.start_capture(
                live_url=live_url,
                duration_minutes=duration,
                config=dict(st.get("preset") or {}),
                streamer_id=streamer_id,
                streamer_name=str(st.get("name") or ""),
                live_title=live_title,
                live_stream_id=str(st.get("live_stream_id") or ""),
                live_started_at=str(st.get("live_started_at") or ""),
            )
        except live_capture.LiveCaptureError as exc:
            raise _live_capture_http_error(exc) from exc
        return _start_capture_response(snap)

    @app.post("/api/live-capture/start")
    def start_live_capture_url(req: LiveCaptureUrlReq) -> dict:
        url = str(req.url or "").strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Укажите корректную http(s)-ссылку на эфир")
        duration = _validate_live_minutes(req.duration_minutes, lo=1, hi=60)
        try:
            snap = live_captures.start_capture(
                live_url=url,
                duration_minutes=duration,
                config=dict(req.config or {}),
                streamer_name=str(req.streamer_name or "").strip(),
                live_title=str(req.live_title or "").strip(),
            )
        except live_capture.LiveCaptureError as exc:
            raise _live_capture_http_error(exc) from exc
        return _start_capture_response(snap)

    @app.get("/api/live-capture")
    def list_live_captures() -> dict:
        captures = live_captures.list_captures()
        active = [c for c in captures if c.get("active")]
        return {
            "captures": captures,
            "active": active,
            "active_count": len(active),
            "max_concurrent": live_captures.max_concurrent,
        }

    @app.post("/api/live-capture/{capture_id}/stop")
    def stop_live_capture(capture_id: str) -> dict:
        try:
            snap = live_captures.stop_and_clip(capture_id)
        except live_capture.LiveCaptureError as exc:
            raise _live_capture_http_error(exc) from exc
        return _start_capture_response(snap)

    @app.post("/api/live-capture/{capture_id}/cancel")
    def cancel_live_capture(capture_id: str) -> dict:
        try:
            snap = live_captures.cancel_capture(capture_id)
        except live_capture.LiveCaptureError as exc:
            raise _live_capture_http_error(exc) from exc
        return _start_capture_response(snap)

    # ------------------------------------------------------- static frontend
    # /assets монтируем только когда реально есть собранный index.html;
    # иначе отдаём понятную HTML-диагностику вместо сырого {"detail":"Not Found"}.
    index_file = dist_dir / "index.html"
    if index_file.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="studio-assets")

    _no_cache_headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        if not index_file.is_file():
            return HTMLResponse(
                content=_web_dist_diagnostic_html(dist_dir),
                status_code=200,
                headers=_no_cache_headers,
            )
        if full_path:
            try:
                dist_root = dist_dir.resolve()
                candidate = (dist_dir / full_path).resolve()
                inside = candidate.is_relative_to(dist_root)
            except OSError:
                inside = False
                candidate = index_file
            if inside and candidate.is_file():
                if candidate.name == "index.html":
                    return FileResponse(candidate, headers=_no_cache_headers)
                return FileResponse(candidate)
        return FileResponse(index_file, headers=_no_cache_headers)

    return app
