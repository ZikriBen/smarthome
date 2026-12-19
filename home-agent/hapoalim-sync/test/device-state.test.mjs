// hapoalim-fix-r1 (bug B): device-trust state, OTP-vs-captcha classification, redaction. No network.
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import path from "node:path";
import { PassThrough } from "node:stream";
import { after, describe, test } from "node:test";

import { envOptions, runAuto } from "../auto.mjs";
import { LIMITS, sanitizeState } from "../lib/device-state.mjs";
import { fakeBank } from "../lib/fake-bank.mjs";
import { createLineReader, makeEmitter } from "../lib/protocol.mjs";
import { classifyLogin } from "../lib/session.mjs";
import { mountType } from "../lib/summary.mjs";

const NOW = Date.UTC(2026, 11, 6, 4, 15);           // 2026-12-06 06:15 Asia/Jerusalem
const SEC = NOW / 1000;
const SECRET = "DEVTRUST-0123456789-abcdefXYZ";       // fake cookie value; must never appear in report/events
const cookie = (o = {}) => ({ name: "devtrust", value: SECRET, domain: ".bankhapoalim.co.il", path: "/",
  expires: SEC + 30 * 86400, httpOnly: true, secure: true, sameSite: "Lax", ...o });
const state = (o = {}) => ({ v: 1, savedAt: NOW - 86400000, cookies: [cookie()], localStorage: {}, ...o });

describe("sanitizeState", () => {
  test("keeps a persistent bank cookie", () => {
    const r = sanitizeState(state(), { now: NOW });
    assert.equal(r.reason, "ok");
    assert.equal(r.state.cookies.length, 1);
    assert.equal(r.state.cookies[0].value, SECRET);
  });
  test("absent / garbage / old / future", () => {
    assert.equal(sanitizeState(undefined, { now: NOW }).reason, "none");
    assert.equal(sanitizeState("x", { now: NOW }).reason, "corrupt");
    assert.equal(sanitizeState({ v: 2, cookies: [] }, { now: NOW }).reason, "corrupt");
    assert.equal(sanitizeState(state({ savedAt: "nope" }), { now: NOW }).reason, "corrupt");
    assert.equal(sanitizeState(state({ savedAt: NOW + 86400000 }), { now: NOW }).reason, "corrupt");
    assert.equal(sanitizeState(state({ savedAt: NOW - 91 * 86400000 }), { now: NOW }).reason, "expired");
    assert.equal(sanitizeState(state({ savedAt: NOW - 91 * 86400000 }), { now: NOW, maxAgeDays: 120 }).reason, "ok");
  });
  test("only bankhapoalim cookies; never other hosts or look-alikes", () => {
    const r = sanitizeState(state({ cookies: [
      cookie({ domain: "evil.com" }), cookie({ domain: "bankhapoalim.co.il.evil.com" }),
      cookie({ domain: "xbankhapoalim.co.il" }), cookie({ name: "ok", domain: "login.bankhapoalim.co.il" })] }),
    { now: NOW });
    assert.deepEqual(r.state.cookies.map((c) => c.name), ["ok"]);
  });
  test("session cookies dropped unless opted in; expired cookies dropped; bad bytes dropped", () => {
    const cs = [cookie({ name: "s", expires: -1, session: true }), cookie({ name: "old", expires: SEC - 1 }),
      cookie({ name: "ctl", value: "a\nb" }), cookie({ name: "big", value: "x".repeat(LIMITS.valueLen + 1) })];
    assert.equal(sanitizeState(state({ cookies: cs }), { now: NOW }).reason, "empty");
    const r = sanitizeState(state({ cookies: cs }), { now: NOW, sessionCookies: true });
    assert.deepEqual(r.state.cookies.map((c) => c.name), ["s"]);
  });
  test("caps: cookie count and duplicates", () => {
    const many = Array.from({ length: LIMITS.cookies + 50 }, (_, i) => cookie({ name: `c${i}` }));
    many.push(cookie({ name: "c0" }));
    assert.equal(sanitizeState(state({ cookies: many }), { now: NOW }).state.cookies.length, LIMITS.cookies);
  });
  test("localStorage only for https bank origins", () => {
    const r = sanitizeState(state({ localStorage: {
      "https://login.bankhapoalim.co.il": { k: "v" }, "http://login.bankhapoalim.co.il": { k: "v" },
      "https://evil.com": { k: "v" } } }), { now: NOW });
    assert.deepEqual(Object.keys(r.state.localStorage), ["https://login.bankhapoalim.co.il"]);
  });
});

describe("classifyLogin precedence (captcha heuristic no longer masks the OTP outcome)", () => {
  const base = { progress: { loginPage: true, submitted: true }, otpAsked: true, captchaSeen: true };
  test("our OTP timeout beats a captcha script on the page", () => {
    assert.equal(classifyLogin({ ...base, otpFailure: "OTP_TIMEOUT" }).status, "OTP_TIMEOUT");
  });
  test("library OTP_* message beats captcha", () => {
    assert.equal(classifyLogin({ ...base, thrown: new Error("OTP_REJECTED: wrong") }).status, "OTP_REJECTED");
  });
  test("OTP asked, no answer, captcha markup -> OTP_NO_RESULT", () => {
    assert.equal(classifyLogin(base).status, "OTP_NO_RESULT");
  });
  test("credential answer beats captcha", () => {
    assert.equal(classifyLogin({ ...base, otpAsked: false, loginResult: { errorType: "INVALID_PASSWORD" } }).status,
      "INVALID_PASSWORD");
  });
  test("no OTP step and captcha -> still CAPTCHA_OR_BLOCK", () => {
    assert.equal(classifyLogin({ ...base, otpAsked: false }).status, "CAPTCHA_OR_BLOCK");
    assert.equal(classifyLogin({ progress: { captcha: true }, otpAsked: false }).status, "CAPTCHA_OR_BLOCK");
  });
  test("unchanged: no login page -> LOGIN_PAGE_FAILED; else LOGIN_UNKNOWN", () => {
    assert.equal(classifyLogin({ progress: {}, otpAsked: false }).status, "LOGIN_PAGE_FAILED");
    assert.equal(classifyLogin({ progress: { loginPage: true, submitted: true }, otpAsked: false }).status,
      "LOGIN_UNKNOWN");
  });
});

