"""SQLite-хранилище boCut Studio (studio.db внутри STORAGE_ROOT)."""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import paths, runtime

log = logging.getLogger("studio.db")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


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


def _verify_dir_writable(parent: Path) -> None:
    parent.mkdir(parents=True, exist_ok=True)
    if not os.access(parent, os.W_OK):
        raise PermissionError(f"Нет прав записи в каталог {parent}")
    probe = parent / f".db_write_test_{secrets.token_hex(4)}"
    try:
        probe.write_bytes(b"ok")
    finally:
        probe.unlink(missing_ok=True)


class StudioDB:
    """Потокобезопасный доступ к SQLite-базе studio.db (WAL)."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        custom_requested = db_path is None
        candidate = Path(db_path) if db_path is not None else default_db_path()
        resolved = candidate.expanduser().resolve()

        try:
            if resolved.is_dir():
                raise IsADirectoryError(f"Путь к БД указывает на каталог: {resolved}")
            _verify_dir_writable(resolved.parent)
            self.db_path = resolved
            self._init()
        except Exception as exc:
            fallback = (runtime.user_data_dir().expanduser().resolve() / "studio.db")
            if custom_requested and fallback != resolved:
                log.warning(
                    "Не удалось открыть БД в кастомном STORAGE_ROOT (%s: %s) — переключаюсь на %s",
                    resolved,
                    exc,
                    fallback,
                )
                try:
                    if fallback.is_dir():
                        raise IsADirectoryError(f"Путь к БД указывает на каталог: {fallback}")
                    _verify_dir_writable(fallback.parent)
                    self.db_path = fallback
                    self._init()
                    return
                except Exception as fb_exc:
                    raise sqlite3.OperationalError(
                        f"Не удалось открыть базу данных: {fallback} — {fb_exc}"
                    ) from fb_exc
            if isinstance(exc, sqlite3.OperationalError):
                raise sqlite3.OperationalError(
                    f"Не удалось открыть базу данных: {resolved} — {exc}"
                ) from exc
            raise sqlite3.OperationalError(
                f"Не удалось открыть базу данных: {resolved} — {exc}"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            if self.db_path.is_dir():
                raise sqlite3.OperationalError(f"Путь указывает на каталог: {self.db_path}")
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
        except sqlite3.OperationalError as exc:
            raise sqlite3.OperationalError(
                f"Не удалось открыть базу данных: {self.db_path} — {exc}"
            ) from exc

    def _init(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            finally:
                conn.close()
        self._init_schema()

    @contextmanager
    def _tx(self):
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    @contextmanager
    def _read_conn(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def checkpoint(self, mode: str = "TRUNCATE") -> bool:
        """Выполняет PRAGMA wal_checkpoint и закрывает соединение (без долгих хендлов)."""
        safe_mode = str(mode or "TRUNCATE").upper()
        if safe_mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
            safe_mode = "TRUNCATE"
        try:
            with self._lock:
                conn = self._connect()
                try:
                    row = conn.execute(f"PRAGMA wal_checkpoint({safe_mode})").fetchone()
                finally:
                    conn.close()
            return row is None or int(row[0] or 0) == 0
        except Exception:
            log.exception("Не удалось выполнить wal_checkpoint(%s) для %s", safe_mode, self.db_path)
            return False

    def close(self) -> None:
        """Совместимое имя для shutdown: чекпоинт WAL перед завершением процесса."""
        self.checkpoint("TRUNCATE")

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column in cols:
            return
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise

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
                    output_dir TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    stage TEXT NOT NULL DEFAULT '',
                    progress REAL NOT NULL DEFAULT 0.0,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    transcript_json TEXT NOT NULL DEFAULT '[]',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    queue_order INTEGER NOT NULL DEFAULT 0,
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
                    hook_text TEXT NOT NULL DEFAULT '',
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
            for col_name, ddl in (
                ("transcript_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("output_dir", "TEXT NOT NULL DEFAULT ''"),
                ("checkpoint_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("queue_order", "INTEGER NOT NULL DEFAULT 0"),
                ("source_cache_key", "TEXT NOT NULL DEFAULT ''"),
            ):
                self._ensure_column(conn, "projects", col_name, ddl)
            for col_name, ddl in (
                ("published_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("hook_text", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ):
                self._ensure_column(conn, "clips", col_name, ddl)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tg_projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    tag TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tg_projects_created
                    ON tg_projects(id DESC);

                CREATE TABLE IF NOT EXISTS tg_project_clips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tg_project_id INTEGER NOT NULL REFERENCES tg_projects(id) ON DELETE CASCADE,
                    clip_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    caption TEXT NOT NULL DEFAULT '',
                    file_id TEXT NOT NULL DEFAULT '',
                    file_path TEXT NOT NULL DEFAULT '',
                    order_index INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_tg_project_clips_pid
                    ON tg_project_clips(tg_project_id, order_index);

                CREATE TABLE IF NOT EXISTS streamers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    channel_id TEXT NOT NULL DEFAULT '',
                    last_vod_id TEXT NOT NULL DEFAULT '',
                    last_vod_title TEXT NOT NULL DEFAULT '',
                    last_vod_url TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT NOT NULL DEFAULT '',
                    auto_start INTEGER NOT NULL DEFAULT 0,
                    check_interval_min INTEGER NOT NULL DEFAULT 30,
                    preset_json TEXT NOT NULL DEFAULT '{}',
                    new_vod_found INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    is_live INTEGER NOT NULL DEFAULT 0,
                    live_title TEXT NOT NULL DEFAULT '',
                    live_url TEXT NOT NULL DEFAULT '',
                    live_checked_at TEXT NOT NULL DEFAULT '',
                    live_capture_minutes INTEGER NOT NULL DEFAULT 10,
                    notify_live INTEGER NOT NULL DEFAULT 1,
                    auto_capture_live INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    live_stream_id TEXT NOT NULL DEFAULT '',
                    live_started_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            _streamer_migrations = (
                ("new_vod_found", "INTEGER NOT NULL DEFAULT 0"),
                ("last_error", "TEXT NOT NULL DEFAULT ''"),
                ("is_live", "INTEGER NOT NULL DEFAULT 0"),
                ("live_title", "TEXT NOT NULL DEFAULT ''"),
                ("live_url", "TEXT NOT NULL DEFAULT ''"),
                ("live_checked_at", "TEXT NOT NULL DEFAULT ''"),
                ("live_capture_minutes", "INTEGER NOT NULL DEFAULT 10"),
                ("notify_live", "INTEGER NOT NULL DEFAULT 1"),
                ("auto_capture_live", "INTEGER NOT NULL DEFAULT 0"),
                ("enabled", "INTEGER NOT NULL DEFAULT 1"),
                ("live_stream_id", "TEXT NOT NULL DEFAULT ''"),
                ("live_started_at", "TEXT NOT NULL DEFAULT ''"),
            )
            for col_name, col_ddl in _streamer_migrations:
                self._ensure_column(conn, "streamers", col_name, col_ddl)

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> dict:
        keys = row.keys()
        return {
            "id": row["id"],
            "title": row["title"],
            "source_url_or_path": row["source_url_or_path"],
            "source_mode": row["source_mode"],
            "source_media_path": row["source_media_path"],
            "source_cache_key": row["source_cache_key"] if "source_cache_key" in keys else "",
            "output_dir": row["output_dir"] if "output_dir" in keys else "",
            "status": row["status"],
            "stage": row["stage"],
            "progress": float(row["progress"] or 0.0),
            "config": _loads(row["config_json"], {}),
            "checkpoint": _loads(row["checkpoint_json"], {}) if "checkpoint_json" in keys else {},
            "queue_order": int(row["queue_order"] or 0) if "queue_order" in keys else 0,
            "error_text": row["error_text"],
            "created_at": row["created_at"],
            "updated_at": (row["updated_at"] if "updated_at" in row.keys() and row["updated_at"] else row["created_at"]),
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
            "hook_text": str(row["hook_text"] or "") if "hook_text" in row.keys() else "",
            "error_text": row["error_text"],
            "created_at": row["created_at"],
            "updated_at": (row["updated_at"] if "updated_at" in row.keys() and row["updated_at"] else row["created_at"]),
        }

    @staticmethod
    def _row_to_preset(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "config": _loads(row["config_json"], {}),
            "builtin": False,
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
        output_dir: str = "",
    ) -> dict:
        pid = project_id or secrets.token_hex(6)
        now = _now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO projects
                    (id, title, source_url_or_path, source_mode, output_dir, status, stage, progress, config_json, created_at)
                VALUES (?, ?, ?, ?, ?, 'queued', 'В очереди', 0.0, ?, ?)
                """,
                (pid, title, source_url_or_path, source_mode, output_dir, _dumps(config), now),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return self._row_to_project(row)

    def get_project(self, project_id: str) -> dict | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def list_projects(self) -> list[dict]:
        with self._read_conn() as conn:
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
            "title", "source_media_path", "source_cache_key", "output_dir",
            "status", "stage", "progress", "error_text", "queue_order",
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
            elif k == "checkpoint":
                sets.append("checkpoint_json = ?")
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

    def update_project_checkpoint(self, project_id: str, patch: dict) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT checkpoint_json FROM projects WHERE id = ?", (project_id,)).fetchone()
            if not row:
                return None
            cur = _loads(row["checkpoint_json"], {})
            cur.update(patch)
            conn.execute("UPDATE projects SET checkpoint_json = ? WHERE id = ?", (_dumps(cur), project_id))
            updated = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(updated) if updated else None

    def delete_project(self, project_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cur.rowcount > 0

    def recover_zombie_projects(self) -> int:
        """Переводит зависшие задачи прошлой сессии в статус 'interrupted' и сбрасывает зомби-клипы."""
        with self._tx() as conn:
            cur = conn.execute(
                """
                UPDATE projects
                SET status = 'interrupted',
                    stage = 'Прервано — можно продолжить',
                    queue_order = 0
                WHERE status NOT IN ('ready', 'error', 'failed', 'cancelled', 'interrupted')
                """
            )
            stuck_clips = conn.execute(
                "SELECT id, mp4_path FROM clips WHERE status IN ('rendering', 'queued', 'pending')"
            ).fetchall()
            for row in stuck_clips:
                mp4 = str(row["mp4_path"] or "").strip()
                has_file = bool(mp4 and Path(mp4).is_file())
                conn.execute(
                    "UPDATE clips SET status = ?, error_text = ?, updated_at = ? WHERE id = ?",
                    (
                        "ready" if has_file else "error",
                        "" if has_file else "Прервано при перезапуске",
                        _now_iso(),
                        row["id"],
                    ),
                )
            return int(cur.rowcount or 0)

    def sync_queue_orders(self, ordered_project_ids: list[str]) -> None:
        """Обновляет queue_order для ожидающих проектов в БД."""
        with self._tx() as conn:
            if ordered_project_ids:
                placeholders = ",".join("?" for _ in ordered_project_ids)
                conn.execute(
                    f"UPDATE projects SET queue_order = 0 WHERE queue_order != 0 AND id NOT IN ({placeholders})",
                    ordered_project_ids,
                )
            else:
                conn.execute("UPDATE projects SET queue_order = 0 WHERE queue_order != 0")
            for idx, pid in enumerate(ordered_project_ids, start=1):
                conn.execute(
                    "UPDATE projects SET queue_order = ? WHERE id = ?",
                    (idx, pid),
                )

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
                        status, mp4_path, thumb_path, banner_window_json, hook_text, error_text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        str(it.get("hook_text") or ""),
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
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM clips WHERE project_id = ? ORDER BY index_num ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_clip(r) for r in rows]

    def get_clip(self, clip_id: str) -> dict | None:
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return self._row_to_clip(row) if row else None

    def get_clip_by_index(self, project_id: str, index_num: int) -> dict | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM clips WHERE project_id = ? AND index_num = ?",
                (project_id, index_num),
            ).fetchone()
        return self._row_to_clip(row) if row else None

    def get_project_transcript(self, project_id: str) -> list[dict]:
        with self._read_conn() as conn:
            row = conn.execute("SELECT transcript_json FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            return []
        return _loads(row["transcript_json"], [])

    def update_clip(self, clip_id: str, **fields) -> dict | None:
        allowed = {
            "title", "start_sec", "end_sec", "duration_sec",
            "rel_start_sec", "rel_end_sec",
            "status", "mp4_path", "thumb_path", "error_text", "source_media_path", "hook_text",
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
        override_patch = fields.get("overrides_patch")
        if not sets and not override_patch:
            return self.get_clip(clip_id)
        sets.append("updated_at = ?")
        vals.append(_now_iso())
        vals.append(clip_id)
        with self._tx() as conn:
            if override_patch:
                # Обновление кэша рендера не должно затирать параллельные правки редактора.
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT overrides_json FROM clips WHERE id = ?", (clip_id,)).fetchone()
                if not row:
                    return None
                current = _loads(row["overrides_json"], {})
                original = fields.get("overrides_snapshot")
                for key, value in override_patch.items():
                    if original is None or (
                        (key in current) == (key in original) and current.get(key) == original.get(key)
                    ):
                        current[key] = value
                sets.insert(0, "overrides_json = ?")
                vals.insert(0, _dumps(current))
            conn.execute(f"UPDATE clips SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return self._row_to_clip(row) if row else None

    # ---------------------------------------------------------------- presets
    BUILTIN_PRESETS: tuple[dict[str, Any], ...] = (
        {
            "id": "builtin_stream_retention",
            "name": "Стрим + залипалка",
            "builtin": True,
            "description": "Вебка + экран, караоке-субтитры и залипалка снизу",
            "config": {
                "source_mode": "stream_vod",
                "mode": "local",
                "crop_mode": "split",
                "cam_top": True,
                "cam_pct": 35,
                "retention_enabled": True,
                "retention_preset": "ring_escape",
                "sub_style": "Караоке",
                "sub_outline_enabled": True,
                "sub_highlight_enabled": True,
                "sub_caps": True,
                "clip_len": 45,
                "ai_count": 5,
                "hybrid": True,
            },
        },
        {
            "id": "builtin_podcast_interview",
            "name": "Подкаст / Интервью",
            "builtin": True,
            "description": "Умный кроп по лицу спикера, фразовые субтитры и автопоиск моментов",
            "config": {
                "source_mode": "video",
                "mode": "local",
                "crop_mode": "auto",
                "retention_preset": "",
                "sub_style": "Фразы",
                "sub_outline_enabled": True,
                "sub_highlight_enabled": True,
                "sub_caps": False,
                "clip_len": 50,
                "ai_count": 6,
                "hybrid": True,
            },
        },
        {
            "id": "builtin_movie_parts",
            "name": "Фильм (По порядку)",
            "builtin": True,
            "description": "Последовательная нарезка фильма на части с авто-удалением чёрных полос",
            "config": {
                "source_mode": "movies",
                "mode": "duration",
                "crop_mode": "blur",
                "retention_preset": "",
                "movie_autocrop": True,
                "movie_split_mode": "parts",
                "movie_part_len": 75,
                "movie_start_min": 0,
                "movie_start_part": 1,
                "movie_part_badge": True,
                "sub_style": "Фразы",
                "sub_outline_enabled": True,
                "sub_highlight_enabled": True,
                "sub_caps": False,
            },
        },
    )

    @classmethod
    def _builtin_preset_map(cls) -> dict[str, dict[str, Any]]:
        return {p["id"]: p for p in cls.BUILTIN_PRESETS}

    def list_presets(self) -> list[dict]:
        builtins = [
            {
                "id": p["id"],
                "name": p["name"],
                "description": p.get("description", ""),
                "config": dict(p["config"]),
                "builtin": True,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
            for p in self.BUILTIN_PRESETS
        ]
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM presets ORDER BY name COLLATE NOCASE ASC").fetchall()
        return builtins + [self._row_to_preset(r) for r in rows]

    def save_preset(self, name: str, config: dict, preset_id: str | None = None) -> dict:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Имя пресета не может быть пустым")
        if preset_id and preset_id in self._builtin_preset_map():
            raise PermissionError("Встроенный пресет нельзя перезаписать")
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
                try:
                    conn.execute(
                        """
                        INSERT INTO presets (id, name, config_json, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (pid, clean_name, _dumps(config), now, now),
                    )
                except sqlite3.IntegrityError:
                    # Параллельный запрос успел вставить пресет с тем же именем.
                    winner = conn.execute(
                        "SELECT * FROM presets WHERE name = ?", (clean_name,)
                    ).fetchone()
                    if winner is None:
                        raise
                    pid = winner["id"]
                    conn.execute(
                        "UPDATE presets SET config_json = ?, updated_at = ? WHERE id = ?",
                        (_dumps(config), now, pid),
                    )
            row = conn.execute("SELECT * FROM presets WHERE id = ?", (pid,)).fetchone()
        return self._row_to_preset(row)

    def update_preset(
        self,
        preset_id: str,
        *,
        name: str | None = None,
        config: dict | None = None,
    ) -> dict | None:
        if preset_id in self._builtin_preset_map():
            raise PermissionError("Встроенный пресет нельзя редактировать")
        now = _now_iso()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM presets WHERE id = ?", (preset_id,)).fetchone()
            if not row:
                return None
            new_name = name.strip() if name is not None else row["name"]
            if not new_name:
                raise ValueError("Имя пресета не может быть пустым")
            new_cfg = _dumps(config) if config is not None else row["config_json"]
            conn.execute(
                "UPDATE presets SET name = ?, config_json = ?, updated_at = ? WHERE id = ?",
                (new_name, new_cfg, now, preset_id),
            )
            updated = conn.execute("SELECT * FROM presets WHERE id = ?", (preset_id,)).fetchone()
        return self._row_to_preset(updated) if updated else None

    def delete_preset(self, preset_id: str) -> bool:
        if preset_id in self._builtin_preset_map():
            raise PermissionError("Встроенный пресет нельзя удалить")
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM presets WHERE id = ?", (preset_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------ tg_projects
    @staticmethod
    def _row_to_tg_project(row: sqlite3.Row) -> dict:
        keys = row.keys()
        out = {
            "id": int(row["id"]),
            "project_id": row["project_id"],
            "name": row["name"],
            "tag": row["tag"],
            "chat_id": row["chat_id"],
            "created_at": row["created_at"],
        }
        if "clip_count" in keys:
            out["clip_count"] = int(row["clip_count"] or 0)
        return out

    @staticmethod
    def _row_to_tg_clip(row: sqlite3.Row) -> dict:
        return {
            "id": int(row["id"]),
            "tg_project_id": int(row["tg_project_id"]),
            "clip_id": row["clip_id"],
            "title": row["title"],
            "caption": row["caption"],
            "file_id": row["file_id"],
            "file_path": row["file_path"],
            "order_index": int(row["order_index"]),
        }

    def create_tg_project(
        self,
        project_id: str,
        name: str,
        chat_id: str = "",
        tag: str = "",
    ) -> dict:
        now = _now_iso()
        clean_name = (name or "").strip() or f"Проект {project_id}"
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO tg_projects (project_id, name, tag, chat_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (project_id, clean_name, tag.strip(), str(chat_id or "").strip(), now),
            )
            tg_pid = int(cur.lastrowid)
            final_tag = tag.strip() or f"#проект_{tg_pid}"
            conn.execute("UPDATE tg_projects SET tag = ? WHERE id = ?", (final_tag, tg_pid))
            row = conn.execute("SELECT * FROM tg_projects WHERE id = ?", (tg_pid,)).fetchone()
        res = self._row_to_tg_project(row)
        res["clip_count"] = 0
        return res

    def add_tg_project_clip(
        self,
        tg_project_id: int,
        clip_id: str,
        title: str,
        caption: str,
        file_id: str,
        file_path: str = "",
        order_index: int = 0,
    ) -> dict:
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO tg_project_clips
                    (tg_project_id, clip_id, title, caption, file_id, file_path, order_index)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(tg_project_id),
                    str(clip_id or ""),
                    str(title or ""),
                    str(caption or ""),
                    str(file_id or ""),
                    str(file_path or ""),
                    int(order_index),
                ),
            )
            row = conn.execute(
                "SELECT * FROM tg_project_clips WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
        return self._row_to_tg_clip(row)

    def list_tg_projects(self, limit: int = 100, offset: int = 0) -> tuple[list[dict], int]:
        with self._tx() as conn:
            total = int(conn.execute("SELECT COUNT(*) AS cnt FROM tg_projects").fetchone()["cnt"])
            rows = conn.execute(
                """
                SELECT p.*, COUNT(c.id) AS clip_count
                FROM tg_projects p
                LEFT JOIN tg_project_clips c ON c.tg_project_id = p.id
                GROUP BY p.id
                ORDER BY p.id DESC
                LIMIT ? OFFSET ?
                """,
                (max(1, int(limit)), max(0, int(offset))),
            ).fetchall()
        return [self._row_to_tg_project(r) for r in rows], total

    def get_tg_project(self, tg_project_id: int) -> dict | None:
        with self._tx() as conn:
            row = conn.execute(
                """
                SELECT p.*, COUNT(c.id) AS clip_count
                FROM tg_projects p
                LEFT JOIN tg_project_clips c ON c.tg_project_id = p.id
                WHERE p.id = ?
                GROUP BY p.id
                """,
                (int(tg_project_id),),
            ).fetchone()
        return self._row_to_tg_project(row) if row else None

    def list_tg_project_clips(self, tg_project_id: int) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM tg_project_clips WHERE tg_project_id = ? ORDER BY order_index ASC, id ASC",
                (int(tg_project_id),),
            ).fetchall()
        return [self._row_to_tg_clip(r) for r in rows]

    def delete_tg_project(self, tg_project_id: int) -> bool:
        with self._tx() as conn:
            conn.execute("DELETE FROM tg_project_clips WHERE tg_project_id = ?", (int(tg_project_id),))
            cur = conn.execute("DELETE FROM tg_projects WHERE id = ?", (int(tg_project_id),))
        return cur.rowcount > 0

    # -------------------------------------------------------------- streamers
    @staticmethod
    def _row_to_streamer(row: sqlite3.Row) -> dict:
        keys = row.keys()
        auto_start = bool(row["auto_start"])
        return {
            "id": row["id"],
            "name": row["name"],
            "url": row["url"],
            "platform": row["platform"],
            "channel_id": row["channel_id"],
            "last_vod_id": row["last_vod_id"],
            "last_vod_title": row["last_vod_title"],
            "last_vod_url": row["last_vod_url"],
            "last_checked_at": row["last_checked_at"],
            "auto_start": auto_start,
            "auto_clip": bool(row["auto_clip"]) if "auto_clip" in keys else auto_start,
            "check_interval_min": int(row["check_interval_min"]),
            "preset": _loads(row["preset_json"], {}),
            "new_vod_found": bool(row["new_vod_found"]),
            "last_error": row["last_error"],
            "is_live": bool(row["is_live"]) if "is_live" in keys else False,
            "live_title": str(row["live_title"] or "") if "live_title" in keys else "",
            "live_url": str(row["live_url"] or "") if "live_url" in keys else "",
            "live_checked_at": str(row["live_checked_at"] or "") if "live_checked_at" in keys else "",
            "live_capture_minutes": (
                max(5, min(60, int(row["live_capture_minutes"] or 10)))
                if "live_capture_minutes" in keys
                else 10
            ),
            "notify_live": bool(row["notify_live"]) if "notify_live" in keys and row["notify_live"] is not None else True,
            "auto_capture_live": bool(row["auto_capture_live"]) if "auto_capture_live" in keys else False,
            "enabled": bool(row["enabled"]) if "enabled" in keys and row["enabled"] is not None else True,
            "live_stream_id": str(row["live_stream_id"] or "") if "live_stream_id" in keys else "",
            "live_started_at": str(row["live_started_at"] or "") if "live_started_at" in keys else "",
            "created_at": row["created_at"],
        }

    def create_streamer(
        self,
        name: str,
        url: str,
        platform: str,
        channel_id: str = "",
        auto_start: bool = False,
        check_interval_min: int = 30,
        preset: dict | None = None,
        streamer_id: str | None = None,
        last_vod_id: str = "",
        last_vod_title: str = "",
        last_vod_url: str = "",
        last_checked_at: str = "",
        *,
        enabled: bool = True,
        live_capture_minutes: int = 10,
        notify_live: bool = True,
        auto_capture_live: bool = False,
        is_live: bool = False,
        live_title: str = "",
        live_url: str = "",
        live_checked_at: str = "",
        live_stream_id: str = "",
        live_started_at: str = "",
    ) -> dict:
        sid = streamer_id or secrets.token_hex(6)
        now = _now_iso()
        interval = max(1, int(check_interval_min or 30))
        try:
            live_minutes = max(5, min(60, int(live_capture_minutes or 10)))
        except (TypeError, ValueError):
            live_minutes = 10
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO streamers
                    (id, name, url, platform, channel_id, last_vod_id, last_vod_title,
                     last_vod_url, last_checked_at, auto_start, check_interval_min,
                     preset_json, new_vod_found, last_error, is_live, live_title,
                     live_url, live_checked_at, live_capture_minutes, notify_live,
                     auto_capture_live, enabled, live_stream_id, live_started_at,
                     created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    name.strip() or url.strip(),
                    url.strip(),
                    platform.strip().lower(),
                    channel_id.strip(),
                    last_vod_id.strip(),
                    last_vod_title.strip(),
                    last_vod_url.strip(),
                    last_checked_at.strip(),
                    1 if auto_start else 0,
                    interval,
                    _dumps(preset or {}),
                    1 if is_live else 0,
                    live_title.strip(),
                    live_url.strip(),
                    live_checked_at.strip(),
                    live_minutes,
                    1 if notify_live else 0,
                    1 if auto_capture_live else 0,
                    1 if enabled else 0,
                    live_stream_id.strip(),
                    live_started_at.strip(),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM streamers WHERE id = ?", (sid,)).fetchone()
        return self._row_to_streamer(row)

    def list_streamers(self) -> list[dict]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM streamers ORDER BY created_at DESC, name COLLATE NOCASE ASC"
            ).fetchall()
        return [self._row_to_streamer(r) for r in rows]

    def get_streamer(self, streamer_id: str) -> dict | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM streamers WHERE id = ?", (streamer_id,)).fetchone()
        return self._row_to_streamer(row) if row else None

    def update_streamer(self, streamer_id: str, **fields) -> dict | None:
        allowed_str = {
            "name", "url", "platform", "channel_id",
            "last_vod_id", "last_vod_title", "last_vod_url",
            "last_checked_at", "last_error",
            "live_title", "live_url", "live_checked_at",
            "live_stream_id", "live_started_at",
        }
        allowed_bool = {
            "auto_start", "new_vod_found", "is_live", "notify_live",
            "auto_capture_live", "enabled",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for raw_key, v in fields.items():
            k = "auto_start" if raw_key == "auto_clip" else raw_key
            if k == "preset":
                sets.append("preset_json = ?")
                vals.append(_dumps(v or {}))
            elif k == "check_interval_min":
                sets.append("check_interval_min = ?")
                vals.append(max(1, int(v or 30)))
            elif k == "live_capture_minutes":
                sets.append("live_capture_minutes = ?")
                try:
                    minutes = int(v if v is not None else 10)
                except (TypeError, ValueError):
                    minutes = 10
                vals.append(max(5, min(60, minutes)))
            elif k in allowed_bool:
                sets.append(f"{k} = ?")
                vals.append(1 if v else 0)
            elif k in allowed_str:
                sets.append(f"{k} = ?")
                vals.append(str(v or ""))
        if not sets:
            return self.get_streamer(streamer_id)
        vals.append(streamer_id)
        with self._tx() as conn:
            conn.execute(f"UPDATE streamers SET {', '.join(sets)} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM streamers WHERE id = ?", (streamer_id,)).fetchone()
        return self._row_to_streamer(row) if row else None

    def delete_streamer(self, streamer_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM streamers WHERE id = ?", (streamer_id,))
        return cur.rowcount > 0
