/** DEV FIXTURE ONLY: example data for the vite dev server / harness build (`isLive()` false). Never imported statically: Prices.tsx
 *  loads it with a dynamic import inside `if (!live)`, which is dead code in the production build (MOCK_BUILD = false), and creating it
 *  calls markExample() so the app shows the «נתוני דוגמה» banner. Shapes follow r2 §5 + the r4 addendum; labels are left to /labels (no *_label_he here,
 *  so the fallback path is exercised too). `?pw=empty|paused` picks a scenario.
 *  r5: `?pw=w0800|w1230|w1300|q0800|q1230|q1300` = the GAPS-R4 §3 worked examples (unlocker block verbatim from pricewatch-r8-examples.json) — R8-ONLY.
 *  r5.2: the default / `?pw=paused` / `?pw=empty` lists use the LIVE r7.1 shape. */
import { ApiError } from './client';
import { markExample } from '../example';
import type { AddAccepted, Item, ItemList, Job, Labels, PricewatchSource, PwFeatures, Store } from './pricewatch';
import { FALLBACK } from './pricewatch';
import R8 from './pricewatch-r8-examples.json';

const now = () => new Date().toISOString();
/** the next 00:00 Asia/Jerusalem as ISO with its +02:00/+03:00 offset (r7.1 resets_at) */
function ilMidnight(): string {
  const d = new Date(), f = (x: Date) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Jerusalem', year: 'numeric', month: '2-digit', day: '2-digit' }).format(x);
  const day = f(new Date(+d + 86400000 - 0)), [y, m, dd] = day.split('-').map(Number);
  for (const off of [2, 3]) { const t = new Date(Date.UTC(y, m - 1, dd, -off)); if (f(t) === day && new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Jerusalem', hour: '2-digit', hourCycle: 'h23' }).format(t) === '00') return `${day}T00:00:00+0${off}:00`; }
  return new Date(new Date().setHours(24, 0, 0, 0)).toISOString();
}
const today = () => new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Jerusalem' });
function base(id: number, o: Partial<Item>): Item {
  return { id, title: null, store: 'amazon', store_name: 'Amazon', store_name_he: 'אמזון', url: 'https://www.amazon.com/dp/B0EXAMPLE' + id, image_url: null,
    start_price: null, start_currency: null, start_at: null, start_date: null, start_source: null, current_price: null, current_currency: null,
    currency_inferred: false, list_price: null, delta: null, pct: null, direction: null, direction_label_he: null, in_stock: null, status: 'pending',
    status_label_he: null, reason: null, reason_label_he: null, target_price: null, last_checked_at: null, last_ok_at: null, current_is_stale: false,
    next_check_at: null, ...o };
}
function seed(): Item[] {
  const t = now(), d = today();
  return [
    base(1, { title: 'דוגמה · אוזניות אלחוטיות', start_price: 79.99, start_currency: 'USD', start_date: d, start_at: t, start_source: 'auto_add', current_price: 64.5,
      current_currency: 'USD', delta: -15.49, pct: -19.4, direction: 'down', in_stock: true, status: 'price_down', last_checked_at: t, last_ok_at: t, list_price: 89.99 }),
    base(2, { title: 'דוגמה · מקרר 450 ליטר', store: 'lior', store_name: 'Lior Electric', store_name_he: 'ליאור חשמל', url: 'https://www.lior-electric.co.il/product/example/', start_price: 3290,
      start_currency: 'ILS', start_date: d, start_at: t, start_source: 'auto_add', current_price: 3290, current_currency: 'ILS', delta: 0, pct: 0, direction: 'flat',
      in_stock: false, status: 'out_of_stock', last_checked_at: t, last_ok_at: t, target_price: 2990 }),
    base(3, { title: 'דוגמה · רצועת שעון', store: 'aliexpress', store_name: 'AliExpress', store_name_he: 'עלי אקספרס', url: 'https://www.aliexpress.com/item/1000000000003.html', start_price: 4.41,
      start_currency: 'USD', start_date: d, start_at: t, start_source: 'auto_add', current_price: 4.41, current_currency: 'USD', currency_inferred: true, status: 'error',
      reason: 'timeout', last_checked_at: t, last_ok_at: t, current_is_stale: true }),
  ];
}
export default class FixturePricewatch implements PricewatchSource {
  readonly kind = 'fixture' as const;
  private items: Item[]; private jobs = new Map<number, { item: Item; polls: number }>(); private next = 100; private paused: boolean;
  constructor() {
    markExample();
    const pw = new URLSearchParams(location.search).get('pw');
    this.items = pw === 'empty' ? [] : seed(); this.paused = pw === 'paused';
    if (this.paused) this.items = this.items.map(i => ({ ...i, status: 'paused_credit_guard' as const, current_is_stale: true }));
  }
  private err(status: number, code: string, extra: Record<string, unknown> = {}): never {
    throw new ApiError({ title: FALLBACK.error[code] ?? code, status, code, ...extra });
  }
  async list(): Promise<ItemList> {
    const w = (R8.worked as Record<string, Record<string, unknown>>)[new URLSearchParams(location.search).get('pw') ?? ''];
    if (w) { const { now: _n, ...u } = w; return { items: this.items.map(i => ({ ...i })), credit_guard: { used: 212, stop_at: 4500, paused: false },
      unlocker: { ...R8.base, attempts: 11 + Number(u.adds_used_today), pending: 0, remaining: 18 - 11 - Number(u.adds_used_today), ...u } as never, banner: null, next_check_at: null, last_checked_at: now() }; }
    // r5.2: the LIVE r7.1 shape (pricewatch-r7.1 api _unlocker_state / _guard_state / _banner): no add_mode / borrow_* / adds_block_reason /
    // adds_unblock_at; resets_at = the next 00:00 Asia/Jerusalem with its offset; a paused credit guard -> adds_remaining 0 and banner null
    // (r7 has no credit_guard_reached key: the UI maps it, bannerKey()).
    const un = { day: today(), attempts: 3, pending: 0, max: 18, remaining: 15, zone_suspended: false, stopped: null, daily_max: 18, scheduled_max: 15, add_reserve: 3,
      scheduled_used_today: 3, adds_used_today: 0, adds_remaining: this.paused ? 0 : 3, resets_at: ilMidnight() };
    return { items: this.items.map(i => ({ ...i })), credit_guard: { used: this.paused ? 4500 : 212, stop_at: 4500, paused: this.paused, free_tier: 5000 } as never,
      unlocker: un as never, banner: null, next_check_at: null, last_checked_at: now() };
  }
  async add(url: string, target: number | null): Promise<AddAccepted> {
    let u: URL; try { u = new URL(url); } catch { return this.err(400, 'invalid_url'); }
    if (u.protocol !== 'https:') this.err(400, 'invalid_url');
    const store = /(^|\.)amazon\./.test(u.hostname) ? ['amazon', 'Amazon', 'אמזון'] : /aliexpress\.com$/.test(u.hostname) ? ['aliexpress', 'AliExpress', 'עלי אקספרס']
      : /lior-electric\.co\.il$/.test(u.hostname) ? ['lior', 'Lior Electric', 'ליאור חשמל'] : null;
    if (!store) this.err(422, 'unsupported_store', { allowed: [{ host: 'amazon.*', name_he: 'אמזון' }, { host: 'aliexpress.com', name_he: 'עלי אקספרס' }, { host: 'lior-electric.co.il', name_he: 'ליאור חשמל' }] });
    const dup = this.items.find(i => i.url === url);
    if (dup) this.err(409, 'duplicate', { item_id: dup.id, item: dup });
    if (this.paused) this.err(429, 'credit_guard', { retry_after_s: 3600 });
    const item = base(this.next++, { url, store: store![0], store_name: store![1], store_name_he: store![2], target_price: target, status: 'pending' });
    this.items.unshift(item); this.jobs.set(item.id, { item, polls: 0 });
    return { item: { ...item }, job_id: String(item.id), poll_after_s: 2 };
  }
  async job(id: string): Promise<Job> {
    const j = this.jobs.get(Number(id)); if (!j) return this.err(404, 'not_found');
    j.polls++;
    if (j.polls < 2) return { job_id: id, state: j.polls ? 'running' : 'queued', poll_after_s: 2, item: { ...j.item } };
    const t = now();
    Object.assign(j.item, { title: 'דוגמה · מוצר שנוסף', start_price: 19.9, start_currency: 'USD', start_date: today(), start_at: t, start_source: 'auto_add',
      current_price: 19.9, current_currency: 'USD', delta: 0, pct: 0, direction: 'flat', in_stock: true, status: 'tracking', last_checked_at: t, last_ok_at: t });
    return { job_id: id, state: 'done', item: { ...j.item } };
  }
  async patch(id: number, body: { target_price?: number | null; manual_start_price?: number; manual_start_currency?: string }) {
    const i = this.items.find(x => x.id === id); if (!i) return this.err(404, 'not_found');
    if ('target_price' in body) i.target_price = body.target_price ?? null;
    if (body.manual_start_price != null) Object.assign(i, { start_price: body.manual_start_price, start_currency: body.manual_start_currency ?? i.current_currency, start_source: 'manual' });
    return { item: { ...i } };
  }
  async remove(id: number) { this.items = this.items.filter(i => i.id !== id); }
  async labels(): Promise<Labels> { return FALLBACK; }
  async features(): Promise<PwFeatures> { return new URLSearchParams(location.search).get('pw') === 'readonly' ? { writes: false } : {}; }
  async stores(): Promise<Store[]> {
    return [{ id: 'amazon', name: 'Amazon', name_he: 'אמזון', daily_limited: false, hosts: ['amazon.com', 'www.amazon.com'] },
      { id: 'aliexpress', name: 'AliExpress', name_he: 'עלי אקספרס', daily_limited: false, hosts: ['aliexpress.com', 'www.aliexpress.com'] },
      { id: 'lior', name: 'Lior Electric', name_he: 'ליאור חשמל', daily_limited: true, hosts: ['lior-electric.co.il', 'www.lior-electric.co.il'] }];
  }
}
