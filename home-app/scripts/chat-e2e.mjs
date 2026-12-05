// End-to-end check of the chat against the mock proxy (?source=http) + keyboard/a11y assertions + screenshots.
// Usage: (vite preview running on :4173, fresh server state) node scripts/chat-e2e.mjs
import { chromium } from 'playwright-core';
const BASE = process.env.BASE ?? 'http://127.0.0.1:4173/';
const OUT = new URL('../screenshots/', import.meta.url).pathname;
const results = []; const ok = (name, cond, extra = '') => { results.push(`${cond ? 'PASS' : 'FAIL'} ${name}${extra ? ' · ' + extra : ''}`); };
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome' });

async function session(viewport, theme, mobile) {
  const ctx = await b.newContext({ viewport, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: theme, isMobile: mobile, hasTouch: mobile });
  const p = await ctx.newPage(); p.setDefaultTimeout(15000);
  p.on('pageerror', e => results.push('PAGEERROR ' + e.message));
  await p.goto(`${BASE}?source=http&theme=${theme}#chat`);
  await p.waitForSelector('.login-card');
  return { ctx, p };
}
async function login(p) {
  await p.getByRole('button', { name: 'שם משתמש וסיסמה' }).click();
  await p.fill('input[name=username]', 'ben'); await p.fill('input[name=password]', 'demo-only');
  await p.getByRole('button', { name: 'המשך' }).click();
  await p.fill('input[autocomplete=one-time-code]', '123456');
  await p.getByRole('button', { name: 'כניסה' }).click();
  await p.waitForSelector('.thread');
}
const api = (p, path, body) => p.evaluate(async ([path, body]) => (await fetch('/api/v1' + path, { method: 'POST', headers: { 'content-type': 'application/json', 'x-csrf-token': document.cookie.match(/hs_csrf=([^;]+)/)?.[1] ?? '' }, body: JSON.stringify(body ?? {}) })).status, [path, body]);
const shot = (p, name) => p.screenshot({ path: `${OUT}m3-${name}.png` });

