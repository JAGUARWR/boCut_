"""Менеджер локального рантайма HyperFrames boCut Studio.

Пути строго разделены:
- встроенный (read-only) рантайм: <app_dir>/tools/hyperframes — находится
  автоматически из коробки, в установке лежит в Program Files / папке установки;
- пользовательский override-рантайм: USER_DATA_DIR/tools/hyperframes — имеет
  приоритет, если пользователь переустановил/восстановил модуль вручную;
- BOCUT_HYPERFRAMES_DIR — явный override для тестов/администратора;
- кэши, временные профили браузера и npm-кэш: всегда только
  USER_DATA_DIR/cache/hyperframes (никогда не пишем в Program Files).

Системный Microsoft Edge (затем Chrome) используется первым и не требует
скачивания браузера. Chrome-headless-shell скачивается только как fallback.
Портативный Node.js и npm-пакет `hyperframes` ставятся в staging-каталог и
атомарно заменяют предыдущую версию; при отмене/ошибке staging удаляется.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import network, runtime

NODE_VERSION = "22.19.0"
NODE_MIN_VERSION = (22, 19)
HYPERFRAMES_PACKAGE = "hyperframes"
HYPERFRAMES_VERSION = "0.10.75"
NODE_WIN_X64_URL = (
    f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-win-x64.zip"
)
CHROME_FOR_TESTING_URL = (
    "https://googlechromelabs.github.io/chrome-for-testing/"
    "last-known-good-versions-with-downloads.json"
)

MANIFEST_NAME = ".bocut_hyperframes.json"

_INSTALL_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_ACTIVE_CANCEL_LOCK = threading.Lock()
_ACTIVE_CANCEL: threading.Event | None = None
_ACTIVE_PROC: subprocess.Popen | None = None
_STATE: dict[str, Any] = {
    "installing": False,
    "progress_pct": 0.0,
    "stage": "",
    "error": "",
    "finished": False,
    "cancelled": False,
}
_NODE_VERSION_CACHE: dict[str, tuple[float, str]] = {}


class HyperframesError(RuntimeError):
    """Базовая ошибка менеджера/рантайма HyperFrames."""


class HyperframesInstallCancelled(HyperframesError):
    """Установка модуля моушн-графики отменена."""


class HyperframesNotInstalledError(HyperframesError):
    """HyperFrames/браузер/Node ещё не готовы для рендера."""


class HyperframesRenderError(HyperframesError):
    """Ошибка рендера прозрачного оверлея HyperFrames."""


class HyperframesTimeoutError(HyperframesError):
    """Операция HyperFrames не уложилась в отведённый таймаут."""


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except OSError:
        return os.path.normcase(str(a)) == os.path.normcase(str(b))


def bundled_runtime_root() -> Path:
    """Встроенный read-only рантайм HyperFrames: <app_dir>/tools/hyperframes."""
    return runtime.app_dir() / "tools" / "hyperframes"


def _user_runtime_dir() -> Path:
    return runtime.user_data_dir() / "tools" / "hyperframes"


def install_root() -> Path:
    """Writable-каталог пользовательской установки/переустановки HyperFrames.

    Встроенный бандл сюда не входит и не перезаписывается: при наличии
    валидного пользовательского рантайма он имеет приоритет над встроенным.
    """
    override = runtime.clean_path_str(os.environ.get("BOCUT_HYPERFRAMES_DIR"))
    if override:
        return Path(override).expanduser()
    return _user_runtime_dir()


def cache_root() -> Path:
    """Writable-каталог кэшей/временных файлов HyperFrames (вне Program Files)."""
    return runtime.user_data_dir() / "cache" / "hyperframes"


def _runtime_candidates() -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    override = runtime.clean_path_str(os.environ.get("BOCUT_HYPERFRAMES_DIR"))
    if override:
        out.append((Path(override).expanduser(), "env"))
    user_dir = _user_runtime_dir()
    if not any(_same_path(user_dir, p) for p, _src in out):
        out.append((user_dir, "user"))
    bundled = bundled_runtime_root()
    if not any(_same_path(bundled, p) for p, _src in out):
        out.append((bundled, "bundled"))
    return out


def _source_for_path(target: Path) -> str:
    for cand, source in _runtime_candidates():
        if _same_path(cand, target):
            return source
    return "custom"


def _effective_root(root: Path | None) -> Path:
    return Path(root) if root is not None else active_runtime_root()


def _is_installed_at(target: Path) -> bool:
    try:
        return bool(
            (target / "node" / "node.exe").is_file()
            and _resolve_cli_entry(target) is not None
        )
    except OSError:
        return False


def resolve_runtime(root: Path | None = None) -> tuple[Path, str]:
    """Возвращает активный рантайм и его источник: user > bundled."""
    if root is not None:
        target = Path(root)
        return target, _source_for_path(target)
    for cand, source in _runtime_candidates():
        if _is_installed_at(cand):
            return cand, source
    return install_root(), "none"


def active_runtime_root() -> Path:
    return resolve_runtime()[0]


def _manifest_path(root: Path | None = None) -> Path:
    return _effective_root(root) / MANIFEST_NAME


def _read_manifest(root: Path | None = None) -> dict[str, Any]:
    path = _manifest_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _node_exe(root: Path | None = None) -> Path:
    return _effective_root(root) / "node" / "node.exe"


def _runtime_dir(root: Path | None = None) -> Path:
    return _effective_root(root) / "runtime"


def _package_dir(root: Path | None = None) -> Path:
    return _runtime_dir(root) / "node_modules" / HYPERFRAMES_PACKAGE


def find_gsap_bundle(root: Path | None = None) -> Path | None:
    """Локальный GSAP из состава пакета HyperFrames (без CDN)."""
    vendor = _package_dir(root) / "dist" / "vendor" / "npm"
    preferred = vendor / "gsap@3.14.2" / "dist" / "gsap.min.js"
    try:
        if preferred.is_file():
            return preferred
        candidates = sorted(vendor.glob("gsap@*/dist/gsap.min.js"))
        for cand in reversed(candidates):
            if cand.is_file():
                return cand
    except OSError:
        return None
    return None


def _resolve_cli_entry(root: Path | None = None) -> Path | None:
    """Находит bin HyperFrames через package.json установленного npm-пакета."""
    base = _runtime_dir(root)
    pkg_dir = _package_dir(root)
    pkg_json = pkg_dir / "package.json"
    candidates: list[Path] = []
    try:
        if pkg_json.is_file():
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            bin_field = data.get("bin") if isinstance(data, dict) else None
            if isinstance(bin_field, str):
                candidates.append(pkg_dir / bin_field)
            elif isinstance(bin_field, dict):
                for value in bin_field.values():
                    if isinstance(value, str):
                        candidates.append(pkg_dir / value)
    except (OSError, ValueError):
        pass
    candidates.extend(
        [
            pkg_dir / "bin" / "hyperframes.mjs",
            base / "node_modules" / "@hyperframes" / "cli" / "bin" / "hyperframes.mjs",
            base / "node_modules" / ".bin" / "hyperframes.cmd",
            base / "node_modules" / ".bin" / "hyperframes",
        ]
    )
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
        except OSError:
            continue
    return None


def _hyperframes_version(root: Path | None = None) -> str:
    pkg_json = _package_dir(root) / "package.json"
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("version"):
            return str(data["version"])
    except (OSError, ValueError):
        pass
    manifest = _read_manifest(root)
    return str(manifest.get("hyperframes_version") or "")


def _version_tuple(raw: str) -> tuple[int, ...]:
    match = re.match(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(raw or "").strip())
    if not match:
        return ()
    return tuple(int(x) for x in match.groups() if x is not None)


def _node_supported(version: str) -> bool:
    nums = _version_tuple(version)
    if len(nums) < 2:
        return False
    return nums[:2] >= NODE_MIN_VERSION


def _probe_node_version(exe: Path) -> str:
    try:
        st = exe.stat()
    except OSError:
        return ""
    cache_key = str(exe.resolve())
    cached = _NODE_VERSION_CACHE.get(cache_key)
    if cached and abs(cached[0] - st.st_mtime) < 0.001:
        return cached[1]
    version = ""
    try:
        proc = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(),
        )
        if proc.returncode == 0:
            version = (proc.stdout or "").strip().lstrip("vV")
    except Exception:
        version = ""
    if version:
        _NODE_VERSION_CACHE[cache_key] = (st.st_mtime, version)
    return version


def _portable_node_info(root: Path | None = None) -> dict[str, Any] | None:
    exe = _node_exe(root)
    if not exe.is_file():
        return None
    manifest = _read_manifest(root)
    version = str(manifest.get("node_version") or "") or _probe_node_version(exe)
    return {
        "path": str(exe),
        "version": version,
        "supported": _node_supported(version) if version else True,
        "source": "portable",
    }


def detect_system_node() -> dict[str, Any] | None:
    exe_raw = shutil.which("node.exe") or shutil.which("node")
    if not exe_raw:
        return None
    exe = Path(exe_raw)
    if not exe.is_file():
        return None
    version = _probe_node_version(exe)
    return {
        "path": str(exe),
        "version": version,
        "supported": _node_supported(version),
        "source": "system",
    }


def _browser_specs() -> list[tuple[str, str, Path]]:
    if os.name == "nt":
        pf = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        pf86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
        local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return [
            ("Microsoft Edge", "edge", pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ("Microsoft Edge", "edge", pf / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ("Microsoft Edge", "edge", local / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ("Google Chrome", "chrome", pf / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", "chrome", pf86 / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", "chrome", local / "Google" / "Chrome" / "Application" / "chrome.exe"),
        ]
    return [
        ("Google Chrome", "chrome", Path("/usr/bin/google-chrome")),
        ("Google Chrome", "chrome", Path("/usr/bin/google-chrome-stable")),
        ("Chromium", "chrome", Path("/usr/bin/chromium")),
        ("Chromium", "chrome", Path("/usr/bin/chromium-browser")),
        ("Microsoft Edge", "edge", Path("/usr/bin/microsoft-edge")),
    ]


def _browser_entry_for_path(path: Path, *, source: str = "system") -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    low = path.name.lower()
    if "headless" in low:
        return {
            "name": "Chrome Headless Shell",
            "kind": "chrome-headless-shell",
            "path": str(path),
            "source": source,
        }
    if "msedge" in low or "edge" in low:
        return {"name": "Microsoft Edge", "kind": "edge", "path": str(path), "source": source}
    if "chrome" in low or "chromium" in low:
        return {"name": "Google Chrome", "kind": "chrome", "path": str(path), "source": source}
    return {"name": "Chromium", "kind": "custom", "path": str(path), "source": source}


def find_system_browser(candidate_paths: list[Path | str] | None = None) -> dict[str, Any] | None:
    """Ищет установленный системный браузер: Edge в приоритете, затем Chrome."""
    if candidate_paths is not None:
        paths_list = [Path(raw) for raw in candidate_paths]

        def _priority(p: Path) -> tuple[int, str]:
            low = p.name.lower()
            if "msedge" in low or "edge" in low:
                return (0, low)
            if "chrome" in low or "chromium" in low:
                return (1, low)
            return (2, low)

        for path in sorted(paths_list, key=_priority):
            entry = _browser_entry_for_path(path, source="system")
            if entry is not None:
                return entry
        return None
    for _name, _kind, path in _browser_specs():
        entry = _browser_entry_for_path(path, source="system")
        if entry is not None:
            return entry
    for name in ("msedge", "msedge.exe", "google-chrome", "google-chrome-stable", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            entry = _browser_entry_for_path(Path(found), source="system")
            if entry is not None:
                return entry
    return None


def find_fallback_browser(root: Path | None = None) -> dict[str, Any] | None:
    """Ищет ранее скачанный chrome-headless-shell внутри <root>/browser."""
    base = _effective_root(root) / "browser"
    if not base.is_dir():
        return None
    try:
        entries = sorted(base.rglob("*"))
    except OSError:
        return None
    for pattern in ("chrome-headless-shell.exe", "chrome-headless-shell", "chrome.exe", "chrome"):
        for path in entries:
            try:
                if path.is_file() and path.name.lower() == pattern:
                    return _browser_entry_for_path(path, source="downloaded")
            except OSError:
                continue
    return None


def resolve_browser(root: Path | None = None, *, candidate_paths: list[Path | str] | None = None) -> dict[str, Any] | None:
    """Порядок: явный env-override -> системный Edge/Chrome -> скачанный headless-shell."""
    override = runtime.clean_path_str(os.environ.get("BOCUT_BROWSER_PATH"))
    if override:
        entry = _browser_entry_for_path(Path(override), source="env")
        if entry is not None:
            return entry
    system = find_system_browser(candidate_paths)
    if system is not None:
        return system
    return find_fallback_browser(root)


def is_installed(root: Path | None = None) -> bool:
    if root is None:
        return resolve_runtime()[1] != "none"
    return _is_installed_at(Path(root))


def is_ready(root: Path | None = None) -> bool:
    target = Path(root) if root is not None else active_runtime_root()
    return bool(_is_installed_at(target) and resolve_browser(target) is not None)


def get_state() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_STATE)


def _set_state(**kwargs: Any) -> None:
    with _STATE_LOCK:
        _STATE.update(kwargs)


def _reset_state(*, installing: bool = False, stage: str = "") -> None:
    with _STATE_LOCK:
        _STATE.update(
            {
                "installing": installing,
                "progress_pct": 0.0,
                "stage": stage,
                "error": "",
                "finished": False,
                "cancelled": False,
            }
        )


def build_performance_advice(profile: Any = None) -> dict[str, Any]:
    """Оценка производительности ПК для моушн-графики (до рендера)."""
    cores = 0
    ram_gb = 0.0
    encoders: list[str] = []
    hw_name = ""
    try:
        if profile is None:
            from core import hardware

            profile = hardware.detect_hardware()
        cores = int(
            getattr(profile, "cpu_physical_cores", 0)
            or getattr(profile, "cpu_logical_cores", 0)
            or 0
        )
        if cores <= 0:
            cores = int(getattr(profile, "cpu_logical_cores", 0) or 0)
        ram_gb = float(getattr(profile, "ram_total_gb", 0.0) or 0.0)
        encoders = list(getattr(profile, "encoders", []) or [])
        hw_name = str(getattr(profile, "gpu_name", "") or "")
        has_hw_encoder = any(
            enc in encoders for enc in ("h264_nvenc", "h264_qsv", "h264_amf")
        ) or bool(getattr(profile, "best_hardware_encoder", lambda: None)())
    except Exception:
        has_hw_encoder = False
    details = {
        "cpu_cores": cores,
        "ram_gb": round(ram_gb, 1),
        "has_hardware_encoder": bool(has_hw_encoder),
        "encoders": encoders,
        "gpu_name": hw_name,
    }
    weak = bool(
        (cores > 0 and cores <= 4)
        or (ram_gb > 0 and ram_gb <= 8.0)
        or not has_hw_encoder
    )
    if weak:
        reasons: list[str] = []
        if cores > 0 and cores <= 4:
            word = "ядро" if cores == 1 else "ядра" if cores in (2, 3, 4) else "ядер"
            reasons.append(f"{cores} {word}")
        if ram_gb > 0 and ram_gb <= 8.0:
            reasons.append(f"{ram_gb:.0f} ГБ RAM")
        if not has_hw_encoder:
            reasons.append("без GPU-кодирования")
        reason = (
            f"На вашем ПК ({', '.join(reasons)}) моушн-графика может заметно "
            "замедлять рендер. При желании её можно отключить — останутся "
            "быстрые классические субтитры"
        )
        return {
            "status": "weak_pc",
            "weak": True,
            "reason": reason,
            "message": reason,
            "details": details,
            **details,
        }
    reason = "ПК подходит для моушн-графики"
    return {
        "status": "ok",
        "weak": False,
        "reason": reason,
        "message": reason,
        "details": details,
        **details,
    }


def get_status(root: Path | None = None) -> dict[str, Any]:
    """Статус рантайма для UI/API; не скачивает файлы и не требует сети."""
    if root is None:
        target, source = resolve_runtime()
    else:
        target = Path(root)
        source = _source_for_path(target)
    state = get_state()
    node_portable = _portable_node_info(target)
    system_node = detect_system_node()
    browser = resolve_browser(target)
    installed = _is_installed_at(target)
    cli = _resolve_cli_entry(target) if installed else None
    hf_version = _hyperframes_version(target) if installed else ""
    node_info = node_portable or system_node
    bundled_dir = bundled_runtime_root()
    bundled_available = _is_installed_at(bundled_dir)
    try:
        advice = build_performance_advice()
    except Exception:
        advice = {
            "status": "ok",
            "weak": False,
            "reason": "",
            "message": "",
            "cpu_cores": 0,
            "ram_gb": 0.0,
            "has_hardware_encoder": False,
        }
    return {
        "installed": installed,
        "ready": bool(installed and browser is not None),
        "installing": bool(state.get("installing")),
        "progress_pct": round(float(state.get("progress_pct") or 0.0), 1),
        "stage": str(state.get("stage") or ""),
        "error": str(state.get("error") or ""),
        "cancelled": bool(state.get("cancelled")),
        "finished": bool(state.get("finished")),
        "install_dir": str(target),
        "runtime_source": source if installed else "none",
        "bundled": bool(installed and source == "bundled"),
        "bundled_available": bool(bundled_available),
        "bundled_dir": str(bundled_dir),
        "user_install_dir": str(install_root()),
        "cache_dir": str(cache_root()),
        "node": node_info,
        "node_version": str(node_info.get("version") or "") if node_info else "",
        "system_node": system_node,
        "hyperframes_version": hf_version,
        "cli_path": str(cli) if cli else "",
        "browser": browser,
        "browser_found": browser is not None,
        "browser_path": str(browser["path"]) if browser else "",
        "browser_name": str(browser["name"]) if browser else "",
        "browser_kind": str(browser["kind"]) if browser else "",
        "browser_source": str(browser["source"]) if browser else "",
        "using_system_browser": bool(browser and browser.get("source") in ("system", "env")),
        "package": f"{HYPERFRAMES_PACKAGE}@{HYPERFRAMES_VERSION}",
        "performance_advice": advice,
    }


def _clear_readonly(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


def _rmtree_quiet(path: Path) -> None:
    if not path.exists():
        return
    for attempt in range(3):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            _clear_readonly(path)
            if attempt < 2:
                time.sleep(0.1)
    shutil.rmtree(path, ignore_errors=True)


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise HyperframesInstallCancelled("Установка модуля моушн-графики отменена")


def _stream_download(
    url: str,
    dest: Path,
    *,
    cancel_event: Any = None,
    on_progress: Callable[[int, int | None], None] | None = None,
    timeout: float = 120.0,
) -> None:
    """Потоковая загрузка через httpx с проверкой отмены и очисткой части файла."""
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    proxy = network.resolve_active_proxy(probe_local=True)
    kwargs: dict[str, Any] = {
        "timeout": timeout,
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
    received = 0
    try:
        with client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                total_hdr = resp.headers.get("Content-Length")
                total = int(total_hdr) if total_hdr and str(total_hdr).isdigit() else None
                with dest.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                        _check_cancel(cancel_event)
                        if not chunk:
                            continue
                        fh.write(chunk)
                        received += len(chunk)
                        if on_progress is not None:
                            on_progress(received, total)
        if total is not None and received != total:
            raise HyperframesError(
                f"Файл скачан не полностью: {received} из {total} байт"
            )
    except BaseException:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member = Path(info.filename)
            if member.is_absolute() or ".." in member.parts:
                raise HyperframesError(f"Небезопасный путь в архиве: {info.filename}")
            target = (dest_root / member).resolve()
            if not target.is_relative_to(dest_root):
                raise HyperframesError(f"Выход за пределы распаковки: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _discover_chrome_headless_shell_url() -> str:
    import httpx

    proxy = network.resolve_active_proxy(probe_local=True)
    kwargs: dict[str, Any] = {"timeout": 20.0, "follow_redirects": True}
    if proxy:
        kwargs["proxy"] = proxy
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(CHROME_FOR_TESTING_URL)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        if proxy and ("socks" in str(exc).lower() or "scheme" in str(exc).lower()):
            kwargs.pop("proxy", None)
            with httpx.Client(**kwargs) as client:
                resp = client.get(CHROME_FOR_TESTING_URL)
                resp.raise_for_status()
                data = resp.json()
        else:
            raise
    downloads = (((data or {}).get("channels") or {}).get("Stable") or {}).get("downloads") or {}
    for item in downloads.get("chrome-headless-shell") or []:
        if isinstance(item, dict) and str(item.get("platform") or "").lower() == "win64":
            url = str(item.get("url") or "")
            if url.startswith("https://"):
                return url
    raise HyperframesError("Не найден chrome-headless-shell win64 для fallback-загрузки")


def _register_active_proc(proc: subprocess.Popen | None) -> None:
    global _ACTIVE_PROC
    with _ACTIVE_CANCEL_LOCK:
        _ACTIVE_PROC = proc


def _run_cancellable(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    env_extra: dict[str, str] | None = None,
    keep_proxy_env: bool = False,
    timeout: float = 300.0,
    cancel_event: Any = None,
    cancel_exception: type[Exception] = HyperframesInstallCancelled,
) -> tuple[int, str]:
    """Запускает дочерний процесс с clean_subprocess_env, таймаутом и kill дерева при отмене."""
    _check_cancel(cancel_event)
    env = runtime.clean_subprocess_env(extra=env_extra, keep_proxy_env=keep_proxy_env)
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **runtime.subprocess_hidden_kwargs(),
    )
    _register_active_proc(proc)
    chunks: list[str] = []

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                chunks.append(line)
        except Exception:
            pass
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass

    reader = threading.Thread(target=_reader, daemon=True, name="hyperframes-proc-reader")
    reader.start()
    started = time.monotonic()
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                runtime.kill_process_tree(proc)
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    pass
                raise cancel_exception("Операция HyperFrames отменена")
            if timeout > 0 and time.monotonic() - started > timeout:
                runtime.kill_process_tree(proc)
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    pass
                raise HyperframesTimeoutError(
                    f"Превышен таймаут операции HyperFrames ({timeout:.0f} с)"
                )
            time.sleep(0.1)
        proc.wait(timeout=3.0)
        reader.join(timeout=2.0)
        return int(proc.returncode or 0), "".join(chunks)[-12000:]
    finally:
        _register_active_proc(None)
        if proc.poll() is None:
            runtime.kill_process_tree(proc)
        reader.join(timeout=2.0)


def _install_node(
    staging: Path,
    *,
    cancel_event: Any,
    emit: Callable[[float, str], None],
    log_fn: Callable[[str], None] | None = None,
) -> None:
    downloads = staging / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    archive = downloads / "node.zip"

    def _on_chunk(rec: int, total: int | None) -> None:
        tot = total or 0
        if tot > 0:
            frac = min(1.0, rec / tot)
            emit(26.0 + frac * 24.0, f"Скачивание Node.js {rec / 1048576:.1f} / {tot / 1048576:.1f} МБ…")
        else:
            emit(38.0, f"Скачивание Node.js ({rec / 1048576:.1f} МБ)…")

    _stream_download(NODE_WIN_X64_URL, archive, cancel_event=cancel_event, on_progress=_on_chunk)
    _check_cancel(cancel_event)
    emit(51.0, "Распаковка портативного Node.js…")
    extract_dir = staging / "node_extract"
    _safe_extract_zip(archive, extract_dir)
    node_exe = next((p for p in extract_dir.rglob("node.exe") if p.is_file()), None)
    if node_exe is None:
        raise HyperframesError("В архиве Node.js не найден node.exe")
    node_source = node_exe.parent
    target_node = staging / "node"
    if target_node.exists():
        _rmtree_quiet(target_node)
    shutil.move(str(node_source), str(target_node))
    if not _node_supported(NODE_VERSION):
        raise HyperframesError(f"Неподдерживаемая версия Node.js: {NODE_VERSION}")
    _rmtree_quiet(downloads)
    _rmtree_quiet(extract_dir)
    if log_fn:
        log_fn(f"Портативный Node.js {NODE_VERSION} готов")


def _install_hyperframes_runtime(
    staging: Path,
    *,
    cancel_event: Any,
    emit: Callable[[float, str], None],
    log_fn: Callable[[str], None] | None = None,
) -> None:
    node_dir = staging / "node"
    node_exe = node_dir / "node.exe"
    npm_cli = node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not node_exe.is_file() or not npm_cli.is_file():
        raise HyperframesError("В портативном Node.js не найден npm")
    runtime_dir = staging / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "bocut-hyperframes-runtime",
                "private": True,
                "dependencies": {HYPERFRAMES_PACKAGE: HYPERFRAMES_VERSION},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    clean = runtime.clean_subprocess_env(keep_proxy_env=True)
    env_extra = {
        "PATH": os.pathsep.join([str(node_dir), clean.get("PATH", "")]),
        "NPM_CONFIG_CACHE": str(staging / "npm-cache"),
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
        "NPM_CONFIG_AUDIT": "false",
        "NPM_CONFIG_FUND": "false",
        "NO_COLOR": "1",
    }
    emit(58.0, f"Установка HyperFrames {HYPERFRAMES_VERSION} (npm)…")
    code, output = _run_cancellable(
        [
            str(node_exe),
            str(npm_cli),
            "install",
            "--no-audit",
            "--no-fund",
            "--loglevel=error",
        ],
        cwd=runtime_dir,
        env_extra=env_extra,
        keep_proxy_env=True,
        timeout=1200.0,
        cancel_event=cancel_event,
        cancel_exception=HyperframesInstallCancelled,
    )
    if code != 0:
        tail = " ".join((output or "").splitlines()[-4:])[:600]
        raise HyperframesError(f"npm install HyperFrames завершился с кодом {code}: {tail}")
    _rmtree_quiet(staging / "npm-cache")
    if _resolve_cli_entry(staging) is None:
        raise HyperframesError("После npm install не найден CLI HyperFrames")
    if log_fn:
        log_fn(f"HyperFrames {_hyperframes_version(staging) or HYPERFRAMES_VERSION} установлен")


def _install_browser_fallback(
    staging: Path,
    *,
    cancel_event: Any,
    emit: Callable[[float, str], None],
    log_fn: Callable[[str], None] | None = None,
) -> None:
    emit(3.0, "Системный Edge/Chrome не найден — скачивание chrome-headless-shell…")
    url = _discover_chrome_headless_shell_url()
    archive = staging / "downloads" / "chrome-headless-shell.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)

    def _on_chunk(rec: int, total: int | None) -> None:
        tot = total or 0
        if tot > 0:
            frac = min(1.0, rec / tot)
            emit(4.0 + frac * 18.0, f"Скачивание chrome-headless-shell {rec / 1048576:.1f} / {tot / 1048576:.1f} МБ…")
        else:
            emit(12.0, f"Скачивание chrome-headless-shell ({rec / 1048576:.1f} МБ)…")

    _stream_download(url, archive, cancel_event=cancel_event, on_progress=_on_chunk)
    _check_cancel(cancel_event)
    emit(23.0, "Распаковка chrome-headless-shell…")
    browser_dir = staging / "browser"
    _safe_extract_zip(archive, browser_dir)
    found = find_fallback_browser(staging)
    if found is None:
        raise HyperframesError("В архиве chrome-headless-shell не найден исполняемый файл")
    _rmtree_quiet(archive.parent)
    if log_fn:
        log_fn("Fallback-браузер chrome-headless-shell установлен")


def _swap_into_place(staging: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    if target.exists():
        backup = target.with_name(f".{target.name}.bak_{time.time_ns()}")
        shutil.move(str(target), str(backup))
    try:
        shutil.move(str(staging), str(target))
    except Exception:
        if backup is not None and backup.exists() and not target.exists():
            shutil.move(str(backup), str(target))
        raise
    finally:
        if backup is not None and backup.exists():
            _rmtree_quiet(backup)


def install_hyperframes(
    *,
    force: bool = False,
    on_progress: Callable[[float, str], None] | None = None,
    cancel_event: Any = None,
    log_fn: Callable[[str], None] | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Ставит портативный Node + HyperFrames (+ fallback-браузер при необходимости)."""
    global _ACTIVE_CANCEL
    if not _INSTALL_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "error": "Установка модуля моушн-графики уже выполняется",
            "status": get_status(Path(root) if root else None),
        }
    target = Path(root) if root is not None else install_root()
    own_event = cancel_event if cancel_event is not None else threading.Event()
    with _ACTIVE_CANCEL_LOCK:
        _ACTIVE_CANCEL = own_event
    staging: Path | None = None

    def emit(pct: float, stage: str) -> None:
        clamped = max(0.0, min(100.0, float(pct)))
        _set_state(installing=True, progress_pct=clamped, stage=stage, error="", cancelled=False)
        if on_progress is not None:
            try:
                on_progress(clamped, stage)
            except Exception:
                pass

    try:
        if not force and is_ready(target):
            _set_state(installing=False, progress_pct=100.0, stage="Готово", error="", finished=True, cancelled=False)
            return {"ok": True, "already_ready": True, **get_status(target)}
        _reset_state(installing=True, stage="Подготовка установки…")
        emit(1.0, "Проверка системного браузера (Edge / Chrome)…")
        _check_cancel(own_event)
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".hyperframes_tmp_", dir=str(target.parent)))

        system_browser = find_system_browser()
        used_fallback_browser = False
        if system_browser is None:
            _install_browser_fallback(staging, cancel_event=own_event, emit=emit, log_fn=log_fn)
            used_fallback_browser = True
        elif log_fn:
            log_fn(f"Используется системный браузер: {system_browser.get('name')} ({system_browser.get('path')})")

        _check_cancel(own_event)
        emit(25.0, "Скачивание портативного Node.js…")
        _install_node(staging, cancel_event=own_event, emit=emit, log_fn=log_fn)
        _check_cancel(own_event)
        _install_hyperframes_runtime(staging, cancel_event=own_event, emit=emit, log_fn=log_fn)
        _check_cancel(own_event)

        manifest = {
            "schema_version": 1,
            "node_version": NODE_VERSION,
            "hyperframes_package": HYPERFRAMES_PACKAGE,
            "hyperframes_version": _hyperframes_version(staging) or HYPERFRAMES_VERSION,
            "browser_fallback": "chrome-headless-shell" if used_fallback_browser else "",
            "installed_at": round(time.time(), 3),
        }
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if not is_installed(staging):
            raise HyperframesError("Файлы рантайма HyperFrames не прошли проверку готовности")
        emit(95.0, "Сохранение файлов рантайма…")
        _swap_into_place(staging, target)
        staging = None
        _set_state(installing=False, progress_pct=100.0, stage="Готово", error="", finished=True, cancelled=False)
        if on_progress is not None:
            try:
                on_progress(100.0, "Готово")
            except Exception:
                pass
        return {"ok": True, **get_status(target)}
    except HyperframesInstallCancelled as exc:
        _set_state(
            installing=False,
            progress_pct=0.0,
            stage="",
            error=str(exc),
            finished=False,
            cancelled=True,
        )
        return {"ok": False, "cancelled": True, "error": str(exc), "status": get_status(target)}
    except Exception as exc:  # noqa: BLE001
        err = " ".join(str(exc).split())[:500] or exc.__class__.__name__
        _set_state(
            installing=False,
            progress_pct=0.0,
            stage="",
            error=err,
            finished=False,
            cancelled=bool(own_event.is_set()),
        )
        return {"ok": False, "error": err, "status": get_status(target)}
    finally:
        if staging is not None and staging.exists():
            _rmtree_quiet(staging)
        with _ACTIVE_CANCEL_LOCK:
            _ACTIVE_CANCEL = None
        _register_active_proc(None)
        _INSTALL_LOCK.release()


