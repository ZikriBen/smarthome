/** Auth contract (see docs/api-contract.md §3). Session = HttpOnly cookie set by the proxy; the browser never sees a token. */
import { api, ApiError } from '../api/client';
import { isLive } from '../mode';
import { markExample } from '../example';

export interface Me { user: { id: string; username: string; displayName: string }; session: { id: string; createdAt: string; expiresAt: string; method: 'passkey' | 'password+totp'; stepUpUntil?: string }; csrfToken: string; via?: string }
export interface AuthSource {
  readonly kind: 'mock' | 'http';
  me(): Promise<Me>;
  passkey(): Promise<Me>;
  password(username: string, password: string): Promise<{ next: 'totp' }>;
  totp(code: string): Promise<Me>;
  logout(): Promise<void>;
}

const b64u = (b: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unb64u = (s: string) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4)), c => c.charCodeAt(0));

export class HttpAuth implements AuthSource {
  readonly kind = 'http' as const;
  me() { return api<Me>('/auth/me'); }
  async passkey() {
    const o = await api<{ challengeId: string; publicKey: { challenge: string; rpId: string; timeout: number; userVerification: UserVerificationRequirement; allowCredentials: { id: string; type: 'public-key' }[] } }>('/auth/passkey/options', { json: {} });
    if (!('credentials' in navigator) || !window.PublicKeyCredential) throw new ApiError({ title: 'הדפדפן לא תומך במפתחות גישה', status: 0, code: 'passkey_unsupported' });
    let cred: PublicKeyCredential | null;
    try {
      cred = await navigator.credentials.get({ publicKey: { ...o.publicKey, challenge: unb64u(o.publicKey.challenge), allowCredentials: o.publicKey.allowCredentials.map(c => ({ ...c, id: unb64u(c.id) })) } }) as PublicKeyCredential | null;
    } catch (e) { throw new ApiError({ title: 'מפתח הגישה בוטל או לא זמין', status: 0, code: 'passkey_cancelled', detail: String(e) }); }
    if (!cred) throw new ApiError({ title: 'מפתח הגישה בוטל', status: 0, code: 'passkey_cancelled' });
    const r = cred.response as AuthenticatorAssertionResponse;
    return api<Me>('/auth/passkey/verify', { json: { challengeId: o.challengeId, credential: { id: cred.id, rawId: b64u(cred.rawId), type: cred.type,
      response: { clientDataJSON: b64u(r.clientDataJSON), authenticatorData: b64u(r.authenticatorData), signature: b64u(r.signature), userHandle: r.userHandle ? b64u(r.userHandle) : null } } } });
  }
  password(username: string, password: string) { return api<{ next: 'totp' }>('/auth/password', { json: { username, password } }); }
  totp(code: string) { return api<Me>('/auth/totp', { json: { code } }); }
  logout() { return api<void>('/auth/logout', { method: 'POST' }); }
}

/** In-browser mock for the screenshot scenarios (?login=…). Accepts anything except the scripted error states. */
export class MockAuth implements AuthSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  readonly kind = 'mock' as const;
  constructor(private scenario: string) {}
  private me_: Me = { user: { id: 'u1', username: 'ben', displayName: 'בן' }, session: { id: 's1', createdAt: new Date().toISOString(), expiresAt: new Date(Date.now() + 30 * 864e5).toISOString(), method: 'passkey' }, csrfToken: 'mock' };
  async me() { return this.me_; }
  async passkey(): Promise<Me> { await new Promise(r => setTimeout(r, 600)); throw new ApiError({ title: 'מפתח הגישה בוטל או לא זמין', status: 0, code: 'passkey_cancelled' }); }
  async password() {
    if (this.scenario === 'locked') throw new ApiError({ title: 'נעול', status: 423, code: 'locked', retryAfter: 900 });
    if (this.scenario === 'error') throw new ApiError({ title: 'שם המשתמש או הסיסמה שגויים', status: 401, code: 'invalid_credentials', attemptsLeft: 2 });
    return { next: 'totp' as const };
  }
  async totp(code: string) { if (code === '000000') throw new ApiError({ title: 'קוד שגוי', status: 401, code: 'totp_invalid' }); return this.me_; }
  async logout() {}
}

export const createAuth = (q = new URLSearchParams(location.search)): AuthSource => isLive() ? new HttpAuth() : new MockAuth(q.get('login') ?? 'default');