// ---- mobile light: login, wrong password, send, approval decided in Telegram, reconnect, keyboard ----
{
  const { ctx, p } = await session({ width: 390, height: 844 }, 'light', true);
  await p.getByRole('button', { name: 'שם משתמש וסיסמה' }).click();
  await p.fill('input[name=username]', 'ben'); await p.fill('input[name=password]', 'nope');
  await p.getByRole('button', { name: 'המשך' }).click();
  await p.waitForSelector('.tf.error'); ok('wrong password shows error', (await p.textContent('.tf.error .tf-sup'))?.includes('נותרו 4'));
  await p.getByRole('button', { name: 'חזרה למפתח גישה' }).click();
  await login(p); ok('login via password+TOTP reaches chat', true);
  ok('session cookie is HttpOnly (not readable)', !(await p.evaluate(() => document.cookie)).includes('hs_session'));
  await p.waitForTimeout(400); await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-http-mobile-light');

  // composer placeholder crop for the bidi check
  const comp = await p.$('.composer'); await comp.screenshot({ path: `${OUT}m3-chat-composer-placeholder.png` });
  ok('composer textarea dir=rtl when empty', (await p.getAttribute('#composer-input', 'dir')) === 'rtl');

  // keyboard: "/" focuses composer
  await p.click('.topbar h1'); await p.keyboard.press('/');
  ok('"/" focuses composer', await p.evaluate(() => document.activeElement?.id === 'composer-input'));
  // send + stream + SR announcement
  await p.keyboard.type('מה מצב השרת?'); await p.keyboard.press('Enter');
  ok('Enter sends and keeps focus', await p.evaluate(() => document.activeElement?.id === 'composer-input'));
  await p.waitForSelector('text=· כותב…'); ok('streaming state visible', true);
  await p.waitForFunction(() => document.querySelector('[aria-live="polite"][aria-atomic="true"]')?.textContent?.startsWith('בבא בוט:'), null, { timeout: 15000 });
  ok('completion announced to screen readers', true);
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-http-streamed-mobile-light');

  // stop with Escape
  await p.fill('#composer-input', 'מה מצב השרת שוב?'); await p.keyboard.press('Enter');
  await p.waitForSelector('[aria-label="עצור את התשובה"]'); await p.focus('#composer-input'); await p.keyboard.press('Escape');
  await p.waitForSelector('text=· נעצר'); ok('Escape cancels the run (POST /runs/:id/cancel)', true);

  // approval → decided in Telegram (dev hook) → card closes as "resolved elsewhere"
  await p.fill('#composer-input', 'תפעיל מחדש את jellyfin'); await p.keyboard.press('Enter');
  await p.waitForSelector('.action-card.pending >> text=הפעלה מחדש של Jellyfin');
  const id = await p.evaluate(async () => (await (await fetch('/api/v1/approvals?state=pending')).json()).items.at(-1).id);
  ok('approval request rendered inline', !!id);
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-http-approval-pending-mobile-light');
  ok('telegram decision accepted by mock', (await api(p, `/_mock/telegram-decide/${id}`, { decision: 'approve' })) === 200);
  await p.waitForSelector('text=הוחלט בטלגרם (כפתור)'); ok('web card shows "decided elsewhere" via SSE', true);
  await p.waitForTimeout(300); await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-http-decided-elsewhere-mobile-light');

  // reconnect: server drops all SSE connections → "מתחבר מחדש" → back online
  await api(p, '/_mock/drop-connections');
  await p.waitForSelector('text=מתחבר מחדש…', { timeout: 5000 }).then(() => ok('reconnecting state shown', true), () => ok('reconnecting state shown', false, 'too fast to observe'));
  await shot(p, 'chat-http-reconnecting-mobile-light');
  await p.waitForSelector('text=מחובר · ערוץ האתר', { timeout: 15000 }); ok('reconnected (EventSource retry + Last-Event-ID)', true);

  // focus trap in the conversation sheet
  const toggle = p.getByRole('button', { name: 'שיחות' }).first(); await toggle.click();
  await p.waitForSelector('.sheet'); ok('sheet takes focus', await p.evaluate(() => !!document.activeElement?.closest('.sheet')));
  for (let i = 0; i < 25; i++) await p.keyboard.press('Tab');
  ok('Tab stays inside the sheet', await p.evaluate(() => !!document.activeElement?.closest('.sheet')));
  ok('background is inert', await p.evaluate(() => document.querySelector('.chat-col')?.closest('[inert]') != null));
  await shot(p, 'chat-http-conversations-mobile-light');
  await p.keyboard.press('Escape'); await p.waitForTimeout(200);
  ok('Escape closes sheet and restores focus', await p.evaluate(() => !document.querySelector('.sheet') && document.activeElement?.getAttribute('aria-label') === 'שיחות'));
  await ctx.close();
}
// ---- mobile dark + desktop light (fresh logins, same server state) ----
for (const [vp, theme, mobile, name] of [[{ width: 390, height: 844 }, 'dark', true, 'chat-http-mobile-dark'], [{ width: 1280, height: 800 }, 'light', false, 'chat-http-desktop-light']]) {
  const { ctx, p } = await session(vp, theme, mobile); await login(p);
  await p.waitForTimeout(500); await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, name); await ctx.close();
}

