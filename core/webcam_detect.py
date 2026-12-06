"""Локальный автопоиск веб-камеры стримера (OpenCV + YuNet) без облачного ИИ.

Алгоритм:
1. Прогон 1–5 кадров через YuNet (переиспользуется загрузчик из core.reframe).
2. Кластеризация лиц между кадрами: отсев мелькающих NPC и режима Just Chatting.
3. Поиск чёткой рамки вебки (медианный кадр + Sobel X/Y) с fallback на
   пропорциональные отступы вокруг лица для хромакея / вебки без рамки.
"""
from __future__ import annotations

import math
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import numpy as np

from core import ai, downloader, reframe, runtime, splitter
from utils.system_check import _find_binary, run_hidden

MAX_PROBE_WIDTH = 960
CLUSTER_DIST = 0.08
BORDER_MIN_SCORE = 45.0
EDGE_SNAP_BORDER = 0.04
EDGE_SNAP_PAD = 0.05


def _resize_for_probe(frame: np.ndarray, max_width: int = MAX_PROBE_WIDTH) -> np.ndarray:
    import cv2

    h, w = frame.shape[:2]
    if w <= max_width or w <= 0 or h <= 0:
        return frame
    new_h = max(2, int(round(h * max_width / w)))
    return cv2.resize(frame, (max_width, new_h), interpolation=cv2.INTER_AREA)


def _detect_normalized_faces(frames: list[np.ndarray]) -> list[list[dict]]:
    """Возвращает нормализованные лица по каждому кадру: {fx, fy, fw, fh, cx, cy, score}."""
    detector = reframe._make_detector()
    per_frame: list[list[dict]] = []
    for frame in frames:
        small = _resize_for_probe(frame)
        sh, sw = small.shape[:2]
        raw_faces = reframe._detect(detector, small)
        normed: list[dict] = []
        for f in raw_faces:
            fw = max(0.0, float(f["w"]) / sw)
            fh = max(0.0, float(f["h"]) / sh)
            cx = float(f["cx"]) / sw
            cy = float(f["cy"]) / sh
            fx = max(0.0, min(1.0 - fw, cx - fw / 2.0))
            fy = max(0.0, min(1.0 - fh, cy - fh / 2.0))
            normed.append({
                "fx": fx, "fy": fy, "fw": fw, "fh": fh,
                "cx": cx, "cy": cy, "score": float(f.get("score", 1.0)),
            })
        per_frame.append(normed)
    return per_frame


def _pick_streamer_cluster(
    per_frame_faces: list[list[dict]], num_frames: int
) -> list[dict] | None:
    """Группирует лица в кластеры по близости центра и отбрасывает случайных NPC."""
    clusters: list[dict] = []  # {"items": list[(frame_idx, face)], "cx": float, "cy": float}
    for f_idx, faces in enumerate(per_frame_faces):
        for face in faces:
            best_cluster = None
            best_dist = CLUSTER_DIST
            for cl in clusters:
                if any(idx == f_idx for idx, _ in cl["items"]):
                    continue
                dist = math.hypot(face["cx"] - cl["cx"], face["cy"] - cl["cy"])
                if dist <= best_dist:
                    best_dist = dist
                    best_cluster = cl
            if best_cluster is None:
                clusters.append({
                    "items": [(f_idx, face)],
                    "cx": face["cx"],
                    "cy": face["cy"],
                })
            else:
                best_cluster["items"].append((f_idx, face))
                best_cluster["cx"] = float(np.mean([it[1]["cx"] for it in best_cluster["items"]]))
                best_cluster["cy"] = float(np.mean([it[1]["cy"] for it in best_cluster["items"]]))

    if not clusters:
        return None
    if num_frames >= 2:
        clusters = [cl for cl in clusters if len({idx for idx, _ in cl["items"]}) >= 2]
        if not clusters:
            return None

    def rank_key(cl: dict) -> tuple[int, float, float]:
        frame_hits = len({idx for idx, _ in cl["items"]})
        edge_dist = math.hypot(cl["cx"] - 0.5, cl["cy"] - 0.5)
        mean_score = float(np.mean([it[1]["score"] for it in cl["items"]]))
        return (frame_hits, edge_dist, mean_score)

    best = max(clusters, key=rank_key)
    return [it[1] for it in best["items"]]


