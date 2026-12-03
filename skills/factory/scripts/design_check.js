// Factory's main action check (design.py): reads the computed styles of the page's one main action in a headless
// browser and prints them as one JSON line. It judges nothing: design.judge_main_action, plain Python with no AI,
// decides whether it is visible, not disabled and has a text contrast of at least 4.5:1.
//
//   node design_check.js <url> <label>
//
// Playwright comes from FACTORY_PLAYWRIGHT_MODULE (the folder of the playwright or playwright-core package).
// Factory runs this inside its sandbox, where only the app's private port can be reached.
'use strict';

const [url, label] = process.argv.slice(2);
const where = process.env.FACTORY_PLAYWRIGHT_MODULE || 'playwright';

async function main() {
  const pw = require(where);
  const browser = await pw.chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    await page.goto(url, {waitUntil: 'load', timeout: 30000});
    const found = await page.evaluate((wanted) => {
      const norm = (text) => String(text || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const target = norm(wanted);
      const picks = [...document.querySelectorAll(
        'button, a, [role="button"], input[type="submit"], input[type="button"]')].filter(
        (el) => norm(el.tagName === 'INPUT' ? el.value : (el.innerText || el.textContent)) === target ||
                norm(el.getAttribute('aria-label')) === target);
      if (!picks.length) return {found: false};
      const shown = (el) => {
        const box = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        return box.width > 0 && box.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
      };
      const el = picks.find(shown) || picks[0];
      const cs = getComputedStyle(el);
      const backgrounds = [];
      let opacity = 1;
      for (let at = el; at && at.nodeType === 1; at = at.parentElement) {
        const own = getComputedStyle(at);
        backgrounds.push(own.backgroundColor);
        opacity *= parseFloat(own.opacity || '1');
      }
      return {found: true, visible: shown(el), tag: el.tagName.toLowerCase(),
              text: (el.innerText || el.value || '').trim().slice(0, 80), disabled: el.disabled === true,
              aria_disabled: el.getAttribute('aria-disabled'), pointer_events: cs.pointerEvents,
              cursor: cs.cursor, opacity, color: cs.color, backgrounds,
              background_image: cs.backgroundImage};
    }, label);
    process.stdout.write(JSON.stringify(found) + '\n');
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  process.stderr.write('design_check: ' + String(error && error.message || error) + '\n');
  process.exit(1);
});
