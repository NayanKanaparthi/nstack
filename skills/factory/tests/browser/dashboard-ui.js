#!/usr/bin/env node
'use strict';

const assert = require('assert');
const childProcess = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const readline = require('readline');

const ROOT = path.resolve(__dirname, '../../../..');
const FACTORY = path.join(ROOT, 'skills/factory/scripts/factory.py');
const FIXTURE = path.join(ROOT, 'skills/factory/tests/fixtures/dashboard/make_dashboard_fixtures.py');
const FACTORYLIB = path.join(ROOT, 'skills/factory/scripts/factorylib.py');
const EVIDENCE = path.resolve(process.env.FACTORY_UI_SCREENSHOT_DIR || path.join(os.tmpdir(), 'factory-dashboard-evidence'));
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const CLOCKS = {
  pg1: '2026-01-10T14:50:00Z',
  'pg-needs': '2026-01-10T15:44:00Z',
  'pg-done': '2026-01-10T15:44:00Z',
  'pg-stop': '2026-01-10T15:44:00Z',
  xss: '2026-01-10T15:44:00Z',
  'pg-goals': '2026-01-10T15:44:00Z',
};
const textDump = [];
const results = [];
const liveServers = new Set();

function fail(message) { throw new Error(message); }
function check(value, message) { if (!value) fail(message); }
function equal(actual, expected, message) { assert.deepStrictEqual(actual, expected, message); }
function sleep(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }
function shot(name) { return path.join(EVIDENCE, name); }

async function settleMotion(page) {
  await page.evaluate(async () => {
    const animations = document.getAnimations().filter((animation) => {
      const timing = animation.effect && animation.effect.getComputedTiming();
      return animation.playState !== 'finished' && timing && Number.isFinite(timing.endTime);
    });
    await Promise.all(animations.map((animation) => animation.finished.catch(() => {})));
  });
}

function runSync(command, args, env, timeout) {
  return childProcess.spawnSync(command, args, {
    cwd: ROOT,
    env: Object.assign({}, process.env, env || {}),
    encoding: 'utf8',
    timeout: timeout || 3000,
  });
}

function warmHelp() {
  const result = runSync('/usr/bin/python3', [FACTORY, 'dashboard', '--help'], {
    HOME: os.tmpdir(), FACTORY_HOME: path.join(os.tmpdir(), 'factory-dashboard-help-home'),
    FACTORY_OSASCRIPT_BIN: '/usr/bin/false', PYTHONDONTWRITEBYTECODE: '1',
  });
  if (result.status !== 0) fail(`dashboard help warm-up failed: ${result.stdout}${result.stderr}`);
}

function makeFixtures(home) {
  // The goals home holds real runs (a real copy, app and check each), so it takes a few seconds.
  const result = runSync('/usr/bin/python3', ['-I', FIXTURE, home], null, 180000);
  if (result.status !== 0) fail(`fixture generation failed: ${result.stdout}${result.stderr}`);
  return `${home}-empty`;
}

async function startServer(home, now) {
  const env = {
    HOME: path.dirname(home), FACTORY_HOME: home, FACTORY_NOW: now,
    FACTORY_OSASCRIPT_BIN: '/usr/bin/false', TZ: 'America/New_York',
    PYTHONDONTWRITEBYTECODE: '1', PATH: process.env.PATH,
  };
  const child = childProcess.spawn('/usr/bin/python3',
    [FACTORY, 'dashboard', '--no-open', '--port', '0'],
    {cwd: ROOT, env, stdio: ['ignore', 'pipe', 'pipe']});
  const stderr = [];
  const record = {child, pid: child.pid, address: null, env, stderr};
  liveServers.add(record);
  child.stderr.on('data', (chunk) => stderr.push(String(chunk)));
  const reader = readline.createInterface({input: child.stdout});
  const address = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`dashboard address deadline: ${stderr.join('')}`)), 3000);
    reader.on('line', (line) => {
      if (line.startsWith('Factory dashboard: ')) {
        clearTimeout(timer);
        resolve(line.slice('Factory dashboard: '.length));
      }
    });
    child.once('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`dashboard exited ${code}: ${stderr.join('')}`));
    });
  });
  record.address = address;
  return record;
}

async function stopServer(server) {
  if (!server) return;
  liveServers.delete(server);
  if (server.child.exitCode !== null) return;
  const exited = new Promise((resolve) => server.child.once('exit', resolve));
  process.kill(server.pid, 'SIGTERM');
  await Promise.race([exited, sleep(3000).then(() => fail(`saved PID ${server.pid} did not stop`))]);
}

async function guardedContext(browser, options) {
  const context = await browser.newContext(Object.assign({
    viewport: {width: 1280, height: 900}, timezoneId: 'America/New_York',
  }, options || {}));
  const guard = {outside: [], requests: [], csp: [], console: [], page: []};
  await context.addInitScript(() => {
    window.__csp = [];
    document.addEventListener('securitypolicyviolation', (event) => {
      window.__csp.push({directive: event.violatedDirective, blocked: event.blockedURI});
    });
  });
  return {context, guard};
}

async function guardedPage(context, guard, address) {
  await context.route('**/*', async (route) => {
    const url = route.request().url();
    if (url.startsWith(address)) { guard.requests.push(url); await route.continue(); }
    else { guard.outside.push(url); await route.abort(); }
  });
  const page = await context.newPage();
  page.on('console', (message) => { if (message.type() === 'error') guard.console.push(message.text()); });
  page.on('pageerror', (error) => guard.page.push(String(error)));
  return page;
}

async function installClock(page, iso) {
  check(page.clock && typeof page.clock.install === 'function', 'Playwright page.clock is unavailable');
  const testTime = new Date(iso);
  await page.clock.install({time: new Date(testTime.getTime() - 60000)});
  await page.clock.pauseAt(testTime);
}

async function openState(browser, fixtureHome, build, options) {
  const now = (options && options.now) || CLOCKS[build] || CLOCKS.pg1;
  const home = options && options.empty ? `${fixtureHome}-empty` : (options && options.goals ? `${fixtureHome}-goals` : fixtureHome);
  const server = await startServer(home, now);
  const made = await guardedContext(browser, options && options.context);
  if (options && options.seen) {
    await made.context.addInitScript(() => sessionStorage.setItem('factory-intro', 'seen'));
  }
  const page = await guardedPage(made.context, made.guard, server.address);
  if (!options || options.clock !== false) await installClock(page, now);
  const suffix = options && options.path !== undefined ? options.path : `/?build=toy/${build}`;
  const response = await page.goto(server.address + suffix, {waitUntil: 'domcontentloaded', timeout: 3000});
  return {server, context: made.context, guard: made.guard, page, response, address: server.address};
}

async function cleanupState(state) {
  if (!state) return;
  await state.context.close();
  await stopServer(state.server);
}

async function settleData(page) {
  await page.locator('[data-fx=sentence], [data-fx=empty], [data-fx=banner]').first().waitFor({timeout: 3000});
}

async function openCardFolds(page) {
  await page.locator('details[data-fx=plan-fold], details[data-fx=stage]').evaluateAll((nodes) => {
    for (const node of nodes) node.open = true;
  });
}

async function finishGuards(state, allowFetchErrors) {
  const csp = await state.page.evaluate(() => window.__csp || []);
  equal(state.guard.outside, [], 'outside request attempted');
  equal(csp, [], 'CSP violation recorded');
  equal(state.guard.page, [], 'page error recorded');
  if (!allowFetchErrors) equal(state.guard.console, [], 'console error recorded');
}

