"""Единый конфиг хранения тяжёлых файлов: видео, temp, рендер, кэш Whisper, баннеры и проекты.

STORAGE_ROOT (например D:\\clips_data) уводит загрузки/рендер/кэши с
системного SSD; код проекта остаётся на месте. Пустой STORAGE_ROOT =
старое поведение (папки внутри проекта). Читает os.environ после load_dotenv.
"""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from core import runtime
from core.fs_utils import safe_unlink

PROJECT_ROOT = runtime.app_dir()

BANNER_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov",
})

RETENTION_EXTENSIONS = frozenset({
    ".mp4", ".mov", ".mkv", ".webm",
})

MUSIC_EXTENSIONS = frozenset({
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac",
})

_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_EMOJI_RE = re.compile(
    r"[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\ufe0e\ufe0f\u200d]+"
)
_WIN_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


class StorageError(RuntimeError):
    pass


STORAGE_ROOT = runtime.default_storage_root()
TEMP_DIR = Path(runtime.clean_path_str(os.environ.get("TEMP_DIR")) or str(STORAGE_ROOT / "temp"))
OUTPUT_DIR = Path(runtime.clean_path_str(os.environ.get("OUTPUT_DIR")) or str(STORAGE_ROOT / "output"))
MODELS_CACHE_DIR = Path(runtime.clean_path_str(os.environ.get("MODELS_CACHE_DIR")) or str(STORAGE_ROOT / "models_cache"))
try:
    MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB") or 3)
except ValueError:
    MIN_FREE_GB = 3.0


def _refresh() -> None:
    """Перечитывает env: модуль могли импортировать до load_dotenv."""
    global STORAGE_ROOT, TEMP_DIR, OUTPUT_DIR, MODELS_CACHE_DIR, MIN_FREE_GB
    STORAGE_ROOT = runtime.default_storage_root()
    TEMP_DIR = Path(runtime.clean_path_str(os.environ.get("TEMP_DIR")) or str(STORAGE_ROOT / "temp"))
    OUTPUT_DIR = Path(runtime.clean_path_str(os.environ.get("OUTPUT_DIR")) or str(STORAGE_ROOT / "output"))
    MODELS_CACHE_DIR = Path(runtime.clean_path_str(os.environ.get("MODELS_CACHE_DIR")) or str(STORAGE_ROOT / "models_cache"))
    try:
        MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB") or 3)
    except ValueError:
        MIN_FREE_GB = 3.0


def configure() -> None:
    """Создаёт каталоги хранения и уводит переменные окружения с диска C:.

    Вызывать после load_dotenv и ДО импорта faster_whisper/yt-dlp-вызовов.
    Отключённый диск - понятная ошибка сразу, а не посреди рендера.
    """
    runtime.ensure_user_data_ready()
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
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")
    os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "60")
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


# ------------------------------------------------------------------ баннеры
def primary_banners_dir() -> Path:
    """Основная writable-папка баннеров (dev: assets/banners, frozen: USER_DATA_DIR/banners)."""
    bdir = runtime.banners_dir()
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def banner_search_dirs() -> list[Path]:
    """Порядок сканирования баннеров: USER_DATA_DIR/banners (+ APP_DIR/assets/banners в frozen)."""
    dirs: list[Path] = []
    primary = runtime.banners_dir()
    dirs.append(primary)
    app_banners = runtime.bundle_dir() / "assets" / "banners"
    if not app_banners.exists():
        app_banners = runtime.app_dir() / "assets" / "banners"
    try:
        same = primary.resolve() == app_banners.resolve()
    except OSError:
        same = str(primary) == str(app_banners)
    if not same and app_banners.is_dir():
        dirs.append(app_banners)
    return dirs


