/** מחירים (price tracker, Ben 08:11: 7th phone tab + rail entry). Real module against עילוי's plan r2 §5 (`/api/v1/pricewatch/*`, kit-proxied,
 *  same-origin, CSRF on writes). Design = mockup-price-tracker-v2 (הידור): summary card, desktop add bar / phone FAB + sheet, filter chips,
 *  one row per product (התחלתי · עכשיו · שינוי), a note line for statuses that need one, ⋮ menu (פתח בחנות · מחיר יעד · מחיר התחלתי ידני · הסר).
 *  Statuses / reasons / errors / directions are shown with the API's label_he (item *_label_he, problem label_he, GET /labels), with the r2
 *  table as a minimal fallback (api/pricewatch.ts FALLBACK). Add = POST /items -> 202 {item, job_id, poll_after_s} -> GET /jobs/{id} every
 *  poll_after_s until done|failed (keeps running if the sheet is closed). 409 duplicate -> «הצג ברשימה» highlights item_id. No refresh button
 *  (refresh is 403 refresh_disabled by default). Example data: only via the dev fixture (dynamic import, never in the production build).
 *  r2 of the screen (r4 contract): Hebrew store names (store_name_he), supported stores from GET /stores, 403 writes_disabled = its own
 *  read-only state, Israeli-store (Web Unlocker) pauses per item and per page (unlocker block), unknown statuses shown generically.
 *  r3 (pricewatch r6): kit /health features.writes=false opens straight into the read-only state (no failed write needed), and the
 *  page-level Israeli-store banner title comes from /labels `banner` (plain Hebrew). Nothing else of the approved r2 design changed.
 *  r4 (pricewatch r7): `deferred` rows (info, not a problem), the ONE server-picked page banner, and the Israeli-store add allowance
 *  (unlocker.adds_remaining, authoritative) in the add sheet + 429 unlocker_adds_exhausted with its reset time.
 *  r5 (pricewatch r8, GAPS-R4-ANSWERS; Ben 14:55 add_mode = borrow): the borrow note (why adds_remaining grows after the 12:00 retry, from
 *  borrow_open / borrow_opens_at), reset/unblock times as Israel-local time + countdown from resets_at / adds_unblock_at (00:00, 02:00, 03:00,
 *  DST nights), adds_block_reason pre-blocks the add before sending (reason-specific copy), and the ONE server banner incl.
 *  credit_guard_reached (no client-side credit banner any more). */
