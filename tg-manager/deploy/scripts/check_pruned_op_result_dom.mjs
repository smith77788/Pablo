import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const bundle = execFileSync(process.env.PYTHON || 'python3', ['-c',
  'from tests.miniapp_source import js_function as f; print("\\n".join(map(f, ("_opDetProgressStates", "_opDetLiveHtml", "opCanRetry"))))',
], {cwd:root,encoding:'utf8'});
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320, 390]) {
    const page = await browser.newPage({viewport:{width,height:780},isMobile:true});
    await page.route('**/*', route => { throw new Error('Unexpected request ' + route.request().url()); });
    await page.setContent('<meta name="viewport" content="width=device-width, initial-scale=1"><main></main>');
    const result = await page.evaluate(src => {
      const _opNowLine=()=>'', _opSnapshotTiming=()=>({cancellation:null,wall:null,settledAttempt:null});
      const _opLastEventHtml=()=>'', _opClock=_=>'00:00', num=String, esc=String, escJs=String, _opLogNum=String;
      return eval(src + `
      const row={id:1,status:'failed',lifecycle:'failed',done_items:4,total_items:4,
        targets:{total:4,states:[{key:'done',label:'Выполнены',n:1,filter:'ok'}]}};
      const m=document.querySelector('main');
      m.innerHTML=_opDetLiveHtml({...row,journal_pruned:true});
      const pruned=[m.textContent,m.querySelector('[data-op-read-count]').textContent,!!m.querySelector('.lf-chip')];
      m.innerHTML=_opDetLiveHtml({...row,journal_unavailable:true});
      const outage=m.textContent;
      m.innerHTML=_opDetLiveHtml(row);
      const normal=m.querySelector('[data-op-read-count]').textContent;
      ({pruned,outage,normal,retry:[opCanRetry({...row,journal_pruned:true}),opCanRetry(row)],
        fits:document.documentElement.scrollWidth<=innerWidth});
      `);
    },bundle);
    assert.match(result.pruned[0],/Срок хранения журнала истёк/);
    assert.doesNotMatch(result.pruned[0],/Выполнено|временно недоступен/);
    assert.deepEqual(result.pruned.slice(1),['4',false]);
    assert.match(result.outage,/временно недоступен/);
    assert.equal(result.normal,'1');
    assert.deepEqual(result.retry,[false,true]);
    assert.equal(result.fits,true);
    await page.close();
  }
  console.log('320/390: pruned history, genuine outage, normal target count, retry guard');
} finally { await browser.close(); }