def scan_banners() -> list[dict]:
    """Динамически сканирует папки баннеров с диска (без кэширования)."""
    seen: set[str] = set()
    items: list[dict] = []
    for folder in banner_search_dirs():
        if not folder.is_dir():
            continue
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for p in entries:
            if not p.is_file() or p.suffix.lower() not in BANNER_EXTENSIONS:
                continue
            key = p.name.lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                size = int(p.stat().st_size)
            except OSError:
                size = 0
            items.append({
                "name": p.name,
                "ext": p.suffix.lower().lstrip("."),
                "size": size,
                "path": str(p),
                "url": f"/api/media/banner/{quote(p.name)}",
            })
    items.sort(key=lambda it: it["name"].lower())
    return items


def resolve_banner_file(name: str) -> Path | None:
    """Находит файл баннера по имени в папках баннеров или по прямому пути."""
    raw = (name or "").strip()
    if not raw:
        return None
    direct = Path(raw)
    if direct.is_file() and direct.suffix.lower() in BANNER_EXTENSIONS:
        return direct
    safe_name = direct.name
    if not safe_name:
        return None
    for folder in banner_search_dirs():
        cand = folder / safe_name
        if cand.is_file() and cand.suffix.lower() in BANNER_EXTENSIONS:
            return cand
    return None


def save_uploaded_banner(original_name: str, data: bytes) -> Path:
    """Проверяет расширение, санитизирует имя и сохраняет баннер в основную папку."""
    if not data:
        raise ValueError("Файл баннера пуст")
    raw_name = Path((original_name or "").replace("\\", "/")).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in BANNER_EXTENSIONS:
        allowed = ", ".join(sorted(BANNER_EXTENSIONS))
        raise ValueError(f"Неподдерживаемый формат файла '{suffix or '?'}'. Разрешены: {allowed}")
    stem = sanitize_windows_name(Path(raw_name).stem, max_len=55, fallback="banner")
    dest_dir = primary_banners_dir()
    candidate = dest_dir / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    candidate.write_bytes(data)
    return candidate


# ----------------------------------------------------------- залипалки (full_retention)
def retentions_dir() -> Path:
    return runtime.retentions_dir()


def scan_retentions() -> list[dict]:
    """Возвращает список загруженных видео-залипалок."""
    folder = retentions_dir()
    items: list[dict] = []
    if not folder.is_dir():
        return items
    try:
        entries = sorted(folder.iterdir(), key=lambda x: x.name.lower())
    except OSError:
        return items
    for p in entries:
        try:
            if not p.is_file() or p.suffix.lower() not in RETENTION_EXTENSIONS:
                continue
            size = p.stat().st_size
        except OSError:
            continue
        items.append({
            "name": p.name,
            "ext": p.suffix.lower().lstrip("."),
            "size": size,
            "path": str(p),
            "url": f"/api/retentions/{p.name}",
        })
    return items


def resolve_retention_path(name_or_path: str) -> Path | None:
    """Безопасно находит файл залипалки по имени или пути.

    Аудит M-7: абсолютный путь принимается ТОЛЬКО внутри retentions_dir.
    Раньше любой существующий абсолютный путь возвращался до проверки песочницы,
    что позволяло читать произвольные файлы через /api/retentions/<name>.
    """
    raw = str(name_or_path or "").strip()
    if not raw or raw.lower() == "random":
        return None
    base = retentions_dir().resolve()
    direct = Path(raw)
    if direct.is_absolute():
        try:
            resolved = direct.resolve()
            if resolved.is_relative_to(base) and resolved.is_file() and resolved.suffix.lower() in RETENTION_EXTENSIONS:
                return resolved
        except OSError:
            return None
        return None
    safe_name = Path(raw.replace("\\", "/")).name
    if not safe_name:
        return None
    cand = (base / safe_name).resolve()
    try:
        if cand.is_relative_to(base) and cand.is_file() and cand.suffix.lower() in RETENTION_EXTENSIONS:
            return cand
    except OSError:
        return None
    return None


