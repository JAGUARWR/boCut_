"""Безопасное чтение и построчное обновление файла .env без потери комментариев."""
from __future__ import annotations

import io
import os
import re
import threading
from pathlib import Path

from dotenv import dotenv_values

from core import runtime
from core.fs_utils import safe_replace_file

_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_ENV_LOCKS_GUARD = threading.Lock()
_ENV_LOCKS: dict[str, threading.RLock] = {}


def _env_lock(path: Path) -> threading.RLock:
    key = str(path.expanduser().resolve())
    with _ENV_LOCKS_GUARD:
        lock = _ENV_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ENV_LOCKS[key] = lock
        return lock


def _read_text(path: Path) -> str:
    """Читает .env с BOM/UTF-16/ANSI-fallback, не падая на старой кодировке."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp1251", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _format_value(value: str) -> str:
    clean = str(value).replace("\r", " ").replace("\n", " ").strip()
    if not clean:
        return ""
    if any(ch in clean for ch in (" ", "\t", "#", '"', "'", "$")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def load_env_map(env_path: Path | None = None) -> dict[str, str]:
    """Читает пары ключ-значение из .env (пустой словарь, если файла нет)."""
    path = env_path or runtime.env_path()
    if not path.is_file():
        return {}
    with _env_lock(path):
        text = _read_text(path)
    return {k: (v or "") for k, v in dotenv_values(stream=io.StringIO(text)).items() if k}


def update_env_file(
    updates: dict[str, str],
    env_path: Path | None = None,
    example_path: Path | None = None,
    sync_environ: bool = True,
) -> Path:
    """Обновляет указанные ключи в .env, сохраняя комментарии и прочие переменные."""
    target = env_path or runtime.env_path()
    normalized = {k: str(v).replace("\r", " ").replace("\n", " ").strip() for k, v in updates.items()}
    with _env_lock(target):
        if target.is_file():
            lines = _read_text(target).splitlines()
        else:
            template = example_path or (
                target.with_name(".env.example")
                if target.with_name(".env.example").is_file()
                else runtime.app_dir() / ".env.example"
            )
            lines = _read_text(template).splitlines() if template.is_file() else []

        seen: set[str] = set()
        new_lines: list[str] = []

        for line in lines:
            match = _KEY_RE.match(line)
            if match and match.group(1) in normalized:
                key = match.group(1)
                seen.add(key)
                new_lines.append(f"{key}={_format_value(normalized[key])}")
            else:
                new_lines.append(line)

        for key, val in normalized.items():
            if key not in seen:
                new_lines.append(f"{key}={_format_value(val)}")

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            safe_replace_file(tmp, target)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    if sync_environ:
        for key, val in normalized.items():
            if val:
                os.environ[key] = val
            else:
                os.environ.pop(key, None)
    return target
