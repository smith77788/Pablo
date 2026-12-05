// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-picker-'));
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

    const base=!!process.env.PICKER_BASELINE;
    const all=Array.from({length:83},(_,i)=>({label:'Ресурс '+(i+1),id:String(9007199254750000n+BigInt(i+1)),username:'',linked:i<47}));
    let release, linked, posts=0;
    await page.route('**/*', async route=>{
      const req=route.request(), url=new URL(req.url());
      if (url.hostname!=='picker.test') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (url.pathname.startsWith('/api/')) {
        if(url.pathname==='/api/miniapp/auth') return route.fulfill({json:{token:'stub-a',user_id:1}});
        if(url.pathname==='/api/miniapp/networks/5/catalog') {
          const p=url.searchParams,q=p.get('q'),offset=+(p.get('offset')||0);
          if(q==='старое') await new Promise(r=>release=r);
          const visible=q==='старое'?[{...all[0],label:'Старый ресурс'}]:all.filter(x=>
            (!q || x.label.includes(q)) && (p.get('unlinked')!=='1'||!x.linked));
          const items=visible.slice(offset,offset+30);
          return route.fulfill({json:{items,page:{total:visible.length,has_more:offset+items.length<visible.length},has_more:offset+items.length<visible.length}});
        }
        if(url.pathname==='/api/miniapp/networks/5/nodes') {
          posts++; linked=req.postDataJSON();
          return route.fulfill({json:{ok:true}});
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

    await page.goto('http://picker.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    await page.evaluate(()=>{
      push('s-network-builder');
      _currentNetId=5; window._lastNetData={project_pilot:true};
      document.getElementById('nbNodeType').value='channel';
      openNetAddNodeModal();
    });
    const modal=page.locator('#mo-net-node'), list=modal.locator('#nbCatalogItems');
    const first=base?'Ресурс 1':'Ресурс 48';
    await list.getByRole('button',{name:new RegExp('^'+first+' ·')}).waitFor();
    const shots=process.env.PICKER_SHOTS;
    if(shots) await page.screenshot({path:path.join(shots,(base?'before-':'after-')+width+'.png')});
    if(base) {
      assert.equal(await list.getByRole('button').count(),30);
      assert.equal(await modal.getByRole('button',{name:'Дальше'}).count(),0);
      console.log(width,theme,{eligibleOnFirstPage:0});await page.close();continue;
    }
    assert.match(await modal.locator('#nbCatalogStatus').innerText(),/1–30 из 36/);
    const query=modal.getByRole('searchbox');
    await query.fill('старое');
    for(let i=0;!release&&i<100;i++) await page.waitForTimeout(15);
    assert.ok(release);
    await query.fill('Ресурс 83');
    await list.getByRole('button',{name:/^Ресурс 83 ·/}).waitFor();
    release(); await page.waitForTimeout(80);
    assert.equal(await list.getByText('Старый ресурс',{exact:false}).count(),0);
    await query.fill('');
    const next=modal.getByRole('button',{name:'Дальше'});
    await next.focus();await next.press('Enter');
    await list.getByRole('button',{name:/^Ресурс 83 ·/}).waitFor();
    assert.match(await modal.locator('#nbCatalogStatus').innerText(),/31–36 из 36/);
    const resource=list.getByRole('button',{name:/^Ресурс 83 ·/});
    assert.ok((await resource.boundingBox()).height>=44);
    await resource.click();
    assert.equal(await modal.locator('#nbNodeId').inputValue(),all[82].id);
    await modal.getByRole('button',{name:/Добавить/}).click();
    for(let i=0;!linked&&i<100;i++) await page.waitForTimeout(15);
    assert.equal(posts,1);
    assert.deepEqual(linked,{type:'channel',object_id:all[82].id,label:''});
    assert.deepEqual(errors,[]);
    console.log(width,theme,{eligible:36,exact:linked.object_id,posts});
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