def save_uploaded_retention(original_name: str, data: bytes) -> Path:
    """Проверяет расширение, санитизирует имя и сохраняет видео-залипалку."""
    if not data:
        raise ValueError("Файл залипалки пуст")
    raw_name = Path((original_name or "").replace("\\", "/")).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in RETENTION_EXTENSIONS:
        allowed = ", ".join(sorted(RETENTION_EXTENSIONS))
        raise ValueError(f"Неподдерживаемый формат файла '{suffix or '?'}'. Разрешены: {allowed}")
    stem = sanitize_windows_name(Path(raw_name).stem, max_len=55, fallback="retention")
    dest_dir = retentions_dir()
    candidate = dest_dir / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    candidate.write_bytes(data)
    return candidate


def save_uploaded_banner_file(tmp_path: Path, original_name: str) -> Path:
    """Переносит уже проверенный временный файл баннера в папку баннеров с уникальным именем."""
    src = Path(tmp_path)
    if not src.is_file() or src.stat().st_size <= 0:
        raise ValueError("Пустой файл баннера")
    raw_name = Path((original_name or "").replace("\\", "/")).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in BANNER_EXTENSIONS:
        allowed = ", ".join(sorted(BANNER_EXTENSIONS))
        raise ValueError(
            f"Недопустимый формат баннера '{suffix or '?'}'. Допустимо: {allowed}"
        )
    stem = sanitize_windows_name(Path(raw_name).stem, max_len=55, fallback="banner")
    dest_dir = primary_banners_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    shutil.move(str(src), str(candidate))
    return candidate


def save_uploaded_retention_file(tmp_path: Path, original_name: str) -> Path:
    """Переносит уже проверенный временный файл залипалки в retentions_dir."""
    src = Path(tmp_path)
    if not src.is_file() or src.stat().st_size <= 0:
        raise ValueError("Пустой файл залипалки")
    raw_name = Path((original_name or "").replace("\\", "/")).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in RETENTION_EXTENSIONS:
        allowed = ", ".join(sorted(RETENTION_EXTENSIONS))
        raise ValueError(
            f"Недопустимый формат залипалки '{suffix or '?'}'. Допустимо: {allowed}"
        )
    stem = sanitize_windows_name(Path(raw_name).stem, max_len=55, fallback="retention")
    dest_dir = retentions_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    shutil.move(str(src), str(candidate))
    return candidate


def delete_retention(filename: str) -> bool:
    """Удаляет загруженную залипалку из retentions_dir."""
    safe_name = Path(str(filename or "").replace("\\", "/")).name
    if not safe_name:
        return False
    base = retentions_dir().resolve()
    cand = (base / safe_name).resolve()
    try:
        if cand.is_relative_to(base) and cand.is_file() and cand.suffix.lower() in RETENTION_EXTENSIONS:
            cand.unlink()
            return True
    except OSError:
        return False
    return False


def unique_retention_output_path(name: str | None, *, fallback: str = "retention") -> Path:
    """Готовит уникальный путь MP4 в retentions_dir для сгенерированной залипалки.

    Имя санитизируется как Windows-имя файла; расширение всегда .mp4.
    """
    raw = Path(str(name or "").replace("\\", "/")).name
    stem = sanitize_windows_name(Path(raw).stem if raw else "", max_len=55, fallback=fallback)
    dest_dir = retentions_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / f"{stem}.mp4"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}).mp4"
        n += 1
    return candidate


# ------------------------------------------------------------- фоновая музыка
def music_dir() -> Path:
    """Постоянная папка пользовательских музыкальных треков DATA_DIR/music."""
    folder = runtime.user_data_dir() / "music"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def validate_music_filename(filename: str) -> str:
    """Проверяет, что имя трека — только basename с допустимым аудио-расширением."""
    raw = str(filename or "").strip()
    if not raw or raw in (".", "..") or any(ord(c) < 32 for c in raw):
        raise ValueError("Некорректное имя музыкального файла.")
    if "/" in raw or "\\" in raw or ":" in raw or ".." in raw or Path(raw).name != raw:
        raise ValueError("Имя трека не должно содержать путь или '..'.")
    suffix = Path(raw).suffix.lower()
    if suffix not in MUSIC_EXTENSIONS:
        allowed = ", ".join(sorted(MUSIC_EXTENSIONS))
        raise ValueError(f"Неподдерживаемый формат аудио '{suffix or '?'}'. Разрешены: {allowed}")
    return raw


