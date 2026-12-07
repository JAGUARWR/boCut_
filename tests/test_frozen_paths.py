import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import runtime


class TestFrozenPaths(unittest.TestCase):
    def test_bundle_dir_uses_meipass_when_frozen(self):
        with tempfile.TemporaryDirectory() as td:
            meipass = Path(td) / "_internal"
            meipass.mkdir()
            (meipass / "studio" / "web" / "dist").mkdir(parents=True)
            (meipass / "bin").mkdir()
            fake_ffmpeg = meipass / "bin" / "ffmpeg.exe"
            fake_ffmpeg.write_bytes(b"MZ")
            fake_exe = Path(td) / "boCut Studio.exe"
            fake_exe.write_bytes(b"MZ")

            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", str(meipass), create=True), \
                 mock.patch.object(sys, "executable", str(fake_exe)):
                self.assertEqual(runtime.bundle_dir(), meipass.resolve())
                self.assertEqual(runtime.app_dir(), fake_exe.resolve().parent)
                self.assertEqual(runtime.web_dist_dir(), (meipass / "studio" / "web" / "dist").resolve())
                self.assertEqual(Path(runtime.find_ffmpeg()), fake_ffmpeg.resolve())

    def test_frozen_user_data_dir_handles_cyrillic_localappdata(self):
        with tempfile.TemporaryDirectory() as td:
            fake_exe = Path(td) / "boCut Studio.exe"
            fake_exe.write_bytes(b"MZ")
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", str(fake_exe)), \
                 mock.patch.dict(os.environ, {
                     "BOCUT_DATA_DIR": "",
                     "LOCALAPPDATA": r"C:\Users\Иван\AppData\Local",
                     "PUBLIC": r"C:\Users\Public",
                 }):
                ud = runtime.user_data_dir()
                self.assertEqual(ud, Path(r"C:\Users\Public\boCut\data"))
                self.assertTrue(runtime.is_ascii_path(ud))

            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", str(fake_exe)), \
                 mock.patch.dict(os.environ, {
                     "BOCUT_DATA_DIR": "",
                     "LOCALAPPDATA": r"C:\Users\Ivan\AppData\Local",
                     "PUBLIC": r"C:\Users\Public",
                 }):
                ud_ascii = runtime.user_data_dir()
                self.assertEqual(ud_ascii, Path(r"C:\Users\Ivan\AppData\Local\boCut\data"))

    def test_ensure_stdio_replaces_none_streams(self):
        old_out, old_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            runtime.ensure_stdio()
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            self.assertIsInstance(sys.stdout, io.TextIOBase)
        finally:
            if sys.stdout not in (None, old_out):
                sys.stdout.close()
            if sys.stderr not in (None, old_err):
                sys.stderr.close()
            sys.stdout, sys.stderr = old_out, old_err


if __name__ == "__main__":
    unittest.main()
