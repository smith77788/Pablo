// Only the refusal path, synthetic origin, no real operations.
import assert from 'node:assert/strict';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320,390]) {
    const page = await browser.newPage({viewport:{width,height:844},hasTouch:true});
    let available=true, sends=0;
    const errors=[];
    page.on('pageerror', e=>errors.push(e.message));
    const url=await serveSyntheticMiniApp(page,process.argv[2],(u,req)=>{
      if(u.pathname.endsWith('/auth'))return {token:'synthetic',user_id:1};
      if(u.pathname.endsWith('/mass_publish/targets'))return {ok:true,total:1,sample:[{title:'Fixture'}],ai_image:available};
      if(u.pathname.endsWith('/mass_publish')&&req.method()==='POST'){sends++;return {error:'Forbidden fixture'};}
      return {ok:true,items:[],total:0};
    });
    await page.addInitScript(()=>{
      const noop=()=>{};
      const button=new Proxy({}, {get:()=>noop});
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},themeParams:{},colorScheme:'dark',platform:'android',version:'8.0',MainButton:button,BackButton:button,HapticFeedback:button};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:new Proxy(wa,{get:(t,k)=>k in t?t[k]:noop})})});
      localStorage.setItem('infragram_session_token','synthetic');
    });
    await page.goto(url);
    await page.waitForFunction(()=>window.__appBooted===true);
    await page.evaluate(()=>{window.__confirmCount=0;window.askConfirm=()=>{window.__confirmCount++;return Promise.resolve(false);};openMassPub();});
    await page.waitForSelector('#s-masspub.show');
    await page.waitForSelector('#mpImageWrap:visible');
    await page.fill('#mpText','synthetic draft');
    await page.fill('#mpImagePrompt','synthetic private prompt');
    await page.locator('#mpImageRequired').check();
    for (const response of [false,'false']) {
      available=response;
      await page.evaluate(()=>loadMpTargets());
      await page.waitForFunction(()=>document.getElementById('mpImageWrap').dataset.aiAvailable==='no');
      // The ordinary button may already be disabled by the existing preview gate.
      // Exercise the defensive handler too, as an old in-flight click/event could.
      await page.evaluate(()=>sendMassPublish());
      assert.match(await page.locator('#mpErr').innerText(),/конфиденциальност/i);
      assert.equal(await page.locator('#mpImagePrompt').inputValue(),'synthetic private prompt');
      assert.equal(await page.locator('#mpImageRequired').isChecked(),true);
      assert.equal(sends,0);
      assert.equal(await page.evaluate(()=>window.__confirmCount),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
      assert.equal(await page.locator('#mpImageWrap').isVisible(),true);
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
  console.log('Privacy image refusal, 320/390 OK');
} finally {await browser.close();}
