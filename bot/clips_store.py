"""Реестр готовых клипов для автопостинга: data/clips_registry.json.

Потокобезопасная атомарная запись; записи старше 7 дней вычищаются.
Файлы клипов из реестра защищены от очистки temp/ (/clean и автоочистка).
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta

from core import runtime

REGISTRY_PATH = runtime.clips_registry_path()
MAX_AGE_DAYS = 7
_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(UTC)


def _quarantine_corrupt() -> None:
    try:
        if not REGISTRY_PATH.is_file():
            return
        backup = REGISTRY_PATH.with_name(
            f"{REGISTRY_PATH.name}.corrupt-{int(time.time())}"
        )
        if not backup.exists():
            REGISTRY_PATH.replace(backup)
    except OSError:
        pass


def _load() -> dict:
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        _quarantine_corrupt()
        return {}
    if not isinstance(data, dict):
        _quarantine_corrupt()
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _save(data: dict) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY_PATH.with_name(f"{REGISTRY_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(REGISTRY_PATH)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def purge_old(max_age_days: int = MAX_AGE_DAYS) -> int:
    cutoff = _now() - timedelta(days=max_age_days)
    with _LOCK:
        data = _load()
        kept, removed = {}, 0
        for clip_id, entry in data.items():
            if not isinstance(entry, dict):
                removed += 1
                continue
            try:
                created = datetime.fromisoformat(str(entry.get("created_at", "")))
            except (ValueError, TypeError):
                created = _now()
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created < cutoff:
                removed += 1
            else:
                kept[clip_id] = entry
        if removed:
            _save(kept)
        return removed


def register_clip(mp4_path, title: str, caption: str, transcript: str = "") -> str:
    purge_old()
    clip_id = secrets.token_hex(4)  # 8 ASCII-символов, безопасен в callback_data
    entry = {
        "clip_id": clip_id,
        "mp4_path": str(mp4_path),
        "title": title,
        "caption": caption,
        "transcript": transcript,
        "published": {},
        "created_at": _now().isoformat(),
    }
    with _LOCK:
        data = _load()
        data[clip_id] = entry
        _save(data)
    return clip_id


def get_clip(clip_id: str) -> dict | None:
    with _LOCK:
        return _load().get(clip_id)


def update_clip(clip_id: str, **fields) -> dict | None:
    with _LOCK:
        data = _load()
        entry = data.get(clip_id)
        if entry is None:
            return None
        entry.update(fields)
        _save(data)
        return entry


def mark_published(clip_id: str, platform: str, post_id: str = "") -> None:
    with _LOCK:
        data = _load()
        entry = data.get(clip_id)
        if entry is None:
            return
        entry.setdefault("published", {})[platform] = {
            "post_id": post_id, "at": _now().isoformat()}
        _save(data)


def is_published(clip_id: str, platform: str) -> bool:
    entry = get_clip(clip_id) or {}
    return platform in (entry.get("published") or {})


def referenced_paths() -> set[str]:
    with _LOCK:
        return {
            str(entry.get("mp4_path", ""))
            for entry in _load().values()
            if isinstance(entry, dict) and entry.get("mp4_path")
        }
