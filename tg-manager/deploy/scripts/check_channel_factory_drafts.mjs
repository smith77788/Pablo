import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'channel-factory-draft-'));
const baseline=process.env.CF_BASELINE==='1';
execFileSync('python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
const draft={cfTitle:'Чистый канал',cfAbout:'Первая строка\nВторая строка 🚀',cfCount:'3',cfNameMode:'none',
 cfUname:'example_{{INDEX:02}}',cfExactUname:true,cfFirstPost:'Черновик первого поста',cfPinFirst:false};
const empty={cfTitle:'',cfAbout:'',cfCount:'1',cfNameMode:'keywords',cfUname:'',cfExactUname:false,cfFirstPost:'',cfPinFirst:true};

try {
 for(const [width,colorScheme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:'block'});
  page.setDefaultTimeout(8500);
  const writes=[],errors=[];
  let waitPreview, releasePreview, gotLazy, unblockLazy;
  const lazyWire=new Promise(r=>{gotLazy=r;});
  const lazyPause=new Promise(r=>{unblockLazy=r;});
  const onWire=new Promise(r=>{waitPreview=r});
  const delayed=new Promise(r=>{releasePreview=r});
  page.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='factory.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p==='/api/miniapp/accounts')return route.fulfill({json:{accounts:[
      {id:7,first_name:'Разрешённый аккаунт',is_active:true,has_session:true},
      {id:8,first_name:'Без сессии',is_active:true,has_session:false}]}});
    if(p==='/api/miniapp/channel_factory/recent')return route.fulfill({json:{items:[{title:'Созданный ресурс',type:'channel',channel_id:-1001234567890}]}});
    if(p==='/api/miniapp/factory/name_preview'){
      waitPreview(); await delayed;
      return route.fulfill({json:{items:[{title:'Устаревший ответ'}]}});
    }
    if(p==='/api/miniapp/url_ticket'||p==='/api/miniapp/organism/pending_open')
      return route.fulfill({json:{ok:true}});
    if(p.startsWith('/api/')){
      if(req.method()!=='GET'){writes.push(p);return route.abort();}
      return route.fulfill({json:{ok:true}});
    }
    if(!baseline && width===320 && p.endsWith('/channel_factory_draft.js')){
      gotLazy(); await lazyPause;
    }
    const leaf=p.replace(/^\/miniapp\//,'')||'index.html', file=path.resolve(output,leaf);
    const candidate=fs.existsSync(file)?file:path.resolve('mini_app',leaf);
    if(!fs.existsSync(candidate)||!fs.statSync(candidate).isFile())return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(_m,cb)=>{window.confirmClear=cb},BackButton:{show:noop,hide:noop,onClick:cb=>{window.fixtureBack=cb}},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },colorScheme);
  await page.goto('http://factory.test/miniapp/');
  await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await page.evaluate(()=>openFactoryStudio());
  await page.getByRole('button',{name:'Открыть настройки канала'}).click();
  if(!baseline && width===320){
    await lazyWire;
    await page.evaluate(()=>window.fixtureBack());
    const reply=page.waitForResponse(r=>r.url().endsWith('/channel_factory_draft.js'));
    unblockLazy(); await reply;
    await page.waitForTimeout(120);
    assert.equal(await page.locator('#s-chanfactory.show').count(),0);
    await page.evaluate(()=>openFactoryStudio());
    await page.getByRole('button',{name:'Открыть настройки канала'}).click();
  }
  const root=page.locator('#s-chanfactory');
  const text=()=>page.evaluate(keys=>Object.fromEntries(keys.map(id=>{
    const f=document.getElementById(id);
    return [id,f.type==='checkbox'?f.checked:f.value];
  })),Object.keys(draft));
  async function fill(values){
    for(const [id,v] of Object.entries(values)){
      const el=root.locator('#'+id);
      const collapsed=el.locator('xpath=ancestor::details[not(@open)][1]/summary');
      if(await collapsed.count()) await collapsed.click();
      if(typeof v==='boolean')await el.setChecked(v);
      else if(id==='cfNameMode')await el.selectOption(v);
      else await el.fill(v);
    }
  }
  await root.getByText('Созданный ресурс',{exact:true}).waitFor();
  await fill(draft);
  await root.getByText('Разрешённый аккаунт',{exact:true}).click();
  assert.deepEqual(await text(),draft);
  await page.evaluate(()=>window.fixtureBack());
  await page.evaluate(()=>openChannelFactory(false));
  if(baseline){
    const old=await text();
    assert.equal(old.cfTitle,'');
    assert.equal(old.cfAbout,'');
    await root.locator('#cfIsGroup').check();
    assert.equal((await text()).cfUname,draft.cfUname);
    console.log(width,colorScheme,'2 поля потеряны при возврате; шаблон @ ошибочно перенесён в чат');
    await page.close();
    continue;
  }
  assert.deepEqual(await text(),draft);
  assert.equal(await root.locator('#cfAccts input:checked').count(),0);
  await root.getByText('Черновик восстановлен.',{exact:false}).waitFor();
  if(process.env.CF_SHOTS)await page.screenshot({path:process.env.CF_SHOTS+'-'+width+'.png'});
  await root.getByRole('button',{name:'Предпросмотр имён и @'}).click();
  await onWire;
  await root.locator('#cfIsGroup').check();
  assert.deepEqual(await text(),empty);
  const group={...empty,cfTitle:'Отдельный чат',cfAbout:'Описание чата',cfUname:'chat_own'};
  await fill(group);
  await root.getByRole('tab',{name:'Каналы',exact:false}).click();
  assert.deepEqual(await text(),draft);
  const response=page.waitForResponse(r=>r.url().includes('/factory/name_preview'));
  releasePreview(); await response;
  await page.waitForTimeout(80);
  assert.equal(await root.getByText('Устаревший ответ',{exact:true}).count(),0);
  await root.getByText('Разрешённый аккаунт',{exact:true}).click();
  await root.locator('button[onclick="submitChannelFactory()"]').evaluate(e=>e.click());
  await page.waitForFunction(()=>typeof window.confirmClear==='function');
  await root.getByRole('tab',{name:'Группы',exact:false}).click();
  await root.getByRole('tab',{name:'Каналы',exact:false}).click();
  await root.getByText('Разрешённый аккаунт',{exact:true}).click();
  await page.evaluate(()=>{window.confirmClear(true);window.confirmClear=null;});
  await root.getByText('Настройки изменились. Подтвердите заново.',{exact:true}).waitFor();
  assert.deepEqual(writes,[]);
  const reset=root.getByRole('button',{name:'Очистить черновик'});
  await reset.click();
  await page.waitForFunction(()=>typeof window.confirmClear==='function');
  await page.evaluate(()=>{window.confirmClear(false);window.confirmClear=null;});
  assert.deepEqual(await text(),draft);
  await reset.click();
  await page.waitForFunction(()=>typeof window.confirmClear==='function');
  await page.evaluate(()=>window.confirmClear(true));
  await root.getByText('Черновик очищен.',{exact:true}).waitFor();
  assert.deepEqual(await text(),empty);
  await root.getByRole('tab',{name:'Группы',exact:false}).click();
  assert.deepEqual(await text(),group);
  assert.equal(await root.locator('#cfAccts input:checked').count(),0);
  assert.equal(await root.evaluate(e=>e.scrollWidth<=e.clientWidth+1),true);
  assert.equal(await page.evaluate(()=>Object.values(localStorage).some(v=>v.includes('Чистый канал')||v.includes('Отдельный чат'))),false);
  assert.equal(await page.evaluate(()=>Object.values(sessionStorage).some(v=>v.includes('Чистый канал')||v.includes('Отдельный чат'))),false);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  console.log(width,colorScheme,'8 полей восстановлены; типы изолированы; старый ответ отброшен; 0 записей');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
