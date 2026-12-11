import React, { useEffect } from "react";
import { X } from "lucide-react";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "dangerGhost";
  size?: "sm" | "md";
}

export const Button: React.FC<ButtonProps> = ({
  variant = "secondary",
  size = "md",
  className = "",
  children,
  ...rest
}) => {
  const sizeCls = size === "sm" ? "px-2.5 py-1.5 text-[13px] rounded-lg" : "px-3.5 py-2 text-[13px] rounded-lg";
  const varCls =
    variant === "primary"
      ? "bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] font-medium border border-transparent"
      : variant === "ghost"
      ? "bg-transparent hover:bg-[#222226] text-[#A1A1AA] hover:text-[#F4F4F5] border border-transparent"
      : variant === "dangerGhost"
      ? "bg-[#18181B] hover:bg-[#222226] text-[#D4D4D8] hover:text-[#E57373] border border-white/[0.07]"
      : "bg-[#18181B] hover:bg-[#222226] text-[#F4F4F5] border border-white/[0.07]";

  return (
    <button
      className={`inline-flex items-center justify-center gap-1.5 transition-colors disabled:opacity-45 disabled:pointer-events-none ${sizeCls} ${varCls} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
};

export const Card: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className = "",
  children,
  ...rest
}) => (
  <div
    className={`rounded-xl bg-[#111113] border border-white/[0.07] ${className}`}
    {...rest}
  >
    {children}
  </div>
);

export const Badge: React.FC<{
  dot?: "ok" | "warn" | "error" | "idle";
  children: React.ReactNode;
  className?: string;
  title?: string;
}> = ({ dot, children, className = "", title }) => {
  const dotCls =
    dot === "ok"
      ? "bg-[#6EE7B7]/80"
      : dot === "error"
      ? "bg-[#E57373]/90"
      : dot === "warn"
      ? "bg-[#FAFAFA] text-[#09090B]"
      : "bg-[#71717A]";
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[#18181B] border border-white/[0.07] text-[13px] text-[#A1A1AA] font-medium tabular-nums ${className}`}
    >
      {dot && <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotCls}`} />}
      {children}
    </span>
  );
};

export function Tabs<T extends string>({
  items,
  value,
  onChange,
  className = "",
}: {
  items: Array<{ id: T; label: string; icon?: React.ReactNode }>;
  value: T;
  onChange: (id: T) => void;
  className?: string;
}) {
  return (
    <div className={`inline-flex flex-wrap gap-1.5 ${className}`}>
      {items.map((item) => {
        const active = value === item.id;
        return (
          <button
            key={item.id}
            type="button"
            onClick={() => onChange(item.id)}
            className={`px-3 py-1.5 rounded-lg text-[13px] font-medium inline-flex items-center gap-1.5 border transition-colors ${
              active
                ? "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                : "bg-transparent border-white/[0.07] text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#18181B]/60"
            }`}
          >
            {item.icon}
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}

export const Slider: React.FC<React.InputHTMLAttributes<HTMLInputElement>> = ({
  className = "",
  ...rest
}) => (
  <input
    type="range"
    className={`w-full accent-[#E4E4E7] cursor-pointer ${className}`}
    {...rest}
  />
);

export const Drawer: React.FC<{
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
}> = ({ open, onClose, title, children }) => {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div
        className="fixed inset-0 bg-black/70"
        onClick={onClose}
        aria-hidden="true"
      />
      <div className="relative z-10 w-full max-w-[360px] h-full bg-[#111113] border-l border-white/[0.07] flex flex-col overflow-hidden">
        <div className="px-4 py-3 border-b border-white/[0.07] flex items-center justify-between">
          <span className="text-[13px] font-medium text-[#F4F4F5]">{title}</span>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#222226] transition-colors"
            aria-label="Закрыть"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
};
