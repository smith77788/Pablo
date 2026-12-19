// Production lazy build; all responses synthetic and all external requests blocked.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const output = fs.mkdtempSync(path.join(os.tmpdir(), 'infr-operation-journal-'));
let browser;
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[2], sys.argv[1])', output, process.env.OP_VIEW_SOURCE || "mini_app"]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  const packets=process.env.OP_JOURNAL_PACKETS_ONLY;
  const sizes=packets==='side-scope'?[[1280,'dark']]:packets?((packets.startsWith('retention')||['export-scope','read-scope','metadata-scope','live-scope','menu-scope','row-scope','executor-stop-scope','cancel-consent','transition-scope','clone-scope','retry-card-scope'].includes(packets))?[[320,'dark'],[390,'light'],[1280,'dark']]:[[320,'dark'],[390,'light']]).filter(([w])=>!process.env.OP_JOURNAL_PACKET_WIDTH||String(w)===process.env.OP_JOURNAL_PACKET_WIDTH):[320,390,1280].flatMap(w=>['dark','light'].map(theme=>[w,theme]));
  for (const [width, theme] of sizes) {
    const page = await browser.newPage({viewport:{width, height:844}, serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    page.on('pageerror', error => errors.push(error.message));

    const base=process.env.OP_VIEW_BASE === '1';
    let mode='', reads22=0, writes=0, authReads=0;
    const sideReads=[], liveReads=[];
    let releaseSide, markSideHeld;
    const sideHeld=new Promise(r=>{markSideHeld=r});
    const sideRelease=new Promise(r=>{releaseSide=r});
    let holdJournal=false;
    const packetReads=[];
    let pages=0, filters=0, tickets=0, releaseTicket, gotTicket;
    const ticketHeld=new Promise(r=>{gotTicket=r});
    const ticketRelease=new Promise(r=>{releaseTicket=r});
    let holdDetail=false, releaseDetail, gotDetail;
    const stopRequests=[];
    let cancelOpsReads=0, holdCancelList=false, gotCancelList, releaseCancelList;
    const cancelListHeld=new Promise(r=>{gotCancelList=r});
    const cancelListRelease=new Promise(r=>{releaseCancelList=r;});
    let releaseStop, gotStop;
    const stopHeld=new Promise(r=>{gotStop=r});
    const stopRelease=new Promise(r=>{releaseStop=r;});
    const detailHeld=new Promise(r=>{gotDetail=r});
    const detailRelease=new Promise(r=>{releaseDetail=r});
    const exact='9007199254741007';
    const longReason='Ограничение операции; '+ 'Україна'.repeat(36)+'\n<sample>не разметка</sample>';
    let resumeFilter, gotFilter;
    const filterOnWire=new Promise(r=>{gotFilter=r});
    const blockedFilter=new Promise(r=>{resumeFilter=r});
    let releaseSlow;
    let gotSlow;
    const slowArrived=new Promise(r=>{gotSlow=r});
    const delayed=new Promise(r=>{releaseSlow=r});
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url());
      if(url.hostname!=='inventory.test')return route.abort();
      const p=url.pathname;
      if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
      if(p.startsWith('/api/')){
        if (req.method() !== 'GET' && /\/operations?\b/.test(p)) writes++;
        if(p==='/api/miniapp/url_ticket'&&['export-scope','menu-scope'].includes(packets)&&req.postDataJSON()?.path==='/api/miniapp/operation/22/log.csv'){
          assert.deepEqual(req.postDataJSON(),{path:'/api/miniapp/operation/22/log.csv'});
          if(++tickets===2){gotTicket();await ticketRelease;}
          return route.fulfill({json:{ticket:'test-only-'+tickets}});
        }
        if(p==='/api/miniapp/auth'){authReads++;return route.fulfill({json:{token:'stub-a',user_id:1}});}
        if(packets==='cancel-consent' && p==='/api/miniapp/operations'){
          cancelOpsReads++;
          if(holdCancelList && !url.searchParams.get('q')) {
            gotCancelList(); await cancelListRelease;
            return route.fulfill({status:403,json:{paywall:true,message:'Отказ старого среза'}});
          }
          return route.fulfill({json:{operations:[{id:22,
            label:url.searchParams.get('q')?'Новый срез операций':
              stopRequests.length?'После отмены из карточки':'До отмены из карточки',
            status:stopRequests.length?'cancelled':'running'}]}});
        }
        if(packets==='clone-scope'&&p.endsWith('/operation/23'))
          return route.fulfill({json:{id:23,label:'Новая синтетическая копия',status:'pending',
            lifecycle:'waiting',total_items:1,done_items:0,op_type:'check_accounts_health'}});
        if(packets==='clone-scope'&&p.endsWith('/operation/23/log'))
          return route.fulfill({json:{logs:[],total:0}});
        if(packets==='clone-scope'&&p.endsWith('/editable')){
          if(width===320){gotStop();await stopRelease;}
          return route.fulfill({json:{can_clone:true,fields:[{key:'text',kind:'text',label:'Текст',value:'Синтетическая правка'}],total_items:1}});
        }
        if(packets==='clone-scope'&&p.endsWith('/clone')){
          stopRequests.push([p,req.headers().authorization,req.postDataJSON()]);
          if(width===1280){gotStop();await stopRelease;}
          return route.fulfill({json:{new_id:23}});
        }
        if(packets==='retry-card-scope'&&p.endsWith('/retry')){
          stopRequests.push([p,req.headers().authorization]);
          if(width===1280&&stopRequests.length===2)return route.fulfill({json:{ok:true}});
          if(width===1280&&stopRequests.length>2)return route.fulfill({status:401,json:{message:'Истёкший вход'}});
          if(width!==320){gotStop();await stopRelease;}
          return width===390
            ? route.fulfill({status:403,json:{paywall:true,message:'Отказ прежнего повтора'}})
            : route.fulfill({json:{ok:true,new_id:23}});
        }
        if(packets==='transition-scope' && /\/(pause|resume|run_now)$/.test(p)){
          stopRequests.push([p,req.headers().authorization]);
          if(width===390){gotStop();await stopRelease;return route.fulfill({status:403,json:{paywall:true,message:'Отказ прежней карточки'}});}
          return route.fulfill({json:{ok:true,message:p.endsWith('/pause')?'Пауза запрошена, текущий проход завершится':'Переход принят в тесте'}});
        }
        if(packets==='transition-scope' && p==='/api/miniapp/operations'){
          cancelOpsReads++;
          return route.fulfill({json:{operations:[{id:22,label:stopRequests.length?'После запуска':'До запуска',status:'pending'}]}});
        }
        if(packets==='cancel-consent'&&p.endsWith('/cancel')){
          stopRequests.push([p,req.headers().authorization]);
          if(width===1280) {
            gotStop(); await stopRelease;
            return route.fulfill({status:403,json:{paywall:true,message:'Прежний отказ отмены'}});
          }
          return route.fulfill({json:{ok:true}});
        }
        if(packets==='executor-stop-scope'&&p.endsWith('/stop_accounts')){
          stopRequests.push([p,req.headers().authorization,req.postDataJSON()]);
          if(width===1280) {
            gotStop(); await stopRelease;
            return route.fulfill({status:403,json:{paywall:true,message:'Прежний отказ остановки'}});
          }
          return route.fulfill({json:{message:'Отмеченный исполнитель снят'}});
        }
        if(packets==='side-scope'&&p==='/api/miniapp/operations'&&url.searchParams.get('limit')==='40'){
          const bearer=req.headers().authorization;
          sideReads.push(bearer);
          if(bearer==='Bearer stub-c'){markSideHeld();await sideRelease;}
          const labels={'Bearer stub-a':'Боковой список A','Bearer stub-b':'Боковой список B',
            'Bearer stub-c':'Запоздалый список C','Bearer stub-d':'Боковой список D'};
          return route.fulfill({json:{operations:[{id:22,label:labels[bearer],status:'done'}]}});
        }
        if(packets==='live-scope'&&p.endsWith('/operation/22')&&url.searchParams.get('view')==='live'){
          liveReads.push(req.headers().authorization);
          if(liveReads.length===1){
            gotDetail();await detailRelease;
            if(width===390)return route.fulfill({status:401,json:{error:'Прежний сеанс'}});
            if(width===1280)return route.fulfill({status:403,json:{paywall:true,message:'Прежний пейволл'}});
            return route.fulfill({json:{id:22,status:'done',lifecycle:'done'}});
          }
          return route.fulfill({json:{id:22,status:'running',lifecycle:'running',
            active_wait:{kind:'local_wait',until:'2099-01-01T00:00:00Z'}}});
        }
        if(p.endsWith('/operation/'+exact)) return route.fulfill({json:{id:Number(exact),operation_id:exact,label:'Точный журнал',status:'done',op_type:'test'}});
        if(p.endsWith('/operation/'+exact+'/log')) return route.fulfill({json:{logs:[{id:23,target:'Точный адрес',status:'ok'}],total:1}});
        const m=p.match(/operation\/(11|22)(\/log)?$/);
        if(m) {
          const id=Number(m[1]);
          if(m[2]){
            if(id===11){gotSlow();await delayed;}
            if(packets==='retention-card' && id===22) {
              packetReads.push(['unexpected',0]);
              return route.fulfill({status:503,json:{error:'Журнал недоступен'}});
            }
            if(mode==='fail'||mode.startsWith('card-no-journal'))return route.fulfill({status:503,json:{error:'Журнал недоступен'}});
            if(mode==='expired')return route.fulfill({json:{logs:[],total:0,journal_pruned:true}});
            if(packets==='row-scope')return route.fulfill({json:{logs:[
              {id:33,target:'Сохранённая запись',status:'error',message:'Первая причина'},
              {id:34,target:'Вторая запись',status:'error',message:'Вторая причина'}],
              total:2,counts:{error:2}}});
            if(mode==='new-empty')return route.fulfill({json:{logs:[],total:0,journal_pruned:false}});
            if(mode==='counts'){
              const filter=url.searchParams.get('status'), counts={ok:1,error:3,info:1,skipped:2,unknown:1};
              const logs=[{target:'Точное событие',status:'info'},{target:'Новая ошибка',status:'error',message:longReason},
                {target:'Ошибка из старого журнала',status:'FAILED',message:'Вторая причина'},{target:'Старая запись об ошибке',status:'fail'}];
              const matching=filter==='error'?logs.slice(1):filter==='info'?logs.slice(0,1):logs;
              return route.fulfill({json:{logs:matching,total:8,counts}});
            }
            const q=url.searchParams.get('q');
            if(packets&&id===22){
              const off=Number(url.searchParams.get('offset'));
              packetReads.push([q,off]);
              if(packets==='read-scope'){
                if(holdJournal){
                  gotFilter(); await blockedFilter;
                  if(width===390) return route.fulfill({status:401,json:{error:'Старая авторизация'}});
                  return route.fulfill({json:{logs:[{id:77,target:'Запись старого сеанса',status:'error'}],
                    total:3,counts:{error:3},page:{offset:off,has_more:off===0}}});
                }
                const later=req.headers().authorization==='Bearer stub-b';
                return route.fulfill({json:{logs:[{id:33,target:later?'Запись текущего сеанса':'Сохранённая запись',
                  status:'error'}],total:later?1:3,counts:{error:later?1:3},page:{offset:off,has_more:!later}}});
              }
              if(packets==='retention'){
                const ordinary={target:'Сохранённая запись',status:'error',message:'Синтетическая причина'};
                if(width===1280 || q==='истёкший срез')
                  return route.fulfill({json:{logs:[{...ordinary,target:'Остаток старого журнала'}],
                    total:1,counts:{error:1},journal_pruned:true,page:{offset:off,has_more:false}}});
                if(off){
                  gotFilter();await blockedFilter;
                  return route.fulfill({json:{logs:[],total:0,counts:{},journal_pruned:true,page:{offset:off,has_more:false}}});
                }
                return route.fulfill({json:{logs:[ordinary],total:3,counts:{error:3},journal_pruned:false,page:{offset:0,has_more:true}}});
              }
              if(packets==='export-scope'||packets==='menu-scope')
                return route.fulfill({json:{logs:[{id:33,target:'Сохранённая запись',status:'error'}],total:1,counts:{error:1}}});
              if(q==='нет совпадений'){
                if(++filters===1)return route.fulfill({json:{total:0,counts:{}}});
                if(filters===2)return route.fulfill({json:{logs:[null],total:1}});
                if(filters===3)return route.fulfill({json:{logs:[],total:'0',counts:{}}});
                if(filters===4)return route.fulfill({json:{logs:[],total:0,counts:{unsupported:0}}});
                return route.fulfill({json:{logs:[],total:0,counts:{}}});
              }
              const row={id:33,target:'Сохранённая запись',status:'ok'};
              if(!off)return route.fulfill({json:{logs:[row],total:3,counts:{ok:3}}});
              if(++pages===1)return route.fulfill({json:{total:1,counts:{ok:1}}});
              if(pages===2)return route.fulfill({json:{logs:[{id:34,target:'Чужое смещение',status:'ok'}],total:2,counts:{ok:2},page:{offset:0,has_more:false}}});
              return route.fulfill({json:{logs:[{id:34,target:'Догруженная запись',status:'ok'}],total:3,counts:{ok:3},page:{offset:1,has_more:true}}});
            }
            if(q==='старый'){gotFilter();await blockedFilter;}
            return route.fulfill({json:{logs:[{id,target:q||('Событие '+id),status:'ok',
              message:'Полная запись '+id,created_at:'2026-12-04T00:00:00Z'}],total:1}});
          }
          if(id===22)reads22++;
          if(packets==='clone-scope')return route.fulfill({json:{id,label:'Синтетическая операция '+id,
            status:'done',lifecycle:'done',total_items:1,done_items:1,op_type:'check_accounts_health'}});
          if(packets==='retry-card-scope')return route.fulfill({json:{id,label:'Контроль повтора '+id,
            status:'failed',lifecycle:'failed',total_items:1,done_items:0,err_cnt:1,op_type:'check_accounts_health'}});
          if(packets==='transition-scope'){
            const status=width===320?'running':width===390?'paused':'pending';
            return route.fulfill({json:{id,label:'Переход '+id,status,lifecycle:status==='pending'?'waiting':status,
              total_items:2,scheduled_for:width===1280&&!stopRequests.length?'2099-10-01T01:00:00Z':null,
              op_type:'check_accounts_health',done_items:0}});
          }
          if(packets==='cancel-consent')return route.fulfill({json:{id,label:'Контроль '+id,
            status:'running',lifecycle:'running',op_type:'check_accounts_health',total_items:2,done_items:0,
            screen:{stop_confirm:{title:'Остановить проверку?',targets:'Синтетическая цель',button:'Подтвердить остановку'}}}});
          if(packets==='executor-stop-scope')return route.fulfill({json:{id, label:'Контроль '+id,
            status:'running',lifecycle:'running',op_type:'check_accounts_health',total_items:2,done_items:0,
            executors:[{id:41,name:'Синтетический исполнитель',chosen:true}]}});
          if(packets==='live-scope')return route.fulfill({json:{id,label:'Контроль статуса',status:'running',
            lifecycle:'running',op_type:'test',total_items:2,done_items:0}});

          if(holdDetail&&id===22){
            gotDetail();
            if(packets==='metadata-scope'&&width===1280) return route.fulfill({status:403,
              headers:{'x-fixture-delay-json':'yes'},json:{paywall:true,message:'Старый пейволл'}});
            await detailRelease;
            if(packets==='metadata-scope'){
              if(width===390) return route.fulfill({status:401,json:{error:'Старая авторизация'}});
              return route.fulfill({json:{id,label:'Название старого сеанса',status:'done',op_type:'test'}});
            }
          }
          if(mode.startsWith('card-no-journal')){
            const st=mode.endsWith('-paused')?'paused':'failed';
            return route.fulfill({json:{id,label:'Контроль '+id,status:st,lifecycle:st,
            total_items:4,done_items:1,op_type:'test',targets:null,err_cnt:null,journal_unavailable:true}});
          }
          const label=packets==='metadata-scope' && req.headers().authorization==='Bearer stub-b'
            ?'Название текущего сеанса':'Контроль '+id;
          return route.fulfill({json:{id,label,status:'done',total_items:1,done_items:1,op_type:'test',
            ...(packets==='retention-card' && id===22 ? {journal_pruned:true} : {})}});
        }
        return route.fulfill({json:{ok:true}});
      }
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return route.fulfill({path:file,contentType:types[path.extname(file)]});
    });
    await page.addInitScript(({color,stopScope}) => {
      if (window.top !== window.self) return;
      window.__lzNoIdle = true;
      const noop = () => {};
      window.fixtureExportLinks=[];
      window.open=url=>{window.fixtureExportLinks.push(url);};
      const wa = {showConfirm:(message, complete)=>{ window.fixtureExecutorConfirm={message, complete}; },openLink:url=>{window.fixtureExportLinks.push(url);},initData:'stub', initDataUnsafe:{user:{id:1, first_name:'Test'}}, colorScheme:color,
        themeParams:{}, platform:'android', version:'8.0', ready:noop, expand:noop, onEvent:noop, offEvent:noop,
        setHeaderColor:noop, setBackgroundColor:noop, setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop,notificationOccurred:noop}, BackButton:{show:noop, hide:noop, onClick:fn=>{ window.fixtureTelegramBack=fn; }}};
      if (!stopScope) delete wa.showConfirm;
      Object.defineProperty(window, 'Telegram', {get:() => ({WebApp:wa}), set:noop});
      localStorage.setItem('infragram_session_token','stub');
      Object.defineProperty(navigator,'clipboard',{configurable:true,get:()=>({writeText:async text=>{
        if(window.rejectCopy) throw new Error('permission');
        window.copiedReason=text;
      }})});
    }, {color:theme,stopScope:packets==='executor-stop-scope'});


    await page.goto('http://inventory.test/miniapp/');
    await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
    if(packets==='side-scope'){
      const side=page.locator('#opdetSide');
      const changeProof=b=>page.evaluate(letter=>{
        tg.initData='side-proof-'+letter;
        TK='stub-'+letter; _deviceProof=_editorProof();
      },b);
      await page.waitForFunction(()=>TK==='stub-a' && _deviceProof===_editorProof());
      await page.evaluate(()=>{document.body.classList.add('wide');});
      await page.evaluate(()=>openOpDetail(22));
      await side.getByText('Боковой список A').waitFor();
      await page.evaluate(()=>{const auth=_editorAuth();TK='same-proof-a';auth.token=TK;});
      await page.evaluate(()=>openOpDetail(22));
      await side.getByText('Боковой список A').waitFor();
      assert.deepEqual(sideReads,['Bearer stub-a'],'token renewal lost its own cache');
      await changeProof('b');
      await page.evaluate(()=>openOpDetail(22));
      assert.equal(await side.getByText('Боковой список A').count(),0,'side cache repainted a previous session');
      await side.getByText('Боковой список B').waitFor();
      await changeProof('c');
      const before=reads22;
      await side.getByRole('button',{name:/Боковой список B/}).click();
      assert.match(await side.textContent(),/Сеанс изменился/);
      assert.equal(reads22,before,'retired control navigated');
      await page.evaluate(()=>{void openOpDetail(22);});
      await sideHeld;
      await changeProof('d');
      await page.evaluate(()=>openOpDetail(22));
      await side.getByText('Боковой список D').waitFor();
      const stale=page.waitForResponse(r=>r.url().includes('/operations?limit=40') &&
        r.request().headers().authorization==='Bearer stub-c');
      releaseSide();
      await (await stale).finished();
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      await page.evaluate(()=>openOpDetail(22));
      await side.getByText('Боковой список D').waitFor();
      assert.equal(await side.getByText('Запоздалый список C').count(),0);
      assert.deepEqual(sideReads,['Bearer stub-a','Bearer stub-b','Bearer stub-c','Bearer stub-d']);
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation side cache scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='live-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>{
        const timeout=window.setTimeout;
        window.fixtureOpPolls=[];
        window.setTimeout=function(fn,ms,...args){
          if(ms===8000&&fn.name==='tick'){window.fixtureOpPolls.push(fn);return -313;}
          return timeout.call(this,fn,ms,...args);
        };
      });
      await page.evaluate(()=>openOpDetail(22));
      await page.waitForFunction(()=>window.fixtureOpPolls.length===1);
      const authBefore=authReads;
      await page.evaluate(()=>{window.oldOpPoll=window.fixtureOpPolls.shift()();});
      await detailHeld;
      await page.evaluate(()=>{
        tg.initData='new-fixture-proof';
        TK='stub-b'; _deviceProof=_editorProof();
      });
      releaseDetail();
      await page.evaluate(async()=>{
        await window.oldOpPoll;
        await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      });
      assert.equal(authReads,authBefore,'a retired live read reauthenticated');
      assert.equal(reads22,1,'a retired live read reopened the detail');
      assert.equal(await page.locator('#paywallSheet').count(),0,'retired live read opened a paywall');
      assert.match(await page.locator('#opdetBadge').textContent(),/Выполняется/);
      assert.equal(await page.evaluate(()=>window.fixtureOpPolls.length),0,'old watcher scheduled new poll');
      await page.evaluate(()=>openOpDetail(22));
      await page.waitForFunction(()=>window.fixtureOpPolls.length===1);
      await page.evaluate(()=>{
        const auth=_editorAuth();TK='stub-b-renewed';auth.token=TK;
        return window.fixtureOpPolls.shift()();
      });
      assert.match(await page.locator('#opdetBadge').textContent(),/Внутренняя пауза/);
      assert.deepEqual(liveReads,['Bearer stub-a','Bearer stub-b-renewed']);
      await page.evaluate(()=>{
        tg.initData='third-fixture-proof';
        TK='stub-c'; _deviceProof=_editorProof();
        return window.fixtureOpPolls.shift()();
      });
      assert.deepEqual(liveReads,['Bearer stub-a','Bearer stub-b-renewed'],'retired timer sent a new GET');
      assert.equal(await page.evaluate(()=>window.fixtureOpPolls.length),0);
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation live scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='metadata-scope'){
      const title=page.locator('#opdetTitle'), body=page.locator('#opdetBody');
      holdDetail=true;
      if(width===1280) await page.evaluate(()=>{
        const json=Response.prototype.json;
        let reads=0, resume;
        const held=new Promise(r=>{resume=r;});
        window.releaseFixtureErrorBody=resume;
        Response.prototype.json=function(){
          if(this.headers.get('x-fixture-delay-json')&&++reads===2){
            window.fixtureErrorBodyHeld=true;
            return held.then(()=>json.call(this));
          }
          return json.call(this);
        };
      });
      await page.evaluate(()=>{window.pendingFixtureDetail=openOpDetail(22);});
      await detailHeld;
      if(width===1280) await page.waitForFunction(()=>window.fixtureErrorBodyHeld);
      const before=authReads;
      await page.evaluate(()=>{
        tg.initData='changed-metadata-proof';
        TK='stub-b'; _deviceProof=_editorProof();
      });
      holdDetail=false;
      releaseDetail();
      if(width===1280) await page.evaluate(()=>window.releaseFixtureErrorBody());
      await page.evaluate(()=>window.pendingFixtureDetail);
      assert.equal(await title.textContent(),'Операция #22');
      assert.match(await body.textContent(),/Сеанс изменился. Откройте операцию заново/);
      assert.equal(await body.locator('#opdetJournal').count(),0);
      assert.deepEqual(packetReads,[]);
      assert.equal(authReads,before,'retired card re-authenticated');
      assert.equal(await page.locator('#paywallSheet').count(),0,'retired response opened the paywall');
      await page.evaluate(()=>openOpDetail(22));
      assert.equal(await title.textContent(),'Название текущего сеанса · #22');
      assert.equal(reads22,2);
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation metadata scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='cancel-consent'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      if(width===320) {
        await page.evaluate(()=>{push('s-ops');return loadOps();});
        await page.getByText('До отмены из карточки',{exact:true}).waitFor();
      }
      await page.evaluate(()=>openOpDetail(22));
      const stop=page.getByRole('button',{name:'⏹ Остановить',exact:true});
      const confirm=page.getByRole('dialog',{name:'Остановить проверку?'});
      const yes=confirm.getByRole('button',{name:'Подтвердить остановку'});
      await stop.click();
      await confirm.getByText('Синтетическая цель').waitFor();
      if(width===320){
        await confirm.getByRole('button',{name:'Не сейчас'}).click();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[]);
        assert.equal(reads22,1,'declining action reloaded the detail');
        await stop.click();
        await page.waitForFunction(()=>document.querySelector('.odk-confirm-bg'));
        await page.evaluate(()=>{const scope=_editorAuth();TK='renewed-stub-a';scope.token=TK;});
        await yes.click();
        await page.waitForFunction(()=>document.body.textContent.includes('Отмена принята'));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/cancel','Bearer renewed-stub-a']]);
        await page.waitForFunction(()=>document.getElementById('opsList').textContent.includes('После отмены из карточки'));
        await page.evaluate(()=>back());
        await page.locator('#s-ops.show').getByText('После отмены из карточки',{exact:true}).waitFor();
        assert.equal(cancelOpsReads,2);

        await page.evaluate(()=>openOpDetail(22));
        await stop.click();
        holdCancelList=true;
        await yes.click();
        await cancelListHeld;
        await page.evaluate(()=>{OPS_SEARCH='новый срез';void loadOps();});
        await page.waitForFunction(()=>document.getElementById('opsList').textContent.includes('Новый срез операций'));
        const oldList=page.waitForResponse(r=>r.status()===403&&r.url().includes('/api/miniapp/operations?'));
        releaseCancelList();
        await (await oldList).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal(await page.locator('#paywallSheet').count(),0,'superseded list response opened a paywall');
        assert.match(await page.locator('#opsList').textContent(),/Новый срез операций/);

      } else if(width===390){
        await page.evaluate(()=>{tg.initData='new-fixture-proof';TK='stub-b';_deviceProof=_editorProof();});
        await yes.click();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[],'old card transferred consent to new proof');
        assert.equal(reads22,1,'obsolete consent reloaded the detail');
      } else {
        await yes.click();
        await stopHeld;
        await page.evaluate(()=>push('s-ops'));
        const received=page.waitForResponse(r=>r.url().endsWith('/cancel'));
        releaseStop();
        await (await received).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/cancel','Bearer stub-a']]);
        assert.equal(await page.locator('#paywallSheet').count(),0,'late old cancellation failure opened paywall');
        assert.equal(reads22,1,'late old cancellation failure reopened the detail');
        assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-ops');
      }
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation cancellation scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='clone-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>openOpDetail(22));
      await page.getByRole('button',{name:/Повторить с правками/}).click();
      const modal=page.locator('#mo-op-clone');
      if(width===320){
        await stopHeld;
        await page.evaluate(()=>push('s-ops'));
        const settled=page.waitForResponse(r=>r.url().endsWith('/editable'));
        releaseStop(); await (await settled).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal(await modal.count(),0,'late editable response reopened a retired form');
      } else if(width===390){
        await modal.locator('#opc-text').waitFor();
        await modal.locator('#opc-go').evaluate(el=>{
          tg.initData='new-fixture-proof';TK='stub-b';_deviceProof=_editorProof();
          el.click();
          window.dispatchEvent(new Event('focus'));
        });
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[],'old edited form submitted under a different proof');
        assert.equal(await modal.count(),0,'old fields remained after editor proof changed');
        await page.evaluate(()=>openOpDetail(22));
        await page.getByRole('button',{name:/Повторить с правками/}).click();
        await modal.locator('#opc-text').waitFor();
        await page.evaluate(()=>{
          tg.initData='third-fixture-proof';TK='stub-c';_deviceProof=_editorProof();
          window.dispatchEvent(new Event('focus'));
        });
        assert.equal(await modal.count(),0,'focus did not retire a displayed form after proof change');
        assert.deepEqual(stopRequests,[]);
      } else {
        await modal.locator('#opc-text').fill('Другая синтетическая правка');
        await page.evaluate(()=>{const scope=_editorAuth();TK='renewed-stub-a';scope.token=TK;});
        await modal.locator('#opc-go').click();
        await stopHeld;
        await page.evaluate(()=>push('s-ops'));
        const settled=page.waitForResponse(r=>r.url().endsWith('/clone'));
        releaseStop(); await (await settled).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/clone','Bearer renewed-stub-a',
          {changes:{text:'Другая синтетическая правка'}}]]);
        assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-ops','late receipt displaced the current screen');
        assert.equal(await modal.count(),0);
        await page.evaluate(()=>openOpDetail(22));
        await page.getByRole('button',{name:/Повторить с правками/}).click();
        await modal.locator('#opc-text').fill('Следующая синтетическая правка');
        await modal.locator('#opc-go').click();
        await page.waitForFunction(()=>String(OPDET_SCREEN?.id)==='23');
        assert.deepEqual(stopRequests[1],['/api/miniapp/operation/22/clone','Bearer renewed-stub-a',
          {changes:{text:'Следующая синтетическая правка'}}]);
        assert.equal(stopRequests.length,2);
        assert.equal(await modal.count(),0);
      }
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation clone scope at '+width+'px');
      await page.close();
      continue;
    }

    if(packets==='retry-card-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>{push('s-ops');return openOpDetail(22);});
      const retry=page.getByRole('button',{name:'↺ Повторить',exact:true});
      if(width===320){
        await retry.evaluate(el=>{tg.initData='other-fixture-proof';TK='stub-b';_deviceProof=_editorProof();el.click();});
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[],'old repeat button admitted a write with the new proof');
      } else {
        if(width===1280)await page.evaluate(()=>{const s=_editorAuth();TK='renewed-stub-a';s.token=TK;});
        await retry.click();
        await stopHeld;
        if(width===390){
          await page.evaluate(()=>{push('s-ops');tg.initData='other-fixture-proof';TK='stub-b';_deviceProof=_editorProof();});
        } else {
          assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-opdetail','repeat closed the card before its receipt');
          await page.evaluate(()=>{void opDetAct('retry',22);});
        }
        const settled=page.waitForResponse(r=>r.url().endsWith('/retry'));
        releaseStop(); await (await settled).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/retry',width===390?'Bearer stub-a':'Bearer renewed-stub-a']]);
        assert.equal(await page.locator('#paywallSheet').count(),0,'old repeat denial opened the paywall');
        assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-ops');
        if(width===1280){
          await page.evaluate(()=>openOpDetail(22));
          await retry.click();
          await page.getByText(/Результат повтора не подтверждён/).waitFor();
          assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-opdetail');
          const beforeAuth=authReads;
          await retry.click();
          await page.getByText(/Вход истёк/).waitFor();
          assert.equal(authReads,beforeAuth);
          assert.equal(stopRequests.length,3,'current 401 must not replay the write');
          assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-opdetail');
        }
      }
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified card retry scope at '+width+'px');
      await page.close();
      continue;
    }

    if(packets==='transition-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>{push('s-ops');return loadOps();});
      await page.getByText('До запуска',{exact:true}).waitFor();
      await page.evaluate(()=>openOpDetail(22));
      const listBaseline=cancelOpsReads, detailBaseline=reads22;
      if(width===320){
        const pause=page.getByRole('button',{name:/Приостановить/});
        await pause.evaluate(el=>{tg.initData='new-fixture-proof';TK='stub-b';_deviceProof=_editorProof();el.click();});
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[],'stale pause admitted under a replacement proof');
        assert.equal(reads22,detailBaseline);
        await page.evaluate(()=>openOpDetail(22));
        await pause.click();
        await page.waitForFunction(()=>document.body.textContent.includes('Пауза запрошена, текущий проход завершится'));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/pause','Bearer stub-b']]);

      } else if(width===390){
        await page.getByRole('button',{name:/Продолжить/}).click();
        await stopHeld;
        await page.evaluate(()=>back());
        const listAfterBack=cancelOpsReads;
        const received=page.waitForResponse(r=>r.url().endsWith('/resume'));
        releaseStop(); await (await received).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/resume','Bearer stub-a']]);
        assert.equal(await page.locator('#paywallSheet').count(),0,'late resume denial opened paywall');
        assert.equal(reads22,detailBaseline);
        assert.equal(cancelOpsReads,listAfterBack);
        assert.equal(await page.evaluate(()=>STACK.at(-1)),'s-ops');
      } else {
        await page.evaluate(()=>{const scope=_editorAuth();TK='renewed-stub-a';scope.token=TK;});
        await page.getByRole('button',{name:/Запустить сейчас/}).click();
        await page.waitForFunction(()=>document.getElementById('opsList').textContent.includes('После запуска'));
        await page.waitForFunction(()=>OPDET_SCREEN && !OPDET_SCREEN.scheduled_for);
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/run_now','Bearer renewed-stub-a']]);
        assert.equal(cancelOpsReads,listBaseline+1);
        assert.equal(reads22,detailBaseline+1);
      }
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation transition scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='executor-stop-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>openOpDetail(22));
      await page.getByRole('tab',{name:'Исполнители'}).click();
      const checkbox=page.getByRole('checkbox',{name:'Выбрать Синтетический исполнитель'});
      await checkbox.check();
      const stop=page.getByRole('button',{name:'Снять отмеченные с операции'});
      await stop.click();
      await page.waitForFunction(()=>!!window.fixtureExecutorConfirm);
      assert.match(await page.evaluate(()=>window.fixtureExecutorConfirm.message),/аккаунтов: 1/);

      if(width===1280){
        await page.evaluate(()=>window.fixtureExecutorConfirm.complete(true));
        await stopHeld;
        await page.evaluate(()=>opDetTab('overview'));
        const received=page.waitForResponse(r=>r.url().endsWith('/stop_accounts'));
        releaseStop();
        await (await received).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/stop_accounts','Bearer stub-a',{account_ids:[41]}]]);
        assert.equal(await page.locator('#paywallSheet').count(),0,'late old failure opened a paywall');
        assert.equal(reads22,1,'late old failure refreshed the operation');
      } else {
        if(width===390) await page.evaluate(()=>{tg.initData='old-stop-consent';});
        else await page.evaluate(()=>opDetTab('overview'));
        await page.evaluate(()=>{ const {complete}=window.fixtureExecutorConfirm; delete window.fixtureExecutorConfirm;complete(true); });
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal(stopRequests.length,0,'retired consent admitted a stop request');
        assert.equal(reads22,1);
        if(width===320) {
          await page.getByRole('tab',{name:'Исполнители'}).click();
          await stop.click();
          await page.waitForFunction(()=>!!window.fixtureExecutorConfirm);
          await page.evaluate(()=>{
            const {complete}=window.fixtureExecutorConfirm; delete window.fixtureExecutorConfirm; complete(false);
          });
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          assert.equal(stopRequests.length,0,'canceling consent wrote');
          await stop.click();
          await page.waitForFunction(()=>!!window.fixtureExecutorConfirm);
          await page.evaluate(()=>{
            const scope=_editorAuth(); TK='renewed-stub-a'; scope.token=TK; window.fixtureExecutorConfirm.complete(true);
          });
          await page.waitForFunction(()=>document.body.textContent.includes('Отмеченный исполнитель снят'));
          assert.deepEqual(stopRequests,[['/api/miniapp/operation/22/stop_accounts','Bearer renewed-stub-a',{account_ids:[41]}]]);
          await checkbox.check();
          await page.evaluate(()=>{
            delete window.fixtureExecutorConfirm;
            tg.initData='different-accepted-owner-proof';
            TK='stub-b'; _deviceProof=_editorProof();
          });
          await stop.click();
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          assert.equal(await page.evaluate(()=>!!window.fixtureExecutorConfirm),false,'stale executor card opened new consent');
          assert.equal(stopRequests.length,1);

        }
      }
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified executor stop scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='row-scope'){
      await page.waitForFunction(()=>TK==='stub-a'&&_deviceProof===_editorProof());
      await page.evaluate(()=>openOpDetail(22));
      await page.getByRole('tab',{name:/^Цели/}).click();
      const row=page.locator('#opdetJournal').getByRole('button',{name:/Сохранённая запись/});
      const dialog=page.getByRole('dialog');
      await row.click();
      await dialog.getByRole('heading',{name:'Сохранённая запись',exact:true}).waitFor();
      await page.evaluate(()=>{const scope=_editorAuth();TK='renewed-stub-a';scope.token=TK;});
      const copy=dialog.getByRole('button',{name:'Скопировать причину'});
      await copy.click();
      await page.waitForFunction(()=>window.copiedReason==='Первая причина');
      const next=dialog.getByRole('button',{name:'Следующая'});
      await next.click();
      await dialog.getByRole('heading',{name:'Вторая запись',exact:true}).waitFor();
      await dialog.getByRole('button',{name:'Предыдущая'}).click();

      if(width===1280){
        await page.evaluate(()=>{
          Object.defineProperty(navigator,'clipboard',{configurable:true,get:()=>({
            writeText:()=>new Promise((_,reject)=>{ window.finishReviewCopy=()=>reject(new Error('denied')); }),
          })});
        });
        await copy.click();
        await page.waitForFunction(()=>!!window.finishReviewCopy);
        // Clipboard is already called; a late denial must not select retired data.
        await page.evaluate(()=>{tg.initData='retired-review-proof';window.finishReviewCopy();});
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal(await page.evaluate(()=>window.getSelection().toString()),'','retired copy selected an old reason');
      } else {
        const action=width===320?copy:next;
        await page.evaluate(()=>{delete window.copiedReason;tg.initData='retired-review-proof';});
        await action.click();
        assert.equal(await page.evaluate(()=>window.copiedReason),undefined,'retired preview copied an old reason');
        assert.equal(await dialog.getByRole('heading',{name:'Вторая запись',exact:true}).count(),0,
          'retired preview navigated to another old target');
      }
      await dialog.waitFor({state:'detached',timeout:1400});
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation row review scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='menu-scope'){
      const menu=page.getByRole('menu');
      const exportFromMenu=async()=>{
        await page.getByRole('button',{name:'Действия с операцией'}).click();
        return menu.getByRole('menuitem',{name:'Экспортировать журнал'});
      };
      await page.evaluate(()=>openOpDetail(22));
      await (await exportFromMenu()).click();
      await page.waitForFunction(()=>window.fixtureExportLinks.length===1);
      const url=new URL((await page.evaluate(()=>window.fixtureExportLinks))[0]);
      assert.equal(url.pathname,'/api/miniapp/operation/22/log.csv');
      assert.equal(url.searchParams.get('ticket'),'test-only-1');
      if(width===320) {
        const oldExport=await exportFromMenu();
        // Stale menu button remains rendered until the next scope check.
        await page.evaluate(()=>{tg.initData='changed-fixture-proof';});
        await oldExport.click();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal(tickets,1,'old menu admitted a new CSV ticket');
        assert.equal(await menu.count(),0);
        assert.equal((await page.evaluate(()=>window.fixtureExportLinks)).length,1);
      } else {
        await (await exportFromMenu()).click();
        await ticketHeld;
        if(width===390) {
          await page.evaluate(()=>{tg.initData='changed-fixture-proof';window.dispatchEvent(new Event('focus'));});
        } else {
          await page.getByRole('tab',{name:/^Цели/}).click();
          const target=page.locator('#opdetJournal').getByRole('button',{name:/Сохранённая запись/});
          await target.click({button:'right'});
          const copy=menu.getByRole('menuitem',{name:'Скопировать идентификатор'});
          await copy.click();
          await page.waitForFunction(()=>window.copiedReason==='Сохранённая запись');
          await page.evaluate(()=>{ delete window.copiedReason; });
          await target.click({button:'right'});
          await copy.waitFor();
          mode='expired';
          await page.evaluate(()=>filterOpLog(''));
          await page.locator('#opdetJournal').getByText('Срок хранения журнала истёк.',{exact:true}).waitFor();
          await copy.click();
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          assert.equal(await page.evaluate(()=>window.copiedReason),undefined,'retired target menu copied a string');
          assert.equal(await menu.count(),0);
        }
        const response=page.waitForResponse(r=>r.url().endsWith('/api/miniapp/url_ticket'));
        releaseTicket();
        await (await response).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal((await page.evaluate(()=>window.fixtureExportLinks)).length,1,'retired menu opened a late CSV ticket');
        assert.equal(tickets,2);
        if(width===1280) {
          const exportAction=await exportFromMenu();
          assert.equal(await exportAction.getAttribute('aria-disabled'),'true');
        }
      }
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified operation menu export scope at '+width+'px');
      await page.close();
      continue;
    }
    if(packets==='read-scope'){
      const journal=page.locator('#opdetJournal'), row=journal.getByRole('button',{name:/Сохранённая запись/});
      if(width===320){
        holdJournal=true;
        await page.evaluate(()=>{void openOpDetail(22);});
      } else {
        await page.evaluate(()=>openOpDetail(22));
      }
      await page.getByRole('tab',{name:/^Цели/}).click();
      if(width!==320){
        await row.waitFor();
        // The same proof's token renewal must not retire an active journal.
        await page.evaluate(()=>{const scope=_editorAuth();TK='fresh-a';scope.token=TK;});
        await row.waitFor();
        holdJournal=true;
        if(width===390){
          await journal.getByRole('textbox',{name:'Поиск по логу операции'}).fill('старый фильтр');
        } else {
          await journal.getByRole('button',{name:/Загрузить ещё/}).click();
          await row.click();
          await page.locator('dialog.oplog-review[open]').waitFor();
        }
      }
      await filterOnWire;
      const before=authReads;
      await page.evaluate(()=>{
        tg.initData='changed-read-proof';
        TK='stub-b'; _deviceProof=_editorProof();
        window.dispatchEvent(new Event('focus'));
      });
      holdJournal=false;
      const response=page.waitForResponse(r=>r.url().includes('/operation/22/log?'));
      resumeFilter();
      await (await response).finished();
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      assert.equal(await journal.getByText('Запись старого сеанса',{exact:false}).count(),0);
      assert.equal(await journal.getByText('Сохранённая запись',{exact:false}).count(),0);
      assert.equal(await journal.locator('[data-journal-csv]').count(),0);
      assert.equal(await page.locator('dialog.oplog-review[open]').count(),0);
      assert.equal(authReads,before,'retired 401 must not refresh or replay');
      await page.evaluate(()=>{back();return openOpDetail(22);});
      await page.getByRole('tab',{name:/^Цели/}).click();
      await journal.getByText('Запись текущего сеанса',{exact:true}).waitFor();
      assert.deepEqual(packetReads.at(-1),[null,0],'same-ID new proof must not inherit query');
      assert.equal(writes,0);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified retained journal reads at '+width+'px');
      await page.close();
      continue;
    }
    if(packets){
      await page.evaluate(()=>openOpDetail(22));
      const review=page.locator('#opdetBody');
      await page.getByRole('tab',{name:/^Цели/}).click();
      if(packets==='export-scope'){
        const journal=review.locator('#opdetJournal');
        const csv=journal.getByRole('button',{name:/Журнал CSV/});
        if(width===390) await journal.getByRole('button',{name:/Только ошибки/}).click();
        else await csv.click();
        await page.waitForFunction(()=>window.fixtureExportLinks.length===1);
        const url=new URL((await page.evaluate(()=>window.fixtureExportLinks))[0]);
        assert.equal(url.pathname,'/api/miniapp/operation/22/log.csv');
        assert.equal(url.searchParams.get('status'),width===390?'error':null);
        assert.equal(url.searchParams.get('ticket'),'test-only-1');
        await csv.click();
        await ticketHeld;
        if(width===320){
          mode='expired';
          await page.evaluate(()=>filterOpLog(''));
          await journal.getByText('Срок хранения журнала истёк.',{exact:true}).waitFor();
        } else if(width===390) {
          await page.evaluate(()=>{tg.initData='new-test-proof';window.dispatchEvent(new Event('focus'));});
        } else {
          await page.evaluate(()=>back());
          assert.equal(await review.isVisible(),false);
        }
        const response=page.waitForResponse(r=>r.url().endsWith('/api/miniapp/url_ticket')&&r.request().postDataJSON()?.path==='/api/miniapp/operation/22/log.csv');
        releaseTicket();
        await (await response).finished();
        await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
        assert.equal((await page.evaluate(()=>window.fixtureExportLinks)).length,1,'retired journal opened a late export');
        if(width===390) {
          assert.equal(await csv.count(),0,'retired proof must remove the control');
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          assert.equal((await page.evaluate(()=>window.fixtureExportLinks)).length,1);
          await page.evaluate(()=>{back();tg.initData='stub';});
          holdDetail=true;
          await page.evaluate(()=>{void openOpDetail(22);});
          await detailHeld;
          await page.evaluate(()=>{tg.initData='unaccepted-proof';});
          releaseDetail();
          await page.locator('#opdetBody').getByText('Сеанс изменился. Откройте операцию заново.',{exact:true}).waitFor();
          assert.equal(await journal.count(),0);
          assert.equal(await csv.count(),0);
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          assert.equal((await page.evaluate(()=>window.fixtureExportLinks)).length,1,'unaccepted proof opened a fresh ticket');
        }
        assert.equal(tickets,2);
        assert.equal(writes,0);
        assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
        console.log('verified journal export scope at '+width+'px');
        await page.close();
        continue;
      }
      if(packets.startsWith('retention')){
        const journal=review.locator('#opdetJournal');
        const notice=journal.getByText('Срок хранения журнала истёк.',{exact:true});
        if(packets==='retention' && width!==1280){
          const row=journal.getByRole('button',{name:/Сохранённая запись/});
          await row.waitFor();
          const csv=journal.getByRole('button',{name:/Журнал CSV/});
          await csv.waitFor();
          if(width===320){
            await journal.getByRole('button',{name:/Загрузить ещё/}).click();
            await filterOnWire;
            await row.click();
            await page.getByRole('dialog').getByRole('heading',{name:'Сохранённая запись'}).waitFor();
            resumeFilter();
          } else {
            await journal.getByRole('textbox',{name:'Поиск по логу операции'}).fill('истёкший срез');
          }
        }
        await notice.waitFor({timeout:2300});
        await page.locator('dialog.oplog-review').waitFor({state:'detached'});
        if(packets==='retention' && width!==1280) await page.waitForFunction(()=>document.activeElement===document.querySelector('#opdetJournal [role="status"]'));
        assert.equal(await journal.getByRole('button').count(),0);
        assert.equal(await journal.getByRole('textbox').count(),0);
        assert.equal(await journal.getByText('Сохранённая запись',{exact:false}).count(),0);
        assert.equal(await journal.getByText('Остаток старого журнала',{exact:false}).count(),0);
        const overviewNote=review.locator('#opdetReview');
        assert.match(await overviewNote.textContent(),/Причины больше недоступны/);
        assert.equal(await overviewNote.getByRole('button').count(),0);
        const seenBefore=packetReads.length;
        if(packets==='retention-card') assert.equal(seenBefore,0,'archived detail must not request the journal');
        await page.evaluate(async()=>{await filterOpLog('error');await loadMoreOpLog();});
        assert.equal(packetReads.length,seenBefore);
        assert.equal(writes,0);
        assert.ok(await review.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
        assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
        console.log('verified retention at '+width+'px');
        await page.close();
        continue;
      }
      await review.getByText('Сохранённая запись',{exact:true}).waitFor();
      if(packets==='page'||packets==='both'){
        await review.getByRole('button',{name:/Загрузить ещё/}).click();
        const again=review.getByRole('button',{name:'Повторить загрузку страницы',exact:true});
        await again.waitFor({timeout:1400});
        assert.equal(await review.getByText('Сохранённая запись',{exact:true}).isVisible(),true);
        assert.match(await review.locator('#oplogSec').textContent(),/1 из 3/);
        await again.click();
        await again.waitFor();
        assert.equal(await review.getByText('Чужое смещение',{exact:true}).count(),0);
        await again.click();
        await review.getByText('Догруженная запись',{exact:true}).waitFor();
        assert.equal(await review.getByText('Сохранённая запись',{exact:true}).count(),1);
        assert.match(await review.locator('#oplogSec').textContent(),/2 из 3/);
        assert.deepEqual(packetReads.slice(0,4),[[null,0],[null,1],[null,1],[null,1]]);
      }
      if(packets==='filter'||packets==='both'){
        const field=review.getByRole('textbox',{name:'Поиск по логу операции',exact:true});
        assert.equal(await review.getByRole('button',{name:/Загрузить ещё/}).isVisible(),true);
        const unverified=await field.evaluate(el=>{
          el.value='нет совпадений';el.dispatchEvent(new Event('input',{bubbles:true}));
          return {oldRows:document.querySelectorAll('#oplogList button.row').length,
            oldPage:document.querySelectorAll('#oplogMore button').length};
        });
        if(packets==='both')assert.deepEqual(unverified,{oldRows:0,oldPage:0});
        const again=review.locator('#oplogList .err-retry');
        await again.waitFor({timeout:1600});
        assert.equal(await review.locator('#oplogMore button').count(),0);
        assert.doesNotMatch(await review.locator('#oplogList').textContent(),/записей нет/);
        assert.equal(await review.locator('#oplogChips').isVisible(),false);
        for(let i=0;i<3;i++){
          await again.click();
          await again.waitFor();
          assert.equal(await review.getByText('Сохранённая запись',{exact:true}).count(),0);
          assert.doesNotMatch(await review.locator('#oplogList').textContent(),/записей нет/);
        }
        await again.click();
        await review.getByText('По этому поиску записей нет.',{exact:true}).waitFor();
        assert.deepEqual(packetReads.slice(-5),Array.from({length:5},()=>['нет совпадений',0]));
      }
      assert.equal(writes,0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
      assert.deepEqual(errors.filter(e=>!e.includes('Service worker is disabled')),[]);
      console.log('verified packet retry at '+width+'px');
      await page.close();
      continue;
    }
    await page.evaluate(()=>{window.pendingCheck=openOpDetail(11);});
    await slowArrived;
    const visibleBeforeLog = !!(await page.locator('#opdetBody #opdetBadge').count());
    await page.evaluate(()=>openOpDetail(22));
    const review = page.locator('#opdetBody');
    const showTargets=()=>page.getByRole('tab',{name:/^Цели/}).click();
    await review.getByText('Контроль 22',{exact:true}).waitFor();
    releaseSlow();
    await page.evaluate(()=>window.pendingCheck);
    const body = await review.textContent();
    const stale = body.includes('Контроль 11');
    assert.equal(visibleBeforeLog,!base);
    assert.equal(stale,base);
    assert.equal(await page.locator('#opdetTitle').textContent(),'Контроль 22 · #22');
    if(!base){
      const tabs=review.getByRole('tab');
      const overview=review.getByRole('tab',{name:'Обзор',exact:true});
      const targets=review.getByRole('tab',{name:/^Цели/});
      const history=review.getByRole('tab',{name:'История',exact:true});
      const checkTab=async tab=>{
        assert.equal(await tab.getAttribute('aria-selected'),'true');
        assert.equal(await tab.evaluate(e=>e===document.activeElement),true);
        assert.deepEqual(await tabs.evaluateAll(items=>items.filter(e=>e.tabIndex===0).map(e=>e.dataset.tab)),[await tab.getAttribute('data-tab')]);
        const panel=review.locator('#'+await tab.getAttribute('aria-controls'));
        assert.equal(await panel.getAttribute('aria-labelledby'),await tab.getAttribute('id'));
        assert.equal(await panel.isVisible(),true);
        assert.equal(await review.getByRole('tabpanel').count(),1);
      };
      await overview.focus();
      await overview.press('ArrowRight');
      assert.equal(await targets.getAttribute('aria-selected'),'true','ArrowRight opens the next pane');
      await checkTab(targets);
      await targets.press('End');
      await checkTab(history);
      await history.press('ArrowRight');
      await checkTab(overview);
      await overview.press('ArrowLeft');
      await checkTab(history);
      await history.press('Home');
      await checkTab(overview);
      await overview.press('ArrowRight');
      await checkTab(targets);
      await review.getByText('Событие 22',{exact:true}).click();
      await page.getByText('Полная запись 22',{exact:true}).last().waitFor();
      await page.getByRole('button',{name:'Закрыть',exact:true}).last().click();
      const field=review.locator('#oplogSearch');
      await field.fill('старый');
      await filterOnWire;
      await field.fill('новый');
      await review.getByText('новый',{exact:true}).waitFor();
      const response=page.waitForResponse(r=>r.url().includes('q=')&&r.request().url().includes(encodeURIComponent('старый')));
      resumeFilter(); await response;
      await page.evaluate(()=>new Promise(r=>setTimeout(r,80)));
      assert.equal(await review.getByText('старый',{exact:true}).count(),0);
      mode='fail';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByText('Журнал недоступен',{exact:true}).waitFor();
      await page.getByRole('tab',{name:'Обзор',exact:true}).click();
      await review.getByText('Контроль 22',{exact:true}).waitFor();
      await showTargets();
      assert.equal(reads22,2);
      mode='';
      await review.getByRole('button',{name:'Повторить загрузку журнала',exact:true}).click();
      await review.getByText('новый',{exact:true}).waitFor();
      assert.equal(reads22,2,'повтор журнала не грузит заново карточку');
      await field.fill('');
      await field.blur();
      await review.getByText('Событие 22',{exact:true}).waitFor();
      mode='counts';
      await page.evaluate(()=>openOpDetail(22));
      const chips=review.locator('#oplogChips');
      await chips.getByRole('button',{name:'Событие 1',exact:false}).click();
      await review.getByText('Точное событие',{exact:true}).waitFor();
      assert.equal(await review.getByText('Новая ошибка',{exact:true}).count(),0);
      assert.match(await review.locator('#oplogSec').textContent(),/1 из 1/);
      await chips.getByRole('button',{name:'Ошибка 3',exact:false}).click();
      await review.getByText('Ошибка из старого журнала',{exact:true}).waitFor();
      assert.match(await review.locator('#oplogSec').textContent(),/3 из 3/);
      const errorRow=review.getByText('Новая ошибка',{exact:true});
      let navTaps;
      if (process.env.REVIEW_BEFORE) {
        await errorRow.click();
        await page.getByText('Новая ошибка',{exact:true}).last().waitFor();
        assert.equal(await page.getByRole('button',{name:'Следующая',exact:true}).count(),0);
        if(process.env.OP_VIEW_SHOTS) await page.screenshot({path:path.join(process.env.OP_VIEW_SHOTS,'journal-'+width+'-'+theme+'.png')});
        await page.getByRole('button',{name:'Закрыть',exact:true}).last().click();
        await review.getByText('Ошибка из старого журнала',{exact:true}).click();
        await page.getByText('Вторая причина',{exact:true}).waitFor();
        await page.getByRole('button',{name:'Закрыть',exact:true}).last().click();
        await review.getByText('Старая запись об ошибке',{exact:true}).click();
        navTaps=5;
        await page.getByRole('button',{name:'Закрыть',exact:true}).last().click();
      } else {
        const row=review.getByRole('button',{name:/^Новая ошибка/});
        const dialog=page.getByRole('dialog');
        await row.focus();
        await page.keyboard.press('Enter');
        await dialog.getByRole('heading',{name:'Новая ошибка',exact:true}).waitFor();
        assert.equal(await dialog.getByRole('button',{name:'Предыдущая'}).isDisabled(),true);
        assert.equal(await dialog.getByRole('button',{name:'Следующая'}).evaluate(e=>e.getBoundingClientRect().height>=44),true);
        assert.ok(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
        assert.equal(await dialog.locator('sample').count(),0,'reason stays literal');
        if(process.env.OP_VIEW_SHOTS) await page.screenshot({path:path.join(process.env.OP_VIEW_SHOTS,'journal-'+width+'-'+theme+'.png')});
        await dialog.getByRole('button',{name:'Скопировать причину'}).click();
        await dialog.getByText('Причина скопирована',{exact:true}).waitFor();
        assert.equal(await page.evaluate(()=>window.copiedReason),longReason);
        await page.evaluate(()=>{window.rejectCopy=true;});
        await dialog.getByRole('button',{name:'Скопировать причину'}).click();
        await dialog.getByText('Автокопирование недоступно.',{exact:false}).waitFor();
        assert.equal(await page.evaluate(()=>window.getSelection().toString()),longReason);
        await dialog.getByRole('button',{name:'Следующая'}).click();
        await dialog.getByText('Вторая причина',{exact:true}).waitFor();
        assert.match(await dialog.textContent(),/2 из 3 загруженных/);
        await dialog.getByRole('button',{name:'Следующая'}).click();
        await dialog.getByRole('heading',{name:'Старая запись об ошибке'}).waitFor();
        navTaps=3;
        assert.equal(await dialog.getByRole('button',{name:'Следующая'}).isDisabled(),true);
        assert.equal(await dialog.getByRole('button',{name:'Скопировать причину'}).isDisabled(),true);
        await dialog.getByRole('button',{name:'Предыдущая'}).click();
        await dialog.getByText('Вторая причина',{exact:true}).waitFor();
        await page.keyboard.press('Escape');
        await dialog.waitFor({state:'detached'});
        assert.equal(await row.evaluate(e=>e===document.activeElement),true);
        // If the underlying operation changes, the preview must not remain over it.
        await row.click();
        await dialog.getByRole('heading',{name:'Новая ошибка',exact:true}).waitFor();
        await page.evaluate(id=>openOpDetail(id),exact);
        await dialog.waitFor({state:'detached'});
        await page.evaluate(()=>openOpDetail(22));
        await showTargets();
        await review.getByText('Новая ошибка',{exact:true}).waitFor();
      }
      console.log(width,theme,{navTaps});
      await chips.getByRole('button',{name:'Все 8',exact:true}).click();
      await chips.getByRole('button',{name:'Все 8',exact:true}).waitFor();
      mode='expired';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByText('Срок хранения журнала истёк.',{exact:true}).waitFor();
      mode='new-empty';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByText('В журнале пока нет записей.',{exact:true}).waitFor();
      const shots=process.env.OP_VIEW_SHOTS;
      if(shots)await page.screenshot({path:path.join(shots,'ops-'+width+'.png')});
      assert.ok(await review.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
      mode='card-no-journal';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByText('Журнал временно недоступен.',{exact:false}).first().waitFor();
      assert.equal(await review.locator('button[onclick^="retryOp("],button[onclick^="openOpClone("]').count(),0,
        'unavailable evidence must not expose either whole-operation replay path');
      mode='card-no-journal-paused';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByRole('tab',{name:'Параметры',exact:true}).click();
      assert.equal(await review.locator('button[onclick^="openOpClone("]').count(),0,
        'paused operation must not expose full replay from parameters while evidence is unavailable');
      mode='';
      await page.evaluate(()=>openOpDetail(22));
      await review.getByRole("tab",{name:"Обзор",exact:true}).click();
      await review.locator('button[onclick^="openOpClone("]').waitFor();
      await page.evaluate(id=>openOpDetail(id),exact);
      await showTargets();
      await review.getByText('Точный адрес',{exact:true}).waitFor();
      assert.equal(await page.locator('#opdetTitle').textContent(),'Точный журнал · #'+exact);
    }
    assert.deepEqual(errors,[]);
    assert.equal(writes,0);
    console.log(width,theme,{visibleBeforeLog,stale,reads22,writes});
    await page.close();
  }
} finally {
  if(browser)await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
