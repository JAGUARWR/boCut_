"""Аудит открытой публикации boCut: блокирует экспорт при наличии секретов.

Сканирует файлы, попадающие в открытый репозиторий (tracked + не-игнорируемые),
и запрещает:
  - личные файлы (.env, youtube_cookies.txt, config.local.json, bot_last_settings.json,
    presets_webcams.json, hardware_probe.json, midroll2.mp4 и личные видеобаннеры);
  - паттерны реальных ключей/токенов (sk-, AIza, Telegram bot token, ghp_, пароли прокси).

Тесты (tests/) проверяются только на запрещённые имена: они содержат синтетические
учётные данные, необходимые для юнит-тестов, и не являются реальными секретами.

Запуск:  python scripts/audit_public_export.py [--list]
Код возврата 1 = публикация заблокирована.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

FORBIDDEN_NAMES = {
    ".env",
    "youtube_cookies.txt",
    "config.local.json",
    "bot_last_settings.json",
    "presets_webcams.json",
    "hardware_probe.json",
    "midroll2.mp4",
}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".gif"}
TEXT_EXTS = {
    ".py", ".ps1", ".cmd", ".bat", ".toml", ".txt", ".md", ".json", ".ts", ".tsx",
    ".js", ".jsx", ".html", ".css", ".yml", ".yaml", ".iss", ".cfg", ".ini", ".sh",
}
SECRET_PATTERNS = [
    ("OpenAI/DashScope key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("GitHub token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("Proxy password", re.compile(r"https?://[^\s/:@]+:[^\s/@]+@")),
]


def export_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=True,
    ).stdout
    files = []
    for line in out.splitlines():
        line = line.strip()
        if line:
            files.append(REPO_ROOT / line)
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true", help="Print full export file list")
    args = parser.parse_args()

    files = export_files()
    violations: list[str] = []
    scanned = 0
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        name = path.name.lower()
        if name in FORBIDDEN_NAMES:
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
            if is_test:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for label, pattern in SECRET_PATTERNS:
                for m in pattern.finditer(text):
                    line_no = text.count("\n", 0, m.start()) + 1
                    snippet = m.group(0)
                    masked = snippet[:6] + "…" + snippet[-4:] if len(snippet) > 12 else snippet
                    violations.append(f"СЕКРЕТ ({label}) в {rel}:{line_no}: {masked}")

    print("=" * 64)
    print("АУДИТ ОТКРЫТОЙ ПУБЛИКАЦИИ boCut")
    print("=" * 64)
    print(f"Файлов в экспорте: {len(files)}  (просканировано текстовых: {scanned})")
    if args.list:
        print("\n--- Список файлов на публикацию ---")
        for path in sorted(files, key=lambda p: p.relative_to(REPO_ROOT).as_posix()):
            print("  " + path.relative_to(REPO_ROOT).as_posix())
    if violations:
        print(f"\nНАРУШЕНИЯ ({len(violations)}):")
        for v in violations:
            print("  [X] " + v)
        print("\nПУБЛИКАЦИЯ ЗАБЛОКИРОВАНА. Удалите секреты перед экспортом.")
        return 1
    print("\n[OK] Секретов не найдено. Экспорт готов к публикации.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
