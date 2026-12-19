"""Офлайн-тесты исправлений v1.7.0: хуки, масштаб, AI-клипы, updater, вебка."""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from core import ai_assistant, processor, updater
from core.pipeline import JobConfig, build_hook_payload
from studio.server import config_bridge
from studio.server.jobs import _build_clip_ass, _prepare_range_checkpoint

ROOT = Path(__file__).resolve().parent.parent
GOOD_DIAG = {
    "title": "Не хватает VRAM",
    "explanation": "Модель не помещается в память видеокарты.",
    "actions": ["switch_whisper_small", "clear_cache"],
    "remaining": 7,
}


def _all_moments(start: float, end: float, count: int) -> list[dict]:
    step = max(2.0, (end - start) / max(1, count))
    moments = []
    for index in range(count):
        moment_start = start + index * step
        moment_end = min(end, moment_start + step)
        if moment_end - moment_start < 2.0:
            break
        moments.append(
            {
                "start": round(moment_start, 3),
                "end": round(moment_end, 3),
                "title": f"Момент {index + 1}",
                "hook": f"Хук {index + 1}",
                "score": 80,
            }
        )
    return moments


class TestHookToggle(unittest.TestCase):
    def _config(self) -> JobConfig:
        cfg = JobConfig(src="video.mp4")
        cfg.hook_font_size = 58
        cfg.hook_text_color = "#FFFFFF"
        return cfg

    def test_disabled_hook_is_not_rendered_even_for_ai(self) -> None:
        cfg = self._config()
        cfg.hook_enabled = False
        cfg.hook_text = ""
        self.assertIsNone(build_hook_payload(cfg, "AI-хук"))

    def test_enabled_hook_prefers_manual_text(self) -> None:
        cfg = self._config()
        cfg.hook_enabled = True
        cfg.hook_text = "Ручной хук"
        payload = build_hook_payload(cfg, "AI-хук")
        assert payload is not None
        self.assertEqual(payload["text"], "Ручной хук")

    def test_enabled_hook_uses_ai_when_manual_empty(self) -> None:
        cfg = self._config()
        cfg.hook_enabled = True
        cfg.hook_text = ""
        payload = build_hook_payload(cfg, "AI-хук")
        assert payload is not None
        self.assertEqual(payload["text"], "AI-хук")


class TestRerenderHookPriority(unittest.TestCase):
    def _cfg(self) -> JobConfig:
        cfg = JobConfig(src="video.mp4")
        cfg.hook_enabled = True
        cfg.hook_text = "Ручной хук"
        cfg.hook_font_size = 58
        return cfg

    def test_manual_hook_beats_clip_ai_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ass = Path(tmp) / "clip.ass"
            result, _fonts = _build_clip_ass([], 0.0, 10.0, ass, self._cfg(), clip_hook_text="AI-хук")
            assert result is not None
            text = ass.read_text(encoding="utf-8")
            self.assertIn("Ручной хук", text)
            self.assertNotIn("AI-хук", text)

    def test_explicit_editor_override_has_top_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ass = Path(tmp) / "clip.ass"
            result, _fonts = _build_clip_ass(
                [], 0.0, 10.0, ass, self._cfg(),
                hook_text_override="Явный хук", clip_hook_text="AI-хук",
            )
            assert result is not None
            text = ass.read_text(encoding="utf-8")
            self.assertIn("Явный хук", text)
            self.assertNotIn("AI-хук", text)

    def test_disabled_hook_returns_no_ass(self) -> None:
        cfg = self._cfg()
        cfg.hook_enabled = False
        with tempfile.TemporaryDirectory() as tmp:
            result, _fonts = _build_clip_ass([], 0.0, 10.0, Path(tmp) / "clip.ass", cfg, clip_hook_text="AI-хук")
        self.assertIsNone(result)


class TestAiProxyRetry(unittest.TestCase):
    def test_read_timeout_retries_without_env(self) -> None:
        calls: list[bool] = []

        class _Resp:
            status_code = 200

            def json(self) -> dict:
                return GOOD_DIAG

        def _fake_post(_url: str, _payload: dict, _timeout: float, *, trust_env: bool) -> _Resp:
            calls.append(trust_env)
            if trust_env:
                raise httpx.ReadTimeout("proxy hung")
            return _Resp()

        with mock.patch.object(ai_assistant, "_post_once", side_effect=_fake_post):
            result = ai_assistant.diagnose_error("err", [], {})
        self.assertEqual(result["title"], GOOD_DIAG["title"])
        self.assertEqual(calls, [True, False])


class TestRangeCheckpoint(unittest.TestCase):
    def test_range_mismatch_discards_old_checkpoint(self) -> None:
        old = {
            "downloaded": True,
            "media_path": "old_hour.mp4",
            "range_start": 0.0,
            "range_end": 3600.0,
        }
        cp, had_cp, mismatch = _prepare_range_checkpoint(old, (3600.0, 7200.0))
        self.assertTrue(mismatch)
        self.assertFalse(had_cp)
        self.assertEqual(cp, {"range_start": 3600.0, "range_end": 7200.0})
        self.assertNotIn("media_path", cp)


