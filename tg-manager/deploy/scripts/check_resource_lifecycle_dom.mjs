// Экраны готовности, паспорта и лаборатории на ленивой сборке. Сервер и данные синтетические.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {after,before,test} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const EVIL='<img src=x onerror="window.injected=1">Космос';
const LONG='ОченьДлинноеНазваниеБезПробеловКотороеНеПереноситсяСамоПоСебе';
const AT='2026-05-01T12:00:00+00:00';
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'resource-lifecycle-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1], sys.argv[2])',
    path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp) fs.rmSync(temp,{recursive:true,force:true});});

const ORIGINS={farm:'Ферма',channel:'Каналы и чаты',bot:'Боты'};
const VERDICTS={ready:'Готов к работе',not_ready:'Не готов',unknown:'Неизвестно'};
const field=(key,label,type,extra={})=>({key,label,type,kinds:['channel','group'],layers:['profile','resource'],limit:300,choices:{},...extra});
const FIELDS=[field('topic','Тема','text'),field('public','Публичный адрес','bool'),field('backup_admin','Резервный администратор','bool')];
const setting=(key,label,text,value)=>({field:key,label,text,value,layer:'Профиль',own:false,editable:true,shadowed:[],since:null});

function backend() {
  const s={writes:[],reads:[],passportFault:null,topic:'космос',rev:4,request:null,conflict:false,
    draft:{id:'5',ref:'1',resource:EVIL,status:'draft',status_label:'Черновик',version:1,body:'Текст о телескопах',proofs:{}}};
  const item=(ref,title,verdict,first)=>({key:'farm:'+ref,origin:'farm',ref,kind:'channel',title,verdict,label:VERDICTS[verdict],met:4,of:5,first});
  const draft=()=>({...s.draft,editable:s.draft.status==='draft',purpose:'Публикации',topic:s.topic,language:'Русский',
    review:{claims:[{id:'c1',text:'70% новичков',kinds:['доля'],proof:s.draft.proofs.c1||''}],can_approve:!!s.draft.proofs.c1,
      issues:s.draft.proofs.c1?[]:[{code:'claims',text:'Утверждений без источника: 1',blocking:true}]},
    versions:[{version:s.draft.version,body:s.draft.body,at:AT}]});
  s.api=(url,req)=>{
    const at=url.pathname.replace('/api/miniapp/',''), body=req.method()==='POST'?req.postDataJSON():null;
    if (at==='auth') return {token:'offline-owner'};
    if (at.startsWith('farm/')) {
      if (body) { s.writes.push([at,body]); return {ok:true,profile:{id:9}}; }
      if (at==='farm/profiles') return {ok:true,items:[{id:3,name:LONG},{id:9,name:'С резервом'}]};
      if (at==='farm/orders/4') return {ok:true,order:{id:4,status:'running',status_label:'Идёт',quantity:3,shortfall:2,auto_fill:true,counts:{},item_labels:{},recipients:[],
        held:{unknown:1,not_ready:1,causes:[{title:'Права владельца подтверждены',why:EVIL,count:1}]}}};
    }
    if (!at.startsWith('lifecycle/')) return {ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]};
    (body?s.writes:s.reads).push([at.slice(10),body]);
    switch(at.slice(10)) {
      case 'overview': return {ok:true,origin:'farm',origins:ORIGINS,labels:VERDICTS,total:90,shown:2,counts:{ready:0,not_ready:1,unknown:1},
        causes:[{title:'Название не совпадает',why:EVIL,severity:'not_ready',resources:['farm:1']}],single_points:[{account:7,resources:['farm:1']}],
        items:[item('1',EVIL,'not_ready','Название: не то'),item('2',LONG,'unknown','Нет сверки')]};
      case 'resources/channel/1':
      case 'resources/farm/1': { const receipt={ok:true,fields:FIELDS,passport:{key:'farm:1',origin:'farm',origin_label:'Ферма',ref:'1',kind:'channel',
        title:EVIL,address:'@space',status_label:'Отлёживается',created_at:AT,can_verify:true,can_repair:true,rev:s.rev,conflicts:[],events:[],
        assessment:{verdict:'not_ready',label:VERDICTS.not_ready,met:4,total:5,probes:[],requirements:[{key:'title',title:'Название',ok:false,why:'Задано другое',fix:'repair'}]},
        facts:[{field:'title',label:'Название',state:'confirmed',state_label:'Подтверждено',reason:'',want:EVIL,have:LONG,matches:false,source:'Telegram',at:AT}],
        config:[setting('topic','Тема',s.topic,s.topic),setting('public','Публичный адрес','да',true)],
        requests:s.request?[s.request]:[],revisions:[{rev:s.rev,note:'Правка',at:AT,changes:[]}]}};
        if (at==='lifecycle/resources/channel/1') Object.assign(receipt.passport,{key:'channel:1',origin:'channel',origin_label:'Каналы и чаты'});
        return s.passportFault?s.passportFault(receipt):receipt; }
      case 'resources/farm/1/settings': s.topic=body.changes.topic; s.rev++; return {ok:true,rev:s.rev};
      case 'resources/farm/1/repair': s.request={id:'9',kind:'repair',status:'pending',note:'',at:AT}; return {ok:true,queued:true,started:true};
      case 'verify': return {ok:true,queued:1,asked:1,started:false};
      case 'drafts/plan': return {ok:true,created:body.bodies.length};
      case 'drafts/suggest': return s.suggestion||{ok:true,suggestion:'Новые знания'};
      case 'lab/outage': return {ok:true,shown:2,total:9,accounts:[{id:7,name:'space_admin_with_long_name',resources:2,alone:1},{id:8,name:'',resources:1,alone:0}],
        result:body.accounts.length?{labels:VERDICTS,before:{ready:2,not_ready:0,unknown:0},after:{ready:1,not_ready:1,unknown:0},
          stopped:[{origin:'farm',ref:'1',title:EVIL,by:null}],kept:[{origin:'farm',ref:'2',title:LONG,by:8}]}:null};
      case 'drafts': return {ok:true,total:1,items:[{...draft(),head:s.draft.body,note:'',stale:null}]};
      case 'drafts/5': if (body) Object.assign(s.draft,{body:body.body,proofs:body.proofs,version:body.version+1}); return {ok:true,draft:draft()};
      case 'drafts/5/approve': Object.assign(s.draft,{status:'approved',status_label:'Одобрен'}); return {ok:true,draft:draft()};
      case 'lab': return {ok:true,kinds:{channel:'Канал',group:'Группа',bot:'Бот'},fields:FIELDS,faults:{},profiles:[{id:3,name:LONG,values:{topic:'небо',activity:'low'}}]};
      case 'lab/simulate': return {ok:true,faults:[{key:'none',label:'Без сбоев'},{key:'creator_lost',label:'Потерян аккаунт-создатель'}],
        variants:body.variants.map((v,i)=>({name:v.name,conflicts:[],survives:i,of:1,cells:[{fault:'none',verdict:'ready',label:'Готов',breaks:[]},
          {fault:'creator_lost',verdict:i?'ready':'not_ready',label:'',breaks:i?[]:[{title:'Есть кому работать',why:'Аккаунт потерян'}]}]}))};
    }
    throw Error('нет ответа: '+at);
  };
  return s;
}
async function open(t,width) {
  const p=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true}), s=backend(), errors=[];
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
    const noop=()=>{};
    window.confirms=[];
    const wa={initData:'fixture',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      showConfirm:(message,done)=>{window.confirms.push(message);done(true);},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  });
  await p.goto(await serveSyntheticMiniApp(p,temp,s.api));
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  const press=(box,name)=>p.locator(box).getByRole('button',{name,exact:true}).first().click();
  const fits=async()=>assert.deepEqual(await p.evaluate(()=>[...document.querySelectorAll('.screen.show *')].filter(e=>{
    const r=e.getBoundingClientRect();
    return r.width&&(r.right>innerWidth+1||r.left<-1);
  }).map(e=>e.className||e.tagName)),[],'ширина '+width);
  const clean=async()=>{assert.deepEqual(errors,[]);assert.equal(await p.evaluate(()=>window.injected),undefined);};
  return {p,s,press,fits,clean};
}

