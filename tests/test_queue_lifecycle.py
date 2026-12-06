import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestQueueLifecycle(unittest.TestCase):
    def _make_proj(self, db: StudioDB, title: str, tmp: Path) -> dict:
        vid = tmp / f"{title}.mp4"
        vid.write_bytes(b"0" * 1024)
        out = tmp / f"out_{title}"
        out.mkdir(parents=True, exist_ok=True)
        return db.create_project(
            title=title,
            source_url_or_path=str(vid),
            source_mode="video",
            config={"mode": "duration"},
            output_dir=str(out),
        )

    def test_immediate_start_error_recovery_cancel_run_now_and_restart(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)

            # 1) Immediate start when idle (does not stay stuck in queued)
            started_evts = {}
            release_evts = {}

            def fake_run_project(pid, tok):
                db.update_project(pid, status="running", stage="В работе", queue_order=0)
                started_evts.setdefault(pid, threading.Event()).set()
                release_evts.setdefault(pid, threading.Event()).wait(timeout=3.0)
                if pid == p1["id"]:
                    raise RuntimeError("boom in task 1")
                db.update_project(pid, status="ready", stage="Готово", progress=1.0, queue_order=0)

            p1 = self._make_proj(db, "p1", tmp)
            p2 = self._make_proj(db, "p2", tmp)
            p3 = self._make_proj(db, "p3", tmp)
            for p in (p1, p2, p3):
                started_evts[p["id"]] = threading.Event()
                release_evts[p["id"]] = threading.Event()

            with mock.patch.object(mgr, "_run_project", side_effect=fake_run_project):
                mgr.enqueue_project(p1["id"])
                self.assertTrue(started_evts[p1["id"]].wait(timeout=1.5))
                cur_p1 = db.get_project(p1["id"])
                self.assertEqual(cur_p1["status"], "running")

                # 2) Task 1 crashes -> worker survives, slot released, Task 2 starts
                mgr.enqueue_project(p2["id"])
                snap = mgr.get_queue_snapshot()
                self.assertIsNotNone(snap["blocking_job"])
                self.assertEqual(snap["blocking_job"]["id"], p1["id"])

                release_evts[p1["id"]].set()
                self.assertTrue(started_evts[p2["id"]].wait(timeout=2.0))
                self.assertEqual(db.get_project(p1["id"])["status"], "error")
                self.assertEqual(db.get_project(p2["id"])["status"], "running")

                # 3) Enqueue p3, then run_now(p3) interrupts p2 and starts p3 immediately
                mgr.enqueue_project(p3["id"])
                res_now = mgr.run_now(p3["id"])
                self.assertIn(res_now["status"], ("running", "queued"))
                release_evts[p2["id"]].set()
                self.assertTrue(started_evts[p3["id"]].wait(timeout=2.0))
                release_evts[p3["id"]].set()
                time.sleep(0.15)
                self.assertEqual(db.get_project(p3["id"])["status"], "ready")

            # 4) clear_queued_jobs resets DB queued rows even if worker died
            p4 = self._make_proj(db, "p4", tmp)
            db.update_project(p4["id"], status="queued", queue_order=1)
            with mgr._cond:
                mgr._active_project_id = "rr:dead"
                mgr._worker = mock.Mock(is_alive=lambda: False)
            with mock.patch.object(mgr, "_start_worker_thread", return_value=mock.Mock(is_alive=lambda: True)):
                cleared = mgr.clear_queued_jobs()
            self.assertIn(p4["id"], cleared)
            self.assertEqual(db.get_project(p4["id"])["status"], "cancelled")
            self.assertEqual(db.get_project(p4["id"])["queue_order"], 0)
            self.assertIsNone(mgr._active_project_id)

            # 5) Restart recovery: leftover running/queued projects become interrupted
            p5 = self._make_proj(db, "p5", tmp)
            db.update_project(p5["id"], status="running", queue_order=0)
            mgr2 = JobManager(db)
            self.assertEqual(db.get_project(p5["id"])["status"], "interrupted")
            self.assertIsNone(mgr2.get_queue_snapshot()["blocking_job"])


if __name__ == "__main__":
    unittest.main()
