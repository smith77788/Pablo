// Production lazy bundle with offline synthetic app data; no Telegram or live APIs.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test,before,after} from 'node:test';
import {fileURLToPath} from 'node:url';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const root=fileURLToPath(new URL('../../',import.meta.url));
const checks=['s-accdetail','s-contactedit','s-stars','mo-starsexp'];
const cells={}; let temp,browser;
before(async()=>{
  temp=fs.mkdtempSync(path.join(os.tmpdir(),'lazy-markup-'));
  const out=execFileSync(process.env.PYTHON||'python3',['-c',`
import gzip,json,pathlib,sys
from services import miniapp_lazy as lz, miniapp_minify as mm
source,out=sys.argv[1:3]
boot=lz.read_boot(source)
gzip_size=lambda x:len(gzip.compress(x.encode(),6,mtime=0))
assets=sum(gzip_size(mm.safe(fn,(pathlib.Path(source)/rel).read_text(),rel)) for rel,fn in (("telegram-web-app.js",mm.strip_js),("ui_kit.css",mm.strip_css)))
result={}
loader=lz._LOADER_SRC
base_source=pathlib.Path(out)/"base-source"
base_source.mkdir()
for entry in pathlib.Path(source).iterdir():
 if entry.name!="index.html":
  (base_source/entry.name).symlink_to(entry,target_is_directory=entry.is_dir())
index=(pathlib.Path(source)/"index.html").read_text()
start=index.index("function _a11yTapRole(root) {")
end=index.index("function _a11yTapRolePresent(root) {",start)+len("function _a11yTapRolePresent(root) {")
index=index[:start]+"function _a11yTapRole(root) {"+index[end:]
index=chr(10).join(line for line in index.splitlines() if "document.addEventListener('lz:fill', function(e){ _a11yTapRole(e.target); });" not in line)
(base_source/"index.html").write_text(index)
for name in ("before","after"):
 lz._LOADER_SRC=chr(10).join(line for line in loader.splitlines() if "if (!TOK.meta &&" not in line) if name=="before" else loader
 sp=lz.build_dir(str(base_source) if name=="before" else source,out+"/"+name,boot=boot)
 result[name]={"cold":gzip_size(sp.html)+assets,"deferred":sp.deferred,
  "bytes":{c.url:gzip_size(c.body) for c in sp.chunks+sp.markup}}
print(json.dumps(result))
`,
  path.join(root,'mini_app'),temp],{cwd:root});
  Object.assign(cells,JSON.parse(out.toString()));
  browser=await (await chromiumOf()).launch(LAUNCH);
});
after(async()=>{
  await browser?.close();
  if(temp) fs.rmSync(temp,{recursive:true,force:true});
});
async function open(t,variant,width,dark) {
  const p=await browser.newPage({viewport:{width,height:800},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  t.after(()=>p.close());
  p.setDefaultTimeout(7000);
  // Both variants render an update timestamp. Keep it identical without
  // freezing animation frames or the timers used by the lazy loader.
  await p.clock.setFixedTime(new Date("2026-12-11T08:00:00Z"));
  const chunks=[],errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if (u.pathname.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
    if(u.hostname!=='fixture.invalid') return r.abort();
    if(u.pathname==='/api/miniapp/auth') return r.fulfill({json:{token:'offline-fixture'}});
    if(u.pathname.startsWith('/api/')) return r.fulfill({json:{ok:true,items:[],rows:[],stats:{},bots:[],accounts:[],recent_activity:[],suggestions:[]}});
    if(u.pathname.includes('/lazy/')) chunks.push(u.pathname);
    const dir=path.join(temp,variant);
    const file=path.resolve(dir,u.pathname.replace(/^\/miniapp\//,'')||'index.html');
    if (!file.startsWith(dir+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()) return r.fulfill({status:404});
    return r.fulfill({path:file});
  });
  await p.addInitScript(dark=>{
    if(window.top!==window.self) return;
    window.__lzNoIdle=true;
    const noop=()=>{};
    const wa={initData:'offline',initDataUnsafe:{user:{id:1,first_name:'Тест'}},
      colorScheme:dark?'dark':'light',themeParams:{},platform:dark?'android':'ios',version:'8.0', isVersionAtLeast:()=>true,
      ready:noop,expand:noop,onEvent:noop,offEvent:noop,setHeaderColor:noop,setBackgroundColor:noop,
      HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
    Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
  },dark);
  await p.goto('https://fixture.invalid/miniapp/');
  await p.waitForFunction(()=>window.loadSummary?.request > 0 && !window.loadSummary.pending);
  await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  const state=await p.evaluate(ids=>{
    const read=()=>({
      home:document.getElementById('s-home').classList.contains('show'),
      body:document.getElementById('s-home').textContent.replace(/\s+/g,' ').trim(),
      shells:ids.map(id=> {
        const root=document.querySelector('#'+id);
        return [id,root.hasAttribute('data-lz'),root.classList.contains('show')];
      }),
      trace:[...(window.__lzTrace||[])],
    });
    return window.__lzQuiet(read);
  },checks);
  return {p,state,chunks,errors};
}
for(const [width,dark] of [[320,true],[390,false]]) {
  test(width+'px reported cold savings do not trigger extra synchronous boot requests, and forms hydrate unchanged',async t=>{
    const base=await open(t,'before',width,dark);
    const candidate=await open(t,'after',width,dark);
    const delivered=(variant,run)=>cells[variant].cold+run.chunks.reduce((n,url)=>n+(cells[variant].bytes[url.replace(/^\/miniapp\//,'')]||0),0);
    t.diagnostic(JSON.stringify({
      gzipInitial:{before:cells.before.cold,after:cells.after.cold},
      gzipThroughSummary:{before:delivered('before',base),after:delivered('after',candidate)},
      requests:{before:base.chunks.length,after:candidate.chunks.length},
      shells:candidate.state.shells,
    }));
    assert.ok(cells.after.cold-cells.before.cold<256); // This guard measures the small a11y hook, not transferred chunks.

    assert.ok(candidate.state.home);
    assert.equal(candidate.state.body,base.state.body);
    assert.ok(base.state.trace.some(x=>x==='@meta[name="theme-color"]'));
    assert.ok(!candidate.state.trace.some(x=>x.startsWith('@')),candidate.state.trace);
    assert.deepEqual(candidate.state.trace.filter(x=>!x.startsWith('@')),base.state.trace.filter(x=>!x.startsWith('@')));
    assert.ok(candidate.chunks.length < base.chunks.length);
    assert.ok(delivered('after',candidate) < delivered('before',base));
    assert.ok(candidate.state.shells.every(([,deferred,shown])=>deferred&&!shown));
    for (let i=0;i<checks.length;i++) {
      if(!candidate.state.shells[i][1]) continue;
      const id=checks[i];
      const snapshot=page=>page.evaluate(id=>{
        const node=document.getElementById(id);
        const controls=Array.from(node.querySelectorAll('input,select,textarea,button'),el=>[
          el.tagName,el.id,el.type,el.value,el.getAttribute('onclick'),el.getAttribute('aria-label'),
        ]);
        return {count:controls.length,controls,hidden:!node.classList.contains('show'),materialized:!node.hasAttribute('data-lz')};
      },id);
      const actual=await snapshot(candidate.p), expected=await snapshot(base.p);
      assert.ok(actual.materialized);
      assert.deepEqual(actual,expected,id);
    }
    const actualErrors=errors=>errors.filter(x=>!x.includes("Service worker is disabled because the context is sandboxed"));
    assert.deepEqual(actualErrors(candidate.errors),actualErrors(base.errors));
    // After every deferred fragment has materialized, compare keyboard metadata
    // on all static actionable non-native elements, not just the sampled forms.
    const keyboardMap=page=>page.evaluate(async()=>{
      window.__lazyLoadAll();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return {
        actions:Array.from(document.querySelectorAll('[onclick]'),el=>[
          el.tagName,el.id,el.getAttribute('onclick'),el.getAttribute('role'),el.getAttribute('tabindex')
        ]),
        labels:Array.from(document.querySelectorAll('input[placeholder],textarea[placeholder]'),el=>[
          el.id,el.getAttribute('placeholder'),el.getAttribute('aria-label'),el.getAttribute('aria-labelledby'),
        ]),
      };
    });
    assert.deepEqual(await keyboardMap(candidate.p),await keyboardMap(base.p));
  });
}

test('lz:fill synchronously decorates new keyboard controls without hydrating unrelated markup',async t=>{
  const {p,chunks}=await open(t,'after',320,true);
  // A chunk the boot itself asked for can still be in flight here (CI on
  // 498eee6 saw 4 against 3). Measure only what lz:fill adds on top of a
  // settled page, not what the cold start was still finishing.
  // networkidle alone was not enough (6 against 5 on #647): a timer of the
  // boot asked for one more chunk later. Wait until no new chunk arrives for
  // a full second, then measure.
  await p.waitForLoadState('networkidle');
  for(let seen=-1,quiet=0;quiet<10&&seen!==-2;){
    await new Promise(r=>setTimeout(r,100));
    if(chunks.length===seen) quiet++; else {seen=chunks.length;quiet=0;}
  }
  const count=chunks.length;
  await p.evaluate(()=>{
    window.keyboardTaps=0;
    const fixture=document.createElement('section');
    fixture.innerHTML='<span id="fixture-tap" onclick="window.keyboardTaps++">Действие стенда</span>'+
      '<label for="fixture-named">Точная подпись</label><input id="fixture-named" placeholder="Не имя">'+
      '<input id="fixture-placeholder" placeholder="Подпись из подсказки">';
    document.getElementById('s-home').append(fixture);
    fixture.dispatchEvent(new CustomEvent('lz:fill',{bubbles:true}));
    const action=fixture.firstElementChild;
    if(action.getAttribute('role')!=='button'||action.tabIndex!==0) throw Error('not accessible during fill');
    if(fixture.querySelector('#fixture-named').hasAttribute('aria-label')) throw Error('real label replaced');
    if(fixture.querySelector('#fixture-placeholder').getAttribute('aria-label')!=='Подпись из подсказки') throw Error('lost fallback label');
    action.focus();
  });
  await p.keyboard.press('Enter');
  await p.keyboard.press('Space');
  assert.equal(await p.evaluate(()=>window.keyboardTaps),2);
  await new Promise(r=>setTimeout(r,300));
  assert.deepEqual(chunks.slice(count),[]);
});
