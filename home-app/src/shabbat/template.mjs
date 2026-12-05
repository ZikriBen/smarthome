// hidur-shabbat-fe-r2: PURE draft logic for the Friday-template editor (UI-PLAN r2 §3). No DOM, no fetch.
// Mirrors CC shabbat.py _template_from / clean_text (CONTRACT v0.2 §2 template/save): NFC, control/format chars dropped,
// whitespace collapsed, 1..60 code points, max 30 items, no duplicates (exact text after cleaning). Unknown ids get a new id server-side.
export const MAX_TEXT = 60, MAX_ITEMS = 30;
const ID_RX = /^[A-Za-z0-9_-]{1,64}$/;   // the kit's id rule
export const cleanText = (v) => typeof v === 'string' ? v.normalize('NFC').replace(/\p{C}/gu, '').split(/\s+/u).filter(Boolean).join(' ') : '';
export const textLen = (v) => Array.from(v).length;   // code points, like Python len()
let seq = 0; const key = () => `k${++seq}`;
/** server template [{id,text}] → draft rows [{key,id,text}] (key = stable local identity for rendering / undo) */
export function draftFrom(template) {
  return (Array.isArray(template) ? template : []).filter(t => t && typeof t.text === 'string')
    .map(t => ({ key: key(), id: typeof t.id === 'string' && ID_RX.test(t.id) ? t.id : null, text: cleanText(t.text) }));
}
export const sameAs = (draft, template) => {
  const t = Array.isArray(template) ? template : [];
  return draft.length === t.length && draft.every((d, i) => d.id === t[i].id && d.text === cleanText(t[i].text));
};
/** null = ok, else a Hebrew message for the field */
export function textError(text, draft, selfKey = null) {
  const c = cleanText(text);
  if (!c) return 'צריך לכתוב משהו';
  if (textLen(c) > MAX_TEXT) return `עד ${MAX_TEXT} תווים`;
  if (draft.some(d => d.key !== selfKey && d.text === c)) return 'המטלה כבר ברשימה';
  return null;
}
export const canAdd = (draft) => draft.length < MAX_ITEMS;
export function add(draft, text) { const c = cleanText(text); return [...draft, { key: key(), id: null, text: c }]; }
export function rename(draft, k, text) { const c = cleanText(text); return draft.map(d => d.key === k ? { ...d, text: c } : d); }
/** → { draft, removed: {row, index} } */
export function remove(draft, k) {
  const index = draft.findIndex(d => d.key === k); if (index < 0) return { draft, removed: null };
  return { draft: draft.filter(d => d.key !== k), removed: { row: draft[index], index } };
}
/** undo a delete: back at its old place (clamped); no-op if already there or the text came back meanwhile */
export function restore(draft, removed) {
  if (!removed || draft.some(d => d.key === removed.row.key || d.text === removed.row.text) || !canAdd(draft)) return draft;
  const i = Math.min(Math.max(0, removed.index), draft.length);
  return [...draft.slice(0, i), removed.row, ...draft.slice(i)];
}
export function move(draft, from, to) {
  if (from < 0 || from >= draft.length) return draft;
  const t = Math.min(Math.max(0, to), draft.length - 1); if (t === from) return draft;
  const out = draft.slice(); const [r] = out.splice(from, 1); out.splice(t, 0, r); return out;
}
/** the whole-draft body for POST /shabbat/template/save, exactly CONTRACT v0.2: {base_rev, items:[{id?, text}]} */
export function saveBody(baseRev, draft) {
  return { base_rev: baseRev, items: draft.map(d => d.id ? { id: d.id, text: d.text } : { text: d.text }) };
}
/** every problem that blocks «שמירה» (the server re-checks; the 400 is a safety net) */
export function draftErrors(draft) {
  const out = []; const seen = new Set();
  if (draft.length > MAX_ITEMS) out.push(`עד ${MAX_ITEMS} מטלות`);
  for (const d of draft) { const e = !d.text ? 'empty' : textLen(d.text) > MAX_TEXT ? 'long' : seen.has(d.text) ? 'dup' : null; if (e) out.push(`${e}:${d.key}`); seen.add(d.text); }
  return out;
}
/** 409 template: the server moved on. Keep the user's draft (their intent) and adopt the new base rev; ids the server no longer knows
 *  are sent without id (CC would mint a new one anyway); rows someone ELSE added meanwhile (id not in the old base, text not in the
 *  draft) are appended so a 2nd «שמירה» does not silently drop them. → { draft, baseRev, added: [text] } */
export function rebase(draft, serverTemplate, serverRev, oldBase = []) {
  const srv = Array.isArray(serverTemplate) ? serverTemplate : [], ids = new Set(srv.map(t => t.id)), old = new Set((oldBase ?? []).map(t => t.id));
  const kept = draft.map(d => d.id && !ids.has(d.id) ? { ...d, id: null } : d), texts = new Set(kept.map(d => d.text)), added = [];
  for (const t of srv) { const c = cleanText(t.text); if (!old.has(t.id) && !texts.has(c) && kept.length + added.length < MAX_ITEMS) added.push({ key: key(), id: t.id, text: c }); }
  return { draft: [...kept, ...added], baseRev: serverRev, added: added.map(a => a.text) };
}
/** «מקום 3 מתוך 8» */
export const placeHe = (i, n) => `מקום ${i + 1} מתוך ${n}`;
/** TaskList (GET /shabbat/tasks, or the `list` of a save / 404 / 409) → { rev: template_rev, items: template } | null */
export function templateOf(list) {
  if (!list || typeof list !== 'object' || !Number.isInteger(list.template_rev) || !Array.isArray(list.template)) return null;
  return { rev: list.template_rev, items: list.template.filter(t => t && typeof t.id === 'string' && typeof t.text === 'string').map(t => ({ id: t.id, text: t.text })) };
}
