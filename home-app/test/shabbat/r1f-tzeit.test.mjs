// shabbat-r1f (Ben 11.11.2026 21:34): the home pill follows the HEBREW day. CC (r1f) computes holiday_today / upcoming by the Hebrew
// day (civil + 1 after tzeit) and says `after_tzeit`. The weekday line stays civil. Pure: wire.mjs + logic.mjs, pinned clocks.
import test from 'node:test';
import assert from 'node:assert/strict';
import { fromDay, chanukahNote, chanukahTonight } from '../../src/shabbat/wire.mjs';
import * as L from '../../src/shabbat/logic.mjs';
const T = (s) => Date.parse(s);
const day = (date, extra = {}) => ({ date, hebrew_date: null, holiday_today: null, upcoming: null, shabbat: null, parasha: null, location: null, after_tzeit: false, ...extra });
const pill = (b, now) => L.pickNote(fromDay(b).events, T(now));
const RC2 = { name: 'ראש חודש כסלו', kind: 'rosh_chodesh', day: 2, of: 2 };

test('r1f · Wed 11.11 16:00 (RC day 2/2, before tzeit) → «היום ראש חודש כסלו»; 21:34 after tzeit (CC: no holiday) → no pill', () => {
  assert.equal(pill(day('2026-11-11', { holiday_today: RC2 }), '2026-11-11T16:00:00+02:00').main, 'היום ראש חודש כסלו');
  assert.equal(pill(day('2026-11-11', { after_tzeit: true, hebrew_date: 'ב\' כסלו ה\' תשפ"ז' }), '2026-11-11T21:34:00+02:00'), null);
});

test('r1f · weekday line stays civil (Wednesday) with the rolled Hebrew date', () => {
  const b = fromDay(day('2026-11-11', { after_tzeit: true, hebrew_date: 'ב\' כסלו ה\' תשפ"ז' }));
  const blk = L.dateBlock(T('2026-11-11T21:34:00+02:00'), b.hebrew_date);
  assert.equal(blk.he, 'יום רביעי, ב\' כסלו ה\' תשפ"ז');
});

test('r1f · Mon 9.11 after tzeit: CC says RC day 1/2 → «היום …» + «ומחר יום ב׳»', () => {
  const p = pill(day('2026-11-09', { after_tzeit: true, holiday_today: { ...RC2, day: 1 } }), '2026-11-09T19:00:00+02:00');
  assert.deepEqual([p.main, p.sub], ['היום ראש חודש כסלו', 'ומחר יום ב׳']);
});

test('r1f · upcoming after tzeit counts from the Hebrew day (= CC days): 10 Tevet Sun 20.12 from Sat 12.12 night → «בעוד 7 ימים» (inside the 7-day window)', () => {
  const up = { name: 'עשרה בטבת', kind: 'fast', date: '2026-12-20', days: 7 };
  const night = pill(day('2026-12-12', { after_tzeit: true, upcoming: up }), '2026-12-12T18:00:00+02:00');
  assert.ok(night && !night.today, 'shown');
  assert.equal(night.event.start, '2026-12-19');
  const civil = pill(day('2026-12-13', { upcoming: { ...up, days: 7 } }), '2026-12-13T12:00:00+02:00');
  assert.equal(night.main, civil.main);     // same wording as the next morning's 7 days
});

test('r1f · Erev Shabbat Fri 8.1.2027 after candles (before tzeit) → RC Shevat «בעוד יום»; after tzeit (CC: RC today) → «היום ראש חודש שבט»', () => {
  const before = pill(day('2027-01-08', { upcoming: { name: 'ראש חודש שבט', kind: 'rosh_chodesh', date: '2027-01-09', days: 1 } }), '2027-01-08T16:40:00+02:00');
  assert.equal(before.today, false);
  const after = pill(day('2027-01-08', { after_tzeit: true, holiday_today: { name: 'ראש חודש שבט', kind: 'rosh_chodesh', day: 1, of: 1 } }), '2027-01-08T18:00:00+02:00');
  assert.equal(after.main, 'היום ראש חודש שבט');
});

test('r1f · Hanukkah: before tzeit day n → «נר n+1 הערב» (unchanged); after tzeit CC day n (lit this evening) → «נר n הערב»', () => {
  const H = (d) => ({ name: 'חנוכה', kind: 'hanukkah', day: d, of: 8 });
  assert.equal(fromDay(day('2026-12-07', { holiday_today: H(3) })).events[0].note, 'נר רביעי הערב');
  assert.equal(fromDay(day('2026-12-07', { after_tzeit: true, holiday_today: H(4) })).events[0].note, 'נר רביעי הערב');
  assert.equal(fromDay(day('2026-12-04', { after_tzeit: true, holiday_today: H(1) })).events[0].note, 'נר ראשון הערב');
  assert.equal(fromDay(day('2026-12-11', { after_tzeit: true, holiday_today: H(8) })).events[0].note, 'נר שמיני הערב');
  assert.equal(fromDay(day('2026-12-12', { holiday_today: H(8) })).events[0].note, 'יום אחרון');
  assert.equal(chanukahNote(8, 8), 'יום אחרון');
  for (const [d, o] of [[0, 8], [9, 8], [3, 1], ['3', 8]]) assert.equal(chanukahTonight(d, o), null);
});

test('r1f · Hanukkah upcoming after tzeit keeps the civil first-candle evening (CC days 2 from Wed 2.12 night)', () => {
  const up = { name: 'חנוכה', kind: 'hanukkah', date: '2026-12-05', days: 2, first_candle: '2026-12-04' };
  const p = pill(day('2026-12-02', { after_tzeit: true, upcoming: up }), '2026-12-02T20:00:00+02:00');
  assert.equal(p.event.start, '2026-12-04');
  assert.equal(p.today, false);
});

test('r1f · an older CC without after_tzeit → exactly the r1e behaviour', () => {
  const up = { name: 'עשרה בטבת', kind: 'fast', date: '2026-12-20', days: 7 };
  const b = { date: '2026-12-13', upcoming: up };
  assert.equal(fromDay(b).events[0].start, '2026-12-20');
});
