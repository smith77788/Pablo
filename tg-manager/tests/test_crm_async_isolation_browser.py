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
let records=[], drafts={}, calls=[], requests=[], notices=[];
let _deviceProof='fixture-proof', authScope={token:'fixture',proof:_deviceProof,pending:new Map()};
function _editorAuth(){return authScope;}
function api(url,opt={}) {
  calls.push([url,opt]);
  return new Promise((resolve,reject)=>requests.push({url,opt,resolve,reject}));
}
function pending(url, method) { return requests.find(x=>!x.done && x.url===url && (x.opt.method||'GET')===method); }
function answer(url, data, method='GET') {
  const q=pending(url,method); if(!q)throw Error('Missing '+method+' '+url); q.done=true; q.resolve(data);
}
function fail(url, method='GET', error=Error('server unavailable')) {
  const q=pending(url,method); if(!q)throw Error('Missing '+method+' '+url); q.done=true; q.reject(error);
}
function push(sid) {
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
    answer('/api/miniapp/inbox?waiting=1',{threads:[thread(2)],waiting:1,total:2,unread:0});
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
    "private_draft": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[{direction:'in',text:'Проверочный вопрос'}]}); await a;
    _ibEl('ibReplyText').value='Ручной черновик'; _ibKeepDraft();
    const d=inboxAiDraft();
    answer('/api/miniapp/inbox/1/ai-draft',{draft:null,reason:'Локальная модель недоступна; переписка не передаётся внешнему ИИ. Можно ответить вручную.'},'POST'); await d;
    if(_ibEl('ibReplyText').value!=='Ручной черновик'||drafts.inbox_1!=='Ручной черновик')
      throw Error('private refusal destroyed draft');
    if(!_ibEl('ibAiOut').textContent.includes('переписка не передаётся внешнему ИИ')
       || _ibEl('ibAiOut').textContent.includes('Проверьте черновик'))
      throw Error('private refusal did not remain explicit');
    if(calls.some(([url,opt])=>url.endsWith('/reply')&&opt.method==='POST')) throw Error('refusal sent a reply');
""",
    "private_draft_late": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[{direction:'in',text:'Проверочный вопрос'}]}); await a;
    const d=inboxAiDraft();
    const b=openInboxThread(1); answer('/api/miniapp/inbox/2',{messages:[]}); await b;
    _ibEl('ibReplyText').value='Черновик B'; _ibKeepDraft();
    answer('/api/miniapp/inbox/1/ai-draft',{draft:null,reason:'Локальная модель недоступна; переписка не передаётся внешнему ИИ. Можно ответить вручную.'},'POST'); await d;
    if(_ibEl('ibReplyText').value!=='Черновик B'||drafts.inbox_2!=='Черновик B'||_ibEl('ibAiOut').textContent)
      throw Error('stale private refusal crossed thread boundary');
""",
    "wide": r"""
    document.body.classList.add('wide');
    _ibQuery='Клиент 2';
    const list=openInbox(false);
    answer('/api/miniapp/inbox',{threads:[thread(1),thread(2)],total:2,waiting:0,unread:0}); await list;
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
    answer('/api/miniapp/inbox/1/reply',{ok:true},'POST'); await send; await another;
    if(calls.filter(([url])=>url==='/api/miniapp/inbox/1/reply').length!==1)
      throw Error('duplicate send while pending');
    if(drafts.inbox_1!=='Новый черновик'||_ibPeer.peer_user_id!==2)
      throw Error('send completion destroyed new draft or moved operator');
""",
    "reply_unknown": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    for(const receipt of [{},{ok:false},{ok:1},null]) {
      _ibEl('ibReplyText').value='Проверочный текст'; _ibKeepDraft();
      const send=sendInboxReply();
      answer('/api/miniapp/inbox/1/reply',receipt,'POST'); await send;
      if(drafts.inbox_1!=='Проверочный текст'||_ibEl('ibReplyText').value!=='Проверочный текст')
        throw Error('unknown receipt discarded draft');
      if(notices.some(t=>t.includes('✅ Отправлено'))||pending('/api/miniapp/inbox/1','GET'))
        throw Error('unknown receipt looked successful');
      if(!notices.at(-1)?.includes('Проверьте переписку перед повтором'))
        throw Error('unknown receipt did not request verification');
    }
    if(calls.filter(([url])=>url==='/api/miniapp/inbox/1/reply').length!==4)
      throw Error('unexpected retry');
