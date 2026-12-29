import React from "react";
import {
  Clapperboard,
  Download,
  ExternalLink,
  Film,
  FolderKanban,
  Heart,
  Radio,
  RefreshCw,
  Scissors,
  Settings,
} from "lucide-react";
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

const NAV_GROUPS: Array<{
  label: string;
  items: Array<{ id: NavTab; label: string; icon: React.ReactNode }>;
}> = [
  {
    label: "Монтаж",
    items: [
      { id: "studio", label: "Студия 9:16", icon: <Film className="w-4 h-4" strokeWidth={1.5} /> },
      { id: "horizontal", label: "16:9 Нарезка", icon: <Clapperboard className="w-4 h-4" strokeWidth={1.5} /> },
      { id: "projects", label: "Проекты", icon: <FolderKanban className="w-4 h-4" strokeWidth={1.5} /> },
    ],
  },
  {
    label: "Инструменты",
    items: [
      { id: "downloader", label: "Скачиватель", icon: <Download className="w-4 h-4" strokeWidth={1.5} /> },
      { id: "streamers", label: "Стримеры", icon: <Radio className="w-4 h-4" strokeWidth={1.5} /> },
      { id: "settings", label: "Настройки", icon: <Settings className="w-4 h-4" strokeWidth={1.5} /> },
    ],
  },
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
    : "—";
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
    <aside className="app-sidebar shrink-0 flex flex-col h-full overflow-y-auto select-none" aria-label="Навигация и быстрые настройки">
      {/* Brand */}
      <div className="px-4 py-4 border-b border-line flex items-center gap-3">
        <div className="w-8 h-8 rounded-lg bg-card border border-line flex items-center justify-center text-accent shrink-0 ui-inset-highlight">
          <Scissors className="w-4 h-4" strokeWidth={1.5} />
        </div>
        <div className="min-w-0">
          <div className="text-[13px] font-semibold text-text leading-none">boCut Studio</div>
          <div className="text-[11.5px] text-text3 mt-1 tabular-nums leading-none">
            v{health?.app_version || "1.9.4"}
          </div>
        </div>
      </div>

      {/* Navigation: two clear groups instead of one flat list */}
      <nav className="py-1" aria-label="Разделы">
        {NAV_GROUPS.map((group) => (
          <div key={group.label}>
            <div className="app-nav-section">{group.label}</div>
            <div className="px-2 space-y-0.5">
              {group.items.map((item) => {
                const active = tab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    aria-current={active ? "page" : undefined}
                    onClick={() => onTabChange(item.id)}
                    className="app-nav-item"
                  >
                    <span className={active ? "text-accent" : "text-text3"}>{item.icon}</span>
                    <span className="truncate">{item.label}</span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {/* Quick project settings: grouped by what they change */}
      {config && onConfigPatch && (
        <div className="px-3 py-3 border-t border-line space-y-4">
          <div className="space-y-2">
            <div className="ui-meta px-1">Музыка</div>
            <MusicControls
              compact
              value={config}
              fallback={config}
              music={assets?.music}
              onChange={onConfigPatch}
              onMusicUpdated={onMusicUpdated}
            />
          </div>
          <div className="space-y-2">
            <div className="ui-meta px-1">Моушн-графика</div>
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
        <div className="p-3 border-t border-line">
          <div className="ui-card p-3 space-y-2">
            <div className="flex items-center gap-2 text-[12.5px] font-medium text-text">
              <RefreshCw className="w-3.5 h-3.5 text-text3 shrink-0" />
              <span className="truncate">Доступно v{upd.latest_version}</span>
            </div>

            {isDownloading && (
              <div className="space-y-1.5">
                <div className="h-1 w-full rounded-full bg-raised overflow-hidden">
                  <div
                    className="h-full bg-accent transition-[width] duration-300"
                    style={{ width: `${percent}%` }}
                  />
                </div>
                <div className="text-[12px] text-text2 tabular-nums">
                  {upd.status === "verifying" ? "Проверка файла…" : `Загрузка ${percent}%`}
                </div>
              </div>
            )}

            {upd.status === "installing" && (
              <div className="text-[12px] text-text2">Установка обновления…</div>
            )}

            <button
              type="button"
              disabled={isDownloading || upd.status === "installing" || (isReady && installBlocked)}
              onClick={() => {
                if (isReady) void update?.install();
                else if (upd.status === "available") void update?.download();
              }}
              title={isReady && installBlocked ? "Дождитесь завершения рендера" : undefined}
              className="ui-btn ui-btn-primary w-full !min-h-[32px] !px-3 text-[12.5px] disabled:opacity-50 disabled:pointer-events-none"
            >
              {isReady
                ? installBlocked
                  ? "Ждём окончания рендера"
                  : "Установить и перезапустить"
                : isDownloading
                  ? "Загрузка…"
                  : "Скачать"}
            </button>

            {update?.error && (
              <div className="text-[12px] text-danger leading-snug">{update.error}</div>
            )}
          </div>
        </div>
      )}

      {/* Support project */}
      <div className="mt-auto p-3 border-t border-line">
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
          className="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-transparent hover:bg-card border border-transparent hover:border-line text-[12px] text-text2 hover:text-text transition-colors"
        >
          <span className="inline-flex items-center gap-2 min-w-0">
            <Heart className="w-3.5 h-3.5 shrink-0 text-text3" />
            <span className="truncate">Поддержать проект</span>
          </span>
          <ExternalLink className="w-3 h-3 shrink-0 text-text3" />
        </button>
      </div>

      {/* Compact status line */}
      <div className="px-4 py-3 border-t border-line flex items-center justify-between gap-2 text-[12px] text-text2 tabular-nums">
        <span
          className="inline-flex items-center gap-2 truncate"
          title={health ? (health.ffmpeg_ok ? "FFmpeg готов" : "FFmpeg не найден") : "Проверка среды…"}
        >
          <span
            className="ui-status-dot"
            data-tone={health?.ffmpeg_ok ? "ok" : undefined}
          />
          <span className="truncate">{encoderLabel}</span>
        </span>
        {freeGb && (
          <span className="shrink-0 text-text3" title="Свободно на диске">
            {freeGb}
          </span>
        )}
      </div>
    </aside>
  );
};

