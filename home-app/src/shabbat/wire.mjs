// hidur-shabbat-fe-r1: maps עילוי's server JSON (/workspace/shabbat-r1/CONTRACT.md v0.2; was DRAFT v0.1 4934ce7a…) onto the normalized shape
// logic.mjs uses. PURE (no fetch). If the contract changes, only this file changes.
import { weekdayHe, parseTime } from './logic.mjs';
const s = (v, max = 120) => typeof v === 'string' && v.trim() ? v.trim().slice(0, max) : null;
const ymd = (v) => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : null;
const addDay = (d, n) => { const t = new Date(Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10) + n)); return t.toISOString().slice(0, 10); };
/** server kind → logic NOTE_KINDS */
export const KIND = { rosh_chodesh: 'rosh_chodesh', yom_tov: 'yom_tov', chol_hamoed: 'chol_hamoed', minor: 'minor_holiday', fast: 'fast', hanukkah: 'chanukah', purim: 'purim', erev: 'erev_yom_tov' /* v0.2 «ערב פסח» (hidur r2 R1) */ };
/** Ben 11.11: keep HA's Hebrew date EXACTLY as HA writes it («ג' כסלו ה' תשפ"ז»), no conversion. Only a leading weekday prefix
 *  («יום שישי, », «יום ו׳, », «שבת, ») is dropped, because the home screen shows the weekday itself (dateBlock). */
