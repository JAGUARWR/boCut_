"""Офлайн-тесты устойчивой замены .staged_*.mp4 на Windows (WinError 5/32)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import fs_utils, processor


def _winerror(code: int, message: str = "access denied") -> OSError:
    exc = OSError(message)
    exc.winerror = code
    return exc


class TestSafeReplace(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / ".staged_001.mp4"
        self.dst = self.tmp / "clip_001.mp4"
        self.src.write_bytes(b"staged-video")

    def test_retries_winerror5_and_32_then_succeeds(self) -> None:
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _winerror(5)
            if calls["n"] in (2, 3):
                raise _winerror(32)
            return real_replace(src, dst)

        with (
            mock.patch.object(fs_utils.os, "replace", side_effect=flaky_replace),
            mock.patch.object(fs_utils.time, "sleep"),
        ):
            fs_utils.safe_replace_file(self.src, self.dst)

        self.assertEqual(calls["n"], 4)
        self.assertTrue(self.dst.is_file())
        self.assertEqual(self.dst.read_bytes(), b"staged-video")
        self.assertFalse(self.src.exists())

    def test_permanent_winerror5_falls_back_to_copy(self) -> None:
        with (
            mock.patch.object(fs_utils.os, "replace", side_effect=_winerror(5)),
            mock.patch.object(fs_utils.time, "sleep"),
        ):
            fs_utils.safe_replace_file(self.src, self.dst)

        self.assertTrue(self.dst.is_file())
        self.assertEqual(self.dst.read_bytes(), b"staged-video")
        self.assertFalse(self.src.exists())

    def test_finalize_clip_survives_transient_lock(self) -> None:
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 3:
                raise _winerror(33)
            return real_replace(src, dst)

        with (
            mock.patch.object(fs_utils.os, "replace", side_effect=flaky_replace),
            mock.patch.object(fs_utils.time, "sleep"),
        ):
            processor.finalize_clip(self.src, self.dst)

        self.assertTrue(self.dst.is_file())
        self.assertEqual(self.dst.read_bytes(), b"staged-video")

    def test_safe_unlink_does_not_raise(self) -> None:
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            result = fs_utils.safe_unlink(self.src)
        self.assertFalse(result)
        # исходный staged не удалён, но клип уже готов и это лишь warning
        self.assertTrue(self.src.exists())


if __name__ == "__main__":
    unittest.main()