for (const width of [320,390,430]) {
  test(width+'px: готовность, причины и паспорт',async t=>{
    const {p,s,press,fits,clean}=await open(t,width);
    await p.evaluate(()=>openResourceLifecycle());
    await p.locator('#s-rl',{hasText:'Проверены 2 из 90'}).waitFor();
    await fits();
    await press('#s-rl','Показать');
    assert.equal(await p.locator('#rl-list .rl-row').count(),1);
    await p.locator('#rl-list .rl-row').click();
    await p.locator('#rl-set-topic').waitFor();
    await p.locator('#s-rl-card',{hasText:'Не совпадает с заданным'}).waitFor();
    await fits();
    await press('#rl-set-topic','Изменить');
    await p.fill('#rl-value','Марс');
    await fits();
    await press('#rl-set-topic','Сохранить');
    await p.locator('#rl-set-topic',{hasText:'Марс'}).waitFor();
    assert.deepEqual(s.writes,[['resources/farm/1/settings',{changes:{topic:'Марс'},base_rev:4}]]);
    await press('#s-rl-card','Исправить: название');
    await p.locator('#s-rl-card [role=status]',{hasText:'в очереди'}).waitFor();
    assert.match(await p.evaluate(()=>confirms.at(-1)),/Изменить в Telegram\?\nНазвание/);
    assert.deepEqual(s.writes.at(-1),['resources/farm/1/repair',{fields:['title']}]);
    assert.equal(await p.getByRole('button',{name:/^Исправить/}).count(),0,'второе исправление не предлагается, пока идёт первое');
    const before=s.reads.length;
    await p.evaluate(()=>back());
    await p.waitForFunction(()=>STACK.at(-1)==='s-rl');
    await p.waitForTimeout(150);
    assert.deepEqual(s.reads.slice(before).map(r=>r[0]),['overview'],'список перечитан после правки');
    await clean();
  });

  test(width+'px: черновик одобряется только сохранённым и проверенным',async t=>{
    const {p,s,press,fits,clean}=await open(t,width);
    await p.evaluate(()=>openResourceLab());
    await fits();
    await p.locator('#s-lab .rl-row').click();
    await p.locator('#lab-text').waitFor();
    await fits();
    const approve=p.getByRole('button',{name:'Одобрить к публикации'});
    assert.equal(await approve.count(),0);
    await p.fill('[data-claim]','https://example.org/survey');
    await press('#s-lab-draft','Сохранить версию');
    await approve.waitFor();
    assert.deepEqual(s.writes[0],['drafts/5',{body:'Текст о телескопах',proofs:{c1:'https://example.org/survey'},publish_after:null,version:1}]);
    await p.fill('#lab-text','Совсем другой текст');
    await approve.click();
    assert.equal(s.writes.length,1,'несохранённая правка не одобряется');
    await p.fill('#lab-text','Текст о телескопах');
    await approve.click();
    await p.locator('#s-lab-draft',{hasText:'Одобрен'}).waitFor();
    assert.deepEqual(s.writes.at(-1),['drafts/5/approve',{version:2}]);
    await clean();
  });

  test(width+'px: сравнение настроек не отправляет чужих полей',async t=>{
    const {p,s,press,fits,clean}=await open(t,width);
    await p.evaluate(()=>openResourceLab('compare'));
    await p.getByLabel('Профиль варианта А').selectOption('3');
    await press('#s-lab','Сравнить');
    await p.locator('.rl-table').waitFor();
    await fits();
    assert.deepEqual(s.writes[0][1],{kind:'channel',variants:[
      {name:'А',values:{topic:'небо',public:true,backup_admin:false}},{name:'Б',values:{public:true,backup_admin:true}}]});
    await clean();
  });
}