describe("envOptions", () => {
  test("OTP wait default and cap follow the runner (240+30 s, max 290+30)", () => {
    assert.equal(envOptions({}).otpWaitMs, 270_000);
    assert.equal(envOptions({ HAPOALIM_OTP_WAIT_MS: "320000" }).otpWaitMs, 320_000);
    assert.equal(envOptions({ HAPOALIM_OTP_WAIT_MS: "999999" }).otpWaitMs, 270_000);
    assert.equal(envOptions({}).deviceState, true);
    assert.equal(envOptions({ HAPOALIM_DEVICE_STATE: "0" }).deviceState, false);
  });
});

// ---------------------------------------------------------------- e2e with the fake bank (offline Chrome)
const CHROME = [process.env.CHROMIUM_PATH, "/usr/bin/google-chrome", "/usr/bin/chromium"].find((p) => p && existsSync(p));
const TMPFS = [process.env.POC_TEST_TMPFS, "/dev/shm", "/tmp"].find((d) => d && existsSync(d) && mountType(d) === "tmpfs");
const OFFLINE = ["--proxy-server=http://127.0.0.1:9", "--host-resolver-rules=MAP * ~NOTFOUND"];
const made = [];
after(() => made.forEach((d) => rmSync(d, { recursive: true, force: true })));
let libs = null;
try {
  libs = { puppeteer: (await import("puppeteer")).default, ...(await import("israeli-bank-scrapers")) };
} catch { /* deps not installed: e2e skipped */ }
const skip = !(CHROME && TMPFS && libs) && "needs chrome, a tmpfs and node_modules";

async function drive({ otp = "246810", firstLineExtra = {}, scenario = { otp: true }, opts = {} }) {
  const bank = fakeBank(scenario);
  const input = new PassThrough();
  const lines = createLineReader(input);
  const raw = [];
  const emit = makeEmitter((s) => {
    raw.push(s);
    const ev = JSON.parse(s);
    if (ev.event === "otp_needed") setTimeout(() => input.write(`${JSON.stringify(otp ? { otp } : { otp: null, error: "OTP_TIMEOUT" })}\n`), 50);
  });
  const profileDir = mkdtempSync(path.join(TMPFS, "hfx-dev-"));
  made.push(profileDir);
  const run = runAuto({
    lines, emit, puppeteer: libs.puppeteer, CompanyTypes: libs.CompanyTypes, createScraper: (o) => libs.createScraper(o),
    executablePath: CHROME, profileDir, responder: bank.responder, extraLaunchArgs: OFFLINE,
    allowedHosts: [/^(?:[a-z0-9-]+\.)*bankhapoalim\.co\.il$/i], requireTmpfs: true, loginTimeoutMs: 15_000,
  }, { otpWaitMs: 10_000, loginTimeoutMs: 15_000, maskAccounts: true, defaultDays: 45, extraHosts: "",
    deviceState: true, deviceStateMaxDays: 90, ...opts });
  input.write(`${JSON.stringify({ userCode: "FAKEU", password: "fakepw-secret", actions: [{ name: "checking_transactions" }], ...firstLineExtra })}\n`);
  const out = await run;
  lines.close();
  return { ...out, raw, bank };
}

function assertClean(text) {
  for (const s of [SECRET, "246810", "fakepw-secret", "FAKEU"]) assert.ok(!text.includes(s), `leaked ${s.slice(0, 3)}…`);
}

describe("e2e device state", { skip }, () => {
  test("restored cookie survives the run and comes back top-level only; report has counts only", async () => {
    const live = { ...state(), savedAt: Date.now() - 3600_000,
      cookies: [cookie({ expires: Date.now() / 1000 + 30 * 86400 })] };
    const { report, deviceState, raw } = await drive({ firstLineExtra: { deviceState: live } });
    assert.equal(report.status, "DONE");
    assert.equal(report.deviceState, "restored");
    assert.equal(report.deviceCookiesRestored, 1);
    assert.ok(report.deviceCookiesSaved >= 1);
    assert.ok(deviceState.cookies.some((c) => c.name === "devtrust" && c.value === SECRET));
    assertClean(JSON.stringify(report));
    assertClean(raw.join(""));                       // otp_needed etc. never carry secrets
    assert.ok(!("deviceState" in report && typeof report.deviceState === "object"));
  });

  test("corrupt state -> fresh device, run continues; OTP timeout is OTP_TIMEOUT, no capture", async () => {
    const { report, deviceState, raw } = await drive({ otp: null, firstLineExtra: { deviceState: { v: 1, cookies: "x" } } });
    assert.equal(report.deviceState, "corrupt");
    assert.equal(report.status, "OTP_TIMEOUT");
    assert.equal(report.stopForToday, true);
    assert.equal(report.deviceCookiesSaved, 0);
    assert.equal(deviceState, undefined);
    assertClean(JSON.stringify(report) + raw.join(""));
  });

  test("disabled -> neither restored nor captured", async () => {
    const { report, deviceState } = await drive({ firstLineExtra: { deviceState: state() }, opts: { deviceState: false } });
    assert.equal(report.status, "DONE");
    assert.equal(report.deviceState, "disabled");
    assert.equal(deviceState, undefined);
  });
});
