export interface RetentionPreset {
  id: string;
  name: string;
  description: string;
  accent: string;
}

export interface RetentionVideoItem {
  name: string;
  ext: string;
  size: number;
  path: string;
  url: string;
}

export interface RetentionGeneratorScene {
  id: string;
  name: string;
  description: string;
}

export interface RetentionGeneratorPalette {
  id: string;
  name: string;
  description: string;
  preview_colors: string[];
}

export interface RetentionGeneratorMeta {
  version: string;
  scenes: RetentionGeneratorScene[];
  palettes: RetentionGeneratorPalette[];
  params: {
    duration_sec: { min: number; max: number; default: number };
    fps: { options: number[]; default: number };
    speed: {
      options: { id: string; label: string }[];
      default: string;
    };
    aspect: {
      options: { id: string; label: string; width: number; height: number }[];
      default: string;
    };
    sound_enabled: { default: boolean };
    sound_volume: { min: number; max: number; default: number };
    speed_mult?: { min: number; max: number; default: number };
    gravity?: { min: number; max: number; default: number };
    object_scale?: { min: number; max: number; default: number };
    density?: { min: number; max: number; default: number };
    trail_length?: { min: number; max: number; default: number };
    glow_intensity?: { min: number; max: number; default: number };
    seed: { optional: boolean };
    name: { optional: boolean; max_len: number };
  };
}

export interface RetentionGeneratorStartPayload {
  scene: string;
  palette: string;
  duration_sec: number;
  fps: number;
  speed: string;
  aspect: string;
  sound_enabled: boolean;
  sound_volume: number;
  speed_mult?: number;
  gravity?: number;
  object_scale?: number;
  density?: number;
  trail_length?: number;
  glow_intensity?: number;
  seed?: number | null;
  name?: string | null;
}

export interface RetentionGeneratorStatus {
  ok?: boolean;
  job_id: string;
  status: "running" | "done" | "error" | "cancelled";
  progress: number;
  scene: string;
  palette: string;
  duration_sec: number;
  fps: number;
  speed: string;
  aspect: string;
  sound_enabled: boolean;
  sound_volume: number;
  speed_mult?: number;
  gravity?: number;
  object_scale?: number;
  density?: number;
  trail_length?: number;
  glow_intensity?: number;
  seed: number | null;
  name: string;
  path: string;
  url: string;
  error: string;
  created_at?: number;
  finished_at?: number | null;
  retentions?: RetentionVideoItem[];
}

export interface AudioTrackInfo {
  audio_index: number;
  stream_index: number;
  language: string;
  title: string;
  codec: string;
  channels: number;
  is_russian: boolean;
  label: string;
}

export interface Placement { x:number; y:number; scale:number }
export interface TextLayer {
  text:string; start_sec:number; duration_sec:number; hidden?:boolean;
  x:number; y:number; size:number; font:string; color:string; background:string; opacity:number;
}
export interface HyperframesOverlayEvent {
  manual?:boolean; hidden?:boolean; x?:number; y?:number; scale?:number; accent?:string;
  type:
    | "stat_card"
    | "callout"
    | "emoji_pop"
    | "counter_card"
    | "list_card"
    | "compare_card"
    | "chat_bubble"
    | "fact_badge";
  start_sec: number;
  duration_sec: number;
  title?: string;
  text?: string;
  value?: string;
  emoji?: string;
  items?: string[];
  author?: string;
  left_title?: string;
  left_text?: string;
  right_title?: string;
  right_text?: string;
  position?: "top_left" | "top_right" | "mid_left" | "mid_right";
}

export interface HyperframesPerformanceAdvice {
  status?: "ok" | "weak_pc" | string;
  weak?: boolean;
  reason?: string;
  message?: string;
  cpu_cores?: number;
  ram_gb?: number;
  has_hardware_encoder?: boolean;
  gpu_name?: string;
}

export interface HyperframesSlowHint {
  type?: string;
  severity?: string;
  action?: string;
  message: string;
  hf_render_sec?: number;
  clip_duration?: number;
  threshold_sec?: number;
  ratio?: number;
  timed_out?: boolean;
  clip_index?: number;
}

