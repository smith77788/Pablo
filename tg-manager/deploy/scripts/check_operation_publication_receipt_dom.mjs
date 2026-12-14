// Production-lazy build; all operation data synthetic, no external writes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const out=fs.mkdtempSync(path.join(os.tmpdir(),'op-publication-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    process.env.OP_PUBLICATION_SOURCE || 'mini_app',out]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  const logs=[
    {step_num:1,target:'Тестовый А',status:'ok',message:'Синтетическая запись',
      publication:{state:'unconfirmed',channel_id:'9007199254741007',target_id:null,
        label:'Публичный адрес не подтверждён'}},
    {step_num:1,target:'Тестовый Б',status:'ok',message:'Синтетическая запись',
      publication:{state:'unknown',channel_id:'902',target_id:'182',
        label:'Нет данных о публичном адресе'}},
    {step_num:2,target:'Историческая запись',status:'ok',message:'',
      publication:{state:'missing_receipt',channel_id:null,target_id:null,
        label:'Нет чека создания и данных о публичном адресе'}},
  ];
  for(const width of [320,390]){
    const p=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    p.setDefaultTimeout(4500);
    const writes=[],errors=[];
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async r=>{
      const req=r.request(),u=new URL(req.url()),name=u.pathname;
      if(u.hostname!=='fixture.test')return r.abort();
      if(name.endsWith('/telegram-web-app.js'))return r.fulfill({body:''});
      if(name==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture'}});
      if(name.startsWith('/api/')){
        if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(name))writes.push(name);
        if(name.endsWith('/operation/91/log'))return r.fulfill({json:{logs,total:3,counts:{ok:3}}});
        if(name.endsWith('/operation/91'))return r.fulfill({json:{id:91,op_type:'global_presence_channel',label:'Синтетическая операция',status:'done'}});
        return r.fulfill({json:{items:[],operations:[],ok:true}});
      }
      const file=path.resolve(out,name.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(out+path.sep)||!fs.existsSync(file))return r.fulfill({status:404});
      return r.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await p.addInitScript(()=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      localStorage.setItem('infragram_session_token','fixture');
      const noop=()=>{};
      const webApp={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:webApp}),set:noop});
    });
    await p.goto('http://fixture.test/miniapp/');
    await p.evaluate(()=>openOpDetail(91));
    await p.getByRole('tab',{name:'Цели',exact:true}).click();
    const list=p.locator('#oplogList');
    await list.getByText('Публичный адрес не подтверждён',{exact:true}).waitFor();
    await list.getByText('Нет данных о публичном адресе',{exact:true}).waitFor();
    await p.locator('#oplogChips').getByText('Результат записан 3',{exact:true}).waitFor();
    await list.getByRole('button',{name:/Тестовый Б/}).click();
    const dialog=p.getByRole('dialog');
    await dialog.getByText('Нет данных о публичном адресе',{exact:true}).waitFor();
    assert.match(await dialog.innerText(),/цель #182/);
    await dialog.getByRole('button',{name:'Предыдущая'}).click();
    assert.match(await dialog.innerText(),/ресурс #9007199254741007/);
    await dialog.getByRole('button',{name:'Закрыть'}).click();
    await list.getByRole('button',{name:/Историческая запись/}).click();
    await dialog.getByText('Нет чека создания и данных о публичном адресе',{exact:true}).waitFor();
    assert.doesNotMatch(await dialog.innerText(),/ресурс #|цель #/);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    assert.deepEqual(writes,[]);
    console.log(width,'publication display and exact target; no writes');
    await p.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(out,{recursive:true,force:true});
}
