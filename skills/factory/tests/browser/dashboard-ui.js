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
const OLDER_FIXTURE = path.join(ROOT, 'skills/factory/tests/fixtures/dashboard/make_older_fixtures.py');
const OLDER_NOW = '2026-12-02T18:30:00Z';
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
  'pg-live': '2026-01-10T15:10:00Z',
};
// The simple dashboard's first-screen answer for pg1 while its builder and checker work (14:50).
const PG1_ANSWER = '1 of 4 parts are done. 2 are being worked on now.';
// Words that live only in the technical details (Level 3), never on Level 1 or 2 (NOTES.md of the mockup).
const LEVEL3_WORDS = /\b(?:goals?|contracts?|badges?|sandbox(?:ed|es)?|mutations?|gateway|proxy|seals?|sealed|manifests?|pieces?)\b/i;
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
  const goals = (options && options.goals) || build === 'pg-goals' || build === 'pg-live';
  const home = options && options.empty ? `${fixtureHome}-empty` : (goals ? `${fixtureHome}-goals` : fixtureHome);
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
  await page.locator('[data-fx=answer], [data-fx=stuck], [data-fx=empty], [data-fx=banner], [data-fx=builds-count], [data-fx=activity-title]')
    .first().waitFor({timeout: 3000});
}

async function answerOf(page) { return page.locator('[data-fx=answer]').getAttribute('aria-label'); }

/* A build whose word is "Needs you" (or "Stuck") never has a green headline, and never one that sounds finished. */
async function headlineAgreesWithWord(page) {
  const word = await page.locator('[data-fx=build-word]').first().innerText();
  if (word !== 'Needs you' && word !== 'Stuck') return word;
  const answer = page.locator('[data-fx=answer]');
  if (!(await answer.count())) return word;
  equal(await answer.locator('.fs-t-works').count(), 0, `a green headline next to ${word}`);
  const green = await answer.evaluate((node) => {
    const out = [];
    node.querySelectorAll('span').forEach((s) => { if (getComputedStyle(s).color === 'rgb(48, 209, 88)') out.push(s.textContent); });
    return out;
  });
  equal(green, [], `green words in the headline next to ${word}`);
  const text = await answerOf(page);
  check(!/The build is closed\.|Nothing is left to do/.test(text), `the headline sounds finished next to ${word}: ${text}`);
  return word;
}

/* "Show how it was built" (Level 3) and the folded stages inside it. */
async function openCardFolds(page) {
  await page.locator('details[data-fx=how-built]').evaluateAll((nodes) => { for (const node of nodes) node.open = true; });
  await page.locator('details[data-fx=stage]').evaluateAll((nodes) => { for (const node of nodes) node.open = true; });
}

/* Every text node in the page data that is not inside a marked element (plain, label, exempt or Level 3). */
async function unmarkedText(page) {
  return page.locator('.fx2-data').evaluate((root) => {
    const out = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const value = node.nodeValue.trim();
      if (!value || /^[\s\u203a\u2039\u2713\u2715?\u2212!\u2022\u2026\u00b7\d]*$/.test(value)) continue;
      let el = node.parentElement, ok = false;
      while (el && el !== root.parentElement) {
        if (el.hasAttribute('data-plain') || el.hasAttribute('data-label') || el.hasAttribute('data-plain-exempt') || el.hasAttribute('data-deep')) { ok = true; break; }
        el = el.parentElement;
      }
      if (!ok) out.push(value);
    }
    return out;
  });
}

