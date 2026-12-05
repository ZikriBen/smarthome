import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { Button, Icon, IconButton, LinearProgress, List, ListItem, LoadingIndicator, Segmented, ShapeBadge, StatusContainer, TopAppBar, type Role } from '../ds';
import { Placeholder } from './Placeholder';
import { OtpCard } from './expenses/OtpCard';
import { exampleFetch, exampleOtpAnswer, otpResult, type FetchRun } from './expenses/otp';
import { HttpExpenses, MockExpenses, expensesEnabled, isExpensesOff, sourceSegments, CNI_LABEL, errorText, askBabot, txName, ils, ilsShort, monthName, monthShort, dayLabel, COVERAGE_WORD, KIND_WORD,
  type ExpensesSource, type Summary, type MonthEntry, type MonthDetail, type Status, type Tx, type TxPage, type Source, type Coverage, type AccountStatus } from '../api/expenses';
import { relTime } from '../format';
import '../ds/expenses.css';
import { isLive } from '../mode';

/** הוצאות (Ben 23:06): read-only expenses from CC 0021 through the kit (4 GETs). Simple charts (monthly spend, checking vs credit),
 *  card_not_itemized / income / pending as separate figures, upcoming billing months outside the series, archive status per account,
 *  transactions. v1.2 (Ben 07:23): READ-ONLY. In the live kit "משוך מסמכים חדשים" and "הזן קוד אימות" are disabled and marked "בקרוב",
 *  and there is no code path to a fetch / OTP endpoint (zero calls). The fetch + OTP card mock exists only in the design build. */
