"""Офлайн-тесты ретраев в build/prepare_vendor.py (без сети)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from build import prepare_vendor as pv

_URL = "https://example.test/vendor.zip"


class _FakeResponse:
    """Минимальная замена httpx.Response для стриминга."""

    def __init__(
        self,
        status_code: int = 200,
        chunks: tuple[bytes, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._chunks = chunks
        self._error = error

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", _URL)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )

    def iter_bytes(self, chunk_size: int = 0) -> object:
        yield from self._chunks
        if self._error is not None:
            raise self._error


class _FakeStream:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def __enter__(self) -> _FakeResponse:
        return self._response

    def __exit__(self, *exc_info: object) -> bool:
        return False


class TestDownloadFileRetries(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dest = Path(self._tmp.name) / "vendor.zip"
        self.part = self.dest.with_suffix(self.dest.suffix + ".part")
        self.calls: list[dict] = []
        self.sleeps: list[float] = []

    def _patch(self, outcomes: list[object]) -> tuple[mock._patch, mock._patch, mock._patch]:
        pending = list(outcomes)
        calls = self.calls
        sleeps = self.sleeps

        class FakeClient:
            def __init__(self, **kwargs: object) -> None:
                calls.append(kwargs)

            def __enter__(self) -> FakeClient:
                return self

            def __exit__(self, *exc_info: object) -> bool:
                return False

            def stream(self, method: str, url: str, headers: dict | None = None) -> _FakeStream:
                del method, url, headers
                outcome = pending.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return _FakeStream(outcome)

        return (
            mock.patch.object(pv.httpx, "Client", FakeClient),
            mock.patch.object(pv.time, "sleep", sleeps.append),
            mock.patch.object(pv, "_system_proxy", return_value=None),
        )

    def _run(self, outcomes: list[object], **kwargs: object) -> Path:
        client_patch, sleep_patch, proxy_patch = self._patch(outcomes)
        with client_patch, sleep_patch, proxy_patch:
            pv._download_file(_URL, self.dest, "vendor.zip", **kwargs)
        return self.dest

    def test_retries_on_504_then_502_then_success(self) -> None:
        dest = self._run(
            [
                _FakeResponse(504),
                _FakeResponse(502),
                _FakeResponse(200, chunks=(b"hello ", b"world")),
            ]
        )
        self.assertEqual(dest.read_bytes(), b"hello world")
        self.assertFalse(self.part.exists())
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.sleeps, [3.0, 6.0])

    def test_retries_on_read_timeout_and_discards_partial_file(self) -> None:
        dest = self._run(
            [
                _FakeResponse(200, chunks=(b"broken-partial",), error=httpx.ReadTimeout("read timed out")),
                _FakeResponse(200, chunks=(b"fresh", b"-data")),
            ]
        )
        self.assertEqual(dest.read_bytes(), b"fresh-data")
        self.assertFalse(self.part.exists())
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [3.0])

    def test_404_fails_fast_without_retries(self) -> None:
        with self.assertRaises(httpx.HTTPStatusError) as ctx:
            self._run([_FakeResponse(404)])
        self.assertEqual(ctx.exception.response.status_code, 404)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.part.exists())

    def test_exhausted_retries_on_504_raise_last_error(self) -> None:
        with self.assertRaises(httpx.HTTPStatusError) as ctx:
            self._run([_FakeResponse(504) for _ in range(5)])
        self.assertEqual(ctx.exception.response.status_code, 504)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.sleeps, [3.0, 6.0, 12.0, 24.0])
        self.assertFalse(self.dest.exists())

    def test_custom_retries_and_backoff(self) -> None:
        with self.assertRaises(httpx.HTTPStatusError):
            self._run([_FakeResponse(503) for _ in range(2)], retries=2, backoff=0.5)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [0.5])


if __name__ == "__main__":
    unittest.main()
