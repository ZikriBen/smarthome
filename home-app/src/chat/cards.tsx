import { useEffect, useRef, useState } from 'preact/hooks';
import { Button, ButtonGroup, CircularProgress, Icon, ShapeBadge, StatusContainer } from '../ds';
import type { Approval, OtpStatus, SeasonScreen } from './types';

const hm = (iso?: string) => iso ? new Date(iso).toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Jerusalem' }) : '';
const VIA: Record<string, string> = { web: 'באפליקציה', 'telegram-button': 'בטלגרם (כפתור)', 'telegram-reply': 'בטלגרם (הודעה)' };

function useCountdown(iso: string) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const left = Math.max(0, new Date(iso).getTime() - now);
  return { left, text: `${Math.floor(left / 60000)}:${String(Math.floor(left / 1000) % 60).padStart(2, '0')}` };
}

/** Approval card. Closes once across web + Telegram: the Command Center decision is the source of truth. */
export function ApprovalCard({ a, onDecide, fromTool, onScreen }: { a: Approval; onDecide: (id: string, d: 'approve' | 'deny') => Promise<void>; fromTool?: string; onScreen?: (id: string, what: 'files' | 'status') => Promise<SeasonScreen> }) {
  if (a.kind) return <LiveApprovalCard a={a} onDecide={onDecide} fromTool={fromTool} onScreen={onScreen} />;
  return <LegacyApprovalCard a={a} onDecide={onDecide} fromTool={fromTool} />;
}
function LegacyApprovalCard({ a, onDecide, fromTool }: { a: Approval; onDecide: (id: string, d: 'approve' | 'deny') => Promise<void>; fromTool?: string }) {
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null);
  const { text } = useCountdown(a.expiresAt);
  const pending = a.state === 'pending';
  const elsewhere = !pending && a.decidedVia && a.decidedVia !== 'web';
  const go = async (d: 'approve' | 'deny') => { setBusy(d); try { await onDecide(a.id, d); } catch { /* snackbar shown by the screen */ } finally { setBusy(null); } };
  return <section id={`ap-card-${a.id}`} tabIndex={-1} class={`action-card ${pending ? 'pending' : ''}`} aria-labelledby={`ap-${a.id}`}>
    <header>
      <ShapeBadge role={pending ? 'attention' : a.state === 'approved' ? 'success' : a.state === 'denied' ? 'error' : 'neutral'}
        icon={pending ? 'shield_lock' : a.state === 'approved' ? 'task_alt' : a.state === 'denied' ? 'block' : 'timer'} size={44} />
      <div class="grow"><div class="eyebrow">בקשת אישור <bdi class="ltr">#{a.shortId}</bdi>{fromTool && <span class="ap-from"> · <Icon name="link" size={14} />מהכלי <bdi dir="ltr">{fromTool}</bdi></span>}</div><h3 id={`ap-${a.id}`}>{a.title}</h3></div>
    </header>
    {pending && <dl class="kv">
      {a.command && <><dt>פקודה</dt><dd><div class="cmd">{a.command}</div></dd></>}
      <dt>למה</dt><dd dir="auto">{a.why}</dd>
      {a.impact && <><dt>השפעה</dt><dd dir="auto">{a.impact}</dd></>}
      <dt>תוקף</dt><dd><span class="num">{text}</span> דק׳{a.webDecision === false ? '' : ' · אפשר לאשר גם בטלגרם'}</dd>
    </dl>}
    {pending && a.webDecision === false
      ? <StatusContainer role="neutral" icon="send" title="ההחלטה לא מהאתר">{a.decideHint ?? 'בגרסה הזו אפשר להחליט רק בטלגרם.'}</StatusContainer>
      : pending
      ? <ButtonGroup full label={`החלטה: ${a.title}`}>
          <Button variant="filled" icon={busy === 'approve' ? undefined : 'check'} onClick={() => go('approve')} disabled={!!busy}>{busy === 'approve' && <CircularProgress size={18} indeterminate label="" />}אשר</Button>
          <Button variant="outlined" icon="close" onClick={() => go('deny')} disabled={!!busy}>דחה</Button>
        </ButtonGroup>
      : <StatusContainer role={a.state === 'approved' ? 'success' : a.state === 'denied' ? 'error' : 'neutral'}
          title={a.state === 'approved' ? 'אושר' : a.state === 'denied' ? 'נדחה' : 'פג תוקף'}>
          {a.state === 'expired' ? 'לא התקבלה החלטה בזמן. בבא בוט לא ביצע את הפעולה.' :
            <>{elsewhere ? 'הוחלט ' : ''}{VIA[a.decidedVia ?? 'web']}{a.decidedBy ? ` ע״י ${a.decidedBy}` : ''} · <bdi class="num">{hm(a.decidedAt)}</bdi>{elsewhere ? '. הכפתורים כאן נסגרו.' : ''}</>}
        </StatusContainer>}
  </section>;
}