/* Marked strings on Level 1 and 2 (outside every Level 3 part). */
async function levelOneTwoStrings(page) {
  return page.locator('.fx2-data [data-plain="1"], .fx2-data [data-label="1"]').evaluateAll((nodes) =>
    nodes.filter((n) => !n.closest('[data-deep]')).map((n) => n.textContent));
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
    equal(await answerOf(page), PG1_ANSWER);
  }, true);
  await test('T-DB-45', async () => {
    check(first, 'T-DB-40 state unavailable');
    check(first.guard.requests.some((url) => url.includes('/api/factory?build=toy%2Fpg1')), 'data request did not start during intro');
    equal(await answerOf(first.page), PG1_ANSWER);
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
    check(new URL(state.page.url()).search === '?build=toy/pg1', 'a click through the intro changed the screen');
    equal(await state.page.locator('[data-fx=thing-more]').count(), 0, 'a click through the intro opened a line');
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
    // A build without things to test, while its builder and checker work: the parts list, one word each.
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    equal(await answerOf(state.page), PG1_ANSWER);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Working');
    equal(await state.page.locator('[data-fx=part]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-part'), n.getAttribute('data-kind')])),
      [['A1', 'done'], ['B1', 'working'], ['B2', 'working'], ['C1', 'waiting']]);
    equal(await state.page.locator('[data-fx=part-word]').allInnerTexts(), ['Done', 'Working', 'Working', 'Waits for the 2 parts']);
    equal(await state.page.locator('[data-fx=next-text]').innerText(), 'Nothing right now. Factory is working. This page updates by itself.');
    equal((await state.page.locator('[data-fx=agent-who]').allInnerTexts()).sort(), ['Builder', 'Checker']);
    // the plan of stages is still there, behind "Show how it was built" (Level 3)
    equal(await state.page.locator('[data-fx=stage-name]').allTextContents(), ['Groundwork', 'Two options', 'Final check']);
    check(!(await state.page.locator('details[data-fx=how-built]').evaluate((d) => d.open)), 'how it was built is open on the first screen');
    equal(await state.page.locator('[data-piece=B1]').getAttribute('data-state'), 'building');
    equal(await state.page.locator('[data-piece=B2]').getAttribute('data-state'), 'checking');
    equal(await state.page.locator('[data-piece=C1]').getAttribute('data-state'), 'waiting');
    await cleanupState(state);
  });

  await test('T-DB-52', async () => {
    // A question for the owner: the stuck screen asks it, with the suggestion; the page cannot answer.
    const state = await openState(browser, home, 'pg-needs', {seen: true}); await settleData(state.page);
    const card = state.page.locator('[data-fx=stuck]');
    equal(await card.count(), 1);
    equal(await card.getAttribute('data-kind'), 'question');
    const text = await card.textContent();
    for (const phrase of ['Factory needs your answer before it goes on.', 'Suggested answer', 'Asked at', 'To answer, go back to your Claude Code chat and say what you want.']) check(text.includes(phrase), `${phrase} missing`);
    equal(await card.locator('button, input, textarea, select, a[href]').count(), 0);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await state.page.locator('[data-fx=answer]').count(), 0, 'the stuck screen replaces the answer');
    await cleanupState(state);
  });

  await test('T-DB-53', async () => {
    const state = await openState(browser, home, 'pg-done', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=stuck]').count(), 0);
    equal(await answerOf(state.page), 'All 4 parts are done. The build is closed.');
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Done');
    equal(await state.page.locator('[data-fx=next-text]').innerText(), 'Nothing. This build is done.');
    await state.page.locator('[data-fx=all-builds]').click();
    equal(await state.page.locator('[data-fx=build-row][data-build="toy/pg-done"] [data-fx=build-word]').innerText(), 'Done');
    await cleanupState(state);
  });

  await test('T-DB-71', async () => {
    // Nothing runs on a finished build: "Right now" says when it finished, in the owner's time zone.
    const state = await openState(browser, home, 'pg-done', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=now-idle]').innerText(), 'Nothing is running. Finished at 10:51 am.');
    equal(await state.page.locator('[data-fx=agent]').count(), 0);
    await cleanupState(state);
  });

  await test('T-DB-54', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-part=B1] [data-fx=part-row]').click();
    const drawer = state.page.locator('[data-fx=drawer]');
    equal(await drawer.getAttribute('aria-hidden'), 'false');
    const toggle = state.page.locator('[data-fx=tech-switch]');
    check(!(await toggle.isChecked()), 'technical details defaulted on');
    let text = await drawer.innerText(); check(!text.includes('B1.maker.1') && !text.includes('piece id'), 'technical text leaked');
    await toggle.check(); text = await drawer.innerText(); check(text.includes('piece id: B1') && text.includes('B1.maker.1'), 'technical text missing');
    await state.page.keyboard.press('Escape'); equal(await drawer.getAttribute('aria-hidden'), 'true');
    check(await state.page.evaluate(() => document.activeElement && document.activeElement.closest('[data-part="B1"]') !== null), 'focus did not return to the part');
    await state.page.locator('[data-part=A1] [data-fx=part-row]').click(); check(await toggle.isChecked(), 'switch did not persist in memory');
    await state.page.keyboard.press('Escape');
    await openCardFolds(state.page);
    await state.page.locator('[data-piece=A1]').click(); equal(await drawer.getAttribute('data-piece'), 'A1');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    await state.page.locator('[data-part=B1] [data-fx=part-row]').click(); check(!(await toggle.isChecked()), 'switch persisted across reload');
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
      equal(await unmarkedText(state.page), [], `unmarked text on toy/${build}`);
      for (const row of await state.page.locator('[data-fx=part-row]').all()) {
        await row.click(); await collect('part'); await state.page.keyboard.press('Escape');
      }
      if (await state.page.locator('[data-fx=agent-row]').count()) {
        await state.page.locator('[data-fx=agent-row]').first().click(); await collect('agent-steps');
        equal(await unmarkedText(state.page), [], `unmarked agent steps on toy/${build}`);
      }
      await state.page.locator('[data-fx=activity]').click(); await settleData(state.page);
      if (await state.page.locator('[data-fx=activity-row]').count()) await state.page.locator('[data-fx=activity-row]').first().click();
      await collect('activity');
      equal(await unmarkedText(state.page), [], `unmarked activity text on toy/${build}`);
      await state.page.locator('[data-fx=activity-back]').click();
      await state.page.locator('[data-fx=all-builds]').click(); await collect('builds');
      equal(await unmarkedText(state.page), [], 'unmarked build list text');
      await cleanupState(state);
    }
    fs.writeFileSync(path.join(EVIDENCE, 'dashboard-text.json'), `${JSON.stringify(textDump, null, 2)}\n`);
  });

  await test('T-DB-57', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    const text = (await state.page.locator('body').innerText()).replace("Didn't finish (shown as 'failed' in technical details)", '');
    const forbidden = /\b[A-Z]\d\b|\bs\d{3,}\b|sonnet-5-5|opus-5-5|fable-5-2|gpt-5\.6|\bspan\b|iteration|agent_call|rubric|\bnode\b|jsonl|\bloop\b|\bfailed\b/;
    check(!forbidden.test(text), `technical word visible: ${text.match(forbidden)}`);
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    await state.page.locator('[data-part=B1] [data-fx=part-row]').click(); await state.page.locator('[data-fx=tech-switch]').check();
    check((await state.page.locator('[data-fx=drawer]').innerText()).includes('piece id:'), 'technical switch did not reveal ids');
    await cleanupState(state);
  });

  async function openLegend(page) {
    await page.locator('details[data-fx=how-built] > summary').click();
    await page.getByText('What do these words mean?', {exact: true}).click();
  }

  await test('T-DB-58', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await openLegend(state.page);
    // ten words for the pieces, then the six words the build list uses (four, then two for older builds)
    equal(await state.page.locator('[data-fx=legend-row]').count(), 16);
    equal(await state.page.locator('[data-fx=legend-title]').allInnerTexts(), ['Waiting', 'Building', 'Being checked', 'Sent back', 'Done', 'Stopped', "Didn't finish (shown as 'failed' in technical details)", 'Waiting for you', 'Try 2', 'Built, not reviewed yet',
      'Working', 'Needs you', 'Stuck', 'Done', 'Old, not finished', 'Made with an older Factory']);
    equal(await state.page.locator('[data-fx=legend-group]').textContent(), 'Words in the build list');
    await cleanupState(state);
  });

  await test('T-DB-72', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await openLegend(state.page);
    equal(await state.page.locator('[data-fx=legend-title]').nth(2).innerText(), 'Being checked');
    await cleanupState(state);
  });

  await test('T-DB-73', async () => {
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await openLegend(state.page);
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
    // "You asked" shows the owner's own words when Factory saved them, and says so plainly when it did not.
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=asked-missing]').innerText(), 'Factory did not save your own words for this build.');
    equal(await state.page.locator('[data-fx=asked] [data-fx=not-recorded]').innerText(), 'not recorded');
    await cleanupState(state);
    const goals = await openState(browser, home, 'pg-goals', {seen: true}); await settleData(goals.page);
    equal(await goals.page.locator('[data-fx=asked-text]').innerText(), 'A shared item list. People can add and remove items, see a count, pay once, and get a short AI summary.');
    equal(await goals.page.locator('[data-fx=asked-text]').getAttribute('data-exempt-kind'), 'owner-request');
    equal(await goals.page.locator('[data-fx=asked] [data-fx=not-recorded]').count(), 0);
    await cleanupState(goals);
  });

  await test('T-DB-82', async () => {
    // Long after the last activity, with nothing running and nothing asked, the build is Stuck and says what to do.
    const state = await openState(browser, home, 'pg1', {seen: true, now: '2026-01-10T18:00:00Z'}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').getAttribute('data-word'), 'stuck');
    equal(await state.page.locator('[data-fx=next-title]').allInnerTexts(), ['Start the build again.']);
    equal(await state.page.locator('[data-fx=next] [data-fx=say-words]').innerText(), '“Run the build again.”');
    await state.page.screenshot({path: shot('T-DB-82-stalled.png')});
    await cleanupState(state);
  });

  await test('T-DB-83', async () => {
    // The drawer numbers builder tries, names the role with its model, and says what really came next.
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-part=B1] [data-fx=part-row]').click();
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
    // "Show how it was built" starts closed, opens to the plan of pieces, and stays open across updates.
    const state = await openState(browser, home, 'pg1', {seen: true}); await settleData(state.page);
    const fold = state.page.locator('details[data-fx=how-built]');
    check(!(await fold.evaluate((el) => el.open)), 'the plan is open on the first screen');
    check(!(await state.page.locator('[data-piece=A1]').isVisible()), 'piece cards visible on the first screen');
    await state.page.locator('details[data-fx=how-built] > summary').click();
    check(await state.page.locator('[data-piece=B1]').isVisible(), 'piece cards hidden after opening');
    await state.page.clock.runFor(3100);
    await state.page.locator('[data-fx=answer]').waitFor({timeout: 3000});
    check(await state.page.locator('details[data-fx=how-built]').evaluate((el) => el.open), 'the plan folded itself on an update');
    equal(await state.page.locator('[data-fx=legend]').count(), 1, 'word guide missing in the plan');
    await cleanupState(state);
  });

  await test('T-DB-85', async () => {
    // A stopped part with no question open: the stuck screen says what happened, asks one question,
    // suggests an answer and gives the words to say; it never says more parts stopped for the limit than did.
    const state = await openState(browser, home, 'pg-stop', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Stuck');
    equal(await state.page.locator('[data-fx=stuck]').getAttribute('data-kind'), 'stopped');
    equal(await state.page.locator('[data-fx=stuck-happened]').innerText(),
      'The second AI, the one that tests the work, used up its usage limit. So 1 part stopped before the end. 1 more part stopped too, and the reason was not written down.');
    equal(await state.page.locator('[data-fx=stuck-question]').innerText(), 'Should Factory wait for the limit to reset, and then try the 2 parts again?');
    equal(await state.page.locator('[data-fx=suggested-answer]').innerText(), 'Yes, wait.');
    equal(await state.page.locator('[data-fx=stuck] [data-fx=say-words]').innerText(), '“Wait for the limit to reset. Then try Shout option and Quiet option again.”');
    check((await state.page.locator('[data-fx=stop-say]').innerText()).includes('Stop this build for now.'), 'stop words missing');
    equal(await state.page.locator('[data-fx=stuck-when]').innerText(), 'Stopped at 9:50 am.');
    equal(await state.page.locator('[data-fx=part-word]').allInnerTexts(), ['Done', 'Stopped', 'Stopped', 'Waits for the 2 parts']);
    await state.page.locator('[data-fx=all-builds]').click();
    equal(await state.page.locator('[data-fx=build-row][data-build="toy/pg-stop"] [data-fx=build-word]').innerText(), 'Stuck');
    await state.page.locator('[data-fx=build-row][data-build="toy/pg-stop"]').click();
    await state.page.screenshot({path: shot('T-DB-85-stopped-needs-you.png')});
    await cleanupState(state);
  });

  await test('T-DB-59', async () => {
    // The build list: one count line, one word and one line per build; a choice survives a reload.
    const state = await openState(browser, home, 'pg-needs', {seen: true, path: '/'}); await settleData(state.page);
    await state.page.locator('[data-fx=all-builds]').click();
    equal(new URL(state.page.url()).searchParams.get('view'), 'builds');
    equal(await state.page.locator('[data-fx=build-row]').count(), 5);
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '4 builds need you. 1 is done.');
    const words = await state.page.locator('[data-fx=build-row]').evaluateAll((rows) => rows.map((r) => [r.getAttribute('data-build'), r.querySelector('[data-fx=build-word]').textContent]));
    const byBuild = Object.fromEntries(words);
    equal([byBuild['toy/pg-done'], byBuild['toy/pg-needs'], byBuild['toy/pg-stop']], ['Done', 'Needs you', 'Stuck']);
    equal(await state.page.locator('[data-fx=build-row][data-build="toy/pg-needs"] [data-fx=build-row-line]').innerText(),
      '3 of 4 parts are done. Factory needs your answer: release decision.');
    await state.page.locator('[data-fx=build-row]').filter({hasText: 'Finish the greeting tool'}).click();
    equal(new URL(state.page.url()).search, '?build=toy%2Fpg-done');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-name]').innerText(), 'Finish the greeting tool');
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
    await state.page.locator('[data-part=B1] [data-fx=part-row]').click(); const drawer = await state.page.locator('[data-fx=drawer]').boundingBox();
    check(boxes[0].x + boxes[0].width <= drawer.x, 'watermark overlaps drawer'); await cleanupState(state);
  });

  await test('T-DB-63', async () => {
    const state = await openState(browser, home, 'xss', {seen: true}); await settleData(state.page);
    await openCardFolds(state.page);
    for (const card of await state.page.locator('[data-piece]').all()) { await state.page.keyboard.press('Escape'); await card.click(); }
    if (await state.page.locator('[data-fx=tech-switch]').count()) await state.page.locator('[data-fx=tech-switch]').check();
    await state.page.keyboard.press('Escape');
    await state.page.locator('[data-fx=activity]').click();
    for (const row of await state.page.locator('[data-fx=activity-row]').all()) await row.click();
    await state.page.locator('[data-fx=activity-back]').click();
    await state.page.locator('[data-fx=all-builds]').click();
    equal(await state.page.evaluate(() => window.__x), undefined); equal(await state.page.locator('img').count(), 0);
    check((await state.page.locator('body').innerText()).includes('<img src=x onerror=window.__x=1>'), 'hostile title not shown as text');
    await state.page.locator('[data-fx=build-row][data-build="toy/xss"]').click();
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
    await state.page.locator('[data-part=B1] [data-fx=part-row]').focus();
    const result = runSync('/usr/bin/python3', [FACTORY, 'log', 'end', 'b2c1', '--build', 'toy/pg1', '--verdict', 'approved', '--plain', 'The checker approved the quiet option. This piece is finished.'], state.server.env);
    equal(result.status, 0, result.stderr); await state.page.clock.runFor(3100);
    await state.page.locator('[data-part=B2][data-kind=done]').waitFor({state: 'attached', timeout: 3000});
    equal(await state.page.locator('[data-piece=B2]').getAttribute('data-state'), 'done'); equal(await state.page.evaluate(() => window.__mark), 1);
    check(await state.page.evaluate(() => document.activeElement && document.activeElement.closest('[data-part="B1"]') !== null), 'an update moved the focus');
    await cleanupState(state);
  });
}

