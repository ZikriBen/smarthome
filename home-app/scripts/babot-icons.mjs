// בבא בוט app icons (Ben 18:03): the glyph from src/ds/babot.svg on the light-blue rounded tile (M3 primary-container,
// glyph on-primary-container). Large (icon.svg, 192, 512, maskable-safe ≤62%) = the original strokes; small (favicon.svg, 16/24/32)
// = pixel-fit variant: glyph fills more of the tile, strokes 2.5, eyes r 1.35, smile simplified. Renders PNGs with headless Chrome
// and an inspection sheet (SHEET=path).
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
const require = createRequire('/workspace/home-app/package.json');
const { chromium } = require('playwright-core');
const P = new URL('../public/', import.meta.url).pathname;
const TILE = '#aadaff', INK = '#164e6c';
const glyph = readFileSync(new URL('../src/ds/babot.svg', import.meta.url), 'utf8').replace(/<svg[^>]*>|<\/svg>/g, '').trim();
// large: 512 tile, glyph 24u scaled to 300 px (≈59 %), centred
const big = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" fill="${TILE}"/>` +
  `<g transform="translate(106 104) scale(12.5)" fill="none" stroke="${INK}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" color="${INK}">${glyph}</g></svg>`;
// small: 24u tile, glyph at ~92 %, heavier strokes, simpler beard scallops and mouth
const small = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="5.5" fill="${TILE}"/>` +
  `<g transform="translate(1 1.1) scale(.917)" fill="none" stroke="${INK}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">` +
  `<path d="M12 2.6v1.8"/><path d="M5 12.2V7.6a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v4.6"/><path d="M2.9 8v2.6M21.1 8v2.6"/>` +
  `<circle cx="9.2" cy="8.9" r="1.35" fill="${INK}" stroke="none"/><circle cx="14.8" cy="8.9" r="1.35" fill="${INK}" stroke="none"/>` +
  `<path d="M5 12.2c0 2 .8 3.4 2.2 4.4.6 2.4 2.5 4.6 4.8 4.6s4.2-2.2 4.8-4.6c1.4-1 2.2-2.4 2.2-4.4"/><path d="M8.8 13c2.1 1.2 4.3 1.2 6.4 0"/></g></svg>`;
writeFileSync(P + 'icon.svg', big + '\n'); writeFileSync(P + 'favicon.svg', small + '\n');
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
const render = async (svg, s, out) => { const p = await b.newPage({ viewport: { width: s, height: s } });
  await p.setContent(`<style>html,body{margin:0}svg{width:${s}px;height:${s}px;display:block}</style>${svg}`); await p.screenshot({ path: out, omitBackground: true }); await p.close(); };
for (const s of [192, 512]) await render(big, s, `${P}icon-${s}.png`);
for (const s of [16, 24, 32]) await render(small, s, `${P}favicon-${s}.png`);
if (process.env.SHEET) {   // inspection sheet: every size at 1:1 and ×8 (nearest-neighbour), light + dark page
  const img = f => 'data:image/png;base64,' + readFileSync(P + f).toString('base64');
  const cells = [['favicon-16.png', 16], ['favicon-24.png', 24], ['favicon-32.png', 32], ['icon-192.png', 192], ['icon-512.png', 512]];
  const row = bg => `<div style="background:${bg};padding:16px;display:flex;gap:28px;align-items:flex-end">` + cells.map(([f, s]) =>
    `<figure style="margin:0;text-align:center;font:12px system-ui;color:${bg === '#fff' ? '#333' : '#ddd'}"><img src="${img(f)}" width="${s}" height="${s}">` +
    (s <= 32 ? `<br><img src="${img(f)}" width="${s * 8}" height="${s * 8}" style="image-rendering:pixelated;margin-top:6px">` : '') + `<figcaption>${f} (${s}px${s <= 32 ? ', 1:1 + ×8' : ''})</figcaption></figure>`).join('') + '</div>';
  const p = await b.newPage({ viewport: { width: 1500, height: 900 } }); await p.setContent(`<body style="margin:0">${row('#fff')}${row('#111418')}</body>`);
  await p.screenshot({ path: process.env.SHEET, fullPage: true });
}
await b.close(); console.log('icons written to', P);
