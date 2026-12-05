// shabbat-r1: הידור r2 template editor logic vs REAL CC JSON (cc-fixtures.json from harness/gen-fixtures.py: fake HA, synthetic users).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { templateOf, saveBody, draftFrom, rebase, cleanText, textLen, MAX_TEXT, MAX_ITEMS } from '../../src/shabbat/template.mjs';
const F = JSON.parse(fs.readFileSync(new URL('./cc-fixtures.json', import.meta.url), 'utf8'));
test('CC template/save 200: templateOf(list) is the new template + template_rev', () => {
  const t = templateOf(F.template_save_ok.list);
  assert.equal(t.rev, F.template_save_ok.list.template_rev);
  assert.deepEqual(t.items.map((x) => x.text), ['נרות', 'חלות לשבת', 'יין לקידוש']);
  assert.deepEqual(t.items.map((x) => x.id), F.template_save_ok.list.template.map((x) => x.id));
});
test('CC 409 template: the error body carries list; templateOf + rebase keep the draft on the server rev', () => {
  const c = F.template_conflict_409; assert.equal(c.status, 409); assert.equal(c.body.error, 'conflict'); assert.equal(c.body.conflict.kind, 'template');
  const server = templateOf(c.body.list); assert.ok(server && server.rev === F.template_save_ok.list.template_rev);
  const before = templateOf(F.list_for_a);
  const draft = draftFrom(before.items).concat([{ key: 'k-new', id: null, text: 'מפה לבנה' }]);
  const r = rebase(draft, c.body.list.template, server.rev, before.items);
  assert.equal(r.baseRev, server.rev);
  assert.ok(r.draft.some((x) => x.text === 'מפה לבנה' && x.id === null));
  const body = saveBody(r.baseRev, r.draft);
  assert.equal(body.base_rev, server.rev);
  for (const it of body.items) { assert.deepEqual(Object.keys(it).sort(), 'id' in it ? ['id', 'text'] : ['text']); if ('id' in it) assert.ok(server.items.some((s) => s.id === it.id)); }
});
test('limits equal CC (MAX_TEXT 60, MAX_ITEMS 30)', () => { assert.equal(MAX_TEXT, 60); assert.equal(MAX_ITEMS, 30); });
test('cleanText == CC clean_text on the parity vectors', () => {
  for (const [raw, cc] of F.clean_text_vectors) assert.equal(cleanText(raw), cc, JSON.stringify(raw));
  assert.equal(textLen('ש'.repeat(61)), 61);
});