def _is_just_chatting(fx: float, fy: float, fw: float, fh: float) -> bool:
    cx = fx + fw / 2.0
    cy = fy + fh / 2.0
    return fw > 0.25 and (0.25 <= cx <= 0.75 and 0.20 <= cy <= 0.80)


def _line_candidates(grad: np.ndarray, axis: int) -> np.ndarray:
    """Оценка силы прямой границы по столбцам (axis=0) или строкам (axis=1)."""
    if grad.size == 0:
        return np.array([], dtype=np.float32)
    p25 = np.percentile(grad, 25, axis=axis)
    mean = np.mean(grad, axis=axis)
    return 0.45 * p25 + 0.55 * mean


def _snap_edge_val(val: float, is_low: bool, snap: float) -> float:
    if is_low and val < snap:
        return 0.0
    if not is_low and (1.0 - val) < snap:
        return 1.0
    return val


def _find_border_box(
    ref: np.ndarray,
    face: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    """Шаг А: поиск резкой прямоугольной рамки вебки через Sobel X / Sobel Y."""
    import cv2

    fx, fy, fw, fh = face
    h, w = ref.shape[:2]

    roi_x0 = max(0, int(round((fx - 2.5 * fw) * w)))
    roi_x1 = min(w, int(round((fx + fw + 2.5 * fw) * w)))
    roi_y0 = max(0, int(round((fy - 1.2 * fh) * h)))
    roi_y1 = min(h, int(round((fy + fh + 2.5 * fh) * h)))

    fx0 = max(roi_x0, int(round(fx * w)))
    fx1 = min(roi_x1, int(round((fx + fw) * w)))
    fy0 = max(roi_y0, int(round(fy * h)))
    fy1 = min(roi_y1, int(round((fy + fh) * h)))

    # Берём max по каналам BGR, чтобы ловить и цветные рамки схожей яркости.
    sobel_x = cv2.Sobel(ref, cv2.CV_32F, 1, 0, ksize=3)
    sobel_y = cv2.Sobel(ref, cv2.CV_32F, 0, 1, ksize=3)
    gx = np.max(np.abs(sobel_x), axis=2) if sobel_x.ndim == 3 else np.abs(sobel_x)
    gy = np.max(np.abs(sobel_y), axis=2) if sobel_y.ndim == 3 else np.abs(sobel_y)

    # Полосы гарантированно внутри проекции лица, чтобы не размывать оценку фоном.
    vy0 = max(roi_y0, int(round(fy0 - 0.15 * fh * h)))
    vy1 = min(roi_y1, int(round(fy1 + 0.35 * fh * h)))
    hx0 = max(roi_x0, int(round(fx0 - 0.4 * fw * w)))
    hx1 = min(roi_x1, int(round(fx1 + 0.4 * fw * w)))
    if vy1 - vy0 < 8 or hx1 - hx0 < 8:
        return None

    pad_px = 2
    left_scores = _line_candidates(gx[vy0:vy1, roi_x0:max(roi_x0, fx0 - pad_px)], axis=0)
    right_scores = _line_candidates(gx[vy0:vy1, min(roi_x1, fx1 + pad_px):roi_x1], axis=0)
    top_scores = _line_candidates(gy[roi_y0:max(roi_y0, fy0 - pad_px), hx0:hx1], axis=1)
    bot_scores = _line_candidates(gy[min(roi_y1, fy1 + pad_px):roi_y1, hx0:hx1], axis=1)

    def best_pos(scores: np.ndarray, offset: int) -> tuple[int | None, float]:
        if scores.size == 0:
            return None, 0.0
        idx = int(np.argmax(scores))
        return offset + idx, float(scores[idx])

    lx, l_score = best_pos(left_scores, roi_x0)
    rx, r_score = best_pos(right_scores, min(roi_x1, fx1 + pad_px))
    ty, t_score = best_pos(top_scores, roi_y0)
    by, b_score = best_pos(bot_scores, min(roi_y1, fy1 + pad_px))

    strong_h = int(l_score >= BORDER_MIN_SCORE) + int(r_score >= BORDER_MIN_SCORE)
    strong_v = int(t_score >= BORDER_MIN_SCORE) + int(b_score >= BORDER_MIN_SCORE)
    if strong_h + strong_v < 2 or strong_h == 0 or strong_v == 0:
        return None

    x0 = (lx / w) if (lx is not None and l_score >= BORDER_MIN_SCORE) else None
    x1 = (rx / w) if (rx is not None and r_score >= BORDER_MIN_SCORE) else None
    y0 = (ty / h) if (ty is not None and t_score >= BORDER_MIN_SCORE) else None
    y1 = (by / h) if (by is not None and b_score >= BORDER_MIN_SCORE) else None

    # Если вебка прижата к краю кадра без нарисованной линии на самой границе
    if x0 is None and fx < 0.15:
        x0 = 0.0
    if x1 is None and (1.0 - (fx + fw)) < 0.15:
        x1 = 1.0
    if y0 is None and fy < 0.15:
        y0 = 0.0
    if y1 is None and (1.0 - (fy + fh)) < 0.25:
        y1 = 1.0

    if None in (x0, x1, y0, y1):
        return None

    x0 = _snap_edge_val(x0, True, EDGE_SNAP_BORDER)
    x1 = _snap_edge_val(x1, False, EDGE_SNAP_BORDER)
    y0 = _snap_edge_val(y0, True, EDGE_SNAP_BORDER)
    y1 = _snap_edge_val(y1, False, EDGE_SNAP_BORDER)

    cw = x1 - x0
    ch = y1 - y0
    if cw <= 0 or ch <= 0:
        return None

    area = cw * ch
    aspect_px = (cw * w) / max(1.0, ch * h)
    if not (0.02 <= area <= 0.45 and 0.7 <= aspect_px <= 2.5):
        return None

    # Медианное лицо должно лежать внутри найденного прямоугольника
    if not (x0 <= fx + 0.1 * fw and fx + 0.9 * fw <= x1 and y0 <= fy + 0.1 * fh and fy + 0.9 * fh <= y1):
        return None

    return (round(x0, 4), round(y0, 4), round(cw, 4), round(ch, 4))


def _face_padded_box(face: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """Шаг Б: пропорциональные отступы вокруг лица для хромакея / вебки без рамки."""
    fx, fy, fw, fh = face
    x0 = max(0.0, fx - 1.2 * fw)
    x1 = min(1.0, fx + fw + 1.2 * fw)
    y0 = max(0.0, fy - 0.6 * fh)
    y1 = min(1.0, fy + fh + 1.5 * fh)

    x0 = _snap_edge_val(x0, True, EDGE_SNAP_PAD)
    x1 = _snap_edge_val(x1, False, EDGE_SNAP_PAD)
    y0 = _snap_edge_val(y0, True, EDGE_SNAP_PAD)
    y1 = _snap_edge_val(y1, False, EDGE_SNAP_PAD)

    return (round(x0, 4), round(y0, 4), round(max(0.01, x1 - x0), 4), round(max(0.01, y1 - y0), 4))


def detect_webcam_local(frames: list[np.ndarray]) -> dict | None:
    """Локальный поиск области веб-камеры на 1–5 кадрах.

    Возвращает {"cx", "cy", "cw", "ch", "method", "confidence"} в долях 0..1
    или None, если вебка не найдена (либо кадр похож на Just Chatting).
    """
    valid = [f for f in (frames or []) if f is not None and getattr(f, "size", 0) > 0]
    if not valid:
        return None

    per_frame_faces = _detect_normalized_faces(valid)
    cluster = _pick_streamer_cluster(per_frame_faces, len(valid))
    if not cluster:
        return None

    fx = float(np.median([f["fx"] for f in cluster]))
    fy = float(np.median([f["fy"] for f in cluster]))
    fw = float(np.median([f["fw"] for f in cluster]))
    fh = float(np.median([f["fh"] for f in cluster]))
    confidence = float(np.median([f["score"] for f in cluster]))

    if _is_just_chatting(fx, fy, fw, fh):
        return None

    import cv2

    scaled = [_resize_for_probe(f) for f in valid]
    base_h, base_w = scaled[0].shape[:2]
    aligned = [
        f if f.shape[:2] == (base_h, base_w) else cv2.resize(f, (base_w, base_h))
        for f in scaled
    ]
    ref = np.median(np.stack(aligned, axis=0), axis=0).astype(np.uint8) if len(aligned) >= 2 else aligned[0]

    border_box = _find_border_box(ref, (fx, fy, fw, fh))
    if border_box is not None:
        cx, cy, cw, ch = border_box
        method = "local_border"
    else:
        cx, cy, cw, ch = _face_padded_box((fx, fy, fw, fh))
        method = "local_face_pad"

    return {
        "cx": cx,
        "cy": cy,
        "cw": cw,
        "ch": ch,
        "method": method,
        "confidence": round(confidence, 4),
    }


def _probe_timestamps(duration: float, count: int, base_time: float | None = None) -> list[float]:
    count = max(1, count)
    if base_time is not None:
        start = max(0.0, base_time)
        step = 15.0
        if duration > 0:
            return [min(max(0.0, duration - 1.0), start + i * step) for i in range(count)]
        return [start + i * step for i in range(count)]

    if duration <= 0:
        return [150.0 + i * 150.0 for i in range(count)]

    if count == 1:
        fracs = [0.35]
    elif count == 2:
        fracs = [0.25, 0.60]
    elif count == 3:
        fracs = [0.20, 0.45, 0.70]
    else:
        fracs = [0.15 + i * (0.60 / (count - 1)) for i in range(count)]

    min_t = 120.0 if duration > 1200.0 else 0.0
    max_t = max(min_t, duration - 1.0)
    return [min(max_t, max(min_t, duration * f)) for f in fracs]


def grab_probe_frames(
    source,
    count: int = 4,
    ffmpeg_location: Path | None = None,
    base_time: float | None = None,
    log: Callable[[str], None] | None = None,
) -> list[np.ndarray]:
    """Быстро захватывает `count` кадров (1..5) для локального анализа вебки."""
    import cv2

    log = log or (lambda _msg: None)
    src = str(source)
    is_url = src.lower().startswith(("http://", "https://"))
    count = max(1, min(5, count))

    if not is_url:
        frames: list[np.ndarray] = []
        cap = runtime.cv2_video_capture_unicode(src)
        try:
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                duration = (total_frames / fps) if (fps > 0 and total_frames > 0) else 0.0
                for ts in _probe_timestamps(duration, count, base_time=base_time):
                    cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
                    ok, frame = cap.read()
                    if ok and frame is not None and frame.size > 0:
                        frames.append(frame)
        finally:
            cap.release()
        if frames:
            return frames

        # Fallback через FFmpeg, если OpenCV VideoCapture не открыл кодек/контейнер
        ffmpeg = str(Path(ffmpeg_location) / "ffmpeg.exe") if ffmpeg_location else (_find_binary("ffmpeg") or "ffmpeg")
        ffprobe = str(Path(ffmpeg_location) / "ffprobe.exe") if ffmpeg_location else (_find_binary("ffprobe") or "ffprobe")
        try:
            duration = splitter.probe_duration(ffprobe, Path(src))
        except Exception:
            duration = 0.0
        timestamps = _probe_timestamps(duration, count, base_time=base_time)
        return _grab_ffmpeg_frames(ffmpeg, src, "", timestamps)

    # Для URL: получаем прямой URL один раз и делаем быстрые точечные захваты
    ff_dir = ffmpeg_location or Path(_find_binary("ffmpeg") or "ffmpeg").parent
    ffmpeg = downloader._ffmpeg_bin(ff_dir)
    probe = downloader._probe_video_source(src, log)
    if probe.get("url"):
        timestamps = _probe_timestamps(probe.get("duration") or 0.0, count, base_time=base_time)
        frames = _grab_ffmpeg_frames(ffmpeg, probe["url"], probe["headers"], timestamps)
        if frames:
            return frames

    # Мягкий fallback: пробуем 1-сек фрагмент или сториборд/превью из уже полученного probe
    with tempfile.TemporaryDirectory() as tmp:
        out_png = Path(tmp) / "probe.png"
        fallback_t = base_time if base_time is not None else 120.0
        try:
            sections = downloader.download_sections(
                src, Path(tmp), ff_dir, [(fallback_t, fallback_t + 1.0)], log=log
            )
            frames = _grab_ffmpeg_frames(ffmpeg, str(sections[0]), "", [0.0])
            if frames:
                return frames
        except downloader.YouTubeBotCheckError:
            raise
        except Exception:
            pass

        if probe.get("fallback_image"):
            log("Видеопоток недоступен — пробую сториборд/превью…")
            img_path = downloader._download_image_frame(probe["fallback_image"], out_png, ffmpeg)
            if img_path is not None:
                data = np.fromfile(str(img_path), dtype=np.uint8)
                img = cv2.imdecode(data, cv2.IMREAD_COLOR)
                if img is not None:
                    return [img]

    if "youtube.com" in src.lower() or "youtu.be" in src.lower():
        raise downloader.YouTubeBotCheckError(downloader.YOUTUBE_BOT_CHECK_MSG)
    raise RuntimeError(probe.get("error") or "Не удалось получить кадры по ссылке.")


def _grab_ffmpeg_frames(
    ffmpeg: str,
    input_url: str,
    headers: str,
    timestamps: list[float],
) -> list[np.ndarray]:
    import cv2

    is_http = input_url.lower().startswith(("http://", "https://"))
    proxy = downloader._system_proxy() if is_http else None

    def fetch_one(ts: float) -> np.ndarray | None:
        cmd = [ffmpeg, "-y", "-v", "error"]
        if proxy:
            cmd += ["-http_proxy", proxy]
        cmd += ["-ss", f"{ts:.3f}"]
        if headers:
            cmd += ["-headers", headers]
        cmd += ["-i", input_url, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
        try:
            proc = run_hidden(cmd, capture_output=True, timeout=30)
        except Exception:
            return None
        if proc.returncode != 0 or not proc.stdout:
            return None
        buf = np.frombuffer(proc.stdout, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        return img if (img is not None and img.size > 0) else None

    with ThreadPoolExecutor(max_workers=min(4, len(timestamps))) as pool:
        results = list(pool.map(fetch_one, timestamps))
    return [img for img in results if img is not None]


def detect_webcam_with_fallback(
    frames: list[np.ndarray],
    image_path: Path | None = None,
    cfg: dict | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
) -> dict | None:
    """Сначала локальный поиск (OpenCV + YuNet), при None и наличии ключа — Qwen-VL."""
    log = log or (lambda _msg: None)
    local = detect_webcam_local(frames)
    if local is not None:
        log(f"Авто-вебка найдена локально ({local['method']}): "
            f"x={local['cx']:.2f} y={local['cy']:.2f} w={local['cw']:.2f} h={local['ch']:.2f}")
        return {**local, "source": "local"}

    cfg = cfg if cfg is not None else ai.load_config()
    if not ai.has_key(cfg):
        log("Авто-вебка: локально не найдена, ключ Qwen API не задан.")
        return None

    import cv2

    tmp_dir = None
    probe_path = image_path
    try:
        if probe_path is None:
            valid = [f for f in (frames or []) if f is not None and getattr(f, "size", 0) > 0]
            if not valid:
                return None
            tmp_dir = tempfile.TemporaryDirectory()
            probe_path = Path(tmp_dir.name) / "probe.png"
            ok, encoded = cv2.imencode(".png", valid[0])
            if not ok:
                return None
            probe_path.write_bytes(encoded.tobytes())

        vl = ai.detect_webcam_bbox(probe_path, cfg, log=log, cancel_event=cancel_event)
        if not vl.get("found"):
            return None
        cx, cy, cw, ch = vl["region"]
        return {
            "cx": cx,
            "cy": cy,
            "cw": cw,
            "ch": ch,
            "method": str(vl.get("type") or "framed"),
            "confidence": 1.0,
            "source": "qwen_vl",
        }
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()
