/** מחירים (pricewatch) data layer. Wire format = עילוי's plan r2 §5 (`/workspace/reports/price-tracker-backend-plan-r2/plan.md`, sha df51af95…)
 *  + the r4 §5 addendum (`/workspace/pricewatch-r4/GAPS-ANSWERS.md`): store_name_he, GET /stores, job_id string, image_url always null,
 *  unlocker block, new statuses/codes (all with Hebrew labels in /labels; unknown future codes are shown generically).
 *  r3 of the screen (pricewatch r6, GAPS-R2-ANSWERS.md): kit /health also carries features.writes / features.refresh (Stage B copy),
 *  /labels has a plain-Hebrew `banner` group for the page-level Israeli-store banner, and the server problems are in /labels error.
 *  r4 of the screen (pricewatch r7, GAPS-R3-ANSWERS.md): unlocker.{daily_max, scheduled_max, add_reserve, scheduled_used_today,
 *  adds_used_today, adds_remaining (authoritative), resets_at}; status `deferred` + item `deferred_until`; 429 unlocker_adds_exhausted
 *  (+ resets_at); the list carries ONE server-picked `banner` key (or null) — the UI does no precedence of its own.
 *  r5 of the screen (pricewatch r8, GAPS-R4-ANSWERS.md; Ben 14:55: add_mode = borrow): unlocker.{add_mode, borrow_open, borrow_opens_at,
 *  adds_block_reason, adds_unblock_at}; resets_at = the latest binding counter (00:00, or 02:00/03:00 IL when the UTC-day row binds);
 *  6th banner key credit_guard_reached (the UI no longer has a client-side credit banner). adds_remaining stays authoritative (even 17).
 *  The ONLY file that knows `/api/v1/pricewatch/*`. Same-origin calls through client.api() (cookie session, X-CSRF-Token on writes,
 *  problem+json kept whole: code, label_he, item_id, allowed, retry_after_s …). Nothing is stored in localStorage / the URL.
 *  Every field the screen reads is listed in PW_FIELDS (contract test: test/pricewatch-contract.mjs checks each one against r2 §5). */
import { api, ApiError, type Problem } from './client';
export { ApiError };

export type KnownStatus = 'pending' | 'tracking' | 'price_down' | 'price_up' | 'target_hit' | 'out_of_stock' | 'not_found' | 'unsupported'
  | 'currency_changed' | 'paused_credit_guard' | 'paused_unlocker_daily' | 'zone_suspended' | 'paused_unlocker_errors' | 'deferred' | 'error';
/** any string: a status the UI doesn't know yet is still shown with its label_he (generic style) */
export type Status = KnownStatus | (string & {});
export type Direction = 'down' | 'up' | 'flat';
/** r2 §5 item (only the fields the UI reads; extra fields the kit sends are ignored). */
export interface Item {
  id: number; title: string | null; store: string; store_name: string; store_name_he: string | null; url: string; image_url: null | string;
  /** r7: ISO with offset (the next 06:00 daily) for status `deferred`, null otherwise; absent on older servers */
  deferred_until?: string | null;
  start_price: number | null; start_currency: string | null; start_at: string | null; start_date: string | null; start_source: 'auto_add' | 'manual' | null;
  current_price: number | null; current_currency: string | null; currency_inferred: boolean; list_price: number | null;
  delta: number | null; pct: number | null; direction: Direction | null; direction_label_he: string | null;
  in_stock: boolean | null; status: Status; status_label_he: string | null; reason: string | null; reason_label_he: string | null;
  target_price: number | null; last_checked_at: string | null; last_ok_at: string | null; current_is_stale: boolean; next_check_at: string | null;
}
export interface CreditGuard { used: number; stop_at: number; paused: boolean }
/** r4: today's Israeli-store (Web Unlocker) budget; stopped = null | 'zone_suspended' | 'unlocker_errors' */
export interface Unlocker { max: number; remaining: number; stopped: string | null;
  /** r7: how many Israeli-store adds the API accepts right now — authoritative, never computed in the UI */
  adds_remaining?: number;
  /** r7: ISO with +02:00/+03:00. r8: the earliest instant EVERY binding counter is below its cap (00:00 IL, or 02:00/03:00 IL when
   *  the UTC-day row binds) — shown as a local Israel time + countdown, never assumed to be midnight */
  resets_at?: string;
  /** r8: informational (Ben chose `borrow`); the screen needs no per-mode logic except the borrow hint text */
  add_mode?: string;
  /** r8 borrow: true = adds may already use the scheduled share's unused attempts (adds_remaining already includes them) */
  borrow_open?: boolean;
  /** r8 borrow: the EARLIEST moment borrowing can open (today 12:00 IL, before the retry is scheduled), else null. A hint, never a promise. */
  borrow_opens_at?: string | null;
  /** r8: why an Israeli-store add is refused right now (null = not blocked); most severe wins: zone > credit > breaker > paused > quota */
  adds_block_reason?: AddsBlockReason | null;
  /** r8: when that block lifts (ISO with offset), null for zone (Ben checks the panel) */
  adds_unblock_at?: string | null }
