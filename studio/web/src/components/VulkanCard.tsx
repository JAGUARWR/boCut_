import React, { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Cpu, Download, RotateCcw, Zap } from "lucide-react";
import { api } from "../api";
import type { VulkanStatus } from "../types";

interface Props {
  onChanged?: () => Promise<void> | void;
}

/**
 * Карточка «Ускорение речи на GPU (AMD / Intel Vulkan)» на базе whisper.cpp.
 * Показывается только на машинах без NVIDIA CUDA при наличии AMD/Intel GPU.
 */
export const VulkanCard: React.FC<Props> = ({ onChanged }) => {
  const [status, setStatus] = useState<VulkanStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [savingEngine, setSavingEngine] = useState(false);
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
      const res = await api.vulkanStatus();
      setStatus(res);
      setErr(res.error || "");
      return res;
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Не удалось получить статус Vulkan");
      return null;
    }
  }, []);

  const startPolling = useCallback(() => {
    stopPolling();
    timer.current = window.setInterval(() => {
      if (document.hidden) return;
      void load().then(async (res) => {
        if (res && !res.installing) {
          stopPolling();
          setBusy(false);
          if (res.installed && !res.error) {
            await onChanged?.();
          }
        }
      });
    }, 900);
  }, [load, onChanged, stopPolling]);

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
      const res = await api.vulkanInstall();
      setStatus(res);
      if (res.error) setErr(res.error);
      if (res.installing) {
        startPolling();
      } else {
        setBusy(false);
        if (res.installed && !res.error) {
          await onChanged?.();
        }
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Ошибка установки Vulkan whisper.cpp");
      setBusy(false);
    }
  };

  const handleSwitchBackend = async (nextBackend: "auto" | "faster_whisper") => {
    if (savingEngine) return;
    setSavingEngine(true);
    setErr("");
    try {
      await api.saveSettings({ WHISPER_BACKEND: nextBackend });
      await load();
      await onChanged?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Не удалось переключить движок речи");
    } finally {
      setSavingEngine(false);
    }
  };

  if (!status || status.has_nvidia_gpu || !status.supported) {
    return null;
  }

  const installing = Boolean(status.installing) || busy;
  const installed = Boolean(status.installed);
  const backendPref = status.whisper_backend || "auto";
  const vulkanActive = installed && backendPref !== "faster_whisper";
  const pct = Math.max(0, Math.min(100, Math.round(status.progress_pct ?? 0)));

  return (
    <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-white flex items-center gap-2">
            <Zap className="w-4 h-4" />
            Ускорение речи на GPU (AMD / Intel Vulkan)
          </h2>
          <p className="text-[13px] text-[#A1A1AA] mt-1 leading-snug">
            Опциональный движок <span className="text-[#E4E4E7]">whisper.cpp (Vulkan)</span> для видеокарт{" "}
            {status.gpu_name ? status.gpu_name : "AMD и Intel"}. При сбое автоматически откатывается на CPU.
          </p>
        </div>

        {installed ? (
          <span className="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#18181B] border border-white/[0.12] text-[13px] text-[#F3F4F6]">
            <CheckCircle2 className="w-3.5 h-3.5" />
            {vulkanActive ? "Vulkan активен" : "Vulkan установлен (CPU)"}
          </span>
        ) : !installing ? (
          <button
            type="button"
            onClick={() => void handleInstall()}
            className="shrink-0 px-3.5 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center justify-center gap-1.5 transition"
          >
            <Download className="w-3.5 h-3.5" />
            {status.error ? "Повторить" : "Установить ускорение AMD / Intel GPU (Vulkan)"}
          </button>
        ) : null}
      </div>

      {installing && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[13px] text-[#A1A1AA]">
            <span className="truncate">{status.stage || "Загрузка Vulkan whisper.cpp…"}</span>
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

      {installed && (
        <div className="space-y-2 pt-1">
          <div className="text-[13px] text-[#A1A1AA]">Движок распознавания речи</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {(
              [
                ["auto", "GPU (Vulkan) — авто", "Быстрое распознавание на видеокарте AMD / Intel"],
                ["faster_whisper", "CPU (faster-whisper)", "Классический режим на процессоре (int8)"],
              ] as const
            ).map(([val, title, desc]) => {
              const active = (val === "auto" && backendPref !== "faster_whisper") || backendPref === val;
              return (
                <button
                  key={val}
                  type="button"
                  disabled={savingEngine}
                  onClick={() => void handleSwitchBackend(val)}
                  className={`p-2.5 rounded-xl border text-left transition ${
                    active
                      ? "bg-[#18181B] border-white/[0.18] text-white"
                      : "bg-[#09090B] border-white/[0.07] text-[#A1A1AA] hover:text-[#E4E4E7]"
                  }`}
                >
                  <div className="text-[13px] font-medium flex items-center gap-1.5">
                    {val === "auto" ? <Zap className="w-3.5 h-3.5" /> : <Cpu className="w-3.5 h-3.5" />}
                    {title}
                  </div>
                  <div className="text-[12.5px] text-[#A1A1AA] mt-0.5">{desc}</div>
                </button>
              );
            })}
          </div>
          {status.binary_path && (
            <div className="text-[13px] text-[#9CA3AF] font-mono truncate" title={status.binary_path}>
              {status.binary_path}
            </div>
          )}
        </div>
      )}

      {err && (
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#E8A0A0]">
          <span className="min-w-0 break-words">{err}</span>
          {!installing && !installed && (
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
