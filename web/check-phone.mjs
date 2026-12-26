// What check.js leaves out, at phone size: a first month approved, saving offline, two tabs, a page closed
// mid-save, a crash inside the app, a start that fails, and every main page with demo data in both languages and themes.
// Usage: python web/build.py, (cd web && npm install) once, then: PYTHON=python3 node web/check-phone.mjs
// SHOTS=<folder> keeps screenshots.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { webcrypto } from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { chromium } from 'playwright';

const PASSPHRASE = 'correct horse battery';
const PAGES = ['/', '/accounts', '/session', '/goals', '/returns', '/networth', '/year', '/settings', '/calculator'];
const { SHOTS } = process.env;
const python = process.env.PYTHON || 'python3';
const root = path.join(import.meta.dirname, '..');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'alloc-phone-'));
const sleep = ms => new Promise(r => setTimeout(r, ms));
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });

/** A backup file holding the demo database, locked as web/keys.js and web/store.js do it. */
async function demoBackup() {
  const db = path.join(tmp, 'demo.db');
  execFileSync(python, ['-m', 'scripts.seed_demo'], { cwd: root, env: { ...process.env, FD_DB_PATH: db }, stdio: 'ignore' });
  // An in-memory copy of a database in WAL mode can't be opened.
  execFileSync(python, ['-c', 'import sqlite3,sys; sqlite3.connect(sys.argv[1]).execute("PRAGMA journal_mode=DELETE")', db]);
  const { subtle } = webcrypto;
  const salt = webcrypto.getRandomValues(new Uint8Array(16)), nonce = webcrypto.getRandomValues(new Uint8Array(12));
  const data = await subtle.generateKey({ name: 'AES-GCM', length: 256 }, true, ['encrypt']);
  const base = await subtle.importKey('raw', Buffer.from(PASSPHRASE), 'PBKDF2', false, ['deriveKey']);
  const wrapper = await subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: 600000 }, base,
    { name: 'AES-KW', length: 256 }, false, ['wrapKey']);
  const sealed = Buffer.concat([Buffer.from([1]), nonce,
    Buffer.from(await subtle.encrypt({ name: 'AES-GCM', iv: nonce }, data, fs.readFileSync(db)))]);
  const wrapped = Buffer.from(await subtle.wrapKey('raw', data, wrapper, 'AES-KW')).toString('base64');
  return JSON.stringify({ format: 'alloc-backup', version: 1, db: sealed.toString('base64'),
    keys: { version: 1, passphrase: { salt: Buffer.from(salt).toString('base64'), iterations: 600000, wrapped } } });
}

// A copy of the build; only here the worker runs a line of Python when asked, to break the app,
// and a file named break-start in the browser's storage makes the start fail.
const site = path.join(tmp, 'site');
fs.cpSync(path.join(import.meta.dirname, 'dist'), site, { recursive: true });
const workerJs = path.join(site, 'worker.js');
fs.writeFileSync(workerJs, fs.readFileSync(workerJs, 'utf8').replace('const py = await', 'py = await')
  .replace('async function start() {', 'let py;\nasync function start() {').replace('if (data.key) return',
    `if (data.check) return turn(async () => py.runPython(data.check)).then(() => reply(), failed);
  if (data.key) return`).replace("py.globals.get('start')(", `if (await (await navigator.storage.getDirectory()).getFileHandle('break-start').then(() => true, () => false))
    py.runPython('raise RuntimeError("the upgrade failed")');
  py.globals.get('start')(`));
const port = await new Promise(resolve => {
  const s = net.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => resolve(port)); });
});
const server = spawn(python, ['-m', 'http.server', String(port), '--bind', '127.0.0.1', '--directory', site], { stdio: 'ignore' });
const origin = `http://localhost:${port}`;

let browser;
const problems = [];
const found = [];  // failed checks that don't stop the rest
const check = (ok, text) => { console.log(`${ok ? 'OK' : 'FAIL'} ${text}`); if (!ok) found.push(text); };