export type AddsBlockReason = 'quota' | 'paused' | 'breaker' | 'zone' | 'credit' | (string & {});
/** r7: `banner` = one /labels banner key picked by the server, or null; undefined = pre-r7 server (UI falls back to its r3 rule) */
export interface ItemList { items: Item[]; credit_guard: CreditGuard; unlocker?: Unlocker; banner?: string | null; next_check_at: string | null; last_checked_at: string | null }
export interface Store { id: string; name: string; name_he: string; daily_limited: boolean; host?: string; hosts?: string[] }
export type JobState = 'queued' | 'running' | 'done' | 'failed';
export interface Job { job_id: string; state: JobState; poll_after_s?: number; item: Item }
export interface AddAccepted { item: Item; job_id?: string; poll_after_s?: number }
export interface Labels { status: Record<string, string>; reason: Record<string, string>; error: Record<string, string>; direction: Record<string, string>;
  /** r6: page-level Israeli-store banner text, keyed by unlocker.stopped | 'unlocker_daily_limit' | 'unlocker_stopped' (fallback) */
  banner?: Record<string, string> }
/** r6 GAPS-R2-1: pricewatch flags the kit's /health copies from pricewatch-api /healthz (absent until Stage B ships) */
export interface PwFeatures { writes?: boolean; refresh?: boolean }
export interface Allowed { host: string; name_he: string }
/** problem+json extras of r2 §5 errors */
export interface PwProblem extends Problem { label_he?: string; item_id?: number; item?: Item; allowed?: Allowed[]; retry_after_s?: number;
  /** r7: unlocker 429s carry resets_at + the unlocker block */
  resets_at?: string; unlocker?: Unlocker;
  /** r8: + adds_unblock_at next to resets_at */
  adds_unblock_at?: string | null }

/** The read set, for the contract test (dot paths; `items[]` = each list element). */
export const PW_FIELDS = {
  item: ['id', 'title', 'store_name', 'store_name_he', 'deferred_until', 'url', 'image_url', 'start_price', 'start_currency', 'start_date', 'start_source', 'current_price', 'current_currency',
    'currency_inferred', 'list_price', 'delta', 'pct', 'direction', 'direction_label_he', 'in_stock', 'status', 'status_label_he', 'reason', 'reason_label_he',
    'target_price', 'last_checked_at', 'last_ok_at', 'current_is_stale', 'next_check_at', 'start_at'],
  list: ['items', 'credit_guard.used', 'credit_guard.stop_at', 'credit_guard.paused', 'unlocker.max', 'unlocker.remaining', 'unlocker.stopped', 'unlocker.adds_remaining', 'unlocker.resets_at',
    'unlocker.add_mode', 'unlocker.borrow_open', 'unlocker.borrow_opens_at', 'unlocker.adds_block_reason', 'unlocker.adds_unblock_at', 'banner', 'next_check_at', 'last_checked_at'],
  stores: ['stores[].id', 'stores[].name', 'stores[].name_he', 'stores[].daily_limited', 'stores[].hosts'],
  add: ['item', 'job_id', 'poll_after_s'],
  job: ['job_id', 'state', 'poll_after_s', 'item', 'item.status', 'item.reason'],
  problem: ['code', 'title', 'label_he', 'item_id', 'item', 'allowed[].host', 'allowed[].name_he', 'retry_after_s'],
  /** r7 (GAPS-R3-ANSWERS §3): unlocker 429 bodies */
  problem_r7: ['resets_at', 'unlocker'],
  /** r8 (GAPS-R4-ANSWERS Names): unlocker 429 bodies also carry adds_unblock_at */
  problem_r8: ['adds_unblock_at'],
  labels: ['status', 'reason', 'error', 'direction'],
} as const;

