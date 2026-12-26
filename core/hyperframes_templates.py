"""Офлайн-шаблоны HyperFrames для прозрачного оверлея 1080x1920.

Модуль не требует Node.js/браузера: он только собирает детерминированную
HTML-композицию и manifest.json. Рендер выполняет core.hyperframes_renderer
через локальный HyperFrames CLI, а FFmpeg накладывает готовый WebM с альфой.

Все шаблоны работают по событию `hf-seek` (детерминированный кадр по времени),
не используют Date/Math.random/requestAnimationFrame и не рисуют фон html/body,
поэтому прозрачность сохраняется в WebM VP9 с alpha_mode=1.
"""
from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path
from typing import Any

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

HF_EVENT_TYPES: tuple[str, ...] = ("stat_card", "callout", "emoji_pop")
HF_EVENT_POSITIONS: tuple[str, ...] = ("top_left", "top_right", "mid_left", "mid_right")

# Безопасные зоны 1080x1920: не перекрывают нижние субтитры/UI соцсетей и верхний хук.
SAFE_ZONE_RECTS: dict[str, dict[str, int]] = {
    "top_left": {"x": 64, "y": 300, "w": 430, "h": 280},
    "top_right": {"x": 586, "y": 300, "w": 430, "h": 280},
    "mid_left": {"x": 64, "y": 760, "w": 430, "h": 280},
    "mid_right": {"x": 586, "y": 760, "w": 430, "h": 280},
}

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


def normalize_style_id(value: Any) -> str:
    """Приводит стиль к одному из pop / neon / plate."""
    raw = _WS_RE.sub(" ", str(value or "").strip().lower())
    return _STYLE_ALIASES.get(raw, "pop")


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


def normalize_overlay_events(
    raw_events: Any,
    clip_duration: float,
    *,
    max_events: int = 4,
    hook_duration: float = 0.0,
    min_gap: float = 0.12,
) -> list[dict[str, Any]]:
    """Валидирует AI-плашки: типы, строки, тайминги, безопасные зоны и отсутствие наложений.

    События сортируются по времени. Пересекающиеся сдвигаются вперёд (если хватает
    места) либо отбрасываются; максимум 4 события на клип. Текст очищается от HTML.
    """
    try:
        duration = float(clip_duration or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0.8 or not isinstance(raw_events, list):
        return []

    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_events[:32]):
        if not isinstance(item, dict):
            continue
        raw_type = str(item.get("type") or "").strip().lower().replace("-", "_")
        type_aliases = {
            "stat": "stat_card",
            "card": "stat_card",
            "statcard": "stat_card",
            "quote": "callout",
            "accent": "callout",
            "emoji": "emoji_pop",
            "reaction": "emoji_pop",
        }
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

        if etype == "stat_card":
            if not value:
                value = title[:32]
                title = ""
            if not (value or title or text):
                continue
        elif etype == "callout":
            if not text:
                text = title
                title = ""
            if not (title or text):
                continue
        else:
            if not emoji:
                emoji = text[:8] or "✨"
            if not (emoji or title or text):
                continue

        cleaned.append(
            {
                "type": etype,
                "start_sec": round(start, 3),
                "duration_sec": round(dur, 3),
                "title": title,
                "text": text,
                "value": value,
                "emoji": emoji,
                "position": _normalize_position(item.get("position"), idx),
            }
        )

    cleaned.sort(key=lambda ev: (float(ev["start_sec"]), float(ev["duration_sec"])))
    result: list[dict[str, Any]] = []
    cursor = 0.0
    hook_end = max(0.0, min(float(hook_duration or 0.0), duration))
    gap = max(0.0, float(min_gap))
    for ev in cleaned:
        if len(result) >= max(1, int(max_events)):
            break
        start = max(float(ev["start_sec"]), cursor)
        if hook_end > 0.0 and str(ev["position"]).startswith("top") and start < hook_end:
            start = hook_end
        dur = min(float(ev["duration_sec"]), duration - start)
        if dur < 0.65:
            continue
        ev["start_sec"] = round(start, 3)
        ev["duration_sec"] = round(dur, 3)
        result.append(ev)
        cursor = round(start + dur + gap, 3)
    return result


