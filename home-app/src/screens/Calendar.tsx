import { useCallback, useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { Button, Chip, Icon, IconButton, LinearProgress, Snackbar, StatusContainer, TopAppBar } from '../ds';
import { HttpCalendar, type CalEvent, type CalSnapshot, type CalSource, type CalendarSource } from '../api/calendar';
import { CAL_POLL_MS, CAL_STALE_MS, MockCalendar, buildDays, calHue, calHues, clockIL, dayKey, dayLabel, dayTitle, type DayItem } from '../data/calendar';
import { relTime } from '../format';
import { HttpCalendarWriter, type WriteResult } from '../api/calendarWrite';
import { DeleteConfirm, EventDetail, EventForm, PendingWrite, type Outcome, type Pending } from './CalendarWrite';
import { isLive } from '../mode';

/** יומן (route 'calendar', icon 'calendar_month'), phase 1: agenda for היום + the next 7 days from the kit's
 *  GET /api/v1/calendar (Google Calendar through Command Center, fixed arguments). calwrite: "אירוע חדש" + delete, ONLY when the GET
 *  says `writes: true` (kit contract v1; screens/CalendarWrite.tsx); otherwise read-only exactly as before. No edit. */
const ERR: Record<string, string> = { timeout: 'לא ענה בזמן', unreachable: 'מרכז הבקרה לא נגיש', not_authorized: 'ההרשאה ליומן פגה',
  not_configured: 'Google לא מוגדר במרכז הבקרה', tool_error: 'מרכז הבקרה החזיר שגיאה', upstream_error: 'שגיאת שרת', bad_response: 'תשובה לא תקינה', not_allowed: 'חסום' };
const why = (s?: CalSource) => s && !s.ok ? (ERR[s.error ?? ''] ?? 'לא זמין') : '';
const HIDE_KEY = 'hk.cal.hidden';
/** Google grant expired / revoked / never connected (CC: "not connected", "authorization expired", invalid_grant "expired or revoked"). */
const AUTH_HELP = 'צריך לחבר מחדש את Google במרכז הבקרה (פעולה חד-פעמית).';
/** CC reads the calendars one after another: ONE failing calendar fails the whole events call, so no event at all arrives. */
const ONE_CAL = 'כשיומן אחד לא נטען, מרכז הבקרה לא מחזיר אף אירוע.';

type Load = { kind: 'loading' } | { kind: 'ready'; data: CalSnapshot; refreshing: boolean; lastGood?: CalSnapshot }
  | { kind: 'error'; error: string; offline: boolean; lastGood?: CalSnapshot };

/** Last snapshot + last one that had events, kept for the page's lifetime (in memory only): coming back to יומן shows them at once
 *  while it refreshes, and a failed refresh still shows the agenda (marked as old). */
const MEMO = new WeakMap<object, { last?: CalSnapshot; good?: CalSnapshot }>();
const LIVE_KEY = {};
/** Polls every 60 s ONLY while the tab is visible and this screen is mounted; refetch when the page becomes visible / comes online. */
function useCalendar(source: CalendarSource, memoKey: object) {
  const memo = MEMO.get(memoKey) ?? {}; MEMO.set(memoKey, memo);
  const [state, setState] = useState<Load>(memo.last ? { kind: 'ready', data: memo.last, refreshing: true, lastGood: memo.good } : { kind: 'loading' });
  const good = useRef<CalSnapshot | undefined>(memo.good), last = useRef<CalSnapshot | undefined>(memo.last), ctrl = useRef<AbortController | null>(null);
  const load = useCallback(async (fresh = false) => {
    ctrl.current?.abort(); const c = new AbortController(); ctrl.current = c;
    if (last.current) setState({ kind: 'ready', data: last.current, refreshing: true, lastGood: good.current });
    try {
      const data = await source.fetchSnapshot(c.signal, fresh);
      last.current = memo.last = data; if (data.events) good.current = memo.good = data;
      setState({ kind: 'ready', data, refreshing: false, lastGood: good.current });
    } catch (e) {
      if ((e as Error).name === 'AbortError') return;
      setState({ kind: 'error', error: String((e as Error).message ?? e), offline: !navigator.onLine || e instanceof TypeError, lastGood: good.current });
    }
  }, [source]);   // eslint-disable-line
  useEffect(() => {
    load();
    let timer: number | undefined;
    const arm = () => { clearInterval(timer); timer = undefined; if (document.visibilityState === 'visible') timer = window.setInterval(() => load(), CAL_POLL_MS); };
    const onVis = () => { if (document.visibilityState === 'visible') load(); arm(); };
    const onOnline = () => load();
    arm(); document.addEventListener('visibilitychange', onVis); window.addEventListener('online', onOnline);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', onVis); window.removeEventListener('online', onOnline); ctrl.current?.abort(); };
  }, [load]);
  return { state, refresh: () => load(true) };
}

function useHidden() {
  const [hidden, set] = useState<Set<string>>(() => { try { return new Set(JSON.parse(localStorage.getItem(HIDE_KEY) ?? '[]')); } catch { return new Set(); } });
  const save = (s: Set<string>) => { set(s); try { localStorage.setItem(HIDE_KEY, JSON.stringify([...s])); } catch { /* */ } };
  return { hidden, toggle: (n: string) => { const s = new Set(hidden); s.has(n) ? s.delete(n) : s.add(n); save(s); }, clear: () => save(new Set()) };
}

const Dot = ({ hue }: { hue: number }) => <span class="cal-dot" aria-hidden="true" style={{ '--h': hue } as any} />;

function EventRow({ it, hue, onOpen }: { it: DayItem; hue: number; onOpen?: (ev: CalEvent) => void }) {
  const { ev } = it;
  return <li class={`cal-ev${it.now ? ' now' : ''}${it.ended ? ' ended' : ''}${it.allDayRow ? ' allday' : ''}${onOpen ? ' cw-tap' : ''}`} style={{ '--h': hue } as any} data-hue={hue}>
    <div class="cal-when">
      <span class="cal-time"><bdi class="num">{it.when}</bdi></span>
      {it.days > 1 && <span class="cal-span">יום <bdi class="num">{it.dayNo}</bdi> מתוך <bdi class="num">{it.days}</bdi></span>}
    </div>
    <div class="cal-body">
      <span class="cal-title"><bdi>{ev.title}</bdi>{it.now && <span class="inline-status role-info cal-now">עכשיו</span>}{it.ended && <span class="inline-status role-neutral">הסתיים</span>}</span>
      <span class="cal-meta">
        {ev.location && <span class="cal-loc"><Icon name="location_on" size={16} /><bdi>{ev.location}</bdi></span>}
        <span class="cal-cal"><Dot hue={hue} /><bdi>{ev.calendar}</bdi></span>
        {onOpen && ev.recurring && <span class="cal-rec"><Icon name="sync" size={16} /><span class="sr-only">אירוע חוזר</span></span>}
      </span>
    </div>
    {onOpen && <button type="button" class="cw-hit" aria-label={`פרטים ומחיקה: ${ev.title}`} onClick={() => onOpen(ev)} />}
  </li>;
}

export function CalendarScreen({ scenario, themeToggle }: { scenario?: string; themeToggle?: any }) {
  const live = isLive();
  const source = useMemo<CalendarSource>(() => live ? new HttpCalendar() : new MockCalendar(scenario === 'empty' || scenario === 'error' ? scenario : 'ok'), [scenario, live]);
  const { state, refresh } = useCalendar(source, live ? LIVE_KEY : source);
  const { hidden, toggle, clear } = useHidden();
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 30_000); return () => clearInterval(t); }, []);

  const cur = state.kind === 'ready' ? state.data : undefined;
  const evFailed = !!cur && cur.events === null;
  // what is on screen: the current snapshot if it has events, else the last one that had (marked as old)
  const data = cur && cur.events ? cur : state.kind !== 'loading' ? state.lastGood : undefined;
  const showingOld = !!data && data !== cur;
  const stale = !!data && !showingOld && now - new Date(data.generatedAt).getTime() > CAL_STALE_MS;
  const evSrc = cur?.sources.find(s => s.id === 'calendar_events'), listSrc = cur?.sources.find(s => s.id === 'google_calendars');
  const authGone = evFailed && evSrc?.error === 'not_authorized';
  const cals = useMemo(() => data ? [...new Set([...(data.calendars ?? []), ...(data.events ?? []).map(e => e.calendar)])] : [], [data]);
  const hues = useMemo(() => calHues(cals), [cals]);
  const hueOf = (c: string) => hues.get(c) ?? calHue(c);
  const days = useMemo(() => data?.events ? buildDays(data.events, now, hidden) : [], [data, now, hidden]);
  const today = dayKey(now);
  const total = days.reduce((n, d) => n + d.items.length, 0);
  const shownHidden = cals.filter(c => hidden.has(c));
  const todayItems = days[0]?.items ?? [];
  // calwrite: only against the live kit AND only when the GET says writes:true. Writer = api/calendarWrite.ts.
  const writer = useMemo(() => new HttpCalendarWriter(), []);
  const canWrite = live && !!data?.canWrite && !showingOld;
  const writable = (data?.calendarList ?? []).filter(c => c.writable);
  const [form, setForm] = useState(false);
  const [detail, setDetail] = useState<CalEvent | null>(null);
  const [confirm, setConfirm] = useState<CalEvent | null>(null);
  const [pend, setPend] = useState<Pending[]>([]);
  const [snack, setSnack] = useState<string | null>(null);
  useEffect(() => { if (!snack) return; const t = setTimeout(() => setSnack(null), 6000); return () => clearTimeout(t); }, [snack]);
  const onWrite = (op: 'create' | 'delete') => (r: WriteResult, title: string) => {
    setForm(false); setConfirm(null); setDetail(null);
    if (r.kind === 'pending') {
      setPend(p => p.some(x => x.approvalId === r.approvalId) ? p : [{ approvalId: r.approvalId, approval: r.approval, op, title, expiresAt: r.expiresAt }, ...p]);
      setSnack(r.again ? 'כבר יש בקשה זהה שמחכה לאישור · בראש היומן' : 'מחכה לאישור שלך · הכרטיס בראש היומן');
      setTimeout(() => document.querySelector('.cw-pending')?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 50); return;
    }
    if (r.kind === 'stale') { setSnack('האירוע עודכן, נסה שוב'); refresh(); return; }
  };
  const onPendDone = (p: Pending) => (o: Outcome) => {
    setPend(x => x.filter(y => y.approvalId !== p.approvalId));
    const what = p.op === 'create' ? `״${p.title}״ נוסף ליומן` : `״${p.title}״ נמחק מהיומן`;
    setSnack(o === 'done' ? what : o === 'denied' ? 'נדחה · לא בוצע שינוי ביומן' : o === 'expired' ? 'פג תוקף האישור · לא בוצע שינוי ביומן'
      : o === 'failed' ? 'אושר, אבל מרכז הבקרה לא הצליח לבצע. היומן לא השתנה' : 'הבקשה נסגרה · לא בוצע שינוי ביומן');
    if (o === 'done') { refresh(); setTimeout(refresh, 3000); }
  };
  const summary = data ? (total === 0 ? 'אין אירועים בשבוע הקרוב' : `היום ${todayItems.length ? `${todayItems.length} אירועים` : 'אין אירועים'}; בשבוע הקרוב ${total}`) : '';

  return <>
    <TopAppBar title="יומן"
      subtitle={data ? <span class="cal-updated">עודכן {relTime(data.generatedAt, now)} · <bdi class="num">{clockIL(new Date(data.generatedAt))}</bdi></span> : state.kind === 'loading' ? 'טוען…' : 'אין נתונים'}
      actions={<><IconButton icon="refresh" label="רענן עכשיו" title="רענן עכשיו" class="cal-refresh" onClick={refresh} disabled={state.kind === 'ready' && state.refreshing} />{themeToggle}</>}
      progress={state.kind === 'ready' && state.refreshing ? <LinearProgress indeterminate label="מרענן" /> : undefined} />
    <div class="sr-only" aria-live="polite">{summary}</div>

    {state.kind === 'loading' && <div class="page cal-page" aria-busy="true" aria-label="טוען את היומן">
      {[3, 2, 2].map((n, i) => <section class="cal-skel" key={i}><div class="sk sk-h" />{Array.from({ length: n }, (_, j) => <div class="sk sk-row" key={j} />)}</section>)}
      <span class="sr-only">טוען את היומן…</span></div>}

    {!data && state.kind === 'error' && <div class="page st-fill"><StatusContainer role="error" icon={state.offline ? 'wifi_off' : 'cloud_off'} live="polite"
      title={state.offline ? 'אין חיבור לשרת הבית' : 'לא הצלחתי לקבל את היומן'} action={<Button variant="tonal" icon="refresh" onClick={refresh} class="cal-retry">נסה שוב</Button>}>
      <span class="cal-err">{state.offline ? 'בדוק את החיבור לשרת הבית ונסה שוב.' : <bdi>{state.error}</bdi>}</span></StatusContainer></div>}

    {!data && evFailed && <div class="page st-fill"><StatusContainer role="error" icon={evSrc?.error === 'not_authorized' ? 'lock' : 'event_busy'} live="polite"
      title={authGone ? 'ההרשאה ליומן פגה' : 'לא הצלחתי לקרוא את האירועים'} action={<Button variant="tonal" icon="refresh" onClick={refresh} class="cal-retry">נסה שוב</Button>}>
      <span class="cal-err">{authGone ? AUTH_HELP : `${why(evSrc)}. ${ONE_CAL}`} שאר האתר עובד כרגיל.</span></StatusContainer></div>}

    {data && <div class={`page cal-page${canWrite ? ' cw-on' : ''}`}>
      {pend.map(p => <PendingWrite key={p.approvalId} p={p} writer={writer} onDone={onPendDone(p)} />)}
      {showingOld && <StatusContainer role="warning" icon={authGone ? 'lock' : 'history'} live="polite" title={authGone ? 'ההרשאה ליומן פגה' : 'לא הצלחתי לרענן'}
        action={<Button variant="text" icon="refresh" onClick={refresh} class="cal-retry">נסה שוב</Button>}>
        <span class="cal-old">מוצג היומן מ-<bdi class="num">{clockIL(new Date(data.generatedAt))}</bdi>. {state.kind === 'error' ? <bdi>{state.error}</bdi> : authGone ? AUTH_HELP : `אירועים: ${why(evSrc)}. ${ONE_CAL}`}</span></StatusContainer>}
      {stale && <StatusContainer role="warning" icon="schedule" title="הנתונים ישנים">העדכון האחרון לפני יותר משלוש דקות.</StatusContainer>}
      {!showingOld && cur?.partial && listSrc && !listSrc.ok && <StatusContainer role="info" icon="info" title="נתונים חלקיים">
        <span class="cal-partial">רשימת היומנים: {why(listSrc)}. האירועים מוצגים; המקרא נבנה מהאירועים עצמם.</span></StatusContainer>}
      {data.truncated && <StatusContainer role="warning" icon="warning" title="לא הכול מוצג">
        <span class="cal-trunc">מוצגים <bdi class="num">{data.maxResults}</bdi> האירועים הראשונים בלבד; ייתכן שחסרים אירועים בסוף השבוע.</span></StatusContainer>}

      {cals.length > 0 && <section class="cal-legend" aria-labelledby="cal-legend-t">
        <h2 id="cal-legend-t" class="sr-only">יומנים (לחיצה מסתירה או מציגה)</h2>
        <div class="row cal-chips" role="group" aria-label="סינון לפי יומן">
          {cals.map(c => <span class="cal-chip" style={{ '--h': hueOf(c) } as any} data-hue={hueOf(c)} key={c}>
            <Chip kind="filter" selected={!hidden.has(c)} onClick={() => toggle(c)} label={`${c}: ${hidden.has(c) ? 'מוסתר' : 'מוצג'}`}><Dot hue={hueOf(c)} />{c}</Chip></span>)}
          {shownHidden.length > 0 && <Button variant="text" icon="visibility" class="cal-showall" onClick={clear}>הצג הכול</Button>}
        </div>
      </section>}

      {total === 0 ? <div class="empty cal-empty"><span class="cal-empty-badge" aria-hidden="true"><Icon name="event_available" size={40} /></span>
        <h2 class="t-headline-s">{shownHidden.length ? 'אין אירועים ביומנים שנבחרו' : 'אין אירועים בשבוע הקרוב'}</h2>
        <p class="t-body-m c-variant">{shownHidden.length ? `${shownHidden.length} יומנים מוסתרים.` : 'שמונת הימים הקרובים פנויים ביומני Google.'}</p></div>
      : days.map(({ key, items }, i) => {
        const lbl = dayLabel(key, today), id = `cal-d-${key}`;
        return <section class={`cal-day${i === 0 ? ' cal-today' : ''}${items.length ? '' : ' cal-free'}`} aria-labelledby={id} key={key} data-day={key}>
          <div class="cal-day-head"><h2 id={id}>{lbl && <span class="cal-rel">{lbl}</span>}<span class="cal-date">{dayTitle(key)}</span></h2>
            <span class="t-label-l c-variant cal-count">{items.length ? <><bdi class="num">{items.length}</bdi> אירועים</> : ''}</span></div>
          {items.length ? <ul class="cal-list" role="list" aria-label={`${lbl || dayTitle(key)}: ${items.length} אירועים`}>{items.map(it => <EventRow it={it} hue={hueOf(it.ev.calendar)} key={it.ev.title + it.ev.start + it.ev.calendar} onOpen={canWrite && it.ev.id ? setDetail : undefined} />)}</ul>
            : <p class="cal-none t-body-m c-variant">{i === 0 ? 'אין עוד אירועים היום' : 'אין אירועים'}</p>}
        </section>;
      })}

      <p class="t-body-s c-variant cal-foot">
        {canWrite ? 'מיומני Google דרך מרכז הבקרה · הוספה ומחיקה ב״היומן שלי״' : 'קריאה בלבד מיומני Google דרך מרכז הבקרה'} · מתעדכן כל דקה כשהמסך פתוח · אירועים שכבר הסתיימו היום לא מוצגים · עד <bdi class="num">{data.maxResults}</bdi> אירועים.
        {data.isExample ? ' נתוני דוגמה.' : ''}</p>
    </div>}
    {canWrite && writable.length > 0 && <button type="button" class="fab state cw-fab" onClick={() => setForm(true)}><Icon name="add" /><span>אירוע חדש</span></button>}
    {form && <EventForm calendars={data?.calendarList ?? []} writer={writer} onClose={() => setForm(false)} onResult={onWrite('create')} />}
    {detail && !confirm && <EventDetail ev={detail} onClose={() => setDetail(null)} onDelete={() => setConfirm(detail)} />}
    {confirm && <DeleteConfirm ev={confirm} writer={writer} onClose={() => { setConfirm(null); setDetail(null); }} onResult={onWrite('delete')} />}
    {snack && <Snackbar text={snack} />}
  </>;
}
