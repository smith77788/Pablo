// S6: владелец открывает экран на пустой и на заполненной базе и видит
// понятный текст — не пустоту, не ошибку, не «undefined».
//
// Ответы API здесь НАСТОЯЩИЕ: страница ходит в сервер мини-аппа, который
// тест поднял на Postgres (S6_API_BASE), с токеном нужного владельца. Заглушка
// ответа проверяла бы экран против того, что мы думаем о сервере; здесь — против
// того, что сервер отдаёт на самом деле.
//
// Вход (переменные окружения): S6_API_BASE, S6_OWNERS (JSON: [{name, token,
// uid, expect:{screen: [строки]}, account_id?, op_id?}]). Выход: код 0 или
// список нарушений.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const API=process.env.S6_API_BASE;
const OWNERS=JSON.parse(process.env.S6_OWNERS||'[]');
assert.ok(API && OWNERS.length, 'нужны S6_API_BASE и S6_OWNERS');
const output=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-s6-'));
execFileSync(process.env.PYTHON||'python3',['-c',
  'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app", sys.argv[1])',output]);

// Экраны модулей S6 в порядке оркестратора: 1) аккаунты и здоровье,
// 2) операции, 3) прокси, 4) прогрев, 5) боты, 6) каналы, 7) главная и
// командный центр.
const SCREENS=[
  {key:'accounts', id:'s-accounts', open:()=>goTab('accounts')},
  {key:'health', id:'s-health', open:()=>openHealth()},
  {key:'ops', id:'s-ops', open:()=>openOps()},
  {key:'accdetail', id:'s-accdetail', needs:'account_id', open:id=>openAccount(id)},
  {key:'opdetail', id:'s-opdetail', needs:'op_id', open:id=>openOpDetail(id)},
  {key:'proxies', id:'s-proxies', open:()=>openProxies()},
  {key:'warmup', id:'s-warmup', open:()=>openWarmup()},
  {key:'bots', id:'s-bots', open:()=>goTab('bots')},
  {key:'channels', id:'s-channels', open:()=>openChannels()},
  {key:'home', id:'s-home', open:()=>goTab('home')},
  {key:'cmdcenter', id:'s-cmdcenter', open:()=>openCmdCenter()},
];
const BAD=/\bundefined\b|\bNaN\b|\[object Object\]|\bnull\b|Infinity|Invalid Date/;

