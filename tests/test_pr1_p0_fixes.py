"""Регрессионные юнит-тесты для PR 1: критические P0-фиксы ядра, очереди и моделей."""
from __future__ import annotations

import logging
import tempfile
import threading
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from core import local_analyze, models_manager, smart_cutter
from studio import desktop
from studio.server.app import create_app
from studio.server.config_bridge import build_job_config
from studio.server.db import StudioDB
from studio.server.jobs import JobManager, _build_clip_ass


@dataclass
class _W:
    text: str
    start: float
    end: float
    hidden: bool = False
    censored: bool = False


class _DummyEmbedder:
    def encode(self, texts: list[str], *, prefix: str = "passage: ", batch_size: int = 32, cancel_event=None, on_batch=None) -> np.ndarray:
        vecs: list[np.ndarray] = []
        for t in texts:
            low = t.lower()
            v = np.zeros(4, dtype=np.float32)
            if any(k in low for k in ("секрет", "почему", "?")):
                v[0] += 1.5
            if any(k in low for k in ("истори", "инсайт", "реакц")):
                v[1] += 1.5
            if np.linalg.norm(v) < 1e-6:
                v[2] = 1.0
            v /= np.linalg.norm(v)
            vecs.append(v)
        return np.vstack(vecs) if vecs else np.zeros((0, 4), dtype=np.float32)


def _make_words(items: list[tuple[str, float, float]]) -> list[_W]:
    out: list[_W] = []
    for text, s, e in items:
        toks = text.split()
        dt = (e - s) / max(1, len(toks))
        for idx, tok in enumerate(toks):
            out.append(_W(tok, round(s + idx * dt, 3), round(s + (idx + 1) * dt, 3)))
    return out


