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
    """Направляет TEMP, TMP, кэши Nuitka/ccache/PyInstaller на диск E:."""
    root = build_root or resolve_build_root()
    cache_dir = root / "cache"
    nuitka_cache = cache_dir / "nuitka"
    ccache_dir = cache_dir / "ccache"
    nuitka_mod_cache = root / "nuitka_mod_cache"
    staged_app = root / "staged_app"
    pyi_work = cache_dir / "pyinstaller_work"
    pyi_cfg = cache_dir / "pyinstaller_config"
    for d in (
        root,
        cache_dir,
        nuitka_cache,
        ccache_dir,
        nuitka_mod_cache,
        staged_app,
        pyi_work,
        pyi_cfg,
        root / "vendor" / "bin",
        root / "dist",
        root / "installer",
    ):
        d.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(cache_dir)
    os.environ["TMP"] = str(cache_dir)
    os.environ["NUITKA_CACHE_DIR"] = str(nuitka_cache)
    os.environ["CCACHE_DIR"] = str(ccache_dir)
    os.environ["CCACHE_MAXSIZE"] = "10G"
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(pyi_cfg)
    return root
