"""Маскирование учётных данных в логах Studio, бота и отчётах об ошибках."""
from __future__ import annotations

import logging
import re

_PROXY = re.compile(r"(https?|socks5h?)://[^:@/\s]+:[^/\s]*@", re.I)
_TELEGRAM = re.compile(r"(?<!\d)\d{6,}:[a-zA-Z0-9_-]{10,}")
_BEARER = re.compile(r"\b(Bearer|Basic)\s+[\w./+=~-]+", re.I)
_SECRET = re.compile(
    r"""(\b(?:[\w-]*token|[\w-]*api[_-]?key|password|bocut_session|sig(?:nature)?|authorization)"""
    r"""['"]?\s*[:=]\s*['"]?)([^'"\s,;&]+)""",
    re.I,
)


def sanitize_diagnostic_text(text: str) -> str:
    value = _PROXY.sub(r"\1://***:***@", text or "")
    value = _TELEGRAM.sub("<TG_TOKEN_MASKED>", value)
    value = _BEARER.sub(r"\1 ***", value)
    return _SECRET.sub(r"\1***", value)


class SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return sanitize_diagnostic_text(super().format(record))
