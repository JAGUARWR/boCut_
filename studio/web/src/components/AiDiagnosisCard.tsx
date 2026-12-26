import React, { useEffect, useRef, useState } from "react";
import { Bot, Loader2, Sparkles } from "lucide-react";
import { api } from "../api";
import type { AiDiagnosis } from "../types";
import { isAiRelevantError } from "../utils/aiError";

const ACTION_LABELS: Record<string, string> = {
  switch_whisper_small: "Переключить Whisper на small",
  switch_cpu_render: "Переключить рендер на CPU",
  clear_cache: "Очистить временный кэш",
  disable_retention: "Выключить залипалку",
  disable_hyperframes: "Отключить моушн-графику",
  change_storage_dir: "Сменить папку хранения",
  retry_job: "Перезапустить задачу",
};

interface Props {
  aiEnabled: boolean;
  error: string;
  jobId?: string;
  logs?: string[];
  compact?: boolean;
}

export const AiDiagnosisCard: React.FC<Props> = ({ aiEnabled, error, jobId, logs, compact = false }) => {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [diag, setDiag] = useState<AiDiagnosis | null>(null);
  const [message, setMessage] = useState("");
  const [err, setErr] = useState("");
  const requestRef = useRef(0);

  useEffect(() => {
    requestRef.current += 1;
    setOpen(false);
    setLoading(false);
    setActionBusy(null);
    setDiag(null);
    setMessage("");
    setErr("");
  }, [aiEnabled, error, jobId]);

  if (!aiEnabled || !error.trim() || !isAiRelevantError(error)) return null;

  const run = async () => {
    setOpen(true);
    if (diag || loading) return;
    const requestId = ++requestRef.current;
    setLoading(true);
    setErr("");
    setMessage("");
    try {
      const result = await api.aiDiagnose({ job_id: jobId, error, logs });
      if (requestId !== requestRef.current) return;
      setDiag(result);
    } catch (exc) {
      if (requestId !== requestRef.current) return;
      setErr(exc instanceof Error ? exc.message : "Не удалось получить разбор");
    } finally {
      if (requestId === requestRef.current) setLoading(false);
    }
  };

  const runAction = async (actionId: string) => {
    setActionBusy(actionId);
    setErr("");
    setMessage("");
    try {
      const res = await api.aiAction(actionId, jobId);
      setMessage(res.message || "Готово");
    } catch (exc) {
      setErr(exc instanceof Error ? exc.message : "Не удалось выполнить действие");
    } finally {
      setActionBusy(null);
    }
  };

  return (
    <div className={compact ? "mt-1.5" : "mt-2"}>
      <button
        type="button"
        onClick={() => (open ? setOpen(false) : void run())}
        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] border border-transparent text-[12.5px] font-semibold text-[#09090B] transition-colors"
      >
        <Sparkles className="w-3.5 h-3.5" />
        Разобрать с ИИ
      </button>

      {open && (
        <div className="mt-2 rounded-xl border border-white/[0.1] bg-[#0B0B0D] p-3 space-y-2">
          {loading && (
            <div className="flex items-center gap-2 text-[13px] text-[#A1A1AA]">
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ИИ анализирует ошибку…
            </div>
          )}

          {diag && (
            <>
              <div className="flex items-start gap-2">
                <Bot className="w-4 h-4 mt-0.5 shrink-0 text-[#9CA3AF]" />
                <div className="min-w-0">
                  <div className="text-[13px] font-medium text-[#F4F4F5]">{diag.title}</div>
                  {diag.explanation && (
                    <p className="mt-1 text-[13px] text-[#A1A1AA] leading-relaxed whitespace-pre-line">
                      {diag.explanation}
                    </p>
                  )}
                </div>
              </div>

              {diag.actions.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {diag.actions.map((actionId) => (
                    <button
                      key={actionId}
                      type="button"
                      disabled={actionBusy !== null}
                      onClick={() => void runAction(actionId)}
                      className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.12] text-[12.5px] text-[#F4F4F5] disabled:opacity-50 transition-colors"
                    >
                      {actionBusy === actionId ? "Выполняю…" : ACTION_LABELS[actionId] || actionId}
                    </button>
                  ))}
                </div>
              )}
            </>
          )}

          {message && <div className="text-[12.5px] text-[#6EE7B7]">{message}</div>}
          {err && <div className="text-[12.5px] text-[#E57373] leading-relaxed">{err}</div>}
          {diag && (
            <div className="text-[12.5px] text-[#9CA3AF] tabular-nums">
              Осталось {diag.remaining} из {diag.limit || 12} запросов в час
            </div>
          )}
        </div>
      )}
    </div>
  );
};
