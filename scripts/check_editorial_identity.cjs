/* Read the actual public DOM and exercise the filters; never follow external sources. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {launchBrowser} = require('./browser_runtime.cjs');
const base = new URL(process.argv[2] || 'http://127.0.0.1:8090');
if (!['127.0.0.1','localhost','virt.taifua.com'].includes(base.hostname)) throw Error('Unexpected host');
const baseline = process.argv.includes('--baseline');
function arg(name) {
  const i=process.argv.indexOf(name);
  return i < 0 ? null : process.argv[i+1];
}
(async () => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage();
    await page.route('**/*', r => new URL(r.request().url()).origin === base.origin ? r.continue() : r.abort());
    await page.goto(new URL('/daily/2026-12-09.html',base).href);
    const cards = page.locator('article.dyn');
    await page.locator('[data-item-filter="bug"]').click();
    const read = nodes => nodes.map(n=>({project:n.closest('[data-project]').dataset.project,
      title:n.querySelector('.d-title').textContent, source:n.querySelector('.d-title a').href,
      subject:n.querySelector('.d-original-title')?.textContent,category:n.dataset.category,
      visible:!!n.getClientRects().length}));
    const all = await cards.evaluateAll(read);
    if (baseline) console.log(JSON.stringify(all));
    if (!baseline) {
      const proof={observedAt:new Date().toISOString(),origin:base.origin,deployedCommit:arg('--deployed-sha'),
        daily:{all,bugs:all.filter(c=>c.visible).map(c=>c.source)}};
      const before=arg('--baseline-receipt');
      if(before) {
        const original=JSON.parse(fs.readFileSync(before,'utf8'));
        proof.baselineDaily={commit:'25296a69e15b1bd783818b49e371fc6065d0d555',
          observedAt:fs.statSync(before).mtime.toISOString(),all:original,
          bugs:original.filter(c=>c.visible).map(c=>c.source)};
      }
      for (const pattern of [/vring|virtio.*(?:迁移|migration)/i,/vhost_task_stop/i,/\bPML\b/i,/NBD.*(?:取消|cancel)/i]) {
        const item=all.find(c=>pattern.test(c.title+' '+c.subject));assert.ok(item?.visible, String(pattern));
      }
      for (const pattern of [/named CPU model|命名 CPU 模型/i,/i386\/sev/i,/ECAM/i]) {
        const item=all.find(c=>pattern.test(c.title+' '+c.subject));assert.equal(item?.project,'qemu',String(pattern));
      }
      await page.locator('[data-item-filter="all"]').click();
      await page.locator('[data-project-filter="qemu"]').click();
      const shown=(await cards.evaluateAll(read)).filter(c=>c.visible);
      assert.ok(shown.length && shown.every(c=>c.project==='qemu'));
      proof.daily.qemu=shown.map(c=>c.source);
      const visit=async path=>{
        const result=await page.goto(new URL(path,base).href);
        assert.equal(result.status(),200,path);
      };
      await visit('/weekly/2026-W49.html');
      const atapi=page.locator('article.dyn').filter({has:page.locator('.d-title',{hasText:'ATAPI PIO'})});
      const current=await atapi.innerText();
      assert.match(current,/SIGFPE/); assert.match(current,/进程退出|进程异常退出/);
      assert.ok(!current.includes('主机崩溃'));
      const bookmark=page.locator('a.report-history-link[id^="revision-"]').first();
      assert.ok(!(await bookmark.isVisible()));
      assert.ok(!(await page.locator('main').innerText()).includes('主机崩溃'));
      const previousId=await bookmark.getAttribute('id');
      const inline=page.locator('#period-analysis a').filter({hasText:/^〔\d+〕$/});
      assert.ok(await inline.count());
      proof.weekly={count:await cards.count(),source:await atapi.locator('.d-title a').getAttribute('href'),
        current:await atapi.locator('p.d-sum').allTextContents(),previous:previousId,shortRefs:await inline.count()};
      await page.goto(new URL('/weekly/2026-W49.html#'+previousId,base).href);
      await page.waitForURL(url=>url.pathname==='/weekly/history/2026-W49.html' && url.hash==='#'+previousId);
      assert.match(await page.locator('.archived-record:target').innerText(),/主机崩溃/);
      await visit('/daily/2026-07-15.html');
      const notes=page.locator('details#original-notes');
      await notes.locator(':scope > summary').click();
      const historic=await notes.innerText();
      assert.match(historic,/virtio-net live TAP migration v18/i);
      assert.match(historic,/x-local-migration-supported/);
      proof.history={path:page.url(),exactObservation:'virtio-net live TAP migration v18',api:'x-local-migration-supported'};
      await visit('/monthly/2026-11.html');
      assert.equal(await cards.count(),18);
      proof.monthly={count:await cards.count(),shortRefs:await inline.count()};
      await visit('/topics/hotplug/');
      const topic=page.locator('.topic-item').filter({has:page.locator('.topic-item-meta-secondary a[href*="#item-"]')}).first();
      const heading=topic.locator('.topic-item-head a');
      const source=await heading.getAttribute('href');
      const topicTitle=await heading.innerText();
      const link=topic.locator('.topic-item-meta-secondary a[href*="#item-"]').first();
      const onTopic=await topic.locator(':scope > p').allTextContents();
      await link.click();
      const target=page.locator('article.dyn:target');
      assert.equal(await target.locator('.d-title a').getAttribute('href'),source);
      assert.ok(onTopic.length, 'expected a published summary on the curated topic');
      const reportSummary=await target.locator('p.d-sum').first().innerText();
      const normalize=s=>s.replace(/\s+/g,'').trim();
      assert.equal(normalize(onTopic[0]),normalize(reportSummary),'topic abstract and cited edition differ');
      proof.topic={topicTitle,source,report:page.url(),onTopic,reportSummary,reportTitle:await target.locator('.d-title').innerText()};
      await visit('/search.html?q=PML&category=bug');
      const originals=page.locator('.search-result-title a');
      const searchLinks=await originals.evaluateAll(nodes=>nodes.map(n=>n.href));
      assert.ok(searchLinks.includes(all.find(c=>/\bPML\b/i.test(c.title+' '+c.subject)).source));
      proof.search={query:'PML',category:'bug',source:all.find(c=>/\bPML\b/i.test(c.title+' '+c.subject)).source};
      await visit('/industry/2026-W49.html');
      const refs=await page.locator('.industry-ref').evaluateAll(nodes=>nodes.map(n=>[n.textContent.trim(),n.href,n.target]));
      const sources=await page.locator('.industry-sources li a').evaluateAll(nodes=>nodes.map(n=>n.href));
      assert.ok(refs.length);for(const [number,url,tab] of refs){
        assert.equal(url,sources[Number(number.slice(1,-1))-1]);assert.equal(tab,'_blank');
      }
      proof.industry={count:await page.locator('.industry-points > li').count(),sources,refs:refs.length};
      console.log(JSON.stringify(proof,null,2));
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
