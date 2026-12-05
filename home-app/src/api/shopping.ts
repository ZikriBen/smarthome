/** קניות data layer (Ben 16:27 IL: real list, add/remove, compare prices, carts at Rami Levy / Shufersal / Super-Hist).
 *  The ONLY file that knows the wire format of the kit's 10 shopping rows:
 *   - the 7 CC 0017 list rows (WEB-SCREEN-SPEC.md sha 898c4ed9…): GET /shopping/list, POST /shopping/{add,update,check,uncheck,remove,clear-checked};
 *   - the 3 compare/cart rows of CC 0024 (/workspace/ilui-shopping/CONTRACT.md v1.0, sha 5e695553…): POST /shopping/compare,
 *     GET /shopping/compare-status[?job_id=], POST /shopping/cart (normalizeJob / normalizeCart below; proxy.py SHOP_CONTRACT block).
 *  Live kit: same-origin calls only (the kit adds the callback token). Nothing is stored in localStorage / sessionStorage / the URL.
 *  Cart links: only https URLs with the store's own prefix are rendered (the kit filters too). A Super-Hist cart is ALWAYS a CC approval
 *  card (pending_approval + approval id); the screen never approves anything by itself. */
import { api, ApiError, csrfToken } from './client';

/** /api/v1/shopping/* calls. Same as client.api() (same-origin, CSRF header on writes), but a CC pass-through error body ({"error": …, + list /
 *  retry_after / job_id / rev}, CONTRACT 0024 §0) is KEPT as the problem (client.api() keeps only bodies that carry `code`). */
async function sapi<T>(path: string, json?: unknown): Promise<T> {
  const post = json !== undefined; const headers = new Headers({ accept: 'application/json' });
  if (post) { headers.set('content-type', 'application/json'); headers.set('x-csrf-token', csrfToken()); }
  let r: Response;
  try { r = await fetch('/api/v1' + path, { method: post ? 'POST' : 'GET', headers, credentials: 'same-origin', body: post ? JSON.stringify(json) : undefined }); }
  catch (e) { throw new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network', detail: String(e) }); }
  const body = (r.headers.get('content-type') ?? '').includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) {
    const b = body && typeof body === 'object' && !Array.isArray(body) ? body : {};
    const code = typeof b.code === 'string' ? b.code : typeof b.error === 'string' ? b.error : `http_${r.status}`;
    const ra = Number(b.retry_after ?? b.retryAfter ?? r.headers.get('retry-after')) || undefined;
    throw new ApiError({ ...b, title: typeof b.title === 'string' ? b.title : r.statusText || 'שגיאה', status: r.status, code, ...(ra ? { retryAfter: ra, retry_after: ra } : {}) });
  }
  return body as T;
}
import type { Approval } from '../chat/types';
export { ApiError };

