/**
 * PWA: install (Android/Chromium beforeinstallprompt + the iOS Safari two-step banner), standalone detection, theme-color sync,
 * and the notification-permission placeholder for Web Push of pending approvals.
 * Imported by main.tsx (the entry chunk) so the beforeinstallprompt listener is attached before the lazy AppM3 chunk loads.
 * Storage: localStorage 'hs-ios-install-dismissed' = '1' (banner closed) and 'hs-push-dismissed'; never anything personal.
 * Push delivery itself needs a VAPID key + POST /api/v1/push/subscriptions on the proxy (planned, see docs/api-contract.md §8).
 */
import { useEffect, useState } from 'preact/hooks';

type BIPEvent = Event & { prompt(): Promise<void>; userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }> };
let deferred: BIPEvent | null = null; let installedNow = false; const subs = new Set<() => void>();
const notify = () => subs.forEach(f => f());
export const IOS_DISMISS_KEY = 'hs-ios-install-dismissed';

/** In-app browsers / WebViews that cannot add a web app to the home screen (iOS): never shown the banner. */
const IOS_NOT_SAFARI = /(CriOS|FxiOS|EdgiOS|OPiOS|OPT\/|YaBrowser|DuckDuckGo|GSA\/|Instagram|FBAN|FBAV|FB_IAB|FBIOS|Line\/|MicroMessenger|Twitter|Snapchat|Pinterest|LinkedInApp|Telegram|WhatsApp|KAKAOTALK|NAVER|Gmail)/;
export interface Platform { ios: boolean; iosSafari: boolean; standalone: boolean }
/** Pure (tested): ua + maxTouchPoints (iPadOS reports a Mac UA) + navigator.standalone (iOS) + the display-mode media query. */
export function classify(ua: string, maxTouchPoints: number, navStandalone: boolean | undefined, displayStandalone: boolean): Platform {
  const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && maxTouchPoints > 1);
  const iosSafari = ios && /Safari\//.test(ua) && /Version\//.test(ua) && !IOS_NOT_SAFARI.test(ua);
  return { ios, iosSafari, standalone: displayStandalone || navStandalone === true };
}
/** settings-r1: which iOS browser can add the app to the home screen from its Share menu (Safari; Chrome on iOS 16.4+ = CriOS).
 *  Pure (tested). null = not iOS, or another iOS browser / in-app WebView (no instructions shown). */
export function iosAddMode(ua: string, maxTouchPoints: number): 'safari' | 'chrome' | null {
  const p = classify(ua, maxTouchPoints, undefined, false);
  if (!p.ios) return null;
  if (/CriOS\//.test(ua)) return 'chrome';
  return p.iosSafari ? 'safari' : null;
}
const DM = ['standalone', 'fullscreen', 'minimal-ui', 'window-controls-overlay'];
const displayStandalone = () => typeof matchMedia === 'function' && DM.some(m => matchMedia(`(display-mode: ${m})`).matches);
export const platform = () => classify(navigator.userAgent, navigator.maxTouchPoints || 0, (navigator as any).standalone, displayStandalone());

if (typeof window !== 'undefined') {
  addEventListener('beforeinstallprompt', e => { e.preventDefault(); deferred = e as BIPEvent; notify(); });
  addEventListener('appinstalled', () => { deferred = null; installedNow = true; notify(); });
  if (typeof matchMedia === 'function') for (const m of DM) matchMedia(`(display-mode: ${m})`).addEventListener?.('change', notify);
}
const lsGet = (k: string) => { try { return localStorage.getItem(k); } catch { return null; } };
const lsSet = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private mode: dismiss for this page only */ } };

/** One hook for both install surfaces. canPrompt: Android/Chromium offered an install (and we are not installed / standalone yet).
 *  iosBanner: iPhone/iPad Safari, not standalone, not dismissed. Never both at once (iOS has no beforeinstallprompt). */
export function useInstall() {
  const [, tick] = useState(0); const [closed, setClosed] = useState(() => lsGet(IOS_DISMISS_KEY) === '1');
  useEffect(() => { const f = () => tick(x => x + 1); subs.add(f); return () => { subs.delete(f); }; }, []);
  const p = platform();
  return {
    platform: p,
    canPrompt: !!deferred && !p.standalone && !installedNow,
    iosBanner: p.iosSafari && !p.standalone && !closed && !installedNow,
    /** settings-r1: the settings sheet's iOS instructions (Safari AND Chrome on iOS); never in standalone, ignores the banner's dismiss flag. */
    iosAdd: p.standalone || installedNow ? null : iosAddMode(navigator.userAgent, navigator.maxTouchPoints || 0),
    async install(): Promise<'accepted' | 'dismissed' | 'unavailable'> {
      const d = deferred; if (!d) return 'unavailable';
      deferred = null; notify();   // a beforeinstallprompt event can prompt() only once
      await d.prompt(); const r = await d.userChoice; return r.outcome;
    },
    dismissIos() { lsSet(IOS_DISMISS_KEY, '1'); setClosed(true); },
  };
}

/** The status bar / task switcher colour = the top bar's surface: the in-app theme choice (data-theme) wins over the system one. */
const THEME_DEFAULT = { light: '#f8f9fd', dark: '#0b0f11' };
export function syncThemeColor() {
  const metas = [...document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')];
  const forcedTheme = document.documentElement.dataset.theme;
  const surface = forcedTheme ? getComputedStyle(document.documentElement).getPropertyValue('--md-sys-color-surface').trim() : '';
  for (const m of metas) {
    const dark = (m.getAttribute('media') || '').includes('dark');
    m.setAttribute('content', /^#[0-9a-f]{3,8}$/i.test(surface) ? surface : dark ? THEME_DEFAULT.dark : THEME_DEFAULT.light);
  }
}

// push-r1: usePushPermission (the approvals hint's permission-only stub) is gone; Web Push = src/push.ts (account menu «התראות»).