const COV_ROLE: Record<Coverage, Role> = { complete: 'success', to_date: 'info', partial: 'warning', open: 'info', upcoming: 'neutral', none: 'neutral' };
const FETCH: Record<string, [Role, string]> = { ok: ['success', 'תקין'], error: ['error', 'נכשל'], running: ['info', 'מושך…'], null: ['neutral', 'אין סטטוס'] };
const dt = new Intl.DateTimeFormat('he-IL', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Jerusalem' });
const pct = (v: number | null) => v == null ? '' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(Math.round(v))}%`;
const N = ({ v }: { v: string | number }) => <bdi dir="ltr" class="num">{v}</bdi>;
type Load<T> = { kind: 'loading' } | { kind: 'ready'; data: T } | { kind: 'error'; error: unknown };

export function ExpensesScreen({ themeToggle }: { themeToggle?: any }) {
  const [on, setOn] = useState<boolean | null>(null);
  useEffect(() => { expensesEnabled().then(setOn); }, []);
  if (on === null) return <><TopAppBar title="הוצאות" /><div class="empty"><LoadingIndicator size={56} contained label="טוען" /></div></>;
  if (!on) return <Placeholder title="הוצאות" />;
  return <ExpensesBody themeToggle={themeToggle} onOff={() => setOn(false)} />;
}

/** /health was only the hint (§7.2): the body asks /expenses/status + /summary, and a kit 404 or CC 503 expenses_disabled on either
 *  means OFF -> back to the "בקרוב" page (onOff). 503 archive_unavailable = on, no data -> the error state below. */
function ExpensesBody({ themeToggle, onOff }: { themeToggle?: any; onOff: () => void }) {
  const q = new URLSearchParams(location.search);
  const live = isLive();
  const src: ExpensesSource = useMemo(() => live ? new HttpExpenses() : new MockExpenses(q.get('exp') || 'ok'), []);
  const [sum, setSum] = useState<Load<Summary>>({ kind: 'loading' });
  const [st, setSt] = useState<Load<Status>>({ kind: 'loading' });
  const [month, setMonth] = useState('');
  const [detail, setDetail] = useState<Load<MonthDetail>>({ kind: 'loading' });
  const [filter, setFilter] = useState<'all' | Source>('all');
  const [tx, setTx] = useState<Load<TxPage>>({ kind: 'loading' });
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [mockFetch, setMockFetch] = useState(q.get('otp') ? true : false);
  const gen = useRef(0);

  const loadTop = async () => {
    const g = ++gen.current; setBusy(true);
    const [a, b] = await Promise.allSettled([src.summary(12), src.status()]);
    if (g !== gen.current) return;
    if ([a, b].some(r => r.status === 'rejected' && isExpensesOff(r.reason))) { setBusy(false); onOff(); return; }
    setSum(a.status === 'fulfilled' ? { kind: 'ready', data: a.value } : { kind: 'error', error: a.reason });
    setSt(b.status === 'fulfilled' ? { kind: 'ready', data: b.value } : { kind: 'error', error: b.reason });
    if (a.status === 'fulfilled') setMonth(m => m && (a.value.months.some(x => x.month === m) || a.value.upcoming.some(x => x.month === m)) ? m : a.value.currentMonth);
    setBusy(false);
  };
  useEffect(() => { loadTop(); }, []);
  const loadMonth = () => { if (!month) return; let dead = false; setDetail({ kind: 'loading' });
    src.month(month).then(d => !dead && setDetail({ kind: 'ready', data: d }), e => !dead && setDetail({ kind: 'error', error: e })); return () => { dead = true; }; };
  const loadTx = () => { if (!month) return; let dead = false; setTx({ kind: 'loading' });
    src.transactions(month, filter).then(d => !dead && setTx({ kind: 'ready', data: d }), e => !dead && setTx({ kind: 'error', error: e })); return () => { dead = true; }; };
  useEffect(loadMonth, [month]);
  useEffect(loadTx, [month, filter]);
  const loadMore = async () => {
    if (tx.kind !== 'ready' || !tx.data.nextCursor || more) return; setMore(true);
    try { const p = await src.transactions(month, filter, tx.data.nextCursor); setTx({ kind: 'ready', data: { ...p, items: tx.data.items.concat(p.items) } }); }
    catch (e) { setTx({ kind: 'error', error: e }); } finally { setMore(false); }
  };

  const banner = src.isExample && <div class="demo-banner exp-example" role="note"><Icon name="info" size={20} />
    <span><strong>נתוני דוגמה</strong> <span class="c-variant">מספרים עגולים ושמות מומצאים, לעיצוב בלבד. אין כאן נתונים אמיתיים.</span></span></div>;
  const bar = <TopAppBar title="הוצאות" subtitle={sum.kind === 'ready' ? <span class="exp-updated">עודכן {relTime(new Date(Math.min(Date.parse(sum.data.generatedAt) || Date.now(), Date.now())).toISOString())}</span> : sum.kind === 'loading' ? 'טוען…' : undefined}
    actions={<><IconButton icon="refresh" label="רענן" title="רענן" class="exp-refresh" onClick={() => { loadTop(); loadMonth(); loadTx(); }} disabled={busy} />{themeToggle}</>}
    progress={busy && sum.kind === 'ready' ? <LinearProgress indeterminate label="מרענן" /> : undefined} />;

  if (sum.kind === 'loading') return <>{bar}{banner}<div class="empty exp-loading"><LoadingIndicator size={64} contained label="טוען את ההוצאות" /><p class="t-body-l c-variant">קורא ממרכז הבקרה…</p></div></>;
  if (sum.kind === 'error') { const e = errorText(sum.error);
    return <>{bar}{banner}<div class="page st-fill exp-error"><StatusContainer role="error" icon="cloud_off" live="polite" title={e.title}
      action={e.retry ? <Button variant="tonal" icon="refresh" class="exp-retry" onClick={loadTop}>נסה שוב</Button> : undefined}><span class="exp-err">{e.detail}</span></StatusContainer></div></>; }

  const S = sum.data;
  const all = S.months.concat(S.upcoming);
  const cur: MonthEntry | undefined = all.find(m => m.month === month);
  const empty = S.months.every(m => m.noData) && !S.upcoming.length;
  const idx = S.months.findIndex(m => m.month === month);
  const status = st.kind === 'ready' ? st.data : null;
  const showMerchants = status ? status.showMerchants : true;

  return <>
    {bar}{banner}
    <div class="page exp-page">
      {empty ? <div class="empty exp-empty"><ShapeBadge role="neutral" shape="cookie4" icon="receipt" size={88} />
        <h2 class="t-headline-s">עוד אין נתונים בארכיון</h2>
        <p class="t-body-m c-variant">אף חודש עוד לא נמשך מהבנק או מכאל. כשיגיעו מסמכים הם יופיעו כאן.</p></div> : <>

      <div class="exp-month row nowrap" role="group" aria-label="בחירת חודש">
        <IconButton icon="chevron_right" label="חודש קודם" class="exp-prev" disabled={idx === 0} onClick={() => setMonth(idx < 0 ? S.currentMonth : S.months[idx - 1].month)} />
        <h2 class="t-title-l exp-month-name grow" aria-live="polite">{monthName(month)}{month === S.currentMonth && <span class="t-label-m c-variant"> · החודש</span>}{cur?.upcoming && <span class="t-label-m c-variant"> · חיוב עתידי</span>}</h2>
        <IconButton icon="chevron_left" label="חודש הבא" class="exp-next" disabled={idx < 0 || idx >= S.months.length - 1} onClick={() => idx >= 0 && idx < S.months.length - 1 && setMonth(S.months[idx + 1].month)} />
      </div>

      {cur && <section class={`hero exp-hero role-${cur.noData ? 'neutral' : 'info'}`} aria-labelledby="exp-total-t">
        <div class="grow stack" style={{ '--gap': '6px' } as any}>
          <span id="exp-total-t" class="kpi-label">סה״כ הוצאות · {monthName(month)}</span>
          {cur.noData ? <span class="t-headline-m exp-total exp-nodata">אין נתונים לחודש הזה</span> : <span class="exp-total big-num"><N v={ils(cur.total)} /></span>}
          <div class="row exp-cov">
            <span class={`inline-status role-${COV_ROLE[cur.coverage.checking]}`}>עו״ש: {COVERAGE_WORD[cur.coverage.checking]}</span>
            <span class={`inline-status role-${COV_ROLE[cur.coverage.credit]}`}>אשראי: {COVERAGE_WORD[cur.coverage.credit]}</span>
            {detail.kind === 'ready' && detail.data.deltaAvg6Pct != null && !cur.upcoming && month !== S.currentMonth && <span class="inline-status exp-delta"><N v={pct(detail.data.deltaAvg6Pct)} />{' '}מהממוצע</span>}
          </div>
          {!cur.noData && <p class="t-body-s exp-formula">עו״ש <N v={ils(cur.checking)} /> + אשראי <N v={ils(cur.credit)} /> + {CNI_LABEL} <N v={ils(cur.cardNotItemized)} /></p>}
        </div>
      </section>}

      {cur && !cur.noData && <div class="exp-figs" role="list" aria-label="נתונים נפרדים">
        <Fig cls="exp-fig-cni" icon="credit_card" label={CNI_LABEL} value={ils(cur.cardNotItemized)} note="כלול בסה״כ: חיובי כרטיס בלי פירוט" />
        <Fig cls="exp-fig-income" icon="savings" label="הכנסות" value={ils(cur.income)} note="לא מקוזז מההוצאות" />
        <Fig cls="exp-fig-pending" icon="schedule" label="ממתינות" value={ils(cur.pending.ils)} note={<><N v={cur.pending.count} /> תנועות · לא בסה״כ</>} />
      </div>}

      <div class="exp-actions row">
        <Button variant="tonal" icon="babot" class="exp-ask" onClick={() => askBabot(month, filter)}>שאל את בבא בוט</Button>
        <span class="exp-fetch-wrap">
          <Button variant="outlined" icon="sync" class="exp-fetch" disabled={live} aria-describedby="exp-fetch-note" onClick={() => !live && setMockFetch(v => !v)}>משוך מסמכים חדשים</Button>
          <span class="example-tag exp-pending-tag"><Icon name="hourglass" />{live ? 'בקרוב' : 'דוגמה · ממתין לאישור'}</span>
        </span>
        {live && <span class="exp-fetch-wrap exp-otp-wrap">
          <Button variant="outlined" icon="dialpad" class="exp-otp-btn" disabled aria-describedby="exp-fetch-note">הזן קוד אימות</Button>
          <span class="example-tag exp-pending-tag"><Icon name="hourglass" />בקרוב</span>
        </span>}
        <p id="exp-fetch-note" class="t-body-s c-variant exp-fetch-note">{live ? 'משיכת מסמכים והזנת קוד מהאתר: בקרוב. בינתיים: דרך בבא בוט בטלגרם.' : 'משיכה מהאתר עוד לא אושרה · בדוגמה בלבד, לא מחובר לשום שרת.'}</p>
      </div>
      {!live && mockFetch && <MockFetchPanel />}

      <div class="cols-2 exp-cols">
        <div class="stack" style={{ '--gap': '24px' } as any}>
          <section class="section exp-chart-total" aria-labelledby="exp-c1"><div class="section-head"><h2 id="exp-c1">הוצאות לפי חודש</h2>
            {S.avg6 != null && <span class="t-label-l c-variant">ממוצע {S.avgMonths} ח׳: <N v={ils(S.avg6)} /></span>}</div>
            <MonthBars months={S.months} current={S.currentMonth} selected={month} avg={S.avg6} onPick={setMonth} />
          </section>
          <section class="section exp-chart-src" aria-labelledby="exp-c2"><div class="section-head"><h2 id="exp-c2">עו״ש מול אשראי</h2>{S.calMonth === 'charge' && <span class="t-label-s c-variant exp-calmonth">כאל לפי חודש חיוב</span>}
            <span class="exp-legend t-label-m"><span class="exp-dot chk" />עו״ש<span class="exp-dot cre" />אשראי{S.months.some(m => m.cardNotItemized > 0) && <><span class="exp-dot cni" />{CNI_LABEL}</>}</span></div>
            <SourceBars months={S.months} selected={month} onPick={setMonth} />
            <p class="t-body-s c-variant">עו״ש = חיובים בחשבון, אשראי = עסקאות כאל מפורטות, {CNI_LABEL} = חיוב כרטיס בעו״ש בלי פירוט (רק כשיש). יחד = הסה״כ. חיובי כאל ששולמו מהעו״ש לא נספרים פעמיים.</p>
          </section>
          <section class="section exp-tx" aria-labelledby="exp-tx-t"><div class="section-head"><h2 id="exp-tx-t">תנועות · {monthName(month)}</h2>
            {tx.kind === 'ready' && <span class="t-label-l c-variant exp-count"><N v={tx.data.items.length} /> מתוך <N v={tx.data.total} /></span>}</div>
            <Segmented label="סינון לפי מקור" value={filter} onChange={setFilter} options={[{ value: 'all', label: 'הכל' }, { value: 'checking', label: 'עו״ש' }, { value: 'credit', label: 'אשראי' }]} />
            {(!showMerchants || (tx.kind === 'ready' && tx.data.merchantsHidden)) && <p class="t-body-s c-variant exp-hidden-note"><Icon name="visibility_off" size={16} /> שמות בתי העסק מוסתרים במרכז הבקרה. מוצגת הקטגוריה.</p>}
            <TxList tx={tx} onRetry={loadTx} onMore={loadMore} more={more} />
          </section>
        </div>
        <div class="stack" style={{ '--gap': '24px' } as any}>
          {S.upcoming.length > 0 && <section class="section exp-upcoming" aria-labelledby="exp-up-t"><div class="section-head"><h2 id="exp-up-t">חיובים עתידיים</h2></div>
            <List segmented label="חיובים עתידיים">{S.upcoming.map(u => <ListItem key={u.month} onClick={() => setMonth(u.month)} current={u.month === month}
              leading={<Icon name="calendar_month" />} headline={<>{monthName(u.month)}</>} supporting={<>אשראי · {COVERAGE_WORD[u.coverage.credit]} · <N v={u.transactions} /> עסקאות</>}
              trailing={<span class="exp-amt"><N v={ils(u.total)} /></span>} />)}</List>
            <p class="t-body-s c-variant">דוחות כאל שעוד לא חויבו. לא נכללים בגרף ובממוצע.</p>
          </section>}
          <ArchiveStatus st={st} retry={loadTop} unmatched={S.unmatchedGroups} creditCov={cur?.coverage.credit} />
          {detail.kind === 'ready' && detail.data.byAccount.length > 0 && <section class="section exp-accounts" aria-labelledby="exp-acc-t"><div class="section-head"><h2 id="exp-acc-t">לפי חשבון · {monthName(month)}</h2></div>
            <List segmented label="לפי חשבון">{detail.data.byAccount.map(a => <ListItem key={a.id} headline={<bdi>{a.label}</bdi>} trailing={<span class="exp-amt"><N v={ils(a.total)} /></span>} />)}</List></section>}
        </div>
      </div>
      </>}
    </div>
  </>;
}

function Fig({ icon, label, value, note, cls }: { icon: string; label: string; value: string; note: any; cls: string }) {
  return <div class={`exp-fig ${cls}`} role="listitem"><span class="row nowrap kpi-label"><Icon name={icon} size={18} />{label}</span>
    <span class="exp-fig-v"><N v={value} /></span><span class="t-body-s c-variant">{note}</span></div>;
}

/** Monthly totals, oldest at the start edge (RTL: right). A month with no data gets an empty dashed slot, never a ₪0 bar. */
function MonthBars({ months, current, selected, avg, onPick }: { months: MonthEntry[]; current: string; selected: string; avg: number | null; onPick: (m: string) => void }) {
  const max = Math.max(1, ...months.map(m => m.total), avg ?? 0) * 1.1;
  return <figure class="exp-bars" aria-label="הוצאות לפי חודש, 12 חודשים">
    {months.map(m => <button type="button" key={m.month} class={`exp-bar state${m.month === selected ? ' sel' : ''}${m.month === current ? ' cur' : ''}${m.noData ? ' nodata' : ''}`}
      aria-pressed={m.month === selected} aria-label={`${monthName(m.month)}: ${m.noData ? 'אין נתונים' : ils(m.total)}${m.month === current ? ' (עד היום)' : ''}`} onClick={() => onPick(m.month)}>
      <span class="exp-bar-v" aria-hidden="true">{m.noData ? '—' : ilsShort(m.total)}</span>
      <span class="exp-bar-col" aria-hidden="true"><span style={{ blockSize: m.noData ? '100%' : `${(m.total / max) * 100}%` }} /></span>
      <span class="exp-bar-l" aria-hidden="true">{monthShort(m.month)}</span>
    </button>)}
  </figure>;
}
/** Checking vs credit, plus a 3rd segment for card_not_itemized ONLY when it is > 0 (§7.3): the segments add up to total_ils.
 *  (by_account folds card_not_itemized into checking; this chart keeps it separate.) */
function SourceBars({ months, selected, onPick }: { months: MonthEntry[]; selected: string; onPick: (m: string) => void }) {
  const max = Math.max(1, ...months.map(m => m.total)) * 1.05;
  return <figure class="exp-bars exp-src" aria-label="עו״ש מול אשראי לפי חודש">
    {months.map(m => { const seg = sourceSegments(m);
      return <button type="button" key={m.month} class={`exp-bar state${m.month === selected ? ' sel' : ''}${m.noData ? ' nodata' : ''}`} aria-pressed={m.month === selected}
        aria-label={`${monthName(m.month)}: ${m.noData ? 'אין נתונים' : seg.map(x => `${x.label} ${ils(x.v)}`).join(', ')}`} onClick={() => onPick(m.month)}>
        <span class="exp-bar-col stack-col" aria-hidden="true">{m.noData ? <span class="nd" style={{ blockSize: '100%' }} /> :
          seg.slice().reverse().map(x => <span key={x.k} class={x.k} data-v={x.v} style={{ blockSize: `${(x.v / max) * 100}%` }} />)}</span>
        <span class="exp-bar-l" aria-hidden="true">{monthShort(m.month)}</span>
      </button>; })}
  </figure>;
}

function TxList({ tx, onRetry, onMore, more }: { tx: Load<TxPage>; onRetry: () => void; onMore: () => void; more: boolean }) {
  if (tx.kind === 'loading') return <div class="exp-tx-loading"><LinearProgress indeterminate label="טוען תנועות" /><p class="t-body-m c-variant">טוען תנועות…</p></div>;
  if (tx.kind === 'error') { const e = errorText(tx.error); return <StatusContainer role="error" icon="cloud_off" title={`לא הצלחתי לטעון תנועות: ${e.title}`}
    action={<Button variant="text" icon="refresh" class="exp-tx-retry" onClick={onRetry}>נסה שוב</Button>}>{e.detail}</StatusContainer>; }
  const d = tx.data;
  if (!d.items.length) return <p class="t-body-m c-variant exp-tx-empty">אין תנועות לחודש הזה.</p>;
  const days: [string, Tx[]][] = [];
  for (const t of d.items) { const l = days[days.length - 1]; if (l && l[0] === t.date) l[1].push(t); else days.push([t.date, [t]]); }
  return <>{days.map(([day, items]) => <div class="exp-day" key={day}><h3 class="t-label-l c-variant exp-day-h">{dayLabel(day)}</h3>
    <List segmented label={dayLabel(day)}>{items.map(t => <TxRow key={t.id} t={t} />)}</List></div>)}
    {d.nextCursor && <Button variant="text" icon="expand_more" class="exp-more" onClick={onMore} disabled={more}>{more ? 'טוען…' : 'טען עוד'}</Button>}</>;
}
function TxRow({ t }: { t: Tx }) {
  const kind = KIND_WORD[t.kind];
  const sup = [t.accountLabel, t.cardLabel, t.installment && `תשלום ${t.installment.n}/${t.installment.of}`, !t.merchant && t.category && t.category !== txName(t) ? t.category : null, t.merchant && t.category].filter(Boolean).join(' · ');
  const amount = t.currency ? `${t.amount.toFixed(2)} ${t.currency}` : ils(t.amount, true);
  return <ListItem leading={<Icon name={t.source === 'credit' ? 'credit_card' : 'account_balance'} class="c-variant" />}
    headline={<bdi class="exp-tx-name">{txName(t)}</bdi>}
    supporting={<>{kind && <span class={`inline-status role-${t.pending ? 'warning' : t.direction === 'in' ? 'success' : 'neutral'} exp-kind`}>{kind}</span>}<bdi>{sup}</bdi></>}
    trailing={<span class={`exp-amt ${t.direction}${t.excluded ? ' excl' : ''}`}><N v={(t.direction === 'in' ? '+' : '−') + amount} />{t.excluded && <span class="t-label-s c-variant exp-excl">לא בסה״כ</span>}</span>} />;
}

function ArchiveStatus({ st, retry, unmatched, creditCov }: { st: Load<Status>; retry: () => void; unmatched: number; creditCov?: Coverage }) {
  return <section class="section exp-status" aria-labelledby="exp-st-t"><div class="section-head"><h2 id="exp-st-t">מצב הארכיון</h2>
    {creditCov && <span class={`inline-status role-${COV_ROLE[creditCov]} exp-cov-credit`}>כרטיסים: {COVERAGE_WORD[creditCov]}</span>}</div>
    {st.kind === 'loading' && <LinearProgress indeterminate label="טוען מצב ארכיון" />}
    {st.kind === 'error' && <StatusContainer role="warning" icon="sync_problem" title="לא הצלחתי לקרוא את מצב הארכיון" action={<Button variant="text" icon="refresh" onClick={retry}>נסה שוב</Button>}>{errorText(st.error).title}</StatusContainer>}
    {st.kind === 'ready' && <List segmented label="מצב הארכיון לפי חשבון">{st.data.accounts.map((a, i) => <AccRow key={a.id ?? i} a={a} />)}</List>}
    {unmatched > 0 && <StatusContainer role="warning" icon="warning" title="דוחות כאל בלי חיוב תואם בעו״ש"><N v={unmatched} /> דוחות. ייתכן שחסר חודש בארכיון העו״ש.</StatusContainer>}
  </section>;
}
function AccRow({ a }: { a: AccountStatus }) {
  const [role, word] = FETCH[String(a.lastFetchStatus)];
  return <ListItem leading={<Icon name={a.source === 'credit' ? 'credit_card' : 'account_balance'} />}
    headline={<bdi>{a.label}</bdi>}
    supporting={<span class="exp-acc-sup"><span class="exp-acc-last">{a.lastFetchAt ? <>נמשך {relTime(a.lastFetchAt)} · <N v={dt.format(new Date(a.lastFetchAt))} /></> : 'עוד לא נמשך'}</span>
      <span>{a.documents > 0 ? <><N v={a.documents} /> תנועות</> : 'אין נתונים עדיין'}{a.months && <> · <N v={`${a.months[0].slice(5)}.${a.months[0].slice(2, 4)}–${a.months[1].slice(5)}.${a.months[1].slice(2, 4)}`} /></>}</span>
      {a.missingMonths.length > 0 && <span class="exp-missing">חסר: {a.missingMonths.map(monthName).join(', ')}</span>}</span>}
    trailing={<span class={`inline-status role-${role} exp-fetch-st`} data-st={String(a.lastFetchStatus)}>{word}</span>} />;
}

/** Design build only. A clearly marked example of the pending fetch flow (contract §5 + §7.4, not built in CC, not approved by Ben). No network:
 *  per account per fetch its own approval_id + run_id, at most one otp_request_id + nonce; ids opaque (compared, never parsed);
 *  the fake answer goes through the same otpResult() mapping (Retry-After header included) the real one would. */
function MockFetchPanel() {
  const sc = new URLSearchParams(location.search).get('otp') || 'ok';
  const [runs] = useState<FetchRun[]>(() => exampleFetch(Date.now(), sc === 'expired' ? 3000 : 105000));
  const bank = runs.find(r => r.otp) ?? null; const active = bank?.otp ?? null;
  const submit = (code: string) => new Promise<ReturnType<typeof otpResult>>(r => setTimeout(() => {
    const req = { otp_request_id: active!.otp_request_id, nonce: active!.nonce, code };   // the body CC would get: exactly these 3 keys
    const a = exampleOtpAnswer(sc, req, active); req.code = '';
    r(otpResult(a.status, a.body, a.headers['Retry-After'] ?? null)); }, 400));
  const WORD: Record<string, [Role, string, string]> = { awaiting_otp: ['info', 'ממתין לקוד', 'ממתין לקוד אימות (SMS)'], queued: ['neutral', 'בתור', 'ממתין בתור, בלי SMS'] };
  return <section class="section exp-mockfetch" aria-labelledby="exp-mf-t"><div class="section-head"><h2 id="exp-mf-t">משיכת מסמכים</h2>
    <span class="example-tag exp-pending-tag"><Icon name="info" />דוגמה · ממתין לאישור</span></div>
    <List segmented label="משיכה לפי חשבון">
      {runs.map(r => { const w = WORD[r.state] ?? ['neutral', r.state, r.state];
        return <ListItem key={r.run_id} leading={<Icon name={r.account_id.startsWith('cal') ? 'credit_card' : 'account_balance'} />} headline={<bdi>{r.account_label}</bdi>}
          supporting={w[2]} trailing={<span class={`inline-status role-${w[0]} exp-run-st`} data-run={r.run_id}>{w[1]}</span>} />; })}
      <ListItem leading={<Icon name="credit_card" />} headline="כאל" supporting="כבר בארכיון, בלי התחברות" trailing={<span class="inline-status role-success">מעודכן</span>} />
    </List>
    {bank && active && <OtpCard key={active.otp_request_id} accountLabel={bank.account_label} expiresAt={Date.parse(active.expires_at)} submit={submit} example />}
  </section>;
}
