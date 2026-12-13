"""Утилиты для качественного удаления фона баннеров и автоопределения оттенка."""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from utils.system_check import run_hidden

DEFAULT_GREEN_HEX = "0x00B140"
_HEX_COLOR_RE = re.compile(r"^(?:#|0x|0X)?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?$")


def normalize_key_color(value: str | None, default: str = DEFAULT_GREEN_HEX) -> str:
    """Приводит цвет хромакея к виду FFmpeg 0xRRGGBB.

    Понимает ``#00B140``, ``00B140``, ``0x00b140`` и ``0X00B140``.
    Неизвестное значение заменяется на безопасный зелёный по умолчанию.
    """
    raw = str(value or "").strip()
    if not raw:
        return default
    match = _HEX_COLOR_RE.match(raw)
    if not match:
        return default
    return f"0x{match.group(1).upper()}"


def normalize_bg_mode(mode: str | None) -> str:
    raw = str(mode or "none").strip().lower()
    if raw in ("off", "none", ""):
        return "none"
    if raw in ("green", "black", "black_screen"):
        return raw
    return "none"


def _median_rgb_from_corners_bgr(img_bgr) -> tuple[int, int, int] | None:
    import cv2
    import numpy as np

    if img_bgr is None or img_bgr.size == 0:
        return None
    h, w = img_bgr.shape[:2]
    if h < 4 or w < 4:
        return None
    pw = max(2, min(20, w // 8))
    ph = max(2, min(20, h // 8))
    patches = [
        img_bgr[0:ph, 0:pw],
        img_bgr[0:ph, w - pw : w],
        img_bgr[h - ph : h, 0:pw],
        img_bgr[h - ph : h, w - pw : w],
    ]
    samples = np.concatenate([p.reshape(-1, 3) for p in patches], axis=0)
    med_bgr = np.median(samples, axis=0).astype(np.uint8)
    hsv = cv2.cvtColor(med_bgr.reshape(1, 1, 3), cv2.COLOR_BGR2HSV)[0, 0]
    h_val, s_val, v_val = int(hsv[0]), int(hsv[1]), int(hsv[2])
    # Зелёный диапазон в OpenCV HSV: H in [35, 95], S >= 40, V >= 40
    if 35 <= h_val <= 95 and s_val >= 40 and v_val >= 40:
        b, g, r = int(med_bgr[0]), int(med_bgr[1]), int(med_bgr[2])
        return r, g, b
    return None


def detect_green_key_color(media_path: str | Path, ffmpeg: str = "ffmpeg") -> str:
    """Определяет медианный цвет зелёного фона по 4 углам первого кадра баннера.

    Работает с кириллическими путями. Если углы не зелёные — fallback на 0x00B140.
    """
    p = Path(media_path)
    if not p.is_file():
        return DEFAULT_GREEN_HEX

    try:
        import cv2
        import numpy as np

        ext = p.suffix.lower()
        if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            data = np.fromfile(str(p), dtype=np.uint8)
            img = cv2.imdecode(data, cv2.IMREAD_COLOR)
            rgb = _median_rgb_from_corners_bgr(img)
            if rgb is not None:
                return f"0x{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
            return DEFAULT_GREEN_HEX

        # Видео: извлекаем 1 кадр через ffmpeg в pipe PNG (безопасно для кириллицы)
        proc = run_hidden(
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(p),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            capture_output=True,
            timeout=15.0,
        )
        if proc.returncode == 0 and proc.stdout:
            arr = np.frombuffer(proc.stdout, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            rgb = _median_rgb_from_corners_bgr(img)
            if rgb is not None:
                return f"0x{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
    except Exception:
        pass
    return DEFAULT_GREEN_HEX


def build_banner_key_filter(
    bg_mode: str | None,
    *,
    key_color: str = DEFAULT_GREEN_HEX,
    similarity: float = 0.22,
    blend: float = 0.08,
) -> str:
    """Собирает качественную цепочку фильтров FFmpeg для удаления фона баннера."""
    mode = normalize_bg_mode(bg_mode)
    if mode == "none":
        return ""

    sim = max(0.01, min(0.80, float(similarity)))
    bld = max(0.0, min(0.50, float(blend)))

    if mode == "green":
        # colorkey работает в RGB и сохраняет альфу. Вызывающий код обязан
        # поставить format=rgba до ключа и после него, чтобы scale/overlay не
        # пересэмплировали картинку в YUV и не потеряли прозрачность.
        color = normalize_key_color(key_color)
        return f"colorkey={color}:{sim:.3f}:{bld:.3f}"

    if mode == "black":
        return f"format=yuva420p,lumakey=threshold={sim:.3f}:tolerance={bld:.3f}"

    if mode == "black_screen":
        # Мягкий fade чёрного фона с сохранением свечения (screen-эффект)
        thr = max(0.01, min(0.30, round(sim * 0.14, 3)))
        tol = max(0.02, min(0.45, round(sim * 0.45, 3)))
        soft = max(0.10, min(0.65, round(bld + 0.27, 3)))
        return f"format=yuva420p,lumakey=threshold={thr:.3f}:tolerance={tol:.3f}:softness={soft:.3f}"

    return ""


def shift_word_timestamps_for_pause(
    words: Iterable[dict],
    insert_at: float,
    pause_dur: float,
) -> list[dict]:
    """Сдвигает слова субтитров, идущие после точки вставки баннера t_insert, на +pause_dur."""
    if pause_dur <= 0:
        return [dict(w) for w in words]
    shifted: list[dict] = []
    for w in words:
        item = dict(w)
        s = float(item.get("start", 0.0))
        e = float(item.get("end", s))
        if s >= insert_at:
            item["start"] = round(s + pause_dur, 3)
            item["end"] = round(e + pause_dur, 3)
        elif e > insert_at:
            # Слово пересекает границу вставки: обрезаем до insert_at
            item["end"] = round(max(s + 0.05, insert_at), 3)
        shifted.append(item)
    return shifted


def probe_banner_dimensions(ffprobe: str, path: str | Path) -> tuple[int, int]:
    """Возвращает (width, height) баннера через PIL (для изображений) или ffprobe."""
    p = Path(path)
    if not p.is_file():
        return 0, 0
    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
        try:
            from PIL import Image

            with Image.open(p) as im:
                return int(im.width), int(im.height)
        except Exception:
            pass
    try:
        proc = run_hidden(
            [
                ffprobe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=p=0:s=x",
                str(p),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        )
        raw = (proc.stdout or "").strip().splitlines()[0]
        if "x" in raw:
            a, b = raw.split("x", 1)
            return int(a), int(b)
    except Exception:
        pass
    return 0, 0


def render_banner_preview_png(
    banner_path: str | Path,
    ffmpeg: str,
    ffprobe: str,
    *,
    bg_mode: str = "green",
    similarity: float = 0.22,
    blend: float = 0.08,
    duration: float | None = None,
) -> bytes:
    """Рендерит прозрачный PNG-кадр баннера через тот же FFmpeg-фильтр удаления фона."""
    p = Path(banner_path)
    if not p.is_file():
        raise FileNotFoundError(f"Баннер не найден: {banner_path}")
    mode = normalize_bg_mode(bg_mode)
    ext = p.suffix.lower()
    is_video = ext in (".mp4", ".webm", ".mov", ".mkv", ".avi", ".gif")

    seek_args: list[str] = []
    if is_video:
        dur = float(duration or 0.0)
        if dur <= 0.0 and ext != ".gif":
            try:
                from core import processor as _proc

                dur, _ = _proc.probe_banner_media(ffprobe, str(p))
            except Exception:
                dur = 0.0
        if dur > 0.4:
            seek_ts = max(0.1, round(dur * 0.35, 3))
            seek_args = ["-ss", f"{seek_ts:.3f}"]

    key_color = detect_green_key_color(p, ffmpeg=ffmpeg) if mode == "green" else DEFAULT_GREEN_HEX
    key_filter = build_banner_key_filter(
        mode,
        key_color=key_color,
        similarity=similarity,
        blend=blend,
    )
    vf = "format=rgba"
    if key_filter:
        vf = f"{vf},{key_filter},format=rgba"

    cmd = [
        ffmpeg,
        "-y",
        "-nostdin",
        "-v", "error",
        *seek_args,
        "-i", str(p),
        "-frames:v", "1",
        "-vf", vf,
        "-f", "image2pipe",
        "-vcodec", "png",
        "pipe:1",
    ]
    proc = run_hidden(cmd, capture_output=True, timeout=20.0)
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg не смог построить превью баннера: {err[:240]}")
    return proc.stdout
