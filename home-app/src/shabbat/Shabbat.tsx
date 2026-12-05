/** hidur-shabbat-fe-r1 (design: /workspace/hidur-shabbat-ui-20261110-r2, UI-PLAN b4fe5ee5…). Home-screen pieces, in home order:
 *  HomeDate (+ pill) inside the greeting block → ShabbatCard → FridayTasks (or the after-candles line) → «שירותים» → the rest.
 *  All decisions (show / hide / text) come from the pure functions in logic.mjs; this file only renders and talks to ShabbatSource.
 *  CSP: no inline <script>/<style>, no eval; dynamic values only via the style PROPERTY (CSSOM), like ShapeBadge already does. */
import { useEffect, useLayoutEffect, useRef, useState, useCallback } from 'preact/hooks';
import { Button, Icon, IconButton, ShapeBadge, Snackbar, bidi, shapePath, useFocusTrap } from '../ds';
import '../ds/shopping.css';   // .shop-row / .shop-tap (the Friday rows reuse the shopping list row)
import '../ds/shabbat.css';
import { ApiError, defaultSource, type CheckRes, type ShabbatSource, type Today } from '../api/shabbat';
import * as L from './logic.mjs';
import type { Tasks, TaskItem } from './logic.mjs';

const CANDLE_KEY = 'sh-candle-v1';     // last candle_lighting (epoch ms): hide fallback when HA is down (UI-PLAN §5)
const SEEN_KEY = 'sh-cele-seen-v1';    // instance (YYYY-MM-DD) whose «שבת שלום» dialog was already shown on this device
const ls = { get(k: string) { try { return localStorage.getItem(k); } catch { return null; } }, set(k: string, v: string) { try { localStorage.setItem(k, v); } catch { /* */ } } };
const reduced = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const POLL_MS = 30_000;
let focusAfterLeave: string | null = null;
/** r3: the pill's icon by kind (minor holidays + fasts get their own; the rest keep «event») */
const NOTE_ICON: Record<string, string> = { fast: 'no_meals', minor_holiday: 'celebration', chanukah: 'candle' };   // «שבת שלום» closed: the collapsing list hands focus to the greeting (UI-PLAN §6), not to the card title

/* ---------------- clock: re-render on the minute and exactly at hide / havdalah ---------------- */
export function useNow(fixed?: number, ...marks: (number | null | undefined)[]) {
  const [now, setNow] = useState(() => fixed ?? Date.now());
  useEffect(() => {
    if (fixed != null) { setNow(fixed); return; }
    const t = setTimeout(() => setNow(Date.now()), L.nextTick(now, ...marks));
    return () => clearTimeout(t);
  }, [now, fixed, ...marks]);
  return now;
}

