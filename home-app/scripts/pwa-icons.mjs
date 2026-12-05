// pwa-install-r1: render the installable-app icons (house glyph, seed #2E6A8E) with headless Chrome.
// Output names stay inside pubauth's EXISTING public static allowlist (/(icon(-192|-512)?|favicon(-16|-24|-32)?)\.(png|svg)), so the
// public (Funnel) origin serves them without any pubauth change:
//   icon-192.png  192  purpose any       (rounded square, transparent corners)
//   icon-512.png  512  purpose any
//   icon.png      512  purpose maskable  (full bleed, glyph inside the 80% safe circle)
//   favicon.png   180  apple-touch-icon  (full bleed, opaque: iOS rounds the corners itself)
// pwa-install-r2: the SIGNED-IN app's tab icons move from the old בבא בוט head to the same house, under names that only the existing
// member/owner regex passes (pubauth.py:137), NOT the anonymous login-page art (ANON_FILES: icon.svg favicon.svg favicon-16/32.png stay
// the בבא בוט files, unchanged: the login page is pubauth's and is deferred with the login-page proposal):
//   favicon-32.svg  vector tab icon (rounded tile)      favicon-24.png  24 px tab icon (bolder glyph, no window dot)
//   (+ icon-192.png 'any' is also linked as a large tab/bookmark icon)
// usage: node scripts/pwa-icons.mjs [outDir=public]
import { chromium } from 'playwright-core';
const out = new URL(`../${process.argv[2] ?? 'public'}/`, import.meta.url).pathname;
const SEED = '#2E6A8E', ON = '#F5F9FF', ACC = '#AADAFF';   // seed, on-primary (light), primary-container (light)
// the house on a 100x100 grid: one rounded pentagon (stroke-linejoin round = Expressive soft corners), the door is a cut-out in the seed colour,
// a small primary-container window dot. bbox x 14..86, y 13..86 (73 units).
const houseT = (dot) => `<path d="M50 16 L84 44 L84 82 L16 82 L16 44 Z" fill="${ON}" stroke="${ON}" stroke-width="8" stroke-linejoin="round"/>
  <path d="M41 87 V66 a9 9 0 0 1 18 0 V87 Z" fill="${SEED}"/>${dot ? `<circle cx="50" cy="45" r="6" fill="${ACC}"/>` : ''}`;
const house = `<path d="M50 16 L84 44 L84 82 L16 82 L16 44 Z" fill="${ON}" stroke="${ON}" stroke-width="8" stroke-linejoin="round"/>
  <path d="M41 87 V66 a9 9 0 0 1 18 0 V87 Z" fill="${SEED}"/><circle cx="50" cy="45" r="6" fill="${ACC}"/>`;
const svg = ({ size, full, scale, dot = true }) => {
  const g = 100 * scale, off = (size - g) / 2 + (full ? 0 : 0);
  const bg = full ? `<rect width="${size}" height="${size}" fill="${SEED}"/>` : `<rect width="${size}" height="${size}" rx="${size * 0.225}" fill="${SEED}"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">${bg}<g transform="translate(${off} ${off + size * 0.01}) scale(${scale})">${houseT(dot)}</g></svg>`;
};
// any: glyph ~ 62% of the tile; maskable: glyph ~ 48% (73u * scale <= 0.8 * size circle with margin); apple: ~ 58% (iOS squircle, no mask)
const ICONS = [['icon-192.png', 192, false, 192 * 0.0085], ['icon-512.png', 512, false, 512 * 0.0085], ['icon.png', 512, true, 512 * 0.0066], ['favicon.png', 180, true, 180 * 0.008]];
// small tab sizes: glyph ~ 70% of the tile, door kept, window dot dropped (it would be a sub-pixel smudge)
ICONS.push(['favicon-24.png', 24, false, 24 * 0.0095, false]);
import { writeFileSync } from 'node:fs';
writeFileSync(out + 'favicon-32.svg', svg({ size: 24, full: false, scale: 24 * 0.0092, dot: true }).replace(/ width="24" height="24"/, '') + '\n');
console.log('wrote favicon-32.svg (vector)');
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });
for (const [name, size, full, scale, dot = true] of ICONS) {
  const p = await b.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 1 });
  await p.setContent(`<style>html,body{margin:0;background:transparent}svg{display:block}</style>${svg({ size, full, scale, dot })}`);
  await p.screenshot({ path: out + name, omitBackground: !full });
  console.log('wrote', name, size, full ? 'opaque full-bleed' : 'rounded, transparent corners');
}
await b.close();
