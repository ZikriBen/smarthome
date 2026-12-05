/** EXAMPLE DATA ONLY (shared by the in-browser mock and the dev mock server). No real Hermes, Telegram or bank traffic. */
import type { Approval, Conversation, Message, OtpStatus } from './types';

export type ChatScenario = 'default' | 'empty' | 'approval' | 'otp' | 'offline' | 'reconnecting' | 'error' | 'telegram';

export const ago = (m: number) => new Date(Date.now() - m * 60_000).toISOString();
export const inMin = (m: number) => new Date(Date.now() + m * 60_000).toISOString();

export const convs = (): Conversation[] => [
  { id: 'c1', title: 'Jellyfin לא עולה', updatedAt: ago(1), preview: 'ממתין לקוד SMS מבנק הפועלים', pending: 1, source: 'web' },
  { id: 'c2', title: 'עגלה ברמי לוי מהרשימה', updatedAt: ago(60 * 20), preview: 'העגלה מוכנה: 13 פריטים, ₪287.40', source: 'web' },
  { id: 'tg', title: 'טלגרם · השיחה הראשית', updatedAt: ago(35), preview: 'קריאה בלבד: ממשיכים בטלגרם', source: 'telegram', readOnly: true },
  { id: 'c3', title: 'דוח הוצאות ספטמבר', updatedAt: ago(60 * 24 * 4), preview: 'סה״כ ₪14,230 · 3 חריגות', source: 'web' },
  { id: 'cr', title: 'סיכום בוקר יומי', updatedAt: ago(60 * 15), preview: 'סיכום יומי · 07:30', source: 'cron', readOnly: true },
];

const approvalDone = (): Approval => ({
  id: 'a3f9c1d07e2b4a55aa', shortId: 'a3f9', title: 'הפעלה מחדש של Jellyfin', command: 'docker restart jellyfin', target: 'jellyfin',
  why: 'הקונטיינר תקוע ב-restart loop מאז 15:02', impact: 'ניגון פעיל ייעצר לכ-30 שניות', expiresAt: inMin(10),
  state: 'approved', decidedVia: 'telegram-button', decidedBy: 'בן', decidedAt: ago(3),
});
export const approvalPending = (): Approval => ({
  id: 'b81e44f0c9a2d7310b', shortId: 'b81e', title: 'ניקוי מטמון transcodes של Jellyfin', command: 'rm -rf /config/cache/transcodes/*', target: 'jellyfin',
  why: 'הדיסק מלא ב-91% והשגיאה היא No space left on device', impact: 'משחרר כ-38 GiB. אין מחיקה של מדיה', expiresAt: inMin(12), state: 'pending',
});
const otpPending = (): OtpStatus => ({ id: 'o1', site: 'hapoalim', siteLabel: 'בנק הפועלים', requestedAt: ago(0.4), expiresAt: inMin(2.6), state: 'pending' });
const otpReceived = (): OtpStatus => ({ id: 'o0', site: 'super_hist', siteLabel: 'סופר-היסט', requestedAt: ago(39), expiresAt: ago(29), state: 'used', at: ago(38) });

const md1 = `בדקתי. הקונטיינר \`jellyfin\` נמצא ב-**restart loop**: 7 הפעלות מחדש ב-24 השעות האחרונות. בלוג מופיעה השגיאה:

\`\`\`log
[ERR] Main: Error while starting server
System.IO.IOException: No space left on device : '/config/cache/transcodes'
\`\`\`

הדיסק \`/\` מלא ב-91% (423/465 GiB). מה אני מציע:
1. לנקות את \`/config/cache/transcodes\` (כ-38 GiB)
2. להפעיל מחדש את Jellyfin

שני הצעדים דורשים את האישור שלך.`;

