/** push-r1: Web Push for the shopping list («התראות» in the account menu). Android Chrome + desktop Chrome now; iPhone later (nothing here
 *  blocks it: subscribe ONLY from a user tap, standard SW push handler, userVisibleOnly). The ONLY file that knows /api/v1/shopping/push/*.
 *  - the VAPID public key is pre-fetched when the account menu opens, so the tap handler's FIRST await is the browser's permission prompt;
 *  - on app start (reconcilePush) an existing subscription is re-sent (keeps it fresh on the server: it drops devices unseen for 14 days),
 *    or dropped when the permission was revoked / the server key changed;
 *  - before logout the device is unsubscribed (server row + browser subscription), so the next user of the device gets nothing for the old one.
 *  The server derives the user from the sign-in session; nothing personal is sent from here (endpoint + the browser's own keys only). */
import { useEffect, useState } from 'preact/hooks';
import { api, ApiError } from './api/client';
import { isLive } from './mode';
import { platform } from './pwa';

type KeyRes = { enabled: boolean; key?: string };
let keyCache: Promise<KeyRes> | null = null;
let mockOn = false;   // harness / dev only (no service worker there): an in-memory switch so the UI can be exercised (row shown with ?push=1)

export function pushSupported(): boolean {
  return typeof window !== 'undefined' && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
}
export function b64uToBytes(s: string): Uint8Array {
  const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (s.length % 4)) % 4));
  return Uint8Array.from(b, c => c.charCodeAt(0));
}
export function bytesToB64u(b: ArrayBuffer | null | undefined): string {
  if (!b) return '';
  return btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/** GET /shopping/push/key once per page (a failed fetch is retried next time). */
export function prefetchKey(): Promise<KeyRes> {
  if (!isLive()) return Promise.resolve({ enabled: true });
  if (!keyCache) keyCache = api<KeyRes>('/shopping/push/key').catch(e => { keyCache = null; throw e; });
  return keyCache;
}

async function registration(): Promise<ServiceWorkerRegistration> {
  const r = await Promise.race([navigator.serviceWorker.ready, new Promise<never>((_, j) => setTimeout(() => j(new Error('sw_timeout')), 8000))]);
  return r as ServiceWorkerRegistration;
}
async function sendSub(sub: PushSubscription) {
  const j = sub.toJSON();
  await api('/shopping/push/subscribe', { json: { endpoint: sub.endpoint, keys: { p256dh: j.keys?.p256dh, auth: j.keys?.auth } } });
}

export type PushResult = 'on' | 'off' | 'denied' | 'unsupported' | 'server_off' | 'error';

/** The tap handler. MUST be called directly from the click: requestPermission() is started before any other await. */
export async function enablePush(): Promise<PushResult> {
  if (!isLive()) { mockOn = true; return 'on'; }
  if (!pushSupported()) return 'unsupported';
  const perm = await Notification.requestPermission();   // first await: still inside the user activation
  if (perm !== 'granted') return perm === 'denied' ? 'denied' : 'off';
  try {
    const k = await prefetchKey();
    if (!k.enabled || !k.key) return 'server_off';
    const reg = await registration();
    let sub = await reg.pushManager.getSubscription();
    if (sub && bytesToB64u(sub.options?.applicationServerKey) !== k.key) { await sub.unsubscribe().catch(() => false); sub = null; }
    sub = sub ?? await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64uToBytes(k.key).buffer as ArrayBuffer });
    try { await sendSub(sub); }
    catch (e) { await sub.unsubscribe().catch(() => false); throw e; }   // never a browser subscription the server does not know
    return 'on';
  } catch (e) {
    return e instanceof ApiError && e.status === 503 ? 'server_off' : 'error';
  }
}

/** Switch off on this device: the server row first (best effort), then the browser subscription. */
export async function disablePush(): Promise<PushResult> {
  if (!isLive()) { mockOn = false; return 'off'; }
  if (!pushSupported()) return 'unsupported';
  try {
    const reg = await registration();
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      await api('/shopping/push/unsubscribe', { json: { endpoint: sub.endpoint } }).catch(() => undefined);
      await sub.unsubscribe();
    }
    return 'off';
  } catch { return 'error'; }
}

/** Before logout (account menu): never blocks the logout for more than 3 s. */
export async function pushBeforeLogout(): Promise<void> {
  if (!isLive() || !pushSupported()) return;
  await Promise.race([disablePush(), new Promise(r => setTimeout(r, 3000))]);
}

