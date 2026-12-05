# home-app backend proxy: API contract v1

> v1.1 (2026-10-25): live activity events (§7). **v1.2 (2026-10-25): image + PDF attachments (§4, §4.1, §9, §11.10–11, §12.7–9). PARKED: the client hides it behind `features.attachments` (off; `?attach=1`); processing will move to a command-center media tool (hermes-chat.md §10.5).**

**For:** עילוי של הבית (builds the proxy) · גבאי (deploys) · Ben (approves anything on the NUC).
**Status:** draft, 2026-10-24. Implemented by the dev mock in `server/mock-api.ts` (Vite middleware), and consumed by the front end with `?source=http`. Machine-readable version: [`docs/openapi.yaml`](openapi.yaml) (OpenAPI 3.1).
**Sources:** `/workspace/home-app-briefs/HERMES-WEB-FACTS.md` (read-only NUC facts, 2026-10-24 22:47 IL), the box copy of `~/smarthome`, and the existing front-end mocks.

> Markers: **⚠ VERIFY-NUC** = an assumption that must be checked on the NUC before building on it. **🔒 NEEDS-APPROVAL** = a change on the NUC that needs Ben's explicit approval in his own words.

## 1. Shape
```
Browser (PWA) ──HTTPS same-origin, cookie──▶ home-app proxy ──▶ Hermes api_server  127.0.0.1:8642 (inside hermes container)
                                                      ├──▶ command-center      :8080  /v1/approvals, /otp-inbox (Bearer COMMAND_CENTER_TOKEN)
                                                      ├──▶ Uptime Kuma / Beszel / doctor JSON (status)
                                                      └──▶ own SQLite: users, passkeys, sessions, audit
```
- One origin. The PWA and the proxy are served from the same host (Funnel + tailnet), so there's no CORS. `API_SERVER_CORS_ORIGINS` stays empty.
- **No upstream credential ever reaches the browser.** `API_SERVER_KEY` and `COMMAND_CENTER_TOKEN` live only in the proxy's environment. The browser gets an opaque HttpOnly session cookie.
- Base path `/api/v1`. JSON UTF-8. Times are ISO-8601 with `Z`; the UI renders them in Asia/Jerusalem.
- IDs are opaque strings. Approval IDs are command-center's 18-hex ids. Chat session IDs are whatever Hermes `/api/sessions` returns (⚠ VERIFY-NUC format).

## 2. Conventions
| Topic | Rule |
|---|---|
| Auth | Cookie `hs_session` (HttpOnly, Secure, SameSite=Strict, Path=/, 30 d sliding). Every route except `/health` and `/auth/*` login steps requires it, otherwise `401 unauthenticated`. |
| CSRF | Double submit: cookie `hs_csrf` (readable, SameSite=Strict) must equal header `X-CSRF-Token` on every non-GET request, otherwise `403 csrf_failed`. The proxy also rejects a cross-site `Origin`/`Sec-Fetch-Site`, and accepts only `application/json` bodies (forces a preflight for cross-site attempts). |
| Idempotency | `POST …/messages` takes `Idempotency-Key` (= `clientMessageId`, a UUID). A repeat within 24 h returns the original response; that's what makes the client's retry safe. |
| Errors | RFC 9457 `application/problem+json`: `{ type, title, status, code, detail?, requestId, retryAfter?, …extra }`. `title` is user-facing Hebrew; `code` is stable (table §9). |
| Rate limits | `429 rate_limited` with `Retry-After`. Defaults: login 10/min/IP; password failures lock after 5 per user+IP for 15 min (`423 locked`); messages 20/min/session; decisions 30/min/session. |
| Paging | `?limit=` (≤100) plus a `before=` cursor; the response has `nextBefore` when older items exist. |
| Push | One SSE stream per tab, `GET /events` (§7). Everything that changes outside the request/response cycle arrives there. |

