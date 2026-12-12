"""Офлайн-тесты E5-поиска моментов: батчи, отмена, таймаут и фолбэк."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from core import e5_worker, local_analyze, pipeline, smart_cutter
from core.e5_embedder import E5Embedder
from core.runtime import CancelledError
from core.transcriber import Word
from studio import desktop as studio_desktop


def _long_words(total: int = 20_000, duration: float = 3 * 3600.0) -> list[Word]:
    step = duration / total
    words: list[Word] = []
    t = 0.0
    for i in range(total):
        text = f"слово{i}" + ("." if (i + 1) % 12 == 0 else "")
        words.append(Word(text=text, start=t, end=t + step * 0.8))
        t += step
    return words


class _StubEmbedder:
    """Быстрый детерминированный стаб вместо ONNX-сессии."""

    def __init__(self) -> None:
        self.batch_sizes: list[int] = []
        self.texts = 0
        self.calls = 0

    def encode(
        self,
        texts,
        *,
        prefix: str = "passage: ",
        batch_size: int = 32,
        cancel_event=None,
        on_batch=None,
    ) -> np.ndarray:
        del prefix
        self.calls += 1
        self.texts += len(texts)
        total_batches = max(1, (len(texts) + batch_size - 1) // batch_size)
        for idx in range(total_batches):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Умный поиск отменён пользователем")
            self.batch_sizes.append(min(batch_size, len(texts) - idx * batch_size))
            if on_batch is not None:
                on_batch(idx + 1, total_batches)
        rng = np.random.default_rng(42)
        return rng.random((len(texts), 384), dtype=np.float32)

    def close(self) -> None:
        return None


class TestLongTranscript(unittest.TestCase):
    def test_three_hour_transcript_is_batched_and_bounded(self) -> None:
        words = _long_words()
        stub = _StubEmbedder()
        progress: list[float] = []
        logs: list[str] = []

        started = time.monotonic()
        clips = smart_cutter.find_smart_clips(
            words,
            3 * 3600.0,
            count=5,
            embedder=stub,
            log=logs.append,
            progress=progress.append,
        )
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 10.0, "E5-этап на 3-часовом видео не должен зависать")
        self.assertTrue(clips)
        self.assertLessEqual(max(stub.batch_sizes), 32)
        self.assertGreater(len(progress), 5)
        self.assertEqual(progress[-1], 1.0)

        utt_count = len(smart_cutter.build_utterances(words))
        # реплики + два набора кандидатов (не больше лимита) + якоря и хуки
        self.assertLessEqual(stub.texts, utt_count + 2 * smart_cutter.MAX_E5_CANDIDATES + 250)
        self.assertTrue(any("ограничение" in line for line in logs))
        self.assertTrue(any("Анализ моментов E5" in line for line in logs))


class TestCancellation(unittest.TestCase):
    def test_cancel_event_stops_real_embedder_before_batch(self) -> None:
        class _NoTokenizer:
            def encode_batch(self, _batch):
                raise AssertionError("токенизатор не должен вызываться после отмены")

        class _NoSession:
            def run(self, *_args, **_kwargs):
                raise AssertionError("ONNX не должен запускаться после отмены")

        embedder = object.__new__(E5Embedder)
        embedder._tokenizer = _NoTokenizer()
        embedder._session = _NoSession()
        embedder._input_names = {"input_ids", "attention_mask"}

        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            embedder.encode(["текст"], cancel_event=event)

    def test_cancel_event_propagates_from_smart_search(self) -> None:
        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            smart_cutter.find_smart_clips(
                _long_words(200, 300.0),
                300.0,
                count=3,
                embedder=_StubEmbedder(),
                cancel_event=event,
            )


class TestTimeoutsAndFallbacks(unittest.TestCase):
    def test_e5_timeout_raises_instead_of_hanging(self) -> None:
        # monotonic двигаем вручную, чтобы тест не зависел от разрешения часов Windows
        clock = iter([0.0] + [1000.0] * 200)
        with mock.patch(
            "core.smart_cutter.time.monotonic", side_effect=lambda: next(clock)
        ):
            with self.assertRaises(smart_cutter.E5TimeoutError):
                smart_cutter.find_smart_clips(
                    _long_words(200, 300.0),
                    300.0,
                    count=3,
                    embedder=_StubEmbedder(),
                    e5_timeout=0.0,
                )

    def test_missing_model_does_not_download(self) -> None:
        with (
            mock.patch("core.models_manager.is_e5_installed", return_value=False),
            mock.patch(
                "core.models_manager.ensure_e5_model",
                side_effect=AssertionError("скрытое скачивание запрещено"),
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                smart_cutter.find_smart_clips(_long_words(100, 120.0), 120.0, count=2)
        self.assertIn("не установлена", str(ctx.exception))

    def _fallback(self, exc: Exception) -> tuple[list, bool, list[str]]:
        logs: list[str] = []
        progress: list[tuple[str, float | None]] = []
        cfg = SimpleNamespace(
            search_engine="smart",
            ai_count=5,
            clip_len=45.0,
            source_mode="video",
            smart_fill_mode="strict",
        )
        fast = [
            local_analyze.Candidate(
                start=10.0,
                end=40.0,
                score=50.0,
                parts={"engine": "fast"},
                title="Момент",
                text="текст",
                hook_text="хук",
            )
        ]
        with (
            mock.patch("core.smart_cutter.find_smart_clips", side_effect=exc),
            mock.patch("core.local_analyze.find_local", return_value=fast) as fast_mock,
        ):
            candidates, used_smart = pipeline._find_moment_candidates(
                _long_words(100, 120.0),
                120.0,
                cfg,
                Path("video.mp4"),
                on_progress=lambda stage, frac: progress.append((stage, frac)),
                log=logs.append,
            )
        self.assertFalse(used_smart)
        self.assertEqual(candidates, fast)
        self.assertTrue(fast_mock.called)
        self.assertTrue(any("переключаюсь на быстрый поиск" in line for line in logs))
        return candidates, used_smart, logs

    def test_oom_falls_back_to_fast_search(self) -> None:
        self._fallback(MemoryError("out of memory"))

    def test_timeout_falls_back_to_fast_search(self) -> None:
        self._fallback(smart_cutter.E5TimeoutError("E5 не уложился в 180 с"))

    def test_cancel_is_not_swallowed_by_fallback(self) -> None:
        logs: list[str] = []
        cfg = SimpleNamespace(
            search_engine="smart",
            ai_count=5,
            clip_len=45.0,
            source_mode="video",
            smart_fill_mode="strict",
        )
        with (
            mock.patch("core.smart_cutter.find_smart_clips", side_effect=CancelledError("stop")),
            mock.patch("core.local_analyze.find_local") as fast_mock,
        ):
            with self.assertRaises(CancelledError):
                pipeline._find_moment_candidates(
                    _long_words(100, 120.0),
                    120.0,
                    cfg,
                    Path("video.mp4"),
                    on_progress=lambda *_a: None,
                    log=logs.append,
                )
        self.assertFalse(fast_mock.called)


class _FakeProc:
    def __init__(self, stdout_lines: list[str]) -> None:
        self.stdin_writes: list[str] = []
        self.stdin = SimpleNamespace(write=self.stdin_writes.append, flush=lambda: None)
        self.stdout = iter(stdout_lines)
        self.stderr = iter([])
        self.terminated = False
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        del timeout
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


class TestWorkerIsolation(unittest.TestCase):
    def test_frozen_entry_uses_cli_flag(self) -> None:
        with mock.patch.object(e5_worker, "is_frozen", return_value=True):
            self.assertEqual(
                e5_worker._worker_cmd(),
                [sys.executable, e5_worker.WORKER_FLAG],
            )
        with mock.patch.object(e5_worker, "is_frozen", return_value=False):
            self.assertIn("-m", e5_worker._worker_cmd())
            self.assertIn("studio.desktop", e5_worker._worker_cmd())

    def test_desktop_routes_worker_flag_without_gui(self) -> None:
        with (
            mock.patch.object(sys, "argv", ["boCut Studio.exe", "--run-e5-worker"]),
            mock.patch("core.e5_worker.main", return_value=0) as worker_main,
        ):
            with self.assertRaises(SystemExit) as ctx:
                studio_desktop.main()
        self.assertEqual(ctx.exception.code, 0)
        worker_main.assert_called_once()

    def test_start_passes_offline_env_and_ready_log(self) -> None:
        captured: dict = {}
        proc = _FakeProc(['{"event":"ready","load_seconds":0.2}\n'])

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return proc

        logs: list[str] = []
        client = e5_worker.E5WorkerClient(
            Path("model.onnx"), Path("tokenizer.json"), log=logs.append
        )
        with (
            mock.patch.object(e5_worker, "is_frozen", return_value=True),
            mock.patch.object(e5_worker.subprocess, "Popen", side_effect=fake_popen),
            mock.patch("core.runtime.subprocess_hidden_kwargs", return_value={}),
        ):
            client.start()
            client.close()

        env = captured["kwargs"]["env"]
        self.assertEqual(env["TOKENIZERS_PARALLELISM"], "false")
        self.assertEqual(env["OMP_NUM_THREADS"], "4")
        self.assertEqual(env["HF_HUB_OFFLINE"], "1")
        self.assertTrue(any("[51%] E5: токенизатор и ONNX-сессия" in line for line in logs))

    def test_cancel_terminates_worker_immediately(self) -> None:
        event = threading.Event()
        event.set()
        proc = _FakeProc([])
        client = e5_worker.E5WorkerClient(Path("m"), Path("t"), cancel_event=event)
        client._proc = proc
        with self.assertRaises(CancelledError):
            client.encode(["текст"], name="utterances")
        self.assertTrue(proc.terminated)

    def test_onnx_uses_cpu_provider_and_thread_limits(self) -> None:
        seen: dict = {}

        class _Options:
            def __init__(self) -> None:
                self.inter_op_num_threads = 0
                self.intra_op_num_threads = 0
                self.execution_mode = None

        class _Session:
            def __init__(self, _path, sess_options=None, providers=None):
                seen["options"] = sess_options
                seen["providers"] = providers

            def get_inputs(self):
                return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

        class _Tokenizer:
            @classmethod
            def from_file(cls, _path):
                obj = cls()
                obj.enable_truncation = lambda **_kw: None
                obj.enable_padding = lambda **_kw: None
                return obj

        fake_ort = SimpleNamespace(
            SessionOptions=_Options,
            InferenceSession=_Session,
            ExecutionMode=SimpleNamespace(ORT_SEQUENTIAL="sequential"),
        )
        fake_tok = SimpleNamespace(Tokenizer=_Tokenizer)
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(sys.modules, {"onnxruntime": fake_ort, "tokenizers": fake_tok}),
        ):
            embedder = E5Embedder(Path(td) / "m.onnx", Path(td) / "t.json")
        self.assertEqual(seen["providers"], ["CPUExecutionProvider"])
        self.assertEqual(seen["options"].inter_op_num_threads, 1)
        self.assertGreaterEqual(seen["options"].intra_op_num_threads, 1)
        self.assertLessEqual(seen["options"].intra_op_num_threads, 4)
        self.assertEqual(seen["options"].execution_mode, "sequential")
        embedder.close()

    def test_pipeline_logs_50_to_60_boundary(self) -> None:
        cfg = SimpleNamespace(
            search_engine="smart",
            ai_count=1,
            clip_len=45.0,
            source_mode="video",
            smart_fill_mode="strict",
        )
        cand = local_analyze.Candidate(
            start=5.0, end=35.0, score=55.0, parts={}, title="t", text="x", hook_text="h"
        )
        logs: list[str] = []
        progress: list[tuple[str, float | None]] = []
        with mock.patch("core.smart_cutter.find_smart_clips", return_value=[cand]):
            candidates, used_smart = pipeline._find_moment_candidates(
                _long_words(100, 120.0),
                120.0,
                cfg,
                Path("video.mp4"),
                on_progress=lambda stage, frac: progress.append((stage, frac)),
                log=logs.append,
            )
        self.assertTrue(used_smart)
        self.assertEqual(len(candidates), 1)
        self.assertTrue(any("[50%] Whisper завершён" in line for line in logs))
        self.assertTrue(any("[60%] E5 завершён" in line for line in logs))
        self.assertIn(("Моменты найдены (E5)…", 0.6), progress)


if __name__ == "__main__":
    unittest.main()
