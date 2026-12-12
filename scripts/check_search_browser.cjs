'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {launchBrowser} = require('./browser_runtime.cjs');
const base = (process.argv[2] || 'http://127.0.0.1:8091').replace(/\/$/, '');
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname));
const shots = process.env.SEARCH_SCREENSHOT_DIR || '/tmp/virt-report-search';
fs.mkdirSync(shots, {recursive: true});
(async () => {
  const browser = await launchBrowser({args: ['--no-sandbox']});
  const context = await browser.newContext();
  await context.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  await context.tracing.start({screenshots: true, snapshots: true});
  const page = await context.newPage(), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  try {
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({width, height: 900});
      await page.goto(`${base}/search.html?q=irqfd`);
      const articles = page.locator('[data-editorial-kind="articles"]');
      await articles.locator('a[href="mechanisms/kvm-vcpu-run.html"]').waitFor();
      assert(await articles.locator('a[href="mechanisms/interrupt-virtualization.html"]').isVisible());
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: path.join(shots, `irqfd-${width}.png`), fullPage: true});
      await page.locator('#search-query').fill('设备与 I/O 虚拟化原理');
      await page.locator('#search-query').press('Enter');
      await articles.locator('a[href="mechanisms/device-virtualization.html"]').waitFor();
      assert.equal(await page.locator('[data-editorial-kind="demos"]').count(), 0);
      await page.goBack();
      await articles.locator('a[href="mechanisms/kvm-vcpu-run.html"]').waitFor();
      assert.equal(await page.locator('#search-query').inputValue(), 'irqfd');
      await page.locator('[data-search-clear]').click();
      await page.waitForFunction(() => document.querySelector('[data-editorial-results]').hidden);
      await page.locator('#search-query').fill('K');
      await page.locator('#search-query').press('Enter');
      await page.locator('[data-editorial-error]:visible').waitFor();
      const attack = '</script><img src=x onerror=alert(1)>';
      await page.goto(`${base}/search.html?q=${encodeURIComponent(attack)}`);
      assert.equal(await page.locator('img[src="x"]').count(), 0);
      assert.equal(await articles.locator('.search-result').count(), 0);
      await page.goto(`${base}/search.html?q=${'x'.repeat(101)}`);
      await page.locator('[data-editorial-error]:visible').waitFor();
      await page.goto(`${base}/search.html?q=Dune`);
      await page.screenshot({path: path.join(shots, `paper-search-${width}.png`), fullPage: true});
      await page.locator('[data-editorial-kind="papers"] a[href="conference-papers.html#paper-osdi12-dune"]').click();
      await page.locator('#paper-osdi12-dune:visible').waitFor();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.goto(`${base}/search.html?q=no-such-query-abc123`);
      await page.locator('.search-empty:visible').waitFor();
      assert.equal(await page.locator('[data-editorial-kind]:visible').count(), 0);
      await page.goto(`${base}/search.html?q=QEMU`);
      const groups = page.locator('[data-editorial-kind]:visible');
      await groups.first().waitFor();
      assert.equal(await page.locator('[data-editorial-kind="versions"]').count(), 0);
      assert(await groups.evaluateAll(nodes => nodes.length > 1 && nodes.every((node, i) =>
        !i || node.getBoundingClientRect().top >= nodes[i - 1].getBoundingClientRect().bottom)));
      const forum = page.locator('[data-editorial-kind="forum"]');
      assert.equal(await forum.locator('.search-result:visible').count(), 3);
      const more = forum.locator('details.editorial-more');
      assert(await more.isVisible());
      assert.equal(await more.getAttribute('open'), null);
      await more.locator('summary').focus();
      await page.keyboard.press('Enter');
      assert(await more.locator('.search-result').first().isVisible());
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await more.locator('summary').click();
      assert.equal(await forum.locator('.search-result:visible').count(), 3);
      await page.evaluate(() => scrollTo({top: 0, behavior: 'instant'}));
      await page.screenshot({path: path.join(shots, `all-content-${width}.png`)});
    }
    for (const [query, id] of [
      ['RISTRETTO', 'fast26-cloud-local-storage'], ['Coach', 'asplos25-coach'],
      ['BurstCBS', 'osdi24-burstcbs'],
    ]) {
      await page.goto(`${base}/search.html?q=${query}`);
      await page.locator(`[data-editorial-kind="papers"] a[href="conference-papers.html#paper-${id}"]`).click();
      const paper = page.locator(`#paper-${id}:visible`);
      await paper.waitFor();
      assert(await paper.getByRole('link', {name: /^PDF：/}).isVisible());
    }
    const reader = await browser.newContext({javaScriptEnabled: false});
    const plain = await reader.newPage();
    await plain.goto(`${base}/search.html?q=irqfd`);
    const isStatic = await plain.locator('[data-editorial-results]').getAttribute('data-static') === 'true';
    if (isStatic) assert(await plain.locator('noscript a[href="mechanisms.html"]').isVisible());
    else assert(await plain.locator('a[href="mechanisms/kvm-vcpu-run.html"]').isVisible());
    await reader.close();
    assert.deepEqual(errors, []);
    console.log('PASS single-column grouped search, empty state, paper deep links, collapsed results, URL/back/clear, validation, escaping, no-JS and four viewport widths');
  } catch (error) {
    await page.screenshot({path: path.join(shots, 'failure.png'), fullPage: true}).catch(() => {});
    await context.tracing.stop({path: path.join(shots, 'failure-trace.zip')});
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
