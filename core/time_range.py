"""Парсинг и валидация пользовательского диапазона нарезки."""
from __future__ import annotations

import math
from typing import Any

MIN_RANGE_SECONDS = 10.0


def parse_time_value(value: Any) -> float | None:
    """'HH:MM:SS' / 'MM:SS' / секунды -> секунды; пусто -> None."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        if ":" in text:
            parts = text.split(":")
            if len(parts) not in (2, 3):
                raise ValueError("Время должно быть в формате ЧЧ:ММ:СС или ММ:СС")
            try:
                numbers = [float(part.strip() or 0) for part in parts]
            except ValueError as exc:
                raise ValueError("Время должно быть в формате ЧЧ:ММ:СС или ММ:СС") from exc
            if len(numbers) == 2:
                minutes, seconds = numbers
                hours = 0.0
            else:
                hours, minutes, seconds = numbers
            if hours < 0 or minutes < 0 or seconds < 0:
                raise ValueError("Компоненты времени не могут быть отрицательными")
            if minutes >= 60 or seconds >= 60:
                raise ValueError("Минуты и секунды должны быть меньше 60")
            seconds = hours * 3600 + minutes * 60 + seconds
        else:
            try:
                seconds = float(text.replace(",", "."))
            except ValueError as exc:
                raise ValueError("Время должно быть числом секунд или ЧЧ:ММ:СС") from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("Время не может быть отрицательным")
    return seconds


def normalize_time_range(start: Any, end: Any) -> tuple[float | None, float | None]:
    """Возвращает (start, end); пустые поля означают весь ролик."""
    range_start = parse_time_value(start)
    range_end = parse_time_value(end)
    if range_start is None and range_end is None:
        return None, None
    if range_start is None:
        range_start = 0.0
    if range_end is not None:
        if range_end <= range_start:
            raise ValueError("Конец диапазона должен быть позже начала")
        if range_end - range_start < MIN_RANGE_SECONDS:
            raise ValueError(f"Минимальная длина диапазона — {int(MIN_RANGE_SECONDS)} секунд")
    return range_start, range_end


def format_time_value(seconds: float | None) -> str:
    if seconds is None:
        return ""
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, sec = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{sec:02d}"
