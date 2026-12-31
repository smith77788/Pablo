// Production-lazy mobile command receipts, synthetic fixtures only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {test,before,after} from 'node:test';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
const root=fileURLToPath(new URL('../../',import.meta.url));
let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'bot-commands-scope-'));
  execFileSync(process.env.PYTHON||'python3',['-c',
    'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2])',
    process.env.BOT_COMMANDS_SOURCE_DIR||path.join(root,'mini_app'),temp],{cwd:root});
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{await browser?.close();if(temp)fs.rmSync(temp,{recursive:true,force:true});});
const cmd=(command,description)=>({command,description});
const old=cmd('private_old','Synthetic private menu');
const current=cmd('current','Current menu');
async function fixture(t,width){
  const p=await browser.newPage({viewport:{width,height:830},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(6500);
  const reads=[],writes=[],otherWrites=[],errors=[];
  let auths=0,putStatus=200,holdPut=false,releasePut;
  p.on('pageerror',e=>errors.push(e.message));
  const next=async()=>{
    for(let i=0;i<200&&!reads.length;i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(reads.length,'Expected a commands GET');
    return reads.shift();
  };
  await p.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),route=u.pathname;
    if(route.endsWith('/telegram-web-app.js'))return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='commands.invalid')return r.abort();
    if(route==='/api/miniapp/auth')return r.fulfill({json:{token:'synthetic-'+ ++auths}});
    if(/^\/api\/miniapp\/bot\/\d+\/commands$/.test(route)){
      if(req.method()==='GET'){
        await new Promise(resolve=>reads.push({route,reply:async (json,status=200)=>{
          await r.fulfill({status,json});resolve();
        }}));
      }else{
        assert.equal(req.method(),'PUT');
        writes.push({route,body:req.postDataJSON()});
        if(holdPut)await new Promise(resolve=>{releasePut=resolve;});
        await r.fulfill({status:putStatus,json:putStatus===200?{ok:true}:{error:'fixture expired'}});
      }
      return;
    }
    if(route.startsWith('/api/')){
      if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(route))otherWrites.push(route);
      return r.fulfill({json:{ok:true,rows:[],items:[],stats:{},accounts:[],bots:[],channels:[],sessions:[]}});
    }
    const f=path.resolve(temp,route.replace(/^\/miniapp\//,'')||'index.html');
    if(!f.startsWith(temp+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())return r.fulfill({status:404});
    return r.fulfill({path:f});
  });
  await p.addInitScript(w=>{
    if(window.top!==window.self)return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    window.commandWA={initData:'proof-a',initDataUnsafe:{user:{id:1}},colorScheme:w===320?'dark':'light',themeParams:{},
      platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
      setHeaderColor:noop,setBackgroundColor:noop,HapticFeedback:{impactOccurred:noop},
      BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:window.commandWA}),set:noop});
  },width);
  await p.goto('https://commands.invalid/miniapp/');
  await p.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await p.waitForFunction(()=>window.loadSummary?.request>0&&!window.loadSummary.pending);
  const open=async(id,commands)=>{
    await p.evaluate(id=>openBotCommands(id),id);
    const r=await next();
    assert.equal(r.route,'/api/miniapp/bot/'+id+'/commands');
    if(commands!==undefined)await r.reply({commands});
    return r;
  };
  const rotate=()=>p.evaluate(()=>{window.commandWA.initData='proof-b';window.dispatchEvent(new Event('focus'));});
  const wait=()=>p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const controls=()=>p.locator('#s-botcommands button[onclick="openCmdModal()"]');
  const fill=async()=>{
    await controls().tap();
    await p.locator('#cmdName').fill('new_command');
    await p.locator('#cmdDesc').fill('Synthetic draft');
  };
  t.after(()=>{assert.deepEqual(otherWrites,[]);assert.deepEqual(errors,[]);});
  return {p,open,next,rotate,wait,controls,fill,reads,writes,setPutStatus:v=>putStatus=v,auths:()=>auths,hold:()=>holdPut=true,release:()=>releasePut?.()};
}

