import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, processor, runtime, updater


class TestV119Regressions(unittest.TestCase):
    def test_app_version_119_and_ytdlp_in_packaging_and_workflow(self):
        normalized = updater.normalize_version(runtime.APP_VERSION)
        self.assertIsNotNone(normalized)
        self.assertGreaterEqual(tuple(int(x) for x in normalized.split(".")), (1, 1, 9))
        spec_txt = Path("packaging/bocut.spec").read_text(encoding="utf-8")
        wf_txt = Path(".github/workflows/release-win.yml").read_text(encoding="utf-8")
        self.assertIn("yt-dlp.exe", spec_txt)
        self.assertIn("yt-dlp.exe", wf_txt)

    def test_frozen_finds_bundled_ytdlp_and_falls_back_to_python_ytdlp(self):
        with tempfile.TemporaryDirectory() as td:
            meipass = Path(td) / "_internal"
            (meipass / "bin").mkdir(parents=True)
            bundled_ytdlp = meipass / "bin" / "yt-dlp.exe"
            bundled_ytdlp.write_bytes(b"MZ")
            fake_exe = Path(td) / "boCut Studio.exe"
            fake_exe.write_bytes(b"MZ")

            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", str(meipass), create=True), \
                 mock.patch.object(sys, "executable", str(fake_exe)), \
                 mock.patch("core.runtime.user_data_dir", return_value=Path(td) / "udata"):
                self.assertEqual(Path(runtime.find_ytdlp()), bundled_ytdlp.resolve())

            # Если yt-dlp.exe отсутствует везде — НЕ падает, а использует yt_dlp.YoutubeDL
            out_file = Path(td) / "vod1.mp4"
            out_file.write_bytes(b"mp4" * 100)

            class FakeYdl:
                def __init__(self, opts):
                    self.opts = opts

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def extract_info(self, url, download=True):
                    return {"id": "vod1", "ext": "mp4", "url": "https://cdn.example/v.mp4"}

                def prepare_filename(self, info):
                    return str(out_file)

            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch("core.downloader._find_ytdlp_exe_or_none", return_value=None), \
                 mock.patch("core.downloader.source_cache.lookup_cached_video", return_value=None), \
                 mock.patch("yt_dlp.YoutubeDL", FakeYdl):
                res = downloader.download_video("https://example.com/v", Path(td), Path(td), use_cache=False)
                self.assertEqual(res, out_file)
                pr = downloader.probe_media_metadata("https://example.com/v")
                self.assertIsInstance(pr, dict)

    def test_normalized_webcam_box_scales_to_1080p_and_720p(self):
        region = (0.69, 0.66, 0.30, 0.33)
        split = processor.SplitSettings(region=region, cam_top=True, cam_pct=35)
        graph = processor.build_filter_complex("split", banner=None, split=split)
        self.assertIn("crop=iw*0.3:ih*0.33:iw*0.69:ih*0.66", graph)

        for w, h in ((1920, 1080), (1280, 720)):
            px_x = round(w * region[0])
            px_y = round(h * region[1])
            px_w = round(w * region[2])
            px_h = round(h * region[3])
            self.assertGreater(px_w, 0)
            self.assertGreater(px_h, 0)
            self.assertLessEqual(px_x + px_w, w)
            self.assertLessEqual(px_y + px_h, h)


if __name__ == "__main__":
    unittest.main()
