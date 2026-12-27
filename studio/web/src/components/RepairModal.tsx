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
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Диагностика и починка" className="w-full max-w-lg max-h-[calc(var(--ui-vh)-32px)] rounded-2xl border border-line bg-bg1 shadow-none overflow-hidden flex flex-col modal-surface">
        <div className="px-4 py-3 border-b border-line flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Wrench className="w-4 h-4 text-text" />
            <span className="text-sm font-semibold text-cta">Диагностика и починка</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1 rounded-lg text-text2 hover:text-cta hover:bg-card transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3 min-h-0 overflow-y-auto break-words">
          {copyError && <p role="alert">Не удалось скопировать отчёт. Проверьте доступ к буферу обмена.</p>}
          {busy && (
            <div className="rounded-xl bg-bg0 border border-line p-4 flex items-center gap-3 text-[13px] text-text2">
              <Loader2 className="w-4 h-4 animate-spin shrink-0 text-cta" />
              <span>Останавливаю зависшие процессы, обновляю yt-dlp и проверяю окружение…</span>
            </div>
          )}

          {error && !busy && (
            <div className="rounded-xl bg-bg0 border border-line p-3 text-[13px] text-danger">
              {error}
            </div>
          )}

          {result && !busy && (
            <div className="rounded-xl bg-bg0 border border-line p-3 space-y-2.5">
              {(Array.isArray(result.steps) ? result.steps : []).map((step) => (
                <div key={step.id} className="flex items-start gap-2.5 text-[13px]">
                  {step.ok ? (
                    <Check className="w-3.5 h-3.5 mt-0.5 shrink-0 text-text2" />
                  ) : (
                    <X className="w-3.5 h-3.5 mt-0.5 shrink-0 text-danger" />
                  )}
                  <div className="min-w-0">
                    <div className="font-medium text-cta">{step.label}</div>
                    <div className={step.ok ? "text-text2" : "text-danger"}>{step.detail}</div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="px-4 py-3 border-t border-line bg-bg0/60 flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            disabled={diagBusy}
            onClick={() => void handleCopyDiag()}
            className="px-3 py-1.5 rounded-lg bg-card hover:bg-raised border border-line-strong text-[13px] font-medium text-cta-hover inline-flex items-center gap-1.5 disabled:opacity-50 transition"
          >
            {diagBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : diagCopied ? (
              <Check className="w-3.5 h-3.5 text-text2" />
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
              className="px-3 py-1.5 rounded-lg bg-card hover:bg-raised border border-line-strong text-[13px] font-medium text-cta-hover inline-flex items-center gap-1.5 disabled:opacity-50 transition"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} />
              Повторить
            </button>
            <button
              type="button"
              onClick={onClose}
              className="px-3.5 py-1.5 rounded-lg bg-cta hover:bg-cta-hover text-[13px] font-semibold text-cta-ink transition"
            >
              Закрыть
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
