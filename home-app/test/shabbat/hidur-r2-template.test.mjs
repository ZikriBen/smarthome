// hidur-shabbat-fe-r2: template editor draft logic (pure). Mirrors CC _template_from / clean_text (CONTRACT v0.2 §2 template/save).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import * as T from '../../src/shabbat/template.mjs';
const F = JSON.parse(fs.readFileSync(new URL('./cc-fixtures.json', import.meta.url), 'utf8'));
const TPL = [{ id: 't_a', text: 'חלות' }, { id: 't_b', text: 'נרות' }, { id: 't_c', text: 'פלטה' }];
test('cleanText = CC clean_text (NFC, no control/format chars, collapsed whitespace)', () => {
  assert.equal(T.cleanText('  לקנות \t  חלות\n'), 'לקנות חלות');
  assert.equal(T.cleanText('חלות\u200f\u202e'), 'חלות');
  assert.equal(T.cleanText('e\u0301'), '\u00e9');
  assert.equal(T.cleanText(null), '');
  assert.equal(T.textLen('😀'.repeat(60)), 60);
});
test('templateOf reads template + template_rev from a TaskList (and from a 409 list)', () => {
  const t = T.templateOf(F.list_for_a); assert.equal(t.rev, F.list_for_a.template_rev); assert.deepEqual(t.items, F.list_for_a.template);
  assert.equal(T.templateOf({ template: [] }), null); assert.equal(T.templateOf(null), null);
});
test('draft starts equal to the template; any change makes it dirty; back again = clean', () => {
  const d = T.draftFrom(TPL); assert.ok(T.sameAs(d, TPL));
  const r = T.rename(d, d[0].key, 'חלות ויין'); assert.ok(!T.sameAs(r, TPL)); assert.ok(T.sameAs(T.rename(r, d[0].key, ' חלות '), TPL));
  assert.ok(!T.sameAs(T.move(d, 0, 2), TPL)); assert.ok(T.sameAs(T.move(T.move(d, 0, 2), 2, 0), TPL));
});
test('validation: 1..60, no duplicates (self excluded), max 30', () => {
  const d = T.draftFrom(TPL);
  assert.equal(T.textError('   ', d), 'צריך לכתוב משהו');
  assert.equal(T.textError('א'.repeat(61), d), 'עד 60 תווים'); assert.equal(T.textError('א'.repeat(60), d), null);
  assert.equal(T.textError(' נרות ', d), 'המטלה כבר ברשימה'); assert.equal(T.textError('נרות', d, d[1].key), null);
  let big = []; for (let i = 0; i < 30; i++) big = T.add(big, 'מטלה ' + i); assert.equal(T.canAdd(big), false); assert.deepEqual(T.draftErrors(big), []);
  assert.equal(T.draftErrors(T.add(big, 'עוד'))[0], 'עד 30 מטלות');
});
test('delete + undo restores the same row at the same place', () => {
  const d = T.draftFrom(TPL); const { draft, removed } = T.remove(d, d[1].key);
  assert.deepEqual(draft.map(x => x.text), ['חלות', 'פלטה']); assert.equal(removed.index, 1);
  const back = T.restore(draft, removed); assert.deepEqual(back.map(x => x.text), ['חלות', 'נרות', 'פלטה']); assert.equal(back[1].id, 't_b');
  assert.equal(T.restore(back, removed), back);   // twice = no-op
});
test('move clamps; keyboard order announcement', () => {
  const d = T.draftFrom(TPL);
  assert.deepEqual(T.move(d, 0, 9).map(x => x.id), ['t_b', 't_c', 't_a']); assert.equal(T.move(d, 0, -3), d);
  assert.equal(T.placeHe(2, 8), 'מקום 3 מתוך 8');
});
test('saveBody = exactly {base_rev, items:[{id?, text}]} — new rows have no id, nothing else is sent', () => {
  let d = T.draftFrom(TPL); d = T.add(d, '  להוציא   זבל '); d = T.move(d, 3, 0); d = T.remove(d, d[2].key).draft;
  const b = T.saveBody(4, d);
  assert.deepEqual(b, { base_rev: 4, items: [{ text: 'להוציא זבל' }, { id: 't_a', text: 'חלות' }, { id: 't_c', text: 'פלטה' }] });
  assert.deepEqual(Object.keys(b), ['base_rev', 'items']);
  for (const it of b.items) assert.ok(Object.keys(it).every(k => k === 'id' || k === 'text'));
  assert.ok(JSON.stringify(b).length < 8192);
});
test('bad ids from the server are not echoed back (kit id rule)', () => {
  const d = T.draftFrom([{ id: '../x', text: 'א' }, { id: 't_ok', text: 'ב' }]);
  assert.deepEqual(T.saveBody(1, d).items, [{ text: 'א' }, { id: 't_ok', text: 'ב' }]);
});
test('409 template: rebase keeps the draft, adopts the new rev, drops ids the server no longer has', () => {
  let d = T.draftFrom(TPL); d = T.rename(d, d[0].key, 'חלות ויין');
  const server = [{ id: 't_a', text: 'חלות' }, { id: 't_c', text: 'פלטה' }, { id: 't_z', text: 'זבל' }];   // t_b was deleted elsewhere
  const r = T.rebase(d, server, 5, TPL);
  assert.equal(r.baseRev, 5); assert.deepEqual(r.draft.map(x => x.text), ['חלות ויין', 'נרות', 'פלטה', 'זבל']); assert.deepEqual(r.added, ['זבל']);
  assert.deepEqual(T.saveBody(r.baseRev, r.draft).items, [{ id: 't_a', text: 'חלות ויין' }, { text: 'נרות' }, { id: 't_c', text: 'פלטה' }, { id: 't_z', text: 'זבל' }]);
  assert.deepEqual(T.rebase(T.add(d, 'זבל'), server, 5, TPL).added, []);   // same text already in my draft → not twice
  assert.ok(!T.sameAs(r.draft, server));
});
