import type { StatusSnapshot, StatusSource, ServiceStatus, Health } from './types';
import { summarise } from './types';
import { markExample } from '../example';

/**
 * EXAMPLE DATA. Service names, stacks and ports match the ~/smarthome repo layout
 * (compose files seen on the box). Metric values, timings and incidents are made up.
 */
export type Scenario = 'healthy' | 'degraded' | 'loading' | 'error' | 'stale' | 'offline';

const hb = (pattern: string): Health[] =>
  [...pattern].map(c => (c === '1' ? 'ok' : c === '0' ? 'down' : c === '2' ? 'degraded' : 'unknown'));
const UP = hb('111111111111111111111111111111');

const stacks = [
  { id: 'edge', name: 'כניסה ורשת', icon: 'globe' },
  { id: 'home-agent', name: 'בבא בוט ומרכז הבקרה', icon: 'bot' },
  { id: 'media', name: 'מדיה', icon: 'film' },
  { id: 'home', name: 'בית חכם', icon: 'home' },
  { id: 'monitoring', name: 'ניטור', icon: 'activity' },
];

function baseServices(): ServiceStatus[] {
  return [
    { id: 'caddy', name: 'Caddy', stack: 'edge', health: 'ok', container: { name: 'caddy', state: 'running' }, kuma: { monitorName: 'Caddy :8088', type: 'http', responseTimeMs: 4, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'homarr', name: 'Homarr', stack: 'edge', health: 'ok', container: { name: 'homarr', state: 'running', memMiB: 310 }, kuma: { monitorName: 'Homarr :7575', type: 'http', responseTimeMs: 38, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'adguard', name: 'AdGuard Home', stack: 'edge', health: 'ok', container: { name: 'adguardhome', state: 'running' }, kuma: { monitorName: 'AdGuard DNS', type: 'dns', responseTimeMs: 2, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'hermes', name: 'בבא בוט (Hermes · עוזר טלגרם)', stack: 'home-agent', health: 'ok', container: { name: 'hermes', state: 'running', memMiB: 640 }, kuma: { monitorName: 'Hermes /health/hermes', type: 'http', responseTimeMs: 12, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'command-center', name: 'Command Center', stack: 'home-agent', health: 'ok', container: { name: 'command-center', state: 'running' }, kuma: { monitorName: 'Command Center /health', type: 'http', responseTimeMs: 3, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'command-center-mcp', name: 'Command Center MCP', stack: 'home-agent', health: 'ok', container: { name: 'command-center-mcp', state: 'running' } },
    { id: 'searxng', name: 'SearXNG', stack: 'home-agent', health: 'ok', container: { name: 'searxng', state: 'running' } },
    { id: 'jellyfin', name: 'Jellyfin', stack: 'media', health: 'ok', container: { name: 'jellyfin', state: 'running', memMiB: 890 }, kuma: { monitorName: 'Jellyfin :8096', type: 'http', responseTimeMs: 21, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'telegram-downloader', name: 'Telegram Downloader', stack: 'media', health: 'ok', container: { name: 'telegram-downloader', state: 'running' }, kuma: { monitorName: 'TG downloader :8787', type: 'http', responseTimeMs: 9, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'telegram-browser', name: 'Telegram Browser', stack: 'media', health: 'ok', container: { name: 'telegram-browser', state: 'running' }, kuma: { monitorName: 'TG browser :8788', type: 'http', responseTimeMs: 15, uptime24hPercent: 99.9, heartbeats: UP } },
    { id: 'home-assistant', name: 'Home Assistant', stack: 'home', health: 'ok', kuma: { monitorName: 'HA VM :8123', type: 'http', responseTimeMs: 27, uptime24hPercent: 100, heartbeats: UP }, note: 'VM ב-libvirt' },
    { id: 'beszel', name: 'Beszel', stack: 'monitoring', health: 'ok', container: { name: 'beszel', state: 'running' }, kuma: { monitorName: 'Beszel :8090', type: 'http', responseTimeMs: 6, uptime24hPercent: 100, heartbeats: UP } },
    { id: 'uptime-kuma', name: 'Uptime Kuma', stack: 'monitoring', health: 'ok', container: { name: 'uptime-kuma', state: 'running' } },
    { id: 'speedtest', name: 'Speedtest Tracker', stack: 'monitoring', health: 'ok', container: { name: 'speedtest-tracker', state: 'running' }, kuma: { monitorName: 'Speedtest :8765', type: 'http', responseTimeMs: 44, uptime24hPercent: 100, heartbeats: UP } },
  ];
}

const minsAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString();

function healthy(): StatusSnapshot {
  const services = baseServices();
  return {
    generatedAt: new Date().toISOString(),
    overall: summarise(services),
    isExample: true,
    host: { host: 'ben-NUC8i7HVK', cpuPercent: 14, memPercent: 46, memUsedGiB: 14.6, memTotalGiB: 31.2, diskPercent: 58, diskUsedGiB: 268, diskTotalGiB: 465, tempC: 52, loadAvg: [0.62, 0.71, 0.66], uptimeSeconds: 12 * 86400 + 4 * 3600, agentStatus: 'up' },
    stacks, services,
    doctor: {
      source: 'hermes doctor', ranAt: minsAgo(17), durationMs: 4200,
      checks: [
        { id: 'config', title: 'קובץ הגדרות נטען', result: 'pass' },
        { id: 'telegram', title: 'חיבור לטלגרם', result: 'pass' },
        { id: 'mcp', title: 'Command Center MCP זמין', result: 'pass' },
        { id: 'sessions', title: 'מאגר שיחות תקין', result: 'pass' },
        { id: 'disk', title: 'מקום פנוי בדיסק', result: 'pass', detail: '197 GiB פנויים' },
      ],
    },
    incidents: [
      { id: 'i1', serviceId: 'telegram-browser', title: 'Telegram Browser לא הגיב', severity: 'down', startedAt: minsAgo(60 * 20), resolvedAt: minsAgo(60 * 20 - 3) },
    ],
    sources: [
      { id: 'kuma', label: 'Uptime Kuma', ok: true, fetchedAt: minsAgo(0) },
      { id: 'beszel', label: 'Beszel', ok: true, fetchedAt: minsAgo(0) },
      { id: 'doctor', label: 'doctor', ok: true, fetchedAt: minsAgo(17) },
      { id: 'docker', label: 'Docker', ok: true, fetchedAt: minsAgo(0) },
    ],
  };
}

function degraded(): StatusSnapshot {
  const s = healthy();
  const set = (id: string, patch: Partial<ServiceStatus>) => {
    const svc = s.services.find(x => x.id === id)!;
    Object.assign(svc, patch);
  };
  set('jellyfin', { health: 'down', note: 'הקונטיינר נופל ועולה מחדש (restart loop)', container: { name: 'jellyfin', state: 'restarting', restarts24h: 7 }, kuma: { monitorName: 'Jellyfin :8096', type: 'http', uptime24hPercent: 91.3, heartbeats: hb('111111111111111111111110000000') } });
  set('telegram-downloader', { health: 'degraded', note: 'זמן תגובה גבוה', kuma: { monitorName: 'TG downloader :8787', type: 'http', responseTimeMs: 2350, uptime24hPercent: 99.2, heartbeats: hb('111111111111111111112212222222') } });
  set('home-assistant', { health: 'maintenance', note: 'חלון תחזוקה – עדכון HAOS' });
  s.services = [...s.services];
  s.overall = summarise(s.services);
  s.host = { ...s.host!, cpuPercent: 87, memPercent: 82, memUsedGiB: 25.6, diskPercent: 91, diskUsedGiB: 423, tempC: 81, loadAvg: [6.1, 5.4, 3.9] };
  s.doctor = {
    ...s.doctor!, ranAt: minsAgo(4),
    checks: [
      { id: 'config', title: 'קובץ הגדרות נטען', result: 'pass' },
      { id: 'telegram', title: 'חיבור לטלגרם', result: 'pass' },
      { id: 'mcp', title: 'Command Center MCP זמין', result: 'pass' },
      { id: 'sessions', title: 'מאגר שיחות תקין', result: 'warn', detail: '2 קבצי session לא נטענו' },
      { id: 'disk', title: 'מקום פנוי בדיסק', result: 'fail', detail: 'רק 42 GiB פנויים (9%)' },
    ],
  };
  s.incidents = [
    { id: 'i3', serviceId: 'jellyfin', title: 'Jellyfin לא זמין', severity: 'down', startedAt: minsAgo(7) },
    { id: 'i2', serviceId: 'telegram-downloader', title: 'Telegram Downloader איטי', severity: 'degraded', startedAt: minsAgo(16) },
    ...s.incidents,
  ];
  return s;
}

const delay = (ms: number, signal?: AbortSignal) => new Promise<void>((res, rej) => {
  const t = setTimeout(res, ms);
  signal?.addEventListener('abort', () => { clearTimeout(t); rej(new DOMException('aborted', 'AbortError')); });
});

export class MockStatusSource implements StatusSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  constructor(private scenario: Scenario) {}
  async fetchSnapshot(signal?: AbortSignal): Promise<StatusSnapshot> {
    if (this.scenario === 'loading') { await delay(1e9, signal); }
    await delay(350, signal);
    if (this.scenario === 'error') throw new Error('proxy returned 502: Uptime Kuma unreachable');
    if (this.scenario === 'offline') throw new TypeError('Failed to fetch');
    if (this.scenario === 'stale') {
      const s = healthy();
      s.generatedAt = minsAgo(23);
      s.sources = s.sources.map(x => x.id === 'beszel' ? { ...x, ok: false, error: 'timeout', fetchedAt: minsAgo(23) } : x);
      return s;
    }
    return this.scenario === 'degraded' ? degraded() : healthy();
  }
}
