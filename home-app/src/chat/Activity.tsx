/**
 * Live activity of a Hermes run: reasoning summaries, tool calls, phases.
 * Running → one line with the current step above the forming answer (expandable to the full timeline).
 * Finished → collapses to a one-line summary ("חשב 6 שנ׳ · 3 כלים") that expands on demand.
 * Status is never colour-only: each step has a distinct glyph (spinner / check / error) AND a word.
 */
import { useEffect, useId, useRef, useState } from 'preact/hooks';
import { CircularProgress, Icon, bidi } from '../ds';
import type { Activity, ActivityStep, Approval } from './types';
import { activitySeconds } from './runActivity';

const KIND_ICON = (s: ActivityStep) => s.kind === 'reasoning' ? 'psychology' : s.kind === 'phase' ? 'pending'
  : /search|searx/.test(s.tool ?? '') ? 'travel_explore' : /^vision/.test(s.tool ?? '') ? 'image' : /^pdf/.test(s.tool ?? '') ? 'picture_as_pdf' : /^ha[._]|home_assistant|climate/.test(s.tool ?? '') ? 'lightbulb' : /^cc[._]|command/.test(s.tool ?? '') ? 'dns' : 'build';
const STATE_WORD = { running: 'רץ', succeeded: 'הצליח', failed: 'נכשל' } as const;
export const fmtSecs = (sec: number) => sec < 60 ? `${sec < 10 ? (Math.round(sec * 10) / 10).toString() : Math.round(sec)} שנ׳` : `${Math.floor(sec / 60)}:${String(Math.round(sec) % 60).padStart(2, '0')} דק׳`;
const toolsWord = (n: number) => n === 0 ? 'בלי כלים' : n === 1 ? 'כלי אחד' : `${n} כלים`;
const APPROVAL_WORD: Record<string, string> = { pending: 'ממתין לאישור', approved: 'אושר', denied: 'נדחה', expired: 'פג תוקף' };

function useTick(on: boolean) {
  const [, set] = useState(0);
  useEffect(() => { if (!on) return; const t = setInterval(() => set(x => x + 1), 1000); return () => clearInterval(t); }, [on]);
}

/** Summary line for a finished run, also used for screen-reader text. */
export function activitySummary(a: Activity, status?: string) {
  const tools = a.steps.filter(s => s.kind === 'tool');
  const failed = tools.filter(s => s.state === 'failed').length;
  const approvals = tools.filter(s => s.approvalId).length;
  const verb = status === 'cancelled' ? 'נעצר אחרי' : status === 'error' ? 'נכשל אחרי' : 'חשב';
  return [`${verb} ${fmtSecs(activitySeconds(a))}`, toolsWord(tools.length), failed ? `${failed} נכשל${failed > 1 ? 'ו' : ''}` : '', approvals ? (approvals > 1 ? `${approvals} בקשות אישור` : 'בקשת אישור') : '']
    .filter(Boolean).join(' · ');
}
/** Short Hebrew line for the current step (also announced politely on change). */
export function stepLine(s: ActivityStep) { return s.kind === 'tool' ? `${s.title}` : s.title; }

function StateGlyph({ s }: { s: ActivityStep }) {
  if (s.state === 'running') return <span class="act-glyph running"><CircularProgress size={18} indeterminate label="" /></span>;
  return <span class={`act-glyph ${s.state}`}><Icon name={s.state === 'succeeded' ? 'check_circle' : 'error'} size={18} /></span>;
}

