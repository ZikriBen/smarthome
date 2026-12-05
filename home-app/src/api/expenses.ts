/** הוצאות (expenses) data layer: CC 0021 contract v1.2 (/workspace/ilui-expenses/CONTRACT.md, sha f91da534…a4ea), read-only (Ben 07:23).
 *  Live kit: exactly 4 GETs through the kit (/api/v1/expenses/{summary,month,transactions,status}); the kit adds the callback token.
 *  Responses stay in memory only: never localStorage/sessionStorage, the URL, the chat stream or the model context.
 *  Fetch new documents + web OTP (contract §5) are NEXT (0022/0023): this file has NO call to /expenses/fetch, /fetch-status or /otp. */
import { api, ApiError } from './client';
import { isLive } from '../mode';
import { markExample } from '../example';
export { ApiError };   // tests: isExpensesOff() on a kit 404

export type Coverage = 'complete' | 'to_date' | 'partial' | 'open' | 'upcoming' | 'none';
export type Source = 'checking' | 'credit';
export interface MonthEntry {
  month: string; total: number; checking: number; credit: number; cardNotItemized: number; income: number;
  transfersExcluded: number; settlementsExcluded: number; transactions: number; nonIls: number;
  pending: { count: number; ils: number }; coverage: { checking: Coverage; credit: Coverage }; upcoming: boolean;
  /** true when neither source has data: the UI must not show ₪0 */
  noData: boolean;
}
export interface Account { id: string | null; label: string; source: Source; cards: { id: string; label: string }[] }
export interface Summary {
  generatedAt: string; currentMonth: string; calMonth: 'charge' | 'purchase'; months: MonthEntry[]; upcoming: MonthEntry[];
  avg6: number | null; avgMonths: number; unmatchedGroups: number; futureGroups: number; accounts: Account[];
}
export interface MonthDetail extends MonthEntry {
  deltaPrevPct: number | null; deltaAvg6Pct: number | null; byAccount: { id: string; label: string; total: number }[];
  categories: { available: boolean; items: { name: string; total: number; count: number }[] }; merchantsHidden: boolean;
}
export type TxKind = 'spend' | 'refund' | 'income' | 'transfer' | 'card_settlement_matched' | 'card_settlement_unmatched' | 'card_not_itemized' | 'pending';
export interface Tx {
  id: string; date: string; month: string; source: Source; merchant: string | null; category: string | null; amount: number; direction: 'in' | 'out';
  kind: TxKind; pending: boolean; accountLabel: string; cardLabel: string | null; installment: { n: number; of: number } | null;
  excluded: boolean; currency: string | null; chargeDate: string | null;
}
export interface TxPage { month: string; source: 'all' | Source; total: number; merchantsHidden: boolean; nextCursor: string | null; items: Tx[] }
export type FetchStatus = 'ok' | 'error' | 'running' | null;
export interface AccountStatus {
  id: string | null; label: string; source: Source; lastFetchAt: string | null; lastFetchStatus: FetchStatus; documents: number; files: number;
  months: [string, string] | null; missingMonths: string[]; coverageCurrent: Coverage | null;
}
export interface Status { accounts: AccountStatus[]; currentMonth: string; upcomingBillingMonths: string[]; showMerchants: boolean; calMonth: 'charge' | 'purchase' }

const YM = /^20\d{2}-(0[1-9]|1[0-2])$/;
const COV = new Set<Coverage>(['complete', 'to_date', 'partial', 'open', 'upcoming', 'none']);
const KINDS = new Set<TxKind>(['spend', 'refund', 'income', 'transfer', 'card_settlement_matched', 'card_settlement_unmatched', 'card_not_itemized', 'pending']);
const n = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? Math.round(v * 100) / 100 : 0;
const int = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? Math.max(0, Math.round(v)) : 0;
const s = (v: unknown, max = 60) => typeof v === 'string' ? v.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, max) : '';
const cov = (v: unknown): Coverage => COV.has(v as Coverage) ? v as Coverage : 'none';
const ym = (v: unknown) => typeof v === 'string' && YM.test(v) ? v : '';
/** Defence in depth: any 4+ digit run in a label / merchant / category is masked (no card / account numbers on screen).
 *  Any Unicode decimal digit counts (\p{Nd}: Arabic-Indic, fullwidth, … too), and masking runs BEFORE the 40-char cut (a cut can not leave a partial number). */
