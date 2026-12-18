"""Регрессии: OOM на длинных VOD и pre-flight проверка CUDA-библиотек.

Сценарий из аудита:
  1. 4-часовой Twitch VOD (233 548 117 сэмплов @ 16 кГц = ~891 МиБ float32).
  2. RuntimeError: Library cublas64_12.dll is not found — на первом transcribe().
  3. Авто-фолбэк на CPU падал с _ArrayMemoryError при выделении 891 МиБ.

Проверяем: длинное аудио режется на чанки по 15 мин с перекрытием 2 с,
тайминги слов сдвигаются в абсолютную шкалу, дубли в зоне перекрытия
отбрасываются, а недостающая CUDA-библиотека обнаруживается ДО декодирования.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_v127_long_audio -v
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import transcriber  # noqa: E402


class _FakeModel:
    """Модель, отдающая одинаковые слова в локальной шкале каждого чанка."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, media, **kwargs):
        self.calls.append(kwargs)
        local = [0.5, 5.0]
        seg = SimpleNamespace(
            end=10.0,
            words=[SimpleNamespace(word=f"w{i}", start=t, end=t + 0.4) for i, t in enumerate(local)],
        )
        return [seg], SimpleNamespace(duration=10.0, language="ru", language_probability=0.97)


class TestCudaPreflight(unittest.TestCase):
    def setUp(self) -> None:
        # Автодокачка CUDA ходит в сеть — в тестах выключаем её принудительно.
        self._old_auto = os.environ.get("BOCUT_AUTO_CUDA")
        os.environ["BOCUT_AUTO_CUDA"] = "0"
        transcriber._CUDA_AUTO_INSTALL_TRIED = False

    def tearDown(self) -> None:
        if self._old_auto is None:
            os.environ.pop("BOCUT_AUTO_CUDA", None)
        else:
            os.environ["BOCUT_AUTO_CUDA"] = self._old_auto
        transcriber._CUDA_AUTO_INSTALL_TRIED = False

    def test_missing_cublas_falls_back_to_cpu_before_any_decode(self):
        calls: list[tuple[str, str]] = []

        def fake_ctor(model_size, **kwargs):
            calls.append((kwargs.get("device"), kwargs.get("compute_type")))
            return _FakeModel()

        logs: list[str] = []
        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value="cublas64_12.dll"),
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch("core.models_manager.resolve_bundled_whisper_dir", return_value="offline-fixture"),
            mock.patch("faster_whisper.WhisperModel", side_effect=fake_ctor),
        ):
            words = transcriber.transcribe_words(
                "audio.wav",
                model_size="small",
                device="cuda",
                compute_type="int8_float16",
                duration=30.0,
                log=logs.append,
            )
        self.assertEqual(calls, [("cpu", "int8")], "CUDA-модель даже не должна создаваться")
        self.assertEqual(len(words), 2)
        self.assertTrue(any("cublas64_12.dll" in m for m in logs), logs)

    def test_cuda_available_keeps_cuda_device(self):
        calls: list[str] = []

        def fake_ctor(model_size, **kwargs):
            calls.append(kwargs.get("device"))
            return _FakeModel()

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch("core.models_manager.resolve_bundled_whisper_dir", return_value="offline-fixture"),
            mock.patch("faster_whisper.WhisperModel", side_effect=fake_ctor),
        ):
            transcriber.transcribe_words("audio.wav", model_size="small", device="cuda", duration=30.0)
        self.assertEqual(calls, ["cuda"])


