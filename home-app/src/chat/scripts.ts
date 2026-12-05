/**
 * EXAMPLE run scripts for the mocks (browser mock + dev mock proxy). They imitate what the real proxy would emit from
 * Hermes api_server's session stream (see docs/hermes-chat.md §Activity): reasoning summaries, tool start/end with
 * redacted arg summaries and durations, a command-center approval linked to the tool call, then a streamed answer.
 */
export type Op =
  | { t: 'wait'; ms: number }
  | { t: 'reasoning'; id: string; title: string; detail?: string }
  | { t: 'phase'; id: string; title: string; origin?: 'upstream' | 'synthesized' }
  | { t: 'tool'; id: string; title: string; tool: string; args?: string; origin?: 'upstream' | 'synthesized'; note?: string }
  | { t: 'toolEnd'; id: string; status: 'succeeded' | 'failed'; detail?: string; error?: string; approval?: ApprovalSeed }
  | { t: 'text'; md: string; chunk?: 'word' | 'all' }
  | { t: 'fail'; error: string };
export interface ApprovalSeed { title: string; command: string; target: string; why: string; impact: string }

export const AC_PROMPT = 'חם בסלון, תבדוק מה עם המזגן';
const AC_ANSWER = `המזגן בסלון **פועל אבל לא מקרר**: הוא מדווח 27.4° מול יעד 23° כבר שעתיים. לפי מה שמצאתי, קוד \`E5\` במזגני Electra הוא בדרך כלל תקלת תקשורת בין היחידה הפנימית לחיצונית, ואיפוס של בקר ה-IR פותר את זה ברוב המקרים.

מה אני מציע:
1. לאפס את בקר ה-IR של הסלון (לוקח כ-20 שניות)
2. להפעיל שוב קירור ל-23° ולבדוק בעוד 10 דקות

האיפוס דורש את האישור שלך.`;

const JF_ANSWER = 'הקונטיינר `jellyfin` ב-restart loop: ה-health check נכשל 7 פעמים ביממה האחרונה. לפי הדיווחים ברשת זה קורה כשמטמון ה-transcodes מתמלא. כדי להפעיל אותו מחדש אני צריך אישור:';
export const STATUS_ANSWER = 'השרת **תקין ברובו**: מעבד 14%, זיכרון 46%, דיסק 58%. כל 14 המוניטורים ב-Uptime Kuma ירוקים, וה-doctor האחרון (`hermes doctor`) עבר בלי אזהרות.';

import type { Attachment } from './types';
import { fmtSizeIso as fmtSize } from './attachments';

export const SAMPLE_PDF_NAME = 'חשבון-חשמל-ספטמבר-2026.pdf';
export const SAMPLE_IMAGE_NAME = 'ac-display.png';