const problems=[];
const browser=await (await chromiumOf()).launch(LAUNCH);
try {
  for(const owner of OWNERS){
    for(const sc of SCREENS){
      const arg=sc.needs?owner[sc.needs]:undefined;
      if(sc.needs && !arg)continue;
      const where=`${owner.name}/${sc.key}`;
      const page=await browser.newPage({viewport:{width:390,height:800},serviceWorkers:'block'});
      page.setDefaultTimeout(10000);
      const errors=[], serverErrors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',async route=>{
        const req=route.request(), url=new URL(req.url()), p=url.pathname;
        if(url.hostname!=='s6.test')return route.abort();
        if(p.endsWith('/telegram-web-app.js'))return route.fulfill({contentType:'application/javascript',body:''});
        if(p==='/api/miniapp/auth')return route.fulfill({json:{token:owner.token,user_id:owner.uid}});
        if(p.startsWith('/api/')){
          const headers={...req.headers(),authorization:'Bearer '+owner.token};
          delete headers.host;
          let res;
          try {
            res=await fetch(API+p+url.search,{method:req.method(),headers,
              body:['GET','HEAD'].includes(req.method())?undefined:req.postDataBuffer()});
          } catch(e) { serverErrors.push(`${req.method()} ${p}: ${e.message}`); return route.abort(); }
          if(res.status>=500)serverErrors.push(`${req.method()} ${p}: ${res.status}`);
          const body=Buffer.from(await res.arrayBuffer());
          const h={}; res.headers.forEach((v,k)=>{if(k!=='content-encoding'&&k!=='content-length')h[k]=v;});
          return route.fulfill({status:res.status,headers:h,body});
        }
        const file=path.resolve(output,p.replace(/^\/miniapp\//,'')||'index.html');
        if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
        const types={'.html':'text/html','.js':'application/javascript','.css':'text/css','.svg':'image/svg+xml'};
        return route.fulfill({path:file,contentType:types[path.extname(file)]||'application/octet-stream'});
      });
      await page.addInitScript(()=>{
        if(window.top!==window.self)return;
        window.__lzNoIdle=true;
        const noop=()=>{};
        const wa={initData:'stub',initDataUnsafe:{user:{id:1,first_name:'S6'}},colorScheme:'light',
          themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
          setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,openLink:noop,
          HapticFeedback:{impactOccurred:noop,notificationOccurred:noop,selectionChanged:noop},
          BackButton:{show:noop,hide:noop,onClick:noop,offClick:noop},
          MainButton:{show:noop,hide:noop,setText:noop,onClick:noop,offClick:noop}};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
        localStorage.setItem('infragram_session_token','s6');
      });
      try {
        await page.goto('http://s6.test/miniapp/');
        await page.waitForFunction(()=>typeof goTab==='function');
        await page.evaluate(sc.open,arg);
        const screen=page.locator('#'+sc.id);
        await screen.waitFor({state:'visible'});
        // Загрузка закончилась: в экране нет крутилки и надписи «Загрузка».
        await page.waitForFunction(id=>{
          const el=document.getElementById(id);
          if(!el)return false;
          const busy=el.querySelector('.spin-wrap,.spinner,.skeleton,.skel');
          const text=el.innerText||'';
          return !busy && !/Загрузка…|Загружаю/.test(text);
        },sc.id,{timeout:12000}).catch(()=>{});
        await page.waitForLoadState('networkidle').catch(()=>{});
        const text=(await screen.innerText()).trim();
        const errBlocks=await screen.locator('.err-msg:visible').count();
        const errEmpty=await screen.locator('.empty:visible .empty-ico').evaluateAll(
          els=>els.filter(e=>e.textContent.trim()==='⚠️').length);
        if(errors.length)problems.push(`${where}: ошибка JS: ${errors.join(' | ')}`);
        if(serverErrors.length)problems.push(`${where}: сервер ответил ошибкой: ${serverErrors.join(', ')}`);
        if(errBlocks||errEmpty)problems.push(`${where}: на экране блок ошибки: «${text.slice(0,160)}»`);
        const bad=text.match(BAD);
        if(bad)problems.push(`${where}: в тексте «${bad[0]}»: «${text.slice(Math.max(0,bad.index-60),bad.index+60)}»`);
        if(text.replace(/\s+/g,' ').length<25)problems.push(`${where}: экран почти пуст: «${text}»`);
        for(const want of (owner.expect||{})[sc.key]||[]){
          if(!text.includes(want))problems.push(`${where}: нет «${want}» в «${text.slice(0,200)}»`);
        }
        if(sc.key==='ops'){
          // Блок «Сбои операций» (S2): раскрыть, сутки и неделя.
          const box=page.locator('#opsHealth');
          await box.waitFor({state:'attached'});
          await box.locator('summary').click();
          for(const days of ['1','7']){
            await page.locator('#opsHealthDays').selectOption(days);
            await page.waitForFunction(()=>{
              const t=(document.getElementById('opsHealthReport')||{}).textContent||'';
              return t && t!=='Считаем…';
            },null,{timeout:12000});
            const rep=(await page.locator('#opsHealthReport').innerText()).trim();
            const w=`${where}/сбои за ${days} д`;
            const b=rep.match(BAD);
            if(b)problems.push(`${w}: в тексте «${b[0]}»: «${rep.slice(0,200)}»`);
            if(/Отчёт недоступен|Ошибка|error/i.test(rep))problems.push(`${w}: отчёт не загрузился: «${rep.slice(0,200)}»`);
            for(const want of (owner.expect||{})['opshealth'+days]||[]){
              if(!rep.includes(want))problems.push(`${w}: нет «${want}» в «${rep.slice(0,240)}»`);
            }
          }
          if(serverErrors.length)problems.push(`${where}/сбои: сервер ответил ошибкой: ${serverErrors.join(', ')}`);
          if(errors.length)problems.push(`${where}/сбои: ошибка JS: ${errors.join(' | ')}`);
        }
      } catch(e) {
        problems.push(`${where}: не открылся: ${e.message.split('\n')[0]}`);
      } finally {
        await page.close();
      }
    }
  }
} finally {
  await browser.close();
}
if(problems.length){
  console.log(problems.join('\n'));
  process.exit(1);
}
console.log('S6: экраны модулей 1–7 на пустой и заполненной базе — ок');
