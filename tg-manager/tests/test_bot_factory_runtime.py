"""Drive the Bot Factory screen's real script without any external calls."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def run_screen(case):
    fixture = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const widgets=new Map(), dialogs=[], requests=[], toasts=[], checked=[];
const el=id=>{
  if(!widgets.has(id)) widgets.set(id,{
    value:'',style:{},disabled:false,hidden:false,textContent:'',innerHTML:'',dataset:{},
    addEventListener(){}, setAttribute(){}, focus(){}, closest(){return null;}, querySelector(){return null;},
    replaceChildren(...nodes){this.children=nodes;},
  });
  return widgets.get(id);
};
const receipt={blocked:()=>false,submit:async()=>({ok:true,operation_id:'1',count:1}),acknowledge(){}};
el('bfReceipt').factoryReceipt=receipt;
el('bfName').value='Имя';
el('bfCount').value='1';
const api=(url,opts)=>new Promise((resolve,reject)=>requests.push({url,opts,resolve,reject}));
const ctx=vm.createContext({
  assert, el, requests, dialogs, toasts, checked, api, console, STACK:['s-botfactory'], _BF_MODE:'token',
  document:{getElementById:el,querySelectorAll:()=>checked,createElement:()=>el(Symbol())},
  _ACC_DEAD:new Set(),BOTFATHER_BOT_CAP:20,accRu:s=>s,num:n=>n,
  push(id){if(ctx.STACK.at(-1)!==id)ctx.STACK.push(id);},bfSetMode(){},
  initFactoryReceipt:async()=>{},_renderContactAccPicker(){},
  listOf:(r,key)=>r[key] || [],txt(id,s){el(id).innerHTML=s;},
  esc:v=>String(v??''),errRu:e=>e.message,empty:(a,b,c)=>c,retryCall:v=>v,kpiTone:()=>'',
  plural:(_n,a)=>a,toast:s=>toasts.push(s),tg:{},pollOpResult(){},
  guardFactoryWrite:async(_root,spec)=>{dialogs.push(spec.summary);await spec.success(await spec.perform());},
  tick:()=>new Promise(setImmediate),
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
(async()=>await vm.runInContext(process.argv[2],ctx))().catch(e=>{console.error(e);process.exitCode=1;});
"""
    out = subprocess.run(
        ["node", "-e", fixture, str(ROOT / "mini_app/screens/bot_factory.js"), case],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_invalid_token_is_rejected_locally_without_a_write():
    run_screen(r"""(async()=>{
el('bfToken').value='bad';
const submitting=submitBotFactory();
await tick();
const writes=requests.filter(r=>r.opts?.method==='POST');
for(const request of writes)request.reject(new Error('Fake network only'));
await submitting;
assert.equal(writes.length,0,'malformed input must not trigger a write');
assert.match(el('bfErr').textContent,/формат/i);
})()""")


def test_public_reads_start_together_and_old_refresh_cannot_blank_a_newer_one():
    run_screen(r"""(async()=>{
const a=openBotFactory(), b=openBotFactory();
await tick();
const dashboard=requests.filter(r=>r.url==='/api/miniapp/bot_factory');
const ecosystems=requests.filter(r=>r.url.includes('/ecosystems'));
assert.equal(dashboard.length,2,'dashboard is not dependent on ecosystem response');
assert.equal(ecosystems.length,2);
ecosystems[1].resolve({ecosystems:[{id:23,name:'Новый список'}]});
dashboard[1].resolve({total:3,active:2,recent:[]});
await tick();
ecosystems[0].resolve({ecosystems:[{id:99,name:'Устаревший список'}]});
dashboard[0].resolve({total:77,active:1,recent:[]});
for(const r of requests.filter(r=>r.url.includes('/accounts?')))r.resolve({accounts:[]});
await Promise.all([a,b]);
assert.match(el('botFactoryStats').innerHTML,/>3</);
assert.doesNotMatch(el('botFactoryStats').innerHTML,/>77</);
assert.match(el('bfEcosystem').innerHTML,/Новый список/);
assert.doesNotMatch(el('bfEcosystem').innerHTML,/Устаревший список/);
})()""")


def test_late_success_preserves_edited_draft_and_does_not_reopen_factory():
    run_screen(r"""(async()=>{
const token='42:'+'x'.repeat(30);
el('bfToken').value=token;
el('bfUsername').value='unused';
const submitting=submitBotFactory();
assert.equal(requests.length,1);
const req=requests[0], payload=JSON.parse(req.opts.body);
assert.equal(payload.name,'Имя');
assert.equal(payload.username,undefined);
el('bfBtn').disabled=false; // A shared UI timer must not release the actual write lock.
await submitBotFactory();
assert.equal(requests.length,1,'second click must not dispatch again');
el('bfName').value='Название для следующего бота';
STACK.push('s-bots');
req.resolve({ok:true,bot_id:'110',username:'owned_bot',applied_settings:['name']});
await submitting;
assert.equal(STACK.at(-1),'s-bots');
assert.equal(el('bfName').value,'Название для следующего бота');
assert.equal(el('bfToken').value,'');
assert.match(toasts[0],/owned_bot/);
})()""")


def test_token_errors_do_not_echo_token_or_report_success_without_receipt():
    run_screen(r"""(async()=>{
const token='42:'+'x'.repeat(30);
el('bfToken').value=token;
let p=submitBotFactory();
requests[0].reject(new Error('Ошибка для токена '+token));
await p;
assert.doesNotMatch(el('bfErr').textContent,new RegExp(token));
assert.equal(el('bfToken').value,token);
assert.equal(toasts.length,0);
p=submitBotFactory();
requests[1].resolve({ok:true});
await p;
assert.match(el('bfErr').textContent,/не подтвердил/);
assert.equal(el('bfToken').value,token);
assert.equal(toasts.length,0);
})()""")


def test_new_factory_refuses_over_capacity_and_never_uses_disabled_accounts():
    run_screen(r"""(async()=>{
_BF_MODE='new';
let launches=0;
el('bfReceipt').factoryReceipt.submit=async body=>{
  launches++;
  assert.deepEqual(body.account_ids,[11]);
  return null;
};
checked.push({value:'99',disabled:true,dataset:{remaining:20}},
             {value:'11',disabled:false,dataset:{remaining:1}});
el('bfCount').value='2';
await submitBotFactory();
assert.equal(launches,0);
assert.match(el('bfErr').textContent,/свободных мест/);
el('bfCount').value='1';
await submitBotFactory();
assert.equal(launches,1);
assert.equal(dialogs.length,1);
assert.match(dialogs[0],/Аккаунтов: 1/);
})()""")


def test_eco_removed_on_refresh_requires_explicit_new_choice():
    run_screen(r"""(async()=>{
el('bfEcosystem').value='23';
const refresh=openBotFactory();
await tick();
requests.find(r=>r.url.includes('/ecosystems')).resolve({ecosystems:[]});
requests.find(r=>r.url.includes('/accounts?')).resolve({accounts:[]});
requests.find(r=>r.url==='/api/miniapp/bot_factory').resolve({recent:[]});
await refresh;
assert.match(el('bfEcosystem').innerHTML,/Прежняя экосистема недоступна/);
assert.equal(el('bfEcosystem').value,'23');
el('bfEcosystem').selectedOptions=[{dataset:{unavailable:'1'}}];
el('bfToken').value='42:'+'x'.repeat(30);
await submitBotFactory();
assert.equal(requests.filter(r=>r.opts?.method==='POST').length,0);
assert.match(el('bfErr').textContent,/Выберите доступную экосистему/);
})()""")
