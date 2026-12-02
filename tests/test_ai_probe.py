"""Ручная проверка ключа и модели Qwen API (нужна сеть). Не входит в смоук-тесты.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe tests\\test_ai_probe.py [model]

Ключ не печатается: только хост, модель и факт наличия ключа.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from core import ai  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = ai.load_config()
    if len(sys.argv) > 1:
        cfg["model"] = sys.argv[1]
    host = cfg["base_url"].split("//")[-1].split("/")[0]
    print(f"host={host} model={cfg['model']} key={'задан' if ai.has_key(cfg) else 'НЕТ'}")
    if not ai.has_key(cfg):
        print("FAIL: ключ не задан (.env / config.local.json)")
        return 1
    try:
        raw = ai._chat(cfg, "Ты тестовый ассистент.", 'Верни строго JSON {"ok": true}')
        data = ai._parse_json(raw)
    except Exception as exc:
        print(f"FAIL: {type(exc).__name__}: {str(exc)[:300]}")
        return 1
    if data.get("ok") is not True:
        print(f"FAIL: неожиданный ответ: {str(data)[:200]}")
        return 1
    print("OK: модель ответила чистым JSON")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
