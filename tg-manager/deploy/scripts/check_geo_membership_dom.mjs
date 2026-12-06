import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fs.mkdtempSync(path.join(os.tmpdir(),'geo-members-'));
let browser;
try{
  execFileSync(process.env.PYTHON||'python3',['-c',
   'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',root]);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for(const [width,theme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
    const page=await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(8000);
    const errors=[], writes=[];
    const plan=93, nextPlan=94;
    let revision='a'.repeat(64), applied=false, stale=true, releaseSearch, livePage=0;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.hostname!=='fixture.test')return route.abort();
      const p=u.pathname;
      if(p.endsWith('telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'stub',user_id:1}});
        if(p.endsWith('/ecosystem/members')){
          assert.equal(p,'/api/miniapp/global_presence/93/ecosystem/members');
          writes.push(req.postDataJSON());
          if(stale){
            stale=false;
            revision='b'.repeat(64);
            return route.fulfill({status:412,json:{error:'Список ресурсов изменился'}});
          }
          assert.equal(req.postDataJSON().revision,revision);
          applied=true;
          return route.fulfill({json:{added:402}});
        }
        if(p.endsWith('/'+plan)||p.endsWith('/'+nextPlan)){
          const shared=p.endsWith('/'+nextPlan);
          const query=u.searchParams.get('q'), link=u.searchParams.get('link');
          if(query==='старый')await new Promise(r=>{releaseSearch=r;});
          if(query==='живой фильтр' && u.searchParams.get('offset')==='1') livePage++;
          const moving=query==='живой фильтр';
          const narrowed=!!(query||link);
          const match=query==='Львів' && link!=='missing';
          return route.fulfill({json:{
            plan:{id:shared?nextPlan:plan,status:'done',asset_type:'channel',name_pattern:'Фикстура',geo_selection:{channel_source:'mixed'}},
            ecosystem_destination:'9007199254741987',ecosystem_name:'Гео-сеть',
            ecosystem_membership:{linked:applied?502:100,missing:applied?0:402,unavailable:4,revision,shared},
            targets_page:{revision:moving?(livePage?'d':'c').repeat(64):null},
            targets_total:moving?(livePage?1:2):narrowed?(match?1:0):507,
            targets:moving?[{id:livePage?2:1,city:'Львів',status:'done',
              planned_name:livePage?'Остался в фильтре':'Ушёл из фильтра'}]:narrowed?(match?[{city:'Львів',status:'done',planned_name:'Регіон_100%',
              ecosystem_link:'linked'}]:[]):[{city:'Прага',status:'done',planned_name:'Свой канал',source:'existing',
                      ecosystem_link:applied?'linked':'missing'},
                     {city:'Брно',status:'done',planned_name:'Новый канал',ecosystem_link:'unavailable'}],
          }});
        }
        if(req.method()!=='GET' && !['/api/miniapp/organism/pending_open','/api/miniapp/url_ticket'].includes(p))
          throw Error('Unexpected mutation '+p);
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const candidate=[path.resolve(root,name),path.resolve('mini_app',name)].find(f=>fs.existsSync(f));
      if(!candidate)return route.fulfill({status:404});
      return route.fulfill({path:candidate,contentType:{'.html':'text/html','.css':'text/css','.js':'application/javascript'}[path.extname(candidate)]});
    });
    await page.addInitScript(theme=>{
      if(window.top!==window.self)return;
      const noop=()=>{};
      window.__lzNoIdle=true;
      const wa={initData:'stub',initDataUnsafe:{user:{id:1}},colorScheme:theme,themeParams:{},platform:'android',version:'8.0',
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        showConfirm:(msg,cb)=>{window.membersConfirm={msg,cb};},BackButton:{show:noop,hide:noop,onClick:noop},HapticFeedback:{impactOccurred:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','stub');
    },theme);
    await page.goto('http://fixture.test/miniapp/');
    const first='Гео-план';
    const open=id=>page.evaluate(([id,title])=>openGpDetail(id,title),[id,id===plan?first:'Общая сеть']);
    await open(plan);
    const body=page.locator('#s-gpdetail.show #gpdetail-body');
    const repair=body.getByRole('button',{name:'Связать готовые ресурсы'});
    await body.getByText('В экосистеме: 100 · Без связи: 402 · Недоступно в каталоге: 4').waitFor();
    await body.getByText('Без связи с экосистемой',{exact:true}).waitFor();
    await body.getByText('Недоступен в каталоге',{exact:true}).waitFor();
    assert.ok(await repair.evaluate(el=>el.offsetHeight>=44));
    assert.equal(await body.getByText('Цели (показаны 2 из 507)').count(),1);
    const shots=process.env.GEO_MEMBERS_SHOTS;
    if(shots){
      fs.mkdirSync(shots,{recursive:true});
      await page.screenshot({path:path.join(shots,'geo-members-'+width+'.png')});
    }
    const reply=async accept=>{
      await page.waitForFunction(()=>window.membersConfirm?.cb);
      await page.evaluate(accept=>{
        const dialog=window.membersConfirm;
        window.membersConfirm=null;
        if(!dialog.msg.includes('В Telegram ничего не изменится.'))throw Error('unclear confirmation');
        dialog.cb(accept);
      },accept);
    };
    await repair.press('Enter');
    await reply(false);
    assert.deepEqual(writes,[]);
    // Accepting a confirmation from a departed card must not write.
    await repair.click();
    await page.waitForFunction(()=>window.membersConfirm?.cb);
    await open(nextPlan);
    await body.getByText('Связи общей экосистемы проверяются вручную.').waitFor();
    await reply(true);
    assert.deepEqual(writes,[]);
    assert.equal(await repair.count(),0);
    await open(plan);
    await repair.click();
    await reply(true);
    await body.locator('button[onclick*="'+'b'.repeat(64)+'"]').waitFor();
    assert.deepEqual(writes,[{revision:'a'.repeat(64)}]);
    await repair.click();
    await reply(true);
    await body.getByText('В экосистеме: 502 · Без связи: 0 · Недоступно в каталоге: 4').waitFor();
    await body.getByText('В экосистеме',{exact:true}).waitFor();
    assert.deepEqual(writes,[{revision:'a'.repeat(64)},{revision:'b'.repeat(64)}]);
    assert.equal(await repair.count(),0);
    const search=page.getByRole('searchbox',{name:'Поиск по целям плана'});
    const scope=page.getByRole('combobox',{name:'Связь с экосистемой'});
    await search.fill('старый');
    await search.press('Enter');
    for(let i=0;!releaseSearch&&i<80;i++)await page.waitForTimeout(25);
    assert.ok(releaseSearch);
    await search.fill('Львів');
    await search.press('Enter');
    await body.getByText('Регіон_100%',{exact:false}).waitFor();
    const late=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='старый');
    releaseSearch();
    await (await late).finished();
    await body.getByText('Цели (показаны 1 из 1)').waitFor();
    await scope.selectOption('missing');
    await body.getByText('Ничего не найдено').waitFor();
    await scope.selectOption('linked');
    await body.getByText('Регіон_100%',{exact:false}).waitFor();
    await scope.selectOption('');
    await search.fill('живой фильтр');
    await search.press('Enter');
    await body.getByText('Ушёл из фильтра',{exact:false}).waitFor();
    await body.locator('button[onclick*="openGpDetailMore"]').click();
    await body.getByText('Остался в фильтре',{exact:false}).waitFor();
    assert.equal(await body.getByText('Ушёл из фильтра',{exact:false}).count(),0);
    assert.equal(livePage,1);
    assert.equal(await search.inputValue(),'живой фильтр');
    await open(nextPlan);
    await body.getByText('Цели (показаны 2 из 507)').waitFor();
    assert.equal(await search.inputValue(),'');
    assert.equal(await scope.inputValue(),'');
    assert.equal(writes.length,2);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,theme,startedOps:0,linked:502,staleRecovered:true}));
    await page.close();
  }
}finally{
  if(browser)await browser.close();
  fs.rmSync(root,{recursive:true,force:true});
}
