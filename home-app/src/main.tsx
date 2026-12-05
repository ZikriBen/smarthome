import { render } from 'preact';
import './pwa';   // pwa-install-r1: beforeinstallprompt / appinstalled listeners attached in the entry chunk, before AppM3 loads

const root = document.getElementById('app')!;
document.documentElement.lang = 'he'; document.documentElement.dir = 'rtl';

// rail package: the old prototype (?legacy / ?direction, with demo Jellyfin / downloads / smart-home screens) is gone from the build.
import('./AppM3').then(m => render(<m.AppM3 />, root));

if ('serviceWorker' in navigator && import.meta.env.PROD) navigator.serviceWorker.register('./sw.js', { scope: './', updateViaCache: 'none' })
  .then(() => import('./push')).then(m => m.reconcilePush()).catch(() => {});   // push-r1: keep this device's subscription in step (never prompts)
