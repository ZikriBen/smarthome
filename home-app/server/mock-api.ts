/**
 * DEV MOCK of the home-app backend proxy (contract: docs/api-contract.md, docs/openapi.yaml).
 * Runs as Vite middleware in `vite` and `vite preview` (see vite.config.ts). In-memory, single user, EXAMPLE DATA.
 * Mock-only credentials (not secrets, documented): username `ben`, password `demo-only`, TOTP `123456`; any passkey assertion is accepted.
 * Never deploy this. The real proxy (עילוי של הבית) talks to Hermes api_server + command-center instead of these fixtures.
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import { randomBytes, randomUUID } from 'node:crypto';
import { conversation, convs, telegramThread, ago, inMin } from '../src/chat/fixtures';
import { scriptFor, tokens } from '../src/chat/scripts';
import { applyActivity, settleActivity } from '../src/chat/runActivity';
import { MockStatusSource } from '../src/data/mock';
import type { Approval, Attachment, Conversation, Message, OtpStatus, Part, ServerEvent } from '../src/chat/types';
import { LIMITS, kindOf, pdfPages, isEncryptedPdf, validate } from '../src/chat/attachments';

type Req = IncomingMessage & { body?: any }; type Res = ServerResponse; type Next = (err?: unknown) => void;
const BASE = '/api/v1';
const MOCK_USER = { id: 'u_ben', username: 'ben', displayName: 'בן' };
const MOCK_PASSWORD = 'demo-only', MOCK_TOTP = '123456';
const SESSION_TTL = 30 * 864e5, PRE_TTL = 5 * 60e3, LOCK_AFTER = 5, LOCK_MS = 15 * 60e3;

// ---------------- state ----------------
const authSessions = new Map<string, { id: string; csrf: string; createdAt: number; expiresAt: number; method: 'passkey' | 'password+totp' }>();
const preAuth = new Map<string, { username: string; expiresAt: number }>();
const failures = new Map<string, { n: number; lockedUntil?: number }>();
const challenges = new Map<string, { challenge: string; expiresAt: number }>();
const sendRate = new Map<string, number[]>();
const idempotency = new Map<string, { status: number; body: unknown }>();

const sessions = new Map<string, Conversation>(convs().map(c => [c.id, { ...c }]));
const messages = new Map<string, Message[]>();
const approvals = new Map<string, Approval>();
const otps = new Map<string, OtpStatus>();
const runs = new Map<string, { sid: string; mid: string; cancelled: boolean }>();
const uploads = new Map<string, { att: Attachment; bytes: Buffer; owner: string; sent: boolean; at: number }>();
function seed() {
  const c1 = conversation('default').map(m => m.status === 'streaming' ? { ...m, sessionId: 'c1', status: 'done' as const, activity: settleActivity(m.activity, ago(0.5), 'done') } : { ...m, sessionId: 'c1' });
  // m4 in the fixture is mid-stream; in history it is a finished turn waiting on the OTP
  messages.set('c1', c1);
  messages.set('c2', [{ id: 'c2m1', sessionId: 'c2', role: 'user', createdAt: ago(60 * 20 + 2), status: 'done', parts: [{ kind: 'text', md: 'תבנה עגלה ברמי לוי מהרשימה' }] },
    { id: 'c2m2', sessionId: 'c2', role: 'assistant', createdAt: ago(60 * 20), status: 'done', parts: [{ kind: 'text', md: 'העגלה מוכנה: **13 פריטים, ₪287.40**. לא ביצעתי תשלום.' }] }]);
  messages.set('c3', [{ id: 'c3m1', sessionId: 'c3', role: 'assistant', createdAt: ago(60 * 24 * 4), status: 'done', parts: [{ kind: 'text', md: 'סה״כ ספטמבר: **₪14,230**. 3 חריגות: מסעדות, דלק, מנויים.' }] }]);
  messages.set('tg', telegramThread().map(m => ({ ...m, sessionId: 'tg' })));
  messages.set('cr', [{ id: 'crm1', sessionId: 'cr', role: 'assistant', createdAt: ago(60 * 15), status: 'done', parts: [{ kind: 'text', md: 'בוקר טוב. 14/14 שירותים תקינים, 3 הורדות הושלמו בלילה.' }] }]);
  for (const ms of messages.values()) for (const m of ms) for (const p of m.parts) {
    if (p.kind === 'approval') approvals.set(p.approval.id, { ...p.approval, sessionId: m.sessionId });
    if (p.kind === 'otp') otps.set(p.otp.id, { ...p.otp, sessionId: m.sessionId });
  }
}
seed();

// ---------------- SSE event log (resumable) ----------------
let seq = 0; const log: { id: number; ev: ServerEvent | { type: 'status.snapshot'; snapshot: unknown } }[] = [];
const clients = new Set<Res>();
function publish(ev: ServerEvent | { type: 'status.snapshot'; snapshot: unknown }) {
  const e = { id: ++seq, ev }; log.push(e); if (log.length > 1000) log.shift();
  for (const c of clients) writeEvent(c, e);
}
function writeEvent(res: Res, e: { id: number; ev: { type: string } }) { const { type, ...data } = e.ev as any; res.write(`id: ${e.id}\nevent: ${type}\ndata: ${JSON.stringify(data)}\n\n`); }
// approvals expire on the server (command-center TTL) → event
setInterval(() => { const now = Date.now(); for (const a of approvals.values()) if (a.state === 'pending' && Date.parse(a.expiresAt) < now) { a.state = 'expired'; publish({ type: 'approval.updated', approval: a }); }
  for (const o of otps.values()) if (o.state === 'pending' && Date.parse(o.expiresAt) < now) { o.state = 'expired'; o.at = new Date().toISOString(); publish({ type: 'otp.updated', otp: o }); } }, 5000).unref?.();

// ---------------- helpers ----------------
const cookies = (req: Req) => Object.fromEntries((req.headers.cookie ?? '').split(/;\s*/).filter(Boolean).map(c => { const i = c.indexOf('='); return [c.slice(0, i), decodeURIComponent(c.slice(i + 1))]; }));
const secure = (req: Req) => (req.headers['x-forwarded-proto'] ?? '') === 'https';
function setCookie(res: Res, req: Req, name: string, value: string, o: { httpOnly?: boolean; maxAge?: number; path?: string }) {
  const parts = [`${name}=${encodeURIComponent(value)}`, `Path=${o.path ?? '/'}`, 'SameSite=Strict'];
  if (o.httpOnly) parts.push('HttpOnly'); if (secure(req)) parts.push('Secure'); if (o.maxAge != null) parts.push(`Max-Age=${Math.floor(o.maxAge / 1000)}`);
  const prev = res.getHeader('set-cookie'); res.setHeader('set-cookie', [...(Array.isArray(prev) ? prev : prev ? [String(prev)] : []), parts.join('; ')]);
}
function send(res: Res, status: number, body?: unknown, headers: Record<string, string> = {}) {
  res.statusCode = status; for (const [k, v] of Object.entries(headers)) res.setHeader(k, v);
  res.setHeader('cache-control', 'no-store'); res.setHeader('x-request-id', randomUUID());
  if (body === undefined) return res.end();
  res.setHeader('content-type', status >= 400 ? 'application/problem+json' : 'application/json'); res.end(JSON.stringify(body));
}
const problem = (res: Res, status: number, code: string, title: string, extra: Record<string, unknown> = {}) =>
  send(res, status, { type: `https://home.local/problems/${code}`, title, status, code, requestId: randomUUID(), ...extra }, extra.retryAfter ? { 'retry-after': String(extra.retryAfter) } : {});
