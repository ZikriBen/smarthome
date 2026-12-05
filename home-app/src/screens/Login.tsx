import { useMemo, useState } from 'preact/hooks';
import { Button, CircularProgress, Icon, IconButton, ShapeBadge, StatusContainer, TextField } from '../ds';
import { createAuth, type AuthSource, type Me } from '../auth';
import { ApiError } from '../api/client';

export type LoginScenario = 'default' | 'password' | 'totp' | 'error' | 'locked' | 'passkey';

const mins = (s?: number) => Math.max(1, Math.ceil((s ?? 900) / 60));

/** Login. Passkey (WebAuthn) first; username + password + TOTP as fallback. Mock by default, real proxy with ?source=http. */
export function LoginScreen({ scenario, auth: authProp, onSuccess }: { scenario: LoginScenario; auth?: AuthSource; onSuccess?: (me: Me) => void }) {
  const auth = useMemo(() => authProp ?? createAuth(), [authProp]);
  const [err, setErr] = useState<string | undefined>(scenario === 'error' ? 'שם המשתמש או הסיסמה שגויים · נותרו 2 ניסיונות' : undefined);
  const [lock, setLock] = useState<number | null>(scenario === 'locked' ? 900 : null);
  const [busy, setBusy] = useState(false);
  const fail = (e: unknown) => {
    const a = e as ApiError;
    if (a?.code === 'locked') { setLock(a.problem.retryAfter ?? 900); setErr(undefined); setStep('start'); return; }
    if (a?.code === 'invalid_credentials') return setErr(`שם המשתמש או הסיסמה שגויים${a.problem.attemptsLeft != null ? ` · נותרו ${a.problem.attemptsLeft} ניסיונות` : ''}`);
    if (a?.code === 'totp_invalid') return setErr('הקוד שגוי או שפג תוקפו');
    if (a?.code === 'rate_limited') return setErr(`יותר מדי ניסיונות. נסה שוב בעוד ${a.problem.retryAfter ?? 30} שניות`);
    setErr(a?.problem?.title ?? 'הכניסה נכשלה');
  };
  const run = async <T,>(f: () => Promise<T>, then: (v: T) => void) => { setBusy(true); setErr(undefined); try { then(await f()); } catch (e) { fail(e); } finally { setBusy(false); setPasskeyBusy(false); } };
  const [step, setStep] = useState<'start' | 'password' | 'totp'>(scenario === 'totp' ? 'totp' : scenario === 'password' || scenario === 'error' ? 'password' : 'start');
  const [user, setUser] = useState(scenario === 'error' || scenario === 'totp' ? 'ben' : '');
  const [pw, setPw] = useState(scenario === 'error' ? 'xxxxxxxxxx' : ''); const [show, setShow] = useState(false);
  const [code, setCode] = useState(''); const locked = lock != null;
  const [passkeyBusy, setPasskeyBusy] = useState(scenario === 'passkey');

  return <main class="login">
    <div class="login-card">
      <div class="stack" style={{ '--gap': '16px', alignItems: 'center', textAlign: 'center' } as any}>
        <ShapeBadge role="info" shape="sunny" icon="home" size={72} />
        <div><h1 class="t-headline-m emph">הבית של בן</h1>
          <p class="t-body-m c-variant">כניסה נדרשת מחוץ לרשת הבית · <span class="example-tag"><Icon name="info" />אב-טיפוס</span></p></div>
      </div>

      {locked && <StatusContainer role="error" icon="lock_clock" title={`הכניסה בסיסמה ננעלה ל-${mins(lock!)} דקות`} live="assertive">
        {scenario === 'locked' ? <>5 ניסיונות כושלים מ-<bdi class="ltr">100.64.0.2</bdi> ב-22:31. </> : 'יותר מדי ניסיונות כושלים. '}כניסה עם מפתח גישה עדיין אפשרית. נשלחה התראה לטלגרם.</StatusContainer>}
      {err && step === 'start' && <StatusContainer role="error" live="assertive">{err}</StatusContainer>}

      {step === 'start' && <>
        <Button variant="filled" size="m" icon={passkeyBusy ? undefined : 'passkey'} onClick={() => { setPasskeyBusy(true); run(() => auth.passkey(), me => onSuccess?.(me)); }} disabled={passkeyBusy}>
          {passkeyBusy && <CircularProgress size={20} indeterminate label="" />}{passkeyBusy ? 'ממתין למפתח הגישה…' : 'כניסה עם מפתח גישה'}</Button>
        <p class="t-body-s c-variant" style={{ textAlign: 'center', marginBlockStart: '-8px' }}>Face ID, טביעת אצבע או מפתח אבטחה. בלי סיסמה.</p>
        <div class="divider-text">או</div>
        <Button variant="outlined" size="m" icon="password" onClick={() => setStep('password')} disabled={locked}>שם משתמש וסיסמה</Button>
      </>}

      {step === 'password' && <form class="stack" style={{ '--gap': '16px' } as any} onSubmit={e => { e.preventDefault(); run(() => auth.password(user, pw), () => { setErr(undefined); setStep('totp'); }); }}>
        <TextField label="שם משתמש" value={user} onInput={setUser} leadingIcon="person" autoComplete="username" dir="ltr" name="username" />
        <TextField label="סיסמה" value={pw} onInput={setPw} type={show ? 'text' : 'password'} leadingIcon="lock" autoComplete="current-password" dir="ltr" name="password"
          error={step === 'password' ? err : undefined}
          trailing={<IconButton icon={show ? 'visibility_off' : 'visibility'} label={show ? 'הסתר סיסמה' : 'הצג סיסמה'} onClick={() => setShow(!show)} />} />
        <Button variant="filled" size="m" trailingIcon="arrow_back" type="submit" disabled={busy || !user || !pw}>{busy && <CircularProgress size={20} indeterminate label="" />}המשך</Button>
        <Button variant="text" icon="passkey" onClick={() => setStep('start')}>חזרה למפתח גישה</Button>
      </form>}

      {step === 'totp' && <form class="stack" style={{ '--gap': '16px' } as any} onSubmit={e => { e.preventDefault(); run(() => auth.totp(code), me => onSuccess?.(me)); }}>
        <div class="row nowrap"><ShapeBadge role="attention" icon="dialpad" size={40} /><div class="grow"><div class="t-title-m emph">אימות דו-שלבי</div>
          <div class="t-body-m c-variant">הזן את הקוד בן 6 הספרות מאפליקציית המאמת עבור <bdi class="ltr">ben</bdi></div></div></div>
        <TextField label="קוד אימות" value={code} onInput={v => setCode(v.replace(/\D/g, '').slice(0, 6))} inputMode="numeric" autoComplete="one-time-code" dir="ltr" leadingIcon="shield_lock"
          supporting="הקוד מתחלף כל 30 שניות" error={step === 'totp' ? err : undefined} maxLength={6} />
        <Button variant="filled" size="m" type="submit" disabled={busy || code.length !== 6}>{busy && <CircularProgress size={20} indeterminate label="" />}כניסה</Button>
        <Button variant="text" onClick={() => setStep('password')}>חזרה</Button>
      </form>}

      <p class="t-body-s c-variant" style={{ textAlign: 'center' }}>החיבור מוצפן. הסשן נשמר במכשיר הזה ל-30 יום.</p>
    </div>
  </main>;
}
