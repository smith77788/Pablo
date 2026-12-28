// Chromium tests against production screen scripts. No external requests.
import assert from 'node:assert/strict';
import { test, before, after } from 'node:test';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

let browser;
before(async () => { browser = await (await chromiumOf()).launch(LAUNCH); });
after(async () => { await browser?.close(); });
const source = fileURLToPath(new URL('../../mini_app/screens/bot_detail.js', import.meta.url));

async function fixture(t) {
  const p = await browser.newPage({viewport:{width:390,height:844},hasTouch:true,isMobile:true,serviceWorkers:'block'});
  t.after(() => p.close());
  await p.route('**/*', r => r.abort());
  await p.setContent(`<style>.screen:not(.show),.mbg:not(.show),.field-err{display:none}</style>
    <section class="screen" id="s-botsubs"><h2 id="bs-name"></h2><p id="bs-cnt"></p><div id="bsList"></div>
    <div id="bs-more"><button onclick="loadBotSubs(true)">Загрузить ещё</button></div></section>
    <section class="screen" id="s-botcommands"><button onclick="openCmdModal()">Добавить</button><div id="cmdList"></div><button onclick="clearBotCommands()">Удалить все</button></section>
    <section class="screen" id="s-botstats"><h2 id="bstats-title"></h2><div id="bstatsGrid"></div><div id="bstatsChart"></div><div id="bstatsDetails"></div></section>
    <div class="mbg" id="mo-bot-profile-one">
      <input id="bpoName"><textarea id="bpoDesc"></textarea><textarea id="bpoShort"></textarea><input id="bpoAvatar">
      <div id="bpoErr" class="field-err"></div><button id="bpoBtn" onclick="submitBotProfile()">Сохранить</button>
      <button onclick="deleteBotAvatar()">Удалить аватар</button>
    </div>`);
  await p.evaluate(() => {
    const scope={token:'fixture',proof:'fixture'};
    Object.assign(window,{TK:'fixture',_editorAuth:()=>scope,_deviceProof:'fixture',subscriberListScopes:new WeakMap(),BS_BOT_ID:null,BS_TAG:'',BS_OFFSET:0,BS_NAME:'',BS_TOTAL:0,
      BP_BOT_ID:null, CMD_LIST:[],CMD_BOT_ID:null, BSTATS_BOT_ID:null,BSTATS_BOT_NAME:'',BSTATS_SUBS:0, requests:[], notices:[], clipboard:[],
      STACK:[],STACK_REV:0,
      push:id=>{
        if(STACK.at(-1)!==id) {STACK.push(id);window.STACK_REV++;}
        document.querySelector('.screen.show')?.classList.remove('show');
        document.getElementById(id).classList.add('show');
      },
      txt:(id,html)=>{document.getElementById(id).innerHTML=html;}, num:v=>String(v ?? 0),
      esc:s=>String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
      ago:()=>'', plural:(_,one)=>one, empty:(_,title,desc)=> `${title} ${desc || ''}`, errRu:e=>e.message, retryCall:()=>'', errHtml:s=>s,
      copyToClipboard:str=>clipboard.push(str), toast:str=>notices.push(str),
      showModal:id=>document.getElementById(id).classList.add('show'),
      closeModal:id=>document.getElementById(id).classList.remove('show'),
      askConfirm:()=>new Promise(resolve=>{ window.answer=resolve; }),
      api:(path,options)=>new Promise((resolve,reject)=>requests.push({path,options,resolve,reject}))
    });
  });
  await p.addScriptTag({path:source});
  return p;
}
const sub = (name, id) => ({first_name:name,user_id:id,is_active:true});
const settle = (p,i,json) => p.evaluate(async ({i,json}) => { requests[i].resolve(json); }, {i,json});

test('an old subscriber response cannot render under another bot or alter its offset', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotSubs(11,'Alpha'); openBotSubs(22,'Beta','paid'); });
  await settle(p,1,{subscribers:[sub('Beta row',1)],total:2});
  await settle(p,0,{subscribers:[sub('Alpha row',2)],total:8});
  assert.equal(await p.getByText('Alpha row').count(),0);
  assert.equal(await p.getByText('Beta row').count(),1);
  await p.getByRole('button',{name:'Загрузить ещё'}).tap();
  assert.equal(await p.evaluate(()=>requests[2].path),'/api/miniapp/bot/22/subscribers?offset=1&tag=paid');
});

test('a rapid mobile second load more does not request or append the same page twice', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotSubs(22,'Beta'); });
  await settle(p,0,{subscribers:[sub('First row',1)],total:3});
  await p.evaluate(() => { const button=document.querySelector('#bs-more button'); button.click(); button.click(); });
  assert.equal(await p.evaluate(()=>requests.length),2);
  await settle(p,1,{subscribers:[sub('Second row',2)],total:3});
  assert.equal(await p.getByText('Second row').count(),1);
});

test('a slow old stats load cannot replace current stats or contaminate clipboard', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotStats(11,'Alpha'); openBotStats(22,'Beta'); });
  await settle(p,1,{aud_total:22});
  await settle(p,0,{aud_total:11});
  await p.getByRole('button',{name:'Скопировать сводку'}).tap();
  assert.match(await p.evaluate(()=>clipboard[0]),/Статистика бота Beta[\s\S]*Аудитория: 22/);
});

