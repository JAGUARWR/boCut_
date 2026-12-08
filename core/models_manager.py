"""Менеджер локальных моделей boCut (ASCII-кэш, загрузка через прокси, статус и удаление)."""
from __future__ import annotations

import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from core import network, paths, runtime

log = logging.getLogger("core.models_manager")

MODEL_REGISTRY: dict[str, dict[str, Any]] = {
    "e5_small_onnx": {
        "key": "e5_small_onnx",
        "name": "Умный поиск (Multilingual-E5 ONNX)",
        "repo_id": "Xenova/multilingual-e5-small",
        "files": {
            "onnx/model_quantized.onnx": "model_quantized.onnx",
            "tokenizer.json": "tokenizer.json",
        },
        "approx_mb": 120,
        "description": "Находит цельные истории, сильное начало и смысловые границы",
    },
    "whisper_large_v3_turbo": {
        "key": "whisper_large_v3_turbo",
        "name": "Whisper large-v3-turbo",
        "repo_id": "deepdml/faster-whisper-large-v3-turbo-ct2",
        "approx_mb": 1600,
        "description": "Максимальная точность русской речи и пунктуации (GPU >= 6 ГБ)",
    },
}

_locks_guard = threading.Lock()
_model_locks: dict[str, threading.Lock] = {}
_downloading_keys: set[str] = set()
_download_errors: dict[str, str] = {}


def _get_lock(model_key: str) -> threading.Lock:
    with _locks_guard:
        if model_key not in _model_locks:
            _model_locks[model_key] = threading.Lock()
        return _model_locks[model_key]


def models_base_dir() -> Path:
    """Гарантированный ASCII-каталог хранения локальных моделей."""
    base = runtime.ascii_cache_dir() / "models"
    base.mkdir(parents=True, exist_ok=True)
    return base


def model_dir(model_key: str) -> Path:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    return models_base_dir() / model_key


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def is_e5_installed() -> bool:
    mdir = models_base_dir() / "e5_small_onnx"
    onnx_p = mdir / "model_quantized.onnx"
    tok_p = mdir / "tokenizer.json"
    try:
        return (
            onnx_p.is_file()
            and onnx_p.stat().st_size > 10_000_000
            and tok_p.is_file()
            and tok_p.stat().st_size > 1_000
        )
    except OSError:
        return False


def _find_whisper_turbo_dir() -> Path | None:
    from core import transcriber

    for root in (models_base_dir() / "whisper_large_v3_turbo", Path(paths.MODELS_CACHE_DIR)):
        if transcriber._is_valid_model_dir(root):
            return root
    found = transcriber._find_valid_cached_snapshot("large-v3-turbo", Path(paths.MODELS_CACHE_DIR))
    if found is not None:
        return found
    return transcriber._find_valid_cached_snapshot(
        "deepdml/faster-whisper-large-v3-turbo-ct2",
        Path(paths.MODELS_CACHE_DIR),
    )


def is_model_installed(model_key: str) -> bool:
    if model_key == "e5_small_onnx":
        return is_e5_installed()
    if model_key == "whisper_large_v3_turbo":
        return _find_whisper_turbo_dir() is not None
    raise KeyError(f"Неизвестная модель: {model_key}")


def get_model_status(model_key: str) -> dict[str, Any]:
    meta = MODEL_REGISTRY[model_key]
    installed = is_model_installed(model_key)
    downloading = model_key in _downloading_keys
    if downloading:
        status = "downloading"
    elif installed:
        status = "installed"
    else:
        status = "not_installed"

    size_bytes = 0
    if installed:
        if model_key == "e5_small_onnx":
            size_bytes = _dir_size_bytes(models_base_dir() / "e5_small_onnx")
        else:
            tdir = _find_whisper_turbo_dir()
            if tdir is not None:
                size_bytes = _dir_size_bytes(tdir)

    return {
        "key": model_key,
        "name": meta["name"],
        "description": meta["description"],
        "approx_mb": meta["approx_mb"],
        "status": status,
        "size_bytes": size_bytes,
        "error": _download_errors.get(model_key, ""),
    }


def list_models_status() -> list[dict[str, Any]]:
    return [get_model_status(k) for k in MODEL_REGISTRY]


def _hf_download_file(
    repo_id: str,
    repo_filename: str,
    dst_path: Path,
    *,
    proxy: str | None = None,
) -> None:
    from huggingface_hub import hf_hub_download

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = dst_path.parent / ".hf_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    part_path = dst_path.with_name(dst_path.name + ".part")

    endpoints: list[str | None] = [None, "https://hf-mirror.com"]
    last_exc: Exception | None = None
    prev_http = os.environ.get("HTTP_PROXY")
    prev_https = os.environ.get("HTTPS_PROXY")
    prev_ep = os.environ.get("HF_ENDPOINT")
    try:
        if proxy:
            os.environ["HTTP_PROXY"] = proxy
            os.environ["HTTPS_PROXY"] = proxy
        for ep in endpoints:
            if ep:
                os.environ["HF_ENDPOINT"] = ep
            elif "HF_ENDPOINT" in os.environ:
                os.environ.pop("HF_ENDPOINT", None)
            try:
                cached = hf_hub_download(
                    repo_id=repo_id,
                    filename=repo_filename,
                    cache_dir=str(tmp_dir),
                    force_download=False,
                )
                shutil.copy2(cached, part_path)
                part_path.replace(dst_path)
                return
            except Exception as exc:
                last_exc = exc
                continue
    finally:
        if prev_http is None:
            os.environ.pop("HTTP_PROXY", None)
        else:
            os.environ["HTTP_PROXY"] = prev_http
        if prev_https is None:
            os.environ.pop("HTTPS_PROXY", None)
        else:
            os.environ["HTTPS_PROXY"] = prev_https
        if prev_ep is None:
            os.environ.pop("HF_ENDPOINT", None)
        else:
            os.environ["HF_ENDPOINT"] = prev_ep
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if part_path.exists():
            part_path.unlink(missing_ok=True)

    raise RuntimeError(f"Не удалось скачать {repo_id}/{repo_filename}: {last_exc}") from last_exc


