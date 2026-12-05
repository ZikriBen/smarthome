/** Same-origin fetch wrapper for the home-app proxy: cookie session, CSRF double-submit, problem+json errors. */
export const API = '/api/v1';

export interface Problem { type?: string; title: string; status: number; code: string; detail?: string; requestId?: string; retryAfter?: number; [k: string]: unknown }
export class ApiError extends Error {
  constructor(public problem: Problem) { super(problem.detail || problem.title); }
  get status() { return this.problem.status; } get code() { return this.problem.code; }
}

export function csrfToken(): string { return document.cookie.split('; ').find(c => c.startsWith('hs_csrf='))?.slice(8) ?? ''; }

export async function api<T>(path: string, init: RequestInit & { json?: unknown; idempotencyKey?: string } = {}): Promise<T> {
  const method = (init.method ?? (init.json !== undefined ? 'POST' : 'GET')).toUpperCase();
  const headers = new Headers(init.headers);
  headers.set('accept', 'application/json');
  if (init.json !== undefined) headers.set('content-type', 'application/json');
  if (method !== 'GET' && method !== 'HEAD') headers.set('x-csrf-token', csrfToken());
  if (init.idempotencyKey) headers.set('idempotency-key', init.idempotencyKey);
  let r: Response;
  try { r = await fetch(API + path, { ...init, method, headers, credentials: 'same-origin', body: init.json !== undefined ? JSON.stringify(init.json) : init.body }); }
  catch (e) { throw new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network', detail: String(e) }); }
  if (r.status === 204) return undefined as T;
  const ct = r.headers.get('content-type') ?? '';
  const body = ct.includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) {
    const p: Problem = body && body.code ? body : { title: r.statusText || 'שגיאה', status: r.status, code: `http_${r.status}` };
    if (!p.retryAfter && r.headers.get('retry-after')) p.retryAfter = Number(r.headers.get('retry-after'));
    throw new ApiError(p);
  }
  return body as T;
}

/** Exponential backoff with jitter: 1s, 2s, 4s … max 30s. */
export const backoff = (attempt: number) => Math.min(30_000, 1000 * 2 ** attempt) * (0.75 + Math.random() * 0.5);
