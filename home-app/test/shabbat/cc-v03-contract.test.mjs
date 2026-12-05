// shabbat-r1b: the REAL CC v0.3 JSON (harness/gen-fixtures.py over patched CC, fake HA) through הידור's r3 wire + logic.
// Q2 no names · Q4 minor/fast badges from HA and from the local fallback · Hanukkah candle line · erev first candle · N3 error body.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { fromDay, fromTaskList } from '../../src/shabbat/wire.mjs';
import * as L from '../../src/shabbat/logic.mjs';
const F = JSON.parse(fs.readFileSync(new URL('./cc-fixtures.json', import.meta.url), 'utf8'));
const pill = (b, now) => L.pickNote(fromDay(b).events, Date.parse(now));

test('v0.3 CC: done_by is {kind, me} only and the UI shows only a checkmark', () => {
  for (const l of [F.list_for_a, F.check_response_for_a.list]) {
    for (const e of l.instance.items) if (e.done_by) assert.deepEqual(Object.keys(e.done_by).sort(), ['kind', 'me']);
    for (const it of fromTaskList(l).tasks.items) assert.deepEqual(Object.keys(it).sort(), ['checked', 'id', 'text']);
  }
});

test('v0.3 CC: minor + fast badges, from the HA yearly calendar and from the local fallback', () => {
  const cases = [['tu_bishvat_ha', '2027-01-23T08:00:00+02:00', 'היום ט״ו בשבט', 'minor_holiday'],
                 ['before_tu_bishvat_ha', '2027-01-19T08:00:00+02:00', 'ט״ו בשבט בעוד 4 ימים', 'minor_holiday'],
                 ['lag_baomer_local', '2027-05-25T08:00:00+03:00', 'היום ל״ג בעומר', 'minor_holiday'],
                 ['asara_betevet_ha', '2026-12-20T08:00:00+02:00', 'היום צום עשרה בטבת', 'fast'],
                 ['before_tisha_bav_local', '2027-08-11T08:00:00+03:00', 'צום תשעה באב מחר', 'fast']];
  for (const [k, now, main, kind] of cases) {
    const n = pill(F[k], now);
    assert.ok(n, k); assert.equal(n.main, main, k); assert.equal(n.event.kind, kind, k);
  }
  assert.equal(F.tu_bishvat_ha.holiday_source, 'ha'); assert.equal(F.lag_baomer_local.holiday_source, 'local');
});

test('v0.3 CC: Hanukkah candle line (day n -> candle n+1 tonight; day 8 last) and erev first candle (days 0)', () => {
  assert.equal(F.hanukkah_day3.holiday_today.candle_tonight, 4);
  assert.equal(F.hanukkah_day8.holiday_today.candle_tonight, null);
  assert.deepEqual(F.hanukkah_day6_rc.holidays_today.map(x => [x.name, x.kind]), [['חנוכה', 'hanukkah'], ['ראש חודש טבת', 'rosh_chodesh']]);
  assert.deepEqual(F.hanukkah_day6_rc.holidays_today[0], F.hanukkah_day6_rc.holiday_today);
  const up = F.erev_hanukkah.upcoming;
  assert.deepEqual([up.kind, up.days, up.first_candle, up.candle_tonight], ['hanukkah', 0, '2026-12-04', 1]);
  const n = pill(F.erev_hanukkah, '2026-12-04T08:00:00+02:00');
  assert.ok(n && n.today);
  assert.match(n.main, /הערב נר ראשון של חנוכה/);
  assert.match(pill(F.hanukkah_day3, '2026-12-07T08:00:00+02:00').sub, /הערב/);
});

test('v0.3 CC: Tisha B\'Av carries "starts" = HA shkia of the evening before (upcoming + holiday_today); HA down -> null', () => {
  assert.equal(F.before_tisha_bav_ha.upcoming.starts, '2027-08-11T19:41:00+03:00');
  assert.equal(F.tisha_bav_ha.holiday_today.starts, '2027-08-11T19:41:00+03:00');
  assert.equal(F.before_tisha_bav_local.upcoming.starts, null);
  assert.equal(pill(F.before_tisha_bav_ha, '2027-08-11T08:00:00+03:00').main, 'צום תשעה באב מחר');   // UI unchanged (may use starts later)
});

test('r1b N3: an error on the first Friday touch carries today\'s instance (not null)', () => {
  const b = F.first_touch_404.body;
  assert.equal(F.first_touch_404.status, 404);
  assert.ok(b.list.instance && Array.isArray(b.list.instance.items));
  assert.equal(fromTaskList(b.list).tasks.items.length, b.list.instance.items.length);
});
