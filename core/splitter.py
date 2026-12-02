"""Определение таймкодов нарезки: ручной ввод, равные куски, поиск по пикам громкости."""
from __future__ import annotations

import re
from dataclasses import dataclass

from utils.system_check import run_hidden

# Хвост короче этого значения (сек) присоединяется к предыдущему клипу.
MIN_TAIL_SECONDS = 5.0


@dataclass(frozen=True)
class Segment:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def format_ts(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _parse_ts(value: str) -> float:
    parts = value.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"неверный таймкод '{value}'")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


def parse_timecodes(text: str) -> list[Segment]:
    """Строки вида '00:01:10-00:01:55' (также MM:SS и просто секунды)."""
    segments: list[Segment] = []
    for raw in re.split(r"[\n;,]+", text):
        line = raw.strip()
        if not line:
            continue
        match = re.fullmatch(r"([0-9:.]+)\s*[-\u2013]\s*([0-9:.]+)", line)
        if not match:
            raise ValueError(f"строка '{line}': ожидается формат '00:01:10-00:01:55'")
        start = _parse_ts(match.group(1))
        end = _parse_ts(match.group(2))
        if end <= start:
            raise ValueError(f"строка '{line}': конец должен быть больше начала")
        segments.append(Segment(start, end))
    if not segments:
        raise ValueError("список таймкодов пуст")
    return segments


def probe_duration(ffprobe: str, path) -> float:
    result = run_hidden(
        [
            ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe не смог прочитать '{path}': {result.stderr.strip()}")
    try:
        return float(result.stdout.strip())
    except ValueError:
        raise RuntimeError(f"не удалось определить длительность '{path}'")


def _merge_short_tail(segments: list[Segment]) -> list[Segment]:
    if len(segments) >= 2 and segments[-1].duration < MIN_TAIL_SECONDS:
        last = segments.pop()
        segments[-1] = Segment(segments[-1].start, last.end)
    return segments


def equal_segments(duration: float, clip_len: float) -> list[Segment]:
    if clip_len <= 0:
        raise ValueError("длина клипа должна быть больше нуля")
    if duration <= 0:
        raise ValueError("длительность видео должна быть больше нуля")
    segments: list[Segment] = []
    start = 0.0
    while start < duration - 0.1:
        end = min(start + clip_len, duration)
        segments.append(Segment(start, end))
        start = end
    return _merge_short_tail(segments)


def loudness_segments(
    ffmpeg: str, ffprobe: str, path, target_len: float
) -> list[Segment]:
    """Границы клипов ставятся в паузах (silencedetect), близких к целевой длине.

    Так фразы не обрываются посередине: вместо точного реза на N-й секунде
    выбирается середина ближайшей паузы в окне +/-40% от целевой длины.
    """
    if target_len <= 0:
        raise ValueError("целевая длина клипа должна быть больше нуля")
    duration = probe_duration(ffprobe, path)
    result = run_hidden(
        [
            ffmpeg, "-hide_banner", "-i", str(path),
            "-af", "silencedetect=noise=-30dB:d=0.4",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=max(120, int(duration * 2)),
    )
    if result.returncode != 0:
        raise RuntimeError(f"анализ громкости не удался: {result.stderr[-1000:]}")

    starts = [float(m) for m in re.findall(r"silence_start:\s*([\d.]+)", result.stderr)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", result.stderr)]
    pauses = sorted((s + e) / 2 for s, e in zip(starts, ends))

    segments: list[Segment] = []
    start = 0.0
    while start < duration - 0.1:
        ideal = start + target_len
        if ideal >= duration - MIN_TAIL_SECONDS:
            end = duration
        else:
            window = [p for p in pauses if start + target_len * 0.6 <= p <= start + target_len * 1.4]
            end = min(window, key=lambda p: abs(p - ideal)) if window else ideal
        segments.append(Segment(start, end))
        start = end
    return _merge_short_tail(segments)