// ---- live activity + token streaming (phase 1) ----
const AC = 'חם בסלון, תבדוק מה עם המזגן';
const announceText = p => p.evaluate(() => document.querySelector('[aria-live="polite"][aria-atomic="true"]')?.textContent ?? '');
async function newChatAndSend(p, text) {
  await p.locator('.topbar .new-chat-top:visible, .conv-pane .new-chat-side:visible').first().click(); await p.waitForSelector('.empty .suggestions');
  await p.fill('#composer-input', text); await p.keyboard.press('Enter');
}
const lastAi = '.msg-ai:last-of-type';
{
  const { ctx, p } = await session({ width: 390, height: 844 }, 'light', true); await login(p);
  const announced = new Set(); const iv = setInterval(async () => { try { announced.add(await announceText(p)); } catch {} }, 100);
  await newChatAndSend(p, AC);
  await p.waitForSelector('.activity.live .act-current >> text=קורא את מצב המזגן');
  ok('activity shows current tool step inline while running', true);
  ok('running activity is collapsed to one line by default', (await p.getAttribute('.activity.live .act-head', 'aria-expanded')) === 'false');
  ok('tool name isolated LTR in the current-step line', (await p.$eval('.act-line .act-tool', el => el.getAttribute('dir') + ':' + el.textContent)) === 'ltr:ha.get_state');
  await p.waitForSelector('.activity.live .act-current >> text=מחפש ברשת');
  await p.click('.activity.live .act-head'); await p.waitForSelector('.act-steps .act-step.running');
  const states = await p.$$eval('.act-step', els => els.map(e => e.className.split(' ').at(-1)));
  ok('expanded timeline: earlier steps succeeded, current one running', states.includes('succeeded') && states.at(-1) === 'running', states.join(','));
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-activity-running-mobile-light');
  ok('step state has a word, not only colour', (await p.textContent('.act-step.running .act-meta')).includes('רץ') && (await p.textContent('.act-step.succeeded .act-meta')).includes('הצליח'));
  ok('secrets in tool args are shown redacted', !!(await p.waitForSelector('.act-sig >> text=[REDACTED]', { timeout: 6000 }).catch(() => null)));
  // streaming: fold the timeline back to the one-line current step, then sample the revealed length while tokens arrive
  await p.click('.activity.live .act-head');
  await p.waitForSelector(`${lastAi} .md-stream`);
  const samples = []; const t0 = Date.now(); let shotDone = false;
  while (Date.now() - t0 < 15000) {
    const st = await p.evaluate(() => { const el = [...document.querySelectorAll('.msg-ai')].at(-1); const md = el?.querySelector('.md-stream'); return { shown: Number(md?.dataset.shown ?? 0), busy: el?.getAttribute('aria-busy') === 'true', caret: !!el?.querySelector('.md-caret') }; });
    if (!st.busy) break; samples.push(st);
    if (!shotDone && st.shown > 120) { shotDone = true; await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-activity-streaming-mobile-light'); }
    await p.waitForTimeout(60);
  }
  const lens = samples.map(s => s.shown); const distinct = new Set(lens).size;
  ok('answer streams token by token (many increasing increments)', distinct >= 8 && lens.every((v, i) => !i || v >= lens[i - 1]), `${distinct} distinct lengths`);
  ok('caret visible while streaming', samples.some(s => s.caret));
  ok('caret gone after completion', !(await p.$(`${lastAi} .md-caret`)));
  ok('streaming screenshot captured mid-answer', shotDone);
  await p.waitForFunction(() => document.querySelector('[aria-live="polite"][aria-atomic="true"]')?.textContent?.startsWith('בבא בוט:'));
  clearInterval(iv); announced.add(await announceText(p));
  const ann = [...announced];
  ok('aria-live announced step changes politely', ann.some(a => a.startsWith('מפעיל כלי:')), ann.filter(a => a.startsWith('מפעיל')).length + ' step announcements');
  ok('aria-live announced the answer once, never partial tokens', ann.filter(a => a.startsWith('בבא בוט:')).length === 1, ann.filter(a => a.startsWith('בבא בוט:')).length + ' answer announcements');
  // collapse
  await p.waitForSelector('.activity.done');
  ok('after completion activity collapses', (await p.getAttribute(`${lastAi} .act-head`, 'aria-expanded')) === 'false' && await p.$eval(`${lastAi} .act-panel`, el => el.hidden));
  const sum = (await p.textContent(`${lastAi} .act-line`)).trim();
  ok('one-line summary "חשב N שנ׳ · 3 כלים"', /^חשב [\d.]+ שנ׳ · 3 כלים · בקשת אישור$/.test(sum), sum);
  await p.evaluate(() => { const el = document.querySelector('.msg-ai:last-of-type'); scrollTo(0, el.getBoundingClientRect().top + scrollY - 80); }); await shot(p, 'chat-activity-collapsed-mobile-light');
  await p.click(`${lastAi} .act-head`);
  ok('summary expands to all steps', (await p.$$(`${lastAi} .act-step`)).length === 6);
  const href = await p.getAttribute(`${lastAi} .act-link`, 'href');
  ok('tool step links to its approval card', !!href && !!(await p.$(href)), href);
  await p.click(`${lastAi} .act-link`); await p.waitForTimeout(400);
  ok('approval link moves focus to the card', await p.evaluate(h => !!document.activeElement?.closest(h), href));
  ok('approval card names the tool that asked', (await p.textContent(`${href} .eyebrow`)).includes('cc.ac_ir_reset'));
  // history reload keeps the collapsed summary
  await p.reload(); await p.waitForSelector('.thread'); await p.waitForSelector('.activity.done');
  ok('activity persists in history (collapsed)', /3 כלים/.test(await p.textContent('.msg-ai:last-of-type .act-line')));
  await ctx.close();
}
// expanded, dark
{
  const { ctx, p } = await session({ width: 390, height: 844 }, 'dark', true); await login(p);
  await newChatAndSend(p, AC); await p.waitForSelector('.activity.done', { timeout: 25000 });
  await p.click(`${lastAi} .act-head`); await p.waitForTimeout(300);
  await p.evaluate(() => { const el = document.querySelector('.msg-ai:last-of-type .activity'); scrollTo(0, el.getBoundingClientRect().top + scrollY - 72); });
  await shot(p, 'chat-activity-expanded-mobile-dark'); await ctx.close();
}
// desktop: running expanded, then finished
{
  const { ctx, p } = await session({ width: 1280, height: 800 }, 'light', false); await login(p);
  await newChatAndSend(p, AC); await p.waitForSelector('.activity.live .act-current >> text=מחפש ברשת');
  await p.click('.activity.live .act-head'); await p.waitForTimeout(300); await shot(p, 'chat-activity-running-desktop-light');
  await p.waitForSelector('.activity.done', { timeout: 25000 }); await p.click(`${lastAi} .act-head`); await p.waitForTimeout(300);
  await p.evaluate(() => scrollTo(0, document.body.scrollHeight)); await shot(p, 'chat-activity-desktop-light'); await ctx.close();
}
// reduced motion: no smoothing, static caret, no step animation; failed tool + fallback phases
{
  const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, locale: 'he-IL', timezoneId: 'Asia/Jerusalem', colorScheme: 'light', isMobile: true, hasTouch: true, reducedMotion: 'reduce' });
  const p = await ctx.newPage(); p.setDefaultTimeout(15000); p.on('pageerror', e => results.push('PAGEERROR ' + e.message));
  await p.goto(`${BASE}?source=http&theme=light#chat`); await p.waitForSelector('.login-card'); await login(p);
  await newChatAndSend(p, 'מה מצב השרת?');
  await p.waitForSelector(`${lastAi} .md-caret`);
  const rm = await p.evaluate(() => { const c = document.querySelector('.msg-ai:last-of-type .md-caret'); const md = document.querySelector('.msg-ai:last-of-type .md-stream'); return { anim: getComputedStyle(c).animationName, shown: md.dataset.shown, rec: md.dataset.received }; });
  ok('reduced motion: caret does not blink', rm.anim === 'none', rm.anim);
  ok('reduced motion: text shown exactly as received (no smoothing)', rm.shown === rm.rec, `${rm.shown}/${rm.rec}`);
  await p.click(`${lastAi} .act-head`).catch(() => {});
  ok('reduced motion: steps not animated', await p.evaluate(() => [...document.querySelectorAll('.act-step')].every(s => getComputedStyle(s).animationName === 'none')));
  await p.waitForSelector('.activity.done');
  await p.fill('#composer-input', 'תבדוק שגיאה בקונטיינרים'); await p.keyboard.press('Enter');
  await p.waitForSelector('text=התשובה לא הושלמה');
  ok('failed tool shows "נכשל" + error in summary', (await p.textContent(`${lastAi} .act-line`)).includes('נכשל'));
  const nAi = (await p.$$('.msg-ai')).length;
  await p.fill('#composer-input', 'תענה פשוט: מה המצב?'); await p.keyboard.press('Enter');
  await p.waitForFunction(n => { const a = [...document.querySelectorAll('.msg-ai')]; return a.length > n && a.at(-1).querySelector('.activity.done'); }, nAi, { timeout: 15000 });
  await p.click(`${lastAi} .act-head`);
  ok('fallback (final-text-only upstream): phases + synthesized step labelled', (await p.textContent(`${lastAi} .act-steps`)).includes('לפי לוג Command Center'));
  await ctx.close();
}
// ---- auth required: no cookie → login screen; locked after 5 failures ----
{
  const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const p = await ctx.newPage(); await p.goto(`${BASE}?source=http&theme=light#status`);
  ok('unauthenticated → login', !!(await p.waitForSelector('.login-card')));
  await p.getByRole('button', { name: 'שם משתמש וסיסמה' }).click();
  for (let i = 0; i < 5; i++) { await p.fill('input[name=username]', 'mallory'); await p.fill('input[name=password]', 'x' + i); await p.getByRole('button', { name: 'המשך' }).click(); await p.waitForTimeout(150); }
  await p.waitForSelector('text=ננעלה'); ok('lockout after 5 failures (423 + retryAfter)', true);
  await shot(p, 'login-http-locked-mobile-light'); await ctx.close();
}
await b.close();
console.log(results.join('\n'));
