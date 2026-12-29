"""Мост между JSON-конфигом Studio WYSIWYG, core.pipeline.JobConfig и .env."""
from __future__ import annotations

import logging
import math
import os
import re
from pathlib import Path
from typing import Any

from core import hardware, paths, retention_bg, time_range
from core.clip_edits import ClipEdits
from core.hyperframes_sfx import normalize_sfx_volume
from core.hyperframes_templates import normalize_hook_style, normalize_style_id
from core.pipeline import JobConfig
from core.processor import (
    MAX_MUSIC_CLIP_DURATION,
    BannerSettings,
    SplitSettings,
    normalize_screen_region,
)
from utils import env_file

_UNIQUIFY_MODES = ("off", "light", "light_no_zoom")
_UI_SCALES = (0.8, 0.9, 1.0, 1.1, 1.2)
OVERLAY_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
log = logging.getLogger("studio.config_bridge")


def normalize_uniquify_mode(value: Any) -> str:
    raw = str(value or "off").strip().lower()
    return raw if raw in _UNIQUIFY_MODES else "off"


def normalize_ui_scale(value: Any) -> str:
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        num = 1.0
    best = min(_UI_SCALES, key=lambda option: abs(option - num))
    return f"{best:g}"


def _default_uniquify_mode() -> str:
    return normalize_uniquify_mode(os.environ.get("UNIQUIFY_MODE_DEFAULT"))


def default_studio_config() -> dict:
    return {
        "source_mode": "video",             # video | stream_vod | movies
        "mode": "local",                    # local | ai | duration | loudness | timecodes
        "search_engine": "smart",           # smart (E5 смысл и хуки) | fast (классический)
        "smart_fill_mode": "strict",        # strict | fill
        "clip_len": 45.0,
        "timecodes": "00:01:10-00:01:55\n00:03:00-00:03:45",
        "range_start": None,
        "range_end": None,
        "ai_count": 5,
        "hybrid": True,
        "crop_mode": "blur",                # center | blur | auto | split | full_retention
        "cam_top": True,
        "cam_pct": 35,
        "webcam_region": [0.69, 0.66, 0.30, 0.33],
        "webcam_locked": False,
        "screen_region": None,              # [x,y,w,h] 0..1 фокус нижнего экрана; None = авто-центр
        "separator": False,
        "sep_color": "white",
        "retention_enabled": False,         # False = залипалка выключена явно
        "retention_preset": "",             # '' | ring_escape | duplicator_traps | ...
        "retention_video": "",              # '' | 'random' | '<filename>'
        "retention_videos": [],             # список выбранных имён файлов залипалок
        "retention_height_pct": 50,         # 35..65 (%)
        "retention_random_start": False,    # True = случайный старт длинной залипалки; False = всегда с 0:00
        "randomize_style_per_clip": False,  # True = каждому клипу батча свой случайный стиль текста
        "uniquify_mode": _default_uniquify_mode(),
        "audio_stream_index": None,
        "music_file": None,                 # имя трека из DATA_DIR/music | None
        "music_volume": 0.25,               # 0.05..1.0 (25% по умолчанию)
        "music_fade_out": True,             # плавное затухание в конце клипа
        "movie_autocrop": True,
        "movie_split_mode": "parts",        # highlights | parts
        "movie_part_len": 75.0,
        "movie_start_min": 0.0,
        "movie_start_part": 1,
        "movie_part_badge": False,
        "render_workers": 1,                # 1 (стабильно) | 2 (мощный ПК; h264_amf всегда 1)
        "max_clips": None,                  # None = все | число (например 10/20/50)
        "max_quality": "1080p",             # 720p | 1080p | max (см. core/pipeline.py)
        "auto_vod_minutes": 25,             # авто-VOD для источников длиннее N минут; 0 = выкл
        "part_badge_enabled": False,
        "part_badge_y": 140,
        "part_badge_x_align": "center",
        "part_badge_x": None,
        "part_badge_prefix": "Часть",
        "part_start_number": 1,
        "part_badge_number": None,          # None = наследует part_start_number (переопределение на клип)
        "sub_style": "Караоке",             # Караоке | Фразы | Выкл
        "sub_model": "small",
        "whisper_backend": "auto",          # auto | faster_whisper | whisper_cpp_vulkan
        "sub_lang": None,                   # None | ru | en
        "sub_font": "Montserrat ExtraBold",
        "sub_size": 96,
        "sub_accent": "Жёлтый",
        "sub_color": "#FFFFFF",
        "sub_accent_color": "",
        "sub_outline_color": "#000000",
        "sub_outline_enabled": True,
        "sub_outline_width": 5,
        "sub_highlight_enabled": True,
        "sub_caps": True,
        "sub_margin_v": 400,                # отступ снизу в 1080x1920 (posY = 1920 - margin_v)
        "subtitle_y_pct": None,             # None = авто по раскладке | 10..92 (центр субтитров, % от 1920)
        "ai_subs_mode": "Выкл",
        "glossary": "",
        "banner_file": "",
        "banner_mode": "loop",              # loop | timed
        "banner_y": 320,                    # центр баннера в 1080x1920 (0..1920)
        "banner_scale": 60,
        "banner_key_mode": "off",           # off | green | black (legacy)
        "banner_bg_mode": "",               # "" -> inherits banner_key_mode, or none | green | black | black_screen
        "banner_key_color": "",             # пусто = автоопределение по углам баннера
        "banner_key_similarity": 0.22,
        "banner_key_blend": 0.08,
        "banner_pause_video": None,         # None = auto (True для timed с озвучкой)
        "banner_pause_at_sec": None,        # None = авто (середина), либо конкретная секунда паузы
        "banner_duck": 0.20,
        "banner_audio_volume": 1.0,
        "overlay_image_path": None,
        "overlay_x": 0.5,
        "overlay_y": 0.65,
        "overlay_scale": 0.65,
        "overlay_start": None,
        "overlay_end": None,
        "hook_enabled": False,
        "hook_text": "",
        "hook_size": 64,
        "hook_color": "#FFFFFF",
        "hook_y": 220,
        "hook_x_pct": 50.0,
        "hook_y_pct": 20.0,
        "hook_font_size": 58,
        "hook_font_name": "Montserrat ExtraBold",
        "hook_text_color": "#FFFFFF",
        "hook_bg_style": "dark_box",
        "hook_bg_color": "#000000",
        "hook_bg_opacity": 0.75,
        "hook_outline_width": 3,
        "hook_duration_sec": 3.5,
        "hook_max_width_pct": 84,
        "hook_uppercase": False,
        "hf_enabled": True,
        "hf_subtitle_style": "pop",         # pop | neon | plate
        "hf_hook_style": "punch",           # punch | question | quote
        "hf_ai_overlays": False,            # AI-плашки через Gemini Flash (core.ai)
        "hf_progress_bar": False,           # тонкий прогресс-бар удержания у верхней кромки
        "hf_overlay_events": None,          # список AI-плашек per-clip overrides
        "hf_sfx_enabled": True,             # мягкие авто-SFX на хук и плашки
        "hf_sfx_volume": 0.20,              # 0.0..0.60, 0.20 — комфортный фон
    }


