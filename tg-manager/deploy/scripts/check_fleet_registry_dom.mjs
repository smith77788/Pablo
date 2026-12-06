// Work Center production bundle fixture; no production Telegram traffic.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const root = fileURLToPath(new URL('../../',import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(),'fleet-registry-'));
const all = Array.from({length:101},(_,i)=>({
  kind:'channel',id:String(-1001234567000-i),title:'Канал '+(i+1),username:'test_'+i,
  state:i===1?'missing_account':i===2?'disabled_account':'registered',account_id:'9',
  account_title:i===1?null:'Аккаунт «Демо»',recorded_role:i===3?'admin':'unknown',
}));
all[0].title='<img src=x onerror=alert(1)>';
all[0].username='evil.invalid/x';
all[3].ecosystems=[{id:'10', name:'Экосистема «Тест»'},{id:'malicious(1)',name:'Плохая связь'}];
const cards = [
  [{kind:'account',id:'9',title:'Аккаунт «Демо»',state:'registered'},'account','accdetail'],
  [{kind:'bot',id:'9007199254740993',title:'Бот демонстрации',state:'registered'},'bot','botdetail'],
  [{kind:'group',id:'-1009876543210123456',title:'Группа демонстрации',state:'missing_account'},'channel','chdetail'],
  [all[3],'channel','chdetail'],
];
all.push(...cards.slice(0,3).map(c=>c[0]));
all.push({kind:'unknown',id:'-800',title:'Неизвестный тип',state:'unknown'});