def resolve_music_path(name_or_path: str, *, must_exist: bool = True) -> Path | None:
    """Безопасно находит трек в music_dir по имени (абсолютный путь — только внутри music_dir)."""
    raw = str(name_or_path or "").strip()
    if not raw:
        return None
    suffix = Path(raw.replace("\\", "/")).suffix.lower()
    if suffix not in MUSIC_EXTENSIONS:
        return None
    p = Path(raw)
    base = music_dir().resolve()
    try:
        if p.is_absolute():
            cand = p.resolve()
            if not cand.is_relative_to(base):
                return None
            if cand.suffix.lower() not in MUSIC_EXTENSIONS:
                return None
            if not cand.is_file():
                return None
            return cand
        safe = validate_music_filename(raw)
        cand = (base / safe).resolve()
        if not cand.is_relative_to(base):
            return None
        if must_exist and not cand.is_file():
            return None
        return cand
    except (OSError, ValueError):
        return None


def scan_music(ffprobe: str | None = None) -> list[dict]:
    """Список загруженных музыкальных треков с длительностью (если доступен ffprobe)."""
    folder = music_dir()
    items: list[dict] = []
    probe = ffprobe
    if probe is None:
        try:
            probe = runtime.find_ffprobe()
        except Exception:
            probe = None
    for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.suffix.lower() not in MUSIC_EXTENSIONS:
            continue
        try:
            size = int(p.stat().st_size)
        except OSError:
            size = 0
        duration = 0.0
        if probe:
            try:
                from core import splitter
                duration = round(float(splitter.probe_duration(probe, p)), 2)
            except Exception:
                duration = 0.0
        items.append({
            "name": p.name,
            "ext": p.suffix.lower().lstrip("."),
            "size": size,
            "path": str(p),
            "url": f"/api/music/{quote(p.name)}",
            "duration": duration,
        })
    return items


def save_uploaded_music_file(tmp_path: Path, original_name: str) -> Path:
    """Атомарно переносит проверенный временный файл трека в music_dir."""
    src = Path(tmp_path)
    if not src.is_file() or src.stat().st_size <= 0:
        raise ValueError("Пустой музыкальный файл")
    raw_name = Path((original_name or "").replace("\\", "/")).name
    suffix = Path(raw_name).suffix.lower()
    if suffix not in MUSIC_EXTENSIONS:
        allowed = ", ".join(sorted(MUSIC_EXTENSIONS))
        raise ValueError(f"Неподдерживаемый формат аудио '{suffix or '?'}'. Разрешены: {allowed}")
    stem = sanitize_windows_name(Path(raw_name).stem, max_len=80, fallback="music")
    dest_dir = music_dir()
    candidate = dest_dir / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    tmp_dest = candidate.with_name(f".{candidate.name}.{os.getpid()}.upload.tmp")
    try:
        shutil.copy2(src, tmp_dest)
        os.replace(tmp_dest, candidate)
    finally:
        tmp_dest.unlink(missing_ok=True)
    return candidate


def delete_music(filename: str) -> bool:
    """Удаляет трек из music_dir; принимает только безопасное имя файла."""
    try:
        safe = validate_music_filename(filename)
    except ValueError:
        return False
    base = music_dir().resolve()
    cand = (base / safe).resolve()
    try:
        if cand.is_relative_to(base) and cand.is_file() and cand.suffix.lower() in MUSIC_EXTENSIONS:
            cand.unlink()
            return True
    except OSError:
        return False
    return False


