"""Офлайн-тесты E5-поиска моментов: батчи, отмена, таймаут и фолбэк."""
from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from core import local_analyze, pipeline, smart_cutter
from core.e5_embedder import E5Embedder
from core.runtime import CancelledError
from core.transcriber import Word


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


if __name__ == "__main__":
    unittest.main()
