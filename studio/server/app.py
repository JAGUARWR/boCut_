"""FastAPI-сервер boCut Studio: REST API, медиа-стриминг и статика фронтенда."""
from __future__ import annotations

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
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import ai, downloader, hardware, paths, publisher, webcam_detect
from core.transcriber import KARAOKE_ACCENTS, SUBTITLE_FONTS
from studio.server.config_bridge import (
    banners_dir,
    default_studio_config,
    get_masked_settings,
    save_settings_payload,
)
from studio.server.db import StudioDB
from studio.server.jobs import JobManager
from utils.system_check import CREATE_NO_WINDOW, PROJECT_ROOT, SystemCheckError, check_system

log = logging.getLogger("studio.app")
WEB_DIST_DIR = PROJECT_ROOT / "studio" / "web" / "dist"


class ProjectCreateReq(BaseModel):
    title: str | None = None
    source: str
    config: dict[str, Any] = Field(default_factory=dict)


class ClipRerenderReq(BaseModel):
    overrides: dict[str, Any] = Field(default_factory=dict)


class ClipPublishReq(BaseModel):
    platforms: list[str] = Field(default_factory=lambda: ["instagram", "youtube"])
    title: str = ""
    caption: str = ""
    schedule_at: str | None = None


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

        ytdlp_ver = ""
        try:
            import yt_dlp
            ytdlp_ver = yt_dlp.version.__version__
        except Exception:
            pass

        bot_proc = app.state.bot_proc
        bot_running = bool(bot_proc is not None and bot_proc.poll() is None)
        ai_cfg = ai.load_config()

        return {
            "ok": True,
            "ffmpeg_ok": sysinfo is not None,
            "ffmpeg_path": sysinfo.ffmpeg if sysinfo else "",
            "ffmpeg_error": ffmpeg_err,
            "nvenc": bool(sysinfo and sysinfo.nvenc),
            "encoder": active_encoder,
            "encoder_badge": encoder_badge,
            "hardware": hw_dict,
            "js_runtime": js_runtime,
            "ytdlp_version": ytdlp_ver,
            "zernio_ok": bool(zernio),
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
    @app.post("/api/clips/{clip_id}/rerender")
    def rerender_clip(clip_id: str, req: ClipRerenderReq) -> dict:
        try:
            clip = manager.rerender_clip_async(clip_id, overrides=req.overrides)
        except KeyError:
            raise HTTPException(status_code=404, detail="Клип не найден")
        return {"clip": clip}

    @app.get("/api/publish/accounts")
    def list_publish_accounts(refresh: bool = False) -> dict:
        try:
            raw = publisher.list_accounts(force_refresh=refresh)
            accounts = [
                {
                    "id": str(a.get("_id") or a.get("id") or ""),
                    "platform": str(a.get("platform") or ""),
                    "username": str(a.get("username") or ""),
                    "display_name": str(a.get("displayName") or a.get("username") or ""),
                }
                for a in raw
                if a.get("isActive", True)
            ]
            platforms = sorted({a["platform"] for a in accounts if a["platform"]})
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
        platforms = [p.strip().lower() for p in req.platforms if p and p.strip()]
        if not platforms:
            raise HTTPException(status_code=400, detail="Выберите хотя бы одну платформу для публикации")
        try:
            ids_map = publisher.account_ids_for(platforms)
            ids = [i for p in platforms for i in ids_map.get(p, [])]
            if not ids:
                raise HTTPException(status_code=400, detail="Нет подключённых аккаунтов Zernio для выбранных платформ")
            title = req.title.strip() or str(clip.get("title") or "")
            caption = req.caption.strip() or title or "#shorts #reels"
            res = publisher.publish_clip(mp4, ids, caption, schedule_at=sched_dt, title=title)
            post_id = str(res.get("_id") or res.get("id") or "")
            sched_iso = sched_dt.astimezone(timezone.utc).isoformat(timespec="seconds") if sched_dt else None
            history = list(clip.get("published") or [])
            history.append({
                "platforms": platforms,
                "scheduled_at": sched_iso,
                "post_id": post_id,
                "title": title,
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
            raise HTTPException(status_code=400, detail=str(exc))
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
            raise HTTPException(status_code=400, detail=str(exc))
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

    @app.post("/api/ytdlp/update")
    def update_ytdlp() -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW, timeout=180,
        )
        if proc.returncode != 0:
            raise HTTPException(status_code=500, detail=(proc.stderr or proc.stdout)[-400:])
        ver_proc = subprocess.run(
            [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
            capture_output=True, text=True, encoding="utf-8",
            creationflags=CREATE_NO_WINDOW, timeout=15,
        )
        return {"ok": True, "version": (ver_proc.stdout or "").strip()}

    @app.post("/api/bot/start")
    def start_bot() -> dict:
        proc = app.state.bot_proc
        if proc is not None and proc.poll() is None:
            return {"running": True, "pid": proc.pid}
        token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
        users = (os.environ.get("TG_ALLOWED_USER_IDS") or "").strip()
        if not token or not users:
            raise HTTPException(status_code=400, detail="Заполните TG_BOT_TOKEN и TG_ALLOWED_USER_IDS в Настройках")
        proc = subprocess.Popen(
            [sys.executable, "-m", "bot.main"],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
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
