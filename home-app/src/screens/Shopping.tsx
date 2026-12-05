/** קניות (Ben 16:27 IL): the REAL shopping list (CC 0017, shared with Telegram) + price comparison on Super-Hist / Rami Levy / Shufersal + carts.
 *  WEB-SCREEN-SPEC.md §5: add box on top, two stacked lists (לקנות, then נקנו with "נקה מסומנים" + 8 s undo), tap = check / uncheck, optimistic
 *  moves with base_rev, the response list is authoritative, 409 = re-render + toast (no auto-retry), refresh every 10 s while visible.
 *  Compare (CC 0024, CONTRACT.md v1.0): one button starts ONE price-only job over the list as shown (base_rev + request_id), then a poll every
 *  job.retry_after s; per-store cards on the fair "common items" total. Rami Levy / Shufersal = cart links from CC (new tab, store prefix only).
 *  Super-Hist = "מלא עגלה" -> a Command Center approval card, the ONLY way that cart is filled (a real click on אשר). Shown only when the kit's
 *  flag file has a `shopping` line (/health features.shopping); otherwise the tab does not exist. */
import { useEffect, useRef, useState } from 'preact/hooks';
import { Button, Card, Chip, Icon, IconButton, LinearProgress, LoadingIndicator, Snackbar, StatusContainer, TextField, TopAppBar } from '../ds';
import { ApprovalCard } from '../chat/cards';
import type { Approval } from '../chat/types';
import { events } from '../api/events';
import { isLive } from '../mode';
import { HttpShopping, SITES, SITE_NAME, SITE_CART_NOTE, WriteError, fmtQty, ils, problemOf,
  type CartResult, type Item, type Job, type Result, type ShCart, type ShopList, type ShoppingSource, type SiteResult, type RateLimit } from '../api/shopping';
import '../ds/shopping.css';

const REFRESH_MS = 10_000, SH_POLL_S = 5, UNDO_MS = 8_000, COLLAPSE = 8;
const N = ({ v }: { v: string | number }) => <bdi dir="ltr" class="num">{v}</bdi>;
type Load = { kind: 'loading' } | { kind: 'ready' } | { kind: 'error'; title: string; msg: string };
type Snack = { text: string; action?: string; onAction?: () => void; id: number };

export function ShoppingScreen({ themeToggle }: { themeToggle?: any }) {
  const live = isLive();
  const [src, setSrc] = useState<ShoppingSource | null>(() => live ? new HttpShopping() : null);
  useEffect(() => { if (!live) import('../api/shopping-mock').then(m => setSrc(new m.default())); }, []);
  if (!src) return <><TopAppBar title="רשימת קניות" /><div class="empty"><LoadingIndicator size={56} contained label="טוען" /></div></>;
  return <ShoppingBody src={src} themeToggle={themeToggle} />;
}

