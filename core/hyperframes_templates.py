"""Офлайн-шаблоны HyperFrames для прозрачного оверлея 1080x1920.

Модуль не требует Node.js/браузера: он только собирает детерминированную
HTML-композицию и manifest.json. Рендер выполняет core.hyperframes_renderer
через локальный HyperFrames CLI, а FFmpeg накладывает готовый WebM с альфой.

Анимации строятся через локальный GSAP-бандл из состава установленного
HyperFrames (`vendor/gsap.min.js`, без CDN) как paused-таймлайн в
`window.__timelines["bocut_hf"]`. Это позволяет HyperFrames использовать
быстрый захват drawElementImage вместо screenshot-capture (CSS @keyframes
принудительно переводили движок на медленный screenshot-путь). Никаких
Date/Math.random/requestAnimationFrame/fetch нет, фон html/body прозрачный.
"""
from __future__ import annotations

import html
import json
import math
import re
import shutil
from pathlib import Path
from typing import Any

from core.clip_edits import bounded, color, font

HF_WIDTH = 1080
HF_HEIGHT = 1920
HF_FPS = 30

HF_SUBTITLE_STYLES: tuple[str, ...] = ("pop", "neon", "plate")
HF_STYLE_LABELS: dict[str, str] = {
    "pop": "Пружина / Pop",
    "neon": "Неон / Glow",
    "plate": "Подложка-плашка",
}

_STYLE_ALIASES: dict[str, str] = {
    "pop": "pop",
    "пружина": "pop",
    "пружина / pop": "pop",
    "spring": "pop",
    "neon": "neon",
    "glow": "neon",
    "неон": "neon",
    "неон / glow": "neon",
    "plate": "plate",
    "плашка": "plate",
    "подложка": "plate",
    "подложка-плашка": "plate",
    "подложка - плашка": "plate",
}

HF_HOOK_STYLES: tuple[str, ...] = ("punch", "question", "quote")
HF_HOOK_STYLE_LABELS: dict[str, str] = {
    "punch": "Акцент / Интрига",
    "question": "Вопрос дня",
    "quote": "Цитата стримера",
}
_HOOK_STYLE_ALIASES: dict[str, str] = {
    "punch": "punch",
    "accent": "punch",
    "intrigue": "punch",
    "акцент": "punch",
    "акцент / интрига": "punch",
    "интрига": "punch",
    "question": "question",
    "вопрос": "question",
    "вопрос дня": "question",
    "quote": "quote",
    "цитата": "quote",
    "цитата стримера": "quote",
}

HF_EVENT_TYPES: tuple[str, ...] = (
    "stat_card",
    "callout",
    "emoji_pop",
    "counter_card",
    "list_card",
    "compare_card",
    "chat_bubble",
    "fact_badge",
)
HF_EVENT_POSITIONS: tuple[str, ...] = ("top_left", "top_right", "mid_left", "mid_right")

# Безопасные зоны 1080x1920: не перекрывают нижние субтитры/UI соцсетей и верхний хук.
SAFE_ZONE_RECTS: dict[str, dict[str, int]] = {
    "top_left": {"x": 64, "y": 300, "w": 430, "h": 280},
    "top_right": {"x": 586, "y": 300, "w": 430, "h": 280},
    "mid_left": {"x": 64, "y": 760, "w": 430, "h": 280},
    "mid_right": {"x": 586, "y": 760, "w": 430, "h": 280},
}


def safe_zone_rects(frame_geometry: dict[str, Any] | None = None) -> dict[str, dict[str, int]]:
    """Return overlay zones that avoid an optional centered banner/split seam.

    Geometry is expressed as percentages of the 1080x1920 canvas.  A banner is
    treated as a blocked horizontal band and events are moved to the upper or
    lower free third.  The default keeps the legacy layout byte-for-byte.
    """
    geometry = frame_geometry if isinstance(frame_geometry, dict) else {}
    banner_enabled = bool(geometry.get("banner_enabled", geometry.get("banner", False)))
    face_enabled = bool(geometry.get("face_enabled", geometry.get("split", False)))
    if not banner_enabled and not face_enabled:
        return {key: dict(value) for key, value in SAFE_ZONE_RECTS.items()}
    try:
        banner_y = float(geometry.get("banner_y_pct", 42.0))
        banner_h = max(4.0, float(geometry.get("banner_height_pct", 8.0)))
    except (TypeError, ValueError):
        banner_y, banner_h = 42.0, 8.0
    blocked_bands = [(banner_y - banner_h / 2, banner_y + banner_h / 2)]
    if face_enabled:
        try:
            face_y = float(geometry.get("face_y_pct", 18.0))
            face_h = max(8.0, float(geometry.get("face_height_pct", 30.0)))
        except (TypeError, ValueError):
            face_y, face_h = 18.0, 30.0
        blocked_bands.append((face_y - face_h / 2, face_y + face_h / 2))
    upper_edge = min((a for a, _b in blocked_bands), default=0.0)
    lower_edge = max((b for _a, b in blocked_bands), default=100.0)
    top_edge = max(0.0, min(100.0, upper_edge)) * HF_HEIGHT / 100
    bottom_edge = max(0.0, min(100.0, lower_edge)) * HF_HEIGHT / 100
    upper_h = max(180, int(top_edge - 150))
    lower_y = min(HF_HEIGHT - 360, int(bottom_edge + 90))
    lower_h = max(180, HF_HEIGHT - lower_y - 260)
    top_y = 150
    if face_enabled:
        try:
            face_y = float(geometry.get("face_y_pct", 18.0))
        except (TypeError, ValueError):
            face_y = 18.0
        # A top webcam occupies the upper third. Use the clear lower region for
        # both semantic rows so overlays never cover the speaker's face.
        if face_y < 50.0:
            top_y = lower_y
            lower_y = min(HF_HEIGHT - 360, top_y + 300)
            upper_h = max(180, min(300, HF_HEIGHT - top_y - 420))
            lower_h = max(180, HF_HEIGHT - lower_y - 260)
    zones = {
        "top_left": {"x": 64, "y": top_y, "w": 430, "h": upper_h},
        "top_right": {"x": 586, "y": top_y, "w": 430, "h": upper_h},
        "mid_left": {"x": 64, "y": lower_y, "w": 430, "h": lower_h},
        "mid_right": {"x": 586, "y": lower_y, "w": 430, "h": lower_h},
    }
    return zones

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


def normalize_style_id(value: Any) -> str:
    """Приводит стиль к одному из pop / neon / plate."""
    raw = _WS_RE.sub(" ", str(value or "").strip().lower())
    return _STYLE_ALIASES.get(raw, "pop")


def normalize_hook_style(value: Any) -> str:
    """Нормализует стиль хука HyperFrames (по умолчанию punch)."""
    raw = _WS_RE.sub(" ", str(value or "").strip().lower())
    return _HOOK_STYLE_ALIASES.get(raw, "punch")


def clean_text(value: Any, max_len: int = 120) -> str:
    """Санитайзер текста для HTML/JSON: убирает теги, управляющие символы и режет длину."""
    text = str(value or "")
    text = _TAG_RE.sub(" ", text)
    text = text.replace("<", " ").replace(">", " ")
    text = "".join(
        " " if (ord(ch) < 32 or ch in "\u2028\u2029") else ch
        for ch in text
    )
    text = _WS_RE.sub(" ", text).strip()
    limit = max(1, int(max_len))
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _normalize_position(value: Any, index: int = 0) -> str:
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "left_top": "top_left",
        "right_top": "top_right",
        "left_mid": "mid_left",
        "right_mid": "mid_right",
        "middle_left": "mid_left",
        "middle_right": "mid_right",
        "center": "top_left",
        "top": "top_left",
        "bottom_left": "mid_left",
        "bottom_right": "mid_right",
    }
    raw = aliases.get(raw, raw)
    if raw in HF_EVENT_POSITIONS:
        return raw
    return "top_left" if index % 2 == 0 else "top_right"


def _split_list_items(item: dict[str, Any], text: str) -> list[str]:
    raw_items = item.get("items")
    candidates: list[Any] = []
    if isinstance(raw_items, list):
        candidates = list(raw_items)
    elif isinstance(raw_items, str):
        candidates = re.split(r"[\n;•·]+", raw_items)
    else:
        candidates = [item.get("item1"), item.get("item2"), item.get("item3")]
    items: list[str] = []
    for raw in candidates:
        cleaned = clean_text(raw, 70)
        if cleaned:
            items.append(cleaned)
        if len(items) >= 3:
            break
    if len(items) < 2 and text:
        for piece in re.split(r"[\n;•·]+|\s+(?:и|and)\s+", text):
            cleaned = clean_text(piece, 70)
            if cleaned and cleaned not in items:
                items.append(cleaned)
            if len(items) >= 3:
                break
    return items[:3]


