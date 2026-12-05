/** M3 Expressive component set. Screens must use only these (plus layout divs). */
import { createContext, Fragment, type ComponentChildren, type JSX } from 'preact';
import { createPortal } from 'preact/compat';
import { useRef, useEffect, useId, useState, useContext, useLayoutEffect } from 'preact/hooks';
import { ICONS, MIRROR } from './icons';
import { shapePath, SEVERITY_SHAPE, ensureLoadingKeyframes } from './shapes';
import { bidi } from './bidi';
import { useFocusTrap } from './focus';

type Kids = { children?: ComponentChildren };
const cx = (...a: (string | false | undefined | null)[]) => a.filter(Boolean).join(' ');

/* ---------------- Icon ---------------- */
export function Icon({ name, size, label, class: c }: { name: string; size?: number; label?: string; class?: string }) {
  return <span class={cx('md-icon', MIRROR.has(name) && 'mirror', c)} style={size ? { '--icon-size': `${size}px` } as any : undefined}
    role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true} dangerouslySetInnerHTML={{ __html: ICONS[name] ?? ICONS.help }} />;
}

/* ---------------- Buttons ---------------- */
export type ButtonVariant = 'filled' | 'tonal' | 'outlined' | 'text' | 'elevated';
type BtnProps = Omit<JSX.IntrinsicElements['button'], 'icon' | 'size'> & { variant?: ButtonVariant; size?: 'xs' | 's' | 'm'; icon?: string; square?: boolean; danger?: boolean; trailingIcon?: string };
export function Button({ variant = 'filled', size = 's', icon, trailingIcon, square, danger, class: c, children, ...rest }: BtnProps & Kids) {
  return <button type="button" class={cx('btn state', variant, size, square && 'sq', danger && 'danger', c as string)} {...rest}>
    {icon && <Icon name={icon} />}{bidi(children)}{trailingIcon && <Icon name={trailingIcon} />}</button>;
}
export function IconButton({ icon, label, variant = 'standard', size = 's', class: c, ...rest }: Omit<JSX.IntrinsicElements['button'], 'icon' | 'size'> & { icon: string; label: string; variant?: 'standard' | ButtonVariant; size?: 's' | 'm' }) {
  return <button type="button" class={cx('btn icon-btn state', variant, size, c as string)} aria-label={label} title={label} {...rest}><Icon name={icon} /></button>;
}
export function ButtonGroup({ children, connected, full, label }: Kids & { connected?: boolean; full?: boolean; label?: string }) {
  return <div class={cx('btn-group', connected && 'connected', full && 'full')} role="group" aria-label={label}>{children}</div>;
}
export function Fab({ icon, label, extended, variant, onClick, flat }: { icon: string; label: string; extended?: boolean; variant?: 'tonal'; onClick?: () => void; flat?: boolean }) {
  return <button type="button" class={cx('fab state', variant, flat && 'flat')} aria-label={extended ? undefined : label} title={label} onClick={onClick}>
    <Icon name={icon} />{extended && <span>{bidi(label)}</span>}</button>;
}

/* ---------------- Chips ---------------- */
export function Chip({ kind = 'assist', icon, selected, children, onClick, state, label }: Kids & { kind?: 'assist' | 'filter' | 'suggestion' | 'tool'; icon?: string; selected?: boolean; onClick?: () => void; state?: 'running' | 'done' | 'failed'; label?: string }) {
  const Tag: any = onClick ? 'button' : 'span';
  return <Tag type={onClick ? 'button' : undefined} class={cx('chip', onClick && 'state', kind === 'suggestion' && 'suggestion', kind === 'tool' && 'tool', state, selected && 'selected', !onClick && 'static')}
    aria-pressed={kind === 'filter' ? !!selected : undefined} onClick={onClick} aria-label={label}>
    {state === 'running' ? <CircularProgress size={16} indeterminate label="" /> : icon && <Icon name={kind === 'filter' && selected ? 'check' : icon} />}
    {bidi(children)}</Tag>;
}

/* ---------------- Segmented button ---------------- */
export function Segmented<T extends string>({ options, value, onChange, label }: { options: { value: T; label: string; icon?: string }[]; value: T; onChange: (v: T) => void; label: string }) {
  return <div class="seg" role="group" aria-label={label}>
    {options.map(o => <button key={o.value} type="button" class="state" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
      {o.value === value ? <Icon name="check" /> : o.icon && <Icon name={o.icon} />}{bidi(o.label)}</button>)}</div>;
}