export type Unit = 'unit' | 'kg' | null;
export interface Item { id: string; item: string; qty: number | null; unit: Unit; note: string; category: string | null; checked: boolean; addedBy: string; rev: number }
export interface ShopList { rev: number; unchecked: Item[]; checked: Item[]; counts: { unchecked: number; checked: number }; undo: { kind: string; count: number } | null }
export type SiteId = 'super_hist' | 'rami_levy' | 'shufersal';
export const SITES: SiteId[] = ['super_hist', 'rami_levy', 'shufersal'];
export const SITE_NAME: Record<SiteId, string> = { super_hist: 'הסופר החברתי', rami_levy: 'רמי לוי', shufersal: 'שופרסל' };
/** what a cart link does on each site (links.py, verified by Ben 19.10) */
export const SITE_CART_NOTE: Record<SiteId, string> = {
  super_hist: 'העגלה מתמלאת רק אחרי שתאשר בכרטיס. לא מזמין ולא משלם.',
  rami_levy: 'הקישור מחליף את העגלה של רמי לוי בדפדפן הזה.',
  shufersal: 'הקישור מוסיף לעגלה הקיימת בשופרסל (לוחצים שם ״הוסף לסל״).',
};
export const CART_PREFIX: Record<SiteId, string> = {
  rami_levy: 'https://www.rami-levy.co.il/he/basket?', shufersal: 'https://www.shufersal.co.il/online/he/affiliate?', super_hist: 'https://super-hist.co.il/',
};
export const cartUrlOk = (site: SiteId, u: unknown): u is string =>
  typeof u === 'string' && u.length <= 4000 && u.startsWith(CART_PREFIX[site]) && !/[\s\u0000-\u001f\u007f<>"'\\]/.test(u);

export type SiteStatus = 'ok' | 'error' | 'blocked' | 'skipped' | 'login_required';
export interface SiteResult {
  site: SiteId; name: string; status: SiteStatus; reason: string | null; found: number | null; missing: number | null; total: number | null;
  commonTotal: number | null; delta: number | null; cartKind: 'link' | 'approval'; cartAvailable: boolean; replacesCart: boolean | null;
}
export type CellState = 'ok' | 'substituted' | 'review' | 'choice' | 'missing';
export interface Cell { state: CellState; name: string | null; pack: string | null; price: number | null; qty: number | null; cost: number | null; note: string | null }
export interface Result {
  sites: SiteResult[]; commonItems: number; cheapest: { site: SiteId; commonTotal: number } | null; savings: { amount: number; vs: SiteId } | null;
  recommended: { superHist: { lines: number; total: number | null } | null; other: { site: SiteId; lines: number; itemsTotal: number | null; fee: number | null; final: number | null } | null };
  items: { item: string; listText: string; qty: number | null; perSite: Partial<Record<SiteId, Cell>> }[];
  differs: { item: string; packs: Partial<Record<SiteId, string | null>> }[];
  missing: { item: string; sites: SiteId[] }[];
  substituted: { item: string; site: SiteId; got: string; note: string }[];
  review: { item: string; site: SiteId | null; reason: string }[];
}
export type ShCartStatus = 'pending_approval' | 'denied' | 'expired' | 'approved' | 'running' | 'done' | 'partial' | 'failed' | 'login_required' | 'unverified' | 'no_changes';
export interface ShCart { status: ShCartStatus; headline: string; expectedTotal: number | null; changes: number; skipped: { name: string; reason: string }[]; written: number | null; failed: number | null; cartUrl: string | null }
export interface Job {
  jobId: string; status: 'running' | 'done' | 'failed'; error: string | null; elapsed: number; eta: number; retryAfter: number;
  sites: SiteId[]; snapshotRev: number | null; snapshotCount: number; result: Result | null; shCart: ShCart | null;
}
/** CC 0024.1 adds an OPTIONAL `limit` to its 429 bodies. Without it the screen does not guess which limit it was (neutral text). */
export type RateLimit = 'gap' | 'hourly' | 'proposal_cap';
export const rateLimitOf = (b: any): RateLimit | null => (b && ['gap', 'hourly', 'proposal_cap'].includes(b.limit) ? b.limit : null);
/** "N שניות" up to 90 s, "N דק׳" above (rounded up) */
export const waitText = (s: number) => (s <= 90 ? `${s} שניות` : `${Math.ceil(s / 60)} דק׳`);
export type CompareStart = { kind: 'job'; job: Job; reused: string | null } | { kind: 'empty' } | { kind: 'busy'; jobId: string | null; retryAfter: number }
  | { kind: 'changed'; rev: number | null } | { kind: 'rate'; retryAfter: number; limit: RateLimit | null };
export type CartResult =
  | { kind: 'links'; site: SiteId; urls: string[]; notInLink: string[]; note: string; itemsInLink: number }
  | { kind: 'approval'; status: ShCartStatus; approvalId: string | null; approval: Approval | null; created: boolean; headline: string; expectedTotal: number | null; changes: number; skipped: { name: string; reason: string }[]; cartUrl: string | null }
  | { kind: 'login' }
  | { kind: 'problem'; status: number; code: string; title: string; msg: string };

const obj = (v: unknown): Record<string, any> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {};
const str = (v: unknown, max = 200) => typeof v === 'string' ? v.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, max) : '';
const num = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? v : null;
const int = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? Math.max(0, Math.round(v)) : 0;
const site = (v: unknown): SiteId | null => SITES.includes(v as SiteId) ? v as SiteId : null;

