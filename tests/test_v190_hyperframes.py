"""Офлайн-тесты v1.9.0: HyperFrames-менеджер, AI-сценарий, шаблоны и FFmpeg-композитинг."""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from core import (
    ai,
    hyperframes_renderer,
    hyperframes_script,
    hyperframes_templates,
    paths,
    processor,
    splitter,
)
from core import (
    hyperframes_manager as hf_manager,
)
from studio.server import config_bridge

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = ROOT / "tools" / "ffmpeg.exe"
FFPROBE = ROOT / "tools" / "ffprobe.exe"


class TestHyperframesManager(unittest.TestCase):
    def test_browser_detection_prefers_edge_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            edge = Path(td) / "msedge.exe"
            chrome = Path(td) / "chrome.exe"
            edge.write_bytes(b"fake-edge")
            chrome.write_bytes(b"fake-chrome")
            # Даже если Chrome передан первым, системный Edge имеет приоритет.
            picked = hf_manager.find_system_browser([chrome, edge])
            self.assertIsNotNone(picked)
            self.assertEqual(picked["kind"], "edge")
            self.assertEqual(picked["name"], "Microsoft Edge")

            with mock.patch.dict(os.environ, {"BOCUT_BROWSER_PATH": str(chrome)}, clear=False):
                resolved = hf_manager.resolve_browser(Path(td))
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["kind"], "chrome")
            self.assertEqual(resolved["source"], "env")

    def test_fallback_browser_used_only_when_system_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fallback = root / "browser" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"
            fallback.parent.mkdir(parents=True)
            fallback.write_bytes(b"fake-headless")
            with (
                mock.patch.object(hf_manager, "find_system_browser", return_value=None),
                mock.patch.dict(os.environ, {"BOCUT_BROWSER_PATH": ""}, clear=False),
            ):
                resolved = hf_manager.resolve_browser(root)
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["kind"], "chrome-headless-shell")
            self.assertEqual(resolved["source"], "downloaded")

    def test_status_not_installed_then_installed_with_fake_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "hf"
            browser = Path(td) / "msedge.exe"
            browser.write_bytes(b"fake-edge")
            with (
                mock.patch.object(hf_manager, "find_system_browser", return_value=None),
                mock.patch.object(hf_manager, "detect_system_node", return_value=None),
                mock.patch.dict(os.environ, {"BOCUT_BROWSER_PATH": ""}, clear=False),
            ):
                st0 = hf_manager.get_status(root)
                self.assertFalse(st0["installed"])
                self.assertFalse(st0["ready"])

                node_dir = root / "node"
                node_dir.mkdir(parents=True)
                (node_dir / "node.exe").write_bytes(b"fake-node")
                pkg = root / "runtime" / "node_modules" / "hyperframes"
                (pkg / "bin").mkdir(parents=True)
                (pkg / "bin" / "hyperframes.mjs").write_text("// cli", encoding="utf-8")
                (pkg / "package.json").write_text(
                    json.dumps({"version": "0.10.75", "bin": {"hyperframes": "bin/hyperframes.mjs"}}),
                    encoding="utf-8",
                )
                (root / hf_manager.MANIFEST_NAME).write_text(
                    json.dumps({"node_version": "22.19.0", "hyperframes_version": "0.10.75"}),
                    encoding="utf-8",
                )
                with mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(browser, source="system"),
                ):
                    st1 = hf_manager.get_status(root)
            self.assertTrue(st1["installed"])
            self.assertTrue(st1["ready"])
            self.assertEqual(st1["node_version"], "22.19.0")
            self.assertEqual(st1["hyperframes_version"], "0.10.75")
            self.assertEqual(st1["browser_kind"], "edge")
            self.assertTrue(st1["using_system_browser"])

    def test_install_cancel_cleans_staging_and_preserves_old_install(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            root = parent / "hf"
            old_marker = root / "keep.txt"
            root.mkdir(parents=True)
            old_marker.write_text("old", encoding="utf-8")
            browser = parent / "msedge.exe"
            browser.write_bytes(b"fake-edge")

            def fake_install_node(staging, *, cancel_event, emit, log_fn=None) -> None:
                (staging / "partial.tmp").write_text("partial", encoding="utf-8")
                raise hf_manager.HyperframesInstallCancelled("отменено в тесте")

            with (
                mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(browser, source="system"),
                ),
                mock.patch.object(hf_manager, "_install_node", side_effect=fake_install_node),
            ):
                res = hf_manager.install_hyperframes(root=root)
            self.assertFalse(res.get("ok"))
            self.assertTrue(res.get("cancelled"))
            self.assertTrue(old_marker.is_file())
            self.assertEqual(list(parent.glob(".hyperframes_tmp_*")), [])
            self.assertFalse(hf_manager.is_installed(root))

    def test_install_pre_cancelled_event_does_not_create_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "hf"
            ev = __import__("threading").Event()
            ev.set()
            res = hf_manager.install_hyperframes(cancel_event=ev, root=root)
            self.assertFalse(res.get("ok"))
            self.assertTrue(res.get("cancelled"))
            self.assertFalse(root.exists())
            self.assertEqual(list(Path(td).glob(".hyperframes_tmp_*")), [])


