"""Офлайн-тесты v1.9.0: HyperFrames-менеджер, AI-сценарий, шаблоны и FFmpeg-композитинг."""
from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from core import (
    ai,
    ai_assistant,
    hardware,
    hyperframes_renderer,
    hyperframes_script,
    hyperframes_templates,
    paths,
    pipeline,
    processor,
    runtime,
    splitter,
)
from core import (
    hyperframes_manager as hf_manager,
)
from studio.server import config_bridge

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = ROOT / "tools" / "ffmpeg.exe"
FFPROBE = ROOT / "tools" / "ffprobe.exe"


def _fake_hw(*, cores: int = 8, ram: float = 16.0, encoders: list[str] | None = None,
             gpu: str = "Test GPU"):
    return SimpleNamespace(
        cpu_physical_cores=cores,
        cpu_logical_cores=cores * 2,
        ram_total_gb=ram,
        encoders=list(encoders if encoders is not None else ["h264_nvenc", "libx264"]),
        gpu_name=gpu,
    )


def _make_fake_runtime(root: Path, *, version: str = "0.10.75", with_gsap: bool = True) -> Path:
    root = Path(root)
    node = root / "node" / "node.exe"
    node.parent.mkdir(parents=True, exist_ok=True)
    node.write_bytes(b"fake-node")
    pkg = root / "runtime" / "node_modules" / "hyperframes"
    (pkg / "bin").mkdir(parents=True, exist_ok=True)
    (pkg / "bin" / "hyperframes.mjs").write_text("// cli\n", encoding="utf-8")
    (pkg / "package.json").write_text(
        json.dumps({"version": version, "bin": {"hyperframes": "bin/hyperframes.mjs"}}),
        encoding="utf-8",
    )
    if with_gsap:
        gsap = pkg / "dist" / "vendor" / "npm" / "gsap@3.14.2" / "dist" / "gsap.min.js"
        gsap.parent.mkdir(parents=True, exist_ok=True)
        gsap.write_text("// local gsap\n", encoding="utf-8")
    (root / hf_manager.MANIFEST_NAME).write_text(
        json.dumps({"node_version": "22.19.0", "hyperframes_version": version}),
        encoding="utf-8",
    )
    return root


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
                mock.patch.object(hardware, "detect_hardware", return_value=_fake_hw()),
                mock.patch.dict(os.environ, {"BOCUT_BROWSER_PATH": ""}, clear=False),
            ):
                st0 = hf_manager.get_status(root)
                self.assertFalse(st0["installed"])
                self.assertFalse(st0["ready"])
                self.assertEqual(st0["runtime_source"], "none")
                self.assertEqual(st0["cache_dir"], str(hf_manager.cache_root()))

                _make_fake_runtime(root)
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
            self.assertEqual(st1["performance_advice"]["status"], "ok")
            self.assertEqual(st1["cache_dir"], str(hf_manager.cache_root()))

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


    def test_bundled_runtime_auto_detected_user_override_and_removal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            app_dir = base / "Program Files" / "boCut Studio"
            data_dir = base / "Данные пользователя"
            bundled = _make_fake_runtime(app_dir / "tools" / "hyperframes")
            edge = base / "Program Files" / "Edge" / "msedge.exe"
            edge.parent.mkdir(parents=True)
            edge.write_bytes(b"fake-edge")
            user_root = data_dir / "tools" / "hyperframes"
            env = {
                "BOCUT_DATA_DIR": str(data_dir),
                "BOCUT_HYPERFRAMES_DIR": "",
                "BOCUT_BROWSER_PATH": "",
            }
            with (
                mock.patch.object(runtime, "app_dir", return_value=app_dir),
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(hf_manager, "detect_system_node", return_value=None),
                mock.patch.object(hardware, "detect_hardware", return_value=_fake_hw()),
                mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(edge, source="system"),
                ),
            ):
                st = hf_manager.get_status()
                self.assertTrue(st["installed"])
                self.assertTrue(st["ready"])
                self.assertEqual(st["runtime_source"], "bundled")
                self.assertTrue(st["bundled"])
                self.assertEqual(Path(st["install_dir"]), bundled)
                self.assertEqual(Path(st["user_install_dir"]), user_root)
                self.assertEqual(Path(st["cache_dir"]), data_dir / "cache" / "hyperframes")
                self.assertEqual(hf_manager.install_root(), user_root)
                self.assertNotEqual(hf_manager.install_root(), bundled)

                # Пользовательский override имеет приоритет над встроенным.
                _make_fake_runtime(user_root)
                st_user = hf_manager.get_status()
                self.assertEqual(st_user["runtime_source"], "user")
                self.assertEqual(Path(st_user["install_dir"]), user_root)
                self.assertTrue(st_user["bundled_available"])
                removed = hf_manager.remove_hyperframes()
                self.assertTrue(removed["removed"])
                self.assertTrue((bundled / "node" / "node.exe").is_file())
                st_back = hf_manager.get_status()
                self.assertEqual(st_back["runtime_source"], "bundled")
                # Повторное удаление не трогает встроенный бандл.
                again = hf_manager.remove_hyperframes()
                self.assertFalse(again["removed"])
                self.assertTrue((bundled / "node" / "node.exe").is_file())

    def test_performance_advice_weak_pc_vs_ok(self) -> None:
        weak = hf_manager.build_performance_advice(
            _fake_hw(cores=4, ram=8.0, encoders=["libx264"], gpu="")
        )
        self.assertEqual(weak["status"], "weak_pc")
        self.assertTrue(weak["weak"])
        self.assertIn("4 ядра", weak["reason"])
        self.assertIn("8 ГБ RAM", weak["reason"])
        self.assertIn("без GPU-кодирования", weak["reason"])
        self.assertIn("отключить", weak["reason"])
        ok = hf_manager.build_performance_advice(
            _fake_hw(cores=8, ram=16.0, encoders=["h264_nvenc", "libx264"])
        )
        self.assertEqual(ok["status"], "ok")
        self.assertFalse(ok["weak"])
        self.assertIn("подходит", ok["reason"])

    def test_readonly_bundled_render_uses_external_cache_and_cyrillic_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            app_dir = base / "Program Files" / "boCut Studio"
            data_dir = base / "Данные пользователя"
            bundled = _make_fake_runtime(app_dir / "tools" / "hyperframes")
            edge = base / "msedge.exe"
            edge.write_bytes(b"fake-edge")
            env = {
                "BOCUT_DATA_DIR": str(data_dir),
                "BOCUT_HYPERFRAMES_DIR": "",
                "BOCUT_BROWSER_PATH": "",
                "GEMINI_API_KEY": "super-secret-key",
                "BOCUT_API_TOKEN": "super-secret-token",
            }
            project = base / "Проект с пробелами и кириллицей"
            project.mkdir()
            (project / "index.html").write_text("<html></html>", encoding="utf-8")
            output = base / "Готовый оверлей.webm"
            captured: dict = {}
            markers: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                out = Path(cmd[cmd.index("--output") + 1])
                out.write_bytes(b"x" * 128)
                return 0, ""

            before = {p.relative_to(bundled) for p in bundled.rglob("*")}
            with (
                mock.patch.object(runtime, "app_dir", return_value=app_dir),
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(hf_manager, "detect_system_node", return_value=None),
                mock.patch.object(hardware, "detect_hardware", return_value=_fake_hw()),
                mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(edge, source="system"),
                ),
                mock.patch.object(hf_manager, "_run_cancellable", side_effect=fake_run),
                mock.patch.object(
                    hf_manager,
                    "_kill_processes_for_markers",
                    side_effect=lambda ms: markers.append(list(ms)) or 0,
                ),
            ):
                res = hf_manager.render_project(
                    project, output, fps=30, quality="draft", ffmpeg=FFMPEG, ffprobe=FFPROBE
                )
            self.assertTrue(res["ok"])
            self.assertTrue(output.is_file())
            after = {p.relative_to(bundled) for p in bundled.rglob("*")}
            self.assertEqual(before, after, "рендер не должен писать в read-only бандл")
            kwargs = captured["kwargs"]
            env_extra = kwargs["env_extra"]
            cache = data_dir / "cache" / "hyperframes"
            self.assertEqual(Path(env_extra["HYPERFRAMES_CACHE_DIR"]), cache)
            self.assertEqual(Path(env_extra["HYPERFRAMES_EXTRACT_CACHE_DIR"]), cache / "extract")
            self.assertEqual(Path(env_extra["NPM_CONFIG_CACHE"]), cache / "npm-cache")
            self.assertTrue(str(env_extra["TMP"]).startswith(str(cache)))
            self.assertTrue(str(env_extra["LOCALAPPDATA"]).startswith(str(cache)))
            self.assertNotIn("super-secret-key", " ".join(env_extra.values()))
            self.assertNotIn("super-secret-token", " ".join(env_extra.values()))
            self.assertEqual(Path(kwargs["cwd"]), project.resolve())
            # Аргументы передаются списком, кириллица/пробелы не ломаются.
            self.assertIn(str(project.resolve()), captured["cmd"])
            self.assertIn(str(output.resolve()), captured["cmd"])
            # Временный профиль/каталог рендера удалён, маркер передан уборщику.
            self.assertTrue(markers)
            self.assertEqual(list((cache / "tmp").glob("render_*")), [])

    def test_render_timeout_cleans_temp_and_kills_markers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            app_dir = base / "app"
            data_dir = base / "data"
            _make_fake_runtime(app_dir / "tools" / "hyperframes")
            edge = base / "msedge.exe"
            edge.write_bytes(b"fake-edge")
            markers: list[list[str]] = []
            project = base / "project"
            project.mkdir()
            output = base / "out.webm"
            env = {
                "BOCUT_DATA_DIR": str(data_dir),
                "BOCUT_HYPERFRAMES_DIR": "",
                "BOCUT_BROWSER_PATH": "",
            }
            with (
                mock.patch.object(runtime, "app_dir", return_value=app_dir),
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(hf_manager, "detect_system_node", return_value=None),
                mock.patch.object(hardware, "detect_hardware", return_value=_fake_hw()),
                mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(edge, source="system"),
                ),
                mock.patch.object(
                    hf_manager,
                    "_run_cancellable",
                    side_effect=hf_manager.HyperframesTimeoutError("timeout"),
                ),
                mock.patch.object(
                    hf_manager,
                    "_kill_processes_for_markers",
                    side_effect=lambda ms: markers.append(list(ms)) or 0,
                ),
            ):
                with self.assertRaises(hf_manager.HyperframesTimeoutError):
                    hf_manager.render_project(
                        project, output, ffmpeg=FFMPEG, ffprobe=FFPROBE
                    )
            self.assertTrue(markers)
            cache = data_dir / "cache" / "hyperframes"
            self.assertEqual(list((cache / "tmp").glob("render_*")), [])

    def test_run_cancellable_timeout_kills_process_and_raises_timeout(self) -> None:
        started = time.monotonic()
        with self.assertRaises(hf_manager.HyperframesTimeoutError):
            hf_manager._run_cancellable(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                timeout=0.4,
                keep_proxy_env=False,
            )
        self.assertLess(time.monotonic() - started, 8.0)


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
                self.assertIn("./vendor/gsap.min.js", html)
                self.assertIn("gsap.timeline({ paused: true })", html)
                self.assertIn("window.__timelines['bocut_hf']", html)
                self.assertNotIn("@keyframes", html)
                self.assertNotIn("animation-name", html)
                self.assertNotIn("filter:drop-shadow", html)
                self.assertNotIn("cdn.", html.lower())
                self.assertNotIn("window.addEventListener", html)
                gsap_src = Path(td) / "gsap.min.js"
                gsap_src.write_text("// local gsap\n", encoding="utf-8")
                paths_written = hyperframes_templates.write_composition(
                    Path(td) / style, manifest, gsap_source=gsap_src
                )
                self.assertTrue(paths_written["html"].is_file())
                self.assertTrue((Path(td) / style / "vendor" / "gsap.min.js").is_file())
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

    def test_slow_motion_hint_for_long_render_and_timeout(self) -> None:
        normal = hyperframes_renderer.make_slow_motion_hint(20.0, 20.0)
        self.assertIsNone(normal)
        hint = hyperframes_renderer.make_slow_motion_hint(48.0, 10.0)
        self.assertIsNotNone(hint)
        self.assertEqual(hint["type"], "hyperframes_slow")
        self.assertEqual(hint["action"], "disable_hyperframes")
        self.assertIn("48", hint["message"])
        self.assertIn("отключить", hint["message"])
        self.assertAlmostEqual(hint["ratio"], 4.8, places=2)
        timed = hyperframes_renderer.make_slow_motion_hint(12.0, 10.0, timed_out=True)
        self.assertIsNotNone(timed)
        self.assertTrue(timed["timed_out"])
        self.assertIn("таймаут", timed["message"])

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "overlay"
            manifest_words = [{"word": "Тест", "start": 0.0, "end": 0.5}]
            with mock.patch.object(
                hf_manager,
                "render_project",
                side_effect=hf_manager.HyperframesTimeoutError("timed out"),
            ):
                res = hyperframes_renderer.render_overlay(
                    out_dir=out_dir,
                    duration=10.0,
                    words=manifest_words,
                    timeout=1.0,
                )
            self.assertFalse(res["ok"])
            self.assertTrue(res["timed_out"])
            self.assertTrue(res["slow"])
            self.assertEqual(res["slow_motion_hint"]["action"], "disable_hyperframes")
            self.assertIn("таймаут", res["slow_motion_hint"]["message"])

            with (
                mock.patch.object(
                    hf_manager,
                    "render_project",
                    return_value={"ok": True, "path": str(Path(td) / "x.webm"), "bytes": 100},
                ),
                mock.patch.object(
                    hyperframes_renderer.time,
                    "monotonic",
                    side_effect=[100.0, 148.0],
                ),
            ):
                slow_res = hyperframes_renderer.render_overlay(
                    out_dir=Path(td) / "overlay2",
                    duration=10.0,
                    words=manifest_words,
                )
            self.assertTrue(slow_res["ok"])
            self.assertTrue(slow_res["slow"])
            self.assertIn("48", slow_res["slow_motion_hint"]["message"])

    def test_default_enabled_and_explicit_false_respected(self) -> None:
        defaults = config_bridge.default_studio_config()
        self.assertTrue(defaults["hf_enabled"])
        self.assertTrue(
            pipeline.JobConfig.__dataclass_fields__["hf_enabled"].default is True
        )
        self.assertTrue(
            config_bridge.merge_studio_config({}, {})["hf_enabled"]
        )
        old_false = {"hf_enabled": False, "clip_len": 30.0}
        merged_false = config_bridge.merge_studio_config(old_false, {})
        self.assertFalse(merged_false["hf_enabled"])
        override_false = config_bridge.merge_studio_config(
            {"hf_enabled": True}, {"hf_enabled": False}
        )
        self.assertFalse(override_false["hf_enabled"])
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        job_per_clip_off = config_bridge.build_job_config(
            "input.mp4",
            {"hf_enabled": True},
            sysinfo,
            Path("out"),
            overrides={"hf_enabled": False},
        )
        self.assertFalse(job_per_clip_off.hf_enabled)
        job_default = config_bridge.build_job_config(
            "input.mp4", {"clip_len": 15.0}, sysinfo, Path("out")
        )
        self.assertTrue(job_default.hf_enabled)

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
        self.assertTrue(defaults["hf_enabled"])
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

    def test_graceful_fallback_to_ass_when_runtime_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "in.mp4"
            src.write_bytes(b"x" * 1024)
            ass = root / "sub.ass"
            ass.write_text("[Events]\n", encoding="utf-8")
            captured: list[list[str]] = []

            def fake_render_clip(self, cmd, duration, **kwargs):
                captured.append(list(cmd))
                out = Path(cmd[-1])
                out.write_bytes(b"x" * 20000)
                return out

            with (
                mock.patch.object(processor, "has_audio_stream", return_value=False),
                mock.patch.object(processor, "has_video_stream", return_value=True),
                mock.patch.object(processor, "measure_loudness", return_value=None),
                mock.patch.object(processor, "_prepare_ascii_subtitle", return_value=(ass, None)),
                mock.patch.object(processor, "_safe_ascii_fonts_dir", return_value=None),
                mock.patch.object(hf_manager, "is_ready", return_value=False),
                mock.patch.object(processor.Renderer, "render_clip", autospec=True, side_effect=fake_render_clip),
            ):
                logs: list[str] = []
                processor.render_clips(
                    "ffmpeg",
                    str(src),
                    [splitter.Segment(0.0, 1.0)],
                    root / "out",
                    "center",
                    "libx264",
                    subtitle_paths=[ass],
                    hyperframes_enabled=True,
                    hyperframes_words=[[{"word": "Тест", "start": 0.0, "end": 0.8}]],
                    log=logs.append,
                )
            self.assertEqual(len(captured), 1)
            joined = " ".join(captured[0])
            self.assertIn("ass=", joined)
            self.assertNotIn("overlay=x=0:y=0:format=rgb:alpha=straight", joined)
            self.assertTrue(any("не готова" in line for line in logs))

    def test_processor_emits_hyperframes_stats_and_slow_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "in.mp4"
            src.write_bytes(b"x" * 1024)
            ass = root / "sub.ass"
            ass.write_text("[Events]\n", encoding="utf-8")
            hint = hyperframes_renderer.make_slow_motion_hint(48.0, 10.0, timed_out=True)
            stats_seen: list[dict] = []
            logs: list[str] = []

            def fake_overlay(**kwargs):
                return {
                    "ok": False,
                    "error": "timeout",
                    "timed_out": True,
                    "hf_render_sec": 48.0,
                    "slow": True,
                    "slow_motion_hint": hint,
                }

            def fake_render_clip(self, cmd, duration, **kwargs):
                out = Path(cmd[-1])
                out.write_bytes(b"x" * 20000)
                return out

            with (
                mock.patch.object(processor, "has_audio_stream", return_value=False),
                mock.patch.object(processor, "has_video_stream", return_value=True),
                mock.patch.object(processor, "measure_loudness", return_value=None),
                mock.patch.object(processor, "_prepare_ascii_subtitle", return_value=(ass, None)),
                mock.patch.object(processor, "_safe_ascii_fonts_dir", return_value=None),
                mock.patch.object(hf_manager, "is_ready", return_value=True),
                mock.patch.object(
                    hyperframes_renderer, "render_overlay", side_effect=fake_overlay
                ),
                mock.patch.object(
                    processor.Renderer, "render_clip", autospec=True, side_effect=fake_render_clip
                ),
            ):
                processor.render_clips(
                    "ffmpeg",
                    str(src),
                    [splitter.Segment(0.0, 4.0)],
                    root / "out",
                    "center",
                    "libx264",
                    subtitle_paths=[ass],
                    hyperframes_enabled=True,
                    hyperframes_words=[[{"word": "Тест", "start": 0.0, "end": 0.8}]],
                    log=logs.append,
                    on_hyperframes_stats=stats_seen.append,
                )
            self.assertEqual(len(stats_seen), 1)
            stat = stats_seen[0]
            self.assertEqual(stat["clip_index"], 1)
            self.assertTrue(stat["slow"])
            self.assertTrue(stat["timed_out"])
            self.assertTrue(stat["fallback"])
            self.assertEqual(stat["hf_render_sec"], 48.0)
            self.assertIn("clip_dur", stat)
            self.assertIn("hf_render_ratio", stat)
            self.assertEqual(stat["slow_motion_hint"]["action"], "disable_hyperframes")
            self.assertTrue(any("таймаут" in line for line in logs))


