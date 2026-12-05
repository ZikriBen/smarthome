/** Real ChatSource: same-origin proxy, cookie session, one shared SSE stream (/api/v1/events). */
import { api, API, ApiError, csrfToken } from '../api/client';
import { events } from '../api/events';
import type { Approval, Attachment, ChatEvent, ChatSource, Conversation, Message, Page, SeasonScreen, SendOpts } from './types';

export class HttpChatSource implements ChatSource {
  readonly kind = 'http' as const;
  listSessions() { return api<{ items: Conversation[] }>('/chat/sessions?source=web,telegram,cron').then(r => r.items); }
  createSession() { return api<Conversation>('/chat/sessions', { json: {} }); }
  renameSession(sid: string, title: string) { return api<Conversation>(`/chat/sessions/${encodeURIComponent(sid)}`, { method: 'PATCH', json: { title } }); }
  deleteSession(sid: string) { return api<void>(`/chat/sessions/${encodeURIComponent(sid)}`, { method: 'DELETE' }).then(() => undefined); }
  getMessages(sid: string, before?: string) {
    return api<Page<Message>>(`/chat/sessions/${encodeURIComponent(sid)}/messages?limit=50${before ? `&before=${encodeURIComponent(before)}` : ''}`);
  }
  /** 202 Accepted → { runId, message }. Retries with the same clientId are deduplicated by the proxy (Idempotency-Key). */
  send(sid: string, text: string, clientId: string, attachments?: Attachment[], opts?: SendOpts) {
    return api<{ runId: string | null; message: Message; queued?: boolean }>(`/chat/sessions/${encodeURIComponent(sid)}/messages`,
      { json: { text, clientMessageId: clientId, ...(attachments?.length ? { attachmentIds: attachments.map(a => a.id) } : {}), ...(opts?.interruptActive ? { interruptActive: true } : {}) }, idempotencyKey: clientId });
  }
  /** multipart/form-data POST /chat/uploads via XHR (fetch has no upload progress). */
  upload(file: File, onProgress: (f: number) => void, signal?: AbortSignal) {
    return new Promise<Attachment>((resolve, reject) => {
      const x = new XMLHttpRequest(); x.open('POST', `${API}/chat/uploads`); x.withCredentials = true;
      x.setRequestHeader('x-csrf-token', csrfToken()); x.setRequestHeader('accept', 'application/json');
      x.upload.onprogress = e => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
      x.onload = () => {
        let body: any = null; try { body = JSON.parse(x.responseText); } catch { /* */ }
        if (x.status === 201) { onProgress(1); resolve(body as Attachment); }
        else reject(new ApiError(body?.code ? body : { title: 'ההעלאה נכשלה', status: x.status, code: `http_${x.status}` }));
      };
      x.onerror = () => reject(new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network' }));
      x.onabort = () => reject(new ApiError({ title: 'ההעלאה בוטלה', status: 0, code: 'aborted' }));
      signal?.addEventListener('abort', () => x.abort());
      const fd = new FormData(); fd.append('file', file, file.name); x.send(fd);
    });
  }
  removeUpload(id: string) { return api<void>(`/chat/uploads/${encodeURIComponent(id)}`, { method: 'DELETE' }); }
  cancel(runId: string) { return api<void>(`/chat/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' }); }
  async decide(id: string, decision: 'approve' | 'deny', nonce?: string) {
    try { const approval = await api<Approval>(`/approvals/${encodeURIComponent(id)}/decision`, { json: { decision, via: 'web', ...(nonce ? { nonce } : {}) } }); return { approval, alreadyDecided: false }; }
    catch (e) { if (e instanceof ApiError && e.code === 'already_decided') return { approval: e.problem.approval as Approval, alreadyDecided: true }; throw e; }
  }
  seasonScreen(id: string, what: 'files' | 'status') { return api<SeasonScreen>(`/approvals/${encodeURIComponent(id)}/${what}`); }
  subscribe(onEvent: (e: ChatEvent) => void) {
    const s = events();
    const offs = [
      s.on((type, data) => { if (type !== 'status.snapshot') onEvent({ type, ...data } as ChatEvent); }),
      s.onConn(state => onEvent({ type: 'connection', state })),
      s.onAuthLost(() => onEvent({ type: 'auth.required' })),
    ];
    return () => offs.forEach(f => f());
  }
}