/** Attachments first: the proxy reads PDFs itself (pdf.read, synthesized) and the model looks at images (vision). */
function attachmentScript(text: string, atts: Attachment[]): Op[] {
  const ops: Op[] = [{ t: 'reasoning', id: 'r0', title: atts.length > 1 ? `קיבלתי ${atts.length} קבצים` : 'קיבלתי קובץ', detail: text ? `הבקשה: ${text}` : 'אין טקסט, רק קבצים. אתאר מה יש בהם.' }, { t: 'wait', ms: 300 }];
  const lines: string[] = [];
  atts.forEach((a, i) => {
    const id = `a${i}`;
    if (a.kind === 'pdf') {
      ops.push({ t: 'tool', id, title: `קורא את ${a.name}`, tool: 'pdf.read', args: `file="${a.name}"${a.pages ? `, pages=1-${a.pages}` : ''}`, origin: 'synthesized', note: 'חולץ בשרת הבית' }, { t: 'wait', ms: 900 },
        { t: 'toolEnd', id, status: 'succeeded', detail: `${a.pages ? `${a.pages} עמ׳ · ` : ''}${fmtSize(a.size)} · טקסט חולץ` });
      lines.push(a.name === SAMPLE_PDF_NAME
        ? `**${a.name}**: חשבון החשמל לספטמבר הוא **₪412.60**, לתשלום עד 15.11. הצריכה עלתה ב-18% לעומת אוגוסט, בעיקר בשעות הערב.`
        : `**${a.name}** (${a.pages ? `${a.pages} עמ׳, ` : ''}${fmtSize(a.size)}): קראתי את הטקסט. זו תשובת דוגמה, בגרסה האמיתית בבא בוט יסכם את התוכן.`);
    } else {
      ops.push({ t: 'tool', id, title: `מסתכל על ${a.name}`, tool: 'vision.describe', args: `file="${a.name}"${a.width ? `, ${a.width}×${a.height}` : ''}`, origin: 'synthesized', note: 'מודל עם ראייה' }, { t: 'wait', ms: 1100 },
        { t: 'toolEnd', id, status: 'succeeded', detail: a.name === SAMPLE_IMAGE_NAME ? 'תצוגת מזגן · 27° · קוד E5' : 'תמונה נותחה' });
      lines.push(a.name === SAMPLE_IMAGE_NAME
        ? `**${a.name}**: רואים את תצוגת המזגן עם **27°** וקוד **E5** מהבהב. זה אותו קוד ש-Home Assistant מדווח.`
        : `**${a.name}**${a.width ? ` (${a.width}×${a.height})` : ''}: זו תשובת דוגמה. בגרסה האמיתית המודל יתאר מה רואים בתמונה.`);
    }
  });
  ops.push({ t: 'reasoning', id: 'r9', title: 'מנסח תשובה' }, { t: 'wait', ms: 300 },
    { t: 'text', md: `${atts.length > 1 ? 'עברתי על הקבצים:' : 'עברתי על הקובץ:'}\n\n${lines.map(l => `- ${l}`).join('\n')}` });
  return ops;
}