function ShoppingBody({ src, themeToggle }: { src: ShoppingSource; themeToggle?: any }) {
  const [list, setList] = useState<ShopList | null>(null);
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [down, setDown] = useState<string | null>(null);        // 502/503 after we had a list: banner, list read-only
  const [text, setText] = useState('');
  const [adding, setAdding] = useState(false);
  const [snack, setSnack] = useState<Snack | null>(null);
  const [showAll, setShowAll] = useState(false);
  const inflight = useRef(0); const shown = useRef<ShopList | null>(null);
  const snackT = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const toast = (t: string, action?: string, onAction?: () => void, ms = 4000) => {
    clearTimeout(snackT.current); const id = Date.now(); setSnack({ text: t, action, onAction, id });
    snackT.current = setTimeout(() => setSnack(s => s?.id === id ? null : s), ms);
  };
  const show = (l: ShopList) => { if (shown.current && shown.current.rev === l.rev && JSON.stringify(shown.current) === JSON.stringify(l)) return; shown.current = l; setList(l); };

  const refresh = async (manual = false) => {
    if (inflight.current) return;                                    // skip a tick while a write is in flight
    try { const l = await src.list(); if (inflight.current) return; show(l); setLoad({ kind: 'ready' }); setDown(null); }
    catch (e) {
      const p = problemOf(e);
      if (shown.current) { setDown(p.status === 503 || p.status === 502 || p.status === 0 ? p.title : p.title); if (manual) toast(p.title); }
      else setLoad({ kind: 'error', title: p.title, msg: p.msg });
    }
  };
  useEffect(() => {
    refresh();
    const iv = setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, REFRESH_MS);
    const vis = () => { if (document.visibilityState === 'visible') refresh(); };
    const on = () => refresh();
    document.addEventListener('visibilitychange', vis); addEventListener('focus', on); addEventListener('online', on);
    return () => { clearInterval(iv); document.removeEventListener('visibilitychange', vis); removeEventListener('focus', on); removeEventListener('online', on); clearTimeout(snackT.current); };
  }, []);

  /** one write: optimistic local move, base_rev = the rev on screen, the response list replaces local state */
  const write = async (op: Parameters<ShoppingSource['write']>[0], body: Record<string, unknown>, optimistic?: (l: ShopList) => ShopList) => {
    const base = shown.current;
    if (base && optimistic) { const o = optimistic(base); shown.current = o; setList(o); }
    inflight.current++;
    try {
      const r = await src.write(op, base && op !== 'add' && !('undo' in body) ? { ...body, base_rev: base.rev } : body);
      shown.current = r.list; setList(r.list); setDown(null); return r;
    } catch (e) {
      const we = e instanceof WriteError ? e : new WriteError(0, 'network', 'אין חיבור לשרת הבית', '', '', null, null);
      if (we.list) { shown.current = we.list; setList(we.list); } else if (base) { shown.current = base; setList(base); }
      if (we.status === 409 && we.code === 'conflict') toast('הרשימה השתנתה בינתיים (טלגרם?) — רועננה');
      else if (we.status === 404) toast('הפריט כבר לא ברשימה — רועננה');
      else if (we.status === 400) toast(we.detail || we.title);
      else if (we.status === 502 || we.status === 503 || we.status === 0) { setDown(we.title); toast(`${we.title}. לא בוצע שינוי.`); }
      else toast(we.title);
      return null;
    } finally { inflight.current--; }
  };
  const move = (it: Item, check: boolean) => (l: ShopList): ShopList => {
    const u = l.unchecked.filter(x => x.id !== it.id), c = l.checked.filter(x => x.id !== it.id);
    const x = { ...it, checked: check };
    return { ...l, unchecked: check ? u : [...u, x], checked: check ? [x, ...c] : c, counts: { unchecked: check ? u.length : u.length + 1, checked: check ? c.length + 1 : c.length } };
  };
  const toggle = (it: Item) => { if (!down) write(it.checked ? 'uncheck' : 'check', { id: it.id }, move(it, !it.checked)); };
  const remove = async (it: Item) => {
    if (down) return;
    const r = await write('remove', { id: it.id }, l => ({ ...l, unchecked: l.unchecked.filter(x => x.id !== it.id), checked: l.checked.filter(x => x.id !== it.id),
      counts: { unchecked: l.unchecked.filter(x => x.id !== it.id).length, checked: l.checked.filter(x => x.id !== it.id).length } }));
    if (r) toast(r.text || `הוסר: ${it.item}`, 'בטל', () => { setSnack(null); write('add', { item: it.item, ...(it.qty != null ? { qty: it.qty, unit: it.unit ?? 'unit' } : {}) }); }, UNDO_MS);
  };
  const add = async (e?: Event) => {
    e?.preventDefault(); const t = text.trim(); if (!t || adding || down) return;
    setAdding(true); const r = await write('add', { text: t }); setAdding(false);
    if (r) { setText(''); toast(r.text || 'נוסף'); }
  };
  const clearChecked = async () => {
    const r = await write('clear-checked', {}, l => ({ ...l, checked: [], counts: { ...l.counts, checked: 0 } }));
    if (r && r.list.undo?.kind === 'checked') toast(`נוקו ${r.list.undo.count} מסומנים`, 'בטל', async () => { setSnack(null); const u = await write('clear-checked', { undo: true }); if (u) toast(u.text || 'שוחזר'); }, UNDO_MS);
    else if (r) toast(r.text || 'נוקו המסומנים');
  };

  const l = list;
  const checkedShown = l ? (showAll || l.checked.length <= COLLAPSE ? l.checked : l.checked.slice(0, COLLAPSE)) : [];
  return <>
    <TopAppBar title="רשימת קניות"
      subtitle={l ? <span class="shop-sub"><N v={l.counts.unchecked} /> לקנות{l.counts.checked ? <> · <N v={l.counts.checked} /> נקנו</> : null}</span> : load.kind === 'loading' ? 'טוען…' : 'אין נתונים'}
      actions={<><IconButton icon="refresh" label="רענן עכשיו" class="shop-refresh" onClick={() => refresh(true)} />{themeToggle}</>} />
    <div class="sr-only" aria-live="polite">{l ? `${l.counts.unchecked} פריטים לקנות` : ''}</div>

    {load.kind === 'loading' && !l && <div class="page shop-page" aria-busy="true" aria-label="טוען את רשימת הקניות">
      <div class="sk sk-h" />{[0, 1, 2, 3].map(i => <div class="sk sk-row" key={i} />)}<span class="sr-only">טוען…</span></div>}

    {load.kind === 'error' && !l && <div class="page st-fill"><StatusContainer role="error" icon="cloud_off" live="polite" title={load.title}
      action={<Button variant="tonal" icon="refresh" class="shop-retry" onClick={() => { setLoad({ kind: 'loading' }); refresh(true); }}>נסה שוב</Button>}>
      <span class="shop-err">{load.msg}</span></StatusContainer></div>}

    {l && <div class="page shop-page">
      {down && <StatusContainer role="warning" icon="cloud_off" live="polite" title="רשימת הקניות לא זמינה כרגע"
        action={<Button variant="text" icon="refresh" class="shop-retry" onClick={() => refresh(true)}>נסה שוב</Button>}>
        <span class="shop-down">מוצגת הרשימה האחרונה, לקריאה בלבד. <bdi>{down}</bdi></span></StatusContainer>}

      <form class="shop-add" onSubmit={add as any} aria-label="הוספה לרשימה">
        <TextField label="מה להוסיף? (למשל: חלב, 2 מלפפון)" value={text} onInput={setText} maxLength={500} disabled={!!down} id="shop-add-input" />
        <Button variant="filled" icon="add" class="shop-add-btn" type="submit" disabled={!text.trim() || adding || !!down}>{adding ? 'מוסיף…' : 'הוסף'}</Button>
      </form>

      <section class="shop-sec shop-todo" aria-labelledby="shop-todo-h">
        <div class="section-head"><h2 id="shop-todo-h">לקנות <span class="shop-count">(<N v={l.counts.unchecked} />)</span></h2></div>
        {l.unchecked.length === 0
          ? <div class="empty shop-empty"><Icon name="shopping_basket" size={40} /><h3 class="t-title-m">הרשימה ריקה</h3>
              <p class="t-body-m c-variant">מוסיפים כאן או בטלגרם (״תוסיף חלב״). מה שנוסף בטלגרם מופיע כאן תוך כמה שניות.</p></div>
          : <ul class="shop-list" role="list" aria-label="לקנות">{l.unchecked.map(it => <Row key={it.id} it={it} disabled={!!down} onToggle={toggle} onRemove={remove} />)}</ul>}
      </section>

      {l.checked.length > 0 && <section class="shop-sec shop-done" aria-labelledby="shop-done-h">
        <hr class="divider" />
        <div class="section-head"><h2 id="shop-done-h">נקנו <span class="shop-count">(<N v={l.counts.checked} />)</span></h2>
          <Button variant="text" icon="delete" class="shop-clear" onClick={clearChecked} disabled={!!down}>נקה מסומנים</Button></div>
        <ul class="shop-list" role="list" aria-label="נקנו">{checkedShown.map(it => <Row key={it.id} it={it} disabled={!!down} onToggle={toggle} onRemove={remove} />)}</ul>
        {l.checked.length > COLLAPSE && <Button variant="text" icon={showAll ? 'expand_less' : 'expand_more'} class="shop-more" onClick={() => setShowAll(!showAll)}>
          {showAll ? 'הצג פחות' : <>הצג את כל <N v={l.checked.length} /></>}</Button>}
      </section>}

      <ComparePanel src={src} list={l} disabled={!!down} toast={toast} refreshList={async () => { await refresh(true); return shown.current; }} />
      <p class="t-body-s c-variant shop-foot">הרשימה משותפת עם טלגרם · מתעדכנת כל 10 שניות כשהמסך פתוח · לחיצה על פריט מסמנת שנקנה</p>
    </div>}
    {snack && <Snackbar key={snack.id} text={snack.text} action={snack.action} onAction={snack.onAction} />}
  </>;
}

