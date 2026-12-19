"""An isolated Whisper session for one export, reusable across all selected ranges."""
from __future__ import annotations

import multiprocessing
import os
import threading
from collections.abc import Callable
from functools import cache
from pathlib import Path

from core import paths, processor, runtime, transcriber


@cache
def _plan():
    from core import hardware

    return hardware.resolve_execution_plan(hardware.detect_hardware(), hardware.get_performance_mode())


def recognize(wav: Path, duration: float, cancel_event, progress) -> list[transcriber.Word]:
    plan = _plan()
    return transcriber.transcribe_words(
        wav, os.environ.get("WHISPER_MODEL") or "auto", "ru", duration=duration,
        cancel_event=cancel_event, progress=progress, device=plan.whisper_device,
        compute_type=plan.whisper_compute, cpu_threads=plan.whisper_threads, keep_model=True,
    )


def intervals(words: list[transcriber.Word], duration: float) -> list[tuple[float, float]]:
    matches = [(w.start, w.end) for w in words if w.censored or transcriber.is_profane_ru(w.text)]
    # Only join touching words, never bridge clean speech to satisfy the short-clip cap.
    return processor.normalize_censor_intervals(matches, duration, max_count=max(1, len(matches)))


def _worker(conn, stop, transcribe, model_cache: Path) -> None:
    paths.MODELS_CACHE_DIR = model_cache

    def report(_message, fraction):
        conn.send(("progress", fraction))

    try:
        while not stop.is_set():
            request = conn.recv()
            wav, duration = request
            # Keep even Vulkan's intermediate files inside the job on forced cancellation.
            paths.TEMP_DIR = wav.parent
            words = transcribe(wav, duration, stop, report)
            conn.send(("done", intervals(words, duration)))
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        conn.send(("error", str(exc)[:600] or type(exc).__name__))
    finally:
        conn.close()


class SpeechSession:
    """Cancel even if native inference is blocked before the next Whisper callback."""

    def __init__(self, cancel_event: threading.Event) -> None:
        self.cancel_event = cancel_event
        ctx = multiprocessing.get_context("spawn")
        self.stop = ctx.Event()
        self.conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_worker, args=(child, self.stop, recognize, paths.MODELS_CACHE_DIR), daemon=True)
        try:
            self.proc.start()
        except BaseException:
            self.conn.close()
            raise
        finally:
            child.close()

    def analyze(self, wav: Path, duration: float, progress: Callable[[float], None]) -> list[tuple[float, float]]:
        try:
            self.conn.send((wav, duration))
            while not self.cancel_event.is_set():
                if not self.conn.poll(0.1):
                    if not self.proc.is_alive():
                        raise EOFError
                    continue
                kind, value = self.conn.recv()
                if kind == "done":
                    return value
                if kind == "error":
                    raise RuntimeError(f"Ошибка распознавания речи: {value}")
                progress(value)
        except (EOFError, OSError) as exc:
            raise RuntimeError("Whisper завершился без результата. Проверьте модель и свободную память.") from exc
        raise runtime.CancelledError("Распознавание отменено")

    def close(self) -> None:
        self.stop.set()
        self.conn.close()
        self.proc.join(timeout=0.35 if self.cancel_event.is_set() else 2)
        if self.proc.is_alive():
            runtime.kill_process_tree(self.proc)
            self.proc.join(timeout=1)
        if not self.proc.is_alive():
            self.proc.close()
