import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useRef, useState } from "react";
import { Check, Copy, Loader2, RefreshCw, Wrench, X } from "lucide-react";
import { api } from "../api";
import type { RepairResult } from "../types";

interface Props {
  open: boolean;
  busy: boolean;
  result: RepairResult | null;
  error: string;
  onRetry: () => void;
  onClose: () => void;
}

export const RepairModal: React.FC<Props> = ({
  open,
  busy,
  result,
  error,
  onRetry,
  onClose,
}) => {
  const [diagBusy, setDiagBusy] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const [diagCopied, setDiagCopied] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  const dialogRef = useDialog(open, onClose);
  if (!open) return null;

  const handleCopyDiag = async () => {
    setCopyError(false);
    setDiagBusy(true);
    try {
      const res = await api.getDiagnosticsReport();
      await navigator.clipboard.writeText(res.report);
      setDiagCopied(true);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setDiagCopied(false);
        copyTimerRef.current = null;
      }, 2500);
    } catch {
      setCopyError(true);
    } finally {
      setDiagBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Диагностика и починка" className="w-full max-w-lg max-h-[calc(var(--ui-vh)-32px)] rounded-2xl border border-white/[0.08] bg-[#111113] shadow-2xl overflow-hidden flex flex-col">
        <div className="px-4 py-3 border-b border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Wrench className="w-4 h-4 text-[#F4F4F5]" />
            <span className="text-sm font-semibold text-[#FAFAFA]">Диагностика и починка</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1 rounded-lg text-[#A1A1AA] hover:text-[#FAFAFA] hover:bg-[#18181B] transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3 min-h-0 overflow-y-auto break-words">
          {copyError && <p role="alert">Не удалось скопировать отчёт. Проверьте доступ к буферу обмена.</p>}
          {busy && (
            <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-4 flex items-center gap-3 text-[13px] text-[#D4D4D8]">
              <Loader2 className="w-4 h-4 animate-spin shrink-0 text-[#FAFAFA]" />
              <span>Останавливаю зависшие процессы, обновляю yt-dlp и проверяю окружение…</span>
            </div>
          )}

          {error && !busy && (
            <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3 text-[13px] text-[#E57373]">
              {error}
            </div>
          )}

          {result && !busy && (
            <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3 space-y-2.5">
              {(Array.isArray(result.steps) ? result.steps : []).map((step) => (
                <div key={step.id} className="flex items-start gap-2.5 text-[13px]">
                  {step.ok ? (
                    <Check className="w-3.5 h-3.5 mt-0.5 shrink-0 text-[#D4D4D8]" />
                  ) : (
                    <X className="w-3.5 h-3.5 mt-0.5 shrink-0 text-[#E57373]" />
                  )}
                  <div className="min-w-0">
                    <div className="font-medium text-[#FAFAFA]">{step.label}</div>
                    <div className={step.ok ? "text-[#A1A1AA]" : "text-[#E57373]"}>{step.detail}</div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="px-4 py-3 border-t border-white/[0.07] bg-[#09090B]/60 flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            disabled={diagBusy}
            onClick={() => void handleCopyDiag()}
            className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] font-medium text-[#E4E4E7] inline-flex items-center gap-1.5 disabled:opacity-50 transition"
          >
            {diagBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : diagCopied ? (
              <Check className="w-3.5 h-3.5 text-[#D4D4D8]" />
            ) : (
              <Copy className="w-3.5 h-3.5" />
            )}
            {diagCopied ? "Скопировано" : "Скопировать диагностику"}
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={onRetry}
              className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] font-medium text-[#E4E4E7] inline-flex items-center gap-1.5 disabled:opacity-50 transition"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} />
              Повторить
            </button>
            <button
              type="button"
              onClick={onClose}
              className="px-3.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[13px] font-semibold text-[#09090B] transition"
            >
              Закрыть
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
