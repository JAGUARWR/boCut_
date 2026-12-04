"""Мост между JSON-конфигом Studio WYSIWYG, core.pipeline.JobConfig и .env."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core import ai, hardware, paths, runtime
from core.pipeline import JobConfig
from core.processor import BannerSettings, SplitSettings
from utils import env_file


def default_studio_config() -> dict:
    return {
        "source_mode": "video",             # video | stream_vod
        "mode": "local",                    # local | ai | duration | loudness | timecodes
        "clip_len": 45.0,
        "timecodes": "00:01:10-00:01:55\n00:03:00-00:03:45",
        "ai_count": 5,
        "hybrid": True,
        "crop_mode": "blur",                # center | blur | auto | split
        "cam_top": True,
        "cam_pct": 35,
        "webcam_region": [0.69, 0.66, 0.30, 0.33],
        "webcam_locked": False,
        "separator": False,
        "sep_color": "white",
        "sub_style": "Караоке",             # Караоке | Фразы | Выкл
        "sub_model": "small",
        "sub_lang": None,                   # None | ru | en
        "sub_font": "Montserrat ExtraBold",
        "sub_size": 96,
        "sub_accent": "Жёлтый",
        "sub_caps": True,
        "sub_margin_v": 400,                # отступ снизу в 1080x1920 (posY = 1920 - margin_v)
        "ai_subs_mode": "Выкл",
        "glossary": "",
        "banner_file": "",
        "banner_mode": "loop",              # loop | timed
        "banner_y": 320,                    # центр баннера в 1080x1920 (0..1920)
        "banner_scale": 60,
        "banner_key_mode": "off",           # off | green | black
        "banner_duck": 0.20,
        "hook_enabled": False,
        "hook_text": "",
        "hook_size": 64,
        "hook_color": "#FFFFFF",
        "hook_y": 220,
    }


def merge_studio_config(base: dict | None, overrides: dict | None = None) -> dict:
    cfg = default_studio_config()
    if base:
        for k, v in base.items():
            if v is not None:
                cfg[k] = v
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                cfg[k] = v
    return cfg


def banners_dir() -> Path:
    return runtime.banners_dir()


def resolve_banner_path(banner_file: str) -> Path | None:
    name = (banner_file or "").strip()
    if not name:
        return None
    p = Path(name)
    if p.is_file():
        return p
    candidate = banners_dir() / name
    if candidate.is_file():
        return candidate
    return None


def build_banner_settings(cfg: dict) -> BannerSettings | None:
    bpath = resolve_banner_path(str(cfg.get("banner_file") or ""))
    if bpath is None:
        return None
    banner_y = int(round(float(cfg.get("banner_y", 320))))
    banner_y = max(40, min(1880, banner_y))
    # В core.processor position="center" -> y = (H-h)/2 + offset_y, т.е. центр баннера ровно на 960 + offset_y.
    offset_y = banner_y - 960
    return BannerSettings(
        path=str(bpath),
        position="center",
        offset_y=offset_y,
        scale_pct=max(10, min(100, int(cfg.get("banner_scale", 60)))),
        key_mode=str(cfg.get("banner_key_mode") or "off"),
    )


def build_split_settings(cfg: dict) -> SplitSettings | None:
    if cfg.get("crop_mode") != "split":
        return None
    reg = cfg.get("webcam_region") or [0.69, 0.66, 0.30, 0.33]
    if len(reg) != 4:
        reg = [0.69, 0.66, 0.30, 0.33]
    return SplitSettings(
        region=tuple(float(v) for v in reg),
        cam_top=bool(cfg.get("cam_top", True)),
        cam_pct=max(25, min(50, int(cfg.get("cam_pct", 35)))),
        separator=bool(cfg.get("separator", False)),
        sep_color=str(cfg.get("sep_color") or "white"),
    )


def build_job_config(
    src: str,
    studio_cfg: dict,
    sysinfo,
    out_dir: Path,
    overrides: dict | None = None,
) -> JobConfig:
    """Конвертирует Studio WYSIWYG-настройки в core.pipeline.JobConfig."""
    cfg = merge_studio_config(studio_cfg, overrides)
    sub_style_raw = str(cfg.get("sub_style") or "Караоке")
    subs_enabled = sub_style_raw != "Выкл"
    sub_style = "Караоке" if sub_style_raw == "Караоке" else "Фразы"
    raw_source_mode = str(cfg.get("source_mode") or "video")
    pipeline_source_mode = "stream" if raw_source_mode in ("stream", "stream_vod") else "video"

    sub_margin_v = cfg.get("sub_margin_v")
    margin_v_int = max(40, min(1800, int(sub_margin_v))) if sub_margin_v is not None else None
    sub_size = int(cfg.get("sub_size") or (96 if sub_style == "Караоке" else 72))

    hw = getattr(sysinfo, "hardware", None)
    if hw is not None:
        plan = hardware.resolve_execution_plan(hw, hardware.get_performance_mode())
        encoder = plan.encoder
        perf_mode = plan.mode
        ff_threads = plan.ffmpeg_threads
        ff_preset = plan.ffmpeg_preset
        below_normal = plan.below_normal
        render_workers = plan.workers
        w_device = plan.whisper_device
        w_compute = plan.whisper_compute
        w_threads = plan.whisper_threads
        ram_warning = plan.ram_warning
    else:
        encoder = sysinfo.encoder
        perf_mode = hardware.get_performance_mode()
        ff_threads = 0
        ff_preset = None
        below_normal = False
        render_workers = 2
        w_device = "cpu"
        w_compute = "int8"
        w_threads = 0
        ram_warning = ""

    return JobConfig(
        src=src,
        mode=str(cfg.get("mode") or "local"),
        clip_len=float(cfg.get("clip_len") or 45.0),
        timecodes=str(cfg.get("timecodes") or ""),
        crop_mode=str(cfg.get("crop_mode") or "blur"),
        banner=build_banner_settings(cfg),
        out_dir=out_dir,
        subs_enabled=subs_enabled,
        sub_model=str(cfg.get("sub_model") or "small"),
        sub_lang=cfg.get("sub_lang") or None,
        ai_count=max(1, min(200, int(cfg.get("ai_count") or 5))),
        hybrid=bool(cfg.get("hybrid", True)),
        ai_subs_mode=str(cfg.get("ai_subs_mode") or "Выкл"),
        glossary=str(cfg.get("glossary") or ""),
        sub_style=sub_style,
        sub_accent=str(cfg.get("sub_accent") or "Жёлтый"),
        sub_caps=bool(cfg.get("sub_caps", True)),
        sub_font=str(cfg.get("sub_font") or "Montserrat ExtraBold"),
        sub_size=sub_size,
        sub_margin_v=margin_v_int,
        hook_enabled=bool(cfg.get("hook_enabled", False)),
        hook_text=str(cfg.get("hook_text") or ""),
        hook_size=max(24, min(140, int(cfg.get("hook_size") or 64))),
        hook_color=str(cfg.get("hook_color") or "#FFFFFF"),
        hook_y=max(40, min(1860, int(cfg.get("hook_y") or 220))),
        source_mode=pipeline_source_mode,
        split=build_split_settings(cfg),
        auto_detect_webcam=(str(cfg.get("crop_mode") or "blur") == "split" and not bool(cfg.get("webcam_locked"))),
        banner_mode=str(cfg.get("banner_mode") or "loop"),
        banner_duck_volume=max(0.0, min(1.0, float(cfg.get("banner_duck", 0.20)))),
        ffmpeg=sysinfo.ffmpeg,
        ffprobe=sysinfo.ffprobe,
        encoder=encoder,
        performance_mode=perf_mode,
        ffmpeg_threads=ff_threads,
        ffmpeg_preset=ff_preset,
        below_normal=below_normal,
        render_workers=render_workers,
        whisper_device=w_device,
        whisper_compute=w_compute,
        whisper_threads=w_threads,
        ram_warning=ram_warning,
    )


# ----------------------------------------------------------- .env настройки
_SECRET_KEYS = ("DASHSCOPE_API_KEY", "TG_BOT_TOKEN", "ZERNIO_API_KEY")
_PLAIN_KEYS = (
    "DASHSCOPE_BASE_URL",
    "DASHSCOPE_MODEL",
    "DASHSCOPE_VL_MODEL",
    "TG_ALLOWED_USER_IDS",
    "TG_BANNERS_DIR",
    "STORAGE_ROOT",
    "OUTPUT_DIR",
    "YTDLP_COOKIES_BROWSER",
    "YTDLP_COOKIES_FILE",
    "PERFORMANCE_MODE",
    "ONBOARDING_DONE",
)


def mask_secret(value: str) -> str:
    s = (value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}••••{s[-4:]}"


def get_masked_settings(env_path: Path | None = None) -> dict[str, Any]:
    env_map = env_file.load_env_map(env_path)
    ai_cfg = ai.load_config()
    out: dict[str, Any] = {}
    for key in _PLAIN_KEYS:
        out[key] = env_map.get(key) or os.environ.get(key) or ""
    if not out["DASHSCOPE_MODEL"]:
        out["DASHSCOPE_MODEL"] = ai_cfg.get("model") or ai.DEFAULT_MODEL
    if not out["DASHSCOPE_VL_MODEL"]:
        out["DASHSCOPE_VL_MODEL"] = ai_cfg.get("vl_model") or ai.DEFAULT_VL_MODEL
    out["PERFORMANCE_MODE"] = hardware.normalize_performance_mode(out.get("PERFORMANCE_MODE"))

    for key in _SECRET_KEYS:
        raw = (env_map.get(key) or os.environ.get(key) or "").strip()
        if key == "DASHSCOPE_API_KEY" and not raw and ai.has_key(ai_cfg):
            raw = ai_cfg.get("api_key", "")
        out[key] = mask_secret(raw)
        out[f"{key}_SET"] = bool(raw)
    return out


def save_settings_payload(payload: dict[str, Any], env_path: Path | None = None) -> dict[str, Any]:
    updates: dict[str, str] = {}
    for key in _PLAIN_KEYS:
        if key in payload and payload[key] is not None:
            val = str(payload[key]).strip()
            if key == "PERFORMANCE_MODE":
                val = hardware.normalize_performance_mode(val)
            updates[key] = val

    for key in _SECRET_KEYS:
        if payload.get(f"clear_{key}"):
            updates[key] = ""
            continue
        if key not in payload or payload[key] is None:
            continue
        val = str(payload[key]).strip()
        # Маскированное значение не перетирает реальный секрет в .env
        if "•" in val or "*" in val:
            continue
        if val == "":
            continue
        updates[key] = val

    if updates:
        env_file.update_env_file(updates, env_path=env_path)
        if "ZERNIO_API_KEY" in updates:
            from core import publisher
            with publisher._cache_lock:
                publisher._accounts_cache = None
        try:
            paths.configure()
        except paths.StorageError:
            pass
    return get_masked_settings(env_path)
