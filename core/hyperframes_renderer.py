"""Гибридный рендер HyperFrames: прозрачный WebM-оверлей + FFmpeg-композитинг.

Браузер получает только лёгкую HTML-композицию 1080x1920 без исходного видео.
На выходе HyperFrames даёт прозрачный WebM VP9 (alpha_mode=1), который
core.processor.build_command накладывает поверх видео через RGB overlay с
прямой альфой (`format=rgb:alpha=straight`). Если модуль не установлен или
рендер оверлея не удался, вызывающий код откатывается на обычный ASS-рендер.
"""
from __future__ import annotations

import math
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import hyperframes_manager, runtime
from core.hyperframes_templates import (
    HF_FPS,
    HF_HEIGHT,
    HF_WIDTH,
    build_manifest,
    manifest_has_layers,
    normalize_style_id,
    write_composition,
)

MAX_MUSIC_CLIP_DURATION = 59.0


def _f(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def map_clip_timeline(
    words: Any,
    events: Any,
    *,
    clip_duration: float,
    pause_window: tuple[float, float] | None = None,
    trim_start: float = 0.0,
    trim_end: float = 0.0,
    speed: float = 1.0,
    plan_active: bool = False,
    music_active: bool = False,
) -> dict[str, Any]:
    """Переводит слова/события из исходной шкалы клипа в итоговую шкалу рендера.

    Учитывает паузу-баннер (вставка замораживает видео и сдвигает последующие
    события), trim_start/trim_end и скорость уникализации. Возвращает также
    длительность итогового ролика и контентную длительность без +0.05 запаса.
    """
    clip_dur = max(0.0, _f(clip_duration))
    ps, pe = (0.0, 0.0)
    if pause_window is not None:
        try:
            ps = max(0.0, float(pause_window[0]))
            pe = max(ps, float(pause_window[1]))
        except (TypeError, ValueError, IndexError):
            ps, pe = 0.0, 0.0
    pause_dur = max(0.0, pe - ps)
    if pause_dur > max(0.0, clip_dur):
        pause_dur = max(0.0, clip_dur - ps)
        pe = ps + pause_dur
    source_total = clip_dur + pause_dur

    sp = max(0.01, _f(speed, 1.0)) if plan_active else 1.0
    tr_s = max(0.0, _f(trim_start)) if plan_active else 0.0
    tr_e = max(0.0, _f(trim_end)) if plan_active else 0.0
    if plan_active:
        trimmed = max(0.1, source_total - tr_s - tr_e)
        content_duration = trimmed / sp
        root_duration = content_duration + 0.05
        source_limit = source_total - tr_e
    else:
        content_duration = source_total
        root_duration = source_total
        source_limit = source_total

    if music_active:
        content_duration = min(content_duration, MAX_MUSIC_CLIP_DURATION)
        root_duration = min(root_duration, MAX_MUSIC_CLIP_DURATION)
    content_duration = min(max(0.2, content_duration), max(0.2, root_duration))
    root_duration = max(0.2, root_duration)

    def _map_word(s: float, e: float) -> tuple[float, float] | None:
        if pause_dur > 0.0:
            if s >= pe:
                s += pause_dur
                e += pause_dur
            elif e > ps:
                e = ps
        if e <= s:
            return None
        if plan_active:
            if e <= tr_s or s >= source_limit:
                return None
            s2 = max(0.0, (s - tr_s) / sp)
            e2 = max(0.0, (min(e, source_limit) - tr_s) / sp)
        else:
            s2, e2 = s, e
        s2 = max(0.0, min(content_duration, s2))
        e2 = max(0.0, min(content_duration, e2))
        if e2 <= s2 + 0.01:
            return None
        return round(s2, 3), round(max(e2, s2 + 0.04), 3)

    def _map_event(s: float, e: float) -> tuple[float, float] | None:
        if pause_dur > 0.0:
            if s >= pe:
                s += pause_dur
                e += pause_dur
            elif s >= ps:
                e += pe - s
                s = pe
            elif e > ps:
                e += pause_dur
        if plan_active:
            if e <= tr_s or s >= source_limit:
                return None
            s2 = max(0.0, (s - tr_s) / sp)
            e2 = max(0.0, (min(e, source_limit) - tr_s) / sp)
        else:
            s2, e2 = s, e
        s2 = max(0.0, min(content_duration, s2))
        e2 = max(0.0, min(content_duration, e2))
        if e2 - s2 < 0.45:
            return None
        return round(s2, 3), round(e2, 3)

    mapped_words: list[dict[str, Any]] = []
    if isinstance(words, list):
        for item in words:
            if not isinstance(item, dict) or item.get("hidden"):
                continue
            text = str(item.get("word", item.get("text")) or "").strip()
            if not text:
                continue
            s = _f(item.get("start"), 0.0)
            e = _f(item.get("end"), s + 0.25)
            if e <= s:
                e = s + 0.25
            mapped = _map_word(s, e)
            if mapped is None:
                continue
            mapped_words.append({"word": text, "start": mapped[0], "end": mapped[1]})

    mapped_events: list[dict[str, Any]] = []
    if isinstance(events, list):
        for item in events:
            if not isinstance(item, dict):
                continue
            s = _f(item.get("start_sec", item.get("start")), 0.0)
            d = max(0.4, _f(item.get("duration_sec", item.get("duration")), 2.6))
            mapped = _map_event(s, s + d)
            if mapped is None:
                continue
            ev = dict(item)
            ev["start_sec"] = mapped[0]
            ev["duration_sec"] = round(mapped[1] - mapped[0], 3)
            mapped_events.append(ev)

    return {
        "words": mapped_words,
        "events": mapped_events,
        "duration": root_duration,
        "content_duration": content_duration,
        "pause_duration": pause_dur,
    }


def render_overlay(
    *,
    out_dir: Path | str,
    duration: float,
    fps: int = HF_FPS,
    style: str = "pop",
    words: Any = None,
    hook_text: str = "",
    hook_duration: float = 3.2,
    progress_bar: bool = False,
    events: Any = None,
    title: str = "",
    cancel_event: Any = None,
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
    timeout: float | None = None,
    log: Callable[[str], None] | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Генерирует HTML/manifest и рендерит прозрачный WebM-оверлей 1080x1920."""
    log = log or (lambda _msg: None)
    manifest = build_manifest(
        duration=duration,
        fps=fps,
        width=HF_WIDTH,
        height=HF_HEIGHT,
        style=normalize_style_id(style),
        words=words,
        hook_text=hook_text,
        hook_duration=hook_duration,
        progress_bar=progress_bar,
        overlay_events=events,
        title=title,
    )
    if not manifest_has_layers(manifest):
        return {"ok": False, "skipped": True, "reason": "no_layers", "manifest": manifest}

    work = Path(out_dir)
    project_dir = work / "project"
    work.mkdir(parents=True, exist_ok=True)
    paths = write_composition(project_dir, manifest)
    output_path = work / "overlay.webm"
    render_timeout = timeout
    if render_timeout is None:
        render_timeout = max(180.0, min(1800.0, float(manifest["duration"]) * 12.0))
    try:
        result = hyperframes_manager.render_project(
            project_dir,
            output_path,
            fps=fps,
            quality="draft",
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            cancel_event=cancel_event,
            timeout=render_timeout,
            root=Path(root) if root is not None else None,
        )
    except runtime.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - вызывающий код откатится на ASS
        detail = " ".join(str(exc).split())[:300]
        log(f"HyperFrames overlay не отрендерен: {detail}")
        return {
            "ok": False,
            "error": detail,
            "manifest": manifest,
            "manifest_path": str(paths["manifest"]),
            "project_dir": str(project_dir),
        }
    return {
        "ok": True,
        "path": str(result["path"]),
        "bytes": int(result.get("bytes") or 0),
        "duration": float(manifest["duration"]),
        "fps": int(manifest["fps"]),
        "width": int(manifest["width"]),
        "height": int(manifest["height"]),
        "style": manifest["style"],
        "manifest": manifest,
        "manifest_path": str(paths["manifest"]),
        "project_dir": str(project_dir),
    }


def cleanup_overlay_dir(path: Path | str | None) -> None:
    if path is None:
        return
    shutil.rmtree(Path(path), ignore_errors=True)
