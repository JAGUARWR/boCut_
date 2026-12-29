import React, { useEffect, useRef, useState } from "react";
import { karaokeLayout, overlayBox, webcamBox } from "../utils/clipPreview";
import { authHeaders } from "../api";
import type { AssetsInfo, StudioConfig } from "../types";
import {
  splitHeights,
  hasRetentionSelection,
  isRetentionMode,
  normalizeHexColor,
  safeHookYPct,
  safeNum,
  safeSubtitleMarginV,
  subtitleOutlineShadow,
} from "../utils/configNorm";
import { RetentionLiveCanvas } from "./RetentionLiveCanvas";

interface Props {
  tools?:{select:(id:string)=>void; selected:string; snap:boolean; guides:boolean};
  config: StudioConfig;
  assets: AssetsInfo | null;
  compact?: boolean;
  sampleHookText?: string;
  previewRetention?: string;
  onChange?: (patch: Partial<StudioConfig>) => void;
  videoUrl?: string | null;
  videoRef?: React.RefObject<HTMLVideoElement>;
  onVideoTimeUpdate?: () => void;
  onVideoLoaded?: () => void;
  onVideoEnded?: () => void;
  isReadyClipVideo?: boolean;
  liveSubtitleWords?: { word: string; active?: boolean; censored?: boolean }[] | null;
  hideSampleSubtitles?: boolean;
  overlayImageUrl?: string | null;
  previewTimeSec?: number;
  onOverlayPositionChange?: (x: number, y: number) => void;
}

const ACCENT_HEX: Record<string, string> = {
  "Жёлтый": "#FFE24A",
  "Белый": "#FFFFFF",
  "Голубой": "#3DC8FF",
  "Зелёный": "#6BFF8C",
  "Оранжевый": "#FF8A3D",
  "Розовый": "#FF5C8A",
  "Красный": "#F87171",
};

