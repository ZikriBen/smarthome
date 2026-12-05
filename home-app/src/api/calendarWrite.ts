/** calwrite data layer: the ONLY file that knows the wire format of the kit's two calendar write routes (kit contract v1 by גבאי,
 *  /workspace/deploy-hermes-live-kit-calwrite-gabai/CONTRACT.md). POST /api/v1/calendar/events · DELETE /api/v1/calendar/events/{calendarRef}/{eventRef}.
 *  Every write is a CC PROPOSAL: always 202 + a pending CC approval card (TTL 900 s); nothing changes until Ben taps אשר on that card
 *  (POST /api/v1/approvals/{id}/decision, the existing route). One Idempotency-Key per user action, reused only on a retry of it. */
import { api, ApiError } from './client';
import type { Approval } from '../chat/types';

export interface NewEvent { calendar_id: string; title: string; all_day: boolean; start: string; end: string; location?: string }
export type WriteResult =
  | { kind: 'pending'; approvalId: string; approval: Approval | null; expiresAt: string | null; again?: boolean }
  | { kind: 'stale' }                                                         // refs reset (kit restart / 1 h): refetch, "האירוע עודכן, נסה שוב"
  | { kind: 'invalid'; field: string | null; reason: string | null }
  | { kind: 'rate_limited'; retryAfter: number; code: string }
  | { kind: 'problem'; status: number; code: string; msg: string; title: string };

/** Hebrew text per problem code (contract §4). */
export const CODE_MSG: Record<string, [string, string]> = {
  csrf_failed: ['הבקשה נחסמה', 'הדף צריך רענון (בדיקת אבטחה). לא בוצע שינוי.'],
  idempotency_mismatch: ['הבקשה השתנתה באמצע', 'נסה לשמור שוב.'],
  in_progress: ['הבקשה הקודמת עוד בטיפול', 'רגע, עוד לא התקבלה תשובה ממרכז הבקרה.'],
  too_many_pending: ['יש כבר 5 בקשות שמחכות לאישור', 'אשר או דחה אותן בראש היומן, ואז נסה שוב.'],
  rate_limited: ['יותר מדי בקשות ברצף', 'אפשר לנסות שוב בעוד דקה.'],
  upstream_rejected: ['מרכז הבקרה סירב לבקשה', 'לא בוצע שינוי ביומן.'],
  calendar_writes_off: ['הוספה ומחיקה כבויות כרגע', 'מרכז הבקרה או האישורים מהאתר כבויים. אפשר לבקש בצ׳אט.'],
  calendar_unavailable: ['היומן לא זמין כרגע', 'מרכז הבקרה לא הצליח לגשת ליומן. לא בוצע שינוי. אפשר לנסות שוב בעוד רגע.'],
  unauthorized: ['צריך להיכנס מחדש', 'פג תוקף הגישה. רענן את הדף.'],
  network: ['אין חיבור לשרת הבית', 'לא בוצע שינוי. בדוק את החיבור ונסה שוב.'],
};
const prob = (status: number, code: string): WriteResult => {
  const [title, msg] = CODE_MSG[code] ?? ['משהו השתבש', `השרת החזיר ${status}. לא בוצע שינוי.`];
  return { kind: 'problem', status, code, title, msg };
};