const ARM_MS = 600;
const SRC: Record<string, string> = { hermes: 'בבא בוט', cc: 'Command Center' };
const STATE_UI: Record<string, { glyph: string; word: string; role: 'attention' | 'success' | 'error' | 'neutral'; icon: string }> = {
  pending: { glyph: '⏳', word: 'ממתין לאישור', role: 'attention', icon: 'shield_lock' },
  approved: { glyph: '✓', word: 'אושר', role: 'success', icon: 'task_alt' },
  denied: { glyph: '✕', word: 'נדחה', role: 'error', icon: 'block' },
  expired: { glyph: '⌛', word: 'פג תוקף, נדחה אוטומטית', role: 'neutral', icon: 'timer' },
  closed: { glyph: '↺', word: 'כבר הוחלט', role: 'neutral', icon: 'done_all' },
  failed: { glyph: '⚠', word: 'אושר, אבל הביצוע נכשל', role: 'error', icon: 'error' },
};
const VIA_LIVE: Record<string, string> = { web: 'באתר', 'telegram-button': 'בטלגרם (כפתור)', 'telegram-reply': 'בטלגרם (הודעה)', other: 'מחוץ לאתר' };

/**
 * Live-kit approval card (phases 2b/2c/3b). Shows exactly what will happen BEFORE the click (server-side text only),
 * offers once/deny only, arms the approve button after 600 ms, sends only on a trusted click (mouse, touch, Enter/Space),
 * counts down and closes itself on expiry. Status is glyph + word, never colour alone.
 */
