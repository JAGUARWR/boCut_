"""Менеджер локальных моделей boCut (ASCII-кэш, загрузка через прокси, статус и удаление)."""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
    "whisper_small": {
        "key": "whisper_small",
        "name": "Whisper small (базовая)",
        "repo_id": "Systran/faster-whisper-small",
        "approx_mb": 480,
        "description": "Базовая модель распознавания речи",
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
_hf_env_lock = network.HF_ENV_LOCK
_model_locks: dict[str, threading.Lock] = {}
_downloading_keys: set[str] = set()
_download_errors: dict[str, str] = {}
_download_progress: dict[str, dict[str, Any]] = {}


def _set_download_progress(
    model_key: str,
    *,
    progress_pct: float | None = None,
    downloaded_mb: float | None = None,
    total_mb: float | None = None,
    stage: str | None = None,
) -> None:
    with _locks_guard:
        cur = _download_progress.setdefault(
            model_key,
            {"progress_pct": 0.0, "downloaded_mb": 0.0, "total_mb": 0.0, "stage": ""},
        )
        if progress_pct is not None:
            cur["progress_pct"] = round(max(0.0, min(100.0, float(progress_pct))), 1)
        if downloaded_mb is not None:
            cur["downloaded_mb"] = round(max(0.0, float(downloaded_mb)), 1)
        if total_mb is not None:
            cur["total_mb"] = round(max(0.0, float(total_mb)), 1)
        if stage is not None:
            cur["stage"] = str(stage)


def _clear_download_progress(model_key: str) -> None:
    with _locks_guard:
        _download_progress.pop(model_key, None)


def _record_model_byte_progress(model_key: str, cur_bytes: float, total_bytes: float, desc: str = "") -> None:
    """Обновляет прогресс модели (игнорирует мелкие служебные файлы < 1 МБ для %)."""
    tot_b = float(total_bytes or 0.0)
    cur_b = max(0.0, float(cur_bytes or 0.0))
    if tot_b >= 1_000_000:
        pct = min(100.0, (cur_b / tot_b) * 100.0)
        _set_download_progress(
            model_key,
            progress_pct=pct,
            downloaded_mb=cur_b / (1024 * 1024),
            total_mb=tot_b / (1024 * 1024),
            stage=desc.strip() or "Скачивание весов модели…",
        )
    elif desc.strip():
        _set_download_progress(model_key, stage=desc.strip())


def _get_lock(model_key: str) -> threading.Lock:
    with _locks_guard:
        if model_key not in _model_locks:
            _model_locks[model_key] = threading.Lock()
        return _model_locks[model_key]


def bundled_models_dir() -> Path:
    """Каталог моделей, вшитых внутрь сборки (_internal/models)."""
    return runtime.bundle_dir() / "models"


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


def _find_e5_onnx_in_dir(mdir: Path) -> Path | None:
    for cand in (mdir / "model_quantized.onnx", mdir / "onnx" / "model_quantized.onnx"):
        try:
            if cand.is_file() and cand.stat().st_size > 10_000_000:
                return cand
        except OSError:
            pass
    return None


def _is_valid_e5_dir(mdir: Path) -> bool:
    onnx_p = _find_e5_onnx_in_dir(mdir)
    tok_p = mdir / "tokenizer.json"
    try:
        return onnx_p is not None and tok_p.is_file() and tok_p.stat().st_size > 1_000
    except OSError:
        return False


def resolve_e5_paths() -> tuple[Path, Path] | None:
    """Ищет E5 ONNX сначала во встроенной папке сборки, затем в ASCII-кэше."""
    for mdir in (bundled_models_dir() / "e5_small_onnx", models_base_dir() / "e5_small_onnx"):
        onnx_p = _find_e5_onnx_in_dir(mdir)
        tok_p = mdir / "tokenizer.json"
        try:
            if onnx_p is not None and tok_p.is_file() and tok_p.stat().st_size > 1_000:
                return onnx_p, tok_p
        except OSError:
            pass
    return None


def is_e5_installed() -> bool:
    return resolve_e5_paths() is not None


def resolve_bundled_whisper_dir(model_size: str) -> Path | None:
    """Ищет встроенную модель Whisper в bundle_dir() / 'models' / whisper_<size>."""
    from core import transcriber

    norm = model_size.strip().lower().replace("-", "_")
    cand = bundled_models_dir() / f"whisper_{norm}"
    if transcriber._is_valid_model_dir(cand):
        return cand
    return None


def _find_whisper_small_dir() -> Path | None:
    from core import transcriber

    bundled = resolve_bundled_whisper_dir("small")
    if bundled is not None:
        return bundled
    return transcriber._find_valid_cached_snapshot("small", Path(paths.MODELS_CACHE_DIR))


def _find_whisper_turbo_dir() -> Path | None:
    from core import transcriber

    bundled = resolve_bundled_whisper_dir("large-v3-turbo")
    if bundled is not None:
        return bundled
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


def is_bundled_model(model_key: str) -> bool:
    if model_key == "e5_small_onnx":
        return _is_valid_e5_dir(bundled_models_dir() / "e5_small_onnx")
    if model_key == "whisper_small":
        return resolve_bundled_whisper_dir("small") is not None
    if model_key == "whisper_large_v3_turbo":
        return resolve_bundled_whisper_dir("large-v3-turbo") is not None
    return False


def is_model_installed(model_key: str) -> bool:
    if model_key == "e5_small_onnx":
        return is_e5_installed()
    if model_key == "whisper_small":
        return _find_whisper_small_dir() is not None
    if model_key == "whisper_large_v3_turbo":
        return _find_whisper_turbo_dir() is not None
    raise KeyError(f"Неизвестная модель: {model_key}")


def get_model_status(model_key: str) -> dict[str, Any]:
    meta = MODEL_REGISTRY[model_key]
    bundled = is_bundled_model(model_key)
    installed = bundled or is_model_installed(model_key)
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
            paths_pair = resolve_e5_paths()
            if paths_pair is not None:
                size_bytes = _dir_size_bytes(paths_pair[0].parent)
        elif model_key == "whisper_small":
            sdir = _find_whisper_small_dir()
            if sdir is not None:
                size_bytes = _dir_size_bytes(sdir)
        else:
            tdir = _find_whisper_turbo_dir()
            if tdir is not None:
                size_bytes = _dir_size_bytes(tdir)

    with _locks_guard:
        prog = dict(_download_progress.get(model_key) or {}) if downloading else {}

    return {
        "key": model_key,
        "name": meta["name"],
        "description": meta["description"],
        "approx_mb": meta["approx_mb"],
        "status": status,
        "bundled": bundled,
        "size_bytes": size_bytes,
        "error": _download_errors.get(model_key, ""),
        "progress_pct": float(prog.get("progress_pct") or (100.0 if status == "installed" else 0.0)),
        "downloaded_mb": float(prog.get("downloaded_mb") or 0.0),
        "total_mb": float(prog.get("total_mb") or 0.0),
        "stage": str(prog.get("stage") or ""),
    }


def list_models_status() -> list[dict[str, Any]]:
    return [get_model_status(k) for k in MODEL_REGISTRY]


def _make_file_tqdm_class(
    progress_bytes: Callable[[float, float, str], None] | None,
    cancel_event=None,
):
    if progress_bytes is None and cancel_event is None:
        return None
    try:
        from tqdm.auto import tqdm as _BaseTqdm
    except Exception:
        return None

    state = {"last_emit": 0.0}

    class _FileTqdm(_BaseTqdm):
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("disable", True)
            super().__init__(*args, **kwargs)
            self._cur = float(getattr(self, "n", 0) or 0)

        def update(self, n=1):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Скачивание модели отменено")
            res = super().update(n)
            self._cur += float(n or 0)
            total = float(self.total or 0)
            cur = max(float(self.n or 0), self._cur)
            now = time.monotonic()
            if progress_bytes is not None and total > 10240 and (
                now - state["last_emit"] >= 0.25 or cur >= total
            ):
                state["last_emit"] = now
                progress_bytes(cur, total, str(getattr(self, "desc", "") or ""))
            return res

    return _FileTqdm


def _hf_download_file(
    repo_id: str,
    repo_filename: str,
    dst_path: Path,
    *,
    proxy: str | None = None,
    progress_bytes: Callable[[float, float, str], None] | None = None,
    cancel_event=None,
) -> None:
    from huggingface_hub import hf_hub_download

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".hf_tmp_", dir=str(dst_path.parent)))
    part_path = dst_path.with_name(f"{dst_path.name}.{threading.get_ident()}.part")
    tqdm_cls = _make_file_tqdm_class(progress_bytes, cancel_event=cancel_event)

    endpoints: list[str | None] = [None, "https://hf-mirror.com"]
    last_exc: Exception | None = None
    try:
        with _hf_env_lock:
            prev_http = os.environ.get("HTTP_PROXY")
            prev_https = os.environ.get("HTTPS_PROXY")
            prev_ep = os.environ.get("HF_ENDPOINT")
            try:
                if proxy:
                    os.environ["HTTP_PROXY"] = proxy
                    os.environ["HTTPS_PROXY"] = proxy
                for ep in endpoints:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Скачивание модели E5 отменено")
                    if ep:
                        os.environ["HF_ENDPOINT"] = ep
                    elif "HF_ENDPOINT" in os.environ:
                        os.environ.pop("HF_ENDPOINT", None)
                    try:
                        dl_kwargs: dict[str, Any] = {
                            "repo_id": repo_id,
                            "filename": repo_filename,
                            "cache_dir": str(tmp_dir),
                            "force_download": False,
                        }
                        if tqdm_cls is not None:
                            dl_kwargs["tqdm_class"] = tqdm_cls
                        cached = hf_hub_download(**dl_kwargs)
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("Скачивание модели E5 отменено")
                        shutil.copy2(cached, part_path)
                        part_path.replace(dst_path)
                        return
                    except Exception as exc:
                        last_exc = exc
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("Скачивание модели E5 отменено") from exc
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
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if part_path.exists():
            part_path.unlink(missing_ok=True)

    raise RuntimeError(f"Не удалось скачать {repo_id}/{repo_filename}: {last_exc}") from last_exc