async function screenshotCases(browser, home) {
  await test('T-DB-70', async () => {
    const scenarios = [
      ['pg-needs', 'T-DB-70-1-needs.png'], ['pg1', 'T-DB-70-2-working.png'], ['pg-done', 'T-DB-70-3-done.png'],
      ['pg1', 'T-DB-70-4-drawer-off.png', 'drawer'], ['pg1', 'T-DB-70-5-drawer-on.png', 'tech'],
      ['pg1', 'T-DB-70-6-activity.png', 'activity'], ['pg1', 'T-DB-70-7-legend.png', 'legend'],
      ['pg1', 'T-DB-70-8-builds.png', 'builds'], ['pg1', 'T-DB-70-9-empty.png', 'empty'],
      ['pg1', 'T-DB-70-10-narrow.png', 'narrow'],
    ];
    for (const [build, name, action] of scenarios) {
      const state = await openState(browser, home, build, {seen: true, empty: action === 'empty', path: action === 'empty' ? '/' : undefined,
        context: action === 'narrow' ? {viewport: {width: 900, height: 900}} : undefined});
      await settleData(state.page);
      if (action === 'drawer' || action === 'tech') await state.page.locator('[data-part=B1] [data-fx=part-row]').click();
      if (action === 'tech') await state.page.locator('[data-fx=tech-switch]').check();
      if (action === 'activity') await state.page.locator('[data-fx=activity]').click();
      if (action === 'legend') { await state.page.locator('details[data-fx=how-built] > summary').click(); await state.page.getByText('What do these words mean?', {exact: true}).click(); }
      if (action === 'builds') await state.page.locator('[data-fx=all-builds]').click();
      if (action === 'narrow') check(await state.page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'narrow page overflows');
      await settleMotion(state.page);
      await state.page.screenshot({path: shot(name), fullPage: false}); await cleanupState(state);
      check(fs.statSync(shot(name)).size >= 20000, `${name} is too small`);
    }
  });
}

/* ---------- goals: the things the owner asked for (simple dashboard) ---------- */
const THINGS = [
  ['G3.1', 'broken', 'Broken', 'Adding the same item twice gives a count of two'],
  ['G2.1', 'untested', 'Not tested yet', 'The AI writes a short summary of the list'],
  ['G3.2', 'untested', 'Not tested yet', 'Removing an item answers with the lower count'],
  ['G2.2', 'choice', 'Not tested, your choice', 'Paying for a list takes the money only once'],
  ['G1.1', 'works', 'Works', 'Adding a new item shows its name and a count of one'],
  ['G1.2', 'works', 'Works', 'The AI writes the reply for a new item'],
];

async function openGoals(browser, home, options) {
  const state = await openState(browser, home, 'pg-goals', Object.assign({seen: true, goals: true}, options || {}));
  await settleData(state.page);
  return state;
}

async function openThing(page, id, tech) {
  await page.locator(`[data-fx=thing][data-thing="${id}"] [data-fx=thing-row]`).click();
  if (tech) await page.locator(`[data-fx=thing][data-thing="${id}"] [data-fx=tech-toggle]`).click();
}

async function collectMarked(page, where, into, build) {
  const items = await page.locator('[data-plain="1"], [data-label="1"]').evaluateAll((nodes) => nodes.map((node) => ({
    kind: node.getAttribute('data-plain') === '1' ? 'plain' : 'label', text: node.textContent,
    deep: !!node.closest('[data-deep]')})));
  items.forEach((item) => into.push(Object.assign({build: build || 'toy/pg-goals', where}, item)));
}

