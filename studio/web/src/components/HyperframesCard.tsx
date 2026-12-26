import React, { useEffect, useRef } from "react";
import { CheckCircle2, Download, Film, Loader2, RefreshCw, Trash2 } from "lucide-react";
import { useHyperframesStatus } from "../hooks/useHyperframesStatus";

interface Props {
  onChanged?: () => Promise<void> | void;
}

/**
 * Карточка «Моушн-графика (HyperFrames)» в Настройках:
 * статус рантайма, найденный системный Edge/Chrome, версия Node и установка/удаление.
 */
export const HyperframesCard: React.FC<Props> = ({ onChanged }) => {
  const ctrl = useHyperframesStatus();
  const prevInstalling = useRef(false);
  const status = ctrl.status;

  useEffect(() => {
    const was = prevInstalling.current;
    const now = Boolean(status?.installing);
    prevInstalling.current = now;
    if (was && !now && (status?.ready || status?.installed)) {
      void onChanged?.();
    }
  }, [status?.installing, status?.ready, status?.installed, onChanged]);

  const installing = Boolean(status?.installing) || ctrl.busy;
  const installed = Boolean(status?.installed);
  const ready = Boolean(status?.ready);
  const pct = Math.max(0, Math.min(100, Math.round(Number(status?.progress_pct || 0))));
  const stage = String(status?.stage || "");
  const err = ctrl.error || String(status?.error || "");
  const browserFound = Boolean(status?.browser_found || status?.browser?.path || status?.browser_path);
  const browserName = String(
    status?.browser_name || status?.browser?.name || (browserFound ? "браузер" : "")
  );
  const browserPath = String(status?.browser_path || status?.browser?.path || "");
  const nodeVersion = String(status?.node_version || status?.node?.version || "");
  const nodeSource = String(status?.node?.source || "");
  const browserSource = String(status?.browser_source || status?.browser?.source || "");
  const hfVersion = String(status?.hyperframes_version || "");
  const installDir = String(status?.install_dir || "");

  const handleInstall = async (force: boolean) => {
    await ctrl.install(force);
  };

  const handleRemove = async () => {
    await ctrl.remove();
    await onChanged?.();
  };

  return (
    <section
      className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3"
      data-testid="hyperframes-card"
    >
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-white flex items-center gap-2">
            <Film className="w-4 h-4" />
            Моушн-графика (HyperFrames)
          </h2>
          <p className="text-[13px] text-[#A1A1AA] mt-1 leading-snug">
            Кинетические субтитры, анимированный хук, прогресс-бар и AI-плашки рендерятся
            прозрачным оверлеем и накладываются на видео FFmpeg. Системный Microsoft Edge
            (или Chrome) используется без скачивания браузера.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {installing ? (
            <button
              type="button"
              onClick={() => void ctrl.cancel()}
              className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] text-zinc-200"
            >
              Отменить установку
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void handleInstall(installed)}
              className="px-3.5 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1.5 disabled:opacity-50"
              disabled={ctrl.loading}
            >
              {ctrl.loading ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : installed ? (
                <RefreshCw className="w-3.5 h-3.5" />
              ) : (
                <Download className="w-3.5 h-3.5" />
              )}
              {installed ? "Переустановить" : "Установить модуль моушн-графики"}
            </button>
          )}
          {installed && !installing && (
            <button
              type="button"
              onClick={() => void handleRemove()}
              disabled={ctrl.busy}
              className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] text-zinc-200 inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              Удалить
            </button>
          )}
          {ready && !installing && (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#18181B] border border-white/[0.12] text-[13px] text-[#F3F4F6]">
              <CheckCircle2 className="w-3.5 h-3.5" />
              Готово
            </span>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-x-6 gap-y-1 text-[13px] text-[#A1A1AA] tabular-nums">
        <div>
          <span className="text-[#71717A]">Статус: </span>
          {installed
            ? ready
              ? "модуль установлен и готов"
              : "модуль установлен, но браузер не найден"
            : installing
              ? "установка…"
              : "не установлен"}
        </div>
        <div>
          <span className="text-[#71717A]">Браузер: </span>
          {browserFound ? (
            <span title={browserPath}>
              {browserName}
              {browserSource === "downloaded" ? " (chrome-headless-shell)" : " (системный)"}
            </span>
          ) : (
            "не найден — при установке будет скачан chrome-headless-shell"
          )}
        </div>
        <div>
          <span className="text-[#71717A]">Node.js: </span>
          {nodeVersion ? (
            <span title={status?.node?.path || ""}>
              v{nodeVersion.replace(/^v/i, "")}
              {nodeSource ? ` (${nodeSource === "portable" ? "портативный" : "системный"})` : ""}
            </span>
          ) : (
            "не найден — установится портативный Node 22.19"
          )}
        </div>
        <div>
          <span className="text-[#71717A]">HyperFrames: </span>
          {hfVersion || (status?.package ? String(status.package) : "—")}
        </div>
        {installDir && (
          <div className="lg:col-span-2 truncate font-mono text-[12px] text-[#71717A]" title={installDir}>
            {installDir}
          </div>
        )}
      </div>

      {installing && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[13px] text-[#A1A1AA]">
            <span className="truncate">{stage || "Подготовка установки модуля моушн-графики…"}</span>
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

      {err && (
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#E8A0A0]">
          <span className="min-w-0 break-words">{err}</span>
          {!installing && !installed && (
            <button
              type="button"
              onClick={() => void handleInstall(false)}
              className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#18181B] border border-white/[0.08] text-[#D4D4D8]"
            >
              <RefreshCw className="w-3 h-3" />
              Повторить
            </button>
          )}
        </div>
      )}
    </section>
  );
};
