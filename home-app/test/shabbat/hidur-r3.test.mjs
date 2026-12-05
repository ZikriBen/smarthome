// hidur-shabbat-fe-r3 (Ben 11.11 via עילוי, CONTRACT v0.3): rows = checkmark only; minor-holiday + fast pills; Chanukah «נר רביעי הערב»;
// parasha only this week (null otherwise → nothing shown, no gap). Pure: wire.mjs + logic.mjs, pinned clocks, Asia/Jerusalem.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { fromDay, fromTaskList, chanukahNote } from '../../src/shabbat/wire.mjs';
import * as L from '../../src/shabbat/logic.mjs';
const F = JSON.parse(fs.readFileSync(new URL('./cc-fixtures.json', import.meta.url), 'utf8'));
const T = (s) => Date.parse(s);
const day = (date, extra = {}) => ({ date, hebrew_date: null, holiday_today: null, upcoming: null, shabbat: null, parasha: null, location: null, ...extra });
const pill = (b, now) => L.pickNote(fromDay(b).events, T(now));

test('1 · a checked row is ONLY a checkmark: no name, no time, whatever done_by carries (v0.2 name or v0.3 kind/me)', () => {
  for (const l of [F.list_for_a, F.check_response_for_a.list]) {
    const { tasks } = fromTaskList(l);
    for (const it of tasks.items) assert.deepEqual(Object.keys(it).sort(), ['checked', 'id', 'text']);
    assert.doesNotMatch(JSON.stringify(tasks), /done_by|done_at|\d\d:\d\d|שם ב|הבוט|אני/);
  }
  const src = ['Shabbat.tsx', 'wire.mjs', 'logic.mjs'].map(f => fs.readFileSync(new URL('../../src/shabbat/' + f, import.meta.url), 'utf8')).join('\n');
  assert.doesNotMatch(src, /checkedMeta|checked_by|checked_at|announced_by|sh-meta|sh-cele-chip|'הבוט'|סומנה ע״י/);
});

test('2a · fasts: kind "fast" today + upcoming, «צום …» label, «צום גדליה» / «תענית אסתר» unchanged', () => {
  let n = pill(day('2026-12-20', { holiday_today: { name: 'עשרה בטבת', kind: 'fast', day: 1, of: 1 } }), '2026-12-20T08:00:00+02:00');
  assert.equal(n.main, 'היום צום עשרה בטבת'); assert.equal(n.sub, ''); assert.equal(n.event.kind, 'fast'); assert.equal(n.today, true);
  n = pill(day('2026-12-17', { upcoming: { name: 'עשרה בטבת', kind: 'fast', date: '2026-12-20', days: 3 } }), '2026-12-17T08:00:00+02:00');
  assert.equal(n.main, 'צום עשרה בטבת בעוד 3 ימים'); assert.equal(n.today, false);
  assert.equal(pill(day('2027-03-22', { holiday_today: { name: 'תענית אסתר', kind: 'fast', day: 1, of: 1 } }), '2027-03-22T08:00:00+02:00').main, 'היום תענית אסתר');
  assert.equal(pill(day('2026-09-15', { upcoming: { name: 'צום גדליה', kind: 'fast', date: '2026-09-16', days: 1 } }), '2026-09-15T08:00:00+03:00').main, 'צום גדליה מחר');
  assert.equal(pill(day('2027-08-11', { upcoming: { name: 'תשעה באב', kind: 'fast', date: '2027-08-12', days: 1 } }), '2027-08-11T08:00:00+03:00').main, 'צום תשעה באב מחר');
});
test('2b · minor holidays: Tu BiShvat + Lag BaOmer (kind "minor"), today and upcoming', () => {
  assert.equal(pill(day('2027-01-23', { holiday_today: { name: 'ט״ו בשבט', kind: 'minor', day: 1, of: 1 } }), '2027-01-23T09:00:00+02:00').main, 'היום ט״ו בשבט');
  assert.equal(pill(day('2027-01-21', { upcoming: { name: 'ט״ו בשבט', kind: 'minor', date: '2027-01-23', days: 2 } }), '2027-01-21T09:00:00+02:00').main, 'ט״ו בשבט בעוד יומיים');
  const lag = pill(day('2027-05-25', { holiday_today: { name: 'ל״ג בעומר', kind: 'minor', day: 1, of: 1 } }), '2027-05-25T09:00:00+03:00');
  assert.equal(lag.main, 'היום ל״ג בעומר'); assert.equal(lag.event.kind, 'minor_holiday'); assert.equal(lag.sub, '');
  assert.equal(pill(day('2027-05-24', { upcoming: { name: 'ל״ג בעומר', kind: 'minor', date: '2027-05-25', days: 1 } }), '2027-05-24T09:00:00+03:00').main, 'ל״ג בעומר מחר');
});
test('2c · national days and unknown kinds never make a pill', () => {
  for (const kind of ['modern', 'national', 'memorial', 'yom_haatzmaut', '', undefined])
    assert.equal(pill(day('2027-05-12', { holiday_today: { name: 'יום העצמאות', kind, day: 1, of: 1 } }), '2027-05-12T09:00:00+03:00'), null, String(kind));
});
test('2d · Chanukah sub-line from day/of: «נר <n+1> הערב», day 8 «יום אחרון», bad day/of → none', () => {
  const ord = ['שני', 'שלישי', 'רביעי', 'חמישי', 'שישי', 'שביעי', 'שמיני'];
  for (let d = 1; d <= 7; d++) assert.equal(chanukahNote(d, 8), `נר ${ord[d - 1]} הערב`);
  assert.equal(chanukahNote(8, 8), 'יום אחרון');
  for (const [d, o] of [[0, 8], [9, 8], [3, 1], [3, undefined], ['3', 8], [2.5, 8]]) assert.equal(chanukahNote(d, o), null, `${d}/${o}`);
  const h3 = day('2026-12-07', { holiday_today: { name: 'חנוכה', kind: 'hanukkah', day: 3, of: 8 } });
  for (const at of ['2026-12-07T08:00:00+02:00', '2026-12-07T19:30:00+02:00', '2026-12-07T23:59:00+02:00']) {   // morning, after nightfall, before midnight
    const n = pill(h3, at); assert.equal(n.main, 'היום חנוכה'); assert.equal(n.sub, 'נר רביעי הערב'); }
  assert.equal(pill(day('2026-12-05', { holiday_today: { name: 'חנוכה', kind: 'hanukkah', day: 1, of: 8 } }), '2026-12-05T20:00:00+02:00').sub, 'נר שני הערב');
  const d8 = pill(day('2026-12-12', { holiday_today: { name: 'חנוכה', kind: 'hanukkah', day: 8, of: 8 } }), '2026-12-12T10:00:00+02:00');
  assert.equal(d8.main, 'היום חנוכה'); assert.equal(d8.sub, 'יום אחרון');
  assert.equal(pill(day('2026-12-07', { holiday_today: { name: 'חנוכה', kind: 'hanukkah' } }), '2026-12-07T08:00:00+02:00').sub, '');   // older server: no day/of → no line
});
test('2e · the first night (evening before day 1): «הערב נר ראשון של חנוכה»; the days before keep «נר ראשון בשישי בערב, 4.12»', () => {
  const up = { name: 'חנוכה', kind: 'hanukkah', date: '2026-12-05', first_candle: '2026-12-04' };
  const eve = pill(day('2026-12-04', { upcoming: { ...up, days: 0 } }), '2026-12-04T09:00:00+02:00');   // needs CC to send days 0 (gap for עילוי)
  assert.equal(eve.main, 'הערב נר ראשון של חנוכה'); assert.equal(eve.sub, ''); assert.equal(eve.today, true);
  const before = pill(day('2026-11-30', { upcoming: { ...up, days: 4 } }), '2026-11-30T09:00:00+02:00');
  assert.equal(before.main, 'חנוכה בעוד 4 ימים'); assert.equal(before.sub, 'נר ראשון בשישי בערב, 4.12');
  assert.equal(pill(day('2026-12-03', { upcoming: { ...up, days: 1 } }), '2026-12-03T09:00:00+02:00').main, 'חנוכה מחר');
});

