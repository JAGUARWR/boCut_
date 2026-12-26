import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { HyperframesStatus } from "../types";

export interface HyperframesController {
  status: HyperframesStatus | null;
  loading: boolean;
  busy: boolean;
  error: string;
  refresh: () => Promise<HyperframesStatus | null>;
  install: (force?: boolean) => Promise<HyperframesStatus | null>;
  cancel: () => Promise<HyperframesStatus | null>;
  remove: () => Promise<HyperframesStatus | null>;
}

/** Статус локального рантайма HyperFrames с опросом во время установки. */
export function useHyperframesStatus(): HyperframesController {
  const [status, setStatus] = useState<HyperframesStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const aliveRef = useRef(true);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const refresh = useCallback(async (): Promise<HyperframesStatus | null> => {
    try {
      const res = await api.hyperframesStatus();
      if (aliveRef.current) {
        setStatus(res && typeof res === "object" ? res : null);
        if (res && typeof res === "object" && res.error) setError(String(res.error));
      }
      return res && typeof res === "object" ? res : null;
    } catch (e) {
      if (aliveRef.current) {
        setError(e instanceof Error ? e.message : "Не удалось получить статус HyperFrames");
      }
      return null;
    } finally {
      if (aliveRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const installing = Boolean(status?.installing);
  useEffect(() => {
    if (!installing) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void refresh();
    }, 900);
    return () => window.clearInterval(timer);
  }, [installing, refresh]);

  const install = useCallback(async (force = false): Promise<HyperframesStatus | null> => {
    setError("");
    setBusy(true);
    try {
      const res = await api.hyperframesInstall(force);
      if (aliveRef.current) {
        setStatus(res && typeof res === "object" ? res : null);
        if (res?.error) setError(String(res.error));
      }
      return res && typeof res === "object" ? res : null;
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Не удалось запустить установку HyperFrames";
      if (aliveRef.current) setError(msg);
      return null;
    } finally {
      if (aliveRef.current) setBusy(false);
    }
  }, []);

  const cancel = useCallback(async (): Promise<HyperframesStatus | null> => {
    setError("");
    try {
      const res = await api.hyperframesCancel();
      if (aliveRef.current) setStatus(res && typeof res === "object" ? res : null);
      return res && typeof res === "object" ? res : null;
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Не удалось отменить установку HyperFrames";
      if (aliveRef.current) setError(msg);
      return null;
    }
  }, []);

  const remove = useCallback(async (): Promise<HyperframesStatus | null> => {
    setError("");
    setBusy(true);
    try {
      const res = await api.hyperframesRemove();
      if (aliveRef.current) {
        setStatus(res && typeof res === "object" ? res : null);
        if (res?.error) setError(String(res.error));
      }
      return res && typeof res === "object" ? res : null;
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Не удалось удалить HyperFrames";
      if (aliveRef.current) setError(msg);
      return null;
    } finally {
      if (aliveRef.current) setBusy(false);
    }
  }, []);

  return { status, loading, busy, error, refresh, install, cancel, remove };
}
