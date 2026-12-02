"""Одноразовая привязка владельца бота.

Запуск: python -m bot.claim_owner - затем отправьте боту /start со своего
аккаунта. Первый присланный user_id записывается в TG_ALLOWED_USER_IDS (.env),
после чего запускайте start_bot.bat. Токен в вывод не попадает.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

from dotenv import load_dotenv

from core.downloader import _system_proxy
from utils.system_check import PROJECT_ROOT


def _api(token: str, method: str, payload: dict | None = None, timeout: float = 45) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"})
    proxy = _system_proxy()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy} if proxy else {}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # override=True: файл .env главнее унаследованного окружения (там могут
    # быть пустые TG_*-заглушки, которые иначе перетрут записанные значения).
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    if not token:
        print("TG_BOT_TOKEN пуст в .env - вставьте токен от BotFather.")
        sys.exit(1)
    try:
        me = _api(token, "getMe", timeout=20)
    except Exception as exc:
        print(f"Telegram API недоступен: {exc}")
        sys.exit(1)
    if not me.get("ok"):
        print("Токен не принят Telegram:", me.get("description"))
        sys.exit(1)
    print("Бот:", me["result"]["username"],
          "- жду первое сообщение: отправьте боту /start со своего аккаунта…")
    offset = None
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        payload = {"timeout": 30, "allowed_updates": ["message"]}
        if offset:
            payload["offset"] = offset
        try:
            res = _api(token, "getUpdates", payload)
        except Exception as exc:
            print(f"Сеть: {exc}; повтор через 3 с")
            time.sleep(3)
            continue
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            user = (upd.get("message") or {}).get("from") or {}
            if not user.get("id"):
                continue
            uid = user["id"]
            env_path = PROJECT_ROOT / ".env"
            lines = []
            found = False
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("TG_ALLOWED_USER_IDS="):
                    lines.append(f"TG_ALLOWED_USER_IDS={uid}")
                    found = True
                else:
                    lines.append(line)
            if not found:
                lines.append(f"TG_ALLOWED_USER_IDS={uid}")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"OWNER_ID={uid} ({user.get('username') or user.get('first_name')}) "
                  f"записан в TG_ALLOWED_USER_IDS")
            return
    print("Время ожидания вышло (15 мин). Запустите снова и отправьте /start.")
    sys.exit(2)


if __name__ == "__main__":
    main()
