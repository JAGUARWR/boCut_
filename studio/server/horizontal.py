"""Per-Studio horizontal workspace. Media and folders are addressed by opaque IDs."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core import horizontal_cutter as cutter
from core import paths, runtime
from utils.diagnostics import sanitize_diagnostic_text

log = logging.getLogger("studio.horizontal")


class BusyError(RuntimeError):
    pass


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _cache_id_for(cache_key: str) -> str:
    return hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16]


def _atomic_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.tmp")
    try:
        # Downloads and converted previews are immutable, job-owned files.
        # Publish on the same volume without duplicating a multi-hour VOD.
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


class HorizontalCache:
    """Persistent cache of downloaded 16:9 videos, previews and latest segment drafts."""

    INDEX_NAME = "cache_index.json"

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = (Path(directory) if directory is not None else paths.horizontal_cache_dir()).resolve()
        self._index_path = self._directory / self.INDEX_NAME
        self._lock = threading.RLock()
        self._cleaned = False

    @property
    def directory(self) -> Path:
        return self._directory

    def _cleanup_stale_unlocked(self) -> None:
        """Убирает только недокачанные .part/.ytdl/.tmp, не трогая готовые видео."""
        try:
            candidates = list(self._directory.rglob("*"))
        except OSError:
            return
        for candidate in candidates:
            if candidate.is_file() and candidate.suffix.lower() in (".part", ".ytdl", ".tmp"):
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    continue

    def _quarantine_index_unlocked(self) -> None:
        try:
            if not self._index_path.is_file():
                return
            backup = self._index_path.with_name(
                f"{self.INDEX_NAME}.corrupt-{int(time.time())}-{secrets.token_hex(3)}"
            )
            self._index_path.replace(backup)
            log.warning("Повреждённый индекс 16:9-кэша сохранён как %s", backup.name)
        except OSError:
            pass

    def _read_unlocked(self) -> list[dict]:
        self._directory.mkdir(parents=True, exist_ok=True)
        if not self._cleaned:
            self._cleanup_stale_unlocked()
            self._cleaned = True
        if not self._index_path.is_file():
            return []
        try:
            data = json.loads(self._index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._quarantine_index_unlocked()
            return []
        if isinstance(data, dict):
            data = data.get("items") if isinstance(data.get("items"), list) else list(data.values())
        if not isinstance(data, list):
            self._quarantine_index_unlocked()
            return []
        items: list[dict] = []
        for raw in data:
            if isinstance(raw, dict) and str(raw.get("cache_key") or "").strip():
                item = dict(raw)
                item.setdefault("cache_id", _cache_id_for(str(item["cache_key"])))
                item.setdefault("id", item["cache_id"])
                item.setdefault("segments", [])
                item.setdefault("last_used_at", item.get("created_at", ""))
                try:
                    item["cache_key"] = cutter.normalize_source_url(item["cache_key"])
                except ValueError:
                    continue
                # Paths in older indexes are absolute. Rebase when the whole
                # cache has been moved, never serve a file from another root.
                cid = str(item["cache_id"])
                if cid != Path(cid).name or cid in ("", ".", ".."):
                    continue
                for field_name in ("video_path", "preview_path"):
                    name = Path(str(item.get(field_name) or "")).name
                    item[field_name] = str(self._directory / "entries" / cid / name)
                items.append(item)
        return items

    def _write_unlocked(self, items: list[dict]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        tmp = self._index_path.with_name(
            f".{self.INDEX_NAME}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        )
        payload = json.dumps(items, ensure_ascii=False, indent=2)
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self._index_path)
        finally:
            tmp.unlink(missing_ok=True)

    def list_entries(self) -> list[dict]:
        with self._lock:
            items = self._read_unlocked()
        return sorted(items, key=lambda item: str(item.get("last_used_at") or ""), reverse=True)

    def find(self, identifier: str) -> dict | None:
        needle = str(identifier or "").strip()
        if not needle:
            return None
        with self._lock:
            items = self._read_unlocked()
        for item in items:
            if needle in {str(item.get("cache_id") or ""), str(item.get("id") or ""), str(item.get("cache_key") or "")}:
                return item
        try:
            normalized = cutter.normalize_source_url(needle)
        except ValueError:
            normalized = ""
        if normalized:
            for item in items:
                if str(item.get("cache_key") or "") == normalized:
                    return item
        return None

    def original_from_entry(self, entry: dict) -> Path | None:
        video = Path(str(entry.get("video_path") or ""))
        try:
            stamp = cutter.fingerprint(video)
            if not video.is_file() or stamp[2] <= 0 or stamp[2] != int(entry.get("size_bytes", stamp[2])):
                return None
            return video
        except (OSError, ValueError, TypeError):
            return None

    def source_from_entry(self, entry: dict) -> cutter.Source | None:
        video = self.original_from_entry(entry)
        if video is None:
            return None
        preview = Path(str(entry.get("preview_path") or ""))
        try:
            if not preview.is_file() or preview.stat().st_size <= 0 or preview.resolve() != preview:
                return None
            return cutter.Source(
                video, preview,
                float(entry.get("duration") or 0.0),
                int(entry.get("width") or 1920), int(entry.get("height") or 1080),
                bool(entry.get("copy_ok")), cutter.fingerprint(video), bool(entry.get("has_audio", True)),
                bool(entry.get("video_copy_ok", True)),
            )
        except (OSError, ValueError):
            return None

    def touch(self, cache_id: str) -> dict | None:
        with self._lock:
            items = self._read_unlocked()
            found = None
            for item in items:
                if str(item.get("cache_id")) == cache_id:
                    item["last_used_at"] = _now_iso()
                    found = item
                    break
            if found is not None:
                self._write_unlocked(items)
            return dict(found) if found is not None else None

    def save_segments(self, cache_id: str, segments: list[dict]) -> dict | None:
        with self._lock:
            items = self._read_unlocked()
            found = None
            for item in items:
                if str(item.get("cache_id")) == cache_id:
                    item["segments"] = [dict(s) for s in segments]
                    found = item
                    break
            if found is not None:
                self._write_unlocked(items)
            return dict(found) if found is not None else None

    def store_source(
        self,
        cache_key: str,
        source_url: str,
        source: cutter.Source,
        *,
        segments: list[dict] | None = None,
    ) -> tuple[dict, cutter.Source]:
        key = cutter.normalize_source_url(cache_key)
        cache_id = _cache_id_for(key)
        with self._lock:
            items = self._read_unlocked()
            existing = next((item for item in items if item["cache_key"] == key), None)
            if existing:
                cache_id = str(existing["cache_id"])
            entry_dir = self._directory / "entries" / cache_id
            entry_dir.mkdir(parents=True, exist_ok=True)
            suffix = source.original.suffix.lower() or ".mp4"
            video_dest = entry_dir / f"video{suffix}"
            if source.original != video_dest:
                _atomic_copy(source.original, video_dest)
            if source.playback.resolve() != source.original.resolve():
                preview_dest = entry_dir / "preview.mp4"
                _atomic_copy(source.playback, preview_dest)
            else:
                preview_dest = video_dest
                (entry_dir / "preview.mp4").unlink(missing_ok=True)
            now = _now_iso()
            created = str(existing.get("created_at")) if existing and existing.get("created_at") else now
            stored_segments = (
                [dict(s) for s in segments] if segments is not None
                else list((existing or {}).get("segments") or [])
            )
            title = str((existing or {}).get("title") or "").strip()
            if not title or title == "video":
                title = source.original.stem or "Видео"
            entry = {
                "cache_id": cache_id,
                "id": cache_id,
                "cache_key": key,
                "source_url": source_url,
                "title": title,
                "video_path": str(video_dest.resolve()),
                "preview_path": str(preview_dest.resolve()),
                "duration": float(source.duration),
                "has_audio": bool(source.has_audio),
                "video_copy_ok": bool(source.video_copy_ok),
                "copy_ok": bool(source.copy_ok),
                "width": int(source.width),
                "height": int(source.height),
                "size_bytes": int(video_dest.stat().st_size),
                "created_at": created,
                "last_used_at": now,
                "segments": stored_segments,
            }
            items = [item for item in items if str(item.get("cache_id")) != cache_id]
            items.append(entry)
            self._write_unlocked(items)
        cached_source = self.source_from_entry(entry)
        if cached_source is None:
            cached_source = cutter.Source(
                video_dest.resolve(), preview_dest.resolve(), entry["duration"],
                entry["width"], entry["height"], entry["copy_ok"],
                cutter.fingerprint(video_dest.resolve()), entry["has_audio"],
                entry["video_copy_ok"],
            )
        return entry, cached_source

    def remove(self, cache_id: str) -> dict | None:
        with self._lock:
            items = self._read_unlocked()
            found = next((item for item in items if str(item.get("cache_id")) == cache_id), None)
            if found is None:
                return None
            remaining = [item for item in items if str(item.get("cache_id")) != cache_id]
            self._write_unlocked(remaining)
        entry_dir = (self._directory / "entries" / cache_id).resolve()
        cache_root = self._directory.resolve()
        paths_to_remove: list[Path] = []
        for key in ("video_path", "preview_path"):
            candidate = Path(str(found.get(key) or "")).resolve()
            if candidate.is_relative_to(cache_root):
                paths_to_remove.append(candidate)
        if entry_dir.is_relative_to(cache_root) and entry_dir.is_dir():
            shutil.rmtree(entry_dir, ignore_errors=True)
        for candidate in paths_to_remove:
            candidate.unlink(missing_ok=True)
        return found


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
    censor_profanity: bool = False
    censor_mode: str = "beep"

    def snapshot(self) -> dict:
        return {
            "job_id": self.id, "kind": self.kind, "status": self.status, "stage": self.stage,
            "progress": round(self.progress, 1), "error": self.error, "files": list(self.files),
            "folder": str(self.folder) if self.folder else None,
            "censor_profanity": self.censor_profanity, "censor_mode": self.censor_mode,
            "censored_count": self.operation.censored_count if self.status == "done" else 0,
        }


class HorizontalManager:
    """One active operation. A failed replacement leaves the current source playable."""

    def __init__(self, render_dir: Path | None = None, cache_dir: Path | None = None) -> None:
        self._render_dir = render_dir
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._active: Job | None = None
        self._threads: set[threading.Thread] = set()
        self._closed = False
        self._source: cutter.Source | None = None
        self._source_id = ""
        self._source_cache_id = ""
        self._source_from_cache = False
        self._segments: list[dict] = []
        self._workspace: Path | None = None
        self._retired: list[Path] = []
        self._cache_dir = cache_dir
        self._cache = HorizontalCache(cache_dir)

    def _current_cache(self) -> HorizontalCache:
        # Settings may change while this manager (and an open video) survives.
        # Each operation keeps a single cache instance for its entire lifetime.
        with self._lock:
            directory = (self._cache_dir or paths.horizontal_cache_dir()).resolve()
            if directory != self._cache.directory:
                self._cache = HorizontalCache(directory)
            return self._cache

    def _bound_id(self, cache: HorizontalCache) -> str:
        if self._source and self._source.original.is_relative_to(cache.directory):
            return self._source_cache_id
        return ""

    def busy(self) -> bool:
        with self._lock:
            return self._active is not None

    def _snapshot(self, job: Job | None) -> dict:
        source = self._source
        cache_id = self._bound_id(self._current_cache()) if self._source_cache_id else ""
        return {
            "job": job.snapshot() if job else None,
            "source": {
                "id": self._source_id, "name": source.original.name, "duration": source.duration,
                "width": source.width, "height": source.height, "copy_ok": source.copy_ok,
                "url": f"/api/media/horizontal/{self._source_id}",
                "has_audio": source.has_audio, "video_copy_ok": source.video_copy_ok,
                "cached": bool(cache_id and self._source_from_cache), "cache_id": cache_id,
            } if source else None,
            "segments": [dict(item) for item in self._segments],
            "cached": bool(cache_id and self._source_from_cache),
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
        if source.playback.resolve() != source.playback or not source.playback.is_file():
            raise FileNotFoundError
        return source.playback

    def folder(self, job_id: str) -> Path:
        with self._lock:
            path = self._jobs[job_id].folder
        if not path or not path.is_dir() or path.resolve() != path:
            raise FileNotFoundError
        return path

    def _activate_cached(self, cache: HorizontalCache, entry: dict) -> dict:
        source = cache.source_from_entry(entry)
        if source is None:
            original = cache.original_from_entry(entry)
            if original is None:
                raise FileNotFoundError("Файл кэша видео не найден или повреждён.")
            # A missing playback proxy can be rebuilt entirely offline.
            with self._lock:
                return self._start(
                    "source",
                    lambda op, work, update: self._prepare_remote(
                        op, entry["source_url"], work, update, cache, entry["cache_key"], original
                    ),
                )
        cache_id = str(entry.get("cache_id") or "")
        with self._lock:
            if self._closed or self._active:
                raise BusyError("Дождитесь завершения текущей операции или отмените её.")
            old_workspace = self._workspace
            self._workspace = None
            self._source = source
            self._source_id = secrets.token_hex(10)
            self._source_cache_id = cache_id
            self._source_from_cache = True
            self._segments = [dict(item) for item in (entry.get("segments") or [])]
            job = Job("source", status="done", stage="Готово", progress=100)
            self._jobs[job.id] = job
            if len(self._jobs) > 40:
                self._jobs.pop(next(iter(self._jobs)))
        if old_workspace is not None:
            self._cleanup(old_workspace)
        cache.touch(cache_id)
        return self._snapshot(job)

    def _prepare_remote(
        self, op: cutter.Operation, url: str, work: Path, update: cutter.Progress,
        cache: HorizontalCache, cache_key: str, original: Path | None = None,
    ) -> tuple[cutter.Source, str, list[dict]]:
        source = op.prepare(original or url, work, update)
        op.check()
        update("Сохранение видео в кэш", 99)
        entry, cached_source = cache.store_source(cache_key, url, source)
        return cached_source, str(entry["cache_id"]), list(entry.get("segments") or [])

    def start_source(self, value: str, *, force_redownload: bool = False) -> dict:
        checked = cutter.validate_source(value)
        if isinstance(checked, str):
            cache = self._current_cache()
            cache_key = cutter.normalize_source_url(checked)
            if not force_redownload:
                entry = cache.find(cache_key)
                if entry is not None and cache.original_from_entry(entry) is not None:
                    return self._activate_cached(cache, entry)
            with self._lock:
                if self._closed or self._active:
                    raise BusyError("Дождитесь завершения текущей операции или отмените её.")
                return self._start(
                    "source",
                    lambda op, work, update: self._prepare_remote(
                        op, checked, work, update, cache, cache_key
                    ),
                )
        with self._lock:
            if isinstance(checked, Path) and self._workspace and checked.is_relative_to(self._workspace):
                raise ValueError("Скопируйте временный файл за пределы рабочей папки перед выбором.")
            return self._start("source", lambda op, work, update: op.prepare(checked, work, update))

    def list_cache(self) -> list[dict]:
        out: list[dict] = []
        cache = self._current_cache()
        for entry in cache.list_entries():
            item = dict(entry)
            segments = list(item.get("segments") or [])
            item["segments"] = segments
            item["segments_count"] = len(segments)
            item["video_exists"] = cache.original_from_entry(entry) is not None
            out.append(item)
        return out

    def select_cache(self, cache_id: str) -> dict:
        cache = self._current_cache()
        entry = cache.find(cache_id)
        if entry is None:
            raise KeyError(cache_id)
        return self._activate_cached(cache, entry)

    def delete_cache(self, cache_id: str) -> dict:
        cache = self._current_cache()
        entry = cache.find(cache_id)
        if entry is None:
            raise KeyError(cache_id)
        cid = str(entry["cache_id"])
        old_workspace = None
        with self._lock:
            if self._active is not None and self._bound_id(cache) == cid:
                raise BusyError("Видео используется активным экспортом или операцией.")
            if self._bound_id(cache) == cid:
                self._source = None
                self._source_id = ""
                self._source_cache_id = ""
                self._source_from_cache = False
                self._segments = []
                old_workspace, self._workspace = self._workspace, None
        removed = cache.remove(cid)
        if old_workspace is not None:
            self._cleanup(old_workspace)
        if removed is None:
            raise KeyError(cache_id)
        return {"ok": True, "deleted": True, "cache_id": cid, "cache": self.list_cache()}

    def save_cache_draft(self, cache_id: str, items: list[dict]) -> dict:
        cache = self._current_cache()
        entry = cache.find(cache_id)
        if entry is None:
            raise KeyError(cache_id)
        cid = str(entry["cache_id"])
        duration = float(entry.get("duration") or 0.0)
        if items:
            validated = cutter.validate_segments(items, duration)
            stored = [{"start": s.start, "end": s.end, "title": s.title} for s in validated]
        else:
            stored = []
        with self._lock:
            if self._source_cache_id == cid and not self._bound_id(cache):
                raise ValueError("Хранилище изменилось. Откройте запись в выбранной папке.")
        cache.save_segments(cid, stored)
        with self._lock:
            if self._bound_id(cache) == cid:
                self._segments = [dict(item) for item in stored]
        return {"ok": True, "cache_id": cid, "segments": stored}

    def start_export(self, source_id: str, items: list[dict], *, merge: bool, copy: bool,
                     censor_profanity: bool = False, censor_mode: str = "beep",
                     banner: dict | None = None) -> dict:
        banner_spec = cutter.validate_banner_config(banner)
        if banner_spec is not None:
            # FFmpeg overlay/pause filters cannot stream-copy video; force exact render.
            copy = False
        with self._lock:
            source = self._source
            if not source or source_id != self._source_id:
                raise KeyError(source_id)
            segments = cutter.validate_segments(items, source.duration)
            if copy and not (source.copy_ok or (censor_profanity and source.video_copy_ok)):
                raise ValueError("Для этого видео выберите точный режим 16:9.")

            def export(op: cutter.Operation, work: Path, update: cutter.Progress):
                heavy = not copy or (censor_profanity and source.has_audio) or banner_spec is not None
                guard = runtime.render_lock(
                    lock_dir=self._render_dir, cancel_event=op.cancelled,
                    on_wait=lambda: update("Ожидание свободного рендера", 0),
                ) if heavy else nullcontext()
                with guard:
                    return op.export(
                        source, segments, work, merge=merge, copy=copy, update=update,
                        censor_profanity=censor_profanity, censor_mode=censor_mode,
                        banner=banner_spec,
                    )

            cache = self._current_cache()
            cache_id = self._bound_id(cache)
            stored_segments = [
                {"start": segment.start, "end": segment.end, "title": segment.title}
                for segment in segments
            ]
            result = self._start("export", export, censor_profanity=censor_profanity, censor_mode=censor_mode)
            if cache_id:
                self._segments = [dict(item) for item in stored_segments]
                try:
                    cache.save_segments(cache_id, stored_segments)
                except OSError:
                    log.warning("Не удалось сохранить черновик отрезков в кэш %s", cache_id)
            return result

    def _start(self, kind: str, action: Callable, *, censor_profanity: bool = False,
               censor_mode: str = "beep") -> dict:
        if self._closed or self._active:
            raise BusyError("Дождитесь завершения текущей операции или отмените её.")
        job = Job(kind, censor_profanity=censor_profanity, censor_mode=censor_mode)
        # Keep export staging beside its destination for atomic publication.
        root = paths.STORAGE_ROOT / "temp" / "horizontal" if kind == "source" else paths.projects_root_dir()
        thread = threading.Thread(
            target=self._run, args=(job, action, root.resolve()), daemon=True, name=f"horizontal-{kind}",
        )
        self._jobs[job.id] = self._active = job
        try:
            thread.start()
        except RuntimeError:
            self._active = None
            self._jobs.pop(job.id)
            raise
        self._threads.add(thread)
        if len(self._jobs) > 40:
            self._jobs.pop(next(iter(self._jobs)))
        return self._snapshot(job)

    def _cleanup(self, directory: Path) -> None:
        # Windows can keep a stream open until the browser has switched src.
        for delay in (0, 0.15, 0.75):
            if delay:
                time.sleep(delay)
            try:
                shutil.rmtree(directory)
                return
            except FileNotFoundError:
                return
            except OSError:
                continue
        with self._lock:
            self._retired.append(directory)
            if self._closed:
                log.warning("Не удалось удалить занятую временную папку %s", directory.name)

    def _run(self, job: Job, action: Callable, root: Path) -> None:
        def update(stage: str, value: float) -> None:
            with self._lock:
                if job.status == "running":
                    job.stage = stage
                    job.progress = min(99, max(job.progress, value))

        work = None
        try:
            root.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=".horizontal_", dir=root))
            job.operation.check()
            result = action(job.operation, work, update)
            with self._lock:
                # The cancellation check and atomic publication form one critical section.
                job.operation.check()
                if job.kind == "source":
                    cache_id = ""
                    segments: list[dict] = []
                    prepared_source = result
                    if isinstance(result, tuple) and len(result) == 3:
                        prepared_source, cache_id, segments = result
                    self._source = prepared_source
                    self._source_id = job.id
                    self._source_cache_id = str(cache_id or "")
                    self._source_from_cache = False
                    self._segments = [dict(item) for item in segments]
                    if cache_id:
                        if self._workspace is not None:
                            self._retired.append(self._workspace)
                        self._workspace = None
                    else:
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
            with self._lock:
                self._threads.discard(threading.current_thread())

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
            active, threads = self._active, tuple(self._threads)
            if active:
                active.operation.cancelled.set()
        if active:
            active.operation.cancel()
        deadline = time.monotonic() + 6
        for thread in threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        with self._lock:
            retired, self._retired = self._retired, []
            if self._workspace:
                retired.append(self._workspace)
                self._workspace = None
            self._source = None
            self._source_id = ""
            self._source_cache_id = ""
            self._source_from_cache = False
            self._segments = []
        for directory in retired:
            self._cleanup(directory)
