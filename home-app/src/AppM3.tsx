import { useEffect, useState } from 'preact/hooks';
import { AppShell, DemoContext, Icon, LoadingIndicator, type NavDest } from './ds';
import { ChatScreen } from './screens/Chat';
import { LoginScreen, type LoginScenario } from './screens/Login';
import { createAuth } from './auth';
import { Placeholder } from './screens/Placeholder';
import { CalendarScreen } from './screens/Calendar';
import { StatusScreen } from './screens/Status';
import { HomeScreen } from './screens/Home';
import { ExpensesScreen } from './screens/Expenses';
import { ShoppingScreen } from './screens/Shopping';
import { shoppingEnabled } from './api/shopping';
import { PricesScreen } from './screens/Prices';
import { pricewatchEnabled } from './api/pricewatch';
import { api } from './api/client';
import { events } from './api/events';
import { isLive } from './mode';
import { exampleShown } from './example';
import { applyTheme, queryTheme, readThemePref, saveThemePref, useSystemDark, type ThemePref } from './theme';
import { AccountControl } from './account';
import { TemplateEditorHost } from './shabbat/TemplateEditor';

/** Live count of approvals waiting for Ben on the web (kit: GET /api/v1/approvals?state=pending), refreshed on approval events. */
function usePendingApprovals(on: boolean) {
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!on) return;
    let t: ReturnType<typeof setTimeout> | undefined;
    const load = () => api<{ items: unknown[] }>('/approvals?state=pending').then(r => setN(r.items.length)).catch(() => {});
    load();
    const off = events().on(type => { if (type === 'approval.updated' || type === 'message.part' || type === 'resync') { clearTimeout(t); t = setTimeout(load, 150); } });
    const iv = setInterval(load, 30000);
    return () => { off(); clearInterval(iv); clearTimeout(t); };
  }, [on]);
  return n;
}

const q = new URLSearchParams(location.search);
// nomock: real vs example data comes from ONE place (mode.ts): always real in the production kit build, whatever the URL says
const LIVE = isLive();
/** FINAL navigation (Ben 19:49 IL, rail package), in this order. Jellyfin / הורדות / בית חכם are gone (routes too: they redirect to בית).
 *  קניות (shopping package) = screens/Shopping.tsx: real CC 0017 list + compare/carts, ONLY when the kit flag file has a `shopping` line
 *  (/health features.shopping); otherwise no tab and #grocery -> בית. יומן = read-only agenda (screens/Calendar.tsx). הוצאות = screens/Expenses.tsx: read-only CC 0021
 *  data; discovery = GET /api/v1/expenses/status (kit 404 / CC 503 expenses_disabled → the "בקרוב" page). */
export const DESTS: NavDest[] = [
  // home-launcher (Ben 07:24): בית first (operational launcher, real links, no example data), then בבא בוט, then the rest as before
  { id: 'home', label: 'בית', icon: 'home', mobile: true },
  { id: 'chat', label: 'צ׳אט', icon: 'babot', mobile: true, badge: 1 },
  // מצב is real in the live kit (server status phase 1: GET /api/v1/status); example data only in the design build
  { id: 'status', label: 'מצב', icon: 'monitor_heart', mobile: true, badge: true, demo: !LIVE },
  // יומן is real in the live kit (read-only calendar phase 1: GET /api/v1/calendar); example data only in the design build
  { id: 'calendar', label: 'יומן', icon: 'calendar_month', mobile: true, demo: !LIVE },
  { id: 'expenses', label: 'הוצאות', icon: 'wallet', mobile: true },
];

/** קניות: inserted before הוצאות only while shoppingEnabled() is true (live: the kit flag-file line; design build: ?shopping=1). */
const GROCERY: NavDest = { id: 'grocery', label: 'קניות', icon: 'cart', mobile: true };
const withShopping = (ds: NavDest[], on: boolean) => on ? [...ds.slice(0, -1), GROCERY, ds[ds.length - 1]] : ds;
/** מחירים (pricewatch, Ben 08:11: 7th phone tab + rail entry) after קניות, before הוצאות, only while pricewatchEnabled() is true
 *  (live: the kit's /health features.pricewatch, which the Stage B forward copies from pricewatch-api /healthz; design build: ?pricewatch=1). */
const PRICES: NavDest = { id: 'prices', label: 'מחירים', icon: 'sell', mobile: true };
const withPrices = (ds: NavDest[], on: boolean) => on ? [...ds.slice(0, -1), PRICES, ds[ds.length - 1]] : ds;
/** One line per module. יומן = screens/Calendar.tsx (read-only agenda); הוצאות = screens/Expenses.tsx (read-only); קניות = screens/Shopping.tsx. */
const SCREENS: Record<string, (p: any) => any> = { status: StatusScreen, home: HomeScreen, calendar: CalendarScreen, expenses: ExpensesScreen, grocery: ShoppingScreen, prices: PricesScreen };
// 'grocery' is kept while the flag is still unknown (a #grocery bookmark must survive the /health round trip); AppM3 sends it to בית once the kit says off
const ROUTES = new Set(['chat', 'login', 'grocery', 'prices', ...DESTS.map(d => d.id)]);
// a removed / unknown screen (old bookmark, a tile on בית that still points at it) → בית; the hash is REPLACED (no history entry)
// home-launcher: no hash = בית (the default landing tab). The ?k= access-link redirect inside the kit's guard() still says #chat (guard is frozen).
// shopping-r3: #shopping (the name people type / bookmark) = an alias of the קניות tab; #grocery stays canonical (the hash is REPLACED, no history entry)
const ALIASES = new Map<string, string>([['shopping', 'grocery'], ['pricewatch', 'prices']]);   // r3.1 (k-r3-3): a Map, so #constructor / #__proto__ are not aliases
const routeOf = () => { const a = ALIASES.get(location.hash.slice(1)); if (a) history.replaceState(null, '', '#' + a);
  const r = location.hash.slice(1) || 'home'; if (ROUTES.has(r) && location.hash) return r; history.replaceState(null, '', '#home'); return 'home'; };   // no hash (bare / after the proxy's fragment-less 302) -> #home

