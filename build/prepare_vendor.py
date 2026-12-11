"""Подготовка сторонних бинарников и моделей boCut Studio.

Два режима:
  - ensure_binaries(bin_dir, models_dir): скачивает недостающие ffmpeg/ffprobe/
    yt-dlp/deno в bin_dir (для терминальной установки, без Nuitka);
  - prepare_vendor(build_root): готовит vendor/bin для релизной сборки.

Умеет подхватывать системный прокси Windows и не перекачивает уже скачанные файлы.
"""
from __future__ import annotations

import shutil
import sys
import time
import zipfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.downloader import _system_proxy  # noqa: E402

# Консоль Windows по умолчанию cp1252: русский вывод в лог/файл иначе падает
# с UnicodeEncodeError при неинтерактивном запуске установщика.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

YTDLP_EXE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
DENO_ZIP_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
FFMPEG_ZIP_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)


RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_RETRIES = 5
DEFAULT_BACKOFF = 3.0


def _cleanup_partial(paths: tuple[Path, ...]) -> None:
    """Убирает недокачанные файлы, чтобы следующая попытка не продолжила битый архив."""
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:  # файл занят антивирусом и т.п. — не валим загрузку
            print(f"[vendor] Не удалось удалить {path}: {exc}")


def _download_file(
    url: str,
    dest: Path,
    label: str,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
) -> None:
    """Скачивает файл с ретраями на временные сбои (5xx, 429, таймауты, обрывы).

    retries — общее число попыток, backoff — базовая пауза в секундах
    (3, 6, 12, 24, ...). Постоянные клиентские ошибки (4xx) не повторяются.
    """
    attempts = max(1, int(retries))
    base_delay = max(0.0, float(backoff))
    proxy = _system_proxy()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[vendor] Скачивание {label}: {url}")
    client_kwargs: dict = {"follow_redirects": True, "timeout": 300.0}
    if proxy:
        client_kwargs["proxy"] = proxy

    last_error: Exception | None = None
    _cleanup_partial((tmp,))  # хвост от прерванного прошлого запуска
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            # Перед повтором убираем и .part, и целевой файл: иначе после
            # обрыва на диск попадёт битый архив.
            _cleanup_partial((tmp, dest))
        try:
            with httpx.Client(**client_kwargs) as client:
                with client.stream("GET", url, headers={"User-Agent": "boCut-Installer/1.0"}) as resp:
                    resp.raise_for_status()
                    with tmp.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                            if chunk:
                                fh.write(chunk)
            tmp.replace(dest)
            print(f"[vendor] Готово: {dest} ({dest.stat().st_size / (1024 * 1024):.1f} МБ)")
            return
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status not in RETRY_STATUSES:
                print(f"[vendor] {label}: HTTP {status}, повтор не поможет")
                raise
            last_error = exc
            reason = f"HTTP {status}"
        except httpx.TransportError as exc:
            # Сюда входят TimeoutException, RemoteProtocolError, обрывы соединения.
            last_error = exc
            reason = f"{type(exc).__name__}: {exc}"

        if attempt >= attempts:
            break
        delay = base_delay * (2 ** (attempt - 1))
        print(
            f"[vendor] Попытка {attempt}/{attempts} для {label} не удалась ({reason}). "
            f"Повтор через {delay:.0f} с"
        )
        time.sleep(delay)

    print(f"[vendor] Не удалось скачать {label} за {attempts} попыток")
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"Не удалось скачать {label}: {url}")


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


def _extract_zip_exe(zip_path: Path, wanted: set[str], bin_dir: Path) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            base = member.replace("\\", "/").split("/")[-1].lower()
            if base in wanted:
                target = bin_dir / base
                with zf.open(member) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)


def ensure_binaries(bin_dir: Path, models_dir: Path | None = None) -> Path:
    """Гарантирует наличие ffmpeg/ffprobe/yt-dlp/deno в bin_dir (скачивает недостающие)."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = bin_dir.parent / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 1. ffmpeg + ffprobe: локальная копия или официальный BtbN build (NVENC + ffprobe).
    ff_ok = (bin_dir / "ffmpeg.exe").is_file() and (bin_dir / "ffprobe.exe").is_file()
    if not ff_ok:
        local_ff = _find_local_exe("ffmpeg.exe")
        local_fp = _find_local_exe("ffprobe.exe")
        if local_ff and local_fp:
            shutil.copy2(local_ff, bin_dir / "ffmpeg.exe")
            shutil.copy2(local_fp, bin_dir / "ffprobe.exe")
            print(f"[vendor] ffmpeg/ffprobe скопированы из {local_ff.parent}")
        else:
            zip_path = cache_dir / "ffmpeg-win64-gpl.zip"
            if not zip_path.is_file() or zip_path.stat().st_size < 10_000_000:
                _download_file(FFMPEG_ZIP_URL, zip_path, "ffmpeg-win64-gpl.zip")
            _extract_zip_exe(zip_path, {"ffmpeg.exe", "ffprobe.exe"}, bin_dir)
            zip_path.unlink(missing_ok=True)
    else:
        print("[vendor] ffmpeg/ffprobe уже на месте")

    # 2. yt-dlp.exe
    ytdlp_dst = bin_dir / "yt-dlp.exe"
    if not ytdlp_dst.is_file() or ytdlp_dst.stat().st_size < 1_000_000:
        _download_file(YTDLP_EXE_URL, ytdlp_dst, "yt-dlp.exe")
    else:
        print("[vendor] yt-dlp.exe уже на месте")

    # 3. deno.exe
    deno_dst = bin_dir / "deno.exe"
    if not deno_dst.is_file() or deno_dst.stat().st_size < 1_000_000:
        local_deno = _find_local_exe("deno.exe")
        if local_deno:
            shutil.copy2(local_deno, deno_dst)
            print(f"[vendor] deno.exe скопирован из {local_deno}")
        else:
            zip_path = cache_dir / "deno-win64.zip"
            if not zip_path.is_file() or zip_path.stat().st_size < 1_000_000:
                _download_file(DENO_ZIP_URL, zip_path, "deno-x86_64-pc-windows-msvc.zip")
            _extract_zip_exe(zip_path, {"deno.exe"}, bin_dir)
            zip_path.unlink(missing_ok=True)
    else:
        print("[vendor] deno.exe уже на месте")

    # 4. YuNet ONNX для автопоиска вебки / умного кропа.
    if models_dir is not None:
        models_dir = Path(models_dir)
        models_dir.mkdir(parents=True, exist_ok=True)
        yunet_dst = models_dir / "yunet.onnx"
        if not yunet_dst.is_file() or yunet_dst.stat().st_size < 50_000:
            _download_file(YUNET_URL, yunet_dst, "yunet.onnx")
        else:
            print("[vendor] yunet.onnx уже на месте")

    return bin_dir


def prepare_vendor(build_root: Path | None = None) -> Path:
    """Режим релизной сборки: vendor/bin внутри BUILD_ROOT (кэши на диске сборки)."""
    from build.build_common import configure_build_env

    root = configure_build_env(build_root)
    bin_dir = root / "vendor" / "bin"
    ensure_binaries(bin_dir, models_dir=REPO_ROOT / "assets" / "models")
    return bin_dir


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Подготовка бинарников boCut")
    parser.add_argument("--bin-dir", help="Целевая папка bin (терминальная установка)")
    parser.add_argument("--models-dir", help="Папка models для yunet.onnx")
    args = parser.parse_args()
    if args.bin_dir:
        ensure_binaries(
            Path(args.bin_dir),
            Path(args.models_dir) if args.models_dir else None,
        )
    else:
        prepare_vendor()
