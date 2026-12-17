import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {LAUNCH, chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const browser=await(await chromiumOf()).launch(LAUNCH);
try{
for(const width of [320,390])for(const mode of ['stay','rival','reentry']){
  const p=await browser.newPage({viewport:{width,height:800}});
  const base=await serveSyntheticMiniApp(p,'mini_app',url=>url.pathname==='/api/miniapp/auth'
    ?{ok:true,token:'synthetic-factory-read'}:{ok:true,accounts:[],bots:[],channels:[],items:[],stats:{}});
  await p.addInitScript(()=>{
    const noop=()=>{};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{
      initData:'synthetic-factory-init',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:noop},
      HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
    }}),set:noop});
  });
  await p.goto(base);await p.waitForFunction(()=>window.__appBooted&&TK==='synthetic-factory-read');
  await p.evaluate(()=>modTab('factory','bots'));
  await p.locator('#s-botfactory.show .mod-tabs .chip[data-key="channels"]').waitFor();
  let retryRelease, markRequested, attempts=[];
  const requested=new Promise(resolve=>{markRequested=resolve;});
  const retryGate=new Promise(resolve=>{retryRelease=resolve;});
  await p.route(/\/miniapp\/channel_factory_draft\.js(?:\?.*)?$/,async route=>{
    attempts.push(new URL(route.request().url()).search);
    if(attempts.length===1)return route.fulfill({status:503,body:'fixture unavailable'});
    markRequested();
    await retryGate;
    return route.fulfill({contentType:'application/javascript',
      body:readFileSync('mini_app/channel_factory_draft.js')});
  });
  const failed=p.waitForResponse(res=>res.url().endsWith('/channel_factory_draft.js')&&res.status()===503);
  const chip=key=>p.locator('#s-botfactory.show .mod-tabs .chip[data-key="'+key+'"]');
  const state=()=>p.evaluate(()=>({top:STACK.at(-1)??null,
    screens:[...document.querySelectorAll('.screen.show')].map(e=>e.id)}));
  const prior={top:'s-botfactory',screens:['s-botfactory']};
  await chip('channels').click();
  await failed;
  await p.waitForFunction(()=>!_cfDraftLoad);
  assert.deepEqual(await state(),prior,'failed lazy tab must leave its prior screen visible');
  assert.equal(await chip('bots').getAttribute('aria-selected'),'true');
  await chip('groups').click();
  await requested;
  assert.deepEqual(await state(),prior,'a delayed import must not leave a blank screen');
  if(mode==='rival')await chip('channels').click();
  else if(mode==='stay')await chip('bots').click();
  else await p.evaluate(()=>{back();openBotFactory();});
  retryRelease();
  await p.waitForFunction(()=>!!window._cfDraft&&!_cfDraftLoad);
  if(mode==='rival'){
    await p.locator('#s-chanfactory.show .mod-tabs .chip.on[data-key="channels"]').waitFor();
  }else{
    assert.deepEqual(await state(),prior,'a late import must not switch away from a newer choice or reentry');
    await chip('groups').click();
    await p.locator('#s-chanfactory.show .mod-tabs .chip.on[data-key="groups"]').waitFor();
  }
  assert.deepEqual(await p.evaluate(()=>STACK),['s-chanfactory']);
  assert.deepEqual(attempts,['','?retry=1'],'one cache-busted retry, then a warm switch');
  console.log('OK',width,mode);
  await p.close();
}
}finally{await browser.close();}
