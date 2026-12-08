"""Самовосстановление окружения boCut Studio (/api/system/repair)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from core import downloader, network, paths, runtime, runtime_rules
from utils.system_check import check_system


def _kill_orphaned_bocut_tools() -> int:
    """На Windows завершает осиротевшие ffmpeg.exe/yt-dlp.exe, запущенные из папки boCut."""
    if sys.platform != "win32":
        return 0
    ps_script = (
        "$killed = 0; "
        "Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe' OR Name='yt-dlp.exe'\" "
        "-ErrorAction SilentlyContinue | ForEach-Object { "
        "$cmd = [string]$_.CommandLine; $exe = [string]$_.ExecutablePath; "
        "if ($cmd -like '*boCut*' -or $exe -like '*boCut*' -or $cmd -like '*.narezka*' -or $exe -like '*.narezka*') { "
        "try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; $killed++ } catch {} "
        "} }; Write-Output $killed"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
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


def run_system_repair(job_manager: Any) -> dict[str, Any]:
    """Выполняет последовательное самовосстановление окружения boCut Studio."""
    steps: list[dict[str, Any]] = []

    # 1. Сначала останавливаем активные/зависшие процессы ffmpeg.exe и yt-dlp.exe,
    #    чтобы не было блокировки файла при обновлении yt-dlp.exe.
    stopped_tracked = 0
    if job_manager is not None and hasattr(job_manager, "stop_all_active_processes"):
        try:
            stopped_tracked = int(job_manager.stop_all_active_processes())
        except Exception:
            stopped_tracked = 0
    stopped_orphans = _kill_orphaned_bocut_tools()
    total_stopped = stopped_tracked + stopped_orphans
    steps.append({
        "id": "processes",
        "label": "Остановка зависших процессов",
        "ok": True,
        "detail": (
            f"Остановлено процессов: {total_stopped}"
            if total_stopped > 0
            else "Зависших процессов не обнаружено"
        ),
    })

    # 2. Обновляем %LOCALAPPDATA%\boCut\bin\yt-dlp.exe
    try:
        ver = downloader.update_ytdlp_binary()
        steps.append({
            "id": "ytdlp",
            "label": "Обновление yt-dlp.exe",
            "ok": True,
            "detail": f"Установлена актуальная версия {ver}",
        })
    except Exception as exc:
        steps.append({
            "id": "ytdlp",
            "label": "Обновление yt-dlp.exe",
            "ok": False,
            "detail": f"Не удалось обновить: {str(exc)[:160]}",
        })

    # 3. Обновляем удалённые правила runtime_rules.json с GitHub
    try:
        rules = runtime_rules.load_runtime_rules(force_refresh=True)
        status = runtime_rules.get_rules_status()
        src_label = status.get("source") or "remote"
        clients = ",".join((rules.get("ytdlp") or {}).get("youtube_player_clients") or [])
        steps.append({
            "id": "rules",
            "label": "Правила загрузки (runtime_rules.json)",
            "ok": src_label in ("remote", "cache"),
            "detail": f"Источник: {src_label} (YouTube клиенты: {clients})",
        })
    except Exception as exc:
        steps.append({
            "id": "rules",
            "label": "Правила загрузки (runtime_rules.json)",
            "ok": False,
            "detail": str(exc)[:160],
        })

    # 4. Очищаем битый temp и GPUCache WebView2
    cache_info = _clear_caches_and_temp()
    steps.append({
        "id": "cache",
        "label": "Очистка временных файлов и GPUCache",
        "ok": True,
        "detail": (
            f"Удалено недокачанных: {cache_info['removed_parts']}, "
            f"сброшено GPUCache: {cache_info['removed_gpu_caches']}"
        ),
    })

    # 5. Проверяем сеть, прокси и локальные порты VPN
    active_proxy = network.resolve_active_proxy(probe_local=True)
    yt_ok, yt_detail = network.test_youtube_reachability(active_proxy)
    proxy_label = network.mask_proxy_url(active_proxy) or "напрямую"
    steps.append({
        "id": "network",
        "label": "Сеть и локальный прокси",
        "ok": yt_ok,
        "detail": (
            f"YouTube доступен ({proxy_label}, {yt_detail})"
            if yt_ok
            else f"YouTube недоступен ({proxy_label}): {yt_detail}"
        ),
    })

    # 6. Проверяем FFmpeg и аппаратный энкодер
    try:
        sysinfo = check_system(force_refresh=True)
        enc = getattr(sysinfo, "encoder", None) or ("h264_nvenc" if getattr(sysinfo, "nvenc", False) else "libx264")
        hw = getattr(sysinfo, "hardware", None)
        gpu_name = getattr(hw, "gpu_name", "") if hw is not None else ""
        detail = f"FFmpeg готов · кодер: {enc}" + (f" ({gpu_name})" if gpu_name else "")
        steps.append({
            "id": "hardware",
            "label": "FFmpeg и видеокодер",
            "ok": True,
            "detail": detail,
        })
    except Exception as exc:
        steps.append({
            "id": "hardware",
            "label": "FFmpeg и видеокодер",
            "ok": False,
            "detail": str(exc)[:160],
        })

    ok_all = all(s["ok"] for s in steps if s["id"] in ("processes", "cache", "hardware"))
    return {
        "ok": ok_all,
        "steps": steps,
    }
