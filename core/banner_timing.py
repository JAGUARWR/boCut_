"""Тайминг однократной рекламной вставки баннера («Вставка с озвучкой»).

Правила партнёрки: ролик >= 20 с, старт в окне 10-20 с (допуск -1 с),
баннер полностью завершается до последних 3 с ролика. Старт ставится
в самую длинную паузу речи внутри окна (ближе к центру), иначе случайно.
"""
from __future__ import annotations

import math
import random

MIN_CLIP_SEC = 20.0
WINDOW_START = 10.0
WINDOW_END = 20.0
TOLERANCE = 1.0
TAIL_GUARD = 3.0


def compute_timed_banner_window(
    clip_duration: float,
    banner_duration: float,
    word_timestamps: list[tuple[float, float]] | None = None,
    *,
    min_clip: float = MIN_CLIP_SEC,
    window_start: float = WINDOW_START,
    window_end: float = WINDOW_END,
    tolerance: float = TOLERANCE,
    tail_guard: float = TAIL_GUARD,
    rng: random.Random | None = None,
) -> tuple[tuple[float, float] | None, str]:
    """(start, end) в секундах клипа либо (None, причина).

    Причины: "clip_too_short", "banner_too_long_for_tail_guard", "" при успехе.
    word_timestamps - пары (start, end) слов/предложений в шкале клипа.
    """
    if clip_duration < min_clip:
        return None, "clip_too_short"
    max_start = min(window_end, clip_duration - tail_guard - banner_duration)
    min_start = window_start
    if max_start < window_start:
        if max_start >= window_start - tolerance:
            min_start = window_start - tolerance
        else:
            return None, "banner_too_long_for_tail_guard"
    if min_start + banner_duration > clip_duration - tail_guard:
        return None, "banner_too_long_for_tail_guard"
    max_start = min(max_start, clip_duration - tail_guard - banner_duration)
    if max_start < min_start:
        return None, "banner_too_long_for_tail_guard"

    start = None
    if word_timestamps:
        center = (min_start + max_start) / 2
        best = None
        for prev, nxt in zip(word_timestamps, word_timestamps[1:]):
            gap_start, gap_end = prev[1], nxt[0]
            if gap_end <= gap_start:
                continue
            lo, hi = max(gap_start, min_start), min(gap_end, max_start)
            if hi <= lo:
                continue
            length = gap_end - gap_start
            mid = (gap_start + gap_end) / 2
            key = (length, -abs(mid - center))
            if best is None or key > best[0]:
                best = (key, lo)
        if best is not None:
            start = best[1]
    if start is None:
        start = (rng or random).uniform(min_start, max_start)
    start = min(max(start, min_start), max_start)
    start = round(start, 1)
    if start > max_start:
        # Округление вверх не должно нарушать tail guard (конец баннера <= clip_duration - tail_guard).
        start = math.floor(max_start * 10.0) / 10.0
    start = min(max(start, min_start), max_start)
    return (start, round(start + banner_duration, 3)), ""
