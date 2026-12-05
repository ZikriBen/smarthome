/** allowners (Ben 29.10 01:34: every allow.txt user = the whole app; greet the signed-in user by name, never a hardcoded «בן»).
 *  Live: the kit's GET /api/v1/health `user.name`. The kit takes it ONLY from pubauth's X-Hermes-User-Name on the public listener
 *  (allow.txt name > verified Google given_name > none); the tailnet listener has no identity = no name. Read even from a 503 /health
 *  (hermes down still carries `user`). '' = greet without a name. Rendered as JSX text only (escaped), never innerHTML.
 *  Design / harness builds: ?user=<name> (box screenshots), else no name. */
import { useEffect, useState } from 'preact/hooks';
import { API } from './client';
import { isLive } from '../mode';

const STRIP = /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069<>"'&]/g;
/** the same strip as pubauth / the kit (defence in depth): NFC, no controls / bidi overrides+isolates / <>"'&, max 64 code points (truncated) */
export function cleanName(v: unknown): string {
  if (typeof v !== 'string') return '';
  const s = v.normalize('NFC').replace(STRIP, '').replace(/\s+/g, ' ').trim();
  return Array.from(s).length <= 64 ? s : '';   // > 64 code points: no name, like the kit (pubauth truncates first)
}

let nameP: Promise<string> | null = null;
export function userName(live = isLive()): Promise<string> {
  if (!live) return Promise.resolve(cleanName(new URLSearchParams(location.search).get('user')));
  return nameP ??= fetch(API + '/health', { credentials: 'same-origin', headers: { accept: 'application/json' } })
    .then(r => r.json()).then((h: any) => cleanName(h?.user?.name), () => { nameP = null; return ''; });
}

export function useUserName(): string {
  const [n, setN] = useState('');
  useEffect(() => { let alive = true; userName().then(v => { if (alive) setN(v); }); return () => { alive = false; }; }, []);
  return n;
}

/** «לילה טוב, פלונית» / «לילה טוב» (no name) */
export const withName = (greeting: string, name: string) => name ? `${greeting}, ${name}` : greeting;
