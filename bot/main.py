"""Точка входа Telegram-бота: логи с ротацией, Long Polling, воркер очереди.

Запуск: python -m bot.main (или start_bot.bat с автоперезапуском).
Секреты (TG_BOT_TOKEN, ключи Qwen) никогда не пишутся в логи.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

from bot.config import BotConfigError, load_bot_config
from core import paths, runtime
from core.downloader import _system_proxy
from utils.system_check import SystemCheckError, check_system

BOT_DESCRIPTION = (
    "🎛 Пульт управления boCut Studio с телефона: запуск нарезки по ссылке, "
    "выбор пресетов и режимов кадра, контроль очереди и получение готовых клипов "
    "файлом без потери качества.\n\n"
    "Для работы Telegram-бота компьютер и программа boCut Studio должны быть включены.\n\n"
    "Если ролики с YouTube не скачиваются — проверьте, включён ли VPN на компьютере."
)
BOT_SHORT_DESCRIPTION = (
    "Пульт boCut Studio: нарезка по ссылке, пресеты, очередь и клипы файлом. "
    "ПК и boCut Studio должны быть включены."
)


async def set_bot_descriptions(bot) -> None:
    """Обновляет описание бота до /start; ошибки сети не мешают запуску."""
    logger = logging.getLogger("bot")
    try:
        await bot.set_my_description(description=BOT_DESCRIPTION)
    except Exception as exc:
        logger.warning("Не удалось обновить описание бота: %s", exc)
    try:
        await bot.set_my_short_description(short_description=BOT_SHORT_DESCRIPTION)
    except Exception as exc:
        logger.warning("Не удалось обновить краткое описание бота: %s", exc)


def _setup_logging() -> None:
    logs = runtime.logs_dir()
    logs.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(
        logs / "bot.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)


async def _amain() -> None:
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.aiohttp import AiohttpSession

    from bot.handlers import router
    from bot.middlewares import AccessMiddleware
    from bot.studio_client import StudioClient
    from bot.worker import Worker

    cfg = load_bot_config()
    sysinfo = check_system()
    studio = StudioClient.from_env()
    # Длинный таймаут сессии: отправка видео до 48 МБ на мобильном аплинке.
    # Прокси обязателен: прямой TLS к api.telegram.org из РФ висит/обрывается,
    # как и у YouTube; aiohttp сам системный прокси Windows не читает.
    proxy = _system_proxy()
    if proxy:
        logging.getLogger("bot").info("Telegram через прокси: %s", proxy)
        session = AiohttpSession(timeout=300, proxy=proxy)
    else:
        session = AiohttpSession(timeout=300)
    bot = Bot(token=cfg.token, session=session)
    await set_bot_descriptions(bot)
    dp = Dispatcher()
    access = AccessMiddleware(cfg.allowed_ids)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(router)
    worker = Worker(bot, cfg, sysinfo)
    dp["worker"] = worker
    dp["bot_cfg"] = cfg
    dp["sysinfo"] = sysinfo
    dp["studio"] = studio
    logging.getLogger("bot").info(
        "Бот запущен: разрешённых пользователей %d, баннеры %s, лимит %d МБ, Studio API: %s",
        len(cfg.allowed_ids),
        cfg.banners_dir,
        cfg.max_upload_mb,
        studio.base_url if studio.configured else "автономно",
    )
    worker_task = asyncio.create_task(worker.run())
    try:
        await dp.start_polling(bot)
    finally:
        worker_task.cancel()
        await bot.session.close()


def main() -> None:
    runtime.ensure_stdio()
    # Консоль Windows может быть cp1252: русские логи не должны ронять бота.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # override=True: .env главнее унаследованных пустых TG_*-заглушек окружения.
    runtime.ensure_user_data_ready()
    load_dotenv(runtime.env_path(), override=True)
    _setup_logging()
    try:
        paths.configure()
    except paths.StorageError as exc:
        print(f"Бот не запущен: хранилище недоступно: {exc}", file=sys.stderr)
        sys.exit(2)
    try:
        asyncio.run(_amain())
    except BotConfigError as exc:
        print(f"Бот не запущен: {exc}", file=sys.stderr)
        sys.exit(2)
    except SystemCheckError as exc:
        print(f"Бот не запущен: {exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
