"""Генерация и запуск команд FFmpeg: нарезка, кроп 9:16, баннеры, chromakey.

Весь рендер идёт через subprocess с чтением прогресса из '-progress pipe:1'.
Клипы рендерятся параллельно (2 потока) и появляются по одному через callback
on_clip_done; ошибка одного клипа не валит остальные. Отмена завершает все
активные процессы FFmpeg (terminate), а не просто бросает поток.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core import banner_timing, reframe, runtime
from core.splitter import Segment, format_ts
from utils.system_check import run_hidden

WIDTH, HEIGHT = 1080, 1920


class CancelledError(RuntimeError):
    pass


@dataclass
class BannerSettings:
    path: str
    position: str = "top"      # top | center | bottom
    offset_y: int = 320        # отступ по Y: верхняя размытая зона blur, ниже шапки соцсетей
    scale_pct: int = 60        # ширина баннера в % от ширины кадра
    key_mode: str = "off"      # off | green | black - удаление фона баннера


@dataclass
class SplitSettings:
    """Сплит «Вебка + Экран»: регион вебки в долях 0..1 от исходника.

    Доли (а не пиксели) хранятся в пресетах, чтобы регион работал
    на любом разрешении стрима: 720p / 1080p / 1440p.
    """
    region: tuple[float, float, float, float] = (0.69, 0.66, 0.30, 0.33)  # x, y, w, h
    cam_top: bool = True       # вебка сверху / экран снизу
    cam_pct: int = 35          # доля вебки по высоте кадра, 25-50
    separator: bool = False    # линия-разделитель на стыке зон
    sep_color: str = "white"


def split_heights(cam_pct: int) -> tuple[int, int]:
    """Высоты зон вебки и экрана: чётные, в сумме ровно 1920."""
    h_cam = int(round(HEIGHT * cam_pct / 100 / 2)) * 2
    h_cam = max(2, min(HEIGHT - 2, h_cam))
    return h_cam, HEIGHT - h_cam


def _probe_banner_codec(path: str, ffprobe: str | None = None) -> str:
    binary = ffprobe or shutil.which("ffprobe") or "ffprobe"
    try:
        proc = run_hidden(
            [binary, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return (proc.stdout or "").strip().lower()
    except Exception:
        return ""


def probe_banner_media(ffprobe: str, path: str) -> tuple[float, bool]:
    """(длительность баннера, есть ли аудиодорожка) через ffprobe."""
    try:
        proc = run_hidden(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        duration = float((proc.stdout or "0").strip() or 0)
    except Exception:
        duration = 0.0
    try:
        proc = run_hidden(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        has_audio = (proc.stdout or "").strip() == "audio"
    except Exception:
        has_audio = False
    return duration, has_audio


def build_duck_filter(start: float, end: float, duck: float, ramp: float = 0.15) -> str:
    """Приглушение основного звука на [start, end] с рампами ramp по краям.

    Запятые внутри выражения экранированы (\\,) - иначе filtergraph разрежет
    опцию volume на части. eval=frame пересчитывает громкость покадрово.
    """
    s, e, d = f"{start:.3f}", f"{end:.3f}", f"{duck:.3f}"
    expr = (
        f"if(between(t\\,{s}\\,{e})\\,"
        f"{d}+(1-{d})*max(1-min(1\\,(t-{s})/{ramp})\\,"
        f"min(1\\,(t-{e}+{ramp})/{ramp}))\\,1)"
    )
    return f"volume=volume={expr}:eval=frame"


def _banner_input_args(path: str, ffprobe: str | None = None, loop: bool = True) -> list[str]:
    ext = Path(path).suffix.lower()
    if ext == ".gif":
        # GIF зацикливается средствами демультиплексора: -ignore_loop 0 = бесконечный цикл.
        return ["-ignore_loop", "0", "-i", path]
    if ext in (".webm", ".mp4", ".mov", ".mkv"):
        args = ["-stream_loop", "-1"] if loop else []  # timed-вставка не зацикливается
        # Альфа VP8/VP9 живёт только в родном декодере: без -c:v libvpx*
        # прозрачность теряется и вокруг баннера встаёт чёрный квадрат.
        codec = _probe_banner_codec(path, ffprobe)
        if codec == "vp9":
            args += ["-c:v", "libvpx-vp9"]
        elif codec == "vp8":
            args += ["-c:v", "libvpx"]
        return args + ["-i", path]
    return ["-i", path]  # статичный PNG (в т.ч. с прозрачностью)


def _escape_filter_path(path) -> str:
    """Путь к файлу внутри filter_complex: прямые слэши, двоеточие экранируется.

    Двойной обратный слэш перед ':' обязателен: первый уровень разбора
    (filtergraph) съедает один слэш, второй (опции ass-фильтра) - второй,
    иначе двоеточие диска C: воспринимается как разделитель опций.
    """
    return str(path).replace("\\", "/").replace(":", "\\\\:").replace("'", "\\\\'")


def resolve_crop_mode(crop_mode: str, crop_path: dict | None) -> tuple[str, dict | None]:
    """auto без лиц - размытый фон; auto с редкими лицами (<18%) - центральный кроп."""
    if crop_mode != "auto":
        return crop_mode, None
    if crop_path is None:
        return "blur", None
    if crop_path.get("coverage", 1.0) < 0.18:
        return "center", None
    return "auto", crop_path


def build_filter_complex(
    crop_mode: str,
    banner: BannerSettings | None,
    subtitles=None,
    fonts_dir=None,
    crop_path: dict | None = None,
    split: SplitSettings | None = None,
    timed_plan: tuple[float, float] | None = None,
) -> str:
    """Собирает graph фильтров для кадра 1080x1920.

    Кроп по центру:
      scale с force_original_aspect_ratio=increase увеличивает видео так,
      чтобы оно ПОКРЫЛО кадр 1080x1920, затем crop вырезает центр.

    Сплит (Вебка + Экран):
      split=2: вебка вырезается по долям региона и заполняет свою зону
      (increase + crop), экран заполняет вторую зону; vstack склеивает
      зоны в выбранном порядке, drawbox рисует линию на стыке.

    Размытый фон:
      split дублирует поток: одна копия растягивается на весь кадр и
      размывается (gblur), вторая вписывается целиком (decrease) и
      кладётся поверх по центру.

    Баннер:
      scale={ширина}:-2 задаёт ширину в % от 1080, высота считается
      автоматически и округляется до чётной (-2).
      format=rgba до scale сохраняет альфу PNG/WebM; colorkey=0x00FF00:0.15:0.08
      (режим green) или 0x000000:0.15:0.08 (black) убирает фон баннера;
      overlay=format=auto не сбрасывает прозрачность в чёрный.
      overlay позиционирует баннер по X по центру, по Y - сверху/снизу/центр
      с отступом offset_y.

    Субтитры:
      ass-фильтр вшивает ASS-субтитры поверх готового кадра (после баннера),
      поэтому текст не перекрывается баннером и не зависит от плеера.
      fontsdir передаёт libass папку с bundled-шрифтами (караоке-стиль).
    """
    parts: list[str] = []
    if crop_mode == "split" and split is not None:
        cx, cy, cw, ch = split.region
        h_cam, h_scr = split_heights(split.cam_pct)
        parts.append("[0:v]split=2[v_cam][v_scr]")
        parts.append(
            f"[v_cam]crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},"
            f"scale=1080:{h_cam}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{h_cam},setsar=1[cam]"
        )
        parts.append(
            f"[v_scr]scale=1080:{h_scr}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{h_scr},setsar=1[scr]"
        )
        top, bottom = ("cam", "scr") if split.cam_top else ("scr", "cam")
        chain = f"[{top}][{bottom}]vstack=inputs=2"
        if split.separator:
            h_top = h_cam if split.cam_top else h_scr
            chain += f",drawbox=x=0:y={h_top - 3}:w=1080:h=6:color={split.sep_color}:t=fill"
        parts.append(chain + "[base]")
    elif crop_mode == "auto" and crop_path:
        # Плавающее окно по лицам: crop с кусочно-линейными x/y-выражениями,
        # затем апскейл до 1080x1920 (lanczos мягче bilinear на лицах).
        x_expr, y_expr = reframe.crop_expressions(crop_path)
        cw, ch = int(crop_path["crop_w"]), int(crop_path["crop_h"])
        parts.append(
            f"[0:v]crop={cw}:{ch}:x='{x_expr}':y='{y_expr}',"
            f"scale=1080:1920:flags=lanczos,setsar=1[base]"
        )
    elif crop_mode == "blur" or crop_mode == "auto":
        parts.append("[0:v]split=2[bgsrc][fgsrc]")
        parts.append(
            "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,gblur=sigma=20,setsar=1[bg]"
        )
        parts.append(
            "[fgsrc]scale=1080:1920:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,setsar=1[fg]"
        )
        parts.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[base]")
    else:
        parts.append(
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,setsar=1[base]"
        )

    if banner is not None:
        banner_w = max(2, round(WIDTH * banner.scale_pct / 100))
        # rgba до scale: альфа PNG/WebM не сбрасывается в чёрный при конверсии.
        chain = "[1:v]format=rgba"
        if timed_plan is not None:
            # однократная вставка: таймстемпы баннера сдвигаются на момент старта
            chain += f",setpts=PTS-STARTPTS+{timed_plan[0]:.3f}/TB"
        chain += f",scale={banner_w}:-2"
        if banner.key_mode == "green":
            chain += ",colorkey=0x00FF00:0.15:0.08"
        elif banner.key_mode == "black":
            chain += ",colorkey=0x000000:0.15:0.08"
        offset = int(banner.offset_y)
        # top: отступ уважаем, но не опускаем баннер ниже линии y=460
        # (центр верхней размытой зоны) и не поднимаем в шапку соцсетей (0..220).
        y_expr = {
            "top": f"max(220\\,min({offset}\\,460-h/2))",
            "bottom": f"H-h-{offset}",
            "center": f"(H-h)/2{offset:+d}",
        }[banner.position]
        parts.append(f"{chain}[bn]")
        out_label = "[ov]" if subtitles else "[vout]"
        overlay = f"[base][bn]overlay=x=(W-w)/2:y={y_expr}:format=auto"
        if timed_plan is not None:
            # eof_action=pass: после конца баннера основное видео идёт дальше;
            # enable скрывает баннер до старта и после конца (без заморозки).
            overlay += (f":eof_action=pass:enable='between(t,{timed_plan[0]:.3f},"
                        f"{timed_plan[1]:.3f})'")
        parts.append(f"{overlay}{out_label}")
        last = "[ov]"
    else:
        last = "[base]"

    if subtitles:
        ass = f"{last}ass={_escape_filter_path(subtitles)}"
        if fonts_dir:
            ass += f":fontsdir={_escape_filter_path(fonts_dir)}"
        parts.append(f"{ass}[vout]")
    elif last == "[base]":
        parts.append("[base]null[vout]")
    return ";".join(parts)


def finalize_clip(staged: Path, out_path: Path) -> None:
    """Атомарная замена staged -> final; fallback shutil.move при разных дисках.

    WinError 17 (cross-drive replace) невозможен, пока staged лежит рядом
    с выходом, но если диски вдруг разойдутся - переносим копированием.
    """
    try:
        staged.replace(out_path)
    except OSError:
        shutil.move(str(staged), str(out_path))


def measure_loudness(ffmpeg: str, input_path, segment: Segment) -> dict | None:
    """Первый проход loudnorm: измеряем громкость фрагмента (-f null)."""
    try:
        proc = run_hidden(
            [ffmpeg, "-hide_banner", "-nostats",
             "-ss", f"{segment.start:.3f}", "-t", f"{segment.duration:.3f}",
             "-i", str(input_path), "-map", "0:a:0?",
             "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
             "-f", "null", "-"],
            capture_output=True, text=True, errors="replace",
            timeout=max(30.0, segment.duration * 2.5))
        text = proc.stderr or ""
        a, b = text.rfind("{"), text.rfind("}")
        if a == -1 or b <= a:
            return None
        data = json.loads(text[a:b + 1])
        keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        if not all(k in data for k in keys):
            return None
        values = [float(data[k]) for k in keys]
        if not all(math.isfinite(v) for v in values):
            return None
        if not -99.0 <= values[0] <= 0.0:
            return None
        return data
    except Exception:
        return None


def build_audio_filter(measured: dict | None, duration: float) -> str:
    """Второй проход loudnorm (linear) + короткие фейды от щелчков на стыках."""
    if measured:
        text = (
            "loudnorm=I=-14:TP=-1.5:LRA=11"
            f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
            f":offset={measured['target_offset']}:linear=true"
        )
    else:
        text = "loudnorm=I=-14:TP=-1.5:LRA=11"
    fade_out = max(0.0, duration - 0.06)
    return text + f",afade=t=in:st=0:d=0.03,afade=t=out:st={fade_out:.3f}:d=0.05"


def normalize_censor_intervals(
    intervals: list[tuple[float, float]] | None,
    duration: float,
    max_count: int = 25,
    merge_gap: float = 0.15,
) -> list[tuple[float, float]]:
    """Нормализует интервалы запикивания и при >25 интервалах укрупняет близкие."""
    if not intervals or duration <= 0:
        return []
    cleaned: list[list[float]] = []
    for raw_s, raw_e in intervals:
        s = max(0.0, float(raw_s))
        e = min(float(duration), float(raw_e))
        if e - s >= 0.02:
            cleaned.append([round(s, 3), round(e, 3)])
    if not cleaned:
        return []
    cleaned.sort(key=lambda x: (x[0], x[1]))

    def _merge_with_gap(items: list[list[float]], gap: float) -> list[list[float]]:
        out = [items[0][:]]
        for s, e in items[1:]:
            if s <= out[-1][1] + gap:
                out[-1][1] = max(out[-1][1], e)
            else:
                out.append([s, e])
        return out

    merged = _merge_with_gap(cleaned, 0.02)
    if len(merged) > max_count:
        merged = _merge_with_gap(merged, merge_gap)
    while len(merged) > max_count:
        # Если даже после merge_gap > 25 — сливаем пару с минимальным зазором.
        best_idx = min(range(len(merged) - 1), key=lambda i: merged[i + 1][0] - merged[i][1])
        merged[best_idx][1] = max(merged[best_idx][1], merged[best_idx + 1][1])
        merged.pop(best_idx + 1)
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def build_command(
    ffmpeg: str,
    input_path,
    segment: Segment,
    out_path,
    crop_mode: str,
    encoder: str,
    banner: BannerSettings | None = None,
    subtitles=None,
    audio_filter: str | None = None,
    fonts_dir=None,
    crop_path: dict | None = None,
    split: SplitSettings | None = None,
    timed_plan: tuple[float, float] | None = None,
    banner_has_audio: bool = False,
    duck_volume: float = 0.20,
    banner_audio_volume: float = 1.0,
    ffmpeg_threads: int = 0,
    ffmpeg_preset: str | None = None,
    censor_intervals: list[tuple[float, float]] | None = None,
) -> list[str]:
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats",
        # -ss/-t ДО -i: быстрый seek по ключевым кадрам, читается только нужный кусок.
        "-ss", f"{segment.start:.3f}",
        "-t", f"{segment.duration:.3f}",
        "-i", str(input_path),
    ]
    ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
    if not Path(ffprobe).is_file():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    if banner is not None:
        args += _banner_input_args(banner.path, ffprobe, loop=timed_plan is None)
    graph = build_filter_complex(crop_mode, banner, subtitles, fonts_dir,
                                 crop_path, split, timed_plan)
    mix_audio = timed_plan is not None and banner is not None and banner_has_audio
    cens_list = normalize_censor_intervals(censor_intervals, segment.duration)
    has_censor = bool(cens_list)
    if has_censor:
        main_af = audio_filter or build_audio_filter(None, segment.duration)
        mute_chain = ",".join(
            f"volume=enable='between(t,{s:.3f},{e:.3f})':volume=0" for s, e in cens_list
        )
        beep_expr = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in cens_list)
        cens_out = "[a_cens]" if mix_audio else "[a_out]"
        graph += (
            f";[0:a]{main_af},{mute_chain}[a_muted]"
            f";sine=frequency=1000:duration={segment.duration:.3f},"
            f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume=0.22,volume='if({beep_expr},1,0)':eval=frame[a_beep]"
            f";[a_muted][a_beep]amix=inputs=2:duration=first:normalize=0{cens_out}"
        )
    if mix_audio:
        # Основной звук (после loudnorm и возможного запикивания) приглушается на окне вставки,
        # озвучка баннера задерживается на старт и мешается без normalize.
        start_s, end_s = timed_plan
        start_ms = int(round(start_s * 1000))
        if has_censor:
            duck_src = f"[a_cens]{build_duck_filter(start_s, end_s, duck_volume)}[a_duck]"
        else:
            main_af = audio_filter or build_audio_filter(None, segment.duration)
            duck_src = f"[0:a]{main_af},{build_duck_filter(start_s, end_s, duck_volume)}[a_duck]"
        graph += (
            f";{duck_src}"
            f";[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={banner_audio_volume:.3f},loudnorm=I=-14:TP=-1.5:LRA=11,"
            f"adelay=delays={start_ms}:all=1[a_del]"
            f";[a_duck][a_del]amix=inputs=2:duration=first:dropout_transition=0:"
            f"normalize=0,alimiter=limit=0.95[a_out]"
        )
    args += [
        "-filter_complex", graph,
        "-map", "[vout]",
    ]
    if mix_audio or has_censor:
        args += ["-map", "[a_out]"]
    else:
        args += ["-map", "0:a?"]  # звук необязателен (может отсутствовать)
    args += ["-c:v", encoder]
    if encoder == "h264_nvenc":
        args += ["-preset", ffmpeg_preset or "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    elif encoder == "h264_qsv":
        args += ["-global_quality", "22", "-preset", ffmpeg_preset or "medium"]
    elif encoder == "h264_amf":
        args += ["-quality", ffmpeg_preset or "balanced", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]
    else:
        args += ["-preset", ffmpeg_preset or "veryfast", "-crf", "21"]
    if ffmpeg_threads > 0:
        args += ["-threads", str(ffmpeg_threads)]
    args += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    if audio_filter and not mix_audio and not has_censor:
        args += ["-af", audio_filter]
    args += [
        "-pix_fmt", "yuv420p",
        # Зацикленный баннер бесконечен: -t ограничивает выход длиной клипа.
        "-t", f"{segment.duration:.3f}",
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-y", str(out_path),
    ]
    return args


class Renderer:
    """Запускает FFmpeg и следит за прогрессом; cancel() убивает все процессы.

    Watchdog: если прогресс не двигается дольше max(180, duration*8) секунд,
    процесс считается зависшим и убивается (иначе отмена/сбой висели бы вечно).
    """

    def __init__(self) -> None:
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def cancel(self) -> None:
        with self._lock:
            for proc in list(self._procs):
                if proc.poll() is None:
                    proc.terminate()

    def render_clip(
        self,
        cmd: list[str],
        duration: float,
        progress: Callable[[float], None] | None = None,
        cancel_event=None,
        below_normal: bool = False,
    ) -> None:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **runtime.subprocess_hidden_kwargs(below_normal=below_normal),
        )
        with self._lock:
            self._procs.add(proc)
        last = time.monotonic()
        limit = max(180.0, duration * 8.0)
        stall: list[str] = []

        def watchdog() -> None:
            while proc.poll() is None:
                if time.monotonic() - last > limit:
                    stall.append(f"нет прогресса больше {limit:.0f} с")
                    proc.kill()
                    return
                time.sleep(2.0)

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        stderr_text = ""
        try:
            for line in proc.stdout:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    raise CancelledError("Рендер отменён пользователем")
                line = line.strip()
                if line.startswith("out_time_us="):
                    last = time.monotonic()
                    if progress:
                        value = line.split("=", 1)[1]
                        if value.isdigit():
                            progress(min(int(value) / 1_000_000 / duration, 1.0))
            proc.wait()
            if proc.stderr:
                stderr_text = proc.stderr.read()
        finally:
            with self._lock:
                self._procs.discard(proc)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            watcher.join(timeout=5)
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Рендер отменён пользователем")
        if stall:
            raise RuntimeError(f"Рендер остановлен: {stall[0]}")
        if proc.returncode != 0:
            raise RuntimeError(
                f"FFmpeg завершился с кодом {proc.returncode}:\n{stderr_text[-2000:]}"
            )


def render_clips(
    ffmpeg: str,
    input_path,
    segments: list[Segment],
    out_dir: Path,
    crop_mode: str,
    encoder: str,
    banner: BannerSettings | None = None,
    subtitle_paths: list[Path] | None = None,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    renderer: Renderer | None = None,
    on_clip_done: Callable[[int, Path], None] | None = None,
    workers: int = 2,
    fonts_dir=None,
    crop_paths: list[dict | None] | None = None,
    split: SplitSettings | None = None,
    clip_sources: list[Path] | None = None,
    banner_mode: str = "loop",
    timed_plans: list[tuple[float, float] | None] | None = None,
    banner_words: list[tuple[float, float]] | None = None,
    duck_volume: float = 0.20,
    banner_audio_volume: float = 1.0,
    ffmpeg_threads: int = 0,
    ffmpeg_preset: str | None = None,
    below_normal: bool = False,
    censor_intervals_list: list[list[tuple[float, float]]] | None = None,
) -> list[Path]:
    """Параллельный рендер клипов; готовые появляются по одному (on_clip_done).

    Ошибка клипа логируется и не валит остальные; если не вышел ни один -
    исключение с причиной. Результат возвращается в порядке таймкодов.
    clip_sources - свой файл на клип (экономный режим стрима: скачанные
    фрагменты); таймкоды сегментов тогда относительны начала фрагмента.
    banner_mode="timed": однократная вставка по плану (timed_plans или расчёт
    по banner_words в шкале исходника); None-план = клип без баннера.
    """
    renderer = renderer or Renderer()
    log = log or (lambda _msg: None)
    out_dir.mkdir(parents=True, exist_ok=True)
    banner_duration, banner_has_audio = 0.0, False
    plans: list[tuple[float, float] | None] = []
    if banner is not None and banner_mode == "timed":
        ffprobe = str(Path(ffmpeg).with_name("ffprobe.exe"))
        if not Path(ffprobe).is_file():
            ffprobe = shutil.which("ffprobe") or "ffprobe"
        banner_duration, banner_has_audio = probe_banner_media(ffprobe, banner.path)
        for segment in segments:
            if timed_plans is not None:
                plans.append(timed_plans[len(plans)])
                continue
            local_words = None
            if banner_words:
                local_words = [(w[0] - segment.start, w[1] - segment.start)
                               for w in banner_words
                               if w[0] < segment.end and w[1] > segment.start]
            window, reason = banner_timing.compute_timed_banner_window(
                segment.duration, banner_duration, local_words)
            if window is None:
                log(f"Клип {len(plans) + 1}: вставка пропущена ({reason})")
            plans.append(window)
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Рендер отменён пользователем")
    total = len(segments)
    results: dict[int, Path] = {}
    errors: list[str] = []
    state = {"done": 0, "cancelled": False}
    lock = threading.Lock()

    def work(index: int, segment: Segment) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Рендер отменён пользователем")
        out_path = out_dir / f"clip_{index + 1:03d}.mp4"
        log(
            f"Клип {index + 1}/{total}: {format_ts(segment.start)} - {format_ts(segment.end)} "
            f"({segment.duration:.1f} сек)"
        )
        source = Path(clip_sources[index]) if clip_sources else Path(input_path)
        path = crop_paths[index] if crop_paths else None
        if crop_mode == "auto" and crop_paths is None:
            path = reframe.build_crop_path(source, segment.start, segment.end, log=log)
        mode_i, path_i = resolve_crop_mode(crop_mode, path)
        if crop_mode == "auto" and mode_i != "auto":
            log(f"Клип {index + 1}: умный кроп откатился на '{mode_i}' (лиц нет или мало)")
        measured = measure_loudness(ffmpeg, source, segment)
        audio_filter = build_audio_filter(measured, segment.duration)
        banner_i = banner
        plan_i = None
        if banner is not None and banner_mode == "timed":
            plan_i = plans[index]
            if plan_i is None:
                banner_i = None  # вставка не помещается по правилам партнёрки
        # Staged-файл рядом с выходом: при сбое старый MP4 остаётся доступен.
        staged = out_dir / f".staged_{index + 1:03d}.mp4"

        def clip_progress(f: float) -> None:
            if progress:
                with lock:
                    done = state["done"]
                progress(min((done + f) / total, 1.0))

        def _attempt_render(enc_name: str, preset_name: str | None) -> None:
            cens_i = censor_intervals_list[index] if censor_intervals_list else None
            cmd = build_command(
                ffmpeg, source, segment, staged, mode_i, enc_name, banner_i,
                subtitles=subtitle_paths[index] if subtitle_paths else None,
                audio_filter=audio_filter, fonts_dir=fonts_dir, crop_path=path_i,
                split=split, timed_plan=plan_i, banner_has_audio=banner_has_audio,
                duck_volume=duck_volume, banner_audio_volume=banner_audio_volume,
                ffmpeg_threads=ffmpeg_threads, ffmpeg_preset=preset_name,
                censor_intervals=cens_i,
            )
            try:
                renderer.render_clip(
                    cmd, segment.duration, progress=clip_progress,
                    cancel_event=cancel_event, below_normal=below_normal,
                )
                if not staged.is_file() or staged.stat().st_size < 10000:
                    raise RuntimeError("FFmpeg вернул пустой или неполный файл")
            except BaseException:
                staged.unlink(missing_ok=True)
                raise

        try:
            try:
                _attempt_render(encoder, ffmpeg_preset)
            except CancelledError:
                raise
            except Exception as hw_exc:
                if encoder == "libx264":
                    raise
                log(
                    f"Клип {index + 1}: аппаратный энкодер {encoder} упал "
                    f"({str(hw_exc).splitlines()[-1][:120]}), повтор на libx264…"
                )
                _attempt_render("libx264", None)
            finalize_clip(staged, out_path)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        with lock:
            results[index] = out_path
            state["done"] += 1
            done = state["done"]
        log(f"Готово: {out_path.name} ({done}/{total})")
        if on_clip_done:
            on_clip_done(index, out_path)
        if progress:
            progress(done / total)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, total))) as pool:
        futures = [pool.submit(work, i, s) for i, s in enumerate(segments)]
        for future in as_completed(futures):
            try:
                future.result()
            except CancelledError:
                with lock:
                    state["cancelled"] = True
                renderer.cancel()
            except Exception as exc:
                with lock:
                    errors.append(str(exc))
                log(f"Клип не удался: {str(exc)[:300]}")
    if state["cancelled"] or (cancel_event is not None and cancel_event.is_set()):
        raise CancelledError("Рендер отменён пользователем")
    if not results:
        raise RuntimeError("Не удалось отрендерить ни одного клипа: "
                           + (errors[0][:300] if errors else "пустой список"))
    return [results[i] for i in sorted(results)]