export interface PricewatchSource {
  readonly kind: 'http' | 'fixture';
  list(): Promise<ItemList>;
  add(url: string, target: number | null): Promise<AddAccepted>;
  job(id: string): Promise<Job>;
  stores(): Promise<Store[]>;
  patch(id: number, body: { target_price?: number | null; manual_start_price?: number; manual_start_currency?: string }): Promise<{ item: Item }>;
  remove(id: number): Promise<void>;
  labels(): Promise<Labels>;
  features(): Promise<PwFeatures>;
}

const P = '/pricewatch';
/** r5.2: GET /pricewatch/stores is outside the Stage B forward allowlist (עילוי 19:38) -> not called until it is added */
export const STORES_ROUTE: boolean = import.meta.env?.VITE_PW_STORES === '1';   // production build: false (the e2e 'stores' build sets VITE_PW_STORES=1)
export class HttpPricewatch implements PricewatchSource {
  readonly kind = 'http' as const;
  list() { return api<ItemList>(`${P}/items`); }
  add(url: string, target: number | null) { return api<AddAccepted>(`${P}/items`, { json: target == null ? { url } : { url, target_price: target } }); }
  /** r5.2 (Stage B allowlist: /jobs/<id> is NOT forwarded): the add is followed by polling GET /items/<id> (the id = the added item's id).
   *  pending -> 'running'; anything else -> 'done', or 'failed' when the item needs attention (the sheet's failed view shows its reason). */
  job(itemId: string) {
    return api<{ item: Item }>(`${P}/items/${encodeURIComponent(String(itemId))}`).then((r): Job => ({ job_id: String(itemId), item: r.item,
      state: r.item.status === 'pending' ? 'running' : needsAttention(r.item) ? 'failed' : 'done', poll_after_s: r.item.status === 'pending' ? 3 : undefined }));
  }
  /** r5.2 (Stage B allowlist: /stores is NOT forwarded): no call. The supported-store chips and the Israeli-store pre-block then stay hidden
   *  (the add still works; a 422 unsupported_store lists the allowed stores and a 429 explains the Israeli limit). Flip STORES_ROUTE when
   *  the forward allowlist gains GET /pricewatch/stores. */
  stores() { return STORES_ROUTE ? storesP ??= api<{ stores: Store[] }>(`${P}/stores`).then(r => r.stores).catch(e => { storesP = null; throw e; }) : Promise.reject(new ApiError({ title: 'stores', status: 404, code: 'not_found' })); }
  patch(id: number, body: Record<string, unknown>) { return api<{ item: Item }>(`${P}/items/${id}`, { method: 'PATCH', json: body }); }
  remove(id: number) { return api<void>(`${P}/items/${id}`, { method: 'DELETE' }); }
  labels() { return labelsP ??= api<Labels>(`${P}/labels`).catch(e => { labelsP = null; throw e; }); }
  /** not cached: «בדוק שוב» re-reads it. Only booleans count; anything else = unknown (the UI then learns from a 403 writes_disabled). */
  features() {
    return api<{ features?: Record<string, unknown> }>('/health').then(h => {
      const f = h?.features ?? {}, out: PwFeatures = {};
      if (typeof f.writes === 'boolean') out.writes = f.writes;
      if (typeof f.refresh === 'boolean') out.refresh = f.refresh;
      return out;
    }, () => ({}));
  }
}
let labelsP: Promise<Labels> | null = null, storesP: Promise<Store[]> | null = null;

