/** hidur-shabbat-fe-r2: the Friday-template editor (UI-PLAN r2 §3). Full screen over the app; edits a LOCAL draft; one «שמירה» sends the
 *  whole draft + base_rev (POST /shabbat/template/save, CONTRACT v0.2). 409 template → the server's template is reloaded from `list`,
 *  the draft is KEPT and re-based on the new template_rev, and the page says so. Changes apply from next Friday (today's list never changes).
 *  Reorder: drag the handle, or keyboard (Space lifts, ↑/↓ move, Space drops, Esc cancels; Alt+↑/↓ moves at once) + a live region.
 *  Delete = immediate + 8 s undo. Leaving with unsaved changes asks «לצאת בלי לשמור?». Text = JSX text only; no inline style/script (CSP). */
import { createPortal } from 'preact/compat';
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import { Button, CircularProgress, Dialog, Icon, IconButton, Snackbar, StatusContainer, bidi, useFocusTrap } from '../ds';
import { ApiError, TemplateConflict, defaultTemplate, type TemplateSource, type TemplateState } from '../api/shabbat';
import * as T from './template.mjs';
import type { Row, Removed } from './template.mjs';
import { OPEN_TEMPLATE } from './bus';
import '../ds/shabbat-editor.css';

const UNDO_MS = 8000;
type Snack = { id: number; text: string; action?: string; onAction?: () => void };
const errText = (e: unknown) => e instanceof ApiError ? (e.status === 0 ? 'אין חיבור לשרת הבית. הטיוטה נשארת כאן, אפשר לנסות שוב.'
  : e.status === 404 ? 'מטלות שישי כבויות כרגע בשרת הבית.' : e.status === 400 ? 'השרת לא קיבל את הרשימה. בודקים שאין שורה ריקה, ארוכה מ־60 תווים או כפולה.'
  : 'השמירה לא הצליחה. מנסים שוב בעוד רגע.') : 'השמירה לא הצליחה. מנסים שוב בעוד רגע.';

