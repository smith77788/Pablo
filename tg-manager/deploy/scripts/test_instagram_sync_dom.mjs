// Настоящий DOM, API — только локальные заглушки; Meta не вызывается.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {chromiumOf, LAUNCH} from './_chrome.mjs';

const html=fs.readFileSync('mini_app/index.html','utf8');
const css=html.match(/<style>([\s\S]*?)<\/style>/)[1]+fs.readFileSync('mini_app/ui_kit.css','utf8');
const browser=await(await chromiumOf()).launch({...LAUNCH,args:[...(LAUNCH.args||[]),'--no-sandbox']});
try {
  const page=await browser.newPage({viewport:{width:320,height:844}});
  const errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route(/^https?:\/\//,route=>route.abort());
  await page.setContent('<style>'+css+'</style><div id="s-instagram" class="screen"><div id="igBody"></div></div>');
  await page.addScriptTag({content:`
    window.push=id=>{document.querySelectorAll('.screen').forEach(node=>node.classList.toggle('show',node.id===id))};
    window.back=()=>push('s-instagram');window.toast=()=>{};window.errRu=e=>e.message;
    window.openOpDetail=id=>{window.openedOperation=id;back()};
    window.storage=new Map();window.sessionStorageStub={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
    Object.defineProperty(window,'sessionStorage',{value:sessionStorageStub});
    Object.defineProperty(window,'crypto',{value:{randomUUID:()=>String(++window.uuid)}});window.uuid=0;
    window.calls=[];window.syncStatus={account_id:1,op_id:null,status:null,active:false,counts:{imported:0,existing:0,skipped:0,errors:0},has_more:false,finished_cycle:false};
    window.api=async(path,options)=>{calls.push({path,options});return {...syncStatus,account_id:Number(new URLSearchParams(path.split('?')[1]).get('account_id')||JSON.parse(options.body).account_id)}};
  `});
  for(const name of ['ui_kit','instagram','instagram_sync']) await page.addScriptTag({content:fs.readFileSync('mini_app/screens/'+name+'.js','utf8')});
  assert(await page.evaluate(()=>!Object.hasOwn(igSyncState,'value')),'Состояние создаётся только при открытии');
  await page.evaluate(()=>{igGetState().accounts=[{id:1,username:'brand',kind:'professional',status:'active'},{id:2,username:'second',kind:'professional',status:'active'},{id:3,username:'personal',kind:'personal',status:'active'}];return openInstagramSync(1)});
  const body=page.locator('#s-instagram-sync-body');
  assert((await body.innerText()).includes('Импорт ещё не запускался'));
  assert((await body.innerText()).includes('до 5 бесед, до 20 сообщений в каждой'));
  assert.equal(await page.evaluate(()=>calls.filter(c=>c.options?.method==='POST').length),0,'Открытие не запускает импорт');
  // Двойное нажатие и повторная навигация используют единственный запрос.
  await page.evaluate(()=>{
    window.calls=[];
    window.api=(path,options)=>{calls.push({path,options});return new Promise((resolve,reject)=>{window.resolveSync=resolve;window.rejectSync=reject})};
    const button=document.querySelector('[data-sync-action="start"]');button.click();button.click();
    window.reopened=openInstagramSync(1);
  });
  assert.equal(await page.evaluate(()=>calls.length),1);
  assert.equal((await body.innerText()).includes('Ожидаем ответ'),true);
  await page.evaluate(()=>{resolveSync({account_id:1,op_id:41,status:'pending',active:true,counts:{imported:0,existing:0,skipped:0,errors:0},accepted:true});return reopened});
  assert((await body.innerText()).includes('В очереди'));
  assert(!(await body.innerText()).includes('Проход завершён'));
  assert.equal(await body.locator('[data-sync-action="start"]').count(),0);
  for(const [status,label] of [['running','Импорт выполняется'],['paused','Импорт на паузе']]) {
    await page.evaluate(status=>{window.api=async()=>({account_id:1,op_id:41,status,active:true,counts:{imported:1,existing:0,skipped:0,errors:0}})},status);
    await body.getByRole('button',{name:'Обновить статус'}).click();
    await body.getByText(label,{exact:true}).waitFor();
    assert.equal(await body.locator('[data-sync-action="start"]').count(),0);
  }
  await body.getByRole('button',{name:'Открыть операцию'}).click();
  assert.equal(await page.evaluate(()=>openedOperation),41);
  // Ответ другого аккаунта не перерисовывает текущий экран, HTML — данные.
  await page.evaluate(()=>{
    window.resolvers={};window.api=(path)=>new Promise(resolve=>{resolvers[new URLSearchParams(path.split('?')[1]).get('account_id')]=resolve});
    window.oldOpen=openInstagramSync(1);window.newOpen=openInstagramSync(2);
  });
  await page.evaluate(()=>{resolvers[2]({account_id:2,op_id:42,status:'partial',active:false,counts:{imported:7,existing:4,skipped:1,errors:2},has_more:true,notice:'<img src=x onerror=alert(1)>'});return newOpen});
  assert((await body.innerText()).includes('добавлено 7'));
  assert((await body.innerText()).includes('ещё один проход'));
  assert.equal(await body.locator('img').count(),0);
  const secondBody=await body.innerHTML();
  await page.evaluate(()=>{resolvers[1]({account_id:1,op_id:41,status:'done',active:false,counts:{imported:999}});return oldOpen});
  assert.equal(await body.innerHTML(),secondBody);
  // Неопределённый сетевой результат: повтор с тем же request_id, затем новый проход.
  await page.evaluate(()=>{
    window.calls=[];window.api=async(path,options)=>{calls.push({path,options});throw Error('Нет соединения. Повторите запрос.')};
  });
  await body.getByRole('button',{name:'Продолжить импорт'}).click();
  await body.getByRole('button',{name:'Повторить запрос'}).waitFor();
  assert((await body.innerText()).includes('Нет соединения'));
  await body.getByRole('button',{name:'Повторить запрос'}).click();
  await body.getByRole('button',{name:'Повторить запрос'}).waitFor();
  assert(await page.evaluate(()=>calls.length===2&&JSON.parse(calls[0].options.body).request_id===JSON.parse(calls[1].options.body).request_id));
  await page.evaluate(()=>{window.api=async(path,options)=>{calls.push({path,options});return{account_id:2,op_id:43,status:'pending',active:true,accepted:true,counts:{imported:0,existing:0,skipped:0,errors:0}}}});
  await body.getByRole('button',{name:'Повторить запрос'}).click();
  await body.getByText('В очереди',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>igPending('sync',2)),null);
  await page.evaluate(()=>{window.api=async()=>({account_id:2,op_id:43,status:'done',active:false,finished_cycle:true,counts:{imported:0,existing:2,skipped:0,errors:0}})});
  await body.getByRole('button',{name:'Обновить статус'}).click();
  await body.getByRole('button',{name:'Проверить историю снова'}).waitFor();
  assert((await body.innerText()).includes('Доступный сейчас цикл истории обработан'));
  await page.evaluate(()=>{window.api=async(path,options)=>{calls.push({path,options});throw Error('Нет соединения')}});
  await body.getByRole('button',{name:'Проверить историю снова'}).click();
  await body.getByRole('button',{name:'Повторить запрос'}).waitFor();
  assert(await page.evaluate(()=>JSON.parse(calls[0].options.body).request_id!==JSON.parse(calls.at(-1).options.body).request_id));
  // Скрытый экран не принимает поздний ответ, и GET-ошибка оставляет выход.
  await page.evaluate(()=>{window.api=()=>new Promise(resolve=>window.hiddenResolve=resolve);window.hiddenOpen=openInstagramSync(2);back()});
  const hiddenBody=await body.innerHTML();
  await page.evaluate(()=>{hiddenResolve({account_id:2,op_id:90,status:'done',active:false});return hiddenOpen});
  assert.equal(await body.innerHTML(),hiddenBody);
  await page.evaluate(()=>{window.api=async()=>{throw Error('Нет соединения')};return openInstagramSync(4)});
  assert((await body.innerText()).includes('Не удалось обновить историю'));
  assert.equal(await body.getByRole('button',{name:'Обновить статус'}).count(),1);
  // Личные аккаунты не могут запускать Meta-импорт даже при прямом открытии.
  const before=await page.evaluate(()=>calls.length);
  await page.evaluate(()=>openInstagramSync(3));
  assert((await body.innerText()).includes('Для личного аккаунта'));
  assert.equal(await body.locator('[data-sync-action="start"]').count(),0);
  assert.equal(await page.evaluate(()=>calls.length),before);
  // Проверка реальной карточки аккаунта и размера цели на узком экране.
  await page.evaluate(()=>{
    window.api=async path=>path.endsWith('/accounts')?{accounts:igGetState().accounts,capabilities:{}}:{threads:[],total:0};
    return openInstagram();
  });
  assert.equal(await page.getByRole('button',{name:'История переписки',exact:true}).count(),2);
  assert((await page.locator('#igBody').innerText()).includes('Импорт истории через Meta недоступен'));
  await page.getByRole('button',{name:'История переписки',exact:true}).first().click();
  // Ошибочный mock статуса даёт retry без поломанного DOM.
  await body.getByRole('button',{name:'Обновить статус'}).waitFor();
  const targets=await page.locator('#s-instagram-sync [role="button"],#s-instagram-sync button').evaluateAll(nodes=>nodes.map(node=>{const r=node.getBoundingClientRect();return{label:node.textContent.trim(),width:r.width,height:r.height,left:r.left,right:r.right}}));
  assert(targets.every(r=>r.height>=44&&r.width>=44&&r.left>=0&&r.right<=321),JSON.stringify(targets));
  assert.deepEqual(errors,[]);
  await page.evaluate(()=>{window.api=async()=>({account_id:1,op_id:41,status:'partial',active:false,counts:{imported:7,existing:4,skipped:1,errors:0},has_more:true});return openInstagramSync(1)});
  await page.screenshot({path:'/tmp/instagram-sync-dom.png',animations:'disabled'});
  console.log('Проверено: история Instagram, очередь/результат, повторы, single-flight, смена аккаунта/экрана, безопасный DOM, личные аккаунты и 44px на 320px.');
} finally { await browser.close(); }
