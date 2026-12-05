/** יומן data layer: the ONLY file that knows the wire format of GET /api/v1/calendar (contract: /workspace/hidur/calendar/CONTRACT.md).
 *  The screen (screens/Calendar.tsx) and the day logic (data/calendar.ts) use only the UI model below (CalEvent / CalSnapshot).
 *  If the data endpoint's JSON changes (גבאי owns it), only `normalizeCalendar()` changes.
 *  Accepted today: (A) the kit reference route's shape (v:1, camelCase, sources[]); (B) the short proposal shape
 *  ({events:[{title,start,end,all_day,location,calendar}], calendars:[{name}], fetched_at, partial, errors[]}). Anything else -> error state. */
import { API } from './client';

/* ---------------- UI model (what the screen renders) ---------------- */
export interface CalEvent { title: string; start: string; end: string; allDay: boolean; location: string | null; calendar: string;
  /** calwrite (kit contract v1, גבאי): id = event `ref`, calendarId = `calendarRef`, writable = `deletable` (opaque refs, never a Google id) */
  id?: string; calendarId?: string; recurring?: boolean; writable?: boolean }
/** calwrite: a calendar the add form may offer (id = `ref`; writable = primary only; non-writable ones are hidden in the form) */
export interface CalListItem { id: string; name: string; writable: boolean }
export interface CalSource { id: 'calendar_events' | 'google_calendars'; label: string; ok: boolean; fetchedAt: string; error?: string }
export interface CalSnapshot {
  v: 1; generatedAt: string; windowDays: number; maxResults: number;
  events: CalEvent[] | null;                     // null = the events source failed (see sources)
  truncated: boolean; calendars: string[] | null; partial: boolean; sources: CalSource[]; ttlSeconds: number;
  startsNow: boolean;                            // the window starts "now": events that already ended earlier today are not included
  isExample?: boolean;
  canWrite?: boolean; calendarList?: CalListItem[];   // calwrite: from `writes` (kit contract v1); absent/false = read-only (no buttons)
}
export interface CalendarSource { fetchSnapshot(signal?: AbortSignal, fresh?: boolean): Promise<CalSnapshot> }

/* ---------------- wire formats ---------------- */
/** (A) kit reference route (proxy.py build_calendar) */
export interface WireRefEvent { title: string; start: string; end: string; allDay: boolean; location: string | null; calendar: string }
export interface WireRef {
  v: 1; generatedAt: string; windowDays: number; maxResults: number; events: WireRefEvent[] | null; truncated: boolean;
  calendars: string[] | null; partial: boolean; sources: CalSource[]; ttlSeconds: number; startsNow: boolean;
}
/** (B) short proposal */
export interface WireShortEvent { title: string; start: string; end: string; all_day: boolean; location?: string | null; calendar: string }
export interface WireShortError { source?: string; code?: string; message?: string }
export interface WireShort {
  events: WireShortEvent[] | null; calendars: { name: string }[] | null; fetched_at: string; partial?: boolean;
  errors?: (WireShortError | string)[]; truncated?: boolean;
}

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const DT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})$/;   // an offset is REQUIRED (no floating local times)
const EMAIL = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+/g;
const txt = (v: unknown, n: number) => (typeof v === 'string' ? v : '').replace(/[\u0000-\u001f\u007f]/g, ' ').replace(EMAIL, '[מייל]').trim().slice(0, n);
/** defence in depth (the server already does this): never show an e-mail address, even if one slips through. */
const calName = (v: unknown) => {
  const raw = (typeof v === 'string' ? v : '').trim();
  if (/^[^@\s]+@[^@\s]+$/.test(raw)) return 'יומן משותף';
  return txt(raw, 60) || 'יומן';
};
function event(e: any): CalEvent | null {
  if (!e || typeof e !== 'object') return null;
  const allDay = (e.allDay ?? e.all_day) === true;
  const ok = (s: unknown) => typeof s === 'string' && (allDay ? DATE : DT).test(s);
  if (!ok(e.start)) return null;
  const loc = txt(e.location, 120);
  const w = e.deletable === true && typeof e.ref === 'string' && REF.test(e.ref) && typeof e.calendarRef === 'string' && REF.test(e.calendarRef)
    ? { id: e.ref, calendarId: e.calendarRef, recurring: e.recurring === true, writable: true } : e.recurring === true ? { recurring: true } : {};
  return { title: txt(e.title, 120) || 'ללא כותרת', start: e.start, end: ok(e.end) ? e.end : e.start, allDay, location: loc || null, calendar: calName(e.calendar), ...w };
}
const REF = /^[A-Za-z0-9_-]{22}$/;
const calList = (a: unknown): CalListItem[] => Array.isArray(a) ? a.slice(0, 50).filter((c: any) => c && typeof c.ref === 'string' && REF.test(c.ref))
  .map((c: any) => ({ id: c.ref, name: calName(c.name), writable: c.writable === true })) : [];
