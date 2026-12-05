/** settings-r1: theme preference (light | dark | auto), persisted in localStorage 'm3-theme' (the key the app already used; old values
 *  'light' / 'dark' keep working). src/theme-boot.js applies the same rule before first paint; applyTheme() keeps it in sync at runtime. */
import { useEffect, useState } from 'preact/hooks';
import { syncThemeColor } from './pwa';

export type ThemePref = 'light' | 'dark' | 'auto';
export const THEME_KEY = 'm3-theme';
const forced = (v: unknown): v is 'light' | 'dark' => v === 'light' || v === 'dark';

export function readThemePref(): ThemePref {
  try { const v = localStorage.getItem(THEME_KEY); return forced(v) ? v : 'auto'; } catch { return 'auto'; }
}
export function saveThemePref(p: ThemePref) { try { localStorage.setItem(THEME_KEY, p); } catch { /* private mode: this page only */ } }
/** ?theme=light|dark (screenshots / tests): wins for this page load only, never persisted. */
export function queryTheme(q = new URLSearchParams(location.search)): 'light' | 'dark' | null { const t = q.get('theme'); return forced(t) ? t : null; }

/** null = auto (follow prefers-color-scheme through tokens.color.css). Also re-syncs <meta name=theme-color>. */
export function applyTheme(t: 'light' | 'dark' | null) {
  const d = document.documentElement;
  if (t) { d.dataset.theme = t; d.style.colorScheme = t; } else { delete d.dataset.theme; d.style.colorScheme = ''; }
  syncThemeColor();
}

/** r2: the live system scheme (prefers-color-scheme: dark), re-rendered on change: the «מצב כהה» switch shows it while «לפי הטלפון» is on. */
const DARK_Q = '(prefers-color-scheme: dark)';
export function useSystemDark(): boolean {
  const mq = typeof matchMedia === 'function' ? matchMedia(DARK_Q) : null;
  const [d, setD] = useState(() => !!mq?.matches);
  useEffect(() => { if (!mq) return; const f = () => setD(mq.matches); f(); mq.addEventListener?.('change', f); return () => mq.removeEventListener?.('change', f); }, []);
  return d;
}