/** Tab discovery (r4 GAPS-7). Live: the kit's /health `features.pricewatch` (Stage B copies it from pricewatch-api GET /healthz) wins
 *  when present; without it, GET /pricewatch/labels — 200 = on (labels cached), 404 (not routed) = no tab. Design build: ?pricewatch=1. */
let enabledP: Promise<boolean> | null = null;
export function pricewatchEnabled(live: boolean): Promise<boolean> {
  if (!live) return Promise.resolve(new URLSearchParams(location.search).get('pricewatch') === '1');
  return enabledP ??= api<{ features?: { pricewatch?: boolean } }>('/health').catch(() => null)
    .then(h => typeof h?.features?.pricewatch === 'boolean' ? h.features.pricewatch : new HttpPricewatch().labels().then(() => true, (e: ApiError) => { if (e.status !== 404) enabledP = null; return false; }));
}

/** Minimal fallback = the r2 §5 label table, used only when an item/problem carries no label_he and /labels did not load. */
export const FALLBACK: Labels = {
  status: { pending: 'בודק מחיר…', tracking: 'במעקב', price_down: 'ירד', price_up: 'עלה', target_hit: 'הגיע למחיר היעד', out_of_stock: 'אזל מהמלאי',
    not_found: 'המוצר לא נמצא', unsupported: 'לא נתמך', currency_changed: 'המטבע השתנה', paused_credit_guard: 'מושהה, נגמרה מכסת החודש',
    paused_unlocker_daily: 'מושהה עד מחר, נגמרה מכסת הבדיקות היומית', zone_suspended: 'מושהה, שירות הבדיקה של החנויות בישראל הושעה',
    paused_unlocker_errors: 'מושהה עד מחר, יותר מדי שגיאות בבדיקת חנויות בישראל', deferred: 'נדחה למחר בבוקר', error: 'שגיאה' },
  reason: { timeout: 'הבדיקה לקחה יותר מדי זמן', no_price: 'לא נמצא מחיר בדף', currency_unknown: 'מטבע לא מזוהה', vendor_inactive: 'חשבון Bright Data לא פעיל',
    vendor_error: 'שגיאה אצל ספק הנתונים', blocked: 'החנות חוסמת, אין עקיפה', not_allowlisted: 'החנות לא ברשימה המאושרת',
    unlocker_daily_limit: 'נגמרה מכסת הבדיקות היומית לחנויות בישראל, ייבדק שוב מחר', zone_suspended: 'אזור ה-Web Unlocker ב-Bright Data מושעה או הגיע למגבלה, ייבדק שוב מחר',
    unlocker_errors: 'כמה בדיקות ברצף נכשלו בחנויות בישראל, הבדיקה נעצרה עד מחר',
    unlocker_daily_quota: 'הבדיקות המתוכננות להיום לחנויות בישראל נגמרו, ייבדק ראשון מחר בבוקר' },
  error: { invalid_url: 'כתובת לא תקינה (צריך https://…)', duplicate: 'המוצר כבר ברשימה', unsupported_store: 'החנות לא נתמכת', rate_limited: 'יותר מדי פעולות ברצף',
    credit_guard: 'מושהה, נגמרה מכסת החודש', worker_unavailable: 'המעקב לא זמין כרגע', forbidden: 'אין הרשאה', refresh_disabled: 'רענון ידני כבוי',
    not_found: 'לא נמצא', validation_failed: 'בקשה לא תקינה', writes_disabled: 'הוספה ושינוי של מוצרים כבויים כרגע',
    unlocker_daily_limit: 'נגמרה מכסת הבדיקות היומית לחנויות בישראל, אפשר לנסות שוב מחר', zone_suspended: 'הבדיקה של חנויות בישראל מושעית להיום, אפשר לנסות שוב מחר',
    unlocker_errors: 'הבדיקה של חנויות בישראל נעצרה להיום בגלל שגיאות, אפשר לנסות שוב מחר',
    unlocker_adds_exhausted: 'נגמרו להיום ההוספות מחנויות בישראל, אפשר לנסות שוב מחר',
    unauthenticated: 'אין הרשאה', bad_host: 'כתובת שרת לא מוכרת', not_configured: 'השירות לא הוגדר', internal: 'שגיאה פנימית',
    network: 'אין חיבור לשרת הבית' },
  direction: { down: 'ירד', up: 'עלה', flat: 'ללא שינוי' },
  banner: { unlocker_stopped: 'הבדיקה של חנויות בישראל עצורה להיום. נמשיך מחר.', unlocker_daily_limit: 'הגענו למכסת הבדיקות היומית לחנויות בישראל. נמשיך מחר.',
    zone_suspended: 'שירות הבדיקה לחנויות בישראל לא זמין היום. נמשיך מחר.', unlocker_errors: 'היו כמה תקלות בבדיקת חנויות בישראל, אז עצרנו להיום. נמשיך מחר.',
    unlocker_quota_reached: 'חלק מהמוצרים מחנויות בישראל לא נבדקו היום כי נגמרו הבדיקות המתוכננות. הם ייבדקו ראשונים מחר.',
    credit_guard_reached: 'הגענו למכסת הקרדיטים של החודש, אז הבדיקות מושהות עד תחילת החודש הבא.' },
};
/** label lookup: inline label (item / problem) → /labels map → fallback → the code itself. Never invents text. */
/** r6 GAPS-R2-5: page-level banner title. Key = unlocker.stopped, or 'unlocker_daily_limit' (remaining 0, no stop);
 *  an unknown stop value -> 'unlocker_stopped'. /labels banner first, then the fallback copy of the r6 texts. */
