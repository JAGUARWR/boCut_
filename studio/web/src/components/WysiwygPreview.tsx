import React, { useEffect, useRef, useState } from "react";
import { Eye, Pause, Play, Shield, Zap } from "lucide-react";
import type { AssetsInfo, Clip, StudioConfig } from "../types";
import {
  hasRetentionSelection,
  isRetentionMode,
  normalizeHexColor,
  safeNum,
  safeSubtitleMarginV,
  safeHookYPct,
  subtitleOutlineShadow,
} from "../utils/configNorm";
import { BannerControls } from "./BannerControls";
import { RetentionLiveCanvas } from "./RetentionLiveCanvas";

interface Props {
  config: StudioConfig;
  onChange: (patch: Partial<StudioConfig>) => void;
  selectedClip: Clip | null;
  previewUrl: string | null;
  assets: AssetsInfo | null;
  onTestRender: () => Promise<void>;
  testRendering: boolean;
  testRenderError: string;
  previewRetention?: string;
}

type DragTarget = "banner" | "subs" | "hook" | null;

export const WysiwygPreview: React.FC<Props> = ({
  config,
  onChange,
  selectedClip,
  previewUrl,
  assets,
  onTestRender,
  testRendering,
  testRenderError,
  previewRetention,
}) => {
  const stageRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [stageW, setStageW] = useState(324);
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [showSafeZone, setShowSafeZone] = useState(true);
  const [showLayers, setShowLayers] = useState(true);
  const [dragTarget, setDragTarget] = useState<DragTarget>(null);

  const videoSrc =
    previewUrl ||
    (selectedClip?.status === "ready" && selectedClip.mp4_path
      ? `/api/media/clip/${selectedClip.id}?v=${encodeURIComponent(selectedClip.updated_at || selectedClip.mp4_path)}`
      : null);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      if (entries[0]) setStageW(entries[0].contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    setPlaying(false);
    setCurrentTime(0);
    setDuration(0);
    setShowLayers(!videoSrc);
  }, [videoSrc]);

  const scale = stageW / 1080; // Масштаб относительно логического кадра 1080x1920

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragTarget || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    const relX = Math.max(0.1, Math.min(0.9, (e.clientX - rect.left) / rect.width));
    const relY = Math.max(0.03, Math.min(0.95, (e.clientY - rect.top) / rect.height));
    const x=Math.abs(relX-.5)<.02?50:Math.round(relX*100);
    const logicalY = Math.round(relY * 1920);
    if (dragTarget === "banner") {
      onChange({ banner_x_pct:x,banner_y: Math.max(100, Math.min(1820, logicalY)) });
    } else if (dragTarget === "hook") {
      let rx = relX * 100;
      if (Math.abs(rx - 50) <= 2.5) rx = 50;
      onChange({
        edit_hook:true,hook_x_pct: Math.max(10, Math.min(90, Math.round(rx))),
        hook_y_pct: Math.max(8, Math.min(88, Math.round(relY * 100))),
      });
    } else if (dragTarget === "subs") {
      // Единая ручная позиция: центр субтитров в % от высоты 1920.
      const pct = Math.max(10, Math.min(92, Math.round((logicalY / 1920) * 100)));
      onChange({ edit_sub:true,subtitle_x_pct:x,subtitle_y_pct: pct });
    }
  };

  const togglePlay = () => {
    const v = videoRef.current;
    if (!v || !videoSrc) return;
    if (v.paused) {
      v.play().then(() => setPlaying(true)).catch(() => setPlaying(false));
    } else {
      v.pause();
      setPlaying(false);
    }
  };

  const bannerList = Array.isArray(assets?.banners) ? assets.banners : [];
  const accentList = Array.isArray(assets?.accents) ? assets.accents : [];
  const bannerAsset = bannerList.find((b) => b.name === config.banner_file);
  const accentHex = normalizeHexColor(
    config.sub_accent_color ||
      accentList.find((a) => a.name === config.sub_accent)?.hex,
    "#FFE24A"
  );
  const subTextHex = normalizeHexColor(config.sub_color, "#FFFFFF");
  const outlineEnabled = config.sub_outline_enabled !== false;
  const highlightEnabled = config.sub_highlight_enabled !== false;
  const outlineColor = normalizeHexColor(config.sub_outline_color, "#000000");
  const subOutlineShadow = subtitleOutlineShadow(outlineEnabled, outlineColor, 1.1);

  const layout = {
    webcamLocked: config.source_mode !== "movies" && Boolean(config.webcam_locked),
    camPct: config.cam_pct,
    hasRetention: config.retention_enabled !== false && isRetentionMode(config.crop_mode) &&
      (hasRetentionSelection(config) || Boolean(previewRetention)),
  };
  const subPosY =
    config.subtitle_y_pct == null
      ? 1920 - safeSubtitleMarginV(config.crop_mode, config.sub_margin_v, { ...layout, fontSize: config.sub_size })
      : Math.round((1920 * Math.max(10, Math.min(92, config.subtitle_y_pct))) / 100);
  const subFontPx = config.sub_size * scale;
  const hookFontPx = safeNum(config.hook_font_size ?? config.hook_size, 58) * scale;
  const hookXPct = Math.max(10, Math.min(90, safeNum(config.hook_x_pct, 50)));
  const rawHookY = Math.max(
    8,
    Math.min(88, safeNum(config.hook_y_pct, (Math.max(0, Math.min(1600, safeNum(config.hook_y, 384))) / 1920) * 100))
  );
  const hookYPct = safeHookYPct(config.crop_mode, rawHookY, {
    ...layout, hookFontSize: config.hook_font_size ?? config.hook_size,
  });
  const hookFontName = config.hook_font_name || "Montserrat ExtraBold, sans-serif";
  const hookTextColor = config.hook_text_color || config.hook_color || "#FFFFFF";
  const isFullRetentionMode = config.crop_mode === "full_retention";

  const retentionEnabled = config.retention_enabled !== false;

  // Залипалка показывается только в поддерживающем режиме и только когда
  // она реально выбрана (или пользователь кликнул строку для превью).
  const showRetention = layout.hasRetention;
  const isFullRetention = isFullRetentionMode && showRetention;
  const retHeightPct = Math.max(35, Math.min(65, Math.round(safeNum(config.retention_height_pct, 50))));
  const retList = Array.isArray(assets?.retentions) ? assets.retentions : [];
  const retPresetList = Array.isArray(assets?.retention_presets) ? assets.retention_presets : [];
  const selectedRetList = Array.isArray(config.retention_videos)
    ? config.retention_videos.filter((x) => typeof x === "string" && Boolean(x))
    : [];
  const legacySingle =
    config.retention_video && config.retention_video !== "random" ? config.retention_video : "";
  const retKey = String(
    (retentionEnabled ? previewRetention : "") || selectedRetList[0] || legacySingle || config.retention_preset || ""
  ).trim();
  const retPresetId = retPresetList.some((p) => p.id === retKey)
    ? retKey
    : !retKey
      ? String(config.retention_preset || "")
      : "";
  const retPreset = retPresetList.find((p) => p.id === retPresetId);
  const retVideoUrl = retPresetId
    ? undefined
    : retList.find((r) => r.name === retKey)?.url ||
      (retKey ? `/api/retentions/${encodeURIComponent(retKey)}` : undefined);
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

  return (
    <div className="p-4 flex flex-col gap-3">
      <div className="flex items-center justify-between">
        <span className="text-[13px] font-medium text-text2">Макет 9:16</span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowLayers((v) => !v)}
            className={`px-2.5 py-1 rounded-lg text-[13px] border flex items-center gap-1 transition-colors ${
 showLayers
 ? "bg-card border-line-strong text-text"
 : "bg-transparent border-line text-text2 hover:text-text"
 }`}
            title="Показать/скрыть перетаскиваемые слои"
          >
            <Eye className="w-3 h-3" />
            Слои
          </button>
          <button
            type="button"
            onClick={() => setShowSafeZone((v) => !v)}
            className={`px-2.5 py-1 rounded-lg text-[13px] border flex items-center gap-1 transition-colors ${
 showSafeZone
 ? "bg-card border-line-strong text-text"
 : "bg-transparent border-line text-text2 hover:text-text"
 }`}
            title="Безопасная зона TikTok / Reels / Shorts"
          >
            <Shield className="w-3 h-3" />
            Границы
          </button>
        </div>
      </div>

      {/* 9:16 Canvas */}
      <div className="flex-1 min-h-0 flex items-center justify-center">
        <div
          ref={stageRef}
          onPointerMove={handlePointerMove}
          onPointerUp={() => setDragTarget(null)}
          onPointerLeave={() => setDragTarget(null)}
          className="relative h-full max-w-full max-h-[min(600px,calc(var(--ui-vh)-250px))] aspect-[9/16] rounded-2xl overflow-hidden bg-bg0 border border-line shadow-none select-none"
        >
          {videoSrc ? (
            <video
              ref={videoRef}
              src={videoSrc}
              onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
              onLoadedMetadata={(e) => setDuration(e.currentTarget.duration || 0)}
              onEnded={() => setPlaying(false)}
              className="w-full h-full object-cover"
            />
          ) : showRetention ? (() => {
            const splitHasWebcam =
              (config.crop_mode === "split" ||
                config.crop_mode === "webcam_retention" ||
                config.crop_mode === "webcam_blur") &&
              layout.webcamLocked;
            const topPct = !isFullRetention && splitHasWebcam
              ? Math.max(25, Math.min(50, config.cam_pct || 35))
              : 100 - retHeightPct;
            const botPct = 100 - topPct;
            return (
            <div className="w-full h-full flex flex-col bg-bg1">
              <div
                className="w-full bg-card border-b border-line-strong flex items-center justify-center text-[13px] text-text2"
                style={{
                  height: `${topPct}%`,
                }}
              >
                {isFullRetention
                  ? `Видео целиком (${topPct}%)`
                  : splitHasWebcam
                    ? `Вебка (${topPct}%)`
                    : `Основной кадр (${topPct}%)`}
              </div>
              <div
                className="relative bg-bg0 flex items-center justify-center overflow-hidden"
                style={{ height: `${botPct}%` }}
              >
                {retVideoUrl ? (
                  <video
                    key={retVideoUrl}
                    src={retVideoUrl}
                    muted
                    loop
                    autoPlay
                    playsInline
                    className="w-full h-full object-contain"
                  />
                ) : retPresetId ? (
                  <div className="absolute inset-0">
                    <RetentionLiveCanvas
                      preset={retPresetId}
                      aspect="half"
                      seed={42}
                      showControls={false}
                      className="w-full h-full"
                    />
                  </div>
                ) : (
                  <span className="text-[12.5px] text-text2 px-3 text-center">
                    Выберите залипалку
                  </span>
                )}
                <span className="absolute bottom-2 left-1/2 -translate-x-1/2 px-2 py-0.5 rounded bg-black/75 border border-line-strong text-[12.5px] text-text whitespace-nowrap max-w-[90%] truncate">
                  Залипалка: {retPreset?.name || (retKey !== "random" ? retKey : "без названия")}
                </span>
              </div>
            </div>
            );
          })() : (
            <div className="w-full h-full flex flex-col items-center justify-between p-4 bg-card">
              {config.crop_mode === "split" || config.crop_mode === "webcam_retention" ? (
                <div className="w-full h-full flex flex-col gap-1 opacity-75">
                  <div
                    className={`w-full rounded-lg border border-dashed border-line-strong bg-accent/10 flex items-center justify-center text-[13px] text-text ${
 config.cam_top ? "order-1" : "order-2"
 }`}
                    style={{ height: `${config.cam_pct}%` }}
                  >
                    Вебка ({config.cam_pct}%)
                  </div>
                  <div
                    className={`w-full rounded-lg border border-dashed border-line-strong bg-bg1/40 flex items-center justify-center text-[13px] text-text2 ${
 config.cam_top ? "order-2" : "order-1"
 }`}
                    style={{ height: `${100 - config.cam_pct}%` }}
                  >
                    {config.crop_mode === "webcam_retention"
                      ? "Залипалка"
                      : config.screen_region
                        ? "Экран / Игра · выбран фокус"
                        : "Экран / Игра"}
                  </div>
                </div>
              ) : config.crop_mode === "webcam_blur" ? (
                <div className="relative w-full h-full rounded-lg border border-dashed border-line bg-bg0 overflow-hidden">
                  <div className="absolute inset-0 bg-white/[0.05] blur-2xl" />
                  <div className="absolute inset-x-0 top-[30%] h-[40%] rounded-lg bg-accent/15 border border-dashed border-line-strong flex items-center justify-center text-[13px] text-text">
                    Вебка по центру
                  </div>
                  <div className="absolute bottom-2 inset-x-0 text-center text-[12.5px] text-text3">
                    Мягкий блюр сверху и снизу
                  </div>
                </div>
              ) : (
                <div className="m-auto text-center space-y-1 px-4">
                  <div className="text-[13px] font-medium text-text2">Макет 1080×1920</div>
                  <div className="text-[13px] text-text3">
                    Перетаскивайте слои мышью или выберите готовый клип в списке
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Safe Zone Overlay */}
          {showSafeZone && (
            <div className="pointer-events-none absolute inset-0">
              <div className="absolute top-0 inset-x-0 h-[11%] bg-danger/10 border-b border-dashed border-line flex items-end justify-center pb-1">
                <span className="text-[12.5px] text-danger/80">Шапка соцсетей</span>
              </div>
              <div className="absolute right-1.5 bottom-[18%] w-9 flex flex-col items-center gap-2.5 opacity-60">
                {[1, 2, 3].map((k) => (
                  <div key={k} className="w-7 h-7 rounded-full bg-white/15 border border-line-strong" />
                ))}
              </div>
              <div className="absolute bottom-0 inset-x-0 h-[16%] bg-danger/10 border-t border-dashed border-line flex items-start justify-center pt-1">
                <span className="text-[12.5px] text-danger/80">Описание и кнопки</span>
              </div>
            </div>
          )}

          {/* Interactive Draggable Layers */}
          {showLayers && (
            <>
              {config.source_mode === "movies" &&
                (config.movie_split_mode || "parts") === "parts" &&
                config.part_badge_enabled === true &&
                config.movie_part_badge !== false && (
                  <div
                    style={badgePosStyle}
                    className="pointer-events-none absolute px-3 py-0.5 rounded-lg bg-black/75 border border-line-strong text-[13px] font-extrabold text-text shadow-none whitespace-nowrap"
                  >
                    {badgePrefix} {badgeNum}
                  </div>
                )}

              {/* Hook Layer */}
              {config.hook_enabled && (!videoSrc || currentTime < (config.hook_duration_sec ?? 3.5)) && (
                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    setDragTarget("hook");
                  }}
                  style={{
                    left: `${hookXPct}%`,
                    top: `${hookYPct}%`,
                    transform: "translate(-50%, -50%)",
                    fontSize: `${hookFontPx}px`,
                    color: hookTextColor,
                    fontFamily: hookFontName,
                    textTransform: config.hook_uppercase ? "uppercase" : undefined,
                    width: `${config.hook_max_width_pct ?? 84}%`,
                  }}
                  className="absolute text-center font-extrabold leading-tight cursor-move px-2 py-0.5 rounded border border-dashed border-transparent hover:border-line drop-shadow-[0_2px_4px_rgba(0,0,0,0.9)]"
                >
                  {config.hook_text || "ТЕКСТ ХУКА"}
                </div>
              )}

              {/* Banner Layer */}
              {bannerAsset && (
                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    setDragTarget("banner");
                  }}
                  style={{
                    left:(config.banner_x_pct??50)+"%",top: `${(config.banner_y / 1920) * 100}%`,
                    width: `${config.banner_scale}%`,
                  }}
                  className="absolute left-1/2 -translate-x-1/2 -translate-y-1/2 cursor-move rounded border border-dashed border-line-strong hover:border-accent/50 bg-black/15 overflow-hidden"
                  title="Переместить баннер"
                >
                  {bannerAsset.ext === "mp4" || bannerAsset.ext === "webm" || bannerAsset.ext === "mov" ? (
                    <video
                      src={bannerAsset.url}
                      autoPlay
                      loop
                      muted
                      playsInline
                      className="w-full h-auto pointer-events-none"
                    />
                  ) : (
                    <img
                      src={bannerAsset.url}
                      alt={bannerAsset.name}
                      className="w-full h-auto pointer-events-none"
                    />
                  )}
                </div>
              )}

              {/* Subtitles Layer */}
              {config.sub_style !== "Выкл" && (
                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    setDragTarget("subs");
                  }}
                  style={{
                    left:(config.subtitle_x_pct??50)+"%",top: `${(subPosY / 1920) * 100}%`,
                    fontSize: `${subFontPx}px`,
                    fontFamily: config.sub_font,
                    textShadow: config.hf_enabled ? undefined : subOutlineShadow,
                    WebkitTextStroke: config.hf_enabled && outlineEnabled
                      ? ((config.sub_outline_width ?? 5) * 2 * scale) + "px " + outlineColor : undefined,
                    paintOrder: "stroke fill",
                  }}
                  className={`absolute left-1/2 -translate-x-1/2 ${
 config.subtitle_y_pct != null ? "-translate-y-1/2" : "-translate-y-full"
 } w-[90%] text-center font-extrabold leading-tight cursor-move px-2 py-1 rounded border border-dashed border-transparent hover:border-line`}
                >
                  {config.hf_enabled || config.sub_style === "Караоке" ? (
                    <span>
                      <span style={{ color: highlightEnabled ? accentHex : subTextHex }}>
                        {config.sub_caps ? "ПРИМЕР " : "Пример "}
                      </span>
                      <span style={{ color: subTextHex }}>
                        {config.sub_caps ? "СУБТИТРОВ" : "субтитров"}
                      </span>
                    </span>
                  ) : (
                    <span style={{ color: subTextHex }}>Пример фразы субтитров</span>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Player Controls */}
      <div className="flex items-center gap-2 bg-bg1 border border-line rounded-xl px-2.5 py-1.5">
        <button
          type="button"
          disabled={!videoSrc}
          onClick={togglePlay}
          className="w-7 h-7 rounded-lg bg-cta hover:bg-cta-hover text-cta-ink disabled:opacity-40 flex items-center justify-center"
        >
          {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5 fill-current" />}
        </button>
        <input
          type="range"
          min={0}
          max={duration || 1}
          step={0.05}
          disabled={!videoSrc}
          value={currentTime}
          onChange={(e) => {
            const t = Number(e.target.value);
            if (videoRef.current) videoRef.current.currentTime = t;
            setCurrentTime(t);
          }}
          className="flex-1"
        />
        <span className="text-[13px] text-text2 tabular-nums w-16 text-right">
          {currentTime.toFixed(1)}/{duration.toFixed(1)}
        </span>
      </div>

      {testRenderError && (
        <div className="text-[13px] text-danger bg-card border border-line rounded-lg px-2.5 py-1.5">
          {testRenderError}
        </div>
      )}

      {/* Test Render CTA */}
      <button
        type="button"
        disabled={testRendering}
        onClick={onTestRender}
        className="w-full py-2 rounded-lg bg-cta hover:bg-cta-hover text-[13px] font-medium text-cta-ink flex items-center justify-center gap-1.5 disabled:opacity-50 transition-colors"
      >
        <Zap className="w-3.5 h-3.5" />
        {testRendering ? "Готовлю фрагмент на 5 секунд…" : "Собрать пробные 5 секунд"}
      </button>

      <BannerControls
        compact
        value={config}
        fallback={config}
        banners={assets?.banners || []}
        onChange={onChange}
      />
    </div>
  );
};
