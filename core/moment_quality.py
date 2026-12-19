"""Shared, deterministic editing signals for local search and E5.

Score the actual interval the viewer will see. Shortlist before spending the
bounded embedding budget, retaining both global highlights and local winners.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from core.runtime import CancelledError

_BREAK = re.compile(
    r"\b(?:проверка (?:звука|микрофона)|настраива\w* микрофон|как (?:меня (?:слышно|видно)|слышно)|"
    r"поставь(?:те)? (?:плюс|плюсик)|спасибо за (?:донат|подписку|рейд|просмотр)|привет(?:ствую)?[,]? (?:всех|чат)|"
    r"техническ\w+ (?:пауз\w*|перерыв)|ждем (?:пока|когда) все|перезапущу настройки|всем пока|"
    r"mic check|can you hear me|thanks for (?:the sub|watching))\b"
)
_PROMO = re.compile(
    r"\b(?:промо ?код\w*|наш\w* спонсор\w*|рекламн\w* интеграц\w*|ссылк\w* в описании|"
    r"скидк\w* по (?:код\w*|ссылк\w*)|переходи\w* по ссылке|подписывайтесь на канал|подарк\w* за регистрацию|"
    r"успей\w* купить|выгодно купить|sponsored by|use (?:my )?code|promo code)\b"
)
_TURN = re.compile(
    r"\b(?:оказал(?:ось|ся|ась|ись)|выяснил\w*|на самом деле|вместо этого|в итоге|в результате|"
    r"весь смысл|вывод|теперь я|получилось|вот почему|вот как|вот и все|поэтому|"
    r"turns out|turned out|instead|the point is|in the end|that's why|as a result)\b"
)
_REACTION = re.compile(
    r"\b(?:а?ха(?:ха)+|ахах\w*|смеял\w*|смеюсь|ржу|не может быть|вы это видели|да ладно|"
    r"не верю|офигеть|обалдеть|побед\w*|выиграл\w*|проиграл\w*|спас(?:ли|ла|ло|ен\w*)?|клатч\w*|смешн\w*|"
    r"no way|oh my god|we won|i lost|haha\w*|clutch)\b"
)
_STAKES = re.compile(
    r"\b(?:поспорил\w*|риск\w*|ставк\w*|последн\w+ шанс|чуть не|один против|"
    r"представь\w*|однажды|решил\w*|пытал\w*|боял\w*|ошиб\w*|потерял\w*|"
    r"i bet|last chance|almost|tried to|imagine|mistake)\b"
)
_NEXT = re.compile(r"^(?:а теперь|дальше перейдем|следующ\w+ вопрос|кстати|anyway|moving on|next question)\b")


def off_topic(text: str) -> bool:
    """High precision barriers. Mentions of a game update or a shop alone are not ads."""
    low = text.casefold().replace("ё", "е")
    return bool(_PROMO.search(low) or _BREAK.search(low))


def unit(x: float) -> float:
    return max(0.0, min(1.0, x))


@dataclass(slots=True)
class Line:
    start: float
    end: float
    text: str
    tokens: tuple[str, ...]
    hook: float
    context: bool
    unfinished: bool
    complete: bool
    question: bool
    payoff: float
    emotion: float
    weak: bool
    blocked: bool
    reset: bool
    semantic: float = 0.0


def describe(sent, tokens, *, hook, context, unfinished, complete, filler, ad, emotion) -> Line:
    text = sent["text"]
    low = text.casefold().replace("ё", "е").strip(" «—-")
    question = "?" in text
    reaction = bool(_REACTION.search(low))
    payoff = max(float(bool(_TURN.search(low))), 0.88 * reaction, 0.41 * ("!" in text))
    hook = unit(
        hook
        + 0.38 * question
        + 0.33 * bool(_STAKES.search(low))
        + 0.17 * reaction
        - 0.30 * filler
        - 0.24 * (context and not question)
    )
    return Line(
        sent["start"],
        sent["end"],
        text,
        tuple(tokens),
        hook,
        context,
        unfinished,
        complete,
        question,
        payoff,
        unit(emotion + 0.55 * reaction + 0.16 * ("!" in text)),
        filler or len(set(tokens)) < 0.45 * len(tokens),
        ad or off_topic(low),
        bool(_NEXT.search(low)),
    )


@dataclass(slots=True)
class Window:
    i: int
    j: int
    score: float
    parts: dict


def _arc(curve, start: float, end: float, hop: float) -> float:
    """Relative rise, sustained for more than a single peak. Flat gain gives no bonus."""
    if not curve:
        return 0.0
    values = curve[max(0, int(start / hop)) : math.ceil(end / hop)]
    if len(values) < 4:
        return 0.0
    mid = max(1, len(values) // 3)
    baseline = sum(values[:mid]) / mid
    tail = values[mid:]
    peak = max(min(x, y) for x, y in zip(tail, tail[1:]))
    return unit((peak - baseline - 0.07) * 2.8) * unit(peak * 3)


def _is_loop(lines: list[Line], i: int, j: int) -> bool:
    """Check up to two neighbours, including runs clipped by window limits."""
    while (
        j - i < 2 and i and lines[i - 1].tokens == lines[i].tokens and lines[i].start - lines[i - 1].end < 3.5
    ):
        i -= 1
    while (
        j - i < 2
        and j + 1 < len(lines)
        and lines[j + 1].tokens == lines[j].tokens
        and lines[j + 1].start - lines[j].end < 3.5
    ):
        j += 1
    return j - i >= 2


def _windows(lines, curve, hop, minimum, maximum, target, topics, cancel_event):
    """At most two endings per starting point. Never join separate blocks to hit the target."""
    n = len(lines)
    for i, first in enumerate(lines):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Поиск моментов отменён")
        if first.blocked:
            continue
        before = first.start - lines[i - 1].end if i else 1.0
        clean = i == 0 or i in topics or before >= 0.4 or lines[i - 1].complete
        orphan = i > 0 and before < 1.2 and lines[i - 1].question and not first.question
        start = first.hook + 0.12 * clean - 0.28 * orphan - 0.25 * (not clean)
        if i in topics and not first.context:
            start += 0.08
        seen = set()
        count = repeats = tokens = 0
        silence = weak = emotion = peak = semantic = shifts = 0.0
        question = answered = False
        options = []
        for j in range(i, n):
            last = lines[j]
            gap = max(0.0, last.start - lines[j - 1].end) if j > i else 0
            if last.blocked or gap >= 3.5 or (j > i and last.reset):
                break
            length = last.end - first.start
            if length <= 0:
                continue
            # A single indivisible sentence may overrun the target.
            if length > maximum and j > i and lines[j - 1].end - first.start >= minimum:
                break
            silence += max(0, gap - 0.35)
            shifts += float(j > i and j in topics and not last.context and not question)
            repeats += last.tokens in seen
            seen.add(last.tokens)
            tokens += len(last.tokens)
            count += 1
            weak += last.weak
            emotion = max(emotion, last.emotion)
            semantic = max(semantic, last.semantic)
            if question and not last.question and len(last.tokens) >= 3:
                answered = True
            question = last.question
            if j > i:
                peak = max(peak, last.payoff)
            next_line = lines[j + 1] if j + 1 < n else None
            after = next_line.start - last.end if next_line else 1.0
            boundary = not next_line or next_line.blocked or next_line.reset or after >= 3.5
            if length < minimum and not boundary:
                continue
            if length < minimum and i and before < 3.5 and not lines[i - 1].blocked and not first.reset:
                continue
            # Reject pure transcription loops even in fill mode. A short
            # isolated joke may stand on its own without unrelated padding.
            if len(seen) == 1 and _is_loop(lines, i, j):
                continue
            if length < 3:
                continue
            whole_source = i == 0 and j == n - 1
            if length < min(8, minimum) and not (peak or last.payoff or answered or whole_source):
                continue
            # In quick dialogue, evaluate alternative endings at beats, not every interjection.
            if j - i > 3 and not (
                boundary or last.complete or after >= 0.35 or last.payoff or length >= target
            ):
                continue
            pace = unit(tokens / length / 1.9) * (1 - unit(silence / length * 2.0))
            fit = unit(1 - abs(length - target) / max(1, target))
            finish = unit(
                0.34
                + 0.45 * last.complete
                + 0.21 * (after >= 0.38 or boundary)
                - 0.65 * last.unfinished
                - 0.56 * last.question
            )
            loose_end = bool(
                next_line
                and not boundary
                and after < 1.2
                and (last.question or last.unfinished or next_line.payoff > 0.75)
            )
            resolution = max(last.payoff, 0.65 * answered * (not last.question))
            event = max(peak, 0.60 * answered)
            arc = _arc(curve, first.start, last.end, hop)
            opening = unit(start + 0.15 * first.semantic)
            repeats_ratio = repeats / count
            penalty = (
                32 * repeats_ratio
                + 11 * weak / count
                + 18 * loose_end
                + 14 * last.unfinished
                + 12 * orphan
                + 10 * (not clean)
                + min(12, 4 * shifts)
                + 18 * unit(silence / length * 2)
                + 10 * (last.question and not answered)
            )
            # Prefer a close on the reveal, not a trailing unrelated sentence or a new question.
            score = (
                20 * opening
                + 14 * pace
                + 10 * fit
                + 13 * finish
                + 12 * event
                + 13 * resolution
                + 9 * emotion
                + 9 * arc
                + 5 * semantic
                - penalty
            )
            if length < minimum:
                score -= 9 * (1 - length / minimum)
            if score < 0:
                score = 0.0
            reason = []
            if first.question and answered:
                reason.append("Вопрос и ответ")
            elif opening >= 0.45:
                reason.append("Сильное начало")
            if last.payoff >= 0.75:
                reason.append("Развязка в конце")
            if arc >= 0.4:
                reason.append("Нарастание звука")
            if emotion >= 0.55:
                reason.append("Эмоциональная реакция")
            if not reason:
                reason.append("Связная речь" if finish >= 0.7 else "Фрагмент речи")
            parts = {
                "hook": round(opening, 3),
                "payoff": round(resolution, 3),
                "pace": round(pace, 3),
                "emotion": round(emotion, 3),
                "arc": round(arc, 3),
                "completeness": round(finish, 3),
                "length_fit": round(fit, 3),
                "repetition": round(repeats_ratio, 3),
                "penalty": round(penalty, 2),
                "reason": " · ".join(reason[:3]),
            }
            options.append(Window(i, j, score, parts))
            if length >= maximum:
                break
        options.sort(key=lambda w: -w.score)
        yield from options[:2]


def shortlist(
    lines: list[Line], curve, hop, minimum, maximum, target, limit, *, topics=None, cancel_event=None
):
    """Reserve time coverage without forcing weak clips into the final selection."""
    windows = list(_windows(lines, curve, hop, minimum, maximum, target, topics or set(), cancel_event))
    windows.sort(key=lambda w: -w.score)
    if len(windows) <= limit:
        return windows, len(windows)
    # Spread the first pass across the timeline; then spend remaining slots globally.
    stride = max(1.0, lines[-1].end / max(1, limit // 2))
    winners = {}
    for window in windows:
        winners.setdefault(int(lines[window.i].start / stride), window)
    selected = list(winners.values())[:limit]
    keys = {(w.i, w.j) for w in selected}
    for window in windows:
        if len(selected) >= limit:
            break
        if (window.i, window.j) not in keys:
            selected.append(window)
    return selected, len(windows)


def choose(windows, lines, count, *, vectors=None, floor=0.0, fill=True, cancel_event=None):
    """Rank by marginal value, keeping hard time and verbatim exclusions even in fill."""
    if not windows:
        return []
    fingerprints = []
    for w in windows:
        tokens = [t for line in lines[w.i : w.j + 1] for t in line.tokens]
        fingerprints.append(set(zip(tokens, tokens[1:], tokens[2:])))
    scores = [w.score for w in windows]
    remaining = set(range(len(windows)))
    picked = []
    while remaining and len(picked) < count:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Поиск моментов отменён")
        best = max(remaining, key=lambda k: (scores[k], -windows[k].i, -windows[k].j))
        current = windows[best]
        if picked and not fill and scores[best] < floor:
            break
        picked.append(current)
        remaining.remove(best)
        for k in tuple(remaining):
            other = windows[k]
            if lines[other.i].start < lines[current.j].end and lines[current.i].start < lines[other.j].end:
                remaining.remove(k)
                continue
            a, b = fingerprints[k], fingerprints[best]
            common = len(a & b) / max(1, min(len(a), len(b)))
            if common >= 0.85:
                remaining.remove(k)
                continue
            sim = float(vectors[k] @ vectors[best]) if vectors is not None else 0.0
            if sim > 0.86 and not fill:
                remaining.remove(k)
                continue
            # A nearby episode can still win if its content is genuinely stronger.
            distance = max(
                lines[other.i].start - lines[current.j].end, lines[current.i].start - lines[other.j].end
            )
            cost = 16 * common + 20 * unit((sim - 0.65) / 0.35) + 4 * unit(1 - distance / 15)
            scores[k] = min(scores[k], other.score - cost)
    return picked
