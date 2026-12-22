"""Универсальный установщик whisper.cpp (Vulkan) для AMD и Intel GPU.

По архитектуре повторяет `core/cuda_installer.py`:
- бинарник и DLL скачиваются один раз в `user_data_dir()/bin/whisper-vulkan`;
- загрузка идёт потоково через httpx с поддержкой прокси (`resolve_active_proxy`);
- работает с любыми видеокартами AMD / Intel без хардкода под модель GPU;
- поддерживает переменную окружения `BOCUT_WHISPER_VULKAN_BIN`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import cuda_installer, hardware, network, runtime

OFFICIAL_RELEASES_API = "https://api.github.com/repos/ggml-org/whisper.cpp/releases"
FALLBACK_VULKAN_REPOS: tuple[str, ...] = (
    "jerryshell/whisper.cpp-windows-vulkan-bin",
)

_INSTALL_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_STATE: dict[str, Any] = {
    "installing": False,
    "progress_pct": 0.0,
    "stage": "",
    "error": "",
    "finished": False,
}


class VulkanInstallCancelled(RuntimeError):
    """Установка Vulkan whisper.cpp отменена."""


def vulkan_dir() -> Path:
    """Каталог установки whisper.cpp Vulkan: user_data_dir()/bin/whisper-vulkan."""
    return runtime.user_data_dir() / "bin" / "whisper-vulkan"


def get_state() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_STATE)


def _set_state(**kwargs: Any) -> None:
    with _STATE_LOCK:
        _STATE.update(kwargs)


def _reset_state() -> None:
    with _STATE_LOCK:
        _STATE.update(
            {
                "installing": False,
                "progress_pct": 0.0,
                "stage": "",
                "error": "",
                "finished": False,
            }
        )


def _is_cancelled(cancel_event: Any) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def find_vulkan_binary() -> Path | None:
    """Ищет рабочий whisper-cli.exe с ggml-vulkan.dll (env или user_data_dir)."""
    env_bin = runtime.clean_path_str(os.environ.get("BOCUT_WHISPER_VULKAN_BIN"))
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p

    base = vulkan_dir()
    if not base.is_dir():
        return None
    direct = base / "whisper-cli.exe"
    if direct.is_file() and (base / "ggml-vulkan.dll").is_file():
        return direct
    for exe in base.rglob("whisper-cli.exe"):
        if exe.is_file() and (exe.parent / "ggml-vulkan.dll").is_file():
            return exe
    return None


def detect_vulkan_gpu_info() -> dict[str, Any]:
    """Универсально определяет наличие non-NVIDIA GPU (AMD / Intel) на хосте."""
    has_nvidia = cuda_installer.has_nvidia_gpu()
    gpu_name = ""
    try:
        hw = hardware.detect_hardware()
        gpu_name = str(getattr(hw, "gpu_name", "") or "").strip()
    except Exception:
        gpu_name = ""

    low = gpu_name.lower()
    if not has_nvidia and ("nvidia" in low or "geforce" in low or "rtx " in low or "gtx " in low):
        has_nvidia = True

    supported = bool(not has_nvidia and gpu_name)
    return {
        "has_nvidia_gpu": has_nvidia,
        "gpu_name": gpu_name,
        "supported": supported,
    }


def get_vulkan_whisper_status() -> dict[str, Any]:
    """Возвращает текущее состояние установки и поддержки Vulkan whisper.cpp."""
    bin_path = find_vulkan_binary()
    gpu_info = detect_vulkan_gpu_info()
    state = get_state()
    return {
        "installed": bool(bin_path is not None),
        "installing": bool(state.get("installing")),
        "progress_pct": float(state.get("progress_pct") or 0.0),
        "stage": str(state.get("stage") or ""),
        "error": str(state.get("error") or ""),
        "binary_path": str(bin_path) if bin_path else "",
        "install_dir": str(vulkan_dir()),
        "gpu_name": gpu_info["gpu_name"],
        "has_nvidia_gpu": gpu_info["has_nvidia_gpu"],
        "supported": gpu_info["supported"],
    }


def _pick_vulkan_zip_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Выбирает Windows x64 Vulkan .zip ассет из списка релиз-артефактов GitHub."""
    candidates: list[dict[str, Any]] = []
    for a in assets or []:
        name = str(a.get("name") or "")
        low = name.lower()
        url = str(a.get("browser_download_url") or "")
        if not url or not low.endswith(".zip"):
            continue
        if "vulkan" not in low or "win" not in low:
            continue
        if "arm64" in low or "win32" in low:
            continue
        candidates.append(
            {
                "name": name,
                "url": url,
                "size": int(a.get("size") or 0),
            }
        )
    if not candidates:
        return None
    candidates.sort(key=lambda c: (0 if ("x64" in c["name"].lower() or "win64" in c["name"].lower()) else 1, len(c["name"])))
    return candidates[0]


