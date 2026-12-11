"""Офлайн-регрессии хотфикса v1.3.1: YouTube/Twitch, FFmpeg-ошибки, кэш,
installer и хвостовые чанки длинных VOD.

Все тесты без сети: subprocess/ffmpeg/yt-dlp замоканы.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import downloader, hardware, processor, source_cache, transcriber
from studio.server import media_loader
from studio.server.config_bridge import build_job_config


class TestYouTubeMediaLoader(unittest.TestCase):
    def test_probe_bot_check_friendly_message_and_client_chain(self) -> None:
        calls: list[list[str]] = []

        def _fake_run(cmd, **_kw):
            calls.append(list(cmd))
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=(
                    "ERROR: [youtube] abc: Sign in to confirm you're not a bot. "
                    "Use --cookies-from-browser or --cookies for the authentication."
                ).encode("utf-8"),
            )

        with (
            mock.patch("core.downloader._require_ytdlp_exe", return_value="yt-dlp.exe"),
            mock.patch("core.network.resolve_active_proxy", return_value=None),
            mock.patch.object(media_loader.subprocess, "run", _fake_run),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                media_loader.probe_media("https://www.youtube.com/watch?v=abc123")

        self.assertEqual(str(ctx.exception), media_loader.YOUTUBE_LOGIN_REQUIRED_MSG)
        joined = [" ".join(cmd) for cmd in calls]
        self.assertTrue(any("tv_embedded,android_vr" in item for item in joined))
        self.assertTrue(any("android,mweb" in item for item in joined))

    def test_probe_strips_browser_cookies_after_dpapi(self) -> None:
        calls: list[list[str]] = []
        sample = {"title": "Куки", "duration": 30, "formats": [{"vcodec": "avc1", "height": 1080}]}

        def _fake_run(cmd, **_kw):
            calls.append(list(cmd))
            if len(calls) == 1:
                return SimpleNamespace(
                    returncode=1, stdout=b"", stderr=b"ERROR: Failed to decrypt with DPAPI"
                )
            return SimpleNamespace(
                returncode=0, stdout=json.dumps(sample).encode("utf-8"), stderr=b""
            )

        with (
            mock.patch("core.downloader._require_ytdlp_exe", return_value="yt-dlp.exe"),
            mock.patch("core.network.resolve_active_proxy", return_value=None),
            mock.patch("core.youtube_auth.active_youtube_cookies_file", return_value=None),
            mock.patch.dict(os.environ, {"YTDLP_COOKIES_BROWSER": "chrome"}),
            mock.patch.object(media_loader.subprocess, "run", _fake_run),
        ):
            res = media_loader.probe_media("https://www.youtube.com/watch?v=abc123")

        self.assertEqual(res["title"], "Куки")
        self.assertGreaterEqual(len(calls), 2)
        self.assertIn("--cookies-from-browser", " ".join(calls[0]))
        self.assertNotIn("--cookies-from-browser", " ".join(calls[1]))

    def test_probe_decodes_cp1251_output(self) -> None:
        sample = {"title": "Тестовый ролик", "duration": 12, "formats": []}
        payload = json.dumps(sample, ensure_ascii=False).encode("cp1251")

        with (
            mock.patch("core.downloader._require_ytdlp_exe", return_value="yt-dlp.exe"),
            mock.patch("core.network.resolve_active_proxy", return_value=None),
            mock.patch.object(
                media_loader.subprocess,
                "run",
                lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=payload, stderr=b""),
            ),
        ):
            res = media_loader.probe_media("https://example.com/v")

        self.assertEqual(res["title"], "Тестовый ролик")

    def test_clean_error_keeps_error_line_when_truncating(self) -> None:
        raw = "ERROR: [youtube] abc: Sign in to confirm you're not a bot\n" + (
            "progress noise " * 200
        )
        cleaned = downloader._clean_ytdlp_error(raw, max_chars=120)
        self.assertIn("Sign in to confirm", cleaned)


class TestTwitchFallback(unittest.TestCase):
    def test_region_block_retries_direct_without_proxy(self) -> None:
        calls: list[dict] = []
        options = {"proxy": "http://proxy.local:8080", "concurrent_fragment_downloads": 8}

        def _call():
            calls.append(dict(options))
            if len(calls) == 1:
                raise RuntimeError(
                    "[twitch:stream] ... anonymizer_blocked: Content Restricted In Region"
                )
            return "ok"

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://env-proxy:8080"}):
            result = downloader._run_twitch_direct(
                "https://www.twitch.tv/somechannel", options, lambda _m: None, _call
            )
            self.assertEqual(os.environ.get("HTTPS_PROXY"), "http://env-proxy:8080")

        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("proxy", calls[1])
        self.assertEqual(calls[1]["concurrent_fragment_downloads"], 8)

    def test_region_block_after_direct_gives_hint(self) -> None:
        def _call():
            raise RuntimeError("anonymizer_blocked: Content Restricted In Region")

        with self.assertRaisesRegex(RuntimeError, "VPN/прокси"):
            downloader._run_twitch_direct(
                "https://www.twitch.tv/x", {"proxy": "http://p"}, lambda _m: None, _call
            )

    def test_fallback_is_twitch_only(self) -> None:
        calls: list[int] = []

        def _call():
            calls.append(1)
            raise RuntimeError("anonymizer_blocked")

        with self.assertRaisesRegex(RuntimeError, "anonymizer_blocked"):
            downloader._run_twitch_direct(
                "https://www.youtube.com/watch?v=x",
                {"proxy": "http://p"},
                lambda _m: None,
                _call,
            )
        self.assertEqual(calls, [1])

    def test_media_loader_twitch_direct_retry(self) -> None:
        calls: list[dict] = []

        def _call(opts):
            calls.append(dict(opts))
            if len(calls) == 1:
                raise RuntimeError("anonymizer_blocked: Content Restricted In Region")
            return "ok"

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://env-proxy:8080"}):
            result = media_loader._run_with_cli_fallbacks(
                "https://www.twitch.tv/x", {"proxy": "http://p:1"}, _call
            )
            self.assertEqual(os.environ.get("HTTPS_PROXY"), "http://env-proxy:8080")

        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("proxy", calls[1])

    def test_hls_fragment_threads_stay_at_eight(self) -> None:
        self.assertEqual(downloader.build_ytdlp_opts()["concurrent_fragment_downloads"], 8)


class TestFFmpegErrors(unittest.TestCase):
    def test_progress_beat_detects_slow_but_live_render(self) -> None:
        for line in (
            "frame=  120",
            "out_time_us=12345678",
            "out_time_ms=12345678",
            "out_time=00:00:12.345",
            "time=00:00:03.00",
        ):
            self.assertTrue(processor.ffmpeg_progress_beat(line), line)
        for line in ("frame=0", "out_time=00:00:00.00", "speed=0.35x", "progress=continue", "N/A"):
            self.assertFalse(processor.ffmpeg_progress_beat(line), line)

    def test_watchdog_does_not_kill_slow_progressing_render(self) -> None:
        reason = processor.ffmpeg_watchdog_reason(
            1000.0,
            last_beat=970.0,
            started=0.0,
            got_first_frame=True,
            first_frame_limit=28.0,
            no_progress_limit=180.0,
        )
        self.assertIsNone(reason)

        stalled = processor.ffmpeg_watchdog_reason(
            1200.0,
            last_beat=1000.0,
            started=0.0,
            got_first_frame=True,
            first_frame_limit=28.0,
            no_progress_limit=180.0,
        )
        self.assertIsNotNone(stalled)
        self.assertIn("нет прогресса", stalled or "")

    def test_extract_error_filters_progress_and_metadata(self) -> None:
        stderr = "\n".join(
            [
                "frame=  231 fps= 12 q=28.0 size=    1024kB time=00:00:09.20 bitrate= 900.0kbits/s speed=0.35x",
                "Stream #0:0: Video: h264 (High), yuv420p, 1920x1080, 30 fps",
                "Metadata:",
                "  encoder         : Lavf60.16.100",
                "[libx264 @ 000001] using cpu capabilities: MMX2 SSE2Fast",
                "Conversion failed!",
                "[out#0/mp4 @ 000002] Error opening output file: Permission denied",
            ]
        )
        text = processor.extract_ffmpeg_error(stderr, returncode=1)

        self.assertIn("FFmpeg завершился с кодом 1", text)
        self.assertIn("Conversion failed!", text)
        self.assertIn("Permission denied", text)
        self.assertNotIn("frame=", text)
        self.assertNotIn("Stream #", text)
        self.assertNotIn("Metadata:", text)

    def test_extract_error_reports_watchdog_reason(self) -> None:
        text = processor.extract_ffmpeg_error(
            "frame=1\n", returncode=None, stalled_reason="нет прогресса больше 180 с"
        )
        self.assertIn("Рендер остановлен: нет прогресса больше 180 с", text)


class TestSourceCacheRename(unittest.TestCase):
    def _entry(self, root: Path) -> Path:
        key = source_cache.canonical_source_key("https://example.com/v")
        entry = root / key
        entry.mkdir(parents=True, exist_ok=True)
        return entry

    def test_unique_staging_and_retries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            entry = self._entry(root)
            downloaded = root / "incoming.mp4"
            downloaded.write_bytes(b"x" * 4096)

            seen: list[Path] = []
            real_replace = os.replace

            def _fake_replace(src, dst):
                if ".downloading" in Path(src).name:
                    seen.append(Path(src))
                    if len(seen) < 3:
                        exc = PermissionError(13, "busy", str(src))
                        exc.winerror = 32
                        raise exc
                real_replace(src, dst)

            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache, "_probe_video_info", return_value=(12.0, 1080)),
                mock.patch.object(source_cache.time, "sleep"),
                mock.patch.object(source_cache.os, "replace", _fake_replace),
            ):
                out = source_cache.store_cached_video(
                    "https://example.com/v", downloaded, max_quality="1080p", ffprobe="ffprobe"
                )

            self.assertEqual(out, entry / "video.mp4")
            self.assertEqual(len(seen), 3)
            self.assertTrue(all(".downloading" in p.name for p in seen))
            self.assertTrue(all(p.name != "video.downloading.mp4" for p in seen))
            self.assertEqual(len({p.name for p in seen}), 1)

    def test_busy_fallback_uses_existing_valid_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            entry = self._entry(root)
            target = entry / "video.mp4"
            target.write_bytes(b"y" * 4096)
            downloaded = root / "incoming.mp4"
            downloaded.write_bytes(b"z" * 4096)
            real_replace = os.replace

            def _fake_replace(src, dst):
                if ".downloading" in Path(src).name:
                    exc = PermissionError(13, "busy", str(src))
                    exc.winerror = 32
                    raise exc
                real_replace(src, dst)

            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache, "_probe_video_info", return_value=(12.0, 1080)),
                mock.patch.object(source_cache.time, "sleep"),
                mock.patch.object(source_cache.os, "replace", _fake_replace),
            ):
                out = source_cache.store_cached_video(
                    "https://example.com/v", downloaded, max_quality="1080p", ffprobe="ffprobe"
                )

            self.assertEqual(out, target)
            self.assertEqual(list(entry.glob("*.downloading*")), [])

    def test_busy_fallback_rejects_360p(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            entry = self._entry(root)
            target = entry / "video.mp4"
            target.write_bytes(b"y" * 4096)
            downloaded = root / "incoming.mp4"
            downloaded.write_bytes(b"z" * 4096)
            real_replace = os.replace

            def _fake_replace(src, dst):
                if ".downloading" in Path(src).name:
                    exc = PermissionError(13, "busy", str(src))
                    exc.winerror = 32
                    raise exc
                real_replace(src, dst)

            with (
                mock.patch.object(source_cache, "source_cache_dir", return_value=root),
                mock.patch.object(source_cache, "_probe_video_info", return_value=(12.0, 360)),
                mock.patch.object(source_cache.time, "sleep"),
                mock.patch.object(source_cache.os, "replace", _fake_replace),
            ):
                with self.assertRaises(PermissionError):
                    source_cache.store_cached_video(
                        "https://example.com/v", downloaded, max_quality="1080p", ffprobe="ffprobe"
                    )


class TestInstaller(unittest.TestCase):
    def test_nocompression_for_model_weights(self) -> None:
        iss = (
            Path(__file__).resolve().parent.parent / "packaging" / "installer.iss"
        ).read_text(encoding="utf-8")
        self.assertIn("SolidCompression=no", iss)
        self.assertIn('Excludes: "*.bin"', iss)
        self.assertIn("nocompression", iss)

        model_lines = [
            ln.strip() for ln in iss.splitlines()
            if "nocompression" in ln and "_internal\\models" in ln
        ]
        self.assertTrue(model_lines, "нет отдельного правила для моделей")
        self.assertTrue(any("whisper_small" in ln and "*.bin" in ln for ln in model_lines))
        self.assertIn('DestDir: "{app}\\_internal\\models\\whisper_small"', iss)

        general = next(ln for ln in iss.splitlines() if "recursesubdirs createallsubdirs" in ln)
        self.assertIn('Excludes: "*.bin"', general)


class TestWhisperModelSelection(unittest.TestCase):
    def _job(self, studio_cfg, overrides=None):
        with tempfile.TemporaryDirectory() as td:
            return build_job_config(
                "src.mp4",
                studio_cfg,
                SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None),
                Path(td) / "out",
                overrides=overrides,
            )

    def test_settings_model_beats_default_preset_small(self) -> None:
        # Пресет/черновик по умолчанию несёт sub_model="small", но в Настройках
        # явно выбрана large-v3-turbo — она и должна уйти в JobConfig.
        with mock.patch.dict(os.environ, {"WHISPER_MODEL": "large-v3-turbo"}):
            job = self._job(
                {
                    "sub_model": "small",
                    "crop_mode": "split",
                    "retention_preset": "ring_escape",
                }
            )
        self.assertEqual(job.sub_model, "large-v3-turbo")

    def test_non_default_preset_model_still_wins(self) -> None:
        with mock.patch.dict(os.environ, {"WHISPER_MODEL": "large-v3-turbo"}):
            job = self._job({"sub_model": "medium"})
        self.assertEqual(job.sub_model, "medium")

    def test_explicit_override_wins_over_settings(self) -> None:
        with mock.patch.dict(os.environ, {"WHISPER_MODEL": "small"}):
            job = self._job({"sub_model": "small"}, overrides={"sub_model": "large-v3-turbo"})
        self.assertEqual(job.sub_model, "large-v3-turbo")

    def test_explicit_large_model_is_not_downgraded_on_4gb_vram(self) -> None:
        self.assertEqual(
            transcriber.resolve_whisper_model(
                "large-v3-turbo", cuda_available=True, vram_mb=4096
            ),
            "large-v3-turbo",
        )
        self.assertEqual(
            transcriber.resolve_whisper_model("medium", cuda_available=True, vram_mb=4096),
            "medium",
        )

    def test_explicit_large_model_uses_cuda_on_4gb_in_job_config(self) -> None:
        hw = hardware.HardwareProfile(
            cpu_name="CPU",
            cpu_physical_cores=4,
            cpu_logical_cores=8,
            ram_total_gb=16.0,
            ram_available_gb=8.0,
            encoders=["h264_nvenc", "libx264"],
            whisper_cuda_ok=True,
            gpu_vram_total_gb=4.0,
        )
        sysinfo = SimpleNamespace(
            ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="h264_nvenc", hardware=hw
        )
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {"WHISPER_MODEL": "large-v3-turbo", "PERFORMANCE_MODE": "auto"}
        ):
            job = build_job_config(
                "src.mp4",
                {"sub_model": "small"},
                sysinfo,
                Path(td) / "out",
            )
        self.assertEqual(job.sub_model, "large-v3-turbo")
        self.assertEqual(job.whisper_device, "cuda")
        self.assertEqual(job.whisper_compute, "int8_float16")

    def test_oom_on_large_model_falls_back_to_small_with_log(self) -> None:
        class _FakeModel:
            def __init__(self) -> None:
                self.calls = 0

            def transcribe(self, media, **kwargs):
                self.calls += 1
                seg = SimpleNamespace(
                    end=5.0, words=[SimpleNamespace(word="ok", start=1.0, end=1.4)]
                )
                return [seg], SimpleNamespace(duration=5.0, language="ru", language_probability=0.9)

        fake = _FakeModel()
        logs: list[str] = []

        def _load(_cls, model_size, _device, _compute, _threads, _log, **_kw):
            if model_size == "large-v3-turbo":
                raise RuntimeError("CUDA out of memory. Tried to allocate 2.0 GiB")
            return fake

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch.object(transcriber, "_load_whisper_model", side_effect=_load),
        ):
            words = transcriber.transcribe_words(
                "clip.mp4",
                model_size="large-v3-turbo",
                device="cuda",
                compute_type="int8_float16",
                whisper_backend="faster_whisper",
                duration=30.0,
                log=logs.append,
            )

        self.assertTrue(words)
        self.assertEqual(fake.calls, 1)
        joined = "\n".join(logs)
        self.assertIn("Модель речи: large-v3-turbo", joined)
        self.assertIn("не поместилась в VRAM", joined)
        self.assertIn("small", joined)


class _FakeWhisperModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, media, **kwargs):
        self.calls.append(kwargs)
        seg = SimpleNamespace(
            end=10.0,
            words=[SimpleNamespace(word="w", start=0.5, end=0.9)],
        )
        return [seg], SimpleNamespace(duration=10.0, language="ru", language_probability=0.9)


class TestLongVodChunks(unittest.TestCase):
    def _run_chunked(self, duration: float, read):
        model = _FakeWhisperModel()
        logs: list[str] = []

        def _fake_read(ffmpeg_bin, src, start, dur, *args, **kwargs):
            return read(ffmpeg_bin, src, start, dur)

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_ffmpeg_bin", return_value="ffmpeg"),
            mock.patch.object(
                transcriber,
                "_extract_whisper_wav",
                side_effect=AssertionError("полный WAV не нужен"),
            ),
            mock.patch.object(transcriber, "_read_chunk_audio", side_effect=_fake_read),
            mock.patch.object(transcriber, "_load_whisper_model", return_value=model),
        ):
            words = transcriber.transcribe_words(
                "vod.mp4",
                model_size="small",
                duration=duration,
                device="cpu",
                log=logs.append,
            )
        return words, logs, model

    def test_tail_chunk_eof_returns_accumulated_words(self) -> None:
        calls: list[tuple[float, float]] = []

        def _read(_ffmpeg, _src, start, dur):
            calls.append((start, dur))
            if len(calls) == 2:
                transcriber._record_chunk_decode_error("EOF")
                return None
            return [0.0] * 1600

        words, logs, _model = self._run_chunked(1500.0, _read)

        self.assertEqual(len(calls), 2)
        self.assertTrue(words, "слова первого чанка должны сохраниться")
        self.assertTrue(any("Достигнут конец аудиодорожки" in line for line in logs))

    def test_chunk_plan_skips_micro_tail_at_8982_seconds(self) -> None:
        self.assertEqual(transcriber.count_long_audio_chunks(8982.0), 10)
        self.assertEqual(transcriber.count_long_audio_chunks(2400.0), 3)

        calls: list[tuple[float, float]] = []

        def _read(_ffmpeg, _src, start, dur):
            calls.append((start, dur))
            return [0.0] * 1600

        self._run_chunked(8982.0, _read)

        starts = [round(start, 3) for start, _dur in calls]
        self.assertNotIn(8980.0, starts)
        self.assertEqual(len(calls), 10)

    def test_first_chunk_decode_error_still_raises_with_reason(self) -> None:
        def _read(_ffmpeg, _src, _start, _dur):
            transcriber._record_chunk_decode_error("Invalid data found when processing input")
            return None

        with self.assertRaises(RuntimeError) as ctx:
            self._run_chunked(1500.0, _read)

        message = str(ctx.exception)
        self.assertIn("чанк 1", message)
        self.assertIn("Invalid data found", message)

    def test_decode_fallback_uses_ignore_err_and_accurate_seek(self) -> None:
        cmd = transcriber._chunk_pipe_cmd(
            "ffmpeg", Path("vod.mp4"), 8980.0, 2.0, accurate=True, ignore_err=True
        )
        joined = " ".join(cmd)
        self.assertIn("-err_detect ignore_err", joined)
        self.assertLess(joined.index("-i"), joined.index("-ss"))

        wav_cmd = transcriber._wav_segment_cmd(
            "ffmpeg", Path("vod.mp4"), 8980.0, 2.0, Path("c.wav"), accurate=True, ignore_err=True
        )
        self.assertIn("-err_detect ignore_err", " ".join(wav_cmd))

    def test_read_chunk_audio_retries_with_fallback(self) -> None:
        seen: list[list[str]] = []

        def _fake_run(cmd, timeout_s, cancel_event=None):
            seen.append(list(cmd))
            if len(seen) == 1:
                return 1, b"", "Invalid data found when processing input"
            return 0, b"\x00\x00" * 1600, ""

        with mock.patch.object(transcriber, "_run_pipe_cmd", _fake_run):
            audio = transcriber._read_chunk_audio("ffmpeg", Path("vod.mp4"), 8980.0, 2.0)

        self.assertIsNotNone(audio)
        assert audio is not None
        self.assertEqual(audio.size, 1600)
        self.assertEqual(len(seen), 2)
        self.assertIn("-err_detect", seen[1])

    def test_read_chunk_audio_empty_success_is_eof(self) -> None:
        with mock.patch.object(transcriber, "_run_pipe_cmd", lambda *_a, **_k: (0, b"", "")):
            self.assertIsNone(
                transcriber._read_chunk_audio("ffmpeg", Path("vod.mp4"), 8980.0, 2.0)
            )
        self.assertIn("EOF", transcriber.take_chunk_decode_error())


if __name__ == "__main__":
    unittest.main()
