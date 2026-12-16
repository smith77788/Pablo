import assert from 'node:assert/strict';
import http from 'node:http';
import {readFileSync} from 'node:fs';
const {chromium} = await import(process.env.PLAYWRIGHT_JS || 'playwright');
let build='A', apiCount=0;
const networkPaths=[];
const worker=readFileSync(new URL('../../mini_app/sw.js', import.meta.url));
const server=http.createServer((req,res)=>{
  networkPaths.push(req.url);
  const path=new URL(req.url,'http://fixture').pathname;
  if (path.endsWith('/sw.js')) { res.setHeader('content-type','text/javascript'); return res.end(worker); }
  if (path==='/miniapp/') {
    res.setHeader('content-type','text/html');
    return res.end('<main id="build">'+build+'</main><link rel="stylesheet" href="ui_kit.css">');
  }
  if (path.endsWith('/ui_kit.css')) {
    res.setHeader('content-type','text/css');
    return res.end('main{color:'+(build==='A'?'red':'blue')+'}');
  }
  if (path==='/api/status') { apiCount++; return res.end('fresh'); }
  res.statusCode=404;
  res.end();
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const root='http://127.0.0.1:'+server.address().port+'/miniapp/';
let b;
try {
  b=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  for (const width of [320,390]) {
    build='A';
    const ctx=await b.newContext({viewport:{width,height:780}});
    const p=await ctx.newPage();
    await p.goto(root);
    await p.evaluate(async()=>{
      await (await caches.open('infragram-shell-v5')).put('ui_kit.css',new Response('old synthetic asset'));
      await (await caches.open('other-app')).put('.',new Response('unrelated fixture'));
      await navigator.serviceWorker.register('sw.js');
      await navigator.serviceWorker.ready;
    });
    await p.waitForFunction(()=>!!navigator.serviceWorker.controller);
    await p.reload();
    assert.equal(await p.locator('#build').textContent(),'A');
    build='B';
    await p.goto(root+'?start=fixture#launch=synthetic-fragment');
    assert.equal(await p.locator('#build').textContent(),'B');
    assert.equal(await p.evaluate(async()=>await (await fetch('/api/status')).text()),'fresh');
    const keys=await p.evaluate(()=>caches.keys());
    assert.deepEqual(keys,['other-app']);
    await ctx.setOffline(true);
    const pageResponse=await p.reload();
    assert.equal(pageResponse.status(),503);
    assert.equal(await p.locator('h1').textContent(),'Нет связи с Infragram');
    assert.equal(await p.locator('#build,script[src],link').count(),0);
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await ctx.setOffline(false);
    await p.getByText('Повторить',{exact:true}).click();
    assert.equal(await p.locator('#build').textContent(),'B');
    assert.equal(p.url(), root+'?start=fixture#launch=synthetic-fragment');
    console.log(width+'px: B online, standalone offline status, B restored; app caches retired');
    await ctx.close();
  }
  assert.equal(apiCount,2);
  assert.ok(networkPaths.every(path=>!path.includes('synthetic-fragment')));
} finally {await b?.close();server.close();}
