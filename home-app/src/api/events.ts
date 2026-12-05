/**
 * One multiplexed SSE stream per tab: GET /api/v1/events.
 * EventSource resumes with Last-Event-ID on its own; when it gives up (non-200, e.g. 401/503) we recreate it with backoff.
 * Emits connection state, and auth.required when the session is gone.
 */
import { API, api, backoff, ApiError } from './client';

export type ConnListener = (s: 'online' | 'reconnecting' | 'offline') => void;
export const EVENT_TYPES = ['session.updated', 'message.created', 'message.delta', 'message.part', 'message.completed', 'message.stopping', 'message.updated', 'reasoning.step', 'reasoning.delta', 'tool.start', 'tool.end', 'phase', 'approval.updated', 'otp.updated', 'status.snapshot', 'resync', 'calendar.changed'] as const;

export class EventStream {
  private es?: EventSource; private attempt = 0; private timer?: number; private closed = false; private lastId = '';
  private handlers = new Set<(type: string, data: any) => void>();
  private conn = new Set<ConnListener>(); private authLost = new Set<() => void>();
  on(h: (type: string, data: any) => void) { this.handlers.add(h); this.ensure(); return () => { this.handlers.delete(h); }; }
  onConn(l: ConnListener) { this.conn.add(l); return () => { this.conn.delete(l); }; }
  onAuthLost(l: () => void) { this.authLost.add(l); return () => { this.authLost.delete(l); }; }
  private setConn(s: 'online' | 'reconnecting' | 'offline') { this.conn.forEach(l => l(s)); }
  private ensure() {
    if (this.es || this.closed) return;
    addEventListener('online', this.wake); addEventListener('offline', this.sleep);
    this.open();
  }
  private wake = () => { clearTimeout(this.timer); this.attempt = 0; this.es?.close(); this.es = undefined; this.open(); };
  private sleep = () => { this.setConn('offline'); };
  private open() {
    if (!navigator.onLine) { this.setConn('offline'); return; }
    // Last-Event-ID is sent automatically on EventSource's own retries; on a fresh EventSource we pass it as a query param.
    const es = new EventSource(`${API}/events${this.lastId ? `?lastEventId=${encodeURIComponent(this.lastId)}` : ''}`, { withCredentials: true });
    this.es = es;
    es.onopen = () => { this.attempt = 0; this.setConn('online'); };
    for (const t of EVENT_TYPES) es.addEventListener(t, ev => {
      const m = ev as MessageEvent; if (m.lastEventId) this.lastId = m.lastEventId;
      let data: any; try { data = JSON.parse(m.data); } catch { return; }
      this.handlers.forEach(h => h(t, data));
    });
    es.onerror = () => {
      if (es.readyState === EventSource.CONNECTING) { this.setConn(navigator.onLine ? 'reconnecting' : 'offline'); return; } // browser retries itself
      es.close(); this.es = undefined; this.setConn(navigator.onLine ? 'reconnecting' : 'offline');
      // Closed for good: find out why (401 → login) then retry with backoff
      api('/auth/me').then(() => this.schedule(), (e: ApiError) => { if (e.status === 401) this.authLost.forEach(l => l()); else this.schedule(); });
    };
  }
  private schedule() { if (this.closed) return; clearTimeout(this.timer); this.timer = setTimeout(() => this.open(), backoff(this.attempt++)) as unknown as number; }
  close() { this.closed = true; clearTimeout(this.timer); this.es?.close(); removeEventListener('online', this.wake); removeEventListener('offline', this.sleep); }
}

let shared: EventStream | undefined;
export const events = () => (shared ??= new EventStream());
