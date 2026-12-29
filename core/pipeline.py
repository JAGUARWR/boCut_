"""Headless-пайплайн нарезки: общий для десктопного UI и Telegram-бота.

Этапы: загрузка (или экономный VOD: звук -> фрагменты) -> Whisper ->
поиск моментов (локальный скоринг / Qwen / гибрид) -> привязка к целым
предложениям -> субтитры (фразы/караоке + ИИ-правка) -> потоковый рендер.

UI и бот передают сюда только JobConfig и колбэки; никакой логики нарезки
в интерфейсах не остаётся.
"""
from __future__ import annotations

import gc
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from core import ai, local_analyze, paths, processor, runtime, source_cache, splitter, time_range
from core.clip_edits import ClipEdits
from core.downloader import (
    DownloadCancelled,
    cut_local_section,
    download_audio,
    download_sections,
    download_video,
    probe_media_metadata,
)
from core.processor import (
    MAX_MUSIC_CLIP_DURATION,
    BannerSettings,
    Renderer,
    SplitSettings,
    detect_letterbox_crop,
    render_clips,
    retention_is_configured,
    safe_hook_y_position,
    safe_subtitle_margin_v,
    split_heights,
)
from core.transcriber import (
    SUBTITLE_FONTS,
    Word,
    build_karaoke_cues,
    group_words,
    phrases_to_events,
    transcribe_words,
    write_ass_events,
    write_ass_hook,
    write_ass_karaoke,
)

# Bounds used by the Studio clip editor.  Keeping these values in the shared
# pipeline module makes API validation and background rerenders agree while
# preserving the existing pipeline configuration format.
CLIP_BOUNDARY_ADJUST_LIMIT = 60.0
MIN_EDITABLE_CLIP_DURATION = 3.0

VIDEO_STREAM_MISSING_MSG = (
    "Скачанный файл не содержит видеодорожки (видеопотока) "
    "(возможно, Twitch/сайт отдал только аудио). "
    "Попробуйте другой формат или перекачайте источник."
)


class VideoStreamMissingError(RuntimeError):
    """После загрузки и одного жёсткого повтора в файле так и нет видео."""


def _ensure_downloaded_video(
    path: Path,
    *,
    ffprobe: str,
    log: Callable[[str], None],
    redownload_once: Callable[[], Path],
    label: str = "Видео",
) -> Path:
    if processor.has_video_stream(ffprobe, path):
        return path
    log(
        f"{label}: скачанный файл без видеодорожки — повторяю загрузку "
        "с жёстким видео-селектором (vcodec!=none)…"
    )
    retry_path = redownload_once()
    if processor.has_video_stream(ffprobe, retry_path):
        return retry_path
    raise VideoStreamMissingError(VIDEO_STREAM_MISSING_MSG)


def _ensure_video_segments(
    paths_list: list[Path],
    *,
    ffprobe: str,
    log: Callable[[str], None],
    redownload_once: Callable[[], list[Path]],
) -> list[Path]:
    def _bad() -> bool:
        return any(not processor.has_video_stream(ffprobe, p) for p in (paths_list or []))

    if not _bad():
        return paths_list
    log(
        "Скачанный фрагмент не содержит видеодорожки — повторяю загрузку "
        "с жёстким видео-селектором (vcodec!=none)…"
    )
    retry_paths = redownload_once()
    if any(not processor.has_video_stream(ffprobe, p) for p in (retry_paths or [])):
        raise VideoStreamMissingError(VIDEO_STREAM_MISSING_MSG)
    return retry_paths


def assign_random_clip_styles(metas: list[dict], *, fonts=None, rng=None) -> list[dict]:
    """Назначает каждому клипу батча свой случайный стиль текста.

    Стили сохраняются в `metas[i]["style_overrides"]`, откуда их забирают
    рендер субтитров и `studio/server/jobs.py` для записи в `clip.overrides`.
    """
    from core import style_randomizer

    styles = style_randomizer.pick_text_style_sequence(
        len(metas),
        rng=rng,
        fonts=style_randomizer.available_fonts(fonts or SUBTITLE_FONTS),
    )
    for meta, style in zip(metas, styles):
        meta["style_overrides"] = dict(style)
    return [dict(style) for style in styles]


def resolve_hook_text(*, hook_enabled: bool, manual_hook: str, candidate_hook: str) -> str:
    """Текст хука для рендера: выключенный тумблер всегда важнее AI-хука."""
    if not hook_enabled:
        return ""
    return str(manual_hook or candidate_hook or "").strip()


def build_hook_payload(config: Any, candidate_hook: str) -> dict | None:
    """Payload для ASS/рендера; None означает «хук не рисовать вообще»."""
    txt = resolve_hook_text(
        hook_enabled=bool(getattr(config, "hook_enabled", False)),
        manual_hook=str(getattr(config, "hook_text", "") or ""),
        candidate_hook=str(candidate_hook or ""),
    )
    if not txt:
        return None
    try:
        base_y = (
            float(config.hook_y_pct) * 1920.0 / 100.0
            if getattr(config, "hook_y_pct", None) is not None
            else float(config.hook_y)
        )
    except (TypeError, ValueError):
        base_y = float(getattr(config, "hook_y", 220) or 220)
    has_retention = retention_is_configured(
        bool(getattr(config, "retention_enabled", True)),
        getattr(config, "retention_preset", None),
        getattr(config, "retention_videos", None),
        getattr(config, "retention_video", None),
    )
    safe_y = safe_hook_y_position(
        getattr(config, "crop_mode", None),
        base_y,
        hook_font_size=config.hook_font_size or config.hook_size,
        split=getattr(config, "split", None),
        retention_video=has_retention,
    )
    if "hook_y_pct" in (getattr(getattr(config, "edits", None), "typography", None) or {}):
        safe_y = round(base_y)
    return {
        "enabled": True,
        "text": txt,
        "size": config.hook_font_size or config.hook_size,
        "font_size": config.hook_font_size or config.hook_size,
        "font_name": config.hook_font_name or config.sub_font or "Montserrat ExtraBold",
        "color": config.hook_text_color or config.hook_color,
        "text_color": config.hook_text_color or config.hook_color,
        "y": safe_y,
        "x_pct": config.hook_x_pct,
        "y_pct": round(safe_y * 100.0 / 1920.0, 3),
        "bg_style": config.hook_bg_style,
        "bg_color": config.hook_bg_color,
        "bg_opacity": config.hook_bg_opacity,
        "outline_width": config.hook_outline_width,
        "duration_sec": config.hook_duration_sec,
        "max_width_pct": config.hook_max_width_pct,
        "uppercase": config.hook_uppercase,
    }


