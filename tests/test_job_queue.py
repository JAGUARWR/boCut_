"""Юнит-тесты умной очереди проектов JobManager и эндпоинтов приоритета/очистки."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from core import paths
from core.processor import CancelledError
from studio.server.app import create_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


def _fake_sysinfo() -> SimpleNamespace:
    return SimpleNamespace(
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        nvenc=False,
        encoder="libx264",
    )


class TestSmartJobQueue(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_storage = os.environ.get("STORAGE_ROOT")
        self.orig_output = os.environ.get("OUTPUT_DIR")
        os.environ["STORAGE_ROOT"] = str(self.root / "storage")
        os.environ["OUTPUT_DIR"] = str(self.root / "output")
        paths.configure()
        self.db = StudioDB(self.root / "studio.db")
        self.dummy_video = self.root / "video.mp4"
        self.dummy_video.write_bytes(b"00" * 64)

    def tearDown(self) -> None:
        if self.orig_storage is None:
            os.environ.pop("STORAGE_ROOT", None)
        else:
            os.environ["STORAGE_ROOT"] = self.orig_storage
        if self.orig_output is None:
            os.environ.pop("OUTPUT_DIR", None)
        else:
            os.environ["OUTPUT_DIR"] = self.orig_output
        paths.configure()
        self.tmp.cleanup()

    def _create_proj(self, title: str, status: str | None = None, checkpoint: dict | None = None) -> dict:
        proj = self.db.create_project(
            title=title,
            source_url_or_path=str(self.dummy_video),
            source_mode="video",
            config={"ai_count": 2},
            output_dir=str(self.root / f"out_{title}"),
        )
        updates = {}
        if status:
            updates["status"] = status
        if checkpoint is not None:
            updates["checkpoint"] = checkpoint
        if updates:
            proj = self.db.update_project(proj["id"], **updates) or proj
        return proj

    def _wait_for_status(self, pid: str, expected: set[str], timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            p = self.db.get_project(pid)
            if p and p["status"] in expected:
                return p
            time.sleep(0.03)
        self.fail(f"Проект {pid} не перешёл в {expected} (текущий: {self.db.get_project(pid)})")

    def test_zombie_recovery_on_startup_unblocks_new_job(self) -> None:
        zombie_run = self._create_proj(
            "zombie_running",
            status="running",
            checkpoint={"downloaded": True, "media_path": str(self.dummy_video)},
        )
        zombie_dl = self._create_proj("zombie_dl", status="downloading")
        zombie_trans = self._create_proj("zombie_trans", status="transcribing")
        zombie_rend = self._create_proj("zombie_rend", status="rendering")
        ready_p = self._create_proj("already_ready", status="ready")
        err_p = self._create_proj("already_error", status="error")

        started_titles: list[str] = []

        def fake_run_job(job_cfg, **kwargs):
            started_titles.append(Path(job_cfg.out_dir).name)
            return []

        with (
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=fake_run_job),
        ):
            mgr = JobManager(self.db)
            # Старые активные задачи сразу стали interrupted с сохранением чекпоинтов
            z1 = self.db.get_project(zombie_run["id"])
            self.assertEqual(z1["status"], "interrupted")
            self.assertEqual(z1["checkpoint"].get("downloaded"), True)
            for zid in (zombie_dl["id"], zombie_trans["id"], zombie_rend["id"]):
                self.assertEqual(self.db.get_project(zid)["status"], "interrupted")
            self.assertEqual(self.db.get_project(ready_p["id"])["status"], "ready")
            self.assertEqual(self.db.get_project(err_p["id"])["status"], "error")

            # Новая задача стартует и завершается мгновенно, не упираясь в старые попытки
            fresh = self._create_proj("fresh_job")
            mgr.enqueue_project(fresh["id"])
            done = self._wait_for_status(fresh["id"], {"ready"})
            self.assertEqual(done["status"], "ready")
            self.assertIn("out_fresh_job", started_titles)

    def test_move_to_front_reorders_pending_jobs(self) -> None:
        gate = threading.Event()
        active_entered = threading.Event()
        exec_order: list[str] = []

        def fake_run_job(job_cfg, **kwargs):
            name = Path(job_cfg.out_dir).name
            exec_order.append(name)
            if name == "out_p_active":
                active_entered.set()
                gate.wait(timeout=5.0)
            return []

        with (
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=fake_run_job),
        ):
            mgr = JobManager(self.db)
            p0 = self._create_proj("p_active")
            mgr.enqueue_project(p0["id"])
            self.assertTrue(active_entered.wait(timeout=3.0))

            p1 = self._create_proj("p1")
            p2 = self._create_proj("p2")
            p3 = self._create_proj("p3")
            mgr.enqueue_project(p1["id"])
            mgr.enqueue_project(p2["id"])
            mgr.enqueue_project(p3["id"])

            snap = mgr.get_queue_snapshot()
            self.assertEqual(snap["queue_total"], 3)
            self.assertEqual([x["id"] for x in snap["queued_jobs"]], [p1["id"], p2["id"], p3["id"]])
            self.assertEqual(mgr.enrich_project(p3, snap)["queue_position"], 3)
            self.assertEqual(mgr.enrich_project(p0, snap)["queue_position"], 0)
            self.assertEqual(mgr.enrich_project(p3, snap)["blocking_job"]["id"], p0["id"])

            # Поднимаем задачу #3 на #1
            moved = mgr.move_to_front(p3["id"])
            self.assertEqual(moved["queue_position"], 1)
            snap2 = mgr.get_queue_snapshot()
            self.assertEqual([x["id"] for x in snap2["queued_jobs"]], [p3["id"], p1["id"], p2["id"]])

            # Отпускаем активную задачу — p3 должна пойти первой после p0
            gate.set()
            for pid in (p0["id"], p3["id"], p1["id"], p2["id"]):
                self._wait_for_status(pid, {"ready"})

        self.assertEqual(exec_order, ["out_p_active", "out_p3", "out_p1", "out_p2"])

    def test_run_now_interrupts_active_preserving_checkpoint_and_starts_target(self) -> None:
        slow_entered = threading.Event()
        fast_entered = threading.Event()

        def fake_run_job(job_cfg, cancel_event=None, on_checkpoint=None, **kwargs):
            name = Path(job_cfg.out_dir).name
            if name == "out_slow_active":
                if on_checkpoint:
                    on_checkpoint({"downloaded": True, "media_path": str(self.dummy_video)})
                slow_entered.set()
                while not cancel_event.is_set():
                    time.sleep(0.02)
                raise CancelledError("interrupted for higher priority")
            if name == "out_vip_fast":
                fast_entered.set()
            return []

        with (
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=fake_run_job),
        ):
            mgr = JobManager(self.db)
            slow = self._create_proj("slow_active")
            mgr.enqueue_project(slow["id"])
            self.assertTrue(slow_entered.wait(timeout=3.0))

            mid = self._create_proj("mid_wait")
            vip = self._create_proj("vip_fast")
            mgr.enqueue_project(mid["id"])
            mgr.enqueue_project(vip["id"])

            # Немедленный запуск vip
            mgr.run_now(vip["id"])

            self.assertTrue(fast_entered.wait(timeout=3.0))
            vip_done = self._wait_for_status(vip["id"], {"ready"})
            mid_done = self._wait_for_status(mid["id"], {"ready"})
            slow_after = self.db.get_project(slow["id"])

            self.assertEqual(vip_done["status"], "ready")
            self.assertEqual(mid_done["status"], "ready")
            self.assertEqual(slow_after["status"], "interrupted")
            self.assertEqual(slow_after["checkpoint"].get("downloaded"), True)

    def test_clear_queued_jobs_and_api_endpoints(self) -> None:
        gate = threading.Event()
        active_entered = threading.Event()

        def fake_run_job(job_cfg, **kwargs):
            if Path(job_cfg.out_dir).name == "out_api_active":
                active_entered.set()
                gate.wait(timeout=5.0)
            return []

        with (
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=fake_run_job),
        ):
            mgr = JobManager(self.db)
            ready_p = self._create_proj("api_ready", status="ready")
            inter_p = self._create_proj("api_interrupted", status="interrupted")

            app = create_app(db=self.db, job_manager=mgr)
            with TestClient(app, headers={"X-API-Token": app.state.api_token}) as client:
                active = self._create_proj("api_active")
                mgr.enqueue_project(active["id"])
                self.assertTrue(active_entered.wait(timeout=3.0))

                q1 = self._create_proj("api_q1")
                q2 = self._create_proj("api_q2")
                mgr.enqueue_project(q1["id"])
                mgr.enqueue_project(q2["id"])

                # Проверяем queue metadata в GET /api/jobs/{id}
                r_q2 = client.get(f"/api/jobs/{q2['id']}")
                self.assertEqual(r_q2.status_code, 200)
                body_q2 = r_q2.json()
                self.assertEqual(body_q2["queue_position"], 2)
                self.assertEqual(body_q2["queue_total"], 2)
                self.assertEqual(body_q2["blocking_job"]["id"], active["id"])

                # Поднимаем q2 вперёд через POST /api/jobs/{id}/prioritize (force_now=false)
                r_prio = client.post(f"/api/jobs/{q2['id']}/prioritize", json={"force_now": False})
                self.assertEqual(r_prio.status_code, 200)
                self.assertEqual(r_prio.json()["project"]["queue_position"], 1)

                # Очищаем очередь ожидающих через POST /api/jobs/clear-queue
                r_clr = client.post("/api/jobs/clear-queue")
                self.assertEqual(r_clr.status_code, 200)
                self.assertEqual(r_clr.json()["cleared"], 2)
                self.assertEqual(r_clr.json()["queue_total"], 0)

                self.assertEqual(self.db.get_project(q1["id"])["status"], "cancelled")
                self.assertEqual(self.db.get_project(q2["id"])["status"], "cancelled")
                # Готовые и прерванные не затронуты
                self.assertEqual(self.db.get_project(ready_p["id"])["status"], "ready")
                self.assertEqual(self.db.get_project(inter_p["id"])["status"], "interrupted")

                gate.set()
                self._wait_for_status(active["id"], {"ready"})

    def test_cancel_then_immediate_resume_same_project(self) -> None:
        from core import runtime

        attempts = {"count": 0}
        first_started = threading.Event()
        child_holder: dict[str, subprocess.Popen | None] = {"proc": None}

        def fake_run_job(
            job_cfg,
            cancel_event=None,
            register_process=None,
            unregister_process=None,
            **kwargs,
        ):
            attempts["count"] += 1
            if attempts["count"] == 1:
                proc = subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    **runtime.subprocess_hidden_kwargs(),
                )
                child_holder["proc"] = proc
                if register_process is not None:
                    register_process(proc)
                first_started.set()
                try:
                    proc.wait(timeout=30)
                finally:
                    if unregister_process is not None:
                        unregister_process(proc)
                # Имитируем небольшую задержку выхода старой задачи после отмены,
                # чтобы resume успел сработать ДО завершения finally старого запуска
                time.sleep(0.15)
                raise CancelledError("cancelled by user")
            # 2-й и последующие запуски успешно завершаются
            return []

        with (
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=fake_run_job),
        ):
            mgr = JobManager(self.db)
            proj = self._create_proj("stop_resume_same")
            mgr.enqueue_project(proj["id"])
            self.assertTrue(first_started.wait(timeout=3.0))

            t0 = time.monotonic()
            cancelled = mgr.cancel_project(proj["id"])
            self.assertTrue(cancelled)
            # Дочерний процесс должен быть убит принудительно меньше чем за 2 секунды
            proc = child_holder["proc"]
            self.assertIsNotNone(proc)
            assert proc is not None
            proc.wait(timeout=2.0)
            self.assertLess(time.monotonic() - t0, 2.0)

            # Сразу же вызываем resume на том же project_id (пока 1-й запуск ещё делает sleep(0.15))
            resumed = mgr.resume_project(proj["id"])
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["status"], "queued")

            # Задача не зависает в queued и гарантированно доходит до ready
            done = self._wait_for_status(proj["id"], {"ready"}, timeout=5.0)
            self.assertEqual(done["status"], "ready")
            self.assertEqual(attempts["count"], 2)

            # Проверяем также повтор через run_now (если задача была отменена и снова форсируется)
            self.db.update_project(proj["id"], status="cancelled", stage="Отменено")
            mgr.run_now(proj["id"])
            done2 = self._wait_for_status(proj["id"], {"ready"}, timeout=5.0)
            self.assertEqual(done2["status"], "ready")
            self.assertEqual(attempts["count"], 3)

    def test_error_writes_last_error_log_and_sanitized_report(self) -> None:
        from core import downloader as _dl
        from core import runtime

        logs_tmp = self.root / "logs_diag"
        logs_tmp.mkdir(parents=True, exist_ok=True)
        with (
            patch.object(runtime, "logs_dir", return_value=logs_tmp),
            patch("studio.server.jobs.check_system", return_value=_fake_sysinfo()),
            patch("studio.server.jobs.run_job", side_effect=RuntimeError("boom proxy http://secret_u:secret_p@1.2.3.4:8080")),
            patch.object(_dl, "_system_proxy", return_value="http://user1:pass1@127.0.0.1:10808"),
        ):
            mgr = JobManager(self.db)
            proj = self._create_proj("err_diag")
            mgr.enqueue_project(proj["id"])
            failed = self._wait_for_status(proj["id"], {"error"})
            self.assertEqual(failed["status"], "error")

            last_err = logs_tmp / "last_error.log"
            self.assertTrue(last_err.is_file())
            raw_err = last_err.read_text(encoding="utf-8")
            self.assertIn("RuntimeError: boom", raw_err)
            self.assertNotIn("secret_p", raw_err)

            app = create_app(db=self.db, job_manager=mgr)
            with TestClient(app, headers={"X-API-Token": app.state.api_token}) as client:
                rep = client.get(f"/api/projects/{proj['id']}/error-report")
                self.assertEqual(rep.status_code, 200)
                data = rep.json()
                self.assertEqual(data["app_version"], runtime.APP_VERSION)
                self.assertIn("127.0.0.1:10808", data["proxy_status"])
                self.assertNotIn("pass1", data["report_text"])
                self.assertNotIn("secret_p", data["report_text"])
                self.assertIn("Traceback (last_error.log)", data["report_text"])


if __name__ == "__main__":
    unittest.main()
