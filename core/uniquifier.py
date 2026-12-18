"""Лёгкая однопроходная уникализация клипов.

Меняет метаданные под смартфон, микро-скорость, цвет и звук в одном проходе
FFmpeg. Никаких тяжёлых попиксельных фильтров (noise/unsharp/geq/alpha),
никакого второго прохода и stream-copy.

`uniquify_mode == "off"` не меняет команду вообще: все функции возвращают
пустые значения, а processor оставляет прежний граф байт-в-байт.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

VALID_MODES = ("off", "light", "light_no_zoom")

FPS_EXPR = "30000/1001"

_DEVICES: tuple[dict[str, str], ...] = (
    {
        "make": "Apple",
        "model": "iPhone 15 Pro",
        "software": "18.1.1",
        "quicktime_model": "iPhone15,2",
    },
    {
        "make": "Apple",
        "model": "iPhone 16 Pro Max",
        "software": "18.2",
        "quicktime_model": "iPhone17,2",
    },
    {
        "make": "Apple",
        "model": "iPhone 14 Pro",
        "software": "18.1",
        "quicktime_model": "iPhone15,2",
    },
    {
        "make": "Apple",
        "model": "iPhone 15",
        "software": "18.3",
        "quicktime_model": "iPhone15,4",
    },
    {
        "make": "Samsung",
        "model": "Samsung Galaxy S24 Ultra",
        "software": "Android 14 / One UI 6.1",
        "quicktime_model": "SM-S928B",
    },
    {
        "make": "Samsung",
        "model": "Samsung Galaxy S23 Ultra",
        "software": "Android 14 / One UI 6.1",
        "quicktime_model": "SM-S918B",
    },
)

_AUDIO_BITRATES = ("128k", "160k", "192k")
_SAMPLE_RATES = (44100, 48000)


@dataclass(frozen=True)
class UniquifyPlan:
    mode: str
    trim_start: float
    trim_end: float
    fps: str
    speed: float
    zoom: float
    dx: int
    dy: int
    contrast: float
    brightness: float
    saturation: float
    gamma: float
    grid: int
    sample_rate: int
    audio_bitrate: str
    bass: float
    treble: float
    make: str
    model: str
    software: str
    quicktime_model: str
    creation_time: str
    source_duration: float
    extra_metadata: dict[str, str] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.mode in ("light", "light_no_zoom")

    @property
    def zoom_enabled(self) -> bool:
        return self.mode == "light"

    def out_duration(self) -> float:
        return max(0.1, self.source_duration - self.trim_start - self.trim_end)


def _now_iso_backdated(rng: random.Random) -> str:
    delta = timedelta(
        hours=rng.uniform(1.0, 14.0 * 24.0),
        minutes=rng.randint(0, 59),
        seconds=rng.randint(0, 59),
    )
    stamp = datetime.now(UTC) - delta
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_mode(mode: str | None) -> str:
    raw = (mode or "off").strip().lower()
    return raw if raw in VALID_MODES else "off"


def make_plan(
    mode: str | None,
    duration: float,
    *,
    seed: int | None = None,
    now: datetime | None = None,
) -> UniquifyPlan | None:
    """Генерирует план один раз на клип. Для "off" возвращает None."""
    eff = normalize_mode(mode)
    if eff == "off":
        return None
    rng = random.Random(seed)
    dur = max(0.0, float(duration))
    short = dur < 2.5
    trim_start = 0.0 if short else round(rng.uniform(0.05, 0.20), 2)
    trim_end = 0.0 if short else round(rng.uniform(0.05, 0.20), 2)
    # Оставляем хотя бы 0.3 с полезного материала.
    if dur - trim_start - trim_end < 0.3:
        trim_start = trim_end = 0.0

    speed = round(rng.uniform(0.97, 0.99) if rng.random() < 0.5 else rng.uniform(1.01, 1.03), 4)
    zoom = round(rng.uniform(1.02, 1.05), 4) if eff == "light" else 1.0
    max_dx = int(round((1080 * zoom - 1080) / 2))
    max_dy = int(round((1920 * zoom - 1920) / 2))
    dx = rng.randint(-max_dx, max_dx) if max_dx > 0 else 0
    dy = rng.randint(-max_dy, max_dy) if max_dy > 0 else 0

    device = rng.choice(_DEVICES)
    extra: dict[str, str] = {}
    if device["make"] == "Apple":
        extra["com.apple.quicktime.make"] = "Apple"
        extra["com.apple.quicktime.model"] = device["quicktime_model"]
        extra["com.apple.quicktime.software"] = device["software"]

    if now is not None:
        delta = timedelta(
            hours=rng.uniform(1.0, 14.0 * 24.0),
            minutes=rng.randint(0, 59),
            seconds=rng.randint(0, 59),
        )
        creation = (now - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        creation = _now_iso_backdated(rng)

    return UniquifyPlan(
        mode=eff,
        trim_start=trim_start,
        trim_end=trim_end,
        fps=FPS_EXPR,
        speed=speed,
        zoom=zoom,
        dx=dx,
        dy=dy,
        contrast=round(rng.uniform(1.00, 1.06), 3),
        brightness=round(rng.uniform(-0.015, 0.015), 4),
        saturation=round(rng.uniform(1.03, 1.12), 3),
        gamma=round(rng.uniform(0.98, 1.02), 3),
        grid=rng.randint(48, 64),
        sample_rate=rng.choice(_SAMPLE_RATES),
        audio_bitrate=rng.choice(_AUDIO_BITRATES),
        bass=round(rng.uniform(1.0, 2.5), 2),
        treble=round(rng.uniform(0.5, 2.0), 2),
        make=device["make"],
        model=device["model"],
        software=device["software"],
        quicktime_model=device["quicktime_model"],
        creation_time=creation,
        source_duration=dur,
        extra_metadata=extra,
    )


def video_prefix_filters(plan: UniquifyPlan | None) -> str:
    """Трим + микрозум + цвет + сетка. Ставится ДО прожига субтитров."""
    if plan is None or not plan.active:
        return ""
    parts: list[str] = []
    if plan.trim_start or plan.trim_end:
        end = max(0.1, plan.source_duration - plan.trim_end)
        parts.append(f"trim=start={plan.trim_start:.3f}:end={end:.3f},setpts=PTS-STARTPTS")
    if plan.zoom_enabled:
        w = int(round(1080 * plan.zoom))
        h = int(round(1920 * plan.zoom))
        x = f"(iw-1080)/2{plan.dx:+d}"
        y = f"(ih-1920)/2{plan.dy:+d}"
        parts.append(f"scale={w}:{h}:flags=fast_bilinear,crop=1080:1920:x={x}:y={y}")
    parts.append(
        "eq="
        f"contrast={plan.contrast}:brightness={plan.brightness}:"
        f"saturation={plan.saturation}:gamma={plan.gamma}"
    )
    parts.append(f"drawgrid=w={plan.grid}:h={plan.grid}:t=1:c=white@0.025")
    return ",".join(parts)


def video_suffix_filters(plan: UniquifyPlan | None) -> str:
    """Микро-скорость и фиксированный FPS. Ставится после субтитров."""
    if plan is None or not plan.active:
        return ""
    return f"setpts=PTS/{plan.speed:.5f},fps={plan.fps}"


def audio_filters(plan: UniquifyPlan | None) -> str:
    if plan is None or not plan.active:
        return ""
    sr = int(plan.sample_rate)
    rate = int(round(sr * plan.speed))
    trim = ""
    if plan.trim_start or plan.trim_end:
        end = max(0.1, plan.source_duration - plan.trim_end)
        trim = (
            f"atrim=start={plan.trim_start:.3f}:end={end:.3f},"
            "asetpts=PTS-STARTPTS,"
        )
    return (
        f"{trim}aresample={sr},asetrate={rate},aresample={sr},"
        f"bass=g={plan.bass},treble=g={plan.treble}"
    )


def metadata_args(plan: UniquifyPlan | None) -> list[str]:
    """Аргументы метаданных. Для off — пусто (команда не меняется)."""
    if plan is None or not plan.active:
        return []
    args = [
        "-map_metadata", "-1",
        # bitexact убирает авто-тег encoder=Lavf... (иначе -map_metadata -1 его не чистит).
        "-fflags", "+bitexact",
        "-flags:v", "+bitexact",
        "-flags:a", "+bitexact",
        "-metadata", f"make={plan.make}",
        "-metadata", f"model={plan.model}",
        "-metadata", f"software={plan.software}",
        "-metadata", f"creation_time={plan.creation_time}",
        "-metadata:s:v:0", f"handler_name={plan.model}",
        "-metadata:s:a:0", "handler_name=Core Media Audio",
    ]
    for key, value in plan.extra_metadata.items():
        args += ["-metadata", f"{key}={value}"]
    return args


def movflags(plan: UniquifyPlan | None) -> str:
    return "+faststart+use_metadata_tags" if plan is not None and plan.active else "+faststart"


def log_line(plan: UniquifyPlan | None) -> str:
    if plan is None or not plan.active:
        return "Уникализация: off"
    zoom_txt = f"zoom {round((plan.zoom - 1.0) * 100, 1)}%" if plan.zoom_enabled else "без зума"
    return (
        f"Уникализация: {plan.mode} · {plan.model} · {plan.speed:.2f}x · "
        f"{zoom_txt} · {plan.sample_rate // 1000}kHz/{plan.audio_bitrate}"
    )


def audio_bitrate(plan: UniquifyPlan | None) -> str:
    return plan.audio_bitrate if plan is not None and plan.active else "192k"


def sample_rate(plan: UniquifyPlan | None) -> int:
    return plan.sample_rate if plan is not None and plan.active else 48000


# ------------------------------------------------------------------ ASS timing
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?$")


def _parse_ass_time(raw: str) -> float | None:
    m = _ASS_TIME_RE.match((raw or "").strip())
    if not m:
        return None
    hh, mm, ss, frac = m.groups()
    cs = int((frac or "0").ljust(2, "0")[:2])
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + cs / 100.0


def _format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hh, rem = divmod(total_cs, 360000)
    mm, rem = divmod(rem, 6000)
    ss, cs = divmod(rem, 100)
    return f"{hh}:{mm:02d}:{ss:02d}.{cs:02d}"


def _adjust_karaoke(text: str, start: float, end: float, trim: float, speed: float) -> str:
    r"""Метки \k в ASS задают длительности в сотых долях секунды внутри Dialogue."""
    cursor = start
    boundary = round(max(0.0, start - trim) * 100 / speed)

    def adjust(match: re.Match[str]) -> str:
        nonlocal cursor, boundary
        cursor += int(match[1]) / 100
        # Округляем границы, чтобы не накапливать ошибку от слова к слову.
        new_boundary = round(max(0.0, min(cursor, end) - trim) * 100 / speed)
        duration = new_boundary - boundary
        boundary = new_boundary
        return r"{\k" + str(duration) + "}"

    return re.sub(r"\{\\k(\d+)\}", adjust, text)


def adjust_ass_text(text: str, plan: UniquifyPlan | None) -> str:
    """Сдвигает/сжимает таймкоды Dialogue под trim_start и speed."""
    if plan is None or not plan.active or not text:
        return text
    trim = plan.trim_start
    speed = plan.speed or 1.0
    duration = plan.source_duration
    end_limit = max(0.0, duration - plan.trim_end)

    out: list[str] = []
    start_idx, end_idx = 1, 2
    in_events = False
    for line in text.splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if low.startswith("["):
            in_events = low == "[events]"
            out.append(line)
            continue
        if in_events and low.startswith("format:"):
            fields = [f.strip().lower() for f in stripped.split(":", 1)[1].split(",")]
            if "start" in fields:
                start_idx = fields.index("start")
            if "end" in fields:
                end_idx = fields.index("end")
            out.append(line)
            continue
        if in_events and low.startswith("dialogue:"):
            head, _, payload = line.partition(":")
            parts = payload.split(",", 9)
            if len(parts) <= max(start_idx, end_idx):
                out.append(line)
                continue
            start = _parse_ass_time(parts[start_idx])
            end = _parse_ass_time(parts[end_idx])
            if start is None or end is None:
                out.append(line)
                continue
            if end <= trim or start >= end_limit:
                continue
            new_start = max(0.0, (start - trim) / speed)
            new_end = max(0.0, (min(end, end_limit) - trim) / speed)
            if new_end <= new_start:
                continue
            parts[start_idx] = _format_ass_time(new_start)
            parts[end_idx] = _format_ass_time(new_end)
            if len(parts) == 10 and r"{\k" in parts[9]:
                parts[9] = _adjust_karaoke(parts[9], start, min(end, end_limit), trim, speed)
            out.append(f"{head}:{','.join(parts)}")
            continue
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def adjust_ass_file(src: Path | str, plan: UniquifyPlan | None, dst: Path) -> Path:
    """Пишет скорректированный ASS рядом и возвращает путь."""
    path = Path(src)
    text = path.read_text(encoding="utf-8", errors="replace")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(adjust_ass_text(text, plan), encoding="utf-8")
    return dst


def describe(plan: UniquifyPlan | None) -> dict[str, Any]:
    if plan is None:
        return {"mode": "off"}
    return {
        "mode": plan.mode,
        "model": plan.model,
        "speed": plan.speed,
        "zoom": plan.zoom,
        "sample_rate": plan.sample_rate,
        "audio_bitrate": plan.audio_bitrate,
    }
