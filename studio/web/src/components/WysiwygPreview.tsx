import React, { useEffect, useRef, useState } from "react";
import { Eye, Pause, Play, Shield, Zap } from "lucide-react";
import type { AssetsInfo, Clip, StudioConfig } from "../types";

interface Props {
  config: StudioConfig;
  onChange: (patch: Partial<StudioConfig>) => void;
  selectedClip: Clip | null;
  previewUrl: string | null;
  assets: AssetsInfo | null;
  onTestRender: () => Promise<void>;
  testRendering: boolean;
  testRenderError: string;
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
  }, [videoSrc]);

  const scale = stageW / 1080; // Масштаб относительно логического кадра 1080x1920

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragTarget || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    const relY = Math.max(0.03, Math.min(0.95, (e.clientY - rect.top) / rect.height));
    const logicalY = Math.round(relY * 1920);
    if (dragTarget === "banner") {
      onChange({ banner_y: Math.max(100, Math.min(1820, logicalY)) });
    } else if (dragTarget === "hook") {
      onChange({ hook_y: Math.max(80, Math.min(1760, logicalY)) });
    } else if (dragTarget === "subs") {
      onChange({ sub_margin_v: Math.max(120, Math.min(1680, 1920 - logicalY)) });
    }
  };

  const togglePlay = () => {
    const v = videoRef.current;
    if (!v || !videoSrc) return;
    if (v.paused) {
      v.play();
      setPlaying(true);
    } else {
      v.pause();
      setPlaying(false);
    }
  };

  const bannerAsset = assets?.banners.find((b) => b.name === config.banner_file);
  const accentHex =
    assets?.accents.find((a) => a.name === config.sub_accent)?.hex || "#FFE24A";

  const subPosY = 1920 - config.sub_margin_v;
  const subFontPx = Math.max(11, Math.round(config.sub_size * scale));
  const hookFontPx = Math.max(11, Math.round(config.hook_size * scale));

  return (
    <aside className="w-[370px] shrink-0 border-l border-[#232838] bg-[#11131B] flex flex-col h-full p-3 gap-2.5">
      <div className="flex items-center justify-between">
        <span className="text-xs font-semibold text-slate-200">WYSIWYG Превью 9:16</span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowLayers((v) => !v)}
            className={`px-2 py-1 rounded-lg text-[11px] border flex items-center gap-1 transition ${
              showLayers
                ? "bg-violet-600/20 border-violet-500 text-violet-200"
                : "bg-[#151821] border-[#232838] text-slate-400"
            }`}
            title="Показать/скрыть перетаскиваемые слои"
          >
            <Eye className="w-3 h-3" />
            Слои
          </button>
          <button
            type="button"
            onClick={() => setShowSafeZone((v) => !v)}
            className={`px-2 py-1 rounded-lg text-[11px] border flex items-center gap-1 transition ${
              showSafeZone
                ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                : "bg-[#151821] border-[#232838] text-slate-400"
            }`}
            title="Safe Zone TikTok / Reels / Shorts"
          >
            <Shield className="w-3 h-3" />
            Safe Zone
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
          className="relative h-full max-h-[600px] aspect-[9/16] rounded-2xl overflow-hidden bg-[#07080C] border border-[#232838] shadow-2xl select-none"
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
          ) : config.retention_preset ? (
            <div className="w-full h-full flex flex-col bg-[#090B12]">
              <div
                className="w-full bg-gradient-to-b from-[#171A27] to-[#11131D] border-b border-violet-500/40 flex items-center justify-center text-[11px] text-slate-300"
                style={{ height: `${config.crop_mode === "split" ? config.cam_pct : 50}%` }}
              >
                {config.crop_mode === "split" ? `Вебка (${config.cam_pct}%)` : "Основной кадр"}
              </div>
              <div className="relative flex-1 overflow-hidden">
                <img
                  src={`/api/retention/preview/${config.retention_preset}?size=hd&v=${assets?.retention_preview_version || "2"}`}
                  alt="Залипалка снизу"
                  className="w-full h-full object-cover opacity-95"
                />
                <span className="absolute bottom-2 left-1/2 -translate-x-1/2 px-2 py-0.5 rounded bg-black/75 border border-white/15 text-[10px] text-slate-200 whitespace-nowrap">
                  🎮 {assets?.retention_presets?.find((r) => r.id === config.retention_preset)?.name || config.retention_preset}
                </span>
              </div>
            </div>
          ) : (
            <div className="w-full h-full flex flex-col items-center justify-between p-4 bg-gradient-to-b from-[#161925] via-[#0D0F14] to-[#131622]">
              {config.crop_mode === "split" ? (
                <div className="w-full h-full flex flex-col gap-1 opacity-75">
                  <div
                    className={`w-full rounded-lg border border-dashed border-violet-500/60 bg-violet-950/20 flex items-center justify-center text-[11px] text-violet-300 ${
                      config.cam_top ? "order-1" : "order-2"
                    }`}
                    style={{ height: `${config.cam_pct}%` }}
                  >
                    Вебка ({config.cam_pct}%)
                  </div>
                  <div
                    className={`w-full rounded-lg border border-dashed border-slate-700 bg-slate-900/40 flex items-center justify-center text-[11px] text-slate-400 ${
                      config.cam_top ? "order-2" : "order-1"
                    }`}
                    style={{ height: `${100 - config.cam_pct}%` }}
                  >
                    Экран / Игра
                  </div>
                </div>
              ) : (
                <div className="m-auto text-center space-y-1 px-4">
                  <div className="text-xs font-medium text-slate-400">Макет 1080×1920</div>
                  <div className="text-[11px] text-slate-600">
                    Перетаскивайте слои мышью или выберите готовый клип слева
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Safe Zone Overlay */}
          {showSafeZone && (
            <div className="pointer-events-none absolute inset-0">
              <div className="absolute top-0 inset-x-0 h-[11%] bg-red-500/10 border-b border-dashed border-red-400/40 flex items-end justify-center pb-1">
                <span className="text-[9px] text-red-300/80 uppercase tracking-wider">Шапка соцсетей</span>
              </div>
              <div className="absolute right-1.5 bottom-[18%] w-9 flex flex-col items-center gap-2.5 opacity-60">
                {[1, 2, 3].map((k) => (
                  <div key={k} className="w-7 h-7 rounded-full bg-white/15 border border-white/25" />
                ))}
              </div>
              <div className="absolute bottom-0 inset-x-0 h-[16%] bg-red-500/10 border-t border-dashed border-red-400/40 flex items-start justify-center pt-1">
                <span className="text-[9px] text-red-300/80 uppercase tracking-wider">Описание / UI плеера</span>
              </div>
            </div>
          )}

          {/* Interactive Draggable Layers */}
          {showLayers && (
            <>
              {config.source_mode === "movies" &&
                (config.movie_split_mode || "parts") === "parts" &&
                config.movie_part_badge !== false && (
                  <div
                    style={{ top: "12%" }}
                    className="pointer-events-none absolute left-1/2 -translate-x-1/2 -translate-y-1/2 px-3 py-0.5 rounded-lg bg-black/75 border border-white/25 text-xs font-extrabold text-white shadow-lg"
                  >
                    Часть {config.movie_start_part || 1}
                  </div>
                )}

              {/* Hook Layer */}
              {config.hook_enabled && (
                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    setDragTarget("hook");
                  }}
                  style={{
                    top: `${(config.hook_y / 1920) * 100}%`,
                    fontSize: `${hookFontPx}px`,
                    color: config.hook_color,
                    fontFamily: config.sub_font,
                  }}
                  className="absolute left-1/2 -translate-x-1/2 -translate-y-1/2 w-[88%] text-center font-extrabold leading-tight cursor-ns-resize px-2 py-0.5 rounded border border-dashed border-transparent hover:border-amber-400/80 drop-shadow-[0_2px_4px_rgba(0,0,0,0.9)]"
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
                    top: `${(config.banner_y / 1920) * 100}%`,
                    width: `${config.banner_scale}%`,
                  }}
                  className="absolute left-1/2 -translate-x-1/2 -translate-y-1/2 cursor-ns-resize rounded border border-dashed border-violet-400/60 hover:border-violet-300 bg-black/15 overflow-hidden"
                  title="Потяните по вертикали для изменения Y"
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
                    top: `${(subPosY / 1920) * 100}%`,
                    fontSize: `${subFontPx}px`,
                    fontFamily: config.sub_font,
                  }}
                  className="absolute left-1/2 -translate-x-1/2 -translate-y-full w-[90%] text-center font-extrabold leading-tight cursor-ns-resize px-2 py-1 rounded border border-dashed border-transparent hover:border-emerald-400/80 drop-shadow-[0_2px_4px_rgba(0,0,0,0.95)]"
                >
                  {config.sub_style === "Караоке" ? (
                    <span>
                      <span style={{ color: accentHex }}>
                        {config.sub_caps ? "ПРИМЕР " : "Пример "}
                      </span>
                      <span className="text-white">
                        {config.sub_caps ? "СУБТИТРОВ" : "субтитров"}
                      </span>
                    </span>
                  ) : (
                    <span className="text-white">Пример фразы субтитров</span>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Player Controls */}
      <div className="flex items-center gap-2 bg-[#151821] border border-[#232838] rounded-xl px-2.5 py-1.5">
        <button
          type="button"
          disabled={!videoSrc}
          onClick={togglePlay}
          className="w-7 h-7 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 flex items-center justify-center text-white"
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
        <span className="text-[11px] text-slate-400 tabular-nums w-16 text-right">
          {currentTime.toFixed(1)}/{duration.toFixed(1)}
        </span>
      </div>

      {testRenderError && (
        <div className="text-[11px] text-red-400 bg-red-950/30 border border-red-900/40 rounded-lg px-2.5 py-1.5">
          {testRenderError}
        </div>
      )}

      {/* Test Render CTA */}
      <button
        type="button"
        disabled={testRendering}
        onClick={onTestRender}
        className="w-full py-2 rounded-xl bg-[#1A1F2E] hover:bg-violet-600/25 border border-violet-500/40 text-xs font-semibold text-violet-200 flex items-center justify-center gap-1.5 disabled:opacity-50 transition"
      >
        <Zap className="w-3.5 h-3.5 text-amber-400" />
        {testRendering ? "Рендерю 5 сек в FFmpeg…" : "⚡ Тест-рендер (5 с)"}
      </button>
    </aside>
  );
};
