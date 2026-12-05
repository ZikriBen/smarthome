/**
 * Feature flags. Defaults are what ships. Dev override via query string.
 * shopping: not here any more (kit flag file / ?shopping=1 in the design build, see below).
 * attachments (phase 2, parked 2026-10-25): image + PDF in the web chat. Off by default; `?attach=1` turns it on.
 * Waiting on a server-side media tool in command-center (docs/hermes-chat.md §10.5).
 */
const q = typeof location !== 'undefined' ? new URLSearchParams(location.search) : new URLSearchParams();
export const features = {
  attachments: q.get('attach') === '1',
  /** קניות (shopping package): NOT a URL switch any more. Live kit: on ONLY when the kit's /health says features.shopping (the `shopping`
   *  line in the kit flag file), see api/shopping.ts shoppingEnabled() + AppM3. Design / harness build: `?shopping=1` (example data + banner). */
};
