"""Самовосстановление окружения boCut Studio (/api/system/repair)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import downloader, network, paths, runtime, runtime_rules
from utils.diagnostics import sanitize_diagnostic_text
from utils.system_check import check_system


def _kill_orphaned_bocut_tools() -> int:
    """На Windows завершает осиротевшие ffmpeg.exe/yt-dlp.exe, запущенные из папки boCut."""
    if sys.platform != "win32":
        return 0
    # Match exact application executables only. A clip path can contain "boCut"
    # even when another application owns FFmpeg. Never stop a live parent's child.
    roots = (runtime.bundle_dir() / "bin", runtime.app_dir() / "tools", runtime.user_data_dir() / "bin")
    tools = [str((root / name).resolve()) for root in roots for name in ("ffmpeg.exe", "yt-dlp.exe")]
    ps_script = """
        $killed = 0
        $allowed = $env:BOCUT_REPAIR_TOOLS -split ';'
        Get-CimInstance Win32_Process -Filter "Name='ffmpeg.exe' OR Name='yt-dlp.exe'" |
          ForEach-Object {
            if ($_.ExecutablePath -and $allowed -contains $_.ExecutablePath) {
              try {
                $child = Get-Process -Id $_.ProcessId -ErrorAction Stop
                $parent = Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue
                if (!$parent -and $child.Path -eq $_.ExecutablePath -and
                    $child.StartTime -lt (Get-Date).AddSeconds(-15)) {
                  $child.Kill()
                  $killed++
                }
              } catch {}
            }
          }
        Write-Output $killed
    """
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            env=runtime.clean_subprocess_env({"BOCUT_REPAIR_TOOLS": ";".join(tools)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            **runtime.subprocess_hidden_kwargs(),
        )
        out = (res.stdout or "").strip().splitlines()
        return int(out[-1]) if out and out[-1].strip().isdigit() else 0
    except Exception:
        return 0


def _webview2_gpu_cache_dirs() -> list[Path]:
    """Возвращает возможные каталоги GPUCache WebView2 для boCut Studio."""
    candidates: list[Path] = []
    udata = runtime.user_data_dir()
    candidates.append(udata / "webview_cache" / "EBWebView" / "Default" / "GPUCache")

    appdata = os.environ.get("APPDATA") or ""
    if appdata:
        candidates.append(Path(appdata) / "pywebview" / "EBWebView" / "Default" / "GPUCache")

    local_appdata = os.environ.get("LOCALAPPDATA") or ""
    if local_appdata:
        candidates.append(Path(local_appdata) / "boCut Studio" / "EBWebView" / "Default" / "GPUCache")
        candidates.append(Path(local_appdata) / "boCut" / "EBWebView" / "Default" / "GPUCache")

    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable)
        candidates.append(exe_path.with_name(f"{exe_path.name}.WebView2") / "EBWebView" / "Default" / "GPUCache")

    seen: set[Path] = set()
    unique: list[Path] = []
    for p in candidates:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def _clear_caches_and_temp() -> dict[str, int]:
    """Очищает недокачанные .part/.ytdl и повреждённый GPUCache WebView2."""
    removed_parts = 0
    removed_gpu_caches = 0

    temp_dir = paths.TEMP_DIR
    if temp_dir.is_dir():
        for pat in ("*.part", "*.ytdl", "*.tmp"):
            for f in temp_dir.glob(pat):
                try:
                    if f.is_file():
                        f.unlink()
                        removed_parts += 1
                except OSError:
                    pass

    for gpu_dir in _webview2_gpu_cache_dirs():
        if gpu_dir.is_dir():
            try:
                shutil.rmtree(gpu_dir, ignore_errors=False)
                removed_gpu_caches += 1
            except OSError:
                pass

    return {"removed_parts": removed_parts, "removed_gpu_caches": removed_gpu_caches}


REPAIR_TOTAL_STEPS = 6

_REPAIR_LOCK = threading.Lock()
_REPAIR_STATE: dict[str, Any] = {
    "running": False,
    "ok": None,
    "progress_pct": 0.0,
    "current_step_index": 0,
    "total_steps": REPAIR_TOTAL_STEPS,
    "current_step_label": "",
    "steps": [],
    "error": "",
}


def get_repair_status() -> dict[str, Any]:
    with _REPAIR_LOCK:
        snap = dict(_REPAIR_STATE)
        snap["steps"] = list(_REPAIR_STATE["steps"])
        return snap


def run_system_repair(
    job_manager: Any,
    on_step: Callable[[int, int, str, dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    """Выполняет последовательное самовосстановление окружения boCut Studio."""
    steps: list[dict[str, Any]] = []

    def _notify(idx: int, label: str, finished_step: dict[str, Any] | None = None) -> None:
        if on_step is not None:
            on_step(idx, REPAIR_TOTAL_STEPS, label, finished_step)

    # 1. Сначала останавливаем активные/зависшие процессы ffmpeg.exe и yt-dlp.exe,
    #    чтобы не было блокировки файла при обновлении yt-dlp.exe.
    _notify(1, "Остановка зависших процессов…")
    stopped_tracked = 0
    if job_manager is not None and hasattr(job_manager, "stop_all_active_processes"):
        try:
            stopped_tracked = int(job_manager.stop_all_active_processes())
        except Exception:
            stopped_tracked = 0
    stopped_orphans = _kill_orphaned_bocut_tools()
    total_stopped = stopped_tracked + stopped_orphans
    step1 = {
        "id": "processes",
        "label": "Остановка зависших процессов",
        "ok": True,
        "detail": (
            f"Остановлено процессов: {total_stopped}"
            if total_stopped > 0
            else "Зависших процессов не обнаружено"
        ),
    }
    steps.append(step1)
    _notify(1, step1["label"], step1)

    # 2. Обновляем %LOCALAPPDATA%\boCut\bin\yt-dlp.exe (под тем же локом, что и /api/ytdlp/update)
    _notify(2, "Обновление yt-dlp.exe…")
    update_lock = None
    try:
        from studio.server import app as studio_app

        update_lock = getattr(studio_app, "_YTDLP_UPDATE_LOCK", None)
    except Exception:
        update_lock = None
    lock_acquired = False
    try:
        if update_lock is not None:
            if not update_lock.acquire(blocking=False):
                raise RuntimeError("Обновление yt-dlp уже выполняется другим запросом")
            lock_acquired = True
        ver = downloader.update_ytdlp_binary()
        step2 = {
            "id": "ytdlp",
            "label": "Обновление yt-dlp.exe",
            "ok": True,
            "detail": f"Установлена актуальная версия {ver}",
        }
    except Exception as exc:
        step2 = {
            "id": "ytdlp",
            "label": "Обновление yt-dlp.exe",
            "ok": False,
            "detail": f"Не удалось обновить: {sanitize_diagnostic_text(str(exc))[:160]}",
        }
    finally:
        if lock_acquired and update_lock is not None:
            update_lock.release()
    steps.append(step2)
    _notify(2, step2["label"], step2)

    # 3. Обновляем удалённые правила runtime_rules.json с GitHub
    _notify(3, "Обновление правил загрузки…")
    try:
        rules = runtime_rules.load_runtime_rules(force_refresh=True)
        status = runtime_rules.get_rules_status()
        src_label = status.get("source") or "remote"
        clients = ",".join((rules.get("ytdlp") or {}).get("youtube_player_clients") or [])
        step3 = {
            "id": "rules",
            "label": "Правила загрузки (runtime_rules.json)",
            "ok": src_label in ("remote", "cache"),
            "detail": f"Источник: {src_label} (YouTube клиенты: {clients})",
        }
    except Exception as exc:
        step3 = {
            "id": "rules",
            "label": "Правила загрузки (runtime_rules.json)",
            "ok": False,
            "detail": sanitize_diagnostic_text(str(exc))[:160],
        }
    steps.append(step3)
    _notify(3, step3["label"], step3)

    # 4. Очищаем битый temp и GPUCache WebView2
    _notify(4, "Очистка временных файлов и GPUCache…")
    cache_info = _clear_caches_and_temp()
    step4 = {
        "id": "cache",
        "label": "Очистка временных файлов и GPUCache",
        "ok": True,
        "detail": (
            f"Удалено недокачанных: {cache_info['removed_parts']}, "
            f"сброшено GPUCache: {cache_info['removed_gpu_caches']}"
        ),
    }
    steps.append(step4)
    _notify(4, step4["label"], step4)

    # 5. Проверяем сеть, прокси и локальные порты VPN
    _notify(5, "Проверка сети и локального прокси…")
    active_proxy = network.resolve_active_proxy(probe_local=True)
    yt_ok, yt_detail = network.test_youtube_reachability(active_proxy)
    yt_detail = sanitize_diagnostic_text(str(yt_detail))
    proxy_label = network.mask_proxy_url(active_proxy) or "напрямую"
    step5 = {
        "id": "network",
        "label": "Сеть и локальный прокси",
        "ok": yt_ok,
        "detail": (
            f"YouTube доступен ({proxy_label}, {yt_detail})"
            if yt_ok
            else f"YouTube недоступен ({proxy_label}): {yt_detail}"
        ),
    }
    steps.append(step5)
    _notify(5, step5["label"], step5)

    # 6. Проверяем FFmpeg и аппаратный энкодер
    _notify(6, "Проверка FFmpeg и видеокодера…")
    try:
        sysinfo = check_system(force_refresh=True)
        enc = getattr(sysinfo, "encoder", None) or ("h264_nvenc" if getattr(sysinfo, "nvenc", False) else "libx264")
        hw = getattr(sysinfo, "hardware", None)
        gpu_name = getattr(hw, "gpu_name", "") if hw is not None else ""
        detail = f"FFmpeg готов · кодер: {enc}" + (f" ({gpu_name})" if gpu_name else "")
        step6 = {
            "id": "hardware",
            "label": "FFmpeg и видеокодер",
            "ok": True,
            "detail": detail,
        }
    except Exception as exc:
        step6 = {
            "id": "hardware",
            "label": "FFmpeg и видеокодер",
            "ok": False,
            "detail": sanitize_diagnostic_text(str(exc))[:160],
        }
    steps.append(step6)
    _notify(6, step6["label"], step6)

    ok_all = all(s["ok"] for s in steps if s["id"] in ("processes", "cache", "hardware"))
    return {
        "ok": ok_all,
        "steps": steps,
    }


def start_system_repair(job_manager: Any) -> dict[str, Any]:
    """Запускает починку окружения в фоне с обновлением пошагового статуса."""
    with _REPAIR_LOCK:
        if _REPAIR_STATE["running"]:
            snap = dict(_REPAIR_STATE)
            snap["steps"] = list(_REPAIR_STATE["steps"])
            return snap
        _REPAIR_STATE.update({
            "running": True,
            "ok": None,
            "progress_pct": 0.0,
            "current_step_index": 1,
            "total_steps": REPAIR_TOTAL_STEPS,
            "current_step_label": "Остановка зависших процессов…",
            "steps": [],
            "error": "",
        })

    def _on_step(idx: int, total: int, label: str, finished_step: dict[str, Any] | None) -> None:
        with _REPAIR_LOCK:
            _REPAIR_STATE["current_step_index"] = idx
            _REPAIR_STATE["total_steps"] = total
            if finished_step is not None:
                _REPAIR_STATE["steps"] = [*_REPAIR_STATE["steps"], finished_step]
                _REPAIR_STATE["progress_pct"] = round(min(100.0, (len(_REPAIR_STATE["steps"]) / max(1, total)) * 100.0), 1)
                _REPAIR_STATE["current_step_label"] = label
            else:
                done = len(_REPAIR_STATE["steps"])
                _REPAIR_STATE["progress_pct"] = round(min(99.0, ((done + 0.15) / max(1, total)) * 100.0), 1)
                _REPAIR_STATE["current_step_label"] = label

    def _worker() -> None:
        try:
            res = run_system_repair(job_manager, on_step=_on_step)
            with _REPAIR_LOCK:
                _REPAIR_STATE.update({
                    "running": False,
                    "ok": bool(res.get("ok")),
                    "progress_pct": 100.0,
                    "current_step_index": REPAIR_TOTAL_STEPS,
                    "current_step_label": "Готово",
                    "steps": list(res.get("steps") or _REPAIR_STATE["steps"]),
                    "error": "",
                })
        except Exception as exc:
            with _REPAIR_LOCK:
                _REPAIR_STATE.update({
                    "running": False,
                    "ok": False,
                    "error": sanitize_diagnostic_text(str(exc))[:300] or exc.__class__.__name__,
                    "current_step_label": "Ошибка",
                })

    try:
        threading.Thread(target=_worker, name="system-repair", daemon=True).start()
    except RuntimeError as exc:
        with _REPAIR_LOCK:
            _REPAIR_STATE.update(running=False, ok=False, error=sanitize_diagnostic_text(str(exc))[:300])
    return get_repair_status()
