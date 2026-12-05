import { ShapeBadge, TopAppBar } from '../ds';
/** "בקרוב" page (הוצאות, קניות until their own packages): no data, no backend call of any kind. */
const NOTES: Record<string, string> = {
  'הוצאות': 'המסך הזה עוד לא מחובר לשום מקור נתונים.',
  'קניות': 'רשימת הקניות תגיע בחבילה נפרדת.',
};
export function Placeholder({ title }: { title: string }) {
  return <><TopAppBar title={title} /><div class="empty st-fill soon" data-soon={title}><ShapeBadge role="neutral" shape="clover4" icon="build" size={88} />
    <h2 class="t-headline-s">בקרוב</h2>{NOTES[title] && <p class="t-body-m c-variant">{NOTES[title]}</p>}</div></>;
}
