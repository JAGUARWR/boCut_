"""Регрессионные тесты синхронизации с v1.2.8 и фиксов новых багов."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.server.config_bridge import (  # noqa: E402
    build_job_config,
    default_studio_config,
    merge_studio_config,
)
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestConfigBridgeV128Fixes(unittest.TestCase):
    def test_default_studio_config_contains_mode_local(self) -> None:
        cfg = default_studio_config()
        self.assertEqual(cfg.get("source_mode"), "video")
        self.assertEqual(cfg.get("mode"), "local")

        merged = merge_studio_config({"mode": "ai"}, None)
        self.assertEqual(merged.get("mode"), "ai")

        merged_default = merge_studio_config({}, None)
        self.assertEqual(merged_default.get("mode"), "local")

    def test_sub_model_prefers_config_over_env(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out_dir = Path(tmp) / "out"
            sysinfo = types.SimpleNamespace(
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                encoder="libx264",
                hardware=None,
            )
            with mock.patch.dict(os.environ, {"WHISPER_MODEL": "tiny"}, clear=False):
                job = build_job_config(
                    src="https://example.com/v",
                    studio_cfg={"sub_model": "medium"},
                    sysinfo=sysinfo,
                    out_dir=out_dir,
                )
        self.assertEqual(job.sub_model, "medium")


class TestReapPhantomSlotKillsProcesses(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = StudioDB(Path(self.tmp.name) / "studio.db")
        self.manager = JobManager(self.db)

    def tearDown(self) -> None:
        try:
            self.manager.stop_all_active_processes()
        except Exception:
            pass
        self.tmp.cleanup()

    def _project(self, title: str, status: str = "queued") -> dict:
        proj = self.db.create_project(title, title, "video", {})
        return self.db.update_project(proj["id"], status=status) or proj

    def test_reap_kills_stale_procs_before_starting_replacement_worker(self) -> None:
        stale_proj = self._project("зависший", status="running")
        next_proj = self._project("следующий", status="queued")

        stale_key = (stale_proj["id"], 1)
        next_key = (next_proj["id"], 1)
        stale_ev = threading.Event()
        next_ev = threading.Event()
        stale_renderer = mock.Mock()
        stale_proc = mock.Mock()

        call_order: list[str] = []

        def fake_kill_proc(p) -> None:
            if p is stale_proc:
                call_order.append("kill_proc")

        def fake_renderer_cancel() -> None:
            call_order.append("cancel_renderer")

        stale_renderer.cancel.side_effect = fake_renderer_cancel

        def fake_start_worker() -> mock.Mock:
            call_order.append("start_worker")
            w = mock.Mock()
            w.is_alive.return_value = True
            return w

        with (
            mock.patch("studio.server.jobs.runtime.kill_process_tree", side_effect=fake_kill_proc),
            mock.patch.object(self.manager, "_start_worker_thread", side_effect=fake_start_worker),
        ):
            with self.manager._cond:
                self.manager._active_project_id = stale_proj["id"]
                self.manager._active_token = stale_key
                self.manager._run_tokens[stale_proj["id"]] = 2  # старый токен инвалидирован
                self.manager._interrupt_requested.add(stale_key)
                self.manager._cancel_events[stale_key] = stale_ev
                self.manager._renderers[stale_key] = stale_renderer
                self.manager._active_procs[stale_key] = {stale_proc}

                self.manager._run_tokens[next_proj["id"]] = 1
                self.manager._cancel_events[next_key] = next_ev
                self.manager._pending_queue = [next_key]

                reaped = self.manager._reap_phantom_slot_locked()

        self.assertTrue(reaped)
        self.assertTrue(stale_ev.is_set())
        self.assertFalse(next_ev.is_set(), "новый проект в очереди не должен отменяться")
        self.assertIn("start_worker", call_order)
        self.assertIn("kill_proc", call_order)
        self.assertIn("cancel_renderer", call_order)
        start_idx = call_order.index("start_worker")
        self.assertLess(call_order.index("kill_proc"), start_idx)
        self.assertLess(call_order.index("cancel_renderer"), start_idx)

    def test_reap_dead_worker_kills_procs_before_restart(self) -> None:
        proj = self._project("упавший", status="running")
        key = (proj["id"], 1)
        proc = mock.Mock()
        dead_worker = mock.Mock()
        dead_worker.is_alive.return_value = False
        call_order: list[str] = []

        def fake_kill_proc(p) -> None:
            if p is proc:
                call_order.append("kill_proc")

        def fake_start_worker() -> mock.Mock:
            call_order.append("start_worker")
            w = mock.Mock()
            w.is_alive.return_value = True
            return w

        with (
            mock.patch("studio.server.jobs.runtime.kill_process_tree", side_effect=fake_kill_proc),
            mock.patch.object(self.manager, "_start_worker_thread", side_effect=fake_start_worker),
        ):
            with self.manager._cond:
                self.manager._worker = dead_worker
                self.manager._active_project_id = proj["id"]
                self.manager._active_token = key
                self.manager._run_tokens[proj["id"]] = 1
                self.manager._active_procs[key] = {proc}

                reaped = self.manager._reap_phantom_slot_locked()

        self.assertTrue(reaped)
        self.assertEqual(call_order, ["kill_proc", "start_worker"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
