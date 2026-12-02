"""Нативное десктопное окно boCut Studio (pywebview + FastAPI + uvicorn)."""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env", override=True)

from core import paths  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(port: int, timeout: float = 15.0) -> bool:
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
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
            subprocess.Popen(["explorer", f"/select,{target}"])
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
        return True


def _setup_logging() -> Path:
    logs_dir = PROJECT_ROOT / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "studio.log"
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        root.addHandler(handler)
    return log_path


def _show_fatal(title: str, message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        print(f"{title}: {message}", file=sys.stderr)


def main() -> None:
    log_path = _setup_logging()
    try:
        import uvicorn
        import webview

        from studio.server.app import create_app

        paths.configure()
        fastapi_app = create_app()
        port = _free_port()
        config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True, name="studio-uvicorn")
        thread.start()

        if not _wait_health(port, timeout=15.0):
            raise RuntimeError("Локальный сервер boCut Studio не ответил вовремя")

        dev_url = (os.environ.get("STUDIO_DEV_URL") or "").strip()
        target_url = dev_url or f"http://127.0.0.1:{port}/"
        js_api = StudioApi()
        icon_path = PROJECT_ROOT / "assets" / "icon.ico"

        window = webview.create_window(
            "boCut Studio",
            url=target_url,
            js_api=js_api,
            width=1440,
            height=900,
            min_size=(1160, 740),
            background_color="#0D0F14",
        )
        js_api.bind(window)
        try:
            webview.start(icon=str(icon_path) if icon_path.is_file() else None)
        finally:
            server.should_exit = True
            bot_proc = getattr(fastapi_app.state, "bot_proc", None)
            if bot_proc is not None and bot_proc.poll() is None:
                bot_proc.terminate()
    except Exception as exc:
        logging.getLogger("studio").error("Критическая ошибка Studio:\n%s", traceback.format_exc())
        _show_fatal("boCut Studio — ошибка", f"{exc}\n\nПодробности в:\n{log_path}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