export function normalizeItem(raw: unknown): Item | null {
  const e = obj(raw); const id = str(e.id, 64); const name = str(e.item, 200) || str(e.text, 200);
  if (!id || !name) return null;
  const q = num(e.qty);
  return { id, item: name, qty: q != null && q > 0 ? q : null, unit: e.unit === 'kg' ? 'kg' : e.unit === 'unit' ? 'unit' : null, note: str(e.note, 200),
    category: str(e.category, 60) || null, checked: e.checked === true, addedBy: str(e.added_by, 20), rev: int(e.rev) };
}
export function normalizeList(raw: unknown): ShopList | null {
  const l = obj(raw); if (typeof l.rev !== 'number' || !Array.isArray(l.unchecked) || !Array.isArray(l.checked)) return null;
  const u = l.unchecked.map(normalizeItem).filter(Boolean) as Item[]; const c = l.checked.map(normalizeItem).filter(Boolean) as Item[];
  const undo = obj(l.undo);
  return { rev: int(l.rev), unchecked: u.map(x => ({ ...x, checked: false })), checked: c.map(x => ({ ...x, checked: true })),
    counts: { unchecked: u.length, checked: c.length }, undo: typeof undo.kind === 'string' ? { kind: undo.kind, count: int(undo.count) } : null };
}
const SITE_ST: SiteStatus[] = ['ok', 'error', 'blocked', 'skipped', 'login_required'];
const CELL_ST: CellState[] = ['ok', 'substituted', 'review', 'choice', 'missing'];
const SH_ST: ShCartStatus[] = ['pending_approval', 'denied', 'expired', 'approved', 'running', 'done', 'partial', 'failed', 'login_required', 'unverified', 'no_changes'];
const arr = (v: unknown, n = 100): unknown[] => Array.isArray(v) ? v.slice(0, n) : [];
const sites = (v: unknown) => [...new Set(arr(v, 3).map(site).filter(Boolean) as SiteId[])];
export const JOB_RE = /^[0-9a-f]{12}$/;

