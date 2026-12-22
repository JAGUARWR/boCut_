import type {
  AiActionResult,
  AiClipCopy,
  AiDiagnosis,
  AssetsInfo,
  AudioTrackInfo,
  BannerAsset,
  MusicTrack,
  BatchReelsJob,
  BatchRerenderStatus,
  BlockingJobInfo,
  BotExportJob,
  CacheStats,
  Clip,
  ClipEditorData,
  CudaStatus,
  DownloaderProbeResult,
  DownloaderTask,
  HealthInfo,
  LiveCapture,
  ModelsListResponse,
  Preset,
  Project,
  RetentionGeneratorMeta,
  RetentionGeneratorStartPayload,
  RetentionGeneratorStatus,
  RetentionVideoItem,
  QueuedJobSummary,
  RepairResult,
  RepairStatus,
  RetentionPreset,
  SchedulePreviewItem,
  StorageDriveInfo,
  Streamer,
  StudioConfig,
  StudioSettings,
  UpdateStatus,
  VulkanStatus,
  ZernioAccount,
} from "./types";

export class ApiError extends Error {
  code?: string;
  constructor(message: string, code?: string) {
    super(message);
    this.code = code;
  }
}

export function isYoutubeAuthError(err: unknown): boolean {
  if (!err) return false;
  if (typeof err === "object" && err !== null && (err as ApiError).code === "youtube_auth_required") {
    return true;
  }
  const msg = (typeof err === "string" ? err : (err as Error).message || "").toLowerCase();
  return (
    msg.includes("youtube_auth_required") ||
    msg.includes("проверку на бота") ||
    msg.includes("sign in to confirm")
  );
}

const TOKEN_STORAGE_KEY = "bocut_api_token";

function bootstrapApiToken(): string {
  if (typeof window === "undefined") return "";
  try {
    const hash = window.location.hash || "";
    if (hash.startsWith("#")) {
      const params = new URLSearchParams(hash.slice(1));
      const hashToken = (params.get("token") || "").trim();
      if (hashToken) {
        try {
          window.sessionStorage.setItem(TOKEN_STORAGE_KEY, hashToken);
        } catch {
          /* ignore storage restrictions */
        }
        params.delete("token");
        const rest = params.toString();
        const cleanUrl = `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ""}`;
        window.history.replaceState(null, "", cleanUrl);
        return hashToken;
      }
    }
    const stored = (window.sessionStorage.getItem(TOKEN_STORAGE_KEY) || "").trim();
    if (stored) return stored;
  } catch {
    /* ignore */
  }
  if (import.meta.env.DEV) {
    const devTok = (import.meta.env.VITE_BOCUT_API_TOKEN || "").trim();
    if (devTok) return devTok;
  }
  return "";
}

let _apiToken: string = bootstrapApiToken();
let _sessionPromise: Promise<void> | null = null;

export function getApiToken(): string {
  return _apiToken;
}

export function authHeaders(extra?: HeadersInit): Record<string, string> {
  const out: Record<string, string> = {};
  if (extra instanceof Headers) {
    extra.forEach((v, k) => {
      out[k] = v;
    });
  } else if (Array.isArray(extra)) {
    for (const [k, v] of extra) {
      out[k] = v;
    }
  } else if (extra) {
    Object.assign(out, extra);
  }
  if (_apiToken) {
    out["X-API-Token"] = _apiToken;
  }
  return out;
}

const REQUEST_TIMEOUT_MS = 45_000;

