"""Подготовка сторонних бинарников и моделей для закрытого Windows-релиза boCut Studio.

Собирает в <BUILD_ROOT>\\vendor\\bin\\:
  - ffmpeg.exe и ffprobe.exe (из tools/ или PATH)
  - yt-dlp.exe (официальный релиз Windows x64 с GitHub Releases)
  - deno.exe (из PATH либо официальный релиз Windows x64)
Проверяет наличие assets/models/yunet.onnx (при необходимости копирует из кэша или скачивает).
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from build.build_common import configure_build_env  # noqa: E402
from core.downloader import _system_proxy  # noqa: E402

YTDLP_EXE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
DENO_ZIP_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)


def _download_file(url: str, dest: Path, label: str) -> None:
    proxy = _system_proxy()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[vendor] Скачивание {label}: {url}")
    client_kwargs: dict = {"follow_redirects": True, "timeout": 180.0}
    if proxy:
        client_kwargs["proxy"] = proxy
    with httpx.Client(**client_kwargs) as client:
        with client.stream("GET", url, headers={"User-Agent": "boCut-ReleaseBuilder/1.0"}) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    if chunk:
                        fh.write(chunk)
    tmp.replace(dest)
    print(f"[vendor] Готово: {dest} ({dest.stat().st_size / (1024 * 1024):.1f} МБ)")


def _find_local_exe(name: str) -> Path | None:
    for d in (
        REPO_ROOT / "tools",
        REPO_ROOT / "tools" / "bin",
        REPO_ROOT / "tools" / "ffmpeg" / "bin",
    ):
        cand = d / name
        if cand.is_file():
            return cand
    found = shutil.which(Path(name).stem)
    if found and Path(found).is_file():
        return Path(found)
    return None


def prepare_vendor(build_root: Path | None = None) -> Path:
    root = configure_build_env(build_root)
    bin_dir = root / "vendor" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    # 1. ffmpeg.exe и ffprobe.exe
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        src = _find_local_exe(exe)
        if not src:
            raise FileNotFoundError(
                f"Не найден {exe} ни в tools/, ни в PATH. Поместите {exe} в tools/."
            )
        dst = bin_dir / exe
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        print(f"[vendor] {exe} -> {dst}")

    # 2. Официальный yt-dlp.exe для Windows x64
    ytdlp_dst = bin_dir / "yt-dlp.exe"
    if not ytdlp_dst.is_file() or ytdlp_dst.stat().st_size < 1_000_000:
        _download_file(YTDLP_EXE_URL, ytdlp_dst, "yt-dlp.exe")
    else:
        print(f"[vendor] yt-dlp.exe уже подготовлен: {ytdlp_dst}")

    # 3. deno.exe (локальный из PATH или официальный архив Windows x64)
    deno_dst = bin_dir / "deno.exe"
    if not deno_dst.is_file() or deno_dst.stat().st_size < 1_000_000:
        local_deno = _find_local_exe("deno.exe")
        if local_deno:
            shutil.copy2(local_deno, deno_dst)
            print(f"[vendor] deno.exe скопирован из {local_deno} -> {deno_dst}")
        else:
            zip_path = root / "cache" / "deno-win64.zip"
            _download_file(DENO_ZIP_URL, zip_path, "deno-x86_64-pc-windows-msvc.zip")
            with zipfile.ZipFile(zip_path, "r") as zf:
                member = next((m for m in zf.namelist() if m.lower().endswith("deno.exe")), None)
                if not member:
                    raise RuntimeError("В архиве deno не найден deno.exe")
                with zf.open(member) as src_f, deno_dst.open("wb") as out_f:
                    shutil.copyfileobj(src_f, out_f)
            print(f"[vendor] deno.exe распакован -> {deno_dst}")
    else:
        print(f"[vendor] deno.exe уже подготовлен: {deno_dst}")

    # 4. YuNet ONNX для автопоиска вебки
    yunet_dst = REPO_ROOT / "assets" / "models" / "yunet.onnx"
    yunet_dst.parent.mkdir(parents=True, exist_ok=True)
    if not yunet_dst.is_file() or yunet_dst.stat().st_size < 50_000:
        cached_candidates = list((REPO_ROOT / "models_cache").rglob("*yunet*.onnx")) if (REPO_ROOT / "models_cache").is_dir() else []
        if cached_candidates:
            shutil.copy2(cached_candidates[0], yunet_dst)
            print(f"[vendor] yunet.onnx скопирован из кэша -> {yunet_dst}")
        else:
            _download_file(YUNET_URL, yunet_dst, "yunet.onnx")
    else:
        print(f"[vendor] yunet.onnx на месте: {yunet_dst}")

    return bin_dir


if __name__ == "__main__":
    prepare_vendor()