export interface HyperframesRenderStat {
  clip_index?: number;
  hf_render_sec?: number;
  clip_dur?: number;
  hf_render_ratio?: number;
  slow?: boolean;
  timed_out?: boolean;
  fallback?: boolean;
  skipped?: boolean;
  slow_motion_hint?: HyperframesSlowHint | null;
}

export interface HyperframesStatus {
  installed?: boolean;
  ready?: boolean;
  installing?: boolean;
  progress_pct?: number;
  stage?: string;
  error?: string;
  cancelled?: boolean;
  finished?: boolean;
  install_dir?: string;
  runtime_source?: "bundled" | "user" | "env" | "custom" | "none" | string;
  bundled?: boolean;
  bundled_available?: boolean;
  bundled_dir?: string;
  user_install_dir?: string;
  cache_dir?: string;
  node_version?: string;
  node?: { path?: string; version?: string; source?: string; supported?: boolean } | null;
  system_node?: { path?: string; version?: string; source?: string; supported?: boolean } | null;
  hyperframes_version?: string;
  browser?: { name?: string; kind?: string; path?: string; source?: string } | null;
  browser_found?: boolean;
  browser_path?: string;
  browser_name?: string;
  browser_kind?: string;
  browser_source?: string;
  using_system_browser?: boolean;
  package?: string;
  performance_advice?: HyperframesPerformanceAdvice | string | null;
  ok?: boolean;
  started?: boolean;
  already_running?: boolean;
  already_ready?: boolean;
}

export interface StudioConfig {
  source_mode: "video" | "stream_vod" | "movies";
  mode: "local" | "ai" | "duration" | "loudness" | "timecodes";
  search_engine?: "smart" | "fast" | "ai";
  smart_fill_mode?: "strict" | "fill";
  clip_len: number;
  timecodes: string;
  ai_count: number;
  hybrid: boolean;
  crop_mode: "center" | "blur" | "auto" | "split" | "full_retention" | "webcam_retention" | "webcam_blur";
  range_start?: string | number | null;
  range_end?: string | number | null;
  cam_top: boolean;
  cam_pct: number;
  clip_speed?:number; clip_contrast?:number; clip_saturation?:number; clip_brightness?:number; clip_mirror?:boolean;
  camera_box?:Placement|null; screen_box?:Placement|null; banner_x_pct?:number; subtitle_x_pct?:number;
  edit_hook?:boolean; edit_sub?:boolean; text_layers?:TextLayer[];
  webcam_region: [number, number, number, number];
  screen_region?: [number, number, number, number] | null;
  webcam_locked?: boolean;
  separator: boolean;
  sep_color: string;
  retention_enabled?: boolean;
  retention_preset?: string;
  retention_video?: string;
  retention_videos?: string[];
  retention_height_pct?: number;
  retention_random_start?: boolean;
  randomize_style_per_clip?: boolean;
  uniquify_mode?: "off" | "light" | "light_no_zoom";
  audio_stream_index?: number | null;
  music_file?: string | null;
  music_volume?: number;
  music_fade_out?: boolean;
  movie_autocrop?: boolean;
  movie_split_mode?: "highlights" | "parts";
  movie_part_len?: number;
  movie_start_min?: number;
  movie_start_part?: number;
  movie_part_badge?: boolean;
  part_badge_enabled?: boolean;
  part_badge_y?: number;
  part_badge_x_align?: "left" | "center" | "right";
  part_badge_x?: number | null;
  part_badge_prefix?: string;
  part_start_number?: number;
  part_badge_number?: number;
  sub_style: "Караоке" | "Фразы" | "Выкл";
  sub_model: string;
  whisper_backend?: "auto" | "faster_whisper" | "whisper_cpp_vulkan";
  sub_lang: string | null;
  sub_font: string;
  sub_size: number;
  sub_accent: string;
  sub_color?: string;
  sub_accent_color?: string;
  sub_outline_color?: string;
  sub_outline_enabled?: boolean;
  sub_outline_width?: number;
  sub_highlight_enabled?: boolean;
  sub_caps: boolean;
  sub_margin_v: number;
  ai_subs_mode: string;
  glossary: string;
  banner_file: string;
  banner_mode: "loop" | "timed";
  banner_y: number;
  banner_scale: number;
  banner_key_mode: "off" | "green" | "black";
  banner_bg_mode?: "none" | "green" | "black" | "black_screen";
  banner_key_color?: string;
  banner_key_similarity?: number;
  banner_key_blend?: number;
  banner_pause_video?: boolean | null;
  banner_pause_at_sec?: number | null;
  banner_duck: number;
  hook_enabled: boolean;
  hook_text: string;
  hook_size: number;
  hook_color: string;
  hook_y: number;
  hook_x_pct?: number;
  hook_y_pct?: number;
  hook_font_size?: number;
  hook_font_name?: string;
  hook_text_color?: string;
  hook_bg_style?: "none" | "dark_box" | "light_box" | "accent_box";
  hook_bg_color?: string;
  hook_bg_opacity?: number;
  hook_outline_width?: number;
  hook_duration_sec?: number;
  hook_max_width_pct?: number;
  hook_uppercase?: boolean;
  subtitle_y_pct?: number | null;
  overlay_image_path?: string | null;
  overlay_x?: number;
  overlay_y?: number;
  overlay_scale?: number;
  overlay_start?: number | null;
  overlay_end?: number | null;
  hf_enabled?: boolean;
  hf_subtitle_style?: "pop" | "neon" | "plate";
  hf_hook_style?: "punch" | "question" | "quote";
  hf_ai_overlays?: boolean;
  hf_progress_bar?: boolean;
  hf_overlay_events?: HyperframesOverlayEvent[] | null;
  hf_sfx_enabled?: boolean;
  hf_sfx_volume?: number;
  max_quality?: "720p" | "1080p" | "max";
  auto_vod_minutes?: number;
  render_workers?: number;
  max_clips?: number | null;
}

