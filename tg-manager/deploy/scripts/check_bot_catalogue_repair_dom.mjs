// Exercise normal PWA renewal/re-pair with a wholly synthetic local transport.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { before, after, test } from 'node:test';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
let built,browser;
before(async()=>{
  built=fs.mkdtempSync(path.join(os.tmpdir(),'bot-catalogue-repair-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.BOT_CATALOGUE_SOURCE_DIR||path.join(root,'mini_app'),built],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(built)fs.rmSync(built,{recursive:true,force:true});});

async function setup(t,width,mode) {
  const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,
    colorScheme:width===320?'dark':'light',serviceWorkers:'block'});
  t.after(()=>page.close());
  page.setDefaultTimeout(6200);
  const requests=[],exchanges=[],pairCodes=[],unexpectedWrites=[],lateLazy=[];
  let resumeDocument, replacementStarted;
  const startingReplacement=new Promise(resolve=>{replacementStarted=resolve;});
  let documentCount=0, armed=false, expiryIssued=false, proofApproved=false;
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),ep=url.pathname;
    if(url.hostname!=='fixture.invalid')return route.abort();
    if(req.isNavigationRequest()&&/^\/miniapp\/?$/.test(ep)){
      documentCount++;
      if(mode==='repair' && documentCount===2)
        await new Promise(resolve=>{resumeDocument=resolve; replacementStarted();});
    }
    if(ep.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(ep.startsWith('/miniapp/lazy/') && proofApproved && documentCount===1){
      lateLazy.push(ep);
      return route.abort();
    }
    if(ep==='/api/miniapp/pair/exchange'&&req.method()==='POST'){
      const proof=req.postDataJSON().device_token;
      exchanges.push({proof,documentCount});
      if(proof==='fixture-existing-device'){
        if(armed&&mode!=='renew')return route.fulfill({status:401,json:{error:'Fixture device expired'}});
        return route.fulfill({json:{token:armed?'fixture-renewed-bearer':'fixture-initial-bearer'}});
      }
      if(proof==='fixture-replacement-device'){
        if(mode==='denied')return route.fulfill({status:403,json:{error:'Fixture device exchange denied'}});
        proofApproved=true;
        return route.fulfill({json:{token:'fixture-replacement-bearer'}});
      }
      return route.fulfill({status:400,json:{error:'Unrecognized fixture device'}});
    }
    if(ep==='/api/miniapp/pair'&&req.method()==='POST'&&mode!=='renew'){
      pairCodes.push(req.postDataJSON().code);
      return route.fulfill({json:{device_token:'fixture-replacement-device'}});
    }
    if(ep.startsWith('/api/')){
      const auth=req.headers().authorization;
      requests.push({ep,auth,documentCount,documentId:req.headers()['x-fixture-document']});
      if(ep==='/api/miniapp/bots'&&req.method()==='GET'){
        if(armed&&!expiryIssued&&auth==='Bearer fixture-initial-bearer'){
          expiryIssued=true;
          return route.fulfill({status:401,json:{error:'Fixture session expired'}});
        }
        let name='Fixture original bot';
        if(auth==='Bearer fixture-replacement-bearer')name='Fixture bot after re-pair';
        if(auth==='Bearer fixture-renewed-bearer')name='Fixture bot after renewal';
        return route.fulfill({json:{bots:[{bot_id:72,bot_id_text:'72',first_name:name,is_active:true}],total:1}});
      }
      if(ep==='/api/miniapp/fixture-save' && req.method()==='POST')
        return route.fulfill({status:401,json:{error:'Fixture session expired before save'}});
      if(!['GET','HEAD'].includes(req.method())&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(ep)){
        unexpectedWrites.push(ep);
        return route.fulfill({status:405,json:{error:'Unexpected fixture write'}});
      }
      return route.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
    }
    const file=path.resolve(built,ep.replace(/^\/miniapp\/?/,'')||'index.html');
    if(!file.startsWith(built+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return route.fulfill({status:404});
    return route.fulfill({path:file});
  });
  await page.addInitScript(()=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    window.fixtureDocument=crypto.randomUUID();
    // Tag only intercepted local fetches with the initiating document; a
    // concurrent navigation must not reassign an old fetch to the new page.
    const fetchHere=window.fetch.bind(window);
    window.fetch=(input,init={})=>{
      const target=new URL(input instanceof Request?input.url:input,location.href);
      if(target.origin!==location.origin)return fetchHere(input,init);
      const headers=new Headers(init.headers||(input instanceof Request?input.headers:undefined));
      headers.set('X-Fixture-Document',window.fixtureDocument);
      return fetchHere(input,{...init,headers});
    };
    if(!sessionStorage.getItem('fixture-seeded')){
      sessionStorage.setItem('fixture-seeded','1');
      localStorage.setItem('ig_device_token','fixture-existing-device');
    }
    const noop=()=>{};
    const wa={initData:'',initDataUnsafe:{},themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
      HapticFeedback:{impactOccurred:noop,selectionChanged:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await page.goto('https://fixture.invalid/miniapp/');
  const screen=page.locator('#s-bots'),list=screen.locator('#botList');
  await page.waitForFunction(()=>window.__appBooted);
  await list.getByText('Fixture original bot',{exact:true}).waitFor({state:'attached'});
  await page.evaluate(()=>goTab('bots'));
  await list.getByText('Fixture original bot',{exact:true}).waitFor();
  const originalDocument=await page.evaluate(()=>window.fixtureDocument);
  const expire=async()=>{
    armed=true;
    await page.evaluate(()=>{void loadBots();});
  };
  return {page,screen,list,originalDocument,expire,requests,exchanges,pairCodes,unexpectedWrites,documents:()=>documentCount,
    startingReplacement, resumeReplacement:()=>resumeDocument?.(),lateLazy};
}

for(const width of [320,390]){
  test(`${width}px PWA same-device renewal keeps catalogue in the current document`,async t=>{
    const f=await setup(t,width,'renew');
    await f.expire();
    await f.list.getByText('Fixture bot after renewal',{exact:true}).waitFor();
    assert.equal(await f.page.evaluate(()=>window.fixtureDocument),f.originalDocument);
    assert.equal(f.documents(),1);
    assert.ok(f.requests.some(r=>r.ep==='/api/miniapp/bots'&&r.auth==='Bearer fixture-renewed-bearer'&&r.documentId===f.originalDocument));
    assert.deepEqual(f.exchanges,[{proof:'fixture-existing-device',documentCount:1},{proof:'fixture-existing-device',documentCount:1}]);
    assert.deepEqual(f.pairCodes,[]);
    assert.deepEqual(f.unexpectedWrites,[]);
  });

  test(`${width}px PWA explicit re-pair restarts only the bare catalogue`,async t=>{
    const f=await setup(t,width,'repair');
    await f.page.evaluate(()=>{
      localStorage.setItem('infragram_cache_fixture_owner','prior record');
      localStorage.setItem('infragram_last_screen','prior route');
      localStorage.setItem('infragram_find_history','prior search');
      localStorage.setItem('infragram_theme','dark');
      localStorage.setItem('other_app_preference','keep');
      history.replaceState(null,'','?previous=1#previous');
    });
    await f.expire();
    await f.page.locator('#pairInput').fill('TEST-0001');
    let settleOld;
    const settled=new Promise(resolve=>{settleOld=resolve;});
    await f.page.exposeFunction('recordFixtureSettlement',settleOld);
    const save=f.page.waitForResponse(res=>new URL(res.url()).pathname==='/api/miniapp/fixture-save'&&res.status()===401);
    await f.page.evaluate(()=>{
      void api('/api/miniapp/fixture-save',{method:'POST',body:'{}'})
        .then(()=>false,()=>true)
        .then(rejected=>window.recordFixtureSettlement([TK,rejected,window.fixtureDocument]));
    });
    await save;
    const approved=f.page.waitForResponse(res=>new URL(res.url()).pathname==='/api/miniapp/pair'&&res.status()===200);
    await f.page.locator('#pairBtn').click();
    await approved;
    assert.deepEqual(f.pairCodes,['TEST-0001']);
    try {
      await Promise.race([f.startingReplacement,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Expected new document request after approved re-pair')),5500))]);
      const old=await Promise.race([settled,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Expected old request rejection before replacement page renders')),3500))]);
      assert.deepEqual(old,[false,true,f.originalDocument]);
    } finally { f.resumeReplacement(); }
    await f.page.waitForFunction(before=>window.fixtureDocument&&window.fixtureDocument!==before,f.originalDocument);
    await f.list.getByText('Fixture bot after re-pair',{exact:true}).waitFor();
    assert.equal(f.documents(),2);
    const newDocument=await f.page.evaluate(()=>window.fixtureDocument);
    assert.ok(f.requests.some(r=>r.ep==='/api/miniapp/bots'&&r.auth==='Bearer fixture-replacement-bearer'&&r.documentId===newDocument));
    assert.ok(f.requests.filter(r=>r.auth==='Bearer fixture-replacement-bearer').every(r=>r.documentId===newDocument));
    assert.equal(await f.list.getByText('Fixture original bot',{exact:true}).count(),0);
    assert.equal(await f.list.locator('.spin-wrap:visible').count(),0);
    const snapshot=await f.page.evaluate(()=>[
      STACK.length, location.hash, new URLSearchParams(location.search).has('previous'),
      ...['infragram_cache_fixture_owner','infragram_last_screen','infragram_find_history',
          'infragram_theme','other_app_preference','ig_device_token'].map(k=>localStorage.getItem(k)),
    ]);
    assert.deepEqual(snapshot,[0,'#bot-list',false,null,null,null,'dark','keep','fixture-replacement-device']);
    assert.deepEqual(f.requests.filter(r=>r.ep==='/api/miniapp/fixture-save').map(r=>r.auth),['Bearer fixture-initial-bearer']);
    assert.deepEqual(f.lateLazy,[]);
    assert.deepEqual(f.unexpectedWrites,[]);
  });
}

test('Device proof and storage sanitization are reachable without fetching a lazy chunk',()=>{
  const html=fs.readFileSync(path.join(built,'index.html'),'utf8');
  assert.match(html,/function _editorProof\(\)[\s\S]{0,180}?localStorage\.getItem/);
  assert.match(html,/function uxForgetLocal\(keepTheme\)[\s\S]{0,600}?localStorage\.removeItem/);
});


test('390px PWA denial does not accept, navigate, or expose a replacement bearer',async t=>{
  const f=await setup(t,390,'denied');
  await f.expire();
  await f.page.locator('#pairInput').fill('TEST-0001');
  const denied=f.page.waitForResponse(res=>new URL(res.url()).pathname==='/api/miniapp/pair/exchange'&&res.status()===403);
  await f.page.locator('#pairBtn').click();
  await denied;
  await f.page.waitForFunction(()=>document.getElementById('pairInput').value==='');
  assert.equal(await f.page.evaluate(()=>window.fixtureDocument),f.originalDocument);
  assert.equal(f.documents(),1);
  assert.ok(!(await f.page.evaluate(()=>TK==='fixture-replacement-bearer')));
  assert.equal(f.requests.filter(r=>r.auth==='Bearer fixture-replacement-bearer').length,0);
  assert.deepEqual(f.unexpectedWrites,[]);
});
