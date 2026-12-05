/** hidur-shabbat-fe-r1: the ONE file that talks to the Shabbat rows of the kit. Routes + JSON = עילוי's
 *  /workspace/shabbat-r1/CONTRACT.md v0.2: GET /jewish/day, GET /shabbat/tasks, POST /shabbat/tasks/{check,uncheck}, POST /shabbat/template/save (hidur r2: the template editor, shabbat/TemplateEditor.tsx).
 *  Kit rows: shabbat-r1 kit patch (flag-file line `shabbat`); until that is deployed the rows answer 404 and the page shows no list. Wire → normalized shape: shabbat/wire.mjs (pure, tested).
 *  No hide endpoint: hiding the list is UI-only (logic.mjs tasksModel) from the list + candle_lighting the CC returns. */
import { ApiError, csrfToken } from './client';
import { isLive } from '../mode';
import { fromDay, fromTaskList } from '../shabbat/wire.mjs';
import type { HEvent, Tasks, Zmanim } from '../shabbat/logic.mjs';
import { saveBody, templateOf, type Row, type TemplateState } from '../shabbat/template.mjs';
export type { TemplateState };
export { ApiError };

export const ROUTES = { day: '/jewish/day', tasks: '/shabbat/tasks', check: '/shabbat/tasks/check', uncheck: '/shabbat/tasks/uncheck', save: '/shabbat/template/save' } as const;
export interface Today { hebrew_date: string | null; events: HEvent[]; zmanim: Zmanim | null; tasks: Tasks | null; tasksCandle?: number | null }
export interface CheckRes { tasks: Tasks; announced_now: boolean }
export interface ShabbatSource { today(): Promise<Today>; check(instance: string, id: string, checked: boolean, rev: number): Promise<CheckRes> }
/** hidur r2 template editor. save() sends the WHOLE draft + base_rev (= template_rev) and resolves with the server's new template.
 *  409 {"conflict":{"kind":"template"},"list"} → rejects with TemplateConflict carrying the server's current template (from `list`). */
export interface TemplateSource { load(): Promise<TemplateState>; save(baseRev: number, draft: Row[]): Promise<TemplateState> }
export class TemplateConflict extends Error { constructor(public server: TemplateState) { super('template conflict'); } }

/** same as shopping.ts sapi(): CC pass-through error bodies ({"error", "list", …}) are KEPT on the ApiError (client.api keeps only `code`) */
async function sapi<T>(path: string, json?: unknown): Promise<T> {
  const post = json !== undefined; const headers = new Headers({ accept: 'application/json' });
  if (post) { headers.set('content-type', 'application/json'); headers.set('x-csrf-token', csrfToken()); }
  let r: Response;
  try { r = await fetch('/api/v1' + path, { method: post ? 'POST' : 'GET', headers, credentials: 'same-origin', body: post ? JSON.stringify(json) : undefined }); }
  catch (e) { throw new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network', detail: String(e) }); }
  const body = (r.headers.get('content-type') ?? '').includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) { const b = body && typeof body === 'object' && !Array.isArray(body) ? body : {};
    throw new ApiError({ ...b, title: r.statusText || 'שגיאה', status: r.status, code: typeof b.error === 'string' ? b.error : `http_${r.status}` }); }
  return body as T;
}
export function httpSource(): ShabbatSource {
  return {
    async today() {
      // the list keeps working when HA is down (/jewish/day never 5xx for HA trouble; a failed list just means no list)
      const [d, l] = await Promise.all([sapi<unknown>(ROUTES.day), sapi<unknown>(ROUTES.tasks).catch(() => null)]);
      const day = fromDay(d), tl = fromTaskList(l);
      return { ...day, tasks: tl.tasks, tasksCandle: tl.candle };
    },
    async check(_instance, id, checked, rev) {
      const r = await sapi<any>(checked ? ROUTES.check : ROUTES.uncheck, { id, base_rev: rev });
      return { tasks: fromTaskList(r?.list).tasks!, announced_now: r?.announced_now === true };
    },
  };
}
export function httpTemplate(): TemplateSource {
  const need = (l: unknown) => { const t = templateOf(l); if (!t) throw new ApiError({ title: 'תשובה לא צפויה מהשרת', status: 502, code: 'cc_bad_response' }); return t; };
  return {
    async load() { return need(await sapi<unknown>(ROUTES.tasks)); },
    async save(baseRev, draft) {
      try { const r = await sapi<any>(ROUTES.save, saveBody(baseRev, draft)); return need(r?.list); }
      catch (e) {
        const p = e instanceof ApiError ? (e.problem as any) : null, srv = p ? templateOf(p.list) : null;
        if (p && p.status === 409 && p.conflict?.kind === 'template' && srv) throw new TemplateConflict(srv);
        throw e;
      }
    },
  };
}
export async function defaultTemplate(): Promise<TemplateSource> {
  if (isLive()) return httpTemplate();
  const m = await import('../shabbat/examples'); return m.exampleTemplate();
}
/** Is the Shabbat feature on? Live: the kit's /health features.shabbat (off = the 5 routes answer 404). Harness: on. */
let onP: Promise<boolean> | null = null;
export function shabbatEnabled(live = isLive()): Promise<boolean> {
  if (!live) return Promise.resolve(true);
  return onP ??= fetch('/api/v1/health', { credentials: 'same-origin', headers: { accept: 'application/json' } }).then(r => r.json())
    .then((h: any) => h?.features?.shabbat === true, () => { onP = null; return false; });
}
/** dev / harness builds only (isLive() is always true in the production kit build) */
export async function defaultSource(): Promise<ShabbatSource> {
  if (isLive()) return httpSource();
  const m = await import('../shabbat/examples'); return m.exampleSource();
}
