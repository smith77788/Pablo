// Full/lazy Mini App through the public MCP template's copy button. Synthetic
// clipboard only: no real clipboard contents, keys, sessions or network calls.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';
import {serveSyntheticMiniApp} from './_synthetic_miniapp.mjs';

const root=fs.mkdtempSync(path.join(os.tmpdir(),'clipboard-private-'));
const source=process.env.CLIPBOARD_SOURCE||'mini_app';
let browser;
try{
  browser=await(await chromiumOf()).launch(LAUNCH);
  for(const mode of ['full','lazy']){
    const output=path.join(root,mode);
    execFileSync(process.env.PYTHON||'python',['-c',
      'from services.miniapp_lazy import build_dir; import sys; build_dir(sys.argv[1],sys.argv[2],lazy=sys.argv[3]=="lazy")',source,output,mode]);
    for(const width of [320,390]){
      const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true});
      const errors=[],writes=[];
      page.on('pageerror',e=>errors.push(e.message));
      const url=await serveSyntheticMiniApp(page,output,(u,req)=>{
        if(u.pathname.endsWith('/auth'))return {token:'fixture',user_id:1};
        // Existing boot receipts are stubbed separately from user actions.
        if(req.method()!=='GET'&&!['/api/miniapp/url_ticket','/api/miniapp/organism/pending_open'].includes(u.pathname))writes.push(u.pathname);
        if(u.pathname.endsWith('/agent-bridge/config'))return {
          endpoint:'https://infragram.up.railway.app/mcp',protocol_version:'2025-06-18'};
        return {ok:true,items:[],total:0};
      });
      await page.addInitScript(()=>{
        if(window.top!==window.self)return;
        window.__lzNoIdle=true;
        const noop=()=>{}, btn=new Proxy({}, {get:()=>noop});
        const wa={initData:'fixture',initDataUnsafe:{user:{id:1,first_name:'Fixture'}},themeParams:{},colorScheme:'dark',platform:'android',version:'8.0',MainButton:btn,BackButton:btn,HapticFeedback:btn};
        Object.defineProperty(window,'Telegram',{get:()=>({WebApp:new Proxy(wa,{get:(t,k)=>k in t?t[k]:noop})})});
        localStorage.setItem('infragram_session_token','fixture');
      });
      await page.goto(url);
      await page.waitForFunction(()=>window.__appBooted===true);
      await page.evaluate(()=>openAgentBridge());
      const button=page.getByRole('button',{name:'Скопировать шаблон MCP JSON'});
      await button.waitFor();
      await page.evaluate(()=>{
        window.clipProbe={mode:'throw',fields:[],writes:[]};
        const p=window.clipProbe;
        Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{throw Error('fixture denied')}}});
        const select=HTMLTextAreaElement.prototype.select;
        HTMLTextAreaElement.prototype.select=function(){
          p.fields.push(this);
          if(p.mode==='select')throw Error('fixture selection denied');
          return select.call(this);
        };
        document.execCommand=cmd=>{
          assertCopy(cmd);
          if(p.mode==='throw')throw Error('fixture exec denied');
          if(p.mode==='ok'){p.writes.push(p.fields.at(-1).value);return true;}
          return false;
        };
        function assertCopy(cmd){if(cmd!=='copy')throw Error('unexpected command');}
      });
      for(const [i,kind] of ['throw','select','false','ok'].entries()){
        await page.evaluate(k=>{clipProbe.mode=k;},kind);
        await button.click();
        await page.waitForFunction(n=>clipProbe.fields.length===n,i+1);
        const info=await page.evaluate(()=>({fields:clipProbe.fields.map(x=>({connected:x.isConnected,len:x.value.length})),writes:clipProbe.writes.length}));
        assert.deepEqual(info.fields,Array.from({length:i+1},()=>({connected:false,len:0})),JSON.stringify({mode,width,kind,info}));
        assert.equal(info.writes,kind==='ok'?1:0);
      }
      assert.equal(await page.evaluate(()=>JSON.parse(clipProbe.writes[0]).mcpServers.infragram.headers.Authorization),'Bearer ${INFRAGRAM_API_KEY}');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
      assert.deepEqual(writes,[]);
      assert.deepEqual(errors,[]);
      await page.close();
      console.log(JSON.stringify({mode,width,fallbackFailures:3,success:1,retainedFields:0,nonBootWrites:0}));
    }
  }
}finally{
  if(browser)await browser.close();
  fs.rmSync(root,{recursive:true,force:true});
}