export function normalizeResult(raw: unknown): Result | null {
  const r = obj(raw); const ss = obj(r.sites);
  const list: SiteResult[] = SITES.filter(id => id in ss).map(id => {
    const x = obj(ss[id]); const c = obj(x.cart); const status = SITE_ST.includes(x.status) ? x.status as SiteStatus : 'error';
    return { site: id, name: SITE_NAME[id], status, reason: str(x.reason, 200) || null, found: status === 'ok' ? int(x.found) : null, missing: status === 'ok' ? int(x.missing) : null,
      total: status === 'ok' ? num(x.total) : null, commonTotal: status === 'ok' ? num(x.common_total) : null, delta: status === 'ok' ? num(x.delta_vs_cheapest) : null,
      cartKind: id === 'super_hist' ? 'approval' : 'link', cartAvailable: status === 'ok' && c.available === true,
      replacesCart: id === 'super_hist' ? null : typeof c.replaces_cart === 'boolean' ? c.replaces_cart : id === 'rami_levy' };
  });
  if (!list.length) return null;
  const ch = obj(r.cheapest); const chSite = site(ch.site); const chTot = num(ch.common_total);
  const sv = obj(r.savings); const vs = site(sv.most_expensive); const amt = num(sv.vs_most_expensive);
  const rec = obj(r.recommended); const rsh = obj(rec.super_hist); const ro = obj(rec.other); const roSite = site(ro.site);
  const cell = (v: unknown): Cell => { const c = obj(v); return { state: CELL_ST.includes(c.state) ? c.state : 'missing', name: str(c.name, 120) || null, pack: str(c.pack, 40) || null,
    price: num(c.price), qty: num(c.qty), cost: num(c.cost), note: str(c.note, 160) || null }; };
  return {
    sites: list, commonItems: int(r.common_items),
    cheapest: chSite && chTot != null ? { site: chSite, commonTotal: chTot } : null,
    savings: vs && amt != null && amt > 0 ? { amount: amt, vs } : null,
    recommended: { superHist: rec.super_hist && typeof rec.super_hist === 'object' ? { lines: int(rsh.lines), total: num(rsh.total) } : null,
      other: roSite && roSite !== 'super_hist' ? { site: roSite, lines: int(ro.lines), itemsTotal: num(ro.items_total), fee: num(ro.fee), final: num(ro.final) } : null },
    items: arr(r.items, 200).map(x => { const it = obj(x); const per = obj(it.per_site); const perSite: Partial<Record<SiteId, Cell>> = {};
      for (const s of SITES) if (s in per) perSite[s] = cell(per[s]);
      return str(it.item) ? { item: str(it.item), listText: str(it.list_text) || str(it.item), qty: num(it.qty), perSite } : null; }).filter(Boolean) as Result['items'],
    differs: arr(r.differs).map(x => { const d = obj(x); const pk = obj(d.packs); const packs: Partial<Record<SiteId, string | null>> = {};
      for (const s of SITES) if (s in pk) packs[s] = str(pk[s], 40) || null;
      return str(d.item) ? { item: str(d.item), packs } : null; }).filter(Boolean) as Result['differs'],
    missing: arr(r.missing).map(x => { const m = obj(x); return str(m.item) ? { item: str(m.item), sites: sites(m.sites) } : null; }).filter(Boolean) as Result['missing'],
    substituted: arr(r.substituted).map(x => { const m = obj(x); const s = site(m.site); return str(m.item) && s ? { item: str(m.item), site: s, got: str(m.got, 120), note: str(m.note, 160) } : null; }).filter(Boolean) as Result['substituted'],
    review: arr(r.review).map(x => { const m = obj(x); return str(m.item) ? { item: str(m.item), site: site(m.site), reason: str(m.reason, 160) } : null; }).filter(Boolean) as Result['review'],
  };
}
export function normalizeShCart(raw: unknown): ShCart | null {
  const c = obj(raw); if (!SH_ST.includes(c.status)) return null;
  return { status: c.status, headline: str(c.headline, 300), expectedTotal: num(c.expected_total), changes: int(c.changes),
    skipped: arr(c.skipped, 30).map(x => ({ name: str(obj(x).name, 80), reason: str(obj(x).reason, 120) })).filter(x => x.name),
    written: num(c.written), failed: num(c.failed), cartUrl: cartUrlOk('super_hist', c.cart_url) ? c.cart_url : null };
}
export function normalizeJob(raw: unknown): Job | null {
  const j = obj(raw); const id = str(j.job_id, 12);
  // CC 0024 r1 (contract v1.1): 'queued' = the job row exists, the runner not yet registered (a fraction of a second) -> shown as running
  if (j.status === 'queued') j.status = 'running';
  if (!JOB_RE.test(id) || !['running', 'done', 'failed'].includes(j.status)) return null;
  const snap = obj(j.snapshot); const result = j.status === 'done' ? normalizeResult(j.result) : null;
  if (j.status === 'done' && !result) return null;
  const ra = num(j.retry_after);
  return { jobId: id, status: j.status, error: str(j.error, 200) || null, elapsed: int(j.elapsed_seconds), eta: int(j.eta_seconds),
    retryAfter: Math.min(10, Math.max(2, ra ?? 5)), sites: sites(j.sites_requested), snapshotRev: typeof snap.rev === 'number' ? int(snap.rev) : null,
    snapshotCount: int(snap.count), result, shCart: normalizeShCart(j.super_hist_cart) };
}