def start_install(*, force: bool = False) -> dict[str, Any]:
    """Запускает установку в фоне и сразу возвращает статус (для API/UI).

    Проверка и выставление installing атомарны под _START_LOCK, чтобы два
    одновременных HTTP-запроса не запустили две установки.
    """
    with _START_LOCK:
        state = get_state()
        if state.get("installing"):
            return {"ok": True, "already_running": True, **get_status()}
        _reset_state(installing=True, stage="Запуск установки…")

    def _worker() -> None:
        try:
            install_hyperframes(force=force)
        except Exception as exc:  # noqa: BLE001
            _set_state(installing=False, error=str(exc)[:500], stage="", finished=False)

    threading.Thread(target=_worker, name="hyperframes-install", daemon=True).start()
    return {"ok": True, "started": True, **get_status()}


def cancel_install() -> dict[str, Any]:
    """Отменяет активную установку и убивает дерево процессов Node/npm."""
    with _ACTIVE_CANCEL_LOCK:
        ev = _ACTIVE_CANCEL
        proc = _ACTIVE_PROC
    if ev is not None:
        ev.set()
    if proc is not None and proc.poll() is None:
        runtime.kill_process_tree(proc)
    return get_status()


def remove_hyperframes(root: Path | str | None = None) -> dict[str, Any]:
    """Удаляет пользовательский рантайм HyperFrames, не трогая встроенный бандл."""
    if get_state().get("installing"):
        raise HyperframesError("Дождитесь завершения установки или отмените её")
    target = Path(root) if root is not None else install_root()
    if root is None and runtime.is_frozen() and _same_path(target, bundled_runtime_root()):
        return {"ok": True, "removed": False, **get_status()}
    if not target.exists():
        return {"ok": True, "removed": False, **get_status()}
    _rmtree_quiet(target)
    removed = not target.exists()
    if removed:
        _set_state(installing=False, progress_pct=0.0, stage="", error="", finished=False, cancelled=False)
    return {"ok": removed, "removed": removed, **get_status()}


