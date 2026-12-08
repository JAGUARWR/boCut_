"""Регрессионные тесты для v1.1.11: runtime_rules.json и /api/system/repair."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import downloader, runtime_rules
from studio.server import repair as server_repair
from utils.system_check import SystemInfo


class TestV1111Regressions(unittest.TestCase):
    def test_root_runtime_rules_json_valid(self) -> None:
        root_rules = Path("runtime_rules.json")
        self.assertTrue(root_rules.is_file())
        parsed = json.loads(root_rules.read_text(encoding="utf-8"))
        valid = runtime_rules._validate_rules(parsed)
        self.assertIsNotNone(valid)
        assert valid is not None
        self.assertEqual(valid["schema_version"], 1)
        self.assertIn("android", valid["ytdlp"]["youtube_player_clients"])

    def test_sanitize_extra_args_blocks_dangerous_flags(self) -> None:
        raw = [
            "--sleep-requests", "1",
            "--exec", "calc.exe",
            "-o", "evil.mp4",
            "--output=evil2.mp4",
            "-P", "/tmp",
            "-Ptemp:/tmp",
            "--paths", "/tmp",
            "--config-location", "bad.conf",
            "--geo-bypass",
        ]
        cleaned = runtime_rules.sanitize_extra_args(raw)
        self.assertEqual(cleaned, ["--sleep-requests", "1", "--geo-bypass"])

    def test_downloader_uses_remote_runtime_rules(self) -> None:
        fake_rules = {
            "schema_version": 1,
            "ytdlp": {
                "youtube_player_clients": ["tv", "ios"],
                "twitch_m3u8_downloader": "ffmpeg",
                "extra_args": ["--geo-bypass", "--exec", "bad.exe"],
                "force_ipv4_on_dns_error": True,
            },
            "notice": "",
        }
        with mock.patch("core.runtime_rules.load_runtime_rules", return_value=fake_rules):
            attempts = downloader._effective_client_attempts()
            self.assertEqual(attempts[1], {"player_client": ["tv", "ios"]})
            cli_args = downloader._build_cli_args({})
            self.assertIn("--geo-bypass", cli_args)
            self.assertNotIn("--exec", cli_args)
            self.assertNotIn("bad.exe", cli_args)

    def test_system_repair_stops_processes_before_updating_ytdlp_and_clears_cache(self) -> None:
        call_order: list[str] = []

        class _FakeJobManager:
            def stop_all_active_processes(self) -> int:
                call_order.append("stop_processes")
                return 2

        def _fake_update_ytdlp() -> str:
            call_order.append("update_ytdlp")
            return "2026.12.01"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            temp_dir = tmp_path / "temp"
            temp_dir.mkdir()
            part_file = temp_dir / "vid.mp4.part"
            part_file.write_bytes(b"partial")

            gpu_cache = tmp_path / "webview_cache" / "EBWebView" / "Default" / "GPUCache"
            gpu_cache.mkdir(parents=True)
            (gpu_cache / "data_0").write_bytes(b"cache")

            with (
                mock.patch("studio.server.repair._kill_orphaned_bocut_tools", return_value=0),
                mock.patch("studio.server.repair.downloader.update_ytdlp_binary", side_effect=_fake_update_ytdlp),
                mock.patch("studio.server.repair.runtime_rules.load_runtime_rules", return_value=runtime_rules.DEFAULT_RULES),
                mock.patch("studio.server.repair.runtime_rules.get_rules_status", return_value={"source": "remote"}),
                mock.patch("studio.server.repair.paths.TEMP_DIR", temp_dir),
                mock.patch("studio.server.repair._webview2_gpu_cache_dirs", return_value=[gpu_cache]),
                mock.patch("studio.server.repair.network.resolve_active_proxy", return_value=None),
                mock.patch("studio.server.repair.network.test_youtube_reachability", return_value=(True, "HTTP 204")),
                mock.patch(
                    "studio.server.repair.check_system",
                    return_value=SystemInfo(ffmpeg="ffmpeg.exe", ffprobe="ffprobe.exe", nvenc=True),
                ),
            ):
                res = server_repair.run_system_repair(_FakeJobManager())

            self.assertTrue(res["ok"])
            self.assertEqual(call_order, ["stop_processes", "update_ytdlp"])
            self.assertFalse(part_file.exists())
            self.assertFalse(gpu_cache.exists())
            self.assertEqual([s["id"] for s in res["steps"]], ["processes", "ytdlp", "rules", "cache", "network", "hardware"])
            hw_step = next(s for s in res["steps"] if s["id"] == "hardware")
            self.assertTrue(hw_step["ok"])
            self.assertIn("h264_nvenc", hw_step["detail"])

    def test_update_ytdlp_binary_never_uses_pip_and_downloads_exe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            udata = Path(tmp)
            fake_payload = b"MZ" + (b"0" * 5_500_000)

            class _FakeStreamResp:
                def raise_for_status(self) -> None:
                    return None

                def iter_bytes(self, chunk_size: int = 1024):
                    yield fake_payload

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class _FakeClient:
                def __init__(self, **_kw):
                    pass

                def stream(self, *_args, **_kw):
                    return _FakeStreamResp()

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            with (
                mock.patch("core.downloader.runtime.is_frozen", return_value=False),
                mock.patch("core.downloader.runtime.user_data_dir", return_value=udata),
                mock.patch("core.downloader.network.resolve_active_proxy", return_value="http://127.0.0.1:7890"),
                mock.patch("httpx.Client", _FakeClient),
                mock.patch("utils.system_check.run_hidden", return_value=mock.MagicMock(returncode=0, stdout="2026.12.08\n")),
            ):
                ver = downloader.update_ytdlp_binary()

            self.assertEqual(ver, "2026.12.08")
            dst = udata / "bin" / ("yt-dlp.exe" if Path("C:/").exists() else "yt-dlp")
            self.assertTrue(dst.is_file())
            self.assertGreater(dst.stat().st_size, 5_000_000)


if __name__ == "__main__":
    unittest.main()
