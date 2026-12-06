import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromiumOf, LAUNCH } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const bundle = execFileSync(process.env.PYTHON || 'python3', ['-c', [
  'from tests.miniapp_source import js_function',
  'print("\\n".join(map(js_function, ("queueOpComplete", "showOpComplete", "showOpCompleteBatch",',
  '  "liveOpFinished", "_opProgressMarkCancelled", "opCanRetry"))))',
].join('\n')], {cwd: root, encoding:'utf8'});
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  const page = await browser.newPage();
  await page.setContent('<div id="opDone"></div><div id="op-prog-7"><span class="op-progress-stop" onclick="noop()">Отмена</span></div><div data-op-badge="7"></div>');
  const result = await page.evaluate(src => {
    let _opDoneTimer, _opDoneBatchT, gpRefresh, detail;
    const _opDoneBatch = [], STACK = [], haptics = [];
    const hideOpDone = () => {};
    const openOpDetail = id => { detail=id; };
    const _flushOpComplete = openOpDetail;
    const tg = {HapticFeedback:{notificationOccurred:x=>haptics.push(x)}};
    const _opLifeBadge = x => [x.lifecycle==='stopped'?'stopped':'pending', 'Остановлена'];
    const stb = () => ['unknown','??'];
    const _qaButtons = () => '<button>Не показывать</button>';
    const esc = x => String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
    const opRu = () => 'Операция';
    const num = String;
    return eval(src + `
      const pending = {id:7,status:'cancelled',lifecycle:'stopping'};
      const saved = {...pending,lifecycle:'stopped',label:'Проверка <7>',summary:'Уже обработано: 2'};
      _opProgressMarkCancelled(7);
      const marker=document.querySelector('.op-progress-stop');
      const interim=[marker.textContent,marker.getAttribute('onclick'),opCanRetry(pending),opCanRetry({...pending,lifecycle:undefined})];
      queueOpComplete(pending);
      const queuedBefore=_opDoneBatch.length;
      showOpComplete(pending);
      const banner=document.getElementById('opDone'), before=banner.textContent;
      queueOpComplete(saved);
      clearTimeout(_opDoneBatchT);
      showOpComplete(saved);
      banner.click();
      liveOpFinished([saved]);
      const single=[banner.textContent,banner.querySelectorAll('.od-actions button').length,
                    haptics.slice(),detail,document.querySelector('[data-op-badge]').textContent];
      showOpCompleteBatch([saved,{...saved,id:8}]);
      const onlyStopped=[banner.textContent,haptics.slice()];
      showOpCompleteBatch([saved,{id:8,status:'done'},{id:9,status:'failed'}]);
      clearTimeout(_opDoneTimer);
      ({interim, queuedBefore, before, single, onlyStopped, mixed:banner.textContent,
        haptics, queuedAfter:_opDoneBatch.length, stoppedCanRetry:opCanRetry(saved)});
    `);
  }, bundle);
  assert.deepEqual(result.interim,['Остановка запрошена',null,false,false]);
  assert.equal(result.queuedBefore,0);
  assert.equal(result.before,'');
  assert.equal(result.queuedAfter,1);
  assert.match(result.single[0],/Проверка <7>: остановлена/);
  assert.match(result.single[0],/Уже обработано: 2/);
  assert.equal(result.single[1],0);
  assert.deepEqual(result.single[2],[]);
  assert.deepEqual(result.single.slice(3),[7,'Остановлена']);
  assert.match(result.onlyStopped[0],/2 остановлено/);
  assert.doesNotMatch(result.onlyStopped[0],/успешно|с ошибкой/);
  assert.deepEqual(result.onlyStopped[1],[]);
  assert.match(result.mixed,/1 успешно · 1 с ошибкой · 1 остановлено/);
  assert.deepEqual(result.haptics,['error']);
  assert.equal(result.stoppedCanRetry,true);
  console.log('confirmed stop DOM: request, saved notice, mixed outcome count, link, retries');
} finally { await browser.close(); }
