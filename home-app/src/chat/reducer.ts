import type { ChatEvent, Message, Part } from './types';
import { applyActivity } from './runActivity';

/** Pure reducer: applies one event to the message list of the open session. Shared by mock and http sources. */
export function applyEvent(msgs: Message[], e: ChatEvent, sessionId: string): Message[] {
  const patchMsg = (id: string, f: (m: Message) => Message) => msgs.map(m => m.id === id ? f(m) : m);
  switch (e.type) {
    case 'message.created': case 'message.updated': {
      const m = e.message; if (m.sessionId && m.sessionId !== sessionId) return msgs;
      const i = msgs.findIndex(x => x.id === m.id || (m.clientId && x.clientId === m.clientId));
      if (i >= 0) { const n = msgs.slice(); n[i] = { ...msgs[i], ...m }; return n; }
      return [...msgs, m];
    }
    case 'message.delta': {
      if (e.sessionId !== sessionId) return msgs;
      return patchMsg(e.messageId, m => {
        const parts = m.parts.slice(); const p = parts[e.part];
        parts[e.part] = p && p.kind === 'text' ? { kind: 'text', md: p.md + e.text } : { kind: 'text', md: e.text };
        return applyActivity({ ...m, parts, status: 'streaming' }, e);
      });
    }
    case 'message.part': {
      if (e.sessionId !== sessionId) return msgs;
      return patchMsg(e.messageId, m => { const parts = m.parts.slice(); parts[e.part] = e.value; return { ...m, parts, status: m.status === 'thinking' ? 'streaming' : m.status }; });
    }
    case 'message.completed':
      if (e.sessionId !== sessionId) return msgs;
      return patchMsg(e.messageId, m => applyActivity({ ...m, status: e.status, error: e.error, stopping: undefined, stopNote: e.stopNote || undefined,
        parts: m.parts.map(p => p.kind === 'tools' && e.status !== 'done' ? { ...p, tools: p.tools.map(t => t.state === 'running' ? { ...t, state: 'failed' as const } : t) } : p) }, e));
    case 'message.stopping':
      if (e.sessionId !== sessionId) return msgs;
      return patchMsg(e.messageId, m => m.status === 'streaming' || m.status === 'thinking' ? { ...m, stopping: true } : m);
    case 'reasoning.step': case 'reasoning.delta': case 'tool.start': case 'tool.end': case 'phase':
      if (e.sessionId !== sessionId) return msgs;
      return patchMsg(e.messageId, m => applyActivity(m, e));
    case 'message.failed':
      return msgs.map(m => m.clientId === e.clientId ? { ...m, status: 'error', error: e.error } : m);
    case 'approval.updated':
      return mapParts(msgs, p => p.kind === 'approval' && p.approval.id === e.approval.id ? { ...p, approval: e.approval } : p);
    case 'otp.updated':
      return mapParts(msgs, p => p.kind === 'otp' && p.otp.id === e.otp.id ? { ...p, otp: e.otp } : p);
    default: return msgs;
  }
}
function mapParts(msgs: Message[], f: (p: Part) => Part) {
  let changed = false;
  const out = msgs.map(m => { const parts = m.parts.map(p => { const q = f(p); if (q !== p) changed = true; return q; }); return changed ? { ...m, parts } : m; });
  return changed ? out : msgs;
}