/* ---------------- data + writes ---------------- */
type Snack = { id: number; text: string; action?: string; onAction?: () => void; ms: number; onExpire?: () => void };
export interface ShabbatState {
  now: number; today: Today | null; failed: boolean; retry: () => void;
  toggle: (it: TaskItem) => void; snack: Snack | null; dropSnack: () => void; pauseSnack: (p: boolean) => void;
  celebrate: true | null; closeCelebrate: () => void; holdOpen: boolean; cachedCandle: number | null;
}
export function useShabbat({ source, fixedNow }: { source?: ShabbatSource; fixedNow?: number }): ShabbatState {
  const [src, setSrc] = useState<ShabbatSource | null>(source ?? null);
  const [today, setToday] = useState<Today | null>(null);
  const [failed, setFailed] = useState(false);
  const [snack, setSnack] = useState<Snack | null>(null);
  const [celebrate, setCelebrate] = useState<true | null>(null);
  const [lastPending, setLastPending] = useState<{ id: string } | null>(null);
  const snackT = useRef<ReturnType<typeof setTimeout> | undefined>(undefined); const paused = useRef(false);
  const tasksRef = useRef<Tasks | null>(null); tasksRef.current = today?.tasks ?? null;
  const cachedCandle = today?.tasksCandle ?? (() => { const v = Number(ls.get(CANDLE_KEY)); return Number.isFinite(v) && v > 0 ? v : null; })();   // list's candle (ha|cache), else last seen
  const cin = L.parseTime(today?.zmanim?.candle_lighting), cout = L.parseTime(today?.zmanim?.havdalah);
  const now = useNow(fixedNow, cin, cout);

  useEffect(() => { if (!src) defaultSource().then(setSrc); }, []);
  const load = useCallback(async () => {
    if (!src) return null;
    try { const t = await src.today(); setToday(t); setFailed(false); const c = L.parseTime(t.zmanim?.candle_lighting); if (c) ls.set(CANDLE_KEY, String(c)); return t; }
    catch { setFailed(true); return null; }
  }, [src]);
  useEffect(() => {
    if (!src) return; load(); if (fixedNow != null) return;
    const iv = setInterval(() => { if (document.visibilityState === 'visible') load(); }, POLL_MS);
    const on = () => { if (document.visibilityState === 'visible') load(); };
    document.addEventListener('visibilitychange', on); addEventListener('focus', on);
    return () => { clearInterval(iv); document.removeEventListener('visibilitychange', on); removeEventListener('focus', on); };
  }, [src]);

  const arm = (s: Snack) => { clearTimeout(snackT.current); if (paused.current) return; snackT.current = setTimeout(() => { setSnack(c => c?.id === s.id ? null : c); s.onExpire?.(); }, s.ms); };
  const toast = (s: Omit<Snack, 'id'>) => { const n = { ...s, id: Date.now() + Math.random() }; setSnack(n); arm(n); };
  const dropSnack = () => { clearTimeout(snackT.current); setSnack(null); };
  const pauseSnack = (p: boolean) => { paused.current = p; if (p) clearTimeout(snackT.current); else if (snack) arm(snack); };

  const setTasks = (t: Tasks) => setToday(d => d ? { ...d, tasks: t } : d);
  const send = async (it: TaskItem, checked: boolean, retried = false): Promise<CheckRes | null> => {
    const t = tasksRef.current; if (!src || !t) return null;
    try { const r = await src.check(t.instance, it.id, checked, t.rev); if (r.tasks) setTasks(r.tasks); return r; }
    catch (e) {
      if (e instanceof ApiError && e.status === 409 && !retried) {          // rev conflict: pull, re-apply the tap once
        const fresh = await load(); const cur = fresh?.tasks?.items.find(i => i.id === it.id);
        if (!cur) return null; if (cur.checked === checked) return { tasks: fresh!.tasks!, announced_now: false };
        tasksRef.current = fresh!.tasks; setTasks(L.toggleItem(fresh!.tasks!, it.id, checked)); return send(it, checked, true);
      }
      setTasks(t);                                                          // revert the optimistic change
      toast({ text: e instanceof ApiError && e.status === 0 ? 'אין חיבור לשרת הבית. הסימון לא נשמר.' : 'הסימון לא נשמר. נסה שוב.', ms: 5000 });
      return null;
    }
  };
  const toggle = (it: TaskItem) => {
    const t = tasksRef.current; if (!t) return;
    const checked = !it.checked, opt = L.toggleItem(t, it.id, checked); setTasks(opt);
    const done = opt.items.filter(i => i.checked).length, total = opt.items.length, last = checked && done === total;
    if (last) setLastPending({ id: it.id });
    const p = send(it, checked);
    if (!checked) { toast({ text: `בוטל הסימון: ${it.text}`, ms: 4000 }); return; }
    toast({ text: `סומן: ${it.text} (${done} מתוך ${total})`, action: 'ביטול', ms: L.UNDO_MS,
      onAction: () => { dropSnack(); setLastPending(null); const cur = tasksRef.current?.items.find(i => i.id === it.id); if (cur?.checked) toggle(cur); },
      onExpire: () => { if (!last) return; p.then(r => {              // undo window over: show «שבת שלום» once, if the server announced it
        setLastPending(null);
        const inst = tasksRef.current?.instance ?? '';
        if (r && L.shouldCelebrate(r, inst, ls.get(SEEN_KEY))) { ls.set(SEEN_KEY, inst); setCelebrate(true); }
      }); } });
  };
  const closeCelebrate = () => { focusAfterLeave = 'home-greeting'; setCelebrate(null); requestAnimationFrame(() => document.getElementById('home-greeting')?.focus()); };
  return { now, today, failed, retry: load, toggle, snack, dropSnack, pauseSnack, celebrate, closeCelebrate, holdOpen: !!lastPending || !!celebrate, cachedCandle };
}