async function phone() {
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, hasTouch: true, isMobile: true });
  await context.addInitScript(() => {
    try { localStorage.lang ||= 'en'; } catch { /* a new tab's about:blank has no storage */ }
    const Real = Worker;
    window.Worker = class extends Real { constructor(...a) { super(...a); window.appWorker = this; } };
  });
  const watch = page => {
    page.on('pageerror', e => problems.push(`page error: ${e.message} ${e.stack?.split("\n").slice(1, 3).join(" ")} [${page.frames().map(f => f.url().replace(origin, "")).join(",")}]`));
    page.on('console', m => { if (m.type() === 'error' || /Content Security Policy/.test(m.text())) problems.push(`console: ${m.text()}`); });
    page.on('requestfailed', r => problems.push(`request failed: ${r.url().replace(origin, '')}`));
    page.on('response', r => { if (r.status() >= 400) problems.push(`${r.status()}: ${r.url().replace(origin, '')}`); });
  };
  context.on('page', watch);
  return context;
}

function screens(page) {
  const gate = page.frameLocator('#unlock');
  const app = page.frameLocator('#page');
  const ready = () => page.waitForFunction(() => {
    const s = document.getElementById('status').textContent;
    return /^(Failed|Something went wrong)/.test(s) || (!s && document.getElementById('page').dataset.url);
  }, null, { timeout: 60000 });
  const settled = async () => { await ready(); assert.equal(await page.textContent('#status'), ''); };
  const button = name => gate.getByRole('button', { name, exact: true });
  const unlock = async () => {
    await gate.locator('#open-passphrase input').fill(PASSPHRASE);
    await button('Unlock').click();
    await settled();
  };
  // A link of our own reaches any page; wait for the frame to be replaced before looking at it.
  const visit = async url => {
    await app.locator('body').evaluate((body, url) => {
      body.dataset.old = '1';
      body.insertAdjacentHTML('beforeend', `<a id="go" href="${url}">go</a>`);
      body.querySelector('#go').click();
    }, url);
    await page.waitForFunction(() => /^(Failed|Something went wrong)/.test(document.getElementById('status').textContent)
      || (!document.getElementById('status').textContent && !document.getElementById('page').contentDocument?.body?.dataset.old
        && document.getElementById('page').contentDocument?.querySelector('main')), null, { timeout: 60000 });
  };
  const post = (url, fields) => app.locator('body').evaluate((body, [url, fields]) =>
    fetch(url, { method: 'POST', body: new URLSearchParams(fields) }).then(r => r.status), [url, fields]);
  const text = url => app.locator('body').evaluate((body, url) => fetch(url).then(r => r.text()), url);
  const python = code => page.evaluate(code => new Promise(resolve => {
    const done = ({ data }) => { if (data.id === 'check') { window.appWorker.removeEventListener('message', done); resolve(data.error || ''); } };
    window.appWorker.addEventListener('message', done);
    window.appWorker.postMessage({ id: 'check', check: code });
  }), code);
  const shot = name => SHOTS && page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
  const language = lang => page.evaluate(lang => { localStorage.lang = lang; dispatchEvent(new Event('storage')); }, lang);
  // A screenshot in both languages; the Hebrew must have no English left in `selector`.
  const bilingual = async (name, selector) => {
    await shot(`${name}-en`);
    await language('he');
    assert.doesNotMatch((await page.textContent(selector)).replaceAll('Alloc', ''), /[A-Za-z]/, `${name} in Hebrew`);
    await shot(`${name}-he`);
    await language('en');
  };
  return { gate, app, ready, settled, button, unlock, visit, post, text, python, shot, bilingual };
}

