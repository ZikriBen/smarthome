// Overview contact sheet of all mobile screens: screenshots/m3-overview.png
import { chromium } from 'playwright-core';
import { readFileSync, writeFileSync } from 'node:fs';
const dir = new URL('../screenshots/', import.meta.url).pathname;
const items = [['chat-mobile-light', '1 · Hermes צ׳אט'], ['chat-approval-mobile-light', '1b · אישור + OTP'], ['login-mobile-light', '2 · כניסה'], ['status-mobile-light', '3 · מצב השירותים'],
  ['home-mobile-light', '4 · בית / משגר'], ['media-mobile-light', '5 · הורדות מטלגרם'], ['jellyfin-mobile-light', '6 · Jellyfin'], ['smarthome-mobile-light', '7 · בית חכם'],
  ['expenses-mobile-light', '8 · הוצאות'], ['grocery-mobile-light', '9 · קניות'], ['chat-mobile-dark', 'Hermes · כהה'], ['status-mobile-dark', 'מצב · כהה']];
const font = readFileSync(new URL('../node_modules/@fontsource-variable/rubik/files/rubik-hebrew-wght-normal.woff2', import.meta.url)).toString('base64');
const html = `<!doctype html><html dir="rtl" lang="he"><meta charset="utf-8"><style>
@font-face{font-family:R;src:url(data:font/woff2;base64,${font})}
body{margin:0;padding:40px;background:#eef2f7;font-family:R,sans-serif;color:#171c21}
h1{margin:0 0 4px;font-size:34px;font-weight:600} p{margin:0 0 28px;color:#41484f;font-size:18px}
.g{display:grid;grid-template-columns:repeat(6,390px);gap:28px}
figure{margin:0} img{width:390px;height:844px;border-radius:28px;display:block;box-shadow:0 0 0 1px #c1c7ce}
figcaption{font-size:20px;font-weight:600;margin-top:12px}</style>
<h1>הבית של בן · Material 3 Expressive</h1><p>שפה אחת לכל המודולים · זרע ‎#2E6A8E‎ · Rubik · נתוני דוגמה</p>
<div class="g">${items.map(([f, l]) => `<figure><img src="data:image/png;base64,${readFileSync(dir + 'm3-' + f + '.png').toString('base64')}"><figcaption>${l}</figcaption></figure>`).join('')}</div></html>`;
writeFileSync('/tmp/m3-overview.html', html);
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
const p = await b.newPage({ viewport: { width: 6 * 390 + 5 * 28 + 80, height: 1000 }, deviceScaleFactor: 1 });
await p.goto('file:///tmp/m3-overview.html'); await p.waitForTimeout(500);
await p.screenshot({ path: dir + 'm3-overview.png', fullPage: true }); await b.close(); console.log('ok');