/* ---------------- 1. date block + pill (replaces «fmtDay · fmtTime») ---------------- */
export function HomeDate({ now, today }: { now: number; today: Today | null }) {
  const d = L.dateBlock(now, today?.hebrew_date), n = L.pickNote(today?.events, now);
  return <div class="home-date">
    <p class="home-date-he">{d.he}</p><p class="home-date-g">{d.g}</p>
    {n && <p class={`home-note-chip${n.today ? ' today' : ''}`} role="note" data-kind={n.event.kind}><Icon name={NOTE_ICON[n.event.kind] ?? 'event'} size={18} /><span>{bidi(n.main)}</span>{n.sub && <span class="sub">· {bidi(n.sub)}</span>}</p>}
  </div>;
}

/* ---------------- 2. Shabbat / Yom Tov card ---------------- */
export function ShabbatCard({ s }: { s: ShabbatState }) {
  const t = s.today?.tasks, items = t?.items ?? [], done = items.filter(i => i.checked).length;
  const tm = L.tasksModel(t, s.today?.zmanim, s.now, { cachedCandle: s.cachedCandle, holdOpen: s.holdOpen });
  const zm = s.failed && !s.today ? null : s.today?.zmanim;
  const m = (s.today || s.failed) ? L.cardModel(zm, s.now, { allDone: tm.mode === 'done', doneCount: done, total: items.length }) : null;
  if (!m) return null;
  if (m.off) return <section class="sh-card off" aria-labelledby="sh-t">
    <div class="sh-head"><ShapeBadge role="neutral" shape="sunny" icon="candle" size={52} /><div><h2 class="sh-title" id="sh-t" tabIndex={-1}>זמני השבת לא זמינים כרגע</h2>
      <p class="sh-sub">התאריך מחושב במכשיר. ננסה שוב בקרוב.</p></div></div>
    <Button variant="tonal" size="xs" icon="refresh" class="sh-retry" onClick={() => s.retry()}>לנסות שוב</Button></section>;
  return <section class="sh-card" aria-labelledby="sh-t">
    <div class="sh-head"><ShapeBadge role="info" shape="sunny" icon="candle" size={52} />
      <div><h2 class="sh-title" id="sh-t" tabIndex={-1}>{bidi(m.title)}</h2>{m.sub && <p class="sh-sub">{bidi(m.sub)}</p>}</div></div>
    <dl class="sh-times">
      <div class="sh-time"><dt class="sh-time-l"><Icon name="candle" size={18} />הדלקת נרות</dt><dd class="sh-time-v num">{m.candle}</dd><dd class="sh-time-s">{m.candleDay}</dd></div>
      {m.havdalah && <div class="sh-time"><dt class="sh-time-l"><Icon name="bedtime" size={18} />{m.outLabel}</dt><dd class="sh-time-v num">{m.havdalah}</dd><dd class="sh-time-s">{m.havdalahDay}</dd></div>}
    </dl>
    {/* not a live region on purpose: it changes every minute (UI-PLAN §6) */}
    <p class={`sh-count ${m.count.tone}`}><Icon name={m.count.icon} size={18} /><span>{bidi(m.count.text)}</span></p>
  </section>;
}