function Step({ s, approvals, onJump }: { s: ActivityStep; approvals: Record<string, Approval>; onJump: (id: string) => void }) {
  const ap = s.approvalId ? approvals[s.approvalId] : undefined;
  return <li class={`act-step ${s.kind} ${s.state}`}>
    <StateGlyph s={s} />
    <div class="act-step-body">
      <div class="act-step-title"><Icon name={KIND_ICON(s)} size={16} /><span dir="auto">{bidi(s.title)}</span></div>
      {s.tool && <div class="act-sig" dir="ltr"><bdi>{s.tool}</bdi>{s.args ? <bdi class="act-args">({s.args})</bdi> : null}</div>}
      {s.detail && s.kind === 'reasoning' && <p class="act-detail" dir="auto">{bidi(s.detail)}</p>}
      {s.detail && s.kind !== 'reasoning' && s.state !== 'failed' && <p class="act-detail" dir="auto">{bidi(s.detail)}</p>}
      {s.error && <p class="act-detail act-err" dir="auto">{bidi(s.error)}</p>}
      <div class="act-meta"><span>{STATE_WORD[s.state]}</span>{s.durationMs != null && s.state !== 'running' && <><span aria-hidden="true">·</span><span class="num">{fmtSecs(s.durationMs / 1000)}</span></>}
        {s.origin === 'synthesized' && <><span aria-hidden="true">·</span><span>{s.note ?? 'נוצר ע״י שרת הבית'}</span></>}</div>
      {s.approvalId && <a class={`act-link ${ap?.state ?? 'pending'}`} href={`#ap-card-${s.approvalId}`} onClick={e => { e.preventDefault(); onJump(s.approvalId!); }}>
        <Icon name="shield_lock" size={16} /><span>בקשת אישור <bdi class="ltr">#{ap?.shortId ?? s.approvalId.slice(0, 4)}</bdi> · {APPROVAL_WORD[ap?.state ?? 'pending']}</span><Icon name="arrow_downward" size={16} /></a>}
    </div>
  </li>;
}

export function ActivityView({ a, status, approvals }: { a?: Activity; status?: string; approvals: Record<string, Approval> }) {
  const running = status === 'thinking' || status === 'streaming';
  const live = running && !a?.endedAt;
  const [open, setOpen] = useState(false);
  const id = useId();
  useTick(live);
  // when the run finishes, fold back to the one-line summary (Ben can expand it again)
  const wasLive = useRef(live);
  useEffect(() => { if (wasLive.current && !live) setOpen(false); wasLive.current = live; }, [live]);
  if (!a && !running) return null;
  const steps = a?.steps ?? [];
  const current = [...steps].reverse().find(s => s.state === 'running');
  const line = current ? stepLine(current) : status === 'streaming' ? 'כותב תשובה' : 'חושב';
  const jump = (aid: string) => {
    const el = document.getElementById(`ap-card-${aid}`); if (!el) return;
    el.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    el.classList.add('flash'); setTimeout(() => el.classList.remove('flash'), 1600);
    (el.querySelector('button:not([disabled])') as HTMLElement | null ?? el).focus?.();
  };
  return <section class={`activity ${live ? 'live' : 'done'} ${open ? 'open' : ''}`} aria-label="פעילות בבא בוט">
    <button type="button" class="act-head state" aria-expanded={open} aria-controls={`${id}-steps`} onClick={() => setOpen(o => !o)}>
      {live ? <span class="act-glyph running"><CircularProgress size={18} indeterminate label="" /></span>
        : <span class={`act-glyph ${status === 'error' || status === 'cancelled' ? 'failed' : 'succeeded'}`}><Icon name={status === 'error' || status === 'cancelled' ? 'error' : 'psychology'} size={18} /></span>}
      <span class="act-line" dir="auto">
        {live ? <><span class="act-current">{bidi(line)}…</span>{current?.tool ? <bdi dir="ltr" class="act-tool">{current.tool}</bdi> : null}</>
          : <span class="act-current">{a ? bidi(activitySummary(a, status)) : ''}</span>}
      </span>
      {live && a && <span class="act-elapsed num" aria-hidden="true">{fmtSecs(Math.floor(activitySeconds(a)))}</span>}
      <Icon name="expand_more" size={20} class="act-chev" />
      <span class="sr-only">{open ? 'הסתר שלבים' : `הצג ${steps.length} שלבים`}</span>
    </button>
    <div class="act-panel" id={`${id}-steps`} hidden={!open}>
      <ol class="act-steps" aria-label="שלבים">{steps.map(s => <Step key={s.id} s={s} approvals={approvals} onJump={jump} />)}</ol>
    </div>
  </section>;
}
