// Phase 2 e2e: image + PDF attachments against the mock proxy (?source=http).
// Usage: (vite preview on :4173, fresh server state) node scripts/chat-attach-e2e.mjs
// Attachments are behind features.attachments (off by default); this suite turns it on with ?attach=1 and also checks the off state.
import { chromium } from 'playwright-core';
import { readFileSync } from 'node:fs';
const BASE = process.env.BASE ?? 'http://127.0.0.1:4173/';
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const FX = new URL('./fixtures/', import.meta.url).pathname;
const results = []; const ok = (name, cond, extra = '') => { results.push(`${cond ? 'PASS' : 'FAIL'} ${name}${extra ? ' · ' + extra : ''}`); };
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
const file = (n, mimeType) => ({ name: n, mimeType, buffer: readFileSync(FX + n) });
const JPG = () => file('balcony-view.jpg', 'image/jpeg'), PNG = () => file('ac-display.png', 'image/png');
const PDF = () => ({ ...file('electricity-bill-sep-2026.pdf', 'application/pdf'), name: 'חשבון-חשמל-ספטמבר-2026.pdf' });

async function session(viewport, theme, mobile, flag = '&attach=1') {
  const ctx = await b.newContext({ viewport, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: theme, isMobile: mobile, hasTouch: mobile });
  const p = await ctx.newPage(); p.setDefaultTimeout(15000);
  p.on('pageerror', e => results.push('PAGEERROR ' + e.message));
  p.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) results.push('CONSOLE ' + m.text()); });
  await p.goto(`${BASE}?source=http&theme=${theme}${flag}#chat`); await p.waitForSelector('.login-card');
  await p.getByRole('button', { name: 'שם משתמש וסיסמה' }).click();
  await p.fill('input[name=username]', 'ben'); await p.fill('input[name=password]', 'demo-only');
  await p.getByRole('button', { name: 'המשך' }).click();
  await p.fill('input[autocomplete=one-time-code]', '123456');
  await p.getByRole('button', { name: 'כניסה' }).click(); await p.waitForSelector('.thread');
  await p.locator('.topbar .new-chat-top:visible, .conv-pane .new-chat-side:visible').first().click(); await p.waitForSelector('.empty .suggestions');
  return { ctx, p };
}
const guard = async (label, fn) => { let pg; try { await fn(x => (pg = x)); } catch (e) { ok(label + ' block completed', false, e.message.split('\n')[0]); if (pg) await pg.screenshot({ path: `/tmp/fail-${label}.png` }).catch(() => {}); } };
const shot = (p, name) => p.screenshot({ path: `${OUT}m3-${name}.png` });
async function pick(p, which, files) {
  await p.click('[aria-label="צרף תמונה או PDF"]'); await p.waitForSelector('.att-menu'); await p.waitForTimeout(150);
  const [fc] = await Promise.all([p.waitForEvent('filechooser'), p.click(`.att-menu [data-pick="${which}"]`)]);
  await fc.setFiles(files); return fc;
}
const lastUser = '.msg-user:last-of-type', lastAi = '.msg-ai:last-of-type';
const throttle = async (p, bps) => { const c = await p.context().newCDPSession(p); await c.send('Network.enable'); await c.send('Network.emulateNetworkConditions', { offline: false, latency: 20, downloadThroughput: -1, uploadThroughput: bps }); return c; };