def ensure_e5_model(
    log_fn: Callable[[str], None] | None = None,
    cancel_event=None,
) -> tuple[Path, Path]:
    """Гарантирует наличие E5 ONNX + tokenizer.json (встроенная сборка или ASCII-кэш)."""
    existing = resolve_e5_paths()
    if existing is not None:
        return existing
    mdir = models_base_dir() / "e5_small_onnx"
    onnx_dst = mdir / "model_quantized.onnx"
    tok_dst = mdir / "tokenizer.json"

    lock = _get_lock("e5_small_onnx")
    with lock:
        existing = resolve_e5_paths()
        if existing is not None:
            return existing
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Скачивание модели E5 отменено")
        _downloading_keys.add("e5_small_onnx")
        _download_errors.pop("e5_small_onnx", None)
        _set_download_progress(
            "e5_small_onnx",
            progress_pct=0.0,
            downloaded_mb=0.0,
            total_mb=float(MODEL_REGISTRY["e5_small_onnx"]["approx_mb"]),
            stage="Подготовка загрузки E5…",
        )
        try:
            if log_fn:
                log_fn("Скачивание умной модели E5 (~120 МБ)…")
            proxy = network.resolve_active_proxy(probe_local=True)
            repo_id = MODEL_REGISTRY["e5_small_onnx"]["repo_id"]
            files_map = MODEL_REGISTRY["e5_small_onnx"]["files"]
            for repo_fn, local_name in files_map.items():
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Скачивание модели E5 отменено")
                _set_download_progress("e5_small_onnx", stage=f"Скачивание {local_name}…")
                _hf_download_file(
                    repo_id,
                    repo_fn,
                    mdir / local_name,
                    proxy=proxy,
                    progress_bytes=lambda c, t, d, _ln=local_name: _record_model_byte_progress(
                        "e5_small_onnx", c, t, d or f"Скачивание {_ln}…"
                    ),
                    cancel_event=cancel_event,
                )
            if not is_e5_installed():
                raise RuntimeError("Файлы модели E5 повреждены после загрузки")
            _set_download_progress("e5_small_onnx", progress_pct=100.0, stage="Готово")
            if log_fn:
                log_fn("Умная модель E5 готова.")
            return onnx_dst, tok_dst
        except Exception as exc:
            _download_errors["e5_small_onnx"] = str(exc)[:240]
            raise
        finally:
            _downloading_keys.discard("e5_small_onnx")
            _clear_download_progress("e5_small_onnx")