export const ClipLivePreview: React.FC<Props> = ({
  config,
  assets,
  compact = false, tools,
  sampleHookText,
  previewRetention,
  onChange,
  videoUrl,
  videoRef,
  onVideoTimeUpdate,
  onVideoLoaded,
  onVideoEnded,
  isReadyClipVideo = false,
  liveSubtitleWords,
  hideSampleSubtitles = false,
  overlayImageUrl,
  previewTimeSec,
  onOverlayPositionChange,
}) => {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [overlaySize, setOverlaySize] = useState<{ src: string; width: number; height: number }>();
  const [videoAspect, setVideoAspect] = useState(16 / 9);
  const [draggingBadge, setDraggingBadge] = useState(false);
  const [draggingBanner, setDraggingBanner] = useState(false);
  const [draggingHook, setDraggingHook] = useState(false);
  const [draggingSubs, setDraggingSubs] = useState(false);
  const [draggingOverlay, setDraggingOverlay] = useState(false);
  const [bannerMediaUrl, setBannerMediaUrl] = useState<string | null>(null);
  const [bannerPreviewUrl, setBannerPreviewUrl] = useState<string | null>(null);
  const [bannerUpdating, setBannerUpdating] = useState(false);
  const [bannerLoadError, setBannerLoadError] = useState(false);
  const [keyCanvasFallback, setKeyCanvasFallback] = useState(false);
  const keyVideoRef = useRef<HTMLVideoElement | null>(null);
  const keyCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const camVideoRef = useRef<HTMLVideoElement | null>(null);
  const bannerMediaUrlRef = useRef<string | null>(null);
  const bannerPreviewUrlRef = useRef<string | null>(null);

  const accentHex = normalizeHexColor(
    config.sub_accent_color || assets?.accents?.find((a) => a.name === config.sub_accent)?.hex ||
      ACCENT_HEX[config.sub_accent],
    "#FFE24A"
  );
  const subTextHex = normalizeHexColor(config.sub_color, "#FFFFFF");

  const retentionMode = isRetentionMode(config.crop_mode);
  const retentionEnabled = config.retention_enabled !== false;
  const hasRetention = retentionEnabled && retentionMode && hasRetentionSelection(config);
  const isFullRetention = config.crop_mode === "full_retention" && hasRetention;
  const retHeightPct = Math.max(35, Math.min(65, Math.round(safeNum(config.retention_height_pct, 50))));
  const retList = Array.isArray(assets?.retentions) ? assets.retentions : [];
  const presetList = Array.isArray(assets?.retention_presets) ? assets.retention_presets : [];
  const selectedRetList = Array.isArray(config.retention_videos)
    ? config.retention_videos.filter((x) => typeof x === "string" && Boolean(x))
    : [];
  const legacySingle =
    config.retention_video && config.retention_video !== "random" ? config.retention_video : "";
  const retKey = String(
    (retentionEnabled && retentionMode ? previewRetention : "") ||
      selectedRetList[0] ||
      legacySingle ||
      config.retention_preset ||
      ""
  ).trim();
  const retPresetId = presetList.some((p) => p.id === retKey)
    ? retKey
    : !retKey
      ? String(config.retention_preset || "")
      : "";
  const retPreset = presetList.find((p) => p.id === retPresetId);
  const retVideoUrl = retPresetId
    ? undefined
    : retList.find((r) => r.name === retKey)?.url ||
      (retKey ? `/api/retentions/${encodeURIComponent(retKey)}` : undefined);
  const isSplitCam =
    (config.crop_mode === "split" ||
      config.crop_mode === "webcam_retention" ||
      config.crop_mode === "webcam_blur") &&
    config.source_mode !== "movies";
  // Верхняя зона — реальная вебка только если её выбрали/нашли. Иначе
  // показываем полный кадр, как его рендерит FFmpeg (без кропа в угол).
  const splitHasWebcam = isSplitCam && Boolean(config.webcam_locked);
  const camHeight = splitHeights(config.cam_pct)[0];
  const camPct = camHeight / 1920 * 100;
  const blurWebcam = config.crop_mode === "webcam_blur" ||
    (config.crop_mode === "webcam_retention" && !hasRetention);
  const region = config.webcam_region;
  const camCropStyle = splitHasWebcam && region?.[2] > 0 && region?.[3] > 0
    ? webcamBox(region, videoAspect, 1080 / (blurWebcam ? 1200 : camHeight), blurWebcam)
    : undefined;
  const screenRegion = config.screen_region;
  const screenHasFocus =
    Array.isArray(screenRegion) &&
    screenRegion.length === 4 &&
    Number(screenRegion[2]) > 0 &&
    Number(screenRegion[3]) > 0;
  const screenCropStyle = screenHasFocus
    ? webcamBox(
        screenRegion as [number, number, number, number],
        videoAspect,
        1080 / Math.max(2, 1920 - camHeight)
      )
    : undefined;

  const subFontSize = Number(config.sub_size || (config.sub_style === "Караоке" ? 96 : 72));
  const baseMarginV = Math.max(40, Math.min(1800, Number(config.sub_margin_v ?? 400)));
  const webcamLockedPreview = isSplitCam && Boolean(config.webcam_locked);
  const marginV = safeSubtitleMarginV(config.crop_mode, baseMarginV, {
    camPct: config.cam_pct,
    webcamLocked: webcamLockedPreview,
    hasRetention,
    fontSize: subFontSize,
  });
  // Container units track the actual width under UI zoom and compact layouts.
  const karaokeTokens = config.hf_enabled || config.sub_style === "Караоке"
    ? (liveSubtitleWords || []).map(w => w.censored ? "***" : config.sub_caps ? w.word.toUpperCase() : w.word)
    : [];
  const karaoke = karaokeLayout(karaokeTokens, subFontSize);
  const previewFont = `${karaoke.size * 100 / 1080}cqw`;

  const sampleWords = config.sub_caps
    ? ["ЭТО", "ЛУЧШИЙ", "МОМЕНТ"]
    : ["Это", "лучший", "момент"];
  const samplePhrase = "Это лучший момент";

  const bannerY = Math.max(40, Math.min(1880, Number(config.banner_y ?? 320)));
  const bannerTopPct = (bannerY / 1920) * 100;
  const bannerWidthPct = Math.max(10, Math.min(100, Number(config.banner_scale ?? 60)));
  const bannerName = (config.banner_file || "").trim();
  const bannerAsset = (assets?.banners || []).find((b) => b.name === bannerName || b.path === bannerName);
  const bannerFileKey = bannerAsset?.name || (bannerName ? bannerName.split(/[/\\]/).pop() || bannerName : "");
  const bannerExt = (bannerAsset?.ext || bannerFileKey.split(".").pop() || "").toLowerCase();
  const bannerIsVideo = bannerAsset?.is_video ?? ["mp4", "webm", "mov", "mkv", "avi"].includes(bannerExt);
  const rawBgMode = config.banner_bg_mode || (config.banner_key_mode === "off" ? "none" : config.banner_key_mode) || "none";
  const bannerBgMode = (rawBgMode as string) === "off" ? "none" : rawBgMode;
  const keyColor = bannerBgMode === "green" ? config.banner_key_color?.trim() || "" : "";
  const bannerSim = Number(config.banner_key_similarity ?? (bannerBgMode === "black" ? 0.12 : 0.20));
  const bannerBlend = Number(config.banner_key_blend ?? 0.08);
  const needsKeyPreview = bannerBgMode !== "none";
  const keyParamsRef = useRef({ sim: bannerSim, blend: bannerBlend, bgMode: bannerBgMode });
  keyParamsRef.current = { sim: bannerSim, blend: bannerBlend, bgMode: bannerBgMode };
  const redrawPausedRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      if (bannerMediaUrlRef.current) {
        URL.revokeObjectURL(bannerMediaUrlRef.current);
        bannerMediaUrlRef.current = null;
      }
      if (bannerPreviewUrlRef.current) {
        URL.revokeObjectURL(bannerPreviewUrlRef.current);
        bannerPreviewUrlRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!bannerFileKey || (needsKeyPreview && !bannerIsVideo)) {
      setBannerMediaUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        bannerMediaUrlRef.current = null;
        return null;
      });
      return;
    }
    const ctrl = new AbortController();
    setBannerLoadError(false);
    fetch(`/api/banners/${encodeURIComponent(bannerFileKey)}/media`, {
      headers: authHeaders(),
      credentials: "same-origin",
      signal: ctrl.signal,
    })
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.blob();
      })
      .then((blob) => {
        if (ctrl.signal.aborted) return;
        const created = URL.createObjectURL(blob);
        setBannerMediaUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          bannerMediaUrlRef.current = created;
          return created;
        });
      })
      .catch((err) => {
        if ((err as Error)?.name !== "AbortError") {
          setBannerLoadError(true);
        }
      });
    return () => {
      ctrl.abort();
    };
  }, [bannerFileKey, needsKeyPreview, bannerIsVideo]);

  useEffect(() => {
    setKeyCanvasFallback(false);
  }, [bannerFileKey, bannerBgMode, bannerIsVideo]);

  useEffect(() => {
    if (!bannerFileKey || !needsKeyPreview || (bannerIsVideo && !keyCanvasFallback)) {
      setBannerPreviewUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        bannerPreviewUrlRef.current = null;
        return null;
      });
      setBannerUpdating(false);
      return;
    }
    const ctrl = new AbortController();
    setBannerUpdating(true);
    setBannerLoadError(false);
    const timer = window.setTimeout(() => {
      const qs = new URLSearchParams({
        bg_mode: bannerBgMode,
        key_color: keyColor,
        similarity: bannerSim.toFixed(3),
        blend: bannerBlend.toFixed(3),
      });
      fetch(`/api/banners/${encodeURIComponent(bannerFileKey)}/preview?${qs.toString()}`, {
        headers: authHeaders(),
        credentials: "same-origin",
        signal: ctrl.signal,
      })
        .then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.blob();
        })
        .then((blob) => {
          if (ctrl.signal.aborted) return;
          const url = URL.createObjectURL(blob);
          setBannerPreviewUrl((prev) => {
            if (prev) URL.revokeObjectURL(prev);
            bannerPreviewUrlRef.current = url;
            return url;
          });
          setBannerUpdating(false);
        })
        .catch((err) => {
          if ((err as Error)?.name !== "AbortError") {
            setBannerUpdating(false);
            setBannerLoadError(true);
          }
        });
    }, 150);
    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [bannerFileKey, needsKeyPreview, bannerIsVideo, keyCanvasFallback, bannerBgMode, keyColor, bannerSim, bannerBlend]);

  // Живая вырезка фона (зелёного/чёрного) для видео-баннеров на <canvas> без перезапуска видео
  useEffect(() => {
    if (!bannerIsVideo || !needsKeyPreview || !bannerMediaUrl || keyCanvasFallback) {
      redrawPausedRef.current = null;
      return;
    }
    let rafId = 0;
    let stopped = false;
    let hasDrawnFrame = false;
    const rgb = /^(?:#|0x)?([a-f0-9]{6})(?:[a-f0-9]{2})?$/i.exec(keyColor)?.[1];
    const packed = parseInt(rgb || "00B140", 16);
    let detectedKey: [number, number, number] | null = keyColor
      ? [packed >> 16, (packed >> 8) & 255, packed & 255] : null;

    const fallbackTimer = window.setTimeout(() => {
      if (!stopped && !hasDrawnFrame) {
        setKeyCanvasFallback(true);
      }
    }, 1500);

    const drawKeyedFrame = () => {
      const video = keyVideoRef.current;
      const canvas = keyCanvasRef.current;
      if (!video || !canvas || video.readyState < 2 || video.videoWidth <= 0 || video.videoHeight <= 0) {
        return;
      }
      const targetW = Math.min(360, video.videoWidth);
      const targetH = Math.max(1, Math.round((video.videoHeight / video.videoWidth) * targetW));
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      if (!ctx) return;
      try {
        ctx.clearRect(0, 0, targetW, targetH);
        ctx.drawImage(video, 0, 0, targetW, targetH);
        const frame = ctx.getImageData(0, 0, targetW, targetH);
        const d = frame.data;
        const { sim: rawSim, blend: rawBlend, bgMode: curMode } = keyParamsRef.current;
        const sim = Math.max(0.01, Math.min(0.8, rawSim));
        const blend = Math.max(0.0, Math.min(0.5, rawBlend));

        if (curMode === "green") {
          if (!detectedKey) {
            const corners = [
              2 * targetW + 2,
              2 * targetW + Math.max(0, targetW - 3),
              Math.max(0, targetH - 3) * targetW + 2,
              Math.max(0, targetH - 3) * targetW + Math.max(0, targetW - 3),
            ];
            let sr = 0;
            let sg = 0;
            let sb = 0;
            let cnt = 0;
            for (const idx of corners) {
              const off = idx * 4;
              if (off + 3 < d.length && d[off + 3] > 0 && d[off + 1] > d[off] + 20 && d[off + 1] > d[off + 2] + 20) {
                sr += d[off];
                sg += d[off + 1];
                sb += d[off + 2];
                cnt += 1;
              }
            }
            detectedKey = cnt > 0 ? [sr / cnt, sg / cnt, sb / cnt] : [0, 177, 64];
          }
        }
        // Match FFmpeg colorkey (normalised Euclidean RGB distance).
        const [kr, kg, kb] = curMode === "green" && detectedKey ? detectedKey : [0, 0, 0];
        const threshold = curMode === "black_screen" ? Math.max(0.01, sim * 0.25) : sim;
        const fade = curMode === "black_screen" ? Math.min(0.5, blend + 0.2) : blend;
        for (let i = 0; i < d.length; i += 4) {
          const dist = Math.hypot(d[i] - kr, d[i + 1] - kg, d[i + 2] - kb) / (255 * Math.sqrt(3));
          if (dist <= threshold) d[i + 3] = 0;
          else if (dist < threshold + fade) d[i + 3] *= (dist - threshold) / fade;
        }
        ctx.putImageData(frame, 0, 0);
        hasDrawnFrame = true;
      } catch {
        stopped = true;
        setKeyCanvasFallback(true);
      }
    };

    redrawPausedRef.current = drawKeyedFrame;

    const renderFrame = () => {
      if (stopped) return;
      drawKeyedFrame();
      rafId = window.requestAnimationFrame(renderFrame);
    };

    rafId = window.requestAnimationFrame(renderFrame);
    return () => {
      stopped = true;
      redrawPausedRef.current = null;
      window.clearTimeout(fallbackTimer);
      window.cancelAnimationFrame(rafId);
    };
  }, [bannerIsVideo, needsKeyPreview, bannerMediaUrl, keyCanvasFallback, keyColor]);

  useEffect(() => {
    const video = keyVideoRef.current;
    if (video && video.paused && redrawPausedRef.current) {
      redrawPausedRef.current();
    }
  }, [bannerSim, bannerBlend, bannerBgMode]);

  const updateBannerFromPointer = (clientY: number) => {
    if (!onChange || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    if (rect.height <= 0) return;
    const ry = Math.max(0.02, Math.min(0.98, (clientY - rect.top) / rect.height));
    onChange({
      banner_y: Math.max(40, Math.min(1880, Math.round(ry * 1920))),
    });
  };

  const hookXPct = Math.max(10, Math.min(90, safeNum(config.hook_x_pct, 50)));
  const hookBaseFont = config.hook_font_size ?? config.hook_size;
  const rawHookYPct = Math.max(
    8,
    Math.min(88, safeNum(config.hook_y_pct, (Math.max(0, Math.min(1600, safeNum(config.hook_y, 384))) / 1920) * 100))
  );
  const hookYPct = config.edit_hook?rawHookYPct:safeHookYPct(config.crop_mode, rawHookYPct, {
    camPct: config.cam_pct,
    webcamLocked: webcamLockedPreview,
    hasRetention,
    hookFontSize: hookBaseFont,
  });
  const hookFont = `${safeNum(hookBaseFont, 58) * 100 / 1080}cqw`;
  const hookVisible = previewTimeSec == null || (previewTimeSec >= 0 && previewTimeSec < safeNum(config.hook_duration_sec, 3.5));
  const hookBgStyle = config.hook_bg_style || "dark_box";
  const hookBgOpacity = Math.max(0, Math.min(1, safeNum(config.hook_bg_opacity, 0.75)));
  const hookMaxWidthPct = Math.max(50, Math.min(96, safeNum(config.hook_max_width_pct, 84)));
  const hookDisplayRaw =
    (sampleHookText && sampleHookText.trim()) ||
    config.hook_text?.trim() ||
    (previewTimeSec == null ? "Почему этот момент все пересматривают?" : "");
  const hookDisplayText = config.hook_uppercase ? hookDisplayRaw.toUpperCase() : hookDisplayRaw;

  const updateHookFromPointer = (clientX: number, clientY: number) => {
    if (!onChange || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    let rx = ((clientX - rect.left) / rect.width) * 100;
    const ry = ((clientY - rect.top) / rect.height) * 100;
    if (Math.abs(rx - 50) <= 2.5) rx = 50;
    onChange({
      hook_x_pct: Math.max(10, Math.min(90, Math.round(rx))),
      hook_y_pct: Math.max(8, Math.min(88, Math.round(ry))),
    });
  };

  // Позиция субтитров: ручная (subtitle_y_pct) или авто по MarginV текущей раскладки.
  const autoSubPct = config.hf_enabled
    ? isSplitCam && !config.cam_top ? Math.min(78, 89 - config.cam_pct) : 78
    : (1920 - marginV) / 1920 * 100;
  const subtitleYPct =
    config.subtitle_y_pct == null
      ? autoSubPct
      : Math.max(10, Math.min(92, safeNum(config.subtitle_y_pct, autoSubPct)));

  const updateSubsFromPointer = (clientY: number) => {
    if (!onChange || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    if (rect.height <= 0) return;
    const ry = ((clientY - rect.top) / rect.height) * 100;
    onChange({ subtitle_y_pct: Math.max(10, Math.min(92, Math.round(ry))) });
  };

  const outlineEnabled = config.sub_outline_enabled !== false;
  const highlightEnabled = config.sub_highlight_enabled !== false;
  const outlineColor = normalizeHexColor(config.sub_outline_color, "#000000");
  const subOutlineShadow = subtitleOutlineShadow(outlineEnabled, outlineColor, 1);
  const overlayX = Math.max(0, Math.min(1, safeNum(config.overlay_x, 0.5)));
  const overlayY = Math.max(0, Math.min(1, safeNum(config.overlay_y, 0.65)));
  const overlayScale = Math.max(0.1, Math.min(1, safeNum(config.overlay_scale, 0.65)));
  const overlayStyle = overlaySize && overlaySize.src === overlayImageUrl
    ? overlayBox(overlaySize.width, overlaySize.height, overlayX, overlayY, overlayScale)
    : { opacity: 0 };
  const overlayStart = config.overlay_start ?? null;
  const overlayEnd = config.overlay_end ?? null;
  const overlayTimeVisible =
    previewTimeSec == null ||
    ((overlayStart == null || previewTimeSec >= overlayStart) &&
      (overlayEnd == null || previewTimeSec <= overlayEnd));

  const updateOverlayFromPointer = (clientX: number, clientY: number) => {
    if (!onOverlayPositionChange || !stageRef.current) return;
    const rect = stageRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    onOverlayPositionChange(
      Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)),
      Math.max(0, Math.min(1, (clientY - rect.top) / rect.height))
    );
  };

  const badgeEnabled =
    config.source_mode === "movies" &&
    config.part_badge_enabled === true &&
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

  const move = useRef<((x: number, y: number) => void) | null>(null);
  const [lines, setLines] = useState<number[]>([]);
  const events = config.hf_overlay_events || [],
    titles = config.text_layers || [];
  const camera = config.camera_box || { x: 50, y: config.cam_top ? camPct / 2 : 100 - camPct / 2, scale: 1 };
  const screen = config.screen_box || {
    x: 50,
    y: config.cam_top ? 50 + camPct / 2 : 50 - camPct / 2,
    scale: 1,
  };
  const place = (x: number, y: number) => ({
    left: x + "%",
    top: y + "%",
    transform: "translate(-50%,-50%)",
  });
  const zone = (id: string) => {
    const cam = id === "camera",
      p = cam ? camera : screen;
    return tools
      ? {
          ...place(p.x, p.y),
          width: p.scale * 100 + "%",
          height: (cam ? camPct : 100 - camPct) * p.scale + "%",
          position: "absolute" as const,
          zIndex: cam ? 2 : 1,
          flex: "none",
        }
      : {};
  };
  const bind = (id: string) =>
    tools
      ? {
          "data-object": id,
          "data-selected": tools.selected === id,
          onPointerDown: (e: React.PointerEvent<HTMLElement>) => {
            if (!onChange || !stageRef.current) return;
            e.stopPropagation();
            e.preventDefault();
            tools.select(id);
            const stage = stageRef.current,
              rect = stage.getBoundingClientRect(),
              box = e.currentTarget.getBoundingClientRect();
            stage.setPointerCapture(e.pointerId);
            const resize = (e.target as HTMLElement).hasAttribute("data-resize");
            const x0 = e.clientX,
              y0 = e.clientY;
            const limit = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v));
            move.current = (cx, cy) => {
              const snap = (n: number, points: number[]) =>
                tools.snap ? (points.find((p) => Math.abs(p - n) < 1.8) ?? n) : n;
              const visualX = limit(
                snap(((box.left + box.width / 2 - rect.left + cx - x0) * 100) / rect.width, [8, 50, 84]),
                0,
                100,
              );
              const x = config.clip_mirror && (id === "camera" || id === "screen") ? 100 - visualX : visualX;
              const y = limit(
                snap(((box.top + box.height / 2 - rect.top + cy - y0) * 100) / rect.height, [11, 50, 84]),
                0,
                100,
              );
              setLines(resize ? [] : [visualX, y]);
              const k = 1 + (2 * (x === visualX ? 1 : -1) * (cx - x0)) / Math.max(1, box.width);
              if (id === "camera" || id === "screen") {
                const p = id === "camera" ? camera : screen;
                onChange({
                  [id + "_box"]: resize ? { ...p, scale: limit(p.scale * k, 0.2, 2) } : { ...p, x, y },
                });
              } else if (id === "hook")
                onChange(
                  resize
                    ? { hook_font_size: limit(Math.round(k * hookBaseFont), 28, 110) }
                    : { hook_x_pct: limit(x, 10, 90), hook_y_pct: limit(y, 8, 88) },
                );
              else if (id === "subs")
                onChange(
                  resize
                    ? { sub_size: limit(Math.round(k * subFontSize), 56, 136) }
                    : { subtitle_x_pct: limit(x, 5, 95), subtitle_y_pct: limit(y, 10, 92) },
                );
              else if (id === "banner")
                onChange(
                  resize
                    ? { banner_scale: limit(Math.round(k * bannerWidthPct), 10, 100) }
                    : { banner_x_pct: x, banner_y: Math.round(y * 19.2) },
                );
              else if (id.startsWith("ai"))
                onChange({
                  hf_overlay_events: events.map((v, i) =>
                    id === "ai" + i
                      ? {
                          ...v,
                          manual: true,
                          ...(resize ? { scale: limit((v.scale || 1) * k, 0.4, 2) } : { x, y }),
                        }
                      : v,
                  ),
                });
              else
                onChange({
                  text_layers: titles.map((v, i) =>
                    id === "title" + i
                      ? { ...v, ...(resize ? { size: limit(Math.round(v.size * k), 24, 180) } : { x, y }) }
                      : v,
                  ),
                });
            };
          },
        }
      : {};
  const handle = (id: string) => tools && <i data-resize={id} title="Изменить размер" />;
  const visible = (v: { hidden?: boolean; start_sec: number; duration_sec: number }) =>
    !v.hidden && (previewTimeSec ?? 0) >= v.start_sec && (previewTimeSec ?? 0) < v.start_sec + v.duration_sec;
  return (
    <div className="flex flex-col items-center">
      <div
        ref={stageRef} onLostPointerCapture={()=>{move.current=null;setLines([])}}
        onPointerMove={(e) => {
          move.current?.(e.clientX,e.clientY);
          if (draggingBadge) updateBadgeFromPointer(e.clientX, e.clientY);
          if (draggingBanner) updateBannerFromPointer(e.clientY);
          if (draggingHook) updateHookFromPointer(e.clientX, e.clientY);
          if (draggingSubs) updateSubsFromPointer(e.clientY);
          if (draggingOverlay) updateOverlayFromPointer(e.clientX, e.clientY);
        }}
        onPointerUp={() => {
          setDraggingBadge(false);
          setDraggingBanner(false);
          setDraggingHook(false);
          setDraggingSubs(false);
          setDraggingOverlay(false);
        }}
        onPointerCancel={() => {
          setDraggingBadge(false);
          setDraggingBanner(false);
          setDraggingHook(false);
          setDraggingSubs(false);
          setDraggingOverlay(false);
        }}
        style={{
          containerType: "inline-size",
          width: compact
            ? "clamp(150px, calc((var(--ui-vh) - 220px) * 0.5625), 210px)"
            : "clamp(170px, calc((var(--ui-vh) - 250px) * 0.5625), 260px)",
        }}
        className="relative aspect-[9/16] rounded-2xl overflow-hidden bg-bg0 border border-white/[0.1] select-none shrink-0"
      >
        {/* Основной кадр */}
        <div
          style={tools&&!isReadyClipVideo?{filter:"brightness("+(1+(config.clip_brightness||0))+") contrast("+(config.clip_contrast??1)+") saturate("+(config.clip_saturation??1)+")",transform:config.clip_mirror?"scaleX(-1)":undefined}:undefined}
          className="absolute inset-0 z-0 flex flex-col"
          onLoadedMetadataCapture={(event) => {
            const video = event.target;
            if (video instanceof HTMLVideoElement && video === videoRef?.current && video.videoHeight) {
              setVideoAspect(video.videoWidth / video.videoHeight);
              onVideoLoaded?.();
            }
          }}
        >
          {videoUrl && isReadyClipVideo ? (
            <div className="relative flex-1 bg-black flex items-center justify-center overflow-hidden">
              <video
                ref={videoRef}
                src={videoUrl}
                onTimeUpdate={onVideoTimeUpdate}
                onEnded={onVideoEnded}
                className="w-full h-full object-contain"
              />
            </div>
          ) : isFullRetention ? (
            <>
              <div
                style={{ height: `${100 - retHeightPct}%` }}
                className="relative bg-bg1 flex items-center justify-center overflow-hidden border-b border-line-strong"
              >
                {videoUrl ? (
                  <video
                    ref={videoRef}
                    src={videoUrl}
                    onTimeUpdate={onVideoTimeUpdate}
                    onEnded={onVideoEnded}
                    className="relative w-full h-full object-contain bg-bg1"
                  />
                ) : (
                  <>
                    <div className="absolute inset-0 bg-card/60" />
                    <div className="relative w-full h-full flex items-center justify-center p-2">
                      <div className="w-full aspect-video max-h-full bg-raised border border-line-strong rounded flex flex-col items-center justify-center px-2">
                        <span className="text-[13px] font-medium text-text">
                          {config.source_mode === "movies" ? "Фильм целиком" : "Видео целиком"}
                        </span>
                        <span className="text-[12.5px] text-text2 mt-0.5">Без обрезки ({100 - retHeightPct}%)</span>
                      </div>
                    </div>
                  </>
                )}
              </div>
              <div
                style={{ height: `${retHeightPct}%` }}
                className="relative bg-bg0 flex items-center justify-center overflow-hidden"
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
                    onError={(e) => {
                      (e.currentTarget as HTMLVideoElement).style.display = "none";
                    }}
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
                    Выберите базовую или загрузите свою залипалку
                  </span>
                )}
                <span className="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/60 text-[12.5px] text-text2 tabular-nums">
                  {retHeightPct}%
                </span>
                {(retPreset?.name || (!retPresetId && retVideoUrl && retKey !== "random")) && (
                  <span className="absolute bottom-1.5 left-1/2 -translate-x-1/2 max-w-[90%] truncate px-2 py-0.5 rounded bg-black/70 border border-line-strong text-[12.5px] text-text">
                    {retPreset?.name || retKey}
                  </span>
                )}
              </div>
            </>
          ) : config.crop_mode === "split" && !hasRetention && splitHasWebcam ? (
            <>
              <div
                {...bind("camera")} style={{height:camPct+"%",...zone("camera")}}
                className={`${
 config.cam_top ? "order-1" : "order-2"
 } relative bg-raised flex items-center justify-center border-line-strong overflow-hidden ${
 config.cam_top ? "border-b" : "border-t"
 }`}
              >
                {videoUrl ? (
                  <div className="absolute inset-0 overflow-hidden">
                    <video
                      ref={camVideoRef}
                      src={videoUrl}
                      muted
                      playsInline
                      onLoadedMetadata={(e) => {
                        const main = videoRef?.current;
                        if (main) e.currentTarget.currentTime = main.currentTime;
                      }}
                      style={camCropStyle}
                      className="pointer-events-none"
                    />
                  </div>
                ) : (
                  <div className="w-12 h-12 rounded-full bg-white/[0.08] border border-line-strong flex items-center justify-center text-[12.5px] text-text2">
                    Вебка
                  </div>
                )}
                <span className="absolute top-2 left-2 px-1.5 py-0.5 rounded bg-black/50 text-[12.5px] text-text2 tabular-nums">
                  {Math.round(camPct)}%
                </span>
                {handle("camera")}
              </div>
              <div {...bind("screen")} style={zone("screen")}
                className={`${
 config.cam_top ? "order-2" : "order-1"
 } flex-1 relative bg-bg1 flex items-center justify-center overflow-hidden`}
              >
                {videoUrl ? (
                  screenCropStyle ? (
                    <div className="absolute inset-0 overflow-hidden">
                      <video
                        ref={videoRef}
                        src={videoUrl}
                        onTimeUpdate={(e) => {
                          onVideoTimeUpdate?.();
                          const cam = camVideoRef.current;
                          if (cam && Math.abs(cam.currentTime - e.currentTarget.currentTime) > 0.2) {
                            cam.currentTime = e.currentTarget.currentTime;
                          }
                        }}
                        onPlay={() => {
                          camVideoRef.current?.play().catch(() => {});
                        }}
                        onPause={() => camVideoRef.current?.pause()}
                        onSeeked={(e) => {
                          const cam = camVideoRef.current;
                          if (cam) cam.currentTime = e.currentTarget.currentTime;
                        }}
                        onEnded={() => {
                          camVideoRef.current?.pause();
                          onVideoEnded?.();
                        }}
                        style={screenCropStyle}
                        className="pointer-events-none"
                      />
                    </div>
                  ) : (
                    <video
                      ref={videoRef}
                      src={videoUrl}
                      onTimeUpdate={(e) => {
                        onVideoTimeUpdate?.();
                        const cam = camVideoRef.current;
                        if (cam && Math.abs(cam.currentTime - e.currentTarget.currentTime) > 0.2) {
                          cam.currentTime = e.currentTarget.currentTime;
                        }
                      }}
                      onPlay={() => {
                        camVideoRef.current?.play().catch(() => {});
                      }}
                      onPause={() => camVideoRef.current?.pause()}
                      onSeeked={(e) => {
                        const cam = camVideoRef.current;
                        if (cam) cam.currentTime = e.currentTarget.currentTime;
                      }}
                      onEnded={() => {
                        camVideoRef.current?.pause();
                        onVideoEnded?.();
                      }}
                      className="w-full h-full object-cover"
                    />
                  )
                ) : (
                  <div className="text-center px-3">
                    <div className="text-[13px] font-medium text-text2">Экран / Игра</div>
                    <div className="text-[12.5px] text-text2 mt-0.5">
                      {screenHasFocus ? "Фокус области выбран" : "Основной кадр"}
                    </div>
                  </div>
                )}
                {handle("screen")}
              </div>
            </>
          ) : hasRetention ? (() => {
            const topPct = splitHasWebcam
              ? camPct
              : 100 - retHeightPct;
            const botPct = 100 - topPct;
            return (
            <>
              <div
                style={{ height: `${topPct}%` }}
                className="relative bg-bg1 flex items-center justify-center border-b border-line-strong overflow-hidden"
              >
                {videoUrl ? (
                  splitHasWebcam && camCropStyle ? (
                    <div className="absolute inset-0 overflow-hidden">
                      <video
                        ref={videoRef}
                        src={videoUrl}
                        onTimeUpdate={onVideoTimeUpdate}
                        onEnded={onVideoEnded}
                        style={camCropStyle}
                        className="pointer-events-none"
                      />
                    </div>
                  ) : (
                    <video
                      ref={videoRef}
                      src={videoUrl}
                      onTimeUpdate={onVideoTimeUpdate}
                      onEnded={onVideoEnded}
                      className={`w-full h-full ${config.crop_mode === "blur" ? "object-contain" : "object-cover"}`}
                    />
                  )
                ) : (
                  <div className="text-center px-3">
                    <div className="text-[13px] font-medium text-text2">
                      {splitHasWebcam
                        ? "Вебка"
                        : isSplitCam
                        ? "Основное видео"
                        : config.source_mode === "movies"
                        ? "Фильм (без чёрных полос)"
                        : config.crop_mode === "auto"
                        ? "Слежение за лицом"
                        : config.crop_mode === "blur"
                        ? "16:9 на размытом фоне"
                        : "Основное видео"}
                    </div>
                    <div className="text-[12.5px] text-text2 mt-0.5">Верхняя зона ({topPct}%)</div>
                  </div>
                )}
              </div>
              <div
                style={{ height: `${botPct}%` }}
                className="relative bg-bg0 flex items-center justify-center overflow-hidden"
              >
                {retVideoUrl ? (
                  <video key={retVideoUrl} src={retVideoUrl} muted loop autoPlay playsInline
                    className="w-full h-full object-contain" />
                ) : retPresetId && (
                  <div className="absolute inset-0">
                    <RetentionLiveCanvas
                      preset={retPresetId}
                      aspect="half"
                      seed={42}
                      showControls={false}
                      className="w-full h-full"
                    />
                  </div>
                )}
                <span className="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/60 text-[12.5px] text-text2 tabular-nums">
                  {Math.round(botPct)}%
                </span>
                <div className="absolute inset-x-2 bottom-2 px-2 py-1 rounded bg-black/65 text-[12.5px] text-text text-center truncate">
                  Залипалка: {retPreset?.name || retKey}
                </div>
              </div>
            </>
            );
          })() : blurWebcam && camCropStyle ? (
            <div className="flex-1 relative bg-bg0 overflow-hidden">
              {videoUrl ? (
                <>
                  <video
                    ref={camVideoRef}
                    src={videoUrl}
                    muted
                    playsInline
                    aria-hidden="true"
                    style={webcamBox(region, videoAspect, 1080 / 1920)}
                    className="blur-xl brightness-75 pointer-events-none"
                    onLoadedMetadata={event => {
                      if (videoRef?.current) event.currentTarget.currentTime = videoRef.current.currentTime;
                    }}
                  />
                  <div className="absolute inset-0 flex items-center justify-center">
                    <div className="relative w-full h-[62.5%] overflow-hidden">
                      <video
                        ref={videoRef}
                        src={videoUrl}
                        onTimeUpdate={onVideoTimeUpdate}
                        onPlay={() => camVideoRef.current?.play().catch(() => {})}
                        onPause={() => camVideoRef.current?.pause()}
                        onSeeked={event => {
                          if (camVideoRef.current) camVideoRef.current.currentTime = event.currentTarget.currentTime;
                        }}
                        onEnded={onVideoEnded}
                        style={camCropStyle}
                        className="pointer-events-none"
                      />
                    </div>
                  </div>
                </>
              ) : (
                <div className="absolute inset-0 bg-bg1">
                  <div className="absolute inset-0 bg-card/60 blur-2xl" />
                  <div className="absolute inset-x-0 top-[30%] h-[40%] rounded-md bg-raised border-y border-line-strong flex flex-col items-center justify-center px-3">
                    <span className="text-[13px] font-medium text-text">Вебка по центру</span>
                    <span className="text-[12.5px] text-text2 mt-0.5">Сверху и снизу мягкий блюр</span>
                  </div>
                </div>
              )}
            </div>
          ) : config.crop_mode === "blur" || blurWebcam || config.crop_mode === "full_retention" ? (
            <div className="flex-1 relative bg-bg1 flex items-center justify-center overflow-hidden">
              <div className="absolute inset-0 bg-card/60" />
              {videoUrl ? (
                <video
                  ref={videoRef}
                  src={videoUrl}
                  onTimeUpdate={onVideoTimeUpdate}
                  onEnded={onVideoEnded}
                  className="relative w-full h-full object-contain"
                />
              ) : (
                <div className="relative w-full aspect-video bg-raised border-y border-line-strong flex flex-col items-center justify-center px-3">
                  <span className="text-[13px] font-medium text-text">
                    {config.source_mode === "movies" ? "Фильм 16:9" : "Видео 16:9"}
                  </span>
                  <span className="text-[12.5px] text-text2 mt-0.5">Размытый фон сверху и снизу</span>
                </div>
              )}
            </div>
          ) : (
            <div className="flex-1 relative bg-bg1 flex items-center justify-center overflow-hidden">
              {videoUrl ? (
                <video
                  ref={videoRef}
                  src={videoUrl}
                  onTimeUpdate={onVideoTimeUpdate}
                  onEnded={onVideoEnded}
                  className="w-full h-full object-cover"
                />
              ) : (
                <div className="text-center px-4">
                  <div className="w-16 h-16 mx-auto rounded-full border border-dashed border-line-strong flex items-center justify-center mb-2">
                    <span className="text-[12.5px] text-text2">9:16</span>
                  </div>
                  <div className="text-[13px] font-medium text-text">
                    {config.crop_mode === "auto" ? "Слежение за лицом" : "Обрезка по центру"}
                  </div>
                  <div className="text-[12.5px] text-text2 mt-0.5">Полный вертикальный кадр</div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Готовый MP4 уже содержит субтитры, хук и оверлеи: не дублируем их CSS-слоями */}
        {!isReadyClipVideo && (
          <>
        {/* Разделитель */}
        {!config.camera_box && !config.screen_box && config.separator && splitHasWebcam && !blurWebcam && (
          <div
            className="absolute inset-x-0 -translate-y-1/2 h-[0.3125%] z-[5]"
            style={{ top: `${hasRetention || config.cam_top ? camPct : 100 - camPct}%`, backgroundColor: config.sep_color || "#FFFFFF" }}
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
            className={`absolute z-40 px-2.5 py-0.5 rounded bg-black/80 border border-line-strong text-[13px] font-semibold text-text whitespace-nowrap ${
 onChange ? (draggingBadge ? "cursor-grabbing ring-1 ring-white/50" : "cursor-grab hover:border-white/50") : ""
 }`}
          >
            {badgePrefix} {badgeNum}
          </div>
        )}

        {/* Заголовок-хук (перетаскиваемый мышкой) */}
        {config.hook_enabled && hookVisible && hookDisplayText && (
          <div
            onPointerDown={(e) => {
              if (!onChange) return;
              e.stopPropagation();
              e.currentTarget.setPointerCapture(e.pointerId);
              setDraggingHook(true);
            }}
            {...bind("hook")} title={onChange ? "Перетащите хук мышкой по превью" : undefined}
            style={{
              left: `${hookXPct}%`,
              top: `${hookYPct}%`,
              maxWidth: `${hookMaxWidthPct}%`,
              transform: "translate(-50%, -50%)",width:"max-content",
              fontSize: hookFont,
              fontFamily: config.hook_font_name || "Montserrat ExtraBold, sans-serif",
              color: config.hook_text_color || config.hook_color || "#FFFFFF",
              backgroundColor:
                hookBgStyle === "none"
                  ? "transparent"
                  : hookBgStyle === "light_box"
                  ? `rgba(255, 255, 255, ${hookBgOpacity})`
                  : hookBgStyle === "accent_box"
                  ? `rgba(250, 204, 21, ${hookBgOpacity})`
                  : `rgba(0, 0, 0, ${hookBgOpacity})`,
              textShadow:
                hookBgStyle === "none"
                  ? `0 1px ${Math.max(1, Number(config.hook_outline_width ?? 3))}px rgba(0,0,0,0.95)`
                  : undefined,
            }}
            className={`absolute z-40 px-2 py-1 rounded-md text-center font-extrabold leading-tight break-words ${
 onChange ? (draggingHook ? "cursor-grabbing ring-1 ring-white/60" : "cursor-grab hover:ring-1 hover:ring-white/40") : ""
 }`}
          >
            {handle("hook")}
            {config.hf_enabled && <span className="mr-1 text-accent">
              {config.hf_hook_style === "question" ? "?" : config.hf_hook_style === "quote" ? "“" : "▎"}
            </span>}
            {hookDisplayText}
          </div>
        )}

        {overlayImageUrl && overlayTimeVisible && (
          <img
            src={overlayImageUrl}
            onLoad={event => {
              const { naturalWidth, naturalHeight } = event.currentTarget;
              setOverlaySize({ src: overlayImageUrl, width: naturalWidth, height: naturalHeight });
            }}
            alt="Картинка поверх клипа"
            draggable={false}
            onPointerDown={(e) => {
              tools?.select("image");
              if (!onOverlayPositionChange) return;
              e.preventDefault();
              e.stopPropagation();
              e.currentTarget.setPointerCapture(e.pointerId);
              setDraggingOverlay(true);
            }}
            onPointerUp={() => setDraggingOverlay(false)}
            onPointerCancel={() => setDraggingOverlay(false)}
            style={{
              ...overlayStyle,
              maxHeight: "100%",
              transform: "translate(-50%, -50%)",
              zIndex: 15,
            }}
            className={`absolute max-h-full object-contain select-none ${
 onOverlayPositionChange
 ? draggingOverlay
 ? "cursor-grabbing"
 : "cursor-grab"
 : "pointer-events-none"
 }`}
          />
        )}

        {/* Реальный баннер (перетаскиваемый по вертикали) */}
        {bannerFileKey && (
          <div
            style={{
              left:(config.banner_x_pct??50)+"%",top:bannerTopPct+"%",
              width: `${bannerWidthPct}%`,
              aspectRatio:
                bannerAsset?.width && bannerAsset?.height
                  ? `${bannerAsset.width} / ${bannerAsset.height}`
                  : undefined,
            }}
            onPointerDown={(e) => {
              if (!onChange) return;
              e.stopPropagation();
              e.currentTarget.setPointerCapture(e.pointerId);
              setDraggingBanner(true);
            }}
            {...bind("banner")} title={onChange ? "Перетащите баннер по вертикали" : bannerFileKey}
            className={`group absolute left-1/2 -translate-x-1/2 -translate-y-1/2 z-10 ${
 onChange ? (draggingBanner ? "cursor-grabbing" : "cursor-grab") : ""
 }`}
          >
            {handle("banner")}
            {bannerLoadError ? (
              <div className="px-2 py-1.5 rounded-lg bg-bg0/90 border border-line-strong text-center">
                <div className="text-[12.5px] font-medium text-text truncate">{bannerFileKey}</div>
                <div className="text-[12.5px] text-text2">{bannerWidthPct}%</div>
              </div>
            ) : needsKeyPreview && bannerIsVideo && !keyCanvasFallback ? (
              bannerMediaUrl ? (
                <>
                  <video
                    ref={keyVideoRef}
                    src={bannerMediaUrl}
                    autoPlay
                    loop
                    muted
                    playsInline
                    onLoadedData={(e) => {
                      e.currentTarget.play().catch(() => {});
                    }}
                    onCanPlay={(e) => {
                      e.currentTarget.play().catch(() => {});
                    }}
                    style={{ position: "absolute", width: 1, height: 1, opacity: 0.001, pointerEvents: "none" }}
                  />
                  <canvas
                    ref={keyCanvasRef}
                    className="w-full h-auto block pointer-events-none"
                  />
                </>
              ) : (
                <div className="px-2 py-2 rounded border border-dashed border-line-strong bg-black/40 text-center text-[12.5px] text-text2">
                  Загружаем видео…
                </div>
              )
            ) : needsKeyPreview ? (
              bannerPreviewUrl ? (
                <img
                  src={bannerPreviewUrl}
                  alt={bannerFileKey}
                  draggable={false}
                  className={`w-full h-auto block pointer-events-none transition-opacity duration-150 ${
 bannerUpdating ? "opacity-70" : "opacity-100"
 }`}
                />
              ) : (
                <div className="px-2 py-2 rounded border border-dashed border-line-strong bg-black/40 text-center text-[12.5px] text-text2">
                  Вырезаем фон…
                </div>
              )
            ) : bannerMediaUrl ? (
              bannerIsVideo ? (
                <video
                  src={bannerMediaUrl}
                  autoPlay
                  loop
                  muted
                  playsInline
                  className="w-full h-auto block pointer-events-none"
                />
              ) : (
                <img
                  src={bannerMediaUrl}
                  alt={bannerFileKey}
                  draggable={false}
                  className="w-full h-auto block pointer-events-none"
                />
              )
            ) : (
              <div className="px-2 py-2 rounded border border-dashed border-line-strong bg-black/30 text-center text-[12.5px] text-text2">
                Загрузка…
              </div>
            )}

            <div
              className={`pointer-events-none absolute inset-0 rounded border border-dashed border-white/40 transition-opacity ${
 draggingBanner ? "opacity-100" : "opacity-0 group-hover:opacity-100"
 }`}
            />
            <div
              className={`pointer-events-none absolute -top-5 left-1/2 -translate-x-1/2 px-1.5 py-0.5 rounded bg-black/80 border border-line-strong text-[12.5px] text-cta-hover whitespace-nowrap transition-opacity ${
 draggingBanner ? "opacity-100" : "opacity-0 group-hover:opacity-100"
 }`}
            >
              {bannerFileKey} · {bannerWidthPct}%
            </div>
          </div>
        )}

        {tools&&titles.map((v,i)=>visible(v)&&<div key={i} {...bind("title"+i)} className="cut-title" style={{...place(v.x,v.y),fontSize:v.size/10.8+"cqw",fontFamily:v.font,color:v.color,background:v.background+Math.round(v.opacity*255).toString(16).padStart(2,"0")}}>{v.text}{handle("title"+i)}</div>)}
        {tools&&config.hf_enabled&&events.map((v,i)=>visible(v)&&<div key={i} {...bind("ai"+i)} className="cut-event"
          style={{...place(v.x??(v.position?.endsWith("right")?74:26),v.y??(v.position?.startsWith("mid")?45:21)),scale:v.scale||1,borderColor:v.accent||"#F5F5F7"}}>
          <strong>{v.value||v.emoji||v.author}</strong>{v.title} {v.text} {v.items?.join(" · ")} {v.left_text} {v.right_text}{handle("ai"+i)}</div>)}
        {tools&&(tools.guides||lines.length>0)&&<div className="cut-guides"/>}
        {lines[0]===50&&<div className="cut-guide-x"/>}{lines[1]===50&&<div className="cut-guide-y"/>}
        {/* Субтитры (перетаскиваются по вертикали) */}
        {config.sub_style !== "Выкл" && (
          <div
            onPointerDown={(e) => {
              if (!onChange) return;
              e.preventDefault();
              e.currentTarget.setPointerCapture(e.pointerId);
              setDraggingSubs(true);
            }}
            style={{
              left:((config.subtitle_x_pct??50)-45)+"%",width:"90%",top:subtitleYPct+"%",
              transform: !config.hf_enabled && config.subtitle_y_pct == null ? "translateY(-100%)" : "translateY(-50%)",
              fontFamily: config.sub_font || "sans-serif",
              fontSize: previewFont,
              textShadow: config.hf_enabled ? undefined : subOutlineShadow,
              WebkitTextStroke: config.hf_enabled && outlineEnabled
                ? ((config.sub_outline_width ?? 5) * 2 / 10.8) + "cqw " + outlineColor : undefined,
              paintOrder: "stroke fill",
            }}
            {...bind("subs")} title={onChange ? "Перетащите, чтобы изменить позицию субтитров" : undefined}
            className={`absolute inset-x-3 z-20 text-center font-extrabold leading-tight ${
 onChange ? (draggingSubs ? "cursor-grabbing" : "cursor-grab") : "pointer-events-none"
 }`}
          >
            {handle("subs")}{liveSubtitleWords != null ? (
              liveSubtitleWords.length === 0 ? (
                <span className="sr-only">Субтитров сейчас нет</span>
              ) : config.hf_enabled ? (
                <span className="inline-flex flex-wrap justify-center items-center gap-x-[3.7cqw] gap-y-[2.4cqw]">
                  {liveSubtitleWords.map((lw, i) => {
                    const active = lw.active && highlightEnabled;
                    return <span key={i} style={{
                      color: active ? accentHex : subTextHex,
                      background: config.hf_subtitle_style === "plate" ? "var(--surface-1)" : undefined,
                      borderRadius: ".25em",
                      padding: config.hf_subtitle_style === "plate" ? ".08em .18em" : undefined,
                      textShadow: config.hf_subtitle_style === "neon" ? "0 0 .16em currentColor" : undefined,
                      scale: active ? "1.045" : "1",
                      textDecoration: active && /[!?%\d]/.test(lw.word) ? "underline" : undefined,
                    }}>{karaokeTokens[i]}</span>;
                  })}
                </span>
              ) : config.sub_style === "Караоке" ? (
                <span>
                  {liveSubtitleWords.map((lw, wi) => (
                    <React.Fragment key={wi}>
                      {wi === karaoke.split && wi > 0 ? <br /> : wi > 0 ? " " : null}
                      <span style={{ color: lw.active && highlightEnabled ? accentHex : subTextHex }}>
                        {karaokeTokens[wi]}
                      </span>
                    </React.Fragment>
                  ))}
                </span>
              ) : (
                <span style={{ color: subTextHex }}>
                  {liveSubtitleWords
                    .map((lw) => (lw.censored ? "***" : lw.word))
                    .join(" ")}
                </span>
              )
            ) : hideSampleSubtitles ? null : config.sub_style === "Караоке" ? (
              <span className="inline-flex flex-wrap justify-center gap-1">
                <span style={{ color: subTextHex }}>{sampleWords[0]}</span>
                <span style={{ color: highlightEnabled ? accentHex : subTextHex }}>
                  {sampleWords[1]}
                </span>
                <span style={{ color: subTextHex }}>{sampleWords[2]}</span>
              </span>
            ) : (
              <span style={{ color: subTextHex }}>{samplePhrase}</span>
            )}
          </div>
        )}
          </>
        )}
      </div>

      <div className="mt-2.5 flex items-center gap-3 text-[13px] text-text2 tabular-nums">
        <span>9:16 (1080×1920)</span>
        <span>·</span>
        <span>{config.sub_style === "Выкл" ? "Без субтитров" : config.sub_style}</span>
      </div>
    </div>
  );
};

