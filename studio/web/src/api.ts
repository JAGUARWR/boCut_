import type {
  AssetsInfo,
  Clip,
  HealthInfo,
  Preset,
  Project,
  StudioConfig,
  StudioSettings,
} from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Ошибка ${resp.status}`);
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
  rerenderClip: (clipId: string, overrides: Partial<StudioConfig>) =>
    req<{ clip: Clip }>(`/api/clips/${clipId}/rerender`, {
      method: "POST",
      body: JSON.stringify({ overrides }),
    }),
  getPublishAccounts: (refresh = false) =>
    req<{
      ok: boolean;
      accounts: Array<{ id: string; platform: string; username: string; display_name: string }>;
      platforms: string[];
      error: string;
    }>(`/api/publish/accounts${refresh ? "?refresh=true" : ""}`),
  generateClipCaption: (clipId: string) =>
    req<{ caption: string }>(`/api/clips/${clipId}/caption`, { method: "POST" }),
  publishClip: (
    clipId: string,
    payload: { platforms: string[]; title: string; caption: string; schedule_at: string | null }
  ) =>
    req<{ ok: boolean; scheduled_at: string | null; clip?: Clip }>(`/api/clips/${clipId}/publish`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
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
  updateYtdlp: () => req<{ ok: boolean; version: string }>("/api/ytdlp/update", { method: "POST" }),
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
