"""Определение таймкодов нарезки: ручной ввод, равные куски, поиск по пикам громкости."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from utils.system_check import run_hidden

# Хвост короче этого значения (сек) присоединяется к предыдущему клипу.
MIN_TAIL_SECONDS = 5.0


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    hook_text: str = field(default="", compare=False, repr=False)

    @property
    def duration(self) -> float:
        return self.end - self.start


def format_ts(seconds: float) -> str:
    # int() здесь намеренно: приводит к int любые числовые типы (numpy, Decimal,
    # тестовые doubles). round() без int() по ним падает — регрессия RUF046.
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
        encoding="utf-8",
        errors="replace",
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


_RU_LANG_CODES = frozenset({"ru", "rus", "russian", "рус"})


def parse_ffprobe_audio_tracks(payload: dict) -> dict:
    """Парсит JSON ffprobe (-select_streams a) и выбирает русскую дорожку по умолчанию."""
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        return {"tracks": [], "default_track": None}

    tracks: list[dict] = []
    default_ru: int | None = None
    for audio_idx, st in enumerate(streams):
        if not isinstance(st, dict):
            continue
        tags = st.get("tags") or {}
        if not isinstance(tags, dict):
            tags = {}
        lang_raw = str(tags.get("language") or tags.get("LANGUAGE") or "").strip()
        lang_low = lang_raw.lower()
        title = str(tags.get("title") or tags.get("Title") or "").strip()
        codec = str(st.get("codec_name") or "").strip().lower()
        channels = int(st.get("channels") or 0)
        is_ru = (
            lang_low in _RU_LANG_CODES
            or "рус" in title.lower()
            or "russian" in title.lower()
            or "дубляж" in title.lower()
        )
        parts = [f"Дорожка {audio_idx + 1}"]
        if lang_raw:
            parts.append(lang_raw.upper())
        if title:
            parts.append(title)
        meta_bits = [b for b in (codec, f"{channels}ch" if channels else "") if b]
        label = " · ".join(parts) + (f" ({', '.join(meta_bits)})" if meta_bits else "")
        tracks.append({
            "audio_index": audio_idx,
            "stream_index": int(st.get("index", audio_idx)),
            "language": lang_low,
            "title": title,
            "codec": codec,
            "channels": channels,
            "is_russian": is_ru,
            "label": label,
        })
        if is_ru and default_ru is None:
            default_ru = audio_idx

    default_track = default_ru if default_ru is not None else (0 if tracks else None)
    return {"tracks": tracks, "default_track": default_track}


def probe_audio_tracks(ffprobe: str, path) -> dict:
    """Возвращает список аудиодорожек файла и индекс дорожки по умолчанию через ffprobe."""
    result = run_hidden(
        [
            ffprobe, "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=index,codec_name,channels:stream_tags=language,title",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if result.returncode != 0 or not (result.stdout or "").strip():
        return {"tracks": [], "default_track": None}
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return {"tracks": [], "default_track": None}
    return parse_ffprobe_audio_tracks(data)


def extract_audio_track_for_whisper(ffmpeg: str, video_path: Path, audio_index: int, out_wav: Path) -> Path:
    """Извлекает выбранную аудиодорожку в лёгкий 16кГц WAV без копирования исходного видео."""
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = run_hidden(
        [
            ffmpeg, "-y", "-v", "error",
            "-i", str(video_path),
            "-map", f"0:a:{int(audio_index)}",
            "-vn", "-ac", "1", "-ar", "16000",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    if proc.returncode != 0 or not out_wav.is_file() or out_wav.stat().st_size < 100:
        raise RuntimeError(f"Не удалось извлечь аудиодорожку #{audio_index + 1}: {(proc.stderr or '')[-300:]}")
    return out_wav


def build_movie_parts(
    duration: float,
    part_len: float = 75.0,
    start_minute: float = 0.0,
    start_part: int = 1,
    movie_title: str = "Фильм",
) -> list[dict]:
    """Разбивает фильм по порядку на «Часть 1, Часть 2, ...» начиная с минуты/части."""
    dur = float(duration)
    plen = max(10.0, float(part_len or 75.0))
    if dur <= 0:
        raise ValueError("Длительность фильма должна быть больше нуля")

    s_min = max(0.0, float(start_minute or 0.0))
    s_part = max(1, int(start_part or 1))
    offset = (s_min * 60.0) if s_min > 0 else float((s_part - 1) * plen)
    if offset >= dur - 1.0:
        raise ValueError(
            f"Точка старта ({format_ts(offset)}) выходит за пределы длительности ({format_ts(dur)})"
        )

    raw_segs: list[Segment] = []
    cur = offset
    while cur < dur - 0.1:
        nxt = min(cur + plen, dur)
        raw_segs.append(Segment(cur, nxt))
        cur = nxt
    segs = _merge_short_tail(raw_segs)
    base_name = (movie_title or "Фильм").strip() or "Фильм"

    parts: list[dict] = []
    for i, seg in enumerate(segs):
        part_num = s_part + i
        parts.append({
            "index": i,
            "part_number": part_num,
            "segment": Segment(round(seg.start, 3), round(seg.end, 3)),
            "start": round(seg.start, 3),
            "end": round(seg.end, 3),
            "duration": round(seg.duration, 3),
            "title": f"{base_name} — Часть {part_num}",
            "badge": f"Часть {part_num}",
        })
    return parts
