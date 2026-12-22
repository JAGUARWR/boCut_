"""Автоопределение железа ПК и выбор профиля производительности (GPU / CPU+RAM)."""
from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core import paths, runtime
from utils.system_check import _find_binary

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None  # type: ignore

PERFORMANCE_MODES = ("auto", "balanced", "quiet", "max")
PERFORMANCE_MODE_LABELS = {
    "auto": "Авто",
    "balanced": "Сбалансированный (GPU + CPU)",
    "quiet": "Тихий (фон)",
    "max": "Максимум",
}

ENCODER_ORDER = ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")
ENCODER_LABELS = {
    "h264_nvenc": "NVIDIA NVENC",
    "h264_qsv": "Intel QSV",
    "h264_amf": "AMD AMF",
    "libx264": "CPU (x264)",
}
ENCODER_BADGES = {
    "h264_nvenc": "NVENC",
    "h264_qsv": "Intel QSV",
    "h264_amf": "AMD AMF",
    "libx264": "CPU",
}


@dataclass
class HardwareProfile:
    cpu_name: str
    cpu_physical_cores: int
    cpu_logical_cores: int
    ram_total_gb: float
    ram_available_gb: float
    gpu_name: str = ""
    gpu_vram_total_gb: float = 0.0
    gpu_vram_free_gb: float = 0.0
    whisper_cuda_ok: bool = False
    encoders: list[str] = field(default_factory=lambda: ["libx264"])
    ffmpeg_path: str = ""
    ffmpeg_version: str = ""

    def best_encoder(self) -> str:
        for enc in ENCODER_ORDER:
            if enc in self.encoders:
                return enc
        return "libx264"

    def best_hardware_encoder(self) -> str | None:
        for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
            if enc in self.encoders:
                return enc
        return None


@dataclass
class ExecutionPlan:
    mode: str
    encoder: str
    ffmpeg_preset: str | None
    ffmpeg_threads: int
    below_normal: bool
    workers: int
    whisper_device: str
    whisper_compute: str
    whisper_threads: int
    recommended_whisper_model: str
    ram_warning: str = ""
    summary: str = ""


_hw_lock = threading.Lock()
_hw_cache: HardwareProfile | None = None


def _run_quiet(args: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=runtime.clean_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )


