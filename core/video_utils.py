"""Сжатие видеоклипов для отправки в Telegram/aiogram."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from utils.system_check import run_hidden

TG_MAX_TARGET_BYTES = 48 * 1024 * 1024
MIN_VIDEO_KBPS = 300
MAX_COMPRESS_PASSES = 16
SCALE_STEPS: tuple[int | None, ...] = (None, 720, 540)


def target_video_kbps(duration_sec: float) -> int:
    """Целевой битрейт видео под лимит Telegram: 46 МБ минус аудио 160 kbps."""
    kbps = int(((46 * 8192) / max(1.0, duration_sec)) - 160)
    return max(1000, min(8000, kbps))


def _tg_encoder_args(encoder: str) -> list[str]:
    enc = (encoder or "libx264").strip() or "libx264"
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
    """Сжимает MP4 под лимит Telegram итеративным снижением битрейта/разрешения.

    После каждого прохода проверяется фактический размер файла <= max_bytes.
    Если уложиться не удалось даже на минимальном битрейте и 540p, выбрасывается
    понятная ошибка до попытки отправки в Telegram.
    """
    src = Path(src_path)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    dur = max(float(duration_sec or 0.0), 1.0)
    initial_kbps = target_video_kbps(dur)
    eff_timeout = float(timeout) if timeout is not None else max(120.0, dur * 6.0)
    runner = run_fn or run_hidden

    def _run_encode(enc: str, video_kbps: int, max_height: int | None) -> tuple[Any, bool]:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-v", "error",
            "-i", str(src),
        ]
        if max_height is not None:
            cmd += ["-vf", f"scale=-2:{int(max_height)}"]
        cmd += [
            *_tg_encoder_args(enc),
            "-b:v", f"{video_kbps}k",
            "-maxrate", f"{video_kbps}k",
            "-bufsize", f"{video_kbps * 2}k",
            "-c:a", "aac", "-b:a", audio_bitrate,
            "-movflags", "+faststart",
            str(out),
        ]
        try:
            proc = runner(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=eff_timeout,
            )
        except Exception as exc:
            return SimpleNamespace(returncode=1, stderr=str(exc)), False
        ok = proc.returncode == 0 and out.is_file() and out.stat().st_size >= min_bytes
        return proc, ok

    active_enc = (encoder or "libx264").strip() or "libx264"
    hw_fallback_done = active_enc == "libx264"
    video_kbps = max(MIN_VIDEO_KBPS, int(initial_kbps))
    scale_idx = 0
    max_height = SCALE_STEPS[scale_idx]
    last_actual = 0

    for _attempt in range(MAX_COMPRESS_PASSES):
        proc, ok = _run_encode(active_enc, video_kbps, max_height)
        if not ok:
            if active_enc != "libx264" and not hw_fallback_done:
                out.unlink(missing_ok=True)
                active_enc = "libx264"
                hw_fallback_done = True
                continue
            err = (getattr(proc, "stderr", "") or "")[-300:]
            out.unlink(missing_ok=True)
            raise RuntimeError(f"Не удалось сжать видео для Telegram: {err}")

        last_actual = out.stat().st_size
        if max_bytes <= 0 or last_actual <= max_bytes:
            return out

        next_kbps = video_kbps
        next_scale_idx = scale_idx
        if video_kbps > MIN_VIDEO_KBPS:
            reduced = int(video_kbps * (max_bytes / max(1, last_actual)) * 0.90)
            next_kbps = max(MIN_VIDEO_KBPS, min(video_kbps - 1, reduced))
        elif scale_idx + 1 < len(SCALE_STEPS):
            next_scale_idx = scale_idx + 1
            next_kbps = MIN_VIDEO_KBPS
        else:
            break
        if next_kbps == video_kbps and next_scale_idx == scale_idx:
            break
        out.unlink(missing_ok=True)
        video_kbps = next_kbps
        scale_idx = next_scale_idx
        max_height = SCALE_STEPS[scale_idx]

    actual = last_actual if last_actual else (out.stat().st_size if out.is_file() else 0)
    out.unlink(missing_ok=True)
    raise RuntimeError(
        f"Не удалось уложить видео в лимит Telegram ({max_bytes} байт): "
        f"даже после снижения битрейта до {video_kbps} kbps и разрешения "
        f"{max_height or 'исходного'} файл занимает {actual} байт."
    )
