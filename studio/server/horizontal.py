"""Per-Studio horizontal workspace. Media and folders are addressed by opaque IDs."""
from __future__ import annotations

import logging
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from core import horizontal_cutter as cutter
from core import paths
from utils.diagnostics import sanitize_diagnostic_text

log = logging.getLogger("studio.horizontal")


class BusyError(RuntimeError):
    pass


@dataclass
class Job:
    kind: str
    id: str = field(default_factory=lambda: secrets.token_hex(10))
    operation: cutter.Operation = field(default_factory=cutter.Operation)
    status: str = "running"
    stage: str = "Подготовка"
    progress: float = 0
    error: str = ""
    files: list[str] = field(default_factory=list)
    folder: Path | None = None

    def snapshot(self) -> dict:
        return {
            "job_id": self.id, "kind": self.kind, "status": self.status, "stage": self.stage,
            "progress": round(self.progress, 1), "error": self.error, "files": list(self.files),
            "folder": str(self.folder) if self.folder else None,
        }


class HorizontalManager:
    """One active operation. A failed replacement leaves the current source playable."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._active: Job | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._source: cutter.Source | None = None
        self._source_id = ""
        self._workspace: Path | None = None
        self._retired: list[Path] = []

    def busy(self) -> bool:
        with self._lock:
            return self._active is not None

    def _snapshot(self, job: Job | None) -> dict:
        source = self._source
        return {
            "job": job.snapshot() if job else None,
            "source": {
                "id": self._source_id, "name": source.original.name, "duration": source.duration,
                "width": source.width, "height": source.height, "copy_ok": source.copy_ok,
                "url": f"/api/media/horizontal/{self._source_id}",
            } if source else None,
        }

    def status(self, job_id: str | None = None) -> dict:
        with self._lock:
            job = self._jobs[job_id] if job_id is not None else next(reversed(self._jobs.values()), None)
            return self._snapshot(job)

    def media(self, source_id: str) -> Path:
        with self._lock:
            if source_id != self._source_id or not self._source:
                raise KeyError(source_id)
            source = self._source
        source.check_file()
        if not source.playback.is_file():
            raise FileNotFoundError
        return source.playback

    def folder(self, job_id: str) -> Path:
        with self._lock:
            path = self._jobs[job_id].folder
        if not path or not path.is_dir() or path.resolve() != path:
            raise FileNotFoundError
        return path

    def start_source(self, value: str) -> dict:
        checked = cutter.validate_source(value)
        with self._lock:
            return self._start("source", lambda op, work, update: op.prepare(checked, work, update))

    def start_export(self, source_id: str, items: list[dict], *, merge: bool, copy: bool) -> dict:
        with self._lock:
            source = self._source
            if not source or source_id != self._source_id:
                raise KeyError(source_id)
            segments = cutter.validate_segments(items, source.duration)
            if copy and not source.copy_ok:
                raise ValueError("Для этого видео выберите точный режим 16:9.")
            return self._start("export", lambda op, work, update: op.export(
                source, segments, work, merge=merge, copy=copy, update=update,
            ))

    def _start(self, kind: str, action: Callable) -> dict:
        if self._closed or self._active:
            raise BusyError("Дождитесь завершения текущей операции или отмените её.")
        job = Job(kind)
        self._jobs[job.id] = self._active = job
        thread = threading.Thread(target=self._run, args=(job, action), daemon=True, name=f"horizontal-{kind}")
        try:
            thread.start()
        except RuntimeError:
            self._active = None
            self._jobs.pop(job.id)
            raise
        self._thread = thread
        if len(self._jobs) > 40:
            self._jobs.pop(next(iter(self._jobs)))
        return self._snapshot(job)

    def _cleanup(self, directory: Path) -> None:
        # Windows can keep a stream open until the browser has switched src.
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            pass
        except OSError:
            with self._lock:
                self._retired.append(directory)

    def _run(self, job: Job, action: Callable) -> None:
        def update(stage: str, value: float) -> None:
            with self._lock:
                if job.status == "running":
                    job.stage = stage
                    job.progress = min(99, max(job.progress, value))

        work = None
        try:
            root = paths.projects_root_dir().resolve()
            root.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=".horizontal_", dir=root))
            job.operation.check()
            result = action(job.operation, work, update)
            with self._lock:
                # The cancellation check and atomic publication form one critical section.
                job.operation.check()
                if job.kind == "source":
                    self._source = result
                    self._source_id = job.id
                    work, self._workspace = self._workspace, work
                else:
                    folder = root / f"horizontal_{job.id}"
                    (work / "output").rename(folder)
                    job.files = result
                    job.folder = folder
                job.status, job.stage, job.progress = "done", "Готово", 100
                self._active = None
        except Exception as exc:
            with self._lock:
                if job.operation.cancelled.is_set():
                    job.status, job.stage = "cancelled", "Отменено"
                else:
                    job.status, job.stage = "error", "Ошибка"
                    job.error = sanitize_diagnostic_text(str(exc))[:600] or "Не удалось выполнить операцию."
                    log.warning("horizontal %s: %s", job.kind, job.error)
                self._active = None
        finally:
            with self._lock:
                retired, self._retired = self._retired, []
            for directory in retired:
                self._cleanup(directory)
            if work:
                self._cleanup(work)

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs[job_id]
            if job is not self._active:
                return self._snapshot(job)
            job.status, job.stage = "cancelling", "Остановка"
            job.operation.cancelled.set()
        job.operation.cancel()
        return self.status(job_id)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            active, thread = self._active, self._thread
            if active:
                active.operation.cancelled.set()
        if active:
            active.operation.cancel()
        if thread:
            thread.join(timeout=5)
        with self._lock:
            retired, self._retired = self._retired, []
            if self._workspace:
                retired.append(self._workspace)
                self._workspace = self._source = None
        for directory in retired:
            self._cleanup(directory)
