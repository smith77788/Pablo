import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LAUNCH, chromiumOf } from './_chrome.mjs';

const baseline = process.argv.includes('--baseline');
// BIGINT serializes with a compatibility number and an exact companion string.
const exactId = '9007199254740993';
const output = fs.mkdtempSync(path.join(os.tmpdir(), 'compact-queue-'));
let browser;
const body = ('Подробный текст: подтверждённые шаги и результаты. ').repeat(20) + 'Последняя строка.';
try {
  execFileSync(process.env.PYTHON || 'python3', ['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir("mini_app",sys.argv[1])', output]);
  browser = await (await chromiumOf()).launch(LAUNCH);
  for (const [width, color] of [[320,'dark'],[390,'light'],[1280,'dark']]) {
    const page = await browser.newPage({viewport:{width,height:844},serviceWorkers:'block'});
    page.setDefaultTimeout(6000);
    const errors = [], reads = [], filters = [];
    let unread = true;
    page.on('pageerror', e => {
      // The lazy offscreen sandbox cannot read serviceWorker in this fixture.
      if (!e.message.startsWith("Failed to read the 'serviceWorker' property from 'Navigator': Service worker is disabled because the context is sandboxed")) errors.push(e.message);
    });
    await page.route('**/*', async route=>{
      const r=route.request(), u=new URL(r.url()), p=u.pathname;
      if (u.hostname!=='queue.test') return route.abort();
      if (p.endsWith('/telegram-web-app.js')) return route.fulfill({contentType:'application/javascript',body:''});
      if (p==='/api/miniapp/notifications/read') {
        reads.push(r.postDataJSON()); unread=false; return route.fulfill({json:{unread:0}});
      }
      if (p==='/api/miniapp/notifications') {
        const pref = u.searchParams.get('pref');
        const unreadOnly = u.searchParams.get('unread') === '1';
        filters.push({pref, unreadOnly});
        return route.fulfill({json:{unread:Number(unread),kinds:[
          ['operations','Операции'],['guard','Ограничения и защита'],['subs','Новые подписчики'],
          ['search','Позиции в поиске'],['leads','Лиды и заявки'],['reports','Отчёты'],['advice','Советы']
        ].map(([key,label])=>({key,label,icon:'🔔'})),page:{has_more:false},items:pref === 'advice' || (unreadOnly && !unread) ? [] : [
          {id:Number(exactId),id_text:exactId,icon:'🔔',kind:'Событие',created_at:new Date().toISOString(),title:'Операция завершена',body,unread,link:{fn:'openOpDetail',arg:11}},
          {id:8,icon:'🔔',kind:'Событие',created_at:new Date(Date.now()-86400000).toISOString(),title:'Предыдущее событие',body:'Краткий итог.'},
        ]}});
      }
      if(p==='/api/miniapp/operations')return route.fulfill({json:{total:0,operations:[],counts:{done:19311,running:2,pending:7,paused:3,failed:15},types:[]}});
      if(p==='/api/miniapp/auth')return route.fulfill({json:{token:'synthetic',user_id:1}});
      if(p.startsWith('/api/')) return route.fulfill({json:{ok:true}});
      const name=p.replace(/^\/miniapp\//,'')||'index.html';
      const file=path.resolve(output,name);
      if(!file.startsWith(output+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file,contentType:{'.html':'text/html','.js':'application/javascript','.css':'text/css'}[path.extname(file)]});
    });
    await page.addInitScript(theme=>{
      if (window.top !== window.self) return;
      window.__lzNoIdle=true;
      const noop=()=>{};
      const wa={initData:'synthetic',initDataUnsafe:{user:{id:1}},version:'8.0',platform:'android',colorScheme:theme,themeParams:{},
        ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      localStorage.setItem('infragram_session_token','synthetic');
    },color);
    await page.goto('https://queue.test/miniapp/');
    await page.evaluate(()=>openOps());
    await page.waitForFunction(()=>document.getElementById('opsKpi').children.length===6);
    if (!baseline) await page.waitForFunction(()=>!!document.getElementById('compactQueueStyles')?.sheet);
    const ops = await page.locator('#opsKpi').evaluate(el=>({
      h:Math.round(el.getBoundingClientRect().height),
      rows:new Set([...el.children].map(c=>Math.round(c.getBoundingClientRect().top))).size,
      overflow:el.scrollWidth>el.clientWidth
    }));
    await page.evaluate(()=>openNotificationsFeed());
    await page.locator('#nfList').getByText('Операция завершена').waitFor();
    const inbox = await page.locator('#nfChips').evaluate(el=>Math.round(el.getBoundingClientRect().height));
    const item = await page.locator('#nfList').evaluate(el=>Math.round(el.querySelector('details,.li').getBoundingClientRect().height));
    if (!baseline) {
      assert.equal(ops.rows,1);
      assert.equal(ops.overflow,false);
      assert.ok(ops.h<=52 && inbox<=50 && item<=58);
      const cat=page.getByRole('combobox',{name:'Категория уведомлений'});
      await cat.selectOption('reports');
      await page.waitForFunction(()=>document.querySelector('#nfCategory')?.value==='reports');
      assert.deepEqual(filters.at(-1),{pref:'reports',unreadOnly:false});
      const summary=page.locator('#nf-summary-'+exactId);
      assert.equal(await page.getByText('Последняя строка.',{exact:false}).isVisible(),false);
      await summary.focus();
      await page.keyboard.press('Enter');
      await page.getByText('Последняя строка.',{exact:false}).waitFor();
      await page.waitForFunction(id=>{
        const secondary=document.getElementById('nf-summary-'+id)?.querySelector('.li-sub')?.textContent;
        return typeof secondary==='string'&&!secondary.includes('Новое');
      },exactId);
      assert.deepEqual(reads,[{ids:[exactId]}]);
      assert.equal(await page.locator('details[open]').count(),1);
      await page.keyboard.press('Enter');
      assert.equal(await page.locator('details[open]').count(),0);
      assert.equal(await page.locator('#nfList').getByText('Сегодня',{exact:true}).count(),1);
      assert.equal(await page.locator('#nfList').getByText('Вчера',{exact:true}).count(),1);
      const reset=page.getByRole('button',{name:'Сбросить отбор'});
      const onlyUnread=page.getByRole('button',{name:'Только непрочитанные'});
      await onlyUnread.click();
      await reset.waitFor();
      assert.deepEqual(filters.at(-1),{pref:'reports',unreadOnly:true});
      await reset.click();
      await summary.waitFor();
      assert.deepEqual(filters.at(-1),{pref:null,unreadOnly:false});
      assert.equal(await cat.inputValue(),'');
      await cat.selectOption('advice');
      await reset.waitFor();
      assert.deepEqual(filters.at(-1),{pref:'advice',unreadOnly:false});
      await reset.click();
      await summary.waitFor();
      assert.deepEqual(filters.at(-1),{pref:null,unreadOnly:false});
    }
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,ops,inbox,item}));
    await page.close();
  }
} finally {
  if(browser) await browser.close();
  fs.rmSync(output,{recursive:true,force:true});
}