async function readBody(req: Req) {
  if (req.method === 'GET' || req.method === 'HEAD') return undefined;
  const chunks: Buffer[] = []; let size = 0;
  for await (const c of req) { size += (c as Buffer).length; if (size > 64 * 1024) throw Object.assign(new Error('too large'), { status: 413 }); chunks.push(c as Buffer); }
  const raw = Buffer.concat(chunks).toString('utf8'); if (!raw) return {};
  try { return JSON.parse(raw); } catch { throw Object.assign(new Error('bad json'), { status: 400 }); }
}
const sid = () => randomBytes(24).toString('base64url');
const delay = (ms: number) => new Promise(r => setTimeout(r, ms));
const failKey = (req: Req, u: string) => `${u}|${req.socket.remoteAddress}`;
function newSession(res: Res, req: Req, method: 'passkey' | 'password+totp') {
  const id = sid(), csrf = sid(); const s = { id, csrf, createdAt: Date.now(), expiresAt: Date.now() + SESSION_TTL, method };
  authSessions.set(id, s);
  setCookie(res, req, 'hs_session', id, { httpOnly: true, maxAge: SESSION_TTL });
  setCookie(res, req, 'hs_csrf', csrf, { maxAge: SESSION_TTL }); // readable by JS: double-submit CSRF token
  return me(s);
}
const me = (s: { id: string; csrf: string; createdAt: number; expiresAt: number; method: any }) => ({ user: MOCK_USER, session: { id: s.id.slice(0, 8), createdAt: new Date(s.createdAt).toISOString(), expiresAt: new Date(s.expiresAt).toISOString(), method: s.method }, csrfToken: s.csrf });

