/* Verify the editorial fixture and, when supplied, real offline report exports. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {launchBrowser} = require('./browser_runtime.cjs');
const root = path.resolve(__dirname, '..');
const shots = process.argv[2] || '/tmp/virt-report-editorial';
const releases = new Set(process.argv.slice(3));
for (const file of releases) assert.match(file, /^(daily|weekly|monthly)\/[\dW-]+\.html$/);
const report = execFileSync(path.join(root, '.venv/bin/python'), ['-c', `
from virt_report.config import Config
from virt_report.processing.engineering import POLICY
from virt_report.render.render import render_report_html
cards = [dict(ref="T001", project="kvm", subject="vhost-net: fix TX stall", url="https://example.org/net",
              rank=1, engineering={"tier": 3}),
         dict(ref="T002", project="qemu", subject="block: fix FUA ordering", url="https://example.org/disk",
              rank=2, engineering={"tier": 3}),
         dict(ref="T003", project="libvirt", subject="domain: restore state on migration rollback",
              url="https://example.org/rollback", rank=3, engineering={"tier": 3})]
items = [dict(ref="T001", title="vhost-net 修复发送队列停滞", summary="修正发送请求重试后的队列处理。",
              impact="发送线程可以继续处理后续请求。", status="补丁已提交", url=cards[0]["url"]),
         dict(ref="T002", title="QEMU 修正磁盘写入顺序", summary="跟踪刷盘前尚未完成的写入。",
              status="评审中", url=cards[1]["url"]),
         dict(ref="T003", title="迁移中断后，libvirt 恢复源端虚拟机的运行状态", summary="回滚时检查源端的暂停状态。",
              status="评审中", url=cards[2]["url"])]
print(render_report_html(Config(), dict(editorial_policy=POLICY, period="daily", period_key="2026-12-08",
    headline="预览：虚拟网卡、磁盘与迁移", model="本地示例", lead_refs=["T003","T001","T002"], top_threads=cards,
    overview=[], sections=[dict(key=cards[i]["project"], name=label, items=[items[i]])
        for i, label in [(0, "KVM"), (2, "Libvirt"), (1, "QEMU")]], stats=dict(total_threads=3, total_items=4,
        ml_patches=2, ml_rfc=0, gl_issues_opened=0, gl_mrs_merged=0),
    timezone="Asia/Shanghai", generation_status="ready")))
`], {cwd: root, encoding: 'utf8'});
const destinations = {
  industry: ['industry/overview.html', 'industry/index.html'],
  research: ['kvm-forum.html', 'academic-conferences.html'],
};
async function checkCloudTables(page, mobile) {
  if (mobile) await page.evaluate(() => {
    Element.prototype.requestFullscreen = () => Promise.reject(new Error('Fullscreen disabled'));
  });
  assert.equal(await page.locator('.cloud-expand:visible').count(), 2);
  for (const kind of ['architecture', 'technology']) {
    const panel = page.locator('.cloud-panel:has(.' + kind + ')');
    const button = panel.locator('button');
    await button.evaluate(el => el.scrollIntoView({block: 'center', behavior: 'instant'}));
    const before = await page.evaluate(() => scrollY);
    await button.click();
    await panel.locator('.cloud-scroll[tabindex]').waitFor();
    const scroll = panel.locator('.cloud-scroll');
    await scroll.evaluate(el => el.scrollTo(350, 200));
    assert.ok(await scroll.evaluate(el => {
      const box = el.getBoundingClientRect();
      const header = el.querySelector('thead th').getBoundingClientRect();
      const vendor = el.querySelector('tbody th').getBoundingClientRect();
      return el.scrollTop > 0 && Math.abs(header.top - box.top) < 2 && Math.abs(vendor.left - box.left) < 2;
    }));
    if (mobile) await page.keyboard.press('Escape');
    else await button.click();
    await page.locator('.cloud-panel.is-expanded').waitFor({state: 'detached'});
    assert.ok(await button.evaluate((el, y) => document.activeElement === el && Math.abs(scrollY - y) < 2, before));
  }
}
async function main() {
  fs.mkdirSync(shots, {recursive: true});
  const browser = await launchBrowser();
  try {
    for (const [size, width, height] of [['desktop', 1440, 960], ['mobile', 390, 844]]) {
      const page = await browser.newPage({viewport: {width, height}, reducedMotion: 'reduce'});
      await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        if (url.host !== 'editorial.test') return route.abort();
        const file = url.pathname.slice(1);
        if (file === 'daily/preview.html') return route.fulfill({contentType: 'text/html; charset=utf-8', body: report});
        if (file === 'index.html' || Object.values(destinations).flat().includes(file) || releases.has(file) || /^assets\/[\w.-]+$/.test(file)) {
          const local = path.join(root, 'site', file);
          if (fs.existsSync(local)) return route.fulfill({path: local});
        }
        return route.abort();
      });
      await page.goto('https://editorial.test/daily/preview.html');
      const mobile = size === 'mobile';
      const toggle = page.locator('[data-site-menu-toggle]');
      const toolbar = () => page.locator('.brand-mark,.brand,.brand-sub,.mobile-search-icon,.site-menu-toggle')
        .evaluateAll(nodes => nodes.map(node => {
          const {x, y, width, height} = node.getBoundingClientRect();
          return [x, y, width, height];
        }));
      const closed = mobile && await toolbar();
      if (mobile) {
        await toggle.click();
        assert.deepEqual(await toolbar(), closed, 'opening the menu must not shift the toolbar');
      }
      const industry = page.locator('[data-nav-menu="reports"] + [data-nav-menu="industry"]>summary');
      assert.ok(await industry.isVisible());
      assert.equal(await industry.textContent(), '业界动态');
      if (mobile) {
        await toggle.click();
        assert.deepEqual(await toolbar(), closed, 'closing the menu must not shift the toolbar');
      }
      const highlights = page.getByRole('region', {name: '重点', exact: true});
      assert.deepEqual(await highlights.locator('.highlight-project').allTextContents(), ['Libvirt', 'KVM', 'QEMU']);
      assert.deepEqual(await page.locator('[data-report-toc] a').evaluateAll(nodes => nodes.map(n => n.hash)),
        ['#highlights', '#qemu', '#kvm', '#libvirt', '#stats']);
      assert.deepEqual(await page.locator('.project-section').evaluateAll(nodes => nodes.map(n => n.id)),
        ['qemu', 'kvm', 'libvirt']);
      const lead = highlights.getByRole('link').first();
      assert.ok(await lead.evaluate(el => getComputedStyle(el).display === 'grid' && el.offsetHeight >= 44));
      const anchor = await lead.getAttribute('href');
      assert.ok(anchor.startsWith('#') && await page.locator(anchor).count() === 1);
      assert.ok(await page.locator('#highlights').evaluate(el =>
        Boolean(el.compareDocumentPosition(document.querySelector('#stats')) & Node.DOCUMENT_POSITION_FOLLOWING)));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      await page.screenshot({path: path.join(shots, size + '-report.png'), fullPage: true});
      await highlights.screenshot({path: path.join(shots, size + '-highlights.png')});
      await lead.click();
      assert.equal(new URL(page.url()).hash, anchor);
      const nav = page.getByRole('navigation', {name: '主导航'});
      for (const [key, paths] of Object.entries(destinations)) {
        const menu = nav.locator(`[data-nav-menu="${key}"]`);
        for (const href of paths) {
          await page.goto('https://editorial.test/index.html');
          if (mobile) await toggle.click();
          await menu.locator('summary').click();
          assert.deepEqual(await menu.locator('a:visible').evaluateAll(links =>
            links.map(a => a.getAttribute('href'))), paths);
          await menu.locator(`a[href="${href}"]`).click();
          await page.waitForURL('https://editorial.test/' + href);
          if (mobile) await toggle.click();
          assert.equal(await menu.locator('summary.on').count(), 1);
          assert.equal(await menu.locator('a[aria-current="page"]').getAttribute('href').then(path =>
            new URL(path, page.url()).pathname), '/' + href);
          if (mobile) assert(await menu.locator('a.on').isVisible());
          assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
          if (href === 'industry/overview.html') {
            if (mobile) await toggle.click();
            await checkCloudTables(page, mobile);
          }
        }
      }
      await page.goto('https://editorial.test/index.html');
      if (mobile) await page.locator('[data-home-report-tab="monthly"]').click();
      assert.equal(await page.locator('main .about-actions').count(), 0);
      const lastMonth = page.locator('#monthly .report-card').last();
      assert.ok(await lastMonth.isVisible());
      await lastMonth.scrollIntoViewIfNeeded();
      await page.screenshot({path: path.join(shots, size + '-home.png')});
      for (const file of releases) {
        assert.equal((await page.goto('https://editorial.test/' + file)).status(), 200);
        await page.evaluate(() => document.fonts.ready);
        const items = page.locator('.project-section .dyn');
        const count = await items.count();
        const period = file.split('/')[0];
        assert.ok(count > 0 && count <= {daily: 12, weekly: 16, monthly: 18}[period]);
        assert.equal(await page.locator('.report-title-row .count').textContent(), count + ' 条精选');
        const adjacent = await page.locator('.report-title-row, .sec-title:has(.count)').evaluateAll(rows =>
          rows.every(row => {
            const title = row.firstElementChild.getBoundingClientRect();
            const count = row.querySelector('.count').getBoundingClientRect();
            const gap = count.left - title.right;
            return gap >= 0 && gap <= 16 && count.top < title.bottom && count.bottom > title.top;
          }));
        assert.ok(adjacent, 'count separated from its heading: ' + file + ' at ' + width);
        if (period === 'daily') {
          assert.equal(await page.locator('#highlights-heading').textContent(), '重点');
          assert.ok(await page.locator('#highlights .highlight-link').count() > 0);
          assert.equal(await page.locator('section#overview,section#watchlist,.toc a[href="#overview"],.toc a[href="#watchlist"]').count(), 0);
        } else {
          assert.equal(await page.locator('#highlights,.toc a[href="#highlights"]').count(), 0);
          assert.ok(await page.locator('#overview,#period-analysis').count());
        }
        assert.ok(await page.evaluate(() => {
          const ids = Array.from(document.querySelectorAll('[id]'), n => n.id);
          return new Set(ids).size === ids.length && document.documentElement.scrollWidth <= innerWidth &&
            Array.from(document.querySelectorAll('a[href^="#"]')).every(n => document.getElementById(n.hash.slice(1)));
        }), 'broken anchor, duplicate ID or overflow: ' + file);
        assert.equal(await items.locator('.d-title a[href^="http"]').count(), count);
        await page.screenshot({path: path.join(shots, size + '-' + period + '.png')});
        if (count > 3) {
          for (const category of ['bug', 'feature', 'other']) {
            await page.locator('[data-item-filter="' + category + '"]').click();
            const expected = await items.locator('xpath=self::*[@data-category="' + category + '"]').count();
            assert.equal(await page.locator('.dyn:visible').count(), expected);
            assert.equal(await page.locator('[data-report-filter-status]').textContent(), `显示 ${expected} / ${count} 条精选`);
            await page.waitForFunction(() => [...document.querySelectorAll('[data-project]')].every(section => {
              const link = document.querySelector('.toc a[href="#' + section.id + '"]');
              const visible = section.querySelectorAll('.dyn:not([hidden])').length;
              return link.hidden === !visible && (section.hidden || (
                link.querySelector('.count').textContent === String(visible) &&
                section.querySelector('.sec-title .count').textContent === visible + ' 条精选'));
            }));
          }
          await page.locator('[data-report-filter-reset]').click();
          assert.equal(await page.locator('.dyn:visible').count(), count);
        }
        await page.locator('.toc a[href="#stats"]').click();
        await page.locator('.toc a[href="#stats"][aria-current="location"]').waitFor();
        if (mobile) {
          const jump = page.locator('.mobile-head-tools [data-back-to-top]');
          await jump.click();
          await page.waitForFunction(() => scrollY === 0);
        }
      }
      await page.close();
    }
  } finally { await browser.close(); }
  console.log('Desktop/mobile layout and anchors verified:', shots);
}
main().catch(err => { console.error(err); process.exitCode = 1; });