function Row({ it, disabled, onToggle, onRemove }: { it: Item; disabled: boolean; onToggle: (it: Item) => void; onRemove: (it: Item) => void }) {
  const q = fmtQty(it);
  return <li class={`shop-row${it.checked ? ' checked' : ''}`} data-id={it.id}>
    <button type="button" class="shop-tap state" role="checkbox" aria-checked={it.checked} disabled={disabled}
      aria-label={`${it.item}${q ? ' ' + q : ''}${it.checked ? ': נקנה. לחיצה מחזירה לרשימה' : ': לחיצה מסמנת שנקנה'}`} onClick={() => onToggle(it)}>
      <Icon name={it.checked ? 'checkbox' : 'checkbox_blank'} class="shop-box" />
      <span class="shop-txt"><span class="shop-name"><bdi>{it.item}</bdi>{q && <> <bdi dir="ltr" class="shop-qty num">{q}</bdi></>}</span>
        {(it.note || it.category) && <span class="shop-note t-body-s c-variant"><bdi>{[it.note, it.category].filter(Boolean).join(' · ')}</bdi></span>}</span>
      {it.addedBy === 'telegram' && <span class="shop-src t-label-s c-variant" title="נוסף מטלגרם">טלגרם</span>}
    </button>
    <IconButton icon="delete" label={`הסר את ${it.item}`} class="shop-del" disabled={disabled} onClick={() => onRemove(it)} />
  </li>;
}