def cleanup_retention_parts(out_path: Path | str) -> None:
    """Удаляет недописанные `.part`-файлы генератора рядом с итоговым роликом."""
    p = Path(out_path)
    candidates = [
        p.with_name(f"{p.name}.part"),
        p.with_name(f".{p.stem}.video.part"),
        p.with_name(f".{p.stem}.audio.part.wav"),
    ]
    for cand in candidates:
        safe_unlink(cand)


# ----------------------------------------------------------- имена проектов
def sanitize_windows_name(name: str, *, max_len: int = 65, fallback: str = "Проект") -> str:
    """Санитизирует строку для имени проекта и папки в Windows."""
    clean = _EMOJI_RE.sub(" ", str(name or ""))
    clean = _WIN_FORBIDDEN_RE.sub(" ", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" ._-")
    if len(clean) > max_len:
        cut = clean[:max_len].rstrip(" ._-")
        last_sp = cut.rfind(" ")
        if last_sp >= max_len // 2:
            cut = cut[:last_sp].rstrip(" ._-")
        clean = cut
    if not clean:
        clean = fallback
    if clean.upper() in _WINDOWS_RESERVED_NAMES:
        clean = f"{clean}_proj"[:max_len]
    return clean


def _fallback_url_label(url: str) -> str:
    parsed = urlparse(url.strip())
    host = (parsed.netloc or "").lower().removeprefix("www.").removeprefix("m.")
    qs = parse_qs(parsed.query)
    if "youtube.com" in host or "youtu.be" in host:
        vid = (qs.get("v") or [""])[0] or Path(parsed.path.rstrip("/")).name
        return f"YouTube — {vid}" if vid else "YouTube видео"
    if "twitch.tv" in host:
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "videos":
            return f"Twitch VOD — {parts[1]}"
        if parts:
            return f"Twitch — {parts[0]}"
        return "Twitch стрим"
    stem = Path(parsed.path.rstrip("/")).name or "видео"
    return f"{host or 'Видео'} — {stem}"


def build_project_title(
    source: str,
    meta: dict | None = None,
    *,
    is_url: bool | None = None,
    max_len: int = 65,
) -> str:
    """Формирует понятное имя вида «Ник стримера — Название видео»."""
    src = (source or "").strip()
    if is_url is None:
        is_url = src.lower().startswith(("http://", "https://"))
    if not is_url:
        return sanitize_windows_name(Path(src).stem, max_len=max_len, fallback="Локальное видео")

    channel = ""
    title = ""
    if meta:
        channel = str(meta.get("uploader") or meta.get("channel") or meta.get("creator") or "").strip()
        title = str(meta.get("title") or meta.get("fulltitle") or "").strip()
    if channel and title:
        if title.lower().startswith(channel.lower()):
            raw = title
        else:
            raw = f"{channel} — {title}"
    elif title or channel:
        raw = title or channel
    else:
        raw = _fallback_url_label(src)
    return sanitize_windows_name(raw, max_len=max_len, fallback="Видеопроект")


def unique_project_name(desired: str, existing: Iterable[str], *, max_len: int = 65) -> str:
    """Добавляет (2), (3) при совпадении имён (без учёта регистра, как в Windows)."""
    base = sanitize_windows_name(desired, max_len=max_len)
    taken = {str(x).strip().lower() for x in existing if str(x).strip()}
    if base.lower() not in taken:
        return base
    n = 2
    while True:
        suffix = f" ({n})"
        prefix_len = max(8, max_len - len(suffix))
        cand = f"{base[:prefix_len].rstrip(' ._-')}{suffix}"
        if cand.lower() not in taken:
            return cand
        n += 1


def find_ytdlp() -> str | None:
    """Ищет yt-dlp.exe с приоритетом обновлённого USER_DATA_DIR/bin над APP_DIR/bin."""
    exe_name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
    user_bin = runtime.user_data_dir() / "bin" / exe_name
    if user_bin.is_file():
        return str(user_bin)
    app_bin = runtime.app_dir() / "bin" / exe_name
    if app_bin.is_file():
        return str(app_bin)
    return runtime.find_ytdlp()


