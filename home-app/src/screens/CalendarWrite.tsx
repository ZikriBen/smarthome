/** calwrite UI (Ben 08:00 IL: «למחוק מהיומן ולהוסיף אירוע חדש בדף ולא רק מהצאט»). Shown ONLY when the GET says `writes: true`
 *  (kit contract v1, גבאי); otherwise the יומן screen is exactly the read-only one. Pieces: the "אירוע חדש" FAB + form (bottom sheet on a
 *  phone, dialog on a desktop), the event detail sheet with "מחק" (only when `deletable`) + a confirm dialog, and the inline "מחכה לאישור"
 *  CC approval card (the EXISTING approval card: only a real click approves). Every write is a proposal: 202 + that card, which is the ONLY
 *  place it can be approved (no Telegram copy), so it stays at the top of the יומן with a countdown until decided or expired. */
import { useEffect, useRef, useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { Button, Icon, IconButton, StatusContainer, TextField, useFocusTrap } from '../ds';
import { ApprovalCard } from '../chat/cards';
import type { Approval } from '../chat/types';
import type { CalEvent, CalListItem } from '../api/calendar';
import { addDays, ilIso, ilNow, uuid, type CalendarWriter, type NewEvent, type WriteResult } from '../api/calendarWrite';
import { events } from '../api/events';
import { clockIL } from '../data/calendar';
import '../ds/calwrite.css';

const FIELD_ERR: Record<string, string> = {
  title: 'צריך כותרת (עד 200 תווים, בלי תווים מיוחדים)', start: 'מועד ההתחלה לא תקין (מאתמול ועד שנה קדימה)', end: 'הסיום צריך להיות אחרי ההתחלה',
  calendar_id: 'אי אפשר להוסיף אירוע ליומן הזה', location: 'מיקום עד 200 תווים, בלי תווים מיוחדים', all_day: 'בחירת "כל היום" לא תקינה',
};
const REASON_MSG: Record<string, string> = { too_short: 'האירוע קצר מדי (לפחות דקה)', out_of_range: 'מחוץ לטווח: אירוע עד 14 ימים, כל היום עד 31 ימים, מאתמול ועד שנה קדימה',
  before_start: 'הסיום צריך להיות אחרי ההתחלה', too_long: 'ארוך מדי (עד 200 תווים)', empty: 'שדה חובה', characters: 'יש תווים שאי אפשר לשמור', not_writable: 'אי אפשר להוסיף אירוע ליומן הזה' };
const fieldMsg = (f: string, r: string | null) => (r && REASON_MSG[r] && f !== 'calendar_id') ? REASON_MSG[r] : FIELD_ERR[f];
const wide = () => typeof matchMedia !== 'undefined' && matchMedia('(min-width: 600px)').matches;

/** Bottom sheet on a phone, centred dialog from 600 px. Focus trap, Esc closes, rest of the app inert (useFocusTrap). */
export function Modal({ label, onClose, children, initial }: { label: string; onClose: () => void; children: ComponentChildren; initial?: string }) {
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, onClose, initial);
  const [isWide] = useState(wide);
  return <><div class="scrim" onClick={onClose} aria-hidden="true" />
    <div ref={ref} class={isWide ? 'dialog cw-modal' : 'sheet cw-modal'} role="dialog" aria-modal="true" aria-label={label}>
      {!isWide && <div class="sheet-handle" aria-hidden="true" />}
      <IconButton icon="close" label="סגור" class="sheet-close" onClick={onClose} />{children}</div></>;
}

function useCountdown(until: number) {
  const [now, set] = useState(Date.now());
  useEffect(() => { if (until <= now) return; const t = setInterval(() => set(Date.now()), 250); return () => clearInterval(t); }, [until, now > until]);
  return Math.max(0, Math.ceil((until - now) / 1000));
}

