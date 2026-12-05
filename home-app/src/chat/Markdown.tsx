/**
 * Small, safe Markdown renderer (no innerHTML): paragraphs, ordered/unordered lists, **bold**, *italic*, ~~strike~~, `code`,
 * fenced code blocks, [links](https://…), headings, block quotes, rules and GFM tables (3a: no Telegram limits). Bidi: every block gets dir="auto" (first strong char decides),
 * inline code and URLs are isolated LTR, code blocks are always LTR.
 */
import { cloneElement, isValidElement, type ComponentChildren, type VNode } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import { IconButton, bidi } from '../ds';

/** Plain text segments go through the shared ds bidi isolation (Latin runs, numbers, ranges, units). */
const iso = (t: string, k: number): ComponentChildren[] => { const r = bidi(t, `m${k}`); return Array.isArray(r) ? r : [r]; };

function inline(s: string, key = 0): ComponentChildren[] {
  const out: ComponentChildren[] = [];
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\((https?:\/\/[^)\s]+)\))|(~~[^~]+~~)|(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])|(?<![\w])_([^_\s][^_]*?)_(?![\w])/g;
  let last = 0, m: RegExpExecArray | null, k = key;
  while ((m = re.exec(s))) {
    if (m.index > last) out.push(...iso(s.slice(last, m.index), k++));
    if (m[1]) out.push(<code key={k++} dir="ltr" class="md-code">{m[1].slice(1, -1)}</code>);
    else if (m[2]) out.push(<strong key={k++}>{inline(m[2].slice(2, -2), k * 10)}</strong>);
    else if (m[3]) out.push(<a key={k++} href={m[4]} target="_blank" rel="noreferrer noopener"><bdi>{m[3].slice(1, m[3].indexOf(']'))}</bdi></a>);
    else if (m[5]) out.push(<s key={k++}>{inline(m[5].slice(2, -2), k * 10)}</s>);
    else if (m[6] || m[7]) out.push(<em key={k++}>{inline(m[6] ?? m[7], k * 10)}</em>);
    last = re.lastIndex;
  }
  if (last < s.length) out.push(...iso(s.slice(last), k++));
  return out;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return <figure class="md-pre">
    <figcaption><span class="ltr">{lang || 'code'}</span>
      <IconButton icon={copied ? 'check' : 'content_copy'} label={copied ? 'הועתק' : 'העתק קוד'} onClick={() => { navigator.clipboard?.writeText(code); setCopied(true); setTimeout(() => setCopied(false), 1500); }} /></figcaption>
    <pre dir="ltr" tabIndex={0}><code>{code}</code></pre></figure>;
}

