import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const folder=mkdtempSync(join(tmpdir(),'infr-ranking-overview-'));
let browser;
try{
  for(const mode of ['lazy','full']){
    execFileSync(process.env.PYTHON||'python3',['-c',
      'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1],lazy=sys.argv[2]=="lazy")',join(folder,mode),mode]);
  }
  browser=await(await chromiumOf()).launch(LAUNCH);
  const observed=[];
  for(const mode of ['lazy','full'])for(const width of [320,390]){
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
    let fail=false,empty=false;
    const writes=[],errors=[],reads=[];
    const base=await serveSyntheticMiniApp(page,join(folder,mode),(u,r)=>{
      if(u.pathname.endsWith('/auth'))return {ok:true,token:'synthetic-ranking-read',user_id:1};
      if(r.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname))writes.push(u.pathname);
      if(u.pathname==='/api/miniapp/ranking'){
        reads.push(u.pathname);
        return {ok:true,keywords:empty?[]:[
          {id:1,keyword:'Fixture alpha',position:2,trend:1,bot_username:'fixture_bot',history:[{position:5},{position:2}]},
          {id:2,keyword:'Fixture beta',position:8,trend:-1,bot_username:'fixture_bot',history:[]}
        ],alerts:[],checker:{ok:null}};
      }
      if(u.pathname==='/api/miniapp/ranking/search_events'){
        reads.push(u.pathname);
        return {ok:true,items:[],total:0};
      }
      return {ok:true,items:[],accounts:[],bots:[],channels:[],stats:{}};
    });
    await page.route('**/api/miniapp/ranking',async route=>{
      if(fail)return route.fulfill({status:503,json:{error:'synthetic unavailable'}});
      return route.fallback();
    });
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      const noop=()=>{};
      window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{
        initData:'synthetic-ranking-init',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:fn=>{window.__nativeBack=fn}},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
      }}),set:noop});
    });
    await page.goto(base);
    await page.waitForFunction(()=>window.__appBooted&&TK==='synthetic-ranking-read');
    await page.evaluate(()=>goTab('more'));
    await page.locator('#moreSearch').fill('Поиск Telegram');
    const tile=page.locator('.mgmt-tile[onclick="openSearchHub()"]').first();
    await tile.click();
    await page.locator('#s-ranking.show #rankingKeywords').getByText('Fixture alpha').waitFor();
    assert.equal(await page.locator('#rk-total').innerText(),'2');
    assert.equal(await page.locator('#rk-top3').innerText(),'1');
    await page.locator('#rankingFilter .chip').filter({hasText:'Рост'}).click();
    await page.waitForFunction(()=>document.querySelector('#rankingKeywords').textContent.includes('Fixture alpha')&&!document.querySelector('#rankingKeywords').textContent.includes('Fixture beta'));
    await page.locator('#rankingFilter .chip').filter({hasText:'Все'}).click();
    await page.locator('#rankingKeywords').getByText('Fixture beta').waitFor();
    await page.locator('#rankingEvents').getByText('Подтверждённых изменений не было', {exact:false}).waitFor();
    await page.evaluate(()=>window.__nativeBack());
    await page.locator('#s-more.show').waitFor();
    await page.locator('#moreSearch').fill('Поиск Telegram');
    await tile.click();
    await page.locator('#s-ranking.show #rankingKeywords').getByText('Fixture alpha').waitFor();
    fail=true;
    await page.evaluate(()=>loadRanking());
    await page.locator('#rankingKeywords .err-retry').waitFor();
    fail=false;empty=true;
    await page.locator('#rankingKeywords .err-retry').click();
    await page.locator('#rankingKeywords').getByText('Нет ключевых слов').waitFor();
    const state=await page.evaluate(()=>({top:STACK.at(-1), kpi:document.getElementById('rk-total').textContent,
      empty:document.getElementById('rankingKeywords').textContent.includes('Нет ключевых слов'),
      horizontal:document.documentElement.scrollWidth>innerWidth+1}));
    assert.deepEqual(state,{top:'s-ranking',kpi:'0',empty:true,horizontal:false});
    assert.equal(writes.length,0,'read-only navigation must not mutate data');
    assert.deepEqual(errors,[]);
    assert.ok(reads.includes('/api/miniapp/ranking')&&reads.includes('/api/miniapp/ranking/search_events'));
    observed.push({mode,width,state});
    console.log('OK',mode,width);
    await page.close();
  }
  for(const w of [320,390])assert.deepEqual(observed.find(o=>o.mode==='lazy'&&o.width===w).state,observed.find(o=>o.mode==='full'&&o.width===w).state);
}finally{await browser?.close();rmSync(folder,{recursive:true,force:true});}