/* ---------------- compare + carts (CC 0024) ---------------- */
const SH_OPEN = ['pending_approval', 'approved', 'running'];
const reqId = () => 'web-' + Array.from(crypto.getRandomValues(new Uint8Array(6)), b => b.toString(16).padStart(2, '0')).join('');
const mins = (s: number) => Math.max(1, Math.ceil(s / 60));
// a countdown, never a clock time: "42 שנ׳" under a minute, "23 דק׳" above (an m:ss like 23:00 reads as 11 pm)
// "N שניות" up to 90 s, "N דק׳" above. Only the number is LTR-isolated (<N>): it reads "בעוד 23 דק׳", not "בעוד דק׳ 23"
const clock = (s: number) => s <= 90 ? <><N v={s} /> שניות</> : <><N v={Math.ceil(s / 60)} /> דק׳</>;
type Err = { title: string; msg: string } | null;

function ComparePanel({ src, list, disabled, toast, refreshList }: { src: ShoppingSource; list: ShopList; disabled: boolean; toast: (t: string) => void; refreshList: () => Promise<ShopList | null> }) {
  const [job, setJob] = useState<Job | null>(null);
  const [starting, setStarting] = useState(false);
  const [err, setErr] = useState<Err>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [cool, setCool] = useState<{ until: number; limit: RateLimit | null } | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const left = cool ? Math.max(0, Math.ceil((cool.until - now) / 1000)) : 0;
  useEffect(() => { if (!cool) return; const t = setInterval(() => { const n = Date.now(); setNow(n); if (n >= cool.until) setCool(null); }, 1000); return () => clearInterval(t); }, [cool]);
  const alive = useRef(true); const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => { src.status().then(j => { if (alive.current && j) setJob(j); }, () => { /* no job yet / CC down: the button still works */ });
    return () => { alive.current = false; clearTimeout(timer.current); }; }, []);
  // poll while the job runs (job.retry_after s) or while a Super-Hist cart is open (5 s); stop on anything else
  useEffect(() => {
    clearTimeout(timer.current);
    if (!job) return;
    const open = job.status === 'running' || (job.shCart && SH_OPEN.includes(job.shCart.status));
    if (!open) return;
    timer.current = setTimeout(async () => {
      try { const j = await src.status(job.jobId); if (alive.current && j) setJob(j); }
      catch (e) { const p = problemOf(e); if (p.status === 404) { setJob(null); setErr({ title: 'ההשוואה לא נמצאה', msg: 'הרץ השוואה חדשה.' }); } else if (alive.current) setJob({ ...job }); }
    }, (job.status === 'running' ? job.retryAfter : SH_POLL_S) * 1000);
    return () => clearTimeout(timer.current);
  }, [job]);
  const start = async (rev: number | null = list.rev, again = true): Promise<void> => {
    setStarting(true); setErr(null); setInfo(null);
    try {
      const r = await src.compare(rev, reqId());
      if (r.kind === 'job') { setJob(r.job); if (r.reused === 'recent') toast('אותה רשימה הושוותה לפני פחות מ-10 דקות · מוצגת התוצאה'); else if (r.reused === 'running') toast('ההשוואה של הרשימה הזו כבר רצה · מציג אותה'); }
      else if (r.kind === 'empty') setInfo('אין פריטים לקנות ברשימה, אין מה להשוות.');
      else if (r.kind === 'busy') {
        const j = r.jobId ? await src.status(r.jobId).catch(() => null) : null;
        if (j) { setJob(j); toast('השוואה אחרת כבר רצה · מציג אותה'); }
        else setErr({ title: 'מרכז הבקרה עסוק בהשוואה אחרת', msg: `כנראה בקשה מטלגרם. אפשר לנסות שוב בעוד ${r.retryAfter} שניות.` });
      } else if (r.kind === 'changed') {
        if (!again) { setErr({ title: 'הרשימה משתנה כרגע', msg: 'נסה שוב בעוד רגע.' }); return; }
        toast('הרשימה השתנתה בינתיים · מרעננים ומשווים את מה שמוצג'); const l = await refreshList(); return start(l?.rev ?? r.rev, false);
      } else { const n = Date.now(); setNow(n); setCool({ until: n + r.retryAfter * 1000, limit: r.limit }); }
    } catch (e) { const p = problemOf(e); setErr({ title: p.title, msg: p.msg }); }
    finally { if (alive.current) setStarting(false); }
  };
  const running = job?.status === 'running';
  const count = list.counts.unchecked;
  const stale = job?.status === 'done' && job.snapshotRev != null && job.snapshotRev !== list.rev;
  return <section class="shop-sec shop-compare" aria-labelledby="shop-cmp-h">
    <hr class="divider" />
    <div class="section-head"><h2 id="shop-cmp-h">השוואת מחירים ועגלות</h2></div>
    <Card variant="filled" class="shop-cmp-card">
      <div class="row shop-cmp-row"><Icon name="savings" size={28} />
        <p class="grow t-body-m">משווה את <N v={count} /> הפריטים שלקנות ב{SITES.map(s => SITE_NAME[s]).join(', ')}. רק בדיקת מחירים: לא נכנס לחשבון, לא שולח SMS, לא מזמין.</p></div>
      <Button variant={job?.status === 'done' ? 'tonal' : 'filled'} icon={job?.status === 'done' ? 'refresh' : 'sell'} class="shop-cmp-btn" onClick={() => start()} disabled={starting || running || disabled || count === 0 || left > 0}
        aria-describedby={left > 0 ? 'shop-cool' : undefined} data-cooldown={left > 0 ? (cool!.limit ?? 'neutral') : undefined}>
        {starting ? 'מתחיל…' : running ? 'משווה…' : left > 0 ? <>אפשר לנסות שוב בעוד {clock(left)}</> : job?.status === 'done' ? 'השווה שוב' : 'השווה מחירים'}</Button>
      {left > 0 && <StatusContainer role="neutral" icon={cool!.limit === 'hourly' ? 'hourglass_top' : 'timer'}
        title={cool!.limit === 'hourly' ? 'הגעת למכסת ההשוואות לשעה' : cool!.limit === 'gap' ? 'רגע בין השוואה להשוואה' : 'רגע לפני השוואה נוספת'}>
        <span id="shop-cool" class={`shop-cool ${cool!.limit ?? 'neutral'}`}>{cool!.limit === 'hourly'
          ? <>מותר עד <N v={6} /> השוואות חדשות בשעה, כדי לא להעמיס על אתרי הסופרים. </>
          : cool!.limit === 'gap' ? <>בין השוואה חדשה לבאה צריך לחכות דקה, כדי לא להעמיס על אתרי הסופרים. </>
          : <>מרכז הבקרה מגביל את קצב ההשוואות כדי לא להעמיס על אתרי הסופרים. </>}אפשר לנסות שוב בעוד {clock(left)}.</span></StatusContainer>}
      {count === 0 && !job && <p class="t-body-s c-variant">אין פריטים לקנות, אין מה להשוות.</p>}
      {running && <div class="shop-cmp-run" role="status" aria-live="polite"><LinearProgress indeterminate label="משווה מחירים" />
        <span class="t-body-s c-variant">משווה <N v={job!.snapshotCount} /> פריטים בשלושת האתרים…{job!.eta ? <> עוד כ-<N v={mins(job!.eta)} /> דק׳</> : null}</span></div>}
      {info && <StatusContainer role="info" icon="info" title="אין מה להשוות"><span class="shop-cmp-info">{info}</span></StatusContainer>}
      {err && <StatusContainer role="error" icon="error" live="polite" title={err.title}><span class="shop-cmp-err">{err.msg}</span></StatusContainer>}
      {job?.status === 'failed' && <StatusContainer role="error" icon="error" live="polite" title="ההשוואה נכשלה"><span class="shop-cmp-err">{job.error ? <>מרכז הבקרה: <bdi>{job.error}</bdi>. </> : null}אפשר להשוות שוב.</span></StatusContainer>}
      {stale && <p class="t-body-s shop-stale" role="note"><Icon name="info" size={18} /> הרשימה השתנתה מאז ההשוואה. אפשר להשוות שוב.</p>}
    </Card>
    {job?.status === 'done' && job.result && <Results job={job} r={job.result} src={src} onJob={j => alive.current && setJob(j)} />}
  </section>;
}