def download_model(model_key: str, log_fn: Callable[[str], None] | None = None) -> dict[str, Any]:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key == "e5_small_onnx":
        ensure_e5_model(log_fn=log_fn)
        return get_model_status(model_key)

    target_size = "small" if model_key == "whisper_small" else "large-v3-turbo"
    # whisper_small / whisper_large_v3_turbo
    lock = _get_lock(model_key)
    with lock:
        if is_model_installed(model_key):
            return get_model_status(model_key)
        _downloading_keys.add(model_key)
        _download_errors.pop(model_key, None)
        _set_download_progress(
            model_key,
            progress_pct=0.0,
            downloaded_mb=0.0,
            total_mb=float(MODEL_REGISTRY[model_key]["approx_mb"]),
            stage=f"Подготовка Whisper {target_size}…",
        )
        try:
            from core import transcriber

            cache_dir = Path(paths.MODELS_CACHE_DIR)
            cache_dir.mkdir(parents=True, exist_ok=True)
            proxy = network.resolve_active_proxy(probe_local=True)
            repo_id = transcriber._whisper_repo_id(target_size)
            for label, endpoint, use_proxy in transcriber._whisper_download_strategies(proxy):
                try:
                    _set_download_progress(model_key, stage=f"Подключение ({label})…")
                    if log_fn:
                        log_fn(f"Скачивание Whisper {target_size} ({label})…")
                    transcriber._download_whisper_snapshot(
                        repo_id,
                        cache_dir,
                        endpoint,
                        proxy=use_proxy,
                        model_size=target_size,
                        log=log_fn or (lambda _m: None),
                        progress_bytes=lambda c, t, d: _record_model_byte_progress(
                            model_key, c, t, d or f"Скачивание Whisper {target_size}…"
                        ),
                    )
                    if is_model_installed(model_key):
                        _set_download_progress(model_key, progress_pct=100.0, stage="Готово")
                        return get_model_status(model_key)
                except Exception:
                    continue
            raise RuntimeError(f"Не удалось скачать Whisper {target_size}")
        except Exception as exc:
            _download_errors[model_key] = str(exc)[:240]
            raise
        finally:
            _downloading_keys.discard(model_key)
            _clear_download_progress(model_key)