export interface BlockingJobInfo {
  id: string;
  title: string;
  status: string;
  progress: number;
}

export interface QueuedJobSummary {
  id: string;
  title: string;
  status: string;
  progress: number;
  source_url_or_path?: string;
  queue_position: number;
}

export interface Project {
  id: string;
  title: string;
  source_url_or_path: string;
  source_mode: string;
  source_media_path: string;
  output_dir?: string;
  status:
    | "queued"
    | "running"
    | "downloading"
    | "transcribing"
    | "rendering"
    | "ready"
    | "cancelled"
    | "error"
    | "interrupted"
    | "failed";
  stage: string;
  progress: number;
  config: StudioConfig;
  checkpoint?: Record<string, unknown>;
  error_text: string;
  created_at: string;
  clip_count?: number;
  ready_count?: number;
  queue_order?: number;
  queue_position?: number | null;
  queue_total?: number;
  blocking_job?: BlockingJobInfo | null;
  slow_motion_hint?: HyperframesSlowHint | null;
  hyperframes_stats?: HyperframesRenderStat[];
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
  duration?: number;
  min_start: number;
  max_end: number;
  frag_offset: number;
  words: ClipWord[];
  overrides: Partial<StudioConfig>;
  video_url: string | null;
  source_video_url: string | null;
  overlay_image_url?: string | null;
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
  status: "pending" | "queued" | "rendering" | "ready" | "error";
  mp4_path: string;
  thumb_path: string;
  banner_window: [number, number] | null;
  hook_text?: string;
  published?: PublishRecord[];
  error_text: string;
  updated_at?: string;
}

export interface BatchRerenderStatus {
  job_type: "batch_rerender";
  project_id: string;
  status: "queued" | "running" | "restoring" | "done" | "cancelled" | "error";
  done: number;
  total: number;
  errors: number;
  progress: number;
  stage: string;
  cancelled: boolean;
  error_text: string;
}

export interface CacheStats {
  total_bytes: number;
  count: number;
  path: string;
  max_gb: number;
  ttl_days: number;
}

export interface Preset {
  id: string;
  name: string;
  description?: string;
  builtin?: boolean;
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
  whisper_backend?: "auto" | "faster_whisper" | "whisper_cpp_vulkan" | string;
  js_runtime: string | null;
  ytdlp_version: string;
  zernio_ok: boolean;
  zernio_key_set?: boolean;
  ai_ready?: boolean;
  ai_enabled?: boolean;
  ai_proxy_url?: string;
  bot_running: boolean;
  storage_root: string;
  output_dir: string;
  free_storage_gb: number;
  free_system_gb: number;
}

