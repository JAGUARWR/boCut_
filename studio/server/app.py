"""FastAPI-сервер boCut Studio: REST API, медиа-стриминг и статика фронтенда."""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import ai, downloader, hardware, paths, publisher, runtime, splitter, webcam_detect, youtube_auth
from core.transcriber import KARAOKE_ACCENTS, SUBTITLE_FONTS
from studio.server import scheduler
from studio.server.config_bridge import (
    banners_dir,
    default_studio_config,
    get_masked_settings,
    save_settings_payload,
)
from studio.server.db import StudioDB
from studio.server.jobs import JobManager
from utils.system_check import CREATE_NO_WINDOW, PROJECT_ROOT, SystemCheckError, check_system, run_hidden

log = logging.getLogger("studio.app")
WEB_DIST_DIR = runtime.web_dist_dir()


class ProjectCreateReq(BaseModel):
    title: str | None = None
    source: str
    config: dict[str, Any] = Field(default_factory=dict)


class ClipRerenderReq(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    words: list[dict[str, Any]] | None = None


class ClipPatchReq(BaseModel):
    title: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    words: list[dict[str, Any]] | None = None
    overrides: dict[str, Any] | None = None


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


class WebcamDetectReq(BaseModel):
    source: str
    base_time: float | None = None
    project_id: str | None = None


class PresetSaveReq(BaseModel):
    name: str
    config: dict[str, Any]


def create_app(
    db: StudioDB | None = None,
    job_manager: JobManager | None = None,
    web_dist: Path | None = None,
) -> FastAPI:
    paths.configure()
    studio_db = db or StudioDB()
    manager = job_manager or JobManager(studio_db)
    dist_dir = web_dist if web_dist is not None else WEB_DIST_DIR

    app = FastAPI(title="boCut Studio API", version="1.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.db = studio_db
    app.state.jobs = manager
    app.state.bot_proc = None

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
        ai_cfg = ai.load_config()
        yt_auth = youtube_auth.youtube_auth_status()
        needs_onboarding = (
            not (os.environ.get("STORAGE_ROOT") or "").strip()
            and (os.environ.get("ONBOARDING_DONE") or "").strip() != "1"
        )

        return {
            "ok": True,
            "app_version": runtime.APP_VERSION,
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
            "js_runtime": js_runtime,
            "ytdlp_version": ytdlp_ver,
            "zernio_ok": zernio_ok,
            "zernio_key_set": bool(publisher.get_api_key()),
            "zernio_path": zernio or "",
            "ai_ready": ai.has_key(ai_cfg),
            "bot_running": bot_running,
            "storage_root": str(paths.STORAGE_ROOT),
            "output_dir": str(paths.OUTPUT_DIR),
            "free_storage_gb": free_storage_gb,
            "free_system_gb": free_system_gb,
        }

    # ------------------------------------------------------------- projects
    @app.get("/api/projects")
    def list_projects() -> dict:
        return {"projects": studio_db.list_projects()}

    @app.post("/api/projects")
    def create_project(req: ProjectCreateReq) -> dict:
        src = req.source.strip()
        if not src:
            raise HTTPException(status_code=400, detail="Укажите ссылку или путь к видеофайлу")
        is_url = src.lower().startswith(("http://", "https://"))
        if not is_url and not Path(src).is_file():
            raise HTTPException(status_code=400, detail=f"Файл не найден: {src}")
        problems = paths.check_free_space()
        if problems:
            raise HTTPException(status_code=400, detail="; ".join(problems))

        cfg = dict(default_studio_config())
        cfg.update(req.config or {})
        title = (req.title or "").strip() or (src if is_url else Path(src).stem)
        source_mode = str(cfg.get("source_mode") or "video")
        project = studio_db.create_project(title=title[:120], source_url_or_path=src, source_mode=source_mode, config=cfg)
        manager.enqueue_project(project["id"])
        return {"project": project, "clips": []}

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> dict:
        proj = studio_db.get_project(project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Проект не найден")
        raw_logs = manager.get_logs(project_id) if hasattr(manager, "get_logs") else []
        logs = raw_logs if isinstance(raw_logs, list) else []
        return {"project": proj, "clips": studio_db.list_clips(project_id), "logs": logs}

    @app.post("/api/projects/{project_id}/cancel")
    def cancel_project(project_id: str) -> dict:
        if not studio_db.get_project(project_id):
            raise HTTPException(status_code=404, detail="Проект не найден")
        cancelled = manager.cancel_project(project_id)
        return {"cancelled": cancelled, "project": studio_db.get_project(project_id)}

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
        src_dur: float | None = None
        if src_media is not None:
            try:
                sysinfo = check_system()
                src_dur = float(splitter.probe_duration(sysinfo.ffprobe, src_media))
            except Exception:
                src_dur = None

        min_limit = frag_offset
        max_limit = (frag_offset + src_dur) if src_dur is not None else (end_sec + 10.0)
        min_start = round(max(min_limit, start_sec - 10.0), 3)
        max_end = round(min(max_limit, end_sec + 10.0), 3)
        if max_end <= min_start:
            max_end = round(min_start + max(1.0, end_sec - start_sec), 3)
        return src_media, frag_offset, min_start, max_end, max_limit

    def _merged_editor_words(clip: dict, project_id: str, min_start: float, max_end: float) -> list[dict]:
        existing = [dict(w) for w in (clip.get("words") or []) if str(w.get("word") or "").strip()]
        transcript = studio_db.get_project_transcript(project_id)
        if not transcript:
            return existing
        if not existing:
            return [
                {"word": w["word"], "start": float(w["start"]), "end": float(w["end"])}
                for w in transcript
                if float(w["end"]) > min_start and float(w["start"]) < max_end
            ]
        first_t = min(float(w["start"]) for w in existing)
        last_t = max(float(w["end"]) for w in existing)
        prefix = [
            {"word": w["word"], "start": float(w["start"]), "end": float(w["end"])}
            for w in transcript
            if float(w["end"]) > min_start and float(w["start"]) < first_t - 0.02
        ]
        suffix = [
            {"word": w["word"], "start": float(w["start"]), "end": float(w["end"])}
            for w in transcript
            if float(w["start"]) < max_end and float(w["end"]) > last_t + 0.02
        ]
        return prefix + existing + suffix

    def _sanitize_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for w in words:
            text = str(w.get("word") or "").strip()
            if not text:
                continue
            s = max(0.0, float(w.get("start", 0.0)))
            e = max(s + 0.02, float(w.get("end", s + 0.2)))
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
        start_sec: float | None = None,
        end_sec: float | None = None,
        words: list[dict[str, Any]] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> dict:
        proj = studio_db.get_project(clip["project_id"])
        _src_media, frag_offset, _min_s, _max_e, max_limit = _clip_editor_context(clip, proj)
        cur_start = float(clip["start_sec"])
        cur_end = float(clip["end_sec"])
        new_start = float(start_sec) if start_sec is not None else cur_start
        new_end = float(end_sec) if end_sec is not None else cur_end

        if new_start < frag_offset:
            new_start = frag_offset
        if new_end > max_limit:
            new_end = max_limit
        if new_end - new_start < 1.0:
            raise HTTPException(status_code=400, detail="Длительность клипа должна быть не меньше 1 секунды")

        fields: dict[str, Any] = {
            "start_sec": round(new_start, 3),
            "end_sec": round(new_end, 3),
            "duration_sec": round(new_end - new_start, 3),
            "rel_start_sec": round(new_start - frag_offset, 3),
            "rel_end_sec": round(new_end - frag_offset, 3),
        }
        if title is not None:
            fields["title"] = title.strip()[:140]
        if words is not None:
            fields["words"] = _sanitize_words(words)
        if overrides is not None:
            merged_ov = dict(clip.get("overrides") or {})
            merged_ov.update(overrides)
            fields["overrides"] = merged_ov

        updated = studio_db.update_clip(clip["id"], **fields)
        if not updated:
            raise HTTPException(status_code=404, detail="Клип не найден")
        return updated

    @app.get("/api/clips/{clip_id}/editor")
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
        return {
            "clip": clip,
            "start_sec": float(clip["start_sec"]),
            "end_sec": float(clip["end_sec"]),
            "min_start": min_start,
            "max_end": max_end,
            "frag_offset": round(frag_offset, 3),
            "words": words,
            "overrides": clip.get("overrides") or {},
            "video_url": video_url,
            "source_video_url": source_video_url,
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
        digest = hashlib.sha1(f"{src_media}|{rel_min:.2f}|{span:.2f}".encode("utf-8")).hexdigest()[:12]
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
        updated = _apply_clip_patch(
            clip,
            title=req.title,
            start_sec=req.start_sec,
            end_sec=req.end_sec,
            words=req.words,
            overrides=req.overrides,
        )
        return {"clip": updated}

    @app.post("/api/clips/{clip_id}/rerender")
    def rerender_clip(clip_id: str, req: ClipRerenderReq) -> dict:
        clip = studio_db.get_clip(clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Клип не найден")
        if any(v is not None for v in (req.title, req.start_sec, req.end_sec, req.words)):
            _apply_clip_patch(
                clip,
                title=req.title,
                start_sec=req.start_sec,
                end_sec=req.end_sec,
                words=req.words,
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
            sched_iso = sched_dt.astimezone(timezone.utc).isoformat(timespec="seconds") if sched_dt else None
            history = list(clip.get("published") or [])
            history.append({
                "platforms": ["instagram"],
                "account_id": ids[0],
                "scheduled_at": sched_iso,
                "post_id": post_id,
                "status": "scheduled" if sched_iso else "published",
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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

    @app.get("/api/media/filmstrip/{folder}/{filename}")
    def media_filmstrip(folder: str, filename: str):
        safe_folder = Path(folder).name
        safe_file = Path(filename).name
        p = paths.TEMP_DIR / "studio_filmstrips" / safe_folder / safe_file
        if not p.is_file():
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

    @app.get("/api/media/banner/{filename}")
    def media_banner(filename: str):
        safe = Path(filename).name
        p = banners_dir() / safe
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Баннер не найден")
        return FileResponse(p)

    @app.get("/api/media/preview/{filename}")
    def media_preview(filename: str):
        safe = Path(filename).name
        p = paths.TEMP_DIR / "studio_previews" / safe
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Превью не найдено")
        return FileResponse(p, media_type="video/mp4")

    @app.get("/api/media/probe/{filename}")
    def media_probe(filename: str):
        safe = Path(filename).name
        p = paths.TEMP_DIR / "studio_probes" / safe
        if not p.is_file():
            raise HTTPException(status_code=404, detail="Стоп-кадр не найден")
        return FileResponse(p, media_type="image/png")

    # --------------------------------------------------------------- assets
    @app.get("/api/assets")
    def list_assets() -> dict:
        bdir = banners_dir()
        banners: list[dict] = []
        if bdir.is_dir():
            for p in sorted(bdir.iterdir()):
                if p.is_file() and p.suffix.lower() in (".png", ".gif", ".webm", ".mp4", ".mov"):
                    banners.append({
                        "name": p.name,
                        "ext": p.suffix.lower().lstrip("."),
                        "url": f"/api/media/banner/{p.name}",
                    })
        return {
            "banners": banners,
            "fonts": list(SUBTITLE_FONTS),
            "accents": [{"name": k, "hex": f"#{v}"} for k, v in KARAOKE_ACCENTS.items()],
            "default_config": default_studio_config(),
        }

    # -------------------------------------------------------------- presets
    @app.get("/api/presets")
    def get_presets() -> dict:
        return {"presets": studio_db.list_presets()}

    @app.put("/api/presets")
    def put_preset(req: PresetSaveReq) -> dict:
        try:
            preset = studio_db.save_preset(req.name, req.config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"preset": preset, "presets": studio_db.list_presets()}

    @app.delete("/api/presets/{preset_id}")
    def remove_preset(preset_id: str) -> dict:
        if not studio_db.delete_preset(preset_id):
            raise HTTPException(status_code=404, detail="Пресет не найден")
        return {"deleted": True}

    # ------------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings() -> dict:
        return {"settings": get_masked_settings()}

    @app.put("/api/settings")
    def put_settings(payload: dict[str, Any]) -> dict:
        return {"settings": save_settings_payload(payload)}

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

    @app.post("/api/ytdlp/update")
    def update_ytdlp() -> dict:
        try:
            ver = downloader.update_ytdlp_binary()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)[-400:])
        return {"ok": True, "version": ver}

    @app.post("/api/youtube/login")
    def youtube_login() -> dict:
        from studio import desktop as desktop_mod

        res = desktop_mod.launch_youtube_login_process()
        if not res.get("logged_in"):
            detail = res.get("error") or "Вход в YouTube не завершён — авторизуйтесь в открытом окне перед закрытием."
            raise HTTPException(status_code=400, detail=detail)
        return {
            "ok": True,
            "logged_in": True,
            "cookies_count": int(res.get("cookies_count") or 0),
        }

    @app.post("/api/youtube/logout")
    def youtube_logout() -> dict:
        youtube_auth.logout_youtube()
        return {"ok": True, "youtube_auth_ok": False}

    @app.post("/api/bot/start")
    def start_bot() -> dict:
        proc = app.state.bot_proc
        if proc is not None and proc.poll() is None:
            return {"running": True, "pid": proc.pid}
        token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
        users = (os.environ.get("TG_ALLOWED_USER_IDS") or "").strip()
        if not token or not users:
            raise HTTPException(status_code=400, detail="Заполните TG_BOT_TOKEN и TG_ALLOWED_USER_IDS в Настройках")
        if runtime.is_frozen():
            cmd = [sys.executable, "--run-bot"]
            cwd = str(runtime.user_data_dir())
        else:
            cmd = [sys.executable, "-m", "bot.main"]
            cwd = str(PROJECT_ROOT)
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **runtime.subprocess_hidden_kwargs(),
        )
        app.state.bot_proc = proc
        return {"running": True, "pid": proc.pid}

    @app.post("/api/bot/stop")
    def stop_bot() -> dict:
        proc = app.state.bot_proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        app.state.bot_proc = None
        return {"running": False}

    # ------------------------------------------------------- static frontend
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="studio-assets")

        @app.get("/{full_path:path}")
        def spa_fallback(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = dist_dir / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html")

    return app
