import React, { useEffect, useRef, useState } from "react";
import { Copy, Eye, EyeOff, Plus, Trash2 } from "lucide-react";
import type { StudioConfig, TextLayer, ClipWord } from "../types";

type Patch = (value: Partial<StudioConfig>) => void;
export const clamp = (n: number, min: number, max: number) => Math.max(min, Math.min(max, n));
export const round = (n: number) => Math.round(n * 100) / 100;

export function useHistory<T>(value: T, enabled: boolean, restore: (v: T) => void) {
  const stack = useRef<T[]>([]);
  const index = useRef(-1);
  const grouping = useRef(false);
  const moving = useRef(false);
  const [, refresh] = useState(0);
  useEffect(() => {
    const begin = () => {
      moving.current = true;
      grouping.current = false;
    };
    const end = () => {
      moving.current = false;
      grouping.current = false;
    };
    window.addEventListener("pointerdown", begin, true);
    window.addEventListener("pointerup", end, true);
    window.addEventListener("pointercancel", end, true);
    return () => {
      window.removeEventListener("pointerdown", begin, true);
      window.removeEventListener("pointerup", end, true);
      window.removeEventListener("pointercancel", end, true);
    };
  }, []);
  useEffect(() => {
    if (!enabled) {
      index.current = -1;
      stack.current = [];
      return;
    }
    const current = stack.current[index.current];
    if (current && Object.keys(value as object).every((k) => current[k as keyof T] === value[k as keyof T]))
      return;
    if (!grouping.current || index.current < 0) index.current++;
    stack.current.splice(index.current, Infinity, value);
    if (stack.current.length > 80) {
      stack.current.shift();
      index.current--;
    }
    grouping.current = moving.current;
    refresh((n) => n + 1);
  }, [value, enabled]);
  const step = (delta: number) => {
    const next = index.current + delta;
    if (!stack.current[next]) return;
    grouping.current = false;
    index.current = next;
    restore(stack.current[next]);
    refresh((n) => n + 1);
  };
  return { step, undo: index.current > 0, redo: index.current < stack.current.length - 1 };
}