async function goalCases(browser, home) {
  await test('T-DB-90', async () => {
    // Level 1: the owner's words, one answer, a checklist with one word each, the next steps, one safety line.
    const state = await openGoals(browser, home);
    equal(await answerOf(state.page), '2 of 6 things you asked for work. 1 is broken. 3 are not tested.');
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await headlineAgreesWithWord(state.page), 'Needs you');
    equal(await state.page.locator('[data-fx=thing]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-thing'), n.getAttribute('data-kind'),
      n.querySelector('[data-fx=thing-word]').textContent, n.querySelector('[data-fx=thing-name]').textContent])), THINGS);
    equal(await state.page.locator('[data-fx=thing][data-thing="G3.1"] [data-fx=thing-why]').innerText(), 'The test did not see what you agreed to. Ask Claude to fix it.');
    equal(await state.page.locator('[data-fx=thing][data-thing="G2.1"] [data-fx=thing-why]').innerText(), 'Factory could not tell if this works: the AI service was down. Ask Claude to test it again.');
    equal(await state.page.locator('[data-fx=thing][data-thing="G2.2"] [data-fx=owner-words]').innerText(), 'No test account for payments yet.');
    equal(await state.page.locator('[data-fx=thing][data-thing="G2.2"] [data-fx=owner-words]').getAttribute('data-exempt-kind'), 'owner-reason');
    equal(await state.page.locator('[data-fx=next-title]').allInnerTexts(), ['Fix the 1 broken thing.', 'Test the 2 things that are not tested yet.']);
    equal(await state.page.locator('[data-fx=next-later]').innerText(), 'Paying for a list takes the money only once stays untested for now. That was your choice. After its test, a person must also check it (a security review).');
    equal(await state.page.locator('[data-fx=safety]').getAttribute('data-tone'), 'boxed');
    equal(await state.page.locator('[data-fx=safety] [data-plain]').innerText(), 'All tests ran in a closed space on your Mac, away from your private files.');
    equal(await state.page.locator('[data-fx=now-idle]').innerText(), 'Nothing is running. Finished at 10:00 am.');
    const [asked, answer, things, next, now, safety] = await state.page.evaluate(() => ['asked', 'answer', 'things', 'next', 'now', 'safety'].map((name) =>
      document.querySelector(`[data-fx="${name}"]`).getBoundingClientRect().top));
    check(asked < answer && answer < things && answer < next && next < now && things < safety && now < safety,
      `first screen order: ${[asked, answer, things, next, now, safety]}`);
    const body = await state.page.locator('body').innerText();
    check(!/\bproven\b/i.test(body), 'the page says proven');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    // the board's notes (a badge the runs do not back) are kept, behind one closed line
    equal(await state.page.locator('[data-fx=warnings-title]').innerText(), 'Notes from Factory (1)');
    check((await state.page.locator('[data-fx=warnings]').textContent()).includes('1 goal has a badge on the record that its runs do not back, so that badge is not shown.'), 'unbacked badge warning missing');
    await finishGuards(state);
    await cleanupState(state);
    const old = await openState(browser, home, 'pg-done', {seen: true}); await settleData(old.page);
    equal(await old.page.locator('[data-fx=things]').count(), 0, 'a build without goals shows a checklist of things');
    equal(await old.page.locator('[data-fx=parts]').count(), 1, 'a build without goals lists its parts');
    equal(await old.page.locator('[data-fx=safety]').getAttribute('data-tone'), 'none');
    await cleanupState(old);
  });

  await test('T-DB-91', async () => {
    // Level 2: one line opens to how Factory knows, what was asked, and (for a problem) the words to say.
    const state = await openGoals(browser, home, {context: {permissions: ['clipboard-read', 'clipboard-write']}});
    await openThing(state.page, 'G1.1');
    const more = state.page.locator('[data-fx=thing][data-thing="G1.1"] [data-fx=thing-more]');
    equal(await more.locator('[data-fx=fact]').allInnerTexts(), [
      'Factory tested this 2 times. It worked both times.',
      'Factory added 5 small mistakes to the code on purpose. The test found 4 of them.',
      'Factory also made a harmless change. The test still passed, as it should.']);
    equal(await more.locator('[data-fx=thing-asked]').innerText(), 'Adding a fresh item to an empty list answers with that name and a count of one, saved.');
    equal(await more.locator('[data-fx=thing-agreed]').innerText(), 'You agreed to this test before it ran.');
    equal(await more.locator('[data-fx=say]').count(), 0, 'a thing that works has nothing to say to Claude');
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.1"] [data-fx=thing-row]').getAttribute('aria-expanded'), 'true');
    check(!(await more.innerText()).includes('G1.1'), 'an id is shown on Level 2');
    await openThing(state.page, 'G3.1');
    equal(await state.page.locator('[data-fx=thing-more]').count(), 1, 'two lines are open at once');
    const say = state.page.locator('[data-fx=thing][data-thing="G3.1"] [data-fx=say]');
    equal(await say.locator('[data-fx=say-words]').innerText(), '“Fix this: adding the same item twice gives a count of two. Then test it again.”');
    await say.locator('[data-fx=copy]').click();
    equal(await say.locator('[data-fx=copy]').innerText(), 'Copied');
    equal(await state.page.evaluate(() => navigator.clipboard.readText()), 'Fix this: adding the same item twice gives a count of two. Then test it again.');
    await finishGuards(state);
    await cleanupState(state);
  });

  await test('T-DB-92', async () => {
    // Level 3: the labels, each saying in one line what stands behind it, on hover and on keyboard focus.
    const state = await openGoals(browser, home);
    await openThing(state.page, 'G1.2', true);
    const tech = state.page.locator('[data-fx=thing-tech][data-goal="G1.2"]');
    equal(await tech.getAttribute('data-deep'), '1');
    equal(await tech.locator('[data-fx=badge] .fx2-badge-l').allInnerTexts(), ['Used the real service', 'Sandboxed (macOS)']);
    const real = tech.locator('[data-badge=real_service]');
    const tip = real.locator('[data-fx=badge-tip]');
    check(!(await tip.isVisible()), 'tip shown before hover');
    await real.hover();
    check(await tip.isVisible(), 'tip not shown on hover');
    equal(await tip.innerText(), 'A real call to the service was recorded, and a wrong reply from it made the check fail.');
    equal(await real.getAttribute('title'), 'Used the real service: A real call to the service was recorded, and a wrong reply from it made the check fail.');
    await state.page.mouse.move(5, 5);
    const sandbox = tech.locator('[data-badge=sandboxed]');
    await sandbox.focus();
    check(await sandbox.locator('[data-fx=badge-tip]').isVisible(), 'tip not shown on focus');
    equal(await sandbox.locator('[data-fx=badge-tip]').innerText(), "The checks ran inside Factory's macOS sandbox. They could not read the build folder, key files or your private folders, could write only in their own copy, and could reach only this computer and the hosts you approved. They still ran as your own user.");
    const onTop = await sandbox.locator('[data-fx=badge-tip]').evaluate((node) => {
      const box = node.getBoundingClientRect();
      const hit = document.elementFromPoint(box.right - 12, box.top + box.height / 2);
      return !!hit && (hit === node || node.contains(hit));
    });
    check(onTop, 'the badge tip is hidden behind another part of the page');
    await openThing(state.page, 'G1.1', true);
    equal(await state.page.locator('[data-fx=thing-tech][data-goal="G1.1"] [data-fx=badge] .fx2-badge-l').allInnerTexts(), ["Caught Factory's code changes", 'Sandboxed (macOS)']);
    await openThing(state.page, 'G2.2', true);
    equal(await state.page.locator('[data-fx=thing-tech][data-goal="G2.2"] [data-fx=badge] .fx2-badge-l').allInnerTexts(), ['Needs review: security']);
    check((await state.page.locator('[data-fx=thing-tech][data-goal="G2.2"]').innerText()).includes('Not checked for real'), 'the old result word is missing from Level 3');
    await state.page.screenshot({path: shot('T-DB-92-badge-tip.png')});
    await cleanupState(state);
  });

  await test('T-DB-93', async () => {
    // Level 3 shows every run in order, with links to the evidence the dashboard serves read only.
    const state = await openGoals(browser, home);
    await openThing(state.page, 'G1.1');
    check(!(await state.page.locator('[data-fx=thing][data-thing="G1.1"]').innerText()).includes('run-2026'), 'run ids shown before technical details');
    equal(await state.page.locator('[data-fx=thing-tech]').count(), 0);
    await state.page.locator('[data-fx=thing][data-thing="G1.1"] [data-fx=tech-toggle]').click();
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.1"] [data-fx=tech-toggle]').innerText(), 'Hide technical details ‹');
    const tech = state.page.locator('[data-fx=thing-tech][data-goal="G1.1"]');
    const runs = await tech.locator('[data-fx=goal-run]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-mode'), n.querySelector('[data-fx=run-short]').textContent]));
    equal(runs.map((r) => r[0]), ['normal', 'normal', 'code_break', 'code_break', 'code_break', 'code_break', 'code_break', 'code_break', 'unrelated'],
      'runs are not in the order normal, breaks, control');
    const counts = {};
    runs.forEach((r) => { counts[r.join(':')] = (counts[r.join(':')] || 0) + 1; });
    equal(counts, {'normal:Passed': 2, 'code_break:Caught': 4, 'code_break:Survived': 1, 'code_break:Thrown out': 1, 'unrelated:Still passed': 1});
    equal(await tech.locator('[data-fx=badge-behind]').allInnerTexts(), ['The check caught 4 of 5 breaks. 1 more was thrown out because the code did not build or start.']);
    check((await tech.locator('[data-fx=break-detail]').allInnerTexts()).some((t) => t.includes('answer 405 for an unknown address')), 'break detail missing');
    const text = await tech.innerText();
    check(text.includes('goal: G1.1') && /run: run-\d{8}T/.test(text), 'technical details missing');
    const link = tech.locator('[data-fx=goal-run][data-mode=normal]').first().locator('[data-fx=evidence-link]').first();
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
    // The piece drawer (behind "Show how it was built") shows the goals that piece must meet, with runs and evidence.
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
    equal(await drawer.locator('[data-fx=piece-goal][data-goal="G2.1"] [data-fx=goal-why]').allInnerTexts(), ['The model service was down.']);
    await cleanupState(state);
  });

  await test('T-DB-95', async () => {
    // The word guide (Level 3) gains the goal words, only on a build that has goals.
    const state = await openGoals(browser, home);
    await state.page.locator('details[data-fx=how-built] > summary').click();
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
    // Every marked string on the goals builds passes the kit's own plain-words check, every text is marked,
    // and Levels 1 and 2 never use the words that belong in the technical details.
    const dump = [];
    for (const build of ['pg-goals', 'pg-live']) {
      const state = await openState(browser, home, build, {seen: true, goals: true}); await settleData(state.page);
      await collectMarked(state.page, 'page', dump, `toy/${build}`);
      equal(await unmarkedText(state.page), [], `unmarked text on toy/${build}`);
      for (const [id] of THINGS) {
        await openThing(state.page, id, true);
        await collectMarked(state.page, `thing:${id}`, dump, `toy/${build}`);
        equal(await unmarkedText(state.page), [], `unmarked text on ${id}`);
        await state.page.locator(`[data-fx=thing][data-thing="${id}"] [data-fx=thing-row]`).click();
      }
      if (await state.page.locator('[data-fx=agent-row]').count()) {
        await state.page.locator('[data-fx=agent-row]').first().click();
        await collectMarked(state.page, 'agent', dump, `toy/${build}`);
      }
      await openCardFolds(state.page);
      for (const card of await state.page.locator('[data-piece]').all()) {
        await card.click(); await collectMarked(state.page, `piece:${await card.getAttribute('data-piece')}`, dump, `toy/${build}`); await state.page.keyboard.press('Escape');
      }
      await state.page.getByText('What do these words mean?', {exact: true}).click();
      await collectMarked(state.page, 'legend', dump, `toy/${build}`);
      await state.page.keyboard.press('Escape');
      await state.page.locator('[data-fx=activity]').click();
      for (const row of (await state.page.locator('[data-fx=activity-row]').all()).slice(0, 12)) await row.click();
      await collectMarked(state.page, 'activity', dump, `toy/${build}`);
      equal(await unmarkedText(state.page), [], `unmarked activity text on toy/${build}`);
      await state.page.locator('[data-fx=activity-back]').click();
      await state.page.locator('[data-fx=all-builds]').click();
      await collectMarked(state.page, 'builds', dump, `toy/${build}`);
      await cleanupState(state);
    }
    check(dump.length >= 400, `too few strings collected: ${dump.length}`);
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
    dump.filter((item) => !item.deep).forEach((item) => check(!LEVEL3_WORDS.test(item.text), `Level 3 word on Level 1 or 2: ${item.text}`));
  });
}

