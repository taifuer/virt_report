// Focused file:// smoke check: no server, network access or runtime database.
const assert = require('node:assert/strict');
const {resolve} = require('node:path');
const {pathToFileURL} = require('node:url');
const {launchBrowser} = require('./browser_runtime.cjs');

(async () => {
  const browser = await launchBrowser({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 720}});
    page.setDefaultTimeout(8000);
    const files = [], errors = [];
    page.on('request', r => files.push(r.url()));
    page.on('pageerror', e => errors.push(e.message));
    await page.route(/^https?:/, route => { errors.push('unexpected network request'); return route.abort(); });
    const url = p => pathToFileURL(resolve(__dirname, '../site', p)).href;
    await page.goto(url('index.html'));
    await page.locator('[data-archive-tab=weekly]').click();
    assert(await page.locator('[data-archive-panel=weekly]').isVisible());
    for (const [slug, id] of [['qemu-virtio-blk', 'block-io-scenarios-data'], ['network-io', 'execution-demo-data']]) {
      files.length = 0;
      await page.goto(url('mechanisms/' + slug + '.html'));
      assert(!files.some(u => u.includes('/lab-' + slug + '-')));
      await page.locator('[data-walkthrough-lab]').first().scrollIntoViewIfNeeded();
      await page.waitForFunction(id => !!document.getElementById(id)?.textContent.length, id);
      await page.waitForFunction(() => !document.querySelector('[data-lab-pending]'));
      assert(await page.locator('#' + id).evaluate(n => typeof JSON.parse(n.textContent) === 'object'));
    }
    files.length = 0;
    await page.goto(url('search.html'));
    assert(!files.some(u => u.includes('editorial-index-')));
    const input = page.locator('[data-search-form] input[name=q]');
    await input.fill('内存');
    await input.press('Enter');
    await page.locator('[data-editorial-kind=forum] .search-result a').first().waitFor();
    assert.equal(files.filter(u => u.includes('editorial-index-')).length, 1);
    assert(await page.locator('[data-editorial-kind=industry] .search-result a').count());
    assert.deepEqual(errors, []);
    console.log('PASS: offline calendar, lazy disk/network demos, forum and industry search');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
