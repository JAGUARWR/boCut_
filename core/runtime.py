"""Окружение запуска boCut Studio: dev-режим из репозитория vs frozen (.exe через Nuitka .pyd + PyInstaller).

В dev-режиме все пути совпадают с корнем репозитория, чтобы локальный бот
и рабочие файлы пользователя (.env, config.local.json, баннеры) работали как раньше.
В frozen-режиме (boCut.exe):
  - APP_DIR       — строго папка рядом с exe (Path(sys.executable).resolve().parent:
                    read-only: studio/web/dist, assets, bin, *.pyd)
  - USER_DATA_DIR — %LocalAppData%\\boCut (writable: .env, logs, bin/yt-dlp.exe, banners)
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import string
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

APP_VERSION = "1.9.4"

_REPO_ROOT = Path(__file__).resolve().parent.parent


class CancelledError(RuntimeError):
    pass


def is_ascii_path(path: Path | str) -> bool:
    """Возвращает True, если путь содержит только ASCII-символы."""
    return all(ord(ch) < 128 for ch in str(path))


def ascii_cache_dir() -> Path:
    """Возвращает гарантированно ASCII-путь для кэшей (hf, models, tmp)."""
    override = (os.environ.get("BOCUT_CACHE_DIR") or "").strip()
    if override and is_ascii_path(override):
        return Path(override)
    if _data_mode():
        cand = user_data_dir().parent / "cache"
        if is_ascii_path(cand):
            return cand
        cand2 = app_dir().parent / "cache"
        if is_ascii_path(cand2):
            return cand2
    else:
        cand = _REPO_ROOT / "temp" / "ascii_cache"
        if is_ascii_path(cand):
            return cand
    pub = (os.environ.get("PUBLIC") or "").strip()
    if pub and is_ascii_path(pub):
        return Path(pub) / "boCut" / "cache"
    return Path("C:/boCut/cache")


def win_short_path(path: Path | str) -> str:
    """Возвращает 8.3 short path на Windows для совместимости нативных библиотек с кириллицей."""
    raw = str(path)
    if sys.platform != "win32" or is_ascii_path(raw):
        return raw
    try:
        import ctypes

        buf_len = ctypes.windll.kernel32.GetShortPathNameW(raw, None, 0)
        if buf_len > 0:
            buf = ctypes.create_unicode_buffer(buf_len)
            if ctypes.windll.kernel32.GetShortPathNameW(raw, buf, buf_len) > 0:
                return buf.value
    except Exception:
        pass
    return raw


def ensure_ascii_model_path(model_path: Path) -> Path:
    """Гарантирует ASCII-путь для .xml/.onnx моделей OpenCV (short path или копия в ascii_cache_dir)."""
    if is_ascii_path(model_path):
        return model_path
    short = win_short_path(model_path)
    if is_ascii_path(short) and Path(short).exists():
        return Path(short)
    cache_models = ascii_cache_dir() / "models"
    cache_models.mkdir(parents=True, exist_ok=True)
    dst = cache_models / model_path.name
    try:
        src_st = model_path.stat()
        need_copy = not dst.is_file() or dst.stat().st_size != src_st.st_size
        if need_copy:
            tmp = dst.with_name(f"{dst.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                shutil.copy2(model_path, tmp)
                os.replace(tmp, dst)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        return dst
    except OSError:
        return model_path


def cv2_imread_unicode(path: Path | str, flags: int | None = None):
    """Unicode-безопасное чтение изображения через np.fromfile + cv2.imdecode."""
    import cv2
    import numpy as np

    p = Path(path)
    if not p.is_file():
        return None
    if flags is None:
        flags = cv2.IMREAD_COLOR
    data = np.fromfile(str(p), dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, flags)


def cv2_imwrite_unicode(path: Path | str, img, params: list[int] | None = None) -> bool:
    """Unicode-безопасная запись изображения через cv2.imencode + buf.tofile."""
    import cv2

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix or ".png"
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        return False
    buf.tofile(str(p))
    return True


def cv2_video_capture_unicode(source: Path | str):
    """Открывает cv2.VideoCapture с учётом не-ASCII путей (Win32 short path fallback)."""
    import cv2

    src = str(source)
    if not src.lower().startswith(("http://", "https://")) and not is_ascii_path(src):
        short = win_short_path(src)
        if short != src:
            cap = cv2.VideoCapture(short)
            if cap.isOpened():
                return cap
            cap.release()
    return cv2.VideoCapture(src)


def open_folder_native(folder: Path | str) -> str:
    """Открывает существующую папку в Проводнике строго через os.startfile (с fallback на explorer.exe)."""
    target = Path(folder).resolve(strict=False)
    if not target.is_dir():
        raise FileNotFoundError(f"Папка не найдена: {target}")
    norm_path = os.path.normpath(str(target))
    if sys.platform.startswith("win"):
        try:
            os.startfile(norm_path)
        except OSError:
            subprocess.Popen(
                ["explorer.exe", norm_path],
                **subprocess_hidden_kwargs(),
            )
    else:
        subprocess.Popen(["xdg-open", norm_path])
    return norm_path


def reveal_file_native(file_path: Path | str) -> str:
    """Выделяет файл в Проводнике через Win32 SHOpenFolderAndSelectItems (устойчиво к пробелам и кириллице)."""
    target = Path(file_path).resolve(strict=False)
    if target.is_dir():
        return open_folder_native(target)
    if not target.exists():
        raise FileNotFoundError(f"Файл не найден: {target}")
    norm_path = os.path.normpath(str(target))
    if sys.platform.startswith("win"):
        try:
            import ctypes

            ole32 = ctypes.windll.ole32
            shell32 = ctypes.windll.shell32
            ole32.CoInitialize.argtypes = [ctypes.c_void_p]
            ole32.CoInitialize.restype = ctypes.c_long
            ole32.CoUninitialize.argtypes = []
            ole32.CoUninitialize.restype = None
            shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
            shell32.ILCreateFromPathW.restype = ctypes.c_void_p
            shell32.SHOpenFolderAndSelectItems.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_ulong,
            ]
            shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
            shell32.ILFree.argtypes = [ctypes.c_void_p]
            shell32.ILFree.restype = None

            co_hr = ole32.CoInitialize(None)
            try:
                pidl = shell32.ILCreateFromPathW(norm_path)
                if pidl:
                    try:
                        hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                        if hr == 0:
                            return norm_path
                    finally:
                        shell32.ILFree(pidl)
            finally:
                if co_hr in (0, 1):
                    ole32.CoUninitialize()
        except Exception:
            pass
        open_folder_native(target.parent)
    else:
        subprocess.Popen(["xdg-open", str(target.parent)])
    return norm_path


def ensure_stdio() -> None:
    """Подменяет None-потоки stdout/stderr при запуске GUI-приложения без консоли."""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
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


_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:^|_)(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|AUTH|CREDENTIALS?|COOKIES?)(?:_|$)",
    re.IGNORECASE,
)
_PROXY_ENV_NAMES = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY", "NO_PROXY",
    "CUSTOM_PROXY", "BOCUT_PROXY", "AI_PROXY_URL",
})
_DROPPED_ENV_NAMES = frozenset({
    "YTDLP_COOKIES_FILE", "YTDLP_COOKIES_BROWSER",
    "BOCUT_API_TOKEN", "VITE_BOCUT_API_TOKEN", "BOCUT_STUDIO_TOKEN",
})


def _proxy_has_credentials(value: str) -> bool:
    try:
        from urllib.parse import urlsplit

        parsed = urlsplit(value if "://" in value else f"http://{value}")
        return bool(parsed.username or parsed.password)
    except Exception:
        return "@" in value


def clean_subprocess_env(
    extra: dict[str, str] | None = None,
    *,
    keep_proxy_env: bool = False,
) -> dict[str, str]:
    """Окружение для дочерних процессов без токенов/ключей и опасных cookie-переменных.

    По умолчанию также убирает прокси-переменные (в них могут быть логин/пароль).
    keep_proxy_env оставляет прокси без встроенных учётных данных для yt-dlp/FFmpeg.
    """
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in _DROPPED_ENV_NAMES:
            continue
        if upper in _PROXY_ENV_NAMES or upper.endswith("_PROXY"):
            if keep_proxy_env and upper in _PROXY_ENV_NAMES and not _proxy_has_credentials(str(value)):
                env[key] = value
            continue
        if _SENSITIVE_ENV_KEY_RE.search(upper):
            continue
        env[key] = value
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def is_frozen() -> bool:
    """Возвращает True внутри скомпилированного Nuitka/PyInstaller .exe."""
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    return Path(sys.executable).name.lower() == "bocut.exe"


def bundle_dir() -> Path:
    """Папка read-only ресурсов (sys._MEIPASS в PyInstaller 6+ / _internal, иначе app_dir())."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return app_dir()