export function uuid(): string {
  const c = globalThis.crypto as Crypto;
  if (typeof c.randomUUID === 'function') return c.randomUUID();
  const b = c.getRandomValues(new Uint8Array(16)); b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
  const h = [...b].map(x => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

function mapErr(e: unknown): WriteResult {
  if (!(e instanceof ApiError) || e.status === 0) return prob(0, 'network');
  const p = e.problem as any, code = String(p.code ?? p.error ?? '');
  if (e.status === 400) {
    if (p.reason === 'unknown' && (p.field === 'calendar_id' || p.field === 'event_id')) return { kind: 'stale' };
    return { kind: 'invalid', field: typeof p.field === 'string' ? p.field : null, reason: typeof p.reason === 'string' ? p.reason : null };
  }
  if (e.status === 401) return prob(401, 'unauthorized');
  if (e.status === 404) return { kind: 'stale' };
  if (e.status === 409 && code === 'already_pending' && p.approval) return { kind: 'pending', approvalId: p.approval.id, approval: p.approval, expiresAt: p.approval.expiresAt ?? null, again: true };
  if (e.status === 429) return { kind: 'rate_limited', code: code || 'rate_limited', retryAfter: Math.max(1, Math.min(600, Number(p.retryAfter ?? p.retry_after) || 60)) };
  if (e.status === 403) return prob(403, 'csrf_failed');
  return prob(e.status, code);
}
function mapOk(r: any): WriteResult {
  if (r && r.status === 'pending_approval' && typeof r.approvalId === 'string')
    return { kind: 'pending', approvalId: r.approvalId, approval: r.approval ?? null, expiresAt: r.expiresAt ?? r.approval?.expiresAt ?? null };
  return prob(502, 'upstream_rejected');   // v1 has no 201/204: anything else is unexpected
}

export interface CalendarWriter {
  create(ev: NewEvent, key: string): Promise<WriteResult>;
  remove(calendarRef: string, eventRef: string, key: string): Promise<WriteResult>;
  approval(id: string): Promise<Approval>;
  decide(id: string, decision: 'approve' | 'deny', nonce?: string): Promise<Approval>;
}
export class HttpCalendarWriter implements CalendarWriter {
  async create(ev: NewEvent, key: string) {
    try { return mapOk(await api<any>('/calendar/events', { json: ev, idempotencyKey: key })); } catch (e) { return mapErr(e); }
  }
  async remove(calendarRef: string, eventRef: string, key: string) {
    try { return mapOk(await api<any>(`/calendar/events/${encodeURIComponent(calendarRef)}/${encodeURIComponent(eventRef)}`, { method: 'DELETE', idempotencyKey: key })); } catch (e) { return mapErr(e); }
  }
  approval(id: string) { return api<Approval>(`/approvals/${encodeURIComponent(id)}`); }
  async decide(id: string, decision: 'approve' | 'deny', nonce?: string) {
    try { return await api<Approval>(`/approvals/${encodeURIComponent(id)}/decision`, { json: { decision, via: 'web', ...(nonce ? { nonce } : {}) } }); }
    catch (e) { if (e instanceof ApiError && e.problem.approval) return e.problem.approval as Approval; throw e; }
  }
}

/* ---------------- time helpers (Asia/Jerusalem wall time -> ISO with the right offset, DST-safe) ---------------- */
const IL = 'Asia/Jerusalem';
const wallParts = (t: number) => {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: IL, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
    .formatToParts(new Date(t)).filter(x => x.type !== 'literal').map(x => [x.type, Number(x.value)]));
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
};
/** offset (minutes) of Asia/Jerusalem at instant t */
export const ilOffsetMin = (t: number) => Math.round((wallParts(t) - t) / 60000);
/** "2026-10-27" + "10:30" (Israel wall time) -> "2026-10-27T10:30:00+02:00" */
export function ilIso(date: string, time: string): string {
  const [y, m, d] = date.split('-').map(Number), [hh, mm] = time.split(':').map(Number);
  const guess = Date.UTC(y, m - 1, d, hh, mm);
  let off = ilOffsetMin(guess - ilOffsetMin(guess) * 60000);
  const o = Math.abs(off), sign = off < 0 ? '-' : '+';
  return `${date}T${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}:00${sign}${String(Math.floor(o / 60)).padStart(2, '0')}:${String(o % 60).padStart(2, '0')}`;
}
/** today's date / the next round hour in Israel: defaults for the form */
export function ilNow(now = Date.now()) {
  const w = new Date(wallParts(now));
  const iso = (x: Date) => x.toISOString().slice(0, 10);
  const next = new Date(w.getTime()); next.setUTCMinutes(0, 0, 0); next.setUTCHours(next.getUTCHours() + 1);
  const end = new Date(next.getTime() + 3600_000);
  const hm = (x: Date) => x.toISOString().slice(11, 16);
  return { today: iso(w), date: iso(next), start: hm(next), endDate: iso(end), end: hm(end) };
}
export const addDays = (date: string, n: number) => { const t = new Date(date + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10); };
