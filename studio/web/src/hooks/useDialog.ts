import { useLayoutEffect, useRef } from "react";

const stack: HTMLElement[] = [];

/** Only the top dialog handles Escape and Tab. Restore focus when it closes. */
export function useDialog(open: boolean, onEscape: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  const close = useRef(onEscape);
  useLayoutEffect(() => {
    close.current = onEscape;
  });
  useLayoutEffect(() => {
    const panel = ref.current;
    if (!open || !panel) return;
    const previous = document.activeElement;
    stack.push(panel);
    panel.tabIndex = -1;
    if (!panel.contains(previous)) panel.focus({ preventScroll: true });

    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || stack[stack.length - 1] !== panel) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close.current();
      } else if (event.key === "Tab") {
        const controls = Array.from(panel.querySelectorAll<HTMLElement>(
          'button, a[href], input, select, textarea, video[controls], [tabindex]'
        )).filter(el => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length);
        const first = controls[0] ?? panel;
        const last = controls[controls.length - 1] ?? panel;
        const active = document.activeElement;
        if (active === panel || !panel.contains(active) || active === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      const index = stack.lastIndexOf(panel);
      const top = index === stack.length - 1;
      if (index >= 0) stack.splice(index, 1);
      if (top && previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [open]);
  return ref;
}
