/**
 * Pure helpers for run activity (reasoning / tool / phase steps). Shared by the browser reducer AND the mock proxy,
 * so live events and stored history always agree.
 */
import type { Activity, ActivityStep, ChatEvent, Message } from './types';

const upsert = (a: Activity | undefined, step: ActivityStep, at: string): Activity => {
  const base: Activity = a ?? { startedAt: step.startedAt || at, steps: [] };
  const i = base.steps.findIndex(s => s.id === step.id);
  const steps = base.steps.slice();
  // any new step implicitly closes the previous running reasoning/phase step (tools only close via tool.end)
  if (i < 0) for (let j = 0; j < steps.length; j++) {
    const s = steps[j];
    if (s.state === 'running' && s.kind !== 'tool') steps[j] = close(s, 'succeeded', step.startedAt);
  }
  if (i >= 0) steps[i] = { ...steps[i], ...step }; else steps.push(step);
  return { ...base, steps };
};
const close = (s: ActivityStep, state: 'succeeded' | 'failed', at: string): ActivityStep =>
  ({ ...s, state, endedAt: s.endedAt ?? at, durationMs: s.durationMs ?? Math.max(0, Date.parse(at) - Date.parse(s.startedAt)) });

/** Close every running step (answer started, run finished). Tools left running when the run fails/cancels become failed. */
export function settleActivity(a: Activity | undefined, at: string, how: 'answer' | 'done' | 'error' | 'cancelled'): Activity | undefined {
  if (!a) return a;
  let changed = false;
  const steps = a.steps.map(s => {
    if (s.state !== 'running') return s;
    if (how === 'answer' && s.kind === 'tool') return s; // tools keep running until tool.end even if text streams
    changed = true; return close(s, s.kind === 'tool' && how !== 'done' && how !== 'answer' ? 'failed' : 'succeeded', at);
  });
  const endedAt = how === 'answer' ? a.endedAt : a.endedAt ?? at;
  return changed || endedAt !== a.endedAt ? { ...a, steps, endedAt } : a;
}

/** Apply one activity event to a message. Returns the same object when the event does not concern it. */
export function applyActivity(m: Message, e: ChatEvent, now = new Date().toISOString()): Message {
  switch (e.type) {
    case 'reasoning.step': case 'tool.start': case 'phase':
      return { ...m, activity: upsert(m.activity, e.step, now) };
    case 'reasoning.delta': {
      if (!m.activity) return m;
      return { ...m, activity: { ...m.activity, steps: m.activity.steps.map(s => s.id === e.stepId ? { ...s, detail: (s.detail ?? '') + e.text } : s) } };
    }
    case 'tool.end': {
      if (!m.activity) return m;
      return { ...m, activity: { ...m.activity, steps: m.activity.steps.map(s => s.id === e.stepId
        ? { ...s, state: e.status, endedAt: e.endedAt, durationMs: e.durationMs, error: e.error, approvalId: e.approvalId ?? s.approvalId, detail: e.detail ?? s.detail } : s) } };
    }
    case 'message.delta': {
      const a = settleActivity(m.activity, now, 'answer');
      return a === m.activity ? m : { ...m, activity: a };
    }
    case 'message.completed': {
      const a = settleActivity(m.activity, now, e.status === 'done' ? 'done' : e.status);
      return a === m.activity ? m : { ...m, activity: a };
    }
    default: return m;
  }
}

/** Seconds the run spent before/while answering (activity span). */
export function activitySeconds(a: Activity, now = Date.now()): number {
  const end = a.endedAt ? Date.parse(a.endedAt) : now;
  return Math.max(0, (end - Date.parse(a.startedAt)) / 1000);
}
