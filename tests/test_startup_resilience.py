from __future__ import annotations

import importlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import paths, runtime
from studio.server.db import StudioDB


class TestStartupResilience(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_startup_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_studio_imports_without_aiogram(self) -> None:
        saved_mods = {
            name: mod
            for name, mod in sys.modules.items()
            if name == "aiogram" or name.startswith("aiogram.")
        }
        try:
            sys.modules["aiogram"] = None  # type: ignore[assignment]
            import studio.server.tg_export as tg_export
            import studio.server.app as studio_app

            importlib.reload(tg_export)
            importlib.reload(studio_app)
            self.assertGreaterEqual(tg_export.target_video_kbps(30.0), 1000)
        finally:
            sys.modules.pop("aiogram", None)
            sys.modules.update(saved_mods)

    def test_aiogram_bot_imports_without_failfast_error(self) -> None:
        from aiogram import Bot

        self.assertIsNotNone(Bot)

    def test_sanitize_bom_quotes_and_db_nested_dirs_and_fallback(self) -> None:
        # 1. BOM + кавычки + пробелы в .bocut_data_dir и STORAGE_ROOT
        app_dir = self.tmp / "boCutStudio" / "app"
        data_dir = self.tmp / "boCutStudio" / "data"
        app_dir.mkdir(parents=True, exist_ok=True)
        marker = app_dir / ".bocut_data_dir"
        marker.write_bytes(b"\xef\xbb\xbf" + f'  "{data_dir}" \r\n'.encode("utf-8"))

        with mock.patch.object(runtime, "app_dir", return_value=app_dir), \
             mock.patch.dict(os.environ, {"BOCUT_DATA_DIR": "", "STORAGE_ROOT": f'\ufeff "{data_dir}" \r\n'}):
            resolved_user = runtime.user_data_dir()
            resolved_storage = runtime.default_storage_root()
            self.assertEqual(resolved_user, data_dir)
            self.assertEqual(resolved_storage, data_dir)

        # 2. Создание несуществующих промежуточных папок для БД
        nested_db = self.tmp / "deep" / "nested" / "empty_data" / "studio.db"
        db = StudioDB(nested_db)
        self.assertTrue(nested_db.is_file())
        self.assertEqual(db.list_projects(), [])

        # 3. Fallback при недоступном кастомном STORAGE_ROOT -> user_data_dir() / "studio.db"
        fallback_dir = self.tmp / "fallback_data"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        bad_root = self.tmp / "blocked_storage"
        # Подменяем _verify_dir_writable, чтобы первый вызов (bad_root) упал, а второй (fallback_dir) прошёл
        with mock.patch.object(paths, "STORAGE_ROOT", bad_root), \
             mock.patch.object(runtime, "user_data_dir", return_value=fallback_dir), \
             mock.patch("studio.server.db._verify_dir_writable", side_effect=[PermissionError("Нет прав"), None]):
            db_fb = StudioDB()
            self.assertEqual(db_fb.db_path, (fallback_dir / "studio.db").resolve())

        # 4. При полном отказе с явным db_path в ошибке содержится точный путь к БД
        dir_as_db = self.tmp / "existing_dir_as_db"
        dir_as_db.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(sqlite3.OperationalError) as ctx:
            StudioDB(dir_as_db)
        self.assertIn(str(dir_as_db.resolve()), str(ctx.exception))