function LiveApprovalCard({ a, onDecide, fromTool, onScreen }: { a: Approval; onDecide: (id: string, d: 'approve' | 'deny') => Promise<void>; fromTool?: string; onScreen?: (id: string, what: 'files' | 'status') => Promise<SeasonScreen> }) {
  const [busy, setBusy] = useState<'approve' | 'deny' | null>(null);
  const [armed, setArmed] = useState(false);
  const [full, setFull] = useState(false);
  const [files, setFiles] = useState<SeasonScreen | 'loading' | 'error' | null>(null);
  const { left, text } = useCountdown(a.expiresAt);
  const shown = useRef(Date.now());
  useEffect(() => { const t = setTimeout(() => setArmed(true), Math.max(0, ARM_MS - (Date.now() - shown.current))); return () => clearTimeout(t); }, []);
  const state = a.state === 'pending' && left <= 0 ? 'expired' : a.state;
  const pending = state === 'pending';
  const ui = STATE_UI[state] ?? STATE_UI.closed;
  const can = pending && a.webDecision === true && !!a.nonce;
  const season = a.kind === 'season' ? a.season : undefined;
  const go = async (e: MouseEvent, d: 'approve' | 'deny') => {
    if (!e.isTrusted || busy || !can) return;                // only a real user gesture; never a scripted click
    if (d === 'approve' && !armed) return;
    setBusy(d); try { await onDecide(a.id, d); } catch { /* snackbar shown by the screen */ } finally { setBusy(null); }
  };
  const showFiles = async () => {
    if (files && files !== 'error') { setFiles(null); return; }
    if (!onScreen) return; setFiles('loading');
    try { setFiles(await onScreen(a.id, 'files')); } catch { setFiles('error'); }
  };
  const cmd = a.command ?? '';
  const long = cmd.length > 300;
  const outcome = a.state !== 'pending' && a.resultText && !a.resultText.includes(ui.word) ? a.resultText : undefined;
  const who = a.decidedVia ? `${VIA_LIVE[a.decidedVia] ?? ''}${a.decidedBy ? ` · ${a.decidedBy}` : ''}${a.decidedAt ? ` · ${hm(a.decidedAt)}` : ''}` : '';
  return <section id={`ap-card-${a.id}`} tabIndex={-1} class={`action-card live st-${state} ${pending ? 'pending' : ''} ${season ? 'season' : ''}`} aria-labelledby={`ap-${a.id}`} data-state={state}>
    <header>
      <ShapeBadge role={ui.role} icon={season && pending ? 'download' : ui.icon} size={44} />
      <div class="grow"><div class="eyebrow">בקשת אישור <bdi class="ltr">#{a.shortId}</bdi> · <bdi dir="ltr">{SRC[a.source ?? (a.kind === 'hermes' ? 'hermes' : 'cc')]}</bdi>
        {fromTool && <span class="ap-from"> · <Icon name="link" size={14} />מהכלי <bdi dir="ltr">{fromTool}</bdi></span>}</div>
        <h3 id={`ap-${a.id}`}>{a.title}</h3></div>
    </header>
    <p class={`ap-status s-${state}`} aria-live="polite"><span class="ap-glyph" aria-hidden="true">{ui.glyph}</span><span class="ap-word">{ui.word}</span>
      {pending && <span class="num"> · נותרו <bdi>{text}</bdi></span>}</p>
    {season && <ul class="season-lines" aria-label="מה ייכנס לתור">{season.lines.map((l, i) => <li key={i} dir="auto">{l}</li>)}</ul>}
    {season && season.hasFiles && onScreen && <div class="season-files">
      <Button variant="text" size="xs" icon={files && files !== 'error' ? 'expand_less' : 'list'} onClick={showFiles} aria-expanded={!!files && files !== 'error'}>{files && files !== 'error' ? 'הסתר קבצים' : 'הצג קבצים'}</Button>
      {files === 'loading' && <CircularProgress size={18} indeterminate label="טוען קבצים" />}
      {files === 'error' && <span class="t-body-s" style={{ color: 'var(--md-sys-color-error)' }}>לא הצלחתי לטעון את רשימת הקבצים</span>}
      {files && typeof files === 'object' && (files.rows.length
        ? <div class="season-table-wrap" tabIndex={0}><table class="season-table"><caption class="sr-only">{files.title}</caption>
            <thead><tr><th scope="col"><span class="sr-only">נבחר</span></th><th scope="col">פרקים</th><th scope="col">גרסה</th><th scope="col">גודל</th><th scope="col">כתוביות</th></tr></thead>
            <tbody>{files.rows.map((r, i) => <tr key={i} class={r.picked ? 'picked' : ''}><td>{r.picked ? <><span aria-hidden="true">✓</span><span class="sr-only">נבחר</span></> : ''}</td>
              <td class="num"><bdi>{r.episodes}</bdi></td><td><bdi dir="ltr">{r.label.replace(/([._-])/g, '$1\u200b')}</bdi></td><td class="num"><bdi dir="ltr">{r.size}</bdi></td><td>{r.subs}</td></tr>)}</tbody></table></div>
        : <ul class="season-lines">{files.lines.map((l, i) => <li key={i} dir="auto">{l}</li>)}</ul>)}
    </div>}
    {pending && !season && <div class="ap-what">
      <div class="ap-what-title">מה יקרה בדיוק</div>
      <dl class="kv">
        {a.tool && <><dt>כלי</dt><dd><bdi dir="ltr" class="ap-tool">{a.tool}</bdi></dd></>}
        {cmd && <><dt>פקודה</dt><dd><div class="cmd">{long && !full ? cmd.slice(0, 300) + '…' : cmd}</div>
          {long && <Button variant="text" size="xs" onClick={() => setFull(f => !f)}>{full ? 'הצג פחות' : 'הצג הכל'}</Button>}</dd></>}
        {a.patterns?.length ? <><dt>סיווג</dt><dd><bdi dir="ltr">{a.patterns.join(', ')}</bdi></dd></> : null}
        {a.why && <><dt>{a.source === 'cc' ? 'פעולה' : 'למה'}</dt><dd dir="auto">{a.why}</dd></>}
      </dl>
      {a.impact && <p class="ap-impact" dir="auto">{a.impact}</p>}
    </div>}
    {season?.footer && pending && <p class="ap-footer" dir="auto">{season.footer}</p>}
    {pending && !can
      ? <StatusContainer role="neutral" icon="info" title={a.stopped ? 'עצרת את התשובה' : 'אין כאן החלטה מהאתר'}>{a.decideHint ?? 'הבקשה הזו מוצגת לקריאה בלבד.'}</StatusContainer>
      : pending
      ? <ButtonGroup full label={`החלטה: ${a.title}`}>
          <Button variant="tonal" class={`ap-approve ${armed ? '' : 'arming'}`} icon={busy === 'approve' ? undefined : season ? undefined : 'check'} onClick={(e: MouseEvent) => go(e, 'approve')}
            disabled={!!busy} aria-disabled={!armed || undefined}>{busy === 'approve' && <CircularProgress size={18} indeterminate label="" />}{season ? season.approveLabel : 'אשר פעם אחת'}</Button>
          <Button variant="outlined" class="ap-deny" icon={busy === 'deny' ? undefined : season ? undefined : 'close'} onClick={(e: MouseEvent) => go(e, 'deny')} disabled={!!busy}>
            {busy === 'deny' && <CircularProgress size={18} indeterminate label="" />}{season ? season.denyLabel : 'דחה'}</Button>
        </ButtonGroup>
      : <StatusContainer role={ui.role === 'attention' ? 'neutral' : ui.role} icon={ui.icon} title={`${ui.glyph} ${ui.word}`}>
          {outcome ? <span dir="auto">{outcome}</span> : state === 'expired' ? (a.kind === 'hermes' ? 'לא התקבלה החלטה בזמן. בבא בוט לא הריץ את הפקודה.' : 'לא התקבלה החלטה בזמן. כלום לא בוצע.') : null}
          {who && <span class="ap-who">{outcome || state === 'expired' ? ' · ' : ''}{a.alreadyDecided ? 'הוחלט ' : ''}{who}</span>}
        </StatusContainer>}
  </section>;
}

