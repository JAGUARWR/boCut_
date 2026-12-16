"""Офлайн-тесты прохода v1.7.3: Not Found, старт залипалки с 0:00, рандомайзер."""
from __future__ import annotations

import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import pipeline, processor, runtime, style_randomizer, transcriber  # noqa: E402
from core.splitter import Segment  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import config_bridge  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402
from utils.system_check import check_system  # noqa: E402


def _assert_valid_text_style(case: unittest.TestCase, style: dict) -> None:
    case.assertIn(style.get("sub_font"), transcriber.SUBTITLE_FONTS)
    for key in ("sub_color", "sub_accent_color", "sub_outline_color"):
        value = str(style.get(key) or "")
        case.assertRegex(value, r"^#[0-9A-Fa-f]{6}$", f"{key}={value!r}")
    case.assertIsInstance(style.get("sub_outline_enabled"), bool)
    case.assertIsInstance(style.get("sub_highlight_enabled"), bool)
    case.assertGreaterEqual(float(style.get("subtitle_y_pct")), 10.0)
    case.assertLessEqual(float(style.get("subtitle_y_pct")), 92.0)
    case.assertGreaterEqual(int(style.get("sub_size")), 56)
    case.assertLessEqual(int(style.get("sub_size")), 136)


class TestV173StaticFrontend(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_root_and_spa_paths_serve_built_index(self) -> None:
        dist = self.tmp / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<!doctype html><div id='root'>boCut</div>", encoding="utf-8")
        (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
        app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=dist,
            api_token="tok",
        )
        client = TestClient(app, headers={"X-API-Token": "tok"})
        for path in ("/", "/index.html", "/projects/abc", "/settings/update"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertIn("text/html", resp.headers.get("content-type", ""))
            self.assertIn("boCut", resp.text)
            self.assertIn("no-store", resp.headers.get("cache-control", "").lower())
        asset = client.get("/assets/app.js")
        self.assertEqual(asset.status_code, 200)
        self.assertIn("console.log", asset.text)
        api_missing = client.get("/api/does-not-exist")
        self.assertEqual(api_missing.status_code, 404)
        self.assertIn("detail", api_missing.json())

    def test_missing_dist_returns_html_diagnostics_instead_of_raw_not_found(self) -> None:
        app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "missing_dist",
            api_token="tok",
        )
        client = TestClient(app, headers={"X-API-Token": "tok"})
        for path in ("/", "/projects/abc"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertIn("text/html", resp.headers.get("content-type", ""))
            self.assertIn("index.html", resp.text)
            self.assertIn("npm run build", resp.text)
            self.assertNotIn('{"detail":"Not Found"}', resp.text)

    def test_health_exposes_instance_marker(self) -> None:
        app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "missing_dist",
            api_token="tok",
            instance_id="instance-xyz-173",
        )
        client = TestClient(app, headers={"X-API-Token": "tok"})
        data = client.get("/api/health").json()
        self.assertTrue(data["ok"])
        self.assertEqual(data.get("instance_id"), "instance-xyz-173")

    def test_web_dist_path_uses_pyinstaller_meipass(self) -> None:
        meipass = self.tmp / "_internal"
        (meipass / "studio" / "web" / "dist").mkdir(parents=True)
        fake_exe = self.tmp / "boCut Studio.exe"
        fake_exe.write_bytes(b"MZ")
        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "_MEIPASS", str(meipass), create=True),
            mock.patch.object(sys, "executable", str(fake_exe)),
        ):
            self.assertEqual(
                runtime.web_dist_dir().resolve(),
                (meipass / "studio" / "web" / "dist").resolve(),
            )


