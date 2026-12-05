/* M3 Expressive: tiles, media posters, switches, sliders and simple data-viz. Same tokens as components.tsx. */
import type { ComponentChildren } from 'preact';
import { Icon, ShapeBadge, type Role } from './components';
import { shapePath } from './shapes';
import { bidi } from './bidi';

const cx = (...c: (string | false | undefined | null)[]) => c.filter(Boolean).join(' ');

/** Launcher / module tile (Homarr-style grid, Google Home spacing). */
export function Tile({ icon, label, sub, role = 'info', shape, onClick, href, status, wide }: {
  icon: string; label: ComponentChildren; sub?: ComponentChildren; role?: Role; shape?: string; onClick?: () => void; href?: string;
  status?: { role: Role; text: string }; wide?: boolean }) {
  const Tag: any = href ? 'a' : 'button';
  return <Tag class={cx('tile state', wide && 'wide')} href={href} onClick={onClick} type={href ? undefined : 'button'}>
    <ShapeBadge role={role} icon={icon} shape={shape} size={48} />
    <span class="tile-txt"><span class="tile-label">{bidi(label)}</span>{sub && <span class="tile-sub">{bidi(sub)}</span>}</span>
    {status && <span class={cx('tile-status', `role-${status.role}`)}><Icon name={status.role === 'success' ? 'check_circle' : status.role === 'error' ? 'error' : 'warning'} size={16} />{bidi(status.text)}</span>}
  </Tag>;
}

/** Device tile (Google Home): whole tile fills with the primary container when on. */
export function DeviceTile({ icon, name, state, on, onToggle, level, unavailable }: {
  icon: string; name: string; state: ComponentChildren; on: boolean; onToggle?: () => void; level?: number; unavailable?: boolean }) {
  return <button type="button" class={cx('device state', on && 'on', unavailable && 'unavail')} aria-pressed={unavailable ? undefined : on} onClick={onToggle} disabled={unavailable}>
    {level != null && on && <span class="device-level" style={{ inlineSize: `${Math.round(level * 100)}%` }} aria-hidden="true" />}
    <span class="device-ic"><Icon name={icon} /></span>
    <span class="device-txt"><span class="device-name">{bidi(name)}</span><span class="device-state">{bidi(state)}</span></span>
  </button>;
}

/** Media poster placeholder: tonal container + expressive shape + title. No artwork in the prototype. */
const TONES = ['primary', 'secondary', 'tertiary'] as const;
export function Poster({ title, sub, progress, tone = 0, shape = 'cookie9', ratio = 'portrait', badge }: {
  title: string; sub?: string; progress?: number; tone?: number; shape?: string; ratio?: 'portrait' | 'landscape'; badge?: string }) {
  const t = TONES[tone % 3];
  return <figure class={cx('poster', ratio)}>
    <div class="poster-art" style={{ '--pa-bg': `var(--md-sys-color-${t}-container)`, '--pa-fg': `var(--md-sys-color-on-${t}-container)` } as any}>
      <svg viewBox="0 0 100 100" aria-hidden="true"><path d={shapePath(shape)} /></svg>
      <span class="poster-initial" aria-hidden="true">{title.trim().slice(0, 1)}</span>
      {badge && <span class="poster-badge">{badge}</span>}
      {progress != null && <span class="poster-progress" aria-hidden="true"><span style={{ inlineSize: `${progress * 100}%` }} /></span>}
    </div>
    <figcaption><span class="poster-title">{bidi(title)}</span>{sub && <span class="poster-sub">{bidi(sub)}</span>}</figcaption>
  </figure>;
}

export function Switch({ checked, onChange, label }: { checked: boolean; onChange?: (v: boolean) => void; label: string }) {
  return <button type="button" role="switch" aria-checked={checked} aria-label={label} class={cx('switch', checked && 'on')} onClick={() => onChange?.(!checked)}>
    <span class="switch-handle">{checked && <Icon name="check" size={16} />}</span></button>;
}

