// node --test test/wire.test.mjs : עילוי's CONTRACT.md v0.1 examples → the normalized shape → logic.mjs
import test from 'node:test'; import assert from 'node:assert/strict';
import { fromDay, fromTaskList } from '../../src/shabbat/wire.mjs';
import * as L from '../../src/shabbat/logic.mjs';
const DAY = { date: '2026-11-13', weekday: 5, weekday_he: 'יום שישי', gregorian_he: '13 בנובמבר 2026', hebrew_date: 'ג׳ בכסלו תשפ״ז', hebrew_date_source: 'ha',
  hebrew: { day: 3, month: 'כסלו', year: 5787 }, is_today: true, is_friday: true, is_shabbat: false, is_erev: true, issur_melacha: false, holiday_today: null, upcoming: null,
  parasha: 'תולדות', shabbat: { kind: 'shabbat', title: 'שבת פרשת תולדות', candle_lighting: '2026-11-13T16:00:00+02:00', candle_lighting_hm: '16:00', havdalah: '2026-11-14T17:18:00+02:00', havdalah_hm: '17:18', source: 'ha' },
  zmanim: { candles: '16:00', havdalah: null }, zmanim_source: 'ha', location: 'ירושלים', ha_available: true, fetched_at: '2026-11-13T09:00:01+02:00' };
const LIST = { rev: 12, today: '2026-11-13', is_friday: true, counts: { done: 1, total: 2 }, template: [], template_rev: 4, candle_lighting: '2026-11-13T16:00:00+02:00', candle_lighting_hm: '16:00', candle_lighting_source: 'ha', issur_melacha: false,
  instance: { date: '2026-11-13', announced: false, announced_at: null, items: [
    { id: 't_ab12cd34ef56', text: 'חלות', done: true, done_at: '2026-11-13T08:40:00+02:00', done_by: { kind: 'web', me: false, name: 'פלונית' } },
    { id: 't_2', text: 'מקלחות', done: false, done_at: null, done_by: null }] } };

