import assert from 'node:assert/strict';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:844},hasTouch:true});
    const hint='Локальная модель недоступна; внешняя передача запрещена';
    let status={configured:true,inference_available:false,hint,providers:[{name:'fixture'}]};
    let checks=0;
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    const url=await serveSyntheticMiniApp(page,process.argv[2],(u,req)=>{
      if(u.pathname.endsWith('/auth'))return {token:'synthetic',user_id:1};
      if(u.pathname.endsWith('/ai/status'))return status;
      if(u.pathname.endsWith('/admin/ai'))return {inference_available:false,hint,providers:[{id:'fixture',label:'Fixture provider',configured:true,paused:[]}]};
      if(u.pathname.endsWith('/ai/test')){checks++;return {any_ok:true,inference_available:false,hint,providers:[{name:'fixture',ok:true,ms:1}]};}
      return {ok:true,items:[],auto_replies:[],total:0};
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
    await page.evaluate(()=>{CUR_BOT={id:1,name:'Fixture'};return openArScreen();});
    await page.waitForSelector('#s-autoreplies.show');
    await page.waitForFunction(()=>document.getElementById('aiStatusBox').innerText.includes('внешняя передача запрещена'));
    assert.match(await page.locator('#aiStatusBox').innerText(),/ИИ недоступен/);
    assert.doesNotMatch(await page.locator('#aiStatusBox').innerText(),/fixture|ключ задан/);
    await page.locator('#s-autoreplies [onclick="testAi(this)"]').click();
    await page.waitForFunction(()=>document.getElementById('aiStatusBox').innerText.includes('внешняя передача запрещена'));
    assert.equal(checks,1);
    assert.doesNotMatch(await page.locator('#aiStatusBox').innerText(),/работает|fixture/);
    status={configured:true,providers:[{name:'fixture'}]}; // old/malformed server
    await page.evaluate(()=>loadAiStatus());
    assert.match(await page.locator('#aiStatusBox').innerText(),/Доступность модели не подтверждена/);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    await page.evaluate(()=>{window._AUTH_IS_ADMIN=true;return openSettings();});
    await page.waitForFunction(()=>document.getElementById('set-ai-admin')?.innerText.includes('внешняя передача запрещена'));
    assert.doesNotMatch(await page.locator('#set-ai-admin').innerText(),/Могут отвечать/);
    assert.match(await page.locator('#set-ai-admin').innerText(),/Ключи настроены: Fixture provider/);
    await page.locator('#set-ai-admin button[onclick="aiaCheck()"]').click();
    await page.waitForFunction(()=>document.getElementById('aia-check')?.innerText.includes('внешняя передача запрещена'));
    assert.equal(checks,2);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.deepEqual(errors,[]);
    await page.close();
  }
  console.log('Private inference status 320/390 OK');
} finally {await browser.close();}