/** Big number + label + optional delta, the KPI building block. */
export function Stat({ label, value, unit, delta, deltaRole, sub }: { label: string; value: ComponentChildren; unit?: string; delta?: string; deltaRole?: Role; sub?: ComponentChildren }) {
  return <div class="stat">
    <span class="kpi-label">{label}</span>
    <span class="stat-val"><bdi class="big-num">{value}</bdi>{unit && <span class="stat-unit">{unit}</span>}</span>
    {(delta || sub) && <span class="stat-sub">{delta && <span class={cx('stat-delta', deltaRole && `role-${deltaRole}`)}><bdi>{delta}</bdi></span>}{bidi(sub)}</span>}
  </div>;
}

/** Labelled meter (host metrics etc.). */
export function Meter({ label, value, display, sub, role }: { label: string; value: number; display: ComponentChildren; sub?: ComponentChildren; role?: Role }) {
  return <div class={cx('meter', role && `role-${role}`)} role="group" aria-label={label}>
    <div class="meter-head"><span class="kpi-label">{label}</span>{role && role !== 'success' && <Icon name={role === 'error' ? 'error' : 'warning'} size={18} />}</div>
    <bdi class="meter-val">{display}</bdi>
    <span class="meter-bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)} aria-label={label}><span style={{ inlineSize: `${Math.min(1, value) * 100}%` }} /></span>
    {sub && <span class="meter-sub">{bidi(sub)}</span>}
  </div>;
}

/** Vertical bar chart; first item is the start edge (RTL: right). Highlight = current. */
export function BarChart({ data, label, format }: { data: { label: string; value: number; current?: boolean }[]; label: string; format: (v: number) => string }) {
  const max = Math.max(...data.map(d => d.value)) * 1.08;
  return <figure class="bars" aria-label={label}>
    {data.map(d => <div class={cx('bar', d.current && 'current')} key={d.label}>
      <span class="bar-v"><bdi>{format(d.value)}</bdi></span>
      <span class="bar-col"><span style={{ blockSize: `${(d.value / max) * 100}%` }} /></span>
      <span class="bar-l">{d.label}</span>
    </div>)}
  </figure>;
}

/** Donut with gaps between segments (M3 Expressive "gap" style). Colors from a fixed role list. */
export const SERIES = ['var(--md-sys-color-primary)', 'var(--md-sys-color-tertiary)', 'var(--md-sys-color-secondary)', 'var(--md-sys-color-warning)', 'var(--md-sys-color-success)', 'var(--md-sys-color-outline)'];
export function Donut({ segments, size = 168, children, label }: { segments: { value: number; color: string }[]; size?: number; children?: ComponentChildren; label: string }) {
  const total = segments.reduce((a, s) => a + s.value, 0); const r = 42, C = 2 * Math.PI * r, gap = 3.2;
  let acc = 0;
  return <figure class="donut" style={{ '--sz': `${size}px` } as any} role="img" aria-label={label}>
    <svg viewBox="0 0 100 100" aria-hidden="true">{segments.map((s, i) => {
      const len = (s.value / total) * C; const el = <circle key={i} cx="50" cy="50" r={r} fill="none" stroke={s.color} stroke-width="11" stroke-linecap="round"
        stroke-dasharray={`${Math.max(0.1, len - gap)} ${C}`} stroke-dashoffset={-acc} transform="rotate(-90 50 50)" />; acc += len; return el; })}</svg>
    <div class="donut-c">{children}</div>
  </figure>;
}

export function Legend({ items }: { items: { label: string; value: ComponentChildren; color: string; sub?: ComponentChildren }[] }) {
  return <ul class="legend">{items.map(i => <li key={i.label}><span class="legend-dot" style={{ background: i.color }} /><span class="grow">{bidi(i.label)}{i.sub && <span class="legend-sub">{bidi(i.sub)}</span>}</span><bdi class="num">{i.value}</bdi></li>)}</ul>;
}

/** Tiny heartbeat strip (Uptime Kuma), newest at the END edge. */
export function Beats({ beats, label }: { beats: ('ok' | 'degraded' | 'down' | 'maintenance' | 'unknown')[]; label: string }) {
  return <span class="beats" role="img" aria-label={label}>{beats.map((b, i) => <span key={i} class={`beat b-${b}`} />)}</span>;
}