/* ---------- the new screens: agents at work, Activity, the build list (simple dashboard) ---------- */
async function simpleCases(browser, home) {
  await test('T-DB-100', async () => {
    // Agents working: "Right now" lists who works on what, how long and with which model; a click shows its steps.
    const state = await openState(browser, home, 'pg-live', {seen: true}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Working');
    equal(await state.page.locator('[data-fx=next-text]').innerText(), 'Nothing right now. Factory is working. This page updates by itself.');
    equal(await state.page.locator('[data-fx=next-step]').count(), 0);
    const agent = state.page.locator('[data-fx=agent]');
    equal(await agent.count(), 1);
    equal(await agent.locator('[data-fx=agent-who]').innerText(), 'Builder');
    equal(await agent.locator('[data-fx=agent-doing]').innerText(), 'is making the fixes the checker asked for.');
    equal(await agent.locator('[data-fx=agent-part]').innerText(), 'Counting again');
    equal(await agent.locator('[data-fx=agent-model]').innerText(), 'Claude Opus 5.5');
    equal(await agent.locator('[data-fx=agent-model]').getAttribute('data-exempt-kind'), 'model-name');
    equal(await agent.locator('[data-fx=agent-took]').innerText(), '8 min');
    equal(await state.page.locator('[data-fx=thing][data-thing="G3.1"] [data-fx=thing-live]').innerText(), 'The builder is working on this part now.');
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.2"] [data-fx=thing-live]').count(), 0);
    await agent.locator('[data-fx=agent-row]').click();
    const steps = agent.locator('[data-fx=agent-step]');
    equal(await steps.count(), 6);
    equal(await steps.nth(5).innerText().then((t) => t.replace(/\s+/g, ' ').trim()), '10:08 am Read ~/.ssh/config Refused');
    check(await steps.nth(5).evaluate((n) => n.classList.contains('fs-refused')), 'the refused step is not marked');
    equal(await agent.locator('[data-fx=agent-note]').innerText(), 'Factory recorded each step of this agent.');
    equal(await agent.locator('[data-fx=not-recorded]').count(), 0);
    await cleanupState(state);
    // a build whose agent steps were not recorded says so, next to the one line it has
    const old = await openState(browser, home, 'pg1', {seen: true}); await settleData(old.page);
    await old.page.locator('[data-fx=agent-row]').first().click();
    const open = old.page.locator('[data-fx=agent].fs-open');
    equal(await open.locator('[data-fx=agent-step]').count(), 1);
    check((await open.locator('[data-fx=agent-step]').innerText()).includes('Started. Model: Claude'), 'the start line is missing');
    equal(await open.locator('[data-fx=not-recorded]').innerText(), 'not recorded');
    equal(await open.locator('[data-fx=agent-note]').innerText(), 'Factory records when this agent started, its model and how long it runs. It did not record each step inside the agent for this build.');
    await cleanupState(old);
  });

  await test('T-DB-101', async () => {
    // Activity, one click away: newest first, filters with counts, errors red, refusals orange, rows open.
    const state = await openState(browser, home, 'pg-live', {seen: true}); await settleData(state.page);
    await state.page.locator('[data-fx=activity]').click();
    equal(new URL(state.page.url()).searchParams.get('view'), 'activity');
    equal(await state.page.locator('[data-fx=activity-title]').innerText(), 'Activity');
    const counts = await state.page.locator('[data-fx=filter]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-filter'), Number(n.querySelector('[data-fx=filter-count]').textContent)]));
    equal(counts.map((c) => c[0]), ['all', 'errors', 'tests', 'ai', 'tools']);
    const all = counts[0][1];
    equal(await state.page.locator('[data-fx=activity-row]').count(), all);
    const times = await state.page.locator('[data-fx=activity-row]').evaluateAll((rows) => rows.map((r) => r.getAttribute('data-row')));
    check(times[0] === 'r1', 'rows are not newest first');
    for (const [key, word] of [['errors', null], ['tests', 'Test run'], ['ai', 'AI service call']]) {
      await state.page.locator(`[data-fx=filter][data-filter=${key}]`).click();
      const rows = state.page.locator('[data-fx=activity-row]');
      equal(await rows.count(), counts.find((c) => c[0] === key)[1], `${key} count`);
      const kinds = await rows.evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-kind'), n.getAttribute('data-result')]));
      if (word) kinds.forEach((k) => equal(k[0], word));
      else kinds.forEach((k) => check(['failed', 'refused', 'noresult'].includes(k[1]), `not an error: ${k}`));
    }
    await state.page.locator('[data-fx=filter][data-filter=errors]').click();
    const edge = (sel) => state.page.locator(sel).first().evaluate((r) => getComputedStyle(r.querySelector('td')).boxShadow);
    check((await edge('[data-fx=activity-row][data-result=failed]')).includes('rgb(255, 107, 97)'), 'a failed row has no red edge');
    check((await edge('[data-fx=activity-row][data-result=refused]')).includes('rgb(255, 140, 60)'), 'a refused row has no orange edge');
    await state.page.locator('[data-fx=filter][data-filter=tools]').click();
    equal(await state.page.locator('[data-fx=activity-row]').evaluateAll((rows) => rows.map((r) => [r.getAttribute('data-kind'), r.getAttribute('data-result')])), [
      ['Refusal', 'refused'], ['Refusal', 'refused'], ['Tool call', 'refused'], ['Command', 'ok'], ['Tool call', 'ok'], ['Tool call', 'ok'], ['Tool call', 'ok']]);
    const refused = state.page.locator('[data-fx=activity-row][data-kind="Tool call"][data-result=refused]');
    await refused.click();
    equal(await refused.getAttribute('aria-expanded'), 'true');
    const detail = state.page.locator('[data-fx=activity-detail]');
    equal(await detail.locator('[data-fx=activity-detail-text]').innerText(), 'The closed space or Factory said no to this step.');
    check((await detail.locator('[data-fx=activity-log]').innerText()).includes('target: ~/.ssh/config'), 'log lines missing');
    equal(await detail.locator('[data-fx=activity-source]').innerText(), "Saved by Factory: one step inside the agent's own session.");
    equal(await state.page.locator('[data-fx=activity-missing]').count(), 0, 'a build with recorded steps says they are missing');
    await state.page.reload({waitUntil: 'domcontentloaded', timeout: 3000}); await settleData(state.page);
    equal(await state.page.locator('[data-fx=activity-title]').count(), 1, 'the Activity view did not survive a reload');
    await state.page.locator('[data-fx=activity-back]').click();
    check(/ things you asked for work\./.test(await answerOf(state.page)), 'back did not return to the first screen');
    await finishGuards(state);
    await cleanupState(state);
    // without recorded steps, the view says so once, with the tag, and still lists what Factory saved
    const goals = await openState(browser, home, 'pg-goals', {seen: true, path: '/?build=toy/pg-goals&view=activity'}); await settleData(goals.page);
    equal(await goals.page.locator('[data-fx=activity-missing] [data-fx=not-recorded]').innerText(), 'not recorded');
    check((await goals.page.locator('[data-fx=activity-missing]').innerText()).includes('Factory did not record each step of the agents in this build.'), 'missing note');
    equal(await goals.page.locator('[data-fx=activity-row][data-kind="Test run"]').count(), 16, 'every sealed run: 9, 5, 1 and 1');
    equal(await goals.page.locator('[data-fx=activity-row][data-kind="AI service call"]').count(), 4);
    await cleanupState(goals);
  });

  await test('T-DB-102', async () => {
    // The build list explains its words in plain lines (Level 3, closed): four, then two for older builds.
    const state = await openState(browser, home, 'pg1', {seen: true, path: '/?view=builds'}); await settleData(state.page);
    equal(await state.page.title(), 'Your builds · factory');
    check(!(await state.page.locator('details[data-fx=build-words]').evaluate((d) => d.open)), 'the word guide is open');
    await state.page.locator('details[data-fx=build-words] > summary').click();
    equal(await state.page.locator('[data-fx=build-word-row] b').allInnerTexts(), ['Working', 'Needs you', 'Stuck', 'Done',
      'Old, not finished', 'Made with an older Factory']);
    await cleanupState(state);
  });

  await test('T-DB-103', async () => {
    // Screenshots of the real dashboard, named to compare with the mockup's shots.
    const scenarios = [
      ['real-1-finished.png', 'pg-goals', null],
      ['real-2-item-opened.png', 'pg-goals', async (p) => { await openThing(p, 'G1.1'); await p.locator('[data-thing="G1.1"]').scrollIntoViewIfNeeded(); }],
      ['real-2b-broken-item-opened.png', 'pg-goals', async (p) => { await openThing(p, 'G3.1'); }],
      ['real-3-technical-details.png', 'pg-goals', async (p) => { await openThing(p, 'G1.1', true); await p.locator('[data-fx=thing-tech]').scrollIntoViewIfNeeded(); }],
      ['real-1b-agents-working.png', 'pg-live', null],
      ['real-1c-agent-steps-opened.png', 'pg-live', async (p) => { await p.locator('[data-fx=agent-row]').click(); }],
      ['real-4-stuck.png', 'pg-stop', null],
      ['real-5-build-list.png', 'pg-stop', async (p) => { await p.locator('[data-fx=all-builds]').click(); }],
      ['real-7-activity.png', 'pg-live', async (p) => { await p.locator('[data-fx=activity]').click(); }],
      ['real-7b-activity-errors-only.png', 'pg-live', async (p) => { await p.locator('[data-fx=activity]').click(); await p.locator('[data-filter=errors]').click(); }],
      ['real-7c-activity-row-opened.png', 'pg-live', async (p) => { await p.locator('[data-fx=activity]').click(); await p.locator('[data-filter=tools]').click(); await p.locator('[data-fx=activity-row][data-kind="Tool call"][data-result=refused]').click(); }],
      ['real-7d-activity-agent-tool-calls.png', 'pg-live', async (p) => { await p.locator('[data-fx=activity]').click(); await p.locator('[data-filter=tools]').click(); }],
      ['real-8-finished-no-goals.png', 'pg-done', null],
      ['real-9-narrow.png', 'pg-goals', null, {viewport: {width: 900, height: 900}}],
    ];
    for (const [name, build, action, context] of scenarios) {
      const state = await openState(browser, home, build, {seen: true, context});
      await settleData(state.page);
      if (action) await action(state.page);
      if (context) check(await state.page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'narrow page overflows');
      await settleMotion(state.page);
      await state.page.screenshot({path: shot(name), fullPage: false});
      await finishGuards(state);
      await cleanupState(state);
      check(fs.statSync(shot(name)).size >= 20000, `${name} is too small`);
    }
  });
}

