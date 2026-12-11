// Production lazy Mini App; synthetic HTTP, no network writes or live accounts.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const out=fs.mkdtempSync(path.join(os.tmpdir(),'account-risk-once-'));
execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])',out]);
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
for(const width of [320,390]){
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(6500);
  const risks=[],renewals=[];
  let detailSeen, detailRelease, riskPending, releaseRisk, mode='normal', renewed=false;
  await page.route('**/*',async route=>{
    const req=route.request(), url=new URL(req.url()), p=url.pathname;
    if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
    if(url.hostname!=='risk-card.test')return route.abort();
    if(p==='/api/miniapp/auth'){
      const refresh=!!req.headers().authorization;
      if(refresh){renewals.push(req.method());renewed=true;}
      return route.fulfill({json:{token:refresh?'owner-fresh':'owner-first',user_id:1}});
    }
    const card=p.match(/^\/api\/miniapp\/account\/(11|22|33)(\/ban_risk)?$/);
    if(card){
      const id=Number(card[1]);
      if(card[2]){
        risks.push(id);
        if(mode==='retire'&&id===22){
          await new Promise(resolve=>{releaseRisk=resolve;riskPending();});
          return route.fulfill({status:401,json:{error:'Unauthorized'}});
        }
        if(mode==='renew'&&id===22&&!renewed)return route.fulfill({status:401,json:{error:'Unauthorized'}});
        return route.fulfill({json:{risk_score:id,risk_label:'Проверка '+id,reasons:[]}});
      }
      if(id===11&&detailSeen)await new Promise(resolve=>{detailRelease=resolve;detailSeen();detailSeen=null;});
      return route.fulfill({json:{account:{id:id===33?11:id,first_name:'Свой '+id}}});
    }
    if(p.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    const rel=p.replace(/^\/miniapp\//,'')||'index.html';
    const candidate=[path.resolve(out,rel),path.resolve('mini_app',rel)].find(f=>fs.existsSync(f)&&fs.statSync(f).isFile());
    if(!candidate)return route.fulfill({status:404});
    return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
  });
  await page.addInitScript(()=>{
    const noop=()=>{};
    window.__lzNoIdle=true;
    Object.defineProperty(window,'Telegram',{value:{WebApp:{initData:'owner-fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},
      platform:'android',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBottomBarColor:noop,
      setBackgroundColor:noop,BackButton:{show:noop,hide:noop,onClick:noop}}}});
    localStorage.setItem('infragram_session_token','owner-first');
  });
  await page.goto('http://risk-card.test/miniapp/');
  const cardReady=new Promise(resolve=>{detailSeen=resolve;});
  await page.evaluate(()=>{window.detailRead=openAccount(11);});
  await cardReady;
  const risk=page.locator('#acdBanRisk');
  const openBefore=risks.slice();
  detailRelease();
  await risk.getByText(/Проверка 11/).waitFor();
  if(process.env.RISK_CARD_BASELINE){
    assert.deepEqual(risks,[11,11]);
    console.log(width,'RED exact account opened two risk GETs');
    await page.close();
    continue;
  }
  assert.deepEqual(openBefore,[]);
  assert.deepEqual(risks,[11]);
  await page.evaluate(()=>openAccount(33));
  await page.locator('#acd-body').getByText(/Ответ не совпал/).waitFor();
  assert.deepEqual(risks,[11],'unmatched card must not request risk');
  mode='retire';
  const pending=new Promise(resolve=>{riskPending=resolve;});
  await page.evaluate(()=>{window.detailRead=openAccount(22);});
  await pending;
  await page.evaluate(()=>back());
  const retired=page.waitForResponse(r=>r.url().endsWith('/account/22/ban_risk')&&r.status()===401);
  releaseRisk();
  await (await retired).finished();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.deepEqual(risks,[11,22]); assert.deepEqual(renewals,[]);
  mode='renew';
  await page.evaluate(()=>openAccount(22));
  await risk.getByText(/Проверка 22/).waitFor();
  assert.deepEqual(renewals,['POST']); assert.deepEqual(risks,[11,22,22,22]);
  console.log(width,'GREEN one authoritative request, mismatch/stale blocked, same proof renewed and painted');
  await page.close();
}
}finally{await browser.close();fs.rmSync(out,{recursive:true,force:true});}
