/** יומן (calendar tab, phase 1): the kit's GET /api/v1/calendar snapshot + the pure day logic the screen uses.
 *  Read-only. Wire format / contract: api/calendar.ts (the only file to change if the endpoint's JSON changes). All dates are Asia/Jerusalem. */
export const CAL_TZ = 'Asia/Jerusalem';
export const CAL_POLL_MS = 60_000;
export const CAL_STALE_MS = 3 * 60_000;
export const CAL_DAYS = 8;                       // היום + the next 7 days

// the data contract lives in api/calendar.ts (wire format + normalizer + HTTP source); this file is pure day logic + the demo source.
import type { CalEvent, CalSnapshot, CalendarSource } from '../api/calendar';
import { markExample } from '../example';
export type { CalEvent, CalSource, CalSnapshot, CalendarSource } from '../api/calendar';

/* ---------------- dates (Asia/Jerusalem) ---------------- */
const dayFmt = new Intl.DateTimeFormat('en-CA', { timeZone: CAL_TZ, year: 'numeric', month: '2-digit', day: '2-digit' });
/** 'YYYY-MM-DD' of an instant in Israel time. */
export const dayKey = (d: Date | number) => dayFmt.format(d);
/** day key + n days (calendar arithmetic on the date itself, DST-proof). */
export function addDays(key: string, n: number) {
  const [y, m, d] = key.split('-').map(Number); const t = new Date(Date.UTC(y, m - 1, d + n));
  return t.toISOString().slice(0, 10);
}
const hm = new Intl.DateTimeFormat('he-IL', { timeZone: CAL_TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
export const clockIL = (d: Date | number) => hm.format(d);
const longDay = new Intl.DateTimeFormat('he-IL', { timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long' });
/** "יום שני, 26 באוקטובר" for a day key. */
export const dayTitle = (key: string) => longDay.format(new Date(key + 'T12:00:00Z'));
export function dayLabel(key: string, today: string) {
  return key === today ? 'היום' : key === addDays(today, 1) ? 'מחר' : key === addDays(today, 2) ? 'מחרתיים' : '';
}

/** One row on one day. An event that covers several days (all-day ranges, a trip from Friday to Sunday, something that started
 *  yesterday and is still going) appears on EVERY day of the window it covers, with "יום 2 מתוך 3". */
export interface DayItem { ev: CalEvent; key: string; part: 'single' | 'first' | 'middle' | 'last'; dayNo: number; days: number;
  when: string; sortAt: number; allDayRow: boolean; now: boolean; ended: boolean }

/** first and last day key an event covers (all-day end is exclusive in Google; a timed end at exactly 00:00 doesn't cover that day). */
export function span(e: CalEvent): [string, string] | null {
  if (e.allDay) {
    if (!/^\d{4}-\d\d-\d\d$/.test(e.start)) return null;
    const endEx = /^\d{4}-\d\d-\d\d$/.test(e.end) && e.end > e.start ? e.end : addDays(e.start, 1);
    return [e.start, addDays(endEx, -1)];
  }
  const s = Date.parse(e.start), en = Date.parse(e.end);
  if (Number.isNaN(s)) return null;
  const end = Number.isNaN(en) || en < s ? s : en;
  const first = dayKey(s); let last = dayKey(end);
  if (end > s && last > first && dayKey(end - 1) !== last) last = dayKey(end - 1);   // ends exactly at midnight
  return [first, last];
}
const daysBetween = (a: string, b: string) => Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86_400_000);

/** Groups events into `CAL_DAYS` day buckets starting at `today` (keys in Israel time). Hidden calendars are skipped. */
export function buildDays(events: CalEvent[], now: number, hidden: Set<string> = new Set(), nDays = CAL_DAYS) {
  const today = dayKey(now); const keys = Array.from({ length: nDays }, (_, i) => addDays(today, i));
  const out = new Map<string, DayItem[]>(keys.map(k => [k, []]));
  for (const ev of events) {
    if (hidden.has(ev.calendar)) continue;
    const sp = span(ev); if (!sp) continue;
    const [first, last] = sp; const days = daysBetween(first, last) + 1;
    const s = Date.parse(ev.start), en = Date.parse(ev.end);
    for (const key of keys) {
      if (key < first || key > last) continue;
      const dayNo = daysBetween(first, key) + 1;
      const part: DayItem['part'] = days === 1 ? 'single' : key === first ? 'first' : key === last ? 'last' : 'middle';
      let when: string, sortAt: number, allDayRow: boolean;
      if (ev.allDay) { when = 'כל היום'; sortAt = 0; allDayRow = true; }
      else if (part === 'single') { when = `${clockIL(s)}–${clockIL(en)}`; sortAt = s; allDayRow = false; }
      else if (part === 'first') { when = `מ-${clockIL(s)}`; sortAt = s; allDayRow = false; }
      else if (part === 'last') { when = `עד ${clockIL(en)}`; sortAt = 1; allDayRow = false; }   // continues from the day before: first of the timed rows
      else { when = 'כל היום'; sortAt = 0; allDayRow = true; }
      const nowOn = !ev.allDay && s <= now && now < en && key === today;
      const ended = !ev.allDay && key === today && en <= now;
      out.get(key)!.push({ ev, key, part, dayNo, days, when, sortAt, allDayRow, now: nowOn, ended });
    }
  }
  for (const list of out.values()) list.sort((a, b) => Number(b.allDayRow) - Number(a.allDayRow) || a.sortAt - b.sortAt || a.ev.title.localeCompare(b.ev.title, 'he'));
  return keys.map(key => ({ key, items: out.get(key)! }));
}

/** Stable colour per calendar NAME (the proxy never sends ids): FNV-1a hash -> one of 8 distinct hues that read well in light and dark. */
export const CAL_HUES = [215, 25, 140, 320, 265, 50, 185, 0];   // 8 hues picked to look distinct (blue, orange, green, pink, violet, amber, teal, red)
export function calHash(name: string) {
  let h = 0x811c9dc5; for (const ch of name) { h ^= ch.codePointAt(0)!; h = Math.imul(h, 0x01000193) >>> 0; }
  return h;
}
export const calHue = (name: string) => CAL_HUES[calHash(name) % CAL_HUES.length];
/** Hue per calendar for the WHOLE legend: each name starts at its hash slot; if two names land on the same hue, the one later in
 *  name order moves to the next free hue (linear probing). Deterministic for a given set of calendars, and no two of up to
 *  8 calendars share a colour. */
export function calHues(names: string[]) {
  const out = new Map<string, number>(), used = new Set<number>(), N = CAL_HUES.length;
  for (const n of [...new Set(names)].sort()) {
    let i = calHash(n) % N;
    if (used.size < N) while (used.has(i)) i = (i + 1) % N;
    used.add(i); out.set(n, CAL_HUES[i]);
  }
  return out;
}

/* ---------------- example data (design build only, no backend) ---------------- */
export class MockCalendar implements CalendarSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  constructor(private scenario: string) {}
  async fetchSnapshot(): Promise<CalSnapshot> {
    await new Promise(r => setTimeout(r, 300));
    if (this.scenario === 'error') throw new Error('השרת החזיר 502');
    const now = Date.now(), today = dayKey(now), gen = new Date(now).toISOString();
    const at = (d: number, h: number, m = 0) => new Date(Date.parse(addDays(today, d) + `T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00+02:00`)).toISOString();
    const e = (title: string, start: string, end: string, calendar: string, location: string | null = null, allDay = false): CalEvent => ({ title, start, end, allDay, location, calendar });
    const events = this.scenario === 'empty' ? [] : [
      e('כנס בתל אביב', addDays(today, -1), addDays(today, 2), 'עבודה', 'גני התערוכה', true),
      e('יום הולדת לנועה', today, addDays(today, 1), 'משפחה', null, true),
      e('פגישה עם רואה החשבון', new Date(now + 40 * 60_000).toISOString(), new Date(now + 100 * 60_000).toISOString(), 'היומן שלי', 'רחוב יפו 97, ירושלים'),
      e('איסוף מהגן', at(1, 16), at(1, 16, 30), 'משפחה', 'גן רימון'),
      e('חופשה בצפון', addDays(today, 2), addDays(today, 5), 'היומן שלי', 'כנרת', true),
      e('רופא שיניים', at(3, 11, 15), at(3, 12), 'היומן שלי', 'קופת חולים'),
      e('ארוחת שישי אצל ההורים', at(5, 19, 30), at(5, 22), 'משפחה', 'מודיעין'),
    ];
    return { v: 1, generatedAt: gen, windowDays: 8, maxResults: 100, events, truncated: false, calendars: ['היומן שלי', 'משפחה', 'עבודה'],
      partial: false, ttlSeconds: 60, startsNow: true, isExample: true,
      sources: [{ id: 'calendar_events', label: 'אירועים', ok: true, fetchedAt: gen }, { id: 'google_calendars', label: 'יומנים', ok: true, fetchedAt: gen }] };
  }
}
