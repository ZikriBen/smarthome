// M3 screenshots. Usage: node scripts/m3-shots.mjs [filter]   (preview server on :4173)
import { chromium } from 'playwright-core';
const BASE = process.env.BASE ?? 'http://127.0.0.1:4173/';
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const M = [390, 844], D = [1280, 800];
export const SHOTS = [
  // name, query, hash, viewport, theme, opts
  ['chat-mobile-light', 'chat=default', 'chat', M, 'light', { bottom: true }],
  ['chat-mobile-dark', 'chat=default', 'chat', M, 'dark', { bottom: true }],
  ['chat-desktop-light', 'chat=default', 'chat', D, 'light', { bottom: true }],
  ['chat-approval-mobile-light', 'chat=approval', 'chat', M, 'light', { scrollTo: '.action-card.pending' }],
  ['chat-otp-mobile-light', 'chat=otp', 'chat', M, 'light', { bottom: true }],
  ['chat-empty-mobile-light', 'chat=empty', 'chat', M, 'light', {}],
  ['chat-offline-mobile-light', 'chat=offline', 'chat', M, 'light', { bottom: true }],
  ['chat-reconnecting-mobile-dark', 'chat=reconnecting', 'chat', M, 'dark', { bottom: true }],
  ['chat-telegram-mobile-light', 'chat=telegram', 'chat', M, 'light', { bottom: true }],
  ['chat-conversations-mobile-light', 'chat=default', 'chat', M, 'light', { click: '.conv-toggle button' }],
  ['login-mobile-light', 'login=default', 'login', M, 'light', {}],
  ['login-mobile-dark', 'login=default', 'login', M, 'dark', {}],
  ['login-desktop-light', 'login=default', 'login', D, 'light', {}],
  ['login-error-mobile-light', 'login=error', 'login', M, 'light', {}],
  ['login-totp-mobile-light', 'login=totp', 'login', M, 'light', {}],
  ['login-locked-mobile-light', 'login=locked', 'login', M, 'light', {}],
  ...['status', 'home', 'media', 'jellyfin', 'smarthome', 'expenses', 'grocery'].flatMap(s => [
    [`${s}-mobile-light`, 'scenario=degraded', s, M, 'light', {}],
    [`${s}-desktop-light`, 'scenario=degraded', s, D, 'light', {}],
  ]),
  ['status-mobile-dark', 'scenario=degraded', 'status', M, 'dark', {}],
  ['expenses-locked-mobile-light', 'scenario=locked', 'expenses', M, 'light', {}],
];
const filter = process.argv[2];
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome', timeout: 30000 });
for (const [name, query, hash, [w, h], theme, o] of SHOTS) {
  if (filter && !name.includes(filter)) continue;
  const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: theme, isMobile: w < 500, hasTouch: w < 500 });
  const p = await ctx.newPage(); p.setDefaultTimeout(15000);
  await p.goto(`${BASE}?${query}&theme=${theme}#${hash}`);
  await p.waitForTimeout(600); await p.evaluate(() => document.fonts.ready);
  if (o.click) { await p.click(o.click); await p.waitForTimeout(400); }
  if (o.bottom) await p.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  if (o.scrollTo) await p.evaluate(sel => { const el = document.querySelector(sel); if (el) window.scrollTo(0, el.getBoundingClientRect().top + scrollY - 140); }, o.scrollTo);
  await p.waitForTimeout(300);
  await p.screenshot({ path: `${OUT}m3-${name}.png` });
  await ctx.close();
}
await b.close(); console.log('done');
