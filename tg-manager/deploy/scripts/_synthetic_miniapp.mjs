// Serve genuine Mini App assets on a synthetic origin; never reach the network.
import fs from 'node:fs';
import path from 'node:path';

export async function stubSyntheticWorker(page) {
  // These probes exercise app screens, not service-worker registration.
  await page.addInitScript(()=>{
    Object.defineProperty(Navigator.prototype,'serviceWorker',{
      configurable:true,value:{register:async()=>({})},
    });
  });
}

export async function serveSyntheticMiniApp(page, source, api) {
  await stubSyntheticWorker(page);
  const base='https://infragram-fixture.invalid';
  const root=path.resolve(source);
  await page.route('**/*', async route=>{
    const url=new URL(route.request().url());
    if(url.origin!==base)return route.abort();
    if(url.pathname.startsWith('/api/')){
      return route.fulfill({json:api(url,route.request())});
    }
    if(url.pathname.endsWith('/telegram-web-app.js'))return route.fulfill({
      contentType:'application/javascript',body:'',
    });
    if(!url.pathname.startsWith('/miniapp/'))return route.fulfill({status:404});
    const f=path.resolve(root,url.pathname.slice('/miniapp/'.length)||'index.html');
    if(!f.startsWith(root+path.sep)||!fs.existsSync(f)||!fs.statSync(f).isFile())
      return route.fulfill({status:404});
    const types={'.html':'text/html','.css':'text/css','.js':'application/javascript'};
    return route.fulfill({path:f,contentType:types[path.extname(f)]});
  });
  return base+'/miniapp/';
}