@dataclass
class JobConfig:
    src: str
    mode: str = "local"                 # duration | timecodes | loudness | local | ai
    search_engine: str = "smart"        # smart (E5 смысл и хуки) | fast (классический)
    smart_fill_mode: str = "strict"     # strict (только сильные) | fill (добирать до лимита)
    clip_len: float = 45.0
    timecodes: str = ""
    range_start: float | None = None
    range_end: float | None = None
    crop_mode: str = "center"           # center | blur | auto | split | webcam_retention | webcam_blur
    banner: BannerSettings | None = None
    out_dir: Path = paths.OUTPUT_DIR
    subs_enabled: bool = False
    sub_model: str = "small"
    sub_lang: str | None = None
    ai_count: int = 5
    hybrid: bool = True
    ai_subs_mode: str = "Выкл"          # Выкл | Улучшение стиля | Коррекция ошибок
    glossary: str = ""
    sub_style: str = "Фразы"            # Фразы | Караоке
    sub_accent: str = "Жёлтый"
    sub_color: str = "#FFFFFF"
    sub_accent_color: str = ""
    sub_outline_color: str = "#000000"
    sub_outline_enabled: bool = True
    sub_highlight_enabled: bool = True
    sub_caps: bool = True
    sub_font: str | None = None
    sub_size: int | None = None
    sub_margin_v: int | None = None
    subtitle_y_pct: float | None = None   # None = авто по раскладке | 10..92
    overlay_image_path: str | None = None
    overlay_x: float = 0.5
    overlay_y: float = 0.65
    overlay_scale: float = 0.65
    overlay_start: float | None = None
    overlay_end: float | None = None
    hook_enabled: bool = False
    hook_text: str = ""
    hook_size: int = 64
    hook_color: str = "#FFFFFF"
    hook_y: int = 220
    hook_x_pct: float = 50.0
    hook_y_pct: float = 20.0
    hook_font_size: int = 58
    hook_font_name: str = "Montserrat ExtraBold"
    hook_text_color: str = "#FFFFFF"
    hook_bg_style: str = "dark_box"
    hook_bg_color: str = "#000000"
    hook_bg_opacity: float = 0.75
    hook_outline_width: int = 3
    hook_duration_sec: float = 3.5
    hook_max_width_pct: int = 84
    hook_uppercase: bool = False
    source_mode: str = "video"          # video | stream (экономный VOD)
    split: SplitSettings | None = None
    screen_region: tuple[float, float, float, float] | None = None
    auto_detect_webcam: bool = False    # автопоиск вебки до рендера в режиме split
    banner_mode: str = "loop"           # loop | timed (вставка с озвучкой)
    banner_min_clip_sec: float = 20.0
    banner_window_start: float = 10.0
    banner_window_end: float = 20.0
    banner_tolerance: float = 1.0
    banner_tail_guard: float = 3.0
    banner_duck_volume: float = 0.20
    banner_audio_volume: float = 1.0
    ffmpeg: str = ""
    ffprobe: str = ""
    encoder: str = "libx264"
    performance_mode: str = "auto"      # auto | balanced | quiet | max
    ffmpeg_threads: int = 0
    ffmpeg_preset: str | None = None
    below_normal: bool = False
    render_workers: int = 2
    whisper_device: str = "cpu"
    whisper_compute: str = "int8"
    whisper_threads: int = 0
    whisper_backend: str = "auto"
    ram_warning: str = ""
    retention_preset: str | None = None
    retention_video: str = ""
    retention_videos: list[str] = field(default_factory=list)
    retention_height_pct: int = 50
    retention_random_start: bool = False
    retention_enabled: bool = True
    randomize_style_per_clip: bool = False
    uniquify_mode: str = "off"
    audio_stream_index: int | None = None
    music_file: str | None = None
    music_volume: float = 0.25
    music_fade_out: bool = True
    hf_enabled: bool = True
    hf_subtitle_style: str = "pop"
    hf_hook_style: str = "punch"
    hf_ai_overlays: bool = False
    hf_progress_bar: bool = False
    hf_overlay_events: list[dict] | None = None
    hf_sfx_enabled: bool = True
    hf_sfx_volume: float = 0.20
    edits: ClipEdits = field(default_factory=ClipEdits, kw_only=True)
    movie_autocrop: bool = False
    movie_split_mode: str = "highlights"  # highlights | parts
    movie_part_len: float = 75.0
    movie_start_min: float = 0.0
    movie_start_part: int = 1
    movie_part_badge: bool = False
    part_badge_enabled: bool = False
    part_badge_y: int = 140
    part_badge_x_align: str = "center"
    part_badge_x: int | None = None
    part_badge_prefix: str = "Часть"
    part_start_number: int = 1
    movie_title: str = ""
    max_quality: str = "1080p"          # 720p | 1080p | max
    auto_vod_minutes: int = 25          # авто-переключение длинных видео (>N мин) в VOD-схему; 0 = выкл
    max_clips: int | None = None        # ограничить количество клипов за один запуск (None = все)
    clips_dir: Path | None = None       # подпапка clips/ для готовых .mp4 (если None -> out_dir)

    @property
    def is_url(self) -> bool:
        return self.src.lower().startswith(("http://", "https://"))


@dataclass
class JobResult:
    paths: list[Path]
    metas: list[dict]        # по клипу: index/start/end/duration/title/score
    temp_files: list[Path]   # скачанные исходники/аудио/фрагменты для очистки
    duration: float


def _release_gpu_memory() -> None:
    """Отпускает память Whisper/CUDA перед ONNX-воркером E5."""
    gc.collect()
    try:
        import torch  # noqa: F401 - опционально, в сборке обычно отсутствует

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _clamp_range_to_duration(
    start: float | None,
    end: float | None,
    duration: float,
    log: Callable[[str], None],
) -> tuple[float | None, float | None]:
    """Проверяет диапазон по длительности и клампит конец к концу видео."""
    if duration <= 0:
        return start, end
    if start is not None and start >= duration:
        raise ValueError(
            f"Начало диапазона ({time_range.format_time_value(start)}) "
            f"не меньше длительности видео ({time_range.format_time_value(duration)})"
        )
    if end is not None and end > duration:
        log(
            f"Конец диапазона ({time_range.format_time_value(end)}) больше видео "
            f"({time_range.format_time_value(duration)}) - обрезаю по концу видео."
        )
        end = duration
    return start, end


def _stream_range_plan(
    segments: list,
    duration: float,
    range_offset: float,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]], list]:
    """Возвращает (local_ranges, abs_ranges, localized_segments) для stream."""
    local_ranges = [
        (max(0.0, s.start - 2.0), min(duration, s.end + 2.0))
        for s in segments
    ]
    abs_ranges = [
        (range_offset + start, range_offset + end)
        for start, end in local_ranges
    ]
    localized = [
        splitter.Segment(
            max(0.0, s.start - local_start),
            max(0.2, s.end - local_start),
        )
        for s, (local_start, _local_end) in zip(segments, local_ranges)
    ]
    return local_ranges, abs_ranges, localized


def _section_range(config: JobConfig) -> tuple[float, float | None] | None:
    if config.range_start is None and config.range_end is None:
        return None
    start = max(0.0, float(config.range_start or 0.0))
    end = config.range_end
    if end is None:
        # Открытый интервал до конца источника; downloader сам превращает
        # None в "inf" для CLI/Python download_ranges.
        return start, None
    return start, float(end)


def _music_active(config_or_cfg: Any) -> bool:
    raw = getattr(config_or_cfg, "music_file", None)
    if raw is None and isinstance(config_or_cfg, dict):
        raw = config_or_cfg.get("music_file")
    return bool(str(raw or "").strip())


def _ai_clip_duration_bounds(clip_len: float, *, has_music: bool = False) -> tuple[int, int]:
    """Диапазон длительности AI-момента вокруг целевой длины клипа.

    Для целевых 45 с это 30-60 с; для коротких клипов минимум не ниже 20 с,
    максимум не ниже 60 с. С фоновой музыкой максимум и минимум поджимаются
    до 59 с, чтобы ролик не попал под блокировку YouTube за авторские права.
    """
    try:
        target = float(clip_len)
    except (TypeError, ValueError):
        target = 45.0
    target = max(15.0, min(180.0, target))
    if has_music:
        target = min(target, MAX_MUSIC_CLIP_DURATION)
    min_duration = max(20, int(round(target * 2 / 3)))
    max_duration = max(60, int(round(target * 4 / 3)))
    if has_music:
        max_duration = min(max_duration, int(MAX_MUSIC_CLIP_DURATION))
        min_duration = min(min_duration, max_duration)
    return min_duration, max(min_duration, max_duration)