function Results({ job, r, src, onJob }: { job: Job; r: Result; src: ShoppingSource; onJob: (j: Job) => void }) {
  const ok = r.sites.filter(s => s.status === 'ok').sort((a, b) => (a.commonTotal ?? Infinity) - (b.commonTotal ?? Infinity));
  const order = [...ok, ...r.sites.filter(s => s.status !== 'ok')];
  const rec = r.recommended.other;
  const shSkipped = r.sites.find(s => s.site === 'super_hist')?.status === 'login_required';
  return <div class="shop-results" aria-label="תוצאות ההשוואה">
    {shSkipped && <StatusContainer role="warning" icon="person_off" title="הסופר החברתי דולג: לא מחובר"><span class="shop-sh-skipped">לא מחובר לסופר החברתי, לכן הוא לא נכלל בהשוואה. ההשוואה היא בין רמי לוי לשופרסל בלבד.</span></StatusContainer>}
    {r.cheapest ? <div class="shop-best"><p class="t-title-m"><Icon name="savings" size={22} /><span>הכי זול: {SITE_NAME[r.cheapest.site]}</span></p>
      <p class="t-body-s c-variant">על <N v={r.commonItems} /> המוצרים שנמצאו בכל האתרים{r.savings ? <> · חוסך <N v={ils(r.savings.amount)} /> לעומת {SITE_NAME[r.savings.vs]}</> : null}</p></div>
      : <p class="t-body-m shop-best c-variant">אין השוואה הוגנת: פחות משני אתרים החזירו מחירים, או שאין מוצרים משותפים.</p>}
    {rec && <p class="t-body-s shop-rec"><Icon name="lightbulb" size={18} /><span>המלצת השבוע: {r.recommended.superHist ? <><N v={r.recommended.superHist.lines} /> מוצרים בסופר החברתי, ועוד </> : null}
      <N v={rec.lines} /> ב{SITE_NAME[rec.site]}{rec.final != null ? <> (<N v={ils(rec.final)} />{rec.fee ? <>, כולל משלוח <N v={ils(rec.fee)} /></> : null})</> : null}</span></p>}
    <div class="shop-sites">{order.map(s => <SiteCard key={s.site} s={s} best={s.site === r.cheapest?.site} job={job} src={src} onJob={onJob} />)}</div>
    {r.differs.length > 0 && <section class="shop-differs" aria-labelledby="shop-dif-h"><h3 id="shop-dif-h" class="t-title-s">גדלי אריזה שונים</h3>
      <p class="t-body-s c-variant">כדאי להשוות לפי מחיר ליחידה.</p>
      <ul class="shop-dif-list" role="list">{r.differs.map(d => <li key={d.item} class="shop-dif"><span class="shop-dif-name"><bdi>{d.item}</bdi></span>
        <span class="shop-dif-prices">{SITES.filter(s => s in d.packs).map(s => <span key={s} class="shop-dif-p">{SITE_NAME[s]}: <bdi>{d.packs[s] ?? '—'}</bdi></span>)}</span></li>)}</ul></section>}
    {r.review.length > 0 && <section class="shop-tocheck" aria-labelledby="shop-chk-h"><h3 id="shop-chk-h" class="t-title-s">לבדיקה</h3>
      <ul class="shop-chk-list" role="list">{r.review.map((t, i) => <li key={i} class="shop-chk"><Icon name="help" size={18} /><span><bdi>{t.item}</bdi>{t.site ? <span class="c-variant"> · {SITE_NAME[t.site]}</span> : null}
        {t.reason && <span class="c-variant"> · <bdi>{t.reason}</bdi></span>}</span></li>)}</ul><p class="t-body-s c-variant">לא נספרים בסכום.</p></section>}
    {r.substituted.length > 0 && <section class="shop-subst" aria-labelledby="shop-sub-h"><h3 id="shop-sub-h" class="t-title-s">הוחלפו בדומה</h3>
      <ul class="shop-chk-list" role="list">{r.substituted.map((t, i) => <li key={i} class="shop-chk"><Icon name="swap_horiz" size={18} /><span><bdi>{t.item}</bdi><span class="c-variant"> · {SITE_NAME[t.site]}: <bdi>{t.got}</bdi>{t.note ? <> (<bdi>{t.note}</bdi>)</> : null}</span></span></li>)}</ul></section>}
    {r.missing.length > 0 && <section class="shop-missing" aria-labelledby="shop-mis-h"><h3 id="shop-mis-h" class="t-title-s">לא נמצאו</h3>
      <ul class="shop-chk-list" role="list">{r.missing.map(t => <li key={t.item} class="shop-chk"><Icon name="search_off" size={18} /><span><bdi>{t.item}</bdi><span class="c-variant"> · {t.sites.map(s => SITE_NAME[s]).join(', ')}</span></span></li>)}</ul></section>}
    {r.items.length > 0 && <details class="shop-items"><summary class="t-title-s">פירוט לפי מוצר</summary>
      <ul class="shop-it-list" role="list">{r.items.map((it, i) => <li key={i} class="shop-it"><span class="shop-it-name"><bdi>{it.listText}</bdi></span>
        <span class="shop-it-cells">{SITES.filter(s => it.perSite[s]).map(s => { const c = it.perSite[s]!; return <span key={s} class={`shop-cell ${c.state}`}>{SITE_NAME[s]}: {c.cost != null && c.state !== 'missing' ? <N v={ils(c.cost)} /> : 'לא נמצא'}{c.state === 'review' || c.state === 'choice' ? ' (לבדיקה)' : c.state === 'substituted' ? ' (הוחלף)' : ''}</span>; })}</span></li>)}</ul></details>}
  </div>;
}

