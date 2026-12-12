/* Local-only source-list and historical-report presentation regression. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {launchBrowser} = require('./browser_runtime.cjs');
const root = path.resolve(__dirname, '..');
const base = (process.argv[2] || 'http://127.0.0.1:8091').replace(/\/$/, '');
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname));
const shots = process.env.REPORT_SOURCES_SCREENSHOT_DIR || '/tmp/virt-report-report-sources';
fs.mkdirSync(shots, {recursive: true});

// Render isolated fixtures in memory: no runtime database or AI invocation.
const fixtures = JSON.parse(execFileSync(process.env.VIRT_REPORT_PYTHON || path.join(root, '.venv/bin/python'),
  ['-c', `
import json
from virt_report.config import Config
from virt_report.render.render import render_report_html
pages = {}
for period, key in (("daily", "2026-11-05"), ("weekly", "2026-W45"), ("monthly", "2026-11")):
    for only_protocol in (False, True):
        groups = [("virtio", "Virtio")] if only_protocol else [("qemu", "QEMU"), ("virtio", "Virtio")]
        content = {"period": period, "period_key": key, "label": "测试报告",
            "headline": "测试：队列提案评审", "model": "fixture-model", "fallback": False,
            "overview": [{"project": name, "summary": "本期未观察到显著动态。"}
                         for _, name in groups],
            "sections": [{"key": group, "name": name, "items": [{
                "title": name + " 队列提案", "summary": "保持历史正文与来源。",
                "original_title": "[PATCH v2 01/33] " + group + ": " + "virtqueue_" * 20,
                "url": "https://example.test/" + group, "source": "邮件列表",
                "time": "2026-11-05", "status": "评审中", "tag": "virtqueue"}]}
                         for group, name in groups],
            "stats": {"total_threads": len(groups), "total_items": len(groups),
                      "ml_patches": 0, "ml_rfc": 0, "gl_issues_opened": 0, "gl_mrs_merged": 0},
            "top_threads": [], "watchlist": []}
        pages[period + ("-protocol" if only_protocol else "-mixed")] = render_report_html(Config(), content)
print(json.dumps(pages))
`], {cwd: root, encoding: 'utf8', maxBuffer: 2 * 1024 * 1024}));

(async () => {
  const browser = await launchBrowser({args: ['--no-sandbox']});
  const context = await browser.newContext({reducedMotion: 'reduce'});
  context.setDefaultTimeout(8000);
  context.setDefaultNavigationTimeout(15000);
  const localRoute = route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    const fixture = url.pathname.match(/^\/__report-policy__\/([^/]+)\.html$/)?.[1];
    if (fixture && fixtures[fixture]) return route.fulfill({contentType: 'text/html', body: fixtures[fixture]});
    return route.continue();
  };
  await context.route('**/*', localRoute);
  const page = await context.newPage(), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  try {
    for (const width of [1280, 390]) {
      await page.setViewportSize({width,height:900});
      for (const day of ['2026-12-09','2026-12-10']) {
        await page.goto(base+'/daily/'+day+'.html');
        const cards = page.locator('article.dyn'), other = page.locator('[data-item-filter="other"]');
        const group = cards.locator('xpath=self::*[@data-category="other"]');
        const expected = await group.count();
        assert.equal((await other.innerText()).trim(),'其他 · '+expected);
        await other.click();
        assert.equal(await page.locator('article.dyn:visible').count(),expected);
        assert.equal(await page.locator('article.dyn[data-category="other"]:visible').count(),expected);
        if (day.endsWith('09')) {
          await page.locator('[data-item-filter="feature"]').click();
          for (const text of ['命名 CPU 模型','并行状态切换'])
            assert(await cards.filter({hasText:text}).first().isVisible());
          await page.locator('[data-item-filter="bug"]').click();
          assert(await cards.filter({hasText:'DMA 访问 ECAM'}).first().isVisible());
        } else assert(expected > 0);
      }
    }
    await page.goto(base+'/weekly/2026-W48.html');
    const protocol = await page.locator('[data-project="virtio"] article.dyn').evaluateAll(nodes =>
      nodes.map(n=>({id:n.id,source:n.querySelector('.d-title a').href})));
    assert(protocol.length > 0);
    for(const item of protocol) {
      assert(/^item-[a-f0-9]+$/.test(item.id));
      await page.goto(base+'/weekly/2026-W48.html#'+item.id);
      assert.equal(await page.locator('article.dyn:target .d-title a').getAttribute('href'),item.source);
    }
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({width, height: 900});
      await page.goto(`${base}/about.html#data-sources`);
      const sources = page.locator('#data-sources');
      assert(await sources.isVisible());
      assert(await sources.locator('h2').evaluate(node =>
        node.getBoundingClientRect().top > document.querySelector('.site-head').getBoundingClientRect().bottom));
      assert.equal(await page.getByRole('heading', {name: '协议与后端补充来源'}).count(), 0);
      for (const name of ['virtio-dev', 'virtio-comment', 'vhost-user']) {
        const selector = `a[href="https://lore.kernel.org/${name}/"]`;
        assert.equal(await page.locator(selector).count(), 1);
        assert(await sources.locator(selector).isVisible());
      }
      assert.equal(await sources.getByText(/周报 \/ 月报/).count(), 2);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await page.screenshot({path: path.join(shots, `sources-${width}.png`)});
      for (const name of Object.keys(fixtures)) {
        await page.goto(`${base}/__report-policy__/${name}.html`);
        assert(await page.locator('#virtio').isVisible(), `${name}: historical body`);
        assert(await page.locator('#virtio a[href="https://example.test/virtio"]').isVisible());
        const mixed = name.endsWith('-mixed') && !name.startsWith('daily-');
        assert.deepEqual(await page.locator('#overview h3').allTextContents(), mixed ? ['QEMU'] : []);
        assert.equal(await page.locator('a[href="#overview"]').count(), mixed ? 1 : 0);
        assert.equal(await page.locator('.toc a[href="#virtio"]').count(), 1);
        assert(!await page.getByText('本期未观察到显著动态。', {exact: true}).count());
        assert.equal(await page.locator('[data-copy-report-link],.item-permalink-row').count(), 0);
        const cards = await page.locator('.dyn').evaluateAll(nodes => nodes.map(node => {
          const original = node.querySelector('.d-original-title');
          return {
            text: original?.textContent,
            previous: original?.previousElementSibling?.className,
            next: original?.nextElementSibling?.className,
            collapsed: Boolean(original?.closest('details')),
            titleSize: parseFloat(getComputedStyle(node.querySelector('.d-title')).fontSize),
            originalSize: original && parseFloat(getComputedStyle(original).fontSize),
            overflow: original && original.scrollWidth > original.clientWidth + 1,
          };
        }));
        assert(cards.length > 0);
        for (const card of cards) {
          assert(card.text.startsWith('[PATCH v2 01/33]'));
          assert.equal(card.previous, 'd-heading');
          assert.equal(card.next, 'd-meta');
          assert(!card.collapsed && !card.overflow);
          assert(card.originalSize < card.titleSize);
        }
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `${name}/${width}: overflow`);
        if (name === 'weekly-mixed') {
          assert.match(await page.locator('#virtio article.dyn').getAttribute('id'),/^item-[0-9a-f]+$/);
          const first = page.locator('.dyn').first(), anchor = await first.getAttribute('id');
          await page.locator('[data-project-filter="virtio"]').click();
          assert(await first.isHidden());
          await page.evaluate(id => { location.hash = id; }, anchor);
          await first.waitFor({state: 'visible'});
          assert.equal(new URL(page.url()).hash, `#${anchor}`);
          await page.locator('.dynamics').first().screenshot({path: path.join(shots, `cards-${width}.png`)});
        }
      }
    }
    const plain = await browser.newContext({javaScriptEnabled: false, viewport: {width: 320, height: 900}});
    await plain.route('**/*', r=>r.request().resourceType()==='script' ? r.abort() : localRoute(r));
    const reader = await plain.newPage();
    await reader.goto(base+'/weekly/2026-W49.html');
    const legacy = reader.locator('a.report-history-link[id^="revision-"]');
    const bookmarks = await legacy.evaluateAll(links => links.map(a => a.id));
    assert.equal(await reader.locator('a.report-history-link:visible').count(), 0);
    // Reissues prepend a new record. The original text belongs to this digest,
    // regardless of its position among archived editions.
    const original = 'revision-24b6c4ffa79b106320c9a178786d108b3654895630c49014622699d1e63067c7';
    assert(bookmarks.includes(original));
    for (const bookmark of bookmarks) {
      await reader.goto(base+'/weekly/2026-W49.html#'+bookmark);
      const historyLink = reader.locator('a.report-history-link:target');
      assert(await historyLink.isVisible());
      await historyLink.press('Enter');
      await reader.waitForURL(url=>url.pathname==='/weekly/history/2026-W49.html' && url.hash==='#'+bookmark);
      const record = reader.locator('.archived-record:target');
      assert.equal(await record.getAttribute('id'), bookmark);
      if (bookmark === original) assert.match(await record.innerText(), /主机崩溃/);
      assert(await reader.getByRole('navigation',{name:'历史稿目录'}).isVisible());
    }
    await reader.goto(`${base}/__report-policy__/daily-mixed.html`);
    assert(await reader.locator('.d-original-title').first().isVisible());
    assert.equal(await reader.locator('.dyn details,[data-copy-report-link]').count(), 0);
    assert(await reader.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await plain.close();
    assert.deepEqual(errors, []);
    console.log('PASS unified sources, daily/weekly/monthly cards, visible original titles, stable anchors, four widths and no-JS');
  } catch (error) {
    await page.screenshot({path: path.join(shots, 'failure.png'), fullPage: true}).catch(() => {});
    throw error;
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
