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
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return raw.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _timeline_script(manifest: dict[str, Any]) -> str:
    """Детерминированный paused-GSAP timeline (локальный gsap.min.js, без CDN)."""
    manifest_json = _safe_json_for_script(manifest)
    return (
        "<script>\n"
        "(function(){\n"
        f"  var M = {manifest_json};\n"
        "  if (!window.gsap) return;\n"
        "  var tl = gsap.timeline({ paused: true });\n"
        "  var dur = Math.max(0.2, Number(M.duration) || 0.2);\n"
        "  var STYLES = {\n"
        "    pop: {activeColor:'#FFE24A', dimColor:'#FFFFFF', activeScale:1.18, settleScale:1.06, activeY:-5, settleY:-2, endOpacity:0.68},\n"
        "    neon: {activeColor:'#A5F3FC', dimColor:'#F8FAFC', activeScale:1.12, settleScale:1.04, activeY:-5, settleY:-2, endOpacity:0.66},\n"
        "    plate: {activeColor:'#09090B', dimColor:'#F8FAFC', activeScale:1.12, settleScale:1.06, activeY:-8, settleY:-4, endOpacity:0.72, dimBg:'rgba(9,9,11,0.84)', activeBg:'#FDE047', dimBorder:'rgba(255,255,255,0.16)', activeBorder:'rgba(255,255,255,0.7)'}\n"
        "  };\n"
        "  var st = STYLES[M.style] || STYLES.pop;\n"
        "  function baseVars() {\n"
        "    var v = { scale: 1, y: 0, opacity: st.endOpacity, color: st.dimColor };\n"
        "    if (M.style === 'plate') { v.backgroundColor = st.dimBg; v.borderColor = st.dimBorder; }\n"
        "    return v;\n"
        "  }\n"
        "  (M.phrases || []).forEach(function(p, i){\n"
        "    var el = document.querySelector('.hf-phrase[data-phrase=\"' + i + '\"]');\n"
        "    if (!el) return;\n"
        "    var st0 = Number(p.start) || 0;\n"
        "    var pEnd = Math.max(st0 + 0.2, Number(p.end) || (st0 + 0.3));\n"
        "    var pDur = Math.max(0.2, pEnd - st0);\n"
        "    var inDur = Math.max(0.08, Math.min(0.14, pDur * 0.4));\n"
        "    var settleDur = Math.max(0.06, Math.min(0.10, pDur * 0.3));\n"
        "    var fadeDur = Math.max(0.08, Math.min(0.28, pDur * 0.3));\n"
        "    gsap.set(el, { opacity: 0, y: 24, scale: 0.78 });\n"
        "    tl.to(el, { opacity: 1, y: 0, scale: 1.03, duration: inDur, ease: 'power2.out' }, st0);\n"
        "    tl.to(el, { scale: 1, duration: settleDur, ease: 'power2.out' }, st0 + inDur);\n"
        "    tl.to(el, { opacity: 0, y: -4, scale: 0.98, duration: fadeDur, ease: 'power2.in' }, Math.max(st0 + inDur + settleDur, pEnd - fadeDur));\n"
        "    var wordEls = el.querySelectorAll('.hf-word');\n"
        "    (p.words || []).forEach(function(w, j){\n"
        "      var wel = wordEls[j];\n"
        "      if (!wel) return;\n"
        "      var ws = Math.max(st0, Number(w.start) || st0);\n"
        "      var we = Math.min(pEnd, Number(w.end) || (ws + 0.25));\n"
        "      var wDur = Math.max(0.06, Math.min(0.12, Math.max(0.06, we - ws)));\n"
        "      var active = { scale: st.activeScale, y: st.activeY, opacity: 1, color: st.activeColor, duration: wDur, ease: 'back.out(2)' };\n"
        "      if (M.style === 'plate') { active.backgroundColor = st.activeBg; active.borderColor = st.activeBorder; }\n"
        "      gsap.set(wel, baseVars());\n"
        "      tl.to(wel, active, ws);\n"
        "      tl.to(wel, { scale: st.settleScale, y: st.settleY, duration: 0.14, ease: 'power2.out' }, ws + wDur);\n"
        "      tl.to(wel, Object.assign({ duration: 0.2, ease: 'power2.in' }, baseVars()), Math.max(ws + wDur + 0.14, we));\n"
        "    });\n"
        "  });\n"
        "  if (M.hook) {\n"
        "    var h = document.getElementById('hf-hook');\n"
        "    if (h) {\n"
        "      var hd = Math.max(0.5, Number(M.hook.duration_sec) || 0.5);\n"
        "      var hIn = Math.max(0.08, Math.min(0.28, hd * 0.2));\n"
        "      var hSettle = Math.max(0.06, Math.min(0.2, hd * 0.12));\n"
        "      var hOut = Math.max(0.08, Math.min(0.36, hd * 0.25));\n"
        "      gsap.set(h, { opacity: 0, y: 34, scale: 0.78 });\n"
        "      tl.to(h, { opacity: 1, y: -2, scale: 1.04, duration: hIn, ease: 'power2.out' }, 0);\n"
        "      tl.to(h, { y: 0, scale: 1, duration: hSettle, ease: 'power2.out' }, hIn);\n"
        "      tl.to(h, { opacity: 0, y: -8, scale: 0.98, duration: hOut, ease: 'power2.in' }, Math.max(hIn + hSettle, hd - hOut));\n"
        "    }\n"
        "  }\n"
        "  if (M.progress_bar) {\n"
        "    var f = document.getElementById('hf-progress-fill');\n"
        "    if (f) {\n"
        "      gsap.set(f, { width: '0%' });\n"
        "      tl.to(f, { width: '100%', duration: dur, ease: 'none' }, 0);\n"
        "    }\n"
        "  }\n"
        "  (M.overlay_events || []).forEach(function(ev, i){\n"
        "    var el = document.querySelector('.hf-event-' + i);\n"
        "    if (!el) return;\n"
        "    var st0 = Number(ev.start_sec) || 0;\n"
        "    var d = Math.max(0.3, Number(ev.duration_sec) || 0.5);\n"
        "    var eIn = Math.max(0.06, Math.min(0.14, d * 0.25));\n"
        "    var eSettle = Math.max(0.05, Math.min(0.10, d * 0.2));\n"
        "    var eOut = Math.max(0.08, Math.min(0.28, d * 0.3));\n"
        "    gsap.set(el, { opacity: 0, y: 26, scale: 0.86 });\n"
        "    tl.to(el, { opacity: 1, y: -3, scale: 1.03, duration: eIn, ease: 'power2.out' }, st0);\n"
        "    tl.to(el, { y: 0, scale: 1, duration: eSettle, ease: 'power2.out' }, st0 + eIn);\n"
        "    tl.to(el, { opacity: 0, y: -8, scale: 0.98, duration: eOut, ease: 'power2.in' }, Math.max(st0 + eIn + eSettle, st0 + d - eOut));\n"
        "  });\n"
        "  if (tl.duration() < dur) tl.to({}, { duration: dur - tl.duration() }, tl.duration());\n"
        "  window.__timelines = window.__timelines || {};\n"
        "  window.__timelines['bocut_hf'] = tl;\n"
        "})();\n"
        "</script>"
    )