const ST_TEXT: Record<string, string> = { error: 'החיפוש באתר נכשל', blocked: 'האתר חסם זמנית', skipped: 'לא נבחר להשוואה', login_required: 'דולג: לא מחובר' };
function SiteCard({ s, best, job, src, onJob }: { s: SiteResult; best: boolean; job: Job; src: ShoppingSource; onJob: (j: Job) => void }) {
  const [cart, setCart] = useState<CartResult | null>(null);
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setBusy(true);
    try { const c = await src.cart(job.jobId, s.site); setCart(c); if (s.site === 'super_hist' && c.kind === 'approval') src.status(job.jobId).then(j => j && onJob(j), () => {}); }
    finally { setBusy(false); }
  };
  const name = SITE_NAME[s.site];
  const okSite = s.status === 'ok';
  return <Card variant={best ? 'elevated' : 'outlined'} class={`shop-site${best ? ' best' : ''}${okSite ? '' : ' off'}`} data-site={s.site} data-status={s.status}>
    <div class="shop-site-head"><Icon name="storefront" size={24} /><h4 class="t-title-m grow">{name}</h4>{best && <Chip kind="assist" icon="savings">הכי זול</Chip>}</div>
    {okSite ? <>
      <div class="shop-site-total">{s.commonTotal != null ? <N v={ils(s.commonTotal)} /> : <span class="c-variant">אין מחיר</span>}</div>
      <p class="t-body-s c-variant shop-site-cov">על המוצרים המשותפים{s.delta ? <> · יקר ב-<N v={ils(s.delta)} /></> : null}</p>
      <p class="t-body-s c-variant shop-site-cov"><N v={s.found ?? 0} /> מוצרים נמצאו{s.missing ? <> · <N v={s.missing} /> חסרים</> : null}{s.total != null ? <> · סה״כ שלהם <N v={ils(s.total)} /></> : null}</p>
    </> : <StatusContainer role={s.status === 'skipped' ? 'neutral' : 'warning'} icon={s.status === 'login_required' ? 'person_off' : 'block'} title={ST_TEXT[s.status] ?? 'לא זמין'}>
      <span class="shop-site-why">{s.status === 'login_required' ? 'לא מחובר לסופר החברתי, לכן הוא לא נכלל בהשוואה.' : s.reason ? <bdi>{s.reason}</bdi> : null}</span></StatusContainer>}
    {s.cartKind === 'link' && okSite && <>
      {!cart && <Button variant="tonal" icon="cart" class="shop-cart-btn" disabled={busy || !s.cartAvailable} onClick={create}>{busy ? 'יוצר קישור…' : 'צור עגלה'}</Button>}
      {cart?.kind === 'links' && <div class="shop-links">{cart.urls.map((u, i) =>
        <a key={u} class="btn state tonal s shop-link" href={u} target="_blank" rel="noopener noreferrer" data-site={s.site}><Icon name="open_in_new" />
          <span>פתח את העגלה ב{name}{cart.urls.length > 1 ? <> (חלק <N v={`${i + 1}/${cart.urls.length}`} />)</> : null}</span></a>)}
        <p class="t-body-s c-variant">{cart.note ? <bdi>{cart.note}</bdi> : SITE_CART_NOTE[s.site]}{cart.notInLink.length > 0 && <> · לא בקישור: <bdi>{cart.notInLink.join(', ')}</bdi></>}</p></div>}
      {cart?.kind === 'problem' && <StatusContainer role="error" icon="error" title={cart.title} action={cart.code === 'proposal_cap' || cart.status === 429 ? undefined : <Button variant="text" icon="refresh" onClick={create}>נסה שוב</Button>}><span class="shop-cart-err" data-code={cart.code}>{cart.msg}</span></StatusContainer>}
      {!cart && <p class="t-body-s c-variant shop-site-note">{SITE_CART_NOTE[s.site]}</p>}
    </>}
    {s.site === 'super_hist' && okSite && <SuperHist s={s} sh={job.shCart} cart={cart} busy={busy} onCreate={create} src={src} />}
  </Card>;
}

