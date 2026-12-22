/**
 * Лёгкий 60 FPS HTML5 Canvas-симулятор для живого превью залипалок.
 * Повторяет геометрию, палитры и физику пяти сцен Retention Generator 2.0
 * (core/retention_generator.py) и поддерживает все параметры тонкой настройки.
 */

export const LIVE_SUBSTEPS = 4;

export const LIVE_SCENE_IDS = [
  "ring_escape",
  "growing_bounce",
  "territory_clash",
  "pendulum_wave",
  "marble_cascade",
] as const;
export type LiveSceneId = (typeof LIVE_SCENE_IDS)[number];

export const LIVE_PALETTE_IDS = [
  "cyberpunk",
  "synthwave",
  "acid",
  "ice",
  "gold",
  "pastel",
] as const;
export type LivePaletteId = (typeof LIVE_PALETTE_IDS)[number];

export interface RetentionLivePalette {
  id: LivePaletteId;
  name: string;
  colors: [string, string, string];
  bg: string;
  bgAccent: string;
}

export const LIVE_PALETTES: Record<LivePaletteId, RetentionLivePalette> = {
  cyberpunk: {
    id: "cyberpunk",
    name: "Киберпанк",
    colors: ["#00F0FF", "#FF2BD6", "#7B61FF"],
    bg: "#040813",
    bgAccent: "#0A1A33",
  },
  synthwave: {
    id: "synthwave",
    name: "Синтвейв",
    colors: ["#FF8A3D", "#B34DFF", "#FF4FA3"],
    bg: "#10061A",
    bgAccent: "#2A0F3A",
  },
  acid: {
    id: "acid",
    name: "Кислота",
    colors: ["#A8FF3E", "#2BFF9A", "#E2FF5A"],
    bg: "#04120C",
    bgAccent: "#0B2A18",
  },
  ice: {
    id: "ice",
    name: "Лёд",
    colors: ["#65D8FF", "#FFFFFF", "#4F8CFF"],
    bg: "#050A16",
    bgAccent: "#10213D",
  },
  gold: {
    id: "gold",
    name: "Золото",
    colors: ["#FFD166", "#FF9F1C", "#FFF1C1"],
    bg: "#120B04",
    bgAccent: "#2B1A08",
  },
  pastel: {
    id: "pastel",
    name: "Пастель",
    colors: ["#FF9FD8", "#B9A7FF", "#8CF5D2"],
    bg: "#0B0914",
    bgAccent: "#1C1730",
  },
};

export interface LegacyPresetTarget {
  scene: LiveSceneId;
  palette: LivePaletteId;
}

/** Старые id встроенных пресетов -> сцена и палитра (совпадает с Python LEGACY_PRESET_MAP). */
export const LEGACY_PRESET_MAP: Record<string, LegacyPresetTarget> = {
  ring_escape: { scene: "ring_escape", palette: "cyberpunk" },
  duplicator_traps: { scene: "territory_clash", palette: "synthwave" },
  spike_shaft: { scene: "marble_cascade", palette: "acid" },
  spiral_pipe: { scene: "pendulum_wave", palette: "gold" },
  breaker_cluster: { scene: "marble_cascade", palette: "ice" },
  laser_battle: { scene: "territory_clash", palette: "pastel" },
  core_rings: { scene: "ring_escape", palette: "gold" },
  neon_rings: { scene: "pendulum_wave", palette: "ice" },
};

export type LiveAspect = "half" | "full";

export interface RetentionLiveParams {
  scene: LiveSceneId;
  palette: LivePaletteId;
  aspect: LiveAspect;
  seed: number;
  speed_mult: number;
  gravity: number;
  object_scale: number;
  density: number;
  trail_length: number;
  glow_intensity: number;
}

export const DEFAULT_LIVE_PARAMS: RetentionLiveParams = {
  scene: "ring_escape",
  palette: "cyberpunk",
  aspect: "half",
  seed: 42,
  speed_mult: 1.0,
  gravity: 1.0,
  object_scale: 1.0,
  density: 1.0,
  trail_length: 0.65,
  glow_intensity: 1.0,
};

export interface LiveTargetInput {
  scene?: string | null;
  preset?: string | null;
  palette?: string | null;
}

function isLiveSceneId(value: string): value is LiveSceneId {
  return (LIVE_SCENE_IDS as readonly string[]).includes(value);
}

function isLivePaletteId(value: string): value is LivePaletteId {
  return (LIVE_PALETTE_IDS as readonly string[]).includes(value);
}

/** Определяет сцену и палитру по scene/preset/palette (поддерживает 8 legacy-пресетов). */
export function resolveLiveTarget(input: LiveTargetInput): { scene: LiveSceneId; palette: LivePaletteId } {
  const presetKey = String(input.preset || "").trim();
  const sceneKey = String(input.scene || "").trim();
  const paletteKey = String(input.palette || "").trim();
  const fallbackPalette: LivePaletteId = isLivePaletteId(paletteKey) ? paletteKey : "cyberpunk";
  if (presetKey && LEGACY_PRESET_MAP[presetKey]) {
    const mapped = LEGACY_PRESET_MAP[presetKey];
    return { scene: mapped.scene, palette: mapped.palette };
  }
  if (sceneKey && isLiveSceneId(sceneKey)) {
    return { scene: sceneKey, palette: fallbackPalette };
  }
  if (sceneKey && LEGACY_PRESET_MAP[sceneKey]) {
    const mapped = LEGACY_PRESET_MAP[sceneKey];
    return { scene: mapped.scene, palette: isLivePaletteId(paletteKey) ? paletteKey : mapped.palette };
  }
  if (presetKey && LEGACY_PRESET_MAP[presetKey]) {
    const mapped = LEGACY_PRESET_MAP[presetKey];
    return { scene: mapped.scene, palette: mapped.palette };
  }
  return { scene: "ring_escape", palette: fallbackPalette };
}

function clampNum(value: unknown, fallback: number, lo: number, hi: number): number {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(lo, Math.min(hi, num));
}

export type NormalizeLiveInput = Omit<Partial<RetentionLiveParams>, "scene" | "palette"> & LiveTargetInput;

export function normalizeLiveParams(input: NormalizeLiveInput): RetentionLiveParams {
  const target = resolveLiveTarget(input);
  return {
    scene: target.scene,
    palette: target.palette,
    aspect: input.aspect === "full" ? "full" : "half",
    seed: Number.isFinite(Number(input.seed)) ? Math.trunc(Number(input.seed)) : 42,
    speed_mult: clampNum(input.speed_mult, 1.0, 0.5, 2.0),
    gravity: clampNum(input.gravity, 1.0, 0.3, 2.0),
    object_scale: clampNum(input.object_scale, 1.0, 0.6, 1.6),
    density: clampNum(input.density, 1.0, 0.5, 1.8),
    trail_length: clampNum(input.trail_length, 0.65, 0.0, 1.0),
    glow_intensity: clampNum(input.glow_intensity, 1.0, 0.0, 1.5),
  };
}

// --------------------------------------------------------------------------- helpers
function hexToRgb(hex: string): [number, number, number] {
  const raw = String(hex || "").trim().replace("#", "");
  const full = raw.length === 3 ? raw.split("").map((c) => c + c).join("") : raw;
  if (full.length !== 6) return [255, 255, 255];
  const r = parseInt(full.slice(0, 2), 16);
  const g = parseInt(full.slice(2, 4), 16);
  const b = parseInt(full.slice(4, 6), 16);
  if ([r, g, b].some((v) => Number.isNaN(v))) return [255, 255, 255];
  return [r, g, b];
}

function rgba(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${Math.max(0, Math.min(1, alpha))})`;
}

function mixHex(a: string, b: string, t: number): string {
  const k = Math.max(0, Math.min(1, t));
  const [ar, ag, ab] = hexToRgb(a);
  const [br, bg, bb] = hexToRgb(b);
  const r = Math.round(ar * (1 - k) + br * k);
  const g = Math.round(ag * (1 - k) + bg * k);
  const bl = Math.round(ab * (1 - k) + bb * k);
  return `#${[r, g, bl].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