import { useEffect, useRef, useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { BottomSheet, Button, Card, Dialog, Fab, Icon, LinearProgress, LoadingIndicator, Menu, Snackbar, StatusContainer, TextField, TopAppBar } from '../ds';
import type { MenuItemDef } from '../ds';
import { isLive } from '../mode';
import { HttpPricewatch, bannerLabel, bannerKey, isDailyLimitedUrl, addsAllowance, addsBlock, blocksUrl, borrowHint, whenWithCountdown, atText, ilTime, countdown, FALLBACK, needsAttention, isKnownStatus, storeName, curSym, dmy, label, money, parsePrice, pctText, problemOf, retryAfter, safeHttps, safeImg, when,
  type Item, type ItemList, type JobState, type Labels, type PricewatchSource, type PwProblem, type KnownStatus, type Store, type AddsBlock, type BorrowHint,
  type Unlocker, type CreditGuard } from '../api/pricewatch';
import '../ds/prices.css';

const N = ({ v, class: c }: { v: string | number; class?: string }) => <bdi dir="ltr" class={'num' + (c ? ' ' + c : '')}>{v}</bdi>;
const REFRESH_MS = 5 * 60_000, JOB_MAX_MS = 35 * 60_000;
/** status -> colour role + icon (presentation only; the words come from the API) */
type Role = 'info' | 'neutral' | 'success' | 'error' | 'warning';
const ST_UI: Record<KnownStatus, { role: Role; icon: string }> = {
  pending: { role: 'info', icon: 'hourglass_top' }, tracking: { role: 'neutral', icon: 'sell' }, price_down: { role: 'success', icon: 'arrow_downward' },
  price_up: { role: 'error', icon: 'arrow_upward' }, target_hit: { role: 'success', icon: 'flag' }, out_of_stock: { role: 'error', icon: 'block' },
  not_found: { role: 'error', icon: 'search_off' }, unsupported: { role: 'neutral', icon: 'do_not_disturb_on' }, currency_changed: { role: 'warning', icon: 'currency_exchange' },
  paused_credit_guard: { role: 'warning', icon: 'pause_circle' }, error: { role: 'error', icon: 'error' },
  // r4: Israeli-store (Web Unlocker) pauses — resume by themselves tomorrow
  paused_unlocker_daily: { role: 'warning', icon: 'schedule' }, zone_suspended: { role: 'warning', icon: 'cloud_off' },
  paused_unlocker_errors: { role: 'warning', icon: 'warning' },
  // r7: planned for tomorrow's 06:00 check, not an error
  deferred: { role: 'info', icon: 'hourglass_top' },
};
/** an unknown (future) status: paused_* = warning + pause, anything else = neutral + info; its words still come from label_he */
const stUi = (s: string): { role: Role; icon: string } => (ST_UI as Record<string, { role: Role; icon: string }>)[s]
  ?? (s.startsWith('paused') ? { role: 'warning', icon: 'pause_circle' } : { role: 'neutral', icon: 'info' });
const MUTED = new Set<string>(['out_of_stock', 'not_found', 'unsupported', 'error', 'paused_credit_guard', 'paused_unlocker_daily', 'zone_suspended', 'paused_unlocker_errors']);
const isMuted = (it: Item) => MUTED.has(it.status) || (!isKnownStatus(it.status) && it.current_is_stale);
/** supported stores: GET /stores (r4 GAPS-2), Hebrew names; nothing hardcoded */
const storeNames = (st: Store[] | null) => (st ?? []).map(x => x.name_he || x.name);
type Filter = 'all' | 'down' | 'up' | 'out' | 'attn';
type Sheet = null
  | { step: 'form'; url: string; target: string; p?: PwProblem; at?: number; local?: { url?: string; target?: string } }
  | { step: 'job'; url: string; jobId: string; state: JobState; item: Item }
  | { step: 'done'; item: Item }
  | { step: 'failed'; url: string; item: Item };
type DialogS = null | { kind: 'target' | 'start' | 'delete'; item: Item };
type Snack = { text: string; id: number } | null;

export function PricesScreen({ themeToggle }: { themeToggle?: any }) {
  const live = isLive();
  const [src, setSrc] = useState<PricewatchSource | null>(() => live ? new HttpPricewatch() : null);
  useEffect(() => { if (!live) import('../api/pricewatch-fixture').then(m => setSrc(new m.default())); }, []);
  if (!src) return <><TopAppBar title="מעקב מחירים" /><div class="empty"><LoadingIndicator size={56} contained label="טוען" /></div></>;
  return <PricesBody src={src} themeToggle={themeToggle} />;
}

function PricesBody({ src, themeToggle }: { src: PricewatchSource; themeToggle?: any }) {
  const [data, setData] = useState<ItemList | null>(null);
  const [loadErr, setLoadErr] = useState<PwProblem | null>(null);     // first load failed (no list to show)
  const [down, setDown] = useState<PwProblem | null>(null);           // a later refresh failed: banner over the last good list
  const [L, setL] = useState<Labels | null>(null);
  const [stores, setStores] = useState<Store[] | null>(null);
  const [writesOff, setWritesOff] = useState<PwProblem | null>(null);   // r4: 403 writes_disabled seen (or r6 /health writes:false) -> read-only mode
  /** r6 GAPS-R2-1: features.writes === false -> read-only up front; true -> clear; absent -> keep whatever a 403 told us */
  const checkWrites = (clearFirst = false) => {
    if (clearFirst) setWritesOff(null);
    src.features().then(f => { if (!alive.current) return;
      if (f.writes === false) setWritesOff({ title: FALLBACK.error.writes_disabled, status: 403, code: 'writes_disabled' });
      else if (f.writes === true) setWritesOff(null); }, () => { /* unknown: keep */ });
  };
  const [filter, setFilter] = useState<Filter>('all');
  const [focusId, setFocusId] = useState<number | null>(null);
  const [sheet, setSheet] = useState<Sheet>(null);
  const [busy, setBusy] = useState(false);
  const [deskUrl, setDeskUrl] = useState('');
  const [menu, setMenu] = useState<{ item: Item; el: HTMLElement } | null>(null);
  const [dialog, setDialog] = useState<DialogS>(null);
  const [snack, setSnack] = useState<Snack>(null);
  const [now, setNow] = useState(Date.now());                          // drives retry-after countdowns
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const alive = useRef(true);

  const toast = (text: string) => { setSnack({ text, id: Date.now() }); };
  useEffect(() => { if (!snack) return; const t = setTimeout(() => setSnack(null), 6000); return () => clearTimeout(t); }, [snack]);
  const merge = (it: Item) => setData(d => d && (d.items.some(x => x.id === it.id) ? { ...d, items: d.items.map(x => x.id === it.id ? it : x) } : { ...d, items: [it, ...d.items] }));

  const load = async () => {
    try { const d = await src.list(); if (!alive.current) return; setData(d); setLoadErr(null); setDown(null); }
    catch (e) { if (!alive.current) return; const p = problemOf(e); setData(d => { if (d) setDown(p); else setLoadErr(p); return d; }); }
  };
  useEffect(() => {
    alive.current = true; load(); src.labels().then(l => alive.current && setL(l), () => { /* fallback labels */ });
    src.stores().then(st => alive.current && setStores(st), () => { /* no hint chips */ });
    checkWrites();
    const iv = setInterval(() => { if (document.visibilityState === 'visible') load(); }, REFRESH_MS);
    const vis = () => { if (document.visibilityState === 'visible') load(); };
    document.addEventListener('visibilitychange', vis);
    return () => { alive.current = false; clearInterval(iv); document.removeEventListener('visibilitychange', vis); timers.current.forEach(clearTimeout); timers.current.clear(); };
  }, [src]);
  useEffect(() => { const iv = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(iv); }, []);
  useEffect(() => { if (focusId == null) return; requestAnimationFrame(() => document.querySelector(`.pt-item[data-id="${focusId}"]`)?.scrollIntoView({ block: 'center' })); }, [focusId, data]);

  /* ---------- 202 add polling (r5.2: GET /items/{id} via src.job(itemId) after poll_after_s; continues with the sheet closed) */
  const track = (jobId: string, url: string, afterS: number | undefined, started = Date.now(), misses = 0) => {
    const key = String(jobId);
    clearTimeout(timers.current.get(key));
    const wait = Math.max(1, Math.min(120, Number(afterS) || 5)) * 1000;
    timers.current.set(key, setTimeout(async () => {
      timers.current.delete(key);
      if (!alive.current) return;
      try {
        const j = await src.job(key);
        if (!alive.current) return;
        if (j.item) merge(j.item);
        if (j.state === 'done' || j.state === 'failed') {
          setSheet(s => s && s.step === 'job' && s.jobId === key ? (j.state === 'done' ? { step: 'done', item: j.item } : { step: 'failed', url, item: j.item }) : s);
          if (j.state === 'done' && j.item) setFocusId(j.item.id);
          load();
          return;
        }
        setSheet(s => s && s.step === 'job' && s.jobId === key ? { ...s, state: j.state, item: j.item ?? s.item } : s);
        if (Date.now() - started < JOB_MAX_MS) track(key, url, j.poll_after_s, started);
      } catch (e) {
        const p = problemOf(e);
        if (p.status === 404) { load(); return; }                       // job gone (item deleted): the list is the truth
        if (Date.now() - started < JOB_MAX_MS) track(key, url, Math.min(60, 5 * 2 ** misses), started, misses + 1);
      }
    }, wait));
  };

  /* ---------- add */
  const submit = async (rawUrl: string, rawTarget: string) => {
    const url = rawUrl.trim();
    if (!url) return setSheet({ step: 'form', url, target: rawTarget, local: { url: 'צריך להדביק קישור לדף המוצר' } });
    const t = parsePrice(rawTarget);
    if (Number.isNaN(t)) return setSheet({ step: 'form', url, target: rawTarget, local: { target: 'מחיר לא תקין. למשל 4.00' } });
    setBusy(true);
    try {
      const r = await src.add(url, t);
      merge(r.item);
      if (r.job_id == null || r.item.status !== 'pending') setSheet(r.item.status === 'pending' || !needsAttention(r.item) ? { step: 'done', item: r.item } : { step: 'failed', url, item: r.item });
      else { const id = String(r.item.id); setSheet({ step: 'job', url, jobId: id, state: 'queued', item: r.item }); track(id, url, r.poll_after_s); }
      setDeskUrl('');
    } catch (e) { const p = problemOf(e); if (p.code === 'writes_disabled') setWritesOff(p); if (p.status === 429 && (p.unlocker || p.code === 'credit_guard')) load();   // r7/r8: fresh allowance, block + banner
      setSheet({ step: 'form', url, target: rawTarget, p, at: Date.now() }); }
    finally { setBusy(false); }
  };
  const openAdd = (url = '') => setSheet({ step: 'form', url, target: '' });
  const showInList = (id: number) => { setSheet(null); setFilter('all'); setFocusId(id); };

  /* ---------- row actions */
  const menuItems = (it: Item): MenuItemDef[] => [
    ...(safeHttps(it.url) ? [{ id: 'open', label: 'פתח בחנות', icon: 'open_in_new', onSelect: () => { window.open(it.url, '_blank', 'noopener,noreferrer'); } }] : []),
    ...(writesOff ? [] : [
    { id: 'target', label: 'מחיר יעד', icon: 'flag', onSelect: () => setDialog({ kind: 'target', item: it }) },
    { id: 'start', label: 'מחיר התחלתי ידני', icon: 'edit', onSelect: () => setDialog({ kind: 'start', item: it }) },
    { id: 'del', label: 'הסר מהמעקב', icon: 'delete', danger: true, sep: true, onSelect: () => setDialog({ kind: 'delete', item: it }) }]),
  ];
  /** write error -> one Hebrew line (label_he first) */
  const errLine = (p: PwProblem) => {
    const ra = retryAfter(p);
    const base = p.status === 401 ? 'צריך להתחבר מחדש' : label(L, 'error', p.code, p.label_he) || p.title;
    return ra && p.status === 429 ? `${base}. אפשר לנסות שוב בעוד ${waitText(ra)}.` : base;
  };
  const patch = async (it: Item, body: Record<string, unknown>): Promise<string | null> => {
    try { const r = await src.patch(it.id, body as any); merge(r.item); return null; }
    catch (e) { const p = problemOf(e); if (p.status === 404) { load(); setDialog(null); toast('המוצר כבר לא ברשימה'); return null; } if (p.code === 'writes_disabled') setWritesOff(p); return errLine(p); }
  };
  const remove = async (it: Item): Promise<string | null> => {
    try { await src.remove(it.id); setData(d => d && { ...d, items: d.items.filter(x => x.id !== it.id) }); toast('הוסר מהמעקב'); return null; }
    catch (e) { const p = problemOf(e); if (p.status === 404) { load(); return null; } if (p.code === 'writes_disabled') setWritesOff(p); return errLine(p); }
  };

  /* ---------- render */
  const sub = data ? data.items.length ? <>{<N v={data.items.length} />} מוצרים{data.last_checked_at ? <> · נבדק {when(data.last_checked_at)}</> : null}</> : 'אין מוצרים במעקב'
    : loadErr ? label(L, 'error', loadErr.code, loadErr.label_he) || loadErr.title : undefined;
  const top = <TopAppBar title="מעקב מחירים" subtitle={sub} actions={themeToggle} />;
  const layers = <>
    {sheet && <AddSheet sheet={sheet} L={L} busy={busy} now={now} data={data} stores={stores} onClose={() => setSheet(null)} onSubmit={submit} onAgain={() => openAdd()} onShow={showInList}
      onEdit={(url, target) => setSheet({ step: 'form', url, target })} />}
    {menu && <Menu label={`פעולות ל-${menu.item.title ?? menu.item.url}`} anchor={menu.el} onClose={() => setMenu(null)} items={menuItems(menu.item)} />}
    {dialog?.kind === 'target' && <TargetDialog item={dialog.item} onClose={() => setDialog(null)} onSave={v => patch(dialog.item, { target_price: v })} />}
    {dialog?.kind === 'start' && <StartDialog item={dialog.item} onClose={() => setDialog(null)} onSave={(v, cur) => patch(dialog.item, { manual_start_price: v, manual_start_currency: cur })} />}
    {dialog?.kind === 'delete' && <DeleteDialog item={dialog.item} onClose={() => setDialog(null)} onDelete={() => remove(dialog.item)} />}
    {snack && <Snackbar key={snack.id} text={snack.text} />}
  </>;

  if (!data && !loadErr) return <>{top}<div class="empty"><LoadingIndicator size={56} contained label="טוען מוצרים" /></div></>;
  if (!data) return <>{top}<main class="page pt-page"><PageError p={loadErr!} L={L} onRetry={() => { setLoadErr(null); load(); }} /></main>{layers}</>;

  const items = data.items, cg = data.credit_guard, un = data.unlocker;
  const bk = bannerKey(data);   // r7/r8: the server's ONE banner (6 keys, incl. credit_guard_reached; no UI precedence, no client credit banner)
  const banners = <>
    {bk && <PageBanner L={L} k={bk} un={un} cg={cg} stores={stores} now={now} />}
    {writesOff && <WritesOffBanner p={writesOff} L={L} onRetry={() => { checkWrites(true); load(); }} />}
    {down && <DownBanner p={down} L={L} onRetry={load} />}
  </>;
  const hint = storeNames(stores);
  const deskAdds = addsAllowance(un, cg);   // r7: the API's value, shown as-is (r8 borrow: may be 17)
  const deskBlock = addsBlock(un, cg), deskIL = isDailyLimitedUrl(deskUrl, stores);   // r8: the server's adds_block_reason
  if (!items.length) return <>{top}<main class="page pt-page">
    {banners}
    <div class="empty pt-empty"><span class="pt-empty-art" aria-hidden="true"><Icon name="sell" /></span>
      <h2 class="t-headline-s">עוד אין מוצרים במעקב</h2>
      <p class="t-body-l c-variant">מדביקים קישור לדף של מוצר. המחיר של אותו רגע נשמר כמחיר ההתחלתי, ומשם בודקים אותו פעם ביום.</p>
      <p class="pt-example-url">https://www.aliexpress.com/item/…</p>
      <Button variant="filled" size="m" icon="add" onClick={() => openAdd()} disabled={!!writesOff}>הוסף מוצר ראשון</Button>
      {hint.length ? <p class="t-body-s c-variant pt-hint">חנויות נתמכות כרגע: {hint.join(', ')}</p> : null}</div>
  </main>{layers}</>;

  const n = { down: items.filter(i => i.direction === 'down').length, up: items.filter(i => i.direction === 'up').length,
    out: items.filter(i => i.status === 'out_of_stock').length, attn: items.filter(needsAttention).length };
  const shown = items.filter(it => filter === 'all' || (filter === 'down' && it.direction === 'down') || (filter === 'up' && it.direction === 'up')
    || (filter === 'out' && it.status === 'out_of_stock') || (filter === 'attn' && needsAttention(it)));
  const inferred = items.some(i => i.currency_inferred);
  const fchip = (id: Filter, text: string, c?: number) => <button type="button" class={'chip state' + (filter === id ? ' selected' : '')} aria-pressed={filter === id}
    onClick={() => { setFilter(id); setFocusId(null); }}>{filter === id && <Icon name="check" />}<span>{text}</span>{c != null && <> <N v={c} /></>}</button>;

  return <>{top}<main class="page pt-page">
    {banners}
    <Card xl class="pt-sum" as="section" aria-label="סיכום">
      <div class="pt-sum-figs" role="list">
        <div class="pt-fig" role="listitem"><span class="pt-fig-v"><N v={items.length} /></span><span class="pt-fig-l">במעקב</span></div>
        <div class="pt-fig" role="listitem"><span class="pt-fig-v"><N v={n.down} /></span><span class="pt-fig-l">ירדו מההתחלה</span></div>
        <div class="pt-fig" role="listitem"><span class="pt-fig-v"><N v={n.up} /></span><span class="pt-fig-l">עלו מההתחלה</span></div>
      </div>
      <div class="pt-check"><Icon name="schedule" /><span><strong>נבדק פעם ביום, ב-<N v="06:00" />.</strong><br />
        בדיקה אחרונה: {when(data.last_checked_at)} · הבאה: {when(data.next_check_at)}
        {n.attn ? <><br /><N v={n.attn} /> דורשים טיפול.</> : null}</span></div>
    </Card>
    {!writesOff && <form class="pt-addbar" aria-label="הוספת מוצר" onSubmit={e => { e.preventDefault(); const v = ((e.currentTarget as HTMLFormElement).querySelector('input')?.value ?? deskUrl).trim();
      // r7/r8: a link the server's adds_block_reason refuses opens the sheet (reason + unblock time, submit disabled) instead of sending
      if (v && !blocksUrl(deskBlock, isDailyLimitedUrl(v, stores))) { openAdd(v); submit(v, ''); } else openAdd(v || undefined); }}>
      <TextField label="קישור לדף המוצר" value={deskUrl} onInput={setDeskUrl} type="url" inputMode="url" dir="ltr" autoComplete="off" leadingIcon="link"
        supporting={blocksUrl(deskBlock, deskIL) ? blockShort(L, deskBlock!, un, new Date(now))
          : deskAdds != null && deskIL ? addsShort(deskAdds, borrowHint(un))
          : `המחיר שייקרא עכשיו יישמר כמחיר ההתחלתי${hint.length ? ' · ' + hint.join(', ') : ''}`} />
      <Button variant="filled" icon="add" type="submit">הוסף</Button>
    </form>}
    <div class="pt-section-h"><h2 class="t-title-m">המוצרים שלי</h2><span class="t-body-s c-variant">לפי סדר ההוספה</span></div>
    <div class="pt-filters" role="group" aria-label="סינון">{fchip('all', 'הכל')}{fchip('down', 'ירדו', n.down)}{fchip('up', 'עלו', n.up)}{fchip('out', 'אזלו', n.out)}{n.attn ? fchip('attn', 'דורש טיפול', n.attn) : null}</div>
    {shown.length ? <ul class="pt-list" aria-label="מוצרים במעקב">{shown.map(it => <Row key={it.id} it={it} L={L} focus={focusId === it.id}
      onMenu={el => setMenu({ item: it, el })} />)}</ul> : <p class="t-body-m c-variant pt-nofilter">אין מוצרים בסינון הזה.</p>}
    <p class="pt-foot">מחירים מוצגים במטבע של החנות, בלי המרה לשקלים. ב-Amazon וב-AliExpress אלה מחירי החנות האמריקאית בדולר, בלי משלוח ומכס.
      {inferred ? <> «<N v="$" /> (משוער)» = המטבע זוהה לפי הסימן <N v="$" />.</> : null}
      {cg ? <> מכסת הקריאות החודש: <N v={cg.used.toLocaleString('en-US')} /> מתוך <N v={cg.stop_at.toLocaleString('en-US')} />.</> : null}</p>
  </main>
  {!writesOff && <div class="pt-fab"><Fab icon="add" label="הוסף מוצר" extended onClick={() => openAdd()} /></div>}
  {layers}</>;
}

// r5: «3 שעות ו-30 דקות» instead of r4's rounded-up hours (a DST night's 12600 s used to read «4 שעות»)
const waitText = countdown;
/* ---------- r5 (pricewatch r8): the Israeli-store add allowance, the borrow note, the add block */
const addsCount = (n: number) => n === 1 ? 'נותרה הוספה אחת מחנויות בישראל היום' : `נותרו ${n} הוספות מחנויות בישראל היום`;
/** borrow (Ben 14:55): why the number may grow today — from borrow_open / borrow_opens_at only (a hint, never a promise) */
function borrowNote(h: BorrowHint): string {
  if (!h) return '';
  if (h.kind === 'open') return 'כולל בדיקות יומיות שלא נוצלו, כי הבדיקה החוזרת של היום הסתיימה';
  if (h.kind === 'opens_at') return `ייתכן שיתפנו עוד אחרי ${ilTime(h.at)}, כשהבדיקה החוזרת של היום תסתיים`;
  return 'ייתכן שיתפנו עוד כשהבדיקה החוזרת של היום תסתיים';
}
/** desktop add bar: one line */
const addsShort = (n: number, h: BorrowHint) => `${addsCount(n)}${borrowNote(h) ? ' · ' + borrowNote(h) : ''}`;
/** block title per adds_block_reason: the API's own error label (what its 429 would say), except `quota` while borrowing can still open
 *  today — the label says «אפשר לנסות שוב מחר», which would be wrong before the 12:00 retry */
function blockTitle(L: Labels | null, b: AddsBlock, un: Unlocker | null | undefined): string {
  switch (b.reason) {
    case 'quota': return borrowHint(un) && borrowHint(un)!.kind !== 'open' ? 'ההוספות מחנויות בישראל נגמרו בינתיים' : label(L, 'error', 'unlocker_adds_exhausted');
    case 'paused': return label(L, 'error', 'unlocker_adds_exhausted');
    case 'breaker': return label(L, 'error', 'unlocker_errors');
    case 'zone': return label(L, 'error', 'zone_suspended');
    case 'credit': return label(L, 'error', 'credit_guard');
    default: return 'אי אפשר להוסיף כרגע מוצרים מחנויות בישראל';
  }
}
const blockShort = (L: Labels | null, b: AddsBlock, un: Unlocker | null | undefined, now: Date) =>
  `${blockTitle(L, b, un)}${b.at ? ` · אפשר שוב ${atText(b.at, now)}` : ''}`;
/** the body: reason-specific, with the unblock time from adds_unblock_at (zone: null -> no time, Ben checks the panel) */
function blockBody(b: AddsBlock, un: Unlocker | null | undefined, now: Date): string {
  const at = whenWithCountdown(b.at, now), again = at ? `אפשר שוב ${at}.` : 'אפשר לנסות שוב מאוחר יותר.';
  const h = borrowHint(un), others = ' מוצרים מחנויות אחרות אפשר להוסיף כרגיל.';
  switch (b.reason) {
    case 'quota':
      if (h && h.kind !== 'open') return `${borrowNote(h)}.${at ? ` לכל המאוחר ${at}.` : ''}${others}`;
      return `ההוספות של היום מחנויות בישראל נוצלו. ${again}${others}`;
    case 'paused': return `כל הבדיקות של היום לחנויות בישראל נוצלו. ${again}${others}`;
    case 'breaker': return `כמה בדיקות ברצף נכשלו, אז עצרנו את הבדיקות לחנויות בישראל. ${again}${others}`;
    case 'zone': return `אין שעה ידועה לחזרה: צריך לבדוק את החשבון ב-Bright Data.${others}`;
    case 'credit': return `אי אפשר להוסיף עכשיו מוצרים מאף חנות, גם לא מחנויות בישראל. המכסה מתחדשת ${at || 'בתחילת החודש הבא'}. לא מוסיפים כסף בלי אישור שלך.`;
    default: return `${again}${others}`;
  }
}
const BLOCK_ICON: Record<string, string> = { quota: 'schedule', paused: 'schedule', breaker: 'warning', zone: 'cloud_off', credit: 'pause_circle' };

function PageError({ p, L, onRetry }: { p: PwProblem; L: Labels | null; onRetry: () => void }) {
  const off = p.status === 404;
  return <StatusContainer role={off ? 'neutral' : 'error'} icon={off ? 'info' : 'cloud_off'} live="assertive" title={off ? 'מעקב המחירים כבוי' : label(L, 'error', p.code, p.label_he) || p.title}
    action={off ? undefined : <Button variant="text" onClick={onRetry}>נסה שוב</Button>}>
    {off ? 'המודול לא פעיל בשרת הבית.' : p.code === 'worker_unavailable' ? 'שירות בדיקת המחירים לא עונה. המחירים לא אבדו, אפשר לנסות שוב עוד כמה דקות.'
      : p.status === 0 ? 'אין חיבור לשרת הבית. בודקים את החיבור ומנסים שוב.' : 'הרשימה לא נטענה. אפשר לנסות שוב.'}
  </StatusContainer>;
}
function DownBanner({ p, L, onRetry }: { p: PwProblem; L: Labels | null; onRetry: () => void }) {
  return <StatusContainer role="warning" live="polite" title={label(L, 'error', p.code, p.label_he) || p.title} action={<Button variant="text" onClick={onRetry}>נסה שוב</Button>}>
    מוצגת הרשימה מהטעינה האחרונה.</StatusContainer>;
}
/** r4/r7/r8: the ONE server-picked page banner (labels.BANNER_PRECEDENCE: zone_suspended > credit_guard_reached > unlocker_stopped >
 *  unlocker_errors > unlocker_daily_limit > unlocker_quota_reached). r8: credit_guard_reached replaces r4's client-side credit banner. */
function PageBanner({ L, k, un, cg, stores, now }: { L: Labels | null; k: string; un?: Unlocker; cg?: CreditGuard; stores: Store[] | null; now: number }) {
  const title = bannerLabel(L, k);
  // r7 unlocker_quota_reached: some Israeli items were deferred to tomorrow's first check — informational, the title says it all
  if (k === 'unlocker_quota_reached') return <StatusContainer role="info" icon="hourglass_top" live="polite" title={title} />;
  // r8 credit_guard_reached (GAPS-R4 §5): every check paused until the ledger month rolls over (adds_unblock_at when the block is `credit`)
  if (k === 'credit_guard_reached') {
    const at = un?.adds_block_reason === 'credit' ? atText(un.adds_unblock_at, new Date(now)) : '';
    return <StatusContainer role="warning" icon="pause_circle" live="polite" title={title}>
      {cg ? <>נוצלו <N v={cg.used.toLocaleString('en-US')} /> מתוך <N v={cg.stop_at.toLocaleString('en-US')} /> קריאות. </> : null}
      כל הבדיקות, גם של חנויות בישראל, חוזרות {at || 'ב-1 לחודש'}. לא מוסיפים כסף בלי אישור שלך.
    </StatusContainer>;
  }
  const il = (stores ?? []).filter(s => s.daily_limited).map(s => s.name_he || s.name);
  const other = (stores ?? []).filter(s => !s.daily_limited).map(s => s.name_he || s.name);
  const limit = k === 'unlocker_daily_limit';
  return <StatusContainer role="warning" icon={k === 'zone_suspended' ? 'cloud_off' : limit ? 'schedule' : 'warning'} live="polite" title={title}>
    {il.length ? <>{il.join(', ')}: </> : null}אין בדיקות עד מחר{limit && un ? <> (<N v={un.max} /> ביום)</> : null}.{other.length ? <> {other.join(', ')} ממשיכים כרגיל.</> : null}
  </StatusContainer>;
}
/** r4 GAPS-8: PRICEWATCH_WRITES_PER_MIN=0 -> every write answers 403 writes_disabled; reads keep working */
function WritesOffBanner({ p, L, onRetry }: { p: PwProblem; L: Labels | null; onRetry: () => void }) {
  return <StatusContainer role="neutral" icon="block" live="polite" title={label(L, 'error', 'writes_disabled', p.label_he)}
    action={<Button variant="text" onClick={onRetry}>בדוק שוב</Button>}>
    אפשר לראות את המוצרים והמחירים, והבדיקות היומיות ממשיכות. הוספה, מחיר יעד והסרה חוזרים כשהמעקב יופעל שוב.
  </StatusContainer>;
}

function chip(role: string, icon: string, text: ComponentChildren, st?: string) {
  return <span class={`inline-status role-${role}`} data-st={st}><Icon name={icon} size={14} />{text}</span>;
}
function StatusChip({ it, L }: { it: Item; L: Labels | null }) {
  const u = stUi(it.status);
  return chip(u.role, u.icon, label(L, 'status', it.status, it.status_label_he), it.status);
}
function StockChip({ it }: { it: Item }) {
  if (['out_of_stock', 'pending', 'not_found', 'unsupported', 'error'].includes(it.status) || !isKnownStatus(it.status)) return null;
  if (it.in_stock === true) return chip('success', 'check_circle', 'במלאי');
  if (it.in_stock === false) return chip('error', 'block', 'לא במלאי');
  return chip('neutral', 'help', 'מלאי: לא ידוע');
}
function DeltaCell({ it, L }: { it: Item; L: Labels | null }) {
  const head = <span class="pt-p-l">שינוי</span>;
  if (it.status === 'pending') return <>{head}<span class="pt-p-s">אחרי הקריאה הראשונה</span></>;
  if (it.status === 'currency_changed' || (it.start_currency && it.current_currency && it.start_currency !== it.current_currency))
    return <>{head}<span class="pt-delta same"><Icon name="remove" /><span>אין השוואה</span></span><span class="pt-p-s">מטבע שונה מההתחלה</span></>;
  if (it.direction == null || it.delta == null || it.pct == null) return <>{head}<span class="pt-delta same"><span>—</span></span>
    {isMuted(it) && it.current_is_stale ? <span class="pt-p-s">אין קריאה חדשה</span> : null}</>;
  const k = it.direction === 'down' ? 'down' : it.direction === 'up' ? 'up' : 'same';
  const word = label(L, 'direction', it.direction, it.direction_label_he);
  const sr = k === 'same' ? `${word} מהמחיר ההתחלתי` : `${word} ב-${money(it.current_currency, Math.abs(it.delta))}, ${Math.abs(it.pct).toFixed(1)} אחוז מאז ההתחלה`;
  return <>{head}
    <span class={`pt-delta ${k}`} aria-hidden="true"><Icon name={k === 'down' ? 'arrow_downward' : k === 'up' ? 'arrow_upward' : 'remove'} />{k === 'same' ? <span>{word}</span> : <N v={money(it.current_currency, it.delta, true)} />}</span>
    <span class="pt-p-s" aria-hidden="true">{k === 'same' ? <><N v="0%" /> · מאז ההתחלה</> : <><N v={pctText(it.pct)} /> · {word}</>}</span><span class="sr-only">{sr}</span></>;
}
function Note({ it, L }: { it: Item; L: Labels | null }) {
  const r = label(L, 'reason', it.reason, it.reason_label_he);
  const next = it.next_check_at ? <> הבדיקה הבאה: {when(it.next_check_at)}.</> : null;
  let icon = 'info', body: ComponentChildren = null, lp = false;
  switch (it.status) {
    case 'pending': lp = true; body = 'קורא את המחיר מהחנות. ב-Amazon וב-AliExpress זה לוקח בדרך כלל 1–4 דקות.'; break;
    case 'target_hit': icon = 'flag'; body = <>מחיר היעד היה <N v={money(it.current_currency, it.target_price)} />. נשלחת התראה רק אליך.</>; break;
    case 'out_of_stock': body = 'ממשיכים לבדוק כל יום. כשיחזור למלאי תגיע התראה.'; break;
    case 'not_found': body = 'הדף של המוצר כבר לא קיים בחנות. המחיר האחרון שנקרא נשאר לתיעוד.'; break;
    case 'unsupported': body = r ? <>{r}. המוצר לא נבדק.</> : 'החנות של המוצר לא ברשימת החנויות הנתמכות.'; break;
    case 'currency_changed': body = <>החנות מציגה עכשיו מחיר ב-<N v={curSym(it.current_currency)} />, וההתחלה הייתה ב-<N v={curSym(it.start_currency)} />. לא משווים ולא שולחים התראה עד שהמטבע יחזור.</>; break;
    case 'paused_credit_guard': body = <>כל הבדיקות, גם של חנויות בישראל, נעצרו עד ה-1 לחודש. המחיר האחרון שנקרא נשאר.</>; break;
    case 'error': body = <>{r || label(L, 'status', 'error')}.{next}</>; break;
    case 'deferred': icon = 'hourglass_top';   // r7: not an error; first in line tomorrow
      body = <>{r ? <>{r}.</> : 'ייבדק מחר בבוקר.'}{it.deferred_until ? <> הבדיקה הבאה: {when(it.deferred_until)}.</> : null}</>; break;
    case 'tracking': case 'price_down': case 'price_up': return null;
    default:   // r4 Unlocker pauses + any future status: the API's reason label, then the next check
      if (!r && !it.next_check_at) return null;
      icon = stUi(it.status).icon; body = <>{r ? <>{r}.</> : null}{next}</>;
  }
  return <div class={`pt-note role-${stUi(it.status).role}`}>{lp ? <LinearProgress indeterminate label="בודק מחיר" /> : <Icon name={icon} />}<span>{body}</span></div>;
}
function Row({ it, L, focus, onMenu }: { it: Item; L: Labels | null; focus: boolean; onMenu: (el: HTMLElement) => void }) {
  const muted = isMuted(it), stale = it.current_is_stale && it.current_price != null;   // r2: current_is_stale (not_found/error/paused/unsupported)
  const name = it.title || it.url;
  const showList = it.list_price != null && it.current_price != null && it.list_price > it.current_price;
  return <li class={'pt-item' + (muted ? ' muted' : '') + (it.status === 'out_of_stock' ? ' oos' : '') + (focus ? ' focus' : '')} data-id={it.id} data-status={it.status}
    aria-current={focus ? 'true' : undefined}>
    <span class="pt-av" aria-hidden="true">{safeImg(it.image_url) ? <img src={it.image_url} alt="" /> : <Icon name="storefront" />}</span>
    <div class="pt-main"><span class="pt-name" dir="auto">{name}</span>
      <span class="pt-meta"><span dir="auto">{storeName(it)}</span><StatusChip it={it} L={L} /><StockChip it={it} />
        {it.target_price != null && it.status !== 'target_hit' ? <span class="pt-target"><Icon name="flag" size={14} />יעד <N v={money(it.current_currency ?? it.start_currency, it.target_price)} /></span> : null}</span></div>
    <div class="pt-prices">
      <div class="pt-p"><span class="pt-p-l">התחלתי</span><span class="pt-p-v"><N v={money(it.start_currency, it.start_price)} /></span>
        {it.start_date ? <span class="pt-p-s">מ-<N v={dmy(it.start_date)} />{it.start_source === 'manual' ? ' · ידני' : ''}</span> : null}</div>
      <div class="pt-p"><span class="pt-p-l">{it.status === 'pending' ? 'עכשיו' : stale ? 'אחרון שנקרא' : 'עכשיו'}</span>
        {it.status === 'pending' ? <span class="pt-p-s">{label(L, 'status', 'pending', it.status_label_he)}</span>
          : <span class="pt-p-v big"><N v={money(it.current_currency, it.current_price)} /></span>}
        {it.status !== 'pending' && stale && it.last_ok_at ? <span class="pt-p-s">נקרא <N v={dmy(it.last_ok_at.slice(0, 10))} /></span> : null}
        {showList ? <span class="pt-p-s">מחיר מחירון <s><N v={money(it.current_currency, it.list_price)} /></s></span> : null}
        {it.status !== 'pending' && it.currency_inferred ? <span class="pt-p-s"><N v={curSym(it.current_currency)} /> (משוער)</span> : null}</div>
      <div class="pt-p"><DeltaCell it={it} L={L} /></div>
    </div>
    <Note it={it} L={L} />
    <button type="button" class="btn icon-btn state standard pt-act" aria-haspopup="menu" aria-label={`פעולות ל-${name}`} title="פעולות"
      onClick={e => onMenu(e.currentTarget as HTMLElement)}><Icon name="more_vert" /></button>
  </li>;
}

/* ---------- add sheet */
// each new form state = a fresh AddForm (its fields start from that state). No mount effect copying props into state: that effect ran after
// paint and wiped a URL pasted right after the sheet opened (found by the e2e run).
const formKeys = new WeakMap<object, number>(); let formSeq = 0;
const keyOf = (o: object) => { let k = formKeys.get(o); if (k == null) formKeys.set(o, k = ++formSeq); return k; };
function AddSheet({ sheet, L, busy, now, data, stores, onClose, onSubmit, onAgain, onShow, onEdit }: { sheet: NonNullable<Sheet>; L: Labels | null; busy: boolean; now: number; data: ItemList | null; stores: Store[] | null;
  onClose: () => void; onSubmit: (u: string, t: string) => void; onAgain: () => void; onShow: (id: number) => void; onEdit: (u: string, t: string) => void }) {
  const title = sheet.step === 'done' ? 'המוצר נוסף למעקב' : 'הוספת מוצר למעקב';
  return <BottomSheet label={title} class="pt-sheet" onClose={onClose}><h2>{title}</h2>
    {sheet.step === 'form' ? <AddForm key={keyOf(sheet)} s={sheet} L={L} busy={busy} now={now} data={data} stores={stores} onClose={onClose} onSubmit={onSubmit} onShow={onShow} onEdit={onEdit} />
      : sheet.step === 'job' ? <JobView s={sheet} L={L} onClose={onClose} />
      : sheet.step === 'done' ? <SavedView item={sheet.item} L={L} onClose={onClose} onAgain={onAgain} />
      : <FailedView s={sheet} L={L} onClose={onClose} onAgain={onAgain} />}
  </BottomSheet>;
}
function AddForm({ s, L, busy, now, data, stores, onClose, onSubmit, onShow, onEdit }: { s: Extract<NonNullable<Sheet>, { step: 'form' }>; L: Labels | null; busy: boolean; now: number; data: ItemList | null; stores: Store[] | null;
  onClose: () => void; onSubmit: (u: string, t: string) => void; onShow: (id: number) => void; onEdit: (u: string, t: string) => void }) {
  const [url, setUrl] = useState(s.url), [target, setTarget] = useState(s.target);
  const p = s.p, code = p?.code;
  const lab = p ? label(L, 'error', code, p.label_he) || p.title : '';
  const ra = p && p.status === 429 ? retryAfter(p) : null;
  const left = ra ? Math.max(0, Math.min(ra, ra - Math.floor((now - (s.at ?? now)) / 1000))) : 0;   // r3: clamp, `now` may lag s.at by a tick
  const urlErr = s.local?.url ?? (code === 'invalid_url' || code === 'duplicate' || code === 'unsupported_store' ? lab : undefined);
  const targetErr = s.local?.target ?? (code === 'validation_failed' && s.target.trim() ? lab : undefined);
  const dup = code === 'duplicate' ? (p!.item ?? data?.items.find(i => i.id === p!.item_id)) : undefined;
  const dupId = code === 'duplicate' ? (p!.item_id ?? p!.item?.id) : undefined;
  const allowed = code === 'unsupported_store' && p!.allowed?.length ? p!.allowed.map(a => a.name_he || a.host) : storeNames(stores);
  const daily = (stores ?? []).filter(x => x.daily_limited).map(x => x.name_he || x.name);
  // r7: Israeli-store add allowance — adds_remaining is authoritative (never computed here); a 429's own unlocker block wins over the list
  const un = (p?.unlocker as ItemList['unlocker']) ?? data?.unlocker;
  const addsLeft = addsAllowance(un, data?.credit_guard);
  // r8: «מתאפס …» = the local Israel time of adds_unblock_at (else resets_at) + countdown — 00:00, 02:00, 03:00, DST nights; never assumed midnight
  const resetsAt = p?.adds_unblock_at ?? p?.resets_at ?? un?.resets_at ?? null;
  const isIL = isDailyLimitedUrl(url, stores);
  const resetTxt = whenWithCountdown(resetsAt, new Date(now));
  const hintB = borrowHint(un), note = borrowNote(hintB);
  const addsLine = addsLeft == null ? null : <>{addsLeft === 1 ? 'נותרה הוספה אחת מחנויות בישראל היום' : <>נותרו <N v={addsLeft} /> הוספות מחנויות בישראל היום</>}{note ? <span class="pt-borrow"> · {note}</span> : null}</>;
  // r8: the server's adds_block_reason (credit = every store; the others = Israeli links) blocks the add BEFORE sending
  const blk = addsBlock(un, data?.credit_guard), ilOut = blocksUrl(blk, isIL);
  const paste = async () => { try { const t = await navigator.clipboard.readText(); if (t) { setUrl(t.trim()); onEdit(t.trim(), target); } } catch { /* clipboard blocked: type it */ } };
  let box: ComponentChildren = null;
  if (p && code === 'duplicate') box = <><StatusContainer role="info" live="assertive" title={lab}>אותו מוצר (גם אם הקישור קצת שונה) כבר נמצא במעקב, עם המחיר ההתחלתי שלו.</StatusContainer>
    {dup ? <div class="pt-dup"><span class="t-title-s" dir="auto">{dup.title || dup.url}</span><span class="t-body-s c-variant"><span dir="auto">{storeName(dup)}</span> · התחלתי <N v={money(dup.start_currency, dup.start_price)} /></span></div> : null}</>;
  else if (p && code === 'unsupported_store') box = <StatusContainer role="error" live="assertive" title={lab}>כרגע אפשר להוסיף רק מהחנויות האלה:</StatusContainer>;
  else if (p && code === 'rate_limited') box = <StatusContainer role="warning" live="assertive" title={lab}>{left ? <>אפשר לנסות שוב בעוד {waitText(left)}.</> : 'אפשר לנסות שוב עכשיו.'}</StatusContainer>;
  else if (p && code === 'credit_guard') box = <StatusContainer role="warning" live="assertive" title={lab}>אי אפשר להוסיף עכשיו מוצרים מאף חנות, גם לא מחנויות בישראל. המכסה מתאפסת ב-1 לחודש{ra ? <> (עוד {waitText(left)})</> : null}. לא מוסיפים כסף בלי אישור שלך.</StatusContainer>;
  else if (p && code === 'writes_disabled') box = <StatusContainer role="neutral" icon="block" live="assertive" title={lab}>שום דבר לא נשמר. הרשימה והמחירים ממשיכים להתעדכן, ואפשר להוסיף שוב כשהמעקב יופעל.</StatusContainer>;
  else if (p && code === 'unlocker_adds_exhausted') box = <StatusContainer role="warning" icon="schedule" live="assertive" title={lab}>שום דבר לא נשמר.{note && hintB?.kind !== 'open' ? <> {note}.</> : null}{resetTxt ? <> {hintB && hintB.kind !== 'open' ? 'לכל המאוחר' : 'אפשר שוב'} {resetTxt}.</> : null} מוצרים מחנויות אחרות אפשר להוסיף כרגיל.</StatusContainer>;
  else if (p && p.status === 429) box = <StatusContainer role="warning" live="assertive" title={lab}>שום דבר לא נשמר.{ra ? <> אפשר לנסות שוב בעוד {waitText(left)}.</> : null}{daily.length && /unlocker|zone/.test(code ?? '') ? <> מוצרים מחנויות אחרות אפשר להוסיף.</> : null}</StatusContainer>;
  else if (p && code === 'worker_unavailable') box = <StatusContainer role="error" live="assertive" title={lab}>שירות בדיקת המחירים לא עונה. שום דבר לא נשמר. נסה שוב עוד כמה דקות.</StatusContainer>;
  else if (p && p.status === 403) box = <StatusContainer role="error" live="assertive" title={label(L, 'error', 'forbidden', p.label_he)}>הפעולה נחסמה. אם זה חוזר, צריך להתחבר מחדש.</StatusContainer>;
  else if (p && p.status === 401) box = <StatusContainer role="error" live="assertive" title="צריך להתחבר מחדש">החיבור פג. שום דבר לא נשמר.</StatusContainer>;
  else if (p && !urlErr && !targetErr) box = <StatusContainer role="error" live="assertive" title={lab}>{p.status === 0 ? 'בודקים את החיבור ומנסים שוב.' : 'שום דבר לא נשמר. אפשר לנסות שוב.'}</StatusContainer>;
  // r8: before sending — the server's adds_block_reason refuses this link: reason-specific copy + unblock time (submit disabled below)
  if (!p && ilOut) box = <StatusContainer role="warning" icon={BLOCK_ICON[blk!.reason] ?? 'schedule'} live="polite" title={blockTitle(L, blk!, un)}>
    <span data-block={blk!.reason}>{blockBody(blk!, un, new Date(now))}</span></StatusContainer>;
  else if (!p && isIL && addsLine) box = <p class="t-body-s c-variant pt-adds" role="status">{addsLine}.</p>;
  const blocked = busy || code === 'writes_disabled' || ilOut || (p?.status === 429 && code !== 'credit_guard' && left > 0 && left < 600);
  // read the DOM values on submit (not a possibly stale render closure)
  return <form class="pt-add" onSubmit={e => { e.preventDefault(); if (blocked) return; const f = e.currentTarget as HTMLFormElement;
    onSubmit(f.querySelector<HTMLInputElement>('input[type=url]')?.value ?? url, f.querySelector<HTMLInputElement>('.pt-target-tf input')?.value ?? target); }}>
    {!p && !s.local ? <p class="t-body-m c-variant">המחיר שייקרא עכשיו יישמר כמחיר ההתחלתי, ומשם נבדוק אותו פעם ביום.</p> : null}
    <TextField label="קישור לדף המוצר" value={url} onInput={setUrl} type="url" inputMode="url" dir="ltr" autoComplete="off" leadingIcon="link" error={urlErr}
      supporting="מדביקים את הקישור מדף המוצר (לא מדף חיפוש)"
      trailing={typeof navigator !== 'undefined' && 'clipboard' in navigator ? <button type="button" class="btn icon-btn state standard" aria-label="הדבק מהלוח" title="הדבק מהלוח" onClick={paste}><Icon name="content_paste" /></button> : undefined} />
    <div class="pt-target-tf"><TextField label="מחיר יעד (לא חובה)" value={target} onInput={setTarget} inputMode="decimal" dir="ltr" autoComplete="off" error={targetErr}
      supporting="לא חובה. אם ממלאים, כשהמחיר יגיע ליעד תגיע התראה. במטבע של החנות." /></div>
    {box}
    {(code === 'unsupported_store' || !p) && allowed.length ? <div class="stack" style="--gap:6px">{!p && <span class="t-label-m c-variant">חנויות נתמכות</span>}
      <div class="pt-stores" aria-label="חנויות נתמכות">{allowed.map(a => <span key={a} class="chip static" dir="auto">{a}</span>)}</div>
      {!p && daily.length ? <span class="t-body-s c-variant pt-daily">{daily.join(', ')}: מספר מוגבל של בדיקות ביום.{addsLine && !isIL && !ilOut ? <> {addsLine}.</> : null}</span> : null}</div> : null}
    <div class="pt-sheet-actions">
      <Button variant="text" onClick={onClose}>ביטול</Button>
      {code === 'duplicate' && dupId != null ? <Button variant="filled" onClick={() => onShow(dupId)}>הצג ברשימה</Button>
        : code === 'writes_disabled' ? null
        : <Button variant="filled" type="submit" disabled={blocked}>{busy ? 'שולח…' : p && code !== 'invalid_url' && code !== 'unsupported_store' && code !== 'validation_failed' ? 'נסה שוב' : 'קרא מחיר'}</Button>}
    </div>
  </form>;
}
function JobView({ s, L, onClose }: { s: Extract<NonNullable<Sheet>, { step: 'job' }>; L: Labels | null; onClose: () => void }) {
  const queued = s.state === 'queued';
  const pend = label(L, 'status', 'pending', s.item.status_label_he);
  return <>
    <div class="pt-url-echo">{s.url}</div>
    <div class="pt-reading" role="status" aria-live="polite"><div class="stack grow" style="--gap:10px">
      <span class="t-title-s">{pend}</span><LinearProgress indeterminate label="בודק מחיר" />
      <ol class="pt-steps" aria-label="שלבים">
        <li class="done"><Icon name="check_circle" />הקישור תקין, <span dir="auto">{storeName(s.item)}</span></li>
        <li class={queued ? 'now' : 'done'}><Icon name={queued ? 'hourglass_top' : 'check_circle'} />{queued ? 'ממתין בתור' : 'נכנס לתור'}</li>
        <li class={queued ? '' : 'now'}><Icon name={queued ? 'help' : 'hourglass_top'} />קורא את המחיר מהחנות</li></ol>
      <span class="t-body-s c-variant">ב-Amazon וב-AliExpress זה לוקח בדרך כלל 1–4 דקות, בחנויות ישראליות כ-15 שניות. אפשר לסגור: המוצר כבר ברשימה עם «{pend}».</span></div></div>
    <div class="pt-sheet-actions"><Button variant="text" onClick={onClose}>סגור, ימשיך ברקע</Button></div>
  </>;
}
function SavedView({ item, L, onClose, onAgain }: { item: Item; L: Labels | null; onClose: () => void; onAgain: () => void }) {
  return <>
    <StatusContainer role="success" live="polite" title="נשמר. זה המחיר ההתחלתי.">מעכשיו נבדק פעם ביום ב-<N v="06:00" />, וכל שינוי יוצג ביחס למחיר הזה.</StatusContainer>
    <div class="pt-saved"><span class="t-title-m" dir="auto">{item.title || item.url}</span>
      <span class="pt-meta"><span dir="auto">{storeName(item)}</span><StatusChip it={item} L={L} /><StockChip it={item} /></span>
      <span class="pt-saved-price"><N v={money(item.start_currency ?? item.current_currency, item.start_price ?? item.current_price)} /></span>
      {item.currency_inferred ? <span class="t-body-s c-variant"><N v={curSym(item.current_currency)} /> (משוער)</span> : null}
      {item.target_price != null ? <span class="pt-target"><Icon name="flag" size={14} />יעד <N v={money(item.current_currency, item.target_price)} /></span> : null}
      {item.start_at ? <span class="t-body-s c-variant">נקרא {when(item.start_at)}</span> : null}</div>
    <div class="pt-sheet-actions"><Button variant="text" onClick={onAgain}>הוסף עוד</Button><Button variant="filled" onClick={onClose}>סיום</Button></div>
  </>;
}
function FailedView({ s, L, onClose, onAgain }: { s: Extract<NonNullable<Sheet>, { step: 'failed' }>; L: Labels | null; onClose: () => void; onAgain: () => void }) {
  const it = s.item, st = label(L, 'status', it.status, it.status_label_he), r = label(L, 'reason', it.reason, it.reason_label_he);
  return <>
    <div class="pt-url-echo">{s.url}</div>
    <StatusContainer role="error" live="assertive" title={<>לא הצלחנו לקרוא מחיר · {st}</>}>
      {it.status === 'not_found' ? 'החנות אומרת שהדף לא קיים.' : r ? `${r}.` : ''} המוצר נשאר ברשימה עם הסטטוס הזה, ואפשר להסיר אותו.</StatusContainer>
    <div class="pt-sheet-actions"><Button variant="text" onClick={onClose}>סגור</Button><Button variant="filled" onClick={onAgain}>נסה קישור אחר</Button></div>
  </>;
}

/* ---------- dialogs */
function TargetDialog({ item, onClose, onSave }: { item: Item; onClose: () => void; onSave: (v: number | null) => Promise<string | null> }) {
  const [v, setV] = useState(item.target_price != null ? String(item.target_price) : ''); const [err, setErr] = useState<string | undefined>(); const [busy, setBusy] = useState(false);
  const save = async (val: number | null) => { setBusy(true); const e = await onSave(val); setBusy(false); if (e) setErr(e); else onClose(); };
  const ok = () => { const n = parsePrice(v); if (Number.isNaN(n)) return setErr('מחיר לא תקין. למשל 4.00'); save(n); };
  return <Dialog title="מחיר יעד" icon="flag" onClose={onClose} actions={<>
    {item.target_price != null && <Button variant="text" onClick={() => save(null)} disabled={busy}>הסר יעד</Button>}
    <Button variant="text" onClick={onClose}>ביטול</Button><Button variant="text" onClick={ok} disabled={busy}>שמור</Button></>}>
    <form class="pt-dlg-form" onSubmit={e => { e.preventDefault(); ok(); }}>
      <span class="pt-dlg-name" dir="auto">{item.title || item.url}</span>
      <TextField label="מחיר יעד (לא חובה)" value={v} onInput={x => { setV(x); setErr(undefined); }} inputMode="decimal" dir="ltr" autoComplete="off" error={err}
        supporting={`במטבע של החנות${item.current_currency ? ` (${curSym(item.current_currency)})` : ''}. ריק = בלי יעד.`} />
    </form></Dialog>;
}
function StartDialog({ item, onClose, onSave }: { item: Item; onClose: () => void; onSave: (v: number, cur: string) => Promise<string | null> }) {
  const [v, setV] = useState(''); const [cur, setCur] = useState(item.current_currency || item.start_currency || 'ILS');
  const [err, setErr] = useState<string | undefined>(); const [busy, setBusy] = useState(false);
  const ok = async () => { const n = parsePrice(v); if (n == null || Number.isNaN(n)) return setErr('מחיר לא תקין. למשל 4.00'); setBusy(true); const e = await onSave(n, cur); setBusy(false); if (e) setErr(e); else onClose(); };
  const curs = Array.from(new Set([cur, 'ILS', 'USD']));
  return <Dialog title="מחיר התחלתי ידני" icon="edit" onClose={onClose} actions={<><Button variant="text" onClick={onClose}>ביטול</Button><Button variant="text" onClick={ok} disabled={busy}>שמור</Button></>}>
    <form class="pt-dlg-form" onSubmit={e => { e.preventDefault(); ok(); }}>
      <span class="pt-dlg-name" dir="auto">{item.title || item.url}</span>
      <span>השינוי יחושב מהמחיר הזה במקום מהמחיר שנקרא בעת ההוספה.</span>
      <TextField label="מחיר התחלתי" value={v} onInput={x => { setV(x); setErr(undefined); }} inputMode="decimal" dir="ltr" autoComplete="off" error={err} />
      <div class="pt-stores" role="group" aria-label="מטבע">{curs.map(c => <button key={c} type="button" class={'chip state' + (c === cur ? ' selected' : '')} aria-pressed={c === cur} onClick={() => setCur(c)}>
        {c === cur && <Icon name="check" />}<N v={`${curSym(c)} ${c}`} /></button>)}</div>
    </form></Dialog>;
}
function DeleteDialog({ item, onClose, onDelete }: { item: Item; onClose: () => void; onDelete: () => Promise<string | null> }) {
  const [err, setErr] = useState<string | undefined>(); const [busy, setBusy] = useState(false);
  const go = async () => { setBusy(true); const e = await onDelete(); setBusy(false); if (e) setErr(e); else onClose(); };
  return <Dialog title="להסיר מהמעקב?" icon="delete" onClose={onClose} actions={<><Button variant="text" onClick={onClose}>ביטול</Button>
    <Button variant="text" class="danger-text" onClick={go} disabled={busy}>{busy ? 'מסיר…' : 'הסר'}</Button></>}>
    <span>המוצר <bdi class="emph" dir="auto">«{item.title || item.url}»</bdi> יוסר מהרשימה ולא ייבדק יותר.</span>
    {err && <span class="pt-dlg-err" role="alert">{err}</span>}
  </Dialog>;
}