def _compare_side(item: dict[str, Any], side: str, fallback_label: str) -> tuple[str, str]:
    if side == "left":
        raw = item.get("left") if "left" in item else item.get("before")
        default_label = clean_text(item.get("left_title") or item.get("before_title"), 28) or fallback_label
        if raw is None:
            raw_text = item.get("left_text")
            raw_value = item.get("before_text")
            text_val = raw_text if raw_text is not None else raw_value
            return default_label, clean_text(text_val, 90)
    else:
        raw = item.get("right") if "right" in item else item.get("after")
        default_label = clean_text(item.get("right_title") or item.get("after_title"), 28) or fallback_label
        if raw is None:
            raw_text = item.get("right_text")
            raw_value = item.get("after_text")
            text_val = raw_text if raw_text is not None else raw_value
            return default_label, clean_text(text_val, 90)
    if isinstance(raw, dict):
        label = clean_text(raw.get("title") or raw.get("label") or default_label, 28)
        text_val = clean_text(raw.get("text") or raw.get("value") or raw.get("body"), 90)
        return label or default_label, text_val
    return default_label, clean_text(raw, 90)


def normalize_overlay_events(
    raw_events: Any,
    clip_duration: float,
    *,
    max_events: int = 4,
    hook_duration: float = 0.0,
    min_gap: float = 0.12,
    frame_geometry: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Нормализует AI-плашки: типы, тайминги, лимиты, XSS-очистка и безопасные зоны.

    Поддерживает базовые stat_card/callout/emoji_pop и расширенные
    counter_card/list_card/compare_card/chat_bubble/fact_badge. Максимум
    max_events штук; пересечения по времени разводятся; top_* не начинаются
    в окне анимированного хука. Пустые/некорректные события отбрасываются.
    """
    try:
        duration = float(clip_duration or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0.8 or not isinstance(raw_events, list):
        return []

    type_aliases = {
        "stat": "stat_card",
        "card": "stat_card",
        "statcard": "stat_card",
        "number": "counter_card",
        "counter": "counter_card",
        "countercard": "counter_card",
        "list": "list_card",
        "listcard": "list_card",
        "items": "list_card",
        "compare": "compare_card",
        "comparison": "compare_card",
        "vs": "compare_card",
        "comparecard": "compare_card",
        "chat": "chat_bubble",
        "bubble": "chat_bubble",
        "chatbubble": "chat_bubble",
        "comment": "chat_bubble",
        "fact": "fact_badge",
        "badge": "fact_badge",
        "factbadge": "fact_badge",
        "quote": "callout",
        "accent": "callout",
        "emoji": "emoji_pop",
        "reaction": "emoji_pop",
    }

    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_events[:32]):
        if not isinstance(item, dict):
            continue
        if item.get("hidden"):
            continue
        raw_type = str(item.get("type") or "").strip().lower().replace("-", "_").replace(" ", "_")
        etype = type_aliases.get(raw_type, raw_type)
        if etype not in HF_EVENT_TYPES:
            continue

        start = _as_float(item.get("start_sec", item.get("start")))
        dur = _as_float(item.get("duration_sec", item.get("duration")))
        if start is None:
            start = 0.0
        if dur is None:
            dur = 2.6
        start = max(0.0, start)
        dur = max(0.8, min(6.0, dur))
        if start >= duration - 0.35:
            continue
        if start + dur > duration:
            dur = duration - start
        if dur < 0.65:
            continue

        title = clean_text(item.get("title"), 64)
        text = clean_text(item.get("text") or item.get("subtitle"), 160)
        value = clean_text(item.get("value") or item.get("number"), 32)
        emoji = clean_text(item.get("emoji"), 12)
        author = clean_text(
            item.get("author") or item.get("username") or item.get("nick") or item.get("name"),
            32,
        )

        event: dict[str, Any] = {
            "type": etype,
            "start_sec": round(start, 3),
            "duration_sec": round(dur, 3),
            "title": title,
            "text": text,
            "value": value,
            "emoji": emoji,
            "position": _normalize_position(item.get("position"), idx),
        }

        if etype == "stat_card":
            if not value:
                value = title[:32]
                title = ""
            if not (value or title or text):
                continue
            event.update({"title": title, "text": text, "value": value})
        elif etype == "counter_card":
            if not value:
                value = title[:32]
                title = ""
            if not value:
                continue
            event.update({"title": title, "text": text, "value": value})
        elif etype == "callout":
            if not text:
                text = title
                title = ""
            if not (title or text):
                continue
            event.update({"title": title, "text": text})
        elif etype == "emoji_pop":
            if not emoji:
                emoji = text[:8] or "✨"
            if not (emoji or title or text):
                continue
            event.update({"title": title, "text": text, "emoji": emoji})
        elif etype == "list_card":
            items = _split_list_items(item, text)
            if len(items) < 2:
                continue
            event.update({"title": title, "items": items})
            if text and text not in items and len(text) <= 90:
                event["text"] = text
        elif etype == "compare_card":
            left_title, left_text = _compare_side(item, "left", "Было")
            right_title, right_text = _compare_side(item, "right", "Стало")
            if not left_text or not right_text:
                continue
            event.update(
                {
                    "title": title,
                    "text": text,
                    "left_title": left_title or "Было",
                    "left_text": left_text,
                    "right_title": right_title or "Стало",
                    "right_text": right_text,
                }
            )
        elif etype == "chat_bubble":
            if not author:
                author = clean_text(item.get("channel") or "Чат", 32) or "Чат"
            chat_text = text or title
            if not chat_text:
                continue
            event.update({"author": author, "text": chat_text, "title": ""})
        elif etype == "fact_badge":
            if not (title or text or value):
                continue
            if not title:
                title = text
                text = ""
            event.update({"title": title, "text": text, "value": value})

        if item.get("manual"):
            event["manual"] = True
            event["scale"] = bounded(item.get("scale"), 1, .4, 2)
            event["accent"] = color(item.get("accent"), "#FFFFFF")
            if item.get("x") is not None:
                event["x"] = bounded(item.get("x"), 50, 0, 100)
                event["y"] = bounded(item.get("y"), 50, 0, 100)
        cleaned.append(event)

    cleaned.sort(key=lambda ev: (float(ev["start_sec"]), float(ev["duration_sec"])))
    result: list[dict[str, Any]] = []
    cursor = 0.0
    hook_end = max(0.0, min(float(hook_duration or 0.0), duration))
    banner_enabled = bool(frame_geometry and frame_geometry.get("banner_enabled", frame_geometry.get("banner", False)))
    banner_y = float(frame_geometry.get("banner_y_pct", 42.0)) if banner_enabled else -1.0
    gap = max(0.0, float(min_gap))
    for ev in cleaned:
        if len(result) >= max(1, int(max_events)):
            break
        if ev.get("manual"):
            result.append(ev)
            continue
        if banner_enabled:
            # AI positions are semantic. Keep the requested side while moving
            # events out of the banner band and away from the seam.
            pos = str(ev.get("position") or "top_left")
            if 34.0 <= banner_y <= 52.0 and pos.startswith("mid_"):
                ev["position"] = pos.replace("mid_", "top_")
        start = max(float(ev["start_sec"]), cursor)
        if hook_end > 0.0 and str(ev["position"]).startswith("top") and start < hook_end:
            if duration - hook_end >= .65:
                start = hook_end
            else:
                ev["position"] = ev["position"].replace("top_", "mid_")
        dur = min(float(ev["duration_sec"]), duration - start)
        if dur < 0.65:
            continue
        ev["start_sec"] = round(start, 3)
        ev["duration_sec"] = round(dur, 3)
        result.append(ev)
        cursor = round(start + dur + gap, 3)
    return result


def normalize_words(words: Any, duration: float) -> list[dict[str, Any]]:
    if not isinstance(words, list):
        return []
    out: list[dict[str, Any]] = []
    for item in words:
        if not isinstance(item, dict):
            continue
        if item.get("hidden"):
            continue
        text = "***" if item.get("censored") else clean_text(item.get("word", item.get("text")), 48)
        if not text:
            continue
        start = _as_float(item.get("start"))
        end = _as_float(item.get("end"))
        if start is None:
            continue
        if end is None or end <= start:
            end = start + 0.25
        start = max(0.0, start)
        end = min(duration, end)
        if end <= start + 0.02:
            continue
        if start >= duration:
            continue
        out.append(
            {
                "word": text,
                "start": round(start, 3),
                "end": round(end, 3),
            }
        )
    out.sort(key=lambda w: (float(w["start"]), float(w["end"])))
    unique = []
    for w in out:
        if unique:
            prev = unique[-1]
            if (prev["word"].casefold() == w["word"].casefold()
                    and w["start"] - prev["start"] <= .06 and w["start"] < prev["end"]):
                prev["end"] = max(prev["end"], w["end"])
                continue
            if w["start"] == prev["start"]:
                # Some imports provide one interval for several distinct tokens.
                w["start"] = (prev["start"] + prev["end"]) / 2
            prev["end"] = min(prev["end"], w["start"])
        unique.append(w)
    return [w for w in unique if w["end"] > w["start"]]


def group_words_into_phrases(
    words: list[dict[str, Any]],
    *,
    max_words: int = 4,
    max_chars: int = 26,
    max_gap: float = 0.9,
) -> list[dict[str, Any]]:
    """Группирует слова Whisper в короткие фразы для кинетических субтитров."""
    phrases: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    cur_chars = 0

    def flush() -> None:
        nonlocal cur, cur_chars
        if not cur:
            return
        phrases.append(
            {
                "start": round(float(cur[0]["start"]), 3),
                "end": round(float(cur[-1]["end"]), 3),
                "words": [
                    {"word": str(w["word"]), "start": w["start"], "end": w["end"]}
                    for w in cur
                ],
            }
        )
        cur = []
        cur_chars = 0

    for w in words:
        text = str(w["word"])
        add_chars = len(text) + (1 if cur else 0)
        gap = (float(w["start"]) - float(cur[-1]["end"])) if cur else 0.0
        if cur and (
            len(cur) >= max_words
            or cur_chars + add_chars > max_chars
            or gap > max_gap
            or str(cur[-1]["word"]).endswith((".", "!", "?", "…"))
        ):
            flush()
            add_chars = len(text)
        cur.append(w)
        cur_chars += add_chars
    flush()

    return phrases


def build_manifest(
    *,
    duration: float,
    fps: int = HF_FPS,
    width: int = HF_WIDTH,
    height: int = HF_HEIGHT,
    style: str = "pop",
    hook_style: str = "punch",
    words: Any = None,
    hook_text: str = "",
    hook_duration: float = 3.2,
    progress_bar: bool = False,
    overlay_events: Any = None,
    typography: dict | None = None,
    title: str = "",
    frame_geometry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Собирает manifest композиции HyperFrames (уже валидированный и без HTML)."""
    try:
        dur = float(duration)
    except (TypeError, ValueError):
        dur = 0.0
    if not math.isfinite(dur) or dur <= 0:
        dur = 0.2
    dur = round(dur, 3)
    style_id = normalize_style_id(style)
    hook_style_id = normalize_hook_style(hook_style)
    normalized_words = normalize_words(words, dur) if (typography or {}).get("subs_enabled") is not False else []
    phrases = group_words_into_phrases(normalized_words)

    hook_clean = clean_text(hook_text, 140)
    hook: dict[str, Any] | None = None
    if hook_clean and dur >= 0.5:
        hdur = _as_float(hook_duration)
        if hdur is None:
            hdur = 3.2
        # Требование: анимированный хук в первые 2.5–3.5 секунды клипа.
        hdur = max(2.5, min(3.5, hdur))
        hdur = round(min(hdur, dur), 3)
        if hdur >= 0.5:
            hook = {
                "text": hook_clean,
                "start_sec": 0.0,
                "duration_sec": hdur,
                "style": hook_style_id,
            }

    events = normalize_overlay_events(
        overlay_events,
        dur,
        max_events=20 if isinstance(overlay_events, list) and any(isinstance(e, dict) and e.get("manual") for e in overlay_events) else 4,
        hook_duration=(hook["duration_sec"] if hook else 0.0),
        frame_geometry=frame_geometry,
    )
    layers = {
        "kinetic_subtitles": bool(phrases),
        "hook": bool(hook),
        "progress_bar": bool(progress_bar),
        "overlay_events": bool(events),
    }
    return {
        "typography": typography or {},
        "schema_version": 1,
        "engine": "hyperframes",
        "composition_id": "bocut_hf",
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "duration": dur,
        "style": style_id,
        "hook_style": hook_style_id,
        "title": clean_text(title, 120),
        "layers": layers,
        "phrases": phrases,
        "hook": hook,
        "progress_bar": bool(progress_bar),
        "overlay_events": events,
        "frame_geometry": frame_geometry or {},
        "safe_zones": safe_zone_rects(frame_geometry),
    }


def manifest_has_layers(manifest: dict[str, Any]) -> bool:
    layers = manifest.get("layers") or {}
    return any(bool(layers.get(k)) for k in ("kinetic_subtitles", "hook", "progress_bar", "overlay_events"))


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _safe_json_for_script(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return raw.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


_TIMELINE_JS = r"""<script>
(function(){
  var M = /*__MANIFEST__*/;
  if (!window.gsap) return;
  var tl = gsap.timeline({ paused: true });
  var dur = Math.max(0.2, Number(M.duration) || 0.2);
  var STYLES = {
    pop: {activeColor:'#FFFFFF', dimColor:'#FFFFFF', activeScale:1.18, settleScale:1.06, activeY:-5, settleY:-2, endOpacity:0.68},
    neon: {activeColor:'#F5F5F7', dimColor:'#F5F5F7', activeScale:1.12, settleScale:1.04, activeY:-5, settleY:-2, endOpacity:0.66},
    plate: {activeColor:'#09090B', dimColor:'#F5F5F7', activeScale:1.12, settleScale:1.06, activeY:-8, settleY:-4, endOpacity:0.72, dimBg:'rgba(17,17,20,0.88)', activeBg:'#F5F5F7', dimBorder:'rgba(255,255,255,0.14)', activeBorder:'rgba(255,255,255,0.7)'}
  };
  var st = STYLES[M.style] || STYLES.pop;
  var type = M.typography || {};
  if (/^#[0-9a-f]{6}$/i.test(type.sub_color)) st.dimColor = type.sub_color;
  if (/^#[0-9a-f]{6}$/i.test(type.sub_accent_color)) st.activeColor = type.sub_accent_color;
  if (type.sub_highlight_enabled === false) st.activeColor = st.dimColor;
  st.endOpacity = 1;
  st.activeScale = M.style === 'pop' ? 1.10 : 1.065;
  st.settleScale = 1.025;
  st.activeBg = '#18181C';
  st.activeBorder = st.activeColor;
  // Measure the actual wrapped lines before GSAP adds transforms. Keep X/Y as the
  // requested centre unless the full line plus spring overshoot would be clipped.
  var subs = document.getElementById('hf-subs');
  var centre = subs.getBoundingClientRect();
  var subTop = 1920, subBottom = 0;
  document.querySelectorAll('.hf-phrase').forEach(function(line){
    var width = Math.min(912, Math.max(300, 2 * Math.min(centre.x + 480, 600 - centre.x) - 100));
    line.style.width = width + 'px';
    var longest = Math.max.apply(null, Array.from(line.children, function(w){ return w.offsetWidth; }));
    var ratio = Math.min(1, width / longest, 464 / line.offsetHeight);
    var half = line.offsetHeight * ratio * .57;
    var x = Math.max(70 + width/2, Math.min(1010 - width/2, centre.x + 480));
    var y = Math.max(half + 40, Math.min(1870 - half, centre.bottom));
    line.style.left = (x - centre.x - width/2) + 'px';
    line.style.bottom = (centre.bottom - y - line.offsetHeight/2) + 'px';
    line.dataset.fit = String(ratio);
    subTop = Math.min(subTop, y - half);
    subBottom = Math.max(subBottom, y + half);
  });
  var cam = Math.max(0, Math.min(50, Number(type.cam_pct) || 0)) * 19.2;
  var floor = type.cam_top === false && cam ? 1920 - cam - 28 : 1670;
  var ceiling = type.cam_top && cam ? cam + 28 : 166;
  var hookBand;
  function place(el, target, avoidHook) {
    var bands = [[ceiling, floor]];
    function exclude(lo, hi) {
      bands = bands.flatMap(function(b) {
        return [[b[0], Math.min(b[1], lo)], [Math.max(hi, b[0]), b[1]]];
      }).filter(function(b){ return b[1] > b[0]; });
    }
    if (subBottom) exclude(subTop - 28, subBottom + 28);
    if (avoidHook && hookBand) exclude(hookBand[0] - 34, hookBand[1] + 34);
    var height = el.offsetHeight * 1.1 + 20;
    function cost(b){ return Math.max(0, height - b[1] + b[0])*10 + Math.abs(target - Math.max(b[0], Math.min(target, b[1]-height))); }
    var band = bands.sort(function(a,b){return cost(a)-cost(b);})[0] || [166, 550];
    var fit = Math.min(1, (band[1]-band[0])/height);
    var top = Math.max(band[0], Math.min(target, band[1]-height*fit));
    el.dataset.fit = String(fit);
    el.style.top = (top - el.offsetHeight*(1-fit)/2 + 8) + 'px';
    return [top, top + height*fit];
  }
  function baseVars() {
    var v = { scale: 1, y: 0, opacity: st.endOpacity, color: st.dimColor };
    if (M.style === 'plate') { v.backgroundColor = st.dimBg; v.borderColor = st.dimBorder; }
    return v;
  }
  function parseCounterValue(text) {
    var s = String(text == null ? '' : text);
    var start = -1, end = -1;
    for (var i = 0; i < s.length; i++) {
      var code = s.charCodeAt(i);
      if (code >= 48 && code <= 57) { if (start < 0) start = i; end = i + 1; }
    }
    if (start < 0 || end <= start) return null;
    var prefix = s.slice(0, start);
    var numberRaw = s.slice(start, end);
    var suffix = s.slice(end);
    var cleaned = numberRaw.replace(/[\s\u00a0\u202f]/g, '');
    var lastComma = cleaned.lastIndexOf(',');
    var lastDot = cleaned.lastIndexOf('.');
    var sepPos = Math.max(lastComma, lastDot);
    var decimals = 0;
    if (sepPos >= 0) {
      var tail = cleaned.slice(sepPos + 1);
      if (/^\d{1,2}$/.test(tail)) {
        decimals = tail.length;
        cleaned = cleaned.slice(0, sepPos).replace(/[.,]/g, '') + '.' + tail;
      } else {
        cleaned = cleaned.replace(/[.,]/g, '');
      }
    }
    var target = parseFloat(cleaned);
    if (!isFinite(target)) return null;
    return {
      target: target,
      format: function(v) {
        var fixed = Number(v).toFixed(decimals);
        var parts = fixed.split('.');
        parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
        return prefix + parts.join(',') + suffix;
      }
    };
  }
  (M.phrases || []).forEach(function(p, i){
    var el = document.querySelector('.hf-phrase[data-phrase="' + i + '"]');
    if (!el) return;
    var st0 = Number(p.start) || 0;
    var pEnd = Math.min(dur, Number(p.end), M.phrases[i+1] ? M.phrases[i+1].start : dur);
    var pDur = Math.max(.001, pEnd - st0);
    var inDur = Math.min(.11, pDur * .32);
    var settleDur = Math.min(.10, pDur * .25);
    var fadeDur = Math.min(.12, pDur * .22);
    var fit = Number(el.dataset.fit) || 1;
    gsap.set(el, { opacity: 0, y: 12, scale: fit*0.945 });
    tl.to(el, { opacity: 1, y: 0, scale: fit*1.03, duration: inDur, ease: 'power2.out' }, st0);
    tl.to(el, { scale: fit, duration: settleDur, ease: 'power2.out' }, st0 + inDur);
    tl.to(el, { opacity: 0, y: -4, scale: fit*.98, duration: fadeDur, ease: 'power2.in' }, Math.max(st0 + inDur + settleDur, pEnd - fadeDur));
    var wordEls = el.querySelectorAll('.hf-word');
    (p.words || []).forEach(function(w, j){
      var wel = wordEls[j];
      if (!wel) return;
      var ws = Math.max(st0, Number(w.start) || st0);
      var we = Math.min(pEnd, Number(w.end) || (ws + 0.25));
      var span = Math.max(.001, we - ws);
      var wDur = Math.min(.115, span * .38);
      if (type.sub_highlight_enabled === false) { gsap.set(wel, baseVars()); return; }
      var mark = wel.querySelector('.hf-mark');
      if (mark) {
        gsap.set(mark, {scaleX:0, backgroundColor:st.activeColor, transformOrigin:'left center'});
        tl.to(mark, {scaleX:1, duration:Math.min(.22,span*.55), ease:'power3.out'}, ws);
        tl.to(mark, {scaleX:0, duration:span*.22, transformOrigin:'right center'}, we-span*.22);
      }
      var active = { scale: st.activeScale, y: st.activeY, opacity: 1, color: st.activeColor, duration: wDur, ease: 'back.out(2)' };
      if (M.style === 'plate') { active.backgroundColor = st.activeBg; active.borderColor = st.activeBorder; }
      gsap.set(wel, baseVars());
      tl.to(wel, active, ws);
      tl.to(wel, { scale: st.settleScale, y: st.settleY, duration: Math.min(.14, span*.34), ease: 'power2.out' }, ws + wDur);
      tl.to(wel, Object.assign({ duration: Math.min(.09,span*.25), ease: 'power2.in' }, baseVars()), we-Math.min(.09,span*.25));
    });
  });
  if (M.hook) {
    var h = document.getElementById('hf-hook');
    if (h) {
      if (type.hook_x_pct == null) hookBand = place(h, 248, false);
      else {
        var box = h.getBoundingClientRect();
        hookBand = [box.top, box.bottom];
      }
      var hookFit = Number(h.dataset.fit) || 1;
      var rail = h.querySelector('.hf-hook-accent, .hf-hook-qmark, .hf-hook-underline');
      if (rail) tl.fromTo(rail, {opacity:0}, {opacity:1, duration:.25}, .04);
      var hd = Math.max(0.5, Number(M.hook.duration_sec) || 0.5);
      var hIn = Math.max(0.10, Math.min(0.34, hd * 0.22));
      var hSettle = Math.max(0.08, Math.min(0.24, hd * 0.14));
      var hOut = Math.max(0.10, Math.min(0.38, hd * 0.25));
      var outAt = Math.max(hIn + hSettle, hd - hOut);
      var hs = (M.hook_style === 'question' || M.hook_style === 'quote') ? M.hook_style : 'punch';
      if (hs === 'question') {
        gsap.set(h, { opacity: 0, y: -42, scale: hookFit*0.94 });
        tl.to(h, { opacity: 1, y: 0, scale: hookFit*1.03, duration: hIn, ease: 'back.out(1.7)' }, 0);
        tl.to(h, { y: 0, scale: hookFit, duration: hSettle, ease: 'power2.out' }, hIn);
        var qmark = h.querySelector('.hf-hook-qmark');
        if (qmark) {
          var qAt = Math.max(0.05, hIn * 0.45);
          gsap.set(qmark, { scale: 0, rotate: -25 });
          tl.to(qmark, { scale: 1, rotate: 0, duration: Math.max(0.16, hIn * 1.2), ease: 'back.out(2.6)' }, qAt);
        }
        tl.to(h, { opacity: 0, y: -10, scale: hookFit*0.985, duration: hOut, ease: 'power2.in' }, outAt);
      } else if (hs === 'quote') {
        gsap.set(h, { opacity: 0, y: 30, scale: hookFit*0.96 });
        tl.to(h, { opacity: 1, y: 0, scale: hookFit*1.02, duration: hIn, ease: 'power3.out' }, 0);
        tl.to(h, { y: 0, scale: hookFit, duration: hSettle, ease: 'power2.out' }, hIn);
        var qm = h.querySelector('.hf-hook-quote-mark');
        if (qm) {
          gsap.set(qm, { opacity: 0, scale: 0.5, y: 14 });
          tl.to(qm, { opacity: 1, scale: 1, y: 0, duration: hIn, ease: 'back.out(2)' }, 0.03);
        }
        var ul = h.querySelector('.hf-hook-underline');
        if (ul) {
          gsap.set(ul, { scaleX: 0, transformOrigin: 'left center' });
          tl.to(ul, { scaleX: 1, duration: Math.max(0.2, Math.min(0.48, hd * 0.35)), ease: 'power2.out' }, Math.max(0.12, hIn * 0.7));
        }
        tl.to(h, { opacity: 0, y: -8, scale: hookFit*0.985, duration: hOut, ease: 'power2.in' }, outAt);
      } else {
        gsap.set(h, { opacity: 0, y: 38, scale: hookFit*0.82, rotate: -0.6 });
        tl.to(h, { opacity: 1, y: -2, scale: hookFit*1.035, rotate: 0, duration: hIn, ease: 'power3.out' }, 0);
        tl.to(h, { y: 0, scale: hookFit, duration: hSettle, ease: 'power2.out' }, hIn);
        var key = h.querySelector('.hf-hook-key');
        if (key) {
          var kAt = Math.max(0.05, hIn * 0.52);
          var kDur = Math.max(0.16, hIn * 1.15);
          gsap.set(key, { scale: 0.38, y: 28, rotate: -4, opacity: 0 });
          tl.to(key, { scale: 1.14, y: -2, rotate: 0, opacity: 1, duration: kDur, ease: 'back.out(2.8)' }, kAt);
          tl.to(key, { scale: 1, y: 0, duration: hSettle, ease: 'power2.out' }, kAt + kDur);
        }
        tl.to(h, { opacity: 0, y: -8, scale: hookFit*0.98, duration: hOut, ease: 'power2.in' }, outAt);
      }
    }
  }
  if (M.progress_bar) {
    var f = document.getElementById('hf-progress-fill');
    if (f) {
      gsap.set(f, { width: '0%' });
      tl.to(f, { width: '100%', duration: dur, ease: 'none' }, 0);
    }
  }
  (M.overlay_events || []).forEach(function(ev, i){
    var el = document.querySelector('.hf-event-' + i);
    if (!el) return;
    var st0 = Math.max(0, Number(ev.start_sec) || 0);
    var d = Math.max(0.3, Number(ev.duration_sec) || 0.5);
    var eIn = Math.max(0.10, Math.min(0.22, d * 0.28));
    var eSettle = Math.max(0.06, Math.min(0.18, d * 0.2));
    var eOut = Math.max(0.10, Math.min(0.30, d * 0.3));
    var outAt = Math.max(st0 + eIn + eSettle, st0 + d - eOut);
    var number = el.querySelector('.hf-counter-value, .hf-stat-value');
    if (number && number.scrollWidth > number.clientWidth) {
      number.style.fontSize = Math.floor(parseFloat(getComputedStyle(number).fontSize)*number.clientWidth/number.scrollWidth)+'px';
    }
    if (!ev.manual) place(el, ev.position.indexOf('top') === 0 ? 276 : 798, M.hook && st0 < M.hook.duration_sec);
    var eventFit = Number(el.dataset.fit) || 1;
    var meter = el.querySelector('.hf-meter');
    if (meter) tl.fromTo(meter, {scaleX:1}, {scaleX:0, ease:'none', duration:d}, st0);
    gsap.set(el, { opacity: 0, x: ev.position.indexOf('right') >= 0 ? 24 : -24, y: 16, scale: eventFit*0.91 });
    tl.to(el, { opacity: 1, x: 0, y: -3, scale: eventFit*1.035, duration: eIn, ease: 'power3.out' }, st0);
    tl.to(el, { y: 0, scale: eventFit, duration: eSettle, ease: 'power2.out' }, st0 + eIn);
    tl.to(el, { opacity: 0, y: -8, scale: eventFit*0.98, duration: eOut, ease: 'power2.in' }, outAt);
    var type = String(ev.type || '');
    if (type === 'counter_card') {
      var cval = el.querySelector('.hf-counter-value');
      if (cval) {
        var parsed = parseCounterValue(cval.getAttribute('data-counter-target') || cval.textContent || '');
        if (parsed) {
          // Seeking frames may suppress callbacks. Timeline sets also work out of order.
          var run = Math.min(.92, d * .52);
          var steps = Math.ceil(run*M.fps);
          for (var n=0; n<=steps; n++) {
            var value = parsed.target*(1-Math.pow(1-n/steps,3));
            tl.set(cval, {textContent:n === steps ? cval.getAttribute('data-counter-target') : parsed.format(value)}, st0+run*n/steps);
          }
        }
      }
    } else if (type === 'list_card') {
      var items = el.querySelectorAll('.hf-list-item');
      for (var j = 0; j < items.length; j++) {
        gsap.set(items[j], { opacity: 0, x: -18 });
        tl.to(items[j], { opacity: 1, x: 0, duration: Math.max(0.12, eIn), ease: 'power2.out' }, st0 + eIn + j * 0.09);
      }
    } else if (type === 'compare_card') {
      var cols = el.querySelectorAll('.hf-compare-col');
      if (cols[0]) {
        gsap.set(cols[0], { opacity: 0, x: -18 });
        tl.to(cols[0], { opacity: 1, x: 0, duration: Math.max(0.14, eIn * 1.2), ease: 'power2.out' }, st0 + eIn * 0.5);
      }
      if (cols[1]) {
        gsap.set(cols[1], { opacity: 0, x: 18 });
        tl.to(cols[1], { opacity: 1, x: 0, duration: Math.max(0.14, eIn * 1.2), ease: 'power2.out' }, st0 + eIn * 0.9);
      }
    } else if (type === 'chat_bubble') {
      var bubble = el.querySelector('.hf-chat-bubble');
      if (bubble) {
        gsap.set(bubble, { transformOrigin: '0% 100%', scale: 0.78, y: 12 });
        tl.to(bubble, { scale: 1, y: 0, duration: Math.max(0.16, eIn * 1.4), ease: 'back.out(2.2)' }, st0 + eIn * 0.35);
      }
    } else if (type === 'stat_card') {
      var sval = el.querySelector('.hf-stat-value');
      if (sval) {
        gsap.set(sval, { scale: 0.86, transformOrigin: '0% 50%' });
        tl.to(sval, { scale: 1, duration: Math.max(0.18, eIn * 1.4), ease: 'back.out(2)' }, st0 + eIn * 0.4);
      }
    }
  });
  if (tl.duration() < dur) tl.to({}, { duration: dur - tl.duration() }, tl.duration());
  window.__timelines = window.__timelines || {};
  window.__timelines['bocut_hf'] = tl;
})();
</script>"""


def _timeline_script(manifest: dict[str, Any]) -> str:
    """Детерминированный paused-GSAP timeline (локальный gsap.min.js, без CDN)."""
    manifest_json = _safe_json_for_script(manifest)
    return _TIMELINE_JS.replace("/*__MANIFEST__*/", manifest_json)


def _hook_markup(hook: dict[str, Any], style_id: str, hook_style_id: str) -> str:
    hook_dur = max(0.5, float(hook.get("duration_sec") or 0.0))
    text = str(hook.get("text") or "")
    classes = f"hf-hook hf-hook-{style_id} hf-hook-style-{hook_style_id}"
    if hook_style_id == "question":
        inner = (
            '<div class="hf-hook-qmark" aria-hidden="true">?</div>'
            '<div class="hf-hook-question-body">'
            '<div class="hf-hook-kicker">Вопрос дня</div>'
            f'<div class="hf-hook-text">{_esc(text)}</div>'
            "</div>"
        )
    elif hook_style_id == "quote":
        inner = (
            '<div class="hf-hook-quote-mark" aria-hidden="true">“</div>'
            '<div class="hf-hook-quote-body">'
            '<div class="hf-hook-kicker">Цитата стримера</div>'
            f'<div class="hf-hook-text">{_esc(text)}</div>'
            '<div class="hf-hook-underline"></div>'
            "</div>"
        )
    else:
        tokens = [w for w in text.split() if w]
        key_idx = -1
        key_len = -1
        for i, token in enumerate(tokens):
            core_len = len(re.sub(r"[^\wа-яё]", "", token, flags=re.IGNORECASE))
            if core_len > key_len:
                key_len = core_len
                key_idx = i
        rendered: list[str] = []
        for i, token in enumerate(tokens):
            if i == key_idx:
                rendered.append(f'<span class="hf-hook-key">{_esc(token)}</span>')
            else:
                rendered.append(_esc(token))
        inner = (
            '<div class="hf-hook-accent"></div>'
            '<div class="hf-hook-punch-body">'
            f'<div class="hf-hook-text">{" ".join(rendered)}</div>'
            "</div>"
        )
    return (
        f'<div id="hf-hook" class="{classes} clip" data-start="0" '
        f'data-duration="{hook_dur:.3f}">{inner}</div>'
    )


def _event_inner_html(ev: dict[str, Any]) -> str:
    etype = str(ev.get("type") or "")
    title = _esc(ev.get("title"))
    text = _esc(ev.get("text"))
    value = _esc(ev.get("value"))
    emoji = _esc(ev.get("emoji"))
    if etype == "stat_card":
        return (
            '<div class="hf-stat-card">'
            '<div class="hf-stat-bar"></div>'
            f'<div class="hf-stat-value">{value}</div>'
            + (f'<div class="hf-stat-title">{title}</div>' if title else "")
            + (f'<div class="hf-stat-text">{text}</div>' if text else "")
            + "</div>"
        )
    if etype == "counter_card":
        return (
            '<div class="hf-counter-card">'
            '<div class="hf-counter-bar"></div>'
            f'<div class="hf-counter-value" data-counter-target="{value}">{value}</div>'
            + (f'<div class="hf-counter-title">{title}</div>' if title else "")
            + (f'<div class="hf-counter-text">{text}</div>' if text else "")
            + "</div>"
        )
    if etype == "callout":
        return (
            '<div class="hf-callout">'
            '<div class="hf-callout-bar"></div>'
            '<div class="hf-callout-body">'
            + (f'<div class="hf-callout-title">{title}</div>' if title else "")
            + (f'<div class="hf-callout-text">{text}</div>' if text else "")
            + "</div></div>"
        )
    if etype == "list_card":
        items = ev.get("items") if isinstance(ev.get("items"), list) else []
        rows = []
        for idx, item in enumerate(items[:3]):
            rows.append(
                '<div class="hf-list-item">'
                f'<span class="hf-list-num">{idx + 1:02d}</span>'
                f'<span class="hf-list-text">{_esc(item)}</span>'
                "</div>"
            )
        return (
            '<div class="hf-list-card">'
            '<div class="hf-list-bar"></div>'
            '<div class="hf-list-body">'
            + (f'<div class="hf-list-title">{title}</div>' if title else "")
            + f'<div class="hf-list-items">{"".join(rows)}</div>'
            + "</div></div>"
        )
    if etype == "compare_card":
        lt = _esc(ev.get("left_title") or "Было")
        lx = _esc(ev.get("left_text"))
        rt = _esc(ev.get("right_title") or "Стало")
        rx = _esc(ev.get("right_text"))
        return (
            '<div class="hf-compare-card">'
            '<div class="hf-compare-bar"></div>'
            + (f'<div class="hf-compare-title">{title}</div>' if title else "")
            + '<div class="hf-compare-grid">'
            f'<div class="hf-compare-col"><div class="hf-compare-label">{lt}</div>'
            f'<div class="hf-compare-text">{lx}</div></div>'
            '<div class="hf-compare-arrow" aria-hidden="true">→</div>'
            f'<div class="hf-compare-col"><div class="hf-compare-label">{rt}</div>'
            f'<div class="hf-compare-text">{rx}</div></div>'
            "</div>"
            + (f'<div class="hf-compare-caption">{text}</div>' if text else "")
            + "</div>"
        )
    if etype == "chat_bubble":
        author = str(ev.get("author") or "Чат")
        initial = next((ch for ch in author.strip() if ch.isalnum()), "Ч").upper()
        return (
            '<div class="hf-chat">'
            f'<div class="hf-chat-avatar" aria-hidden="true">{_esc(initial)}</div>'
            '<div class="hf-chat-bubble">'
            f'<div class="hf-chat-author">{_esc(author)}</div>'
            f'<div class="hf-chat-text">{text}</div>'
            "</div></div>"
        )
    if etype == "fact_badge":
        return (
            '<div class="hf-fact-badge">'
            '<div class="hf-fact-mark" aria-hidden="true">i</div>'
            '<div class="hf-fact-body">'
            + (f'<div class="hf-fact-title">{title}</div>' if title else "")
            + (f'<div class="hf-fact-text">{text}</div>' if text else "")
            + "</div></div>"
        )
    return (
        '<div class="hf-emoji-pop">'
        f'<div class="hf-emoji">{emoji or "✨"}</div>'
        + (f'<div class="hf-emoji-title">{title}</div>' if title else "")
        + (f'<div class="hf-emoji-text">{text}</div>' if text else "")
        + "</div>"
    )


def render_composition_html(manifest: dict[str, Any]) -> str:
    """Возвращает автономный HTML HyperFrames (локальный GSAP, прозрачный фон)."""
    style = normalize_style_id(manifest.get("style"))
    hook_style = normalize_hook_style(
        manifest.get("hook_style") or ((manifest.get("hook") or {}).get("style") if isinstance(manifest.get("hook"), dict) else "")
    )
    duration = float(manifest.get("duration") or 0.2)
    fps = int(manifest.get("fps") or HF_FPS)
    width = int(manifest.get("width") or HF_WIDTH)
    height = int(manifest.get("height") or HF_HEIGHT)
    phrases = manifest.get("phrases") or []
    hook = manifest.get("hook")
    events = manifest.get("overlay_events") or []
    progress = bool(manifest.get("progress_bar"))

    phrase_html: list[str] = []
    for idx, phrase in enumerate(phrases):
        phrase_start = float(phrase.get("start") or 0)
        phrase_end = max(phrase_start + 0.2, float(phrase.get("end") or (phrase_start + 0.3)))
        phrase_dur = max(0.2, phrase_end - phrase_start)
        word_html: list[str] = []
        for word in phrase.get("words") or []:
            mark = '<i class="hf-mark"></i>' if re.search(r"[!?%\d]|важно|главное", word["word"], re.I) else ""
            word_html.append(
                f'<span class="hf-word">{_esc(word.get("word"))}{mark}</span>'
            )
        phrase_html.append(
            f'<div id="phrase-{idx}" class="hf-phrase hf-style-{style} clip" data-phrase="{idx}" '
            f'data-start="{phrase_start:.3f}" data-duration="{phrase_dur:.3f}">'
            + " ".join(word_html)
            + "</div>"
        )

    hook_html = _hook_markup(hook, style, hook_style) if isinstance(hook, dict) and hook else ""

    event_html: list[str] = []
    for idx, ev in enumerate(events):
        etype = str(ev.get("type") or "callout")
        pos = str(ev.get("position") or "top_left")
        inner = _event_inner_html(ev)
        if etype not in {"emoji_pop", "chat_bubble"}:
            inner += '<i class="hf-meter"></i>'
        if ev.get("manual"):
            # Keep the user's scale on a separate node so GSAP only scales the entrance.
            inner = '<div class="hf-manual-content">' + inner + '</div>'
        ev_start = float(ev.get("start_sec") or 0.0)
        ev_dur = max(0.3, float(ev.get("duration_sec") or 0.5))
        event_html.append(
            f'<div id="accent-{idx}" class="hf-event hf-event-{etype} hf-pos-{pos} hf-event-{idx} clip" '
            f'data-start="{ev_start:.3f}" data-duration="{ev_dur:.3f}">'
            + inner
            + "</div>"
        )

    progress_html = (
        '<div id="hf-progress" class="hf-progress">'
        '<div id="hf-progress-fill" class="hf-progress-fill"></div>'
        "</div>"
        if progress
        else ""
    )
    css = """
html,body{margin:0;padding:0;width:1080px;height:1920px;background:transparent!important;overflow:hidden;}
#root{position:relative;width:1080px;height:1920px;overflow:hidden;background:transparent;font-family:"Segoe UI","Montserrat",Arial,sans-serif;color:#F5F5F7;}
#hf-subs{position:absolute;left:60px;right:60px;bottom:330px;height:340px;pointer-events:none;}
.hf-phrase{position:absolute;left:0;right:0;bottom:0;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:12px 16px;text-align:center;line-height:1.08;transform-origin:50% 80%;opacity:0;}
.hf-word{display:inline-block;transform-origin:50% 60%;will-change:transform,opacity;}
.hf-style-pop .hf-word{font-family:"Arial Black","Segoe UI",sans-serif;font-weight:900;font-size:78px;letter-spacing:.5px;text-transform:uppercase;color:#FFFFFF;text-shadow:0 4px 0 rgba(0,0,0,.55),3px 3px 0 #18181C,-2px -2px 0 #18181C,2px -2px 0 #18181C,-2px 2px 0 #18181C;opacity:.68;}
.hf-style-neon .hf-word{font-family:"Segoe UI",Arial,sans-serif;font-weight:800;font-size:74px;letter-spacing:1px;text-transform:uppercase;color:#F5F5F7;text-shadow:0 0 8px rgba(255,255,255,.85),0 0 20px rgba(255,255,255,.5);opacity:.66;}
.hf-style-plate .hf-word{font-family:"Segoe UI","Montserrat",Arial,sans-serif;font-weight:800;font-size:60px;color:#F5F5F7;background:rgba(17,17,20,.88);border:2px solid rgba(255,255,255,.14);border-radius:22px;padding:10px 24px 14px;box-shadow:0 8px 22px rgba(0,0,0,.30);opacity:.72;}
#hf-hook{position:absolute;left:64px;right:64px;top:300px;display:flex;align-items:center;justify-content:flex-start;gap:18px;padding:24px 32px;border-radius:26px;background:rgba(17,17,20,.92);border:2px solid rgba(255,255,255,.16);box-shadow:0 18px 44px rgba(0,0,0,.38);transform-origin:50% 50%;opacity:0;will-change:transform,opacity;color:#F5F5F7;}
.hf-hook-accent{width:12px;align-self:stretch;border-radius:999px;background:#FFFFFF;flex:0 0 auto;}
.hf-hook-neon .hf-hook-accent{background:#F5F5F7;}
.hf-hook-punch-body{min-width:0;flex:1 1 auto;}
.hf-hook-text{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:56px;line-height:1.12;color:#F5F5F7;text-align:left;overflow-wrap:anywhere;}
.hf-hook-key{display:inline-block;color:#F5F5F7;padding:0 4px;transform-origin:50% 60%;}
#hf-hook.hf-hook-style-question{padding:24px 30px;border-left:2px solid rgba(255,255,255,.45);}
.hf-hook-qmark{flex:0 0 auto;width:96px;height:96px;border-radius:24px;background:#FFFFFF;color:#09090B;font-family:"Arial Black","Segoe UI",sans-serif;font-size:68px;font-weight:900;line-height:96px;text-align:center;box-shadow:0 8px 20px rgba(0,0,0,.28);}
.hf-hook-question-body,.hf-hook-quote-body{min-width:0;flex:1 1 auto;}
.hf-hook-kicker{font-family:"Segoe UI",Arial,sans-serif;font-size:23px;font-weight:700;line-height:1.2;letter-spacing:2px;text-transform:uppercase;color:#F5F5F7;margin-bottom:8px;}
.hf-hook-style-question .hf-hook-text{font-size:50px;}
#hf-hook.hf-hook-style-quote{display:block;padding:28px 34px 30px 96px;}
.hf-hook-quote-mark{position:absolute;left:26px;top:2px;font-family:Georgia,"Times New Roman",serif;font-size:132px;line-height:1;color:#FFFFFF;opacity:.92;}
.hf-hook-style-quote .hf-hook-text{font-size:48px;font-weight:800;line-height:1.16;}
.hf-hook-underline{height:8px;border-radius:999px;background:#FFFFFF;margin-top:16px;transform-origin:left center;}
#hf-progress{position:absolute;left:64px;right:64px;top:6px;width:auto;height:6px;border-radius:999px;background:rgba(255,255,255,.18);overflow:hidden;box-shadow:0 1px 6px rgba(0,0,0,.25);}
.hf-progress-fill{height:100%;width:0%;border-radius:999px;background:#FFFFFF;}
.hf-event{position:absolute;width:430px;transform-origin:50% 50%;opacity:0;will-change:transform,opacity;}
.hf-pos-top_left{left:64px;top:300px;}
.hf-pos-top_right{right:64px;top:300px;}
.hf-pos-mid_left{left:64px;top:760px;}
.hf-pos-mid_right{right:64px;top:760px;}
.hf-stat-card,.hf-counter-card{position:relative;padding:22px 26px 22px 30px;border-radius:24px;background:rgba(17,17,20,.90);border:2px solid rgba(255,255,255,.15);box-shadow:0 16px 38px rgba(0,0,0,.36);color:#F5F5F7;overflow:hidden;}
.hf-stat-bar,.hf-counter-bar{position:absolute;left:0;top:0;bottom:0;width:10px;background:#FFFFFF;}
.hf-stat-value{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:78px;line-height:1;color:#F5F5F7;letter-spacing:-1px;transform-origin:0% 50%;overflow-wrap:anywhere;}
.hf-stat-title,.hf-counter-title{margin-top:10px;font-size:29px;font-weight:800;line-height:1.15;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-stat-text,.hf-counter-text{margin-top:6px;font-size:22px;line-height:1.25;color:#A1A1AA;overflow-wrap:anywhere;}
.hf-counter-value{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:70px;line-height:1.02;color:#F5F5F7;letter-spacing:-1px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere;}
.hf-callout{display:flex;gap:16px;padding:22px 24px;border-radius:22px;background:rgba(17,17,20,.90);border:2px solid rgba(255,255,255,.15);box-shadow:0 16px 38px rgba(0,0,0,.36);color:#F5F5F7;}
.hf-callout-bar{width:9px;border-radius:999px;background:#FFFFFF;flex:0 0 auto;}
.hf-callout-title{font-size:28px;font-weight:800;line-height:1.15;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-callout-text{margin-top:6px;font-size:27px;font-weight:700;line-height:1.24;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-emoji-pop{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;text-align:center;}
.hf-emoji{font-size:108px;line-height:1;text-shadow:0 8px 14px rgba(0,0,0,.32);}
.hf-emoji-title{font-size:30px;font-weight:800;line-height:1.15;color:#F5F5F7;text-shadow:0 2px 0 rgba(0,0,0,.55);}
.hf-emoji-text{font-size:22px;font-weight:700;line-height:1.25;color:#F5F5F7;text-shadow:0 2px 0 rgba(0,0,0,.55);}
.hf-list-card,.hf-compare-card{position:relative;padding:20px 22px 20px 26px;border-radius:22px;background:rgba(17,17,20,.90);border:2px solid rgba(255,255,255,.15);box-shadow:0 16px 38px rgba(0,0,0,.36);color:#F5F5F7;}
.hf-list-bar,.hf-compare-bar{position:absolute;left:0;top:0;bottom:0;width:9px;background:#FFFFFF;}
.hf-list-title,.hf-compare-title{font-size:25px;font-weight:800;line-height:1.15;color:#F5F5F7;margin-bottom:12px;overflow-wrap:anywhere;}
.hf-list-items{display:flex;flex-direction:column;gap:10px;}
.hf-list-item{display:flex;align-items:flex-start;gap:12px;line-height:1.2;will-change:transform,opacity;}
.hf-list-num{flex:0 0 auto;font-family:"Montserrat",Arial,sans-serif;font-size:24px;font-weight:900;color:#F5F5F7;font-variant-numeric:tabular-nums;}
.hf-list-text{font-size:25px;font-weight:700;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-compare-grid{display:grid;grid-template-columns:minmax(0,1fr) 26px minmax(0,1fr);align-items:stretch;gap:8px;}
.hf-compare-col{padding:12px 12px 12px 14px;border-radius:14px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.10);min-width:0;will-change:transform,opacity;}
.hf-compare-label{font-size:18px;font-weight:700;line-height:1.15;color:#A1A1AA;text-transform:uppercase;letter-spacing:.8px;margin-bottom:6px;overflow-wrap:anywhere;}
.hf-compare-text{font-size:22px;font-weight:700;line-height:1.22;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-compare-arrow{display:flex;align-items:center;justify-content:center;font-size:26px;font-weight:800;color:#F5F5F7;}
.hf-compare-caption{margin-top:10px;font-size:20px;line-height:1.25;color:#A1A1AA;overflow-wrap:anywhere;}
.hf-chat{display:flex;align-items:flex-end;gap:12px;}
.hf-chat-avatar{flex:0 0 auto;width:64px;height:64px;border-radius:20px;background:#FFFFFF;color:#09090B;font-family:"Arial Black",Arial,sans-serif;font-size:30px;font-weight:900;line-height:64px;text-align:center;box-shadow:0 8px 18px rgba(0,0,0,.28);}
.hf-chat-bubble{position:relative;min-width:0;flex:1 1 auto;padding:16px 20px 18px;border-radius:22px 22px 22px 6px;background:rgba(17,17,20,.92);border:2px solid rgba(255,255,255,.16);box-shadow:0 16px 38px rgba(0,0,0,.36);transform-origin:0% 100%;}
.hf-chat-author{font-size:21px;font-weight:800;line-height:1.2;color:#F5F5F7;margin-bottom:4px;overflow-wrap:anywhere;}
.hf-chat-text{font-size:27px;font-weight:700;line-height:1.24;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-fact-badge{display:flex;align-items:center;gap:14px;padding:14px 20px 14px 16px;border-radius:18px;background:rgba(17,17,20,.92);border:2px solid rgba(255,255,255,.42);box-shadow:0 14px 34px rgba(0,0,0,.34);color:#F5F5F7;}
.hf-fact-mark{flex:0 0 auto;width:44px;height:44px;border-radius:14px;background:#FFFFFF;color:#09090B;font-family:"Arial Black",Arial,sans-serif;font-size:24px;font-weight:900;line-height:44px;text-align:center;}
.hf-fact-body{min-width:0;flex:1 1 auto;}
.hf-fact-title{font-size:26px;font-weight:800;line-height:1.16;color:#F5F5F7;overflow-wrap:anywhere;}
.hf-fact-text{margin-top:3px;font-size:20px;font-weight:600;line-height:1.24;color:#A1A1AA;overflow-wrap:anywhere;}
#hf-subs{top:78%;left:50%;right:auto;width:960px;height:0;translate:-50% 0}
.hf-phrase{right:auto;transform-origin:center;gap:26px 40px;line-height:1.13}
#hf-subs .hf-word{position:relative;flex:none;white-space:nowrap;letter-spacing:-.02em;text-shadow:0 6px 10px rgba(0,0,0,.65)}
#hf-subs .hf-style-neon .hf-word{text-shadow:0 0 16px currentColor,0 6px 8px #111114}
#hf-subs .hf-style-plate .hf-word{border-radius:24px;padding:8px 18px 14px;border-width:4px}
.hf-mark,.hf-meter{position:absolute;height:7px;bottom:-9px;left:0;right:0;border-radius:6px;transform:scaleX(0)}
.hf-meter{left:18px;right:18px;bottom:0;background:var(--ink);transform-origin:left center}
.hf-event,#hf-hook{--ink:#FFFFFF;font-family:"Segoe UI",Arial,sans-serif}
.hf-event{width:472px}
.hf-event>div:not(.hf-chat,.hf-manual-content),.hf-chat-bubble,#hf-hook{background:rgba(17,17,20,.72);border:1px solid rgba(255,255,255,.18);box-shadow:0 16px 40px rgba(0,0,0,.34);backdrop-filter:blur(10px)}
.hf-event-stat_card,.hf-event-compare_card,.hf-event-chat_bubble,#hf-hook.hf-hook-style-question{--ink:#FFFFFF}
.hf-event-callout,.hf-event-emoji_pop,#hf-hook.hf-hook-style-punch{--ink:#F5F5F7}
.hf-counter-value,.hf-stat-value{white-space:nowrap;letter-spacing:-2px;font-variant-numeric:tabular-nums}
.hf-counter-value,.hf-stat-value,.hf-chat-author,.hf-callout-title,.hf-compare-arrow,.hf-hook-key,.hf-hook-quote-mark,.hf-hook-kicker{color:var(--ink)}
.hf-stat-bar,.hf-counter-bar,.hf-list-bar,.hf-compare-bar,.hf-callout-bar,.hf-chat-avatar,.hf-fact-mark,.hf-hook-underline,.hf-hook-accent,.hf-hook-qmark{background:var(--ink)}
.hf-fact-badge,.hf-chat-bubble{padding:18px 22px}
.hf-event .hf-emoji-pop{width:fit-content;margin:auto;border-radius:36px;padding:20px 30px}
.hf-list-num{color:#09090B;background:var(--ink);padding:3px 9px;border-radius:10px}
.hf-list-text,.hf-callout>div{min-width:0}
.hf-callout-text,.hf-fact-title,.hf-chat-text,.hf-counter-title,.hf-stat-title{font-size:32px}
.hf-compare-text,.hf-list-text,.hf-fact-text{font-size:29px}
.hf-event-callout .hf-callout{padding:18px 22px 24px;background:transparent;border:0;box-shadow:none}
.hf-event-counter_card .hf-counter-card,.hf-event-stat_card .hf-stat-card{background:transparent;border:0;box-shadow:none;padding:18px 22px 20px}
.hf-event-counter_card .hf-counter-bar,.hf-event-stat_card .hf-stat-bar{width:5px;border-radius:5px}
.hf-event-fact_badge .hf-fact-badge{background:rgba(17,17,20,.82);border-radius:999px;border-width:1px}
.hf-event-callout .hf-callout-bar{width:5px}
.hf-emoji-title{font-size:38px}
.hf-compare-col:last-child{border-color:var(--ink);background:#222228}
.hf-compare-col:last-child .hf-compare-label{color:var(--ink)}
.hf-hook-style-quote .hf-hook-text{font-style:italic}
.hf-hook-key{max-width:100%;overflow-wrap:anywhere}
"""
    zones = manifest.get("safe_zones") if isinstance(manifest.get("safe_zones"), dict) else SAFE_ZONE_RECTS
    for key, rect in zones.items():
        if not isinstance(rect, dict):
            continue
        x = int(rect.get("x", 64))
        y = int(rect.get("y", 300))
        w = int(rect.get("w", 430))
        if key.endswith("left"):
            css += f".hf-pos-{key}{{left:{x}px;top:{y}px;width:{w}px}}"
        else:
            right = max(0, width - x - w)
            css += f".hf-pos-{key}{{right:{right}px;top:{y}px;width:{w}px}}"
    for i, ev in enumerate(events):
        if ev.get("manual"):
            selector = f".hf-event-{i}"
            if "x" in ev:
                x, y = bounded(ev["x"], 50, 0, 100), bounded(ev.get("y"), 50, 0, 100)
                css += f"{selector}{{left:{x}%;top:{y}%;right:auto;translate:-50% -50%}}"
            scale = bounded(ev.get("scale"), 1, .4, 2)
            css += f"{selector}>.hf-manual-content{{position:relative;scale:{scale};border-radius:24px}}"
            accent = color(ev.get("accent"), "#FFFFFF")
            css += f"{selector}{{--ink:{accent}}}{selector}>div{{border:3px solid {accent}}}"
    t = manifest.get("typography") or {}
    if "hook_x_pct" in t:
        x = bounded(t.get("hook_x_pct"), 50, 10, 90)
        y = bounded(t.get("hook_y_pct"), 20, 8, 88)
        size = bounded(t.get("hook_font_size"), 58, 28, 110)
        width_pct = bounded(t.get("hook_max_width_pct"), 84, 50, 96)
        face = font(t.get("hook_font_name"))
        fg = color(t.get("hook_text_color"), "#FFFFFF")
        bg = {"none": "transparent", "light_box": "#FFFFFF", "accent_box": "#FACC15"}.get(str(t.get("hook_bg_style")), "#000000")
        if bg != "transparent":
            bg += f"{round(255*bounded(t.get('hook_bg_opacity'), .75, 0, 1)):02x}"
        css += f'#hf-hook{{left:{x}%;top:{y}%;right:auto;width:{width_pct}%;box-sizing:border-box;translate:-50% -50%;background:{bg}}}'
        css += f'#hf-hook .hf-hook-text{{font-family:"{face}",sans-serif;font-size:{size}px;color:{fg}}}'
    if t:
        from core.transcriber import KARAOKE_ACCENTS

        accent = KARAOKE_ACCENTS.get(str(t.get("sub_accent")))
        if accent and not color(t.get("sub_accent_color"), ""):
            t = {**t, "sub_accent_color": "#" + accent}
            manifest = {**manifest, "typography": t}
        x = bounded(t.get("subtitle_x_pct"), 50, 5, 95)
        auto_y = min(78, 89 - bounded(t.get("cam_pct"), 0, 0, 50)) if t.get("cam_top") is False else 78
        y = bounded(t.get("subtitle_y_pct"), auto_y, 10, 92)
        face = font(t.get("sub_font"))
        size = bounded(t.get("sub_size"), 96, 24, 200)
        caps = "uppercase" if t.get("sub_caps", t.get("uppercase", True)) else "none"
        css += f'#hf-subs{{left:{x}%;top:{y}%;width:960px;height:0;translate:-50% 0}}'
        css += f'#hf-subs .hf-word{{font-family:"{face}",sans-serif;font-size:{size}px;text-transform:{caps}}}'
    outline = color(t.get("sub_outline_color"), "#111114")
    stroke = bounded(t.get("sub_outline_width"), 5, 0, 14) if t.get("sub_outline_enabled", True) else 0
    css += f"#hf-subs .hf-word{{-webkit-text-stroke:{stroke*2}px {outline};paint-order:stroke fill}}"
    script = _timeline_script(manifest)
    return (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        "<title>boCut HyperFrames Overlay</title>\n"
        '<script src="./vendor/gsap.min.js"></script>\n'
        f"<style>{css}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<div id="root" data-composition-id="bocut_hf" data-start="0" '
        f'data-duration="{duration:.3f}" data-fps="{fps}" '
        f'data-width="{width}" data-height="{height}">\n'
        f'<div id="hf-subs" class="hf-layer">{"".join(phrase_html)}</div>\n'
        f"{hook_html}\n"
        f"{progress_html}\n"
        f'<div id="hf-events" class="hf-layer">{"".join(event_html)}</div>\n'
        "</div>\n"
        f"{script}\n"
        f'<script type="application/json" id="hf-manifest">{_safe_json_for_script(manifest)}</script>\n'
        "</body>\n"
        "</html>\n"
    )


def write_composition(
    project_dir: Path | str,
    manifest: dict[str, Any],
    *,
    gsap_source: Path | str | None = None,
) -> dict[str, Path]:
    """Пишет index.html, manifest.json и локальный vendor/gsap.min.js."""
    root = Path(project_dir)
    root.mkdir(parents=True, exist_ok=True)
    html_path = root / "index.html"
    manifest_path = root / "manifest.json"
    document = render_composition_html(manifest)
    if "Montserrat ExtraBold" in document:
        from core.runtime import fonts_dir

        local_font = fonts_dir() / "Montserrat-ExtraBold.ttf"
        if local_font.is_file():
            (root / "vendor").mkdir(exist_ok=True)
            shutil.copyfile(local_font, root / "vendor" / local_font.name)
            document = document.replace("<style>", '<style>@font-face{font-family:"Montserrat ExtraBold";'
                                        'src:url("./vendor/Montserrat-ExtraBold.ttf");font-weight:800 900}', 1)
    html_path.write_text(document, encoding="utf-8")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    out: dict[str, Path] = {
        "html": html_path,
        "manifest": manifest_path,
        "project_dir": root,
    }
    if gsap_source is not None:
        src = Path(gsap_source)
        if src.is_file():
            vendor_dir = root / "vendor"
            vendor_dir.mkdir(parents=True, exist_ok=True)
            dst = vendor_dir / "gsap.min.js"
            shutil.copy2(src, dst)
            out["gsap"] = dst
    return out


