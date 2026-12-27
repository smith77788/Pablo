import assert from 'node:assert/strict';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},hasTouch:true});
    let creates=0, channelReads=0;
    const errors=[];
    page.on('pageerror', e=>errors.push(e.message));
    const url=await serveSyntheticMiniApp(page,process.argv[2],(u,req)=>{
      if(u.pathname.endsWith('/auth'))return {token:'synthetic',user_id:1};
      if(u.pathname.endsWith('/narrative')&&req.method()==='POST'){creates++;return {ok:false,error:'unexpected'};}
      if(u.pathname.endsWith('/narrative'))return {ok:true,items:[],total:0};
      if(u.pathname.endsWith('/channels'))channelReads++;
      return {ok:true,items:[],total:0};
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      const button=new Proxy({}, {get:()=>noop});
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},themeParams:{},colorScheme:'dark',platform:'android',version:'8.0',MainButton:button,BackButton:button,HapticFeedback:button};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:new Proxy(wa,{get:(t,k)=>k in t?t[k]:noop})})});
      localStorage.setItem('infragram_session_token','synthetic');
    });
    await page.goto(url);
    await page.waitForFunction(()=>window.__appBooted===true);
    await page.evaluate(()=>openNarrative());
    await page.waitForSelector('#s-narrative.show');
    await page.waitForFunction(()=>document.getElementById('narrativeList').innerText.includes('внешняя передача запрещена'));
    // Old draft exists even if an in-flight click was queued before availability changed.
    await page.evaluate(()=>{
      document.getElementById('nc-topic').value='synthetic topic';
      document.getElementById('nc-message').value='synthetic private draft';
    });
    const before=channelReads;
    await page.locator('#s-narrative [onclick="openNarrativeModal()"]').click();
    const modal=page.locator('#mo-narrative');
    await modal.waitFor({state:'visible'});
    assert.match(await page.locator('#nc-err').innerText(),/внешняя передача запрещена/);
    assert.match(await page.locator('#nc-channels').innerText(),/внешняя передача запрещена/);
    assert.equal(await modal.locator('[onclick="submitNarrativeCreate()"]').isDisabled(),true);
    await page.evaluate(()=>submitNarrativeCreate());
    assert.equal(await modal.locator('#nc-topic').inputValue(),'synthetic topic');
    assert.equal(await modal.locator('#nc-message').inputValue(),'synthetic private draft');
    assert.equal(creates,0);
    assert.equal(channelReads,before);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.deepEqual(errors,[]);
    await page.close();
  }
  console.log('Narrative privacy refusal 320/390 OK');
} finally {await browser.close();}
