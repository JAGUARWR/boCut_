"""Общие утилиты релизной сборки boCut Studio: выбор BUILD_ROOT на HDD и настройка кэшей."""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def resolve_build_root() -> Path:
    """Определяет <BUILD_ROOT> на HDD: STORAGE_ROOT\\release_build или D:\\boCut_build."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from dotenv import dotenv_values

    storage = (os.environ.get("STORAGE_ROOT") or "").strip()
    if not storage:
        env_file = REPO_ROOT / ".env"
        if env_file.is_file():
            storage = (dotenv_values(env_file).get("STORAGE_ROOT") or "").strip()

    if storage:
        st_path = Path(storage)
        if not st_path.drive or Path(st_path.drive + "/").exists():
            return st_path / "release_build"

    return Path(r"D:\boCut_build")


def configure_build_env(build_root: Path | None = None) -> Path:
    """Направляет TEMP, TMP и кэш Nuitka на HDD, чтобы не расходовать место на C:."""
    root = build_root or resolve_build_root()
    cache_dir = root / "cache"
    nuitka_cache = cache_dir / "nuitka"
    for d in (root, cache_dir, nuitka_cache, root / "vendor" / "bin", root / "dist", root / "installer"):
        d.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(cache_dir)
    os.environ["TMP"] = str(cache_dir)
    os.environ["NUITKA_CACHE_DIR"] = str(nuitka_cache)
    return root