// ---------------- simulated Hermes run ----------------
async function runAssistant(sessionId: string, text: string, runId: string, mid: string, atts: Attachment[] = []) {
  const r = runs.get(runId)!; const t = text.toLowerCase();
  const msg = () => messages.get(sessionId)!.find(m => m.id === mid)!;
  const now = () => new Date().toISOString();
  /** publish an event AND apply it to the stored message, exactly like the browser reducer does */
  const ev = (e: ServerEvent) => { const m = msg(); const i = messages.get(sessionId)!.indexOf(m); messages.get(sessionId)![i] = applyActivity(m, e); publish(e); };
  const setPart = (i: number, value: Part) => { msg().parts[i] = value; publish({ type: 'message.part', sessionId, messageId: mid, part: i, value }); };
  const stream = async (i: number, s: string, chunk: 'word' | 'all' = 'word') => {
    for (const w of chunk === 'all' ? [s] : tokens(s)) { if (r.cancelled) return; const m = msg(); const p = m.parts[i]; m.parts[i] = { kind: 'text', md: (p && p.kind === 'text' ? p.md : '') + w }; m.status = 'streaming';
      ev({ type: 'message.delta', sessionId, messageId: mid, part: i, text: w }); await delay(34 + (w.length > 6 ? 14 : 0)); } };
  const done = (status: 'done' | 'error' | 'cancelled', error?: string) => { if (msg().status === 'cancelled') return; msg().status = status; msg().error = error; ev({ type: 'message.completed', sessionId, messageId: mid, status, error }); touch(sessionId, text); };
  const started = new Map<string, number>(); const sid8 = mid.slice(-6);
  const toolStart = (id: string, title: string, tool: string, args?: string, origin: 'upstream' | 'synthesized' = 'upstream', note?: string) => {
    started.set(id, Date.now()); ev({ type: 'tool.start', sessionId, messageId: mid, step: { id: `${sid8}-${id}`, kind: 'tool', title, tool, args, state: 'running', startedAt: now(), origin, note } }); };
  const toolEnd = (id: string, status: 'succeeded' | 'failed', o: { detail?: string; error?: string; approvalId?: string } = {}) =>
    ev({ type: 'tool.end', sessionId, messageId: mid, stepId: `${sid8}-${id}`, status, endedAt: now(), durationMs: Date.now() - (started.get(id) ?? Date.now()), ...o });
  const reasoning = async (id: string, title: string, detail?: string) => {
    ev({ type: 'reasoning.step', sessionId, messageId: mid, step: { id: `${sid8}-${id}`, kind: 'reasoning', title, state: 'running', startedAt: now(), origin: 'upstream' } });
    if (detail) for (const w of tokens(detail)) { if (r.cancelled) return; ev({ type: 'reasoning.delta', sessionId, messageId: mid, stepId: `${sid8}-${id}`, text: w }); await delay(45); }
  };
  await delay(350); if (r.cancelled) return;

  if (!atts.length && /פועלים|הוצאות|דוח|cal/.test(t)) {
    await reasoning('r1', 'מוריד דוח חודשי מהפועלים', 'צריך להתחבר לבנק עם הפרופיל השמור. הבנק ישלח SMS, וה-relay בטלגרם יעביר אותו.');
    toolStart('k1', 'הפועלים · דוח חודשי', 'cc.hapoalim_run', 'month="2026-09", profile="ben"');
    await stream(0, 'מתחבר לבנק הפועלים. הקוד מה-SMS יגיע אוטומטית דרך הבוט בטלגרם.'); if (r.cancelled) return;
    const o: OtpStatus = { id: 'o' + randomBytes(4).toString('hex'), site: 'hapoalim', siteLabel: 'בנק הפועלים', sessionId, requestedAt: now(), expiresAt: new Date(Date.now() + 180e3).toISOString(), state: 'pending' };
    otps.set(o.id, o); setPart(1, { kind: 'otp', otp: o });
    await delay(6000); if (r.cancelled) return; Object.assign(o, { state: 'received', at: now() }); publish({ type: 'otp.updated', otp: o });
    await delay(1500); Object.assign(o, { state: 'used', at: now() }); publish({ type: 'otp.updated', otp: o });
    toolEnd('k1', 'succeeded', { detail: '212 תנועות · נשמר בארכיון' });
    await stream(2, 'הדוח של ספטמבר ירד: **₪14,230**, 212 תנועות. שמרתי אותו בארכיון.'); return done('done');
  }
  let part = 0; const pendingApproval: Approval[] = [];
  for (const op of scriptFor(text, atts)) {
    if (r.cancelled) return;
    if (op.t === 'wait') await delay(op.ms);
    else if (op.t === 'reasoning') await reasoning(op.id, op.title, op.detail);
    else if (op.t === 'phase') ev({ type: 'phase', sessionId, messageId: mid, step: { id: `${sid8}-${op.id}`, kind: 'phase', title: op.title, state: 'running', startedAt: now(), origin: op.origin ?? 'synthesized' } });
    else if (op.t === 'tool') toolStart(op.id, op.title, op.tool, op.args, op.origin, op.note);
    else if (op.t === 'toolEnd') {
      let approvalId: string | undefined;
      if (op.approval) {
        const a: Approval = { id: randomBytes(9).toString('hex'), shortId: '', sessionId, ...op.approval, createdAt: now(), expiresAt: inMin(15), state: 'pending' };
        a.shortId = a.id.slice(0, 4); approvals.set(a.id, a); approvalId = a.id; pendingApproval.push(a);
      }
      toolEnd(op.id, op.status, { detail: op.detail, error: op.error, approvalId });
    }
    else if (op.t === 'text') { await stream(part++, op.md, op.chunk); }
    else if (op.t === 'fail') return done('error', op.error);
  }
  if (r.cancelled) return;
  for (const a of pendingApproval.splice(0)) {
    setPart(part++, { kind: 'approval', approval: a });
    const s = sessions.get(sessionId)!; s.pending = (s.pending ?? 0) + 1; publish({ type: 'session.updated', session: s });
  }
  done('done');
}
function touch(id: string, preview: string) { const s = sessions.get(id); if (!s) return; s.updatedAt = new Date().toISOString(); s.preview = preview.slice(0, 80); if (s.title === 'שיחה חדשה') s.title = preview.slice(0, 40); publish({ type: 'session.updated', session: s }); }