def render_composition_html(manifest: dict[str, Any]) -> str:
    """Возвращает автономный HTML HyperFrames (локальный GSAP, прозрачный фон)."""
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
            word_html.append(
                f'<span class="hf-word">{_esc(word.get("word"))}</span>'
            )
        phrase_html.append(
            f'<div class="hf-phrase hf-style-{style}" data-phrase="{idx}" '
            f'data-start="{phrase_start:.3f}" data-duration="{phrase_dur:.3f}">'
            + "".join(word_html)
            + "</div>"
        )

    hook_html = ""
    if hook:
        hook_dur = max(0.5, float(hook.get("duration_sec") or 0.0))
        hook_html = (
            f'<div id="hf-hook" class="hf-hook hf-hook-{style}" data-start="0" '
            f'data-duration="{hook_dur:.3f}">'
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
#root{position:relative;width:1080px;height:1920px;overflow:hidden;background:transparent;font-family:"Segoe UI","Montserrat",Arial,sans-serif;}
#hf-subs{position:absolute;left:60px;right:60px;bottom:330px;height:340px;pointer-events:none;}
.hf-phrase{position:absolute;left:0;right:0;bottom:0;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:12px 16px;text-align:center;line-height:1.08;transform-origin:50% 80%;opacity:0;}
.hf-word{display:inline-block;transform-origin:50% 60%;will-change:transform,opacity;}
.hf-style-pop .hf-word{font-family:"Arial Black","Segoe UI",sans-serif;font-weight:900;font-size:78px;letter-spacing:.5px;text-transform:uppercase;color:#FFFFFF;text-shadow:0 4px 0 rgba(0,0,0,.55),3px 3px 0 #111827,-2px -2px 0 #111827,2px -2px 0 #111827,-2px 2px 0 #111827;opacity:.68;}
.hf-style-neon .hf-word{font-family:"Segoe UI",Arial,sans-serif;font-weight:800;font-size:74px;letter-spacing:1px;text-transform:uppercase;color:#F8FAFC;text-shadow:0 0 8px rgba(34,211,238,.95),0 0 20px rgba(34,211,238,.7),0 0 38px rgba(168,85,247,.55);opacity:.66;}
.hf-style-plate .hf-word{font-family:"Segoe UI","Montserrat",Arial,sans-serif;font-weight:800;font-size:60px;color:#F8FAFC;background:rgba(9,9,11,.84);border:2px solid rgba(255,255,255,.16);border-radius:22px;padding:10px 24px 14px;box-shadow:0 8px 24px rgba(0,0,0,.35);opacity:.72;}
#hf-hook{position:absolute;left:70px;right:70px;top:300px;display:flex;align-items:center;justify-content:center;gap:18px;padding:24px 34px;border-radius:28px;background:rgba(9,9,11,.84);border:2px solid rgba(255,255,255,.18);box-shadow:0 18px 48px rgba(0,0,0,.42);transform-origin:50% 50%;opacity:0;will-change:transform,opacity;}
.hf-hook-accent{width:12px;align-self:stretch;border-radius:999px;background:#FDE047;flex:0 0 auto;}
.hf-hook-neon .hf-hook-accent{background:#22D3EE;box-shadow:0 0 18px #22D3EE;}
.hf-hook-text{font-family:"Montserrat","Segoe UI",Arial,sans-serif;font-weight:900;font-size:56px;line-height:1.12;color:#FFFFFF;text-align:center;text-wrap:balance;}
#hf-progress{position:absolute;left:140px;top:202px;width:800px;height:10px;border-radius:999px;background:rgba(255,255,255,.2);overflow:hidden;box-shadow:0 2px 12px rgba(0,0,0,.3);}
.hf-progress-fill{height:100%;width:0%;border-radius:999px;background:linear-gradient(90deg,#FFFFFF,#FDE047);}
.hf-event{position:absolute;width:430px;max-height:300px;transform-origin:50% 50%;opacity:0;will-change:transform,opacity;}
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
.hf-emoji{font-size:112px;line-height:1;text-shadow:0 10px 16px rgba(0,0,0,.35);}
.hf-emoji-title{font-size:30px;font-weight:900;line-height:1.15;color:#FFFFFF;text-shadow:0 3px 0 rgba(0,0,0,.55),0 0 16px rgba(0,0,0,.55);}
.hf-emoji-text{font-size:22px;font-weight:700;line-height:1.25;color:#E2E8F0;text-shadow:0 2px 0 rgba(0,0,0,.55);}
"""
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
    html_path.write_text(render_composition_html(manifest), encoding="utf-8")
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