const events = (a: unknown) => Array.isArray(a) ? a.slice(0, 100).map(event).filter((x): x is CalEvent => !!x) : null;
const uniq = (a: string[]) => [...new Set(a)];

export class CalendarShapeError extends Error { constructor() { super('תשובה לא צפויה מהשרת'); } }

/** wire JSON (A or B) -> UI model. Throws CalendarShapeError for anything unrecognized. */
export function normalizeCalendar(raw: unknown): CalSnapshot {
  const j = raw as any;
  if (!j || typeof j !== 'object' || !('events' in j)) throw new CalendarShapeError();
  if (j.v === 1 && Array.isArray(j.sources)) {                       // (A) reference
    const sources: CalSource[] = j.sources.filter((s: any) => s && (s.id === 'calendar_events' || s.id === 'google_calendars'))
      .map((s: any) => ({ id: s.id, label: String(s.label ?? ''), ok: s.ok === true, fetchedAt: String(s.fetchedAt ?? j.generatedAt ?? ''), ...(s.ok === true ? {} : { error: String(s.error ?? 'upstream_error') }) }));
    return { v: 1, generatedAt: String(j.generatedAt ?? new Date().toISOString()), windowDays: Number(j.windowDays) || 8, maxResults: Number(j.maxResults) || 100,
      events: events(j.events), truncated: j.truncated === true,
      calendars: Array.isArray(j.calendars) ? uniq(j.calendars.map(calName)) : null,
      partial: j.partial === true, sources, ttlSeconds: Number(j.ttlSeconds) || 60, startsNow: j.startsNow !== false,
      ...(j.writes === true ? { canWrite: true, calendarList: calList(j.calendarList) } : {}) };
  }
  if (typeof j.fetched_at === 'string') {                            // (B) short proposal
    const errs = (Array.isArray(j.errors) ? j.errors : []).map((x: any) => typeof x === 'string' ? { code: x } : (x ?? {}));
    const errFor = (want: RegExp) => errs.find((x: any) => !x.source || want.test(String(x.source)))?.code;
    const ev = events(j.events);
    const cals = Array.isArray(j.calendars) ? uniq(j.calendars.map((c: any) => calName(typeof c === 'string' ? c : c?.name))) : null;
    const src = (id: CalSource['id'], label: string, ok: boolean, re: RegExp): CalSource =>
      ({ id, label, ok, fetchedAt: j.fetched_at, ...(ok ? {} : { error: String(errFor(re) ?? 'upstream_error') }) });
    const sources = [src('calendar_events', 'אירועים', ev !== null, /event/i), src('google_calendars', 'יומנים', cals !== null, /calendar/i)];
    return { v: 1, generatedAt: j.fetched_at, windowDays: 8, maxResults: 100, events: ev, truncated: j.truncated === true,
      calendars: cals ?? (ev ? uniq(ev.map(e => e.calendar)) : null), partial: j.partial === true || (ev !== null) !== (cals !== null),
      sources, ttlSeconds: 60, startsNow: true };
  }
  throw new CalendarShapeError();
}

export class HttpCalendar implements CalendarSource {
  async fetchSnapshot(signal?: AbortSignal, fresh = false): Promise<CalSnapshot> {
    const r = await fetch(`${API}/calendar${fresh ? '?fresh=1' : ''}`, { signal, credentials: 'same-origin', headers: { accept: 'application/json' } });
    if (!r.ok) { const e = new Error(r.status === 401 ? 'צריך לפתוח מחדש את קישור הגישה' : `השרת החזיר ${r.status}`); (e as any).status = r.status; throw e; }
    return normalizeCalendar(await r.json());
  }
}
