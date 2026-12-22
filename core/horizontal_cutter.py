"""Independent 16:9 cutter. Only the server chooses output and working directories."""
from __future__ import annotations

import json
import math
import queue
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from core import banner_utils, downloader, horizontal_speech, paths, processor, runtime

MAX_SEGMENTS = 200
ENCODE_STALL_TIMEOUT = 120.0
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".mts", ".m2ts", ".flv", ".wmv"}
BANNER_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
BANNER_MEDIA_SUFFIXES = BANNER_IMAGE_SUFFIXES | {".mp4", ".webm", ".mov", ".mkv"}
Progress = Callable[[str, float], None]


@dataclass(frozen=True)
class BannerSpec:
    path: Path
    mode: str = "overlay"
    timing: str = "middle"
    at_sec: float | None = None
    duration_sec: float | None = None
    scale: float = 0.35
    position: str = "bottom"
    chromakey: bool = False
    audio: bool = False
    bg_mode: str | None = None


def _as_bool(value, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value in (None, 0, 1):
        return bool(value)
    raise ValueError(f"Параметр {name} должен быть логическим.")


def validate_banner_config(payload: dict | None) -> BannerSpec | None:
    """Проверяет banner-объект API и безопасно разрешает файл только из папок баннеров Studio."""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError("Некорректный объект баннера.")
    raw_file = str(payload.get("banner_file") or "").strip()
    if not raw_file and not any(k != "banner_file" for k in payload):
        return None
    if not raw_file:
        raise ValueError("Выберите баннер из папки баннеров Studio.")
    # Только имя файла без каталогов и .. — защита от path traversal.
    if (raw_file in (".", "..") or "/" in raw_file or "\\" in raw_file
            or ".." in Path(raw_file).parts or any(ord(c) < 32 for c in raw_file)):
        raise ValueError("Некорректное имя баннера.")
    resolved: Path | None = None
    for folder in paths.banner_search_dirs():
        try:
            base = Path(folder).resolve()
            cand = (base / raw_file).resolve()
            if not cand.is_relative_to(base) or not cand.is_file():
                continue
            if cand.suffix.lower() not in BANNER_MEDIA_SUFFIXES:
                continue
            resolved = cand
            break
        except OSError:
            continue
    if resolved is None:
        raise ValueError("Баннер не найден в папке баннеров Studio.")
    mode = str(payload.get("banner_mode") or "overlay").strip().lower()
    if mode not in ("overlay", "midroll_pause"):
        raise ValueError("Режим баннера: overlay или midroll_pause.")
    timing = str(payload.get("banner_timing") or "middle").strip().lower()
    if timing not in ("middle", "start", "end", "custom"):
        raise ValueError("Момент баннера: middle, start, end или custom.")
    at_sec = payload.get("banner_at_sec")
    if at_sec is not None:
        at_sec = float(at_sec)
        if not math.isfinite(at_sec) or at_sec < 0:
            raise ValueError("banner_at_sec должен быть неотрицательным числом.")
    elif timing == "custom":
        raise ValueError("Для banner_timing=custom укажите banner_at_sec.")
    duration = payload.get("banner_duration_sec")
    if duration is not None:
        duration = float(duration)
        if not math.isfinite(duration) or duration <= 0 or duration > 3600:
            raise ValueError("banner_duration_sec должен быть положительным числом.")
    scale_raw = payload.get("banner_scale", 0.35)
    scale = float(scale_raw)
    if not math.isfinite(scale) or not 0.1 <= scale <= 1.0:
        raise ValueError("banner_scale должен быть в диапазоне 0.1..1.0.")
    position = str(payload.get("banner_position") or "bottom").strip().lower()
    if position not in ("bottom", "top", "center", "bottom_right", "bottom_left"):
        raise ValueError("banner_position: bottom, top, center, bottom_right или bottom_left.")
    bg_mode = payload.get("banner_bg_mode")
    if bg_mode not in (None, "none", "green", "black", "black_screen"):
        raise ValueError("Неизвестный режим удаления фона.")
    return BannerSpec(
        bg_mode=bg_mode,
        path=resolved, mode=mode, timing=timing, at_sec=at_sec,
        duration_sec=duration, scale=scale, position=position,
        chromakey=_as_bool(payload.get("banner_chromakey", False), "banner_chromakey"),
        audio=_as_bool(payload.get("banner_audio", False), "banner_audio"),
    )


def resolve_banner_runtime(spec: BannerSpec, ffprobe: str) -> tuple[float, bool]:
    """Возвращает (длительность показа, есть ли звук) для баннера."""
    is_image = spec.path.suffix.lower() in BANNER_IMAGE_SUFFIXES
    duration, has_audio = processor.probe_banner_media(ffprobe, str(spec.path))
    if is_image:
        duration = float(spec.duration_sec) if spec.duration_sec else 5.0
        has_audio = False
    elif spec.duration_sec:
        duration = float(spec.duration_sec)
    elif not math.isfinite(duration) or duration <= 0:
        duration = 5.0
    return max(0.2, float(duration)), bool(has_audio)


def resolve_banner_start(
    spec: BannerSpec, base_duration: float, banner_duration: float, *, pause_mode: bool = False,
) -> float:
    total = max(0.0, float(base_duration))
    bd = max(0.2, float(banner_duration))
    if spec.timing == "start":
        return 0.0
    if spec.timing == "end":
        return total if pause_mode else max(0.0, total - bd)
    if spec.timing == "custom" and spec.at_sec is not None:
        start = max(0.0, float(spec.at_sec))
        if pause_mode:
            return min(start, total)
        # Honour an explicit cue even if the banner has to end early.
        return start if start < total - 1 / 30 else max(0.0, total - bd)
    if pause_mode:
        return max(0.0, min(total, total / 2.0))
    return max(0.0, total / 2.0 - bd / 2.0)


def _banner_video_chain(spec: BannerSpec, exe: str, duration: float) -> str:
    mode = spec.bg_mode or ("green" if spec.chromakey else "none")
    chain = f"[1:v]setpts=PTS-STARTPTS,fps=30,trim=duration={duration:.6f},format=rgba"
    if mode != "none":
        color = banner_utils.detect_green_key_color(spec.path, exe) if mode == "green" else ""
        chain += "," + banner_utils.build_banner_key_filter(
            mode, key_color=color, similarity=0.12 if mode == "black" else 0.20,
        )
    width = max(2, round(960 * spec.scale) * 2)
    return chain + "," + banner_utils.scale_banner(
        f"{width}:1080:force_original_aspect_ratio=decrease:force_divisible_by=2"
    ) + ",setsar=1"


def _overlay_position(position: str) -> tuple[str, str]:
    return {
        "bottom": ("(W-w)/2", "H-h"),
        "top": ("(W-w)/2", "0"),
        "center": ("(W-w)/2", "(H-h)/2"),
        "bottom_right": ("W-w", "H-h"),
        "bottom_left": ("0", "H-h"),
    }[position]


def banner_command(
    exe: str,
    src: Path,
    dest: Path,
    banner: BannerSpec,
    duration: float,
    *,
    has_audio: bool,
    banner_duration: float,
    banner_has_audio: bool,
) -> list[str]:
    """Собирает FFmpeg-команду для баннера overlay или midroll_pause в 1920×1080."""
    banner_input = processor._banner_input_args(str(banner.path), runtime.find_ffprobe(), loop=True)
    cmd = [*_base(exe), "-i", str(src), *banner_input]
    bd = max(0.2, float(banner_duration))
    base_dur = max(0.1, float(duration))
    video_parts: list[str] = []
    audio_parts: list[str] = []
    use_banner_audio = bool(banner.audio)
    base = (
        "[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,setpts=PTS-STARTPTS,fps=30"
    )
    x_expr, y_expr = _overlay_position(banner.position)
    overlay = f"overlay=x={x_expr}:y={y_expr}:format=rgb:alpha=straight"
    badge = _banner_video_chain(banner, exe, bd)
    if banner.mode == "overlay":
        start = resolve_banner_start(banner, base_dur, bd, pause_mode=False)
        # Shift the first frame along with the audio. enable alone advances
        # animations while invisible and can show a blank tail at the cue.
        video_parts.append(base + "[base]")
        video_parts.append(badge + f",setpts=PTS-STARTPTS+{start:.6f}/TB[banner]")
        video_parts.append(
            f"[base][banner]{overlay}:enable='gte(t,{start:.6f})*lt(t,{start + bd:.6f})',format=yuv420p[vout]"
        )
        if use_banner_audio:
            if has_audio:
                audio_parts.append(
                    f"[0:a:0]aresample=48000:async=1:first_pts=0,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"apad=whole_dur={base_dur:.6f},atrim=duration={base_dur:.6f}[a_main]"
                )
            else:
                audio_parts.append(
                    f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{base_dur:.6f},asetpts=PTS-STARTPTS[a_main]"
                )
            delay = int(round(start * 1000))
            delay_filter = f",adelay={delay}:all=1" if delay > 0 else ""
            if banner_has_audio:
                audio_parts.append(
                    f"[1:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{bd:.6f},apad=whole_dur={bd:.6f}{delay_filter}[a_banner]"
                )
            else:
                audio_parts.append(
                    f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{bd:.6f},asetpts=PTS-STARTPTS{delay_filter}[a_banner]"
                )
            audio_parts.append(
                "[a_main][a_banner]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
            )
        out_duration = base_dur
    else:
        insert = resolve_banner_start(banner, base_dur, bd, pause_mode=True)
        insert = max(0.0, min(base_dur, insert))
        has_pre = insert > 0.001
        has_post = insert < base_dur - 0.001
        # Composite onto the paused source, including the first/last frame.
        # concat alone has no background onto which it can resolve alpha.
        branches = ["freeze"] + (["pre"] if has_pre else []) + (["post"] if has_post else [])
        video_parts.append(base + f",split={len(branches)}" + "".join(f"[{b}_src]" for b in branches))
        video_labels, audio_labels = ["[badge]"], ["[abadge]"]
        if has_pre:
            video_parts.append(f"[pre_src]trim=end={insert:.6f},setpts=PTS-STARTPTS[vpre]")
            video_labels.insert(0, "[vpre]")
            audio_labels.insert(0, "[apre]")
        if has_post:
            video_parts.append(f"[post_src]trim=start={insert:.6f},setpts=PTS-STARTPTS[vpost]")
            video_labels.append("[vpost]")
            audio_labels.append("[apost]")
        frame = max(0, math.ceil(insert * 30) - 1)
        video_parts.append(
            f"[freeze_src]tpad=stop_mode=clone:stop=-1,trim=start_frame={frame}:end_frame={frame + 1},"
            f"setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={bd:.6f},trim=duration={bd:.6f}[still]"
        )
        video_parts.append(badge + "[banner]")
        video_parts.append(f"[still][banner]{overlay},format=yuv420p[badge]")
        video_parts.append(
            f"{''.join(video_labels)}concat=n={len(video_labels)}:v=1:a=0[vout]"
        )
        if has_audio or use_banner_audio:
            if has_audio:
                audio_parts.append(
                    f"[0:a:0]aresample=48000:async=1:first_pts=0,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"apad=whole_dur={base_dur:.6f},atrim=duration={base_dur:.6f}[amain_src]"
                )
            else:
                audio_parts.append(
                    f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{base_dur:.6f},asetpts=PTS-STARTPTS[amain_src]"
                )
            if has_pre and has_post:
                audio_parts.append("[amain_src]asplit=2[apre_s][apost_s]")
                audio_parts.append(f"[apre_s]atrim=0:{insert:.6f},asetpts=PTS-STARTPTS[apre]")
                audio_parts.append(f"[apost_s]atrim=start={insert:.6f},asetpts=PTS-STARTPTS[apost]")
            elif has_pre:
                audio_parts.append(f"[amain_src]atrim=0:{insert:.6f},asetpts=PTS-STARTPTS[apre]")
            else:
                audio_parts.append(f"[amain_src]atrim=start={insert:.6f},asetpts=PTS-STARTPTS[apost]")
            if use_banner_audio and banner_has_audio:
                audio_parts.append(
                    f"[1:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{bd:.6f},apad=whole_dur={bd:.6f},asetpts=PTS-STARTPTS[abadge]"
                )
            else:
                audio_parts.append(
                    f"anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{bd:.6f},asetpts=PTS-STARTPTS[abadge]"
                )
            audio_parts.append(
                f"{''.join(audio_labels)}concat=n={len(audio_labels)}:v=0:a=1[aout]"
            )
        out_duration = base_dur + bd
    graph = ";".join([*video_parts, *audio_parts])
    cmd += ["-filter_complex", graph, "-map", "[vout]"]
    if audio_parts:
        cmd += ["-map", "[aout]"]
    else:
        cmd += ["-map", "0:a:0?"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{out_duration:.6f}", "-movflags", "+faststart", str(dest),
    ]
    return cmd


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    title: str

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Source:
    original: Path
    playback: Path
    duration: float
    width: int
    height: int
    copy_ok: bool
    fingerprint: tuple[int, int, int, int]
    has_audio: bool
    video_copy_ok: bool

    def check_file(self) -> None:
        if fingerprint(self.original) != self.fingerprint:
            raise ValueError("Исходный файл изменился. Откройте его заново.")


def fingerprint(path: Path) -> tuple[int, int, int, int]:
    if path.resolve() != path:
        raise ValueError("Исходный файл был заменён.")
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


_URL_TRACKING_PARAMS = frozenset({
    "si", "feature", "fbclid", "gclid", "igshid", "ref", "referrer", "spm",
    "t", "time_continue", "pp", "ab_channel",
})


def normalize_source_url(value: str) -> str:
    """Канонический URL для ключа кэша: без fragment и лишних query-хвостов."""
    raw = str(value or "").strip()
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("Нужна корректная http(s)-ссылка на видео.")
    scheme = parts.scheme.lower()
    host = parts.hostname.lower()
    if downloader.is_vk_url(raw) or downloader.is_kick_url(raw):
        return downloader.normalize_platform_url(raw)
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = parts.query
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}:
        video_id = parse_qs(query).get("v", [""])[0].strip()
        if host in {"youtu.be", "www.youtu.be"} or path.startswith(("/live/", "/shorts/", "/embed/")):
            video_id = path.rsplit("/", 1)[-1]
        if video_id:
            return "https://www.youtube.com/watch?" + urlencode({"v": video_id})
        query = ""
    elif host in {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}:
        return "https://www.twitch.tv" + path
    else:
        kept = [
            (key, val) for key, val in parse_qs(query, keep_blank_values=True).items()
            if not key.lower().startswith("utm_") and key.lower() not in _URL_TRACKING_PARAMS
        ]
        kept.sort(key=lambda item: item[0])
        query = urlencode(kept, doseq=True)
    return f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")


