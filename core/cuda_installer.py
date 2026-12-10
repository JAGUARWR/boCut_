"""Разовая докачка CUDA-библиотек (cuBLAS/cuDNN) из PyPI в папку данных.

Зачем: `ctranslate2`/`faster-whisper` требуют cublas64_12.dll и cudnn64_9.dll.
Класть их в Setup.exe нельзя (раздувает установщик), поэтому библиотеки
докачиваются один раз с официального PyPI прямо в `%LOCALAPPDATA%\\boCut\\bin`
и подключаются через `os.add_dll_directory` без перезапуска студии.

Никаких pip/venv: только urllib + zipfile, поэтому работает и в собранном
Setup.exe. Тесты полностью офлайн — сеть подменяется.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import network, runtime

PYPI_JSON_URL = "https://pypi.org/pypi/{package}/json"

# Что именно нужно ctranslate2 4.9 на Windows (CUDA 12 + cuDNN 9).
# Порядок важен: сначала cuBLAS (без него падает уже на старте), затем cuDNN.
PACKAGES: tuple[dict, ...] = (
    {
        "package": "nvidia-cublas-cu12",
        "dlls": ("cublas64_12.dll", "cublasLt64_12.dll"),
        "weight": 45,
    },
    {
        "package": "nvidia-cudnn-cu12",
        "dlls": (
            "cudnn64_9.dll",
            "cudnn_graph64_9.dll",
            "cudnn_ops64_9.dll",
            "cudnn_engines_precompiled64_9.dll",
            "cudnn_engines_runtime_compiled64_9.dll",
            "cudnn_heuristic64_9.dll",
            "cudnn_adv64_9.dll",
        ),
        "weight": 55,
    },
)

_DLL_RE = re.compile(r"^[\w.+-]+64_\d+\.dll$", re.IGNORECASE)

_INSTALL_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_STATE: dict = {
    "installing": False,
    "progress_pct": 0.0,
    "stage": "",
    "error": "",
    "finished": False,
}


class CudaInstallCancelled(RuntimeError):
    """Пользователь отменил докачку (или отменилась нарезка)."""


def dll_dir() -> Path:
    """Куда кладём DLL: %LOCALAPPDATA%\\boCut\\bin (user_data_dir/bin)."""
    return runtime.user_data_dir() / "bin"


def has_nvidia_gpu() -> bool:
    """Есть ли карта NVIDIA (не требует установленных CUDA-библиотек)."""
    try:
        if runtime.get_nvidia_vram_mb() > 0:
            return True
    except Exception:
        pass
    return shutil.which("nvidia-smi") is not None


def get_state() -> dict:
    with _STATE_LOCK:
        return dict(_STATE)


def _set_state(**kwargs) -> None:
    with _STATE_LOCK:
        _STATE.update(kwargs)


def _reset_state() -> None:
    with _STATE_LOCK:
        _STATE.update({"installing": False, "progress_pct": 0.0, "stage": "", "error": "", "finished": False})


def _is_cancelled(cancel_event) -> bool:
    return cancel_event is not None and cancel_event.is_set()


class _HttpxStreamResponse:
    """Адаптер потокового ответа httpx к интерфейсу .headers / .read(n) / with."""

    def __init__(self, client: Any, resp_cm: Any, resp: Any) -> None:
        self._client = client
        self._resp_cm = resp_cm
        self._resp = resp
        self.headers = resp.headers
        self._iter = resp.iter_bytes(chunk_size=1024 * 256)
        self._buf = bytearray()

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            chunks = [bytes(self._buf)]
            self._buf.clear()
            chunks.extend(self._iter)
            return b"".join(chunks)
        while len(self._buf) < n:
            try:
                chunk = next(self._iter)
                if chunk:
                    self._buf.extend(chunk)
            except StopIteration:
                break
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args) -> bool:
        try:
            self._resp_cm.__exit__(*args)
        finally:
            self._client.close()
        return False


def _open_url(url: str, proxy: str | None, timeout: float = 60.0):
    import httpx

    client_kwargs: dict[str, Any] = {
        "timeout": timeout,
        "follow_redirects": True,
        "headers": {"User-Agent": "boCut-Studio/1.0", "Accept": "*/*"},
    }
    if proxy:
        client_kwargs["proxy"] = proxy
    try:
        client = httpx.Client(**client_kwargs)
    except Exception as exc:
        if proxy and ("socks" in str(exc).lower() or "scheme" in str(exc).lower()):
            client_kwargs.pop("proxy", None)
            client = httpx.Client(**client_kwargs)
        else:
            raise
    resp_cm = client.stream("GET", url)
    try:
        resp = resp_cm.__enter__()
        resp.raise_for_status()
    except BaseException:
        try:
            resp_cm.__exit__(None, None, None)
        finally:
            client.close()
        raise
    return _HttpxStreamResponse(client, resp_cm, resp)


def _fetch_json(url: str, proxy: str | None) -> dict:
    with _open_url(url, proxy, timeout=30.0) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8", errors="replace"))


def _version_key(value: str) -> tuple:
    parts: list[int] = []
    for chunk in re.split(r"[.\-+]", str(value or "")):
        parts.append(int(chunk) if chunk.isdigit() else 0)
    return tuple(parts)


def _wheel_from_files(files: list[dict], version: str = "") -> dict | None:
    candidates: list[dict] = []
    for item in files or []:
        filename = str(item.get("filename") or "")
        if not filename.endswith(".whl") or "win_amd64" not in filename:
            continue
        if item.get("yanked"):
            continue
        sha = str((item.get("digests") or {}).get("sha256") or "").lower()
        url = str(item.get("url") or "")
        if not url or not sha:
            continue
        candidates.append({
            "filename": filename,
            "url": url,
            "sha256": sha,
            "size": int(item.get("size") or 0),
            "version": version,
        })
    if not candidates:
        return None
    candidates.sort(key=lambda c: (0 if "py3-none" in c["filename"] else 1, len(c["filename"])))
    return candidates[0]


def select_wheel(payload: dict) -> dict | None:
    """Выбирает САМУЮ СВЕЖУЮ версию, у которой есть win_amd64 .whl с sha256.

    Важно: у новых релизов nvidia-* Windows-колёс может не быть вовсе
    (например, nvidia-cublas-cu12 12.9.3 содержит только manylinux),
    поэтому одних payload["urls"] недостаточно — просматриваем releases.
    """
    releases = payload.get("releases") or {}
    if releases:
        best: tuple[tuple, dict] | None = None
        for version, files in releases.items():
            wheel = _wheel_from_files(files, version)
            if wheel is None:
                continue
            key = _version_key(version)
            if best is None or key > best[0]:
                best = (key, wheel)
        if best is not None:
            return best[1]
    return _wheel_from_files(payload.get("urls") or [], str((payload.get("info") or {}).get("version") or ""))


def _download(url: str, dest: Path, expected_sha: str, *, proxy: str | None, cancel_event=None,
              on_chunk: Callable[[int, int | None], None] | None = None) -> None:
    digest = hashlib.sha256()
    dest.parent.mkdir(parents=True, exist_ok=True)
    received = 0
    with _open_url(url, proxy, timeout=120.0) as resp:
        total_hdr = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
        total = int(total_hdr) if total_hdr and str(total_hdr).isdigit() else None
        with dest.open("wb") as fh:
            while True:
                if _is_cancelled(cancel_event):
                    raise CudaInstallCancelled("Загрузка CUDA отменена")
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                fh.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if on_chunk is not None:
                    on_chunk(received, total)
    actual = digest.hexdigest()
    if actual.lower() != expected_sha.lower():
        raise RuntimeError(f"SHA-256 не совпал для {dest.name}: ожидалось {expected_sha[:12]}…, получено {actual[:12]}…")


def _extract_dlls(whl_path: Path, wanted: tuple[str, ...], dest_dir: Path) -> list[str]:
    """Распаковывает только нужные .dll атомарно (tmp + os.replace)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    wanted_lower = {w.lower() for w in wanted}
    extracted: list[str] = []
    with zipfile.ZipFile(whl_path) as zf:
        for member in zf.namelist():
            base = member.replace("\\", "/").split("/")[-1]
            if not base.lower().endswith(".dll"):
                continue
            if base.lower() not in wanted_lower and not _DLL_RE.match(base):
                continue
            if base.lower() not in wanted_lower:
                # чужие DLL из пакета (например, *_8.dll) не нужны
                continue
            target = dest_dir / base
            tmp = dest_dir / f".{base}.tmp"
            try:
                with zf.open(member) as src, tmp.open("wb") as out:
                    shutil.copyfileobj(src, out)
                os.replace(tmp, target)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            extracted.append(base)
    return extracted


