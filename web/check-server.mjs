// The server version in a real browser: sign-in, setup, a month, downloads, restore. No outside network.
// Usage: (cd web && npm install) once, then: PYTHON=python3 node web/check-server.mjs
// SHOTS=<folder> also saves screenshots, the last ones from a server filled by scripts/seed_demo.py.
import assert from 'node:assert';
import { execFile, spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { chromium } from 'playwright';

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const python = process.env.PYTHON || 'python3';
const SHOTS = process.env.SHOTS;
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'alloc-server-check-'));
const servers = new Set();

const isFree = port => new Promise(resolve => {
  const s = net.createServer().once('error', () => resolve(false)).listen(port, '127.0.0.1', () => s.close(() => resolve(true)));
});
const freePort = async (from, to) => {
  for (let p = from; p <= to; p++) if (await isFree(p)) return p;
  throw new Error(`no free port between ${from} and ${to}`);
};

// Only what the app needs: nothing of the caller's FD_* settings, and every outside request
// goes to a closed local port, so no price site or notification is ever reached.
const envFor = (name, port) => ({
  PATH: process.env.PATH, HOME: temp, PYTHONUNBUFFERED: '1', PYTHONDONTWRITEBYTECODE: '1',
  FD_DB_PATH: path.join(temp, name, 'finance.db'), FD_ORIGIN: `http://localhost:${port}`, FD_RP_ID: 'localhost',
  HTTP_PROXY: 'http://127.0.0.1:9', HTTPS_PROXY: 'http://127.0.0.1:9',
  http_proxy: 'http://127.0.0.1:9', https_proxy: 'http://127.0.0.1:9',
});
const run = async (env, ...args) => (await promisify(execFile)(python, args, { cwd: root, env })).stdout;
const invite = async (env, name) => (await run(env, '-m', 'app.cli', 'invite', name)).match(/http\S+code=\S+/)[0];
const sql = (env, code) => run(env, '-c', `import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); ${code}; c.commit()`, env.FD_DB_PATH);

