"""Офлайн-тесты P2: updater SHA-256, Telegram claim_owner/50MB/auto_webcam, AI JSON, GPU fallback."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import claim_owner
from bot import handlers as bot_handlers
from bot import worker as bot_worker
from core import ai, processor, updater, video_utils
from core.splitter import Segment
from studio.server import tg_export


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Resp:
    def __init__(
        self,
        status_code: int = 200,
        *,
        json_data: dict | None = None,
        text: str = "",
        chunks: tuple[bytes, ...] = (),
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json = json_data or {}
        self._text = text
        self._chunks = chunks
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx

            request = httpx.Request("GET", updater.LATEST_RELEASE_URL)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )

    def json(self) -> dict:
        return self._json

    @property
    def text(self) -> str:
        return self._text

    def iter_bytes(self, chunk_size: int = 0):
        del chunk_size
        yield from self._chunks


class _Stream:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp

    def __enter__(self) -> _Resp:
        return self._resp

    def __exit__(self, *exc_info: object) -> bool:
        return False


class _Client:
    def __init__(
        self,
        *,
        gets: dict[str, object] | None = None,
        stream_resp: _Resp | None = None,
    ) -> None:
        self.gets = dict(gets or {})
        self.stream_resp = stream_resp
        self.stream_called = False

    def __enter__(self) -> _Client:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def get(self, url: str) -> _Resp:
        value = self.gets.get(url)
        if value is None:
            raise AssertionError(f"unexpected GET {url}")
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[return-value]

    def stream(self, method: str, url: str) -> _Stream:
        del method, url
        self.stream_called = True
        if self.stream_resp is None:
            raise AssertionError("stream not configured")
        return _Stream(self.stream_resp)


class TestUpdaterChecksums(unittest.TestCase):
    URL = "https://example.test/boCut-Studio-1.5.0-Update.exe"
    NAME = "boCut-Studio-1.5.0-Update.exe"
    CHECKSUMS = "https://example.test/checksums.txt"

    def test_rejects_missing_checksums_and_expected_sha(self) -> None:
        client = _Client(stream_resp=_Resp(200, chunks=(b"payload",)))
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / self.NAME
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.download_update(
                    self.URL,
                    self.NAME,
                    Path(td),
                    checksums_url="",
                    expected_sha256="",
                    client=client,  # type: ignore[arg-type]
                )
            self.assertIn("checksums", str(ctx.exception).lower())
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".exe.part").exists())
            self.assertFalse(client.stream_called)

    def test_rejects_when_asset_missing_in_checksums(self) -> None:
        other = _sha(b"other")
        client = _Client(
            gets={self.CHECKSUMS: _Resp(200, text=f"{other}  other-file.exe\n")},
            stream_resp=_Resp(200, chunks=(b"payload",)),
        )
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / self.NAME
            with self.assertRaises(updater.UpdateError):
                updater.download_update(
                    self.URL,
                    self.NAME,
                    Path(td),
                    checksums_url=self.CHECKSUMS,
                    client=client,  # type: ignore[arg-type]
                )
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".exe.part").exists())
            self.assertFalse(client.stream_called)

    def test_rejects_asset_size_mismatch_and_removes_file(self) -> None:
        payload = b"payload-data"
        digest = _sha(payload)
        client = _Client(
            gets={self.CHECKSUMS: _Resp(200, text=f"{digest}  {self.NAME}\n")},
            stream_resp=_Resp(
                200,
                chunks=(payload,),
                headers={"content-length": str(len(payload))},
            ),
        )
        on_verify = mock.Mock()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / self.NAME
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.download_update(
                    self.URL,
                    self.NAME,
                    Path(td),
                    asset_size=len(payload) + 5,
                    checksums_url=self.CHECKSUMS,
                    on_verify=on_verify,
                    client=client,  # type: ignore[arg-type]
                )
            self.assertIn("Размер", str(ctx.exception))
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".exe.part").exists())
            on_verify.assert_called_once()

    def test_success_calls_on_verify_and_checks_size_and_hash(self) -> None:
        payload = b"valid-installer-bytes"
        digest = _sha(payload)
        client = _Client(
            gets={self.CHECKSUMS: _Resp(200, text=f"{digest} *{self.NAME}\n")},
            stream_resp=_Resp(200, chunks=(payload,)),
        )
        on_verify = mock.Mock()
        with tempfile.TemporaryDirectory() as td:
            target = updater.download_update(
                self.URL,
                self.NAME,
                Path(td),
                asset_size=len(payload),
                checksums_url=self.CHECKSUMS,
                on_verify=on_verify,
                client=client,  # type: ignore[arg-type]
            )
            self.assertEqual(target, Path(td) / self.NAME)
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(target.with_suffix(".exe.part").exists())
            on_verify.assert_called_once()

    def test_check_for_update_rejects_release_without_checksums(self) -> None:
        release = {
            "tag_name": "v1.5.0",
            "body": "notes",
            "html_url": "https://example.test/release",
            "assets": [
                {
                    "name": self.NAME,
                    "browser_download_url": self.URL,
                    "size": 100,
                }
            ],
        }
        client = _Client(
            gets={
                updater.LATEST_RELEASE_URL: _Resp(200, json_data=release),
            }
        )
        state = updater.check_for_update("1.4.2", client=client)  # type: ignore[arg-type]
        self.assertEqual(state["status"], "error")
        self.assertIn("checksums", state["error"].lower())

    def test_update_manager_missing_checksums_never_installs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            popen = mock.Mock()
            manager = updater.UpdateManager(
                current_version="1.4.2",
                download_folder=Path(td),
                install_dir=Path(td),
                client_factory=lambda: _Client(),
                popen=popen,
            )
            manager._state.status = "available"
            manager._state.asset_url = self.URL
            manager._state.asset_name = self.NAME
            manager._state.asset_size = 10
            manager._state.checksums_url = ""
            manager.start_download()
            thread = manager._thread
            assert thread is not None
            thread.join(timeout=3.0)
            snap = manager.snapshot()
            self.assertEqual(snap["status"], "error")
            self.assertIn("checksums", snap["error"].lower())
            with self.assertRaises(updater.UpdateError):
                manager.install()
            popen.assert_not_called()


class TestClaimOwner(unittest.TestCase):
    def _update(self, chat_type: str, text: str, uid: int = 555, update_id: int = 1) -> dict:
        return {
            "update_id": update_id,
            "message": {
                "text": text,
                "chat": {"id": uid, "type": chat_type},
                "from": {
                    "id": uid,
                    "username": "owner_new",
                    "first_name": "Алиса",
                },
            },
        }

    def test_filters_groups_and_non_start_messages(self) -> None:
        self.assertIsNone(
            claim_owner.extract_private_start_user(self._update("group", "/start"))
        )
        self.assertIsNone(
            claim_owner.extract_private_start_user(self._update("supergroup", "/start"))
        )
        self.assertIsNone(
            claim_owner.extract_private_start_user(self._update("private", "привет"))
        )
        user = claim_owner.extract_private_start_user(
            self._update("private", "/start")
        )
        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user["id"], 555)
        self.assertEqual(user["username"], "owner_new")
        self.assertEqual(user["first_name"], "Алиса")

    def test_appends_without_duplicates_and_force_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "KEEP_ME=1\nTG_ALLOWED_USER_IDS=111, 222\n# comment\n",
                encoding="utf-8",
            )
            tokens = claim_owner.update_allowed_user_id(env_path, 333)
            self.assertEqual(tokens, ["111", "222", "333"])
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("TG_ALLOWED_USER_IDS=111,222,333", text)
            self.assertIn("KEEP_ME=1", text)
            self.assertIn("# comment", text)

            # повторное добавление не создаёт дубль
            tokens2 = claim_owner.update_allowed_user_id(env_path, 333)
            self.assertEqual(tokens2, ["111", "222", "333"])
            self.assertEqual(
                env_path.read_text(encoding="utf-8").count("TG_ALLOWED_USER_IDS="), 1
            )

            # --force перезаписывает whitelist только новым ID
            tokens3 = claim_owner.update_allowed_user_id(env_path, 444, force=True)
            self.assertEqual(tokens3, ["444"])
            self.assertIn(
                "TG_ALLOWED_USER_IDS=444", env_path.read_text(encoding="utf-8")
            )
            self.assertNotIn("111", env_path.read_text(encoding="utf-8"))

    def test_confirmation_prints_user_and_respects_answer(self) -> None:
        user = {"id": 777, "username": "alice", "first_name": "Алиса"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with mock.patch("builtins.input", return_value="n") as m_input:
                self.assertFalse(claim_owner._confirm(user, yes=False))
            self.assertEqual(m_input.call_count, 1)
        printed = out.getvalue()
        self.assertIn("777", printed)
        self.assertIn("@alice", printed)
        self.assertIn("Алиса", printed)
        with contextlib.redirect_stdout(io.StringIO()):
            with mock.patch("builtins.input", return_value="y"):
                self.assertTrue(claim_owner._confirm(user, yes=False))
            self.assertTrue(claim_owner._confirm(user, yes=True))

    def test_main_ignores_group_and_plain_text_then_adds_private_start(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "TG_BOT_TOKEN=123:token\nTG_ALLOWED_USER_IDS=111,222\n",
                encoding="utf-8",
            )
            me = {"ok": True, "result": {"username": "test_bot"}}
            updates = {
                "ok": True,
                "result": [
                    self._update("group", "/start", uid=900, update_id=10),
                    self._update("private", "hello", uid=901, update_id=11),
                    self._update("private", "/start", uid=777, update_id=12),
                ],
            }
            calls: list[str] = []

            def fake_api(token: str, method: str, payload: dict | None = None, timeout: float = 45):
                del token, payload, timeout
                calls.append(method)
                return me if method == "getMe" else updates

            out = io.StringIO()
            with (
                mock.patch.object(claim_owner.runtime, "env_path", return_value=env_path),
                mock.patch.object(claim_owner, "_api", side_effect=fake_api),
                mock.patch.dict(os.environ, {}, clear=False),
                contextlib.redirect_stdout(out),
            ):
                claim_owner.main(["--yes"])
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("TG_ALLOWED_USER_IDS=111,222,777", text)
            self.assertEqual(calls, ["getMe", "getUpdates"])
            printed = out.getvalue()
            self.assertIn("id=777", printed)
            self.assertIn("@owner_new", printed)
            self.assertIn("Алиса", printed)

    def test_main_force_overwrites_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "TG_BOT_TOKEN=123:token\nTG_ALLOWED_USER_IDS=111,222\n",
                encoding="utf-8",
            )
            me = {"ok": True, "result": {"username": "test_bot"}}
            updates = {
                "ok": True,
                "result": [self._update("private", "/start", uid=888, update_id=20)],
            }

            def fake_api(token: str, method: str, payload: dict | None = None, timeout: float = 45):
                del token, payload, timeout
                return me if method == "getMe" else updates

            with (
                mock.patch.object(claim_owner.runtime, "env_path", return_value=env_path),
                mock.patch.object(claim_owner, "_api", side_effect=fake_api),
                mock.patch.dict(os.environ, {}, clear=False),
            ):
                claim_owner.main(["--force", "--yes"])
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("TG_ALLOWED_USER_IDS=888", text)
            self.assertNotIn("111", text)
            self.assertNotIn("222", text)


class TestTelegramCompressionAndLimits(unittest.TestCase):
    def test_compress_reduces_bitrate_until_under_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            src.write_bytes(b"x" * 100)
            out = root / "out.mp4"
            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                del kwargs
                calls.append(list(cmd))
                kbps = int(cmd[cmd.index("-b:v") + 1].rstrip("k"))
                out.write_bytes(b"v" * (kbps * 100))
                return SimpleNamespace(returncode=0, stderr="")

            res = video_utils.compress_video_for_telegram(
                src,
                out,
                ffmpeg="ffmpeg",
                duration_sec=20.0,
                encoder="libx264",
                max_bytes=50_000,
                min_bytes=100,
                run_fn=fake_run,
            )
            self.assertEqual(res, out)
            self.assertLessEqual(out.stat().st_size, 50_000)
            self.assertGreaterEqual(len(calls), 2)
            last_kbps = int(calls[-1][calls[-1].index("-b:v") + 1].rstrip("k"))
            self.assertLess(last_kbps, 8000)

    def test_compress_fails_with_clear_error_when_impossible(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            src.write_bytes(b"x" * 100)
            out = root / "out.mp4"
            calls: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                del kwargs
                calls.append(list(cmd))
                # всегда пишем файл больше лимита
                out.write_bytes(b"v" * 5000)
                return SimpleNamespace(returncode=0, stderr="")

            with self.assertRaises(RuntimeError) as ctx:
                video_utils.compress_video_for_telegram(
                    src,
                    out,
                    ffmpeg="ffmpeg",
                    duration_sec=20.0,
                    max_bytes=1000,
                    min_bytes=100,
                    run_fn=fake_run,
                )
            msg = str(ctx.exception)
            self.assertIn("Не удалось уложить", msg)
            self.assertIn("1000", msg)
            self.assertFalse(out.exists())
            flat = " ".join(" ".join(cmd) for cmd in calls)
            self.assertIn("scale=-2:720", flat)
            self.assertIn("scale=-2:540", flat)
            kbps_values = [
                int(cmd[cmd.index("-b:v") + 1].rstrip("k"))
                for cmd in calls
                if "-b:v" in cmd
            ]
            self.assertIn(300, kbps_values)
            self.assertTrue(any(k < 8000 for k in kbps_values))

    def test_tg_export_prepare_upload_checks_final_size(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "big.mp4"
            src.write_bytes(b"x" * 300)
            oversize = root / "compressed.mp4"
            oversize.write_bytes(b"y" * 300)
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", encoder="libx264")
            with (
                mock.patch.object(tg_export, "MAX_TG_UPLOAD_BYTES", 100),
                mock.patch("studio.server.tg_export.check_system", return_value=sysinfo),
                mock.patch(
                    "studio.server.tg_export.compress_video_for_telegram",
                    return_value=oversize,
                ),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    tg_export._prepare_upload_file(src, 10.0, root / "work")
            self.assertIn("превышает лимит", str(ctx.exception))
            self.assertIn("100", str(ctx.exception))

    def test_worker_sent_not_incremented_when_send_document_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clip = Path(td) / "clip.mp4"
            clip.write_bytes(b"clip-bytes")
            bot = mock.AsyncMock()
            bot.send_document.side_effect = RuntimeError("telegram send failed")
            cfg = SimpleNamespace(max_upload_mb=48, auto_clean=False)
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            worker = bot_worker.Worker(bot, cfg, sysinfo)
            job = bot_worker.Job(
                config=SimpleNamespace(src="x"),
                chat_id=123,
                total=1,
            )
            meta = {"index": 0, "title": "Clip", "duration": 10.0, "score": 80}
            with (
                mock.patch("bot.worker.ai.generate_social_caption", return_value="caption"),
                mock.patch("bot.worker.clips_store.register_clip", return_value="cid"),
                mock.patch("bot.worker.clips_store.update_clip") as m_upd,
                mock.patch("bot.worker.publisher.instagram_accounts", return_value=[]),
            ):
                asyncio.run(worker._send_clip(job, meta, clip))
            self.assertEqual(job.sent, 0)
            bot.send_document.assert_awaited_once()
            m_upd.assert_not_called()

            # успешная отправка документа увеличивает sent только после send_document
            bot2 = mock.AsyncMock()
            bot2.send_document.return_value = SimpleNamespace(message_id=55)
            worker2 = bot_worker.Worker(bot2, cfg, sysinfo)
            job2 = bot_worker.Job(config=SimpleNamespace(src="x"), chat_id=123, total=1)
            with (
                mock.patch("bot.worker.ai.generate_social_caption", return_value="caption"),
                mock.patch("bot.worker.clips_store.register_clip", return_value="cid2"),
                mock.patch("bot.worker.clips_store.update_clip") as m_upd2,
                mock.patch("bot.worker.publisher.instagram_accounts", return_value=[]),
            ):
                asyncio.run(worker2._send_clip(job2, meta, clip))
            self.assertEqual(job2.sent, 1)
            m_upd2.assert_called_once()
            self.assertIn("document", bot2.send_document.await_args.kwargs)
            self.assertNotIn("supports_streaming", bot2.send_document.await_args.kwargs)

    def test_worker_rejects_oversize_after_compression_without_send(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip = root / "clip.mp4"
            clip.write_bytes(b"x" * 200)
            oversize = root / "over.mp4"
            oversize.write_bytes(b"y" * 200)
            bot = mock.AsyncMock()
            cfg = SimpleNamespace(max_upload_mb=1, auto_clean=False)
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            worker = bot_worker.Worker(bot, cfg, sysinfo)
            job = bot_worker.Job(config=SimpleNamespace(src="x"), chat_id=123, total=1)
            meta = {"index": 0, "title": "Clip", "duration": 10.0, "score": 80}
            with (
                mock.patch.object(worker, "_compress", return_value=oversize),
                mock.patch("bot.worker.ai.generate_social_caption", return_value="caption"),
                mock.patch("bot.worker.clips_store.register_clip", return_value="cid"),
                mock.patch("bot.worker.clips_store.update_clip") as m_upd,
                mock.patch("bot.worker.publisher.instagram_accounts", return_value=[]),
            ):
                # лимит 0 МБ: после сжатия файл всё равно больше лимита
                cfg.max_upload_mb = 0
                asyncio.run(worker._send_clip(job, meta, clip))
            self.assertEqual(job.sent, 0)
            bot.send_document.assert_not_awaited()
            m_upd.assert_not_called()


class TestAutoWebcamBusyReset(unittest.TestCase):
    def _draft(self):
        return bot_handlers.Draft(
            src="https://example.test/video",
            settings={},
            banners=[],
            presets=[],
        )

    def _callback(self, note, *, send_message_side_effect=None, send_photo_side_effect=None):
        bot = mock.MagicMock()
        bot.send_message = mock.AsyncMock(
            return_value=note, side_effect=send_message_side_effect
        )
        bot.send_photo = mock.AsyncMock(
            return_value=SimpleNamespace(message_id=2),
            side_effect=send_photo_side_effect,
        )
        return SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=123)),
            bot=bot,
        )

    def _run(self, callback, draft):
        with tempfile.TemporaryDirectory() as td:
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg")
            with (
                mock.patch.object(bot_handlers, "FSInputFile", side_effect=lambda p: str(p)),
                mock.patch.object(bot_handlers.ai, "load_config", return_value={}),
                mock.patch.object(bot_handlers.paths, "TEMP_DIR", Path(td)),
                mock.patch.object(bot_handlers.asyncio, "to_thread", mock.AsyncMock(return_value=None)),
            ):
                asyncio.run(
                    bot_handlers._auto_webcam(callback, draft, 60.0, sysinfo)
                )

    def test_busy_reset_when_send_photo_raises(self) -> None:
        note = mock.MagicMock()
        note.edit_text = mock.AsyncMock()
        note.delete = mock.AsyncMock()
        callback = self._callback(note, send_photo_side_effect=RuntimeError("send_photo failed"))
        draft = self._draft()
        self._run(callback, draft)
        self.assertFalse(draft.busy)
        note.edit_text.assert_awaited()
        note.delete.assert_not_awaited()

    def test_busy_reset_when_note_delete_raises(self) -> None:
        note = mock.MagicMock()
        note.edit_text = mock.AsyncMock()
        note.delete = mock.AsyncMock(side_effect=RuntimeError("delete failed"))
        callback = self._callback(note)
        draft = self._draft()
        self._run(callback, draft)
        self.assertFalse(draft.busy)
        callback.bot.send_photo.assert_awaited_once()
        note.delete.assert_awaited_once()

    def test_busy_reset_when_send_message_raises(self) -> None:
        note = mock.MagicMock()
        callback = self._callback(note, send_message_side_effect=RuntimeError("send_message failed"))
        draft = self._draft()
        self._run(callback, draft)
        self.assertFalse(draft.busy)


class TestAiJsonParser(unittest.TestCase):
    def test_prefix_suffix_and_fenced_json_in_middle(self) -> None:
        self.assertEqual(
            ai._parse_json('Вот результат: {"ok": true, "n": 1} — готово'),
            {"ok": True, "n": 1},
        )
        raw = (
            'Сначала пояснение.\n```json\n'
            '{"text": "фигурная скобка } и кавычка \\" внутри", "arr": [1, 2]}\n'
            '```\nИ хвост ответа.'
        )
        data = ai._parse_json(raw)
        self.assertEqual(data["text"], 'фигурная скобка } и кавычка " внутри')
        self.assertEqual(data["arr"], [1, 2])

    def test_array_and_invalid_prefix(self) -> None:
        self.assertEqual(ai._parse_json('Ответ: [{"a": 1}, {"b": 2}] хвост'), [{"a": 1}, {"b": 2}])
        self.assertEqual(ai._parse_json('Note {broken} then {"ok": 1}'), {"ok": 1})
        with self.assertRaises(ValueError) as ctx:
            ai._parse_json("там нет json")
        self.assertNotIsInstance(ctx.exception, json.JSONDecodeError)

    def test_callers_fallback_instead_of_raw_json_error(self) -> None:
        events = [(0.0, 2.0, "Привет"), (2.0, 4.0, "Мир")]
        with mock.patch.object(ai, "_chat", return_value="модель вернула не JSON"):
            with self.assertRaises(ValueError):
                ai.find_highlights(events, count=1, duration=5.0, cfg={"model": "m"})

        with mock.patch.object(ai, "_chat", return_value="не json"):
            self.assertEqual(ai.improve_texts(["а", "б"], {"model": "m"}), ["а", "б"])
            self.assertEqual(ai.correct_texts(["а", "б"], {"model": "m"}), ["а", "б"])
            self.assertEqual(
                ai.generate_social_caption("Т", "текст", cfg={}, log=lambda _m: None),
                "Т\n#reels #тренды #видео #рекомендации",
            )
        cands = [
            SimpleNamespace(start=0.0, end=10.0, score=1.0, title="a", text="a"),
            SimpleNamespace(start=10.0, end=20.0, score=0.9, title="b", text="b"),
        ]
        with mock.patch.object(ai, "_chat", return_value="не json"):
            self.assertEqual(ai.select_highlights(cands, 2, {"model": "m"}), cands)

        with (
            mock.patch.object(ai, "_image_data_uri", return_value="data:image/jpeg;base64,AA=="),
            mock.patch.object(ai, "_vl_chat", return_value="не json"),
        ):
            res = ai.detect_webcam_bbox(
                "img.png", cfg={"model": "m", "api_key": "k", "base_url": "https://x"}
            )
        self.assertFalse(res["found"])


class TestGpuFallbackAndCancel(unittest.TestCase):
    def test_gpu_encoder_error_switches_to_cpu(self) -> None:
        calls: list[tuple[str, str | None]] = []
        state = {"hw_failed": False}
        logs: list[str] = []

        def attempt(enc: str, preset: str | None) -> None:
            calls.append((enc, preset))
            if enc != "libx264":
                raise RuntimeError("h264_nvenc: CUDA driver version is insufficient / init failed")

        processor._attempt_render_with_fallback(
            attempt_fn=attempt,
            active_encoder="h264_nvenc",
            active_preset="p4",
            state=state,
            lock=threading.Lock(),
            clip_index=0,
            log=logs.append,
        )
        self.assertTrue(state["hw_failed"])
        self.assertEqual(calls, [("h264_nvenc", "p4"), ("libx264", "veryfast")])
        self.assertTrue(logs)

    def test_non_gpu_errors_propagate_without_disabling_gpu(self) -> None:
        cases = [
            "Error opening input file C:/tmp/missing.mp4: No such file or directory",
            "Error initializing complex filters. No such filter: 'drawtext'",
            "Error opening output file C:/tmp/sub.ass: No such file or directory",
            "Permission denied: C:/tmp/fonts/Montserrat.ttf",
        ]
        for message in cases:
            with self.subTest(message=message):
                calls: list[tuple[str, str | None]] = []
                state = {"hw_failed": False}

                def attempt(enc: str, preset: str | None, msg=message, calls=calls) -> None:
                    calls.append((enc, preset))
                    raise RuntimeError(msg)

                with self.assertRaises(RuntimeError) as ctx:
                    processor._attempt_render_with_fallback(
                        attempt_fn=attempt,
                        active_encoder="h264_nvenc",
                        active_preset="p4",
                        state=state,
                        lock=threading.Lock(),
                        clip_index=0,
                        log=lambda _m: None,
                    )
                self.assertEqual(str(ctx.exception), message)
                self.assertFalse(state["hw_failed"])
                self.assertEqual(calls, [("h264_nvenc", "p4")])

    def test_render_clips_propagates_filter_error_without_cpu_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            src.write_bytes(b"x" * 100)
            seen: list[str] = []

            class FakeRenderer:
                def render_clip(self, cmd, duration, progress=None, cancel_event=None, below_normal=False):
                    enc = cmd[cmd.index("-c:v") + 1]
                    seen.append(enc)
                    raise RuntimeError("Error initializing complex filters. No such filter: 'drawtext'")

                def cancel(self) -> None:
                    return None

            with mock.patch.object(processor, "measure_loudness", return_value=None):
                with self.assertRaises(RuntimeError) as ctx:
                    processor.render_clips(
                        "ffmpeg",
                        src,
                        [Segment(0.0, 5.0)],
                        root / "out",
                        "center",
                        "h264_nvenc",
                        renderer=FakeRenderer(),
                    )
            self.assertIn("No such filter", str(ctx.exception))
            self.assertEqual(seen, ["h264_nvenc"])

    def test_measure_loudness_honors_cancel_event(self) -> None:
        ev = threading.Event()
        ev.set()
        with self.assertRaises(processor.CancelledError):
            processor.measure_loudness(
                "ffmpeg", "missing.mp4", Segment(0.0, 2.0), cancel_event=ev
            )

    def test_render_clips_cancel_does_not_wait_for_blocked_workers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            src.write_bytes(b"x" * 100)
            cancel_event = threading.Event()
            release = threading.Event()
            started = threading.Event()
            count = {"n": 0}
            count_lock = threading.Lock()

            def slow_loudness(ffmpeg, source, segment, audio_stream_index=None, *, cancel_event=None):
                del ffmpeg, source, segment, audio_stream_index, cancel_event
                with count_lock:
                    count["n"] += 1
                    if count["n"] >= 2:
                        started.set()
                release.wait(timeout=5.0)

            class FakeRenderer:
                def render_clip(self, *args, **kwargs):
                    return None

                def cancel(self) -> None:
                    return None

            result: dict[str, object] = {}

            def run() -> None:
                try:
                    with mock.patch.object(processor, "measure_loudness", side_effect=slow_loudness):
                        processor.render_clips(
                            "ffmpeg",
                            src,
                            [Segment(0.0, 5.0), Segment(5.0, 10.0)],
                            root / "out",
                            "center",
                            "libx264",
                            cancel_event=cancel_event,
                            renderer=FakeRenderer(),
                            workers=2,
                        )
                except BaseException as exc:
                    result["exc"] = exc

            worker = threading.Thread(target=run)
            worker.start()
            try:
                self.assertTrue(started.wait(timeout=2.0))
                cancel_event.set()
                worker.join(timeout=2.0)
                self.assertFalse(worker.is_alive(), "render_clips завис в ожидании воркеров после отмены")
                self.assertIsInstance(result.get("exc"), processor.CancelledError)
            finally:
                release.set()
                worker.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