def _find_moment_candidates(
    words: list,
    duration: float,
    config: JobConfig,
    video_path: Path,
    *,
    on_progress: Callable[[str, float | None], None],
    log: Callable[[str], None],
    cancel_event=None,
) -> tuple[list, bool]:
    """E5-поиск моментов с живым прогрессом и автоматическим фолбэком.

    Любая ошибка E5 (нет модели, OOM, таймаут, битый ONNX) не должна оставлять
    задачу на 50%: логируем причину и переходим на быстрый локальный поиск.
    """
    candidates: list = []
    used_smart = False
    music_active = _music_active(config)
    engine = str(getattr(config, "search_engine", "smart") or "smart").lower()
    batch_limit = int(getattr(config, "max_clips", None) or 0)
    count = min(config.ai_count, batch_limit) if batch_limit > 0 else config.ai_count

    def _cap_candidates(items: list) -> list:
        if not music_active:
            return items
        for cand in items:
            start = float(getattr(cand, "start", 0.0))
            end = float(getattr(cand, "end", start))
            if end - start > MAX_MUSIC_CLIP_DURATION + 1e-6:
                cand.end = round(start + MAX_MUSIC_CLIP_DURATION, 3)
            parts = getattr(cand, "parts", None)
            if isinstance(parts, dict):
                bounds = parts.get("render_bounds")
                if isinstance(bounds, (tuple, list)) and len(bounds) == 2:
                    b_start = float(bounds[0])
                    b_end = float(bounds[1])
                    if b_end - b_start > MAX_MUSIC_CLIP_DURATION + 1e-6:
                        parts["render_bounds"] = (
                            b_start,
                            round(b_start + MAX_MUSIC_CLIP_DURATION, 3),
                        )
        return items

    if engine == "ai":
        if cancel_event is not None and cancel_event.is_set():
            raise runtime.CancelledError("Умный поиск отменён пользователем")
        log("[50%] Whisper завершён, освобождаю память…")
        _release_gpu_memory()
        on_progress("AI-отбор моментов (Gemini)…", 0.5)
        log("[50%] AI-отбор моментов через Gemini...")
        from core import ai_assistant

        sentences = local_analyze.build_sentences(words)
        segments = [
            {"start": item["start"], "end": item["end"], "text": item["text"]}
            for item in sentences
        ]
        try:
            min_duration, max_duration = _ai_clip_duration_bounds(
                config.clip_len, has_music=music_active
            )
            ai_kwargs: dict[str, Any] = {
                "num_clips": config.ai_count,
                "min_duration": min_duration,
                "max_duration": max_duration,
                "style": "яркие вирусные моменты для Shorts/Reels",
            }
            if music_active:
                ai_kwargs["music"] = True
            result = ai_assistant.select_moments_with_ai(segments, **ai_kwargs)
        except ai_assistant.AIAssistantError as exc:
            status = int(getattr(exc, "status", 0) or 0)
            log(f"[50%] AI-отбор не удался: {exc}")
            if status == 429:
                raise RuntimeError(str(exc)) from exc
            raise RuntimeError(f"AI-отбор моментов недоступен: {exc}") from exc

        if cancel_event is not None and cancel_event.is_set():
            raise runtime.CancelledError("Умный поиск отменён пользователем")

        moments = result.get("moments") or []
        if not moments:
            raise RuntimeError(
                "AI-отбор не вернул ни одного момента. Попробуйте другой ролик "
                "или переключите поиск моментов на локальный E5."
            )

        for idx, moment in enumerate(moments):
            start = float(moment["start"])
            end = float(moment["end"])
            if music_active and end - start > MAX_MUSIC_CLIP_DURATION:
                end = round(start + MAX_MUSIC_CLIP_DURATION, 3)
            text = " ".join(
                w.text for w in words if w.start < end and w.end > start
            )[:1500]
            candidates.append(
                local_analyze.Candidate(
                    start=start,
                    end=end,
                    score=float(moment.get("score") or 50.0),
                    parts={"engine": "ai", "reason": str(moment.get("reason") or "")},
                    title=str(moment.get("title") or f"Момент {idx + 1}"),
                    text=text,
                    hook_text=str(moment.get("hook") or ""),
                )
            )

        if 0 < count < len(candidates):
            strongest = sorted(candidates, key=lambda c: -c.score)[:count]
            candidates = sorted(strongest, key=lambda c: c.start)
        remaining = result.get("remaining")
        limit = result.get("limit") or 12
        log(
            f"[60%] AI-отбор завершён: {len(candidates)} моментов, "
            f"осталось {remaining} из {limit} запросов"
        )
        on_progress("Моменты найдены (AI)…", 0.6)
        return _cap_candidates(candidates), True

    target = max(15.0, min(120.0, float(config.clip_len)))
    if music_active:
        target = min(target, MAX_MUSIC_CLIP_DURATION)
    minimum = max(10.0, target * .45)
    maximum = target * 1.45
    if music_active:
        maximum = min(maximum, MAX_MUSIC_CLIP_DURATION)
        minimum = min(minimum, maximum)
    fill_mode = getattr(config, "smart_fill_mode", "strict")
    if engine == "smart":
        log("[50%] Whisper завершён, освобождаю память…")
        _release_gpu_memory()
        on_progress("Умный поиск моментов (смысл и хуки E5)…", 0.5)
        log("Моменты: запускаю умный поиск E5…")
        try:
            from core import smart_cutter

            smart_kwargs: dict[str, Any] = {
                "count": count,
                "min_len": minimum,
                "max_len": maximum,
                "target_len": target,
                "source_mode": config.source_mode,
                "smart_fill_mode": fill_mode,
                "media": video_path,
                "log": log,
                "progress": lambda frac: on_progress(
                    "Умный поиск моментов (E5)…",
                    0.5 + 0.1 * max(0.0, min(1.0, float(frac))),
                ),
                "cancel_event": cancel_event,
            }
            if music_active:
                smart_kwargs["music"] = True
            candidates = smart_cutter.find_smart_clips(words, duration, **smart_kwargs)
            if candidates:
                used_smart = True
                on_progress("Моменты найдены (E5)…", 0.6)
                log(f"[60%] E5 завершён, выбрано {len(candidates)} моментов")
        except runtime.CancelledError:
            raise
        except Exception as exc:
            log(f"Умный поиск E5 недоступен ({exc}) — переключаюсь на быстрый поиск…")
            candidates = []

    if not candidates:
        on_progress("Локальный автопоиск моментов…", 0.5)
        local_kwargs: dict[str, Any] = {
            "count": count,
            "media": video_path,
            "min_dur": minimum,
            "max_dur": maximum,
            "target_dur": target,
            "strict": engine == "smart" and fill_mode != "fill",
            "log": log,
            "cancel_event": cancel_event,
        }
        if music_active:
            local_kwargs["music"] = True
        candidates = local_analyze.find_local(words, duration, **local_kwargs)
    return _cap_candidates(candidates), used_smart


def _is_in_source_cache(path: Path) -> bool:
    try:
        return Path(path).resolve(strict=False).is_relative_to(
            source_cache.source_cache_dir().resolve(strict=False)
        )
    except OSError:
        return False


