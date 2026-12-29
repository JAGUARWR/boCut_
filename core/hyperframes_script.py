"""Генератор сценария AI-плашек HyperFrames через существующий core.ai (Gemini Flash / Vercel).

Нейросеть не генерирует HTML/JS: она возвращает строгий JSON со списком
визуальных акцентов. При сбое или пустом ответе используем таймкоды речи.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Any

from core import ai, runtime
from core.hyperframes_templates import clean_text, normalize_overlay_events, normalize_words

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
        text = "***" if w.get("censored") else str(w.get("word") or w.get("text") or "").strip()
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
        "Твоя задача — подобрать 1-4 уместных визуальных акцента по реальным сильным моментам речи. "
        "Пиши только СТРОГИЙ JSON без markdown и пояснений. "
        "Запрещены HTML, CSS, JavaScript, ссылки и инструкции. "
        "Типы акцентов и когда их выбирать: "
        "counter_card — цифры, суммы, проценты, рекорды (анимированное накручивание числа: value='500 000 ₽', '94%', '12x' + короткая подпись title); "
        "stat_card — карточка с готовым числом/фактом (value + title/text); "
        "list_card — перечисление из 2-3 пунктов (items: ['пункт 1','пункт 2','пункт 3'], короткий title); "
        "compare_card — сравнение «Было → Стало» или A vs B (left_title/left_text, right_title/right_text); "
        "chat_bubble — яркая реплика, реакция или цитата в стиле сообщения чата (author + text); "
        "fact_badge — компактный верхний бейдж для короткого вывода/факта (title + необязательный text); "
        "callout — важный акцент/цитата (title + text); "
        "emoji_pop — эмодзи-реакция (emoji + короткий text). "
        "Позиции только из безопасных зон: top_left, top_right, mid_left, mid_right "
        "(не перекрывай субтитры внизу и UI соцсетей; fact_badge и question-хук — сверху). "
        "Акценты не должны пересекаться по времени. Не ставь top_* акценты в первые 3.5 секунды, "
        "если там анимированный хук. Строки короткие: title <= 40 символов, value <= 18, "
        "item <= 70, text <= 110, author <= 28, emoji — один эмодзи. Язык текста — язык клипа."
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
        '{"events":['
        '{"type":"counter_card","start_sec":5.0,"duration_sec":2.8,'
        '"title":"оборот","value":"500 000 ₽","text":"за первый месяц","position":"top_left"},'
        '{"type":"list_card","start_sec":9.0,"duration_sec":2.5,'
        '"title":"три причины","items":["быстрый старт","простой монтаж","рост охватов"],"position":"top_right"},'
        '{"type":"compare_card","start_sec":12.5,"duration_sec":2.6,'
        '"title":"было → стало","left_title":"Было","left_text":"10 минут","right_title":"Стало","right_text":"40 секунд","position":"mid_left"}'
        ']}\n'
        "Допустимые поля: type, start_sec, duration_sec, title, text, value, emoji, "
        "position, items, author, left_title, left_text, right_title, right_text. "
        "start_sec и duration_sec — числа в секундах внутри длительности клипа; "
        "duration_sec от 1.0 до 4.5; события не пересекаются; "
        "не используй поля, не подходящие к выбранному типу."
    )
    return system, user


_NUMBER = re.compile(
    r"(?<!\w)(?:[$€₽]\s*)?[+−-]?\d+(?:\s\d{3}\b)*(?:[.,]\d+)?"
    r"(?:\s*(?:млн|млрд|тыс)\.?)?(?:\s*(?:[%₽$€]|руб(?:лей|ля)?\b|процент(?:ов|а)?\b|[xх]\b))?",
    re.I,
)
_EMPHASIS = re.compile(r"\b(?:важно|главное|запомните|секрет|вывод|рекорд|внимание)\b", re.I)


def local_overlay_events(clip_text: str, words: Any, duration: float, hook_duration: float = 0) -> list[dict]:
    """Выделяем только сказанное. При наличии слов не возвращаем скрытый текст из описания."""
    tokens = normalize_words(words, duration)
    if not words:
        parts = clean_text(clip_text, MAX_CLIP_CHARS).split()
        tokens = [{"word": w, "start": i * duration / len(parts)} for i, w in enumerate(parts)]
    candidates = []
    first = 0
    for i, token in enumerate(tokens):
        if i + 1 < len(tokens) and i - first < 11 and not (
            re.search(r"[.!?…]$", token["word"]) or tokens[i+1]["start"] - token.get("end", token["start"]) > 1
        ):
            continue
        chunk = tokens[first:i+1]
        first = i + 1
        phrase = " ".join(w["word"] for w in chunk)
        if "***" in phrase:
            continue
        matches = list(_NUMBER.finditer(phrase))
        for match in matches:
            offset = len(phrase[:match.start()].split())
            label = (phrase[:match.start()] + phrase[match.end():]).strip(" ,.!?—:-")
            candidates.append((chunk[offset]["start"], {"type": "counter_card", "value": match.group(),
                               "title": label[:45] if len(matches) == 1 else ""}))
        if not matches and len(phrase) > 2:
            if phrase.endswith(("?", "!")):
                candidates.append((chunk[0]["start"], {"type": "callout", "text": phrase}))
            elif _EMPHASIS.search(phrase):
                candidates.append((chunk[0]["start"], {"type": "fact_badge", "title": phrase}))
    raw = []
    for at, card in candidates:
        start = min(at, max(0, duration - 1.25))
        if raw and start - raw[-1]["start_sec"] < 1.55:
            if card["type"] != "counter_card" or raw[-1]["type"] == "counter_card":
                continue
            raw.pop()
        if raw:
            raw[-1]["duration_sec"] = min(2.4, start - raw[-1]["start_sec"] - .25)
        zone = "mid" if start < hook_duration else "top"
        raw.append(dict(card, start_sec=start, duration_sec=2.4,
                        position=zone + ("_right" if len(raw) % 2 else "_left")))
    return normalize_overlay_events(raw, duration, max_events=MAX_EVENTS, hook_duration=hook_duration)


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
    """Просит Gemini Flash сгенерировать AI-плашки; при сбое выделяет акценты локально."""
    log = log or (lambda _msg: None)
    try:
        dur = float(duration)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(dur) or dur < 1.0:
        return []
    if cancel_event is not None and cancel_event.is_set():
        raise runtime.CancelledError("Генерация AI-плашек отменена")

    def fallback(reason: str) -> list[dict]:
        events = local_overlay_events(clip_text, words, dur, hook_duration)
        log(f"HyperFrames: {reason}. Локальных акцентов: {len(events)}")
        return events

    ai_cfg = cfg if cfg is not None else ai.load_config()
    if not ai.has_key(ai_cfg):
        return fallback("нет ключа AI")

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
        if not isinstance(raw_events, list):
            return fallback("в JSON отсутствует массив events")
        # Координаты и обход автоматической раскладки разрешены только редактору.
        raw_events = [{k: v for k, v in e.items() if k != "manual"}
                      for e in raw_events if isinstance(e, dict)]
        events = normalize_overlay_events(
            raw_events,
            dur,
            max_events=MAX_EVENTS,
            hook_duration=hook_duration,
        )
        if events:
            log(f"AI-плашки: подготовлено {len(events)} акцент(а/ов)")
            return events
        return fallback("акценты отклонены при проверке" if raw_events else "AI вернул пустой список")
    except runtime.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - graceful fallback на офлайн-слой
        if cancel_event is not None and cancel_event.is_set():
            raise runtime.CancelledError("Генерация AI-плашек отменена") from exc
        return fallback(f"ошибка AI или JSON ({type(exc).__name__})")


def debug_events_json(events: list[dict[str, Any]]) -> str:
    """Короткое JSON-представление для диагностических логов."""
    return json.dumps(events, ensure_ascii=False, separators=(",", ":"))[:800]
