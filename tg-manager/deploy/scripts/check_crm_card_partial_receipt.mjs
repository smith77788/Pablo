// Production-lazy CRM client, synthetic clipboard/network and no Telegram intents.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root=fileURLToPath(new URL('../../', import.meta.url));
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-card-receipt-'));
const A='12345678-1234-4234-8234-123456789abc', B='22345678-1234-4234-8234-123456789abc';
const contacts=[{id:A,first_name:'Карточка А',username:'fixture_a'},
  {id:B,first_name:'Карточка Б',username:'fixture_b'}];
const crm='/api/miniapp/uch/contacts/';

let phase='partial', reads=0, release;
const server=http.createServer(async (req,res)=>{
  const u=new URL(req.url,'http://local');
  if(u.pathname.startsWith('/api/')) {
    let body={ok:true,items:[],rows:[],stats:{}};
    if(u.pathname==='/api/miniapp/auth') body={token:'stub-a'};
    if(u.pathname==='/api/miniapp/crm/contacts') body={contacts,total:2};
    for(const c of contacts) {
      if(u.pathname===crm+c.id) body={contact:c};
      if(u.pathname===crm+c.id+'/crm'){
        assert.equal(req.method,'GET');
        reads++;
        const snapshot=phase;
        if(snapshot==='late') await new Promise(resolve=>release=resolve);
        body={crm:{stage:'lead'},activity:[],history:[],promises:[{id:1,status:'open',who_label:'Мы',text:'Проверочное обещание'}],wishes:[],
          unavailable_sections:snapshot==='healthy'?[]:snapshot==='malformed'?['SYNTHETIC_PRIVATE_FIELD']:['history','wishes']};
      }
    }
    res.writeHead(200,{'Content-Type':'application/json'});return res.end(JSON.stringify(body));
  }
  const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) {res.writeHead(404);return res.end();}
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
  res.end(fs.readFileSync(file));
});
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of [320,390]){
    phase='partial';reads=0;release=null;
    const page=await browser.newPage({viewport:{width,height:850},isMobile:true,hasTouch:true});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(7000);
    await page.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.hostname!=='127.0.0.1') return r.abort();
      if(u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if(u.pathname.includes('/crm')&&r.request().method()!=='GET') throw Error('unexpected write');
      return r.continue();
    });
    await page.addInitScript(()=>{
      if(window!==window.top)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.evaluate(()=>openCRM());
    await page.getByRole('button',{name:/Карточка А/}).click();
    const box=page.locator('#crmClientDeal');
    await box.getByText('Проверочное обещание',{exact:false}).waitFor();
    if(process.env.CRM_RECEIPT_BASELINE){
      assert.equal(await box.getByText('Касаний пока нет.',{exact:true}).count(),1);
      assert.equal(await box.getByText(/Часть карточки недоступна/).count(),0);
      console.log(width,'RED false empty, no partial receipt');
    }else{
      await box.getByText(/Часть карточки недоступна/).waitFor();
      assert.equal(await box.getByText('Касаний пока нет.',{exact:true}).count(),0);
      await box.getByText(/История не подтверждена/).waitFor();
      const retry=box.getByRole('button',{name:'Обновить данные',exact:true});
      phase='late';
      await retry.tap();
      for(let i=0;i<80&&!release;i++)await new Promise(r=>setTimeout(r,50));
      assert.ok(release);
      phase='healthy';
      await retry.tap();
      await box.getByText('Касаний пока нет.',{exact:true}).waitFor();
      assert.equal(await box.getByText(/Часть карточки недоступна/).count(),0);
      release();await page.waitForTimeout(200);
      assert.equal(await box.getByText(/Часть карточки недоступна/).count(),0);
      await box.getByText('Проверочное обещание',{exact:false}).waitFor();
      phase='malformed';
      await page.evaluate(()=>crmAct('deal',crmClient));
      await box.getByText(/Часть карточки недоступна: полнота данных/).waitFor();
      assert.equal((await box.textContent()).includes('SYNTHETIC_PRIVATE_FIELD'),false);
      assert.equal(await box.getByText('Касаний пока нет.',{exact:true}).count(),0);
      console.log(width,'GREEN partial retained, retry, stale response and malformed receipt');
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  server.close();
  fs.rmSync(dir,{recursive:true,force:true});
}
