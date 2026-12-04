"""Фоновый менеджер задач boCut Studio: 1 тяжёлый проект + лёгкий пул перерендера."""
from __future__ import annotations

import logging
import queue
import secrets
import shutil
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import ai, banner_timing, paths, processor, publisher, splitter, transcriber, webcam_detect
from core.downloader import DownloadCancelled
from core.pipeline import JobConfig, run_job
from core.processor import CancelledError, Renderer, SplitSettings, render_clips, split_heights
from studio.server.config_bridge import build_job_config, merge_studio_config
from studio.server.db import StudioDB
from utils.system_check import PROJECT_ROOT, check_system, run_hidden

log = logging.getLogger("studio.jobs")


def _make_thumb(ffmpeg: str, mp4_path: Path, thumb_path: Path, duration: float) -> str:
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    ts = min(1.5, max(0.2, duration * 0.25))
    proc = run_hidden(
        [
            ffmpeg, "-y", "-v", "error", "-ss", f"{ts:.2f}",
            "-i", str(mp4_path), "-frames:v", "1", "-vf", "scale=360:-2",
            str(thumb_path),
        ],
        capture_output=True, text=True, timeout=30,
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
) -> tuple[Path | None, Path | None]:
    """Собирает ASS-файл для одного клипа из сохранённых words_json без повторного Whisper."""
    hook_cfg = (
        {
            "enabled": True,
            "text": job_cfg.hook_text,
            "size": job_cfg.hook_size,
            "color": job_cfg.hook_color,
            "y": job_cfg.hook_y,
        }
        if job_cfg.hook_enabled and job_cfg.hook_text.strip()
        else None
    )

    if job_cfg.sub_margin_v is not None:
        margin_v = int(job_cfg.sub_margin_v)
    else:
        margin_v = 400
        if job_cfg.split is not None and not job_cfg.split.cam_top:
            _, h_scr = split_heights(job_cfg.split.cam_pct)
            margin_v = 1920 - h_scr + 30

    fonts_dir: Path | None = None
    font = job_cfg.sub_font or ("Montserrat ExtraBold" if job_cfg.sub_style == "Караоке" else "Arial")
    if font == "Montserrat ExtraBold":
        fonts_dir = PROJECT_ROOT / "assets" / "fonts"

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

    duration = max(0.2, clip_end - clip_start)
    if job_cfg.subs_enabled and words:
        if job_cfg.sub_style == "Караоке":
            cues = transcriber.build_karaoke_cues(words, clip_start, clip_end)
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
            )
        else:
            events = transcriber.phrases_to_events(transcriber.group_words(words))
            transcriber.write_ass_events(
                events,
                clip_start,
                clip_end,
                ass_path,
                margin_v=margin_v,
                font_name=font,
                font_size=int(job_cfg.sub_size or 72),
                hook=hook_cfg,
            )
        return ass_path, fonts_dir

    if hook_cfg is not None:
        transcriber.write_ass_hook(duration, ass_path, hook=hook_cfg, font_name=font)
        return ass_path, fonts_dir

    return None, None


def _maybe_autodetect_split(
    job_cfg: JobConfig,
    src_media: Path,
    ffmpeg: str,
) -> tuple[float, float, float, float] | None:
    """Если включён split без зафиксированной вебки — пробует найти её локально до рендера."""
    if not (job_cfg.crop_mode == "split" and job_cfg.split is not None and job_cfg.auto_detect_webcam):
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
        )
        return reg
    except Exception as exc:
        log.warning("Не удалось автоопределить вебку для %s: %s", src_media.name, exc)
        return None