try {
  const backup = await demoBackup();
  await sleep(500);
  browser = await chromium.launch();

  // 1. Nothing to first approved month, then offline.
  {
    const context = await phone();
    const page = await context.newPage();
    const { gate, app, settled, button, unlock, visit, post, text, shot } = screens(page);
    const began = Date.now();
    await page.goto(origin);
    await gate.locator('#new-passphrase').waitFor();
    console.log(`time first load to the first screen: ${Date.now() - began} ms`);
    await page.evaluate(() => navigator.serviceWorker.ready);
    console.log(`time until it is kept for offline use: ${Date.now() - began} ms`);
    await gate.locator('#new-passphrase [name="passphrase"]').fill(PASSPHRASE);
    await gate.locator('#new-passphrase [name="again"]').fill(PASSPHRASE);
    await button('Continue').click();
    await settled();
    await app.getByRole('button', { name: /Skip setup/ }).click();
    await settled();
    assert.equal(await post('/accounts', { name: 'Zebra cash', bucket: 'emergency', balance: '1,000' }), 200);
    assert.equal(await post('/goals', { name: 'Zebra goal', target_amount: '12,345', bucket: 'long_term' }), 200);
    const month = new Date().toLocaleDateString('sv').slice(0, 7);
    await visit(`/session/${month}?step=amount`);
    await app.locator('#savings_amount').fill('5,000');
    await app.locator('#savings_amount').press('Enter');
    await settled();
    const sure = app.getByRole('button', { name: "Yes, it's right" });
    if (await sure.count()) { await sure.click(); await settled(); }
    await app.locator('form[action$="/plan"] button.primary').first().click();  // the split
    await settled();
    await visit(`/session/${month}?step=approve`);
    await app.locator(`form[action="/session/${month}/approve"] button`).click();
    await settled();
    const approved = () => text(`/session/${month}?step=approve`).then(t => !t.includes(`action="/session/${month}/approve"`));
    await visit('/');
    assert(await approved(), 'the month is approved');
    await page.reload();
    await unlock();
    assert(await approved() && (await text('/goals')).includes('Zebra goal'));
    await shot('first-month');
    console.log('OK first visit to an approved month, still there after a reload');

    await context.setOffline(true);
    await page.reload();
    await unlock();
    assert.equal(await post('/goals', { name: 'Offline goal', target_amount: '100', bucket: 'long_term' }), 200);
    await page.reload();
    await unlock();
    assert((await text('/goals')).includes('Offline goal'));
    for (const url of PAGES) await visit(url);
    assert.equal(await page.textContent('#status'), '');
    console.log('OK with the network off: opens, saves, keeps it, and every main page opens');
    await context.setOffline(false);

    const second = await context.newPage();
    await second.goto(origin);
    await second.locator('#status').filter({ hasText: 'open in another tab' }).waitFor();
    assert.equal(await second.locator('#unlock').count(), 0);
    await page.close();
    await second.frameLocator('#unlock').locator('#open-passphrase').waitFor();
    console.log('OK a second tab waits, and takes over when the first one closes');
    await context.close();
  }

  // 2. Demo data through a restore, then every page.
  const context = await phone();
  let page = await context.newPage();
  let s = screens(page);
  await page.goto(origin);
  await s.button('Start from a backup file').click();
  await s.gate.locator('#backup-file').setInputFiles({ name: 'demo.alloc', mimeType: 'application/octet-stream', buffer: Buffer.from(backup) });
  await s.unlock();
  await page.reload();
  let began = Date.now();
  await s.unlock();
  console.log(`time unlock to the Overview (demo data): ${Date.now() - began} ms`);
  assert((await s.text('/goals')).includes('Demo Holiday'));
  console.log('OK the demo data restores into an empty browser');

  const wide = new Set(), failed = new Set(), times = {};
  for (const [lang, theme] of [['en', 'dark'], ['en', 'light'], ['he', 'dark'], ['he', 'light']]) {
    await page.evaluate(theme => { localStorage['fd-theme'] = theme; }, theme);
    await s.post('/settings/language', { language: lang });
    for (const url of PAGES) {
      began = Date.now();
      await s.visit(url);
      (times[url] ||= []).push(Date.now() - began);
      if (await page.textContent('#status')) failed.add(`${url} ${lang}`);
      const over = await s.app.locator('html').evaluate(html => html.scrollWidth - html.clientWidth);
      if (over > 0) wide.add(`${url} ${lang} ${theme}: ${over}px`);
      assert.deepEqual(await s.app.locator('html').evaluate(h => [h.lang, h.dir, h.dataset.theme]),
        [lang, lang === 'he' ? 'rtl' : 'ltr', theme], url);
      await s.shot(`${url === '/' ? 'overview' : url.slice(1)}-${lang}-${theme}`);
    }
  }
  console.log(`time per page, slowest of 4, ms: ${PAGES.map(url => `${url} ${Math.max(...times[url])}`).join(', ')}`);
  check(!failed.size, `every main page opens ${[...failed]}`);
  check(!wide.size, `no sideways scrolling ${[...wide].join('; ')}`);
  check(!problems.length, `no console errors, failed requests or CSP errors ${[...new Set(problems)].join('; ')}`);
  await s.post('/settings/language', { language: 'en' });
  await s.visit('/');  // the unlock screen takes the language of the last page shown

  // 3. The page closed at different moments of a save: it opens again, and the save is all there or not at all.
  const kept = [];
  for (const [i, delay] of [0, 10, 25, 50, 100, 250].entries()) {
    await s.app.locator('body').evaluate((body, name) => {
      fetch('/goals', { method: 'POST', body: new URLSearchParams({ name, target_amount: '100', bucket: 'long_term' }) }).catch(() => {});
    }, `Cut ${i}`);
    await sleep(delay);
    await page.close();
    page = await context.newPage();
    s = screens(page);
    await page.goto(origin);
    await s.unlock();
    const goals = await s.text('/goals');
    assert(goals.includes('Demo Holiday'));
    kept.push(goals.includes(`Cut ${i}`) ? 'saved' : 'not saved');
  }
  console.log(`OK closed during a save, the file always opens (${kept.join(', ')})`);

  // 4. A crash inside the app.
  await s.visit('/');
  assert.equal(await s.python('conn.execute("ALTER TABLE goals RENAME TO goals_away")'), '');
  await s.visit('/goals');
  const shown = await page.textContent('#status');
  const box = await page.locator('#status').boundingBox();
  console.log(`crash text: ${shown.length} characters, box ${Math.round(box.height)}px of 812`);
  check(shown === 'Something went wrong. Your saved data is safe. Go back and try again.', 'a crash shows the plain message');
  check(box.height < 406, 'a crash message leaves the screen usable');
  await s.bilingual('crash', '#status');
  await s.app.locator('.tabbar a[href="/funds"]').click();  // a real tap, in the frame that is still there
  await s.settled();
  assert.equal(await page.getAttribute('#page', 'data-url'), '/funds');
  console.log('OK another page opens after a crash');
  assert.equal(await s.python('conn.execute("ALTER TABLE goals_away RENAME TO goals")'), '');
  await page.reload();
  await s.unlock();
  const goals = await s.text('/goals');
  assert(goals.includes('Demo Holiday'));
  console.log('OK after a reload the data is all there');

  // 5. A start that fails: the data stays as it is, and its backup can still be downloaded.
  const stored = () => page.evaluate(async () => {
    const dir = await navigator.storage.getDirectory();
    return String(new Uint8Array(await (await (await dir.getFileHandle('alloc.db.enc')).getFile()).arrayBuffer()));
  });
  const before = await stored();
  await page.evaluate(async () => (await navigator.storage.getDirectory()).getFileHandle('break-start', { create: true }));
  await page.reload();
  await s.gate.locator('#open-passphrase input').fill(PASSPHRASE);
  await s.button('Unlock').click();
  await page.locator('#alert').waitFor({ timeout: 60000 });
  assert.match(await page.textContent('#alert p'), /^Alloc couldn't open your data\./);
  assert.equal(await page.textContent('#status'), '');
  await s.bilingual('stuck', '#alert');
  await page.locator('#alert button').click();
  await s.gate.locator('#open-passphrase input').fill(PASSPHRASE);
  await s.button('Unlock').click();
  const [download] = await Promise.all([page.waitForEvent('download'), s.button('Download backup').click()]);
  const rescued = fs.readFileSync(await download.path());
  await s.button('Back').click();
  assert(await page.locator('#alert').isVisible(), 'the way to the backup stays');
  assert.equal(await stored(), before, 'nothing wrote over the saved file');
  console.log('OK a failed start says so, and the backup downloads with the saved file untouched');

  const clean = await phone();
  const fresh = await clean.newPage();
  const f = screens(fresh);
  await fresh.goto(origin);
  await f.button('Start from a backup file').click();
  await f.gate.locator('#backup-file').setInputFiles({ name: 'rescued.alloc', mimeType: 'application/octet-stream', buffer: rescued });
  await f.unlock();
  const names = html => html.match(/Demo [A-Za-z ]+|Cut \d/g).sort();
  assert.deepEqual(names(await f.text('/goals')), names(goals));
  console.log('OK that backup restores into a clean browser with the data intact');
  await clean.close();
  await context.close();
  if (found.length) process.exitCode = 1;
} finally {
  await browser?.close();
  server.kill();
  fs.rmSync(tmp, { recursive: true, force: true });
}
