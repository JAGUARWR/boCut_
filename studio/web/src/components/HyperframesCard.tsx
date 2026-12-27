import React, { useEffect, useRef } from "react";
import { CheckCircle2, Download, Film, Loader2, RefreshCw, Trash2 } from "lucide-react";
import type { StudioConfig } from "../types";
import { useHyperframesStatus } from "../hooks/useHyperframesStatus";
import { HyperframesControls } from "./HyperframesControls";

interface Props {
  onChanged?: () => Promise<void> | void;
  config?: StudioConfig;
  onConfigPatch?: (patch: Partial<StudioConfig>) => void;
}

/**
 * Карточка «Моушн-графика (HyperFrames)» в Настройках:
 * статус рантайма (встроенный/пользовательский), браузер, версия Node/HF,
 * переключатель для проектов и ручная установка/восстановление только при
 * отсутствующем или повреждённом рантайме.
 */
export const HyperframesCard: React.FC<Props> = ({ onChanged, config, onConfigPatch }) => {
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
  const runtimeSource = String(status?.runtime_source || "");
  const bundledReady =
    ready &&
    (runtimeSource === "bundled" ||
      Boolean(status?.bundled && runtimeSource !== "user" && runtimeSource !== "env"));
  const bundledAvailable = Boolean(status?.bundled_available || bundledReady);
  const installLabel =
    installed || bundledAvailable
      ? "Восстановить модуль моушн-графики"
      : "Установить модуль моушн-графики";
  const adviceRaw = status?.performance_advice;
  const advice = adviceRaw && typeof adviceRaw === "object" ? adviceRaw : null;
  const adviceText =
    advice?.reason || advice?.message || (typeof adviceRaw === "string" ? adviceRaw : "");

  const handleInstall = async (force: boolean) => {
    await ctrl.install(force);
  };

  const handleRemove = async () => {
    await ctrl.remove();
    await onChanged?.();
  };

  return (
    <section
      className="bg-bg1 border border-line rounded-2xl p-4 space-y-3"
      data-testid="hyperframes-card"
    >
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-text flex items-center gap-2">
            <Film className="w-4 h-4" />
            Моушн-графика (HyperFrames)
          </h2>
          <p className="text-[13px] text-text2 mt-1 leading-snug">
            Кинетические субтитры, анимированный хук, прогресс-бар и AI-плашки рендерятся
            прозрачным оверлеем и накладываются на видео FFmpeg. Встроенный модуль уже
            готов к работе и использует системный Microsoft Edge (или Chrome).
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {installing ? (
            <button
              type="button"
              onClick={() => void ctrl.cancel()}
              className="px-3 py-1.5 rounded-lg bg-card hover:bg-raised border border-line-strong text-[13px] text-text2"
            >
              Отменить установку
            </button>
          ) : !ready ? (
            <button
              type="button"
              onClick={() => void handleInstall(installed)}
              className="px-3.5 py-2 rounded-lg bg-cta hover:bg-cta-hover text-cta-ink text-[13px] font-semibold inline-flex items-center gap-1.5 disabled:opacity-50"
              disabled={ctrl.loading}
            >
              {ctrl.loading ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : installed || bundledAvailable ? (
                <RefreshCw className="w-3.5 h-3.5" />
              ) : (
                <Download className="w-3.5 h-3.5" />
              )}
              {installLabel}
            </button>
          ) : !bundledReady ? (
            <button
              type="button"
              onClick={() => void handleInstall(true)}
              className="px-3.5 py-2 rounded-lg bg-cta hover:bg-cta-hover text-cta-ink text-[13px] font-semibold inline-flex items-center gap-1.5 disabled:opacity-50"
              disabled={ctrl.loading}
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Переустановить
            </button>
          ) : null}
          {installed && ready && !installing && !bundledReady && runtimeSource !== "bundled" && (
            <button
              type="button"
              onClick={() => void handleRemove()}
              disabled={ctrl.busy}
              className="px-3 py-1.5 rounded-lg bg-card hover:bg-raised border border-line-strong text-[13px] text-text2 inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              Удалить
            </button>
          )}
          {ready && !installing && (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-card border border-line text-[13px] text-text">
              <CheckCircle2 className="w-3.5 h-3.5" />
              {bundledReady ? "Встроен и готов" : "Готово"}
            </span>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-x-6 gap-y-1 text-[13px] text-text2 tabular-nums">
        <div>
          <span className="text-text3">Статус: </span>
          {installed
            ? ready
              ? bundledReady
                ? "встроен и готов"
                : "установлен и готов"
              : "установлен, но браузер не найден"
            : installing
              ? "установка…"
              : "не установлен"}
        </div>
        <div>
          <span className="text-text3">Браузер: </span>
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
          <span className="text-text3">Node.js: </span>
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
          <span className="text-text3">HyperFrames: </span>
          {hfVersion || (status?.package ? String(status.package) : "—")}
        </div>
        {installDir && (
          <div className="lg:col-span-2 truncate font-mono text-[12px] text-text3" title={installDir}>
            {installDir}
          </div>
        )}
      </div>

      {adviceText && (
        <div
          className={`text-[12.5px] leading-snug rounded-lg px-2.5 py-1.5 border ${
 advice?.status === "weak_pc" || advice?.weak
 ? "text-warning bg-warning/[0.06] border-warning/20"
 : "text-text2 bg-bg0 border-line"
 }`}
          data-testid="hf-performance-advice"
        >
          {adviceText}
        </div>
      )}

      {installing && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[13px] text-text2">
            <span className="truncate">{stage || "Подготовка установки модуля моушн-графики…"}</span>
            <span className="tabular-nums text-text">{pct}%</span>
          </div>
          <div className="h-[3px] w-full rounded-full bg-raised overflow-hidden">
            <div
              className="h-full bg-cta transition-[width] duration-300"
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      )}

      {err && (
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-danger">
          <span className="min-w-0 break-words">{err}</span>
          {!installing && !installed && (
            <button
              type="button"
              onClick={() => void handleInstall(false)}
              className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded bg-card border border-line text-text2"
            >
              <RefreshCw className="w-3 h-3" />
              Повторить
            </button>
          )}
        </div>
      )}

      {config && onConfigPatch && (
        <div className="pt-1 border-t border-line">
          <HyperframesControls
            compact
            value={config}
            fallback={config}
            onChange={onConfigPatch}
          />
        </div>
      )}
    </section>
  );
};