def _fetch_json(url: str, proxy: str | None) -> Any:
    import httpx

    kwargs: dict[str, Any] = {
        "timeout": 20.0,
        "follow_redirects": True,
        "headers": {"User-Agent": "boCut-Studio/1.0", "Accept": "application/vnd.github+json"},
    }
    if proxy:
        kwargs["proxy"] = proxy
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:
        if proxy and ("socks" in str(exc).lower() or "scheme" in str(exc).lower()):
            kwargs.pop("proxy", None)
            with httpx.Client(**kwargs) as client:
                resp = client.get(url)
                resp.raise_for_status()
                return resp.json()
        raise


def discover_vulkan_release_asset(proxy: str | None) -> dict[str, Any]:
    """Ищет Windows x64 Vulkan zip сначала в `ggml-org/whisper.cpp`, затем в зеркалах."""
    try:
        official = _fetch_json(f"{OFFICIAL_RELEASES_API}?per_page=3", proxy)
        if isinstance(official, list):
            for rel in official:
                if not isinstance(rel, dict):
                    continue
                picked = _pick_vulkan_zip_asset(rel.get("assets") or [])
                if picked is not None:
                    picked["source"] = f"ggml-org/whisper.cpp ({rel.get('tag_name') or 'latest'})"
                    return picked
    except Exception:
        pass

    last_exc: Exception | None = None
    for repo in FALLBACK_VULKAN_REPOS:
        try:
            rel = _fetch_json(f"https://api.github.com/repos/{repo}/releases/latest", proxy)
            if isinstance(rel, dict):
                picked = _pick_vulkan_zip_asset(rel.get("assets") or [])
                if picked is not None:
                    picked["source"] = f"{repo} ({rel.get('tag_name') or 'latest'})"
                    return picked
        except Exception as exc:
            last_exc = exc
            continue

    raise RuntimeError(
        f"Не найден готовый Windows x64 Vulkan архив whisper.cpp на GitHub: {last_exc or 'нет подходящих ассетов'}"
    )