class TestPr1AudioEnergy(unittest.TestCase):
    def test_audio_energy_curve_normalizes_db_and_handles_missing_audio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "clip.mp4"
            media.write_bytes(b"fake")

            with mock.patch("core.local_analyze.cached_energy_curve", return_value=([-50.0, -26.0, -2.0, -60.0], -26.0)):
                curve = local_analyze._audio_energy_curve(media, duration=4.0, step_sec=1.0)
            self.assertEqual(len(curve), 4)
            self.assertAlmostEqual(curve[0], 0.0, places=4)
            self.assertAlmostEqual(curve[1], 0.5, places=4)
            self.assertAlmostEqual(curve[2], 1.0, places=4)
            self.assertEqual(curve[3], 0.0)

            with mock.patch("core.local_analyze.cached_energy_curve", return_value=([], -30.0)):
                empty_curve = local_analyze._audio_energy_curve(media, duration=4.0, step_sec=1.0)
            self.assertEqual(empty_curve, [])

            missing = Path(tmp) / "absent.mp4"
            self.assertEqual(local_analyze._audio_energy_curve(missing, duration=4.0), [])

    def test_smart_cutter_uses_audio_energy_and_does_not_swallow_attribute_error(self) -> None:
        words = _make_words([
            ("Почему произошла эта история.", 0.0, 12.0),
            ("В конце случился главный поворот.", 12.2, 24.0),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "clip.mp4"
            media.write_bytes(b"fake")

            # Сильная кульминация во второй половине поднимает score по сравнению с плоской тишиной
            climax_curve = [0.2] * 12 + [0.95] * 14
            quiet_curve = [0.05] * 26
            with mock.patch("core.local_analyze._audio_energy_curve", return_value=climax_curve) as mocked_curve:
                loud_res = smart_cutter.find_smart_clips(
                    words, duration=26.0, count=1, min_len=15.0, max_len=30.0,
                    smart_fill_mode="fill", media=media, embedder=_DummyEmbedder(),
                )
            mocked_curve.assert_called_once_with(media, 26.0, step_sec=1.0)
            with mock.patch("core.local_analyze._audio_energy_curve", return_value=quiet_curve):
                quiet_res = smart_cutter.find_smart_clips(
                    words, duration=26.0, count=1, min_len=15.0, max_len=30.0,
                    smart_fill_mode="fill", media=media, embedder=_DummyEmbedder(),
                )
            self.assertTrue(loud_res and quiet_res)
            self.assertGreater(loud_res[0].score, quiet_res[0].score)

            # Ошибка кода (AttributeError) больше не глушится молча
            with (
                mock.patch("core.local_analyze._audio_energy_curve", side_effect=AttributeError("missing")),
                self.assertRaises(AttributeError),
            ):
                smart_cutter.find_smart_clips(
                    words, duration=26.0, count=1, min_len=15.0, max_len=30.0,
                    smart_fill_mode="fill", media=media, embedder=_DummyEmbedder(),
                )

            # Runtime-ошибка чтения медиа логируется как warning и даёт безопасный фолбэк
            logs: list[str] = []
            with (
                mock.patch("core.local_analyze._audio_energy_curve", side_effect=RuntimeError("ffmpeg fail")),
                self.assertLogs("core.smart_cutter", level=logging.WARNING),
            ):
                fallback_res = smart_cutter.find_smart_clips(
                    words, duration=26.0, count=1, min_len=15.0, max_len=30.0,
                    smart_fill_mode="fill", media=media, embedder=_DummyEmbedder(), log=logs.append,
                )
            self.assertTrue(fallback_res)
            self.assertTrue(any("аудио-энерг" in line.lower() for line in logs))


class TestPr1JobsAndRerender(unittest.TestCase):
    def _make_manager(self, tmp: str) -> JobManager:
        db = StudioDB(Path(tmp) / "studio.db")
        mgr = JobManager(db)
        mgr._pending_queue.clear()
        return mgr

    def test_cancel_batch_rerender_calls_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = self._make_manager(tmp)
            ev = threading.Event()

            class _RendererOnlyCancel:
                def __init__(self) -> None:
                    self.cancelled = False

                def cancel(self) -> None:
                    self.cancelled = True

            renderer = _RendererOnlyCancel()
            pid = "proj_batch"
            mgr._batch_rerender_cancels[pid] = ev
            mgr._batch_rerender_renderers[pid] = renderer
            mgr._batch_rerender_jobs[pid] = {
                "project_id": pid,
                "status": "running",
                "total": 3,
                "done": 0,
                "stage": "Рендер…",
            }
            ok = mgr.cancel_batch_rerender(pid)
            self.assertTrue(ok)
            self.assertTrue(ev.is_set())
            self.assertTrue(renderer.cancelled)
            self.assertTrue(mgr._batch_rerender_jobs[pid]["cancelled"])

    def test_resolve_clip_source_video_calls_download_sections_with_valid_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = self._make_manager(tmp)
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            proj = {
                "id": "p_vod",
                "source_mode": "stream_vod",
                "source_url_or_path": "https://www.twitch.tv/videos/123456789",
                "output_dir": str(out_dir),
                "config": {"max_quality": "720p"},
                "checkpoint": {},
            }
            mgr.db.create_project(
                title="VOD",
                source_url_or_path=proj["source_url_or_path"],
                source_mode="stream_vod",
                config=proj["config"],
                project_id="p_vod",
                output_dir=str(out_dir),
            )
            mgr.db.replace_project_clips(
                "p_vod",
                [{"index_num": 0, "title": "c1", "start_sec": 120.5, "end_sec": 155.0, "words": []}],
            )
            clip = mgr.db.list_clips("p_vod")[0]

            sysinfo = SimpleNamespace(
                ffmpeg=str(Path(tmp) / "bin" / "ffmpeg.exe"),
                ffprobe=str(Path(tmp) / "bin" / "ffprobe.exe"),
                encoder="libx264",
                hardware=None,
            )
            fake_dl = Path(tmp) / "dl" / "section_000.mp4"
            fake_dl.parent.mkdir(parents=True, exist_ok=True)
            fake_dl.write_bytes(b"mp4")

            captured: dict[str, object] = {}

            def _fake_download_sections(
                url: str,
                temp_dir: Path,
                ffmpeg_location: Path,
                ranges: list[tuple[float, float]],
                **kwargs,
            ) -> list[Path]:
                captured["url"] = url
                captured["temp_dir"] = temp_dir
                captured["ffmpeg_location"] = ffmpeg_location
                captured["ranges"] = ranges
                captured["kwargs"] = kwargs
                return [fake_dl]

            ev = threading.Event()
            with mock.patch("studio.server.jobs.downloader.download_sections", side_effect=_fake_download_sections), \
                 mock.patch("studio.server.jobs.processor.has_video_stream", return_value=True):
                src_path, offset = mgr._resolve_clip_source_video(proj, clip, sysinfo, cancel_event=ev)

            self.assertEqual(src_path, fake_dl)
            self.assertEqual(offset, 120.5)
            self.assertEqual(captured["url"], "https://www.twitch.tv/videos/123456789")
            self.assertIsInstance(captured["temp_dir"], Path)
            self.assertEqual(captured["ffmpeg_location"], Path(sysinfo.ffmpeg).parent)
            self.assertEqual(captured["ranges"], [(120.5, 155.0)])
            self.assertIs(captured["kwargs"]["cancel_event"], ev)
            self.assertEqual(captured["kwargs"]["max_quality"], "720p")

    def test_build_clip_ass_uses_runtime_fonts_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_fonts = Path(tmp) / "bundle_fonts"
            fake_fonts.mkdir(parents=True, exist_ok=True)
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
            job_cfg = build_job_config(
                "clip.mp4",
                {"subs_enabled": True, "sub_style": "Караоке", "sub_font": "Montserrat ExtraBold"},
                sysinfo,
                out_dir,
            )
            with mock.patch("studio.server.jobs.runtime.fonts_dir", return_value=fake_fonts) as mocked_fd:
                ass_path, resolved_fonts = _build_clip_ass(
                    [{"word": "привет", "start": 0.2, "end": 1.0}],
                    0.0, 2.0,
                    Path(tmp) / "sub.ass",
                    job_cfg,
                )
            self.assertTrue(ass_path and ass_path.is_file())
            self.assertEqual(resolved_fonts, fake_fonts)
            mocked_fd.assert_called_once()

    def test_banner_audio_volume_propagated_in_rerender_and_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = self._make_manager(tmp)
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            src = Path(tmp) / "src.mp4"
            src.write_bytes(b"video")

            proj = mgr.db.create_project(
                title="Vol",
                source_url_or_path=str(src),
                source_mode="video",
                config={"banner_audio_volume": 0.35},
                project_id="p_vol",
                output_dir=str(out_dir),
            )
            mgr.db.update_project("p_vol", source_media_path=str(src))
            mgr.db.replace_project_clips(
                "p_vol",
                [{
                    "index_num": 0, "title": "c1", "start_sec": 0.0, "end_sec": 6.0,
                    "words": [{"word": "тест", "start": 0.5, "end": 1.2}],
                }],
            )
            clip = mgr.db.list_clips("p_vol")[0]
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)

            captured_vols: list[float] = []

            def _fake_render_clips(*args, **kwargs):
                captured_vols.append(kwargs.get("banner_audio_volume"))
                wdir = Path(args[3])
                out_mp4 = wdir / "clip_001.mp4"
                out_mp4.write_bytes(b"rendered")
                return [out_mp4]

            with mock.patch("studio.server.jobs.processor.has_video_stream", return_value=True), \
                 mock.patch("studio.server.jobs.render_clips", side_effect=_fake_render_clips), \
                 mock.patch("studio.server.jobs._make_thumb", return_value=""):
                mgr._rerender_single_clip_atomic(
                    mgr.db.get_project("p_vol") or proj,
                    clip,
                    src,
                    sysinfo,
                    config_overrides={"banner_audio_volume": 0.42},
                )

            with (
                mock.patch("studio.server.jobs.paths.TEMP_DIR", Path(tmp)),
                mock.patch("studio.server.jobs.check_system", return_value=sysinfo),
                mock.patch("studio.server.jobs.splitter.probe_duration", return_value=12.0),
                mock.patch("studio.server.jobs.processor.has_video_stream", return_value=True),
                mock.patch("studio.server.jobs.render_clips", side_effect=_fake_render_clips),
            ):
                mgr.test_render_preview(
                    clip_id=None,
                    source=str(src),
                    config_dict={"banner_audio_volume": 0.65},
                )

            self.assertEqual(captured_vols, [0.42, 0.65])


class TestPr1ShutdownCleanup(unittest.TestCase):
    def test_fastapi_lifespan_shutdown_calls_stop_all_active_processes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.db")
            mgr = JobManager(db)
            stop_calls = 0
            orig_stop = mgr.stop_all_active_processes

            def _tracked_stop() -> int:
                nonlocal stop_calls
                stop_calls += 1
                return orig_stop()

            mgr.stop_all_active_processes = _tracked_stop  # type: ignore[method-assign]
            app = create_app(db=db, job_manager=mgr, web_dist=Path(tmp), api_token="tok")
            with TestClient(app):
                pass
            self.assertEqual(stop_calls, 1)
            # Повторный вызов идемпотентен
            self.assertEqual(mgr.stop_all_active_processes(), 0)

    def test_desktop_main_finally_stops_active_processes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            stop_mock = mock.MagicMock(return_value=1)
            bot_mock = mock.MagicMock()
            bot_mock.poll.return_value = None

            fake_app = types.SimpleNamespace(
                state=types.SimpleNamespace(
                    jobs=types.SimpleNamespace(stop_all_active_processes=stop_mock),
                    bot_proc=bot_mock,
                )
            )
            fake_server = mock.MagicMock()
            fake_server.run.side_effect = lambda: None
            fake_window = SimpleNamespace(events=SimpleNamespace(loaded=[]))

            fake_webview = types.ModuleType("webview")
            fake_webview.create_window = mock.MagicMock(return_value=fake_window)
            fake_webview.start = mock.MagicMock(side_effect=RuntimeError("window closed"))

            fake_uvicorn = types.ModuleType("uvicorn")
            fake_uvicorn.Config = mock.MagicMock(return_value=object())
            fake_uvicorn.Server = mock.MagicMock(return_value=fake_server)

            fake_app_mod = types.ModuleType("studio.server.app")
            fake_app_mod.create_app = mock.MagicMock(return_value=fake_app)

            with (
                mock.patch("sys.argv", ["boCut Studio"]),
                mock.patch.object(desktop.runtime, "user_data_dir", return_value=data_dir),
                mock.patch.object(desktop.runtime, "logs_dir", return_value=data_dir / "logs"),
                mock.patch.object(desktop.runtime, "env_path", return_value=data_dir / ".env"),
                mock.patch.object(desktop.runtime, "icon_path", return_value=data_dir / "missing.ico"),
                mock.patch.object(desktop, "_setup_logging", return_value=data_dir / "logs" / "studio.log"),
                mock.patch.object(desktop, "_has_webview2_runtime", return_value=True),
                mock.patch.object(desktop, "_configure_webview2_env"),
                mock.patch.object(desktop, "_wait_health", return_value=True),
                mock.patch.object(desktop, "_write_crash_log", return_value=data_dir / "crash.log"),
                mock.patch.object(desktop, "_show_fatal"),
                mock.patch.dict("sys.modules", {"webview": fake_webview, "uvicorn": fake_uvicorn, "studio.server.app": fake_app_mod}),
                self.assertRaises(SystemExit),
            ):
                desktop.main()

            self.assertTrue(fake_server.should_exit)
            stop_mock.assert_called_once()
            bot_mock.terminate.assert_called_once()


class TestPr1ModelsDelete(unittest.TestCase):
    def test_delete_whisper_small_does_not_touch_turbo_or_bundled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "hf_cache"
            base_dir = root / "models_base"
            bundle_dir = root / "bundle" / "models"
            cache_dir.mkdir(parents=True, exist_ok=True)
            base_dir.mkdir(parents=True, exist_ok=True)
            bundle_dir.mkdir(parents=True, exist_ok=True)

            small_dir = cache_dir / "models--Systran--faster-whisper-small" / "snapshots" / "rev1"
            turbo_dir = cache_dir / "models--deepdml--faster-whisper-large-v3-turbo-ct2" / "snapshots" / "rev2"
            e5_dir = base_dir / "e5_small_onnx"
            small_dir.mkdir(parents=True, exist_ok=True)
            turbo_dir.mkdir(parents=True, exist_ok=True)
            e5_dir.mkdir(parents=True, exist_ok=True)
            (small_dir / "model.bin").write_bytes(b"small")
            (turbo_dir / "model.bin").write_bytes(b"turbo")
            (e5_dir / "model_quantized.onnx").write_bytes(b"e5")

            with mock.patch.object(models_manager.paths, "MODELS_CACHE_DIR", cache_dir), \
                 mock.patch("core.models_manager.models_base_dir", return_value=base_dir), \
                 mock.patch("core.models_manager.bundled_models_dir", return_value=bundle_dir):
                # Удаление whisper_small удаляет small, но НЕ трогает turbo
                self.assertTrue(models_manager.delete_model("whisper_small"))
                self.assertFalse((cache_dir / "models--Systran--faster-whisper-small").exists())
                self.assertTrue((turbo_dir / "model.bin").is_file())

                # Удаление whisper_large_v3_turbo удаляет turbo
                self.assertTrue(models_manager.delete_model("whisper_large_v3_turbo"))
                self.assertFalse((cache_dir / "models--deepdml--faster-whisper-large-v3-turbo-ct2").exists())

                # Удаление e5_small_onnx
                self.assertTrue(models_manager.delete_model("e5_small_onnx"))
                self.assertFalse(e5_dir.exists())

                # Неизвестный ключ вызывает KeyError
                with self.assertRaises(KeyError):
                    models_manager.delete_model("unknown_model_key")

                # Встроенная модель из bundle_dir не удаляется
                bundled_small = bundle_dir / "whisper_small"
                bundled_small.mkdir(parents=True, exist_ok=True)
                (bundled_small / "model.bin").write_bytes(b"bundled")
                self.assertFalse(models_manager.delete_model("whisper_small"))
                self.assertTrue((bundled_small / "model.bin").is_file())


if __name__ == "__main__":
    unittest.main()
