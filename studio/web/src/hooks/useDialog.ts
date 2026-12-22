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
    // The Studio page scrolls in nested containers, independent of body.
    // Leave native wheel inertia and nested lists alone inside the panel.
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.defaultPrevented || stack[stack.length - 1] !== panel) return;
      const target = event.target;
      if (!(target instanceof Element) || !panel.contains(target)) {
        event.preventDefault();
        return;
      }
      const body = panel.querySelector<HTMLElement>("[data-dialog-scroll]");
      if (!body || body.contains(target) || !event.deltaY) return;
      for (let el: Element | null = target; el && el !== panel; el = el.parentElement) {
        if (el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY)) return;
      }
      // Wheel over a fixed header or footer should move the dialog body too.
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? body.clientHeight : 1;
      body.scrollBy(0, event.deltaY * unit);
    };
    window.addEventListener("wheel", onWheel, { passive: false });
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("wheel", onWheel);
      window.removeEventListener("keydown", onKey);
      const index = stack.lastIndexOf(panel);
      const top = index === stack.length - 1;
      if (index >= 0) stack.splice(index, 1);
      if (top && previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [open]);
  return ref;
}
