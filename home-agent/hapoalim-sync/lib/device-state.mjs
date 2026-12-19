// Device-trust state (hapoalim-fix-r1, bug B). The bank asks for an SMS on every run because the browser profile is
// a fresh tmpfs each time. This carries ONLY the bank's own cookies (+ its localStorage) from one successful login
// to the next, so the bank can recognise the device. The profile itself stays tmpfs and is still wiped.
//
// Transport: the runner decrypts the stored blob (systemd-creds, host key; see host/hapoalim-runner.py) and puts it
// in stdin line 1 as `deviceState`; after a successful login we return the captured state top-level in the result
// event (never inside `report`). Nothing here is logged: callers see counts and a state word only.
export const VERSION = 1;
export const BANK_HOST = /^(?:[a-z0-9-]+\.)*bankhapoalim\.co\.il$/i;
export const LIMITS = Object.freeze({ cookies: 200, nameLen: 256, valueLen: 4096, lsItems: 200, lsValueLen: 8192,
  totalBytes: 262_144 });
const SAFE = /^[\x20-\x7e]*$/;             // cookie name/value/path: printable ASCII only
const SAME_SITE = new Set(["Strict", "Lax", "None"]);
// Values that could identify the session go to the redactor (short flags like "1"/"true" would only mangle text).
const secret = (redact, v) => { if (typeof v === "string" && v.length >= 8) redact?.add?.(v); };

function hostOk(domain) {
  return typeof domain === "string" && BANK_HOST.test(domain.replace(/^\./, ""));
}

/** One cookie -> the shape page.setCookie / CDP accepts, or null. Session cookies only if `sessionCookies`. */
export function cleanCookie(c, { nowSec, sessionCookies = false }) {
  if (!c || typeof c !== "object") return null;
  const { name, value, domain } = c;
  if (typeof name !== "string" || !name || name.length > LIMITS.nameLen || !SAFE.test(name)) return null;
  if (typeof value !== "string" || value.length > LIMITS.valueLen || !SAFE.test(value)) return null;
  if (!hostOk(domain)) return null;
  const path = typeof c.path === "string" && c.path.startsWith("/") && SAFE.test(c.path) ? c.path.slice(0, 512) : "/";
  const expires = Number.isFinite(c.expires) ? c.expires : -1;
  const persistent = expires > 0 && c.session !== true;
  if (persistent && expires <= nowSec) return null;              // already expired
  if (!persistent && !sessionCookies) return null;
  const out = { name, value, domain, path, secure: c.secure !== false, httpOnly: c.httpOnly === true };
  if (persistent) out.expires = Math.floor(expires);
  if (SAME_SITE.has(c.sameSite)) out.sameSite = c.sameSite;
  return out;
}

function cleanLocalStorage(ls) {
  const out = {};
  let items = 0;
  if (!ls || typeof ls !== "object" || Array.isArray(ls)) return out;
  for (const [origin, map] of Object.entries(ls)) {
    let u;
    try { u = new URL(origin); } catch { continue; }
    if (u.protocol !== "https:" || u.origin !== origin || !BANK_HOST.test(u.hostname)) continue;
    if (!map || typeof map !== "object" || Array.isArray(map)) continue;
    for (const [k, v] of Object.entries(map)) {
      if (items >= LIMITS.lsItems) break;
      if (typeof v !== "string" || k.length > LIMITS.nameLen || v.length > LIMITS.lsValueLen) continue;
      (out[origin] ||= {})[k] = v;
      items += 1;
    }
  }
  return out;
}

/**
 * Validate a state object from the runner (or from a capture). Never throws.
 * -> { state: {v, savedAt, cookies, localStorage} | null, reason: "ok"|"none"|"corrupt"|"expired"|"empty" }
 */
export function sanitizeState(raw, { now = Date.now(), maxAgeDays = 90, sessionCookies = false } = {}) {
  if (raw === undefined || raw === null) return { state: null, reason: "none" };
  if (typeof raw !== "object" || Array.isArray(raw) || raw.v !== VERSION || !Array.isArray(raw.cookies)) {
    return { state: null, reason: "corrupt" };
  }
  const savedAt = Number(raw.savedAt);
  if (!Number.isFinite(savedAt) || savedAt > now + 300_000) return { state: null, reason: "corrupt" };
  if (now - savedAt > maxAgeDays * 86_400_000) return { state: null, reason: "expired" };
  const nowSec = now / 1000;
  const seen = new Set();
  const cookies = [];
  for (const c of raw.cookies) {
    const k = cleanCookie(c, { nowSec, sessionCookies });
    if (!k) continue;
    const id = `${k.name}\u0000${k.domain}\u0000${k.path}`;
    if (seen.has(id)) continue;
    seen.add(id);
    cookies.push(k);
    if (cookies.length >= LIMITS.cookies) break;
  }
  const state = { v: VERSION, savedAt, cookies, localStorage: cleanLocalStorage(raw.localStorage) };
  if (JSON.stringify(state).length > LIMITS.totalBytes) return { state: null, reason: "corrupt" };
  if (!cookies.length && !Object.keys(state.localStorage).length) return { state: null, reason: "empty" };
  return { state, reason: "ok" };
}

/** Restore into a fresh page (before the login navigation). Returns the cookie count restored. */
export async function restoreState(page, state, redact) {
  for (const c of state.cookies) secret(redact, c.value);
  for (const items of Object.values(state.localStorage)) for (const v of Object.values(items)) secret(redact, v);
  if (state.cookies.length) await page.setCookie(...state.cookies);
  if (Object.keys(state.localStorage).length) {
    await page.evaluateOnNewDocument((ls) => {
      try {
        const items = ls[location.origin];
        if (!items) return;
        for (const [k, v] of Object.entries(items)) if (localStorage.getItem(k) === null) localStorage.setItem(k, v);
      } catch { /* storage blocked: ignore */ }
    }, state.localStorage);
  }
  return state.cookies.length;
}

/** Capture the bank's cookies (+ localStorage of the current bank origin) after a successful login. */
export async function captureState(page, { now = Date.now(), sessionCookies = false, redact } = {}) {
  const cdp = await page.createCDPSession();
  let cookies = [];
  try {
    ({ cookies = [] } = await cdp.send("Network.getAllCookies"));
  } finally {
    try { await cdp.detach(); } catch { /* ignore */ }
  }
  let localStorage = {};
  try {
    const got = await page.evaluate(() => {
      const items = {};
      for (let i = 0; i < window.localStorage.length; i += 1) {
        const k = window.localStorage.key(i);
        items[k] = window.localStorage.getItem(k);
      }
      return { origin: location.origin, items };
    });
    if (got && typeof got.origin === "string") localStorage = { [got.origin]: got.items };
  } catch { /* page gone / storage blocked */ }
  const { state } = sanitizeState({ v: VERSION, savedAt: now, cookies, localStorage }, { now, sessionCookies });
  if (state) {
    for (const c of state.cookies) secret(redact, c.value);
    for (const items of Object.values(state.localStorage)) for (const v of Object.values(items)) secret(redact, v);
  }
  return state;
}