async function test(id, body, preserveServers) {
  try {
    await body();
    results.push({id, ok: true});
    console.log(`PASS ${id}`);
  } catch (error) {
    results.push({id, ok: false, error: error.stack || String(error)});
    console.error(`FAIL ${id}: ${error.message || error}`);
  } finally {
    if (!preserveServers) {
      for (const server of Array.from(liveServers)) await stopServer(server);
    }
  }
}

async function introCases(browser, home) {
  let first;
  await test('T-DB-40', async () => {
    first = await openState(browser, home, 'pg1');
    const page = first.page;
    const intro = page.locator('#fd-intro');
    check(await intro.count() === 1, 'intro missing at DOMContentLoaded');
    const introEnded = page.evaluate(() => new Promise((resolve) => {
      const started = performance.now();
      const observer = new MutationObserver(() => {
        if (!document.getElementById('fd-intro')) {
          observer.disconnect();
          resolve(performance.now() - started);
        }
      });
      observer.observe(document.body, {childList: true});
    }));
    void introEnded.catch(() => {});
    equal(await intro.getAttribute('aria-hidden'), 'true');
    equal(await page.locator('body > :first-child').getAttribute('id'), 'fd-intro');
    equal(await page.locator('[data-fx=intro-word]').innerText(), 'factory');
    equal(await page.locator('.fd-intro-l').allInnerTexts(), ['f', 'a', 'c', 't', 'o', 'r', 'y']);
    equal(await page.locator('[data-fx=intro-by]').innerText(), 'by Nayan Kanaparthi');
    check(await page.locator('#view-factory').getAttribute('inert') !== null, 'page is not inert');
    equal(await page.locator('#view-factory').getAttribute('aria-hidden'), 'true');
    check(await page.locator('#view-factory').evaluate((el) => el.classList.contains('fd-pre')), 'fd-pre missing');
    check(await page.locator('[data-fx=watermark]').getAttribute('inert') !== null, 'watermark is not inert');
    equal(await page.evaluate(() => sessionStorage.getItem('factory-intro')), 'seen');
    const styles = await page.locator('.fd-intro-l').evaluateAll((nodes) => nodes.map((node) => {
      const style = getComputedStyle(node); return [style.animationDuration, style.animationDelay];
    }));
    equal(styles.map((x) => x[0]), Array(7).fill('0.6s'));
    const expected = [0.08, 0.125, 0.17, 0.215, 0.26, 0.305, 0.35];
    styles.forEach((style, index) => check(Math.abs(parseFloat(style[1]) - expected[index]) <= 0.005, 'letter delay mismatch'));
    equal(await page.locator('[data-fx=intro-word]').evaluate((el) => getComputedStyle(el).fontWeight), '600');
    await page.clock.runFor(2900);
    check(await intro.count() === 1, 'intro ended before 2900ms');
    check(!(await intro.evaluate((el) => el.classList.contains('fd-out'))), 'intro faded early');
    await page.clock.runFor(150);
    check(await intro.evaluate((el) => el.classList.contains('fd-out')), 'fd-out missing at 3050ms');
    check(!(await page.locator('#view-factory').evaluate((el) => el.classList.contains('fd-pre'))), 'page remained fd-pre');
    await page.clock.runFor(350);
    const introElapsed = await introEnded;
    check(introElapsed <= 3400, `intro exceeded its 3.4 second budget: ${introElapsed}ms`);
    check(await intro.count() === 0, 'intro end signal fired before removal');
    equal(await page.locator('[data-fx=sentence]').innerText(), 'Building: 1 of 4 pieces done, 1 being checked, 1 being built.');
  }, true);
  await test('T-DB-45', async () => {
    check(first, 'T-DB-40 state unavailable');
    check(first.guard.requests.some((url) => url.includes('/api/factory?build=toy%2Fpg1')), 'data request did not start during intro');
    equal(await first.page.locator('[data-fx=sentence]').innerText(), 'Building: 1 of 4 pieces done, 1 being checked, 1 being built.');
  }, true);
  await test('T-DB-42', async () => {
    check(first, 'T-DB-40 state unavailable');
    await first.page.reload({waitUntil: 'domcontentloaded', timeout: 3000});
    check(await first.page.locator('#fd-intro').count() === 0, 'intro replayed on reload');
    const tab = await guardedPage(first.context, first.guard, first.address);
    await installClock(tab, CLOCKS.pg1);
    await tab.goto(first.address + '/?build=toy/pg1', {waitUntil: 'domcontentloaded', timeout: 3000});
    check(await tab.locator('#fd-intro').count() === 1, 'new tab did not show intro');
    const fresh = await openState(browser, home, 'pg1');
    check(await fresh.page.locator('#fd-intro').count() === 1, 'new context did not show intro');
    await cleanupState(fresh);
  });
  if (first) { await finishGuards(first); await cleanupState(first); }

  await test('T-DB-74', async () => {
    // The word "factory" at the top plays the intro again, even after it was seen in this tab.
    const state = await openState(browser, home, 'pg1', {seen: true});
    await settleData(state.page);
    check(await state.page.locator('#fd-intro').count() === 0, 'intro played although seen');
    const word = state.page.locator('[data-fx=replay]');
    equal(await word.innerText(), 'factory');
    equal(await word.getAttribute('title'), 'Play the intro again');
    await word.evaluate((el) => el.click());
    check(await state.page.locator('#fd-intro').count() === 1, 'replay did not show the intro');
    equal(await state.page.locator('[data-fx=intro-by]').innerText(), 'by Nayan Kanaparthi');
    await state.page.clock.runFor(2900);
    check(await state.page.locator('#fd-intro').count() === 1, 'replayed intro ended before 2900ms');
    await state.page.clock.runFor(600);
    check(await state.page.locator('#fd-intro').count() === 0, 'replayed intro remains');
    check(await state.page.locator('#view-factory').getAttribute('inert') === null, 'page remains inert after replay');
    check(await word.evaluate((el) => document.activeElement === el), 'focus did not return to the word');
    await word.evaluate((el) => el.click());
    await state.page.clock.runFor(300);
    await state.page.keyboard.press('Escape');
    await state.page.clock.runFor(160);
    check(await state.page.locator('#fd-intro').count() === 0, 'replayed intro did not skip');
    equal(state.guard.page, []);
    await cleanupState(state);
  });

  await test('T-DB-41', async () => {
    const server = await startServer(home, CLOCKS.pg1);
    const made = await guardedContext(browser);
    await made.context.addInitScript(() => Object.defineProperty(window, 'sessionStorage', {get() { throw new Error('blocked'); }}));
    const page = await guardedPage(made.context, made.guard, server.address);
    await installClock(page, CLOCKS.pg1);
    await page.goto(server.address + '/?build=toy/pg1', {waitUntil: 'domcontentloaded', timeout: 3000});
    check(await page.locator('#fd-intro').count() === 1, 'intro absent when storage throws');
    await page.clock.runFor(3450);
    check(await page.locator('#fd-intro').count() === 0, 'intro remains');
    check(await page.locator('#view-factory').getAttribute('inert') === null, 'page remains inert');
    equal(made.guard.page, []);
    await made.context.close(); await stopServer(server);
  });

  await test('T-DB-43', async () => {
    const state = await openState(browser, home, 'pg1');
    await state.page.clock.runFor(300);
    await state.page.mouse.click(640, 450);
    check(await state.page.locator('#fd-intro').evaluate((el) => el.classList.contains('fd-skip')), 'fd-skip missing');
    await state.page.clock.runFor(160);
    check(await state.page.locator('#fd-intro').count() === 0, 'intro remains after click skip');
    equal(await state.page.locator('[data-fx=drawer]').getAttribute('aria-hidden'), 'true');
    check(!(await state.page.locator('[data-fx=picker-menu]').evaluate((el) => el.classList.contains('fx2-open'))), 'picker opened through intro');
    await cleanupState(state);
  });

  await test('T-DB-44', async () => {
    for (const key of ['Escape', 'Tab', 'Enter', 'a']) {
      const state = await openState(browser, home, 'pg1');
      const before = state.page.url();
      await state.page.clock.runFor(200);
      await state.page.keyboard.press(key);
      await state.page.clock.runFor(160);
      check(await state.page.locator('#fd-intro').count() === 0, `${key} did not skip`);
      check(await state.page.evaluate(() => document.activeElement === document.body), `${key} moved focus`);
      equal(state.page.url(), before);
      await cleanupState(state);
    }
  });

  await test('T-DB-46', async () => {
    const state = await openState(browser, home, 'pg1', {context: {reducedMotion: 'reduce'}});
    await state.page.screenshot({path: shot('T-DB-46-reduced-motion.png')});
    check(await state.page.locator('#fd-intro').count() === 0, 'reduced motion created intro');
    for (const attribute of ['inert', 'aria-hidden']) check(await state.page.locator('#view-factory').getAttribute(attribute) === null, `${attribute} present`);
    equal(await state.page.evaluate(() => sessionStorage.getItem('factory-intro')), null);
    equal(await state.page.locator('.fd-mark').evaluate((el) => getComputedStyle(el).transitionDuration), '0s');
    await cleanupState(state);
  });

  await test('T-DB-47', async () => {
    const state = await openState(browser, home, 'pg1', {context: {javaScriptEnabled: false}, clock: false, path: '/'});
    check(await state.page.locator('#fd-intro').count() === 0, 'no-script page has intro');
    check((await state.page.locator('#view-factory').innerText()).includes('This page needs JavaScript to show the board. The same board is in the terminal: run factory status.'), 'noscript sentence missing');
    equal(await state.page.locator('[data-fx=watermark]').innerText(), 'factory · by Nayan Kanaparthi');
    await state.page.screenshot({path: shot('T-DB-47-no-script.png')});
    await cleanupState(state);
  });

  await test('T-DB-48', async () => {
    const state = await openState(browser, home, 'pg1', {clock: false});
    const marks = [300, 700, 1000, 900, 800];
    for (let index = 0; index < marks.length; index += 1) {
      await sleep(marks[index]);
      await state.page.screenshot({path: shot(`T-DB-48-intro-${index + 1}${index === 4 ? '-page' : ''}.png`)});
    }
    check(await state.page.locator('#fd-intro').count() === 0, 'real-time intro remains');
    await cleanupState(state);
  });
}

