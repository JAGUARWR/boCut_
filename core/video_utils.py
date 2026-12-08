"""Общие видеоутилиты без зависимостей от Telegram/aiogram."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from utils.system_check import run_hidden

TG_MAX_TARGET_BYTES = 48 * 1024 * 1024


def target_video_kbps(duration_sec: float) -> int:
    """Целевой видеобитрейт под лимит Telegram: 46 МБ полезной нагрузки минус аудио."""
    kbps = int(((46 * 8192) / max(1.0, duration_sec)) - 160)
    return max(1000, min(8000, kbps))


def _tg_encoder_args(encoder: str) -> list[str]:
    enc = (encoder or "libx264").strip()
    args = ["-c:v", enc]
    if enc == "h264_nvenc":
        args += ["-preset", "p4", "-rc", "vbr"]
    elif enc == "h264_qsv":
        args += ["-preset", "medium"]
    elif enc == "h264_amf":
        args += ["-quality", "balanced"]
    else:
        args += ["-preset", "fast"]
    return args


def compress_video_for_telegram(
    src_path: Path,
    out_path: Path,
    *,
    ffmpeg: str,
    duration_sec: float,
    encoder: str = "libx264",
    audio_bitrate: str = "96k",
    min_bytes: int = 1000,
    max_bytes: int = TG_MAX_TARGET_BYTES,
    timeout: float | None = None,
    run_fn: Any = None,
) -> Path:
    """Сжимает MP4 под лимит Telegram (<= 48 МБ), не изменяя исходный файл."""
    src = Path(src_path)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    dur = max(float(duration_sec or 0.0), 1.0)
    kbps = target_video_kbps(dur)
    eff_timeout = float(timeout) if timeout is not None else max(120.0, dur * 6.0)
    runner = run_fn or run_hidden

    def _run_encode(enc: str, video_kbps: int) -> tuple[Any, bool]:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-v", "error",
            "-i", str(src),
            *_tg_encoder_args(enc),
            "-b:v", f"{video_kbps}k",
            "-maxrate", f"{video_kbps}k",
            "-bufsize", f"{video_kbps * 2}k",
            "-c:a", "aac", "-b:a", audio_bitrate,
            "-movflags", "+faststart",
            str(out),
        ]
        proc = runner(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
        )
        ok = proc.returncode == 0 and out.is_file() and out.stat().st_size >= min_bytes
        return proc, ok

    active_enc = (encoder or "libx264").strip()
    proc, ok = _run_encode(active_enc, kbps)
    if not ok and active_enc != "libx264":
        out.unlink(missing_ok=True)
        active_enc = "libx264"
        proc, ok = _run_encode(active_enc, kbps)

    if ok and max_bytes > 0 and out.stat().st_size > max_bytes and kbps > 300:
        actual = out.stat().st_size
        reduced_kbps = max(300, int(kbps * (max_bytes / actual) * 0.90))
        if reduced_kbps < kbps:
            out.unlink(missing_ok=True)
            proc, ok = _run_encode(active_enc, reduced_kbps)

    if not ok:
        err = (getattr(proc, "stderr", "") or "")[-300:]
        raise RuntimeError(f"Не удалось сжать видео под лимит Telegram: {err}")
    return out
