/**
 * Attachments (phase 2): picker menu (camera / gallery / PDF), paste, drag-drop, tray with thumbnails + progress,
 * sent-message gallery and an image lightbox with focus trap. Filenames are always bidi-isolated (<bdi dir=auto>).
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import { createPortal } from 'preact/compat';
import { CircularProgress, Icon, IconButton, useFocusTrap } from '../ds';
import { ACCEPT, IMAGE_TYPES, LIMITS, PDF_TYPE, fmtSize, fmtSizeIso, iso, kindOf, pdfPages, validate } from './attachments';
import type { Attachment, ChatSource } from './types';

export interface TrayItem { key: string; file: File; kind: 'image' | 'pdf'; preview?: string; pages?: number; state: 'uploading' | 'ready' | 'error'; progress: number; att?: Attachment; error?: string; abort?: AbortController }
const uid = () => Math.random().toString(36).slice(2, 10);

export function useAttachments(src: ChatSource, onError: (msg: string) => void) {
  const [items, setItems] = useState<TrayItem[]>([]);
  const ref = useRef(items); ref.current = items;
  const patch = (key: string, p: Partial<TrayItem>) => setItems(xs => xs.map(x => x.key === key ? { ...x, ...p } : x));
  const add = (files: File[] | FileList) => {
    const list = [...files]; const accepted: TrayItem[] = []; const errs: string[] = [];
    for (const f of list) {
      const e = validate(f, [...ref.current.filter(x => x.state !== 'error'), ...accepted].map(x => ({ size: x.file.size })));
      const k = kindOf(f.type, f.name);
      if (e || !k) { errs.push(`${f.name}: ${e}`); continue; }
      accepted.push({ key: uid(), file: f, kind: k, preview: k === 'image' ? URL.createObjectURL(f) : undefined, state: 'uploading', progress: 0, abort: new AbortController() });
    }
    if (errs.length) onError(errs.join(' · '));
    if (!accepted.length) return;
    setItems(xs => [...xs, ...accepted]);
    for (const it of accepted) {
      if (it.kind === 'pdf') it.file.slice(0, Math.min(it.file.size, 4e6)).arrayBuffer().then(b => { const n = pdfPages(new Uint8Array(b)); if (n) patch(it.key, { pages: n }); }).catch(() => {});
      src.upload(it.file, f => patch(it.key, { progress: f }), it.abort!.signal)
        .then(att => patch(it.key, { state: 'ready', progress: 1, att, pages: att.pages ?? undefined }))
        .catch((e: any) => { if (e?.code === 'aborted') return; patch(it.key, { state: 'error', error: e?.message || e?.problem?.title || 'ההעלאה נכשלה' }); });
    }
  };
  const remove = (key: string) => {
    const it = ref.current.find(x => x.key === key); if (!it) return;
    it.abort?.abort(); if (it.att) src.removeUpload(it.att.id).catch(() => {});
    setItems(xs => xs.filter(x => x.key !== key));
  };
  const retry = (key: string) => { const it = ref.current.find(x => x.key === key); if (!it) return; setItems(xs => xs.filter(x => x.key !== key)); add([it.file]); };
  const clear = () => setItems([]); // sent: previews stay alive for the sent bubble (object URLs are cheap; page lifetime)
  return { items, add, remove, retry, clear, uploading: items.some(x => x.state === 'uploading'), ready: items.filter(x => x.state === 'ready').map(x => x.att!) };
}

const name = (n: string) => <bdi dir="auto" class="att-name">{n}</bdi>;

export function AttachTray({ items, onRemove, onRetry }: { items: TrayItem[]; onRemove: (k: string) => void; onRetry: (k: string) => void }) {
  if (!items.length) return null;
  return <ul class="att-tray" aria-label={`קבצים מצורפים: ${items.length}`}>
    {items.map(it => {
      const pct = Math.round(it.progress * 100);
      const status = it.state === 'uploading' ? `מעלה ${pct}%` : it.state === 'error' ? `נכשל: ${it.error}` : 'מוכן לשליחה';
      return <li key={it.key} class={`att-item ${it.kind} ${it.state}`} aria-label={`${it.file.name}, ${fmtSize(it.file.size)}, ${status}`}>
        {it.kind === 'image'
          ? <span class="att-thumb"><img src={it.preview} alt="" />
              {it.state === 'uploading' && <span class="att-prog"><CircularProgress value={Math.max(0.04, it.progress)} size={36} label="" /><span class="num">{pct}%</span></span>}
              {it.state === 'error' && <span class="att-err-badge"><Icon name="error" size={22} /></span>}</span>
          : <span class="att-pdf">
              <span class="att-pdf-icon">{it.state === 'uploading' ? <CircularProgress value={Math.max(0.04, it.progress)} size={32} label="" /> : <Icon name={it.state === 'error' ? 'error' : 'picture_as_pdf'} size={24} />}</span>
              <span class="att-pdf-body">{name(it.file.name)}
                <span class="att-meta">{it.state === 'uploading' ? <><span class="num">{pct}%</span> · מעלה…</> : it.state === 'error' ? <span class="att-err-text">{it.error}</span>
                  : <><bdi dir="ltr" class="num">{fmtSize(it.file.size)}</bdi>{it.pages ? <> · <span class="num">{it.pages}</span> עמ׳</> : null}</>}</span></span>
            </span>}
        <span class="sr-only" aria-live="polite">{it.state !== 'uploading' ? status : ''}</span>
        {it.state === 'error' && it.kind === 'image' && <span class="att-err-text att-under">{it.error}</span>}
        <span class="att-actions">
          {it.state === 'error' && <IconButton icon="refresh" label={`נסה שוב: ${it.file.name}`} onClick={() => onRetry(it.key)} />}
          <IconButton icon="close" label={`הסר ${it.file.name}`} class="att-remove" onClick={() => onRemove(it.key)} />
        </span>
      </li>;
    })}
  </ul>;
}

/** Popover above the "+" button. Camera only on touch devices (capture=environment opens the camera there). */
export function AttachMenu({ onFiles, onClose, anchor }: { onFiles: (f: FileList) => void; onClose: () => void; anchor: HTMLElement | null }) {
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, onClose);
  const touch = typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches;
  const pick = (accept: string, capture?: boolean, multiple = true) => {
    const i = document.createElement('input'); i.type = 'file'; i.accept = accept; i.multiple = multiple; if (capture) i.setAttribute('capture', 'environment');
    i.style.display = 'none'; document.body.appendChild(i);
    i.onchange = () => { if (i.files?.length) onFiles(i.files); i.remove(); }; i.addEventListener('cancel', () => i.remove()); i.click(); onClose();
  };
  useLayoutEffect(() => { const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); }; document.addEventListener('keydown', k); return () => document.removeEventListener('keydown', k); }, []);
  useEffect(() => { const r = anchor?.getBoundingClientRect(); if (r && ref.current) { ref.current.style.insetBlockEnd = `${innerHeight - r.top + 8}px`; } }, []);
  const Item = ({ icon, label, sub, onClick, id }: { icon: string; label: string; sub: string; onClick: () => void; id: string }) =>
    <button type="button" role="menuitem" class="att-menu-item state" data-pick={id} onClick={onClick}><Icon name={icon} size={22} /><span><span class="t-label-l">{label}</span><span class="t-body-s c-variant">{sub}</span></span></button>;
  return createPortal(<><div class="scrim transparent" onClick={onClose} aria-hidden="true" />
    <div ref={ref} class="att-menu" role="menu" aria-label="צירוף קובץ">
      {touch && <Item id="camera" icon="photo_camera" label="מצלמה" sub="צלם עכשיו" onClick={() => pick('image/*', true, false)} />}
      <Item id="image" icon="image" label="תמונה" sub={`${iso('JPG, PNG, WebP, GIF')} · עד ${fmtSizeIso(LIMITS.imageBytes)}`} onClick={() => pick(IMAGE_TYPES.join(','))} />
      <Item id="pdf" icon="picture_as_pdf" label="קובץ PDF" sub={`עד ${fmtSizeIso(LIMITS.pdfBytes)}`} onClick={() => pick(PDF_TYPE)} />
      <p class="att-menu-foot t-body-s c-variant">אפשר גם להדביק תמונה או לגרור קבצים לחלון. עד {LIMITS.maxFiles} קבצים בהודעה.</p>
    </div></>, document.body);
}
export { ACCEPT };