async function pageCases(browser, home) {
  await test('T-DB-50', async () => {
    for (const build of ['pg1', 'pg-needs', 'pg-done']) {
      const state = await openState(browser, home, build, {seen: true});
      await settleData(state.page);
      equal(await state.page.locator('nav, aside, .side, .shell, .top, .crumb').count(), 0);
      const visible = await state.page.locator('#view-factory').innerText();
      const privateWords = [['Agentic', ' OS'], ['Mini', 'stry'], ['Mem', 'ory'], ['Con', 'ductor']]
        .map((parts) => parts.join(''));
      for (const word of privateWords) check(!visible.includes(word), `${word} leaked`);
      equal(await state.page.locator('.fd-wordmark').innerText(), 'factory');
      check((await state.page.title()).endsWith(' · factory'), 'document title suffix missing');
      await cleanupState(state);
    }
    const empty = await openState(browser, home, 'pg1', {seen: true, empty: true, path: '/'});
    await settleData(empty.page); equal(await empty.page.title(), 'factory'); await cleanupState(empty);
  });

  await test('T-DB-51', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    check((await state.page.locator('[data-fx=calm]').innerText()).includes('Nothing needs you'), 'calm panel missing');
    equal(await state.page.locator('[data-fx=sentence]').innerText(), 'Building: 1 of 4 pieces done, 1 being checked, 1 being built.');
    equal(await state.page.locator('[data-fx=stage-name]').allInnerTexts(), ['Groundwork', 'Two options', 'Final check']);
    const progress = state.page.locator('[data-fx=progress]');
    equal(await progress.getAttribute('aria-valuemin'), '0'); equal(await progress.getAttribute('aria-valuemax'), '4'); equal(await progress.getAttribute('aria-valuenow'), '1');
    equal(await state.page.locator('[data-piece=B1]').getAttribute('data-state'), 'building');
    equal(await state.page.locator('[data-piece=B2]').getAttribute('data-state'), 'checking');
    equal(await state.page.locator('[data-piece=C1]').getAttribute('data-state'), 'waiting');
    await cleanupState(state);
  });

  await test('T-DB-52', async () => {
    const state = await openState(browser, home, 'pg-needs', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=needs]').count(), 1);
    const text = await state.page.locator('[data-fx=needs]').innerText();
    for (const phrase of ['Needs you · Release decision', 'Suggested answer', 'Asked at', 'To answer, go back to your Claude Code chat and say what you want.']) check(text.includes(phrase), `${phrase} missing`);
    equal(await state.page.locator('[data-fx=needs] button, [data-fx=needs] input, [data-fx=needs] textarea, [data-fx=needs] select, [data-fx=needs] a[href]').count(), 0);
    equal(await state.page.locator('[data-fx=sentence]').innerText(), '3 of 4 pieces are done. Your answer is needed: release decision.');
    await cleanupState(state);
  });

  await test('T-DB-53', async () => {
    const state = await openState(browser, home, 'pg-done', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=needs]').count(), 0);
    check((await state.page.locator('[data-fx=plan-fold]').innerText()).match(/The plan: \d+ pieces, all finished/), 'finished plan fold missing');
    equal(await state.page.locator('[data-fx=sentence]').innerText(), 'Finished. All 4 pieces are done.');
    await state.page.locator('[data-fx=picker]').click();
    check((await state.page.locator('[data-fx=picker-menu]').innerText()).includes('Finished'), 'picker state is not Finished');
    await cleanupState(state);
  });

  await test('T-DB-71', async () => {
    const state = await openState(browser, home, 'pg-done', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('.fx2-meta-l').innerText(), 'Started at 9:00 am. Took 1 h 44 min.');
    await cleanupState(state);
  });

  await test('T-DB-54', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-piece=B1]').click();
    const drawer = state.page.locator('[data-fx=drawer]');
    equal(await drawer.getAttribute('aria-hidden'), 'false');
    const toggle = state.page.locator('[data-fx=tech-switch]');
    check(!(await toggle.isChecked()), 'technical details defaulted on');
    let text = await drawer.innerText(); check(!text.includes('B1.maker.1') && !text.includes('piece id'), 'technical text leaked');
    await toggle.check(); text = await drawer.innerText(); check(text.includes('piece id: B1') && text.includes('B1.maker.1'), 'technical text missing');
    await state.page.keyboard.press('Escape'); equal(await drawer.getAttribute('aria-hidden'), 'true');
    await openCardFolds(state.page);
    await state.page.locator('[data-piece=A1]').click(); check(await toggle.isChecked(), 'switch did not persist in memory');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    await state.page.locator('[data-piece=B1]').click(); check(!(await toggle.isChecked()), 'switch persisted across reload');
    await cleanupState(state);
  });

  await test('T-DB-55', async () => {
    for (const build of ['pg1', 'pg-needs', 'pg-done', 'pg-stop']) {
      const state = await openState(browser, home, build, {seen: true}); await settleData(state.page);
      async function collect(where) {
        for (const kind of ['plain', 'label']) {
          // text content, so strings inside a folded part (the word guide) are checked too, not read as empty
          const entries = await state.page.locator(`[data-${kind}="1"]`).allTextContents();
          entries.forEach((text) => textDump.push({build: `toy/${build}`, where, kind, text}));
        }
      }
      await collect('page');
      await openCardFolds(state.page);
      for (const card of await state.page.locator('[data-piece]').all()) {
        const id = await card.getAttribute('data-piece'); await card.click(); await collect(`piece:${id}`); await state.page.keyboard.press('Escape');
      }
      if (await state.page.locator('[data-fx=activity]').count()) {
        await state.page.locator('[data-fx=activity]').click(); await collect('activity');
      }
      await cleanupState(state);
    }
    fs.writeFileSync(path.join(EVIDENCE, 'dashboard-text.json'), `${JSON.stringify(textDump, null, 2)}\n`);
  });

  await test('T-DB-57', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    const text = (await state.page.locator('body').innerText()).replace("Didn't finish (shown as 'failed' in technical details)", '');
    const forbidden = /\b[A-Z]\d\b|\bs\d{3,}\b|sonnet-5-5|opus-5-5|fable-5-2|gpt-5\.6|\bspan\b|iteration|agent_call|rubric|\bnode\b|jsonl|\bloop\b|\bfailed\b/;
    check(!forbidden.test(text), `technical word visible: ${text.match(forbidden)}`);
    await state.page.locator('[data-piece=B1]').click(); await state.page.locator('[data-fx=tech-switch]').check();
    check((await state.page.locator('[data-fx=drawer]').innerText()).includes('piece id:'), 'technical switch did not reveal ids');
    await cleanupState(state);
  });

  await test('T-DB-58', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.getByText('What do these words mean?', {exact: true}).click();
    // ten words for the pieces, then the six words the build list uses
    equal(await state.page.locator('[data-fx=legend-row]').count(), 16);
    equal(await state.page.locator('[data-fx=legend-title]').allInnerTexts(), ['Waiting', 'Building', 'Being checked', 'Sent back', 'Done', 'Stopped', "Didn't finish (shown as 'failed' in technical details)", 'Waiting for you', 'Try 2', 'Built, not reviewed yet',
      'Working', 'Quiet', 'Stalled', 'Needs you', 'All done', 'Finished']);
    equal(await state.page.locator('[data-fx=legend-group]').textContent(), 'Words in the build list');
    await cleanupState(state);
  });

  await test('T-DB-72', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.getByText('What do these words mean?', {exact: true}).click();
    equal(await state.page.locator('[data-fx=legend-title]').nth(2).innerText(), 'Being checked');
    await cleanupState(state);
  });

  await test('T-DB-73', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.getByText('What do these words mean?', {exact: true}).click();
    const box = state.page.locator('.fx2-legend-box');
    const last = state.page.locator('[data-fx=legend-row]').last();
    const stripTop = await state.page.evaluate(() => innerHeight - 40);
    let boxBounds = await box.boundingBox();
    check(boxBounds.y + boxBounds.height <= stripTop, 'word guide extends behind the bottom credit strip');
    await last.evaluate((node) => node.scrollIntoView({block: 'nearest'}));
    boxBounds = await box.boundingBox();
    const lastBounds = await last.boundingBox();
    check(lastBounds.y >= boxBounds.y && lastBounds.y + lastBounds.height <= stripTop,
      'last word guide entry is not fully visible above the bottom credit strip');
    await cleanupState(state);
  });

  await test('T-DB-80', async () => {
    // How to answer is a sentence, not a blue pill that looks clickable and does nothing.
    const state = await openState(browser, home, 'pg-needs', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('.fx2-cta').count(), 0);
    const how = state.page.locator('[data-fx=answer-how]');
    equal(await how.count(), 1);
    equal(await how.evaluate((el) => el.tagName), 'P');
    equal(await how.innerText(), 'To answer, go back to your Claude Code chat and say what you want.');
    const look = await how.evaluate((el) => { const s = getComputedStyle(el); return [s.cursor, s.backgroundColor, s.borderRadius]; });
    check(look[0] !== 'pointer', 'answer sentence has a pointer cursor');
    check(look[1] === 'rgba(0, 0, 0, 0)', `answer sentence has a button background: ${look[1]}`);
    equal(look[2], '0px');
    await cleanupState(state);
  });

  await test('T-DB-81', async () => {
    // One line says what the page is; the bar fills with finished pieces only (1 of 4).
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=about]').innerText(),
      'This page shows one build: what needs you, how far along it is, and every piece the AI is building.');
    const widths = await state.page.locator('[data-fx=progress]').evaluate((bar) => [bar.getBoundingClientRect().width,
      Array.from(bar.children).map((child) => child.getBoundingClientRect().width)]);
    equal(widths[1].length, 1);
    check(Math.abs(widths[1][0] / widths[0] - 0.25) < 0.01, `bar is not a quarter full: ${widths[1][0]} of ${widths[0]}`);
    await cleanupState(state);
  });

  await test('T-DB-82', async () => {
    // Long after the last activity, with nothing running and nothing asked, the page says it stalled.
    const state = await openState(browser, home, 'pg1', {seen: true, now: '2026-01-10T18:00:00Z'}); await settleData(state.page);
    const calm = state.page.locator('[data-fx=calm]');
    equal(await calm.getAttribute('data-tone'), 'stalled');
    const text = await calm.innerText();
    check(text.includes('Stalled: nothing is running'), 'stalled title missing');
    check(!text.includes('Nothing needs you'), 'stalled build still says nothing needs you');
    equal(await state.page.locator('[data-fx=calm-hint]').innerText(), 'To continue, ask Claude to run the build again (factory drive).');
    await state.page.screenshot({path: shot('T-DB-82-stalled.png')});
    await cleanupState(state);
  });

  await test('T-DB-83', async () => {
    // The drawer numbers builder tries, names the role with its model, and says what really came next.
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-piece=B1]').click();
    const labels = await state.page.locator('[data-fx=call] .fx2-call-a b').allInnerTexts();
    equal(labels, ['Try 1', 'Review 1', 'Try 2']);
    const who = await state.page.locator('[data-fx=call] .fx2-who').allInnerTexts();
    check(who[0].startsWith('Builder, Claude Sonnet 5.5 · '), `who line: ${who[0]}`);
    const then = await state.page.locator('[data-fx=call] .fx2-th').allInnerTexts();
    equal(then.slice(0, 2), ['Then: A checker reviewed it.', 'Then: Sent back to the builder for fixes.']);
    const drawer = await state.page.locator('[data-fx=drawer]').innerText();
    for (const old of ['Attempt', 'Another AI model', 'too technical']) check(!drawer.includes(old), `${old} still shown`);
    await cleanupState(state);
  });

  await test('T-DB-84', async () => {
    // A finished plan starts open, so "Select any piece" is true at once; it can still be folded.
    const state = await openState(browser, home, 'pg-done', {seen: true}); await settleData(state.page);
    const fold = state.page.locator('details[data-fx=plan-fold]');
    check(await fold.evaluate((el) => el.open), 'finished plan is folded');
    check(await state.page.locator('[data-piece=A1]').isVisible(), 'piece cards hidden in a finished plan');
    equal(await state.page.locator('[data-fx=plan-fold-toggle]').innerText(), 'Hide');
    await state.page.locator('details[data-fx=plan-fold] > summary').click();
    check(!(await fold.evaluate((el) => el.open)), 'plan did not fold');
    equal(await state.page.locator('[data-fx=plan-fold-toggle]').innerText(), 'Show');
    equal(await state.page.locator('[data-fx=legend]').count(), 1, 'word guide missing on a finished plan');
    await cleanupState(state);
  });

  await test('T-DB-85', async () => {
    // A stopped piece with no question open needs the owner: the card says why and what to say.
    const state = await openState(browser, home, 'pg-stop', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=calm]').count(), 0);
    const text = await state.page.locator('[data-fx=needs]').innerText();
    for (const phrase of ['Needs you · A piece is stuck', 'Quiet option stopped.', 'Stopped at 9:50 am.']) check(text.includes(phrase), `${phrase} missing`);
    equal(await state.page.locator('[data-fx=answer-how]').innerText(), 'Fix what it says, then tell Claude to try again.');
    await state.page.locator('[data-fx=picker]').click();
    const item = state.page.locator('[data-fx=picker-item][data-build="toy/pg-stop"]');
    equal(await item.locator('.fx2-mi-s').innerText(), 'Needs you');
    await state.page.screenshot({path: shot('T-DB-85-stopped-needs-you.png')});
    await cleanupState(state);
  });

  await test('T-DB-59', async () => {
    const state = await openState(browser, home, 'pg-needs', {seen: true, path: '/'}); await settleData(state.page);
    await state.page.locator('[data-fx=picker]').click(); equal(await state.page.locator('[data-fx=picker-item]').count(), 5);
    await state.page.locator('[data-fx=picker-item]').filter({hasText: 'Finish the greeting tool'}).click();
    equal(new URL(state.page.url()).search, '?build=toy%2Fpg-done');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    check((await state.page.locator('[data-fx=picker]').innerText()).includes('Finish the greeting tool'), 'choice did not survive reload');
    equal(await state.page.locator('#fd-intro').count(), 0);
    await cleanupState(state);
  });
}

