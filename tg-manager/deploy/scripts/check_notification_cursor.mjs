// Signed HTTP is tested separately against Postgres. This exercises real Mini App UI.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'notification-cursor-'));
execFileSync(process.env.PYTHON||'python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
const high=9007199254740993n, dated='2026-12-05T06:00:00+00:00';
const event=(id,title)=>({id:Number(id),id_text:String(id),title,body:'Детали события',created_at:dated,kind:'Операции',icon:'⚙️',unread:true});
try {
 for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const gets=[],writes=[],errors=[],accountReads=[];
  let appended=false,read=false;
  page.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p==='/api/miniapp/notifications'){
      const before=u.searchParams.get('before');
      gets.push([before,u.searchParams.get('offset'),u.searchParams.get('unread')]);
      let rows=[{...event(high,'Первое'),link:{fn:'openAccountSessions',arg:String(high)}},event(high-1n,'Второе')];
      if(read)rows[0].unread=false;
      if(before || u.searchParams.has('offset')){
        // Simulate another device reading and a new event arriving while
        // scrolling. The obsolete mutable offset skipped the older third row.
        if(before)assert.equal(before,dated+','+(high-1n));
        rows=before?[event(high-2n,'Третье'),event(high-3n,'Четвертое')]:[event(high-3n,'Четвертое')];
        appended=true;
      } else if(appended) rows.unshift(event(high+1n,'Появилось новое'));
      return route.fulfill({json:{items:rows,kinds:[{key:'notify_ops',label:'Операции'}],
        unread:read?3:4,page:{has_more:!appended,next_cursor:appended?null:dated+','+(high-1n)}}});
    }
    if(p==='/api/miniapp/notifications/read'){
      writes.push(req.postDataJSON());
      read=true;
      return route.fulfill({json:{ok:true,unread:3}});
    }
    if(p.startsWith('/api/miniapp/account/')&&p.endsWith('/sessions')){
      accountReads.push([req.method(),p]);
      return route.fulfill({json:{ok:true,sessions:[],can_close:false}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
    const candidate=fs.existsSync(file)?file:path.resolve('mini_app',p.replace(/^\/miniapp\//,''));
    if(!fs.existsSync(candidate)||!fs.statSync(candidate).isFile())return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(()=>openNotificationsFeed());
  const list=page.locator('#nfList');
  await list.getByText('Первое',{exact:false}).waitFor();
  // Two adjacent bigint IDs land on separate rows and the exact one is marked.
  await page.locator('#nf-summary-'+high).click();
  await page.waitForFunction(()=>{const row=document.querySelector('#nfList details[open] summary');return !!row&&!row.querySelector('.nf-dot');});
  assert.deepEqual(writes,[{ids:[String(high)]}]);
  await page.getByRole('button',{name:'Загрузить ещё'}).click();
  await list.getByText('Третье',{exact:false}).waitFor();
  assert.deepEqual(gets[1],[dated+','+(high-1n),null,null]);
  assert.equal(await list.locator('details').count(),4);
  assert.equal(await list.locator('details[open]').count(),1);
  assert.equal(await list.locator('summary').first().evaluate(e=>getComputedStyle(e,'::before').content),'none');
  const refresh=page.getByRole('button',{name:'Обновить уведомления'});
  assert.equal(await refresh.evaluate(e=>e.offsetWidth>=44 && e.offsetHeight>=44),true);
  assert.equal(await page.locator('#nfChips').evaluate(e=>e.scrollWidth<=e.clientWidth+1),true);
  await refresh.click();
  await list.getByText('Появилось новое',{exact:false}).waitFor();
  assert.deepEqual(gets[2],[null,null,null]);
  const row=page.locator('#nf-'+high);
  if (!await row.evaluate(el=>el.open)) await row.locator('summary').click();
  await row.getByRole('button',{name:/Проверить сеансы/}).click();
  await page.locator('#s-accsessions.show').getByText('Чужих сеансов нет',{exact:true}).waitFor();
  assert.deepEqual(accountReads,[['GET','/api/miniapp/account/'+high+'/sessions']]);
  assert.deepEqual(errors,[]);
  console.log(width,theme,'older page complete, expanded original preserved, exact bigint acknowledged');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