/* ---------------- Cards & lists ---------------- */
export function Card({ variant = 'filled', xl, children, class: c, as = 'div', ...rest }: Kids & { variant?: 'filled' | 'elevated' | 'outlined'; xl?: boolean; class?: string; as?: any } & JSX.IntrinsicElements['div']) {
  const Tag = as;
  return <Tag class={cx('card', variant, xl && 'xl', c)} {...rest}>{children}</Tag>;
}
export function List({ children, segmented, label }: Kids & { segmented?: boolean; label?: string }) {
  return <ul class={cx('list', segmented && 'segmented')} role="list" aria-label={label}>{children}</ul>;
}
export function ListItem({ leading, headline, supporting, trailing, onClick, current, href, action, tooltip }: { leading?: ComponentChildren; headline: ComponentChildren; supporting?: ComponentChildren; trailing?: ComponentChildren; onClick?: () => void; current?: boolean; href?: string; action?: ComponentChildren; tooltip?: string }) {
  const Tag: any = href ? 'a' : onClick ? 'button' : 'div';
  return <li class={action ? 'li-has-action' : undefined}><Tag class={cx('li', (onClick || href) && 'state')} title={tooltip} onClick={onClick} href={href} aria-current={current ? 'true' : undefined} type={Tag === 'button' ? 'button' : undefined}>
    {leading}<span class="li-body"><span class="li-head">{bidi(headline)}</span>{supporting && <span class="li-sup">{bidi(supporting)}</span>}</span>
    {trailing != null && <span class="li-trail">{trailing}</span>}</Tag>{action && <span class="li-action">{action}</span>}</li>;
}

/* ---------------- Status (role + shape + icon + text) ---------------- */
export type Role = 'success' | 'warning' | 'error' | 'info' | 'neutral' | 'attention';
export const ROLE_ICON: Record<Role, string> = { success: 'check_circle', warning: 'warning', error: 'error', info: 'info', neutral: 'help', attention: 'shield_lock' };
export function ShapeBadge({ role, icon, size = 40, shape, spin, label }: { role: Role; icon?: string; size?: number; shape?: string; spin?: boolean; label?: string }) {
  return <span class={cx('shape-badge', `role-${role}`, spin && 'spin')} style={{ '--sz': `${size}px` } as any} role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
    <svg class="shape" viewBox="0 0 100 100" aria-hidden="true"><path d={shapePath(shape ?? SEVERITY_SHAPE[role])} /></svg>
    <Icon name={icon ?? ROLE_ICON[role]} /></span>;
}
export function StatusContainer({ role, title, children, icon, action, live }: Kids & { role: Role; title?: ComponentChildren; icon?: string; action?: ComponentChildren; live?: 'polite' | 'assertive' }) {
  return <div class={cx('status', `role-${role}`)} role={live === 'assertive' ? 'alert' : live ? 'status' : undefined}>
    <Icon name={icon ?? ROLE_ICON[role]} /><div class="status-body">{title && <div class="status-title">{bidi(title)}</div>}{children && <div class="status-text">{bidi(children)}</div>}</div>{action}</div>;
}