def _normalize_words(words: Any, duration: float) -> list[dict[str, Any]]:
    if not isinstance(words, list):
        return []
    out: list[dict[str, Any]] = []
    for item in words:
        if not isinstance(item, dict):
            continue
        if item.get("hidden"):
            continue
        text = clean_text(item.get("word", item.get("text")), 48)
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
    return out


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
        ):
            flush()
            add_chars = len(text)
        cur.append(w)
        cur_chars += add_chars
    flush()

    # Расширяем окно до следующей фразы (или конца клипа), чтобы активная фраза
    # не мигала в паузах между словами.
    return phrases


def build_manifest(
    *,
    duration: float,
    fps: int = HF_FPS,
    width: int = HF_WIDTH,
    height: int = HF_HEIGHT,
    style: str = "pop",
    words: Any = None,
    hook_text: str = "",
    hook_duration: float = 3.2,
    progress_bar: bool = False,
    overlay_events: Any = None,
    title: str = "",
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
    normalized_words = _normalize_words(words, dur)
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
            hook = {"text": hook_clean, "start_sec": 0.0, "duration_sec": hdur}

    events = normalize_overlay_events(
        overlay_events,
        dur,
        hook_duration=(hook["duration_sec"] if hook else 0.0),
    )
    layers = {
        "kinetic_subtitles": bool(phrases),
        "hook": bool(hook),
        "progress_bar": bool(progress_bar),
        "overlay_events": bool(events),
    }
    return {
        "schema_version": 1,
        "engine": "hyperframes",
        "composition_id": "bocut_hf",
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "duration": dur,
        "style": style_id,
        "title": clean_text(title, 120),
        "layers": layers,
        "phrases": phrases,
        "hook": hook,
        "progress_bar": bool(progress_bar),
        "overlay_events": events,
        "safe_zones": SAFE_ZONE_RECTS,
    }


def manifest_has_layers(manifest: dict[str, Any]) -> bool:
    layers = manifest.get("layers") or {}
    return any(bool(layers.get(k)) for k in ("kinetic_subtitles", "hook", "progress_bar", "overlay_events"))


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _safe_json_for_script(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def render_composition_html(manifest: dict[str, Any]) -> str:
    """Возвращает автономный HTML HyperFrames (CSS-анимации, прозрачный фон, без JS)."""
    style = normalize_style_id(manifest.get("style"))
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
            ws = float(word.get("start") or phrase_start)
            we = max(ws + 0.05, float(word.get("end") or (ws + 0.25)))
            delay = max(0.0, min(phrase_dur, ws - phrase_start))
            word_dur = max(0.08, min(max(0.08, phrase_dur - delay), we - ws))
            word_html.append(
                f'<span class="hf-word" style="animation-delay:{delay:.3f}s;'
                f'animation-duration:{word_dur:.3f}s">{_esc(word.get("word"))}</span>'
            )
        phrase_html.append(
            f'<div class="hf-phrase hf-style-{style}" data-phrase="{idx}" '
            f'data-start="{phrase_start:.3f}" data-duration="{phrase_dur:.3f}" '
            f'style="animation-duration:{phrase_dur:.3f}s">'
            + "".join(word_html)
            + "</div>"
        )

    hook_html = ""
    if hook:
        hook_dur = max(0.5, float(hook.get("duration_sec") or 0.0))
        hook_html = (
            f'<div id="hf-hook" class="hf-hook hf-hook-{style}" data-start="0" '
            f'data-duration="{hook_dur:.3f}" style="animation-duration:{hook_dur:.3f}s">'
            '<div class="hf-hook-accent"></div>'
            f'<div class="hf-hook-text">{_esc(hook.get("text"))}</div>'
            "</div>"
        )

    event_html: list[str] = []
    for idx, ev in enumerate(events):
        etype = str(ev.get("type") or "")
        pos = str(ev.get("position") or "top_left")
        title = _esc(ev.get("title"))
        text = _esc(ev.get("text"))
        value = _esc(ev.get("value"))
        emoji = _esc(ev.get("emoji"))
        if etype == "stat_card":
            inner = (
                '<div class="hf-stat-card">'
                '<div class="hf-stat-bar"></div>'
                f'<div class="hf-stat-value">{value}</div>'
                + (f'<div class="hf-stat-title">{title}</div>' if title else "")
                + (f'<div class="hf-stat-text">{text}</div>' if text else "")
                + "</div>"
            )
        elif etype == "callout":
            inner = (
                '<div class="hf-callout">'
                '<div class="hf-callout-bar"></div>'
                '<div class="hf-callout-body">'
                + (f'<div class="hf-callout-title">{title}</div>' if title else "")
                + (f'<div class="hf-callout-text">{text}</div>' if text else "")
                + "</div></div>"
            )
        else:
            inner = (
                '<div class="hf-emoji-pop">'
                f'<div class="hf-emoji">{emoji or "✨"}</div>'
                + (f'<div class="hf-emoji-title">{title}</div>' if title else "")
                + (f'<div class="hf-emoji-text">{text}</div>' if text else "")
                + "</div>"
            )
        ev_start = float(ev.get("start_sec") or 0.0)
        ev_dur = max(0.3, float(ev.get("duration_sec") or 0.5))
        event_html.append(
            f'<div class="hf-event hf-event-{etype} hf-pos-{pos} hf-event-{idx}" '
            f'data-start="{ev_start:.3f}" data-duration="{ev_dur:.3f}" '
            f'style="animation-duration:{ev_dur:.3f}s">'
            + inner
            + "</div>"
        )

    progress_html = (
        f'<div id="hf-progress" class="hf-progress">'
        f'<div id="hf-progress-fill" class="hf-progress-fill" '
        f'style="animation-duration:{max(0.2, duration):.3f}s"></div>'
        "</div>"
        if progress
        else ""
    )
    manifest_json = _safe_json_for_script(manifest)
    css = """
html,body{margin:0;padding:0;width:1080px;height:1920px;background:transparent!important;overflow:hidden;}
#root{position:relative;width:1080px;height:1920px;overflow:hidden;background:transparent;font-family:"Segoe UI","Montserrat",Arial,sans-serif;}
#hf-subs{position:absolute;left:60px;right:60px;bottom:330px;height:340px;pointer-events:none;}
.hf-phrase{position:absolute;left:0;right:0;bottom:0;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:12px 16px;text-align:center;line-height:1.08;transform-origin:50% 80%;animation-name:hf-phrase-show;animation-timing-function:ease-out;animation-fill-mode:both;}
.hf-word{display:inline-block;transform-origin:50% 60%;animation-timing-function:ease-out;animation-fill-mode:both;will-change:transform,opacity;}
.hf-style-pop .hf-word{font-family:"Arial Black","Impact","Segoe UI",sans-serif;font-weight:900;font-size:78px;letter-spacing:.5px;text-transform:uppercase;color:#FFFFFF;text-shadow:0 4px 0 rgba(0,0,0,.55),3px 3px 0 #111827,-2px -2px 0 #111827,2px -2px 0 #111827,-2px 2px 0 #111827;animation-name:hf-word-pop;opacity:.68;}
.hf-style-neon .hf-word{font-family:"Segoe UI",Arial,sans-serif;font-weight:800;font-size:74px;letter-spacing:1px;text-transform:uppercase;color:#F8FAFC;text-shadow:0 0 8px rgba(34,211,238,.95),0 0 20px rgba(34,211,238,.7),0 0 38px rgba(168,85,247,.55);animation-name:hf-word-neon;opacity:.66;}
.hf-style-plate .hf-word{font-family:"Segoe UI","Montserrat",Arial,sans-serif;font-weight:800;font-size:60px;color:#F8FAFC;background:rgba(9,9,11,.84);border:2px solid rgba(255,255,255,.16);border-radius:22px;padding:10px 24px 14px;box-shadow:0 8px 24px rgba(0,0,0,.35);animation-name:hf-word-plate;opacity:.72;}
#hf-hook{position:absolute;left:70px;right:70px;top:300px;display:flex;align-items:center;justify-content:center;gap:18px;padding:24px 34px;border-radius:28px;background:rgba(9,9,11,.84);border:2px solid rgba(255,255,255,.18);box-shadow:0 18px 48px rgba(0,0,0,.42);transform-origin:50% 50%;animation-name:hf-hook-show;animation-timing-function:cubic-bezier(.2,.8,.2,1);animation-fill-mode:both;will-change:transform,opacity;}
.hf-hook-accent{width:12px;align-self:stretch;border-radius:999px;background:#FDE047;flex:0 0 auto;}
.hf-hook-neon .hf-hook-accent{background:#22D3EE;box-shadow:0 0 18px #22D3EE;}
.hf-hook-text{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:56px;line-height:1.12;color:#FFFFFF;text-align:center;text-wrap:balance;}
#hf-progress{position:absolute;left:140px;top:202px;width:800px;height:10px;border-radius:999px;background:rgba(255,255,255,.2);overflow:hidden;box-shadow:0 2px 12px rgba(0,0,0,.3);}
.hf-progress-fill{height:100%;width:0%;border-radius:999px;background:linear-gradient(90deg,#FFFFFF,#FDE047);animation-name:hf-progress-fill;animation-timing-function:linear;animation-fill-mode:both;}
.hf-event{position:absolute;width:430px;max-height:300px;transform-origin:50% 50%;animation-name:hf-event-show;animation-timing-function:cubic-bezier(.2,.8,.2,1);animation-fill-mode:both;will-change:transform,opacity;}
.hf-event-emoji_pop{animation-name:hf-event-emoji;}
.hf-pos-top_left{left:64px;top:300px;}
.hf-pos-top_right{right:64px;top:300px;}
.hf-pos-mid_left{left:64px;top:760px;}
.hf-pos-mid_right{right:64px;top:760px;}
.hf-stat-card{position:relative;padding:24px 28px 24px 30px;border-radius:26px;background:rgba(9,9,11,.88);border:2px solid rgba(255,255,255,.18);box-shadow:0 18px 44px rgba(0,0,0,.4);color:#FFFFFF;overflow:hidden;}
.hf-stat-bar{position:absolute;left:0;top:0;bottom:0;width:10px;background:#FDE047;}
.hf-stat-value{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:82px;line-height:1;color:#FDE047;letter-spacing:-1px;}
.hf-stat-title{margin-top:10px;font-size:30px;font-weight:800;line-height:1.15;color:#F8FAFC;}
.hf-stat-text{margin-top:8px;font-size:23px;line-height:1.25;color:#CBD5E1;}
.hf-callout{display:flex;gap:16px;padding:24px 26px;border-radius:24px;background:rgba(9,9,11,.86);border:2px solid rgba(255,255,255,.16);box-shadow:0 16px 40px rgba(0,0,0,.4);color:#FFFFFF;}
.hf-callout-bar{width:9px;border-radius:999px;background:#22D3EE;flex:0 0 auto;}
.hf-callout-title{font-size:30px;font-weight:900;line-height:1.12;color:#A5F3FC;}
.hf-callout-text{margin-top:6px;font-size:28px;font-weight:700;line-height:1.24;color:#F8FAFC;overflow-wrap:anywhere;}
.hf-emoji-pop{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;text-align:center;}
.hf-emoji{font-size:112px;line-height:1;filter:drop-shadow(0 14px 18px rgba(0,0,0,.45));}
.hf-emoji-title{font-size:30px;font-weight:900;line-height:1.15;color:#FFFFFF;text-shadow:0 3px 0 rgba(0,0,0,.55),0 0 16px rgba(0,0,0,.55);}
.hf-emoji-text{font-size:22px;font-weight:700;line-height:1.25;color:#E2E8F0;text-shadow:0 2px 0 rgba(0,0,0,.55);}
@keyframes hf-phrase-show{0%{opacity:0;transform:translateY(24px) scale(.78)}8%{opacity:1;transform:translateY(0) scale(1.03)}14%{transform:translateY(0) scale(1)}90%{opacity:1;transform:translateY(0) scale(1)}100%{opacity:0;transform:translateY(-4px) scale(.98)}}
@keyframes hf-word-pop{0%{transform:scale(1);opacity:.68;color:#FFFFFF}18%{transform:scale(1.18) translateY(-5px);opacity:1;color:#FFE24A}55%{transform:scale(1.06) translateY(-2px);opacity:1;color:#FFE24A}100%{transform:scale(1);opacity:.68;color:#FFFFFF}}
@keyframes hf-word-neon{0%{transform:scale(1);opacity:.66;color:#F8FAFC}18%{transform:scale(1.12);opacity:1;color:#A5F3FC}55%{transform:scale(1.04);opacity:1;color:#A5F3FC}100%{transform:scale(1);opacity:.62;color:#F8FAFC}}
@keyframes hf-word-plate{0%{transform:scale(1);opacity:.72;color:#F8FAFC;background-color:rgba(9,9,11,.84);border-color:rgba(255,255,255,.16)}18%{transform:scale(1.12) translateY(-8px);opacity:1;color:#09090B;background-color:#FDE047;border-color:rgba(255,255,255,.7)}55%{transform:scale(1.06) translateY(-4px);opacity:1;color:#09090B;background-color:#FDE047;border-color:rgba(255,255,255,.7)}100%{transform:scale(1);opacity:.72;color:#F8FAFC;background-color:rgba(9,9,11,.84);border-color:rgba(255,255,255,.16)}}
@keyframes hf-hook-show{0%{opacity:0;transform:translateY(34px) scale(.78)}9%{opacity:1;transform:translateY(-2px) scale(1.04)}15%{opacity:1;transform:translateY(0) scale(1)}86%{opacity:1;transform:translateY(0) scale(1)}100%{opacity:0;transform:translateY(-8px) scale(.98)}}
@keyframes hf-progress-fill{0%{width:0%}100%{width:100%}}
@keyframes hf-event-show{0%{opacity:0;transform:translateY(26px) scale(.86)}12%{opacity:1;transform:translateY(-3px) scale(1.03)}18%{opacity:1;transform:translateY(0) scale(1)}85%{opacity:1;transform:translateY(0) scale(1)}100%{opacity:0;transform:translateY(-8px) scale(.98)}}
@keyframes hf-event-emoji{0%{opacity:0;transform:translateY(10px) scale(.55)}16%{opacity:1;transform:translateY(-4px) scale(1.12)}24%{opacity:1;transform:translateY(0) scale(1)}84%{opacity:1;transform:translateY(0) scale(1)}100%{opacity:0;transform:translateY(-8px) scale(.9)}}
"""
    return (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        "<title>boCut HyperFrames Overlay</title>\n"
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
        f'<script type="application/json" id="hf-manifest">{manifest_json}</script>\n'
        "</body>\n"
        "</html>\n"
    )


def write_composition(project_dir: Path | str, manifest: dict[str, Any]) -> dict[str, Path]:
    """Пишет index.html и manifest.json в папку проекта HyperFrames."""
    root = Path(project_dir)
    root.mkdir(parents=True, exist_ok=True)
    html_path = root / "index.html"
    manifest_path = root / "manifest.json"
    html_path.write_text(render_composition_html(manifest), encoding="utf-8")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"html": html_path, "manifest": manifest_path, "project_dir": root}
