// Usage: npm run build && npm run preview & npm run shots
import { chromium } from 'playwright-core';
const BASE = process.env.BASE ?? 'http://127.0.0.1:4173/';
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const shots = [
  ['mobile-healthy-dark', 390, 844, 'healthy', 'dark'],
  ['mobile-healthy-light', 390, 844, 'healthy', 'light'],
  ['mobile-degraded-dark', 390, 844, 'degraded', 'dark'],
  ['mobile-degraded-light', 390, 844, 'degraded', 'light'],
  ['mobile-stale-light', 390, 844, 'stale', 'light'],
  ['mobile-offline-dark', 390, 844, 'offline', 'dark'],
  ['mobile-loading-dark', 390, 844, 'loading', 'dark'],
  ['desktop-healthy-light', 1280, 800, 'healthy', 'light'],
  ['desktop-healthy-dark', 1280, 800, 'healthy', 'dark'],
  ['desktop-degraded-dark', 1280, 800, 'degraded', 'dark'],
  ['desktop-degraded-light', 1280, 800, 'degraded', 'light'],
];
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
for (const [name, w, h, scenario, theme] of shots) {
  const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: theme, isMobile: w < 500, hasTouch: w < 500 });
  const p = await ctx.newPage();
  await p.goto(`${BASE}?scenario=${scenario}&theme=${theme}#status`);
  if (scenario === 'loading') await p.waitForSelector('.skeleton'); else await p.waitForSelector('.banner, .state-card');
  await p.waitForTimeout(300);
  await p.screenshot({ path: `${OUT}${name}.png` });
  if (scenario === 'healthy' || scenario === 'degraded') await p.screenshot({ path: `${OUT}${name}-full.png`, fullPage: true });
  await ctx.close();
}
// "More" sheet on mobile
const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: 'dark' });
const p = await ctx.newPage();
await p.goto(`${BASE}?scenario=degraded&theme=dark#status`); await p.waitForSelector('.banner');
await p.click('.tabbar button[aria-controls="more-sheet"]'); await p.waitForTimeout(200);
await p.screenshot({ path: `${OUT}mobile-more-sheet-dark.png` });
await b.close();
console.log('done');