/* ---------------- 3. Friday tasks (rows = the shopping .shop-row) ---------------- */
function useLeave(show: boolean, ref: { current: HTMLElement | null }) {
  const [phase, setPhase] = useState<'in' | 'leaving' | 'gone'>(show ? 'in' : 'gone');
  const anchor = useRef<{ top: number } | null>(null);
  useEffect(() => {
    if (show) { setPhase('in'); return; }
    if (phase !== 'in') return;
    const el = ref.current;
    if (el?.contains(document.activeElement)) document.getElementById(focusAfterLeave ?? 'sh-t')?.focus();   // focus → the card title
    focusAfterLeave = null;
    const r = el?.getBoundingClientRect(); const svc = document.getElementById('home-svc');
    anchor.current = r && r.bottom < 0 && svc ? { top: svc.getBoundingClientRect().top } : null;       // scrolled past the list: keep «שירותים» still
    if (reduced() || !el) { setPhase('gone'); return; }
    el.style.blockSize = `${el.offsetHeight}px`; void el.offsetHeight; el.classList.add('sh-leaving'); el.style.blockSize = '0px';
    const t = setTimeout(() => setPhase('gone'), 320); return () => clearTimeout(t);
  }, [show]);
  useLayoutEffect(() => {
    if (phase !== 'gone' || !anchor.current) return;
    const svc = document.getElementById('home-svc'); if (svc) scrollBy(0, svc.getBoundingClientRect().top - anchor.current.top); anchor.current = null;
  }, [phase]);
  return phase;
}
export function FridayTasks({ s, onEdit }: { s: ShabbatState; onEdit?: () => void }) {
  const ref = useRef<HTMLElement>(null);
  const t = s.today?.tasks; const tm = L.tasksModel(t, s.today?.zmanim, s.now, { cachedCandle: s.cachedCandle, holdOpen: s.holdOpen });
  const show = tm.mode === 'list' || tm.mode === 'empty';
  const phase = useLeave(show, ref);
  const last = useRef<Tasks | null>(null); if (show && t) last.current = t;
  if (tm.mode === 'after_candles') return <p class="sh-hidden-note" role="note"><Icon name="info" size={20} /><span>רשימת המטלות הוסתרה בהדלקת הנרות. נחזור אליה בשישי הבא.</span></p>;
  if (phase === 'gone' || !last.current) return null;
  const view = show ? t! : last.current, items = view.items, done = items.filter(i => i.checked).length;
  const edit = onEdit && <IconButton icon="edit_note" label="עריכת תבנית המטלות" onClick={onEdit} />;
  if (show && tm.mode === 'empty') return <section ref={ref} class="section sh-tasks" id="tasks" aria-labelledby="sh-tt">
    <div class="section-head"><h2 id="sh-tt">מטלות לשישי</h2></div>
    <div class="ed-info sh-empty"><div class="sh-empty-row"><Icon name="checklist" size={20} /><span>אין עדיין מטלות בתבנית. מה שתוסיף יופיע כאן בכל שישי.</span></div>
      {onEdit && <Button variant="tonal" icon="add" onClick={onEdit}>הוספת מטלות</Button>}</div></section>;
  return <section ref={ref} class="section sh-tasks" id="tasks" aria-labelledby="sh-tt">
    <div class="section-head"><h2 id="sh-tt">מטלות לשישי</h2>{edit}</div>
    <div class="sh-prog-row"><span class="sh-prog-lbl" id="sh-pl">{done} מתוך {items.length}</span>
      <div class="sh-prog" role="progressbar" aria-labelledby="sh-pl" aria-valuemin={0} aria-valuemax={items.length} aria-valuenow={done}>
        {done > 0 && <span class={`sh-prog-ind${done === items.length ? ' full' : ''}`} style={{ '--p': String(done / items.length) } as any} />}
        {done < items.length && <span class="sh-prog-track" />}</div></div>
    {tm.warn && <p class="sh-count warn"><Icon name="warning" size={18} /><span>{bidi(tm.warn)}</span></p>}
    <ul class="shop-list" role="list">{items.map(it => <TaskRow key={it.id} it={it} onToggle={s.toggle} />)}</ul>
  </section>;
}
function TaskRow({ it, onToggle }: { it: TaskItem; onToggle: (it: TaskItem) => void }) {
  const [just, setJust] = useState(false);
  return <li class={`shop-row${it.checked ? ' checked' : ''}${just ? ' just' : ''}`} data-id={it.id}>
    <button type="button" class="shop-tap state" role="checkbox" aria-checked={it.checked}
      onClick={() => { if (!it.checked) { setJust(true); setTimeout(() => setJust(false), 400); } onToggle(it); }}>
      <Icon name={it.checked ? 'checkbox' : 'checkbox_blank'} class="shop-box" />
      <span class="shop-txt"><span class="shop-name"><bdi>{it.text}</bdi></span></span>{/* r3: only the checkmark (no name, no time) */}
    </button></li>;
}

