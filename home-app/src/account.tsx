/** settings-r1 v2 (Ben, 1 Nov 16:56 IL): the account avatar at the END of every top app bar (= the physical left in RTL), replacing the
 *  light/dark button. Tap = an anchored M3 menu, DATA-DRIVEN (ACCOUNT_ITEMS: item | toggle | separator, each with a visibility predicate):
 *    «מראה» (r3, Ben 22:32: sun/moon segmented switch, role=switch, checked = dark; untouched = follows the phone) · «התראות» (push-r1: M3 switch, only
 *    when this browser can push AND the home server has push on; shopping-list adds) · «התקנת האפליקציה» (only when installing is possible; iOS opens the instruction sheet) · — · התנתקות.
 *  Picture: no existing API exposes one (/api/v1/health user = name only, /auth/me = no picture) and the live CSP img-src is 'self' data: blob:
 *  (lh3.googleusercontent.com would be blocked) -> the initial on a colour derived from the name. `picture` (harness ?avatar= only) keeps an
 *  <img> + onError fallback to the initial for a later round. Text is JSX text only (no innerHTML). */
import { createPortal } from 'preact/compat';
import { Fragment } from 'preact';
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import { BottomSheet, Button, Dialog, Icon } from './ds';
import { useInstall } from './pwa';
import { createAuth } from './auth';
import { ApiError } from './api/client';
import { isLive, MOCK_BUILD } from './mode';
import { useUserName } from './api/user';
import { pushBeforeLogout, usePush, type PushCtl } from './push';
import { shabbatEnabled } from './api/shabbat';
import { openTemplateEditor } from './shabbat/bus';
import './ds/account.css';

const cx = (...a: (string | false | undefined | null)[]) => a.filter(Boolean).join(' ');

/* ---------------- avatar ---------------- */
/** Stable hue from the name (FNV-1a over UTF-16 units). Pure (tested). */
export function avatarHue(name: string): number { let h = 0x811c9dc5; for (let i = 0; i < name.length; i++) { h ^= name.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; } return h % 360; }
/** First grapheme-ish code point of the name, upper-cased ('' = no name -> the person glyph). Pure (tested). */
export function avatarInitial(name: string): string { const c = Array.from(name.trim())[0] ?? ''; return /[\p{L}\p{N}]/u.test(c) ? c.toLocaleUpperCase() : ''; }

export function Avatar({ name, picture, size = 32 }: { name: string; picture?: string; size?: number }) {
  const [bad, setBad] = useState<string | null>(null); const broken = !!picture && bad === picture;   // per-URL: an early error event can't be reset by an effect
  const ini = avatarInitial(name);
  return <span class={cx('acct-av', !ini && 'anon')} style={{ '--av-h': avatarHue(name), '--av-size': `${size}px` } as any} aria-hidden="true" data-av={picture && !broken ? 'picture' : ini ? 'initial' : 'anon'}>
    {picture && !broken ? <img src={picture} alt="" referrerpolicy="no-referrer" onError={() => setBad(picture)} /> : ini ? <span class="acct-ini">{ini}</span> : <Icon name="person" size={Math.round(size * 0.66)} />}
  </span>;
}

/* ---------------- data-driven menu ---------------- */
export interface AccountCtx {
  /** dark = what is on screen now (nothing stored / 'auto': the live system state) */
  dark: boolean; setDark: (v: boolean) => void; canLogout: boolean;
  install: ReturnType<typeof useInstall>; openIos: () => void; askLogout: () => void;
  push?: PushCtl;   // push-r1
  shabbat?: boolean;   // hidur r2: /health features.shabbat (harness: on) → «מטלות שישי · עריכת התבנית»
}
type Vis = { id: string; visible?: (c: AccountCtx) => boolean };
export type AccountItem =
  | Vis & { type: 'item'; label: string; icon: string; danger?: boolean; onSelect: (c: AccountCtx) => void }
  | Vis & { type: 'toggle'; label: string; ariaLabel?: string; checked: (c: AccountCtx) => boolean; onToggle: (v: boolean, c: AccountCtx) => void }   // sun/moon switch row (role=switch)
  | Vis & { type: 'switch'; label: string; ariaLabel?: string; checked: (c: AccountCtx) => boolean; onToggle: (v: boolean, c: AccountCtx) => void;
      busy?: (c: AccountCtx) => boolean; disabled?: (c: AccountCtx) => boolean; line?: (c: AccountCtx) => string; note?: (c: AccountCtx) => string }
      // push-r1: M3 switch row (role=switch). r1.1: + disabled (aria-disabled, no-op tap), a permanent status line, and a changing error note (role=status)
  | Vis & { type: 'separator' };