const SH_TEXT: Record<string, [string, string]> = {
  pending_approval: ['ממתין לאישור שלך', 'העגלה תתמלא רק אחרי לחיצה על ״אשר״. בלי אישור תוך 15 דקות, כלום לא קורה.'],
  approved: ['אושר · מתחיל למלא את העגלה', 'זה רץ ברקע במרכז הבקרה.'],
  running: ['ממלא את העגלה בסופר החברתי…', 'זה רץ ברקע. אפשר לסגור את הדף.'],
  done: ['העגלה בסופר החברתי מוכנה', 'התשלום וההזמנה אצלך, באתר.'],
  partial: ['חלק מהמוצרים נכנסו לעגלה', 'בדוק את העגלה באתר.'],
  failed: ['מילוי העגלה נכשל', 'אפשר לבקש שוב.'],
  unverified: ['לא הצלחתי לוודא את העגלה', 'בדוק את העגלה באתר.'],
  login_required: ['הסופר החברתי דולג: לא מחובר', 'לא מחובר לסופר החברתי, לכן העגלה לא מולאה. כלום לא נכתב.'],
  denied: ['נדחה', 'לא נכתב כלום לעגלה. אפשר לבקש שוב.'],
  expired: ['פג תוקף', 'לא נכתב כלום לעגלה. אפשר לבקש שוב.'],
  no_changes: ['אין מה להוסיף', 'כל המוצרים כבר בעגלה בסופר החברתי.'],
};
/** The Super-Hist cart: "מלא עגלה (באישור)" -> the kit's CC approval card (nonce + a real click). Status follows job.super_hist_cart (polled). */
function SuperHist({ s, sh, cart, busy, onCreate, src }: { s: SiteResult; sh: ShCart | null; cart: CartResult | null; busy: boolean; onCreate: () => void; src: ShoppingSource }) {
  const ap = cart?.kind === 'approval' ? cart : null;
  const status = sh?.status ?? ap?.status ?? null;
  // login_required (job or cart 409): no login CTA in this package and no "ask again" (it would only 409 again)
  const login = status === 'login_required' || (cart?.kind === 'login' && !sh);
  const again = !login && (!status || ['denied', 'expired', 'failed'].includes(status));
  const url = sh?.cartUrl ?? ap?.cartUrl ?? null;
  const t = status ? SH_TEXT[status] : null;
  return <div class="shop-sh" data-sh={status ?? 'none'}>
    {status && t && <StatusContainer role={status === 'done' ? 'success' : ['failed', 'denied', 'expired', 'login_required'].includes(status) ? 'warning' : 'info'} icon={status === 'done' ? 'check_circle' : status === 'pending_approval' ? 'shield_lock' : status === 'login_required' ? 'person_off' : 'shopping_cart'} live="polite" title={t[0]}>
      <span class="shop-sh-status">{t[1]}{sh?.written != null ? <> · נכנסו <N v={sh.written} /></> : null}{sh?.failed ? <> · נכשלו <N v={sh.failed} /></> : null}</span></StatusContainer>}
    {ap?.approval ? <SuperHistCard key={ap.approval.id} a0={ap.approval} src={src} />
      : status === 'pending_approval' ? <Button variant="tonal" icon="shield_lock" class="shop-cart-btn" disabled={busy} onClick={onCreate}>הצג את כרטיס האישור</Button> : null}
    {cart?.kind === 'login' && !sh && <StatusContainer role="warning" icon="person_off" title={SH_TEXT.login_required[0]}><span class="shop-sh-skipped">{SH_TEXT.login_required[1]}</span></StatusContainer>}
    {cart?.kind === 'problem' && <StatusContainer role="error" icon="error" title={cart.title}><span class="shop-cart-err" data-code={cart.code}>{cart.msg}</span></StatusContainer>}
    {again && !(cart?.kind === 'problem' && cart.code === 'proposal_cap') && <Button variant="filled" icon="shield_lock" class="shop-cart-btn" disabled={busy || !s.cartAvailable} onClick={onCreate}>{busy ? 'מכין בקשת אישור…' : status ? 'בקש אישור חדש' : 'מלא עגלה (באישור)'}</Button>}
    {(status === 'done' || status === 'partial' || status === 'unverified' || status === 'no_changes') && url &&
      <a class="btn state filled s shop-link" href={url} target="_blank" rel="noopener noreferrer" data-site="super_hist"><Icon name="open_in_new" /><span>פתח את העגלה בסופר החברתי</span></a>}
    {!status && <p class="t-body-s c-variant shop-site-note">{SITE_CART_NOTE.super_hist}</p>}
  </div>;
}