export interface BannerAsset {
  name: string;
  ext: string;
  size?: number;
  path?: string;
  url: string;
  duration?: number;
  has_audio?: boolean;
  width?: number;
  height?: number;
  is_video?: boolean;
}

export interface MusicTrack {
  name: string;
  ext?: string;
  size: number;
  path?: string;
  url?: string;
  duration?: number;
}

export interface AssetsInfo {
  banners: BannerAsset[];
  retentions?: RetentionVideoItem[];
  music?: MusicTrack[];
  fonts: string[];
  accents: { name: string; hex: string }[];
  retention_presets?: RetentionPreset[];
  retention_preview_version?: string;
  default_config: StudioConfig;
}

export interface LocalModelStatus {
  key: string;
  name: string;
  description: string;
  approx_mb: number;
  status: "installed" | "not_installed" | "downloading";
  bundled?: boolean;
  size_bytes: number;
  error?: string;
  progress_pct?: number;
  downloaded_mb?: number;
  total_mb?: number;
  stage?: string;
}

export interface ModelsListResponse {
  models: LocalModelStatus[];
  whisper: {
    requested: string;
    effective: string;
    cuda_available: boolean;
    gpu_name: string;
    vram_mb: number;
  };
}

export interface RepairStep {
  id: string;
  label: string;
  ok: boolean;
  detail: string;
}

export interface RepairResult {
  ok: boolean;
  steps: RepairStep[];
}

export interface RepairStatus {
  running: boolean;
  ok: boolean | null;
  progress_pct: number;
  current_step_index: number;
  total_steps: number;
  current_step_label: string;
  steps: RepairStep[];
  error?: string;
}

export interface CudaStatus {
  has_nvidia_gpu: boolean;
  cuda_ready: boolean;
  missing_lib: string;
  installing: boolean;
  progress_pct: number;
  stage: string;
  error: string;
  dll_dir: string;
  ok?: boolean;
  started?: boolean;
  already_running?: boolean;
  already_ready?: boolean;
}

export interface DownloaderQualityOption {
  id: string;
  label: string;
}

export interface DownloaderProbeResult {
  url: string;
  title: string;
  uploader: string;
  duration: number;
  thumbnail: string;
  qualities: DownloaderQualityOption[];
}

export interface DownloaderTask {
  id: string;
  url: string;
  title: string;
  mode: "video" | "audio" | "thumbnail";
  quality: string;
  start_time: string;
  end_time: string;
  filename: string;
  thumbnail: string;
  status: "queued" | "running" | "done" | "error" | "cancelled";
  progress_pct: number;
  speed: string;
  eta: string;
  stage: string;
  output_path: string;
  error: string;
  created_at: string;
}

export interface VulkanStatus {
  installed: boolean;
  installing: boolean;
  progress_pct: number;
  stage: string;
  error: string;
  binary_path: string;
  install_dir: string;
  gpu_name: string;
  has_nvidia_gpu: boolean;
  supported: boolean;
  whisper_backend?: "auto" | "faster_whisper" | "whisper_cpp_vulkan" | string;
  ok?: boolean;
  started?: boolean;
  already_running?: boolean;
  already_ready?: boolean;
}

