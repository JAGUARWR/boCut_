"""Independent 16:9 cutter. Only the server chooses output and working directories."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from core import downloader, horizontal_speech, paths, processor, runtime

MAX_SEGMENTS = 200
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".mts", ".m2ts", ".flv", ".wmv"}
Progress = Callable[[str, float], None]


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
    host = parts.hostname.lower()
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = parts.query
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        video_id = parse_qs(query).get("v", [""])[0].strip()
        if video_id:
            path, query = "/watch", f"v={video_id}"
        else:
            query = ""
    elif host in {"youtu.be", "www.youtu.be"} or host in {"twitch.tv", "www.twitch.tv", "m.twitch.tv", "kick.com", "www.kick.com"} or host.endswith(".kick.com"):
        query = ""
    else:
        kept = [
            (key, val) for key, val in parse_qs(query, keep_blank_values=True).items()
            if not key.lower().startswith("utm_") and key.lower() not in _URL_TRACKING_PARAMS
        ]
        kept.sort(key=lambda item: item[0])
        query = "&".join(f"{key}={val}" for key, vals in kept for val in vals)
    return f"https://{host}{path}" + (f"?{query}" if query else "")


def validate_source(value: str) -> str | Path:
    raw = value.strip()
    if not raw or any(ord(c) < 32 for c in raw):
        raise ValueError("Выберите видеофайл или вставьте ссылку на запись.")
    if raw.lower().startswith(("http:", "https:")):
        url = urlsplit(raw)
        host = url.hostname or ""
        if url.username is not None or url.port is not None or "\\" in raw:
            raise ValueError("Некорректная ссылка на видео.")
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
        with tempfile.TemporaryFile() as errors, subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=errors, **runtime.subprocess_hidden_kwargs(below_normal=True)
        ) as proc:
            self.register(proc)
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    if line.startswith(b"out_time_us="):
                        value = line.partition(b"=")[2].strip()
                        if value.isdigit():
                            progress(min(1.0, int(value) / 1e6 / duration))
                proc.wait()
            finally:
                if proc.poll() is None:
                    runtime.kill_process_tree(proc)
                self.unregister(proc)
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
                    self.encode(cmd, segment.duration, lambda p: progress(p * 0.08))
                    self.check()
                    matches[key] = session.analyze(wav, segment.duration, lambda p: progress(0.08 + p * 0.92))
                    wav.unlink()
                elapsed += segment.duration
        finally:
            session.close()
        self.check()
        return [matches[s.start, s.end] for s in segments]

    def export(self, source: Source, segments: list[Segment], work: Path, *,
               merge: bool, copy: bool, update: Progress, censor_profanity: bool = False,
               censor_mode: str = "beep") -> list[str]:
        exe = _ffmpeg()
        source.check_file()
        total = sum(s.duration for s in segments)
        self.check()
        if censor_mode not in ("beep", "mute"):
            raise ValueError("Неизвестный режим цензуры.")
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
        weight = (94 if merge else 99) - offset
        intermediate = censor and merge
        suffix = ".mov" if intermediate else ".mp4"
        done = 0.0
        files = []
        output = work / "output"
        output.mkdir()
        for index, segment in enumerate(segments, 1):
            self.check()
            title = paths.sanitize_windows_name(segment.title, max_len=64)
            name = f"part_{index:03d}{suffix}" if merge else f"{index:03d} - {title}.mp4"
            dest = (work if merge else output) / name
            stage = f"Рендер отрезка {index}/{len(segments)}"
            emit(stage, offset + weight * done / total)
            cmd = cut_command(
                exe, source.original, segment, dest, copy=copy, intermediate=intermediate,
                censor_intervals=ranges[index - 1] if ranges else None, censor_mode=censor_mode,
            )

            def report(fraction, label=stage, start=done, length=segment.duration):
                emit(label, offset + weight * (start + length * fraction) / total)

            try:
                self.encode(cmd, segment.duration, report)
            except RuntimeError as exc:
                # Older installed FFmpeg builds predate the -/option file syntax.
                if "-/filter_complex" not in cmd or "Unrecognized option '/filter_complex'" not in str(exc):
                    raise
                cmd[cmd.index("-/filter_complex")] = "-filter_complex_script"
                self.encode(cmd, segment.duration, report)
            finally:
                dest.with_suffix(".filter").unlink(missing_ok=True)
            # FFmpeg may return zero with an empty MP4 header or only audio for a tiny range.
            tracks = {s.get("codec_type") for s in self.probe(dest).get("streams", [])}
            if censor and "audio" not in tracks:
                raise ValueError(f"{stage}: отсутствует обработанная аудиодорожка.")
            if "video" not in tracks:
                raise ValueError(f"{stage}: нет видеокадров. Увеличьте длительность отрезка.")
            files.append(name)
            done += segment.duration
        if merge:
            self.check()
            manifest = work / "parts.txt"
            manifest.write_text("".join(f"file '{name}'\n" for name in files), encoding="ascii")
            files = ["Монтаж 16-9.mp4"]
            emit("Склейка отрезков", 94)
            movie = output / files[0]
            self.encode(concat_command(exe, manifest, movie, pcm=intermediate), total,
                        lambda p: emit("Склейка отрезков", 94 + 5 * p))
            tracks = {s.get("codec_type") for s in self.probe(movie).get("streams", [])}
            if "video" not in tracks or (source.has_audio and "audio" not in tracks):
                raise ValueError("Склейка не создала все необходимые дорожки.")
        source.check_file()
        return files