export function bannerLabel(L: Labels | null, key: string): string {
  const b = L?.banner, f = FALLBACK.banner!;
  return b?.[key] || f[key] || b?.unlocker_stopped || f.unlocker_stopped;
}
/** r7: the page banner key. r7+ servers pick it (`banner`, null = none) and the UI shows exactly that (r8: 6 keys, incl.
 *  credit_guard_reached — there is no separate client-side credit banner any more). A pre-r7 server (no `banner` key) gets the safe
 *  fallback: credit guard paused -> credit_guard_reached, else a stop -> its key, remaining 0 -> unlocker_daily_limit, else none. */
export function bannerKey(d: Pick<ItemList, 'banner' | 'unlocker' | 'credit_guard'>): string | null {
  // r5.2 (live r7.1): r7 servers pick the banner but have no credit_guard_reached key, so a paused credit guard came back as null (or as
  // an unlocker key). Pre-r8 only: credit paused -> credit_guard_reached, except zone_suspended (r8 precedence: zone > credit > the rest).
  if (d.banner !== undefined && d.credit_guard?.paused && !(d.unlocker && isR8(d.unlocker)) && d.banner !== 'zone_suspended') return 'credit_guard_reached';
  if (d.banner !== undefined) return d.banner;
  if (d.credit_guard?.paused) return 'credit_guard_reached';
  const u = d.unlocker; if (!u) return null;
  return u.stopped || (u.remaining === 0 ? 'unlocker_daily_limit' : null);
}
/** r7/r8: the Israeli-store add allowance to SHOW: the API's adds_remaining as-is (never computed — in `borrow` it can be 17).
 *  r8 servers (adds_block_reason present): always the number (0 when blocked; the block itself is addsBlock()).
 *  pre-r8: null when a stop / the credit guard is the reason it is 0 (r4 rule). null when the block has no adds_remaining. */
export function addsAllowance(un: Unlocker | undefined | null, cg: CreditGuard | undefined | null): number | null {
  if (!un || typeof un.adds_remaining !== 'number') return null;
  if (isR8(un)) return un.adds_remaining;
  if (un.stopped || cg?.paused) return null;
  return un.adds_remaining;
}
const isR8 = (un: Unlocker) => 'adds_block_reason' in un;
export interface AddsBlock { reason: AddsBlockReason; at: string | null }
/** r8: the server's adds_block_reason + adds_unblock_at, as-is (no own precedence). Applies to Israeli-store links; `credit` refuses
 *  EVERY add (the API checks the credit guard first for every store). pre-r8 servers: only plain exhaustion (r4: adds_remaining 0, no stop,
 *  no credit guard) -> quota until resets_at; r5.2: the r8 reasons derived from the r7 fields (see below). */
