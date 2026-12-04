export interface StudioConfig {
  source_mode: "video" | "stream_vod";
  mode: "local" | "ai" | "duration" | "loudness" | "timecodes";
  clip_len: number;
  timecodes: string;
  ai_count: number;
  hybrid: boolean;
  crop_mode: "center" | "blur" | "auto" | "split";
  cam_top: boolean;
  cam_pct: number;
  webcam_region: [number, number, number, number];
  webcam_locked?: boolean;
  separator: boolean;
  sep_color: string;
  sub_style: "Караоке" | "Фразы" | "Выкл";
  sub_model: string;
  sub_lang: string | null;
  sub_font: string;
  sub_size: number;
  sub_accent: string;
  sub_caps: boolean;
  sub_margin_v: number;
  ai_subs_mode: string;
  glossary: string;
  banner_file: string;
  banner_mode: "loop" | "timed";
  banner_y: number;
  banner_scale: number;
  banner_key_mode: "off" | "green" | "black";
  banner_duck: number;
  hook_enabled: boolean;
  hook_text: string;
  hook_size: number;
  hook_color: string;
  hook_y: number;
}

export interface Project {
  id: string;
  title: string;
  source_url_or_path: string;
  source_mode: string;
  source_media_path: string;
  status: "queued" | "running" | "ready" | "cancelled" | "error";
  stage: string;
  progress: number;
  config: StudioConfig;
  error_text: string;
  created_at: string;
  clip_count?: number;
  ready_count?: number;
}

export interface ClipWord {
  word: string;
  start: number;
  end: number;
  hidden?: boolean;
  censored?: boolean;
}

export interface ClipEditorData {
  clip: Clip;
  start_sec: number;
  end_sec: number;
  min_start: number;
  max_end: number;
  frag_offset: number;
  words: ClipWord[];
  overrides: Partial<StudioConfig>;
  video_url: string | null;
  source_video_url: string | null;
}

export interface PublishRecord {
  platforms: string[];
  account_id?: string | null;
  scheduled_at: string | null;
  post_id: string;
  title?: string;
  caption?: string;
  status?: string;
  error?: string;
  created_at: string;
}

export interface ZernioAccount {
  id: string;
  platform: string;
  username: string;
  display_name: string;
}

export interface SchedulePreviewItem {
  clip_id: string;
  scheduled_at: string;
}

export interface BatchReelsItemStatus {
  clip_id: string;
  scheduled_at: string | null;
  caption: string;
  status: "pending" | "uploading" | "scheduled" | "done" | "skipped" | "error" | "failed";
  error?: string | null;
  post_id?: string | null;
}

export interface BatchReelsJob {
  job_id: string;
  status: "running" | "done" | "cancelled";
  total: number;
  done: number;
  failed: number;
  skipped: number;
  current_clip_id: string | null;
  account_id: string | null;
  items: BatchReelsItemStatus[];
}

export interface Clip {
  id: string;
  project_id: string;
  index_num: number;
  title: string;
  start_sec: number;
  end_sec: number;
  duration_sec: number;
  virality_score: number | null;
  tags: string[];
  words: ClipWord[];
  overrides: Partial<StudioConfig>;
  status: "pending" | "rendering" | "ready" | "error";
  mp4_path: string;
  thumb_path: string;
  banner_window: [number, number] | null;
  published?: PublishRecord[];
  error_text: string;
}

export interface Preset {
  id: string;
  name: string;
  config: StudioConfig;
  created_at: string;
  updated_at: string;
}

export interface HardwarePlan {
  mode: "auto" | "balanced" | "quiet" | "max";
  encoder: string;
  ffmpeg_preset: string | null;
  ffmpeg_threads: number;
  below_normal: boolean;
  workers: number;
  whisper_device: string;
  whisper_compute: string;
  whisper_threads: number;
  recommended_whisper_model: string;
  ram_warning: string;
  summary: string;
}

export interface HardwareInfo {
  cpu_name: string;
  cpu_physical_cores: number;
  cpu_logical_cores: number;
  ram_total_gb: number;
  ram_available_gb: number;
  gpu_name: string;
  gpu_vram_total_gb: number;
  gpu_vram_free_gb: number;
  whisper_cuda_ok: boolean;
  encoders: string[];
  best_encoder: string;
  encoder_badges: string[];
  performance_mode: "auto" | "balanced" | "quiet" | "max";
  plan: HardwarePlan;
}

export interface StorageDriveInfo {
  drive: string;
  suggested_path: string;
  free_gb: number;
  total_gb: number;
  is_system: boolean;
  recommended: boolean;
}

export interface HealthInfo {
  ok: boolean;
  app_version?: string;
  frozen?: boolean;
  needs_onboarding?: boolean;
  youtube_auth_ok?: boolean;
  youtube_auth?: {
    youtube_auth_ok: boolean;
    method: string;
    browser: string;
    cookies_file: string;
    cookies_count: number;
    installed_browsers: string[];
  };
  ffmpeg_ok: boolean;
  ffmpeg_path: string;
  ffmpeg_error: string;
  nvenc: boolean;
  encoder: string;
  encoder_badge?: string;
  hardware?: HardwareInfo | null;
  js_runtime: string | null;
  ytdlp_version: string;
  zernio_ok: boolean;
  zernio_key_set?: boolean;
  ai_ready: boolean;
  bot_running: boolean;
  storage_root: string;
  output_dir: string;
  free_storage_gb: number;
  free_system_gb: number;
}

export interface BannerAsset {
  name: string;
  ext: string;
  url: string;
}

export interface AssetsInfo {
  banners: BannerAsset[];
  fonts: string[];
  accents: { name: string; hex: string }[];
  default_config: StudioConfig;
}

export interface StudioSettings {
  DASHSCOPE_API_KEY: string;
  DASHSCOPE_API_KEY_SET: boolean;
  DASHSCOPE_BASE_URL: string;
  DASHSCOPE_MODEL: string;
  DASHSCOPE_VL_MODEL: string;
  TG_BOT_TOKEN: string;
  TG_BOT_TOKEN_SET: boolean;
  TG_ALLOWED_USER_IDS: string;
  TG_BANNERS_DIR: string;
  ZERNIO_API_KEY: string;
  ZERNIO_API_KEY_SET: boolean;
  STORAGE_ROOT: string;
  OUTPUT_DIR: string;
  YTDLP_COOKIES_BROWSER: string;
  YTDLP_COOKIES_FILE: string;
  PERFORMANCE_MODE: "auto" | "balanced" | "quiet" | "max";
}

declare global {
  interface Window {
    pywebview?: {
      api?: {
        pick_video: () => Promise<string | null>;
        pick_folder: () => Promise<string | null>;
        pick_file: (title?: string) => Promise<string | null>;
        reveal_file: (path: string) => Promise<boolean>;
      };
    };
  }
}
