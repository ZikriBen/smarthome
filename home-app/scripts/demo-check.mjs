// Verifies dist-demo/hermes-chat-demo.html from file:// with ALL network blocked: no console errors, scenarios play.
import { chromium } from 'playwright-core';
const FILE = 'file://' + new URL('../dist-demo/hermes-chat-demo.html', import.meta.url).pathname;
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const res = []; const ok = (n, c, x = '') => res.push(`${c ? 'PASS' : 'FAIL'} ${n}${x ? ' · ' + x : ''}`);
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
const errors = [], net = [];
async function open(vp, scheme, mobile, query = '') {
  const ctx = await b.newContext({ viewport: vp, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: scheme, isMobile: mobile, hasTouch: mobile });
  await ctx.route('**/*', r => { const u = r.request().url(); if (u.startsWith('file://') || u.startsWith('data:')) return r.continue(); net.push(u); return r.abort(); });
  const p = await ctx.newPage(); p.setDefaultTimeout(20000);
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); }); p.on('pageerror', e => errors.push(e.message));
  p.on('request', r => { const u = r.url(); if (!u.startsWith('file://') && !u.startsWith('data:') && !u.startsWith('blob:')) net.push(u); });
  await p.goto(FILE + query); await p.waitForSelector('.empty .suggestions'); await p.evaluate(() => document.fonts.ready);
  return { ctx, p };
}
const last = '.msg-ai:last-of-type';
{
  const { ctx, p } = await open({ width: 390, height: 844 }, 'light', true);
  ok('demo label visible', (await p.textContent('.demo-tag')).includes('נתוני דוגמה'));
  ok('Rubik font loaded from inline data', await p.evaluate(() => document.fonts.check('16px "Rubik Variable"')));
  await p.screenshot({ path: `${OUT}demo-start-mobile-light.png` });
  await p.click('.suggestions >> text=חם בסלון'); await p.waitForSelector('.activity.live .act-current >> text=מחפש ברשת');
  await p.click('.activity.live .act-head'); await p.waitForTimeout(200);
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await p.screenshot({ path: `${OUT}demo-running-mobile-light.png` });
  await p.waitForSelector('.md-caret'); await p.waitForTimeout(900); await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await p.screenshot({ path: `${OUT}demo-streaming-mobile-light.png` });
  await p.waitForSelector('.activity.done', { timeout: 30000 }); ok('AC scenario completes and collapses', true, (await p.textContent(`${last} .act-line`)).trim());
  await p.locator('.action-card.pending').getByRole('button', { name: 'אשר', exact: true }).click(); await p.waitForSelector('text=באפליקציה'); ok('approve on web closes the card', true);
  await p.fill('#composer-input', 'Jellyfin לא עונה, תפעיל אותו מחדש'); await p.keyboard.press('Enter');
  await p.waitForSelector('.action-card.pending', { timeout: 30000 }); await p.waitForSelector(`${last} .activity.done`);
  await p.click('.demo-bar >> text=אשר בטלגרם'); await p.waitForSelector('text=הוחלט בטלגרם (כפתור)'); ok('decided-in-Telegram demo button', true);
  await p.click(`${last} .act-head`); await p.waitForTimeout(200);
  ok('approval link chip shows the Telegram decision', (await p.textContent(`${last} .act-link`)).includes('אושר'));
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await p.screenshot({ path: `${OUT}demo-telegram-decided-mobile-light.png` });
  await p.fill('#composer-input', 'תבדוק שגיאה בקונטיינרים'); await p.keyboard.press('Enter');
  await p.waitForSelector('text=התשובה לא הושלמה', { timeout: 15000 }); ok('failed-tool scenario', (await p.textContent(`${last} .act-line`)).includes('נכשל'));
  await p.click('[aria-label="החלף ערכת צבעים"]'); await p.waitForTimeout(200); ok('theme toggle → dark', await p.evaluate(() => document.documentElement.dataset.theme === 'dark'));
  await p.click(`${last} .act-head`); await p.waitForTimeout(200); await p.evaluate(() => scrollTo(0, document.body.scrollHeight));
  await p.screenshot({ path: `${OUT}demo-failed-mobile-dark.png` });
  await ctx.close();
}
// phase 2 (parked): attachments hidden by default; still testable in the demo with ?attach=1
{
  const { ctx, p } = await open({ width: 390, height: 844 }, 'light', true);
  ok('default demo: no attach button, phase-1 "+" placeholder', !(await p.$('.demo-bar >> text=צרף דוגמאות')) && (await p.getAttribute('.composer [aria-label="צרף קובץ או תמונה (בקרוב)"]', 'aria-disabled')) === 'true' && !(await p.$('.composer-row')));
  await ctx.close();
}
{
  const { ctx, p } = await open({ width: 390, height: 844 }, 'light', true, '?attach=1');
  await p.click('.demo-bar >> text=צרף דוגמאות');
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 2, null, { timeout: 15000 });
  ok('demo samples attach (PNG + PDF with page count)', /2.*עמ׳/.test(await p.textContent('.att-item.pdf .att-meta')));
  await p.click('[aria-label="צרף תמונה או PDF"]');
  const [fc] = await Promise.all([p.waitForEvent('filechooser'), p.click('.att-menu [data-pick="image"]')]);
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64');
  await fc.setFiles([{ name: 'my-photo.png', mimeType: 'image/png', buffer: png }]);
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 3, null, { timeout: 15000 });
  ok('local file via picker attaches (stays in browser)', true);
  await p.fill('#composer-input', 'מה המזגן אומר ומה עם החשבון?'); await p.keyboard.press('Enter');
  await p.waitForSelector(`${last} .activity.done`, { timeout: 30000 });
  await p.click(`${last} .act-head`); const st = await p.textContent(`${last} .act-steps`);
  ok('attach scenario: pdf.read + vision.describe steps', st.includes('pdf.read') && st.includes('vision.describe'));
  ok('PDF opens in new tab from a blob: URL', await p.$eval('.msg-pdf', a => a.target === '_blank' && a.href.startsWith('blob:')));
  await p.click('.msg-img >> nth=0'); await p.waitForSelector('.lightbox');
  ok('lightbox opens on the sample image', (await p.textContent('.lb-title')).includes('ac-display.png') && await p.$eval('.lb-fig img', i => i.naturalWidth > 0));
  await p.keyboard.press('Escape');
  await p.evaluate(() => { const el = [...document.querySelectorAll('.msg-user')].at(-1); scrollTo(0, el.getBoundingClientRect().top + scrollY - 70); }); await p.waitForTimeout(300);
  await p.screenshot({ path: `${OUT}demo-attach-mobile-light.png` });
  await ctx.close();
}
{
  const { ctx, p } = await open({ width: 1280, height: 800 }, 'light', false);
  await p.click('.suggestions >> text=חם בסלון'); await p.waitForSelector('.activity.done', { timeout: 30000 });
  await p.click(`${last} .act-head`); await p.waitForTimeout(300); await p.evaluate(() => scrollTo(0, document.body.scrollHeight));
  await p.screenshot({ path: `${OUT}demo-desktop-light.png` }); await ctx.close();
}
ok('no console errors', errors.length === 0, errors.slice(0, 3).join(' | '));
ok('no network requests (all blocked, none attempted)', net.length === 0, net.slice(0, 3).join(' '));
await b.close(); console.log(res.join('\n'));
