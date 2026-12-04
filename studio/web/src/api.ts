import type {
  AssetsInfo,
  BatchReelsJob,
  Clip,
  ClipEditorData,
  HealthInfo,
  Preset,
  Project,
  SchedulePreviewItem,
  StorageDriveInfo,
  StudioConfig,
  StudioSettings,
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

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new ApiError(data.detail || `Ошибка ${resp.status}`, data.code);
  }
  return data as T;
}

export const api = {
  health: (refreshHw = false) =>
    req<HealthInfo>(`/api/health${refreshHw ? "?refresh_hw=true" : ""}`),
  assets: () => req<AssetsInfo>("/api/assets"),
  listProjects: () => req<{ projects: Project[] }>("/api/projects"),
  createProject: (source: string, config: StudioConfig, title?: string) =>
    req<{ project: Project; clips: Clip[] }>("/api/projects", {
      method: "POST",
      body: JSON.stringify({ source, config, title }),
    }),
  getProject: (id: string) =>
    req<{ project: Project; clips: Clip[]; logs?: string[] }>(`/api/projects/${id}`),
  cancelProject: (id: string) =>
    req<{ cancelled: boolean; project: Project }>(`/api/projects/${id}/cancel`, { method: "POST" }),
  deleteProject: (id: string) => req<{ deleted: boolean }>(`/api/projects/${id}`, { method: "DELETE" }),
  getClipEditor: (clipId: string) =>
    req<ClipEditorData>(`/api/clips/${clipId}/editor`),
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
    req<{ clip: Clip }>(`/api/clips/${clipId}/rerender`, {
      method: "POST",
      body: JSON.stringify({ overrides, ...(extra || {}) }),
    }),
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
      method: "PUT",
      body: JSON.stringify({ name, config }),
    }),
  deletePreset: (id: string) => req<{ deleted: boolean }>(`/api/presets/${id}`, { method: "DELETE" }),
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
  updateYtdlp: () => req<{ ok: boolean; version: string }>("/api/ytdlp/update", { method: "POST" }),
  youtubeLogin: () =>
    req<{ ok: boolean; logged_in: boolean; cookies_count: number }>("/api/youtube/login", {
      method: "POST",
    }),
  youtubeLogout: () =>
    req<{ ok: boolean; youtube_auth_ok: boolean }>("/api/youtube/logout", {
      method: "POST",
    }),
  startBot: () => req<{ running: boolean; pid: number }>("/api/bot/start", { method: "POST" }),
  stopBot: () => req<{ running: boolean }>("/api/bot/stop", { method: "POST" }),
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
