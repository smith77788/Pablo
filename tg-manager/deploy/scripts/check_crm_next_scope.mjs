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
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'crm-next-scope-'));
const A='12345678-1234-4234-8234-123456789abc', B='22345678-1234-4234-8234-123456789abc';
const contacts=[{id:A,first_name:'Карточка А',username:'fixture_a'},
  {id:B,first_name:'Карточка Б',username:'fixture_b'}];
const crm='/api/miniapp/uch/contacts/';
const learns=[];
const server=http.createServer(async (req,res)=>{
  const u=new URL(req.url,'http://local');
  if(u.pathname.startsWith('/api/')) {
    let body={ok:true,items:[],rows:[],stats:{}};
    if(u.pathname==='/api/miniapp/auth') body={token:'stub-a'};
    if(u.pathname==='/api/fixture-headers') body={type:req.headers['content-type'],proof:req.headers.authorization};
    if(u.pathname==='/api/miniapp/crm/contacts') body={contacts,total:2};
    for(const [i,c] of contacts.entries()) {
      if(u.pathname===crm+c.id) body={contact:c};
      if(u.pathname===crm+c.id+'/crm') body={crm:{stage:'lead'},activity:[]};
      if(u.pathname===crm+c.id+'/crm/next-step')
        body={by:'model',action:'Проверочный шаг',situation:'fixture-'+i,message:'Синтетический текст '+i};
      if(u.pathname===crm+c.id+'/crm/next-step/used') {
        let raw=''; for await(const chunk of req) raw+=chunk;
        learns.push({id:c.id,body:JSON.parse(raw),proof:req.headers.authorization});
      }
    }
    res.writeHead(200,{'Content-Type':'application/json'}); return res.end(JSON.stringify(body));
  }
  const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if(!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) {
    res.writeHead(404); return res.end();
  }
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':
    file.endsWith('.css')?'text/css':'text/html'}); res.end(fs.readFileSync(file));
});
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(*sys.argv[1:])',
    path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const width of (process.env.WIDTHS||'320,390,1280').split(',').map(Number)) {
    for(const scenario of (process.env.CASES||'replace,back,proof,copy,denied,healthy').split(',')) {
      const page=await browser.newPage({viewport:{width,height:850},isMobile:width<600});
      page.setDefaultTimeout(6000);
      try {
        const errors=[]; page.on('pageerror',e=>errors.push(e.message));
        await page.route('**/*',r=>{
          const u=new URL(r.request().url());
          if(u.hostname!=='127.0.0.1') return r.abort();
          if(u.pathname.endsWith('/telegram-web-app.js'))
            return r.fulfill({contentType:'application/javascript',body:''});
          return r.continue();
        });
        await page.addInitScript(()=>{
          if(window!==window.top) return;
          window.__lzNoIdle=true;
          window.links=[]; window.clipboardCalls=[]; window.fallbackCopies=0;
          document.execCommand=()=>{window.fallbackCopies++;return false;};
          const noop=()=>{};
          const wa={ initData:'stub-a',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},
            colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
            isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
            setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
            openTelegramLink:u=>window.links.push(u),
            HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
          Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
          Object.defineProperty(navigator,'clipboard',{value:{writeText(value) {
            window.clipboardCalls.push(value);
            return new Promise((ok,no)=>{window.releaseClipboard=ok;window.rejectClipboard=no;});
          }}});
          localStorage.setItem('infragram_session_token','stub-a');
        });
        await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
        await page.evaluate(()=>openCRM());
        if (width===320 && scenario==='healthy') {
          const checked=await page.evaluate(async()=>{
            const form=new FormData(); form.set('synthetic','ok');
            const multipart=await api('/api/fixture-headers',{method:'POST',body:form});
            const plain=await api('/api/fixture-headers',{method:'POST',body:'{}'});
            const custom=await api('/api/fixture-headers',{method:'POST',headers:{'Content-Type':'text/plain'},body:'{}'});
            const make=(value,status,type)=>new Response(value,{status,headers:{'Content-Type':type}});
            const boot=await Promise.all([
              _serverBooting(make('{"starting":true}',503,'application/json')),
              _serverBooting(make('null',503,'application/json')),
              _serverBooting(make('starting: previous version',200,'text/plain')),
              _serverBooting(make('unavailable',503,'text/plain')),
            ]);
            return {multipart,plain,custom,boot,timeout:await _readRetryDelay(null,Error('Сервер не отвечает'),0)};
          });
          assert.match(checked.multipart.type,/^multipart\/form-data; boundary=/);
          assert.equal(checked.multipart.proof,'Bearer stub-a');
          assert.deepEqual(checked.plain,{type:'application/json',proof:'Bearer stub-a'});
          assert.deepEqual(checked.custom,{type:'text/plain',proof:'Bearer stub-a'});
          assert.deepEqual(checked.boot,[true,false,true,false]);
          assert.equal(checked.timeout,null);
        }
        await page.getByRole('button',{name:/Карточка А/}).click();
        const box=page.locator('#crmNextStep');
        await box.getByRole('button',{name:/Что сделать дальше/}).click();
        const go=box.getByRole('button',{name:scenario==='copy'?'Скопировать':'Открыть чат'});
        await go.waitFor();
        await page.evaluate(()=>{
          const entry=window.crmAct;
          window.crmAct=(op,...args)=>{
            const p=entry(op,...args);
            if(op==='nextCopy'||op==='nextChat') window.completedCopy=Promise.resolve(p).then(()=>true);
            return p;
          };
        });
        const before=learns.length;
        const expectLearn=scenario==='healthy';
        const learned=expectLearn?page.waitForResponse(r=>r.url().endsWith('/crm/next-step/used')):null;
        await go.click();
        await page.waitForFunction(()=>window.clipboardCalls.length===1);
        if(scenario==='replace') {
          await page.evaluate(()=>back());
          await page.getByRole('button',{name:/Карточка Б/}).click();
          await box.getByRole('button',{name:/Что сделать дальше/}).click();
          await box.getByRole('button',{name:'Открыть чат'}).waitFor();
        } else if(scenario==='back'||scenario==='copy') {
          await page.evaluate(()=>back());
        } else if(scenario==='proof') {
          await page.evaluate(()=>{Telegram.WebApp.initData='stub-b';TK='stub-b';_deviceProof=_editorProof();_editorAuth();});
        }
        const denied=scenario==='denied'||scenario==='proof';
        await page.evaluate(doReject=>doReject?rejectClipboard(Error('fixture denied')):releaseClipboard(),denied);
        await page.evaluate(()=>completedCopy);
        if(learned) await learned;
        await page.waitForTimeout(150);
        assert.deepEqual(await page.evaluate(()=>links),
          expectLearn||scenario==='denied'?['https://t.me/fixture_a']:[],width+' '+scenario+' opened a mismatched chat');
        assert.equal(learns.length-before,expectLearn?1:0,width+' '+scenario+' wrote a mismatched template');
        if(expectLearn) assert.deepEqual(learns.at(-1),{
          id:A,body:{situation:'fixture-0',action:'Проверочный шаг',message:'Синтетический текст 0'},
          proof:'Bearer stub-a'});
        if(scenario==='proof') assert.equal(await page.evaluate(()=>fallbackCopies),0);
        assert.deepEqual(errors,[]);
        console.log('OK',width,scenario);
      } finally { await page.close(); }
    }
  }
} finally {
  await browser?.close();
  await new Promise(r=>server.close(r));
  fs.rmSync(dir,{recursive:true,force:true});
}