class TestCudaDllDirectoryRegistration(unittest.TestCase):
    """DLL из pip-пакетов nvidia-* лежат вне PATH: их каталоги надо регистрировать."""

    def test_cublas_in_nvidia_bin_is_found_after_add_dll_directory(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            nvidia_bin = Path(td) / "nvidia" / "cublas" / "bin"
            nvidia_bin.mkdir(parents=True)
            (nvidia_bin / "cublas64_12.dll").write_bytes(b"MZ")

            registered: list[str] = []

            class _Handle:
                def close(self) -> None:
                    pass

            def fake_add_dll_directory(path):
                registered.append(str(Path(path)))
                return _Handle()

            def fake_windll(name):
                # «Загружается» только если каталог уже в DLL search path.
                if str(nvidia_bin) in registered:
                    return object()
                raise OSError(f"{name} is not found")

            with (
                mock.patch.object(transcriber, "_cuda_lib_dirs", return_value=[nvidia_bin]),
                mock.patch.object(transcriber, "_DLL_DIRS_READY", False),
                mock.patch.object(transcriber, "_DLL_DIR_HANDLES", []),
                mock.patch("os.add_dll_directory", side_effect=fake_add_dll_directory, create=True),
                mock.patch("ctypes.WinDLL", side_effect=fake_windll),
            ):
                self.assertIsNone(transcriber._cuda_runtime_problem(), "DLL должна найтись в nvidia/cublas/bin")
                self.assertEqual(registered, [str(nvidia_bin)])
                # Второй вызов не регистрирует каталог повторно (один раз за процесс).
                self.assertIsNone(transcriber._cuda_runtime_problem())
                self.assertEqual(len(registered), 1)


class TestLongAudioChunking(unittest.TestCase):
    def _run(self, duration: float, language: str | None = None):
        model = _FakeModel()
        chunks: list[tuple[float, float]] = []

        def fake_read(ffmpeg_bin, src, start, dur):
            chunks.append((start, dur))
            return [0.0] * 16000  # содержимое не важно: модель замокана

        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_ffmpeg_bin", return_value="ffmpeg"),
            mock.patch.object(
                transcriber, "_extract_whisper_wav", side_effect=AssertionError("полный WAV не нужен")
            ),
            mock.patch.object(transcriber, "_read_chunk_audio", side_effect=fake_read),
            mock.patch.object(transcriber, "_load_whisper_model", return_value=model),
        ):
            words = transcriber.transcribe_words(
                "vod.mp4",
                model_size="small",
                language=language,
                duration=duration,
                device="cpu",
            )
        return words, model, chunks

    def test_long_vod_is_chunked_and_words_are_shifted(self):
        # 40 минут: чанки [0..900], [898..1798], [1796..2400].
        words, model, chunks = self._run(2400.0)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0], (0.0, 900.0))
        self.assertAlmostEqual(chunks[1][0], 898.0, places=3)
        self.assertAlmostEqual(chunks[2][0], 1796.0, places=3)

        # Первый чанк отдаёт оба слова, дальше слово у самого стыка отбрасывается
        # как дубль из перекрытия, остаётся только слово за границей.
        starts = [round(w.start, 3) for w in words]
        self.assertEqual(starts, [0.5, 5.0, 903.0, 1801.0])

    def test_language_is_detected_once_and_reused(self):
        words, model, chunks = self._run(2400.0, language=None)
        self.assertEqual(len(model.calls), 3)
        self.assertIsNone(model.calls[0]["language"], "первый чанк должен детектировать язык")
        self.assertEqual(model.calls[1]["language"], "ru")
        self.assertEqual(model.calls[2]["language"], "ru")
        self.assertEqual(len(words), 4)

    def test_explicit_language_is_passed_to_every_chunk(self):
        _words, model, _chunks = self._run(2400.0, language="en")
        self.assertEqual([c["language"] for c in model.calls], ["en", "en", "en"])

    def test_short_audio_keeps_single_pass(self):
        model = _FakeModel()
        chunks: list[tuple] = []
        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_read_chunk_audio", side_effect=lambda *a: chunks.append(a)),
            mock.patch.object(transcriber, "_extract_whisper_wav", return_value=None),
            mock.patch.object(transcriber, "_load_whisper_model", return_value=model),
        ):
            words = transcriber.transcribe_words(
                "clip.mp4", model_size="small", duration=900.0, device="cpu",
            )
        self.assertEqual(chunks, [], "короткий файл не должен резаться на чанки")
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([round(w.start, 3) for w in words], [0.5, 5.0])

    def test_cancellation_between_chunks(self):
        class Cancel:
            def __init__(self):
                self.checks = 0

            def is_set(self):
                self.checks += 1
                return self.checks > 1

        cancel = Cancel()
        with (
            mock.patch.dict(transcriber._MODELS, {}, clear=True),
            mock.patch.object(transcriber, "_cuda_runtime_problem", return_value=None),
            mock.patch.object(transcriber, "_ffmpeg_bin", return_value="ffmpeg"),
            mock.patch.object(transcriber, "_read_chunk_audio", return_value=[0.0] * 1600),
            mock.patch.object(transcriber, "_load_whisper_model", return_value=_FakeModel()),
        ):
            with self.assertRaises(transcriber.CancelledError):
                transcriber.transcribe_words(
                    "vod.mp4", model_size="small", duration=4000.0, device="cpu",
                    cancel_event=cancel,
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