def start_background_download(model_key: str) -> dict[str, Any]:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key in _downloading_keys or is_model_installed(model_key):
        return get_model_status(model_key)
    _downloading_keys.add(model_key)
    _download_errors.pop(model_key, None)
    _set_download_progress(
        model_key,
        progress_pct=0.0,
        downloaded_mb=0.0,
        total_mb=float(MODEL_REGISTRY[model_key]["approx_mb"]),
        stage="Подготовка загрузки…",
    )

    def _worker() -> None:
        try:
            download_model(model_key)
        except Exception as exc:
            log.warning("Ошибка фоновой загрузки модели %s: %s", model_key, exc)
        finally:
            _downloading_keys.discard(model_key)

    threading.Thread(target=_worker, daemon=True, name=f"dl-model-{model_key}").start()
    return get_model_status(model_key)


def _is_under_dir(target: Path, parent: Path) -> bool:
    try:
        target.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _remove_model_tree(target: Path | None, bundled_root: Path) -> bool:
    if target is None or not target.exists():
        return False
    if _is_under_dir(target, bundled_root):
        return False
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()


def _whisper_cache_dirs(model_key: str, model_size: str, finder: Callable[[], Path | None]) -> list[Path]:
    from core import transcriber

    repo_ids = [transcriber._whisper_repo_id(model_size)]
    reg_repo = str((MODEL_REGISTRY.get(model_key) or {}).get("repo_id") or "").strip()
    if reg_repo and reg_repo not in repo_ids:
        repo_ids.append(reg_repo)

    candidates: list[Path] = []
    found = finder()
    if found is not None:
        candidates.append(found)
    candidates.append(models_base_dir() / model_key)
    for rid in repo_ids:
        candidates.append(Path(paths.MODELS_CACHE_DIR) / f"models--{rid.replace('/', '--')}")
    unique: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        key = str(p.resolve(strict=False)).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def delete_model(model_key: str) -> bool:
    if model_key not in MODEL_REGISTRY:
        raise KeyError(f"Неизвестная модель: {model_key}")
    if model_key in _downloading_keys:
        raise RuntimeError("Модель сейчас скачивается — дождитесь завершения")
    bundled_root = bundled_models_dir()
    removed = False
    if model_key == "e5_small_onnx":
        removed = _remove_model_tree(models_base_dir() / "e5_small_onnx", bundled_root)
    elif model_key == "whisper_small":
        for d in _whisper_cache_dirs("whisper_small", "small", _find_whisper_small_dir):
            if _remove_model_tree(d, bundled_root):
                removed = True
    elif model_key == "whisper_large_v3_turbo":
        for d in _whisper_cache_dirs("whisper_large_v3_turbo", "large-v3-turbo", _find_whisper_turbo_dir):
            if _remove_model_tree(d, bundled_root):
                removed = True
    else:
        raise KeyError(f"Удаление модели {model_key} не поддерживается")
    _download_errors.pop(model_key, None)
    return removed