def validate_source(value: str) -> str | Path:
    raw = value.strip()
    if not raw or any(ord(c) < 32 for c in raw):
        raise ValueError("Выберите видеофайл или вставьте ссылку на запись.")
    if raw.lower().startswith(("http:", "https:")):
        url = urlsplit(raw)
        host = url.hostname or ""
        if url.username is not None or url.port is not None or "\\" in raw:
            raise ValueError("Некорректная ссылка на видео.")
        vk_url = downloader.normalize_vk_url(raw)
        if vk_url:
            return vk_url
        kick_url = downloader.normalize_kick_url(raw)
        if kick_url:
            return kick_url
        if host in {"twitch.tv", "www.twitch.tv", "m.twitch.tv"} and re.fullmatch(r"/videos/\d+/?", url.path):
            return raw
        if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
            if (url.path == "/watch" and parse_qs(url.query).get("v")) or re.fullmatch(
                r"/(live|shorts|embed)/[\w-]+/?", url.path
            ):
                return raw
        if host == "youtu.be" and re.fullmatch(r"/[\w-]+/?", url.path):
            return raw
        raise ValueError("Нужна ссылка на видео YouTube, Twitch, VK Video или Kick.")
    path = Path(raw)
    if not path.is_absolute() or raw.startswith(("\\\\", "//")) or path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError("Укажите полный путь к локальному видеофайлу.")
    if ".." in path.parts or ":" in raw[len(path.drive):] or path.is_symlink():
        raise ValueError("Выберите локальный файл напрямую, без перенаправлений.")
    resolved = path.resolve()
    if (str(resolved).startswith(("\\\\", "//")) or not resolved.is_file()
            or resolved.suffix.lower() not in VIDEO_EXTENSIONS):
        raise ValueError("Видеофайл не найден или недоступен.")
    return resolved


