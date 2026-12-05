// hidur-shabbat-fe-r1: PURE logic for the home date block, the holiday / Rosh Chodesh pill, the Shabbat card and the Friday task list.
// No DOM, no network, no Date.now(): every function takes `now` (epoch ms) so node tests can pin the clock. Asia/Jerusalem everywhere.
// Wire shape: see CONTRACT in README-he.md (a PROPOSAL for עילוי; api/shabbat.ts maps the real server JSON onto it).
export const TZ = 'Asia/Jerusalem';
export const NOTE_WINDOW_DAYS = 7;          // Ben 10.11 09:54
export const WARN_MS = 60 * 60 * 1000;      // last hour before candle lighting = warning
export const UNDO_MS = 5000;                // snackbar «ביטול»
/** kinds that may produce the home pill (Ben: Rosh Chodesh, festivals, Chanukah, Purim, fasts; NOT national days) */
export const NOTE_KINDS = new Set(['rosh_chodesh', 'yom_tov', 'erev_yom_tov', 'chol_hamoed', 'chanukah', 'purim', 'fast', 'minor_holiday']);

const partsFmt = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', weekday: 'short', hourCycle: 'h23' });
const WD = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
/** wall-clock parts in Israel */
export function il(now) {
  const p = Object.fromEntries(partsFmt.formatToParts(new Date(now)).map(x => [x.type, x.value]));
  return { y: +p.year, m: +p.month, d: +p.day, h: +p.hour % 24, min: +p.minute, wd: WD[p.weekday], ymd: `${p.year}-${p.month}-${p.day}` };
}
/** whole calendar days from IL date a (YYYY-MM-DD) to b */
export const dayDiff = (a, b) => Math.round((Date.UTC(+b.slice(0, 4), +b.slice(5, 7) - 1, +b.slice(8, 10)) - Date.UTC(+a.slice(0, 4), +a.slice(5, 7) - 1, +a.slice(8, 10))) / 864e5);
/** Israel's UTC offset in hours at `now` (2 winter, 3 summer) */
export function ilOffsetH(now) {
  const p = il(now); return Math.round((Date.UTC(p.y, p.m - 1, p.d, p.h, p.min) - Math.floor(now / 60000) * 60000) / 36e5);
}
export const hhmm = (ms) => { const p = il(ms); return `${String(p.h).padStart(2, '0')}:${String(p.min).padStart(2, '0')}`; };
export const parseTime = (v) => { if (typeof v !== 'string' || !v) return null; const t = Date.parse(v); return Number.isFinite(t) ? t : null; };

/* ---------- gematria (for the Intl fallback: Intl gives «30 בחשוון 5787») ---------- */
const ONES = ['', 'א', 'ב', 'ג', 'ד', 'ה', 'ו', 'ז', 'ח', 'ט'], TENS = ['', 'י', 'כ', 'ל', 'מ', 'נ', 'ס', 'ע', 'פ', 'צ'], HUND = ['', 'ק', 'ר', 'ש', 'ת'];
export function gematria(n) {
  let s = '', h = Math.floor(n / 100) % 10; n %= 100;
  while (h > 4) { s += 'ת'; h -= 4; } s += HUND[h];
  if (n === 15) s += 'טו'; else if (n === 16) s += 'טז'; else s += TENS[Math.floor(n / 10)] + ONES[n % 10];
  return s.length === 1 ? s + '׳' : s.slice(0, -1) + '״' + s.slice(-1);
}
const heFmt = new Intl.DateTimeFormat('he-u-ca-hebrew', { timeZone: TZ, day: 'numeric', month: 'long', year: 'numeric' });
/** «ל׳ בחשוון תשפ״ז» from the device calendar (switches at midnight, not at sunset: shown only when the server has no date) */
export function hebrewDateDevice(now) {
  const p = Object.fromEntries(heFmt.formatToParts(new Date(now)).map(x => [x.type, x.value]));
  const d = parseInt(p.day, 10), y = parseInt(p.year, 10);
  if (!Number.isFinite(d) || !Number.isFinite(y) || !p.month) return null;
  return `${gematria(d)} ב${p.month} ${gematria(y % 1000)}`;
}
const wdFmt = new Intl.DateTimeFormat('he-IL', { timeZone: TZ, weekday: 'long' });
const gFmt = new Intl.DateTimeFormat('he-IL', { timeZone: TZ, day: 'numeric', month: 'long', year: 'numeric' });
export const weekdayHe = (now) => { const w = wdFmt.format(new Date(now)); return w === 'יום שבת' ? 'שבת' : w; };
/** the date block that replaces «fmtDay · fmtTime»: line 1 weekday + Hebrew date, line 2 Gregorian. No clock. */
export function dateBlock(now, hebrewFromServer) {
  const srv = typeof hebrewFromServer === 'string' && hebrewFromServer.trim() ? hebrewFromServer.trim() : null;
  const heb = srv ?? hebrewDateDevice(now);
  return { he: heb ? `${weekdayHe(now)}, ${heb}` : weekdayHe(now), g: gFmt.format(new Date(now)), source: srv ? 'server' : 'device' };
}

