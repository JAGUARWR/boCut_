import React from "react";
import { Clapperboard, Download, ExternalLink, Film, FolderKanban, Heart, Radio, RefreshCw, Scissors, Settings } from "lucide-react";
import { api } from "../api";
import type { AssetsInfo, HealthInfo, MusicTrack, StudioConfig } from "../types";
import type { UpdateController } from "../hooks/useUpdateStatus";
import { MusicControls } from "./MusicControls";
import { HyperframesControls } from "./HyperframesControls";

export type NavTab = "studio" | "horizontal" | "downloader" | "projects" | "streamers" | "settings";

interface Props {
  tab: NavTab;
  onTabChange: (t: NavTab) => void;
  health: HealthInfo | null;
  update?: UpdateController;
  config?: StudioConfig;
  assets?: AssetsInfo | null;
  onConfigPatch?: (patch: Partial<StudioConfig>) => void;
  onMusicUpdated?: (items: MusicTrack[]) => void;
}

const NAV_ITEMS: Array<{ id: NavTab; label: string; icon: React.ReactNode }> = [
  { id: "studio", label: "Студия", icon: <Film className="w-4 h-4 stroke-[1.5]" /> },
  { id: "horizontal", label: "16:9 Нарезка", icon: <Clapperboard className="w-4 h-4 stroke-[1.5]" /> },
  { id: "downloader", label: "Загрузчик", icon: <Download className="w-4 h-4 stroke-[1.5]" /> },
  { id: "projects", label: "Проекты", icon: <FolderKanban className="w-4 h-4 stroke-[1.5]" /> },
  { id: "streamers", label: "Стримеры", icon: <Radio className="w-4 h-4 stroke-[1.5]" /> },
  { id: "settings", label: "Настройки", icon: <Settings className="w-4 h-4 stroke-[1.5]" /> },
];