/* ---------- older builds: made with an older Factory, and old builds never finished ---------- */
async function olderCases(browser, temp) {
  const home = path.join(temp, 'older-home');
  const made = runSync('/usr/bin/python3', ['-I', OLDER_FIXTURE, home], null, 60000);
  if (made.status !== 0) fail(`older fixture generation failed: ${made.stdout}${made.stderr}`);
  const open = (suffix) => openState(browser, home, 'older', {seen: true, now: OLDER_NOW, path: suffix});

  await test('T-DB-110', async () => {
    // The build list: the headline counts only active builds, old builds hide behind one line, last.
    const state = await open('/?view=builds'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '2 builds need you. 2 are done.');
    const rows = () => state.page.locator('[data-fx=build-row]').evaluateAll((nodes) => nodes.map((n) => [
      n.getAttribute('data-build'), n.querySelector('[data-fx=build-word]').textContent]));
    equal(await rows(), [['toy/new-no-anchor', 'Needs you'], ['toy/active', 'Needs you'],
      ['notes/old-sealed', 'Done'], ['factory/old-finished', 'Done']]);
    equal(await state.page.locator('[data-fx=show-old]').innerText(), 'Show 3 older builds');
    equal(await state.page.locator('[data-fx=show-old]').getAttribute('aria-expanded'), 'false');
    const finished = state.page.locator('[data-fx=build-row][data-build="factory/old-finished"]');
    equal(await finished.locator('[data-fx=older-label]').innerText(), 'Made with an older Factory');
    equal(await finished.locator('[data-fx=older-note]').innerText(), 'Not verified: this build was made before Factory sealed its records.');
    equal(await finished.locator('[data-fx=older-note]').getAttribute('data-exempt-kind'), 'older-record');
    equal(await finished.locator('[data-fx=build-row-line]').innerText(), 'Everything is finished. Nothing is left to do.');
    equal(await state.page.locator('[data-fx=build-row][data-build="toy/active"] [data-fx=build-row-older]').count(), 0);
    equal(await unmarkedText(state.page), [], 'unmarked build list text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the build list: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-110-older-build-list.png'), fullPage: true});
    await state.page.locator('[data-fx=show-old]').click();
    equal(await state.page.locator('[data-fx=show-old]').innerText(), 'Hide the older builds');
    equal((await rows()).slice(4), [['toy/old-shout', 'Old, not finished'], ['proj/old-first-try', 'Old, not finished'],
      ['demo/old-abandoned', 'Old, not finished']]);
    equal(await state.page.locator('[data-fx=build-row][data-old="1"]').count(), 3);
    equal(await state.page.locator('[data-fx=build-row][data-build="demo/old-abandoned"] [data-fx=build-row-line]').innerText(),
      'Nothing has happened in this build for 11 days, and it was never finished.');
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '2 builds need you. 2 are done.');
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-110-older-build-list-shown.png'), fullPage: true});
    await state.page.locator('details[data-fx=build-words] > summary').click();
    equal(await state.page.locator('[data-fx=build-word-row] b').allInnerTexts(),
      ['Working', 'Needs you', 'Stuck', 'Done', 'Old, not finished', 'Made with an older Factory']);
    await finishGuards(state);
    await cleanupState(state);
  });

  await test('T-DB-111', async () => {
    // A build made with an older Factory: its status as saved, not verified, no alarm, nothing checked.
    const state = await open('/?build=factory/old-finished'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Done');
    equal(await state.page.locator('[data-fx=older] [data-fx=older-label]').innerText(), 'Made with an older Factory');
    equal(await state.page.locator('[data-fx=older] [data-fx=older-note]').innerText(), 'Not verified: this build was made before Factory sealed its records.');
    equal(await state.page.locator('[data-fx=alert]').count(), 0, 'no changed-outside-Factory alarm on an older build');
    equal(await state.page.locator('[data-fx=thing]').count(), 0, 'nothing shown as checked');
    check(!(await state.page.locator('.fx2-data').innerText()).includes('changed outside Factory'), 'changed outside Factory shown');
    equal(await state.page.locator('[data-fx=asked-missing]').innerText(), 'Factory did not save your own words for this build.');
    equal(await unmarkedText(state.page), [], 'unmarked older build text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-111-older-finished.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
    // a new build whose anchor was deleted still says its record was changed outside Factory
    const doubt = await open('/?build=toy/new-no-anchor'); await settleData(doubt.page);
    check((await doubt.page.locator('[data-fx=alert]').innerText()).includes('changed outside Factory'), 'the doubt alert is missing');
    equal(await doubt.page.locator('[data-fx=older]').count(), 0);
    await settleMotion(doubt.page);
    await doubt.page.screenshot({path: shot('T-DB-111-new-no-anchor.png'), fullPage: true});
    await finishGuards(doubt);
    await cleanupState(doubt);
  });

  await test('T-DB-112', async () => {
    // Builds the owner hid (factory hide): left out of the list and the headline, one line shows them,
    // and a hidden build still opens by its link.
    for (const build of ['factory/old-finished', 'proj/old-first-try']) {
      const hid = runSync('/usr/bin/python3', [FACTORY, 'hide', build],
        {FACTORY_HOME: home, HOME: path.dirname(home), FACTORY_OSASCRIPT_BIN: '/usr/bin/false', PYTHONDONTWRITEBYTECODE: '1'}, 20000);
      if (hid.status !== 0) fail(`factory hide ${build} failed: ${hid.stdout}${hid.stderr}`);
    }
    const state = await open('/?view=builds'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '2 builds need you. 1 is done.');
    const shown = () => state.page.locator('[data-fx=build-row]').evaluateAll((nodes) => nodes.map((n) => n.getAttribute('data-build')));
    equal(await shown(), ['toy/new-no-anchor', 'toy/active', 'notes/old-sealed']);
    equal(await state.page.locator('[data-fx=show-old]').innerText(), 'Show 2 older builds');
    equal(await state.page.locator('[data-fx=show-hidden]').innerText(), 'Show 2 hidden builds');
    await state.page.locator('[data-fx=show-hidden]').click();
    equal(await state.page.locator('[data-fx=show-hidden]').innerText(), 'Stop showing the hidden builds');
    equal(await state.page.locator('[data-fx=build-row][data-hidden="1"]').evaluateAll((nodes) => nodes.map((n) => n.getAttribute('data-build'))),
      ['factory/old-finished', 'proj/old-first-try']);
    equal(await state.page.locator('[data-fx=build-row][data-hidden="1"] [data-fx=hidden-label]').allInnerTexts(), ['Hidden', 'Hidden']);
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '2 builds need you. 1 is done.');
    equal(await unmarkedText(state.page), [], 'unmarked build list text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the build list: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-112-hidden-builds-shown.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
    const link = await open('/?build=factory/old-finished'); await settleData(link.page);
    equal(await link.page.locator('[data-fx=build-name]').innerText(), 'Make the factory loop on goals');
    equal(await link.page.locator('[data-fx=build-word]').innerText(), 'Done');
    await finishGuards(link);
    await cleanupState(link);
  });
}

/* ---------- a closed build never says Done while a part did not finish or a gate was never recorded ---------- */
async function honestCases(browser, temp) {
  const home = path.join(temp, 'honest-home');
  const made = runSync('/usr/bin/python3', ['-I', OLDER_FIXTURE, home, 'honest'], null, 60000);
  if (made.status !== 0) fail(`honest fixture generation failed: ${made.stdout}${made.stderr}`);
  const open = (suffix) => openState(browser, home, 'honest', {seen: true, now: '2026-06-02T18:00:00Z', path: suffix});

  await test('T-DB-113', async () => {
    const list = await open('/?view=builds'); await settleData(list.page);
    equal(await list.page.locator('[data-fx=builds-count]').innerText(), '1 build needs you.');
    const row = list.page.locator('[data-fx=build-row][data-build="shop/basket"]');
    equal(await row.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await row.locator('[data-fx=build-row-line]').innerText(), 'Finished, but 1 part did not finish, and a planned step was never recorded.');
    await settleMotion(list.page);
    await list.page.screenshot({path: shot('T-DB-113-closed-with-gaps-list.png'), fullPage: true});
    await finishGuards(list);
    await cleanupState(list);
    const state = await open('/?build=shop/basket'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await answerOf(state.page), '2 of 3 parts are done. 1 stopped before the end.');
    equal(await headlineAgreesWithWord(state.page), 'Needs you');
    equal(await state.page.locator('[data-fx=part]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-part'), n.getAttribute('data-kind'),
      n.querySelector('[data-fx=part-word]').textContent])),
      [['A', 'done', 'Done'], ['B', 'stopped', 'Stopped'], ['C', 'replaced', 'Replaced by a later try'], ['D', 'done', 'Done']]);
    equal(await state.page.locator('[data-fx=part][data-part="C"] [data-fx=part-why]').innerText(), 'A later try of the same part took its place.');
    equal(await state.page.locator('[data-fx=next-title]').allInnerTexts(),
      ['Look at Basket total. It did not finish.', 'This step was never recorded: Release decision.']);
    equal(await state.page.locator('[data-fx=next-step] [data-fx=say-words]').allInnerTexts(),
      ['“Look at why Basket total did not finish, then run it again.”', '“Show me what this build changed so I can review it.”']);
    equal(await state.page.locator('[data-fx=next-text]').count(), 0);
    const text = await state.page.locator('.fx2-data').innerText();
    check(!text.includes('Nothing is left to do') && !text.includes('This build is done'), 'the page still says the build is done');
    equal(await unmarkedText(state.page), [], 'unmarked text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-113-closed-with-gaps.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
  });
}

