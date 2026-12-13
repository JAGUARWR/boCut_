"""Тесты режима «Вставка с озвучкой (таймер)»: окно, фильтр, реальный рендер.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_timed_banner -v
"""
from __future__ import annotations

import random
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import banner_timing, processor, splitter  # noqa: E402
from core.processor import BannerSettings, build_command, render_clips  # noqa: E402
from utils import system_check  # noqa: E402


class TestTimedWindow(unittest.TestCase):
    def test_clip_too_short(self):
        window, reason = banner_timing.compute_timed_banner_window(19.5, 4.0)
        self.assertIsNone(window)
        self.assertEqual(reason, "clip_too_short")

    def test_normal_window_bounds(self):
        for seed in range(20):
            window, reason = banner_timing.compute_timed_banner_window(
                35.0, 4.0, rng=random.Random(seed))
            self.assertEqual(reason, "")
            start, end = window
            self.assertGreaterEqual(start, 10.0)
            self.assertLessEqual(start, 20.0)
            self.assertLessEqual(end, 32.0)
            self.assertAlmostEqual(end - start, 4.0, delta=0.11)

    def test_tolerance_shift(self):
        window, reason = banner_timing.compute_timed_banner_window(
            20.5, 7.5, rng=random.Random(1))
        self.assertEqual(reason, "")
        start, end = window
        self.assertGreaterEqual(start, 9.0)
        self.assertLessEqual(start, 10.0)
        self.assertLessEqual(end, 17.5)

    def test_tail_guard_rejects(self):
        window, reason = banner_timing.compute_timed_banner_window(20.0, 10.0)
        self.assertIsNone(window)
        self.assertEqual(reason, "banner_too_long_for_tail_guard")

    def test_pause_binding(self):
        words = [(10.2, 10.6), (13.0, 13.4), (13.9, 14.3), (19.0, 19.4)]
        window, reason = banner_timing.compute_timed_banner_window(35.0, 4.0, words)
        self.assertEqual(reason, "")
        self.assertAlmostEqual(window[0], 14.3)  # самая длинная пауза 14.3-19.0
        self.assertAlmostEqual(window[1], 18.3)

    def test_pause_outside_window_ignored(self):
        words = [(1.0, 1.5), (2.0, 2.5), (25.0, 25.5), (26.0, 26.5)]
        window, _ = banner_timing.compute_timed_banner_window(
            35.0, 4.0, words, rng=random.Random(7))
        self.assertGreaterEqual(window[0], 10.0)
        self.assertLessEqual(window[0], 20.0)


