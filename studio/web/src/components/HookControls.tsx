import type { StudioConfig } from "../types";
import { safeNum } from "../utils/configNorm";

interface Props {
  mode: "wizard" | "editor";
  value: Partial<StudioConfig>;
  fallback?: StudioConfig;
  fonts?: string[];
  sampleText?: string;
  onSampleTextChange?: (text: string) => void;
  onChange: (patch: Partial<StudioConfig>) => void;
  compact?: boolean;
}

const DEFAULT_FONTS = ["Montserrat ExtraBold", "Arial", "Impact", "Segoe UI", "Verdana"];

export function HookControls({
  mode,
  value,
  fallback,
  fonts = DEFAULT_FONTS,
  sampleText,
  onSampleTextChange,
  onChange,
  compact = false,
}: Props) {
  const get = <K extends keyof StudioConfig>(k: K, def: StudioConfig[K]): StudioConfig[K] =>
    (value[k] !== undefined ? value[k] : fallback?.[k] !== undefined ? fallback[k] : def) as StudioConfig[K];

  const enabled = Boolean(get("hook_enabled", false));
  const hookText = String(get("hook_text", "") ?? "");
  const fontSize = Math.max(28, Math.min(110, Math.round(safeNum(get("hook_font_size", 58), 58))));
  const fontName = String(get("hook_font_name", "Montserrat ExtraBold") || "Montserrat ExtraBold");
  const textColor = String(get("hook_text_color", "#FFFFFF") || "#FFFFFF");
  const bgStyle = (get("hook_bg_style", "dark_box") || "dark_box") as
    | "none"
    | "dark_box"
    | "light_box"
    | "accent_box";
  const bgOpacity = Math.max(0, Math.min(1, safeNum(get("hook_bg_opacity", 0.75), 0.75)));
  const outlineWidth = Math.max(0, Math.min(8, Math.round(safeNum(get("hook_outline_width", 3), 3))));
  const durationSec = Math.max(1.5, Math.min(10, safeNum(get("hook_duration_sec", 3.5), 3.5)));
  const maxWidthPct = Math.max(50, Math.min(96, Math.round(safeNum(get("hook_max_width_pct", 84), 84))));
  const hookUppercase = Boolean(get("hook_uppercase", false));
  const xPct = Math.max(10, Math.min(90, safeNum(get("hook_x_pct", 50), 50)));
  const yPct = Math.max(8, Math.min(88, safeNum(get("hook_y_pct", 20), 20)));
  const fontOptions = Array.isArray(fonts) && fonts.length > 0 ? fonts : DEFAULT_FONTS;

  return (
    <div
      className={`${
 compact ? "p-3" : "p-4"
 } rounded-xl bg-bg0 border border-line space-y-3`}
    >
      <div className="flex items-center justify-between gap-2">
        <label className="inline-flex items-center gap-2 text-[13px] font-medium text-text cursor-pointer">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => onChange({ hook_enabled: e.target.checked })}
            className="rounded accent-cta-hover"
          />
          Авто-хук (текст в начале клипа)
        </label>
        {enabled && (
          <button
            type="button"
            onClick={() => onChange({ hook_x_pct: 50 })}
            className="px-2 py-0.5 rounded bg-card hover:bg-raised border border-line text-[13px] text-text2 hover:text-text"
          >
            По центру
          </button>
        )}
      </div>

      {enabled && (
        <div className="space-y-3 pt-1 border-t border-line">
          {mode === "wizard" ? (
            <>
              <p className="text-[13px] text-text2 leading-snug">
                Локальный алгоритм сам выберет цепляющую фразу из речи в начале каждого клипа. Ниже можно заранее настроить вид и подвигать на превью.
              </p>
              <div>
                <label className="block text-[13px] text-text2 mb-1">
                  Текст для примера на превью
                </label>
                <input
                  type="text"
                  value={sampleText ?? ""}
                  onChange={(e) => onSampleTextChange?.(e.target.value)}
                  placeholder="Почему этот момент все пересматривают?"
                  className="w-full px-2.5 py-1.5 rounded-lg bg-bg1 border border-line text-[13px] text-text"
                />
              </div>
            </>
          ) : (
            <div>
              <label className="block text-[13px] text-text2 mb-1">
                Текст хука этого клипа
              </label>
              <input
                type="text"
                value={hookText}
                onChange={(e) => onChange({ hook_text: e.target.value, hook_enabled: true })}
                placeholder="Короткий цепляющий заголовок (3-7 слов)"
                className="w-full px-2.5 py-1.5 rounded-lg bg-bg1 border border-line text-[13px] text-text"
              />
            </div>
          )}

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[13px] text-text2 mb-1">Шрифт</label>
              <select
                value={fontName}
                onChange={(e) => onChange({ hook_font_name: e.target.value })}
                className="w-full px-2 py-1.5 rounded-lg bg-bg1 border border-line text-[13px] text-text"
              >
                {fontOptions.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-text2 mb-1">Стиль плашки</label>
              <select
                value={bgStyle}
                onChange={(e) =>
                  onChange({
                    hook_bg_style: e.target.value as StudioConfig["hook_bg_style"],
                  })
                }
                className="w-full px-2 py-1.5 rounded-lg bg-bg1 border border-line text-[13px] text-text"
              >
                <option value="none">Без фона</option>
                <option value="dark_box">Тёмная</option>
                <option value="light_box">Светлая</option>
                <option value="accent_box">Акцент</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Размер шрифта</span>
                <span className="tabular-nums text-text">{fontSize}px</span>
              </div>
              <input
                type="range"
                aria-label="Размер шрифта хука"
                min={28}
                max={110}
                step={2}
                value={fontSize}
                onChange={(e) => onChange({ hook_font_size: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Длительность</span>
                <span className="tabular-nums text-text">{durationSec.toFixed(1)} сек</span>
              </div>
              <input
                type="range"
                aria-label="Длительность показа хука"
                min={1.5}
                max={10}
                step={0.5}
                value={durationSec}
                onChange={(e) => onChange({ hook_duration_sec: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Прозрачность плашки</span>
                <span className="tabular-nums text-text">{Math.round(bgOpacity * 100)}%</span>
              </div>
              <input
                type="range"
                aria-label="Прозрачность плашки хука"
                min={0}
                max={1}
                step={0.05}
                value={bgOpacity}
                onChange={(e) => onChange({ hook_bg_opacity: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Обводка</span>
                <span className="tabular-nums text-text">{outlineWidth}px</span>
              </div>
              <input
                type="range"
                aria-label="Обводка текста хука"
                min={0}
                max={8}
                step={1}
                value={outlineWidth}
                onChange={(e) => onChange({ hook_outline_width: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Ширина блока</span>
                <span className="tabular-nums text-text">{maxWidthPct}%</span>
              </div>
              <input
                type="range"
                aria-label="Ширина блока хука"
                min={50}
                max={96}
                step={2}
                value={maxWidthPct}
                onChange={(e) => onChange({ hook_max_width_pct: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
            <div className="flex items-center justify-between gap-2 pt-2">
              <label className="inline-flex items-center gap-1.5 text-[13px] text-text2 cursor-pointer">
                <input
                  type="color"
                  value={textColor}
                  onChange={(e) => onChange({ hook_text_color: e.target.value })}
                  className="w-6 h-5 rounded bg-transparent border border-line-strong cursor-pointer"
                />
                Цвет
              </label>
              <label className="inline-flex items-center gap-1.5 text-[13px] text-text2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={hookUppercase}
                  onChange={(e) => onChange({ hook_uppercase: e.target.checked })}
                  className="rounded accent-cta-hover"
                />
                КАПС
              </label>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Позиция X</span>
                <span className="tabular-nums text-text">{Math.round(xPct)}%</span>
              </div>
              <input
                type="range"
                aria-label="Позиция хука по горизонтали"
                min={10}
                max={90}
                step={1}
                value={Math.round(xPct)}
                onChange={(e) => onChange({ hook_x_pct: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
            <div>
              <div className="flex justify-between text-[13px] text-text2 mb-0.5">
                <span>Позиция Y</span>
                <span className="tabular-nums text-text">{Math.round(yPct)}%</span>
              </div>
              <input
                type="range"
                aria-label="Позиция хука по вертикали"
                min={8}
                max={88}
                step={1}
                value={Math.round(yPct)}
                onChange={(e) => onChange({ hook_y_pct: Number(e.target.value) })}
                className="w-full accent-text"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