const FRI = { kind: 'shabbat', title: 'שבת', hebrew_range: 'ג׳–ד׳ בכסלו', candle_lighting: '2026-11-13T16:16:00+02:00', havdalah: '2026-11-14T17:19:00+02:00', source: 'ha' };
test('3a · parasha null (not this week) → the card never says «פרשת», no empty separator', () => {
  const z = fromDay(day('2026-11-13', { shabbat: FRI, parasha: null, location: null })).zmanim;
  for (const at of ['2026-11-13T09:00:00+02:00', '2026-11-13T16:30:00+02:00', '2026-11-14T12:00:00+02:00']) {
    const m = L.cardModel(z, T(at)); assert.ok(m && !m.off);
    assert.doesNotMatch(`${m.title}|${m.sub}`, /פרשת/); assert.doesNotMatch(m.sub, /^\s*·|·\s*$|·\s*·/);
  }
  assert.equal(L.cardModel(z, T('2026-11-14T16:30:00+02:00')).sub, '');   // after candles, no parasha, no location → empty (the line is not rendered)
  const withP = fromDay(day('2026-11-13', { shabbat: FRI, parasha: 'וישלח', location: 'ירושלים' })).zmanim;
  assert.equal(L.cardModel(withP, T('2026-11-13T16:30:00+02:00')).sub, 'פרשת וישלח · ירושלים');   // this week's: shown after candles
});
test('3b · Sunday–Thursday: nothing on the home screen carries a parasha, even if a server sent one', () => {
  const nextFri = { ...FRI, title: 'שבת פרשת וישב', candle_lighting: '2026-11-20T16:13:00+02:00', havdalah: '2026-11-21T17:17:00+02:00' };
  for (const d of ['2026-11-15', '2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19']) {
    const at = T(`${d}T12:00:00+02:00`), x = fromDay(day(d, { parasha: 'וישב', shabbat: nextFri, hebrew_date: 'ה׳ בכסלו תשפ״ז' }));
    assert.equal(L.cardModel(x.zmanim, at), null, d);   // the card exists only from 00:00 of the candle-lighting day
    assert.doesNotMatch(JSON.stringify([L.dateBlock(at, x.hebrew_date), L.pickNote(x.events, at)]), /פרשת|וישב/, d);
  }
  const sat = fromDay(day('2026-11-14', { parasha: 'וישלח', shabbat: FRI }));
  assert.equal(L.cardModel(sat.zmanim, T('2026-11-14T17:30:00+02:00')), null);   // after havdalah: gone, never next week's
});
