"""Очередь задач бота: строго 1 проект за раз, потоковая отправка клипов.

Блокирующий core.pipeline.run_job исполняется в asyncio.to_thread, поэтому
бот остаётся отзывчивым на /status, /cancel и новые ссылки. Отправка клипа
ставится в event loop через run_coroutine_threadsafe из потока рендера.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import FSInputFile

from bot import clips_store
from bot import keyboards as kb
from core import ai, paths, publisher, runtime
from core.pipeline import JobConfig, run_job
from core.processor import CancelledError, Renderer
from core.video_utils import (
    compress_video_for_telegram,
)
from core.video_utils import (
    target_video_kbps as target_video_kbps,  # noqa: PLC0414 - публичный реэкспорт для тестов/бота
)
from utils.diagnostics import sanitize_diagnostic_text
from utils.system_check import PROJECT_ROOT, run_hidden

log = logging.getLogger("bot.worker")

EDIT_INTERVAL = 2.5  # троттлинг редактирования статус-сообщения, секунды


@dataclass
class Job:
    config: JobConfig
    chat_id: int
    cancel_event: threading.Event = field(default_factory=threading.Event)
    status_message_id: int | None = None
    total: int = 0
    sent: int = 0
    failed: int = 0
    last_error: str = ""


class Worker:
    def __init__(self, bot: Bot, bot_cfg, sysinfo) -> None:
        self.bot = bot
        self.cfg = bot_cfg
        self.sysinfo = sysinfo
        self.queue: asyncio.Queue[Job] = asyncio.Queue()
        self.current: Job | None = None
        self.renderer = Renderer()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._last_edit = 0.0
        self._pending: list[Future] = []
        self._render_thread: threading.Thread | None = None

    # ------------------------------------------------------------- очередь
    def enqueue(self, job: Job) -> int:
        self.queue.put_nowait(job)
        return self.queue.qsize() + (1 if self.current is not None else 0)

    def cancel_current(self) -> bool:
        if self.current is None:
            return False
        self.current.cancel_event.set()
        self.renderer.cancel()
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        """Отменяет активный рендер и ждёт его daemon-поток не дольше timeout."""
        self.cancel_current()
        thread = self._render_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout)))
        return not (thread is not None and thread.is_alive())

    async def drain_pending(self, timeout: float = 5.0) -> None:
        futures = list(self._pending)
        self._pending = []
        if not futures:
            return
        tasks = [asyncio.wrap_future(fut) for fut in futures]
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
        except (TimeoutError, asyncio.CancelledError):
            pass

    async def _run_render_daemon(self, fn):
        """Выполняет блокирующий render в daemon-потоке (не блокирует shutdown asyncio).

        Обычный asyncio.to_thread использует default executor с non-daemon потоками:
        если FFmpeg/yt-dlp завис, asyncio.run не мог завершиться даже после отмены задачи.
        """
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def _finish(value=None, exc: BaseException | None = None) -> None:
            if future.done():
                return
            if exc is not None:
                future.set_exception(exc)
            else:
                future.set_result(value)

        def _runner() -> None:
            try:
                value = fn()
            except BaseException as exc:  # noqa: BLE001 - пробрасываем в event loop
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(_finish, None, exc)
                    except RuntimeError:
                        pass
            else:
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(_finish, value, None)
                    except RuntimeError:
                        pass

        thread = threading.Thread(target=_runner, daemon=True, name="bot-render")
        self._render_thread = thread
        thread.start()
        return await future

    def clear_queue(self) -> int:
        removed = 0
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            removed += 1
            self.queue.task_done()
        return removed

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        while True:
            job = await self.queue.get()
            self.current = job
            self._pending = []
            try:
                await self._process(job)
            except CancelledError:
                await self._safe_edit(job, "⛔ Задача отменена.")
            except Exception as exc:
                log.exception("Задача упала")
                await self._safe_edit(job, f"❌ Ошибка: {sanitize_diagnostic_text(str(exc))[:500]}")
            finally:
                self.current = None
                self.queue.task_done()

    # ------------------------------------------------------------- прогресс
    async def _safe_edit(self, job: Job, text: str) -> None:
        if job.status_message_id is None:
            return
        try:
            await self.bot.edit_message_text(
                text, chat_id=job.chat_id, message_id=job.status_message_id)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                log.warning("edit_message_text: %s", exc)
        except TelegramRetryAfter as exc:
            log.warning("FloodWait %s с, пропускаю правку", exc.retry_after)
        except Exception as exc:
            log.warning("Статус не отредактирован: %s", exc)

    def _progress_cb(self, job: Job):
        def cb(stage: str, fraction: float | None) -> None:
            now = time.monotonic()
            if now - self._last_edit < EDIT_INTERVAL:
                return
            self._last_edit = now
            text = stage if fraction is None else f"{stage} ({fraction:.0%})"
            loop = self.loop
            if loop is not None and not loop.is_closed():
                try:
                    asyncio.run_coroutine_threadsafe(self._safe_edit(job, text), loop)
                except RuntimeError:
                    pass
        return cb

    def _clip_cb(self, job: Job):
        def cb(meta: dict, path: Path) -> None:
            loop = self.loop
            if loop is not None and not loop.is_closed():
                try:
                    self._pending.append(
                        asyncio.run_coroutine_threadsafe(
                            self._send_clip(job, meta, Path(path)), loop))
                except RuntimeError:
                    log.warning("Event loop закрыт — клип не поставлен в отправку")
        return cb

    # ------------------------------------------------------------- отправка
    async def _send_clip(self, job: Job, meta: dict, path: Path) -> None:
        send_path = path
        compressed = False
        max_upload_bytes = int(self.cfg.max_upload_mb) * 1024 * 1024
        try:
            if path.stat().st_size > max_upload_bytes:
                send_path = await asyncio.to_thread(
                    self._compress, path, float(meta.get("duration") or 30.0))
                compressed = True
            final_size = send_path.stat().st_size
            if final_size > max_upload_bytes:
                raise RuntimeError(
                    f"Файл после сжатия занимает {final_size} байт и превышает "
                    f"лимит отправки ({max_upload_bytes} байт)."
                )
            parts = [f"Клип {meta['index'] + 1}" + (f"/{job.total}" if job.total else "")]
            if meta.get("title"):
                parts.append(str(meta["title"]))
            if meta.get("score") is not None:
                parts.append(f"🔥 {max(0, min(100, round(meta['score'])))}/100")
            parts.append(f"⏱ {meta.get('duration', 0):.0f} с")
            window = meta.get("banner_window")
            if window:
                parts.append(f"🔊 Вставка: {window[0]:.1f}–{window[1]:.1f} с")
            elif meta.get("banner_reason") == "clip_too_short":
                parts.append("⚠️ Без вставки (ролик короче 20 с)")
            elif meta.get("banner_reason"):
                parts.append("⚠️ Без вставки (баннер не помещается)")
            if compressed:
                parts.append("📦 сжато для TG")
            info = " | ".join(parts)
            # Соц-подпись + реестр клипов: оригинал (не TG-копия)
            # остаётся на диске для публикации в Reels/TikTok.
            social = await asyncio.to_thread(
                ai.generate_social_caption, meta.get("title") or "Клип",
                meta.get("text", ""))
            clip_id = clips_store.register_clip(path, meta.get("title") or "",
                                                social, meta.get("text", ""))
            try:
                ig_accounts = await asyncio.to_thread(publisher.instagram_accounts)
                platforms = {"instagram"} if ig_accounts else set()
            except Exception as exc:
                log.warning("Аккаунты Zernio недоступны: %s", exc)
                ig_accounts = []
                platforms = set()
            caption = f"{social}\n{info}"[:1024]
            msg = await self.bot.send_document(
                chat_id=job.chat_id,
                document=FSInputFile(send_path),
                caption=caption,
                reply_markup=(kb.clip_keyboard(clip_id, platforms, ig_accounts=ig_accounts)
                              if platforms else None),
            )
            job.sent += 1
            try:
                clips_store.update_clip(clip_id, tg_chat_id=job.chat_id, tg_message_id=msg.message_id)
            except Exception:
                log.exception("Клип отправлен, но не удалось записать ID сообщения")
        except Exception as exc:
            log.exception("Клип не отправлен")
            job.failed += 1
            job.last_error = sanitize_diagnostic_text(str(exc))[:300]
            await self._safe_edit(job, f"❌ Клип {meta['index'] + 1} не отправлен: {job.last_error}")
            return
        finally:
            if compressed:
                send_path.unlink(missing_ok=True)
        await self._safe_edit(job, f"🎬 Отправлено клипов: {job.sent}"
                                   + (f"/{job.total}" if job.total else ""))

    def _compress(self, path: Path, duration: float) -> Path:
        # Сжатая копия - на диск хранения, оригинал клипа не трогаем.
        out = paths.TEMP_DIR / (f"{path.stem}_tg_{secrets.token_hex(6)}.mp4")
        return compress_video_for_telegram(
            path,
            out,
            ffmpeg=self.sysinfo.ffmpeg,
            duration_sec=duration,
            encoder=self.sysinfo.encoder,
            audio_bitrate="128k",
            min_bytes=10000,
            max_bytes=int(self.cfg.max_upload_mb) * 1024 * 1024,
            timeout=max(120.0, duration * 6),
            run_fn=run_hidden,
        )

    # ------------------------------------------------------------- задача
    async def _process(self, job: Job) -> None:
        msg = await self.bot.send_message(job.chat_id, "⬇️ Загрузка…")
        job.status_message_id = msg.message_id
        if job.config.mode in ("local", "ai"):
            job.total = job.config.ai_count

        def _on_lock_wait() -> None:
            log.info("Ожидание освобождения рендера (Studio/другая задача)…")
            if self.loop is not None:
                asyncio.run_coroutine_threadsafe(
                    self._safe_edit(job, "⏳ Ожидание освобождения рендера (Studio)…"),
                    self.loop,
                )

        def _run_locked():
            with runtime.render_lock(
                lock_dir=paths.STORAGE_ROOT,
                cancel_event=job.cancel_event,
                on_wait=_on_lock_wait,
            ):
                return run_job(
                    job.config,
                    self._progress_cb(job),
                    self._clip_cb(job),
                    job.cancel_event,
                    log=lambda m: log.info(m),
                    renderer=self.renderer,
                )

        try:
            result = await self._run_render_daemon(_run_locked)
        finally:
            # Drain this job's uploads before the next job reuses the pending list.
            pending = list(self._pending)
            self._pending = []
            for future in pending:
                try:
                    await asyncio.wrap_future(future)
                except Exception as exc:
                    job.failed += 1
                    job.last_error = sanitize_diagnostic_text(str(exc))[:300]
                    log.exception("Отправка клипа упала")
        summary = f"Создано клипов: {len(result.paths)}. Отправлено: {job.sent}."
        if job.failed:
            summary = f"⚠️ {summary} Не отправлено: {job.failed}. {job.last_error}"
        await self._safe_edit(job, summary)
        if self.cfg.auto_clean and result.temp_files:
            freed = await asyncio.to_thread(self._clean_files, result.temp_files)
            log.info("Автоочистка temp: %.1f МБ", freed)

    @staticmethod
    def _clean_files(files: list[Path]) -> float:
        protected = clips_store.referenced_paths()
        freed = 0
        for path in files:
            if str(path) in protected:
                continue
            try:
                freed += path.stat().st_size
                path.unlink(missing_ok=True)
            except OSError:
                continue
        return freed / (1024 * 1024)

    def clean_temp(self) -> float:
        """Принудительная очистка temp/ вне активной задачи; возвращает МБ.

        Клипы, на которые ссылается clips_registry.json, не удаляются.
        Активные live-captures и загрузки/uploads сохраняются.
        """
        if self.current is not None:
            raise RuntimeError("Сейчас идёт задача - очистка temp запрещена.")
        try:
            if runtime.is_render_locked(paths.STORAGE_ROOT):
                raise RuntimeError("Сейчас идёт рендер Studio/бота — очистка temp запрещена.")
        except RuntimeError:
            raise
        except Exception:
            pass
        protected = clips_store.referenced_paths()
        freed = 0
        roots = [paths.TEMP_DIR]
        legacy = PROJECT_ROOT / "temp"
        if legacy != paths.TEMP_DIR and legacy.is_dir():
            roots.append(legacy)
        for temp in roots:
            if not temp.is_dir():
                continue
            for path in sorted(temp.rglob("*"), reverse=True):
                if not path.is_file():
                    continue
                try:
                    rel_parts = path.relative_to(temp).parts
                except ValueError:
                    continue
                if rel_parts and rel_parts[0].lower() == "uploads":
                    continue
                if path.parent == temp / "live_captures" and path.suffix.lower() == ".mp4":
                    continue
                if str(path) in protected:
                    continue
                try:
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                except OSError:
                    continue
            for path in sorted(temp.rglob("*"), reverse=True):
                if path.is_dir():
                    try:
                        path.rmdir()
                    except OSError:
                        pass
        return freed / (1024 * 1024)
