"""Общие видеоутилиты без зависимостей от Telegram/aiogram."""
from __future__ import annotations


def target_video_kbps(duration_sec: float) -> int:
    """Целевой видеобитрейт под лимит Telegram: 46 МБ полезной нагрузки минус аудио."""
    kbps = int(((46 * 8192) / max(1.0, duration_sec)) - 160)
    return max(1000, min(8000, kbps))