def app_dir() -> Path:
    """Папка с исполняемым файлом (.exe в frozen-режиме, корень в dev)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return _REPO_ROOT


def _install_info() -> dict | None:
    """Маркер терминальной установки (.bocut_install.json в папке кода)."""
    marker = app_dir() / ".bocut_install.json"
    if not marker.is_file():
        return None
    try:
        import json

        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def is_installed() -> bool:
    """Запуск из установленной папки через Python (не frozen): код отдельно от данных."""
    if is_frozen():
        return False
    return _install_info() is not None


def _data_mode() -> bool:
    """Данные пользователя живут отдельно от кода (frozen или терминальная установка)."""
    return is_frozen() or is_installed()


def clean_path_str(raw: str | None) -> str:
    """Убирает UTF-8 BOM, переводы строк, пробелы и кавычки по краям пути."""
    if not raw:
        return ""
    return str(raw).lstrip("\ufeff").strip().strip('"').strip("'").strip()


def user_data_dir() -> Path:
    """Пользовательская директория для .env, логов, баннеров, проектов и yt-dlp.exe.

    Приоритет:
    1) BOCUT_DATA_DIR
    2) .bocut_data_dir рядом с app_dir()
    3) .bocut_install.json (data_dir) / соседняя data/ / %LOCALAPPDATA%\\boCut\\data
    4) В dev-режиме — корень репозитория.
    """
    override = clean_path_str(os.environ.get("BOCUT_DATA_DIR"))
    if override:
        return Path(override)
    marker_txt = app_dir() / ".bocut_data_dir"
    if marker_txt.is_file():
        try:
            dd = clean_path_str(marker_txt.read_text(encoding="utf-8-sig"))
            if dd:
                return Path(dd)
        except OSError:
            pass
    if is_installed():
        info = _install_info() or {}
        dd = clean_path_str(info.get("data_dir"))
        if dd:
            return Path(dd)
        sibling = app_dir().parent / "data"
        if sibling.is_dir():
            return sibling
        local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
        base = Path(local_app) if local_app else Path.home() / "AppData" / "Local"
        return base / "boCut" / "data"
    if not is_frozen():
        return _REPO_ROOT
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app and is_ascii_path(local_app):
        return Path(local_app) / "boCut" / "data"
    pub = (os.environ.get("PUBLIC") or "").strip()
    if pub and is_ascii_path(pub):
        return Path(pub) / "boCut" / "data"
    return Path("C:/Users/Public/boCut/data")


def env_path() -> Path:
    return user_data_dir() / ".env"


def youtube_cookies_path() -> Path:
    return user_data_dir() / "youtube_cookies.txt"


def cookies_txt_path() -> Path:
    """Стандартный Netscape cookies.txt в DATA_DIR (загрузка через Studio UI)."""
    return user_data_dir() / "cookies.txt"


def yt_auth_profile_dir() -> Path:
    return user_data_dir() / "yt_auth_profile"


def logs_dir() -> Path:
    return user_data_dir() / "logs"


def _bundle_or_app(rel: str) -> Path:
    b = bundle_dir() / rel
    if b.exists():
        return b
    return app_dir() / rel


def models_dir() -> Path:
    return _bundle_or_app("assets/models")


def fonts_dir() -> Path:
    return _bundle_or_app("assets/fonts")


def icon_path() -> Path:
    return _bundle_or_app("assets/icon.ico")


def web_dist_dir() -> Path:
    return _bundle_or_app("studio/web/dist")


def banners_dir() -> Path:
    raw = (os.environ.get("TG_BANNERS_DIR") or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute():
            return p
        if _data_mode():
            cand = user_data_dir() / p
            if cand.exists():
                return cand
        return app_dir() / p
    if _data_mode():
        return user_data_dir() / "banners"
    return _REPO_ROOT / "assets" / "banners"


def retentions_dir() -> Path:
    d = user_data_dir() / "retentions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def presets_path() -> Path:
    return user_data_dir() / "presets_webcams.json"


def bot_last_settings_path() -> Path:
    return user_data_dir() / "bot_last_settings.json"


def config_local_path() -> Path:
    return user_data_dir() / "config.local.json"


def clips_registry_path() -> Path:
    if _data_mode():
        return default_storage_root() / "clips_registry.json"
    return user_data_dir() / "data" / "clips_registry.json"


def default_storage_root() -> Path:
    env_val = clean_path_str(os.environ.get("STORAGE_ROOT"))
    if env_val:
        return Path(env_val)
    if is_installed():
        return user_data_dir()
    if is_frozen():
        return user_data_dir() / "data"
    return _REPO_ROOT


def ensure_user_data_ready() -> Path:
    """Создаёт writable-каталоги USER_DATA_DIR и при первом запуске копирует базовые ассеты."""
    udir = user_data_dir()
    if _data_mode():
        udir.mkdir(parents=True, exist_ok=True)
        (udir / "logs").mkdir(parents=True, exist_ok=True)
        (udir / "bin").mkdir(parents=True, exist_ok=True)
        (udir / "banners").mkdir(parents=True, exist_ok=True)
        (default_storage_root() / "projects").mkdir(parents=True, exist_ok=True)

        # Мягкая миграция studio.db из старого data/storage/studio.db в data/studio.db
        if is_installed():
            legacy_db = udir / "storage" / "studio.db"
            new_db = udir / "studio.db"
            if legacy_db.is_file() and not new_db.exists():
                for suffix in ("", "-wal", "-shm"):
                    src_f = udir / "storage" / f"studio.db{suffix}"
                    dst_f = udir / f"studio.db{suffix}"
                    if src_f.is_file() and not dst_f.exists():
                        try:
                            shutil.copy2(src_f, dst_f)
                        except OSError:
                            pass

        bdir = bundle_dir()
        adir = app_dir()
        demo_src = bdir / "assets" / "banners" / "demo_banner.png"
        if not demo_src.is_file():
            demo_src = adir / "assets" / "banners" / "demo_banner.png"
        demo_dst = udir / "banners" / "demo_banner.png"
        if demo_src.is_file() and not demo_dst.is_file():
            try:
                shutil.copy2(demo_src, demo_dst)
            except OSError:
                pass

        ytdlp_src = bdir / "bin" / "yt-dlp.exe"
        if not ytdlp_src.is_file():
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
    """Ищет бинарник в порядке: USER_DATA_DIR/bin -> bundle_dir/bin -> APP_DIR/bin -> tools/ -> PATH."""
    exe_names = (f"{name}.exe", name) if sys.platform.startswith("win") else (name,)
    bdir = bundle_dir()
    adir = app_dir()
    udir = user_data_dir()

    candidate_dirs: list[Path] = [
        udir / "bin",
        bdir / "bin",
        adir / "bin",
        bdir,
        adir,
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


def kill_process_tree(proc_or_pid) -> None:
    """Мгновенно завершает процесс и все его дочерние процессы (yt-dlp/ffmpeg/deno)."""
    if proc_or_pid is None:
        return
    if hasattr(proc_or_pid, "poll") and proc_or_pid.poll() is not None:
        return
    pid = getattr(proc_or_pid, "pid", proc_or_pid)
    if pid and sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                **subprocess_hidden_kwargs(),
            )
        except Exception:
            pass
    if hasattr(proc_or_pid, "kill"):
        try:
            proc_or_pid.kill()
        except OSError:
            pass
    if hasattr(proc_or_pid, "wait"):
        try:
            proc_or_pid.wait(timeout=1.0)
        except Exception:
            pass


def get_nvidia_vram_mb() -> int:
    """Возвращает общий объём VRAM видеокарты NVIDIA в МБ через nvidia-smi (0, если нет NVIDIA)."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            **subprocess_hidden_kwargs(),
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return 0
        vals: list[int] = []
        for line in proc.stdout.splitlines():
            s = line.strip()
            if s.isdigit():
                vals.append(int(s))
        return max(vals) if vals else 0
    except Exception:
        return 0


