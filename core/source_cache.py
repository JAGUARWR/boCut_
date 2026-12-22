"""Дисковый кэш исходных видео и транскрипций Whisper (<storage_root>/source_cache/)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlunparse

from core import paths, runtime, splitter

DEFAULT_MAX_GB = 20.0
DEFAULT_TTL_DAYS = 7.0

_LOCKS_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.RLock] = {}

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_TW_VOD_RE = re.compile(r"^/videos/(\d+)")
_VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v")


@dataclass
class CacheHit:
    key: str
    video_path: Path
    meta: dict[str, Any]


def source_cache_dir() -> Path:
    """Динамически возвращает <storage_root>/source_cache (учитывает смену STORAGE_ROOT)."""
    return paths.STORAGE_ROOT / "source_cache"


def get_key_lock(key: str) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _KEY_LOCKS[key] = lock
        return lock


def canonical_source_key(url: str) -> str:
    """Строит канонический ключ кэша для YouTube, Twitch VOD и прочих URL."""
    raw = (url or "").strip()
    try:
        _p0 = urlparse(raw)
        _host0 = (_p0.netloc or "").lower()
        if any(tok in _host0 for tok in ("vk.com", "vk.ru", "vkvideo.", "kick.com")):
            from core import downloader as _downloader

            raw = _downloader.normalize_platform_url(raw)
    except Exception:
        raw = (url or "").strip()
    parsed = urlparse(raw)
    host = (parsed.netloc or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("music.")
    path = parsed.path or ""
    qs = parse_qs(parsed.query)

    if host == "youtu.be":
        vid = path.strip("/").split("/")[0]
        if _YT_ID_RE.match(vid):
            return f"yt_{vid}"

    if host in ("youtube.com", "youtube-nocookie.com"):
        if "v" in qs and qs["v"]:
            vid = qs["v"][0].strip()
            if _YT_ID_RE.match(vid):
                return f"yt_{vid}"
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
            vid = parts[1].strip()
            if _YT_ID_RE.match(vid):
                return f"yt_{vid}"

    if "twitch.tv" in host:
        m = _TW_VOD_RE.match(path)
        if m:
            return f"tw_{m.group(1)}"

    norm_path = path.rstrip("/") or "/"
    norm = urlunparse((parsed.scheme.lower() or "https", host, norm_path, "", parsed.query, ""))
    digest = hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"url_{digest}"


def parse_quality_height(max_quality: str | None) -> int:
    q = (max_quality or "").strip().lower()
    if q == "720p":
        return 720
    if q == "1080p":
        return 1080
    if q in ("max", "best", "4k", "2160p"):
        return 2160
    return 1080


_REPLACE_RETRY_ATTEMPTS = 14
_REPLACE_RETRY_DELAY_SEC = 0.3
_REPLACE_BUSY_WINERRORS = (5, 32, 33)


def _is_file_busy_error(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in _REPLACE_BUSY_WINERRORS


def _replace_with_retry(
    src: Path,
    dst: Path,
    *,
    attempts: int = _REPLACE_RETRY_ATTEMPTS,
    delay: float = _REPLACE_RETRY_DELAY_SEC,
) -> None:
    """os.replace с ретраями на WinError 32/33/5 (файл занят антивирусом/читателем)."""
    last_exc: OSError | None = None
    for attempt in range(max(1, attempts)):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not _is_file_busy_error(exc):
                raise
            last_exc = exc
            if attempt < attempts - 1:
                time.sleep(delay)
    if last_exc is not None:
        raise last_exc


def _cache_quality_ok(probed_h: int) -> bool:
    """Единый порог кэша: 360p не отдаём."""
    if not probed_h:
        return True
    return probed_h >= 480


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        _replace_with_retry(tmp, path, attempts=6, delay=0.2)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_meta(entry_dir: Path) -> dict[str, Any] | None:
    meta_path = entry_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _find_video_file(entry_dir: Path) -> Path | None:
    for ext in _VIDEO_EXTS:
        cand = entry_dir / f"video{ext}"
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def _probe_video_info(ffprobe: str | None, video_path: Path) -> tuple[float, int]:
    """Возвращает (duration_sec, short_side_px) или (0.0, 0) при невалидном файле."""
    probe_bin = ffprobe or runtime.find_ffprobe()
    if not probe_bin:
        return (1.0 if video_path.stat().st_size > 10000 else 0.0), 0
    try:
        dur = splitter.probe_duration(probe_bin, video_path)
    except Exception:
        return 0.0, 0
    if dur <= 0.2:
        return 0.0, 0
    height = 0
    try:
        from utils.system_check import run_hidden

        proc = run_hidden(
            [
                probe_bin, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=p=0", str(video_path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        if proc.returncode == 0:
            for line in (proc.stdout or "").strip().splitlines():
                nums = [int(t) for t in line.replace(",", " ").split() if t.isdigit() and int(t) > 0]
                if len(nums) >= 2:
                    height = min(nums[0], nums[1])
                    break
                if len(nums) == 1:
                    height = nums[0]
                    break
    except Exception:
        pass
    return dur, height


def lookup_cached_video(
    url: str,
    *,
    max_quality: str | None = None,
    ffprobe: str | None = None,
) -> CacheHit | None:
    """Ищет валидное полное видео в source_cache с учётом запрошенного качества."""
    key = canonical_source_key(url)
    entry_dir = source_cache_dir() / key
    if not entry_dir.is_dir():
        return None

    with get_key_lock(key):
        meta = _read_meta(entry_dir)
        if not meta or not meta.get("is_full"):
            return None
        video_file = _find_video_file(entry_dir)
        if video_file is None or video_file.name.endswith((".part", ".ytdl")):
            return None

        req_h = parse_quality_height(max_quality)
        cached_h = int(meta.get("height") or 0)
        cached_req_h = int(meta.get("requested_height") or 0)
        dur, probed_h = _probe_video_info(ffprobe, video_file)
        if dur <= 0.2:
            return None

        # Реальная короткая сторона важнее метаданных: старые записи могли соврать
        # (height подставлялся из запроса), из-за чего 360p считался «1080p».
        # Порог согласован с downloader.py (480p): 480p+ переиспользуем, 360p — нет.
        real_h = probed_h or cached_h
        min_h = 480 if req_h >= 720 else 0
        if min_h and real_h and real_h < min_h:
            return None
        if min_h and not real_h and cached_req_h and cached_req_h < min_h:
            return None
        # Совсем низкое качество не отдаём даже при запросе «max».
        if not min_h and real_h and real_h < 480:
            return None

        now = time.time()
        meta["last_used_at"] = now
        if real_h and real_h != cached_h:
            meta["height"] = real_h
        try:
            _atomic_write_json(entry_dir / "meta.json", meta)
        except OSError:
            pass
        return CacheHit(key=key, video_path=video_file, meta=meta)


def store_cached_video(
    url: str,
    downloaded_file: Path,
    *,
    title: str = "",
    is_full: bool = True,
    max_quality: str | None = None,
    ffprobe: str | None = None,
    move: bool = True,
) -> Path:
    """Атомарно сохраняет скачанное видео в source_cache/<key>/video.<ext> + meta.json."""
    key = canonical_source_key(url)
    entry_dir = source_cache_dir() / key
    entry_dir.mkdir(parents=True, exist_ok=True)
    ext = downloaded_file.suffix.lower() if downloaded_file.suffix else ".mp4"
    if ext not in _VIDEO_EXTS:
        ext = ".mp4"

    with get_key_lock(key):
        existing_meta = _read_meta(entry_dir)
        # Не перезаписываем полное видео неполным (из быстрого VOD-режима)
        if not is_full and existing_meta and existing_meta.get("is_full"):
            existing_vid = _find_video_file(entry_dir)
            if existing_vid is not None:
                return existing_vid

        target = entry_dir / f"video{ext}"
        # Уникальное имя на каждую загрузку: параллельные проекты не должны
        # писать в один .downloading-файл (WinError 32).
        staging = entry_dir / f"video.{os.getpid()}.{uuid.uuid4().hex[:8]}.downloading{ext}"
        try:
            if downloaded_file.resolve() != target.resolve():
                if move:
                    shutil.move(str(downloaded_file), str(staging))
                else:
                    shutil.copy2(str(downloaded_file), str(staging))
                try:
                    _replace_with_retry(staging, target)
                except OSError as exc:
                    if not _is_file_busy_error(exc):
                        raise
                    # Файл уже занят читающим процессом, но валидный video.mp4 есть —
                    # не роняем проект, используем существующий.
                    if not (target.is_file() and target.stat().st_size > 0):
                        raise
                    _dur0, probed0 = _probe_video_info(ffprobe, target)
                    meta0 = _read_meta(entry_dir) or {}
                    known_h = int(probed0 or meta0.get("height") or 0)
                    if not _cache_quality_ok(known_h):
                        raise
            # Удаляем старые video.* другого расширения только после успешной
            # замены: при сбое существующее полное видео должно остаться на диске.
            for old_ext in _VIDEO_EXTS:
                old_f = entry_dir / f"video{old_ext}"
                if old_ext != ext and old_f.is_file():
                    old_f.unlink(missing_ok=True)
        finally:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass

        dur, probed_h = _probe_video_info(ffprobe, target)
        req_h = parse_quality_height(max_quality)
        # Не подставляем запрошенное качество вместо реального: иначе 360p
        # записывался в кэш как «1080p» и потом переиспользовался.
        height = int(probed_h or 0)
        now = time.time()
        meta = {
            "key": key,
            "source_url": url,
            "title": title or (existing_meta or {}).get("title") or "",
            "height": int(height),
            "requested_height": max(int(req_h), int((existing_meta or {}).get("requested_height") or 0)),
            "duration": round(float(dur), 3),
            "size_bytes": int(target.stat().st_size),
            "is_full": bool(is_full),
            "created_at": (existing_meta or {}).get("created_at") or now,
            "last_used_at": now,
        }
        _atomic_write_json(entry_dir / "meta.json", meta)
        return target


def find_cached_video_for_project(
    source_cache_key: str | None = None,
    source_url: str | None = None,
) -> Path | None:
    """Ищет полный видеофайл в кэше по ключу или URL (для перерендера)."""
    key = (source_cache_key or "").strip()
    if not key and source_url and source_url.lower().startswith(("http://", "https://")):
        key = canonical_source_key(source_url)
    if not key:
        return None
    entry_dir = source_cache_dir() / key
    if not entry_dir.is_dir():
        return None
    meta = _read_meta(entry_dir)
    if not meta or not meta.get("is_full"):
        return None
    vid = _find_video_file(entry_dir)
    if vid is not None and vid.is_file() and vid.stat().st_size > 0:
        return vid
    return None


def _transcript_filename(model: str, lang: str | None) -> str:
    m_clean = re.sub(r"[^A-Za-z0-9._-]+", "_", (model or "small").strip()) or "small"
    l_clean = re.sub(r"[^A-Za-z0-9._-]+", "_", (lang or "auto").strip().lower()) or "auto"
    return f"transcript_{m_clean}_{l_clean}.json"


def load_cached_transcript(key: str, model: str, lang: str | None) -> list[dict[str, Any]] | None:
    entry_dir = source_cache_dir() / key
    meta = _read_meta(entry_dir)
    if not meta or not meta.get("is_full"):
        return None
    tpath = entry_dir / _transcript_filename(model, lang)
    if not tpath.is_file():
        return None
    try:
        data = json.loads(tpath.read_text(encoding="utf-8"))
        if isinstance(data, list) and all(
            isinstance(w, dict) and "word" in w and "start" in w and "end" in w for w in data
        ):
            return data
    except (OSError, ValueError):
        pass
    return None


def save_cached_transcript(
    key: str,
    model: str,
    lang: str | None,
    words_payload: list[dict[str, Any]],
) -> Path | None:
    entry_dir = source_cache_dir() / key
    meta = _read_meta(entry_dir)
    if not entry_dir.is_dir() or not meta or not meta.get("is_full"):
        return None
    tpath = entry_dir / _transcript_filename(model, lang)
    with get_key_lock(key):
        _atomic_write_json(tpath, words_payload)
    return tpath


def _dir_size_bytes(folder: Path) -> int:
    total = 0
    try:
        for root, _, files in os.walk(folder):
            for fn in files:
                try:
                    total += (Path(root) / fn).stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _configured_limits(max_gb: float | None = None, ttl_days: float | None = None) -> tuple[float, float]:
    if max_gb is None:
        raw_gb = (os.environ.get("SOURCE_CACHE_MAX_GB") or "").strip()
        try:
            max_gb = float(raw_gb) if raw_gb != "" else DEFAULT_MAX_GB
        except ValueError:
            max_gb = DEFAULT_MAX_GB
    if ttl_days is None:
        raw_ttl = (os.environ.get("SOURCE_CACHE_TTL_DAYS") or "").strip()
        try:
            ttl_days = float(raw_ttl) if raw_ttl != "" else DEFAULT_TTL_DAYS
        except ValueError:
            ttl_days = DEFAULT_TTL_DAYS
    return max(0.0, float(max_gb)), max(0.0, float(ttl_days))


def cleanup_source_cache(
    active_keys: set[str] | None = None,
    *,
    max_gb: float | None = None,
    ttl_days: float | None = None,
) -> dict[str, int]:
    """Удаляет просроченные и самые старые по last_used_at записи, не трогая active_keys."""
    root = source_cache_dir()
    if not root.is_dir():
        return {"removed": 0, "freed_bytes": 0}
    protected = {str(k) for k in (active_keys or set()) if k}
    lim_gb, lim_days = _configured_limits(max_gb, ttl_days)
    now = time.time()
    removed = 0
    freed = 0

    entries: list[tuple[float, int, Path]] = []
    for sub in root.iterdir():
        if not sub.is_dir():
            continue
        key = sub.name
        size_b = _dir_size_bytes(sub)
        meta = _read_meta(sub) or {}
        last_used = float(meta.get("last_used_at") or meta.get("created_at") or sub.stat().st_mtime)
        if key not in protected and lim_days > 0 and (now - last_used) > lim_days * 86400.0:
            lock = get_key_lock(key)
            if not lock.acquire(blocking=False):
                entries.append((last_used, size_b, sub))
                continue
            try:
                shutil.rmtree(sub, ignore_errors=True)
            finally:
                lock.release()
            removed += 1
            freed += size_b
            continue
        entries.append((last_used, size_b, sub))

    if lim_gb > 0:
        max_bytes = int(lim_gb * (1024 ** 3))
        total_bytes = sum(item[1] for item in entries)
        if total_bytes > max_bytes:
            entries.sort(key=lambda item: item[0])  # самые старые первыми
            for _last_used, size_b, sub in entries:
                if total_bytes <= max_bytes:
                    break
                if sub.name in protected:
                    continue
                lock = get_key_lock(sub.name)
                if not lock.acquire(blocking=False):
                    continue
                try:
                    shutil.rmtree(sub, ignore_errors=True)
                finally:
                    lock.release()
                total_bytes -= size_b
                removed += 1
                freed += size_b

    return {"removed": removed, "freed_bytes": freed}


def get_cache_stats() -> dict[str, Any]:
    root = source_cache_dir()
    lim_gb, lim_days = _configured_limits()
    total_bytes = 0
    count = 0
    if root.is_dir():
        for sub in root.iterdir():
            if not sub.is_dir():
                continue
            if _find_video_file(sub) is not None:
                count += 1
            total_bytes += _dir_size_bytes(sub)
    return {
        "total_bytes": total_bytes,
        "count": count,
        "path": str(root),
        "max_gb": lim_gb,
        "ttl_days": lim_days,
    }


def clear_source_cache(active_keys: set[str] | None = None) -> dict[str, int]:
    root = source_cache_dir()
    if not root.is_dir():
        return {"cleared_count": 0, "freed_bytes": 0}
    protected = {str(k) for k in (active_keys or set()) if k}
    cleared = 0
    freed = 0
    for sub in root.iterdir():
        if not sub.is_dir() or sub.name in protected:
            continue
        lock = get_key_lock(sub.name)
        if not lock.acquire(blocking=False):
            continue
        try:
            size_b = _dir_size_bytes(sub)
            shutil.rmtree(sub, ignore_errors=True)
        finally:
            lock.release()
        cleared += 1
        freed += size_b
    return {"cleared_count": cleared, "freed_bytes": freed}
