/** EXAMPLE DATA ONLY (dev server / harness build / demo). Never bundled in the production kit build (api/shabbat.ts defaultSource: `if (isLive())`).
 *  Times: Hebcal, Jerusalem, candles 40 min before sunset (UI-PLAN r2 «נתוני דוגמה»). Real values come from עילוי's server (HA jewish_calendar). */
import { ApiError, TemplateConflict, type CheckRes, type ShabbatSource, type TemplateSource, type TemplateState, type Today } from '../api/shabbat';
import { cleanText } from './template.mjs';
import type { Tasks } from './logic.mjs';

export const EX_TASKS = ['לקנות חלות ויין', 'לבשל לשבת', 'לנקות את הבית', 'להדליק פלטה ולמלא מיחם', 'לכוון שעוני שבת', 'לקרוע נייר טואלט', 'להכין נרות', 'מקלחות'];
const at = (hm: string, d = '2026-11-13') => `${d}T${hm}:00+02:00`;
const FRI_ZMANIM = { available: true, kind: 'shabbat' as const, title: 'שבת פרשת תולדות', parasha: 'תולדות', hebrew_range: 'ג׳–ד׳ בכסלו', location: 'ירושלים',
  candle_lighting: at('16:00'), havdalah: at('17:18', '2026-11-14') };
export function exTasks(done: [number, string, string][]): Tasks {
  return { instance: '2026-11-13', rev: 7, announced: false, items: EX_TASKS.map((text, i) => ({ id: 't' + (i + 1), text, checked: done.some(x => x[0] === i) })) };   // r3: no who / when
}
const S3: [number, string, string][] = [[0, 'פלונית', '08:40'], [2, 'בן', '08:55'], [4, 'בן', '09:02']];
const S6: [number, string, string][] = [...S3, [1, 'פלונית', '11:20'], [3, 'בן', '09:12'], [5, 'פלונית', '13:05']];
const S7: [number, string, string][] = [...S6, [6, 'בן', '13:40']];
const S8: [number, string, string][] = [...S7, [7, 'פלונית', '14:15']];
/** demo states: [now (ISO, IL), Today] */
export const EXAMPLES: Record<string, { now: string; today: Today | null; label: string }> = {
  'weekday-pill': { label: 'יום רגיל + שבב חנוכה (7 ימים)', now: '2026-11-30T08:00:00+02:00', today: { hebrew_date: 'כ׳ בכסלו תשפ״ז', zmanim: null, tasks: null,
    events: [{ kind: 'chanukah', title: 'חנוכה', start: '2026-12-04', end: '2026-12-12', note: 'נר ראשון בשישי בערב, 4.12' }, { kind: 'modern', title: 'יום ירושלים (לא מוצג)', start: '2026-12-01' }] } },
  'rc-today': { label: 'ראש חודש היום', now: '2026-11-10T09:00:00+02:00', today: { hebrew_date: null /* → Intl he-u-ca-hebrew fallback */, zmanim: null, tasks: null,
    events: [{ kind: 'rosh_chodesh', title: 'ראש חודש כסלו', start: '2026-11-10', end: '2026-11-11' }] } },
  'friday-morning': { label: 'שישי בבוקר, 3 מתוך 8', now: '2026-11-13T09:05:00+02:00', today: { hebrew_date: 'ג׳ בכסלו תשפ״ז', events: [], zmanim: FRI_ZMANIM, tasks: exTasks(S3) } },
  'near-candles': { label: 'עוד 25 דק׳ להדלקה, 6 מתוך 8', now: '2026-11-13T15:35:00+02:00', today: { hebrew_date: 'ג׳ בכסלו תשפ״ז', events: [], zmanim: FRI_ZMANIM, tasks: exTasks(S6) } },
  'all-done': { label: 'הכל סומן → הרשימה נעלמת', now: '2026-11-13T14:20:00+02:00', today: { hebrew_date: 'ג׳ בכסלו תשפ״ז', events: [], zmanim: FRI_ZMANIM, tasks: exTasks(S8) } },
  'after-candles': { label: 'אחרי ההדלקה → הרשימה נעלמת', now: '2026-11-13T16:10:00+02:00', today: { hebrew_date: 'ג׳ בכסלו תשפ״ז', events: [], zmanim: FRI_ZMANIM, tasks: exTasks(S6) } },
  'celebrate': { label: 'סימון האחרון → «שבת שלום»', now: '2026-11-13T14:20:00+02:00', today: { hebrew_date: 'ג׳ בכסלו תשפ״ז', events: [], zmanim: FRI_ZMANIM, tasks: exTasks(S7) } },
  'offline': { label: 'HA לא זמין בשישי (כרטיס off, המטלות עובדות)', now: '2026-11-13T09:05:00+02:00', today: { hebrew_date: null, events: [], zmanim: { ...FRI_ZMANIM, available: false, candle_lighting: null, havdalah: null }, tasks: exTasks(S3) } },
};
/** in-memory source: the first write that completes the list answers announced_now once (the server's job in real life) */
export function exampleSource(key = new URLSearchParams(typeof location === 'object' ? location.search : '').get('sh') ?? 'friday-morning'): ShabbatSource {
  const ex = EXAMPLES[key] ?? EXAMPLES['friday-morning'];
  let today: Today | null = ex.today && JSON.parse(JSON.stringify(ex.today)); let announced = false, announcedAt = 0;
  return {
    today: async () => { if (!today) throw new Error('example: no data'); return JSON.parse(JSON.stringify(today)); },
    check: async (_inst, id, checked, rev): Promise<CheckRes> => {
      const t = today!.tasks!; if (rev !== t.rev) throw Object.assign(new Error('rev'), { status: 409 });
      t.items = t.items.map(i => i.id !== id ? i : { ...i, checked }); t.rev++;
      if (!checked && announced && Date.now() - announcedAt < 10_000) { announced = false; t.announced = false; }   // CONTRACT v0.1: uncheck within 10 s un-announces
      const all = t.items.every(i => i.checked), now = all && !announced; if (now) { announced = true; announcedAt = Date.now(); t.announced = true; }
      return { tasks: JSON.parse(JSON.stringify(t)), announced_now: now };
    },
  };
}

