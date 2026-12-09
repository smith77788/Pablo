// Simulated authenticated infrastructure health navigation on the lazy output.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { before, after, test } from 'node:test';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let output,browser;
before(async()=>{
  output=fs.mkdtempSync(path.join(os.tmpdir(),'infra-recovery-observation-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.INFRA_RECOVERY_SOURCE_DIR||path.join(root,'mini_app'),output],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(output)fs.rmSync(output,{recursive:true,force:true});});

for(const [width,theme] of [[320,'dark'],[390,'light']]){
  test(`${width}px Infrastructure Health distinguishes observations from successful recovery`,async t=>{
    const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,colorScheme:theme,serviceWorkers:'block'});
    t.after(()=>page.close());
    page.setDefaultTimeout(6000);
    const reads=[],writes=[];
    const created_at=new Date().toISOString();
    const recovery=[
      {id:101,recovery_type:'operation',target_type:'operation',target_id:201,action:'report_unfinished',status:'observed',severity:'warning',created_at},
      {id:102,recovery_type:'queue',target_type:'operation',target_id:202,action:'retry',status:'success',severity:'info',created_at},
    ];
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url()),endpoint=url.pathname;
      if(url.hostname!=='fixture.invalid')return route.abort();
      if(endpoint.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(endpoint==='/api/miniapp/auth'&&req.method()==='POST')return route.fulfill({json:{token:'fixture-observer-token'}});
      if(endpoint==='/api/miniapp/infra_health'&&req.method()==='GET'){
        reads.push({auth:req.headers().authorization,limit:url.searchParams.get('limit'),offset:url.searchParams.get('offset')});
        return route.fulfill({json:{alerts:[],recovery,recovery_total:recovery.length}});
      }
      // Boot probes are fulfilled locally with no pending item and no state change.
      if(endpoint==='/api/miniapp/organism/pending_open')return route.fulfill({json:{pending:null}});
      if(endpoint.startsWith('/api/')){
        if(req.method()!=='GET'&&req.method()!=='HEAD'&&endpoint!=='/api/miniapp/url_ticket'){
          writes.push(endpoint);
          return route.fulfill({status:405,json:{error:'Unexpected write in read-only fixture'}});
        }
        return route.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
      }
      const file=path.resolve(output,endpoint.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return route.fulfill({status:404});
      return route.fulfill({path:file});
    });
    await page.addInitScript(color=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'fixture-observer',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},colorScheme:color,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop,selectionChanged:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    },theme);

    await page.goto('https://fixture.invalid/miniapp/');
    await page.waitForFunction(()=>window.__appBooted);
    await page.evaluate(()=>openHealthHub());
    await page.getByRole('tab',{name:/Инфраструктура/}).click();
    const screen=page.locator('#s-infrahealth');
    await screen.waitFor();
    const rows=screen.locator('#ihRecovery .row');
    const success=rows.filter({hasText:'очередь · перезапущено'});
    await success.getByText(/✓ Готово/).waitFor();
    assert.deepEqual(reads,[{auth:'Bearer fixture-observer-token',limit:'20',offset:'0'}]);
    assert.deepEqual(writes,[]);
    assert.equal(await rows.count(),2);

    const observed=rows.filter({hasText:/операция ·/});
    await observed.waitFor();
    assert.match(await observed.locator('.row-name').innerText(),/^операция · требует проверки$/);
    const observedStatus=await observed.locator('.row-val').first().innerText();
    assert.match(observedStatus,/Не восстановлена$/);
    assert.doesNotMatch(await observed.innerText(),/✓ Готово|отправлено|передано владельцу|перезапущено|успешно восстановлена/i);
  });
}
