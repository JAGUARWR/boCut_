export type ScreenRegion = [number, number, number, number];

export const SCREEN_REGION_MIN = 0.15;
const DEFAULT_FOCUS: ScreenRegion = [0.14, 0.05, 0.72, 0.9];

const clampNum = (value: number, lo: number, hi: number): number =>
  Math.max(lo, Math.min(hi, Number.isFinite(value) ? value : lo));
const round4 = (value: number): number => Math.round(value * 10000) / 10000;

/** Клампит screen_region в границы кадра; некорректное значение -> null (авто-центр). */
export function clampScreenRegion(raw: unknown): ScreenRegion | null {
  if (!Array.isArray(raw) || raw.length !== 4) return null;
  const nums = raw.map((v) => Number(v));
  if (nums.some((v) => !Number.isFinite(v))) return null;
  const x = clampNum(nums[0], 0, 1);
  const y = clampNum(nums[1], 0, 1);
  const w = clampNum(nums[2], 0, 1 - x);
  const h = clampNum(nums[3], 0, 1 - y);
  if (w < 0.02 || h < 0.02) return null;
  return [round4(x), round4(y), round4(w), round4(h)];
}

/** Регион для отображения рамки: авто-центр показываем как центральный фокус 72×90%. */
export function displayScreenRegion(raw: unknown): ScreenRegion {
  return clampScreenRegion(raw) ?? ([...DEFAULT_FOCUS] as ScreenRegion);
}

/** База для пресетов: при авто-центре берём выразительный центр 72×90%. */
function presetBase(raw: unknown): ScreenRegion {
  const region = clampScreenRegion(raw);
  if (!region || (region[2] >= 0.99 && region[3] >= 0.99)) {
    return [...DEFAULT_FOCUS] as ScreenRegion;
  }
  return region;
}

export function centerScreenRegion(raw: unknown): ScreenRegion {
  const [x0, y0, w0, h0] = presetBase(raw);
  void x0;
  void y0;
  const w = clampNum(w0, SCREEN_REGION_MIN, 1);
  const h = clampNum(h0, SCREEN_REGION_MIN, 1);
  return [round4((1 - w) / 2), round4((1 - h) / 2), round4(w), round4(h)];
}

export function leftScreenRegion(raw: unknown): ScreenRegion {
  const [, y0, w0, h0] = presetBase(raw);
  void y0;
  const w = clampNum(w0, SCREEN_REGION_MIN, 1);
  const h = clampNum(h0, SCREEN_REGION_MIN, 1);
  return [0, round4((1 - h) / 2), round4(w), round4(h)];
}

export function rightScreenRegion(raw: unknown): ScreenRegion {
  const [, , w0, h0] = presetBase(raw);
  const w = clampNum(w0, SCREEN_REGION_MIN, 1);
  const h = clampNum(h0, SCREEN_REGION_MIN, 1);
  return [round4(1 - w), round4((1 - h) / 2), round4(w), round4(h)];
}

/** Меняет масштаб области (40..100%) вокруг её текущего центра. */
export function zoomScreenRegion(raw: unknown, zoomPct: number): ScreenRegion {
  const eff = displayScreenRegion(raw);
  const targetW = clampNum(Number(zoomPct) / 100, 0.25, 1);
  const aspect = eff[2] > 0.01 ? eff[3] / eff[2] : 1.25;
  let w = targetW;
  let h = w * aspect;
  if (h > 1) {
    h = 1;
    w = h / aspect;
  }
  w = clampNum(w, SCREEN_REGION_MIN, 1);
  h = clampNum(h, SCREEN_REGION_MIN, 1);
  const cx = eff[0] + eff[2] / 2;
  const cy = eff[1] + eff[3] / 2;
  const x = clampNum(cx - w / 2, 0, 1 - w);
  const y = clampNum(cy - h / 2, 0, 1 - h);
  return [round4(x), round4(y), round4(w), round4(h)];
}

/** Перемещение/ресайз из указателя в координатах кадра. */
export function moveScreenRegion(
  raw: unknown,
  dx: number,
  dy: number
): ScreenRegion {
  const [x, y, w, h] = displayScreenRegion(raw);
  return [
    round4(clampNum(x + dx, 0, 1 - w)),
    round4(clampNum(y + dy, 0, 1 - h)),
    round4(w),
    round4(h),
  ];
}

export type ScreenResizeCorner = "nw" | "ne" | "sw" | "se";

export function resizeScreenRegion(
  raw: unknown,
  corner: ScreenResizeCorner,
  dx: number,
  dy: number
): ScreenRegion {
  const [x, y, w, h] = displayScreenRegion(raw);
  if (corner === "se") {
    return clampScreenRegion([
      x,
      y,
      clampNum(w + dx, SCREEN_REGION_MIN, 1 - x),
      clampNum(h + dy, SCREEN_REGION_MIN, 1 - y),
    ]) ?? [x, y, w, h];
  }
  if (corner === "sw") {
    const nx = clampNum(x + dx, 0, x + w - SCREEN_REGION_MIN);
    const nw = x + w - nx;
    return clampScreenRegion([
      nx,
      y,
      nw,
      clampNum(h + dy, SCREEN_REGION_MIN, 1 - y),
    ]) ?? [x, y, w, h];
  }
  if (corner === "ne") {
    const ny = clampNum(y + dy, 0, y + h - SCREEN_REGION_MIN);
    const nh = y + h - ny;
    return clampScreenRegion([
      x,
      ny,
      clampNum(w + dx, SCREEN_REGION_MIN, 1 - x),
      nh,
    ]) ?? [x, y, w, h];
  }
  const nx = clampNum(x + dx, 0, x + w - SCREEN_REGION_MIN);
  const ny = clampNum(y + dy, 0, y + h - SCREEN_REGION_MIN);
  return clampScreenRegion([
    nx,
    ny,
    x + w - nx,
    y + h - ny,
  ]) ?? [x, y, w, h];
}