/** The menu, in Ben's order. Add an entry here to add a menu row. */
export const ACCOUNT_ITEMS: AccountItem[] = [
  { type: 'toggle', id: 'theme', label: 'מראה', ariaLabel: 'מראה כהה', checked: c => c.dark, onToggle: (v, c) => c.setDark(v) },
  { type: 'switch', id: 'push', label: 'התראות', ariaLabel: 'התראות על פריטים חדשים ברשימת הקניות', visible: c => !!c.push?.available,
    checked: c => !!c.push?.shown, busy: c => !!c.push?.busy, disabled: c => !!c.push?.blocked, line: c => c.push?.line ?? '', note: c => c.push?.note ?? '',
    onToggle: (v, c) => c.push?.toggle(v) },
  { type: 'item', id: 'shabbat-template', label: 'מטלות שישי · עריכת התבנית', icon: 'edit_note', visible: c => c.shabbat === true, onSelect: () => openTemplateEditor() },
  { type: 'item', id: 'install', label: 'התקנת האפליקציה', icon: 'install_mobile', visible: c => c.install.canPrompt || !!c.install.iosAdd,
    onSelect: c => { if (c.install.canPrompt) void c.install.install(); else c.openIos(); } },
  { type: 'separator', id: 'sep-account', visible: c => c.canLogout },
  { type: 'item', id: 'logout', label: 'התנתקות', icon: 'logout', danger: true, visible: c => c.canLogout, onSelect: c => c.askLogout() },
];
export const visibleItems = (items: AccountItem[], c: AccountCtx) => items.filter(i => !i.visible || i.visible(c));

