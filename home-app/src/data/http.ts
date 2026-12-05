import type { StatusSnapshot, StatusSource } from './types';
import { events } from '../api/events';

/** Real adapter: talks only to the same-origin backend proxy. */
export class HttpStatusSource implements StatusSource {
  constructor(private base = '/api/v1') {}
  async fetchSnapshot(signal?: AbortSignal): Promise<StatusSnapshot> {
    const r = await fetch(`${this.base}/status`, { signal, credentials: 'same-origin', headers: { accept: 'application/json' } });
    if (!r.ok) throw new Error(`proxy returned ${r.status}`);
    return r.json();
  }
  /** Push: `status.snapshot` events on the shared /api/v1/events stream (see docs/api-contract.md §7). */
  subscribe(onSnapshot: (s: StatusSnapshot) => void, _onError: (e: unknown) => void) {
    return events().on((type, data) => { if (type === 'status.snapshot') onSnapshot(data.snapshot); });
  }
}
