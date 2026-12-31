// Synthetic read-only mobile proof for a blocked automatic-dialogue session.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {after,before,test} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const reason='Локальная модель для автоматической переписки не подтверждена; внешняя передача запрещена. Автоматические ходы недоступны.';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'warmup-private-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});

for(const width of [320,390]) test(width+'px: account eligibility is not dialogue authorization',async t=>{
  const p=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
  const calls=[],errors=[];
  let diagnose={ready:2,accounts:[{label:'Аккаунт 1',ok:true},{label:'Аккаунт 2',ok:true}],global:[reason]};
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto(await serveSyntheticMiniApp(p,temp,(url,req)=>{
    const at=url.pathname.replace('/api/miniapp/','');
    if(at==='auth')return {token:'offline-owner'};
    if(at.startsWith('chatwarmup/')){
      calls.push({at,method:req.method()});
      assert.equal(at,'chatwarmup/session/7');
      return {ok:true,hint:reason,diagnose,session:{id:7,status:'active',accounts:2,
        chat_ref:'Синтетический чат',messages_sent:1,mode:'mixed'},by_account:[],
        log:[{id:1,status:'ok',kind:'reply',label:'Аккаунт 1',text:'Историческая запись'}],total:1};
    }
    return {ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]};
  }));
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  const box=p.locator('#cwDetailBody');
  async function open(){
    await p.evaluate(()=>cwOpenDetail(7));
    await box.getByText('Внешняя передача запрещена',{exact:false}).or(
      box.getByText(/внешняя передача запрещена/)).first().waitFor();
  }
  await open();
  assert.match(await box.innerText(),/Аккаунты без явных помех: 2 из 2/);
  assert.doesNotMatch(await box.innerText(),/Готовы к ходу/);
  assert.match(await box.innerText(),/Историческая запись/);
  diagnose={ready:0,accounts:[{label:'Аккаунт 1',ok:false,reason:'Пауза'},{label:'Аккаунт 2',ok:false,reason:'Пауза'}],global:[reason]};
  await open();
  assert.match(await box.innerText(),/Аккаунты без явных помех: 0 из 2/);
  diagnose={ready:0,accounts:[],global:[reason,'Не удалось прочитать готовность аккаунтов — обновите экран']};
  await open();
  assert.match(await box.innerText(),/Не удалось прочитать готовность аккаунтов/);
  assert.doesNotMatch(await box.innerText(),/0 из 0|Готовы к ходу/);
  diagnose={accounts:[{label:'Аккаунт 1',ok:true}],global:[reason]};
  await open();
  assert.doesNotMatch(await box.innerText(),/Аккаунты без явных помех|Готовы к ходу/);
  assert.deepEqual(calls,Array(4).fill({at:'chatwarmup/session/7',method:'GET'}));
  assert.deepEqual(errors,[]);
  assert.deepEqual(await p.evaluate(()=>[...document.querySelectorAll('.screen.show *')].filter(e=>{
    const r=e.getBoundingClientRect();return r.width&&(r.right>innerWidth+1||r.left<-1);
  }).map(e=>e.className||e.tagName)),[]);
});
