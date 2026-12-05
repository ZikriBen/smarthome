import { chromium } from 'playwright-core';
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
const p = await b.newPage({ viewport: { width: 1880, height: 1000 }, deviceScaleFactor: 1 });
for (const n of ['board-all', 'board-1-4', 'board-5-8']) {
  await p.goto(`file:///workspace/home-app/refs/${n}.html`); await p.evaluate(() => document.fonts.ready); await p.waitForTimeout(300);
  await p.screenshot({ path: `/workspace/home-app/refs/${n}.png`, fullPage: true });
}
await b.close(); console.log('ok');