/** Banner for the errors that are not a single field (inside the form / dialog). */
function WriteBanner({ r }: { r: WriteResult | null }) {
  if (!r) return null;
  if (r.kind === 'problem') { const icon = r.code === 'network' ? 'wifi_off' : r.code === 'calendar_unavailable' ? 'cloud_off' : r.status === 409 ? 'sync_problem' : 'error';
    return <StatusContainer role={r.status === 409 ? 'warning' : 'error'} icon={icon} live="assertive" title={r.title}><span class="cw-code" data-code={r.code}>{r.msg}</span></StatusContainer>; }
  if (r.kind === 'invalid' && (!r.field || !FIELD_ERR[r.field])) return <StatusContainer role="error" icon="error" live="assertive" title="פרט לא תקין">בדוק את הפרטים ונסה שוב.</StatusContainer>;
  return null;
}

type Draft = { cal: string; title: string; allDay: boolean; date: string; endDate: string; start: string; end: string; location: string };
function wire(d: Draft): NewEvent {
  const loc = d.location.trim();
  return d.allDay
    ? { calendar_id: d.cal, title: d.title.trim(), all_day: true, start: d.date, end: addDays(d.endDate, 1), ...(loc ? { location: loc } : {}) }   // all-day end is exclusive on the wire
    : { calendar_id: d.cal, title: d.title.trim(), all_day: false, start: ilIso(d.date, d.start), end: ilIso(d.date, d.end), ...(loc ? { location: loc } : {}) };
}
// mirrors the kit's server-side rules (CONTRACT.md §2): title/location ≤ 200 after whitespace collapse, no control/bidi-override chars;
// timed 1 min–14 days with an offset; all-day 1–31 days (end exclusive on the wire); start from yesterday to +366 days.
const BAD_CH = /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/;
const clean = (x: string) => x.replace(/\s+/g, ' ').trim();
const days = (a: string, b: string) => Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86400000);
function check(d: Draft, today: string): Record<string, string> {
  const e: Record<string, string> = {};
  if (!d.cal) e.calendar_id = 'בחר יומן';
  const t = clean(d.title), l = clean(d.location);
  if (!t) e.title = 'צריך כותרת'; else if (t.length > 200) e.title = 'כותרת עד 200 תווים'; else if (BAD_CH.test(d.title)) e.title = 'יש בכותרת תווים שאי אפשר לשמור';
  if (l.length > 200) e.location = 'מיקום עד 200 תווים'; else if (BAD_CH.test(d.location)) e.location = 'יש במיקום תווים שאי אפשר לשמור';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d.date)) e.start = 'בחר תאריך';
  else if (days(today, d.date) < -1 || days(today, d.date) > 366) e.start = 'אפשר לבחור מאתמול ועד שנה קדימה';
  else if (d.allDay) { const n = days(d.date, d.endDate) + 1; if (!(n >= 1)) e.end = 'תאריך הסיום לא יכול להיות לפני ההתחלה'; else if (n > 31) e.end = 'אירוע של כל היום: עד 31 ימים'; }
  else if (!(d.start && d.end && d.end > d.start)) e.end = 'שעת הסיום צריכה להיות אחרי שעת ההתחלה';
  return e;
}