// ---------------- router ----------------
type Ctx = { req: Req; res: Res; url: URL; params: string[]; session?: ReturnType<typeof authSessions.get> };
type Handler = (c: Ctx) => unknown | Promise<unknown>;
const routes: { m: string; re: RegExp; auth: boolean; h: Handler }[] = [];
const route = (m: string, path: string, h: Handler, auth = true) => routes.push({ m, re: new RegExp('^' + BASE + path.replace(/:\w+/g, '([^/]+)') + '$'), auth, h });

route('GET', '/health', ({ res }) => send(res, 200, { ok: true, mock: true, upstreams: { hermes: 'mock', commandCenter: 'mock' } }), false);

// auth
route('GET', '/auth/me', ({ res, session }) => send(res, 200, me(session!)));
route('POST', '/auth/passkey/options', ({ res }) => {
  const challengeId = randomUUID(), challenge = randomBytes(32).toString('base64url'); challenges.set(challengeId, { challenge, expiresAt: Date.now() + 120e3 });
  send(res, 200, { challengeId, publicKey: { challenge, rpId: 'localhost', timeout: 60000, userVerification: 'required', allowCredentials: [] } });
}, false);
route('POST', '/auth/passkey/verify', ({ req, res }) => {
  const { challengeId, credential } = req.body ?? {}; const ch = challenges.get(challengeId); challenges.delete(challengeId);
  if (!ch || ch.expiresAt < Date.now()) return problem(res, 400, 'challenge_expired', 'פג תוקף האתגר, נסה שוב');
  if (!credential?.response?.signature) return problem(res, 400, 'validation_failed', 'חסרים נתוני מפתח הגישה');
  // MOCK: a real proxy verifies the assertion (origin, rpIdHash, signCount, signature) against the stored credential public key.
  send(res, 200, newSession(res, req, 'passkey'));
}, false);
route('POST', '/auth/password', ({ req, res }) => {
  const { username, password } = req.body ?? {}; const k = failKey(req, String(username)); const f = failures.get(k) ?? { n: 0 };
  if (f.lockedUntil && f.lockedUntil > Date.now()) return problem(res, 423, 'locked', 'הכניסה בסיסמה נעולה זמנית', { retryAfter: Math.ceil((f.lockedUntil - Date.now()) / 1000) });
  if (username !== MOCK_USER.username || password !== MOCK_PASSWORD) {
    f.n++; if (f.n >= LOCK_AFTER) { f.lockedUntil = Date.now() + LOCK_MS; f.n = 0; failures.set(k, f); return problem(res, 423, 'locked', 'הכניסה בסיסמה נעולה זמנית', { retryAfter: LOCK_MS / 1000 }); }
    failures.set(k, f); return problem(res, 401, 'invalid_credentials', 'שם המשתמש או הסיסמה שגויים', { attemptsLeft: LOCK_AFTER - f.n });
  }
  failures.delete(k); const pre = sid(); preAuth.set(pre, { username, expiresAt: Date.now() + PRE_TTL });
  setCookie(res, req, 'hs_pre', pre, { httpOnly: true, maxAge: PRE_TTL, path: BASE + '/auth' }); send(res, 200, { next: 'totp' });
}, false);
route('POST', '/auth/totp', ({ req, res }) => {
  const pre = preAuth.get(cookies(req).hs_pre); if (!pre || pre.expiresAt < Date.now()) return problem(res, 401, 'unauthenticated', 'יש להתחיל מחדש את הכניסה');
  if (!/^\d{6}$/.test(String(req.body?.code ?? ''))) return problem(res, 400, 'validation_failed', 'קוד בן 6 ספרות');
  if (req.body.code !== MOCK_TOTP) return problem(res, 401, 'totp_invalid', 'הקוד שגוי או שפג תוקפו');
  preAuth.delete(cookies(req).hs_pre); setCookie(res, req, 'hs_pre', '', { httpOnly: true, maxAge: 0, path: BASE + '/auth' });
  send(res, 200, newSession(res, req, 'password+totp'));
}, false);
route('POST', '/auth/logout', ({ req, res, session }) => { authSessions.delete(session!.id); setCookie(res, req, 'hs_session', '', { httpOnly: true, maxAge: 0 }); setCookie(res, req, 'hs_csrf', '', { maxAge: 0 }); send(res, 204); });

