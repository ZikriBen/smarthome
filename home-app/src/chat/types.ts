/**
 * Web chat contract (v1). Mirrors docs/api-contract.md + docs/openapi.yaml.
 * The browser talks ONLY to the home-app backend proxy (same origin, session cookie). The proxy maps this onto
 * Hermes api_server (/api/sessions…, chat/stream) and command-center (/v1/approvals…, otp inbox).
 * No Hermes or command-center token ever reaches the browser.
 */
export type ConnState = 'online' | 'reconnecting' | 'offline';
export type Platform = 'web' | 'telegram' | 'cron' | 'oneshot';

export interface Approval {
  id: string;            // command-center approval id (18 hex)
  shortId: string;       // shown to the user, same as Telegram ("#a3f9")
  sessionId?: string;
  title: string;         // what, in words
  command?: string;      // what, exactly (as redacted by Hermes/command-center)
  target?: string;
  why: string;
  impact?: string;
  createdAt?: string;
  expiresAt: string;     // command-center TTL (900 s)
  state: 'pending' | 'approved' | 'denied' | 'expired' | 'failed' | 'closed';  // closed = decided elsewhere / run ended (already decided)
  webDecision?: boolean; // false = display only on the web (e.g. the live kit): no buttons, decide elsewhere
  // ---- live kit web approvals (phases 2b/2c/3b). All text comes from the server (Hermes event or Command Center), never from model text.
  kind?: 'hermes' | 'cc' | 'season';
  source?: 'hermes' | 'cc';
  tool?: string;          // tool that asked (English, LTR)
  action?: string;        // Command Center action (gmail_send, season_queue…)
  patterns?: string[];    // Hermes dangerous-command pattern keys
  choices?: ('once' | 'session' | 'deny')[]; // offered choices; never 'always'
  nonce?: string;         // single-use server nonce; required by POST …/decision (present only while pending + decidable)
  resultText?: string;    // outcome line (CC result_text / display text)
  alreadyDecided?: boolean;
  ccStatus?: string;
  season?: { lines: string[]; approveLabel: string; denyLabel: string; footer?: string; hasFiles?: boolean };
  decideHint?: string;   // shown instead of the buttons when webDecision === false
  stopped?: boolean;     // Stop pressed on this card's turn: buttons gone for good, the kit denies it (decideHint says so)
  decidedVia?: 'web' | 'telegram-button' | 'telegram-reply' | 'other';
  decidedBy?: string;
  decidedAt?: string;
}

/** OTP is Telegram-only and automatic. The web only gets STATUS metadata, never a code. */
export interface OtpStatus {
  id: string;
  site: 'hapoalim' | 'cal' | 'super_hist' | string;
  siteLabel: string;
  sessionId?: string;
  requestedAt: string;
  expiresAt: string;     // otp inbox TTL (180 s hapoalim/cal, 600 s default)
  state: 'pending' | 'received' | 'used' | 'expired';
  at?: string;
}

export interface ToolCall { id: string; name: string; label: string; state: 'running' | 'done' | 'failed'; detail?: string }

/** Uploaded file (contract v1.2). Bytes live in the proxy's upload store; Hermes gets images as image_url parts and PDFs as extracted text. */
export interface Attachment {
  id: string;               // proxy upload id
  kind: 'image' | 'pdf';
  name: string;             // original filename (display only, bidi-isolated)
  mime: string;
  size: number;             // bytes as uploaded
  width?: number; height?: number;
  pages?: number;           // PDF page count when cheap to read
  url: string;              // GET, same origin + session cookie (mock: blob:/data: URL)
  thumbUrl?: string;        // images: small preview
  expiresAt?: string;       // unsent uploads are garbage-collected
}

export type Part =
  | { kind: 'text'; md: string }
  | { kind: 'tools'; tools: ToolCall[] }
  | { kind: 'approval'; approval: Approval }
  | { kind: 'otp'; otp: OtpStatus }
  | { kind: 'attachments'; items: Attachment[] };

/**
 * Live activity of one assistant run (v1.1): reasoning summaries, tool calls and generic phases, in order.
 * Built from the typed run events below; persisted on the message so history shows the collapsed summary.
 * `origin: 'upstream'` = reported by Hermes itself; `'synthesized'` = inferred by the proxy (fallback, see hermes-chat.md §Activity).
 */
export type StepState = 'running' | 'succeeded' | 'failed';
export type StepKind = 'reasoning' | 'tool' | 'phase';
export interface ActivityStep {
  id: string;
  kind: StepKind;
  title: string;          // short Hebrew summary shown to Ben ("מחפש ברשת", "קורא את מצב המזגן")
  tool?: string;          // tool name exactly as Hermes reports it (English, shown LTR + isolated)
  args?: string;          // short args summary, ≤120 chars, secrets ALREADY redacted by the proxy
  detail?: string;        // reasoning text (accumulated from reasoning.delta) or a one-line result summary
  state: StepState;
  startedAt: string;
  endedAt?: string;
  durationMs?: number;
  error?: string;         // failed tools: short, redacted
  approvalId?: string;    // tool call that produced a command-center approval → links to the approval card
  origin?: 'upstream' | 'synthesized';
  note?: string;          // short provenance note for synthesized steps ("לפי לוג Command Center")
}
export interface Activity { startedAt: string; endedAt?: string; steps: ActivityStep[] }

