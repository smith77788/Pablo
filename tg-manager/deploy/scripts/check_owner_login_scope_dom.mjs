// A genuine account-summary DOM and editor-scope transition, with no network.
import assert from 'node:assert/strict';
import {mkdtempSync,readFileSync,rmSync,existsSync,statSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {resolve,sep} from 'node:path';
import {tmpdir} from 'node:os';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const index = readFileSync('mini_app/index.html','utf8');
const scopeScript = index.slice(index.indexOf('function _editorAuth()'),index.indexOf('function _reAuth()'));
const badge = index.match(/<div [^>]*id="accOwnerSessions"[\s\S]*?<\/div>/)[0];
const screen = readFileSync('mini_app/screens/accounts_list.js','utf8');
const setup = `
let TK='fixture-a', _editorScope, _accChannelsView, proof='fixture-a', _deviceProof=proof;
const wait=[], ack=[];
function _editorProof(){return proof}
function quietAck(...args){ack.push(args)}
function quietHidden(){return false}
function api(path, options){
  if(path!=='/api/miniapp/owner/sessions') throw new Error('unexpected request');
  return new Promise((resolve,reject)=>wait.push({resolve,reject,options}));
}
function rotate(next, event='focus'){proof=next; window.dispatchEvent(new Event(event))}
function accept(){_deviceProof=proof; TK=proof}
function data(n){return {tracked:true,sessions:[{current:true},...Array.from({length:n},()=>({}))]}}
`;
const bundle=mkdtempSync(resolve(tmpdir(),'owner-badge-'));
const target=JSON.parse(execFileSync(process.env.PYTHON || 'python3',['-c',`
import json,sys
from services.miniapp_lazy import build_dir
s=build_dir('mini_app',sys.argv[1])
print(json.dumps([c.url for c in s.chunks if {'loadAccOwnerSessions','accLoginReset'}.intersection(c.names)]))
`,bundle]));
assert.ok(target.length>0,'owner login loader remains deferred');

async function verifyColdBoot(browser,width) {
  const page=await browser.newPage({viewport:{width,height:760},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  try {
    const requests=[], errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>{
      window.__lzNoIdle=true;
      const noop=()=>{};
      const app={initData:'synthetic-a',initDataUnsafe:{user:{id:101,first_name:'Fixture'}},themeParams:{},
        colorScheme:'light',platform:'android',version:'8.0',isVersionAtLeast:()=>true,
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:app}),set:noop});
    });
    await page.route('**/*',r=>{
      let url=new URL(r.request().url());
      if(url.pathname.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
      if(url.hostname!=='fixture.invalid')return r.abort();
      if(url.pathname==='/api/miniapp/auth')return r.fulfill({json:{token:'fixture-a'}});
      if(url.pathname.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[],accounts:[]}});
      const rel=url.pathname.replace(/^\/miniapp\//,'')||'index.html';
      requests.push(rel);
      const file=resolve(bundle,rel);
      if(!file.startsWith(bundle+sep)||!existsSync(file)||!statSync(file).isFile())return r.fulfill({status:404});
      return r.fulfill({path:file});
    });
    await page.goto('https://fixture.invalid/miniapp/');
    await page.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.equal(await page.locator('#s-home').isVisible(),true);
    assert.deepEqual(requests.filter(name=>target.includes(name)),[],'cold boot fetched account summary');
    assert.equal(await page.evaluate(()=>window._resetLoginBadge == null),true);
    assert.deepEqual(errors,[]);
  } finally {
    await page.close();
  }
}
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320,390]) {
    await verifyColdBoot(browser,width);
    const page = await browser.newPage({viewport:{width,height:760},isMobile:true,hasTouch:true});
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*', route=>route.abort());
    await page.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><main>'+badge+'</main>');
    await page.addScriptTag({content:setup+scopeScript+screen});
    const badgeView=page.locator('#accOwnerSessions');
    const status=page.locator('#accOwnerSessionsStatus');
    await page.evaluate(async()=>{
      const load=loadAccOwnerSessions(), old=wait.shift();
      rotate('fixture-b');
      if (old.options?.editorActive()) throw new Error('obsolete request remains live');
      await loadAccOwnerSessions();
      if (wait.length) throw new Error('read used old owner token');
      old.resolve(data(2)); await load;
      accept();
    });
    assert.equal(await badgeView.isVisible(),false);
    assert.equal(await status.textContent(),'');
    await page.evaluate(async()=>{
      const load=loadAccOwnerSessions(), next=wait.shift();
      const active=_editorAuth();
      // Match the existing successful same-proof refresh branch: it renews
      // the token on the original scope before replacing TK.
      active.token='fixture-b-renewed'; TK=active.token;
      if (_editorAuth()!==active || !next.options.editorActive()) throw new Error('same proof retired');
      next.resolve(data(1)); await load;
    });
    assert.equal(await badgeView.isVisible(),true);
    assert.match(await status.textContent(),/: 1\./);
    await page.evaluate(()=>rotate('fixture-c','pageshow'));
    assert.equal(await badgeView.isVisible(),false);
    assert.equal(await status.textContent(),'');
    await page.evaluate(async()=>{
      accOwnerSessionsHide();
      accept();
      const retired=loadAccOwnerSessions(), old=wait.shift();
      rotate('fixture-d','storage'); accept();
      const fresh=loadAccOwnerSessions(), next=wait.shift();
      next.resolve(data(3)); await fresh;
      old.reject(Error('obsolete failure')); await retired;
    });
    assert.equal(await badgeView.isVisible(),true);
    assert.match(await status.textContent(),/: 3\./);
    assert.deepEqual(await page.evaluate('ack'),[]);
    assert.equal(await page.evaluate('document.documentElement.scrollWidth <= innerWidth'),true);
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('OK account login badge scope at '+width+'px');
  }
} finally {
  await browser.close();
  rmSync(bundle,{recursive:true,force:true});
}