// chat
route('GET', '/chat/sessions', ({ res, url }) => {
  const want = (url.searchParams.get('source') ?? 'web').split(',');
  send(res, 200, { items: [...sessions.values()].filter(s => want.includes(s.source)).sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)) });
});
route('POST', '/chat/sessions', ({ res }) => {
  const s: Conversation = { id: 'w_' + randomBytes(6).toString('hex'), title: 'שיחה חדשה', updatedAt: new Date().toISOString(), preview: '', source: 'web' };
  sessions.set(s.id, s); messages.set(s.id, []); send(res, 201, s);
});
route('PATCH', '/chat/sessions/:id', ({ req, res, params: [id] }) => {
  const s = sessions.get(id); if (!s) return problem(res, 404, 'not_found', 'השיחה לא נמצאה');
  if (s.readOnly) return problem(res, 409, 'read_only_session', 'שיחת טלגרם/cron היא לקריאה בלבד');
  const title = String(req.body?.title ?? '').replace(/\s+/g, ' ').trim();
  if (!title || title.length > 80) return problem(res, 400, 'validation_failed', 'שם ריק או ארוך מדי');
  s.title = title; publish({ type: 'session.updated', session: s }); send(res, 200, s);
});
route('DELETE', '/chat/sessions/:id', ({ res, params: [id] }) => {
  const s = sessions.get(id); if (!s) return problem(res, 404, 'not_found', 'השיחה לא נמצאה');
  if (s.readOnly) return problem(res, 403, 'not_kit_session', 'אפשר למחוק רק שיחות שנפתחו באתר');
  sessions.delete(id); messages.delete(id); publish({ type: 'session.deleted', sessionId: id }); send(res, 200, { id, deleted: true });
});
route('GET', '/chat/sessions/:id/messages', ({ res, url, params: [id] }) => {
  if (!sessions.has(id)) return problem(res, 404, 'not_found', 'השיחה לא נמצאה');
  const all = messages.get(id) ?? []; const limit = Math.min(100, Number(url.searchParams.get('limit') ?? 50)); const before = url.searchParams.get('before');
  const end = before ? all.findIndex(m => m.id === before) : all.length; const start = Math.max(0, end - limit);
  send(res, 200, { items: all.slice(start, end), nextBefore: start > 0 ? all[start].id : undefined });
});
route('POST', '/chat/sessions/:id/messages', async ({ req, res, params: [id], session }) => {
  const s = sessions.get(id); if (!s) return problem(res, 404, 'not_found', 'השיחה לא נמצאה');
  if (s.readOnly) return problem(res, 409, 'read_only_session', 'שיחת טלגרם/cron היא לקריאה בלבד');
  const text = String(req.body?.text ?? '').trim();
  const ids: string[] = Array.isArray(req.body?.attachmentIds) ? req.body.attachmentIds.map(String) : [];
  if (ids.length > LIMITS.maxFiles) return problem(res, 400, 'too_many_files', `עד ${LIMITS.maxFiles} קבצים בהודעה`);
  const ups = ids.map(i => uploads.get(i));
  if (ups.some(u => !u || u.owner !== session!.id)) return problem(res, 400, 'unknown_upload', 'קובץ מצורף לא נמצא או שפג תוקפו. צרף אותו שוב');
  if ((!text && !ids.length) || text.length > 8000) return problem(res, 400, 'validation_failed', 'הודעה ריקה או ארוכה מדי');
  const key = String(req.headers['idempotency-key'] ?? req.body?.clientMessageId ?? '');
  const prev = key && idempotency.get(key); if (prev) return send(res, prev.status, prev.body);
  const now = Date.now(); const w = (sendRate.get(session!.id) ?? []).filter(t => now - t < 60e3);
  if (w.length >= 20) return problem(res, 429, 'rate_limited', 'יותר מדי הודעות', { retryAfter: Math.ceil((w[0] + 60e3 - now) / 1000) });
  w.push(now); sendRate.set(session!.id, w);
  if ([...runs.values()].some(r => r.sid === id && !r.cancelled && messages.get(id)!.find(m => m.id === r.mid)?.status?.match(/thinking|streaming/))) return problem(res, 409, 'run_active', 'בבא בוט עדיין עונה בשיחה הזו');
  const atts = ups.map(u => { u!.sent = true; return u!.att; });
  const user: Message = { id: 'm_' + randomBytes(6).toString('hex'), clientId: key || undefined, sessionId: id, role: 'user', createdAt: new Date().toISOString(), status: 'done',
    parts: [...(atts.length ? [{ kind: 'attachments' as const, items: atts }] : []), ...(text ? [{ kind: 'text' as const, md: text }] : [])] };
  const runId = 'run_' + randomBytes(6).toString('hex'); const mid = 'm_' + randomBytes(6).toString('hex');
  const asst: Message = { id: mid, runId, sessionId: id, role: 'assistant', createdAt: new Date().toISOString(), status: 'thinking', parts: [] };
  messages.get(id)!.push(user, asst); runs.set(runId, { sid: id, mid, cancelled: false });
  publish({ type: 'message.created', message: user }); publish({ type: 'message.created', message: asst });
  const body = { runId, message: user, assistantMessageId: mid };
  if (key) idempotency.set(key, { status: 202, body });
  runAssistant(id, text, runId, mid, atts);
  if (String(req.headers.accept).includes('text/event-stream')) return streamRun(req, res, runId, seq - 2); // optional direct stream of this run
  send(res, 202, body, { location: `${BASE}/chat/runs/${runId}` });
});
route('POST', '/chat/runs/:id/cancel', ({ res, params: [id] }) => {
  const r = runs.get(id); if (!r) return problem(res, 404, 'not_found', 'הריצה לא נמצאה');
  const m = messages.get(r.sid)!.find(x => x.id === r.mid)!; if (!/thinking|streaming/.test(m.status ?? '')) return problem(res, 409, 'run_not_active', 'הריצה כבר הסתיימה');
  r.cancelled = true; m.status = 'cancelled'; publish({ type: 'message.completed', sessionId: r.sid, messageId: r.mid, status: 'cancelled' }); send(res, 202, { runId: id, status: 'cancelling' });
});
route('GET', '/chat/runs/:id/events', ({ req, res, url, params: [id] }) => { if (!runs.has(id)) return problem(res, 404, 'not_found', 'הריצה לא נמצאה'); streamRun(req, res, id, Number(url.searchParams.get('after') ?? req.headers['last-event-id'] ?? 0)); });
function streamRun(req: Req, res: Res, runId: string, after: number) {
  const r = runs.get(runId)!; sseHead(res);
  const mine = (e: { ev: any }) => (e.ev.messageId === r.mid) || (e.ev.message?.id === r.mid);
  for (const e of log) if (e.id > after && mine(e)) writeEvent(res, e);
  const iv = setInterval(() => { for (const e of log) if (e.id > after && mine(e)) { writeEvent(res, e); after = e.id; if ((e.ev as any).type === 'message.completed') { clearInterval(iv); res.end(); } } }, 100);
  req.on('close', () => clearInterval(iv));
}

