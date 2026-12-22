"""Регрессионные тесты полного аудита перед v1.8.0 (офлайн)."""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from build import build_release
from core import ai, banner_timing, runtime_rules, time_range, youtube_auth
from scripts import audit_public_export, verify_web_dist

ROOT = Path(__file__).resolve().parents[1]


class _MaxRng:
    def uniform(self, _a: float, b: float) -> float:
        return b


class TestV180ConfigAndRules(unittest.TestCase):
    def test_ai_load_config_recovers_from_corrupted_or_non_dict_json(self) -> None:
        for raw in ("[]", '"text"', "null", "{broken"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "config.local.json"
                cfg_path.write_text(raw, encoding="utf-8")
                with (
                    mock.patch.object(ai, "CONFIG_PATH", cfg_path),
                    mock.patch.dict("os.environ", {}, clear=False),
                ):
                    for key in ("LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
                        import os

                        os.environ.pop(key, None)
                    cfg = ai.load_config()
                self.assertIsInstance(cfg, dict)
                self.assertIn("provider", cfg)
                self.assertIn("base_url", cfg)

    def test_ai_save_config_is_atomic_and_replaces_old_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.local.json"
            cfg_path.write_text("{broken", encoding="utf-8")
            with mock.patch.object(ai, "CONFIG_PATH", cfg_path):
                ai.save_config({"api_key": "test-key", "base_url": "https://example.invalid/v1"})
            self.assertEqual(
                json.loads(cfg_path.read_text(encoding="utf-8")),
                {"api_key": "test-key", "base_url": "https://example.invalid/v1"},
            )
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_ai_chat_closes_client_even_on_error(self) -> None:
        class _Client:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        client = _Client()
        with mock.patch.object(ai, "_make_openai_client", return_value=client):
            with self.assertRaises(AttributeError):
                ai._chat({"api_key": "k", "base_url": "x", "model": "m"}, "s", "u")
        self.assertTrue(client.closed)

    def test_runtime_rules_blocks_extra_command_execution_and_file_write_flags(self) -> None:
        raw = [
            "--exec-before-download", "calc.exe",
            "--print-to-file", "%(title)s", "leak.txt",
            "--cookies", "secret.txt",
            "--plugin-dirs", "evil_plugins",
            "--ffmpeg-location", "C:\\evil\\ffmpeg.exe",
            "--geo-bypass",
            "--sleep-requests=1",
        ]
        cleaned = runtime_rules.sanitize_extra_args(raw)
        self.assertEqual(cleaned, ["--geo-bypass", "--sleep-requests=1"])

    def test_runtime_rules_invalid_schema_version_is_rejected_not_raised(self) -> None:
        self.assertIsNone(runtime_rules._validate_rules({"schema_version": "abc"}))
        self.assertIsNone(runtime_rules._validate_rules({"schema_version": []}))


class TestV180TimingAndCaching(unittest.TestCase):
    def test_timed_banner_rounding_never_violates_tail_guard(self) -> None:
        # max_start = 26.96 - 3.0 - 4.0 = 19.96; округление вверх до 20.0
        # раньше превышало clip_duration - tail_guard = 23.96.
        window, reason = banner_timing.compute_timed_banner_window(
            26.96, 4.0, rng=_MaxRng(), window_end=19.96,
        )
        self.assertEqual(reason, "")
        assert window is not None
        start, end = window
        self.assertLessEqual(end, 26.96 - banner_timing.TAIL_GUARD + 1e-9)
        self.assertTrue(math.isclose(end - start, 4.0, abs_tol=0.11))

    def test_time_range_rejects_negative_components(self) -> None:
        for raw in ("-1:30", "10:-30", "-1:00:00", "1:-1:00", "1:00:-1"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                time_range.parse_time_value(raw)
        self.assertEqual(time_range.parse_time_value("01:02:03"), 3723.0)
        self.assertEqual(time_range.parse_time_value("05:30"), 330.0)

    def test_netscape_cookie_path_is_sanitized_and_file_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "cookies.txt"
            cookies = [{
                "domain": ".youtube.com",
                "name": "SID",
                "value": "abc",
                "path": "/x\ty\r\nz",
                "secure": True,
                "httponly": True,
                "expires": 0,
            }]
            path, count, has_auth = youtube_auth.write_netscape_cookies(cookies, dest)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(count, 1)
            self.assertTrue(has_auth)
            self.assertEqual(len(text.splitlines()), 3)
            self.assertTrue(youtube_auth.validate_netscape_cookies_text(text))
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_verify_web_dist_rejects_orphan_asset_chunk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td)
            (dist / "assets").mkdir()
            (dist / ".vite").mkdir()
            (dist / "index.html").write_text("assets/app.js", encoding="utf-8")
            (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
            manifest = {"index.html": {"file": "assets/app.js", "isEntry": True}}
            (dist / ".vite" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            verify_web_dist.verify_dist(dist)
            (dist / "assets" / "stale-OLDHASH.js").write_text("old", encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_web_dist.verify_dist(dist)


class TestV180PackagingAndExport(unittest.TestCase):
    def test_build_release_numeric_version(self) -> None:
        self.assertEqual(build_release._numeric_version("1.8.0"), "1.8.0.0")
        self.assertEqual(build_release._numeric_version("1.8.0-beta.1"), "1.8.0.0")
        with self.assertRaises(RuntimeError):
            build_release._numeric_version("dev")

    def test_workflow_passes_numeric_installer_version(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "release-win.yml").read_text(encoding="utf-8")
        self.assertIn("numeric_version", workflow)
        self.assertIn("/DAppVersionNumeric=", workflow)
        self.assertGreaterEqual(workflow.count("/DAppVersionNumeric="), 2)

    def test_public_export_blocks_cookies_file(self) -> None:
        self.assertIn("cookies.txt", audit_public_export.FORBIDDEN_NAMES)
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("\ncookies.txt\n", "\n" + ignore.replace("\r\n", "\n") + "\n")


class TestV180BackendHardening(unittest.TestCase):
    def test_env_file_handles_bom_utf16_and_concurrent_updates(self) -> None:
        import threading

        from utils import env_file

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text("OLD=1\n", encoding="utf-16")
            env_file.update_env_file({"OLD": "2", "NEW": "three"}, env_path=env_path, sync_environ=False)
            parsed = env_file.load_env_map(env_path)
            self.assertEqual(parsed.get("OLD"), "2")
            self.assertEqual(parsed.get("NEW"), "three")

            def writer(idx: int) -> None:
                env_file.update_env_file({f"K{idx}": str(idx)}, env_path=env_path, sync_environ=False)

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            final = env_file.load_env_map(env_path)
            for idx in range(8):
                self.assertEqual(final.get(f"K{idx}"), str(idx))

    def test_clips_store_recovers_corrupt_and_invalid_entries(self) -> None:
        from bot import clips_store

        with tempfile.TemporaryDirectory() as td:
            reg = Path(td) / "registry.json"
            with mock.patch.object(clips_store, "REGISTRY_PATH", reg):
                reg.write_text('{"bad": 1, "also_bad": "x"}', encoding="utf-8")
                self.assertEqual(clips_store.purge_old(), 0)
                clip_id = clips_store.register_clip("C:/out/a.mp4", "t", "c")
                self.assertIsNotNone(clips_store.get_clip(clip_id))
                reg.write_text("[broken", encoding="utf-8")
                self.assertEqual(clips_store.purge_old(), 0)
                self.assertTrue(list(Path(td).glob("registry.json.corrupt-*")))

    def test_bot_last_settings_corrupt_backup_and_roundtrip(self) -> None:
        from bot import config as bot_config

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bot_last_settings.json"
            with mock.patch.object(bot_config, "LAST_SETTINGS_PATH", path):
                path.write_text("{not-json", encoding="utf-8")
                loaded = bot_config.load_last_settings()
                self.assertEqual(loaded["crop_mode"], "center")
                self.assertTrue(list(Path(td).glob("bot_last_settings.json.corrupt-*")))
                merged = bot_config.save_remote_settings({"remote_crop_mode": "split"})
                self.assertEqual(merged["remote_crop_mode"], "split")
                self.assertEqual(bot_config.load_last_settings()["remote_crop_mode"], "split")

    def test_horizontal_cache_corrupt_index_is_quarantined(self) -> None:
        from studio.server.horizontal import HorizontalCache

        with tempfile.TemporaryDirectory() as td:
            cache = HorizontalCache(Path(td))
            (Path(td) / "cache_index.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(cache.list_entries(), [])
            self.assertTrue(list(Path(td).glob("cache_index.json.corrupt-*")))

    def test_config_bridge_masks_proxy_credentials(self) -> None:
        from studio.server import config_bridge

        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "CUSTOM_PROXY=http://user:secret-pass@127.0.0.1:7890\n"
                "AI_PROXY_URL=https://user:secret-pass@proxy.example.com\n",
                encoding="utf-8",
            )
            settings = config_bridge.get_masked_settings(env_path)
            self.assertNotIn("secret-pass", settings["CUSTOM_PROXY"])
            self.assertNotIn("secret-pass", settings["AI_PROXY_URL"])
            self.assertIn("***:***@", settings["CUSTOM_PROXY"])
            # Маскированный ответ UI не должен затирать реальный пароль в .env.
            config_bridge.save_settings_payload(
                {"CUSTOM_PROXY": "http://***:***@127.0.0.1:7890", "UI_SCALE": "1"},
                env_path=env_path,
            )
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("secret-pass", text)

    def test_processor_missing_music_is_disabled_and_static_timed_banner_loops(self) -> None:
        from core import processor
        from core.processor import BannerSettings
        from core.splitter import Segment

        cmd = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0, 10), "out.mp4", "center", "libx264",
            music_file="deleted_track.wav",
        )
        joined = " ".join(cmd)
        self.assertNotIn("deleted_track.wav", joined)
        self.assertNotIn("-stream_loop", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "10.000")

        banner = BannerSettings(path=str(ROOT / "assets" / "banners" / "demo_banner.png"), pause_video=True)
        cmd2 = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0, 10), "out.mp4", "center", "libx264",
            banner=banner, timed_plan=(2.0, 4.0), banner_has_audio=False, has_audio=False,
        )
        self.assertIn("-loop", cmd2)
        self.assertIn("1", cmd2)
        graph = cmd2[cmd2.index("-filter_complex") + 1]
        self.assertIn("tpad=stop_mode=clone", graph)

    def test_pipeline_ephemeral_work_dir_is_cleaned(self) -> None:
        from core import pipeline, paths
        from core.pipeline import JobResult

        captured: list[Path] = []

        def fake_impl(config, **kwargs):
            captured.append(kwargs["work_dir"])
            (kwargs["work_dir"] / "temp.txt").write_text("x", encoding="utf-8")
            return JobResult(paths=[], metas=[], temp_files=[], duration=0.0)

        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(paths, "TEMP_DIR", Path(td)),
                mock.patch.object(pipeline, "_run_job_impl", side_effect=fake_impl),
            ):
                pipeline.run_job(object())  # type: ignore[arg-type]
            self.assertEqual(len(captured), 1)
            self.assertFalse(captured[0].exists())

    def test_source_cache_keeps_old_video_when_staging_fails(self) -> None:
        from core import source_cache

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            key = source_cache.canonical_source_key("https://example.test/video")
            entry = root / key
            entry.mkdir(parents=True)
            old = entry / "video.mp4"
            old.write_bytes(b"old-video")
            new = root / "new.mkv"
            new.write_bytes(b"new-video")
            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache.shutil, "move", side_effect=OSError("disk full")),
            ):
                with self.assertRaises(OSError):
                    source_cache.store_cached_video(
                        "https://example.test/video", new, max_quality="1080p",
                    )
            self.assertTrue(old.is_file())
            self.assertEqual(old.read_bytes(), b"old-video")

    def test_render_lock_timeout_and_status_helper(self) -> None:
        from core import runtime

        with tempfile.TemporaryDirectory() as td:
            with runtime.render_lock(td):
                self.assertTrue(runtime.is_render_locked(td))
                with self.assertRaises(TimeoutError):
                    with runtime.render_lock(td, timeout=0.05):
                        pass
            self.assertFalse(runtime.is_render_locked(td))

    def test_network_reachability_masks_proxy_credentials(self) -> None:
        from core import network

        class _FailOpener:
            def open(self, *_a, **_kw):
                raise OSError("proxy http://user:secret-pass@127.0.0.1:7890 failed")

        with mock.patch.object(network.urllib.request, "build_opener", return_value=_FailOpener()):
            ok, detail = network.test_youtube_reachability("http://user:secret-pass@127.0.0.1:7890")
        self.assertFalse(ok)
        self.assertNotIn("secret-pass", detail)

    def test_api_create_project_rejects_traversal_paths_and_retention_count(self) -> None:
        import io

        from fastapi.testclient import TestClient

        from studio.server.app import create_app
        from studio.server.db import StudioDB

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "src.mp4"
            source.write_bytes(b"fake")
            manager = mock.Mock(is_busy=lambda: False)
            db = StudioDB(root / "studio.db")
            app = create_app(db=db, job_manager=manager, web_dist=root / "no_dist", api_token="tok")
            with TestClient(app, headers={"X-API-Token": "tok"}) as client:
                for config in (
                    {"banner_file": "../secret.png"},
                    {"banner_file": "C:/Windows/win.ini"},
                    {"music_file": "../secret.mp3"},
                    {"music_file": "C:/Windows/win.ini"},
                ):
                    resp = client.post("/api/projects", json={"source": str(source), "config": config})
                    self.assertEqual(resp.status_code, 400, (config, resp.text))
                files = [
                    ("files", (f"f{i}.mp4", io.BytesIO(b"x"), "video/mp4"))
                    for i in range(9)
                ]
                resp = client.post("/api/retentions", files=files)
                self.assertEqual(resp.status_code, 400, resp.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
