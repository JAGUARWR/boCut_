import React, { useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Crosshair, Maximize2, Monitor, RotateCcw } from "lucide-react";
import {
  centerScreenRegion,
  clampScreenRegion,
  displayScreenRegion,
  leftScreenRegion,
  moveScreenRegion,
  resizeScreenRegion,
  rightScreenRegion,
  zoomScreenRegion,
  type ScreenRegion,
  type ScreenResizeCorner,
} from "../utils/screenRegion";

interface Props {
  value: ScreenRegion | null | undefined;
  onChange: (next: ScreenRegion | null) => void;
  disabled?: boolean;
  className?: string;
  label?: string;
}

type DragState = {
  kind: "move" | "resize";
  corner?: ScreenResizeCorner;
  startX: number;
  startY: number;
  orig: ScreenRegion;
  rect: DOMRect;
};

/** Интерактивный выбор области нижнего экрана (игры/браузера) на кадре 16:9. */
export const ScreenFocusEditor: React.FC<Props> = ({
  value,
  onChange,
  disabled = false,
  className = "",
  label = "Фокус нижнего экрана",
}) => {
  const frameRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<DragState | null>(null);
  const [dragging, setDragging] = useState<"move" | "resize" | null>(null);
  const region = displayScreenRegion(value);
  const explicit = clampScreenRegion(value);
  const zoom = Math.max(40, Math.min(100, Math.round(region[2] * 100)));

  const emit = (next: ScreenRegion) => {
    onChange(clampScreenRegion(next) ?? next);
  };

  const startDrag = (
    e: React.PointerEvent,
    kind: "move" | "resize",
    corner?: ScreenResizeCorner
  ) => {
    if (disabled || !frameRef.current) return;
    e.stopPropagation();
    e.preventDefault();
    const rect = frameRef.current.getBoundingClientRect();
    dragRef.current = {
      kind,
      corner,
      startX: e.clientX,
      startY: e.clientY,
      orig: [...region] as ScreenRegion,
      rect,
    };
    setDragging(kind);
    try {
      frameRef.current.setPointerCapture(e.pointerId);
    } catch {
      /* ignore unsupported pointer capture */
    }
  };

  const onPointerMove = (e: React.PointerEvent) => {
    const drag = dragRef.current;
    if (!drag || drag.rect.width <= 0 || drag.rect.height <= 0) return;
    const dx = (e.clientX - drag.startX) / drag.rect.width;
    const dy = (e.clientY - drag.startY) / drag.rect.height;
    if (drag.kind === "move") {
      emit(moveScreenRegion(drag.orig, dx, dy));
    } else if (drag.corner) {
      emit(resizeScreenRegion(drag.orig, drag.corner, dx, dy));
    }
  };

  const stopDrag = (e?: React.PointerEvent) => {
    if (dragRef.current && e && frameRef.current) {
      try {
        frameRef.current.releasePointerCapture(e.pointerId);
      } catch {
        /* ignore */
      }
    }
    dragRef.current = null;
    setDragging(null);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return;
    const step = e.shiftKey ? 0.05 : 0.02;
    let next: ScreenRegion | null = null;
    if (e.key === "ArrowLeft") next = moveScreenRegion(region, -step, 0);
    else if (e.key === "ArrowRight") next = moveScreenRegion(region, step, 0);
    else if (e.key === "ArrowUp") next = moveScreenRegion(region, 0, -step);
    else if (e.key === "ArrowDown") next = moveScreenRegion(region, 0, step);
    else if (e.key === "Home") next = centerScreenRegion(region);
    if (next) {
      e.preventDefault();
      emit(next);
    }
  };

  const handleCorner = (e: React.PointerEvent, corner: ScreenResizeCorner) => {
    startDrag(e, "resize", corner);
  };

  const corners: Array<{ id: ScreenResizeCorner; cls: string; cursor: string }> = [
    { id: "nw", cls: "-left-1.5 -top-1.5", cursor: "cursor-nwse-resize" },
    { id: "ne", cls: "-right-1.5 -top-1.5", cursor: "cursor-nesw-resize" },
    { id: "sw", cls: "-left-1.5 -bottom-1.5", cursor: "cursor-nesw-resize" },
    { id: "se", cls: "-right-1.5 -bottom-1.5", cursor: "cursor-nwse-resize" },
  ];

  return (
    <div className={`rounded-xl bg-bg0 border border-line p-3 space-y-2.5 ${className}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 text-[13px] font-medium text-text">
            <Monitor className="w-3.5 h-3.5 text-accent shrink-0" />
            <span>{label}</span>
          </div>
          <p className="text-[12px] text-text3 leading-snug mt-0.5">
            Перетащите рамку по кадру или потяните за угол. Работает для игры, браузера и рабочего стола.
          </p>
        </div>
        <span className="shrink-0 text-[11.5px] px-2 py-0.5 rounded-md border border-line bg-card text-text2 tabular-nums">
          {explicit ? "Ручной фокус" : "Авто-центр"}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          disabled={disabled}
          onClick={() => emit(centerScreenRegion(region))}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12px] text-text2 hover:text-text transition-colors disabled:opacity-40"
          title="Поставить область по центру"
        >
          <Crosshair className="w-3 h-3" />
          По центру
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => emit(leftScreenRegion(region))}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12px] text-text2 hover:text-text transition-colors disabled:opacity-40"
          title="Сфокусироваться на левой части экрана"
        >
          <ChevronLeft className="w-3 h-3" />
          Левая часть
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => emit(rightScreenRegion(region))}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12px] text-text2 hover:text-text transition-colors disabled:opacity-40"
          title="Сфокусироваться на правой части экрана"
        >
          <ChevronRight className="w-3 h-3" />
          Правая часть
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange(null)}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg bg-transparent hover:bg-card border border-line text-[12px] text-text2 hover:text-text transition-colors disabled:opacity-40"
          title="Сбросить в автоматический центр"
        >
          <RotateCcw className="w-3 h-3" />
          Отцентрировать
        </button>
      </div>

      <div
        ref={frameRef}
        onPointerMove={onPointerMove}
        onPointerUp={stopDrag}
        onPointerCancel={stopDrag}
        className="relative w-full max-w-[420px] mx-auto aspect-video rounded-lg overflow-hidden border border-line-strong bg-bg1 select-none touch-none"
      >
        <div
          aria-hidden="true"
          className="absolute inset-0 opacity-70"
          style={{
            backgroundImage:
              "linear-gradient(rgba(255,255,255,.045) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,.045) 1px, transparent 1px)",
            backgroundSize: "12.5% 25%",
          }}
        />
        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
          <div className="text-center px-3 text-text3">
            <Monitor className="w-7 h-7 mx-auto mb-1 opacity-70" />
            <div className="text-[12px]">Кадр 16:9 · нижний экран</div>
          </div>
        </div>

        <div
          role="group"
          tabIndex={disabled ? -1 : 0}
          aria-label={`${label}: область ${Math.round(region[0] * 100)}%, ${Math.round(region[1] * 100)}%, ширина ${Math.round(region[2] * 100)}%, высота ${Math.round(region[3] * 100)}%`}
          onPointerDown={(e) => startDrag(e, "move")}
          onKeyDown={onKeyDown}
          className={`absolute rounded-md border-2 border-accent bg-accent/15 outline outline-[9999px] outline-black/55 touch-none transition-shadow ${
            dragging === "move" ? "cursor-grabbing shadow-none" : "cursor-grab"
          } ${disabled ? "opacity-50" : ""}`}
          style={{
            left: `${region[0] * 100}%`,
            top: `${region[1] * 100}%`,
            width: `${region[2] * 100}%`,
            height: `${region[3] * 100}%`,
          }}
        >
          <span className="pointer-events-none absolute top-1 left-1 right-1 flex items-center justify-between gap-1">
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-bg0/85 border border-line text-[11px] text-text tabular-nums truncate">
              <Maximize2 className="w-3 h-3 text-accent shrink-0" />
              {Math.round(region[2] * 100)}×{Math.round(region[3] * 100)}%
            </span>
          </span>
          {corners.map((c) => (
            <span
              key={c.id}
              aria-hidden="true"
              onPointerDown={(e) => handleCorner(e, c.id)}
              className={`absolute w-3 h-3 rounded-sm bg-accent border border-bg0 ${c.cls} ${c.cursor}`}
            />
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <label className="flex-1 min-w-[180px]">
          <span className="flex items-center justify-between text-[12px] text-text2 mb-1">
            <span>Масштаб области</span>
            <span className="tabular-nums text-text">{zoom}%</span>
          </span>
          <input
            type="range"
            min={40}
            max={100}
            step={1}
            disabled={disabled}
            value={zoom}
            onChange={(e) => emit(zoomScreenRegion(region, Number(e.target.value)))}
            className="w-full accent-text disabled:opacity-40"
            aria-label="Масштаб области нижнего экрана"
          />
        </label>
        <span className="text-[11.5px] text-text3 tabular-nums whitespace-nowrap">
          x {region[0].toFixed(2)} · y {region[1].toFixed(2)} · {region[2].toFixed(2)}×{region[3].toFixed(2)}
        </span>
      </div>
    </div>
  );
};
