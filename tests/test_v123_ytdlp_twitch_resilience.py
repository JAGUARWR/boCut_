"""Регрессионные тесты для v1.2.3: откат форматов YouTube и устойчивость мониторинга Twitch."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import downloader
from studio.server import streamers


class TestV123YtdlpTwitchResilience(unittest.TestCase):
    def test_youtube_requested_format_not_available_triggers_universal_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_video = tmp_path / "video.mp4"
            out_video.write_bytes(b"mp4" * 5000)

            seen_cmds: list[list[str]] = []

            def _fake_cli(_exe: str, args: list[str], **_kw) -> str:
                seen_cmds.append(list(args))
                if len(seen_cmds) == 1:
                    raise RuntimeError("ERROR: [youtube] hnE7ZIMfibc: Requested format is not available")
                return str(out_video)

            with (
                mock.patch("core.downloader.runtime.is_frozen", return_value=True),
                mock.patch("core.downloader._find_ytdlp_exe_or_none", return_value="yt-dlp.exe"),
                mock.patch("core.downloader._run_ytdlp_cli", side_effect=_fake_cli),
                mock.patch("core.downloader.network.resolve_active_proxy", return_value=None),
                mock.patch("core.downloader.source_cache.lookup_cached_video", return_value=None),
                mock.patch("core.downloader.source_cache.store_cached_video", return_value=out_video),
                mock.patch("core.downloader.time.sleep", return_value=None),
            ):
                res = downloader.download_video(
                    "https://www.youtube.com/watch?v=hnE7ZIMfibc",
                    tmp_path,
                    tmp_path,
                    max_quality="1080p",
                )

            self.assertEqual(res, out_video)
            self.assertEqual(len(seen_cmds), 2)
            # Первый шаг цепочки — безопасные клиенты tv_embedded,android_vr с
            # качественным селектором; второй — android,mweb (без web/ios).
            f_idx1 = seen_cmds[0].index("-f") + 1
            f_idx2 = seen_cmds[1].index("-f") + 1
            self.assertIn("1080", seen_cmds[0][f_idx1])
            self.assertEqual(seen_cmds[1][f_idx2], "bestvideo+bestaudio/best[vcodec!=none]")
            self.assertIn("--extractor-args", seen_cmds[1])
            ea_idx = seen_cmds[1].index("--extractor-args") + 1
            self.assertIn("tv_embedded", seen_cmds[1][ea_idx])
            self.assertNotIn("web", seen_cmds[1][ea_idx])
            self.assertNotIn("ios", seen_cmds[1][ea_idx])

    def test_twitch_monitor_uses_force_ipv4_proxy_cp1251_decode_and_friendly_error(self) -> None:
        cp1251_err = (
            "ERROR: enzzai: Unable to download JSON metadata: "
            "ConnectionResetError(10054, 'Удаленный хост принудительно разорвал существующее подключение')"
        ).encode("cp1251")
        seen_cmds: list[list[str]] = []

        def _fake_runner(cmd: list[str]) -> subprocess.CompletedProcess:
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, returncode=1, stdout=b"", stderr=cp1251_err)

        with (
            mock.patch("studio.server.streamers.network.resolve_active_proxy", return_value="http://127.0.0.1:7890"),
            mock.patch("studio.server.streamers.runtime.find_ytdlp", return_value="yt-dlp.exe"),
            mock.patch("studio.server.streamers.time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                streamers.fetch_twitch_latest_vod("https://www.twitch.tv/enzzai", subprocess_runner=_fake_runner)

        self.assertEqual(len(seen_cmds), 2)  # 1 ретрай при ConnectionResetError 10054
        for cmd in seen_cmds:
            self.assertIn("--force-ipv4", cmd)
            self.assertIn("--proxy", cmd)
            self.assertIn("http://127.0.0.1:7890", cmd)
        msg = str(ctx.exception)
        self.assertNotIn("\ufffd", msg)
        self.assertIn("Нет связи с Twitch", msg)


if __name__ == "__main__":
    unittest.main()
