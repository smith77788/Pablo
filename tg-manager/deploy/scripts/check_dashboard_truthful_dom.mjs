import assert from 'node:assert/strict';
import { LAUNCH, chromiumOf } from './_chrome.mjs';
import { serveSyntheticMiniApp } from './_synthetic_miniapp.mjs';
const browser=await (await chromiumOf()).launch(LAUNCH);
try{
  for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},hasTouch:true});
    let malformed=false;
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    const url=await serveSyntheticMiniApp(page,process.argv[2],u=>{
      if(u.pathname.endsWith('/auth'))return {token:'synthetic',user_id:1};
      if(u.pathname.endsWith('/dashboard_realtime')){
        if(malformed==='missing')return {ok:true};
        const range=u.searchParams.get('range')||'7d';
        const n=Number(range.replace('d',''));
        const series=Array.from({length:n},()=>({value:0}));
        return {range,total_subscribers:0,total_channels:2,total_posts:0,total_accounts:0,growth_7d:0,
          subs_history:series,views_history:series,engagement_history:series,top_channels:[],
          recent_activity:malformed==='nested'?[{value:{toString:'not-a-function'}}]:[]};
      }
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
    await page.evaluate(()=>{window.__copied=[];window.copyToClipboard=(s)=>window.__copied.push(s);return openUnifiedDashboard();});
    await page.locator('#udTabs button').filter({hasText:'Аналитика'}).click();
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Аудитория ботов'));
    const body=page.locator('#udBody');
    assert.match(await body.innerText(),/Записи операций/);
    assert.match(await body.innerText(),/Успешность операций/);
    await body.locator('[onclick="udCopyAnalytics()"]').click();
    assert.equal(await page.evaluate(()=>window.__copied.length),1);
    assert.match(await page.evaluate(()=>window.__copied[0]),/Аудитория ботов: 0/);
    assert.match(await body.innerText(),/Рейтинг не подтверждён журналом/);
    assert.doesNotMatch(await body.innerText(),/Каналов пока нет/);
    malformed='missing';
    await page.evaluate(()=>_udReload());
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Данные аналитики не подтверждены'));
    assert.doesNotMatch(await body.innerText(),/Аудитория ботов/);
    await page.evaluate(()=>udCopyAnalytics());
    assert.equal(await page.evaluate(()=>window.__copied.length),1);
    malformed='nested';
    await page.evaluate(()=>_udReload());
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Повторить') || document.getElementById('udBody').innerText.includes('ошибка'));
    assert.equal(await page.evaluate(()=>_UD_ANALYTICS===null && _udCopyScope===null),true);
    await page.evaluate(()=>udCopyAnalytics());
    assert.equal(await page.evaluate(()=>window.__copied.length),1);
    malformed=false;
    await page.evaluate(()=>_udReload());
    await page.waitForFunction(()=>document.getElementById('udBody').innerText.includes('Аудитория ботов'));
    // A previously rendered clipboard action cannot cross a synthetic proof change.
    await page.evaluate(()=>{_deviceProof='synthetic-new-proof';udCopyAnalytics();});
    assert.equal(await page.evaluate(()=>window.__copied.length),1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.deepEqual(errors,[]);
    await page.close();
  }
  console.log('Analytics truthful readiness 320/390 OK');
}finally{await browser.close();}