/** OTP status card. OTP is handled automatically in Telegram (relay bot → otp-relay → inbox → command-center);
 *  the web never asks for, shows or stores a code. It only reflects pending / received / used / expired. */
export function OtpCard({ o }: { o: OtpStatus }) {
  const { left, text } = useCountdown(o.expiresAt);
  const total = new Date(o.expiresAt).getTime() - new Date(o.requestedAt).getTime();
  const state = o.state === 'pending' && left <= 0 ? 'expired' : o.state;
  const T = { pending: 'ממתין לקוד SMS', received: 'הקוד התקבל', used: 'הקוד נוצל', expired: 'פג תוקף הקוד' }[state];
  return <section class={`action-card ${state === 'pending' ? 'pending' : ''}`} aria-labelledby={`otp-${o.id}`} aria-live="polite">
    <header>
      {state === 'pending' ? <CircularProgress value={left / total} size={44} wavy label={`נותרו ${text} דקות`}><Icon name="sms" size={20} /></CircularProgress>
        : <ShapeBadge role={state === 'expired' ? 'neutral' : 'success'} icon={state === 'expired' ? 'timer' : 'task_alt'} size={44} />}
      <div class="grow"><div class="eyebrow">קוד חד-פעמי · {o.siteLabel}</div><h3 id={`otp-${o.id}`}>{T}</h3></div>
      {state === 'pending' && <span class="t-title-m num" aria-hidden="true">{text}</span>}
    </header>
    <StatusContainer role={state === 'pending' ? 'info' : state === 'expired' ? 'neutral' : 'success'} icon={state === 'pending' ? 'send' : undefined}
      title={state === 'pending' ? 'מטופל אוטומטית בטלגרם' : state === 'expired' ? 'בבא בוט יבקש קוד חדש אם צריך' : `ב-${hm(o.at)} · דרך ה-relay בטלגרם`}>
      {state === 'pending' ? 'אין צורך להקליד כאן. הבוט מעביר את ה-SMS ובבא בוט ממשיך לבד.' : state === 'used' ? 'קוד לשימוש אחד, נמחק מיד אחרי השימוש.' : state === 'received' ? 'בבא בוט ממשיך בהתחברות.' : null}
    </StatusContainer>
  </section>;
}
