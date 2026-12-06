"""Сетевые утилиты boCut: единый резолвер активного прокси.

Прокси нужен инструментам, которые НЕ читают системный прокси Windows сами
(yt-dlp, OpenAI-совместимые SDK, huggingface_hub): без явной передачи они ходят
напрямую, а прямые TLS-соединения к YouTube / Hugging Face / Gemini из РФ
обрываются (SSL EOF). Браузер при этом работает, потому что использует системный
прокси. Здесь собирается тот же прокси, что видит браузер.
"""
from __future__ import annotations

import os
import sys


def resolve_active_proxy() -> str | None:
    """Активный прокси из env (HTTP(S)_PROXY) или системных настроек Windows.

    Возвращает URL вида ``http://127.0.0.1:7890`` либо ``None``, если прокси нет.
    """
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(var)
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
    return None
