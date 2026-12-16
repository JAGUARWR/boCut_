"""Изолированный E5-воркер: ONNX-инференс в отдельном процессе.

Запускается либо через `boCut Studio.exe --run-e5-worker` (PyInstaller),
либо через `python -m studio.desktop --run-e5-worker` в dev-режиме.
Общается с родителем JSON-строками по stdin/stdout, поэтому зависание
ONNX Runtime/CUDA не блокирует UI и позволяет мгновенно убить процесс.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from core.runtime import CancelledError, is_frozen

WORKER_FLAG = "--run-e5-worker"
WORKER_THREADS = 4
_WORKER_ENV = {
    "TOKENIZERS_PARALLELISM": "false",
    "OMP_NUM_THREADS": str(WORKER_THREADS),
    "MKL_NUM_THREADS": str(WORKER_THREADS),
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUNBUFFERED": "1",
}


class E5WorkerError(RuntimeError):
    """Воркер E5 завершился или вернул ошибку."""


class E5TimeoutError(RuntimeError):
    """E5 не уложился в отведённое время."""


def _worker_cmd() -> list[str]:
    """Команда запуска: в frozen-сборке — флаг CLI, в dev — модуль desktop."""
    if is_frozen():
        return [sys.executable, WORKER_FLAG]
    return [sys.executable, "-m", "studio.desktop", WORKER_FLAG]


def _json_lines(mapping: dict[str, Any]) -> str:
    return json.dumps(mapping, ensure_ascii=False)


def main() -> int:
    """Точка входа воркера: читает команды, пишет прогресс и результаты."""
    embedder = None
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except json.JSONDecodeError:
                continue
            action = str(cmd.get("cmd") or "")
            if action == "exit":
                return 0
            if action == "load":
                stages: list[tuple[str, float]] = []
                started = time.monotonic()

                def _stage(name: str, _started=started, _stages=stages) -> None:
                    elapsed = time.monotonic() - _started
                    _stages.append((name, elapsed))
                    print(
                        _json_lines(
                            {"event": "stage", "stage": name, "elapsed": round(elapsed, 3)}
                        ),
                        flush=True,
                    )

                from core.e5_embedder import E5Embedder

                embedder = E5Embedder(
                    onnx_path=Path(str(cmd["onnx_path"])),
                    tokenizer_path=Path(str(cmd["tokenizer_path"])),
                    max_length=int(cmd.get("max_length") or 192),
                    log_fn=lambda _m: None,
                    cancel_event=None,
                    stage_cb=_stage,
                )
                print(
                    _json_lines(
                        {
                            "event": "ready",
                            "load_seconds": round(time.monotonic() - started, 3),
                        }
                    ),
                    flush=True,
                )
                continue
            if action == "encode":
                if embedder is None:
                    print(
                        _json_lines({"event": "error", "message": "E5-воркер не загрузил модель"}),
                        flush=True,
                    )
                    return 1
                name = str(cmd.get("name") or "group")
                texts = [str(t) for t in (cmd.get("texts") or [])]
                total = max(1, (len(texts) + int(cmd.get("batch_size") or 32) - 1) // int(cmd.get("batch_size") or 32))
                if str(cmd.get("kind") or "") == "query":
                    print(
                        _json_lines(
                            {
                                "event": "progress",
                                "stage": "encode_queries",
                                "name": name,
                                "done": 0,
                                "total": total,
                            }
                        ),
                        flush=True,
                    )

                def _on_batch(done: int, batches: int, _name=name) -> None:
                    print(
                        _json_lines(
                            {
                                "event": "progress",
                                "stage": "encode_batch",
                                "name": _name,
                                "done": int(done),
                                "total": int(batches),
                            }
                        ),
                        flush=True,
                    )

                vectors = embedder.encode(
                    texts,
                    prefix=str(cmd.get("prefix") or "passage: "),
                    batch_size=int(cmd.get("batch_size") or 32),
                    on_batch=_on_batch,
                )
                fd, out_path = tempfile.mkstemp(prefix="bocut_e5_", suffix=".npy")
                os.close(fd)
                np.save(out_path, vectors)
                print(
                    _json_lines(
                        {
                            "event": "result",
                            "name": name,
                            "path": out_path,
                            "count": int(vectors.shape[0]) if vectors.ndim else 0,
                        }
                    ),
                    flush=True,
                )
                continue
        return 0
    except Exception as exc:  # noqa: BLE001 - воркер обязан вернуть ошибку родителю
        print(_json_lines({"event": "error", "message": f"{type(exc).__name__}: {exc}"}), flush=True)
        return 1
    finally:
        if embedder is not None:
            try:
                embedder.close()
            except Exception:
                pass


class E5WorkerClient:
    """Родительская сторона: запуск воркера, потоковые стадии и отмена."""

    def __init__(
        self,
        onnx_path: Path | str,
        tokenizer_path: Path | str,
        *,
        batch_size: int = 32,
        max_length: int = 192,
        log=None,
        cancel_event=None,
        deadline: float | None = None,
    ) -> None:
        self.onnx_path = Path(onnx_path)
        self.tokenizer_path = Path(tokenizer_path)
        self.batch_size = int(batch_size)
        self.max_length = int(max_length)
        self.log = log or (lambda _m: None)
        self.cancel_event = cancel_event
        self.deadline = deadline
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=40)
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._started = time.monotonic()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        env = os.environ.copy()
        env.update(_WORKER_ENV)
        cmd = _worker_cmd()
        cwd = None if is_frozen() else str(Path(__file__).resolve().parent.parent)
        from core import runtime

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            cwd=cwd,
            **runtime.subprocess_hidden_kwargs(),
        )
        assert self._proc.stdout is not None and self._proc.stderr is not None
        self._stdout_thread = threading.Thread(
            target=self._read_stdout, args=(self._proc.stdout,), daemon=True, name="e5-worker-out"
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, args=(self._proc.stderr,), daemon=True, name="e5-worker-err"
        )
        self._stdout_thread.start()
        self._stderr_thread.start()
        self._send(
            {
                "cmd": "load",
                "onnx_path": str(self.onnx_path),
                "tokenizer_path": str(self.tokenizer_path),
                "max_length": self.max_length,
                "batch_size": self.batch_size,
            }
        )
        started = time.monotonic()
        while True:
            msg = self._next_message()
            if msg.get("event") == "ready":
                self.log(
                    f"[51%] E5: токенизатор и ONNX-сессия загружены "
                    f"({float(msg.get('load_seconds') or (time.monotonic() - started)):.1f} с)"
                )
                return
            if msg.get("event") == "stage":
                stage = str(msg.get("stage") or "")
                if stage == "load_tokenizer":
                    self.log("[50%] E5: загружаю токенизатор…")
                elif stage == "load_onnx_session":
                    self.log("[50%] E5: создаю ONNX-сессию (CPU)…")

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(_json_lines({"cmd": "exit"}) + "\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self._terminate(proc)
        for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except OSError:
                    pass

    def _terminate(self, proc: subprocess.Popen[str]) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # ------------------------------------------------------------------ io
    def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise E5WorkerError("E5-воркер не запущен")
        try:
            proc.stdin.write(_json_lines(payload) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise E5WorkerError(self._error_text(f"канал воркера закрыт: {exc}")) from exc

    def _read_stdout(self, stream) -> None:
        try:
            for line in stream:
                line = line.strip()
                if line:
                    self._queue.put(line)
        finally:
            self._queue.put(None)

    def _read_stderr(self, stream) -> None:
        try:
            for line in stream:
                text = line.strip()
                if text:
                    self._stderr.append(text)
        except Exception:
            pass

    def _error_text(self, prefix: str) -> str:
        tail = " | ".join(list(self._stderr)[-4:])
        return f"{prefix}: {tail}" if tail else prefix

    def _next_message(self) -> dict[str, Any]:
        while True:
            if self.cancel_event is not None and self.cancel_event.is_set():
                self._abort()
                raise CancelledError("Умный поиск отменён пользователем")
            if self.deadline is not None and time.monotonic() > self.deadline:
                self._abort()
                raise E5TimeoutError("E5-воркер не уложился в отведённое время")
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                proc = self._proc
                if proc is not None and proc.poll() is not None:
                    self._abort()
                    raise E5WorkerError(self._error_text("E5-воркер завершился"))
                continue
            if item is None:
                self._abort()
                raise E5WorkerError(self._error_text("E5-воркер закрыл stdout"))
            try:
                msg = json.loads(item)
            except json.JSONDecodeError:
                continue
            if msg.get("event") == "error":
                self._abort()
                raise E5WorkerError(str(msg.get("message") or "ошибка E5-воркера"))
            return msg

    def _abort(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            self._terminate(proc)

    def encode(
        self,
        texts: list[str],
        *,
        name: str,
        prefix: str = "passage: ",
        batch_size: int | None = None,
        kind: str = "passage",
        on_batch=None,
    ) -> np.ndarray:
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)
        self._send(
            {
                "cmd": "encode",
                "name": name,
                "texts": texts,
                "prefix": prefix,
                "batch_size": int(batch_size or self.batch_size),
                "kind": kind,
            }
        )
        while True:
            msg = self._next_message()
            event = msg.get("event")
            if event == "progress":
                if on_batch is not None and msg.get("stage") == "encode_batch":
                    on_batch(int(msg.get("done") or 0), int(msg.get("total") or 0))
                continue
            if event == "result" and str(msg.get("name") or "") == name:
                path = Path(str(msg.get("path") or ""))
                try:
                    return np.load(path)
                finally:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            raise E5WorkerError(self._error_text("неожиданный ответ E5-воркера"))


if __name__ == "__main__":
    raise SystemExit(main())