## 3. Auth & session
Login is required for Funnel access. On the tailnet it's still required (decision: one code path, ⚠ open question for Ben).
| Method | Path | Body → Response |
|---|---|---|
| GET | `/auth/me` | → `200 Me` \| `401` |
| POST | `/auth/passkey/options` | `{}` → `{ challengeId, publicKey: { challenge(b64url), rpId, timeout, userVerification:"required", allowCredentials[] } }` |
| POST | `/auth/passkey/verify` | `{ challengeId, credential:{ id, rawId, type, response:{ clientDataJSON, authenticatorData, signature, userHandle } } }` → `200 Me` + cookies |
| POST | `/auth/password` | `{ username, password }` → `200 { next:"totp" }` + `hs_pre` cookie (HttpOnly, 5 min, Path=/api/v1/auth) \| `401 invalid_credentials {attemptsLeft}` \| `423 locked {retryAfter}` |
| POST | `/auth/totp` | `{ code:"123456" }` → `200 Me` + cookies \| `401 totp_invalid` |
| POST | `/auth/step-up` | passkey assertion → `200 Me` with `session.stepUpUntil` (5 min). Required by sensitive modules (expenses); **planned**, not in the mock. |
| POST | `/auth/logout` | → `204`; clears cookies, deletes the server session |

`Me = { user:{ id, username, displayName }, session:{ id, createdAt, expiresAt, method:"passkey"|"password+totp", stepUpUntil? }, csrfToken }`

Notes:
- WebAuthn: RP ID = the Funnel hostname (⚠ VERIFY-NUC: a `*.ts.net` name; passkeys are bound to it, so changing the hostname invalidates them). `userVerification: required`. Store credential id, public key and signCount; reject a counter regression.
- Passkeys are enrolled from an already-authenticated session (planned `POST /auth/passkey/register/*`). The first enrollment happens on the tailnet after a password+TOTP login.
- Password hash: argon2id. TOTP: RFC 6238, ±1 step, a code can't be reused.
- Each failed login and each lockout sends a Telegram notice to Ben (via command-center; ⚠ VERIFY-NUC that an endpoint exists for that).
- Mock-only credentials (documented, not secrets): `ben` / `demo-only` / TOTP `123456`.

## 4. Chat (→ Hermes api_server)
| Method | Path | Notes |
|---|---|---|
| GET | `/chat/sessions?source=web,telegram,cron` | `{ items: Conversation[] }`. Proxies `GET /api/sessions?source=`. Non-web sessions have `readOnly:true`. ⚠ VERIFY-NUC: whether api_server can list Telegram/cron sessions at all (gap 1); if not, return only `web`. |
| POST | `/chat/sessions` | `{ title? }` → `201 Conversation` (source `web`). Proxies `POST /api/sessions`. |
| GET | `/chat/sessions/{id}/messages?limit&before` | `{ items: Message[], nextBefore? }`. Proxies `/api/sessions/{id}/messages`, mapping roles/tool_calls into `parts`. |
| POST | `/chat/uploads` | **v1.2.** `multipart/form-data`, one field `file` → `201 Attachment`. See §4.1. |
| GET | `/chat/uploads/{id}/content` | **v1.2.** The bytes, owner only, `Content-Disposition: inline`, `nosniff`, `Cache-Control: private, no-store`. |
| DELETE | `/chat/uploads/{id}` | **v1.2.** Remove an unsent upload → `204`; `409 already_sent`. |
| POST | `/chat/sessions/{id}/messages` | `{ text, clientMessageId, attachmentIds? }` (v1.2: `text` may be empty when `attachmentIds` is non-empty) + `Idempotency-Key` → `202 { runId, message, assistantMessageId }`. Output arrives on `/events`. With `Accept: text/event-stream` the same events for this run stream back directly on the response (optional mode). `409 read_only_session`, `409 run_active`, `429`. |
| POST | `/chat/runs/{runId}/cancel` | → `202 { runId, status:"cancelling" }` \| `409 run_not_active`. ⚠ VERIFY-NUC: whether api_server can cancel a run (`/v1/runs/{id}` cancel or by closing the upstream stream). |
| GET | `/chat/runs/{runId}/events?after={seq}` | SSE replay and continuation of one run (used with the direct-stream mode). |

`Message = { id, sessionId, role:"user"|"assistant", createdAt, status, parts: Part[], runId?, clientId?, error? }`
`Part = text{md} | tools{tools[{id,name,label,state:running|done|failed,detail?}]} | approval{Approval} | otp{OtpStatus} | attachments{items: Attachment[]}` (v1.2)