/** 'waiting' = a "עצור ושלח" message: accepted by the proxy, sent to Hermes only after the stopped turn's `done`. */
export type MessageStatus = 'queued' | 'sending' | 'waiting' | 'thinking' | 'streaming' | 'done' | 'error' | 'cancelled';
export interface Message {
  id: string;
  sessionId?: string;
  clientId?: string;     // idempotency key for user messages
  runId?: string;        // assistant messages: the Hermes run producing it
  role: 'user' | 'assistant';
  createdAt: string;
  parts: Part[];
  status?: MessageStatus;
  error?: string;
  activity?: Activity;   // assistant messages only
  stopping?: boolean;    // assistant: Stop pressed, waiting for Hermes to end the turn ("עוצר…")
  stopNote?: boolean;    // assistant: stopped while a Command Center action was running/approved; it may still finish
}

/** GET /api/v1/chat/sessions → from Hermes api_server /api/sessions (source = platform). */
export interface Conversation {
  id: string; title: string; updatedAt: string; preview: string;
  source: Platform; readOnly?: boolean; pending?: number;
  /** false = the backend will not delete it (e.g. the kit's own preflight chat): no delete actions. */
  canDelete?: boolean;
}

export interface SeasonScreen { title: string; lines: string[]; rows: { picked: boolean; episodes: string; label: string; size: string; subs: string }[] }

export interface Page<T> { items: T[]; nextBefore?: string }

/** Events on GET /api/v1/events (SSE, `event:` = type, `id:` = monotonically increasing seq, resumable with Last-Event-ID). */
export type ServerEvent =
  | { type: 'session.updated'; session: Conversation }
  | { type: 'message.created'; message: Message }
  | { type: 'message.delta'; sessionId: string; messageId: string; part: number; text: string }
  | { type: 'message.part'; sessionId: string; messageId: string; part: number; value: Part }
  | { type: 'message.completed'; sessionId: string; messageId: string; status: 'done' | 'error' | 'cancelled'; error?: string; stopNote?: boolean }
  | { type: 'message.stopping'; sessionId: string; messageId: string }
  | { type: 'message.updated'; message: Message }   // a waiting ("עצור ושלח") user message was sent (done) or gave up (error)
  // ---- run activity (v1.1). `step` is a full upsert by id; deltas append. ----
  | { type: 'reasoning.step'; sessionId: string; messageId: string; step: ActivityStep }
  | { type: 'reasoning.delta'; sessionId: string; messageId: string; stepId: string; text: string }
  | { type: 'tool.start'; sessionId: string; messageId: string; step: ActivityStep }
  | { type: 'tool.end'; sessionId: string; messageId: string; stepId: string; status: 'succeeded' | 'failed'; endedAt: string; durationMs: number; error?: string; approvalId?: string; detail?: string }
  | { type: 'phase'; sessionId: string; messageId: string; step: ActivityStep }
  | { type: 'approval.updated'; approval: Approval }
  | { type: 'session.deleted'; sessionId: string }
  | { type: 'otp.updated'; otp: OtpStatus };

/** Client-side only events. */
export type ChatEvent = ServerEvent
  | { type: 'connection'; state: ConnState }
  | { type: 'auth.required' }
  | { type: 'resync' } // server replay buffer gap: reload lists
  | { type: 'message.failed'; sessionId: string; clientId: string; error: string };

/** interruptActive = "עצור ושלח": stop the running turn and send this message right after it ends (one per turn). */
export interface SendOpts { interruptActive?: boolean }

export interface ChatSource {
  readonly kind: 'mock' | 'http';
  listSessions(): Promise<Conversation[]>;
  createSession(): Promise<Conversation>;
  /** Rename a writable (web) conversation. Optional: sources without it hide the rename action. */
  renameSession?(sessionId: string, title: string): Promise<Conversation>;
  /** Delete a writable (web) conversation for good. Optional: sources without it hide the delete actions. */
  deleteSession?(sessionId: string): Promise<void>;
  getMessages(sessionId: string, before?: string): Promise<Page<Message>>;
  /** Returns once the proxy accepted the message (202). Output arrives as events. Safe to retry with the same clientId. */
  send(sessionId: string, text: string, clientId: string, attachments?: Attachment[], opts?: SendOpts): Promise<{ runId: string | null; message: Message; queued?: boolean }>;
  /** v1.2: upload one file (multipart via the proxy). Reports 0..1 progress; abort with the signal. Rejects with an ApiError-like {status, code, message}. */
  upload(file: File, onProgress: (fraction: number) => void, signal?: AbortSignal): Promise<Attachment>;
  /** Remove an unsent upload. */
  removeUpload(id: string): Promise<void>;
  cancel(runId: string): Promise<void>;
  decide(approvalId: string, decision: 'approve' | 'deny', nonce?: string): Promise<{ approval: Approval; alreadyDecided: boolean }>;
  /** Live kit 3b: read-only Command Center season screens for a season card. */
  seasonScreen?(approvalId: string, what: 'files' | 'status'): Promise<SeasonScreen>;
  subscribe(onEvent: (e: ChatEvent) => void): () => void;
}