def _stream_download(
    url: str,
    dest: Path,
    *,
    proxy: str | None,
    cancel_event: Any = None,
    on_chunk: Callable[[int, int | None], None] | None = None,
) -> None:
    import httpx

    kwargs: dict[str, Any] = {
        "timeout": 120.0,
        "follow_redirects": True,
        "headers": {"User-Agent": "boCut-Studio/1.0", "Accept": "*/*"},
    }
    if proxy:
        kwargs["proxy"] = proxy
    try:
        client = httpx.Client(**kwargs)
    except Exception as exc:
        if proxy and ("socks" in str(exc).lower() or "scheme" in str(exc).lower()):
            kwargs.pop("proxy", None)
            client = httpx.Client(**kwargs)
        else:
            raise

    dest.parent.mkdir(parents=True, exist_ok=True)
    received = 0
    try:
        with client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                total_hdr = resp.headers.get("Content-Length")
                total = int(total_hdr) if total_hdr and str(total_hdr).isdigit() else None
                with dest.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        if _is_cancelled(cancel_event):
                            raise VulkanInstallCancelled("Установка Vulkan whisper.cpp отменена")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        received += len(chunk)
                        if on_chunk is not None:
                            on_chunk(received, total)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _verify_vulkan_cli(exe_path: Path) -> None:
    proc = subprocess.run(
        [str(exe_path), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20.0,
        env=runtime.clean_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "")[-240:]
        raise RuntimeError(f"whisper-cli.exe не запустился (код {proc.returncode}): {detail}")


def _extract_vulkan_archive(zip_path: Path, stage_dir: Path) -> Path:
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        lower_names = {Path(n).name.lower() for n in names if not n.endswith("/")}
        if "whisper-cli.exe" not in lower_names or "ggml-vulkan.dll" not in lower_names:
            raise RuntimeError("Архив Vulkan не содержит whisper-cli.exe и ggml-vulkan.dll")
        for info in zf.infolist():
            if info.is_dir():
                continue
            member_path = Path(info.filename)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RuntimeError(f"Небезопасный путь в архиве: {info.filename}")
            target = (stage_dir / member_path).resolve()
            if not str(target).startswith(str(stage_dir.resolve())):
                raise RuntimeError(f"Выход за пределы каталога распаковки: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)

    for exe in stage_dir.rglob("whisper-cli.exe"):
        if exe.is_file() and (exe.parent / "ggml-vulkan.dll").is_file():
            return exe.parent
    raise RuntimeError("После распаковки не найдены whisper-cli.exe и ggml-vulkan.dll в одной папке")


def install_vulkan_whisper(
    *,
    force: bool = False,
    on_progress: Callable[[float, str], None] | None = None,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """Скачивает и устанавливает whisper.cpp Vulkan в `user_data_dir()/bin/whisper-vulkan`."""
    if not _INSTALL_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "error": "Установка Vulkan-движка уже выполняется",
            "status": get_vulkan_whisper_status(),
        }

    def _emit(pct: float, stage: str) -> None:
        clamped = max(0.0, min(100.0, float(pct)))
        _set_state(installing=True, progress_pct=clamped, stage=stage, error="", finished=False)
        if on_progress is not None:
            on_progress(clamped, stage)

    tmp_dir: Path | None = None
    try:
        if not force:
            existing = find_vulkan_binary()
            if existing is not None:
                _set_state(installing=False, progress_pct=100.0, stage="Готово", error="", finished=True)
                return {"ok": True, "already_ready": True, "binary_path": str(existing)}

        if _is_cancelled(cancel_event):
            raise VulkanInstallCancelled("Установка Vulkan whisper.cpp отменена")

        _emit(2.0, "Поиск релиза whisper.cpp (Vulkan)…")
        proxy = network.resolve_active_proxy(probe_local=True)
        asset = discover_vulkan_release_asset(proxy)

        target_dir = vulkan_dir()
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix=".vulkan_tmp_", dir=str(target_dir.parent)))
        zip_tmp = tmp_dir / "whisper-vulkan.zip.tmp"
        stage_dir = tmp_dir / "extracted"
        stage_dir.mkdir(parents=True, exist_ok=True)

        source_label = asset.get("source") or "GitHub"
        _emit(5.0, f"Скачивание {source_label}…")

        expected_size = int(asset.get("size") or 0)

        def _on_chunk(rec: int, total: int | None) -> None:
            tot = total or expected_size
            if tot and tot > 0:
                frac = min(1.0, rec / tot)
                mb_r = rec / (1024 * 1024)
                mb_t = tot / (1024 * 1024)
                _emit(5.0 + frac * 75.0, f"Скачивание Vulkan ({mb_r:.1f} / {mb_t:.1f} МБ)…")
            else:
                _emit(35.0, f"Скачивание Vulkan ({rec / (1024 * 1024):.1f} МБ)…")

        _stream_download(
            str(asset["url"]),
            zip_tmp,
            proxy=proxy,
            cancel_event=cancel_event,
            on_chunk=_on_chunk,
        )

        _emit(84.0, "Распаковка архива whisper.cpp (Vulkan)…")
        root_bin_dir = _extract_vulkan_archive(zip_tmp, stage_dir)
        _emit(92.0, "Проверка запуска whisper-cli.exe…")
        _verify_vulkan_cli(root_bin_dir / "whisper-cli.exe")

        _emit(96.0, "Сохранение файлов…")
        backup_dir = target_dir.with_name(f".{target_dir.name}.bak_{int(time.time() * 1000)}")
        if target_dir.exists():
            shutil.move(str(target_dir), str(backup_dir))
        try:
            shutil.move(str(root_bin_dir), str(target_dir))
        except Exception:
            if backup_dir.exists() and not target_dir.exists():
                shutil.move(str(backup_dir), str(target_dir))
            raise
        finally:
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        installed_bin = find_vulkan_binary()
        _set_state(installing=False, progress_pct=100.0, stage="Готово", error="", finished=True)
        return {
            "ok": True,
            "binary_path": str(installed_bin) if installed_bin else str(target_dir / "whisper-cli.exe"),
            "source": source_label,
        }
    except VulkanInstallCancelled as exc:
        _set_state(installing=False, progress_pct=0.0, stage="", error=str(exc), finished=False)
        return {"ok": False, "cancelled": True, "error": str(exc)}
    except Exception as exc:
        err_msg = str(exc) or exc.__class__.__name__
        _set_state(installing=False, progress_pct=0.0, stage="", error=err_msg, finished=False)
        return {"ok": False, "error": err_msg}
    finally:
        if tmp_dir is not None and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        _INSTALL_LOCK.release()