/* ---------------- Progress (Expressive wavy) ---------------- */
function wave(x0: number, x1: number, amp: number, len: number, y: number) {
  let d = `M${x0} ${y}`;
  for (let x = x0; x <= x1; x += 1) d += `L${x} ${(y + amp * Math.sin(((x - x0) / len) * 2 * Math.PI)).toFixed(2)}`;
  return d;
}
export function LinearProgress({ value, indeterminate, label, wavy = true }: { value?: number; indeterminate?: boolean; label: string; wavy?: boolean }) {
  const W = 300, gap = 6, v = Math.max(0, Math.min(1, value ?? 0));
  return <svg class={cx('lp', indeterminate && 'indeterminate')} viewBox={`0 0 ${W} 10`} preserveAspectRatio="none" role="progressbar" aria-label={label}
    aria-valuemin={indeterminate ? undefined : 0} aria-valuemax={indeterminate ? undefined : 100} aria-valuenow={indeterminate ? undefined : Math.round(v * 100)}>
    {indeterminate
      ? <path class="wave" d={wave(0, W + 48, wavy ? 3 : 0, 24, 5)} fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" />
      : <>
        <path class="track" d={`M${W * v + gap} 5L${W} 5`} fill="none" stroke-width="4" stroke-linecap="round" />
        <path d={wavy ? wave(2, W * v, 3, 24, 5) : `M2 5L${W * v} 5`} fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" />
      </>}
  </svg>;
}
export function CircularProgress({ value, indeterminate, size = 48, label, wavy, children, role }: Kids & { value?: number; indeterminate?: boolean; size?: number; label: string; wavy?: boolean; role?: Role }) {
  const v = Math.max(0, Math.min(1, value ?? 0.3)), R = 40, sw = size <= 20 ? 10 : 7;
  let arc = '';
  const steps = Math.max(2, Math.round(240 * v));
  for (let i = 0; i <= steps; i++) {
    const t = -Math.PI / 2 + (i / 240) * 2 * Math.PI * (indeterminate ? 1 : 1);
    const r = R + (wavy ? 2.6 * Math.sin(t * 12) : 0);
    arc += (i ? 'L' : 'M') + (50 + r * Math.cos(t)).toFixed(2) + ' ' + (50 + r * Math.sin(t)).toFixed(2);
  }
  const ang = 2 * Math.PI * v + 0.25;
  const track = indeterminate ? '' : `M${(50 + R * Math.cos(-Math.PI / 2 + ang)).toFixed(2)} ${(50 + R * Math.sin(-Math.PI / 2 + ang)).toFixed(2)} A${R} ${R} 0 ${v < 0.5 ? 1 : 0} 1 ${(50 + R * Math.cos(-Math.PI / 2 - 0.25)).toFixed(2)} ${(50 + R * Math.sin(-Math.PI / 2 - 0.25)).toFixed(2)}`;
  return <span style={{ position: 'relative', display: 'inline-grid', placeItems: 'center', inlineSize: size, blockSize: size, flex: 'none' }} class={role ? `role-${role}` : undefined}>
    <svg class={cx('cp', indeterminate && 'indeterminate')} viewBox="0 0 100 100" width={size} height={size} role={label ? 'progressbar' : undefined} aria-label={label || undefined}
      aria-hidden={label ? undefined : true} aria-valuenow={indeterminate || !label ? undefined : Math.round(v * 100)} aria-valuemin={label ? 0 : undefined} aria-valuemax={label ? 100 : undefined}
      style={role ? { color: 'var(--sc-accent)' } : undefined}>
      {!indeterminate && v < 0.97 && <path class="track" d={track} fill="none" stroke-width={sw} stroke-linecap="round" />}
      <path d={indeterminate ? arc.split('L').slice(0, 70).join('L') : arc} fill="none" stroke="currentColor" stroke-width={sw} stroke-linecap="round" />
    </svg>
    {children && <span style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center' }}>{children}</span>}
  </span>;
}
export function LoadingIndicator({ size = 48, contained, label = 'טוען' }: { size?: number; contained?: boolean; label?: string }) {
  useEffect(ensureLoadingKeyframes, []);
  return <span class={cx('loading-ind', contained && 'contained')} style={{ '--sz': `${size}px` } as any} role="progressbar" aria-label={label}>
    <svg viewBox="0 0 100 100" aria-hidden="true"><path d={shapePath('cookie9')} /></svg></span>;
}

/* ---------------- Text field ---------------- */
export function TextField({ label, value, onInput, type = 'text', error, supporting, leadingIcon, trailing, autoComplete, inputMode, dir, disabled, maxLength, id: idProp, name }: {
  label: string; value: string; onInput: (v: string) => void; type?: any; error?: string; supporting?: string; leadingIcon?: string; trailing?: ComponentChildren;
  autoComplete?: string; inputMode?: any; dir?: 'ltr' | 'rtl' | 'auto'; disabled?: boolean; maxLength?: number; id?: string; name?: string }) {
  const id = idProp ?? useId();
  const sup = error ?? supporting;
  return <div class={cx('tf', error && 'error', leadingIcon && 'with-lead', disabled && 'disabled')}>
    <div class="tf-box">{leadingIcon && <Icon name={leadingIcon} />}
      <input id={id} name={name} value={value} type={type} onInput={e => onInput((e.target as HTMLInputElement).value)} autoComplete={autoComplete} inputMode={inputMode}
        dir={dir} disabled={disabled} maxLength={maxLength} aria-invalid={error ? true : undefined} aria-describedby={sup ? id + '-sup' : undefined} />
      <label for={id}>{label}</label>{trailing}</div>
    {sup && <div class="tf-sup" id={id + '-sup'}>{error && <Icon name="error" size={14} />}{sup}</div>}
  </div>;
}

/* ---------------- Dialog / sheet / snackbar ---------------- */
export function Dialog({ title, children, actions, onClose, icon }: Kids & { title: string; actions?: ComponentChildren; onClose: () => void; icon?: string }) {
  const ref = useRef<HTMLDivElement>(null); const id = useId(); useFocusTrap(ref, onClose);
  return <><div class="scrim" onClick={onClose} aria-hidden="true" /><div ref={ref} class="dialog" role="dialog" aria-modal="true" aria-labelledby={id + '-t'} aria-describedby={id + '-d'}>
    {icon && <Icon name={icon} size={24} />}<h2 id={id + '-t'}>{bidi(title)}</h2><div id={id + '-d'} class="t-body-m c-variant">{bidi(children)}</div>{actions && <div class="actions">{actions}</div>}</div></>;
}
/** M3 menu (popover list). Opens anchored to `anchor`; ↑/↓/Home/End move, Esc/outside click closes and returns focus. */
export type MenuItemDef = { id: string; label: string; icon: string; danger?: boolean; sep?: boolean; onSelect: () => void };   // sep: divider before the item
export function Menu({ items, anchor, onClose, label }: { items: MenuItemDef[]; anchor: HTMLElement | null; onClose: () => void; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current, r = anchor?.getBoundingClientRect(); if (!el) return;
    if (r) { el.style.insetBlockStart = `${Math.round(r.bottom + 4)}px`;
      const rtl = getComputedStyle(document.documentElement).direction === 'rtl';
      if (rtl) el.style.left = `${Math.max(8, Math.min(Math.round(r.left), innerWidth - el.offsetWidth - 8))}px`; else el.style.right = `${Math.max(8, Math.round(innerWidth - r.right))}px`;
      // not enough room below (row near the bottom of the list / sheet): open upwards
      if (r.bottom + 4 + el.offsetHeight > innerHeight - 8) el.style.insetBlockStart = `${Math.max(8, Math.round(r.top - 4 - el.offsetHeight))}px`; }
    el.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, []);
  // closing returns focus to the ⋮ button, unless an item already moved it on (e.g. into a dialog it opened)
  useEffect(() => () => { const f = document.activeElement; if (!f || f === document.body || !f.isConnected) anchor?.focus(); }, []);
  const onKey = (e: KeyboardEvent) => {
    const its = [...(ref.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])]; const i = its.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); anchor?.focus(); onClose(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); its[(i + 1) % its.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); its[(i - 1 + its.length) % its.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); its[0]?.focus(); } else if (e.key === 'End') { e.preventDefault(); its[its.length - 1]?.focus(); }
  };
  return createPortal(<><div class="scrim transparent" onClick={onClose} aria-hidden="true" />
    <div ref={ref} class="menu" role="menu" aria-label={label} onKeyDown={onKey}>
      {items.map(it => <Fragment key={it.id}>{it.sep && <div class="menu-sep" role="separator" />}<button type="button" role="menuitem" tabIndex={-1} class={cx('menu-item state', it.danger && 'danger')} data-item={it.id}
        onClick={() => { anchor?.focus(); onClose(); setTimeout(it.onSelect, 0); }}><Icon name={it.icon} size={22} /><span>{it.label}</span></button></Fragment>)}
    </div></>, document.body);
}
/** Text banner at the top of a screen whose data is not real yet (live kit: every tab except Hermes). */
export const DemoContext = createContext(false);
export function DemoBanner() {
  return <div class="demo-banner" role="note"><Icon name="info" size={20} /><span><strong>מסך לדוגמה — עוד לא מחובר לנתונים אמיתיים.</strong> <span class="c-variant">המספרים כאן מומצאים. רק הצ׳אט עם בבא בוט ומסך המצב מחוברים לבית.</span></span></div>;
}
export function BottomSheet({ label, children, onClose, class: c }: Kids & { label: string; onClose: () => void; class?: string }) {
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, onClose);
  return <><div class="scrim" onClick={onClose} aria-hidden="true" /><div ref={ref} class={cx('sheet', c)} role="dialog" aria-modal="true" aria-label={label}>
    <div class="sheet-handle" aria-hidden="true" /><IconButton icon="close" label="סגור" class="sheet-close" onClick={onClose} />{children}</div></>;
}
export function Snackbar({ text, action, onAction }: { text: string; action?: string; onAction?: () => void }) {
  return <div class="snackbar" role="status" aria-live="polite"><span>{bidi(text)}</span>{action && <Button variant="text" onClick={onAction}>{action}</Button>}</div>;
}