/** nomock backstop: shown as soon as ANY mock source was created (mode.markExample), in every build. Never part of a live render. */
function ExampleBanner() {
  const [on, setOn] = useState(exampleShown);
  useEffect(() => { const h = () => setOn(true); addEventListener('hk:example-data', h); if (exampleShown()) setOn(true); return () => removeEventListener('hk:example-data', h); }, []);
  return on ? <div class="example-banner" role="status"><Icon name="info" size={18} /><span>נתוני דוגמה</span></div> : null;
}

export function AppM3() {
  const [route, setRoute] = useState(routeOf);
  // settings-r1: light / dark / auto (localStorage 'm3-theme'; src/theme-boot.js already applied it before first paint). ?theme= wins until a choice.
  const [pref, setPref] = useState<ThemePref>(readThemePref);
  const [qTheme, setQTheme] = useState(queryTheme);
  useEffect(() => { const h = () => setRoute(routeOf()); addEventListener('hashchange', h); return () => removeEventListener('hashchange', h); }, []);
  useEffect(() => { applyTheme(qTheme ?? (pref === 'auto' ? null : pref)); }, [pref, qTheme]);
  const nav = (id: string) => { location.hash = id; };
  const choose = (p: ThemePref) => { saveThemePref(p); setQTheme(null); setPref(p); applyTheme(p === 'auto' ? null : p); };   // applied now, not one frame later
  // r3 (Ben 22:32): one sun/moon switch «מראה». Untouched / 'auto' = follow the phone live (CSS media query; the switch mirrors
  // useSystemDark). The first tap stores light|dark under m3-theme and stops following the system.
  const sysDark = useSystemDark();
  const dark = qTheme ? qTheme === 'dark' : pref === 'auto' ? sysDark : pref === 'dark';
  const setDark = (v: boolean) => choose(v ? 'dark' : 'light');

  // ?source=http: the backend proxy (dev: server/mock-api.ts) decides whether we are logged in.
  const [authed, setAuthed] = useState<boolean | null>(LIVE ? null : true);
  const [via, setVia] = useState<string | undefined>(undefined);
  useEffect(() => { if (LIVE) createAuth().me().then(m => { setVia(m.via); setAuthed(true); }, () => setAuthed(false)); }, []);
  // settings-r1 v2: the account avatar + menu, in the top-bar slot the screens already render as `themeToggle` (was the light/dark button)
  const toggleTheme = <AccountControl dark={dark} setDark={setDark} canLogout={!LIVE || via === 'public'} via={via} />;
  const pendingApprovals = usePendingApprovals(LIVE && authed === true);
  const [shopOn, setShopOn] = useState<boolean | null>(null);
  useEffect(() => { if (authed) shoppingEnabled(LIVE).then(setShopOn); }, [authed]);
  useEffect(() => { if (shopOn === false && route === 'grocery') { history.replaceState(null, '', '#home'); setRoute('home'); } }, [shopOn, route]);
  const [pwOn, setPwOn] = useState<boolean | null>(null);
  useEffect(() => { if (authed) pricewatchEnabled(LIVE).then(setPwOn); }, [authed]);
  useEffect(() => { if (pwOn === false && route === 'prices') { history.replaceState(null, '', '#home'); setRoute('home'); } }, [pwOn, route]);
  if (authed === null) return null;
  if (route === 'login' || !authed) return <><ExampleBanner /><LoginScreen scenario={(q.get('login') as LoginScenario) || 'default'} onSuccess={() => { setAuthed(true); if (route === 'login') nav('chat'); }} /></>;
  const Screen = SCREENS[route];
  // בית (and מצב in the design build) show example data: DEST.demo marks it in the expanded rail, DemoContext adds the banner under its top bar.
  // rail v3 (Ben 21:27): no FAB in the rail. New chat = the chat list's "צ׳אט חדש" (desktop) / the chat top bar "+" (mobile).
  // Badges in DESTS are example data. Against a real backend (?source=http, e.g. the live kit) nothing feeds them yet, so they are hidden
  // instead of showing a fake "1 pending" on Hermes and a fake alert dot on מצב.
  // The בבא בוט (chat) badge is fed by the real pending-approval count (web approvals, live kit); hidden at 0.
  const all = withPrices(withShopping(DESTS, shopOn === true), pwOn === true);
  const dests = LIVE ? all.map(({ badge: _b, ...d }) => d.id === 'chat' && pendingApprovals > 0 ? { ...d, badge: pendingApprovals } : d) : all;
  if ((route === 'grocery' && shopOn !== true) || (route === 'prices' && pwOn !== true)) return <><ExampleBanner /><AppShell dests={dests} current={route} onNav={nav}><div class="empty"><LoadingIndicator size={56} contained label="טוען" /></div></AppShell></>;
  return <><ExampleBanner /><TemplateEditorHost /><AppShell dests={dests} current={route} onNav={nav}>
    {route === 'chat' ? <ChatScreen scenario={q.get('chat') || 'default'} onAuthRequired={() => setAuthed(false)} account={toggleTheme} />
      : <DemoContext.Provider value={!!DESTS.find(d => d.id === route)?.demo}>{Screen ? <Screen scenario={q.get('scenario') || 'degraded'} themeToggle={toggleTheme} nav={nav} />
      : <Placeholder title={all.find(d => d.id === route)?.label ?? route} />}</DemoContext.Provider>}
  </AppShell></>;
}