export function conversation(s: ChatScenario): Message[] {
  const base: Message[] = [
    { id: 'm1', role: 'user', createdAt: ago(9), status: 'done', parts: [{ kind: 'text', md: 'Jellyfin לא עולה מהבוקר. תבדוק מה קורה ותפעיל מחדש אם צריך' }] },
    { id: 'm2', role: 'assistant', createdAt: ago(8), status: 'done', activity: {
        startedAt: ago(8.2), endedAt: ago(8.2 - 7.4 / 60), steps: [
        { id: 'm2r1', kind: 'reasoning', title: 'בודק למה Jellyfin לא עולה', detail: 'קודם מצב הקונטיינר, אחר כך המוניטור והלוגים.', state: 'succeeded', startedAt: ago(8.2), durationMs: 900 },
        { id: 'm2k1', kind: 'tool', title: 'בודק את הקונטיינר', tool: 'cc.docker_containers', args: 'name="jellyfin"', state: 'succeeded', startedAt: ago(8.18), durationMs: 1100, detail: 'restarting · 7 הפעלות ב-24 שע׳' },
        { id: 'm2k2', kind: 'tool', title: 'מוניטורים ב-Uptime Kuma', tool: 'cc.uptime_kuma_status', state: 'succeeded', startedAt: ago(8.16), durationMs: 700 },
        { id: 'm2k3', kind: 'tool', title: 'קורא לוגים', tool: 'cc.docker_logs', args: 'container="jellyfin", tail=200', state: 'succeeded', startedAt: ago(8.14), durationMs: 1500, detail: 'No space left on device' },
        { id: 'm2k4', kind: 'tool', title: 'מבקש ניקוי מטמון', tool: 'cc.jellyfin_cache_clear', state: 'succeeded', startedAt: ago(8.1), durationMs: 400, approvalId: 'b81e44f0c9a2d7310b' }] },
      parts: [
      { kind: 'text', md: md1 },
      { kind: 'approval', approval: approvalDone() },
      { kind: 'approval', approval: approvalPending() }] },
  ];
  if (s === 'approval') return base;
  const tail: Message[] = [
    { id: 'm3', role: 'user', createdAt: ago(2), status: 'done', parts: [{ kind: 'text', md: 'ובינתיים תוריד לי את דוח ההוצאות של ספטמבר מהפועלים' }] },
    { id: 'm4', role: 'assistant', createdAt: ago(1), status: 'streaming', activity: { startedAt: ago(1), steps: [
        { id: 'm4r1', kind: 'reasoning', title: 'מוריד דוח חודשי מהפועלים', state: 'succeeded', startedAt: ago(1), durationMs: 1200 },
        { id: 'm4k1', kind: 'tool', title: 'הפועלים · דוח חודשי', tool: 'cc.hapoalim_run', args: 'month="2026-09", profile="ben"', state: 'running', startedAt: ago(0.95) }] }, parts: [
      { kind: 'text', md: 'מתחבר לבנק הפועלים עם הפרופיל השמור. הבנק שולח SMS עם קוד, וה-relay בטלגרם מעביר אותו אוטומטית. ממשיך ברגע שהקוד מגיע' },
      { kind: 'otp', otp: otpPending() }] },
  ];
  if (s === 'otp') return [
    { id: 'm0', role: 'assistant', createdAt: ago(40), status: 'done', parts: [{ kind: 'text', md: 'התחברתי לסופר-היסט. העגלה מוכנה לבדיקה.' }, { kind: 'otp', otp: otpReceived() }] },
    ...tail];
  if (s === 'error') return [...base.slice(0, 1), { id: 'm2e', role: 'assistant', createdAt: ago(8), status: 'error', error: 'בבא בוט לא הגיב תוך 60 שניות (gateway timeout)', activity: { startedAt: ago(8.1), endedAt: ago(7.1), steps: [
      { id: 'm2ek1', kind: 'tool', title: 'בודק את הקונטיינרים', tool: 'cc.docker_containers', args: 'all=true', state: 'failed', startedAt: ago(8.1), durationMs: 60000, error: 'אין תשובה מ-Command Center אחרי 60 שנ׳ (timeout)' }] }, parts: [] }];
  return [...base, ...tail];
}

/** Read-only Telegram history as it would come from GET /api/sessions/{id}/messages (source=telegram). */
export function telegramThread(): Message[] {
  return [
    { id: 't1', role: 'user', createdAt: ago(52), status: 'done', parts: [{ kind: 'text', md: 'מה מזג האוויר מחר בתל אביב?' }] },
    { id: 't2', role: 'assistant', createdAt: ago(51), status: 'done', parts: [{ kind: 'text', md: 'מחר בתל אביב: **27°/21°**, בהיר, לחות 65%. אין צפי לגשם.' }] },
    { id: 't3', role: 'user', createdAt: ago(36), status: 'done', parts: [{ kind: 'text', md: 'תזכיר לי ביום ראשון ב-8 לשלם ארנונה' }] },
    { id: 't4', role: 'assistant', createdAt: ago(35), status: 'done', parts: [{ kind: 'tools', tools: [{ id: 'tt', name: 'cron.create', label: 'תזכורת נוצרה', state: 'done' }] }, { kind: 'text', md: 'קבעתי: יום ראשון 26.10 ב-`08:00`, "לשלם ארנונה".' }] },
  ];
}


export const REPLY = 'השרת **תקין ברובו**: מעבד 14%, זיכרון 46%, דיסק 58%. כל 14 המוניטורים ב-Uptime Kuma ירוקים, וה-doctor האחרון (`hermes doctor`) עבר בלי אזהרות.';
export const REPLY_TOOL = { id: 'tx', name: 'cc.health', label: 'Command Center · health', state: 'running' as const };
