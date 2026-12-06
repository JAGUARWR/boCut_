import React from "react";
import { RotateCcw, Upload, Volume2 } from "lucide-react";
import type { BannerAsset, StudioConfig } from "../types";

interface Props {
  value: Partial<StudioConfig>;
  fallback: StudioConfig;
  banners: BannerAsset[];
  onChange: (patch: Partial<StudioConfig>) => void;
  onUploadBanner?: (file: File) => Promise<void>;
  compact?: boolean;
}

const BG_MODES: Array<{ id: "none" | "green" | "black" | "black_screen"; label: string }> = [
  { id: "none", label: "Без удаления" },
  { id: "green", label: "Зелёный (хромакей)" },
  { id: "black", label: "Чёрный (мягкий)" },
  { id: "black_screen", label: "Чёрный (свечение)" },
];

export const BannerControls: React.FC<Props> = ({
  value,
  fallback,
  banners,
  onChange,
  onUploadBanner,
  compact = false,
}) => {
  const bannerFile = String(value.banner_file ?? fallback.banner_file ?? "");
  const bannerMode = (value.banner_mode ?? fallback.banner_mode ?? "loop") as "loop" | "timed";
  const bannerY = Number(value.banner_y ?? fallback.banner_y ?? 320);
  const bannerScale = Number(value.banner_scale ?? fallback.banner_scale ?? 60);
  const bgMode = (
    value.banner_bg_mode ??
    (value.banner_key_mode && value.banner_key_mode !== "off"
      ? value.banner_key_mode
      : fallback.banner_bg_mode) ??
    "none"
  ) as "none" | "green" | "black" | "black_screen";
  const similarity = Number(value.banner_key_similarity ?? fallback.banner_key_similarity ?? 0.22);
  const blend = Number(value.banner_key_blend ?? fallback.banner_key_blend ?? 0.08);

  const selectedAsset = banners.find((b) => b.name === bannerFile) || null;
  const hasAudio = Boolean(selectedAsset?.has_audio);
  const dur = selectedAsset?.duration || 0;
  const pauseRaw = value.banner_pause_video ?? fallback.banner_pause_video;
  const pauseEnabled = bannerMode === "loop" ? false : pauseRaw === null || pauseRaw === undefined ? hasAudio : Boolean(pauseRaw);

  return (
    <div className={`rounded-xl bg-[#09090B] border border-white/[0.07] ${compact ? "p-3" : "p-4"} space-y-3`}>
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-xs font-medium text-[#F4F4F5]">Баннер / оверлей</span>
          {selectedAsset && hasAudio && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#18181B] border border-white/[0.07] text-[10px] text-[#A1A1AA] tabular-nums">
              <Volume2 className="w-3 h-3" />
              Со звуком{dur > 0 ? ` · ${dur.toFixed(1)}с` : ""}
            </span>
          )}
        </div>
        {onUploadBanner && (
          <label className="px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-xs text-[#F4F4F5] inline-flex items-center gap-1.5 cursor-pointer shrink-0 transition-colors">
            <Upload className="w-3.5 h-3.5" />
            Загрузить
            <input
              type="file"
              accept=".mp4,.mov,.webm,.png,.jpg,.jpeg,.gif"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) {
                  void onUploadBanner(file).then(() => onChange({ banner_file: file.name }));
                }
              }}
            />
          </label>
        )}
      </div>

      <select
        value={bannerFile}
        onChange={(e) => {
          const nextName = e.target.value;
          const nextAsset = banners.find((b) => b.name === nextName);
          const patch: Partial<StudioConfig> = { banner_file: nextName };
          if (bannerMode !== "loop" && nextAsset?.has_audio && value.banner_pause_video == null) {
            patch.banner_pause_video = true;
          }
          onChange(patch);
        }}
        className="w-full bg-[#111113] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-[#F4F4F5]"
      >
        <option value="">Без баннера</option>
        {banners.map((b) => (
          <option key={b.name} value={b.name}>
            {b.name}{b.has_audio ? ` (со звуком · ${(b.duration || 0).toFixed(1)}с)` : ""}
          </option>
        ))}
      </select>

      {bannerFile && (
        <div className="space-y-3 pt-1">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-[#A1A1AA] mb-1">Режим показа</label>
              <select
                value={bannerMode}
                onChange={(e) => {
                  const m = e.target.value as "loop" | "timed";
                  onChange({
                    banner_mode: m,
                    banner_pause_video: m === "loop" ? false : hasAudio ? true : pauseEnabled,
                  });
                }}
                className="w-full bg-[#111113] border border-white/[0.07] rounded-lg px-2.5 py-1.5 text-xs text-[#F4F4F5]"
              >
                <option value="loop">Весь клип (постоянный)</option>
                <option value="timed">Только в паузах речи / середине</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] text-[#A1A1AA] mb-1">Удаление фона</label>
              <select
                value={bgMode}
                onChange={(e) => {
                  const nextBg = e.target.value as "none" | "green" | "black" | "black_screen";
                  onChange({
                    banner_bg_mode: nextBg,
                    banner_key_mode:
                      nextBg === "green" ? "green" : nextBg === "black" || nextBg === "black_screen" ? "black" : "off",
                  });
                }}
                className="w-full bg-[#111113] border border-white/[0.07] rounded-lg px-2.5 py-1.5 text-xs text-[#F4F4F5]"
              >
                {BG_MODES.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {bgMode !== "none" && (
            <div className="p-2.5 rounded-lg bg-[#111113] border border-white/[0.07] space-y-2">
              <div className="flex items-center justify-between text-[11px]">
                <span className="text-[#A1A1AA]">Тонкая настройка краёв</span>
                <button
                  type="button"
                  onClick={() => onChange({ banner_key_similarity: 0.22, banner_key_blend: 0.08 })}
                  className="inline-flex items-center gap-1 text-[#A1A1AA] hover:text-[#F4F4F5] transition-colors"
                >
                  <RotateCcw className="w-3 h-3" />
                  Сброс
                </button>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <div className="flex justify-between text-[10px] text-[#71717A] mb-0.5 tabular-nums">
                    <span>Чувствительность</span>
                    <span>{similarity.toFixed(2)}</span>
                  </div>
                  <input
                    type="range"
                    min={0.05}
                    max={0.55}
                    step={0.01}
                    value={similarity}
                    onChange={(e) => onChange({ banner_key_similarity: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>
                <div>
                  <div className="flex justify-between text-[10px] text-[#71717A] mb-0.5 tabular-nums">
                    <span>Мягкость краёв</span>
                    <span>{blend.toFixed(2)}</span>
                  </div>
                  <input
                    type="range"
                    min={0.01}
                    max={0.35}
                    step={0.01}
                    value={blend}
                    onChange={(e) => onChange({ banner_key_blend: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>
              </div>
            </div>
          )}

          {bannerMode !== "loop" && (
            <label className="flex items-start gap-2 text-xs text-[#F4F4F5] cursor-pointer p-2.5 rounded-lg bg-[#111113] border border-white/[0.07]">
              <input
                type="checkbox"
                checked={pauseEnabled}
                onChange={(e) => onChange({ banner_pause_video: e.target.checked })}
                className="mt-0.5 rounded"
              />
              <div>
                <div>Ставить видео на паузу во время баннера</div>
                <div className="text-[11px] text-[#71717A]">
                  Рекомендуется для баннеров с озвучкой — видео встанет на стоп-кадр и продолжится без потери речи
                </div>
              </div>
            </label>
          )}

          <div className="grid grid-cols-2 gap-3">
            <div>
              <div className="flex justify-between text-[11px] mb-1 tabular-nums">
                <span className="text-[#A1A1AA]">Ширина</span>
                <span className="text-[#F4F4F5]">{bannerScale}%</span>
              </div>
              <input
                type="range"
                min={25}
                max={95}
                value={bannerScale}
                onChange={(e) => onChange({ banner_scale: Number(e.target.value) })}
                className="w-full"
              />
            </div>
            <div>
              <div className="flex justify-between text-[11px] mb-1 tabular-nums">
                <span className="text-[#A1A1AA]">Позиция Y</span>
                <span className="text-[#F4F4F5]">{bannerY} px</span>
              </div>
              <input
                type="range"
                min={80}
                max={1650}
                step={20}
                value={bannerY}
                onChange={(e) => onChange({ banner_y: Number(e.target.value) })}
                className="w-full"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
