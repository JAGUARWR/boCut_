"""Аутентификация локального API boCut Studio: X-API-Token, HttpOnly-cookie, Host/CSRF-защита."""
from __future__ import annotations

import hmac
import os
import re
import secrets

from core import runtime

SESSION_COOKIE_NAME = "bocut_session"
TOKEN_ENV_VAR = "BOCUT_API_TOKEN"

_VALID_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$|^testserver$", re.I)


def resolve_api_token(explicit: str | None = None) -> str:
    """Возвращает переданный/env токен BOCUT_API_TOKEN или генерирует свежий случайный."""
    raw = (explicit if explicit is not None else os.environ.get(TOKEN_ENV_VAR) or "").strip()
    if raw:
        return raw
    return secrets.token_urlsafe(32)


def verify_token(candidate: str | None, expected: str) -> bool:
    """Сравнивает токены за постоянное время (защита от timing-атак)."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.strip().encode("utf-8"), expected.encode("utf-8"))


def is_valid_local_host(host_header: str | None) -> bool:
    """Защита от DNS Rebinding: разрешаем только loopback 127.0.0.1 / localhost (и testserver в тестах)."""
    host = (host_header or "").strip()
    if not host:
        return False
    return bool(_VALID_HOST_RE.match(host))


def is_cookie_media_route(method: str, path: str) -> bool:
    """Разрешает авторизацию по HttpOnly-cookie только для безопасных GET/HEAD медиа-потоков.

    /api/retentions/<file> включён: <video src=...> в живом превью 9:16 не может
    отправить X-API-Token, поэтому файл залипалки читается по cookie (сам маршрут
    и дальше защищён middleware с постоянной сверкой токена).
    """
    if method.upper() not in ("GET", "HEAD"):
        return False
    return (
        path.startswith("/api/media/")
        or path.startswith("/api/retention/preview/")
        or path.startswith("/api/retentions/")
    )


# Домены, которые разрешено открывать через POST /api/open-url (аудит M-8).
# Сейчас это только кнопка «Поддержать проект» в SidebarConfig.tsx.
ALLOWED_EXTERNAL_HOSTS = frozenset({"donationalerts.com"})


def is_allowed_external_host(host: str | None) -> bool:
    """Проверяет хост по allowlist (поддомены разрешены, посторонние хосты — нет)."""
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized:
        return False
    return any(
        normalized == allowed or normalized.endswith("." + allowed)
        for allowed in ALLOWED_EXTERNAL_HOSTS
    )


def build_allowed_origins(server_port: int | None = None) -> list[str]:
    """Точный whitelist CORS без wildcard '*': только свой origin (+ Vite в dev-режиме)."""
    origins: list[str] = []
    if server_port and int(server_port) > 0:
        p = int(server_port)
        origins.extend([f"http://127.0.0.1:{p}", f"http://localhost:{p}"])
    else:
        origins.extend(["http://127.0.0.1", "http://localhost"])

    if not runtime.is_frozen():
        for dev_origin in (
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ):
            if dev_origin not in origins:
                origins.append(dev_origin)
    return origins
