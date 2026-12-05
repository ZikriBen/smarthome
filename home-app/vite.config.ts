import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { mockApi } from './server/mock-api';

/** Dev/preview only: mounts the mock backend proxy at /api/v1 (contract in docs/api-contract.md). Disable with HOME_APP_MOCK_API=0. */
const mock = () => ({
  name: 'home-app-mock-api',
  configureServer(s: any) { if (process.env.HOME_APP_MOCK_API !== '0') s.middlewares.use(mockApi); },
  configurePreviewServer(s: any) { if (process.env.HOME_APP_MOCK_API !== '0') s.middlewares.use(mockApi); },
});

/** pwa-install-r1: emits sw.js (build only) from src/sw/sw-template.js with THIS build's hashed assets as the explicit precache list,
 *  the Hebrew offline page inlined (fonts = this build's Rubik hebrew/latin files) and a version = hash of all of it. */
const pwaSw = () => ({
  name: 'home-app-pwa-sw',
  apply: 'build' as const,
  generateBundle(_o: any, bundle: Record<string, any>) {
    const files = Object.keys(bundle).filter(f => /^assets\/[A-Za-z0-9_\-.]+\.(js|css|woff2)$/.test(f) && !/mock|fixture/i.test(f)).sort();
    const pick = (pre: string) => files.find(f => f.startsWith('assets/' + pre))?.slice(7) ?? '';
    const sym = (n: string) => readFileSync(new URL(`./node_modules/@material-symbols/svg-400/rounded/${n}.svg`, import.meta.url), 'utf8').match(/<path d="([^"]+)"/)![1];
    const icon = sym('wifi_off'), iconServer = sym('cloud_off');   // pwa-install-r2: phone offline = wifi_off, home server down = cloud_off
    const html = readFileSync(new URL('./src/sw/offline.html', import.meta.url), 'utf8')
      .replace('@HEB@', pick('rubik-hebrew-wght-normal-')).replace('@LAT@', pick('rubik-latin-wght-normal-')).replace('@ICON@', `<path d="${icon}"/>`).replace('@ICON_SERVER@', `<path d="${iconServer}"/>`);
    const tpl = readFileSync(new URL('./src/sw/sw-template.js', import.meta.url), 'utf8');
    const list = [...files.map(f => '/' + f), '/badge-96.png'];   // push-r1.1: the notification badge (public/, not hashed) is precached too
    const version = 'r2-' + createHash('sha256').update(JSON.stringify([tpl, html, list, createHash('sha256').update(readFileSync(new URL('./public/badge-96.png', import.meta.url))).digest('hex')])).digest('hex').slice(0, 12);   // pwa-install-r2: bumped (cache home-shell-r2-<hash>)
    const src = tpl.replace("'__VERSION__'", JSON.stringify(version)).replace('__PRECACHE__', JSON.stringify(list, null, 0)).replace('__OFFLINE_HTML__', JSON.stringify(html));
    (this as any).emitFile({ type: 'asset', fileName: 'sw.js', source: src });
  },
});
/** settings-r1: src/theme-boot.js as a classic, render-blocking, EXTERNAL script in <head> (CSP script-src 'self'; pubauth already serves
 *  /assets/<name>.js to members). Content-hashed name under assets/ (immutable caching, and pwaSw puts it in PRECACHE: emitted before it runs). */
const themeBoot = () => {
  const src = readFileSync(new URL('./src/theme-boot.js', import.meta.url), 'utf8');
  const file = `assets/theme-boot-${createHash('sha256').update(src).digest('hex').slice(0, 8)}.js`;
  return {
    name: 'home-app-theme-boot',
    transformIndexHtml: { order: 'post' as const, handler(html: string, ctx: any) {
      return html.replace('<!--theme-boot-->', `<script src="${ctx.server ? '/src/theme-boot.js' : './' + file}"></script>`); } },
    generateBundle() { (this as any).emitFile({ type: 'asset', fileName: file, source: src }); },
  };
};
export default defineConfig({ plugins: [preact(), mock(), themeBoot(), pwaSw()], base: './' });
