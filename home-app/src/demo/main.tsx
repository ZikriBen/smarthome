/**
 * Standalone demo of the Hermes web chat (phase 1: live activity + token streaming; phase 2: image + PDF attachments).
 * In-browser mock ChatSource only: no server, no network. Built into ONE html file by `npm run demo`.
 */
import { render } from 'preact';
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import '../ds';
import { Button, Icon, IconButton } from '../ds';
import { ChatScreen } from '../screens/Chat';
import { MockChatSource } from '../chat/mock';
import { AC_PROMPT } from '../chat/scripts';
import { sampleFiles } from './samples';
import { features } from '../features';
import './demo.css';

const PRESETS = [
  { icon: 'lightbulb', t: AC_PROMPT },                                // reasoning + HA read + searxng + approval
  { icon: 'movie', t: 'Jellyfin לא עונה, תפעיל אותו מחדש' },          // tools + approval
  { icon: 'monitor_heart', t: 'מה מצב השרת והשירותים?' },              // quick run, 2 tools
  { icon: 'error', t: 'תבדוק שגיאה בקונטיינרים' },                     // failed tool → error
  { icon: 'pending', t: 'תענה פשוט: מה המצב?' },                       // fallback: upstream gives only final text
];

function Demo() {
  const [theme, setTheme] = useState<'light' | 'dark'>(() => matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  const [key, setKey] = useState(0);
  const [note, setNote] = useState('');
  const src = useMemo(() => new MockChatSource('empty'), [key]);
  const attach = useRef<((f: File[]) => void) | null>(null);
  const samples = async () => { attach.current?.(await sampleFiles()); setNote('צורפו תמונת מזגן וחשבון חשמל לדוגמה. אפשר גם לצרף קבצים משלך עם +, הדבקה או גרירה. הם נשארים בדפדפן בלבד.'); setTimeout(() => setNote(''), 5000); };
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  const tg = () => { setNote(src.telegramDecide('approve') ? 'הבקשה האחרונה אושרה "בטלגרם"' : 'אין בקשת אישור פתוחה. נסה את המזגן או Jellyfin'); setTimeout(() => setNote(''), 3500); };
  return <div class="demo">
    <div class="demo-bar" role="region" aria-label="דמו">
      <span class="demo-tag"><Icon name="info" size={16} />דמו · נתוני דוגמה</span>
      <span class="grow" />
      {features.attachments && <Button variant="tonal" size="xs" icon="attach_file" onClick={samples} title="מצרף תמונה ו-PDF לדוגמה לשורת הכתיבה">צרף דוגמאות</Button>}
      <Button variant="tonal" size="xs" icon="send" onClick={tg} title="מדמה החלטה בטלגרם על הבקשה האחרונה">אשר בטלגרם</Button>
      <IconButton icon="refresh" label="התחל מחדש" onClick={() => setKey(k => k + 1)} />
      <IconButton icon={theme === 'dark' ? 'light_mode' : 'dark_mode'} label="החלף ערכת צבעים" onClick={() => setTheme(t => t === 'dark' ? 'light' : 'dark')} />
    </div>
    {note && <div class="demo-note" role="status">{note}</div>}
    <ChatScreen key={key} scenario="empty" source={src} suggestions={PRESETS} attachRef={attach} />
  </div>;
}
document.documentElement.lang = 'he'; document.documentElement.dir = 'rtl';
render(<Demo />, document.getElementById('app')!);