class JobManager:
    """Управляет очередью проектов и быстрым пулом перерендера/превью."""

    def __init__(self, db: StudioDB) -> None:
        self.db = db
        self._project_queue: queue.Queue[str] = queue.Queue()
        self._light_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="studio-light")
        self._lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._renderers: dict[str, Renderer] = {}
        self._logs: dict[str, deque[str]] = {}
        self._batch_jobs: dict[str, dict[str, Any]] = {}
        self._batch_cancels: dict[str, threading.Event] = {}
        self._worker = threading.Thread(target=self._worker_loop, daemon=True, name="studio-proj")
        self._worker.start()

    def _append_log(self, project_id: str, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {message}"
        with self._lock:
            buf = self._logs.setdefault(project_id, deque(maxlen=150))
            buf.append(line)

    def get_logs(self, project_id: str) -> list[str]:
        with self._lock:
            buf = self._logs.get(project_id)
            return list(buf) if buf else []

    def enqueue_project(self, project_id: str) -> None:
        ev = threading.Event()
        with self._lock:
            self._cancel_events[project_id] = ev
        self._project_queue.put(project_id)

    def cancel_project(self, project_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(project_id)
            renderer = self._renderers.get(project_id)
        if ev is not None:
            ev.set()
        if renderer is not None:
            renderer.cancel()
        proj = self.db.get_project(project_id)
        if proj and proj["status"] in ("queued", "running"):
            self.db.update_project(project_id, status="cancelled", stage="Отменено")
            return True
        return False

    def _worker_loop(self) -> None:
        while True:
            project_id = self._project_queue.get()
            try:
                self._run_project(project_id)
            except Exception:
                log.exception("Сбой в очереди проектов (%s)", project_id)
            finally:
                self._project_queue.task_done()

    def _run_project(self, project_id: str) -> None:
        proj = self.db.get_project(project_id)
        if not proj or proj["status"] == "cancelled":
            return

        with self._lock:
            cancel_event = self._cancel_events.setdefault(project_id, threading.Event())
            renderer = Renderer()
            self._renderers[project_id] = renderer

        if cancel_event.is_set():
            self.db.update_project(project_id, status="cancelled", stage="Отменено")
            return

        try:
            sysinfo = check_system()
            out_dir = paths.OUTPUT_DIR / "studio_projects" / project_id
            out_dir.mkdir(parents=True, exist_ok=True)
            job_cfg = build_job_config(
                proj["source_url_or_path"],
                proj["config"],
                sysinfo,
                out_dir,
            )
            self._append_log(project_id, "Запуск задачи нарезки…")
            self.db.update_project(project_id, status="running", stage="Запуск…", progress=0.05)

            last_db_ts = 0.0
            last_db_frac = 0.05
            last_db_prefix = ""

            def on_progress(stage: str, fraction: float | None) -> None:
                nonlocal last_db_ts, last_db_frac, last_db_prefix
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

            def on_plan_ready(video_path: Path, metas: list[dict], words: list, segments: list, clip_sources: list[Path] | None) -> None:
                full_transcript = [
                    {"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                    for w in words
                ]
                self.db.update_project(
                    project_id,
                    source_media_path=str(video_path),
                    transcript=full_transcript,
                )
                items: list[dict] = []
                for i, meta in enumerate(metas):
                    s_orig = float(meta["start"])
                    e_orig = float(meta["end"])
                    # Храним слова с запасом ±10 с для последующего расширения границ в редакторе
                    clip_words = [
                        {"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                        for w in words
                        if w.start < e_orig + 10.0 and w.end > s_orig - 10.0
                    ]
                    seg = segments[i]
                    src_media = str(clip_sources[i]) if clip_sources else str(video_path)
                    items.append({
                        "index_num": i,
                        "title": meta.get("title") or f"Клип #{i + 1}",
                        "start_sec": s_orig,
                        "end_sec": e_orig,
                        "duration_sec": float(meta.get("duration") or (e_orig - s_orig)),
                        "virality_score": meta.get("score"),
                        "tags": [],
                        "words": clip_words,
                        "overrides": {},
                        "source_media_path": src_media,
                        "rel_start_sec": float(seg.start),
                        "rel_end_sec": float(seg.end),
                        "status": "rendering",
                        "banner_window": meta.get("banner_window"),
                    })
                self.db.replace_project_clips(project_id, items)

            def on_clip_done(meta: dict, mp4_path: Path) -> None:
                idx = int(meta["index"])
                clip = self.db.get_clip_by_index(project_id, idx)
                if not clip:
                    return
                thumb_path = out_dir / "thumbs" / f"clip_{idx + 1:03d}.png"
                thumb = _make_thumb(sysinfo.ffmpeg, mp4_path, thumb_path, float(meta.get("duration") or 10.0))
                self.db.update_clip(
                    clip["id"],
                    status="ready",
                    mp4_path=str(mp4_path),
                    thumb_path=thumb,
                    error_text="",
                )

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

            run_job(
                job_cfg,
                on_progress=on_progress,
                on_clip_done=on_clip_done,
                cancel_event=cancel_event,
                log=_on_log,
                renderer=renderer,
                on_plan_ready=on_plan_ready,
                on_webcam_detected=on_webcam_detected,
            )
            self._append_log(project_id, "Готово!")
            self.db.update_project(project_id, status="ready", stage="Готово", progress=1.0)
        except (CancelledError, DownloadCancelled):
            self._append_log(project_id, "Задача отменена.")
            self.db.update_project(project_id, status="cancelled", stage="Отменено")
        except Exception as exc:
            from core import downloader as _dl

            log.exception("Ошибка нарезки проекта %s", project_id)
            self._append_log(project_id, f"Ошибка: {exc}")
            err_msg = str(exc)[:600]
            if isinstance(exc, _dl.YouTubeBotCheckError) or getattr(exc, "code", "") == "youtube_auth_required":
                err_msg = f"[youtube_auth_required] {err_msg}"
            self.db.update_project(project_id, status="error", stage="Ошибка", error_text=err_msg)
        finally:
            with self._lock:
                self._renderers.pop(project_id, None)
                self._cancel_events.pop(project_id, None)

    def rerender_clip_async(self, clip_id: str, overrides: dict | None = None) -> dict:
        clip = self.db.get_clip(clip_id)
        if not clip:
            raise KeyError("Клип не найден")
        merged_overrides = dict(clip.get("overrides") or {})
        if overrides:
            merged_overrides.update(overrides)
        updated = self.db.update_clip(clip_id, status="rendering", overrides=merged_overrides, error_text="")
        self._light_pool.submit(self._do_rerender_clip, clip_id)
        return updated

    def _do_rerender_clip(self, clip_id: str) -> None:
        clip = self.db.get_clip(clip_id)
        if not clip:
            return
        proj = self.db.get_project(clip["project_id"])
        if not proj:
            return
        try:
            sysinfo = check_system()
            src_media = Path(clip["source_media_path"] or proj["source_media_path"] or proj["source_url_or_path"])
            if not src_media.is_file():
                raise FileNotFoundError(f"Исходник для перерендера не найден: {src_media}")

            job_cfg = build_job_config(
                str(src_media),
                proj["config"],
                sysinfo,
                paths.OUTPUT_DIR / "studio_projects" / proj["id"],
                overrides=clip.get("overrides") or {},
            )
            found_reg = _maybe_autodetect_split(job_cfg, src_media, sysinfo.ffmpeg)
            if found_reg is not None:
                cur_ov = dict(clip.get("overrides") or {})
                cur_ov["webcam_region"] = list(found_reg)
                cur_ov["webcam_locked"] = True
                self.db.update_clip(clip_id, overrides=cur_ov)
            rel_start = float(clip["rel_start_sec"])
            rel_end = float(clip["rel_end_sec"])
            clip_start_orig = float(clip["start_sec"])
            clip_end_orig = float(clip["end_sec"])
            time_offset = rel_start - clip_start_orig
            clip_dur = max(0.2, rel_end - rel_start)
            censor_intervals = [
                (
                    max(0.0, float(w["start"]) - clip_start_orig),
                    min(clip_dur, float(w["end"]) - clip_start_orig),
                )
                for w in (clip.get("words") or [])
                if w.get("censored")
                and float(w["end"]) > clip_start_orig
                and float(w["start"]) < clip_end_orig
            ]

            work_dir = paths.TEMP_DIR / "studio_rerender" / f"{clip_id}_{secrets.token_hex(3)}"
            work_dir.mkdir(parents=True, exist_ok=True)
            try:
                ass_path, fonts_dir = _build_clip_ass(
                    clip.get("words") or [],
                    rel_start,
                    rel_end,
                    work_dir / "sub.ass",
                    job_cfg,
                    time_offset=time_offset,
                )
                timed_plans = None
                if job_cfg.banner is not None and job_cfg.banner_mode == "timed":
                    dur, _ = processor.probe_banner_media(sysinfo.ffprobe, job_cfg.banner.path)
                    local_words = [
                        (float(w["start"]) - clip_start_orig, float(w["end"]) - clip_start_orig)
                        for w in (clip.get("words") or [])
                        if not w.get("hidden")
                        and float(w["end"]) > clip_start_orig
                        and float(w["start"]) < clip_end_orig
                    ]
                    win, _ = banner_timing.compute_timed_banner_window(clip_dur, dur, local_words)
                    timed_plans = [win]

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
                    workers=job_cfg.render_workers,
                    ffmpeg_threads=job_cfg.ffmpeg_threads,
                    ffmpeg_preset=job_cfg.ffmpeg_preset,
                    below_normal=job_cfg.below_normal,
                    censor_intervals_list=[censor_intervals] if censor_intervals else None,
                )
                out_dir = paths.OUTPUT_DIR / "studio_projects" / proj["id"]
                out_dir.mkdir(parents=True, exist_ok=True)
                target = out_dir / f"clip_{int(clip['index_num']) + 1:03d}_v{int(time.time())}.mp4"
                shutil.move(str(rendered[0]), str(target))
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

            thumb_path = out_dir / "thumbs" / f"clip_{int(clip['index_num']) + 1:03d}.png"
            thumb = _make_thumb(sysinfo.ffmpeg, target, thumb_path, rel_end - rel_start)
            self.db.update_clip(
                clip_id,
                status="ready",
                mp4_path=str(target),
                thumb_path=thumb or clip.get("thumb_path", ""),
                error_text="",
            )
        except Exception as exc:
            log.exception("Ошибка перерендера клипа %s", clip_id)
            self.db.update_clip(clip_id, status="error", error_text=str(exc)[:500])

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
            if not src_media.is_file():
                raise FileNotFoundError("Исходник клипа не найден на диске")
            rel_start = float(clip["rel_start_sec"])
            rel_end = min(float(clip["rel_end_sec"]), rel_start + 5.0)
            time_offset = rel_start - float(clip["start_sec"])
            words_data = clip.get("words") or []
        else:
            raw_src = (source or "").strip()
            if not raw_src:
                raise ValueError("Укажите локальный файл или выберите готовый клип для тест-рендера")
            src_media = Path(raw_src)
            if not src_media.is_file():
                raise ValueError("Тест-рендер без готового клипа поддерживается для локального видеофайла")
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
                workers=job_cfg.render_workers,
                ffmpeg_threads=job_cfg.ffmpeg_threads,
                ffmpeg_preset=job_cfg.ffmpeg_preset,
                below_normal=job_cfg.below_normal,
                censor_intervals_list=[preview_cens] if preview_cens else None,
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
                    sched_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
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
                    "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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
                    "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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
