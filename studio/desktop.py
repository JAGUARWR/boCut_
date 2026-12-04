"""Нативное десктопное окно boCut Studio (pywebview + FastAPI + uvicorn)."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import paths, runtime, youtube_auth  # noqa: E402
from utils import env_file  # noqa: E402

runtime.ensure_stdio()
load_dotenv(runtime.env_path(), override=True)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(port: int, timeout: float = 15.0) -> bool:
    url = f"http://127.0.0.1:{port}/api/ping"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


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
        if sys.platform.startswith("win"):
            subprocess.Popen(
                ["explorer", f"/select,{target}"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
        return True

    def open_youtube_login(self) -> dict:
        return launch_youtube_login_process()


def _extract_webview2_cookies(window) -> list[dict]:
    """Выгружает все куки из CoreWebView2.CookieManager в список словарей."""
    native = getattr(window, "native", None)
    browser = getattr(native, "browser", None) if native is not None else None
    wv = getattr(browser, "webview", None) if browser is not None else None
    if native is not None and wv is not None and getattr(wv, "CoreWebView2", None) is not None:
        try:
            from System import Action, DateTimeOffset, Func, Type
            from System.Collections.Generic import List
            from System.Threading.Tasks import Task
            from Microsoft.Web.WebView2.Core import CoreWebView2Cookie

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

                native.Invoke(Func[Type](_read_on_ui))

            def _start_fetch():
                wv.CoreWebView2.CookieManager.GetCookiesAsync(None).ContinueWith(
                    Action[Task[List[CoreWebView2Cookie]]](_on_ready),
                    browser.syncContextTaskScheduler,
                )

            native.Invoke(Func[Type](_start_fetch))
            done.wait(timeout=6.0)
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
        background_color="#0D0F14",
    )

    def _on_loaded():
        try:
            cur = str(win.get_current_url() or "").lower()
            if "youtube.com" in cur and "accounts.google." not in cur:
                if _capture_and_save():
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
        try:
            _capture_and_save()
        except Exception:
            pass

    win.events.loaded += _on_loaded
    win.events.closing += _on_closing
    icon = runtime.icon_path()
    webview.start(
        icon=str(icon) if icon.is_file() else None,
        storage_path=str(profile_dir),
        user_agent=youtube_auth.EDGE_DESKTOP_UA,
        private_mode=False,
    )
    return result


def launch_youtube_login_process() -> dict:
    """Запускает изолированный процесс с окном входа YouTube (чтобы не конфликтовать с основным UI)."""
    from utils.system_check import CREATE_NO_WINDOW

    runtime.ensure_user_data_ready()
    fd, tmp_name = tempfile.mkstemp(prefix="yt_login_", suffix=".json", dir=str(runtime.logs_dir()))
    os.close(fd)
    res_path = Path(tmp_name)
    try:
        if runtime.is_frozen():
            cmd = [sys.executable, "--youtube-login", "--result-file", str(res_path)]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "--youtube-login", "--result-file", str(res_path)]
        subprocess.run(cmd, timeout=600, **runtime.subprocess_hidden_kwargs())
        if res_path.is_file() and res_path.stat().st_size > 0:
            data = json.loads(res_path.read_text(encoding="utf-8"))
            load_dotenv(runtime.env_path(), override=True)
            return data
    except Exception as exc:
        return {"ok": False, "logged_in": False, "cookies_count": 0, "error": str(exc)}
    finally:
        res_path.unlink(missing_ok=True)
    return {"ok": False, "logged_in": False, "cookies_count": 0}


def _setup_logging() -> Path:
    runtime.ensure_user_data_ready()
    logs_dir = runtime.logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "studio.log"
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
    return log_path


def _write_crash_log(tb_text: str) -> Path:
    logs_dir = runtime.logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    crash_path = logs_dir / "crash.log"
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with crash_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n--- {stamp} (v{runtime.APP_VERSION}) ---\n{tb_text}\n")
    return crash_path


def _show_fatal(title: str, message: str) -> None:
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    print(f"{title}: {message}", file=sys.stderr)


def main() -> None:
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
    try:
        import uvicorn
        import webview

        from studio.server.app import create_app

        runtime.ensure_user_data_ready()
        load_dotenv(runtime.env_path(), override=True)
        paths.configure()
        fastapi_app = create_app()
        env_port = (os.environ.get("STUDIO_PORT") or "").strip()
        port = int(env_port) if env_port.isdigit() and int(env_port) > 0 else _free_port()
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
            if _wait_health(port, timeout=0.5):
                ready = True
                break
        if not ready:
            raise RuntimeError("Локальный сервер boCut Studio не ответил вовремя")
        logging.getLogger("studio").info("boCut Studio API запущен на http://127.0.0.1:%d/", port)

        dev_url = (os.environ.get("STUDIO_DEV_URL") or "").strip()
        target_url = dev_url or f"http://127.0.0.1:{port}/"
        js_api = StudioApi()
        icon = runtime.icon_path()

        window = webview.create_window(
            f"boCut Studio v{runtime.APP_VERSION}",
            url=target_url,
            js_api=js_api,
            width=1440,
            height=900,
            min_size=(1160, 740),
            background_color="#0D0F14",
        )
        js_api.bind(window)
        try:
            webview.start(icon=str(icon) if icon.is_file() else None)
        finally:
            server.should_exit = True
            bot_proc = getattr(fastapi_app.state, "bot_proc", None)
            if bot_proc is not None and bot_proc.poll() is None:
                bot_proc.terminate()
    except Exception as exc:
        tb = traceback.format_exc()
        logging.getLogger("studio").error("Критическая ошибка Studio:\n%s", tb)
        crash_path = _write_crash_log(tb)
        _show_fatal("boCut Studio — ошибка", f"{exc}\n\nЛоги:\n{crash_path}\n{log_path}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
