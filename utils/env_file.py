"""Безопасное чтение и построчное обновление файла .env без потери комментариев."""
from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values

from core import runtime

_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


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
    return {k: (v or "") for k, v in dotenv_values(path).items() if k}


def update_env_file(
    updates: dict[str, str],
    env_path: Path | None = None,
    example_path: Path | None = None,
    sync_environ: bool = True,
) -> Path:
    """Обновляет указанные ключи в .env, сохраняя комментарии и прочие переменные."""
    target = env_path or runtime.env_path()
    if target.is_file():
        lines = target.read_text(encoding="utf-8").splitlines()
    else:
        template = example_path or (
            target.with_name(".env.example")
            if target.with_name(".env.example").is_file()
            else runtime.app_dir() / ".env.example"
        )
        lines = template.read_text(encoding="utf-8").splitlines() if template.is_file() else []

    normalized = {k: str(v).replace("\r", " ").replace("\n", " ").strip() for k, v in updates.items()}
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
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    tmp.replace(target)

    if sync_environ:
        for key, val in normalized.items():
            if val:
                os.environ[key] = val
            else:
                os.environ.pop(key, None)
    return target
