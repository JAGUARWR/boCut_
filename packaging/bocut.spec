# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir сборка boCut Studio для Windows (без консольного окна)."""
from __future__ import annotations

import runpy
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent

icon_file = ROOT_DIR / "assets" / "icon.ico"
if not icon_file.is_file():
    icon_file = SPEC_DIR / "icon.ico"
    if not icon_file.is_file():
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (256, 256), (9, 9, 11, 255))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((24, 24, 232, 232), radius=48, outline=(250, 250, 250, 255), width=12)
        draw.polygon([(104, 84), (104, 172), (176, 128)], fill=(250, 250, 250, 255))
        img.save(icon_file, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (32, 32), (16, 16)])

datas = []
binaries = []
hiddenimports = [
    "clr",
    "pythonnet",
    "webview",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "socksio",
    "core.horizontal_speech",
    "bot",
    "bot.main",
    "aiogram",
]

for pkg in ("webview", "faster_whisper", "ctranslate2", "onnxruntime", "tokenizers", "cv2", "PIL", "yt_dlp", "numpy", "aiogram", "aiohttp_socks"):
    try:
        d, b, h = collect_all(pkg)
        datas.extend(d)
        binaries.extend(b)
        hiddenimports.extend(h)
    except Exception as exc:
        if pkg in {"webview", "faster_whisper", "ctranslate2", "onnxruntime", "tokenizers"}:
            raise RuntimeError(f"Cannot collect required runtime package {pkg}") from exc
        print(f"Warning: collect_all({pkg}) failed: {exc}")

for sub_pkg in ("uvicorn", "fastapi", "starlette", "pydantic", "aiogram", "aiohttp", "aiohttp_socks", "aiofiles", "httpx", "httpcore", "socksio", "core", "studio", "bot", "utils"):
    try:
        hiddenimports.extend(collect_submodules(sub_pkg))
    except Exception as exc:
        raise RuntimeError(f"Cannot collect submodules of {sub_pkg}") from exc

for rel_src, rel_dst in (
    ("assets/fonts", "assets/fonts"),
    ("assets/models", "assets/models"),
):
    p = ROOT_DIR / rel_src
    if p.exists():
        datas.append((str(p), rel_dst))

# Фронтенд обязан попасть в бандл: без него Studio откроет пустой экран.
web_dist_dir = ROOT_DIR / "studio" / "web" / "dist"
if not (web_dist_dir / "index.html").is_file():
    raise SystemExit(
        "studio/web/dist/index.html не найден. Соберите фронтенд "
        "(cd studio/web && npm ci && npm run build) перед запуском PyInstaller."
    )
verify_dist = runpy.run_path(str(ROOT_DIR / "scripts" / "verify_web_dist.py"))["verify_dist"]
verify_dist(web_dist_dir)
datas.append((str(web_dist_dir), "studio/web/dist"))

for rel_file, rel_dst in (
    ("assets/icon.ico", "assets"),
    ("assets/banners/demo_banner.png", "assets/banners"),
    ("assets/banners/README.md", "assets/banners"),
    ("runtime_rules.json", "."),
):
    p = ROOT_DIR / rel_file
    if p.is_file():
        datas.append((str(p), rel_dst))

build_models_dir = ROOT_DIR / "build_models"
if build_models_dir.is_dir():
    datas.append((str(build_models_dir), "models"))

bin_dir = SPEC_DIR / "bin"
if bin_dir.is_dir():
    for exe_name in ("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe", "deno.exe"):
        exe_p = bin_dir / exe_name
        if exe_p.is_file():
            binaries.append((str(exe_p), "bin"))

a = Analysis(
    [str(ROOT_DIR / "studio" / "desktop.py")],
    pathex=[str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="boCut Studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon_file) if icon_file.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="boCut Studio",
)