def _find_binary(name: str) -> Path | None:
    exe = f"{name}.exe" if os.name == "nt" else name
    for base in (runtime.app_dir(), runtime.bundle_dir()):
        for folder in (base / "tools", base / "bin", base / "packaging" / "bin"):
            cand = folder / exe
            if cand.is_file():
                return cand
    found = shutil.which(name)
    return Path(found) if found else None


def _kill_processes_for_markers(markers: list[str]) -> int:
    """Добивает осиротевшие node/msedge/chrome/ffmpeg, привязанные к нашему tmp."""
    norm = [str(m).lower() for m in markers if str(m or "").strip()]
    if not norm:
        return 0
    try:
        import psutil
    except Exception:
        return 0
    allowed = {
        "node.exe",
        "msedge.exe",
        "chrome.exe",
        "chrome-headless-shell.exe",
        "ffmpeg.exe",
        "ffprobe.exe",
    }
    current = os.getpid()
    killed = 0
    try:
        proc_iter = psutil.process_iter(["pid", "name", "cmdline"])
    except Exception:
        return 0
    for proc in proc_iter:
        try:
            pid = int(proc.info.get("pid") or 0)
            if not pid or pid == current:
                continue
            name = str(proc.info.get("name") or "").lower()
            if os.name == "nt" and name not in allowed:
                continue
            cmdline = " ".join(str(x) for x in (proc.info.get("cmdline") or []))
            if not cmdline:
                continue
            low = cmdline.lower()
            if any(marker in low for marker in norm):
                runtime.kill_process_tree(pid)
                killed += 1
        except Exception:
            continue
    return killed