class TestV173RetentionStart(unittest.TestCase):
    def test_defaults_and_overrides_for_new_flags(self) -> None:
        defaults = config_bridge.default_studio_config()
        self.assertIs(defaults["retention_random_start"], False)
        self.assertIs(defaults["randomize_style_per_clip"], False)
        cfg = pipeline.JobConfig(src="video.mp4")
        self.assertIs(cfg.retention_random_start, False)
        self.assertIs(cfg.randomize_style_per_clip, False)

        merged = config_bridge.merge_studio_config(
            {"retention_random_start": False},
            {"retention_random_start": True, "randomize_style_per_clip": True},
        )
        self.assertIs(merged["retention_random_start"], True)
        self.assertIs(merged["randomize_style_per_clip"], True)
        merged_off = config_bridge.merge_studio_config(
            {"retention_random_start": True},
            {"retention_random_start": False, "randomize_style_per_clip": False},
        )
        self.assertIs(merged_off["retention_random_start"], False)
        self.assertIs(merged_off["randomize_style_per_clip"], False)

        sysinfo = check_system()
        built = config_bridge.build_job_config(
            "video.mp4",
            {"retention_random_start": True, "randomize_style_per_clip": True},
            sysinfo,
            Path(tempfile.gettempdir()) / "bocut_v173_out",
        )
        self.assertTrue(built.retention_random_start)
        self.assertTrue(built.randomize_style_per_clip)

    @staticmethod
    def _retention_tail(cmd: list[str], retention_name: str) -> list[str]:
        input_positions = [i for i, token in enumerate(cmd) if token == "-i"]
        ret_input = next(i for i in input_positions if cmd[i + 1] == retention_name)
        return cmd[input_positions[0] + 2 : ret_input + 1]

    def test_retention_starts_from_zero_by_default(self) -> None:
        with mock.patch.object(processor, "probe_banner_media", return_value=(60.0, False)) as probe:
            cmd = processor.build_command(
                "ffmpeg",
                "input.mp4",
                Segment(0.0, 10.0),
                "out.mp4",
                crop_mode="full_retention",
                encoder="libx264",
                retention_video=Path("ret.mp4"),
                retention_height_pct=50,
            )
        tail = self._retention_tail(cmd, "ret.mp4")
        self.assertEqual(tail[:2], ["-stream_loop", "-1"])
        self.assertNotIn("-ss", tail)
        probe.assert_not_called()

    def test_retention_random_start_true_keeps_random_offset(self) -> None:
        with (
            mock.patch.object(processor, "probe_banner_media", return_value=(60.0, False)),
            mock.patch.object(processor.random, "uniform", return_value=12.345) as uni,
        ):
            cmd = processor.build_command(
                "ffmpeg",
                "input.mp4",
                Segment(0.0, 10.0),
                "out.mp4",
                crop_mode="full_retention",
                encoder="libx264",
                retention_video=Path("ret.mp4"),
                retention_height_pct=50,
                retention_random_start=True,
            )
        tail = self._retention_tail(cmd, "ret.mp4")
        self.assertEqual(tail[:2], ["-stream_loop", "-1"])
        self.assertIn("-ss", tail)
        self.assertEqual(tail[tail.index("-ss") + 1], "12.345")
        self.assertLess(tail.index("-ss"), tail.index("-i"))
        uni.assert_called_once_with(0.0, 58.0)


class TestV173StyleRandomizer(unittest.TestCase):
    def test_generator_returns_valid_distinct_styles(self) -> None:
        rng = random.Random(173)
        styles = style_randomizer.pick_text_style_sequence(12, rng=rng)
        self.assertEqual(len(styles), 12)
        for style in styles:
            _assert_valid_text_style(self, style)
        sigs = [style_randomizer.style_signature(s) for s in styles]
        for prev, cur in zip(sigs, sigs[1:]):
            self.assertNotEqual(prev, cur)
        self.assertEqual(len(set(sigs)), len(sigs))

    def test_pipeline_assigns_different_styles_per_clip(self) -> None:
        metas = [{"index": i} for i in range(8)]
        styles = pipeline.assign_random_clip_styles(metas, rng=random.Random(42))
        self.assertEqual(len(styles), 8)
        for i, style in enumerate(styles):
            _assert_valid_text_style(self, style)
            self.assertEqual(metas[i]["style_overrides"], style)
        sigs = [style_randomizer.style_signature(m["style_overrides"]) for m in metas]
        self.assertEqual(len(set(sigs)), len(sigs))
        for prev, cur in zip(sigs, sigs[1:]):
            self.assertNotEqual(prev, cur)


