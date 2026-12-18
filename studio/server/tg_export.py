"""Прямой экспорт проектов boCut Studio в Telegram-бота через Bot API."""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from core import downloader, paths
from core.video_utils import (
    compress_video_for_telegram,
)
from core.video_utils import (
    target_video_kbps as target_video_kbps,  # noqa: PLC0414 - публичный реэкспорт для тестов/бота
)
from studio.server.config_bridge import (
    BOT_ID_ERROR,
    TG_INIT_ERROR,
    validate_telegram_target_ids,
)
from studio.server.db import StudioDB
from utils.diagnostics import sanitize_diagnostic_text
from utils.system_check import check_system, run_hidden

log = logging.getLogger("studio.tg_export")

TG_API_BASE = "https://api.telegram.org"
MAX_TG_UPLOAD_BYTES = 49 * 1024 * 1024


def resolve_bot_token() -> str:
    return (os.environ.get("TG_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()


def resolve_target_chat_id(explicit: str | None = None) -> str:
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    target = (os.environ.get("TG_TARGET_CHAT_ID") or "").strip()
    if target:
        return target
    raw_allowed = (
        os.environ.get("TG_ALLOWED_USER_IDS")
        or os.environ.get("ALLOWED_USER_IDS")
        or ""
    )
    for part in raw_allowed.replace(";", ",").replace(" ", ",").split(","):
        clean = part.strip()
        if clean:
            return clean
    return ""


def _plural_clips(n: int) -> str:
    mod100 = abs(n) % 100
    mod10 = abs(n) % 10
    if 11 <= mod100 <= 19:
        return "клипов"
    if mod10 == 1:
        return "клип"
    if 2 <= mod10 <= 4:
        return "клипа"
    return "клипов"


def _make_tg_client() -> httpx.Client:
    proxy = downloader._system_proxy()
    return httpx.Client(
        timeout=httpx.Timeout(connect=25.0, read=240.0, write=240.0, pool=25.0),
        proxy=proxy,
        follow_redirects=False,
    )


def _prepare_upload_file(
    mp4_path: Path,
    duration_sec: float,
    work_dir: Path,
) -> tuple[Path, bool]:
    """Возвращает путь к файлу <= 49 МБ. Оригинал никогда не изменяется."""
    if mp4_path.stat().st_size <= MAX_TG_UPLOAD_BYTES:
        return mp4_path, False

    sysinfo = check_system()
    if not sysinfo.ffmpeg:
        raise RuntimeError("FFmpeg не найден для сжатия клипа под лимит Telegram 49 МБ")

    dur = max(float(duration_sec or 0.0), 1.0)
    work_dir.mkdir(parents=True, exist_ok=True)
    out = work_dir / f"{mp4_path.stem}_tg_{secrets.token_hex(3)}.mp4"
    compressed = compress_video_for_telegram(
        mp4_path,
        out,
        ffmpeg=sysinfo.ffmpeg,
        duration_sec=dur,
        encoder=sysinfo.encoder or "libx264",
        audio_bitrate="96k",
        min_bytes=1,
        max_bytes=MAX_TG_UPLOAD_BYTES,
        timeout=600.0,
        run_fn=run_hidden,
    )
    compressed_path = Path(compressed)
    if not compressed_path.is_file():
        raise RuntimeError("Сжатый файл для Telegram не был создан.")
    compressed_size = compressed_path.stat().st_size
    if compressed_size > MAX_TG_UPLOAD_BYTES:
        raise RuntimeError(
            f"Файл после сжатия занимает {compressed_size} байт и всё равно "
            f"превышает лимит Telegram ({MAX_TG_UPLOAD_BYTES} байт)."
        )
    return compressed_path, True


def _telegram_error_message(status: int, text: str, description: str = "") -> str:
    haystack = f"{description} {text}".lower()
    if "bot can't send messages to the bot" in haystack:
        return BOT_ID_ERROR
    if "bot can't initiate conversation with a user" in haystack:
        return TG_INIT_ERROR
    if "bot was blocked by the user" in haystack:
        return "Пользователь заблокировал бота. Разблокируйте его в Telegram и попробуйте снова."
    if "chat not found" in haystack:
        return "Чат не найден. Проверьте Telegram ID и сначала нажмите /start у бота."
    detail = (description or text or "").strip()[:300]
    return f"Telegram API {status}: {detail}" if detail else f"Telegram API {status}"


def _tg_request_json(
    client: httpx.Client,
    token: str,
    method: str,
    *,
    data: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{TG_API_BASE}/bot{token}/{method}"
    resp = client.post(url, data=data, files=files)
    if resp.status_code >= 300:
        description = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                description = str(body.get("description") or "")
        except Exception:
            pass
        raise RuntimeError(
            _telegram_error_message(resp.status_code, resp.text, description)
        )
    payload = resp.json()
    if not payload.get("ok"):
        raise RuntimeError(
            _telegram_error_message(
                403,
                str(payload),
                str(payload.get("description") or ""),
            )
        )
    return payload.get("result") or {}


def _build_clip_caption(title: str, hashtags_template: str, tag: str) -> str:
    clean_title = (title or "Клип").strip()
    tmpl = (hashtags_template or "").strip()
    parts = [clean_title]
    if tmpl:
        parts.append(tmpl)
    if tag and tag not in tmpl:
        parts.append(tag)
    return "\n".join(parts).strip()[:1024]


class TgExporter:
    """Управляет фоновой отправкой проектов в Telegram-бота и хранит статус задач."""

    def __init__(
        self,
        db: StudioDB,
        client_factory: Callable[[], httpx.Client] | None = None,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}

    MAX_JOBS = 50

    def _job_is_active_locked(self, job_id: str, state: dict[str, Any]) -> bool:
        if str(state.get("status") or "") in ("queued", "running"):
            return True
        th = self._threads.get(job_id)
        return bool(th is not None and th.is_alive())

    def _prune_jobs_locked(self, max_jobs: int | None = None) -> int:
        limit = max(1, int(max_jobs or self.MAX_JOBS))
        removed = 0
        for jid in list(self._jobs.keys()):
            if len(self._jobs) <= limit:
                break
            state = self._jobs.get(jid)
            if state is not None and self._job_is_active_locked(jid, state):
                continue
            self._jobs.pop(jid, None)
            self._cancels.pop(jid, None)
            self._threads.pop(jid, None)
            removed += 1
        return removed

    def has_active_jobs(self) -> bool:
        with self._lock:
            return any(
                self._job_is_active_locked(jid, st)
                for jid, st in self._jobs.items()
            )

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1 for jid, st in self._jobs.items()
                if self._job_is_active_locked(jid, st)
            )

    def stop_all(self, timeout: float = 3.0) -> int:
        with self._lock:
            evs = list(self._cancels.values())
            threads = list(self._threads.values())
        for ev in evs:
            ev.set()
        deadline = time.monotonic() + max(0.0, float(timeout))
        for th in threads:
            if th is threading.current_thread() or not th.is_alive():
                continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            th.join(timeout=rem)
        return len(evs)

    def start_export(
        self,
        project_id: str,
        project_name: str = "",
        clip_ids: list[str] | None = None,
        hashtags_template: str = "",
        chat_id: str | None = None,
    ) -> dict[str, Any]:
        proj = self.db.get_project(project_id)
        if not proj:
            raise KeyError("Проект не найден")

        token = resolve_bot_token()
        if not token:
            raise ValueError(
                "Не задан TG_BOT_TOKEN (или BOT_TOKEN) в Настройках / .env"
            )
        target_chat = resolve_target_chat_id(chat_id)
        if not target_chat:
            raise ValueError(
                "Не задан TG_TARGET_CHAT_ID или TG_ALLOWED_USER_IDS для отправки в Telegram"
            )
        validate_telegram_target_ids(token, chat_id=target_chat)

        all_clips = self.db.list_clips(project_id)
        wanted = set(clip_ids) if clip_ids else None
        selected: list[dict] = []
        for c in all_clips:
            if wanted is not None and c["id"] not in wanted:
                continue
            mp4 = str(c.get("mp4_path") or "").strip()
            if c.get("status") == "ready" and mp4 and Path(mp4).is_file():
                selected.append(c)

        if not selected:
            raise ValueError("Нет готовых клипов для отправки в Telegram")

        clean_name = (project_name or "").strip() or str(proj.get("title") or project_id).strip()
        job_id = secrets.token_hex(6)
        ev = threading.Event()
        state: dict[str, Any] = {
            "job_id": job_id,
            "project_id": project_id,
            "tg_project_id": None,
            "tag": "",
            "name": clean_name,
            "chat_id": target_chat,
            "status": "running",
            "total": len(selected),
            "done": 0,
            "failed": 0,
            "current_clip_id": None,
            "error": "",
            "items": [
                {
                    "clip_id": c["id"],
                    "title": c.get("title") or f"Клип #{int(c.get('index_num', 0)) + 1}",
                    "status": "queued",
                    "file_id": "",
                    "error": "",
                }
                for c in selected
            ],
        }
        with self._lock:
            self._jobs[job_id] = state
            self._cancels[job_id] = ev
            thread = threading.Thread(
                target=self._run_export,
                args=(job_id, project_id, clean_name, target_chat, token, selected, hashtags_template),
                daemon=True,
                name=f"tg-export-{job_id}",
            )
            self._threads[job_id] = thread
            self._prune_jobs_locked()
            try:
                thread.start()
            except Exception:
                self._threads.pop(job_id, None)
                self._cancels.pop(job_id, None)
                self._jobs.pop(job_id, None)
                raise
        return self.get_status(job_id) or state

    def get_status(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._jobs.get(job_id)
            if not st:
                return None
            return {
                **st,
                "items": [dict(it) for it in st["items"]],
            }

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._cancels.get(job_id)
            st = self._jobs.get(job_id)
        if ev is not None:
            ev.set()
        if st is None:
            return None
        return self.get_status(job_id)

    def _run_export(
        self,
        job_id: str,
        project_id: str,
        clean_name: str,
        target_chat: str,
        token: str,
        selected: list[dict],
        hashtags_template: str,
    ) -> None:
        with self._lock:
            ev = self._cancels[job_id]
            state = self._jobs[job_id]

        work_dir = paths.TEMP_DIR / f"tg_export_{job_id}"
        factory = self.client_factory or _make_tg_client
        cancelled = False

        try:
            tg_proj = self.db.create_tg_project(
                project_id=project_id,
                name=clean_name,
                chat_id=target_chat,
            )
            tg_pid = int(tg_proj["id"])
            tag = str(tg_proj["tag"])
            with self._lock:
                state["tg_project_id"] = tg_pid
                state["tag"] = tag

            if ev.is_set():
                with self._lock:
                    state["status"] = "cancelled"
                return
            with factory() as client:
                total = len(selected)
                header = f"📁 Проект: {clean_name} ({total} {_plural_clips(total)}) · {tag}"
                _tg_request_json(
                    client,
                    token,
                    "sendMessage",
                    data={"chat_id": target_chat, "text": header},
                )

                for idx, clip in enumerate(selected):
                    if ev.is_set():
                        cancelled = True
                        break

                    with self._lock:
                        state["current_clip_id"] = clip["id"]
                        state["items"][idx]["status"] = "uploading"

                    mp4_path = Path(str(clip["mp4_path"]))
                    title = str(clip.get("title") or f"Клип #{int(clip.get('index_num', idx)) + 1}")
                    caption = _build_clip_caption(title, hashtags_template, tag)
                    temp_created = False
                    upload_path = mp4_path

                    try:
                        upload_path, temp_created = _prepare_upload_file(
                            mp4_path,
                            float(clip.get("duration_sec") or 0.0),
                            work_dir,
                        )
                        if ev.is_set():
                            cancelled = True
                            break
                        upload_size = upload_path.stat().st_size
                        if upload_size > MAX_TG_UPLOAD_BYTES:
                            raise RuntimeError(
                                f"Файл перед отправкой занимает {upload_size} байт и "
                                f"превышает лимит Telegram ({MAX_TG_UPLOAD_BYTES} байт)."
                            )
                        with upload_path.open("rb") as fh:
                            res = _tg_request_json(
                                client,
                                token,
                                "sendDocument",
                                data={
                                    "chat_id": target_chat,
                                    "caption": caption,
                                    "disable_content_type_detection": "true",
                                },
                                files={"document": (mp4_path.name, fh, "video/mp4")},
                            )
                        video_obj = res.get("document") or res.get("video") or res.get("animation") or {}
                        file_id = str(video_obj.get("file_id") or "")
                        self.db.add_tg_project_clip(
                            tg_project_id=tg_pid,
                            clip_id=str(clip["id"]),
                            title=title,
                            caption=caption,
                            file_id=file_id,
                            file_path=str(mp4_path),
                            order_index=idx,
                        )
                        with self._lock:
                            state["items"][idx]["status"] = "sent"
                            state["items"][idx]["file_id"] = file_id
                            state["done"] += 1
                    except Exception as exc:
                        err_txt = sanitize_diagnostic_text(str(exc).replace(token, "***"))[:300]
                        log.warning("Ошибка отправки клипа %s в Telegram: %s", clip["id"], err_txt)
                        with self._lock:
                            state["items"][idx]["status"] = "error"
                            state["items"][idx]["error"] = err_txt
                            state["failed"] += 1
                    finally:
                        if temp_created and upload_path.exists():
                            try:
                                upload_path.unlink()
                            except OSError:
                                pass

                    if idx < total - 1:
                        # Небольшая пауза между сообщениями во избежание flood-limit Telegram
                        if ev.wait(0.35):
                            cancelled = True
                            break

            with self._lock:
                state["current_clip_id"] = None
                if cancelled or ev.is_set():
                    for item in state["items"]:
                        if item["status"] == "uploading":
                            item["status"] = "queued"
                    state["status"] = "cancelled"
                elif state["done"] == 0 and state["failed"] > 0:
                    state["status"] = "error"
                    state["error"] = "Не удалось отправить ни одного клипа в Telegram"
                else:
                    state["status"] = "done"
        except Exception as exc:
            err_txt = sanitize_diagnostic_text(str(exc).replace(token, "***"))[:400]
            log.error("Сбой экспорта проекта %s в Telegram: %s", project_id, err_txt)
            with self._lock:
                state["current_clip_id"] = None
                state["status"] = "error"
                state["error"] = err_txt
        finally:
            with self._lock:
                if self._threads.get(job_id) is threading.current_thread():
                    self._threads.pop(job_id, None)
                self._prune_jobs_locked()
            shutil.rmtree(work_dir, ignore_errors=True)
