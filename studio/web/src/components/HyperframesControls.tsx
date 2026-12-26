import React, { useState } from "react";
import { Download, Loader2, Lightbulb } from "lucide-react";
import type { StudioConfig } from "../types";
import { useHyperframesStatus } from "../hooks/useHyperframesStatus";

interface Props {
  value: Partial<StudioConfig>;
  fallback?: Partial<StudioConfig>;
  onChange: (patch: Partial<StudioConfig>) => void;
  compact?: boolean;
}

const STYLE_OPTIONS: Array<{ id: "pop" | "neon" | "plate"; label: string }> = [
  { id: "pop", label: "Пружина / Pop — упругий поп слов" },
  { id: "neon", label: "Неон / Glow — свечение и активное слово" },
  { id: "plate", label: "Подложка-плашка — плавная подсветка слова" },
];

const WEAK_PC_DISMISS_KEY = "bocut_hf_weak_pc_dismissed_v1";

function readDismissed(): boolean {
  try {
    return window.localStorage.getItem(WEAK_PC_DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

/** Переключатель моушн-графики HyperFrames + стиль и опции (общий для Мастера, сайдбара, Настроек и редактора). */
export const HyperframesControls: React.FC<Props> = ({
  value,
  fallback,
  onChange,
  compact = false,
}) => {
  const ctrl = useHyperframesStatus();
  const status = ctrl.status;
  const [weakDismissed, setWeakDismissed] = useState(readDismissed);
  const get = <K extends keyof StudioConfig>(k: K, def: StudioConfig[K]): StudioConfig[K] =>
    (value[k] !== undefined ? value[k] : fallback?.[k] !== undefined ? fallback[k] : def) as StudioConfig[K];

  const enabled = Boolean(get("hf_enabled", true));
  const style = String(get("hf_subtitle_style", "pop"));
  const aiOverlays = Boolean(get("hf_ai_overlays", false));
  const progressBar = Boolean(get("hf_progress_bar", false));
  const subStyle = String(get("sub_style", "Караоке"));

  const installed = Boolean(status?.installed);
  const ready = Boolean(status?.ready);
  const installing = Boolean(status?.installing) || ctrl.busy;
  const loading = ctrl.loading && !status;
  const pct = Math.max(0, Math.min(100, Math.round(Number(status?.progress_pct || 0))));
  const stage = String(status?.stage || "");
  const errorText = ctrl.error || String(status?.error || "");
  const browserName = String(status?.browser_name || status?.browser?.name || "браузер");
  const nodeVersion = String(status?.node_version || status?.node?.version || "");
  const hfVersion = String(status?.hyperframes_version || "");
  const runtimeSource = String(status?.runtime_source || "");
  const bundledReady =
    ready &&
    (runtimeSource === "bundled" ||
      Boolean(status?.bundled && runtimeSource !== "user" && runtimeSource !== "env"));
  const bundledAvailable = Boolean(status?.bundled_available || bundledReady);
  const statusLine = bundledReady
    ? `Встроен и готов: ${
        hfVersion ? `HyperFrames ${hfVersion} · ` : ""
      }${browserName}${nodeVersion ? ` · Node v${nodeVersion.replace(/^v/i, "")}` : ""}`
    : ready
      ? `Готово: ${browserName}${nodeVersion ? ` · Node v${nodeVersion.replace(/^v/i, "")}` : ""}`
      : installed
        ? "Модуль установлен, но не найден браузер (Edge/Chrome) — восстановите модуль"
        : "Модуль не установлен — студия продолжит работать как раньше, без моушн-графики";

  const adviceRaw = status?.performance_advice;
  const advice = adviceRaw && typeof adviceRaw === "object" ? adviceRaw : null;
  const weakPc = advice?.status === "weak_pc" || advice?.weak === true;
  const adviceText =
    advice?.reason ||
    advice?.message ||
    (typeof adviceRaw === "string" ? adviceRaw : "");
  const dismissWeakHint = () => {
    setWeakDismissed(true);
    try {
      window.localStorage.setItem(WEAK_PC_DISMISS_KEY, "1");
    } catch {
      /* ignore storage restrictions */
    }
  };
  const installLabel = installed || bundledAvailable
    ? "Восстановить модуль моушн-графики"
    : "Установить модуль моушн-графики";

  return (
    <div
      className={`rounded-xl bg-[#09090B] border border-white/[0.08] ${
        compact ? "p-3 space-y-2.5" : "p-4 space-y-3"
      }`}
      data-testid="hyperframes-controls"
    >
      <div className="flex items-start justify-between gap-2">
        <label className="inline-flex items-start gap-2.5 cursor-pointer min-w-0">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => onChange({ hf_enabled: e.target.checked })}
            className="mt-0.5 rounded accent-[#E4E4E7]"
            data-testid="hf-enabled-toggle"
          />
          <span className="min-w-0">
            <span className={`block font-medium text-[#F4F4F5] ${compact ? "text-[12.5px]" : "text-[13px]"}`}>
              Моушн-графика (HyperFrames)
            </span>
            {!compact && (
              <span className="block mt-0.5 text-[12.5px] text-[#9CA3AF] leading-relaxed">
                Кинетические субтитры, анимированный хук, прогресс-бар и AI-плашки.
                При включении стандартные ASS-субтитры заменяются кинетическими.
              </span>
            )}
          </span>
        </label>
        {!ready && !installing && !loading && (
          <button
            type="button"
            onClick={() => void ctrl.install(installed)}
            className="shrink-0 px-2.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[12px] font-semibold inline-flex items-center gap-1.5 max-w-[190px] text-left leading-tight"
          >
            <Download className="w-3.5 h-3.5 shrink-0" />
            <span>{installLabel}</span>
          </button>
        )}
        {loading && (
          <span className="shrink-0 inline-flex items-center gap-1 text-[12px] text-[#9CA3AF]">
            <Loader2 className="w-3 h-3 animate-spin" />
            Статус…
          </span>
        )}
      </div>

      <div className={`text-[12px] ${ready ? "text-emerald-400/85" : "text-[#A1A1AA]"} leading-snug`}>
        {installing ? stage || "Установка модуля моушн-графики…" : statusLine}
      </div>

      {installing && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[12px] text-[#A1A1AA]">
            <span className="truncate">{stage || "Подготовка…"}</span>
            <span className="tabular-nums text-[#F3F4F6]">{pct}%</span>
          </div>
          <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
            <div
              className="h-full bg-[#FAFAFA] transition-[width] duration-300"
              style={{ width: `${pct}%` }}
            />
          </div>
          <button
            type="button"
            onClick={() => void ctrl.cancel()}
            className="text-[12px] text-[#A1A1AA] hover:text-[#F4F4F5] underline underline-offset-2"
          >
            Отменить установку
          </button>
        </div>
      )}

      {errorText && !installing && (
        <div className="text-[12px] text-[#E8A0A0] break-words">{errorText}</div>
      )}

      {enabled && weakPc && !weakDismissed && adviceText && (
        <div
          data-testid="hf-weak-pc-hint"
          className="rounded-lg bg-[#18181B] border border-amber-400/25 px-2.5 py-2 space-y-1.5"
        >
          <div className="flex items-start gap-1.5 text-[12px] text-[#E4E4E7] leading-snug">
            <Lightbulb className="w-3.5 h-3.5 mt-0.5 shrink-0 text-amber-300" />
            <span>{adviceText}</span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => onChange({ hf_enabled: false })}
              className="px-2 py-1 rounded-md bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[11.5px] font-semibold"
            >
              Отключить для ускорения
            </button>
            <button
              type="button"
              onClick={dismissWeakHint}
              className="px-2 py-1 rounded-md bg-transparent hover:bg-[#222226] border border-white/[0.1] text-[#D4D4D8] text-[11.5px]"
            >
              Оставить
            </button>
          </div>
        </div>
      )}

      {enabled && (
        <div className={`space-y-2.5 pt-1 border-t border-white/[0.06] ${compact ? "" : "mt-1"}`}>
          <div>
            <label className="block text-[12.5px] text-[#9CA3AF] mb-1">
              Стиль кинетических субтитров
            </label>
            <select
              value={style}
              onChange={(e) =>
                onChange({ hf_subtitle_style: e.target.value as StudioConfig["hf_subtitle_style"] })
              }
              className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[12.5px] text-[#F3F4F6]"
            >
              {STYLE_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className={`grid grid-cols-1 ${compact ? "" : "sm:grid-cols-2"} gap-2`}>
            <label className="inline-flex items-start gap-2 text-[12.5px] text-[#D4D4D8] cursor-pointer">
              <input
                type="checkbox"
                checked={aiOverlays}
                onChange={(e) => onChange({ hf_ai_overlays: e.target.checked })}
                className="mt-0.5 rounded accent-[#E4E4E7]"
              />
              <span>
                AI-плашки и акценты (Gemini Flash)
                <span className="block text-[11.5px] text-[#71717A] leading-snug">
                  Карточки фактов, цитаты и эмодзи-реакции по тексту клипа. При ошибке AI рендер
                  продолжится без них.
                </span>
              </span>
            </label>
            <label className="inline-flex items-start gap-2 text-[12.5px] text-[#D4D4D8] cursor-pointer">
              <input
                type="checkbox"
                checked={progressBar}
                onChange={(e) => onChange({ hf_progress_bar: e.target.checked })}
                className="mt-0.5 rounded accent-[#E4E4E7]"
              />
              <span>
                Прогресс-бар удержания
                <span className="block text-[11.5px] text-[#71717A] leading-snug">
                  Тонкий индикатор прогресса клипа в безопасной зоне.
                </span>
              </span>
            </label>
          </div>

          {subStyle === "Выкл" && (
            <div className="text-[12px] text-[#A1A1AA] leading-snug">
              Субтитры сейчас выключены: хук, прогресс-бар и AI-плашки будут работать, а
              кинетические субтитры появятся после включения субтитров.
            </div>
          )}
        </div>
      )}
    </div>
  );
};
