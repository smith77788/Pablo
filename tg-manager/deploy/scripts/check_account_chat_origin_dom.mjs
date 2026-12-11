import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'account-chat-origin-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function fixture(t,width) {
  const p=await browser.newPage({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  const history=[],writes=[],auth=[],pendingWrites=[];
  let holdWrites=false;
  const take=async()=>{
    for(let i=0;i<200&&!history.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(history.length,'expected a local history request');
    return history.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth'){auth.push(req.method());return r.fulfill({json:{token:'offline-owner'}});}
    if(/^\/api\/miniapp\/account\/\d+\/(dialog\/\d+\/history|dialogs|contacts)$/.test(route)){
      assert.equal(req.method(),'GET');
      await new Promise(resolve=>history.push({route,reply:async(json,status=200)=>{
        await r.fulfill({status,json});resolve();
      }}));return;
    }
    if(/\/dialog\/\d+\/send(?:_file)?$/.test(route)){
      writes.push(route);
      if(holdWrites){
        await new Promise(resolve=>pendingWrites.push({route,body:req.postData(),reply:async (status,json)=>{
          await r.fulfill({status,json});resolve();
        }}));return;
      }
      return r.fulfill({status:400,json:{detail:'Синтетический тест. Не отправлено.'}});
    }
    if(route.startsWith('/api/'))return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(()=>{
    if(window!==window.top)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  return {p,take,history,writes,auth,hold:()=>{holdWrites=true;},takeWrite:async()=>{
    for(let i=0;i<200&&!pendingWrites.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.ok(pendingWrites.length,'expected a synthetic captured request');
    return pendingWrites.shift();
  }};
}

for(const width of [320,390]){
  test(`${width}px rejects history from the previous account or peer`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.oldChat=openAccountChat(10,'100','Старый чат');});
    const old=await take();
    await p.evaluate(()=>{window.newChat=openAccountChat(11,'200','Текущий чат');});
    const current=await take();
    await current.reply({peer_name:'Текущий чат',messages:[{text:'Текущая история'}]});
    await p.evaluate(()=>window.newChat);
    await old.reply({peer_name:'Старый чат',messages:[{text:'Устаревшая история'}]});
    await p.evaluate(()=>window.oldChat);
    assert.equal(await p.locator('#achat-title').textContent(),'Текущий чат');
    await p.getByText('Текущая история',{exact:true}).waitFor();
    assert.equal(await p.getByText('Устаревшая история',{exact:true}).count(),0);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px dialog switch does not carry an unsent draft`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.oldChat=openAccountChat(10,'100','Первый чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.oldChat);
    const field=p.locator('#achatInput');
    await field.fill('Черновик прежнего диалога');
    await p.evaluate(()=>{window.newChat=openAccountChat(10,'101','Другой чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.newChat);
    assert.equal(await field.inputValue(),'');
    await p.locator('#s-accchat').getByRole('button',{name:'Отправить',exact:true}).click();
    assert.deepEqual(writes,[]);
  });

  test(`${width}px a delayed native file choice cannot cross chats`,async t=>{
    const {p,take,writes}=await fixture(t,width);
    await p.evaluate(()=>{window.oldChat=openAccountChat(11,'100','Первый чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.oldChat);
    const picker=p.waitForEvent('filechooser');
    await p.locator('#s-accchat').locator('button[title^="Прикрепить файл"]').click();
    const delayed=await picker;
    await p.evaluate(()=>{window.newChat=openAccountChat(11,'101','Другой чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.newChat);
    // Only synthetic local file data; all network requests are intercepted.
    await delayed.setFiles({name:'fixture.txt',mimeType:'text/plain',buffer:Buffer.from('synthetic')});
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.deepEqual(writes,[]);
  });
}

for(const width of [320,390]){
  test(`${width}px stale unauthorized history never renews the new chat`,async t=>{
    const {p,take,writes,auth,history}=await fixture(t,width);
    await p.evaluate(()=>{window.oldChat=openAccountChat(10,'100','Первый чат');});
    const old=await take(), before=auth.length;
    await p.evaluate(()=>{window.newChat=openAccountChat(10,'102','Другой чат');});
    await (await take()).reply({messages:[{text:'Другой архив'}]});
    await p.evaluate(()=>window.newChat);
    await old.reply({},401);
    await p.evaluate(()=>window.oldChat);
    assert.equal(auth.length,before);
    await p.getByText('Другой архив',{exact:true}).waitFor();
    assert.deepEqual(history,[]);
    assert.deepEqual(writes,[]);
  });

  test(`${width}px confirmed same-chat upload retains picker caption and rejects replacement draft clearing`,async t=>{
    const {p,take,writes,hold,takeWrite}=await fixture(t,width);
    await p.evaluate(()=>{window.currentChat=openAccountChat(10,'200','Допустимый чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.currentChat);
    const field=p.locator('#achatInput');
    await field.fill('Подпись при выборе');
    const pick=p.waitForEvent('filechooser');
    await p.locator('#s-accchat').locator('button[title^="Прикрепить файл"]').click();
    const selected=await pick;
    await field.fill('Новый черновик');
    hold();
    await selected.setFiles({name:'fixture.txt',mimeType:'text/plain',buffer:Buffer.from('synthetic')});
    const write=await takeWrite();
    assert.equal(write.route,'/api/miniapp/account/10/dialog/200/send_file');
    assert.match(write.body,/Подпись при выборе/);
    assert.doesNotMatch(write.body,/Новый черновик/);
    await write.reply(200,{ok:true});
    const next=await take();
    await next.reply({messages:[]});
    await field.waitFor();
    assert.equal(await field.inputValue(),'Новый черновик');
    assert.equal(writes.length,1);
  });

  test(`${width}px late text success cannot clear another chat's draft`,async t=>{
    const {p,take,writes,history,hold,takeWrite}=await fixture(t,width);
    await p.evaluate(()=>{window.currentChat=openAccountChat(10,'200','Первый чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.currentChat);
    const field=p.locator('#achatInput');
    await field.fill('Первый черновик');
    hold();
    await p.evaluate(()=>{window.sending=sendAccountChat();});
    const write=await takeWrite();
    assert.equal(write.route,'/api/miniapp/account/10/dialog/200/send');
    await p.evaluate(()=>{window.newChat=openAccountChat(11,'201','Другой чат');});
    await (await take()).reply({messages:[]});
    await p.evaluate(()=>window.newChat);
    await field.fill('Черновик другого чата');
    await write.reply(200,{ok:true});
    await p.evaluate(()=>window.sending);
    assert.equal(await field.inputValue(),'Черновик другого чата');
    assert.deepEqual(history,[]);
    assert.equal(writes.length,1);
  });
}

for(const width of [320,390])test(`${width}px late text 401 cannot reauthenticate or replay after scope changes`,async t=>{
  const {p,take,writes,auth,hold,takeWrite}=await fixture(t,width);
  await p.evaluate(()=>{window.activeChat=openAccountChat(10,'200','Чат сеанса');});
  await (await take()).reply({messages:[]});
  await p.evaluate(()=>window.activeChat);
  await p.locator('#achatInput').fill('Тест без отправки');
  hold();
  await p.evaluate(()=>{window.held=sendAccountChat();});
  const originated=await takeWrite(), before=auth.length;
  await p.evaluate(()=>{TK='other-account-fixture';});
  await originated.reply(401,{detail:'Expired fixture token'});
  await p.evaluate(()=>window.held);
  assert.equal(auth.length,before);
  assert.deepEqual(writes,['/api/miniapp/account/10/dialog/200/send']);
  await p.getByText('Сеанс изменился. Откройте чат заново.',{exact:true}).waitFor();
  assert.equal(await p.locator('#achatInput').inputValue(),'');
});

const consoleSurfaces=[
  {name:'chat',expected:'/api/miniapp/account/11/dialog/109/history',rendered:'Возврат в чат',
    respond:{messages:[{text:'Возврат в чат'}]},root:'#s-accchat'},
  {name:'dialogs',expected:'/api/miniapp/account/11/dialogs',rendered:'Точный диалог',
    respond:{dialogs:[{id:'109',name:'Точный диалог'}]},root:'#s-accdialogs'},
  {name:'contacts',expected:'/api/miniapp/account/11/contacts',rendered:'Точный контакт',
    respond:{contacts:[{id:109,name:'Точный контакт'}]},root:'#s-acccontacts'}
];
for(const width of [320,390]){
  for(const {name,expected,respond,root,rendered} of consoleSurfaces){
    test(`${width}px resumes exact ${name} once after Back when the read settled covered`,async t=>{
      const {p,take,auth,writes,history}=await fixture(t,width);
      await p.evaluate(name=>{window.initialConsole=name==='chat'?openAccountChat(11,'109','Текущий чат'):
        name==='dialogs'?openAccountDialogs(11):openAccountContacts(11);},name);
      const first=await take(), before=auth.length;
      await p.evaluate(()=>push('s-bots'));
      await first.reply({},401);
      await p.evaluate(()=>window.initialConsole);
      assert.equal(auth.length,before);
      assert.deepEqual(history,[]);
      await p.evaluate(()=>back());
      const newRead=await take();
      assert.equal(newRead.route,expected);
      await newRead.reply(respond);
      await p.locator(root).getByText(rendered,{exact:true}).waitFor();
      assert.equal(auth.length,before);
      assert.deepEqual(writes,[]);
      assert.deepEqual(history,[]);
    });

    test(`${width}px Back clears cached ${name} after scope changes and does not fetch`,async t=>{
      const {p,take,auth,writes,history}=await fixture(t,width);
      await p.evaluate(name=>{window.initialConsole=name==='chat'?openAccountChat(11,'109','Текущий чат'):
        name==='dialogs'?openAccountDialogs(11):openAccountContacts(11);},name);
      await (await take()).reply(respond);
      await p.evaluate(()=>window.initialConsole);
      const view=p.locator(root), before=auth.length;
      await view.getByText(rendered,{exact:true}).waitFor();
      await p.evaluate(()=>{push('s-bots');TK='other-session-fixture';back();});
      assert.equal(await view.getByText(rendered,{exact:true}).count(),0);
      await view.getByText(/Сеанс изменился/).waitFor();
      if(name==='dialogs')await view.getByRole('button',{name:'Контакты аккаунта'}).click();
      if(name==='contacts')await view.locator('#accContSearch').fill('Старый источник');
      await view.getByText(/Сеанс изменился/).waitFor();
      assert.deepEqual(history,[]);
      assert.deepEqual(writes,[]);
      assert.equal(auth.length,before);
    });
  }
}

for(const width of [320,390])test(`${width}px Back before a covered console read settles keeps the original request only`,async t=>{
  const {p,take,writes,auth,history}=await fixture(t,width);
  await p.evaluate(()=>{window.initialConsole=openAccountChat(11,'109','Текущий чат');});
  const original=await take(), before=auth.length;
  await p.evaluate(()=>{push('s-bots');back();});
  await original.reply({messages:[{text:'Исходный запрос'}]});
  await p.evaluate(()=>window.initialConsole);
  await p.getByText('Исходный запрос',{exact:true}).waitFor();
  assert.deepEqual(history,[]);
  assert.deepEqual(writes,[]);
  assert.equal(auth.length,before);
});

for(const width of [320,390])test(`${width}px identical scoped saves cannot share a previous session's request`,async t=>{
  const {p,auth,writes,hold,takeWrite}=await fixture(t,width);
  const route='/api/miniapp/account/10/dialog/200/send';
  const initialAuth=auth.length;
  hold();
  await p.evaluate(path=>{
    const options={method:'POST',body:JSON.stringify({text:'synthetic fixture'}),editorScope:_editorAuth()};
    const observed=promise=>promise.then(value=>({value}),error=>({error:error.message}));
    window.saveA=observed(api(path,options));
    window.doubleA=observed(api(path,options));
  },route);
  const first=await takeWrite();
  await p.evaluate(path=>{
    // New authorization proof, same bearer and identical request bytes. All
    // traffic, including the synthetic write and auth, is route-fulfilled.
    tg.initData='different-fixture-proof';
    const options={method:'POST',body:JSON.stringify({text:'synthetic fixture'}),editorScope:_editorAuth()};
    window.saveB=api(path,options).then(value=>({value}),error=>({error:error.message}));
  },route);
  const second=await takeWrite();
  assert.equal(second.body,first.body);
  await first.reply(401,{detail:'Old synthetic request'});
  for(const run of ['saveA','doubleA']){
    const reply=await p.evaluate(run=>window[run],run);
    assert.match(reply.error,/Сеанс или форма изменились/);
  }
  await p.evaluate(path=>{
    const options={method:'POST',body:JSON.stringify({text:'synthetic fixture'}),editorScope:_editorAuth()};
    window.doubleB=api(path,options);
  },route);
  assert.deepEqual(writes,[route,route]);
  await second.reply(200,{source:'second-scoped-transport'});
  assert.deepEqual(await p.evaluate(()=>window.saveB),{value:{source:'second-scoped-transport'}});
  assert.deepEqual(await p.evaluate(()=>window.doubleB),{source:'second-scoped-transport'});
  assert.deepEqual(writes,[route,route]);
  assert.equal(auth.length,initialAuth);
});
