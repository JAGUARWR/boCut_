"""Захват текущих онлайн-эфиров Twitch/YouTube в MP4 и постановка нарезки в очередь.

Модуль работает поверх существующего JobManager: записывает прямой поток в
временный MPEG-TS (потокобезопасен при обрыве), ремуксит его в MP4 и создаёт
обычный проект по локальному файлу, не меняя пайплайн нарезки.
"""
from __future__ import annotations

import logging
import math
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from core import downloader, paths, runtime
from studio.server.config_bridge import default_studio_config
from studio.server.db import StudioDB
from studio.server.jobs import JobManager, sanitize_diagnostic_text

log = logging.getLogger("studio.live_capture")

ACTIVE_STATUSES = ("starting", "recording", "finalizing")
TERMINAL_STATUSES = ("queued", "done", "cancelled", "error")
MIN_REMUX_SECONDS = 10.0
# Алиасы для тестов/настройки минимальной длины записи перед досрочной нарезкой.
MIN_RECORD_SECONDS = MIN_REMUX_SECONDS
MIN_CAPTURE_SECONDS = MIN_REMUX_SECONDS
DIRECT_URL_TIMEOUT_SEC = 30.0
REMUX_TIMEOUT_SEC = 180.0


class LiveCaptureError(RuntimeError):
    """Ошибка запуска/управления захватом (HTTP 400 по умолчанию)."""

    status_code = 400


class LiveCaptureConflict(LiveCaptureError):
    status_code = 409


class LiveCaptureLimitError(LiveCaptureError):
    status_code = 409


class LiveCaptureNotFound(LiveCaptureError):
    status_code = 404