def ensure_e5_model(
    log_fn: Callable[[str], None] | None = None,
    cancel_event=None,
) -> tuple[Path, Path]:
    """Гарантирует наличие E5 ONNX + tokenizer.json в ASCII-кэше; при отсутствии скачивает."""
    mdir = models_base_dir() / "e5_small_onnx"
    onnx_dst = mdir / "model_quantized.onnx"
    tok_dst = mdir / "tokenizer.json"
    if is_e5_installed():
        return onnx_dst, tok_dst

    lock = _get_lock("e5_small_onnx")
    with lock:
        if is_e5_installed():
            return onnx_dst, tok_dst
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Скачивание модели E5 отменено")
        _downloading_keys.add("e5_small_onnx")
        _download_errors.pop("e5_small_onnx", None)
        try:
            if log_fn:
                log_fn("Скачивание умной модели E5 (~120 МБ)…")
            proxy = network.resolve_active_proxy(probe_local=True)
            repo_id = MODEL_REGISTRY["e5_small_onnx"]["repo_id"]
            files_map = MODEL_REGISTRY["e5_small_onnx"]["files"]
            for repo_fn, local_name in files_map.items():
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Скачивание модели E5 отменено")
                _hf_download_file(repo_id, repo_fn, mdir / local_name, proxy=proxy)
            if not is_e5_installed():
                raise RuntimeError("Файлы модели E5 повреждены после загрузки")
            if log_fn:
                log_fn("Умная модель E5 готова.")
            return onnx_dst, tok_dst
        except Exception as exc:
            _download_errors["e5_small_onnx"] = str(exc)[:240]
            raise
        finally:
            _downloading_keys.discard("e5_small_onnx")


def download_model(model_key: str, log_fn: Callable[[str], None] | None = None) -> dict[str, Any]:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key == "e5_small_onnx":
        ensure_e5_model(log_fn=log_fn)
        return get_model_status(model_key)

    # whisper_large_v3_turbo
    lock = _get_lock(model_key)
    with lock:
        if is_model_installed(model_key):
            return get_model_status(model_key)
        _downloading_keys.add(model_key)
        _download_errors.pop(model_key, None)
        try:
            from core import transcriber

            cache_dir = Path(paths.MODELS_CACHE_DIR)
            cache_dir.mkdir(parents=True, exist_ok=True)
            proxy = network.resolve_active_proxy(probe_local=True)
            repo_id = transcriber._whisper_repo_id("large-v3-turbo")
            for label, endpoint, use_proxy in transcriber._whisper_download_strategies(proxy):
                try:
                    if log_fn:
                        log_fn(f"Скачивание Whisper large-v3-turbo ({label})…")
                    transcriber._download_whisper_snapshot(
                        repo_id,
                        cache_dir,
                        endpoint,
                        proxy=use_proxy,
                        model_size="large-v3-turbo",
                        log=log_fn or (lambda _m: None),
                    )
                    if is_model_installed(model_key):
                        return get_model_status(model_key)
                except Exception:
                    continue
            raise RuntimeError("Не удалось скачать Whisper large-v3-turbo")
        except Exception as exc:
            _download_errors[model_key] = str(exc)[:240]
            raise
        finally:
            _downloading_keys.discard(model_key)


def start_background_download(model_key: str) -> dict[str, Any]:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key in _downloading_keys or is_model_installed(model_key):
        return get_model_status(model_key)
    _downloading_keys.add(model_key)

    def _worker() -> None:
        try:
            download_model(model_key)
        except Exception as exc:
            log.warning("Ошибка фоновой загрузки модели %s: %s", model_key, exc)
        finally:
            _downloading_keys.discard(model_key)

    threading.Thread(target=_worker, daemon=True, name=f"dl-model-{model_key}").start()
    return get_model_status(model_key)


def delete_model(model_key: str) -> bool:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key in _downloading_keys:
        raise RuntimeError("Модель сейчас скачивается — дождитесь завершения")
    removed = False
    if model_key == "e5_small_onnx":
        mdir = models_base_dir() / "e5_small_onnx"
        if mdir.exists():
            shutil.rmtree(mdir, ignore_errors=True)
            removed = True
    else:
        tdir = _find_whisper_turbo_dir()
        if tdir is not None and tdir.exists():
            shutil.rmtree(tdir, ignore_errors=True)
            removed = True
    _download_errors.pop(model_key, None)
    return removed