// uploads (v1.2). Real proxy: stores bytes (tmp volume, 24 h TTL for unsent), downsizes images, extracts PDF text; Hermes gets image_url / text parts.
const MAGIC: [string, (b: Buffer) => boolean][] = [
  ['image/png', b => b.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))],
  ['image/jpeg', b => b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff],
  ['image/gif', b => b.subarray(0, 4).toString('latin1') === 'GIF8'],
  ['image/webp', b => b.subarray(0, 4).toString('latin1') === 'RIFF' && b.subarray(8, 12).toString('latin1') === 'WEBP'],
  ['application/pdf', b => b.subarray(0, 5).toString('latin1') === '%PDF-']];
function parseMultipart(raw: Buffer, ct: string) {
  const bnd = ct.match(/boundary=(?:"([^"]+)"|([^;]+))/i); if (!bnd) return null;
  const sep = Buffer.from('--' + (bnd[1] ?? bnd[2])); let i = raw.indexOf(sep);
  while (i >= 0) {
    const start = i + sep.length + 2; const next = raw.indexOf(sep, start); if (next < 0) break;
    const head = raw.subarray(start, raw.indexOf('\r\n\r\n', start)).toString('utf8');
    const bodyStart = raw.indexOf('\r\n\r\n', start) + 4; const body = raw.subarray(bodyStart, next - 2);
    const name = head.match(/name="([^"]*)"/)?.[1]; const filename = head.match(/filename\*=UTF-8''([^;\r\n]+)/i)?.[1] ?? head.match(/filename="([^"]*)"/)?.[1];
    if (name === 'file' && filename != null) return { filename: decodeURIComponent(filename), type: head.match(/content-type:\s*([^\r\n;]+)/i)?.[1]?.trim() ?? '', body };
    i = next;
  }
  return null;
}
async function readRaw(req: Req, max: number) {
  const chunks: Buffer[] = []; let size = 0;
  for await (const c of req) { size += (c as Buffer).length; if (size > max) return null; chunks.push(c as Buffer); }
  return Buffer.concat(chunks);
}
route('POST', '/chat/uploads', async ({ req, res, session }) => {
  if (!String(req.headers['content-type']).startsWith('multipart/form-data')) return problem(res, 415, 'unsupported_media_type', 'נדרש multipart/form-data');
  const raw = await readRaw(req, LIMITS.imageBytes + 64 * 1024); if (!raw) return problem(res, 413, 'too_large', `הקובץ גדול מדי. עד ${LIMITS.imageBytes / 1024 / 1024} MB`);
  const f = parseMultipart(raw, String(req.headers['content-type'])); if (!f) return problem(res, 400, 'validation_failed', 'חסר שדה file');
  const mine = [...uploads.values()].filter(u => u.owner === session!.id && !u.sent);
  const err = validate({ name: f.filename, type: f.type, size: f.body.length }, mine.length >= LIMITS.maxFiles ? mine.map(u => ({ size: u.att.size })) : []);
  if (err) return problem(res, /גדול|סך/.test(err) ? 413 : /עד \d+ קבצים/.test(err) ? 409 : 415, /גדול|סך/.test(err) ? 'too_large' : /קבצים/.test(err) ? 'too_many_files' : 'unsupported_type', err);
  const sniffed = MAGIC.find(([, t]) => t(f.body))?.[0];
  if (!sniffed || kindOf(sniffed) !== kindOf(f.type, f.filename)) return problem(res, 415, 'type_mismatch', 'תוכן הקובץ לא תואם לסוג שלו');
  if (sniffed === 'application/pdf' && isEncryptedPdf(new Uint8Array(f.body))) return problem(res, 422, 'pdf_encrypted', 'ה-PDF מוגן בסיסמה. הסר את ההגנה ונסה שוב');
  await delay(250); // simulated scan / thumbnail
  const id = 'up_' + randomBytes(8).toString('hex'); const k = kindOf(sniffed)!;
  const att: Attachment = { id, kind: k, name: f.filename.slice(0, 200), mime: sniffed, size: f.body.length, url: `${BASE}/chat/uploads/${id}/content`, expiresAt: new Date(Date.now() + 864e5).toISOString() };
  if (k === 'image') { att.thumbUrl = att.url; const d = imageSize(f.body, sniffed); if (d) Object.assign(att, d); } else att.pages = pdfPages(new Uint8Array(f.body));
  uploads.set(id, { att, bytes: f.body, owner: session!.id, sent: false, at: Date.now() });
  send(res, 201, att);
});
route('GET', '/chat/uploads/:id/content', ({ res, params: [id] }) => {
  const u = uploads.get(id); if (!u) return problem(res, 404, 'not_found', 'הקובץ לא נמצא');
  res.statusCode = 200; res.setHeader('content-type', u.att.mime); res.setHeader('content-length', String(u.bytes.length));
  res.setHeader('content-disposition', `inline; filename*=UTF-8''${encodeURIComponent(u.att.name)}`); res.setHeader('x-content-type-options', 'nosniff');
  res.setHeader('cache-control', 'private, max-age=3600'); res.end(u.bytes);
});
route('DELETE', '/chat/uploads/:id', ({ res, params: [id], session }) => {
  const u = uploads.get(id); if (!u || u.owner !== session!.id) return problem(res, 404, 'not_found', 'הקובץ לא נמצא');
  if (u.sent) return problem(res, 409, 'already_sent', 'הקובץ כבר נשלח'); uploads.delete(id); send(res, 204);
});
function imageSize(b: Buffer, mime: string): { width: number; height: number } | undefined {
  if (mime === 'image/png') return { width: b.readUInt32BE(16), height: b.readUInt32BE(20) };
  if (mime === 'image/gif') return { width: b.readUInt16LE(6), height: b.readUInt16LE(8) };
  if (mime === 'image/jpeg') { let i = 2; while (i < b.length) { if (b[i] !== 0xff) return; const m = b[i + 1]; const len = b.readUInt16BE(i + 2); if (m >= 0xc0 && m <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(m)) return { height: b.readUInt16BE(i + 5), width: b.readUInt16BE(i + 7) }; i += 2 + len; } }
  return undefined;
}