class TestTimedFilter(unittest.TestCase):
    BANNER = BannerSettings(path="b.mp4", position="top", offset_y=320, scale_pct=60)

    def test_timed_video_and_audio_chain(self):
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 25), "out.mp4",
                            "blur", "libx264", self.BANNER,
                            audio_filter="loudnorm=I=-14:TP=-1.5:LRA=11",
                            timed_plan=(12.0, 15.0), banner_has_audio=True)
        self.assertNotIn("-stream_loop", cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("setpts=PTS-STARTPTS+12.000/TB", graph)
        self.assertIn("eof_action=pass", graph)
        self.assertIn("enable='between(t,12.000,15.000)'", graph)
        self.assertIn("adelay=delays=12000:all=1", graph)
        self.assertIn("normalize=0", graph)
        self.assertIn("alimiter=limit=0.95", graph)
        self.assertIn("volume=volume=if(between(t\\,12.000\\,15.000)\\,", graph)
        self.assertIn(":eval=frame", graph)
        self.assertIn("[a_out]", cmd)
        self.assertNotIn("-af", cmd)

    def test_timed_without_banner_audio_keeps_main(self):
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 25), "out.mp4",
                            "blur", "libx264", self.BANNER,
                            audio_filter="loudnorm=I=-14", timed_plan=(12.0, 15.0),
                            banner_has_audio=False)
        self.assertNotIn("-stream_loop", cmd)
        self.assertIn("-af", cmd)
        self.assertIn("0:a?", cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertNotIn("amix", graph)

    def test_loop_mode_unchanged(self):
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 25), "out.mp4",
                            "blur", "libx264", self.BANNER)
        self.assertIn("-stream_loop", cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        # В loop-режиме нет сдвига старта баннера; обычный setpts=PTS-STARTPTS
        # для синхронизации потока теперь допустим.
        self.assertNotIn("setpts=PTS-STARTPTS+", graph)
        self.assertNotIn("enable=", graph)


@unittest.skipUnless(system_check._find_binary("ffmpeg"), "FFmpeg не найден")
class TestTimedRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = system_check.check_system()
        cls.tmp = Path(tempfile.mkdtemp(prefix="timed_banner_"))
        cls.src = cls.tmp / "src25.mp4"
        system_check.run_hidden(
            [cls.info.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc2=s=1280x720:r=30:d=25", "-f", "lavfi",
             "-i", "sine=frequency=220:sample_rate=48000:d=25",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", str(cls.src)],
            capture_output=True, timeout=180)
        cls.banner = cls.tmp / "banner3.mp4"
        system_check.run_hidden(
            [cls.info.ffmpeg, "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc2=s=640x360:r=30:d=3", "-f", "lavfi",
             "-i", "sine=frequency=440:sample_rate=48000:d=3",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", str(cls.banner)],
            capture_output=True, timeout=120)

    def _mean_volume(self, path: Path, start: float, dur: float,
                     band: int | None = None) -> float:
        # bandpass изолирует полосу (equalizer с gain=0 ничего не режет)
        af = f"bandpass=f={band}:t=h:w=100,volumedetect" if band else "volumedetect"
        proc = system_check.run_hidden(
            [self.info.ffmpeg, "-hide_banner", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}",
             "-i", str(path), "-af", af, "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
        match = re.search(r"mean_volume:\s*(-?[\d.]+) dB", proc.stderr or "")
        self.assertIsNotNone(match, proc.stderr[-500:])
        return float(match.group(1))

    def test_render_with_audio_duck_and_mix(self):
        banner = BannerSettings(path=str(self.banner), position="top",
                                offset_y=320, scale_pct=60)
        with_b = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 25)],
                              self.tmp / "with", "blur", "libx264", banner=banner,
                              banner_mode="timed", timed_plans=[(12.0, 15.0)])[0]
        without = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 25)],
                               self.tmp / "without", "blur", "libx264")[0]
        width, height, duration = self._probe(with_b)
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 25.0, delta=0.4)
        # звук на месте и не просел вне окна вставки
        out_with = self._mean_volume(with_b, 22.0, 3.0)
        out_without = self._mean_volume(without, 22.0, 3.0)
        self.assertLess(abs(out_with - out_without), 1.5,
                        f"громкость просела: {out_with} vs {out_without}")
        # фон (220 Гц) внутри окна приглушен до ~0.2 (-14 dB) относительно клипа без баннера
        main_with = self._mean_volume(with_b, 12.5, 2.0, band=220)
        main_without = self._mean_volume(without, 12.5, 2.0, band=220)
        self.assertLess(main_with, main_without - 6.0,
                        f"duck не сработал: {main_with} vs {main_without}")
        # озвучка баннера (440 Гц) слышна внутри окна и отсутствует без баннера
        tone_with = self._mean_volume(with_b, 12.5, 2.0, band=440)
        tone_without = self._mean_volume(without, 12.5, 2.0, band=440)
        self.assertGreater(tone_with, tone_without + 10.0,
                           f"озвучка не слышна: {tone_with} vs {tone_without}")

    def test_optional_video_banner_real_file(self):
        candidates = sorted((Path(__file__).resolve().parent.parent / "assets" / "banners")
                            .glob("*.mp4"))
        if not candidates:
            self.skipTest("видеобаннер в assets/banners/*.mp4 отсутствует")
        banner_file = candidates[0]
        ffprobe = self.info.ffprobe
        duration, has_audio = processor.probe_banner_media(ffprobe, str(banner_file))
        print(f"\n{banner_file.name}: duration={duration:.2f}s has_audio={has_audio}")
        if not has_audio or duration > 12.0:
            self.skipTest("видеобаннер без аудио или слишком длинный для окна 25 с")
        window, reason = banner_timing.compute_timed_banner_window(25.0, duration)
        self.assertEqual(reason, "")
        banner = BannerSettings(path=str(banner_file), position="top",
                                offset_y=320, scale_pct=60)
        out = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 25)],
                           self.tmp / "video_banner", "blur", "libx264", banner=banner,
                           banner_mode="timed", timed_plans=[window])[0]
        width, height, _ = self._probe(out)
        self.assertEqual((width, height), (1080, 1920))
        self.assertGreater(self._mean_volume(out, window[0] + 0.5, 1.5), -40.0)

    def _probe(self, path: Path):
        proc = system_check.run_hidden(
            [self.info.ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-show_entries",
             "format=duration", "-of", "default=noprint_wrappers=1", str(path)],
            capture_output=True, text=True, timeout=60)
        vals = dict(line.split("=") for line in proc.stdout.strip().splitlines())
        return int(vals["width"]), int(vals["height"]), float(vals["duration"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
