// node --test test/logic.test.mjs  (pure logic; clock pinned; TZ of the test runner is irrelevant: everything is Asia/Jerusalem)
import test from 'node:test'; import assert from 'node:assert/strict';
import * as L from '../../src/shabbat/logic.mjs';
const T = (s) => Date.parse(s);
const Z = { kind: 'shabbat', title: 'שבת פרשת תולדות', parasha: 'תולדות', hebrew_range: 'ג׳–ד׳ בכסלו', location: 'ירושלים', candle_lighting: '2026-11-13T16:00:00+02:00', havdalah: '2026-11-14T17:18:00+02:00' };
const tasks = (n, done, inst = '2026-11-13') => ({ instance: inst, rev: 1, items: Array.from({ length: n }, (_, i) => ({ id: 't' + i, text: 'x' + i, checked: i < done })) });

test('gematria', () => {
  assert.equal(L.gematria(1), 'א׳'); assert.equal(L.gematria(15), 'ט״ו'); assert.equal(L.gematria(16), 'ט״ז'); assert.equal(L.gematria(30), 'ל׳');
  assert.equal(L.gematria(787), 'תשפ״ז'); assert.equal(L.gematria(29), 'כ״ט');
});
test('date block: server Hebrew date wins, Intl he-u-ca-hebrew fallback, no clock', () => {
  const now = T('2026-11-10T09:00:00+02:00');
  assert.deepEqual(L.dateBlock(now), { he: 'יום שלישי, ל׳ בחשוון תשפ״ז', g: '10 בנובמבר 2026', source: 'device' });
  assert.equal(L.dateBlock(now, 'א׳ בכסלו תשפ״ז').he, 'יום שלישי, א׳ בכסלו תשפ״ז');
  assert.equal(L.dateBlock(T('2026-11-14T10:00:00+02:00')).he, 'שבת, ד׳ בכסלו תשפ״ז');
  assert.doesNotMatch(L.dateBlock(now).he + L.dateBlock(now).g, /\d{1,2}:\d{2}/);
  assert.equal(L.dateBlock(T('2026-11-12T23:30:00+02:00')).g, '12 בנובמבר 2026');  // 21:30Z: still the 12th in Israel
});
test('pill: nearest allowed event within 7 days, not national days', () => {
  const now = T('2026-11-27T09:00:00+02:00');
  const ev = [{ kind: 'chanukah', title: 'חנוכה', start: '2026-12-04', note: 'נר ראשון בשישי הבא, 4.12' }, { kind: 'modern', title: 'יום לאומי', start: '2026-11-28' }];
  assert.deepEqual({ ...L.pickNote(ev, now), event: undefined }, { today: false, main: 'חנוכה בעוד 7 ימים', sub: 'נר ראשון בשישי הבא, 4.12', event: undefined });
  assert.equal(L.pickNote(ev, T('2026-11-26T09:00:00+02:00')), null);   // 8 days
  assert.equal(L.pickNote([{ kind: 'rosh_chodesh', title: 'ראש חודש כסלו', start: '2026-11-10', end: '2026-11-11' }], T('2026-11-10T09:00:00+02:00')).main, 'היום ראש חודש כסלו');
  assert.equal(L.pickNote([{ kind: 'rosh_chodesh', title: 'ראש חודש כסלו', start: '2026-11-10', end: '2026-11-11' }], T('2026-11-10T09:00:00+02:00')).sub, 'ומחר יום ב׳');
  assert.equal(L.pickNote([{ kind: 'chanukah', title: 'חנוכה', start: '2026-12-04', end: '2026-12-12' }], T('2026-12-07T09:00:00+02:00')).main, 'היום חנוכה');  // ongoing
  assert.equal(L.pickNote([{ kind: 'fast', title: 'צום עשרה בטבת', start: '2026-12-20' }], T('2026-12-19T09:00:00+02:00')).main, 'צום עשרה בטבת מחר');
  assert.equal(L.pickNote([{ kind: 'purim', title: 'פורים', start: '2027-03-23' }, { kind: 'fast', title: 'תענית אסתר', start: '2027-03-22' }], T('2027-03-20T09:00:00+02:00')).main, 'תענית אסתר בעוד יומיים');
  assert.equal(L.pickNote(null, Date.now()), null);
});
test('durations', () => {
  assert.equal(L.durHe(415 * 6e4), '6 שע׳ ו־55 דק׳'); assert.equal(L.durHe(100 * 6e4), 'שעה ו־40 דק׳'); assert.equal(L.durHe(25 * 6e4), '25 דק׳');
  assert.equal(L.durHe(120 * 6e4), 'שעתיים'); assert.equal(L.durHe(10e3), '1 דק׳'); assert.equal(L.durHe(0), 'פחות מדקה');
});
test('card: visibility window, countdown tones, after candles, havdalah', () => {
  assert.equal(L.cardModel(Z, T('2026-11-12T22:00:00+02:00')), null);                         // Thursday night
  const m = L.cardModel(Z, T('2026-11-13T09:05:00+02:00'));
  assert.equal(m.title, 'שבת פרשת תולדות'); assert.equal(m.candle, '16:00'); assert.equal(m.havdalah, '17:18'); assert.equal(m.candleDay, 'שישי'); assert.equal(m.havdalahDay, 'שבת');
  assert.deepEqual(m.count, { tone: 'neutral', icon: 'schedule', text: 'עוד 6 שע׳ ו־55 דק׳ להדלקת נרות' });
  assert.equal(L.cardModel(Z, T('2026-11-13T15:35:00+02:00')).count.tone, 'warn');
  assert.equal(L.cardModel(Z, T('2026-11-13T14:59:00+02:00')).count.tone, 'neutral');
  const inn = L.cardModel(Z, T('2026-11-13T16:10:00+02:00')); assert.equal(inn.title, 'שבת שלום'); assert.equal(inn.count.text, 'השבת נכנסה ב־16:00'); assert.equal(inn.sub, 'פרשת תולדות · ירושלים');
  assert.equal(L.cardModel(Z, T('2026-11-14T12:00:00+02:00')).title, 'שבת שלום');
  assert.equal(L.cardModel(Z, T('2026-11-14T17:18:00+02:00')), null);
  assert.equal(L.cardModel(Z, T('2026-11-13T14:20:00+02:00'), { allDone: true, doneCount: 8, total: 8 }).count.text, 'הכל מוכן לשבת · 8 מתוך 8');
  const chag = { ...Z, kind: 'yom_tov', title: 'ערב פסח', candle_lighting: '2027-04-21T18:31:00+03:00', havdalah: '2027-04-22T19:51:00+03:00' };
  const c = L.cardModel(chag, T('2027-04-21T10:15:00+03:00')); assert.equal(c.outLabel, 'צאת החג'); assert.equal(c.candleDay, 'רביעי'); assert.equal(c.count.text, 'עוד 8 שע׳ ו־16 דק׳ להדלקת נרות');
});
test('card hide rule when candle time is missing', () => {
  assert.deepEqual(L.cardModel(null, T('2026-11-13T09:00:00+02:00')), { off: true });              // Friday, HA down
  assert.deepEqual(L.cardModel({ ...Z, candle_lighting: null }, T('2026-11-13T09:00:00+02:00')), { off: true });
  assert.equal(L.cardModel(null, T('2026-11-11T09:00:00+02:00')), null);                          // weekday: nothing
  assert.equal(L.cardModel({ ...Z, available: false }, T('2026-11-11T09:00:00+02:00')), null);
});
test('tasks: Friday only, list / done / after candles / warn', () => {
  const fri = T('2026-11-13T09:05:00+02:00');
  assert.equal(L.tasksModel(tasks(8, 3), Z, T('2026-11-12T09:00:00+02:00')).mode, 'none');
  assert.equal(L.tasksModel(tasks(8, 3, '2026-11-06'), Z, fri).mode, 'none');                    // stale instance
  assert.deepEqual(L.tasksModel(tasks(8, 3), Z, fri), { mode: 'list', hideAt: T(Z.candle_lighting), done: 3, total: 8, remaining: 5, warn: null });
  assert.equal(L.tasksModel(tasks(8, 6), Z, T('2026-11-13T15:35:00+02:00')).warn, 'נשארו 2 · עוד 25 דק׳ להדלקת נרות');
  assert.equal(L.tasksModel(tasks(8, 8), Z, fri).mode, 'done');
  assert.equal(L.tasksModel(tasks(8, 8), Z, fri, { holdOpen: true }).mode, 'list');            // undo window / dialog open
  assert.equal(L.tasksModel(tasks(8, 3), Z, T('2026-11-13T16:00:00+02:00')).mode, 'after_candles');
  assert.equal(L.tasksModel(tasks(8, 8), Z, T('2026-11-13T16:00:00+02:00')).mode, 'after_candles');
  assert.equal(L.tasksModel(tasks(0, 0), Z, fri).mode, 'empty');
});
test('tasks: hide fallback without a candle time (cached, else 15:30 winter / 18:30 summer)', () => {
  const noZ = null;
  assert.equal(L.tasksModel(tasks(8, 3), noZ, T('2026-11-13T15:29:00+02:00')).mode, 'list');
  assert.equal(L.tasksModel(tasks(8, 3), noZ, T('2026-11-13T15:30:00+02:00')).mode, 'after_candles');
  assert.equal(L.tasksModel(tasks(8, 3), noZ, T('2026-11-13T15:10:00+02:00'), { cachedCandle: T('2026-11-13T15:05:00+02:00') }).mode, 'after_candles');
  assert.equal(L.tasksModel(tasks(8, 3), noZ, T('2026-11-13T15:10:00+02:00'), { cachedCandle: T('2026-11-06T16:05:00+02:00') }).mode, 'list');   // last week's cache ignored
  const summer = tasks(8, 3, '2027-06-04');
  assert.equal(L.tasksModel(summer, noZ, T('2027-06-04T18:29:00+03:00')).mode, 'list');
  assert.equal(L.tasksModel(summer, noZ, T('2027-06-04T18:30:00+03:00')).mode, 'after_candles');
  assert.equal(L.tasksModel(summer, noZ, T('2027-06-04T17:45:00+03:00')).warn, null);            // no warning from a guessed time
});
test('rows, optimistic toggle, celebrate once, tick', () => {
  const t = tasks(3, 1);
  const u = L.toggleItem(t, 't1', true);
  assert.equal(u.items[1].checked, true); assert.equal(t.items[1].checked, false);   // pure
  assert.deepEqual(Object.keys(u.items[1]).sort(), ['checked', 'id', 'text']);         // r3: no who / when added
  assert.equal(L.toggleItem(u, 't1', false).items[1].checked, false);
  assert.equal(L.shouldCelebrate({ announced_now: true }, '2026-11-13', null), true);
  assert.equal(L.shouldCelebrate({ announced_now: true }, '2026-11-13', '2026-11-13'), false);
  assert.equal(L.shouldCelebrate({ announced_now: false }, '2026-11-13', null), false);
  const now = T('2026-11-13T15:59:30+02:00'); assert.equal(L.nextTick(now, T('2026-11-13T16:00:00+02:00')), 30050);
  assert.ok(L.nextTick(T('2026-11-13T09:00:10+02:00')) <= 60050);
});
