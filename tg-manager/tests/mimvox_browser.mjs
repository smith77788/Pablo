// Реальный DOM/навигация, только локальные ответы: без моделей и чужих голосов.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH,args:['--no-sandbox']});
const errors = [], requests = [];
let finishSpeech = null, nextStatus = 200;
async function awaitSpeech(predicate = () => !!finishSpeech) {
  const deadline = Date.now() + 5000;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error('Запрос озвучки не пришёл вовремя');
    await new Promise(resolve=>setTimeout(resolve,10));
  }
}
try {
  const page = await browser.newPage({viewport:{width:320,height:740}});
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const request = route.request(), url = request.url();
    if (url === 'https://mimvox.test/') return route.fulfill({body:'<!doctype html><html><head></head><body></body></html>',contentType:'text/html'});
    if (url === 'https://mimvox.test/api/miniapp/mimvox/speech') {
      requests.push({headers:request.headers(),data:request.postDataJSON()});
      if (nextStatus === 401) { nextStatus = 200; return route.fulfill({status:401,body:'{}',contentType:'application/json'}); }
      return new Promise(resolve => { finishSpeech = async (status=200, body='ID3test-audio', mime='audio/mpeg') => {
        await route.fulfill({status,body,contentType:mime}).catch(() => {}); resolve();
      }; });
    }
    throw new Error('Неожиданный внешний запрос: '+url);
  });
  await page.goto('https://mimvox.test/');
  const source = fs.readFileSync('mini_app/index.html','utf8');
  const styles = [...source.matchAll(/<style[^>]*>[\s\S]*?<\/style>/gi)].map(m=>m[0]).join('');
  await page.setContent('<!doctype html><html><head>'+styles+'<style>'+fs.readFileSync('mini_app/ui_kit.css','utf8')+'</style></head><body><div id="app"><div id="content"><div id="s-more" class="screen show"></div></div></div></body></html>');
  await page.evaluate(() => {
    window.STACK=[];window.STACK_REV=0;window.CUR='more';window.tg={};window.closeAllModals=()=>{};
    window.showTabbar=()=>{};window._syncBackButton=()=>{}; window.TK='initial-token';
    window._reAuth=async()=>{window.TK='renewed-token';window.auths=(window.auths||0)+1};
    window.errRu=(e,fallback)=>/[а-яё]/i.test(e?.message||'')?e.message:fallback;
    window.connection={configured:false,enabled:false,ready:false,voices:[],message:'Сервер не подключён',max_chars:4096};
    window.api=async path=>{if(path!=='/api/miniapp/mimvox')throw Error(path);return connection};
    window.revoked=[];
    const revoke=URL.revokeObjectURL.bind(URL);
    URL.revokeObjectURL=url=>{revoked.push(url);revoke(url)};
  });
  const start = source.indexOf('function push(sid)');
  const end = source.indexOf('// ── Модули из нескольких экранов',start);
  assert.ok(start>0 && end>start);
  await page.addScriptTag({content:source.slice(start,end)});
  await page.addScriptTag({content:fs.readFileSync('mini_app/screens/mimvox.js','utf8')});
  assert.equal(await page.locator('#s-mimvox').count(),0);
  assert.equal(await page.evaluate(()=>Object.hasOwn(mimvoxStore,'state')),false);
  await page.evaluate(()=>{
    const editor=document.createElement('textarea');editor.id='mpText';editor.value='Черновик публикации';document.body.appendChild(editor);
    return mimvoxFromEditor('mpText');
  });
  assert.equal(await page.locator('#mimvoxForm').isVisible(),false);
  assert.match(await page.locator('#mimvoxConnection').innerText(),/Администратор должен настроить/);
  assert.equal(requests.length,0);
  for (const width of [320,390]) {
    await page.setViewportSize({width,height:740});
    await page.evaluate(()=>{connection={configured:null,enabled:null,ready:false,privacy_blocked:true,voices:[],
      message:'Подтверждённая локальная озвучка недоступна; внешняя передача текста запрещена',max_chars:4096};return openMimvox()});
    assert.equal(await page.locator('#mimvoxForm').isVisible(),false);
    assert.match(await page.locator('#mimvoxConnection').innerText(),/внешняя передача текста запрещена/);
    assert.doesNotMatch(await page.locator('#mimvoxConnection').innerText(),/Администратор должен настроить/);
    assert.equal(await page.inputValue('#mimvoxText'),'Черновик публикации');
    await page.evaluate(()=>mimvoxGenerate());
    assert.equal(requests.length,0);
  }
  await page.setViewportSize({width:320,height:740});
  await page.evaluate(()=>{connection={configured:true,enabled:true,ready:true,
    voices:[{id:'own-voice',name:'<img src=x onerror=alert(1)>',language:'ru'}],message:'Готово',max_chars:4096};return openMimvox()});
  assert.equal(await page.inputValue('#mimvoxText'),'Черновик публикации');
  assert.deepEqual(await page.evaluate(()=>STACK),['s-mimvox']);
  assert.equal(await page.locator('#mimvoxVoice img').count(),0);
  assert.match(await page.locator('#mimvoxVoice').innerText(),/<img src=x/);
  await page.evaluate(()=>mimvoxGenerate());
  assert.equal(requests.length,0);
  assert.match(await page.locator('#mimvoxStatus').innerText(),/Подтвердите/);
  await page.check('#mimvoxConsent');
  await page.fill('#mimvoxLanguage','ru');
  nextStatus=401;
  await page.evaluate(()=>{mimvoxGenerate();mimvoxGenerate()});
  await page.waitForFunction(()=>window.auths===1);
  await awaitSpeech(()=>requests.length===2 && !!finishSpeech);
  assert.equal(requests.length,2,'Первый отказ авторизации и один разрешённый запрос, без дубля');
  assert.equal(requests[0].headers.authorization,'Bearer initial-token');
  assert.equal(requests[1].headers.authorization,'Bearer renewed-token');
  assert.deepEqual(requests[1].data,{text:'Черновик публикации',voice:'own-voice',format:'mp3',consent:true,language:'ru'});
  assert.equal(await page.locator('#mimvoxText').isDisabled(),true);
  await finishSpeech(); finishSpeech=null;
  await page.waitForFunction(()=>document.getElementById('mimvoxResult').querySelector('audio'));
  assert.equal(await page.locator('#mimvoxAudio').getAttribute('autoplay'),null);
  assert.equal(await page.locator('#mimvoxResult a').getAttribute('download'),'infragram-mimvox.mp3');
  const [savedAudio] = await Promise.all([
    page.waitForEvent('download'), page.locator('#mimvoxResult a').click(),
  ]);
  assert.equal(savedAudio.suggestedFilename(),'infragram-mimvox.mp3');
  assert.equal(fs.readFileSync(await savedAudio.path(),'utf8'),'ID3test-audio');
  assert.match(await page.locator('#mimvoxStatus').innerText(),/синтезированная речь/);
  assert.equal(await page.locator('#mimvoxCancel').isVisible(),false,'Готовое аудио не показывает отмену завершённого запроса');
  for(const width of [320,390,768]){
    await page.setViewportSize({width,height:740});
    const boxes=await page.locator('#s-mimvox').evaluate(el=>({width:el.clientWidth,scrollWidth:el.scrollWidth,body:document.documentElement.scrollWidth}));
    assert.ok(boxes.scrollWidth<=boxes.width && boxes.body<=width,JSON.stringify(boxes));
    await page.locator('#mimvoxResult a').scrollIntoViewIfNeeded();
    const box=await page.locator('#mimvoxResult a').boundingBox();
    assert.ok(box.y>=0 && box.y+box.height<=740,JSON.stringify(box));
  }
  await page.setViewportSize({width:320,height:740});
  await page.screenshot({path:'/tmp/infragram-mimvox-320.png'});
  const blobUrl=await page.locator('#mimvoxAudio').getAttribute('src');
  await page.fill('#mimvoxText','Исправленный черновик');
  assert.equal(await page.locator('#mimvoxAudio').count(),0,'Старое аудио не остаётся рядом с изменённым текстом');
  assert.match(await page.locator('#mimvoxStatus').innerText(),/Создайте аудио заново/);
  assert.deepEqual(await page.evaluate(()=>revoked),[blobUrl]);
  assert.equal(await page.inputValue('#mpText'),'Черновик публикации','Озвучка не меняет исходный редактор');
  await page.evaluate(()=>{mimvoxGenerate()});
  await awaitSpeech();
  await finishSpeech();finishSpeech=null;
  await page.waitForFunction(()=>document.getElementById('mimvoxAudio'));
  const updatedBlobUrl=await page.locator('#mimvoxAudio').getAttribute('src');
  await page.evaluate(()=>back());
  await page.waitForFunction(()=>revoked.length===2);
  assert.equal(await page.locator('#mimvoxAudio').count(),0);
  assert.deepEqual(await page.evaluate(()=>revoked),[blobUrl,updatedBlobUrl]);
  // Уход с экрана во время ответа запрещает появление запоздавшего аудио.
  await page.evaluate(()=>openMimvox('Второй черновик'));
  await page.check('#mimvoxConsent');
  await page.evaluate(()=>{mimvoxGenerate()});
  await awaitSpeech();
  await page.evaluate(()=>back());
  await finishSpeech(); finishSpeech=null;
  assert.equal(await page.locator('#mimvoxAudio').count(),0);
  await page.evaluate(()=>openMimvox());
  assert.equal(await page.inputValue('#mimvoxText'),'Второй черновик');
  assert.equal(await page.isChecked('#mimvoxConsent'),false);
  // Отмена ожидания не выдаётся за отмену серверной обработки.
  await page.check('#mimvoxConsent');
  await page.evaluate(()=>{mimvoxGenerate()});
  await awaitSpeech();
  await page.click('#mimvoxCancel');
  assert.match(await page.locator('#mimvoxStatus').innerText(),/сервере могла продолжиться/);
  await finishSpeech(); finishSpeech=null;
  assert.equal(await page.locator('#mimvoxAudio').count(),0);
  assert.equal(await page.locator('#mimvoxText').isDisabled(),false);
  // Неверный ответ шлюза не становится скачиваемым HTML или «готовым» аудио.
  await page.evaluate(()=>{mimvoxGenerate()});
  await awaitSpeech();
  await finishSpeech(200,'<script>alert(1)</script>','text/html');finishSpeech=null;
  await page.waitForFunction(()=>document.getElementById('mimvoxStatus').textContent.includes('неподдерживаемый'));
  assert.equal(await page.locator('#mimvoxAudio').count(),0);
  // Реальная кнопка редактора Instagram переносит собственную подпись;
  // режим входящего сообщения аудитории не предлагает озвучивать чужой текст.
  await page.evaluate(()=>{
    window.esc=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    window.escJs=value=>String(value);
    const screen=document.createElement('div');screen.id='s-instagram-tools';screen.className='screen';
    screen.innerHTML='<div id="instagramToolsTabs"></div><div id="instagramToolsForm"></div><div id="instagramToolsResult"></div><div id="instagramToolsStatus"></div><button id="instagramToolsRun"></button><button id="instagramToolsCopy"></button>';
    document.body.appendChild(screen);
  });
  await page.addScriptTag({content:fs.readFileSync('mini_app/screens/instagram_tools.js','utf8')});
  await page.evaluate(()=>{push('s-instagram-tools');instagramToolsMode('reply')});
  assert.equal(await page.locator('#instagramToolsForm [onclick*=mimvox]').count(),0);
  await page.evaluate(()=>instagramToolsMode('caption'));
  await page.fill('#it-text','Наша подпись для озвучки');
  await page.locator('#instagramToolsForm [onclick*=mimvox]').click();
  await page.waitForFunction(()=>document.getElementById('s-mimvox').classList.contains('show'));
  assert.equal(await page.inputValue('#mimvoxText'),'Наша подпись для озвучки');
  assert.equal(await page.inputValue('#it-text'),'Наша подпись для озвучки');
  assert.deepEqual(errors,[]);
  await page.close();
  // Exact production-lazy page, separately from the mounted editor controls.
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),'mimvox-private-'));
  const privateMessage='Подтверждённая локальная озвучка недоступна; внешняя передача текста запрещена';
  try {
    execFileSync(process.env.PYTHON||'python3',['-c','from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])','mini_app',temp]);
    for (const width of [320,390]) {
      const p=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
      const writes=[],pageErrors=[],reads=[];
      p.on('pageerror',e=>pageErrors.push(e.message));
      await p.route('**/*',async r=>{
        const req=r.request(),u=new URL(req.url()),rp=u.pathname;
        if(rp.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
        if(u.hostname!=='private-vox.invalid')return r.abort();
        if(rp==='/api/miniapp/auth')return r.fulfill({json:{token:'synthetic-owner'}});
        if(rp==='/api/miniapp/mimvox'){reads.push(rp);return r.fulfill({json:{configured:null,enabled:null,ready:false,voices:[],max_chars:4096,privacy_blocked:true,message:privateMessage}});}
        if(rp==='/api/miniapp/mimvox/speech'){writes.push(rp);return r.abort();}
        if(rp.startsWith('/api/'))return r.fulfill({json:{ok:true,items:[],rows:[],stats:{}}});
        const f=path.resolve(temp,rp.replace(/^\/miniapp\//,'')||'index.html');
        if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
        return r.fulfill({path:f});
      });
      await p.addInitScript(()=>{
        if(window.top!==window.self)return;window.__lzNoIdle=true;const noop=()=>{};
        const wa={initData:'synthetic-proof',initDataUnsafe:{user:{id:1}},colorScheme:'dark',themeParams:{},platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
      });
      await p.goto('https://private-vox.invalid/miniapp/');
      await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
      await p.evaluate(()=>openMimvox('Synthetic owner draft'));
      assert.equal(await p.locator('#mimvoxForm').isVisible(),false);
      assert.match(await p.locator('#mimvoxConnection').innerText(),/внешняя передача текста запрещена/);
      assert.doesNotMatch(await p.locator('#mimvoxConnection').innerText(),/Администратор должен настроить/);
      assert.equal(await p.inputValue('#mimvoxText'),'Synthetic owner draft');
      await p.evaluate(()=>mimvoxGenerate());
      assert.equal(await p.locator('#mimvoxAudio').count(),0);
      assert.deepEqual(reads,['/api/miniapp/mimvox']);assert.deepEqual(writes,[]);assert.deepEqual(pageErrors,[]);
      assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await p.close();
    }
  } finally { fs.rmSync(temp,{recursive:true,force:true}); }
  console.log('Mimvox: mounted mock workflow, privacy-blocked production-lazy 320/390, zero synthesis requests.');
} finally { await browser.close(); }