async function watermarkAndLiveCases(browser, home) {
  await test('T-DB-60', async () => {
    for (const build of ['pg1', 'pg-needs', 'pg-done']) {
      const state = await openState(browser, home, build, {seen: true}); await settleData(state.page);
      const mark = state.page.locator('a[data-fx=watermark]'); equal(await mark.count(), 1); check(await mark.isVisible(), 'watermark hidden');
      equal(await mark.innerText(), 'factory · by Nayan Kanaparthi');
      equal(await mark.getAttribute('href'), 'https://github.com/NayanKanaparthi/nstack'); equal(await mark.getAttribute('target'), '_blank');
      const rel = (await mark.getAttribute('rel')).split(/\s+/); check(rel.includes('noopener') && rel.includes('noreferrer'), 'rel safety tokens missing');
      const style = await mark.evaluate((el) => { const s = getComputedStyle(el); return [s.position, parseFloat(s.opacity), parseFloat(s.fontSize)]; });
      equal(style[0], 'fixed'); check(style[1] >= 0.5 && style[1] <= 0.7, 'watermark opacity'); check(style[2] <= 12, 'watermark font size');
      await cleanupState(state);
    }
  });

  await test('T-DB-61', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true, context: {reducedMotion: 'reduce'}}); await settleData(state.page);
    const mark = state.page.locator('[data-fx=watermark]'); await mark.hover();
    let style = await mark.evaluate((el) => getComputedStyle(el)); check(parseFloat(style.opacity) >= 0.9, 'hover opacity'); equal(style.textDecorationLine, 'underline');
    await mark.focus(); style = await mark.evaluate((el) => getComputedStyle(el)); check(style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 2, 'focus outline');
    await cleanupState(state);
  });

  await test('T-DB-62', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.evaluate(() => scrollTo(0, document.body.scrollHeight));
    const boxes = await Promise.all([state.page.locator('[data-fx=watermark]').boundingBox(), state.page.locator('[data-fx=footer]').boundingBox()]);
    check(boxes[0].y + boxes[0].height <= boxes[1].y || boxes[1].y + boxes[1].height <= boxes[0].y, 'watermark overlaps footer');
    await state.page.locator('[data-piece=B1]').click(); const drawer = await state.page.locator('[data-fx=drawer]').boundingBox();
    check(boxes[0].x + boxes[0].width <= drawer.x, 'watermark overlaps drawer'); await cleanupState(state);
  });

  await test('T-DB-63', async () => {
    const state = await openState(browser, home, 'xss', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-fx=picker]').click();
    await openCardFolds(state.page);
    for (const card of await state.page.locator('[data-piece]').all()) { await state.page.keyboard.press('Escape'); await card.click(); }
    if (await state.page.locator('[data-fx=tech-switch]').count()) await state.page.locator('[data-fx=tech-switch]').check();
    equal(await state.page.evaluate(() => window.__x), undefined); equal(await state.page.locator('img').count(), 0);
    check((await state.page.locator('body').innerText()).includes('<img src=x onerror=window.__x=1>'), 'hostile title not shown as text');
    check((await state.page.title()).includes('<img'), 'hostile document title missing'); await finishGuards(state); await cleanupState(state);
  });

  await test('T-DB-64', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page); await stopServer(state.server);
    await state.page.clock.runFor(3100);
    equal(await state.page.locator('[data-fx=banner]').innerText(), "Can't reach the dashboard. Trying again.");
    check(await state.page.locator('.fx2-stale').count() > 0, 'old data not marked stale'); await state.page.screenshot({path: shot('T-DB-64-unreachable.png')});
    await state.context.close();
    const missing = await openState(browser, home, 'pg1', {seen: true, path: '/?build=toy/zzz'}); await settleData(missing.page);
    equal(await missing.page.locator('[data-fx=banner]').innerText(), 'No build called toy/zzz.'); await cleanupState(missing);
  });

  await test('T-DB-65', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true, empty: true, path: '/'}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=empty]').innerText(), 'No builds yet. In Claude Code, say: Use the factory to build <what you want>.');
    equal(await state.page.title(), 'factory'); await state.page.screenshot({path: shot('T-DB-65-empty.png')}); await cleanupState(state);
  });

  await test('T-DB-66', async () => {
    for (const [build, duration, min, max] of [['pg1', 12000, 3, 5], ['pg-done', 25000, 2, 4]]) {
      // The cadence is counted from the first answer: before it, the fake clock outruns the fresh server's
      // real first reply (a few ms), and how many retries that costs depends on the machine, not the page.
      const state = await openState(browser, home, build, {seen: true}); await settleData(state.page); let count = 0;
      state.page.on('request', (request) => { if (new URL(request.url()).pathname.startsWith('/api/factory')) count += 1; });
      const begin = Date.now(); await state.page.clock.runFor(duration); check(Date.now() - begin < 1000, 'fake clock took real time');
      check(count >= min && count <= max, `${build} polling count ${count}`); await cleanupState(state);
    }
  });

  await test('T-DB-67', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); equal(state.response.headers()['content-security-policy'], CSP); await finishGuards(state); await cleanupState(state);
  });

  await test('T-DB-68', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page); await state.page.evaluate(() => { window.__mark = 1; });
    const result = runSync('/usr/bin/python3', [FACTORY, 'log', 'end', 'b2c1', '--build', 'toy/pg1', '--verdict', 'approved', '--plain', 'The checker approved the quiet option. This piece is finished.'], state.server.env);
    equal(result.status, 0, result.stderr); await state.page.clock.runFor(3100);
    await state.page.locator('[data-piece=B2][data-state=done]').waitFor({state: 'attached', timeout: 3000});
    equal(await state.page.locator('[data-piece=B2]').getAttribute('data-state'), 'done'); equal(await state.page.evaluate(() => window.__mark), 1); await cleanupState(state);
  });
}

