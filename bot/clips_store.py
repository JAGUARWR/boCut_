"""Реестр готовых клипов для автопостинга: data/clips_registry.json.

Потокобезопасная атомарная запись; записи старше 7 дней вычищаются.
Файлы клипов из реестра защищены от очистки temp/ (/clean и автоочистка).
"""
from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils.system_check import PROJECT_ROOT

REGISTRY_PATH = PROJECT_ROOT / "data" / "clips_registry.json"
MAX_AGE_DAYS = 7
_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load() -> dict:
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY_PATH.with_name(REGISTRY_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REGISTRY_PATH)


def purge_old(max_age_days: int = MAX_AGE_DAYS) -> int:
    cutoff = _now() - timedelta(days=max_age_days)
    with _LOCK:
        data = _load()
        kept, removed = {}, 0
        for clip_id, entry in data.items():
            try:
                created = datetime.fromisoformat(entry.get("created_at", ""))
            except (ValueError, TypeError):
                created = _now()
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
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
        return {entry.get("mp4_path", "") for entry in _load().values()}
