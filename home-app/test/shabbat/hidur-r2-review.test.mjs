// hidur-shabbat-fe-r2 review fixes as integrated by shabbat-r1 (pure, no network):
// R1 taken as-is (erev kind). R2 REPLACED per Ben's decision (11.11, relayed): HA's Hebrew date is kept EXACTLY as HA writes it;
// only a leading weekday prefix is stripped (the home screen prints the weekday itself). Adapted from הידור's hidur-r2-review.test.mjs.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { fromDay, normHebDate, KIND } from '../../src/shabbat/wire.mjs';
import { pickNote, dateBlock } from '../../src/shabbat/logic.mjs';
const F = JSON.parse(fs.readFileSync(new URL('./cc-fixtures.json', import.meta.url), 'utf8'));
test('HA string kept as HA writes it (no conversion)', () => {
  for (const v of [`ג' כסלו ה' תשפ"ז`, `כ"ט אלול ה' תשפ"ז`, `ט"ו שבט ה' תשפ"ז`, `י"ד אדר א' ה' תשפ"ז`, 'ג׳ בכסלו תשפ״ז', 'ל׳ בחשוון תשפ״ז'])
    assert.equal(normHebDate(v), v);
  assert.equal(normHebDate(`  ג' כסלו ה' תשפ"ז `), `ג' כסלו ה' תשפ"ז`);   // trim only
  assert.equal(normHebDate(''), null); assert.equal(normHebDate(null), null); assert.equal(normHebDate(5), null);
});
test('only a leading weekday prefix is dropped', () => {
  assert.equal(normHebDate(`יום שישי, ג' כסלו ה' תשפ"ז`), `ג' כסלו ה' תשפ"ז`);
  assert.equal(normHebDate(`יום ו', ג' כסלו ה' תשפ"ז`), `ג' כסלו ה' תשפ"ז`);
  assert.equal(normHebDate(`יום ראשון ה' כסלו ה' תשפ"ז`), `ה' כסלו ה' תשפ"ז`);
  assert.equal(normHebDate(`שבת, ד' כסלו ה' תשפ"ז`), `ד' כסלו ה' תשפ"ז`);
  assert.equal(normHebDate(`שבת קודש, ד' כסלו ה' תשפ"ז`), `ד' כסלו ה' תשפ"ז`);
  assert.equal(normHebDate('יום שישי'), 'יום שישי');                         // nothing after it: left alone
  assert.equal(normHebDate(`ג' כסלו, יום שישי`), `ג' כסלו, יום שישי`);         // not leading: left alone
});
test('friday fixture: date block shows HA style after the weekday', () => {
  const d = fromDay(F.friday);
  assert.equal(d.hebrew_date, F.friday.hebrew_date);
  assert.equal(dateBlock(Date.parse('2026-11-13T09:00:00+02:00'), d.hebrew_date).he, 'יום שישי, ' + F.friday.hebrew_date);
  const pre = fromDay({ ...F.friday, hebrew_date: 'יום שישי, ' + F.friday.hebrew_date });
  assert.equal(dateBlock(Date.parse('2026-11-13T09:00:00+02:00'), pre.hebrew_date).he, 'יום שישי, ' + F.friday.hebrew_date);   // no double weekday
  assert.equal(d.zmanim.hebrew_range, 'ג׳–ד׳ בכסלו');                    // from CC, unchanged
  const old = fromDay({ ...F.friday, hebrew_date: `ג' כסלו ה' תשפ"ז`, shabbat: { ...F.friday.shabbat, hebrew_range: undefined } });
  assert.equal(old.zmanim.hebrew_range, `ג' כסלו`);                      // older-server fallback: no year, no dangling «ה'», HA style kept
  const oldLocal = fromDay({ ...F.friday, hebrew_date: 'ג׳ בכסלו תשפ״ז', shabbat: { ...F.friday.shabbat, hebrew_range: undefined } });
  assert.equal(oldLocal.zmanim.hebrew_range, 'ג׳ בכסלו');
});
test('erev kind gives the pill «היום ערב …» (R1)', () => {
  assert.equal(KIND.erev, 'erev_yom_tov');
  const d = fromDay({ date: '2027-04-21', hebrew_date: 'י״ד בניסן תשפ״ז', holiday_today: { name: 'ערב פסח', kind: 'erev', day: 1, of: 1 }, upcoming: null, shabbat: null });
  const n = pickNote(d.events, Date.parse('2027-04-21T09:00:00+03:00'));
  assert.equal(n.main, 'היום ערב פסח'); assert.equal(n.sub, '');
});