/** Hebrew text per problem code. */
export const CODE_MSG: Record<string, [string, string]> = {
  csrf_failed: ['הבקשה נחסמה', 'הדף צריך רענון (בדיקת אבטחה). לא בוצע שינוי.'],
  rate_limited: ['יותר מדי בקשות ברצף', 'אפשר לנסות שוב בעוד דקה.'],
  approvals_off: ['אישורים מהאתר כבויים', 'אי אפשר למלא את העגלה בסופר החברתי מכאן. אפשר לבקש מבבא בוט בצ׳אט.'],
  card_unavailable: ['אין כרטיס אישור', 'הבקשה נוצרה במרכז הבקרה אבל אי אפשר להציג אותה כאן. היא תפוג בלי שתבוצע.'],
  job_not_done: ['ההשוואה עוד לא הסתיימה', 'חכה שההשוואה תסתיים ונסה שוב.'],
  unknown_job: ['ההשוואה לא נמצאה', 'הרץ השוואה חדשה.'],
  job_running: ['השוואה אחרת כבר רצה', 'אפשר לנסות שוב בעוד כמה דקות.'],
  proposal_cap: ['נוצלו הניסיונות לעגלה בהשוואה הזו', 'מותר עד 3 ניסיונות למלא את העגלה בסופר החברתי לכל השוואה. הרץ השוואה חדשה ונסה שוב.'],
  request_id_mismatch: ['הבקשה לא תאמה', 'לא בוצע שינוי. רענן את הדף ונסה שוב.'],
  list_changed: ['הרשימה השתנתה', 'מרעננים ומשווים את מה שמוצג עכשיו.'],
  list_empty: ['אין מה להשוות', 'אין פריטים לקנות ברשימה.'],
  site_unavailable: ['האתר לא זמין בהשוואה הזו', 'לאתר הזה אין מוצרים מתאימים בתוצאה. אפשר להשוות שוב.'],
  site_blocked: ['הסופר החברתי חסם זמנית', 'האתר חסם בקשות ל-24 שעות. לא נכתב כלום לעגלה.'],
  site_error: ['קריאת העגלה בסופר החברתי נכשלה', 'לא נכתב כלום לעגלה. אפשר לנסות שוב.'],
  login_required: ['הסופר החברתי דולג', 'לא מחובר לסופר החברתי, לכן הוא לא נכלל. ההשוואה היא בין רמי לוי לשופרסל בלבד.'],
  not_found: ['לא נמצא', 'הפריט או ההשוואה כבר לא קיימים.'],
  cc_unreachable: ['מרכז הבקרה לא זמין', 'לא בוצע שינוי. נסה שוב בעוד רגע.'],
  cc_auth: ['מרכז הבקרה דחה את החיבור', 'החיבור מהאתר לא מוגדר נכון. לא בוצע שינוי.'],
  cc_bad_response: ['תשובה לא צפויה ממרכז הבקרה', 'לא בוצע שינוי.'],
  shopping_unavailable: ['רשימת הקניות לא זמינה כרגע', 'מרכז הבקרה לא עובד כרגע עם הרשימה המקומית.'],
  store_corrupt: ['רשימת הקניות לא זמינה', 'קובץ הרשימה לא קריא. שום דבר לא נמחק.'],
  network: ['אין חיבור לשרת הבית', 'לא בוצע שינוי. בדוק את החיבור ונסה שוב.'],
};
export function problemOf(e: unknown): { status: number; code: string; title: string; msg: string; detail: string; body: any } {
  if (!(e instanceof ApiError) || e.status === 0) { const [title, msg] = CODE_MSG.network; return { status: 0, code: 'network', title, msg, detail: '', body: null }; }
  const p = e.problem as any; const code = String(p.error ?? p.code ?? `http_${e.status}`);
  const [title, msg] = CODE_MSG[code] ?? ['משהו השתבש', `השרת החזיר ${e.status}.`];
  return { status: e.status, code, title, msg, detail: str(p.detail, 200), body: p };
}