for(const width of [320,390]){
  test(width+' commands: rendered private receipt and draft retire on proof change',async t=>{
    const {p,open,rotate,fill,controls,writes}=await fixture(t,width);
    await open(11,[old]);
    await p.getByText(old.description,{exact:true}).waitFor();
    await fill();
    await rotate();
    assert.doesNotMatch(await p.locator('#cmdList').innerText(),/private_old|Synthetic private menu/);
    assert.equal(await p.locator('#cmdMbg').isVisible(),false);
    assert.equal(await p.locator('#cmdDesc').inputValue(),'');
    assert.equal(await controls().isDisabled(),true);
    await p.evaluate(()=>{saveCmd();});
    assert.deepEqual(writes,[]);
  });
  test(width+' commands: late old-proof GET cannot paint',async t=>{
    const {p,open,rotate,wait,controls,writes}=await fixture(t,width);
    const pending=await open(11);
    await rotate();
    await pending.reply({commands:[old]});
    await wait();
    assert.doesNotMatch(await p.locator('#cmdList').innerText(),/private_old|Synthetic private menu/);
    assert.equal(await controls().isDisabled(),true);
    assert.deepEqual(writes,[]);
  });
  test(width+' commands: changed proof cancels pending removal confirmation',async t=>{
    const {p,open,rotate,writes,wait}=await fixture(t,width);
    await open(11,[old]);
    await p.getByText(old.description,{exact:true}).waitFor();
    await p.evaluate(()=>{window.askConfirm=()=>new Promise(r=>window.answer=r);});
    await p.locator('#cmdList [data-bot-cmd-delete]').tap();
    await p.waitForFunction(()=>typeof window.answer==='function');
    await rotate();
    await p.evaluate(()=>{window.answer(true);});
    await wait();
    assert.deepEqual(writes,[]);
  });
  test(width+' commands: write 401 does not replay whole menu',async t=>{
    const {p,open,fill,writes,setPutStatus,auths}=await fixture(t,width);
    await open(11,[current]);
    await p.getByText(current.description,{exact:true}).waitFor();
    await fill();
    setPutStatus(401);
    const prior=auths();
    await p.locator('#cmdSaveBtn').tap();
    await p.waitForFunction(()=>!document.getElementById('cmdSaveBtn').disabled);
    assert.equal(writes.length,1);
    assert.equal(auths(),prior);
  });
  test(width+' commands: failed read clears spinner, retry restores confirmed controls',async t=>{
    const {p,open,next,reads,controls,writes}=await fixture(t,width);
    const pending=await open(11);
    await p.locator('#cmdList .spin-wrap').waitFor();
    assert.equal(await controls().isDisabled(),true);
    await pending.reply({error:'Synthetic unavailable'},503);
    // Existing API performs two bounded GET retries for a platform 503.
    // Supply both failures rather than changing production retry policy.
    for(let attempt=0;attempt<2;attempt++){
      for(let i=0;i<400&&!reads.length;i++)await new Promise(r=>setTimeout(r,10));
      const automatic=await next();
      assert.equal(automatic.route,'/api/miniapp/bot/11/commands');
      await automatic.reply({error:'Synthetic unavailable'},503);
    }
    const retry=p.locator('#cmdList button');
    await retry.waitFor();
    assert.equal(await p.locator('#cmdList .spin-wrap').count(),0);
    assert.equal(await controls().isDisabled(),true);
    await retry.tap();
    const fresh=await next();
    assert.equal(fresh.route,'/api/miniapp/bot/11/commands');
    await fresh.reply({commands:[current]});
    await p.getByText(current.description,{exact:true}).waitFor();
    assert.equal(await controls().isDisabled(),false);
    assert.equal(await p.locator('#cmdList .spin-wrap').count(),0);
    assert.deepEqual(writes,[]);
  });
  test(width+' commands: malformed receipt cannot enable changes',async t=>{
    const {p,open,controls,writes}=await fixture(t,width);
    const pending=await open(11);
    await pending.reply({commands:[{command:'private_old'}]});
    await p.getByText(/Сервер не вернул список команд/).waitFor();
    assert.equal(await controls().isDisabled(),true);
    await p.evaluate(()=>{openCmdModal();saveCmd();clearBotCommands();});
    assert.deepEqual(writes,[]);
  });
  test(width+' commands: late admitted save cannot close or overwrite a different bot draft',async t=>{
    const {p,open,fill,writes,hold,release,wait}=await fixture(t,width);
    await open(11,[old]);
    await p.getByText(old.description,{exact:true}).waitFor();
    await fill();hold();
    await p.locator('#cmdSaveBtn').tap();
    for(let i=0;i<150&&!writes.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(writes.length,1);
    await open(22,[current]);
    await p.getByText(current.description,{exact:true}).waitFor();
    await fill();
    await p.locator('#cmdDesc').fill('Different bot draft');
    release();await wait();
    assert.equal(await p.locator('#cmdMbg').isVisible(),true);
    assert.equal(await p.locator('#cmdDesc').inputValue(),'Different bot draft');
    assert.equal(writes.length,1);
  });
  test(width+' commands: reopening the same bot cannot read or mutate an unconfirmed write',async t=>{
    const {p,open,next,fill,reads,writes,hold,release,wait,controls}=await fixture(t,width);
    await open(11,[old]);
    await p.getByText(old.description,{exact:true}).waitFor();
    await fill();hold();
    await p.locator('#cmdSaveBtn').tap();
    for(let i=0;i<150&&!writes.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(writes.length,1);
    await p.evaluate(()=>{loadBotCommands();});
    await wait();
    assert.equal(reads.length,0);
    await open(22,[current]);
    await p.getByText(current.description,{exact:true}).waitFor();
    await p.evaluate(()=>openBotCommands('11'));
    await wait();
    assert.equal(reads.length,0);
    assert.equal(await controls().isDisabled(),true);
    await p.evaluate(()=>{openCmdModal();clearBotCommands();});
    assert.equal(writes.length,1);
    release();
    await p.waitForFunction(()=>_cmdWrites.size===0);
    await p.evaluate(()=>{loadBotCommands();});
    const fresh=await next();
    assert.equal(fresh.route,'/api/miniapp/bot/11/commands');
    await fresh.reply({commands:[old,cmd('new_command','Synthetic draft')]});
    await p.getByText('Synthetic draft',{exact:true}).waitFor();
    assert.equal(await controls().isDisabled(),false);
  });
  test(width+' commands: proof exchange cannot read or write a bot with an admitted prior menu write',async t=>{
    const {p,open,next,fill,reads,writes,hold,release,rotate,wait,controls,auths}=await fixture(t,width);
    await open(11,[old]);
    await p.getByText(old.description,{exact:true}).waitFor();
    await fill();hold();
    await p.locator('#cmdSaveBtn').tap();
    for(let i=0;i<150&&!writes.length;i++)await new Promise(r=>setTimeout(r,10));
    assert.equal(writes.length,1);
    const before=auths();
    await rotate();
    await p.evaluate(()=>_reAuth());
    assert.equal(auths(),before+1);
    // A different bot can still be read and offers its own controls.
    await open(22,[current]);
    await p.getByText(current.description,{exact:true}).waitFor();
    assert.equal(await controls().isDisabled(),false);
    await p.evaluate(()=>openBotCommands('11'));
    await wait();
    assert.equal(reads.length,0);
    assert.equal(await controls().isDisabled(),true);
    const message=await p.locator('#cmdList').innerText();
    assert.match(message,/Список временно недоступен/);
    assert.doesNotMatch(message,/private_old|Synthetic private menu|Current menu|Запись выполняется/);
    await p.evaluate(()=>{openCmdModal();saveCmd();clearBotCommands();});
    assert.equal(writes.length,1);
    release();
    await p.waitForFunction(()=>_cmdWrites.size===0);
    await p.evaluate(()=>{loadBotCommands();});
    const fresh=await next();
    assert.equal(fresh.route,'/api/miniapp/bot/11/commands');
    await fresh.reply({commands:[current]});
    await p.getByText(current.description,{exact:true}).waitFor();
    assert.equal(await controls().isDisabled(),false);
    assert.deepEqual(writes,[{route:'/api/miniapp/bot/11/commands',body:{commands:[old,cmd('new_command','Synthetic draft')]}}]);
  });
  test(width+' commands: successful current deletion sends exact receipt and refreshes',async t=>{
    const {p,open,next,writes}=await fixture(t,width);
    await open(11,[current,old]);
    await p.getByText(current.description,{exact:true}).waitFor();
    await p.evaluate(()=>{window.askConfirm=async()=>true;});
    await p.locator('#cmdList [data-bot-cmd-delete]').last().tap();
    const reload=await next();
    assert.deepEqual(writes,[{route:'/api/miniapp/bot/11/commands',body:{commands:[current]}}]);
    await reload.reply({commands:[current]});
    await p.getByText(current.description,{exact:true}).waitFor();
    assert.doesNotMatch(await p.locator('#cmdList').innerText(),/private_old/);
  });
  test(width+' commands: same-proof renewal and confirmed exact current add remain usable',async t=>{
    const {p,open,next,fill,writes}=await fixture(t,width);
    const r=await open(11);
    await r.reply({error:'expired'},401);
    const renewed=await next();
    await renewed.reply({commands:[current]});
    await p.getByText(current.description,{exact:true}).waitFor();
    await fill();
    await p.locator('#cmdSaveBtn').tap();
    const reload=await next();
    assert.deepEqual(writes,[{route:'/api/miniapp/bot/11/commands',body:{commands:[current,cmd('new_command','Synthetic draft')]}}]);
    await reload.reply({commands:[current,cmd('new_command','Synthetic draft')]});
    await p.getByText('Synthetic draft',{exact:true}).waitFor();
  });
}