export function Timeline({
  cfg,
  patch,
  start,
  end,
  min,
  max,
  time,
  seek,
  trim,
  words,
  frames,
  select,
  word,
}: {
  cfg: StudioConfig;
  patch: Patch;
  start: number;
  end: number;
  min: number;
  max: number;
  time: number;
  seek: (t: number) => void;
  trim: (edge: string, t: number) => void;
  words: ClipWord[];
  frames: string[];
  select: (id: string) => void;
  word: (index: number) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const drag = useRef<((dx: number) => void) | null>(null);
  const span = Math.max(0.1, max - min),
    duration = end - start;
  const pct = (t: number) => (100 * (t - min)) / span + "%";
  const box = (t: number, d: number) => ({ left: pct(t), width: (100 * d) / span + "%" });
  const events = cfg.hf_overlay_events || [],
    titles = cfg.text_layers || [];
  const begin = (e: React.PointerEvent, move: (dx: number) => void) => {
    e.stopPropagation();
    e.preventDefault();
    const el = ref.current!,
      factor = span / el.getBoundingClientRect().width,
      x = e.clientX;
    el.setPointerCapture(e.pointerId);
    drag.current = (clientX) => move((clientX - x) * factor);
  };
  const blocks = (kind: "ai" | "title") =>
    (kind === "ai" ? events : titles).map((v, i) => {
      const a = v.start_sec,
        b = Math.min(duration, a + v.duration_sec),
        id = kind + i;
      if (a >= duration) return null;
      const label = "value" in v ? v.value || v.title : v.text;
      return (
        <button
          key={i}
          className="cut-block"
          style={{ ...box(start + a, b - a), opacity: v.hidden ? 0.35 : 1 }}
          title={(label || id) + " · " + a.toFixed(2) + " с · Потяните края для подрезки"}
          onPointerDown={(e) => {
            const side = (e.target as HTMLElement).dataset.edge;
            select(id);
            seek(start + a);
            begin(e, (dx) => {
              const left = round(
                side === "l"
                  ? clamp(a + dx, kind === "ai" ? Math.max(0, b - 6) : 0, b - 0.8)
                  : side === "r"
                    ? a
                    : clamp(a + dx, 0, duration - (b - a)),
              );
              const len = round(
                side === "r"
                  ? clamp(b + dx - a, 0.8, Math.min(duration - a, kind === "ai" ? 6 : duration))
                  : side === "l"
                    ? Math.min(b - left, kind === "ai" ? 6 : duration)
                    : b - a,
              );
              const change = { start_sec: left, duration_sec: len };
              if (kind === "ai")
                patch({
                  hf_overlay_events: events.map((item, k) =>
                    k === i ? { ...item, ...change, manual: true } : item,
                  ),
                });
              else patch({ text_layers: titles.map((item, k) => (k === i ? { ...item, ...change } : item)) });
              seek(start + left + (side === "r" ? len - 0.05 : 0.02));
            });
          }}
        >
          <i data-edge="l" />
          {(b - a) / span > 0.09 ? label || "Акцент" : ""}
          <i data-edge="r" />
        </button>
      );
    });
  return (
    <div className="cut-timeline">
      <div className="cut-names">
        <span>Время</span>
        <span>Видео</span>
        <span>Слова</span>
        <span>Хук · AI</span>
        <span>Титры</span>
        <span>Баннер · звук</span>
      </div>
      <div
        ref={ref}
        className="cut-tracks"
        onPointerDown={(e) => {
          const x =
            ((e.clientX - e.currentTarget.getBoundingClientRect().left) /
              e.currentTarget.getBoundingClientRect().width) *
              span +
            min;
          seek(x);
          begin(e, (dx) => seek(x + dx));
        }}
        onPointerMove={(e) => drag.current?.(e.clientX)}
        onLostPointerCapture={() => (drag.current = null)}
      >
        <div>
          {Array.from({ length: 10 }, (_, i) => (
            <span key={i} style={{ left: i * 10 + "%" }}>
              {Math.round((min + (span * i) / 10) * 10) / 10}
            </span>
          ))}
        </div>
        <div>
          {frames.map((src, i) => (
            <img src={src} key={i} draggable={false} />
          ))}
          <div className="cut-region" style={box(start, duration)}>
            {["left", "right"].map((edge) => (
              <button
                key={edge}
                aria-label={edge === "left" ? "Начало клипа" : "Конец клипа"}
                className={edge}
                onPointerDown={(e) =>
                  begin(e, (dx) => trim(edge, round((edge === "left" ? start : end) + dx)))
                }
              />
            ))}
          </div>
        </div>
        <div>
          {words.map((w, i) =>
            w.start >= max || w.end <= min ? null : (
              <button
                key={i}
                title={w.word}
                style={{
                  ...box(Math.max(min, w.start), Math.min(w.end, max) - Math.max(min, w.start)),
                  opacity: w.hidden || w.start < start || w.start >= end ? 0.35 : 1,
                }}
                onPointerDown={(e) => {
                  e.stopPropagation();
                  word(i);
                  seek(w.start);
                }}
                aria-label={w.word}
                className={w.start <= time && time < w.end ? "spoken" : ""}
              />
            ),
          )}
        </div>
        <div>
          {cfg.hook_enabled && (
            <button
              style={box(start, Math.min(duration, cfg.hook_duration_sec || 3.5))}
              onPointerDown={(e) => {
                e.stopPropagation();
                seek(start);
                select("hook");
              }}
            >
              Хук
            </button>
          )}
          {blocks("ai")}
        </div>
        <div>{blocks("title")}</div>
        <div>
          {cfg.music_file && (
            <button
              style={box(start, duration)}
              onPointerDown={(e) => {
                e.stopPropagation();
                select("sound");
              }}
            >
              {cfg.music_file}
            </button>
          )}
          {cfg.banner_file && (
            <button
              style={{
                ...box(
                  start + (cfg.banner_mode === "timed" ? (cfg.banner_pause_at_sec ?? 0) : 0),
                  cfg.banner_mode === "timed" ? 1 : duration,
                ),
                height: "50%",
                background: "#926739",
              }}
              onPointerDown={(e) => {
                e.stopPropagation();
                select("banner");
              }}
              title={cfg.banner_file}
            />
          )}
        </div>
        {time >= min && time <= max && <b style={{ left: pct(time) }} />}
      </div>
    </div>
  );
}

export function Layers({
  cfg,
  patch,
  duration,
  at,
  select,
  fonts,
}: {
  cfg: StudioConfig;
  patch: Patch;
  duration: number;
  at: number;
  select: (id: string) => void;
  fonts: string[];
}) {
  const layers = cfg.text_layers || [];
  const add = (copy?: TextLayer) => {
    const next = copy
      ? { ...copy, y: (copy.y + 8) % 95 }
      : {
          text: "Новый титр",
          x: 50,
          y: 50,
          start_sec: clamp(at, 0, duration - 1),
          duration_sec: 3,
          size: 72,
          color: "#ffffff",
          font: "Arial",
          background: "#101722",
          opacity: 0.8,
        };
    patch({ text_layers: [...layers, next] });
    select("title" + layers.length);
  };
  return (
    <>
      <button className="ui-btn ui-btn-secondary" disabled={layers.length >= 24} onClick={() => add()}>
        <Plus size={16} />
        Добавить титр
      </button>
      {layers.map((l, i) => {
        const update = (v: Partial<TextLayer>) =>
          patch({ text_layers: layers.map((item, k) => (k === i ? { ...item, ...v } : item)) });
        return (
          <section key={i} data-layer={"title" + i} className="cut-layer">
            <div className="flex items-center gap-3">
              <strong>Титр {i + 1}</strong>
              <button title="Видимость" onClick={() => update({ hidden: !l.hidden })}>
                {l.hidden ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
              <button title="Дублировать" disabled={layers.length >= 24} onClick={() => add(l)}>
                <Copy size={16} />
              </button>
              <button
                title="Удалить"
                onClick={() => patch({ text_layers: layers.filter((_, k) => k !== i) })}
              >
                <Trash2 size={16} />
              </button>
              <input
                type="color"
                title="Текст"
                value={l.color}
                onChange={(e) => update({ color: e.target.value })}
              />
              <input
                type="color"
                title="Подложка"
                value={l.background}
                onChange={(e) => update({ background: e.target.value })}
              />
            </div>
            <input
              className="w-full"
              maxLength={200}
              value={l.text}
              onChange={(e) => update({ text: e.target.value })}
            />
            <select value={l.font} onChange={(e) => update({ font: e.target.value })}>
              {[...new Set(["Arial", ...fonts])].map((f) => (
                <option key={f}>{f}</option>
              ))}
            </select>
            <div className="grid grid-cols-3 gap-2">
              {(
                [
                  ["x", "X, %", 0, 100],
                  ["y", "Y, %", 0, 100],
                  ["size", "Размер", 24, 180],
                  ["start_sec", "Старт, с", 0, duration],
                  ["duration_sec", "Длина, с", 0.1, duration],
                  ["opacity", "Подложка", 0, 1],
                ] as const
              ).map(([k, name, min, max]) => (
                <label key={k}>
                  {name}
                  <input
                    type="number"
                    step={0.1}
                    value={l[k]}
                    min={min}
                    max={max}
                    onChange={(e) => update({ [k]: clamp(+e.target.value, min, max) })}
                  />
                </label>
              ))}
            </div>
          </section>
        );
      })}
    </>
  );
}