const WEEKDAY_PREFIX = /^(?:יום (?:ראשון|שני|שלישי|רביעי|חמישי|שישי|[א-ו]['\u05f3\u2019])\s*,?|שבת(?: קודש)?\s*,)\s+(?=\S)/;
export function normHebDate(v) {
  if (typeof v !== 'string' || !v.trim()) return null;
  return v.trim().replace(WEEKDAY_PREFIX, '');
}
const dm = (d) => `${+d.slice(8, 10)}.${+d.slice(5, 7)}`;
/** hidur r3 (Ben 11.11): Chanukah day n of 8 → tonight's candle «נר רביעי הערב» (CC's day switches at midnight IL, so «הערב» = this evening;
 *  after nightfall the line still names the candle lit tonight). Day 8 = no candle tonight → «יום אחרון». Anything else → no line. */
const ORD = ['', 'ראשון', 'שני', 'שלישי', 'רביעי', 'חמישי', 'שישי', 'שביעי', 'שמיני'];
export function chanukahNote(day, of) {
  if (of !== 8 || !Number.isInteger(day) || day < 1 || day > 8) return null;
  return day === 8 ? 'יום אחרון' : `נר ${ORD[day + 1]} הערב`;
}
/** shabbat-r1f: after tzeit (CC `after_tzeit`) CC's day is already the NEXT Hebrew day, so day n's candle was lit this evening → «נר n הערב» */
export function chanukahTonight(day, of) {
  if (of !== 8 || !Number.isInteger(day) || day < 1 || day > 8) return null;
  return `נר ${ORD[day]} הערב`;
}
/** fasts: CC names them by the date («עשרה בטבת», «שבעה עשר בתמוז», «תשעה באב») → «צום …»; «צום גדליה» / «תענית אסתר» kept */
const fastTitle = (n) => /^(צום|תענית)\s/.test(n) ? n : `צום ${n}`;
const title = (kind, name) => kind === 'fast' ? fastTitle(name) : name;
/** GET /jewish/day → { hebrew_date, events, zmanim } */
export function fromDay(b) {
  const out = { hebrew_date: normHebDate(s(b?.hebrew_date, 60)), events: [], zmanim: null };
  const today = ymd(b?.date);
  const ht = b?.holiday_today, up = b?.upcoming;
  const night = b?.after_tzeit === true;   // r1f: CC's holidays are by the Hebrew day; after tzeit it began this evening (civil date − 1)
  if (today && ht && KIND[ht.kind] && s(ht.name, 60)) {
    // v0.2: multi-day events carry day n of m (2-day RC day 1 = 1/2 → «ומחר יום ב׳»); upcoming is never a continuation of today's event
    const n = Number.isInteger(ht.day) && ht.day >= 1 ? ht.day : 1, m = Number.isInteger(ht.of) && ht.of >= n && ht.of <= 9 ? ht.of : n;
    out.events.push({ kind: KIND[ht.kind], title: title(ht.kind, s(ht.name, 60)), start: addDay(today, 1 - n), end: addDay(today, m - n), note: ht.kind === 'hanukkah' ? (night ? chanukahTonight(ht.day, ht.of) : chanukahNote(ht.day, ht.of)) : null });
  }
  if (up && KIND[up.kind] && s(up.name, 60) && ymd(up.date)) {
    const fc = ymd(up.first_candle);   // Chanukah: count to the first candle (evening before day 1), like the design «חנוכה בעוד 4 ימים · נר ראשון בשישי בערב, 4.12»
    const ud = night && !fc ? addDay(up.date, -1) : up.date;   // r1f: counted from the Hebrew day like CC's `days` (the first candle stays a civil evening)
    const start = fc ?? ud;
    const tonight = fc && today && fc === today;   // the evening before day 1 (CC v0.2 does not send it yet: upcoming.days 0 is skipped server-side)
    const note = tonight ? null : fc ? `נר ראשון ב${weekdayHe(Date.parse(fc + 'T12:00:00Z')).replace(/^יום /, '')} בערב, ${dm(fc)}` : null;
    if (!(out.events[0] && out.events[0].end === ud && out.events[0].kind === KIND[up.kind]))
      out.events.push({ kind: KIND[up.kind], title: title(up.kind, s(up.name, 60)), start, end: fc ? addDay(up.date, 7) : ud, note,
        ...(tonight ? { label: `הערב נר ראשון של ${s(up.name, 60)}` } : {}) });
  }
  const sh = b?.shabbat;
  if (sh && typeof sh === 'object') {
    out.zmanim = { available: true, kind: sh.kind === 'hag' ? 'yom_tov' : 'shabbat', title: s(sh.title, 60) ?? '', parasha: s(b?.parasha, 40),
      hebrew_range: s(sh.hebrew_range, 60) ?? out.hebrew_date?.replace(/(?:\s+ה['\u05f3])?\s+\S+$/, '') ?? null /* v0.2 «ג׳–ד׳ בכסלו»; older server: the day without the year (and HA's «ה'»), style kept */, location: s(b?.location, 40),
      candle_lighting: s(sh.candle_lighting, 40), havdalah: s(sh.havdalah, 40), source: s(sh.source, 10) };
  } else if (b && b.ha_available === false) out.zmanim = { available: false, kind: 'shabbat', title: '', candle_lighting: null, havdalah: null };
  return out;
}
/** TaskList → { tasks (normalized) | null, candle (ms|null, never a guessed fallback) } */
export function fromTaskList(l) {
  if (!l || typeof l !== 'object') return { tasks: null, candle: null };
  const cs = l.candle_lighting_source, candle = cs === 'ha' || cs === 'cache' ? parseTime(l.candle_lighting) : null;
  const inst = l.instance;
  if (!inst || l.issur_melacha === true || !ymd(inst.date) || !Array.isArray(inst.items)) return { tasks: null, candle };
  // hidur r3 (Ben 11.11, CONTRACT v0.3): a checked row shows ONLY the checkmark — done_by / done_at are not read at all (no name, no time)
  const items = inst.items.filter(i => i && s(i.id, 64) && s(i.text, 60)).map(i => ({ id: String(i.id), text: s(i.text, 60), checked: i.done === true }));
  return { tasks: { instance: inst.date, rev: Number.isFinite(l.rev) ? l.rev : 0, items, announced: inst.announced === true }, candle };
}
