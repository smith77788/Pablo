// Fixture contact only. Exercise the Mini App's version history and stale preview.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const output=fs.mkdtempSync(path.join(os.tmpdir(),'contact-rollback-ui-'));
execFileSync('python',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',output]);
const browser=await (await chromiumOf()).launch(LAUNCH);
const contact='10000000-0000-4000-8000-000000000001', root='/api/miniapp/uch/contacts/'+contact;
try {
 for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const writes=[],errors=[];
  let revision='"initial"', current='Текущая запись', previewReads=0;
  page.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.test')return route.abort();
    if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
    if(p===root+'/versions')return route.fulfill({json:{versions:[{version_num:1,changed_by:'user',change_summary:'Карточка'}]}});
    if(p===root+'/rollback/1'){
      if(req.method()==='GET'){
        previewReads++;
        return route.fulfill({json:{rollback_revision:revision,changes:[{label:'имя',from:current,to:'Архивное имя'}]}});
      }
      writes.push(req.headers()['if-match']);
      if(writes.length===1){revision='"fresh"';current='Правка из другого окна';}
      if(writes.at(-1)!==revision)return route.fulfill({status:412,json:{error:'Карточку уже изменили. Нажмите «Откат» заново, чтобы проверить новые изменения.'}});
      current='Архивное имя';
      return route.fulfill({json:{ok:true}});
    }
    if(p===root)return route.fulfill({json:{contact:{id:contact,first_name:current,phones:[],emails:[]}}});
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
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(m,cb)=>{window.preview=m;cb(window.allowRestore===true);},BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(id=>openContactVersions(id),contact);
  const roll=page.getByRole('button',{name:'Откат',exact:true});
  await roll.click();
  await page.waitForFunction(()=>window.preview?.includes('Текущая запись'));
  assert.deepEqual(writes,[]);
  await page.evaluate(()=>{window.allowRestore=true;});
  await roll.click();
  await page.getByText('Карточку уже изменили.',{exact:false}).waitFor();
  assert.deepEqual(writes,['"initial"']);
  assert.equal(await roll.isVisible(),true);
  assert.equal(current,'Правка из другого окна');
  await roll.click();
  await page.waitForFunction(()=>window.preview?.includes('Правка из другого окна'));
  await page.getByText('Контакт восстановлен до v1',{exact:false}).waitFor();
  assert.deepEqual(writes,['"initial"','"fresh"']);
  assert.equal(previewReads,3);
  assert.equal(current,'Архивное имя');
  assert.deepEqual(errors,[]);
  console.log(width,theme,'stale preview blocked; new preview displayed before committing');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
