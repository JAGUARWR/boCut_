"""Сетевые утилиты boCut: единый резолвер активного прокси.

Прокси нужен инструментам, которые НЕ читают системный прокси Windows сами
(yt-dlp, OpenAI-совместимые SDK, huggingface_hub): без явной передачи они ходят
напрямую, а прямые TLS-соединения к YouTube / Hugging Face / Gemini из РФ
обрываются (SSL EOF). Браузер при этом работает, потому что использует системный
прокси. Здесь собирается тот же прокси, что видит браузер.
"""
from __future__ import annotations

import os
import re
import socket
import sys
import threading
import urllib.request

HF_ENV_LOCK = threading.Lock()
LOCAL_PROXY_PORTS: tuple[int, ...] = (7890, 10808, 10809, 2080, 2081, 1080)
_LOCAL_PROXY_SCHEMES: dict[int, str] = {
    1080: "socks5h",
    10809: "socks5h",
    7890: "http",
    10808: "http",
    2080: "http",
    2081: "http",
}


def normalize_proxy_url(raw: str | None) -> str | None:
    """Нормализует пользовательский URL прокси (добавляет http://, если не указана схема)."""
    val = (raw or "").strip()
    if not val:
        return None
    if "://" not in val:
        return f"http://{val}"
    return val


def mask_proxy_url(proxy: str | None) -> str:
    """Скрывает логин/пароль в URL прокси для безопасного логирования и отчётов."""
    if not proxy:
        return ""
    return re.sub(r"(://)([^:/@\s]+):([^/@\s]+)@", r"\1***:***@", proxy)


def detect_local_proxy(timeout: float = 0.15) -> str | None:
    """Проверяет локальные порты популярных VPN/прокси-клиентов на 127.0.0.1."""
    for port in LOCAL_PROXY_PORTS:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                scheme = _LOCAL_PROXY_SCHEMES.get(port, "http")
                return f"{scheme}://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def test_youtube_reachability(proxy: str | None = None, timeout: float = 3.5) -> tuple[bool, str]:
    """Проверяет доступность YouTube напрямую или через указанный прокси."""
    handler = urllib.request.ProxyHandler({"https": proxy, "http": proxy} if proxy else {})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(
        "https://www.youtube.com/generate_204",
        method="HEAD",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        if proxy and str(proxy).lower().startswith("socks"):
            return False, "Проверка через SOCKS-прокси не поддерживается; проверьте YouTube в браузере"
        with opener.open(req, timeout=timeout) as resp:
            return (200 <= resp.status < 400, f"HTTP {resp.status}")
    except Exception as exc:
        return (False, mask_proxy_url(str(exc)))


def resolve_active_proxy(*, probe_local: bool = False) -> str | None:
    """Активный прокси из CUSTOM_PROXY, env (HTTP(S)_PROXY), системного реестра Windows или локальных портов VPN."""
    for var in ("CUSTOM_PROXY", "BOCUT_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = normalize_proxy_url(os.environ.get(var))
        if value:
            return value
    if sys.platform.startswith("win"):
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if enable and server:
                if "=" in server:
                    parts = {
                        k.strip().lower(): v.strip()
                        for k, v in (p.split("=", 1) for p in server.split(";") if "=" in p)
                    }
                    if parts.get("https"):
                        server = parts["https"]
                    elif parts.get("http"):
                        server = parts["http"]
                    elif parts.get("socks"):
                        s_val = parts["socks"]
                        return s_val if "://" in s_val else f"socks5h://{s_val}"
                    else:
                        server = ""
                if server:
                    return server if "://" in server else f"http://{server}"
        except OSError:
            pass
    if probe_local:
        return detect_local_proxy()
    return None