def _rmtree_with_retries(path: Path, attempts: int = 6) -> None:
    for attempt in range(attempts):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except OSError:
            _clear_readonly(path)
            if attempt + 1 < attempts:
                time.sleep(0.15 * (attempt + 1))
    shutil.rmtree(path, ignore_errors=True)


def render_project(
    project_dir: Path | str,
    output_path: Path | str,
    *,
    fps: int = 30,
    quality: str = "draft",
    ffmpeg: Path | str | None = None,
    ffprobe: Path | str | None = None,
    cancel_event: Any = None,
    timeout: float = 600.0,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Рендерит HyperFrames-проект в прозрачный WebM (VP9 + alpha).

    Встроенный рантайм может быть read-only (Program Files): все кэши,
    npm-кэш и временные профили браузера направляются в cache_root()
    (USER_DATA_DIR/cache/hyperframes), а не в каталог рантайма.
    """
    if root is None:
        target, _source = resolve_runtime()
    else:
        target = Path(root)
    if not _is_installed_at(target):
        raise HyperframesNotInstalledError("Модуль моушн-графики HyperFrames не установлен")
    browser = resolve_browser(target)
    if browser is None:
        raise HyperframesNotInstalledError(
            "Не найден браузер для HyperFrames (установите Edge/Chrome или переустановите модуль)"
        )
    node_exe = _node_exe(target)
    cli = _resolve_cli_entry(target)
    if cli is None:
        raise HyperframesNotInstalledError("CLI HyperFrames не найден — переустановите модуль")
    ffmpeg_path = Path(ffmpeg).expanduser().resolve() if ffmpeg else _find_binary("ffmpeg")
    if ffmpeg_path is None or not ffmpeg_path.is_file():
        raise HyperframesRenderError("FFmpeg не найден для рендера HyperFrames")
    ffmpeg_path = ffmpeg_path.resolve()
    ffprobe_path = Path(ffprobe).expanduser().resolve() if ffprobe else None
    if ffprobe_path is None:
        sibling = ffmpeg_path.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        ffprobe_path = sibling if sibling.is_file() else _find_binary("ffprobe")
    if ffprobe_path is not None:
        ffprobe_path = ffprobe_path.resolve()
    project = Path(project_dir).resolve()
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        output.unlink(missing_ok=True)
    except OSError:
        pass
    cache_dir = cache_root()
    cache_dir.mkdir(parents=True, exist_ok=True)
    render_tmp = cache_dir / "tmp" / f"render_{os.getpid()}_{uuid.uuid4().hex[:10]}"
    render_tmp.mkdir(parents=True, exist_ok=True)
    clean = runtime.clean_subprocess_env()
    ff_dir = ffmpeg_path.parent
    local_app = render_tmp / "localappdata"
    env_extra: dict[str, str] = {
        "PATH": os.pathsep.join([str(node_exe.parent), str(ff_dir), clean.get("PATH", "")]),
        "HYPERFRAMES_BROWSER_PATH": str(browser["path"]),
        "HYPERFRAMES_FFMPEG_PATH": str(ffmpeg_path),
        "HYPERFRAMES_CACHE_DIR": str(cache_dir),
        "HYPERFRAMES_EXTRACT_CACHE_DIR": str(cache_dir / "extract"),
        "NPM_CONFIG_CACHE": str(cache_dir / "npm-cache"),
        "TMP": str(render_tmp),
        "TEMP": str(render_tmp),
        "TMPDIR": str(render_tmp),
        "LOCALAPPDATA": str(local_app),
        "ALPHA_MODE": "1",
        "NO_COLOR": "1",
    }
    if ffprobe_path is not None:
        env_extra["HYPERFRAMES_FFPROBE_PATH"] = str(ffprobe_path)
    cmd = [
        str(node_exe),
        str(cli),
        "render",
        str(project),
        "--format",
        "webm",
        "--output",
        str(output),
        "--fps",
        str(int(fps)),
        "--quality",
        str(quality),
        "--workers",
        "1",
        "--quiet",
    ]
    try:
        code, log_text = _run_cancellable(
            cmd,
            cwd=project,
            env_extra=env_extra,
            timeout=max(30.0, float(timeout)),
            cancel_event=cancel_event,
            cancel_exception=runtime.CancelledError,
        )
    finally:
        _kill_processes_for_markers([str(render_tmp)])
        _rmtree_with_retries(render_tmp)
    if code != 0:
        tail = " ".join((log_text or "").splitlines()[-6:])[:700]
        raise HyperframesRenderError(f"HyperFrames render завершился с кодом {code}: {tail}")
    if not output.is_file() or output.stat().st_size < 64:
        raise HyperframesRenderError("HyperFrames не создал корректный WebM-оверлей")
    return {
        "ok": True,
        "path": str(output),
        "bytes": output.stat().st_size,
        "log_tail": (log_text or "")[-1000:],
    }