/** "אירוע חדש": calendar (writable only), title, all-day switch, date + start/end (default: next round hour, +1 h), optional location. */
export function EventForm({ calendars, writer, onClose, onResult }: { calendars: CalListItem[]; writer: CalendarWriter; onClose: () => void; onResult: (r: WriteResult, title: string) => void }) {
  const mine = calendars.filter(c => c.writable);
  const n = ilNow();
  const [d, setD] = useState<Draft>({ cal: mine[0]?.id ?? '', title: '', allDay: false, date: n.date, endDate: n.date, start: n.start, end: n.endDate !== n.date ? '23:59' : n.end, location: '' });
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<WriteResult | null>(null);
  const [until, setUntil] = useState(0); const [why, setWhy] = useState('');
  const left = useCountdown(until);
  const keyRef = useRef<{ body: string; key: string } | null>(null);   // ONE key per submitted body; the same body again (retry) = the same key
  const set = (p: Partial<Draft>) => { setD(x => ({ ...x, ...p })); setErrs(e => { const o = { ...e }; for (const k of Object.keys(p)) { delete o[k === 'cal' ? 'calendar_id' : k === 'date' ? 'start' : k === 'start' || k === 'endDate' ? 'end' : k]; } return o; }); };
  const submit = async (ev: Event) => {
    ev.preventDefault(); if (busy || left > 0) return;
    const e = check(d, n.today); setErrs(e); if (Object.keys(e).length) { (document.querySelector('.cw-form [aria-invalid="true"]') as HTMLElement | null)?.focus(); return; }
    const body = wire(d), bs = JSON.stringify(body);
    if (!keyRef.current || keyRef.current.body !== bs) keyRef.current = { body: bs, key: uuid() };
    setBusy(true); setRes(null);
    const r = await writer.create(body, keyRef.current.key);
    setBusy(false);
    if (r.kind === 'invalid' && r.field && FIELD_ERR[r.field]) { setErrs({ [r.field]: fieldMsg(r.field, r.reason) }); setRes(r); return; }
    if (r.kind === 'rate_limited') { setUntil(Date.now() + r.retryAfter * 1000); setRes(null); setWhy(r.code); return; }
    if (r.kind === 'pending' || r.kind === 'stale') return onResult(r, body.title);
    if (r.kind === 'problem' && r.code === 'idempotency_mismatch') keyRef.current = null;   // the next try is a new action
    setRes(r);
  };
  const tId = 'cw-title';
  return <Modal label="אירוע חדש" onClose={onClose} initial={`#${tId}`}>
    <form class="cw-form" onSubmit={submit} noValidate aria-busy={busy}>
      <h2 class="t-headline-s cw-h">אירוע חדש</h2>
      <WriteBanner r={res} />
      {left > 0 && <StatusContainer role="warning" icon="hourglass" live="polite" title={why === 'too_many_pending' ? 'יש כבר 5 בקשות שמחכות לאישור' : 'יותר מדי בקשות ברצף'}>
        <span class="cw-wait">{why === 'too_many_pending' ? 'אשר או דחה אותן בראש היומן. ' : ''}אפשר לשמור שוב בעוד <bdi class="num">{left}</bdi> שניות. הפרטים נשמרו בטופס.</span></StatusContainer>}
      {mine.length > 1 && <label class={`cw-field${errs.calendar_id ? ' error' : ''}`}><span class="cw-label">יומן</span>
        <select value={d.cal} onChange={e => set({ cal: (e.target as HTMLSelectElement).value })} aria-invalid={errs.calendar_id ? true : undefined} disabled={busy} name="calendar">
          {mine.map(c => <option value={c.id} key={c.id}>{c.name}</option>)}</select>
        {errs.calendar_id && <span class="cw-err"><Icon name="error" size={14} />{errs.calendar_id}</span>}</label>}
      {mine.length <= 1 && errs.calendar_id && <span class="cw-err" role="alert"><Icon name="error" size={14} />{errs.calendar_id}</span>}
      <TextField id={tId} name="title" label="כותרת" value={d.title} onInput={v => set({ title: v })} error={errs.title} maxLength={200} disabled={busy} />
      <label class="cw-switch"><input type="checkbox" role="switch" checked={d.allDay} disabled={busy} name="allDay"
        onChange={e => set({ allDay: (e.target as HTMLInputElement).checked, endDate: d.date })} /><span class="cw-track" aria-hidden="true" /><span>כל היום</span></label>
      <div class={`cw-row${d.allDay ? ' two' : ''}`}>
        <label class={`cw-field${errs.start ? ' error' : ''}`}><span class="cw-label">{d.allDay ? 'מתאריך' : 'תאריך'}</span>
          <input type="date" name="date" value={d.date} min={addDays(n.today, -1)} max={addDays(n.today, 366)} disabled={busy} aria-invalid={errs.start ? true : undefined}
            onInput={e => { const v = (e.target as HTMLInputElement).value; set({ date: v, ...(d.endDate < v ? { endDate: v } : {}) }); }} />
          {errs.start && <span class="cw-err"><Icon name="error" size={14} />{errs.start}</span>}</label>
        {d.allDay
          ? <label class={`cw-field${errs.end ? ' error' : ''}`}><span class="cw-label">עד תאריך</span>
              <input type="date" name="endDate" value={d.endDate} min={d.date} max={addDays(d.date, 30)} disabled={busy} aria-invalid={errs.end ? true : undefined} onInput={e => set({ endDate: (e.target as HTMLInputElement).value })} />
              {errs.end && <span class="cw-err"><Icon name="error" size={14} />{errs.end}</span>}</label>
          : <>
            <label class="cw-field"><span class="cw-label">התחלה</span>
              <input type="time" name="start" value={d.start} step={300} disabled={busy} onInput={e => set({ start: (e.target as HTMLInputElement).value })} /></label>
            <label class={`cw-field${errs.end ? ' error' : ''}`}><span class="cw-label">סיום</span>
              <input type="time" name="end" value={d.end} step={300} disabled={busy} aria-invalid={errs.end ? true : undefined} onInput={e => set({ end: (e.target as HTMLInputElement).value })} /></label>
          </>}
      </div>
      {!d.allDay && errs.end && <span class="cw-err cw-err-row" role="alert"><Icon name="error" size={14} />{errs.end}</span>}
      <TextField name="location" label="מיקום (לא חובה)" leadingIcon="location_on" value={d.location} onInput={v => set({ location: v })} error={errs.location} maxLength={200} disabled={busy} />
      <p class="t-body-s c-variant cw-note">{mine.length === 1 ? `האירוע יתווסף ל״${mine[0].name}״. ` : ''}אחרי שמירה יופיע כרטיס אישור בראש היומן. שום דבר לא משתנה עד שתאשר בו (תוך 15 דקות).</p>
      <div class="actions cw-actions">
        <Button variant="text" type="button" onClick={onClose} disabled={busy}>ביטול</Button>
        <Button variant="filled" type="submit" icon={busy ? undefined : 'check'} disabled={busy || left > 0} class="cw-save">{busy ? 'שומר…' : left > 0 ? <>שמור (<bdi class="num">{left}</bdi>)</> : 'שמור'}</Button>
      </div>
    </form>
  </Modal>;
}

