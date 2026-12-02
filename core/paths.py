"""Единый конфиг хранения тяжёлых файлов: видео, temp, рендер, кэш Whisper.

STORAGE_ROOT (например D:\\clips_data) уводит загрузки/рендер/кэши с
системного SSD; код проекта остаётся на месте. Пустой STORAGE_ROOT =
старое поведение (папки внутри проекта). Читает os.environ после load_dotenv.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from utils.system_check import PROJECT_ROOT


class StorageError(RuntimeError):
    pass


STORAGE_ROOT = Path(os.environ.get("STORAGE_ROOT") or str(PROJECT_ROOT))
TEMP_DIR = Path(os.environ.get("TEMP_DIR") or str(STORAGE_ROOT / "temp"))
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR") or str(STORAGE_ROOT / "output"))
MODELS_CACHE_DIR = Path(os.environ.get("MODELS_CACHE_DIR") or str(STORAGE_ROOT / "models_cache"))
try:
    MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB") or 3)
except ValueError:
    MIN_FREE_GB = 3.0


def _refresh() -> None:
    """Перечитывает env: модуль могли импортировать до load_dotenv."""
    global STORAGE_ROOT, TEMP_DIR, OUTPUT_DIR, MODELS_CACHE_DIR, MIN_FREE_GB
    STORAGE_ROOT = Path(os.environ.get("STORAGE_ROOT") or str(PROJECT_ROOT))
    TEMP_DIR = Path(os.environ.get("TEMP_DIR") or str(STORAGE_ROOT / "temp"))
    OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR") or str(STORAGE_ROOT / "output"))
    MODELS_CACHE_DIR = Path(os.environ.get("MODELS_CACHE_DIR") or str(STORAGE_ROOT / "models_cache"))
    try:
        MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB") or 3)
    except ValueError:
        MIN_FREE_GB = 3.0


def configure() -> None:
    """Создаёт каталоги хранения и уводит переменные окружения с диска C:.

    Вызывать после load_dotenv и ДО импорта faster_whisper/yt-dlp-вызовов.
    Отключённый диск - понятная ошибка сразу, а не посреди рендера.
    """
    _refresh()
    for directory in (STORAGE_ROOT, TEMP_DIR, OUTPUT_DIR, MODELS_CACHE_DIR):
        if directory.drive:
            drive_root = Path(directory.drive + "/")
            if not drive_root.exists():
                raise StorageError(
                    f"Диск {directory.drive} недоступен (STORAGE_ROOT={STORAGE_ROOT}). "
                    "Подключите диск хранения или поправьте STORAGE_ROOT в .env.")
        directory.mkdir(parents=True, exist_ok=True)
    # Whisper/HuggingFace и любые tempfile/yt-dlp процесса пишут на HDD.
    os.environ["HF_HOME"] = str(MODELS_CACHE_DIR)
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(MODELS_CACHE_DIR)
    os.environ["TMP"] = str(TEMP_DIR)
    os.environ["TEMP"] = str(TEMP_DIR)


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / (1024 ** 3)


def check_free_space(min_gb: float | None = None) -> list[str]:
    """Проблемы с местом на дисках TEMP/OUTPUT; пустой список = можно стартовать."""
    limit = MIN_FREE_GB if min_gb is None else min_gb
    problems = []
    for label, directory in (("TEMP_DIR", TEMP_DIR), ("OUTPUT_DIR", OUTPUT_DIR)):
        try:
            free = free_gb(directory)
        except OSError as exc:
            problems.append(f"{label} ({directory}) недоступен: {exc}")
            continue
        if free < limit:
            problems.append(
                f"На диске с {label} ({directory.drive or '?'}) свободно "
                f"{free:.1f} ГБ < {limit:.0f} ГБ.")
    return problems