/** App start (live, after the SW is ready): keep the server in step with this device. Never prompts. */
export async function reconcilePush(): Promise<'none' | 'refreshed' | 'dropped' | 'skipped'> {
  if (!isLive() || !pushSupported()) return 'skipped';
  try {
    const reg = await registration();
    const sub = await reg.pushManager.getSubscription();
    if (!sub) return 'none';
    if (Notification.permission !== 'granted') { await disablePush(); return 'dropped'; }
    const k = await prefetchKey();
    if (!k.enabled || !k.key) return 'skipped';   // push switched off on the server: keep the device as it is
    if (bytesToB64u(sub.options?.applicationServerKey) !== k.key) { await disablePush(); return 'dropped'; }   // new server key: the user taps again
    await sendSub(sub);
    return 'refreshed';
  } catch { return 'skipped'; }
}

/** push-r1.1 (הידור's review): the status line under «התראות» and the blocked hint. Exact copy.
 *  push-r1.2: two blocked hints by display mode — a browser tab has the 🔒 by the address; the installed app has no address bar. */
export const PUSH_LINE = {
  off: 'כשמישהו אחר מוסיף לרשימת הקניות',   // the server never notifies the adder: says so up front
  on: 'פועל במכשיר הזה',
  busyOn: 'מפעילים…',
  busyOff: 'מכבים…',
  blocked: 'ההתראות חסומות. אפשר להפעיל בהגדרות האתר: 🔒 ליד הכתובת ← הרשאות ← התראות.',
  blockedApp: 'ההתראות חסומות. אפשר להפעיל בהגדרות הטלפון: פרטי האפליקציה «הבית» ← התראות.',
} as const;
/** The blocked hint for this display mode (pwa.ts platform(): display-mode standalone/fullscreen/minimal-ui/WCO, or iOS navigator.standalone). */
export const blockedLine = (standalone: boolean = platform().standalone) => standalone ? PUSH_LINE.blockedApp : PUSH_LINE.blocked;
export const PUSH_ERR = { server_off: 'ההתראות כבויות כרגע בשרת הבית', unsupported: 'הדפדפן לא תומך בהתראות', error: 'העדכון לא הצליח. מנסים שוב בעוד רגע.' } as const;

/** Harness only: ?push=1 shows the row (mock on/off), ?push=denied shows it in the blocked state (the mock cannot deny a real prompt). */
function harnessPush(): '' | '1' | 'denied' {
  const v = new URLSearchParams(location.search).get('push'); return v === '1' || v === 'denied' ? v : '';
}
const permDenied = () => typeof Notification !== 'undefined' && Notification.permission === 'denied';

/** State for the account menu row. available = the browser can and the server is on (live: key route says enabled).
 *  blocked = the site's notification permission is 'denied' (read when the menu opens, and set after a 'denied' answer): the row is
 *  shown disabled with the hint, and a tap does nothing. pending = the value the switch moves to at once on a tap (the thumb moves
 *  while the permission prompt is open); line = the permanent status line; note = a changing error (role=status). */
export function usePush(open: boolean) {
  const [on, setOn] = useState(false); const [available, setAvailable] = useState(false);
  const [busy, setBusy] = useState(false); const [note, setNote] = useState('');
  const [blocked, setBlocked] = useState(false); const [pending, setPending] = useState<boolean | null>(null);
  useEffect(() => {
    setNote('');   // an old error never comes back when the menu reopens (cleared on close too, so the reopened menu never paints it)
    if (!open) return;
    let alive = true;
    if (!isLive()) { const h = harnessPush(); setAvailable(h !== ''); setBlocked(h === 'denied'); setOn(h === 'denied' ? false : mockOn); return; }
    if (!pushSupported()) { setAvailable(false); return; }
    setBlocked(permDenied());
    prefetchKey().then(k => { if (alive) setAvailable(!!k.enabled); }).catch(() => alive && setAvailable(false));
    navigator.serviceWorker.getRegistration().then(r => r?.pushManager.getSubscription()).then(s => {
      if (alive) setOn(!!s && Notification.permission === 'granted');
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [open]);
  const toggle = (want: boolean) => {
    if (blocked || busy) return;   // disabled row: a no-op tap
    setNote(''); setBusy(true); setPending(want);
    const p = want ? enablePush() : disablePush();   // enablePush runs requestPermission synchronously inside this click
    p.then(r => {
      setOn(r === 'on');
      if (r === 'denied') setBlocked(true);
      setNote(r === 'server_off' ? PUSH_ERR.server_off : r === 'unsupported' ? PUSH_ERR.unsupported : r === 'error' ? PUSH_ERR.error : '');
    }).finally(() => { setBusy(false); setPending(null); });
  };
  const shown = busy && pending !== null ? pending : on;
  const line = blocked ? blockedLine() : busy ? (pending ? PUSH_LINE.busyOn : PUSH_LINE.busyOff) : on ? PUSH_LINE.on : PUSH_LINE.off;
  return { on, shown, available, busy, blocked, note, line, toggle };
}
export type PushCtl = ReturnType<typeof usePush>;
