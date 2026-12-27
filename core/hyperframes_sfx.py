"""Детерминированный офлайн-синтезатор мягких SFX для HyperFrames.

Звуки генерируются математически (wave/math, без внешних файлов, CDN и
лицензионных сэмплов), поэтому одинаковы на любой машине и не требуют сети.
Дорожка клипа собирается по уже смапленным таймингам хука/плашек
(`map_clip_timeline`) и подмешивается в FFmpeg на мягком фоновом уровне,
чтобы не перебивать голос стримера.
"""
from __future__ import annotations

import math
import random
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

SAMPLE_RATE = 48000
SFX_KINDS: tuple[str, ...] = ("whoosh", "pop", "ding")
SFX_DURATIONS: dict[str, float] = {
    "whoosh": 0.18,
    "pop": 0.09,
    "ding": 0.16,
}
# Пик отдельного эффекта (до применения громкости в FFmpeg). 0.5 = -6 dBFS:
# при рекомендуемой громкости 0.20 итоговый пик около -20 dBFS, мягкий фон.
PEAK_AMPLITUDE = 0.5
DEFAULT_VOLUME = 0.20
MIN_VOLUME = 0.0
MAX_VOLUME = 0.60

_EVENT_SFX: dict[str, str] = {
    "hook": "whoosh",
    "callout": "whoosh",
    "list_card": "whoosh",
    "compare_card": "whoosh",
    "fact_badge": "whoosh",
    "chat_bubble": "pop",
    "emoji_pop": "pop",
    "counter_card": "ding",
    "stat_card": "ding",
}


def normalize_sfx_volume(value: Any, default: float = DEFAULT_VOLUME) -> float:
    """Громкость SFX 0..0.60; 0.20 — рекомендуемый комфортный фон."""
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        num = float(default)
    if not math.isfinite(num):
        num = float(default)
    return round(max(MIN_VOLUME, min(MAX_VOLUME, num)), 4)


def sfx_kind_for(source: str) -> str:
    raw = str(source or "").strip().lower()
    return _EVENT_SFX.get(raw, "whoosh")


def _normalize_peak(samples: list[float], peak: float = PEAK_AMPLITUDE) -> list[float]:
    loudest = max((abs(v) for v in samples), default=0.0)
    if loudest <= 1e-9:
        return samples
    scale = float(peak) / loudest
    return [v * scale for v in samples]


@lru_cache(maxsize=16)
def synthesize_effect(kind: str, sample_rate: int = SAMPLE_RATE) -> tuple[float, ...]:
    """Синтезирует один короткий чистый эффект (детерминированно, peak <= 0.5)."""
    key = str(kind or "").strip().lower()
    if key not in SFX_DURATIONS:
        key = "whoosh"
    sr = max(8000, int(sample_rate))
    dur = SFX_DURATIONS[key]
    count = max(1, int(round(dur * sr)))
    out: list[float] = []

    if key == "whoosh":
        # Мягкий воздушный проход: отфильтрованный шум + плавный свип.
        rng = random.Random("bocut-sfx-whoosh-v1")
        lp = 0.0
        phase = 0.0
        for i in range(count):
            t = i / sr
            u = t / dur
            env = math.sin(math.pi * min(1.0, max(0.0, u))) ** 2
            # Плавное открытие/закрытие фильтра имитирует «вжух» без резких пиков.
            cutoff = 0.035 + 0.16 * math.sin(math.pi * u)
            lp += cutoff * ((rng.random() * 2.0 - 1.0) - lp)
            freq = 240.0 + 180.0 * math.sin(math.pi * u)
            phase += 2.0 * math.pi * freq / sr
            out.append((lp * 0.85 + math.sin(phase) * 0.18) * env)
    elif key == "pop":
        # Короткий округлый «поп»: быстрый спад и мягкий тон.
        phase = 0.0
        for i in range(count):
            t = i / sr
            u = t / dur
            freq = 520.0 - 260.0 * u
            phase += 2.0 * math.pi * freq / sr
            attack = min(1.0, t / 0.003)
            env = attack * math.exp(-t * 34.0) * (1.0 - u) ** 0.35
            out.append(
                (math.sin(phase) * 0.86 + math.sin(phase * 2.0) * 0.14) * env
            )
    else:  # ding
        # Деликатный «дин»: два чистых обертона с мягкой атакой.
        for i in range(count):
            t = i / sr
            u = t / dur
            attack = min(1.0, t / 0.003)
            env = attack * (1.0 - u) ** 1.6
            tone = (
                math.sin(2.0 * math.pi * 880.0 * t) * math.exp(-t * 15.0)
                + 0.42 * math.sin(2.0 * math.pi * 1320.0 * t) * math.exp(-t * 22.0)
                + 0.16 * math.sin(2.0 * math.pi * 1760.0 * t) * math.exp(-t * 30.0)
            )
            out.append(tone * env)

    return tuple(_normalize_peak(out, PEAK_AMPLITUDE))


