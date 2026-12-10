import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, runtime_rules


class TestTwitchHlsFallback(unittest.TestCase):
    def test_twitch_vod_uses_m3u8_ffmpeg_and_utf8_env(self):
        env = downloader._cli_subprocess_env()
        self.assertEqual(env.get("PYTHONUTF8"), "1")
        self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")

        opts = downloader._apply_hls_ffmpeg_downloader({"ffmpeg_location": "C:/bin"})
        args = downloader._build_cli_args(opts)
        self.assertIn("--downloader", args)
        idx = args.index("--downloader")
        self.assertEqual(args[idx + 1], "m3u8:ffmpeg")
        self.assertIn("--ffmpeg-location", args)

    def test_hls_init_fragment_error_retries_with_m3u8_ffmpeg(self):
        calls = []

        class FakeYdl:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                calls.append(dict(self.opts))
                if len(calls) == 1:
                    raise RuntimeError(
                        "ERROR: Initialization fragment found after media fragments, unable to download"
                    )
                return {"id": "vod1", "ext": "mp4"}

            def prepare_filename(self, info):
                return str(out_file)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            out_file = tmp / "vod1.mp4"
            out_file.write_bytes(b"mp4" * 100)
            with mock.patch("core.downloader.runtime.is_frozen", return_value=False), \
                 mock.patch("core.downloader.source_cache.lookup_cached_video", return_value=None), \
                 mock.patch("yt_dlp.YoutubeDL", FakeYdl):
                res = downloader.download_video(
                    "https://example.com/hls/playlist.m3u8",
                    tmp,
                    tmp,
                    use_cache=False,
                )
            self.assertEqual(res, out_file)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("external_downloader", calls[0])
            self.assertEqual(calls[1].get("external_downloader"), {"m3u8": "ffmpeg"})

    def test_twitch_download_audio_fallback_extracts_aac_via_ffmpeg(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            extract_calls = []

            def fake_extract(url, opts, log, cancel_event, *args, **kwargs):
                extract_calls.append(dict(opts))
                if len(extract_calls) == 1:
                    raise RuntimeError(
                        "ERROR: Initialization fragment found after media fragments, unable to download"
                    )
                (tmp / "audio_src.mp4").write_bytes(b"video" * 100)
                return {}

            def fake_subproc_run(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"m4a" * 100)
                return mock.Mock(returncode=0, stderr="")

            with mock.patch("core.runtime_rules.load_runtime_rules", return_value=runtime_rules.DEFAULT_RULES), \
                 mock.patch("core.downloader._extract_with_retries", side_effect=fake_extract), \
                 mock.patch("core.downloader.subprocess.run", side_effect=fake_subproc_run) as m_ff:
                out = downloader.download_audio(
                    "https://www.twitch.tv/videos/2950185089",
                    tmp,
                    tmp,
                )

            self.assertEqual(out, tmp / "audio.m4a")
            self.assertTrue(out.is_file())
            self.assertEqual(len(extract_calls), 2)
            self.assertIsNone(extract_calls[0].get("external_downloader"))
            self.assertEqual(extract_calls[1].get("external_downloader"), {"m3u8": "ffmpeg"})
            self.assertEqual(extract_calls[1].get("format"), "worst[acodec!=none]/bestaudio/best")
            ff_cmd = m_ff.call_args[0][0]
            self.assertIn("-vn", ff_cmd)
            self.assertIn("aac", ff_cmd)


if __name__ == "__main__":
    unittest.main()
