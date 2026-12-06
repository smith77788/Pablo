// Real Mini App lazy build; fixture-only workflow metadata and no writes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
const baseline=process.argv.includes('--baseline'), modalId='mo-wf-step';
let temp,browser,report;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'workflow-step-cold-'));
  const output=execFileSync(process.env.PYTHON||'python3',['-c',`
from services import miniapp_lazy as lz, miniapp_minify as mm
import json, gzip, pathlib, sys
src,out=sys.argv[1:3]
split=lz.build_dir(src,out)
size=lambda s:len(gzip.compress(s.encode(),6,mtime=0))
total=size(split.html)+sum(size(mm.safe(fn,(pathlib.Path(src)/rel).read_text(),rel)) for rel,fn in (("telegram-web-app.js",mm.strip_js),("ui_kit.css",mm.strip_css)))
step=next((part.url for part in split.markup if "mo-wf-step" in part.names),None)
print(json.dumps({"cold":total,"stepChunk":step}))
`,path.join(root,'mini_app'),temp],{cwd:root});
  report=JSON.parse(output);
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});
async function open(t,width,color) {
  const p=await browser.newPage({viewport:{width,height:830},serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  const requests=[],errors=[];
  p.on('pageerror',e=>{if(!e.message.includes('Service worker is disabled because the context is sandboxed'))errors.push(e.message);});
  await p.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if (u.hostname!=='fixture.invalid') return r.abort();
    const method=r.request().method();
    requests.push([u.pathname,method]);
    if (u.pathname==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-fixture'}});
    if (u.pathname==='/api/miniapp/workflows/45' && method==='GET') return r.fulfill({json:{
      id:45,name:'Проверочный сценарий',edit_revision:'"fixture"',steps:[
        {type:'ask',text:'Тестовый вопрос',save_as:'fixture_answer',validate:'email'},
        {type:'delay',delay_minutes:12},
      ],
    }});
    if (u.pathname.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    const f=path.resolve(temp,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if (!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(color=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1}},colorScheme:color,themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
      BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },color);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  return {p,requests,errors};
}

for(const [width,color] of [[320,'dark'],[390,'light']]) {
  test(width+'px: workflow step form is available when requested, never needed for cold Home',async t=>{
    const {p,requests,errors}=await open(t,width,color);
    const shell=await p.evaluate(id=>window.__lzQuiet(()=>{
      const modal=document.querySelector('#'+id);
      return [modal.hasAttribute('data-lz'),modal.childElementCount];
    }),modalId);
    assert.equal(requests.filter(([url])=>url==='/api/miniapp/workflows/45').length,0);
    if(baseline) {
      assert.equal(report.stepChunk,null);
      assert.equal(shell[0],false);
      assert.ok(report.cold>=184*1024);
    } else {
      assert.ok(report.stepChunk);
      assert.deepEqual(shell,[true,0]);
      assert.ok(report.cold<184*1024);
      assert.ok(!requests.some(([url])=>url==='/miniapp/'+report.stepChunk));
    }
    await p.evaluate(()=>openWorkflowDetail(45,'Проверочный сценарий'));
    const edit=p.getByRole('button',{name:'Изменить шаг'});
    await edit.first().click();
    const modal=p.locator('#mo-wf-step.show'), type=modal.locator('#wfStepType');
    if(!baseline) assert.equal(await modal.getByRole('combobox',{name:'Тип шага *',exact:true}).count(),1);
    const label=modal.locator('#wfStepMsgLbl');
    assert.equal(await type.inputValue(),'ask');
    assert.equal(await label.textContent(),'Вопрос');
    assert.equal(await modal.locator('#wfStepMsg').inputValue(),'Тестовый вопрос');
    assert.equal(await modal.locator('#wfStepSaveAs').inputValue(),'fixture_answer');
    assert.equal(await modal.locator('#wfStepValidate').inputValue(),'email');
    assert.equal(await modal.locator('#wfStepAskField').isVisible(),true);
    await type.focus();
    await type.press('ArrowDown');
    assert.equal(await type.inputValue(),'delay');
    assert.equal(await modal.locator('#wfStepDelayField').isVisible(),true);
    assert.equal(await modal.locator('#wfStepAskField').isVisible(),false);
    assert.equal(await modal.locator('#wfStepMsgField').isVisible(),false);
    await modal.getByRole('button',{name:'Закрыть',exact:true}).press('Enter');
    await edit.nth(1).click();
    assert.equal(await type.inputValue(),'delay');
    assert.equal(await modal.locator('#wfStepDelay').inputValue(),'12');
    assert.equal(await modal.locator('#wfStepDelayField').isVisible(),true);
    await type.selectOption('invoice');
    assert.equal(await label.textContent(),'Описание счёта');
    assert.equal(await modal.locator('#wfStepInvoiceField').isVisible(),true);
    assert.equal(await modal.locator('#wfStepDelayField').isVisible(),false);
    assert.deepEqual(requests.filter(([url,method])=>url.startsWith('/api/miniapp/workflow')&&method!=='GET'),[]);
    if(!baseline) assert.equal(requests.filter(([url])=>url==='/miniapp/'+report.stepChunk).length,1);
    assert.deepEqual(errors,[]);
    t.diagnostic(JSON.stringify({width,coldGzipBytes:report.cold,modalShellAtBoot:shell[0],
      modalChunkRequestedOnDemand:!!report.stepChunk}));
  });
}
