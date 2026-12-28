import React from "react";
import { Plus, Trash2 } from "lucide-react";
import type { HyperframesOverlayEvent } from "../types";

interface Props {
  events: HyperframesOverlayEvent[];
  duration: number;
  disabled?: boolean;
  onChange: (next: HyperframesOverlayEvent[]) => void;
}

type EventType = HyperframesOverlayEvent["type"];

const EVENT_TYPES: Array<{ id: EventType; label: string }> = [
  { id: "counter_card", label: "Счётчик — накрутка числа (500 000 ₽, 94%, 12x)" },
  { id: "stat_card", label: "Карточка с числом/фактом" },
  { id: "list_card", label: "Мини-список из 2–3 пунктов" },
  { id: "compare_card", label: "Сравнение «Было → Стало» / A vs B" },
  { id: "chat_bubble", label: "Сообщение из чата стрима" },
  { id: "fact_badge", label: "Компактный верхний бейдж-факт" },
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

const seedForType = (
  type: EventType,
  prev: HyperframesOverlayEvent
): Partial<HyperframesOverlayEvent> => {
  if (type === "counter_card") {
    return {
      value: prev.value || "500 000 ₽",
      title: prev.title || "оборот",
      text: prev.text || "",
    };
  }
  if (type === "list_card") {
    const items = Array.isArray(prev.items) && prev.items.length >= 2
      ? prev.items.slice(0, 3)
      : ["Первый пункт", "Второй пункт", "Третий пункт"];
    return { title: prev.title || "Главное", items, text: "" };
  }
  if (type === "compare_card") {
    return {
      title: prev.title || "Было → Стало",
      left_title: prev.left_title || "Было",
      left_text: prev.left_text || "10 минут",
      right_title: prev.right_title || "Стало",
      right_text: prev.right_text || "40 секунд",
      text: "",
    };
  }
  if (type === "chat_bubble") {
    return { author: prev.author || "Чат", text: prev.text || "Мощный момент!", title: "" };
  }
  if (type === "fact_badge") {
    return { title: prev.title || "Факт", text: prev.text || "Короткий вывод" };
  }
  if (type === "stat_card") {
    return { value: prev.value || "99%", title: prev.title || "точность", text: prev.text || "" };
  }
  if (type === "callout") {
    return { title: prev.title || "Важно", text: prev.text || "" };
  }
  return { emoji: prev.emoji || "🔥", text: prev.text || "", title: prev.title || "" };
};

const inputCls =
  "w-full bg-bg1 border border-line rounded-lg px-2 py-1.5 text-[12.5px] text-text placeholder:text-text3 focus:border-accent focus:outline-none disabled:opacity-45";

/** Редактор AI-плашек HyperFrames: тайминги, типы, текст и позиция per-clip. */
export const HyperframesEventsEditor: React.FC<Props> = ({
  events,
  duration,
  disabled = false,
  onChange,
}) => {
  const safeDuration = Math.max(1, Math.round(num(duration, 30) * 10) / 10);
  const list = Array.isArray(events) ? events : [];

  const patchAt = (idx: number, patch: Partial<HyperframesOverlayEvent>) => {
    onChange(list.map((ev, i) => (i === idx ? { ...ev, ...patch, manual:true } : ev)));
  };

  const removeAt = (idx: number) => {
    onChange(list.filter((_, i) => i !== idx));
  };

  const addEvent = () => {
    if (list.length >= 20) return;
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
        manual:true, type: "counter_card",
        start_sec: Math.round(start * 10) / 10,
        duration_sec: Math.round(dur * 10) / 10,
        title: "оборот",
        value: "500 000 ₽",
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
          <div className="text-[13px] font-medium text-text">AI-плашки и акценты</div>
          <div className="text-[12px] text-text2 leading-snug">
            Тайминги — в секундах от начала клипа (0–{safeDuration.toFixed(1)} с). Изменения
            применятся после перерендера.
          </div>
        </div>
        <button
          type="button"
          disabled={disabled || list.length >= 20}
          onClick={addEvent}
          className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12px] text-text disabled:opacity-40"
          title={list.length >= 20 ? "Максимум 20 плашки на клип" : undefined}
        >
          <Plus className="w-3.5 h-3.5" />
          Добавить
        </button>
      </div>

      {list.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line-strong px-3 py-3 text-[12px] text-text2 leading-relaxed">
          AI-плашек пока нет. Включите «AI-плашки и акценты (Gemini Flash)» и перерендерите клип —
          сценарий сгенерируется по тексту, после чего плашки можно поправить здесь или удалить.
        </div>
      ) : (
        <div className="space-y-2">
          {list.map((ev, idx) => {
            const type = (ev.type || "stat_card") as EventType;
            const position = (ev.position || "top_left") as NonNullable<
              HyperframesOverlayEvent["position"]
            >;
            const items =
              Array.isArray(ev.items) && ev.items.length > 0 ? ev.items : ["", "", ""];
            const setItem = (itemIdx: number, value: string) => {
              const next = [items[0] || "", items[1] || "", items[2] || ""];
              next[itemIdx] = value;
              const cleaned = next.map((s) => s.trim()).filter(Boolean);
              patchAt(idx, { items: cleaned });
            };
            return (
              <div
                key={idx} data-layer={"ai"+idx}
                className="rounded-xl bg-bg0 border border-line p-3 space-y-2"
              >
                <div className="flex items-center gap-3 text-xs">
                  <button disabled={list.length>=20} onClick={()=>onChange([...list,{...ev,manual:true,y:60,x:50}])}>Дублировать</button>
                  <button onClick={()=>patchAt(idx,{hidden:!ev.hidden})}>{ev.hidden?"Показать":"Скрыть"}</button>
                  <input type="color" title="Контур" value={ev.accent||"#4da8ff"} onChange={e=>patchAt(idx,{accent:e.target.value})}/>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12.5px] font-medium text-text">
                    Плашка #{idx + 1}
                  </span>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => removeAt(idx)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-card hover:bg-raised border border-line text-[12px] text-text2 hover:text-danger disabled:opacity-40"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    Удалить
                  </button>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Тип</label>
                    <select
                      disabled={disabled}
                      value={type}
                      onChange={(e) => {
                        const nextType = e.target.value as EventType;
                        patchAt(idx, {
                          type: nextType,
                          ...seedForType(nextType, ev),
                        });
                      }}
                      className={inputCls}
                    >
                      {EVENT_TYPES.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Позиция</label>
                    <select
                      disabled={disabled}
                      value={position}
                      onChange={(e) =>
                        patchAt(idx, {
                          x:undefined, y:undefined, position: e.target.value as HyperframesOverlayEvent["position"],
                        })
                      }
                      className={inputCls}
                    >
                      {POSITIONS.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Начало, сек</label>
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
                      className={`${inputCls} tabular-nums`}
                    />
                  </div>
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Длительность, сек</label>
                    <input
                      type="number"
                      disabled={disabled}
                      min={0.8}
                      max={6}
                      step={0.1}
                      value={num(ev.duration_sec, 2.6)}
                      onChange={(e) =>
                        patchAt(idx, {
                          duration_sec: Math.max(0.8, Math.min(6, num(e.target.value, 2.6))),
                        })
                      }
                      className={`${inputCls} tabular-nums`}
                    />
                  </div>
                </div>

                {(type === "stat_card" || type === "counter_card") && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">
                        {type === "counter_card"
                          ? "Целевое значение (накрутится от 0)"
                          : "Крупное значение (цифра/факт)"}
                      </label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={24}
                        value={ev.value ?? ""}
                        onChange={(e) => patchAt(idx, { value: e.target.value })}
                        placeholder={type === "counter_card" ? "500 000 ₽" : "99%"}
                        className={`${inputCls} tabular-nums`}
                      />
                    </div>
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">Короткая подпись</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={56}
                        value={ev.title ?? ""}
                        onChange={(e) => patchAt(idx, { title: e.target.value })}
                        placeholder={type === "counter_card" ? "оборот" : "точность"}
                        className={inputCls}
                      />
                    </div>
                  </div>
                )}

                {type === "list_card" && (
                  <div className="space-y-2">
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">Заголовок (необязательно)</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={56}
                        value={ev.title ?? ""}
                        onChange={(e) => patchAt(idx, { title: e.target.value })}
                        placeholder="Три причины"
                        className={inputCls}
                      />
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                      {[0, 1, 2].map((itemIdx) => (
                        <div key={itemIdx}>
                          <label className="block text-[12px] text-text2 mb-1">
                            Пункт {itemIdx + 1}
                          </label>
                          <input
                            type="text"
                            disabled={disabled}
                            maxLength={64}
                            value={items[itemIdx] ?? ""}
                            onChange={(e) => setItem(itemIdx, e.target.value)}
                            placeholder={itemIdx === 2 ? "Необязательно" : `Пункт ${itemIdx + 1}`}
                            className={inputCls}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {type === "compare_card" && (
                  <div className="space-y-2">
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">Заголовок (необязательно)</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={56}
                        value={ev.title ?? ""}
                        onChange={(e) => patchAt(idx, { title: e.target.value })}
                        placeholder="Было → Стало"
                        className={inputCls}
                      />
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      <div className="rounded-lg border border-line bg-bg1/50 p-2 space-y-2">
                        <div>
                          <label className="block text-[12px] text-text2 mb-1">Левая колонка</label>
                          <input
                            type="text"
                            disabled={disabled}
                            maxLength={28}
                            value={ev.left_title ?? "Было"}
                            onChange={(e) => patchAt(idx, { left_title: e.target.value })}
                            placeholder="Было"
                            className={inputCls}
                          />
                        </div>
                        <input
                          type="text"
                          disabled={disabled}
                          maxLength={84}
                          value={ev.left_text ?? ""}
                          onChange={(e) => patchAt(idx, { left_text: e.target.value })}
                          placeholder="10 минут"
                          aria-label="Текст левой колонки"
                          className={inputCls}
                        />
                      </div>
                      <div className="rounded-lg border border-line bg-bg1/50 p-2 space-y-2">
                        <div>
                          <label className="block text-[12px] text-text2 mb-1">Правая колонка</label>
                          <input
                            type="text"
                            disabled={disabled}
                            maxLength={28}
                            value={ev.right_title ?? "Стало"}
                            onChange={(e) => patchAt(idx, { right_title: e.target.value })}
                            placeholder="Стало"
                            className={inputCls}
                          />
                        </div>
                        <input
                          type="text"
                          disabled={disabled}
                          maxLength={84}
                          value={ev.right_text ?? ""}
                          onChange={(e) => patchAt(idx, { right_text: e.target.value })}
                          placeholder="40 секунд"
                          aria-label="Текст правой колонки"
                          className={inputCls}
                        />
                      </div>
                    </div>
                  </div>
                )}

                {type === "chat_bubble" && (
                  <div className="grid grid-cols-1 sm:grid-cols-[150px_minmax(0,1fr)] gap-2">
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">Ник из чата</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={28}
                        value={ev.author ?? ""}
                        onChange={(e) => patchAt(idx, { author: e.target.value })}
                        placeholder="Чат"
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className="block text-[12px] text-text2 mb-1">Сообщение</label>
                      <input
                        type="text"
                        disabled={disabled}
                        maxLength={110}
                        value={ev.text ?? ""}
                        onChange={(e) => patchAt(idx, { text: e.target.value })}
                        placeholder="Мощный момент!"
                        className={inputCls}
                      />
                    </div>
                  </div>
                )}

                {type === "callout" && (
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Заголовок</label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={60}
                      value={ev.title ?? ""}
                      onChange={(e) => patchAt(idx, { title: e.target.value })}
                      placeholder="Важно"
                      className={inputCls}
                    />
                  </div>
                )}

                {type === "fact_badge" && (
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Короткий факт / вывод</label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={60}
                      value={ev.title ?? ""}
                      onChange={(e) => patchAt(idx, { title: e.target.value })}
                      placeholder="Факт"
                      className={inputCls}
                    />
                  </div>
                )}

                {type === "emoji_pop" && (
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">Эмодзи</label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={12}
                      value={ev.emoji ?? ""}
                      onChange={(e) => patchAt(idx, { emoji: e.target.value })}
                      placeholder="Например: огонь"
                      className={inputCls}
                    />
                  </div>
                )}

                {type !== "chat_bubble" && type !== "list_card" && (
                  <div>
                    <label className="block text-[12px] text-text2 mb-1">
                      {type === "callout"
                        ? "Текст цитаты"
                        : type === "compare_card"
                          ? "Подпись под сравнением (необязательно)"
                          : "Дополнительный текст"}
                    </label>
                    <input
                      type="text"
                      disabled={disabled}
                      maxLength={120}
                      value={ev.text ?? ""}
                      onChange={(e) => patchAt(idx, { text: e.target.value })}
                      placeholder={
                        type === "counter_card"
                          ? "за первый месяц"
                          : type === "fact_badge"
                            ? "Короткое пояснение"
                            : "Короткий текст плашки"
                      }
                      className={inputCls}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
