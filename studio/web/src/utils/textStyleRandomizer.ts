import type { AssetsInfo, StudioConfig } from "../types";
import { EMPTY_RETENTION } from "./configNorm";

/**
 * Гармоничный генератор случайных стилей текста (зеркало core/style_randomizer.py).
 * Держим темы и шрифты синхронными с бэкендом, чтобы превью совпадало с рендером.
 */
export const TEXT_STYLE_FONTS = [
  "Montserrat ExtraBold",
  "Arial",
  "Impact",
  "Segoe UI",
  "Verdana",
] as const;

interface TextStyleTheme {
  name: string;
  text: string;
  accentName: string;
  accent: string;
  outline: string;
}

export const TEXT_STYLE_THEMES: readonly TextStyleTheme[] = [
  { name: "Классика", text: "#FFFFFF", accentName: "Жёлтый", accent: "#FFE24A", outline: "#101014" },
  { name: "Небо", text: "#F8FAFC", accentName: "Голубой", accent: "#3DC8FF", outline: "#08111F" },
  { name: "Мята", text: "#FFFFFF", accentName: "Зелёный", accent: "#6BFF8C", outline: "#071A10" },
  { name: "Коралл", text: "#FFF7F7", accentName: "Розовый", accent: "#FF5C8A", outline: "#1B0A10" },
  { name: "Закат", text: "#FFFFFF", accentName: "Оранжевый", accent: "#FF8A3D", outline: "#1A0D05" },
  { name: "Лимон", text: "#FFFDF5", accentName: "Жёлтый", accent: "#FFE24A", outline: "#14120A" },
  { name: "Лёд", text: "#F8FAFC", accentName: "Голубой", accent: "#7DD3FC", outline: "#0B1220" },
  { name: "Изумруд", text: "#F8FFFB", accentName: "Зелёный", accent: "#5EEAD4", outline: "#05201C" },
  { name: "Роза", text: "#FFF7FA", accentName: "Розовый", accent: "#F9A8D4", outline: "#260B18" },
  { name: "Апельсин", text: "#FFFBF5", accentName: "Оранжевый", accent: "#FDBA74", outline: "#221004" },
];

const SUBTITLE_POSITIONS = [62, 66, 70, 74, 78, 82] as const;
const SUBTITLE_SIZES = [78, 80, 82, 84, 86, 88, 90, 92, 94, 96, 98, 100, 102, 104, 106, 108, 110, 112, 114, 116] as const;
const WEBCAM_REGIONS: ReadonlyArray<[number, number, number, number]> = [
  [0.69, 0.66, 0.3, 0.33],
  [0.01, 0.66, 0.3, 0.33],
  [0.69, 0.01, 0.3, 0.33],
  [0.01, 0.01, 0.3, 0.33],
];
const FALLBACK_RETENTION_PRESETS = ["ring_escape", "duplicator_traps"];

export type TextStylePatch = Pick<
  StudioConfig,
  | "sub_font"
  | "sub_color"
  | "sub_accent"
  | "sub_accent_color"
  | "sub_outline_color"
  | "sub_outline_enabled"
  | "sub_highlight_enabled"
  | "subtitle_y_pct"
  | "sub_size"
>;

function pick<T>(items: readonly T[]): T {
  return items[Math.floor(Math.random() * items.length)] as T;
}

function styleSignature(style: Partial<StudioConfig>): string {
  return JSON.stringify([
    style.sub_font,
    style.sub_color,
    style.sub_accent,
    style.sub_accent_color,
    style.sub_outline_color,
    style.sub_outline_enabled,
    style.sub_highlight_enabled,
    style.subtitle_y_pct,
    style.sub_size,
  ]);
}

