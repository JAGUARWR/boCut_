"""Headless-пайплайн нарезки: общий для десктопного UI и Telegram-бота.

Этапы: загрузка (или экономный VOD: звук -> фрагменты) -> Whisper ->
поиск моментов (локальный скоринг / Qwen / гибрид) -> привязка к целым
предложениям -> субтитры (фразы/караоке + ИИ-правка) -> потоковый рендер.

UI и бот передают сюда только JobConfig и колбэки; никакой логики нарезки
в интерфейсах не остаётся.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core import ai, local_analyze, paths, splitter
from core.downloader import download_audio, download_sections, download_video
from core.processor import (BannerSettings, Renderer, SplitSettings, render_clips,
                             split_heights)
from core.transcriber import (build_karaoke_cues, group_words, phrases_to_events,
                              transcribe_words, write_ass_events, write_ass_hook,
                              write_ass_karaoke)
from utils.system_check import PROJECT_ROOT


@dataclass
class JobConfig:
    src: str
    mode: str = "local"                 # duration | timecodes | loudness | local | ai
    clip_len: float = 45.0
    timecodes: str = ""
    crop_mode: str = "center"           # center | blur | auto | split
    banner: BannerSettings | None = None
    out_dir: Path = paths.OUTPUT_DIR
    subs_enabled: bool = False
    sub_model: str = "small"
    sub_lang: str | None = None
    ai_count: int = 5
    hybrid: bool = True
    ai_subs_mode: str = "Выкл"          # Выкл | Улучшение стиля | Коррекция ошибок
    glossary: str = ""
    sub_style: str = "Фразы"            # Фразы | Караоке
    sub_accent: str = "Жёлтый"
    sub_caps: bool = True
    sub_font: str | None = None
    sub_size: int | None = None
    sub_margin_v: int | None = None
    hook_enabled: bool = False
    hook_text: str = ""
    hook_size: int = 64
    hook_color: str = "#FFFFFF"
    hook_y: int = 220
    source_mode: str = "video"          # video | stream (экономный VOD)
    split: SplitSettings | None = None
    auto_detect_webcam: bool = False    # автопоиск вебки до рендера в режиме split
    banner_mode: str = "loop"           # loop | timed (вставка с озвучкой)
    banner_min_clip_sec: float = 20.0
    banner_window_start: float = 10.0
    banner_window_end: float = 20.0
    banner_tolerance: float = 1.0
    banner_tail_guard: float = 3.0
    banner_duck_volume: float = 0.20
    banner_audio_volume: float = 1.0
    ffmpeg: str = ""
    ffprobe: str = ""
    encoder: str = "libx264"
    performance_mode: str = "auto"      # auto | balanced | quiet | max
    ffmpeg_threads: int = 0
    ffmpeg_preset: str | None = None
    below_normal: bool = False
    render_workers: int = 2
    whisper_device: str = "cpu"
    whisper_compute: str = "int8"
    whisper_threads: int = 0
    ram_warning: str = ""

    @property
    def is_url(self) -> bool:
        return self.src.lower().startswith(("http://", "https://"))


@dataclass
class JobResult:
    paths: list[Path]
    metas: list[dict]        # по клипу: index/start/end/duration/title/score
    temp_files: list[Path]   # скачанные исходники/аудио/фрагменты для очистки
    duration: float


def run_job(
    config: JobConfig,
    on_progress: Callable[[str, float | None], None] | None = None,
    on_clip_done: Callable[[dict, Path], None] | None = None,
    cancel_event=None,
    log: Callable[[str], None] | None = None,
    renderer: Renderer | None = None,
    on_plan_ready: Callable[[Path, list[dict], list, list, list[Path] | None], None] | None = None,
    on_webcam_detected: Callable[[tuple[float, float, float, float]], None] | None = None,
) -> JobResult:
    """on_progress(stage, fraction): fraction None = неопределённый прогресс.

    on_clip_done(meta, path) вызывается из потока рендера по мере готовности.
    """
    log = log or (lambda _msg: None)
    on_progress = on_progress or (lambda _stage, _fraction: None)
    temp_files: list[Path] = []
    log(
        f"Профиль [{config.performance_mode}]: видео={config.encoder}"
        + (f" (-threads {config.ffmpeg_threads})" if config.ffmpeg_threads > 0 else "")
        + f", речь={config.whisper_device}/{config.whisper_compute}"
    )
    ffmpeg_dir = Path(config.ffmpeg).parent
    src = config.src

    if config.is_url and config.source_mode == "stream":
        # Экономный VOD-пайплайн: шаг 1 - только звук для анализа.
        on_progress("Скачивание аудио…", 0.02)
        video_path = download_audio(
            src, paths.TEMP_DIR, ffmpeg_dir,
            log=log, cancel_event=cancel_event,
            status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.18),
        )
        temp_files.append(video_path)
        log(f"Аудио стрима сохранено: {video_path}")
    elif config.is_url:
        on_progress("Скачивание видео…", 0.02)
        video_path = download_video(
            src, paths.TEMP_DIR, ffmpeg_dir,
            log=log, cancel_event=cancel_event,
            status_cb=lambda msg, frac: on_progress(msg, 0.02 + (frac or 0.0) * 0.18),
        )
        temp_files.append(video_path)
        log(f"Видео сохранено: {video_path}")
    else:
        video_path = Path(src)

    on_progress("Анализ видео…", 0.2)
    duration = splitter.probe_duration(config.ffprobe, video_path)

    cfg = ai.load_config()
    events = None
    words = None
    if config.subs_enabled or config.mode in ("ai", "local"):
        if config.ram_warning and config.sub_model == "large-v3":
            log(f"⚠️ {config.ram_warning} Модель large-v3 может вызвать нехватку памяти.")
        on_progress("Транскрибация речи…", 0.25)
        words = transcribe_words(
            video_path, config.sub_model, config.sub_lang,
            log=log, cancel_event=cancel_event, duration=duration,
            progress=lambda msg, f: on_progress(msg, 0.25 + f * 0.25),
            device=config.whisper_device,
            compute_type=config.whisper_compute,
            cpu_threads=config.whisper_threads,
        )
        events = phrases_to_events(group_words(words))

    titles: list[tuple[str, float | None]] = []
    if config.mode == "duration":
        segments = splitter.equal_segments(duration, config.clip_len)
    elif config.mode == "timecodes":
        segments = splitter.parse_timecodes(config.timecodes)
        beyond = [s for s in segments if s.end > duration + 0.5]
        if beyond:
            raise ValueError(
                f"таймкоды выходят за пределы видео ({splitter.format_ts(duration)})")
    elif config.mode == "loudness":
        log("Поиск пауз по громкости (silencedetect)…")
        segments = splitter.loudness_segments(
            config.ffmpeg, config.ffprobe, video_path, config.clip_len)
    elif config.mode == "local":
        if not words:
            raise ValueError("В видео не распознана речь - локальный скоринг невозможен")
        on_progress("Локальный скоринг моментов…", 0.5)
        candidates = local_analyze.find_local(
            words, duration, count=config.ai_count, media=video_path,
            log=log, cancel_event=cancel_event)
        if not candidates:
            raise ValueError("Не нашлось связных фрагментов. Попробуйте режим по длительности.")
        for c in candidates:
            log(f"Локальный: {splitter.format_ts(c.start)} - "
                f"{splitter.format_ts(c.end)} score={c.score:.2f} {c.title}")
        segments = [c.segment for c in candidates]
        titles = [(c.title, c.score) for c in candidates]
    else:
        if not events:
            raise ValueError("В видео не распознана речь - ИИ-хайлайты невозможны")
        if config.hybrid:
            on_progress("Локальный отбор кандидатов…", 0.5)
            candidates = local_analyze.find_local(
                words, duration, count=max(config.ai_count * 2, config.ai_count + 3),
                media=video_path, log=log, cancel_event=cancel_event)
            if candidates:
                picked = ai.select_highlights(candidates, config.ai_count, cfg,
                                              log=log, cancel_event=cancel_event)
                segments = [c.segment for c in picked]
                titles = [(c.title, c.score) for c in picked]
            else:
                log("Локальных кандидатов нет - ИИ ищет по расшифровке")
                segments = ai.find_highlights(events, config.ai_count, duration, cfg,
                                              log=log, cancel_event=cancel_event)
        else:
            on_progress("ИИ ищет хайлайты…", 0.5)
            segments = ai.find_highlights(events, config.ai_count, duration, cfg,
                                          log=log, cancel_event=cancel_event)
    if words and config.mode in ("local", "ai"):
        # Свободные таймкоды ИИ и края окон приводим к целым предложениям:
        # старт с запасом, конец с хвостом после мысли.
        sents = local_analyze.build_sentences(words)
        segments = [
            splitter.Segment(*local_analyze.snap_to_sentences(
                s.start, s.end, sents, duration))
            for s in segments
        ]
    log(f"Длительность: {splitter.format_ts(duration)}, клипов: {len(segments)}")

    def excerpt(seg) -> str:
        if not words:
            return ""
        return " ".join(w.text for w in words
                        if w.start < seg.end and w.end > seg.start)[:1500]

    metas = [
        {"index": i, "start": s.start, "end": s.end, "duration": s.duration,
         "title": titles[i][0] if i < len(titles) else "",
         "score": titles[i][1] if i < len(titles) else None,
         "text": excerpt(s)}
        for i, s in enumerate(segments)
    ]

    timed_plans = None
    if config.banner is not None and config.banner_mode == "timed":
        # Планы в шкале клипа: считаем до ремапа стрим-фрагментов (длина та же).
        from core import banner_timing, processor
        ffprobe = config.ffprobe or str(Path(config.ffmpeg).with_name("ffprobe.exe"))
        banner_duration, _has_audio = processor.probe_banner_media(ffprobe, config.banner.path)
        timed_plans = []
        for i, s in enumerate(segments):
            local_words = None
            if words:
                local_words = [(w.start - s.start, w.end - s.start) for w in words
                               if w.start < s.end and w.end > s.start]
            window, reason = banner_timing.compute_timed_banner_window(
                s.duration, banner_duration, local_words,
                min_clip=config.banner_min_clip_sec,
                window_start=config.banner_window_start,
                window_end=config.banner_window_end,
                tolerance=config.banner_tolerance,
                tail_guard=config.banner_tail_guard)
            metas[i]["banner_window"] = window
            metas[i]["banner_reason"] = reason
            if window is None:
                log(f"Клип {i + 1}: вставка баннера пропущена ({reason})")
            else:
                log(f"Клип {i + 1}: вставка баннера {window[0]:.1f}-{window[1]:.1f} с")
            timed_plans.append(window)

    subtitle_paths = None
    fonts_dir = None
    # В сплите с вебкой снизу текст поднимаем над стыком зон,
    # иначе safe zone соцсетей попадает прямо на лицо стримера.
    if config.sub_margin_v is not None:
        margin_v = int(config.sub_margin_v)
    else:
        margin_v = 400
        if config.split is not None and not config.split.cam_top:
            _, h_scr = split_heights(config.split.cam_pct)
            margin_v = 1920 - h_scr + 30
    hook_cfg = (
        {"enabled": True, "text": config.hook_text, "size": config.hook_size,
         "color": config.hook_color, "y": config.hook_y}
        if config.hook_enabled and config.hook_text.strip() else None
    )
    if config.subs_enabled and words:
        subs_dir = paths.TEMP_DIR / "subs"

        def fix_texts(texts: list[str]) -> list[str]:
            on_progress("ИИ обрабатывает субтитры…", 0.6)
            if config.ai_subs_mode == "Коррекция ошибок":
                return ai.correct_texts(texts, cfg, log=log,
                                        cancel_event=cancel_event, glossary=config.glossary)
            return ai.improve_texts(texts, cfg, log=log, cancel_event=cancel_event)

        if config.sub_style == "Караоке":
            karaoke_font = config.sub_font or "Montserrat ExtraBold"
            if karaoke_font == "Montserrat ExtraBold":
                fonts_dir = PROJECT_ROOT / "assets" / "fonts"
            subtitle_paths = []
            for i, s in enumerate(segments):
                cues = build_karaoke_cues(words, s.start, s.end)
                if config.ai_subs_mode != "Выкл" and cues:
                    texts = [" ".join(w["word"] for w in c["words"]) for c in cues]
                    for c, fixed in zip(cues, fix_texts(texts)):
                        # тайминги \k сохраняем только при том же числе слов
                        if len(fixed.split()) == len(c["words"]):
                            for w, tok in zip(c["words"], fixed.split()):
                                w["word"] = tok
                subtitle_paths.append(write_ass_karaoke(
                    cues, subs_dir / f"sub_{i + 1:03d}.ass",
                    accent=config.sub_accent, uppercase=config.sub_caps,
                    size=int(config.sub_size or 96),
                    margin_v=margin_v, font_name=karaoke_font,
                    hook=hook_cfg, clip_duration=s.duration))
        else:
            phrases_font = config.sub_font or "Arial"
            if phrases_font == "Montserrat ExtraBold":
                fonts_dir = PROJECT_ROOT / "assets" / "fonts"
            if config.ai_subs_mode != "Выкл" and events:
                texts = fix_texts([t for _, _, t in events])
                events = [(s, e, t) for (s, e, _), t in zip(events, texts)]
            subtitle_paths = [
                write_ass_events(events, s.start, s.end,
                                 subs_dir / f"sub_{i + 1:03d}.ass",
                                 margin_v=margin_v, font_name=phrases_font,
                                 font_size=int(config.sub_size or 72), hook=hook_cfg)
                for i, s in enumerate(segments)
            ]
        log(f"Субтитры ({config.sub_style}) подготовлены для {len(subtitle_paths)} клип(ов)")
    elif hook_cfg is not None:
        subs_dir = paths.TEMP_DIR / "subs"
        hook_font = config.sub_font or "Montserrat ExtraBold"
        if hook_font == "Montserrat ExtraBold":
            fonts_dir = PROJECT_ROOT / "assets" / "fonts"
        subtitle_paths = [
            write_ass_hook(s.duration, subs_dir / f"sub_{i + 1:03d}.ass",
                           hook=hook_cfg, font_name=hook_font)
            for i, s in enumerate(segments)
        ]
    elif config.subs_enabled:
        log("Речь не распознана - субтитры пропущены")

    clip_sources = None
    if config.is_url and config.source_mode == "stream":
        # Шаг 2: видео только фрагментами ±2 с вокруг выбранных клипов.
        # Субтитры уже собраны по исходной шкале; дальше таймкоды клипов
        # становятся относительными начала своего фрагмента.
        on_progress("Скачивание фрагментов видео…", 0.65)
        ranges = [(max(0.0, s.start - 2.0), min(duration, s.end + 2.0))
                  for s in segments]
        clip_sources = download_sections(
            src, paths.TEMP_DIR, ffmpeg_dir, ranges,
            log=log, cancel_event=cancel_event,
            status_cb=lambda msg, frac: on_progress(msg, 0.65 + (frac or 0.0) * 0.15),
        )
        temp_files.extend(clip_sources)
        segments = [splitter.Segment(s.start - r[0], s.end - r[0])
                    for s, r in zip(segments, ranges)]
        log(f"Фрагменты скачаны: {len(clip_sources)} шт. (экономный режим)")

    if config.crop_mode == "split" and config.split is not None and config.auto_detect_webcam:
        probe_src = clip_sources[0] if clip_sources else video_path
        if probe_src is not None and Path(probe_src).is_file():
            on_progress("Поиск веб-камеры на кадре…", 0.78)
            try:
                from core import webcam_detect

                frames = webcam_detect.grab_probe_frames(
                    probe_src, count=4, ffmpeg_location=ffmpeg_dir, log=log
                )
                det = webcam_detect.detect_webcam_with_fallback(frames, log=log) if frames else None
                if det:
                    reg = (float(det["cx"]), float(det["cy"]), float(det["cw"]), float(det["ch"]))
                    config.split = SplitSettings(
                        region=reg,
                        cam_top=config.split.cam_top,
                        cam_pct=config.split.cam_pct,
                        separator=config.split.separator,
                        sep_color=config.split.sep_color,
                    )
                    log(
                        f"Авто-вебка до рендера ({det.get('source', 'local')}): "
                        f"x={reg[0]:.2f} y={reg[1]:.2f} w={reg[2]:.2f} h={reg[3]:.2f}"
                    )
                    if on_webcam_detected:
                        on_webcam_detected(reg)
                else:
                    log("Авто-вебка до рендера не найдена — использую выбранную область")
            except Exception as exc:
                log(f"Не удалось автоматически определить вебку до рендера: {exc}")

    if on_plan_ready:
        on_plan_ready(video_path, metas, words or [], segments, clip_sources)

    on_progress("Рендер клипов…", 0.8)
    results = render_clips(
        config.ffmpeg,
        video_path,
        segments,
        config.out_dir,
        config.crop_mode,
        config.encoder,
        banner=config.banner,
        subtitle_paths=subtitle_paths,
        progress=lambda f: on_progress(f"Рендер клипов… {f:.0%}", 0.8 + f * 0.2),
        log=log,
        cancel_event=cancel_event,
        renderer=renderer,
        on_clip_done=(lambda i, p: on_clip_done(metas[i], p)) if on_clip_done else None,
        fonts_dir=fonts_dir,
        split=config.split,
        clip_sources=clip_sources,
        banner_mode=config.banner_mode,
        timed_plans=timed_plans,
        duck_volume=config.banner_duck_volume,
        banner_audio_volume=config.banner_audio_volume,
        workers=config.render_workers,
        ffmpeg_threads=config.ffmpeg_threads,
        ffmpeg_preset=config.ffmpeg_preset,
        below_normal=config.below_normal,
    )
    return JobResult(paths=results, metas=metas, temp_files=temp_files, duration=duration)
