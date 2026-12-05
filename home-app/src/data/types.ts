/**
 * Typed contract between the UI and the data layer.
 * The browser only ever talks to the small backend proxy (`/api/status`),
 * which aggregates Uptime Kuma, Beszel and the doctor run. No tokens in the browser.
 */

/** Normalised health level used everywhere in the UI. */
export type Health = 'ok' | 'degraded' | 'down' | 'maintenance' | 'unknown';

export interface HostMetrics {
  host: string;              // e.g. "ben-NUC8i7HVK"
  cpuPercent: number;        // 0..100
  memPercent: number;        // 0..100
  memUsedGiB: number;
  memTotalGiB: number;
  diskPercent: number;       // root fs
  diskUsedGiB: number;
  diskTotalGiB: number;
  tempC?: number;            // hottest sensor
  loadAvg: [number, number, number];
  uptimeSeconds: number;
  /** Beszel "system status" as reported by the hub. */
  agentStatus: 'up' | 'down' | 'paused' | 'pending';
}

export interface ServiceStatus {
  id: string;                // stable key, e.g. "jellyfin"
  name: string;              // display name (Hebrew/English)
  stack: string;             // compose project / group key, see StackInfo.id
  health: Health;
  /** Uptime Kuma monitor data (if a monitor exists for it). */
  kuma?: {
    monitorName: string;
    type: string;            // http | docker | port | keyword ...
    responseTimeMs?: number;
    uptime24hPercent?: number;
    /** last N heartbeats, newest last: true = up */
    heartbeats?: Health[];
  };
  /** Docker container state, from the proxy (docker socket ro / Beszel containers). */
  container?: { name: string; state: 'running' | 'restarting' | 'exited' | 'paused'; restarts24h?: number; cpuPercent?: number; memMiB?: number };
  url?: string;              // deep-link (tailnet) to the service UI
  note?: string;             // short human explanation of a non-ok state
}

export interface StackInfo { id: string; name: string; icon: string }

export interface DoctorCheck {
  id: string;
  title: string;
  result: 'pass' | 'warn' | 'fail' | 'skip';
  detail?: string;
}

export interface DoctorRun {
  source: string;            // e.g. "hermes doctor"
  ranAt: string;             // ISO timestamp
  durationMs: number;
  checks: DoctorCheck[];
}

export interface Incident {
  id: string;
  serviceId: string;
  title: string;
  severity: 'down' | 'degraded';
  startedAt: string;         // ISO
  resolvedAt?: string;       // ISO, absent = ongoing
}

/** Which upstream sources the proxy could reach for this snapshot. */
export interface SourceState { id: 'kuma' | 'beszel' | 'doctor' | 'docker'; label: string; ok: boolean; fetchedAt: string; error?: string }

export interface StatusSnapshot {
  generatedAt: string;       // ISO, proxy time
  overall: Health;           // computed by the proxy (see summarise())
  host: HostMetrics | null;
  stacks: StackInfo[];
  services: ServiceStatus[];
  doctor: DoctorRun | null;
  incidents: Incident[];
  sources: SourceState[];
  /** true when this snapshot is example data, not the real NUC */
  isExample?: boolean;
}

/** Adapter interface. Mock and real HTTP implementations both satisfy it. */
export interface StatusSource {
  fetchSnapshot(signal?: AbortSignal): Promise<StatusSnapshot>;
  /** Optional push channel (SSE). Returns an unsubscribe function. */
  subscribe?(onSnapshot: (s: StatusSnapshot) => void, onError: (e: unknown) => void): () => void;
}

export function summarise(services: ServiceStatus[]): Health {
  if (services.some(s => s.health === 'down')) return 'down';
  if (services.some(s => s.health === 'degraded' || s.health === 'unknown')) return 'degraded';
  return 'ok';
}
