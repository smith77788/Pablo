// Runs the actual workflow editor in Chromium; no Telegram traffic or real bot tokens.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'wf-edit-revision-'));
execFileSync('python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
 for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  let revision='"initial"', steps=['Первый','Второй'], reads=0;
  const writes=[],errors=[];
  page.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p==='/api/miniapp/workflows/45'){
      reads++;
      return route.fulfill({json:{id:45,name:'Проверка',steps:steps.map(text=>({type:'message',text})),edit_revision:revision}});
    }
    if(p.startsWith('/api/miniapp/workflows/45/steps/')){
      const expected=req.headers()['if-match'], payload=req.postDataJSON();
      writes.push([p,expected,payload.text]);
      if(writes.length===1){revision='"new"';steps.reverse();}
      if(expected!==revision)
        return route.fulfill({status:412,json:{error:'Сценарий уже изменился. Откройте свежую версию.'}});
      steps[Number(p.split('/').pop())]=payload.text;
      return route.fulfill({json:{ok:true}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
    const candidate=fs.existsSync(file)?file:path.resolve('mini_app',p.replace(/^\/miniapp\//,''));
    if(!fs.existsSync(candidate)||!fs.statSync(candidate).isFile())return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(_m,cb)=>cb(window.allowReload===true),BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(()=>openWorkflowDetail(45,'Проверка'));
  const edit=page.getByRole('button',{name:'Изменить шаг'});
  await edit.first().click();
  const text=page.locator('#wfStepMsg'), submit=page.locator('#wfStepSubmitBtn');
  assert.equal(await text.inputValue(),'Первый');
  await text.fill('Несохранённый текст');
  await submit.click();
  const reload=page.getByRole('button',{name:'Обновить шаги'});
  await reload.waitFor();
  assert.equal(await text.inputValue(),'Несохранённый текст');
  assert.equal(await submit.isDisabled(),true);
  assert.equal(await page.locator('#wfStepErr').isVisible(),true);
  await reload.click(); // owner cancels
  assert.equal(await text.inputValue(),'Несохранённый текст');
  assert.equal(reads,1);
  assert.deepEqual(steps,['Второй','Первый']);
  await page.evaluate(()=>{window.allowReload=true;});
  await reload.click();
  await page.waitForFunction(()=>!document.querySelector('#mo-wf-step').classList.contains('show'));
  await edit.nth(1).click();
  assert.equal(await text.inputValue(),'Первый');
  await text.fill('Перенесённая правка');
  await submit.click();
  await page.waitForFunction(()=>!document.querySelector('#mo-wf-step').classList.contains('show'));
  assert.deepEqual(writes,[
    ['/api/miniapp/workflows/45/steps/0','"initial"','Несохранённый текст'],
    ['/api/miniapp/workflows/45/steps/1','"new"','Перенесённая правка']
  ]);
  assert.deepEqual(steps,['Второй','Перенесённая правка']);
  assert.deepEqual(errors,[]);
  console.log(width,theme,'stale edit blocked, text preserved; fresh target saves at new position');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
