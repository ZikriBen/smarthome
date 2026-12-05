# Command Center

Internal execution boundary for the home assistant. It owns privileged
integrations; Hermes never receives the Docker socket, host mounts, or a shell.

## Current capability catalog

- Read immediately: host health, Docker container state, Uptime Kuma monitor
  health, media-download status, map lookup. (Price tracking: pricewatch,
  alerts to Ben's DM via Hermes; the old price_watches module is retired.)
- SearchGram: search and paginate results. A selected result is handed to the
  existing Telegram Downloader only after the user explicitly confirms its
  number on the displayed page; that action is auditable.
- Jellyfin: read-only library search returns matching media metadata and
  watched state. The Jellyfin credential is held only by the Command Center.
- Approval required: Docker restart and creation of a price watch.
- Groceries (shopping list v2, `GROCERY_LIST_STORE=json`, the default): ONE local file
  `data/grocery/shopping/shopping.json` is the source of truth, shared by the Telegram tools
  (`grocery_*`) and the web screen (`/v1/shopping/*`, exact paths, reachable with the narrow callback
  token through the live kit). Checked items stay (struck through) until clear-checked. Atomic writes
  (tmp + fsync + rename), a sidecar flock, a per-item rev for the web's optimistic edits, snapshots in
  `shopping/snapshots/` (before destructive ops + hourly on change; last 50 + one per day for 30 days),
  modes 0750/0640 group `GROCERY_FILE_GID` (1000). No Google Tasks; the price run reads the derived
  unchecked-only view `shopping/list-view/current_list.json`.
  `GROCERY_LIST_STORE=legacy` = the previous flow, kept for rollback: Google Tasks "קניות" (own token
  `data/google-tasks-token.json`, scope `tasks` only) with `data/grocery/state/current_list.json` as its
  cache. The json store never reads or writes either. Price runs are read-only.
- הסופר החברתי (super-hist.co.il): server-side login with a one-time SMS code that
  Ben pastes in chat (`super_hist_login_start` -> `super_hist_login_code`). The ID
  number lives only in the root-only file `data/super_hist/vat_id`; the session
  cookie jar is `data/super_hist/cookies.txt` (0600). No automatic resend.
  Auto-relay: Hermes's `otp-relay` plugin (hermes/plugins/otp-relay; also imported
  by the Telegram adapter, which consumes the forward bot before its auth gate) takes
  `#OTP <site> <raw SMS text>` from Ben's forward bot (its private chat only), extracts
  the code (the WebOTP line `@super-hist.co.il #<code>` if present, else exactly one
  distinct standalone code), and writes only the code to
  `hermes/otp/codes.sqlite` (mounted here as /otp-inbox; 10 min TTL, max 5 rows,
  single use). The login waits ~45s for it, else Ben pastes the code.
- הסופר החברתי cart (account-level, shared with the site/app): `super_hist_cart_view` and
  `super_hist_search` are read-only; `super_hist_cart_add` (= at least N; an existing line becomes a
  quantity edit, never a blind add), `super_hist_cart_set_qty` and `super_hist_cart_remove` only create
  a `super_hist_cart_write` approval. The approved handler re-reads the cart, refuses if the line changed
  since the proposal, sends ONE write (never retried), re-reads and verifies. `_send` enforces a URL
  allowlist (cart/search/login routes only; checkout, payment, order, confirm, shipping, success,
  coupon, voucher and cart/clear are refused before sending, redirects included) and the shared >=10s
  throttle; 403/429/challenge stops all cart traffic for 24h; an expired session returns
  `login_required` (no automatic login). Fixtures under tests/fixtures/super-hist are synthetic.