/** "יום שני, 26 באוקטובר · 08:56–09:56": the clock range is its own LTR isolate (RTL would flip it to 09:56–08:56) */
function When({ ev }: { ev: CalEvent }) {
  const dd = (s: string) => new Intl.DateTimeFormat('he-IL', { timeZone: 'Asia/Jerusalem', weekday: 'long', day: 'numeric', month: 'long' }).format(new Date(s.length === 10 ? s + 'T12:00:00Z' : s));
  if (ev.allDay) { const last = addDays(ev.end, -1); return <span class="cw-when">{last > ev.start ? `${dd(ev.start)} – ${dd(last)}` : dd(ev.start)} · כל היום</span>; }
  return <span class="cw-when">{dd(ev.start)} · <bdi dir="ltr" class="num">{clockIL(new Date(ev.start))}–{clockIL(new Date(ev.end))}</bdi></span>;
}

/** Event detail (tap on an event): what / when / where / which calendar + "מחק" (only on a writable calendar). */
export function EventDetail({ ev, onClose, onDelete }: { ev: CalEvent; onClose: () => void; onDelete: () => void }) {
  return <Modal label={`פרטי האירוע: ${ev.title}`} onClose={onClose}>
    <div class="cw-detail">
      <h2 class="t-headline-s cw-h"><bdi>{ev.title}</bdi></h2>
      <dl class="kv cw-kv">
        <dt>מתי</dt><dd><When ev={ev} /></dd>
        {ev.location && <><dt>איפה</dt><dd><bdi>{ev.location}</bdi></dd></>}
        <dt>יומן</dt><dd><bdi>{ev.calendar}</bdi></dd>
        {ev.recurring && <><dt>חוזר</dt><dd>מופע אחד מתוך אירוע חוזר</dd></>}
      </dl>
      {ev.writable && ev.id
        ? <div class="actions cw-actions"><Button variant="text" type="button" onClick={onClose}>סגור</Button>
            <Button variant="tonal" danger icon="delete" class="cw-del" onClick={onDelete}>מחק</Button></div>
        : <><StatusContainer role="neutral" icon="lock" title="אי אפשר למחוק מכאן">מהאתר אפשר למחוק רק אירועים ביומן הראשי (מרכז הבקרה כותב רק אליו). אפשר לבקש בצ׳אט.</StatusContainer>
          <div class="actions cw-actions"><Button variant="text" type="button" onClick={onClose}>סגור</Button></div></>}
    </div>
  </Modal>;
}

