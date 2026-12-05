# Hermes web chat: how it connects

Status: **proposal + box-only prototype.** Nothing here has been deployed or changed on the NUC. Facts come from a read-only look at the NUC (`/workspace/home-app-briefs/HERMES-WEB-FACTS.md`, 2026-10-24 22:47 IL) and the box copy of `~/smarthome` (`/workspace/hapoalim-dev`). No secrets are recorded here.

## 1. What exists today
- **Hermes** = `nousresearch/hermes-agent` v0.21.5 (image `smarthome-hermes-agent:2026-10-07`), running `gateway run` on `home-agent_default`. The stock Telegram adapter is replaced by our `telegram-adapter.py` (~7.5k lines) + `cc_approvals.py` + the `otp-relay` plugin. One MCP server: `command_center` (`http://command-center-mcp:8000/mcp`, 57-tool allowlist).
- **A built-in OpenAI-compatible API server is already on**, but only on `127.0.0.1:8642` inside the Hermes container:
  - `/v1/chat/completions`, `/v1/responses`, `/v1/runs` (+ `POST /v1/runs/{id}/approval`), `/api/jobs`, `/v1/skills`, `/v1/toolsets`, `/health`
  - `/api/sessions` (CRUD), `/api/sessions/{id}/messages`, `/api/sessions/{id}/chat`, `/api/sessions/{id}/chat/stream` (SSE)
  - Bearer key `API_SERVER_KEY` (in `hermes/.env`), `API_SERVER_CORS_ORIGINS` empty.
- **Blocker:** `entrypoint-network-guard.sh` only lets Hermes reach searxng, command-center, command-center-mcp and loopback, and has no rule for inbound replies. Reaching `:8642` from another container is a NUC change → needs Ben's explicit approval.
- **Approvals** are already central in command-center (`approvals` + `approval_decisions` in its SQLite): atomic `decide()`, 900 s TTL, first decision wins, a second gets "already decided". `GET /v1/approvals/<id>`, `POST /v1/approvals/<id>/approve|deny {via, actor}`. Telegram renders `[[CC_APPROVAL:<id>]]` markers from tool output as buttons and also accepts text replies ("מאשר", "#2", "הכל").
- Hermes' own api_server run approvals (`/v1/runs/{id}/approval`) are a **separate** system from command-center approvals.
- **OTP** is Telegram-only and automatic: phone → relay bot → adapter intercept → otp-relay plugin → `hermes/otp/codes.sqlite` (TTL 600 s, 180 s for hapoalim/cal, max 5; reading deletes all codes for that site) → read by command-center `/otp-inbox` and the host `otp_take.py`. There is no Ben step, so the web only needs a **status** view.
- **History**: `hermes/state.db` (SQLite WAL, 0600), `sessions` (source, chat_id, session_key, display_name) + `messages`. Roughly 36 telegram, 39 cron, 70 oneshot sessions. Read it through `/api/sessions?source=` and `/api/sessions/{id}/messages`, never the DB file.

