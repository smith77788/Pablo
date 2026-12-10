// Изолированная production-lazy сборка: отмена не удаляет свой шаблон.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';

const root=fileURLToPath(new URL('../',import.meta.url));
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'signup-template-confirm-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox']});
  for(const width of [320,390]) {
    const page=await browser.newPage({viewport:{width,height:800}});
    const errors=[], writes=[], questions=[];
    let templates=[{id:7,title:'Приветствие',body:'Здравствуйте!',custom:true}], approve=false;
    page.on('pageerror',e=>errors.push(e.message));
    page.on('dialog',async dialog=>{
      questions.push(dialog.message());
      if(approve) await dialog.accept(); else await dialog.dismiss();
    });
    await page.route('**/*',async route=>{
      const request=route.request(),url=new URL(request.url()),p=url.pathname;
      if(url.hostname!=='fixture.invalid')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic-signup-token'}});
      if(p==='/api/miniapp/bots')return route.fulfill({json:{bots:[],total:0}});
      if(p==='/api/miniapp/leads')return route.fulfill({json:{manager:null,stats:{},leads:[],templates}});
      if(p==='/api/miniapp/leads/templates/7' && request.method()==='DELETE'){
        writes.push(p);templates=[];return route.fulfill({json:{ok:true}});
      }
      if(p.startsWith('/api/'))return route.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
      const file=path.resolve(temp,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!file.startsWith(temp+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return route.fulfill({status:404});
      return route.fulfill({path:file});
    });
    await page.addInitScript(()=>{
      const noop=()=>{};
      window.__lzNoIdle=true;
      const app={initData:'synthetic-signed-data',initDataUnsafe:{user:{id:71}},colorScheme:'light',themeParams:{},
        platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop,selectionChanged:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:app}),set:noop});
    });
    await page.goto('https://fixture.invalid/miniapp/');
    await page.waitForFunction(()=>typeof TK!=='undefined' && !!TK);
    await page.evaluate(()=>openLeadDesk());
    const remove=page.locator('#ldMbg button[aria-label="Удалить шаблон"]');
    await remove.click();
    await page.waitForFunction(()=>!_ldBusy);
    assert.equal(questions.length,1,'До удаления должен появиться вопрос');
    assert.match(questions[0],/Приветствие/);
    assert.deepEqual(writes,[],'Отмена не должна послать DELETE');
    assert.equal(await remove.count(),1);
    approve=true;
    await remove.click();
    await page.waitForFunction(()=>!_ldBusy);
    assert.equal(questions.length,2);
    assert.deepEqual(writes,['/api/miniapp/leads/templates/7']);
    assert.equal(await remove.count(),0);
    assert.deepEqual(errors,[]);
    await page.close();
  }
  process.stdout.write('Подтверждение удаления шаблона: 320/390 px, отмена и удаление — пройдены\n');
} finally {
  if(browser) await browser.close();
  fs.rmSync(temp,{recursive:true,force:true});
}
