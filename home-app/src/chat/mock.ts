/** In-browser mock ChatSource (default, ?chat=<scenario>). Emits exactly the same events as the http source. */
import type { Approval, Attachment, ChatEvent, ChatSource, Conversation, Message, SendOpts } from './types';
import { kindOf, pdfPages, validate } from './attachments';
import { approvalPending, conversation, convs, telegramThread, type ChatScenario } from './fixtures';
import { scriptFor, tokens } from './scripts';
import { markExample } from '../example';
export type { ChatScenario } from './fixtures';

const delay = (ms: number) => new Promise(r => setTimeout(r, ms));
const id = (p: string) => p + Math.random().toString(36).slice(2, 10);

export class MockChatSource implements ChatSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  readonly kind = 'mock' as const;
  private listeners = new Set<(e: ChatEvent) => void>();
  private runs = new Map<string, { cancelled: boolean; done: boolean; sid: string; mid: string; queued?: () => void }>();
  private approvals = new Map<string, Approval>();
  constructor(private scenario: ChatScenario) {}
  private emit(e: ChatEvent) { this.listeners.forEach(l => l(e)); }
  async listSessions() { await delay(80); return this.scenario === 'empty' ? [] : convs(); }
  async createSession(): Promise<Conversation> { await delay(80); return { id: id('s'), title: 'שיחה חדשה', updatedAt: new Date().toISOString(), preview: '', source: 'web' }; }
  async renameSession(sid: string, title: string): Promise<Conversation> {
    await delay(80); const c = (this.scenario === 'empty' ? [] : convs()).find(x => x.id === sid);
    return { ...(c ?? { id: sid, updatedAt: new Date().toISOString(), preview: '', source: 'web' as const }), title };
  }
  async deleteSession(sid: string): Promise<void> { await delay(80); if (sid === 'tg') throw Object.assign(new Error('אפשר למחוק רק שיחות שנפתחו באתר'), { status: 403, code: 'not_kit_session' }); }
  async getMessages(sid: string) {
    await delay(120);
    if (sid === 'tg') return { items: telegramThread() };
    if (this.scenario === 'empty' || sid.startsWith('s')) return { items: [] };
    return { items: conversation(this.scenario === 'offline' || this.scenario === 'reconnecting' ? 'approval' : this.scenario) };
  }
  subscribe(l: (e: ChatEvent) => void) {
    this.listeners.add(l);
    const st = this.scenario === 'offline' ? 'offline' : this.scenario === 'reconnecting' ? 'reconnecting' : 'online';
    setTimeout(() => l({ type: 'connection', state: st }), 0);
    return () => { this.listeners.delete(l); };
  }
  /** Simulated upload: validates like the proxy, reports progress at ~2.5 MB/s (min 0.9 s), keeps bytes as a blob: URL. */
  async upload(file: File, onProgress: (f: number) => void, signal?: AbortSignal): Promise<Attachment> {
    const err = validate(file, []); const k = kindOf(file.type, file.name);
    if (err || !k) throw Object.assign(new Error(err ?? 'סוג קובץ לא נתמך'), { status: 415, code: 'unsupported_type' });
    const total = Math.max(900, (file.size / (2.5 * 1024 * 1024)) * 1000); const t0 = Date.now();
    await new Promise<void>((res, rej) => {
      const iv = setInterval(() => { const f = Math.min(1, (Date.now() - t0) / total); onProgress(f); if (f >= 1) { clearInterval(iv); res(); } }, 80);
      signal?.addEventListener('abort', () => { clearInterval(iv); rej(Object.assign(new Error('ההעלאה בוטלה'), { status: 0, code: 'aborted' })); });
    });
    const url = URL.createObjectURL(file);
    const a: Attachment = { id: id('up_'), kind: k, name: file.name, mime: file.type || 'application/pdf', size: file.size, url };
    if (k === 'image') { try { const bmp = await createImageBitmap(file); a.width = bmp.width; a.height = bmp.height; bmp.close?.(); } catch { /* */ } a.thumbUrl = url; }
    else { const bytes = new Uint8Array(await file.arrayBuffer()); a.pages = pdfPages(bytes); }
    return a;
  }
  async removeUpload(_id: string) { await delay(50); }
  async send(sid: string, text: string, clientId: string, attachments: Attachment[] = [], opts?: SendOpts) {
    if (this.scenario === 'offline') throw new Error('offline');
    await delay(150);
    const user: Message = { id: id('u'), clientId, sessionId: sid, role: 'user', createdAt: new Date().toISOString(), status: 'done',
      parts: [...(attachments.length ? [{ kind: 'attachments' as const, items: attachments }] : []), ...(text ? [{ kind: 'text' as const, md: text }] : [])] };
    const active = [...this.runs.entries()].find(([, r]) => r.sid === sid && !r.done);
    if (active) {   // like the proxy: 409 run_active, or "עצור ושלח" = one waiting message, sent after the stopped turn ends
      if (!opts?.interruptActive || active[1].queued) throw Object.assign(new Error('בבא בוט עדיין עונה בשיחה הזו'), { status: 409, code: 'run_active' });
      const w: Message = { ...user, status: 'waiting' }; this.emit({ type: 'message.created', message: w });
      active[1].queued = () => { this.emit({ type: 'message.updated', message: user }); this.start(sid, text, attachments); };
      this.cancel(active[0]);
      return { runId: null, message: w, queued: true };
    }
    this.emit({ type: 'message.created', message: user });
    return { runId: this.start(sid, text, attachments), message: user };
  }
  private start(sid: string, text: string, attachments: Attachment[]) {
    const now = new Date().toISOString(); const runId = id('r'); const mid = id('m');
    this.emit({ type: 'message.created', message: { id: mid, runId, sessionId: sid, role: 'assistant', createdAt: now, status: 'thinking', parts: [] } });
    const run: { cancelled: boolean; done: boolean; sid: string; mid: string; queued?: () => void } = { cancelled: false, done: false, sid, mid }; this.runs.set(runId, run);
    (async () => {
      const now = () => new Date().toISOString(); const st = new Map<string, number>(); const k = (x: string) => `${mid}-${x}`;
      const base = { sessionId: sid, messageId: mid };
      let part = 0; const aps: Approval[] = [];
      await delay(350);
      for (const op of scriptFor(text, attachments)) {
        if (run.cancelled) return;
        if (op.t === 'wait') await delay(op.ms);
        else if (op.t === 'reasoning') {
          this.emit({ type: 'reasoning.step', ...base, step: { id: k(op.id), kind: 'reasoning', title: op.title, state: 'running', startedAt: now(), origin: 'upstream' } });
          for (const w of tokens(op.detail ?? '')) { if (run.cancelled) return; this.emit({ type: 'reasoning.delta', ...base, stepId: k(op.id), text: w }); await delay(45); }
        }
        else if (op.t === 'phase') this.emit({ type: 'phase', ...base, step: { id: k(op.id), kind: 'phase', title: op.title, state: 'running', startedAt: now(), origin: op.origin ?? 'synthesized' } });
        else if (op.t === 'tool') { st.set(op.id, Date.now()); this.emit({ type: 'tool.start', ...base, step: { id: k(op.id), kind: 'tool', title: op.title, tool: op.tool, args: op.args, state: 'running', startedAt: now(), origin: op.origin ?? 'upstream', note: op.note } }); }
        else if (op.t === 'toolEnd') {
          let approvalId: string | undefined;
          if (op.approval) { const a: Approval = { id: [...crypto.getRandomValues(new Uint8Array(9))].map(b => b.toString(16).padStart(2, '0')).join(''), shortId: '', ...op.approval, expiresAt: new Date(Date.now() + 15 * 60e3).toISOString(), state: 'pending' }; a.shortId = a.id.slice(0, 4); aps.push(a); this.approvals.set(a.id, a); approvalId = a.id; }
          this.emit({ type: 'tool.end', ...base, stepId: k(op.id), status: op.status, endedAt: now(), durationMs: Date.now() - (st.get(op.id) ?? Date.now()), detail: op.detail, error: op.error, approvalId });
        }
        else if (op.t === 'text') { const p = part++; for (const w of op.chunk === 'all' ? [op.md] : tokens(op.md)) { if (run.cancelled) return; this.emit({ type: 'message.delta', ...base, part: p, text: w }); await delay(38); } }
        else if (op.t === 'fail') { run.done = true; this.emit({ type: 'message.completed', ...base, status: 'error', error: op.error }); return; }
      }
      if (run.cancelled) return;
      for (const a of aps) this.emit({ type: 'message.part', ...base, part: part++, value: { kind: 'approval', approval: a } });
      run.done = true; this.emit({ type: 'message.completed', ...base, status: 'done' });
    })();
    return runId;
  }
  /** Like the kit: "עוצר…" at once, open cards of the turn lose their buttons and are denied, the turn ends ~0.8 s later. */
  async cancel(runId: string) {
    const r = this.runs.get(runId); if (!r || r.cancelled || r.done) return; r.cancelled = true;
    this.emit({ type: 'message.stopping', sessionId: r.sid, messageId: r.mid });
    await delay(800);
    for (const [aid, a] of this.approvals) if (a.state === 'pending' && a.sessionId === r.sid) {
      const d: Approval = { ...a, state: 'denied', resultText: 'בוטל כי עצרת את התשובה', decidedVia: 'web', decidedBy: 'בן', decidedAt: new Date().toISOString() };
      this.approvals.set(aid, d); this.emit({ type: 'approval.updated', approval: d });
    }
    r.done = true; this.emit({ type: 'message.completed', sessionId: r.sid, messageId: r.mid, status: 'cancelled' });
    r.queued?.();
  }
  async decide(aid: string, decision: 'approve' | 'deny') {
    await delay(300);
    const prev = this.approvals.get(aid) ?? { ...approvalPending(), id: aid };
    if (prev.state !== 'pending') return { approval: prev, alreadyDecided: true }; // first decision wins (like command-center)
    const a: Approval = { ...prev, state: decision === 'approve' ? 'approved' : 'denied', decidedVia: 'web', decidedBy: 'בן', decidedAt: new Date().toISOString() };
    this.approvals.set(aid, a); this.emit({ type: 'approval.updated', approval: a });
    return { approval: a, alreadyDecided: false };
  }
  /** Demo/dev hook: the newest pending approval gets decided "in Telegram" (as if Ben tapped the button there). */
  telegramDecide(decision: 'approve' | 'deny' = 'approve'): boolean {
    const a = [...this.approvals.values()].reverse().find(x => x.state === 'pending'); if (!a) return false;
    const d: Approval = { ...a, state: decision === 'approve' ? 'approved' : 'denied', decidedVia: 'telegram-button', decidedBy: 'בן', decidedAt: new Date().toISOString() };
    this.approvals.set(a.id, d); this.emit({ type: 'approval.updated', approval: d }); return true;
  }
}
