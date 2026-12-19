"""Тесты ядра Telegram-бота: доступ, callback_data, битрейт сжатия, очередь.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_bot_core -v
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import DEFAULT_SETTINGS  # noqa: E402


class TestAccessMiddleware(unittest.TestCase):
    def test_allowed_passes_and_stranger_silently_blocked(self):
        from bot.middlewares import AccessMiddleware

        mw = AccessMiddleware({111})
        calls = []

        async def handler(event, data):
            calls.append(data["event_from_user"].id)
            return "ok"

        async def scenario():
            ok = await mw(handler, object(), {"event_from_user": SimpleNamespace(id=111)})
            blocked = await mw(handler, object(), {"event_from_user": SimpleNamespace(id=222)})
            no_user = await mw(handler, object(), {})
            return ok, blocked, no_user

        ok, blocked, no_user = asyncio.run(scenario())
        self.assertEqual(ok, "ok")
        self.assertIsNone(blocked)
        self.assertIsNone(no_user)
        self.assertEqual(calls, [111])


class TestCallbackData(unittest.TestCase):
    def test_long_cyrillic_names_fit_64_bytes(self):
        from bot import keyboards as kb

        long_name = "Баннер_стримера_очень_длинное_имя_файла_превью_канал.png" * 2
        presets = ["Пресет_стримера_с_длинным_именем_канала_и_вебки"] * 3
        settings = dict(DEFAULT_SETTINGS)
        settings["crop_mode"] = "split"
        settings["banner"] = long_name
        markups = [
            kb.card_keyboard(settings),
            kb.banner_keyboard([long_name] * 4, settings),
            kb.presets_keyboard(presets),
            kb.webcam_keyboard(True),
            kb.webcam_keyboard(False),
            kb.cancel_keyboard(),
        ]
        for markup in markups:
            for row in markup.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode("utf-8")), 64,
                                         button.callback_data)

    def test_cb_rejects_overlong_data(self):
        from bot import keyboards as kb
        with self.assertRaises(ValueError):
            kb.cb("x" * 65)


class TestCompressBitrate(unittest.TestCase):
    def test_target_kbps_by_duration(self):
        from bot.worker import target_video_kbps
        self.assertEqual(target_video_kbps(30), 8000)    # clamp сверху
        self.assertEqual(target_video_kbps(60), 6120)
        self.assertEqual(target_video_kbps(90), 4027)
        self.assertEqual(target_video_kbps(600), 1000)   # clamp снизу


class TestBotConfig(unittest.TestCase):
    def test_empty_allowlist_refuses_start(self):
        from bot.config import BotConfigError, load_bot_config
        with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": "123:abc",
                                          "TG_ALLOWED_USER_IDS": ""}):
            with self.assertRaises(BotConfigError):
                load_bot_config()

    def test_missing_token_refuses_start(self):
        from bot.config import BotConfigError, load_bot_config
        with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": "",
                                          "TG_ALLOWED_USER_IDS": "1"}):
            with self.assertRaises(BotConfigError):
                load_bot_config()

    def test_parses_ids_and_defaults(self):
        from bot.config import load_bot_config
        with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": "123:abc",
                                          "TG_ALLOWED_USER_IDS": "1, 2"}):
            cfg = load_bot_config()
        self.assertEqual(cfg.allowed_ids, {1, 2})
        self.assertEqual(cfg.max_upload_mb, 48)
        self.assertTrue(cfg.auto_clean)

    def test_list_banners_includes_mov_and_mp4(self):
        from bot.config import BotConfig, list_banners
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("promo.mp4", "old.mov", "logo.png", "anim.gif",
                         "clip.webm", "notes.txt"):
                (Path(tmp) / name).write_bytes(b"0")
            cfg = BotConfig(token="t", allowed_ids={1}, banners_dir=Path(tmp),
                            auto_clean=True, max_upload_mb=48)
            self.assertEqual(list_banners(cfg),
                             ["anim.gif", "clip.webm", "logo.png", "old.mov", "promo.mp4"])


class TestWorkerQueue(unittest.TestCase):
    def test_sequential_execution_and_cancel_does_not_break_next(self):
        asyncio.run(self._scenario())

    async def _scenario(self):
        from bot.worker import Job, Worker
        from core.pipeline import JobConfig
        from core.processor import CancelledError

        bot = mock.AsyncMock()
        bot.send_message.return_value = SimpleNamespace(message_id=1)
        cfg = SimpleNamespace(auto_clean=False, max_upload_mb=48)
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe",
                                  encoder="libx264", nvenc=False)
        worker = Worker(bot, cfg, sysinfo)
        spans = []

        def fake_run_job(config, on_progress, on_clip_done, cancel_event,
                         log=None, renderer=None):
            start = time.monotonic()
            if config.src == "first":
                while not cancel_event.is_set():
                    time.sleep(0.01)
                spans.append((config.src, start, time.monotonic()))
                raise CancelledError("отмена тестом")
            time.sleep(0.05)
            spans.append((config.src, start, time.monotonic()))
            return SimpleNamespace(paths=[], metas=[], temp_files=[], duration=0.0)

        # Do not contend for an actual Studio render when running the offline suite.
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("bot.worker.paths.STORAGE_ROOT", Path(tmp)), \
                mock.patch("bot.worker.run_job", side_effect=fake_run_job):
            task = asyncio.create_task(worker.run())
            await asyncio.sleep(0.05)
            worker.enqueue(Job(config=JobConfig(src="first"), chat_id=1))
            worker.enqueue(Job(config=JobConfig(src="second"), chat_id=1))
            await asyncio.sleep(0.15)
            self.assertIsNotNone(worker.current)
            self.assertEqual(worker.current.config.src, "first")
            self.assertTrue(worker.cancel_current())
            await asyncio.sleep(0.4)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        self.assertEqual([s[0] for s in spans], ["first", "second"])
        # Строго последовательно: вторая задача стартовала после конца первой.
        self.assertLessEqual(spans[0][2], spans[1][1] + 1e-6)
        self.assertIsNone(worker.current)


if __name__ == "__main__":
    unittest.main(verbosity=2)