export const maskDigits = (t: string) => t.replace(/\p{Nd}{4,}/gu, '…');
const ms = (v: unknown, max: number) => s(typeof v === 'string' ? maskDigits(v) : v, max);
/** account_label ONLY (CC 0021.1 rule, עילוי): exactly one trailing 4-digit group, after a word and whitespace (\s+, shown as one space), survives
 *  ("כאל 0000" = a card's last 4 from the labels file on the NUC). Anything else is masked as above: 5+ digits, two groups, digits glued to letters, a leading number. */
export const accountLabelText = (v: unknown) => {
  const t = s(v, 400); const m = /^(\P{Nd}*\S) ([0-9]{4})$/u.exec(t);   // s() already collapsed any whitespace run to one space
  return m && !/\p{Nd}/u.test(m[1]) && t.length <= 40 ? t : ms(v, 40);
};
const label = (v: unknown, fb: string) => ms(v, 40) || fb;
/** Fallback labels, used ONLY when CC sends no account_label (CC's label always wins; nothing else in the live path renames an account).
 *  Neutral on purpose: never a numbered default and never real card digits (those come only from CC). */
export const DEFAULT_LABELS: Record<string, string> = { 'hapoalim-1': 'עו״ש' };
const accLabel = (v: unknown, id: unknown, fb: string) => accountLabelText(v) || ((typeof id === 'string' && (DEFAULT_LABELS[id] || (/^cal(-|$)/.test(id) ? 'כאל' : ''))) || fb);
const obj = (v: unknown): Record<string, any> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, any> : {};

export class ContractError extends Error {}

