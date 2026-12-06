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
const detail='Первая строка\n'+'длинный текст '.repeat(180)+'<img src=x onerror=alert(1)> КОНЕЦ';
const contact='10000000-0000-4000-8000-000000000001', root='/api/miniapp/uch/contacts/'+contact;
try {
 for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const height=width===320?460:850;
  const page=await browser.newPage({viewport:{width,height},hasTouch:width<600,isMobile:width<600,serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const writes=[],errors=[];
  let release, block=false, rejectedNative=0, nativeFallback=0;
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
        if(block) await new Promise(resolve=>{release=resolve;});
        return route.fulfill({json:{rollback_revision:revision,changes:[{label:'имя',from:current,to:'Архивное имя'},
        {label:'заметки',from:detail,to:''},{label:'теги',from:[],to:['ключ, слово','отдельный']}]}});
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
  page.on('dialog',async d=>{nativeFallback++;await d.dismiss();});
  await page.exposeFunction('tooLongForTelegram',()=>{rejectedNative++;});
  await page.addInitScript(theme=>{
    if(window.top!==window.self)return;
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,showConfirm:(m)=>{if(m.length>256){window.tooLongForTelegram();throw Error('WebAppPopupParamInvalid');}},BackButton:{show:noop,hide:noop,onClick:fn=>{window.telegramBack=fn;}},HapticFeedback:{impactOccurred:noop}}}});
    localStorage.setItem('infragram_session_token','stub');
  },theme);
  await page.goto('http://fixture.test/miniapp/');
  await page.evaluate(id=>openContactVersions(id),contact);
  const roll=page.getByRole('button',{name:'Откат',exact:true});
  // Baseline reproduces the official native popup limit, without connecting to Telegram.
  if(process.env.OLD_CLIENT){
    await roll.click();
    await page.waitForFunction(()=>typeof window.telegramBack==='function');
    for(let i=0;i<30&&!nativeFallback;i++) await new Promise(r=>setTimeout(r,50));
    assert.equal(rejectedNative,1);
    assert.equal(nativeFallback,1);
    assert.deepEqual(writes,[]);
    console.log(width,theme,'Telegram rejects the old preview; it falls back to a browser prompt');
    await page.close();
    continue;
  }
  assert.deepEqual(await page.locator('.ff-control').evaluateAll(fields=>{
    const expected='width:100%;padding:10px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:14px';
    const props='width padding borderRadius borderTopWidth borderTopStyle borderTopColor backgroundColor color fontSize resize marginTop boxSizing'.split(' ');
    return fields.flatMap(field=>{
      const before=props.map(p=>getComputedStyle(field)[p]);
      const extra=field.getAttribute('style');
      field.style.cssText=expected+(field.tagName==='TEXTAREA'?';resize:vertical':field.classList.contains('ff-gap')?';margin-top:4px':'')+';'+(extra||'');
      const after=props.map(p=>getComputedStyle(field)[p]);
      if(extra) field.setAttribute('style',extra);
      else field.removeAttribute('style');
      return before.some((v,i)=>v!==after[i])?[[field.id,props.filter((p,i)=>before[i]!==after[i]).map(p=>[p,before[props.indexOf(p)],after[props.indexOf(p)]])]]:[];
    });
  }),[]);
  const view=page.getByRole('dialog',{name:'Восстановить v1?'});
  const cancel=view.getByRole('button',{name:'Отмена'});
  const confirm=view.getByRole('button',{name:'Восстановить',exact:true});
  const changes=view.getByRole('region',{name:'Изменения'});
  block=true;
  await roll.dblclick();
  await page.waitForFunction(()=>typeof window.telegramBack==='function');
  assert.equal(previewReads,1);
  block=false;
  release();
  await view.waitFor();
  assert.equal(await view.getByText('3 поля изменятся.',{exact:false}).count(),1);
  assert.equal(await cancel.evaluate(e=>e===document.activeElement),true);
  assert.equal(await changes.locator('dd').nth(2).textContent(),detail);
  assert.equal(await changes.locator('img').count(),0);
  assert.match(await changes.locator('dd').last().textContent(),/"ключ, слово",/);
  const geometry=await changes.evaluate(e=>({h:e.clientHeight,scroll:e.scrollHeight,width:e.clientWidth,content:e.scrollWidth}));
  assert.ok(geometry.scroll>geometry.h);
  assert.ok(geometry.content<=geometry.width);
  if(process.env.PREVIEW_CAPTURE) await page.screenshot({path:process.env.PREVIEW_CAPTURE+'-'+width+'.png'});
  await changes.evaluate(e=>{e.scrollTop=e.scrollHeight;});
  assert.ok(await changes.evaluate(e=>e.scrollTop>0));
  const rect=await confirm.boundingBox();
  assert.ok(rect.height>=44&&rect.y+rect.height<=height);
  assert.deepEqual(writes,[]);
  await page.evaluate(()=>window.telegramBack());
  await view.waitFor({state:'detached'});
  assert.equal(await roll.evaluate(e=>e===document.activeElement),true);
  await roll.click();
  await cancel.press('Escape');
  await view.waitFor({state:'detached'});
  assert.deepEqual(writes,[]);
  await roll.click();
  await view.getByText('Текущая запись',{exact:true}).waitFor();
  await confirm.click();
  await page.getByText('Карточку уже изменили.',{exact:false}).waitFor();
  assert.deepEqual(writes,['"initial"']);
  assert.equal(await roll.isVisible(),true);
  assert.equal(current,'Правка из другого окна');
  await roll.click();
  await view.getByText('Правка из другого окна',{exact:true}).waitFor();
  await confirm.click();
  await page.getByText('Контакт восстановлен до v1',{exact:false}).waitFor();
  assert.deepEqual(writes,['"initial"','"fresh"']);
  assert.equal(previewReads,4);
  assert.equal(current,'Архивное имя');
  assert.equal(rejectedNative+nativeFallback,0);
  assert.deepEqual(errors,[]);
  console.log(width,theme,detail.length,'characters shown; close with Telegram Back or Escape; stale preview blocked');
  await page.close();
 }
}finally{
 await browser.close();
 fs.rmSync(output,{recursive:true,force:true});
}