function scaleAlphaHex(hex: string, scale: number, alpha = 1): string {
  const [r, g, b] = hexToRgb(hex);
  const k = Math.max(0, Math.min(1.5, scale));
  const clamped = (v: number) => Math.max(0, Math.min(255, Math.round(v * k)));
  void alpha;
  return `#${[clamped(r), clamped(g), clamped(b)].map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

function wrapAngle(angle: number): number {
  return ((((angle + Math.PI) % (Math.PI * 2)) + Math.PI * 2) % (Math.PI * 2)) - Math.PI;
}

class LiveRng {
  private state: number;

  constructor(seed: number) {
    this.state = (Math.trunc(seed) >>> 0) || 1;
  }

  next(): number {
    let x = this.state;
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    this.state = x >>> 0;
    return (this.state >>> 5783321) / 4294967296;
  }

  range(a: number, b: number): number {
    return a + (b - a) * this.next();
  }

  int(maxExclusive: number): number {
    return Math.floor(this.next() * Math.max(1, maxExclusive));
  }
}

interface Pt {
  x: number;
  y: number;
}

interface Spark {
  x: number;
  y: number;
  px: number;
  py: number;
  vx: number;
  vy: number;
  life: number;
  maxLife: number;
  color: string;
  size: number;
}

interface LiveScene {
  readonly sceneId: LiveSceneId;
  simT: number;
  t: number;
  setLiveParams: (partial: Partial<RetentionLiveParams>) => void;
  update: (sdt: number, rdt: number) => void;
  afterFrame: () => void;
  draw: (ctx: CanvasRenderingContext2D) => void;
}

abstract class LiveSceneBase implements LiveScene {
  abstract readonly sceneId: LiveSceneId;
  readonly w: number;
  readonly h: number;
  readonly unit: number;
  readonly s: number;
  readonly palette: RetentionLivePalette;
  readonly colors: [string, string, string];
  readonly rng: LiveRng;
  params: RetentionLiveParams;
  simT = 0;
  t = 0;
  sparks: Spark[] = [];

  protected constructor(params: RetentionLiveParams) {
    this.params = { ...params };
    this.w = 1080;
    this.h = params.aspect === "full" ? 1920 : 960;
    this.unit = Math.min(this.w, this.h);
    this.s = this.unit / 1000;
    this.palette = LIVE_PALETTES[params.palette] || LIVE_PALETTES.cyberpunk;
    this.colors = this.palette.colors;
    this.rng = new LiveRng(params.seed);
  }

  get speedMult(): number {
    return clampNum(this.params.speed_mult, 1.0, 0.5, 2.0);
  }

  get gravityScale(): number {
    return clampNum(this.params.gravity, 1.0, 0.3, 2.0);
  }

  get objectScale(): number {
    return clampNum(this.params.object_scale, 1.0, 0.6, 1.6);
  }

  get density(): number {
    return clampNum(this.params.density, 1.0, 0.5, 1.8);
  }

  get trailLength(): number {
    return clampNum(this.params.trail_length, 0.65, 0.0, 1.0);
  }

  get glow(): number {
    return clampNum(this.params.glow_intensity, 1.0, 0.0, 1.5);
  }

  setLiveParams(partial: Partial<RetentionLiveParams>): void {
    this.params = { ...this.params, ...partial };
  }

  color(idx: number): string {
    const i = ((Math.trunc(idx) % this.colors.length) + this.colors.length) % this.colors.length;
    return this.colors[i];
  }

  trailCap(base: number): number {
    if (this.trailLength <= 0.001) return 0;
    return Math.max(2, Math.round(base * this.trailLength));
  }

  pushTrail(trail: Pt[], x: number, y: number, base: number): void {
    const cap = this.trailCap(base);
    if (cap <= 0) {
      trail.length = 0;
      return;
    }
    trail.push({ x, y });
    while (trail.length > cap) trail.shift();
  }

  spawnSparks(x: number, y: number, color: string, count: number, speed: number, strength = 1): void {
    const factor = 0.55 + 0.45 * this.density;
    let n = Math.max(1, Math.round(count * factor));
    if (this.sparks.length + n > 280) n = Math.max(0, 280 - this.sparks.length);
    for (let i = 0; i < n; i += 1) {
      const ang = this.rng.range(0, Math.PI * 2);
      const spd = this.rng.range(0.35, 1.0) * speed * this.s;
      const life = this.rng.range(0.28, 0.62);
      this.sparks.push({
        x,
        y,
        px: x,
        py: y,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd,
        life,
        maxLife: life,
        color,
        size: Math.max(1, (1.4 + 1.6 * strength) * this.s),
      });
    }
  }

  advanceSparks(sdt: number): void {
    if (!this.sparks.length) return;
    const gravity = 110 * this.s * this.gravityScale;
    const drag = Math.max(0, 1 - 1.15 * sdt);
    const alive: Spark[] = [];
    for (const sp of this.sparks) {
      sp.px = sp.x;
      sp.py = sp.y;
      sp.vx *= drag;
      sp.vy = sp.vy * drag + gravity * sdt;
      sp.x = Math.max(0, Math.min(this.w, sp.x + sp.vx * sdt));
      sp.y = Math.max(0, Math.min(this.h, sp.y + sp.vy * sdt));
      sp.life -= sdt;
      if (sp.life > 0) alive.push(sp);
    }
    this.sparks = alive;
  }

  abstract update(sdt: number, rdt: number): void;

  afterFrame(): void {
    // Шлейфы обновляются сценами по кадру.
  }

  abstract draw(ctx: CanvasRenderingContext2D): void;

  // ------------------------------------------------------------------ drawing helpers
  protected setGlow(ctx: CanvasRenderingContext2D, color: string, blur: number): void {
    ctx.shadowColor = color;
    ctx.shadowBlur = Math.max(0, blur * this.glow);
  }

  protected clearGlow(ctx: CanvasRenderingContext2D): void {
    ctx.shadowColor = "transparent";
    ctx.shadowBlur = 0;
  }

  protected neonStroke(
    ctx: CanvasRenderingContext2D,
    color: string,
    lineWidth: number,
    blur: number,
    drawPath: () => void,
  ): void {
    ctx.save();
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    drawPath();
    ctx.lineWidth = Math.max(1, lineWidth * 2.1);
    ctx.strokeStyle = rgba(color, 0.28);
    this.setGlow(ctx, color, blur * 2.2);
    ctx.stroke();
    ctx.beginPath();
    drawPath();
    ctx.lineWidth = Math.max(1, lineWidth);
    ctx.strokeStyle = color;
    this.setGlow(ctx, color, blur);
    ctx.stroke();
    ctx.restore();
  }

  protected neonLine(
    ctx: CanvasRenderingContext2D,
    x0: number,
    y0: number,
    x1: number,
    y1: number,
    color: string,
    width: number,
    blur: number,
    alpha = 1,
  ): void {
    ctx.save();
    ctx.globalAlpha = Math.max(0, Math.min(1, alpha));
    this.neonStroke(ctx, color, width, blur, () => {
      ctx.moveTo(x0, y0);
      ctx.lineTo(x1, y1);
    });
    ctx.restore();
  }

  protected neonCircle(
    ctx: CanvasRenderingContext2D,
    cx: number,
    cy: number,
    radius: number,
    color: string,
    width: number,
    blur: number,
  ): void {
    if (radius <= 0) return;
    this.neonStroke(ctx, color, width, blur, () => {
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    });
  }

  protected neonArc(
    ctx: CanvasRenderingContext2D,
    cx: number,
    cy: number,
    radius: number,
    start: number,
    end: number,
    color: string,
    width: number,
    blur: number,
  ): void {
    if (radius <= 1) return;
    this.neonStroke(ctx, color, width, blur, () => {
      ctx.arc(cx, cy, radius, start, end);
    });
  }

  protected drawTrail(ctx: CanvasRenderingContext2D, trail: Pt[], color: string, thickness: number): void {
    if (trail.length < 2) return;
    const n = trail.length;
    ctx.save();
    ctx.lineCap = "round";
    ctx.shadowColor = color;
    ctx.shadowBlur = Math.max(0, 3.5 * this.s * this.glow);
    for (let i = 1; i < n; i += 1) {
      const k = i / (n - 1);
      const p0 = trail[i - 1];
      const p1 = trail[i];
      const seg = mixHex(scaleAlphaHex(color, 0.12 + 0.72 * k), "#FFFFFF", 0.18 * k * k);
      ctx.beginPath();
      ctx.moveTo(p0.x, p0.y);
      ctx.lineTo(p1.x, p1.y);
      ctx.lineWidth = Math.max(1, thickness * (0.25 + 0.9 * k));
      ctx.strokeStyle = rgba(seg, 0.22 + 0.72 * k);
      ctx.stroke();
      if (k > 0.55) {
        ctx.beginPath();
        ctx.moveTo((p0.x + p1.x) * 0.5, (p0.y + p1.y) * 0.5);
        ctx.lineTo(p1.x, p1.y);
        ctx.lineWidth = Math.max(1, thickness * (0.25 + 0.9 * k) * 0.45);
        ctx.strokeStyle = rgba(mixHex(color, "#FFFFFF", 0.35), 0.75);
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  protected drawSparks(ctx: CanvasRenderingContext2D): void {
    if (!this.sparks.length) return;
    ctx.save();
    ctx.lineCap = "round";
    for (const sp of this.sparks) {
      const k = Math.max(0, Math.min(1, sp.life / Math.max(1e-4, sp.maxLife)));
      const col = scaleAlphaHex(sp.color, 0.35 + 0.65 * k);
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      if (sp.px !== sp.x || sp.py !== sp.y) {
        ctx.beginPath();
        ctx.moveTo(sp.px, sp.py);
        ctx.lineTo(sp.x, sp.y);
        ctx.lineWidth = Math.max(1, sp.size * (0.5 + k));
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(sp.x, sp.y, Math.max(0.6, sp.size * k), 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  protected drawBall(
    ctx: CanvasRenderingContext2D,
    x: number,
    y: number,
    radius: number,
    color: string,
    alpha = 1,
  ): void {
    const r = Math.max(1.5, radius);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.shadowColor = color;
    ctx.shadowBlur = Math.max(0, r * 1.9 * this.glow);
    ctx.beginPath();
    ctx.arc(x, y, r * 2.0, 0, Math.PI * 2);
    ctx.fillStyle = rgba(color, 0.18);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.beginPath();
    ctx.arc(x, y, r * 0.46, 0, Math.PI * 2);
    ctx.fillStyle = mixHex(color, "#FFFFFF", 0.66);
    ctx.fill();
    ctx.restore();
  }

  protected rotateVelocityObject(obj: { vx: number; vy: number }, angle: number): void {
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    const vx = obj.vx;
    const vy = obj.vy;
    obj.vx = vx * c - vy * s;
    obj.vy = vx * s + vy * c;
  }
}

// --------------------------------------------------------------------------- 1. ring_escape
interface LiveRing {
  r: number;
  start: number;
  target: number;
  angle: number;
  omega: number;
  gap: number;
  colorIdx: number;
  flash: number;
  side: number;
}

interface LiveShockwave {
  x: number;
  y: number;
  r: number;
  speed: number;
  life: number;
  maxLife: number;
  color: string;
}

class RingEscapeLive extends LiveSceneBase {
  readonly sceneId: LiveSceneId = "ring_escape";
  private cx: number;
  private cy: number;
  private outerR: number;
  private ballR: number;
  private ringThick: number;
  private expandSpeed: number;
  private maxRingR: number;
  private bx: number;
  private by: number;
  private vx: number;
  private vy: number;
  private rings: LiveRing[] = [];
  private shockwaves: LiveShockwave[] = [];
  private trail: Pt[] = [];
  private targetRings: number;

  constructor(params: RetentionLiveParams) {
    super(params);
    this.cx = this.w / 2;
    this.cy = this.h / 2;
    this.outerR = this.unit * 0.455;
    this.ballR = Math.max(2, 15 * this.s * this.objectScale);
    this.ringThick = Math.max(2.5, 6.5 * this.s * (0.75 + 0.25 * this.objectScale));
    this.expandSpeed = 210 * this.s;
    this.maxRingR = Math.max(
      this.ballR * 5,
      this.outerR - this.ballR - this.ringThick - 12 * this.s,
    );
    this.bx = this.cx;
    this.by = this.cy - this.unit * 0.035;
    const ang = this.rng.range(0, Math.PI * 2);
    const spd = 300 * this.s;
    this.vx = Math.cos(ang) * spd;
    this.vy = Math.sin(ang) * spd;
    this.targetRings = Math.max(2, Math.min(6, Math.round(3 * this.density)));
    const initialCount = Math.min(5, this.targetRings + 1);
    const motionAngle = Math.atan2(this.vy, this.vx);
    for (let i = 0; i < initialCount; i += 1) {
      const frac = 0.12 + (0.26 * i) / Math.max(1, initialCount - 1);
      const target = this.unit * frac;
      const start = Math.min(target, Math.max(this.ballR * 2.5, target * 0.72));
      if (i === 0) {
        const omega = this.rng.range(0.05, 0.12) * (this.rng.next() < 0.5 ? 1 : -1);
        this.spawnRing({ target, start, gapCenter: motionAngle, gap: 1.05, omega });
      } else {
        this.spawnRing({ target, start });
      }
    }
  }

  private spawnRing(opts: {
    target?: number;
    start?: number;
    gapCenter?: number;
    gap?: number;
    omega?: number;
  }): void {
    let target = opts.target ?? this.unit * this.rng.range(0.24, 0.38);
    target = Math.max(this.ballR * 2, Math.min(target, this.maxRingR));
    let start = opts.start ?? target * 0.72;
    start = Math.max(this.ballR * 1.6, Math.min(start, target));
    const omega =
      opts.omega ?? this.rng.range(0.35, 0.95) * (this.rng.next() < 0.5 ? 1 : -1);
    const gap = opts.gap ?? this.rng.range(0.55, 0.92);
    const gapCenter = opts.gapCenter ?? this.rng.range(-Math.PI, Math.PI);
    this.rings.push({
      r: start,
      start,
      target,
      angle: wrapAngle(gapCenter),
      omega,
      gap,
      colorIdx: this.rng.int(3),
      flash: 0,
      side: 0,
    });
  }

  update(sdt: number, rdt: number): void {
    this.vy += 85 * this.s * this.gravityScale * sdt;
    this.bx += this.vx * sdt;
    this.by += this.vy * sdt;

    for (const rg of this.rings) {
      rg.angle = wrapAngle(rg.angle + rg.omega * sdt);
      if (rg.r < rg.target) rg.r = Math.min(rg.target, rg.r + this.expandSpeed * sdt);
      rg.flash = Math.max(0, rg.flash - 2.8 * rdt);
    }
    this.shockwaves = this.shockwaves.filter((sw) => {
      sw.r += sw.speed * sdt;
      sw.life -= rdt;
      return sw.life > 0;
    });

    const broken: { idx: number; radius: number; colorIdx: number }[] = [];
    for (let idx = 0; idx < this.rings.length; idx += 1) {
      const rg = this.rings[idx];
      const R = rg.r;
      if (R <= 1) continue;
      let dx = this.bx - this.cx;
      let dy = this.by - this.cy;
      let dist = Math.hypot(dx, dy);
      if (dist < 1e-6) {
        dx = 0;
        dy = 1;
        dist = 1e-6;
      }
      const nx = dx / dist;
      const ny = dy / dist;
      const sideNow = dist > R ? 1 : -1;
      const band = this.ballR + this.ringThick * 0.5;
      const near = Math.abs(dist - R) <= band + 0.5;
      const theta = Math.atan2(dy, dx);
      const rel = wrapAngle(theta - rg.angle);
      const inGap = Math.abs(rel) <= rg.gap * 0.5;
      if (!near) {
        rg.side = sideNow;
        continue;
      }
      if (inGap) {
        if (rg.side === -1 && sideNow === 1) {
          broken.push({ idx, radius: R, colorIdx: rg.colorIdx });
        }
        rg.side = sideNow;
        continue;
      }
      const innerContact = Math.max(1, R - this.ballR);
      if (sideNow < 0) {
        if (dist > innerContact - 0.5) {
          this.bx = this.cx + nx * innerContact;
          this.by = this.cy + ny * innerContact;
          const vn = this.vx * nx + this.vy * ny;
          if (vn > 0) {
            this.vx -= 2 * vn * nx;
            this.vy -= 2 * vn * ny;
            const spin = Math.max(-0.12, Math.min(0.12, 0.1 * rg.omega));
            const tmp = { vx: this.vx, vy: this.vy };
            this.rotateVelocityObject(tmp, spin);
            this.vx = tmp.vx;
            this.vy = tmp.vy;
            this.spawnSparks(this.bx, this.by, this.color(rg.colorIdx), 5, 150, 0.7);
          }
          rg.flash = Math.min(1, rg.flash + 0.65);
        }
        rg.side = -1;
      } else if (dist < R + this.ballR + 0.5) {
        const outerContact = R + this.ballR;
        this.bx = this.cx + nx * outerContact;
        this.by = this.cy + ny * outerContact;
        const vn = this.vx * nx + this.vy * ny;
        if (vn < 0) {
          this.vx -= 2 * vn * nx;
          this.vy -= 2 * vn * ny;
          const spin = Math.max(-0.12, Math.min(0.12, 0.1 * rg.omega));
          const tmp = { vx: this.vx, vy: this.vy };
          this.rotateVelocityObject(tmp, spin);
          this.vx = tmp.vx;
          this.vy = tmp.vy;
          this.spawnSparks(this.bx, this.by, this.color(rg.colorIdx), 5, 150, 0.7);
        }
        rg.flash = Math.min(1, rg.flash + 0.65);
        rg.side = 1;
      }
    }

    broken.sort((a, b) => b.idx - a.idx);
    for (const item of broken) {
      this.rings.splice(item.idx, 1);
    }
    for (const item of broken) {
      const col = this.color(item.colorIdx);
      const circumference = Math.max(6, Math.round(24 * (0.8 + 0.2 * this.density)));
      for (let k = 0; k < circumference; k += 1) {
        const a = (Math.PI * 2 * k) / circumference;
        this.spawnSparks(
          this.cx + Math.cos(a) * item.radius,
          this.cy + Math.sin(a) * item.radius,
          col,
          1,
          250,
          1,
        );
      }
      this.shockwaves.push({
        x: this.cx,
        y: this.cy,
        r: item.radius,
        speed: 320 * this.s,
        life: 0.55,
        maxLife: 0.55,
        color: col,
      });
      let startR = Math.min(
        this.maxRingR,
        Math.max(item.radius + this.ballR * 2.2 + 10 * this.s, this.unit * 0.14),
      );
      let targetR = Math.min(this.maxRingR, startR + 70 * this.s);
      if (targetR <= startR + 4 * this.s) {
        startR = Math.max(this.ballR * 2, this.maxRingR - 70 * this.s);
        targetR = Math.min(this.maxRingR, startR + 70 * this.s);
      }
      this.spawnRing({ target: targetR, start: Math.min(startR, targetR) });
    }

    let dx = this.bx - this.cx;
    let dy = this.by - this.cy;
    let dist = Math.hypot(dx, dy);
    const limit = Math.max(2, this.outerR - this.ballR);
    if (dist > limit) {
      let nx = 0;
      let ny = -1;
      if (dist >= 1e-6) {
        nx = dx / dist;
        ny = dy / dist;
      } else {
        dx = 0;
        dy = 1;
        dist = 1e-6;
      }
      this.bx = this.cx + nx * limit;
      this.by = this.cy + ny * limit;
      const vn = this.vx * nx + this.vy * ny;
      if (vn > 0) {
        this.vx -= 2 * vn * nx;
        this.vy -= 2 * vn * ny;
        this.spawnSparks(this.bx, this.by, this.colors[2], 4, 140, 0.6);
      }
    }
    let spd = Math.hypot(this.vx, this.vy);
    const minSpd = 140 * this.s;
    if (spd < minSpd) {
      if (spd < 1e-3) {
        this.vx = 60 * this.s;
        this.vy = -minSpd;
      } else {
        this.vx *= minSpd / spd;
        this.vy *= minSpd / spd;
      }
    }
    spd = Math.hypot(this.vx, this.vy);
    const cap = 1800 * this.s;
    if (spd > cap) {
      this.vx *= cap / spd;
      this.vy *= cap / spd;
    }
    let guard = 0;
    while (this.rings.length < this.targetRings && guard < 4) {
      this.spawnRing({});
      guard += 1;
    }
    if (this.rings.length > this.targetRings + 2) {
      this.rings = this.rings.slice(-(this.targetRings + 2));
    }
    this.advanceSparks(sdt);
  }

  afterFrame(): void {
    this.pushTrail(this.trail, this.bx, this.by, 28);
  }

  draw(ctx: CanvasRenderingContext2D): void {
    for (const sw of this.shockwaves) {
      const k = Math.max(0, Math.min(1, sw.life / Math.max(1e-4, sw.maxLife)));
      this.neonCircle(
        ctx,
        sw.x,
        sw.y,
        sw.r,
        scaleAlphaHex(sw.color, 0.25 + 0.75 * k),
        Math.max(1, (2 + 4 * k) * this.s),
        10 * this.s,
      );
    }
    for (const rg of this.rings) {
      if (rg.r <= 2) continue;
      let col = this.color(rg.colorIdx);
      if (rg.flash > 0.15) col = mixHex(col, this.colors[2], Math.min(0.75, rg.flash * 0.75));
      const halfGap = rg.gap * 0.5;
      const start = rg.angle + halfGap;
      const end = rg.angle + Math.PI * 2 - halfGap;
      this.neonArc(ctx, this.cx, this.cy, rg.r, start, end, col, this.ringThick, 16 * this.s);
      for (const edge of [rg.angle - halfGap, rg.angle + halfGap]) {
        const ex = this.cx + Math.cos(edge) * rg.r;
        const ey = this.cy + Math.sin(edge) * rg.r;
        ctx.save();
        ctx.fillStyle = mixHex(col, "#FFFFFF", 0.55);
        ctx.beginPath();
        ctx.arc(ex, ey, Math.max(2, 4.4 * this.s), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }
    this.drawTrail(ctx, this.trail, this.colors[1], 7 * this.s);
    this.drawSparks(ctx);
    this.drawBall(ctx, this.bx, this.by, this.ballR, mixHex(this.colors[0], "#FFFFFF", 0.25));
  }
}

// --------------------------------------------------------------------------- 2. growing_bounce
class GrowingBounceLive extends LiveSceneBase {
  readonly sceneId: LiveSceneId = "growing_bounce";
  private cx: number;
  private cy: number;
  private arenaR: number;
  private baseR: number;
  private r: number;
  private maxR: number;
  private growthRate = 1.07;
  private x: number;
  private y: number;
  private vx: number;
  private vy: number;
  private gravity: number;
  private colorIdx = 0;
  private bounceCount = 0;
  private explodeCount = 0;
  private trail: Pt[] = [];
  private ballFlash = 0;
  private impactAngle = 0;
  private impactFlash = 0;

  constructor(params: RetentionLiveParams) {
    super(params);
    this.cx = this.w / 2;
    this.cy = this.h / 2;
    this.arenaR = Math.min(this.w, this.h) * 0.44;
    this.baseR = Math.max(2, 15 * this.s * this.objectScale);
    this.r = this.baseR;
    this.maxR = Math.min(52 * this.s * this.objectScale, this.arenaR * 0.3);
    if (this.maxR <= this.baseR * 1.05) this.maxR = this.baseR * 1.5;
    this.x = this.cx;
    this.y = this.cy - this.arenaR * 0.35;
    const ang = this.rng.range(-0.75, -0.25);
    const spd = 320 * this.s;
    this.vx = Math.cos(ang) * spd;
    if (Math.abs(this.vx) < 120 * this.s) {
      this.vx = 160 * this.s * (this.rng.next() < 0.5 ? 1 : -1);
    }
    this.vy = Math.sin(ang) * spd;
    this.gravity = 1050 * this.s;
  }

  private explode(): void {
    this.explodeCount += 1;
    const ex = this.x;
    const ey = this.y;
    for (let k = 0; k < 3; k += 1) {
      this.spawnSparks(ex, ey, this.color(k), 20, 300, 1.15);
    }
    this.r = this.baseR;
    this.colorIdx = (this.colorIdx + 1) % this.colors.length;
    this.ballFlash = 1;
  }

  private bounce(nx: number, ny: number): void {
    this.bounceCount += 1;
    this.colorIdx = (this.colorIdx + 1) % this.colors.length;
    this.ballFlash = 1;
    this.impactAngle = Math.atan2(ny, nx);
    this.impactFlash = 1;
    if (this.r >= this.maxR - 1e-6) {
      this.explode();
      return;
    }
    const grown = this.r * this.growthRate + 0.35 * this.s;
    if (grown >= this.maxR - 1e-6) {
      this.r = this.maxR;
      this.spawnSparks(this.x, this.y, this.color(this.colorIdx), 14, 230, 1.0);
      this.explode();
    } else {
      this.r = grown;
      this.spawnSparks(this.x, this.y, this.color(this.colorIdx), 9, 190, 0.85);
    }
  }

  update(sdt: number, rdt: number): void {
    this.vy += this.gravity * this.gravityScale * sdt;
    this.x += this.vx * sdt;
    this.y += this.vy * sdt;
    this.ballFlash = Math.max(0, this.ballFlash - 2.8 * rdt);
    this.impactFlash = Math.max(0, this.impactFlash - 3.0 * rdt);
    const dx = this.x - this.cx;
    const dy = this.y - this.cy;
    const dist = Math.hypot(dx, dy);
    const limit = Math.max(1, this.arenaR - this.r);
    if (dist > limit) {
      let nx = 0;
      let ny = -1;
      if (dist >= 1e-6) {
        nx = dx / dist;
        ny = dy / dist;
      }
      this.x = this.cx + nx * limit;
      this.y = this.cy + ny * limit;
      const vn = this.vx * nx + this.vy * ny;
      if (vn > 0) {
        this.vx -= 2 * vn * nx;
        this.vy -= 2 * vn * ny;
        const spin = this.rng.range(-0.08, 0.08);
        const tmp = { vx: this.vx, vy: this.vy };
        this.rotateVelocityObject(tmp, spin);
        this.vx = tmp.vx;
        this.vy = tmp.vy;
        let spd = Math.hypot(this.vx, this.vy);
        const minSpd = 170 * this.s;
        if (spd < minSpd) {
          if (spd < 1e-6) {
            this.vx = -nx * minSpd;
            this.vy = -ny * minSpd;
          } else {
            this.vx *= minSpd / spd;
            this.vy *= minSpd / spd;
          }
        }
        spd = Math.hypot(this.vx, this.vy);
        const cap = 1800 * this.s;
        if (spd > cap) {
          this.vx *= cap / spd;
          this.vy *= cap / spd;
        }
        this.bounce(nx, ny);
        this.x = this.cx + nx * Math.max(1, this.arenaR - this.r);
        this.y = this.cy + ny * Math.max(1, this.arenaR - this.r);
      }
    }
    this.advanceSparks(sdt);
  }

  afterFrame(): void {
    this.pushTrail(this.trail, this.x, this.y, 30);
  }

  draw(ctx: CanvasRenderingContext2D): void {
    const thick = Math.max(2, 6 * this.s * (0.8 + 0.2 * this.objectScale));
    this.neonCircle(ctx, this.cx, this.cy, this.arenaR, this.colors[0], thick, 18 * this.s);
    const innerR = Math.max(2, this.arenaR - 12 * this.s);
    this.neonCircle(
      ctx,
      this.cx,
      this.cy,
      innerR,
      scaleAlphaHex(this.colors[2], 0.78),
      Math.max(1, thick * 0.5),
      10 * this.s,
    );
    if (this.impactFlash > 0.02) {
      const half = 0.35 + 0.35 * this.impactFlash;
      const flashCol = mixHex(this.colors[2], "#FFFFFF", Math.min(0.8, this.impactFlash));
      this.neonArc(
        ctx,
        this.cx,
        this.cy,
        this.arenaR,
        this.impactAngle - half,
        this.impactAngle + half,
        flashCol,
        Math.max(3, (7 + 6 * this.impactFlash) * this.s),
        22 * this.s,
      );
    }
    let ballCol = this.color(this.colorIdx);
    if (this.ballFlash > 0.1) {
      ballCol = mixHex(ballCol, "#FFFFFF", Math.min(0.7, this.ballFlash * 0.65));
    }
    this.drawTrail(ctx, this.trail, ballCol, 8.5 * this.s);
    this.drawSparks(ctx);
    this.drawBall(ctx, this.x, this.y, this.r, ballCol);
  }
}

// --------------------------------------------------------------------------- 3. territory_clash
interface TerritoryBall {
  x: number;
  y: number;
  vx: number;
  vy: number;
  colorIdx: number;
  flash: number;
  claimCd: number;
  trail: Pt[];
}

class TerritoryClashLive extends LiveSceneBase {
  readonly sceneId: LiveSceneId = "territory_clash";
  private cols = 12;
  private rows: number;
  private cw: number;
  private ch: number;
  private owner: number[][];
  private cellFlash: number[][];
  private ballR: number;
  private balls: TerritoryBall[] = [];
  private changesCount = 0;

  constructor(params: RetentionLiveParams) {
    super(params);
    this.rows = Math.max(6, Math.min(24, Math.round((12 * this.h) / Math.max(1, this.w))));
    this.cw = this.w / this.cols;
    this.ch = this.h / this.rows;
    this.owner = Array.from({ length: this.rows }, () => Array<number>(this.cols).fill(-1));
    this.cellFlash = Array.from({ length: this.rows }, () => Array<number>(this.cols).fill(0));
    const count = Math.max(2, Math.min(4, Math.round(2 + (this.density - 0.5) * 1.5)));
    this.ballR = Math.max(2, 17 * this.s * this.objectScale);
    for (let i = 0; i < count; i += 1) {
      const ang = (Math.PI * 2 * i) / count + 0.4;
      let bx = this.w * 0.5 + Math.cos(ang) * this.unit * 0.22;
      let by = this.h * 0.5 + Math.sin(ang) * this.unit * 0.22;
      bx = Math.max(this.ballR + 1, Math.min(this.w - this.ballR - 1, bx));
      by = Math.max(this.ballR + 1, Math.min(this.h - this.ballR - 1, by));
      const dirAng = ang + Math.PI * 0.5 + this.rng.range(-0.35, 0.35);
      const spd = 230 * this.s;
      this.balls.push({
        x: bx,
        y: by,
        vx: Math.cos(dirAng) * spd,
        vy: Math.sin(dirAng) * spd,
        colorIdx: i % this.colors.length,
        flash: 0,
        claimCd: 0,
        trail: [],
      });
    }
    this.balls.forEach((ball, idx) => {
      const [col, row] = this.cellOf(ball.x, ball.y);
      this.claimUnowned(col, row, idx, 1);
    });
    this.changesCount = 0;
  }

  private cellOf(x: number, y: number): [number, number] {
    const col = Math.max(0, Math.min(this.cols - 1, Math.floor(x / Math.max(1e-6, this.cw))));
    const row = Math.max(0, Math.min(this.rows - 1, Math.floor(y / Math.max(1e-6, this.ch))));
    return [col, row];
  }

  private ownerColor(idx: number): string {
    if (idx < 0) return "#282828";
    if (idx < this.balls.length) return this.color(this.balls[idx].colorIdx);
    return this.color(idx);
  }

  private claimUnowned(col: number, row: number, idx: number, radius: number): number {
    let claimed = 0;
    for (let rr = Math.max(0, row - radius); rr <= Math.min(this.rows - 1, row + radius); rr += 1) {
      for (let cc = Math.max(0, col - radius); cc <= Math.min(this.cols - 1, col + radius); cc += 1) {
        if (this.owner[rr][cc] === -1) {
          this.owner[rr][cc] = idx;
          this.cellFlash[rr][cc] = Math.max(this.cellFlash[rr][cc], 0.35);
          claimed += 1;
        }
      }
    }
    if (claimed) this.changesCount += claimed;
    return claimed;
  }

  private clampBall(ball: TerritoryBall): void {
    const r = this.ballR;
    if (ball.x < r) {
      ball.x = r;
      if (ball.vx < 0) ball.vx = Math.abs(ball.vx);
    } else if (ball.x > this.w - r) {
      ball.x = this.w - r;
      if (ball.vx > 0) ball.vx = -Math.abs(ball.vx);
    }
    if (ball.y < r) {
      ball.y = r;
      if (ball.vy < 0) ball.vy = Math.abs(ball.vy);
    } else if (ball.y > this.h - r) {
      ball.y = this.h - r;
      if (ball.vy > 0) ball.vy = -Math.abs(ball.vy);
    }
  }

  private bounceEnemyCell(idx: number, ball: TerritoryBall, col: number, row: number): void {
    const x0 = col * this.cw;
    const x1 = x0 + this.cw;
    const y0 = row * this.ch;
    const y1 = y0 + this.ch;
    let x = ball.x;
    let y = ball.y;
    const dLeft = x - x0;
    const dRight = x1 - x;
    const dTop = y - y0;
    const dBottom = y1 - y;
    const nearest = Math.min(dLeft, dRight, dTop, dBottom);
    let nx = 0;
    let ny = 0;
    if (nearest === dLeft) {
      nx = -1;
      x = x0 - this.ballR;
    } else if (nearest === dRight) {
      nx = 1;
      x = x1 + this.ballR;
    } else if (nearest === dTop) {
      ny = -1;
      y = y0 - this.ballR;
    } else {
      ny = 1;
      y = y1 + this.ballR;
    }
    x = Math.max(this.ballR, Math.min(this.w - this.ballR, x));
    y = Math.max(this.ballR, Math.min(this.h - this.ballR, y));
    ball.x = x;
    ball.y = y;
    let vx = ball.vx;
    let vy = ball.vy;
    const vn = vx * nx + vy * ny;
    if (vn < 0) {
      vx -= 2 * vn * nx;
      vy -= 2 * vn * ny;
    }
    if (vx * nx + vy * ny <= 0) {
      vx += nx * 40 * this.s;
      vy += ny * 40 * this.s;
    }
    const spd = Math.hypot(vx, vy);
    const cap = 1500 * this.s;
    if (spd > cap) {
      vx *= cap / spd;
      vy *= cap / spd;
    }
    ball.vx = vx;
    ball.vy = vy;
    this.owner[row][col] = idx;
    this.cellFlash[row][col] = 1;
    this.changesCount += 1;
    ball.flash = 1;
    this.spawnSparks(x, y, this.ownerColor(idx), 5, 150, 0.65);
  }

  update(sdt: number, rdt: number): void {
    for (let rr = 0; rr < this.rows; rr += 1) {
      for (let cc = 0; cc < this.cols; cc += 1) {
        this.cellFlash[rr][cc] = Math.max(0, this.cellFlash[rr][cc] - 3.2 * rdt);
      }
    }
    const r = this.ballR;
    this.balls.forEach((ball, idx) => {
      ball.x += ball.vx * sdt;
      ball.y += ball.vy * sdt;
      ball.flash = Math.max(0, ball.flash - 3.2 * rdt);
      ball.claimCd = Math.max(0, ball.claimCd - rdt);
      this.clampBall(ball);
      const [col, row] = this.cellOf(ball.x, ball.y);
      const own = this.owner[row][col];
      if (own >= 0 && own !== idx) {
        this.bounceEnemyCell(idx, ball, col, row);
      } else if (ball.claimCd <= 0) {
        this.claimUnowned(col, row, idx, 1);
        ball.claimCd = 0.11;
      }
    });
    for (let i = 0; i < this.balls.length; i += 1) {
      for (let j = i + 1; j < this.balls.length; j += 1) {
        const a = this.balls[i];
        const b = this.balls[j];
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        let dist = Math.hypot(dx, dy);
        const minD = r * 2;
        if (dist >= minD) continue;
        let nx = 1;
        let ny = 0;
        if (dist >= 1e-6) {
          nx = dx / dist;
          ny = dy / dist;
        } else {
          dist = 1e-6;
        }
        const overlap = (minD - dist) * 0.5;
        a.x -= nx * overlap;
        a.y -= ny * overlap;
        b.x += nx * overlap;
        b.y += ny * overlap;
        this.clampBall(a);
        this.clampBall(b);
        const rvx = b.vx - a.vx;
        const rvy = b.vy - a.vy;
        const vn = rvx * nx + rvy * ny;
        if (vn < 0) {
          const impulse = -vn;
          a.vx -= impulse * nx;
          a.vy -= impulse * ny;
          b.vx += impulse * nx;
          b.vy += impulse * ny;
        }
        a.flash = 1;
        b.flash = 1;
        const midX = (a.x + b.x) * 0.5;
        const midY = (a.y + b.y) * 0.5;
        const [mcol, mrow] = this.cellOf(midX, midY);
        let stolen = 0;
        for (let rr = Math.max(0, mrow - 2); rr <= Math.min(this.rows - 1, mrow + 2); rr += 1) {
          for (let cc = Math.max(0, mcol - 2); cc <= Math.min(this.cols - 1, mcol + 2); cc += 1) {
            const prev = this.owner[rr][cc];
            if (prev === j) {
              this.owner[rr][cc] = i;
              this.cellFlash[rr][cc] = 1;
              stolen += 1;
            } else if (prev === i && (rr + cc) % 2 === 0) {
              this.owner[rr][cc] = j;
              this.cellFlash[rr][cc] = 1;
              stolen += 1;
            }
          }
        }
        if (stolen > 0) {
          this.changesCount += stolen;
          this.spawnSparks(midX, midY, mixHex(this.ownerColor(i), this.ownerColor(j), 0.5), 12, 230, 1);
        }
      }
    }
    this.advanceSparks(sdt);
  }

  afterFrame(): void {
    for (const ball of this.balls) this.pushTrail(ball.trail, ball.x, ball.y, 28);
  }

  draw(ctx: CanvasRenderingContext2D): void {
    for (let rr = 0; rr < this.rows; rr += 1) {
      for (let cc = 0; cc < this.cols; cc += 1) {
        const own = this.owner[rr][cc];
        const flash = Math.max(0, Math.min(1, this.cellFlash[rr][cc]));
        const x0 = cc * this.cw;
        const y0 = rr * this.ch;
        if (own >= 0) {
          const col = this.ownerColor(own);
          let fill = scaleAlphaHex(col, 0.1, 0.9);
          if (flash > 0.02) fill = rgba(mixHex(col, "#FFFFFF", Math.min(1, flash) * 0.35), 0.18 + 0.55 * flash);
          ctx.fillStyle = fill;
          ctx.fillRect(x0 + 1, y0 + 1, Math.max(0, this.cw - 2), Math.max(0, this.ch - 2));
        }
        if (cc + 1 < this.cols) {
          const rightOwn = this.owner[rr][cc + 1];
          if (own !== rightOwn) {
            const edge = scaleAlphaHex(this.ownerColor(own >= 0 ? own : rightOwn), 0.62);
            ctx.strokeStyle = edge;
            ctx.lineWidth = Math.max(1, 1.8 * this.s);
            ctx.beginPath();
            ctx.moveTo((cc + 1) * this.cw, y0);
            ctx.lineTo((cc + 1) * this.cw, y0 + this.ch);
            ctx.stroke();
          }
        }
        if (rr + 1 < this.rows) {
          const downOwn = this.owner[rr + 1][cc];
          if (own !== downOwn) {
            const edge = scaleAlphaHex(this.ownerColor(own >= 0 ? own : downOwn), 0.62);
            ctx.strokeStyle = edge;
            ctx.lineWidth = Math.max(1, 1.8 * this.s);
            ctx.beginPath();
            ctx.moveTo(x0, (rr + 1) * this.ch);
            ctx.lineTo(x0 + this.cw, (rr + 1) * this.ch);
            ctx.stroke();
          }
        }
      }
    }
    ctx.save();
    ctx.strokeStyle = rgba(this.colors[2], 0.16);
    ctx.lineWidth = 1;
    for (let cc = 1; cc < this.cols; cc += 1) {
      const x = cc * this.cw;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, this.h);
      ctx.stroke();
    }
    for (let rr = 1; rr < this.rows; rr += 1) {
      const y = rr * this.ch;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(this.w, y);
      ctx.stroke();
    }
    ctx.restore();
    this.balls.forEach((ball, idx) => {
      let col = this.ownerColor(idx);
      if (ball.flash > 0.15) col = mixHex(col, "#FFFFFF", Math.min(0.65, ball.flash * 0.6));
      this.drawTrail(ctx, ball.trail, col, 7 * this.s);
      this.drawBall(ctx, ball.x, ball.y, this.ballR, col);
    });
    this.drawSparks(ctx);
  }
}

// --------------------------------------------------------------------------- 4. pendulum_wave
interface PendulumItem {
  px: number;
  py: number;
  colorIdx: number;
  flash: number;
  theta: number;
  trail: Pt[];
}

class PendulumWaveLive extends LiveSceneBase {
  readonly sceneId: LiveSceneId = "pendulum_wave";
  private margin: number;
  private x0: number;
  private x1: number;
  private pivotY: number;
  private bobR: number;
  private length: number;
  private amplitude: number;
  private count: number;
  private f0 = 0.35;
  private df = 0.045;
  private waveCount: number;
  private items: PendulumItem[] = [];
  private waveAmp: number;
  private waveCenter: number;

  constructor(params: RetentionLiveParams) {
    super(params);
    this.margin = Math.max(8, 15 * this.s * this.objectScale + 6 * this.s);
    this.x0 = this.w * 0.19;
    this.x1 = this.w * 0.81;
    this.pivotY = Math.max(this.margin + 14 * this.s, this.h * 0.12);
    this.bobR = Math.max(1.5, 15 * this.s * this.objectScale);
    const swingAvail = Math.max(8, Math.min(this.x0 - this.margin, this.w - this.margin - this.x1));
    const maxDrop = Math.max(20, this.h - this.margin - this.pivotY - this.bobR * 1.4);
    this.length = Math.max(10, Math.min(this.h * 0.66, maxDrop * 0.8));
    const maxSin = Math.max(0.05, Math.min(0.95, (swingAvail * 0.94) / this.length));
    this.amplitude = Math.min(0.56, Math.asin(maxSin));
    this.count = Math.max(8, Math.min(20, Math.round(15 * this.density)));
    this.waveCount = this.density < 1.25 ? 2 : 3;
    for (let i = 0; i < this.count; i += 1) {
      const frac = i / Math.max(1, this.count - 1);
      const px = this.x0 + (this.x1 - this.x0) * frac;
      const theta0 = this.thetaAt(i, 0);
      this.items.push({
        px,
        py: this.pivotY,
        colorIdx: i % this.colors.length,
        flash: 0,
        theta: theta0,
        trail: [],
      });
    }
    this.waveAmp = Math.max(2, this.h * 0.022);
    const availTop = this.pivotY + this.length + this.margin + this.waveAmp;
    const availBottom = this.h - this.margin - this.waveAmp;
    this.waveCenter = availTop <= availBottom ? (availTop + availBottom) * 0.5 : this.h * 0.5;
  }

  private thetaAt(i: number, t?: number): number {
    const tt = t === undefined ? this.simT : t;
    const freq = this.f0 + i * this.df;
    return this.amplitude * Math.cos(2 * Math.PI * freq * tt);
  }

  private bobPos(item: PendulumItem, theta?: number): Pt {
    const th = theta === undefined ? item.theta : theta;
    return {
      x: item.px + Math.sin(th) * this.length,
      y: item.py + Math.cos(th) * this.length,
    };
  }

  update(sdt: number, rdt: number): void {
    const threshold = this.amplitude * 0.93;
    this.items.forEach((item, i) => {
      const prev = item.theta;
      const theta = this.thetaAt(i);
      item.theta = theta;
      item.flash = Math.max(0, item.flash - 2.8 * rdt);
      if (Math.abs(theta) >= threshold && Math.abs(prev) < threshold) {
        item.flash = 1;
        const pos = this.bobPos(item, theta);
        this.spawnSparks(pos.x, pos.y, this.color(item.colorIdx), 7, 150, 0.7);
      }
    });
    this.advanceSparks(sdt);
  }

  afterFrame(): void {
    for (const item of this.items) {
      const pos = this.bobPos(item);
      this.pushTrail(item.trail, pos.x, pos.y, 28);
    }
  }

  draw(ctx: CanvasRenderingContext2D): void {
    const xLeft = Math.max(this.margin, 0);
    const xRight = Math.min(this.w - this.margin, this.w);
    const span = Math.max(1, xRight - xLeft);
    const samples = 36;
    for (let k = 0; k < this.waveCount; k += 1) {
      const pts: Pt[] = [];
      const cycles = 1.8 + 0.35 * k;
      for (let j = 0; j <= samples; j += 1) {
        const nx = j / samples;
        const x = xLeft + span * nx;
        const phase =
          2 * Math.PI * (cycles * nx + this.simT * 0.55) +
          (k * 2 * Math.PI) / Math.max(1, this.waveCount);
        const y = this.waveCenter + this.waveAmp * Math.sin(phase);
        pts.push({ x, y });
      }
      const col = this.color(k);
      this.neonStroke(ctx, col, Math.max(1, (2.2 + 0.5 * k) * this.s), 8 * this.s, () => {
        pts.forEach((p, idx) => {
          if (idx === 0) ctx.moveTo(p.x, p.y);
          else ctx.lineTo(p.x, p.y);
        });
      });
    }
    const beamX0 = Math.max(this.margin, this.x0 - 28 * this.s);
    const beamX1 = Math.min(this.w - this.margin, this.x1 + 28 * this.s);
    this.neonLine(
      ctx,
      beamX0,
      this.pivotY,
      beamX1,
      this.pivotY,
      scaleAlphaHex(this.colors[0], 0.7),
      Math.max(2, 3.5 * this.s),
      12 * this.s,
    );
    for (const item of this.items) {
      const col = this.color(item.colorIdx);
      const pos = this.bobPos(item);
      this.neonArc(
        ctx,
        item.px,
        item.py,
        this.length,
        Math.PI / 2 - this.amplitude,
        Math.PI / 2 + this.amplitude,
        scaleAlphaHex(col, 0.24),
        Math.max(1, 1.6 * this.s),
        5 * this.s,
      );
      this.neonLine(
        ctx,
        item.px,
        item.py,
        pos.x,
        pos.y,
        scaleAlphaHex(col, 0.64),
        Math.max(1, 2.4 * this.s),
        8 * this.s,
      );
      ctx.save();
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.arc(item.px, item.py, Math.max(2, 4.2 * this.s), 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
      this.drawTrail(ctx, item.trail, col, 5 * this.s);
      const bobCol = item.flash > 0.1 ? mixHex(col, "#FFFFFF", Math.min(0.7, item.flash * 0.7)) : col;
      this.drawBall(ctx, pos.x, pos.y, this.bobR * (1 + 0.18 * item.flash), bobCol);
    }
    this.drawSparks(ctx);
  }
}

// --------------------------------------------------------------------------- 5. marble_cascade
interface MarblePin {
  x: number;
  y: number;
  flash: number;
  cd: number;
  colorIdx: number;
}

interface MarbleBall {
  x: number;
  y: number;
  vx: number;
  vy: number;
  colorIdx: number;
  trail: Pt[];
  alive: boolean;
}

interface MarbleCollector {
  hits: number;
  flash: number;
  colorIdx: number;
}

class MarbleCascadeLive extends LiveSceneBase {
  readonly sceneId: LiveSceneId = "marble_cascade";
  private left: number;
  private right: number;
  private pinRows = 7;
  private pinCols = 8;
  private pinR: number;
  private ballR: number;
  private gravity: number;
  private pins: MarblePin[] = [];
  private collTop: number;
  private collBottom: number;
  private collCols = 8;
  private collectors: MarbleCollector[] = [];
  private maxBalls: number;
  private spawnInterval: number;
  private spawnTimer = 0;
  private balls: MarbleBall[] = [];

  constructor(params: RetentionLiveParams) {
    super(params);
    this.left = this.w * 0.08;
    this.right = this.w * 0.92;
    this.pinR = Math.max(2, 7.5 * this.s * this.objectScale);
    this.ballR = Math.max(2.6, 12.5 * this.s * this.objectScale);
    this.gravity = 620 * this.s;
    const y0 = this.h * 0.17;
    const y1 = this.h * 0.75;
    const spacingX = (this.right - this.left) / this.pinCols;
    for (let rr = 0; rr < this.pinRows; rr += 1) {
      const py = y0 + ((y1 - y0) * rr) / Math.max(1, this.pinRows - 1);
      const xs: number[] = [];
      if (rr % 2 === 0) {
        for (let cc = 0; cc < this.pinCols; cc += 1) xs.push(this.left + spacingX * (cc + 0.5));
      } else {
        for (let cc = 0; cc < this.pinCols - 1; cc += 1) xs.push(this.left + spacingX * (cc + 1.0));
      }
      xs.forEach((px, cc) => {
        this.pins.push({
          x: px,
          y: py,
          flash: 0,
          cd: 0,
          colorIdx: (rr + cc) % this.colors.length,
        });
      });
    }
    this.collTop = this.h * 0.84;
    this.collBottom = this.h * 0.955;
    for (let i = 0; i < this.collCols; i += 1) {
      this.collectors.push({ hits: 0, flash: 0, colorIdx: i % this.colors.length });
    }
    this.maxBalls = Math.max(3, Math.min(10, Math.round(6 * this.density)));
    this.spawnInterval = 0.62 / Math.max(0.4, this.density);
    for (let idx = 0; idx < Math.min(4, this.maxBalls); idx += 1) {
      const y = Math.max(this.ballR + 1, this.h * (0.025 + 0.015 * idx));
      this.spawnBall(y);
    }
  }

  private spawnBall(y?: number): void {
    if (this.balls.length >= this.maxBalls) return;
    const minX = this.left + this.ballR + 1;
    const maxX = this.right - this.ballR - 1;
    const x = maxX <= minX ? (this.left + this.right) * 0.5 : this.rng.range(minX, maxX);
    const yy = y === undefined ? Math.max(this.ballR + 1, this.h * this.rng.range(0.025, 0.08)) : y;
    this.balls.push({
      x,
      y: Math.max(this.ballR + 1, yy),
      vx: this.rng.range(-35, 35) * this.s,
      vy: this.rng.range(40, 110) * this.s,
      colorIdx: this.balls.length % this.colors.length,
      trail: [],
      alive: true,
    });
  }

  update(sdt: number, rdt: number): void {
    this.spawnTimer -= sdt;
    if (this.spawnTimer <= 0) {
      this.spawnTimer += this.spawnInterval;
      if (this.balls.length < this.maxBalls) this.spawnBall();
    }
    const expPin = Math.exp(-4.2 * rdt);
    for (const pin of this.pins) {
      pin.flash *= expPin;
      if (pin.flash < 0.004) pin.flash = 0;
      pin.cd = Math.max(0, pin.cd - rdt);
    }
    const expColl = Math.exp(-3.6 * rdt);
    for (const collector of this.collectors) {
      collector.flash *= expColl;
      if (collector.flash < 0.004) collector.flash = 0;
    }
    const r = this.ballR;
    for (const ball of this.balls) {
      if (!ball.alive) continue;
      ball.vy += this.gravity * this.gravityScale * sdt;
      ball.x += ball.vx * sdt;
      ball.y += ball.vy * sdt;
      if (ball.x < this.left + r) {
        ball.x = this.left + r;
        ball.vx = Math.abs(ball.vx) * 0.96;
      } else if (ball.x > this.right - r) {
        ball.x = this.right - r;
        ball.vx = -Math.abs(ball.vx) * 0.96;
      }
      for (const pin of this.pins) {
        const dx = ball.x - pin.x;
        const dy = ball.y - pin.y;
        let dist = Math.hypot(dx, dy);
        const minD = r + this.pinR;
        if (dist >= minD) continue;
        let nx = 0;
        let ny = -1;
        if (dist >= 1e-6) {
          nx = dx / dist;
          ny = dy / dist;
        } else {
          dist = 1e-6;
        }
        ball.x = pin.x + nx * minD;
        ball.y = pin.y + ny * minD;
        const vn = ball.vx * nx + ball.vy * ny;
        if (vn < 0) {
          const vx = ball.vx - 2 * vn * nx;
          const vy = ball.vy - 2 * vn * ny;
          const jitter = this.rng.range(-1, 1) * 0.07;
          const c = Math.cos(jitter);
          const s = Math.sin(jitter);
          ball.vx = vx * c - vy * s;
          ball.vy = vx * s + vy * c;
          const spd = Math.hypot(ball.vx, ball.vy);
          const cap = 1400 * this.s;
          if (spd > cap) {
            ball.vx *= cap / spd;
            ball.vy *= cap / spd;
          }
        }
        if (pin.cd <= 0) {
          pin.flash = 1;
          pin.cd = 0.12;
          this.spawnSparks(ball.x, ball.y, this.color(pin.colorIdx), 5, 145, 0.65);
        }
      }
      if (ball.x < this.left + r) {
        ball.x = this.left + r;
        ball.vx = Math.abs(ball.vx) * 0.96;
      } else if (ball.x > this.right - r) {
        ball.x = this.right - r;
        ball.vx = -Math.abs(ball.vx) * 0.96;
      }
      if (ball.alive && ball.y + r >= this.collTop) {
        const span = Math.max(1e-6, this.right - this.left);
        const cellIdx = Math.max(
          0,
          Math.min(this.collCols - 1, Math.floor(((ball.x - this.left) / span) * this.collCols)),
        );
        const collector = this.collectors[cellIdx];
        collector.hits += 1;
        collector.flash = 1;
        this.spawnSparks(ball.x, this.collTop, this.color(collector.colorIdx), 6, 150, 0.7);
        ball.alive = false;
      }
    }
    this.balls = this.balls.filter((ball) => ball.alive);
    this.advanceSparks(sdt);
  }

  afterFrame(): void {
    for (const ball of this.balls) this.pushTrail(ball.trail, ball.x, ball.y, 28);
  }

  draw(ctx: CanvasRenderingContext2D): void {
    const headerY = this.h * 0.1;
    this.neonLine(
      ctx,
      this.left,
      headerY,
      this.right,
      headerY,
      scaleAlphaHex(this.colors[2], 0.55),
      Math.max(2, 3 * this.s),
      10 * this.s,
    );
    for (const pin of this.pins) {
      const flash = Math.max(0, Math.min(1, pin.flash));
      let col = this.color(pin.colorIdx);
      if (flash > 0.08) {
        col = mixHex(col, "#FFFFFF", Math.min(0.8, flash * 0.75));
        ctx.save();
        ctx.fillStyle = rgba(col, 0.28);
        ctx.beginPath();
        ctx.arc(pin.x, pin.y, this.pinR * (2.4 + 1.8 * flash), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
      this.neonCircle(
        ctx,
        pin.x,
        pin.y,
        Math.max(2, this.pinR * (1 + 0.25 * flash)),
        col,
        Math.max(1, (1.7 + 1.2 * flash) * this.s),
        7 * this.s,
      );
    }
    const span = Math.max(1e-6, this.right - this.left);
    const cellW = span / this.collCols;
    this.collectors.forEach((collector, idx) => {
      const flash = Math.max(0, Math.min(1, collector.flash));
      const col = this.color(collector.colorIdx);
      const x0 = this.left + cellW * idx;
      const y0 = this.collTop;
      const w = cellW;
      const h = this.collBottom - this.collTop;
      if (w <= 2 || h <= 2) return;
      const fill = mixHex(scaleAlphaHex(col, 0.1, 1), col, Math.min(1, flash * 0.8));
      ctx.fillStyle = rgba(fill, 0.14 + 0.55 * flash);
      ctx.fillRect(x0 + 1, y0 + 1, w - 2, h - 2);
      ctx.strokeStyle = mixHex(col, "#FFFFFF", Math.min(0.45, flash * 0.5));
      ctx.lineWidth = Math.max(1, (1.4 + 1.4 * flash) * this.s);
      ctx.strokeRect(x0 + 1, y0 + 1, w - 2, h - 2);
    });
    for (const ball of this.balls) {
      const col = this.color(ball.colorIdx);
      this.drawTrail(ctx, ball.trail, col, 6.5 * this.s);
      this.drawBall(ctx, ball.x, ball.y, this.ballR, col);
    }
    this.drawSparks(ctx);
  }
}

function createLiveScene(params: RetentionLiveParams): LiveSceneBase {
  switch (params.scene) {
    case "growing_bounce":
      return new GrowingBounceLive(params);
    case "territory_clash":
      return new TerritoryClashLive(params);
    case "pendulum_wave":
      return new PendulumWaveLive(params);
    case "marble_cascade":
      return new MarbleCascadeLive(params);
    case "ring_escape":
    default:
      return new RingEscapeLive(params);
  }
}

// --------------------------------------------------------------------------- simulator
export type LiveSimulatorOptions = NormalizeLiveInput;

export class RetentionLiveSimulator {
  readonly width: number;
  readonly height: number;
  params: RetentionLiveParams;
  readonly palette: RetentionLivePalette;
  t = 0;
  simT = 0;
  private scene: LiveSceneBase;
  private stars: { x: number; y: number; r: number; a: number }[] = [];

  constructor(options: LiveSimulatorOptions = {}) {
    this.params = normalizeLiveParams(options);
    this.width = 1080;
    this.height = this.params.aspect === "full" ? 1920 : 960;
    this.palette = LIVE_PALETTES[this.params.palette] || LIVE_PALETTES.cyberpunk;
    this.scene = createLiveScene(this.params);
    const starRng = new LiveRng(1337 + this.width + this.height * 3 + this.params.seed);
    const count = Math.min(120, Math.max(18, Math.floor((this.width * this.height) / 16000)));
    for (let i = 0; i < count; i += 1) {
      this.stars.push({
        x: starRng.range(4, this.width - 4),
        y: starRng.range(4, this.height - 4),
        r: starRng.range(0.7, 2.0),
        a: starRng.range(0.12, 0.4),
      });
    }
  }

  setLiveParams(partial: Partial<RetentionLiveParams>): void {
    this.params = { ...this.params, ...partial };
    this.scene.setLiveParams(partial);
  }

  reset(): void {
    this.t = 0;
    this.simT = 0;
    this.scene = createLiveScene(this.params);
  }

  step(dt: number): void {
    const dtVal = Math.max(0.001, Math.min(0.05, Number.isFinite(dt) ? dt : 1 / 60));
    const sdt = dtVal * clampNum(this.params.speed_mult, 1.0, 0.5, 2.0);
    this.t += dtVal;
    this.simT += sdt;
    this.scene.t = this.t;
    this.scene.simT = this.simT;
    const subSdt = sdt / LIVE_SUBSTEPS;
    const subRdt = dtVal / LIVE_SUBSTEPS;
    for (let i = 0; i < LIVE_SUBSTEPS; i += 1) {
      this.scene.update(subSdt, subRdt);
    }
    this.scene.afterFrame();
  }

  private drawBackground(ctx: CanvasRenderingContext2D): void {
    const p = this.palette;
    const cx = this.width / 2;
    const cy = this.height / 2;
    const radius = Math.hypot(this.width, this.height) / 2;
    const grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, radius);
    grad.addColorStop(0, mixHex(p.bgAccent, p.colors[0], 0.1));
    grad.addColorStop(0.55, p.bgAccent);
    grad.addColorStop(1, p.bg);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, this.width, this.height);
    const step = Math.max(28, Math.round(Math.min(this.width, this.height) / 12));
    ctx.save();
    ctx.strokeStyle = rgba(mixHex(p.colors[1], p.colors[0], 0.25), 0.085);
    ctx.lineWidth = 1.2;
    for (let x = step; x < this.width; x += step) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, this.height);
      ctx.stroke();
    }
    for (let y = step; y < this.height; y += step) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(this.width, y);
      ctx.stroke();
    }
    for (const star of this.stars) {
      ctx.fillStyle = rgba(p.colors[1], star.a);
      ctx.beginPath();
      ctx.arc(star.x, star.y, star.r, 0, Math.PI * 2);
      ctx.fill();
    }
    const vignette = ctx.createRadialGradient(cx, cy, Math.min(this.width, this.height) * 0.15, cx, cy, radius);
    vignette.addColorStop(0, "rgba(0,0,0,0)");
    vignette.addColorStop(1, rgba(p.bg, 0.55));
    ctx.fillStyle = vignette;
    ctx.fillRect(0, 0, this.width, this.height);
    ctx.restore();
  }

  draw(ctx: CanvasRenderingContext2D): void {
    ctx.save();
    ctx.clearRect(0, 0, this.width, this.height);
    this.drawBackground(ctx);
    ctx.save();
    this.scene.draw(ctx);
    ctx.restore();
    ctx.restore();
  }
}

export function renderStaticRetentionFrame(
  canvas: HTMLCanvasElement,
  options: LiveSimulatorOptions,
  warmupFrames = 16,
  fps = 30,
): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const sim = new RetentionLiveSimulator(options);
  for (let i = 0; i < Math.max(0, warmupFrames); i += 1) sim.step(1 / Math.max(1, fps));
  ctx.save();
  ctx.setTransform(canvas.width / sim.width, 0, 0, canvas.height / sim.height, 0, 0);
  sim.draw(ctx);
  ctx.restore();
}
