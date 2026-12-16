"""Захват владельца бота: первый пользователь, отправивший /start в приватном чате.

Запуск: python -m bot.claim_owner [--force] [--yes].
По умолчанию новый user_id добавляется к существующему TG_ALLOWED_USER_IDS (.env)
без дублей; полная перезапись whitelist выполняется только с флагом --force.
Перед записью выводится найденный пользователь и запрашивается подтверждение
(--yes отключает интерактивный вопрос).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

from core import runtime
from core.downloader import _system_proxy

START_CMD_RE = re.compile(r"^/start(?:@[A-Za-z0-9_]+)?$")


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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m bot.claim_owner",
        description="Добавить Telegram user_id владельца в TG_ALLOWED_USER_IDS по /start в приватном чате.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="перезаписать TG_ALLOWED_USER_IDS только найденным ID (по умолчанию ID добавляется к списку)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="не спрашивать подтверждение перед записью в .env",
    )
    return parser.parse_args(argv)


def extract_private_start_user(update: dict) -> dict | None:
    """Возвращает from-пользователя, только если это приватный чат и строгая команда /start."""
    if not isinstance(update, dict):
        return None
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") != "private":
        return None
    text = str(message.get("text") or "").strip()
    if not START_CMD_RE.match(text):
        return None
    user = message.get("from")
    if not isinstance(user, dict) or not user.get("id"):
        return None
    return user


def _parse_allowed_tokens(value: str) -> list[str]:
    tokens: list[str] = []
    for part in re.split(r"[,;\s]+", value or ""):
        token = part.strip()
        if token and token not in tokens:
            tokens.append(token)
    return tokens


def update_allowed_user_id(env_path: Path, user_id: int, *, force: bool = False) -> list[str]:
    """Обновляет TG_ALLOWED_USER_IDS в .env. Возвращает итоговый список ID (строки)."""
    env_file = Path(env_path)
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.is_file() else []
    existing: list[str] = []
    first_key_index: int | None = None
    new_lines: list[str] = []
    for line in lines:
        if line.startswith("TG_ALLOWED_USER_IDS="):
            existing.extend(_parse_allowed_tokens(line.split("=", 1)[1]))
            if first_key_index is None:
                first_key_index = len(new_lines)
                new_lines.append("")
            continue
        new_lines.append(line)

    uid = str(int(user_id))
    if force:
        final_tokens = [uid]
    else:
        deduped: list[str] = []
        for token in existing:
            if token not in deduped:
                deduped.append(token)
        if uid not in deduped:
            deduped.append(uid)
        final_tokens = deduped or [uid]
    key_line = "TG_ALLOWED_USER_IDS=" + ",".join(final_tokens)
    if first_key_index is None:
        new_lines.append(key_line)
    else:
        new_lines[first_key_index] = key_line
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return final_tokens


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _format_user(user: dict) -> str:
    uid = user.get("id")
    username = str(user.get("username") or "").strip()
    first_name = str(user.get("first_name") or "").strip()
    return (
        f"id={uid}, "
        f"username={('@' + username) if username else '(нет)'}, "
        f"first_name={first_name or '(нет)'}"
    )


def _confirm(user: dict, *, yes: bool) -> bool:
    _safe_print(f"Найден пользователь: {_format_user(user)}")
    if yes:
        return True
    try:
        answer = input(
            f"Добавить пользователя {user.get('id')} в TG_ALLOWED_USER_IDS? [y/N]: "
        )
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes", "д", "да")


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # override=True: .env должен победить окружение, оставшееся от старого запуска.
    env_path = runtime.env_path()
    load_dotenv(env_path, override=True)
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    if not token:
        print("TG_BOT_TOKEN не задан в .env - укажите его от BotFather.")
        sys.exit(1)
    try:
        me = _api(token, "getMe", timeout=20)
    except Exception as exc:
        print(f"Telegram API недоступен: {exc}")
        sys.exit(1)
    if not me.get("ok"):
        print("Не удалось получить данные бота Telegram:", me.get("description"))
        sys.exit(1)
    print("Бот:", me["result"]["username"],
          "- ждём сообщение /start в приватном чате от владельца")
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
            try:
                offset = upd["update_id"] + 1
            except (KeyError, TypeError):
                continue
            user = extract_private_start_user(upd)
            if user is None:
                continue
            uid = int(user["id"])
            if not _confirm(user, yes=args.yes):
                print("Отменено. Запустите скрипт снова и подтвердите добавление.")
                return
            tokens = update_allowed_user_id(env_path, uid, force=args.force)
            action = "перезаписан" if args.force else "добавлен"
            print(
                f"OWNER_ID={uid} ({user.get('username') or user.get('first_name') or 'без имени'}) "
                f"{action} в TG_ALLOWED_USER_IDS={','.join(tokens)}"
            )
            return
    print("Таймаут ожидания (15 мин). Запустите скрипт снова и отправьте /start в "
          "приватном чате боту.")
    sys.exit(2)


if __name__ == "__main__":
    main()