for (const width of [320,390,430]) {
  test(width+'px: потеря аккаунта, план и сверка списком',async t=>{
    const {p,s,press,fits,clean}=await open(t,width);
    await p.evaluate(()=>openResourceLab('outage'));
    await p.getByLabel(/#7 @space_admin/).check();
    await fits();
    await press('#s-lab','Показать последствия');
    await p.locator('#s-lab',{hasText:'Остановятся: 1'}).waitFor();
    await p.locator('#s-lab',{hasText:'Подхватит резерв: 1'}).waitFor();
    assert.ok(await p.getByLabel(/#7 @space_admin/).isChecked());
    assert.deepEqual(s.writes.at(-1),['lab/outage',{accounts:[7]}]);
    await fits();
    await p.evaluate(()=>openResourceDraft('new'));
    await p.fill('#lab-text','Первый текст\n---\nВторой текст');
    await press('#s-lab-draft','Сохранить черновик');
    assert.equal(s.writes.at(-1)[0],'lab/outage','без даты план не отправляется');
    await p.fill('#lab-after','2027-01-10T10:00');
    await p.selectOption('#lab-ref','1');
    await p.fill('#lab-step','2');
    await fits();
    await press('#s-lab-draft','Сохранить черновик');
    await p.waitForFunction(()=>STACK.at(-1)==='s-lab');
    const plan=s.writes.filter(w=>w[0]==='drafts/plan');
    assert.deepEqual(plan.map(w=>[w[1].ref,w[1].bodies,w[1].every_days]),[['1',['Первый текст','Второй текст'],2]]);
    await p.evaluate(()=>openResourceLifecycle());
    await press('#s-rl','Сверить неизвестные: 1');
    await p.waitForTimeout(100);
    assert.deepEqual(s.writes.at(-1),['verify',{origin:'farm',refs:['2']}]);
    await clean();
  });

  test(width+'px: вариант становится заданием, заказ объясняет недобор',async t=>{
    const {p,s,press,fits,clean}=await open(t,width);
    await p.evaluate(()=>openResourceLab('compare'));
    await press('#s-lab','Сравнить');
    await p.locator('#lab-result summary').nth(1).click();
    await fits();
    await press('#lab-result','Создать ресурсы по варианту Б');
    await p.waitForFunction(()=>document.getElementById('farm-c-prof')?.value==='9');
    assert.deepEqual(s.writes.filter(w=>w[0]==='farm/profiles').map(w=>w[1]),[{name:'Вариант Б · с резервом',backup_admin:true}]);
    assert.ok(await p.isChecked('#farm-c-pub'));
    assert.ok(!await p.isChecked('#farm-c-ava'));
    await fits();
    await p.evaluate(()=>{ FARM_ORDER_OPEN=4; return farmTab('orders'); });
    await p.locator('#farm-body',{hasText:'Срок выдержан, но выдавать рано'}).waitFor();
    await fits();
    await press('#farm-body','Открыть готовность');
    await p.waitForFunction(()=>STACK.at(-1)==='s-rl');
    await clean();
  });
}

test('после сбоя загрузки «Повторить» работает на обоих экранах',async t=>{
  const {p,clean}=await open(t,320);
  await p.evaluate(()=>{ const real=api; api=(...a)=>window.broken&&String(a[0]).includes('/lifecycle/')?Promise.reject(Error('Сбой связи')):real(...a); });
  for (const [id,run] of [['s-rl','openResourceLifecycle()'],['s-lab','openResourceLab()']]) {
    await p.evaluate(code=>{ window.broken=true; return eval(code); },run);
    await p.locator('#'+id,{hasText:'Сбой связи'}).waitFor();
    await p.evaluate(()=>{ window.broken=false; });
    await p.locator('#'+id).getByText(/Повторить/).click();
    await p.locator('#'+id+' .rl-row').first().waitFor();
  }
  await clean();
});

test('ответ прежнего владельца не попадает на экран',async t=>{
  const {p,clean}=await open(t,390);
  await p.evaluate(()=>{
    const real=api;
    api=(...a)=>String(a[0]).includes('/lifecycle/')?new Promise(done=>{window.release=()=>done(real(a[0]));}):real(...a);
    openResourceLifecycle();
  });
  await p.waitForFunction(()=>typeof release==='function');
  await p.evaluate(()=>{ TK='другой владелец'; release(); });
  await p.waitForTimeout(300);
  assert.equal(await p.locator('#rl-list').count(),0);
  await clean();
});

for (const width of [320,390]) test(width+'px passport receipt must match selected resource',async t=>{
  const {p,s,fits,clean}=await open(t,width), card=p.locator('#s-rl-card-body');
  const bad=[
    d=>({...d,passport:{...d.passport,ref:'2',key:'channel:2',title:'WRONG_REF'}}),
    d=>({...d,passport:{...d.passport,origin:'farm',key:'farm:1',title:'WRONG_ORIGIN'}}),
    d=>({...d,passport:{...d.passport,key:'channel:2',title:'WRONG_KEY'}}),
    d=>({...d,ok:false,passport:{...d.passport,title:'UNCONFIRMED'}}),
  ];
  for (const fault of bad) {
    s.passportFault=fault;
    await p.evaluate(()=>openResourcePassport('channel','1'));
    await card.getByText(/Повторить|WRONG_|UNCONFIRMED/).first().waitFor();
    assert.doesNotMatch(await card.innerText(),/WRONG_|UNCONFIRMED/);
    assert.equal(await card.locator('.rl-row').count(),0);
    assert.equal(await card.getByRole('button',{name:'Сверить с Telegram'}).count(),0);
    await fits();
    s.passportFault=null;
    await card.getByText(/Повторить/).click();
    await card.getByText('Не совпадает с заданным',{exact:true}).waitFor();
    await card.getByRole('button',{name:'Сверить с Telegram'}).waitFor();
    await fits();
  }
  assert.deepEqual(s.writes,[]);
  assert.equal(s.reads.filter(r=>r[0]==='resources/channel/1').length,8);
  await clean();
});

for (const width of [320,390]) test(width+'px: ручной план в контенте Фермы сначала показывается, затем сохраняется',async t=>{
  const {p,s,press,fits,clean}=await open(t,width);
  await p.evaluate(()=>openResourceFarm('content'));
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-text').waitFor();
  await p.fill('#lab-text','Первый текст\n---\nВторой текст');
  await p.fill('#lab-after','2027-01-10T10:00');
  await p.fill('#lab-step','2');
  assert.equal(await p.inputValue('#lab-ref'),'','ресурс не выбирается за владельца');
  await press('#s-lab-draft','Сохранить черновик');
  assert.deepEqual(s.writes,[]);
  await p.selectOption('#lab-ref','2');
  for (const bad of ['Первый текст\n---\n \n---\nВторой текст','Один текст\n---\nОдин текст']) {
    await p.fill('#lab-text',bad);
    await p.locator('#lab-plan',{hasText:'Проверьте план'}).waitFor();
    await press('#s-lab-draft','Сохранить черновик');
    assert.deepEqual(s.writes,[],'некорректный план не отправляется');
  }
  await p.fill('#lab-text','Первый текст\n---\nВторой текст\n---\nТретий текст');
  await p.fill('#lab-step','31');
  await p.locator('#lab-plan',{hasText:'Проверьте план'}).waitFor();
  await press('#s-lab-draft','Сохранить черновик');
  assert.deepEqual(s.writes,[]);
  await p.fill('#lab-step','2');
  const plan=p.locator('#lab-plan');
  await plan.filter({hasText:'3 черновиков · 4 дн.'}).waitFor();
  assert.match(await plan.innerText(),/2027-01-10T10:00/);
  assert.match(await plan.innerText(),/2027-01-14T10:00/);
  assert.match(await p.locator('#s-lab-draft').innerText(),/не расписание Telegram/);
  assert.deepEqual(s.writes,[],'ввод и предпросмотр не создают черновики');
  await p.fill('#lab-step','3');
  await plan.filter({hasText:'3 черновиков · 6 дн.'}).waitFor();
  assert.match(await plan.innerText(),/2027-01-16T10:00/);
  await fits();
  await press('#s-lab-draft','Сохранить черновик');
  await p.waitForFunction(()=>STACK.at(-1)==='s-farm');
  assert.equal(s.writes.length,1);
  const [route,body]=s.writes[0];
  assert.equal(route,'drafts/plan');
  assert.deepEqual(body,{ref:'2',bodies:['Первый текст','Второй текст','Третий текст'],start:await p.evaluate(()=>new Date('2027-01-10T10:00').toISOString()),every_days:3});
  await clean();
});

for (const width of [320,390]) test(width+'px: запоздалое сохранение не уничтожает новый ручной план',async t=>{
  const {p,s,press,clean}=await open(t,width);
  await p.evaluate(()=>openResourceFarm('content'));
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-text').waitFor();
  await p.selectOption('#lab-ref','1');
  await p.fill('#lab-text','Старый первый\n---\nСтарый второй');
  await p.fill('#lab-after','2027-01-10T10:00');
  let arrive,release;
  const sent=new Promise(resolve=>{arrive=resolve;}), held=new Promise(resolve=>{release=resolve;});
  t.after(()=>release());
  await p.route('https://infragram-fixture.invalid/api/miniapp/lifecycle/drafts/plan',async route=>{
    const reply=s.api(new URL(route.request().url()),route.request());
    if(s.writes.length===1){arrive();await held;}
    await route.fulfill({json:reply});
  });
  await p.evaluate(()=>{const real=toast;window.planToasts=[];toast=(msg,...args)=>{planToasts.push(String(msg));return real(msg,...args);};});
  await press('#s-lab-draft','Сохранить черновик');
  await sent;
  assert.equal(s.writes.length,1);
  await p.evaluate(()=>back());
  await p.waitForFunction(()=>STACK.at(-1)==='s-farm');
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-ref').waitFor();
  await p.selectOption('#lab-ref','2');
  const body='Новый первый\n---\nНовый второй';
  await p.fill('#lab-text',body);
  await p.fill('#lab-after','2027-02-10T10:00');
  await p.fill('#lab-step','3');
  await press('#s-lab-draft','Сохранить черновик');
  assert.equal(s.writes.length,1,'старый pending POST сохраняет блокировку');
  release();
  await p.waitForFunction(()=>!document.getElementById('s-lab-draft-body')?.dataset.busy);
  assert.equal(await p.evaluate(()=>STACK.at(-1)),'s-lab-draft','старый receipt не возвращает новый экран назад');
  assert.equal(await p.inputValue('#lab-text'),body);
  assert.equal(await p.inputValue('#lab-ref'),'2');
  assert.equal(await p.inputValue('#lab-step'),'3');
  assert.deepEqual(await p.evaluate(()=>planToasts.filter(x=>x.includes('План создан'))),[]);
  await press('#s-lab-draft','Сохранить черновик');
  await p.waitForFunction(()=>STACK.at(-1)==='s-farm');
  assert.equal(s.writes.length,2);
  assert.deepEqual(s.writes[1][1].bodies,['Новый первый','Новый второй']);
  assert.equal(s.writes[1][1].ref,'2');
  assert.equal(await p.evaluate(()=>planToasts.filter(x=>x.includes('План создан')).length),1);
  await clean();
});

for (const width of [320,390]) test(width+'px: запись паспорта сохраняет ошибку, старый scope не получает успех',async t=>{
  const {p,s,press,clean}=await open(t,width);
  await p.evaluate(()=>openResourcePassport('farm','1'));
  await p.locator('#rl-set-topic').waitFor();
  await press('#rl-set-topic','Изменить');
  await p.fill('#rl-value','Черновая настройка');
  let arrive,release;
  const sent=new Promise(resolve=>{arrive=resolve;}), held=new Promise(resolve=>{release=resolve;});
  t.after(()=>release());
  await p.route('https://infragram-fixture.invalid/api/miniapp/lifecycle/resources/farm/1/settings',async route=>{
    if(s.writes.length===0) {
      s.writes.push(['resources/farm/1/settings',route.request().postDataJSON()]);
      return route.fulfill({json:{ok:false}});
    }
    const reply=s.api(new URL(route.request().url()),route.request());
    arrive();await held;
    await route.fulfill({json:reply});
  });
  await p.evaluate(()=>{const real=toast;window.receiptToasts=[];toast=(msg,...args)=>{receiptToasts.push(String(msg));return real(msg,...args);};});
  await press('#rl-set-topic','Сохранить');
  await p.waitForFunction(()=>receiptToasts.some(x=>x.includes('Результат не подтверждён')));
  assert.equal(await p.inputValue('#rl-value'),'Черновая настройка');
  assert.equal(s.writes.length,1);
  await p.fill('#rl-value','Другая настройка');
  await press('#rl-set-topic','Сохранить');
  await sent;
  const before=await p.evaluate(()=>[...receiptToasts]);
  await p.evaluate(()=>{TK='fixture-other-owner';});
  release();
  await p.waitForFunction(()=>!document.getElementById('s-rl-card-body')?.dataset.busy);
  assert.deepEqual(await p.evaluate(()=>receiptToasts),before);
  assert.equal(await p.inputValue('#rl-value'),'Другая настройка');
  assert.equal(s.writes.length,2);
  await clean();
});

for (const width of [320,390,430]) test(width+'px: только явный запрос короткого ИИ черновика и отдельная вставка',async t=>{
  const {p,s,press,fits,clean}=await open(t,width);
  await p.evaluate(()=>openResourceFarm('content'));
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-ai summary').click();
  assert.deepEqual(s.writes,[]);
  const request=p.getByRole('button',{name:'Запросить черновик'}), insert=p.getByRole('button',{name:'Вставить в текст'});
  await request.click();
  assert.deepEqual(s.writes,[],'ресурс явно не выбран');
  await p.selectOption('#lab-ref','2');
  await p.fill('#lab-text','PRIVATE_FIXTURE ');
  await p.selectOption('#lab-ai-theme','learning');
  const result=p.locator('#lab-ai-result');
  await fits();
  assert.deepEqual(s.writes,[]);
  await request.click();
  await result.filter({hasText:'Новые знания'}).waitFor();
  assert.equal(s.writes.length,1);
  const [route,body]=s.writes[0];
  assert.equal(route,'drafts/suggest');
  assert.deepEqual(Object.keys(body).sort(),['request_id','theme']);
  assert.equal(body.theme,'learning');
  assert.match(body.request_id,/^[0-9a-f]{32}$/);
  assert.equal(await p.inputValue('#lab-text'),'PRIVATE_FIXTURE ');
  assert.ok(await insert.isEnabled());
  await p.evaluate(()=>{const f=document.getElementById('lab-text');f.setSelectionRange(f.value.length,f.value.length);});
  await insert.click();
  assert.equal(await p.inputValue('#lab-text'),'PRIVATE_FIXTURE Новые знания');
  assert.ok(await insert.isDisabled());
  assert.equal(s.writes.length,1,'вставка не сохраняет и не одобряет черновик');
  for(const malformed of [{ok:false,suggestion:'Новые знания'},{ok:true,suggestion:'Один'},{ok:true,suggestion:'Раз два три четыре пять шесть'},{ok:true,suggestion:'<b>Новые знания</b>'}]){
    s.suggestion=malformed;
    await request.click();
    await result.filter({hasText:'Черновик недоступен'}).waitFor();
    assert.ok(await insert.isDisabled());
    assert.equal(await p.inputValue('#lab-text'),'PRIVATE_FIXTURE Новые знания');
  }
  assert.equal(s.writes.length,5);
  assert.equal(new Set(s.writes.map(x=>x[1].request_id)).size,5);
  await clean();
});

for (const width of [320,390,430]) test(width+'px: ИИ запрос pending, новый экран и 401/429 без повтора',async t=>{
  const {p,s,press,clean}=await open(t,width);
  await p.evaluate(()=>openResourceFarm('content'));
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-ai summary').click();
  await p.selectOption('#lab-ref','1');
  await p.fill('#lab-text','OLD_PRIVATE');
  let arrive,release;
  const sent=new Promise(resolve=>{arrive=resolve;}), held=new Promise(resolve=>{release=resolve;});
  t.after(()=>release());
  let status=200;
  await p.route('https://infragram-fixture.invalid/api/miniapp/lifecycle/drafts/suggest',async route=>{
    assert.equal(route.request().headers()['authorization'],'Bearer offline-owner');
    const reply=s.api(new URL(route.request().url()),route.request());
    if(s.writes.length===1){arrive();await held;}
    await route.fulfill({status,json:status===200?reply:status===503?{starting:true}:status===403?{need_pin:true}:{ok:false}});
  });
  await p.evaluate(()=>{const b=document.getElementById('lab-ai-request');b.click();b.click();});
  await sent;
  assert.equal(s.writes.length,1);
  assert.ok(await p.locator('#lab-ai-request').isDisabled());
  await p.evaluate(()=>back());
  await p.waitForFunction(()=>STACK.at(-1)==='s-farm');
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-ai summary').click();
  await p.selectOption('#lab-ref','2');
  await p.fill('#lab-text','NEW_PRIVATE');
  await p.locator('#lab-ai-request').click();
  assert.equal(s.writes.length,1);
  release();
  await p.waitForFunction(()=>LAB_KIT.ai.pending===null);
  assert.equal(await p.locator('#lab-ai-result').innerText(),'');
  assert.equal(await p.inputValue('#lab-text'),'NEW_PRIVATE');
  assert.ok(await p.locator('#lab-ai-insert').isDisabled());
  const authToken=await p.evaluate(()=>TK);
  let authRequests=0;p.on('request',r=>{if(new URL(r.url()).pathname==='/api/miniapp/auth')authRequests++;});
  for(const failure of [401,403,409,429,503]){
    status=failure;
    await p.locator('#lab-ai-request').click();
    await p.locator('#lab-ai-result',{hasText:failure===429?'Лимит ручных запросов исчерпан':'Черновик недоступен'}).waitFor();
    assert.ok(await p.locator('#lab-ai-insert').isDisabled());
  }
  assert.equal(await p.evaluate(()=>TK),authToken);
  assert.equal(authRequests,0);
  assert.deepEqual(await p.evaluate(()=>confirms),[]);
  assert.equal(s.writes.length,6,'401/403/PIN/409/429/boot503 не повторяются');
  status=200;
  await p.locator('#lab-ai-request').click();
  await p.locator('#lab-ai-result',{hasText:'Новые знания'}).waitFor();
  await p.evaluate(()=>{TK='fixture-other-owner';});
  await p.locator('#lab-ai-insert').click();
  assert.equal(await p.inputValue('#lab-text'),'NEW_PRIVATE','старый scope не вставляет текст');
  assert.equal(s.writes.length,7);
  await p.locator('#lab-ai-result',{hasText:'Сеанс изменился'}).waitFor();
  assert.ok(await p.locator('#lab-ai-request').isDisabled());
  await clean();
});

for (const width of [320,390,430]) test(width+'px: поздний ИИ результат не переживает смену типа или proof',async t=>{
  const {p,s,press,clean}=await open(t,width);
  await p.evaluate(()=>openResourceFarm('content'));
  await press('#farm-body','Ручной план без ИИ');
  await p.locator('#lab-ai summary').click();
  await p.selectOption('#lab-ref','1');
  await p.fill('#lab-text','UNCHANGED_PRIVATE');
  let arrivals=[], releases=[];
  const sent=[0,1].map(i=>new Promise(resolve=>arrivals[i]=resolve));
  const holds=[0,1].map(i=>new Promise(resolve=>releases[i]=resolve));
  t.after(()=>releases.forEach(f=>f()));
  await p.route('https://infragram-fixture.invalid/api/miniapp/lifecycle/drafts/suggest',async route=>{
    const reply=s.api(new URL(route.request().url()),route.request()), i=s.writes.length-1;
    arrivals[i](); await holds[i];
    await route.fulfill({json:reply});
  });
  await p.selectOption('#lab-ai-theme','learning');
  await p.locator('#lab-ai-request').click();
  await sent[0];
  await p.selectOption('#lab-ai-theme','nature');
  assert.equal(s.writes.length,1);
  releases[0]();
  await p.waitForFunction(()=>LAB_KIT.ai.pending===null);
  assert.equal(await p.locator('#lab-ai-result').innerText(),'');
  assert.ok(await p.locator('#lab-ai-insert').isDisabled());
  await p.locator('#lab-ai-request').click();
  await sent[1];
  assert.deepEqual(s.writes.map(x=>x[1].theme),['learning','nature']);
  assert.notEqual(s.writes[0][1].request_id,s.writes[1][1].request_id);
  await p.evaluate(()=>{TK='fixture-other-owner';});
  releases[1]();
  await p.locator('#lab-ai-result',{hasText:'Сеанс изменился'}).waitFor();
  assert.ok(await p.locator('#lab-ai-insert').isDisabled());
  assert.ok(await p.locator('#lab-ai-request').isDisabled());
  assert.equal(await p.inputValue('#lab-text'),'UNCHANGED_PRIVATE');
  assert.equal(s.writes.length,2);
  await clean();
});
