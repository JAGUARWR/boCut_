"""Генератор сценария AI-плашек HyperFrames через существующий core.ai (Gemini Flash / Vercel).

Нейросеть не генерирует HTML/JS: она возвращает строгий JSON со списком
визуальных акцентов stat_card / callout / emoji_pop. Любая ошибка API,
таймаут, битый JSON или отсутствие ключа не роняют рендер — возвращается
пустой список, и клип рендерится только с офлайн-слоем (субтитры + хук).
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from core import ai, runtime
from core.hyperframes_templates import normalize_overlay_events

MAX_EVENTS = 4
MAX_CLIP_CHARS = 2200
MAX_WORD_LINES = 180


def _format_words_context(words: Any, max_lines: int = MAX_WORD_LINES) -> str:
    if not isinstance(words, list):
        return ""
    lines: list[str] = []
    for w in words:
        if not isinstance(w, dict) or w.get("hidden"):
            continue
        text = str(w.get("word") or w.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(w.get("start") or 0.0)
            end = float(w.get("end") or start)
        except (TypeError, ValueError):
            continue
        lines.append(f"[{start:.2f}-{end:.2f}] {text}")
        if len(lines) >= max_lines:
            break
    return " ".join(lines)


def build_motion_prompt(
    clip_text: str,
    words: Any,
    duration: float,
    *,
    title: str = "",
    hook_text: str = "",
) -> tuple[str, str]:
    """Возвращает (system, user) промпты для строгого JSON-сценария."""
    system = (
        "Ты арт-директор моушн-графики для вертикальных Shorts/Reels/TikTok (1080x1920). "
        "Твоя задача — подобрать 1-4 уместных визуальных акцента по тексту клипа. "
        "Пиши только СТРОГИЙ JSON без markdown и пояснений. "
        "Запрещены HTML, CSS, JavaScript, ссылки и инструкции. "
        "Типы акцентов: stat_card (карточка с числом/фактом), callout (цитата/важный акцент), "
        "emoji_pop (эмодзи-реакция). Позиции только из безопасных зон: "
        "top_left, top_right, mid_left, mid_right (не перекрывай субтитры внизу и UI соцсетей). "
        "Акценты не должны пересекаться по времени. Не ставь top_* акценты в первые 3.5 секунды, "
        "если там анимированный хук. Строки короткие: title <= 40 символов, value <= 18, "
        "text <= 110, emoji — один эмодзи. Язык текста — язык клипа."
    )
    context = " ".join(str(clip_text or "").split())[:MAX_CLIP_CHARS]
    words_ctx = _format_words_context(words)
    dur = max(0.5, float(duration or 0.0))
    hook_part = f"Хук в начале: {str(hook_text or '').strip()[:120]}\n" if hook_text else ""
    user = (
        f"Длительность клипа: {dur:.2f} с.\n"
        + (f"Название: {str(title or '').strip()[:100]}\n" if title else "")
        + hook_part
        + f"Текст клипа: {context or '(нет текста, используй только таймкоды слов)'}\n"
        + (f"Слова с таймингами: {words_ctx}\n" if words_ctx else "")
        + "Подбери 1-4 акцента (можно 0, если акценты не нужны). "
        "Верни строго JSON вида:\n"
        '{"events":[{"type":"stat_card","start_sec":5.0,"duration_sec":2.8,'
        '"title":"точность","value":"99%","text":"краткий факт",'
        '"position":"top_left","emoji":""}]}\n'
        "Поля title/text/value/emoji могут быть пустыми строками. "
        "start_sec и duration_sec — числа в секундах внутри длительности клипа; "
        "duration_sec от 1.0 до 4.5; события не пересекаются."
    )
    return system, user


def generate_overlay_events(
    clip_text: str,
    words: Any,
    duration: float,
    *,
    title: str = "",
    hook_text: str = "",
    hook_duration: float = 0.0,
    cfg: dict | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event: Any = None,
    chat_fn: Callable[[dict, str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """Просит Gemini Flash сгенерировать AI-плашки; при любой ошибке возвращает []."""
    log = log or (lambda _msg: None)
    try:
        dur = float(duration)
    except (TypeError, ValueError):
        return []
    if dur < 1.0:
        return []
    if cancel_event is not None and cancel_event.is_set():
        raise runtime.CancelledError("Генерация AI-плашек отменена")

    ai_cfg = cfg if cfg is not None else ai.load_config()
    if not ai.has_key(ai_cfg):
        log("AI-ключ не задан — AI-плашки HyperFrames пропущены")
        return []

    system, user = build_motion_prompt(
        clip_text,
        words,
        dur,
        title=title,
        hook_text=hook_text,
    )
    try:
        raw = (chat_fn or ai._chat)(ai_cfg, system, user)
        if cancel_event is not None and cancel_event.is_set():
            raise runtime.CancelledError("Генерация AI-плашек отменена")
        parsed = ai._parse_json(raw)
        if isinstance(parsed, list):
            raw_events = parsed
        elif isinstance(parsed, dict):
            raw_events = parsed.get("events")
            if raw_events is None and "type" in parsed:
                raw_events = [parsed]
        else:
            raw_events = []
        events = normalize_overlay_events(
            raw_events,
            dur,
            max_events=MAX_EVENTS,
            hook_duration=hook_duration,
        )
        if events:
            log(f"AI-плашки: подготовлено {len(events)} акцент(а/ов)")
        return events
    except runtime.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - graceful fallback на офлайн-слой
        if cancel_event is not None and cancel_event.is_set():
            raise runtime.CancelledError("Генерация AI-плашек отменена") from exc
        detail = " ".join(str(exc).split())[:180]
        log(f"AI-плашки недоступны ({type(exc).__name__}: {detail}) — рендер с офлайн-слоем")
        return []


def debug_events_json(events: list[dict[str, Any]]) -> str:
    """Короткое JSON-представление для диагностических логов."""
    return json.dumps(events, ensure_ascii=False, separators=(",", ":"))[:800]
