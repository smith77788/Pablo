import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {chromiumOf,LAUNCH} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

// Actual full/lazy assets, synthetic GET responses only. No webhook sends.
const folder=mkdtempSync(join(tmpdir(),'infr-integrations-read-'));
const endpoint=id=>({id,kind:'http',name:'Fixture '+id,url:'https://fixture.invalid/'+id,is_active:true,events:[],consecutive_failures:0});
const webhook=(id,only)=>{
 const all=id===2?['failed','skipped','delivered','pending'].map((status,i)=>({
  id:200+i,summary:'fixture-delivery-'+status,status,attempts:1,created_at:'2026-12-30T00:00:00Z'
 })):[];const failed=all.filter(it=>['failed','skipped'].includes(it.status));
 return {ok:true,endpoint:endpoint(id),deliveries:only?failed:all,total:all.length,failed:failed.length};
};
let browser;
try {
 for (const mode of ['full','lazy']) execFileSync(process.env.PYTHON||'python3',['-c',
  'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1],lazy=sys.argv[2]=="lazy")',join(folder,mode),mode]);
 for(const mode of ['full','lazy'])for(const width of [320,390]){
  browser=await(await chromiumOf()).launch({...LAUNCH,args:['--no-sandbox','--disable-dev-shm-usage']});
  const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
  let failBridge=false,failWebhook=false,holdBridge=false,holdWebhook=false,releaseBridge,releaseWebhook;
  let bridgeEndpoint='https://infragram-fixture.invalid/mcp';
  const errors=[],writes=[],reads=[];
  const base=await serveSyntheticMiniApp(page,join(folder,mode),(u,r)=>{
   if(u.pathname.endsWith('/auth'))return {ok:true,token:'fixture-read',user_id:1};
   if(r.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname))writes.push(u.pathname);
   if(u.pathname==='/api/miniapp/integrations')return {ok:true,keys:[],endpoints:[endpoint(1),endpoint(2)],events:[]};
   return {ok:true,items:[],accounts:[],bots:[],channels:[],stats:{}};
  });
  await page.route('**/api/miniapp/agent-bridge/config',async r=>{
   assert.equal(r.request().method(),'GET');reads.push('bridge');
   if(failBridge)return r.fulfill({status:503,json:{error:'synthetic unavailable'}});
   if(holdBridge){holdBridge=false;await new Promise(resolve=>{releaseBridge=resolve});return r.fulfill({json:{endpoint:'https://infragram.up.railway.app/mcp',protocol_version:'2025-06-18'}});}
   return r.fulfill({json:{endpoint:bridgeEndpoint,protocol_version:'2025-06-18'}});
  });
  await page.route('**/api/miniapp/webhooks/*/deliveries*',async r=>{
   assert.equal(r.request().method(),'GET');const u=new URL(r.request().url()),id=Number(u.pathname.split('/')[4]),only=u.searchParams.get('failed')==='1';reads.push('webhook'+id+u.search);
   if(failWebhook)return r.fulfill({status:503,json:{error:'synthetic unavailable'}});
   if(holdWebhook){holdWebhook=false;await new Promise(resolve=>{releaseWebhook=resolve});}
   return r.fulfill({json:webhook(id,only)});
  });
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
   const noop=()=>{};window.__lzNoIdle=true;
   Object.defineProperty(window,'Telegram',{get:()=>({WebApp:{initData:'fixture-init',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:'dark',themeParams:{},ready:noop,expand:noop,onEvent:noop,offEvent:noop,BackButton:{show:noop,hide:noop,onClick:fn=>{window.__nativeBack=fn}},HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}}}),set:noop});
  });
  await page.goto(base);await page.waitForFunction(()=>window.__appBooted&&TK==='fixture-read');
  assert.deepEqual(reads,[]);
  await page.evaluate(()=>goTab('more'));
  await page.locator('#moreSearch').fill('Интеграции');
  await page.locator('.mgmt-tile[onclick="openIntegrationsHub()"]').first().click();
  const agent=page.getByRole('button',{name:'Настроить подключение ИИ-агента'});
  await agent.waitFor();assert.deepEqual(reads,[]);
  await agent.click();
  await page.locator('#s-agentbridge.show #agentBridgeBody input').waitFor();
  assert.equal(await page.locator('#agentBridgeBody input').inputValue(),bridgeEndpoint);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
  failBridge=true;await page.evaluate(()=>openAgentBridge());
  await page.locator('#agentBridgeBody .err-retry').waitFor();
  failBridge=false;await page.locator('#agentBridgeBody .err-retry').click();
  await page.locator('#agentBridgeBody input').waitFor();
  holdBridge=true;await page.evaluate(()=>{window.__oldBridge=openAgentBridge()});
  for(let i=0;i<100&&!releaseBridge;i++)await new Promise(r=>setTimeout(r,20));
  assert.ok(releaseBridge);await page.evaluate(()=>openAgentBridge());releaseBridge();
  await page.evaluate(()=>window.__oldBridge);
  assert.equal(await page.locator('#agentBridgeBody input').inputValue(),bridgeEndpoint);
  await page.evaluate(()=>window.__nativeBack());await page.locator('#s-integrations.show').waitFor();
  await page.getByText('Fixture 1',{exact:true}).click();
  await page.locator('#s-ig-wh.show').getByText('Fixture 1',{exact:true}).waitFor();
  assert.match(await page.locator('#s-ig-wh-body').innerText(),/Доставок пока не было/);
  await page.getByRole('button',{name:/Только сбои/}).click();
  await page.locator('#s-ig-wh-body').getByText('Сбоев нет',{exact:false}).waitFor();
  failWebhook=true;await page.evaluate(()=>openWebhook(1));
  await page.locator('#s-ig-wh-body .err-retry').waitFor();
  failWebhook=false;await page.locator('#s-ig-wh-body .err-retry').click();
  await page.locator('#s-ig-wh-body').getByText('Сбоев нет',{exact:false}).waitFor();
  holdWebhook=true;await page.evaluate(()=>{window.__oldWebhook=openWebhook(1)});
  for(let i=0;i<100&&!releaseWebhook;i++)await new Promise(r=>setTimeout(r,20));
  assert.ok(releaseWebhook);await page.evaluate(()=>openWebhook(2));releaseWebhook();
  await page.evaluate(()=>window.__oldWebhook);
  assert.match(await page.locator('#s-ig-wh-body').innerText(),/Fixture 2/);
  assert.doesNotMatch(await page.locator('#s-ig-wh-body').innerText(),/Fixture 1/);
  // Реальные строки: переключения фильтра, сброс при смене ID и только GET.
  const filter=page.locator('#s-ig-wh-body [aria-pressed]');
  assert.equal(await filter.getAttribute('aria-pressed'),'false');
  assert.equal(reads.at(-1),'webhook2');
  for(const status of ['failed','skipped','delivered','pending'])
   await page.getByText('fixture-delivery-'+status,{exact:true}).waitFor();
  await filter.click();await page.locator('#s-ig-wh-body [aria-pressed="true"]').waitFor();
  assert.equal(reads.at(-1),'webhook2?failed=1');
  for(const status of ['failed','skipped'])await page.getByText('fixture-delivery-'+status,{exact:true}).waitFor();
  for(const status of ['delivered','pending'])assert.equal(await page.getByText('fixture-delivery-'+status,{exact:true}).count(),0);
  await page.getByRole('button',{name:'Повторить сбои из списка'}).waitFor();
  await filter.click();await page.locator('#s-ig-wh-body [aria-pressed="false"]').waitFor();
  assert.equal(reads.at(-1),'webhook2');
  await page.getByText('fixture-delivery-delivered',{exact:true}).waitFor();
  await filter.click();await page.locator('#s-ig-wh-body [aria-pressed="true"]').waitFor();
  await page.evaluate(()=>openWebhook(1));await page.getByText('Доставок пока не было',{exact:false}).waitFor();
  assert.equal(await page.locator('#s-ig-wh-body [aria-pressed]').getAttribute('aria-pressed'),'false');
  assert.equal(reads.at(-1),'webhook1');
  assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
  console.log(JSON.stringify({mode,width,reads:reads.length,staleBridge:true,staleWebhook:true,readFilter:true,zeroWrites:true}));
  await browser.close();browser=null;
 }
}finally{await browser?.close();rmSync(folder,{recursive:true,force:true});}