export function TemplateEditor({ source, onClose, isFriday = false }: { source: TemplateSource; onClose: () => void; isFriday?: boolean }) {
  const [base, setBase] = useState<TemplateState | null>(null);
  const [draft, setDraft] = useState<Row[]>([]);
  const [loadErr, setLoadErr] = useState(''); const [saveErr, setSaveErr] = useState(''); const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<(TemplateState & { added: string[] }) | null>(null);
  const [edit, setEdit] = useState<{ key: string; text: string } | null>(null);
  const [addText, setAddText] = useState(''); const [addErr, setAddErr] = useState('');
  const [lift, setLift] = useState<{ key: string; snapshot: Row[] } | null>(null);
  const [live, setLive] = useState(''); const [snack, setSnack] = useState<Snack | null>(null); const [askLeave, setAskLeave] = useState(false);
  const [drag, setDrag] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null); const snackT = useRef<number>(0); const seq = useRef(0);
  const dirty = !!base && !T.sameAs(draft, base.items);
  const problems = T.draftErrors(draft);

  const load = () => { setLoadErr(''); source.load().then(t => { setBase(t); setDraft(T.draftFrom(t.items)); }, () => setLoadErr('לא הצלחנו לטעון את התבנית מהשרת.')); };
  useEffect(load, []);
  useEffect(() => () => clearTimeout(snackT.current), []);
  useEffect(() => { if (edit) { const el = document.getElementById(`ed-in-${edit.key}`) as HTMLInputElement | null; el?.focus(); el?.select(); } }, [edit?.key]);
  const toast = (s: Omit<Snack, 'id'>, ms = 4000) => { clearTimeout(snackT.current); setSnack({ ...s, id: ++seq.current }); snackT.current = window.setTimeout(() => setSnack(null), ms); };
  // focus after a re-render (a keyed move re-inserts the <li>, which blurs it): applied synchronously right after the commit
  const pendingFocus = useRef<string | null>(null);
  const focusKey = (k: string, part: 'handle' | 'txt' | 'del' = 'handle') => { pendingFocus.current = `[data-key="${k}"] .ed-${part}`; };
  useLayoutEffect(() => { const sel = pendingFocus.current; if (!sel) return; const el = sel === '#ed-new' ? document.getElementById('ed-new') : ref.current?.querySelector<HTMLElement>(sel);
    if (el && document.activeElement !== el) el.focus(); pendingFocus.current = null; });

  // leaving: Esc / back arrow (the trap's Esc handler is bound once → read the latest state through a ref)
  const tryClose = () => { if (edit || lift || askLeave) return; if (dirty) setAskLeave(true); else onClose(); };
  const closeRef = useRef(tryClose); closeRef.current = tryClose;
  useFocusTrap(ref, () => closeRef.current(), '.ed-back');

  /* ---- rename ---- */
  const editErr = edit ? T.textError(edit.text, draft, edit.key) : null;
  const commitEdit = () => { if (!edit || editErr) return; const k = edit.key; setDraft(d => T.rename(d, k, edit.text)); setEdit(null); focusKey(k, 'txt'); };
  const cancelEdit = () => { if (!edit) return; const k = edit.key; setEdit(null); focusKey(k, 'txt'); };

  /* ---- add ---- */
  const doAdd = () => {
    if (!T.canAdd(draft)) { setAddErr(`אפשר עד ${T.MAX_ITEMS} מטלות`); return; }
    const e = T.textError(addText, draft); if (e) { setAddErr(e); return; }
    setDraft(d => T.add(d, addText)); setAddText(''); setAddErr(''); setLive(`נוספה «${T.cleanText(addText)}»`);
  };

  /* ---- delete + undo ---- */
  const doDelete = (r: Row) => {
    const i = draft.findIndex(d => d.key === r.key); const { draft: nd, removed } = T.remove(draft, r.key); setDraft(nd);
    const next = nd[Math.min(i, nd.length - 1)];
    if (next) focusKey(next.key, 'del'); else pendingFocus.current = '#ed-new';
    const rm = removed as Removed;
    toast({ text: `המטלה «${r.text}» נמחקה`, action: 'ביטול', onAction: () => { setDraft(d => T.restore(d, rm)); setSnack(null); focusKey(rm.row.key, 'del'); } }, UNDO_MS);
  };

  /* ---- reorder (keyboard) ---- */
  const moveBy = (k: string, by: number) => {
    const i = draft.findIndex(d => d.key === k), j = Math.min(Math.max(0, i + by), draft.length - 1); if (i < 0 || j === i) return;
    setDraft(d => T.move(d, i, j)); setLive(T.placeHe(j, draft.length)); focusKey(k);
  };
  const onHandleKey = (e: KeyboardEvent, r: Row) => {
    const up = e.key === 'ArrowUp', down = e.key === 'ArrowDown';
    if (e.altKey && (up || down)) { e.preventDefault(); moveBy(r.key, up ? -1 : 1); return; }
    if (e.key === ' ' || e.key === 'Enter') {
      e.preventDefault();
      if (lift?.key === r.key) { const i = draft.findIndex(d => d.key === r.key); setLift(null); setLive(`הונחה ב${T.placeHe(i, draft.length)}`); }
      else { const i = draft.findIndex(d => d.key === r.key); setLift({ key: r.key, snapshot: draft }); setLive(`«${r.text}» הורמה, ${T.placeHe(i, draft.length)}. חצים להזזה, רווח להנחה, Esc לביטול`); }
      return;
    }
    if (lift?.key === r.key && (up || down)) { e.preventDefault(); moveBy(r.key, up ? -1 : 1); return; }
    if (lift?.key === r.key && (e.key === 'Escape' || e.key === 'Tab')) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setDraft(lift.snapshot); const i = lift.snapshot.findIndex(d => d.key === r.key); setLive(`בוטל, חזרה ל${T.placeHe(i, lift.snapshot.length)}`); focusKey(r.key); }
      setLift(null);
    }
  };
  /* ---- reorder (pointer drag on the handle) ---- */
  const onHandleDown = (e: PointerEvent, r: Row) => {
    if (e.button !== 0) return; const h = e.currentTarget as HTMLElement; h.setPointerCapture(e.pointerId); setDrag(r.key);
    let cur = draft;
    const onMove = (ev: PointerEvent) => {   // target = how many OTHER rows have their middle above the pointer
      const rows = [...(ref.current?.querySelectorAll<HTMLElement>('.ed-row') ?? [])].filter(el => el.dataset.key !== r.key);
      const to = rows.filter(el => { const b = el.getBoundingClientRect(); return b.top + b.height / 2 < ev.clientY; }).length;
      const from = cur.findIndex(d => d.key === r.key); if (to !== from) { cur = T.move(cur, from, to); setDraft(cur); }
    };
    const onUp = () => { h.removeEventListener('pointermove', onMove); h.removeEventListener('pointerup', onUp); h.removeEventListener('pointercancel', onUp); setDrag(null);
      const i = cur.findIndex(d => d.key === r.key); setLive(`הונחה ב${T.placeHe(i, cur.length)}`); };
    h.addEventListener('pointermove', onMove); h.addEventListener('pointerup', onUp); h.addEventListener('pointercancel', onUp);
  };

  /* ---- save ---- */
  const save = async () => {
    if (!base || !dirty || saving || problems.length || edit) return;
    setSaving(true); setSaveErr('');
    try {
      const t = await source.save(base.rev, draft);
      setBase(t); setDraft(T.draftFrom(t.items)); setConflict(null);
      toast({ text: isFriday ? 'נשמר. השינויים יחולו משישי הבא' : 'נשמר. השינויים יחולו בשישי הקרוב' });
    } catch (e) {
      if (e instanceof TemplateConflict) {   // keep the draft, adopt the new base rev, tell the user; a 2nd «שמירה» overwrites knowingly
        const rb = T.rebase(draft, e.server.items, e.server.rev, base.items); setBase(e.server); setDraft(rb.draft); setConflict({ ...e.server, added: rb.added });
      } else setSaveErr(errText(e));
    } finally { setSaving(false); }
  };
  const takeServer = () => { if (!conflict) return; setDraft(T.draftFrom(conflict.items)); setConflict(null); setLive('נטענה הגרסה מהשרת'); };

  const n = draft.length;
  const sub = dirty ? <span class="ed-dirty">שינויים שלא נשמרו</span> : base ? (n === 1 ? 'מטלה אחת' : `${n} מטלות`) : '';
  return createPortal(<>
    <div ref={ref} class="ed-screen" role="dialog" aria-modal="true" aria-labelledby="ed-title" data-ed={base ? (n ? 'list' : 'empty') : loadErr ? 'error' : 'loading'}>
      <header class="topbar ed-top">
        <IconButton class="ed-back" icon="arrow_back" label="חזרה" onClick={tryClose} />
        <div class="topbar-title"><h1 id="ed-title">תבנית מטלות שישי</h1><p aria-live="polite">{sub}</p></div>
        <Button variant="filled" size="s" icon="check" class="ed-save" disabled={!dirty || saving || problems.length > 0 || !!edit} aria-busy={saving || undefined} onClick={save}>
          {saving ? 'שומרים…' : 'שמירה'}</Button>
      </header>
      <div class="page ed-page">
        <p class="ed-info"><Icon name="info" size={20} /><span>הרשימה מתאפסת לפי התבנית הזו בכל שישי בחצות. שינוי ביום שישי יחול משישי הבא; הרשימה של היום לא משתנה.</span></p>
        {conflict && <div class="ed-conflict"><StatusContainer role="warning" icon="sync_problem" title="התבנית השתנתה בינתיים" live="polite">
          {`מישהו אחר שמר שינוי בתבנית. השינויים שלך נשארו כאן${conflict.added.length ? `, ומה שנוסף בינתיים (${conflict.added.map(a => `«${a}»`).join(', ')}) צורף בסוף` : ''}. בודקים ולוחצים «שמירה» שוב.`}</StatusContainer>
          <Button variant="text" class="ed-take-server" onClick={takeServer}>לראות את הגרסה מהשרת</Button></div>}
        {saveErr && <StatusContainer role="error" title="לא נשמר" live="assertive">{saveErr}</StatusContainer>}
        {!base ? (loadErr ? <StatusContainer role="error" title={loadErr} action={<Button variant="text" onClick={load}>לנסות שוב</Button>}>הטיוטה לא נפתחה; שום דבר לא השתנה.</StatusContainer>
          : <div class="empty"><CircularProgress indeterminate size={48} label="טוען את התבנית" /></div>   /* not LoadingIndicator: it injects a <style> (CSP style-src 'self') */)
        : <>
          {n === 0 ? <p class="ed-empty" data-empty="1"><Icon name="checklist" size={24} /><span>התבנית ריקה. מוסיפים מטלה ראשונה בשדה למטה, ובשישי היא תופיע בבית.</span></p>
          : <ul class="ed-list" aria-label="מטלות בתבנית" aria-describedby="ed-foot">{draft.map((r, i) => {
            const renaming = edit?.key === r.key, lifted = lift?.key === r.key || drag === r.key;
            return <li key={r.key} data-key={r.key} class={`ed-row${lifted ? ' drag' : ''}${renaming ? ' renaming' : ''}`}>
              {renaming ? <>
                <div class={`tf ed-rename${editErr ? ' error' : ''}`}><div class="tf-box">
                  <input id={`ed-in-${r.key}`} class="ed-in" value={edit!.text} maxLength={T.MAX_TEXT} placeholder=" " aria-invalid={editErr ? true : undefined}
                    aria-describedby={`ed-cnt-${r.key}`}
                    onInput={e => setEdit({ key: r.key, text: (e.target as HTMLInputElement).value })}
                    onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); commitEdit(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancelEdit(); } }} />
                  <label for={`ed-in-${r.key}`}>שם המטלה {i + 1}</label></div>
                  <div class="tf-sup" id={`ed-cnt-${r.key}`}>{editErr && edit!.text.trim() ? <><Icon name="error" size={14} />{editErr} · </> : null}<span class="num">{T.textLen(edit!.text)}/{T.MAX_TEXT}</span></div></div>
                <IconButton icon="check" label="שמירת השם" class="ed-ok" disabled={!!editErr} onClick={commitEdit} />
                <IconButton icon="close" label="ביטול השינוי" class="ed-cancel" onClick={cancelEdit} />
              </> : <>
                <IconButton icon="drag_indicator" class="ed-handle" label={`שינוי סדר: ${r.text}, ${T.placeHe(i, n)}`} aria-roledescription="ידית גרירה"
                  aria-pressed={lift?.key === r.key} aria-describedby="ed-foot" onKeyDown={(e: any) => onHandleKey(e, r)} onPointerDown={(e: any) => onHandleDown(e, r)} />
                <span class="ed-num" aria-hidden="true">{i + 1}</span>
                <button type="button" class="ed-txt" aria-label={`שינוי שם: ${r.text}`} onClick={() => { setLift(null); setEdit({ key: r.key, text: r.text }); }}>{bidi(r.text)}</button>
                <IconButton icon="delete" class="ed-del" label={`מחיקה: ${r.text}`} onClick={() => doDelete(r)} />
              </>}
            </li>; })}</ul>}
          <div class="ed-add">
            <div class={`tf${addErr ? ' error' : ''}`}><div class="tf-box">
              <input id="ed-new" value={addText} maxLength={T.MAX_TEXT} placeholder=" " disabled={!T.canAdd(draft)} aria-invalid={addErr ? true : undefined} aria-describedby="ed-new-sup"
                onInput={e => { setAddText((e.target as HTMLInputElement).value); setAddErr(''); }} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); doAdd(); } }} />
              <label for="ed-new">מטלה חדשה</label></div>
              <div class="tf-sup" id="ed-new-sup">{addErr ? <><Icon name="error" size={14} />{addErr}</> : !T.canAdd(draft) ? `הגעתם ל־${T.MAX_ITEMS} מטלות` : addText ? <span class="num">{T.textLen(addText)}/{T.MAX_TEXT}</span> : ''}</div></div>
            <Button variant="tonal" icon="add" class="ed-add-btn" disabled={!T.canAdd(draft)} onClick={doAdd}>הוספה</Button>
          </div>
          <p class="ed-foot" id="ed-foot">גרירה בידית, או רווח ואז חצים, משנה סדר (Alt+חץ מזיז ישר). הקשה על שם מטלה פותחת עריכה.</p>
        </>}
        <p class="sr-only" aria-live="assertive" data-live="1">{live}</p>
      </div>
      {snack && <div class="ed-snack"><Snackbar key={snack.id} text={snack.text} action={snack.action} onAction={snack.onAction} /></div>}
    </div>
    {askLeave && <div class="ed-leave"><Dialog title="לצאת בלי לשמור?" icon="edit_note" onClose={() => setAskLeave(false)} actions={<>
      <Button variant="text" class="ed-stay" onClick={() => setAskLeave(false)}>להמשיך לערוך</Button>
      <Button variant="text" class="ed-discard danger-text" onClick={() => { setAskLeave(false); onClose(); }}>יציאה בלי שמירה</Button></>}>
      השינויים בתבנית לא יישמרו.</Dialog></div>}
  </>, document.body);
}

/** Mounted once (AppM3 / harness). Opens on openTemplateEditor(); the source is created lazily (examples stay out of the production bundle). */
export function TemplateEditorHost({ source, isFriday }: { source?: TemplateSource; isFriday?: boolean }) {
  const [src, setSrc] = useState<TemplateSource | null>(null);
  useEffect(() => { const h = () => { if (source) setSrc(source); else void defaultTemplate().then(setSrc); }; addEventListener(OPEN_TEMPLATE, h); return () => removeEventListener(OPEN_TEMPLATE, h); }, [source]);
  return src ? <TemplateEditor source={src} isFriday={isFriday ?? new Intl.DateTimeFormat('en', { timeZone: 'Asia/Jerusalem', weekday: 'short' }).format(new Date()) === 'Fri'} onClose={() => setSrc(null)} /> : null;
}