export async function initSession(): Promise<void> {
  if (_sessionPromise) return _sessionPromise;
  const pending = (async () => {
    if (!_apiToken) {
      _apiToken = bootstrapApiToken();
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 10_000);
    try {
      const resp = await fetch("/api/auth/session", {
        method: "POST",
        credentials: "same-origin",
        headers: authHeaders(),
        signal: controller.signal,
      });
      if (!resp.ok) throw new Error(`session ${resp.status}`);
    } finally {
      window.clearTimeout(timer);
    }
  })().catch(() => {
    // Не кэшируем упавшую инициализацию: следующий запрос повторит /auth/session.
    if (_sessionPromise === pending) _sessionPromise = null;
  });
  _sessionPromise = pending;
  return pending;
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  await initSession();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  const outerSignal = init?.signal;
  if (outerSignal) {
    if (outerSignal.aborted) controller.abort();
    else outerSignal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  try {
    const resp = await fetch(url, {
      credentials: "same-origin",
      ...init,
      signal: controller.signal,
      headers: authHeaders({
        "Content-Type": "application/json",
        ...(init?.headers as Record<string, string> | undefined),
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка ${resp.status}`, data.code);
    }
    return data as T;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("Сервер не ответил вовремя. Повторите попытку.");
    }
    if (error instanceof Error && error.name === "AbortError") {
      throw new ApiError("Сервер не ответил вовремя. Повторите попытку.");
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export interface HorizontalSource {
  id: string;
  name: string;
  url: string;
  duration: number;
  width: number;
  height: number;
  copy_ok: boolean;
  video_copy_ok: boolean;
  has_audio: boolean;
  cached?: boolean;
  cache_id?: string;
}

export interface HorizontalDraftSegment {
  start: number;
  end: number;
  title: string;
}

export interface HorizontalCacheEntry {
  cache_id: string;
  id?: string;
  cache_key: string;
  source_url: string;
  title: string;
  video_path: string;
  preview_path?: string;
  duration: number;
  has_audio: boolean;
  video_copy_ok: boolean;
  size_bytes: number;
  created_at: string;
  last_used_at: string;
  segments?: HorizontalDraftSegment[];
  segments_count?: number;
  video_exists?: boolean;
}

export type CensorMode = "beep" | "mute";

export interface HorizontalJob {
  censor_profanity: boolean;
  censor_mode: CensorMode;
  censored_count: number;
  job_id: string;
  kind: "source" | "export";
  status: "running" | "cancelling" | "done" | "error" | "cancelled";
  progress: number;
  stage: string;
  error: string;
  folder: string | null;
  files: string[];
}

export interface HorizontalState {
  source: HorizontalSource | null;
  job: HorizontalJob | null;
  segments?: HorizontalDraftSegment[];
  cached?: boolean;
}

export const api = {
  horizontalState: () => req<HorizontalState>("/api/horizontal/state"),
  horizontalSource: (source: string, forceRedownload = false) => req<HorizontalState>("/api/horizontal/source", {
    method: "POST", body: JSON.stringify({ source, force_redownload: forceRedownload }),
  }),
  horizontalCache: () => req<{ cache: HorizontalCacheEntry[]; items: HorizontalCacheEntry[] }>("/api/horizontal/cache"),
  horizontalSelectCache: (cacheId: string) =>
    req<HorizontalState>("/api/horizontal/cache/" + encodeURIComponent(cacheId) + "/select", { method: "POST" }),
  horizontalDeleteCache: (cacheId: string) =>
    req<{ ok: boolean; deleted: boolean; cache: HorizontalCacheEntry[] }>(
      "/api/horizontal/cache/" + encodeURIComponent(cacheId), { method: "DELETE" }),
  horizontalSaveDraft: (cacheId: string, segments: HorizontalDraftSegment[]) =>
    req<{ ok: boolean; cache_id: string; segments: HorizontalDraftSegment[] }>(
      "/api/horizontal/cache/" + encodeURIComponent(cacheId) + "/draft",
      { method: "POST", body: JSON.stringify({ segments }) },
    ),
  horizontalExport: (payload: {
    source_id: string;
    segments: { start: number; end: number; title: string }[];
    merge: boolean;
    stream_copy: boolean;
    censor_profanity: boolean;
    censor_mode: CensorMode;
    banner_file?: string;
    banner_mode?: "overlay" | "midroll_pause";
    banner_timing?: "middle" | "start" | "end" | "custom";
    banner_at_sec?: number;
    banner_duration_sec?: number;
    banner_scale?: number;
    banner_position?: "bottom" | "top" | "center" | "bottom_right" | "bottom_left";
    banner_chromakey?: boolean;
    banner_audio?: boolean;
  }) => req<HorizontalState>("/api/horizontal/export", { method: "POST", body: JSON.stringify(payload) }),
  horizontalStatus: (id: string) => req<HorizontalState>("/api/horizontal/jobs/" + encodeURIComponent(id)),
  horizontalCancel: (id: string) =>
    req<HorizontalState>("/api/horizontal/jobs/" + encodeURIComponent(id) + "/cancel", { method: "POST" }),
  horizontalFolder: (id: string) =>
    req<{ path: string }>("/api/horizontal/jobs/" + encodeURIComponent(id) + "/open-folder", { method: "POST" }),
  initSession,
  health: (refreshHw = false) =>
    req<HealthInfo>(`/api/health${refreshHw ? "?refresh_hw=true" : ""}`),
  assets: () => req<AssetsInfo>("/api/assets"),
  listRetentionPresets: () => req<{ presets: RetentionPreset[] }>("/api/retention/presets"),
  probeAudioTracks: (source: string) =>
    req<{ tracks: AudioTrackInfo[]; default_track: number | null }>("/api/media/audio-tracks", {
      method: "POST",
      body: JSON.stringify({ source }),
    }),
  listBanners: () => req<{ banners: BannerAsset[]; folder: string }>("/api/banners"),
  listMusic: () => req<{ music: MusicTrack[]; items?: MusicTrack[]; folder: string }>("/api/music"),
  uploadMusic: async (file: File) => {
    await initSession();
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch("/api/music/upload", {
      method: "POST",
      credentials: "same-origin",
      headers: authHeaders(),
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки (${resp.status})`, data.code);
    }
    return data as { ok: boolean; uploaded: MusicTrack; music: MusicTrack[]; items?: MusicTrack[] };
  },
  deleteMusic: (filename: string) =>
    req<{ ok: boolean; deleted?: boolean; music: MusicTrack[]; items?: MusicTrack[] }>(
      "/api/music/" + encodeURIComponent(filename), { method: "DELETE" },
    ),
  uploadBanner: async (file: File) => {
    await initSession();
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch("/api/banners/upload", {
      method: "POST",
      credentials: "same-origin",
      headers: authHeaders(),
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки (${resp.status})`, data.code);
    }
    return data as { ok: boolean; uploaded: BannerAsset; banners: BannerAsset[] };
  },
  uploadClipOverlay: async (projectId: string, clipId: string, file: File, draft = false) => {
    await initSession();
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch(
      `/api/projects/${encodeURIComponent(projectId)}/clips/${encodeURIComponent(clipId)}/overlay-image${draft ? "?draft=true" : ""}`,
      {
        method: "POST",
        credentials: "same-origin",
        headers: authHeaders(),
        body: fd,
      }
    );
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки картинки (${resp.status})`, data.code);
    }
    return data as { path: string; url: string };
  },
  openBannersFolder: () => req<{ ok: boolean; folder: string }>("/api/banners/open-folder", { method: "POST" }),
  openUrl: (url: string) =>
    req<{ ok: boolean }>("/api/open-url", {
      method: "POST",
      body: JSON.stringify({ url }),
    }),
  listRetentions: () => req<{ retentions: RetentionVideoItem[]; folder: string }>("/api/retentions"),
  uploadRetention: async (file: File) => {
    await initSession();
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch("/api/retentions", {
      method: "POST",
      credentials: "same-origin",
      headers: authHeaders(),
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки (${resp.status})`, data.code);
    }
    return data as { ok: boolean; uploaded: RetentionVideoItem; retentions: RetentionVideoItem[] };
  },
  uploadRetentions: async (files: File[]) => {
    await initSession();
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    const resp = await fetch("/api/retentions", {
      method: "POST",
      credentials: "same-origin",
      // Content-Type не задаём: браузер сам проставит multipart boundary.
      headers: authHeaders(),
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки (${resp.status})`, data.code);
    }
    return data as {
      ok: boolean;
      uploaded: RetentionVideoItem | null;
      uploaded_items?: RetentionVideoItem[];
      retentions: RetentionVideoItem[];
      errors?: string[];
    };
  },
  uploadCookiesFile: async (file: File) => {
    await initSession();
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch("/api/settings/cookies-file", {
      method: "POST",
      credentials: "same-origin",
      headers: authHeaders(),
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new ApiError(data.detail || `Ошибка загрузки cookies.txt (${resp.status})`, data.code);
    }
    return data as { ok: boolean; cookies_file_exists: boolean; cookies_count: number };
  },
  deleteCookiesFile: () =>
    req<{ ok: boolean; cookies_file_exists: boolean }>("/api/settings/cookies-file", {
      method: "DELETE",
    }),
  deleteRetention: (filename: string) =>
    req<{ ok: boolean; retentions: RetentionVideoItem[] }>(`/api/retentions/${encodeURIComponent(filename)}`, {
      method: "DELETE",
    }),
  getRetentionGeneratorMeta: () => req<RetentionGeneratorMeta>("/api/retentions/generator/meta"),
  retentionGeneratorPreviewUrl: (params: { scene: string; palette: string; seed: number; aspect: string }) => {
    const qs = new URLSearchParams({
      scene: params.scene,
      palette: params.palette,
      seed: String(params.seed),
      aspect: params.aspect,
    });
    return `/api/retentions/generator/preview?${qs.toString()}`;
  },
  startRetentionGenerator: (payload: RetentionGeneratorStartPayload) =>
    req<{ ok: boolean; job_id: string; status: string; seed: number; name: string }>(
      "/api/retentions/generator/start",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  getRetentionGeneratorStatus: (jobId: string) =>
    req<RetentionGeneratorStatus>(`/api/retentions/generator/status/${encodeURIComponent(jobId)}`),
  cancelRetentionGenerator: (jobId: string) =>
    req<RetentionGeneratorStatus>(`/api/retentions/generator/cancel/${encodeURIComponent(jobId)}`, {
      method: "POST",
    }),
  openProjectFolder: (projectId: string) =>
    req<{ ok: boolean; folder: string; opened_path?: string }>(`/api/projects/${encodeURIComponent(projectId)}/open-folder`, {
      method: "POST",
    }),
  revealClipFile: (clipId: string) =>
    req<{ ok: boolean; path: string }>(`/api/clips/${encodeURIComponent(clipId)}/reveal`, {
      method: "POST",
    }),
  listProjects: () =>
    req<{
      projects: Project[];
      jobs?: Project[];
      queue_total?: number;
      blocking_job?: BlockingJobInfo | null;
      queued_jobs?: QueuedJobSummary[];
    }>("/api/projects"),
  createProject: (source: string, config: StudioConfig, title?: string) =>
    req<{
      project: Project;
      clips: Clip[];
      queue_position?: number | null;
      queue_total?: number;
      blocking_job?: BlockingJobInfo | null;
      queued_jobs?: QueuedJobSummary[];
    }>("/api/projects", {
      method: "POST",
      body: JSON.stringify({ source, config, title }),
    }),
  getProject: (id: string) =>
    req<{
      project: Project;
      clips: Clip[];
      logs?: string[];
      batch_rerender?: BatchRerenderStatus | null;
      queue_position?: number | null;
      queue_total?: number;
      blocking_job?: BlockingJobInfo | null;
      queued_jobs?: QueuedJobSummary[];
    }>(`/api/projects/${id}`),
  rerenderAllClips: (
    projectId: string,
    clipIds?: string[] | null,
    overrides?: Partial<StudioConfig>
  ) =>
    req<{ ok: boolean; batch: BatchRerenderStatus }>(
      `/api/projects/${encodeURIComponent(projectId)}/rerender-all`,
      {
        method: "POST",
        body: JSON.stringify({
          clip_ids: clipIds && clipIds.length > 0 ? clipIds : null,
          overrides: overrides || {},
        }),
      }
    ),
  randomizeProjectStyles: (projectId: string, rerender = false) =>
    req<{
      ok: boolean;
      updated: number;
      clips: Clip[];
      styles: Partial<StudioConfig>[];
      rerender: boolean;
      batch?: BatchRerenderStatus;
    }>(`/api/projects/${encodeURIComponent(projectId)}/randomize-styles`, {
      method: "POST",
      body: JSON.stringify({ rerender }),
    }),
  getRerenderAllStatus: (projectId: string) =>
    req<{ batch: BatchRerenderStatus | null }>(
      `/api/projects/${encodeURIComponent(projectId)}/rerender-all/status`
    ),
  cancelRerenderAll: (projectId: string) =>
    req<{ ok: boolean; cancelled: boolean; batch: BatchRerenderStatus | null }>(
      `/api/projects/${encodeURIComponent(projectId)}/rerender-all/cancel`,
      { method: "POST" }
    ),
  getCacheStats: () => req<CacheStats>("/api/cache/stats"),
  clearSourceCache: () =>
    req<{ ok: boolean; cleared_count: number; freed_bytes: number; stats: CacheStats }>(
      "/api/cache/clear",
      { method: "POST" }
    ),
  renameProject: (id: string, title: string) =>
    req<{ project: Project }>(`/api/projects/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),
  prioritizeJob: (id: string, forceNow = false) =>
    req<{
      ok: boolean;
      force_now: boolean;
      project: Project;
      queue_total: number;
      blocking_job: BlockingJobInfo | null;
      queued_jobs: QueuedJobSummary[];
    }>(`/api/jobs/${id}/prioritize`, {
      method: "POST",
      body: JSON.stringify({ force_now: forceNow }),
    }),
  clearQueue: () =>
    req<{
      ok: boolean;
      cleared: number;
      cleared_ids: string[];
      projects: Project[];
      queue_total: number;
      blocking_job: BlockingJobInfo | null;
      queued_jobs: QueuedJobSummary[];
    }>("/api/jobs/clear-queue", { method: "POST" }),
  resumeJob: (id: string, restart = false) =>
    req<{ resumed: boolean; restart: boolean; project: Project }>(`/api/jobs/${id}/resume`, {
      method: "POST",
      body: JSON.stringify({ restart }),
    }),
  cancelProject: (id: string) =>
    req<{
      cancelled: boolean;
      project: Project;
      queue_total?: number;
      blocking_job?: BlockingJobInfo | null;
      queued_jobs?: QueuedJobSummary[];
    }>(`/api/projects/${id}/cancel`, { method: "POST" }),
  getErrorReport: (projectId?: string) =>
    req<{
      app_version: string;
      os: string;
      hardware: string;
      proxy_status: string;
      mode: string;
      logs_tail: string[];
      traceback: string;
      report_text: string;
    }>(projectId ? `/api/projects/${projectId}/error-report` : "/api/error-report"),
  deleteProject: (id: string) => req<{ deleted: boolean }>(`/api/projects/${id}`, { method: "DELETE" }),
  getClipEditor: (clipId: string) =>
    req<ClipEditorData>(`/api/clips/${clipId}/editor-data`),
  getClipFilmstrip: (clipId: string) =>
    req<{ frames: string[]; min_start: number; max_end: number }>(`/api/clips/${clipId}/filmstrip`),
  patchClip: (
    clipId: string,
    payload: {
      title?: string;
      start_sec?: number;
      end_sec?: number;
      words?: Clip["words"];
      overrides?: Partial<StudioConfig>;
    }
  ) =>
    req<{ clip: Clip }>(`/api/clips/${clipId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  rerenderClip: (
    clipId: string,
    overrides: Partial<StudioConfig>,
    extra?: { title?: string; start_sec?: number; end_sec?: number; words?: Clip["words"] }
  ) =>
    req<{ clip: Clip }>(`/api/clips/${clipId}/edit-and-rerender`, {
      method: "POST",
      body: JSON.stringify({ overrides, ...(extra || {}) }),
    }),
  cancelClipRerender: (clipId: string) =>
    req<{ clip: Clip }>(`/api/clips/${clipId}/cancel`, { method: "POST" }),
  getPublishAccounts: (refresh = false) =>
    req<{
      ok: boolean;
      accounts: ZernioAccount[];
      platforms: string[];
      error: string;
    }>(`/api/publish/accounts${refresh ? "?refresh=true" : ""}`),
  generateClipCaption: (clipId: string) =>
    req<{ caption: string }>(`/api/clips/${clipId}/caption`, { method: "POST" }),
  publishClip: (
    clipId: string,
    payload: {
      platforms: string[];
      account_id?: string | null;
      title: string;
      caption: string;
      schedule_at: string | null;
    }
  ) =>
    req<{ ok: boolean; scheduled_at: string | null; clip?: Clip }>(`/api/clips/${clipId}/publish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  schedulePreview: (payload: {
    clip_ids: string[];
    mode: "interval" | "spread_days";
    start_at: string | null;
    min_hours: number;
    max_hours: number;
    days: number;
    active_hours_enabled: boolean;
    active_start_hour?: number;
    active_end_hour?: number;
  }) =>
    req<{ items: SchedulePreviewItem[] }>("/api/publish/schedule-preview", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  startBatchReels: (payload: {
    items: Array<{ clip_id: string; scheduled_at: string | null; caption: string }>;
    account_id: string | null;
    caption_mode: "title" | "template" | "ai";
    hashtags_template: string;
    force?: boolean;
  }) =>
    req<BatchReelsJob>("/api/publish/batch-reels", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getBatchReels: (jobId: string) => req<BatchReelsJob>(`/api/publish/batch/${jobId}`),
  cancelBatchReels: (jobId: string) =>
    req<BatchReelsJob>(`/api/publish/batch/${jobId}/cancel`, { method: "POST" }),
  testRender: (payload: {
    clip_id?: string | null;
    source?: string | null;
    config: StudioConfig;
    start_sec?: number;
  }) =>
    req<{
      filename: string;
      preview_url: string;
      duration: number;
      webcam_region?: [number, number, number, number] | null;
    }>("/api/preview/test-render", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  grabWebcamFrame: (source: string, base_time?: number, project_id?: string) =>
    req<{
      frame_url: string;
      width: number;
      height: number;
    }>("/api/webcam/frame", {
      method: "POST",
      body: JSON.stringify({ source, base_time, project_id }),
    }),
  autoDetectWebcam: (source: string, base_time?: number, project_id?: string) =>
    req<{
      found: boolean;
      bbox: [number, number, number, number] | null;
      method: string | null;
      source: string | null;
      confidence: number | null;
      frame_url: string;
      width?: number;
      height?: number;
    }>("/api/webcam/auto-detect", {
      method: "POST",
      body: JSON.stringify({ source, base_time, project_id }),
    }),
  listPresets: () => req<{ presets: Preset[] }>("/api/presets"),
  savePreset: (name: string, config: StudioConfig) =>
    req<{ preset: Preset; presets: Preset[] }>("/api/presets", {
      method: "POST",
      body: JSON.stringify({ name, config }),
    }),
  updatePreset: (id: string, payload: { name?: string; config?: StudioConfig }) =>
    req<{ preset: Preset; presets: Preset[] }>(`/api/presets/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deletePreset: (id: string) =>
    req<{ deleted: boolean; presets?: Preset[] }>(`/api/presets/${id}`, { method: "DELETE" }),
  checkSourceCache: (url: string, maxQuality = "1080p") =>
    req<{ cached: boolean; height: number; title: string; key?: string }>(
      `/api/source-cache/check?url=${encodeURIComponent(url)}&max_quality=${encodeURIComponent(maxQuality)}`
    ),
  getSettings: () => req<{ settings: StudioSettings }>("/api/settings"),
  saveSettings: (payload: Record<string, unknown>) =>
    req<{ settings: StudioSettings }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  getOnboardingDrives: () => req<{ drives: StorageDriveInfo[] }>("/api/onboarding/drives"),
  completeOnboarding: (storage_root: string) =>
    req<{ ok: boolean; settings: StudioSettings }>("/api/onboarding/complete", {
      method: "POST",
      body: JSON.stringify({ storage_root }),
    }),
  updateYtdlp: () => req<{ ok: boolean; version: string }>("/api/tools/update-ytdlp", { method: "POST" }),
  testProxy: (proxy?: string) =>
    req<{ ok: boolean; proxy: string; detail: string }>("/api/network/test-proxy", {
      method: "POST",
      body: JSON.stringify({ proxy: proxy || "" }),
    }),
  getDiagnosticsReport: () => req<{ report: string }>("/api/diagnostics/report"),
  repairSystem: () => req<RepairResult>("/api/system/repair", { method: "POST" }),
  repairStart: () => req<RepairStatus>("/api/system/repair/start", { method: "POST" }),
  repairStatus: () => req<RepairStatus>("/api/system/repair/status"),
  cudaStatus: () => req<CudaStatus>("/api/cuda/status"),
  cudaInstall: () => req<CudaStatus>("/api/cuda/install", { method: "POST" }),
  vulkanStatus: () => req<VulkanStatus>("/api/vulkan/status"),
  vulkanInstall: () => req<VulkanStatus>("/api/vulkan/install", { method: "POST" }),
  downloaderProbe: (url: string) =>
    req<DownloaderProbeResult>("/api/downloader/probe", {
      method: "POST",
      body: JSON.stringify({ url }),
    }),
  downloaderStart: (payload: {
    url: string;
    mode: "video" | "audio" | "thumbnail";
    quality?: string;
    start_time?: string;
    end_time?: string;
    filename?: string;
    title?: string;
    thumbnail?: string;
  }) =>
    req<{ ok: boolean; task: DownloaderTask; downloads_dir: string }>("/api/downloader/start", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  downloaderTasks: () =>
    req<{ tasks: DownloaderTask[]; downloads_dir: string }>("/api/downloader/tasks"),
  downloaderCancel: (taskId: string) =>
    req<{ ok: boolean; task: DownloaderTask }>(`/api/downloader/cancel/${encodeURIComponent(taskId)}`, {
      method: "POST",
    }),
  downloaderOpenFolder: (path?: string) =>
    req<{ ok: boolean; folder: string; opened_path: string }>("/api/downloader/open-folder", {
      method: "POST",
      body: JSON.stringify({ path: path || null }),
    }),
  getModels: () => req<ModelsListResponse>("/api/models"),
  downloadModel: (key: string) =>
    req<{ model: ModelsListResponse["models"][number] }>(`/api/models/${encodeURIComponent(key)}/download`, {
      method: "POST",
    }),
  deleteModel: (key: string) =>
    req<{ ok: boolean }>(`/api/models/${encodeURIComponent(key)}`, { method: "DELETE" }),
  youtubeLogin: () =>
    req<{ ok: boolean; logged_in: boolean; cookies_count: number; error?: string }>("/api/youtube/login", {
      method: "POST",
    }),
  youtubeLogout: () =>
    req<{ ok: boolean; youtube_auth_ok: boolean }>("/api/youtube/logout", {
      method: "POST",
    }),
  startBot: () => req<{ running: boolean; pid: number }>("/api/bot/start", { method: "POST" }),
  stopBot: () => req<{ running: boolean }>("/api/bot/stop", { method: "POST" }),

  exportProjectToBot: (payload: {
    project_id: string;
    project_name: string;
    clip_ids: string[];
    hashtags_template: string;
    chat_id?: string;
  }) =>
    req<{ job: BotExportJob }>("/api/bot/export-project", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  botExportStatus: (jobId: string) =>
    req<{ job: BotExportJob }>(`/api/bot/export/${jobId}`),
  cancelBotExport: (jobId: string) =>
    req<{ job: BotExportJob }>(`/api/bot/export/${jobId}/cancel`, {
      method: "POST",
    }),

  streamers: () => req<{ streamers: Streamer[] }>("/api/streamers"),
  createStreamer: (payload: {
    url: string;
    name?: string;
    auto_start: boolean;
    check_interval_min: number;
    preset: Partial<StudioConfig>;
    live_capture_minutes?: number;
    notify_live?: boolean;
    auto_capture_live?: boolean;
    enabled?: boolean;
  }) =>
    req<{ streamer: Streamer; streamers: Streamer[] }>("/api/streamers", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  patchStreamer: (
    streamerId: string,
    payload: Partial<{
      name: string;
      url: string;
      auto_start: boolean;
      auto_clip: boolean;
      check_interval_min: number;
      preset: Partial<StudioConfig>;
      new_vod_found: boolean;
      enabled: boolean;
      live_capture_minutes: number;
      notify_live: boolean;
      auto_capture_live: boolean;
    }>
  ) =>
    req<{ streamer: Streamer; streamers: Streamer[] }>(
      `/api/streamers/${encodeURIComponent(streamerId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
      }
    ),
  deleteStreamer: (streamerId: string) =>
    req<{ deleted: boolean; streamers: Streamer[] }>(
      `/api/streamers/${encodeURIComponent(streamerId)}`,
      { method: "DELETE" }
    ),
  checkStreamers: (streamerId?: string) =>
    req<{ results: unknown[]; streamers: Streamer[] }>("/api/streamers/check", {
      method: "POST",
      body: JSON.stringify(streamerId ? { streamer_id: streamerId } : {}),
    }),
  checkStreamer: (streamerId: string) =>
    req<{ results: unknown[]; streamers: Streamer[] }>(
      `/api/streamers/${encodeURIComponent(streamerId)}/check`,
      { method: "POST" }
    ),
  cutLatestStreamerVod: (streamerId: string) =>
    req<{ project: Project; streamer: Streamer }>(
      `/api/streamers/${encodeURIComponent(streamerId)}/cut-latest`,
      { method: "POST" }
    ),
  liveCaptures: () =>
    req<{
      captures: LiveCapture[];
      active: LiveCapture[];
      active_count?: number;
      max_concurrent?: number;
    }>("/api/live-capture"),
  startStreamerLiveCapture: (streamerId: string, durationMinutes?: number) =>
    req<{ ok: boolean; capture: LiveCapture; capture_id: string }>(
      `/api/streamers/${encodeURIComponent(streamerId)}/live-capture/start`,
      {
        method: "POST",
        body: JSON.stringify(
          durationMinutes != null ? { duration_minutes: durationMinutes } : {}
        ),
      }
    ),
  startLiveCaptureUrl: (payload: {
    url: string;
    duration_minutes?: number;
    config?: Partial<StudioConfig>;
    live_title?: string;
    streamer_name?: string;
  }) =>
    req<{ ok: boolean; capture: LiveCapture; capture_id: string }>(
      "/api/live-capture/start",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  stopLiveCapture: (captureId: string) =>
    req<{ ok: boolean; capture: LiveCapture; capture_id: string }>(
      `/api/live-capture/${encodeURIComponent(captureId)}/stop`,
      { method: "POST" }
    ),
  cancelLiveCapture: (captureId: string) =>
    req<{ ok: boolean; capture: LiveCapture; capture_id: string }>(
      `/api/live-capture/${encodeURIComponent(captureId)}/cancel`,
      { method: "POST" }
    ),
  getUpdateStatus: () => req<UpdateStatus>("/api/update/status"),
  checkUpdate: () => req<UpdateStatus>("/api/update/check", { method: "POST" }),
  downloadUpdate: () => req<UpdateStatus>("/api/update/download", { method: "POST" }),
  installUpdate: () => req<{ ok: boolean; installing: boolean }>("/api/update/install", { method: "POST" }),
  aiDiagnose: (payload: { job_id?: string; error?: string; logs?: string[] }) =>
    req<AiDiagnosis>("/api/ai/diagnose", { method: "POST", body: JSON.stringify(payload) }),
  aiAction: (action_id: string, job_id?: string) =>
    req<AiActionResult>("/api/ai/action", {
      method: "POST",
      body: JSON.stringify({ action_id, job_id }),
    }),
  aiClipCopy: (payload: {
    transcript?: string;
    style?: string;
    job_id?: string;
    clip_id?: string;
  }) => req<AiClipCopy>("/api/ai/clip-copy", { method: "POST", body: JSON.stringify(payload) }),
};

export async function nativePickVideo(): Promise<string | null> {
  if (window.pywebview?.api?.pick_video) {
    return await window.pywebview.api.pick_video();
  }
  return null;
}

export async function nativePickFolder(): Promise<string | null> {
  if (window.pywebview?.api?.pick_folder) {
    return await window.pywebview.api.pick_folder();
  }
  return null;
}

export async function nativePickFile(title?: string): Promise<string | null> {
  if (window.pywebview?.api?.pick_file) {
    return await window.pywebview.api.pick_file(title);
  }
  return null;
}

export async function nativeRevealFile(path: string): Promise<void> {
  if (window.pywebview?.api?.reveal_file) {
    await window.pywebview.api.reveal_file(path);
  }
}