def _decode_output(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return downloader.decode_subprocess_bytes(raw)
    return str(raw)


def _safe_filename_part(text: str, fallback: str = "live") -> str:
    try:
        return paths.sanitize_windows_name(text, max_len=55, fallback=fallback)
    except Exception:
        cleaned = "".join(ch for ch in str(text or "") if ch not in '\\/:*?"<>|\r\n\t').strip()
        return cleaned[:55] or fallback


class LiveCaptureManager:
    """Управляет активными захватами эфиров и их финализацией."""

    def __init__(
        self,
        db: StudioDB,
        jobs: JobManager | None,
        *,
        temp_dir: Path | str | None = None,
        max_concurrent: int = 2,
        ffmpeg: str | None = None,
        ytdlp: str | None = None,
        ytdlp_runner: Callable[[list[str]], Any] | None = None,
        direct_url_resolver: Callable[[str], str] | None = None,
        process_factory: Callable[[list[str]], Any] | None = None,
        remux_runner: Callable[[list[str]], Any] | None = None,
        check_space: Callable[[], list[str]] | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        poll_interval: float = 0.15,
        min_record_sec: float | None = None,
        stop_grace_sec: float = 6.0,
    ) -> None:
        self.db = db
        self.jobs = jobs
        self._temp_dir = Path(temp_dir) if temp_dir is not None else None
        self.max_concurrent = max(1, int(max_concurrent or 2))
        self._ffmpeg = (ffmpeg or "").strip() or None
        self._ytdlp = (ytdlp or "").strip() or None
        self._ytdlp_runner = ytdlp_runner
        self._direct_url_resolver = direct_url_resolver
        self._process_factory = process_factory
        self._remux_runner = remux_runner
        self._check_space = check_space
        self._clock = clock
        self._sleep = sleep_fn
        self._poll_interval = max(0.01, float(poll_interval or 0.15))
        self._min_record_sec = min_record_sec
        self._stop_grace_sec = max(0.0, float(stop_grace_sec or 6.0))
        self._lock = threading.RLock()
        self._captures: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []

    # ------------------------------------------------------------------ helpers
    def _captures_dir(self) -> Path:
        return self._temp_dir if self._temp_dir is not None else (paths.TEMP_DIR / "live_captures")

    def _now_mono(self) -> float:
        return float(self._clock() if self._clock is not None else time.monotonic())

    def _sleep_for(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        else:
            time.sleep(seconds)

    def _effective_min_record_sec(self) -> float:
        if self._min_record_sec is not None:
            return max(0.0, float(self._min_record_sec))
        return max(
            0.0,
            min(
                float(MIN_REMUX_SECONDS),
                float(MIN_RECORD_SECONDS),
                float(MIN_CAPTURE_SECONDS),
            ),
        )

    def _resolve_ffmpeg(self) -> str:
        if self._ffmpeg:
            return self._ffmpeg
        found = runtime.find_ffmpeg() or shutil.which("ffmpeg")
        if not found:
            raise RuntimeError("FFmpeg не найден для захвата эфира")
        return str(found)

    def _ytdlp_prefix(self) -> list[str]:
        if self._ytdlp:
            return [self._ytdlp]
        exe = runtime.find_ytdlp()
        if exe:
            return [str(exe)]
        if runtime.is_frozen():
            raise RuntimeError("yt-dlp.exe не найден для захвата эфира")
        return [sys.executable, "-m", "yt_dlp"]

    def _build_direct_url_cmd(self, live_url: str) -> list[str]:
        args = [
            *self._ytdlp_prefix(),
            "-g",
            "--no-playlist",
            "-f", "best[height<=1080]/best",
            "--no-warnings",
            "--force-ipv4",
            "--socket-timeout", "15",
        ]
        try:
            opts = downloader.build_ytdlp_opts()
        except Exception:
            opts = {}
        proxy = opts.get("proxy")
        if proxy:
            args += ["--proxy", str(proxy)]
        cookiefile = opts.get("cookiefile")
        cookies_browser = opts.get("cookiesfrombrowser")
        if cookiefile:
            args += ["--cookies", str(cookiefile)]
        elif cookies_browser:
            browser = cookies_browser[0] if isinstance(cookies_browser, (tuple, list)) else cookies_browser
            if browser:
                args += ["--cookies-from-browser", str(browser)]
        args.append(str(live_url))
        return args

    @staticmethod
    def _run_helper(cmd: list[str], timeout: float, cancel_event: threading.Event):
        """Считывает обе трубы yt-dlp/remux и завершает дерево при отмене."""
        deadline = time.monotonic() + timeout
        if cancel_event.is_set():
            raise InterruptedError("Захват отменён")
        with subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(),
        ) as proc:
            try:
                while not cancel_event.is_set():
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Время ожидания превышено ({timeout:g} с)")
                    try:
                        out, err = proc.communicate(timeout=0.25)
                    except subprocess.TimeoutExpired:
                        continue
                    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
                raise InterruptedError("Захват отменён")
            finally:
                if proc.poll() is None:
                    runtime.kill_process_tree(proc)

    def _resolve_direct_url(self, live_url: str, cancel_event: threading.Event) -> str:
        if self._direct_url_resolver is not None:
            direct = str(self._direct_url_resolver(live_url) or "").strip()
            if not direct.startswith(("http://", "https://")):
                raise RuntimeError("Резолвер не вернул прямую ссылку на поток")
            return direct
        cmd = self._build_direct_url_cmd(live_url)
        if self._ytdlp_runner is not None:
            proc = self._ytdlp_runner(cmd)
        else:
            proc = self._run_helper(cmd, DIRECT_URL_TIMEOUT_SEC, cancel_event)
        rc = int(getattr(proc, "returncode", 0) or 0)
        out = _decode_output(getattr(proc, "stdout", ""))
        err = _decode_output(getattr(proc, "stderr", ""))
        if rc != 0:
            detail = " ".join((err or out or f"код {rc}").split())[:300]
            raise RuntimeError(f"yt-dlp не получил ссылку на поток: {detail}")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("http://", "https://"))]
        if not lines:
            raise RuntimeError("yt-dlp не вернул прямую ссылку на поток (эфир недоступен?)")
        return lines[0]

    def _build_ffmpeg_cmd(self, direct_url: str, ts_path: Path, duration_sec: float) -> list[str]:
        ffmpeg = self._resolve_ffmpeg()
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"]
        try:
            proxy = downloader._ffmpeg_http_proxy(downloader._system_proxy())
        except Exception:
            proxy = None
        if proxy:
            cmd += ["-http_proxy", str(proxy)]
        cmd += [
            "-i", direct_url,
            "-t", str(max(1, int(math.ceil(duration_sec)))),
            "-c", "copy",
            "-f", "mpegts",
            str(ts_path),
        ]
        return cmd

    def _spawn_ffmpeg(self, cmd: list[str]):
        if self._process_factory is not None:
            return self._process_factory(cmd)
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(),
        )

    def _remux(self, ts_path: Path, mp4_path: Path, cancel_event: threading.Event) -> None:
        ffmpeg = self._resolve_ffmpeg()
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(ts_path),
            "-c", "copy",
            "-movflags", "+faststart",
            str(mp4_path),
        ]
        if self._remux_runner is not None:
            proc = self._remux_runner(cmd)
        else:
            proc = self._run_helper(cmd, REMUX_TIMEOUT_SEC, cancel_event)
        rc = int(getattr(proc, "returncode", 0) or 0) if proc is not None else 0
        if rc != 0:
            detail = " ".join(
                (_decode_output(getattr(proc, "stderr", "")) or _decode_output(getattr(proc, "stdout", ""))).split()
            )[:260]
            raise RuntimeError(detail or f"FFmpeg remux завершился с кодом {rc}")
        if not mp4_path.is_file() or mp4_path.stat().st_size <= 0:
            raise RuntimeError("FFmpeg remux не создал MP4-файл")

    def _stop_process(self, proc: Any, *, graceful: bool) -> None:
        if proc is None:
            return

        def _poll_alive() -> bool:
            try:
                return proc.poll() is None
            except Exception:
                return False

        if not _poll_alive():
            return
        if graceful:
            stdin = getattr(proc, "stdin", None)
            if stdin is not None:
                try:
                    stdin.write(b"q")
                    flush = getattr(stdin, "flush", None)
                    if callable(flush):
                        flush()
                except Exception:
                    pass
                try:
                    stdin.close()
                except Exception:
                    pass
            steps = max(1, int(self._stop_grace_sec / 0.05))
            for _ in range(min(steps, 120)):
                if not _poll_alive():
                    return
                self._sleep_for(0.05)
        if _poll_alive():
            try:
                proc.terminate()
            except Exception:
                pass
            for _ in range(40):
                if not _poll_alive():
                    return
                self._sleep_for(0.05)
        if _poll_alive():
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=2.0)
        except TypeError:
            try:
                proc.wait()
            except Exception:
                pass
        except Exception:
            pass

    def _refresh_progress(self, rec: dict[str, Any]) -> float:
        with self._lock:
            started = rec.get("started_mono")
            elapsed = float(rec.get("elapsed_sec") or 0.0)
            if started is not None and rec.get("status") in ("starting", "recording", "finalizing"):
                elapsed = max(elapsed, 0.0, self._now_mono() - float(started))
            rec["elapsed_sec"] = elapsed
            ts_path = Path(str(rec.get("ts_path") or ""))
            try:
                if ts_path.is_file():
                    rec["bytes_written"] = int(ts_path.stat().st_size)
            except OSError:
                pass
            return elapsed

    def _public(self, rec: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if rec.get("status") in ACTIVE_STATUSES:
                self._refresh_progress(rec)
            status = str(rec.get("status") or "starting")
            elapsed = float(rec.get("elapsed_sec") or 0.0)
            target = float(rec.get("target_sec") or 0.0)
            active = status in ACTIVE_STATUSES
            return {
                "capture_id": str(rec.get("capture_id") or ""),
                "streamer_id": str(rec.get("streamer_id") or ""),
                "streamer_name": str(rec.get("streamer_name") or ""),
                "live_title": str(rec.get("live_title") or ""),
                "live_url": str(rec.get("live_url") or ""),
                "live_stream_id": str(rec.get("live_stream_id") or ""),
                "live_started_at": str(rec.get("live_started_at") or ""),
                "preset_id": str(rec.get("preset_id") or ""),
                "status": status,
                "elapsed_sec": round(elapsed, 1),
                "target_sec": round(target, 1),
                "duration_sec": round(target, 1),
                "progress": max(0.0, min(1.0, elapsed / target)) if target > 0 else 0.0,
                "bytes_written": int(rec.get("bytes_written") or 0),
                "project_id": str(rec.get("project_id") or ""),
                "project_title": str(rec.get("project_title") or ""),
                "error": str(rec.get("error") or ""),
                "created_at": rec.get("created_at"),
                "started_at": rec.get("started_at"),
                "finished_at": rec.get("finished_at"),
                "active": active,
                "can_stop": active,
                "can_cancel": active and not rec.get("committing", False),
            }

    def _get_raw(self, capture_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._captures.get(str(capture_id or ""))

    def _set_status(self, rec: dict[str, Any], status: str) -> None:
        with self._lock:
            rec["status"] = status

    def _mark_finished(self, rec: dict[str, Any], status: str, *, error: str = "") -> None:
        with self._lock:
            rec["status"] = status
            rec["error"] = str(error or "")[:500]
            rec["finished_at"] = time.time()
            rec["finished_mono"] = self._now_mono()
            rec["stop_requested"] = False
            try:
                self._refresh_progress(rec)
            except Exception:
                pass

    def _unlink_quiet(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _finish_error(self, rec: dict[str, Any], message: str, *, keep_mp4: bool = False) -> None:
        ts_path = Path(str(rec.get("ts_path") or ""))
        mp4_path = Path(str(rec.get("mp4_path") or ""))
        self._unlink_quiet(ts_path)
        if not keep_mp4:
            self._unlink_quiet(mp4_path)
        message = sanitize_diagnostic_text(message)
        self._mark_finished(rec, "error", error=message)
        log.warning("Захват %s завершился ошибкой: %s", rec.get("capture_id"), message)

    def _finish_cancelled(self, rec: dict[str, Any]) -> None:
        ts_path = Path(str(rec.get("ts_path") or ""))
        mp4_path = Path(str(rec.get("mp4_path") or ""))
        self._unlink_quiet(ts_path)
        self._unlink_quiet(mp4_path)
        self._mark_finished(rec, "cancelled", error="")
        log.info("Захват %s отменён", rec.get("capture_id"))

    def _make_project(self, rec: dict[str, Any], mp4_path: Path) -> dict[str, Any]:
        cfg = dict(default_studio_config())
        preset = rec.get("config")
        if isinstance(preset, dict):
            cfg.update(dict(preset))
        cfg["source_mode"] = "video"
        streamer_name = str(rec.get("streamer_name") or "Стрим").strip() or "Стрим"
        live_title = str(rec.get("live_title") or "").strip()
        if live_title:
            raw_title = f"[LIVE] {streamer_name} — {live_title}"
        else:
            raw_title = f"[LIVE] {streamer_name} — {datetime.now().strftime('%d.%m %H:%M')}"
        desired = paths.sanitize_windows_name(raw_title, max_len=65, fallback="LIVE нарезка")
        existing_titles = [str(p.get("title") or "") for p in self.db.list_projects()]
        unique_title = paths.unique_project_name(desired, existing_titles, max_len=65)
        proj_dir = paths.allocate_project_dir(unique_title)
        project = self.db.create_project(
            title=unique_title[:120],
            source_url_or_path=str(mp4_path),
            source_mode="video",
            config=cfg,
            output_dir=str(proj_dir),
        )
        if self.jobs is not None and hasattr(self.jobs, "enqueue_project"):
            self.jobs.enqueue_project(project["id"])
        return project

    def _finalize(self, rec: dict[str, Any], *, early_stop: bool) -> None:
        with self._lock:
            rec["status"] = "finalizing"
        elapsed = self._refresh_progress(rec)
        ts_path = Path(str(rec.get("ts_path") or ""))
        mp4_path = Path(str(rec.get("mp4_path") or ""))
        if rec["cancel_event"].is_set():
            self._finish_cancelled(rec)
            return
        try:
            ts_size = ts_path.stat().st_size if ts_path.is_file() else 0
        except OSError:
            ts_size = 0
        if ts_size <= 0:
            self._finish_error(rec, "Запись эфира не создана: FFmpeg не записал данные")
            return
        min_sec = self._effective_min_record_sec()
        if early_stop and elapsed + 0.05 < min_sec:
            self._finish_error(
                rec,
                f"Записано слишком мало для нарезки: {elapsed:.1f} с (нужно не менее {min_sec:.0f} с)",
            )
            return
        try:
            self._remux(ts_path, mp4_path, rec["cancel_event"])
        except Exception as exc:
            if rec["cancel_event"].is_set():
                self._finish_cancelled(rec)
                return
            self._finish_error(rec, f"Не удалось преобразовать .ts в .mp4: {exc}")
            return
        with self._lock:
            if rec["cancel_event"].is_set():
                self._finish_cancelled(rec)
                return
            # После передачи файла в проект отмена больше не может удалять его исходник.
            rec["committing"] = True
        try:
            project = self._make_project(rec, mp4_path)
        except Exception as exc:
            self._finish_error(rec, f"Не удалось поставить нарезку в очередь: {exc}", keep_mp4=True)
            return
        self._unlink_quiet(ts_path)
        with self._lock:
            rec["project_id"] = str(project.get("id") or "")
            rec["project_title"] = str(project.get("title") or "")
            try:
                rec["bytes_written"] = int(mp4_path.stat().st_size)
            except OSError:
                pass
            self._mark_finished(rec, "queued", error="")
        log.info(
            "Захват %s готов: проект %s (%s)",
            rec.get("capture_id"), rec.get("project_id"), rec.get("project_title"),
        )

    def _run_capture(self, capture_id: str) -> None:
        rec = self._get_raw(capture_id)
        if rec is None:
            return
        ts_path = Path(str(rec.get("ts_path") or ""))
        proc = None
        try:
            if rec["cancel_event"].is_set():
                self._finish_cancelled(rec)
                return
            self._set_status(rec, "starting")
            direct_url = self._resolve_direct_url(str(rec.get("live_url") or ""), rec["cancel_event"])
            if rec["cancel_event"].is_set():
                self._finish_cancelled(rec)
                return
            cmd = self._build_ffmpeg_cmd(direct_url, ts_path, float(rec.get("target_sec") or 60.0))
            proc = self._spawn_ffmpeg(cmd)
            with self._lock:
                rec["proc"] = proc
                rec["started_mono"] = self._now_mono()
                rec["started_at"] = time.time()
                rec["status"] = "recording"
            while True:
                with self._lock:
                    cancelled = rec["cancel_event"].is_set()
                    stop_req = bool(rec.get("stop_requested"))
                self._refresh_progress(rec)
                if cancelled:
                    self._stop_process(proc, graceful=False)
                    self._finish_cancelled(rec)
                    return
                rc = proc.poll()
                if rc is not None:
                    if stop_req:
                        self._finalize(rec, early_stop=True)
                    else:
                        self._finalize(rec, early_stop=False)
                    return
                elapsed = self._refresh_progress(rec)
                if stop_req:
                    self._stop_process(proc, graceful=True)
                    self._finalize(rec, early_stop=True)
                    return
                if elapsed >= float(rec.get("target_sec") or 0.0):
                    self._stop_process(proc, graceful=True)
                    self._finalize(rec, early_stop=False)
                    return
                self._sleep_for(self._poll_interval)
        except Exception as exc:
            self._stop_process(proc, graceful=False)
            if rec["cancel_event"].is_set():
                self._finish_cancelled(rec)
            else:
                log.exception("Ошибка захвата эфира %s", capture_id)
                self._finish_error(rec, str(exc) or type(exc).__name__)
        finally:
            with self._lock:
                rec["proc"] = None
            stdin = getattr(proc, "stdin", None) if proc is not None else None
            if stdin is not None:
                try:
                    stdin.close()
                except Exception:
                    pass
            rec["done_event"].set()

    # ------------------------------------------------------------------ public
    def start_capture(
        self,
        live_url: str,
        *,
        duration_minutes: float = 10,
        config: dict[str, Any] | None = None,
        streamer_id: str = "",
        streamer_name: str = "",
        live_title: str = "",
        preset_id: str = "",
        live_stream_id: str = "",
        live_started_at: str = "",
    ) -> dict[str, Any]:
        clean_url = str(live_url or "").strip()
        if not clean_url.startswith(("http://", "https://")):
            raise LiveCaptureError("Укажите корректную http(s)-ссылку на эфир")
        try:
            minutes = float(duration_minutes)
        except (TypeError, ValueError) as exc:
            raise LiveCaptureError("Длительность захвата должна быть числом от 1 до 60 минут") from exc
        if not math.isfinite(minutes) or minutes < 1.0 or minutes > 60.0:
            raise LiveCaptureError("Длительность захвата должна быть от 1 до 60 минут")
        sid = str(streamer_id or "").strip()
        preset_cfg = dict(config or {}) if isinstance(config, dict) else {}

        with self._lock:
            active = [r for r in self._captures.values() if r.get("status") in ACTIVE_STATUSES]
            for existing in active:
                if sid and str(existing.get("streamer_id") or "") == sid:
                    raise LiveCaptureConflict("Захват эфира этого стримера уже идёт")
                if str(existing.get("live_url") or "") == clean_url:
                    raise LiveCaptureConflict("Захват этого эфира уже идёт")
            if len(active) >= self.max_concurrent:
                raise LiveCaptureLimitError(
                    f"Достигнут лимит одновременных захватов ({self.max_concurrent}). "
                    "Остановите один из активных захватов."
                )
            checker = self._check_space or paths.check_free_space
            try:
                problems = list(checker() or [])
            except Exception as exc:
                problems = [str(exc)]
            if problems:
                raise LiveCaptureError(
                    "Недостаточно свободного места для записи эфира: " + "; ".join(problems)[:240]
                )
            cap_dir = self._captures_dir()
            try:
                cap_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise LiveCaptureError(f"Не удалось создать папку захватов: {exc}") from exc

            capture_id = ""
            for _ in range(20):
                candidate = secrets.token_hex(5)
                if candidate not in self._captures:
                    capture_id = candidate
                    break
            if not capture_id:
                raise LiveCaptureError("Не удалось выделить идентификатор захвата")
            ts_path = cap_dir / f"{capture_id}.ts"
            mp4_path = cap_dir / f"{capture_id}.mp4"
            record: dict[str, Any] = {
                "capture_id": capture_id,
                "streamer_id": sid,
                "streamer_name": str(streamer_name or "").strip(),
                "live_title": str(live_title or "").strip()[:240],
                "live_url": clean_url,
                "live_stream_id": str(live_stream_id or "").strip(),
                "live_started_at": str(live_started_at or "").strip(),
                "preset_id": str(preset_id or "").strip(),
                "config": preset_cfg,
                "status": "starting",
                "elapsed_sec": 0.0,
                "target_sec": float(minutes * 60.0),
                "bytes_written": 0,
                "project_id": "",
                "project_title": "",
                "error": "",
                "created_at": time.time(),
                "started_at": None,
                "finished_at": None,
                "started_mono": None,
                "finished_mono": None,
                "ts_path": str(ts_path),
                "mp4_path": str(mp4_path),
                "proc": None,
                "stop_requested": False,
                "cancel_event": threading.Event(),
                "done_event": threading.Event(),
                "thread": None,
            }
            self._captures[capture_id] = record
            self._order.append(capture_id)
            # Держим последние 30 записей, старые завершённые чистим.
            while len(self._order) > 30:
                old_id = self._order[0]
                old_rec = self._captures.get(old_id)
                if old_rec is not None and old_rec.get("status") in ACTIVE_STATUSES:
                    break
                self._order.pop(0)
                self._captures.pop(old_id, None)
            thread = threading.Thread(
                target=self._run_capture,
                args=(capture_id,),
                daemon=True,
                name=f"live-capture-{capture_id}",
            )
            record["thread"] = thread
            try:
                thread.start()
            except Exception as exc:
                self._captures.pop(capture_id, None)
                if capture_id in self._order:
                    self._order.remove(capture_id)
                record["status"] = "error"
                record["error"] = f"Не удалось запустить поток захвата: {exc}"
                record["done_event"].set()
                for partial in (ts_path, mp4_path):
                    try:
                        partial.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise LiveCaptureError(record["error"]) from exc
            return self._public(record)

    def get_capture(self, capture_id: str) -> dict[str, Any] | None:
        rec = self._get_raw(capture_id)
        return self._public(rec) if rec is not None else None

    def list_captures(self, limit: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order))
            if limit is not None and limit > 0:
                ids = ids[: int(limit)]
            return [self._public(self._captures[cid]) for cid in ids if cid in self._captures]

    def active_captures(self) -> list[dict[str, Any]]:
        return [c for c in self.list_captures() if c.get("active")]

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._captures.values() if r.get("status") in ACTIVE_STATUSES)

    def has_active(self) -> bool:
        return self.active_count() > 0

    is_busy = has_active

    def active_for_streamer(self, streamer_id: str) -> dict[str, Any] | None:
        sid = str(streamer_id or "").strip()
        if not sid:
            return None
        with self._lock:
            for rec in self._captures.values():
                if rec.get("status") in ACTIVE_STATUSES and str(rec.get("streamer_id") or "") == sid:
                    return self._public(rec)
        return None

    def stop_and_clip(self, capture_id: str, *, timeout: float = 20.0) -> dict[str, Any]:
        rec = self._get_raw(capture_id)
        if rec is None:
            raise LiveCaptureNotFound("Захват не найден")
        with self._lock:
            if rec.get("status") in TERMINAL_STATUSES:
                return self._public(rec)
            rec["stop_requested"] = True
            done_event: threading.Event = rec["done_event"]
        done_event.wait(timeout=max(0.1, float(timeout)))
        return self._public(rec)

    def cancel_capture(self, capture_id: str, *, timeout: float = 12.0) -> dict[str, Any]:
        rec = self._get_raw(capture_id)
        if rec is None:
            raise LiveCaptureNotFound("Захват не найден")
        with self._lock:
            status = str(rec.get("status") or "")
            if status not in ACTIVE_STATUSES or rec.get("committing"):
                if status == "cancelled":
                    return self._public(rec)
                raise LiveCaptureConflict("Захват уже завершён и не может быть отменён")
            rec["cancel_event"].set()
            done_event: threading.Event = rec["done_event"]
        done_event.wait(timeout=max(0.1, float(timeout)))
        snap = self._public(rec)
        if snap.get("active"):
            # Если поток ещё не успел выйти — добиваем процесс принудительно.
            proc = rec.get("proc")
            if proc is not None:
                self._stop_process(proc, graceful=False)
            done_event.wait(timeout=2.0)
            snap = self._public(rec)
            if snap.get("active") and rec.get("proc") is None:
                self._finish_cancelled(rec)
                rec["done_event"].set()
                snap = self._public(rec)
        return snap

    def stop_all(self, timeout: float = 5.0) -> None:
        """Останавливает все активные захваты без постановки проектов (shutdown)."""
        with self._lock:
            active = [r for r in self._captures.values() if r.get("status") in ACTIVE_STATUSES]
            for rec in active:
                if not rec.get("committing"):
                    rec["cancel_event"].set()
            events = [(rec, rec["done_event"], rec.get("proc")) for rec in active]
        deadline = time.monotonic() + max(0.1, float(timeout))
        for _rec, ev, proc in events:
            remaining = max(0.05, deadline - time.monotonic())
            ev.wait(timeout=min(remaining, 2.0))
            if ev.is_set():
                continue
            if proc is not None:
                self._stop_process(proc, graceful=False)
            ev.wait(timeout=max(0.05, deadline - time.monotonic()))
        for rec, ev, _proc in events:
            if not ev.is_set() and not rec.get("committing"):
                self._finish_cancelled(rec)
                ev.set()
        threads = [rec.get("thread") for rec in active]
        for task in threads:
            if task is not None and task.is_alive():
                task.join(timeout=0.5)
        log.info("LiveCaptureManager остановлен (отменено захватов: %d)", len(events))