test('a failed second bot stats load cannot copy the previous bot\'s numbers', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotStats(11,'Alpha'); });
  await settle(p,0,{aud_total:11});
  await p.evaluate(async () => { openBotStats(22,'Beta'); requests[1].reject(Error('Not available')); });
  await p.evaluate(() => botStatsCopy());
  assert.equal(await p.evaluate(()=>clipboard.length),0);
  assert.equal(await p.getByText('Not available').count(),1);
});

test('old commands cannot display under a new bot', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotCommands(11); openBotCommands(22); });
  await settle(p,1,{commands:[{command:'beta',description:'Current'}]});
  await settle(p,0,{commands:[{command:'alpha',description:'Old'}]});
  assert.equal(await p.getByText('/beta').count(),1);
  assert.equal(await p.getByText('/alpha').count(),0);
});

test('command writes are disabled when the list is unavailable', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotCommands(11); });
  await settle(p,0,{commands:[{command:'alpha',description:'Old'}]});
  await p.evaluate(async () => { openBotCommands(22); requests[1].reject(Error('Could not read commands')); });
  assert.equal(await p.getByRole('button',{name:'Добавить'}).isDisabled(),true);
  assert.equal(await p.getByRole('button',{name:'Удалить все'}).isDisabled(),true);
  assert.equal(await p.getByText(/Could not read commands/).count(),1);
});

test('an old confirmation cannot clear the commands of the newly opened bot', async t => {
  const p = await fixture(t);
  await p.evaluate(() => { openBotCommands(11); });
  await settle(p,0,{commands:[{command:'alpha',description:'Old'}]});
  await p.getByRole('button',{name:'Удалить все'}).tap();
  await p.evaluate(() => { openBotCommands(22); });
  await settle(p,1,{commands:[{command:'beta',description:'Current'}]});
  await p.evaluate(async () => answer(true));
  assert.equal(await p.evaluate(()=>requests.length),2);
  assert.equal(await p.getByText('/beta').count(),1);
});

test('old profile result cannot close the new bot profile editor', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.locator('#bpoName').fill('First');
  await p.getByRole('button',{name:'Сохранить'}).tap();
  await p.evaluate(() => openBotProfile(22));
  await p.locator('#bpoName').fill('Second');
  await settle(p,0,{ok:true,results:{name:true}});
  assert.equal(await p.locator('#mo-bot-profile-one').isVisible(),true);
  assert.equal(await p.locator('#bpoName').inputValue(),'Second');
});

test('avatar confirmation does not change the avatar of a different bot', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.getByRole('button',{name:'Удалить аватар'}).tap();
  await p.evaluate(async () => { openBotProfile(22); answer(true); });
  assert.equal(await p.evaluate(()=>requests.length),0);
});

test('unsuccessful avatar deletion returns an inline error', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.getByRole('button',{name:'Удалить аватар'}).tap();
  await p.evaluate(async () => answer(true));
  await settle(p,0,{ok:false});
  const error = p.getByRole('alert');
  assert.equal(await error.isVisible(),true);
  assert.match(await error.textContent(),/Не удалось удалить аватар/);
});

test('partial profile response leaves rejected fields open for retry without resending accepted fields', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.locator('#bpoName').fill('New name');
  await p.locator('#bpoDesc').fill('New details');
  await p.getByRole('button',{name:'Сохранить'}).tap();
  await settle(p,0,{ok:true,results:{name:true,description:false,description_error:'raw upstream text'}});
  assert.equal(await p.locator('#mo-bot-profile-one').isVisible(),true);
  assert.equal(await p.locator('#bpoName').inputValue(),'');
  assert.equal(await p.locator('#bpoDesc').inputValue(),'New details');
  assert.equal(await p.getByRole('alert').isVisible(),true);
  assert.match(await p.getByRole('alert').textContent(),/Сохранено частично.*Описание/);
  await p.getByRole('button',{name:'Сохранить'}).tap();
  assert.deepEqual(await p.evaluate(()=>JSON.parse(requests[1].options.body)),{description:'New details'});
});

test('a pending profile mutation ignores duplicate submission and locks input until completion', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.locator('#bpoName').fill('First');
  await p.evaluate(()=>{ submitBotProfile(); submitBotProfile(); });
  assert.equal(await p.evaluate(()=>requests.length),1);
  assert.equal(await p.locator('#bpoName').isDisabled(),true);
  await settle(p,0,{ok:true,results:{name:true}});
  assert.equal(await p.locator('#mo-bot-profile-one').isVisible(),false);
});

test('empty profile validation is visibly announced and posts nothing', async t => {
  const p = await fixture(t);
  await p.evaluate(() => openBotProfile(11));
  await p.getByRole('button',{name:'Сохранить'}).tap();
  assert.equal(await p.evaluate(()=>requests.length),0);
  const error = p.getByRole('alert');
  assert.equal(await error.isVisible(),true);
  assert.match(await error.textContent(),/Заполните хотя бы одно поле/);
});
