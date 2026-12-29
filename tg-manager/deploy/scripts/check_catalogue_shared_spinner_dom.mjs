import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const dir=mkdtempSync(join(tmpdir(),'infr-catalogue-spinner-'));
let browser;
try {
  for (const mode of ['lazy','full']) execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1],lazy=sys.argv[2]=="lazy")',
    join(dir,mode),mode]);
  browser=await(await chromiumOf()).launch(LAUNCH);
  for (const mode of ['lazy','full']) for (const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
    const errors=[],writes=[];
    const base=await serveSyntheticMiniApp(page,join(dir,mode),(u,r)=>{
      if(u.pathname.endsWith('/auth'))return {ok:true,token:'synthetic-catalogue-read',user_id:1};
      if(r.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname))
        writes.push(u.pathname);
      if(u.pathname==='/api/miniapp/channels')return {ok:true,channels:[
        {channel_id:-1001,title:'Учебный канал',type:'channel',role:'owner',member_count:3}],total:1,
        counts:{all:1,channel:1,group:0,mine:1,foreign:0}};
      return {ok:true,items:[],accounts:[],bots:[],channels:[],stats:{}};
    });
    let release=null,pending=0,attempt=0;
    await page.route('**/api/miniapp/promises?*',async r=>{
      pending++;
      await new Promise(resolve=>{release=resolve});
      const status=++attempt===1?500:200;
      await r.fulfill({status,json:status===500?{error:'Учебный отказ'}:{ok:true,items:[],total:0}});
    });
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      const noop=()=>{};window.__lzNoIdle=true;
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'synthetic-catalogue-init',
        initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:fn=>{window.__nativeBack=fn}},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}}}),set:noop});
    });
    await page.goto(base);await page.waitForFunction(()=>window.__appBooted&&TK==='synthetic-catalogue-read');
    await page.evaluate(()=>goTab('more'));
    await page.locator('#moreSearch').fill('Каналы');
    await page.locator('.mgmt-tile[onclick="openChannels()"]').first().click();
    await page.locator('#s-channels.show #chList').getByText('Учебный канал',{exact:true}).waitFor();
    assert.equal(await page.locator('#chList .li-name').count(),1);
    await page.evaluate(()=>window.__nativeBack());
    await page.locator('#s-more.show').waitFor();
    await page.locator('#moreSearch').fill('Обещания');
    await page.locator('.mgmt-tile[onclick="openPromises()"]').first().click();
    const panel=page.locator('#s-promises.show #prBody');
    await panel.locator('.spin-wrap > .spin').waitFor();
    assert.equal(await panel.innerHTML(),'<div class="spin-wrap"><div class="spin"></div></div>');
    for(let i=0;i<100&&pending<1;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(pending,1);
    release();
    await panel.locator('.err-retry').waitFor();
    await panel.locator('.err-retry').click();
    await panel.locator('.spin-wrap > .spin').waitFor();
    assert.equal(await panel.innerHTML(),'<div class="spin-wrap"><div class="spin"></div></div>');
    for(let i=0;i<100&&pending<2;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(pending,2);
    release();
    await panel.getByText('Обещаний пока нет',{exact:true}).waitFor();
    assert.equal(await panel.locator('.spin-wrap').count(),0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
    assert.deepEqual(errors,[]); assert.deepEqual(writes,[]);
    console.log('OK',mode,width);await page.close();
  }
}finally{await browser?.close();rmSync(dir,{recursive:true,force:true});}