export function addsBlock(un: Unlocker | undefined | null, cg?: CreditGuard | null): AddsBlock | null {
  if (!un) return null;
  if (isR8(un)) return un.adds_block_reason ? { reason: un.adds_block_reason, at: un.adds_unblock_at ?? null } : null;
  // r5.2 (live r7.1): a paused credit guard refuses EVERY add (429 credit_guard) -> pre-block it too; r7 has no unblock time for it
  if (cg?.paused) return un.stopped === 'zone_suspended' ? { reason: 'zone', at: null } : { reason: 'credit', at: null };
  // r5.2 (live r7.1): the same reasons r8 would send, from the r7 fields (r8 order zone > credit > breaker > paused > quota):
  // stop zone_suspended -> zone (no time) · unlocker_errors -> breaker (until resets_at) · another stop / the whole day's budget used
  // (remaining 0) -> paused · only the adds share used -> quota. Times = resets_at (r7: always the next 00:00 IL).
  if (un.stopped === 'zone_suspended') return { reason: 'zone', at: null };
  if (un.stopped === 'unlocker_errors') return { reason: 'breaker', at: un.resets_at ?? null };
  if (un.stopped) return { reason: 'paused', at: un.resets_at ?? null };
  if (un.adds_remaining !== 0) return null;
  return { reason: un.remaining === 0 ? 'paused' : 'quota', at: un.resets_at ?? null };
}
/** does this block refuse an add of this link? credit = every store; the rest = Israeli (daily-limited) stores only */
export const blocksUrl = (b: AddsBlock | null, isIL: boolean) => !!b && (b.reason === 'credit' || isIL);
/** r8 borrow hint (GAPS-R4 §2 B4/B5, §6): why adds_remaining may still grow today. `open` = already included (the post-12:00 jump);
 *  `opens_at` = the earliest moment (today 12:00), never a promise; `after_retry` = borrow mode, not open, no time known (retry running /
 *  not scheduled). null = reserve_only / pre-r8 / unknown mode: no hint. */
export type BorrowHint = { kind: 'open' } | { kind: 'opens_at'; at: string } | { kind: 'after_retry' } | null;
export function borrowHint(un: Unlocker | undefined | null): BorrowHint {
  if (!un || un.add_mode !== 'borrow' || typeof un.borrow_open !== 'boolean') return null;
  if (un.borrow_open) return { kind: 'open' };
  return un.borrow_opens_at ? { kind: 'opens_at', at: un.borrow_opens_at } : { kind: 'after_retry' };
}
const hm = (d: Date) => d.toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: TZ });
/** r5: HH:MM of an ISO instant in Israel time (e.g. borrow_opens_at -> «12:00») */
export const ilTime = (iso: string | null | undefined): string => { const d = iso ? new Date(iso) : null; return d && !isNaN(+d) ? hm(d) : ''; };
/** r5: an instant as Israel-local words, from the instant itself (never assumed midnight):
 *  «מחר, מחצות» (r5.2: the coming 00:00) · «הלילה ב-02:00» (today or tomorrow, before 06:00) · «היום ב-14:00» · «מחר ב-09:00» · «ב-01.11 בשעה 02:00».
 *  '' if missing/invalid. */
