import type { Health } from './data/types';
const rtf = new Intl.RelativeTimeFormat('he', { numeric: 'auto' });
export function relTime(iso: string, now = Date.now()): string {
  const s = Math.round((new Date(iso).getTime() - now) / 1000);
  const a = Math.abs(s);
  if (a < 45) return 'עכשיו';
  if (a < 3600) return rtf.format(Math.round(s / 60), 'minute');
  if (a < 86400) return rtf.format(Math.round(s / 3600), 'hour');
  return rtf.format(Math.round(s / 86400), 'day');
}
export const clock = (iso: string) => new Date(iso).toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Jerusalem' });
export function duration(fromIso: string, toIso?: string): string {
  const m = Math.max(1, Math.round(((toIso ? new Date(toIso).getTime() : Date.now()) - new Date(fromIso).getTime()) / 60000));
  if (m < 60) return `${m} דק׳`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h} שע׳ ${m % 60} דק׳` : `${Math.floor(h / 24)} ימים`;
}
export function uptime(sec: number) {
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600);
  return d ? `${d} ימים ו-${h} שע׳` : `${h} שע׳`;
}
export const HEALTH: Record<Health, { label: string; icon: string }> = {
  ok: { label: 'תקין', icon: 'checkCircle' },
  degraded: { label: 'ביצועים ירודים', icon: 'alert' },
  down: { label: 'לא זמין', icon: 'xCircle' },
  maintenance: { label: 'בתחזוקה', icon: 'wrench' },
  unknown: { label: 'לא ידוע', icon: 'help' },
};