/** «למחוק את '<title>'?» with a danger מחק. Recurring: only THIS occurrence (contract: the instance id). */
export function DeleteConfirm({ ev, writer, onClose, onResult }: { ev: CalEvent; writer: CalendarWriter; onClose: () => void; onResult: (r: WriteResult, title: string) => void }) {
  const [busy, setBusy] = useState(false); const [res, setRes] = useState<WriteResult | null>(null); const [until, setUntil] = useState(0);
  const left = useCountdown(until);
  const key = useRef(uuid());   // one key for this confirm dialog: a retry after an error re-uses it
  const go = async () => {
    if (busy || left > 0 || !ev.id || !ev.calendarId) return;
    setBusy(true); setRes(null);
    const r = await writer.remove(ev.calendarId, ev.id, key.current); setBusy(false);
    if (r.kind === 'rate_limited') { setUntil(Date.now() + r.retryAfter * 1000); return; }
    if (r.kind === 'pending' || r.kind === 'stale') return onResult(r, ev.title);
    if (r.kind === 'problem' && r.code === 'idempotency_mismatch') key.current = uuid();
    setRes(r);
  };
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, onClose, '.cw-cancel');
  return <><div class="scrim" onClick={onClose} aria-hidden="true" />
    <div ref={ref} class="dialog cw-confirm" role="alertdialog" aria-modal="true" aria-labelledby="cw-del-t" aria-describedby="cw-del-d">
      <Icon name="delete" size={24} />
      <h2 id="cw-del-t">למחוק את ׳<bdi>{ev.title}</bdi>׳?</h2>
      <div id="cw-del-d" class="t-body-m c-variant">
        <When ev={ev} />
        {ev.recurring ? <p class="cw-rec"><Icon name="sync" size={16} /> רק המופע הזה יימחק; מחיקת סדרה דרך הצ׳אט</p> : null}
        <p>המחיקה היא מהיומן ב-Google, ותתבצע רק אחרי שתאשר בכרטיס שיופיע בראש היומן.</p>
      </div>
      <WriteBanner r={res} />
      {left > 0 && <StatusContainer role="warning" icon="hourglass" live="polite" title="יותר מדי שינויים ברצף"><span class="cw-wait">אפשר לנסות שוב בעוד <bdi class="num">{left}</bdi> שניות.</span></StatusContainer>}
      <div class="actions"><Button variant="text" class="cw-cancel" onClick={onClose} disabled={busy}>ביטול</Button>
        <Button variant="filled" danger icon={busy ? undefined : 'delete'} class="cw-del-ok" onClick={go} disabled={busy || left > 0}>{busy ? 'מוחק…' : left > 0 ? <>מחק (<bdi class="num">{left}</bdi>)</> : 'מחק'}</Button></div>
    </div></>;
}