- Weekly basket (`grocery_cart`, default sites="weekly"): הסופר החברתי first, the remainder at ONE other
  store (Rami Levy or Shufersal, whichever is cheaper for it), every line also priced at Rami/Shufersal for an
  evidence section (Super-Hist total vs the same items, lines where Super-Hist is pricier). Logged out →
  ONE automatic login per run (start_login, code via the #OTP relay or pasted, ≤3 min, no retry); on failure
  or timeout Super-Hist is skipped and the whole list goes to the cheaper of Rami Levy / Shufersal (one line). Kashrut rules are off unless GROCERY_KASHRUT=1.
  `build_super_hist_cart=true` → ONE batched cart approval (`super_hist_cart_batch`, adds/raises only,
  by-weight refused, background writes verified by a re-read). It is a background approval action: the
  approval goes `running` → `executed`/`failed` with `result_text`; Hermes shows "מאושר, מבצע ברקע…" and
  pushes the result by polling the existing `GET /v1/approvals/<id>` (callback token).
  Entry points: `grocery.api.weekly()`, `python -m grocery.cli weekly-basket`, history in
  /data/grocery/weekly-history.jsonl. See ../docs/SOUL_GROCERY_WEEKLY_SNIPPET.md (runtime ≈ 3:20 min / 15 lines).
- Price checks run on their configured interval (minimum 60 minutes), retain the
  last known good price, and record a deduplicated alert when the target is met.
- Shabbat (shabbat-r1): Hebrew/Gregorian date, holiday chip and parasha for the home screen
  (`GET /v1/jewish/day[?date=]`, = Hermes `get_zmanim_and_hebrew_date`) and the Friday task list
  (fixed template + one instance per Friday, Asia/Jerusalem; `GET /v1/shabbat/tasks`, `POST
  /v1/shabbat/tasks/{check,uncheck}`, `POST /v1/shabbat/template/save`; Hermes tools `shabbat_*`).
  Store /data/shabbat/shabbat.json (lock + rev + atomic write, like shopping.json). Zmanim come from
  Home Assistant `jewish_calendar` over its REST API (`/api/calendars/*` any date + `/api/states/*` today; 4 s timeout, 10 min cache, local
  calendar fallback). Env (names only; Ben / deploy sets the values): `HA_REST_URL` (default `http://192.168.122.119:8123`;
  `HA_URL` accepted as an alias), `HA_REST_TOKEN` (the same HA token Hermes' HA MCP uses; unset = HA never called), optional
  `JEWISH_CAL_ENTITIES` (JSON entity-id overrides), `JEWISH_CAL_EVENTS` (JSON event-summary patterns),
  `SHABBAT_PUSH_ENABLED` (default off; also needs the push-r1.5 sink), `SHABBAT_TIMES_EREV_CHAG`
  (default on). Every HA call of one request shares a 6 s deadline (today's states: one probe call, then up to 4 in
  parallel). Each HTTP call also has a watchdog armed at connect for the time left, so a server that trickles headers or body
  byte by byte cannot stretch a call past the deadline. Running out of the deadline is NOT treated as HA down (never the 60 s breaker);
  its result is cached for 12 s only, so a slow HA costs one 6 s wait per 12 s, not 6 s on every request. Redirects are never followed and no env proxy is used
  (the bearer token goes to HA_REST_URL only). Contract: shabbat-r1 CONTRACT.md v0.3.

Only public `http(s)` product URLs are accepted. Private, Tailscale, loopback,
link-local and RFC1918 destinations are rejected before a fetch.

## Hermes integration

Hermes reaches this service through a separate internal Streamable HTTP MCP
adapter. The adapter has no Docker socket or host mounts; it only calls this
authenticated allowlisted API. The currently exposed tools are explicitly
allowlisted in `hermes/config.yaml`. Arbitrary shell access is never exposed
to Telegram; high-impact commands are proposed for independent approval and
the Command Center records the approval and execution state.

Uptime Kuma is queried through its read-only Prometheus metrics API. Its API
key is supplied only to the Command Center as `UPTIME_KUMA_API_KEY`; monitor
URLs and the key are never returned to Hermes.

## Code structure

`app.py` and `mcp-server.py` are transport launchers only. The implementation
is grouped by domain in the `command_center` package:

```text
command_center/
  api.py                 HTTP authentication and dispatch
  approvals.py           audited, single-use action registry
  config.py              environment and path configuration
  database.py            SQLite schema and connection
  files.py               attachments, workspace, and PDF reads
  google_workspace.py    OAuth, Calendar, and Gmail
  tasks_store.py         Google Tasks list access (grocery list)
  grocery_list.py        Tasks-backed working grocery list + offline cache
  shopping_store.py      shopping list v2: the JSON file (locking, atomic writes, revs, snapshots)
  shopping.py            shopping list v2: Telegram text + /v1/shopping/* web JSON over the store
  groceries.py           grocery tools and background price runs
  docker.py              Docker reads and approved restarts
  host.py                host health
  jellyfin.py            read-only Jellyfin library access
  maps.py                 public place search
  price_watches.py        RETIRED (phase 1): not imported; data kept
  searchgram.py           SearchGram and downloader workflow
  super_hist.py           הסופר החברתי SMS-code login (session kept server-side)
  otp_inbox.py            shared one-time-code inbox (copy in hermes/plugins/otp-relay)
  uptime_kuma.py          read-only monitor status
  mcp_tools/             MCP registrations grouped by the same domains
```

To add a capability, put its business logic and HTTP routes in the appropriate
domain module's `register_routes(router)`. Add the matching MCP-facing function
to that domain's `mcp_tools` module. New approved writes are registered once
through `approvals.register_action`; integrations do not implement their own
approval state machines.

Approvals are decided once: `POST /v1/approvals/<id>/(approve|deny)` (body
`{"via": "button"|"chat", "actor": "<name>"}`) claims the row atomically and
records who/how/when in `approval_decisions`; any later call returns the recorded
outcome with `already_decided: true` (HTTP 200) instead of an error. `GET
/v1/approvals/<id>` returns a payload-free status + one-line summary for the
Telegram prompt. Pending approvals expire after 15 minutes. The Hermes Telegram
adapter (`hermes/cc_approvals.py`) accepts both a button tap and a chat reply
("מאשר"/"כן"/"לא"/"בטל", or a reply to the prompt) and edits the prompt to the
outcome, removing its buttons.
