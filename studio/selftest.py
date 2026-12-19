"""OpenCV and YuNet checks shared by the Windows entry point and headless tests."""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

from core import runtime


def _run_selftest() -> dict:
    """Диагностика окружения (dev и frozen): реальный вызов cv2 CascadeClassifier и YuNet.

    Используется smoke-тестом релизной сборки: boCut.exe --selftest --result-file <json>.
    """
    import cv2
    import numpy as np

    res: dict = {
        "ok": False,
        "frozen": runtime.is_frozen(),
        "app_version": runtime.APP_VERSION,
        "cv2_version": cv2.__version__,
    }
    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(cascade_path)
    if cascade.empty():
        raise RuntimeError(f"CascadeClassifier не загрузил {cascade_path}")
    gray = np.zeros((240, 320), dtype=np.uint8)
    cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
    res["cascade_ok"] = True
    model_path = runtime.models_dir() / "yunet.onnx"
    res["yunet_model"] = str(model_path)
    if not model_path.is_file():
        raise RuntimeError(f"Модель YuNet не найдена: {model_path}")
    detector = cv2.FaceDetectorYN.create(str(model_path), "", (320, 320), 0.6, 0.3, 5000)
    detector.setInputSize((320, 240))
    detector.detect(np.zeros((240, 320, 3), dtype=np.uint8))
    res["yunet_ok"] = True
    res["ok"] = True
    return res


def main() -> int:
    out_file: Path | None = None
    if "--result-file" in sys.argv:
        idx = sys.argv.index("--result-file")
        if idx + 1 < len(sys.argv):
            out_file = Path(sys.argv[idx + 1])
    res: dict = {"ok": False}
    try:
        res = _run_selftest()
    except Exception as exc:
        res["error"] = f"{type(exc).__name__}: {exc}"
        res["traceback"] = traceback.format_exc()
    payload = json.dumps(res, ensure_ascii=False)
    if out_file is not None:
        out_file.write_text(payload, encoding="utf-8")
    else:
        print(payload)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