def projects_root_dir() -> Path:
    """Корневая папка проектов Studio: USER_DATA_DIR/projects (или кастомный OUTPUT_DIR/STORAGE_ROOT)."""
    if (os.environ.get("OUTPUT_DIR") or "").strip() or (OUTPUT_DIR != STORAGE_ROOT / "output"):
        return OUTPUT_DIR / "projects"
    if (os.environ.get("STORAGE_ROOT") or "").strip():
        return STORAGE_ROOT / "projects"
    if runtime._data_mode():
        return runtime.default_storage_root() / "projects"
    return OUTPUT_DIR / "studio_projects"


def horizontal_cache_dir() -> Path:
    """Постоянный кэш скачанных видео и превью для горизонтальной нарезки 16:9."""
    directory = runtime.user_data_dir() / "horizontal_cache"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def downloads_dir() -> Path:
    """Папка автономных загрузок вкладки «Загрузчик» (OUTPUT_DIR/downloads)."""
    env_dir = runtime.clean_path_str(os.environ.get("BOCUT_DOWNLOADS_DIR"))
    d = Path(env_dir) if env_dir else (OUTPUT_DIR / "downloads")
    d.mkdir(parents=True, exist_ok=True)
    return d


def allocate_project_dir(desired_name: str, base_root: Path | None = None) -> Path:
    """Создаёт и возвращает уникальную папку проекта на диске (внутри data/projects/<имя>/)."""
    root = base_root if base_root is not None else projects_root_dir()
    root.mkdir(parents=True, exist_ok=True)
    try:
        existing = [p.name for p in root.iterdir()]
    except OSError:
        existing = []
    for _ in range(1000):
        name = unique_project_name(desired_name, existing, max_len=65)
        folder = root / name
        try:
            folder.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            existing.append(name)
            continue
        (folder / "clips").mkdir(parents=True, exist_ok=True)
        return folder
    raise OSError(f"Не удалось выделить уникальную папку проекта в {root}")


def resolve_project_dir(raw_output_dir: str | None, project_id: str = "") -> Path:
    """Резолвит путь папки проекта: абсолютный или относительный (data, data/storage, STORAGE_ROOT, OUTPUT_DIR)."""
    raw = str(raw_output_dir or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute():
            return p
        candidates = [
            runtime.user_data_dir() / p,
            runtime.user_data_dir() / "storage" / p,
            STORAGE_ROOT / p,
            OUTPUT_DIR / p,
        ]
        for cand in candidates:
            if cand.exists():
                return cand
        return candidates[0]
    pid = str(project_id or "").strip()
    if pid:
        candidates = [
            projects_root_dir() / pid,
            runtime.user_data_dir() / "projects" / pid,
            runtime.user_data_dir() / "storage" / "output" / "studio_projects" / pid,
            OUTPUT_DIR / "studio_projects" / pid,
        ]
        for cand in candidates:
            if cand.exists():
                return cand
        return candidates[0]
    return projects_root_dir()


def resolve_project_clips_dir(proj_dir: Path) -> Path:
    """Возвращает папку clips/ внутри папки проекта для сохранения готовых клипов."""
    return proj_dir / "clips"


def resolve_open_folder_target(proj_dir: Path) -> Path | None:
    """Возвращает папку для открытия в Проводнике: clips/ -> папка проекта -> None (404)."""
    if not proj_dir.is_dir():
        return None
    clips_dir = proj_dir / "clips"
    if clips_dir.is_dir():
        has_clips_inside = any(
            f.is_file() and f.suffix.lower() == ".mp4" for f in clips_dir.iterdir()
        )
        has_legacy_clips_in_root = any(
            f.is_file() and f.suffix.lower() == ".mp4" for f in proj_dir.iterdir()
        )
        if has_clips_inside or not has_legacy_clips_in_root:
            return clips_dir
    return proj_dir
