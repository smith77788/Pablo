// Built Mini App with only local synthetic HTTP responses; nothing is sent.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {chromiumOf,LAUNCH} from './_chrome.mjs';

const output=fs.mkdtempSync(path.join(os.tmpdir(),'planner-agenda-'));
const source=process.env.PLANNER_SOURCE || 'mini_app';
const now=new Date('2026-12-05T19:00Z');
const id='9007199254741083';
const make=(id,title,when,status='scheduled')=>({id,title,when,status,kind:'operation',op_type:'quick_post'});
const upcoming=[
  ...Array.from({length:12},(_,n)=>make(n+1,'Сегодня '+n,'2026-12-05T19:20Z')),
  ...Array.from({length:15},(_,n)=>make(20+n,'Завтра '+n,'2026-12-06T09:00Z')),
  ...Array.from({length:20},(_,n)=>make(40+n,'Позже '+n,'2026-12-07T09:00Z')),
  make(81,'Выполняется сейчас','2026-12-05T18:00Z','running'),
  make(82,'Приостановленная публикация','2026-12-05T18:00Z','paused'),
];
Object.assign(upcoming[0],{editable:true,repeat_min:360,edit_revision:'fixture'});
const bad={...make(id,'Частичный выпуск','2026-12-04T19:00Z','partial'),
  result:{error:'Два канала не подтвердили результат',total:3,done:1}};
const hist=[make(80,'Доставленный выпуск','2026-12-04T20:00Z','done'),bad,
  {...make(79,'Пропущенный выпуск','2026-12-04T18:00Z','missed'),kind:'broadcast'}];
