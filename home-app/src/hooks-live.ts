import { useCallback, useEffect, useRef, useState } from 'preact/hooks';
import type { LiveStatus, LiveStatusSource } from './data/live';

export const LIVE_POLL_MS = 30_000;
export const LIVE_STALE_MS = 2 * 60_000;
export type LiveLoad =
  | { kind: 'loading' }
  | { kind: 'ready'; data: LiveStatus; refreshing: boolean; lastGood?: LiveStatus }
  | { kind: 'error'; error: string; offline: boolean; last?: LiveStatus; lastGood?: LiveStatus };

/** Polls every 30 s while visible (paused when hidden, refetch on focus/online). Keeps the last snapshot that had any data. */
export function useLiveStatus(source: LiveStatusSource) {
  const [state, setState] = useState<LiveLoad>({ kind: 'loading' });
  const last = useRef<LiveStatus | undefined>(undefined), good = useRef<LiveStatus | undefined>(undefined);
  const ctrl = useRef<AbortController | null>(null);
  const load = useCallback(async (fresh = false) => {
    ctrl.current?.abort(); const c = new AbortController(); ctrl.current = c;
    if (last.current) setState({ kind: 'ready', data: last.current, refreshing: true, lastGood: good.current });
    try {
      const data = await source.fetchSnapshot(c.signal, fresh);
      last.current = data; if (data.overall !== 'unknown') good.current = data;
      setState({ kind: 'ready', data, refreshing: false, lastGood: good.current });
    } catch (e) {
      if ((e as Error).name === 'AbortError') return;
      const offline = !navigator.onLine || e instanceof TypeError;
      setState({ kind: 'error', error: String((e as Error).message ?? e), offline, last: last.current, lastGood: good.current });
    }
  }, [source]);
  useEffect(() => {
    load();
    let timer: number | undefined;
    const arm = () => { clearInterval(timer); if (document.visibilityState === 'visible') timer = window.setInterval(() => load(), LIVE_POLL_MS); };
    const onVis = () => { if (document.visibilityState === 'visible') load(); arm(); };
    const onOnline = () => load();
    arm(); document.addEventListener('visibilitychange', onVis); window.addEventListener('online', onOnline);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', onVis); window.removeEventListener('online', onOnline); ctrl.current?.abort(); };
  }, [load]);
  return { state, refresh: () => load(true) };
}
