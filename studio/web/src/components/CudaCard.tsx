import React, { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Cpu, Download, Loader2, RotateCcw, Zap } from "lucide-react";
import { api } from "../api";
import type { CudaStatus } from "../types";

/**
 * Карточка «Ускорение речи на GPU (NVIDIA CUDA)».
 * Докачка DLL идёт в %LOCALAPPDATA%\boCut\bin и не увеличивает Setup.exe.
 */
export const CudaCard: React.FC = () => {
  const [status, setStatus] = useState<CudaStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const timer = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (timer.current !== null) {
      window.clearInterval(timer.current);
      timer.current = null;
    }
  }, []);

  const load = useCallback(async () => {
    try {
      const res = await api.cudaStatus();
      setStatus(res);
      setErr(res.error || "");
      return res;
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Не удалось получить статус CUDA");
      return null;
    }
  }, []);

  const startPolling = useCallback(() => {
    stopPolling();
    timer.current = window.setInterval(() => {
      if (document.hidden) return;
      void load().then((res) => {
        if (res && !res.installing) {
          stopPolling();
          setBusy(false);
        }
      });
    }, 1000);
  }, [load, stopPolling]);

  useEffect(() => {
    void load().then((res) => {
      if (res?.installing) {
        setBusy(true);
        startPolling();
      }
    });
    return stopPolling;
  }, [load, startPolling, stopPolling]);

  const handleInstall = async () => {
    setErr("");
    setBusy(true);
    try {
      const res = await api.cudaInstall();
      setStatus(res);
      if (res.error) setErr(res.error);
      if (res.installing) startPolling();
      else setBusy(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Ошибка установки CUDA");
      setBusy(false);
    }
  };

  const installing = Boolean(status?.installing) || busy;
  const ready = Boolean(status?.cuda_ready);
  const hasGpu = Boolean(status?.has_nvidia_gpu);
  const pct = Math.max(0, Math.min(100, Math.round(status?.progress_pct ?? 0)));

  return (
    <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-white flex items-center gap-2">
            <Zap className="w-4 h-4" />
            Ускорение речи на GPU (NVIDIA CUDA)
          </h2>
          <p className="text-[13px] text-[#A1A1AA] mt-1 leading-snug">
            Устанавливается автоматически при первой нарезке или вручную здесь. Файлы сохраняются в папку
            данных приложения и не входят в установщик.
          </p>
        </div>

        {ready ? (
          <span className="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#18181B] border border-white/[0.12] text-[13px] text-[#F3F4F6]">
            <CheckCircle2 className="w-3.5 h-3.5" />
            Активно (CUDA)
          </span>
        ) : hasGpu && !installing ? (
          <button
            type="button"
            onClick={() => void handleInstall()}
            className="shrink-0 px-3.5 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center justify-center gap-1.5 transition"
          >
            <Download className="w-3.5 h-3.5" />
            {status?.error ? "Повторить" : "Установить CUDA для GPU"}
          </button>
        ) : null}
      </div>

      {!status && !err && (
        <div className="text-[13px] text-[#A1A1AA] inline-flex items-center gap-1.5">
          <Loader2 className="w-3.5 h-3.5 animate-spin" />
          Проверяю видеокарту…
        </div>
      )}

      {status && !hasGpu && (
        <div className="text-[13px] text-[#9CA3AF] inline-flex items-center gap-1.5">
          <Cpu className="w-3.5 h-3.5" />
          Видеокарта NVIDIA не обнаружена — распознавание работает на CPU
        </div>
      )}

      {installing && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[13px] text-[#A1A1AA]">
            <span className="truncate">{status?.stage || "Загрузка CUDA…"}</span>
            <span className="tabular-nums text-[#F3F4F6]">{pct}%</span>
          </div>
          <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
            <div
              className="h-full bg-[#FAFAFA] transition-[width] duration-300"
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      )}

      {ready && status?.dll_dir && (
        <div className="text-[13px] text-[#9CA3AF] font-mono truncate" title={status.dll_dir}>
          {status.dll_dir}
        </div>
      )}

      {err && (
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#E8A0A0]">
          <span className="min-w-0 break-words">{err}</span>
          {hasGpu && !installing && (
            <button
              type="button"
              onClick={() => void handleInstall()}
              className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#18181B] border border-white/[0.08] text-[#D4D4D8]"
            >
              <RotateCcw className="w-3 h-3" />
              Повторить
            </button>
          )}
        </div>
      )}
    </section>
  );
};
