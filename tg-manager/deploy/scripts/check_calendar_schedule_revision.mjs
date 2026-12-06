// Both schedule entries are fixtures. Intercept all requests; no Telegram writes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'calendar-schedule-revision-'));
execFileSync('python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
const old='"'+'1'.repeat(64)+'"', fresh='"'+'2'.repeat(64)+'"';
const at=new Date(Date.now()+2*864e5).toISOString();
try{
 for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const page=await browser.newPage({viewport:{width,height:780},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const errors=[], actions=[];
  let revision=old, text='Черновик из календаря', stopped=false;
  let release, sent;
  const hold=new Promise(r=>{release=r});
  const onWire=new Promise(r=>{sent=r});
  page.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='calendar.revision.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p==='/api/miniapp/planner'){
      return route.fulfill({json:{upcoming:[
        {kind:'broadcast',id:40,title:'План бота',when:at,text,editable:true,status:'pending',
          repeat_min:0,edit_revision:revision},
        {kind:'operation',id:41,title:'План операции',when:at,editable:true,status:'pending',
          repeat_min:stopped?0:360,edit_revision:stopped?fresh:old}],
        history:[],counts:{upcoming:2}}});
    }
    if(p==='/api/miniapp/planner/broadcast/40'||p==='/api/miniapp/planner/operation/41'){
      const header=req.headers()['if-match'], payload=req.postDataJSON();
      actions.push({path:p,header,payload});
      if(header!==(p.endsWith('/40')?revision:stopped?fresh:old))
        return route.fulfill({status:412,json:{error:'Расписание изменилось в другом окне. Скопируйте свои правки и откройте пункт заново.'}});
      if(p.endsWith('/40')){text=payload.text;sent();await hold;}
      return route.fulfill({json:{ok:true}});
    }
    if(p==='/api/miniapp/planner/operation/41/stop_repeat'){
      stopped=true;
      return route.fulfill({json:{ok:true}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const leaf=p.replace(/^\/miniapp\//,'')||'index.html', file=path.resolve(output,leaf);
    const candidate=fs.existsSync(file)?file:path.resolve('mini_app',leaf);
    if(!fs.existsSync(candidate)||!fs.statSync(candidate).isFile())return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(_m,cb)=>cb(true),BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://calendar.revision.test/miniapp/');
  await page.evaluate(()=>openPlanner());
  const planner=page.locator('#s-planner');
  await planner.getByText(/План бота/).waitFor();
  const edit=i=>page.evaluate(([k,id])=>plEdit(k,id),i);
  const save=()=>page.locator('#plBtn').evaluate(b=>b.click());
  await edit(['b',40]);
  const form=page.locator('#plMbg');
  await form.locator('#plText').fill('Правка из старой формы');
  revision=fresh;text='Новый текст на сервере';
  await save();
  await form.getByText('Расписание изменилось в другом окне.',{exact:false}).waitFor();
  assert.equal(await form.locator('#plText').inputValue(),'Правка из старой формы');
  assert.equal(text,'Новый текст на сервере');
  assert.equal(actions[0].header,old);
  await page.evaluate(async()=>{plClose();await plLoad();});
  await edit(['b',40]);
  assert.equal(await form.locator('#plText').inputValue(),'Новый текст на сервере');
  await form.locator('#plText').fill('Проверенная правка');
  await save();
  await onWire;
  await page.evaluate(()=>plClose());
  await edit(['o',41]);
  const response=page.waitForResponse(r=>r.url().endsWith('/planner/broadcast/40'));
  release(); await response;
  await page.waitForTimeout(100);
  assert.equal(await form.locator('#plRepeat').inputValue(),'360');
  assert.equal(await form.locator('#plRepeat').isVisible(),true);
  assert.equal(actions[1].header,fresh);
  stopped=true;
  await save();
  await form.getByText('Расписание изменилось в другом окне.',{exact:false}).waitFor();
  assert.equal(actions[2].header,old);
  assert.equal(actions.length,3);
  assert.equal(stopped,true);
  assert.deepEqual(errors,[]);
  console.log(width,theme,'старое условие блокируется, поля не теряются, новый редактор остаётся открытым');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
