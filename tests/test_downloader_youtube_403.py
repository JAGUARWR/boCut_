"""Офлайн-тесты YouTube 403 в «Загрузчике»: перебор клиентов и флаги yt-dlp."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio.server import media_loader

YOUTUBE_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
FORBIDDEN = "ERROR: unable to download video data: HTTP Error 403: Forbidden"


def _base_opts(tmp: Path) -> dict:
    return {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "outtmpl": str(tmp / "%(title).90s.%(ext)s"),
        "merge_output_format": "mp4",
    }


class TestYoutubeClientChain(unittest.TestCase):
    def test_chain_prefers_tv_and_includes_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            attempts = media_loader._youtube_client_attempts(
                _base_opts(Path(td)), quality="max"
            )

        clients = [
            tuple((a.get("extractor_args") or {}).get("youtube", {}).get("player_client") or ())
            for a in attempts
        ]
        self.assertEqual(clients[0], ("tv", "android_vr"))
        self.assertIn(("web_safari",), clients)
        self.assertIn(("web", "default"), clients)
        self.assertEqual(clients[-1], ())
        self.assertEqual(attempts[-1]["format"], "bestvideo+bestaudio/best")

    def test_720p_keeps_format_but_still_rotates_clients(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fmt = (
                "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
            )
            opts = {**_base_opts(Path(td)), "format": fmt}
            attempts = media_loader._youtube_client_attempts(opts, quality="720p")
        self.assertTrue(attempts)
        self.assertTrue(all(a["format"] == fmt for a in attempts))
        self.assertGreater(len(attempts), 1)


class TestFallbacks(unittest.TestCase):
    def _run(self, call) -> tuple[list[dict], list[str]]:
        calls: list[dict] = []
        logs: list[str] = []

        def _call(opts: dict) -> bool:
            calls.append(dict(opts))
            return call(len(calls), opts)

        def _direct(_url: str, _opts: dict, _log, cb):
            return cb()

        with tempfile.TemporaryDirectory() as td:
            opts = _base_opts(Path(td))
            attempts = media_loader._youtube_client_attempts(opts, quality="max")
            with mock.patch.object(media_loader.downloader, "_run_twitch_direct", side_effect=_direct):
                media_loader._run_with_cli_fallbacks(
                    YOUTUBE_URL,
                    opts,
                    _call,
                    log=logs.append,
                    attempts=attempts,
                )
        return calls, logs

    def test_first_client_403_retries_with_next_client(self) -> None:
        def _call(n: int, _opts: dict) -> bool:
            if n == 1:
                raise RuntimeError(FORBIDDEN)
            return True

        calls, logs = self._run(_call)
        self.assertEqual(len(calls), 2)
        first = (calls[0].get("extractor_args") or {}).get("youtube", {}).get("player_client")
        second = (calls[1].get("extractor_args") or {}).get("youtube", {}).get("player_client")
        self.assertEqual(first, ["tv", "android_vr"])
        self.assertNotEqual(first, second)
        self.assertTrue(any("следующий вариант" in line for line in logs))

    def test_all_clients_403_gives_readable_error(self) -> None:
        def _call(_n: int, _opts: dict) -> bool:
            raise RuntimeError(FORBIDDEN)

        with self.assertRaises(RuntimeError) as ctx:
            self._run(_call)
        message = str(ctx.exception)
        self.assertIn("все клиенты получили отказ", message)
        self.assertIn("403", message)
        self.assertIn("unable to download video data", message)


class TestCliFlags(unittest.TestCase):
    def _args(self, tmp: Path) -> list[str]:
        req = {
            "url": YOUTUBE_URL,
            "mode": "video",
            "start": None,
            "end": None,
            "opts": _base_opts(tmp),
        }
        return media_loader._download_args_from_opts(req, req["opts"])

    def test_no_cache_dir_and_deno_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch(
                "core.downloader.runtime.find_deno", return_value=r"C:\tools\deno.exe"
            ):
                args = self._args(Path(td))
        self.assertIn("--no-cache-dir", args)
        self.assertIn("--js-runtimes", args)
        self.assertIn(r"deno:C:\tools\deno.exe", args)

    def test_non_youtube_has_no_no_cache_dir(self) -> None:
        req = {
            "url": "https://example.com/video.mp4",
            "mode": "video",
            "start": None,
            "end": None,
            "opts": _base_opts(Path(".")),
        }
        with mock.patch("core.downloader.runtime.find_deno", return_value=None):
            args = media_loader._download_args_from_opts(req, req["opts"])
        self.assertNotIn("--no-cache-dir", args)


if __name__ == "__main__":
    unittest.main()