def validate_segments(items: list[dict], duration: float) -> list[Segment]:
    if not 1 <= len(items) <= MAX_SEGMENTS:
        raise ValueError(f"Добавьте от 1 до {MAX_SEGMENTS} отрезков.")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Не удалось определить длительность записи.")
    result = []
    for index, item in enumerate(items, 1):
        times = (item.get("start"), item.get("end"))
        if any(type(t) not in (int, float) or not 0 <= t <= duration for t in times):
            raise ValueError(f"Отрезок {index}: время должно находиться в пределах записи.")
        start, end = times
        if end <= start:
            raise ValueError(f"Отрезок {index}: конец должен быть позже начала.")
        title = item.get("title", "")
        if not isinstance(title, str) or len(title) > 160:
            raise ValueError(f"Отрезок {index}: название должно содержать до 160 символов.")
        result.append(Segment(float(start), float(end), title.strip() or f"Отрезок {index}"))
    return result


def _ffmpeg() -> str:
    exe = runtime.find_ffmpeg()
    if not exe:
        raise RuntimeError("FFmpeg не найден. Проверьте установку boCut.")
    return exe


def _base(exe: str) -> list[str]:
    return [exe, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"]


def _input(exe: str, src: Path, segment: Segment) -> list[str]:
    return [
        *_base(exe), "-ss", f"{segment.start:.6f}", "-protocol_whitelist", "file",
        "-i", str(src), "-t", f"{segment.duration:.6f}",
    ]


def _audio_clock(duration: float) -> str:
    # Pad late audio and trim preroll in exactly the same local timebase for ASR and output.
    return f"aresample=48000:async=1:first_pts=0,apad=whole_dur={duration:.6f},atrim=duration={duration:.6f}"


def speech_command(exe: str, src: Path, segment: Segment, dest: Path) -> list[str]:
    return [
        *_input(exe, src, segment), "-map", "0:a:0", "-vn", "-af", _audio_clock(segment.duration),
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest),
    ]


