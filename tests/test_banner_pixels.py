"""Offline pixel regressions with the same binaries as the Windows distribution."""
from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from core import banner_utils, processor
from core import horizontal_cutter as cutter
from core.splitter import Segment

TOOLS = Path(__file__).resolve().parents[1] / "tools"
FFMPEG = str(TOOLS / "ffmpeg.exe")
FFPROBE = str(TOOLS / "ffprobe.exe")


def ffmpeg(*args):
    return subprocess.check_output(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], timeout=30
    )


def frame(path, second):
    data = ffmpeg("-ss", str(second), "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-")
    return Image.open(io.BytesIO(data)).convert("RGB")


@unittest.skipUnless(Path(FFMPEG).is_file() and Path(FFPROBE).is_file(), "Windows FFmpeg bundle required")
class BannerPixels(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(cutter.runtime, "find_ffmpeg", return_value=FFMPEG))
        self.enterContext(patch.object(cutter.runtime, "find_ffprobe", return_value=FFPROBE))

    def badge(self, color):
        path = self.work / "Реклама.png"
        img = Image.new("RGBA", (160, 80), color)
        draw = ImageDraw.Draw(img)
        draw.rectangle((50, 20, 109, 59), fill="red")
        draw.rectangle((118, 20, 143, 59), fill=(255, 255, 255, 0))
        img.save(path)
        return path

    def assert_composite(self, image, width):
        x, y = image.width // 2, image.height // 2
        for offset in (-0.4, 0.32):
            rgb = image.getpixel((x + round(width * offset), y))
            self.assertTrue(rgb[2] > 220 and max(rgb[:2]) < 30, rgb)
        red = image.getpixel((x, y))
        self.assertTrue(red[0] > 220 and max(red[1:]) < 30, red)
        # Interpolated red/blue boundary should contain no green fringe.
        for dx in range(-5, 6):
            rgb = image.getpixel((x - round(width * 30 / 160) + dx, y))
            self.assertLess(rgb[1], 48, rgb)

    def test_preview_and_vertical_mp4(self):
        raw = self.work / "blue.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=blue:s=180x320:r=30:d=0.4", "-c:v", "libx264", raw)
        for mode, color in (("black", "#000000"), ("black_screen", "#040404"),
                            ("green", "#00B140"), ("green", "#99FF00")):
            with self.subTest(mode=mode, color=color):
                path = self.badge(color)
                preview = banner_utils.render_banner_preview_png(path, FFMPEG, FFPROBE, bg_mode=mode)
                png = Image.open(io.BytesIO(preview))
                self.assertEqual([png.getpixel((x, 40))[3] for x in (10, 80, 130)], [0, 255, 0])
                banner = processor.BannerSettings(path=str(path), key_mode=mode, position="center", offset_y=0)
                movie = self.work / "vertical.mp4"
                cmd = processor.build_command(
                    FFMPEG, raw, Segment(0, 0.4), movie, "center", "libx264", banner=banner,
                    has_audio=False, ffmpeg_preset="ultrafast",
                )
                subprocess.run(cmd, check=True, capture_output=True, timeout=30)
                self.assert_composite(frame(movie, 0.1), 648)

    def test_delayed_video_starts_from_first_frame(self):
        raw, badge, movie = (self.work / name for name in ("source.mp4", "anim.mp4", "result.mp4"))
        ffmpeg("-f", "lavfi", "-i", "color=blue:s=320x180:r=30:d=1.2", "-c:v", "libx264", raw)
        # Red logo only in the first 0.2 s. A running but hidden overlay
        # would have skipped it by the time the cue at 0.5 s arrives.
        ffmpeg("-f", "lavfi", "-i", "color=0x99FF00:s=160x80:r=30:d=1.2",
               "-vf", "drawbox=x=50:y=20:w=60:h=40:color=red:t=fill:enable='lt(t,0.2)'",
               "-c:v", "libx264", badge)
        spec = cutter.BannerSpec(badge, timing="custom", at_sec=0.5, position="center", chromakey=True)
        cmd = cutter.banner_command(FFMPEG, raw, movie, spec, 1.2, has_audio=False,
                                    banner_duration=0.5, banner_has_audio=False)
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        for t in (0.3, 0.85):
            self.assertGreater(frame(movie, t).getpixel((960, 540))[2], 220)
        rgb = frame(movie, 0.55)
        self.assertGreater(rgb.getpixel((960, 540))[0], 220)
        self.assertGreater(rgb.getpixel((700, 540))[2], 220)

    def test_horizontal_export_pixels(self):
        raw = self.work / "source.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=blue:s=320x180:r=30:d=1.2", "-c:v", "libx264", raw)
        source = cutter.Source(raw, raw, 1.2, 320, 180, True, cutter.fingerprint(raw), False, True)
        parts = [cutter.Segment(0, 0.6, "A"), cutter.Segment(0.6, 1.2, "B")]
        for merge in (False, True):
            for mode in ("overlay", "midroll_pause"):
                with self.subTest(merge=merge, mode=mode):
                    work = self.work / f"{merge}_{mode}"
                    work.mkdir()
                    key = "green" if merge == (mode == "overlay") else "black"
                    spec = cutter.BannerSpec(self.badge("#99FF00" if key == "green" else "black"),
                                             mode=mode, bg_mode=key, position="center", duration_sec=0.2)
                    files = cutter.Operation().export(source, parts, work, merge=merge, copy=True,
                                                      update=lambda *_: None, banner=spec)
                    self.assertEqual(len(files), 1 if merge else 2)
                    for name in files:
                        movie = work / "output" / name
                        mid = 0.6 if merge else 0.3
                        self.assert_composite(frame(movie, mid + (0.1 if mode == "midroll_pause" else 0)), 672)
                        for t in (0.05, mid * 2 - 0.05 + (0.2 if mode == "midroll_pause" else 0)):
                            self.assertGreater(frame(movie, t).getpixel((960, 540))[2], 220)
