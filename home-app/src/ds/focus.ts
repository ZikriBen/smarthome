import { useEffect } from 'preact/hooks';
type RefObject<T> = { current: T | null };

const FOCUSABLE = 'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])';

/**
 * Modal focus management for Dialog / BottomSheet / drawers:
 * moves focus in, keeps Tab / Shift+Tab inside, Esc closes, marks the rest of the app `inert`, restores focus on close.
 */
export function useFocusTrap(ref: RefObject<HTMLElement>, onClose: () => void, initial?: string) {
  useEffect(() => {
    const el = ref.current; if (!el) return;
    const prev = document.activeElement as HTMLElement | null;
    const items = () => [...el.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(n => n.offsetParent !== null || n === document.activeElement);
    const first = (initial && el.querySelector<HTMLElement>(initial)) || items()[0] || el;
    if (first === el) el.tabIndex = -1;
    first.focus();
    // inert every sibling along the path from the modal up to <body> (except the scrim), so SR/Tab can't leave it
    const inerted: HTMLElement[] = [];
    for (let n: HTMLElement | null = el; n && n !== document.body; n = n.parentElement) {
      for (const sib of [...(n.parentElement?.children ?? [])] as HTMLElement[]) {
        if (sib !== n && !sib.classList.contains('scrim') && !sib.hasAttribute('inert') && sib.tagName !== 'SCRIPT') { sib.setAttribute('inert', ''); inerted.push(sib); }
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); return; }
      if (e.key !== 'Tab') return;
      const f = items(); if (!f.length) { e.preventDefault(); return; }
      const a = f[0], z = f[f.length - 1];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); z.focus(); }
      else if (!e.shiftKey && document.activeElement === z) { e.preventDefault(); a.focus(); }
    };
    el.addEventListener('keydown', onKey);
    return () => { el.removeEventListener('keydown', onKey); inerted.forEach(n => n.removeAttribute('inert')); prev?.focus?.(); };
  }, []);
}
