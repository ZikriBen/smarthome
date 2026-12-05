/** MOCK ONLY · contract §5 (pending Ben, not in CC 0021) + §7.4 clarifications. Nothing here is wired to the kit or CC: there is no
 *  fetch / OTP endpoint, and this module never calls fetch(). It holds the shapes + the response mapping the real thing will need,
 *  so the design build can show them honestly.
 *  §7.4: per account per fetch: its own approval_id, its own run_id, at most ONE otp_request_id + nonce. Ids are OPAQUE strings
 *  (run_/otp_/n_ + 16 hex today): compared with ===, never parsed, split or validated by shape. resolved_by is sms | web; an unknown
 *  value = resolved, neutral text. retry_after = integer SECONDS, same value as the Retry-After header. */
export type OtpRequest = { otp_request_id: string; nonce: string; expires_at: string };
export type FetchRun = { account_id: string; account_label: string; approval_id: string; run_id: string; state: string; otp: OtpRequest | null };
export type OtpResult =
  | { ok: true } | { error: 'invalid_format'; attempts_left: number } | { error: 'expired' } | { error: 'already_resolved'; resolved_by: string }
  | { error: 'rate_limited'; retry_after: number } | { error: 'not_found' };

/** Same request? Opaque ids: exact string equality of BOTH id and nonce, nothing else. */
export const sameOtpRequest = (a: { otp_request_id: unknown; nonce: unknown } | null | undefined, b: { otp_request_id: unknown; nonce: unknown } | null | undefined) =>
  !!a && !!b && typeof a.otp_request_id === 'string' && typeof a.nonce === 'string' && a.otp_request_id === b.otp_request_id && a.nonce === b.nonce;

/** retry_after: integer seconds from the body, else the Retry-After header (delta-seconds); bounded 1..3600; fallback 60. */
export function retryAfterSeconds(body: any, header: string | null): number {
  const b = body?.retry_after;
  if (typeof b === 'number' && Number.isInteger(b) && b >= 0) return Math.min(3600, Math.max(1, b));
  if (header != null && /^\s*\d{1,5}\s*$/.test(header)) return Math.min(3600, Math.max(1, parseInt(header, 10)));
  return 60;
}

/** §5.3 status table -> OtpResult. Unknown shapes become not_found (the card says "the request is no longer active"). */
export function otpResult(status: number, body: any, retryAfterHeader: string | null): OtpResult {
  const e = body && typeof body.error === 'string' ? body.error : '';
  if (status === 200 && body?.ok === true) return { ok: true };
  if (status === 400 && e === 'invalid_format') return { error: 'invalid_format', attempts_left: Number.isInteger(body.attempts_left) ? body.attempts_left : 1 };
  if (status === 410 || e === 'expired') return { error: 'expired' };
  if (status === 409 && e === 'already_resolved') return { error: 'already_resolved', resolved_by: typeof body.resolved_by === 'string' ? body.resolved_by.slice(0, 20) : '' };
  if (status === 429) return { error: 'rate_limited', retry_after: retryAfterSeconds(body, retryAfterHeader) };
  return { error: 'not_found' };
}

/** Design build: a CLEARLY FAKE fetch (§5.2 shape) — 2 runs, each with its own approval_id + run_id; only the bank run waits for a code. */
export function exampleFetch(now = Date.now(), ttlMs = 105000): FetchRun[] {
  return [
    { account_id: 'hapoalim-1', account_label: 'עו״ש', approval_id: 'a_example_000000001', run_id: 'run_00000000000000a1', state: 'awaiting_otp',
      otp: { otp_request_id: 'otp_00000000000000b1', nonce: 'n_00000000000000c1', expires_at: new Date(now + ttlMs).toISOString() } },
    { account_id: 'cal-2', account_label: 'כאל 1111', approval_id: 'a_example_000000002', run_id: 'run_00000000000000a2', state: 'queued', otp: null },
  ];
}

/** Design build: a fake CC answer for POST /v1/expenses/otp (no network). Compares the request ids with the active one (opaque, ===). */
export function exampleOtpAnswer(sc: string, req: { otp_request_id: string; nonce: string }, active: OtpRequest | null): { status: number; body: any; headers: Record<string, string> } {
  if (!sameOtpRequest(req, active) || sc === 'stale') return { status: 404, body: { error: 'not_found' }, headers: {} };
  switch (sc) {
    case 'invalid': return { status: 400, body: { error: 'invalid_format', attempts_left: 1 }, headers: {} };
    case 'expired': return { status: 410, body: { error: 'expired', expires_at: active!.expires_at }, headers: {} };
    case 'sms': return { status: 409, body: { error: 'already_resolved', resolved_by: 'sms' }, headers: {} };
    case 'web': return { status: 409, body: { error: 'already_resolved', resolved_by: 'web' }, headers: {} };
    case 'resolver': return { status: 409, body: { error: 'already_resolved', resolved_by: 'relay_v2' }, headers: {} };
    case '429': return { status: 429, body: { error: 'rate_limited', retry_after: 30 }, headers: { 'Retry-After': '30' } };
    default: return { status: 200, body: { ok: true, state: 'submitted', resolved_by: 'web' }, headers: {} };
  }
}