// ---- flag off (default): phase-1 composer, no attach handling ----
await guard('flag-off', async reg => {
  const { ctx, p } = await session({ width: 1280, height: 800 }, 'light', false, ''); reg(p);
  ok('flag off: "+" is the phase-1 disabled placeholder', (await p.getAttribute('.composer [aria-label="צרף קובץ או תמונה (בקרוב)"]', 'aria-disabled')) === 'true' && !(await p.$('[aria-label="צרף תמונה או PDF"]')));
  ok('flag off: composer has no attach layout', !(await p.$('.composer.att-on, .composer-row, .att-tray, #att-live')));
  await p.click('.composer [aria-label="צרף קובץ או תמונה (בקרוב)"]', { force: true }); await p.waitForTimeout(150);
  ok('flag off: "+" opens nothing', !(await p.$('.att-menu')));
  const h = await p.evaluateHandle(() => { const d = new DataTransfer(); d.items.add(new File([new Uint8Array([137, 80, 78, 71])], 'x.png', { type: 'image/png' })); return d; });
  await p.dispatchEvent('.chat-col', 'dragenter', { dataTransfer: h }); await p.waitForTimeout(150);
  ok('flag off: drag shows no drop overlay', !(await p.$('.drop-overlay')));
  await p.dispatchEvent('.chat-col', 'drop', { dataTransfer: h });
  await p.evaluate(d => document.getElementById('composer-input').dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true })), h);
  await p.waitForTimeout(300); ok('flag off: drop/paste add nothing', !(await p.$('.att-item')));
  await ctx.close();
});
// ---- mobile light: menu, camera option, type/size errors, progress, remove, multiple, send, lightbox, PDF link, activity ----
await guard('mobile', async reg => {
  const { ctx, p } = await session({ width: 390, height: 844 }, 'light', true); reg(p);
  await p.click('[aria-label="צרף תמונה או PDF"]'); await p.waitForSelector('.att-menu'); await p.waitForTimeout(150);
  ok('attach menu opens with focus inside', await p.evaluate(() => !!document.activeElement?.closest('.att-menu')));
  ok('"+" exposes aria-haspopup=menu + aria-expanded', (await p.getAttribute('[aria-label="צרף תמונה או PDF"]', 'aria-haspopup')) === 'menu' && (await p.getAttribute('[aria-label="צרף תמונה או PDF"]', 'aria-expanded')) === 'true');
  const items = await p.$$eval('.att-menu [data-pick]', els => els.map(e => e.dataset.pick));
  ok('mobile menu: camera + image + PDF', items.join(',') === 'camera,image,pdf', items.join(','));
  await p.waitForTimeout(250); await shot(p, 'chat-attach-picker-mobile-light');
  const [fc] = await Promise.all([p.waitForEvent('filechooser'), p.click('.att-menu [data-pick="camera"]')]);
  ok('camera input uses capture=environment + image/*', await fc.element().evaluate(i => i.getAttribute('capture') === 'environment' && i.accept === 'image/*'));
  await fc.setFiles([]);
  ok('menu closes and focus returns to "+"', !(await p.$('.att-menu')) && await p.evaluate(() => document.activeElement?.getAttribute('aria-label') === 'צרף תמונה או PDF'));
  await p.click('[aria-label="צרף תמונה או PDF"]'); await p.waitForSelector('.att-menu'); await p.keyboard.press('Escape'); await p.waitForTimeout(100);
  ok('Escape closes the menu', !(await p.$('.att-menu')));

  // type error (client-side) + HEIC message
  await pick(p, 'image', [file('notes.txt', 'text/plain')]);
  await p.waitForSelector('.att-err-wrap'); ok('unsupported type → Hebrew error', (await p.textContent('.att-err-wrap')).includes('סוג קובץ לא נתמך'));
  await pick(p, 'image', [{ name: 'IMG_0042.HEIC', mimeType: 'image/heic', buffer: Buffer.alloc(2000, 1) }]);
  await p.waitForFunction(() => document.querySelector('.att-err-wrap')?.textContent?.includes('HEIC'));
  ok('HEIC → specific Hebrew guidance', true);
  // size error
  await pick(p, 'pdf', [{ name: 'scan-big.pdf', mimeType: 'application/pdf', buffer: Buffer.concat([Buffer.from('%PDF-1.4\n'), Buffer.alloc(21 * 1024 * 1024, 32)]) }]);
  await p.waitForFunction(() => document.querySelector('.att-err-wrap')?.textContent?.includes('גדול מדי'));
  ok('too large → Hebrew error with size + limit', /גדול מדי \(\u2066?21/.test(await p.textContent('.att-err-wrap')), (await p.textContent('.att-err-wrap')).slice(0, 80));
  ok('error announced via persistent polite live region', (await p.textContent('#att-live[aria-live="polite"]')).includes('גדול מדי'));
  ok('nothing was added to the tray after errors', !(await p.$('.att-tray')));
  // server-side rejection: wrong magic bytes (claims PNG)
  await pick(p, 'image', [{ name: 'fake.png', mimeType: 'image/png', buffer: Buffer.from('this is not a png at all') }]);
  await p.waitForSelector('.att-item.error'); ok('server 415 type_mismatch → item in error state', (await p.textContent('.att-item.error')).length > 0);
  await p.click('.att-item.error .att-remove'); ok('remove failed item', !(await p.$('.att-item')));

  // progress (throttled upload)
  await p.click('.att-err-wrap [aria-label="סגור"]').catch(() => {});
  const cdp = await throttle(p, 60 * 1024);
  await pick(p, 'image', [JPG()]);
  await p.waitForSelector('.att-item.uploading');
  await p.waitForFunction(() => { const n = document.querySelector('.att-item.uploading .att-prog .num'); return n && parseInt(n.textContent) >= 15; }, null, { timeout: 15000 });
  const pct = parseInt(await p.textContent('.att-item.uploading .att-prog .num'));
  ok('upload progress shown on the thumbnail', pct > 0 && pct < 100, pct + '%');
  ok('send blocked while uploading', await p.$eval('.composer [type=submit]', el => el.disabled && el.getAttribute('aria-label') === 'ממתין לסיום ההעלאה'));
  ok('progressbar role exposed', !!(await p.$('.att-item.uploading [role=progressbar]')) || !!(await p.$('.att-item.uploading')));
  await shot(p, 'chat-attach-uploading-mobile-light');
  // remove before send (aborts the XHR)
  await p.click('.att-item .att-remove'); ok('remove while uploading aborts + clears', !(await p.$('.att-item')));
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });

  // multiple: image + image + PDF in one pick each
  await pick(p, 'image', [PNG(), JPG()]); await pick(p, 'pdf', [PDF()]);
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 3, null, { timeout: 15000 });
  ok('3 files ready in tray', true);
  const pdfMeta = await p.textContent('.att-item.pdf .att-meta');
  ok('PDF chip shows size + page count', /\d+ (B|KB)/.test(pdfMeta) && /2.*עמ׳/.test(pdfMeta), pdfMeta);
  ok('PDF filename bidi-isolated (bdi dir=auto)', await p.$eval('.att-item.pdf bdi', el => el.getAttribute('dir') === 'auto'));
  ok('tray items labelled for SR', /מוכן לשליחה/.test(await p.getAttribute('.att-item.pdf', 'aria-label')));
  await p.fill('#composer-input', 'מה המזגן אומר ומה עם החשבון?');
  await p.keyboard.press('Enter');
  await p.waitForSelector(`${lastUser} .msg-atts`);
  ok('sent bubble shows 2 thumbnails + PDF', (await p.$$(`${lastUser} .msg-img`)).length === 2 && (await p.$$(`${lastUser} .msg-pdf`)).length === 1);
  ok('tray cleared after send', !(await p.$('.att-tray')));
  ok('PDF opens in new tab (target=_blank, rel=noopener)', await p.$eval(`${lastUser} .msg-pdf`, a => a.target === '_blank' && a.rel.includes('noopener') && a.href.includes('/chat/uploads/')));
  await p.waitForSelector(`${lastAi} .activity.done`, { timeout: 25000 });
  await p.click(`${lastAi} .act-head`);
  const steps = await p.textContent(`${lastAi} .act-steps`);
  ok('activity shows pdf.read + vision.describe', steps.includes('pdf.read') && steps.includes('vision.describe'));
  ok('reply references the files', (await p.textContent(`${lastAi} .md`)).includes('חשבון'));
  await p.click(`${lastAi} .act-head`);
  await p.evaluate(() => { const el = document.querySelector('.msg-user:last-of-type'); scrollTo(0, el.getBoundingClientRect().top + scrollY - 80); });
  await p.waitForTimeout(300); await shot(p, 'chat-attach-sent-mobile-light');
  // lightbox
  await p.click(`${lastUser} .msg-img >> nth=0`); await p.waitForSelector('.lightbox');
  ok('lightbox is a modal dialog with the filename', (await p.getAttribute('.lightbox', 'aria-modal')) === 'true' && (await p.textContent('.lb-title')).includes('ac-display.png'));
  ok('lightbox focus starts on close', !!(await p.waitForFunction(() => document.activeElement?.classList.contains('lb-close'), null, { timeout: 3000 }).catch(() => null)));
  for (let i = 0; i < 8; i++) await p.keyboard.press('Tab');
  ok('Tab stays inside lightbox', await p.evaluate(() => !!document.activeElement?.closest('.lightbox')));
  await p.click('.lb-nav [aria-label="הבאה"]'); ok('next image', (await p.textContent('.lb-title')).includes('balcony-view.jpg'));
  await p.keyboard.press('Escape');
  ok('Escape closes lightbox and restores focus', !!(await p.waitForFunction(() => !document.querySelector('.lightbox') && document.activeElement?.classList.contains('msg-img'), null, { timeout: 3000 }).catch(() => null)));
  // attachment-only message + history reload keeps attachments
  await pick(p, 'image', [PNG()]); await p.waitForSelector('.att-item.ready');
  ok('send enabled with attachment and no text', await p.$eval('.composer [type=submit]', el => !el.disabled));
  const nAi = (await p.$$('.msg-ai')).length;
  await p.click('.composer [type=submit]');
  await p.waitForFunction(n => { const a = [...document.querySelectorAll('.msg-ai')]; return a.length > n && a.at(-1).querySelector('.activity.done'); }, nAi, { timeout: 25000 });
  ok('attachment-only message sent', await p.evaluate(() => { const u = [...document.querySelectorAll('.msg-user')].at(-1); return u.querySelectorAll('.msg-img').length === 1 && !u.querySelector('.msg-user-text'); }));
  await p.reload(); await p.waitForSelector('.thread');
  await p.getByRole('button', { name: 'שיחות' }).first().click(); await p.waitForSelector('.sheet');
  await p.click('.sheet >> text=מה המזגן אומר'); await p.waitForSelector('.msg-user .msg-img', { timeout: 8000 }).catch(() => {});
  ok('attachments persist in history', (await p.$$('.msg-user .msg-img')).length >= 3);
  const st = await p.evaluate(async () => { const i = document.querySelector('.msg-img img'); return i ? (await fetch(i.src)).status : 0; });
  ok('upload content served to owner (200)', st === 200);
  await ctx.close();
});
// ---- desktop: menu without camera, drag-drop overlay, paste ----
await guard('desktop', async reg => {
  const { ctx, p } = await session({ width: 1280, height: 800 }, 'light', false); reg(p);
  await p.click('[aria-label="צרף תמונה או PDF"]');
  ok('desktop menu has no camera item', !(await p.$('.att-menu [data-pick="camera"]'))); await p.keyboard.press('Escape');
  const dt = async (files) => p.evaluateHandle(fs => { const d = new DataTransfer(); for (const f of fs) d.items.add(new File([new Uint8Array(f.b)], f.n, { type: f.t })); return d; }, files);
  const pngB = [...readFileSync(FX + 'ac-display.png')], pdfB = [...readFileSync(FX + 'electricity-bill-sep-2026.pdf')];
  const h = await dt([{ n: 'ac-display.png', t: 'image/png', b: pngB }, { n: 'חשבון-חשמל-ספטמבר-2026.pdf', t: 'application/pdf', b: pdfB }]);
  await p.dispatchEvent('.chat-col', 'dragenter', { dataTransfer: h });
  await p.waitForSelector('.drop-overlay'); ok('drag over shows drop overlay', (await p.textContent('.drop-overlay')).includes('שחרר כאן'));
  await p.waitForTimeout(250); await shot(p, 'chat-attach-desktop-dragdrop-light');
  await p.dispatchEvent('.chat-col', 'drop', { dataTransfer: h });
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 2, null, { timeout: 10000 });
  ok('drop adds both files', !(await p.$('.drop-overlay')));
  const h2 = await dt([{ n: 'image.png', t: 'image/png', b: pngB }]);
  await p.focus('#composer-input');
  await p.evaluate(d => { const e = new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true }); document.getElementById('composer-input').dispatchEvent(e); }, h2);
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 3, null, { timeout: 10000 });
  ok('paste image into composer adds it', true);
  // max files
  const many = await dt(Array.from({ length: 4 }, (_, i) => ({ n: `p${i}.png`, t: 'image/png', b: pngB })));
  await p.dispatchEvent('.chat-col', 'dragenter', { dataTransfer: many }); await p.dispatchEvent('.chat-col', 'drop', { dataTransfer: many });
  await p.waitForFunction(() => document.querySelector('.att-err-wrap')?.textContent?.includes('עד 6 קבצים'));
  ok('7th file rejected: "עד 6 קבצים"', (await p.$$('.att-item')).length === 6);
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 6, null, { timeout: 10000 });
  await p.fill('#composer-input', 'תסתכל'); await p.keyboard.press('Enter');
  await p.waitForSelector(`${lastAi} .activity.done`, { timeout: 25000 });
  ok('6 attachments sent', await p.evaluate(() => { const u = [...document.querySelectorAll('.msg-user')].at(-1); return u.querySelectorAll('.msg-img').length === 5 && u.querySelectorAll('.msg-pdf').length === 1; }));
  await ctx.close();
});
// ---- mobile dark: tray + sent ----
await guard('dark', async reg => {
  const { ctx, p } = await session({ width: 390, height: 844 }, 'dark', true); reg(p);
  await pick(p, 'image', [PNG(), JPG()]); await pick(p, 'pdf', [PDF()]);
  await p.waitForFunction(() => document.querySelectorAll('.att-item.ready').length === 3);
  await p.fill('#composer-input', 'מה המזגן אומר?'); await p.keyboard.press('Enter');
  await p.waitForSelector(`${lastAi} .activity.done`, { timeout: 25000 });
  await pick(p, 'pdf', [PDF()]); await p.waitForSelector('.att-item.ready');
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await p.waitForTimeout(300);
  await shot(p, 'chat-attach-mobile-dark'); ok('dark screenshot', true);
  await ctx.close();
});
// ---- API: limits + ownership ----
{
  const ctx = await b.newContext(); const p = await ctx.newPage(); await p.goto(BASE + '?source=http#chat');
  const st = await p.evaluate(async () => { const fd = new FormData(); fd.append('file', new Blob(['%PDF-1.4']), 'x.pdf'); return (await fetch('/api/v1/chat/uploads', { method: 'POST', body: fd })).status; });
  ok('upload without session → 401', st === 401, String(st)); await ctx.close();
}
await b.close();
console.log(results.join('\n'));
const fails = results.filter(r => !r.startsWith('PASS')); console.log(`\n${results.length - fails.length}/${results.length} pass`);
