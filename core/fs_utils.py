"""Файловые операции, устойчивые к блокировкам Windows (Defender/Проводник)."""
from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
import time
import uuid
from pathlib import Path

log = logging.getLogger("core.fs_utils")

_BUSY_WINERRORS = {5, 32, 33}


def _winerror(exc: BaseException) -> int:
    return int(getattr(exc, "winerror", 0) or 0)


def _is_busy_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return _winerror(exc) in _BUSY_WINERRORS


def _is_cross_drive(exc: BaseException) -> bool:
    return _winerror(exc) == 17 or getattr(exc, "errno", None) == errno.EXDEV


def _clear_readonly(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    except OSError:
        pass


def safe_replace_file(
    src: Path | str,
    dst: Path | str,
    *,
    retries: int = 10,
    base_delay: float = 0.15,
) -> Path:
    """os.replace с ретраями на WinError 5/32/33 и фолбэком на копирование.

    Windows Defender и Проводник часто держат свежесозданный MP4 несколько
    секунд. Вместо падения клипа ждём и повторяем, а в крайнем случае
    копируем файл и best-effort удаляем источник.
    """
    source = Path(src)
    target = Path(dst)
    attempts = max(1, int(retries))
    delay = max(0.0, float(base_delay))
    last_error: OSError | None = None

    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return target
        except OSError as exc:
            # WinError 17/EXDEV — разные диски; сразу копируем, без ожидания.
            if _is_cross_drive(exc):
                last_error = exc
                break
            # Остальные не-busy ошибки сразу наружу.
            if not _is_busy_error(exc):
                raise
            last_error = exc
            _clear_readonly(source)
            _clear_readonly(target)
            if attempt >= attempts - 1:
                break
            time.sleep(delay)
            delay = min(0.6, delay * 1.25)

    # Фолбэк: копируем в уникальный sibling-файл и атомарно заменяем цель,
    # не перезаписывая существующий MP4 напрямую (частичная копия = битый клип).
    copy_delay = max(0.0, float(base_delay))
    for attempt in range(max(3, attempts // 2)):
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, tmp)
            try:
                os.replace(tmp, target)
            except OSError as exc:
                if target.exists():
                    raise
                # os.replace недоступен/не работает, но цели ещё нет — создаём её копией.
                _clear_readonly(tmp)
                shutil.copy2(tmp, target)
                _ = exc
        except OSError as exc:
            last_error = exc
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            _clear_readonly(source)
            _clear_readonly(target)
            if attempt >= max(2, attempts // 2 - 1):
                break
            time.sleep(copy_delay)
            copy_delay = min(0.6, copy_delay * 1.25)
        else:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            safe_unlink(source)
            return target

    if last_error is not None:
        raise last_error
    raise OSError(f"Не удалось заменить файл: {source} -> {target}")


def safe_unlink(
    path: Path | str,
    *,
    retries: int = 3,
    base_delay: float = 0.1,
) -> bool:
    """Удаляет файл, не бросая исключение: неудачная очистка staged не валит клип."""
    target = Path(path)
    delay = max(0.0, float(base_delay))
    for attempt in range(max(1, int(retries))):
        try:
            target.unlink(missing_ok=True)
            return True
        except OSError as exc:
            _clear_readonly(target)
            if attempt >= max(0, int(retries) - 1):
                log.warning("Не удалось удалить временный файл %s: %s", target, exc)
                return False
            time.sleep(delay)
            delay = min(0.5, delay * 1.4)
    return False