export function normalizeEntry(raw: unknown): MonthEntry | null {
  const e = obj(raw); const month = ym(e.month); if (!month) return null;
  const bs = obj(e.by_source), c = obj(e.coverage), p = obj(e.pending);
  const coverage = { checking: cov(c.checking), credit: cov(c.credit) };
  return { month, total: n(e.total_ils), checking: n(bs.checking), credit: n(bs.credit), cardNotItemized: n(e.card_not_itemized), income: n(e.income),
    transfersExcluded: n(e.transfers_excluded), settlementsExcluded: n(e.settlements_excluded), transactions: int(e.transactions), nonIls: int(e.non_ils_count),
    pending: { count: int(p.count), ils: n(p.ils) }, coverage, upcoming: e.upcoming === true,
    noData: coverage.checking === 'none' && (coverage.credit === 'none' || coverage.credit === 'upcoming') && !int(e.transactions) };
}
function normalizeAccount(raw: unknown): Account | null {
  const a = obj(raw); const source = a.source === 'credit' ? 'credit' : a.source === 'checking' ? 'checking' : null; if (!source) return null;
  return { id: typeof a.account_id === 'string' ? s(a.account_id, 40) : null, label: accLabel(a.account_label, a.account_id, source === 'checking' ? 'עו״ש' : 'כאל'), source,
    cards: Array.isArray(a.cards) ? a.cards.map(obj).filter(c => typeof c.card_id === 'string').map(c => ({ id: s(c.card_id, 60), label: label(c.card_label, 'כרטיס') })) : [] };
}
export function normalizeSummary(raw: unknown): Summary {
  const j = obj(raw);
  if (!Array.isArray(j.months)) throw new ContractError('summary: months missing');
  const months = j.months.map(normalizeEntry).filter((x): x is MonthEntry => !!x && !x.upcoming).sort((a, b) => a.month.localeCompare(b.month));
  const current = ym(j.current_month) || (months.length ? months[months.length - 1].month : '');
  // upcoming billing months live OUTSIDE the series (contract §0): anything after the current month goes here, never into the bars/avg
  const upcoming = (Array.isArray(j.upcoming) ? j.upcoming : []).map(normalizeEntry).filter((x): x is MonthEntry => !!x).map(x => ({ ...x, upcoming: true }))
    .concat(months.filter(m => current && m.month > current).map(x => ({ ...x, upcoming: true })));
  const dc = obj(j.double_count);
  return { generatedAt: s(j.generated_at, 40), currentMonth: current, calMonth: j.cal_month === 'purchase' ? 'purchase' : 'charge',
    months: months.filter(m => !current || m.month <= current), upcoming,
    avg6: typeof j.avg_6m_total_ils === 'number' && Number.isFinite(j.avg_6m_total_ils) ? n(j.avg_6m_total_ils) : null, avgMonths: int(j.avg_months),
    unmatchedGroups: int(dc.unmatched_groups), futureGroups: int(dc.future_groups),
    accounts: (Array.isArray(j.accounts) ? j.accounts : []).map(normalizeAccount).filter((x): x is Account => !!x) };
}
export function normalizeMonth(raw: unknown): MonthDetail {
  const j = obj(raw); const e = normalizeEntry(j); if (!e) throw new ContractError('month: bad month');
  const cats = obj(j.categories);
  const pct = (v: unknown) => typeof v === 'number' && Number.isFinite(v) ? Math.round(v * 10) / 10 : null;
  return { ...e, deltaPrevPct: pct(j.delta_prev_pct), deltaAvg6Pct: pct(j.delta_avg6_pct),
    byAccount: (Array.isArray(j.by_account) ? j.by_account : []).map(obj).map(a => ({ id: s(a.account_id, 40), label: accLabel(a.account_label, a.account_id, 'חשבון'), total: n(a.total_ils) })),
    categories: { available: cats.available === true, items: (Array.isArray(cats.items) ? cats.items : []).map(obj).map(c => ({ name: label(c.name, 'ללא קטגוריה'), total: n(c.total_ils), count: int(c.count) })) },
    merchantsHidden: j.merchants_hidden === true };
}
export function normalizeTx(raw: unknown, hidden = false): Tx | null {
  const t = obj(raw); const date = typeof t.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(t.date) ? t.date : ''; if (!date || typeof t.id !== 'string') return null;
  const source = t.source === 'credit' ? 'credit' : 'checking';
  const kind: TxKind = KINDS.has(t.kind) ? t.kind : 'spend';
  const inst = obj(t.installment);
  return { id: s(t.id, 40), date, month: ym(t.month) || date.slice(0, 7), source, merchant: hidden ? null : (label(t.merchant, '') || null), category: s(t.category, 40) || null,
    amount: Math.abs(n(t.amount)), direction: t.direction === 'in' ? 'in' : 'out', kind, pending: t.status === 'pending' || kind === 'pending',
    accountLabel: accLabel(t.account_label, t.account_id, source === 'checking' ? 'עו״ש' : 'אשראי'), cardLabel: source === 'credit' ? (label(t.card_label, '') || null) : null,
    installment: int(inst.n) && int(inst.of) ? { n: int(inst.n), of: int(inst.of) } : null,
    excluded: t.excluded_from_total === true, currency: typeof t.currency === 'string' && t.currency !== 'ILS' ? s(t.currency, 3).toUpperCase() : null,
    chargeDate: typeof t.charge_date === 'string' ? s(t.charge_date, 10) : null };
}
export function normalizeTxPage(raw: unknown): TxPage {
  const j = obj(raw); if (!Array.isArray(j.items)) throw new ContractError('transactions: items missing');
  const hidden = j.merchants_hidden === true;
  return { month: ym(j.month), source: j.source === 'checking' || j.source === 'credit' ? j.source : 'all', total: int(j.total), merchantsHidden: hidden,
    nextCursor: typeof j.next_cursor === 'string' && /^o\d{1,6}$/.test(j.next_cursor) ? j.next_cursor : null,
    items: j.items.map(x => normalizeTx(x, hidden)).filter((x): x is Tx => !!x) };
}
export function normalizeStatus(raw: unknown): Status {
  const j = obj(raw); if (!Array.isArray(j.accounts)) throw new ContractError('status: accounts missing');
  const st = obj(j.settings);
  return { currentMonth: ym(j.current_month), upcomingBillingMonths: (Array.isArray(j.upcoming_billing_months) ? j.upcoming_billing_months : []).map(ym).filter(Boolean),
    showMerchants: st.show_merchants !== false, calMonth: st.cal_month === 'purchase' ? 'purchase' : 'charge',
    accounts: j.accounts.map(obj).map(a => { const source: Source = a.source === 'credit' ? 'credit' : 'checking';
      const m = Array.isArray(a.months) && a.months.length === 2 && ym(a.months[0]) && ym(a.months[1]) ? [a.months[0], a.months[1]] as [string, string] : null;
      return { id: typeof a.account_id === 'string' ? s(a.account_id, 40) : null, label: accLabel(a.account_label, a.account_id, source === 'checking' ? 'עו״ש' : 'אשראי'), source,
        lastFetchAt: typeof a.last_fetch_at === 'string' && !isNaN(Date.parse(a.last_fetch_at)) ? a.last_fetch_at : null,
        lastFetchStatus: (['ok', 'error', 'running'] as const).includes(a.last_fetch_status) ? a.last_fetch_status : null,
        documents: int(a.documents_count), files: int(a.files_count), months: m, missingMonths: (Array.isArray(a.missing_months) ? a.missing_months : []).map(ym).filter(Boolean),
        coverageCurrent: a.coverage_current_month ? cov(a.coverage_current_month) : null }; }) };
}