async function screenshotCases(browser, home) {
  await test('T-DB-70', async () => {
    const scenarios = [
      ['pg-needs', 'T-DB-70-1-needs.png'], ['pg1', 'T-DB-70-2-working.png'], ['pg-done', 'T-DB-70-3-done.png'],
      ['pg1', 'T-DB-70-4-drawer-off.png', 'drawer'], ['pg1', 'T-DB-70-5-drawer-on.png', 'tech'],
      ['pg1', 'T-DB-70-6-activity.png', 'activity'], ['pg1', 'T-DB-70-7-legend.png', 'legend'],
      ['pg1', 'T-DB-70-8-picker.png', 'picker'], ['pg1', 'T-DB-70-9-empty.png', 'empty'],
      ['pg1', 'T-DB-70-10-narrow.png', 'narrow'],
    ];
    for (const [build, name, action] of scenarios) {
      const state = await openState(browser, home, build, {seen: true, empty: action === 'empty', path: action === 'empty' ? '/' : undefined,
        context: action === 'narrow' ? {viewport: {width: 900, height: 900}} : undefined});
      await settleData(state.page);
      if (action === 'drawer' || action === 'tech') await state.page.locator('[data-piece=B1]').click();
      if (action === 'tech') await state.page.locator('[data-fx=tech-switch]').check();
      if (action === 'activity') await state.page.locator('[data-fx=activity]').click();
      if (action === 'legend') await state.page.getByText('What do these words mean?', {exact: true}).click();
      if (action === 'picker') await state.page.locator('[data-fx=picker]').click();
      if (action === 'narrow') check(await state.page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'narrow page overflows');
      await settleMotion(state.page);
      await state.page.screenshot({path: shot(name), fullPage: false}); await cleanupState(state);
      check(fs.statSync(shot(name)).size >= 20000, `${name} is too small`);
    }
  });
}

