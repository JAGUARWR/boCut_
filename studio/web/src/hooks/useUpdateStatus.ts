import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { UpdateStatus } from "../types";

const POLLING_STATUSES = new Set(["checking", "downloading", "verifying", "installing"]);

export type UpdateController = ReturnType<typeof useUpdateStatus>;

export function useUpdateStatus() {
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mountedRef = useRef(true);

  const refresh = useCallback(async () => {
    try {
      const next = await api.getUpdateStatus();
      if (mountedRef.current) setStatus(next);
    } catch {
      /* проверка обновлений не должна мешать работе */
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void refresh();
    return () => {
      mountedRef.current = false;
    };
  }, [refresh]);

  useEffect(() => {
    const state = status?.status;
    if (!state || !POLLING_STATUSES.has(state)) return;
    const delay = state === "checking" ? 1500 : 1000;
    const timer = window.setInterval(() => {
      if (!document.hidden) void refresh();
    }, delay);
    return () => window.clearInterval(timer);
  }, [status?.status, refresh]);

  const check = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const next = await api.checkUpdate();
      if (mountedRef.current) setStatus(next);
    } catch (exc) {
      if (mountedRef.current) setError(exc instanceof Error ? exc.message : "Не удалось проверить обновления");
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }, []);

  const download = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const next = await api.downloadUpdate();
      if (mountedRef.current) setStatus(next);
    } catch (exc) {
      if (mountedRef.current) setError(exc instanceof Error ? exc.message : "Не удалось скачать обновление");
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }, []);

  const install = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      await api.installUpdate();
    } catch (exc) {
      if (mountedRef.current) setError(exc instanceof Error ? exc.message : "Не удалось запустить установщик");
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }, []);

  return { status, busy, error, refresh, check, download, install };
}
