"""Тесты PR 3: SQLite WAL, кэш StudioDB в боте, общее сжатие TG, render_lock и HW-кодер в retention_bg."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from bot import handlers as bot_handlers
from bot import worker as bot_worker
from core import paths, processor, retention_bg, runtime, video_utils
from studio.server import db as db_mod
from studio.server import tg_export


class TestPr3DbAndBotCache(unittest.TestCase):
    def test_studiodb_sets_wal_once_and_per_connection_pragmas(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "studio.db"
            executed: list[str] = []
            orig_connect = db_mod.StudioDB._connect

            def wrapped_connect(self_db):
                conn = orig_connect(self_db)

                class _ProxyConn:
                    def __init__(self, real):
                        self._real = real

                    def execute(self, sql, *args, **kwargs):
                        executed.append(str(sql))
                        return self._real.execute(sql, *args, **kwargs)

                    def executescript(self, sql):
                        return self._real.executescript(sql)

                    def commit(self):
                        return self._real.commit()

                    def rollback(self):
                        return self._real.rollback()

                    def close(self):
                        return self._real.close()

                    def __enter__(self):
                        self._real.__enter__()
                        return self

                    def __exit__(self, *exc):
                        return self._real.__exit__(*exc)

                    def __getattr__(self, item):
                        return getattr(self._real, item)

                return _ProxyConn(conn)

            with mock.patch.object(db_mod.StudioDB, "_connect", autospec=True, side_effect=wrapped_connect):
                db = db_mod.StudioDB(db_path)

            wal_init_count = sum(1 for sql in executed if "journal_mode=WAL" in sql)
            self.assertEqual(wal_init_count, 1)

            executed.clear()
            db.list_projects()
            db.list_tg_projects()
            self.assertEqual(sum(1 for sql in executed if "journal_mode=WAL" in sql), 0)

            conn = db._connect()
            try:
                mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                busy = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
                sync = int(conn.execute("PRAGMA synchronous").fetchone()[0])
                fk = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            finally:
                conn.close()

            self.assertEqual(mode, "wal")
            self.assertGreaterEqual(busy, 10000)
            self.assertEqual(sync, 1)  # NORMAL == 1
            self.assertEqual(fk, 1)

    def test_bot_projects_db_reused_and_resets_on_root_change(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            old_root = paths.STORAGE_ROOT
            bot_handlers._PROJECTS_DB_CACHE = None
            bot_handlers._PROJECTS_DB_EXPECTED = None
            try:
                paths.STORAGE_ROOT = Path(td1)
                db1 = bot_handlers._projects_db()
                db2 = bot_handlers._projects_db()
                self.assertIs(db1, db2)

                paths.STORAGE_ROOT = Path(td2)
                db3 = bot_handlers._projects_db()
                self.assertIsNot(db1, db3)
                self.assertEqual(db3.db_path, (Path(td2) / "studio.db").resolve())
            finally:
                paths.STORAGE_ROOT = old_root
                bot_handlers._PROJECTS_DB_CACHE = None
                bot_handlers._PROJECTS_DB_EXPECTED = None


class TestPr3TelegramCompression(unittest.TestCase):
    def test_compress_video_for_telegram_hw_fallback_and_workers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "clip.mp4"
            src.write_bytes(b"x" * 2048)
            out = root / "clip_tg.mp4"

            calls: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                calls.append(list(cmd))
                out_file = Path(cmd[-1])
                if "h264_amf" in cmd:
                    return types.SimpleNamespace(returncode=1, stderr="AMF init failed")
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b"v" * 20000)
                return types.SimpleNamespace(returncode=0, stderr="")

            res = video_utils.compress_video_for_telegram(
                src,
                out,
                ffmpeg="ffmpeg",
                duration_sec=20.0,
                encoder="h264_amf",
                audio_bitrate="128k",
                min_bytes=10000,
                run_fn=fake_run,
            )
            self.assertEqual(res, out)
            self.assertEqual(len(calls), 2)
            self.assertIn("-quality", calls[0])
            self.assertIn("libx264", calls[1])

            # Check bot.worker.Worker._compress and studio.server.tg_export._prepare_upload_file
            old_temp = paths.TEMP_DIR
            paths.TEMP_DIR = root / "temp"
            paths.TEMP_DIR.mkdir(parents=True, exist_ok=True)
            try:
                worker_obj = bot_worker.Worker(
                    mock.MagicMock(),
                    types.SimpleNamespace(max_upload_mb=1, auto_clean=False),
                    types.SimpleNamespace(ffmpeg="ffmpeg", encoder="h264_nvenc"),
                )
                with mock.patch("bot.worker.compress_video_for_telegram", return_value=out) as m_comp:
                    got = worker_obj._compress(src, 15.0)
                self.assertEqual(got, out)
                m_comp.assert_called_once()

                big_src = root / "big.mp4"
                big_src.write_bytes(b"0" * (tg_export.MAX_TG_UPLOAD_BYTES + 100))
                mock_sys = types.SimpleNamespace(ffmpeg="ffmpeg", encoder="h264_qsv")
                with (
                    mock.patch("studio.server.tg_export.check_system", return_value=mock_sys),
                    mock.patch("studio.server.tg_export.compress_video_for_telegram", return_value=out) as m_tg,
                ):
                    up_path, is_temp = tg_export._prepare_upload_file(big_src, 25.0, root / "work")
                self.assertTrue(is_temp)
                self.assertEqual(up_path, out)
                m_tg.assert_called_once()
            finally:
                paths.TEMP_DIR = old_temp


class TestPr3RenderLock(unittest.TestCase):
    def test_cross_process_lock_blocks_and_cancels_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lock_dir = Path(td)
            ready_flag = lock_dir / "child.ready"
            release_flag = lock_dir / "child.release"
            script = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, r'" + str(Path(__file__).resolve().parent.parent) + "')\n"
                "from core.runtime import render_lock\n"
                "d = Path(sys.argv[1])\n"
                "with render_lock(d):\n"
                "    (d / 'child.ready').write_text('1', encoding='utf-8')\n"
                "    while not (d / 'child.release').exists():\n"
                "        time.sleep(0.05)\n"
            )
            proc = subprocess.Popen([sys.executable, "-c", script, str(lock_dir)])
            try:
                deadline = time.monotonic() + 10.0
                while not ready_flag.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready_flag.exists(), "Дочерний процесс не захватил render_lock вовремя")

                waited_events: list[str] = []
                ev = threading.Event()
                t = threading.Timer(0.25, ev.set)
                t.start()
                t0 = time.monotonic()
                try:
                    with self.assertRaises(processor.CancelledError):
                        with runtime.render_lock(
                            lock_dir,
                            cancel_event=ev,
                            poll_interval=0.05,
                            on_wait=lambda: waited_events.append("wait"),
                        ):
                            pass
                finally:
                    t.cancel()
                self.assertEqual(len(waited_events), 1)
                self.assertLess(time.monotonic() - t0, 3.0)

                release_flag.write_text("1", encoding="utf-8")
                proc.wait(timeout=10.0)

                with runtime.render_lock(lock_dir, timeout=2.0) as locked_file:
                    self.assertTrue(locked_file.exists())
            finally:
                release_flag.write_text("1", encoding="utf-8")
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5.0)

    def test_separate_lock_dirs_do_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            with runtime.render_lock(td1, timeout=1.0):
                with runtime.render_lock(td2, timeout=1.0) as second:
                    self.assertTrue(second.exists())


class TestPr3RetentionHwEncoder(unittest.TestCase):
    def test_render_retention_video_uses_hw_encoder_and_falls_back_to_libx264(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_path = root / "ret.mp4"
            cmds: list[list[str]] = []
            logs: list[str] = []

            class FakeStdin:
                def __init__(self, fail_write: bool) -> None:
                    self._fail_write = fail_write
                    self.closed = False

                def write(self, data: bytes) -> int:
                    if self._fail_write:
                        raise BrokenPipeError("hw pipe died")
                    return len(data)

                def close(self) -> None:
                    self.closed = True

            def fake_popen(cmd, **_kwargs):
                cmds.append(list(cmd))
                staged = Path(cmd[-1])
                is_hw = "h264_amf" in cmd

                class FakeProc:
                    def __init__(self) -> None:
                        self.pid = 99999
                        self.stdin = FakeStdin(fail_write=is_hw)
                        self.stderr = io.BytesIO(b"amf unsupported\n" if is_hw else b"")
                        self._rc = 1 if is_hw else 0

                    def poll(self):
                        return self._rc

                    def wait(self, timeout=None):
                        if not is_hw:
                            staged.write_bytes(b"mp4" * 1000)
                        return self._rc

                    def kill(self):
                        pass

                return FakeProc()

            fake_sim = mock.MagicMock()
            fake_frame = mock.MagicMock()
            fake_frame.tobytes.return_value = b"\x00" * 12
            fake_sim.step.return_value = fake_frame

            with (
                mock.patch("core.retention_bg.create_simulation", return_value=fake_sim),
                mock.patch("core.retention_bg.subprocess.Popen", side_effect=fake_popen),
                mock.patch("core.retention_bg.runtime.kill_process_tree"),
            ):
                preset_id = next(iter(retention_bg.RETENTION_PRESET_IDS))
                res = retention_bg.render_retention_video(
                    preset_id,
                    duration=1.0,
                    out_path=out_path,
                    ffmpeg="ffmpeg",
                    width=64,
                    height=64,
                    fps=15,
                    encoder="h264_amf",
                    log=logs.append,
                )

            self.assertEqual(res, out_path)
            self.assertTrue(out_path.is_file())
            self.assertEqual(len(cmds), 2)
            self.assertIn("h264_amf", cmds[0])
            self.assertIn("-quality", cmds[0])
            self.assertIn("libx264", cmds[1])
            self.assertTrue(any("переключаюсь на libx264" in m for m in logs))

    def test_ensure_retention_clip_passes_encoder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "cached.mp4"
            with mock.patch("core.retention_bg.render_retention_video", return_value=target) as m_render:
                retention_bg.ensure_retention_clip(
                    next(iter(retention_bg.RETENTION_PRESET_IDS)),
                    min_duration=10.0,
                    ffmpeg="ffmpeg",
                    encoder="h264_nvenc",
                    cache_dir=Path(td),
                )
            m_render.assert_called_once()
            self.assertEqual(m_render.call_args.kwargs.get("encoder"), "h264_nvenc")