def _install_one(spec: dict, *, dest: Path, proxy: str | None, cancel_event,
                 on_progress: Callable[[float, str], None] | None, base_pct: float, span: float) -> list[str]:
    package = spec["package"]
    if on_progress:
        on_progress(base_pct, f"Поиск {package} на PyPI…")
    payload = _fetch_json(PYPI_JSON_URL.format(package=package), proxy)
    wheel = select_wheel(payload)
    if wheel is None:
        raise RuntimeError(f"Не найден win_amd64 wheel для {package}")
    version = str(wheel.get("version") or (payload.get("info") or {}).get("version") or "")
    if on_progress:
        on_progress(base_pct, f"Скачивание {package} {version}…")

    tmp_whl = dest / f".{package}.whl.tmp"
    try:
        def _chunk(received: int, total: int | None) -> None:
            if on_progress and total:
                share = min(1.0, received / max(1, total))
                on_progress(base_pct + span * share * 0.9, f"Скачивание {package} {version}…")

        _download(
            wheel["url"], tmp_whl, wheel["sha256"],
            proxy=proxy, cancel_event=cancel_event, on_chunk=_chunk,
        )
        if on_progress:
            on_progress(base_pct + span * 0.92, f"Распаковка {package}…")
        return _extract_dlls(tmp_whl, tuple(spec["dlls"]), dest)
    finally:
        try:
            tmp_whl.unlink(missing_ok=True)
        except OSError:
            pass