async function start(name, port) {
  const env = envFor(name, port);
  const server = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)],
    { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'] });
  server.log = '';
  for (const stream of [server.stdout, server.stderr]) stream.on('data', d => { server.log += d; });
  servers.add(server);
  for (let i = 0; i < 100; i++) {
    if (server.exitCode !== null) break;
    try {
      if ((await fetch(`http://127.0.0.1:${port}/healthz`)).ok) return { server, env, url: `http://localhost:${port}` };
    } catch { /* not up yet */ }
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(`the server did not start:\n${server.log}`);
}
async function stop(app) {
  if (app.server.exitCode === null) {
    const gone = new Promise(r => app.server.once('exit', r));
    app.server.kill();
    await gone;
  }
  assert(!/Traceback/.test(app.server.log), `the server printed an error:\n${app.server.log.slice(-3000)}`);
}

let browser;
const problems = [];
let expected = [];  // status codes a step asks for on purpose

/** A new browser with its own fingerprint reader. */
async function device(viewport = { width: 1280, height: 800 }) {
  const context = await browser.newContext({ viewport, locale: 'en-US' });
  context.setDefaultTimeout(10000);
  // A first visit is in Hebrew; the checks read English.
  await context.addCookies([{ name: 'lang', value: 'en', url: 'http://localhost' }]);
  await context.addInitScript(() => addEventListener('securitypolicyviolation',
    e => console.error(`CSP violation: ${e.violatedDirective} ${e.blockedURI}`)));
  const page = await context.newPage();
  const note = text => problems.push(`${page.url()}: ${text}`);
  page.on('pageerror', e => note(`page error: ${e.message}`));
  page.on('console', m => {
    if (m.type() !== 'error') return;
    const status = m.text().match(/status of (\d+)/);
    if (!status) note(`console: ${m.text()}`);
  });
  page.on('response', r => {
    if (r.status() >= 400 && !expected.includes(r.status())) note(`${r.status()} from ${r.request().method()} ${r.url()}`);
  });
  page.on('requestfailed', r => {
    // A download ends the navigation that asked for it; a page change drops a lookup still under way.
    if (!/ERR_ABORTED/.test(r.failure().errorText)) note(`failed: ${r.url()} ${r.failure().errorText}`);
  });
  page.on('request', r => { if (!/^(http:\/\/localhost:181|data:|blob:)/.test(r.url())) note(`outside request: ${r.url()}`); });
  const cdp = await context.newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', ctap2Version: 'ctap2_1', transport: 'internal',
    hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  return page;
}

const button = (page, name) => page.getByRole('button', { name, exact: true });
/** Click and wait for the page it leads to. */
const go = async (page, target) => {
  await Promise.all([page.waitForNavigation(), target.click()]);
};
const at = (page, app, where) => assert.strictEqual(new URL(page.url()).pathname, where, `expected ${where}, got ${page.url()}`);
const visit = async (page, app, where) => (await page.goto(app.url + where)).status();
const sees = (page, text) => page.getByText(text).first().waitFor();

async function register(page, link) {
  await page.goto(link);
  await go(page, button(page, 'Create passkey'));
}
async function signIn(page, app) {
  await visit(page, app, '/login');
  await go(page, button(page, 'Sign in with passkey'));
}

const shoot = async (page, name) => {
  if (!SHOTS) return;
  const before = page.viewportSize();
  for (const [width, height] of [[390, 844], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await page.screenshot({ path: path.join(SHOTS, `${name}-${width}.png`), fullPage: true });
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (wide > 1) console.log(`note: ${name} scrolls sideways by ${wide}px at ${width}px`);
  }
  await page.setViewportSize(before);
};

async function firstPerson(app) {
  const page = await device();
  await register(page, await invite(app.env, 'Avery Demo'));
  at(page, app, '/setup');
  await shoot(page, 'j1-setup-0-welcome');
  await go(page, page.getByRole('link', { name: 'Start' }));
  await page.locator('label[for="emergency"]').click();
  await page.locator('input[name="monthly_expenses"]').fill('10,000');
  const goal = page.locator('input[id^="goal_"]').first();
  const key = (await goal.getAttribute('id')).slice('goal_'.length);
  await page.locator(`label[for="goal_${key}"]`).click();
  await page.locator(`input[name="amount_${key}"]`).fill('20,000');
  await page.locator(`input[name="year_${key}"]`).fill(String(new Date().getFullYear() + 3));
  await page.locator('input[name="understood"]').check();
  await shoot(page, 'j1-setup-1-goals');
  await go(page, button(page, 'Continue'));
  await page.locator('input[name="drop"]').first().check();
  await shoot(page, 'j1-setup-2-comfort');
  await go(page, button(page, 'Continue'));
  const parts = page.locator('input[data-part]');
  for (let i = 0; i < await parts.count(); i++) await parts.nth(i).fill(['60', '30', '10'][i] || '0');
  await shoot(page, 'j1-setup-3-split');
  await go(page, button(page, 'Continue'));
  await page.locator('input[name="has_bank"]').check();
  await page.locator('input[name="balance_bank"]').fill('40,000');
  await shoot(page, 'j1-setup-4-accounts');
  await go(page, button(page, 'Continue'));
  await shoot(page, 'j1-setup-5-funds');
  await go(page, page.getByRole('link', { name: /Skip for now|Continue/ }));
  await shoot(page, 'j1-setup-6-review');
  await go(page, button(page, 'Finish setup'));
  at(page, app, '/');
  await page.reload();
  at(page, app, '/');
  await sees(page, 'Signed in as Avery Demo');
  console.log('ok invite from the command line, passkey, setup to the overview; a reload stays signed in');

  const old = await page.context().cookies();
  await go(page, button(page, 'Sign out'));
  at(page, app, '/login');
  await page.context().addCookies(old);
  await visit(page, app, '/');
  at(page, app, '/login');
  console.log('ok sign out, and the old session cookie no longer works');
  await signIn(page, app);
  at(page, app, '/');
  console.log('ok sign in again with the passkey');
  return page;
}

const month = new Date().toLocaleDateString('sv').slice(0, 7);
const thisYear = `/year/${month.slice(0, 4)}`;

async function addFund(page, app, group, name, balance) {
  await visit(page, app, `/accounts/add?g=${group}`);
  await button(page, 'No number? Add a deposit or cash instead').click();
  await page.locator('form.fund-form input[name="name"]').fill(name);
  await page.locator('form.fund-form input[name="balance"]').fill(balance);
  if (group === 'long_term') await page.locator('input[name="target_pct"]').fill('100');
  await go(page, button(page, 'Add fund'));
}

async function coreFlow(page, app) {
  await addFund(page, app, 'emergency', 'Demo Cushion', '30,000');
  await addFund(page, app, 'long_term', 'Demo Index Fund', '80,000');
  await visit(page, app, '/accounts');
  await sees(page, 'Demo Index Fund');
  console.log('ok an account and a fund added');

  await visit(page, app, `/session/${month}?step=balances`);
  await page.locator('.balance-lines input').first().fill('31,000');
  await go(page, button(page, 'Save and continue'));
  await page.locator('#savings_amount').fill('5,000');
  await shoot(page, 'j2-session-amount');
  await go(page, button(page, 'Continue'));
  await shoot(page, 'j2-session-split');
  await page.locator('input[name="choice"][value="long_term"]').check();
  await go(page, button(page, 'Continue'));
  await sees(page, 'Buy these this month');
  await shoot(page, 'j2-session-buy');
  await go(page, page.getByRole('link', { name: 'Continue', exact: true }));
  await page.getByRole('dialog').waitFor();
  await shoot(page, 'j2-session-approve');
  await go(page, page.getByRole('dialog').getByRole('button', { name: /^Approve/ }));
  await sees(page, 'This month is locked.');
  const tick = page.getByRole('button', { name: 'Mark as done' });
  assert(await tick.count(), 'the plan made no purchase to tick');
  await go(page, tick.first());
  await page.getByRole('button', { name: 'Mark as not done' }).first().waitFor();
  await shoot(page, 'j2-session-locked');
  expected = [409];
  const status = await page.evaluate(async m => (await fetch(`/session/${m}/plan`,
    { method: 'POST', body: new URLSearchParams({ savings_amount: '9,999' }) })).status, month);
  expected = [];
  assert.strictEqual(status, 409);
  console.log('ok monthly session: balances, amount, split, plan, approve, tick a purchase; the month is locked');

  await visit(page, app, '/goals');
  await page.locator('#add-goal').evaluate(d => { d.open = true; });
  const form = page.locator('#add-goal form');
  await form.locator('input[name="name"]').fill('Demo Trip');
  await form.locator('input[name="target_amount"]').fill('12,000');
  await go(page, form.getByRole('button', { name: 'Add goal' }));
  // A goal that takes money from another one asks first.
  if (await button(page, 'Save anyway').count()) await go(page, button(page, 'Save anyway'));
  await sees(page, 'Demo Trip');
  await shoot(page, 'j2-goals');
  await visit(page, app, '/calculator');
  await page.locator('input[name="amount"]').fill('3,000');
  await page.locator('select[name="portfolio"]').selectOption('long_term');
  await go(page, button(page, 'Calculate'));
  await page.locator('#result').waitFor();
  await shoot(page, 'j2-calculator');
  await visit(page, app, '/retirement');
  const age = page.locator('#whatif-form input[name="age"]');
  if (await age.count()) {
    await page.locator('#whatif-form').evaluate(f => { for (let d = f.closest('details'); d; d = d.parentElement.closest('details')) d.open = true; });
    const before = await page.locator('main').innerText();
    await age.fill('30');
    await page.waitForTimeout(300);
    assert.notStrictEqual(await page.locator('main').innerText(), before, 'moving the what-if slider changed nothing');
  } else assert.fail('no what-if sliders on the retirement page');
  await shoot(page, 'j2-retirement');
  assert.strictEqual(await visit(page, app, '/year'), 200);
  // /year opens last year, which a new household has nothing about.
  assert.strictEqual(await visit(page, app, thisYear), 200);
  const income = page.locator('input[name="income"]');
  await income.evaluate(i => { for (let d = i.closest('details'); d; d = d.parentElement.closest('details')) d.open = true; });
  await income.fill('200,000');
  await go(page, page.locator('form[action$="/income"] button'));
  assert.strictEqual((await page.locator('input[name="income"]').inputValue()).replace(/,/g, ''), '200000');
  await shoot(page, 'j2-year');
  for (const [where, text] of [['/exposure', 'Demo Index Fund'], ['/log', 'approved by Avery Demo'], ['/audit', 'Avery Demo']]) {
    assert.strictEqual(await visit(page, app, where), 200);
    assert((await page.locator('main').textContent()).includes(text), `${where} does not show ${text}`);
    await shoot(page, `j2${where.replace('/', '-')}`);
  }
  console.log('ok goals, calculator, retirement what-if, year page, exposure, decision and activity logs');
}

const PAGES = ['/', '/session', '/calculator', '/log', '/funds', '/accounts', '/networth', '/goals', '/tracks', '/returns',
  '/exposure', '/retirement', '/year', '/settings', '/more', '/audit', '/passkeys', '/setup'];

async function secondPerson(a, app) {
  const stranger = await device();
  for (const where of PAGES) {
    await visit(stranger, app, where);
    at(stranger, app, '/login');
  }
  await shoot(stranger, 'j3-login');
  console.log('ok a signed-out visitor is sent to /login for each main page');

  await visit(a, app, '/passkeys');
  await a.locator('input[name="name"]').fill('Blake Demo');
  await go(a, button(a, 'Make an invitation link'));
  const link = await a.locator('.link-text').innerText();
  await shoot(a, 'j3-invite-link');
  const b = await device({ width: 390, height: 844 });
  await b.goto(link);
  await shoot(b, 'j3-register');
  await register(b, link);
  at(b, app, '/');
  await sees(b, 'Signed in as Blake Demo');
  await shoot(b, 'j3-partner-welcome');
  await visit(b, app, '/accounts');
  await sees(b, 'Demo Index Fund');
  await visit(a, app, '/');
  await sees(a, 'Signed in as Avery Demo');
  console.log('ok partner invited from the app, same data, both signed in at once');

  await stranger.goto(link);
  await sees(stranger, 'This invite code is invalid or has expired.');
  assert.strictEqual(await button(stranger, 'Create passkey').count(), 0);
  await shoot(stranger, 'j3-used-link');
  console.log('ok a used invite link is refused');

  await visit(b, app, '/passkeys');
  await go(b, button(b, 'Add a passkey on another device'));
  const second = await device();
  await register(second, await b.locator('.link-text').innerText());
  at(second, app, '/');
  await visit(b, app, '/passkeys');
  await shoot(b, 'j3-two-passkeys');
  await go(b, b.locator('section.card').filter({ has: b.getByRole('button', { name: 'Remove' }) }).nth(1).getByRole('button', { name: 'Remove' }));
  assert.strictEqual(await b.getByRole('button', { name: 'Remove' }).count(), 1);
  await visit(second, app, '/accounts');
  at(second, app, '/login');
  expected = [403];
  await button(second, 'Sign in with passkey').click();
  await second.locator('#msg').filter({ hasText: 'Sign-in failed.' }).waitFor();
  expected = [];
  console.log('ok removing a passkey signs that device out at once, and it cannot sign in again');

  await visit(a, app, '/passkeys');
  await go(a, button(a, 'Make a recovery link for Blake Demo'));
  const lost = await device();
  await register(lost, await a.locator('.link-text').innerText());
  await sees(lost, 'A recovery link was made for you');
  await shoot(lost, 'j3-recovered');
  console.log('ok recovery link: the partner gets back in and is told about it');
}

async function mistakes(page, app) {
  // [page, form, field, button]
  const forms = [
    ['/settings', 'form[action="/settings"]', 'monthly_expenses', 'Save'],
    ['/goals', '#add-goal form', 'target_amount', 'Add goal'],
    ['/accounts/add?g=emergency', 'form.fund-form', 'balance', 'Add fund'],
    [`/session/${new Date(Date.UTC(+month.slice(0, 4), +month.slice(5) - 2, 1)).toISOString().slice(0, 7)}?step=amount`,
      'form[action$="/plan"]', 'savings_amount', 'Continue'],
    ['/calculator', 'form[action="/calculator"]', 'amount', 'Calculate'],
    ['/calculator', '#rules', 'fee', 'Save rules'],
    [thisYear, 'form[action$="/income"]', 'income', 'Save'],
  ];
  const seen = [];
  for (const [where, selector, field, label] of forms) {
    for (const junk of ['12abc', '1,2,3', '-5', '9'.repeat(30)]) {
      await visit(page, app, where);
      if (where.startsWith('/accounts/add')) await button(page, 'No number? Add a deposit or cash instead').click();
      const form = page.locator(selector).first();
      await form.evaluate(f => {
        for (let d = f.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
        for (const i of f.querySelectorAll('input[required]')) if (!i.value) i.value = 'Demo';
        for (const i of f.querySelectorAll('input[name="name"]')) if (!i.value) i.value = 'Demo';
      });
      const input = form.locator(`[name="${field}"]`);
      await input.fill(junk);
      if (!/^9+$/.test(junk)) {
        assert.strictEqual(await input.evaluate(i => i.validity.valid), false, `${where} ${field}: the browser accepts ${junk}`);
      }
      // Past the browser's own check: the server has to refuse it kindly.
      await input.evaluate(i => i.removeAttribute('pattern'));
      expected = [400, 422];
      const [response] = await Promise.all([page.waitForNavigation(), form.getByRole('button', { name: label, exact: true }).click()]);
      expected = [];
      const said = (await page.locator('.error, [role="alert"], main h1 + p').allInnerTexts()).join(' | ').slice(0, 90);
      seen.push(`  ${where} ${field}=${junk.slice(0, 8)} -> ${response.status()} ${said}`);
      assert(response.status() < 500, `${where} ${field}=${junk}: ${response.status()}`);
      assert(await page.locator('main').count(), `${where} ${field}=${junk}: a bare page: ${await page.content()}`);
      if (junk === '12abc') await shoot(page, `j4-junk-${field}`);
    }
  }
  if (process.env.VERBOSE) console.log(seen.join('\n'));
  console.log('ok junk amounts are stopped by the browser, and refused by the server without it');

  expected = [404, 405];
  for (const where of ['/nope', '/session/2099-01', '/accounts/999999/edit', '/year/abc']) {
    assert.strictEqual(await visit(page, app, where), 404, where);
    await sees(page, 'Back to the overview');
  }
  await shoot(page, 'j4-not-found');
  expected = [];
  await visit(page, app, '/goals');
  await visit(page, app, '/settings');
  await page.goBack();
  at(page, app, '/goals');
  expected = [404];
  await visit(page, app, '/nope');
  await go(page, page.getByRole('link', { name: 'Back to the overview' }));
  at(page, app, '/');
  await page.goBack();
  await page.goForward();
  expected = [];
  await sees(page, 'Signed in as Avery Demo');
  console.log('ok error pages, the back button, and the way back to a normal page');
}

async function settings(page, app) {
  // As if the sign-in were an hour old: the downloads must ask for a new one.
  await sql(app.env, `c.execute("UPDATE login_sessions SET created_at = '2000-01-01T00:00:00+00:00'")`);
  await visit(page, app, '/settings');
  assert.strictEqual(await button(page, 'Download the full database').count(), 0);
  await shoot(page, 'j5-settings-stale');
  await page.evaluate(() => {
    const f = Object.assign(document.createElement('form'), { method: 'post', action: '/settings/export/db' });
    document.body.append(f);
    f.submit();
  });
  await page.waitForURL(/\/settings#backups$/);
  await go(page, button(page, 'Sign out and sign in again'));
  at(page, app, '/login');
  await go(page, button(page, 'Sign in with passkey'));
  await visit(page, app, '/settings');
  const files = {};
  for (const [name, label] of [['backup.zip', 'Download as CSV files'], ['backup.db', 'Download the full database']]) {
    const [download] = await Promise.all([page.waitForEvent('download'), button(page, label).click()]);
    files[name] = path.join(temp, name);
    await download.saveAs(files[name]);
  }
  await run(app.env, '-c', `import sqlite3,sys,zipfile
assert zipfile.ZipFile(sys.argv[1]).testzip() is None and zipfile.ZipFile(sys.argv[1]).namelist()
c = sqlite3.connect(sys.argv[2])
assert c.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
assert c.execute('SELECT COUNT(*) FROM accounts').fetchone()[0] >= 3`, files['backup.zip'], files['backup.db']);
  await shoot(page, 'j5-settings-fresh');
  console.log('ok both downloads ask for a fresh sign-in; the database passes integrity_check');

  await go(page, page.locator('button[name="language"][value="he"]'));
  assert.deepStrictEqual(await page.evaluate(() => [document.documentElement.lang, document.documentElement.dir]), ['he', 'rtl']);
  await shoot(page, 'j5-settings-hebrew');
  await visit(page, app, '/');
  await shoot(page, 'j5-overview-hebrew');
  await visit(page, app, '/settings');
  await go(page, page.locator('button[name="language"][value="en"]'));
  assert.strictEqual(await page.evaluate(() => document.documentElement.lang), 'en');
  const theme = () => page.evaluate(() => document.documentElement.dataset.theme);
  await page.setViewportSize({ width: 1440, height: 900 });
  for (const choice of ['Light', 'Dark']) {
    await button(page, choice).click();
    await page.reload();
    assert.strictEqual(await theme(), choice.toLowerCase());
    if (choice === 'Light') await shoot(page, 'j5-settings-light');
  }
  console.log('ok Hebrew and back, and the theme switch survives a reload');
  return files['backup.db'];
}

async function restoreDrill(page, app, port, backup) {
  await stop(app);
  const env = envFor('restored', port);
  const out = await run(env, '-m', 'app.cli', 'restore', backup);
  assert(out.includes('Loaded.'), out);
  const second = await start('restored', port);
  await page.context().clearCookies({ name: 'fd_session' });
  await signIn(page, second);
  at(page, second, '/');
  await sees(page, 'Signed in as Avery Demo');
  await visit(page, second, '/accounts');
  await sees(page, 'Demo Index Fund');
  await visit(page, second, `/session/${month}`);
  await sees(page, 'This month is locked.');
  console.log('ok restore into an empty app: the same passkey signs in and the data is there');
  await stop(second);
}

async function seededShots(port) {
  const env = envFor('seeded', port);
  await run(env, '-m', 'scripts.seed_demo');
  const app = await start('seeded', port);
  const page = await device();
  await visit(page, app, '/login');
  await shoot(page, 'seed-login');
  await register(page, await invite(app.env, 'Demo One'));
  for (const where of [...PAGES.filter(p => p !== '/setup' && p !== '/session'), `/session/${month}?step=amount`,
    `/session/${month}?step=split`, '/accounts/add?g=long_term', '/accounts/import', '/settings/riseup', '/?range=retire']) {
    assert.strictEqual(await visit(page, app, where), 200, where);
    await shoot(page, `seed${where === '/' ? '-overview' : where.replace(/[^a-z0-9]+/gi, '-')}`);
  }
  await stop(app);
  console.log(`ok screenshots in ${SHOTS}`);
}

try {
  browser = await chromium.launch();
  const port = await freePort(18100, 18104);
  const app = await start('first', port);
  const a = await firstPerson(app);
  await coreFlow(a, app);
  await secondPerson(a, app);
  await mistakes(a, app);
  const backup = await settings(a, app);
  await restoreDrill(a, app, port, backup);
  if (SHOTS) await seededShots(await freePort(18105, 18109));
  assert.deepStrictEqual(problems, [], `the browser saw:\n${problems.join('\n')}`);
  console.log('ok no console errors, CSP violations, failed requests or page errors');
} catch (error) {
  if (problems.length) console.error(`the browser saw:\n${problems.join('\n')}`);
  for (const context of browser?.contexts() ?? []) {
    for (const p of context.pages()) console.error(`open: ${p.url()} ${(await p.locator('#msg, [role=alert]').allInnerTexts()).join(' ')}`);
  }
  console.error(error);
  process.exitCode = 1;
} finally {
  await browser?.close();
  for (const server of servers) server.kill();
  fs.rmSync(temp, { recursive: true, force: true });
}
