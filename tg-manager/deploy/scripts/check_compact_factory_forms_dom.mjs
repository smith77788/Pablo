import {chromiumOf, LAUNCH} from './_chrome.mjs';
import path from 'node:path';
import os from 'node:os';
import {mkdtempSync,rmSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const root=mkdtempSync(path.join(os.tmpdir(),'infr-compact-factory-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',root]);
  const chromium = await chromiumOf();
  browser = await chromium.launch({...LAUNCH, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    page.setDefaultTimeout(6500);
    const writes=[];
    await page.addInitScript(()=>{
     if(window.top!==window.self)return;
     window.__lzNoIdle=true;
     const noop=()=>{};
     const wa={initData:'fixture-only',initDataUnsafe:{user:{id:1,first_name:'Тест'}},
      colorScheme:'light',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      BackButton:{show:noop,hide:noop,onClick:noop}};
     Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await page.route('**/*',async route=>{
     const u=new URL(route.request().url());
     if(u.host!=='infragram.test')return route.abort();
     if(u.pathname==='/api/miniapp/auth'&&route.request().method()==='POST'){
      const {tz,...signIn}=route.request().postDataJSON();
      assert.deepEqual(signIn,{initData:'fixture-only'});assert.equal(typeof tz,'string');
      return route.fulfill({json:{token:'fixture-only',user_id:1}});
     }
     // The signed shell requests transient boot state via these two POSTs.
     // Deny them as well; they are not form writes and are not fixtures for a launch.
     if(route.request().method()==='POST'&&['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname)){
      return route.fulfill({status:403,json:{error:'fixture: boot side effects disabled'}});
     }
     if(route.request().method()!=='GET'){writes.push(u.pathname);return route.abort();}
     if(u.pathname.startsWith('/miniapp')){
      const name = u.pathname.slice('/miniapp/'.length) || 'index.html';
      const file = path.resolve(root, name);
      if (!file.startsWith(root + path.sep)) return route.abort();
      const types = {'.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html'};
      try {return await route.fulfill({body:await readFile(file), contentType:types[path.extname(file)] || 'application/octet-stream'});}catch{return route.abort();}
     }
     return route.fulfill({json:[]});
    });
    await page.goto('https://infragram.test/miniapp/');
    await page.waitForFunction(()=>window.__appBooted===true);
    const facts=await page.evaluate(async()=>{
     const geo=document.querySelector('#mo-gp-create');
     const guard=await import('/miniapp/factory_confirm.js');
     geo.classList.add('show'); geo.geoDraft={source:false};
     document.querySelector('#gpGeoPreset').value='__custom';gpGeoToggle();
     document.querySelector('#gpCustomCities').value='Рівне\n\nЛьвів';
     document.querySelector('#gpNamePattern').value='Канал';
     const per=document.querySelector('#gpPerCity');
     per.value='3';per.dispatchEvent(new Event('input'));
     const compact=document.querySelector('#gpRefName').closest('details').open===false && document.querySelector('#gpAvatarStyle').closest('details').open===false;
     const summary=document.querySelector('#gpCreateSummary').textContent;
     let payload, preview, saves=0;
     const settings={accounts:()=>[1],cities:()=>[],labels:{channel:'Канал'}, save:(_root,spec)=>{saves++;preview=spec.summary;return spec.perform();},request:p=>{payload=p;}};
     // An invalid quantity must not open confirmation.
     per.value='3.5';await guard.submitGeoFactory(geo,settings);
     const invalid=document.querySelector('#gpCreateErr').textContent;
     per.value='3';await guard.submitGeoFactory(geo,settings);
     geo.classList.remove('show');
     return {compact,summary,invalid,saves,payload,preview,masked:document.querySelector('#bfToken').type==='password', botDetails:document.querySelector('#bfDesc').closest('details').open===false, channelDetails:document.querySelector('#cfFirstPost').closest('details').open===false};
    });
    assert(facts.compact && facts.masked && facts.botDetails && facts.channelDetails);
    assert.equal(facts.summary,'Городов: 2 · на город: 3 · целей: 6');
    assert.match(facts.invalid,/от 1 до 50/);
    assert.equal(facts.saves,1);
    assert.equal(facts.payload.per_city,3);
    assert.match(facts.preview,/Городов: 2/);
    const closed=await page.evaluate(async()=>{
     // Inactive-screen invocation must be ignored. Never bypass the screen guard.
     let confirmations=0;
     window.askConfirm=()=>{confirmations++;return Promise.resolve(false);};
     window.fixtureConfirmCount=()=>confirmations;
     document.querySelector('#bfCount').value='1.5';
     document.querySelector('#bfName').value='Тестовый бот';
     await submitBotFactory();
     return document.querySelector('#bfErr').textContent;
    });
    assert.equal(closed,'');
    await page.evaluate(()=>openBotFactory());
    const screen=page.locator('#s-botfactory.show');
    await screen.waitFor();
    await screen.locator('#bfModeNewBtn').click();
    assert.equal(await screen.locator('#bfModeNewBtn').getAttribute('aria-pressed'),'true');
    await screen.locator('#bfName').fill('Тестовый бот');
    for(const value of ['0','1.5','11','1','10']){
     await screen.locator('#bfCount').fill(value);
     await screen.locator('#bfBtn').click();
     const error=await screen.locator('#bfErr').innerText();
     if(['0','1.5','11'].includes(value))assert.match(error,/целое число ботов на аккаунт: от 1 до 10/);
     else assert.match(error,/Выберите аккаунт/, 'допустимое число должно пройти до проверки аккаунтов');
    }
    assert.equal(await page.evaluate(()=>window.fixtureConfirmCount()),0);
    assert.deepEqual(writes,[]);
    console.log(`${width}×844 touch Chromium: compact panels, masked token, valid Geo draft, Bot quantities rejected before confirmation, no production requests`);
    await page.close();
  }
}finally{
  try{await browser?.close();}
  finally{rmSync(root,{recursive:true,force:true});}
}