def install_cuda_dlls(
    on_progress: Callable[[float, str], None] | None = None,
    cancel_event=None,
    *,
    force: bool = False,
) -> dict:
    """Ставит CUDA-библиотеки в user_data_dir/bin. Возвращает {ok, error, installed}."""
    from core import transcriber  # локально: циклического импорта на уровне модуля нет

    if not _INSTALL_LOCK.acquire(blocking=not force):
        return {"ok": False, "error": "Установка уже выполняется", "installed": []}
    try:
        dest = dll_dir()
        _reset_state()
        _set_state(installing=True, stage="Проверка библиотек…")
        if not force and transcriber._cuda_runtime_problem() is None:
            _set_state(installing=False, finished=True, progress_pct=100.0, stage="Готово")
            return {"ok": True, "error": "", "installed": []}

        proxy = None
        try:
            proxy = network.resolve_active_proxy(probe_local=True)
        except Exception:
            proxy = None

        def _emit_progress(pct: float, stage: str) -> None:
            clamped = max(0.0, min(100.0, float(pct)))
            _set_state(progress_pct=clamped, stage=stage)
            if on_progress is not None:
                on_progress(clamped, stage)

        installed: list[str] = []
        total_weight = sum(int(s["weight"]) for s in PACKAGES) or 100
        done_weight = 0.0
        for spec in PACKAGES:
            # Уже готово после предыдущего пакета — не тянем лишние сотни МБ.
            if done_weight > 0 and transcriber._cuda_runtime_problem() is None:
                break
            span = 100.0 * int(spec["weight"]) / total_weight
            base = done_weight
            installed.extend(
                _install_one(
                    spec, dest=dest, proxy=proxy, cancel_event=cancel_event,
                    on_progress=_emit_progress, base_pct=base, span=span,
                )
            )
            done_weight += span

        _set_state(stage="Подключаю библиотеки…", progress_pct=98.0)
        transcriber.refresh_cuda_dll_dirs()
        missing = transcriber._cuda_runtime_problem()
        if missing:
            raise RuntimeError(f"после установки всё ещё не найдено: {missing}")
        _set_state(installing=False, finished=True, progress_pct=100.0, stage="Готово", error="")
        return {"ok": True, "error": "", "installed": installed}
    except CudaInstallCancelled:
        _set_state(installing=False, stage="Отменено")
        raise
    except Exception as exc:
        msg = str(exc)[:300] or exc.__class__.__name__
        _set_state(installing=False, error=msg, stage="Ошибка")
        return {"ok": False, "error": msg, "installed": []}
    finally:
        with _STATE_LOCK:
            _STATE["installing"] = False
        _INSTALL_LOCK.release()