/** Attachments inside a sent user bubble. */
export function MessageAttachments({ items }: { items: Attachment[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const imgs = items.filter(a => a.kind === 'image'); const pdfs = items.filter(a => a.kind === 'pdf');
  return <div class="msg-atts">
    {imgs.length > 0 && <div class={`msg-imgs n${Math.min(imgs.length, 4)}`}>
      {imgs.map((a, i) => <button key={a.id} type="button" class="msg-img state" onClick={() => setOpen(i)} aria-label={`פתח תמונה: ${a.name}`}>
        <img src={a.thumbUrl ?? a.url} alt="" loading="lazy" /></button>)}</div>}
    {pdfs.map(a => <a key={a.id} class="msg-pdf state" href={a.url} target="_blank" rel="noopener noreferrer" aria-label={`פתח PDF בלשונית חדשה: ${a.name}`}>
      <Icon name="picture_as_pdf" size={24} /><span class="att-pdf-body">{name(a.name)}<span class="att-meta"><bdi dir="ltr" class="num">{fmtSize(a.size)}</bdi>{a.pages ? <> · <span class="num">{a.pages}</span> עמ׳</> : null}</span></span><Icon name="open_in_new" size={18} /></a>)}
    {open != null && <Lightbox items={imgs} index={open} onIndex={setOpen} onClose={() => setOpen(null)} />}
  </div>;
}

function Lightbox({ items, index, onIndex, onClose }: { items: Attachment[]; index: number; onIndex: (i: number) => void; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null); useFocusTrap(ref, onClose, '.lb-close');
  const a = items[index]; const many = items.length > 1;
  const go = (d: number) => onIndex((index + d + items.length) % items.length);
  useEffect(() => { const k = (e: KeyboardEvent) => { if (!many) return; if (e.key === 'ArrowLeft') go(1); if (e.key === 'ArrowRight') go(-1); }; addEventListener('keydown', k); return () => removeEventListener('keydown', k); });
  return createPortal(<><div class="scrim lb-scrim" onClick={onClose} aria-hidden="true" />
    <div ref={ref} class="lightbox" role="dialog" aria-modal="true" aria-label={`תמונה: ${a.name}`}>
      <header class="lb-bar"><IconButton icon="close" label="סגור" class="lb-close" onClick={onClose} />
        <span class="lb-title">{name(a.name)}<span class="att-meta"><bdi dir="ltr" class="num">{fmtSize(a.size)}</bdi>{a.width ? <> · <bdi dir="ltr" class="num">{a.width}×{a.height}</bdi></> : null}{many ? <> · <span class="num">{index + 1}/{items.length}</span></> : null}</span></span>
        <a class="btn icon-btn state standard s" href={a.url} target="_blank" rel="noopener noreferrer" aria-label="פתח בלשונית חדשה" title="פתח בלשונית חדשה"><Icon name="open_in_new" /></a></header>
      <figure class="lb-fig"><img src={a.url} alt={a.name} /></figure>
      {many && <div class="lb-nav"><IconButton icon="arrow_back" label="הקודמת" variant="tonal" onClick={() => go(-1)} /><IconButton icon="arrow_back" class="flip" label="הבאה" variant="tonal" onClick={() => go(1)} /></div>}
    </div></>, document.body);
}
