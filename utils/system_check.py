"""Проверка окружения: поиск FFmpeg/ffprobe и определение доступности NVIDIA NVENC."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Чтобы консольное окно ffmpeg не мигало на Windows при запуске из GUI.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BELOW_NORMAL_PRIORITY_CLASS = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)

INSTALL_HINT = (
    "FFmpeg не найден ни в PATH, ни в папке tools/ проекта.\n\n"
    "Установите его одним из способов:\n"
    "1. winget install Gyan.FFmpeg  (если download медленный - отключите системный прокси VPN)\n"
    "2. Скачайте архив с https://www.gyan.dev/ffmpeg/builds/ (ffmpeg-release-essentials.zip)\n"
    "   и распакуйте ffmpeg.exe и ffprobe.exe в папку tools/ этого проекта\n"
    "   либо добавьте папку с ними в PATH.\n\n"
    "После установки перезапустите приложение."
)


class SystemCheckError(RuntimeError):
    pass


@dataclass
class SystemInfo:
    ffmpeg: str
    ffprobe: str
    nvenc: bool
    hardware: Any = None

    @property
    def encoder(self) -> str:
        if self.hardware is not None:
            return self.hardware.best_encoder()
        return "h264_nvenc" if self.nvenc else "libx264"


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for rel in (
        Path("tools") / f"{name}.exe",
        Path("tools/bin") / f"{name}.exe",
        Path("tools/ffmpeg/bin") / f"{name}.exe",
    ):
        candidate = PROJECT_ROOT / rel
        if candidate.exists():
            return str(candidate)
    return None


def run_hidden(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, creationflags=CREATE_NO_WINDOW, **kwargs)


def detect_nvenc(ffmpeg: str) -> bool:
    """Пробное кодирование: наличие энкодера в списке не гарантирует рабочую видеокарту."""
    try:
        result = run_hidden(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=black:s=256x256:d=0.2",
                "-c:v", "h264_nvenc", "-f", "null", "-",
            ],
            capture_output=True,
            timeout=30,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def check_system(force_refresh: bool = False) -> SystemInfo:
    ffmpeg = _find_binary("ffmpeg")
    ffprobe = _find_binary("ffprobe")
    if not ffmpeg or not ffprobe:
        raise SystemCheckError(INSTALL_HINT)
    from core.hardware import detect_hardware

    hw = detect_hardware(ffmpeg, force_refresh=force_refresh)
    return SystemInfo(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        nvenc=("h264_nvenc" in hw.encoders),
        hardware=hw,
    )
