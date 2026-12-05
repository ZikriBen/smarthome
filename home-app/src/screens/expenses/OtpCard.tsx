import { useEffect, useRef, useState } from 'preact/hooks';
import { Button, Icon, StatusContainer } from '../../ds';

/** OTP card for a fetch that waits for an SMS code (contract §5.3, draft c0ba25fb). MOCK ONLY: Ben has not approved fetch / web OTP,
 *  so this card is rendered only in the design build and its `submit` never reaches a server.
 *  Code handling: the value lives only in this component's state; it is cleared IMMEDIATELY on submit (before the result), on expiry
 *  and on unmount. Never placed in the chat stream, the model context, localStorage/sessionStorage, the URL, analytics or console. */
import type { OtpResult } from './otp';
export type { OtpResult } from './otp';
type View = 'idle' | 'sending' | 'ok' | 'invalid_format' | 'expired' | 'sms' | 'web' | 'resolved' | 'rate_limited' | 'not_found';

const mmss = (ms: number) => { const t = Math.max(0, Math.ceil(ms / 1000)); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`; };

export function OtpCard({ accountLabel, expiresAt, submit, example }: { accountLabel: string; expiresAt: number; submit: (code: string) => Promise<OtpResult>; example?: boolean }) {
  // retry_after (§7.4) is integer seconds; the countdown below runs from it and re-enables the field at 0
  const [code, setCode] = useState('');
  const [view, setView] = useState<View>('idle');
  const [now, setNow] = useState(Date.now());
  const [retryAt, setRetryAt] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const left = expiresAt - now;
  const done = view === 'ok' || view === 'expired' || view === 'sms' || view === 'web' || view === 'resolved' || view === 'not_found';
  const wipe = () => { setCode(''); if (input.current) input.current.value = ''; };
  useEffect(() => { if (done) return; const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, [done]);
  useEffect(() => { if (left <= 0 && !done && view !== 'sending') { wipe(); setView('expired'); } }, [left <= 0]);
  useEffect(() => () => wipe(), []);
  const limited = view === 'rate_limited' && now < retryAt;

  const onSubmit = async (e: Event) => {
    e.preventDefault();
    if (view === 'sending' || done || limited) return;
    const c = code; wipe();                                   // cleared before anything else happens, success or not
    if (!/^\d{4,8}$/.test(c)) { setView('invalid_format'); input.current?.focus(); return; }   // never sent: same rule as CC (\d{4,8})
    setView('sending');
    let r: OtpResult;
    try { r = await submit(c); } catch { r = { error: 'not_found' }; }
    if ('ok' in r) setView('ok');
    else if (r.error === 'already_resolved') setView(r.resolved_by === 'sms' ? 'sms' : r.resolved_by === 'web' ? 'web' : 'resolved');   // §7.4: unknown -> resolved, neutral
    else if (r.error === 'rate_limited') { const t = Date.now(); setNow(t); setRetryAt(t + r.retry_after * 1000); setView('rate_limited'); }   // countdown starts at exactly retry_after
    else setView(r.error);
    if (!('ok' in r) && (r.error === 'invalid_format' || r.error === 'rate_limited')) input.current?.focus();
  };

  const msg: Partial<Record<View, [role: 'success' | 'error' | 'info' | 'warning', icon: string, title: string, text: string]>> = {
    ok: ['success', 'check_circle', 'הקוד נשלח', 'ממשיך למשוך את המסמכים. אם הקוד שגוי, המשיכה תיעצר להיום (ניסיון אחד בלבד).'],
    invalid_format: ['error', 'error', 'הקוד צריך להיות 4–8 ספרות', 'הוא לא נשלח לבנק, והניסיון לא נספר. הקלד שוב.'],
    expired: ['warning', 'timer', 'פג הזמן להזנת הקוד', 'המשיכה נעצרה להיום. אפשר לנסות שוב מחר.'],
    sms: ['info', 'sms', 'הקוד התקבל מה-SMS', 'המעביר העביר את הקוד קודם. אין צורך לעשות כלום.'],
    web: ['info', 'check_circle', 'הקוד כבר נשלח', 'הוא נשלח מחלון אחר או בלחיצה כפולה. אין צורך לשלוח שוב.'],
    resolved: ['info', 'check_circle', 'הבקשה כבר טופלה', 'הקוד כבר התקבל בדרך אחרת. אין צורך לעשות כלום.'],
    rate_limited: ['error', 'hourglass', 'יותר מדי ניסיונות', limited ? `נסה שוב בעוד ${mmss(retryAt - now)}.` : 'אפשר לנסות שוב.'],
    not_found: ['warning', 'help', 'הבקשה כבר לא פעילה', 'בקשת הקוד הזו הסתיימה. רענן את המסך.'],
  };
  const m = msg[view];
  return <section class="exp-otp card filled" aria-labelledby="exp-otp-t" data-view={view}>
    <div class="exp-otp-head">
      <Icon name="password" />
      <div class="grow"><h3 id="exp-otp-t" class="t-title-m">קוד אימות · <bdi>{accountLabel}</bdi></h3>
        <p class="t-body-s c-variant">הבנק שלח SMS. אפשר להזין את הקוד כאן, או לחכות שמעביר ה-SMS יעביר אותו. הראשון שמגיע נספר.</p></div>
      {example && <span class="example-tag exp-pending-tag"><Icon name="info" />דוגמה · ממתין לאישור</span>}
    </div>
    {!done && <form class="exp-otp-form" onSubmit={onSubmit} autocomplete="off">
      <label class="exp-otp-field">
        <span class="kpi-label">הקוד מה-SMS</span>
        <input ref={input} class="exp-otp-input num" type="password" name="one-time-code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]*"
          maxLength={8} dir="ltr" spellcheck={false} aria-describedby="exp-otp-timer" aria-invalid={view === 'invalid_format'} disabled={view === 'sending' || limited}
          value={code} onInput={e => { const el = e.currentTarget; const v = el.value.replace(/\D/g, '').slice(0, 8); if (v !== el.value) el.value = v; setCode(v); }} />
      </label>
      <Button variant="filled" icon="send" type="submit" disabled={view === 'sending' || limited || !code} class="exp-otp-send">{view === 'sending' ? 'שולח…' : 'שלח קוד'}</Button>
      <p id="exp-otp-timer" class={`exp-otp-timer t-label-l${left < 30000 ? ' soon' : ''}`} aria-live="off"><Icon name="timer" size={18} />נשארו <bdi class="num">{mmss(left)}</bdi></p>
    </form>}
    {m && <StatusContainer role={m[0]} icon={m[1]} title={m[2]} live="polite"><span class="exp-otp-msg">{m[3]}</span></StatusContainer>}
  </section>;
}
