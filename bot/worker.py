"""Очередь задач бота: строго 1 проект за раз, потоковая отправка клипов.

Блокирующий core.pipeline.run_job исполняется в asyncio.to_thread, поэтому
бот остаётся отзывчивым на /status, /cancel и новые ссылки. Отправка клипа
ставится в event loop через run_coroutine_threadsafe из потока рендера.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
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
from core import ai, paths, publisher
from core.pipeline import JobConfig, run_job
from core.processor import CancelledError, Renderer
from utils.system_check import PROJECT_ROOT, run_hidden

log = logging.getLogger("bot.worker")

EDIT_INTERVAL = 2.5  # троттлинг редактирования статус-сообщения, секунды


def target_video_kbps(duration_sec: float) -> int:
    """Целевой видеобитрейт под лимит Telegram: 46 МБ полезной нагрузки минус аудио."""
    kbps = int(((46 * 8192) / max(1.0, duration_sec)) - 160)
    return max(1000, min(8000, kbps))


@dataclass
class Job:
    config: JobConfig
    chat_id: int
    cancel_event: threading.Event = field(default_factory=threading.Event)
    status_message_id: int | None = None
    total: int = 0
    sent: int = 0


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
                await self._safe_edit(job, f"❌ Ошибка: {exc}")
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
            if self.loop is not None:
                asyncio.run_coroutine_threadsafe(self._safe_edit(job, text), self.loop)
        return cb

    def _clip_cb(self, job: Job):
        def cb(meta: dict, path: Path) -> None:
            if self.loop is not None:
                self._pending.append(
                    asyncio.run_coroutine_threadsafe(
                        self._send_clip(job, meta, Path(path)), self.loop))
        return cb

    # ------------------------------------------------------------- отправка
    async def _send_clip(self, job: Job, meta: dict, path: Path) -> None:
        job.sent += 1
        send_path = path
        compressed = False
        try:
            if path.stat().st_size > self.cfg.max_upload_mb * 1024 * 1024:
                send_path = await asyncio.to_thread(
                    self._compress, path, float(meta.get("duration") or 30.0))
                compressed = True
            parts = [f"Клип {meta['index'] + 1}" + (f"/{job.total}" if job.total else "")]
            if meta.get("title"):
                parts.append(str(meta["title"]))
            if meta.get("score") is not None:
                parts.append(f"🔥 {max(0, min(100, int(round(meta['score']))))}/100")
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
            # Соц-подпись от Qwen + реестр клипов: оригинал (не TG-копия)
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
            msg = await self.bot.send_video(
                chat_id=job.chat_id,
                video=FSInputFile(send_path),
                caption=caption,
                supports_streaming=True,
                width=1080,
                height=1920,
                duration=int(meta.get("duration") or 0),
                reply_markup=(kb.clip_keyboard(clip_id, platforms, ig_accounts=ig_accounts)
                              if platforms else None),
            )
            clips_store.update_clip(clip_id, tg_chat_id=job.chat_id,
                                    tg_message_id=msg.message_id)
        except Exception as exc:
            log.exception("Клип не отправлен")
            await self._safe_edit(job, f"❌ Клип {meta['index'] + 1} не отправлен: {exc}")
        finally:
            if compressed:
                send_path.unlink(missing_ok=True)
        await self._safe_edit(job, f"🎬 Отправлено клипов: {job.sent}"
                                   + (f"/{job.total}" if job.total else ""))

    def _compress(self, path: Path, duration: float) -> Path:
        kbps = target_video_kbps(duration)
        # Сжатая копия - на диск хранения, оригинал клипа не трогаем.
        out = paths.TEMP_DIR / (path.stem + "_tg.mp4")
        args = [self.sysinfo.ffmpeg, "-y", "-hide_banner", "-v", "error", "-i", str(path),
                "-c:v", self.sysinfo.encoder]
        if self.sysinfo.encoder == "h264_nvenc":
            args += ["-preset", "p4", "-rc", "vbr"]
        else:
            args += ["-preset", "fast"]
        args += ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
                 "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
        proc = run_hidden(args, capture_output=True, text=True,
                          timeout=max(120.0, duration * 6))
        if proc.returncode != 0 or not out.exists() or out.stat().st_size < 10000:
            raise RuntimeError("сжатие для TG не удалось: " + (proc.stderr or "")[-200:])
        return out

    # ------------------------------------------------------------- задача
    async def _process(self, job: Job) -> None:
        msg = await self.bot.send_message(job.chat_id, "⬇️ Загрузка…")
        job.status_message_id = msg.message_id
        if job.config.mode in ("local", "ai"):
            job.total = job.config.ai_count
        result = await asyncio.to_thread(
            run_job, job.config, self._progress_cb(job), self._clip_cb(job),
            job.cancel_event, log=lambda m: log.info(m), renderer=self.renderer)
        for future in self._pending:
            try:
                await asyncio.wrap_future(future)
            except Exception:
                log.exception("Отправка клипа упала")
        await self._safe_edit(job, f"✅ Готово: {len(result.paths)} клип(ов).")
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
        """
        if self.current is not None:
            raise RuntimeError("Сейчас идёт задача - очистка temp запрещена.")
        protected = clips_store.referenced_paths()
        freed = 0
        roots = [paths.TEMP_DIR]
        legacy = PROJECT_ROOT / "temp"
        if legacy != paths.TEMP_DIR and legacy.is_dir():
            roots.append(legacy)
        for temp in roots:
            for path in sorted(temp.rglob("*"), reverse=True):
                if path.is_file() and str(path) not in protected:
                    try:
                        freed += path.stat().st_size
                        path.unlink()
                    except OSError:
                        continue
            for path in sorted(temp.rglob("*"), reverse=True):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
        return freed / (1024 * 1024)
