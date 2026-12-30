"""Payment-reminder receipts: exact frontend handlers & read blocks, synthetic only."""
from __future__ import annotations
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INBOX = (ROOT / "mini_app/screens/crm_inbox.js").read_text("utf-8")
SALES = (ROOT / "mini_app/screens/sales_manager.js").read_text("utf-8")

def _run_node(src):
    node = shutil.which("node")
    assert node, "Node required for receipt UI behavior checks"
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr

def test_confirmation_and_unknown_receipt_behaviors():
    i = INBOX.index("async function inboxRemindPayment(")
    j = INBOX.index("// Кто это:", i)
    k = SALES.index("async function spOrdRemindPayment(")
    n = SALES.index("\n}", k) + 2
    h = SALES.index("async function _spConfirmPaymentReminder(", n)
    end = SALES.index("\n}", h) + 2
    _run_node(r"""const assert=require('node:assert/strict');
let scope,epoch,btn,screen,approved,confirmCalls,posts,feedback,outcome,delivery;
let _ibThreadEpoch=1, STACK_REV=1;
function _editorAuth(){return scope}
function _ibThreadIsCurrent(ep){return ep===_ibThreadEpoch&&screen}
function _ibEl(){return screen?btn:null}
function askConfirm(){confirmCalls++;return new Promise((r,j)=>approved={r,j})}
function toast(x){feedback.push(x)}
function errRu(e,fallback){return fallback||e.message}
function api(path,opts){posts.push([path,opts]);assert.equal(opts.noAuthReplay,true);assert.equal(opts.editorScope,scope);assert(opts.editorActive());if(outcome==='pending')return new Promise((resolve,reject)=>delivery={resolve,reject});if(outcome==='unknown')return Promise.reject(Error('lost'));return Promise.resolve(outcome==='invalid'?{ok:true}:{ok:true,sent:true})}
function fakeButton(){return {disabled:false,isConnected:true,dataset:{oid:901},textContent:'Напомнить',closest(){return screen?this:null}}}
function reset(){scope={token:'synthetic'}; _ibThreadEpoch++;STACK_REV++;btn=fakeButton();screen=true;confirmCalls=0;posts=[];feedback=[];outcome='ok';approved=null;delivery=null}
function esc(s){return String(s)}function dt(s){return '2026-12-30'}
function _spAwaitsPayment(){return true}
""" + INBOX[i:j] + SALES[k:n] + SALES[h:end] + r"""
(async()=>{
 for(const [name,run] of [['crm',()=>inboxRemindPayment(901)],['sales',()=>spOrdRemindPayment(901,btn)]]){
 reset();let p=run();assert(btn.disabled,name+' lock before confirmation');await run();assert.equal(confirmCalls,1);approved.r(false);await p;assert.equal(btn.disabled,false);assert.equal(posts.length,0);
 reset();p=run();approved.r(true);await p;assert.equal(posts.length,1);assert(btn.disabled);assert.match(btn.textContent,/Отправка подтверждена/);
 reset();p=run();scope={token:'next'};approved.r(true);await p;assert.equal(posts.length,0,name+' stale auth');
 reset();p=run();screen=false;approved.r(true);await p;assert.equal(posts.length,0,name+' screen switched');
 reset();p=run();screen=false;STACK_REV++;screen=true;STACK_REV++;approved.r(true);await p;assert.equal(posts.length,0,name+' same-node navigation roundtrip');assert.equal(btn.disabled,false,name+' no action, safely unlocked');
 reset();p=run();const old=btn;old.isConnected=false;btn=fakeButton();approved.r(true);await p;assert.equal(posts.length,0,name+' replaced node');assert.equal(btn.disabled,false);
 reset();p=run();approved.j(Error('confirm unavailable'));await p;assert.equal(btn.disabled,false);assert.equal(posts.length,0);
 reset();outcome='unknown';p=run();approved.r(true);await p;assert.equal(posts.length,1);assert(btn.disabled);await run();assert.equal(posts.length,1);assert.match(btn.textContent,/Обновите данные/);
 reset();outcome='invalid';p=run();approved.r(true);await p;assert(btn.disabled);assert(!feedback.some(x=>x.includes('✅')));assert.match(btn.textContent,/Обновите данные/);
 reset();outcome='pending';p=run();approved.r(true);await new Promise(r=>setImmediate(r));assert.equal(posts.length,1);assert(delivery);screen=false;STACK_REV++;screen=true;STACK_REV++;delivery.reject(Error('lost'));await p;assert(btn.disabled);assert.equal(btn.textContent,'Обновите данные',name+' returned after launch, refresh not retry');assert.equal(feedback.length,0);
 reset();outcome='pending';p=run();approved.r(true);await new Promise(r=>setImmediate(r));assert.equal(posts.length,1);screen=false;STACK_REV++;delivery.reject(Error('lost'));await p;screen=true;STACK_REV++;assert(btn.disabled);assert.equal(btn.textContent,'Обновите данные',name+' settled while hidden');assert.equal(feedback.length,0);
 reset();outcome='pending';p=run();approved.r(true);await new Promise(r=>setImmediate(r));screen=false;STACK_REV++;delivery.resolve({ok:true,sent:true});await p;screen=true;STACK_REV++;assert(btn.disabled);assert.equal(btn.textContent,'Обновите данные',name+' success while hidden is neutral');assert.equal(feedback.length,0);
 reset();outcome='pending';p=run();approved.r(true);await new Promise(r=>setImmediate(r));screen=false;STACK_REV++;scope={token:'changed'};delivery.reject(Error('lost'));await p;assert.equal(btn.textContent,'⏳ Отправка…',name+' never updates another owner');assert.equal(feedback.length,0);
 }
 const protectedMark=_ibOrdersLine({note:'счёт',waiting_order_id:901,reminded_at:'synthetic'});
 assert.match(protectedMark,/Защита от повтора/);
 assert(!protectedMark.includes('Напомнили'));assert(!protectedMark.includes('inboxRemindPayment'));
 const unknown=_ibOrdersLine({note:'счёт',waiting_order_id:901,remind_unknown:true});
 assert.match(unknown,/Защита не проверена/);assert(!unknown.includes('inboxRemindPayment'));
 const clear=_ibOrdersLine({note:'счёт',waiting_order_id:901});assert.match(clear,/data-oid="901"/);assert.match(clear,/data-managed-disabled/);assert(clear.includes('inboxRemindPayment(901)'));
 console.log('29 scoped UI cases passed (26 handler cases + 3 rendering states)');
})().catch(e=>{console.error(e);process.exitCode=1})
""")