export interface StudioSettings {
  LLM_PROVIDER?: "qwen" | "gemini" | "custom";  LLM_API_KEY: string;
  LLM_API_KEY_SET?: boolean;
  LLM_API_KEY_configured?: boolean;
  LLM_BASE_URL: string;
  LLM_MODEL: string;
  GEMINI_API_KEY: string;
  GEMINI_API_KEY_SET?: boolean;
  GEMINI_API_KEY_configured?: boolean;
  GEMINI_MODEL: string;
  DASHSCOPE_API_KEY: string;
  DASHSCOPE_API_KEY_SET: boolean;
  DASHSCOPE_API_KEY_configured?: boolean;
  DASHSCOPE_BASE_URL: string;
  DASHSCOPE_MODEL: string;
  DASHSCOPE_VL_MODEL: string;
  TG_BOT_TOKEN: string;
  TG_BOT_TOKEN_SET: boolean;
  TG_BOT_TOKEN_configured?: boolean;
  TG_ALLOWED_USER_IDS: string;
  TG_BANNERS_DIR: string;
  ZERNIO_API_KEY: string;
  ZERNIO_API_KEY_SET: boolean;
  ZERNIO_API_KEY_configured?: boolean;
  STORAGE_ROOT: string;
  OUTPUT_DIR: string;
  YTDLP_COOKIES_BROWSER: string;
  YTDLP_COOKIES_FILE: string;
  cookies_file_exists?: boolean;
  YTDLP_MAX_QUALITY?: "720p" | "1080p" | "max";
  YTDLP_AUTO_VOD_MINUTES?: string;
  CUSTOM_PROXY?: string;
  WHISPER_MODEL?: "auto" | "small" | "medium" | "large-v3-turbo";
  WHISPER_BACKEND?: "auto" | "faster_whisper" | "whisper_cpp_vulkan";
  SOURCE_CACHE_MAX_GB?: string;
  SOURCE_CACHE_TTL_DAYS?: string;
  PERFORMANCE_MODE: "auto" | "balanced" | "quiet" | "max";
  UNIQUIFY_MODE_DEFAULT?: "off" | "light" | "light_no_zoom";
  AI_ENABLED?: string;
  AI_PROXY_URL?: string;
  UI_SCALE?: string;
  FORCE_CPU_RENDER?: string;
}

export interface BotExportItem {
  clip_id: string;
  title: string;
  status: "queued" | "uploading" | "sent" | "error";
  file_id?: string;
  error?: string;
}

export interface BotExportJob {
  job_id: string;
  project_id: string;
  tg_project_id: number | null;
  tag: string;
  name: string;
  chat_id: string;
  status: "running" | "done" | "cancelled" | "error";
  total: number;
  done: number;
  failed: number;
  current_clip_id: string | null;
  error?: string;
  items: BotExportItem[];
}

export interface Streamer {
  id: string;
  name: string;
  url: string;
  platform: "youtube" | "twitch" | string;
  channel_id: string;
  last_vod_id: string;
  last_vod_title: string;
  last_vod_url: string;
  last_checked_at: string;
  auto_start: boolean;
  auto_clip?: boolean;
  check_interval_min: number;
  preset: Partial<StudioConfig>;
  new_vod_found: boolean;
  last_error?: string;
  is_live?: boolean;
  live_title?: string;
  live_url?: string;
  live_checked_at?: string;
  live_capture_minutes?: number;
  notify_live?: boolean;
  auto_capture_live?: boolean;
  enabled?: boolean;
  live_stream_id?: string;
  live_started_at?: string;
  created_at: string;
}

export interface LiveCapture {
  capture_id: string;
  streamer_id: string;
  streamer_name: string;
  live_title: string;
  live_url: string;
  live_stream_id?: string;
  live_started_at?: string;
  status:
    | "starting"
    | "recording"
    | "finalizing"
    | "queued"
    | "done"
    | "cancelled"
    | "error";
  elapsed_sec: number;
  target_sec: number;
  duration_sec?: number;
  progress?: number;
  bytes_written: number;
  project_id: string;
  project_title?: string;
  error: string;
  created_at?: number | null;
  started_at?: number | null;
  finished_at?: number | null;
  active?: boolean;
  can_stop?: boolean;
  can_cancel?: boolean;
}

export interface UpdateStatus {
  status:
    | "idle"
    | "checking"
    | "available"
    | "up_to_date"
    | "downloading"
    | "verifying"
    | "ready"
    | "installing"
    | "error";
  current_version: string;
  latest_version: string;
  release_notes: string;
  release_url?: string;
  asset_name: string;
  asset_url?: string;
  asset_size: number;
  is_patch: boolean;
  checksums_url?: string;
  downloaded_bytes: number;
  total_bytes: number;
  percent: number;
  error: string;
  installer_path?: string;
  can_install: boolean;
  busy: boolean;
}

export interface AiDiagnosis {
  title: string;
  explanation: string;
  actions: string[];
  remaining: number;
  limit?: number;
}

export interface AiClipCopy {
  hooks: string[];
  title: string;
  description: string;
  hashtags: string[];
  remaining: number;
  limit?: number;
}

export interface AiActionResult {
  ok: boolean;
  action_id: string;
  message: string;
  open_settings_storage?: boolean;
  can_retry?: boolean;
  retried?: boolean;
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
