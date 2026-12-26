// Настоящий DOM + поддельный SpeechRecognition: ни микрофона, ни Telegram-запросов.
import fs from 'node:fs';
import http from 'node:http';
import assert from 'node:assert/strict';
import {chromiumOf, LAUNCH} from '../deploy/scripts/_chrome.mjs';
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH, args:['--no-sandbox']});
const errors = [];
const html = fs.readFileSync('mini_app/index.html','utf8').replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '');
const server=http.createServer((req,res)=>{
  if(req.url==='/ui_kit.css'){res.setHeader('Content-Type','text/css');return res.end(fs.readFileSync('mini_app/ui_kit.css'))}
  res.setHeader('Content-Type','text/html');
  res.setHeader('Permissions-Policy',req.url==='/denied'?'microphone=()':'microphone=(self)');
  res.end(html);
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const origin='http://127.0.0.1:'+server.address().port;
try {
  const page = await browser.newPage({viewport:{width:320,height:740}});
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(origin);
  assert.equal(await page.evaluate(()=>(document.permissionsPolicy||document.featurePolicy).allowsFeature('microphone')),true);
  await page.evaluate(() => {
    Object.defineProperty(window, 'isSecureContext', {value:true});
    window.recognitions=[]; window.sent=0;
    window.SpeechRecognition=class {
      static async available(options){if(options.processLocally!==true)throw Error('external availability');return 'available'}
      get processLocally(){return this.local===true} set processLocally(v){this.local=v}
      constructor(){recognitions.push(this)} start(){if(!this.processLocally)throw Error('external start');this.onstart?.()} abort(){this.aborted=true} stop(){this.stopped=true}
      emit(text, final){const r=[{transcript:text}];r.isFinal=final;this.onresult?.({resultIndex:0,results:[r]})}
    };
    window._deviceProof='fixture-proof';const authScope={proof:window._deviceProof,token:'fixture',pending:new Map()};
    window._editorAuth=()=>authScope;
    window.VAULT_CHAT=17;window.VAULT_READ_ONLY=false;window.VAULT_CAN_REPLY=true;
    window.esc=s=>String(s||'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    window.autoGrowInput=()=>{};window.loadDraft=()=>'';window.saveDraft=()=>{};window.tplByUse=x=>x;
    window.push=id=>{document.querySelectorAll('.screen').forEach(s=>s.classList.remove('show'));document.getElementById(id).classList.add('show')};
    window.errRu=e=>e.message;window.errHtml=x=>x;
    window.api=async path=>{
      if(path.endsWith('/reply')){sent++;throw new Error('Отправка запрещена в тесте')}
      if(path.endsWith('/read')) return {};
      if(path.includes('templates'))return {templates:[]};
      return {messages:[]};
    };
    push('s-vaultchat');document.getElementById('vchatComposer').style.display='flex';
  });
  // Load the real current screen-mount entry after stripping global scripts.
  const shell=fs.readFileSync('mini_app/screens/app_settings.js','utf8');
  const begin=shell.indexOf('function _mountClassicScreen('), end=shell.indexOf('// Поле ответа в Хранилище',begin);
  assert.ok(begin>=0&&end>begin);
  await page.addScriptTag({content:shell.slice(begin,end)});
  for(const file of ['live_dictation','vault_dialogs','crm_inbox']) await page.addScriptTag({content:fs.readFileSync('mini_app/screens/'+file+'.js','utf8')});
  await page.evaluate(()=>liveDictationMountVault());
  async function measure(context) {
    const sizes=await page.locator('#'+context+'Dictation button:visible').evaluateAll(nodes=>nodes.map(n=>{const r=n.getBoundingClientRect();return {w:r.width,h:r.height,left:r.left,right:r.right}}));
    assert.ok(sizes.length>0);
    for(const s of sizes){assert.ok(s.w>=43.99&&s.h>=43.99,JSON.stringify(s));assert.ok(s.left>=0&&s.right<=320,JSON.stringify(s))}
  }
  for(const context of ['vault','inbox']) {
    if(context==='inbox') await page.evaluate(async()=>{_ibRows=[{peer_user_id:18,name:'Клиент',channels:[{source:'relay'}]}];await openInboxThread(0)});
    await measure(context);
    await page.locator('#'+context+'Dictation [data-dictation-start]').click();
    await page.waitForFunction(()=>recognitions.at(-1)?.processLocally===true);
    await measure(context);
    await page.evaluate(()=>recognitions.at(-1).emit('Ещё распознаётся',false));
    const editor=page.locator(context==='vault'?'#vchatInput':'#ibReplyText');
    assert.equal(await editor.inputValue(),'');
    await page.evaluate(()=>recognitions.at(-1).emit('Готовый текст',true));
    assert.equal(await editor.inputValue(),'Готовый текст');
    await editor.fill('Правка оператора');
    assert.ok(await page.evaluate(()=>recognitions.at(-1).aborted));
    const previousCount=await page.evaluate(()=>recognitions.length);
    await page.locator('#'+context+'Dictation [data-dictation-start]').click();
    await page.waitForFunction(n=>recognitions.length===n+1,previousCount);
    await page.evaluate(()=>push('s-home'));
    await page.waitForFunction(()=>recognitions.at(-1).aborted);
    assert.equal(await page.evaluate(()=>sent),0);
    if(context==='vault') await page.evaluate(()=>push('s-vaultchat'));
  }
  const denied=await browser.newPage();
  denied.on('pageerror',e=>errors.push(e.message));
  await denied.goto(origin+'/denied');
  assert.equal(await denied.evaluate(()=>(document.permissionsPolicy||document.featurePolicy).allowsFeature('microphone')),false);
  await denied.evaluate(()=>{
    window.recognitions=[];window.SpeechRecognition=class {constructor(){recognitions.push(this)} start(){throw new Error('Policy denied: recognizer must never start')}};
    window._deviceProof='fixture-proof';const authScope={proof:window._deviceProof,token:'fixture',pending:new Map()};
    window._editorAuth=()=>authScope;
    window.VAULT_CHAT=17;window.VAULT_READ_ONLY=false;window.VAULT_CAN_REPLY=true;
  });
  await denied.addScriptTag({content:fs.readFileSync('mini_app/screens/live_dictation.js','utf8')});
  await denied.evaluate(()=>{
    document.getElementById('vchatComposer').insertAdjacentHTML('beforebegin',liveDictationControls('vault'));
    liveDictationStart('vault');
  });
  assert.equal(await denied.locator('#vaultDictation [data-dictation-start]').count(),0);
  assert.ok((await denied.locator('#vaultDictation').textContent()).includes('недоступна'));
  assert.equal(await denied.evaluate(()=>recognitions.length),0);
  assert.deepEqual(errors,[]);
  console.log('OK: 320px, кнопки ≥44px, промежуточный/финальный текст, ручная правка, уход с экрана, без отправки; real HTTP microphone=(self)/()');
} finally {await browser.close();await new Promise(resolve=>server.close(resolve))}