/** The existing CC approval card (chat/cards.tsx): approve / deny = POST /api/v1/approvals/<id>/decision with the card's nonce. SSE + 2 s poll. */
function SuperHistCard({ a0, src }: { a0: Approval; src: ShoppingSource }) {
  const [a, setA] = useState<Approval>(a0);
  const final = a.state !== 'pending' && !(a.state === 'approved' && a.ccStatus !== 'executed' && a.ccStatus !== 'failed');
  useEffect(() => {
    if (final) return;
    const off = events().on((type, data) => { if (type === 'approval.updated' && data?.approval?.id === a0.id) setA(data.approval); });
    const t = setInterval(async () => { try { setA(await src.approval(a0.id)); } catch { /* keep polling */ } }, 2000);
    return () => { off(); clearInterval(t); };
  }, [a0.id, final]);
  // the card is mirrored to Telegram: whoever decides first wins (CC). A late web tap gets the final card back (alreadyDecided), never a 2nd decision
  // a late attempt answered already_decided: show that card, then re-read the card so the final state + side are current (no 2nd action either way)
  const decide = async (id: string, d: 'approve' | 'deny') => {
    const r = await src.decide(id, d, a.nonce); setA(r);
    if (r.alreadyDecided) { try { const f = await src.approval(id); setA({ ...f, alreadyDecided: true }); } catch { /* keep r */ } }
  };
  const tg = a.decidedVia === 'telegram-button' || a.decidedVia === 'telegram-reply';
  const elsewhere = a.state !== 'pending' && (!!a.alreadyDecided || (!!a.decidedVia && a.decidedVia !== 'web'));
  const decidedText = tg && a.state === 'denied' ? 'כבר הוחלט (נדחה בטלגרם)' : tg && a.state === 'approved' ? 'כבר הוחלט (אושר בטלגרם)' : 'כבר הוחלט';
  return <div class="shop-sh-pending" role="region" aria-label="מילוי עגלה בסופר החברתי: כרטיס אישור" data-state={a.state} data-elsewhere={elsewhere ? '1' : undefined}>
    <ApprovalCard a={a} onDecide={decide} />
    {elsewhere && <p class="t-body-s c-variant shop-sh-elsewhere" role="status" data-side={tg ? 'telegram' : 'unknown'}><Icon name="info" size={18} /> <strong class="shop-sh-decided">{decidedText}</strong>. אין כאן פעולה נוספת.</p>}</div>;
}