class TestHyperframesScript(unittest.TestCase):
    def _cfg(self) -> dict:
        return {
            "provider": "gemini",
            "api_key": "test-gemini-key",
            "base_url": "https://gateway.example/v1",
            "model": "gemini-2.5-flash",
        }

    def test_generate_scenario_with_mocked_gemini_flash(self) -> None:
        raw = json.dumps(
            {
                "events": [
                    {
                        "type": "stat_card",
                        "start_sec": 4.0,
                        "duration_sec": 2.5,
                        "title": "<b>точность</b>",
                        "value": "99%",
                        "text": "<script>alert(1)</script>",
                        "position": "top-right",
                    },
                    {
                        "type": "callout",
                        "start_sec": 7.2,
                        "duration_sec": 2.0,
                        "title": "Важно",
                        "text": "Цитата",
                        "position": "mid_left",
                    },
                ]
            },
            ensure_ascii=False,
        )
        with mock.patch.object(ai, "_chat", return_value=raw) as chat:
            events = hyperframes_script.generate_overlay_events(
                "Текст клипа про факты",
                [{"word": "текст", "start": 0.0, "end": 0.4}],
                12.0,
                title="Клип",
                hook_text="Хук",
                hook_duration=3.2,
                cfg=self._cfg(),
            )
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(chat.call_args.args[0]["model"], "gemini-2.5-flash")
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["type"], "stat_card")
        self.assertEqual(events[0]["position"], "top_right")
        self.assertEqual(events[0]["title"], "точность")
        self.assertNotIn("<script", events[0]["text"])
        self.assertNotIn("<", events[0]["title"])
        self.assertEqual(events[1]["type"], "callout")

    def test_broken_json_and_api_error_fall_back_to_empty(self) -> None:
        with mock.patch.object(ai, "_chat", return_value="not a json at all"):
            self.assertEqual(
                hyperframes_script.generate_overlay_events(
                    "текст", [], 10.0, cfg=self._cfg()
                ),
                [],
            )
        with mock.patch.object(ai, "_chat", side_effect=TimeoutError("timeout")):
            self.assertEqual(
                hyperframes_script.generate_overlay_events(
                    "текст", [], 10.0, cfg=self._cfg()
                ),
                [],
            )
        with mock.patch.object(ai, "_chat") as chat:
            self.assertEqual(
                hyperframes_script.generate_overlay_events(
                    "текст", [], 10.0, cfg={"provider": "gemini", "api_key": ""}
                ),
                [],
            )
            chat.assert_not_called()

    def test_events_timing_overlap_xss_and_limits(self) -> None:
        events = hyperframes_templates.normalize_overlay_events(
            [
                {"type": "stat_card", "start_sec": 2.0, "duration_sec": 4.0, "value": "1"},
                {"type": "callout", "start_sec": 2.5, "duration_sec": 3.0, "text": "2"},
                {"type": "emoji_pop", "start_sec": 20.0, "duration_sec": 2.0, "emoji": "🔥"},
                {"type": "bad_type", "start_sec": 1.0, "duration_sec": 2.0},
                {
                    "type": "stat_card",
                    "start_sec": 8.0,
                    "duration_sec": 1.5,
                    "value": "<img src=x onerror=alert(1)>",
                    "title": "x" * 200,
                    "position": "top_left",
                },
            ],
            10.0,
            hook_duration=3.2,
        )
        self.assertLessEqual(len(events), 4)
        for ev in events:
            self.assertIn(ev["type"], hyperframes_templates.HF_EVENT_TYPES)
            self.assertIn(ev["position"], hyperframes_templates.HF_EVENT_POSITIONS)
            self.assertGreaterEqual(ev["start_sec"], 0.0)
            self.assertLessEqual(ev["start_sec"] + ev["duration_sec"], 10.0 + 1e-6)
            self.assertNotIn("<", ev.get("value", "") + ev.get("title", "") + ev.get("text", ""))
            self.assertLessEqual(len(ev.get("title", "")), 64)
        for prev, cur in zip(events, events[1:]):
            self.assertGreaterEqual(
                cur["start_sec"] + 1e-6,
                prev["start_sec"] + prev["duration_sec"],
            )
        # top_* плашка не должна начинаться в окне хука.
        top_events = [e for e in events if e["position"].startswith("top")]
        for ev in top_events:
            self.assertGreaterEqual(ev["start_sec"], 3.2)

    def test_cancel_during_generation_raises(self) -> None:
        import threading

        ev = threading.Event()

        def fake_chat(*_args, **_kwargs):
            ev.set()
            return '{"events": []}'

        with mock.patch.object(ai, "_chat", side_effect=fake_chat):
            with self.assertRaises(Exception) as ctx:
                hyperframes_script.generate_overlay_events(
                    "текст", [], 10.0, cfg=self._cfg(), cancel_event=ev
                )
        self.assertIn("отмен", str(ctx.exception).lower())


