"""Проверка, скачивание и установка обновлений boCut Studio с GitHub Releases.

Модуль не знает про FastAPI: он умеет проверить последний релиз, выбрать
подходящий установщик (лёгкий патч или полный), скачать его с проверкой
SHA-256 и запустить Inno Setup в отдельном процессе.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from core.runtime import APP_VERSION, app_dir

GITHUB_REPO = "JAGUARWR/boCut_"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"boCut-Studio/{APP_VERSION}"
API_TIMEOUT = 5.0
DOWNLOAD_TIMEOUT = 300.0
UPDATE_DIR_NAME = "boCut-update"
INSTALLER_ARGS = ("/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS")
CHECKSUMS_NAME = "checksums.txt"

_VERSION_RE = re.compile(
    r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:[-+.]?([0-9A-Za-z][0-9A-Za-z.\-]*))?$"
)
_PRERELEASE_RE = re.compile(r"^(alpha|beta|rc|a|b|c)[.\-]?(\d*)$", re.I)
_PRERELEASE_RANK = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2}


class UpdateError(RuntimeError):
    """Понятная пользователю ошибка обновления."""


@dataclass
class UpdateState:
    status: str = "idle"
    current_version: str = APP_VERSION
    latest_version: str = ""
    release_notes: str = ""
    release_url: str = ""
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0
    is_patch: bool = False
    checksums_url: str = ""
    downloaded_bytes: int = 0
    total_bytes: int = 0
    percent: int = 0
    error: str = ""
    installer_path: str = ""
    can_install: bool = False
    busy: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        data = {
            "status": self.status,
            "current_version": self.current_version,
            "latest_version": self.latest_version,
            "release_notes": self.release_notes,
            "release_url": self.release_url,
            "asset_name": self.asset_name,
            "asset_url": self.asset_url,
            "asset_size": self.asset_size,
            "is_patch": self.is_patch,
            "checksums_url": self.checksums_url,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "percent": self.percent,
            "error": self.error,
            "can_install": self.can_install,
            "busy": self.busy,
        }
        data.update(self.extra)
        return data


def update_dir() -> Path:
    """Папка для скачанных установщиков: %TEMP%/boCut-update."""
    path = Path(tempfile.gettempdir()) / UPDATE_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalize_version(value: str | None) -> str | None:
    """'v1.4.2' -> '1.4.2'; невалидный тег -> None."""
    text = str(value or "").strip()
    match = _VERSION_RE.match(text)
    if not match:
        return None
    return f"{int(match.group(1))}.{int(match.group(2))}.{int(match.group(3))}"


def version_tuple(value: str | None) -> tuple[int, int, int] | None:
    normalized = normalize_version(value)
    if normalized is None:
        return None
    major, minor, patch = normalized.split(".")
    return int(major), int(minor), int(patch)


def _version_key(value: str | None) -> tuple[int, int, int, int, int] | None:
    """Ключ сравнения с учётом pre-release: stable > beta.N > beta."""
    match = _VERSION_RE.match(str(value or "").strip())
    if not match:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    suffix = (match.group(4) or "").strip().lower()
    if not suffix:
        return (*core, 4, 0)
    pre = _PRERELEASE_RE.match(suffix)
    if pre:
        rank = _PRERELEASE_RANK.get(pre.group(1).lower(), 3)
        number = int(pre.group(2) or "0")
        return (*core, rank, number)
    numbers = [int(part) for part in re.findall(r"\d+", suffix)]
    return (*core, 3, numbers[0] if numbers else 0)


def is_newer(latest: str | None, current: str | None) -> bool:
    """Сравнение по semver с учётом pre-release."""
    latest_t = _version_key(latest)
    current_t = _version_key(current)
    if latest_t is None or current_t is None:
        return False
    return latest_t > current_t


def parse_checksums(text: str) -> dict[str, str]:
    """Разбирает checksums.txt в {имя_файла: sha256}."""
    result: dict[str, str] = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.replace("*", " ", 1).split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].strip().lower(), parts[1].strip()
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
            result[Path(name).name] = digest
    return result


def select_asset(release: dict[str, Any], version: str | None = None) -> dict[str, Any] | None:
    """Update.exe приоритетнее Setup.exe; checksums.txt запоминается отдельно."""
    assets = release.get("assets") or []
    if not isinstance(assets, list):
        return None
    clean_version = normalize_version(version or release.get("tag_name")) or ""
    names: dict[str, dict[str, Any]] = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if name:
            names[name] = asset

    def _pick(suffix: str) -> dict[str, Any] | None:
        if clean_version:
            exact = f"boCut-Studio-{clean_version}-{suffix}"
            if exact in names:
                return names[exact]
        for name, asset in names.items():
            if name.startswith("boCut-Studio-") and name.endswith(f"-{suffix}"):
                return asset
        return None

    patch = _pick("Update.exe")
    setup = _pick("Setup.exe")
    chosen = patch or setup
    if chosen is None:
        return None
    checksums = names.get(CHECKSUMS_NAME)
    return {
        "asset": chosen,
        "asset_name": str(chosen.get("name") or ""),
        "asset_url": str(chosen.get("browser_download_url") or ""),
        "asset_size": int(chosen.get("size") or 0),
        "is_patch": chosen is patch,
        "checksums_url": str(checksums.get("browser_download_url") or "") if checksums else "",
        "version": clean_version,
    }


def _short_notes(body: Any, limit: int = 400) -> str:
    text = str(body or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )


def check_for_update(
    current_version: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Возвращает статус проверки. Никогда не бросает сетевые исключения."""
    current = normalize_version(current_version or APP_VERSION) or APP_VERSION
    state = UpdateState(status="checking", current_version=current)
    own_client = client is None
    http = client or _client(API_TIMEOUT)
    try:
        resp = http.get(LATEST_RELEASE_URL)
        if resp.status_code in (403, 429):
            state.status = "error"
            state.error = "GitHub временно ограничил проверку обновлений. Попробуйте позже."
            return state.as_dict()
        if resp.status_code == 404:
            state.status = "error"
            state.error = "Релизы не найдены."
            return state.as_dict()
        resp.raise_for_status()
        release = resp.json()
    except httpx.HTTPStatusError as exc:
        state.status = "error"
        state.error = f"GitHub ответил ошибкой {exc.response.status_code}."
        return state.as_dict()
    except (httpx.TimeoutException, httpx.TransportError):
        state.status = "error"
        state.error = "Не удалось связаться с GitHub. Проверьте интернет."
        return state.as_dict()
    except Exception as exc:  # noqa: BLE001 - обновление не должно ронять приложение
        state.status = "error"
        state.error = f"Не удалось проверить обновления: {exc}"
        return state.as_dict()
    finally:
        if own_client:
            http.close()

    latest = normalize_version(str(release.get("tag_name") or ""))
    if latest is None:
        state.status = "error"
        state.error = "Некорректный тег версии в релизе GitHub."
        return state.as_dict()

    state.latest_version = latest
    state.release_notes = _short_notes(release.get("body"))
    state.release_url = str(release.get("html_url") or "")
    if not is_newer(latest, current):
        state.status = "up_to_date"
        return state.as_dict()

    selected = select_asset(release, latest)
    if selected is None:
        state.status = "error"
        state.error = "В релизе нет установщика boCut Studio."
        return state.as_dict()
    if not selected["checksums_url"]:
        state.status = "error"
        state.error = (
            "В релизе отсутствует checksums.txt — невозможно проверить "
            "SHA-256 установщика. Обновление отменено."
        )
        return state.as_dict()

    state.status = "available"
    state.asset_name = selected["asset_name"]
    state.asset_url = selected["asset_url"]
    state.asset_size = selected["asset_size"]
    state.is_patch = bool(selected["is_patch"])
    state.checksums_url = selected["checksums_url"]
    return state.as_dict()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_update(
    asset_url: str,
    asset_name: str,
    dest_dir: Path,
    *,
    asset_size: int = 0,
    checksums_url: str = "",
    expected_sha256: str = "",
    on_progress: Callable[[int, int], None] | None = None,
    on_verify: Callable[[], None] | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """Скачивает установщик в .part, проверяет размер и SHA-256, затем атомарно сохраняет."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(asset_name).name
    if not safe_name.lower().endswith(".exe"):
        raise UpdateError("Установщик должен быть .exe")
    target = dest_dir / safe_name
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.unlink(missing_ok=True)
    # Старый проверенный установщик не удаляем до успешной загрузки и проверки нового.

    own_client = client is None
    http = client or _client(DOWNLOAD_TIMEOUT)
    try:
        expected = expected_sha256.strip().lower()
        if not expected:
            if not checksums_url:
                raise UpdateError(
                    "Отсутствует checksums.txt — невозможно проверить SHA-256 "
                    "установщика. Обновление отменено."
                )
            checks_resp = http.get(checksums_url)
            checks_resp.raise_for_status()
            expected = parse_checksums(checks_resp.text).get(safe_name, "")
            if not expected:
                raise UpdateError(f"В {CHECKSUMS_NAME} нет хеша для {safe_name}")
        if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise UpdateError("Некорректный формат SHA-256 для установщика.")

        downloaded = 0
        with http.stream("GET", asset_url) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)

        if on_verify is not None:
            on_verify()
        actual_size = tmp.stat().st_size if tmp.is_file() else 0
        if asset_size and int(asset_size) > 0 and actual_size != int(asset_size):
            tmp.unlink(missing_ok=True)
            raise UpdateError(
                f"Размер скачанного файла ({actual_size} байт) не совпадает "
                f"с заявленным ({int(asset_size)} байт). Обновление отменено."
            )
        if _sha256_file(tmp) != expected:
            tmp.unlink(missing_ok=True)
            raise UpdateError("Скачанный файл повреждён: SHA-256 не совпадает.")
        tmp.replace(target)
        return target
    except httpx.HTTPStatusError as exc:
        tmp.unlink(missing_ok=True)
        raise UpdateError(f"Не удалось скачать обновление: HTTP {exc.response.status_code}") from exc
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        tmp.unlink(missing_ok=True)
        raise UpdateError("Не удалось скачать обновление: проверьте интернет.") from exc
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        if own_client:
            http.close()


def _is_inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def build_installer_args(install_dir: str | Path | None = None) -> list[str]:
    """Аргументы Inno Setup: тихая установка строго в текущую папку."""
    args = list(INSTALLER_ARGS)
    target = Path(install_dir).expanduser() if install_dir else app_dir()
    try:
        target = target.resolve()
    except OSError:
        pass
    if str(target).strip():
        args.append(f"/DIR={target}")
    return args


def launch_installer(
    installer_path: str | Path,
    *,
    allowed_dir: Path | None = None,
    install_dir: str | Path | None = None,
    popen: Callable[..., Any] | None = None,
) -> Any:
    """Запускает Inno Setup detached с /DIR=<текущая папка установки>."""
    exe = Path(installer_path).resolve()
    folder = (allowed_dir or update_dir()).resolve()
    if exe.suffix.lower() != ".exe":
        raise UpdateError("Установщик должен быть .exe")
    if not exe.is_file():
        raise UpdateError("Файл установщика не найден")
    if not _is_inside(exe, folder):
        raise UpdateError("Установщик должен находиться во временной папке обновления")

    kwargs: dict[str, Any] = {"close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = int(
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    runner = popen or subprocess.Popen
    return runner([str(exe), *build_installer_args(install_dir)], **kwargs)


class UpdateManager:
    """Потокобезопасное состояние обновления для API и UI."""

    def __init__(
        self,
        current_version: str | None = None,
        *,
        download_folder: Path | None = None,
        install_dir: Path | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        popen: Callable[..., Any] | None = None,
    ) -> None:
        self.current_version = normalize_version(current_version or APP_VERSION) or APP_VERSION
        self.download_folder = Path(download_folder) if download_folder else update_dir()
        self.install_dir = Path(install_dir) if install_dir else app_dir()
        self._client_factory = client_factory or (lambda: _client(API_TIMEOUT))
        self._popen = popen
        self._lock = threading.Lock()
        self._state = UpdateState(current_version=self.current_version)
        self._thread: threading.Thread | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._state.as_dict()

    def check(self) -> dict[str, Any]:
        with self._lock:
            if self._state.status in ("downloading", "verifying", "installing"):
                return self._state.as_dict()
            self._state.status = "checking"
            self._state.error = ""
        try:
            with self._client_factory() as client:
                result = check_for_update(self.current_version, client=client)
        except Exception as exc:  # noqa: BLE001 - сеть не должна ронять приложение
            result = UpdateState(
                status="error",
                current_version=self.current_version,
                error=f"Не удалось проверить обновления: {exc}",
            ).as_dict()

        with self._lock:
            keep = ("asset_name", "asset_url", "asset_size", "is_patch", "checksums_url")
            previous_ready = (
                self._state.status == "ready"
                and bool(self._state.installer_path)
                and self._state.asset_url
                and result.get("asset_url") == self._state.asset_url
                and Path(self._state.installer_path).is_file()
            )
            for key, value in result.items():
                if key in ("current_version", "can_install", "busy"):
                    continue
                if key in keep and self._state.status in ("ready", "available") and not value:
                    continue
                setattr(self._state, key, value)
            self._state.current_version = self.current_version
            if previous_ready:
                self._state.status = "ready"
                self._state.asset_url = str(result.get("asset_url") or self._state.asset_url)
                self._state.asset_name = str(result.get("asset_name") or self._state.asset_name)
                self._state.percent = 100
                self._state.error = ""
            elif self._state.status == "available":
                self._state.percent = 0
                self._state.downloaded_bytes = 0
                self._state.total_bytes = 0
                self._state.installer_path = ""
            return self._state.as_dict()

    def start_download(self) -> dict[str, Any]:
        with self._lock:
            if self._state.status == "downloading" and self._thread is not None and self._thread.is_alive():
                return self._state.as_dict()
            if self._state.status not in ("available", "error") or not self._state.asset_url:
                raise UpdateError("Сначала проверьте обновления")
            self._state.status = "downloading"
            self._state.percent = 0
            self._state.downloaded_bytes = 0
            self._state.error = ""
            thread = threading.Thread(target=self._download_worker, daemon=True, name="bocut-update-download")
            self._thread = thread
        thread.start()
        return self.snapshot()

    def _download_worker(self) -> None:
        with self._lock:
            url = self._state.asset_url
            name = self._state.asset_name
            checksums = self._state.checksums_url
            asset_size = self._state.asset_size

        def _progress(downloaded: int, total: int) -> None:
            with self._lock:
                self._state.downloaded_bytes = downloaded
                self._state.total_bytes = total
                self._state.percent = max(0, min(100, int(downloaded * 100 / total))) if total else 0

        def _verifying() -> None:
            with self._lock:
                if self._state.status == "downloading":
                    self._state.status = "verifying"
                    self._state.percent = 100

        try:
            path = download_update(
                url,
                name,
                self.download_folder,
                asset_size=asset_size,
                checksums_url=checksums,
                on_progress=_progress,
                on_verify=_verifying,
            )
        except Exception as exc:  # noqa: BLE001 - статус с понятным текстом
            with self._lock:
                self._state.status = "error"
                self._state.error = str(exc) or "Не удалось скачать обновление"
                self._state.percent = 0
            return

        with self._lock:
            self._state.status = "ready"
            self._state.installer_path = str(path)
            self._state.percent = 100
            self._state.error = ""

    def install(self) -> dict[str, Any]:
        with self._lock:
            if self._state.status != "ready" or not self._state.installer_path:
                raise UpdateError("Обновление ещё не скачано")
            path = self._state.installer_path
            self._state.status = "installing"
            self._state.error = ""
        try:
            launch_installer(
                path,
                allowed_dir=self.download_folder,
                install_dir=self.install_dir,
                popen=self._popen,
            )
        except Exception as exc:
            with self._lock:
                self._state.status = "error"
                self._state.error = str(exc) or "Не удалось запустить установщик"
            raise
        return self.snapshot()
