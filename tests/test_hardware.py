"""Юнит-тесты автоопределения железа, профилей нагрузки и fallback энкодеров FFmpeg.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_hardware -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hardware, processor, splitter, transcriber  # noqa: E402


def _make_hw(
    *,
    cores: int = 12,
    ram_total: float = 32.0,
    ram_avail: float = 20.0,
    gpu_name: str = "",
    vram_total: float = 0.0,
    vram_free: float = 0.0,
    whisper_cuda_ok: bool = False,
    encoders: list[str] | None = None,
) -> hardware.HardwareProfile:
    return hardware.HardwareProfile(
        cpu_name="Test CPU",
        cpu_physical_cores=max(1, cores // 2),
        cpu_logical_cores=cores,
        ram_total_gb=ram_total,
        ram_available_gb=ram_avail,
        gpu_name=gpu_name,
        gpu_vram_total_gb=vram_total,
        gpu_vram_free_gb=vram_free,
        whisper_cuda_ok=whisper_cuda_ok,
        encoders=encoders or ["libx264"],
        ffmpeg_path="ffmpeg.exe",
        ffmpeg_version="ffmpeg version 7.0",
    )


class TestExecutionPlans(unittest.TestCase):
    def test_auto_profiles_for_4_hardware_tiers(self):
        # 1. Мощная NVIDIA (>= 6 ГБ VRAM, CUDA Whisper доступен)
        rich_nv = _make_hw(
            cores=16,
            ram_total=32.0,
            ram_avail=24.0,
            gpu_name="NVIDIA GeForce RTX 4070",
            vram_total=12.0,
            vram_free=10.5,
            whisper_cuda_ok=True,
            encoders=["h264_nvenc", "libx264"],
        )
        p1 = hardware.resolve_execution_plan(rich_nv, "auto")
        self.assertEqual(p1.encoder, "h264_nvenc")
        self.assertEqual(p1.whisper_device, "cuda")
        self.assertEqual(p1.whisper_compute, "int8_float16")
        self.assertEqual(p1.ram_warning, "")
        self.assertFalse(p1.below_normal)

        # 2. 4 ГБ NVIDIA — Whisper уводится в CPU+RAM, видео остаётся на NVENC
        nv_4gb = _make_hw(
            cores=12,
            ram_total=16.0,
            ram_avail=10.0,
            gpu_name="NVIDIA GeForce GTX 1650",
            vram_total=4.0,
            vram_free=3.4,
            whisper_cuda_ok=True,
            encoders=["h264_nvenc", "libx264"],
        )
        p2 = hardware.resolve_execution_plan(nv_4gb, "auto")
        self.assertEqual(p2.encoder, "h264_nvenc")
        self.assertEqual(p2.whisper_device, "cpu")
        self.assertEqual(p2.whisper_compute, "int8")
        self.assertEqual(p2.whisper_threads, 7)

        # 3. Ноутбук только с Intel QSV и 8 ГБ RAM
        qsv_laptop = _make_hw(
            cores=8,
            ram_total=8.0,
            ram_avail=3.5,
            encoders=["h264_qsv", "libx264"],
        )
        p3 = hardware.resolve_execution_plan(qsv_laptop, "auto")
        self.assertEqual(p3.encoder, "h264_qsv")
        self.assertEqual(p3.whisper_device, "cpu")
        self.assertEqual(p3.whisper_compute, "int8")
        self.assertTrue(p3.ram_warning)
        self.assertIn(p3.recommended_whisper_model, ("small", "base"))

        # 4. Слабый CPU-only ПК (6 ГБ RAM, нет аппаратных энкодеров)
        cpu_only = _make_hw(
            cores=4,
            ram_total=6.0,
            ram_avail=2.5,
            encoders=["libx264"],
        )
        p4 = hardware.resolve_execution_plan(cpu_only, "auto")
        self.assertEqual(p4.encoder, "libx264")
        self.assertEqual(p4.ffmpeg_preset, "veryfast")
        self.assertEqual(p4.whisper_device, "cpu")
        self.assertTrue(p4.below_normal)
        self.assertEqual(p4.workers, 1)
        self.assertEqual(p4.recommended_whisper_model, "base")
        self.assertTrue(p4.ram_warning)

    def test_balanced_quiet_max_modes(self):
        hw = _make_hw(
            cores=16,
            ram_total=32.0,
            ram_avail=24.0,
            gpu_name="RTX 3080",
            vram_total=10.0,
            vram_free=9.0,
            whisper_cuda_ok=True,
            encoders=["h264_nvenc", "h264_qsv", "libx264"],
        )
        bal = hardware.resolve_execution_plan(hw, "balanced")
        self.assertEqual(bal.whisper_device, "cpu")
        self.assertEqual(bal.whisper_compute, "int8")
        self.assertEqual(bal.whisper_threads, 8)
        self.assertEqual(bal.encoder, "h264_nvenc")
        self.assertTrue(bal.below_normal)

        with mock.patch.object(hardware, "_cpu_is_busy", return_value=False):
            quiet = hardware.resolve_execution_plan(hw, "quiet")
        self.assertTrue(quiet.below_normal)
        self.assertEqual(quiet.workers, 1)
        self.assertEqual(quiet.ffmpeg_threads, 8)
        self.assertEqual(quiet.ffmpeg_preset, "p2")

        maxp = hardware.resolve_execution_plan(hw, "max")
        self.assertFalse(maxp.below_normal)
        self.assertEqual(maxp.workers, 2)
        self.assertEqual(maxp.ffmpeg_threads, 0)
        self.assertEqual(maxp.whisper_device, "cuda")


class TestFfmpegCommandsAndFallback(unittest.TestCase):
    def test_build_command_all_4_encoders_and_threads(self):
        seg = splitter.Segment(0.0, 12.0)

        nv = processor.build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center", "h264_nvenc", ffmpeg_threads=4, ffmpeg_preset="p2")
        self.assertEqual(nv[nv.index("-c:v") + 1], "h264_nvenc")
        self.assertEqual(nv[nv.index("-preset") + 1], "p2")
        self.assertEqual(nv[nv.index("-threads") + 1], "4")

        qsv = processor.build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center", "h264_qsv", ffmpeg_threads=6)
        self.assertEqual(qsv[qsv.index("-c:v") + 1], "h264_qsv")
        self.assertIn("-global_quality", qsv)
        self.assertEqual(qsv[qsv.index("-threads") + 1], "6")

        amf = processor.build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center", "h264_amf")
        self.assertEqual(amf[amf.index("-c:v") + 1], "h264_amf")
        self.assertIn("-quality", amf)
        self.assertNotIn("-threads", amf)

        cpu = processor.build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center", "libx264", ffmpeg_threads=3)
        self.assertEqual(cpu[cpu.index("-c:v") + 1], "libx264")
        self.assertIn("-crf", cpu)
        self.assertEqual(cpu[cpu.index("-preset") + 1], "veryfast")
        self.assertEqual(cpu[cpu.index("-threads") + 1], "3")

    def test_render_clips_fallbacks_from_failed_hw_encoder_to_libx264(self):
        for hw_enc in ("h264_nvenc", "h264_qsv"):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                in_vid = tmp_path / "src.mp4"
                in_vid.write_bytes(b"0" * 100)
                seen_encoders: list[str] = []
                logs: list[str] = []

                class FakeRenderer:
                    def render_clip(self, cmd, duration, progress=None, cancel_event=None, below_normal=False):
                        enc = cmd[cmd.index("-c:v") + 1]
                        seen_encoders.append(enc)
                        if enc != "libx264":
                            raise RuntimeError(f"{enc} init failed")
                        out_file = Path(cmd[-1])
                        out_file.write_bytes(b"x" * 20000)

                with mock.patch.object(processor, "measure_loudness", return_value=None):
                    out = processor.render_clips(
                        "ffmpeg",
                        in_vid,
                        [splitter.Segment(0.0, 5.0)],
                        tmp_path / "out",
                        "center",
                        hw_enc,
                        renderer=FakeRenderer(),
                        log=logs.append,
                        ffmpeg_threads=4,
                        below_normal=True,
                    )
                self.assertEqual(len(out), 1)
                self.assertTrue(out[0].is_file())
                self.assertEqual(seen_encoders, [hw_enc, "libx264"])
                self.assertTrue(any("libx264" in m for m in logs))

    def test_hardware_probe_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch.object(hardware.paths, "STORAGE_ROOT", tmp_path),
                mock.patch.object(hardware, "_ffmpeg_version_line", return_value="ffmpeg 7.1"),
                mock.patch.object(hardware, "_probe_single_encoder", side_effect=lambda _ff, enc: enc in ("h264_qsv", "libx264")) as m_probe,
            ):
                encoders1, _ = hardware._probe_encoders_cached("C:/ffmpeg.exe", force_refresh=True)
                self.assertEqual(encoders1, ["h264_qsv", "libx264"])
                self.assertEqual(m_probe.call_count, 4)

                # Повторный вызов должен прочитать кэш без запуска ffmpeg dry-run
                encoders2, _ = hardware._probe_encoders_cached("C:/ffmpeg.exe", force_refresh=False)
                self.assertEqual(encoders2, ["h264_qsv", "libx264"])
                self.assertEqual(m_probe.call_count, 4)

                cache_file = tmp_path / "hardware_probe.json"
                self.assertTrue(cache_file.is_file())
                self.assertEqual(json.loads(cache_file.read_text(encoding="utf-8"))["encoders"], ["h264_qsv", "libx264"])

    def test_transcriber_cuda_fallback_to_cpu_and_cleanup(self):
        fake_cpu_model = mock.MagicMock()
        fake_cpu_model.transcribe.return_value = (
            [SimpleNamespace(end=5.0, words=[SimpleNamespace(start=0.5, end=1.0, word="Тест")])],
            SimpleNamespace(duration=5.0, language="ru", language_probability=0.98),
        )
        calls: list[tuple[str, str]] = []

        def fake_ctor(model_size, **kwargs):
            calls.append((kwargs.get("device"), kwargs.get("compute_type")))
            if kwargs.get("device") == "cuda":
                raise RuntimeError("CUDA out of memory")
            return fake_cpu_model

        logs: list[str] = []
        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            # Pre-flight отключаем: тест проверяет именно fallback по ошибке
            # конструирования CUDA-модели, а не отсутствие cublas64_12.dll.
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch("core.models_manager.resolve_bundled_whisper_dir", return_value="offline-fixture"),
            mock.patch("faster_whisper.WhisperModel", side_effect=fake_ctor),
        ):
            words = transcriber.transcribe_words(
                "audio.wav",
                model_size="small",
                device="cuda",
                compute_type="int8_float16",
                cpu_threads=4,
                log=logs.append,
            )
            self.assertEqual(len(transcriber._MODELS), 0)

        self.assertEqual([w.text for w in words], ["Тест"])
        self.assertEqual(calls, [("cuda", "int8_float16"), ("cpu", "int8")])
        self.assertTrue(any("CPU" in m for m in logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
