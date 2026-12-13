import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {LAUNCH,chromiumOf} from './_chrome.mjs';

const temp=fs.mkdtempSync(path.join(os.tmpdir(),'infragram-eva-theme-'));
let browser;
try {
  execFileSync(process.env.PYTHON||'python3',['-c',[
    'from services.miniapp_lazy import build_dir',
    'from services import miniapp_assets as assets',
    'from pathlib import Path',
    'import sys',
    'out=Path(sys.argv[1])',
    'build_dir("mini_app", str(out), lazy=sys.argv[2] != "full")',
    'p=out/"index.html"',
    'src=p.read_text(encoding="utf-8")',
    'assert "theme_eva.css" in assets.asset_refs(src)',
    'marker=chr(60)+"style>:root[data-skin=eva]{--fixture-theme-order:later}"+chr(60)+"/style>"',
    'closing=src.index("</template>",src.index("evaThemeTemplate"))+len("</template>")',
    'src=src[:closing]+marker+src[closing:]',
    'css=out/"theme_eva.css"',
    'css.write_text(css.read_text(encoding="utf-8")+"\\n:root[data-skin=eva]{--fixture-theme-order:theme}",encoding="utf-8")',
    'p.write_text(assets.stamp_versions(src,{"theme_eva.css":"testf17"}),encoding="utf-8")',
  ].join('\n'),temp,process.argv.includes('--full')?'full':'lazy']);
  browser=await (await chromiumOf()).launch(LAUNCH);
  for (const [width,color,startEva] of [[320,'light',false],[390,'dark',false],[390,'light',true]]) {
    const page=await browser.newPage({viewport:{width,height:820},isMobile:true,serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    const styles=[],fonts=[],writes=[];
    let failNext=false;
    await page.route('**/*',async r=>{
      const req=r.request(),u=new URL(req.url()),p=u.pathname;
      if (u.hostname!=='theme-test.invalid') return r.abort();
      if (p.endsWith('/telegram-web-app.js')) return r.fulfill({contentType:'application/javascript',body:''});
      if (p.startsWith('/api/')) {
        if(req.method()!=='GET' && p==='/api/miniapp/settings') writes.push(p);
        return r.fulfill({json:{ok:true,token:'synthetic-session',user_id:1,items:[],rows:[],accounts:[]}});
      }
      if (p.endsWith('/theme_eva.css')) {
        styles.push(u.search);
        if(failNext) { failNext=false; return r.abort(); }
      }
      if (p.endsWith('.woff2')) {
        fonts.push(p);
        const file=path.resolve('mini_app/vendor/fonts',path.basename(p));
        return fs.existsSync(file)?r.fulfill({path:file,contentType:'font/woff2'}):r.abort();
      }
      const asset=path.resolve(temp,p.replace(/^\/miniapp\//,'')||'index.html');
      if (!asset.startsWith(temp+path.sep)||!fs.existsSync(asset)||!fs.statSync(asset).isFile()) return r.fulfill({status:404});
      const types={'.html':'text/html','.js':'application/javascript','.css':'text/css'};
      return r.fulfill({path:asset,contentType:types[path.extname(asset)]});
    });
    await page.addInitScript(({colorScheme,startEva})=>{
      if(window.top!==window.self) return;
      window.__lzNoIdle=true;
      window.fixtureThemeErrors=[];
      window.addEventListener('error',e=>{if(e instanceof ErrorEvent) window.fixtureThemeErrors.push(e.message);});
      if (startEva) localStorage.setItem('infragram_theme','eva');
      const noop=()=>{};
      const wa={initData:'test-proof',initDataUnsafe:{user:{id:1}},colorScheme,themeParams:{},
        platform:'android',version:'8.0',ready:noop,expand:noop,onEvent:noop,offEvent:noop,
        setHeaderColor:noop,setBackgroundColor:noop,setBottomBarColor:noop,
        HapticFeedback:{impactOccurred:noop},BackButton:{show:noop,hide:noop,onClick:noop}};
      Object.defineProperty(window,'Telegram',{get:()=>({WebApp:wa}),set:noop});
    },{colorScheme:color,startEva});
    await page.goto('https://theme-test.invalid/miniapp/');
    await page.waitForFunction(()=>window.__appBooted===true);
    if(startEva){
      await page.waitForFunction(()=>getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()==='#060405');
      assert.equal(await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--fixture-theme-order').trim()),'later','theme must retain its original cascade order');
      assert.deepEqual(styles,['?v=testf17']);
      assert.deepEqual(await page.evaluate(()=>window.fixtureThemeErrors),[]);
      assert.deepEqual(writes,[]);
      console.log(JSON.stringify({width,color,storedEva:true,styleRequests:styles.length}));
      await page.close();
      continue;
    }
    assert.deepEqual(styles,[],'standard startup must not request the optional theme stylesheet');
    assert.deepEqual(fonts,[]);
    await page.evaluate(()=>openSettings());
    const theme=page.locator('#set-theme');
    failNext=true;
    await theme.getByText(/Ева/, {exact:false}).click();
    await page.waitForFunction(()=>document.documentElement.getAttribute('data-skin')==='eva');
    await page.waitForFunction(()=>!document.getElementById('evaThemeStyle'));
    assert.deepEqual(styles,['?v=testf17']);
    assert.equal(await page.evaluate(()=>document.documentElement.getAttribute('data-theme')),'dark');
    await theme.getByText('Авто',{exact:true}).click();
    await theme.getByText(/Ева/, {exact:false}).click();
    await page.waitForFunction(()=>getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()==='#060405');
    assert.equal(await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--fixture-theme-order').trim()),'later','theme must retain its original cascade order');
    assert.deepEqual(styles,['?v=testf17','?v=testf17']);
    await theme.getByText('Авто',{exact:true}).click();
    assert.equal(await page.evaluate(()=>document.documentElement.getAttribute('data-theme')),color);
    assert.equal(await page.evaluate(()=>document.documentElement.hasAttribute('data-skin')),false);
    assert.notEqual(await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()),'#060405');
    await theme.getByText(/Ева/, {exact:false}).click();
    assert.equal(styles.length,2,'same version should be reused after a theme switch');
    assert.equal(await page.evaluate(()=>localStorage.getItem('infragram_theme')),'eva');
    assert.deepEqual(writes,[]);
    assert.deepEqual(await page.evaluate(()=>window.fixtureThemeErrors),[]);
    console.log(JSON.stringify({width,color,standardStyleRequests:0,styledAtOptIn:true}));
    await page.close();
  }
} finally {
  await browser?.close();
  fs.rmSync(temp,{recursive:true,force:true});
}