/* ---------- goals: what Factory checked itself (v3) ---------- */
const GOAL_PARTS = [
  '1 of 6 failed: the check did not see what the contract asks for.',
  "1 of 6 couldn't tell: the model service was down.",
  '1 of 6 not checked for real, by your choice: No test account for payments yet.',
  '1 of 6 not checked yet.',
  '1 of 6 still needs a security review: a pass does not cover that.',
  "Sandboxed (macOS): the checks ran on this computer inside Factory's sandbox, as your own user.",
];

async function openGoals(browser, home, options) {
  const state = await openState(browser, home, 'pg-goals', Object.assign({seen: true, goals: true}, options || {}));
  await settleData(state.page);
  return state;
}

async function collectMarked(page, where, into) {
  const items = await page.locator('[data-plain="1"], [data-label="1"]').evaluateAll((nodes) => nodes.map((node) => ({
    kind: node.getAttribute('data-plain') === '1' ? 'plain' : 'label', text: node.textContent})));
  items.forEach((item) => into.push(Object.assign({build: 'toy/pg-goals', where}, item)));
}

async function goalCases(browser, home) {
  await test('T-DB-90', async () => {
    // The honest line sits at the top: counts of each result, the reasons, and that nothing was sealed off.
    const state = await openGoals(browser, home);
    const panel = state.page.locator('[data-fx=proof-summary]');
    equal(await panel.count(), 1);
    equal(await state.page.locator('[data-fx=proof-headline]').innerText(), '2 of 6 goals passed their checks.');
    equal(await state.page.locator('[data-fx=proof-part]').allInnerTexts(), GOAL_PARTS);
    equal(await state.page.locator('[data-fx=proof-part][data-kind=not_checked] [data-fx=owner-words]').getAttribute('data-exempt-kind'), 'owner-reason');
    // sandboxed runs: the sandbox line reads as a plain fact, not in the warning colour of "Couldn't tell"
    const sandboxColour = await state.page.locator('[data-fx=proof-part][data-kind=sandbox]').evaluate((n) => getComputedStyle(n).color);
    const tellColour = await state.page.locator('[data-fx=proof-part][data-kind=couldnt_tell]').evaluate((n) => getComputedStyle(n).color);
    check(sandboxColour !== tellColour, `the sandboxed line is shown as a warning: ${sandboxColour}`);
    const order = await state.page.evaluate(() => ['calm', 'sentence', 'proof-summary', 'views'].map((name) =>
      document.querySelector(`[data-fx="${name}"]`).getBoundingClientRect().top));
    check(order[0] < order[1] && order[1] < order[2] && order[2] < order[3], `summary is not near the top: ${order}`);
    const body = await state.page.locator('body').innerText();
    check(!/\bproven\b/i.test(body), 'the page says proven');
    check(body.includes('1 goal has a badge on the record that its runs do not back, so that badge is not shown.'), 'unbacked badge warning missing');
    await finishGuards(state);
    await cleanupState(state);
    const old = await openState(browser, home, 'pg-done', {seen: true}); await settleData(old.page);
    equal(await old.page.locator('[data-fx=proof-summary]').count(), 0, 'a build without goals shows a goals summary');
    equal(await old.page.locator('[data-fx=views]').count(), 0, 'a build without goals shows the view switch');
    await cleanupState(old);
  });

  await test('T-DB-91', async () => {
    // The Goals view lists every goal with its result; it survives a reload and can be left again.
    const state = await openGoals(browser, home);
    await state.page.locator('[data-fx=proof-open]').click();
    equal(await state.page.locator('[data-fx=goals-view]').count(), 1);
    equal(await state.page.locator('[data-fx=goal]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-goal'), n.getAttribute('data-result')])),
      [['G1.1', 'passed'], ['G1.2', 'passed'], ['G2.1', 'couldnt_tell'], ['G2.2', 'not_checked'], ['G3.1', 'failed'], ['G3.2', 'not_yet']]);
    equal(await state.page.locator('[data-fx=goal] [data-fx=goal-result]').allInnerTexts(),
      ['Its check passed', 'Its check passed', "Couldn't tell", 'Not checked for real', 'Failed', 'Not checked yet']);
    equal(await state.page.locator('[data-fx=goal][data-goal="G1.1"] [data-fx=goal-claim]').innerText(),
      'Adding a fresh item to an empty list answers with that name and a count of one, saved.');
    equal(await state.page.locator('[data-fx=pass-means]').innerText(), "A pass means Factory ran the goal's locked check itself, on this computer, and the check reported the expected results in every run. Factory does not judge the contract's words; the check does. It does not cover cases the check leaves out, and code made to fool the check could still do so.");
    // red team 5, O-H1: pointing at a pass says what it means; other results carry no such tooltip
    equal(await state.page.locator('[data-fx=goal][data-goal="G1.1"] [data-fx=goal-result]').getAttribute('title'),
      "Its check passed: Factory ran the goal's locked check itself and it reported the expected results in every run. Factory does not judge the contract's words; the check does.");
    equal(await state.page.locator('[data-fx=goal][data-goal="G3.1"] [data-fx=goal-result]').getAttribute('title'), null);
    equal(await state.page.locator('[data-fx=goal][data-goal="G2.1"] [data-fx=goal-why]').innerText(), 'Why: the model service was down.');
    equal(await state.page.locator('[data-fx=goal][data-goal="G2.2"] [data-fx=goal-waiver]').innerText(), 'Your reason: No test account for payments yet.');
    equal(await state.page.locator('[data-fx=goal][data-goal="G3.1"] [data-fx=goal-text]').innerText(),
      'Factory ran the check itself, and a run did not match the contract. The check did not see what the contract asks for.');
    check((await state.page.locator('[data-fx=goal][data-goal="G1.2"] [data-fx=goal-note]').innerText()).startsWith("The record gives this goal the badge Caught Factory's code changes"), 'note missing');
    equal(new URL(state.page.url()).search, '?build=toy%2Fpg-goals&view=goals');
    equal(await state.page.locator('[data-fx=footer] .fx2-foot-msg').innerText(), 'Select any goal to see every run and its evidence.');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=goals-view]').count(), 1, 'goals view did not survive a reload');
    equal(await state.page.locator('[data-fx=view-goals]').getAttribute('aria-selected'), 'true');
    await state.page.locator('[data-fx=view-pieces]').click();
    equal(await state.page.locator('[data-fx=goals-view]').count(), 0);
    equal(await state.page.locator('[data-piece=P1] [data-fx=piece-goals]').innerText(), 'Goals: 2 of 2 passed their checks');
    equal(await state.page.locator('[data-piece=P2] [data-fx=piece-goals]').innerText(), 'Goals: 0 of 2 passed their checks');
    await finishGuards(state);
    await cleanupState(state);
  });

  await test('T-DB-92', async () => {
    // Each badge says in one line what stands behind it, on hover and on keyboard focus.
    const state = await openGoals(browser, home, {path: '/?build=toy/pg-goals&view=goals'});
    const card = state.page.locator('[data-fx=goal][data-goal="G1.2"]');
    equal(await card.locator('[data-fx=badge] .fx2-badge-l').allInnerTexts(), ['Used the real service', 'Sandboxed (macOS)']);
    equal(await state.page.locator('[data-fx=goal][data-goal="G1.1"] [data-fx=badge] .fx2-badge-l').allInnerTexts(), ["Caught Factory's code changes", 'Sandboxed (macOS)']);
    equal(await state.page.locator('[data-fx=goal][data-goal="G2.2"] [data-fx=badge] .fx2-badge-l').allInnerTexts(), ['Needs review: security']);
    const real = card.locator('[data-badge=real_service]');
    const tip = real.locator('[data-fx=badge-tip]');
    check(!(await tip.isVisible()), 'tip shown before hover');
    await real.hover();
    check(await tip.isVisible(), 'tip not shown on hover');
    equal(await tip.innerText(), 'A real call to the service was recorded, and a wrong reply from it made the check fail.');
    equal(await real.getAttribute('title'), 'Used the real service: A real call to the service was recorded, and a wrong reply from it made the check fail.');
    await state.page.mouse.move(5, 5);
    const sandbox = card.locator('[data-badge=sandboxed]');
    await sandbox.focus();
    check(await sandbox.locator('[data-fx=badge-tip]').isVisible(), 'tip not shown on focus');
    equal(await sandbox.locator('[data-fx=badge-tip]').innerText(), "The checks ran inside Factory's macOS sandbox. They could not read the build folder, key files or your private folders, could write only in their own copy, and could reach only this computer and the hosts you approved. They still ran as your own user.");
    // the tip is drawn on top of the card next to it, not under it
    const onTop = await sandbox.locator('[data-fx=badge-tip]').evaluate((node) => {
      const box = node.getBoundingClientRect();
      const hit = document.elementFromPoint(box.right - 12, box.top + box.height / 2);
      return !!hit && (hit === node || node.contains(hit));
    });
    check(onTop, 'the badge tip is hidden behind another card');
    await state.page.screenshot({path: shot('T-DB-92-badge-tip.png')});
    await cleanupState(state);
  });

  await test('T-DB-93', async () => {
    // A goal opens to every run in plain words, with links to the evidence the dashboard serves read only.
    const state = await openGoals(browser, home, {path: '/?build=toy/pg-goals&view=goals'});
    await state.page.locator('[data-fx=goal][data-goal="G1.1"]').click();
    const drawer = state.page.locator('[data-fx=drawer]');
    equal(await drawer.getAttribute('aria-hidden'), 'false');
    equal(await drawer.getAttribute('data-goal'), 'G1.1');
    const runs = await drawer.locator('[data-fx=goal-run]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-mode'), n.querySelector('[data-fx=run-short]').textContent]));
    equal(runs.map((r) => r[0]), ['normal', 'normal', 'code_break', 'code_break', 'code_break', 'code_break', 'code_break', 'code_break', 'unrelated'],
      'runs are not in the order normal, breaks, control');
    const counts = {};
    runs.forEach((r) => { counts[r.join(':')] = (counts[r.join(':')] || 0) + 1; });
    equal(counts, {'normal:Passed': 2, 'code_break:Caught': 4, 'code_break:Survived': 1, 'code_break:Thrown out': 1, 'unrelated:Still passed': 1});
    const behind = await drawer.locator('[data-fx=badge-behind]').allInnerTexts();
    equal(behind, ['The check caught 4 of 5 breaks. 1 more was thrown out because the code did not build or start.']);
    check((await drawer.locator('[data-fx=break-detail]').allInnerTexts()).some((t) => t.includes('answer 405 for an unknown address')), 'break detail missing');
    let text = await drawer.innerText();
    check(!text.includes('run-2026') && !text.includes('G1.1'), 'technical ids shown with details off');
    await state.page.locator('[data-fx=tech-switch]').check();
    text = await drawer.innerText();
    check(text.includes('goal: G1.1') && /run: run-\d{8}T/.test(text), 'technical details missing');
    const link = drawer.locator('[data-fx=goal-run][data-mode=normal]').first().locator('[data-fx=evidence-link]').first();
    equal(await link.innerText(), 'Sealed record of this run');
    equal(await link.getAttribute('target'), '_blank');
    equal(await link.getAttribute('rel'), 'noopener noreferrer');
    const href = await link.getAttribute('href');
    check(/^\/api\/evidence\?build=toy%2Fpg-goals&file=evidence%2Frun-[^%]+%2Fmanifest\.json$/.test(href), `href: ${href}`);
    const got = await state.page.evaluate(async (url) => {
      const r = await fetch(url); return {status: r.status, type: r.headers.get('content-type'), csp: r.headers.get('content-security-policy'), body: await r.text()};
    }, href);
    equal(got.status, 200); equal(got.type, 'text/plain; charset=utf-8');
    check(got.csp.includes('sandbox'), `evidence is not sandboxed: ${got.csp}`);
    equal(JSON.parse(got.body).goal, 'G1.1');
    const refused = await state.page.evaluate(async (urls) => Promise.all(urls.map(async (u) => (await fetch(u)).status)), [
      '/api/evidence?build=toy%2Fpg-goals&file=..%2Fbuild.json', '/api/evidence?build=toy%2Fpg-goals&file=record.key',
      '/api/evidence?build=toy%2F..&file=evidence%2Fx%2Fmanifest.json', '/api/evidence?build=toy%2Fpg-goals&file=evidence%2F..%2F..%2Fbuild.json']);
    equal(refused, [404, 404, 404, 404]);
    const head = await state.page.evaluate(async (url) => (await fetch(url, {method: 'POST'})).status, href);
    equal(head, 405, 'the evidence address accepts writes');
    const [tab] = await Promise.all([state.context.waitForEvent('page'), link.click()]);
    await tab.waitForLoadState('domcontentloaded');
    check((await tab.locator('body').innerText()).includes('"mode": "normal"'), 'evidence tab does not show the sealed record');
    await tab.close();
    await finishGuards(state, true); // the refused addresses above log their 404 and 405 on purpose
    await cleanupState(state);
  });

  await test('T-DB-94', async () => {
    // The piece drawer shows the goals that piece must meet, with the same runs and evidence.
    const state = await openGoals(browser, home);
    await openCardFolds(state.page);
    await state.page.locator('[data-piece=P1]').click();
    const drawer = state.page.locator('[data-fx=drawer]');
    equal(await drawer.locator('[data-fx=piece-goal]').evaluateAll((nodes) => nodes.map((n) => n.getAttribute('data-goal'))), ['G1.1', 'G1.2']);
    equal(await drawer.locator('[data-fx=piece-goal] > [data-fx=goal-result]').allInnerTexts(), ['Its check passed', 'Its check passed']);
    check(await drawer.locator('[data-fx=piece-goal][data-goal="G1.2"] [data-fx=evidence-link]').count() >= 4, 'piece drawer evidence links missing');
    const wrong = drawer.locator('[data-fx=piece-goal][data-goal="G1.2"] [data-fx=goal-run][data-mode=wrong_reply]');
    equal(await wrong.locator('b').first().innerText(), 'Wrong reply');
    equal(await wrong.locator('[data-fx=run-text]').innerText(), 'The service gave a wrong reply on purpose, and the check failed, as the contract asks.');
    await state.page.keyboard.press('Escape');
    await state.page.locator('[data-piece=P2]').click();
    const why = await drawer.locator('[data-fx=piece-goal][data-goal="G2.1"] [data-fx=goal-why]').allInnerTexts();
    equal(why, ['The model service was down.']);
    await cleanupState(state);
  });

  await test('T-DB-95', async () => {
    // The word guide gains the goal words, only on a build that has goals.
    const state = await openGoals(browser, home);
    await state.page.getByText('What do these words mean?', {exact: true}).click();
    equal(await state.page.locator('[data-fx=legend-group]').allTextContents(), ['Words in the build list', 'Words about goals']);
    const titles = await state.page.locator('[data-fx=legend-title]').allInnerTexts();
    equal(titles.length, 16 + 20);
    for (const word of ['Its check passed', 'Failed', "Couldn't tell", 'Not checked for real', 'Not checked yet', 'Used the real service',
      "Caught Factory's code changes", 'Sandboxed (macOS)', 'Not sandboxed', 'Same user', 'Needs review', 'Normal run', 'Break by Factory', 'Thrown out',
      'Wrong reply', 'Service down', 'Control run', 'Evidence', 'Contract', 'Goal']) check(titles.includes(word), `${word} missing from the word guide`);
    await state.page.locator('[data-fx=legend-group]').nth(1).evaluate((node) => node.scrollIntoView({block: 'start'}));
    await state.page.screenshot({path: shot('T-DB-95-word-guide-goals.png')});
    await cleanupState(state);
  });

  await test('T-DB-96', async () => {
    // Every marked string on the goals build passes the kit's own plain-words check.
    const dump = [];
    const state = await openGoals(browser, home);
    await collectMarked(state.page, 'page', dump);
    await openCardFolds(state.page);
    for (const card of await state.page.locator('[data-piece]').all()) {
      await card.click(); await collectMarked(state.page, `piece:${await card.getAttribute('data-piece')}`, dump); await state.page.keyboard.press('Escape');
    }
    await state.page.locator('[data-fx=view-goals]').click();
    await collectMarked(state.page, 'goals', dump);
    for (const card of await state.page.locator('[data-fx=goal]').all()) {
      await card.click(); await collectMarked(state.page, `goal:${await card.getAttribute('data-goal')}`, dump); await state.page.keyboard.press('Escape');
    }
    await state.page.getByText('What do these words mean?', {exact: true}).click();
    await collectMarked(state.page, 'legend', dump);
    await cleanupState(state);
    check(dump.length >= 300, `too few strings collected: ${dump.length}`);
    const file = path.join(EVIDENCE, 'dashboard-text-goals.json');
    fs.writeFileSync(file, `${JSON.stringify(dump, null, 2)}\n`);
    const checker = [
      'import importlib.util, json, sys',
      'spec = importlib.util.spec_from_file_location("fl", sys.argv[1]); lib = importlib.util.module_from_spec(spec); spec.loader.exec_module(lib)',
      'bad = []',
      'for item in json.load(open(sys.argv[2])):',
      '    found = (lib.plain_check if item["kind"] == "plain" else lib.plain_label_check)(item["text"])',
      '    if found: bad.append([item, found])',
      'print(json.dumps(bad))'].join('\n');
    const result = runSync('/usr/bin/python3', ['-I', '-c', checker, FACTORYLIB, file], {PYTHONDONTWRITEBYTECODE: '1'}, 60000);
    equal(result.status, 0, result.stderr);
    equal(JSON.parse(result.stdout), [], 'strings that fail the plain-words check');
    dump.forEach((item) => check(!/\u2014/.test(item.text) && !/\bproven\b/i.test(item.text), `bad word in ${item.text}`));
  });

  await test('T-DB-97', async () => {
    // Screenshots of the goals parts, at the desktop size and a narrow one.
    const scenarios = [
      ['T-DB-97-1-summary.png', null], ['T-DB-97-2-goals-view.png', 'goals'], ['T-DB-97-3-goal-drawer.png', 'goal'],
      ['T-DB-97-4-goal-runs.png', 'runs'], ['T-DB-97-5-piece-drawer-goals.png', 'piece'], ['T-DB-97-6-couldnt-tell.png', 'couldnt'],
      ['T-DB-97-7-narrow-goals.png', 'narrow'],
    ];
    for (const [name, action] of scenarios) {
      const state = await openGoals(browser, home, {path: ['goals', 'goal', 'runs', 'couldnt', 'narrow'].includes(action) ? '/?build=toy/pg-goals&view=goals' : undefined,
        context: action === 'narrow' ? {viewport: {width: 900, height: 900}} : undefined});
      if (action === null) await state.page.locator('[data-fx=proof-summary]').scrollIntoViewIfNeeded();
      if (action === 'goal' || action === 'runs') await state.page.locator('[data-fx=goal][data-goal="G1.1"]').click();
      if (action === 'runs') await state.page.locator('[data-fx=drawer] [data-fx=goal-run]').nth(6).scrollIntoViewIfNeeded();
      if (action === 'couldnt') await state.page.locator('[data-fx=goal][data-goal="G2.1"]').click();
      if (action === 'piece') { await openCardFolds(state.page); await state.page.locator('[data-piece=P1]').click(); await state.page.locator('[data-fx=drawer] [data-fx=piece-goal]').first().scrollIntoViewIfNeeded(); }
      if (action === 'narrow') check(await state.page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'narrow goals view overflows');
      await settleMotion(state.page);
      await state.page.screenshot({path: shot(name), fullPage: false});
      await cleanupState(state);
      check(fs.statSync(shot(name)).size >= 20000, `${name} is too small`);
    }
  });
}

