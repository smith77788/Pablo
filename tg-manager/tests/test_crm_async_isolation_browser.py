"""Real DOM regressions for concurrent CRM requests. All network actions are mocked."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLAYWRIGHT = Path(os.getenv("INFRAGRAM_PLAYWRIGHT",
                           "/opt/codex/cua_node/lib/node_modules/playwright/index.mjs"))
CHROME = os.getenv("INFRAGRAM_CHROMIUM") or shutil.which("chromium")

HARNESS = r"""
let records=[], drafts={}, calls=[], requests=[], notices=[], TK=true, editorProof={}, STACK=[];
const _editorAuth=()=>editorProof;
function api(url,opt={}) {
  calls.push([url,opt]);
  return new Promise((resolve,reject)=>requests.push({url,opt,resolve,reject}));
}
function pending(url, method) { return requests.find(x=>!x.done && x.url===url && (x.opt.method||'GET')===method); }
function answer(url, data, method='GET') {
  const q=pending(url,method); if(!q)throw Error('Missing '+method+' '+url); q.done=true; q.resolve(data);
}
function fail(url, method='GET') {
  const q=pending(url,method); if(!q)throw Error('Missing '+method+' '+url); q.done=true; q.reject(Error('server unavailable'));
}
function push(sid) {
  if (sid==='home') STACK=[];
  else if (STACK.at(-1)!==sid) STACK.push(sid);
  document.querySelectorAll('.screen.show').forEach(x=>x.classList.remove('show'));
  document.getElementById(sid)?.classList.add('show');
}
function esc(s) { return String(s??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;'); }
const escJs=esc, num=String, ago=String, errRu=e=>e.message, errHtml=(m)=>'<p class="error">'+esc(m)+'</p>';
const retryCall=()=>'', empty=(_,s)=>'<p>'+esc(s)+'</p>', telegramAiControls=()=>'';
const liveDictationControls=()=>'';
function txt(id,s) { const el=document.getElementById(id); if(el)el.innerHTML=s; }
function toast(t) { notices.push(t); }
function loadDraft(k) { return drafts[k]||''; }
function saveDraft(k,v) { drafts[k]=v; }
function clearDraft(k) { delete drafts[k]; }
function tplByUse(t) { return t; }
function loadCRM() { records.push('crm refresh'); }
window.thread = id=>({
  name:'Клиент '+id, peer_user_id:id, waiting:false,
  channels:[{source:'relay',label:'бот',bot_id:7}],
});
window.setupInbox = function() {
  _ibRows = [thread(1),thread(2)];
};
"""

CASES = {
    "list": r"""
    const all=openInbox(false), waiting=openInbox(true);
    answer('/api/miniapp/inbox?waiting=1',{threads:[thread(2)],waiting:1,total:2});
    await waiting;
    fail('/api/miniapp/inbox'); await all;
    const list=document.getElementById('s-inbox-body');
    if(!list.textContent.includes('Клиент 2')||list.querySelector('.error')) throw Error('old request replaced current filter');
""",
    "thread": r"""
    setupInbox();
    const a=openInboxThread(0), b=openInboxThread(1);
    answer('/api/miniapp/inbox/2',{messages:[{text:'ответ B'}]}); await b;
    answer('/api/miniapp/inbox/1',{messages:[{text:'личное A'}]}); await a;
    const body=document.getElementById('s-inboxthread-body');
    if(!body.textContent.includes('ответ B')||body.textContent.includes('личное A')) throw Error('thread A leaked into B');
    if(calls.some(([url,opt])=>url==='/api/miniapp/inbox/1/read'&&opt.method==='POST')) throw Error('stale A marked read');
""",
    "draft": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    const d=inboxAiDraft();
    const b=openInboxThread(1); answer('/api/miniapp/inbox/2',{messages:[]}); await b;
    _ibEl('ibReplyText').value='Сообщение для B'; _ibKeepDraft();
    answer('/api/miniapp/inbox/1/ai-draft',{draft:'ИИ про A'},'POST'); await d;
    if(_ibEl('ibReplyText').value!=='Сообщение для B' || drafts.inbox_2!=='Сообщение для B')
      throw Error('AI wrote cross-contact text');
""",
    "edit_draft": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    const d=inboxAiDraft();
    _ibEl('ibReplyText').value='Свой текст'; _ibKeepDraft();
    answer('/api/miniapp/inbox/1/ai-draft',{draft:'Предложение ИИ'},'POST'); await d;
    if(_ibEl('ibReplyText').value!=='Свой текст' || drafts.inbox_1!=='Свой текст')
      throw Error('AI overwrote typing');
    if(!_ibEl('ibAiOut').textContent.includes('Предложение ИИ')) throw Error('AI draft lost');
""",
    "wide": r"""
    document.body.classList.add('wide');
    _ibQuery='Клиент 2';
    const list=openInbox(false);
    answer('/api/miniapp/inbox',{threads:[thread(1),thread(2)],total:2}); await list;
    if(!pending('/api/miniapp/inbox/2','GET') || pending('/api/miniapp/inbox/1','GET'))
      throw Error('wide list opened a hidden conversation');
    answer('/api/miniapp/inbox/2',{messages:[]});
    await Promise.resolve();
    if(!document.getElementById('s-inbox-pane').textContent.includes('Клиент 2'))
      throw Error('wide pane did not retain selected thread');
""",
    "reply": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    _ibEl('ibReplyText').value='Первый текст'; _ibKeepDraft();
    const send=sendInboxReply();
    _ibEl('ibReplyText').value='Новый черновик'; _ibKeepDraft();
    const another=sendInboxReply();
    const b=openInboxThread(1); answer('/api/miniapp/inbox/2',{messages:[]}); await b;
    answer('/api/miniapp/inbox/1/reply',{},'POST'); await send; await another;
    if(calls.filter(([url])=>url==='/api/miniapp/inbox/1/reply').length!==1)
      throw Error('duplicate send while pending');
    if(drafts.inbox_1!=='Новый черновик'||_ibPeer.peer_user_id!==2)
      throw Error('send completion destroyed new draft or moved operator');
""",
    "return_after_load": r"""
    setupInbox();
    const first=openInboxThread(0);
    push('home');
    answer('/api/miniapp/inbox/1',{messages:[{text:'не прочитано'}]}); await first;
    push('s-inboxthread');
    const body=document.getElementById('s-inboxthread-body');
    if(body.querySelector('.spin')||!body.textContent.includes('Обновить'))
      throw Error('same view returned to a dead spinner');
    if(pending('/api/miniapp/inbox/1/read','POST')) throw Error('hidden conversation marked read');
    const again=refreshInboxThread();
    answer('/api/miniapp/inbox/1',{messages:[{text:'теперь видно'}]}); await again;
    if(!body.textContent.includes('теперь видно')) throw Error('could not reload paused thread');
""",
    "crm_return_after_load": r"""
    const id='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
    const a=openCrmClient(id);
    push('home');
    answer('/api/miniapp/uch/contacts/'+id+'?view=crm-card',{contact:{first_name:'Анна'}});
    await a;
    push('s-crm-client');
    const body=document.getElementById('crmClientBody');
    if(body.querySelector('.spin')||!body.textContent.includes('Анна'))
      throw Error('same CRM card returned to a dead spinner');
""",
    "crm_summary_error_retry": r"""
    push('s-crm');
    const pipeline='/api/miniapp/uch/crm/pipeline', forecast='/api/miniapp/crm/funnel_analytics';
    crmAct('tools');
    const summary=document.getElementById('crmSummary');
    if(!summary.textContent.includes('Загружаем')) throw Error('summary loading state missing');
    fail(pipeline); await Promise.resolve();
    const retry=summary.querySelector('button');
    if(!retry || !summary.textContent.includes('Не удалось загрузить сводку CRM'))
      throw Error('failed CRM pipeline is indistinguishable from empty');
    if(!document.getElementById('crmStageBar').textContent.includes('Все')) throw Error('filters disappeared');
    retry.click(); retry.click();
    if(calls.filter(([url])=>url===pipeline).length!==2) throw Error('duplicate or missing retry');
    answer(pipeline,{stages:[{stage:'proposal',count:2,by_currency:{USD:50}}],cold_now:1});
    await Promise.resolve();
    answer(forecast,{forecast_by_currency:{USD:30}}); await Promise.resolve();
    if(!summary.textContent.includes('В работе') || !summary.textContent.includes('30 USD') ||
       summary.textContent.includes('Не удалось')) throw Error('retry did not restore the pipeline');
""",
    "crm_summary_empty_and_stale": r"""
    push('s-crm');
    const pipeline='/api/miniapp/uch/crm/pipeline', forecast='/api/miniapp/crm/funnel_analytics';
    crmAct('tools');
    const outgoing=pending(pipeline,'GET');
    push('home');
    if(outgoing.opt.editorActive()) throw Error('hidden CRM retained request admission');
    fail(pipeline); await Promise.resolve();
    if(document.getElementById('crmSummary').textContent.includes('Не удалось'))
      throw Error('a retired request painted after Back');
    push('s-crm');
    crmAct('tools');
    const old=pending(pipeline,'GET'); old.done=true;
    editorProof={}; crmAct('tools');
    answer(pipeline,{stages:[]}); await Promise.resolve();
    if(pending(forecast,'GET')) { answer(forecast,{}); await Promise.resolve(); }
    const summary=document.getElementById('crmSummary');
    if(!summary.textContent.includes('В сводке пока нет сделок')) throw Error('empty state missing');
    old.resolve({stages:[{stage:'won',count:999,by_currency:{USD:999}}]}); await Promise.resolve();
    if(summary.textContent.includes('999') || !summary.textContent.includes('В сводке пока нет сделок'))
      throw Error('superseded summary crossed authorization scope');
    crmAct('tools');
    answer(pipeline,{stages:[{stage:'proposal',count:1,by_currency:{USD:40}}]}); await Promise.resolve();
    const retired=pending(forecast,'GET'); retired.done=true;
    crmAct('tools');
    answer(pipeline,{stages:[{stage:'proposal',count:2,by_currency:{USD:50}}],won_by_bot_30d:{bot:2}}); await Promise.resolve();
    answer(forecast,{forecast_by_currency:{USD:26}}); await Promise.resolve();
    retired.resolve({forecast_by_currency:{USD:999}}); await Promise.resolve();
    if(summary.textContent.includes('999') || !summary.textContent.includes('26 USD'))
      throw Error('superseded forecast won the race');
    const tiles=Array.from(summary.querySelectorAll('button'));
    const won=tiles.find(tile=>tile.textContent.includes('Выиграно'));
    if(tiles.length!==2 || !won || won.getAttribute('onclick')!=="crmAct('slice','won')" ||
       !won.textContent.includes('бот закрыл 2 за 30 дн.') ||
       tiles.filter(tile=>tile.textContent.includes('бот закрыл')).length!==1)
      throw Error("bot attribution not shown exclusively on the existing Won tile");
""",
    "crm_save": r"""
    const id='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', path='/api/miniapp/uch/contacts/'+id;
    const a=openCrmClient(id); answer(path+'?view=crm-card',{contact:{first_name:'Анна',notes:'сейчас',updated_at:'old'}}); await a;
    editCrmClient();
    const notes=document.getElementById('crm-client-notes'); notes.value='Правка';
    const saving=saveCrmClient(new Event('submit',{cancelable:true}));
    if(!notes.readOnly) throw Error('save still allows editing a draft about to be discarded');
    fail(path,'POST'); await saving;
    if(notes.readOnly||notes.value!=='Правка') throw Error('failed save did not restore editor and draft');
""",
}

RUNNER = r"""
import fs from 'node:fs';
const {chromium} = await import(process.argv[2]);
const root=process.argv[3], executablePath=process.argv[4], data=JSON.parse(fs.readFileSync(process.argv[5],'utf8'));
const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
try {
  const page=await browser.newPage({viewport:{width:data.width,height:844}});
  await page.setContent('<div class="screen show" id="home"></div><div class="screen" id="s-crm-client"><div id="crmClientBody"></div></div><div class="screen" id="s-crm"><div id="crmTools"></div></div>');
  await page.addScriptTag({content:data.harness});
  for(const name of ['app_settings','app_contacts','crm_inbox','crm_clients']) {
    await page.addScriptTag({path:root+'/mini_app/screens/'+name+'.js'});
  }
  await page.evaluate(source=>eval('(async()=>{'+source+'})()'), data.test);
} finally { await browser.close(); }
"""


@pytest.mark.skipif(not (shutil.which("node") and CHROME and PLAYWRIGHT.is_file()),
                    reason="requires Node Playwright and Chromium")
@pytest.mark.parametrize("name,width", [
    (name, width) for name in CASES for width in ((320, 390) if name.startswith("crm_summary") else (390,))
])
def test_crm_response_is_scoped_to_current_view(name, width, tmp_path):
    import json

    runner = tmp_path / "crm-regression.mjs"
    runner.write_text(RUNNER, encoding="utf-8")
    fixture = tmp_path / "data.json"
    fixture.write_text(json.dumps({"harness": HARNESS, "test": CASES[name], "width": width}), encoding="utf-8")
    result = subprocess.run(["node", str(runner), str(PLAYWRIGHT), str(ROOT), CHROME, str(fixture)],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