/** hidur r2: in-memory template for the editor (harness only). ?tpl=conflict → the first save answers 409 template (פלונית added an item meanwhile);
 *  ?tpl=empty → an empty template; ?tpl=offline → every save fails with no connection. */
export function exampleTemplate(mode = new URLSearchParams(typeof location === 'object' ? location.search : '').get('tpl') ?? ''): TemplateSource {
  let st: TemplateState = { rev: 4, items: mode === 'empty' ? [] : EX_TASKS.map((text, i) => ({ id: 't' + (i + 1), text })) };
  let conflictOnce = mode === 'conflict'; let n = 100;
  const copy = (): TemplateState => ({ rev: st.rev, items: st.items.map(i => ({ ...i })) });
  const wait = () => new Promise(r => setTimeout(r, 250));
  return {
    async load() { await wait(); return copy(); },
    async save(baseRev, draft) {
      await wait();
      if (mode === 'offline') throw new ApiError({ title: 'אין חיבור לשרת הבית', status: 0, code: 'network' });
      if (conflictOnce) { conflictOnce = false; st = { rev: st.rev + 1, items: [...st.items, { id: 't_partner1', text: 'להוציא את הזבל' }] }; }
      if (baseRev !== st.rev) throw new TemplateConflict(copy());
      const known = new Set(st.items.map(i => i.id)), seen = new Set<string>();
      const items = draft.map(d => { const text = cleanText(d.text); if (!text || Array.from(text).length > 60 || seen.has(text)) throw new ApiError({ title: 'bad_request', status: 400, code: 'bad_request' }); seen.add(text);
        return { id: d.id && known.has(d.id) ? d.id : 't_new' + (++n), text }; });
      if (items.length > 30) throw new ApiError({ title: 'bad_request', status: 400, code: 'bad_request' });
      st = { rev: st.rev + 1, items }; return copy();
    },
  };
}
