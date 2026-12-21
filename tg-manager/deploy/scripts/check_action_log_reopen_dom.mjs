// Offline Chromium checks of the production-lazy build using controlled synthetic audit pages.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {runInNewContext} from 'node:vm';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'action-log-smoke-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});

for(const width of [320,390]) test(width+' verifies initial audit page twice and distinguishes an invalid page',async t=>{
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close()); p.setDefaultTimeout(6500);
  const calls=[]; let invalid=false;
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(route==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-owner'}});
    if(route==='/api/miniapp/audit'){
      calls.push([req.method(),u.searchParams.get('offset'),u.searchParams.get('limit'),req.headers().authorization]);
      return r.fulfill({json:{entries:[],page:{offset:invalid?50:0,limit:50,shown:0,total:0,has_more:false}}});
    }
    if(route==='/api/miniapp/team/members') return r.fulfill({json:{members:[],total:0}});
    if(route.startsWith('/api/')) return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[]}});
    if(!route.startsWith('/miniapp/')) return r.fulfill({status:404});
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript((width)=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:width===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },width);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);

  const empty=p.locator('#s-actionlog.show #alList').getByText('За неделю нет совпадений',{exact:true});
  const signedFirstPage=['GET','0','50','Bearer offline-owner'];
  for(let count=1;count<=2;count++){
    await p.evaluate(()=>openActionLog());
    await empty.waitFor();
    assert.deepEqual(calls,Array.from({length:count},()=>signedFirstPage));
    await p.evaluate(()=>back());
    await p.locator('#s-actionlog.show').waitFor({state:'hidden'});
  }
  invalid=true;
  await p.evaluate(()=>openActionLog());
  await p.locator('#s-actionlog.show #alMore').getByText('Не удалось подтвердить данные журнала.',{exact:false}).waitFor();
  assert.equal(await empty.count(),0);
  assert.deepEqual(calls,[signedFirstPage,signedFirstPage,signedFirstPage]);
});