def _detect_cpu() -> tuple[str, int, int]:
    logical = max(1, os.cpu_count() or 2)
    physical = logical
    if psutil is not None:
        try:
            phys = psutil.cpu_count(logical=False)
            if phys and phys > 0:
                physical = int(phys)
        except Exception:
            pass
    elif os.name == "nt" and logical >= 4:
        # Примерная оценка физических ядер без psutil (SMT 2x)
        physical = max(1, logical // 2)

    cpu_name = ""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                cpu_name = " ".join(str(val).split())
        except Exception:
            pass
    if not cpu_name:
        cpu_name = platform.processor() or platform.machine() or "CPU"
    return cpu_name, physical, logical


def _detect_ram() -> tuple[float, float]:
    if psutil is not None:
        try:
            vm = psutil.virtual_memory()
            return (
                round(vm.total / (1024 ** 3), 1),
                round(vm.available / (1024 ** 3), 1),
            )
        except Exception:
            pass

    if os.name == "nt":
        class _MEMSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        try:
            stat = _MEMSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return (
                    round(stat.ullTotalPhys / (1024 ** 3), 1),
                    round(stat.ullAvailPhys / (1024 ** 3), 1),
                )
        except Exception:
            pass

    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_sz = os.sysconf("SC_PAGE_SIZE")
        total = round((pages * page_sz) / (1024 ** 3), 1)
        return total, round(total * 0.5, 1)
    except Exception:
        return 8.0, 4.0


def _detect_nvidia_gpu() -> tuple[str, float, float]:
    smi = shutil.which("nvidia-smi")
    if not smi and os.name == "nt":
        cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if cand.is_file():
            smi = str(cand)
    if not smi:
        return "", 0.0, 0.0
    try:
        proc = _run_quiet(
            [
                smi,
                "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            timeout=5.0,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return "", 0.0, 0.0
        first = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        if len(parts) < 3:
            return "", 0.0, 0.0
        name = parts[0]
        total_gb = round(float(parts[1]) / 1024.0, 2)
        free_gb = round(float(parts[2]) / 1024.0, 2)
        return name, total_gb, free_gb
    except Exception:
        return "", 0.0, 0.0


def _decode_reg_str(val: object) -> str:
    if isinstance(val, str):
        return " ".join(val.replace("\x00", " ").split())
    if isinstance(val, (bytes, bytearray)):
        for enc in ("utf-16-le", "utf-8"):
            try:
                decoded = bytes(val).decode(enc, errors="ignore").replace("\x00", " ")
                cleaned = " ".join(decoded.split())
                if cleaned:
                    return cleaned
            except Exception:
                continue
    return ""


def _lookup_windows_registry_vram_gb(gpu_name: str) -> float:
    """Читает 64-битный qwMemorySize из реестра Windows (обходит лимит 4 ГБ у WMI AdapterRAM)."""
    if os.name != "nt" or not gpu_name:
        return 0.0
    try:
        import winreg
    except ImportError:
        return 0.0

    target = " ".join(gpu_name.lower().split())
    class_key = r"SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    best_gb = 0.0
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_key) as root:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, idx)
                    idx += 1
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, sub) as sk:
                        desc = ""
                        adapter_str = ""
                        try:
                            desc = _decode_reg_str(winreg.QueryValueEx(sk, "DriverDesc")[0])
                        except OSError:
                            pass
                        try:
                            adapter_str = _decode_reg_str(
                                winreg.QueryValueEx(sk, "HardwareInformation.AdapterString")[0]
                            )
                        except OSError:
                            pass
                        labels = [s.lower() for s in (desc, adapter_str) if s]
                        if not labels or not any(
                            lbl == target or target in lbl or lbl in target for lbl in labels
                        ):
                            continue
                        raw_bytes = 0
                        for val_name in (
                            "HardwareInformation.qwMemorySize",
                            "HardwareInformation.MemorySize",
                        ):
                            try:
                                val, _ = winreg.QueryValueEx(sk, val_name)
                                if isinstance(val, (int, float)) and val > 0:
                                    raw_bytes = int(val)
                                    break
                                if isinstance(val, (bytes, bytearray)) and len(val) in (4, 8):
                                    parsed = int.from_bytes(val, "little", signed=False)
                                    if parsed > 0:
                                        raw_bytes = parsed
                                        break
                            except OSError:
                                continue
                        if raw_bytes > 0:
                            gb = round(float(raw_bytes) / (1024 ** 3), 2)
                            best_gb = max(best_gb, gb)
                except OSError:
                    continue
    except OSError:
        return 0.0
    return best_gb


