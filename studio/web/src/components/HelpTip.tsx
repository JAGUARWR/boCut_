import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

interface Props {
  title?: string;
  children: React.ReactNode;
}

export const HelpTip: React.FC<Props> = ({ title, children }) => {
  const [hoverOpen, setHoverOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [coords, setCoords] = useState<{ top: number; left: number } | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const popRef = useRef<HTMLDivElement | null>(null);

  const open = hoverOpen || pinned;

  const updatePos = () => {
    const btn = btnRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const width = 272;
    const left = Math.max(12, Math.min(window.innerWidth - width - 12, rect.left + rect.width / 2 - width / 2));
    const preferBelow = rect.bottom + 140 < window.innerHeight;
    const top = preferBelow ? rect.bottom + 6 : Math.max(12, rect.top - 8);
    setCoords({ top, left });
  };

  useLayoutEffect(() => {
    if (!open) return;
    updatePos();
    const onResize = () => updatePos();
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onResize, true);
    return () => {
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onResize, true);
    };
  }, [open]);

  useEffect(() => {
    if (!pinned) return;
    const onDocDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (btnRef.current?.contains(target) || popRef.current?.contains(target)) return;
      setPinned(false);
      setHoverOpen(false);
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPinned(false);
        setHoverOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("keydown", onEsc);
    };
  }, [pinned]);

  const placeAbove =
    coords != null && btnRef.current != null && coords.top < btnRef.current.getBoundingClientRect().top;

  return (
    <span className="inline-flex items-center">
      <button
        ref={btnRef}
        type="button"
        aria-label={title || "Подсказка"}
        onMouseEnter={() => setHoverOpen(true)}
        onMouseLeave={() => setHoverOpen(false)}
        onFocus={() => setHoverOpen(true)}
        onBlur={() => setHoverOpen(false)}
        onClick={(e) => {
          e.stopPropagation();
          setPinned((v) => !v);
        }}
        className={`w-4 h-4 rounded-full inline-flex items-center justify-center text-[10px] font-bold border transition select-none ${
          open
            ? "bg-violet-600/30 border-violet-400 text-violet-200"
            : "bg-[#181C27] border-[#2C3347] text-slate-400 hover:text-slate-200 hover:border-slate-500"
        }`}
      >
        ?
      </button>
      {open &&
        coords &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            ref={popRef}
            role="tooltip"
            style={{
              position: "fixed",
              left: coords.left,
              top: coords.top,
              width: 272,
              transform: placeAbove ? "translateY(-100%)" : undefined,
              zIndex: 9999,
            }}
            onMouseEnter={() => setHoverOpen(true)}
            onMouseLeave={() => setHoverOpen(false)}
            className="rounded-xl border border-[#2F3750] bg-[#161A25] p-2.5 text-[11px] leading-relaxed text-slate-200 shadow-2xl pointer-events-auto"
          >
            {title && <div className="font-semibold text-white mb-1">{title}</div>}
            <div className="text-slate-300 space-y-1">{children}</div>
          </div>,
          document.body
        )}
    </span>
  );
};