/* ---------- the pill: nearest Rosh Chodesh / festival / Chanukah / Purim / fast within 7 days ---------- */
const inDays = (n) => n === 1 ? 'מחר' : n === 2 ? 'בעוד יומיים' : `בעוד ${n} ימים`;
/** events: [{kind, title, start:'YYYY-MM-DD', end?:'YYYY-MM-DD', note?}] → {today, main, sub, event} | null */
export function pickNote(events, now, windowDays = NOTE_WINDOW_DAYS) {
  if (!Array.isArray(events)) return null;
  const today = il(now).ymd; let best = null;
  for (const e of events) {
    if (!e || !NOTE_KINDS.has(e.kind) || typeof e.title !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(e.start ?? '')) continue;
    const end = /^\d{4}-\d{2}-\d{2}$/.test(e.end ?? '') ? e.end : e.start;
    const until = dayDiff(today, e.start), left = dayDiff(today, end);
    if (left < 0 || until > windowDays) continue;
    const k = Math.max(0, until);
    if (!best || k < best.k || (k === best.k && until < best.until)) best = { k, until, e, end };
  }
  if (!best) return null;
  const { e, until, end } = best, isToday = until <= 0;
  let sub = typeof e.note === 'string' && e.note ? e.note : '';
  if (isToday && !sub && end !== today) { const rest = dayDiff(today, end); sub = rest === 1 ? 'ומחר יום ב׳' : ''; }
  return { today: isToday, main: isToday ? (typeof e.label === 'string' && e.label ? e.label : `היום ${e.title}`) : `${e.title} ${inDays(until)}`, sub, event: e };
}

/* ---------- Shabbat / Yom Tov card ---------- */
/** «6 שע׳ ו־55 דק׳», «שעה ו־40 דק׳», «25 דק׳», «פחות מדקה» */
export function durHe(ms) {
  const m = Math.max(0, Math.ceil(ms / 60000)), h = Math.floor(m / 60), r = m % 60;
  if (m < 1) return 'פחות מדקה';
  const hs = h === 1 ? 'שעה' : h === 2 ? 'שעתיים' : `${h} שע׳`;
  return h === 0 ? `${r} דק׳` : r === 0 ? hs : `${hs} ו־${r} דק׳`;
}
/** zmanim → card model or null (= don't render). Shown from 00:00 IL of the candle-lighting day until havdalah.
 *  zmanim missing (HA 503) on a Friday → {off:true} card «זמני השבת לא זמינים כרגע». */