export type Pending = { approvalId: string; approval: Approval | null; op: 'create' | 'delete'; title: string; expiresAt: string | null };
export type Outcome = 'done' | 'denied' | 'expired' | 'failed' | 'closed';
const outcomeOf = (a: Approval): Outcome | null => {
  if (a.state === 'pending') return null;
  if (a.state === 'approved') return a.ccStatus === 'executed' ? 'done' : a.ccStatus === 'failed' ? 'failed' : null;   // approved: wait for CC to execute
  return a.state === 'denied' ? 'denied' : a.state === 'expired' ? 'expired' : a.state === 'failed' ? 'failed' : 'closed';
};
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

/** One pending CC approval for a calendar write, pinned at the top of the יומן: "מחכה לאישור" + countdown to expiresAt + the EXISTING
 *  approval card. This card is the ONLY place a page write can be approved. Follows SSE approval.updated / calendar.changed
 *  (+ a 2 s poll as a fallback) until the card is final; calendar.changed = CC executed -> the parent refetches. */
export function PendingWrite({ p, writer, onDone }: { p: Pending; writer: CalendarWriter; onDone: (o: Outcome) => void }) {
  const [a, setA] = useState<Approval | null>(p.approval);
  const exp = Date.parse(p.expiresAt ?? p.approval?.expiresAt ?? '') || 0;
  const left = useCountdown(exp);
  const done = useRef(false);
  const end = (o: Outcome) => { if (!done.current) { done.current = true; setTimeout(() => onDone(o), 1200); } };
  const finish = (x: Approval) => { const o = outcomeOf(x); if (o) end(o); };
  useEffect(() => {
    const off = events().on((type, data) => {
      if (type === 'approval.updated' && data?.approval?.id === p.approvalId) { setA(data.approval); finish(data.approval); }
      if (type === 'calendar.changed' && data?.approvalId === p.approvalId) end('done');
    });
    const t = setInterval(async () => { try { const x = await writer.approval(p.approvalId); setA(x); finish(x); } catch { /* keep polling */ } }, 2000);
    return () => { off(); clearInterval(t); };
  }, [p.approvalId]);
  useEffect(() => { if (exp && left === 0 && a?.state === 'pending') { const t = setTimeout(() => writer.approval(p.approvalId).then(x => { setA(x); finish(x); }, () => {}), 2500); return () => clearTimeout(t); } }, [left === 0]);
  const decide = async (id: string, dec: 'approve' | 'deny') => { const x = await writer.decide(id, dec, a?.nonce); setA(x); finish(x); };
  const pending = !a || a.state === 'pending';
  return <section class={`cw-pending${pending ? ' live' : ''}`} role="region" aria-label={`מחכה לאישור: ${p.op === 'create' ? 'הוספת' : 'מחיקת'} ${p.title}`}>
    <div class="cw-pending-head">
      <Icon name={p.op === 'create' ? 'event' : 'delete'} size={24} />
      <div class="cw-pending-txt"><span class="t-title-m">{pending ? 'מחכה לאישור שלך' : a?.state === 'approved' ? 'אושר · מבצע…' : 'הבקשה הסתיימה'}</span>
        <span class="t-body-m"><bdi>{p.op === 'create' ? 'הוספת' : 'מחיקת'} ״{p.title}״</bdi></span></div>
      {pending && exp > 0 && <span class={`cw-ttl${left < 120 ? ' soon' : ''}`} role="timer" aria-live="off" aria-label={`נשארו ${Math.ceil(left / 60)} דקות לאישור`}>
        <Icon name="hourglass" size={16} /><bdi dir="ltr" class="num">{mmss(left)}</bdi></span>}
    </div>
    {pending && <p class="t-body-s cw-pending-note">רק כאן אפשר לאשר את הבקשה הזו (אין כרטיס בטלגרם). בלי אישור עד שהזמן נגמר, לא ישתנה כלום.</p>}
    {a ? <ApprovalCard a={a} onDecide={decide} />
      : <StatusContainer role="neutral" icon="send" title="הבקשה נשלחה למרכז הבקרה">טוען את כרטיס האישור…</StatusContainer>}
  </section>;
}