def test_sales_row_protection_and_unknown_not_delivery():
    start = SALES.index("        (_spAwaitsPayment(o) && (o.remind_unknown")
    end = SALES.index("        '</div></div>'", start)
    expression = SALES[start:end].strip().rstrip("+").strip()
    _run_node(r"""const assert=require('node:assert/strict'); const esc=String, dt=String;
const _spAwaitsPayment=()=>true; const render=o=>""" + expression + r""";
let r=render({id:901,reminded_at:'x'});assert.match(r,/Защита от повтора/);
assert(!r.includes('spOrdRemindPayment'));r=render({id:901,remind_unknown:true});
assert.match(r,/Защита не проверена/);assert(!r.includes('spOrdRemindPayment'));
r=render({id:901});assert.match(r,/spOrdRemindPayment\(901,this\)/);
assert.match(r,/data-oid="901"/);
""")

def test_read_failure_explicit_on_both_read_paths():
    customer = (ROOT / "services/customer_orders.py").read_text("utf-8")
    sales = (ROOT / "services/mini_app_sales.py").read_text("utf-8")
    i = sales.index("        try:\n            from database import db as _db_rem")
    j = sales.index('        return _json_resp({"orders": orders,', i)
    probe = r"""import asyncio, ast, sys, types, logging, datetime, json
src=json.loads(sys.argv[1]); now=datetime.datetime.now(datetime.timezone.utc)
db=types.ModuleType("database.db"); database=types.ModuleType("database"); database.db=db
svc=types.ModuleType("services"); so=types.ModuleType("services.sales_orders"); so.REMIND_EVERY_S=86400; svc.sales_orders=so
sys.modules.update({"database":database,"database.db":db,"services":svc,"services.sales_orders":so})
class Pool:
    async def fetch(self,*a):return [{}]
scope={"log":logging.getLogger("probe"),"summary":lambda _:[{"waiting_order_id":901}][0],"_SQL":"synthetic"}
fn=next(n for n in ast.parse(src["customer"]).body if isinstance(n,ast.AsyncFunctionDef) and n.name=="for_peer")
exec(compile(ast.Module(body=[fn],type_ignores=[]),"customer_orders.py","exec"),scope)
exec("async def sales(pool,uid,orders):\n"+src["sales"],scope)
async def test():
  for state in ("unknown","error","clear","claimed"):
    async def read(*_):
      if state=="unknown":return None
      if state=="error":raise RuntimeError("synthetic")
      if state=="clear":return {}
      return {"pay_remind:901":now}
    db.notify_dedup_seen=read
    d=await scope["for_peer"](Pool(),701,999)
    order={"id":901};await scope["sales"](Pool(),701,[order])
    for name,row in (("CRM",d),("sales",order)):
      assert bool(row.get("remind_unknown"))==(state in ("unknown","error")),(name,state,row)
      assert bool(row.get("reminded_at"))==(state=="claimed"),(name,state,row)
  print("8 actual read-state cases passed")
logging.disable(logging.CRITICAL)
asyncio.run(test())
"""
    r = subprocess.run([sys.executable, "-c", probe, json.dumps({"customer": customer, "sales": sales[i:j]})],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr


def test_payment_receipts_on_full_and_lazy_mobile():
    import os
    import pytest
    from tests.browser_env import browser_missing_reason

    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    run = subprocess.run(
        ["node", "deploy/scripts/check_payment_receipt_r3_dom.mjs"], cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable}, text=True,
        capture_output=True, timeout=220, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for mode in ("lazy", "full"):
        for width in (320, 390):
            assert f"PASS receipt {mode} {width}" in run.stdout
