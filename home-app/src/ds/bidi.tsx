/**
 * Automatic bidi isolation for Hebrew UI text.
 * Any run of Latin letters / digits (with the punctuation that belongs inside it: 2,350 · 22:48 · 12/14 · 27°/21° · S03E04 · /api/v1)
 * is wrapped in <bdi dir="ltr">. Latin words separated by spaces are merged into one run ("Home Assistant", "38 GiB"),
 * pure number runs are not merged with each other ("3% 1" stays two runs, so RTL order is kept).
 * Used inside the ds components, so every screen gets it for plain-string props/children.
 */
import { cloneElement, isValidElement, type ComponentChildren, type VNode } from 'preact';

const TOKEN = /[₪$€−+]?[A-Za-z0-9][A-Za-z0-9.,:\/%°×+_#@&'’\-]*/g;
const TRAIL = /[.,:;'’\-]+$/;
const LATIN = /[A-Za-z]/;
const HEB = /[\u0590-\u05FF]/;

export interface Run { text: string; ltr: boolean }

/** Split a string into alternating plain / LTR runs. Exported for tests and for non-JSX uses. */
export function bidiRuns(s: string): Run[] {
  if (!HEB.test(s)) return [{ text: s, ltr: false }];          // no Hebrew → nothing to protect against
  const toks: { start: number; end: number; latin: boolean }[] = [];
  TOKEN.lastIndex = 0; let m: RegExpExecArray | null;
  while ((m = TOKEN.exec(s))) {
    let t = m[0]; const tr = t.match(TRAIL); if (tr) t = t.slice(0, -tr[0].length);
    if (!t) continue;
    toks.push({ start: m.index, end: m.index + t.length, latin: LATIN.test(t) });
  }
  // merge "Word Word" / "38 GiB" (only plain spaces between, at least one side Latin)
  const merged: typeof toks = [];
  for (const t of toks) {
    const p = merged[merged.length - 1];
    if (p && /^ +$/.test(s.slice(p.end, t.start)) && (p.latin || t.latin) && (p.latin === t.latin || t.latin)) { p.end = t.end; p.latin = p.latin || t.latin; }
    else merged.push({ ...t });
  }
  const out: Run[] = []; let last = 0;
  for (const t of merged) {
    if (t.start > last) out.push({ text: s.slice(last, t.start), ltr: false });
    out.push({ text: s.slice(t.start, t.end), ltr: true }); last = t.end;
  }
  if (last < s.length) out.push({ text: s.slice(last), ltr: false });
  return out;
}

function isoString(s: string, key: string): ComponentChildren {
  const runs = bidiRuns(s);
  if (runs.length === 1 && !runs[0].ltr) return s;
  return runs.map((r, i) => r.ltr ? <bdi key={`${key}.${i}`} dir="ltr">{r.text}</bdi> : r.text);
}

/** Recursively isolate plain strings in children. Elements marked `data-nobidi` and <bdi>/<code>/<pre> are left alone. */
export function bidi(children: ComponentChildren, key = 'b'): ComponentChildren {
  if (typeof children === 'string') return isoString(children, key);
  if (Array.isArray(children)) return children.map((c, i) => bidi(c, `${key}${i}`));
  if (isValidElement(children)) {
    const v = children as VNode<any>;
    if (typeof v.type === 'string' && (['bdi', 'code', 'pre', 'textarea', 'input', 'svg'].includes(v.type) || v.props?.['data-nobidi'] != null || v.props?.dir)) return v;
    if (typeof v.type === 'string' && v.props?.children != null) return cloneElement(v, {}, bidi(v.props.children, key));
    return v;
  }
  return children;
}

/** <Bidi>…</Bidi> for screen-level text that is not inside a ds component. */
export function Bidi({ children }: { children?: ComponentChildren }) { return <>{bidi(children)}</>; }

/** Plain-string version for attributes (title/placeholder/aria-label): wraps LTR runs in FSI…PDI (U+2068/U+2069). */
export function bidiAttr(s: string): string { return bidiRuns(s).map(r => r.ltr ? `\u2068${r.text}\u2069` : r.text).join(''); }
