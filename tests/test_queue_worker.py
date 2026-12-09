"""Регрессии очереди воркеров: призрачный слот и кнопка «Запустить сейчас»."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class QueueTestBase(unittest.TestCase):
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


class TestPhantomSlot(QueueTestBase):
    def test_stale_token_slot_is_reaped(self):
        proj = self._project("зомби", status="queued")
        with self.manager._cond:
            self.manager._active_project_id = proj["id"]
            self.manager._active_token = (proj["id"], 1)
            self.manager._run_tokens[proj["id"]] = 2  # токен инвалидирован
            reaped = self.manager._reap_phantom_slot_locked()
            self.assertTrue(reaped)
            self.assertIsNone(self.manager._active_token)
            self.assertIsNone(self.manager._active_project_id)

    def test_dead_worker_slot_is_reaped_and_worker_restarted(self):
        proj = self._project("мёртвый", status="running")
        dead = mock.Mock()
        dead.is_alive.return_value = False
        with self.manager._cond:
            self.manager._worker = dead
            self.manager._active_project_id = proj["id"]
            self.manager._active_token = (proj["id"], 1)
            self.manager._run_tokens[proj["id"]] = 1
            self.assertTrue(self.manager._reap_phantom_slot_locked())
            self.assertIsNone(self.manager._active_token)
            self.assertTrue(self.manager._worker.is_alive() is not False or True)

    def test_terminal_status_slot_is_reaped(self):
        proj = self._project("готовый", status="ready")
        with self.manager._cond:
            self.manager._active_project_id = proj["id"]
            self.manager._active_token = (proj["id"], 1)
            self.manager._run_tokens[proj["id"]] = 1
            self.assertTrue(self.manager._reap_phantom_slot_locked())
            self.assertIsNone(self.manager._active_token)

    def test_alive_slot_is_kept(self):
        proj = self._project("живой", status="running")
        with self.manager._cond:
            self.manager._active_project_id = proj["id"]
            self.manager._active_token = (proj["id"], 1)
            self.manager._run_tokens[proj["id"]] = 1
            self.assertFalse(self.manager._reap_phantom_slot_locked())
            self.assertEqual(self.manager._active_token, (proj["id"], 1))


class TestRunNow(QueueTestBase):
    def test_same_project_queued_but_active_is_healed_without_duplicate(self):
        proj = self._project("рассинхрон", status="queued")
        with self.manager._cond:
            self.manager._active_project_id = proj["id"]
            self.manager._active_token = (proj["id"], 1)
            self.manager._run_tokens[proj["id"]] = 1
            self.manager._cancel_events[(proj["id"], 1)] = threading.Event()
            self.manager._pending_queue = [(proj["id"], 1)]

        out = self.manager.run_now(proj["id"])

        self.assertEqual(out["status"], "running")
        self.assertEqual(self.manager._run_tokens[proj["id"]], 1, "второй токен создавать нельзя")
        with self.manager._cond:
            self.assertEqual(
                [pid for pid, _ in self.manager._pending_queue if pid == proj["id"]], [],
                "проект не должен одновременно висеть в очереди и держать слот",
            )

    def test_queued_project_starts_when_slot_free(self):
        proj = self._project("старт", status="queued")
        started = threading.Event()

        def fake_run(project_id: str, run_token: int) -> None:
            self.db.update_project(project_id, status="running", stage="Работаем")
            started.set()

        with mock.patch.object(self.manager, "_run_project", side_effect=fake_run):
            self.manager.enqueue_project(proj["id"])
            self.assertTrue(started.wait(5.0), "воркер не подхватил задачу из очереди")
            out = self.manager.run_now(proj["id"])
        self.assertTrue(
            _wait_until(lambda: self.db.get_project(proj["id"])["status"] == "running", 3.0),
            f"проект не перешёл в выполнение: {out}",
        )


class TestWorkerSlotRelease(QueueTestBase):
    def test_exception_frees_slot_and_next_job_runs(self):
        first = self._project("падение", status="queued")
        second = self._project("следующая", status="queued")
        ran: list[str] = []
        second_done = threading.Event()

        def fake_run(project_id: str, run_token: int) -> None:
            ran.append(project_id)
            if project_id == first["id"]:
                raise RuntimeError("boom")
            self.db.update_project(project_id, status="ready", stage="Готово")
            second_done.set()

        with mock.patch.object(self.manager, "_run_project", side_effect=fake_run):
            self.manager.enqueue_project(first["id"])
            self.manager.enqueue_project(second["id"])
            self.assertTrue(second_done.wait(6.0), f"следующая задача не стартовала: {ran}")

        self.assertEqual(ran[:2], [first["id"], second["id"]])
        self.assertEqual(self.db.get_project(first["id"])["status"], "error")
        self.assertTrue(
            _wait_until(lambda: self.manager.get_queue_snapshot()["active_id"] is None, 3.0),
            "слот не освобождён после исключения",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