class TestHyperframesApi(unittest.TestCase):
    def test_status_install_cancel_remove_endpoints_and_auth(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server.app import create_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = StudioDB(root / "studio.db")
            app = create_app(
                db=db,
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
                "performance_advice": {"status": "ok", "reason": "ok"},
            }
            state = dict(fake_status)

            def fake_start(force=False):
                state["installing"] = True
                return {"ok": True, "started": True, **state}

            with (
                mock.patch.object(hf_manager, "get_status", side_effect=lambda: dict(state)),
                mock.patch.object(hf_manager, "start_install", side_effect=fake_start) as start,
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
                # Без X-API-Token все /api/hyperframes/* закрыты middleware.
                unauth = TestClient(app)
                for method, path in (
                    ("GET", "/api/hyperframes/status"),
                    ("POST", "/api/hyperframes/install"),
                    ("POST", "/api/hyperframes/cancel"),
                    ("DELETE", "/api/hyperframes"),
                ):
                    rr = unauth.request(method, path)
                    self.assertEqual(rr.status_code, 401, f"{method} {path}")

                r = client.get("/api/hyperframes/status")
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()["installed"])
                self.assertEqual(r.json()["performance_advice"]["status"], "ok")
                r = client.post("/api/hyperframes/install", json={"force": True})
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json().get("started"))
                start.assert_called_once_with(force=True)
                # Повторный параллельный install → 409, второй запуск не происходит.
                r2 = client.post("/api/hyperframes/install", json={"force": True})
                self.assertEqual(r2.status_code, 409)
                self.assertEqual(start.call_count, 1)
                state["installing"] = False
                r = client.post("/api/hyperframes/cancel")
                self.assertEqual(r.status_code, 200)
                cancel.assert_called_once()
                r = client.delete("/api/hyperframes")
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json().get("ok"))

            # Один клик «Отключить моушн-графику» из подсказки проекта.
            proj = db.create_project(
                "Тест",
                "in.mp4",
                "video",
                {"hf_enabled": True, "clip_len": 30},
                project_id="p_hf_disable",
            )
            hint = hyperframes_renderer.make_slow_motion_hint(48.0, 10.0)
            db.update_project(
                proj["id"],
                checkpoint={"slow_motion_hint": hint, "hyperframes_stats": [{"hf_render_sec": 48}]},
            )
            detail = client.get(f"/api/projects/{proj['id']}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(
                detail.json()["project"]["slow_motion_hint"]["action"],
                "disable_hyperframes",
            )
            r = client.post(f"/api/projects/{proj['id']}/hyperframes/disable")
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["ok"])
            self.assertFalse(body["project"]["config"]["hf_enabled"])
            self.assertIsNone(body["project"]["slow_motion_hint"])
            self.assertFalse(db.get_project(proj["id"])["config"]["hf_enabled"])

    def test_status_endpoint_reports_weak_pc_advice(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server.app import create_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            db = StudioDB(base / "studio.db")
            app = create_app(
                db=db,
                web_dist=base / "no_dist",
                api_token="hf-test-token",
                server_port=8765,
            )
            client = TestClient(app, headers={"X-API-Token": "hf-test-token"})
            app_dir = base / "app"
            _make_fake_runtime(app_dir / "tools" / "hyperframes")
            edge = base / "msedge.exe"
            edge.write_bytes(b"fake-edge")
            env = {
                "BOCUT_DATA_DIR": str(base / "data"),
                "BOCUT_HYPERFRAMES_DIR": "",
                "BOCUT_BROWSER_PATH": "",
            }
            with (
                mock.patch.object(runtime, "app_dir", return_value=app_dir),
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(hf_manager, "detect_system_node", return_value=None),
                mock.patch.object(
                    hf_manager,
                    "find_system_browser",
                    return_value=hf_manager._browser_entry_for_path(edge, source="system"),
                ),
                mock.patch.object(
                    hardware,
                    "detect_hardware",
                    return_value=_fake_hw(cores=4, ram=8.0, encoders=["libx264"], gpu=""),
                ),
            ):
                r = client.get("/api/hyperframes/status")
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertTrue(data["ready"])
            self.assertEqual(data["runtime_source"], "bundled")
            self.assertEqual(data["performance_advice"]["status"], "weak_pc")
            self.assertIn("4 ядра", data["performance_advice"]["reason"])

    def test_ai_diagnose_context_and_disable_hyperframes_action(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server.app import create_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            db = StudioDB(base / "studio.db")
            app = create_app(
                db=db,
                web_dist=base / "no_dist",
                api_token="hf-test-token",
                server_port=8765,
            )
            client = TestClient(app, headers={"X-API-Token": "hf-test-token"})
            proj = db.create_project(
                "Медленный рендер",
                "in.mp4",
                "video",
                {"hf_enabled": True},
                project_id="p_ai_hf",
            )
            hint = hyperframes_renderer.make_slow_motion_hint(48.0, 10.0)
            db.update_project(
                proj["id"],
                checkpoint={
                    "slow_motion_hint": hint,
                    "hyperframes_stats": [{"clip_index": 1, "hf_render_sec": 48.0, "clip_dur": 10.0}],
                },
            )
            seen: dict = {}

            def fake_diag(error, logs, system_info, **kwargs):
                seen["system_info"] = json.loads(system_info)
                return {
                    "title": "Медленный рендер",
                    "explanation": "Отключите моушн-графику",
                    "actions": ["disable_hyperframes"],
                    "remaining": 10,
                    "limit": 12,
                }

            with (
                mock.patch.object(ai_assistant, "diagnose_error", side_effect=fake_diag),
                mock.patch.object(ai_assistant, "is_enabled", return_value=True),
                mock.patch.object(hardware, "detect_hardware", return_value=_fake_hw()),
            ):
                r = client.post(
                    "/api/ai/diagnose",
                    json={"job_id": proj["id"], "error": "рендер замедлился"},
                )
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["actions"], ["disable_hyperframes"])
                hf_ctx = seen["system_info"]["hyperframes"]
                self.assertTrue(hf_ctx["project_enabled"])
                self.assertEqual(hf_ctx["slow_motion_hint"]["action"], "disable_hyperframes")
                self.assertEqual(hf_ctx["hf_render_sec_max"], 48.0)
                self.assertIn("disable_hyperframes", hf_ctx.get("recommendation", ""))

                act = client.post(
                    "/api/ai/action",
                    json={"action_id": "disable_hyperframes", "job_id": proj["id"]},
                )
                self.assertEqual(act.status_code, 200)
                self.assertTrue(act.json()["ok"])
                saved = db.get_project(proj["id"])
                self.assertFalse(saved["config"]["hf_enabled"])
                self.assertIsNone(saved["checkpoint"].get("slow_motion_hint"))

    def test_prepare_bundle_prune_offline_and_installer_wiring(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "prepare_hyperframes_bundle",
            ROOT / "scripts" / "prepare_hyperframes_bundle.py",
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bundle"
            # Node: должен остаться только node.exe.
            (root / "node" / "npm").mkdir(parents=True)
            (root / "node" / "node_modules" / "npm").mkdir(parents=True)
            (root / "node" / "node.exe").write_bytes(b"MZ" + b"0" * 100)
            (root / "node" / "npm" / "npm-cli.js").write_text("// npm", encoding="utf-8")
            (root / "node" / "npx.cmd").write_text("@echo npx", encoding="utf-8")
            (root / "node" / "README.md").write_text("docs", encoding="utf-8")
            # Runtime: остаются node_modules с нужным кодом и локальным GSAP.
            pkg = root / "runtime" / "node_modules" / "hyperframes"
            (pkg / "bin").mkdir(parents=True)
            (pkg / "bin" / "hyperframes.mjs").write_text("// cli", encoding="utf-8")
            (pkg / "package.json").write_text('{"version":"0.10.75"}', encoding="utf-8")
            (pkg / "README.md").write_text("docs", encoding="utf-8")
            (pkg / "dist").mkdir()
            (pkg / "dist" / "index.js").write_text("// runtime", encoding="utf-8")
            (pkg / "dist" / "index.js.map").write_text("{}", encoding="utf-8")
            (pkg / "dist" / "index.d.ts").write_text("export {};", encoding="utf-8")
            (pkg / "test").mkdir()
            (pkg / "test" / "x.test.js").write_text("// test", encoding="utf-8")
            gsap = pkg / "dist" / "vendor" / "npm" / "gsap@3.14.2" / "dist" / "gsap.min.js"
            gsap.parent.mkdir(parents=True)
            gsap.write_text("// local gsap", encoding="utf-8")
            dep = root / "runtime" / "node_modules" / "left-pad"
            (dep / "test").mkdir(parents=True)
            (dep / "index.js").write_text("module.exports=1;", encoding="utf-8")
            (dep / "test" / "index.test.js").write_text("// test", encoding="utf-8")
            (dep / "index.js.map").write_text("{}", encoding="utf-8")
            (root / "runtime" / "node_modules" / "npm").mkdir(parents=True)
            (root / "runtime" / "node_modules" / "npm" / "index.js").write_text("// npm", encoding="utf-8")
            (root / "runtime" / "node_modules" / ".bin").mkdir(parents=True)
            (root / "runtime" / "node_modules" / ".bin" / "hyperframes.cmd").write_text("x", encoding="utf-8")
            (root / "runtime" / "package.json").write_text("{}", encoding="utf-8")
            (root / "runtime" / "package-lock.json").write_text("{}", encoding="utf-8")
            (root / "downloads").mkdir()
            (root / "downloads" / "node.zip").write_bytes(b"zip")
            (root / "npm-cache").mkdir()
            stats = mod.prune_bundle(root)
            self.assertGreater(stats["removed_bytes"], 0)
            self.assertTrue((root / "node" / "node.exe").is_file())
            self.assertFalse((root / "node" / "npm").exists())
            self.assertFalse((root / "node" / "npx.cmd").exists())
            self.assertFalse((root / "node" / "README.md").exists())
            self.assertTrue((pkg / "bin" / "hyperframes.mjs").is_file())
            self.assertTrue((pkg / "package.json").is_file())
            self.assertTrue((pkg / "dist" / "index.js").is_file())
            self.assertTrue(gsap.is_file(), "локальный GSAP должен сохраняться")
            self.assertTrue((dep / "index.js").is_file())
            self.assertFalse((pkg / "README.md").exists())
            self.assertFalse((pkg / "dist" / "index.js.map").exists())
            self.assertFalse((pkg / "dist" / "index.d.ts").exists())
            self.assertFalse((pkg / "test").exists())
            self.assertFalse((dep / "test").exists())
            self.assertFalse((root / "runtime" / "node_modules" / "npm").exists())
            self.assertFalse((root / "runtime" / "node_modules" / ".bin").exists())
            self.assertFalse((root / "runtime" / "package-lock.json").exists())
            self.assertFalse((root / "downloads").exists())
            self.assertFalse((root / "npm-cache").exists())

        iss = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
        iss_update = (ROOT / "packaging" / "installer-update.iss").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "release-win.yml").read_text(encoding="utf-8")
        build_release = (ROOT / "build" / "build_release.py").read_text(encoding="utf-8")
        for text in (iss, iss_update):
            self.assertIn("{#HyperframesDir}", text)
            self.assertIn("{app}\\tools\\hyperframes", text)
            self.assertIn("InstallDelete", text)
        self.assertIn("prepare_hyperframes_bundle.py", workflow)
        self.assertIn("/DHyperframesDir=", workflow)
        self.assertIn("prepare_hyperframes_bundle.py", build_release)
        self.assertIn("build_hyperframes/", (ROOT / ".gitignore").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