export function scriptFor(text: string, atts: Attachment[] = []): Op[] {
  if (atts.length) return attachmentScript(text, atts);
  const t = text.toLowerCase();
  if (/שגיאה|error|timeout/.test(t)) return [
    { t: 'reasoning', id: 'r1', title: 'מבין את הבקשה', detail: 'צריך לבדוק את מצב הקונטיינרים דרך Command Center.' }, { t: 'wait', ms: 500 },
    { t: 'tool', id: 'k1', title: 'בודק את הקונטיינרים', tool: 'cc.docker_containers', args: 'all=true' }, { t: 'wait', ms: 1400 },
    { t: 'toolEnd', id: 'k1', status: 'failed', error: 'אין תשובה מ-Command Center אחרי 60 שנ׳ (timeout)' },
    { t: 'fail', error: 'בבא בוט לא הגיב תוך 60 שניות (gateway timeout)' }];
  if (/מזגן|סלון|חם |^ac\b/.test(t)) return [
    { t: 'reasoning', id: 'r1', title: 'מבין את הבקשה', detail: 'חם בסלון. קודם אבדוק מה המזגן מדווח ל-Home Assistant, ואחר כך אחפש אם זו תקלה מוכרת.' }, { t: 'wait', ms: 400 },
    { t: 'tool', id: 'k1', title: 'קורא את מצב המזגן', tool: 'ha.get_state', args: 'entity_id="climate.living_room"' }, { t: 'wait', ms: 1600 },
    { t: 'toolEnd', id: 'k1', status: 'succeeded', detail: 'קירור · 27.4° · יעד 23° · פועל שעתיים · קוד E5' },
    { t: 'reasoning', id: 'r2', title: 'המזגן פועל אבל לא מקרר, מחפש את קוד התקלה', detail: 'הטמפרטורה לא יורדת למרות שהמזגן פועל. E5 נשמע כמו קוד יצרן.' }, { t: 'wait', ms: 300 },
    { t: 'tool', id: 'k2', title: 'מחפש ברשת', tool: 'web_search', args: 'q="Electra E5 error code", engine=searxng' }, { t: 'wait', ms: 2400 },
    { t: 'toolEnd', id: 'k2', status: 'succeeded', detail: '6 תוצאות · electra.co.il, forums' },
    { t: 'tool', id: 'k3', title: 'מבקש לאפס את בקר ה-IR', tool: 'cc.ac_ir_reset', args: 'device="living_room_ac", token=[REDACTED]' }, { t: 'wait', ms: 900 },
    { t: 'toolEnd', id: 'k3', status: 'succeeded', detail: 'נוצרה בקשת אישור ב-Command Center',
      approval: { title: 'איפוס בקר ה-IR של המזגן בסלון', command: 'ac_ir_controller reset --device living_room_ac', target: 'ac-ir-controller', why: 'המזגן מדווח E5 ולא מקרר כבר שעתיים', impact: 'המזגן ייכבה לכ-20 שניות' } },
    { t: 'reasoning', id: 'r3', title: 'מנסח תשובה' }, { t: 'wait', ms: 500 },
    { t: 'text', md: AC_ANSWER }];
  if (/jellyfin|הפעל מחדש|restart/.test(t)) return [
    { t: 'reasoning', id: 'r1', title: 'בודק למה Jellyfin לא עונה' }, { t: 'wait', ms: 300 },
    { t: 'tool', id: 'k1', title: 'בודק את הקונטיינר', tool: 'cc.docker_containers', args: 'name="jellyfin"' }, { t: 'wait', ms: 700 },
    { t: 'toolEnd', id: 'k1', status: 'succeeded', detail: 'restarting · 7 הפעלות ב-24 שע׳' },
    { t: 'tool', id: 'k2', title: 'מחפש ברשת', tool: 'web_search', args: 'q="jellyfin restart loop health check"' }, { t: 'wait', ms: 800 },
    { t: 'toolEnd', id: 'k2', status: 'succeeded', detail: '4 תוצאות' },
    { t: 'tool', id: 'k3', title: 'מבקש הפעלה מחדש', tool: 'cc.docker_restart', args: 'container="jellyfin"' }, { t: 'wait', ms: 400 },
    { t: 'toolEnd', id: 'k3', status: 'succeeded', detail: 'נוצרה בקשת אישור',
      approval: { title: 'הפעלה מחדש של Jellyfin', command: 'docker restart jellyfin', target: 'jellyfin', why: 'הקונטיינר לא עונה ל-health check', impact: 'ניגון פעיל ייעצר לכ-30 שניות' } },
    { t: 'text', md: JF_ANSWER }];
  if (/פשוט|fallback/.test(t)) return [ // upstream gives only final text: proxy shows phases + steps synthesized from command-center logs
    { t: 'phase', id: 'p1', title: 'נשלח לבבא בוט' }, { t: 'wait', ms: 400 },
    { t: 'phase', id: 'p2', title: 'בבא בוט עובד על זה' }, { t: 'wait', ms: 600 },
    { t: 'tool', id: 'k1', title: 'בדיקת בריאות', tool: 'cc.system_health', origin: 'synthesized', note: 'לפי לוג Command Center' }, { t: 'wait', ms: 900 },
    { t: 'toolEnd', id: 'k1', status: 'succeeded' }, { t: 'wait', ms: 600 },
    { t: 'text', md: STATUS_ANSWER, chunk: 'all' }];
  return [
    { t: 'reasoning', id: 'r1', title: 'מבין את הבקשה', detail: 'בדיקת מצב כללית: בריאות השרת ואז המוניטורים.' }, { t: 'wait', ms: 300 },
    { t: 'tool', id: 'k1', title: 'בדיקת בריאות השרת', tool: 'cc.system_health' }, { t: 'wait', ms: 700 },
    { t: 'toolEnd', id: 'k1', status: 'succeeded', detail: 'מעבד 14% · זיכרון 46% · דיסק 58%' },
    { t: 'tool', id: 'k2', title: 'מוניטורים ב-Uptime Kuma', tool: 'cc.uptime_kuma_status' }, { t: 'wait', ms: 500 },
    { t: 'toolEnd', id: 'k2', status: 'succeeded', detail: '14/14 תקינים' },
    { t: 'text', md: STATUS_ANSWER }];
}

/** Split text into stream tokens (word + trailing space), like LLM deltas. */
export const tokens = (s: string) => s.match(/\S+\s*|\s+/g) ?? [];