const FOCUS = '[role="menuitem"],[role="switch"]';
function AccountMenu({ items, ctx, anchor, onClose, title, sub }: { items: AccountItem[]; ctx: AccountCtx; anchor: HTMLElement | null; onClose: () => void; title: string; sub: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const close = () => { anchor?.focus(); onClose(); };
  useLayoutEffect(() => {   // same anchoring as ds Menu: below the button, clamped to the viewport, upwards when there is no room
    const el = ref.current, r = anchor?.getBoundingClientRect(); if (!el || !r) return;
    el.style.insetBlockStart = `${Math.round(r.bottom + 4)}px`;
    el.style.left = `${Math.max(8, Math.min(Math.round(r.left), innerWidth - el.offsetWidth - 8))}px`;
    if (r.bottom + 4 + el.offsetHeight > innerHeight - 8) el.style.insetBlockStart = `${Math.max(8, Math.round(r.top - 4 - el.offsetHeight))}px`;
    el.querySelector<HTMLElement>(FOCUS)?.focus();
  }, []);
  const onKey = (e: KeyboardEvent) => {   // ↑/↓/Home/End = rows; Space/Enter = the native <button> click (switch / checkbox toggle, item select)
    const rows = [...(ref.current?.querySelectorAll<HTMLElement>(FOCUS) ?? [])]; const ri = rows.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); rows[(ri + 1) % rows.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); rows[(ri - 1 + rows.length) % rows.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); rows[0]?.focus(); } else if (e.key === 'End') { e.preventDefault(); rows[rows.length - 1]?.focus(); }
  };
  const vis = visibleItems(items, ctx);
  return createPortal(<><div class="scrim transparent" onClick={close} aria-hidden="true" />
    <div ref={ref} class="menu acct-menu" role="menu" aria-label={title ? `חשבון: ${title}` : 'חשבון'} onKeyDown={onKey} data-menu="account">
      <div class="acct-head" aria-hidden="true"><span class="acct-name">{title || 'חשבון'}</span><span class="acct-sub">{sub}</span></div>
      {vis.map(it => <Fragment key={it.id}>
        {it.type === 'separator' ? <div class="menu-sep" role="separator" data-item={it.id} />
        : it.type === 'toggle' ? (() => { const on = it.checked(ctx); return <button type="button" role="switch" aria-checked={on} tabIndex={-1} class={cx('acct-sw-row state', on && 'on')}
            data-item={it.id} aria-label={it.ariaLabel ?? it.label} onClick={() => it.onToggle(!on, ctx)}>
            <span class="acct-sw-l" aria-hidden="true">{it.label}</span><SunMoon dark={on} /></button>; })()
        : it.type === 'switch' ? (() => { const on = it.checked(ctx), busy = !!it.busy?.(ctx), dis = !!it.disabled?.(ctx), line = it.line?.(ctx) ?? '', note = it.note?.(ctx) ?? '';
            const ids = [line && `acct-note-${it.id}`, note && `acct-err-${it.id}`].filter(Boolean).join(' '); return <>
            <button type="button" role="switch" aria-checked={on} aria-busy={busy || undefined} aria-disabled={dis || undefined} tabIndex={-1}
              class={cx('acct-sw-row', !dis && 'state', on && 'on')} data-item={it.id} aria-label={it.ariaLabel ?? it.label} aria-describedby={ids || undefined}
              onClick={() => { if (!busy && !dis) it.onToggle(!on, ctx); }}>
              <span class="acct-sw-l" aria-hidden="true">{it.label}</span>
              <span class="m3-switch" aria-hidden="true"><span class="m3-switch-thumb">{on && <Icon name="check" size={16} />}</span></span></button>
            {line && <span class="acct-sw-note" id={`acct-note-${it.id}`} data-note={it.id}>{line}</span>}
            <span class="acct-sw-note acct-sw-err" id={`acct-err-${it.id}`} role="status" data-note-err={it.id}>{note}</span></>; })()
        : <button type="button" role="menuitem" tabIndex={-1} class={cx('menu-item state', it.danger && 'danger')} data-item={it.id}
            onClick={() => { close(); setTimeout(() => it.onSelect(ctx), 0); }}><Icon name={it.icon} size={22} /><span>{it.label}</span></button>}
      </Fragment>)}
    </div></>, document.body);
}

/** r3 (Ben 22:32, ben-sun-moon-ref.jpg): a pill with a sun (start) and a moon (end) and a primary circle that slides under the selected one.
 *  Inline SVG only (no asset, no font, no CSP change). Decorative: the row button carries role=switch + the name. */
function SunMoon({ dark }: { dark: boolean }) {
  return <span class={cx('sunmoon', dark && 'dark')} aria-hidden="true" data-sm={dark ? 'dark' : 'light'}>
    <span class="sm-knob" />
    <span class={cx('sm-ic sm-sun', !dark && 'sel')}><svg viewBox="0 0 24 24" width="20" height="20" focusable="false"><circle cx="12" cy="12" r="4" fill="currentColor" />
      <g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4" /></g></svg></span>
    <span class={cx('sm-ic sm-moon', dark && 'sel')}><svg viewBox="0 0 24 24" width="20" height="20" focusable="false"><path fill="currentColor" d="M20.2 14.6A8.5 8.5 0 0 1 9.4 3.8a8.5 8.5 0 1 0 10.8 10.8z" /></svg></span>
  </span>;
}