GGML_REPO_ID = "ggerganov/whisper.cpp"
GGML_WHISPER_FILES: dict[str, tuple[str, int]] = {
    "tiny": ("ggml-tiny.bin", 75),
    "base": ("ggml-base.bin", 142),
    "small": ("ggml-small.bin", 466),
    "medium": ("ggml-medium.bin", 1460),
    "large-v3": ("ggml-large-v3.bin", 2950),
    "large-v3-turbo": ("ggml-large-v3-turbo.bin", 1550),
}


def ggml_models_dir() -> Path:
    """Writable ASCII-каталог GGML-весов whisper.cpp (в пользовательском кэше моделей)."""
    return models_base_dir() / "whisper-ggml"


def _legacy_ggml_models_dir() -> Path:
    base = paths.models_dir() if callable(getattr(paths, "models_dir", None)) else Path(paths.MODELS_CACHE_DIR)
    return Path(base) / "whisper-ggml"


def _normalize_ggml_name(model_name: str) -> str:
    norm = (model_name or "small").strip().lower()
    if norm in ("turbo", "large-v3-turbo"):
        return "large-v3-turbo"
    if norm in ("large", "large-v3"):
        return "large-v3"
    if norm in GGML_WHISPER_FILES:
        return norm
    return "small"


def resolve_ggml_model_path(model_name: str) -> Path | None:
    """Ищет скачанную GGML-модель на диске (основной каталог и ASCII-кэш)."""
    key = _normalize_ggml_name(model_name)
    filename, _approx = GGML_WHISPER_FILES[key]
    for d in (ggml_models_dir(), _legacy_ggml_models_dir()):
        cand = d / filename
        try:
            if cand.is_file() and cand.stat().st_size > 10_000_000:
                return cand
        except OSError:
            pass
    return None


