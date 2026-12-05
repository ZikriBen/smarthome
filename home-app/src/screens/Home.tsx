import { Icon, ShapeBadge, TopAppBar, bidi } from '../ds';
import { LINKS, type LauncherLink } from '../api/links';
import '../ds/home.css';
import { useUserName, withName } from '../api/user';
import { InstallButton, IosInstallBanner } from '../pwa-ui';
import type { ShabbatSource } from '../api/shabbat';
import { HomeDate, ShabbatSections, useShabbat } from '../shabbat/Shabbat';
import { openTemplateEditor } from '../shabbat/bus';

/** בית = operational launcher (Ben 07:24): first in the nav, default landing tab. One tile per service from src/config/links.json,
 *  each a real <a target="_blank" rel="noopener noreferrer"> (new tab, no referrer, no opener). No example data, no modules section,
 *  no demo banner. A live status dot per tile is a later phase (not now). */
const SHAPES = ['cookie4', 'sunny', 'gem', 'clover4', 'burst', 'cookie9', 'pentagon', 'cookie6'];
const hello = (h: number) => h < 5 ? 'לילה טוב' : h < 12 ? 'בוקר טוב' : h < 17 ? 'צהריים טובים' : h < 21 ? 'ערב טוב' : 'לילה טוב';
const hourIL = (d: Date) => +new Intl.DateTimeFormat('en-GB', { hour: '2-digit', hour12: false, timeZone: 'Asia/Jerusalem' }).format(d) % 24;

/** hidur-shabbat-fe-r1 (Ben 10.11 09:54): no clock. Order: greeting + date block (+ pill) → Shabbat card → Friday tasks → «שירותים» → the rest
 *  (the iOS install banner moved below «שירותים»). Parts that don't apply today are not rendered (no gap). */
export function HomeScreen({ themeToggle, links = LINKS, shabbat, fixedNow, onEditTasks }: { themeToggle?: any; nav?: (id: string) => void; links?: LauncherLink[];
  shabbat?: ShabbatSource; fixedNow?: number; onEditTasks?: () => void }) {
  const name = useUserName();
  const sh = useShabbat({ source: shabbat, fixedNow }); const now = new Date(sh.now);
  return <>
    <TopAppBar title="בית" actions={<><InstallButton />{themeToggle}</>} />
    <div class="page home-launcher">
      <div class="greeting stack" style={{ '--gap': '4px' } as any}>
        <h2 class="t-display-s" id="home-greeting" tabIndex={-1}>{withName(hello(hourIL(now)), name)}</h2>
        <HomeDate now={sh.now} today={sh.today} />
      </div>
      <ShabbatSections s={sh} onEdit={onEditTasks ?? openTemplateEditor} />
      <section class="section" aria-labelledby="home-svc"><div class="section-head"><h2 id="home-svc">שירותים</h2>
        <span class="t-label-m c-variant">נפתח בלשונית חדשה</span></div>
        {links.length === 0 ? <p class="t-body-m c-variant home-empty">אין קישורים מוגדרים.</p> :
        <ul class="grid home-grid" role="list" style={{ '--cols': 2, '--cols-lg': 4 } as any}>
          {links.map((l, i) => <li key={l.id} class="home-li"><LinkTile l={l} shape={SHAPES[i % SHAPES.length]} /></li>)}
        </ul>}
      </section>
      <IosInstallBanner focusAfterClose="home-greeting" />
    </div>
  </>;
}

function LinkTile({ l, shape }: { l: LauncherLink; shape: string }) {
  const host = (() => { try { return new URL(l.url).host; } catch { return ''; } })();
  return <a class={`tile state home-tile${l.lanOnly ? ' lan-only' : ''}`} href={l.url} target="_blank" rel="noopener noreferrer" data-id={l.id}
    aria-label={`${l.name}${l.sub ? ', ' + l.sub : ''}${l.note ? ', ' + l.note : ''}${l.lanOnly ? ', רשת הבית בלבד' : ''} (נפתח בלשונית חדשה)`}>
    <span class="home-tile-top"><ShapeBadge role={l.lanOnly ? 'warning' : 'info'} icon={l.icon} shape={shape} size={48} />
      <Icon name="open_in_new" size={20} class="home-ext" /></span>
    <span class="tile-txt"><span class="tile-label"><bdi>{l.name}</bdi></span>
      {l.sub && <span class="tile-sub">{l.sub}</span>}
      {l.note && <span class="home-note t-label-s"><Icon name="alt_route" size={14} /><span>{bidi(l.note)}</span></span>}
      {l.lanOnly && <span class="home-lan t-label-s"><Icon name="router" size={14} />רשת הבית בלבד</span>}
      <bdi dir="ltr" class="home-host t-label-s">{host}</bdi></span>
  </a>;
}