// approvals (proxy → command-center /v1/approvals)
route('GET', '/approvals', ({ res, url }) => { const st = url.searchParams.get('state'); send(res, 200, { items: [...approvals.values()].filter(a => !st || a.state === st) }); });
route('GET', '/approvals/:id', ({ res, params: [id] }) => { const a = approvals.get(id); a ? send(res, 200, a) : problem(res, 404, 'not_found', 'הבקשה לא נמצאה'); });
route('POST', '/approvals/:id/decision', ({ req, res, params: [id] }) => {
  const a = approvals.get(id); if (!a) return problem(res, 404, 'not_found', 'הבקשה לא נמצאה');
  const d = req.body?.decision; if (!['approve', 'deny'].includes(d) || req.body?.via !== 'web') return problem(res, 400, 'validation_failed', 'decision=approve|deny, via=web');
  if (a.state === 'expired' || Date.parse(a.expiresAt) < Date.now()) { a.state = 'expired'; return problem(res, 410, 'expired', 'פג התוקף של הבקשה', { approval: a }); }
  if (a.state !== 'pending') return problem(res, 409, 'already_decided', 'כבר הוחלט', { approval: a });
  Object.assign(a, { state: d === 'approve' ? 'approved' : 'denied', decidedVia: 'web', decidedBy: MOCK_USER.displayName, decidedAt: new Date().toISOString() });
  const s = a.sessionId && sessions.get(a.sessionId); if (s && s.pending) { s.pending--; publish({ type: 'session.updated', session: s }); }
  publish({ type: 'approval.updated', approval: a }); send(res, 200, a);
});

// otp status (proxy → command-center otp inbox METADATA only)
route('GET', '/otp', ({ res, url }) => { const st = url.searchParams.get('state'); send(res, 200, { items: [...otps.values()].filter(o => !st || o.state === st) }); });

