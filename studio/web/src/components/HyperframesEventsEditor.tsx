import React from "react";
import { Plus, Trash2 } from "lucide-react";
import type { HyperframesOverlayEvent } from "../types";

interface Props {
  events: HyperframesOverlayEvent[];
  duration: number;
  disabled?: boolean;
  onChange: (next: HyperframesOverlayEvent[]) => void;
}

const EVENT_TYPES: Array<{ id: HyperframesOverlayEvent["type"]; label: string }> = [
  { id: "stat_card", label: "Карточка с цифрой/фактом" },
  { id: "callout", label: "Цитата / важный акцент" },
  { id: "emoji_pop", label: "Эмодзи-реакция" },
];

const POSITIONS: Array<{ id: NonNullable<HyperframesOverlayEvent["position"]>; label: string }> = [
  { id: "top_left", label: "Сверху слева" },
  { id: "top_right", label: "Сверху справа" },
  { id: "mid_left", label: "Посередине слева" },
  { id: "mid_right", label: "Посередине справа" },
];

const num = (value: unknown, fallback: number): number => {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
};

/** Редактор AI-плашек HyperFrames: тайминги, текст и позиция per-clip. */
export const HyperframesEventsEditor: React.FC<Props> = ({
  events,
  duration,
  disabled = false,
  onChange,
}) => {
  const safeDuration = Math.max(1, Math.round(num(duration, 30) * 10) / 10);
  const list = Array.isArray(events) ? events : [];

  const patchAt = (idx: number, patch: Partial<HyperframesOverlayEvent>) => {
    onChange(list.map((ev, i) => (i === idx ? { ...ev, ...patch } : ev)));
  };

  const removeAt = (idx: number) => {
    onChange(list.filter((_, i) => i !== idx));
  };

  const addEvent = () => {
    if (list.length >= 4) return;
    const lastEnd = list.reduce((acc, ev) => {
      const start = num(ev.start_sec, 0);
      const dur = num(ev.duration_sec, 2.5);
      return Math.max(acc, start + dur + 0.2);
    }, 3.5);
    const start = Math.min(Math.max(0, lastEnd), Math.max(0, safeDuration - 1.2));
    const dur = Math.min(2.8, Math.max(0.8, safeDuration - start));
    onChange([
      ...list,
      {
        type: "stat_card",
        start_sec: Math.round(start * 10) / 10,
        duration_sec: Math.round(dur * 10) / 10,
        title: "",
        value: "100%",
        text: "",
        emoji: "",
        position: "top_left",
      },
    ]);
  };

  return (
    <div className="space-y-2.5">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-[13px] font-medium text-[#F4F4F5]">AI-плашки и акценты</div>
          <div className="text-[12px] text-[#9CA3AF] leading-snug">
            Тайминги — в секундах от начала клипа (0–{safeDuration.toFixed(1)} с). Изменения
            применятся после перерендера.
          </div>
        </div>
        <button
          type="button"
          disabled={disabled || list.length >= 4}
          onClick={addEvent}
          className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12px] text-[#F4F4F5] disabled:opacity-40"
          title={list.length >= 4 ? "Максимум 4 плашки на клип" : undefined}
        >
          <Plus className="w-3.5 h-3.5" />
          Добавить
        </button>
      </div>

      {list.length === 0 ? (
        <div className="rounded-lg border border-dashed border-white/[0.1] px-3 py-3 text-[12px] text-[#9CA3AF] leading-relaxed">
          AI-плашек пока нет. Включите «AI-плашки и акценты (Gemini Flash)» и перерендерите клип —
          сценарий сгенерируется по тексту, после чего плашки можно поправить здесь или удалить.
        </div>
      ) : (
        <div className="space-y-2">
          {list.map((ev, idx) => {
            const type = (ev.type || "stat_card") as HyperframesOverlayEvent["type"];
            const position = (ev.position || "top_left") as NonNullable<
              HyperframesOverlayEvent["position"]
            >;
            return (
              <div
                key={idx}
                className="rounded-xl bg-[#09090B] border border-white/[0.08] p-3 space-y-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12.5px] font-medium text-[#E4E4E7]">
                    Плашка #{idx + 1}
                  </span>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => removeAt(idx)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12px] text-[#A1A1AA] hover:text-[#E57373] disabled:opacity-40"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    Удалить
                  </button>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Тип</label>
                    <select
                      disabled={disabled}
                      value={type}
                      onChange={(e) =>
                        patchAt(idx, {
                          type: e.target.value as HyperframesOverlayEvent["type"],
                        })
                      }
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                    >
                      {EVENT_TYPES.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Позиция</label>
                    <select
                      disabled={disabled}
                      value={position}
                      onChange={(e) =>
                        patchAt(idx, {
                          position: e.target.value as HyperframesOverlayEvent["position"],
                        })
                      }
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                    >
                      {POSITIONS.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Начало, сек</label>
                    <input
                      type="number"
                      disabled={disabled}
                      min={0}
                      max={Math.max(0, safeDuration - 0.4)}
                      step={0.1}
                      value={num(ev.start_sec, 0)}
                      onChange={(e) =>
                        patchAt(idx, {
                          start_sec: Math.max(0, Math.min(safeDuration - 0.4, num(e.target.value, 0))),
                        })
                      }
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6] tabular-nums"
                    />
                  </div>
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Длительность, сек</label>
                    <input
                      type="number"
                      disabled={disabled}
                      min={0.8}
                      max={4.5}
                      step={0.1}
                      value={num(ev.duration_sec, 2.6)}
                      onChange={(e) =>
                        patchAt(idx, {
                          duration_sec: Math.max(0.8, Math.min(4.5, num(e.target.value, 2.6))),
                        })
                      }
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6] tabular-nums"
                    />
                  </div>
                </div>

                {type === "stat_card" && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <div>
                      <label className="block text-[12px] text-[#9CA3AF] mb-1">
                        Крупное значение (цифра/факт)
                      </label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={24}
                        value={ev.value ?? ""}
                        onChange={(e) => patchAt(idx, { value: e.target.value })}
                        placeholder="99%"
                        className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                      />
                    </div>
                    <div>
                      <label className="block text-[12px] text-[#9CA3AF] mb-1">Подпись</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={48}
                        value={ev.title ?? ""}
                        onChange={(e) => patchAt(idx, { title: e.target.value })}
                        placeholder="точность"
                        className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                      />
                    </div>
                  </div>
                )}

                {type === "callout" && (
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Заголовок</label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={60}
                      value={ev.title ?? ""}
                      onChange={(e) => patchAt(idx, { title: e.target.value })}
                      placeholder="Важно"
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                    />
                  </div>
                )}

                {type === "emoji_pop" && (
                  <div>
                    <label className="block text-[12px] text-[#9CA3AF] mb-1">Эмодзи</label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={12}
                      value={ev.emoji ?? ""}
                      onChange={(e) => patchAt(idx, { emoji: e.target.value })}
                      placeholder="🔥"
                      className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                    />
                  </div>
                )}

                <div>
                  <label className="block text-[12px] text-[#9CA3AF] mb-1">
                    {type === "callout" ? "Текст цитаты" : "Дополнительный текст"}
                  </label>
                  <input
                    type="text"
                    disabled={disabled}
                    maxLength={120}
                    value={ev.text ?? ""}
                    onChange={(e) => patchAt(idx, { text: e.target.value })}
                    placeholder="Короткий текст плашки"
                    className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2 py-1.5 text-[12.5px] text-[#F3F4F6]"
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
