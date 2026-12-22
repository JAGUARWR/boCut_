"""Аудит открытой публикации boCut: блокирует экспорт при наличии секретов.

Сканирует файлы, попадающие в открытый репозиторий (tracked + не-игнорируемые),
и запрещает:
  - личные файлы (.env, youtube_cookies.txt, config.local.json, bot_last_settings.json,
    presets_webcams.json, hardware_probe.json, midroll2.mp4 и личные видеобаннеры);
  - паттерны реальных ключей/токенов (sk-, AIza, Telegram bot token, ghp_, пароли прокси);
  - личные абсолютные пути разработчика (C:\\Users\\..., E:\\narezka... и любые
    абсолютные пути Windows вне списка системных/документационных примеров);
  - бинарные файлы и артефакты сборки больше 2 МБ (кроме assets/fonts,
    assets/models, studio/web/dist);
  - артефакты сборки под build/ (в экспорте допустимы только исходники build/*.py).

Тесты (tests/) проверяются на запрещённые имена и на личные пути: они содержат
синтетические учётные данные, необходимые для юнит-тестов, и не являются
реальными секретами.

Запуск:  python scripts/audit_public_export.py [--list]
Код возврата 1 = публикация заблокирована.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

FORBIDDEN_NAMES = {
    ".env",
    "agent_report.txt",
    "studio.db",
    "studio.db-wal",
    "studio.db-shm",
    "youtube_cookies.txt",
    "cookies.txt",
    "config.local.json",
    "bot_last_settings.json",
    "presets_webcams.json",
    "hardware_probe.json",
    "midroll2.mp4",
}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".gif"}
TEXT_EXTS = {
    ".py", ".ps1", ".cmd", ".bat", ".toml", ".txt", ".md", ".json", ".ts", ".tsx",
    ".js", ".jsx", ".cjs", ".html", ".css", ".yml", ".yaml", ".iss", ".spec", ".env", ".example", ".psm1", ".cfg", ".ini", ".sh",
}
SECRET_PATTERNS = [
    ("OpenAI/DashScope key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("GitHub token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("Proxy password", re.compile(r"https?://[^\s/:@]+:[^\s/@]+@")),
]

# --- Личные абсолютные пути (аудит C-3) ---------------------------------------
# Машинно-специфичные каталоги разработчика: попадают в экспорт через артефакты
# PyInstaller (xref/warn) и легаси-скрипты.
# Только заглавная буква диска и отсутствие буквы перед ней: иначе ловим
# regex-литералы (t:\s*, e:\s*) и реестровые пути PowerShell (HKU:\Software).
PRIVATE_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]:\\(?:Users\\(?!Public\\)|narezka)", re.IGNORECASE)
# В тестах C:\Users\Ivan и т.п. - синтетические фикстуры, а не утечка: там ищем
# только проектный каталог разработчика и его реальную домашнюю директорию.
TEST_PRIVATE_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]:\\narezka", re.IGNORECASE)
# Любой абсолютный путь Windows в исходниках: допустимы системные каталоги и
# задокументированные примеры/дефолтные пути установки.
ABS_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]:\\[^\r\n\"'<>|]*")
ALLOWED_ABS_PATH_PREFIXES = (
    "c:\\program files",
    "c:\\programdata",
    "c:\\windows",
    "c:\\users\\public",
    "c:\\tmp",          # документированный пример временного каталога
    "c:\\bocut",        # дефолтный каталог установки install.ps1
    "d:\\bocut",        # дефолтный каталог данных/сборки (install.ps1, OnboardingModal)
    "d:\\clips_data",   # документированный пример STORAGE_ROOT
)
# Сам аудит-скрипт содержит эти паттерны как строковые литералы - не проверяем его.
PATH_CHECK_SKIP_FILES = {"README.md", "CHANGELOG.md", "scripts/audit_public_export.py"}


def _private_marker_specs() -> list[tuple[str, re.Pattern[str], bool]]:
    """Реальные пути этой машины: (raw_lower, boundary_regex, is_repo_root)."""
    specs: list[tuple[str, re.Pattern[str], bool]] = []
    seen: set[str] = set()
    for p, is_repo in ((Path.home(), False), (REPO_ROOT, True)):
        raw = str(p).strip().lower().rstrip("\\/")
        if len(raw) > 6 and raw not in seen:
            seen.add(raw)
            # Требуем границу пути/токена, чтобы D:\bocut не матчился как подстрока D:\boCut_build.
            pat = re.compile(rf"{re.escape(raw)}(?=[\\/'\"\s`:;,\)]|$)", re.IGNORECASE)
            specs.append((raw, pat, is_repo))
    return specs


PRIVATE_MARKER_SPECS = _private_marker_specs()
PRIVATE_MARKERS = [m[0] for m in PRIVATE_MARKER_SPECS]

# --- Бинарники и артефакты сборки (аудит C-3) ---------------------------------
BINARY_SIZE_LIMIT = 2 * 1024 * 1024
BINARY_ALLOW_PREFIXES = ("assets/fonts/", "assets/models/", "studio/web/dist/")


_GIT_ENV_OVERRIDES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX",
)


def _clean_git_env() -> dict[str, str]:
    """Убирает унаследованные GIT_* override, чтобы ls-files всегда смотрел REPO_ROOT."""
    env = os.environ.copy()
    for key in _GIT_ENV_OVERRIDES:
        env.pop(key, None)
    return env


def export_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=str(REPO_ROOT), env=_clean_git_env(), capture_output=True, check=True,
    ).stdout
    # Git quotes Cyrillic names without -z. Preserve whitespace in valid names.
    return [REPO_ROOT / name.decode("utf-8") for name in out.split(b"\0") if name]


def export_files_from_dir(directory: Path) -> list[Path]:
    """Обходит каталог экспорта целиком (включая .gitignore-файлы), не следуя по symlink."""
    root = Path(directory).expanduser().resolve()
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        kept_dirs: list[str] = []
        for dirname in dirnames:
            if dirname == ".git":
                continue
            candidate = base / dirname
            if candidate.is_symlink():
                files.append(candidate)
            else:
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for filename in filenames:
            files.append(base / filename)
    return sorted(files)


def _is_allowed_abs_path(raw_match: str) -> bool:
    # В исходниках пути записаны с экранированным слэшем (D:\\clips_data):
    # схлопываем повторы, чтобы сравнение с allowlist было честным.
    candidate = re.sub(r"\\+", r"\\", raw_match).strip().rstrip("\\").rstrip(".,;)").lower()
    if len(candidate) < 4:
        return True
    return candidate.startswith(ALLOWED_ABS_PATH_PREFIXES)


def check_personal_paths(rel: str, text: str, violations: list[str]) -> None:
    """Ищет личные/абсолютные пути Windows построчно.

    tests/ проверяются мягче: C:\\Users\\Ivan и подобные - синтетические фикстуры,
    но проектный каталог разработчика и его реальная домашняя директория
    запрещены и там.
    """
    if rel in PATH_CHECK_SKIP_FILES:
        return
    is_test = rel.startswith("tests/")
    private_re = TEST_PRIVATE_PATH_RE if is_test else PRIVATE_PATH_RE
    for line_no, line in enumerate(text.splitlines(), 1):
        abs_matches = list(ABS_WIN_PATH_RE.finditer(line))
        # Личный домашний каталог разработчика проверяем всегда; маркер REPO_ROOT
        # не блокирует задокументированные пути из ALLOWED_ABS_PATH_PREFIXES (D:\boCut).
        matched_private_marker = False
        for raw_marker, marker_re, is_repo in PRIVATE_MARKER_SPECS:
            if is_repo and raw_marker in ALLOWED_ABS_PATH_PREFIXES:
                continue
            if not marker_re.search(line):
                continue
            violations.append(f"ПУТЬ ЭТОЙ МАШИНЫ в {rel}:{line_no}")
            matched_private_marker = True
            break
        if matched_private_marker:
            continue
        if private_re.search(line):
            violations.append(f"ЛИЧНЫЙ ПУТЬ РАЗРАБОТЧИКА в {rel}:{line_no}")
            continue
        if is_test:
            continue
        for m in abs_matches:
            if _is_allowed_abs_path(m.group(0)):
                continue
            violations.append(f"АБСОЛЮТНЫЙ ПУТЬ WINDOWS в {rel}:{line_no}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="Print full export file list")
    parser.add_argument(
        "--dir",
        dest="directory",
        default="",
        help="Проверить указанный каталог экспорта целиком (включая ignored-файлы)",
    )
    args = parser.parse_args(argv)

    if args.directory:
        base_root = Path(args.directory).expanduser().resolve()
        files = export_files_from_dir(base_root)
    else:
        base_root = REPO_ROOT
        files = export_files()
    violations: list[str] = []
    scanned = 0
    for path in files:
        try:
            rel = path.relative_to(base_root).as_posix()
        except ValueError:
            rel = path.name
        try:
            lst = path.lstat()
        except OSError as exc:
            violations.append(f"НЕДОСТУПНЫЙ ФАЙЛ: {rel} ({exc})")
            continue
        if stat.S_ISLNK(lst.st_mode):
            try:
                target = os.readlink(path)
            except OSError:
                target = "?"
            violations.append(f"ЗАПРЕЩЁННЫЙ СИМЛИНК (symlink): {rel} -> {target[:160]}")
            continue
        name = path.name.lower()
        if name in FORBIDDEN_NAMES or (name.startswith(".env.") and name != ".env.example"):
            violations.append(f"ЗАПРЕЩЁННЫЙ ФАЙЛ: {rel}")
            continue
        if rel.startswith("assets/banners/") and path.suffix.lower() in VIDEO_EXTS:
            violations.append(f"ЛИЧНЫЙ БАННЕР: {rel}")
            continue
        if rel.startswith(("logs/", "projects/", "data/")):
            violations.append(f"ЛИЧНЫЕ ДАННЫЕ: {rel}")
            continue
        is_test = rel.startswith("tests/")
        if path.suffix.lower() in TEXT_EXTS and path.is_file():
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                violations.append(f"ОШИБКА ЧТЕНИЯ: {rel}")
                continue
            if text:
                check_personal_paths(rel, text, violations)
            if not is_test and text:
                for label, pattern in SECRET_PATTERNS:
                    for m in pattern.finditer(text):
                        line_no = text.count("\n", 0, m.start()) + 1
                        violations.append(f"СЕКРЕТ ({label}) в {rel}:{line_no}")

        # Крупные бинарники/артефакты: шрифты, onnx-модели и фронтенд-dist разрешены.
        if path.is_file() and not rel.startswith(BINARY_ALLOW_PREFIXES):
            size = path.stat().st_size
            if size > BINARY_SIZE_LIMIT:
                violations.append(f"КРУПНЫЙ ФАЙЛ > 2 МБ: {rel} ({size / (1024 * 1024):.1f} МБ)")

        # Под build/ в экспорте допустимы только исходники build/*.py.
        if rel.startswith("build/") and path.suffix.lower() != ".py":
            violations.append(f"АРТЕФАКТ СБОРКИ В ЭКСПОРТЕ: {rel}")

    print("=" * 64)
    print("АУДИТ ОТКРЫТОЙ ПУБЛИКАЦИИ boCut")
    print("=" * 64)
    print(f"Файлов в экспорте: {len(files)}  (просканировано текстовых: {scanned})")
    if args.list:
        print("\n--- Список файлов на публикацию ---")
        for path in sorted(files, key=lambda p: p.relative_to(base_root).as_posix()):
            print("  " + path.relative_to(base_root).as_posix())
    if violations:
        print(f"\nНАРУШЕНИЯ ({len(violations)}):")
        for v in violations:
            print("  [X] " + v)
        print("\nПУБЛИКАЦИЯ ЗАБЛОКИРОВАНА. Удалите секреты, личные пути и артефакты сборки перед экспортом.")
        return 1
    print("\n[OK] Секретов, личных путей и артефактов сборки не найдено. Экспорт готов к публикации.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