/* ---------------- App shell ---------------- */
export type NavDest = { id: string; label: string; icon: string; badge?: number | boolean; mobile?: boolean; demo?: boolean };
function NavItem({ d, current, onNav, tip }: { d: NavDest; current: boolean; onNav: (id: string) => void; tip?: boolean }) {
  const extra = d.badge ? (typeof d.badge === 'number' ? ` (${d.badge} ממתינים)` : ' (דורש תשומת לב)') : '';
  return <a href={`#${d.id}`} class="nav-item" aria-current={current ? 'page' : undefined} aria-label={d.label + extra} data-dest={d.id}
    onClick={e => { e.preventDefault(); onNav(d.id); }}>
    <span class="nav-ind state"><span class="nav-icon"><Icon name={current && ICONS[d.icon + '_fill'] ? d.icon + '_fill' : d.icon} />
      {d.badge ? <span class={cx('nav-badge', typeof d.badge === 'number' && 'count')} aria-hidden="true">{typeof d.badge === 'number' ? (d.badge > 999 ? '999+' : d.badge) : ''}</span> : null}</span></span>
    <span class="nav-label" aria-hidden="true">{d.label}</span>
    {d.demo && <span class="nav-demo" aria-hidden="true">דוגמה</span>}
    {d.badge && typeof d.badge === 'number' ? <span class="nav-count num" aria-hidden="true">{d.badge > 999 ? '999+' : d.badge}</span> : null}
    {tip && <span class="nav-tip" role="tooltip" aria-hidden="true">{d.label}</span>}</a>;
}
const EXP_KEY = 'm3-nav-expanded';
/** ↑/↓ (and Home/End) move between the rail's destinations; Tab still walks toggle → FAB → items. */
function railKeys(e: KeyboardEvent) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
  const items = Array.from((e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('.nav-item'));
  const i = items.indexOf(document.activeElement as HTMLElement); if (i < 0) return;
  e.preventDefault();
  const n = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 : (i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
  items[n].focus();
}
/** Rail package (Ben 19:49 IL): ≥840 px a right-side (RTL) navigation rail, collapsed = icons only (tooltips + aria-labels),
 *  the toggle at its top expands it in-layout to icons + names; remembered in localStorage. No hamburger, no modal drawer.
 *  <840 px: an M3 navigation bar at the bottom with every destination (icons + short labels). */
export function AppShell({ dests, current, onNav, fab, children }: Kids & { dests: NavDest[]; current: string; onNav: (id: string) => void; fab?: ComponentChildren }) {
  const mob = dests.filter(d => d.mobile);
  const [expanded, setExpanded] = useState(() => { try { return localStorage.getItem(EXP_KEY) === '1'; } catch { return false; } });
  const toggle = () => { const n = !expanded; setExpanded(n); try { localStorage.setItem(EXP_KEY, n ? '1' : '0'); } catch { /* */ } };
  return <div class={cx('shell', expanded && 'nav-expanded')}>
    <nav id="nav-rail" class={cx('rail', expanded && 'expanded')} aria-label="ניווט ראשי" onKeyDown={railKeys as any}>
      <div class="rail-head"><IconButton class="rail-toggle" icon={expanded ? 'right_panel_close' : 'right_panel_open'} label={expanded ? 'הסתר את שמות המסכים' : 'הצג את שמות המסכים'}
        title={expanded ? 'הסתר את שמות המסכים' : 'הצג את שמות המסכים'} aria-expanded={expanded} aria-controls="nav-rail" onClick={toggle} />
        {expanded && <span class="t-title-s">הבית של בן</span>}</div>
      {fab}{dests.map(d => <NavItem key={d.id} d={d} current={d.id === current} onNav={onNav} tip={!expanded} />)}
      {expanded && dests.some(d => d.demo) && <p class="drawer-foot t-body-s c-variant">«דוגמה» = מסך עם נתונים מומצאים, עוד לא מחובר.</p>}</nav>
    <div class="shell-main">{children}
      <nav class={cx('navbar', mob.length >= 7 && 'dense')} style={{ '--n': mob.length } as any} aria-label="ניווט ראשי">{mob.map(d => <NavItem key={d.id} d={d} current={d.id === current} onNav={onNav} />)}</nav>
    </div></div>;
}
export function TopAppBar({ title, subtitle, leading, actions, progress }: { title: ComponentChildren; subtitle?: ComponentChildren; leading?: ComponentChildren; actions?: ComponentChildren; progress?: ComponentChildren }) {
  const demo = useContext(DemoContext);
  return <><header class="topbar">{leading}<div class="topbar-title"><h1>{bidi(title)}</h1>{subtitle && <p>{bidi(subtitle)}</p>}</div>{actions}{progress}</header>
    {demo && <DemoBanner />}</>;
}
