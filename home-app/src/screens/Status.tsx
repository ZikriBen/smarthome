import { useMemo, useState } from 'preact/hooks';
import { Button, Chip, Icon, IconButton, LinearProgress, List, ListItem, LoadingIndicator, ShapeBadge, StatusContainer, TopAppBar, type Role } from '../ds';
import { HttpLiveStatus, MockLiveStatus, type LiveHealth, type LiveSource, type LiveStatus } from '../data/live';
import { useLiveStatus, LIVE_STALE_MS } from '../hooks-live';
import { clock, relTime, uptime } from '../format';
import { isLive } from '../mode';

/** מצב tab, phase 1 (Ben 17:57): real, read-only server status from the kit's GET /api/v1/status.
 *  Sources: 4 read-only Command Center MCP tools + CC /health. Phase 1 has no CPU %, total RAM or root disk (CC doesn't report them). */
export const HROLE: Record<LiveHealth, Role> = { ok: 'success', degraded: 'warning', down: 'error', maintenance: 'neutral', unknown: 'neutral', stopped: 'neutral' };
const HICON: Record<LiveHealth, string> = { ok: 'check_circle', degraded: 'warning', down: 'error', maintenance: 'build', unknown: 'help', stopped: 'pause' };
const HWORD: Record<LiveHealth, string> = { ok: 'תקין', degraded: 'דורש בדיקה', down: 'תקלה', maintenance: 'בתחזוקה', unknown: 'לא ידוע', stopped: 'עצור' };
const STATE: Record<string, string> = { running: 'רץ', restarting: 'מופעל מחדש', exited: 'יצא', paused: 'מושהה', created: 'נוצר', dead: 'מת', removing: 'נמחק', unknown: 'לא ידוע' };
const ERR: Record<string, string> = { timeout: 'לא ענה בזמן', unreachable: 'לא נגיש', not_configured: 'לא מוגדר', tool_error: 'החזיר שגיאה', upstream_error: 'שגיאת שרת', bad_response: 'תשובה לא תקינה', not_allowed: 'חסום' };
const DLS: Record<string, string> = { pending: 'ממתין לאישור', approved: 'אושר', executed: 'נשלח להורדה', delivered: 'הועבר', denied: 'נדחה', expired: 'פג תוקף', failed: 'נכשל', queued: 'בתור', cancelled: 'בוטל', done: 'הסתיים', other: 'אחר' };
const ASK = 'מה מצב השרת בבית? יש משהו שדורש טיפול?';
const num = (v: number | string) => <bdi dir="ltr" class="num">{v}</bdi>;
const srcErr = (s?: LiveSource) => s && !s.ok ? `${s.label}: ${ERR[s.error ?? ''] ?? 'לא זמין'}` : '';

/** Opens chat with the question in the composer (nothing is sent until Ben presses send). */
export function askBabot() { try { sessionStorage.setItem('hk.chat.prefill', ASK); } catch { /* */ } location.hash = 'chat'; dispatchEvent(new CustomEvent('hermes:prefill')); }

