// Synthetic local fixture: no real uploads or external requests.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'photo-status-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
  browser=await(await chromiumOf()).launch(LAUNCH);
  for(const width of process.env.PHOTO_WIDTH?[Number(process.env.PHOTO_WIDTH)]:[320,390]){
    const page=await browser.newPage({viewport:{width,height:820},serviceWorkers:'block'});
    const sent=[],pending=[],errors=[]; let authReads=0;
    page.on('pageerror', e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url()),p=url.pathname;
      if(url.hostname!=='photo.test')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/auth'){authReads++;return route.fulfill({json:{token:'fixture-owner',user_id:1}});}
      if(p==='/api/miniapp/sales/home')return route.fulfill({json:{personas:[]}});
      if(/\/api\/miniapp\/sales\/product\/\d+\/photo$/.test(p)){
        sent.push([p,route.request().method(),route.request().headers().authorization]);
        await new Promise(resolve=>pending.push(async (status,json)=>{await route.fulfill({status,json});resolve();}));
        return;
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,bots:[],items:[],rows:[],stats:{}}});
      const f=path.resolve(out,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!f.startsWith(out+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return route.fulfill({status:404});
      return route.fulfill({path:f});
    });
    await page.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const n=()=>{};
      const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'light',themeParams:{},
        platform:'android',version:'8.0',ready:n,expand:n,onEvent:n,offEvent:n,setHeaderColor:n,
        setBackgroundColor:n,HapticFeedback:{impactOccurred:n},BackButton:{show:n,hide:n,onClick:n}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:n});
      window.photoUrls=0;
      URL.createObjectURL=()=>{window.photoUrls++;return 'blob:fixture';};
    });
    await page.goto('https://photo.test/miniapp/');
    await page.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
    await page.evaluate(()=>openSalesManager());
    const open=async id=>{
      await page.evaluate(id=>{_spProds=[{id:7,name:'Fixture A',attributes:{}},{id:8,name:'Fixture B',attributes:{}}];spProduct(id);},id);
      await page.locator('#s-salesprod.show input[type=file]').waitFor();
    };
    const upload=async()=>{
      await page.locator('#s-salesprod input[type=file]').setInputFiles({name:'fixture.png',mimeType:'image/png',buffer:Buffer.from('synthetic')});
    };
    const next=async()=>{
      for(let t=0;t<200&&!pending.length;t++)await new Promise(r=>setTimeout(r,10));
      assert.ok(pending.length);return pending.shift();
    };
    await open(7);
    const status=page.locator('#pc_ph_st');
    await upload();
    let reply=await next();
    await page.evaluate(()=>{void spPhotoUp(7,document.querySelector('#s-salesprod input[type=file]'));});
    assert.equal(sent.length,1);
    await reply(200,{ok:false});
    await status.getByText('Фото не подтверждено',{exact:false}).waitFor();
    await upload();reply=await next();
    const authBefore=authReads;await reply(401,{error:'fixture'});
    await status.getByText('Вход истёк',{exact:false}).waitFor();
    assert.equal(authReads,authBefore);
    await upload();reply=await next();await reply(200,{ok:true});
    await status.getByText('Фото загружено',{exact:false}).waitFor();
    assert.equal(await page.evaluate(()=>window.photoUrls),0);
    await upload();reply=await next();
    await open(8);
    await reply(200,{ok:true});
    await page.waitForTimeout(100);
    assert.equal(await status.textContent(),'');
    assert.equal(await page.evaluate(()=>window.photoUrls),0);
    await upload();reply=await next();
    await page.evaluate(()=>{tg.initData='changed-fixture-proof';});
    await reply(200,{ok:true});
    await page.waitForTimeout(100);
    assert.doesNotMatch(await status.textContent(),/Фото загружено/);
    const previous=sent.length;
    await page.evaluate(()=>{void spPhotoUp(8,document.querySelector('#s-salesprod input[type=file]'));});
    await page.waitForTimeout(100);
    assert.equal(sent.length,previous);
    assert.equal(await page.evaluate(()=>window.photoUrls),0);
    assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
    console.log('verified photo receipt and retired form at '+width+'px');
    await page.close();
  }
}finally{await browser?.close();fs.rmSync(out,{recursive:true,force:true});}