export const SidebarConfig: React.FC<Props> = ({
  tab,
  onTabChange,
  health,
  update,
  config,
  assets,
  onConfigPatch,
  onMusicUpdated,
}) => {
  const encoderLabel = health
    ? health.encoder_badge || (health.nvenc ? "NVENC" : "CPU")
    : "…";
  const freeGb = health?.free_storage_gb != null ? `${Math.round(health.free_storage_gb)} ГБ` : "";
  const upd = update?.status;
  const showUpdate = Boolean(
    upd && ["available", "downloading", "verifying", "ready", "installing"].includes(upd.status)
  );
  const isDownloading = upd?.status === "downloading" || upd?.status === "verifying";
  const isReady = upd?.status === "ready";
  const percent = Math.max(0, Math.min(100, Math.round(upd?.percent || 0)));
  const installBlocked = !upd?.can_install || Boolean(update?.busy);

  return (
    <aside className="w-[216px] shrink-0 border-r border-white/[0.07] bg-[#111113] flex flex-col h-full overflow-y-auto select-none">
      {/* Brand */}
      <div className="px-4 py-4 border-b border-white/[0.07] flex items-center gap-2.5">
        <div className="w-7 h-7 rounded-lg bg-[#18181B] border border-white/[0.08] flex items-center justify-center text-[#F4F4F5]">
          <Scissors className="w-3.5 h-3.5 stroke-[1.5]" />
        </div>
        <div className="min-w-0">
          <div className="text-[13px] font-medium text-[#F4F4F5] leading-none tracking-tight">
            boCut Studio
          </div>
          <div className="text-[13px] text-[#A1A1AA] mt-1 tabular-nums leading-none">
            v{health?.app_version || "1.9.0"}
          </div>
        </div>
      </div>

      {/* Navigation */}
      <nav className="flex-1 p-2.5 space-y-0.5">
        {NAV_ITEMS.map((item) => {
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onTabChange(item.id)}
              className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-[13px] transition-colors ${
                active
                  ? "bg-[#18181B] text-[#F4F4F5] font-medium"
                  : "text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#18181B]/50"
              }`}
            >
              <span className={active ? "text-[#F4F4F5]" : "text-[#A1A1AA]"}>
                {item.icon}
              </span>
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

      {config && onConfigPatch && (
        <div className="px-2.5 pb-2.5 border-t border-white/[0.06] pt-2.5">
          <MusicControls
            compact
            value={config}
            fallback={config}
            music={assets?.music}
            onChange={onConfigPatch}
            onMusicUpdated={onMusicUpdated}
          />
          <div className="mt-2">
            <HyperframesControls
              compact
              value={config}
              fallback={config}
              onChange={onConfigPatch}
            />
          </div>
        </div>
      )}

      {/* Update available */}
      {showUpdate && upd && (
        <div className="p-2.5 border-t border-white/[0.06]">
          <div className="rounded-xl border border-white/[0.12] bg-[#18181B] p-3 space-y-2">
            <div className="flex items-center gap-1.5 text-[13px] font-medium text-[#F4F4F5]">
              <RefreshCw className="w-3.5 h-3.5 text-[#A1A1AA]" />
              <span className="truncate">Доступна v{upd.latest_version}</span>
            </div>

            {isDownloading && (
              <div className="space-y-1">
                <div className="h-1 w-full rounded-full bg-[#27272A] overflow-hidden">
                  <div
                    className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                    style={{ width: `${percent}%` }}
                  />
                </div>
                <div className="text-[12.5px] text-[#A1A1AA] tabular-nums">
                  {upd.status === "verifying" ? "Проверка файла…" : `Скачивание ${percent}%`}
                </div>
              </div>
            )}

            {upd.status === "installing" && (
              <div className="text-[12.5px] text-[#A1A1AA]">Установка и перезапуск…</div>
            )}

            <button
              type="button"
              disabled={isDownloading || upd.status === "installing" || (isReady && installBlocked)}
              onClick={() => {
                if (isReady) void update?.install();
                else if (upd.status === "available") void update?.download();
              }}
              title={isReady && installBlocked ? "Дождитесь окончания рендера" : undefined}
              className="w-full px-2.5 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-medium disabled:opacity-50 disabled:pointer-events-none transition-colors"
            >
              {isReady
                ? installBlocked
                  ? "Дождитесь окончания рендера"
                  : "Установить и перезапустить"
                : isDownloading
                ? "Скачивание…"
                : "Обновить"}
            </button>

            {update?.error && (
              <div className="text-[12.5px] text-[#E57373] leading-relaxed">{update.error}</div>
            )}
          </div>
        </div>
      )}

      {/* Support project */}
      <div className="mt-auto p-2.5 border-t border-white/[0.06]">
        <button
          type="button"
          onClick={async () => {
            const url = "https://www.donationalerts.com/r/bobipubg77";
            try {
              await api.openUrl(url);
            } catch {
              window.open(url, "_blank", "noopener,noreferrer");
            }
          }}
          className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.08] text-[12px] text-[#E5E7EB] transition-colors"
        >
          <span className="inline-flex items-center gap-2 min-w-0">
            <Heart className="w-3.5 h-3.5 stroke-[1.75] shrink-0 text-[#9CA3AF]" />
            <span className="truncate">Поддержать проект</span>
          </span>
          <ExternalLink className="w-3 h-3 stroke-[1.75] shrink-0 text-[#A1A1AA]" />
        </button>
      </div>

      {/* Bottom compact status line */}
      <div className="px-4 py-3 border-t border-white/[0.07] flex items-center justify-between gap-2 text-[13px] text-[#A1A1AA] tabular-nums">
        <span
          className="inline-flex items-center gap-1.5 truncate"
          title={health ? (health.ffmpeg_ok ? "FFmpeg работает" : "FFmpeg не найден") : "Проверка системы…"}
        >
          <span
            className={`w-1.5 h-1.5 rounded-full shrink-0 ${
              health?.ffmpeg_ok ? "bg-[#6EE7B7]/70" : "bg-[#71717A]"
            }`}
          />
          <span className="truncate">{encoderLabel}</span>
        </span>
        {freeGb && (
          <span className="shrink-0" title="Свободно на диске">
            {freeGb}
          </span>
        )}
      </div>
    </aside>
  );
};