class TestV173RandomizeStylesEndpoint(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.token = "tok-v173"
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "no_dist",
            api_token=self.token,
        )
        self.client = TestClient(self.app, headers={"X-API-Token": self.token})

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_randomize_styles_updates_all_clip_overrides_with_distinct_valid_styles(self) -> None:
        proj = self.db.create_project("Randomize", "video.mp4", "video", {"crop_mode": "blur"})
        self.db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": i,
                    "title": f"Клип {i + 1}",
                    "start_sec": float(i * 10),
                    "end_sec": float(i * 10 + 8),
                    "overrides": {"hook_text": f"hook {i}", "sub_color": "#FFFFFF"},
                    "status": "ready",
                }
                for i in range(5)
            ],
        )
        resp = self.client.post(f"/api/projects/{proj['id']}/randomize-styles", json={})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["updated"], 5)
        self.assertFalse(body["rerender"])
        self.assertEqual(len(body["clips"]), 5)

        saved = self.db.list_clips(proj["id"])
        sigs: list[tuple] = []
        for i, clip in enumerate(saved):
            ov = clip["overrides"]
            self.assertEqual(ov.get("hook_text"), f"hook {i}")
            _assert_valid_text_style(self, ov)
            sigs.append(style_randomizer.style_signature(ov))
        self.assertEqual(len(set(sigs)), 5)
        for prev, cur in zip(sigs, sigs[1:]):
            self.assertNotEqual(prev, cur)
        self.jobs.start_batch_rerender.assert_not_called()

    def test_randomize_styles_can_request_rerender(self) -> None:
        proj = self.db.create_project("Randomize rerender", "video.mp4", "video", {})
        self.db.replace_project_clips(
            proj["id"],
            [
                {"index_num": i, "title": f"Клип {i + 1}", "start_sec": 0.0, "end_sec": 5.0}
                for i in range(2)
            ],
        )
        self.jobs.start_batch_rerender.return_value = {"job_type": "batch_rerender", "status": "queued"}
        resp = self.client.post(f"/api/projects/{proj['id']}/randomize-styles", json={"rerender": True})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["rerender"])
        self.assertEqual(body["batch"]["job_type"], "batch_rerender")
        self.jobs.start_batch_rerender.assert_called_once_with(proj["id"])

    def test_randomize_styles_404_and_empty_project_400(self) -> None:
        self.assertEqual(self.client.post("/api/projects/missing/randomize-styles", json={}).status_code, 404)
        proj = self.db.create_project("Empty", "video.mp4", "video", {})
        self.assertEqual(
            self.client.post(f"/api/projects/{proj['id']}/randomize-styles", json={}).status_code,
            400,
        )


class TestV173Packaging(unittest.TestCase):
    def test_spec_guarantees_web_dist_and_update_installer_does_not_orphan_delete(self) -> None:
        root = Path(__file__).resolve().parent.parent
        spec = (root / "packaging" / "bocut.spec").read_text(encoding="utf-8")
        self.assertIn('web_dist_dir = ROOT_DIR / "studio" / "web" / "dist"', spec)
        self.assertIn('if not (web_dist_dir / "index.html").is_file():', spec)
        self.assertIn('datas.append((str(web_dist_dir), "studio/web/dist"))', spec)

        update = (root / "packaging" / "installer-update.iss").read_text(encoding="utf-8")
        self.assertIn('Name: "{app}\\_internal\\studio"', update)
        self.assertIn('Source: "{#AppSourceDir}\\*"; DestDir: "{app}"', update)
        # Верхнеуровневый путь не должен удаляться без последующей установки.
        self.assertNotIn('Type: filesandordirs; Name: "{app}\\studio\\web\\dist"', update)


if __name__ == "__main__":
    unittest.main(verbosity=2)
