"""Фоновый менеджер задач boCut Studio: 1 тяжёлый проект + лёгкий пул перерендера."""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import (
    ai,
    downloader,
    paths,
    processor,
    publisher,
    runtime,
    source_cache,
    splitter,
    time_range,
    transcriber,
    webcam_detect,
)
from core.downloader import DownloadCancelled
from core.fs_utils import safe_unlink
from core.pipeline import (
    CLIP_BOUNDARY_ADJUST_LIMIT,
    MIN_EDITABLE_CLIP_DURATION,
    JobConfig,
    run_job,
)
from core.processor import CancelledError, Renderer, SplitSettings, render_clips, split_heights
from studio.server.config_bridge import RETENTION_KEYS, build_job_config, merge_studio_config
from studio.server.db import StudioDB
from utils.diagnostics import sanitize_diagnostic_text
from utils.system_check import check_system, run_hidden

log = logging.getLogger("studio.jobs")


def _words_for_clip_interval(
    clip: dict,
    transcript: list[dict] | None,
    start_sec: float,
    end_sec: float,
) -> list[dict]:
    """Use the complete project transcript for a rerendered clip interval.

    Existing clip words carry manual text edits and hidden/censored flags.  The
    transcript fills any newly requested context and the old flags are matched
    back by timestamps.
    """
    existing = [dict(w) for w in (clip.get("words") or []) if isinstance(w, dict)]
    transcript = [dict(w) for w in (transcript or []) if isinstance(w, dict)]
    if not transcript:
        return [
            dict(w) for w in existing
            if _word_overlaps(w, start_sec, end_sec)
        ]

    def old_for(tw: dict) -> dict | None:
        try:
            ts, te = float(tw.get("start", 0.0)), float(tw.get("end", 0.0))
        except (TypeError, ValueError):
            return None
        for old in reversed(existing):
            try:
                if abs(float(old.get("start", 0.0)) - ts) <= 0.03 and abs(float(old.get("end", 0.0)) - te) <= 0.03:
                    return old
            except (TypeError, ValueError):
                continue
        return None

    result: list[dict] = []
    seen: set[tuple[float, float, str]] = set()
    for tw in transcript:
        try:
            ts, te = float(tw.get("start", 0.0)), float(tw.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        text = str(tw.get("word") or "").strip()
        if not text or te <= start_sec or ts >= end_sec:
            continue
        item = {"word": text, "start": ts, "end": te}
        old = old_for(tw)
        if old:
            item.update({k: old[k] for k in ("word", "hidden", "censored") if k in old})
        key = (round(ts, 3), round(te, 3), str(item.get("word") or ""))
        if key not in seen:
            result.append(item)
            seen.add(key)
    for old in existing:
        if not _word_overlaps(old, start_sec, end_sec):
            continue
        try:
            key = (
                round(float(old.get("start", 0.0)), 3),
                round(float(old.get("end", 0.0)), 3),
                str(old.get("word") or ""),
            )
        except (TypeError, ValueError):
            continue
        if key not in seen:
            result.append(old)
            seen.add(key)
    result.sort(key=lambda w: (float(w.get("start", 0.0)), float(w.get("end", 0.0))))
    return result


def _word_overlaps(word: dict, start_sec: float, end_sec: float) -> bool:
    try:
        return float(word.get("end", 0.0)) > start_sec and float(word.get("start", 0.0)) < end_sec
    except (TypeError, ValueError):
        return False


def _project_out_dir(proj: dict) -> Path:
    return paths.resolve_project_dir(
        str(proj.get("output_dir") or ""),
        str(proj.get("id") or ""),
    )


def _project_clips_dir(proj: dict) -> Path:
    return paths.resolve_project_clips_dir(_project_out_dir(proj))


def _project_range_bounds(proj: dict) -> tuple[float | None, float | None]:
    cfg = proj.get("config") or {}
    try:
        return time_range.normalize_time_range(cfg.get("range_start"), cfg.get("range_end"))
    except (TypeError, ValueError):
        return None, None


def _prepare_range_checkpoint(
    cp: dict,
    cfg_range: tuple[float | None, float | None],
) -> tuple[dict, bool, bool]:
    """Сбрасывает чекпоинт при смене диапазона и проставляет range metadata."""
    had_cp = bool(cp)
    mismatch = False
    if cp and (cp.get("range_start"), cp.get("range_end")) != cfg_range:
        cp = {}
        had_cp = False
        mismatch = True
    if had_cp or cfg_range != (None, None):
        cp["range_start"], cp["range_end"] = cfg_range
    else:
        cp.pop("range_start", None)
        cp.pop("range_end", None)
    return cp, had_cp, mismatch


def _project_work_dir(project_id: str, proj: dict | None = None) -> Path:
    if proj is not None:
        return _project_out_dir(proj) / "source"
    return paths.TEMP_DIR / f"studio_{project_id}"


def _hf_raw_words_from_clip(
    words_data: list[dict] | None,
    clip_start: float,
    clip_end: float,
    *,
    time_offset: float = 0.0,
) -> list[dict[str, Any]]:
    """Готовит слова в локальной шкале клипа (0..duration) для HyperFrames."""
    out: list[dict[str, Any]] = []
    for w in words_data or []:
        if not isinstance(w, dict) or w.get("hidden"):
            continue
        try:
            ws = float(w.get("start") or 0.0) + float(time_offset)
            we = float(w.get("end") or ws) + float(time_offset)
        except (TypeError, ValueError):
            continue
        if we <= clip_start or ws >= clip_end:
            continue
        rel_s = max(0.0, ws - clip_start)
        rel_e = min(clip_end - clip_start, we - clip_start)
        if rel_e <= rel_s + 0.02:
            continue
        text = "***" if w.get("censored") else str(w.get("word") or "").strip()
        if not text:
            continue
        out.append({"word": text, "start": round(rel_s, 3), "end": round(rel_e, 3)})
    return out


def _hf_hook_text(job_cfg: Any, clip_hook_text: str | None = None) -> str:
    if not getattr(job_cfg, "hook_enabled", False):
        return ""
    manual = str(getattr(job_cfg, "hook_text", "") or "").strip()
    ai_hook = str(clip_hook_text or "").strip()
    return manual or ai_hook


def _hf_events_for_rerender(
    job_cfg: Any,
    *,
    clip_title: str,
    raw_words: list[dict[str, Any]],
    duration: float,
    hook_text: str,
    log_fn: Callable[[str], None] | None = None,
    cancel_event: Any = None,
) -> list[dict[str, Any]]:
    """Возвращает сохранённые AI-плашки клипа либо генерирует их для перерендера."""
    existing = getattr(job_cfg, "hf_overlay_events", None)
    if isinstance(existing, list):
        return [dict(ev) for ev in existing if isinstance(ev, dict)]
    if not (
        bool(getattr(job_cfg, "hf_enabled", False))
        and bool(getattr(job_cfg, "hf_ai_overlays", False))
    ):
        return []
    log_fn = log_fn or (lambda _msg: None)
    try:
        from core import hyperframes_manager

        if not hyperframes_manager.is_ready():
            return []
    except Exception:
        return []
    ai_cfg = ai.load_config()
    try:
        from core import hyperframes_script
    except Exception as exc:
        log_fn(f"AI-плашки HyperFrames недоступны ({exc})")
        return []
    clip_text = " ".join(str(w.get("word") or "") for w in raw_words)[:2000] or clip_title
    return hyperframes_script.generate_overlay_events(
        clip_text,
        raw_words,
        duration,
        title=clip_title,
        hook_text=hook_text,
        hook_duration=(
            max(2.5, min(3.5, float(getattr(job_cfg, "hook_duration_sec", 3.2) or 3.2)))
            if hook_text
            else 0.0
        ),
        cfg=ai_cfg,
        log=log_fn,
        cancel_event=cancel_event,
    )


def write_last_error_log(
    project_id: str,
    title: str,
    source: str,
    mode: str,
    tb_text: str,
) -> Path | None:
    """Сохраняет полный traceback последней ошибки пайплайна в USER_DATA_DIR/logs/last_error.log."""
    try:
        logs_dir = runtime.logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        err_path = logs_dir / "last_error.log"
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        body = (
            f"timestamp={stamp}\n"
            f"app_version={runtime.APP_VERSION}\n"
            f"project_id={project_id}\n"
            f"title={title}\n"
            f"mode={mode}\n"
            f"source={sanitize_diagnostic_text(source)}\n"
            f"---\n"
            f"{sanitize_diagnostic_text(tb_text).rstrip()}\n"
        )
        err_path.write_text(sanitize_diagnostic_text(body), encoding="utf-8")
        return err_path
    except Exception:
        return None


def _make_thumb(ffmpeg: str, mp4_path: Path, thumb_path: Path, duration: float) -> str:
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    ts = min(1.5, max(0.2, duration * 0.25))
    proc = run_hidden(
        [
            ffmpeg, "-y", "-v", "error", "-ss", f"{ts:.2f}",
            "-i", str(mp4_path), "-frames:v", "1", "-vf", "scale=360:-2",
            str(thumb_path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode == 0 and thumb_path.is_file() and thumb_path.stat().st_size > 0:
        return str(thumb_path)
    return ""


def _build_clip_ass(
    words_data: list[dict],
    clip_start: float,
    clip_end: float,
    ass_path: Path,
    job_cfg,
    time_offset: float = 0.0,
    top_badge: str | None = None,
    timed_plan: tuple[float, float] | None = None,
    hook_text_override: str | None = None,
    clip_hook_text: str | None = None,
) -> tuple[Path | None, Path | None]:
    """Собирает ASS-файл для одного клипа из сохранённых words_json без повторного Whisper."""
    explicit_hook = (hook_text_override or "").strip()
    manual_hook = job_cfg.hook_text.strip()
    ai_hook = (clip_hook_text or "").strip()
    eff_hook_text = explicit_hook or manual_hook or ai_hook
    hook_cfg = (
        {
            "enabled": True,
            "text": eff_hook_text,
            "size": job_cfg.hook_font_size or job_cfg.hook_size,
            "font_size": job_cfg.hook_font_size or job_cfg.hook_size,
            "font_name": job_cfg.hook_font_name or job_cfg.sub_font or "Montserrat ExtraBold",
            "color": job_cfg.hook_text_color or job_cfg.hook_color,
            "text_color": job_cfg.hook_text_color or job_cfg.hook_color,
            "y": job_cfg.hook_y,
            "x_pct": job_cfg.hook_x_pct,
            "y_pct": job_cfg.hook_y_pct,
            "bg_style": job_cfg.hook_bg_style,
            "bg_color": job_cfg.hook_bg_color,
            "bg_opacity": job_cfg.hook_bg_opacity,
            "outline_width": job_cfg.hook_outline_width,
            "duration_sec": job_cfg.hook_duration_sec,
            "max_width_pct": job_cfg.hook_max_width_pct,
            "uppercase": job_cfg.hook_uppercase,
        }
        if job_cfg.hook_enabled and eff_hook_text
        else None
    )

    has_retention = processor.retention_is_configured(
        bool(getattr(job_cfg, "retention_enabled", True)),
        getattr(job_cfg, "retention_preset", None),
        getattr(job_cfg, "retention_videos", None),
        getattr(job_cfg, "retention_video", None),
    )
    if job_cfg.sub_margin_v is not None:
        margin_v = int(job_cfg.sub_margin_v)
    else:
        margin_v = 400
        test_split = getattr(job_cfg, "split", None)
        if test_split is not None and not test_split.cam_top:
            _, h_scr = split_heights(test_split.cam_pct)
            margin_v = 1920 - h_scr + 30
    margin_v = processor.safe_subtitle_margin_v(
        getattr(job_cfg, "crop_mode", None),
        margin_v,
        split=getattr(job_cfg, "split", None),
        retention_video=has_retention,
        font_size=int(
            job_cfg.sub_size
            or (96 if job_cfg.sub_style == "Караоке" else 72)
        ),
    )

    if hook_cfg is not None:
        try:
            hook_base_y = (
                float(hook_cfg.get("y_pct")) * 1920.0 / 100.0
                if hook_cfg.get("y_pct") is not None
                else float(hook_cfg.get("y") or 220)
            )
        except (TypeError, ValueError):
            hook_base_y = 220.0
        safe_y = processor.safe_hook_y_position(
            getattr(job_cfg, "crop_mode", None),
            hook_base_y,
            hook_font_size=hook_cfg.get("font_size") or hook_cfg.get("size") or 58,
            split=getattr(job_cfg, "split", None),
            retention_video=has_retention,
        )
        if "hook_y_pct" in (getattr(getattr(job_cfg, "edits", None), "typography", None) or {}):
            safe_y = round(hook_base_y)
        hook_cfg["y"] = safe_y
        hook_cfg["y_pct"] = round(safe_y * 100.0 / 1920.0, 3)

    fonts_dir: Path | None = None
    font = job_cfg.sub_font or ("Montserrat ExtraBold" if job_cfg.sub_style == "Караоке" else "Arial")
    hook_font = str(getattr(job_cfg, "hook_font_name", "") or "").strip().lower()
    if str(font).strip().lower().startswith("montserrat") or (
        job_cfg.hook_enabled and hook_font.startswith("montserrat")
    ):
        fonts_dir = runtime.fonts_dir()

    words = [
        transcriber.Word(
            float(w["start"]) + time_offset,
            float(w["end"]) + time_offset,
            str(w["word"]),
            hidden=bool(w.get("hidden")),
            censored=bool(w.get("censored")),
        )
        for w in (words_data or [])
        if str(w.get("word") or "").strip()
    ]

    pause_dur = 0.0
    if timed_plan is not None and job_cfg.banner is not None and getattr(job_cfg.banner, "pause_video", False):
        pause_dur = max(0.0, float(timed_plan[1]) - float(timed_plan[0]))
        insert_abs = clip_start + float(timed_plan[0])
        shifted_words: list[transcriber.Word] = []
        for w in words:
            if w.start >= insert_abs:
                shifted_words.append(
                    transcriber.Word(
                        round(w.start + pause_dur, 3),
                        round(w.end + pause_dur, 3),
                        w.text,
                        hidden=w.hidden,
                        censored=w.censored,
                    )
                )
            elif w.end > insert_abs:
                shifted_words.append(
                    transcriber.Word(
                        w.start,
                        round(max(w.start + 0.05, insert_abs), 3),
                        w.text,
                        hidden=w.hidden,
                        censored=w.censored,
                    )
                )
            else:
                shifted_words.append(w)
        words = shifted_words

    eff_end = clip_end + pause_dur
    duration = max(0.2, eff_end - clip_start)
    if job_cfg.subs_enabled and words:
        if job_cfg.sub_style == "Караоке":
            cues = transcriber.build_karaoke_cues(words, clip_start, eff_end)
            transcriber.write_ass_karaoke(
                cues,
                ass_path,
                accent=job_cfg.sub_accent,
                uppercase=job_cfg.sub_caps,
                size=int(job_cfg.sub_size or 96),
                margin_v=margin_v,
                font_name=font,
                hook=hook_cfg,
                clip_duration=duration,
                top_badge=top_badge,
                subtitle_x_pct=getattr(getattr(job_cfg, "edits", None), "subtitle_x", 50),
                subtitle_y_pct=getattr(job_cfg, "subtitle_y_pct", None),
                text_color=getattr(job_cfg, "sub_color", "#FFFFFF"),
                accent_color=getattr(job_cfg, "sub_accent_color", ""),
                outline_color=getattr(job_cfg, "sub_outline_color", "#000000"),
                outline_enabled=getattr(job_cfg, "sub_outline_enabled", True),
                highlight_enabled=getattr(job_cfg, "sub_highlight_enabled", True),
            )
        else:
            events = transcriber.phrases_to_events(transcriber.group_words(words))
            transcriber.write_ass_events(
                events,
                clip_start,
                eff_end,
                ass_path,
                margin_v=margin_v,
                font_name=font,
                font_size=int(job_cfg.sub_size or 72),
                hook=hook_cfg,
                top_badge=top_badge,
                subtitle_x_pct=getattr(getattr(job_cfg, "edits", None), "subtitle_x", 50),
                subtitle_y_pct=getattr(job_cfg, "subtitle_y_pct", None),
                text_color=getattr(job_cfg, "sub_color", "#FFFFFF"),
                accent_color=getattr(job_cfg, "sub_accent_color", ""),
                outline_color=getattr(job_cfg, "sub_outline_color", "#000000"),
                outline_enabled=getattr(job_cfg, "sub_outline_enabled", True),
                highlight_enabled=getattr(job_cfg, "sub_highlight_enabled", True),
            )
        return ass_path, fonts_dir

    if hook_cfg is not None or (top_badge and str(top_badge).strip()):
        transcriber.write_ass_hook(duration, ass_path, hook=hook_cfg, font_name=font, top_badge=top_badge)
        return ass_path, fonts_dir

    return None, None


def _maybe_autodetect_split(
    job_cfg: JobConfig,
    src_media: Path,
    ffmpeg: str,
) -> tuple[float, float, float, float] | None:
    """Если включён split без зафиксированной вебки — пробует найти её локально до рендера."""
    if not (
        job_cfg.crop_mode in ("split", "webcam_retention", "webcam_blur")
        and job_cfg.split is not None
        and job_cfg.auto_detect_webcam
    ):
        return None
    if not src_media.is_file():
        return None
    try:
        frames = webcam_detect.grab_probe_frames(
            src_media, count=3, ffmpeg_location=Path(ffmpeg).parent
        )
        det = webcam_detect.detect_webcam_with_fallback(frames) if frames else None
        if not det:
            return None
        reg = (
            round(float(det["cx"]), 4),
            round(float(det["cy"]), 4),
            round(float(det["cw"]), 4),
            round(float(det["ch"]), 4),
        )
        job_cfg.split = SplitSettings(
            region=reg,
            cam_top=job_cfg.split.cam_top,
            cam_pct=job_cfg.split.cam_pct,
            separator=job_cfg.split.separator,
            sep_color=job_cfg.split.sep_color,
            region_locked=True,
        )
        return reg
    except Exception as exc:
        log.warning("Не удалось автоопределить вебку для %s: %s", src_media.name, exc)
        return None


NON_BLOCKING_STATUSES = frozenset({"ready", "error", "failed", "cancelled", "interrupted"})


class JobManager:
    """Управляет приоритетной очередью проектов с поколениями запусков и быстрым пулом."""

    def __init__(self, db: StudioDB) -> None:
        self.db = db
        # Приоритизация уже активного проекта вызывает get_queue_snapshot под _cond.
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._cancelled_tokens: set[tuple[str, int]] = set()
        self._pending_queue: list[tuple[str, int]] = []
        self._run_tokens: dict[str, int] = {}
        self._active_project_id: str | None = None
        self._active_token: tuple[str, int] | None = None
        self._interrupt_requested: set[tuple[str, int]] = set()
        self._cancel_events: dict[tuple[str, int], threading.Event] = {}
        self._renderers: dict[tuple[str, int], Renderer] = {}
        self._active_procs: dict[tuple[str, int], set[Any]] = {}
        self._logs: dict[str, deque[str]] = {}
        self._batch_jobs: dict[str, dict[str, Any]] = {}
        self._batch_cancels: dict[str, threading.Event] = {}
        self._batch_rerender_jobs: dict[str, dict[str, Any]] = {}
        self._batch_rerender_cancels: dict[str, threading.Event] = {}
        self._batch_rerender_renderers: dict[str, Renderer] = {}
        self._batch_rerender_payloads: dict[tuple[str, int], tuple[list[str], dict[str, Any], threading.Event, Renderer]] = {}
        self._single_rerender_targets: dict[str, tuple[threading.Event, Renderer]] = {}
        self._single_rerender_payloads: dict[tuple[str, int], tuple[threading.Event, Renderer]] = {}
        self._resume_flags: dict[tuple[str, int], bool] = {}

        recovered = self.db.recover_zombie_projects()
        if recovered > 0:
            log.info("Восстановлено незавершённых задач прошлой сессии в interrupted: %d", recovered)

        self._worker = self._start_worker_thread()

    def _start_worker_thread(self) -> threading.Thread:
        t = threading.Thread(target=self._worker_loop, daemon=True, name="studio-proj")
        self._worker = t
        t.start()
        return t

    def is_busy(self) -> bool:
        with self._cond:
            return self._active_project_id is not None or bool(self._pending_queue)

    def _kill_stale_slot_targets_locked(self, token_key: tuple[str, int]) -> None:
        """Отменяет и завершает процессы зависшего слота до запуска нового воркера."""
        pid = token_key[0]
        pending_keys = set(self._pending_queue)
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []

        for key, ev in self._cancel_events.items():
            if key in pending_keys:
                continue
            if key == token_key or key[0] == pid or self._run_tokens.get(key[0]) != key[1]:
                evs.append(ev)
                self._interrupt_requested.add(key)
        for key, r in list(self._renderers.items()):
            if key in pending_keys:
                continue
            if key == token_key or key[0] == pid or self._run_tokens.get(key[0]) != key[1]:
                renderers.append(r)
        for key in list(self._active_procs.keys()):
            if key in pending_keys:
                continue
            if key == token_key or key[0] == pid or self._run_tokens.get(key[0]) != key[1]:
                procs.extend(self._active_procs.pop(key, ()))
        if str(pid).startswith(("rr:", "sr:")):
            t_evs, t_rends, t_procs = self._collect_project_targets_locked(pid, mark_interrupted=True)
            evs.extend(t_evs)
            renderers.extend(t_rends)
            procs.extend(t_procs)
        self._kill_targets(evs, renderers, procs)

    def _reap_phantom_slot_locked(self) -> bool:
        """Сбрасывает «призрачный» слот воркера (аудит зависания очереди).

        Слот считается призрачным, если:
          * поток очереди мёртв;
          * проект слота уже в терминальном статусе;
          * run_token проекта больше не совпадает с активным токеном (старый запуск
            инвалидирован cancel/force-start, но bookkeeping остался).
        """
        token_key = self._active_token
        if token_key is None:
            return False
        pid, token = token_key
        worker = getattr(self, "_worker", None)
        worker_dead = worker is None or not worker.is_alive()
        stale = self._run_tokens.get(pid) != token
        status = ""
        if not str(pid).startswith(("rr:", "sr:")):
            proj = self.db.get_project(pid)
            status = str((proj or {}).get("status") or "")
        finished = status in NON_BLOCKING_STATUSES
        if not (worker_dead or stale or finished):
            return False
        log.warning(
            "[queue] phantom slot reset pid=%s token=%s (worker_dead=%s stale=%s status=%s)",
            pid, token, worker_dead, stale, status or "-",
        )
        need_worker = worker_dead or (
            stale and (token_key in self._interrupt_requested) and bool(self._pending_queue)
        )
        if need_worker or worker_dead:
            self._kill_stale_slot_targets_locked(token_key)
        self._active_project_id = None
        self._active_token = None
        self._cond.notify_all()
        if worker_dead:
            self._worker = self._start_worker_thread()
            return True
        # Воркер жив, но занят старым запуском. Если мы уже попросили его
        # остановиться (cancel/force-start), поднимаем второй поток после
        # принудительной очистки процессов старого слота (критично для h264_amf).
        if stale and (token_key in self._interrupt_requested) and self._pending_queue:
            log.warning("[queue] starting replacement worker to drain queue")
            self._worker = self._start_worker_thread()
        return True

    def _ensure_worker_alive(self) -> None:
        if self._stop_event.is_set():
            return
        with self._cond:
            self._reap_phantom_slot_locked()
            if not hasattr(self, "_worker") or self._worker is None or not self._worker.is_alive():
                if self._stop_event.is_set():
                    return
                log.warning("Поток очереди studio-proj остановился — перезапускаю.")
                self._worker = self._start_worker_thread()

    def register_process(self, project_id: str, proc: Any, run_token: int | None = None) -> None:
        if proc is None:
            return
        should_kill = False
        with self._cond:
            if run_token is None:
                if self._active_token and self._active_token[0] == project_id:
                    tok = self._active_token[1]
                else:
                    tok = self._run_tokens.get(project_id, 0)
            else:
                tok = int(run_token)
            key = (project_id, tok)
            ev = self._cancel_events.get(key)
            if (ev is not None and ev.is_set()) or (key in self._interrupt_requested) or (
                self._run_tokens.get(project_id, tok) != tok
            ):
                should_kill = True
            else:
                self._active_procs.setdefault(key, set()).add(proc)
        if should_kill:
            runtime.kill_process_tree(proc)

    def unregister_process(self, project_id: str, proc: Any, run_token: int | None = None) -> None:
        if proc is None:
            return
        with self._cond:
            if run_token is None:
                for key, procs in self._active_procs.items():
                    if key[0] == project_id:
                        procs.discard(proc)
            else:
                key = (project_id, int(run_token))
                procs = self._active_procs.get(key)
                if procs is not None:
                    procs.discard(proc)

    @staticmethod
    def _kill_targets(
        evs: list[threading.Event],
        renderers: list[Renderer],
        procs: list[Any],
    ) -> None:
        for ev in evs:
            ev.set()
        for r in renderers:
            try:
                r.cancel()
            except Exception:
                pass
        for p in procs:
            try:
                runtime.kill_process_tree(p)
            except Exception:
                pass

    def stop_all_active_processes(self) -> int:
        """Останавливает все активные процессы и рендеры, запущенные студией."""
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []
        with self._cond:
            evs.extend(self._cancel_events.values())
            evs.extend(self._batch_cancels.values())
            evs.extend(self._batch_rerender_cancels.values())
            renderers.extend(self._renderers.values())
            renderers.extend(self._batch_rerender_renderers.values())
            for ev, r in self._single_rerender_targets.values():
                evs.append(ev)
                if r is not None:
                    renderers.append(r)
            for pset in self._active_procs.values():
                procs.extend(pset)
            self._active_procs.clear()
        self._kill_targets(evs, renderers, procs)
        return len(procs) + len(renderers)

    def stop(self, timeout: float = 10.0) -> bool:
        """Штатно будит и останавливает worker очереди, не обнуляя активный слот."""
        self._stop_event.set()
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []
        with self._cond:
            for item in list(self._pending_queue):
                ev = self._cancel_events.get(item)
                if ev is not None:
                    ev.set()
            self._pending_queue = []
            evs.extend(self._cancel_events.values())
            evs.extend(self._batch_cancels.values())
            evs.extend(self._batch_rerender_cancels.values())
            renderers.extend(self._renderers.values())
            renderers.extend(self._batch_rerender_renderers.values())
            for ev, r in self._single_rerender_targets.values():
                evs.append(ev)
                if r is not None:
                    renderers.append(r)
            for pset in self._active_procs.values():
                procs.extend(pset)
            self._active_procs.clear()
            self._cond.notify_all()
        self._kill_targets(evs, renderers, procs)
        worker = getattr(self, "_worker", None)
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=max(0.0, float(timeout)))
            if worker.is_alive():
                with self._cond:
                    active = self._active_token
                if active is not None:
                    with self._cond:
                        self._kill_stale_slot_targets_locked(active)
                    worker.join(timeout=1.0)
        return not (
            worker is not None
            and worker.is_alive()
            and worker is not threading.current_thread()
        )

    def _collect_project_targets_locked(
        self,
        project_id: str,
        *,
        mark_interrupted: bool = False,
    ) -> tuple[list[threading.Event], list[Renderer], list[Any]]:
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []
        for key, ev in self._cancel_events.items():
            if key[0] == project_id:
                evs.append(ev)
                if mark_interrupted:
                    self._interrupt_requested.add(key)
                else:
                    self._interrupt_requested.discard(key)
        for key, r in self._renderers.items():
            if key[0] == project_id:
                renderers.append(r)
        for key, pset in self._active_procs.items():
            if key[0] == project_id:
                procs.extend(pset)
        if str(project_id).startswith("rr:"):
            real_pid = str(project_id).removeprefix("rr:")
            bev = self._batch_rerender_cancels.get(real_pid)
            if bev is not None:
                evs.append(bev)
            brend = self._batch_rerender_renderers.get(real_pid)
            if brend is not None:
                renderers.append(brend)
        elif str(project_id).startswith("sr:"):
            real_cid = str(project_id).removeprefix("sr:")
            pair = self._single_rerender_targets.get(real_cid)
            if pair is not None:
                evs.append(pair[0])
                renderers.append(pair[1])
        return evs, renderers, procs

    def _allocate_queued_item_locked(
        self,
        project_id: str,
        *,
        front: bool = False,
        is_resume: bool = False,
    ) -> tuple[int, list[str]]:
        self._pending_queue = [(pid, t) for pid, t in self._pending_queue if pid != project_id]
        tok = self._run_tokens.get(project_id, 0) + 1
        self._run_tokens[project_id] = tok
        key = (project_id, tok)
        self._cancel_events[key] = threading.Event()
        self._interrupt_requested.discard(key)
        if is_resume:
            self._resume_flags[key] = True
        if front:
            self._pending_queue.insert(0, key)
        else:
            self._pending_queue.append(key)
        self._cond.notify_all()
        return tok, [pid for pid, _ in self._pending_queue]

    def _pending_ids_locked(self) -> list[str]:
        return [pid for pid, _ in self._pending_queue if not str(pid).startswith(("rr:", "sr:"))]

    def _append_log(self, project_id: str, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {sanitize_diagnostic_text(message)}"
        with self._lock:
            buf = self._logs.setdefault(project_id, deque(maxlen=150))
            buf.append(line)

    def get_logs(self, project_id: str) -> list[str]:
        with self._lock:
            buf = self._logs.get(project_id)
            return list(buf) if buf else []

    def enqueue_project(self, project_id: str, front: bool = False) -> None:
        self._ensure_worker_alive()
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []
        was_idle = False
        tok = 0
        with self._cond:
            was_idle = self._active_project_id is None and len(self._pending_queue) == 0
            active_key = self._active_token
            if active_key and active_key[0] == project_id:
                active_ev = self._cancel_events.get(active_key)
                is_alive_unstopped = (
                    (active_ev is None or not active_ev.is_set())
                    and (active_key not in self._interrupt_requested)
                    and (self._run_tokens.get(project_id) == active_key[1])
                )
                if is_alive_unstopped:
                    return
                evs, renderers, procs = self._collect_project_targets_locked(project_id)

            existing_idx = next(
                (i for i, (pid, _) in enumerate(self._pending_queue) if pid == project_id),
                None,
            )
            if existing_idx is not None:
                item = self._pending_queue[existing_idx]
                tok = item[1]
                ev = self._cancel_events.get(item)
                if ev is None or not ev.is_set():
                    if front and existing_idx != 0:
                        self._pending_queue.pop(existing_idx)
                        self._pending_queue.insert(0, item)
                    snapshot = self._pending_ids_locked()
                    self._cond.notify_all()
                else:
                    tok, snapshot = self._allocate_queued_item_locked(project_id, front=front)
            else:
                tok, snapshot = self._allocate_queued_item_locked(project_id, front=front)
            log.info(
                "[queue] enqueue project_id=%s front=%s was_idle=%s active=%s pending=%d",
                project_id, front, was_idle, self._active_project_id, len(self._pending_queue),
            )

        self._kill_targets(evs, renderers, procs)
        self.db.sync_queue_orders(snapshot)
        if was_idle:
            deadline = time.monotonic() + 0.6
            with self._cond:
                while (
                    self._active_project_id is None
                    and any(pid == project_id and t == tok for pid, t in self._pending_queue)
                ):
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    self._cond.wait(timeout=rem)

    def move_to_front(self, project_id: str) -> dict:
        self._ensure_worker_alive()
        proj = self.db.get_project(project_id)
        if not proj:
            raise KeyError("Проект не найден")
        needs_db_requeue = False
        evs: list[threading.Event] = []
        renderers: list[Renderer] = []
        procs: list[Any] = []

        with self._cond:
            active_key = self._active_token
            if active_key and active_key[0] == project_id:
                active_ev = self._cancel_events.get(active_key)
                if (active_ev is None or not active_ev.is_set()) and proj["status"] != "queued":
                    return self.enrich_project(proj)
                evs, renderers, procs = self._collect_project_targets_locked(project_id)

            is_res = proj["status"] in ("interrupted", "cancelled", "error", "failed")
            if is_res:
                needs_db_requeue = True
            existing_idx = next(
                (i for i, (pid, _) in enumerate(self._pending_queue) if pid == project_id),
                None,
            )
            if existing_idx is not None:
                item = self._pending_queue.pop(existing_idx)
                self._pending_queue.insert(0, item)
                self._interrupt_requested.discard(item)
                ev = self._cancel_events.get(item)
                if ev is None or ev.is_set():
                    _, snapshot = self._allocate_queued_item_locked(project_id, front=True, is_resume=is_res)
                else:
                    snapshot = self._pending_ids_locked()
                    self._cond.notify_all()
            else:
                _, snapshot = self._allocate_queued_item_locked(project_id, front=True, is_resume=is_res)

        self._kill_targets(evs, renderers, procs)
        if needs_db_requeue:
            self.db.update_project(
                project_id,
                status="queued",
                stage="В очереди (#1)",
                error_text="",
            )
        elif proj["status"] == "queued":
            self.db.update_project(project_id, stage="В очереди (#1)")
        self.db.sync_queue_orders(snapshot)
        updated = self.db.get_project(project_id) or proj
        return self.enrich_project(updated)

    def run_now(self, project_id: str) -> dict:
        self._ensure_worker_alive()
        proj = self.db.get_project(project_id)
        if not proj:
            raise KeyError("Проект не найден")

        prev_token: tuple[str, int] | None = None
        kill_evs: list[threading.Event] = []
        kill_renderers: list[Renderer] = []
        kill_procs: list[Any] = []
        needs_db_requeue = proj["status"] != "queued"
        heal_status: str | None = None

        with self._cond:
            active_key = self._active_token
            log.info("[queue] force_start project_id=%s prev_active=%s", project_id, active_key)
            if active_key and active_key[0] == project_id:
                active_ev = self._cancel_events.get(active_key)
                already_queued = any(pid == project_id for pid, _ in self._pending_queue)
                is_alive_unstopped = (
                    (active_ev is None or not active_ev.is_set())
                    and (active_key not in self._interrupt_requested)
                    and (self._run_tokens.get(project_id) == active_key[1])
                )
                if is_alive_unstopped:
                    if proj["status"] not in ("queued", "cancelled", "interrupted", "error", "failed"):
                        return self.enrich_project(proj)
                    # Проект уже выполняется в слоте, но БД/UI показывают «В очереди».
                    # Не создаём второй токен (это и был вечный «ожидание слота»),
                    # а лечим рассинхронизированный статус.
                    if already_queued:
                        self._pending_queue = [
                            (pid, tok) for pid, tok in self._pending_queue if pid != project_id
                        ]
                    heal_status = "running"
                    snapshot = self._pending_ids_locked()
                    self._cond.notify_all()
                else:
                    # Текущий запуск этого же project_id завис или уже отменён — очищаем и перезапускаем
                    evs, rends, procs = self._collect_project_targets_locked(
                        project_id, mark_interrupted=True
                    )
                    kill_evs.extend(evs)
                    kill_renderers.extend(rends)
                    kill_procs.extend(procs)
                    prev_token = active_key
            elif active_key is not None:
                prev_token = active_key
                evs, rends, procs = self._collect_project_targets_locked(
                    active_key[0], mark_interrupted=True
                )
                kill_evs.extend(evs)
                kill_renderers.extend(rends)
                kill_procs.extend(procs)

            if heal_status is None:
                is_res = proj["status"] in ("interrupted", "cancelled", "error", "failed") or bool(proj.get("checkpoint"))
                new_tok, snapshot = self._allocate_queued_item_locked(
                    project_id, front=True, is_resume=is_res
                )

        if heal_status is not None:
            self.db.update_project(project_id, status="running", stage="Продолжаем выполнение…")
            self.db.sync_queue_orders(snapshot)
            updated = self.db.get_project(project_id) or proj
            return self.enrich_project(updated)

        if needs_db_requeue or proj["status"] == "queued":
            self.db.update_project(
                project_id,
                status="queued",
                stage="Внеочередной запуск…",
                error_text="",
            )
        self.db.sync_queue_orders(snapshot)
        self._kill_targets(kill_evs, kill_renderers, kill_procs)

        if prev_token is not None and prev_token[0] != project_id and not str(prev_token[0]).startswith(("rr:", "sr:")):
            self.db.update_project(
                prev_token[0],
                status="interrupted",
                stage="Прервано — можно продолжить",
                queue_order=0,
            )

        if prev_token is not None:
            deadline = time.monotonic() + 3.0
            with self._cond:
                while self._active_token == prev_token:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        log.warning("[queue] prev_active %s did not yield in 3s — force-releasing slot", prev_token)
                        self._kill_stale_slot_targets_locked(prev_token)
                        self._run_tokens[prev_token[0]] = self._run_tokens.get(prev_token[0], 0) + 1
                        self._active_project_id = None
                        self._active_token = None
                        # Старый поток всё ещё занят прежней задачей: поднимаем
                        # замену после остановки старых процессов, иначе две копии
                        # ffmpeg могут запуститься одновременно (критично для h264_amf).
                        worker = getattr(self, "_worker", None)
                        if worker is None or not worker.is_alive():
                            self._worker = self._start_worker_thread()
                        else:
                            log.warning("[queue] starting replacement worker for queued item")
                            self._worker = self._start_worker_thread()
                        break
                    self._cond.wait(timeout=rem)
                self._cond.notify_all()
            self._ensure_worker_alive()

        # Ждём до 0.6с, пока воркер подхватит задачу и переведёт в running
        start_deadline = time.monotonic() + 0.6
        with self._cond:
            while (
                self._active_project_id != project_id
                and any(pid == project_id and t == new_tok for pid, t in self._pending_queue)
            ):
                rem = start_deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=rem)

        updated = self.db.get_project(project_id) or proj
        return self.enrich_project(updated)

    def clear_queued_jobs(self) -> list[str]:
        kill_evs: list[threading.Event] = []
        kill_renderers: list[Renderer] = []
        kill_procs: list[Any] = []
        with self._cond:
            active_id = self._active_project_id
            # Если воркер умер, сбрасываем зависший слот
            if active_id is not None and (not hasattr(self, "_worker") or self._worker is None or not self._worker.is_alive()):
                log.warning("[queue] clear_queue detected dead worker with active=%s — resetting slot", active_id)
                evs, rends, procs = self._collect_project_targets_locked(active_id)
                kill_evs.extend(evs)
                kill_renderers.extend(rends)
                kill_procs.extend(procs)
                self._active_project_id = None
                self._active_token = None
                active_id = None

            cleared_ids = [
                pid for pid, _ in self._pending_queue
                if pid != active_id and not str(pid).startswith(("rr:", "sr:"))
            ]
            # API показывает и очищает только ожидающие проекты. У рендеров
            # клипов собственная отмена — нельзя тихо удалять их из очереди.
            cleared_set = set(cleared_ids)
            for key in self._pending_queue:
                if key[0] in cleared_set:
                    ev = self._cancel_events.pop(key, None)
                    if ev is not None:
                        ev.set()
                    self._resume_flags.pop(key, None)
            self._pending_queue = [item for item in self._pending_queue if item[0] not in cleared_set]
            all_queued_db = [
                p["id"]
                for p in self.db.list_projects()
                if p["status"] == "queued" and p["id"] != active_id
            ]
            all_cleared = list(dict.fromkeys([*cleared_ids, *all_queued_db]))
            for pid in all_cleared:
                self.db.update_project(
                    pid,
                    status="cancelled",
                    stage="Убрано из очереди",
                    queue_order=0,
                )
            self.db.sync_queue_orders([])
            self._cond.notify_all()

        self._kill_targets(kill_evs, kill_renderers, kill_procs)
        self._ensure_worker_alive()

        log.info("[queue] clear_queue active=%s cleared=%d", active_id, len(all_cleared))
        return all_cleared

    def get_queue_snapshot(self) -> dict[str, Any]:
        with self._cond:
            # Watchdog: каждый опрос UI лечит «призрачный» слот, иначе проект
            # навсегда висит «в очереди #1 из 1».
            self._reap_phantom_slot_locked()
            if (
                self._active_project_id is not None
                and hasattr(self, "_worker")
                and (self._worker is None or not self._worker.is_alive())
            ):
                log.warning("[queue] worker died while active=%s — resetting slot", self._active_project_id)
                if self._active_token is not None:
                    self._kill_stale_slot_targets_locked(self._active_token)
                self._active_project_id = None
                self._active_token = None
                self._worker = self._start_worker_thread()
            active_id = self._active_project_id
            pending_ids = [pid for pid, _ in self._pending_queue if not str(pid).startswith(("rr:", "sr:"))]

        blocking_job: dict[str, Any] | None = None
        if active_id:
            s_active = str(active_id)
            if s_active.startswith("rr:"):
                real_pid = s_active.removeprefix("rr:")
                ap = self.db.get_project(real_pid)
                bstate = self._batch_rerender_jobs.get(real_pid) or {}
                blocking_job = {
                    "id": real_pid,
                    "title": f"Перерендер: {(ap or {}).get('title') or real_pid}",
                    "status": "rendering",
                    "progress": float(bstate.get("progress") or 0.0),
                }
            elif s_active.startswith("sr:"):
                real_cid = s_active.removeprefix("sr:")
                clip = self.db.get_clip(real_cid)
                blocking_job = {
                    "id": s_active,
                    "title": f"Перерендер клипа #{(clip or {}).get('index_num', 0) + 1}",
                    "status": "rendering",
                    "progress": 0.5,
                }
            else:
                ap = self.db.get_project(active_id)
                if ap and ap["status"] not in NON_BLOCKING_STATUSES:
                    blocking_job = {
                        "id": ap["id"],
                        "title": ap["title"],
                        "status": ap["status"],
                        "progress": float(ap.get("progress") or 0.0),
                    }

        queued_jobs: list[dict[str, Any]] = []
        for idx, pid in enumerate(pending_ids, start=1):
            p = self.db.get_project(pid)
            if p and p["status"] == "queued":
                queued_jobs.append({
                    "id": p["id"],
                    "title": p["title"],
                    "status": p["status"],
                    "progress": float(p.get("progress") or 0.0),
                    "source_url_or_path": p.get("source_url_or_path") or "",
                    "queue_position": idx,
                })

        return {
            "active_id": active_id,
            "pending_ids": pending_ids,
            "queue_total": len(queued_jobs),
            "blocking_job": blocking_job,
            "queued_jobs": queued_jobs,
        }

    def enrich_project(self, proj: dict, snapshot: dict[str, Any] | None = None) -> dict:
        snap = snapshot or self.get_queue_snapshot()
        pending_ids = snap["pending_ids"]
        active_id = snap["active_id"]
        pid = proj["id"]
        status = str(proj.get("status") or "")

        if pid == active_id and status not in NON_BLOCKING_STATUSES:
            queue_position: int | None = 0
        elif status not in NON_BLOCKING_STATUSES and status != "queued":
            queue_position = 0
        elif pid in pending_ids:
            queue_position = pending_ids.index(pid) + 1
        elif status == "queued":
            queue_position = max(1, int(proj.get("queue_order") or 1))
        else:
            queue_position = None

        blocking = snap["blocking_job"]
        if blocking and blocking["id"] == pid:
            blocking = None

        out = dict(proj)
        out["queue_position"] = queue_position
        out["queue_total"] = snap["queue_total"]
        out["blocking_job"] = blocking
        cp = proj.get("checkpoint") if isinstance(proj.get("checkpoint"), dict) else {}
        out["slow_motion_hint"] = (
            cp.get("slow_motion_hint") if isinstance(cp.get("slow_motion_hint"), dict) else None
        )
        stats = cp.get("hyperframes_stats")
        out["hyperframes_stats"] = list(stats) if isinstance(stats, list) else []
        return out

    def resume_project(self, project_id: str, restart: bool = False) -> dict | None:
        self._ensure_worker_alive()
        proj = self.db.get_project(project_id)
        if not proj:
            return None

        kill_evs: list[threading.Event] = []
        kill_renderers: list[Renderer] = []
        kill_procs: list[Any] = []
        with self._cond:
            if self._active_project_id == project_id:
                kill_evs, kill_renderers, kill_procs = self._collect_project_targets_locked(project_id)
        self._kill_targets(kill_evs, kill_renderers, kill_procs)

        if restart:
            out_dir = _project_out_dir(proj)
            for scan_dir in (out_dir, out_dir / "clips"):
                if scan_dir.is_dir():
                    for pat in ("clip_*.mp4", ".staged_*.mp4"):
                        for f in scan_dir.glob(pat):
                            safe_unlink(f)
            if out_dir.is_dir():
                thumbs = out_dir / "thumbs"
                if thumbs.is_dir():
                    shutil.rmtree(thumbs, ignore_errors=True)
            for wd in (_project_work_dir(project_id, proj), _project_work_dir(project_id)):
                if wd.is_dir():
                    shutil.rmtree(wd, ignore_errors=True)
            self.db.replace_project_clips(project_id, [])
            updated = self.db.update_project(
                project_id,
                status="queued",
                stage="Повторный запуск…",
                progress=0.0,
                error_text="",
                source_media_path="",
                transcript=[],
                checkpoint={},
            )
        else:
            updated = self.db.update_project(
                project_id,
                status="queued",
                stage="Возобновление с места остановки…",
                error_text="",
            )

        with self._cond:
            _, snapshot = self._allocate_queued_item_locked(
                project_id, front=False, is_resume=(not restart)
            )
        self.db.sync_queue_orders(snapshot)
        return self.enrich_project(updated or proj)

    def cancel_project(self, project_id: str) -> bool:
        active_token: tuple[str, int] | None = None
        with self._cond:
            self._pending_queue = [(pid, t) for pid, t in self._pending_queue if pid != project_id]
            active_is_here = self._active_project_id == project_id or (
                self._active_token is not None and self._active_token[0] == project_id
            )
            if active_is_here and self._active_token is not None:
                active_token = self._active_token
            evs, renderers, procs = self._collect_project_targets_locked(
                project_id, mark_interrupted=False
            )
            # Отменяем также активные/ожидающие одиночные перерендеры клипов этого проекта
            for c in self.db.list_clips(project_id):
                sr_key = f"sr:{c['id']}"
                self._pending_queue = [
                    it for it in self._pending_queue
                    if not (it[0] == sr_key and (self._single_rerender_payloads.pop(it, None) is not None or True))
                ]
                pair = self._single_rerender_targets.get(str(c["id"]))
                if pair is not None:
                    evs.append(pair[0])
                    renderers.append(pair[1])
            # Инвалидируем текущий run_token: поздние результаты старого
            # воркера не должны перезаписывать новый статус/resume.
            self._run_tokens[project_id] = self._run_tokens.get(project_id, 0) + 1
            if active_token is not None:
                self._cancelled_tokens.add(active_token)
            snapshot = self._pending_ids_locked()
            self._cond.notify_all()
        self.db.sync_queue_orders(snapshot)
        self._kill_targets(evs, renderers, procs)
        log.info("[queue] cancel project_id=%s", project_id)

        if active_token is None:
            proj = self.db.get_project(project_id)
            if proj and proj["status"] not in NON_BLOCKING_STATUSES:
                self.db.update_project(project_id, status="cancelled", stage="Отменено", queue_order=0)
                return True
            return False

        proj = self.db.get_project(project_id)
        if proj and proj["status"] not in NON_BLOCKING_STATUSES and proj["status"] != "cancelling":
            self.db.update_project(project_id, status="cancelling", stage="Отмена…")
        deadline = time.monotonic() + 2.0
        with self._cond:
            while self._active_token == active_token:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    # Воркер ещё жив: слот НЕ освобождаем, иначе можно
                    # запустить второй рендер параллельно старому.
                    log.warning(
                        "[queue] cancelled project %s worker still alive after 2s — "
                        "slot kept, status=cancelling",
                        project_id,
                    )
                    break
                self._cond.wait(timeout=rem)
            still_active = self._active_token == active_token
        proj = self.db.get_project(project_id)
        if not proj:
            return False
        if proj["status"] == "cancelled":
            return True
        if proj["status"] in NON_BLOCKING_STATUSES:
            return False
        if not still_active:
            self.db.update_project(project_id, status="cancelled", stage="Отменено", queue_order=0)
        return True

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._cond:
                    # После принудительной замены прежний поток больше не владеет очередью.
                    if self._worker is not threading.current_thread():
                        return
                    # Страховка: если слот остался от инвалидированного запуска,
                    # снимаем его до ожидания, иначе очередь уснёт навсегда.
                    if self._active_token is not None and self._run_tokens.get(self._active_token[0]) != self._active_token[1]:
                        log.warning("[queue] stale slot at loop start pid=%s", self._active_token[0])
                        self._active_project_id = None
                        self._active_token = None
                    while not self._pending_queue and not self._stop_event.is_set():
                        self._active_project_id = None
                        self._active_token = None
                        self._cond.notify_all()
                        self._cond.wait(timeout=0.5)
                        if self._worker is not threading.current_thread():
                            return
                    if self._stop_event.is_set():
                        break
                    key = self._pending_queue.pop(0)
                    project_id, run_token = key
                    batch_payload = self._batch_rerender_payloads.pop(key, None)
                    single_payload = self._single_rerender_payloads.pop(key, None)
                    snapshot = self._pending_ids_locked()
                    self._active_project_id = project_id
                    self._active_token = key
                    log.info("[queue] dequeue & slot_acquired project_id=%s token=%s remaining=%d", project_id, run_token, len(self._pending_queue))
                    self._cond.notify_all()
                try:
                    self.db.sync_queue_orders(snapshot)
                except Exception:
                    # queue_order — метаданные UI, их сбой не должен терять уже извлечённую задачу.
                    log.exception("Не удалось обновить порядок очереди")
                try:
                    if batch_payload is not None:
                        real_pid = str(project_id).removeprefix("rr:")
                        clip_ids, clean_ov, ev, renderer = batch_payload
                        self._run_batch_rerender(real_pid, clip_ids, clean_ov, ev, renderer)
                    elif single_payload is not None:
                        real_cid = str(project_id).removeprefix("sr:")
                        ev, renderer = single_payload
                        self._do_rerender_clip(real_cid, ev, renderer)
                    else:
                        self._run_project(project_id, run_token)
                except Exception as exc:
                    log.exception("Сбой в очереди проектов (%s)", project_id)
                    if batch_payload is None and single_payload is None:
                        cur_p = self.db.get_project(project_id)
                        if cur_p and cur_p.get("status") not in NON_BLOCKING_STATUSES:
                            self.db.update_project(
                                project_id,
                                status="error",
                                stage="Ошибка",
                                error_text=sanitize_diagnostic_text(str(exc))[:600],
                                queue_order=0,
                            )
                finally:
                    with self._cond:
                        if self._active_token == (project_id, run_token):
                            self._active_project_id = None
                            self._active_token = None
                        self._cancelled_tokens.discard((project_id, run_token))
                        log.info("[queue] slot_released project_id=%s token=%s pending=%d", project_id, run_token, len(self._pending_queue))
                        self._cond.notify_all()
            except BaseException:
                if self._stop_event.is_set():
                    break
                log.exception("Критическое исключение в цикле очереди studio-proj, продолжаю работу")
                time.sleep(0.2)

    def _run_project(self, project_id: str, run_token: int) -> None:
        key = (project_id, run_token)

        def is_stale() -> bool:
            with self._cond:
                return self._run_tokens.get(project_id) != run_token

        if is_stale():
            return

        proj = self.db.get_project(project_id)
        if not proj or proj["status"] in ("cancelled", "ready"):
            return

        with self._cond:
            cancel_event = self._cancel_events.setdefault(key, threading.Event())
            renderer = Renderer(
                register_process=lambda p: self.register_process(project_id, p, run_token=run_token),
                unregister_process=lambda p: self.unregister_process(project_id, p, run_token=run_token),
            )
            self._renderers[key] = renderer
            interrupted_before_start = key in self._interrupt_requested

        if is_stale():
            return

        if interrupted_before_start:
            with self._cond:
                self._interrupt_requested.discard(key)
            if not is_stale():
                self.db.update_project(project_id, status="interrupted", stage="Прервано — можно продолжить", queue_order=0)
            return

        if cancel_event.is_set():
            if not is_stale():
                self.db.update_project(project_id, status="cancelled", stage="Отменено", queue_order=0)
            return

        try:
            sysinfo = check_system()
            out_dir = _project_out_dir(proj)
            out_dir.mkdir(parents=True, exist_ok=True)
            clips_dir = _project_clips_dir(proj)
            clips_dir.mkdir(parents=True, exist_ok=True)
            work_dir = _project_work_dir(project_id, proj)
            work_dir.mkdir(parents=True, exist_ok=True)
            job_cfg = build_job_config(
                proj["source_url_or_path"],
                proj["config"],
                sysinfo,
                out_dir,
            )
            job_cfg.clips_dir = clips_dir
            cfg_range = (job_cfg.range_start, job_cfg.range_end)
            with self._cond:
                resume_flag = bool(self._resume_flags.pop(key, False))
            cp = dict(proj.get("checkpoint") or {})
            cp, had_cp, range_mismatch = _prepare_range_checkpoint(cp, cfg_range)
            if range_mismatch:
                resume_flag = False
            is_resume = resume_flag or had_cp
            if not range_mismatch and not cp.get("downloaded") and proj.get("source_media_path"):
                sm = Path(str(proj["source_media_path"]))
                if sm.is_file() and sm.stat().st_size > 0 and not sm.name.endswith((".part", ".ytdl")):
                    cp["downloaded"] = True
                    cp["media_path"] = str(sm)
            if cp.get("transcribed") and not cp.get("words"):
                cp["words"] = self.db.get_project_transcript(project_id)

            self._append_log(
                project_id,
                "Возобновление нарезки с сохранённого чекпоинта…" if is_resume else "Запуск задачи нарезки…",
            )
            if is_stale():
                return
            self.db.update_project(
                project_id,
                status="running",
                stage="Возобновление…" if is_resume else "Запуск…",
                progress=max(0.05, float(proj.get("progress") or 0.05)) if is_resume else 0.05,
                queue_order=0,
            )

            last_db_ts = 0.0
            last_db_frac = 0.05
            last_db_prefix = ""

            def on_progress(stage: str, fraction: float | None) -> None:
                nonlocal last_db_ts, last_db_frac, last_db_prefix
                if cancel_event.is_set() or is_stale():
                    return
                now = time.monotonic()
                frac = float(fraction) if fraction is not None else None
                prefix = stage.split("(", 1)[0].split(":", 1)[0].strip()
                major_jump = frac is not None and (frac >= 0.99 or abs(frac - last_db_frac) >= 0.04)
                if (now - last_db_ts) < 0.35 and prefix == last_db_prefix and not major_jump:
                    return
                fields: dict[str, Any] = {"stage": stage}
                if frac is not None:
                    fields["progress"] = round(frac, 4)
                    last_db_frac = frac
                last_db_ts = now
                last_db_prefix = prefix
                self.db.update_project(project_id, **fields)

            def on_checkpoint(cp_state: dict) -> None:
                if is_stale():
                    return
                updates: dict[str, Any] = {}
                if cp_state.get("media_path"):
                    updates["source_media_path"] = str(cp_state["media_path"])
                if cp_state.get("source_cache_key"):
                    updates["source_cache_key"] = str(cp_state["source_cache_key"])
                if isinstance(cp_state.get("words"), list) and cp_state["words"]:
                    updates["transcript"] = cp_state["words"]
                slim_cp = {k: v for k, v in cp_state.items() if k != "words"}
                updates["checkpoint"] = slim_cp
                self.db.update_project(project_id, **updates)

            def on_plan_ready(video_path: Path, metas: list[dict], words: list, segments: list, clip_sources: list[Path] | None) -> None:
                if cancel_event.is_set() or is_stale():
                    return
                full_transcript = [
                    {"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                    for w in words
                ]
                plan_media = video_path
                if clip_sources and not processor.has_video_stream(sysinfo.ffprobe, plan_media):
                    valid_cs = next((cs for cs in clip_sources if cs.is_file() and processor.has_video_stream(sysinfo.ffprobe, cs)), None)
                    if valid_cs is not None:
                        plan_media = valid_cs
                self.db.update_project(
                    project_id,
                    source_media_path=str(plan_media) if processor.has_video_stream(sysinfo.ffprobe, plan_media) else "",
                    transcript=full_transcript,
                )
                existing_by_idx = (
                    {c["index_num"]: c for c in self.db.list_clips(project_id)}
                    if is_resume
                    else {}
                )
                items: list[dict] = []
                for i, meta in enumerate(metas):
                    s_orig = float(meta["start"])
                    e_orig = float(meta["end"])
                    prev = existing_by_idx.get(i)
                    prev_ready = bool(
                        prev
                        and prev.get("status") == "ready"
                        and prev.get("mp4_path")
                        and Path(str(prev["mp4_path"])).is_file()
                    )
                    # Храним слова с запасом ±60 с для последующего расширения границ в редакторе
                    clip_words = (
                        prev.get("words")
                        if prev_ready and prev and prev.get("words")
                        else [
                            {"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                            for w in words
                            if w.start < e_orig + CLIP_BOUNDARY_ADJUST_LIMIT
                            and w.end > s_orig - CLIP_BOUNDARY_ADJUST_LIMIT
                        ]
                    )
                    seg = segments[i]
                    src_media = str(clip_sources[i]) if clip_sources else str(video_path)
                    clip_ov = dict(prev.get("overrides") or {}) if prev_ready and prev else {}
                    style_ov = meta.get("style_overrides")
                    if isinstance(style_ov, dict) and style_ov:
                        clip_ov.update(style_ov)
                    hf_events_meta = meta.get("hf_overlay_events")
                    if isinstance(hf_events_meta, list):
                        clip_ov["hf_overlay_events"] = [
                            dict(ev) for ev in hf_events_meta if isinstance(ev, dict)
                        ]
                    if meta.get("top_badge"):
                        clip_ov.setdefault("top_badge", str(meta["top_badge"]))
                    items.append({
                        "index_num": i,
                        "title": (prev.get("title") if prev_ready and prev else None) or meta.get("title") or f"Клип #{i + 1}",
                        "start_sec": s_orig,
                        "end_sec": e_orig,
                        "duration_sec": float(meta.get("duration") or (e_orig - s_orig)),
                        "virality_score": meta.get("score"),
                        "tags": (prev.get("tags") if prev_ready and prev else None) or [],
                        "words": clip_words,
                        "overrides": clip_ov,
                        "source_media_path": src_media,
                        "rel_start_sec": float(seg.start),
                        "rel_end_sec": float(seg.end),
                        "status": "ready" if prev_ready else "rendering",
                        "mp4_path": str(prev["mp4_path"]) if prev_ready and prev else "",
                        "thumb_path": str(prev.get("thumb_path") or "") if prev_ready and prev else "",
                        "banner_window": meta.get("banner_window"),
                        "hook_text": str(meta.get("hook_text") or ""),
                    })
                if existing_by_idx and len(existing_by_idx) == len(items):
                    for it in items:
                        prev = existing_by_idx.get(it["index_num"])
                        if prev and it["status"] != "ready":
                            self.db.update_clip(
                                prev["id"],
                                source_media_path=it["source_media_path"],
                                rel_start_sec=it["rel_start_sec"],
                                rel_end_sec=it["rel_end_sec"],
                                status="rendering",
                                banner_window=it["banner_window"],
                                error_text="",
                            )
                else:
                    self.db.replace_project_clips(project_id, items)

            def on_clip_done(meta: dict, mp4_path: Path) -> None:
                if is_stale():
                    return
                idx = int(meta["index"])
                clip = self.db.get_clip_by_index(project_id, idx)
                if not clip:
                    return
                thumb_path = out_dir / "thumbs" / f"clip_{idx + 1:03d}.png"
                thumb = (
                    clip["thumb_path"]
                    if clip.get("thumb_path") and Path(str(clip["thumb_path"])).is_file()
                    else _make_thumb(sysinfo.ffmpeg, mp4_path, thumb_path, float(meta.get("duration") or 10.0))
                )
                self.db.update_clip(
                    clip["id"],
                    status="ready",
                    mp4_path=str(mp4_path),
                    thumb_path=thumb,
                    error_text="",
                )
                cur_proj = self.db.get_project(project_id)
                cur_cp = dict((cur_proj or {}).get("checkpoint") or {})
                done_indices = sorted(set(int(x) for x in (cur_cp.get("rendered_indices") or [])) | {idx})
                cur_cp["rendered_indices"] = done_indices
                self.db.update_project(project_id, checkpoint=cur_cp)

            def _on_log(msg: str) -> None:
                log.info("[%s] %s", project_id, msg)
                self._append_log(project_id, msg)

            def on_webcam_detected(reg: tuple[float, float, float, float]) -> None:
                cur = self.db.get_project(project_id)
                if not cur:
                    return
                new_cfg = dict(cur.get("config") or {})
                new_cfg["webcam_region"] = [round(float(v), 4) for v in reg]
                new_cfg["webcam_locked"] = True
                self.db.update_project(project_id, config=new_cfg)

            def _on_render_lock_wait() -> None:
                if is_stale():
                    return
                self._append_log(project_id, "Ожидание освобождения рендера (бот/другой процесс)…")
                self.db.update_project(
                    project_id,
                    status="queued",
                    stage="Ожидание освобождения рендера…",
                )

            with runtime.render_lock(
                lock_dir=self.db.db_path.parent,
                cancel_event=cancel_event,
                on_wait=_on_render_lock_wait,
            ):
                if not is_stale() and not cancel_event.is_set():
                    cur_p = self.db.get_project(project_id)
                    if cur_p and cur_p.get("status") == "queued":
                        self.db.update_project(project_id, status="running", stage="Запуск задачи…")
                run_job(
                    job_cfg,
                    on_progress=on_progress,
                    on_clip_done=on_clip_done,
                    cancel_event=cancel_event,
                    log=_on_log,
                    renderer=renderer,
                    on_plan_ready=on_plan_ready,
                    on_webcam_detected=on_webcam_detected,
                    checkpoint=cp,
                    on_checkpoint=on_checkpoint,
                    work_dir=work_dir,
                    skip_existing_clips=is_resume,
                    register_process=lambda p: self.register_process(project_id, p, run_token=run_token),
                    unregister_process=lambda p: self.unregister_process(project_id, p, run_token=run_token),
                )
            if not is_stale() and not cancel_event.is_set():
                self._append_log(project_id, "Готово!")
                self.db.update_project(project_id, status="ready", stage="Готово", progress=1.0, queue_order=0)
            elif is_stale():
                # Воркер завершился штатно уже после отмены: если cancel_project
                # не дождался освобождения слота, фиксируем cancelled здесь.
                with self._cond:
                    was_cancel_requested = key in self._cancelled_tokens
                if was_cancel_requested:
                    cur_proj = self.db.get_project(project_id)
                    if cur_proj and cur_proj.get("status") == "cancelling":
                        self._append_log(project_id, "Задача отменена.")
                        self.db.update_project(
                            project_id,
                            status="cancelled",
                            stage="Отменено",
                            queue_order=0,
                        )
        except (CancelledError, DownloadCancelled):
            with self._cond:
                interrupted = key in self._interrupt_requested
                self._interrupt_requested.discard(key)
                stale = self._run_tokens.get(project_id) != run_token
                was_cancel_requested = key in self._cancelled_tokens
            if stale:
                if was_cancel_requested:
                    cur_proj = self.db.get_project(project_id)
                    if cur_proj and cur_proj.get("status") == "cancelling":
                        self._append_log(project_id, "Задача отменена.")
                        self.db.update_project(
                            project_id,
                            status="cancelled",
                            stage="Отменено",
                            queue_order=0,
                        )
                log.info("[%s] Старая отменённая задача (token=%s) завершена без перезаписи нового запуска", project_id, run_token)
            elif interrupted:
                self._append_log(project_id, "Задача приостановлена — чекпоинт сохранён, можно продолжить.")
                self.db.update_project(
                    project_id,
                    status="interrupted",
                    stage="Прервано — можно продолжить",
                    queue_order=0,
                )
            else:
                self._append_log(project_id, "Задача отменена.")
                self.db.update_project(project_id, status="cancelled", stage="Отменено", queue_order=0)
        except Exception as exc:
            from core import downloader as _dl

            with self._cond:
                interrupted = key in self._interrupt_requested
                self._interrupt_requested.discard(key)
                stale = self._run_tokens.get(project_id) != run_token
                was_cancel_requested = key in self._cancelled_tokens
            if stale:
                if was_cancel_requested:
                    cur_proj = self.db.get_project(project_id)
                    if cur_proj and cur_proj.get("status") == "cancelling":
                        self._append_log(project_id, "Задача отменена.")
                        self.db.update_project(
                            project_id,
                            status="cancelled",
                            stage="Отменено",
                            queue_order=0,
                        )
                log.info("[%s] Старый запуск (token=%s) завершился после перезапуска — игнорирую", project_id, run_token)
            elif interrupted:
                self._append_log(project_id, "Задача приостановлена — чекпоинт сохранён, можно продолжить.")
                self.db.update_project(
                    project_id,
                    status="interrupted",
                    stage="Прервано — можно продолжить",
                    queue_order=0,
                )
            else:
                log.exception("Ошибка нарезки проекта %s", project_id)
                tb_str = traceback.format_exc()
                write_last_error_log(
                    project_id=project_id,
                    title=str(proj.get("title") or ""),
                    source=str(proj.get("source_url_or_path") or ""),
                    mode=f"{proj.get('source_mode') or 'video'}/{(proj.get('config') or {}).get('mode') or ''}",
                    tb_text=tb_str,
                )
                self._append_log(project_id, f"Ошибка: {exc}")
                err_msg = sanitize_diagnostic_text(str(exc))[:600]
                if isinstance(exc, _dl.YouTubeBotCheckError) or getattr(exc, "code", "") == "youtube_auth_required":
                    err_msg = f"[youtube_auth_required] {err_msg}"
                self.db.update_project(project_id, status="error", stage="Ошибка", error_text=err_msg, queue_order=0)
        finally:
            with self._cond:
                self._interrupt_requested.discard(key)
                self._renderers.pop(key, None)
                self._cancel_events.pop(key, None)
                self._active_procs.pop(key, None)
                self._resume_flags.pop(key, None)
                self._cond.notify_all()

    def rerender_clip_async(self, clip_id: str, overrides: dict | None = None) -> dict:
        clip = self.db.get_clip(clip_id)
        if not clip:
            raise KeyError("Клип не найден")
        self._ensure_worker_alive()
        ev = threading.Event()
        rend = Renderer()
        sr_key = f"sr:{clip_id}"
        with self._cond:
            busy = bool(self._active_project_id is not None or len(self._pending_queue) > 0)
            init_status = "queued" if busy else "rendering"
            prev = self._single_rerender_targets.get(clip_id)
            if prev is not None:
                prev[0].set()
                prev[1].cancel()
            self._pending_queue = [
                it for it in self._pending_queue
                if not (it[0] == sr_key and (self._single_rerender_payloads.pop(it, None) is not None or True))
            ]
            tok = self._run_tokens.get(sr_key, 0) + 1
            self._run_tokens[sr_key] = tok
            q_item = (sr_key, tok)
            self._single_rerender_targets[clip_id] = (ev, rend)
            self._single_rerender_payloads[q_item] = (ev, rend)
            self._pending_queue.append(q_item)
            updated = self.db.update_clip(clip_id, status=init_status, overrides_patch=overrides, error_text="")
            self._cond.notify_all()
        return updated

    def cancel_clip_rerender(self, clip_id: str) -> dict | None:
        sr_key = f"sr:{clip_id}"
        with self._cond:
            pair = self._single_rerender_targets.get(clip_id)
            if pair is not None:
                pair[0].set()
                pair[1].cancel()
            kept: list[tuple[str, int]] = []
            for it in self._pending_queue:
                if it[0] == sr_key:
                    self._single_rerender_payloads.pop(it, None)
                else:
                    kept.append(it)
            self._pending_queue = kept
            self._cond.notify_all()
            if self._active_project_id != sr_key:
                self._single_rerender_targets.pop(clip_id, None)
            clip = self.db.get_clip(clip_id)
            if clip and clip.get("status") in ("rendering", "queued"):
                mp4 = str(clip.get("mp4_path") or "").strip()
                new_st = "ready" if (mp4 and Path(mp4).is_file()) else "error"
                return self.db.update_clip(clip_id, status=new_st, error_text="Перерендер отменён")
            return clip

    def _do_rerender_clip(
        self,
        clip_id: str,
        cancel_event: threading.Event | None = None,
        renderer: Renderer | None = None,
    ) -> None:
        def _set_status(**fields) -> None:
            # Завершение старого запуска не должно снимать статус новой задачи.
            with self._cond:
                current = self._single_rerender_targets.get(clip_id)
                if current is None or current[0] is cancel_event:
                    self.db.update_clip(clip_id, **fields)

        clip: dict | None = None
        proj: dict | None = None
        try:
            clip = self.db.get_clip(clip_id)
            if not clip:
                return
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Перерендер отменён")
            _set_status(status="rendering", error_text="")
            proj = self.db.get_project(clip["project_id"])
            if not proj:
                raise RuntimeError("Проект клипа не найден")
            sysinfo = check_system()
            src_media, _sec_offset = self._resolve_clip_source_video(
                proj,
                clip,
                sysinfo,
                cancel_event=cancel_event,
            )
            with runtime.render_lock(
                lock_dir=self.db.db_path.parent,
                cancel_event=cancel_event,
                on_wait=lambda: _set_status(status="queued"),
            ):
                _set_status(status="rendering", error_text="")
                self._rerender_single_clip_atomic(
                    proj,
                    clip,
                    src_media,
                    sysinfo,
                    cancel_event=cancel_event,
                    renderer=renderer,
                    section_offset_sec=_sec_offset,
                )
        except CancelledError:
            mp4 = str((clip or {}).get("mp4_path") or "").strip()
            st = "ready" if (mp4 and Path(mp4).is_file()) else "error"
            _set_status(status=st, error_text="Перерендер отменён")
        except Exception as exc:
            log.exception("Ошибка перерендера клипа %s", clip_id)
            write_last_error_log(
                project_id=str((proj or {}).get("id") or clip_id),
                title=str((clip or {}).get("title") or ""),
                source=str((clip or {}).get("source_media_path") or ""),
                mode="rerender",
                tb_text=traceback.format_exc(),
            )
            _set_status(status="error", error_text=sanitize_diagnostic_text(str(exc))[:500])
        finally:
            with self._cond:
                cur = self._single_rerender_targets.get(clip_id)
                if cur is None or cur[0] is cancel_event:
                    self._single_rerender_targets.pop(clip_id, None)
                    cur_clip = self.db.get_clip(clip_id)
                    if cur_clip and cur_clip.get("status") in ("rendering", "queued"):
                        mp4 = str(cur_clip.get("mp4_path") or "").strip()
                        st = "ready" if (mp4 and Path(mp4).is_file()) else "error"
                        self.db.update_clip(
                            clip_id,
                            status=st,
                            error_text="" if st == "ready" else "Перерендер прерван",
                        )

    def test_render_preview(
        self,
        clip_id: str | None,
        source: str | None,
        config_dict: dict,
        start_sec: float | None = None,
    ) -> dict:
        """Быстрый 5-секундный тест-рендер выбранного клипа или исходника в FFmpeg."""
        sysinfo = check_system()
        merged_cfg = merge_studio_config(config_dict)
        preview_dir = paths.TEMP_DIR / "studio_previews"
        preview_dir.mkdir(parents=True, exist_ok=True)

        if clip_id:
            clip = self.db.get_clip(clip_id)
            if not clip:
                raise KeyError("Клип не найден")
            proj = self.db.get_project(clip["project_id"])
            merged_cfg = merge_studio_config(proj["config"] if proj else {}, config_dict)
            src_media = Path(clip["source_media_path"] or (proj["source_media_path"] if proj else "") or "")
            if not src_media.is_file() or not processor.has_video_stream(sysinfo.ffprobe, src_media):
                if proj:
                    src_media = self._resolve_or_restore_project_source(proj, sysinfo)
                else:
                    raise FileNotFoundError("Исходник клипа с видеопотоком не найден на диске")
            rel_start = float(clip["rel_start_sec"])
            rel_end = min(float(clip["rel_end_sec"]), rel_start + 5.0)
            time_offset = rel_start - float(clip["start_sec"])
            words_data = clip.get("words") or []
            hf_clip_hook = str(clip.get("hook_text") or "")
        else:
            raw_src = (source or "").strip()
            if not raw_src:
                raise ValueError("Укажите локальный файл или выберите готовый клип для тест-рендера")
            hf_clip_hook = ""
            src_media = Path(raw_src)
            if not src_media.is_file():
                raise ValueError("Тест-рендер без готового клипа поддерживается для локального видеофайла")
            if not processor.has_video_stream(sysinfo.ffprobe, src_media):
                raise ValueError(f"Файл {src_media.name} не содержит видеопотока (только аудио)")
            total_dur = splitter.probe_duration(sysinfo.ffprobe, src_media)
            rel_start = min(max(0.0, float(start_sec if start_sec is not None else 10.0)), max(0.0, total_dur - 1.0))
            rel_end = min(total_dur, rel_start + 5.0)
            time_offset = 0.0
            words_data = [
                {"word": "Пример", "start": rel_start + 0.2, "end": rel_start + 1.0},
                {"word": "живых", "start": rel_start + 1.1, "end": rel_start + 2.0},
                {"word": "субтитров", "start": rel_start + 2.1, "end": rel_start + 3.4},
                {"word": "boCut", "start": rel_start + 3.5, "end": rel_start + 4.8},
            ]

        if not processor.has_video_stream(sysinfo.ffprobe, src_media):
            raise RuntimeError(
                f"Файл {src_media.name} не содержит видеопотока (только аудио). "
                "Перезапустите проект или восстановите видеоисходник."
            )
        job_cfg = build_job_config(str(src_media), merged_cfg, sysinfo, preview_dir)
        found_reg = _maybe_autodetect_split(job_cfg, src_media, sysinfo.ffmpeg)
        work_dir = preview_dir / f"work_{secrets.token_hex(4)}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            ass_path, fonts_dir = _build_clip_ass(
                words_data, rel_start, rel_end, work_dir / "sub.ass", job_cfg, time_offset=time_offset
            )
            timed_plans = [(0.5, min(rel_end - rel_start, 4.5))] if (job_cfg.banner and job_cfg.banner_mode == "timed") else None
            preview_cens = [
                (
                    max(0.0, float(w["start"]) + time_offset - rel_start),
                    min(rel_end - rel_start, float(w["end"]) + time_offset - rel_start),
                )
                for w in (words_data or [])
                if w.get("censored")
                and (float(w["end"]) + time_offset) > rel_start
                and (float(w["start"]) + time_offset) < rel_end
            ]
            hf_preview_words_all = _hf_raw_words_from_clip(
                words_data, rel_start, rel_end, time_offset=time_offset
            )
            hf_preview_words = hf_preview_words_all if job_cfg.subs_enabled else []
            from core import hyperframes_script
            hf_preview_events = (
                list(job_cfg.hf_overlay_events)
                if isinstance(job_cfg.hf_overlay_events, list)
                else hyperframes_script.local_overlay_events("", hf_preview_words_all, rel_end - rel_start)
                if job_cfg.hf_enabled and job_cfg.hf_ai_overlays else []
            )
            hf_preview_hook = _hf_hook_text(job_cfg, hf_clip_hook)
            with runtime.render_lock(lock_dir=self.db.db_path.parent, timeout=10.0):
                rendered = render_clips(
                    sysinfo.ffmpeg,
                    src_media,
                    [splitter.Segment(rel_start, rel_end)],
                    work_dir,
                    job_cfg.crop_mode,
                    job_cfg.encoder,
                    banner=job_cfg.banner,
                    subtitle_paths=[ass_path] if ass_path else None,
                    fonts_dir=fonts_dir,
                    split=job_cfg.split,
                    banner_mode=job_cfg.banner_mode,
                    timed_plans=timed_plans,
                    duck_volume=job_cfg.banner_duck_volume,
                    banner_audio_volume=job_cfg.banner_audio_volume,
                    workers=job_cfg.render_workers,
                    ffmpeg_threads=job_cfg.ffmpeg_threads,
                    ffmpeg_preset=job_cfg.ffmpeg_preset,
                    below_normal=job_cfg.below_normal,
                    censor_intervals_list=[preview_cens] if preview_cens else None,
                    retention_preset=job_cfg.retention_preset,
                    retention_cache_dir=preview_dir / "retention_bg",
                    audio_stream_index=job_cfg.audio_stream_index,
                    retention_video=job_cfg.retention_video,
                    retention_videos=list(job_cfg.retention_videos or []),
                    retention_height_pct=job_cfg.retention_height_pct,
                    retention_enabled=job_cfg.retention_enabled,
                    uniquify_mode=job_cfg.uniquify_mode,
                    overlay_image_path=job_cfg.overlay_image_path,
                    overlay_x=job_cfg.overlay_x,
                    overlay_y=job_cfg.overlay_y,
                    overlay_scale=job_cfg.overlay_scale,
                    overlay_start=job_cfg.overlay_start,
                    overlay_end=job_cfg.overlay_end,
                    music_file=getattr(job_cfg, "music_file", None),
                    music_volume=getattr(job_cfg, "music_volume", 0.25),
                    music_fade_out=getattr(job_cfg, "music_fade_out", True),
                    screen_region=getattr(job_cfg, "screen_region", None),
                    hyperframes_enabled=bool(getattr(job_cfg, "hf_enabled", False)),
                    hyperframes_style=str(getattr(job_cfg, "hf_subtitle_style", "pop") or "pop"),
                    hyperframes_hook_style=str(getattr(job_cfg, "hf_hook_style", "punch") or "punch"),
                    hyperframes_progress_bar=bool(getattr(job_cfg, "hf_progress_bar", False)),
                    hyperframes_words=[hf_preview_words],
                    hyperframes_events=[hf_preview_events],
                    hyperframes_hooks=[hf_preview_hook],
                    hyperframes_hook_duration=float(getattr(job_cfg, "hook_duration_sec", 3.2) or 3.2),
                    hyperframes_sfx_enabled=bool(getattr(job_cfg, "hf_sfx_enabled", True)),
                    edits=getattr(job_cfg, "edits", None),
                    hyperframes_sfx_volume=float(getattr(job_cfg, "hf_sfx_volume", 0.20)),
                    hyperframes_work_dir=work_dir / "hyperframes",
                )
            filename = f"preview_{secrets.token_hex(4)}.mp4"
            final = preview_dir / filename
            shutil.move(str(rendered[0]), str(final))
            return {
                "filename": filename,
                "preview_url": f"/api/media/preview/{filename}",
                "duration": rel_end - rel_start,
                "webcam_region": list(found_reg) if found_reg is not None else None,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    # --------------------------------------------------------- batch reels
    def start_batch_reels(
        self,
        items: list[dict[str, Any]],
        account_id: str | None = None,
        caption_mode: str = "template",
        hashtags_template: str = "#reels #видео",
        force: bool = False,
        pause_sec: float = 1.5,
    ) -> dict[str, Any]:
        job_id = secrets.token_hex(6)
        ev = threading.Event()
        job_items = [
            {
                "clip_id": str(it["clip_id"]),
                "scheduled_at": str(it.get("scheduled_at") or ""),
                "caption": str(it.get("caption") or ""),
                "status": "pending",
                "error": "",
                "post_id": "",
            }
            for it in items
        ]
        state = {
            "job_id": job_id,
            "status": "running",
            "total": len(job_items),
            "done": 0,
            "failed": 0,
            "skipped": 0,
            "current_clip_id": None,
            "account_id": account_id or "",
            "items": job_items,
        }
        with self._lock:
            self._batch_jobs[job_id] = state
            self._batch_cancels[job_id] = ev

        threading.Thread(
            target=self._run_batch_reels,
            args=(job_id, account_id, caption_mode, hashtags_template, force, float(pause_sec)),
            daemon=True,
            name=f"batch-reels-{job_id}",
        ).start()
        return self.get_batch_status(job_id) or state

    def get_batch_status(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._batch_jobs.get(job_id)
            if not st:
                return None
            return {
                **st,
                "items": [dict(x) for x in st["items"]],
            }

    def cancel_batch_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._batch_cancels.get(job_id)
            st = self._batch_jobs.get(job_id)
        if ev is not None:
            ev.set()
        if st is None:
            return None
        return self.get_batch_status(job_id)

    @staticmethod
    def _already_scheduled_reels(clip: dict) -> bool:
        for rec in clip.get("published") or []:
            if (
                "instagram" in (rec.get("platforms") or [])
                and rec.get("status") != "error"
            ):
                return True
        return False

    def _build_batch_caption(
        self,
        clip: dict,
        explicit_caption: str,
        caption_mode: str,
        hashtags_template: str,
    ) -> str:
        if explicit_caption.strip():
            return explicit_caption.strip()
        title = str(clip.get("title") or f"Клип #{int(clip.get('index_num', 0)) + 1}").strip()
        tags = (hashtags_template or "").strip()
        if caption_mode == "ai":
            cfg = ai.load_config()
            if ai.has_key(cfg):
                transcript = " ".join(str(w.get("word") or "") for w in (clip.get("words") or []))
                return ai.generate_social_caption(title, transcript, cfg=cfg)
        if caption_mode == "title":
            return title or tags or "#reels"
        return f"{title}\n{tags}".strip() if (title and tags) else (title or tags or "#reels")

    def _run_batch_reels(
        self,
        job_id: str,
        account_id: str | None,
        caption_mode: str,
        hashtags_template: str,
        force: bool,
        pause_sec: float,
    ) -> None:
        with self._lock:
            ev = self._batch_cancels[job_id]
            state = self._batch_jobs[job_id]
            total = len(state["items"])

        resolved_account = (account_id or "").strip()
        if not resolved_account:
            try:
                ig = publisher.instagram_accounts()
                if ig:
                    resolved_account = str(ig[0].get("_id") or ig[0].get("id") or "")
            except Exception as exc:
                log.warning("Не удалось получить Instagram-аккаунт для батча %s: %s", job_id, exc)

        cancelled = False
        for idx in range(total):
            if ev.is_set():
                cancelled = True
                break
            with self._lock:
                it = state["items"][idx]
                clip_id = it["clip_id"]
                sched_raw = it["scheduled_at"]
                explicit_cap = it["caption"]
                state["current_clip_id"] = clip_id
                it["status"] = "uploading"

            clip = self.db.get_clip(clip_id)
            if not clip or not clip.get("mp4_path") or not Path(clip["mp4_path"]).is_file():
                with self._lock:
                    state["items"][idx]["status"] = "error"
                    state["items"][idx]["error"] = "Файл клипа не найден"
                    state["failed"] += 1
                continue

            if not force and self._already_scheduled_reels(clip):
                with self._lock:
                    state["items"][idx]["status"] = "skipped"
                    state["skipped"] += 1
                continue

            if not resolved_account:
                with self._lock:
                    state["items"][idx]["status"] = "error"
                    state["items"][idx]["error"] = "Не выбран Instagram-аккаунт в Zernio"
                    state["failed"] += 1
                continue

            try:
                sched_dt = publisher.parse_schedule_at(sched_raw)
                caption = self._build_batch_caption(clip, explicit_cap, caption_mode, hashtags_template)
                res = publisher.publish_clip(
                    Path(clip["mp4_path"]),
                    [resolved_account],
                    caption,
                    schedule_at=sched_dt,
                )
                post_id = str(res.get("_id") or res.get("id") or "")
                sched_iso = (
                    sched_dt.astimezone(UTC).isoformat(timespec="seconds")
                    if sched_dt
                    else None
                )
                history = list(clip.get("published") or [])
                history.append({
                    "platforms": ["instagram"],
                    "account_id": resolved_account,
                    "scheduled_at": sched_iso,
                    "post_id": post_id,
                    "caption": caption,
                    "status": "scheduled" if sched_iso else "published",
                    "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                })
                self.db.update_clip(clip_id, published=history)
                with self._lock:
                    state["items"][idx]["status"] = "scheduled"
                    state["items"][idx]["post_id"] = post_id
                    state["done"] += 1
            except Exception as exc:
                err_txt = str(exc)[:300]
                history = list(clip.get("published") or [])
                history.append({
                    "platforms": ["instagram"],
                    "account_id": resolved_account,
                    "scheduled_at": sched_raw or None,
                    "post_id": "",
                    "status": "error",
                    "error": err_txt,
                    "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                })
                self.db.update_clip(clip_id, published=history)
                with self._lock:
                    state["items"][idx]["status"] = "error"
                    state["items"][idx]["error"] = err_txt
                    state["failed"] += 1

            if idx < total - 1 and pause_sec > 0:
                if ev.wait(pause_sec):
                    cancelled = True
                    break

        with self._lock:
            state["current_clip_id"] = None
            state["status"] = "cancelled" if (cancelled or ev.is_set()) else "done"

    # ------------------------------------------------- source cache & batch rerender
    def active_source_cache_keys(self) -> set[str]:
        keys: set[str] = set()
        for proj in self.db.list_projects():
            if proj.get("status") not in NON_BLOCKING_STATUSES:
                k = str(proj.get("source_cache_key") or "").strip()
                if not k:
                    src = str(proj.get("source_url_or_path") or "").strip()
                    if src.lower().startswith(("http://", "https://")):
                        k = source_cache.canonical_source_key(src)
                if k:
                    keys.add(k)
        with self._lock:
            for pid, bstate in self._batch_rerender_jobs.items():
                if bstate.get("status") in ("queued", "running", "restoring"):
                    p = self.db.get_project(pid)
                    if p:
                        k = str(p.get("source_cache_key") or "").strip()
                        if not k and str(p.get("source_url_or_path") or "").lower().startswith(("http://", "https://")):
                            k = source_cache.canonical_source_key(p["source_url_or_path"])
                        if k:
                            keys.add(k)
        return keys

    def _resolve_or_restore_project_source(
        self,
        proj: dict,
        sysinfo,
        *,
        cancel_event: threading.Event | None = None,
        status_cb=None,
    ) -> Path:
        range_start, range_end = _project_range_bounds(proj)
        cp = proj.get("checkpoint") or {}
        range_trimmed = bool(cp.get("range_trimmed"))
        work_dir = _project_work_dir(proj["id"], proj)
        work_dir.mkdir(parents=True, exist_ok=True)

        def _cut_range(path: Path, target_name: str = "restored_range_source.mp4") -> Path:
            return downloader.cut_local_section(
                path,
                work_dir / target_name,
                range_start or 0.0,
                range_end,
                Path(sysinfo.ffmpeg).parent,
                cancel_event=cancel_event,
            )

        def _maybe_cut(path: Path) -> Path:
            if range_start is not None and not range_trimmed:
                if status_cb:
                    status_cb("Подготовка источника в границах выбранного диапазона.")
                restored = _cut_range(path)
                cp_state = dict(proj.get("checkpoint") or {})
                cp_state["range_trimmed"] = True
                cp_state["media_timeline"] = "section_local"
                self.db.update_project(proj["id"], checkpoint=cp_state, source_media_path=str(restored))
                return restored
            return path

        raw_src_media = str(proj.get("source_media_path") or "").strip()
        if raw_src_media:
            p = Path(raw_src_media)
            if p.is_file() and p.stat().st_size > 0 and processor.has_video_stream(sysinfo.ffprobe, p):
                restored = _maybe_cut(p)
                if restored != p:
                    self.db.update_project(proj["id"], source_media_path=str(restored))
                return restored

        src_url_or_path = str(proj.get("source_url_or_path") or "").strip()
        cached = source_cache.find_cached_video_for_project(
            proj.get("source_cache_key"),
            src_url_or_path,
        )
        if cached is not None:
            restored = _maybe_cut(cached)
            self.db.update_project(proj["id"], source_media_path=str(restored))
            return restored

        # Совместимость со старыми проектами: исходник внутри projects/<name>/source/
        work_dir = _project_work_dir(proj["id"], proj)
        if work_dir.is_dir():
            for ext in ("*.mp4", "*.mkv", "*.webm", "*.mov", "*.m4v"):
                cands = [
                    f for f in work_dir.glob(ext)
                    if f.is_file() and f.stat().st_size > 10000 and processor.has_video_stream(sysinfo.ffprobe, f)
                ]
                if cands:
                    chosen = max(cands, key=lambda f: f.stat().st_size)
                    restored = _maybe_cut(chosen)
                    self.db.update_project(proj["id"], source_media_path=str(restored))
                    return restored

        is_url = src_url_or_path.lower().startswith(("http://", "https://"))
        if not is_url:
            if src_url_or_path and Path(src_url_or_path).is_file():
                restored = _maybe_cut(Path(src_url_or_path))
                if restored != Path(src_url_or_path):
                    self.db.update_project(proj["id"], source_media_path=str(restored))
                return restored
            raise FileNotFoundError(f"Исходный локальный файл не найден на диске: {src_url_or_path}")

        if status_cb:
            status_cb("Восстанавливаю исходник из ссылки…")
        self._append_log(proj["id"], "Исходник не найден в кэше — восстанавливаю из ссылки…")
        dl_temp = work_dir / "restore_dl"
        dl_temp.mkdir(parents=True, exist_ok=True)
        job_cfg = build_job_config(src_url_or_path, proj.get("config") or {}, sysinfo, _project_out_dir(proj))
        section_range = None
        if range_start is not None:
            section_range = (range_start, range_end)
        source_timeline = "full_source"
        restored: Path | None = None
        try:
            try:
                restored = downloader.download_video(
                    src_url_or_path,
                    dl_temp,
                    Path(sysinfo.ffmpeg).parent,
                    log=lambda m: self._append_log(proj["id"], m),
                    cancel_event=cancel_event,
                    max_quality=job_cfg.max_quality,
                    section_range=section_range,
                )
                source_timeline = "section_local" if section_range is not None else "full_source"
            except DownloadCancelled:
                raise
            except Exception as exc:
                if section_range is None:
                    raise
                self._append_log(
                    proj["id"],
                    f"Не удалось скачать диапазон ({exc}) — качаю полный источник и режу локально.",
                )
                restored = downloader.download_video(
                    src_url_or_path,
                    dl_temp,
                    Path(sysinfo.ffmpeg).parent,
                    log=lambda m: self._append_log(proj["id"], m),
                    cancel_event=cancel_event,
                    max_quality=job_cfg.max_quality,
                    use_cache=False,
                )
                restored = _cut_range(restored, "restored_full_range.mp4")
                source_timeline = "section_local"
            if range_start is not None and range_end is not None and restored.is_file():
                expected = max(0.1, range_end - range_start)
                actual = splitter.probe_duration(sysinfo.ffprobe, restored)
                if actual > expected + 30.0:
                    if source_timeline == "section_local":
                        self._append_log(
                            proj["id"],
                            "yt-dlp вернул секцию длиннее диапазона — обрезаю от 0 локально.",
                        )
                        restored = downloader.cut_local_section(
                            restored,
                            dl_temp / "restored_section_trim.mp4",
                            0.0,
                            expected,
                            Path(sysinfo.ffmpeg).parent,
                            cancel_event=cancel_event,
                        )
                    else:
                        self._append_log(
                            proj["id"],
                            "yt-dlp вернул полный источник вместо диапазона — обрезаю локально.",
                        )
                        restored = _cut_range(restored, "restored_full_range.mp4")
                    source_timeline = "section_local"
            if restored.is_relative_to(dl_temp):
                target = work_dir / "restored_source.mp4"
                target.unlink(missing_ok=True)
                shutil.move(str(restored), str(target))
                restored = target
        finally:
            shutil.rmtree(dl_temp, ignore_errors=True)
        if restored is None or not restored.is_file():
            raise RuntimeError("Не удалось восстановить исходник для перерендера")
        if range_start is not None:
            cp_state = dict(proj.get("checkpoint") or {})
            cp_state["range_trimmed"] = True
            cp_state["media_timeline"] = source_timeline
            self.db.update_project(proj["id"], checkpoint=cp_state)
        cache_key = source_cache.canonical_source_key(src_url_or_path)
        self.db.update_project(
            proj["id"],
            source_media_path=str(restored),
            source_cache_key=cache_key,
        )
        return restored

    def _resolve_clip_source_video(
        self,
        proj: dict,
        clip: dict,
        sysinfo,
        *,
        cancel_event: threading.Event | None = None,
        status_cb=None,
    ) -> tuple[Path, float]:
        """Возвращает (путь_к_видео_клипа, section_offset_sec), строго учитывая сегмент VOD."""
        c_start = float(clip.get("start_sec") or 0.0)
        c_end = float(clip.get("end_sec") or c_start)
        raw_rel = clip.get("rel_start_sec")
        inferred_offset = max(0.0, c_start - float(raw_rel)) if raw_rel is not None else 0.0
        explicit_offset = clip.get("section_offset_sec")
        sec_offset = float(explicit_offset) if explicit_offset is not None else inferred_offset

        # 1. Явный файл сегмента/исходника конкретного клипа
        for key in ("source_section_path", "source_media_path"):
            raw_p = str(clip.get(key) or "").strip()
            if not raw_p:
                continue
            p = Path(raw_p)
            if p.is_file() and p.stat().st_size > 0 and processor.has_video_stream(sysinfo.ffprobe, p):
                return p, sec_offset

        # 2. Поиск среди section_*.mp4 в рабочей папке проекта по метаданным/индексу клипа (никогда не подставляем чужой section_000!)
        work_dir = _project_work_dir(proj["id"], proj)
        src_dir = work_dir / "source"
        clip_idx = int(clip.get("index_num") or 0)
        cp = proj.get("checkpoint") or {}
        cp_sections = cp.get("sections") or []
        if isinstance(cp_sections, list):
            for sec_meta in cp_sections:
                if not isinstance(sec_meta, dict):
                    continue
                s0 = float(sec_meta.get("start_sec") or sec_meta.get("offset_sec") or 0.0)
                s1 = float(sec_meta.get("end_sec") or 0.0)
                sp = Path(str(sec_meta.get("path") or ""))
                if s0 <= c_start + 0.5 and (s1 <= 0 or c_end <= s1 + 0.5):
                    if sp.is_file() and processor.has_video_stream(sysinfo.ffprobe, sp):
                        return sp, s0

        for cand_dir in (work_dir, src_dir):
            if not cand_dir.is_dir():
                continue
            exact_sec = cand_dir / f"section_{clip_idx:03d}.mp4"
            if exact_sec.is_file() and processor.has_video_stream(sysinfo.ffprobe, exact_sec):
                return exact_sec, sec_offset

        has_any_sections = any(
            d.is_dir() and any(d.glob("section_*.mp4"))
            for d in (work_dir, src_dir)
        )
        is_vod_mode = str(proj.get("source_mode") or "") in ("stream", "stream_vod") or has_any_sections or sec_offset > 0.5
        src_url = str(proj.get("source_url_or_path") or "").strip()
        if is_vod_mode and src_url.lower().startswith(("http://", "https://")):
            if status_cb:
                status_cb(f"Докачиваю видеосегмент клипа #{clip_idx + 1}…")
            dl_dir = work_dir / f"section_restore_{clip_idx:03d}"
            dl_dir.mkdir(parents=True, exist_ok=True)
            job_cfg = build_job_config(src_url, proj.get("config") or {}, sysinfo, _project_out_dir(proj))
            range_offset = float(job_cfg.range_start or 0.0)
            sec_ranges = [(c_start + range_offset, max(c_start + 1.0, c_end) + range_offset)]
            downloaded = downloader.download_sections(
                url=src_url,
                temp_dir=dl_dir,
                ffmpeg_location=Path(sysinfo.ffmpeg).parent,
                ranges=sec_ranges,
                cancel_event=cancel_event,
                max_quality=job_cfg.max_quality,
            )
            if downloaded and downloaded[0].is_file() and processor.has_video_stream(sysinfo.ffprobe, downloaded[0]):
                self.db.update_clip(clip["id"], source_media_path=str(downloaded[0]), rel_start_sec=0.0, rel_end_sec=max(0.2, c_end - c_start))
                return downloaded[0], c_start

        # 3. Обычный одиночный видеоролик (без сегментного смещения)
        full_src = self._resolve_or_restore_project_source(
            proj,
            sysinfo,
            cancel_event=cancel_event,
            status_cb=status_cb,
        )
        return full_src, 0.0

    def _rerender_single_clip_atomic(
        self,
        proj: dict,
        clip: dict,
        src_media: Path,
        sysinfo,
        *,
        config_overrides: dict[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
        renderer: Renderer | None = None,
        section_offset_sec: float | None = None,
    ) -> Path:
        merged_cfg = dict(proj.get("config") or {})
        if config_overrides:
            merged_cfg.update(config_overrides)
        merged_ov = dict(clip.get("overrides") or {})
        batch_patch = {}
        if config_overrides:
            for k in (
                "crop_mode", "layout", "split", "webcam_region", "webcam_locked",
                "screen_region", "cam_top", "cam_pct", "separator", "sep_color",
                "clip_contrast", "clip_brightness", "clip_saturation", "clip_mirror", "clip_speed",
                "subtitle_x_pct", "banner_x_pct", "camera_box", "screen_box", "edit_hook", "edit_sub",
                "banner", "banner_file", "banner_mode", "banner_y", "banner_scale",
                "banner_key_mode", "banner_bg_mode", "banner_key_color",
                "banner_key_similarity", "banner_key_blend",
                "banner_pause_video", "banner_pause_at_sec", "banner_duck", "banner_audio_volume",
                "subs_enabled", "sub_style", "sub_accent", "sub_caps", "sub_font", "sub_size", "sub_margin_v",
                "sub_color", "sub_accent_color", "sub_outline_color",
                "sub_outline_enabled", "sub_outline_width", "sub_highlight_enabled",
                "subtitle_y_pct", "overlay_image_path", "overlay_x", "overlay_y",
                "overlay_scale", "overlay_start", "overlay_end",
                "retention_enabled", "retention_preset", "retention_video", "retention_videos", "retention_height_pct",
                "retention_random_start", "randomize_style_per_clip",
                "uniquify_mode",
                "music_file", "music_volume", "music_fade_out",
                "hook_enabled", "hook_text", "hook_size", "hook_color", "hook_y",
                "hook_x_pct", "hook_y_pct", "hook_font_size", "hook_font_name",
                "hook_text_color", "hook_bg_style", "hook_bg_color", "hook_bg_opacity",
                "hook_outline_width", "hook_duration_sec", "hook_max_width_pct", "hook_uppercase",
                "hf_enabled", "hf_subtitle_style", "hf_hook_style", "hf_ai_overlays", "hf_progress_bar",
                "hf_overlay_events", "hf_sfx_enabled", "hf_sfx_volume",
                "movie_part_badge", "part_badge_enabled", "part_badge_y", "part_badge_x_align",
                "part_badge_x", "part_badge_prefix", "part_start_number",
            ):
                if k in config_overrides:
                    merged_ov.pop(k, None)
                    batch_patch[k] = config_overrides[k]

        if not processor.has_video_stream(sysinfo.ffprobe, src_media):
            raise RuntimeError(
                f"Файл {src_media.name} не содержит видеопотока (только аудио). "
                "Перезапустите проект или восстановите видеоисходник."
            )
        job_cfg = build_job_config(
            str(src_media),
            merged_cfg,
            sysinfo,
            _project_out_dir(proj),
            overrides=merged_ov,
        )
        _maybe_autodetect_split(job_cfg, src_media, sysinfo.ffmpeg)

        clip_no = int(clip.get("index_num") or 0) + 1
        rr_started = time.monotonic()
        self._append_log(
            proj["id"],
            f"Перерендер клипа #{clip_no}: исходник {src_media.name}, "
            f"энкодер {job_cfg.encoder}, раскладка {job_cfg.crop_mode}",
        )
        self.db.update_project(proj["id"], stage=f"Перерендер клипа #{clip_no}…")

        clip_start_orig = float(clip["start_sec"])
        clip_end_orig = float(clip["end_sec"])
        if section_offset_sec is not None:
            rel_start = max(0.0, clip_start_orig - float(section_offset_sec))
            rel_end = max(rel_start + 0.2, clip_end_orig - float(section_offset_sec))
        else:
            rel_start = float(clip["rel_start_sec"])
            rel_end = float(clip["rel_end_sec"])
        time_offset = rel_start - clip_start_orig
        clip_dur = max(MIN_EDITABLE_CLIP_DURATION, rel_end - rel_start)
        if (
            str(getattr(job_cfg, "music_file", None) or "").strip()
            and clip_dur > processor.MAX_MUSIC_CLIP_DURATION + 1e-6
        ):
            old_end = round(clip_end_orig, 3)
            clip_dur = round(processor.MAX_MUSIC_CLIP_DURATION, 3)
            rel_end = round(rel_start + clip_dur, 3)
            clip_end_orig = round(clip_start_orig + clip_dur, 3)
            self._append_log(
                proj["id"],
                f"Клип #{clip_no}: фоновая музыка активна — конец отрезка автоматически "
                f"обрезан с {old_end:.1f} до {clip_end_orig:.1f} с (лимит "
                f"{processor.MAX_MUSIC_CLIP_DURATION:.0f} с)",
            )
            try:
                self.db.update_clip(
                    clip["id"],
                    end_sec=clip_end_orig,
                    duration_sec=round(clip_dur, 3),
                    rel_end_sec=rel_end,
                )
                clip["end_sec"] = clip_end_orig
                clip["duration_sec"] = round(clip_dur, 3)
                clip["rel_end_sec"] = rel_end
            except Exception:
                pass
        render_words = _words_for_clip_interval(
            clip,
            self.db.get_project_transcript(proj["id"]),
            clip_start_orig,
            clip_end_orig,
        )
        if render_words:
            # Keep the expanded transcript in the clip record as well, so the
            # next editor open and a subsequent rerender see the same words.
            clip["words"] = render_words
            try:
                self.db.update_clip(clip["id"], words=render_words)
            except Exception:
                pass
        censor_intervals = [
            (
                max(0.0, float(w["start"]) - clip_start_orig),
                min(clip_dur, float(w["end"]) - clip_start_orig),
            )
            for w in render_words
            if w.get("censored")
            and float(w["end"]) > clip_start_orig
            and float(w["start"]) < clip_end_orig
        ]

        out_dir = _project_out_dir(proj)
        clips_dir = _project_clips_dir(proj)
        clips_dir.mkdir(parents=True, exist_ok=True)
        existing_mp4 = str(clip.get("mp4_path") or "").strip()
        if existing_mp4:
            target = Path(existing_mp4)
            if not target.is_absolute():
                target = runtime.user_data_dir() / target
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target = clips_dir / f"clip_{int(clip['index_num']) + 1:03d}.mp4"

        tmp_target = target.with_name(f"{target.stem}.rerender.tmp.mp4")
        work_dir = paths.TEMP_DIR / "studio_rerender" / f"{clip['id']}_{secrets.token_hex(3)}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            clip_ov = dict(clip.get("overrides") or {})
            span_key = [round(rel_start, 3), round(rel_end, 3)]
            cached_crop = (
                clip_ov.get("cached_crop_path")
                if job_cfg.crop_mode == "auto" and clip_ov.get("cached_crop_span") == span_key
                else None
            )
            cached_loudness = (
                clip_ov.get("cached_loudness")
                if clip_ov.get("cached_loudness_span") == span_key
                else None
            )
            newly_computed: dict[str, Any] = {}

            def _on_crop(_i: int, cp: dict | None) -> None:
                if cp is not None:
                    newly_computed["cached_crop_path"] = cp
                    newly_computed["cached_crop_span"] = span_key

            def _on_loud(_i: int, ld: dict | None) -> None:
                if ld is not None:
                    newly_computed["cached_loudness"] = ld
                    newly_computed["cached_loudness_span"] = span_key

            timed_plans = None
            if job_cfg.banner is not None and job_cfg.banner_mode == "timed":
                dur, _ = processor.probe_banner_media(sysinfo.ffprobe, job_cfg.banner.path)
                local_words = [
                    (float(w["start"]) - clip_start_orig, float(w["end"]) - clip_start_orig)
                    for w in render_words
                    if not w.get("hidden")
                    and float(w["end"]) > clip_start_orig
                    and float(w["start"]) < clip_end_orig
                ]
                win, _ = processor.resolve_banner_window(clip_dur, dur, local_words, job_cfg.banner)
                timed_plans = [win]

            top_badge_arg: dict[str, Any] | str | None = None
            if bool(job_cfg.part_badge_enabled is True) and (
                proj.get("source_mode") == "movies"
                or bool(merged_ov.get("part_badge_enabled") is True)
            ):
                part_num = int(
                    merged_ov.get("part_badge_number")
                    or (job_cfg.part_start_number + int(clip["index_num"]))
                )
                prefix = (job_cfg.part_badge_prefix or "Часть").strip() or "Часть"
                top_badge_arg = {
                    "enabled": True,
                    "text": f"{prefix} {part_num}",
                    "y": job_cfg.part_badge_y,
                    "x_align": job_cfg.part_badge_x_align,
                    "x": job_cfg.part_badge_x,
                }

            ass_path, fonts_dir = _build_clip_ass(
                render_words,
                rel_start,
                rel_end,
                work_dir / "sub.ass",
                job_cfg,
                time_offset=time_offset,
                top_badge=top_badge_arg,
                timed_plan=timed_plans[0] if timed_plans else None,
                hook_text_override=None,
                clip_hook_text=str(clip.get("hook_text") or ""),
            )
            self._append_log(
                proj["id"],
                "Перерендер: субтитры и хук собраны"
                + (f" (ASS: {Path(ass_path).name})" if ass_path else " (без субтитров)"),
            )
            last_log_t = {"t": 0.0}

            def _on_rr_progress(pct: float) -> None:
                now = time.monotonic()
                if now - last_log_t["t"] < 1.5:
                    return
                last_log_t["t"] = now
                done = max(0.0, min(1.0, pct)) * clip_dur
                self._append_log(
                    proj["id"],
                    f"Перерендер клипа #{clip_no}: {max(0.0, min(1.0, pct)) * 100:.0f}% "
                    f"({done:.1f} / {clip_dur:.1f} сек)",
                )

            pre_crop = None
            if job_cfg.movie_autocrop:
                cp_crop = str((proj.get("checkpoint") or {}).get("pre_crop") or "").strip()
                pre_crop = cp_crop or processor.detect_letterbox_crop(sysinfo.ffmpeg, sysinfo.ffprobe, src_media)

            hf_raw_words = _hf_raw_words_from_clip(
                render_words, rel_start, rel_end, time_offset=time_offset
            )
            hf_hook = _hf_hook_text(job_cfg, clip.get("hook_text"))
            hf_events = _hf_events_for_rerender(
                job_cfg,
                clip_title=str(clip.get("title") or ""),
                raw_words=hf_raw_words,
                duration=clip_dur,
                hook_text=hf_hook,
                log_fn=lambda m: self._append_log(proj["id"], m),
                cancel_event=cancel_event,
            )
            hf_words_for_render = hf_raw_words if job_cfg.subs_enabled else []
            if (
                hf_events
                and bool(getattr(job_cfg, "hf_enabled", False))
                and bool(getattr(job_cfg, "hf_ai_overlays", False))
                and getattr(job_cfg, "hf_overlay_events", None) is None
            ):
                newly_computed["hf_overlay_events"] = hf_events

            def _on_hf_rerender_stat(stat: dict) -> None:
                try:
                    cur_proj = self.db.get_project(proj["id"])
                    cp_cur = (
                        dict(cur_proj.get("checkpoint") or {})
                        if isinstance(cur_proj, dict)
                        else {}
                    )
                    hint = stat.get("slow_motion_hint")
                    cp_cur["slow_motion_hint"] = hint if isinstance(hint, dict) else None
                    prev_stats = cp_cur.get("hyperframes_stats")
                    merged_stats = list(prev_stats) if isinstance(prev_stats, list) else []
                    merged_stats.append(dict(stat))
                    cp_cur["hyperframes_stats"] = merged_stats[-50:]
                    self.db.update_project(proj["id"], checkpoint=cp_cur)
                except Exception:
                    pass

            rendered = render_clips(
                sysinfo.ffmpeg,
                src_media,
                [splitter.Segment(rel_start, rel_end)],
                work_dir,
                job_cfg.crop_mode,
                job_cfg.encoder,
                banner=job_cfg.banner,
                subtitle_paths=[ass_path] if ass_path else None,
                fonts_dir=fonts_dir,
                crop_paths=[cached_crop] if cached_crop is not None else None,
                split=job_cfg.split,
                banner_mode=job_cfg.banner_mode,
                timed_plans=timed_plans,
                duck_volume=job_cfg.banner_duck_volume,
                banner_audio_volume=job_cfg.banner_audio_volume,
                workers=1,
                ffmpeg_threads=job_cfg.ffmpeg_threads,
                ffmpeg_preset=job_cfg.ffmpeg_preset,
                below_normal=job_cfg.below_normal,
                cancel_event=cancel_event,
                renderer=renderer,
                censor_intervals_list=[censor_intervals] if censor_intervals else None,
                pre_crop=pre_crop,
                retention_preset=job_cfg.retention_preset,
                retention_cache_dir=_project_work_dir(proj["id"], proj) / "retention_bg",
                audio_stream_index=job_cfg.audio_stream_index,
                retention_video=job_cfg.retention_video,
                retention_videos=list(job_cfg.retention_videos or []),
                retention_height_pct=job_cfg.retention_height_pct,
                retention_random_start=job_cfg.retention_random_start,
                retention_enabled=job_cfg.retention_enabled,
                uniquify_mode=job_cfg.uniquify_mode,
                overlay_image_path=job_cfg.overlay_image_path,
                overlay_x=job_cfg.overlay_x,
                overlay_y=job_cfg.overlay_y,
                overlay_scale=job_cfg.overlay_scale,
                overlay_start=job_cfg.overlay_start,
                overlay_end=job_cfg.overlay_end,
                music_file=getattr(job_cfg, "music_file", None),
                music_volume=getattr(job_cfg, "music_volume", 0.25),
                music_fade_out=getattr(job_cfg, "music_fade_out", True),
                screen_region=getattr(job_cfg, "screen_region", None),
                hyperframes_enabled=bool(getattr(job_cfg, "hf_enabled", False)),
                hyperframes_style=str(getattr(job_cfg, "hf_subtitle_style", "pop") or "pop"),
                hyperframes_hook_style=str(getattr(job_cfg, "hf_hook_style", "punch") or "punch"),
                hyperframes_progress_bar=bool(getattr(job_cfg, "hf_progress_bar", False)),
                hyperframes_words=[hf_words_for_render],
                hyperframes_events=[hf_events],
                hyperframes_hooks=[hf_hook],
                hyperframes_hook_duration=float(getattr(job_cfg, "hook_duration_sec", 3.2) or 3.2),
                hyperframes_sfx_enabled=bool(getattr(job_cfg, "hf_sfx_enabled", True)),
                edits=getattr(job_cfg, "edits", None),
                hyperframes_sfx_volume=float(getattr(job_cfg, "hf_sfx_volume", 0.20)),
                hyperframes_work_dir=work_dir / "hyperframes",
                on_hyperframes_stats=_on_hf_rerender_stat,
                on_crop_path=_on_crop,
                measured_loudness_list=[cached_loudness] if cached_loudness is not None else None,
                on_measured_loudness=_on_loud,
                progress=_on_rr_progress,
                log=lambda m: self._append_log(proj["id"], m),
            )
            if not rendered or not rendered[0].is_file() or rendered[0].stat().st_size <= 0:
                raise RuntimeError("FFmpeg вернул пустой файл при перерендере")
            shutil.move(str(rendered[0]), str(tmp_target))
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Перерендер отменён")
            os.replace(tmp_target, target)
        except BaseException:
            tmp_target.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        thumb_path = out_dir / "thumbs" / f"clip_{int(clip['index_num']) + 1:03d}.png"
        thumb = _make_thumb(sysinfo.ffmpeg, target, thumb_path, clip_dur)
        with self._cond:
            current = self._single_rerender_targets.get(clip["id"])
            status = {} if current and current[0] is not cancel_event else {"status": "ready", "error_text": ""}
            self.db.update_clip(
                clip["id"],
                mp4_path=str(target),
                thumb_path=thumb or clip.get("thumb_path", ""),
                overrides_patch={**batch_patch, **newly_computed},
                overrides_snapshot=clip_ov,
                **status,
            )
        self._append_log(
            proj["id"],
            f"Клип #{clip_no} готов за {time.monotonic() - rr_started:.1f} сек",
        )
        try:
            self.db.update_project(proj["id"], stage="Готово")
        except Exception:
            pass
        return target

    def get_batch_rerender_status(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._batch_rerender_jobs.get(project_id)
            return dict(st) if st is not None else None

    def cancel_batch_rerender(self, project_id: str) -> bool:
        rr_key = f"rr:{project_id}"
        with self._cond:
            ev = self._batch_rerender_cancels.get(project_id)
            renderer = self._batch_rerender_renderers.get(project_id)
            st = self._batch_rerender_jobs.get(project_id)
            if ev is None or st is None or st.get("status") not in ("queued", "running", "restoring"):
                return False
            ev.set()
            st["cancelled"] = True
            was_queued = False
            kept: list[tuple[str, int]] = []
            for item in self._pending_queue:
                if item[0] == rr_key:
                    self._batch_rerender_payloads.pop(item, None)
                    was_queued = True
                else:
                    kept.append(item)
            self._pending_queue = kept
            if was_queued:
                st["status"] = "cancelled"
                st["stage"] = "Отменено в очереди"
                self._batch_rerender_renderers.pop(project_id, None)
                self._batch_rerender_cancels.pop(project_id, None)
            else:
                st["stage"] = "Отмена перерендера…"
            self._cond.notify_all()
        if renderer is not None:
            renderer.cancel()
        return True

    def start_batch_rerender(
        self,
        project_id: str,
        *,
        clip_ids: list[str] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        proj = self.db.get_project(project_id)
        if not proj:
            raise KeyError("Проект не найден")
        all_clips = self.db.list_clips(project_id)
        if clip_ids:
            wanted = {str(cid) for cid in clip_ids}
            clips = [c for c in all_clips if str(c["id"]) in wanted]
        else:
            clips = list(all_clips)
        if not clips:
            raise ValueError("В проекте нет клипов для перерендера")

        src_raw = str(proj.get("source_url_or_path") or "").strip()
        is_url = src_raw.lower().startswith(("http://", "https://"))
        if not is_url:
            has_local = (
                (proj.get("source_media_path") and Path(str(proj["source_media_path"])).is_file())
                or (src_raw and Path(src_raw).is_file())
            )
            if not has_local:
                raise FileNotFoundError(f"Исходный локальный файл не найден на диске: {src_raw or proj.get('source_media_path')}")

        clean_ov = {
            k: v
            for k, v in (overrides or {}).items()
            if v is not None
            or k in (
                "subtitle_y_pct",
                "overlay_image_path",
                "overlay_start",
                "overlay_end",
                "music_file",
                "hf_overlay_events",
                "screen_region",
            )
            or k in RETENTION_KEYS
        }

        self._ensure_worker_alive()
        rr_key = f"rr:{project_id}"
        with self._cond:
            cur = self._batch_rerender_jobs.get(project_id)
            if cur and cur.get("status") in ("queued", "running", "restoring"):
                raise RuntimeError("Пакетный перерендер этого проекта уже выполняется")
            if clean_ov:
                merged_cfg = dict(proj.get("config") or {})
                merged_cfg.update(clean_ov)
                self.db.update_project(project_id, config=merged_cfg)
            ev = threading.Event()
            renderer = Renderer()
            busy_now = self._active_project_id is not None or bool(self._pending_queue)
            state: dict[str, Any] = {
                "job_type": "batch_rerender",
                "project_id": project_id,
                "status": "queued" if busy_now else "running",
                "done": 0,
                "total": len(clips),
                "errors": 0,
                "progress": 0.0,
                "stage": "В очереди (ожидание свободного рендера)…" if busy_now else f"Перерендер клипа 1 из {len(clips)}…",
                "cancelled": False,
                "error_text": "",
            }
            tok = self._run_tokens.get(rr_key, 0) + 1
            self._run_tokens[rr_key] = tok
            q_item = (rr_key, tok)
            self._batch_rerender_jobs[project_id] = state
            self._batch_rerender_cancels[project_id] = ev
            self._batch_rerender_renderers[project_id] = renderer
            self._batch_rerender_payloads[q_item] = ([str(c["id"]) for c in clips], clean_ov, ev, renderer)
            self._pending_queue.append(q_item)
            self._cond.notify_all()
        return dict(state)

    def _run_batch_rerender(
        self,
        project_id: str,
        clip_ids: list[str],
        overrides: dict[str, Any],
        ev: threading.Event,
        renderer: Renderer,
    ) -> None:
        total = len(clip_ids)
        done = 0
        errors = 0
        try:
            proj = self.db.get_project(project_id)
            if not proj:
                raise RuntimeError("Проект удалён")
            sysinfo = check_system()
            self._append_log(project_id, f"Пакетный перерендер: {total} клип(ов)…")

            def _set_stage(msg: str, status: str = "running") -> None:
                with self._lock:
                    st = self._batch_rerender_jobs.get(project_id)
                    if st:
                        st["stage"] = msg
                        st["status"] = status

            try:
                with runtime.render_lock(
                    lock_dir=self.db.db_path.parent,
                    cancel_event=ev,
                    on_wait=lambda: _set_stage("Ожидание освобождения рендера…", status="queued"),
                ):
                    for idx, cid in enumerate(clip_ids, start=1):
                        if ev.is_set():
                            break
                        clip = self.db.get_clip(cid)
                        if not clip:
                            continue
                        with self._lock:
                            st = self._batch_rerender_jobs.get(project_id)
                            if st:
                                st["status"] = "running"
                                st["stage"] = f"Перерендер клипа {idx} из {total}…"
                                st["progress"] = round((idx - 1) / max(1, total), 4)
                        try:
                            clip_src, clip_offset = self._resolve_clip_source_video(
                                proj,
                                clip,
                                sysinfo,
                                cancel_event=ev,
                                status_cb=lambda m: _set_stage(m, status="restoring"),
                            )
                            proj = self.db.get_project(project_id) or proj
                            self._rerender_single_clip_atomic(
                                proj,
                                clip,
                                clip_src,
                                sysinfo,
                                config_overrides=overrides,
                                cancel_event=ev,
                                renderer=renderer,
                                section_offset_sec=clip_offset,
                            )
                            done += 1
                        except CancelledError:
                            break
                        except Exception as exc:
                            errors += 1
                            log.exception("Ошибка пакетного перерендера клипа %s (%s)", cid, project_id)
                            self._append_log(project_id, f"Клип {idx}/{total} — ошибка: {exc}")
                        with self._lock:
                            st = self._batch_rerender_jobs.get(project_id)
                            if st:
                                st["done"] = done
                                st["errors"] = errors
                                st["progress"] = round(idx / max(1, total), 4)
            except CancelledError:
                pass

            with self._lock:
                st = self._batch_rerender_jobs.get(project_id)
                if st:
                    if ev.is_set():
                        st["status"] = "cancelled"
                        st["stage"] = f"Отменено (обновлено: {done} из {total})"
                    elif errors > 0 and done == 0:
                        st["status"] = "error"
                        st["stage"] = f"Ошибка: 0 из {total} (ошибок: {errors})"
                    else:
                        st["status"] = "done"
                        st["progress"] = 1.0
                        st["stage"] = (
                            f"Готово: {done} из {total}, ошибок: {errors}"
                            if errors
                            else f"Готово: {done} из {total}"
                        )
        except Exception as exc:
            log.exception("Сбой пакетного перерендера проекта %s", project_id)
            with self._lock:
                st = self._batch_rerender_jobs.get(project_id)
                if st:
                    st["status"] = "cancelled" if ev.is_set() else "error"
                    st["error_text"] = sanitize_diagnostic_text(str(exc))[:400]
                    st["stage"] = f"Ошибка перерендера: {st['error_text'][:180]}"
        finally:
            with self._lock:
                if self._batch_rerender_cancels.get(project_id) is ev:
                    self._batch_rerender_renderers.pop(project_id, None)
                    self._batch_rerender_cancels.pop(project_id, None)
