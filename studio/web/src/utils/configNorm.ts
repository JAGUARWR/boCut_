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
  webcam_locked: false,
  separator: false,
  sep_color: "white",
  retention_enabled: false,
  retention_preset: "",
  retention_video: "",
  retention_videos: [],
  retention_height_pct: 50,
  uniquify_mode: "off",
  audio_stream_index: null,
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

export const CROP_MODE_LABELS: Record<string, string> = {
  auto: "Умный кроп",
  blur: "Размытый фон",
  center: "Центр кадра",
  split: "Вебка + экран",
  full_retention: "Фулл + залипалка",
  webcam_retention: "Вебка + залипалка",
  webcam_blur: "Вебка по центру + блюр",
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

export function normalizeStudioConfig(raw?: Partial<StudioConfig> | null): StudioConfig {
  const src = raw && typeof raw === "object" ? raw : {};
  const merged = { ...DEFAULT_STUDIO_CONFIG, ...src } as StudioConfig;

  const rawRegion = Array.isArray(src.webcam_region) && src.webcam_region.length === 4
    ? src.webcam_region
    : DEFAULT_STUDIO_CONFIG.webcam_region;

  // Залипалка: выключенная явно не должна тянуть старые поля.
  const retentionEnabled = merged.retention_enabled !== false || merged.crop_mode === "webcam_retention";
  const retentionVideos = Array.isArray(src.retention_videos)
    ? src.retention_videos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const retentionPreset = typeof merged.retention_preset === "string" ? merged.retention_preset : "";
  const retentionVideo = typeof merged.retention_video === "string" ? merged.retention_video : "random";

  return {
    ...merged,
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
    clip_len: safeNum(merged.clip_len, 45),
    ai_count: Math.max(1, Math.min(50, Math.round(safeNum(merged.ai_count, 5)))),
    cam_pct: safeNum(merged.cam_pct, 35),
    webcam_region: [
      safeNum(rawRegion[0], 0.69),
      safeNum(rawRegion[1], 0.66),
      safeNum(rawRegion[2], 0.3),
      safeNum(rawRegion[3], 0.33),
    ],
    retention_enabled: retentionEnabled,
    retention_video: retentionEnabled ? retentionVideo : "",
    retention_videos: retentionEnabled ? retentionVideos : [],
    retention_preset: retentionEnabled ? retentionPreset : "",
    retention_height_pct: Math.max(35, Math.min(65, Math.round(safeNum(merged.retention_height_pct, 50)))),
    uniquify_mode:
      merged.uniquify_mode === "light" || merged.uniquify_mode === "light_no_zoom"
        ? merged.uniquify_mode
        : "off",
    subtitle_y_pct:
      src.subtitle_y_pct == null
        ? null
        : Math.max(10, Math.min(92, safeNum(src.subtitle_y_pct, 78))),
    movie_part_len: safeNum(merged.movie_part_len, 75),
    movie_start_min: safeNum(merged.movie_start_min, 0),
    movie_start_part: safeNum(merged.movie_start_part, 1),
    part_badge_y: safeNum(merged.part_badge_y, 140),
    part_start_number: safeNum(merged.part_start_number, 1),
    sub_size: safeNum(merged.sub_size, 96),
    sub_margin_v: safeNum(merged.sub_margin_v, 400),
    sub_color: normalizeHexColor(merged.sub_color, "#FFFFFF"),
    sub_accent_color: merged.sub_accent_color
      ? normalizeHexColor(merged.sub_accent_color, "")
      : "",
    sub_outline_color: normalizeHexColor(merged.sub_outline_color, "#000000"),
    sub_outline_enabled: merged.sub_outline_enabled !== false,
    sub_highlight_enabled: merged.sub_highlight_enabled !== false,
    overlay_image_path:
      typeof merged.overlay_image_path === "string" && merged.overlay_image_path.trim()
        ? merged.overlay_image_path
        : null,
    overlay_x: Math.max(0, Math.min(1, safeNum(merged.overlay_x, 0.5))),
    overlay_y: Math.max(0, Math.min(1, safeNum(merged.overlay_y, 0.65))),
    overlay_scale: Math.max(0.1, Math.min(1, safeNum(merged.overlay_scale, 0.65))),
    overlay_start:
      merged.overlay_start == null || String(merged.overlay_start).trim() === ""
        ? null
        : Math.max(0, safeNum(merged.overlay_start, 0)),
    overlay_end:
      merged.overlay_end == null || String(merged.overlay_end).trim() === ""
        ? null
        : Math.max(0, safeNum(merged.overlay_end, 0)),
    banner_y: safeNum(merged.banner_y, 320),
    banner_scale: safeNum(merged.banner_scale, 60),
    banner_key_similarity: safeNum(merged.banner_key_similarity, merged.banner_bg_mode === "black" ? 0.12 : 0.2),
    banner_key_blend: safeNum(merged.banner_key_blend, 0.08),
    banner_duck: safeNum(merged.banner_duck, 0.2),
    hook_size: safeNum(merged.hook_size, 64),
    hook_y: safeNum(merged.hook_y, 220),
    hook_x_pct: Math.max(10, Math.min(90, safeNum(merged.hook_x_pct, 50))),
    hook_y_pct: Math.max(8, Math.min(88, safeNum(merged.hook_y_pct, 20))),
    hook_font_size: Math.max(28, Math.min(110, Math.round(safeNum(merged.hook_font_size ?? merged.hook_size, 58)))),
    hook_bg_opacity: Math.max(0, Math.min(1, safeNum(merged.hook_bg_opacity, 0.75))),
    hook_outline_width: Math.max(0, Math.min(8, Math.round(safeNum(merged.hook_outline_width, 3)))),
    hook_duration_sec: Math.max(1.5, Math.min(10, safeNum(merged.hook_duration_sec, 3.5))),
    hook_max_width_pct: Math.max(50, Math.min(96, Math.round(safeNum(merged.hook_max_width_pct, 84)))),
    auto_vod_minutes: safeNum(merged.auto_vod_minutes, 25),
    render_workers: safeNum(merged.render_workers, 2),
  };
}
