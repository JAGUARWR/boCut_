"""Нативное десктопное окно boCut Studio (pywebview + FastAPI + uvicorn)."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = (
    Path(sys.executable).resolve().parent
    if (getattr(sys, "frozen", False) or "__compiled__" in globals())
    else Path(__file__).resolve().parent.parent
)
if not (getattr(sys, "frozen", False) or "__compiled__" in globals()) and str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import paths, runtime, youtube_auth  # noqa: E402
from utils import env_file  # noqa: E402
from utils.diagnostics import SafeFormatter, sanitize_diagnostic_text  # noqa: E402

runtime.ensure_stdio()
if not runtime.is_ascii_path(Path.home()) or not runtime.is_ascii_path(runtime.user_data_dir()):
    _hf_ascii = runtime.ascii_cache_dir() / "hf"
    _hf_ascii.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(_hf_ascii))
    os.environ.setdefault("HF_HUB_CACHE", str(_hf_ascii))
load_dotenv(runtime.env_path(), override=True)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_APP_MUTEX_HANDLE: int | None = None


def _acquire_app_mutex() -> None:
    """Держит Windows mutex для Inno Setup AppMutex во время работы GUI."""
    global _APP_MUTEX_HANDLE
    if sys.platform != "win32" or _APP_MUTEX_HANDLE is not None:
        return
    try:
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, "boCutStudioAppMutex")
        if handle:
            _APP_MUTEX_HANDLE = int(handle)
    except Exception:
        _APP_MUTEX_HANDLE = None


def _release_app_mutex() -> None:
    global _APP_MUTEX_HANDLE
    if _APP_MUTEX_HANDLE is None:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(_APP_MUTEX_HANDLE))
    except Exception:
        pass
    _APP_MUTEX_HANDLE = None


def _enable_dpi_awareness() -> None:
    """Сообщает Windows, что окно само учитывает DPI (иначе рабочая область занижена)."""
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _get_work_area() -> tuple[int, int]:
    """Рабочая область основного монитора без панели задач (px), либо (0, 0)."""
    if not sys.platform.startswith("win"):
        return (0, 0)

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    _enable_dpi_awareness()
    rect = _RECT()
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x0030, 0, ctypes.byref(rect), 0  # SPI_GETWORKAREA
        )
    except Exception:
        return (0, 0)
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if not ok or width <= 0 or height <= 0:
        return (0, 0)
    return width, height


def fit_window_size(
    work_width: int,
    work_height: int,
    *,
    preferred: tuple[int, int] = (1440, 900),
    min_size: tuple[int, int] = (960, 600),
) -> tuple[int, int]:
    """Ограничивает окно 92% рабочей области и не даёт ему вылезти за экран."""
    if work_width <= 0 or work_height <= 0:
        return preferred
    max_width = max(320, int(work_width * 0.92))
    max_height = max(240, int(work_height * 0.92))
    min_width = min(min_size[0], max_width)
    min_height = min(min_size[1], max_height)
    width = max(min_width, min(preferred[0], max_width))
    height = max(min_height, min(preferred[1], max_height))
    return width, height


def _wait_health(
    port: int,
    api_token: str = "",
    timeout: float = 15.0,
    *,
    instance_id: str | None = None,
) -> bool:
    """Ждёт именно свой uvicorn: проверяет auth-токен и unique instance_id.

    На тот же localhost:port мог остаться чужой процесс (старый boCut,
    другой сервис). Без сверки instance_id WebView подключился бы к нему.
    """
    url = f"http://127.0.0.1:{port}/api/health"
    headers = {"X-API-Token": api_token} if api_token else {}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                if resp.status == 200:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    if not isinstance(data, dict) or data.get("ok") is not True:
                        time.sleep(0.15)
                        continue
                    if instance_id is not None:
                        if str(data.get("instance_id") or "") != str(instance_id):
                            time.sleep(0.15)
                            continue
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _has_webview2_runtime() -> bool:
    """Проверяет наличие Microsoft Edge WebView2 Runtime в реестре Windows."""
    if sys.platform != "win32":
        return True
    try:
        import winreg

        subkeys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        ]
        for root, path in subkeys:
            try:
                with winreg.OpenKey(root, path) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    if str(pv or "").strip():
                        return True
            except OSError:
                continue
    except Exception:
        return True
    return False


def _configure_webview2_env(software_render: bool) -> None:
    """Настраивает обход системного прокси для localhost и опциональный софтверный рендер WebView2."""
    for env_key in ("NO_PROXY", "no_proxy"):
        existing = [x.strip() for x in (os.environ.get(env_key) or "").split(",") if x.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in existing:
                existing.append(host)
        os.environ[env_key] = ",".join(existing)

    args = (os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS") or "").strip()
    extra: list[str] = [args] if args else []
    if "--proxy-bypass-list=" not in args:
        extra.append("--proxy-bypass-list=<-loopback>")
    if software_render:
        for flag in ("--disable-gpu", "--disable-gpu-compositing"):
            if flag not in args:
                extra.append(flag)
    if extra:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(extra).strip()


class StudioApi:
    """Мост нативных диалогов ОС для фронтенда (window.pywebview.api)."""

    def __init__(self) -> None:
        self._window = None

    def bind(self, window) -> None:
        self._window = window

    def pick_video(self) -> str | None:
        import webview

        if not self._window:
            return None
        dlg_type = getattr(getattr(webview, "FileDialog", None), "OPEN", 10)
        res = self._window.create_file_dialog(
            dlg_type,
            allow_multiple=False,
            file_types=("Видео (*.mp4;*.mkv;*.mov;*.webm;*.avi)", "Все файлы (*.*)"),
        )
        return str(res[0]) if res else None

    def pick_file(self, title: str = "Выберите файл") -> str | None:
        import webview

        if not self._window:
            return None
        dlg_type = getattr(getattr(webview, "FileDialog", None), "OPEN", 10)
        res = self._window.create_file_dialog(dlg_type, allow_multiple=False)
        return str(res[0]) if res else None

    def pick_folder(self) -> str | None:
        import webview

        if not self._window:
            return None
        dlg_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", 20)
        res = self._window.create_file_dialog(dlg_type)
        return str(res[0]) if res else None

    def reveal_file(self, path: str) -> bool:
        target = Path(path)
        if not target.exists():
            return False
        try:
            if target.is_dir():
                runtime.open_folder_native(target)
            else:
                runtime.reveal_file_native(target)
            return True
        except OSError:
            return False

    def open_youtube_login(self) -> dict:
        return launch_youtube_login_process()


def _extract_webview2_cookies(window) -> list[dict]:
    """Выгружает все куки из CoreWebView2.CookieManager в список словарей."""
    native = getattr(window, "native", None)
    browser = getattr(native, "browser", None) if native is not None else None
    wv = getattr(browser, "webview", None) if browser is not None else None
    if native is not None and wv is not None and getattr(wv, "CoreWebView2", None) is not None:
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2Cookie
            from System import Action, DateTimeOffset, Func, Type
            from System.Collections.Generic import List
            from System.Threading.Tasks import Task

            collected: list[dict] = []
            done = threading.Event()

            def _on_ready(task):
                raw_items = list(task.Result) if task and getattr(task, "Result", None) is not None else []

                def _read_on_ui():
                    try:
                        for c in raw_items:
                            exp_ts = 0
                            try:
                                if not getattr(c, "IsSession", False) and c.Expires.Year > 1970:
                                    exp_ts = max(0, int(DateTimeOffset(c.Expires).ToUnixTimeSeconds()))
                            except Exception:
                                exp_ts = 0
                            collected.append({
                                "name": str(c.Name),
                                "value": str(c.Value),
                                "domain": str(c.Domain),
                                "path": str(c.Path or "/"),
                                "secure": bool(c.IsSecure),
                                "httponly": bool(c.IsHttpOnly),
                                "expires": exp_ts,
                            })
                    finally:
                        done.set()

                if getattr(native, "InvokeRequired", False):
                    native.Invoke(Func[Type](_read_on_ui))
                else:
                    _read_on_ui()

            def _start_fetch():
                wv.CoreWebView2.CookieManager.GetCookiesAsync(None).ContinueWith(
                    Action[Task[List[CoreWebView2Cookie]]](_on_ready),
                    browser.syncContextTaskScheduler,
                )

            if getattr(native, "InvokeRequired", False):
                native.Invoke(Func[Type](_start_fetch))
                done.wait(timeout=6.0)
            else:
                from System.Windows.Forms import Application

                _start_fetch()
                deadline = time.monotonic() + 3.0
                while not done.is_set() and time.monotonic() < deadline:
                    Application.DoEvents()
                    time.sleep(0.025)
            if collected:
                return collected
        except Exception as exc:
            logging.getLogger("studio").warning("CookieManager fallback к window.get_cookies: %s", exc)

    # Универсальный fallback через API pywebview
    out: list[dict] = []
    try:
        for c in (window.get_cookies() or []):
            out.append({
                "name": getattr(c, "name", "") or (c.get("name") if isinstance(c, dict) else ""),
                "value": getattr(c, "value", "") or (c.get("value") if isinstance(c, dict) else ""),
                "domain": getattr(c, "domain", "") or (c.get("domain") if isinstance(c, dict) else ""),
                "path": getattr(c, "path", "/") or "/",
                "secure": bool(getattr(c, "secure", False)),
                "httponly": bool(getattr(c, "_rest", {}).get("HttpOnly", False)) if hasattr(c, "_rest") else False,
                "expires": int(getattr(c, "expires", 0) or 0),
            })
    except Exception:
        pass
    return out


def run_youtube_login_window() -> dict:
    """Открывает окно входа Google/YouTube и сохраняет Netscape youtube_cookies.txt."""
    import webview

    runtime.ensure_user_data_ready()
    profile_dir = runtime.yt_auth_profile_dir()
    profile_dir.mkdir(parents=True, exist_ok=True)
    cookies_out = runtime.youtube_cookies_path()
    result: dict = {"ok": False, "logged_in": False, "cookies_count": 0, "cookies_file": str(cookies_out)}
    saved_lock = threading.Lock()

    def _capture_and_save() -> bool:
        cookies = _extract_webview2_cookies(win)
        if not cookies:
            return False
        path, count, has_auth = youtube_auth.write_netscape_cookies(cookies, cookies_out)
        with saved_lock:
            result["cookies_count"] = count
            result["cookies_file"] = str(path)
            if has_auth:
                result["logged_in"] = True
                result["ok"] = True
        if has_auth:
            env_file.update_env_file({"YTDLP_COOKIES_FILE": str(path)}, env_path=runtime.env_path(), sync_environ=True)
        return has_auth

    win = webview.create_window(
        "Вход в YouTube — boCut",
        url=youtube_auth.YOUTUBE_LOGIN_URL,
        width=960,
        height=720,
        min_size=(640, 520),
        hidden=False,
        focus=True,
        background_color="#0D0F14",
    )
    stop_poll = threading.Event()
    capture_lock = threading.Lock()

    def _poll_loop() -> None:
        while not stop_poll.wait(1.5):
            try:
                if _capture_and_save():
                    break
            except Exception:
                pass

    def _on_loaded():
        try:
            if not capture_lock.acquire(blocking=False):
                return
            try:
                has_auth = _capture_and_save()
            finally:
                capture_lock.release()
            cur = str(win.get_current_url() or "").lower()
            if has_auth and "youtube.com" in cur and "accounts.google." not in cur:
                win.evaluate_js(
                    "(function(){if(document.getElementById('bocut-auth-ok'))return;"
                    "var b=document.createElement('div');b.id='bocut-auth-ok';"
                    "b.style='position:fixed;top:0;left:0;right:0;z-index:999999;background:#059669;color:#fff;"
                    "font:600 14px/40px sans-serif;text-align:center;box-shadow:0 2px 10px rgba(0,0,0,.4)';"
                    "b.textContent='✅ Вход в YouTube выполнен! Можно закрыть окно — boCut всё сохранил.';"
                    "document.body&&document.body.appendChild(b);})();"
                )
        except Exception:
            pass

    def _on_closing():
        stop_poll.set()
        try:
            with capture_lock:
                _capture_and_save()
        except Exception:
            pass

    win.events.loaded += _on_loaded
    win.events.closing += _on_closing
    threading.Thread(target=_poll_loop, daemon=True, name="yt-cookie-poll").start()
    icon = runtime.icon_path()
    try:
        webview.start(
            icon=str(icon) if icon.is_file() else None,
            storage_path=str(profile_dir),
            user_agent=youtube_auth.EDGE_DESKTOP_UA,
            private_mode=False,
        )
    finally:
        stop_poll.set()
    if not result.get("logged_in") and youtube_auth.has_youtube_auth_cookies(cookies_out):
        result["logged_in"] = True
        result["ok"] = True
        result["cookies_count"] = youtube_auth.count_netscape_cookies(cookies_out)
    return result


def _youtube_login_subprocess_kwargs() -> dict:
    """Скрывает консоль при python.exe, но оставляет видимым GUI-окно входа WebView2."""
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 1  # SW_SHOWNORMAL
    return {
        "creationflags": int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)),
        "startupinfo": si,
    }


def launch_youtube_login_process() -> dict:
    """Запускает изолированный процесс с окном входа YouTube (чтобы не конфликтовать с основным UI)."""
    runtime.ensure_user_data_ready()
    fd, tmp_name = tempfile.mkstemp(prefix="yt_login_", suffix=".json", dir=str(runtime.logs_dir()))
    os.close(fd)
    res_path = Path(tmp_name)
    try:
        if runtime.is_frozen():
            cmd = [sys.executable, "--youtube-login", "--result-file", str(res_path)]
            cwd = str(runtime.user_data_dir())
        else:
            cmd = [sys.executable, "-m", "studio.desktop", "--youtube-login", "--result-file", str(res_path)]
            cwd = str(PROJECT_ROOT)
        win_kw = _youtube_login_subprocess_kwargs()
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            creationflags=win_kw.get("creationflags", 0),
            startupinfo=win_kw.get("startupinfo"),
        )
        if res_path.is_file() and res_path.stat().st_size > 0:
            data = json.loads(res_path.read_text(encoding="utf-8"))
            load_dotenv(runtime.env_path(), override=True)
            data.setdefault("error", "")
            if not data.get("logged_in") and not data.get("error"):
                data["error"] = "Вход в YouTube не завершён — окно закрыто до авторизации."
            return data
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        return {
            "ok": False,
            "logged_in": False,
            "cookies_count": 0,
            "error": err_tail or f"Окно входа закрылось с кодом {proc.returncode}",
        }
    except Exception as exc:
        return {"ok": False, "logged_in": False, "cookies_count": 0, "error": str(exc)}
    finally:
        res_path.unlink(missing_ok=True)


def _setup_logging() -> Path:
    runtime.ensure_user_data_ready()
    logs_dir = runtime.logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "studio.log"
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(SafeFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
    return log_path


def _write_crash_log(tb_text: str) -> Path:
    logs_dir = runtime.logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    crash_path = logs_dir / "crash.log"
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    with crash_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n--- {stamp} (v{runtime.APP_VERSION}) ---\n{sanitize_diagnostic_text(tb_text)}\n")
    return crash_path


def _show_fatal(title: str, message: str) -> None:
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    print(f"{title}: {message}", file=sys.stderr)


def _run_self_test_runtime() -> dict:
    """Скрытый флаг --self-test-runtime: JSON-отчёт о нативных библиотеках внутри boCut.exe.

    Проверяет cv2 (CascadeClassifier/VideoCapture/circle/GaussianBlur + загрузку XML),
    рендер кадра залипалки ring_escape и импорт numpy/PIL/av/ctranslate2/faster_whisper/httpx.
    """
    import os

    report: dict = {
        "ok": False,
        "frozen": runtime.is_frozen(),
        "app_version": runtime.APP_VERSION,
        "checks": {},
    }
    checks: dict = report["checks"]
    try:
        import cv2
        import numpy as np

        report["cv2_version"] = cv2.__version__
        for attr in ("CascadeClassifier", "VideoCapture", "circle", "GaussianBlur"):
            checks[f"cv2.{attr}"] = hasattr(cv2, attr)
        xml = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        checks["cv2.cascade_xml_exists"] = os.path.isfile(xml)
        cascade = cv2.CascadeClassifier(xml)
        checks["cv2.cascade_loaded"] = not cascade.empty()
        frame = np.zeros((64, 64, 3), dtype=np.uint8)
        cv2.circle(frame, (32, 32), 8, (255, 255, 255), -1)
        blur = cv2.GaussianBlur(frame, (5, 5), 0)
        checks["cv2.ops"] = blur.shape == frame.shape
        checks["numpy.ndarray"] = hasattr(np, "ndarray")
    except Exception as exc:
        checks["cv2_error"] = f"{type(exc).__name__}: {exc}"

    try:
        from core import retention_bg

        sim = retention_bg._SIM_MAP["ring_escape"](64, 64, seed=42)
        frame = sim.step(1.0 / 30)
        checks["retention_ring_escape_frame"] = bool(
            frame is not None and frame.shape[0] > 0 and frame.shape[1] > 0
        )
    except Exception as exc:
        checks["retention_error"] = f"{type(exc).__name__}: {exc}"

    for mod, attr in (
        ("numpy", "ndarray"),
        ("PIL.Image", "Image"),
        ("av", "VideoFrame"),
        ("ctranslate2", "__version__"),
        ("faster_whisper", "WhisperModel"),
        ("httpx", "Client"),
    ):
        try:
            m = __import__(mod, fromlist=[attr])
            checks[f"import:{mod}"] = hasattr(m, attr)
        except Exception as exc:
            checks[f"import:{mod}"] = False
            checks[f"import_error:{mod}"] = f"{type(exc).__name__}: {exc}"

    report["ok"] = (
        all(v is True for v in checks.values() if isinstance(v, bool))
        and not any(k.endswith("_error") for k in checks)
    )
    return report


def _run_selftest() -> dict:
    """Диагностика окружения (dev и frozen): реальный вызов cv2 CascadeClassifier и YuNet.

    Используется smoke-тестом релизной сборки: boCut.exe --selftest --result-file <json>.
    """
    import cv2
    import numpy as np

    res: dict = {
        "ok": False,
        "frozen": runtime.is_frozen(),
        "app_version": runtime.APP_VERSION,
        "cv2_version": cv2.__version__,
    }
    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(cascade_path)
    if cascade.empty():
        raise RuntimeError(f"CascadeClassifier не загрузил {cascade_path}")
    gray = np.zeros((240, 320), dtype=np.uint8)
    cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
    res["cascade_ok"] = True
    model_path = runtime.models_dir() / "yunet.onnx"
    res["yunet_model"] = str(model_path)
    if not model_path.is_file():
        raise RuntimeError(f"Модель YuNet не найдена: {model_path}")
    detector = cv2.FaceDetectorYN.create(str(model_path), "", (320, 320), 0.6, 0.3, 5000)
    detector.setInputSize((320, 240))
    detector.detect(np.zeros((240, 320, 3), dtype=np.uint8))
    res["yunet_ok"] = True
    res["ok"] = True
    return res


def _run_doctor() -> int:
    """bocut doctor: статус cv2/ffmpeg/yt-dlp/faster_whisper/сети в терминале."""
    print("boCut Studio — диагностика (doctor)")
    ok_all = True
    try:
        import cv2

        cascade = cv2.CascadeClassifier(
            os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
        cv_ok = hasattr(cv2, "CascadeClassifier") and not cascade.empty()
        print(f"cv2.CascadeClassifier: {'OK' if cv_ok else 'FAIL'} (OpenCV {cv2.__version__})")
        ok_all = ok_all and cv_ok
    except Exception as exc:
        print(f"cv2.CascadeClassifier: FAIL ({exc})")
        ok_all = False
    for name in ("ffmpeg", "ffprobe", "yt-dlp", "deno"):
        path = runtime.find_binary(name)
        print(f"{name}: {'OK' if path else 'FAIL'}" + (f" ({path})" if path else ""))
        ok_all = ok_all and bool(path)
    try:
        import faster_whisper

        fw_ok = hasattr(faster_whisper, "WhisperModel")
        print(f"faster_whisper: {'OK' if fw_ok else 'FAIL'}")
        ok_all = ok_all and fw_ok
    except Exception as exc:
        print(f"faster_whisper: FAIL ({exc})")
        ok_all = False
    try:
        from core import network

        proxy = network.resolve_active_proxy()
        print(f"network: OK (прокси: {proxy or 'нет/напрямую'})")
    except Exception as exc:
        print(f"network: FAIL ({exc})")
        ok_all = False
    print(f"Итог: {'OK' if ok_all else 'ЕСТЬ ПРОБЛЕМЫ'}")
    return 0 if ok_all else 1


def main() -> None:
    if "--run-e5-worker" in sys.argv[1:]:
        # Изолированный E5-воркер: не импортируем webview/uvicorn и не
        # открываем второе окно GUI в PyInstaller-сборке.
        from core.e5_worker import main as run_e5_worker

        raise SystemExit(run_e5_worker())

    if "--doctor" in sys.argv[1:]:
        raise SystemExit(_run_doctor())

    if "--self-test-runtime" in sys.argv[1:]:
        out_file: Path | None = None
        if "--result-file" in sys.argv:
            idx = sys.argv.index("--result-file")
            if idx + 1 < len(sys.argv):
                out_file = Path(sys.argv[idx + 1])
        try:
            report = _run_self_test_runtime()
        except Exception as exc:
            report = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        if out_file is not None:
            out_file.write_text(payload, encoding="utf-8")
        print(payload)
        raise SystemExit(0 if report.get("ok") else 1)

    if "--selftest" in sys.argv[1:]:
        out_file: Path | None = None
        if "--result-file" in sys.argv:
            idx = sys.argv.index("--result-file")
            if idx + 1 < len(sys.argv):
                out_file = Path(sys.argv[idx + 1])
        res: dict = {"ok": False}
        try:
            res = _run_selftest()
        except Exception as exc:
            res["error"] = f"{type(exc).__name__}: {exc}"
            res["traceback"] = traceback.format_exc()
        payload = json.dumps(res, ensure_ascii=False)
        if out_file is not None:
            out_file.write_text(payload, encoding="utf-8")
        else:
            print(payload)
        raise SystemExit(0 if res.get("ok") else 1)

    if "--youtube-login" in sys.argv[1:]:
        out_file: Path | None = None
        if "--result-file" in sys.argv:
            idx = sys.argv.index("--result-file")
            if idx + 1 < len(sys.argv):
                out_file = Path(sys.argv[idx + 1])
        res = {"ok": False, "logged_in": False, "cookies_count": 0}
        try:
            res = run_youtube_login_window()
        except Exception as exc:
            tb = traceback.format_exc()
            _write_crash_log(tb)
            res["error"] = str(exc)
        if out_file is not None:
            out_file.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        return

    if "--run-bot" in sys.argv[1:]:
        from bot.main import main as run_bot_main

        try:
            run_bot_main()
        except Exception as exc:
            tb = traceback.format_exc()
            crash_path = _write_crash_log(tb)
            _show_fatal("boCut Bot — ошибка", f"{exc}\n\nПодробности в:\n{crash_path}")
            raise SystemExit(1)
        return

    log_path = _setup_logging()
    _acquire_app_mutex()
    try:
        runtime.ensure_user_data_ready()
        if not _has_webview2_runtime():
            _show_fatal(
                "boCut Studio — требуется WebView2",
                "Не найден Microsoft Edge WebView2 Runtime.\n\n"
                "Скачайте и установите Evergreen Bootstrapper по ссылке:\n"
                "https://developer.microsoft.com/en-us/microsoft-edge/webview2/\n\n"
                "После установки перезапустите boCut Studio.",
            )
            raise SystemExit(1)

        boot_marker = runtime.user_data_dir() / "ui_boot_pending"
        software_render = (
            "--software-render" in sys.argv[1:]
            or (os.environ.get("BOCUT_SOFTWARE_RENDER") or "").strip() == "1"
            or boot_marker.is_file()
        )
        if boot_marker.is_file():
            logging.getLogger("studio").warning(
                "Обнаружен незавершённый прошлый запуск UI (ui_boot_pending) — включаю софтверный рендер WebView2"
            )
        _configure_webview2_env(software_render=software_render)

        import uvicorn
        import webview

        from studio.server.app import create_app

        load_dotenv(runtime.env_path(), override=True)
        paths.configure()
        api_token = (os.environ.get("BOCUT_API_TOKEN") or "").strip() or secrets.token_urlsafe(32)
        os.environ["BOCUT_API_TOKEN"] = api_token
        instance_id = secrets.token_urlsafe(16)
        os.environ["BOCUT_INSTANCE_ID"] = instance_id
        env_port = (os.environ.get("STUDIO_PORT") or "").strip()
        port = int(env_port) if env_port.isdigit() and int(env_port) > 0 else _free_port()
        fastapi_app = create_app(
            api_token=api_token,
            server_port=port,
            instance_id=instance_id,
        )
        config = uvicorn.Config(
            fastapi_app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
        )
        server = uvicorn.Server(config)
        server_error: list[BaseException] = []

        def _serve() -> None:
            try:
                server.run()
            except BaseException as exc:
                server_error.append(exc)
                logging.getLogger("studio").exception("Ошибка запуска uvicorn: %s", exc)

        thread = threading.Thread(target=_serve, daemon=True, name="studio-uvicorn")
        thread.start()

        deadline = time.monotonic() + 25.0
        ready = False
        while time.monotonic() < deadline:
            if server_error:
                raise RuntimeError(f"Ошибка веб-сервера boCut Studio: {server_error[0]}") from server_error[0]
            if _wait_health(
                port,
                api_token=api_token,
                timeout=0.5,
                instance_id=instance_id,
            ):
                ready = True
                break
        if not ready:
            raise RuntimeError("Локальный сервер boCut Studio не ответил вовремя")
        logging.getLogger("studio").info("boCut Studio API запущен на http://127.0.0.1:%d/", port)

        dev_url = (os.environ.get("STUDIO_DEV_URL") or "").strip()
        base_url = dev_url or f"http://127.0.0.1:{port}/"
        base_clean = base_url.split("#", 1)[0]
        target_url = f"{base_clean}#token={api_token}"
        js_api = StudioApi()
        icon = runtime.icon_path()

        work_w, work_h = _get_work_area()
        win_w, win_h = fit_window_size(work_w, work_h)
        window = webview.create_window(
            f"boCut Studio v{runtime.APP_VERSION}",
            url=target_url,
            js_api=js_api,
            width=win_w,
            height=win_h,
            min_size=(min(960, win_w), min(600, win_h)),
            background_color="#09090B",
        )
        js_api.bind(window)

        def _shutdown_services() -> None:
            """Штатно останавливает фоновые сервисы, worker и БД перед выходом."""
            state = fastapi_app.state
            shutdown = getattr(state, "shutdown_services", None)
            if callable(shutdown):
                shutdown()
                return
            # Совместимость с более ранним сервером без общего обработчика.
            poller_obj = getattr(state, "streamer_poller", None)
            if poller_obj is not None and hasattr(poller_obj, "stop"):
                try:
                    poller_obj.stop()
                except Exception:
                    pass
            exporter = getattr(state, "tg_exporter", None)
            if exporter is not None and hasattr(exporter, "stop_all"):
                try:
                    exporter.stop_all(timeout=3.0)
                except Exception:
                    pass
            try:
                from studio.server import media_loader

                media_loader.stop_all_downloads(wait_timeout=3.0)
            except Exception:
                pass
            jobs_mgr = getattr(state, "jobs", None)
            if jobs_mgr is not None and hasattr(jobs_mgr, "stop_all_active_processes"):
                try:
                    jobs_mgr.stop_all_active_processes()
                except Exception:
                    pass
            if jobs_mgr is not None and hasattr(jobs_mgr, "stop"):
                try:
                    stop_fn = jobs_mgr.stop
                    if callable(stop_fn):
                        stop_fn(timeout=5.0)
                except Exception:
                    pass
            bot_proc = getattr(state, "bot_proc", None)
            if bot_proc is not None and bot_proc.poll() is None:
                try:
                    bot_proc.terminate()
                    try:
                        bot_proc.wait(timeout=3.0)
                    except Exception:
                        bot_proc.kill()
                except Exception:
                    pass
            db_obj = getattr(state, "db", None)
            if db_obj is not None:
                try:
                    if hasattr(db_obj, "checkpoint"):
                        db_obj.checkpoint("TRUNCATE")
                    elif hasattr(db_obj, "close"):
                        db_obj.close()
                except Exception:
                    pass

        def _shutdown_for_update() -> None:
            """Снимает окно/иконку, останавливает дочерние процессы и сервер."""
            _shutdown_services()
            server.should_exit = True
            try:
                window.destroy()
            except Exception:
                pass
            _release_app_mutex()

        fastapi_app.state.shutdown_cb = _shutdown_for_update
        try:
            boot_marker.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")
        except Exception:
            pass

        def _on_loaded() -> None:
            try:
                boot_marker.unlink(missing_ok=True)
            except Exception:
                pass

        try:
            window.events.loaded += _on_loaded
        except Exception:
            boot_marker.unlink(missing_ok=True)

        try:
            webview.start(icon=str(icon) if icon.is_file() else None)
        finally:
            server.should_exit = True
            _shutdown_services()
            _release_app_mutex()
    except Exception as exc:
        tb = traceback.format_exc()
        logging.getLogger("studio").error("Критическая ошибка Studio:\n%s", tb)
        crash_path = _write_crash_log(tb)
        _show_fatal("boCut Studio — ошибка", f"{exc}\n\nЛоги:\n{crash_path}\n{log_path}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