export function cardModel(z, now, { allDone = false, doneCount = 0, total = 0 } = {}) {
  const p = il(now);
  if (!z || z.available === false) return p.wd === 5 ? { off: true } : null;
  const cin = parseTime(z.candle_lighting), cout = parseTime(z.havdalah);
  if (cout != null && now >= cout) return null;                         // after havdalah: gone
  if (cin == null) return p.wd === 5 ? { off: true } : null;            // hide rule: no candle time = no countdown/times, off card on Friday only
  if (dayDiff(p.ymd, il(cin).ymd) > 0) return null;                     // before 00:00 of the candle-lighting day
  const chag = z.kind === 'yom_tov', inside = now >= cin;
  const title = inside && !chag ? 'שבת שלום' : (z.title || (chag ? 'ערב חג' : 'שבת'));
  const sub = inside && !chag ? [z.parasha ? `פרשת ${z.parasha}` : '', z.location].filter(Boolean).join(' · ') : [z.hebrew_range, z.location].filter(Boolean).join(' · ');
  let count;
  if (inside) count = { tone: 'in', icon: 'candle', text: `${chag ? 'החג נכנס' : 'השבת נכנסה'} ב־${hhmm(cin)}` };
  else if (allDone && total > 0) count = { tone: 'ok', icon: 'task_alt', text: `הכל מוכן ${chag ? 'לחג' : 'לשבת'} · ${doneCount} מתוך ${total}` };
  else if (cin - now <= WARN_MS) count = { tone: 'warn', icon: 'warning', text: `עוד ${durHe(cin - now)} להדלקת נרות` };
  else count = { tone: 'neutral', icon: 'schedule', text: `עוד ${durHe(cin - now)} להדלקת נרות` };
  const day = (ms) => ms == null ? '' : weekdayHe(ms).replace(/^יום /, '');
  return { off: false, chag, title, sub, candle: hhmm(cin), candleDay: day(cin), havdalah: cout == null ? null : hhmm(cout), havdalahDay: day(cout),
    outLabel: chag ? 'צאת החג' : 'צאת שבת', count };
}

/* ---------- Friday tasks ---------- */
/** when the list hides if there is no candle time: last cached candle time, else 15:30 (winter, UTC+2) / 18:30 (summer, UTC+3) */
export function fallbackHideAt(now) {
  const p = il(now), hm = ilOffsetH(now) >= 3 ? [18, 30] : [15, 30];
  return Date.UTC(p.y, p.m - 1, p.d, hm[0], hm[1]) - ilOffsetH(now) * 36e5;
}
/** → { mode: 'none' | 'empty' | 'list' | 'done' | 'after_candles', hideAt, done, total, remaining, warn } . UI-only hide logic (no hide endpoint). */
export function tasksModel(tasks, z, now, { cachedCandle = null, holdOpen = false } = {}) {
  const p = il(now);
  if (!tasks || p.wd !== 5 || tasks.instance !== p.ymd) return { mode: 'none' };   // Friday only, today's instance only
  const items = Array.isArray(tasks.items) ? tasks.items : [];
  const total = items.length, done = items.filter(i => i.checked).length, remaining = total - done;
  const cand = parseTime(z?.candle_lighting) ?? (cachedCandle != null && il(cachedCandle).ymd === p.ymd ? cachedCandle : null);
  const hideAt = cand ?? fallbackHideAt(now);
  if (now >= hideAt) return { mode: 'after_candles', hideAt, done, total, remaining };
  if (total === 0) return { mode: 'empty', hideAt, done, total, remaining };
  if (remaining === 0 && !holdOpen) return { mode: 'done', hideAt, done, total, remaining };
  const warn = cand != null && remaining > 0 && hideAt - now <= WARN_MS ? `נשארו ${remaining} · עוד ${durHe(hideAt - now)} להדלקת נרות` : null;
  return { mode: 'list', hideAt, done, total, remaining, warn };
}
/** optimistic toggle (pure). r3: rows carry no who / when (Ben 11.11: only the checkmark) */
export function toggleItem(tasks, id, checked) {
  return { ...tasks, items: tasks.items.map(i => i.id !== id ? i : { ...i, checked }) };
}
/** the «שבת שלום» dialog: once, on the device whose write the server answered with announced_now, and never twice per instance */
export const shouldCelebrate = (res, instance, seenInstance) => !!res && res.announced_now === true && instance !== seenInstance;
/** ms until the next re-render that changes something visible (minute tick, or the exact hide / havdalah moment) */
export function nextTick(now, ...marks) {
  const toMin = 60000 - (now % 60000); let t = toMin;
  for (const m of marks) if (m != null && m > now && m - now < t) t = m - now;
  return Math.max(250, t + 50);
}