_AAC = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]


def cut_command(
    exe: str, src: Path, segment: Segment, dest: Path, *, copy: bool,
    censor_intervals: list[tuple[float, float]] | None = None, censor_mode: str = "beep",
    intermediate: bool = False,
) -> list[str]:
    cmd = [*_input(exe, src, segment), "-map", "0:V:0", "-map_chapters", "-1"]
    if censor_intervals is not None:
        clock = _audio_clock(segment.duration) + ",aformat=channel_layouts=stereo"
        if censor_intervals:
            graph = processor.censor_audio_graph(
                "[0:a:0]" + clock, "[voice]", censor_intervals, segment.duration, mode=censor_mode, precise=True,
            )
            if len(graph) > 8000:
                # Avoid Windows' command line limit. The directory is private to this job.
                script = dest.with_suffix(".filter")
                script.write_text(graph, encoding="ascii")
                cmd += ["-/filter_complex", str(script)]
            else:
                cmd += ["-filter_complex", graph]
            cmd += ["-map", "[voice]"]
        else:
            cmd += ["-map", "0:a:0", "-af", clock]
    else:
        cmd += ["-map", "0:a:0?"]
    if copy:
        # For a standalone filtered clip, MP4 edit lists hide keyframe preroll.
        # Concat needs nonnegative DTS, including the leading keyframe, in each part.
        timestamps = "disabled" if censor_intervals is not None and not intermediate else "make_zero"
        cmd += ["-c:v" if censor_intervals is not None else "-c", "copy", "-avoid_negative_ts", timestamps]
    else:
        # Fit the display aspect ratio (including non-square pixels) and pad rather than crop.
        cmd.extend([
            "-vf", "scale=w='min(1920,trunc(1080*dar/2)*2)':h='min(1080,trunc(1920/dar/2)*2)',"
            "setsar=1,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        ])
    if intermediate:
        # No per-cut AAC encoder priming. Encode once after concatenation.
        return [*cmd, "-c:a", "pcm_s16le", str(dest)]
    if not copy or censor_intervals is not None:
        cmd += _AAC
    return [*cmd, "-movflags", "+faststart", str(dest)]


def concat_command(exe: str, manifest: Path, dest: Path, *, pcm: bool = False) -> list[str]:
    # Only generated, relative ASCII names are accepted by the concat demuxer.
    codec = (["-c:v", "copy", *_AAC, "-af", "aresample=async=1:first_pts=0:min_hard_comp=0.001"]
             if pcm else ["-c", "copy"])
    return [
        *_base(exe), "-f", "concat", "-safe", "1", "-i", str(manifest),
        "-map", "0:v:0", "-map", "0:a:0?", *codec, "-movflags", "+faststart", str(dest),
    ]


class Operation:
    """One cancellable operation, including subprocesses spawned by the shared downloader."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.censored_count = 0
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen] = set()

    def check(self) -> None:
        if self.cancelled.is_set():
            raise downloader.DownloadCancelled("Обработка остановлена")

    def cancel(self) -> None:
        with self._lock:
            self.cancelled.set()
            processes = list(self._processes)
        for proc in processes:
            runtime.kill_process_tree(proc)

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes.add(proc)
            stop = self.cancelled.is_set()
        if stop:
            runtime.kill_process_tree(proc)

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes.discard(proc)

    def probe(self, path: Path) -> dict:
        self.check()
        exe = runtime.find_ffprobe()
        if not exe:
            raise RuntimeError("Не найден FFprobe.")
        cmd = [
            exe, "-v", "error", "-protocol_whitelist", "file",
            "-format_whitelist", "mov,matroska,webm,avi,mpegts,flv,asf,mpeg",
            "-show_entries", "format=format_name,duration:stream=codec_type,codec_name,width,height,pix_fmt,"
            "sample_aspect_ratio,duration:stream_disposition=attached_pic:stream_side_data=rotation",
            "-of", "json", str(path),
        ]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=runtime.clean_subprocess_env(),
                              **runtime.subprocess_hidden_kwargs()) as proc:
            self.register(proc)
            try:
                output, _ = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired as exc:
                runtime.kill_process_tree(proc)
                raise RuntimeError("Проверка видео заняла слишком много времени.") from exc
            finally:
                self.unregister(proc)
        self.check()
        if proc.returncode:
            raise ValueError("Не удалось открыть видео. Проверьте формат и целостность файла.")
        return json.loads(output)

    def encode(self, cmd: list[str], duration: float, progress: Callable[[float], None]) -> None:
        self.check()
        stall_timeout = max(1.0, float(ENCODE_STALL_TIMEOUT))
        with tempfile.TemporaryFile(dir=Path(cmd[-1]).parent) as errors, subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=errors,
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(below_normal=True)
        ) as proc:
            self.register(proc)
            lines: queue.Queue[bytes | str | None] = queue.Queue()

            def _read_stdout() -> None:
                try:
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        lines.put(raw_line)
                except (OSError, ValueError):
                    pass
                finally:
                    lines.put(None)

            reader = threading.Thread(target=_read_stdout, daemon=True, name="hc-encode-reader")
            reader.start()
            try:
                last_progress = time.monotonic()
                while True:
                    self.check()
                    try:
                        line = lines.get(timeout=0.1)
                    except queue.Empty:
                        if proc.poll() is not None and not reader.is_alive():
                            break
                        if time.monotonic() - last_progress > stall_timeout:
                            runtime.kill_process_tree(proc)
                            raise RuntimeError(
                                f"FFmpeg не отвечает дольше {stall_timeout:.0f} с — обработка остановлена."
                            )
                        continue
                    if line is None:
                        break
                    raw = line if isinstance(line, bytes) else str(line).encode("utf-8", "replace")
                    if raw.startswith(b"out_time_us="):
                        value = raw.partition(b"=")[2].strip()
                        if value.isdigit():
                            last_progress = time.monotonic()
                            progress(min(1.0, int(value) / 1e6 / duration))
                while proc.poll() is None:
                    self.check()
                    if time.monotonic() - last_progress > stall_timeout:
                        runtime.kill_process_tree(proc)
                        raise RuntimeError(
                            f"FFmpeg не отвечает дольше {stall_timeout:.0f} с — обработка остановлена."
                        )
                    time.sleep(0.05)
            finally:
                if proc.poll() is None:
                    runtime.kill_process_tree(proc)
                self.unregister(proc)
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass
            self.check()
            if proc.returncode:
                errors.seek(max(0, errors.tell() - 450))
                raise RuntimeError("Ошибка FFmpeg. " + errors.read().decode("utf-8", "replace").strip())
        dest = Path(cmd[-1])
        if not dest.is_file() or dest.stat().st_size == 0:
            raise RuntimeError("FFmpeg не создал видео.")

    def _download(self, url: str, work: Path, update: Progress, retry: bool) -> Path:
        label = "Повторная загрузка видеодорожки" if retry else "Загрузка записи"
        offset, weight = (80, 10) if retry else (0, 80)
        update(label, offset)
        dest = work / ("retry" if retry else "download")
        dest.mkdir()
        result = downloader.download_video(
            url, dest, Path(_ffmpeg()).parent, progress=lambda p: update(label, offset + weight * p),
            cancel_event=self.cancelled, register_process=self.register, unregister_process=self.unregister,
            use_cache=False, force_video_selector=retry,
        ).resolve()
        if not result.is_relative_to(dest.resolve()) or not result.is_file():
            raise ValueError("Загрузчик не вернул файл записи.")
        return result

    def prepare(self, value: str | Path, work: Path, update: Progress) -> Source:
        remote = isinstance(value, str)
        for retry in (False, True):
            self.check()
            path = self._download(value, work, update, retry) if isinstance(value, str) else value
            self.check()
            offset = (90 if retry else 80) if remote else 0
            update("Проверка видео", offset)
            stamp = fingerprint(path)
            data = self.probe(path)
            streams = data.get("streams", [])
            video = next((s for s in streams if s["codec_type"] == "video"
                          and not s.get("disposition", {}).get("attached_pic")), None)
            if video or not remote:
                break
            # A VOD can return an audio-only rendition even with a video format selected.
        if not video:
            raise ValueError("В файле нет видеодорожки.")
        duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0)
        w, h = video["width"], video["height"]
        if not math.isfinite(duration) or duration <= 0 or not w or not h:
            raise ValueError("Нужна готовая запись с известной длительностью.")
        audio = next((s for s in streams if s["codec_type"] == "audio"), None)
        h264 = video.get("codec_name") == "h264" and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
        aac = not audio or audio.get("codec_name") == "aac"
        container = data.get("format", {}).get("format_name", "").split(",")
        mp4 = h264 and aac and "mp4" in container and path.suffix.lower() in {".mp4", ".m4v", ".mov"}
        webm = (path.suffix.lower() == ".webm" and "webm" in container
                and video.get("codec_name") in {"vp8", "vp9"}
                and (not audio or audio.get("codec_name") in {"opus", "vorbis"}))
        rotation = sum(item.get("rotation", 0) for item in video.get("side_data_list", []))
        sar = video.get("sample_aspect_ratio") or "1:1"
        aspect = (Fraction(sar.replace(":", "/")) if sar not in ("N/A", "0:1") else 1) * Fraction(w, h)
        video_copy_ok = h264 and aspect == Fraction(16, 9) and rotation % 180 == 0
        copy_ok = video_copy_ok and aac
        playback = path
        if not mp4 and not webm:
            # WebView2 cannot play every input codec. Keep the original for both export modes.
            playback = work / "player.mp4"
            cmd = [*_base(_ffmpeg()), "-protocol_whitelist", "file", "-i", str(path),
                   "-map", "0:V:0", "-map", "0:a:0?"]
            if h264:
                cmd += ["-c:v", "copy"]
            else:
                cmd += ["-vf", "scale=-2:trunc(min(720\\,ih)/2)*2", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "23", "-pix_fmt", "yuv420p"]
            cmd += ["-c:a", "copy" if aac else "aac"]
            self.encode([*cmd, "-movflags", "+faststart", str(playback)], duration,
                        lambda p: update("Подготовка видео для плеера", offset + p * (99 - offset)))
        source = Source(path, playback, duration, w, h, copy_ok, stamp, audio is not None, video_copy_ok)
        source.check_file()
        return source

    def _analyze(self, source: Source, segments: list[Segment], work: Path,
                 update: Progress) -> list[list[tuple[float, float]]]:
        total = sum(s.duration for s in segments)
        elapsed = 0.0
        matches = {}
        wav = work / "speech.wav"
        session = horizontal_speech.SpeechSession(self.cancelled)
        try:
            for index, segment in enumerate(segments, 1):
                self.check()
                key = segment.start, segment.end
                if key not in matches:
                    stage = f"Поиск мата в отрезке {index}/{len(segments)}"

                    def progress(fraction, label=stage, start=elapsed, length=segment.duration):
                        update(label, (start + length * fraction) / total)

                    progress(0)
                    cmd = speech_command(_ffmpeg(), source.original, segment, wav)
                    try:
                        self.encode(cmd, segment.duration, lambda p: progress(p * 0.08))
                        self.check()
                        matches[key] = session.analyze(
                            wav, segment.duration, lambda p: progress(0.08 + p * 0.92)
                        )
                    finally:
                        wav.unlink(missing_ok=True)
                elapsed += segment.duration
        finally:
            session.close()
        self.check()
        return [matches[s.start, s.end] for s in segments]

    def export(self, source: Source, segments: list[Segment], work: Path, *,
               merge: bool, copy: bool, update: Progress, censor_profanity: bool = False,
               censor_mode: str = "beep", banner: BannerSpec | None = None) -> list[str]:
        exe = _ffmpeg()
        source.check_file()
        total = sum(s.duration for s in segments)
        self.check()
        if censor_mode not in ("beep", "mute"):
            raise ValueError("Неизвестный режим цензуры.")
        if banner is not None:
            copy = False
        banner_duration = 0.0
        banner_has_audio = False
        if banner is not None:
            ffprobe = runtime.find_ffprobe()
            if not ffprobe:
                raise RuntimeError("Не найден FFprobe.")
            banner_duration, banner_has_audio = resolve_banner_runtime(banner, ffprobe)
        # FFmpeg's out_time_us may go backwards as different streams flush.
        # Whisper also restarts progress when falling back to another backend.
        highest = 0.0

        def emit(stage: str, percent: float) -> None:
            nonlocal highest
            highest = min(99.0, max(highest, percent))
            update(stage, highest)

        censor = censor_profanity and source.has_audio
        offset = 60 if censor else 0
        ranges = self._analyze(source, segments, work, lambda stage, p: emit(stage, offset * p)) if censor else None
        self.censored_count = sum(map(len, ranges)) if ranges else 0
        # A banner pass re-encodes the entire output. Reserve its share of
        # progress instead of reporting 99% throughout all remaining clips.
        cut_end = (offset + 94) / 2 if merge and banner else (94 if merge else 99)
        weight = cut_end - offset
        intermediate = censor and merge
        suffix = ".mov" if intermediate else ".mp4"
        final_banner = banner if merge else None
        done = 0.0
        files = []
        output = work / "output"
        output.mkdir(exist_ok=True)

        def apply_banner(src: Path, dest: Path, base_duration: float, progress: Callable[[float], None]) -> None:
            assert banner is not None
            cmd = banner_command(
                exe, src, dest, banner, base_duration,
                has_audio=source.has_audio, banner_duration=banner_duration,
                banner_has_audio=banner_has_audio,
            )
            out_duration = base_duration + (banner_duration if banner.mode == "midroll_pause" else 0.0)
            self.encode(cmd, out_duration, progress)

        for index, segment in enumerate(segments, 1):
            self.check()
            title = paths.sanitize_windows_name(segment.title, max_len=64)
            name = f"part_{index:03d}{suffix}" if merge else f"{index:03d} - {title}.mp4"
            dest = (work if merge else output) / name
            stage = f"Рендер отрезка {index}/{len(segments)}"
            emit(stage, offset + weight * done / total)
            banner_part = banner is not None and not merge
            render_dest = (work / f"cut_{index:03d}.mp4") if banner_part else dest
            cmd = cut_command(
                exe, source.original, segment, render_dest, copy=copy, intermediate=intermediate,
                censor_intervals=ranges[index - 1] if ranges else None, censor_mode=censor_mode,
            )

            def report(fraction, label=stage, start=done, length=segment.duration):
                emit(label, offset + weight * (start + length * fraction) / total)

            def cut_progress(fraction, two_passes=banner_part):
                report(fraction / 2 if two_passes else fraction)

            try:
                self.encode(cmd, segment.duration, cut_progress)
            except RuntimeError as exc:
                # Older installed FFmpeg builds predate the -/option file syntax.
                if "-/filter_complex" not in cmd or "Unrecognized option '/filter_complex'" not in str(exc):
                    raise
                cmd[cmd.index("-/filter_complex")] = "-filter_complex_script"
                self.encode(cmd, segment.duration, cut_progress)
            finally:
                render_dest.with_suffix(".filter").unlink(missing_ok=True)
            # FFmpeg may return zero with an empty MP4 header or only audio for a tiny range.
            tracks = {s.get("codec_type") for s in self.probe(render_dest).get("streams", [])}
            if censor and "audio" not in tracks:
                raise ValueError(f"{stage}: отсутствует обработанная аудиодорожка.")
            if "video" not in tracks:
                raise ValueError(f"{stage}: нет видеокадров. Увеличьте длительность отрезка.")
            if banner_part:
                apply_banner(render_dest, dest, segment.duration, lambda p, i=index: report(
                    (1 + p) / 2, label=f"Наложение баннера {i}/{len(segments)}"
                ))
                tracks = {s.get("codec_type") for s in self.probe(dest).get("streams", [])}
                if "video" not in tracks:
                    raise ValueError(f"{stage}: баннер не создал видеодорожку.")
            files.append(name)
            done += segment.duration
        if merge:
            self.check()
            manifest = work / "parts.txt"
            manifest.write_text("".join(f"file '{name}'\n" for name in files), encoding="ascii")
            final_name = "Монтаж 16-9.mp4"
            final_dest = output / final_name
            movies = work / "merged_base.mp4" if final_banner is not None else final_dest
            emit("Склейка отрезков", cut_end)
            self.encode(concat_command(exe, manifest, movies, pcm=intermediate), total,
                        lambda p: emit("Склейка отрезков", cut_end + 5 * p))
            if final_banner is not None:
                self.check()
                apply_banner(movies, final_dest, total, lambda p: emit(
                    "Наложение баннера", cut_end + 5 + (94 - cut_end) * p
                ))
            files = [final_name]
            tracks = {s.get("codec_type") for s in self.probe(final_dest).get("streams", [])}
            if "video" not in tracks or (source.has_audio and "audio" not in tracks):
                raise ValueError("Склейка не создала все необходимые дорожки.")
        source.check_file()
        return files
