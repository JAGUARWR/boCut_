import React from "react";
import { Download, ExternalLink, Film, FolderKanban, Heart, Radio, Scissors, Settings } from "lucide-react";
import { api } from "../api";
import type { HealthInfo } from "../types";

export type NavTab = "studio" | "downloader" | "projects" | "streamers" | "settings";

interface Props {
  tab: NavTab;
  onTabChange: (t: NavTab) => void;
  health: HealthInfo | null;
}

const NAV_ITEMS: Array<{ id: NavTab; label: string; icon: React.ReactNode }> = [
  { id: "studio", label: "Студия", icon: <Film className="w-4 h-4 stroke-[1.5]" /> },
  { id: "downloader", label: "Загрузчик", icon: <Download className="w-4 h-4 stroke-[1.5]" /> },
  { id: "projects", label: "Проекты", icon: <FolderKanban className="w-4 h-4 stroke-[1.5]" /> },
  { id: "streamers", label: "Стримеры", icon: <Radio className="w-4 h-4 stroke-[1.5]" /> },
  { id: "settings", label: "Настройки", icon: <Settings className="w-4 h-4 stroke-[1.5]" /> },
];

export const SidebarConfig: React.FC<Props> = ({ tab, onTabChange, health }) => {
  const encoderLabel = health?.encoder_badge || (health?.nvenc ? "NVENC" : "CPU");
  const freeGb = health?.free_storage_gb != null ? `${Math.round(health.free_storage_gb)} ГБ` : "";

  return (
    <aside className="w-[216px] shrink-0 border-r border-white/[0.07] bg-[#111113] flex flex-col h-full select-none">
      {/* Brand */}
      <div className="px-4 py-4 border-b border-white/[0.07] flex items-center gap-2.5">
        <div className="w-7 h-7 rounded-lg bg-[#18181B] border border-white/[0.08] flex items-center justify-center text-[#F4F4F5]">
          <Scissors className="w-3.5 h-3.5 stroke-[1.5]" />
        </div>
        <div className="min-w-0">
          <div className="text-[13px] font-medium text-[#F4F4F5] leading-none tracking-tight">
            boCut Studio
          </div>
          <div className="text-[11px] text-[#71717A] mt-1 tabular-nums leading-none">
            v{health?.app_version || "1.3.1"}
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
              <span className={active ? "text-[#F4F4F5]" : "text-[#71717A]"}>
                {item.icon}
              </span>
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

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
          <ExternalLink className="w-3 h-3 stroke-[1.75] shrink-0 text-[#71717A]" />
        </button>
      </div>

      {/* Bottom compact status line */}
      <div className="px-4 py-3 border-t border-white/[0.07] flex items-center justify-between gap-2 text-[11px] text-[#71717A] tabular-nums">
        <span className="inline-flex items-center gap-1.5 truncate">
          <span
            className={`w-1.5 h-1.5 rounded-full shrink-0 ${
              health?.ffmpeg_ok ? "bg-[#6EE7B7]/70" : "bg-[#71717A]"
            }`}
          />
          <span className="truncate">{encoderLabel}</span>
        </span>
        {freeGb && <span className="shrink-0">{freeGb}</span>}
      </div>
    </aside>
  );
};