export function StatusScreen({ scenario, themeToggle }: { scenario: string; themeToggle?: any }) {
  const live = isLive();
  const source = useMemo(() => live ? new HttpLiveStatus() : new MockLiveStatus(scenario || 'ok'), [scenario, live]);
  const { state, refresh } = useLiveStatus(source);
  const [showAll, setShowAll] = useState(false);
  const data: LiveStatus | undefined = state.kind === 'ready' ? (state.data.overall === 'unknown' && state.lastGood ? state.lastGood : state.data) : state.kind === 'error' ? state.lastGood ?? state.last : undefined;
  const blind = state.kind === 'ready' && state.data.overall === 'unknown';       // the proxy answered but no source did
  const showingOld = !!data && (state.kind === 'error' || (blind && data !== (state as any).data));
  const stale = !!data && Date.now() - new Date(data.generatedAt).getTime() > LIVE_STALE_MS;
  const cur = state.kind === 'ready' ? state.data : undefined;
  const failed = (cur?.sources ?? []).filter(s => !s.ok);
  const sid = (id: string) => data?.sources.find(s => s.id === id);
  const overall = showingOld ? 'unknown' : data?.overall ?? 'unknown';
  const cons = data?.containers ?? null, mons = data?.monitors ?? null, h = data?.host ?? null, dl = data?.downloads ?? null;
  const running = cons?.filter(c => c.state === 'running').length ?? 0;
  const shownCons = cons ? (showAll ? cons : cons.filter(c => c.health !== 'ok' && c.health !== 'stopped').concat(cons.filter(c => c.health === 'ok' || c.health === 'stopped')).slice(0, Math.max(8, cons.filter(c => c.health !== 'ok' && c.health !== 'stopped').length))) : [];
  const headline = overall === 'ok' ? 'הכול תקין' : overall === 'down' ? 'יש תקלה' : overall === 'degraded' ? 'יש דברים לבדוק' : 'לא ניתן לקרוא את מצב השרת';

  return <>
    <TopAppBar title="מצב השרת"
      subtitle={data ? <span class="st-updated">עודכן {relTime(data.generatedAt)} · <bdi class="num">{clock(data.generatedAt)}</bdi></span> : state.kind === 'loading' ? 'טוען…' : 'אין נתונים'}
      actions={<><IconButton icon="refresh" label="רענן עכשיו" title="רענן עכשיו" class="st-refresh" onClick={refresh} disabled={state.kind === 'ready' && state.refreshing} />{themeToggle}</>}
      progress={state.kind === 'ready' && state.refreshing ? <LinearProgress indeterminate label="מרענן" /> : undefined} />
    <div class="sr-only" aria-live="polite">{data && !showingOld ? `מצב השרת: ${headline}` : ''}</div>
    {state.kind === 'loading' && <div class="empty st-loading"><LoadingIndicator size={64} contained label="טוען את מצב השרת" /><p class="t-body-l c-variant">קורא ממרכז הבקרה…</p></div>}
    {state.kind === 'error' && !data && <div class="page st-fill"><StatusContainer role="error" icon={state.offline ? 'wifi_off' : 'cloud_off'} live="polite"
      title={state.offline ? 'אין חיבור לשרת הבית' : 'לא הצלחתי לקבל את מצב השרת'} action={<Button variant="tonal" icon="refresh" onClick={refresh} class="st-retry">נסה שוב</Button>}>
      <span class="st-err">{state.offline ? 'בדוק את החיבור לשרת הבית ונסה שוב.' : <bdi>{state.error}</bdi>}</span></StatusContainer></div>}
    {blind && !data && <div class="page st-fill"><StatusContainer role="error" icon="cloud_off" live="polite" title="לא ניתן לקרוא את מצב השרת"
      action={<Button variant="tonal" icon="refresh" onClick={refresh} class="st-retry">נסה שוב</Button>}>אף מקור לא ענה: {failed.map(s => `${s.label} (${ERR[s.error ?? ''] ?? 'לא זמין'})`).join(', ')}.</StatusContainer></div>}
    {data && <div class="page st-page">
      {showingOld && <StatusContainer role="warning" icon="history" live="polite" title={state.kind === 'error' ? 'לא הצלחתי לרענן' : 'לא ניתן לקרוא את מצב השרת כרגע'}
        action={<Button variant="text" icon="refresh" onClick={refresh} class="st-retry">נסה שוב</Button>}>
        <span class="st-old">מוצג המצב האחרון שנקרא, <bdi class="num">{clock(data.generatedAt)}</bdi>. {state.kind === 'error' ? <bdi>{state.error}</bdi> : 'אף מקור לא ענה.'}</span></StatusContainer>}
      {!showingOld && stale && <StatusContainer role="warning" icon="schedule" title="הנתונים ישנים">העדכון האחרון לפני יותר משתי דקות.</StatusContainer>}
      {!showingOld && cur?.partial && <StatusContainer role="info" icon="info" title="נתונים חלקיים"><span class="st-partial">{failed.map(s => `${s.label} — ${ERR[s.error ?? ''] ?? 'לא זמין'}`).join(' · ')}. השאר מוצג.</span></StatusContainer>}

      <section class={`hero role-${HROLE[overall]} st-hero`} aria-labelledby="st-hero-t">
        <ShapeBadge role={HROLE[overall]} icon={HICON[overall]} size={88} spin={overall !== 'ok'} />
        <div class="grow">
          <h2 id="st-hero-t" class="t-headline-m emph">{headline}</h2>
          <p class="t-body-l st-summary">{[cons && <>{num(`${running}/${cons.length}`)} קונטיינרים רצים</>, mons && <>Uptime Kuma: {num(`${mons.filter(m => m.health === 'ok').length}/${mons.length}`)} תקינות</>,
            data.controlPlane.hermes !== null && <>בבא בוט {data.controlPlane.hermes ? 'זמין' : 'לא זמין'}</>].filter(Boolean).map((x, i) => <span class="st-sum-item" key={i}>{i ? <span class="st-sep"> · </span> : null}{x}</span>)}</p>
        </div>
      </section>

      {data.issues.length > 0 && <section class="section" aria-labelledby="st-iss"><div class="section-head"><h2 id="st-iss">דורש תשומת לב</h2><span class="t-label-l c-variant">{num(data.issues.length)}</span></div>
        <List segmented label="דורש תשומת לב">{data.issues.map(i => <ListItem key={i.kind + i.name}
          leading={<ShapeBadge role={HROLE[i.health]} icon={HICON[i.health]} size={36} />}
          headline={<><bdi>{i.name}</bdi> <span class={`inline-status role-${HROLE[i.health]}`}>{HWORD[i.health]}</span></>}
          supporting={{ container: 'קונטיינר', monitor: 'בדיקת Uptime Kuma', service: 'שירות', disk: dl?.mediaDisk ? <>נשארו {num(`${dl.mediaDisk.freeGiB} GiB`)} (מינימום {num(`${dl.mediaDisk.minFreeGiB} GiB`)})</> : 'דיסק' }[i.kind]} />)}</List>
      </section>}

      <div class="cols-2">
        <div class="stack" style={{ '--gap': '24px' } as any}>
          <section class="section st-containers" aria-labelledby="st-con"><div class="section-head"><h2 id="st-con" class="row nowrap"><Icon name="dns" size={20} />קונטיינרים</h2>
            {cons && <span class="t-label-l c-variant">{num(`${running}/${cons.length}`)} רצים</span>}</div>
            {cons ? <>
              <List segmented label="קונטיינרים">{shownCons.map(c => <ListItem key={c.name}
                leading={<Icon name={HICON[c.health]} class={`c-role-${HROLE[c.health]}`} />}
                headline={<bdi dir="ltr" class="st-name">{c.name}</bdi>}
                supporting={<bdi dir="ltr" class="st-status">{c.statusText}</bdi>}
                trailing={<span class={`inline-status role-${HROLE[c.health]}`}>{c.health === 'ok' || c.health === 'stopped' ? STATE[c.state] ?? c.state : HWORD[c.health]}</span>} />)}</List>
              {cons.length > shownCons.length || showAll ? <Button variant="text" icon={showAll ? 'expand_less' : 'expand_more'} class="st-more" onClick={() => setShowAll(v => !v)} aria-expanded={showAll}>
                {showAll ? 'הצג פחות' : `הצג את כל ${cons.length}`}</Button> : null}
            </> : <p class="t-body-m c-variant st-src-missing">{srcErr(sid('docker_containers')) || 'אין נתונים'}</p>}
          </section>
          <section class="section st-monitors" aria-labelledby="st-mon"><div class="section-head"><h2 id="st-mon" class="row nowrap"><Icon name="monitor_heart" size={20} />Uptime Kuma</h2>
            {mons && <span class="t-label-l c-variant">{num(`${mons.filter(m => m.health === 'ok').length}/${mons.length}`)}</span>}</div>
            {mons ? (mons.length ? <List segmented label="בדיקות Uptime Kuma">{mons.map(m => <ListItem key={m.name}
              leading={<Icon name={HICON[m.health]} class={`c-role-${HROLE[m.health]}`} />}
              headline={<bdi>{m.name}</bdi>}
              supporting={<>{m.type}{m.responseTimeMs != null && <> · {num(`${m.responseTimeMs} ms`)}</>}</>}
              trailing={<span class={`inline-status role-${HROLE[m.health]}`}>{HWORD[m.health]}</span>} />)}</List> : <p class="t-body-m c-variant">אין בדיקות מוגדרות</p>)
              : <p class="t-body-m c-variant st-src-missing">{srcErr(sid('uptime_kuma_status')) || 'אין נתונים'}</p>}
          </section>
        </div>
        <div class="stack" style={{ '--gap': '24px' } as any}>
          <section class="section st-host" aria-labelledby="st-host-t"><div class="section-head"><h2 id="st-host-t" class="row nowrap"><Icon name="memory" size={20} />השרת</h2></div>
            {h ? <div class="st-kpis">
              <div class="st-kpi"><span class="kpi-label">זמן פעילות</span><span class="st-kpi-v">{h.uptimeSeconds != null ? uptime(h.uptimeSeconds) : '—'}</span></div>
              <div class="st-kpi"><span class="kpi-label">עומס (1/5/15 דק׳)</span><span class="st-kpi-v st-load">{h.loadAvg ? num(h.loadAvg.map(x => x.toFixed(2)).join(' · ')) : '—'}</span></div>
              <div class="st-kpi"><span class="kpi-label">זיכרון פנוי</span><span class="st-kpi-v">{h.memAvailableGiB != null ? num(`${h.memAvailableGiB} GiB`) : '—'}</span></div>
              <div class="st-kpi"><span class="kpi-label">דיסק המדיה פנוי</span><span class="st-kpi-v">{dl?.mediaDisk ? num(`${dl.mediaDisk.freeGiB} GiB`) : '—'}</span></div>
            </div> : <p class="t-body-m c-variant st-src-missing">{srcErr(sid('system_health')) || 'אין נתונים'}</p>}
            <p class="t-body-s c-variant st-phase2"><Icon name="info" size={16} /> מעבד %, זיכרון כולל ודיסק ראשי עוד לא זמינים (מרכז הבקרה לא מדווח עליהם; שלב 2).</p>
            <div class="row st-cp">
              <Chip kind="tool" state={data.controlPlane.commandCenter ? 'done' : 'failed'} icon={data.controlPlane.commandCenter ? 'check' : 'error'}>מרכז הבקרה {data.controlPlane.commandCenter === null ? '—' : data.controlPlane.commandCenter ? 'תקין' : 'לא זמין'}</Chip>
              <Chip kind="tool" state={data.controlPlane.hermes ? 'done' : 'failed'} icon={data.controlPlane.hermes ? 'check' : 'error'}>בבא בוט {data.controlPlane.hermes === null ? '—' : data.controlPlane.hermes ? 'תקין' : 'לא זמין'}</Chip>
            </div>
          </section>
          <section class="section st-downloads" aria-labelledby="st-dl"><div class="section-head"><h2 id="st-dl" class="row nowrap"><Icon name="cloud_download" size={20} />הורדות</h2></div>
            {dl ? <>
              <div class="st-counts">{([['בתור', dl.queued], ['מוריד', dl.downloading], ['בעיבוד', dl.processing], ['ממתין לניסיון', dl.retryWait], ['נכשלו', dl.failed]] as [string, number][]).map(([l, v]) =>
                <div class={`st-count${l === 'נכשלו' && v > 0 ? ' bad' : ''}`} key={l}><span class="st-count-v">{num(v)}</span><span class="kpi-label">{l}</span></div>)}</div>
              {dl.recent.length > 0 && <List segmented label="משלוחים אחרונים">{dl.recent.slice(0, 5).map((r, i) => <ListItem key={i}
                headline={<bdi>{r.title}</bdi>} supporting={<>{DLS[r.status] ?? r.status} · <bdi class="num">{r.created.slice(0, 16)}</bdi></>} />)}</List>}
            </> : <p class="t-body-m c-variant st-src-missing">{srcErr(sid('media_download_status')) || 'אין נתונים'}</p>}
          </section>
          <section class="section" aria-labelledby="st-src"><div class="section-head"><h2 id="st-src">מקורות</h2></div>
            <div class="row st-sources">{data.sources.map(s => <Chip key={s.id} kind="tool" state={s.ok ? 'done' : 'failed'} icon={s.ok ? 'check' : 'error'}>{s.label}{!s.ok && ` · ${ERR[s.error ?? ''] ?? 'לא זמין'}`}</Chip>)}</div>
            <p class="t-body-s c-variant">קריאה בלבד ממרכז הבקרה (4 כלים קבועים), מתעדכן כל 30 שניות.{data.isExample ? ' נתוני דוגמה.' : ''}</p>
            <Button variant="tonal" icon="babot" class="st-ask" onClick={askBabot}>שאל את בבא בוט על המצב</Button>
          </section>
        </div>
      </div>
    </div>}
  </>;
}