/** What the screen shows for a transaction's name: the merchant, else (show_merchants off / none) the category, else a neutral word. */
export const txName = (t: Tx) => t.merchant || t.category || (t.source === 'credit' ? 'עסקה בכרטיס' : 'תנועה בעו״ש');

// ------------------------------------------------------------------ formatting
const ILS = new Intl.NumberFormat('he-IL', { style: 'currency', currency: 'ILS', maximumFractionDigits: 0 });
const ILS2 = new Intl.NumberFormat('he-IL', { style: 'currency', currency: 'ILS', minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const ils = (v: number, cents = false) => (cents ? ILS2 : ILS).format(v);
export const ilsShort = (v: number) => v >= 10000 ? `₪${Math.round(v / 1000)}K` : v >= 1000 ? `₪${(Math.round(v / 100) / 10).toString()}K` : `₪${Math.round(v)}`;
const MONTHS = ['ינואר', 'פברואר', 'מרץ', 'אפריל', 'מאי', 'יוני', 'יולי', 'אוגוסט', 'ספטמבר', 'אוקטובר', 'נובמבר', 'דצמבר'];
const MSHORT = ['ינו׳', 'פבר׳', 'מרץ', 'אפר׳', 'מאי', 'יוני', 'יולי', 'אוג׳', 'ספט׳', 'אוק׳', 'נוב׳', 'דצמ׳'];
export const monthName = (m: string) => m ? `${MONTHS[+m.slice(5, 7) - 1]} ${m.slice(0, 4)}` : '';
export const monthShort = (m: string) => m ? MSHORT[+m.slice(5, 7) - 1] : '';
export const dayLabel = (d: string) => `${+d.slice(8, 10)} ב${MONTHS[+d.slice(5, 7) - 1]}`;
export const COVERAGE_WORD: Record<Coverage, string> = { complete: 'מלא', to_date: 'עד היום', partial: 'חלקי', open: 'הדוח עוד פתוח', upcoming: 'חיוב עתידי', none: 'אין נתונים' };
export const KIND_WORD: Partial<Record<TxKind, string>> = { refund: 'החזר', income: 'הכנסה', transfer: 'העברה לחיסכון', card_settlement_matched: 'תשלום כרטיס', card_settlement_unmatched: 'תשלום כרטיס',
  card_not_itemized: 'כרטיס לא מפורט', pending: 'ממתין' };

// ------------------------------------------------------------------ sources
export interface ExpensesSource {
  readonly isExample: boolean;
  summary(months?: number): Promise<Summary>;
  month(m: string): Promise<MonthDetail>;
  transactions(m: string, source: 'all' | Source, cursor?: string | null): Promise<TxPage>;
  status(): Promise<Status>;
}
export const PAGE = 50;
/** GET through the kit. Kit problems carry `code`; CC's own errors (passed through) carry `error` (bad_request | expenses_disabled | archive_unavailable). */
async function get(path: string): Promise<unknown> {
  let r: Response;
  try { r = await fetch('/api/v1' + path, { method: 'GET', credentials: 'same-origin', cache: 'no-store', headers: { accept: 'application/json' } }); }
  catch { throw new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network' }); }
  const body = (r.headers.get('content-type') ?? '').includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) {
    const code = body && typeof body.code === 'string' ? body.code : body && typeof body.error === 'string' ? body.error : `http_${r.status}`;
    throw new ApiError({ title: code, status: r.status, code: s(code, 40) });
  }
  return body;
}
/** The live kit: GET only, exact paths, only whitelisted query keys. */
export class HttpExpenses implements ExpensesSource {
  readonly isExample = false;
  async summary(months = 12) { return normalizeSummary(await get(`/expenses/summary?months=${Math.max(1, Math.min(24, months | 0))}`)); }
  async month(m: string) { if (!YM.test(m)) throw new ContractError('bad month'); return normalizeMonth(await get(`/expenses/month?month=${m}`)); }
  async transactions(m: string, source: 'all' | Source, cursor?: string | null) {
    if (!YM.test(m)) throw new ContractError('bad month');
    const q = new URLSearchParams({ month: m, source, limit: String(PAGE) }); if (cursor && /^o\d{1,6}$/.test(cursor)) q.set('cursor', cursor);
    return normalizeTxPage(await get(`/expenses/transactions?${q}`));
  }
  async status() { return normalizeStatus(await get('/expenses/status')); }
}
let MOCK: any = null;
/** Design build only: CLEARLY FAKE example data (round numbers, "…לדוגמה"). The screen shows the "נתוני דוגמה" banner with it.
 *  scenario: ok | loading | error | empty | merchants_off | disabled | archive */
export class MockExpenses implements ExpensesSource {
  readonly exampleData = (markExample(), true);   // nomock backstop: example data -> the "נתוני דוגמה" banner
  readonly isExample = true;
  constructor(private scenario = 'ok', private delay = 250) {}
  private async wait<T>(f: () => T): Promise<T> {
    if (this.scenario === 'loading') return new Promise<T>(() => {});
    MOCK = MOCK ?? (await import('./expenses-mock')).default;   // own chunk: the example data is never part of the live code path
    await new Promise(r => setTimeout(r, this.delay));
    if (this.scenario === 'error') throw new ApiError({ title: 'מרכז הבקרה לא זמין', status: 502, code: 'cc_unreachable' });
    if (this.scenario === 'disabled') throw new ApiError({ title: 'expenses_disabled', status: 503, code: 'expenses_disabled' });
    if (this.scenario === 'archive') throw new ApiError({ title: 'archive_unavailable', status: 503, code: 'archive_unavailable' });
    return f();
  }
  private empty = () => this.scenario === 'empty';
  summary() { return this.wait(() => { const j = structuredClone((MOCK as any).summary); j.generated_at = new Date(Date.now() - 120000).toISOString();
    if (this.empty()) { j.months = j.months.map((e: any) => ({ ...e, total_ils: 0, by_source: { checking: 0, credit: 0 }, card_not_itemized: 0, income: 0, transfers_excluded: 0, settlements_excluded: 0, transactions: 0, pending: { count: 0, ils: 0 }, coverage: { checking: 'none', credit: 'none' } })); j.upcoming = []; j.avg_6m_total_ils = null; j.avg_months = 0; }
    return normalizeSummary(j); }); }
  month(m: string) { return this.wait(() => { const d = (MOCK as any).months[m];
    if (!d || this.empty()) return normalizeMonth({ month: m, total_ils: 0, by_source: { checking: 0, credit: 0 }, coverage: { checking: 'none', credit: 'none' }, transactions: 0 });
    return normalizeMonth(this.scenario === 'merchants_off' ? { ...d, merchants_hidden: true, top_merchants: [] } : d); }); }
  transactions(m: string, source: 'all' | Source, cursor?: string | null) { return this.wait(() => {
    const all: any[] = this.empty() ? [] : ((MOCK as any).transactions[m] ?? ((MOCK as any).months[m]?.total_ils ? [
      { id: 'tx_00000000000000a1', date: `${m}-20`, source: 'credit', merchant: 'סופר לדוגמה', category: 'מזון וצריכה', amount: 500, direction: 'out', kind: 'spend', status: 'completed', account_label: 'כאל', card_label: 'כרטיס 1', excluded_from_total: false },
      { id: 'tx_00000000000000a2', date: `${m}-10`, source: 'checking', merchant: 'חשמל לדוגמה', category: 'עו״ש — כללי', amount: 300, direction: 'out', kind: 'spend', status: 'completed', account_label: 'עו״ש', excluded_from_total: false }] : []));
    const rows = all.filter(t => source === 'all' || t.source === source).map(t => this.scenario === 'merchants_off' ? { ...t, merchant: null } : t);
    const off = cursor ? +cursor.slice(1) : 0, limit = 10;   // small pages in the mock so "טען עוד" is visible
    return normalizeTxPage({ month: m, source, total: rows.length, merchants_hidden: this.scenario === 'merchants_off', next_cursor: off + limit < rows.length ? `o${off + limit}` : null, items: rows.slice(off, off + limit) }); }); }
  status() { return this.wait(() => { const j = structuredClone((MOCK as any).status); if (this.scenario === 'merchants_off') j.settings.show_merchants = false;
    if (this.empty()) j.accounts = [{ account_id: null, account_label: 'עו״ש', source: 'checking', last_fetch_at: null, last_fetch_status: null, documents_count: 0, files_count: 0, months: null, missing_months: [], coverage_current_month: 'none' }];
    return normalizeStatus(j); }); }
}

/** §7.3: neutral label of the 3rd chart segment (and the separate figure). */
export const CNI_LABEL = 'חיובי כרטיס לא מפורטים';
/** Chart segments for one month: checking, credit, and card_not_itemized ONLY when > 0. They add up to total_ils (§7.3). */
export function sourceSegments(m: { checking: number; credit: number; cardNotItemized: number }): { k: 'chk' | 'cre' | 'cni'; label: string; v: number }[] {
  const seg: { k: 'chk' | 'cre' | 'cni'; label: string; v: number }[] = [{ k: 'chk', label: 'עו״ש', v: m.checking }, { k: 'cre', label: 'אשראי', v: m.credit }];
  if (m.cardNotItemized > 0) seg.push({ k: 'cni', label: CNI_LABEL, v: m.cardNotItemized });
  return seg;
}

/** HINT only (contract §7.2): may the tab be shown? Live kit: the kit's /health features.expenses (KIT_EXPENSES=1 + access cookie + CC);
 *  no CC call. The TRUTH is GET /expenses/status (see isExpensesOff). Design build: on unless ?expenses=0. Cached for the page's lifetime. */
let enabledP: Promise<boolean> | null = null;
export function expensesEnabled(): Promise<boolean> {
  const q = new URLSearchParams(location.search);
  if (!isLive()) return Promise.resolve(q.get('expenses') !== '0');
  return enabledP ??= api<{ features?: { expenses?: boolean } }>('/health').then(h => h?.features?.expenses === true, () => { enabledP = null; return false; });
}

/** Contract §7.1/§7.2: kit 404 (flag off) and CC 503 expenses_disabled mean the same thing: OFF, show the tab as "בקרוב".
 *  503 archive_unavailable is ON without data (error state). Anything else is an error, not "off". */
export function isExpensesOff(e: unknown): boolean {
  return e instanceof ApiError && (e.code === 'expenses_disabled' || e.status === 404);
}

/** Problem → Hebrew for the error state. Never shows a token or a raw body. */
export function errorText(e: unknown): { title: string; detail: string; retry: boolean } {
  const code = e instanceof ApiError ? e.code : e instanceof ContractError ? 'contract' : 'unknown';
  const status = e instanceof ApiError ? e.status : 0;
  if (code === 'network') return { title: 'אין חיבור לשרת הבית', detail: 'בדוק את החיבור לאינטרנט ונסה שוב.', retry: true };
  if (code === 'expenses_disabled') return { title: 'מסך ההוצאות כבוי', detail: 'ההוצאות כבויות במרכז הבקרה (expenses.json).', retry: false };
  if (code === 'archive_unavailable') return { title: 'הארכיון לא זמין', detail: 'מרכז הבקרה לא מוצא את ארכיון הבנק והכרטיסים.', retry: true };
  if (code === 'cc_unreachable') return { title: 'מרכז הבקרה לא זמין', detail: 'לא קיבלתי תשובה תוך 15 שניות. נסה שוב בעוד רגע.', retry: true };
  if (code === 'cc_auth') return { title: 'מרכז הבקרה דחה את הקריאה', detail: 'ההרשאה בין הקיט למרכז הבקרה לא מוגדרת (צריך את 0021).', retry: false };
  if (code === 'unauthenticated') return { title: 'צריך לפתוח את קישור הגישה', detail: 'העוגייה של הקיט פגה או חסרה.', retry: false };
  if (code === 'contract') return { title: 'תשובה לא צפויה ממרכז הבקרה', detail: 'מבנה הנתונים לא תואם את החוזה.', retry: true };
  return { title: 'לא הצלחתי לטעון את ההוצאות', detail: status ? `שגיאה ${status}` : 'נסה שוב.', retry: true };
}

/** "שאל את בבא בוט": opens chat with a question in the composer; nothing is sent until Ben presses send.
 *  Only the screen context (month, filter) goes in, NOT the numbers: בבא בוט reads the archive with its own tools. */
export function askBabotText(month: string, source: 'all' | Source) {
  const src = source === 'checking' ? ' (רק עו״ש)' : source === 'credit' ? ' (רק כרטיסי אשראי)' : '';
  return `לגבי ההוצאות של ${monthName(month)}${src}, ממסך ההוצאות: `;
}
export function askBabot(month: string, source: 'all' | Source) {
  try { sessionStorage.setItem('hk.chat.prefill', askBabotText(month, source)); } catch { /* */ }
  location.hash = 'chat'; dispatchEvent(new CustomEvent('hermes:prefill'));
}