test('day → card', () => {
  const d = fromDay(DAY); assert.equal(d.hebrew_date, 'ג׳ בכסלו תשפ״ז'); assert.deepEqual(d.events, []);
  const m = L.cardModel(d.zmanim, Date.parse('2026-11-13T09:05:00+02:00'));
  assert.equal(m.title, 'שבת פרשת תולדות'); assert.equal(m.sub, 'ג׳ בכסלו · ירושלים'); assert.equal(m.candle, '16:00'); assert.equal(m.havdalah, '17:18');
});
test('day: HA down → off card on Friday, device date', () => {
  const d = fromDay({ ...DAY, hebrew_date: null, shabbat: null, ha_available: false });
  assert.deepEqual(L.cardModel(d.zmanim, Date.parse('2026-11-13T09:05:00+02:00')), { off: true });
  assert.equal(L.dateBlock(Date.parse('2026-11-13T09:05:00+02:00'), d.hebrew_date).source, 'device');
});
test('day: hag kind, Chanukah upcoming counts to the first candle, 2-day Rosh Chodesh', () => {
  assert.equal(fromDay({ ...DAY, shabbat: { ...DAY.shabbat, kind: 'hag', title: 'ערב פסח' } }).zmanim.kind, 'yom_tov');
  assert.equal(fromDay({ ...DAY, shabbat: { ...DAY.shabbat, kind: 'both' } }).zmanim.kind, 'shabbat');
  const ch = fromDay({ ...DAY, date: '2026-11-30', shabbat: null, upcoming: { name: 'חנוכה', kind: 'hanukkah', date: '2026-12-05', days: 5, first_candle: '2026-12-04' } });
  const n = L.pickNote(ch.events, Date.parse('2026-11-30T08:00:00+02:00'));
  assert.equal(n.main, 'חנוכה בעוד 4 ימים'); assert.equal(n.sub, 'נר ראשון בשישי בערב, 4.12');
  const rc = fromDay({ ...DAY, date: '2026-11-10', shabbat: null, holiday_today: { name: 'ראש חודש כסלו', kind: 'rosh_chodesh', day: 1, of: 2 }, upcoming: null });   // v0.2
  assert.equal(rc.events.length, 1);
  const r = L.pickNote(rc.events, Date.parse('2026-11-10T09:00:00+02:00')); assert.equal(r.main, 'היום ראש חודש כסלו'); assert.equal(r.sub, 'ומחר יום ב׳');
  assert.equal(fromDay({ ...DAY, upcoming: { name: 'יום העצמאות', kind: 'national', date: '2026-11-15' } }).events.length, 0);
});
test('TaskList → rows (r3: no names / times), candle source', () => {
  const { tasks, candle } = fromTaskList(LIST);
  assert.equal(tasks.instance, '2026-11-13'); assert.equal(tasks.rev, 12); assert.equal(tasks.items[0].checked, true); assert.deepEqual(tasks.items[0], { id: 't_ab12cd34ef56', text: 'חלות', checked: true });
  assert.equal(candle, Date.parse('2026-11-13T16:00:00+02:00'));
  const v03 = fromTaskList({ ...LIST, instance: { ...LIST.instance, items: [{ ...LIST.instance.items[0], done_by: { kind: 'web', me: false } }, { ...LIST.instance.items[0], id: 'b', done_by: { kind: 'hermes', me: false } }, { ...LIST.instance.items[0], id: 'c', done_by: { kind: 'web', me: true } }] } });
  assert.ok(v03.tasks.items.every(it => JSON.stringify(Object.keys(it).sort()) === '["checked","id","text"]'));   // kind/me never surface
  assert.equal(fromTaskList({ ...LIST, candle_lighting_source: 'fallback' }).candle, null);   // a guess is not a candle time (no warning chip from it)
  assert.equal(fromTaskList({ ...LIST, issur_melacha: true }).tasks, null);
  assert.equal(fromTaskList({ ...LIST, instance: null }).tasks, null);
  assert.equal(L.tasksModel(tasks, null, Date.parse('2026-11-13T15:10:00+02:00'), { cachedCandle: candle }).mode, 'list');
  assert.equal(L.tasksModel(tasks, null, Date.parse('2026-11-13T16:00:00+02:00'), { cachedCandle: candle }).mode, 'after_candles');
});
test('v0.2: RC day 2 of 2, Hanukkah day 3 of 8, hebrew_range, no Telegram anywhere', async () => {
  const r2 = fromDay({ ...DAY, date: '2026-11-11', shabbat: null, holiday_today: { name: 'ראש חודש כסלו', kind: 'rosh_chodesh', day: 2, of: 2 } });
  assert.deepEqual([r2.events[0].start, r2.events[0].end], ['2026-11-10', '2026-11-11']);
  const n2 = L.pickNote(r2.events, Date.parse('2026-11-11T09:00:00+02:00')); assert.equal(n2.main, 'היום ראש חודש כסלו'); assert.notEqual(n2.sub, 'ומחר יום ב׳');
  const h = fromDay({ ...DAY, date: '2026-12-07', shabbat: null, holiday_today: { name: 'חנוכה', kind: 'hanukkah', day: 3, of: 8 } });
  assert.deepEqual([h.events[0].start, h.events[0].end], ['2026-12-05', '2026-12-12']);
  const one = fromDay({ ...DAY, holiday_today: { name: 'פורים', kind: 'purim' } });   // older server without day/of
  assert.equal(one.events[0].start, one.events[0].end);
  assert.equal(fromDay({ ...DAY, shabbat: { ...DAY.shabbat, hebrew_range: 'ג׳–ד׳ בכסלו' } }).zmanim.hebrew_range, 'ג׳–ד׳ בכסלו');
  assert.equal(fromDay({ ...DAY, shabbat: { ...DAY.shabbat, hebrew_range: undefined } }).zmanim.hebrew_range, 'ג׳ בכסלו');
  const named = fromTaskList({ ...LIST, instance: { ...LIST.instance, items: [{ ...LIST.instance.items[0], done_by: { kind: 'web', me: false, name: 'שם א' } }] } });   // a v0.2 server that still sends a name
  assert.doesNotMatch(JSON.stringify(named.tasks), /שם א|08:40/);
  const fs = await import('node:fs');
  for (const f of ['wire.mjs', 'logic.mjs', 'Shabbat.tsx', 'examples.ts']) assert.doesNotMatch(fs.readFileSync(new URL('../../src/shabbat/' + f, import.meta.url), 'utf8'), /טלגרם|telegram/i, f);
});
