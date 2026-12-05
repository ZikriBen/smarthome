/**
 * Server status, phase 1 (live kit): the shape of GET /api/v1/status (proxy.py build_status()).
 * Built only from 4 read-only Command Center MCP tools + CC /health, /health/hermes. No tokens, no model run.
 */
import { markExample } from '../example';
export type LiveHealth = 'ok' | 'degraded' | 'down' | 'maintenance' | 'unknown' | 'stopped';
export interface LiveHost {
  uptimeSeconds: number | null; loadAvg: [number, number, number] | null; memAvailableGiB: number | null;
  /** phase 2 (CC change, not approved): always null in phase 1 */
  cpuPercent: null | number; memTotalGiB: null | number; memPercent: null | number; diskPercent: null | number; diskFreeGiB: null | number;
}
export interface LiveContainer { name: string; state: string; statusText: string; health: LiveHealth; check?: 'healthy' | 'unhealthy' | 'starting' }
export interface LiveMonitor { name: string; type: string; health: LiveHealth; responseTimeMs?: number }
export interface LiveDownloads {
  queued: number; downloading: number; processing: number; retryWait: number; failed: number; available: number;
  mediaDisk: { freeGiB: number; minFreeGiB: number | null } | null;
  recent: { title: string; status: string; created: string }[];
}
export interface LiveSource { id: string; label: string; ok: boolean; fetchedAt: string; error?: string }
export interface LiveIssue { kind: 'container' | 'monitor' | 'service' | 'disk'; name: string; health: LiveHealth }
export interface LiveStatus {
  v: 1; generatedAt: string; overall: 'ok' | 'degraded' | 'down' | 'unknown'; partial: boolean; isExample?: boolean;
  host: LiveHost | null; containers: LiveContainer[] | null; monitors: LiveMonitor[] | null; downloads: LiveDownloads | null;
  controlPlane: { commandCenter: boolean | null; hermes: boolean | null }; issues: LiveIssue[]; sources: LiveSource[]; ttlSeconds?: number;
}
export interface LiveStatusSource { fetchSnapshot(signal?: AbortSignal, fresh?: boolean): Promise<LiveStatus> }

export class HttpLiveStatus implements LiveStatusSource {
  async fetchSnapshot(signal?: AbortSignal, fresh = false): Promise<LiveStatus> {
    const r = await fetch(`/api/v1/status${fresh ? '?fresh=1' : ''}`, { signal, credentials: 'same-origin', headers: { accept: 'application/json' } });
    if (!r.ok) { const e = new Error(r.status === 401 ? 'צריך לפתוח מחדש את קישור הגישה' : `השרת החזיר ${r.status}`); (e as any).status = r.status; throw e; }
    return r.json();
  }
}

/** Example data for the design/demo build (no backend): same shape as the proxy. */
export class MockLiveStatus implements LiveStatusSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  constructor(private scenario: string) {}
  async fetchSnapshot(): Promise<LiveStatus> {
    await new Promise(r => setTimeout(r, 300));
    if (this.scenario === 'error') throw new Error('השרת החזיר 502');
    const now = new Date().toISOString(); const src = (id: string, label: string, error?: string): LiveSource => ({ id, label, ok: !error, fetchedAt: now, ...(error ? { error } : {}) });
    const bad = this.scenario === 'degraded';
    const c = (name: string, statusText: string, health: LiveHealth = 'ok', state = 'running'): LiveContainer => ({ name, state, statusText, health, ...(statusText.includes('(healthy)') ? { check: 'healthy' as const } : {}) });
    return {
      v: 1, generatedAt: now, overall: bad ? 'degraded' : 'ok', partial: false, isExample: true,
      host: { uptimeSeconds: 1227600, loadAvg: [0.42, 0.51, 0.6], memAvailableGiB: 9.8, cpuPercent: null, memTotalGiB: null, memPercent: null, diskPercent: null, diskFreeGiB: null },
      containers: [...(bad ? [c('telegram-downloader', 'Restarting (1) 5 seconds ago', 'degraded', 'restarting')] : []), c('hermes', 'Up 9 days (healthy)'), c('command-center', 'Up 9 hours'),
        c('jellyfin', 'Up 9 days (healthy)'), c('homeassistant', 'Up 3 days (healthy)'), c('uptime-kuma-uptime-kuma-1', 'Up 9 days (healthy)')],
      monitors: [{ name: 'Command Center', type: 'http', health: 'ok', responseTimeMs: 4 }, { name: 'Jellyfin', type: 'http', health: 'ok', responseTimeMs: 21 }],
      downloads: { queued: 2, downloading: 1, processing: 0, retryWait: 0, failed: 0, available: 41, mediaDisk: { freeGiB: 812.4, minFreeGiB: 50 }, recent: [{ title: 'Shtisel S03E05', status: 'executed', created: '2026-10-25 15:02:11' }] },
      controlPlane: { commandCenter: true, hermes: true }, issues: bad ? [{ kind: 'container', name: 'telegram-downloader', health: 'degraded' }] : [],
      sources: [src('system_health', 'שרת'), src('docker_containers', 'קונטיינרים'), src('uptime_kuma_status', 'Uptime Kuma'), src('media_download_status', 'הורדות'), src('cc_health', 'מרכז הבקרה'), src('hermes_health', 'בבא בוט')],
    };
  }
}