def _detect_windows_gpu_fallback(encoders: list[str] | None = None) -> tuple[str, float, float]:
    """Безопасный fallback-детект имени AMD/Intel GPU на Windows без nvidia-smi."""
    if os.name != "nt":
        return "", 0.0, 0.0
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        cand = (
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        if cand.is_file():
            ps = str(cand)
    if not ps:
        return "", 0.0, 0.0
    try:
        proc = _run_quiet(
            [
                ps,
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress",
            ],
            timeout=4.0,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return "", 0.0, 0.0
        raw = json.loads(proc.stdout.strip())
        items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    except Exception:
        return "", 0.0, 0.0

    virtual_markers = ("microsoft basic", "virtual", "remote", "parsec", "citrix", "vnc", "idd", "rdp")
    candidates: list[tuple[str, float]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("Name") or "").split())
        if not name:
            continue
        low = name.lower()
        if any(m in low for m in virtual_markers):
            continue
        ram_raw = item.get("AdapterRAM")
        try:
            wmi_gb = round(float(ram_raw) / (1024 ** 3), 2) if ram_raw and float(ram_raw) > 0 else 0.0
        except (TypeError, ValueError):
            wmi_gb = 0.0
        reg_gb = _lookup_windows_registry_vram_gb(name)
        vram_gb = reg_gb if reg_gb > 0 else wmi_gb
        candidates.append((name, vram_gb))

    if not candidates:
        return "", 0.0, 0.0

    enc_set = set(encoders or [])
    if "h264_amf" in enc_set:
        for name, vram_gb in candidates:
            low = name.lower()
            if any(k in low for k in ("amd", "radeon", "ati")):
                return name, vram_gb, 0.0
    if "h264_qsv" in enc_set:
        for name, vram_gb in candidates:
            low = name.lower()
            if any(k in low for k in ("intel", "arc", "iris", "uhd", "hd graphics")):
                return name, vram_gb, 0.0

    for name, vram_gb in candidates:
        low = name.lower()
        if any(k in low for k in ("amd", "radeon", "nvidia", "geforce", "rtx", "gtx")):
            return name, vram_gb, 0.0

    name, vram_gb = candidates[0]
    return name, vram_gb, 0.0


def _detect_whisper_cuda() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def _ffmpeg_version_line(ffmpeg: str) -> str:
    try:
        proc = _run_quiet([ffmpeg, "-version"], timeout=5.0)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return ""


def _probe_single_encoder(ffmpeg: str, encoder: str) -> bool:
    try:
        proc = _run_quiet(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                "-c:v", encoder, "-f", "null", "-",
            ],
            timeout=10.0,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _probe_encoders_cached(ffmpeg: str, force_refresh: bool = False) -> tuple[list[str], str]:
    version = _ffmpeg_version_line(ffmpeg)
    cache_path = paths.STORAGE_ROOT / "hardware_probe.json"
    if not force_refresh and cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                data.get("ffmpeg_path") == ffmpeg
                and data.get("ffmpeg_version") == version
                and isinstance(data.get("encoders"), list)
                and data["encoders"]
            ):
                valid = [e for e in ENCODER_ORDER if e in data["encoders"]]
                if valid:
                    return valid, version
        except (OSError, ValueError):
            pass

    found: list[str] = []
    for enc in ENCODER_ORDER:
        if _probe_single_encoder(ffmpeg, enc):
            found.append(enc)
    if "libx264" not in found:
        found.append("libx264")

    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp_path.write_text(
                json.dumps(
                    {
                        "ffmpeg_path": ffmpeg,
                        "ffmpeg_version": version,
                        "encoders": found,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp_path, cache_path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass
    return found, version


def detect_hardware(
    ffmpeg: str | None = None,
    force_refresh: bool = False,
) -> HardwareProfile:
    """Собирает профиль железа ПК с кэшированием в памяти и на диске."""
    global _hw_cache
    with _hw_lock:
        if _hw_cache is not None and not force_refresh:
            if ffmpeg is None or _hw_cache.ffmpeg_path == ffmpeg:
                return _hw_cache

    ff_bin = ffmpeg or _find_binary("ffmpeg") or ""
    cpu_name, phys_cores, log_cores = _detect_cpu()
    ram_total, ram_avail = _detect_ram()
    gpu_name, vram_total, vram_free = _detect_nvidia_gpu()
    whisper_cuda = _detect_whisper_cuda() if vram_total > 0 else False

    if ff_bin:
        encoders, ff_ver = _probe_encoders_cached(ff_bin, force_refresh=force_refresh)
    else:
        encoders, ff_ver = ["libx264"], ""

    if not gpu_name and os.name == "nt":
        fb_name, fb_vram, fb_free = _detect_windows_gpu_fallback(encoders)
        if fb_name:
            gpu_name = fb_name
            vram_total = fb_vram
            vram_free = fb_free

    prof = HardwareProfile(
        cpu_name=cpu_name,
        cpu_physical_cores=phys_cores,
        cpu_logical_cores=log_cores,
        ram_total_gb=ram_total,
        ram_available_gb=ram_avail,
        gpu_name=gpu_name,
        gpu_vram_total_gb=vram_total,
        gpu_vram_free_gb=vram_free,
        whisper_cuda_ok=whisper_cuda,
        encoders=encoders,
        ffmpeg_path=ff_bin,
        ffmpeg_version=ff_ver,
    )
    with _hw_lock:
        _hw_cache = prof
    return prof


def normalize_performance_mode(mode: str | None) -> str:
    clean = (mode or "").strip().lower()
    return clean if clean in PERFORMANCE_MODES else "auto"


def get_performance_mode() -> str:
    return normalize_performance_mode(os.environ.get("PERFORMANCE_MODE"))


def _cpu_is_busy() -> bool:
    if psutil is None:
        return False
    try:
        return float(psutil.cpu_percent(interval=0.1)) >= 75.0
    except Exception:
        return False


def resolve_execution_plan(
    hw: HardwareProfile,
    mode: str | None = "auto",
) -> ExecutionPlan:
    """Подбирает распределение Whisper и FFmpeg под профиль железа и режим."""
    norm_mode = normalize_performance_mode(mode)
    cores = max(1, int(hw.cpu_logical_cores or 2))
    best_enc = hw.best_encoder()
    low_ram = hw.ram_total_gb <= 8.0 or hw.ram_available_gb < 4.0
    rec_model = "base" if (hw.ram_total_gb <= 6.0 or hw.ram_available_gb < 3.0) else "small"
    ram_warning = (
        f"Мало свободной RAM ({hw.ram_available_gb:.1f} из {hw.ram_total_gb:.1f} ГБ): "
        "для стабильности рекомендуется модель Whisper не выше small/base."
        if low_ram
        else ""
    )

    if norm_mode == "balanced":
        w_device = "cpu"
        w_compute = "int8"
        w_threads = max(2, cores // 2)
        encoder = best_enc
        ff_preset = "p4" if encoder == "h264_nvenc" else ("veryfast" if encoder == "libx264" else None)
        ff_threads = max(2, cores // 2) if encoder == "libx264" else 0
        below_normal = True
        workers = 1
    elif norm_mode == "quiet":
        w_device = "cpu"
        w_compute = "int8"
        w_threads = max(1, cores // 2)
        encoder = best_enc
        if encoder == "h264_nvenc" and "h264_qsv" in hw.encoders and _cpu_is_busy():
            encoder = "h264_qsv"
        ff_preset = "p2" if encoder == "h264_nvenc" else ("veryfast" if encoder == "libx264" else None)
        ff_threads = max(1, cores // 2)
        below_normal = True
        workers = 1
    elif norm_mode == "max":
        encoder = best_enc
        if hw.whisper_cuda_ok and hw.gpu_vram_total_gb >= 4.0:
            w_device, w_compute, w_threads = "cuda", "int8_float16", 0
        else:
            w_device, w_compute, w_threads = "cpu", "int8", cores
        ff_preset = "p5" if encoder == "h264_nvenc" else ("fast" if encoder == "libx264" else None)
        ff_threads = 0
        below_normal = False
        workers = 1 if encoder == "h264_amf" else (2 if encoder == "h264_nvenc" else 1)
    else:
        # auto
        encoder = best_enc
        if "h264_nvenc" in hw.encoders and hw.gpu_vram_total_gb >= 6.0 and hw.whisper_cuda_ok:
            w_device, w_compute, w_threads = "cuda", "int8_float16", 0
            ff_preset = "p4"
            ff_threads = 0
            below_normal = False
            workers = 1
        elif "h264_nvenc" in hw.encoders:
            w_device, w_compute = "cpu", "int8"
            w_threads = max(2, round(cores * 0.6))
            ff_preset = "p4"
            ff_threads = 0
            below_normal = cores <= 4 or low_ram
            workers = 1
        elif "h264_qsv" in hw.encoders or "h264_amf" in hw.encoders:
            w_device, w_compute = "cpu", "int8"
            w_threads = max(2, round(cores * 0.7))
            ff_preset = None
            ff_threads = 0
            below_normal = cores <= 4 or low_ram
            workers = 1
        else:
            w_device, w_compute = "cpu", "int8"
            w_threads = max(2, round(cores * 0.75))
            ff_preset = "veryfast"
            ff_threads = max(2, min(8, cores))
            below_normal = True
            workers = 1 if (cores <= 4 or low_ram) else 2

    speech_label = "GPU CUDA" if w_device == "cuda" else "CPU+RAM"
    if w_device != "cuda" and "h264_nvenc" not in hw.encoders:
        try:
            from core import transcriber, vulkan_whisper_installer

            pref = transcriber.normalize_whisper_backend(os.environ.get("WHISPER_BACKEND"))
            if pref != "faster_whisper" and vulkan_whisper_installer.find_vulkan_binary() is not None:
                speech_label = "GPU (Vulkan)"
        except Exception:
            pass
    enc_badge = ENCODER_BADGES.get(encoder, encoder)
    summary = (
        f"Речь: {speech_label} · Видео: {enc_badge}"
        if speech_label == "GPU (Vulkan)"
        else f"Речь: {speech_label} ({w_compute}) · Видео: {enc_badge}"
    )

    return ExecutionPlan(
        mode=norm_mode,
        encoder=encoder,
        ffmpeg_preset=ff_preset,
        ffmpeg_threads=ff_threads,
        below_normal=below_normal,
        workers=workers,
        whisper_device=w_device,
        whisper_compute=w_compute,
        whisper_threads=w_threads,
        recommended_whisper_model=rec_model,
        ram_warning=ram_warning,
        summary=summary,
    )


def hardware_to_dict(hw: HardwareProfile, mode: str | None = None) -> dict:
    plan = resolve_execution_plan(hw, mode if mode is not None else get_performance_mode())
    data = asdict(hw)
    data["best_encoder"] = hw.best_encoder()
    data["encoder_badges"] = [ENCODER_BADGES.get(e, e) for e in hw.encoders]
    data["performance_mode"] = plan.mode
    data["plan"] = asdict(plan)
    return data