const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const cells = (l: string) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
const isTableStart = (lines: string[], i: number) => lines[i].includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-');
const BLOCK_START = /^(```|\s*(\d+\.|[-*])\s+|#{1,6}\s|>|\s*(-{3,}|\*{3,}|_{3,})\s*$)/;

function Table({ head, rows }: { head: string[]; rows: string[][] }) {
  return <div class="md-table-wrap" tabIndex={0} role="region" aria-label="טבלה"><table class="md-table">
    <thead><tr>{head.map((h, j) => <th key={j} scope="col" dir="auto">{inline(h)}</th>)}</tr></thead>
    <tbody>{rows.map((r, i) => <tr key={i}>{head.map((_, j) => <td key={j} dir="auto">{inline(r[j] ?? '')}</td>)}</tr>)}</tbody></table></div>;
}

export function Markdown({ md, streaming }: { md: string; streaming?: boolean }) {
  const lines = md.replace(/\r/g, '').split('\n');
  const blocks: ComponentChildren[] = [];
  let i = 0, k = 0;
  while (i < lines.length) {
    const l = lines[i];
    const fence = l.match(/^```\s*([\w-]*)/);
    if (fence) {
      const body: string[] = []; i++;
      while (i < lines.length && !lines[i].startsWith('```')) body.push(lines[i++]);
      i++; blocks.push(<CodeBlock key={k++} lang={fence[1]} code={body.join('\n')} />); continue;
    }
    if (/^\s*(\d+\.|[-*])\s+/.test(l)) {
      const ordered = /^\s*\d+\./.test(l); const items: string[] = [];
      while (i < lines.length && /^\s*(\d+\.|[-*])\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*(\d+\.|[-*])\s+/, ''));
      const L = ordered ? 'ol' : 'ul';
      blocks.push(<L key={k++} class="md-list">{items.map((t, j) => <li key={j} dir="auto">{inline(t)}</li>)}</L>); continue;
    }
    if (!l.trim()) { i++; continue; }
    const h = l.match(/^(#{1,6})\s+(.*)$/);
    if (h) { const n = Math.min(6, h[1].length + 3); const H = `h${n}` as 'h4'; blocks.push(<H key={k++} class={`md-h md-h${h[1].length}`} dir="auto">{inline(h[2].replace(/\s#+\s*$/, ''))}</H>); i++; continue; }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(l)) { blocks.push(<hr key={k++} class="md-hr" />); i++; continue; }
    if (/^>/.test(l)) {
      const q: string[] = []; while (i < lines.length && /^>/.test(lines[i])) q.push(lines[i++].replace(/^>\s?/, ''));
      blocks.push(<blockquote key={k++} class="md-quote" dir="auto">{inline(q.join(' '))}</blockquote>); continue;
    }
    if (isTableStart(lines, i)) {
      const head = cells(l); i += 2; const rows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
      blocks.push(<Table key={k++} head={head} rows={rows} />); continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !BLOCK_START.test(lines[i]) && !isTableStart(lines, i)) para.push(lines[i++]);
    if (!para.length) para.push(lines[i++]);   // never loop on an unmatched block-looking line
    blocks.push(<p key={k++} dir="auto">{inline(para.join(' '))}</p>);
  }
  if (streaming) {
    // caret sits INLINE at the end of the last paragraph / list item, not on its own line
    const caret = <span key="caret" class="md-caret" aria-hidden="true" />;
    const last = blocks[blocks.length - 1] as VNode<any> | undefined;
    if (last && isValidElement(last) && last.type === 'p') blocks[blocks.length - 1] = cloneElement(last, {}, last.props.children, caret);
    else if (last && isValidElement(last) && (last.type === 'ol' || last.type === 'ul')) {
      const items = (last.props.children as VNode<any>[]).slice(); const li = items[items.length - 1];
      items[items.length - 1] = cloneElement(li, {}, li.props.children, caret); blocks[blocks.length - 1] = cloneElement(last, {}, items);
    } else blocks.push(<p key="caretp">{caret}</p>);
  }
  return <div class="md">{blocks}</div>;
}

const reduced = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
/**
 * Token-by-token reveal. Upstream deltas arrive in bursts (Hermes batches ~50 ms, the proxy may coalesce); this smooths them
 * into a steady word-by-word flow that always catches up within ~6 frames, so it never lags the real stream noticeably.
 * prefers-reduced-motion → no smoothing, text appears exactly as received. Finished messages render in full immediately.
 */
export function StreamingMarkdown({ md, streaming }: { md: string; streaming: boolean }) {
  const [shown, setShown] = useState(streaming ? 0 : md.length);
  const target = useRef(md); target.current = md;
  useEffect(() => {
    if (!streaming || reduced()) { setShown(md.length); return; }
    let raf = 0;
    const tick = () => {
      setShown(n => {
        const t = target.current; if (n >= t.length) return t.length;
        const step = Math.max(2, Math.ceil((t.length - n) / 6));
        let k = Math.min(t.length, n + step); const sp = t.slice(k).search(/\s/); // end on a word boundary
        if (sp >= 0 && sp < 12) k += sp; else if (sp < 0) k = t.length;
        return k;
      });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick); return () => cancelAnimationFrame(raf);
  }, [streaming]);
  const text = streaming && !reduced() ? md.slice(0, Math.min(shown, md.length)) : md;
  return <div class="md-stream" data-shown={text.length} data-received={md.length}><Markdown md={text} streaming={streaming} /></div>;
}
