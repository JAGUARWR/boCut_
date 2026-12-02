"""Точка входа: boCut — нарезка видео 9:16 с баннерами и субтитрами."""
from __future__ import annotations

import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent

# .env читается до импорта UI: ключи и пути должны быть в окружении заранее.
load_dotenv(PROJECT_ROOT / ".env")

from core import paths  # noqa: E402


def _log_exception(exc_type, exc_value, exc_tb) -> str:
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "app.log"
    details = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    logger = logging.getLogger("bocut.app")
    if not logger.handlers:
        handler = RotatingFileHandler(
            log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.ERROR)
    logger.error("Необработанная ошибка приложения:\n%s", details)
    return str(log_path)


def _show_error(title: str, message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk._default_root
        created = False
        if root is None:
            root = tk.Tk()
            root.withdraw()
            created = True
        messagebox.showerror(title, message)
        if created:
            root.destroy()
    except Exception:
        if sys.stderr:
            print(f"{title}: {message}", file=sys.stderr)


def main() -> None:
    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        log_path = _log_exception(exc_type, exc_value, exc_tb)
        _show_error(
            "boCut — ошибка приложения",
            f"{exc_value}\n\nПодробности записаны в:\n{log_path}",
        )

    sys.excepthook = handle_exception

    try:
        load_dotenv(PROJECT_ROOT / ".env", override=True)
        paths.configure()
        from ui.app import App

        app = App()

        def report_tk_error(exc_type, exc_value, exc_tb) -> None:
            handle_exception(exc_type, exc_value, exc_tb)

        app.report_callback_exception = report_tk_error
        app.mainloop()
    except paths.StorageError as exc:
        log_path = _log_exception(type(exc), exc, exc.__traceback__)
        _show_error(
            "boCut — хранилище недоступно",
            f"{exc}\n\nПодробности записаны в:\n{log_path}",
        )
        raise SystemExit(1)
    except Exception as exc:
        log_path = _log_exception(type(exc), exc, exc.__traceback__)
        _show_error(
            "boCut — ошибка запуска",
            f"Не удалось запустить приложение:\n{exc}\n\nЛог сохранён в:\n{log_path}",
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
