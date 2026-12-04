// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-flow-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const A=17, B=18, C=19, D=20, E=21;
    const longName='ТестовыйСценарий'+'ДлинноеНазвание'.repeat(8);
    const steps=[...Array.from({length:24},()=>({type:'condition',condition:'has_tag',else_goto:26})),
      {type:'action',action:'stop'},{type:'message',text:'Шаг для клавиатуры'},{type:'action',action:'stop'},
      {type:'message',text:'Сюда переходов нет'}];
    let delayed, pending, failOnce=true, malformed=true;
    const requests=[], writes=[];
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='workflow.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname.includes('/workflows') && req.method()!=='GET') writes.push([req.method(),url.pathname]);
        const id=Number(url.pathname.match(/\/workflows\/(\d+)$/)?.[1]);
        if (id) {
          requests.push(id);
          if (id===A && delayed) await new Promise(resolve=>{pending=resolve;});
          if (id===D && failOnce) {
            failOnce=false;
            return route.fulfill({status:400,json:{error:'Сервис временно недоступен'}});
          }
          if (id===E && malformed) {
            malformed=false;
            return route.fulfill({json:{id,steps:null}});
          }
          return route.fulfill({json:{id,name:id===A?longName:'Сценарий '+id,steps:id===C?[]:steps,legacy_kind:id===B?'legacy':null,
            draft:id===A,stats:{steps:{0:{reached:42,dropped:4}},running:0}}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file)) return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(color => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      const wa = {initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://workflow.test/miniapp/');
    await page.evaluate(id=>{openWorkflowDetail(id,'Тест');},A);
    const detail=page.locator('#s-workflow-detail'), dialog=page.locator('#mo-wf-map');
    const svg=dialog.locator('svg[aria-label="Схема сценария"]');
    const close=dialog.getByRole('button',{name:'Закрыть'});
    await detail.getByRole('button',{name:'Схема сценария'}).click();
    await svg.waitFor();
    const base=!!process.env.WF_BASELINE;
    const scroll=await svg.evaluate(el=>({
      width:el.getBoundingClientRect().width,
      logical:el.viewBox.baseVal.width || el.width.baseVal.value,
      wrap:el.parentElement.clientWidth,
      scroll:el.parentElement.scrollWidth,
    }));
    const typeSize=12*scroll.width/scroll.logical;
    const shots=process.env.WF_SHOTS;
    if (shots) await dialog.locator('.modal').screenshot({path:path.join(shots,(base?'before-':'after-')+width+'.png')});
    assert.equal(await svg.getByText('👥 42').count(),base?1:0);
    if (!base) {
      assert.equal(await close.evaluate(el=>el===document.activeElement),true);
      assert.ok(typeSize>=12 && scroll.scroll>=scroll.wrap);
      assert.ok(await dialog.locator('.modal').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      await dialog.getByText('Недостижимые шаги: 28').waitFor();
      await dialog.getByText('Черновик. Статистика относится к опубликованной версии.').waitFor();
      if(width<500) {
        const region=dialog.getByRole('region',{name:'Переходы между шагами'});
        await region.focus();
        await page.keyboard.press('ArrowRight');
        await page.waitForFunction(()=>document.querySelector('#wfMapBody [role=region]').scrollLeft>0);
      }
    } else {
      assert.ok(typeSize<12);
    }

    await close.click();
    const until=async check=>{
      for(let i=0;!check()&&i<150;i++) await new Promise(r=>setTimeout(r,20));
      assert.ok(check());
    };
    const open=id=>page.evaluate(id=>{openWorkflowMap(id);},id);
    delayed=true;
    await open(A);
    await until(()=>pending);
    await open(B);
    await dialog.getByText('🗺 Сценарий 18',{exact:true}).waitFor();
    assert.equal(await dialog.locator('[onclick^="wfMapEditStep"]').count(),0);
    assert.equal(await svg.getByText('👥 42').count(),1);
    const response=page.waitForResponse(r=>r.url().endsWith('/workflows/'+A));
    pending();
    await (await response).finished();
    await page.waitForTimeout(120);
    assert.equal((await dialog.locator('#wfMapTitle').innerText()).includes(base?longName:'Сценарий 18'),true);
    delayed=false;
    if (!base) {
      await open(D);
      await dialog.getByRole('button',{name:/Повторить/}).click();
      await dialog.getByText('🗺 Сценарий 20',{exact:true}).waitFor();
      assert.deepEqual(requests.slice(-2),[D,D]);
      await open(E);
      await dialog.getByText('Ответ не содержит схему').waitFor();
      await dialog.getByRole('button',{name:/Повторить/}).click();
      await dialog.getByText('🗺 Сценарий 21',{exact:true}).waitFor();
      assert.deepEqual(requests.slice(-2),[E,E]);
      await open(C);
      await dialog.getByText('Шагов пока нет').waitFor();

      await open(A);
      const step=dialog.getByRole('button',{name:'Изменить шаг 26'});
      await step.focus();
      const box=await step.boundingBox();
      assert.ok(box.height>=44);
      await page.keyboard.press('Enter');
      const editor=page.locator('#mo-wf-step');
      await editor.waitFor();
      assert.match(await editor.locator('#wfStepTitle').innerText(),/Шаг 26$/);
      assert.equal(await editor.locator('#wfStepMsg').inputValue(),'Шаг для клавиатуры');
      await page.evaluate(()=>closeModal('mo-wf-step'));

      await open(A);
      await step.waitFor();
      await page.evaluate(()=>{_wfSteps=[..._wfSteps].reverse();});
      await step.focus();
      await page.keyboard.press('Space');
      assert.equal(await editor.isVisible(),false);
      assert.equal(await dialog.isVisible(),true);
      await page.getByText('Сценарий изменился. Откройте схему заново.').waitFor();
    }
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(`${base?'Before':'After'} ${width} ${theme}: step text ${typeSize.toFixed(1)} px; ${base?'late A overwrites B, live stats on draft':'latest map wins, draft stats hidden, targeted retry, native step editor, stale edit blocked'}`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
