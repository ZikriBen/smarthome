// Screenshots of the three visual directions (degraded scenario).
import { chromium } from 'playwright-core';
const BASE = process.env.BASE ?? 'http://127.0.0.1:4173/';
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
for (const dir of ['gemara', 'board', 'swiss']) {
  for (const [vp, w, h] of [['mobile', 390, 844], ['desktop', 1280, 800]]) {
    const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', isMobile: w < 500, hasTouch: w < 500 });
    const p = await ctx.newPage();
    await p.goto(`${BASE}?direction=${dir}&scenario=degraded`);
    await p.waitForSelector('main, section'); await p.evaluate(() => document.fonts.ready); await p.waitForTimeout(400);
    await p.screenshot({ path: `${OUT}direction-${dir}-${vp}.png` });
    await p.screenshot({ path: `${OUT}direction-${dir}-${vp}-full.png`, fullPage: true });
    await ctx.close();
  }
}
await b.close(); console.log('done');