_BOOL_TRUE = {"1", "true", "yes", "on", "y", "t", "да"}
_BOOL_FALSE = {"0", "false", "no", "off", "n", "f", "нет", ""}


def _as_bool(value: Any, default: bool | None) -> bool | None:
    """Мягкий разбор булева значения: строки "false"/"0" не должны быть truthy."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _BOOL_TRUE:
        return True
    if text in _BOOL_FALSE:
        return False
    return default


def _as_int(value: Any, default: int | None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        # "50.0" и 50.0 тоже принимаем: старые пресеты могли хранить float-строки.
        return int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value: Any, default: float | None) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(str(value).strip())
        return parsed if math.isfinite(parsed) else default
    except (TypeError, ValueError):
        return default


DEFAULT_RETENTION_PRESET = "ring_escape"

# Дефолт пресета/черновика. Он не должен перебивать явный выбор пользователя
# в Настройках -> «Локальные модели» (WHISPER_MODEL в .env/окружении).
DEFAULT_SUB_MODEL = "small"

# Поля залипалки: None в overrides означает «стереть», а не «не трогать» —
# иначе снятие галочки в UI не доходило бы до сохранённого конфига.
RETENTION_KEYS = ("retention_enabled", "retention_preset", "retention_video", "retention_videos")


def _normalize_retention(
    cfg: dict,
    *,
    explicit_enabled: bool | None = None,
) -> dict:
    """Согласует поля залипалки; явное выключение важнее автоподстановки.

    Если пользователь выключил залипалку (`retention_enabled: False`), все
    три поля очищаются и дефолтный стиль НЕ подставляется. Для
    «Фулл + Залипалка» без явного выбора оставляем базовый стиль, чтобы низ
    кадра не был пустым. Для webcam_retention без источника валидация позже
    вернёт понятную ошибку вместо молчаливого blur-фолбэка.
    """
    enabled = _as_bool(cfg.get("retention_enabled"), False)
    crop_mode = _normalize_crop_mode(cfg.get("crop_mode"), cfg.get("layout"))
    raw = cfg.get("retention_videos")
    videos = [str(v).strip() for v in raw if str(v or "").strip()] if isinstance(raw, (list, tuple)) else []
    preset_raw = str(cfg.get("retention_preset") or "").strip()
    preset = preset_raw if preset_raw in retention_bg.RETENTION_PRESET_IDS else ""
    single_raw = cfg.get("retention_video")
    single = str(single_raw).strip() if single_raw is not None else ""
    has_explicit_source = bool(videos or preset_raw or (single and single != "random"))
    if crop_mode == "webcam_retention":
        # Режим «вебка + залипалка» всегда требует/включает залипалку;
        # отсутствие источника ловит validate_retention_config.
        enabled = True
    elif (
        crop_mode == "full_retention"
        and explicit_enabled is None
        and has_explicit_source
    ):
        # Старые проекты могли не хранить retention_enabled, но иметь выбор.
        enabled = True
    cfg["retention_enabled"] = bool(enabled)
    if cfg.get("retention_video") is None:
        # None в overrides = «стереть» (снятие одиночного выбора в UI).
        cfg["retention_video"] = ""
    if not enabled:
        cfg["retention_preset"] = ""
        cfg["retention_videos"] = []
        cfg["retention_video"] = ""
        return cfg
    if crop_mode in ("full_retention", "webcam_retention") and not videos:
        if crop_mode == "full_retention" and not preset_raw:
            preset = DEFAULT_RETENTION_PRESET
            videos = [preset]
        elif preset:
            videos = [preset]
    cfg["retention_preset"] = preset
    cfg["retention_videos"] = videos
    return cfg


def validate_retention_config(cfg: dict, *, check_files: bool = True) -> None:
    """Проверяет, что retention-режим имеет реальный источник залипалки.

    Вызывается из build_job_config и API-эндпоинтов (там ValueError -> HTTP 400).
    """
    mode = _normalize_crop_mode(cfg.get("crop_mode"), cfg.get("layout"))
    if mode not in ("webcam_retention", "full_retention"):
        return
    label = "Вебка + залипалка" if mode == "webcam_retention" else "Фулл + залипалка"
    if not bool(_as_bool(cfg.get("retention_enabled"), False)):
        raise ValueError(
            f"Режим «{label}» требует включённой залипалки: выберите встроенный "
            "стиль или загруженный ролик залипалки."
        )
    raw_videos = cfg.get("retention_videos")
    videos = (
        [str(v).strip() for v in raw_videos if str(v or "").strip()]
        if isinstance(raw_videos, (list, tuple))
        else []
    )
    preset = str(cfg.get("retention_preset") or "").strip()
    single = str(cfg.get("retention_video") or "").strip()
    valid_count = 0
    missing: list[str] = []
    for name in videos:
        if (
            name in retention_bg.RETENTION_PRESET_IDS
            or not check_files
            or paths.resolve_retention_path(name) is not None
        ):
            valid_count += 1
        else:
            missing.append(name)
    if preset:
        if (
            preset in retention_bg.RETENTION_PRESET_IDS
            or not check_files
            or paths.resolve_retention_path(preset) is not None
        ):
            valid_count += 1
        else:
            missing.append(preset)
    if single:
        if single == "random":
            if not check_files or paths.scan_retentions():
                valid_count += 1
            else:
                missing.append("random")
        elif (
            single in retention_bg.RETENTION_PRESET_IDS
            or not check_files
            or paths.resolve_retention_path(single) is not None
        ):
            valid_count += 1
        else:
            missing.append(single)
    if valid_count <= 0:
        detail = ", ".join(dict.fromkeys(missing))
        raise ValueError(
            f"Для режима «{label}» выберите встроенный стиль или загруженный "
            "ролик залипалки"
            + (f" (не найдено: {detail})" if detail else "")
            + "."
        )


def validate_overlay_image_file(path: Path) -> None:
    """Проверяет, что файл оверлей-картинки существует и декодируется Pillow."""
    if not path.is_file():
        log.warning("Картинка оверлея не найдена: %s", path)
        raise ValueError(f"Картинка оверлея не найдена: {path}")
    if path.suffix.lower() not in OVERLAY_IMAGE_SUFFIXES:
        log.warning("Неподдерживаемый формат картинки оверлея: %s", path)
        raise ValueError(
            f"Неподдерживаемый формат картинки оверлея '{path.suffix.lower()}': "
            "допустимы PNG, JPG и WEBP."
        )
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.load()
            if int(img.width) <= 0 or int(img.height) <= 0:
                raise ValueError("нулевые размеры изображения")
    except Exception as exc:
        log.warning("Не удалось прочитать картинку оверлея %s: %s", path, exc)
        raise ValueError(
            f"Не удалось прочитать картинку оверлея: {path.name} ({exc})"
        ) from exc


def validate_overlay_config(cfg: dict, *, check_file: bool = True) -> None:
    """Валидирует интервал показа оверлея и (опционально) его файл."""
    raw_start = cfg.get("overlay_start")
    raw_end = cfg.get("overlay_end")
    start = None if raw_start in (None, "") else _as_float(raw_start, None)
    end = None if raw_end in (None, "") else _as_float(raw_end, None)
    if raw_start not in (None, "") and start is None:
        raise ValueError("Некорректное время начала показа оверлея.")
    if raw_end not in (None, "") and end is None:
        raise ValueError("Некорректное время окончания показа оверлея.")
    if start is not None and start < 0:
        raise ValueError("Время начала показа оверлея не может быть отрицательным.")
    if end is not None and end < 0:
        raise ValueError("Время окончания показа оверлея не может быть отрицательным.")
    if start is not None and end is not None and start >= end:
        raise ValueError(
            f"Время начала показа оверлея ({start:g} с) должно быть меньше "
            f"времени окончания ({end:g} с)."
        )
    raw_path = str(cfg.get("overlay_image_path") or "").strip()
    if raw_path and check_file:
        validate_overlay_image_file(Path(raw_path))


def _normalize_config_types(cfg: dict, *, explicit_retention_enabled: bool | None = None) -> dict:
    """Мягкая нормализация типов старых пресетов (аудит M-10).

    Тип берётся из default_studio_config(): bool -> честный разбор строк,
    int/float -> приведение с fallback на дефолт. Поля с дефолтом None не трогаем,
    кроме явно перечисленных nullable-чисел/булевых.
    """
    defaults = default_studio_config()
    for key, dv in defaults.items():
        if key not in cfg or cfg[key] is None:
            continue
        if isinstance(dv, bool):
            cfg[key] = _as_bool(cfg[key], dv)
        elif isinstance(dv, int):
            cfg[key] = _as_int(cfg[key], dv)
        elif isinstance(dv, float):
            cfg[key] = _as_float(cfg[key], dv)

    for key in ("max_clips", "part_badge_number", "part_badge_x"):
        raw = cfg.get(key)
        cfg[key] = None if raw is None or str(raw).strip() == "" else _as_int(raw, None)
    raw_pause = cfg.get("banner_pause_at_sec")
    cfg["banner_pause_at_sec"] = (
        None if raw_pause is None or str(raw_pause).strip() == "" else _as_float(raw_pause, None)
    )
    if "banner_pause_video" in cfg and cfg["banner_pause_video"] is not None:
        cfg["banner_pause_video"] = _as_bool(cfg["banner_pause_video"], None)

    # subtitle_y_pct: None = авто; иначе жёсткий диапазон 10..92 (% от 1920).
    raw_sub_y = cfg.get("subtitle_y_pct")
    if raw_sub_y is None or str(raw_sub_y).strip() == "":
        cfg["subtitle_y_pct"] = None
    else:
        parsed = _as_float(raw_sub_y, None)
        cfg["subtitle_y_pct"] = None if parsed is None else max(10.0, min(92.0, parsed))

    raw_music = cfg.get("music_file")
    if raw_music is not None:
        raw_music = str(raw_music).strip()
    cfg["music_file"] = raw_music or None
    vol = _as_float(cfg.get("music_volume"), 0.25)
    cfg["music_volume"] = max(0.05, min(1.0, float(vol if vol is not None else 0.25)))
    cfg["music_fade_out"] = bool(_as_bool(cfg.get("music_fade_out"), True))
    cfg["hf_subtitle_style"] = normalize_style_id(cfg.get("hf_subtitle_style"))
    cfg["hf_hook_style"] = normalize_hook_style(cfg.get("hf_hook_style"))
    cfg["hf_sfx_enabled"] = bool(_as_bool(cfg.get("hf_sfx_enabled"), True))
    cfg["hf_sfx_volume"] = normalize_sfx_volume(cfg.get("hf_sfx_volume"), 0.20)
    norm_screen = normalize_screen_region(cfg.get("screen_region"))
    cfg["screen_region"] = list(norm_screen) if norm_screen is not None else None
    raw_hf_events = cfg.get("hf_overlay_events")
    if isinstance(raw_hf_events, list):
        cfg["hf_overlay_events"] = [
            dict(ev) for ev in raw_hf_events[:20] if isinstance(ev, dict)
        ]
    else:
        cfg["hf_overlay_events"] = None
    if cfg.get("music_file"):
        for key, default in (("clip_len", 45.0), ("movie_part_len", 75.0)):
            val = _as_float(cfg.get(key), default)
            cfg[key] = min(float(val if val is not None else default), MAX_MUSIC_CLIP_DURATION)
        for key in ("max_duration", "target_duration", "min_duration"):
            if key in cfg and cfg[key] not in (None, ""):
                val = _as_float(cfg[key], None)
                if val is not None:
                    cfg[key] = min(val, MAX_MUSIC_CLIP_DURATION)

    return _normalize_retention(cfg, explicit_enabled=explicit_retention_enabled)


def merge_studio_config(base: dict | None, overrides: dict | None = None) -> dict:
    cfg = default_studio_config()
    explicit_retention_enabled: bool | None = None
    if base:
        for k, v in base.items():
            if v is not None:
                cfg[k] = v
        if base.get("retention_enabled") is not None:
            explicit_retention_enabled = _as_bool(base.get("retention_enabled"), False)
    if overrides:
        for k, v in overrides.items():
            # None для полей залипалки = явная очистка (снятие галочки в UI),
            # а не «оставить значение из базы».
            if (
                v is not None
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
            ):
                cfg[k] = v
        if overrides.get("retention_enabled") is not None:
            explicit_retention_enabled = _as_bool(overrides.get("retention_enabled"), False)
    return _normalize_config_types(cfg, explicit_retention_enabled=explicit_retention_enabled)


def banners_dir() -> Path:
    return paths.primary_banners_dir()


def resolve_banner_path(banner_file: str) -> Path | None:
    return paths.resolve_banner_file(banner_file)


def build_banner_settings(cfg: dict) -> BannerSettings | None:
    bpath = resolve_banner_path(str(cfg.get("banner_file") or ""))
    if bpath is None:
        return None
    banner_y = round(float(cfg.get("banner_y", 320)))
    banner_y = max(40, min(1880, banner_y))
    # В core.processor position="center" -> y = (H-h)/2 + offset_y, т.е. центр баннера ровно на 960 + offset_y.
    offset_y = banner_y - 960
    bg_mode = str(cfg.get("banner_bg_mode") or cfg.get("banner_key_mode") or "none")
    banner_mode = str(cfg.get("banner_mode") or "loop")
    pause_cfg = cfg.get("banner_pause_video")
    if banner_mode == "loop":
        pause_video = False
    elif pause_cfg is None:
        from core import processor as _proc
        from utils.system_check import check_system
        try:
            _sys = check_system()
            _dur, has_audio = _proc.probe_banner_media(_sys.ffprobe, str(bpath))
            pause_video = bool(has_audio)
        except Exception:
            pause_video = False
    else:
        pause_video = bool(pause_cfg)
    raw_pause_at = cfg.get("banner_pause_at_sec")
    pause_at_sec: float | None = None
    if raw_pause_at not in (None, ""):
        try:
            parsed_pa = float(raw_pause_at)
            if parsed_pa >= 0:
                pause_at_sec = parsed_pa
        except (TypeError, ValueError):
            pause_at_sec = None
    key_color = str(cfg.get("banner_key_color") or "").strip() or None
    return BannerSettings(
        path=str(bpath),
        position="center",
        offset_y=offset_y,
        scale_pct=max(10, min(100, int(cfg.get("banner_scale", 60)))),
        key_mode=bg_mode,
        key_color=key_color,
        key_similarity=max(0.01, min(0.80, float(cfg.get("banner_key_similarity", 0.22)))),
        key_blend=max(0.0, min(0.50, float(cfg.get("banner_key_blend", 0.08)))),
        pause_video=pause_video,
        pause_at_sec=pause_at_sec,
    )


def _normalize_crop_mode(raw: Any, layout_raw: Any = None) -> str:
    lval = str(layout_raw or "").strip().lower()
    if lval == "full_retention":
        return "full_retention"
    val = str(raw or "blur").strip().lower()
    if val in ("full_retention", "фулл + залипалка"):
        return "full_retention"
    if val in ("split", "split_cam", "webcam", "webcam_split", "вебка", "вебка + экран"):
        return "split"
    if val in ("webcam_retention", "webcam+retention", "вебка + залипалка"):
        return "webcam_retention"
    if val in ("webcam_blur", "webcam_center_blur", "вебка по центру + блюр"):
        return "webcam_blur"
    if val in ("auto", "smart", "face"):
        return "auto"
    if val in ("center", "centre"):
        return "center"
    return "blur"


def build_split_settings(cfg: dict) -> SplitSettings | None:
    if _normalize_crop_mode(cfg.get("crop_mode"), cfg.get("layout")) not in (
        "split",
        "webcam_retention",
        "webcam_blur",
    ):
        return None
    reg = cfg.get("webcam_region") or [0.69, 0.66, 0.30, 0.33]
    if not isinstance(reg, (list, tuple)) or len(reg) != 4:
        reg = [0.69, 0.66, 0.30, 0.33]
    return SplitSettings(
        region=tuple(float(v) for v in reg),
        cam_top=bool(cfg.get("cam_top", True)),
        cam_pct=max(25, min(50, int(cfg.get("cam_pct", 35)))),
        separator=bool(cfg.get("separator", False)),
        sep_color=str(cfg.get("sep_color") or "white"),
        region_locked=bool(cfg.get("webcam_locked")),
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
    if raw_source_mode in ("stream", "stream_vod"):
        pipeline_source_mode = "stream"
    elif raw_source_mode == "movies":
        pipeline_source_mode = "movies"
    else:
        pipeline_source_mode = "video"

    is_movies = pipeline_source_mode == "movies"
    crop_mode_raw = _normalize_crop_mode(cfg.get("crop_mode"), cfg.get("layout"))
    if is_movies and crop_mode_raw in ("split", "webcam_retention", "webcam_blur"):
        crop_mode_raw = "blur"
    validate_cfg = dict(cfg)
    validate_cfg["crop_mode"] = crop_mode_raw
    validate_cfg["layout"] = None
    validate_retention_config(validate_cfg)
    validate_overlay_config(validate_cfg)
    try:
        range_start, range_end = time_range.normalize_time_range(
            cfg.get("range_start"), cfg.get("range_end")
        )
    except ValueError as exc:
        raise ValueError(f"Некорректный диапазон нарезки: {exc}") from exc

    retention_enabled = bool(_as_bool(cfg.get("retention_enabled"), True))
    if crop_mode_raw == "webcam_retention":
        retention_enabled = True
    ret_raw = str(cfg.get("retention_preset") or "").strip()
    retention_preset = (
        ret_raw
        if ret_raw in retention_bg.RETENTION_PRESET_IDS
        else None
    )
    ret_video_raw = cfg.get("retention_video")
    ret_video = str(ret_video_raw).strip() if ret_video_raw is not None else ""
    raw_ret_videos = cfg.get("retention_videos")
    ret_videos: list[str] = (
        [str(x).strip() for x in raw_ret_videos if str(x or "").strip()]
        if isinstance(raw_ret_videos, (list, tuple))
        else []
    )
    if not retention_enabled:
        # Явно выключенная залипалка не должна просачиваться в рендер
        # из старых полей пресета/проекта.
        retention_preset = None
        ret_videos = []
        ret_video = ""
    uniquify_mode = normalize_uniquify_mode(cfg.get("uniquify_mode"))
    music_raw = cfg.get("music_file")
    music_file = str(music_raw).strip() if music_raw is not None else ""
    music_file = music_file or None
    music_vol_parsed = _as_float(cfg.get("music_volume"), 0.25)
    music_volume = max(0.05, min(1.0, float(music_vol_parsed if music_vol_parsed is not None else 0.25)))
    music_fade_out = bool(_as_bool(cfg.get("music_fade_out"), True))
    clip_len = float(cfg.get("clip_len") or 45.0)
    movie_part_len = max(
        20.0,
        min(300.0, float(cfg.get("movie_part_len") or cfg.get("part_duration_sec") or 75.0)),
    )
    if music_file:
        clip_len = min(clip_len, MAX_MUSIC_CLIP_DURATION)
        movie_part_len = min(movie_part_len, MAX_MUSIC_CLIP_DURATION)
    try:
        ret_height_pct = max(35, min(65, int(cfg.get("retention_height_pct", 50))))
    except (TypeError, ValueError):
        ret_height_pct = 50
    split_settings = None if is_movies else build_split_settings(cfg)
    raw_audio_idx = cfg.get("audio_stream_index")
    try:
        audio_stream_index = int(raw_audio_idx) if (raw_audio_idx is not None and str(raw_audio_idx).strip() != "") else None
    except (TypeError, ValueError):
        audio_stream_index = None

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
        render_workers = 1
        w_device = "cpu"
        w_compute = "int8"
        w_threads = 0
        ram_warning = ""

    raw_rw = cfg.get("render_workers")
    if raw_rw not in (None, "", 0):
        try:
            render_workers = max(1, min(2, int(raw_rw)))
        except (TypeError, ValueError):
            pass
    force_cpu = _as_bool(
        cfg.get("force_cpu_render", os.environ.get("FORCE_CPU_RENDER")),
        False,
    )
    if force_cpu:
        encoder = "libx264"
        w_device = "cpu"
        w_compute = "int8"
    if encoder == "h264_amf":
        render_workers = 1

    raw_max_clips = cfg.get("max_clips")
    max_clips: int | None = None
    if raw_max_clips not in (None, "", 0, "0"):
        try:
            parsed_mc = int(raw_max_clips)
            if parsed_mc > 0:
                max_clips = parsed_mc
        except (TypeError, ValueError):
            max_clips = None

    raw_wb = (
        str(overrides.get("whisper_backend") or "").strip()
        if overrides and overrides.get("whisper_backend")
        else (str(os.environ.get("WHISPER_BACKEND") or "").strip() or str(cfg.get("whisper_backend") or "").strip())
    ).lower()
    if raw_wb not in ("auto", "faster_whisper", "whisper_cpp_vulkan"):
        raw_wb = "auto"

    # Приоритет модели речи:
    #   1) явный override клипа/проекта;
    #   2) НЕдефолтная модель из пресета/черновика (например, medium);
    #   3) выбор пользователя в Настройках (WHISPER_MODEL, включая auto);
    #   4) дефолт.
    override_model = str((overrides or {}).get("sub_model") or "").strip()
    cfg_model = str(cfg.get("sub_model") or "").strip()
    env_model = str(os.environ.get("WHISPER_MODEL") or "").strip()
    if override_model:
        sub_model = override_model
    elif cfg_model and cfg_model.lower() != DEFAULT_SUB_MODEL:
        sub_model = cfg_model
    elif env_model:
        sub_model = env_model
    else:
        sub_model = cfg_model or DEFAULT_SUB_MODEL

    # Явно выбранную большую модель не сбрасываем на CPU из-за порога 6 ГБ:
    # на 4 ГБ VRAM она запускается в int8_float16. Понижение — только по OOM
    # в transcriber с записью причины в лог.
    if (
        sub_model in ("large-v3-turbo", "medium")
        and hw is not None
        and getattr(hw, "whisper_cuda_ok", False)
        and float(getattr(hw, "gpu_vram_total_gb", 0.0) or 0.0) >= 4.0
    ):
        w_device, w_compute, w_threads = "cuda", "int8_float16", 0

    return JobConfig(
        edits=ClipEdits.parse({**cfg, "subs_enabled": subs_enabled}),
        src=src,
        mode=str(cfg.get("mode") or "local"),
        search_engine=str(cfg.get("search_engine") or "smart").lower(),
        smart_fill_mode=str(cfg.get("smart_fill_mode") or "strict").lower(),
        clip_len=clip_len,
        timecodes=str(cfg.get("timecodes") or ""),
        range_start=range_start,
        range_end=range_end,
        crop_mode=crop_mode_raw,
        banner=build_banner_settings(cfg),
        out_dir=out_dir,
        subs_enabled=subs_enabled,
        sub_model=sub_model,
        sub_lang=cfg.get("sub_lang") or None,
        ai_count=max(
            1,
            min(
                200,
                int(
                    (overrides.get("ai_count") if overrides else None)
                    or (overrides.get("clips_count") if overrides else None)
                    or studio_cfg.get("clips_count")
                    or studio_cfg.get("num_clips")
                    or cfg.get("ai_count")
                    or 5
                ),
            ),
        ),
        hybrid=bool(cfg.get("hybrid", True)),
        ai_subs_mode=str(cfg.get("ai_subs_mode") or "Выкл"),
        glossary=str(cfg.get("glossary") or ""),
        sub_style=sub_style,
        sub_accent=str(cfg.get("sub_accent") or "Жёлтый"),
        sub_color=str(cfg.get("sub_color") or "#FFFFFF"),
        sub_accent_color=str(cfg.get("sub_accent_color") or ""),
        sub_outline_color=str(cfg.get("sub_outline_color") or "#000000"),
        sub_outline_enabled=_as_bool(cfg.get("sub_outline_enabled"), True),
        sub_highlight_enabled=_as_bool(cfg.get("sub_highlight_enabled"), True),
        sub_caps=bool(cfg.get("sub_caps", True)),
        sub_font=str(cfg.get("sub_font") or "Montserrat ExtraBold"),
        sub_size=sub_size,
        sub_margin_v=margin_v_int,
        subtitle_y_pct=cfg.get("subtitle_y_pct"),
        overlay_image_path=str(cfg.get("overlay_image_path") or "").strip() or None,
        overlay_x=max(0.0, min(1.0, _as_float(cfg.get("overlay_x"), 0.5))),
        overlay_y=max(0.0, min(1.0, _as_float(cfg.get("overlay_y"), 0.65))),
        overlay_scale=max(0.1, min(1.0, _as_float(cfg.get("overlay_scale"), 0.65))),
        overlay_start=(
            None
            if cfg.get("overlay_start") in (None, "")
            else max(0.0, _as_float(cfg.get("overlay_start"), 0.0))
        ),
        overlay_end=(
            None
            if cfg.get("overlay_end") in (None, "")
            else max(0.0, _as_float(cfg.get("overlay_end"), 0.0))
        ),
        hook_enabled=bool(cfg.get("hook_enabled", False)),
        hook_text=str(cfg.get("hook_text") or ""),
        hook_size=max(24, min(140, int(cfg.get("hook_size") or 64))),
        hook_color=str(cfg.get("hook_color") or "#FFFFFF"),
        hook_y=max(40, min(1860, int(cfg.get("hook_y") or 220))),
        hook_x_pct=max(10.0, min(90.0, float(cfg.get("hook_x_pct", 50.0)))),
        hook_y_pct=max(8.0, min(88.0, float(cfg.get("hook_y_pct", 20.0)))),
        hook_font_size=max(28, min(110, int(cfg.get("hook_font_size") or cfg.get("hook_size") or 58))),
        hook_font_name=str(cfg.get("hook_font_name") or "Montserrat ExtraBold"),
        hook_text_color=str(cfg.get("hook_text_color") or cfg.get("hook_color") or "#FFFFFF"),
        hook_bg_style=str(cfg.get("hook_bg_style") or "dark_box"),
        hook_bg_color=str(cfg.get("hook_bg_color") or "#000000"),
        hook_bg_opacity=max(0.0, min(1.0, float(cfg.get("hook_bg_opacity", 0.75)))),
        hook_outline_width=max(0, min(8, int(cfg.get("hook_outline_width", 3)))),
        hook_duration_sec=max(1.5, min(10.0, float(cfg.get("hook_duration_sec", 3.5)))),
        hook_max_width_pct=max(50, min(96, int(cfg.get("hook_max_width_pct", 84)))),
        hook_uppercase=bool(cfg.get("hook_uppercase", False)),
        source_mode=pipeline_source_mode,
        split=split_settings,
        screen_region=(
            tuple(cfg["screen_region"])
            if isinstance(cfg.get("screen_region"), (list, tuple))
            and len(cfg.get("screen_region")) == 4
            else None
        ),
        auto_detect_webcam=(
            not is_movies
            and crop_mode_raw in ("split", "webcam_retention", "webcam_blur")
            and not bool(cfg.get("webcam_locked"))
        ),
        banner_mode=str(cfg.get("banner_mode") or "loop"),
        banner_duck_volume=max(0.0, min(1.0, float(cfg.get("banner_duck", 0.20)))),
        banner_audio_volume=max(0.0, min(2.0, float(cfg.get("banner_audio_volume", 1.0)))),
        ffmpeg=sysinfo.ffmpeg,
        ffprobe=sysinfo.ffprobe,
        encoder=encoder,
        performance_mode=perf_mode,
        ffmpeg_threads=ff_threads,
        ffmpeg_preset=ff_preset,
        below_normal=below_normal,
        render_workers=render_workers,
        max_clips=max_clips,
        whisper_device=w_device,
        whisper_compute=w_compute,
        whisper_threads=w_threads,
        whisper_backend=raw_wb,
        ram_warning=ram_warning,
        retention_preset=retention_preset,
        retention_video=ret_video,
        retention_videos=ret_videos,
        retention_height_pct=ret_height_pct,
        retention_random_start=bool(_as_bool(cfg.get("retention_random_start"), False)),
        retention_enabled=retention_enabled,
        randomize_style_per_clip=bool(_as_bool(cfg.get("randomize_style_per_clip"), False)),
        uniquify_mode=uniquify_mode,
        audio_stream_index=audio_stream_index,
        music_file=music_file,
        music_volume=music_volume,
        music_fade_out=music_fade_out,
        hf_enabled=_as_bool(cfg.get("hf_enabled"), True),
        hf_subtitle_style=normalize_style_id(cfg.get("hf_subtitle_style")),
        hf_hook_style=normalize_hook_style(cfg.get("hf_hook_style")),
        hf_ai_overlays=_as_bool(cfg.get("hf_ai_overlays"), False),
        hf_progress_bar=_as_bool(cfg.get("hf_progress_bar"), False),
        hf_sfx_enabled=bool(_as_bool(cfg.get("hf_sfx_enabled"), True)),
        hf_sfx_volume=normalize_sfx_volume(cfg.get("hf_sfx_volume"), 0.20),
        hf_overlay_events=(
            cfg.get("hf_overlay_events")
            if isinstance(cfg.get("hf_overlay_events"), list)
            else None
        ),
        movie_autocrop=is_movies and bool(cfg.get("movie_autocrop", True)),
        movie_split_mode=str(cfg.get("movie_split_mode") or "parts") if is_movies else "highlights",
        movie_part_len=movie_part_len,
        movie_start_min=max(0.0, float(cfg.get("movie_start_min") or 0.0)),
        movie_start_part=max(1, int(cfg.get("part_start_number") or cfg.get("movie_start_part") or 1)),
        movie_part_badge=bool(
            (overrides.get("part_badge_enabled") if overrides and "part_badge_enabled" in overrides else studio_cfg.get("part_badge_enabled")) is True
            or (is_movies and cfg.get("movie_part_badge") is True)
        ),
        part_badge_enabled=bool(
            (overrides["part_badge_enabled"] is True)
            if (overrides and "part_badge_enabled" in overrides and overrides["part_badge_enabled"] is not None)
            else (
                (studio_cfg["part_badge_enabled"] is True)
                if ("part_badge_enabled" in studio_cfg and studio_cfg["part_badge_enabled"] is not None)
                else (is_movies and cfg.get("movie_part_badge") is True)
            )
        ),
        part_badge_y=max(40, min(1750, int(cfg.get("part_badge_y") or 140))),
        part_badge_x_align=str(cfg.get("part_badge_x_align") or "center"),
        part_badge_x=(int(cfg["part_badge_x"]) if cfg.get("part_badge_x") is not None else None),
        part_badge_prefix=str(cfg.get("part_badge_prefix") or "Часть"),
        part_start_number=max(1, int(cfg.get("part_start_number") or cfg.get("movie_start_part") or 1)),
        movie_title=paths.build_project_title(src, is_url=src.lower().startswith(("http://", "https://"))) if is_movies else "",
        max_quality=str(cfg.get("max_quality") or os.environ.get("YTDLP_MAX_QUALITY") or "1080p"),
        auto_vod_minutes=int(
            cfg.get("auto_vod_minutes")
            if cfg.get("auto_vod_minutes") is not None
            else (os.environ.get("YTDLP_AUTO_VOD_MINUTES") or 25)
        ),
    )


# ----------------------------------------------------------- .env настройки
_SECRET_KEYS = (
    "DASHSCOPE_API_KEY",
    "GEMINI_API_KEY",
    "LLM_API_KEY",
    "TG_BOT_TOKEN",
    "ZERNIO_API_KEY",
    "BOT_TOKEN",
    "OPENAI_API_KEY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
)
_SECRET_KEY_SUBSTRINGS = ("TOKEN", "KEY", "SECRET", "PASSWORD")


def is_secret_field(name: str) -> bool:
    upper = (name or "").strip().upper()
    if upper in ("BOCUT_API_TOKEN", "VITE_BOCUT_API_TOKEN"):
        return False
    if upper in _SECRET_KEYS:
        return True
    return any(tok in upper for tok in _SECRET_KEY_SUBSTRINGS)


_PLAIN_KEYS = (
    "TG_ALLOWED_USER_IDS",
    "TG_BANNERS_DIR",
    "STORAGE_ROOT",
    "OUTPUT_DIR",
    "YTDLP_COOKIES_BROWSER",
    "YTDLP_COOKIES_FILE",
    "YTDLP_MAX_QUALITY",
    "YTDLP_AUTO_VOD_MINUTES",
    "SOURCE_CACHE_MAX_GB",
    "SOURCE_CACHE_TTL_DAYS",
    "PERFORMANCE_MODE",
    "ONBOARDING_DONE",
    "CUSTOM_PROXY",
    "WHISPER_MODEL",
    "WHISPER_BACKEND",
    "UNIQUIFY_MODE_DEFAULT",
    "AI_ENABLED",
    "AI_PROXY_URL",
    "UI_SCALE",
    "FORCE_CPU_RENDER",
)


def mask_secret(value: str) -> str:
    s = (value or "").strip()
    if not s:
        return ""
    if len(s) > 8:
        return f"••••{s[-4:]}"
    return "••••"


BOT_ID_ERROR = (
    "Указан ID самого бота, а не ваш личный Telegram ID. "
    "Узнайте свой ID через @userinfobot и вставьте его в поле Telegram ID."
)
TG_INIT_ERROR = "Сначала откройте чат со своим ботом в Telegram и нажмите /start."


def extract_bot_id(token: str | None) -> str | None:
    """Возвращает числовой ID бота из токена (часть до ':')."""
    raw = str(token or "").strip()
    if ":" not in raw:
        return None
    head = raw.split(":", 1)[0].strip()
    return head if head.isdigit() else None


def parse_telegram_ids(raw: str | None) -> set[str]:
    parts = re.split(r"[,;\s]+", str(raw or "").strip())
    return {part for part in parts if part.isdigit()}


def validate_telegram_target_ids(
    token: str | None,
    *,
    allowed_ids: str | None = None,
    chat_id: str | None = None,
) -> None:
    """Не даёт сохранить/отправить ID самого бота вместо личного ID."""
    bot_id = extract_bot_id(token)
    if not bot_id:
        return
    targets = parse_telegram_ids(allowed_ids)
    explicit = str(chat_id or "").strip()
    if explicit.isdigit():
        targets.add(explicit)
    if bot_id in targets:
        raise ValueError(BOT_ID_ERROR)


def get_masked_settings(env_path: Path | None = None) -> dict[str, Any]:
    env_map = env_file.load_env_map(env_path)
    out: dict[str, Any] = {}
    for key in _PLAIN_KEYS:
        out[key] = env_map.get(key) or os.environ.get(key) or ""
    out["PERFORMANCE_MODE"] = hardware.normalize_performance_mode(out.get("PERFORMANCE_MODE"))
    if not out["YTDLP_MAX_QUALITY"]:
        out["YTDLP_MAX_QUALITY"] = "1080p"
    if out["YTDLP_AUTO_VOD_MINUTES"] == "":
        out["YTDLP_AUTO_VOD_MINUTES"] = "25"
    if out["SOURCE_CACHE_MAX_GB"] == "":
        out["SOURCE_CACHE_MAX_GB"] = "20"
    if out["SOURCE_CACHE_TTL_DAYS"] == "":
        out["SOURCE_CACHE_TTL_DAYS"] = "7"
    if not out.get("WHISPER_MODEL"):
        out["WHISPER_MODEL"] = "auto"
    if not out.get("WHISPER_BACKEND"):
        out["WHISPER_BACKEND"] = "auto"
    out["UNIQUIFY_MODE_DEFAULT"] = normalize_uniquify_mode(out.get("UNIQUIFY_MODE_DEFAULT"))
    from core import network, youtube_auth
    out["CUSTOM_PROXY"] = network.mask_proxy_url(str(out.get("CUSTOM_PROXY") or ""))
    out["cookies_file_exists"] = bool(youtube_auth.cookies_file_exists())
    raw_ui_scale = str(out.get("UI_SCALE") or "").strip()
    out["UI_SCALE"] = normalize_ui_scale(raw_ui_scale) if raw_ui_scale else ""
    ai_enabled = str(out.get("AI_ENABLED") or "").strip().lower()
    out["AI_ENABLED"] = "0" if ai_enabled in ("0", "false", "no", "off") else "1"
    from core.ai_assistant import DEFAULT_AI_PROXY_URL, normalize_proxy_url

    stored_proxy = str(out.get("AI_PROXY_URL") or "").strip()
    out["AI_PROXY_URL"] = normalize_proxy_url(stored_proxy) or DEFAULT_AI_PROXY_URL
    if stored_proxy and out["AI_PROXY_URL"] != stored_proxy:
        # Миграция: старый Cloudflare Worker заменяется на актуальный прокси,
        # чтобы ИИ заработал без ручной правки настроек.
        try:
            env_file.update_env_file({"AI_PROXY_URL": out["AI_PROXY_URL"]}, env_path=env_path)
        except OSError:
            os.environ["AI_PROXY_URL"] = out["AI_PROXY_URL"]
    out["AI_PROXY_URL"] = network.mask_proxy_url(str(out.get("AI_PROXY_URL") or ""))

    extra_secrets = [k for k in env_map if is_secret_field(k) and k not in _SECRET_KEYS]
    for key in (*_SECRET_KEYS, *extra_secrets):
        raw = (env_map.get(key) or os.environ.get(key) or "").strip()
        configured = bool(raw)
        out[key] = mask_secret(raw)
        out[f"{key}_SET"] = configured
        out[f"{key}_configured"] = configured
    return out


def save_settings_payload(payload: dict[str, Any], env_path: Path | None = None) -> dict[str, Any]:
    env_map = env_file.load_env_map(env_path)
    token_candidate = str(payload.get("TG_BOT_TOKEN") or "").strip()
    if payload.get("clear_TG_BOT_TOKEN") or payload.get("TG_BOT_TOKEN_clear"):
        token_candidate = ""
    elif not token_candidate or "•" in token_candidate or "*" in token_candidate:
        token_candidate = (
            env_map.get("TG_BOT_TOKEN")
            or os.environ.get("TG_BOT_TOKEN")
            or os.environ.get("BOT_TOKEN")
            or ""
        ).strip()
    if "TG_ALLOWED_USER_IDS" in payload and payload["TG_ALLOWED_USER_IDS"] is not None:
        ids_candidate = str(payload.get("TG_ALLOWED_USER_IDS") or "")
    else:
        ids_candidate = (
            env_map.get("TG_ALLOWED_USER_IDS")
            or os.environ.get("TG_ALLOWED_USER_IDS")
            or ""
        )
    validate_telegram_target_ids(token_candidate, allowed_ids=ids_candidate)

    updates: dict[str, str] = {}
    for key in _PLAIN_KEYS:
        if key in payload and payload[key] is not None:
            val = str(payload[key]).strip()
            if key in ("CUSTOM_PROXY", "AI_PROXY_URL") and "***:***@" in val:
                # UI вернул замаскированный прокси — не затираем реальный пароль.
                continue
            if key == "PERFORMANCE_MODE":
                val = hardware.normalize_performance_mode(val)
            elif key == "UNIQUIFY_MODE_DEFAULT":
                val = normalize_uniquify_mode(val)
            elif key == "UI_SCALE":
                val = normalize_ui_scale(val)
            elif key == "AI_ENABLED":
                val = "0" if val.lower() in ("0", "false", "no", "off") else "1"
            elif key == "FORCE_CPU_RENDER":
                val = "1" if val.lower() in ("1", "true", "yes", "on") else "0"
            updates[key] = val

    payload_secrets = [k for k in payload if is_secret_field(k) and not k.endswith(("_SET", "_configured", "_clear")) and not k.startswith("clear_")]
    all_secret_keys = tuple(dict.fromkeys([*_SECRET_KEYS, *payload_secrets]))
    for key in all_secret_keys:
        if payload.get(f"clear_{key}") or payload.get(f"{key}_clear"):
            updates[key] = ""
            continue
        if key not in payload or payload[key] is None:
            continue
        val = str(payload[key]).strip()
        # Маскированное или пустое значение (без clear_) не перетирает реальный секрет в .env
        if not val or "•" in val or "*" in val:
            continue
        updates[key] = val

    if updates:
        env_file.update_env_file(updates, env_path=env_path)
        for env_k in (
            "WHISPER_BACKEND",
            "WHISPER_MODEL",
            "PERFORMANCE_MODE",
            "UNIQUIFY_MODE_DEFAULT",
            "AI_ENABLED",
            "AI_PROXY_URL",
            "UI_SCALE",
            "FORCE_CPU_RENDER",
            # Бот запускается дочерним процессом из этого же процесса:
            # токен и ID должны быть в os.environ сразу после Save.
            "TG_BOT_TOKEN",
            "TG_ALLOWED_USER_IDS",
        ):
            if env_k in updates:
                os.environ[env_k] = updates[env_k]
        if "ZERNIO_API_KEY" in updates:
            from core import publisher
            with publisher._cache_lock:
                publisher._accounts_cache = None
        try:
            paths.configure()
        except paths.StorageError:
            pass
    return get_masked_settings(env_path)
