// Production lazy Mini App with synthetic HTTP and EventSource at both phone widths.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH, chromiumOf} from '../../deploy/scripts/_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(),'infr-progress-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const width of [320,390]) {
    const page = await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(3200);
    let tickets=0, startupReads=0, ticketAllowed=false;
    const faults=[], writes=[];
    page.on('pageerror', e=>faults.push(e.message));
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if (url.hostname!=='op-progress.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (p==='/api/miniapp/url_ticket') {
        assert.equal(req.method(),'POST');
        assert.deepEqual(req.postDataJSON(),{path:'/api/miniapp/events'});
        tickets++;
        return route.fulfill(ticketAllowed?{json:{ticket:'fixture-'+tickets}}:{status:503,json:{error:'Synthetic outage'}});
      }
      if (p==='/api/miniapp/auth') return route.fulfill({json:{token:'fixture-token',user_id:1}});
      if (p==='/api/miniapp/organism/pending_open' && req.method()==='POST') {
        startupReads++;
        return route.fulfill({json:{ok:true}});
      }
      if (p.startsWith('/api/')) {
        if (req.method()!=='GET') writes.push(p);
        return route.fulfill({json:{ok:true,items:[],total:0}});
      }
      const asset=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if (!asset.startsWith(output+path.sep)||!fs.existsSync(asset)) return route.fulfill({status:404});
      return route.fulfill({path:asset,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(asset)]});
    });
    await page.addInitScript(()=>{
      if (window.top!==window.self||window.origin!=='http://op-progress.test') return;
      window.__lzNoIdle=true;
      window.fixtureStreams=[];
      window.EventSource=class {
        constructor(url) { this.url=url; this.listeners={}; window.fixtureStreams.push(this); }
        addEventListener(name,fn) { this.listeners[name]=fn; }
        close() { this.closed=true; }
        emit(name,data={}) { this.listeners[name]?.({data:JSON.stringify(data)}); }
      };
      const noop=()=>{};
      const wa={initData:'fixture',initDataUnsafe:{user:{id:1,first_name:'Test'}},colorScheme:'dark',
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','fixture-token');
    });
    await page.goto('http://op-progress.test/miniapp/');
    const banner=page.locator('#opProgressNotice'),panel=page.locator('#opProgress');
    await banner.getByText(/пока недоступен/).waitFor();
    assert.equal(await panel.isVisible(),false);
    assert.equal(await page.evaluate(()=>fixtureStreams.length),0);
    assert.equal(tickets,1,'first failed ticket is visible without pretending a stream opened');
    ticketAllowed=true;
    await page.evaluate(()=>openSSE());
    await page.waitForFunction(()=>fixtureStreams.length===1);
    assert.match(await page.evaluate(()=>fixtureStreams[0].url),/\?ticket=fixture-2$/);
    const emit=(kind,data)=>page.evaluate(([kind,data])=>fixtureStreams.at(-1).emit(kind,data),[kind,data]);
    const healthy={items:[{id:12,label:'Fixture',total:7,done:3,pct:42}]};
    await page.evaluate(()=>{
      const row=document.createElement('span');
      row.dataset.opCnt='12';
      document.querySelector('#s-home').append(row);
    });
    const row=page.locator('[data-op-cnt="12"]');
    await emit('op_progress_unavailable',{});
    assert.equal(await banner.isVisible(),true,'initial read failure is visible');
    assert.equal(await panel.isVisible(),false);
    await emit('op_progress',healthy);
    await panel.getByText(/3 из 7/).waitFor();
    assert.equal(await row.innerText(),'3/7');
    assert.equal(await banner.isVisible(),false);
    await emit('op_progress',{items:[{}]});
    assert.equal(await banner.isVisible(),true,'malformed rows invalidate freshness');
    assert.equal(await row.innerText(),'3/7');
    assert.match(await panel.innerText(),/3 из 7/);
    await emit('op_progress',healthy);
    assert.equal(await banner.isVisible(),false);
    await emit('op_progress_unavailable',{});
    assert.match(await banner.innerText(),/последние известные данные/i);
    assert.match(await panel.innerText(),/3 из 7/);
    await emit('op_progress',healthy);
    assert.equal(await banner.isVisible(),false,'same snapshot restores freshness');
    await page.evaluate(()=>fixtureStreams.at(-1).onerror());
    assert.equal(await banner.isVisible(),true,'network disconnect marks visible counters stale');
    assert.match(await banner.innerText(),/последние известные данные/i);
    assert.match(await panel.innerText(),/3 из 7/);
    assert.equal(tickets,2,'outage does not perform an immediate extra request');
    ticketAllowed=false;
    await page.evaluate(()=>openSSE());
    assert.equal(tickets,3);
    assert.equal(await banner.isVisible(),true);
    ticketAllowed=true;
    await page.evaluate(()=>openSSE());
    assert.equal(tickets,4);
    await page.evaluate(()=>fixtureStreams.at(-1).onopen());
    assert.equal(await banner.isVisible(),true,'connection alone is not a fresh progress snapshot');
    await emit('op_progress',{items:null});
    assert.equal(await banner.isVisible(),true,'malformed snapshot is not a fresh result');
    for (const invalid of [[null],[{...healthy.items[0],done:6},{}],[healthy.items[0],healthy.items[0]]]) {
      await emit('op_progress',{items:invalid});
      assert.equal(await banner.isVisible(),true,'invalid snapshot does not clear stale marker');
      assert.equal(await row.innerText(),'3/7','invalid snapshot never partially updates a row');
      assert.match(await panel.innerText(),/3 из 7/);
    }
    await emit('op_progress',{items:[]});
    assert.equal(await page.locator('#opDone.show').count(),0,'verified empty is not a completion');
    assert.equal(await panel.isVisible(),false,'verified empty differs from unavailable');
    assert.equal(await banner.isVisible(),false);
    await page.evaluate(()=>fixtureStreams[0].onerror());
    assert.equal(await banner.isVisible(),false,'prior stream cannot falsify new state');
    assert.deepEqual(faults,[]);
    assert.deepEqual(writes,[]);
    assert.equal(startupReads,1,'the progress flow does not repeat the ordinary boot request');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{force:true,recursive:true});
}
