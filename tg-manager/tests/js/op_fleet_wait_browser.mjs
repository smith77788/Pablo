import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';

const {chromium} = await import(pathToFileURL(process.env.PLAYWRIGHT_JS).href);
const html = readFileSync(new URL('../../mini_app/index.html', import.meta.url), 'utf8');
const render = html.slice(html.indexOf('function renderOps()'), html.indexOf('function opSummaryHtml('));
const browser = await chromium.launch({
  headless: true, executablePath: process.env.CHROME_BIN, args: ['--no-sandbox'],
});
try {
  const page = await browser.newPage();
  await page.setContent('<style>:root{--red:#f03;--hint:#789;--orange:#d80}</style><div id="opsList"></div>');
  await page.addScriptTag({content: `
    let OPS_SEL = new Set();
    let OPS_SEL_MODE = false;
    let OPS_ROWS = [];
    let OPS_SEARCH_UNVERIFIED = false;
    function txt(id, html) { document.getElementById(id).innerHTML = html; }
    function esc(s) { let n = document.createElement('div'); n.textContent = s; return n.innerHTML; }
    const num = String, opRu = s => s;
    const _opLifeBadge = o => ['fixture', o.lifecycle];
    // Значок постоянной операции фермы объявлен в странице ПОСЛЕ среза,
    // который читает этот обход, поэтому в браузере его не было вовсе и
    // renderRow падал на неизвестном имени. Подставляем честную заглушку:
    // здесь строки не фермы, и значок для них пустой.
    const _opFarmBadge = () => null;
    const _opFarmLine = () => '';
    const _opDetTime = s => s;
    const _opSnapshotTiming = () => ({wall:null,stopping:false});
    const opCanRetry = () => false, opCanRetryTargets = () => false;
    function renderOpsLoadMore() {}
    function _renderOpsSelBar() {}
  ` + render});
  await page.evaluate(() => {
    OPS_ROWS = [
      {id:1,op_type:'private',status:'pending',lifecycle:'waiting',scheduled_for:'12:30',
        error_msg:'Не удалось подтвердить готовность <подключения>',done_items:2,total_items:5},
      {id:2,op_type:'private',status:'failed',lifecycle:'failed',
        error_msg:'Подтверждённая ошибка',done_items:0,total_items:5},
      {id:3,op_type:'private',status:'partial',lifecycle:'partial',
        error_msg:'Часть задач не выполнена',done_items:2,total_items:5},
    ];
    renderOps();
  });
  const waited = page.locator('#op-row-1').getByText('Ожидание: Не удалось подтвердить готовность <подключения>');
  assert.equal(await waited.evaluate(e => getComputedStyle(e).color), 'rgb(119, 136, 153)');
  assert.match(await page.locator('#op-row-1').innerText(), /2\/5.*не раньше 12:30/);
  const failed = page.locator('#op-row-2').getByText('Подтверждённая ошибка');
  assert.equal(await failed.evaluate(e => getComputedStyle(e).color), 'rgb(255, 0, 51)');
  const partial = page.locator('#op-row-3').getByText('Часть задач не выполнена');
  assert.equal(await partial.evaluate(e => getComputedStyle(e).color), 'rgb(221, 136, 0)');
  console.log('Verified waiting, failed and partial remain distinct in the real Operations list.');
} finally {
  await browser.close();
}
