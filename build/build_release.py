"""Сборка закрытого Windows-приложения boCut.exe через Nuitka + аудит результата."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from build.build_common import configure_build_env  # noqa: E402
from build.prepare_vendor import prepare_vendor  # noqa: E402


def _build_frontend() -> Path:
    web_dir = REPO_ROOT / "studio" / "web"
    dist_dir = web_dir / "dist"
    npm_exe = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm_exe:
        raise RuntimeError("Не найден npm в PATH для сборки studio/web")
    print("[release] Сборка фронтенда studio/web (npm run build)…")
    proc = subprocess.run([npm_exe, "run", "build"], cwd=str(web_dir))
    if proc.returncode != 0:
        raise RuntimeError("Ошибка сборки фронтенда studio/web")
    maps = list(dist_dir.rglob("*.map"))
    if maps:
        raise RuntimeError(f"В studio/web/dist найдены source maps (.map): {maps}")
    index_html = dist_dir / "index.html"
    if not index_html.is_file():
        raise RuntimeError(f"Не найден {index_html} после сборки")
    print(f"[release] Фронтенд готов, source maps отсутствуют: {dist_dir}")
    return dist_dir


def _run_nuitka(build_root: Path) -> Path:
    out_dir = build_root / "dist"
    dist_bundle = out_dir / "desktop.dist"
    if dist_bundle.exists():
        print(f"[release] Очистка предыдущего бандла: {dist_bundle}")
        shutil.rmtree(dist_bundle, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "nuitka",
        "--standalone",
        "--assume-yes-for-downloads",
        "--windows-console-mode=disable",
        f"--windows-icon-from-ico={REPO_ROOT / 'assets' / 'icon.ico'}",
        "--output-filename=boCut.exe",
        f"--output-dir={out_dir}",
        f"--include-data-dir={REPO_ROOT / 'studio' / 'web' / 'dist'}=studio/web/dist",
        f"--include-data-files={REPO_ROOT / 'assets' / 'icon.ico'}=assets/icon.ico",
        f"--include-data-files={REPO_ROOT / 'assets' / 'banners' / 'demo_banner.png'}=assets/banners/demo_banner.png",
        f"--include-data-files={REPO_ROOT / '.env.example'}=.env.example",
        "--include-package=core",
        "--include-package=studio",
        "--include-package=bot",
        "--include-package=clr_loader",
        "--include-package=pythonnet",
        "--include-package=fastapi",
        "--include-package=uvicorn",
        "--include-module=uvicorn.logging",
        "--include-module=uvicorn.loops.auto",
        "--include-module=uvicorn.loops.asyncio",
        "--include-module=uvicorn.protocols.http.auto",
        "--include-module=uvicorn.protocols.http.h11_impl",
        "--include-module=uvicorn.protocols.websockets.auto",
        "--include-module=uvicorn.lifespan.on",
        "--include-module=uvicorn.lifespan.off",
        "--include-package=starlette",
        "--include-package=pydantic",
        "--include-package=pydantic_core",
        "--include-package=anyio",
        "--include-package=httpx",
        "--include-package=faster_whisper",
        "--include-package=ctranslate2",
        "--include-package=onnxruntime",
        "--include-package=cv2",
        "--include-package=PIL",
        "--include-package=psutil",
        "--include-package=aiogram",
        "--include-package-data=webview",
        "--include-package-data=clr_loader",
        "--include-package-data=pythonnet",
        "--include-package-data=certifi",
        "--include-package-data=faster_whisper",
        "--include-package-data=ctranslate2",
        "--include-package-data=onnxruntime",
        "--include-package-data=tokenizers",
        "--nofollow-import-to=pytest",
        "--nofollow-import-to=unittest",
        "--nofollow-import-to=tkinter",
        "--nofollow-import-to=customtkinter",
        "--nofollow-import-to=ui",
        "--nofollow-import-to=yt_dlp",
        "--jobs=1",
        "--lto=no",
        str(REPO_ROOT / "studio" / "desktop.py"),
    ]
    models_dir = REPO_ROOT / "assets" / "models"
    if models_dir.is_dir() and any(models_dir.iterdir()):
        cmd.insert(-1, f"--include-data-dir={models_dir}=assets/models")
    fonts_dir = REPO_ROOT / "assets" / "fonts"
    if fonts_dir.is_dir() and any(fonts_dir.iterdir()):
        cmd.insert(-1, f"--include-data-dir={fonts_dir}=assets/fonts")

    print("[release] Запуск компиляции Nuitka (это может занять 5–15 минут)…")
    print(f"[release] TEMP={os.environ.get('TEMP')} | NUITKA_CACHE_DIR={os.environ.get('NUITKA_CACHE_DIR')}")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"Nuitka завершилась с кодом {proc.returncode}")

    exe_path = dist_bundle / "boCut.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"Ожидаемый бинарник не найден: {exe_path}")
    return dist_bundle


def _copy_vendor_bins(dist_bundle: Path, vendor_bin: Path) -> None:
    target_bin = dist_bundle / "bin"
    target_bin.mkdir(parents=True, exist_ok=True)
    for item in vendor_bin.iterdir():
        if item.is_file():
            shutil.copy2(item, target_bin / item.name)
            print(f"[release] Vendor -> {target_bin / item.name}")


def audit_dist_bundle(dist_bundle: Path) -> None:
    """Проверяет отсутствие исходников .py, секретов и наличие обязательных файлов."""
    required = [
        dist_bundle / "boCut.exe",
        dist_bundle / "bin" / "ffmpeg.exe",
        dist_bundle / "bin" / "ffprobe.exe",
        dist_bundle / "bin" / "yt-dlp.exe",
        dist_bundle / "bin" / "deno.exe",
        dist_bundle / "studio" / "web" / "dist" / "index.html",
        dist_bundle / "assets" / "icon.ico",
        dist_bundle / "assets" / "banners" / "demo_banner.png",
    ]
    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError(f"В сборке отсутствуют обязательные файлы: {missing}")

    forbidden_py_roots = ("core", "studio", "bot", "ui", "utils")
    leaked_py: list[str] = []
    for folder in forbidden_py_roots:
        sub = dist_bundle / folder
        if sub.is_dir():
            leaked_py.extend(str(p) for p in sub.rglob("*.py"))
    if leaked_py:
        raise RuntimeError(f"Найдены исходные .py файлы в закрытой сборке: {leaked_py[:10]}")

    forbidden_names = {".env", "config.local.json", "bot_last_settings.json", "presets_webcams.json", "midroll2.mp4"}
    leaked_secrets: list[str] = []
    for p in dist_bundle.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() == ".map" or p.name.lower() in forbidden_names:
            leaked_secrets.append(str(p))
    if leaked_secrets:
        raise RuntimeError(f"В сборке найдены запрещённые файлы (.map/секреты): {leaked_secrets[:10]}")
    print(f"[audit] Закрытый бандл чист: {dist_bundle}")


def find_iscc() -> Path:
    for cand in (
        shutil.which("iscc"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
        str(Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe"),
    ):
        if cand and Path(cand).is_file():
            return Path(cand)
    raise FileNotFoundError("Не найден ISCC.exe (Inno Setup 6)")


def build_installer(build_root: Path) -> Path:
    from core.runtime import APP_VERSION

    iscc = find_iscc()
    iss = REPO_ROOT / "build" / "boCut.iss"
    cmd = [
        str(iscc),
        f"/DBUILD_ROOT={build_root}",
        f"/DREPO_ROOT={REPO_ROOT}",
        f"/DMyAppVersion={APP_VERSION}",
        str(iss),
    ]
    print(f"[installer] Запуск {iscc} (версия v{APP_VERSION})…")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"ISCC.exe завершился с кодом {proc.returncode}")

    installer_exe = build_root / "installer" / f"boCut_Setup_v{APP_VERSION}.exe"
    if not installer_exe.is_file():
        raise RuntimeError(f"Установщик не создан: {installer_exe}")

    h = hashlib.sha256()
    with installer_exe.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    sha_file = build_root / "installer" / "SHA256SUMS.txt"
    sha_file.write_text(f"{h.hexdigest()}  {installer_exe.name}\n", encoding="utf-8")
    print(f"[installer] Готово: {installer_exe} ({installer_exe.stat().st_size / (1024 * 1024):.1f} МБ)")
    print(f"[installer] SHA256: {sha_file}")
    return installer_exe


def main() -> None:
    build_root = configure_build_env()
    vendor_bin = prepare_vendor(build_root)
    _build_frontend()
    dist_bundle = _run_nuitka(build_root)
    _copy_vendor_bins(dist_bundle, vendor_bin)
    audit_dist_bundle(dist_bundle)
    if "--skip-installer" not in sys.argv[1:]:
        build_installer(build_root)


if __name__ == "__main__":
    main()