export function atText(iso: string | null | undefined, now = new Date()): string {
  if (!iso) return '';
  const d = new Date(iso); if (isNaN(+d)) return '';
  const t = hm(d), day = ymd(d), today = ymd(now), tomorrow = addDays(today, 1);
  const h = Number(t.slice(0, 2));
  // r5.2 (live r7.1: resets_at is always the next 00:00 IL, and its labels say «מחר»): the coming midnight reads «מחר, מחצות», so the
  // label's «אפשר לנסות שוב מחר» and the time agree. 02:00 / 03:00 (r8 UTC-day rows) stay «הלילה ב-02:00» (Ben 18:36).
  if (day === tomorrow && t === '00:00' && +d > +now) return 'מחר, מחצות';
  if ((day === today || day === tomorrow) && h < 6 && +d > +now) return `הלילה ב-${t}`;
  if (day === today) return `היום ב-${t}`;
  if (day === tomorrow) return `מחר ב-${t}`;
  return `ב-${dmy(day)} בשעה ${t}`;
}
const plural = (n: number, one: string, two: string, many: string) => n === 1 ? one : n === 2 ? two : `${n} ${many}`;
/** r5: a relative countdown in seconds -> Hebrew: «45 שניות» · «5 דקות» · «שעתיים ודקה» · «3 שעות ו-30 דקות» (minutes rounded up) */
export function countdown(s: number): string {
  s = Math.max(0, Math.ceil(s));
  if (s < 90) return `${s} שניות`;
  const m = Math.ceil(s / 60); if (m < 90) return `${m} דקות`;
  const h = Math.floor(m / 60), r = m % 60;
  const hs = plural(h, 'שעה', 'שעתיים', 'שעות');
  return r ? `${hs} ו${r === 1 ? 'דקה' : `-${r} דקות`}` : hs;
}
/** Israel UTC offset in minutes at an instant (120 winter / 180 summer) */
export function ilOffset(d: Date): number {
  const p = new Intl.DateTimeFormat('en-US', { timeZone: TZ, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
    .formatToParts(d).reduce((a, x) => (a[x.type] = x.value, a), {} as Record<string, string>);
  return Math.round((Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute) - Math.floor(+d / 60000) * 60000) / 60000);
}
/** r5: the clock changes between now and `iso` (DST nights of the resets_at table): 'winter' (+03:00 -> +02:00) | 'summer' | null */
export function clockChange(iso: string | null | undefined, now = new Date()): 'winter' | 'summer' | null {
  const d = iso ? new Date(iso) : null; if (!d || isNaN(+d) || +d <= +now) return null;
  const a = ilOffset(now), b = ilOffset(d);
  return a === b ? null : b < a ? 'winter' : 'summer';
}
/** r5: «הלילה ב-02:00 (בעוד 3 שעות ו-30 דקות)» + the DST note; '' when the time is unknown */
export function whenWithCountdown(iso: string | null | undefined, now = new Date()): string {
  const w = atText(iso, now); if (!w) return '';
  const left = Math.max(0, Math.ceil((+new Date(iso!) - +now) / 1000));
  const cc = clockChange(iso, now);
  return `${w}${left ? ` (בעוד ${countdown(left)})` : ''}${cc ? `, אחרי המעבר לשעון ${cc === 'winter' ? 'חורף' : 'קיץ'}` : ''}`;
}
/** r7: Israeli (daily-limited) store for this URL? (from GET /stores hosts; no hardcoded list) */
export function isDailyLimitedUrl(url: string, stores: Store[] | null): boolean {
  // same rule as the server's stores.detect: exact hostname in the store's `hosts`
  let h: string; try { h = new URL(url.trim()).hostname.toLowerCase().replace(/\.$/, ''); } catch { return false; }
  return (stores ?? []).some(s => s.daily_limited && (s.hosts ?? (s.host ? [s.host] : [])).includes(h));
}
export function label(L: Labels | null, kind: keyof Labels, code: string | null | undefined, inline?: string | null): string {
  if (!code) return '';
  return inline || L?.[kind]?.[code] || FALLBACK[kind]?.[code] || code;
}
export const problemOf = (e: unknown): PwProblem => e instanceof ApiError ? e.problem as PwProblem : { title: 'שגיאה', status: 0, code: 'unknown' };
/** seconds to wait from a 429: body retry_after_s, else the Retry-After header (client.api() puts it in retryAfter) */
export const retryAfter = (p: PwProblem): number | null => { const v = Number(p.retry_after_s ?? p.retryAfter); return Number.isFinite(v) && v > 0 ? Math.ceil(v) : null; };

/* ---------- formatting ---------- */
const SYM: Record<string, string> = { ILS: '₪', USD: '$', EUR: '€', GBP: '£' };
export function money(cur: string | null | undefined, v: number | null | undefined, signed = false): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const a = Math.abs(v), dec = a % 1 || cur !== 'ILS' ? 2 : 0;
  const s = (cur && SYM[cur] ? SYM[cur] : cur ? cur + ' ' : '') + a.toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec });
  return (signed && v < 0 ? '\u2212' : signed && v > 0 ? '+' : '') + s;
}
export const pctText = (p: number) => (p < 0 ? '\u2212' : p > 0 ? '+' : '') + Math.abs(p).toFixed(1) + '%';
export const curSym = (cur: string | null | undefined) => (cur && SYM[cur]) || cur || '';
const TZ = 'Asia/Jerusalem';
const ymd = (d: Date) => d.toLocaleDateString('en-CA', { timeZone: TZ });
/** "2027-03-25" + 1 -> "2027-03-26" (pure calendar arithmetic, no clock) */
const addDays = (day: string, n: number) => new Date(Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10) + n)).toISOString().slice(0, 10);
/** "היום 06:21" / "מחר 06:00" / "27.10 06:24" in Israel time */
export function when(iso: string | null | undefined, now = new Date()): string {
  if (!iso) return '—';
  const d = new Date(iso); if (isNaN(+d)) return '—';
  const hm = d.toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: TZ });
  // r5: calendar days, not now ± 24 h (on the March DST evening now + 24 h already lands on the day after tomorrow)
  const day = ymd(d), today = ymd(now), tomorrow = addDays(today, 1), yesterday = addDays(today, -1);
  const dm = day === today ? 'היום' : day === tomorrow ? 'מחר' : day === yesterday ? 'אתמול' : dmy(day);
  return `${dm} ${hm}`;
}
/** "2026-10-28" -> "28.10" */
export const dmy = (date: string | null | undefined) => date && /^\d{4}-\d{2}-\d{2}/.test(date) ? `${date.slice(8, 10)}.${date.slice(5, 7)}` : '';
/** only https store links are opened (the kit canonicalises; this is the UI's own belt) */
export const safeHttps = (u: unknown): u is string => { try { const x = new URL(String(u)); return x.protocol === 'https:' && !x.username && !x.password; } catch { return false; } };
/** r4 GAPS-6: image_url is always null (no hotlinking; CSP img-src 'self'). Kept as a guard for a possible same-origin thumbnail later. */
export const safeImg = (u: unknown): u is string => typeof u === 'string' && (u.startsWith('/') && !u.startsWith('//') || u.startsWith('data:image/'));
/** price input: "4", "4.5", "4,50", "1,299.90" -> number; '' -> null; anything else -> NaN */
export function parsePrice(s: string): number | null {
  const t = s.trim().replace(/[₪$€£\s]/g, ''); if (!t) return null;
  const n = /^\d{1,3}(,\d{3})+(\.\d{1,2})?$/.test(t) ? Number(t.replace(/,/g, '')) : /^\d+([.,]\d{1,2})?$/.test(t) ? Number(t.replace(',', '.')) : NaN;
  return n > 0 && n <= 10_000_000 ? n : NaN;
}
// r7: `deferred` is planned (not a problem) -> known, NOT in «דורש טיפול»
const ATTENTION = new Set<string>(['not_found', 'unsupported', 'currency_changed', 'paused_credit_guard', 'paused_unlocker_daily', 'zone_suspended', 'paused_unlocker_errors', 'error']);
const KNOWN = new Set<string>([...ATTENTION, 'pending', 'tracking', 'price_down', 'price_up', 'target_hit', 'out_of_stock', 'deferred']);
export const isKnownStatus = (s: string) => KNOWN.has(s);
/** «דורש טיפול»: the known problem/paused statuses, plus any unknown status whose reading is stale */
export const needsAttention = (it: Pick<Item, 'status' | 'current_is_stale'>) => ATTENTION.has(it.status) || (!KNOWN.has(it.status) && it.current_is_stale);
/** store name: Hebrew first (r4 GAPS-1), English as the fallback */
export const storeName = (it: Pick<Item, 'store_name' | 'store_name_he'>) => it.store_name_he || it.store_name;
