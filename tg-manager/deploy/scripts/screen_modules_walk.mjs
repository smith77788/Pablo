// Обход всех модулей с вкладками (SCREEN_MODULES): каждая вкладка открывает
// свой экран, «назад» не копит вкладки, шапка называет модуль, подсвечена
// ровно нужная вкладка. Печатает JSON {bad, errors}. Пути к Playwright и
// Chromium — как у screens_smoke.mjs (PLAYWRIGHT_JS, CHROME_BIN).
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const path = require('path');
const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', '..');
const { LAUNCH, chromiumOf } = await import('./_chrome.mjs');
const chromium = await chromiumOf();
const b = await chromium.launch(LAUNCH); const p = await b.newPage({viewport:{width:390,height:800}});
const errs=[]; p.on('pageerror',e=>errs.push(e.message));
// file:// не резолвит `/miniapp/*.js` — отдаём как статик-сервер.
const fs = require('fs');
await p.route('**/miniapp/**', async (route) => {
  const url = new URL(route.request().url());
  let rel = url.pathname.replace(/^\/+/, '');
  // Боевой сервер отдаёт /miniapp/* из каталога mini_app/ (с подчёркиванием).
  if (rel === 'miniapp' || rel.startsWith('miniapp/')) {
    rel = 'mini_app/' + rel.slice('miniapp/'.length);
  }
  const file = path.resolve(ROOT, rel);
  try {
    const body = fs.readFileSync(file);
    const type = file.endsWith('.js') ? 'text/javascript'
      : file.endsWith('.css') ? 'text/css' : 'text/html';
    await route.fulfill({ status: 200, contentType: type, body });
  } catch { await route.continue(); }
});
await p.goto('file://'+ROOT+'/mini_app/index.html'); await p.waitForTimeout(1500);
const r = await p.evaluate(async()=>{document.querySelectorAll('body > div').forEach(d=>{if(/Вход в Infragram/.test(d.textContent)&&!d.querySelector('#s-ranking'))d.remove();});
 const w=()=>new Promise(r=>setTimeout(r,250)); const bad=[]; const unreachable=[];
 // Шапка экрана НЕ равна подписи модуля побуквенно: modernizeChrome снимает с
 // .hdr-title ведущий эмодзи (так задумано — «🔎 Поиск Telegram» в разметке
 // показывается как «Поиск Telegram»). Измеритель сравнивал строки как есть и
 // объявлял сломанными 46 исправных вкладок из 48 — ровно тот случай, когда
 // правится измеритель, а не код (14.12.2026). Сравниваем по тому же правилу,
 // по которому приложение рисует.
 const noLead = (sx) => { const t=String(sx||'').trim(); const l=(typeof _leadEmoji==='function')?_leadEmoji(t):''; return (l?t.slice(l.length):t).trim(); };
 // Самопроверка: на заведомо здоровой паре правило обязано молчать, а на
 // заведомо чужой подписи — срабатывать. Без неё «находок нет» значит только,
 // что сравнение всегда истинно.
 const selfCheck = {same: noLead('🔎 Поиск Telegram')===noLead('Поиск Telegram'),
                    diff: noLead('🔎 Поиск Telegram')!==noLead('📊 Дашборд')};
 for (const [mod,m] of Object.entries(SCREEN_MODULES)) {
   for (const t of m.tabs) {
     modTab(mod,t.key); await w();
     const top=STACK[STACK.length-1]; const el=document.getElementById(top);
     const chips=el?el.querySelectorAll('.mod-tabs .chip'):[];
     const on=[...(el?el.querySelectorAll('.mod-tabs .chip.on'):[])].map(c=>c.dataset.key);
     const title=el?.querySelector('.hdr-title')?.textContent.trim();
     // Экран, который не открылся ВООБЩЕ, — это не «вкладка ведёт себя не
     // так»: у фабрики каналов открывашка подгружает свой модуль через
     // import('/miniapp/…'), а по file:// такого адреса нет, и обход до экрана
     // не доезжает. Складывать это в один список с настоящими находками
     // значит прятать настоящие за harness-артефактами.
     if (!top && STACK.length===0) { unreachable.push({mod,key:t.key,sid:t.sid}); continue; }
     if (top!==t.sid||STACK.length!==1||chips.length!==m.tabs.length||on.join()!==t.key||noLead(title)!==noLead(m.title))
       bad.push({mod,key:t.key,top,sid:t.sid,len:STACK.length,chips:chips.length,tabs:m.tabs.length,on,title,want:m.title});
   }
   while(STACK.length) back();
 }
 return {bad, unreachable, selfCheck};});
console.log(JSON.stringify({bad: r.bad, unreachable: r.unreachable, self_check: r.selfCheck, errors: errs})); await b.close();