const snapshot={upcoming,history:hist,counts:{upcoming:55,next_24h:27,recurring:0},
  page:{total:43,has_more:true}};
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',source,output]);
  browser=await(await chromiumOf()).launch(LAUNCH);
  for(const [width,theme] of [320,390,1280].flatMap(w=>['dark','light'].map(t=>[w,t]))) {
    const page=await browser.newPage({viewport:{width,height:844},isMobile:width<500,
      timezoneId:'Europe/Kyiv',serviceWorkers:'block'});
    await page.clock.setFixedTime(now);
    page.setDefaultTimeout(7500);
    let detail=[], errors=[], writes=[], requests=[], nextFail=false, oldReply, staleNext=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.hostname!=='calendar.fixture')return route.abort();
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')) {
        if(req.method()!=='GET' && !['auth','url_ticket','organism/pending_open'].some(x=>p==='/api/miniapp/'+x)) writes.push(p);
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p==='/api/miniapp/planner'){
          requests.push(u.searchParams.get('limit'));
          if(nextFail){return route.fulfill({status:503,json:{error:'Календарь временно недоступен'}});}
          if(staleNext){staleNext=false;await new Promise(r=>oldReply=r);return route.fulfill({json:{
            ...snapshot,upcoming:[make(91,'Устаревшая строка','2026-12-05T19:20Z')],history:[]}});}
          return route.fulfill({json:{...snapshot,
            history:u.searchParams.get('limit')==='60'?[...hist,make(78,'Более ранняя ошибка','2026-12-03T18:00Z','failed')]:hist,
            page:{...snapshot.page,has_more:u.searchParams.get('limit')!=='60'}}});
        }
        if(p==='/api/miniapp/operation/'+id){
          detail.push(p);
          return route.fulfill({json:{operation_id:id,label:'Частичный выпуск',status:'partial',op_type:'quick_post',total_items:3,done_items:1}});
        }
        return route.fulfill({json:{ok:true,logs:[]}});
      }
      const f=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
      if(!f.startsWith(output+path.sep)||!fs.existsSync(f))return route.fulfill({status:404});
      return route.fulfill({path:f,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(f)]});
    });
    await page.addInitScript(color=>{
      if(window.top!==window.self)return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'Тест'}},colorScheme:color,
        themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBottomBarColor:noop,setBackgroundColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:fn=>window.fixtureBack=fn}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },theme);
    await page.goto('http://calendar.fixture/miniapp/');
    await page.evaluate(()=>{openPlanner();});
    const screen=page.locator('#s-planner'), panel=screen.locator('#plBody');
    await panel.getByText('Сегодня 0',{exact:!process.env.PLANNER_BEFORE}).first().waitFor();
    const distance=async loc=>loc.first().evaluate(e=>Math.round(e.getBoundingClientRect().top-
      e.closest('.screen').querySelector('.hdr').getBoundingClientRect().bottom));
    if(process.env.PLANNER_BEFORE){
      const before=await distance(panel.getByText('Частичный выпуск',{exact:false}).first());
      assert.equal(await panel.getByRole('button',{name:'Проблемы',exact:true}).count(),0);
      console.log(`Before ${width} ${theme}: partial result ${before}px below header`);
      if(width===390&&theme==='dark'&&process.env.PLANNER_SHOTS)await page.screenshot({path:path.join(process.env.PLANNER_SHOTS,'before.png')});
      await page.close();continue;
    }
    assert.equal(await panel.getByText('Частичный выпуск',{exact:true}).count(),0);
    assert.equal(await panel.getByText('Приостановленная публикация',{exact:true}).count(),0);
    assert.equal(await panel.getByText(/Не все будущие запуски загружены/).count(),1);
    await panel.getByRole('button',{name:'Сегодня',exact:true}).click();
    assert.equal(await panel.locator('.pl-agenda-row').count(),12);
    await panel.getByRole('button',{name:'Изменить'}).click();
    const modal=page.locator('#plMbg');
    assert.equal(await modal.locator('#plRepeat').inputValue(),'360');
    assert.equal(await modal.locator('#plWhen').inputValue(),'2026-12-05T21:20');
    await modal.getByRole('button',{name:'Закрыть'}).click();
    await panel.getByRole('combobox',{name:'Дата'}).selectOption({label:'Завтра'});
    assert.equal(await panel.locator('.pl-agenda-row').count(),15);
    await panel.getByRole('button',{name:'В работе',exact:true}).click();
    await panel.getByRole('heading',{name:'Выполняются'}).waitFor();
    await panel.getByRole('heading',{name:'На паузе'}).waitFor();
    assert.equal(await panel.locator('.pl-agenda-row').count(),2);
    const issues=panel.getByRole('button',{name:'Проблемы',exact:true});
    await issues.focus();
    await issues.press('Enter');
    assert.equal(await issues.evaluate(e=>document.activeElement===e),true);
    const failure=panel.getByText('Частичный выпуск',{exact:true});
    await failure.waitFor();
    assert.equal(await panel.getByText('Доставленный выпуск',{exact:true}).count(),0);
    assert.equal(await panel.locator('.pl-agenda-row').count(),2);
    const after=await distance(failure);
    if(width===390&&theme==='dark'&&process.env.PLANNER_SHOTS)await page.screenshot({path:path.join(process.env.PLANNER_SHOTS,'after.png')});
    const row=panel.locator('.pl-agenda-row').filter({has:page.getByText('Частичный выпуск',{exact:true})});
    await row.getByRole('button',{name:'Подробнее'}).click();
    await page.locator('#opdetTitle').getByText('Частичный выпуск · #'+id,{exact:true}).waitFor();
    assert.deepEqual(detail,['/api/miniapp/operation/'+id]);
    await page.evaluate(()=>window.fixtureBack());
    await failure.waitFor();
    assert.equal(await issues.getAttribute('aria-pressed'),'true');
    await panel.getByRole('button',{name:'Загрузить ещё из истории'}).click();
    await panel.getByText('Более ранняя ошибка',{exact:true}).waitFor();
    assert.deepEqual(requests.slice(0,2),['30','60']);
    nextFail=true;
    await page.evaluate(()=>{openPlanner();});
    await panel.getByText('Календарь временно недоступен',{exact:false}).waitFor();
    nextFail=false;
    await panel.getByRole('button',{name:'Повторить',exact:false}).click();
    await failure.waitFor();
    assert.equal(await issues.getAttribute('aria-pressed'),'true');
    staleNext=true;
    await page.evaluate(()=>{openPlanner();});
    for(let i=0;i<60&&!oldReply;i++)await page.waitForTimeout(30);
    assert.ok(oldReply);
    await page.evaluate(()=>openPlanner());
    const staleResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/miniapp/planner');
    oldReply();
    await staleResponse;
    await page.waitForTimeout(100);
    assert.equal(await failure.isVisible(),true);
    assert.equal(await panel.getByText('Устаревшая строка',{exact:true}).count(),0);
    await panel.getByRole('button',{name:'По датам',exact:true}).click();
    assert.equal(await panel.getByRole('combobox',{name:'Дата'}).inputValue(),'2026-12-6');
    assert.equal(await panel.locator('.pl-agenda-row').count(),15);
    assert.ok(await screen.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
    assert.deepEqual(writes,[]);
    assert.deepEqual(errors,[]);
    console.log(`After ${width} ${theme}: partial result ${after}px below header; local dates, pause, exact ID, back, paging, retry, race`);
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(output,{recursive:true,force:true});
}
