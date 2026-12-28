"""Local-only coverage of Studio's optional edit planes."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from core import hyperframes_renderer, hyperframes_templates, processor
from core.clip_edits import ClipEdits, text_ass
from core.splitter import Segment

TOOLS = Path(__file__).resolve().parents[1] / "tools"
FFMPEG = TOOLS / "ffmpeg.exe"


class EditTests(unittest.TestCase):
    def test_inheritance(self):
        for mode in ("blur", "center", "split"):
            kwargs = {"split": processor.SplitSettings()}
            self.assertEqual(processor.build_filter_complex(mode, None, **kwargs),
                             processor.build_filter_complex(mode, None, edits=ClipEdits.parse({}), **kwargs))
        self.assertEqual(ClipEdits.parse({"clip_speed": "nan"}).speed, 1)
        self.assertEqual(ClipEdits.parse({"clip_speed": 999}).speed, 2)

    def test_manual_graphics(self):
        event = dict(manual=True, type="callout", title="Hello", x=44, y=57, scale=1.3,
                     start_sec=1, duration_sec=2, accent="#fa3223")
        mapped = hyperframes_renderer.map_clip_timeline(
            [], [event, event, dict(event, hidden=True)], clip_duration=7)
        self.assertEqual(len(mapped["events"]), 2)
        m = hyperframes_templates.build_manifest(
            duration=7, hook_text="Hook", overlay_events=mapped["events"],
            typography={"hook_x_pct": 35, "hook_y_pct": 14, "hook_font_name": "</style>",
                        "sub_size": 84, "subtitle_x_pct": 40})
        self.assertEqual([e["start_sec"] for e in m["overlay_events"]], [1, 1])
        html = hyperframes_templates.render_composition_html(m)
        for part in ("left:44.0%", "scale:1.3", "#fa3223", "left:35.0%", "left:40.0%", "vendor/gsap.min.js"):
            self.assertIn(part, html)
        self.assertNotIn("@keyframes", html)

    def test_titles_pause_and_escape(self):
        layers = ClipEdits.parse({"text_layers": [
            {"text": "gone", "hidden": True}, {"text": r"{\pos(1,2)}hello", "start_sec": 3,
             "duration_sec": 1, "x": 25, "y": 75, "color": "#00ff00"}]}).text_layers
        ass = text_ass(layers, 6, (2, 4))
        self.assertIn("0:00:05.00,0:00:06.00", ass)
        self.assertIn(r"\pos(270,1440)", ass)
        self.assertNotIn("gone", ass)
        self.assertNotIn(r"\pos(1", ass)

    @unittest.skipUnless(FFMPEG.exists(), "Windows FFmpeg bundle")
    def test_render_pixels_and_audio(self):
        def run(*cmd):
            return subprocess.check_output(cmd, timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with tempfile.TemporaryDirectory() as d:
            src, dst, ass = [Path(d) / n for n in ("in.mp4", "out.mp4", "titles.ass")]
            run(str(FFMPEG), "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=320x180:r=30",
                "-f", "lavfi", "-i", "sine=frequency=400", "-t", "1.6", str(src))
            edits = ClipEdits.parse(dict(clip_speed=2, clip_mirror=True, clip_saturation=0,
                                         clip_brightness=.05, clip_contrast=1.2,
                                         camera_box=dict(x=25, y=20, scale=.5),
                                         screen_box=dict(x=50, y=75, scale=.7),
                                         text_layers=[dict(text="TEST", size=140, x=50, y=50,
                                                           background="#00ff00", opacity=1)]))
            ass.write_text(text_ass(edits.text_layers, 1.6, None), encoding="utf-8-sig")
            cmd = processor.build_command(str(FFMPEG), src, Segment(0, 1.6), dst, "split", "libx264",
                                          split=processor.SplitSettings(), edits=edits, text_path=ass,
                                          ffmpeg_preset="ultrafast", has_audio=True)
            run(*cmd)
            durations = run(str(TOOLS / "ffprobe.exe"), "-v", "error", "-show_entries",
                            "stream=duration", "-of", "csv=p=0", str(dst)).splitlines()
            self.assertEqual(len(durations), 2)
            for value in durations:
                self.assertAlmostEqual(float(value), .8, delta=.08)
            pixels = run(str(FFMPEG), "-loglevel", "error", "-i", str(dst), "-frames:v", "1",
                         "-vf", "scale=108:192", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
            def pixel(x, y):
                offset = 3 * (108*y+x)
                return pixels[offset:offset+3]
            self.assertGreater(pixel(80, 38)[0], pixel(20, 38)[0]+25)
            self.assertLess(max(pixel(80, 38))-min(pixel(80, 38)), 8)
            self.assertTrue(any(g > r+50 for r, g in zip(pixels[::3], pixels[1::3])))
