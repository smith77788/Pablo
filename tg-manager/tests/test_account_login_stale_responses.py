from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOGIN = ROOT / "mini_app/screens/account_login.js"

_HARNESS = r"""
const vm=require('node:vm'), fs=require('node:fs'), assert=require('node:assert/strict');
const els=new Map(), timers=new Map(), reqs=[], toasts=[], errors=[], finished=[];
let seq=0;
const element=id=>{
  if(!els.has(id)) els.set(id,{style:{},classList:{add(){},remove(){},toggle(){}},
    textContent:'',innerHTML:'',value:'',replaceChildren(img){ this.img=img; }});
  return els.get(id);
};
const ctx=vm.createContext({
  document:{getElementById:element,createElement(){return {style:{}};}},
  window:{IS_ADMIN:false},
  _accLoginPhone:'',_accLoginHash:'',_accCodeAccId:null,
  _accQrTimer:null,_accAutoRunning:false,_accAutoTimer:null,
  _accErr:x=>errors.push(x),
  _accProxy:()=>({id:null}),
  _accResendNote:()=>{},
  errRu:e=>e.message,
  toast:x=>toasts.push(x),
  _accDone:x=>{finished.push(x); ctx.accStopQrPoll();},
  setTimeout:f=>{timers.set(++seq,f);return seq;},clearTimeout:id=>timers.delete(id),
  setInterval:f=>{timers.set(++seq,f);return seq;},clearInterval:id=>timers.delete(id),
  api:(url,opts)=>new Promise((resolve,reject)=>reqs.push({url,opts,resolve,reject}))
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
const tick=()=>{
  assert.equal(timers.size,1);
  const [id,f]=timers.entries().next().value; timers.delete(id); f();
};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const png={qr_png:'data:image/png;base64,AA=='};
(async()=>{
 switch(process.argv[2]){
 case 'stale-start': {
   const old=ctx.accQrStart();
   ctx.accSetLoginMethod('phone');
   reqs[0].resolve(png); await old;
   assert.equal(timers.size,0);
   assert.equal(element('accQrHint').style.display,'none');
   assert.equal(element('accQrBox').img,undefined);
   break;
 }
 case 'stale-poll': {
   const first=ctx.accQrStart(); reqs[0].resolve(png); await first;
   tick(); assert.equal(reqs.length,2);
   assert.equal(timers.size,0);
   ctx.accStopQrPoll();
   const second=ctx.accQrStart();
   assert.equal(reqs.length,2,'wait for the older server request');
   reqs[1].resolve({status:'done'}); await flush();
   assert.equal(finished.length,0);
   assert.equal(reqs.length,3);
   reqs[2].resolve(png); await second;
   tick(); assert.equal(reqs.length,4);
   reqs[3].resolve({status:'pending'}); await flush();
   tick(); reqs[4].resolve({status:'done'}); await flush();
   assert.equal(finished.length,1);
   assert.equal(timers.size,0);
   break;
 }
 case 'recovery': {
   const first=ctx.accQrStart(); reqs[0].resolve(png); await first;
   tick(); reqs[1].reject(new Error('expired')); await flush();
   assert.equal(timers.size,0);
   assert.match(element('accQrBox').innerHTML,/новый QR/);
   const second=ctx.accQrStart();
   reqs[2].resolve({qr_png:'https://invalid.example/fixture'});
   await second;
   assert.equal(timers.size,0);
   assert.match(errors.at(-1),/не вернул QR/);
   break;
 }
 case 'stale-2fa': {
   const first=ctx.accQrStart(); reqs[0].resolve(png); await first;
   tick(); reqs[1].resolve({status:'need_2fa'}); await flush();
   assert.equal(timers.size,0);
   element('accQr2fa').value='fiction-only';
   const verify=ctx.accQr2fa();
   assert.equal(element('accQr2fa').value,'');
   ctx.accSetLoginMethod('phone');
   const count=errors.length;
   reqs[2].reject(new Error('outdated')); await verify;
   assert.equal(errors.length,count);
   assert.equal(finished.length,0);
   break;
 }
 case 'private-toast': {
   ctx._accCodeAccId=17;
   const fixture='13579';
   const read=ctx.accPhonePullCode(); reqs[0].resolve({code:fixture}); await read;
   if(element('accPhoneCode').value!==fixture) throw new Error('field not populated');
   if(toasts.some(text=>text.includes(fixture))) throw new Error('notification disclosed the code');
   break;
 }
 default: throw new Error('unknown case');
 }
})().catch(e=>{console.error(e.name+': '+e.message);process.exitCode=1;});
"""


@pytest.mark.parametrize("scenario", ["stale-start", "stale-poll", "recovery", "stale-2fa", "private-toast"])
def test_login_flow_ignores_stale_responses_without_exposing_secrets(scenario):
    if not shutil.which("node"):
        pytest.skip("Node.js нужен для выполнения сценария интерфейса")
    run = subprocess.run(["node", "-e", _HARNESS, str(LOGIN), scenario],
                         check=False, capture_output=True, text=True, timeout=12)
    assert run.returncode == 0, run.stderr