/* ---------------- «שבת שלום» (once; no auto-close; Esc closes) ---------------- */
const CONFETTI: [string, string][] = [['cookie4', 'primary'], ['gem', 'tertiary'], ['sunny', 'warning'], ['circle', 'primary'], ['clover4', 'warning'], ['cookie9', 'tertiary'], ['circle', 'warning'], ['pentagon', 'primary']];
export function CelebrateDialog({ s }: { s: ShabbatState }) {
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, s.closeCelebrate, '.sh-cele-close');
  const items = s.today?.tasks?.items ?? [], cin = L.parseTime(s.today?.zmanim?.candle_lighting);
  return <><div class="scrim" aria-hidden="true" />
    <div ref={ref} class="sh-cele" role="dialog" aria-modal="true" aria-labelledby="cele-t" aria-describedby="cele-d">
      {CONFETTI.map(([sh, c], i) => <span key={i} class={`sh-confetti c${i + 1}`} aria-hidden="true"><svg viewBox="0 0 100 100"><path d={shapePath(sh)} class={`f-${c}`} /></svg></span>)}
      <div class="sh-cele-art" aria-hidden="true"><svg class="shape" viewBox="0 0 100 100"><path d={shapePath('sunny')} /></svg>
        <span class="sh-cele-candles"><Icon name="candle" size={60} /><Icon name="candle" size={60} /></span></div>
      <h2 id="cele-t">שבת שלום!</h2>
      <p id="cele-d">כל {items.length} המטלות של שישי הושלמו.{cin != null && <> <span class="nw">הדלקת נרות ב־<bdi class="num">{L.hhmm(cin)}</bdi>.</span></>}</p>
      {/* shabbat-r1: no «sent» line — Ben: web push only (no chat-app channel), and the «שבת שלום» web push is gated on push-r1.5 (default off), so the page cannot
          claim it went out. Bring a «בהתראה» line back with הידור once CC reports the push outcome. */}
      <Button variant="filled" size="m" class="sh-cele-close" onClick={s.closeCelebrate}>אמן, סגירה</Button>
    </div></>;
}

/** everything between the greeting block and «שירותים»: card, list (or after-candles line), dialog, snackbar */
export function ShabbatSections({ s, onEdit }: { s: ShabbatState; onEdit?: () => void }) {
  return <>
    <ShabbatCard s={s} />
    <FridayTasks s={s} onEdit={onEdit} />
    {s.celebrate && <CelebrateDialog s={s} />}
    {s.snack && <div class="sh-snack" onFocusIn={() => s.pauseSnack(true)} onFocusOut={() => s.pauseSnack(false)}
      onMouseEnter={() => s.pauseSnack(true)} onMouseLeave={() => s.pauseSnack(false)}>
      <Snackbar key={s.snack.id} text={s.snack.text} action={s.snack.action} onAction={s.snack.onAction} /></div>}
  </>;
}
