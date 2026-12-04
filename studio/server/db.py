"""SQLite-хранилище boCut Studio (studio.db внутри STORAGE_ROOT)."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import paths


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def default_db_path() -> Path:
    return paths.STORAGE_ROOT / "studio.db"


class StudioDB:
    """Потокобезопасный доступ к SQLite-базе studio.db (WAL)."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _tx(self):
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._tx() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_url_or_path TEXT NOT NULL,
                    source_mode TEXT NOT NULL DEFAULT 'video',
                    source_media_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    stage TEXT NOT NULL DEFAULT '',
                    progress REAL NOT NULL DEFAULT 0.0,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    transcript_json TEXT NOT NULL DEFAULT '[]',
                    error_text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS clips (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    index_num INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    duration_sec REAL NOT NULL,
                    virality_score REAL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    words_json TEXT NOT NULL DEFAULT '[]',
                    overrides_json TEXT NOT NULL DEFAULT '{}',
                    source_media_path TEXT NOT NULL DEFAULT '',
                    rel_start_sec REAL NOT NULL DEFAULT 0.0,
                    rel_end_sec REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    mp4_path TEXT NOT NULL DEFAULT '',
                    thumb_path TEXT NOT NULL DEFAULT '',
                    banner_window_json TEXT NOT NULL DEFAULT 'null',
                    published_json TEXT NOT NULL DEFAULT '[]',
                    error_text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_clips_project ON clips(project_id, index_num);

                CREATE TABLE IF NOT EXISTS presets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
            if "transcript_json" not in p_cols:
                conn.execute("ALTER TABLE projects ADD COLUMN transcript_json TEXT NOT NULL DEFAULT '[]'")
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(clips)").fetchall()}
            if "published_json" not in cols:
                conn.execute("ALTER TABLE clips ADD COLUMN published_json TEXT NOT NULL DEFAULT '[]'")

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "title": row["title"],
            "source_url_or_path": row["source_url_or_path"],
            "source_mode": row["source_mode"],
            "source_media_path": row["source_media_path"],
            "status": row["status"],
            "stage": row["stage"],
            "progress": float(row["progress"] or 0.0),
            "config": _loads(row["config_json"], {}),
            "error_text": row["error_text"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_clip(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "index_num": int(row["index_num"]),
            "title": row["title"],
            "start_sec": float(row["start_sec"]),
            "end_sec": float(row["end_sec"]),
            "duration_sec": float(row["duration_sec"]),
            "virality_score": row["virality_score"],
            "tags": _loads(row["tags_json"], []),
            "words": _loads(row["words_json"], []),
            "overrides": _loads(row["overrides_json"], {}),
            "source_media_path": row["source_media_path"],
            "rel_start_sec": float(row["rel_start_sec"]),
            "rel_end_sec": float(row["rel_end_sec"]),
            "status": row["status"],
            "mp4_path": row["mp4_path"],
            "thumb_path": row["thumb_path"],
            "banner_window": _loads(row["banner_window_json"], None),
            "published": _loads(row["published_json"], []) if "published_json" in row.keys() else [],
            "error_text": row["error_text"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_preset(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "config": _loads(row["config_json"], {}),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --------------------------------------------------------------- projects
    def create_project(
        self,
        title: str,
        source_url_or_path: str,
        source_mode: str,
        config: dict,
        project_id: str | None = None,
    ) -> dict:
        pid = project_id or secrets.token_hex(6)
        now = _now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO projects
                    (id, title, source_url_or_path, source_mode, status, stage, progress, config_json, created_at)
                VALUES (?, ?, ?, ?, 'queued', 'В очереди', 0.0, ?, ?)
                """,
                (pid, title, source_url_or_path, source_mode, _dumps(config), now),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return self._row_to_project(row)

    def get_project(self, project_id: str) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def list_projects(self) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute(
                """
                SELECT p.*, COUNT(c.id) AS clip_count,
                       SUM(CASE WHEN c.status = 'ready' THEN 1 ELSE 0 END) AS ready_count
                FROM projects p
                LEFT JOIN clips c ON c.project_id = p.id
                GROUP BY p.id
                ORDER BY p.created_at DESC
                """
            ).fetchall()
        out = []
        for row in rows:
            item = self._row_to_project(row)
            item["clip_count"] = int(row["clip_count"] or 0)
            item["ready_count"] = int(row["ready_count"] or 0)
            out.append(item)
        return out

    def update_project(self, project_id: str, **fields) -> dict | None:
        allowed = {
            "title", "source_media_path", "status", "stage", "progress", "error_text",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k == "config":
                sets.append("config_json = ?")
                vals.append(_dumps(v))
            elif k == "transcript":
                sets.append("transcript_json = ?")
                vals.append(_dumps(v))
            elif k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return self.get_project(project_id)
        vals.append(project_id)
        with self._tx() as conn:
            conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def delete_project(self, project_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------ clips
    def replace_project_clips(self, project_id: str, items: list[dict]) -> list[dict]:
        now = _now_iso()
        with self._tx() as conn:
            conn.execute("DELETE FROM clips WHERE project_id = ?", (project_id,))
            for it in items:
                cid = it.get("id") or f"{project_id}_{int(it['index_num']):03d}"
                conn.execute(
                    """
                    INSERT INTO clips (
                        id, project_id, index_num, title, start_sec, end_sec, duration_sec,
                        virality_score, tags_json, words_json, overrides_json,
                        source_media_path, rel_start_sec, rel_end_sec,
                        status, mp4_path, thumb_path, banner_window_json, error_text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        project_id,
                        int(it["index_num"]),
                        str(it.get("title") or ""),
                        float(it["start_sec"]),
                        float(it["end_sec"]),
                        float(it.get("duration_sec", float(it["end_sec"]) - float(it["start_sec"]))),
                        it.get("virality_score"),
                        _dumps(it.get("tags") or []),
                        _dumps(it.get("words") or []),
                        _dumps(it.get("overrides") or {}),
                        str(it.get("source_media_path") or ""),
                        float(it.get("rel_start_sec", it["start_sec"])),
                        float(it.get("rel_end_sec", it["end_sec"])),
                        str(it.get("status") or "pending"),
                        str(it.get("mp4_path") or ""),
                        str(it.get("thumb_path") or ""),
                        _dumps(it.get("banner_window")),
                        str(it.get("error_text") or ""),
                        now,
                    ),
                )
            rows = conn.execute(
                "SELECT * FROM clips WHERE project_id = ? ORDER BY index_num ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_clip(r) for r in rows]

    def list_clips(self, project_id: str) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM clips WHERE project_id = ? ORDER BY index_num ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_clip(r) for r in rows]

    def get_clip(self, clip_id: str) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return self._row_to_clip(row) if row else None

    def get_clip_by_index(self, project_id: str, index_num: int) -> dict | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM clips WHERE project_id = ? AND index_num = ?",
                (project_id, index_num),
            ).fetchone()
        return self._row_to_clip(row) if row else None

    def get_project_transcript(self, project_id: str) -> list[dict]:
        with self._tx() as conn:
            row = conn.execute("SELECT transcript_json FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            return []
        return _loads(row["transcript_json"], [])

    def update_clip(self, clip_id: str, **fields) -> dict | None:
        allowed = {
            "title", "start_sec", "end_sec", "duration_sec",
            "rel_start_sec", "rel_end_sec",
            "status", "mp4_path", "thumb_path", "error_text", "source_media_path",
        }
        json_map = {
            "tags": "tags_json",
            "words": "words_json",
            "overrides": "overrides_json",
            "banner_window": "banner_window_json",
            "published": "published_json",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k in json_map:
                sets.append(f"{json_map[k]} = ?")
                vals.append(_dumps(v))
            elif k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return self.get_clip(clip_id)
        vals.append(clip_id)
        with self._tx() as conn:
            conn.execute(f"UPDATE clips SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return self._row_to_clip(row) if row else None

    # ---------------------------------------------------------------- presets
    def list_presets(self) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM presets ORDER BY name COLLATE NOCASE ASC").fetchall()
        return [self._row_to_preset(r) for r in rows]

    def save_preset(self, name: str, config: dict, preset_id: str | None = None) -> dict:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Имя пресета не может быть пустым")
        now = _now_iso()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM presets WHERE name = ?", (clean_name,)
            ).fetchone()
            if existing:
                pid = existing["id"]
                conn.execute(
                    "UPDATE presets SET config_json = ?, updated_at = ? WHERE id = ?",
                    (_dumps(config), now, pid),
                )
            else:
                pid = preset_id or secrets.token_hex(5)
                conn.execute(
                    """
                    INSERT INTO presets (id, name, config_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (pid, clean_name, _dumps(config), now, now),
                )
            row = conn.execute("SELECT * FROM presets WHERE id = ?", (pid,)).fetchone()
        return self._row_to_preset(row)

    def delete_preset(self, preset_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM presets WHERE id = ?", (preset_id,))
        return cur.rowcount > 0
