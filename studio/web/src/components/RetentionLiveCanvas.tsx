import React, { useEffect, useMemo, useRef, useState } from "react";
import { Pause, Play, RotateCcw } from "lucide-react";
import {
  DEFAULT_LIVE_PARAMS,
  RetentionLiveSimulator,
  resolveLiveTarget,
  type LiveAspect,
} from "../utils/retentionLiveCanvas";

export interface RetentionLiveCanvasProps {
  /** id сцены (ring_escape, growing_bounce, ...) или legacy-пресета */
  scene?: string;
  /** legacy id встроенного пресета из retention_presets (8 старых id) */
  preset?: string;
  palette?: string;
  aspect?: LiveAspect;
  seed?: number;
  speed_mult?: number;
  gravity?: number;
  object_scale?: number;
  density?: number;
  trail_length?: number;
  glow_intensity?: number;
  className?: string;
  /** Показывать кнопки паузы/перезапуска симуляции (по умолчанию да). */
  showControls?: boolean;
}

function safeNumber(value: number | undefined, fallback: number): number {
  const num = Number(value);
  return Number.isFinite(num) ? num : fallback;
}

export const RetentionLiveCanvas: React.FC<RetentionLiveCanvasProps> = ({
  scene,
  preset,
  palette,
  aspect = "half",
  seed = 42,
  speed_mult = DEFAULT_LIVE_PARAMS.speed_mult,
  gravity = DEFAULT_LIVE_PARAMS.gravity,
  object_scale = DEFAULT_LIVE_PARAMS.object_scale,
  density = DEFAULT_LIVE_PARAMS.density,
  trail_length = DEFAULT_LIVE_PARAMS.trail_length,
  glow_intensity = DEFAULT_LIVE_PARAMS.glow_intensity,
  className = "",
  showControls = true,
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const simRef = useRef<RetentionLiveSimulator | null>(null);
  const rafRef = useRef<number>(0);
  const pausedRef = useRef<boolean>(false);
  const [paused, setPaused] = useState(false);
  const [restartTick, setRestartTick] = useState(0);

  const target = useMemo(
    () => resolveLiveTarget({ scene, preset, palette }),
    [scene, preset, palette],
  );
  const aspectMode: LiveAspect = aspect === "full" ? "full" : "half";
  const safeSeed = Number.isFinite(Number(seed)) ? Math.trunc(Number(seed)) : 42;
  const safeObjectScale = safeNumber(object_scale, DEFAULT_LIVE_PARAMS.object_scale);
  const safeDensity = safeNumber(density, DEFAULT_LIVE_PARAMS.density);
  const safeSpeedMult = safeNumber(speed_mult, DEFAULT_LIVE_PARAMS.speed_mult);
  const safeGravity = safeNumber(gravity, DEFAULT_LIVE_PARAMS.gravity);
  const safeTrailLength = safeNumber(trail_length, DEFAULT_LIVE_PARAMS.trail_length);
  const safeGlow = safeNumber(glow_intensity, DEFAULT_LIVE_PARAMS.glow_intensity);

  const latestRef = useRef({
    scene: target.scene,
    palette: target.palette,
    aspect: aspectMode,
    seed: safeSeed,
    speed_mult: safeSpeedMult,
    gravity: safeGravity,
    object_scale: safeObjectScale,
    density: safeDensity,
    trail_length: safeTrailLength,
    glow_intensity: safeGlow,
  });
  latestRef.current = {
    scene: target.scene,
    palette: target.palette,
    aspect: aspectMode,
    seed: safeSeed,
    speed_mult: safeSpeedMult,
    gravity: safeGravity,
    object_scale: safeObjectScale,
    density: safeDensity,
    trail_length: safeTrailLength,
    glow_intensity: safeGlow,
  };

  useEffect(() => {
    pausedRef.current = paused;
  }, [paused]);

  // Живые параметры обновляются без перезапуска симуляции.
  useEffect(() => {
    simRef.current?.setLiveParams({
      speed_mult: safeSpeedMult,
      gravity: safeGravity,
      trail_length: safeTrailLength,
      glow_intensity: safeGlow,
    });
  }, [safeSpeedMult, safeGravity, safeTrailLength, safeGlow]);

  const structKey = [
    target.scene,
    target.palette,
    aspectMode,
    safeSeed,
    safeObjectScale,
    safeDensity,
    restartTick,
  ].join("|");

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    const sim = new RetentionLiveSimulator({ ...latestRef.current });
    simRef.current = sim;
    const layout = { cssW: 1, cssH: 1 };
    let disposed = false;

    const drawFrame = () => {
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      // Вписываем сцену целиком (object-fit: contain), чтобы превью не кропалось и не искажалось.
      const scale = Math.min(canvas.width / sim.width, canvas.height / sim.height);
      const dx = (canvas.width - sim.width * scale) / 2;
      const dy = (canvas.height - sim.height * scale) / 2;
      ctx.fillStyle = sim.palette.bg;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.setTransform(scale, 0, 0, scale, dx, dy);
      sim.draw(ctx);
      ctx.setTransform(1, 0, 0, 1, 0, 0);
    };

    const resize = () => {
      if (disposed) return;
      const rect = wrap.getBoundingClientRect();
      const cssW = Math.max(1, Math.round(rect.width || wrap.clientWidth || 320));
      const cssH = Math.max(1, Math.round(rect.height || wrap.clientHeight || 240));
      const dpr =
        typeof window !== "undefined"
          ? Math.min(3, Math.max(1, Number(window.devicePixelRatio) || 1))
          : 1;
      const bw = Math.max(1, Math.round(cssW * dpr));
      const bh = Math.max(1, Math.round(cssH * dpr));
      if (canvas.width !== bw || canvas.height !== bh) {
        canvas.width = bw;
        canvas.height = bh;
      }
      layout.cssW = cssW;
      layout.cssH = cssH;
      drawFrame();
    };

    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => resize());
      observer.observe(wrap);
    }
    if (typeof window !== "undefined") {
      window.addEventListener("resize", resize);
    }
    resize();

    let last = typeof performance !== "undefined" ? performance.now() : 0;
    const tick = (now: number) => {
      if (disposed) return;
      rafRef.current = window.requestAnimationFrame(tick);
      if (pausedRef.current) {
        last = now;
        return;
      }
      const dt = Math.min(0.05, Math.max(0.001, (now - last) / 1000));
      last = now;
      sim.step(dt);
      drawFrame();
    };
    rafRef.current = window.requestAnimationFrame(tick);
    // Первый кадр рисуем сразу, чтобы статичное состояние не было пустым.
    drawFrame();

    return () => {
      disposed = true;
      window.cancelAnimationFrame(rafRef.current);
      if (observer) observer.disconnect();
      if (typeof window !== "undefined") {
        window.removeEventListener("resize", resize);
      }
      simRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [structKey]);

  return (
    <div
      ref={wrapRef}
      className={`relative w-full h-full overflow-hidden bg-[#04060C] ${className}`}
      data-retention-live={target.scene}
    >
      <canvas
        ref={canvasRef}
        className="block w-full h-full"
        aria-label={`Живое превью залипалки: ${target.scene}`}
      />
      {showControls && (
        <div className="absolute bottom-2 right-2 z-10 flex items-center gap-1 rounded-lg border border-white/10 bg-black/60 p-1 backdrop-blur-sm">
          <button
            type="button"
            data-testid="retention-live-pause"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setPaused((value) => !value);
            }}
            title={paused ? "Продолжить" : "Пауза"}
            aria-label={paused ? "Продолжить симуляцию" : "Пауза симуляции"}
            className="p-1.5 rounded-md text-slate-200 hover:text-white hover:bg-white/10 transition-colors"
          >
            {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
          </button>
          <button
            type="button"
            data-testid="retention-live-restart"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setPaused(false);
              pausedRef.current = false;
              setRestartTick((value) => value + 1);
            }}
            title="Заново"
            aria-label="Запустить симуляцию заново"
            className="p-1.5 rounded-md text-slate-200 hover:text-white hover:bg-white/10 transition-colors"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};

export default RetentionLiveCanvas;
