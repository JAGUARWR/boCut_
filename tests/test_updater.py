"""Офлайн-тесты автообновления: без сети, установщик не запускается."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from core import updater
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        *,
        json_data: dict | None = None,
        text: str = "",
        chunks: tuple[bytes, ...] = (),
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json = json_data or {}
        self._text = text
        self._chunks = chunks
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", updater.LATEST_RELEASE_URL)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )

    def json(self) -> dict:
        return self._json

    @property
    def text(self) -> str:
        return self._text

    def iter_bytes(self, chunk_size: int = 0) -> object:
        del chunk_size
        yield from self._chunks


class _FakeStream:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def __enter__(self) -> _FakeResponse:
        return self._response

    def __exit__(self, *exc_info: object) -> bool:
        return False


class _FakeClient:
    def __init__(
        self,
        get_results: dict[str, object] | None = None,
        stream_response: _FakeResponse | None = None,
    ) -> None:
        self._get_results = dict(get_results or {})
        self._stream_response = stream_response

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def get(self, url: str) -> _FakeResponse:
        result = self._get_results.get(url)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise AssertionError(f"unexpected GET {url}")
        return result  # type: ignore[return-value]

    def stream(self, method: str, url: str) -> _FakeStream:
        del method, url
        if self._stream_response is None:
            raise AssertionError("stream is not configured")
        return _FakeStream(self._stream_response)


def _release(version: str = "1.5.0", *, with_patch: bool = True) -> dict:
    assets = [
        {
            "name": f"boCut-Studio-{version}-Setup.exe",
            "browser_download_url": f"https://example.test/boCut-Studio-{version}-Setup.exe",
            "size": 1_100,
        },
        {
            "name": "checksums.txt",
            "browser_download_url": "https://example.test/checksums.txt",
            "size": 100,
        },
    ]
    if with_patch:
        assets.insert(
            0,
            {
                "name": f"boCut-Studio-{version}-Update.exe",
                "browser_download_url": f"https://example.test/boCut-Studio-{version}-Update.exe",
                "size": 42,
            },
        )
    return {
        "tag_name": f"v{version}",
        "body": "Что нового",
        "html_url": "https://github.com/JAGUARWR/boCut_/releases/tag/v1.5.0",
        "assets": assets,
    }


class TestVersionCompare(unittest.TestCase):
    def test_semver_ordering(self) -> None:
        self.assertTrue(updater.is_newer("1.5.0", "1.4.2"))
        self.assertTrue(updater.is_newer("1.10.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.4.2", "1.4.2"))

    def test_tag_normalization(self) -> None:
        self.assertEqual(updater.normalize_version("v1.5.0"), "1.5.0")
        self.assertEqual(updater.normalize_version("1.5.0"), "1.5.0")
        self.assertIsNone(updater.normalize_version("release-2026"))
        self.assertFalse(updater.is_newer("release-2026", "1.4.2"))

    def test_beta_prerelease_is_parsed_and_newer(self) -> None:
        self.assertEqual(updater.normalize_version("v1.7.1-beta.1"), "1.7.1")
        self.assertEqual(updater.normalize_version("1.7.1b1"), "1.7.1")
        self.assertTrue(updater.is_newer("1.7.1-beta.1", "1.7.0"))
        self.assertFalse(updater.is_newer("1.7.0", "1.7.1-beta.1"))

    def test_stable_beats_same_version_beta(self) -> None:
        self.assertTrue(updater.is_newer("1.7.1", "1.7.1-beta.1"))
        self.assertTrue(updater.is_newer("1.7.1-beta.2", "1.7.1-beta.1"))
        self.assertFalse(updater.is_newer("1.7.1-beta.1", "1.7.1"))
        self.assertTrue(updater.is_newer("1.7.1b2", "1.7.1b1"))


class TestAssetSelection(unittest.TestCase):
    def test_update_exe_has_priority(self) -> None:
        selected = updater.select_asset(_release(), "1.5.0")
        assert selected is not None
        self.assertTrue(selected["is_patch"])
        self.assertEqual(selected["asset_name"], "boCut-Studio-1.5.0-Update.exe")
        self.assertEqual(selected["checksums_url"], "https://example.test/checksums.txt")

    def test_setup_fallback_without_patch(self) -> None:
        selected = updater.select_asset(_release(with_patch=False), "1.5.0")
        assert selected is not None
        self.assertFalse(selected["is_patch"])
        self.assertEqual(selected["asset_name"], "boCut-Studio-1.5.0-Setup.exe")

    def test_no_installer(self) -> None:
        release = _release()
        release["assets"] = [{"name": "checksums.txt", "browser_download_url": "x", "size": 1}]
        self.assertIsNone(updater.select_asset(release, "1.5.0"))


class TestChecksums(unittest.TestCase):
    def test_parse_checksums(self) -> None:
        digest = "a" * 64
        parsed = updater.parse_checksums(f"{digest}  boCut-Studio-1.5.0-Update.exe\n")
        self.assertEqual(parsed, {"boCut-Studio-1.5.0-Update.exe": digest})

    def test_download_with_valid_checksum(self) -> None:
        payload = b"update-payload"
        digest = hashlib.sha256(payload).hexdigest()
        client = _FakeClient(
            get_results={
                "https://example.test/checksums.txt": _FakeResponse(
                    200, text=f"{digest}  boCut-Studio-1.5.0-Update.exe"
                )
            },
            stream_response=_FakeResponse(200, chunks=(payload,), headers={"content-length": str(len(payload))}),
        )
        with tempfile.TemporaryDirectory() as td:
            path = updater.download_update(
                "https://example.test/boCut-Studio-1.5.0-Update.exe",
                "boCut-Studio-1.5.0-Update.exe",
                Path(td),
                checksums_url="https://example.test/checksums.txt",
                client=client,  # type: ignore[arg-type]
            )
            self.assertEqual(path.read_bytes(), payload)
            self.assertFalse(path.with_suffix(path.suffix + ".part").exists())

    def test_download_with_bad_checksum_removes_file(self) -> None:
        client = _FakeClient(
            get_results={
                "https://example.test/checksums.txt": _FakeResponse(
                    200, text=f"{'0' * 64}  boCut-Studio-1.5.0-Update.exe"
                )
            },
            stream_response=_FakeResponse(200, chunks=(b"broken",)),
        )
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "boCut-Studio-1.5.0-Update.exe"
            with self.assertRaises(updater.UpdateError):
                updater.download_update(
                    "https://example.test/boCut-Studio-1.5.0-Update.exe",
                    target.name,
                    Path(td),
                    checksums_url="https://example.test/checksums.txt",
                    client=client,  # type: ignore[arg-type]
                )
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(target.suffix + ".part").exists())


class TestSilentErrors(unittest.TestCase):
    def test_rate_limit_403_is_silent(self) -> None:
        client = _FakeClient({updater.LATEST_RELEASE_URL: _FakeResponse(403)})
        result = updater.check_for_update("1.4.2", client=client)  # type: ignore[arg-type]
        self.assertEqual(result["status"], "error")
        self.assertIn("ограничил", result["error"])

    def test_server_504_is_silent(self) -> None:
        client = _FakeClient({updater.LATEST_RELEASE_URL: _FakeResponse(504)})
        result = updater.check_for_update("1.4.2", client=client)  # type: ignore[arg-type]
        self.assertEqual(result["status"], "error")
        self.assertIn("504", result["error"])

    def test_network_error_is_silent(self) -> None:
        client = _FakeClient({updater.LATEST_RELEASE_URL: httpx.ConnectError("no network")})
        result = updater.check_for_update("1.4.2", client=client)  # type: ignore[arg-type]
        self.assertEqual(result["status"], "error")
        self.assertIn("связаться", result["error"])

    def test_available_and_up_to_date(self) -> None:
        client = _FakeClient(
            {updater.LATEST_RELEASE_URL: _FakeResponse(200, json_data=_release("1.5.0"))}
        )
        result = updater.check_for_update("1.4.2", client=client)  # type: ignore[arg-type]
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["latest_version"], "1.5.0")
        self.assertTrue(result["is_patch"])

        same = _FakeClient(
            {updater.LATEST_RELEASE_URL: _FakeResponse(200, json_data=_release("1.4.2"))}
        )
        result = updater.check_for_update("1.4.2", client=same)  # type: ignore[arg-type]
        self.assertEqual(result["status"], "up_to_date")


class TestInstallApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.manager = JobManager(self.db)
        self.addCleanup(self.manager.stop_all_active_processes)

    def _make_app(self, *, busy: bool) -> tuple[TestClient, list[list[str]], updater.UpdateManager]:
        installer = self.tmp / "boCut-Studio-1.5.0-Update.exe"
        installer.write_bytes(b"MZ")
        launches: list[list[str]] = []

        def _fake_popen(args: list[str], **kwargs: object) -> object:
            del kwargs
            launches.append(args)
            return object()

        update_manager = updater.UpdateManager(
            download_folder=self.tmp,
            install_dir=self.tmp / "Custom SSD",
            popen=_fake_popen,
        )
        update_manager._state.status = "ready"
        update_manager._state.latest_version = "1.5.0"
        update_manager._state.installer_path = str(installer)
        update_manager._state.asset_size = 42

        app = studio_app.create_app(
            db=self.db,
            job_manager=self.manager,
            web_dist=self.tmp,
            api_token="tok",
            update_manager=update_manager,
        )
        client = TestClient(app)
        self.addCleanup(client.close)
        busy_patch = mock.patch.object(self.manager, "is_busy", return_value=busy)
        busy_patch.start()
        self.addCleanup(busy_patch.stop)
        return client, launches, update_manager

    def test_install_blocked_while_job_is_active(self) -> None:
        client, launches, _ = self._make_app(busy=True)
        resp = client.post("/api/update/install", headers={"X-API-Token": "tok"})
        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertIn("Дождитесь", resp.json()["detail"])
        self.assertEqual(launches, [])
        status = client.get("/api/update/status", headers={"X-API-Token": "tok"}).json()
        self.assertFalse(status["can_install"])

    def test_install_launches_silent_installer(self) -> None:
        client, launches, um = self._make_app(busy=False)
        with mock.patch.object(studio_app, "_schedule_process_exit") as schedule:
            resp = client.post("/api/update/install", headers={"X-API-Token": "tok"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(len(launches), 1)
        self.assertEqual(
            launches[0][1:],
            [*updater.INSTALLER_ARGS, f"/DIR={(self.tmp / 'Custom SSD').resolve()}"],
        )
        self.assertEqual(Path(launches[0][0]).name, "boCut-Studio-1.5.0-Update.exe")
        schedule.assert_called_once()
        self.assertEqual(um.snapshot()["status"], "installing")


if __name__ == "__main__":
    unittest.main()