/* ---------------- the control (one per top app bar) ---------------- */
export function AccountControl({ dark, setDark, canLogout, via, items = ACCOUNT_ITEMS }: { dark: boolean; setDark: (v: boolean) => void; canLogout: boolean; via?: string; items?: AccountItem[] }) {
  const name = useUserName(); const install = useInstall();
  const picture = MOCK_BUILD ? new URLSearchParams(location.search).get('avatar') ?? undefined : undefined;   // live: no API exposes one (see top)
  const btn = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false); const [ios, setIos] = useState(false); const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false); const [err, setErr] = useState('');
  const push = usePush(open);
  const [shabbat, setShabbat] = useState(false); useEffect(() => { let a = true; shabbatEnabled().then(v => { if (a) setShabbat(v); }); return () => { a = false; }; }, []);   // push-r1: opening the menu pre-fetches the VAPID key (so the tap's first await is the permission prompt)
  const ctx: AccountCtx = { dark, setDark, canLogout, install, openIos: () => setIos(true), askLogout: () => { setErr(''); setAsk(true); }, push, shabbat };
  const done = () => { if (isLive()) location.replace('/auth/login?m=out'); else { setAsk(false); location.hash = 'login'; } };
  const logout = async () => {
    setBusy(true); setErr('');
    try { await pushBeforeLogout(); await createAuth().logout(); done(); }   // push-r1: this device stops getting the list first
    catch (e) {
      if (e instanceof ApiError && e.status === 401) return done();   // the session had already ended = the goal is reached
      setErr(e instanceof ApiError && e.status === 0 ? 'אין חיבור לשרת הבית. בודקים את החיבור ומנסים שוב.' : 'ההתנתקות לא הצליחה. מנסים שוב בעוד רגע.');
    } finally { setBusy(false); }
  };
  const sub = !isLive() ? 'נתוני דוגמה' : via === 'public' ? 'מחובר עם Google' : 'רשת הבית';
  return <>
    <button ref={btn} type="button" class="btn icon-btn state acct-btn" aria-label={name ? `חשבון: ${name}` : 'חשבון'} title={name || 'חשבון'}
      aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(o => !o)}><Avatar name={name} picture={picture} /></button>
    {open && <AccountMenu items={items} ctx={ctx} anchor={btn.current} onClose={() => setOpen(false)} title={name} sub={sub} />}
    {ios && createPortal(<BottomSheet label="התקנת האפליקציה באייפון" onClose={() => setIos(false)} class="acct-ios">
      <h2 class="acct-ios-t">התקנת האפליקציה באייפון</h2>
      <ol class="pwa-ios-steps" data-ios={install.iosAdd ?? ''}>
        <li><span class="pwa-step-txt">{install.iosAdd === 'chrome' ? <>מקישים על <b>שיתוף</b> בשורת הכתובת של כרום, למעלה</> : <>מקישים על <b>שיתוף</b> בסרגל של ספארי, למטה</>}</span>
          <span class="pwa-step-ic"><Icon name="ios_share" label="סמל השיתוף" /></span></li>
        <li><span class="pwa-step-txt">גוללים ובוחרים <b>«הוספה למסך הבית»</b></span><span class="pwa-step-ic"><Icon name="add_box" label="סמל ההוספה למסך הבית" /></span></li>
        <li><span class="pwa-step-txt">מקישים <b>«הוסף»</b> ופותחים את <b>הבית</b> מהמסך הראשי</span><span class="pwa-step-ic"><Icon name="home" /></span></li>
      </ol>
      <p class="acct-hint">באפליקציה המותקנת צריך להתחבר עם Google פעם אחת.</p>
    </BottomSheet>, document.body)}
    {ask && createPortal(<div class="acct-logout"><Dialog title="להתנתק מהחשבון?" icon="logout" onClose={() => !busy && setAsk(false)} actions={<>
        <Button variant="text" class="acct-out-no" disabled={busy} onClick={() => setAsk(false)}>ביטול</Button>
        <Button variant="text" class="acct-out-yes danger-text" disabled={busy} aria-busy={busy} onClick={logout}>{busy ? 'מתנתקים…' : 'התנתקות'}</Button></>}>
      <span>בפעם הבאה במכשיר הזה צריך להתחבר שוב עם Google.</span>
      {err && <span class="acct-err" role="alert"><Icon name="error" size={18} /><span>{err}</span></span>}
    </Dialog></div>, document.body)}
  </>;
}