## 2. Proposed architecture
**The contract is in [`api-contract.md`](api-contract.md) and [`openapi.yaml`](openapi.yaml).** This section is the short version.
```
Browser (PWA, no tokens) ──HTTPS same-origin, HttpOnly cookie──▶ home-app proxy /api/v1 (built by עילוי של הבית, deployed by גבאי)
   ├─ /chat/sessions[/:id/messages]   → Hermes api_server /api/sessions?source=…, /api/sessions/:id/messages
   ├─ POST /chat/sessions/:id/messages → /api/sessions/:id/chat/stream (re-emitted as our events)
   ├─ /chat/runs/:id/cancel
   ├─ /approvals[/:id[/decision]]     → command-center /v1/approvals/:id/(approve|deny) {via:"web", actor:"ben"}
   ├─ /otp                            → command-center otp-inbox metadata (never the code)
   ├─ /status                         → Kuma + Beszel + doctor + docker
   └─ /events                         → ONE multiplexed SSE stream per tab (resumable with Last-Event-ID)
```
- **Transport:** one SSE stream per tab carries tokens, tool progress, approval and OTP changes, and status. Sending is `POST … 202` with `Idempotency-Key`, so retries are safe. SSE survives Tailscale Funnel (⚠ verify there's no buffering); WebSocket is not needed.
- **Auth:** the browser holds only an HttpOnly session cookie from the app login (passkey first, password+TOTP fallback). The proxy holds `API_SERVER_KEY` and `COMMAND_CENTER_TOKEN` server-side. Hermes and command-center are never exposed to the browser.
- **Separate chat:** web sessions use `source=web` and their own session keys. Telegram and cron sessions can be listed **read-only** (source chip in the conversation list) if api_server can read them (open gap 1). Ben asked for web to be a separate chat anyway.

## 3. Approvals: close once, everywhere
1. Hermes calls a command-center tool that needs approval → tool output contains `[[CC_APPROVAL:<id>]]`.
2. The proxy sees the marker in the stream (open gap 3), fetches `GET /v1/approvals/<id>` (what/why/command/impact/expiry) and emits a `message.part` event with an `approval` part → the web shows the inline **ApprovalCard**.
3. Ben taps אשר/דחה → proxy `POST /v1/approvals/<id>/approve {via:"web"}`. If Telegram already decided, command-center returns "already decided" and the card switches to **"הוחלט בטלגרם"** (resolved elsewhere) with who/when/via.
4. While a card is pending the proxy polls `GET /v1/approvals/<id>` (or receives a push, if command-center adds one) so a Telegram decision closes the web card too.
5. Known gap: a web decision does **not** update the Telegram buttons until someone taps them (they then show "already decided"). Fix = adapter change (poll, or a push from command-center).

## 4. OTP: status only
The web chat never asks for, shows or stores a code. The **OtpCard** shows: site, request time, countdown to inbox TTL, and state `pending` ("ממתין לקוד SMS · מטופל אוטומטית בטלגרם") → `received` → `used`, or `expired`. Data comes from command-center otp-inbox metadata through the proxy.

## 5. Front end on the box
- `src/chat/types.ts`: the `ChatSource` interface plus contract v1 types and the `ServerEvent` union (`session.updated`, `message.created|delta|part|completed`, `approval.updated`, `otp.updated`, `resync`).
- `src/chat/http.ts` (`?source=http`): the real implementation against `/api/v1` and `/events` (`src/api/client.ts`, `src/api/events.ts`: CSRF header, problem+json errors, backoff, Last-Event-ID resume, 401 → login).
- `src/chat/mock.ts`: the in-browser mock, emitting the same events. Scenarios `?chat=default|empty|approval|otp|offline|reconnecting|error|telegram`.
- `src/chat/reducer.ts`: one event reducer used by both sources.
- `server/mock-api.ts`: a dev mock of the proxy, run as Vite middleware. `npm run dev` or `npm run preview`, then open `/?source=http`. Login `ben` / `demo-only` / TOTP `123456` (mock only); any passkey works.
- Behaviour:
  - Optimistic send.
  - Offline queue that flushes on reconnect.
  - "שלח שוב" on failure.
  - Stop and Esc cancel.
  - "decided in Telegram" via SSE.
  - Reconnect banner.
  - Load older (local window of 80, then server paging).
  - Screen-reader announcements (thinking, reply, approval requested or decided elsewhere).
  - `/` focuses the composer.
  - Skip link.
- PWA: install prompt and a notification pre-permission dialog for approvals (`src/chat/Hints.tsx`, `src/pwa.ts`). The push subscription isn't wired yet (needs VAPID, `POST /push/subscriptions` returns 501). `?hints=1` forces both prompts for screenshots.
- E2E: `node scripts/chat-e2e.mjs` (needs a fresh `vite preview` on :4173). 44 checks (20 original + 24 for activity/streaming).
- Live activity + token streaming: §7. Standalone demo (one HTML, no server): `npm run demo` → `dist-demo/hermes-chat-demo.html`, verified by `node scripts/demo-check.mjs`.

## 6. Open gaps (from the NUC facts)
1. Can api_server list/read **Telegram** sessions, or only its own? Untested. (Web is a separate chat anyway.)
2. Exposing `:8642` needs a NUC change: guard rule, `API_SERVER_HOST`, compose network, CORS. **Needs Ben's approval.**
3. Do `[[CC_APPROVAL]]` markers survive the api_server reply path? If yes, the proxy renders cards and calls command-center; the browser never holds a token.
4. Telegram does not refresh when an approval is decided elsewhere (adapter change).
5. Toolsets / MCP allowlist for the api_server platform are not configured (no `platform_toolsets` entry).
6. Web app auth and exposure are undesigned on the server side (private network + Funnel per Ben). Server: עילוי של הבית builds, גבאי deploys.
7. The `oneshot` session source wasn't checked.

Standing rules: no NUC change, restart or deploy without Ben's explicit approval in his own words; no push without his review; no secrets anywhere.

## 7. Live activity and token streaming (phase 1, 2026-10-25)
**Why:** in Telegram today Ben sees only "typing…" and then the whole answer at once.

### 7.1 What the web shows
- **While running:** one line above the forming answer with the current step (spinner + "קורא את מצב המזגן · `ha.get_state`…" + elapsed seconds). Tap → a timeline of every step: reasoning summaries, tools with an LTR-isolated signature `tool(args)` (secrets already redacted), state glyph **and** word (רץ / הצליח / נכשל), duration.
- **After the answer:** folds to one line "חשב 9.8 שנ׳ · 3 כלים · בקשת אישור" (or "נכשל אחרי …", "נעצר אחרי …"); expandable; stored on the message so history shows it too.
- **Tool → approval:** the step that created a command-center approval carries a chip "בקשת אישור #8dc6 · ממתין לאישור" that scrolls to and focuses the card; the card's eyebrow says "מהכלי `cc.ac_ir_reset`". The chip follows the approval state (approved / denied / expired, including decided in Telegram).
- **Answer:** token-by-token. Upstream deltas come in bursts; `StreamingMarkdown` reveals them word-by-word and always catches up within ~6 frames. A thin inline caret at the end of the last line, soft pulse. `prefers-reduced-motion`: no smoothing (text exactly as received), static caret, no step animations, no smooth scroll.
- **Screen readers:** the thread is `aria-live=off`; one polite atomic region announces step changes (coalesced, ≤1 per 1.2 s: "מפעיל כלי: מחפש ברשת"), a failed tool, an approval request, and the final answer once with its summary. Never individual tokens.
- Code: `src/chat/Activity.tsx` (UI), `src/chat/runActivity.ts` (pure apply/settle, shared by browser reducer and mock proxy), `src/chat/scripts.ts` (mock scenarios), `StreamingMarkdown` in `src/chat/Markdown.tsx`.

### 7.2 Event model (contract v1.1, see api-contract.md §7 and openapi `ActivityStep`)
`reasoning.step`, `reasoning.delta`, `tool.start`, `tool.end`, `phase`, plus the existing `message.delta` / `message.part` / `message.completed`.

### 7.3 What Hermes api_server actually emits (research, read-only)
Source: the box copy of the gateway code at `/workspace/otp-relay/image/gateway/platforms/api_server*.py` (+ `run_turn_runner.py`, `display_config.py`, `config.py`) and the box copy of our `home-agent/hermes/config.yaml`. **⚠ VERIFY-NUC that this copy matches the running image `smarthome-hermes-agent:2026-10-07` (v0.21.5)**: `hermes_cli/__init__.py` with `__version__` is not in the copy, so the version is not confirmed from source.

| Endpoint | Answer tokens | Reasoning | Tool progress | Approvals |
|---|---|---|---|---|
| `POST /api/sessions/{id}/chat/stream` (what the proxy plans to use) | `assistant.delta {message_id, delta}` | `tool.progress {tool_name:"_thinking", delta}` = the lossy ≤500-char `reasoning.available` preview; `assistant.commentary {text}` = mid-turn text next to tool calls | `tool.started` / `tool.completed` / `tool.failed {tool_name, preview, args}`. **No tool_call_id, no duration, args RAW (not redacted)** | `approval.request` (Hermes' own dangerous-command approvals, command redacted, `choices`) |
| `GET /v1/runs/{id}/events` | — (run events) | `reasoning.available {text}` | `tool.started {tool, preview}`, `tool.completed {tool, duration, error, preview}` — preview **redacted** and ≤500 chars | `approval.request` |
| `POST /v1/chat/completions` stream | `delta.content` | `delta.reasoning_content` (structured reasoning callback, DeepSeek-style) | custom SSE `event: hermes.tool.progress {tool, emoji, label, toolCallId, status: running|completed}` | `event: approval.request`; `event: hermes.status` for provider waits |
| `POST /v1/responses` stream | `response.output_text.delta` | `response.reasoning_summary_text.delta` | function_call output items | — |

Every session-stream payload carries `session_id, run_id, seq, ts`, so the proxy can compute durations from `ts` even where Hermes sends none. Capabilities advertise `tool_progress_events`, `reasoning_streaming`, `approval_events`, `run_stop`.

**Confirmed from the box source:** token deltas, tool start/complete/failed, a reasoning preview channel and structured reasoning deltas exist in the code; `[[CC_APPROVAL]]`-style command-center approvals are separate from Hermes' own `approval.request`.

**Unverified (⚠ VERIFY-NUC):**
1. That the running image has these event names (copy vs image).
2. **Whether any reasoning text is produced for our model.** `config.yaml`: `provider: custom`, `base_url: https://api.openai.com/v1`, `default: gpt-5.5`. OpenAI's Chat Completions API does not return reasoning text (only token counts); summaries come only from the Responses API when requested. Whether Hermes' `custom` provider talks Responses or Chat Completions to OpenAI is decided in `agent/` code that isn't in the box copy. Expect **no reasoning text** until verified; `_thinking`/`assistant.commentary` (text the model writes between tool calls) may still appear.
3. Whether `tool.completed.preview` contains the `[[CC_APPROVAL:<id>]]` marker within its 500 chars (that is how the proxy would set `approvalId`).
4. Whether `api_server` has a toolset at all (no `platform_toolsets.api_server` entry; gap 5). Without tools there are no tool events.

### 7.4 Proxy mapping (for עילוי של הבית)
- `assistant.delta` → `message.delta` (pass through; do not buffer; Caddy `flush_interval -1`).
- `tool.started` → `tool.start` (title from a small Hebrew label table per tool name, fallback = the name; `args` = redact → shorten to 120; step id = `run_id:seq`). Pair `tool.completed|failed` with the oldest open step of the same `tool_name` (no call id on this stream) → `tool.end` with `durationMs = (ts_end − ts_start)·1000`. If `/v1/runs/{id}/events` is reachable, prefer its `duration`/`error`/redacted `preview`.
- `tool.progress(_thinking)` / `assistant.commentary` → `reasoning.step` (title = first sentence ≤80 chars) + `reasoning.delta`.
- Tool result preview containing `[[CC_APPROVAL:<id>]]` → `approvalId` on that `tool.end`, and the approval card as today.
- `run.completed|failed|cancelled` → `message.completed`.

### 7.5 Fallback if upstream emits only final text
The UI never depends on reasoning being present:
1. **Generic phases** from the proxy's own clock: `phase` "נשלח ל-Hermes" → "Hermes עובד על זה" (elapsed timer) → the answer. Already better than "typing…".
2. **Synthesized tool steps** (`origin: "synthesized"`, labelled "לפי לוג Command Center"): the proxy tails command-center's MCP/audit log for calls with this run's session key (or time window) and emits `tool.start/end`. Approvals are already known from command-center.
3. If the answer arrives in one chunk, it is shown at once (no fake typing). Mock: send a message with "פשוט".

## 8. Telegram side (separate NUC item, for Ben's approval only, not done)
From `gateway/display_config.py` and `gateway/config.py` in the box copy: Telegram defaults are `tool_progress: off`, `show_reasoning: false`, and global `streaming.enabled: false`. Our `config.yaml` has no `streaming` or `display` section, so Telegram gets typing… + the final message. Stock Hermes can do better with config only:
- `streaming: { enabled: true, transport: auto }`: progressive answer via Telegram `sendMessageDraft`, falling back to edit-in-place, with cursor ` ▉` (`edit_interval`/`buffer_threshold` tunable).
- `display.platforms.telegram.tool_progress: new` (or `all`) with `tool_progress_grouping: accumulate`: one progress bubble edited per tool ("🔍 web_search …").
- `display.platforms.telegram.cleanup_progress: true`: delete that bubble after a successful answer (kept on failure).
- Optional `show_reasoning: true` (prepends the last reasoning block; useful only if the model returns reasoning, §7.3-2).
⚠ Our `telegram-adapter.py` replaces the stock adapter. It does implement `edit_message`, `sendMessageDraft` and the stream-consumer contract, but must be tested together with `[[CC_APPROVAL]]` buttons (markers are hidden in streamed edits and buttons render on the final edit). Config change + hermes restart = needs Ben's explicit approval; route through גבאי.

## 9. NUC-side items added by phase 1 (none done)
1. (= api-contract §11.1–3) reach api_server, give it a toolset, deploy the proxy: the activity stream needs nothing more from Hermes.
2. Verify the four ⚠ items in §7.3 on the running container (read-only: `/v1/capabilities`, one test run against `chat/stream`).
3. Optional: enable reasoning summaries for the model if the provider supports them (config + restart).
4. Optional fallback: read access for the proxy to command-center's MCP call log (new endpoint or log mount).
5. Telegram progress/streaming config (§8), separate approval.


## 10. Image + PDF attachments (phase 2, 2026-10-25) — PARKED
> **Parked by Ben on 2026-10-25.** The web code and tests stay, behind `features.attachments` (`src/features.ts`, off by default; `?attach=1` turns it on). With the flag off there's no attach menu and no paste/drop handling, and the composer is the phase-1 one. New direction: a server-side command-center media tool shared by Telegram and the web (§10.5).

Contract v1.2: api-contract.md §4.1, openapi `Attachment` + `/chat/uploads`. All of this runs on the box against the mocks. Nothing on the NUC changed.

### 10.1 What the web does
- **Composer:** the "+" button opens a menu with מצלמה (only on touch devices; `accept=image/*`, `capture=environment`), תמונה (multiple) and קובץ PDF. You can also paste an image into the text field or drag files onto the chat on desktop ("שחרר כאן כדי לצרף").
- **Tray:** image thumbnails and a PDF chip (name in `<bdi dir=auto>`, size, and page count read cheaply from `/Type /Pages /Count`, with no pdf.js). Each item shows a progress ring with a percentage (XHR upload progress) and has a remove ✕, which also aborts an upload in flight. A failed item shows its error and has retry and remove.
- **Errors:** errors are in Hebrew and name the file: unsupported type, HEIC → "export as JPG", too large (size and limit), more than 6 files, total over 40 MB, empty file, and server errors (type mismatch, encrypted PDF). They are announced through a persistent polite live region.
- **Sending:** Send is enabled with attachments and no text. It's blocked while an upload is still running (the label changes to "ממתין לסיום ההעלאה").
- **Sent bubble:** an image grid (1 to 4 layouts) plus PDF rows. An image opens a lightbox: a modal dialog with a focus trap, Escape to close, previous/next in RTL, the filename, size and dimensions, and "open in new tab". A PDF opens in a new tab (`target=_blank rel=noopener noreferrer`).
- **Activity:** the reply's activity shows `vision.describe` / `pdf.read` steps, labelled as synthesized by the home server where that applies.

### 10.2 What the gateway accepts (box copy `otp-relay/image/gateway`, read-only)
| | Finding | Status |
|---|---|---|
| Session `chat/stream` `message` | string **or** content array → `_normalize_multimodal_content` (api_server.py:528) | CONFIRMED (copy) |
| Image parts | `image_url` / `input_image`, URL `http(s)` or `data:image/*`, optional `detail`; an image-only message is valid | CONFIRMED (copy) |
| File / document parts | `file`, `input_file` → `400 unsupported_content_type` "uploaded files and document inputs are not supported on this endpoint" (api_server.py:560); non-image data URLs are rejected | CONFIRMED (copy) |
| Same normalization on `/v1/chat/completions` and `/v1/responses` | yes | CONFIRMED (copy) |
| Request cap | `MAX_REQUEST_BYTES = 10_000_000` (api_server.py:237), ≤ 1000 content items | CONFIRMED (copy) |
| `/v1/artifacts/upload` | browser-control artifact transport (raw body, `X-Artifact-Filename`, type allowlist incl. pdf/png/jpeg/webp/gif, 30/min, receipt). **Not** a chat attachment input | CONFIRMED (copy) |
| Running image = this copy | not checked | ⚠ VERIFY-NUC |
| Does `custom` / `gpt-5.5` get pixels (`native`) or a `vision_analyze` description (`text`)? | `agent.image_routing.decide_image_input_mode`, falls back to `text` on error | ⚠ VERIFY-NUC |
| Is `vision_analyze`'s auxiliary model configured? | not checked | ⚠ VERIFY-NUC |

**Proxy plan:**
- Images: downsize to ≤ 2048 px, JPEG, and send as a `data:` `image_url` part, keeping the total under ~9 MB.
- PDFs: extract the text with `pdftotext` and send it as a text part with a `[The user sent a PDF …]` header. A scanned PDF becomes up to 4 page images.
- Option B (NUC): a shared media-cache mount, so Hermes gets a file path the way Telegram does.

### 10.3 How Telegram handles them today (box copies of `telegram-adapter.py`, `gateway/run_inbound.py`, `gateway/run.py`)
- **Photos:** cached to the media cache. Then `_decide_image_input_mode` picks either `native` (the image is attached to the model turn if the model supports vision) or `text` (`_enrich_message_with_vision`: `vision_analyze` describes it and the description plus the cache path are prepended).
- **Documents:** any type, up to 20 MB (Bot API download cap; 2 GB with a local Bot API server). Text files up to 100 KB are inlined as `[Content of <name>]:`. PDF/DOCX are cached to disk, and the agent gets `_build_document_context_note`: "saved at <path> … extract the text yourself, e.g. terminal tool or the ocr-and-documents skill".
- **⚠ VERIFY-NUC:** our Telegram toolsets in `config.yaml` are `[search, browser, todo, cronjob]` (no `terminal`), and the only skill dir is `skills/media`. So it's unclear whether Hermes can actually read a PDF sent in Telegram today. One look at a past Telegram PDF turn in the logs would tell. The web design avoids the problem, because the proxy extracts the text before Hermes sees the turn.

### 10.4 NUC items added by phase 2 (approval only, none done)
1. Proxy upload storage volume + TTL cleanup; `poppler-utils` and an image library in the proxy image (api-contract §11.10). Part of the proxy deploy.
2. Read-only checks: the multimodal normalization and the 10 MB cap in the running image; image routing for `gpt-5.5`; whether `vision_analyze` works; how Telegram PDFs are read today (§10.2–10.3, api-contract §12.7–9).
3. Optional: option B shared media-cache mount (api-contract §11.11).
4. Separate: the Telegram progress/streaming bonus (§8) is live on the NUC since 07:11 on 2026-10-25 (via גבאי/בלבוסטע; Ben: works well).

### 10.5 Proposal: a command-center media tool (for עילוי של הבית, pending Ben's go)
**Why:** today each channel handles files on its own. Telegram caches them and tells the agent to "extract the text yourself", but the agent may have no tool to do that with. The phase-2 web design moved extraction into the web proxy. Ben's direction is one server-side tool in command-center that does the processing for both channels, so Hermes always gets text, pages and metadata the same way.

**⚠ VERIFY first (read-only):** whether Telegram PDFs are read at all today. The context note points at `terminal` / `ocr-and-documents`, but the Telegram toolsets are `[search, browser, todo, cronjob]` and the only skill dir is `skills/media` (§10.3). One past Telegram PDF turn in the logs would answer it.

**Shape:** an MCP tool family on command-center (names are suggestions):
- `cc.media_extract` is the main entry point and dispatches by type.
- `cc.pdf_read` and `cc.image_describe` are thin aliases, so Hermes' tool choice reads naturally.

They're read-only, so **no approval is needed**. They are rate-limited and audited like other read tools.

**Staging (shared location):**
- A command-center volume, `/data/media/<yyyy-mm-dd>/<sha256>.<ext>`.
- Writers: the Telegram adapter, mounted at the path its media cache already uses, and the web proxy (upload endpoint → staging). Hermes and the tool read from it.
- Files are referenced by an opaque `file_ref`, never by a raw host path from the model.
- TTL 30 d, plus delete on request.
- The tool only opens refs inside the staging root (no path traversal) and checks magic bytes.

**Input:**
```json
{ "file_ref": "media:2026-10-25/9f2c…e1.pdf",        // or "upload:<id>" from the web proxy
  "mode": "auto",                                     // auto | text | ocr | describe | pages
  "pages": "1-10",                                    // optional range (PDF)
  "max_chars": 100000,                                // output cap (default 100 KB, like Telegram's inline cap)
  "lang": "heb+eng",                                  // OCR languages
  "question": "מה הסכום לתשלום?" }                    // optional focus for describe/OCR summaries
```
**Output:**
```json
{ "file_ref": "…", "kind": "pdf", "mime": "application/pdf", "bytes": 214332, "sha256": "…",
  "pages_total": 3, "pages": [ { "n": 1, "text": "…", "ocr": false, "chars": 1820 } ],
  "text": "…(joined, truncated to max_chars)…", "truncated": false,
  "meta": { "title": "…", "author": "…", "created": "…", "encrypted": false },
  "image": { "width": 4032, "height": 3024, "exif_stripped": true, "description": "…" },   // images only
  "warnings": ["page 2 had no text layer, OCR used"], "elapsed_ms": 840 }
```
**Processing:**
- PDF: `pdftotext -layout` per page. A page with no text layer goes to OCR (`pdftoppm` → `tesseract heb+eng`).
- Images: EXIF is stripped. `describe` uses the vision model already configured for Hermes' `vision_analyze`, or returns only metadata plus OCR text if none is configured.
- DOCX/TXT: plain text (optional later).

**Limits:**
- Input: 20 MB per file (= Telegram Bot API cap), 50 pages for text, 10 pages for OCR per call (more via `pages`), 2 calls in parallel.
- Output: ≤ 100 KB of text.
- Timeouts: 30 s per call, 120 s for OCR.
- Errors: `too_large`, `unsupported_type`, `encrypted`, `not_found` (bad or expired ref), `timeout`.

**How each side uses it:**
- Telegram: the adapter (or the gateway's `_build_document_context_note`) puts `file_ref` in the note: "call `cc.pdf_read`".
- Web: the proxy stores the upload in staging and sends Hermes the text plus `file_ref`; images can still go inline as `image_url` where the model supports vision.
- Hermes needs the tool in the Telegram and api_server toolsets / MCP allowlist.

**NUC changes this implies (each needs Ben's explicit approval, none done):**
- command-center: the tool, plus `poppler-utils` + `tesseract-ocr-heb`.
- The staging volume, mounted into command-center, hermes and later the proxy.
- An MCP allowlist entry for Hermes.
- A one-line change in the Telegram document note.
- Restarts of command-center and hermes.

The web side then turns `features.attachments` on.
