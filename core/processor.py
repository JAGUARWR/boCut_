"""Генерация и запуск команд FFmpeg: нарезка, кроп 9:16, баннеры, chromakey.

Весь рендер идёт через subprocess с чтением прогресса из '-progress pipe:1'.
Клипы рендерятся параллельно (2 потока) и появляются по одному через callback
on_clip_done; ошибка одного клипа не валит остальные. Отмена завершает все
активные процессы FFmpeg (terminate), а не просто бросает поток.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from concurrent.futures import CancelledError as FutureCancelledError
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from core import (
    banner_timing,
    banner_utils,
    hyperframes_sfx,
    paths,
    reframe,
    retention_bg,
    runtime,
    uniquifier,
)
from core.clip_edits import ClipEdits, Placement, text_ass
from core.fs_utils import safe_replace_file, safe_unlink
from core.runtime import CancelledError
from core.splitter import Segment, format_ts
from utils.system_check import run_hidden

WIDTH, HEIGHT = 1080, 1920
MAX_MUSIC_CLIP_DURATION = 59.0
MUSIC_FADE_OUT_SEC = 1.5
_logger = logging.getLogger("core.processor")
_OVERLAY_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
# Единый FPS для всех веток filter_complex: рассинхрон FPS/PTS между
# основной картинкой, вебкой и залипалкой даёт замирание в конце клипа.
_RENDER_FPS = 30
_VIDEO_NORM = f"fps={_RENDER_FPS},setpts=PTS-STARTPTS,setsar=1"

# FFmpeg progress пишет служебные строки в тот же поток, что и ошибки.
_FFMPEG_PROGRESS_PREFIXES = (
    "frame=", "fps=", "stream_", "bitrate=", "total_size=",
    "out_time_us=", "out_time_ms=", "out_time=", "time=",
    "dup_frames=", "drop_frames=", "speed=", "progress=",
)
_FFMPEG_TIME_KEYS = ("out_time_us=", "out_time_ms=", "out_time=", "time=")
_FFMPEG_NOISE_MARKERS = (
    "stream #", "metadata:", "side data:", "cpb properties:",
    "input #", "output #", "duration:", "encoder :", "handler_name",
    "vendor_id", "major_brand", "minor_version", "compatible_brands",
    "creation_time", "configuration:", "press [q]", "libavutil",
    "libavcodec", "libavformat", "libswscale", "built with",
    "ffmpeg version", "stream mapping:", "last message repeated",
)
def ffmpeg_watchdog_reason(
    now: float,
    *,
    last_beat: float,
    started: float,
    got_first_frame: bool,
    first_frame_limit: float,
    no_progress_limit: float,
) -> str | None:
    """Причина остановки watchdog или None.

    Пока frame=/time= обновляется (даже на 0.2x), аргумент last_beat свежий,
    и медленный CPU-рендер не считается зависшим.
    """
    if not got_first_frame and (now - started > first_frame_limit):
        return f"нет первого кадра за {first_frame_limit:.0f} с"
    if now - last_beat > no_progress_limit:
        return f"нет прогресса больше {no_progress_limit:.0f} с"
    return None


def ffmpeg_progress_beat(line: str) -> bool:
    """True, если строка прогресса FFmpeg означает реальное движение рендера."""
    text = (line or "").strip()
    low = text.lower()
    if low.startswith("frame="):
        value = text.split("=", 1)[1].strip()
        return value.isdigit() and int(value) > 0
    for key in _FFMPEG_TIME_KEYS:
        if not low.startswith(key):
            continue
        value = text.split("=", 1)[1].strip()
        if not value or value.upper() in ("N/A", "NAN"):
            return False
        try:
            if ":" in value:
                hh, mm, ss = value.split(":")
                return float(hh) * 3600 + float(mm) * 60 + float(ss) > 0
            return int(float(value)) > 0
        except (TypeError, ValueError):
            return False
    return False


def extract_ffmpeg_error(
    stderr_text: str,
    *,
    returncode: int | None = None,
    stalled_reason: str | None = None,
    cancelled: bool = False,
    max_lines: int = 5,
) -> str:
    """Собирает понятную причину падения FFmpeg, отбрасывая прогресс и метаданные.

    Берёт последние осмысленные строки stderr целиком (обычно 3-5: конкретная
    причина вроде «Stream specifier ':a' ... matches no streams» плюс итоговая
    строка FFmpeg), чтобы не терять диагностику pad'ов и потоков.
    """
    clean: list[str] = []
    for raw in (stderr_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(_FFMPEG_PROGRESS_PREFIXES):
            continue
        if any(marker in low for marker in _FFMPEG_NOISE_MARKERS):
            continue
        if re.match(r"^(encoder|handler_name)\s*:", low):
            continue
        clean.append(line)
    chosen = clean[-max(1, int(max_lines)):]
    parts: list[str] = []
    if cancelled:
        parts.append("Рендер отменён пользователем")
    if stalled_reason:
        parts.append(f"Рендер остановлен: {stalled_reason}")
    if returncode is not None:
        parts.append(f"FFmpeg завершился с кодом {returncode}")
    if chosen:
        parts.append("\n".join(chosen))
    if not parts:
        parts.append("FFmpeg завершился с ошибкой без диагностического вывода")
    return "\n".join(parts)


@dataclass
class BannerSettings:
    path: str
    position: str = "top"      # top | center | bottom
    offset_y: int = 320        # отступ по Y: верхняя размытая зона blur, ниже шапки соцсетей
    scale_pct: int = 60        # ширина баннера в % от ширины кадра
    key_mode: str = "off"      # off | none | green | black | black_screen
    key_similarity: float = 0.22
    key_blend: float = 0.08
    pause_video: bool = False
    pause_at_sec: float | None = None
    key_color: str | None = None


@dataclass
class SplitSettings:
    """Сплит «Вебка + Экран»: регион вебки в долях 0..1 от исходника.

    Доли (а не пиксели) хранятся в пресетах, чтобы регион работал
    на любом разрешении стрима: 720p / 1080p / 1440p.
    """
    region: tuple[float, float, float, float] = (0.69, 0.66, 0.30, 0.33)  # x, y, w, h
    cam_top: bool = True       # вебка сверху / экран снизу
    cam_pct: int = 35          # доля вебки по высоте кадра, 25-50
    separator: bool = False    # линия-разделитель на стыке зон
    sep_color: str = "white"
    # True = область реально выбрана/найдена. Дефолтный region (правый нижний
    # угол) нельзя использовать как кроп: иначе верхняя зона уезжает в HUD.
    region_locked: bool = True


def split_heights(cam_pct: int) -> tuple[int, int]:
    """Высоты зон вебки и экрана: чётные, в сумме ровно 1920."""
    h_cam = round(HEIGHT * cam_pct / 100 / 2) * 2
    h_cam = max(2, min(HEIGHT - 2, h_cam))
    return h_cam, HEIGHT - h_cam


def webcam_crop_rect(
    region: tuple[float, float, float, float] | list[float],
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    """Переводит нормализованный region в пиксельный crop=W:H:X:Y.

    W/H всегда чётные, центр выделенной области сохраняется (с точностью
    до округления пикселя). Нормализованные координаты не зависят от SAR/DAR,
    поэтому для кадра после поворота достаточно передать его реальные WxH.
    """
    if width < 2 or height < 2:
        raise ValueError("Некорректный размер кадра")
    try:
        x, y, w, h = (float(v) for v in region[:4])
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError("Некорректная область вебки") from exc
    x = max(0.0, min(1.0, x))
    y = max(0.0, min(1.0, y))
    w = max(0.0, min(1.0 - x, w))
    h = max(0.0, min(1.0 - y, h))
    if w <= 0 or h <= 0:
        raise ValueError("Пустая область вебки")

    crop_w = max(2, min(width, int(round(width * w))))
    crop_h = max(2, min(height, int(round(height * h))))
    crop_w -= crop_w % 2
    crop_h -= crop_h % 2
    crop_w = max(2, crop_w)
    crop_h = max(2, crop_h)

    center_x = width * (x + w / 2)
    center_y = height * (y + h / 2)
    crop_x = int(round(center_x - crop_w / 2))
    crop_y = int(round(center_y - crop_h / 2))
    crop_x = max(0, min(width - crop_w, crop_x))
    crop_y = max(0, min(height - crop_h, crop_y))
    return crop_w, crop_h, crop_x, crop_y


def normalize_screen_region(
    value: Any,
) -> tuple[float, float, float, float] | None:
    """Нормализует screen_region [x, y, w, h] в 0..1 с клампингом к кадру.

    None/пустое/некорректное значение = авто-центр (полная совместимость).
    Координаты приводятся к границам исходного кадра: x/y в [0,1], ширина и
    высота не выходят за правую/нижнюю кромку, минимальный размер 2%.
    """
    if value is None or isinstance(value, (str, bytes, dict, bool)):
        return None
    try:
        items = list(value)
    except TypeError:
        return None
    if len(items) < 4:
        return None
    try:
        x, y, w, h = (float(items[i]) for i in range(4))
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        return None
    x = max(0.0, min(1.0, x))
    y = max(0.0, min(1.0, y))
    w = max(0.0, min(1.0 - x, w))
    h = max(0.0, min(1.0 - y, h))
    if w < 0.02 or h < 0.02:
        return None
    return (round(x, 5), round(y, 5), round(w, 5), round(h, 5))


def has_audio_stream(
    ffprobe: str,
    path: str | Path,
    audio_stream_index: int | None = None,
) -> bool:
    """Проверяет наличие аудиодорожки (или конкретного индекса) через ffprobe.

    При любой неопределённости (нет локального файла, ошибка ffprobe) возвращает
    True, чтобы не менять поведение для удалённых/недоступных источников.
    """
    try:
        p = Path(str(path))
        if not p.is_file():
            return True
        selector = f"a:{int(audio_stream_index)}" if audio_stream_index is not None else "a"
        proc = run_hidden(
            [
                ffprobe, "-v", "error", "-select_streams", selector,
                "-show_entries", "stream=index", "-of", "csv=p=0", str(p),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15.0,
        )
        if proc.returncode != 0:
            return True
        return bool((proc.stdout or "").strip())
    except Exception:
        return True


def probe_video_frame_size(ffprobe: str, path: str | Path) -> tuple[int, int] | None:
    """Реальные размеры кадра после автоповорота FFmpeg (WxH)."""
    try:
        proc = run_hidden(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries",
                "stream=width,height:stream_tags=rotate:stream_side_data=rotation",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        data = json.loads(proc.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        if width <= 0 or height <= 0:
            return None
        rotation = (stream.get("tags") or {}).get("rotate")
        if rotation is None:
            side = (stream.get("side_data_list") or [{}])[0]
            rotation = side.get("rotation")
        try:
            rotation_deg = int(float(rotation or 0))
        except (TypeError, ValueError):
            rotation_deg = 0
        if abs(rotation_deg) % 180 == 90:
            width, height = height, width
        return width, height
    except Exception:
        return None


def _region_crop_chain(
    vsrc: str,
    region: tuple[float, float, float, float] | list[float],
    source_size: tuple[int, int] | None,
) -> str:
    """crop выбранной вебки: точные пиксели при известном размере кадра."""
    if source_size and source_size[0] > 1 and source_size[1] > 1:
        cw, ch, cx, cy = webcam_crop_rect(region, int(source_size[0]), int(source_size[1]))
        return f"{vsrc}crop={cw}:{ch}:{cx}:{cy},"
    cx, cy, cw, ch = region
    return f"{vsrc}crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},"


def _map_region_through_pre_crop(
    region: tuple[float, float, float, float] | list[float],
    source_size: tuple[int, int] | None,
    pre_crop: str | None,
) -> tuple[tuple[float, float, float, float], tuple[int, int] | None]:
    """Пересчитывает region, если перед split уже вырезан letterbox."""
    if not source_size or not pre_crop:
        return tuple(region), source_size  # type: ignore[return-value]
    match = re.search(r"crop=(\d+):(\d+):(\d+):(\d+)", pre_crop)
    if not match:
        return tuple(region), source_size  # type: ignore[return-value]
    crop_w, crop_h, crop_x, crop_y = (int(v) for v in match.groups())
    width, height = source_size
    if crop_w <= 1 or crop_h <= 1 or crop_w > width or crop_h > height:
        return tuple(region), source_size  # type: ignore[return-value]
    x, y, w, h = (float(v) for v in region[:4])
    left = max(0.0, min(float(crop_w), width * x - crop_x))
    top = max(0.0, min(float(crop_h), height * y - crop_y))
    right = max(left, min(float(crop_w), width * (x + w) - crop_x))
    bottom = max(top, min(float(crop_h), height * (y + h) - crop_y))
    if right <= left or bottom <= top:
        return tuple(region), source_size  # type: ignore[return-value]
    return (
        left / crop_w,
        top / crop_h,
        (right - left) / crop_w,
        (bottom - top) / crop_h,
    ), (crop_w, crop_h)


def preflight_hardware_encoder(
    ffmpeg: str,
    encoder: str,
    ffmpeg_preset: str | None = None,
) -> bool:
    """Быстрый 10-кадровый pre-flight тест аппаратного энкодера перед пакетным рендером."""
    if not encoder or encoder == "libx264":
        return True
    cmd = [
        ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=0.4",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-frames:v", "10",
        "-pix_fmt", "yuv420p",
        "-c:v", encoder,
    ]
    if encoder == "h264_nvenc":
        cmd += ["-preset", ffmpeg_preset or "p4"]
    elif encoder == "h264_amf":
        cmd += ["-quality", ffmpeg_preset or "balanced"]
    cmd += ["-f", "null", "-"]
    try:
        proc = run_hidden(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12.0)
        return proc.returncode == 0
    except Exception:
        return False


def has_video_stream(
    ffprobe: str,
    path: str | Path,
    *,
    cancel_event=None,
) -> bool:
    """Проверяет через ffprobe, содержит ли файл реальный видеопоток."""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Отмена проверки видеопотока")
    p = Path(path)
    if not p.is_file():
        return False
    audio_only_exts = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".opus", ".flac"}
    try:
        proc = run_hidden(
            [
                ffprobe, "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
                str(p),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
        )
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отмена проверки видеопотока")
        if proc.returncode == 0:
            return "video" in (proc.stdout or "").lower()
    except CancelledError:
        raise
    except OSError:
        # В юнит-тестах с фиктивным бинарником "ffprobe" опираемся на расширение
        return p.suffix.lower() not in audio_only_exts
    except Exception:
        pass
    return p.suffix.lower() not in audio_only_exts


def _probe_banner_codec(path: str, ffprobe: str | None = None) -> str:
    binary = ffprobe or shutil.which("ffprobe") or "ffprobe"
    try:
        proc = run_hidden(
            [binary, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return (proc.stdout or "").strip().lower()
    except Exception:
        return ""


def probe_banner_media(ffprobe: str, path: str) -> tuple[float, bool]:
    """(длительность баннера, есть ли аудиодорожка) через ffprobe."""
    try:
        proc = run_hidden(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        duration = float((proc.stdout or "0").strip() or 0)
    except Exception:
        duration = 0.0
    try:
        proc = run_hidden(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        has_audio = (proc.stdout or "").strip() == "audio"
    except Exception:
        has_audio = False
    return duration, has_audio


def build_duck_filter(start: float, end: float, duck: float, ramp: float = 0.15) -> str:
    """Приглушение основного звука на [start, end] с рампами ramp по краям.

    Запятые внутри выражения экранированы (\\,) - иначе filtergraph разрежет
    опцию volume на части. eval=frame пересчитывает громкость покадрово.
    """
    s, e, d = f"{start:.3f}", f"{end:.3f}", f"{duck:.3f}"
    expr = (
        f"if(between(t\\,{s}\\,{e})\\,"
        f"{d}+(1-{d})*max(1-min(1\\,(t-{s})/{ramp})\\,"
        f"min(1\\,(t-{e}+{ramp})/{ramp}))\\,1)"
    )
    return f"volume=volume={expr}:eval=frame"


_STATIC_BANNER_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})
_BANNER_VIDEO_EXTS = frozenset({".webm", ".mp4", ".mov", ".mkv", ".avi"})


def _banner_input_args(path: str, ffprobe: str | None = None, loop: bool = True) -> list[str]:
    ext = Path(path).suffix.lower()
    if ext == ".gif":
        # GIF зацикливается средствами демультиплексора только для постоянного показа.
        return (["-ignore_loop", "0"] if loop else []) + ["-i", path]
    if ext in _BANNER_VIDEO_EXTS:
        args = ["-stream_loop", "-1"] if loop else []  # timed-вставка не зацикливается
        # Альфа VP8/VP9 живёт только в родном декодере: без -c:v libvpx*
        # прозрачность теряется и вокруг баннера встаёт чёрный квадрат.
        codec = _probe_banner_codec(path, ffprobe)
        if codec == "vp9":
            args += ["-c:v", "libvpx-vp9"]
        elif codec == "vp8":
            args += ["-c:v", "libvpx"]
        return args + ["-i", path]
    if ext in _STATIC_BANNER_IMAGE_EXTS or not ext:
        # Одиночный кадр PNG/JPG/WebP при timed/pause-вставке давал бы 1 кадр
        # (fps=30/trim/overlay видели лишь первый кадр). Зацикливаем картинку:
        # длительность ограничивают trim/enable и итоговый -t.
        return ["-loop", "1", "-framerate", str(_RENDER_FPS), "-i", path]
    return ["-i", path]  # прочие статичные изображения


def _alpha_overlay_input_args(path: Path | str, ffprobe: str | None = None) -> list[str]:
    """Вход прозрачного WebM/видео-оверлея: родной libvpx-декодер сохраняет альфу."""
    ext = Path(path).suffix.lower()
    args: list[str] = []
    if ext in _BANNER_VIDEO_EXTS:
        codec = _probe_banner_codec(str(path), ffprobe)
        if codec == "vp9":
            args += ["-c:v", "libvpx-vp9"]
        elif codec == "vp8":
            args += ["-c:v", "libvpx"]
    return args + ["-i", str(path)]


def _escape_filter_path(path) -> str:
    """Путь к файлу внутри filter_complex: прямые слэши, двоеточие экранируется.

    Двойной обратный слэш перед ':' обязателен: первый уровень разбора
    (filtergraph) съедает один слэш, второй (опции ass-фильтра) - второй,
    иначе двоеточие диска C: воспринимается как разделитель опций.
    """
    return str(path).replace("\\", "/").replace(":", "\\\\:").replace("'", "\\\\'")


def resolve_crop_mode(crop_mode: str, crop_path: dict | None) -> tuple[str, dict | None]:
    """auto без лиц - размытый фон; auto с редкими лицами (<18%) - центральный кроп."""
    if crop_mode != "auto":
        return crop_mode, None
    if crop_path is None:
        return "blur", None
    if crop_path.get("coverage", 1.0) < 0.18:
        return "center", None
    return "auto", crop_path


_CROPDETECT_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def parse_cropdetect_output(stderr_text: str, src_w: int = 0, src_h: int = 0) -> str | None:
    """Агрегирует выхлоп ffmpeg cropdetect в безопасный фильтр crop=W:H:X:Y (или None)."""
    matches = [tuple(int(v) for v in m) for m in _CROPDETECT_RE.findall(stderr_text or "")]
    if not matches:
        return None
    x1 = min(x for _w, _h, x, _y in matches)
    y1 = min(y for _w, _h, _x, y in matches)
    x2 = max(x + w for w, _h, x, _y in matches)
    y2 = max(y + h for _w, h, _x, y in matches)
    x1 = (max(0, x1) // 2) * 2
    y1 = (max(0, y1) // 2) * 2
    if src_w > 0:
        x2 = min(src_w, x2)
    if src_h > 0:
        y2 = min(src_h, y2)
    w = ((x2 - x1) // 2) * 2
    h = ((y2 - y1) // 2) * 2
    if w < 160 or h < 120:
        return None
    if src_w > 0 and src_h > 0:
        if h >= src_h * 0.96 and w >= src_w * 0.96:
            return None
    elif x1 < 4 and y1 < 4:
        return None
    return f"crop={w}:{h}:{x1}:{y1}"


def detect_letterbox_crop(
    ffmpeg: str,
    ffprobe: str,
    input_path,
    duration: float | None = None,
    log: Callable[[str], None] | None = None,
) -> str | None:
    """Определяет чёрные letterbox-поля в фильмах по нескольким точкам."""
    src_w, src_h = 0, 0
    try:
        pr = run_hidden(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
                str(input_path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        raw_dim = (pr.stdout or "").strip().splitlines()[0]
        if "x" in raw_dim:
            a, b = raw_dim.split("x", 1)
            src_w, src_h = int(a), int(b)
    except Exception:
        pass

    dur = float(duration or 0.0)
    if dur <= 0:
        try:
            from core.splitter import probe_duration

            dur = probe_duration(ffprobe, input_path)
        except Exception:
            dur = 60.0

    fractions = (0.20, 0.50, 0.80) if dur >= 30.0 else (0.35,)
    stderr_chunks: list[str] = []
    for frac in fractions:
        ts = max(0.0, dur * frac)
        try:
            proc = run_hidden(
                [
                    ffmpeg, "-hide_banner",
                    "-ss", f"{ts:.2f}", "-t", "2.0",
                    "-i", str(input_path),
                    "-vf", "cropdetect=24:2:0",
                    "-an", "-f", "null", "-",
                ],
                capture_output=True, text=True, errors="replace", timeout=30,
            )
            if proc.stderr:
                stderr_chunks.append(proc.stderr)
        except Exception:
            continue

    crop_expr = parse_cropdetect_output("\n".join(stderr_chunks), src_w=src_w, src_h=src_h)
    if log and crop_expr:
        log(f"Автообрезка чёрных полос: {crop_expr} (было {src_w}x{src_h})")
    return crop_expr


def full_retention_heights(retention_height_pct: int = 50) -> tuple[int, int]:
    """Чётные высоты (top_h, bot_h) для режима «Фулл + Залипалка» (1080x1920)."""
    pct = max(35, min(65, int(retention_height_pct)))
    bot_h = int(HEIGHT * pct / 100) // 2 * 2
    top_h = HEIGHT - bot_h
    return top_h, bot_h


_ASCII_CACHE_LOCK = threading.Lock()
_WEBCAM_BLUR_FG_HEIGHT = 1200
_SAFE_ZONE_GAP = 16


def _atomic_copy_file(src: Path, dst: Path) -> bool:
    """Копирует файл в кэш через уникальный temp и атомарный replace."""
    if not src.is_file():
        return False
    try:
        if dst.is_file() and dst.stat().st_size == src.stat().st_size:
            return True
    except OSError:
        pass
    tmp = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        return True
    except OSError:
        safe_unlink(tmp)
        return False


def _estimate_text_block_height(font_size: int | float | None, lines: int = 2) -> int:
    try:
        size = max(12, int(round(float(font_size or 72))))
    except (TypeError, ValueError):
        size = 72
    return int(round(size * 1.25 * max(1, int(lines))))


def retention_is_configured(
    retention_enabled: bool,
    preset: str | None,
    videos: list[str] | tuple[str, ...] | None,
    video: str | None,
) -> bool:
    if not retention_enabled:
        return False
    if str(preset or "").strip():
        return True
    if any(str(v or "").strip() for v in (videos or [])):
        return True
    raw_video = str(video or "").strip()
    return bool(raw_video and raw_video != "random")


def webcam_layout_zones(
    crop_mode: str | None,
    split: SplitSettings | None = None,
    *,
    retention_video: bool = False,
) -> dict[str, object]:
    """Возвращает геометрию вебки и безопасные зоны текста в шкале 1080x1920.

    webcam_blur (и webcam_retention без валидной залипалки) вставляет
    foreground 1080x1200 по центру кадра: y 360..1560. Для webcam_retention
    с залипалкой зона вебки sits сверху: 0..h_cam, а залипалка снизу.
    """
    mode = str(crop_mode or "")
    has_retention = bool(retention_video)
    webcam: tuple[int, int] | None = None
    if mode == "webcam_retention" and has_retention:
        if split is not None and split.region_locked:
            h_cam, _h_bot = split_heights(split.cam_pct)
            webcam = (0, h_cam)
    elif mode == "webcam_blur" or (mode == "webcam_retention" and not has_retention):
        if split is not None and split.region_locked:
            top = (HEIGHT - _WEBCAM_BLUR_FG_HEIGHT) // 2
            webcam = (top, top + _WEBCAM_BLUR_FG_HEIGHT)
    if webcam is None:
        return {
            "webcam": None,
            "subtitle_zone": (0, HEIGHT),
            "hook_zones": ((0, HEIGHT),),
        }
    top, bottom = webcam
    if top <= 0:
        zones = ((bottom, HEIGHT),)
    else:
        zones = ((0, top), (bottom, HEIGHT))
    return {
        "webcam": webcam,
        "subtitle_zone": (bottom, HEIGHT),
        "hook_zones": zones,
    }


def safe_subtitle_margin_v(
    crop_mode: str | None,
    base_margin_v: int,
    *,
    split: SplitSettings | None = None,
    retention_video: bool = False,
    font_size: int | float | None = 72,
    lines: int = 2,
) -> int:
    """Не даёт дефолтному MarginV=400 налезть на вебку в webcam-режимах.

    Для webcam_blur текст должен поместиться в нижнюю полосу под вебкой,
    для webcam_retention с залипалкой — не подниматься выше нижней границы
    верхней зоны вебки. Возвращает безопасное значение MarginV (>= 40).
    """
    try:
        base = max(40, int(base_margin_v))
    except (TypeError, ValueError):
        base = 400
    zones = webcam_layout_zones(
        crop_mode, split, retention_video=bool(retention_video)
    )
    webcam = zones.get("webcam")
    if not isinstance(webcam, tuple):
        return base
    _top, bottom = int(webcam[0]), int(webcam[1])
    free_h = HEIGHT - bottom
    if free_h <= 0:
        return base
    block_h = _estimate_text_block_height(font_size, lines=lines)
    safe_max = max(40, free_h - block_h - _SAFE_ZONE_GAP)
    return max(40, min(base, safe_max))


def safe_hook_y_position(
    crop_mode: str | None,
    y_px: int | float | None,
    *,
    hook_font_size: int | float | None = 58,
    split: SplitSettings | None = None,
    retention_video: bool = False,
) -> int:
    """Сдвигает центр хука в свободную зону, если он попадает на вебку."""
    try:
        y = float(y_px if y_px is not None else 220.0)
    except (TypeError, ValueError):
        y = 220.0
    zones = webcam_layout_zones(
        crop_mode, split, retention_video=bool(retention_video)
    )
    webcam = zones.get("webcam")
    if not isinstance(webcam, tuple):
        return int(round(y))
    top, bottom = int(webcam[0]), int(webcam[1])
    half = _estimate_text_block_height(hook_font_size, lines=3) / 2.0
    gap = _SAFE_ZONE_GAP
    # Уже не пересекает прямоугольник вебки (с запасом).
    if y + half <= top - gap or y - half >= bottom + gap:
        return int(round(max(half, min(HEIGHT - half, y))))
    above = top - gap - half
    below = bottom + gap + half
    candidates: list[float] = []
    if above - half >= gap:
        candidates.append(above)
    if below + half <= HEIGHT - gap:
        candidates.append(below)
    if not candidates:
        return int(round(max(half, min(HEIGHT - half, y))))
    chosen = min(candidates, key=lambda c: abs(c - y))
    return int(round(max(half, min(HEIGHT - half, chosen))))


def _prepare_ascii_retention(ret_path: Path | str | None) -> Path | str | None:
    """Возвращает ASCII-совместимый путь к видео-залипалке для FFmpeg."""
    if not ret_path:
        return ret_path
    p = Path(ret_path)
    raw = str(p)
    if runtime.is_ascii_path(raw) and not any(ch in raw for ch in "'[],; ()"):
        return ret_path
    short = runtime.win_short_path(raw)
    if runtime.is_ascii_path(short) and not any(ch in short for ch in "'[],; ()"):
        return Path(short)
    cache_dir = runtime.ascii_cache_dir() / "retentions"
    cache_dir.mkdir(parents=True, exist_ok=True)
    st = p.stat() if p.is_file() else None
    try:
        resolved_raw = str(p.resolve())
    except OSError:
        resolved_raw = raw
    key = (
        f"{resolved_raw}_{st.st_size if st else 0}_{st.st_mtime_ns if st else 0}"
    ).encode("utf-8", errors="ignore")
    import hashlib

    digest = hashlib.md5(key).hexdigest()[:10]
    dst = cache_dir / f"ret_{digest}{p.suffix or '.mp4'}"
    with _ASCII_CACHE_LOCK:
        need_copy = bool(st) and (
            not dst.is_file() or dst.stat().st_size != st.st_size
        )
        if need_copy:
            _atomic_copy_file(p, dst)
        return dst if dst.is_file() else ret_path


def resolve_retention_videos_pool(
    retention_videos: list[str] | tuple[str, ...] | None = None,
    *,
    shuffle: bool = True,
    preset_renderer: Callable[[str], Path] | None = None,
) -> list[Path]:
    """Собирает пул залипалок: пользовательские файлы + встроенные стили.

    В retention_videos могут лежать как имена загруженных файлов, так и id
    встроенных стилей (ring_escape и т.п.). Стили превращаются в готовый MP4
    через preset_renderer (core.retention_bg.ensure_retention_clip).
    """
    if not retention_videos:
        return []
    seen: set[Path] = set()
    pool: list[Path] = []
    for item in retention_videos:
        raw = str(item or "").strip()
        if not raw:
            continue
        p: Path | None = None
        if preset_renderer is not None and raw in retention_bg.RETENTION_PRESET_IDS:
            try:
                p = preset_renderer(raw)
            except Exception:
                p = None
        if p is None:
            p = paths.resolve_retention_path(raw)
        if p is not None and p not in seen:
            seen.add(p)
            pool.append(p)
    if shuffle and len(pool) > 1:
        random.shuffle(pool)
    return pool


def resolve_retention_video_for_clip(
    retention_video: str | Path | None = None,
    retention_videos: list[str] | tuple[str, ...] | None = None,
    *,
    clip_index: int = 0,
    shuffled_pool: list[Path] | None = None,
) -> Path | None:
    """Выбирает файл залипалки для клипа: сначала из retention_videos (round-robin), иначе retention_video."""
    if shuffled_pool:
        return shuffled_pool[clip_index % len(shuffled_pool)]
    if retention_videos:
        pool = resolve_retention_videos_pool(retention_videos, shuffle=False)
        if pool:
            return pool[clip_index % len(pool)]
        return None
    raw = str(retention_video or "").strip()
    if not raw:
        return None
    if raw.lower() == "random":
        items = paths.scan_retentions()
        if not items:
            return None
        chosen = random.choice(items)
        return Path(chosen["path"])
    return paths.resolve_retention_path(raw)


# Режимы кадра, в которых залипалка вообще имеет смысл: полный кадр сверху
# или вебка сверху. В center/blur/auto залипалка — это утечка старого выбора.
RETENTION_CAPABLE_MODES = frozenset({"full_retention", "split", "webcam_retention"})


def resolve_retention_settings(
    crop_mode: str,
    *,
    enabled: bool = True,
    preset: str | None = None,
    videos: list[str] | tuple[str, ...] | None = None,
    video: str | Path | None = None,
) -> tuple[str | None, list[str], str]:
    """Очищает поля залипалки, если она выключена или режим её не поддерживает.

    Единая точка правды для рендера: старые значения пресета/проекта не
    должны включать залипалку после «Без залипалки» или смены crop_mode.
    Возвращает (preset, videos, video).
    """
    if not enabled or crop_mode not in RETENTION_CAPABLE_MODES:
        return None, [], ""
    return (
        (str(preset).strip() or None) if preset else None,
        [str(v).strip() for v in (videos or []) if str(v or "").strip()],
        str(video).strip() if video else "",
    )


def _validate_overlay_image_file(path: str | Path) -> Path:
    """Проверяет наличие/читаемость картинки оверлея; при ошибке пишет warning и бросает ValueError."""
    p = Path(path)
    if not p.is_file():
        _logger.warning("Картинка оверлея не найдена: %s", p)
        raise ValueError(f"Картинка оверлея не найдена: {p}")
    if p.suffix.lower() not in _OVERLAY_IMAGE_SUFFIXES:
        _logger.warning("Неподдерживаемый формат картинки оверлея: %s", p)
        raise ValueError(
            f"Неподдерживаемый формат картинки оверлея '{p.suffix.lower()}': "
            "допустимы PNG, JPG и WEBP."
        )
    try:
        from PIL import Image

        with Image.open(p) as img:
            img.load()
            if int(img.width) <= 0 or int(img.height) <= 0:
                raise ValueError("нулевые размеры изображения")
    except Exception as exc:
        _logger.warning("Не удалось прочитать картинку оверлея %s: %s", p, exc)
        raise ValueError(
            f"Не удалось прочитать картинку оверлея: {p.name} ({exc})"
        ) from exc
    return p


def build_filter_complex(
    crop_mode: str,
    banner: BannerSettings | None,
    subtitles=None,
    fonts_dir=None,
    crop_path: dict | None = None,
    split: SplitSettings | None = None,
    timed_plan: tuple[float, float] | None = None,
    pre_crop: str | None = None,
    retention_video: Path | str | None = None,
    retention_input_idx: int = 1,
    banner_input_idx: int = 1,
    banner_key_color: str | None = None,
    retention_height_pct: int = 50,
    layout: str | None = None,
    uniquify: uniquifier.UniquifyPlan | None = None,
    source_size: tuple[int, int] | None = None,
    overlay_image_path: str | None = None,
    overlay_input_idx: int | None = None,
    overlay_x: float = 0.5,
    overlay_y: float = 0.65,
    overlay_scale: float = 0.65,
    overlay_start: float | None = None,
    overlay_end: float | None = None,
    hyperframes_overlay_path: str | None = None,
    hyperframes_input_idx: int | None = None,
    screen_region: tuple[float, float, float, float] | list[float] | None = None,
    edits: ClipEdits | None = None,
    text_path: Path | None = None,
) -> str:
    """Собирает graph фильтров для кадра 1080x1920."""
    edits = edits or ClipEdits()
    eff_mode = "full_retention" if (layout == "full_retention" or crop_mode == "full_retention") else crop_mode
    parts: list[str] = []
    vsrc = "[0:v]"
    if pre_crop:
        parts.append(f"[0:v]{pre_crop}[v_precrop]")
        vsrc = "[v_precrop]"
    screen_norm = normalize_screen_region(screen_region)
    screen_map: tuple[float, float, float, float] | None = None
    screen_size: tuple[int, int] | None = source_size
    if screen_norm is not None:
        screen_map, screen_size = _map_region_through_pre_crop(
            screen_norm, source_size, pre_crop
        )

    if eff_mode == "webcam_retention" and retention_video is not None and split is not None and split.region_locked:
        h_cam, h_bot = split_heights(split.cam_pct)
        cam_region, cam_size = _map_region_through_pre_crop(split.region, source_size, pre_crop)
        parts.append(
            _region_crop_chain(vsrc, cam_region, cam_size)
            + f"scale=1080:{h_cam}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop=1080:{h_cam},{_VIDEO_NORM}[cam_ret]"
        )
        parts.append(
            f"[{int(retention_input_idx)}:v]scale=1080:{h_bot}:force_original_aspect_ratio=decrease:flags=bicubic,"
            f"pad=1080:{h_bot}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10,{_VIDEO_NORM}[bot_ret]"
        )
        chain = "[cam_ret][bot_ret]vstack=inputs=2:shortest=1"
        if split.separator:
            chain += f",drawbox=x=0:y={h_cam - 3}:w=1080:h=6:color={split.sep_color}:t=fill"
        parts.append(chain + "[base]")
    elif eff_mode in ("webcam_retention", "webcam_blur") and split is not None and split.region_locked:
        cam_region, cam_size = _map_region_through_pre_crop(split.region, source_size, pre_crop)
        parts.append(
            _region_crop_chain(vsrc, cam_region, cam_size)
            + f"{_VIDEO_NORM},split=2[wb_bg][wb_fg_src]"
        )
        parts.append(
            "[wb_bg]scale=1080:1920:force_original_aspect_ratio=increase:flags=bicubic,"
            "crop=1080:1920,gblur=sigma=24,eq=brightness=-0.06,setsar=1[wb_bg_blur]"
        )
        parts.append(
            "[wb_fg_src]scale=1080:1200:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1[wb_fg]"
        )
        parts.append("[wb_bg_blur][wb_fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]")
    elif eff_mode == "full_retention" and retention_video is not None:
        top_h, bot_h = full_retention_heights(retention_height_pct)
        q_top_h = max(2, (top_h // 4) // 2 * 2)
        parts.append(f"{vsrc}{_VIDEO_NORM},split=2[fr_bgsrc][fr_fgsrc]")
        parts.append(
            f"[fr_bgsrc]scale=270:{q_top_h}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
            f"crop=270:{q_top_h},boxblur=5:2,"
            f"scale=1080:{top_h}:flags=fast_bilinear,setsar=1[fr_bg]"
        )
        parts.append(
            _region_crop_chain("[fr_fgsrc]", screen_map, screen_size)
            + f"scale=1080:{top_h}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,setsar=1[fr_fg]"
            if screen_map is not None
            else f"[fr_fgsrc]scale=1080:{top_h}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,setsar=1[fr_fg]"
        )
        parts.append("[fr_bg][fr_fg]overlay=(W-w)/2:(H-h)/2:shortest=1[fr_top]")
        parts.append(
            f"[{int(retention_input_idx)}:v]scale=1080:{bot_h}:force_original_aspect_ratio=decrease,"
            f"pad=1080:{bot_h}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10,{_VIDEO_NORM}[fr_bot]"
        )
        parts.append("[fr_top][fr_bot]vstack=inputs=2:shortest=1[base]")
    elif eff_mode == "full_retention":
        # Безопасный фолбэк, если залипалка не выбрана или файл отсутствует
        parts.append(f"{vsrc}{_VIDEO_NORM},split=2[bgsrc][fgsrc]")
        parts.append(
            "[bgsrc]scale=270:480:force_original_aspect_ratio=increase:flags=fast_bilinear,"
            "crop=270:480,gblur=sigma=5,scale=1080:1920:flags=fast_bilinear,setsar=1[bg]"
        )
        parts.append(
            _region_crop_chain("[fgsrc]", screen_map, screen_size)
            + "scale=1080:1920:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1[fg]"
            if screen_map is not None
            else "[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1[fg]"
        )
        parts.append("[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]")
    elif retention_video is not None:
        # Кроп по cam_box допустим только для реально выбранной/найденной
        # вебки. Иначе дефолтный region (правый нижний угол) утащил бы
        # верхнюю зону в HUD, как это было в v1.3.0.
        cam_split = (
            split
            if (crop_mode in ("split", "webcam_retention") and split is not None and split.region_locked)
            else None
        )
        if cam_split is not None:
            h_top, h_bot = split_heights(cam_split.cam_pct)
        else:
            h_top, h_bot = full_retention_heights(retention_height_pct)
        if cam_split is not None:
            cam_region, cam_size = _map_region_through_pre_crop(
                cam_split.region, source_size, pre_crop
            )
            parts.append(
                _region_crop_chain(vsrc, cam_region, cam_size)
                + f"scale=1080:{h_top}:force_original_aspect_ratio=increase:flags=bicubic,"
                f"crop=1080:{h_top},{_VIDEO_NORM}[top_ret]"
            )
        else:
            top_src_chain = (
                _region_crop_chain(vsrc, screen_map, screen_size)
                if screen_map is not None
                else f"{vsrc}"
            )
            parts.append(
                f"{top_src_chain}scale=1080:{h_top}:force_original_aspect_ratio=increase:flags=bicubic,"
                f"crop=1080:{h_top},{_VIDEO_NORM}[top_ret]"
            )
        parts.append(
            f"[{int(retention_input_idx)}:v]scale=1080:{h_bot}:force_original_aspect_ratio=decrease:flags=bicubic,"
            f"pad=1080:{h_bot}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10,{_VIDEO_NORM}[bot_ret]"
        )
        chain = "[top_ret][bot_ret]vstack=inputs=2:shortest=1"
        if cam_split is not None and cam_split.separator:
            chain += f",drawbox=x=0:y={h_top - 3}:w=1080:h=6:color={cam_split.sep_color}:t=fill"
        parts.append(chain + "[base]")
    elif crop_mode == "split" and split is not None and split.region_locked:
        h_cam, h_scr = split_heights(split.cam_pct)
        parts.append(f"{vsrc}{_VIDEO_NORM},split=2[v_cam][v_scr]")
        cam_region, cam_size = _map_region_through_pre_crop(split.region, source_size, pre_crop)
        parts.append(
            _region_crop_chain("[v_cam]", cam_region, cam_size)
            + f"scale=1080:{h_cam}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop=1080:{h_cam},setsar=1[cam]"
        )
        parts.append(
            (
                _region_crop_chain("[v_scr]", screen_map, screen_size)
                if screen_map is not None
                else "[v_scr]"
            )
            + f"scale=1080:{h_scr}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop=1080:{h_scr},setsar=1[scr]"
        )
        if edits.camera or edits.screen:
            cam = edits.camera or Placement(50, (h_cam/2 if split.cam_top else HEIGHT-h_cam/2) / 19.2, 1)
            scr = edits.screen or Placement(50, (HEIGHT-h_scr/2 if split.cam_top else h_scr/2) / 19.2, 1)
            parts.append("color=c=0x05080D:s=1080x1920:r=30[matte]")
            parts.extend(scr.filters("scr", h_scr, "matte", "with_screen"))
            parts.extend(cam.filters("cam", h_cam, "with_screen", "base"))
        else:
            top, bottom = ("cam", "scr") if split.cam_top else ("scr", "cam")
            chain = f"[{top}][{bottom}]vstack=inputs=2:shortest=1"
            if split.separator:
                h_top = h_cam if split.cam_top else h_scr
                chain += f",drawbox=x=0:y={h_top - 3}:w=1080:h=6:color={split.sep_color}:t=fill"
            parts.append(chain + "[base]")
    elif crop_mode == "auto" and crop_path and screen_map is None:
        x_expr, y_expr = reframe.crop_expressions(crop_path)
        cw, ch = int(crop_path["crop_w"]), int(crop_path["crop_h"])
        parts.append(
            f"{vsrc}crop={cw}:{ch}:x='{x_expr}':y='{y_expr}',"
            f"scale=1080:1920:flags=bicubic,{_VIDEO_NORM}[base]"
        )
    elif crop_mode == "blur" or crop_mode == "auto" or eff_mode in ("webcam_retention", "webcam_blur"):
        parts.append(f"{vsrc}{_VIDEO_NORM},split=2[bgsrc][fgsrc]")
        parts.append(
            "[bgsrc]scale=270:480:force_original_aspect_ratio=increase:flags=fast_bilinear,"
            "crop=270:480,gblur=sigma=5,scale=1080:1920:flags=fast_bilinear,setsar=1[bg]"
        )
        if screen_map is not None:
            parts.append(
                _region_crop_chain("[fgsrc]", screen_map, screen_size)
                + f"scale=1080:1920:force_original_aspect_ratio=increase:flags=bicubic,"
                f"crop=1080:1920,{_VIDEO_NORM},setsar=1[fg]"
            )
        else:
            parts.append(
                "[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease:"
                "force_divisible_by=2,setsar=1[fg]"
            )
        parts.append("[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[base]")
    elif screen_map is not None:
        parts.append(
            _region_crop_chain(vsrc, screen_map, screen_size)
            + f"scale=1080:1920:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop=1080:1920,{_VIDEO_NORM}[base]"
        )
    else:
        parts.append(
            f"{vsrc}scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,{_VIDEO_NORM}[base]"
        )

    grade = edits.grade()
    if grade:
        parts[-1] = parts[-1].removesuffix("[base]") + f",{grade}[base]"

    if banner is not None:
        banner_w = max(2, round(WIDTH * banner.scale_pct / 100))
        pause_mode = bool(timed_plan is not None and banner.pause_video)
        # rgba до scale: альфа PNG/WebM не сбрасывается в чёрный при конверсии.
        chain = f"[{int(banner_input_idx)}:v]format=rgba"
        if timed_plan is not None and not pause_mode:
            # однократная вставка без паузы: таймстемпы баннера сдвигаются на момент старта
            chain += f",setpts=PTS-STARTPTS+{timed_plan[0]:.3f}/TB"
        elif pause_mode:
            chain += ",setpts=PTS-STARTPTS"
        # Ключ обязан идти ДО scale: иначе масштабирование размывает края
        # зелёного фона и оставляет зелёную кайму.
        key_filter = banner_utils.build_banner_key_filter(
            banner.key_mode,
            key_color=banner_key_color or banner.key_color or banner_utils.DEFAULT_GREEN_HEX,
            similarity=banner.key_similarity,
            blend=banner.key_blend,
        )
        if key_filter:
            chain += f",{key_filter},format=rgba"
        chain += f",fps={_RENDER_FPS}," + banner_utils.scale_banner(f"{banner_w}:-2")
        if pause_mode and timed_plan is not None:
            _b_dur = max(0.2, float(timed_plan[1]) - float(timed_plan[0]))
            # Короткий GIF/видео-баннер клонирует последний кадр до конца паузы,
            # чтобы оверлей не исчезал посреди замороженного фрагмента.
            chain += (
                f",tpad=stop_mode=clone:stop_duration={_b_dur:.3f}"
                f",trim=0:{_b_dur:.3f},setpts=PTS-STARTPTS"
            )
        x_expr = "(W-w)/2" if edits.banner_x == 50 else f"{edits.banner_x*10.8:.2f}-w/2"
        offset = int(banner.offset_y)
        y_expr = {
            "top": f"max(220\\,min({offset}\\,460-h/2))",
            "bottom": f"H-h-{offset}",
            "center": f"(H-h)/2{offset:+d}",
        }[banner.position]
        parts.append(f"{chain}[bn]")
        out_label = "[ov]"
        if pause_mode and timed_plan is not None:
            t_insert = max(0.05, float(timed_plan[0]))
            banner_dur = max(0.2, float(timed_plan[1]) - float(timed_plan[0]))
            freeze_from = max(0.0, t_insert - 0.04)
            parts.append("[base]split=3[b_pre][b_freeze_src][b_post]")
            parts.append(f"[b_pre]trim=0:{t_insert:.3f},setpts=PTS-STARTPTS[v_seg1]")
            parts.append(
                f"[b_freeze_src]trim=start={freeze_from:.3f}:end={t_insert:.3f},"
                f"setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={banner_dur:.3f},"
                f"trim=0:{banner_dur:.3f},setpts=PTS-STARTPTS[v_freeze]"
            )
            parts.append(
                f"[v_freeze][bn]overlay=x={x_expr}:y={y_expr}:format=rgb:alpha=straight:eof_action=pass:shortest=0,"
                f"trim=0:{banner_dur:.3f},setpts=PTS-STARTPTS[v_seg2]"
            )
            parts.append(f"[b_post]trim=start={t_insert:.3f},setpts=PTS-STARTPTS[v_seg3]")
            parts.append(f"[v_seg1][v_seg2][v_seg3]concat=n=3:v=1:a=0{out_label}")
        else:
            overlay = f"[base][bn]overlay=x={x_expr}:y={y_expr}:format=rgb:alpha=straight"
            if timed_plan is not None:
                overlay += (f":eof_action=pass:enable='between(t,{timed_plan[0]:.3f},"
                            f"{timed_plan[1]:.3f})'")
            else:
                # Видео-баннер зациклен (-stream_loop -1): не даём ему
                # остановить основной клип. Статичный PNG не трогаем:
                # у него один кадр, shortest=1 обрезал бы весь клип.
                ext = Path(banner.path).suffix.lower()
                if ext in (".mp4", ".webm", ".mov", ".mkv", ".avi", ".gif"):
                    overlay += ":shortest=1"
            parts.append(f"{overlay}{out_label}")
        last = "[ov]"
    else:
        last = "[base]"

    if overlay_image_path:
        _validate_overlay_image_file(overlay_image_path)
    if (
        overlay_image_path
        and overlay_input_idx is not None
    ):
        scale = max(0.1, min(1.0, float(overlay_scale or 0.65)))
        target_w = max(2, int(round(WIDTH * scale)) // 2 * 2)
        max_h = HEIGHT
        parts.append(
            f"[{int(overlay_input_idx)}:v]format=rgba,"
            f"scale=w='min({target_w},iw)':h='min({max_h},ih)':"
            f"force_original_aspect_ratio=decrease:force_divisible_by=2,format=rgba[ov_img]"
        )
        cx = int(round(WIDTH * max(0.0, min(1.0, float(overlay_x)))))
        cy = int(round(HEIGHT * max(0.0, min(1.0, float(overlay_y)))))
        x_expr = f"max(0\\,min(W-w\\,{cx}-w/2))"
        y_expr = f"max(0\\,min(H-h\\,{cy}-h/2))"
        overlay = f"{last}[ov_img]overlay=x='{x_expr}':y='{y_expr}':format=auto"
        cond = ""
        if overlay_start is not None and overlay_end is not None:
            cond = f"between(t,{max(0.0, float(overlay_start)):.3f},{max(0.0, float(overlay_end)):.3f})"
        elif overlay_start is not None:
            cond = f"gte(t,{max(0.0, float(overlay_start)):.3f})"
        elif overlay_end is not None:
            cond = f"lte(t,{max(0.0, float(overlay_end)):.3f})"
        if cond:
            overlay += f":enable='{cond}'"
        # Статичная картинка держится на последнем кадре (eof_action=repeat),
        # shortest=1 здесь запрещён: один кадр обрезал бы весь клип.
        parts.append(overlay + "[ov_img_out]")
        last = "[ov_img_out]"

    # Уникализация: микрозум/цвет/сетка ДО субтитров, скорость/FPS — после.
    # При uniquify=None строки не добавляются, граф остаётся прежним.
    if text_path:
        text_filter = f"ass={_escape_filter_path(text_path)}"
        if fonts_dir:
            text_filter += f":fontsdir={_escape_filter_path(fonts_dir)}"
        parts.append(f"{last}{text_filter}[titles]")
        last = "[titles]"
    pre = uniquifier.video_prefix_filters(uniquify)
    post = uniquifier.video_suffix_filters(uniquify)
    if pre:
        parts.append(f"{last}{pre}[u_pre]")
        last = "[u_pre]"

    # Скорость/FPS — ДО субтитров: ASS уже пересчитан в шкалу
    # (t - trim_start) / speed, значит и кадры, и события должны жить в ней.
    if post:
        parts.append(f"{last}{post}[u_post]")
        last = "[u_post]"

    # Прозрачный слой HyperFrames ставится ПОСЛЕ скорости/FPS уникализации,
    # чтобы кинетические субтитры/плашки жили в итоговой шкале клипа и не
    # искажались микро-зумом. ASS при наличии HF-слоя отключается (без дублей).
    hf_idx = (
        int(hyperframes_input_idx)
        if (hyperframes_overlay_path and hyperframes_input_idx is not None)
        else None
    )
    if hf_idx is not None:
        parts.append(
            f"[{hf_idx}:v]format=rgba,fps={_RENDER_FPS},setpts=PTS-STARTPTS[hf_src]"
        )
        parts.append(
            f"{last}[hf_src]overlay=x=0:y=0:format=rgb:alpha=straight:"
            "eof_action=pass:shortest=0[hf_ov]"
        )
        last = "[hf_ov]"

    if subtitles and hf_idx is None:
        ass = f"{last}ass={_escape_filter_path(subtitles)}"
        if fonts_dir:
            ass += f":fontsdir={_escape_filter_path(fonts_dir)}"
        last = ass + ","
    # Change tempo once on the composed streams, including both subtitle engines and SFX.
    if edits.speed != 1:
        parts.append(f"{last}setpts=(PTS-STARTPTS)/{edits.speed:.5f},fps={_RENDER_FPS}[tempo]")
        last = "[tempo]"
    parts.append(f"{last}format=yuv420p[vout]")
    return ";".join(parts)


def _prepare_ascii_subtitle(sub_path: Path | str | None) -> tuple[Path | str | None, Path | None]:
    """Копирует файл субтитров в ASCII tmp-путь при наличии кириллицы/пробелов/спецсимволов для libass."""
    if not sub_path:
        return sub_path, None
    p = Path(sub_path)
    raw = str(p)
    if runtime.is_ascii_path(raw) and not any(ch in raw for ch in "'[],; ()"):
        return sub_path, None
    tmp_dir = runtime.ascii_cache_dir() / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_sub = tmp_dir / f"sub_{uuid.uuid4().hex[:10]}{p.suffix or '.ass'}"
    try:
        shutil.copy2(p, tmp_sub)
    except BaseException:
        safe_unlink(tmp_sub)
        raise
    return tmp_sub, tmp_sub


def _safe_ascii_fonts_dir(fonts_dir: Path | str | None) -> Path | str | None:
    if not fonts_dir:
        return fonts_dir
    raw = str(fonts_dir)
    if runtime.is_ascii_path(raw):
        return fonts_dir
    short = runtime.win_short_path(raw)
    if runtime.is_ascii_path(short):
        return Path(short)
    cache_fonts = runtime.ascii_cache_dir() / "fonts"
    cache_fonts.mkdir(parents=True, exist_ok=True)
    src_dir = Path(raw)
    if src_dir.is_dir():
        with _ASCII_CACHE_LOCK:
            for f in src_dir.iterdir():
                if not (f.is_file() and f.suffix.lower() in {".ttf", ".otf", ".ttc"}):
                    continue
                dst = cache_fonts / f.name
                if dst.is_file():
                    try:
                        if dst.stat().st_size == f.stat().st_size:
                            continue
                    except OSError:
                        pass
                _atomic_copy_file(f, dst)
    return cache_fonts


def finalize_clip(staged: Path, out_path: Path) -> None:
    """Безопасная замена staged -> final (WinError 5/32/33 и разные диски)."""
    safe_replace_file(staged, out_path)


def measure_loudness(
    ffmpeg: str,
    input_path,
    segment: Segment,
    audio_stream_index: int | None = None,
    *,
    cancel_event=None,
) -> dict | None:
    """Первый проход loudnorm: измеряем громкость фрагмента (-f null)."""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Отмена измерения громкости")
    a_map = f"0:a:{int(audio_stream_index)}?" if audio_stream_index is not None else "0:a:0?"
    try:
        proc = run_hidden(
            [ffmpeg, "-hide_banner", "-nostats",
             "-ss", f"{segment.start:.3f}", "-t", f"{segment.duration:.3f}",
             "-i", str(input_path), "-map", a_map,
             "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
             "-f", "null", "-"],
            capture_output=True, text=True, errors="replace",
            timeout=max(30.0, segment.duration * 2.5))
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отмена измерения громкости")
        text = proc.stderr or ""
        a, b = text.rfind("{"), text.rfind("}")
        if a == -1 or b <= a:
            return None
        data = json.loads(text[a:b + 1])
        keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        if not all(k in data for k in keys):
            return None
        values = [float(data[k]) for k in keys]
        if not all(math.isfinite(v) for v in values):
            return None
        if not -99.0 <= values[0] <= 0.0:
            return None
        return data
    except CancelledError:
        raise
    except Exception:
        return None


def build_audio_filter(measured: dict | None, duration: float) -> str:
    """Второй проход loudnorm (linear) + короткие фейды от щелчков на стыках."""
    if measured:
        text = (
            "loudnorm=I=-14:TP=-1.5:LRA=11"
            f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
            f":offset={measured['target_offset']}:linear=true"
        )
    else:
        text = "loudnorm=I=-14:TP=-1.5:LRA=11"
    return text + "," + _audio_fade_filters(duration)


def _audio_fade_filters(duration: float) -> str:
    fade_out = max(0.0, float(duration) - 0.06)
    return f"afade=t=in:st=0:d=0.03,afade=t=out:st={fade_out:.3f}:d=0.05"


def _split_audio_fades(audio_filter: str) -> tuple[str, bool]:
    """Отделяет базовый loudnorm от финальных afade (для перестановки после uniquify)."""
    marker = ",afade=t=in:"
    idx = audio_filter.find(marker)
    if idx < 0:
        return audio_filter, False
    return audio_filter[:idx], True


def normalize_censor_intervals(
    intervals: list[tuple[float, float]] | None,
    duration: float,
    max_count: int = 25,
    merge_gap: float = 0.15,
) -> list[tuple[float, float]]:
    """Нормализует интервалы запикивания и при >25 интервалах укрупняет близкие."""
    if not intervals or duration <= 0:
        return []
    cleaned: list[list[float]] = []
    for raw_s, raw_e in intervals:
        s = max(0.0, float(raw_s))
        e = min(float(duration), float(raw_e))
        if e - s >= 0.02:
            cleaned.append([round(s, 3), round(e, 3)])
    if not cleaned:
        return []
    cleaned.sort(key=lambda x: (x[0], x[1]))

    def _merge_with_gap(items: list[list[float]], gap: float) -> list[list[float]]:
        out = [items[0][:]]
        for s, e in items[1:]:
            if s <= out[-1][1] + gap:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        return out

    merged = _merge_with_gap(cleaned, 0.02)
    if len(merged) > max_count:
        merged = _merge_with_gap(merged, merge_gap)
    while len(merged) > max_count:
        # Если даже после merge_gap > 25 — сливаем пару с минимальным зазором.
        best_idx = min(range(len(merged) - 1), key=lambda i: merged[i + 1][0] - merged[i][1])
        merged[best_idx][1] = max(merged[best_idx][1], merged[best_idx + 1][1])
        merged.pop(best_idx + 1)
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def censor_audio_graph(
    source: str, output: str, intervals: list[tuple[float, float]], duration: float,
    *, mode: str = "beep", precise: bool = False,
) -> str:
    """Apply normalized clip-local intervals. The original editor keeps its frame layout."""
    if mode not in {"beep", "mute"} or not intervals:
        raise ValueError("Invalid censor filter")
    frames = "asetnsamples=n=240:p=0," if precise else ""
    if len(intervals) > 25:
        # Keep a constant number of filters and avoid deeply nested expressions on long VODs.
        def switches(name: str, off: int, on: int) -> str:
            commands = ";".join(
                f"{t:.3f} volume@{name} volume {level}"
                for start, end in intervals for t, level in ((start, on), (end, off))
            )
            return f"asendcmd=c='{commands}',volume@{name}={off}"

        mute_chain = switches("voice", 1, 0)
        beep_chain = switches("tone", 0, 1)
    else:
        mute_chain = ",".join(
            f"volume=enable='between(t,{s:.3f},{e:.3f})':volume=0" for s, e in intervals
        )
        beep_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in intervals)
        beep_chain = f"volume='if({beep_expr},1,0)':eval=frame"
    muted = f"{source},{frames}{mute_chain}"
    if mode == "mute":
        return muted + output
    return (
        f"{muted}[a_muted];sine=frequency=1000:duration={duration:.3f},"
        f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"{frames}volume=0.22,{beep_chain}[a_beep]"
        f";[a_muted][a_beep]amix=inputs=2:duration=first:normalize=0{output}"
    )


def _pause_duration(banner: BannerSettings | None, window: tuple[float, float] | None) -> float:
    if banner is None or not banner.pause_video or window is None:
        return 0.0
    return max(0.2, float(window[1]) - float(window[0]))


def _timeline_plan(plan: uniquifier.UniquifyPlan | None, pause: float) -> uniquifier.UniquifyPlan | None:
    # Видео, звук и события ASS уже содержат паузу в момент применения trim/speed.
    if plan is not None and pause:
        return replace(plan, source_duration=plan.source_duration + pause)
    return plan


def music_max_source_duration(speed: float = 1.0, pause_duration: float = 0.0) -> float:
    """Максимальная длина исходного отрезка с музыкой, чтобы итог был строго <= 59 с.

    Учитывает замедление уникализации (speed < 1.0) и паузу-баннер, которая
    вставляется в таймлайн до применения скорости.
    """
    sp = max(0.01, float(speed or 1.0))
    pause = max(0.0, float(pause_duration or 0.0))
    return max(0.2, MAX_MUSIC_CLIP_DURATION * sp - pause - 0.02)


def _music_fade_filter(duration: float) -> str:
    dur = max(0.2, float(duration))
    fade_d = min(MUSIC_FADE_OUT_SEC, dur)
    fade_start = max(0.0, dur - fade_d)
    return f",afade=t=out:st={fade_start:.3f}:d={fade_d:.3f}"


def build_command(
    ffmpeg: str,
    input_path,
    segment: Segment,
    out_path,
    crop_mode: str,
    encoder: str,
    banner: BannerSettings | None = None,
    subtitles=None,
    audio_filter: str | None = None,
    fonts_dir=None,
    crop_path: dict | None = None,
    split: SplitSettings | None = None,
    timed_plan: tuple[float, float] | None = None,
    banner_has_audio: bool = False,
    duck_volume: float = 0.20,
    banner_audio_volume: float = 1.0,
    ffmpeg_threads: int = 0,
    ffmpeg_preset: str | None = None,
    censor_intervals: list[tuple[float, float]] | None = None,
    pre_crop: str | None = None,
    retention_video: Path | str | None = None,
    audio_stream_index: int | None = None,
    retention_height_pct: int = 50,
    retention_start_sec: float | None = None,
    retention_random_start: bool = False,
    layout: str | None = None,
    uniquify_mode: str = "off",
    uniquify_plan: uniquifier.UniquifyPlan | None = None,
    overlay_image_path: str | None = None,
    overlay_x: float = 0.5,
    overlay_y: float = 0.65,
    overlay_scale: float = 0.65,
    overlay_start: float | None = None,
    overlay_end: float | None = None,
    has_audio: bool = True,
    music_file: str | None = None,
    music_volume: float = 0.25,
    music_fade_out: bool = True,
    hyperframes_overlay_path: str | None = None,
    screen_region: tuple[float, float, float, float] | list[float] | None = None,
    sfx_audio_path: str | None = None,
    sfx_volume: float = 0.20,
    edits: ClipEdits | None = None,
    text_path: Path | None = None,
) -> list[str]:
    ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
    if not Path(ffprobe).is_file():
        ffprobe = shutil.which("ffprobe") or "ffprobe"

    edits = edits or ClipEdits()
    screen_norm = normalize_screen_region(screen_region)
    sfx_vol = hyperframes_sfx.normalize_sfx_volume(sfx_volume)
    music_name = str(music_file or "").strip()
    music_path = paths.resolve_music_path(music_name, must_exist=True) if music_name else None
    music_active = bool(music_path is not None and music_path.is_file())
    music_vol = max(0.05, min(1.0, float(music_volume if music_volume is not None else 0.25)))
    music_fade = bool(music_fade_out)

    plan = uniquify_plan
    if plan is None and uniquifier.normalize_mode(uniquify_mode) != "off":
        plan = uniquifier.make_plan(uniquify_mode, segment.duration)
    banner_dur = _pause_duration(banner, timed_plan)
    pause_mode = banner_dur > 0
    if music_active:
        speed = plan.speed if plan is not None and plan.active else 1.0
        max_source = music_max_source_duration(speed, banner_dur if pause_mode else 0.0)
        if segment.duration > max_source + 1e-6:
            segment = Segment(segment.start, round(segment.start + max_source, 3))
            if plan is not None and plan.active:
                plan = replace(plan, source_duration=segment.duration)
    plan = _timeline_plan(plan, banner_dur)
    uniq_af = uniquifier.audio_filters(plan)

    base_duration = segment.duration
    out_duration = base_duration + banner_dur
    audio_out_duration = out_duration
    if plan is not None and plan.active:
        trimmed = max(0.1, out_duration - plan.trim_start - plan.trim_end)
        # trim/atrim уже точно ограничивают потоки. Выходной -t должен быть
        # в шкале после setpts= PTS/speed, иначе замедленный клип обрежется.
        audio_out_duration = trimmed / max(0.01, plan.speed)
        out_duration = audio_out_duration + 0.05
    if music_active:
        audio_out_duration = min(audio_out_duration, MAX_MUSIC_CLIP_DURATION)
        out_duration = min(out_duration, MAX_MUSIC_CLIP_DURATION)

    args = [
        ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats",
        # -ss/-t ДО -i: быстрый seek по ключевым кадрам, читается только нужный кусок.
        "-ss", f"{segment.start:.3f}",
        "-t", f"{segment.duration:.3f}",
        "-i", str(input_path),
    ]

    next_idx = 1
    ret_idx = 1
    banner_idx = 1
    safe_ret: Path | str | None = None
    if retention_video is not None:
        ret_idx = next_idx
        safe_ret = _prepare_ascii_retention(retention_video)
        ret_ss = retention_start_sec
        if ret_ss is None:
            if retention_random_start:
                dur, _ = probe_banner_media(ffprobe, str(safe_ret))
                if dur > 2.5:
                    ret_ss = round(random.uniform(0.0, max(0.0, dur - 2.0)), 3)
                else:
                    ret_ss = 0.0
            else:
                # По умолчанию залипалка стартует строго с 0:00 и
                # зацикливается с начала (важно для пользовательских файлов).
                ret_ss = 0.0
        if ret_ss is not None and ret_ss > 0:
            args += ["-stream_loop", "-1", "-ss", f"{float(ret_ss):.3f}", "-i", str(safe_ret)]
        else:
            args += ["-stream_loop", "-1", "-i", str(safe_ret)]
        next_idx += 1
    if banner is not None:
        banner_idx = next_idx
        args += _banner_input_args(banner.path, ffprobe, loop=timed_plan is None)
        next_idx += 1

    overlay_idx: int | None = None
    overlay_path: Path | None = None
    if overlay_image_path:
        candidate = _validate_overlay_image_file(overlay_image_path)
        overlay_idx = next_idx
        overlay_path = candidate
        args += ["-i", str(candidate)]
        next_idx += 1

    hf_idx: int | None = None
    if hyperframes_overlay_path:
        hf_candidate = Path(hyperframes_overlay_path)
        try:
            hf_ok = hf_candidate.is_file() and hf_candidate.stat().st_size > 0
        except OSError:
            hf_ok = False
        if hf_ok:
            hf_idx = next_idx
            args += _alpha_overlay_input_args(hf_candidate, ffprobe)
            next_idx += 1

    music_idx: int | None = None
    if music_active and music_path is not None:
        music_idx = next_idx
        args += ["-stream_loop", "-1", "-i", str(music_path)]
        next_idx += 1

    sfx_idx: int | None = None
    if sfx_audio_path and sfx_vol > 0.0:
        sfx_candidate = Path(sfx_audio_path)
        try:
            sfx_exists = sfx_candidate.is_file() and sfx_candidate.stat().st_size > 44
        except OSError:
            sfx_exists = False
        if sfx_exists:
            sfx_idx = next_idx
            args += ["-i", str(sfx_candidate)]
            next_idx += 1

    resolved_key_color = None
    if banner is not None and banner_utils.normalize_bg_mode(banner.key_mode) == "green":
        resolved_key_color = banner.key_color or banner_utils.detect_green_key_color(banner.path, ffmpeg=ffmpeg)

    source_size = (
        probe_video_frame_size(ffprobe, input_path)
        if screen_norm is not None
        or (
            crop_mode in ("split", "webcam_retention", "webcam_blur")
            and split is not None
            and split.region_locked
        )
        else None
    )

    graph = build_filter_complex(
        crop_mode, banner, subtitles, fonts_dir,
        crop_path, split, timed_plan,
        pre_crop=pre_crop,
        retention_video=safe_ret,
        retention_input_idx=ret_idx,
        banner_input_idx=banner_idx,
        banner_key_color=resolved_key_color,
        retention_height_pct=retention_height_pct,
        layout=layout,
        uniquify=plan,
        source_size=source_size,
        overlay_image_path=str(overlay_path) if overlay_path is not None else None,
        overlay_input_idx=overlay_idx,
        overlay_x=overlay_x,
        overlay_y=overlay_y,
        overlay_scale=overlay_scale,
        overlay_start=overlay_start,
        overlay_end=overlay_end,
        hyperframes_overlay_path=str(hf_candidate) if hf_idx is not None else None,
        hyperframes_input_idx=hf_idx,
        screen_region=screen_norm,
        edits=edits,
        text_path=text_path,
    )
    mix_audio = timed_plan is not None and banner is not None and banner_has_audio and not pause_mode
    source_has_audio = bool(has_audio)
    cens_list = normalize_censor_intervals(censor_intervals, segment.duration)
    # Без исходной аудиодорожки запикивать нечего: не ссылаемся на [0:a].
    has_censor = bool(cens_list) and source_has_audio
    a_spec = f"0:a:{int(audio_stream_index)}" if audio_stream_index is not None else "0:a"
    a_spec_opt = f"{a_spec}?"

    # aresample=async=1:first_pts=0 выравнивает старт звука по нулю и
    # подтягивает расхождения PTS после input-seek, из-за которых звук
    # уходил вперёд картинки на последних секундах клипа.
    _async_audio = "aresample=async=1:first_pts=0"

    def _main_audio_filter() -> str:
        base = audio_filter or build_audio_filter(None, segment.duration)
        return f"{base},{_async_audio}"

    # Цензура, пауза и озвучка заданы в исходных секундах. Меняем темп
    # только после сборки дорожки, синхронно с общей видеодорожкой.
    has_sfx = sfx_idx is not None
    main_out_label = "[a_main_mix]" if has_sfx else "[a_out]"
    if music_active:
        audio_out = f",{uniq_af}[a_main_pre]" if uniq_af else "[a_main_pre]"
    else:
        audio_out = f",{uniq_af}{main_out_label}" if uniq_af else main_out_label

    if has_censor:
        cens_out = "[a_cens]" if (mix_audio or pause_mode) else audio_out
        graph += ";" + censor_audio_graph(f"[{a_spec}]{_main_audio_filter()}", cens_out, cens_list, segment.duration)
    if source_has_audio and not has_censor and not pause_mode and not mix_audio and (music_active or has_sfx):
        graph += f";[{a_spec}]{_main_audio_filter()}{audio_out}"
    if pause_mode and timed_plan is not None:
        t_insert = max(0.05, float(timed_plan[0]))
        if has_censor:
            main_a_src = "[a_cens]"
        elif source_has_audio:
            main_af = _main_audio_filter()
            graph += f";[{a_spec}]{main_af}[a_norm]"
            main_a_src = "[a_norm]"
        else:
            # Нет исходного звука (has_audio=False): тишина на длину клипа,
            # чтобы пауза с озвучкой баннера не ссылалась на несуществующий [0:a].
            graph += (
                ";anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{segment.duration:.3f},asetpts=PTS-STARTPTS[a_norm]"
            )
            main_a_src = "[a_norm]"
        graph += (
            f";{main_a_src}aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[a_pre_src][a_post_src]"
            f";[a_pre_src]atrim=0:{t_insert:.3f},asetpts=PTS-STARTPTS[a_seg1]"
            f";[a_post_src]atrim=start={t_insert:.3f},asetpts=PTS-STARTPTS[a_seg3]"
        )
        if banner_has_audio:
            graph += (
                f";[{banner_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={banner_audio_volume:.3f},atrim=0:{banner_dur:.3f},"
                f"apad=whole_dur={banner_dur:.3f},asetpts=PTS-STARTPTS[a_seg2]"
            )
        else:
            graph += (
                f";anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{banner_dur:.3f},asetpts=PTS-STARTPTS[a_seg2]"
            )
        graph += f";[a_seg1][a_seg2][a_seg3]concat=n=3:v=0:a=1{audio_out}"
    elif mix_audio:
        # Основной звук (после loudnorm и возможного запикивания) приглушается на окне вставки,
        # озвучка баннера задерживается на старт и мешается без normalize.
        start_s, end_s = timed_plan
        start_ms = round(start_s * 1000)
        if has_censor:
            duck_chain = f";[a_cens]{build_duck_filter(start_s, end_s, duck_volume)}[a_duck]"
        elif source_has_audio:
            main_af = _main_audio_filter()
            duck_chain = (
                f";[{a_spec}]{main_af},"
                f"{build_duck_filter(start_s, end_s, duck_volume)}[a_duck]"
            )
        else:
            duck_chain = (
                ";anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{segment.duration:.3f},asetpts=PTS-STARTPTS,"
                f"{build_duck_filter(start_s, end_s, duck_volume)}[a_duck]"
            )
        graph += (
            duck_chain
            + f";[{banner_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{end_s - start_s:.3f},asetpts=PTS-STARTPTS,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11,volume={banner_audio_volume:.3f},"
            f"adelay=delays={start_ms}:all=1[a_del]"
            f";[a_duck][a_del]amix=inputs=2:duration=first:dropout_transition=0:"
            f"normalize=0,alimiter=limit=0.95{audio_out}"
        )
    if music_active and music_idx is not None:
        music_chain = (
            f"[{music_idx}:a]aresample=48000,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo"
        )
        if uniq_af:
            music_chain += f",{uniq_af}"
        music_chain += (
            f",atrim=0:{audio_out_duration:.3f},asetpts=PTS-STARTPTS,"
            f"volume={music_vol:.3f}"
        )
        if music_fade:
            music_chain += _music_fade_filter(audio_out_duration)
        has_main_audio = bool(source_has_audio or mix_audio or pause_mode or has_censor)
        if has_main_audio:
            graph += f";{music_chain}[a_music]"
            graph += (
                f";[a_main_pre][a_music]amix=inputs=2:duration=first:"
                f"dropout_transition=2:normalize=0,alimiter=limit=0.95{main_out_label}"
            )
        else:
            # Немой исходник: музыка становится основной аудиодорожкой клипа.
            graph += f";{music_chain}{main_out_label}"
    if sfx_idx is not None:
        # Единая SFX-дорожка клипа уже содержит тишину и звуки в точных
        # таймкодах; мягкий low-pass + плавные фейды + громкость 0.20
        # оставляют её фоновой и не дают перебивать голос.
        sfx_fade_start = max(0.0, audio_out_duration - 0.12)
        sfx_chain = (
            f"[{sfx_idx}:a]aresample=48000,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{audio_out_duration:.3f},asetpts=PTS-STARTPTS,"
            f"lowpass=f=6500,volume={sfx_vol:.3f},"
            f"afade=t=in:st=0:d=0.02,"
            f"afade=t=out:st={sfx_fade_start:.3f}:d=0.12"
        )
        has_main_for_sfx = bool(
            source_has_audio or mix_audio or pause_mode or has_censor or music_active
        )
        if has_main_for_sfx:
            graph += f";{sfx_chain}[a_sfx]"
            graph += (
                f";{main_out_label}[a_sfx]amix=inputs=2:duration=first:"
                "dropout_transition=0:normalize=0,alimiter=limit=0.95[a_out]"
            )
        else:
            graph += f";{sfx_chain}[a_out]"
    mapped_audio_label = bool(music_active or mix_audio or has_censor or pause_mode or has_sfx)
    if edits.speed != 1:
        out_duration /= edits.speed
        if music_active:
            out_duration = min(out_duration, MAX_MUSIC_CLIP_DURATION)
        if mapped_audio_label:
            graph += f";[a_out]atempo={edits.speed:.5f}[a_tempo]"
    args += [
        "-filter_complex", graph,
        "-map", "[vout]",
    ]
    if mapped_audio_label:
        args += ["-map", "[a_tempo]" if edits.speed != 1 else "[a_out]"]
    elif source_has_audio:
        args += ["-map", a_spec_opt]  # звук необязателен (может отсутствовать)
    args += ["-c:v", encoder]
    if encoder == "h264_nvenc":
        args += ["-preset", ffmpeg_preset or "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    elif encoder == "h264_qsv":
        args += ["-global_quality", "22", "-preset", ffmpeg_preset or "medium"]
    elif encoder == "h264_amf":
        args += ["-quality", ffmpeg_preset or "balanced", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]
    else:
        args += ["-preset", ffmpeg_preset or "veryfast", "-crf", "21"]
    if ffmpeg_threads > 0:
        args += ["-threads", str(ffmpeg_threads)]
    output_has_audio = bool(mapped_audio_label or source_has_audio)
    if output_has_audio:
        args += [
            "-c:a", "aac",
            "-b:a", uniquifier.audio_bitrate(plan),
            "-ar", str(uniquifier.sample_rate(plan)),
            "-ac", "2",
        ]
    plain_af = audio_filter or ""
    if uniq_af:
        loud, had_fades = _split_audio_fades(plain_af)
        parts = [p for p in (
            loud,
            uniq_af,
            _audio_fade_filters(audio_out_duration) if had_fades else "",
        ) if p]
        plain_af = ",".join(parts)
    plain_af = f"{plain_af},{_async_audio}" if plain_af else _async_audio
    if source_has_audio and not mapped_audio_label:
        if edits.speed != 1:
            plain_af += f",atempo={edits.speed:.5f}"
        args += ["-af", plain_af]
    args += uniquifier.metadata_args(plan)
    args += [
        "-pix_fmt", "yuv420p",
        # CFR убирает VFR-дыры исходника и замирание последнего кадра, когда
        # звук ещё идёт. -shortest не даёт бесконечной залипалке растянуть
        # клип сверх аудиодорожки.
        "-fps_mode", "cfr",
        "-shortest",
        # Зацикленный баннер бесконечен: -t ограничивает выход длиной клипа (+ пауза мидролла).
        "-t", f"{out_duration:.3f}",
        "-movflags", uniquifier.movflags(plan),
        "-progress", "pipe:1",
        "-y", str(out_path),
    ]
    return args


class Renderer:
    """Запускает FFmpeg и следит за прогрессом; cancel() убивает все процессы.

    Watchdog: если прогресс не двигается дольше max(180, duration*8) секунд,
    процесс считается зависшим и убивается (иначе отмена/сбой висели бы вечно).
    """

    def __init__(
        self,
        register_process: Callable[[subprocess.Popen], None] | None = None,
        unregister_process: Callable[[subprocess.Popen], None] | None = None,
    ) -> None:
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._register_process = register_process
        self._unregister_process = unregister_process

    def cancel(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            runtime.kill_process_tree(proc)

    def render_clip(
        self,
        cmd: list[str],
        duration: float,
        progress: Callable[[float], None] | None = None,
        cancel_event=None,
        below_normal: bool = False,
    ) -> None:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(below_normal=below_normal),
        )
        with self._lock:
            self._procs.add(proc)
        if self._register_process is not None:
            try:
                self._register_process(proc)
            except Exception:
                pass
        start_t = time.monotonic()
        last = start_t
        first_frame_limit = 28.0
        limit = max(180.0, duration * 8.0)
        got_first_frame = False
        stall: list[str] = []

        def watchdog() -> None:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    runtime.kill_process_tree(proc)
                    return
                now = time.monotonic()
                reason = ffmpeg_watchdog_reason(
                    now,
                    last_beat=last,
                    started=start_t,
                    got_first_frame=got_first_frame,
                    first_frame_limit=first_frame_limit,
                    no_progress_limit=limit,
                )
                if reason is not None:
                    stall.append(reason)
                    runtime.kill_process_tree(proc)
                    return
                if cancel_event is not None:
                    if cancel_event.wait(0.25):
                        runtime.kill_process_tree(proc)
                        return
                else:
                    time.sleep(0.5)

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        stderr_chunks: list[str] = []
        progress_keys = _FFMPEG_PROGRESS_PREFIXES
        stderr_text = ""
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_event is not None and cancel_event.is_set():
                    runtime.kill_process_tree(proc)
                    raise CancelledError("Рендер отменён пользователем")
                line = raw_line.strip()
                # Любой frame=/time= — признак жизни, даже при 0.2x на слабом CPU.
                if ffmpeg_progress_beat(line):
                    last = time.monotonic()
                    got_first_frame = True
                if line.startswith("out_time_us="):
                    value = line.split("=", 1)[1]
                    if progress and value.isdigit():
                        progress(min(int(value) / 1_000_000 / max(0.1, duration), 1.0))
                elif line and not line.startswith(progress_keys):
                    stderr_chunks.append(raw_line)
            proc.wait()
            stderr_text = "".join(stderr_chunks)
        finally:
            if proc.poll() is None:
                runtime.kill_process_tree(proc)
            with self._lock:
                self._procs.discard(proc)
            if self._unregister_process is not None:
                try:
                    self._unregister_process(proc)
                except Exception:
                    pass
            if proc.stdout:
                proc.stdout.close()
            watcher.join(timeout=5)
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Рендер отменён пользователем")
        if stall:
            raise RuntimeError(
                extract_ffmpeg_error(
                    stderr_text,
                    returncode=proc.returncode,
                    stalled_reason=stall[0],
                )
            )
        if proc.returncode != 0:
            raise RuntimeError(
                extract_ffmpeg_error(stderr_text, returncode=proc.returncode)
            )


def resolve_banner_window(
    clip_duration: float,
    banner_duration: float,
    local_words: list[tuple[float, float]] | None,
    banner: BannerSettings | None,
    **kwargs,
) -> tuple[tuple[float, float] | None, str]:
    """Определяет окно показа баннера: явную секунду паузы или автовыбор по речи."""
    if banner is not None and banner.pause_video and banner.pause_at_sec is not None:
        max_pause = max(0.2, float(clip_duration) - 0.5)
        t_pause = max(0.2, min(float(banner.pause_at_sec), max_pause))
        b_dur = max(0.2, float(banner_duration or 3.0))
        return (round(t_pause, 3), round(t_pause + b_dur, 3)), "manual"
    return banner_timing.compute_timed_banner_window(
        clip_duration, banner_duration, local_words, **kwargs
    )


_NON_GPU_ERROR_MARKERS = (
    "no such file", "no such filter", "filter_complex", "complex filter",
    "filtergraph", "reinitializing filter", "error initializing filter",
    "cannot find a matching stream", "fontconfig", "font file",
    "unable to open font", "error opening subtitle", "error opening font",
    "error opening input", "error opening output", "error opening file",
    "permission denied", "invalid data found", "moov atom not found",
    "unable to find a suitable output format",
)
_HW_ERROR_MARKERS = (
    "nvenc", "nvidia", "cuda", "amf", "qsv", "onevpl", "mfx", "vaapi",
    "vulkan", "dxva", "d3d11", "gpu", "hardware encoder", "hw encoder",
    "hardware acceleration", "encoder error", "opening encoder",
    "error while opening encoder", "error initializing output stream",
    "unsupported pixel format", "device", "driver", "adapter", "init failed",
    "initialization failed", "failed to initialize", "cannot load",
    "3221225477", "-1073741819", "0xc0000005",
)


def _is_hw_crash_or_access_violation(exc: BaseException) -> bool:
    """Распознаёт Access Violation (3221225477 / 0xC0000005) и ошибки GPU-энкодера."""
    low = str(exc or "").lower()
    return any(
        tok in low
        for tok in (
            "3221225477",
            "-1073741819",
            "0xc0000005",
            "nvenc",
            "amf",
            "qsv",
            "cuda",
            "hwaccel",
        )
    )


def _is_hardware_encoder_error(exc: BaseException, active_encoder: str | None) -> bool:
    """True только для ошибок аппаратного кодировщика/драйвера GPU.

    Ошибки отсутствующего входа, битого filter_complex, ASS/путей и прочие
    не-GPU ошибки FFmpeg должны пробрасываться без переключения на CPU.
    """
    low = str(exc or "").lower()
    if not low:
        return False
    if any(tok in low for tok in _NON_GPU_ERROR_MARKERS):
        return False
    enc = str(active_encoder or "").strip().lower()
    if enc and enc != "libx264" and enc in low:
        return True
    if any(tok in low for tok in _HW_ERROR_MARKERS):
        return True
    return _is_hw_crash_or_access_violation(exc)


def _attempt_render_with_fallback(
    *,
    attempt_fn: Callable[[str, str | None], None],
    active_encoder: str,
    active_preset: str | None,
    state: dict,
    lock: threading.Lock,
    clip_index: int,
    log: Callable[[str], None],
) -> None:
    """Рендерит клип с откатом на CPU libx264 только при ошибке GPU-кодировщика."""
    with lock:
        use_cpu_fallback = state["hw_failed"] or active_encoder == "libx264"
    if use_cpu_fallback:
        attempt_fn("libx264", active_preset if active_encoder == "libx264" else "veryfast")
        return
    try:
        attempt_fn(active_encoder, active_preset)
    except CancelledError:
        raise
    except Exception as hw_exc:
        if not _is_hardware_encoder_error(hw_exc, active_encoder):
            raise
        with lock:
            state["hw_failed"] = True
        if _is_hw_crash_or_access_violation(hw_exc):
            log("Аппаратный кодер вызвал сбой драйвера (0xC0000005) — переключено на стабильный CPU-рендер (libx264)")
        else:
            log(
                f"Клип {clip_index + 1}: аппаратный энкодер {active_encoder} упал "
                f"({str(hw_exc).splitlines()[-1][:120]}), переключаю задачу на libx264…"
            )
        attempt_fn("libx264", "veryfast")


def render_clips(
    ffmpeg: str,
    input_path,
    segments: list[Segment],
    out_dir: Path,
    crop_mode: str,
    encoder: str,
    banner: BannerSettings | None = None,
    subtitle_paths: list[Path] | None = None,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    renderer: Renderer | None = None,
    on_clip_done: Callable[[int, Path], None] | None = None,
    workers: int = 2,
    fonts_dir=None,
    crop_paths: list[dict | None] | None = None,
    split: SplitSettings | None = None,
    clip_sources: list[Path] | None = None,
    banner_mode: str = "loop",
    timed_plans: list[tuple[float, float] | None] | None = None,
    banner_words: list[tuple[float, float]] | None = None,
    duck_volume: float = 0.20,
    banner_audio_volume: float = 1.0,
    ffmpeg_threads: int = 0,
    ffmpeg_preset: str | None = None,
    below_normal: bool = False,
    censor_intervals_list: list[list[tuple[float, float]]] | None = None,
    skip_existing: bool = False,
    pre_crop: str | None = None,
    retention_preset: str | None = None,
    retention_cache_dir: Path | None = None,
    audio_stream_index: int | None = None,
    on_crop_path: Callable[[int, dict | None], None] | None = None,
    measured_loudness_list: list[dict | None] | None = None,
    on_measured_loudness: Callable[[int, dict | None], None] | None = None,
    retention_video: str | None = None,
    retention_height_pct: int = 50,
    retention_videos: list[str] | None = None,
    retention_enabled: bool = True,
    retention_random_start: bool = False,
    uniquify_mode: str = "off",
    uniquify_seed: int | None = None,
    overlay_image_path: str | None = None,
    overlay_x: float = 0.5,
    overlay_y: float = 0.65,
    overlay_scale: float = 0.65,
    overlay_start: float | None = None,
    overlay_end: float | None = None,
    has_audio: bool | None = None,
    music_file: str | None = None,
    music_volume: float = 0.25,
    music_fade_out: bool = True,
    screen_region: tuple[float, float, float, float] | list[float] | None = None,
    hyperframes_enabled: bool = False,
    hyperframes_style: str = "pop",
    hyperframes_hook_style: str = "punch",
    hyperframes_progress_bar: bool = False,
    hyperframes_words: list[list[dict]] | None = None,
    hyperframes_events: list[list[dict]] | None = None,
    hyperframes_hooks: list[str] | None = None,
    hyperframes_hook_duration: float = 3.2,
    hyperframes_sfx_enabled: bool = True,
    hyperframes_sfx_volume: float = 0.20,
    hyperframes_work_dir: Path | None = None,
    on_hyperframes_stats: Callable[[dict], None] | None = None,
    edits: ClipEdits | None = None,
    hyperframes_typography: list[dict] | None = None,
) -> list[Path]:
    """Параллельный рендер клипов; готовые появляются по одному (on_clip_done).

    Ошибка клипа логируется и не валит остальные; если не вышел ни один -
    исключение с причиной. Результат возвращается в порядке таймкодов.
    clip_sources - свой файл на клип (экономный режим стрима: скачанные
    фрагменты); таймкоды сегментов тогда относительны начала фрагмента.
    banner_mode="timed": однократная вставка по плану (timed_plans или расчёт
    по banner_words в шкале исходника); None-план = клип без баннера.
    """
    run_preflight = renderer is None
    renderer = renderer or Renderer()
    log = log or (lambda _msg: None)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
    if not Path(ffprobe).is_file():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    if music_file and paths.resolve_music_path(str(music_file).strip(), must_exist=True) is None:
        log(f"Фоновая музыка «{music_file}» не найдена — рендер без музыки")
        music_file = None
    edits = edits or ClipEdits()
    hf_enabled = bool(hyperframes_enabled)
    if hf_enabled:
        try:
            from core import hyperframes_manager

            if not hyperframes_manager.is_ready():
                log(
                    "Моушн-графика HyperFrames не готова (нужны установленный модуль "
                    "и Edge/Chrome) — рендер с обычными субтитрами"
                )
                hf_enabled = False
        except Exception as exc:
            log(f"Моушн-графика HyperFrames недоступна ({exc}) — обычный рендер")
            hf_enabled = False
    hf_lock = threading.Lock()
    hf_work_root = (
        Path(hyperframes_work_dir)
        if hyperframes_work_dir is not None
        else (paths.TEMP_DIR / "hyperframes")
    )
    if banner is not None:
        bpath = Path(banner.path)
        ext = bpath.suffix.lower()
        if ext in _STATIC_BANNER_IMAGE_EXTS or ext == ".gif":
            if not bpath.is_file():
                log(f"Баннер не найден ({bpath.name}) — рендер без баннера")
                banner = None
        elif ext in _BANNER_VIDEO_EXTS:
            b_dur_check, _b_audio_check = probe_banner_media(ffprobe, str(bpath))
            if b_dur_check <= 0:
                log(f"Баннер повреждён или не читается ({bpath.name}) — рендер без баннера")
                banner = None
        elif not bpath.is_file():
            log(f"Баннер не найден ({bpath.name}) — рендер без баннера")
            banner = None
    banner_duration, banner_has_audio = 0.0, False
    plans: list[tuple[float, float] | None] = []
    if banner is not None and banner_mode == "timed":
        banner_duration, banner_has_audio = probe_banner_media(ffprobe, banner.path)
        if banner_duration <= 0:
            # Статичный PNG/WebP/JPG не имеет длительности: для окна показа
            # используем 3 секунды, иначе enable='between(t,t,t)' не показал бы баннер.
            banner_duration = 3.0
        for segment in segments:
            if timed_plans is not None:
                plans.append(timed_plans[len(plans)])
                continue
            local_words = None
            if banner_words:
                local_words = [(w[0] - segment.start, w[1] - segment.start)
                               for w in banner_words
                               if w[0] < segment.end and w[1] > segment.start]
            window, reason = resolve_banner_window(
                segment.duration, banner_duration, local_words, banner)
            if window is None:
                log(f"Клип {len(plans) + 1}: вставка пропущена ({reason})")
            plans.append(window)
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Рендер отменён пользователем")
    active_encoder = encoder
    active_preset = ffmpeg_preset
    if active_encoder != "libx264" and len(segments) > 0 and run_preflight:
        if not preflight_hardware_encoder(ffmpeg, active_encoder, active_preset):
            log(f"Pre-flight тест {active_encoder} не прошёл — переключаю всю задачу на libx264")
            active_encoder = "libx264"
            active_preset = "veryfast"

    retention_video_path: Path | None = None
    # Явно выключенная залипалка и режимы без нижней зоны не должны тянуть
    # старые поля конфига в рендер.
    retention_preset, retention_videos, retention_video = resolve_retention_settings(
        crop_mode,
        enabled=retention_enabled,
        preset=retention_preset,
        videos=retention_videos,
        video=retention_video,
    )
    max_seg_dur = max((s.duration for s in segments), default=30.0)
    if crop_mode in ("split", "webcam_retention") and split is not None and split.region_locked:
        _, zone_h = split_heights(split.cam_pct)
    else:
        _, zone_h = full_retention_heights(int(retention_height_pct))

    def _render_preset_clip(preset_id: str) -> Path:
        """Готовит (и кэширует) базовую залипалку под высоту нижней зоны."""
        return retention_bg.ensure_retention_clip(
            preset_id,
            min_duration=max_seg_dur,
            ffmpeg=ffmpeg,
            width=WIDTH,
            height=zone_h,
            encoder=active_encoder,
            cache_dir=retention_cache_dir,
            cancel_event=cancel_event,
            log=log,
        )

    if retention_preset:
        # Раньше здесь стояло `crop_mode != "full_retention"`, из-за чего в режиме
        # «Фулл + Залипалка» базовая залипалка вообще не попадала в рендер.
        retention_video_path = _render_preset_clip(retention_preset)

    # Для h264_amf строго 1 воркер (драйвер AMD вешается при 2+ потоках).
    if active_encoder == "h264_amf":
        eff_workers = 1
    elif active_encoder in ("h264_qsv", "h264_nvenc"):
        eff_workers = max(1, min(int(workers or 1), 2))
    else:
        eff_workers = max(1, min(int(workers or 1), 2))

    total = len(segments)
    shuffled_ret_pool = (
        resolve_retention_videos_pool(
            retention_videos, shuffle=True, preset_renderer=_render_preset_clip
        )
        if retention_videos
        else None
    )
    results: dict[int, Path] = {}
    errors: list[str] = []
    state = {"done": 0, "cancelled": False, "hw_failed": False}
    probe_cache: dict[Path, tuple[bool, bool]] = {}
    probe_locks: dict[Path, threading.Lock] = {}
    lock = threading.Lock()
    uniq_mode = uniquifier.normalize_mode(uniquify_mode)
    uniq_base_seed = uniquify_seed
    if uniq_mode != "off" and uniq_base_seed is None:
        uniq_base_seed = random.randrange(1_000_000)

    def work(index: int, segment: Segment) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Рендер отменён пользователем")
        out_path = out_dir / f"clip_{index + 1:03d}.mp4"
        if skip_existing and out_path.is_file() and out_path.stat().st_size > 10000:
            log(f"Чекпоинт: {out_path.name} уже готов, пропускаю рендер")
            with lock:
                results[index] = out_path
                state["done"] += 1
                done = state["done"]
            if on_clip_done:
                on_clip_done(index, out_path)
            if progress:
                progress(done / total)
            return
        log(
            f"Клип {index + 1}/{total}: {format_ts(segment.start)} - {format_ts(segment.end)} "
            f"({segment.duration:.1f} сек)"
        )
        uniq_plan = uniquifier.make_plan(
            uniq_mode,
            segment.duration,
            seed=(uniq_base_seed + index) if uniq_base_seed is not None else None,
        )
        if uniq_plan is not None:
            log(uniquifier.log_line(uniq_plan))
        source = Path(clip_sources[index]) if clip_sources else Path(input_path)
        ffprobe_bin = ffprobe
        # Отдельная блокировка: два воркера одного файла не запускают
        # одинаковые ffprobe параллельно и не задерживают отмену через lock.
        with lock:
            probe_lock = probe_locks.setdefault(source, threading.Lock())
        with probe_lock:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Рендер отменён пользователем")
            if source not in probe_cache:
                audio_ok = bool(has_audio) if has_audio is not None else has_audio_stream(
                    ffprobe_bin, source, audio_stream_index
                )
                if not source.is_file():
                    video_ok = (not run_preflight) or has_video_stream(
                        ffprobe_bin, source, cancel_event=cancel_event
                    )
                else:
                    video_ok = has_video_stream(
                        ffprobe_bin, source, cancel_event=cancel_event
                    )
                probe_cache[source] = audio_ok, video_ok
            source_has_audio, source_has_video = probe_cache[source]
        if not source_has_video:
            raise RuntimeError(
                "Скачанный файл не содержит видеодорожки (видеопотока) "
                "(возможно, Twitch/сайт отдал только аудио). "
                f"Попробуйте другой формат или перекачайте источник. ({source.name})"
            )
        path = crop_paths[index] if (crop_paths and index < len(crop_paths)) else None
        if crop_mode == "auto" and path is None:
            try:
                path = reframe.build_crop_path(source, segment.start, segment.end, log=log)
            except CancelledError:
                raise
            except Exception as exc:
                # Сбой детектора лиц никогда не роняет клип: безопасный кроп по центру.
                log(f"Умный кроп недоступен ({exc}) — безопасный кроп по центру")
                path = None
            if on_crop_path is not None:
                on_crop_path(index, path)
        mode_i, path_i = resolve_crop_mode(crop_mode, path)
        if crop_mode == "auto" and mode_i != "auto":
            log(f"Клип {index + 1}: умный кроп откатился на '{mode_i}' (лиц нет или мало)")
        banner_i = banner
        plan_i = None
        if banner is not None and banner_mode == "timed":
            plan_i = plans[index]
            if plan_i is None:
                banner_i = None  # вставка не помещается по правилам партнёрки
        render_segment = segment
        if music_file:
            music_pause = _pause_duration(banner_i, plan_i)
            music_speed = uniq_plan.speed if uniq_plan is not None and uniq_plan.active else 1.0
            music_limit = music_max_source_duration(music_speed, music_pause)
            if segment.duration > music_limit + 1e-6:
                render_segment = Segment(segment.start, round(segment.start + music_limit, 3))
                if uniq_plan is not None and uniq_plan.active:
                    uniq_plan = replace(uniq_plan, source_duration=render_segment.duration)
                log(
                    f"Клип {index + 1}: фоновая музыка — длительность ограничена до "
                    f"{music_limit:.1f} с (итог не больше {MAX_MUSIC_CLIP_DURATION:.0f} с)"
                )
        cached_m = (
            measured_loudness_list[index]
            if (measured_loudness_list is not None and index < len(measured_loudness_list))
            else None
        )
        if not source_has_audio:
            measured = None
        elif cached_m is not None:
            measured = cached_m
        else:
            measured = measure_loudness(
                ffmpeg, source, render_segment,
                audio_stream_index=audio_stream_index,
                cancel_event=cancel_event,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Рендер отменён пользователем")
            if on_measured_loudness is not None:
                on_measured_loudness(index, measured)
        audio_filter = build_audio_filter(measured, render_segment.duration)
        hf_overlay_path: Path | None = None
        hf_clip_dir: Path | None = None
        sfx_path: Path | None = None
        if hf_enabled:

            def _emit_hf_stat(stat: dict) -> None:
                if on_hyperframes_stats is None:
                    return
                try:
                    on_hyperframes_stats(stat)
                except Exception:
                    pass

            hf_started = time.monotonic()
            hf_rendered_dur = float(render_segment.duration)
            hf_res: dict | None = None
            try:
                from core import hyperframes_renderer

                raw_hf_words: list[dict] = []
                if hyperframes_words and index < len(hyperframes_words):
                    raw_hf_words = list(hyperframes_words[index] or [])
                raw_hf_events: list[dict] = []
                if hyperframes_events and index < len(hyperframes_events):
                    raw_hf_events = list(hyperframes_events[index] or [])
                hf_hook = ""
                if hyperframes_hooks and index < len(hyperframes_hooks):
                    hf_hook = str(hyperframes_hooks[index] or "")
                pause_window = (
                    plan_i
                    if (
                        banner_i is not None
                        and plan_i is not None
                        and getattr(banner_i, "pause_video", False)
                    )
                    else None
                )
                timeline_plan = _timeline_plan(uniq_plan, _pause_duration(banner_i, plan_i))
                plan_active = bool(timeline_plan is not None and timeline_plan.active)
                mapped_hf = hyperframes_renderer.map_clip_timeline(
                    raw_hf_words,
                    raw_hf_events,
                    clip_duration=render_segment.duration,
                    pause_window=pause_window,
                    trim_start=timeline_plan.trim_start if plan_active and timeline_plan else 0.0,
                    trim_end=timeline_plan.trim_end if plan_active and timeline_plan else 0.0,
                    speed=timeline_plan.speed if plan_active and timeline_plan else 1.0,
                    plan_active=plan_active,
                    music_active=bool(music_file),
                )
                hf_rendered_dur = float(mapped_hf["duration"])
                hf_clip_dir = hf_work_root / f"clip_{index + 1:03d}_{uuid.uuid4().hex[:8]}"
                hf_clip_dir.mkdir(parents=True, exist_ok=True)
                with hf_lock:
                    if cancel_event is not None and cancel_event.is_set():
                        raise CancelledError("Рендер отменён пользователем")
                    typography = dict(edits.typography or {})
                    if hyperframes_typography and index < len(hyperframes_typography):
                        typography.update(hyperframes_typography[index])
                    if split and crop_mode in ("split", "webcam_retention", "webcam_blur"):
                        typography.update(cam_top=split.cam_top, cam_pct=split.cam_pct)
                    # Передаём композиции геометрию кадра, чтобы оверлеи не
                    # занимали полосу баннера и область вебки в split-режиме.
                    frame_geometry: dict[str, Any] = {}
                    if banner is not None:
                        banner_position = str(getattr(banner, "position", "center") or "center").lower()
                        banner_y = {"top": 18.0, "center": 42.0, "bottom": 78.0}.get(banner_position, 42.0)
                        frame_geometry.update(
                            banner_enabled=True,
                            banner_y_pct=banner_y,
                            banner_height_pct=max(6.0, min(18.0, float(getattr(banner, "scale_pct", 60) or 60) * 0.12)),
                        )
                    if split and crop_mode in ("split", "webcam_retention", "webcam_blur"):
                        face_h = max(25.0, min(50.0, float(getattr(split, "cam_pct", 35) or 35)))
                        face_y = face_h / 2 if bool(getattr(split, "cam_top", True)) else 100.0 - face_h / 2
                        frame_geometry.update(face_enabled=True, split=True, face_y_pct=face_y, face_height_pct=face_h)
                    hf_res = hyperframes_renderer.render_overlay(
                        out_dir=hf_clip_dir,
                        duration=hf_rendered_dur,
                        fps=_RENDER_FPS,
                        typography=typography,
                        style=hyperframes_style,
                        hook_style=hyperframes_hook_style,
                        words=mapped_hf["words"],
                        events=mapped_hf["events"],
                        hook_text=hf_hook,
                        hook_duration=hyperframes_hook_duration,
                        progress_bar=hyperframes_progress_bar,
                        frame_geometry=frame_geometry,
                        cancel_event=cancel_event,
                        ffmpeg=ffmpeg,
                        ffprobe=ffprobe_bin,
                        log=log,
                    )
                if hf_res.get("ok") and Path(str(hf_res.get("path") or "")).is_file():
                    hf_overlay_path = Path(str(hf_res["path"]))
                elif not hf_res.get("skipped"):
                    log(
                        f"Клип {index + 1}: HyperFrames-оверлей не создан — "
                        "рендер с обычными субтитрами"
                    )
                if hf_overlay_path is not None and hyperframes_sfx_enabled:
                    try:
                        hook_info: dict[str, Any] | None = None
                        if hf_hook.strip():
                            h_dur = max(
                                2.5,
                                min(3.5, float(hyperframes_hook_duration or 3.2)),
                            )
                            h_dur = min(h_dur, float(hf_rendered_dur))
                            if h_dur >= 0.5:
                                hook_info = {"start_sec": 0.0, "duration_sec": h_dur}
                        sfx_cues = hyperframes_sfx.build_sfx_cues(
                            hook_info,
                            (hf_res.get("manifest") or {}).get("overlay_events", mapped_hf.get("events")) or [],
                            clip_duration=float(hf_rendered_dur),
                            hook_style=hyperframes_hook_style,
                        )
                        if (
                            sfx_cues
                            and hyperframes_sfx.normalize_sfx_volume(hyperframes_sfx_volume) > 0.0
                        ):
                            sfx_target = out_dir / (
                                f".sfx_{index + 1:03d}_{uuid.uuid4().hex[:8]}.wav"
                            )
                            sfx_meta = hyperframes_sfx.write_sfx_track(
                                sfx_cues, float(hf_rendered_dur), sfx_target
                            )
                            if sfx_meta.get("path"):
                                sfx_path = Path(str(sfx_meta["path"]))
                    except Exception as sfx_exc:  # noqa: BLE001 - SFX не должен ломать рендер
                        log(
                            f"Клип {index + 1}: SFX пропущены "
                            f"({str(sfx_exc)[:120]})"
                        )
                        sfx_path = None
                hf_elapsed = max(0.0, time.monotonic() - hf_started)
                hint = hf_res.get("slow_motion_hint")
                stat = {
                    "clip_index": index + 1,
                    "hf_render_sec": round(float(hf_res.get("hf_render_sec", hf_elapsed) or 0.0), 2),
                    "clip_dur": round(hf_rendered_dur, 2),
                    "hf_render_ratio": round(hf_elapsed / max(0.1, hf_rendered_dur), 2),
                    "slow": bool(hint),
                    "timed_out": bool(hf_res.get("timed_out")),
                    "fallback": hf_overlay_path is None and not bool(hf_res.get("skipped")),
                    "skipped": bool(hf_res.get("skipped")),
                    "slow_motion_hint": hint,
                }
                if hint:
                    log(f"Клип {index + 1}: {hint.get('message')}")
                _emit_hf_stat(stat)
            except CancelledError:
                if hf_clip_dir is not None:
                    shutil.rmtree(hf_clip_dir, ignore_errors=True)
                raise
            except Exception as exc:
                log(
                    f"Клип {index + 1}: моушн-графика не применена "
                    f"({str(exc)[:160]}) — рендер с обычными субтитрами"
                )
                hf_overlay_path = None
                hf_elapsed = max(0.0, time.monotonic() - hf_started)
                try:
                    from core import hyperframes_renderer

                    hint = hyperframes_renderer.make_slow_motion_hint(
                        hf_elapsed, hf_rendered_dur
                    )
                    stat = {
                        "clip_index": index + 1,
                        "hf_render_sec": round(hf_elapsed, 2),
                        "clip_dur": round(hf_rendered_dur, 2),
                        "hf_render_ratio": round(hf_elapsed / max(0.1, hf_rendered_dur), 2),
                        "slow": bool(hint),
                        "timed_out": False,
                        "fallback": True,
                        "skipped": False,
                        "slow_motion_hint": hint,
                    }
                    if hint:
                        log(f"Клип {index + 1}: {hint.get('message')}")
                    _emit_hf_stat(stat)
                except Exception:
                    pass
        # Staged-файл рядом с выходом: при сбое старый MP4 остаётся доступен.
        # Отменённый воркер ещё может удалять свой файл при старте повторного рендера.
        staged = out_dir / f".staged_{index + 1:03d}_{uuid.uuid4().hex[:10]}.mp4"

        def clip_progress(f: float) -> None:
            if progress:
                with lock:
                    done = state["done"]
                progress(min((done + f) / total, 1.0))

        def _attempt_render(enc_name: str, preset_name: str | None) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Рендер отменён пользователем")
            cens_i = censor_intervals_list[index] if censor_intervals_list else None
            raw_sub = subtitle_paths[index] if subtitle_paths else None
            uniq_sub: Path | None = None
            titles = titles_tmp = safe_titles = None
            tmp_sub_cleanup: Path | None = None
            try:
                if hf_overlay_path is not None:
                    # Кинетические субтитры/хук HyperFrames уже в прозрачном слое:
                    # стандартный ASS-фильтр автоматически отключается.
                    safe_sub = None
                    safe_fonts = None
                else:
                    if uniq_plan is not None and uniq_plan.active and raw_sub is not None:
                        uniq_sub = out_dir / f".uniq_sub_{index:03d}_{uuid.uuid4().hex[:6]}.ass"
                        ass_plan = _timeline_plan(uniq_plan, _pause_duration(banner_i, plan_i))
                        uniquifier.adjust_ass_file(raw_sub, ass_plan, uniq_sub)
                    safe_sub, tmp_sub_cleanup = _prepare_ascii_subtitle(uniq_sub or raw_sub)
                    safe_fonts = _safe_ascii_fonts_dir(fonts_dir)
                if edits.text_layers:
                    titles = out_dir / f".titles_{uuid.uuid4().hex}.ass"
                    pause = plan_i if _pause_duration(banner_i, plan_i) else None
                    titles.write_text(text_ass(edits.text_layers, render_segment.duration, pause), encoding="utf-8-sig")
                    safe_titles, titles_tmp = _prepare_ascii_subtitle(titles)
                    safe_fonts = _safe_ascii_fonts_dir(fonts_dir or runtime.fonts_dir())
                # Пользовательский мультивыбор приоритетнее одиночного пресета
                # во всех режимах, а не только в full_retention.
                clip_ret_video = resolve_retention_video_for_clip(
                    retention_video,
                    retention_videos,
                    clip_index=index,
                    shuffled_pool=shuffled_ret_pool,
                ) or retention_video_path
                if mode_i == "full_retention" and clip_ret_video is None:
                    log(f"Клип {index + 1}: видео-залипалка не найдена — откат на размытый фон")
                cmd = build_command(
                    ffmpeg, source, render_segment, staged, mode_i, enc_name, banner_i,
                    edits=edits, text_path=safe_titles,
                    subtitles=safe_sub,
                    audio_filter=audio_filter, fonts_dir=safe_fonts, crop_path=path_i,
                    split=split, timed_plan=plan_i, banner_has_audio=banner_has_audio,
                    duck_volume=duck_volume, banner_audio_volume=banner_audio_volume,
                    ffmpeg_threads=ffmpeg_threads, ffmpeg_preset=preset_name,
                    censor_intervals=cens_i,
                    pre_crop=pre_crop,
                    retention_video=clip_ret_video,
                    audio_stream_index=audio_stream_index,
                    retention_height_pct=retention_height_pct,
                    retention_random_start=retention_random_start,
                    uniquify_plan=uniq_plan,
                    overlay_image_path=overlay_image_path,
                    overlay_x=overlay_x,
                    overlay_y=overlay_y,
                    overlay_scale=overlay_scale,
                    overlay_start=overlay_start,
                    overlay_end=overlay_end,
                    has_audio=source_has_audio,
                    music_file=music_file,
                    music_volume=music_volume,
                    music_fade_out=music_fade_out,
                    hyperframes_overlay_path=(
                        str(hf_overlay_path) if hf_overlay_path is not None else None
                    ),
                    screen_region=screen_region,
                    sfx_audio_path=str(sfx_path) if sfx_path is not None else None,
                    sfx_volume=hyperframes_sfx_volume,
                )
                renderer.render_clip(
                    cmd, render_segment.duration, progress=clip_progress,
                    cancel_event=cancel_event, below_normal=below_normal,
                )
                if not staged.is_file() or staged.stat().st_size < 10000:
                    raise RuntimeError("FFmpeg вернул пустой или неполный файл")
            except BaseException:
                safe_unlink(staged)
                raise
            finally:
                for tmp in (titles, titles_tmp):
                    if tmp is not None:
                        safe_unlink(tmp)
                if tmp_sub_cleanup is not None:
                    safe_unlink(tmp_sub_cleanup)
                if uniq_sub is not None:
                    safe_unlink(uniq_sub)

        try:
            try:
                _attempt_render_with_fallback(
                    attempt_fn=_attempt_render,
                    active_encoder=active_encoder,
                    active_preset=active_preset,
                    state=state,
                    lock=lock,
                    clip_index=index,
                    log=log,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise CancelledError("Рендер отменён пользователем")
                finalize_clip(staged, out_path)
            except BaseException:
                safe_unlink(staged)
                raise
        finally:
            if hf_clip_dir is not None:
                shutil.rmtree(hf_clip_dir, ignore_errors=True)
            if sfx_path is not None:
                safe_unlink(sfx_path)
        with lock:
            results[index] = out_path
            state["done"] += 1
            done = state["done"]
        log(f"Готово: {out_path.name} ({done}/{total})")
        if on_clip_done:
            on_clip_done(index, out_path)
        if progress:
            progress(done / total)

    pool = ThreadPoolExecutor(max_workers=max(1, min(eff_workers, total)))
    futures = [pool.submit(work, i, s) for i, s in enumerate(segments)]
    pending = set(futures)
    cancelled = bool(cancel_event is not None and cancel_event.is_set())
    try:
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                with lock:
                    state["cancelled"] = True
                cancelled = True
                break
            done, pending = wait(
                pending, timeout=0.1, return_when=FIRST_COMPLETED
            )
            for future in done:
                if future.cancelled():
                    continue
                try:
                    future.result()
                except CancelledError:
                    with lock:
                        state["cancelled"] = True
                    cancelled = True
                    renderer.cancel()
                except FutureCancelledError:
                    continue
                except Exception as exc:
                    with lock:
                        errors.append(str(exc))
                    log(f"Клип не удался: {str(exc)[:300]}")
            if cancelled or state["cancelled"]:
                break
    finally:
        if cancelled or state["cancelled"] or (
            cancel_event is not None and cancel_event.is_set()
        ):
            for future in futures:
                future.cancel()
            renderer.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
        else:
            pool.shutdown(wait=True)
    if state["cancelled"] or (cancel_event is not None and cancel_event.is_set()):
        raise CancelledError("Рендер отменён пользователем")
    if not results:
        raise RuntimeError("Не удалось отрендерить ни одного клипа: "
                           + (errors[0][:300] if errors else "пустой список"))
    return [results[i] for i in sorted(results)]