let nextStatus=200, requests=[], cardsIn=[], releaseSlow, views, removed=false;
const server = http.createServer(async (req,res) => {
  const url=new URL(req.url,'http://local');
  if (url.pathname==='/health/ready' || url.pathname.startsWith('/api/')) {
    let data={items:[],rows:[],stats:{},ok:true}, status=200;
    if (url.pathname==='/api/miniapp/fleet/registry') {
      const {q,kind,attention,offset,role}=Object.fromEntries(url.searchParams);
      requests.push({q,kind,attention,offset,role,method:req.method});
      status=nextStatus;
      if (q==='slow') await new Promise(resolve=>{releaseSlow=resolve;setTimeout(resolve,3000).unref();});
      const matched = q==='slow' ? [{...all[0],title:'УСТАРЕВШИЙ'}]
        : all.filter(row=>q===row.kind+':'+row.id || [row.title,row.username].some(v=>v?.toLowerCase().includes(q.toLowerCase())));
      const filtered=matched.filter(row=>(kind==='all'||kind===row.kind)&&(attention==='0'||row.state!=='registered')&&(role==='all'||role===row.recorded_role));
      const n=Number(offset);
      data={items:filtered.slice(n,n+50),coverage:{unknown_role:filtered.filter(x=>x.recorded_role==='unknown').length,broken_link:filtered.filter(x=>x.state.endsWith('account')).length},counts:{all:matched.length},total:filtered.length,offset:n,has_more:n+50<filtered.length};
    } else if (cards.some(([r,k])=>url.pathname==='/api/miniapp/'+k+'/'+r.id)) {
      cardsIn.push([url.pathname,req.method]);
      const [r,k] = cards.find(([r,k])=>url.pathname==='/api/miniapp/'+k+'/'+r.id);
      if(r.kind==='group' && removed) { status=404; data={error:'Синтетическая группа больше недоступна'}; }
      else if(k==='account') data={account:{id:9,first_name:'Данные карточки '+r.title,is_active:true}};
      else if(k==='bot') data={bot:{bot_id:r.id,first_name:'Данные карточки '+r.title,is_active:true}};
      else data={channel:{channel_id:r.id,title:'Данные карточки '+r.title,type:r.kind==='group'?'supergroup':'channel'}};
    } else if (url.pathname==='/api/miniapp/views') {
      if (req.method==='POST') {
        let body='';
        for await (const chunk of req) body+=chunk;
        const v=JSON.parse(body);
        assert.equal(v.kind,'registry');
        views.push({id:views.length+1,name:v.name,params:v.params});
      }
      data={views};
    } else if (url.pathname==='/api/miniapp/workspaces') data={workspaces:[{id:1,name:'Тест пространства'}]};
    else if (url.pathname==='/api/miniapp/crm/workbench') data={tasks:[],counts:{},has_more:false};
    res.writeHead(status,{'Content-Type':'application/json'});
    return res.end(JSON.stringify(data));
  }
  const file=path.resolve(dir,url.pathname.replace(/^\/miniapp\//,'')||'index.html');
  if (!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) return res.writeHead(404).end();
  res.writeHead(200,{'Content-Type':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
  res.end(fs.readFileSync(file));
});

let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.REGISTRY_SOURCE || path.join(root,'mini_app'),dir],{cwd:root});
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const [width,theme] of [320,390,1280].flatMap(w=>['dark','light'].map(t=>[w,t]))) {
    requests=[]; nextStatus=200; views=[{id:21,name:'Каналы администраторов',params:{kind:'channel',role:'admin',attention:'0'}}];
    const page=await browser.newPage({viewport:{width,height:844},isMobile:width<500});
    page.setDefaultTimeout(10000);
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    page.on('dialog',dialog=>{errors.push(dialog.message());void dialog.dismiss();});
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='127.0.0.1') return route.abort();
      if (url.pathname.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      return route.continue();
    });
    await page.addInitScript(theme=>{
      if (window.top!==window.self) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Тест'}},colorScheme:theme,themeParams:{},
        platform:'android',version:'8.0',isVersionAtLeast:()=>true,ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,HapticFeedback:{impactOccurred:noop},
        BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },theme);
    await page.goto(`http://127.0.0.1:${server.address().port}/miniapp/`);
    await page.locator('#s-home').getByRole('button',{name:'Рабочий центр',exact:true}).click();
    await page.getByRole('button',{name:'Тест пространства'}).waitFor({state:'visible'});
    assert.equal(requests.length,0);
    const panel=page.locator('#workCenterFleet');
    const list=panel.locator('.fleet-registry-results');
    const status=panel.locator('#workCenterFleetStatus');
    await panel.locator(':scope > summary').click();
    await list.getByRole('heading',{name:all[0].title,exact:true}).waitFor();
    assert.equal(await list.locator('img').count(),0);
    assert.equal(await list.locator('li').count(),50);
    const first = list.locator('li').first();
    assert.equal(await first.getByRole('link').count(),0);
    const layout = await panel.evaluate(p=>{
      const summary=p.querySelector(':scope > summary');
      const row=p.querySelector('.fleet-registry-results > li');
      return {beforeFirst:Math.round(row.getBoundingClientRect().top-summary.getBoundingClientRect().bottom),
        row:Math.round(row.getBoundingClientRect().height)};
    });
    console.log(`Geometry ${width} ${theme}: first row after ${layout.beforeFirst}px, row height ${layout.row}px`);
    if (process.env.REGISTRY_GEOMETRY_ONLY) { await page.close(); continue; }
    assert.equal(await panel.getByLabel('Сохранённый вид').isVisible(),false);
    assert.equal(await first.locator('code').isVisible(),false);
    await panel.locator('#workCenterParkTools > summary').click();
    assert.equal(await panel.getByRole('button',{name:'Удалить вид'}).isVisible(),false);
    await panel.getByLabel('Сохранённый вид').selectOption('21');
    await list.getByRole('heading',{name:'Канал 4',exact:true}).waitFor();
    assert.equal(await panel.getByLabel('Роль в реестре').inputValue(),'admin');
    const info = list.locator('li').filter({has:page.getByRole('heading',{name:'Канал 4',exact:true})}).locator('summary');
    await info.focus();
    await info.press('Enter');
    assert.equal(await list.getByRole('button',{name:'Экосистема «Тест»'}).count(),1);
    assert.equal(await list.getByRole('button',{name:'Плохая связь'}).count(),0);
    assert.match(await panel.locator('#workCenterFleetCoverage').textContent(), /неизвестная роль 0/);
    assert.match(await list.textContent(), /channel:-1001234567003/);
    if (width===390 && process.env.REGISTRY_SCREENSHOT) {
      await panel.screenshot({path:process.env.REGISTRY_SCREENSHOT});
    }
    await list.getByRole('button',{name:'Аккаунт «Демо»'}).click();
    await list.getByRole('heading',{name:'Аккаунт «Демо»',exact:true}).waitFor();
    assert.equal(await panel.getByRole('searchbox').inputValue(),'account:9');
    await panel.getByRole('searchbox').fill('');
    await panel.getByLabel('Тип ресурса').selectOption('all');
    await panel.getByLabel('Роль в реестре').selectOption('admin');
    await info.click();
    await list.getByText('Роль в реестре: администратор.',{exact:false}).waitFor();
    await list.getByText('Права на изменение настроек не проверены.',{exact:false}).waitFor();
    assert.equal(await list.getByRole('link',{name:'Открыть в Telegram'}).getAttribute('href'),'https://t.me/test_3');
    await panel.getByLabel('Роль в реестре').selectOption('all');
    await list.getByRole('heading',{name:all[0].title,exact:true}).waitFor();
    const assertPagingDestination = async name => {
      const heading = list.getByRole('heading',{name,exact:true});
      await heading.waitFor();
      assert.deepEqual(await heading.evaluate(el => {
        const rect = el.getBoundingClientRect();
        const header = el.closest('.screen').querySelector('.hdr').getBoundingClientRect();
        return {focused: document.activeElement===el, visible: rect.top>=header.bottom && rect.bottom<=innerHeight};
      }), {focused:true, visible:true}, `wrong paging destination at ${width}px: ${name}`);
    };
    await panel.getByRole('button',{name:'Следующие'}).click();
    await assertPagingDestination('Канал 51');
    assert.equal(await list.locator('li').count(),50);
    const previous = panel.getByRole('button',{name:'Предыдущие'});
    await previous.focus();
    await previous.press('Enter');
    await assertPagingDestination(all[0].title);
    await panel.getByLabel('Тип ресурса').selectOption('channel');
    await list.getByRole('heading',{name:all[0].title,exact:true}).waitFor();
    await panel.getByLabel('Требуют внимания').check();
    await list.getByText('Канал · Нет аккаунта',{exact:false}).waitFor();
    await list.getByText('Канал · Аккаунт отключён',{exact:false}).waitFor();
    assert.equal(await list.locator('li').count(),2);
    assert.deepEqual(requests.at(-1),{q:'',kind:'channel',attention:'1',offset:'0',role:'all',method:'GET'});

    nextStatus=500;
    await page.locator('#s-work-center .hdr button').click();
    await status.getByText(/данные могут устареть/).waitFor();
    assert.equal(await list.locator('li').count(),2);
    nextStatus=403;
    await panel.getByRole('button',{name:'Повторить'}).click();
    await status.getByText('Не удалось загрузить реестр.').waitFor();
    assert.equal(await list.locator('li').count(),0);
    await page.getByRole('button',{name:'Тест пространства'}).waitFor({state:'visible'});
    nextStatus=200;
    await panel.getByRole('button',{name:'Повторить'}).click();
    await list.getByText('Канал · Нет аккаунта',{exact:false}).waitFor();
    await panel.getByLabel('Требуют внимания').uncheck();
    await panel.getByLabel('Тип ресурса').selectOption('all');
    const q=panel.getByRole('searchbox');
    await q.fill('slow');
    await page.waitForRequest(r=>new URL(r.url()).searchParams.get('q')==='slow');
    await q.fill('Канал 51');
    await list.getByRole('heading',{name:'Канал 51',exact:true}).waitFor();
    const response=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='slow');
    releaseSlow();
    await response;
    await page.waitForFunction(()=>document.querySelector('#workCenterFleetBody').textContent.includes('Канал 51'));
    assert.equal(await list.getByText('УСТАРЕВШИЙ').count(),0);
    assert.equal(await q.evaluate(el=>document.activeElement===el),true);
    assert.equal(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
    cardsIn=[];
    for(const [r,k,screen] of cards) {
      const key=r.kind+':'+r.id;
      await q.fill(key);
      const heading=list.getByRole('heading',{name:r.title,exact:true});
      await heading.waitFor();
      const button=heading.getByRole('button',{name:r.title});
      if(process.env.REGISTRY_CARD_BASELINE) {
        assert.equal(await button.count(),0);
        continue;
      }
      assert.ok((await button.boundingBox()).height>=44);
      await button.focus();
      await button.press('Enter');
      const detail=page.locator('#s-'+screen);
      await detail.getByText(/Данные карточки/).first().waitFor();
      assert.deepEqual(cardsIn.at(-1),['/api/miniapp/'+k+'/'+r.id,'GET']);
      await page.evaluate(()=>back()); // same handler as Telegram BackButton
      await heading.waitFor({state:'visible'});
      assert.equal(await q.inputValue(),key);
    }
    await q.fill('unknown:-800');
    const unknown=list.getByRole('heading',{name:'Неизвестный тип'});
    await unknown.waitFor();
    assert.equal(await unknown.getByRole('button').count(),0);
    assert.equal(cardsIn.length,process.env.REGISTRY_CARD_BASELINE?0:4);
    if (!process.env.REGISTRY_CARD_BASELINE) {
      await q.fill('group:'+cards[2][0].id);
      const group=list.getByRole('button',{name:cards[2][0].title});
      await group.waitFor();
      removed=true;
      await group.click();
      await page.locator('#s-chdetail').getByText(/Синтетическая группа/).first().waitFor();
      await page.evaluate(()=>back());
      await group.waitFor();
      removed=false;
    }
    assert.ok(requests.every(r=>r.method==='GET'));
    assert.deepEqual(errors,[]);
    console.log(`OK: ${width} ${theme} Work Center → registry; 50/page, filters, stale response, permission loss, retry, no overflow; direct cards=${cardsIn.length}`);
    await page.close();
  }
} finally {
  await browser?.close();
  await new Promise(resolve=>server.close(resolve));
  fs.rmSync(dir,{recursive:true,force:true});
}
