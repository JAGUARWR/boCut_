import React, { useRef, useState } from "react";
import type { AssetsInfo, StudioConfig } from "../types";

interface Props {
  config: StudioConfig;
  assets: AssetsInfo | null;
  compact?: boolean;
  onChange?: (patch: Partial<StudioConfig>) => void;
}

const ACCENT_HEX: Record<string, string> = {
  "Жёлтый": "#FACC15",
  "Белый": "#FFFFFF",
  "Голубой": "#38BDF8",
  "Зелёный": "#4ADE80",
  "Оранжевый": "#FB923C",
  "Красный": "#F87171",
};

export const ClipLivePreview: React.FC<Props> = ({ config, assets, compact = false, onChange }) => {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [draggingBadge, setDraggingBadge] = useState(false);

  const accentHex =
    assets?.accents?.find((a) => a.name === config.sub_accent)?.hex ||
    ACCENT_HEX[config.sub_accent] ||
    "#FACC15";

  const retention = (assets?.retention_presets || []).find(
    (r) => r.id === config.retention_preset
  );
  const hasRetention = Boolean(config.retention_preset);
  const isSplitCam = config.crop_mode === "split" && config.source_mode !== "movies";

  const marginV = Math.max(40, Math.min(900, Number(config.sub_margin_v ?? 400)));
  const subBottomPct = Math.max(6, Math.min(78, (marginV / 1920) * 100));
  const previewFontPx = Math.max(11, Math.min(22, Math.round((Number(config.sub_size || 96) / 96) * 15)));

  const sampleWords = config.sub_caps
    ? ["ЭТО", "ЛУЧШИЙ", "МОМЕНТ"]
    : ["Это", "лучший", "момент"];

  const bannerY = Math.max(0, Math.min(1800, Number(config.banner_y ?? 320)));
  const bannerTopPct = Math.max(4, Math.min(82, (bannerY / 1920) * 100));
  const bannerWidthPct = Math.max(25, Math.min(92, Number(config.banner_scale ?? 60)));

  const hookY = Math.max(0, Math.min(1600, Number(config.hook_y ?? 220)));
  const hookTopPct = Math.max(4, Math.min(72, (hookY / 1920) * 100));

  const retentionVer = assets?.retention_preview_version || "1";

  const badgeEnabled =
    config.source_mode === "movies" &&
    config.part_badge_enabled !== false &&
    config.movie_part_badge !== false;
  const badgePrefix = (config.part_badge_prefix || "Часть").trim() || "Часть";
  const badgeNum = config.part_start_number ?? config.movie_start_part ?? 1;
  const badgeY = Math.max(40, Math.min(1750, Number(config.part_badge_y ?? 140)));
  const badgeTopPct = (badgeY / 1920) * 100;
  const badgeAlign = config.part_badge_x_align || "center";
  const badgeCustomX = config.part_badge_x;

  const badgePosStyle: React.CSSProperties =
    badgeCustomX != null
      ? {
          top: `${badgeTopPct}%`,
          left: `${(Math.max(40, Math.min(1040, badgeCustomX)) / 1080) * 100}%`,
          transform: "translate(-50%, -50%)",
        }
      : badgeAlign === "left"
      ? { top: `${badgeTopPct}%`, left: "6.5%", transform: "translateY(-50%)" }
      : badgeAlign === "right"
      ? { top: `${badgeTopPct}%`, right: "6.5%", transform: "translateY(-50%)" }
      : { top: `${badgeTopPct}%`, left: "50%", transform: "translate(-50%, -50%)" };

  const updateBadgeFromPointer = (clientX: number, clientY: number) => {
    if (!onChange || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const rx = Math.max(0.04, Math.min(0.96, (clientX - rect.left) / rect.width));
    const ry = Math.max(0.02, Math.min(0.91, (clientY - rect.top) / rect.height));
    onChange({
      part_badge_x: Math.round(rx * 1080),
      part_badge_y: Math.max(40, Math.min(1750, Math.round(ry * 1920))),
    });
  };

  return (
    <div className="flex flex-col items-center">
      <div
        ref={stageRef}
        onPointerMove={(e) => {
          if (draggingBadge) updateBadgeFromPointer(e.clientX, e.clientY);
        }}
        onPointerUp={() => setDraggingBadge(false)}
        onPointerCancel={() => setDraggingBadge(false)}
        className={`relative aspect-[9/16] ${
          compact ? "w-[210px]" : "w-[260px]"
        } rounded-2xl overflow-hidden bg-[#09090B] border border-white/[0.1] select-none shrink-0`}
      >
        {/* Основной кадр */}
        <div className="absolute inset-0 flex flex-col">
          {isSplitCam ? (
            <>
              <div
                style={{ height: `${Math.max(20, Math.min(60, config.cam_pct || 35))}%` }}
                className={`${
                  config.cam_top ? "order-1" : "order-2"
                } relative bg-[#1D222D] flex items-center justify-center border-white/10 ${
                  config.cam_top ? "border-b" : "border-t"
                }`}
              >
                <div className="w-12 h-12 rounded-full bg-white/[0.08] border border-white/10 flex items-center justify-center text-[10px] text-[#9CA3AF]">
                  Вебка
                </div>
                <span className="absolute top-2 left-2 px-1.5 py-0.5 rounded bg-black/50 text-[10px] text-[#9CA3AF] tabular-nums">
                  {config.cam_pct || 35}%
                </span>
              </div>
              <div
                className={`${
                  config.cam_top ? "order-2" : "order-1"
                } flex-1 relative bg-[#14171F] flex items-center justify-center`}
              >
                <div className="text-center px-3">
                  <div className="text-[11px] font-medium text-[#D1D5DB]">Экран / Игра</div>
                  <div className="text-[10px] text-[#6B7280] mt-0.5">Основной кадр</div>
                </div>
              </div>
            </>
          ) : hasRetention ? (
            <>
              <div className="h-1/2 relative bg-[#161922] flex items-center justify-center border-b border-white/10">
                <div className="text-center px-3">
                  <div className="text-[11px] font-medium text-[#D1D5DB]">
                    {config.source_mode === "movies"
                      ? "Фильм (без чёрных полос)"
                      : config.crop_mode === "auto"
                      ? "Умный кроп (лицо)"
                      : "Основное видео"}
                  </div>
                  <div className="text-[10px] text-[#6B7280] mt-0.5">Верхняя половина 9:16</div>
                </div>
              </div>
              <div className="h-1/2 relative bg-[#10131A] flex items-center justify-center overflow-hidden">
                {config.retention_preset && (
                  <img
                    src={`/api/retention/preview/${encodeURIComponent(config.retention_preset)}?v=${retentionVer}`}
                    alt={retention?.name || config.retention_preset}
                    className="w-full h-full object-cover opacity-80"
                    onError={(e) => {
                      (e.currentTarget as HTMLImageElement).style.display = "none";
                    }}
                  />
                )}
                <div className="absolute inset-x-2 bottom-2 px-2 py-1 rounded bg-black/65 text-[10px] text-[#E5E7EB] text-center truncate">
                  Залипалка: {retention?.name || config.retention_preset}
                </div>
              </div>
            </>
          ) : config.crop_mode === "blur" ? (
            <div className="flex-1 relative bg-[#12151C] flex items-center justify-center">
              <div className="absolute inset-0 bg-[#1B1F2A]/60" />
              <div className="relative w-full aspect-video bg-[#1E2430] border-y border-white/10 flex flex-col items-center justify-center px-3">
                <span className="text-[11px] font-medium text-[#E5E7EB]">
                  {config.source_mode === "movies" ? "Фильм 16:9" : "Видео 16:9"}
                </span>
                <span className="text-[10px] text-[#9CA3AF] mt-0.5">Размытый фон сверху и снизу</span>
              </div>
            </div>
          ) : (
            <div className="flex-1 relative bg-[#171B24] flex items-center justify-center">
              <div className="text-center px-4">
                <div className="w-16 h-16 mx-auto rounded-full border border-dashed border-white/25 flex items-center justify-center mb-2">
                  <span className="text-[10px] text-[#A1A1AA]">9:16</span>
                </div>
                <div className="text-[11px] font-medium text-[#E5E7EB]">
                  {config.crop_mode === "auto" ? "Умный кроп (трекинг лица)" : "Центральный кроп"}
                </div>
                <div className="text-[10px] text-[#6B7280] mt-0.5">Полный вертикальный кадр</div>
              </div>
            </div>
          )}
        </div>

        {/* Разделитель */}
        {config.separator && (isSplitCam || hasRetention) && (
          <div
            className="absolute inset-x-0 top-1/2 -translate-y-1/2 h-[2px] z-10"
            style={{ backgroundColor: config.sep_color || "#FFFFFF" }}
          />
        )}

        {/* Бейдж фильма Часть N (перетаскиваемый мышкой) */}
        {badgeEnabled && (
          <div
            style={badgePosStyle}
            onPointerDown={(e) => {
              if (!onChange) return;
              e.stopPropagation();
              e.currentTarget.setPointerCapture(e.pointerId);
              setDraggingBadge(true);
            }}
            title={onChange ? "Перетащите плашку мышкой по кадру" : undefined}
            className={`absolute z-20 px-2.5 py-0.5 rounded bg-black/80 border border-white/20 text-[11px] font-semibold text-white whitespace-nowrap ${
              onChange ? (draggingBadge ? "cursor-grabbing ring-1 ring-white/50" : "cursor-grab hover:border-white/50") : ""
            }`}
          >
            {badgePrefix} {badgeNum}
          </div>
        )}

        {/* Заголовок-хук */}
        {config.hook_enabled && (
          <div
            style={{
              top: `${hookTopPct}%`,
              color: config.hook_color || "#FFFFFF",
            }}
            className="absolute inset-x-3 -translate-y-1/2 z-20 text-center font-bold text-xs leading-tight drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]"
          >
            {config.hook_text?.trim() || "Заголовок ролика"}
          </div>
        )}

        {/* Баннер */}
        {config.banner_file && (
          <div
            style={{
              top: `${bannerTopPct}%`,
              width: `${bannerWidthPct}%`,
            }}
            className="absolute left-1/2 -translate-x-1/2 -translate-y-1/2 z-20 px-2 py-1.5 rounded-lg bg-[#09090B]/90 border border-white/20 text-center"
          >
            <div className="text-[10px] font-medium text-[#F4F4F5] truncate">
              Баннер: {config.banner_file}
            </div>
            <div className="text-[9px] text-[#A1A1AA]">
              {config.banner_mode === "timed" ? "В паузах речи" : "Постоянно"} · {config.banner_scale}%
            </div>
          </div>
        )}

        {/* Субтитры */}
        {config.sub_style !== "Выкл" && (
          <div
            style={{
              bottom: `${subBottomPct}%`,
              fontFamily: config.sub_font || "sans-serif",
              fontSize: `${previewFontPx}px`,
            }}
            className="absolute inset-x-3 z-30 text-center font-extrabold leading-tight pointer-events-none"
          >
            {config.sub_style === "Караоке" ? (
              <span className="inline-flex flex-wrap justify-center gap-1 drop-shadow-[0_2px_3px_rgba(0,0,0,0.95)]">
                <span className="text-white">{sampleWords[0]}</span>
                <span style={{ color: accentHex }}>{sampleWords[1]}</span>
                <span className="text-white">{sampleWords[2]}</span>
              </span>
            ) : (
              <span
                className="inline-block px-2 py-0.5 rounded bg-black/70 text-white drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]"
                style={{ borderBottom: `2px solid ${accentHex}` }}
              >
                {sampleWords.join(" ")}
              </span>
            )}
          </div>
        )}
      </div>

      <div className="mt-2.5 flex items-center gap-3 text-[11px] text-[#9CA3AF] tabular-nums">
        <span>9:16 (1080×1920)</span>
        <span>·</span>
        <span>{config.sub_style === "Выкл" ? "Без субтитров" : config.sub_style}</span>
      </div>
    </div>
  );
};