// services status (proxy → Uptime Kuma + Beszel + doctor)
route('GET', '/status', async ({ res, url }) => send(res, 200, await new MockStatusSource((url.searchParams.get('scenario') as any) || 'degraded').fetchSnapshot()));

// push (planned)
route('POST', '/push/subscriptions', ({ res }) => problem(res, 501, 'not_implemented', 'Web Push עדיין לא מחובר (נדרש מפתח VAPID בשרת)'));

// events
function sseHead(res: Res) { res.statusCode = 200; res.setHeader('content-type', 'text/event-stream; charset=utf-8'); res.setHeader('cache-control', 'no-store'); res.setHeader('x-accel-buffering', 'no'); res.write('retry: 3000\n\n'); }
route('GET', '/events', ({ req, res, url }) => {
  sseHead(res);
  const last = Number(req.headers['last-event-id'] ?? url.searchParams.get('lastEventId') ?? 0);
  if (last && log.length && last < log[0].id - 1) res.write(`event: resync\ndata: {}\n\n`); // gap too old → client reloads lists
  for (const e of log) if (e.id > last) writeEvent(res, e);
  clients.add(res); const hb = setInterval(() => res.write(`: hb ${Date.now()}\n\n`), 15000);
  req.on('close', () => { clearInterval(hb); clients.delete(res); });
});

// ---- dev-only simulation hooks (never part of the real proxy) ----
route('POST', '/_mock/telegram-decide/:id', ({ req, res, params: [id] }) => {
  const a = approvals.get(id); if (!a) return problem(res, 404, 'not_found', 'no such approval');
  if (a.state !== 'pending') return problem(res, 409, 'already_decided', 'already decided', { approval: a });
  Object.assign(a, { state: req.body?.decision === 'deny' ? 'denied' : 'approved', decidedVia: 'telegram-button', decidedBy: MOCK_USER.displayName, decidedAt: new Date().toISOString() });
  const s = a.sessionId && sessions.get(a.sessionId); if (s && s.pending) { s.pending--; publish({ type: 'session.updated', session: s }); }
  publish({ type: 'approval.updated', approval: a }); send(res, 200, a);
});
route('POST', '/_mock/otp/:id', ({ req, res, params: [id] }) => { const o = otps.get(id); if (!o) return problem(res, 404, 'not_found', 'no such otp'); Object.assign(o, { state: req.body?.state ?? 'received', at: new Date().toISOString() }); publish({ type: 'otp.updated', otp: o }); send(res, 200, o); });
route('POST', '/_mock/drop-connections', ({ res }) => { for (const c of clients) c.destroy(); clients.clear(); send(res, 204); });
route('GET', '/_mock/state', ({ res }) => send(res, 200, { approvals: [...approvals.values()], otps: [...otps.values()], runs: [...runs.entries()], seq }));

export async function mockApi(req: Req, res: Res, next: Next) {
  if (!req.url?.startsWith(BASE + '/')) return next();
  const url = new URL(req.url, 'http://local');
  const r = routes.find(x => x.m === req.method && x.re.test(url.pathname));
  if (!r) return routes.some(x => x.re.test(url.pathname)) ? problem(res, 405, 'method_not_allowed', 'שיטה לא נתמכת') : problem(res, 404, 'not_found', 'אין נתיב כזה');
  try {
    // CSRF: unauthenticated POSTs need same-origin JSON; authenticated mutations need X-CSRF-Token == hs_csrf (double submit) + matching Origin
    if (req.method !== 'GET') {
      const origin = req.headers.origin; const host = req.headers.host;
      if (origin && new URL(origin).host !== host) return problem(res, 403, 'csrf_failed', 'מקור לא מורשה');
      const isUpload = url.pathname === BASE + '/chat/uploads' && req.method === 'POST';
      if (!isUpload && !String(req.headers['content-type'] ?? 'application/json').includes('json') && req.headers['content-length'] !== '0' && req.headers['content-length']) return problem(res, 415, 'unsupported_media_type', 'נדרש application/json');
    }
    req.body = url.pathname === BASE + '/chat/uploads' && req.method === 'POST' ? undefined : await readBody(req);
    const c: Ctx = { req, res, url, params: (url.pathname.match(r.re) ?? []).slice(1).map(decodeURIComponent) };
    if (r.auth) {
      const s = authSessions.get(cookies(req).hs_session);
      if (!s || s.expiresAt < Date.now()) return problem(res, 401, 'unauthenticated', 'נדרשת כניסה');
      if (req.method !== 'GET' && req.headers['x-csrf-token'] !== s.csrf) return problem(res, 403, 'csrf_failed', 'אסימון CSRF חסר או שגוי');
      s.expiresAt = Date.now() + SESSION_TTL; c.session = s; // sliding expiry
    }
    await r.h(c);
  } catch (e: any) { if (!res.headersSent) problem(res, e?.status ?? 500, e?.status === 413 ? 'payload_too_large' : e?.status === 400 ? 'validation_failed' : 'internal', e?.message ?? 'שגיאה'); }
}
