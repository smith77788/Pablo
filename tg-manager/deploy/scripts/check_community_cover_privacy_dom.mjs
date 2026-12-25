import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'cover-privacy-'));
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',temp]);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
for(const width of [320,390]) test(width+'px: private cover unavailable; existing cover remains',async t=>{
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(8000);
  const writes=[],errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  const body='![](https://fixture.invalid/media/u/test)\n\nSynthetic private text';
  const draft={id:9,status:'draft',status_label:'Черновик',title:'Fixture',body,section_key:'',kind_label:'Пост'};
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'offline-owner',user_id:1}});
    if(route==='/api/miniapp/cb/community/42/ai') return r.fulfill({json:{
      settings:{cover_images:true,post_style:'rich',autonomy:'review',focus_topics:[],signature_on:true},autonomy:{review:'С проверкой'},post_styles:{rich:'Журнальный'},drafts:[draft],sources:[]}});
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))writes.push([route,req.method(),req.postDataJSON()]);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[],total:0}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(width=>{
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
      HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.__appBooted===true);
  await p.evaluate(()=>openCommunityBuilder());
  await p.evaluate(async d=>{
    CB.com={id:42,status:'deployed',title:'Fixture',config:{group:{title:'Fixture'},sections:[]}};
    CB.cfg=CB.com.config; _cbScreen('s-cbc'); push('s-cbc');
    _cbBody('s-cbc').innerHTML='<div id="cb-pane"></div>';
    _cbPane(_cbDraftCard(d));
  },draft);
  assert.equal(await p.locator('#cbd-b-9').inputValue(),body);
  assert.equal(await p.getByRole('button',{name:'Обложка недоступна',exact:false}).isDisabled(),true);
  assert.equal(await p.evaluate(()=>typeof cbDraftCover),'undefined');
  assert.deepEqual(writes,[]);
  assert.equal(await p.locator('#cbd-b-9').inputValue(),body);
  await p.evaluate(()=>cbPaneAutomation());
  assert.equal(await p.locator('#cba-cover').isDisabled(),true);
  assert.ok(await p.getByText('ИИ-обложки ждут локальную модель',{exact:false}).isVisible());
  await p.evaluate(()=>cbAiSettingsSave());
  assert.equal(writes.length,1);
  assert.equal(writes[0][0],'/api/miniapp/cb/community/42/ai/settings');
  assert.equal(writes[0][1],'PUT');
  assert.equal(Object.hasOwn(writes[0][2],'cover_images'),false);
  assert.deepEqual(errors,[]);
});