/* ---------- the look of web parts and the explorer's findings (the design step) ---------- */
async function lookCases(browser, temp) {
  const home = path.join(temp, 'look-home');
  const made = runSync('/usr/bin/python3', ['-I', OLDER_FIXTURE, home, 'look'], null, 60000);
  if (made.status !== 0) fail(`look fixture generation failed: ${made.stdout}${made.stderr}`);
  const open = (suffix) => openState(browser, home, 'look', {seen: true, now: '2026-06-02T18:00:00Z', path: suffix});
  const LOOK_LINE = 'Finished, but the look of Show totals with tax needs you to check it, and the explorer found 1 thing you have not looked at.';

  await test('T-DB-120', async () => {
    // A closed build whose look waits for the owner, with an explorer finding nobody acted on: Needs you, not Done.
    const list = await open('/?view=builds'); await settleData(list.page);
    equal(await list.page.locator('[data-fx=builds-count]').innerText(), '1 build needs you. 1 is done.');
    const row = list.page.locator('[data-fx=build-row][data-build="shop/look"]');
    equal(await row.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await row.locator('[data-fx=build-row-line]').innerText(), LOOK_LINE);
    equal(await list.page.locator('[data-fx=build-row][data-build="shop/look-ok"] [data-fx=build-word]').innerText(), 'Done');
    await settleMotion(list.page);
    await list.page.screenshot({path: shot('T-DB-120-look-build-list.png'), fullPage: true});
    await finishGuards(list);
    await cleanupState(list);

    const state = await open('/?build=shop/look'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await answerOf(state.page), 'All 3 parts are done. The look and what the explorer found still need you.');
    equal(await headlineAgreesWithWord(state.page), 'Needs you');
    equal(await state.page.locator('[data-fx=answer] .fs-t-needs').count(), 2);
    const look = state.page.locator('[data-fx=look][data-look="D"]');
    equal(await look.count(), 1);
    equal(await look.getAttribute('data-kind'), 'needs_person');
    equal(await look.locator('[data-fx=look-name]').innerText(), 'Show totals with tax');
    equal(await look.locator('[data-fx=look-line]').innerText(), 'Needs a person to check: the look');
    equal(await look.locator('[data-fx=look-word]').innerText(), 'Needs a person to check');
    // What should I do next: one step with the two commands to copy, the look first
    equal(await state.page.locator('[data-fx=next-title]').allInnerTexts(),
      ['Look at the pages of Show totals with tax, then approve the look or send it back.', 'Read what the explorer found.']);
    equal(await state.page.locator('[data-fx=next-step]').first().locator('[data-fx=command-words]').allInnerTexts(),
      ['factory design approve D --note "What I looked at"', 'factory design fix D']);
    equal(await state.page.locator('[data-fx=next-step]').first().locator('[data-fx=command-words]').first().getAttribute('data-exempt-kind'), 'owner-command');
    equal(await state.page.locator('[data-fx=next-step]').first().locator('[data-fx=copy]').count(), 2);
    equal(await state.page.locator('[data-fx=next-text]').count(), 0);
    const text = await state.page.locator('.fx2-data').innerText();
    check(!text.includes('Nothing is left to do') && !text.includes('This build is done'), 'the page still says the build is done');
    check(!/\bpass(ed)?\b/i.test(text.replace(/never a pass or a fail/gi, '')), 'the look is shown as a pass or a fail');
    equal(await unmarkedText(state.page), [], 'unmarked text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-120-look-needs-you.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
  });

  await test('T-DB-121', async () => {
    // Level 2: the notes are notes, never a pass or a fail; Level 3: the pictures Factory took, loaded from the record.
    const state = await open('/?build=shop/look'); await settleData(state.page);
    const look = state.page.locator('[data-fx=look][data-look="D"]');
    await look.locator('[data-fx=look-row]').click();
    equal(await look.locator('[data-fx=look-fact]').allInnerTexts(), [
      "Factory took 2 pictures of this part's pages and showed them to a second AI that only looks at how pages look.",
      'What it says are notes for you, never a pass or a fail.',
      'Factory also checked the main button with plain code. It left notes for you.']);
    equal(await look.locator('[data-fx=look-note]').count(), 6);
    equal(await look.locator('[data-fx=look-note-text]').first().getAttribute('data-exempt-kind'), 'review-note');
    equal(await look.locator('[data-fx=look-check-note]').allInnerTexts(),
      ['The main button Add to basket has text contrast 3.1 to 1 on one page, under 4.5 to 1.']);
    equal(await look.locator('[data-fx=look-fix]').allInnerTexts(), ['Line the totals box up with the list.']);
    equal(await look.locator('[data-fx=look-tech]').count(), 0);
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on Level 2: ${line}`);
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-121-look-notes.png'), fullPage: true});
    await look.locator('[data-fx=look-tech-toggle]').click();
    const tech = look.locator('[data-fx=look-tech]');
    equal(await tech.getAttribute('data-deep'), '1');
    equal(await tech.locator('[data-fx=look-shot-page]').allInnerTexts(), ['The page /', 'The page /?empty=1']);
    const imgs = tech.locator('img');
    equal(await imgs.count(), 2);
    for (const img of await imgs.all()) {
      await img.evaluate((n) => n.complete ? null : new Promise((r) => { n.onload = r; n.onerror = r; }));
      equal(await img.evaluate((n) => [n.naturalWidth, n.naturalHeight]), [160, 100]);
    }
    equal(await unmarkedText(state.page), [], 'unmarked text');
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-121-look-pictures.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
  });

  await test('T-DB-122', async () => {
    // After the owner approves: "You approved the look" with the owner's note, and the build is Done.
    const state = await open('/?build=shop/look-ok'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Done');
    const look = state.page.locator('[data-fx=look][data-look="D"]');
    equal(await look.getAttribute('data-kind'), 'approved');
    equal(await look.locator('[data-fx=look-line]').innerText(), 'You approved the look');
    equal(await look.locator('[data-fx=look-word]').innerText(), 'You approved');
    equal(await look.locator('[data-fx=look-owner-note]').innerText(), 'I looked at both pages; the totals box is fine for now.');
    equal(await look.locator('[data-fx=look-owner-note]').getAttribute('data-exempt-kind'), 'owner-reason');
    equal(await state.page.locator('[data-fx=command]').count(), 0);
    // every marked string of both builds passes the kit's own plain-words check
    const dump = [];
    await collectMarked(state.page, 'look-ok', dump, 'shop/look-ok');
    await look.locator('[data-fx=look-row]').click();
    await collectMarked(state.page, 'look-ok:notes', dump, 'shop/look-ok');
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-122-look-approved.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
    const other = await open('/?build=shop/look'); await settleData(other.page);
    await collectMarked(other.page, 'look', dump, 'shop/look');
    await other.page.locator('[data-fx=look][data-look="D"] [data-fx=look-row]').click();
    await other.page.locator('[data-fx=look-tech-toggle]').click();
    await collectMarked(other.page, 'look:tech', dump, 'shop/look');
    await finishGuards(other);
    await cleanupState(other);
    const file = path.join(EVIDENCE, 'dashboard-text-look.json');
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
    check(dump.length >= 30, `too few strings collected: ${dump.length}`);
    dump.forEach((item) => check(!/\u2014/.test(item.text), `bad word in ${item.text}`));
    dump.filter((item) => !item.deep).forEach((item) => check(!LEVEL3_WORDS.test(item.text), `Level 3 word on Level 1 or 2: ${item.text}`));
  });
}

/* ---------- Factory 5, build mode: who checked each goal, what waits for the owner, and the time and cost ---------- */
async function buildModeCases(browser, temp) {
  const home = path.join(temp, 'build-home');
  const made = runSync('/usr/bin/python3', ['-I', OLDER_FIXTURE, home, 'build'], {FACTORY_OSASCRIPT_BIN: '/usr/bin/true'}, 180000);
  if (made.status !== 0) fail(`build mode fixture generation failed: ${made.stdout}${made.stderr}`);
  const now = new Date(Date.now() + 5 * 60000).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const open = (suffix) => openState(browser, home, 'build-mode', {seen: true, now, path: suffix});

  await test('T-DB-130', async () => {
    const state = await open('/?build=shop/build-mode'); await settleData(state.page);
    equal(await state.page.locator('[data-fx=build-word]').innerText(), 'Needs you');
    equal(await answerOf(state.page), '1 of 3 things you asked for work. 1 waits for you to try it. 1 the AI tried like a person.');
    equal(await headlineAgreesWithWord(state.page), 'Needs you');
    // one goal of each kind, each saying plainly who checked it; never "Factory ran it" for a goal Factory did not run
    equal(await state.page.locator('[data-fx=thing]').evaluateAll((nodes) => nodes.map((n) => [n.getAttribute('data-thing'),
      n.getAttribute('data-kind'), n.getAttribute('data-check'), n.querySelector('[data-fx=thing-word]').textContent])),
      [['G1.2', 'try', 'owner', 'Waiting for you to try it'], ['G1.3', 'ai', 'explorer', 'AI tried it like a person'],
       ['G1.1', 'works', 'factory', 'Works']]);
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.1"] [data-fx=thing-check]').innerText(), 'Factory ran it');
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.2"] [data-fx=thing-check]').count(), 0);
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.3"] [data-fx=thing-check]').count(), 0);
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.2"] [data-fx=thing-why]').innerText(),
      'Factory built this but cannot check it itself. Try it, then tell Factory what you saw.');
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.3"] [data-fx=owner-words]').innerText(),
      'I read its run: it added three items, each showed its count.');
    const ran = await state.page.locator('[data-fx=thing]').evaluateAll((nodes) => nodes.filter((n) => n.getAttribute('data-check') !== 'factory')
      .map((n) => n.textContent).join(' '));
    check(!/Factory ran it/.test(ran), 'a goal Factory did not run says Factory ran it');
    // What should I do next: try it yourself, with the command only the owner runs
    equal(await state.page.locator('[data-fx=next-title]').allInnerTexts(),
      ['Try it: the list looks right on your own phone. Then tell Factory what you saw.']);
    equal(await state.page.locator('[data-fx=next-how]').innerText(), 'Open the list on your phone and add two items');
    equal(await state.page.locator('[data-fx=next-how]').getAttribute('data-exempt-kind'), 'owner-reason');
    equal(await state.page.locator('[data-fx=next-step] [data-fx=command-words]').allInnerTexts(), ['factory checked G1.2 --note "What I saw"']);
    // the time and cost box: real counts, and "not readable" where the agent's numbers could not be read
    equal(await state.page.locator('[data-fx=meter] h2').innerText(), 'Time and cost');
    const meter = await state.page.locator('[data-fx=meter-line]').allInnerTexts();
    equal(meter.slice(1), ['Agent calls: 2.', 'AI usage so far: 12,400 pieces of text in, 1,800 out; some calls were not readable.',
      'Calls to outside services: none.']);
    check(/^Time so far: /.test(meter[0]), `time line: ${meter[0]}`);
    equal(await state.page.locator('[data-fx=meter-role]').allInnerTexts(),
      ['The builder: 1 call, 12,400 pieces of text in, 1,800 out.', 'The checker: 1 call, not readable.']);
    // Level 2 of the owner goal says who checks it
    await state.page.locator('[data-fx=thing][data-thing="G1.2"] [data-fx=thing-row]').click();
    equal(await state.page.locator('[data-fx=thing][data-thing="G1.2"] [data-fx=fact]').allInnerTexts(),
      ['Factory cannot check this one itself, so you check it in real life.',
       'Factory built it. Nothing counts this as working until you say what you saw.']);
    equal(await unmarkedText(state.page), [], 'unmarked text');
    for (const line of await levelOneTwoStrings(state.page)) check(!LEVEL3_WORDS.test(line), `Level 3 word on the first screen: ${line}`);
    const dump = [];
    await collectMarked(state.page, 'build-mode', dump, 'shop/build-mode');
    const file = path.join(EVIDENCE, 'dashboard-text-build-mode.json');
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
    dump.forEach((item) => check(!/\u2014/.test(item.text), `bad word in ${item.text}`));
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-130-build-mode.png'), fullPage: true});
    await finishGuards(state);
    await cleanupState(state);
  });
}

/* ---------- the build list grouped under each project (display only) ---------- */
async function projectCases(browser, temp) {
  const home = path.join(temp, 'projects-home');
  const made = runSync('/usr/bin/python3', ['-I', OLDER_FIXTURE, home, 'projects'], null, 60000);
  if (made.status !== 0) fail(`projects fixture generation failed: ${made.stdout}${made.stderr}`);

  await test('T-DB-123', async () => {
    const state = await openState(browser, home, 'projects', {seen: true, now: '2026-06-02T18:00:00Z', path: '/?view=builds'});
    await settleData(state.page);
    // the top headline stays as it is
    equal(await state.page.locator('[data-fx=builds-count]').innerText(), '1 build needs you. 3 are done.');
    // one heading per project with its plain name and a one-line count; the one that needs you first;
    // a project whose builds are all hidden has no heading
    equal(await state.page.locator('[data-fx=project]').evaluateAll((ns) => ns.map((n) => [n.getAttribute('data-project'), n.textContent])),
      [['shop', 'Shop: 2 builds. 1 needs you, 1 is done.'], ['toy', 'Toy: 1 build. It is done.'], ['notes', 'Notes app: 1 build. It is done.']]);
    // under each heading its builds, in the existing order; hidden builds stay out of their group
    const order = await state.page.locator('[data-fx=builds] > *').evaluateAll((ns) => ns.map((n) =>
      n.getAttribute('data-project') ? 'project:' + n.getAttribute('data-project') :
      n.getAttribute('data-build') ? n.getAttribute('data-build') : n.getAttribute('data-fx')));
    equal(order, ['project:shop', 'shop/basket-2', 'shop/basket', 'project:toy', 'toy/shout', 'project:notes', 'notes/memory', 'show-hidden']);
    equal(await state.page.locator('[data-fx=show-hidden]').innerText(), 'Show 2 hidden builds');
    equal(await state.page.locator('[data-fx=build-row][data-build="shop/basket"] [data-fx=build-word]').innerText(), 'Needs you');
    // every listed build: its headline agrees with its word
    for (const key of ['shop/basket', 'shop/basket-2', 'toy/shout', 'notes/memory']) {
      const one = await openState(browser, home, 'projects', {seen: true, now: '2026-06-02T18:00:00Z', path: `/?build=${key}`});
      await settleData(one.page);
      await headlineAgreesWithWord(one.page);
      await finishGuards(one);
      await cleanupState(one);
    }
    equal(await unmarkedText(state.page), [], 'unmarked text');
    const dump = [];
    await collectMarked(state.page, 'projects', dump, 'projects');

    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-123-builds-by-project.png'), fullPage: true});
    // shown on request, the hidden builds are listed at the bottom as before, outside every group
    await state.page.locator('[data-fx=show-hidden]').click();
    const shown = await state.page.locator('[data-fx=builds] > *').evaluateAll((ns) => ns.map((n) =>
      n.getAttribute('data-build') || n.getAttribute('data-fx')));
    equal(shown[shown.length - 3], 'show-hidden');
    check(shown.slice(-2).sort().join() === ['maps/routes', 'toy/shout-old'].join(), `hidden builds at the bottom: ${shown}`);
    equal(await state.page.locator('[data-fx=project][data-project="maps"]').count(), 0);
    await collectMarked(state.page, 'projects:hidden', dump, 'projects');
    await settleMotion(state.page);
    await state.page.screenshot({path: shot('T-DB-123-builds-by-project-hidden-shown.png'), fullPage: true});
    // the top headline stays as it was before the groups, so it is not part of this check
    dump.splice(0, dump.length, ...dump.filter((item) => item.text !== '1 build needs you. 3 are done.'));
    const file = path.join(EVIDENCE, 'dashboard-text-projects.json');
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
    dump.filter((item) => !item.deep).forEach((item) => check(!LEVEL3_WORDS.test(item.text), `Level 3 word on the build list: ${item.text}`));
    await finishGuards(state);
    await cleanupState(state);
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
    await simpleCases(browser, home);
    await olderCases(browser, temp);
    await honestCases(browser, temp);
    await lookCases(browser, temp);
    await projectCases(browser, temp);
    await buildModeCases(browser, temp);
  } finally {
    for (const server of Array.from(liveServers)) await stopServer(server);
    await browser.close();
  }
  return results.some((result) => !result.ok) ? 1 : 0;
}

main().then((code) => { process.exitCode = code; }).catch((error) => {
  console.error(`dashboard-ui: ${error.stack || error}`); process.exitCode = 1;
});
