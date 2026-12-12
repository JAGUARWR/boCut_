"""Офлайн-тесты HEX→ASS цветов субтитров и размера окна на ноутбуках."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core import transcriber
from studio import desktop


class TestHexToAss(unittest.TestCase):
    def test_primary_colors_are_bgr(self) -> None:
        self.assertEqual(transcriber._hex_to_ass_bgr("#FF0000"), "&H000000FF")
        self.assertEqual(transcriber._hex_to_ass_bgr("#00FF00"), "&H0000FF00")
        self.assertEqual(transcriber._hex_to_ass_bgr("#0000FF"), "&H00FF0000")
        self.assertEqual(transcriber._hex_to_ass_bgr("#FFE600"), "&H0000E6FF")

    def test_short_hex_and_broken_fallback(self) -> None:
        self.assertEqual(transcriber._hex_to_ass_bgr("#0F0"), "&H0000FF00")
        self.assertEqual(transcriber._hex_to_ass_bgr("не цвет", fallback="112233"), "&H00332211")
        self.assertEqual(transcriber._hex_to_ass_bgr("#12", fallback="broken"), "&H00FFFFFF")


class TestAssStyles(unittest.TestCase):
    def test_karaoke_style_uses_custom_colors(self) -> None:
        cues = [{"start": 0.0, "end": 1.0, "words": [{"word": "Привет", "start": 0.0, "end": 1.0}]}]
        with tempfile.TemporaryDirectory() as td:
            out = transcriber.write_ass_karaoke(
                cues,
                Path(td) / "sub.ass",
                accent_color="#FF0000",
                text_color="#112233",
                outline_color="#00FF00",
            )
            text = out.read_text(encoding="utf-8")
        style = next(line for line in text.splitlines() if line.startswith("Style: Karaoke,"))
        # Primary (подсветка), Secondary (обычный текст), Outline (обводка)
        self.assertIn(",&H000000FF,&H00332211,&H0000FF00,", style)

    def test_phrases_style_uses_custom_colors(self) -> None:
        events = [(0.0, 1.0, "Привет")]
        with tempfile.TemporaryDirectory() as td:
            out = transcriber.write_ass_events(
                events,
                0.0,
                2.0,
                Path(td) / "sub.ass",
                text_color="#FFE600",
                accent_color="#38BDF8",
                outline_color="#000000",
            )
            text = out.read_text(encoding="utf-8")
        style = next(line for line in text.splitlines() if line.startswith("Style: Shorts,"))
        self.assertIn(",&H0000E6FF,&H00F8BD38,&H00000000,", style)


class TestWindowSize(unittest.TestCase):
    def test_1366x728_fits_92_percent(self) -> None:
        width, height = desktop.fit_window_size(1366, 728)
        self.assertEqual((width, height), (1256, 669))
        self.assertLessEqual(width, int(1366 * 0.92))
        self.assertLessEqual(height, int(728 * 0.92))

    def test_1280x680_fits_92_percent(self) -> None:
        width, height = desktop.fit_window_size(1280, 680)
        self.assertEqual((width, height), (1177, 625))
        self.assertGreaterEqual(width, 960)
        self.assertGreaterEqual(height, 600)

    def test_unknown_area_uses_preferred(self) -> None:
        self.assertEqual(desktop.fit_window_size(0, 0), (1440, 900))

    def test_tiny_area_never_exceeds_workarea(self) -> None:
        width, height = desktop.fit_window_size(900, 500)
        self.assertLessEqual(width, int(900 * 0.92))
        self.assertLessEqual(height, int(500 * 0.92))


if __name__ == "__main__":
    unittest.main()