""",
    "reply_confirmed_journal_scope": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    const original='Одинаковый текст';
    _ibEl('ibReplyText').value=original; _ibKeepDraft();
    const send=sendInboxReply();
    const b=openInboxThread(1); answer('/api/miniapp/inbox/2',{messages:[]}); await b;
    const error=Object.assign(Error('synthetic server body'),{status:503,code:'delivery_record_unavailable'});
    fail('/api/miniapp/inbox/1/reply','POST',error); await send;
    if(!_ibEl('ibReplyReceipt').hidden||drafts.inbox_1!==original)
      throw Error('partial receipt crossed peers or cleared draft');
    _ibEl('ibReplyText').value=original; _ibKeepDraft();
    const sendB=sendInboxReply();
    answer('/api/miniapp/inbox/2/reply',{},'POST'); await sendB;
    const again=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await again;
    if(_ibEl('ibReplyReceipt').hidden)throw Error('lost partial receipt when returning to exact thread');
    await sendInboxReply();
    if(calls.filter(([url])=>url==='/api/miniapp/inbox/1/reply').length!==1)
      throw Error('resubmitted delivered draft');
    _ibRows[0].channels[0].bot_id=8;
    const otherBot=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await otherBot;
    if(!_ibEl('ibReplyReceipt').hidden)throw Error('receipt crossed selected bot');
    const sendOther=sendInboxReply();
    const req=pending('/api/miniapp/inbox/1/reply','POST');
    if(JSON.parse(req.opt.body).bot_id!==8)throw Error('incorrect selected bot');
    // Re-open the same peer and bot while the reply is in flight.
    const refresh=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await refresh;
    fail('/api/miniapp/inbox/1/reply','POST',error); await sendOther;
    if(_ibEl('ibReplyReceipt').hidden)throw Error('refreshed same thread missed receipt');
    if(drafts.inbox_1!==original||notices.some(t=>t.includes('synthetic server body')))
      throw Error('lost draft or echoed raw error');
""",
    "reply_scope_retired": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    _ibEl('ibReplyText').value='Одинаковый текст'; _ibKeepDraft();
    const send=sendInboxReply();
    const req=pending('/api/miniapp/inbox/1/reply','POST');
    _deviceProof='fixture-proof-B'; authScope={token:'fixture-B',proof:_deviceProof,pending:new Map()};
    drafts.inbox_1='Одинаковый текст';
    answer('/api/miniapp/inbox/1/reply',{ok:true},'POST'); await send;
    if(drafts.inbox_1!=='Одинаковый текст'||notices.some(t=>t.includes('✅ Отправлено')))
      throw Error('receipt modified or acknowledged a retired owner context');
    if(!req.opt.noAuthReplay||!req.opt.editorScope||req.opt.editorActive())
      throw Error('mutation not fenced from auth replay');
""",
    "reply_stale_thread": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    _ibEl('ibReplyText').value='Старый черновик'; _ibKeepDraft();
    _deviceProof='fixture-proof-B'; authScope={token:'fixture-B',proof:_deviceProof,pending:new Map()};
    const send=sendInboxReply();
    // A stale already-painted reply must not be submitted as the new owner.
    if(pending('/api/miniapp/inbox/1/reply','POST')) {
      answer('/api/miniapp/inbox/1/reply',{ok:true},'POST'); await send;
      throw Error('stale rendered thread admitted a write as new owner');
    }
    await send;
    if(!notices.at(-1)?.includes('Сеанс изменился'))
      throw Error('stale rendered thread did not request reload');
""",
    "reply_failure": r"""
    setupInbox();
    const a=openInboxThread(0); answer('/api/miniapp/inbox/1',{messages:[]}); await a;
    _ibEl('ibReplyText').value='Ручной текст'; _ibKeepDraft();
    const send=sendInboxReply();
    fail('/api/miniapp/inbox/1/reply','POST'); await send;
    if(drafts.inbox_1!=='Ручной текст'||_ibEl('ibReplyText').value!=='Ручной текст'
        ||notices.some(t=>t.includes('✅ Отправлено'))||!notices.at(-1)?.includes('Проверьте переписку перед повтором'))
       throw Error('uncertain transport response lost draft or claimed success');
    if(calls.filter(([url])=>url==='/api/miniapp/inbox/1/reply').length!==1)throw Error('unexpected retry');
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
    "crm_save": r"""
    const id='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', path='/api/miniapp/uch/contacts/'+id;
    const a=openCrmClient(id); answer(path+'?view=crm-card',{contact:{first_name:'Анна',notes:'сейчас',updated_at:'old'}}); await a;
    if(pending(path+'/crm','GET')) { answer(path+'/crm',{crm:null,activity:[],history:[],promises:[],wishes:[],unavailable_sections:[]}); await Promise.resolve(); }
    editCrmClient();
    const notes=document.getElementById('crm-client-notes'); notes.value='Правка';
    const saving=saveCrmClient(new Event('submit',{cancelable:true}));
    if(!notes.readOnly) throw Error('save still allows editing a draft about to be discarded');
    fail(path,'POST'); await saving;
    if(notes.readOnly||notes.value!=='Правка') throw Error('failed save did not restore editor and draft');
    if(notices.some(t=>t.includes('✅'))||records.includes('crm refresh')) throw Error('failed save looked successful');
""",
}

RUNNER = r"""
import fs from 'node:fs';
const {chromium} = await import(process.argv[2]);
const root=process.argv[3], executablePath=process.argv[4], data=JSON.parse(fs.readFileSync(process.argv[5],'utf8'));
const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
try {
  const page=await browser.newPage({viewport:{width:Number(data.width),height:844}});
  await page.setContent('<div class="screen show" id="home"></div><div class="screen" id="s-crm-client"><div id="crmClientBody"></div></div>');
  await page.addScriptTag({content:data.harness});
  for(const name of ['app_settings','crm_inbox','crm_clients']) {
    await page.addScriptTag({path:root+'/mini_app/screens/'+name+'.js'});
  }
  await page.evaluate(source=>eval('(async()=>{'+source+'})()'), data.test);
} finally { await browser.close(); }
"""


@pytest.mark.skipif(not (shutil.which("node") and CHROME and PLAYWRIGHT.is_file()),
                    reason="requires Node Playwright and Chromium")
@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("width", [320,390])
def test_crm_response_is_scoped_to_current_view(name, width, tmp_path):
    import json

    runner = tmp_path / "crm-regression.mjs"
    runner.write_text(RUNNER, encoding="utf-8")
    fixture = tmp_path / "data.json"
    fixture.write_text(json.dumps({"harness": HARNESS, "test": CASES[name], "width": width}), encoding="utf-8")
    result = subprocess.run(["node", str(runner), str(PLAYWRIGHT), str(ROOT), CHROME, str(fixture)],
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