_RENDER_THREAD_LOCKS_GUARD = threading.Lock()
_RENDER_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _get_render_thread_lock(key: str) -> threading.Lock:
    with _RENDER_THREAD_LOCKS_GUARD:
        lock = _RENDER_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _RENDER_THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def render_lock(
    lock_dir: Path | str | None = None,
    *,
    cancel_event: Any = None,
    poll_interval: float = 0.15,
    timeout: float | None = None,
    on_wait: Callable[[], None] | None = None,
    lock_name: str = ".render.lock",
):
    """Межпроцессный и межпоточный файловый лок для координации тяжёлого рендера GUI ↔ бот."""
    if sys.platform == "win32" and msvcrt is None:
        raise RuntimeError("Файловый лок недоступен: msvcrt не загружен")
    if sys.platform != "win32" and fcntl is None:
        raise RuntimeError("Файловый лок недоступен: fcntl не загружен")
    if lock_dir is None:
        from core import paths
        target_dir = Path(paths.STORAGE_ROOT)
    else:
        target_dir = Path(lock_dir)
    target_dir = target_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    lock_path = target_dir / lock_name

    sleep_step = max(0.02, float(poll_interval))
    if timeout is None and cancel_event is None:
        # Защита от вечного ожидания: без cancel_event пользователь не может прервать захват.
        timeout = 1800.0
    deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
    waited = False

    def _notify_wait() -> None:
        nonlocal waited
        if not waited:
            waited = True
            if on_wait is not None:
                try:
                    on_wait()
                except Exception:
                    pass

    def _check_cancel_or_timeout() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Задача отменена во время ожидания рендера")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Рендер занят другой задачей — время ожидания истекло")

    t_lock = _get_render_thread_lock(str(lock_path))
    t_acquired = False
    fd: int | None = None
    f_locked = False
    try:
        while True:
            _check_cancel_or_timeout()
            if t_lock.acquire(blocking=False):
                t_acquired = True
                break
            _notify_wait()
            time.sleep(sleep_step)

        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
        if sys.platform == "win32" and msvcrt is not None and os.fstat(fd).st_size == 0:
            os.write(fd, b"0")

        while True:
            _check_cancel_or_timeout()
            try:
                if sys.platform == "win32" and msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                f_locked = True
                break
            except OSError as exc:
                busy_errno = getattr(exc, "errno", None) in (
                    errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK,
                )
                busy_win = int(getattr(exc, "winerror", 0) or 0) in (5, 32, 33, 36)
                if not (busy_errno or busy_win):
                    raise
                _notify_wait()
                time.sleep(sleep_step)

        yield lock_path
    finally:
        if fd is not None:
            if f_locked:
                try:
                    if sys.platform == "win32" and msvcrt is not None:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        if t_acquired:
            t_lock.release()


def is_render_locked(
    lock_dir: Path | str | None = None,
    *,
    lock_name: str = ".render.lock",
) -> bool:
    """True, если рендер сейчас удерживается другим потоком/процессом."""
    try:
        with render_lock(
            lock_dir=lock_dir,
            timeout=0.05,
            poll_interval=0.02,
            lock_name=lock_name,
        ):
            return False
    except TimeoutError:
        return True