def _stream_download_ggml(
    url: str,
    tmp_path: Path,
    *,
    proxy: str | None,
    cancel_event=None,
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

    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    received = 0
    with client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total_hdr = resp.headers.get("Content-Length")
            total = int(total_hdr) if total_hdr and str(total_hdr).isdigit() else None
            with tmp_path.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Скачивание GGML-модели отменено")
                    if not chunk:
                        continue
                    fh.write(chunk)
                    received += len(chunk)
                    if on_chunk is not None:
                        on_chunk(received, total)
            if total is not None and received != total:
                raise RuntimeError(
                    f"GGML-модель скачана не полностью: {received} из {total} байт"
                )


def ensure_ggml_model(
    model_name: str,
    *,
    on_progress: Callable[[float, float, float, str], None] | None = None,
    cancel_event=None,
    log_fn: Callable[[str], None] | None = None,
) -> Path:
    """Гарантирует наличие GGML-модели `whisper.cpp` (потоковая загрузка через httpx)."""
    key = _normalize_ggml_name(model_name)
    filename, approx_mb = GGML_WHISPER_FILES[key]
    existing = resolve_ggml_model_path(key)
    if existing is not None:
        return existing

    lock = _get_lock(f"ggml_{key}")
    with lock:
        existing = resolve_ggml_model_path(key)
        if existing is not None:
            return existing
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Скачивание GGML-модели отменено")

        target_dir = ggml_models_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        dst_path = target_dir / filename
        tmp_path = dst_path.with_name(f"{filename}.{threading.get_ident()}.tmp")
        proxy = network.resolve_active_proxy(probe_local=True)
        if log_fn:
            log_fn(f"Скачивание GGML-модели '{key}' (~{approx_mb} МБ) для Vulkan…")

        endpoints = ("https://huggingface.co", "https://hf-mirror.com")
        last_exc: Exception | None = None
        try:
            with _hf_env_lock:
                # Держим общий HF lock на время выбора зеркала/чтения прокси-окружения,
                # сама потоковая загрузка идёт напрямую через httpx.
                pass

            last_emit = [0.0]
            for base_url in endpoints:
                url = f"{base_url}/{GGML_REPO_ID}/resolve/main/{filename}"

                def _on_chunk(rec: int, total: int | None, _le=last_emit) -> None:
                    now = time.monotonic()
                    tot_b = total or (approx_mb * 1024 * 1024)
                    pct = min(100.0, max(0.0, (rec / max(1, tot_b)) * 100.0))
                    if now - _le[0] < 0.25 and pct < 100.0:
                        return
                    _le[0] = now
                    dl_mb = rec / (1024 * 1024)
                    tot_mb = tot_b / (1024 * 1024)
                    stage = f"GGML {key}: {dl_mb:.0f} / {tot_mb:.0f} МБ"
                    if on_progress is not None:
                        on_progress(pct, dl_mb, tot_mb, stage)

                try:
                    tmp_path.unlink(missing_ok=True)
                    _stream_download_ggml(
                        url,
                        tmp_path,
                        proxy=proxy,
                        cancel_event=cancel_event,
                        on_chunk=_on_chunk,
                    )
                    if not tmp_path.is_file() or tmp_path.stat().st_size < 10_000_000:
                        raise RuntimeError(f"Файл {filename} неполный после скачивания")
                    tmp_path.replace(dst_path)
                    if on_progress is not None:
                        mb = dst_path.stat().st_size / (1024 * 1024)
                        on_progress(100.0, mb, mb, "Готово")
                    if log_fn:
                        log_fn(f"GGML-модель '{key}' готова ({dst_path.name}).")
                    return dst_path
                except Exception as exc:
                    last_exc = exc
                    if cancel_event is not None and cancel_event.is_set():
                        raise
                    tmp_path.unlink(missing_ok=True)
                    continue
        finally:
            tmp_path.unlink(missing_ok=True)

        raise RuntimeError(f"Не удалось скачать GGML-модель {filename}: {last_exc}") from last_exc
