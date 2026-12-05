import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { BottomSheet, Button, Chip, Dialog, Icon, IconButton, LinearProgress, LoadingIndicator, Menu, type MenuItemDef, ShapeBadge, Snackbar, StatusContainer, TextField, TopAppBar, bidiAttr } from '../ds';
import { StreamingMarkdown } from '../chat/Markdown';
import { ActivityView, activitySummary, stepLine } from '../chat/Activity';
import { ApprovalCard, OtpCard } from '../chat/cards';
import { ChatHints } from '../chat/Hints';
import { AttachMenu, AttachTray, MessageAttachments, useAttachments } from '../chat/Attach';
import { features } from '../features';
import { useUserName } from '../api/user';
import { createChatSource } from '../chat';
import { applyEvent } from '../chat/reducer';
import type { Approval, Attachment, ChatEvent, ChatSource, ConnState, Conversation, Message, SeasonScreen } from '../chat/types';
import { ApiError } from '../api/client';
import '../ds/stop.css';

const hm = (iso: string) => new Date(iso).toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Jerusalem' });
const uid = () => (crypto.randomUUID?.() ?? Math.random().toString(36).slice(2) + Date.now().toString(36));
const PLATFORM: Record<string, string> = { telegram: 'Telegram', cron: 'cron', oneshot: 'oneshot' };
/** Plain text for screen-reader announcements (strip markdown). */
const plain = (m: Message) => m.parts.filter(p => p.kind === 'text').map(p => (p as any).md).join(' ').replace(/```[\s\S]*?```/g, ' (קוד) ').replace(/[*`#>_]/g, '').slice(0, 280);
/** Render at most this many messages; older ones come from "load earlier" (server paging). Each item also uses content-visibility. */
const WINDOW = 80;
/** Auto-follow while the user is within this many px of the bottom. */
const NEAR = 120;

/** בבא בוט avatar: the bearded-robot glyph on the light-blue M3 shape (decorative: aria-hidden; the sender name is in the text). */
function HermesAvatar({ size = 32 }: { size?: number }) { return <ShapeBadge role="info" shape="sunny" icon="babot" size={size} />; }

/** Pinned chat ids, newest pin first. Browser-only (localStorage), no server state; ids of deleted chats are pruned. */
const PIN_KEY = 'hk.chat.pins';
function readPins(): string[] { try { const v = JSON.parse(localStorage.getItem(PIN_KEY) || '[]'); return Array.isArray(v) ? v.filter(x => typeof x === 'string') : []; } catch { return []; } }
function usePins() {
  const [pins, set] = useState<string[]>(readPins);
  const save = useCallback((f: (p: string[]) => string[]) => set(p => { const n = f(p); if (n.length === p.length && n.every((x, i) => x === p[i])) return p;
    try { localStorage.setItem(PIN_KEY, JSON.stringify(n)); } catch { /* private mode: pins last for this tab only */ } return n; }), []);
  // another tab pinned/unpinned
  useEffect(() => { const on = (e: StorageEvent) => { if (e.key === PIN_KEY) set(readPins()); }; addEventListener('storage', on); return () => removeEventListener('storage', on); }, []);
  return [pins, save] as const;
}

/** Minimal sidebar list: a section header, plain-text rows, a ⋯ button per row (hover on desktop, always on touch, long-press too). */
function ConvList({ convs, current, onPick, onNew, example, pins, menuFor, onMenu }: { convs: Conversation[]; current: string; onPick: (id: string) => void; onNew: () => void; example: boolean;
  pins: string[]; menuFor: string | null; onMenu: (c: Conversation, el: HTMLElement) => void }) {
  const pinned = pins.map(id => convs.find(c => c.id === id)).filter(Boolean) as Conversation[];
  const rest = convs.filter(c => !pins.includes(c.id));
  const row = (c: Conversation, pin: boolean) => <ConvRow key={c.id} c={c} current={c.id === current} pinned={pin} open={menuFor === c.id} onPick={onPick} onMenu={onMenu} />;
  return <>
    <div class="row" style={{ padding: '8px 4px 4px' }}><h2 class="t-title-m emph grow">שיחות</h2>{example && <span class="example-tag"><Icon name="info" />דוגמה</span>}</div>
    <Button variant="tonal" size="m" icon="add" onClick={onNew} square class="new-chat-side">צ׳אט חדש</Button>
    {pinned.length > 0 && <section class="cl-section" aria-label="שיחות נעוצות"><h3 class="cl-sec" aria-hidden="true">נעוצים</h3>
      <ul class="cl-list cl-pinned">{pinned.map(c => row(c, true))}</ul></section>}
    <section class="cl-section" aria-label="שיחות אחרונות"><h3 class="cl-sec" aria-hidden="true">אחרונים</h3>
      <ul class="cl-list cl-recent">{rest.map(c => row(c, false))}</ul></section>
    <ConvFoot />
  </>;
}
function ConvRow({ c, current, pinned, open, onPick, onMenu }: { c: Conversation; current: boolean; pinned: boolean; open: boolean; onPick: (id: string) => void; onMenu: (c: Conversation, el: HTMLElement) => void }) {
  const more = useRef<HTMLButtonElement>(null); const timer = useRef(0); const fired = useRef(false);
  // long-press (touch) on the row opens the same menu; the click that follows the press is swallowed
  const down = (e: PointerEvent) => { if (e.pointerType !== 'touch') return; fired.current = false; clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { fired.current = true; navigator.vibrate?.(10); more.current && onMenu(c, more.current); }, 500); };
  const cancel = () => clearTimeout(timer.current);
  useEffect(() => cancel, []);
  return <li class={`cl-row${current ? ' cur' : ''}${open ? ' menu-open' : ''}${pinned ? ' pinned' : ''}`} data-id={c.id}>
    <button type="button" class="cl-main" title={c.title} aria-current={current ? 'true' : undefined}
      onClick={() => { if (fired.current) { fired.current = false; return; } onPick(c.id); }}
      onPointerDown={down} onPointerUp={cancel} onPointerLeave={cancel} onPointerCancel={cancel} onContextMenu={e => { if (fired.current) e.preventDefault(); }}>
      <span class="li-head" dir="auto">{c.title}</span>
      {c.source !== 'web' && <span class="cl-src">{PLATFORM[c.source]} · קריאה בלבד</span>}
      {c.pending ? <span class="badge-attn">{c.pending === 1 ? 'ממתין לאישור' : `${c.pending} ממתינים`}</span> : null}
      {pinned && <span class="cl-pin" title="נעוצה"><Icon name="keep_fill" size={16} /><span class="sr-only">נעוצה</span></span>}
    </button>
    <button ref={more} type="button" class="cl-more" aria-haspopup="menu" aria-expanded={open} aria-label={`אפשרויות לשיחה: ${c.title}`} title="אפשרויות"
      onClick={() => more.current && onMenu(c, more.current)}><Icon name="more_horiz" size={20} /></button>
  </li>;
}

const FOOT_MORE = 'שיחות טלגרם ו-cron מוצגות לקריאה בלבד. אישור נסגר פעם אחת לכל הערוצים.';
/** One short line; the rest behind an info button (tooltip on hover, tap/Enter toggles it for touch and keyboard). */
function ConvFoot() {
  const [open, setOpen] = useState(false);
  return <div class="conv-foot t-body-s c-variant">
    <p class="conv-foot-line">שיחות האתר נפרדות מטלגרם
      <IconButton icon="info" label="עוד על שיחות האתר" title={FOOT_MORE} class="conv-foot-info" aria-expanded={open} aria-controls="conv-foot-more" onClick={() => setOpen(o => !o)} /></p>
    {open && <p id="conv-foot-more" class="conv-foot-more">{FOOT_MORE}</p>}
  </div>;
}

/** Shown on a stopped turn when a Command Center action was already running or approved (the proxy sets stopNote). */
const STOP_NOTE = 'פעולות שכבר נשלחו ל-Command Center עשויות להסתיים.';
function MessageView({ m, onDecide, onRetry, approvals, onScreen, stopping = false }: { stopping?: boolean; m: Message; onDecide: (id: string, d: 'approve' | 'deny') => Promise<void>; onRetry: (m: Message) => void; approvals: Record<string, Approval>; onScreen?: (id: string, what: 'files' | 'status') => Promise<SeasonScreen> }) {
  const hid = `mh-${m.id}`;
  if (m.role === 'user') return <article class="msg-row-user" aria-labelledby={hid}>
    <h3 id={hid} class="sr-only">אתה, {hm(m.createdAt)}{m.status === 'queued' ? ', ממתין לחיבור' : m.status === 'sending' ? ', נשלח' : m.status === 'waiting' ? ', ממתין לעצירת התשובה ואז יישלח' : m.status === 'error' ? ', לא נשלח' : ''}</h3>
    <div class={`msg-user ${m.status === 'error' ? 'failed' : ''} ${m.status === 'waiting' ? 'waiting' : ''} ${m.parts.some(p => p.kind === 'attachments') ? 'has-atts' : ''}`} dir="auto">{m.parts.map((p, i) => p.kind === 'text' ? <span key={i} class="msg-user-text">{p.md}</span> : p.kind === 'attachments' ? <MessageAttachments key={i} items={p.items} /> : null)}
      <span class="msg-time num" aria-hidden="true">{m.status === 'queued' ? <><Icon name="schedule" size={14} />ממתין לחיבור</> : m.status === 'sending' ? <><Icon name="schedule" size={14} />שולח…</> : m.status === 'waiting' ? <><Icon name="hourglass" size={14} />ממתין…</> : hm(m.createdAt)}</span></div>
    {m.status === 'error' && <div class="msg-fail"><Icon name="error" size={16} /><span>{m.error ?? 'לא נשלח'}</span><Button variant="text" size="xs" icon="refresh" onClick={() => onRetry(m)}>שלח שוב</Button></div>}
  </article>;
  const busy = m.status === 'streaming' || m.status === 'thinking';
  return <article class="msg-ai" aria-labelledby={hid} aria-busy={busy}>
    <HermesAvatar />
    <div class="msg-body">
      <h3 id={hid} class="msg-meta"><span class="t-label-l" style={{ color: 'var(--md-sys-color-on-surface)' }}>בבא בוט</span><span class="num">{hm(m.createdAt)}</span>
        {busy && (m.stopping || stopping) ? <span class="msg-stopping">· עוצר…</span> : m.status === 'streaming' && <span>· כותב…</span>}{m.status === 'cancelled' && <span>· נעצר</span>}</h3>
      <ActivityView a={m.activity} status={m.status} approvals={approvals} />
      {m.parts.map((p, i) => {
        const lastText = !m.parts.slice(i + 1).some(q => q.kind === 'text' || q.kind === 'otp' || q.kind === 'approval');
        if (p.kind === 'text') return <StreamingMarkdown key={i} md={p.md} streaming={m.status === 'streaming' && lastText} />;
        if (p.kind === 'tools') return <div key={i} class="tools" role="list" aria-label="כלים שהופעלו">{p.tools.map(t => <span role="listitem" key={t.id}><Chip kind="tool" state={t.state} icon={t.state === 'done' ? 'check_circle' : 'error'}
          label={`${t.label}: ${t.state === 'running' ? 'רץ' : t.state === 'done' ? 'הושלם' : 'נכשל'}`}>{t.label}</Chip></span>)}</div>;
        if (p.kind === 'approval') return <ApprovalCard key={p.approval.id} a={p.approval} onDecide={onDecide} onScreen={onScreen} fromTool={m.activity?.steps.find(st => st.approvalId === p.approval.id)?.tool} />;
        if (p.kind === 'otp') return <OtpCard key={p.otp.id} o={p.otp} />;
        return null;
      })}
      {m.status === 'cancelled' && <p class="msg-cancelled">{m.parts.some(p => p.kind !== 'text' || p.md.trim()) ? 'התשובה נעצרה באמצע.' : 'התשובה נעצרה לפני שהתחילה.'}</p>}
      {m.stopNote && <p class="msg-stopnote"><Icon name="info" size={16} /><span>{STOP_NOTE}</span></p>}
      {m.status === 'error' && <StatusContainer role="error" title="התשובה לא הושלמה" action={<Button variant="text" icon="refresh" onClick={() => onRetry(m)}>נסה שוב</Button>}>{m.error}</StatusContainer>}
    </div>
  </article>;
}

/** Rename the open web conversation (Hermes session title). Titles are unique in Hermes: a clash comes back as 409 title_in_use. */
function RenameDialog({ title, onSave, onClose }: { title: string; onSave: (t: string) => Promise<string | null>; onClose: () => void }) {
  const [v, setV] = useState(title); const [err, setErr] = useState<string | undefined>(); const [busy, setBusy] = useState(false);
  const t = v.replace(/\s+/g, ' ').trim();
  const save = async () => { if (!t || busy) return; if (t === title) return onClose(); setBusy(true); const e = await onSave(t); setBusy(false);
    if (e) { setErr(e); requestAnimationFrame(() => (document.querySelector('.rename-form input') as HTMLInputElement | null)?.select()); } else onClose(); };
  return <Dialog title="שינוי שם לשיחה" icon="edit" onClose={onClose}
    actions={<><Button variant="text" onClick={onClose}>ביטול</Button><Button variant="text" onClick={save} disabled={!t || busy}>שמור</Button></>}>
    <form class="rename-form" onSubmit={e => { e.preventDefault(); save(); }}>
      <TextField label="שם השיחה" value={v} onInput={x => { setV(x); setErr(undefined); }} maxLength={80} dir="auto" error={err} supporting="מופיע ברשימת השיחות" />
    </form>
  </Dialog>;
}

/** Delete confirmation (M3 basic dialog). Hermes deletes the session for good, so it says so. */
function DeleteDialog({ title, onDelete, onClose }: { title: string; onDelete: () => Promise<string | null>; onClose: () => void }) {
  const [err, setErr] = useState<string | undefined>(); const [busy, setBusy] = useState(false);
  const go = async () => { if (busy) return; setBusy(true); const e = await onDelete(); setBusy(false); if (e) setErr(e); else onClose(); };
  return <Dialog title="למחוק את השיחה?" icon="delete" onClose={onClose}
    actions={<><Button variant="text" onClick={onClose} class="del-cancel">ביטול</Button><Button variant="text" class="del-confirm danger-text" onClick={go} disabled={busy}>{busy ? 'מוחק…' : 'מחיקה'}</Button></>}>
    <span class="del-body">אי אפשר לשחזר. השיחה <bdi class="emph">«{title}»</bdi> תימחק מבבא בוט, כולל כל ההודעות שבה.</span>
    {err && <span class="del-err" role="alert">{err}</span>}
  </Dialog>;
}

const PLACEHOLDER = bidiAttr('כתוב לבבא בוט…');
type AttachState = ReturnType<typeof useAttachments>;
/** While a turn runs: empty composer = Stop (then "עוצר…"); typed text = "עצור ושלח" (the proxy stops the turn and sends this right after it ends). */
function Composer({ onSend, onStop, streaming, stopping = false, waiting = false, conn, inputRef, att, onJump, prefill }: { onSend: (t: string, a: Attachment[]) => void; onStop: () => void; streaming: boolean; stopping?: boolean; waiting?: boolean; conn: ConnState; inputRef: { current: HTMLTextAreaElement | null }; att?: AttachState; onJump?: () => void; prefill?: { t: string; n: number } }) {
  const [text, setText] = useState('');
  // "שאל את בבא בוט" from another tab: the question waits in the composer; nothing is sent until Ben presses send
  useEffect(() => { if (prefill?.t) { setText(prefill.t); requestAnimationFrame(() => { const el = inputRef.current; if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } }); } }, [prefill?.n]);
  const [menu, setMenu] = useState(false);
  const plus = useRef<HTMLButtonElement | null>(null);
  const n = att?.items.length ?? 0;
  const multi = text.includes('\n') || text.length > 34 || n > 0;
  useEffect(() => { const el = inputRef.current; if (el) { el.style.height = 'auto'; el.style.height = el.scrollHeight + 'px'; } }, [text]);
  const uploading = !!att?.uploading, ready = att?.ready ?? [];
  const stopSend = streaming && conn !== 'offline';   // a send now = "עצור ושלח"
  const canSend = (!!text.trim() || ready.length > 0) && !uploading && !(stopSend && waiting);
  const send = () => { const t = text.trim(); if (!canSend) return; onSend(t, ready); setText(''); att?.clear(); };
  const textarea = <>
      {/* Empty → dir=rtl so the Hebrew placeholder lays out RTL; once typing, dir=auto follows the first strong character. */}
      <textarea ref={inputRef} id="composer-input" rows={1} dir={text ? 'auto' : 'rtl'} placeholder={PLACEHOLDER} aria-label="הודעה לבבא בוט" aria-describedby="composer-help" value={text}
        enterkeyhint="send" onInput={e => setText((e.target as HTMLTextAreaElement).value)}
        onPaste={att ? (e => { const fs = e.clipboardData?.files; if (fs && fs.length) { e.preventDefault(); att.add(fs); } }) : undefined}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
          if (e.key === 'Escape' && streaming && !stopping) { e.preventDefault(); onStop(); }
        }} />
      <span id="composer-help" class="sr-only">Enter לשליחה, Shift+Enter לשורה חדשה{streaming ? ', Escape לעצירת התשובה. הודעה שתשלח עכשיו תעצור את התשובה ותישלח מיד אחריה' : ''}{att ? '. אפשר להדביק תמונה.' : ''}</span>
      {streaming && !text.trim() && !n
        ? stopping
          ? <Button variant="tonal" class="stop-btn stopping" icon="hourglass" disabled aria-live="polite">עוצר…</Button>
          : <IconButton icon="stop_circle" label="עצור את התשובה" variant="tonal" class="stop-btn" onClick={onStop} />
        : (text.trim() || n) && stopSend
          ? <Button variant="filled" class="stop-send-btn" icon={waiting ? 'hourglass' : 'stop_circle'} type="submit" disabled={!canSend}
              title={waiting ? 'כבר ממתינה הודעה לשליחה אחרי העצירה' : 'עוצר את התשובה ושולח את ההודעה מיד אחריה'}>{waiting ? 'ממתין…' : 'עצור ושלח'}</Button>
        : text.trim() || n
          ? <IconButton icon="send" label={uploading ? 'ממתין לסיום ההעלאה' : conn === 'offline' ? 'הוסף לתור' : 'שלח'} variant="filled" type="submit" disabled={!canSend} />
          : <IconButton icon="mic" label="הקלטה קולית (בקרוב)" aria-disabled="true" />}
  </>;
  return <div class="composer-wrap">
    {onJump && <div class="jump-latest"><IconButton icon="arrow_downward" label="לתשובה האחרונה" variant="tonal" onClick={onJump} /></div>}
    {conn === 'offline' && <div class="composer-note"><StatusContainer role="error" icon="cloud_off" title="אין חיבור לשרת הבית" live="assertive">הודעות שתכתוב יישלחו כשהחיבור יחזור. אישורים זמינים גם בטלגרם.</StatusContainer></div>}
    {!att
      /* attachments flag off: exactly the phase-1 composer */
      ? <form class={`composer ${multi ? 'multiline' : ''}`} onSubmit={e => { e.preventDefault(); send(); }} aria-label="כתיבת הודעה">
          <IconButton icon="add" label="צרף קובץ או תמונה (בקרוב)" aria-disabled="true" />
          {textarea}
        </form>
      : <form class={`composer att-on ${multi ? 'multiline' : ''} ${n ? 'has-atts' : ''}`} onSubmit={e => { e.preventDefault(); send(); }} aria-label="כתיבת הודעה">
          <AttachTray items={att.items} onRemove={k => { att.remove(k); inputRef.current?.focus(); }} onRetry={att.retry} />
          <span class="composer-row">
            <span ref={el => { plus.current = el?.querySelector('button') ?? null; }}><IconButton icon="add" label="צרף תמונה או PDF" aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu(true)} disabled={conn === 'offline'} /></span>
            {textarea}
          </span>
        </form>}
    {att && menu && <AttachMenu anchor={plus.current} onClose={() => { setMenu(false); plus.current?.focus(); }} onFiles={fs => att.add(fs)} />}
  </div>;
}

const SUGGEST = [
  { icon: 'monitor_heart', t: 'מה מצב השרת והשירותים?' },
  { icon: 'calendar_month', t: 'מה יש לי ביומן השבוע?' },
  { icon: 'cart', t: 'מה ברשימת הקניות?' },
];

/** scrollbar-left: at rail widths (ds.css ≥840 px) the .shell-main column scrolls; on phones the document does. */
const scrollerOf = (el: Element | null): Element => {
  const m = el?.closest('.shell-main'); return m && /auto|scroll/.test(getComputedStyle(m).overflowY) ? m : (document.scrollingElement ?? document.documentElement);
};
export function ChatScreen({ scenario, onAuthRequired, source, suggestions = SUGGEST, attachRef, attachments = features.attachments, account }: { scenario: string; onAuthRequired?: () => void; source?: ChatSource; suggestions?: { icon: string; t: string }[]; attachRef?: { current: ((f: File[]) => void) | null }; attachments?: boolean; account?: any }) {
  const src = useMemo(() => source ?? createChatSource(), [source, scenario]); const userName = useUserName();
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [cur, setCur] = useState(scenario === 'telegram' ? 'tg' : 'c1');
  const [msgs, setMsgs] = useState<Message[] | null>(null);
  const [older, setOlder] = useState<string | undefined>();
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [conn, setConn] = useState<ConnState>('online');
  const [drawer, setDrawer] = useState(false);
  const [renaming, setRenaming] = useState<Conversation | null>(null);
  const [pins, setPins] = usePins();
  const [rowMenu, setRowMenu] = useState<{ c: Conversation; el: HTMLElement; sheet: boolean } | null>(null);
  const [deleting, setDeleting] = useState<Conversation | null>(null);
  const [menuOpen, setMenuOpen] = useState(false); const menuBtn = useRef<HTMLButtonElement | null>(null);
  const [snack, setSnack] = useState<string | null>(null);
  const [announce, setAnnounce] = useState('');
  const [win, setWin] = useState(WINDOW);
  const curRef = useRef(cur); curRef.current = cur;
  const queue = useRef<{ sid: string; text: string; clientId: string; atts?: Attachment[] }[]>([]);
  const [stopReq, setStopReq] = useState<string | null>(null);   // runId Stop was pressed for (shows "עוצר…" before the server event)
  const [attErr, setAttErr] = useState<string | null>(null);
  const att = useAttachments(src, e => { setAttErr(e); setTimeout(() => setAttErr(x => x === e ? null : x), 7000); });
  if (attachRef) attachRef.current = attachments ? att.add : null;
  const [drag, setDrag] = useState(false);
  const dragDepth = useRef(0);
  const input = useRef<HTMLTextAreaElement | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const col = useRef<HTMLElement | null>(null);
  // Follow the bottom only while the user is there. The scroller is the page (phones) or the .shell-main column (rail widths, scrollbar-left); `stick` flips off when the
  // USER scrolls up (wheel / touch drag + its fling / scroll keys / scrollbar) and back on within NEAR px of the bottom. Height changes (token reveal in StreamingMarkdown runs on its
  // own rAF, activity steps, cards) are caught by a ResizeObserver, not by the [msgs] effect alone.
  // chat-autoscroll-r1 (Ben 07:04): a scrollTop drop that the user did not cause (scroll anchoring when the 80-message window drops its top
  // article, a keyboard / viewport resize, content-visibility re-measure) no longer counts as "scrolled up", and a send always pins to the bottom.
  const stick = useRef(true); const forceBottom = useRef(false); const intent = useRef(0);
  const [away, setAway] = useState(false); const awayRef = useRef(false);
  const toBottom = (smooth = false) => { const d = scrollerOf(col.current);
    d.scrollTo({ top: d.scrollHeight, behavior: smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'auto' }); };
  // step announcements: polite, coalesced (at most one per 1.2 s, latest wins), never per token
  const stepT = useRef<{ t: number; timer?: number; pending?: string }>({ t: 0 });
  const stepAnnounce = (txt: string) => {
    const st = stepT.current; st.pending = txt; const wait = Math.max(0, st.t + 1200 - Date.now());
    clearTimeout(st.timer); st.timer = setTimeout(() => { st.t = Date.now(); setAnnounce(st.pending!); }, wait) as unknown as number;
  };
  const toast = (t: string) => { setSnack(t); setTimeout(() => setSnack(s => s === t ? null : s), 4000); };

  // sessions
  useEffect(() => { src.listSessions().then(cs => { setConvs(cs); setPins(p => p.filter(id => cs.some(c => c.id === id))); if (cs.length && !cs.some(c => c.id === curRef.current)) setCur(cs[0].id); })
    .catch((e: ApiError) => e?.status === 401 ? onAuthRequired?.() : setLoadErr(e.message)); }, [src]);
  // messages of the open session
  const load = useCallback(() => {
    setMsgs(null); setLoadErr(null); stick.current = true;
    src.getMessages(cur).then(p => { setMsgs(p.items); setOlder(p.nextBefore); })
      .catch((e: ApiError) => { if (e?.status === 401) onAuthRequired?.(); else { setLoadErr(e?.message ?? String(e)); setMsgs([]); } });
  }, [src, cur]);
  const reloadRef = useRef(load); reloadRef.current = load;
  useEffect(() => { setWin(WINDOW); load(); }, [load]);
  // events
  useEffect(() => src.subscribe((e: ChatEvent) => {
    if (e.type === 'connection') { setConn(e.state); if (e.state === 'online') flush(); return; }
    if (e.type === 'auth.required') { onAuthRequired?.(); return; }
    if (e.type === 'resync') { src.listSessions().then(setConvs).catch(() => {}); reloadRef.current(); return; }
    if (e.type === 'session.updated') { setConvs(cs => [e.session, ...cs.filter(c => c.id !== e.session.id)]); return; }
    if (e.type === 'session.deleted') { removedRef.current(e.sessionId); return; }
    if (e.type === 'message.created' && e.message.role === 'assistant' && e.message.status === 'thinking' && e.message.sessionId === curRef.current) setAnnounce('בבא בוט חושב…');
    if (e.type === 'message.stopping' && e.sessionId === curRef.current) setAnnounce('עוצר את התשובה…');
    if (e.type === 'message.updated' && e.message.sessionId === curRef.current && e.message.status === 'error') setAnnounce(`ההודעה לא נשלחה: ${e.message.error ?? ''}`);
    if ((e.type === 'tool.start' || e.type === 'reasoning.step' || e.type === 'phase') && e.sessionId === curRef.current && e.step.state === 'running') stepAnnounce(e.type === 'tool.start' ? `מפעיל כלי: ${stepLine(e.step)}` : `${stepLine(e.step)}`);
    if (e.type === 'tool.end' && e.status === 'failed' && e.sessionId === curRef.current) stepAnnounce('כלי נכשל');
    if (e.type === 'approval.updated' && e.approval.state !== 'pending' && e.approval.decidedVia !== 'web') setAnnounce(`בקשת האישור "${e.approval.title}" ${e.approval.state === 'approved' ? 'אושרה' : e.approval.state === 'denied' ? 'נדחתה' : e.approval.state === 'expired' ? 'פגה ונדחתה אוטומטית' : 'נסגרה'}${e.approval.decidedVia?.startsWith('telegram') || !e.approval.kind ? ' בטלגרם' : ''}`);
    setMsgs(ms => {
      if (!ms) return ms;
      const next = applyEvent(ms, e, curRef.current);
      if (e.type === 'message.completed' && e.sessionId === curRef.current) {
        const m = next.find(x => x.id === e.messageId);
        if (m) clearTimeout(stepT.current.timer);
        if (m) setAnnounce(e.status === 'done' ? `בבא בוט: ${plain(m)}${m.activity ? ` (${activitySummary(m.activity, 'done')})` : ''}` : e.status === 'cancelled' ? 'התשובה נעצרה' : `שגיאה: ${e.error ?? ''}`);
      }
      if (e.type === 'message.part' && e.value.kind === 'approval' && e.value.approval.state === 'pending') setAnnounce(`נדרש אישור: ${e.value.approval.title}`);
      return next;
    });
  }), [src]);
  // keep the newest message in view while streaming (only if the user is at the bottom); after a send ALWAYS (his own message).
  // Layout effect: runs right after the DOM append, in the same task as any scroll-anchoring shift, so no scroll event can unstick in between.
  useLayoutEffect(() => {
    if (forceBottom.current) { forceBottom.current = false; stick.current = true; if (awayRef.current) setAway(awayRef.current = false); }
    if (stick.current || scenario === 'otp') { toBottom(); requestAnimationFrame(() => { if (stick.current) toBottom(); }); }
  }, [msgs]);
  useEffect(() => {
    let lastY = scrollerOf(col.current).scrollTop;
    let touching = false, dragged = false;   // a finger on the screen + scroll = a drag; a plain tap (focus the composer, press send) is not
    const userNow = () => touching || Date.now() < intent.current;
    const onScroll = (e: Event) => {   // capture: element scroll events do not bubble; only the active scroller counts (not the textarea / chat list)
      const d = scrollerOf(col.current); if (e.target !== d && !(e.target === document && d === (document.scrollingElement ?? document.documentElement))) return;
      const y = d.scrollTop, gap = d.scrollHeight - y - d.clientHeight;
      if (touching) dragged = true;
      if (userNow()) intent.current = Math.max(intent.current, Date.now() + 250);   // a touch fling keeps scrolling after touchend
      if (gap < NEAR) stick.current = true; else if (y < lastY - 1 && userNow()) stick.current = false;
      lastY = y; if (awayRef.current !== !stick.current) setAway(awayRef.current = !stick.current);
    };
    const mark = () => { intent.current = Date.now() + 800; };
    const tStart = () => { touching = true; dragged = false; };
    const tEnd = () => { touching = false; intent.current = dragged ? Date.now() + 250 : 0; dragged = false; };
    const onKey = (e: KeyboardEvent) => { const t = e.target as HTMLElement; if (/^(PageUp|PageDown|ArrowUp|ArrowDown|Home|End| )$/.test(e.key) && !/INPUT|TEXTAREA|SELECT/.test(t.tagName) && !t.isContentEditable) mark(); };
    const onDown = (e: PointerEvent) => { const d = scrollerOf(col.current); if (e.target === d || e.target === document.documentElement) mark(); };   // scrollbar drag
    // keyboard open/close (visualViewport on iOS / Android resizes-visual; window resize on resizes-content): re-pin while pinned
    let raf = 0; const onVV = () => { if (!stick.current) return; cancelAnimationFrame(raf); raf = requestAnimationFrame(() => { if (stick.current) toBottom(); }); };
    const vv = window.visualViewport;
    addEventListener('scroll', onScroll, { passive: true, capture: true });
    addEventListener('wheel', mark, { passive: true, capture: true }); addEventListener('touchmove', mark, { passive: true, capture: true });
    addEventListener('touchstart', tStart, { passive: true, capture: true }); addEventListener('touchend', tEnd, { passive: true, capture: true }); addEventListener('touchcancel', tEnd, { passive: true, capture: true });
    addEventListener('keydown', onKey, { capture: true }); addEventListener('pointerdown', onDown, { capture: true });
    addEventListener('resize', onVV); vv?.addEventListener('resize', onVV);
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { if (stick.current) toBottom(); }) : null;
    if (col.current) ro?.observe(col.current);
    return () => { removeEventListener('scroll', onScroll, { capture: true }); removeEventListener('wheel', mark, { capture: true }); removeEventListener('touchmove', mark, { capture: true });
      removeEventListener('touchstart', tStart, { capture: true }); removeEventListener('touchend', tEnd, { capture: true }); removeEventListener('touchcancel', tEnd, { capture: true });
      removeEventListener('keydown', onKey, { capture: true }); removeEventListener('pointerdown', onDown, { capture: true });
      removeEventListener('resize', onVV); vv?.removeEventListener('resize', onVV); cancelAnimationFrame(raf); ro?.disconnect(); };
  }, []);
  // keyboard: "/" focuses the composer
  useEffect(() => { const k = (e: KeyboardEvent) => { const t = e.target as HTMLElement; if (e.key === '/' && !/INPUT|TEXTAREA/.test(t.tagName) && !t.isContentEditable) { e.preventDefault(); input.current?.focus(); } };
    addEventListener('keydown', k); return () => removeEventListener('keydown', k); }, []);

  const deliver = async (sid: string, text: string, clientId: string, atts?: Attachment[], interrupt = false) => {
    try { await src.send(sid, text, clientId, atts, interrupt ? { interruptActive: true } : undefined); setMsgs(ms => ms && ms.map(m => m.clientId === clientId && m.status === 'sending' ? { ...m, status: 'done' } : m)); }
    catch (err) {
      const e = err as ApiError;
      if (e?.status === 401) { onAuthRequired?.(); return; }
      if (!navigator.onLine || e?.status === 0 || conn === 'offline' || (err as Error)?.message === 'offline') {
        queue.current.push({ sid, text, clientId, atts }); setMsgs(ms => ms && ms.map(m => m.clientId === clientId ? { ...m, status: 'queued' } : m)); return; }
      const msg = e?.code === 'run_active' && interrupt ? 'כבר ממתינה הודעה אחת לשליחה אחרי העצירה' : e?.status === 429 ? `יותר מדי הודעות. נסה שוב בעוד ${e.problem.retryAfter ?? 10} שניות` : e?.message ?? 'לא נשלח';
      setMsgs(ms => ms && ms.map(m => m.clientId === clientId ? { ...m, status: 'error', error: msg } : m));
    }
  };
  function flush() { const q = queue.current.splice(0); q.forEach(x => { setMsgs(ms => ms && ms.map(m => m.clientId === x.clientId ? { ...m, status: 'sending' } : m)); deliver(x.sid, x.text, x.clientId, x.atts); }); }
  /** "עצור ושלח" fallback: the proxy gives up after ~20 s (message.updated error); if that event is lost, the client does it at 22 s. */
  const waitGuard = (clientId: string) => setTimeout(() => setMsgs(ms => ms && ms.map(m => m.clientId === clientId && m.status === 'waiting'
    ? { ...m, status: 'error', error: 'התשובה הקודמת לא נעצרה בזמן, לא שלחתי. אפשר לשלוח שוב.' } : m)), 22000);
  const send = (text: string, atts: Attachment[] = []) => {
    const clientId = uid();
    const interrupt = !!active && conn !== 'offline';
    if (interrupt && active?.runId) setStopReq(active.runId);
    const optimistic: Message = { id: 'local-' + clientId, clientId, sessionId: cur, role: 'user', createdAt: new Date().toISOString(), status: conn === 'offline' ? 'queued' : interrupt ? 'waiting' : 'sending',
      parts: [...(atts.length ? [{ kind: 'attachments' as const, items: atts }] : []), ...(text ? [{ kind: 'text' as const, md: text }] : [])] };
    setMsgs(ms => [...(ms ?? []), optimistic]); stick.current = true; forceBottom.current = true;
    if (conn === 'offline') { queue.current.push({ sid: cur, text, clientId, atts }); return; }
    if (interrupt) waitGuard(clientId);
    deliver(cur, text, clientId, atts, interrupt);
  };
  const textOf = (m: Message) => (m.parts.find(p => p.kind === 'text') as { md: string } | undefined)?.md ?? '';
  const attsOf = (m: Message) => (m.parts.find(p => p.kind === 'attachments') as { items: Attachment[] } | undefined)?.items ?? [];
  const retry = (m: Message) => {
    if (m.role === 'user' && m.clientId) {   // "שלח שוב": if a turn is still running, it is a "עצור ושלח" again
      const interrupt = !!active; const cid = m.clientId;
      setMsgs(ms => ms && ms.map(x => x.id === m.id ? { ...x, status: interrupt ? 'waiting' : 'sending', error: undefined } : x));
      if (interrupt) waitGuard(cid);
      deliver(cur, textOf(m), cid, attsOf(m), interrupt); return; }
    // assistant failure: resend the user message that preceded it, as a new run
    const i = msgs?.findIndex(x => x.id === m.id) ?? -1; const prev = msgs?.slice(0, i).reverse().find(x => x.role === 'user');
    if (prev) send(textOf(prev), attsOf(prev));
  };
  const active = msgs?.find(m => m.role === 'assistant' && (m.status === 'streaming' || m.status === 'thinking'));
  const stopping = !!active && (!!active.stopping || (!!active.runId && stopReq === active.runId));
  const waitingMsg = !!active && !!msgs?.some(m => m.role === 'user' && m.status === 'waiting');
  const stop = () => {
    const rid = active?.runId; if (!rid || stopping) return; setStopReq(rid);
    src.cancel(rid).catch((e: ApiError) => { if (e?.code === 'run_not_active' || e?.status === 404) return; setStopReq(s => s === rid ? null : s); toast('לא הצלחתי לעצור. נסה שוב'); });
  };
  const onDecide = async (id: string, d: 'approve' | 'deny') => {
    const a = approvalsRef.current[id];
    try {
      const r = await src.decide(id, d, a?.nonce);
      setMsgs(ms => ms && applyEvent(ms, { type: 'approval.updated', approval: r.approval }, cur));
      toast(r.alreadyDecided ? (a?.kind ? 'כבר הוחלט במקום אחר. הכרטיס עודכן' : 'כבר הוחלט בטלגרם. הכרטיס עודכן')
        : d === 'approve' ? (a?.kind && a.kind !== 'hermes' ? 'אושר. Command Center מבצע' : 'אושר. בבא בוט ממשיך') : (a?.kind && a.kind !== 'hermes' ? 'נדחה. כלום לא יבוצע' : 'נדחה. בבא בוט לא יבצע'));
    } catch (e) {
      const er = e as ApiError; const ap = er?.problem?.approval as Approval | undefined;
      if (ap) setMsgs(ms => ms && applyEvent(ms, { type: 'approval.updated', approval: ap }, cur));   // fresh state (and a fresh nonce after a failed send)
      toast(er?.code === 'turn_stopped' ? 'עצרת את התשובה, הבקשה נדחית. לא בוצע כלום' : er?.status === 410 ? 'פג התוקף של הבקשה. לא בוצע כלום' : er?.code === 'bad_nonce' ? 'הכרטיס לא עדכני. רענן את הדף' : er?.status === 429 ? 'יותר מדי ניסיונות. נסה שוב בעוד דקה' : 'ההחלטה לא נשלחה ולא בוצע כלום. נסה שוב');
      throw e;
    }
  };
  const onScreen = src.seasonScreen ? (id: string, what: 'files' | 'status') => src.seasonScreen!(id, what) : undefined;
  const approvalsRef = useRef<Record<string, Approval>>({});
  const creating = useRef(false);
  const newChatRef = useRef<() => void>(() => {});
  const newChat = async () => {
    const open = () => { setDrawer(false); input.current?.focus(); };
    // already on an empty, writable conversation: that IS a new chat (no second empty session, no duplicate title)
    if (msgs && msgs.length === 0 && !loadErr && curConv && !curConv.readOnly) return open();
    if (creating.current) return; creating.current = true;
    const known = new Set(convs.map(c => c.id));
    let s: Conversation | undefined;
    try { s = await src.createSession(); }
    catch { // the create can succeed upstream while its reply fails (live kit 502): pick the session that just appeared
      s = await src.listSessions().then(cs => cs.find(c => !known.has(c.id) && !c.readOnly)).catch(() => undefined); }
    finally { creating.current = false; }
    if (!s?.id) return toast('לא הצלחתי לפתוח שיחה חדשה');
    const ns = s; setConvs(cs => [ns, ...cs.filter(c => c.id !== ns.id)]); setCur(ns.id); open();
  };
  newChatRef.current = newChat;
  const rename = async (t: string) => {
    if (!src.renameSession) return null;
    const id = renaming?.id ?? cur;
    try { const s = await src.renameSession(id, t); setConvs(cs => cs.map(c => c.id === s.id ? { ...c, ...s } : c)); toast('השם עודכן'); return null; }
    catch (e) { const er = e as ApiError; return er?.code === 'title_in_use' ? 'כבר יש שיחה בשם הזה. בחר שם אחר' : er?.message ?? 'לא הצלחתי לשנות את השם'; }
  };
  // after a delete (here or in another tab): drop it from the list; if it was open, go to the newest remaining chat, else a fresh empty one
  const removed = (id: string) => {
    let rest: Conversation[] = [];
    setConvs(cs => (rest = cs.filter(c => c.id !== id))); setPins(p => p.filter(x => x !== id));
    if (curRef.current !== id) return;
    const next = rest[0];
    if (next) { setCur(next.id); return; }
    src.createSession().then(ns => { setConvs(cs => [ns, ...cs.filter(c => c.id !== ns.id)]); setCur(ns.id); }).catch(() => toast('לא הצלחתי לפתוח שיחה חדשה'));
  };
  const removedRef = useRef(removed); removedRef.current = removed;
  /** One menu for a chat: the row ⋯ in the list and the header ⋮ share it. Delete only where the server allows it (weblive_ kit chats, not the preflight one). */
  const convItems = (c: Conversation, fromSheet = false): MenuItemDef[] => {
    const isPinned = pins.includes(c.id); const leave = (f: () => void) => () => { if (fromSheet) setDrawer(false); f(); };
    return [
      ...(src.renameSession && !c.readOnly ? [{ id: 'rename', label: 'שינוי שם', icon: 'edit', onSelect: leave(() => setRenaming(c)) }] : []),
      { id: 'pin', label: isPinned ? 'ביטול נעיצה' : 'נעיצה', icon: isPinned ? 'keep_off' : 'keep',
        onSelect: () => { setPins(p => isPinned ? p.filter(x => x !== c.id) : [c.id, ...p.filter(x => x !== c.id)]); toast(isPinned ? 'הנעיצה בוטלה' : 'השיחה ננעצה'); } },
      ...(src.deleteSession && !c.readOnly && c.canDelete !== false ? [{ id: 'delete', label: 'מחיקה', icon: 'delete', danger: true, sep: true, onSelect: leave(() => setDeleting(c)) }] : []),
    ];
  };
  const del = async (c: Conversation) => {
    if (!src.deleteSession) return null;
    try { await src.deleteSession(c.id); removed(c.id); toast('השיחה נמחקה'); return null; }
    catch (e) { const er = e as ApiError; if (er?.status === 404) { removed(c.id); return null; }
      return er?.code === 'run_active' ? 'בבא בוט עדיין עונה בשיחה הזו. עצור את התשובה ונסה שוב.'
        : er?.code === 'approval_pending' ? 'יש בשיחה הזו בקשת אישור פתוחה. אשר או דחה אותה (או חכה שתפוג) ואז מחק.' : er?.message ?? 'לא הצלחתי למחוק את השיחה'; }
  };
  useEffect(() => { const h = () => newChatRef.current(); addEventListener('hermes:new-chat', h); return () => removeEventListener('hermes:new-chat', h); }, []);
  const [prefill, setPrefill] = useState<{ t: string; n: number } | undefined>();
  useEffect(() => { const take = () => { let t: string | null = null; try { t = sessionStorage.getItem('hk.chat.prefill'); sessionStorage.removeItem('hk.chat.prefill'); } catch { /* */ }
    if (t) setPrefill(p => ({ t: t!, n: (p?.n ?? 0) + 1 })); }; take(); addEventListener('hermes:prefill', take); return () => removeEventListener('hermes:prefill', take); }, []);
  const loadOlder = async () => { if (!older) return; const p = await src.getMessages(cur, older); setMsgs(ms => [...p.items, ...(ms ?? [])]); setOlder(p.nextBefore); };
  const curConv = convs.find(c => c.id === cur);
  const approvals = useMemo(() => { const r: Record<string, Approval> = {}; for (const m of msgs ?? []) for (const p of m.parts) if (p.kind === 'approval') r[p.approval.id] = p.approval; return r; }, [msgs]);
  approvalsRef.current = approvals;
  const pendingApprovals = (msgs ?? []).flatMap(m => m.parts).filter(p => p.kind === 'approval' && p.approval.state === 'pending').length;
  const shown = msgs && msgs.length > win ? msgs.slice(-win) : msgs;
  const hiddenLocal = msgs && msgs.length > win ? msgs.length - win : 0;

  return <div class="chat-layout">
    <a class="skip-link" href="#composer-input" onClick={e => { e.preventDefault(); input.current?.focus(); }}>דלג לכתיבת הודעה</a>
    <aside class="conv-pane" aria-label="שיחות"><ConvList convs={convs} current={cur} onPick={setCur} onNew={newChat} example={src.kind === 'mock'} pins={pins} menuFor={rowMenu && !rowMenu.sheet ? rowMenu.c.id : null} onMenu={(c, el) => setRowMenu({ c, el, sheet: false })} /></aside>
    <main ref={col} class="chat-col" aria-label={`שיחה: ${curConv?.title ?? 'בבא בוט'}`}
      onDragEnter={e => { if (!attachments || curConv?.readOnly || !e.dataTransfer?.types.includes('Files')) return; e.preventDefault(); dragDepth.current++; setDrag(true); }}
      onDragOver={e => { if (drag) e.preventDefault(); }}
      onDragLeave={() => { if (--dragDepth.current <= 0) { dragDepth.current = 0; setDrag(false); } }}
      onDrop={e => { if (!drag) return; e.preventDefault(); dragDepth.current = 0; setDrag(false); if (e.dataTransfer?.files.length) att.add(e.dataTransfer.files); }}>
      {attachments && <div id="att-live" class="sr-only" aria-live="polite">{attErr ? `לא צירפתי: ${attErr}` : ''}</div>}
      {drag && <div class="drop-overlay" aria-hidden="true"><div class="drop-card"><Icon name="upload_file" size={40} /><span class="t-title-m">שחרר כאן כדי לצרף</span><span class="t-body-m c-variant">תמונות או PDF · עד 6 קבצים</span></div></div>}
      <TopAppBar
        leading={<span class="conv-toggle"><IconButton icon="chat" label="שיחות" aria-haspopup="dialog" aria-expanded={drawer} onClick={() => setDrawer(true)} /></span>}
        title={msgs && msgs.length ? curConv?.title ?? 'בבא בוט' : 'בבא בוט'}
        subtitle={<span aria-live="polite">{curConv?.readOnly ? <><Icon name="send" size={14} />{PLATFORM[curConv.source]} · קריאה בלבד</> : conn === 'online' ? <><Icon name="check_circle" size={14} />מחובר · ערוץ האתר</> : conn === 'reconnecting' ? <><Icon name="sync" size={14} />מתחבר מחדש…</> : <><Icon name="cloud_off" size={14} />לא מחובר</>}</span>}
        actions={<>{src.kind === 'mock' && <span class="example-tag"><Icon name="info" />נתוני דוגמה</span>}
          {curConv && <span ref={el => { menuBtn.current = el?.querySelector('button') ?? null; }}>
            <IconButton icon="more_vert" label="אפשרויות לשיחה" class="conv-menu-btn" aria-haspopup="menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)} /></span>}
          <Button variant="tonal" icon="add" class="new-chat-top" aria-label="צ׳אט חדש" title="צ׳אט חדש" onClick={newChat}><span class="new-chat-label">צ׳אט חדש</span></Button>{account}</>}
        progress={conn === 'reconnecting' ? <LinearProgress indeterminate label="מתחבר מחדש" /> : null} />
      <ChatHints pendingApprovals={pendingApprovals} />
      <div class="sr-only" aria-live="polite" aria-atomic="true">{announce}</div>
      {loadErr && <div class="hints"><StatusContainer role="error" title="לא הצלחתי לטעון את השיחה" action={<Button variant="text" icon="refresh" onClick={load}>נסה שוב</Button>}>{loadErr}</StatusContainer></div>}
      {msgs === null ? <div class="empty"><LoadingIndicator contained label="טוען שיחה" /></div>
        : msgs.length === 0 && !loadErr ? <div class="empty">
          <HermesAvatar size={88} />
          <h2 class="t-headline-m emph">{userName ? `במה אפשר לעזור, ${userName}?` : 'במה אפשר לעזור?'}</h2>
          <p class="t-body-l c-variant">בבא בוט מחובר ל-Command Center: מצב השרת, היומן ורשימת הקניות. פעולות רגישות תמיד מבקשות אישור.</p>
          <div class="suggestions">{suggestions.map(s => <Chip key={s.t} kind="suggestion" icon={s.icon} onClick={() => send(s.t)}>{s.t}</Chip>)}</div>
        </div>
        : <div class="thread" role="log" aria-label="הודעות" aria-live="off">
          {(older || hiddenLocal > 0) && <Button variant="text" icon="history" onClick={hiddenLocal ? () => setWin(w => w + WINDOW) : loadOlder} class="load-older">הודעות קודמות</Button>}
          {shown!.map(m => <MessageView key={m.id} m={m} onDecide={onDecide} onRetry={retry} approvals={approvals} onScreen={onScreen} stopping={stopping && m.id === active?.id} />)}
          <div ref={end} />
        </div>}
      {curConv?.readOnly
        ? <div class="composer-wrap"><div class="composer-note"><StatusContainer role="neutral" icon={curConv.source === 'telegram' ? 'send' : 'schedule'}
            title={`שיחת ${PLATFORM[curConv.source]} · קריאה בלבד`}>
            שיחות האתר נפרדות מטלגרם. כדי להמשיך כאן, פתח שיחה חדשה.</StatusContainer></div></div>
        : <>{attachments && attErr && <div class="composer-wrap att-err-wrap"><div class="composer-note"><StatusContainer role="error" title="לא צירפתי" action={<IconButton icon="close" label="סגור" onClick={() => setAttErr(null)} />}>{attErr}</StatusContainer></div></div>}
          <Composer onSend={send} onStop={stop} streaming={!!active} stopping={stopping} waiting={waitingMsg} conn={conn} inputRef={input} att={attachments ? att : undefined} prefill={prefill}
            onJump={away && shown?.length ? () => { stick.current = true; setAway(awayRef.current = false); toBottom(true); } : undefined} /></>}
    </main>
    {drawer && <BottomSheet label="שיחות" onClose={() => setDrawer(false)}><ConvList convs={convs} current={cur} onPick={id => { setCur(id); setDrawer(false); }} onNew={newChat} example={src.kind === 'mock'}
      pins={pins} menuFor={rowMenu?.sheet ? rowMenu.c.id : null} onMenu={(c, el) => setRowMenu({ c, el, sheet: true })} /></BottomSheet>}
    {menuOpen && curConv && <Menu label={`אפשרויות לשיחה ${curConv.title}`} anchor={menuBtn.current} onClose={() => setMenuOpen(false)} items={convItems(curConv)} />}
    {rowMenu && <Menu label={`אפשרויות לשיחה ${rowMenu.c.title}`} anchor={rowMenu.el} onClose={() => setRowMenu(null)} items={convItems(rowMenu.c, rowMenu.sheet)} />}
    {renaming && <RenameDialog title={renaming.title} onSave={rename} onClose={() => setRenaming(null)} />}
    {deleting && <DeleteDialog title={deleting.title} onDelete={() => del(deleting)} onClose={() => setDeleting(null)} />}
    {snack && <Snackbar text={snack} action="סגור" onAction={() => setSnack(null)} />}
  </div>;
}
