import { useCallback, useEffect, useState } from "react";

import { api } from "../api";

export const UI_SCALE_OPTIONS = [0.8, 0.9, 1, 1.1, 1.2] as const;
export const UI_SCALE_STORAGE_KEY = "bocut_ui_scale";
export const UI_SCALE_EVENT = "bocut-ui-scale";
const UI_SCALE_SAVE_DELAY_MS = 500;

let saveTimer: number | null = null;
let pendingScale: number | null = null;
let userMutationEpoch = 0;

export function normalizeUiScale(value: unknown): number {
  if (value == null || value === "") return 1;
  const num = Number(value);
  if (!Number.isFinite(num)) return 1;
  return UI_SCALE_OPTIONS.reduce(
    (best, option) => (Math.abs(option - num) < Math.abs(best - num) ? option : best),
    1
  );
}

export function getUiScale(): number {
  try {
    return normalizeUiScale(window.localStorage.getItem(UI_SCALE_STORAGE_KEY));
  } catch {
    return 1;
  }
}

export function applyUiScale(scale: number): number {
  const next = normalizeUiScale(scale);
  document.documentElement.style.setProperty("--ui-scale", String(next));
  try {
    window.localStorage.setItem(UI_SCALE_STORAGE_KEY, String(next));
  } catch {
    /* приватный режим WebView2 может запрещать storage */
  }
  window.dispatchEvent(new CustomEvent(UI_SCALE_EVENT, { detail: next }));
  return next;
}

/** Сохраняет масштаб на бэкенде с дебаунсом (частые Ctrl +/- не спамят API). */
export function persistUiScale(scale: number): void {
  userMutationEpoch += 1;
  pendingScale = normalizeUiScale(scale);
  if (saveTimer !== null) window.clearTimeout(saveTimer);
  saveTimer = window.setTimeout(() => {
    const value = pendingScale;
    pendingScale = null;
    saveTimer = null;
    if (value === null) return;
    void api.saveSettings({ UI_SCALE: String(value) }).catch(() => {
      /* сервер может быть ещё не готов; локальное значение останется */
    });
  }, UI_SCALE_SAVE_DELAY_MS);
}

/** Загружает масштаб с бэкенда; при отсутствии переносит текущий local value. */
export async function loadUiScale(): Promise<number> {
  const epochBeforeLoad = userMutationEpoch;
  try {
    const res = await api.getSettings();
    if (userMutationEpoch !== epochBeforeLoad) return getUiScale();
    const raw = String(res.settings?.UI_SCALE ?? "").trim();
    if (raw) return applyUiScale(normalizeUiScale(raw));
  } catch {
    if (userMutationEpoch !== epochBeforeLoad) return getUiScale();
    return applyUiScale(getUiScale());
  }
  if (userMutationEpoch !== epochBeforeLoad) return getUiScale();
  const local = getUiScale();
  persistUiScale(local);
  return applyUiScale(local);
}

export function stepUiScale(direction: -1 | 1): number {
  const current = getUiScale();
  const idx = UI_SCALE_OPTIONS.indexOf(current as (typeof UI_SCALE_OPTIONS)[number]);
  const nextIdx = Math.max(0, Math.min(UI_SCALE_OPTIONS.length - 1, (idx < 0 ? 2 : idx) + direction));
  const next = applyUiScale(UI_SCALE_OPTIONS[nextIdx]);
  persistUiScale(next);
  return next;
}

export function useUiScale(): { scale: number; setScale: (value: number) => void } {
  const [scale, setScaleState] = useState<number>(() => getUiScale());

  useEffect(() => {
    const sync = (event: Event) => {
      const detail = (event as CustomEvent<number>).detail;
      setScaleState(normalizeUiScale(detail ?? getUiScale()));
    };
    window.addEventListener(UI_SCALE_EVENT, sync);
    return () => window.removeEventListener(UI_SCALE_EVENT, sync);
  }, []);

  const setScale = useCallback((value: number) => {
    const next = applyUiScale(value);
    persistUiScale(next);
    setScaleState(next);
  }, []);

  return { scale, setScale };
}

export function isEditableTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName?.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable === true;
}