def build_sfx_cues(
    hook: dict[str, Any] | None,
    events: Any,
    *,
    clip_duration: float,
    hook_style: str = "punch",
) -> list[dict[str, Any]]:
    """Собирает таймкоды SFX из хука и событий в шкале итогового клипа.

    `hook` — словарь с start_sec/duration_sec (или None); `events` — уже
    смапленные `map_clip_timeline` события с type/start_sec/duration_sec.
    `hook_style` зарезервирован для совместимости: все стили хука получают
    мягкий whoosh, чтобы не менять характер звука от выбора оформления.
    """
    del hook_style  # стиль не меняет мягкий whoosh
    try:
        duration = float(clip_duration or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration <= 0.05:
        return []

    cues: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    def add(kind: str, time_sec: float, source: str) -> None:
        if kind not in SFX_DURATIONS:
            kind = "whoosh"
        limit = max(0.0, duration - 0.02)
        t = max(0.0, min(limit, float(time_sec)))
        key = (kind, int(round(t * 1000)))
        if key in seen:
            return
        seen.add(key)
        cues.append(
            {
                "kind": kind,
                "time_sec": round(t, 3),
                "duration_sec": SFX_DURATIONS[kind],
                "source": source,
            }
        )

    if isinstance(hook, dict):
        try:
            h_dur = float(hook.get("duration_sec") or 0.0)
            h_start = float(hook.get("start_sec") or 0.0)
        except (TypeError, ValueError):
            h_dur, h_start = 0.0, 0.0
        if math.isfinite(h_dur) and h_dur >= 0.5 and h_start < duration - 0.03:
            add("whoosh", h_start + 0.04, "hook")

    if isinstance(events, list):
        for ev in events:
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("type") or "").strip().lower()
            if not etype:
                continue
            try:
                start = float(ev.get("start_sec", ev.get("start", 0.0)) or 0.0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(start) or start < 0.0 or start >= duration - 0.03:
                continue
            add(sfx_kind_for(etype), start + 0.04, etype)

    cues.sort(key=lambda c: (float(c["time_sec"]), str(c["kind"])))
    return cues


def write_sfx_track(
    cues: list[dict[str, Any]],
    duration: float,
    out_path: Path | str,
    *,
    sample_rate: int = SAMPLE_RATE,
) -> dict[str, Any]:
    """Пишет единую WAV-дорожку клипа с наложенными по таймкодам SFX."""
    sr = max(8000, int(sample_rate))
    try:
        dur = float(duration or 0.0)
    except (TypeError, ValueError):
        dur = 0.0
    dur = max(0.05, min(3600.0, dur if math.isfinite(dur) else 0.05))
    total_samples = max(1, int(math.ceil(dur * sr)))
    buffer = [0.0] * total_samples
    clean_cues: list[dict[str, Any]] = []

    for raw in cues or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "whoosh").strip().lower()
        if kind not in SFX_DURATIONS:
            continue
        try:
            t = float(raw.get("time_sec", raw.get("time", 0.0)) or 0.0)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(t) or t < 0.0 or t >= dur:
            continue
        effect = synthesize_effect(kind, sr)
        start_idx = int(round(t * sr))
        if start_idx >= total_samples:
            continue
        limit = min(len(effect), total_samples - start_idx)
        for j in range(limit):
            buffer[start_idx + j] += effect[j]
        clean_cues.append(
            {
                "kind": kind,
                "time_sec": round(t, 3),
                "duration_sec": SFX_DURATIONS[kind],
                "source": str(raw.get("source") or ""),
            }
        )

    # Сумма наложений не должна выходить за мягкий предел; детерминированно
    # масштабируем всю дорожку, сохраняя форму сигнала.
    final_peak = max((abs(v) for v in buffer), default=0.0)
    if final_peak > PEAK_AMPLITUDE:
        scale = PEAK_AMPLITUDE / final_peak
        buffer = [v * scale for v in buffer]
        final_peak = PEAK_AMPLITUDE

    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for value in buffer:
        sample = int(round(max(-1.0, min(1.0, value)) * 32767.0))
        sample = max(-32768, min(32767, sample))
        frames += sample.to_bytes(2, byteorder="little", signed=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    return {
        "path": str(path),
        "duration": round(dur, 3),
        "sample_rate": sr,
        "samples": total_samples,
        "peak": round(float(final_peak), 4),
        "cues": clean_cues,
    }


def generate_sfx_track(
    cues: list[dict[str, Any]],
    duration: float,
    out_path: Path | str,
    *,
    sample_rate: int = SAMPLE_RATE,
) -> dict[str, Any]:
    """Алиас `write_sfx_track` для внешних вызовов/тестов."""
    return write_sfx_track(cues, duration, out_path, sample_rate=sample_rate)