export interface ShoppingSource {
  list(): Promise<ShopList>;
  write(op: 'add' | 'update' | 'check' | 'uncheck' | 'remove' | 'clear-checked', body: Record<string, unknown>): Promise<{ list: ShopList; text: string; raw: any }>;
  compare(baseRev: number | null, requestId: string): Promise<CompareStart>;
  /** jobId omitted = the latest web job (null when there is none yet) */
  status(jobId?: string): Promise<Job | null>;
  cart(jobId: string, site: SiteId): Promise<CartResult>;
  approval(id: string): Promise<Approval>;
  decide(id: string, decision: 'approve' | 'deny', nonce?: string): Promise<Approval>;
}
/** A write that answered 4xx/5xx: `list` is set when CC sent the authoritative list with it (404 / 409). */
export class WriteError extends Error {
  constructor(public status: number, public code: string, public title: string, public msg: string, public detail: string, public list: ShopList | null, public conflict: string | null) { super(title); }
}
export function writeErr(e: unknown): WriteError {
  const p = problemOf(e); const b = obj(p.body);
  return new WriteError(p.status, p.code, p.title, p.msg, p.detail, normalizeList(b.list), str(obj(b.conflict).kind, 20) || null);
}

export class HttpShopping implements ShoppingSource {
  async list() { const l = normalizeList(await sapi<unknown>('/shopping/list')); if (!l) throw new ApiError({ title: 'תשובה לא צפויה', status: 502, code: 'cc_bad_response' }); return l; }
  async write(op: string, body: Record<string, unknown>) {
    let r: any;
    try { r = await sapi<any>(`/shopping/${op}`, body); } catch (e) { throw writeErr(e); }
    const list = normalizeList(obj(r).list); if (!list) throw new WriteError(502, 'cc_bad_response', ...CODE_MSG.cc_bad_response, '', null, null);
    return { list, text: str(obj(r).text, 300), raw: r };
  }
  async compare(baseRev: number | null, requestId: string): Promise<CompareStart> {
    try {
      const r = obj(await sapi<any>('/shopping/compare', { request_id: requestId, ...(baseRev != null ? { base_rev: baseRev } : {}) }));
      const job = normalizeJob(r.job); if (!job) throw new ApiError({ title: 'תשובה לא צפויה', status: 502, code: 'cc_bad_response' });
      return { kind: 'job', job, reused: r.created === false ? str(r.reused, 20) || 'running' : null };
    } catch (e) {
      if (!(e instanceof ApiError)) throw e;
      const p = e.problem as any;
      if (e.status === 422 && p.error === 'list_empty') return { kind: 'empty' };
      if (e.status === 409 && p.error === 'job_running') { const id = str(p.job_id, 12); return { kind: 'busy', jobId: JOB_RE.test(id) ? id : null, retryAfter: int(p.retry_after) || 5 }; }
      if (e.status === 409 && p.error === 'list_changed') return { kind: 'changed', rev: num(p.rev) };
      // 429: wait retry_after (body) or Retry-After (header; sapi() copies it into the problem). The limit is named ONLY by CC 0024.1's optional `limit`
      if (e.status === 429) { const ra = Math.min(3600, Math.max(1, int(p.retry_after ?? p.retryAfter) || 60)); return { kind: 'rate', retryAfter: ra, limit: rateLimitOf(p) }; }
      throw e;
    }
  }
  async status(jobId?: string) {
    try {
      const r = obj(await sapi<any>(`/shopping/compare-status${jobId ? `?job_id=${encodeURIComponent(jobId)}` : ''}`));
      const j = normalizeJob(r.job); if (!j) throw new ApiError({ title: 'תשובה לא צפויה', status: 502, code: 'cc_bad_response' }); return j;
    } catch (e) { if (!jobId && e instanceof ApiError && e.status === 404) return null; throw e; }
  }
  async cart(jobId: string, s: SiteId): Promise<CartResult> {
    try { return normalizeCart(await sapi<any>('/shopping/cart', { job_id: jobId, site: s }), s); }
    catch (e) {
      const p = problemOf(e);
      if (p.status === 409 && p.code === 'login_required') return { kind: 'login' };
      // CC 0024 r1 Super-Hist caps: 429 proposal_cap (3 attempts per job -> new compare) has its own text; 429 rate_limited + retry_after
      // (3 per hour, or the kit's own per-minute limit) says when to try again. Never retried automatically.
      const lim = rateLimitOf(p.body);
      if (p.status === 429 && lim === 'proposal_cap' && p.code !== 'proposal_cap') { const [title, msg] = CODE_MSG.proposal_cap; return { kind: 'problem', status: 429, code: 'proposal_cap', title, msg }; }
      if (p.status === 429 && p.code !== 'proposal_cap' && (p.body?.retry_after ?? p.body?.retryAfter)) {
        const ra = Math.max(1, int(p.body.retry_after ?? p.body.retryAfter));
        return { kind: 'problem', status: 429, code: p.code, title: s === 'super_hist' ? 'יותר מדי בקשות לעגלה בסופר החברתי' : p.title,
          msg: `${s === 'super_hist' && lim === 'hourly' ? 'מותר עד 3 בקשות בשעה. ' : ''}אפשר לנסות שוב בעוד ${waitText(ra)}.` };
      }
      return { kind: 'problem', status: p.status, code: p.code, title: p.title, msg: p.msg };
    }
  }
  approval(id: string) { return api<Approval>(`/approvals/${encodeURIComponent(id)}`); }
  async decide(id: string, decision: 'approve' | 'deny', nonce?: string) {
    try { return await api<Approval>(`/approvals/${encodeURIComponent(id)}/decision`, { json: { decision, via: 'web', ...(nonce ? { nonce } : {}) } }); }
    // decided first in Telegram (the card is mirrored there): the kit answers 409 already_decided + the final card -> show it, never decide twice
    catch (e) { if (e instanceof ApiError && e.problem.approval) return { ...(e.problem.approval as Approval), alreadyDecided: true }; throw e; }
  }
}
export function normalizeCart(raw: unknown, s: SiteId): CartResult {
  const r = obj(raw); const bad: CartResult = { kind: 'problem', status: 502, code: 'cc_bad_response', title: CODE_MSG.cc_bad_response[0], msg: CODE_MSG.cc_bad_response[1] };
  if (s === 'super_hist') {
    if (r.kind !== 'approval' || !SH_ST.includes(r.status)) return bad;
    if (r.status === 'pending_approval' && (typeof r.approvalId !== 'string' || !r.approval)) return bad;   // the kit always attaches the card
    return { kind: 'approval', status: r.status, approvalId: typeof r.approvalId === 'string' ? r.approvalId : null, approval: r.approval ?? null, created: r.created === true,
      headline: str(r.headline, 300), expectedTotal: num(r.expected_total), changes: int(r.changes),
      skipped: arr(r.skipped, 30).map(x => ({ name: str(obj(x).name, 80), reason: str(obj(x).reason, 120) })).filter(x => x.name), cartUrl: cartUrlOk('super_hist', r.cart_url) ? r.cart_url : null };
  }
  if (r.kind !== 'link') return bad;
  const urls = arr(r.urls, 12).filter((u: unknown) => cartUrlOk(s, u)) as string[];
  if (!urls.length) return { kind: 'problem', status: 502, code: 'no_link', title: 'אין קישור לעגלה', msg: 'לא התקבל קישור תקין לאתר הזה. לא נפתח שום דבר.' };
  return { kind: 'links', site: s, urls, notInLink: arr(r.not_in_link, 50).map(x => str(x)).filter(Boolean), note: str(r.note, 200), itemsInLink: int(r.items_in_link) };
}

/** Is the קניות tab on? Live kit: the kit's /health says features.shopping === true ONLY when the flag file has a `shopping` line
 *  (and CC + the access cookie). Design / harness build: `?shopping=1` (example data + banner). */
let enabledP: Promise<boolean> | null = null;
export function shoppingEnabled(live: boolean): Promise<boolean> {
  if (!live) return Promise.resolve(new URLSearchParams(location.search).get('shopping') === '1');
  return enabledP ??= api<{ features?: { shopping?: boolean } }>('/health').then(h => h?.features?.shopping === true, () => { enabledP = null; return false; });
}

/** "חלב ×2" / "עגבניות 1.5 ק״ג" */
export const fmtQty = (it: Pick<Item, 'qty' | 'unit'>) => it.qty == null ? '' : it.unit === 'kg' ? `${+it.qty.toFixed(3)} ק״ג` : `×${+it.qty.toFixed(3)}`;
export const ils = (v: number) => `₪${v.toLocaleString('he-IL', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