def _run_job_impl(
    config: JobConfig,
    on_progress: Callable[[str, float | None], None] | None = None,
    on_clip_done: Callable[[dict, Path], None] | None = None,
    cancel_event=None,
    log: Callable[[str], None] | None = None,
    renderer: Renderer | None = None,
    on_plan_ready: Callable[[Path, list[dict], list, list, list[Path] | None], None] | None = None,
    on_webcam_detected: Callable[[tuple[float, float, float, float]], None] | None = None,
    checkpoint: dict | None = None,
    on_checkpoint: Callable[[dict], None] | None = None,
    work_dir: Path | None = None,
    skip_existing_clips: bool = False,
    register_process: Callable | None = None,
    unregister_process: Callable | None = None,
) -> JobResult:
    """on_progress(stage, fraction): fraction None = неопределённый прогресс.

    on_clip_done(meta, path) вызывается из потока рендера по мере готовности.
    """
    log = log or (lambda _msg: None)
    on_progress = on_progress or (lambda _stage, _fraction: None)
    if getattr(config, "banner", None) is not None and not Path(config.banner.path).is_file():
        log(f"Баннер не найден ({Path(config.banner.path).name}) — рендер без баннера")
        config = replace(config, banner=None)
    if getattr(config, "music_file", None):
        if paths.resolve_music_path(str(config.music_file).strip(), must_exist=True) is None:
            log(f"Фоновая музыка «{config.music_file}» не найдена — рендер без музыки")
            config = replace(config, music_file=None)
    cp = dict(checkpoint or {})
    cfg_range = (config.range_start, config.range_end)
    range_active = config.range_start is not None or config.range_end is not None
    if cp and (cp.get("range_start"), cp.get("range_end")) != cfg_range:
        # Чекпоинт от другого временного отрезка не должен подхватываться.
        cp.clear()
    if cp or range_active:
        cp["range_start"] = config.range_start
        cp["range_end"] = config.range_end

    def _emit_cp(**updates) -> None:
        cp.update(updates)
        if on_checkpoint is not None:
            on_checkpoint(dict(cp))

    # Подсказки о медленном HyperFrames-рендере относятся к текущему запуску.
    _emit_cp(hyperframes_stats=[], slow_motion_hint=None)

    job_temp = Path(work_dir) if work_dir is not None else paths.TEMP_DIR
    job_temp.mkdir(parents=True, exist_ok=True)
    temp_files: list[Path] = []
    log(
        f"Профиль [{config.performance_mode}]: видео={config.encoder}"
        + (f" (-threads {config.ffmpeg_threads})" if config.ffmpeg_threads > 0 else "")
        + f", речь={config.whisper_device}/{config.whisper_compute}"
    )
    ffmpeg_dir = Path(config.ffmpeg).parent
    src = config.src
    effective_source_mode = str(cp.get("effective_source_mode") or config.source_mode)

    cached_media_raw = str(cp.get("media_path") or "").strip() if cp.get("downloaded") else ""
    cached_media = Path(cached_media_raw) if cached_media_raw else None
    if (
        config.is_url
        and effective_source_mode == "video"
        and int(config.auto_vod_minutes or 0) > 0
        and not cp.get("downloaded")
    ):
        on_progress("Проверка длительности видео…", 0.01)
        try:
            probe_meta = probe_media_metadata(src, timeout=10.0)
        except Exception:
            probe_meta = {}
        probe_dur = float(probe_meta.get("duration") or 0.0)
        threshold_min = int(config.auto_vod_minutes)
        if probe_dur > float(threshold_min) * 60.0:
            effective_source_mode = "stream"
            _emit_cp(effective_source_mode="stream")
            log(f"Видео длиннее {threshold_min} мин — включён быстрый режим (качаем только звук и нужные моменты)")

    media_timeline = str(
        cp.get("media_timeline") or cp.get("source_timeline") or ""
    ).strip() or ("section_local" if cp.get("range_trimmed") else "full_source")
    if (
        config.is_url
        and cached_media is not None
        and cached_media.is_file()
        and not cached_media.name.endswith((".part", ".ytdl"))
        and cached_media.stat().st_size > 0
    ):
        video_path = cached_media
        if not _is_in_source_cache(video_path):
            temp_files.append(video_path)
        log(f"Чекпоинт: исходник найден на диске ({video_path.name}), пропускаю скачивание")
        on_progress("Исходник найден на диске…", 0.2)
    elif config.is_url and effective_source_mode == "stream":
        # Экономный VOD-пайплайн: шаг 1 - только звук для анализа.
        on_progress("Скачивание аудио…", 0.02)
        section_range = _section_range(config)
        media_timeline = "full_source"
        try:
            video_path = download_audio(
                src, job_temp, ffmpeg_dir,
                log=log, cancel_event=cancel_event,
                status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.18),
                register_process=register_process,
                unregister_process=unregister_process,
                section_range=section_range,
            )
            media_timeline = "section_local" if section_range is not None else "full_source"
        except DownloadCancelled:
            raise
        except Exception as exc:
            if section_range is None:
                raise
            log(f"Не удалось скачать только диапазон аудио ({exc}); качаю целиком и режу через FFmpeg.")
            video_path = download_audio(
                src, job_temp, ffmpeg_dir,
                log=log, cancel_event=cancel_event,
                status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.15),
                register_process=register_process,
                unregister_process=unregister_process,
            )
            cut_path = job_temp / "range_audio.m4a"
            video_path = cut_local_section(
                video_path, cut_path, config.range_start or 0.0, config.range_end, ffmpeg_dir,
                audio_only=True,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
            )
            media_timeline = "section_local"
        if section_range is not None and config.range_end is not None:
            actual = splitter.probe_duration(config.ffprobe, video_path)
            expected = float(config.range_end) - float(config.range_start or 0.0)
            if actual > expected + 30.0:
                trim_start = 0.0 if media_timeline == "section_local" else float(config.range_start or 0.0)
                trim_end = expected if media_timeline == "section_local" else float(config.range_end)
                log(
                    "yt-dlp вернул аудио длиннее секции — обрезаю FFmpeg "
                    f"({media_timeline}, {trim_start:.1f}-{trim_end:.1f})"
                )
                video_path = cut_local_section(
                    video_path, job_temp / "range_audio_trim.m4a",
                    trim_start, trim_end, ffmpeg_dir,
                    audio_only=True,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                )
                media_timeline = "section_local"
        temp_files.append(video_path)
        _emit_cp(
            downloaded=True,
            media_path=str(video_path),
            effective_source_mode=effective_source_mode,
            range_trimmed=bool(range_active),
            media_timeline=media_timeline,
        )
        log(f"Аудио стрима сохранено: {video_path}")
    elif config.is_url:
        on_progress("Скачивание видео…", 0.02)
        section_range = _section_range(config)
        media_timeline = "full_source"

        def _download_main_video(force_video: bool = False) -> Path:
            extra: dict[str, Any] = {}
            if force_video:
                extra["force_video_selector"] = True
            return download_video(
                src, job_temp, ffmpeg_dir,
                log=log, cancel_event=cancel_event,
                status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.18),
                register_process=register_process,
                unregister_process=unregister_process,
                max_quality=config.max_quality,
                use_cache=(not range_active and not force_video),
                section_range=section_range,
                **extra,
            )

        try:
            video_path = _download_main_video(False)
            video_path = _ensure_downloaded_video(
                video_path,
                ffprobe=config.ffprobe,
                log=log,
                label="Скачанное видео",
                redownload_once=lambda: _download_main_video(True),
            )
            media_timeline = "section_local" if section_range is not None else "full_source"
        except DownloadCancelled:
            raise
        except VideoStreamMissingError:
            raise
        except Exception as exc:
            if section_range is None:
                raise
            log(f"Не удалось скачать секцию видео ({exc}); качаю целиком и режу через FFmpeg.")

            def _download_fallback_video(force_video: bool = False) -> Path:
                extra: dict[str, Any] = {}
                if force_video:
                    extra["force_video_selector"] = True
                return download_video(
                    src, job_temp, ffmpeg_dir,
                    log=log, cancel_event=cancel_event,
                    status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.15),
                    register_process=register_process,
                    unregister_process=unregister_process,
                    max_quality=config.max_quality,
                    use_cache=False,
                    **extra,
                )

            video_path = _download_fallback_video(False)
            video_path = _ensure_downloaded_video(
                video_path,
                ffprobe=config.ffprobe,
                log=log,
                label="Резервное видео",
                redownload_once=lambda: _download_fallback_video(True),
            )
            cut_path = job_temp / "range_video.mp4"
            video_path = cut_local_section(
                video_path, cut_path, config.range_start or 0.0, config.range_end, ffmpeg_dir,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
            )
            media_timeline = "section_local"
        if section_range is not None and config.range_end is not None:
            actual = splitter.probe_duration(config.ffprobe, video_path)
            expected = float(config.range_end) - float(config.range_start or 0.0)
            if actual > expected + 30.0:
                trim_start = 0.0 if media_timeline == "section_local" else float(config.range_start or 0.0)
                trim_end = expected if media_timeline == "section_local" else float(config.range_end)
                log(
                    "yt-dlp вернул видео длиннее секции — обрезаю FFmpeg "
                    f"({media_timeline}, {trim_start:.1f}-{trim_end:.1f})"
                )
                video_path = cut_local_section(
                    video_path, job_temp / "range_video_trim.mp4",
                    trim_start, trim_end, ffmpeg_dir,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                )
                media_timeline = "section_local"
        cache_key = source_cache.canonical_source_key(src)
        if not _is_in_source_cache(video_path):
            temp_files.append(video_path)
        _emit_cp(
            downloaded=True,
            media_path=str(video_path),
            source_cache_key=cache_key,
            effective_source_mode=effective_source_mode,
            range_trimmed=bool(range_active),
            media_timeline=media_timeline,
        )
        log(f"Видео сохранено: {video_path}")
    else:
        video_path = Path(src)
        media_timeline = "full_source"
        if range_active:
            try:
                src_duration = splitter.probe_duration(config.ffprobe, video_path)
            except Exception:
                src_duration = 0.0
            config.range_start, config.range_end = _clamp_range_to_duration(
                config.range_start, config.range_end, src_duration, log
            )
            cp["range_end"] = config.range_end
            cut_path = job_temp / "range_local.mp4"
            video_path = cut_local_section(
                video_path, cut_path, config.range_start or 0.0, config.range_end, ffmpeg_dir,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
            )
            temp_files.append(video_path)
            media_timeline = "section_local"
            log(f"Вырезан диапазон {time_range.format_time_value(config.range_start)}"
                f" – {time_range.format_time_value(config.range_end) or 'конец'}")
        _emit_cp(
            downloaded=True,
            media_path=str(video_path),
            range_trimmed=bool(range_active),
            media_timeline=media_timeline,
        )

    on_progress("Анализ видео…", 0.2)
    duration = splitter.probe_duration(config.ffprobe, video_path)

    ai.load_config()  # инициализация AI-окружения; возвращаемый конфиг здесь не нужен
    events = None
    words = None
    candidates = []
    music_active = _music_active(config)
    clip_len_eff = (
        min(float(config.clip_len), MAX_MUSIC_CLIP_DURATION)
        if music_active else float(config.clip_len)
    )
    movie_part_len_eff = (
        min(float(config.movie_part_len), MAX_MUSIC_CLIP_DURATION)
        if music_active else float(config.movie_part_len)
    )
    if music_active and (
        float(config.movie_part_len) > MAX_MUSIC_CLIP_DURATION
        or float(config.clip_len) > MAX_MUSIC_CLIP_DURATION
    ):
        log(f"Фоновая музыка активна: длительность клипа ограничена {MAX_MUSIC_CLIP_DURATION:.0f} с")
    is_movies = config.source_mode == "movies"
    is_movie_parts = is_movies and config.movie_split_mode == "parts"
    hf_ready = False
    if bool(getattr(config, "hf_enabled", True)):
        try:
            from core import hyperframes_manager

            hf_ready = bool(hyperframes_manager.is_ready())
            if not hf_ready:
                log(
                    "Моушн-графика HyperFrames не готова (установите модуль и "
                    "проверьте Edge/Chrome) — рендер с обычными субтитрами"
                )
        except Exception as exc:
            log(f"Моушн-графика HyperFrames недоступна ({exc}) — обычный рендер")
            hf_ready = False
    needs_transcribe = config.subs_enabled or ((not is_movie_parts) and config.mode in ("ai", "local"))
    whisper_src = video_path
    # Автоплашки используют речь, даже если пользователь скрыл слой субтитров.
    motion_only = False
    if not needs_transcribe and hf_ready and config.hf_ai_overlays and config.hf_overlay_events is None:
        from core.processor import has_audio_stream

        motion_only = has_audio_stream(config.ffprobe, video_path, config.audio_stream_index)
    if needs_transcribe or motion_only:
        if config.audio_stream_index is not None and config.audio_stream_index > 0:
            saved_wav = str(cp.get("whisper_audio_path") or "").strip()
            if saved_wav and Path(saved_wav).is_file() and Path(saved_wav).stat().st_size > 100:
                whisper_src = Path(saved_wav)
            else:
                on_progress(f"Извлечение аудиодорожки #{config.audio_stream_index + 1}…", 0.22)
                log(f"Извлекаю аудиодорожку #{config.audio_stream_index + 1} напрямую без копирования видео…")
                whisper_src = splitter.extract_audio_track_for_whisper(
                    config.ffmpeg,
                    video_path,
                    config.audio_stream_index,
                    job_temp / f"track_{int(config.audio_stream_index)}.wav",
                )
                _emit_cp(whisper_audio_path=str(whisper_src))

        loaded_words: list[Word] | None = None
        if cp.get("transcribed"):
            tpath_raw = str(cp.get("transcript_path") or "").strip()
            raw_words_data = None
            if tpath_raw and Path(tpath_raw).is_file():
                try:
                    raw_words_data = json.loads(Path(tpath_raw).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raw_words_data = None
            if not raw_words_data and isinstance(cp.get("words"), list):
                raw_words_data = cp.get("words")
            if isinstance(raw_words_data, list):
                loaded_words = [
                    Word(
                        float(w["start"]),
                        float(w["end"]),
                        str(w["word"]),
                        hidden=bool(w.get("hidden")),
                        censored=bool(w.get("censored")),
                    )
                    for w in raw_words_data
                    if isinstance(w, dict) and str(w.get("word") or "").strip()
                ]
        if loaded_words is not None:
            words = loaded_words
            events = phrases_to_events(group_words(words))
            log(f"Чекпоинт: транскрибация загружена ({len(words)} слов), пропускаю Whisper")
            on_progress("Транскрибация загружена из чекпоинта", 0.5)
        else:
            cached_words_data = None
            cache_key_tr = (
                str(cp.get("source_cache_key") or "").strip()
                or (source_cache.canonical_source_key(src) if config.is_url else "")
            )
            if range_active:
                cache_key_tr = ""
            if config.is_url and effective_source_mode != "stream" and cache_key_tr:
                cached_words_data = source_cache.load_cached_transcript(
                    cache_key_tr, config.sub_model, config.sub_lang
                )
            if isinstance(cached_words_data, list):
                words = [
                    Word(
                        float(w["start"]),
                        float(w["end"]),
                        str(w["word"]),
                        hidden=bool(w.get("hidden")),
                        censored=bool(w.get("censored")),
                    )
                    for w in cached_words_data
                    if isinstance(w, dict) and str(w.get("word") or "").strip()
                ]
                events = phrases_to_events(group_words(words))
                tpath = job_temp / "transcript.json"
                tpath.write_text(json.dumps(cached_words_data, ensure_ascii=False), encoding="utf-8")
                _emit_cp(transcribed=True, transcript_path=str(tpath), words=cached_words_data)
                log(f"Транскрипция найдена в кэше — распознавание пропущено ({len(words)} слов)")
                on_progress("Транскрипция загружена из кэша", 0.5)
            else:
                if config.ram_warning and config.sub_model == "large-v3":
                    log(f"⚠️ {config.ram_warning} Модель large-v3 может вызвать нехватку памяти.")
                on_progress("Транскрибация речи…", 0.25)
                try:
                    words = transcribe_words(
                        whisper_src, config.sub_model, config.sub_lang,
                        log=log, cancel_event=cancel_event, duration=duration,
                        progress=lambda msg, f: on_progress(msg, 0.25 + f * 0.25),
                        device=config.whisper_device,
                        compute_type=config.whisper_compute,
                        cpu_threads=config.whisper_threads,
                        whisper_backend=getattr(config, "whisper_backend", "auto"),
                        register_process=register_process,
                        unregister_process=unregister_process,
                    )
                except runtime.CancelledError:
                    raise
                except Exception as exc:
                    if not motion_only:
                        raise
                    log(f"Нет расшифровки для автоплашек ({type(exc).__name__})")
                    words = []
                events = phrases_to_events(group_words(words))
                tpath = job_temp / "transcript.json"
                words_payload = [
                    {"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                    for w in words
                ]
                if words or not motion_only:
                    tpath.write_text(json.dumps(words_payload, ensure_ascii=False), encoding="utf-8")
                    if config.is_url and effective_source_mode != "stream" and cache_key_tr:
                        source_cache.save_cached_transcript(
                            cache_key_tr, config.sub_model, config.sub_lang, words_payload
                        )
                    _emit_cp(transcribed=True, transcript_path=str(tpath), words=words_payload)

    titles: list[tuple[str, float | None]] = []
    badges: list[str] = []
    saved_plan = cp.get("segments_plan") if cp.get("segments_ready") else None
    if isinstance(saved_plan, list) and len(saved_plan) > 0:
        segments = [splitter.Segment(float(item["start"]), float(item["end"])) for item in saved_plan]
        titles = [(str(item.get("title") or ""), item.get("score")) for item in saved_plan]
        badges = [str(item.get("badge") or "") for item in saved_plan]
        log(f"Чекпоинт: найдены выбранные моменты ({len(segments)} шт.), пропускаю поиск")
    else:
        used_smart = False
        if is_movie_parts:
            movie_name = (config.movie_title or Path(src).stem).strip()
            start_num = max(1, int(config.part_start_number or config.movie_start_part or 1))
            prefix = (config.part_badge_prefix or "Часть").strip() or "Часть"
            badge_on = bool(config.part_badge_enabled is True)
            parts = splitter.build_movie_parts(
                duration,
                part_len=movie_part_len_eff,
                start_minute=config.movie_start_min,
                start_part=start_num,
                movie_title=movie_name,
            )
            segments = [p["segment"] for p in parts]
            titles = [(p["title"], None) for p in parts]
            badges = [
                (
                    {
                        "enabled": True,
                        "text": f"{prefix} {start_num + i}",
                        "y": config.part_badge_y,
                        "x_align": config.part_badge_x_align,
                        "x": config.part_badge_x,
                    }
                    if badge_on
                    else ""
                )
                for i, p in enumerate(parts)
            ]
        elif config.mode == "duration":
            segments = splitter.equal_segments(duration, clip_len_eff)
        elif config.mode == "timecodes":
            segments = splitter.parse_timecodes(config.timecodes)
            beyond = [s for s in segments if s.end > duration + 0.5]
            if beyond:
                raise ValueError(
                    f"таймкоды выходят за пределы видео ({splitter.format_ts(duration)})")
        elif config.mode == "loudness":
            log("Поиск пауз по громкости (silencedetect)…")
            segments = splitter.loudness_segments(
                config.ffmpeg, config.ffprobe, video_path, clip_len_eff)
        else:
            if not words:
                raise ValueError("В видео не распознана речь — автопоиск невозможен, выберите нарезку по длине")
            candidates, used_smart = _find_moment_candidates(
                words,
                duration,
                config,
                whisper_src,
                on_progress=on_progress,
                log=log,
                cancel_event=cancel_event,
            )
            if not candidates:
                raise ValueError("Не нашлось связных фрагментов. Попробуйте режим по длительности.")
            for c in candidates:
                log(f"Момент: {splitter.format_ts(c.start)} - "
                    f"{splitter.format_ts(c.end)} score={c.score:.2f} {c.title}")
            segments = [c.segment for c in candidates]
            titles = [(c.title, c.score) for c in candidates]
        if not is_movie_parts and not used_smart and words and config.mode in ("local", "ai"):
            # New local candidates already have handles limited to the gaps
            # around their words. Keep legacy snapping for external candidates.
            sents = None
            for i, candidate in enumerate(candidates):
                bounds = (getattr(candidate, "parts", None) or {}).get("render_bounds")
                if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
                    if sents is None:
                        sents = local_analyze.build_sentences(words)
                    bounds = local_analyze.snap_to_sentences(segments[i].start, segments[i].end, sents, duration)
                segments[i] = splitter.Segment(*bounds)
        if config.max_clips and int(config.max_clips) > 0 and len(segments) > int(config.max_clips):
            limit = int(config.max_clips)
            log(f"Ограничение партии: беру первые {limit} из {len(segments)} клипов")
            segments = segments[:limit]
            if titles:
                titles = titles[:limit]
            if badges:
                badges = badges[:limit]
        _emit_cp(
            segments_ready=True,
            segments_plan=[
                {
                    "start": round(s.start, 3),
                    "end": round(s.end, 3),
                    "title": titles[i][0] if i < len(titles) else "",
                    "score": titles[i][1] if i < len(titles) else None,
                    "score_scale": 100 if candidates else None,
                    "hook_text": getattr(candidates[i], "hook_text", "") if i < len(candidates) else "",
                    "reason": (
                        str(candidates[i].parts.get("reason", ""))
                        if candidates and i < len(candidates) and isinstance(getattr(candidates[i], "parts", None), dict)
                        else ""
                    ),
                    "badge": (badges[i]["text"] if isinstance(badges[i], dict) else badges[i]) if i < len(badges) else "",
                }
                for i, s in enumerate(segments)
            ],
        )
    log(f"Длительность: {splitter.format_ts(duration)}, клипов: {len(segments)}")
    if music_active:
        limited_segments: list = []
        for idx, seg in enumerate(segments):
            if seg.duration > MAX_MUSIC_CLIP_DURATION + 1e-6:
                seg = splitter.Segment(seg.start, round(seg.start + MAX_MUSIC_CLIP_DURATION, 3))
                log(
                    f"Клип {idx + 1}: фоновая музыка — длительность ограничена "
                    f"{MAX_MUSIC_CLIP_DURATION:.0f} с"
                )
            limited_segments.append(seg)
        segments = limited_segments

    def excerpt(seg) -> str:
        if not words:
            return ""
        return " ".join(w.text for w in words
                        if w.start < seg.end and w.end > seg.start)[:1500]

    plan = cp.get("segments_plan") or [{} for _ in segments]
    metas = [
        {"index": i, "start": s.start, "end": s.end, "duration": s.duration,
         "title": titles[i][0] if i < len(titles) else "",
         "score": titles[i][1] if i < len(titles) else None,
         "top_badge": badges[i] if i < len(badges) else "",
         "reason": str(plan[i].get("reason") or ""),
         "hook_text": (
             plan[i].get("hook_text")
             or getattr(s, "hook_text", "")
             or (local_analyze.extract_hook_text_heuristic(excerpt(s)) if config.hook_enabled else "")
         ),
         "text": excerpt(s)}
        for i, s in enumerate(segments)
    ]
    if config.randomize_style_per_clip:
        styles = assign_random_clip_styles(metas, fonts=SUBTITLE_FONTS)
        log(f"Случайные стили текста: подготовлено {len(styles)} уникальных стил(я/ей) для клипов")

    timed_plans = None
    if config.banner is not None and config.banner_mode == "timed":
        # Планы в шкале клипа: считаем до ремапа стрим-фрагментов (длина та же).
        from core import processor
        ffprobe = config.ffprobe or str(Path(config.ffmpeg).with_name("ffprobe.exe"))
        banner_duration, _has_audio = processor.probe_banner_media(ffprobe, config.banner.path)
        if banner_duration <= 0:
            # PNG/JPG/WebP не имеют длительности — окно вставки по умолчанию 3 с.
            banner_duration = 3.0
        timed_plans = []
        for i, s in enumerate(segments):
            local_words = None
            if words:
                local_words = [(w.start - s.start, w.end - s.start) for w in words
                               if w.start < s.end and w.end > s.start]
            window, reason = processor.resolve_banner_window(
                s.duration, banner_duration, local_words, config.banner,
                min_clip=config.banner_min_clip_sec,
                window_start=config.banner_window_start,
                window_end=config.banner_window_end,
                tolerance=config.banner_tolerance,
                tail_guard=config.banner_tail_guard)
            metas[i]["banner_window"] = window
            metas[i]["banner_reason"] = reason
            if window is None:
                log(f"Клип {i + 1}: вставка баннера пропущена ({reason})")
            else:
                log(f"Клип {i + 1}: вставка баннера {window[0]:.1f}-{window[1]:.1f} с")
            timed_plans.append(window)

    subtitle_paths = None
    fonts_dir = None
    # В сплите с вебкой снизу текст поднимаем над стыком зон,
    # иначе safe zone соцсетей попадает прямо на лицо стримера.
    if config.sub_margin_v is not None:
        margin_v = int(config.sub_margin_v)
    else:
        margin_v = 400
        if config.split is not None and not config.split.cam_top:
            _, h_scr = split_heights(config.split.cam_pct)
            margin_v = 1920 - h_scr + 30
    margin_v = safe_subtitle_margin_v(
        config.crop_mode,
        margin_v,
        split=config.split,
        retention_video=retention_is_configured(
            config.retention_enabled,
            config.retention_preset,
            config.retention_videos,
            config.retention_video,
        ),
        font_size=int(
            config.sub_size
            or (96 if config.sub_style == "Караоке" else 72)
        ),
    )
    def _hook_for_clip(idx: int) -> dict | None:
        candidate_hook = str(metas[idx].get("hook_text") or "").strip()
        return build_hook_payload(config, candidate_hook)

    if config.hook_enabled and str(config.hook_font_name or "").lower().startswith("montserrat"):
        fonts_dir = runtime.fonts_dir()
    if config.subs_enabled and words:
        subs_dir = job_temp / "subs"

        def _seg_words_and_end(seg_idx: int, seg) -> tuple[list[Word], float]:
            if (
                config.banner is not None
                and getattr(config.banner, "pause_video", False)
                and timed_plans is not None
                and seg_idx < len(timed_plans)
                and timed_plans[seg_idx] is not None
            ):
                t_ins_rel, t_end_rel = timed_plans[seg_idx]
                pause_dur = max(0.0, float(t_end_rel) - float(t_ins_rel))
                ins_abs = seg.start + float(t_ins_rel)
                out_w: list[Word] = []
                for w in words:
                    if w.start >= ins_abs:
                        out_w.append(
                            Word(
                                round(w.start + pause_dur, 3),
                                round(w.end + pause_dur, 3),
                                w.text,
                                hidden=w.hidden,
                                censored=w.censored,
                            )
                        )
                    elif w.end > ins_abs:
                        out_w.append(
                            Word(
                                w.start,
                                round(max(w.start + 0.05, ins_abs), 3),
                                w.text,
                                hidden=w.hidden,
                                censored=w.censored,
                            )
                        )
                    else:
                        out_w.append(w)
                return out_w, seg.end + pause_dur
            return words, seg.end

        if config.sub_style == "Караоке":
            karaoke_font = config.sub_font or "Montserrat ExtraBold"
            if karaoke_font == "Montserrat ExtraBold":
                fonts_dir = runtime.fonts_dir()
            subtitle_paths = []
            for i, s in enumerate(segments):
                st = metas[i].get("style_overrides") or {}
                clip_font = str(st.get("sub_font") or karaoke_font)
                if clip_font == "Montserrat ExtraBold":
                    fonts_dir = runtime.fonts_dir()
                seg_words, eff_end = _seg_words_and_end(i, s)
                cues = build_karaoke_cues(seg_words, s.start, eff_end)
                badge_i = (badges[i] if i < len(badges) else "") or None
                subtitle_paths.append(write_ass_karaoke(
                    cues, subs_dir / f"sub_{i + 1:03d}.ass",
                    accent=str(st.get("sub_accent", config.sub_accent)),
                    uppercase=config.sub_caps,
                    size=int(st.get("sub_size") or config.sub_size or 96),
                    margin_v=margin_v, font_name=clip_font,
                    hook=_hook_for_clip(i), clip_duration=(eff_end - s.start),
                    top_badge=badge_i,
                    subtitle_x_pct=config.edits.subtitle_x,
                    subtitle_y_pct=st.get("subtitle_y_pct", config.subtitle_y_pct),
                    text_color=str(st.get("sub_color", config.sub_color)),
                    accent_color=str(st.get("sub_accent_color", config.sub_accent_color)),
                    outline_color=str(st.get("sub_outline_color", config.sub_outline_color)),
                    outline_enabled=bool(st.get("sub_outline_enabled", config.sub_outline_enabled)),
                    highlight_enabled=bool(st.get("sub_highlight_enabled", config.sub_highlight_enabled))))
        else:
            phrases_font = config.sub_font or "Arial"
            if phrases_font == "Montserrat ExtraBold":
                fonts_dir = runtime.fonts_dir()
            subtitle_paths = []
            for i, s in enumerate(segments):
                st = metas[i].get("style_overrides") or {}
                clip_font = str(st.get("sub_font") or phrases_font)
                if clip_font == "Montserrat ExtraBold":
                    fonts_dir = runtime.fonts_dir()
                seg_words, eff_end = _seg_words_and_end(i, s)
                seg_events = (
                    phrases_to_events(group_words(seg_words))
                    if eff_end != s.end
                    else events
                )
                subtitle_paths.append(
                    write_ass_events(
                        seg_events, s.start, eff_end,
                        subs_dir / f"sub_{i + 1:03d}.ass",
                        margin_v=margin_v, font_name=clip_font,
                        font_size=int(st.get("sub_size") or config.sub_size or 72),
                        hook=_hook_for_clip(i),
                        top_badge=(badges[i] if i < len(badges) else "") or None,
                        subtitle_x_pct=config.edits.subtitle_x,
                        subtitle_y_pct=st.get("subtitle_y_pct", config.subtitle_y_pct),
                        text_color=str(st.get("sub_color", config.sub_color)),
                        accent_color=str(st.get("sub_accent_color", config.sub_accent_color)),
                        outline_color=str(st.get("sub_outline_color", config.sub_outline_color)),
                        outline_enabled=bool(st.get("sub_outline_enabled", config.sub_outline_enabled)),
                        highlight_enabled=bool(st.get("sub_highlight_enabled", config.sub_highlight_enabled)),
                    )
                )
        log(f"Субтитры ({config.sub_style}) подготовлены для {len(subtitle_paths)} клип(ов)")
    elif config.hook_enabled or any(b for b in badges):
        subs_dir = job_temp / "subs"
        hook_font = config.hook_font_name or config.sub_font or "Montserrat ExtraBold"
        if hook_font.lower().startswith("montserrat"):
            fonts_dir = runtime.fonts_dir()
        subtitle_paths = [
            write_ass_hook(s.duration, subs_dir / f"sub_{i + 1:03d}.ass",
                           hook=_hook_for_clip(i), font_name=hook_font,
                           top_badge=(badges[i] if i < len(badges) else "") or None)
            for i, s in enumerate(segments)
        ]
    elif config.subs_enabled:
        log("Речь не распознана - субтитры пропущены")

    # HyperFrames: прозрачный слой (кинетические субтитры/хук/плашки) рендерится
    # в итоговой шкале клипа внутри render_clips. Здесь готовим только сырые
    # локальные тайминги слов и AI-сценарий (по одному разу, с graceful fallback).
    hf_all_words_list: list[list[dict]] = []
    for _i, seg in enumerate(segments):
        local_words: list[dict] = []
        if words:
            for w in words:
                if getattr(w, "hidden", False):
                    continue
                if w.start < seg.end and w.end > seg.start:
                    text_w = "***" if getattr(w, "censored", False) else str(w.text)
                    if not text_w.strip():
                        continue
                    local_words.append(
                        {
                            "word": text_w,
                            "start": round(max(0.0, float(w.start) - seg.start), 3),
                            "end": round(
                                max(0.05, min(float(seg.duration), float(w.end) - seg.start)),
                                3,
                            ),
                        }
                    )
        hf_all_words_list.append(local_words)
    # Кинетические субтитры HyperFrames уважают общий тумблер субтитров:
    # при «Выкл» рендерятся только хук/прогресс-бар/AI-плашки.
    hf_words_list = hf_all_words_list if config.subs_enabled else [[] for _ in segments]
    hf_hooks: list[str] = []
    for i in range(len(segments)):
        hook_payload = build_hook_payload(config, str(metas[i].get("hook_text") or ""))
        hf_hooks.append(str(hook_payload.get("text") or "") if hook_payload else "")
    base_typography = {**(ClipEdits.parse(vars(config)).typography or {}), **(config.edits.typography or {})}
    hf_events_list: list[list[dict]] = [[] for _ in segments]
    if hf_ready and isinstance(config.hf_overlay_events, list):
        hf_events_list = [config.hf_overlay_events for _ in segments]
    elif hf_ready and bool(getattr(config, "hf_ai_overlays", False)):
        try:
            from core import hyperframes_script as hf_script
        except Exception as exc:
            log(f"AI-плашки HyperFrames недоступны ({exc})")
            hf_script = None  # type: ignore[assignment]
        if hf_script is not None:
            ai_cfg = ai.load_config()
            on_progress("Плашки HyperFrames…", 0.79)
            for i, seg in enumerate(segments):
                if cancel_event is not None and cancel_event.is_set():
                    raise runtime.CancelledError("Отменено пользователем")
                hook_i = hf_hooks[i] if i < len(hf_hooks) else ""
                events = hf_script.generate_overlay_events(
                    " ".join(w["word"] for w in hf_all_words_list[i]) if words else str(metas[i].get("text") or ""),
                    hf_all_words_list[i] if i < len(hf_all_words_list) else [],
                    float(seg.duration),
                    title=str(metas[i].get("title") or ""),
                    hook_text=hook_i,
                    hook_duration=(
                        max(2.5, min(3.5, float(getattr(config, "hook_duration_sec", 3.2) or 3.2)))
                        if hook_i
                        else 0.0
                    ),
                    cfg=ai_cfg,
                    log=log,
                    cancel_event=cancel_event,
                )
                hf_events_list[i] = events
                if events:
                    metas[i]["hf_overlay_events"] = events

    clip_sources = None
    if config.is_url and effective_source_mode == "stream":
        # Шаг 2: видео только фрагментами ±2 с вокруг выбранных клипов.
        # Субтитры уже собраны по исходной шкале; дальше таймкоды клипов
        # становятся относительными начала своего фрагмента.
        on_progress("Скачивание фрагментов видео…", 0.65)
        range_offset = float(config.range_start or 0.0) if range_active else 0.0
        _local_ranges, abs_ranges, localized_segments = _stream_range_plan(
            segments, duration, range_offset
        )
        def _download_stream_sections(
            force_video: bool = False,
            target_dir: Path | None = None,
        ) -> list[Path]:
            extra: dict[str, Any] = {}
            if force_video:
                extra["force_video_selector"] = True
            return download_sections(
                src, target_dir or job_temp, ffmpeg_dir, abs_ranges,
                log=log, cancel_event=cancel_event,
                status_cb=lambda msg, frac: on_progress(msg, 0.65 + (frac or 0.0) * 0.15),
                register_process=register_process,
                unregister_process=unregister_process,
                max_quality=config.max_quality,
                **extra,
            )

        try:
            clip_sources = _download_stream_sections(False)
            clip_sources = _ensure_video_segments(
                clip_sources,
                ffprobe=config.ffprobe,
                log=log,
                redownload_once=lambda: _download_stream_sections(
                    True, job_temp / "sections_retry"
                ),
            )
        except DownloadCancelled:
            raise
        except VideoStreamMissingError:
            raise
        except Exception as exc:
            log(
                f"Секционная загрузка не удалась ({exc}); нарезаю фрагменты "
                "локально через FFmpeg."
            )
            fallback_source: Path | None = None
            cut_ranges: list[tuple[float, float | None]] = []
            is_video_local = False
            if video_path.is_file():
                if video_path.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
                    is_video_local = True
                else:
                    try:
                        is_video_local = bool(processor.has_video_stream(config.ffprobe, video_path))
                    except Exception:
                        is_video_local = False
            if is_video_local:
                fallback_source = video_path
                cut_ranges = list(_local_ranges) if media_timeline == "section_local" else list(abs_ranges)
                log(
                    "Фолбэк фрагментов: использую уже скачанный локальный источник "
                    f"({fallback_source.name}, {media_timeline})."
                )
            else:
                fallback_dir = job_temp / "stream_fallback_full"
                fallback_dir.mkdir(parents=True, exist_ok=True)
                log("Локальный источник без видео — скачиваю полный видеофайл для фолбэка.")

                def _download_fallback_full(force_video: bool = False) -> Path:
                    extra: dict[str, Any] = {}
                    if force_video:
                        extra["force_video_selector"] = True
                    return download_video(
                        src, fallback_dir, ffmpeg_dir,
                        log=log, cancel_event=cancel_event,
                        status_cb=lambda msg, frac: on_progress(msg, 0.65 + (frac or 0.0) * 0.10),
                        register_process=register_process,
                        unregister_process=unregister_process,
                        max_quality=config.max_quality,
                        use_cache=False,
                        **extra,
                    )

                fallback_source = _download_fallback_full(False)
                fallback_source = _ensure_downloaded_video(
                    fallback_source,
                    ffprobe=config.ffprobe,
                    log=log,
                    label="Резервное видео",
                    redownload_once=lambda: _download_fallback_full(True),
                )
                temp_files.append(fallback_source)
                cut_ranges = list(abs_ranges)
            clip_sources = []
            for ci, (cut_start, cut_end) in enumerate(cut_ranges):
                clip_sources.append(
                    cut_local_section(
                        fallback_source,
                        job_temp / f"fallback_clip_{ci:03d}.mp4",
                        cut_start,
                        cut_end,
                        ffmpeg_dir,
                        cancel_event=cancel_event,
                        register_process=register_process,
                        unregister_process=unregister_process,
                    )
                )
            clip_sources = _ensure_video_segments(
                clip_sources,
                ffprobe=config.ffprobe,
                log=log,
                redownload_once=lambda: _download_stream_sections(
                    True, job_temp / "sections_retry"
                ),
            )
        temp_files.extend(clip_sources)
        segments = localized_segments
        log(f"Фрагменты скачаны: {len(clip_sources)} шт. (экономный режим)")

    if (
        config.crop_mode in ("split", "webcam_retention", "webcam_blur")
        and config.split is not None
        and config.auto_detect_webcam
    ):
        saved_reg = cp.get("webcam_region")
        if isinstance(saved_reg, list) and len(saved_reg) == 4:
            reg = tuple(float(v) for v in saved_reg)
            config.split = SplitSettings(
                region=reg,
                cam_top=config.split.cam_top,
                cam_pct=config.split.cam_pct,
                separator=config.split.separator,
                sep_color=config.split.sep_color,
                region_locked=True,
            )
        else:
            probe_src = clip_sources[0] if clip_sources else video_path
            if probe_src is not None and Path(probe_src).is_file():
                on_progress("Поиск веб-камеры на кадре…", 0.78)
                try:
                    from core import webcam_detect

                    frames = webcam_detect.grab_probe_frames(
                        probe_src, count=4, ffmpeg_location=ffmpeg_dir, log=log
                    )
                    det = webcam_detect.detect_webcam_with_fallback(frames, log=log) if frames else None
                    if det:
                        reg = (float(det["cx"]), float(det["cy"]), float(det["cw"]), float(det["ch"]))
                        config.split = SplitSettings(
                            region=reg,
                            cam_top=config.split.cam_top,
                            cam_pct=config.split.cam_pct,
                            separator=config.split.separator,
                            sep_color=config.split.sep_color,
                            region_locked=True,
                        )
                        _emit_cp(webcam_region=[round(float(v), 4) for v in reg])
                        log(
                            f"Авто-вебка до рендера ({det.get('source', 'local')}): "
                            f"x={reg[0]:.2f} y={reg[1]:.2f} w={reg[2]:.2f} h={reg[3]:.2f}"
                        )
                        if on_webcam_detected:
                            on_webcam_detected(reg)
                    else:
                        log("Авто-вебка до рендера не найдена — использую выбранную область")
                except Exception as exc:
                    log(f"Не удалось автоматически определить вебку до рендера: {exc}")

    pre_crop: str | None = None
    if config.movie_autocrop:
        if "pre_crop" in cp:
            pre_crop = str(cp.get("pre_crop") or "").strip() or None
        else:
            on_progress("Определение чёрных полос…", 0.77)
            pre_crop = detect_letterbox_crop(config.ffmpeg, config.ffprobe, video_path, duration=duration, log=log)
            _emit_cp(pre_crop=pre_crop or "")

    if on_plan_ready:
        plan_source = (
            clip_sources[0]
            if (effective_source_mode == "stream" and clip_sources and clip_sources[0].is_file())
            else video_path
        )
        on_plan_ready(plan_source, metas, words or [], segments, clip_sources)

    on_progress("Рендер клипов…", 0.8)
    render_target_dir = config.clips_dir if config.clips_dir is not None else config.out_dir
    render_target_dir.mkdir(parents=True, exist_ok=True)
    hf_stats_buf: list[dict] = []

    def _on_hf_stats(stat: dict) -> None:
        hf_stats_buf.append(dict(stat))
        hint = stat.get("slow_motion_hint")
        payload: dict = {"hyperframes_stats": hf_stats_buf[-50:]}
        if isinstance(hint, dict):
            payload["slow_motion_hint"] = hint
        _emit_cp(**payload)

    results = render_clips(
        config.ffmpeg,
        video_path,
        segments,
        render_target_dir,
        config.crop_mode,
        config.encoder,
        banner=config.banner,
        subtitle_paths=subtitle_paths,
        progress=lambda f: on_progress(f"Рендер клипов… {f:.0%}", 0.8 + f * 0.2),
        log=log,
        cancel_event=cancel_event,
        renderer=renderer,
        on_clip_done=(lambda i, p: on_clip_done(metas[i], p)) if on_clip_done else None,
        fonts_dir=fonts_dir,
        split=config.split,
        clip_sources=clip_sources,
        banner_mode=config.banner_mode,
        timed_plans=timed_plans,
        duck_volume=config.banner_duck_volume,
        banner_audio_volume=config.banner_audio_volume,
        workers=config.render_workers,
        ffmpeg_threads=config.ffmpeg_threads,
        ffmpeg_preset=config.ffmpeg_preset,
        below_normal=config.below_normal,
        skip_existing=skip_existing_clips,
        pre_crop=pre_crop,
        retention_preset=config.retention_preset,
        retention_cache_dir=job_temp / "retention_bg",
        audio_stream_index=config.audio_stream_index,
        retention_video=config.retention_video,
        retention_videos=list(config.retention_videos or []),
        retention_height_pct=config.retention_height_pct,
        retention_random_start=config.retention_random_start,
        retention_enabled=config.retention_enabled,
        uniquify_mode=config.uniquify_mode,
        overlay_image_path=config.overlay_image_path,
        overlay_x=config.overlay_x,
        overlay_y=config.overlay_y,
        overlay_scale=config.overlay_scale,
        overlay_start=config.overlay_start,
        overlay_end=config.overlay_end,
        music_file=getattr(config, "music_file", None),
        music_volume=getattr(config, "music_volume", 0.25),
        music_fade_out=getattr(config, "music_fade_out", True),
        screen_region=getattr(config, "screen_region", None),
        hyperframes_enabled=hf_ready,
        hyperframes_typography=[
            {**base_typography,
             **{k: v for k, v in (meta.get("style_overrides") or {}).items() if k.startswith("sub_")}}
            for meta in metas
        ] if hf_ready else None,
        hyperframes_style=str(getattr(config, "hf_subtitle_style", "pop") or "pop"),
        hyperframes_hook_style=str(getattr(config, "hf_hook_style", "punch") or "punch"),
        hyperframes_progress_bar=bool(getattr(config, "hf_progress_bar", False)),
        hyperframes_words=hf_words_list if hf_ready else None,
        hyperframes_events=hf_events_list if hf_ready else None,
        hyperframes_hooks=hf_hooks if hf_ready else None,
        hyperframes_hook_duration=float(getattr(config, "hook_duration_sec", 3.2) or 3.2),
        hyperframes_sfx_enabled=bool(getattr(config, "hf_sfx_enabled", True)),
        edits=config.edits,
        hyperframes_sfx_volume=float(getattr(config, "hf_sfx_volume", 0.20)),
        hyperframes_work_dir=job_temp / "hyperframes",
        on_hyperframes_stats=_on_hf_stats,
    )
    return JobResult(paths=results, metas=metas, temp_files=temp_files, duration=duration)


def run_job(
    config: JobConfig,
    on_progress: Callable[[str, float | None], None] | None = None,
    on_clip_done: Callable[[dict, Path], None] | None = None,
    cancel_event=None,
    log: Callable[[str], None] | None = None,
    renderer: Renderer | None = None,
    on_plan_ready: Callable[[Path, list[dict], list, list, list[Path] | None], None] | None = None,
    on_webcam_detected: Callable[[tuple[float, float, float, float]], None] | None = None,
    checkpoint: dict | None = None,
    on_checkpoint: Callable[[dict], None] | None = None,
    work_dir: Path | None = None,
    skip_existing_clips: bool = False,
    register_process: Callable | None = None,
    unregister_process: Callable | None = None,
) -> JobResult:
    """Запускает пайплайн; при work_dir=None даёт задаче изолированный temp-каталог."""
    ephemeral_dir: Path | None = None
    if work_dir is None:
        paths.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        ephemeral_dir = Path(tempfile.mkdtemp(prefix="job_", dir=str(paths.TEMP_DIR)))
        work_dir = ephemeral_dir
    try:
        return _run_job_impl(
            config,
            on_progress=on_progress,
            on_clip_done=on_clip_done,
            cancel_event=cancel_event,
            log=log,
            renderer=renderer,
            on_plan_ready=on_plan_ready,
            on_webcam_detected=on_webcam_detected,
            checkpoint=checkpoint,
            on_checkpoint=on_checkpoint,
            work_dir=work_dir,
            skip_existing_clips=skip_existing_clips,
            register_process=register_process,
            unregister_process=unregister_process,
        )
    finally:
        if ephemeral_dir is not None:
            shutil.rmtree(ephemeral_dir, ignore_errors=True)
