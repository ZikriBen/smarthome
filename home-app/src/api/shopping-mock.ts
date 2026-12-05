/** DESIGN / HARNESS BUILD ONLY: in-memory example data for the קניות screen ("רשימת קניות לדוגמה"). Loaded through a dynamic import that the
 *  production kit build drops (isLive() is constant-true there), so none of this reaches the live app. Calls markExample() → "נתוני דוגמה" banner. */
import { markExample } from '../example';
import { normalizeJob, normalizeList, type CartResult, type CompareStart, type Job, type ShopList, type ShoppingSource, type SiteId, WriteError } from './shopping';
import type { Approval } from '../chat/types';

export const MOCK_MARK = 'רשימת קניות לדוגמה';
type Raw = { id: string; item: string; qty: number | null; unit: 'unit' | 'kg' | null; note: string; checked: boolean; rev: number; added_by: string };
const P: Record<string, [number, number | null, number]> = { 'חלב': [6.2, 5.9, 6.4], 'לחם': [7, 6.8, 7.3], 'עגבניות': [5.9, 4.9, 6.9], 'קפה': [19.9, 24.9, 27.5], 'במבה': [4.9, 4.5, 5] };
export default class MockShopping implements ShoppingSource {
  rev = 4; u: Raw[] = []; c: Raw[] = []; undo: Raw[] = []; n = 0; ap: Approval | null = null;
  constructor() {
    markExample();
    const mk = (item: string, qty: number | null, unit: Raw['unit'], checked = false): Raw => ({ id: `it_mock${++this.n}`, item, qty, unit, note: '', checked, rev: 1, added_by: 'web:ben' });
    this.u = [mk('חלב', 2, 'unit'), mk('לחם', null, null), mk('עגבניות', 1.5, 'kg'), mk('קפה', null, null)]; this.c = [mk('במבה', 3, 'unit', true)];
  }
  view(): ShopList { return normalizeList({ rev: this.rev, unchecked: this.u, checked: this.c, undo: null })!; }
  async list() { return this.view(); }
  async write(op: string, b: Record<string, any>) {
    this.rev++; let text = '';
    const find = () => { const x = [...this.u, ...this.c].find(r => r.id === b.id); if (!x) throw new WriteError(404, 'not_found', 'לא נמצא', '', '', this.view(), null); return x; };
    if (op === 'add') { for (const t of String(b.text ?? b.item ?? '').split(',').map(s => s.trim()).filter(Boolean)) { this.u.push({ id: `it_mock${++this.n}`, item: t, qty: b.qty ?? null, unit: b.unit ?? null, note: '', checked: false, rev: this.rev, added_by: 'web:ben' }); text = `נוסף: ${t}`; } }
    else if (op === 'check') { const x = find(); this.u = this.u.filter(r => r !== x); x.checked = true; this.c.unshift(x); text = `✓ סומן: ${x.item}`; }
    else if (op === 'uncheck') { const x = find(); this.c = this.c.filter(r => r !== x); x.checked = false; this.u.push(x); text = `↩️ הוחזר: ${x.item}`; }
    else if (op === 'remove') { const x = find(); this.u = this.u.filter(r => r !== x); this.c = this.c.filter(r => r !== x); text = `הוסר: ${x.item}`; }
    else if (op === 'clear-checked') {
      if (b.undo) { this.c = [...this.undo, ...this.c]; text = `שוחזרו ${this.undo.length}`; this.undo = []; }
      else { this.undo = this.c; this.c = []; text = `נוקו ${this.undo.length} מסומנים`; return { list: { ...this.view(), undo: { kind: 'checked', count: this.undo.length } }, text, raw: { cleared: this.undo.length } }; }
    }
    return { list: this.view(), text, raw: {} };
  }
  t0 = 0; job: string | null = null; sh: Record<string, any> | null = null;
  async compare(): Promise<CompareStart> { if (!this.u.length) return { kind: 'empty' }; this.t0 = Date.now(); this.job = 'a1b2c3d4e5f6'; this.sh = null; return { kind: 'job', job: (await this.status())!, reused: null }; }
  async status(): Promise<Job | null> {
    if (!this.job) return null;
    const S: SiteId[] = ['super_hist', 'rami_levy', 'shufersal']; const run = Date.now() - this.t0 < 2500;
    const tot = [0, 0, 0]; for (const r of this.u) { const p = P[r.item]; if (p) p.forEach((v, i) => { if (v != null) tot[i] += v * (r.qty ?? 1); }); }
    const lo = Math.min(...tot);
    if (this.sh?.status === 'pending_approval' && this.ap && this.ap.state === 'approved') this.sh = { ...this.sh, status: 'done', written: this.sh.changes, failed: 0 };
    return normalizeJob({ job_id: this.job, status: run ? 'running' : 'done', retry_after: 2, eta_seconds: 3, snapshot: { rev: this.rev, count: this.u.length },
      result: run ? null : { common_items: this.u.length, cheapest: { site: S[tot.indexOf(lo)], common_total: +lo.toFixed(2) }, savings: { vs_most_expensive: +(Math.max(...tot) - lo).toFixed(2), most_expensive: S[tot.indexOf(Math.max(...tot))] },
        sites: Object.fromEntries(S.map((s, i) => [s, { status: 'ok', found: this.u.length, missing: 0, total: +tot[i].toFixed(2), common_total: +tot[i].toFixed(2), delta_vs_cheapest: +(tot[i] - lo).toFixed(2), cart: { kind: s === 'super_hist' ? 'approval' : 'link', available: true } }])),
        differs: [{ item: 'קפה', packs: { super_hist: '200 ג׳', rami_levy: '100 ג׳', shufersal: '200 ג׳' } }], review: [{ item: 'לחם', site: 'rami_levy', reason: 'כמה מוצרים מתאימים' }], missing: [], substituted: [], items: [] },
      super_hist_cart: this.sh });
  }
  async cart(_j: string, s: SiteId): Promise<CartResult> {
    if (s !== 'super_hist') return { kind: 'links', site: s, urls: [s === 'rami_levy' ? 'https://www.rami-levy.co.il/he/basket?items=1,1' : 'https://www.shufersal.co.il/online/he/affiliate?items=P_1%3A1%3Atrue'], notInLink: [], note: '', itemsInLink: this.u.length };
    this.ap = { id: 'ccmock00000000000a', shortId: 'mock', title: 'Command Center מבקש לבצע', why: `🛒 ${MOCK_MARK} · מילוי עגלה בסופר החברתי`, expiresAt: new Date(Date.now() + 900e3).toISOString(),
      state: 'pending', kind: 'cc', source: 'cc', webDecision: true, choices: ['once', 'deny'], nonce: 'mock' } as Approval;
    this.sh = { status: 'pending_approval', headline: 'דוגמה', changes: this.u.length, cart_url: 'https://super-hist.co.il/index.php?route=checkout/cart' };
    return { kind: 'approval', status: 'pending_approval', approvalId: this.ap.id, approval: this.ap, created: true, headline: 'דוגמה', expectedTotal: null, changes: this.u.length, skipped: [], cartUrl: null };
  }
  async approval() { return this.ap!; }
  async decide(_id: string, d: 'approve' | 'deny') { this.ap = { ...this.ap!, state: d === 'approve' ? 'approved' : 'denied', ccStatus: d === 'approve' ? 'executed' : 'denied', webDecision: false } as Approval; return this.ap; }
}
