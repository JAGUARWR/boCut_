"""Окружение запуска boCut Studio: dev-режим из репозитория vs frozen (.exe через Nuitka).

В dev-режиме все пути совпадают с корнем репозитория, чтобы локальный бот
и рабочие файлы пользователя (.env, config.local.json, баннеры) работали как раньше.
В frozen-режиме (boCut.exe):
  - APP_DIR       — папка рядом с exe (read-only: studio/web/dist, assets, bin)
  - USER_DATA_DIR — %LocalAppData%\\boCut (writable: .env, logs, bin/yt-dlp.exe, banners)
"""
from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
from pathlib import Path

APP_VERSION = "1.0.1"

_REPO_ROOT = Path(__file__).resolve().parent.parent


def ensure_stdio() -> None:
    """Подменяет None-потоки stdout/stderr при запуске GUI-приложения без консоли."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")


def subprocess_hidden_kwargs(below_normal: bool = False) -> dict:
    """Параметры subprocess.run/Popen для полного скрытия консольных окон на Windows."""
    if sys.platform != "win32":
        return {}
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    if below_normal:
        flags |= int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000))
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": flags, "startupinfo": si}


def is_frozen() -> bool:
    """Возвращает True внутри скомпилированного Nuitka/PyInstaller .exe."""
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    return Path(sys.executable).name.lower() == "bocut.exe"


def app_dir() -> Path:
    """Папка с ресурсами приложения (рядом с exe в frozen-режиме, корень в dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return _REPO_ROOT


def user_data_dir() -> Path:
    """Пользовательская директория для .env, логов, баннеров и обновляемого yt-dlp.exe."""
    if not is_frozen():
        return _REPO_ROOT
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        return Path(local_app) / "boCut"
    return Path.home() / "AppData" / "Local" / "boCut"


def env_path() -> Path:
    return user_data_dir() / ".env"


def youtube_cookies_path() -> Path:
    return user_data_dir() / "youtube_cookies.txt"


def yt_auth_profile_dir() -> Path:
    return user_data_dir() / "yt_auth_profile"


def logs_dir() -> Path:
    return user_data_dir() / "logs"


def models_dir() -> Path:
    return app_dir() / "assets" / "models"


def fonts_dir() -> Path:
    return app_dir() / "assets" / "fonts"


def icon_path() -> Path:
    return app_dir() / "assets" / "icon.ico"


def web_dist_dir() -> Path:
    return app_dir() / "studio" / "web" / "dist"


def banners_dir() -> Path:
    raw = (os.environ.get("TG_BANNERS_DIR") or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute():
            return p
        if is_frozen():
            cand = user_data_dir() / p
            if cand.exists():
                return cand
        return app_dir() / p
    if is_frozen():
        return user_data_dir() / "banners"
    return _REPO_ROOT / "assets" / "banners"


def presets_path() -> Path:
    return user_data_dir() / "presets_webcams.json"


def bot_last_settings_path() -> Path:
    return user_data_dir() / "bot_last_settings.json"


def config_local_path() -> Path:
    return user_data_dir() / "config.local.json"


def clips_registry_path() -> Path:
    return user_data_dir() / "data" / "clips_registry.json"


def default_storage_root() -> Path:
    env_val = (os.environ.get("STORAGE_ROOT") or "").strip()
    if env_val:
        return Path(env_val)
    if is_frozen():
        return user_data_dir() / "data"
    return _REPO_ROOT


def ensure_user_data_ready() -> Path:
    """Создаёт writable-каталоги USER_DATA_DIR и при первом запуске копирует базовые ассеты."""
    udir = user_data_dir()
    if is_frozen():
        udir.mkdir(parents=True, exist_ok=True)
        (udir / "logs").mkdir(parents=True, exist_ok=True)
        (udir / "bin").mkdir(parents=True, exist_ok=True)
        (udir / "banners").mkdir(parents=True, exist_ok=True)

        adir = app_dir()
        demo_src = adir / "assets" / "banners" / "demo_banner.png"
        demo_dst = udir / "banners" / "demo_banner.png"
        if demo_src.is_file() and not demo_dst.is_file():
            try:
                shutil.copy2(demo_src, demo_dst)
            except OSError:
                pass

        ytdlp_src = adir / "bin" / "yt-dlp.exe"
        ytdlp_dst = udir / "bin" / "yt-dlp.exe"
        if ytdlp_src.is_file() and not ytdlp_dst.is_file():
            try:
                shutil.copy2(ytdlp_src, ytdlp_dst)
            except OSError:
                pass
    else:
        (udir / "logs").mkdir(parents=True, exist_ok=True)
    return udir


def find_binary(name: str) -> str | None:
    """Ищет бинарник в порядке: USER_DATA_DIR/bin -> APP_DIR/bin -> tools/ -> PATH."""
    exe_names = (f"{name}.exe", name) if sys.platform.startswith("win") else (name,)
    adir = app_dir()
    udir = user_data_dir()

    candidate_dirs: list[Path] = [
        udir / "bin",
        adir / "bin",
        adir / "tools",
        adir / "tools" / "bin",
        adir / "tools" / "ffmpeg" / "bin",
    ]
    if not is_frozen():
        candidate_dirs.extend([
            _REPO_ROOT / "tools",
            _REPO_ROOT / "tools" / "bin",
            _REPO_ROOT / "tools" / "ffmpeg" / "bin",
        ])

    seen: set[Path] = set()
    for d in candidate_dirs:
        if d in seen:
            continue
        seen.add(d)
        for exe in exe_names:
            cand = d / exe
            if cand.is_file():
                return str(cand)

    return shutil.which(name)


def find_ffmpeg() -> str | None:
    return find_binary("ffmpeg")


def find_ffprobe() -> str | None:
    return find_binary("ffprobe")


def find_deno() -> str | None:
    return find_binary("deno")


def find_ytdlp() -> str | None:
    return find_binary("yt-dlp")


def list_storage_drives() -> list[dict]:
    """Возвращает доступные диски для выбора STORAGE_ROOT в мастере первого запуска."""
    drives: list[dict] = []
    if sys.platform.startswith("win"):
        sys_drive = (os.environ.get("SystemDrive") or "C:").upper()
        for letter in string.ascii_uppercase:
            root = Path(f"{letter}:\\")
            if not root.exists():
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            drives.append({
                "drive": f"{letter}:",
                "suggested_path": f"{letter}:\\boCut_data",
                "free_gb": round(usage.free / (1024 ** 3), 1),
                "total_gb": round(usage.total / (1024 ** 3), 1),
                "is_system": f"{letter}:".upper() == sys_drive,
                "recommended": False,
            })
        non_sys = [d for d in drives if not d["is_system"] and d["free_gb"] >= 5.0]
        pool = non_sys or drives
        if pool:
            best = max(pool, key=lambda d: d["free_gb"])
            best["recommended"] = True
    else:
        usage = shutil.disk_usage(Path.home())
        drives.append({
            "drive": "/",
            "suggested_path": str(Path.home() / "boCut_data"),
            "free_gb": round(usage.free / (1024 ** 3), 1),
            "total_gb": round(usage.total / (1024 ** 3), 1),
            "is_system": True,
            "recommended": True,
        })
    return drives
