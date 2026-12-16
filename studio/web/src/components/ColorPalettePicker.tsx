import React, { useEffect, useState } from "react";
import { Check } from "lucide-react";

export const SUBTITLE_COLOR_PRESETS = [
  { name: "Белый", hex: "#FFFFFF" },
  { name: "Жёлтый", hex: "#FFE24A" },
  { name: "Лайм", hex: "#4ADE80" },
  { name: "Голубой", hex: "#38BDF8" },
  { name: "Оранжевый", hex: "#FB923C" },
  { name: "Розовый", hex: "#F472B6" },
  { name: "Красный", hex: "#EF4444" },
  { name: "Фиолетовый", hex: "#A855F7" },
  { name: "Чёрный", hex: "#000000" },
];

function normalizeHex(raw: string): string | null {
  const value = raw.trim().replace(/^#/, "");
  if (/^[0-9a-fA-F]{3}$/.test(value)) {
    return `#${value.split("").map((c) => c + c).join("").toUpperCase()}`;
  }
  if (/^[0-9a-fA-F]{6}$/.test(value)) {
    return `#${value.toUpperCase()}`;
  }
  return null;
}

interface Props {
  label: string;
  value: string;
  onChange: (hex: string) => void;
  hint?: string;
}

export const ColorPalettePicker: React.FC<Props> = ({ label, value, onChange, hint }) => {
  const [text, setText] = useState(value || "#FFFFFF");
  const [invalid, setInvalid] = useState(false);
  const [focused, setFocused] = useState(false);

  useEffect(() => {
    // Пока пользователь печатает HEX, не перезаписываем draft значением из props:
    // иначе ввод «#FF5» превращается в «#FFFF55» и курсор прыгает.
    if (focused) return;
    setText(value || "#FFFFFF");
    setInvalid(false);
  }, [value, focused]);

  const apply = (raw: string) => {
    const hex = normalizeHex(raw);
    if (!hex) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setText(hex);
    onChange(hex);
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] text-[#A1A1AA]">{label}</span>
        <span className="text-[12.5px] text-[#9CA3AF] tabular-nums">{value || "—"}</span>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {SUBTITLE_COLOR_PRESETS.map((preset) => {
          const active = (value || "").toUpperCase() === preset.hex;
          return (
            <button
              key={preset.hex}
              type="button"
              title={preset.name}
              aria-label={`${label}: ${preset.name}`}
              onClick={() => apply(preset.hex)}
              className={`relative w-7 h-7 rounded-lg border transition-colors ${
                active ? "border-white/70" : "border-white/[0.14] hover:border-white/[0.35]"
              }`}
              style={{ backgroundColor: preset.hex }}
            >
              {active && (
                <Check
                  className="w-3.5 h-3.5 absolute inset-0 m-auto"
                  style={{ color: preset.hex === "#FFFFFF" || preset.hex === "#FFE24A" ? "#09090B" : "#FFFFFF" }}
                />
              )}
            </button>
          );
        })}
      </div>

      <div className="flex items-center gap-2">
        <input
          type="color"
          value={normalizeHex(value) || "#FFFFFF"}
          onChange={(e) => apply(e.target.value)}
          className="w-8 h-8 rounded-lg bg-transparent border border-white/[0.12] cursor-pointer"
          aria-label={`${label}: выбрать свой цвет`}
        />
        <input
          type="text"
          value={text}
          onFocus={() => setFocused(true)}
          onChange={(e) => {
            const raw = e.target.value;
            setText(raw);
            const hex = normalizeHex(raw);
            if (hex) {
              setInvalid(false);
              onChange(hex);
            } else {
              setInvalid(true);
            }
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              apply(text);
              e.currentTarget.blur();
            } else if (e.key === "Escape") {
              setText(value || "#FFFFFF");
              setInvalid(false);
              e.currentTarget.blur();
            }
          }}
          onBlur={() => {
            setFocused(false);
            const hex = normalizeHex(text);
            if (hex) {
              setText(hex);
              onChange(hex);
              setInvalid(false);
            } else {
              setText(value || "#FFFFFF");
              setInvalid(false);
            }
          }}
          aria-invalid={invalid}
          placeholder="#RRGGBB"
          className={`w-28 bg-[#09090B] border rounded-lg px-2.5 py-1.5 text-[12.5px] text-[#F4F4F5] tabular-nums ${
            invalid ? "border-[#E57373]/70" : "border-white/[0.12] focus:border-[#FAFAFA]"
          }`}
        />
        {hint && <span className="text-[12.5px] text-[#9CA3AF]">{hint}</span>}
      </div>
    </div>
  );
};