class TestUiScaleSettings(unittest.TestCase):
    def test_ui_scale_roundtrip_and_normalization(self) -> None:
        # A blank settings file must be tested independently of the caller's environment.
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("UI_SCALE", None)
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            empty = config_bridge.get_masked_settings(env_path)
            self.assertEqual(empty["UI_SCALE"], "")

            saved = config_bridge.save_settings_payload({"UI_SCALE": "1.2"}, env_path=env_path)
            self.assertEqual(saved["UI_SCALE"], "1.2")
            self.assertIn("UI_SCALE=1.2", env_path.read_text(encoding="utf-8"))

            loaded = config_bridge.get_masked_settings(env_path)
            self.assertEqual(loaded["UI_SCALE"], "1.2")

            normalized = config_bridge.save_settings_payload({"UI_SCALE": "1.26"}, env_path=env_path)
            self.assertEqual(normalized["UI_SCALE"], "1.2")


class TestAiMomentCount(unittest.TestCase):
    def test_num_clips_30_uses_single_request_and_returns_30(self) -> None:
        segments = [
            {"start": float(i * 5), "end": float(i * 5 + 5), "text": f"фраза {i}"}
            for i in range(60)
        ]
        calls: list[tuple[dict, float]] = []

        def _fake_post(_path: str, payload: dict, _proxy: str | None, *, timeout: float) -> dict:
            calls.append((payload, timeout))
            lines = payload["transcript"].splitlines()
            first = re.match(r"\[([\d.]+)-([\d.]+)\]", lines[0])
            last = re.match(r"\[([\d.]+)-([\d.]+)\]", lines[-1])
            assert first and last
            start, end = float(first.group(1)), float(last.group(2))
            quota = int(payload["num_clips"])
            return {
                "moments": _all_moments(start, end, quota),
                "remaining": 12 - len(calls),
                "limit": 12,
            }

        with mock.patch.object(ai_assistant, "_post", side_effect=_fake_post):
            result = ai_assistant.select_moments_with_ai(
                segments,
                num_clips=30,
                min_duration=5,
                max_duration=20,
            )

        self.assertEqual(len(calls), 1)
        self.assertEqual([call[0]["num_clips"] for call in calls], [30])
        self.assertTrue(all(call[1] == ai_assistant.AI_SELECT_TIMEOUT_LARGE_SEC for call in calls))
        moments = result["moments"]
        self.assertEqual(len(moments), 30)
        self.assertEqual(result["remaining"], 11)
        for previous, current in zip(moments, moments[1:], strict=False):
            self.assertLessEqual(previous["end"], current["start"] + 0.2)


class TestUpdaterPaths(unittest.TestCase):
    def test_installer_args_include_custom_install_dir(self) -> None:
        target = Path("D:/Custom SSD/boCut Studio")
        args = updater.build_installer_args(target)
        self.assertIn("/SILENT", args)
        self.assertIn(f"/DIR={target.resolve()}", args)

    def test_launch_installer_passes_dir_and_keeps_allowed_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            installer = folder / "boCut-Studio-1.6.1-Update.exe"
            installer.write_bytes(b"MZ")
            launches: list[list[str]] = []

            def _popen(args: list[str], **kwargs: object) -> object:
                del kwargs
                launches.append(args)
                return object()

            target = folder / "Custom SSD" / "boCut Studio"
            updater.launch_installer(
                installer,
                allowed_dir=folder,
                install_dir=target,
                popen=_popen,
            )
            self.assertEqual(launches[0][1:4], list(updater.INSTALLER_ARGS))
            self.assertEqual(launches[0][4], f"/DIR={target.resolve()}")

    def test_installer_files_share_appid_and_close_apps(self) -> None:
        setup = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
        update = (ROOT / "packaging" / "installer-update.iss").read_text(encoding="utf-8")
        appid_re = re.compile(r"^AppId=(.+)$", re.MULTILINE)
        setup_id = appid_re.search(setup)
        update_id = appid_re.search(update)
        assert setup_id and update_id
        self.assertEqual(setup_id.group(1).strip(), update_id.group(1).strip())
        for text in (setup, update):
            self.assertIn("UsePreviousAppDir=yes", text)
            self.assertIn("AppMutex=", text)
            self.assertIn("CloseApplications=force", text)
        self.assertIn("[InstallDelete]", update)
        self.assertNotIn('Name: "{app}\\.env"', update)
        self.assertNotIn('Name: "{app}\\projects"', update)
        self.assertNotIn('Name: "{app}\\_internal\\models', update)


class TestWebcamCrop(unittest.TestCase):
    def test_crop_rect_keeps_center_and_even_size(self) -> None:
        region = [0.2, 0.3, 0.4, 0.25]
        for width, height in ((1920, 1080), (2560, 1440), (2560, 1080)):
            with self.subTest(size=f"{width}x{height}"):
                cw, ch, cx, cy = processor.webcam_crop_rect(region, width, height)
                self.assertEqual(cw % 2, 0)
                self.assertEqual(ch % 2, 0)
                expected_x = width * (region[0] + region[2] / 2)
                expected_y = height * (region[1] + region[3] / 2)
                self.assertAlmostEqual(cx + cw / 2, expected_x, delta=1.0)
                self.assertAlmostEqual(cy + ch / 2, expected_y, delta=1.0)
                self.assertGreaterEqual(cx, 0)
                self.assertGreaterEqual(cy, 0)
                self.assertLessEqual(cx + cw, width)
                self.assertLessEqual(cy + ch, height)

    def test_split_filter_uses_pixel_crop(self) -> None:
        split = processor.SplitSettings(region=(0.2, 0.3, 0.4, 0.25), region_locked=True)
        graph = processor.build_filter_complex(
            "split",
            None,
            split=split,
            source_size=(1920, 1080),
        )
        cw, ch, cx, cy = processor.webcam_crop_rect(split.region, 1920, 1080)
        self.assertIn(f"crop={cw}:{ch}:{cx}:{cy}", graph)


if __name__ == "__main__":
    unittest.main()
