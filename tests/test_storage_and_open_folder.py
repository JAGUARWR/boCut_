"""Регрессионные тесты структуры USER_DATA_DIR/projects/<name>/clips и открытия папки проекта."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths, runtime  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server import db as studio_db_mod  # noqa: E402
from studio.server import jobs as studio_jobs  # noqa: E402


class TestStorageLayoutAndOpenFolder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.app_dir = self.tmp / "app"
        self.data_dir = self.tmp / "data"
        self.app_dir.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        (self.app_dir / ".bocut_install.json").write_text(
            json.dumps({"data_dir": str(self.data_dir)}),
            encoding="utf-8",
        )
        self.db = studio_db_mod.StudioDB(self.data_dir / "studio.db")
        self.jobs = mock.MagicMock(spec=studio_jobs.JobManager)
        self.token = "test-open-folder-token-123456"
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "no_dist",
            api_token=self.token,
            server_port=8765,
        )
        self.anon_client = TestClient(self.app)
        self.auth_client = TestClient(self.app, headers={"X-API-Token": self.token})

    def tearDown(self):
        self._tmp.cleanup()

    def test_installed_storage_layout_puts_projects_and_clips_inside_data_projects(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            self.assertEqual(runtime.user_data_dir(), self.data_dir)
            self.assertEqual(runtime.default_storage_root(), self.data_dir)
            self.assertEqual(paths.projects_root_dir(), self.data_dir / "projects")

            proj_dir = paths.allocate_project_dir("Stream Clip Test")
            self.assertEqual(proj_dir, self.data_dir / "projects" / "Stream Clip Test")
            self.assertTrue((proj_dir / "clips").is_dir())
            # В корне data/ не создаются клипы или папки проектов напрямую
            self.assertFalse((self.data_dir / "Stream Clip Test").exists())

            # Относительный путь в БД резолвится строго от USER_DATA_DIR
            resolved = paths.resolve_project_dir("projects/Stream Clip Test")
            self.assertEqual(resolved, self.data_dir / "projects" / "Stream Clip Test")
            self.assertEqual(
                studio_jobs._project_clips_dir({"id": "p1", "output_dir": "projects/Stream Clip Test"}),
                self.data_dir / "projects" / "Stream Clip Test" / "clips",
            )

    def test_open_folder_opens_project_clips_with_normalized_windows_path(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            proj_dir = paths.allocate_project_dir("My Highlight")
            clips_dir = proj_dir / "clips"
            (clips_dir / "clip_001.mp4").write_bytes(b"mp4")
            proj = self.db.create_project("My Highlight", "video.mp4", "local", {}, output_dir=str(proj_dir))

            opened_paths: list[str] = []

            def fake_startfile(p: str) -> None:
                opened_paths.append(p)

            with mock.patch.object(os, "startfile", fake_startfile, create=True), \
                    mock.patch.object(sys, "platform", "win32"):
                resp = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")

            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"])
            expected = os.path.normpath(str(clips_dir.resolve()))
            self.assertEqual(body["folder"], expected)
            self.assertEqual(opened_paths, [expected])
            self.assertNotEqual(Path(body["folder"]).resolve(), self.data_dir.resolve())
            self.assertNotIn("/", body["folder"])

    def test_open_folder_legacy_project_without_clips_subfolder_opens_project_dir(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            legacy_dir = self.data_dir / "projects" / "LegacyProj"
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "clip_001.mp4").write_bytes(b"mp4")
            proj = self.db.create_project("LegacyProj", "video.mp4", "local", {}, output_dir=str(legacy_dir))

            opened_paths: list[str] = []
            with mock.patch.object(os, "startfile", lambda p: opened_paths.append(p), create=True), \
                    mock.patch.object(sys, "platform", "win32"):
                resp = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")

            self.assertEqual(resp.status_code, 200, resp.text)
            expected = os.path.normpath(str(legacy_dir.resolve()))
            self.assertEqual(resp.json()["folder"], expected)
            self.assertEqual(opened_paths, [expected])

    def test_open_folder_missing_dir_returns_404_instead_of_data_root(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            missing_dir = self.data_dir / "projects" / "DeletedProj"
            proj = self.db.create_project("DeletedProj", "video.mp4", "local", {}, output_dir=str(missing_dir))

            with mock.patch.object(os, "startfile", side_effect=AssertionError("не должен открывать data/"), create=True):
                resp = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")

            self.assertEqual(resp.status_code, 404)
            self.assertIn("не найдена", resp.json()["detail"].lower())

    def test_open_folder_rejects_path_traversal_and_missing_token(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            proj_dir = paths.allocate_project_dir("SafeProj")
            proj = self.db.create_project("SafeProj", "video.mp4", "local", {}, output_dir=str(proj_dir))

            r_unauth = self.anon_client.post(f"/api/projects/{proj['id']}/open-folder")
            self.assertEqual(r_unauth.status_code, 401)

            r_trav = self.auth_client.post(
                f"/api/projects/{proj['id']}/open-folder",
                json={"path": "../../Windows"},
            )
            self.assertEqual(r_trav.status_code, 403)

    def test_reveal_clip_uses_native_win32_reveal_and_requires_token(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            proj_dir = paths.allocate_project_dir("RevealProj")
            mp4 = proj_dir / "clips" / "clip_001.mp4"
            mp4.write_bytes(b"mp4")
            proj = self.db.create_project("RevealProj", "video.mp4", "local", {}, output_dir=str(proj_dir))
            clips = self.db.replace_project_clips(
                proj["id"],
                [{
                    "index_num": 0,
                    "title": "Clip 1",
                    "start_sec": 0.0,
                    "end_sec": 5.0,
                    "mp4_path": str(mp4),
                    "status": "ready",
                }],
            )
            clip = clips[0]

            self.assertEqual(self.anon_client.post(f"/api/clips/{clip['id']}/reveal").status_code, 401)

            with mock.patch.object(runtime, "reveal_file_native", return_value=os.path.normpath(str(mp4.resolve()))) as rev_mock, \
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("не должен вызывать explorer /select,")):
                resp = self.auth_client.post(f"/api/clips/{clip['id']}/reveal")

            self.assertEqual(resp.status_code, 200, resp.text)
            expected = os.path.normpath(str(mp4.resolve()))
            self.assertEqual(resp.json()["opened_path"], expected)
            rev_mock.assert_called_once()

    def test_legacy_project_relative_storage_path_with_spaces_parens_comma_cyrillic(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            rel = Path("storage") / "output" / "studio_projects" / "Сериал (1), тест"
            legacy_dir = self.data_dir / rel
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "clip_001.mp4").write_bytes(b"mp4")
            proj = self.db.create_project("Сериал (1), тест", "video.mp4", "local", {}, output_dir=str(rel))

            opened_paths: list[str] = []
            with mock.patch.object(os, "startfile", lambda p: opened_paths.append(p), create=True), \
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("не должен вызывать explorer.exe")), \
                    mock.patch.object(sys, "platform", "win32"):
                resp = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")

            self.assertEqual(resp.status_code, 200, resp.text)
            expected = os.path.normpath(str(legacy_dir.resolve()))
            self.assertEqual(resp.json()["opened_path"], expected)
            self.assertEqual(opened_paths, [expected])

    def test_legacy_project_stale_output_dir_falls_back_to_clip_mp4_parent(self):
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            real_clips_dir = self.data_dir / "storage" / "output" / "studio_projects" / "OldProj"
            real_clips_dir.mkdir(parents=True)
            mp4 = real_clips_dir / "clip_001.mp4"
            mp4.write_bytes(b"mp4")
            stale_dir = self.data_dir / "projects" / "MissingOldProj"
            proj = self.db.create_project("OldProj", "video.mp4", "local", {}, output_dir=str(stale_dir))
            self.db.replace_project_clips(
                proj["id"],
                [{"index_num": 0, "title": "Clip 1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4), "status": "ready"}],
            )

            opened_paths: list[str] = []
            with mock.patch.object(os, "startfile", lambda p: opened_paths.append(p), create=True), \
                    mock.patch.object(sys, "platform", "win32"):
                resp = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")

            self.assertEqual(resp.status_code, 200, resp.text)
            expected = os.path.normpath(str(real_clips_dir.resolve()))
            self.assertEqual(resp.json()["opened_path"], expected)
            self.assertEqual(opened_paths, [expected])

    def test_index_html_served_with_no_store_cache_headers(self):
        dist = self.tmp / "dist_test"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("<html><body>boCut</body></html>", encoding="utf-8")
        app_with_dist = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=dist,
            api_token=self.token,
            server_port=8765,
        )
        client = TestClient(app_with_dist)
        r = client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r.headers.get("cache-control", "").lower())

    def test_custom_storage_root_from_onboarding_allows_projects_and_open_folder(self):
        custom_root = self.tmp / "drive_e" / "boCut_data"
        env_file_path = self.data_dir / ".env"
        with mock.patch.object(runtime, "app_dir", return_value=self.app_dir), \
                mock.patch.object(runtime, "env_path", return_value=env_file_path), \
                mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "OUTPUT_DIR": "", "BOCUT_DATA_DIR": ""}, clear=False):
            try:
                r_onb = self.auth_client.post(
                    "/api/onboarding/complete",
                    json={"storage_root": str(custom_root)},
                )
                self.assertEqual(r_onb.status_code, 200, r_onb.text)
                self.assertEqual(paths.STORAGE_ROOT, custom_root)
                self.assertEqual(paths.projects_root_dir(), custom_root / "projects")

                proj_dir = paths.allocate_project_dir("Custom Drive Proj")
                self.assertEqual(proj_dir, custom_root / "projects" / "Custom Drive Proj")
                mp4 = proj_dir / "clips" / "clip_001.mp4"
                mp4.write_bytes(b"mp4")

                proj = self.db.create_project("Custom Drive Proj", "video.mp4", "local", {}, output_dir=str(proj_dir))
                clips = self.db.replace_project_clips(
                    proj["id"],
                    [{"index_num": 0, "title": "Clip 1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4), "status": "ready"}],
                )

                with mock.patch.object(os, "startfile", lambda _p: None, create=True), \
                        mock.patch.object(sys, "platform", "win32"):
                    r_open = self.auth_client.post(f"/api/projects/{proj['id']}/open-folder")
                self.assertEqual(r_open.status_code, 200, r_open.text)
                self.assertEqual(r_open.json()["folder"], os.path.normpath(str((proj_dir / "clips").resolve())))

                with mock.patch.object(
                    studio_app.runtime,
                    "reveal_file_native",
                    return_value=os.path.normpath(str(mp4.resolve())),
                ) as rev_mock, \
                        mock.patch.object(
                            subprocess, "Popen", side_effect=AssertionError("explorer не должен вызываться")
                        ), \
                        mock.patch.object(sys, "platform", "win32"):
                    r_rev = self.auth_client.post(f"/api/clips/{clips[0]['id']}/reveal")
                self.assertEqual(r_rev.status_code, 200, r_rev.text)
                rev_mock.assert_called_once()
            finally:
                os.environ.pop("STORAGE_ROOT", None)
                os.environ.pop("ONBOARDING_DONE", None)
                paths.configure()


if __name__ == "__main__":
    unittest.main(verbosity=2)
