/** בית launcher links (Ben 07:24). The ONE config is src/config/links.json (bundled at build time: no new kit route, no runtime fetch,
 *  no CSP / allowlist change: these are plain outbound <a target="_blank"> navigations, never iframe / fetch / XHR). */
import raw from '../config/links.json?raw';

export interface LauncherLink { id: string; name: string; sub: string; icon: string; url: string; lanOnly: boolean; note?: string }

/** A tile is shown only for an absolute http(s) URL that is not localhost / loopback / 0.0.0.0 and carries no credentials.
 *  Empty or anything else -> hidden. (LAN-only addresses are allowed only when the entry says lan_only: they get the badge.) */
export function safeUrl(u: unknown, lanOnly = false): string | null {
  if (typeof u !== 'string' || !u.trim()) return null;
  let x: URL; try { x = new URL(u.trim()); } catch { return null; }
  if (x.protocol !== 'http:' && x.protocol !== 'https:') return null;
  if (x.username || x.password) return null;
  const h = x.hostname.toLowerCase();
  if (h === 'localhost' || h.endsWith('.localhost') || /^127\./.test(h) || h === '0.0.0.0' || h === '[::1]' || h === '::1') return null;
  const lan = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(h) || h.endsWith('.local') || h.endsWith('.lan');
  if (lan && !lanOnly) return null;
  return x.href;
}

export function parseLinks(text: string): LauncherLink[] {
  let j: any; try { j = JSON.parse(text); } catch { return []; }
  const s = (v: unknown, max: number) => typeof v === 'string' ? v.replace(/[\u0000-\u001f\u007f]/g, ' ').trim().slice(0, max) : '';
  return (Array.isArray(j?.links) ? j.links : []).flatMap((l: any) => {
    const lanOnly = l?.lan_only === true; const url = safeUrl(l?.url, lanOnly); const name = s(l?.name, 30);
    return url && name ? [{ id: s(l.id, 20) || name, name, sub: s(l.sub, 50), icon: s(l.icon, 30) || 'open_in_new', url, lanOnly, ...(s(l.note, 40) ? { note: s(l.note, 40) } : {}) }] : [];
  });
}

export const LINKS: LauncherLink[] = parseLinks(raw);
