"""Умное кадрирование по лицам: YuNet + слежение за говорящим.

Возвращает путь окна кадрирования (keyframes), который processor превращает
в кусочно-линейные выражения для ffmpeg crop. Без cv2 или без лиц - None,
и вызывающий код откатывается на размытый фон / центральный кроп.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

from core import runtime
from utils.system_check import _find_binary, run_hidden

_MODEL = runtime.models_dir() / "yunet.onnx"
_HAAR_XML_NAME = "haarcascade_frontalface_default.xml"
_WARNED: set[str] = set()


def _probe_dims(source: Path) -> tuple[int, int, float]:
    ffprobe = _find_binary("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe не найден")
    proc = run_hidden(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate",
         "-of", "csv=p=0", str(source)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    width, height, rate = proc.stdout.strip().split(",")
    num, _, den = rate.partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    return int(width), int(height), fps or 30.0


def _warn_once(log: Callable[[str], None] | None, key: str, msg: str) -> None:
    """Предупреждение в лог ровно один раз на ключ (не спамим по кадрам)."""
    if key in _WARNED:
        return
    _WARNED.add(key)
    if log is not None:
        try:
            log(msg)
        except Exception:
            pass


def _haar_xml_path() -> Path | None:
    """XML каскада: сначала из cv2.data.haarcascades, затем локальная копия в assets/models/."""
    import cv2

    try:
        cand = Path(cv2.data.haarcascades) / _HAAR_XML_NAME
        if cand.is_file():
            return cand
    except Exception:
        pass
    local = runtime.models_dir() / _HAAR_XML_NAME
    if local.is_file():
        return local
    return None


def _make_detector():
    """Возвращает (kind, detector). kind='none' — детектор недоступен (безопасный кроп по центру).

    Никогда не бросает исключение: сбой инициализации лиц не должен ронять рендер.
    """
    try:
        import cv2
    except Exception:
        return "none", None

    model_path = runtime.models_dir() / "yunet.onnx"
    if not model_path.exists():
        model_path = _MODEL
    if model_path.exists() and hasattr(cv2, "FaceDetectorYN"):
        try:
            safe_model = runtime.ensure_ascii_model_path(model_path)
            return "yunet", cv2.FaceDetectorYN.create(str(safe_model), "", (320, 320), 0.6, 0.3, 5000)
        except Exception:
            pass
    # Каскад загружается один раз на детектор. Требуется opencv-python 4.x
    # (в 5.x cv2.CascadeClassifier удалён) — при отсутствии API мягко откатываемся.
    if not hasattr(cv2, "CascadeClassifier"):
        return "none", None
    xml = _haar_xml_path()
    if xml is None:
        return "none", None
    try:
        safe_xml = runtime.ensure_ascii_model_path(xml)
        cascade = cv2.CascadeClassifier(str(safe_xml))
    except Exception:
        return "none", None
    if cascade.empty():
        return "none", None
    return "haar", cascade


def _detect(detector, frame) -> list[dict]:
    import cv2

    if not detector:
        return []
    kind, det = detector
    if kind == "none" or det is None:
        return []
    h, w = frame.shape[:2]
    out: list[dict] = []
    if kind == "yunet":
        try:
            det.setInputSize((w, h))
            _, faces = det.detect(frame)
        except Exception:
            faces = None
        if faces is not None:
            for f in faces:
                x, y, fw, fh = float(f[0]), float(f[1]), float(f[2]), float(f[3])
                score = float(f[-1])
                if score < 0.5 or fw < 16:
                    continue
                out.append({"cx": x + fw / 2, "cy": y + fh / 2, "w": fw, "h": fh, "score": score})
        return out

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
    for (x, y, fw, fh) in faces:
        out.append({"cx": x + fw / 2, "cy": y + fh / 2, "w": float(fw), "h": float(fh), "score": 1.0})
    return out


def _mouth_patch(frame, face: dict, size: int = 8):
    """Мини-патч области рта: по нему ловим артикуляцию между кадрами."""
    import cv2

    h, w = frame.shape[:2]
    cx, cy = face["cx"], face["cy"]
    fw, fh = max(8.0, face["w"]), max(8.0, face["h"])
    mx0 = int(max(0, cx - fw * 0.22))
    mx1 = int(min(w, cx + fw * 0.22))
    my0 = int(max(0, cy + fh * 0.18))
    my1 = int(min(h, cy + fh * 0.42))
    if mx1 - mx0 < 4 or my1 - my0 < 3:
        return None
    patch = frame[my0:my1, mx0:mx1]
    if patch.ndim == 3:
        patch = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    return cv2.resize(patch, (size, size)).astype("float32")


def _mouth_motion(prev_faces, prev_patches, faces, patches) -> list[float]:
    scores: list[float] = []
    for face, patch in zip(faces, patches):
        if patch is None or not prev_faces:
            scores.append(0.0)
            continue
        best, best_dist = 0.0, 1e9
        for pface, ppatch in zip(prev_faces, prev_patches):
            if ppatch is None:
                continue
            dist = abs(pface["cx"] - face["cx"]) + abs(pface["cy"] - face["cy"])
            if dist > face["w"] * 1.2:
                continue
            if dist < best_dist:
                best_dist = dist
                best = float(abs(patch - ppatch).mean())
        scores.append(best)
    return scores


def _median(values, window: int = 5) -> list[float]:
    out: list[float] = []
    half = window // 2
    for i in range(len(values)):
        chunk = sorted(values[max(0, i - half): min(len(values), i + half + 1)])
        out.append(chunk[len(chunk) // 2])
    return out


def _smooth(values, alpha: float = 0.22, max_speed: float = 160.0,
            dt: float = 0.5, deadband: float = 0.0) -> list[float]:
    """Пропуски заполняются, медиана + медленный EMA + deadband + лимит скорости.

    Без этого окно дёргается за шумом детектора и микродвижениями головы.
    """
    filled: list[float] = []
    last = None
    for v in values:
        if v is None:
            filled.append(float("nan") if last is None else last)
        else:
            last = v
            filled.append(v)
    known = [v for v in filled if not math.isnan(v)]
    if not known:
        return []
    default = known[len(known) // 2]
    filled = [default if math.isnan(v) else v for v in filled]
    med = _median(filled, 5)

    out: list[float] = []
    current = med[0]
    for target in med:
        current += (target - current) * alpha
        prev = out[-1] if out else current
        delta = current - prev
        limit = max_speed * dt
        if abs(delta) > limit:
            current = prev + math.copysign(limit, delta)
        elif abs(current - prev) < deadband:
            current = prev
        out.append(current)
    return out


def _densify(times, values, fps: float = 6.0):
    """Уплотняет путь до 6 keyframe/с: линейная интерполяция ffmpeg без ступенек."""
    if len(times) < 2 or not values:
        return times, values
    try:
        import numpy as np

        start, end = float(times[0]), float(times[-1])
        count = max(2, round((end - start) * fps) + 1)
        dense_t = np.linspace(start, end, count)
        dense_v = np.interp(dense_t, np.asarray(times, dtype=float), np.asarray(values, dtype=float))
        if count > 5:
            kernel = np.array([1.0, 2.0, 3.0, 2.0, 1.0])
            kernel /= kernel.sum()
            padded = np.pad(dense_v, (2, 2), mode="edge")
            dense_v = np.convolve(padded, kernel, mode="valid")
        return [round(float(t), 3) for t in dense_t], [round(float(v), 1) for v in dense_v]
    except Exception:
        return times, values


def _rdp(times, values, tolerance: float) -> list[int]:
    """Дуглас-Пекер: оставляет только точки, меняющие форму пути."""
    n = len(times)
    if n <= 2:
        return list(range(n))
    keep = {0, n - 1}
    stack = [(0, n - 1)]
    while stack:
        start, end = stack.pop()
        if end - start < 2:
            continue
        t0, t1 = times[start], times[end]
        v0, v1 = values[start], values[end]
        span = max(1e-6, t1 - t0)
        worst, worst_i = 0.0, -1
        for i in range(start + 1, end):
            predicted = v0 + (v1 - v0) * ((times[i] - t0) / span)
            dev = abs(values[i] - predicted)
            if dev > worst:
                worst, worst_i = dev, i
        if worst > tolerance and worst_i > 0:
            keep.add(worst_i)
            stack.append((start, worst_i))
            stack.append((worst_i, end))
    return sorted(keep)


def _simplify_path(times, xs, ys, max_points: int = 60):
    """Сжимает путь до <=60 keyframe: выражение ffmpeg длиннее ~2 КБ он не парсит."""
    n = len(times)
    if n <= 3:
        return times, xs, ys
    tol = 0.6
    for _ in range(8):
        idx = sorted(set(_rdp(times, xs, tol)) | set(_rdp(times, ys, tol)))
        if len(idx) <= max_points:
            return [times[i] for i in idx], [xs[i] for i in idx], [ys[i] for i in idx]
        tol *= 1.7
    step = max(1, (n - 1) // max(2, max_points - 1))
    idx = list(range(0, n, step))
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return [times[i] for i in idx], [xs[i] for i in idx], [ys[i] for i in idx]


def build_crop_path(
    source: Path,
    start: float,
    end: float,
    aspect: str = "9:16",
    sample_fps: float = 3.0,
    max_width: int = 960,
    log: Callable[[str], None] | None = None,
) -> dict | None:
    """Анализирует фрагмент и возвращает keyframes окна кадрирования.

    {"times", "x", "y", "crop_w", "crop_h", "coverage", "source"};
    координаты в пикселях исходника, times - секунды от начала клипа.
    None если нет cv2 / не открылось видео / нет кадров.
    """
    log = log or (lambda _msg: None)
    try:
        import cv2
    except ImportError:
        log("opencv-python не установлен - умный кроп недоступен")
        return None

    src_w, src_h, fps = _probe_dims(Path(source))
    aw, ah = (9, 16)
    try:
        aw, ah = (int(v) for v in aspect.split(":"))
    except Exception:
        pass
    if src_w / src_h > aw / ah:
        crop_h = src_h
        crop_w = max(2, round(src_h * aw / ah))
    else:
        crop_w = src_w
        crop_h = max(2, round(src_w * ah / aw))

    cap = runtime.cv2_video_capture_unicode(source)
    if not cap.isOpened():
        return None
    try:
        step = max(1, round(fps / max(0.5, sample_fps)))
        cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
        detector = _make_detector()
        if not detector or detector[0] == "none":
            _warn_once(log, "detector-init", "Детектор лиц недоступен — безопасный кроп по центру")
            return None
        samples = []
        frame_idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            ts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if ts < start - 0.05:
                frame_idx += 1
                continue
            if ts > end:
                break
            if frame_idx % step == 0:
                h, w = frame.shape[:2]
                scale = min(1.0, max_width / max(1, w))
                small = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame
                try:
                    faces = _detect(detector, small)
                except Exception as exc:
                    _warn_once(log, "detector-frame", f"Сбой детектора лиц на кадре ({exc}) — кроп по центру")
                    return None
                if scale < 1:
                    for face in faces:
                        for key in ("cx", "cy", "w", "h"):
                            face[key] /= scale
                mouth = [_mouth_patch(frame, face) for face in faces]
                samples.append((max(0.0, ts - start), faces, mouth))
            frame_idx += 1
        if not samples:
            return None

        dt = max(0.05, (end - start) / max(1, len(samples) - 1))
        xs: list = []
        ys: list = []
        prev_cx = None
        prev_faces: list = []
        prev_mouth: list = []
        speaker_idx = None
        last_switch = -99.0
        for ts, faces, mouth in samples:
            if not faces:
                xs.append(None)
                ys.append(None)
                prev_faces, prev_mouth = [], []
                continue
            order = sorted(range(len(faces)), key=lambda k: faces[k]["w"] * faces[k]["h"], reverse=True)
            faces = [faces[k] for k in order]
            mouth = [mouth[k] for k in order]
            motion = _mouth_motion(prev_faces, prev_mouth, faces, mouth)
            if speaker_idx is None or speaker_idx >= len(faces):
                speaker_idx = 0
            elif len(faces) > 1 and len(motion) == len(faces):
                best = max(range(len(motion)), key=lambda k: motion[k])
                current = motion[speaker_idx] if speaker_idx < len(motion) else 0.0
                far = abs(faces[best]["cx"] - faces[speaker_idx]["cx"]) > crop_w * 0.9
                # переключаемся на другого только когда он явно говорит,
                # иначе окно прыгает между людьми и картинка дёргается
                strong = motion[best] > max(2.0, current * (4.0 if far else 2.2))
                if best != speaker_idx and strong and ts - last_switch > 2.5:
                    speaker_idx = best
                    last_switch = ts
            primary = faces[speaker_idx] if 0 <= speaker_idx < len(faces) else faces[0]
            if prev_cx is not None and len(faces) > 1 and speaker_idx == 0:
                def cost(f, _prev_cx=prev_cx, _first_w=faces[0]["w"]):
                    # Явное связывание значений итерации (B023): замыкание больше
                    # не зависит от того, что prev_cx/faces изменятся дальше по циклу.
                    return (abs(f["cx"] - _prev_cx) / max(1.0, src_w)
                            + 0.35 * (1 - f["w"] / max(1.0, _first_w)))
                primary = min(faces, key=cost)
            prev_faces, prev_mouth = faces, mouth
            prev_cx = primary["cx"]
            cx = primary["cx"]
            near = [f for f in faces if abs(f["cx"] - primary["cx"]) < crop_w * 0.95]
            if len(near) >= 2:
                cx = sum(f["cx"] for f in near) / len(near)
            xs.append(cx)
            ys.append(primary["cy"])

        if not any(v is not None for v in xs):
            center_x = max(0.0, (src_w - crop_w) / 2)
            center_y = max(0.0, (src_h - crop_h) / 2)
            return {"times": [0.0, end - start], "x": [center_x, center_x],
                    "y": [center_y, center_y], "crop_w": crop_w, "crop_h": crop_h,
                    "faces": 0, "samples": len(samples), "coverage": 0.0,
                    "source": [src_w, src_h]}

        smooth_x = _smooth(xs, alpha=0.22, max_speed=max(70.0, crop_w * 0.5), dt=dt,
                           deadband=crop_w * 0.006)
        smooth_y = _smooth(ys, alpha=0.16, max_speed=max(45.0, crop_h * 0.3), dt=dt,
                           deadband=crop_h * 0.006)
        max_x = max(0.0, src_w - crop_w)
        max_y = max(0.0, src_h - crop_h)
        base_times = [float(ts) for (ts, _, _) in samples]
        times: list[float] = []
        path_x: list[float] = []
        path_y: list[float] = []
        for ts, cx, cy in zip(base_times, smooth_x, smooth_y):
            x = max(0.0, min(max_x, cx - crop_w / 2))
            # голова целиком в кадре: лицо держим по центру-верху
            y = max(0.0, min(max_y, cy - crop_h * 0.42))
            times.append(round(ts, 3))
            path_x.append(round(x, 1))
            path_y.append(round(y, 1))
        times, path_x = _densify(base_times, path_x, fps=6.0)
        _, path_y = _densify(base_times, path_y, fps=6.0)
        times, path_x, path_y = _simplify_path(times, path_x, path_y)
        face_frames = sum(1 for _, f, _ in samples if f)
        coverage = round(face_frames / max(1, len(samples)), 3)
        log(f"Умный кроп: лиц в {coverage:.0%} кадров, keyframe={len(times)}")
        return {"times": times, "x": path_x, "y": path_y,
                "crop_w": crop_w, "crop_h": crop_h,
                "faces": face_frames, "samples": len(samples),
                "coverage": coverage, "source": [src_w, src_h]}
    finally:
        cap.release()


def _piecewise(times, values, clamp_max: float, var: str = "t") -> str:
    """Выражение ffmpeg: кусочно-линейная интерполяция суммой ramp-функций."""
    if not times or not values:
        return "0"
    if len(times) == 1:
        return f"{values[0]:.1f}"
    slopes = []
    for i in range(len(times) - 1):
        dt = max(1e-3, times[i + 1] - times[i])
        slopes.append((values[i + 1] - values[i]) / dt)
    expr = f"{values[0]:.1f}"
    prev_slope = 0.0
    for i, slope in enumerate(slopes):
        delta = slope - prev_slope
        prev_slope = slope
        if abs(delta) < 1e-4:
            continue
        expr += f"+({delta:.3f})*max(0\\,{var}-{times[i]:.3f})"
    delta = -prev_slope
    if abs(delta) > 1e-4:
        expr += f"+({delta:.3f})*max(0\\,{var}-{times[-1]:.3f})"
    return f"max(0\\,min({clamp_max:.1f}\\,{expr}))"


def crop_expressions(path: dict) -> tuple[str, str]:
    times = path["times"]
    max_x = max(0.0, path["source"][0] - path["crop_w"])
    max_y = max(0.0, path["source"][1] - path["crop_h"])
    return (_piecewise(times, path["x"], max_x, "t"),
            _piecewise(times, path["y"], max_y, "t"))
