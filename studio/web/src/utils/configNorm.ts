import type { StudioConfig } from "../types";

export function safeNum(val: unknown, fallback: number): number {
  if (val === null || val === undefined || val === "") return fallback;
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

/** #RGB / #RRGGBB -> #RRGGBB; битая строка -> fallback. */
export function normalizeHexColor(value: unknown, fallback: string): string {
  const text = String(value ?? "").trim().replace(/^#/, "");
  if (/^[0-9a-fA-F]{3}$/.test(text)) {
    return `#${text.split("").map((c) => c + c).join("").toUpperCase()}`;
  }
  if (/^[0-9a-fA-F]{6}$/.test(text)) return `#${text.toUpperCase()}`;
  return fallback;
}

/** CSS-тень-обводка субтитров выбранным цветом (совпадает с ASS OutlineColour). */
export function subtitleOutlineShadow(
  enabled: boolean,
  outlineColor: unknown,
  scale = 1
): string | undefined {
  if (!enabled) return undefined;
  const color = normalizeHexColor(outlineColor, "#000000");
  const k = Math.max(0.6, Math.min(2.5, Number(scale) || 1));
  const px = (v: number) => `${(v * k).toFixed(2)}px`;
  return [
    `-${px(1)} -${px(1)} 0 ${color}`,
    `${px(1)} -${px(1)} 0 ${color}`,
    `-${px(1)} ${px(1)} 0 ${color}`,
    `${px(1)} ${px(1)} 0 ${color}`,
    `0 ${px(2)} ${px(3)} rgba(0,0,0,0.55)`,
  ].join(", ");
}

export const DEFAULT_STUDIO_CONFIG: StudioConfig = {
  mode: "local",
  search_engine: "smart",
  smart_fill_mode: "strict",
  clip_len: 45,
  timecodes: "00:01:10-00:01:55\n00:03:00-00:03:45",
  range_start: "",
  range_end: "",
  ai_count: 5,
  hybrid: true,
  crop_mode: "blur",
  cam_top: true,
  cam_pct: 35,
  webcam_region: [0.69, 0.66, 0.3, 0.33],
  screen_region: null,
  webcam_locked: false,
  separator: false,
  sep_color: "white",
  retention_enabled: false,
  retention_preset: "",
  retention_video: "",
  retention_videos: [],
  retention_height_pct: 50,
  retention_random_start: false,
  randomize_style_per_clip: false,
  uniquify_mode: "off",
  audio_stream_index: null,
  music_file: null,
  music_volume: 0.25,
  music_fade_out: true,
  movie_autocrop: true,
  movie_split_mode: "parts",
  movie_part_len: 75,
  movie_start_min: 0,
  movie_start_part: 1,
  movie_part_badge: false,
  part_badge_enabled: false,
  part_badge_y: 140,
  part_badge_x_align: "center",
  part_badge_x: null,
  part_badge_prefix: "Часть",
  part_start_number: 1,
  source_mode: "video",
  sub_model: "auto",
  sub_lang: null,
  ai_subs_mode: "Выкл",
  glossary: "",
  sub_style: "Караоке",
  sub_accent: "Жёлтый",
  sub_color: "#FFFFFF",
  sub_accent_color: "",
  sub_outline_color: "#000000",
  sub_outline_enabled: true,
  sub_outline_width: 5,
  sub_highlight_enabled: true,
  sub_caps: true,
  sub_font: "Montserrat ExtraBold",
  sub_size: 96,
  sub_margin_v: 400,
  subtitle_y_pct: null,
  overlay_image_path: null,
  overlay_x: 0.5,
  overlay_y: 0.65,
  overlay_scale: 0.65,
  overlay_start: null,
  overlay_end: null,
  banner_file: "",
  banner_mode: "loop",
  banner_y: 320,
  banner_scale: 60,
  banner_key_mode: "off",
  banner_bg_mode: "none",
  banner_key_similarity: 0.2,
  banner_key_blend: 0.08,
  banner_pause_video: null,
  banner_pause_at_sec: null,
  banner_duck: 0.2,
  hook_enabled: false,
  hook_text: "",
  hook_size: 64,
  hook_color: "#FFFFFF",
  hook_y: 220,
  hook_x_pct: 50,
  hook_y_pct: 20,
  hook_font_size: 58,
  hook_font_name: "Montserrat ExtraBold",
  hook_text_color: "#FFFFFF",
  hook_bg_style: "dark_box",
  hook_bg_color: "#000000",
  hook_bg_opacity: 0.75,
  hook_outline_width: 3,
  hook_duration_sec: 3.5,
  hook_max_width_pct: 84,
  hook_uppercase: false,
  hf_enabled: true,
  hf_subtitle_style: "pop",
  hf_hook_style: "punch",
  hf_ai_overlays: false,
  hf_progress_bar: false,
  hf_overlay_events: null,
  hf_sfx_enabled: true,
  hf_sfx_volume: 0.2,
  max_quality: "1080p",
  auto_vod_minutes: 25,
  render_workers: 2,
  max_clips: null,
};

/** Режимы кадра, в которых залипалка имеет смысл (совпадает с core.processor). */
export const RETENTION_CAPABLE_MODES: ReadonlyArray<StudioConfig["crop_mode"]> = [
  "full_retention",
  "split",
  "webcam_retention",
];

export function isRetentionMode(mode: unknown): boolean {
  return RETENTION_CAPABLE_MODES.includes(String(mode) as StudioConfig["crop_mode"]);
}

/** Полный сброс залипалки: пресет, одиночный файл, мультивыбор и флаг. */
export const EMPTY_RETENTION: Pick<
  StudioConfig,
  "retention_enabled" | "retention_preset" | "retention_video" | "retention_videos"
> = {
  retention_enabled: false,
  retention_preset: "",
  retention_video: "",
  retention_videos: [],
};

const CROP_MODE_LABELS: Record<string, string> = {
  auto: "Умный кроп",
  blur: "Размытый фон",
  center: "Центр кадра",
  split: "Вебка + экран",
  full_retention: "Весь кадр + залипалка",
  webcam_retention: "Вебка + залипалка",
  webcam_blur: "Вебка по центру, блюр",
};

export function cropModeLabel(mode: unknown): string {
  return CROP_MODE_LABELS[String(mode || "")] || "Не выбрано";
}

export function uniquifyLabel(mode: unknown): string {
  if (mode === "light") return "Лёгкая (авто-зум)";
  if (mode === "light_no_zoom") return "Лёгкая (без зума)";
  return "Выкл";
}

/** Короткая человеческая сводка залипалки для чипов на главном экране. */
export function retentionSummary(cfg: Partial<StudioConfig> | null | undefined): string {
  if (!cfg || cfg.retention_enabled === false) return "Выкл";
  if (!hasRetentionSelection(cfg)) return "Не выбран";
  const videos = Array.isArray(cfg.retention_videos) ? cfg.retention_videos.length : 0;
  if (videos > 0) return `${videos} ${videos === 1 ? "ролик" : videos < 5 ? "ролика" : "роликов"}`;
  return "Включена";
}

/** Есть ли реально выбранная залипалка (без учёта legacy-"random"). */
export function hasRetentionSelection(
  cfg: Partial<StudioConfig> | null | undefined
): boolean {
  if (!cfg || cfg.retention_enabled === false) return false;
  const videos = Array.isArray(cfg.retention_videos)
    ? cfg.retention_videos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const single = typeof cfg.retention_video === "string" ? cfg.retention_video.trim() : "";
  return Boolean(
    videos.length > 0 || (cfg.retention_preset || "").trim() || (single && single !== "random")
  );
}

/**
 * Поля залипалки из конфига пресета. Пресет без залипалки обязан её гасить,
 * а не наследовать выбор из предыдущего пресета.
 */
export function retentionPatchFromPreset(
  presetConfig: Partial<StudioConfig> | null | undefined
): Pick<
  StudioConfig,
  "retention_enabled" | "retention_preset" | "retention_video" | "retention_videos"
> {
  const cfg = presetConfig || {};
  const videos = Array.isArray(cfg.retention_videos)
    ? cfg.retention_videos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const preset = typeof cfg.retention_preset === "string" ? cfg.retention_preset.trim() : "";
  const single = typeof cfg.retention_video === "string" ? cfg.retention_video.trim() : "";
  const selected =
    cfg.retention_enabled !== false &&
    (videos.length > 0 || Boolean(preset) || Boolean(single && single !== "random"));
  if (!selected) return { ...EMPTY_RETENTION };
  return {
    retention_enabled: true,
    retention_preset: preset,
    retention_video: single || "random",
    retention_videos: videos,
  };
}

export const WEB_HEIGHT = 1920;
export const WEBCAM_BLUR_FG_HEIGHT = 1200;
export const WEBCAM_SAFE_GAP = 16;

export function splitHeights(camPct: unknown): [number, number] {
  const pct = Math.max(25, Math.min(50, safeNum(camPct, 35)));
  const hCam = Math.max(2, Math.min(WEB_HEIGHT - 2, Math.round((WEB_HEIGHT * pct) / 100 / 2) * 2));
  return [hCam, WEB_HEIGHT - hCam];
}

export interface WebcamLayoutZones {
  webcam: [number, number] | null;
  subtitleZone: [number, number];
}

export function webcamLayoutZones(
  cropMode: unknown,
  camPct: unknown,
  webcamLocked: boolean,
  hasRetention: boolean
): WebcamLayoutZones {
  const mode = String(cropMode || "");
  let webcam: [number, number] | null = null;
  if (mode === "webcam_retention" && hasRetention) {
    if (webcamLocked) {
      const [hCam] = splitHeights(camPct);
      webcam = [0, hCam];
    }
  } else if (mode === "webcam_blur" || (mode === "webcam_retention" && !hasRetention)) {
    if (webcamLocked) {
      const top = Math.floor((WEB_HEIGHT - WEBCAM_BLUR_FG_HEIGHT) / 2);
      webcam = [top, top + WEBCAM_BLUR_FG_HEIGHT];
    }
  }
  if (!webcam) return { webcam: null, subtitleZone: [0, WEB_HEIGHT] };
  const top = webcam[0];
  return {
    webcam,
    subtitleZone: top <= 0 ? [webcam[1], WEB_HEIGHT] : [webcam[1], WEB_HEIGHT],
  };
}

export function estimateTextBlockHeight(fontSize: unknown, lines = 2): number {
  const size = Math.max(12, Math.round(safeNum(fontSize, 72)));
  return Math.round(size * 1.25 * Math.max(1, lines));
}

export function safeSubtitleMarginV(
  cropMode: unknown,
  baseMarginV: number,
  opts: { camPct?: unknown; webcamLocked: boolean; hasRetention: boolean; fontSize?: unknown }
): number {
  const base = Math.max(40, Math.min(1800, Math.round(safeNum(baseMarginV, 400))));
  const zones = webcamLayoutZones(cropMode, opts.camPct, opts.webcamLocked, opts.hasRetention);
  if (!zones.webcam) return base;
  const webcam = zones.webcam;
  const freeH = WEB_HEIGHT - webcam[1];
  if (freeH <= 0) return base;
  const blockH = estimateTextBlockHeight(opts.fontSize, 2);
  const safeMax = Math.max(40, freeH - blockH - WEBCAM_SAFE_GAP);
  return Math.max(40, Math.min(base, safeMax));
}

export function safeHookYPct(
  cropMode: unknown,
  currentYPct: number,
  opts: { camPct?: unknown; webcamLocked: boolean; hasRetention: boolean; hookFontSize?: unknown }
): number {
  const zones = webcamLayoutZones(cropMode, opts.camPct, opts.webcamLocked, opts.hasRetention);
  const yPct = Math.max(8, Math.min(88, safeNum(currentYPct, 20)));
  if (!zones.webcam) return yPct;
  const [top, bottom] = zones.webcam;
  const y = (yPct / 100) * WEB_HEIGHT;
  const half = estimateTextBlockHeight(opts.hookFontSize, 3) / 2;
  const gap = WEBCAM_SAFE_GAP;
  if (y + half <= top - gap || y - half >= bottom + gap) return yPct;
  const candidates: number[] = [];
  const above = top - gap - half;
  const below = bottom + gap + half;
  if (above - half >= gap) candidates.push(above);
  if (below + half <= WEB_HEIGHT - gap) candidates.push(below);
  if (!candidates.length) return yPct;
  const chosen = candidates.reduce((best, cur) => (Math.abs(cur - y) < Math.abs(best - y) ? cur : best));
  return Math.max(8, Math.min(88, (chosen / WEB_HEIGHT) * 100));
}

export function hasRetentionSource(cfg: Partial<StudioConfig> | null | undefined): boolean {
  if (!cfg || cfg.retention_enabled === false) return false;
  const videos = Array.isArray(cfg.retention_videos)
    ? cfg.retention_videos.filter((x): x is string => typeof x === "string" && x.trim().length > 0)
    : [];
  const preset = typeof cfg.retention_preset === "string" ? cfg.retention_preset.trim() : "";
  const single = typeof cfg.retention_video === "string" ? cfg.retention_video.trim() : "";
  return Boolean(videos.length > 0 || preset || (single && single !== "random"));
}

export function retentionValidationError(cfg: Partial<StudioConfig> | null | undefined): string | null {
  const mode = String(cfg?.crop_mode || "");
  if (mode !== "webcam_retention" && mode !== "full_retention") return null;
  // Для full_retention сервер при включённой залипалке сам подставляет
  // встроенный стиль по умолчанию, поэтому пустой выбор допустим.
  if (mode === "full_retention" && cfg?.retention_enabled !== false) return null;
  if (!hasRetentionSource(cfg)) {
    return mode === "webcam_retention"
      ? "Режим «Вебка + залипалка» требует выбрать готовый стиль или загрузить ролик залипалки."
      : "Режим «Весь кадр + залипалка» требует выбрать готовый стиль или загрузить ролик залипалки.";
  }
  return null;
}

export function normalizeStudioConfig(raw?: Partial<StudioConfig> | null): StudioConfig {
  const src = raw && typeof raw === "object" ? raw : {};
  const merged = { ...DEFAULT_STUDIO_CONFIG, ...src } as StudioConfig;

  const rawRegion = Array.isArray(src.webcam_region) && src.webcam_region.length === 4
    ? src.webcam_region
    : DEFAULT_STUDIO_CONFIG.webcam_region;
  const rawScreenRegion =
    Array.isArray(merged.screen_region) && merged.screen_region.length === 4
      ? merged.screen_region
      : null;
  let screenRegion: [number, number, number, number] | null = null;
  if (rawScreenRegion) {
    const sx = Math.max(0, Math.min(1, safeNum(rawScreenRegion[0], 0)));
    const sy = Math.max(0, Math.min(1, safeNum(rawScreenRegion[1], 0)));
    const sw = Math.max(0, Math.min(1 - sx, safeNum(rawScreenRegion[2], 1)));
    const sh = Math.max(0, Math.min(1 - sy, safeNum(rawScreenRegion[3], 1)));
    if (sw >= 0.02 && sh >= 0.02) {
      screenRegion = [
        Math.round(sx * 10000) / 10000,
        Math.round(sy * 10000) / 10000,
        Math.round(sw * 10000) / 10000,
        Math.round(sh * 10000) / 10000,
      ];
    }
  }

  // Залипалка: явный false уважаем даже в webcam_retention; без явного флага
  // включаем только для webcam_retention (как и раньше).
  const retentionEnabled =
    src.retention_enabled === false
      ? false
      : src.retention_enabled === true
        ? true
        : merged.crop_mode === "webcam_retention";
  let retentionVideos = Array.isArray(src.retention_videos)
    ? src.retention_videos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  let retentionPreset = typeof merged.retention_preset === "string" ? merged.retention_preset : "";
  const retentionVideo = typeof merged.retention_video === "string" ? merged.retention_video : "random";
  const hasExplicitRetentionSource = Boolean(
    retentionVideos.length > 0 ||
      retentionPreset.trim() ||
      (retentionVideo.trim() && retentionVideo.trim() !== "random")
  );
  if (retentionEnabled && merged.crop_mode === "full_retention" && !hasExplicitRetentionSource) {
    // Зеркалим серверный DEFAULT_RETENTION_PRESET: пустой выбор в full_retention
    // получает встроенный стиль по умолчанию.
    retentionPreset = "ring_escape";
    retentionVideos = ["ring_escape"];
  }

  const rawMusicFile =
    typeof merged.music_file === "string" && merged.music_file.trim()
      ? merged.music_file.trim()
      : null;
  const clipLen = Math.max(5, Math.min(300, safeNum(src.clip_len, 45)));
  const moviePartLen = Math.max(5, Math.min(300, safeNum(src.movie_part_len, 75)));
  const validCropModes = new Set(["auto", "blur", "center", "split", "full_retention", "webcam_retention", "webcam_blur"]);
  const cropMode = validCropModes.has(String(merged.crop_mode)) ? merged.crop_mode : "blur";
  const sourceMode = merged.source_mode === "movies" || merged.source_mode === "stream_vod" ? merged.source_mode : "video";
  const rawBannerMode = String(src.banner_mode ?? merged.banner_mode ?? "loop");
  const bannerMode: StudioConfig["banner_mode"] =
    rawBannerMode === "timed" ? "timed" : "loop";
  const bg = src.banner_bg_mode || src.banner_key_mode;
  const bannerBgMode = bg === "green" || bg === "black" || bg === "black_screen" ? bg : "none";
  const hookBgStyle = ["dark_box", "none", "bar"].includes(String(merged.hook_bg_style))
    ? merged.hook_bg_style
    : "dark_box";
  const rawBannerSim: unknown = src.banner_key_similarity;
  const bannerSimValue =
    rawBannerSim == null || String(rawBannerSim).trim() === ""
      ? NaN
      : Number(String(rawBannerSim).replace(",", "."));
  const bannerSim = Number.isFinite(bannerSimValue)
    ? Math.max(0.01, Math.min(0.8, bannerSimValue))
    : (bannerBgMode === "black" ? 0.12 : 0.2);
  const parseOptionalNonNeg = (value: unknown): number | null => {
    if (value == null || String(value).trim() === "") return null;
    const parsed = Number(String(value).replace(",", "."));
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
  };
  return {
    ...merged,
    source_mode: sourceMode,
    crop_mode: cropMode,
    music_file: rawMusicFile,
    music_volume: Math.max(0.05, Math.min(1, safeNum(merged.music_volume, 0.25))),
    music_fade_out: merged.music_fade_out !== false,
    range_start:
      typeof merged.range_start === "string"
        ? merged.range_start
        : merged.range_start == null
          ? ""
          : String(merged.range_start),
    range_end:
      typeof merged.range_end === "string"
        ? merged.range_end
        : merged.range_end == null
          ? ""
          : String(merged.range_end),
    clip_len: rawMusicFile ? Math.min(clipLen, 59) : clipLen,
    ai_count: Math.max(1, Math.min(50, Math.round(safeNum(merged.ai_count, 5)))),
    cam_pct: Math.max(25, Math.min(50, safeNum(merged.cam_pct, 35))),
    webcam_region: [
      Math.max(0, Math.min(1, safeNum(rawRegion[0], 0.69))),
      Math.max(0, Math.min(1, safeNum(rawRegion[1], 0.66))),
      Math.max(0.01, Math.min(1, safeNum(rawRegion[2], 0.3))),
      Math.max(0.01, Math.min(1, safeNum(rawRegion[3], 0.33))),
    ],
    screen_region: screenRegion,
    retention_enabled: retentionEnabled,
    retention_video: retentionEnabled ? retentionVideo : "",
    retention_videos: retentionEnabled ? retentionVideos : [],
    retention_preset: retentionEnabled ? retentionPreset : "",
    retention_height_pct: Math.max(35, Math.min(65, Math.round(safeNum(merged.retention_height_pct, 50)))),
    retention_random_start: merged.retention_random_start === true,
    randomize_style_per_clip: merged.randomize_style_per_clip === true,
    uniquify_mode:
      merged.uniquify_mode === "light" || merged.uniquify_mode === "light_no_zoom"
        ? merged.uniquify_mode
        : "off",
    subtitle_y_pct:
      src.subtitle_y_pct == null
        ? null
        : Math.max(10, Math.min(92, safeNum(src.subtitle_y_pct, 78))),
    movie_part_len: rawMusicFile ? Math.min(moviePartLen, 59) : moviePartLen,
    movie_start_min: Math.max(0, safeNum(merged.movie_start_min, 0)),
    movie_start_part: Math.max(1, Math.round(safeNum(merged.movie_start_part, 1))),
    part_badge_y: Math.max(40, Math.min(1880, safeNum(merged.part_badge_y, 140))),
    part_start_number: Math.max(1, Math.round(safeNum(merged.part_start_number, 1))),
    sub_size: Math.max(24, Math.min(200, safeNum(merged.sub_size, 96))),
    sub_margin_v: Math.max(0, Math.min(1800, safeNum(merged.sub_margin_v, 400))),
    sub_color: normalizeHexColor(merged.sub_color, "#FFFFFF"),
    sub_accent_color: merged.sub_accent_color
      ? normalizeHexColor(merged.sub_accent_color, "")
      : "",
    sub_outline_color: normalizeHexColor(merged.sub_outline_color, "#000000"),
    sub_outline_width: Math.max(0, Math.min(14, safeNum(merged.sub_outline_width, 5))),
    sub_outline_enabled: merged.sub_outline_enabled !== false,
    sub_highlight_enabled: merged.sub_highlight_enabled !== false,
    overlay_image_path:
      typeof merged.overlay_image_path === "string" && merged.overlay_image_path.trim()
        ? merged.overlay_image_path
        : null,
    overlay_x: Math.max(0, Math.min(1, safeNum(merged.overlay_x, 0.5))),
    overlay_y: Math.max(0, Math.min(1, safeNum(merged.overlay_y, 0.65))),
    overlay_scale: Math.max(0.1, Math.min(1, safeNum(merged.overlay_scale, 0.65))),
    overlay_start: parseOptionalNonNeg(merged.overlay_start),
    overlay_end: parseOptionalNonNeg(merged.overlay_end),
    banner_mode: bannerMode,
    banner_bg_mode: bannerBgMode,
    banner_y: Math.max(40, Math.min(1880, safeNum(merged.banner_y, 320))),
    banner_scale: Math.max(10, Math.min(100, safeNum(merged.banner_scale, 60))),
    banner_key_similarity: bannerSim,
    banner_key_blend: Math.max(0, Math.min(0.5, safeNum(merged.banner_key_blend, 0.08))),
    banner_duck: Math.max(0.05, Math.min(1, safeNum(merged.banner_duck, 0.2))),
    hook_bg_style: hookBgStyle,
    hook_size: Math.max(16, Math.min(220, safeNum(merged.hook_size, 64))),
    hook_y: Math.max(40, Math.min(1880, safeNum(merged.hook_y, 220))),
    hook_x_pct: Math.max(10, Math.min(90, safeNum(merged.hook_x_pct, 50))),
    hook_y_pct: Math.max(8, Math.min(88, safeNum(merged.hook_y_pct, 20))),
    hook_font_size: Math.max(28, Math.min(110, Math.round(safeNum(merged.hook_font_size ?? merged.hook_size, 58)))),
    hook_bg_opacity: Math.max(0, Math.min(1, safeNum(merged.hook_bg_opacity, 0.75))),
    hook_outline_width: Math.max(0, Math.min(8, Math.round(safeNum(merged.hook_outline_width, 3)))),
    hook_duration_sec: Math.max(1.5, Math.min(10, safeNum(merged.hook_duration_sec, 3.5))),
    hook_max_width_pct: Math.max(50, Math.min(96, Math.round(safeNum(merged.hook_max_width_pct, 84)))),
    hf_enabled: merged.hf_enabled !== false,
    hf_subtitle_style: (["pop", "neon", "plate"] as const).includes(
      String(merged.hf_subtitle_style) as "pop" | "neon" | "plate"
    )
      ? (String(merged.hf_subtitle_style) as "pop" | "neon" | "plate")
      : "pop",
    hf_hook_style: (["punch", "question", "quote"] as const).includes(
      String(merged.hf_hook_style) as "punch" | "question" | "quote"
    )
      ? (String(merged.hf_hook_style) as "punch" | "question" | "quote")
      : "punch",
    hf_ai_overlays: merged.hf_ai_overlays === true,
    hf_progress_bar: merged.hf_progress_bar === true,
    hf_overlay_events: Array.isArray(merged.hf_overlay_events)
      ? merged.hf_overlay_events.filter(
          (ev): ev is NonNullable<typeof ev> => Boolean(ev) && typeof ev === "object"
        )
      : null,
    hf_sfx_enabled: merged.hf_sfx_enabled !== false,
    hf_sfx_volume: Math.max(0, Math.min(0.6, safeNum(merged.hf_sfx_volume, 0.2))),
    auto_vod_minutes: Math.max(0, Math.min(600, safeNum(merged.auto_vod_minutes, 25))),
    render_workers: Math.max(1, Math.min(4, Math.round(safeNum(merged.render_workers, 2)))),
  };
}
