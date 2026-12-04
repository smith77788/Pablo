// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-editorial-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, theme] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror', error => errors.push(error.message));

    const A='-10026001', B='-10026002', C='-10026003';
    let slow, copy, write, copied=false, configured=false;
    const reads=[], saves=[], deletes=[];
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='editorial.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if (url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if (url.pathname === '/api/miniapp/editorial/policy') {
          const channel = url.searchParams.get('channel');
          const method = route.request().method();
          if (method === 'PUT') {
            saves.push({channel, body:route.request().postDataJSON()});
            if (saves.length === 1) {
              await new Promise(resolve=>{write=resolve;});
              return route.fulfill({status:400,json:{error:'Проверьте правила'}});
            }
            configured=true;
            return route.fulfill({json:{policy:{configured}}});
          }
          if (method === 'DELETE') {
            deletes.push(channel);
            configured=false;
            return route.fulfill({json:{removed:true}});
          }
          reads.push(channel);
          if (channel===A && reads.length===1) return route.fulfill({status:500,json:{error:'fixture'}});
          if (channel===C && reads.filter(x=>x===C).length===1) await new Promise(resolve=>{slow=resolve;});
          if (!channel && copied) await new Promise(resolve=>{copy=resolve;});
          return route.fulfill({json:{policy:{
            configured:channel===B ? configured : true, dup_threshold:.6,
            forbidden_words:[channel ? 'Слова '+channel : 'Общие слова'],
          }}});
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
        showConfirm:(_text,done)=>{window.__edConfirm=done;},
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:noop}};
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
    }, theme);

    await page.goto('http://editorial.test/miniapp/');
    const screen=page.locator('#s-editorial'), words=screen.locator('#edWords');
    const read = channel=>page.evaluate(c=>{openEditorialRules(c);},channel);
    const until = async check=>{
      const end=Date.now()+5000;
      while(!check()&&Date.now()<end) await new Promise(r=>setTimeout(r,20));
      assert.ok(check());
    };
    const screenshot = async tag=>{
      const shots=process.env.ED_SHOTS;
      if (shots) await screen.screenshot({path:path.join(shots,tag+'-'+width+'.png')});
    };
    const settle = async (release, predicate)=>{
      const r=page.waitForResponse(predicate);
      release();
      await (await r).finished();
      await page.waitForTimeout(130);
    };

    await read(A);
    const retry=screen.getByRole('button',{name:/Повторить/});
    await retry.focus();
    await page.keyboard.press('Enter');
    await words.waitFor();
    const base=!!process.env.ED_BASELINE;
    assert.deepEqual(reads,[A,base ? null : A]);
    assert.equal(await words.inputValue(),base ? 'Общие слова' : 'Слова '+A);
    assert.equal(await screen.getByRole('button',{name:/Сохранить правила/}).count(),base ? 3 : 1);
    if (!base) assert.match(await screen.locator('.hdr-title').innerText(),new RegExp(A+'$'));
    await screenshot(base?'before':'after');

    await read(C);
    await until(()=>slow);
    await read(B);
    await page.waitForFunction(b=>document.querySelector('#edWords')?.value==='Слова '+b,B);
    await settle(slow,r=>r.url().includes('channel='+C));
    assert.equal(await words.inputValue(), 'Слова '+(base?C:B));
    if (base) {
      console.log(`BEFORE ${width} ${theme}: retry goes to general; late channel overwrites the form; 3 save buttons`);
      await page.close();
      continue;
    }

    copied=true;
    await screen.getByRole('button',{name:/Взять общие правила/}).click();
    await until(()=>copy);
    await screen.getByLabel('Запрещённые слова').fill('Несохранённая правка');
    await settle(copy,r=>r.url().endsWith('/editorial/policy'));
    assert.equal(await words.inputValue(),'Несохранённая правка');

    const save=screen.getByRole('button',{name:/Сохранить правила/});
    assert.ok(await save.evaluate(el=>el.offsetHeight>=44));
    await save.focus();
    await page.keyboard.press('Enter');
    await until(()=>write);
    assert.equal(await screen.locator('#edSaveBtn').isDisabled(),true);
    await screen.locator('#edSaveBtn').evaluate(el=>el.click());
    assert.equal(saves.length,1);
    await settle(write,r=>r.request().method()==='PUT');
    await screen.getByRole('alert').getByText('Проверьте правила').waitFor();
    assert.equal(await words.inputValue(),'Несохранённая правка');
    await save.click();
    const reset=screen.getByRole('button',{name:/Вернуться к общим правилам/});
    await reset.waitFor();
    assert.deepEqual(saves.map(x=>[x.channel,x.body.forbidden_words]),[
      [B,['Несохранённая правка']],[B,['Несохранённая правка']],
    ]);

    await reset.click();
    await page.waitForFunction(()=>typeof window.__edConfirm==='function');
    await read(A);
    await page.waitForFunction(a=>document.querySelector('#edWords')?.value==='Слова '+a,A);
    await page.evaluate(()=>window.__edConfirm(true));
    await page.waitForTimeout(120);
    assert.deepEqual(deletes,[]);

    await read(B);
    await reset.click();
    await page.evaluate(()=>window.__edConfirm(true));
    await screen.getByRole('button',{name:/Взять общие правила/}).waitFor();
    assert.deepEqual(deletes,[B]);
    assert.ok(await screen.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert.deepEqual(errors,[]);
    console.log(`AFTER ${width} ${theme}: scoped retry, 1 keyboard save, stale read/copy/reset fenced, retry preserves draft`);
    await page.close();
  }
} finally {
  if (browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