export function randomTextStyle(
  avoid?: Partial<StudioConfig> | null,
  fonts?: readonly string[] | null
): TextStylePatch {
  const fontPool = (fonts && fonts.length > 0 ? fonts : TEXT_STYLE_FONTS).filter(Boolean);
  const avoidSig = avoid ? styleSignature(avoid) : "";
  let out: TextStylePatch | null = null;
  for (let attempt = 0; attempt < 30; attempt += 1) {
    const theme = pick(TEXT_STYLE_THEMES);
    out = {
      sub_font: pick(fontPool),
      sub_color: theme.text,
      sub_accent: theme.accentName,
      sub_accent_color: theme.accent,
      sub_outline_color: theme.outline,
      sub_outline_enabled: Math.random() >= 0.12,
      sub_highlight_enabled: Math.random() >= 0.18,
      subtitle_y_pct: pick(SUBTITLE_POSITIONS),
      sub_size: pick(SUBTITLE_SIZES),
    };
    if (!avoid || styleSignature(out) !== avoidSig) return out;
  }
  // Гарантированный выход из совпадения: меняем шрифт и размер.
  const fallbackTheme = TEXT_STYLE_THEMES[0];
  const currentFont = out?.sub_font || TEXT_STYLE_FONTS[0];
  const nextFont = fontPool[(fontPool.indexOf(currentFont) + 1) % fontPool.length] || TEXT_STYLE_FONTS[1];
  return {
    ...(out || {}),
    sub_font: nextFont,
    sub_color: out?.sub_color || fallbackTheme.text,
    sub_accent: out?.sub_accent || fallbackTheme.accentName,
    sub_accent_color: out?.sub_accent_color || fallbackTheme.accent,
    sub_outline_color: out?.sub_outline_color || fallbackTheme.outline,
    sub_outline_enabled: out?.sub_outline_enabled ?? true,
    sub_highlight_enabled: out?.sub_highlight_enabled ?? true,
    subtitle_y_pct: out?.subtitle_y_pct ?? 74,
    sub_size: out?.sub_size === 116 ? 114 : 116,
  };
}

export function randomTextStyleSequence(
  count: number,
  fonts?: readonly string[] | null
): TextStylePatch[] {
  const n = Math.max(0, Math.floor(Number(count) || 0));
  const out: TextStylePatch[] = [];
  for (let i = 0; i < n; i += 1) {
    out.push(randomTextStyle(out[out.length - 1] || null, fonts));
  }
  return out;
}

export interface RandomPresetOptions {
  sourceMode?: string | null;
  assets?: AssetsInfo | null;
  current?: Partial<StudioConfig> | null;
  fonts?: readonly string[] | null;
}

/** Случайный пресет: стиль текста, залипалка, режим кадра, позиция вебки, cam_top. */
export function randomFullPresetPatch(opts: RandomPresetOptions = {}): Partial<StudioConfig> {
  const sourceMode = String(opts.sourceMode || opts.current?.source_mode || "video");
  const current = opts.current || {};
  const fonts =
    opts.fonts ||
    (Array.isArray(opts.assets?.fonts) && opts.assets!.fonts.length > 0
      ? opts.assets!.fonts
      : TEXT_STYLE_FONTS);
  const style = randomTextStyle(current, fonts);

  const modePool: StudioConfig["crop_mode"][] =
    sourceMode === "movies"
      ? ["blur", "center", "auto"]
      : ["auto", "blur", "center", "split", "full_retention", "webcam_retention", "webcam_blur"];
  let cropMode = pick(modePool);
  if (cropMode === current.crop_mode && modePool.length > 1) {
    cropMode = modePool[(modePool.indexOf(cropMode) + 1) % modePool.length];
  }

  const patch: Partial<StudioConfig> = {
    ...style,
    crop_mode: cropMode,
    cam_top: Math.random() >= 0.5,
    cam_pct: Math.round(28 + Math.random() * 17),
    webcam_region: pick(WEBCAM_REGIONS),
    webcam_locked: true,
    retention_random_start: Math.random() < 0.35,
  };

  // split — это «Вебка + экран», а не режим залипалки: снизу там должен быть экран/игра.
  if (cropMode === "full_retention" || cropMode === "webcam_retention") {
    const presetIds = (opts.assets?.retention_presets || [])
      .map((p) => p.id)
      .filter(Boolean);
    const pool = presetIds.length > 0 ? presetIds : FALLBACK_RETENTION_PRESETS;
    const preset = pick(pool);
    patch.retention_enabled = true;
    patch.retention_preset = preset;
    patch.retention_videos = [preset];
    patch.retention_video = "";
  } else {
    patch.retention_enabled = false;
    patch.retention_preset = EMPTY_RETENTION.retention_preset;
    patch.retention_videos = EMPTY_RETENTION.retention_videos;
    patch.retention_video = EMPTY_RETENTION.retention_video;
  }
  return patch;
}
