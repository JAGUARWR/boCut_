import type { StudioConfig } from "../types";

export function safeNum(val: unknown, fallback: number): number {
  if (val === null || val === undefined || val === "") return fallback;
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

export const DEFAULT_STUDIO_CONFIG: StudioConfig = {
  mode: "local",
  search_engine: "smart",
  smart_fill_mode: "strict",
  clip_len: 45,
  timecodes: "00:01:10-00:01:55\n00:03:00-00:03:45",
  ai_count: 5,
  hybrid: true,
  crop_mode: "blur",
  cam_top: true,
  cam_pct: 35,
  webcam_region: [0.69, 0.66, 0.3, 0.33],
  webcam_locked: false,
  separator: false,
  sep_color: "white",
  retention_preset: "",
  retention_video: "random",
  retention_videos: [],
  retention_height_pct: 50,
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
  sub_caps: true,
  sub_font: "Montserrat ExtraBold",
  sub_size: 96,
  sub_margin_v: 400,
  subtitle_y_pct: null,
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

export function normalizeStudioConfig(raw?: Partial<StudioConfig> | null): StudioConfig {
  const src = raw && typeof raw === "object" ? raw : {};
  const merged = { ...DEFAULT_STUDIO_CONFIG, ...src } as StudioConfig;

  const rawRegion = Array.isArray(src.webcam_region) && src.webcam_region.length === 4
    ? src.webcam_region
    : DEFAULT_STUDIO_CONFIG.webcam_region;

  return {
    ...merged,
    clip_len: safeNum(merged.clip_len, 45),
    ai_count: Math.max(1, Math.min(50, Math.round(safeNum(merged.ai_count, 5)))),
    cam_pct: safeNum(merged.cam_pct, 35),
    webcam_region: [
      safeNum(rawRegion[0], 0.69),
      safeNum(rawRegion[1], 0.66),
      safeNum(rawRegion[2], 0.3),
      safeNum(rawRegion[3], 0.33),
    ],
    retention_video: typeof merged.retention_video === "string" ? merged.retention_video : "random",
    retention_videos: Array.isArray(src.retention_videos)
      ? src.retention_videos.filter((x): x is string => typeof x === "string" && x.length > 0)
      : [],
    retention_height_pct: Math.max(35, Math.min(65, Math.round(safeNum(merged.retention_height_pct, 50)))),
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