class TestHyperframesTemplatesAndRenderer(unittest.TestCase):
    def test_templates_manifest_html_and_transparent_background(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for style in hyperframes_templates.HF_SUBTITLE_STYLES:
                manifest = hyperframes_templates.build_manifest(
                    duration=6.0,
                    style=style,
                    words=[
                        {"word": "Привет", "start": 0.0, "end": 0.4},
                        {"word": "мир", "start": 0.5, "end": 0.9},
                    ],
                    hook_text="Заголовок",
                    hook_duration=3.0,
                    progress_bar=True,
                    overlay_events=[
                        {
                            "type": "stat_card",
                            "start_sec": 3.5,
                            "duration_sec": 2.0,
                            "title": "точность",
                            "value": "99%",
                            "position": "top_right",
                        }
                    ],
                )
                self.assertEqual(manifest["style"], style)
                self.assertEqual(manifest["width"], 1080)
                self.assertEqual(manifest["height"], 1920)
                self.assertEqual(manifest["fps"], 30)
                self.assertTrue(manifest["layers"]["kinetic_subtitles"])
                self.assertTrue(manifest["layers"]["hook"])
                self.assertTrue(manifest["layers"]["progress_bar"])
                self.assertTrue(manifest["layers"]["overlay_events"])
                html = hyperframes_templates.render_composition_html(manifest)
                self.assertIn('data-composition-id="bocut_hf"', html)
                self.assertIn("background:transparent!important", html)
                self.assertIn(f"hf-style-{style}", html)
                self.assertIn("hf-progress-fill", html)
                self.assertIn("hf-hook-show", html)
                self.assertIn("hf-phrase-show", html)
                self.assertIn(f"hf-word-{style}", html)
                self.assertNotIn("window.addEventListener", html)
                paths_written = hyperframes_templates.write_composition(Path(td) / style, manifest)
                self.assertTrue(paths_written["html"].is_file())
                saved = json.loads(paths_written["manifest"].read_text(encoding="utf-8"))
                self.assertEqual(saved["style"], style)

    def test_html_escapes_xss_in_hook_words_and_events(self) -> None:
        manifest = hyperframes_templates.build_manifest(
            duration=8.0,
            style="pop",
            words=[{"word": "<b>слово</b>", "start": 0.0, "end": 0.5}],
            hook_text="<script>alert(1)</script>",
            overlay_events=[
                {
                    "type": "callout",
                    "start_sec": 4.0,
                    "duration_sec": 2.0,
                    "title": "<img src=x onerror=alert(1)>",
                    "text": "</script><script>alert(2)</script>",
                    "position": "mid_left",
                }
            ],
        )
        html = hyperframes_templates.render_composition_html(manifest)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("</script><script>", html)
        self.assertIn("слово", html)
        self.assertNotIn("<b>", html)

    def test_timeline_mapping_pause_uniquify_and_music_cap(self) -> None:
        mapped = hyperframes_renderer.map_clip_timeline(
            [
                {"word": "до", "start": 1.0, "end": 2.0},
                {"word": "после", "start": 6.0, "end": 7.0},
                {"word": "скрыто", "start": 6.1, "end": 6.3, "hidden": True},
            ],
            [
                {
                    "type": "callout",
                    "start_sec": 6.0,
                    "duration_sec": 2.0,
                    "text": "после паузы",
                    "position": "mid_left",
                }
            ],
            clip_duration=10.0,
            pause_window=(3.0, 5.0),
            trim_start=0.5,
            trim_end=0.5,
            speed=2.0,
            plan_active=True,
        )
        # 10с + 2с паузы - 1с trim = 11с исходника -> /2 = 5.5с контента (+0.05 запас)
        self.assertAlmostEqual(mapped["content_duration"], 5.5, places=3)
        self.assertAlmostEqual(mapped["duration"], 5.55, places=3)
        self.assertEqual(len(mapped["words"]), 2)
        self.assertAlmostEqual(mapped["words"][0]["start"], 0.25, places=3)
        # слово после паузы: 6 + 2 = 8; (8 - 0.5) / 2 = 3.75
        self.assertAlmostEqual(mapped["words"][1]["start"], 3.75, places=3)
        self.assertAlmostEqual(mapped["events"][0]["start_sec"], 3.75, places=3)
        self.assertTrue(math.isfinite(mapped["duration"]))

        cap = hyperframes_renderer.map_clip_timeline(
            [{"word": "поздно", "start": 65.0, "end": 66.0}],
            [],
            clip_duration=70.0,
            music_active=True,
        )
        self.assertLessEqual(cap["duration"], 59.0 + 1e-6)
        self.assertEqual(cap["words"], [])

    def test_render_overlay_skips_empty_and_falls_back_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "clip"
            skipped = hyperframes_renderer.render_overlay(
                out_dir=out_dir,
                duration=5.0,
                words=[],
                hook_text="",
                progress_bar=False,
                events=[],
            )
            self.assertFalse(skipped["ok"])
            self.assertTrue(skipped.get("skipped"))

            with mock.patch.object(
                hf_manager,
                "render_project",
                side_effect=hf_manager.HyperframesRenderError("boom"),
            ):
                failed = hyperframes_renderer.render_overlay(
                    out_dir=Path(td) / "clip2",
                    duration=6.0,
                    words=[{"word": "Тест", "start": 0.0, "end": 0.5}],
                    hook_text="Хук",
                    progress_bar=True,
                )
            self.assertFalse(failed["ok"])
            self.assertIn("boom", failed["error"])
            self.assertTrue((Path(td) / "clip2" / "project" / "index.html").is_file())

    def test_config_bridge_forwards_hyperframes_fields(self) -> None:
        defaults = config_bridge.default_studio_config()
        self.assertFalse(defaults["hf_enabled"])
        self.assertEqual(defaults["hf_subtitle_style"], "pop")
        merged = config_bridge.merge_studio_config(
            {},
            {
                "hf_enabled": True,
                "hf_subtitle_style": "neon",
                "hf_ai_overlays": True,
                "hf_progress_bar": True,
                "hf_overlay_events": [
                    {"type": "stat_card", "start_sec": 1.0, "duration_sec": 2.0, "value": "1"}
                ],
            },
        )
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        job = config_bridge.build_job_config("input.mp4", merged, sysinfo, Path("out"))
        self.assertTrue(job.hf_enabled)
        self.assertEqual(job.hf_subtitle_style, "neon")
        self.assertTrue(job.hf_ai_overlays)
        self.assertTrue(job.hf_progress_bar)
        self.assertEqual(len(job.hf_overlay_events or []), 1)
        bad = config_bridge.merge_studio_config({}, {"hf_subtitle_style": "unknown-style"})
        self.assertEqual(bad["hf_subtitle_style"], "pop")


class TestHyperframesFFmpegComposite(unittest.TestCase):
    @unittest.skipUnless(FFMPEG.is_file() and FFPROBE.is_file(), "tools/ffmpeg.exe отсутствует")
    def test_real_ffmpeg_alpha_composite_with_banner_and_music(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) База: синее видео 1080x1920 0.5с.
            base = root / "base.mp4"
            proc = subprocess.run(
                [
                    str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=0x0000FF:s=1080x1920:r=30:d=0.5",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(base),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])

            # 2) Прозрачный оверлей HyperFrames-формата: красный прямоугольник на прозрачном фоне.
            ov_png = root / "overlay.png"
            img = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rectangle((100, 100, 300, 300), fill=(255, 0, 0, 255))
            draw.rectangle((400, 400, 600, 600), fill=(0, 255, 0, 128))
            img.save(ov_png)
            overlay = root / "overlay.webm"
            proc = subprocess.run(
                [
                    str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                    "-loop", "1", "-framerate", "30", "-i", str(ov_png), "-t", "0.5",
                    "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0",
                    str(overlay),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])

            # 3) Баннер (зелёный) и музыка (короткий WAV, зацикливается FFmpeg).
            banner = root / "banner.png"
            bimg = Image.new("RGBA", (400, 200), (0, 255, 0, 255))
            bimg.save(banner)
            music = root / "music.wav"
            proc = subprocess.run(
                [
                    str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=0.6",
                    "-c:a", "pcm_s16le", str(music),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])

            banner_settings = processor.BannerSettings(
                path=str(banner), position="center", offset_y=0, scale_pct=20, key_mode="off"
            )
            out_mp4 = root / "out.mp4"
            bogus_ass = root / "must_not_be_used.ass"
            with mock.patch.object(paths, "resolve_music_path", return_value=music):
                cmd = processor.build_command(
                    str(FFMPEG),
                    str(base),
                    splitter.Segment(0.0, 0.4),
                    str(out_mp4),
                    "center",
                    "libx264",
                    banner=banner_settings,
                    subtitles=bogus_ass,
                    has_audio=False,
                    hyperframes_overlay_path=str(overlay),
                    music_file="music.wav",
                    music_volume=0.2,
                    ffmpeg_threads=2,
                )
            joined = " ".join(cmd)
            self.assertIn("libvpx-vp9", cmd)
            self.assertIn("overlay=x=0:y=0:format=rgb:alpha=straight", joined)
            self.assertNotIn("ass=", joined)
            self.assertIn("-stream_loop", cmd)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, (proc.stderr or "")[-1500:] + " | " + joined[-1500:])

            frame = root / "frame.png"
            proc = subprocess.run(
                [
                    str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(out_mp4), "-frames:v", "1", str(frame),
                ],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])
            pix = Image.open(frame).convert("RGB")

            r, g, b = pix.getpixel((200, 200))  # красная графика HyperFrames
            self.assertGreater(r, 200)
            self.assertLess(g, 60)
            self.assertLess(b, 60)

            r, g, b = pix.getpixel((900, 900))  # прозрачная зона: реальный синий цвет видео
            self.assertLess(r, 60)
            self.assertLess(g, 60)
            self.assertGreater(b, 200)

            r, g, b = pix.getpixel((540, 960))  # баннер по центру
            self.assertLess(r, 80)
            self.assertGreater(g, 150)
            self.assertLess(b, 80)

            # Альфа 50% зелёного поверх синего даёт смесь, а не чёрный/чистый зелёный.
            r, g, b = pix.getpixel((500, 500))
            self.assertGreater(b, 80)
            self.assertGreater(g, 80)

            probe = subprocess.run(
                [
                    str(FFPROBE), "-v", "error", "-select_streams", "a:0",
                    "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(out_mp4),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual((probe.stdout or "").strip(), "audio")

    @unittest.skipUnless(FFMPEG.is_file() and FFPROBE.is_file(), "tools/ffmpeg.exe отсутствует")
    def test_music_59s_cap_and_ass_disabled_in_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            overlay = root / "overlay.webm"
            overlay.write_bytes(b"fake-overlay")  # только для сборки команды, без запуска FFmpeg
            music = root / "music.wav"
            music.write_bytes(b"fake-music")
            with mock.patch.object(paths, "resolve_music_path", return_value=music):
                cmd = processor.build_command(
                    str(FFMPEG),
                    str(root / "in.mp4"),
                    splitter.Segment(0.0, 70.0),
                    str(root / "out.mp4"),
                    "center",
                    "libx264",
                    subtitles=root / "sub.ass",
                    has_audio=False,
                    hyperframes_overlay_path=str(overlay),
                    music_file="music.wav",
                )
            joined = " ".join(cmd)
            self.assertNotIn("ass=", joined)
            self.assertIn(str(overlay), cmd)
            self.assertIn("overlay=x=0:y=0:format=rgb:alpha=straight", joined)
            limit = cmd[cmd.index("-t") + 1] if "-t" in cmd else ""
            self.assertTrue(limit)
            self.assertLessEqual(float(limit), 59.0 + 1e-6)
            self.assertIn("atrim=0:58.980", joined)

    def test_build_filter_complex_overlay_order_and_ass_suppression(self) -> None:
        graph = processor.build_filter_complex(
            "center",
            None,
            subtitles="sub.ass",
            hyperframes_overlay_path="overlay.webm",
            hyperframes_input_idx=1,
        )
        self.assertNotIn("ass=", graph)
        self.assertIn("[1:v]format=rgba", graph)
        self.assertIn("[hf_ov]", graph)
        self.assertTrue(graph.endswith("[vout]"))


class TestHyperframesApi(unittest.TestCase):
    def test_status_install_cancel_remove_endpoints(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server.app import create_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = create_app(
                db=StudioDB(root / "studio.db"),
                web_dist=root / "no_dist",
                api_token="hf-test-token",
                server_port=8765,
            )
            client = TestClient(app, headers={"X-API-Token": "hf-test-token"})
            fake_status = {
                "installed": False,
                "ready": False,
                "installing": False,
                "progress_pct": 0.0,
                "stage": "",
                "error": "",
                "browser_found": False,
                "install_dir": str(root),
            }
            with (
                mock.patch.object(hf_manager, "get_status", return_value=dict(fake_status)),
                mock.patch.object(
                    hf_manager,
                    "start_install",
                    return_value={"ok": True, "started": True, **fake_status, "installing": True},
                ) as start,
                mock.patch.object(
                    hf_manager,
                    "cancel_install",
                    return_value={**fake_status, "installing": False},
                ) as cancel,
                mock.patch.object(
                    hf_manager,
                    "remove_hyperframes",
                    return_value={"ok": True, "removed": False, **fake_status},
                ),
            ):
                r = client.get("/api/hyperframes/status")
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()["installed"])
                r = client.post("/api/hyperframes/install", json={"force": True})
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json().get("started"))
                start.assert_called_once_with(force=True)
                r = client.post("/api/hyperframes/cancel")
                self.assertEqual(r.status_code, 200)
                cancel.assert_called_once()
                r = client.delete("/api/hyperframes")
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json().get("ok"))


if __name__ == "__main__":
    unittest.main()
