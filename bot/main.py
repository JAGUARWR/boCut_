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
from utils.diagnostics import SafeFormatter, sanitize_diagnostic_text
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
    formatter = SafeFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(
        logs / "bot.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)


async def handle_bot_error(event) -> bool:
    """Глобальный error-handler aiogram: пишет ошибку в лог и отвечает пользователю."""
    logger = logging.getLogger("bot")
    exception = getattr(event, "exception", None)
    if exception is not None:
        logger.error(
            "Необработанная ошибка Telegram-бота: %s",
            exception,
            exc_info=(type(exception), exception, exception.__traceback__),
        )
    else:
        logger.error("Необработанная ошибка Telegram-бота без exception")
    reason = " ".join(sanitize_diagnostic_text(str(exception or "")).split())[:180]
    if not reason and exception is not None:
        reason = type(exception).__name__
    if not reason:
        reason = "неизвестная ошибка"
    text = f"❌ Не удалось обработать сообщение: {reason}"
    update = getattr(event, "update", None)
    callback = getattr(update, "callback_query", None)
    message = getattr(update, "message", None)
    if message is None and callback is not None:
        message = getattr(callback, "message", None)
    if callback is not None:
        try:
            await callback.answer("❌ Ошибка", show_alert=True)
        except Exception:
            pass
    if message is not None:
        try:
            await message.answer(text)
            return True
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке в чат")
    bot = getattr(callback, "bot", None) or getattr(message, "bot", None)
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    if chat_id is None and callback is not None:
        chat_id = getattr(getattr(callback, "message", None), "chat", None)
        chat_id = getattr(chat_id, "id", None)
    if bot is not None and chat_id is not None:
        try:
            await bot.send_message(int(chat_id), text)
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке через bot.send_message")
    return True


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
        logging.getLogger("bot").info("Telegram через прокси: %s", sanitize_diagnostic_text(proxy))
        session = AiohttpSession(timeout=300, proxy=proxy)
    else:
        session = AiohttpSession(timeout=300)
    bot = Bot(token=cfg.token, session=session)
    await set_bot_descriptions(bot)
    dp = Dispatcher()
    access = AccessMiddleware(cfg.allowed_ids)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.errors.register(handle_bot_error)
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
        worker.cancel_current()
        worker_task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(worker_task, return_exceptions=True), timeout=3.0
            )
        except (TimeoutError, asyncio.CancelledError):
            pass
        try:
            await worker.drain_pending(timeout=3.0)
        except Exception:
            pass
        try:
            await asyncio.to_thread(worker.stop, 3.0)
        except Exception:
            pass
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