async function main() {
  let version;
  try { version = require('playwright/package.json').version; }
  catch (error) { console.error('dashboard-ui: install playwright@1.49.1 as the README says'); return 2; }
  if (version !== '1.49.1') { console.error('dashboard-ui: install playwright@1.49.1 as the README says'); return 2; }
  const {chromium} = require('playwright');
  fs.mkdirSync(EVIDENCE, {recursive: true});
  warmHelp();
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'factory-dashboard-ui-'));
  const home = path.join(temp, 'factory-home');
  makeFixtures(home);
  const browser = await chromium.launch({headless: true});
  try {
    const probe = await browser.newPage();
    if (!probe.clock || typeof probe.clock.install !== 'function') {
      console.error('dashboard-ui: install playwright@1.49.1 as the README says');
      return 2;
    }
    await probe.close();
    await introCases(browser, home);
    await pageCases(browser, home);
    await watermarkAndLiveCases(browser, home);
    await screenshotCases(browser, home);
    await goalCases(browser, home);
  } finally {
    for (const server of Array.from(liveServers)) await stopServer(server);
    await browser.close();
  }
  return results.some((result) => !result.ok) ? 1 : 0;
}

main().then((code) => { process.exitCode = code; }).catch((error) => {
  console.error(`dashboard-ui: ${error.stack || error}`); process.exitCode = 1;
});