### 4.1 Attachments (v1.2, phase 2)
`Attachment = { id, kind:"image"|"pdf", name, mime, size, width?, height?, pages?, url, thumbUrl?, expiresAt? }`. `url`/`thumbUrl` are same-origin proxy URLs (`/api/v1/chat/uploads/{id}/content`), never upstream URLs.

**Flow.** The client uploads each file as soon as it's picked (`POST /chat/uploads`, XHR for progress, abortable), shows progress, lets the user remove it (`DELETE`), then sends the message with `attachmentIds` (max 6, owned by the session user, not yet sent). On send the proxy marks them `sent`, adds an `attachments` part to the user message, and forwards them to Hermes (below). Unsent uploads expire after 24 h (TTL, ⚠ NUC storage item §11.10).

**Limits (client-side and enforced by the proxy):** types `image/jpeg`, `image/png`, `image/webp`, `image/gif`, `application/pdf` (sniffed by magic bytes, the declared type must match); image ≤ 20 MB, PDF ≤ 20 MB (same as Telegram's bot download cap), ≤ 6 files and ≤ 40 MB per message. HEIC gets a specific "export as JPG" error. Encrypted PDFs are rejected (`422 pdf_encrypted`). The proxy strips EXIF (location) when it re-encodes images.

**Forwarding to Hermes (proxy responsibility, what the gateway actually accepts):**
- The session endpoint `POST /api/sessions/{id}/chat/stream` takes `message` (or `input`) as a string **or an OpenAI-style content array**. `_normalize_multimodal_content` (gateway/platforms/api_server.py:528) accepts `text`/`input_text` parts and `image_url`/`input_image` parts with an `http(s)` or `data:image/...` URL and an optional `detail`. **CONFIRMED (box copy).**
- `file`/`input_file`/document parts are **rejected** with `400 unsupported_content_type` ("uploaded files and document inputs are not supported on this endpoint", api_server.py:560). Non-image `data:` URLs are rejected too. **CONFIRMED (box copy).**
- Whole request ≤ `MAX_REQUEST_BYTES = 10_000_000` (aiohttp `client_max_size`, api_server.py:237), ≤ 1000 content items. **CONFIRMED (box copy).**
- So: **images** → the proxy downsizes to ≤ 2048 px long edge, JPEG q≈85, and sends `{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,…","detail":"auto"}}`, keeping the whole body under ~9 MB (base64 is +33 %; it lowers quality/size until it fits). **PDFs** → the proxy extracts text (`pdftotext -layout`, first 40 pages / 100 KB, like Telegram's text-inline cap) and sends it as a text part: `[The user sent a PDF: '<name>' (<pages> pages). Extracted text follows]` + text. A PDF with no text layer (scan) → the proxy renders up to 4 pages to JPEG (`pdftoppm -r 110`) and sends them as image parts. ⚠ VERIFY-NUC that `poppler-utils` can be added to the proxy image.
- `POST /v1/artifacts/upload` (api_server.py:2711) is **not** a chat-attachment path: it's the browser-control artifact transport (raw body, `X-Artifact-Filename`, type allowlist, profile-scoped store, 30/min, returns a receipt for browser tools). Not used. **CONFIRMED (box copy).**
- Whether the model sees pixels depends on Hermes' image routing (`native` vs `text` via `agent.image_routing.decide_image_input_mode`) for `custom` / `gpt-5.5`. ⚠ VERIFY-NUC on the running container (one read-only test run with a small image).
- Activity: the proxy emits synthesized steps (`kind:"tool"`, `synthesized:true`) `pdf.read` ("חולץ בשרת הבית") before forwarding, and Hermes' own `vision_analyze` tool calls (if it uses text routing) come through as normal tool steps. The mocks show `vision.describe` / `pdf.read`.

Mapping the upstream stream to our events (proxy responsibility):
- Hermes `chat/stream` token chunks → `message.delta {part, text}`; tool start/progress/complete → `message.part` with the `tools` part; end → `message.completed`.
- **Approval markers:** when tool output contains `[[CC_APPROVAL:<id>]]`, the proxy strips the marker from the text, fetches `GET /v1/approvals/<id>`, and emits `message.part` with an `approval` part. ⚠ VERIFY-NUC: that the markers survive the api_server reply path at all (gap 3). If they don't, an alternative is polling command-center for approvals created by the web platform's runs.
- Hermes' own run approvals (`POST /v1/runs/{id}/approval`) are a separate system. v1 doesn't surface them. ⚠ VERIFY-NUC whether the web toolset can trigger them; if yes, they need the same card with `kind:"hermes-run"`.
- Text is sent as Markdown; the client renders it safely (no HTML).

## 5. Approvals (→ command-center)
| Method | Path | Notes |
|---|---|---|
| GET | `/approvals?state=pending` | `{ items: Approval[] }`. Proxies `GET /v1/approvals?…` (⚠ VERIFY-NUC that a list endpoint exists; otherwise the proxy tracks the ids it has seen). |
| GET | `/approvals/{id}` | → `Approval`. Proxies `GET /v1/approvals/<id>`. |
| POST | `/approvals/{id}/decision` | `{ decision:"approve"|"deny", via:"web" }` → `200 Approval` \| `409 already_decided {approval}` \| `410 expired {approval}`. Proxies `POST /v1/approvals/<id>/approve|deny {via:"web", actor:"ben"}`. |

`Approval = { id, shortId, sessionId?, title, command?, target?, why, impact?, createdAt?, expiresAt, state:"pending"|"approved"|"denied"|"expired", decidedVia?:"web"|"telegram-button"|"telegram-reply"|"other", decidedBy?, decidedAt? }`
- **Closes once:** command-center's `decide()` is atomic and first-wins (900 s TTL). The web never decides locally; it shows the server result. On `409` the card switches to "decided in Telegram".
- **Decided elsewhere → web:** while any approval is pending, the proxy polls `GET /v1/approvals/<id>` every ~2 s (or subscribes, if command-center adds a push) and emits `approval.updated`. ⚠ VERIFY-NUC the decision fields (`via`, `actor`, timestamps) in the response.
- **Web → Telegram:** the Telegram buttons do not refresh today (gap 4). That needs an adapter change: 🔒 NEEDS-APPROVAL.
- `command` is displayed as returned. The proxy must not add secrets, and command-center is expected to redact them (⚠ VERIFY-NUC).

## 6. OTP status (→ command-center otp inbox, metadata only)
| Method | Path | Notes |
|---|---|---|
| GET | `/otp?state=pending` | `{ items: OtpStatus[] }` |

`OtpStatus = { id, site, siteLabel, sessionId?, requestedAt, expiresAt, state:"pending"|"received"|"used"|"expired", at? }`
- OTP is Telegram-only and automatic. **The proxy never reads, returns or logs a code.** It must not call any otp-inbox read endpoint that consumes codes ("read deletes all of that site"). It only needs request and lifecycle metadata. ⚠ VERIFY-NUC that command-center exposes metadata without the code; if not, a small `GET /otp-inbox/status` is needed: 🔒 NEEDS-APPROVAL (command-center change).
- TTLs: 180 s for hapoalim/cal, 600 s otherwise (from the facts file).

## 7. Events: `GET /events` (SSE)
- `Content-Type: text/event-stream`, `retry: 3000`, a heartbeat comment every 15 s, `X-Accel-Buffering: no`.
- Each event has `id:` (monotonic per user), `event:` (type) and `data:` (JSON without `type`). Resume with the `Last-Event-ID` header (the browser does this on its own retries) or `?lastEventId=` on a fresh connection. The proxy keeps ≥1000 events or 10 min; if the gap is older it sends `event: resync` and the client reloads its lists.
- Types: `session.updated {session}`, `message.created {message}`, `message.delta {sessionId,messageId,part,text}`, `message.part {sessionId,messageId,part,value}`, `message.completed {sessionId,messageId,status,error?}`, `approval.updated {approval}`, `otp.updated {otp}`, `status.snapshot {snapshot}`.
- **Run activity (v1.1):** `reasoning.step {sessionId,messageId,step}`, `reasoning.delta {sessionId,messageId,stepId,text}`, `tool.start {sessionId,messageId,step}`, `tool.end {sessionId,messageId,stepId,status:succeeded|failed,endedAt,durationMs,error?,detail?,approvalId?}`, `phase {sessionId,messageId,step}`. `step` is an `ActivityStep` (`id, kind: reasoning|tool|phase, title (he), tool?, args?, detail?, state: running|succeeded|failed, startedAt, endedAt?, durationMs?, error?, approvalId?, origin: upstream|synthesized`). Steps are full upserts by id; a new step closes the previous running reasoning/phase step; tools close only with `tool.end`; `message.completed` closes everything (tools left running become `failed` on error/cancel). The final state is stored on `Message.activity`, so history shows the collapsed summary.
  - `message.delta` stays the answer stream (one event per upstream delta; the client smooths bursts word-by-word, without smoothing under `prefers-reduced-motion`). `message.completed` is the "message.done" of this model.
  - **Redaction is the proxy's job.** `args`, `detail` and `error` are ≤120/200 chars, run through the same secret redaction as approvals before they leave the proxy. Hermes' `/api/sessions/{id}/chat/stream` sends tool `args` **raw** (see hermes-chat.md §7).
  - `approvalId` links a tool step to the command-center approval it created (the proxy reads the `[[CC_APPROVAL:<id>]]` marker from the tool result preview). The UI draws a chip from the step to the card.
- `401` on connect → the client shows the login screen. Closing the stream does not cancel runs.
- Through Tailscale Funnel: ⚠ VERIFY-NUC that SSE isn't buffered (the Funnel and Caddy `flush_interval -1`).

## 8. Status & push
| Method | Path | Notes |
|---|---|---|
| GET | `/status?scenario=` | `StatusSnapshot` (see `src/data/types.ts`): aggregated Uptime Kuma (status-page API or `/metrics`), Beszel hub API, latest doctor JSON, docker states. Also pushed as `status.snapshot` on `/events` when anything changes. `scenario` is mock-only. |
| GET | `/health` | `{ ok, upstreams:{ hermes, commandCenter, kuma, beszel } }`, no auth, no details beyond up/down. |
| POST | `/push/subscriptions` | **Planned.** `{ endpoint, keys:{p256dh, auth} }` → `201`. Needs a VAPID key pair in the proxy env. Payload = approval title + id only (no command). Mock returns `501 not_implemented`. |

## 9. Error codes
| HTTP | code | When |
|---|---|---|
| 400 | `validation_failed` | bad body/params |
| 400 | `challenge_expired` | WebAuthn challenge unknown or expired |
| 401 | `unauthenticated` | no or expired session (also an expired `hs_pre`) |
| 401 | `invalid_credentials` | wrong username/password (`attemptsLeft`) |
| 401 | `totp_invalid` | wrong or reused TOTP |
| 403 | `csrf_failed` | missing or wrong `X-CSRF-Token`, or a foreign `Origin` |
| 403 | `step_up_required` | sensitive route without a fresh step-up (planned) |
| 404 | `not_found` | |
| 405 | `method_not_allowed` | |
| 409 | `already_decided` | approval decided elsewhere (`approval` included) |
| 409 | `read_only_session` | sending into a Telegram/cron session |
| 409 | `run_active` / `run_not_active` | |
| 410 | `expired` | approval TTL passed (`approval` included) |
| 400 | `unknown_upload` | `attachmentIds` has an id that isn't yours, is expired or already sent (v1.2) |
| 400 | `too_many_files` | more than 6 attachments (v1.2) |
| 409 | `already_sent` | `DELETE /chat/uploads/{id}` after it was sent (v1.2) |
| 413 | `payload_too_large` | JSON body > 64 KiB |
| 413 | `too_large` | upload above the per-type limit (`limit` in bytes) (v1.2) |
| 415 | `unsupported_type` / `type_mismatch` | upload type not allowed, or magic bytes ≠ declared type (v1.2) |
| 422 | `pdf_encrypted` | password-protected PDF (v1.2) |
| 415 | `unsupported_media_type` | non-JSON body |
| 423 | `locked` | password login locked (`retryAfter`) |
| 429 | `rate_limited` | (`retryAfter`) |
| 501 | `not_implemented` | planned endpoint |
| 502/503/504 | `upstream_unavailable` / `upstream_timeout` | Hermes or command-center down or slow (`upstream`) |

## 10. Security notes
- **No tokens in the browser:** there's no bearer token, API key or upstream URL in JS, localStorage or the service worker cache. The proxy strips upstream headers.
- **Cookies:** `hs_session` HttpOnly + Secure + SameSite=Strict + `__Host-` prefix in production (`__Host-hs_session`, Path=/, no Domain). `hs_csrf` is not HttpOnly by design (double submit). `hs_pre` is scoped to `/api/v1/auth` with 5 min TTL.
- **Session store:** server-side (SQLite). Rotate the id on login and step-up; revoke all sessions from Telegram (planned `/auth/sessions` list/revoke). Idle timeout 30 d sliding; step-up 5 min for expenses.
- **CSRF:** SameSite=Strict + double submit + Origin/`Sec-Fetch-Site` check + JSON-only bodies.
- **Headers:** `Content-Security-Policy: default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'`, `Strict-Transport-Security`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, `Permissions-Policy` minimal. `Cache-Control: no-store` on all `/api`.
- **Rate limiting and lockout** as in §2, keyed by user + client IP (the Funnel passes `X-Forwarded-For`; ⚠ VERIFY-NUC which header and that it can be trusted only from the local Funnel/Caddy hop).
- **Logging:** request id, route, status, latency. Never bodies of `/auth/*`, never message text at info level, never OTP data, never upstream tokens. Audit log for logins, decisions (`via=web`) and logouts.
- **Service worker:** never caches `/api/*`; push payloads carry no sensitive data.
- **Network:** the proxy is the only thing exposed through Funnel for the app; Hermes and command-center stay unexposed.

## 11. Required NUC changes (each needs Ben's explicit approval, none done)
1. 🔒 **Let the proxy reach Hermes api_server `:8642`.** Today it listens on `127.0.0.1` inside the hermes container, and `entrypoint-network-guard.sh` blocks private ranges and has no rule for inbound replies. Options: (a) set `API_SERVER_HOST=0.0.0.0` plus a guard rule allowing only the proxy container's IP on the `home-agent_default` network; (b) run the proxy as a sidecar sharing the hermes network namespace (loopback, no guard change). Either way it's a compose and entrypoint change and a hermes restart.
2. 🔒 **Configure the api_server platform toolset and MCP allowlist** (no `platform_toolsets` entry today, gap 5), so web chat has the same tools and approval flow as Telegram. Hermes config change and restart.
3. 🔒 **Deploy the proxy container** (new compose service; secrets `API_SERVER_KEY` and `COMMAND_CENTER_TOKEN` injected from the existing env files, never committed), its SQLite volume, and Caddy/Funnel routing for the app hostname, including SSE flush settings.
4. 🔒 **Telegram adapter: refresh buttons when an approval is decided elsewhere** (poll command-center, or a command-center push) (gap 4).
5. 🔒 *(if needed)* **command-center: an approvals list endpoint and an OTP status-metadata endpoint** that never returns or consumes codes (§5, §6).
6. 🔒 *(if needed)* **command-center: an endpoint for login alerts to Telegram** (§3).
7. 🔒 *(later)* **VAPID keys + push** for approval notifications (§8).
8. 🔒 *(activity)* **The proxy consumes Hermes' run events** — no Hermes change needed if the session stream is used; it rides on item 1. Optional Hermes config: `display.platforms.api_server.*` is irrelevant to the stream, but enabling reasoning summaries for the model (if the provider supports them, ⚠ VERIFY-NUC) is a `config.yaml` change + restart.
9. 🔒 *(Telegram, separate)* **Better progress in Telegram itself:** `streaming: {enabled: true, transport: auto}` (Telegram `sendMessageDraft` / edit-in-place, cursor ` ▉`), `display.platforms.telegram.tool_progress: new` (one bubble edited per tool, `tool_progress_grouping: accumulate`), `cleanup_progress: true` (delete the progress bubble after a successful answer), optionally `show_reasoning: true`. Config-only in stock Hermes, but our custom `telegram-adapter.py` must be checked against the stream consumer (it already implements `edit_message`/`sendMessageDraft`). Hermes restart. See hermes-chat.md §8.

10. 🔒 *(attachments, v1.2)* **Proxy upload storage:** a volume for uploads (`/data/uploads`, owner-only, 24 h TTL for unsent, 30 d for sent, then delete), and `poppler-utils` + an image library (Pillow / sharp) in the proxy image. Part of the proxy deploy (item 3).
11. 🔒 *(attachments, optional)* **Option B, shared media cache:** mount the proxy's uploads read-only into the hermes container's media cache so PDFs can be passed like Telegram does (path + `_build_document_context_note`). Only worth it if Hermes gets a toolset that can read files (today the Telegram toolsets have no `terminal`). Compose change + restart.

## 12. Open questions to verify on the NUC (⚠)
1. Does api_server list and read Telegram/cron/oneshot sessions (`/api/sessions?source=`), or only its own? What's the session id format, and is `source` a field? (gaps 1, 7)
2. Do `[[CC_APPROVAL:<id>]]` markers appear in api_server streamed output? (gap 3)
3. ~~The exact SSE event names~~ Read from the box copy of the gateway source (hermes-chat.md §7): `run.started`, `message.started`, `assistant.delta`, `tool.progress` (`_thinking`), `tool.started/completed/failed`, `assistant.commentary`, `approval.request`, `assistant.completed`, `run.completed|failed|cancelled`, `error`, `done`; stop via `POST /v1/runs/{id}/stop`. ⚠ VERIFY-NUC that the running image matches that copy, and whether `gpt-5.5` via the `custom` provider returns any reasoning text at all.
4. command-center response shapes: `GET /v1/approvals/<id>` decision fields, whether a list endpoint exists, and whether otp-inbox metadata can be read without consuming.
5. The Funnel hostname (WebAuthn RP ID), client-IP header, and SSE buffering behaviour.
6. Whether hermes api_server enforces its own per-session concurrency (we return `409 run_active`).
7. (v1.2) That the running image's api_server has the same `_normalize_multimodal_content` (image parts yes, file parts no) and the 10 MB cap; and whether a reverse proxy in front lowers it.
8. (v1.2) Image routing for `provider: custom`, `gpt-5.5`: `native` (pixels to the model) or `text` (pre-described by `vision_analyze`)? Is `vision_analyze` configured with a working auxiliary model?
9. (v1.2) How PDFs sent from Telegram are actually read today: the context note tells the agent to use `terminal` or the `ocr-and-documents` skill, but the Telegram toolsets are `[search, browser, todo, cronjob]` and the only skill dir is `skills/media`. Check one Telegram PDF turn in the logs.

## 13. Mock server (dev only)
`server/mock-api.ts` implements everything above except step-up, passkey registration and push (501). It runs inside `vite` / `vite preview` (`HOME_APP_MOCK_API=0` disables it). Dev-only simulation hooks, which are **not** part of the contract:
- `POST /api/v1/_mock/telegram-decide/{id} {decision}`: simulate a decision in Telegram (the web card closes as "decided elsewhere").
- `POST /api/v1/_mock/otp/{id} {state}`: move an OTP status.
- `POST /api/v1/_mock/drop-connections`: cut all SSE streams to exercise reconnect.
- `GET /api/v1/_mock/state`: dump the state.

v1.2 in the mock: `POST /chat/uploads` parses multipart, enforces the limits above, sniffs magic bytes, counts PDF pages (`/Type /Pages … /Count N`, no pdf.js), reads PNG/GIF/JPEG dimensions, keeps bytes in memory, adds ~250 ms latency; a reply that references the files runs `vision.describe` / `pdf.read` steps (src/chat/scripts.ts `attachmentScript`). The in-browser mock (`MockChatSource`) does the same with `blob:` URLs and simulated progress.
- Message keywords drive the simulated run (scripts in `src/chat/scripts.ts`, shared with the in-browser mock): "מזגן"/"סלון" → reasoning + `ha.get_state` + `web_search` (searxng) + `cc.ac_ir_reset` that creates an approval; "jellyfin" or "הפעל מחדש" → 3 tools + approval; "הפועלים", "דוח" or "הוצאות" → OTP lifecycle; "שגיאה" → a failed tool + error; "פשוט" → fallback (phases + a synthesized step, answer in one chunk); anything else → 2 tools + a streamed status reply.

`scripts/chat-e2e.mjs` drives the real front end against it (login, send/stream, cancel, approval decided in Telegram, reconnect, focus trap, lockout, and the v1.1 activity: live step line, timeline states, redacted args, token-by-token increments, collapse to summary, approval link, history, reduced motion, failed tool, fallback).
