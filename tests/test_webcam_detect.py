"""Юнит-тесты локального автопоиска веб-камеры (OpenCV + YuNet) и fallback на Qwen-VL.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_webcam_detect -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import ai, reframe, webcam_detect  # noqa: E402


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ax1, ay1 = ax0 + aw, ay0 + ah
    bx1, by1 = bx0 + bw, by0 + bh
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


class TestWebcamDetectLocal(unittest.TestCase):
    def test_4_frames_noise_static_border_and_npc_rejected(self):
        w, h = 640, 360
        gt = (0.68, 0.64, 0.28, 0.32)  # рамка вебки в правом нижнем углу
        x0, y0 = int(gt[0] * w), int(gt[1] * h)
        x1, y1 = int((gt[0] + gt[2]) * w), int((gt[1] + gt[3]) * h)

        rng = np.random.default_rng(42)
        frames: list[np.ndarray] = []
        for _ in range(4):
            frame = rng.integers(0, 255, size=(h, w, 3), dtype=np.uint8)
            # Статичный фон внутри вебки + яркая цветная рамка толщиной 4 px
            cv2.rectangle(frame, (x0, y0), (x1, y1), (45, 50, 60), thickness=-1)
            cv2.rectangle(frame, (x0, y0), (x1, y1), (255, 80, 200), thickness=4)
            frames.append(frame)

        call_idx = {"i": 0}

        def fake_detect(_det, img):
            idx = call_idx["i"]
            call_idx["i"] += 1
            ih, iw = img.shape[:2]
            faces = [
                # Стабильное лицо стримера внутри вебки
                {"cx": 0.82 * iw, "cy": 0.77 * ih, "w": 0.08 * iw, "h": 0.14 * ih, "score": 0.96},
            ]
            if idx == 1:
                # Случайный игровой NPC на 1 кадре в центре экрана
                faces.append(
                    {"cx": 0.50 * iw, "cy": 0.50 * ih, "w": 0.09 * iw, "h": 0.15 * ih, "score": 0.99}
                )
            return faces

        with mock.patch.object(reframe, "_make_detector", return_value=("mock", None)), \
                mock.patch.object(reframe, "_detect", side_effect=fake_detect):
            res = webcam_detect.detect_webcam_local(frames)

        self.assertIsNotNone(res)
        self.assertEqual(res["method"], "local_border")
        pred = (res["cx"], res["cy"], res["cw"], res["ch"])
        iou = _iou(pred, gt)
        self.assertGreaterEqual(iou, 0.75, f"Низкий IoU={iou:.3f}: pred={pred}, gt={gt}")

    def test_chromakey_no_border_falls_back_to_face_pad(self):
        w, h = 640, 360
        # Однородный фон без рамки (имитация хромакея)
        frame = np.full((h, w, 3), (30, 140, 40), dtype=np.uint8)

        def fake_detect(_det, img):
            ih, iw = img.shape[:2]
            return [{"cx": 0.85 * iw, "cy": 0.75 * ih, "w": 0.08 * iw, "h": 0.14 * ih, "score": 0.91}]

        with mock.patch.object(reframe, "_make_detector", return_value=("mock", None)), \
                mock.patch.object(reframe, "_detect", side_effect=fake_detect):
            res = webcam_detect.detect_webcam_local([frame])

        self.assertIsNotNone(res)
        self.assertEqual(res["method"], "local_face_pad")
        self.assertGreaterEqual(res["cx"], 0.0)
        self.assertGreaterEqual(res["cy"], 0.0)
        self.assertLessEqual(res["cx"] + res["cw"], 1.0)
        self.assertLessEqual(res["cy"] + res["ch"], 1.0)
        # Притяжение к правому и нижнему краям (<5%) + захват плеч ниже лица
        self.assertAlmostEqual(res["cx"] + res["cw"], 1.0, places=3)
        self.assertAlmostEqual(res["cy"] + res["ch"], 1.0, places=3)

    def test_just_chatting_large_centered_face_returns_none(self):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)

        def fake_detect(_det, img):
            ih, iw = img.shape[:2]
            return [{"cx": 0.50 * iw, "cy": 0.45 * ih, "w": 0.32 * iw, "h": 0.45 * ih, "score": 0.98}]

        with mock.patch.object(reframe, "_make_detector", return_value=("mock", None)), \
                mock.patch.object(reframe, "_detect", side_effect=fake_detect):
            res = webcam_detect.detect_webcam_local([frame, frame])

        self.assertIsNone(res)

    def test_fallback_chain_with_and_without_qwen_key(self):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)

        # 1. Без ключа Qwen -> тихо возвращает None, Qwen-VL не вызывается
        with mock.patch.object(webcam_detect, "detect_webcam_local", return_value=None), \
                mock.patch.object(ai, "detect_webcam_bbox") as vl_mock:
            res = webcam_detect.detect_webcam_with_fallback(
                [frame], cfg={"api_key": "", "base_url": ai.DEFAULT_BASE_URL}
            )
        self.assertIsNone(res)
        vl_mock.assert_not_called()

        # 2. С ключом Qwen -> вызывается detect_webcam_bbox
        vl_payload = {"found": True, "region": (0.7, 0.65, 0.28, 0.32), "type": "framed"}
        with mock.patch.object(webcam_detect, "detect_webcam_local", return_value=None), \
                mock.patch.object(ai, "detect_webcam_bbox", return_value=vl_payload) as vl_mock:
            res = webcam_detect.detect_webcam_with_fallback(
                [frame], cfg={"api_key": "sk-test", "base_url": ai.DEFAULT_BASE_URL}
            )
        vl_mock.assert_called_once()
        self.assertIsNotNone(res)
        self.assertEqual(res["source"], "qwen_vl")
        self.assertEqual((res["cx"], res["cy"], res["cw"], res["ch"]), (0.7, 0.65, 0.28, 0.32))

    def test_probe_timestamps_skips_intro_on_long_streams(self):
        ts_long = webcam_detect._probe_timestamps(3600.0, 4)
        self.assertEqual(len(ts_long), 4)
        self.assertTrue(all(t >= 120.0 for t in ts_long))

        ts_short = webcam_detect._probe_timestamps(100.0, 4)
        self.assertEqual(len(ts_short), 4)
        self.assertLess(ts_short[0], 120.0)

    def test_grab_probe_frames_local_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "sample.avi"
            writer = cv2.VideoWriter(
                str(vid), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (320, 180)
            )
            for i in range(40):
                writer.write(np.full((180, 320, 3), i * 5, dtype=np.uint8))
            writer.release()

            frames = webcam_detect.grab_probe_frames(vid, count=4)
        self.assertEqual(len(frames), 4)
        self.assertEqual(frames[0].shape[:2], (180, 320))


if __name__ == "__main__":
    unittest.main(verbosity=2)
