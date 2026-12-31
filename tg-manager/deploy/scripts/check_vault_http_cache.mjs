// Local signed fixture only. Let Chromium's real HTTP cache make the decision.
import assert from 'node:assert/strict';
import {LAUNCH, chromiumOf} from './_chrome.mjs';
const [origin,token,other,revokedCode]=process.argv.slice(2);
const revokedStatus=Number(revokedCode);
assert.ok(new URL(origin).hostname==='127.0.0.1');
const browser=await (await chromiumOf()).launch(LAUNCH);
try{
  for(const width of [320,390]){
    const ctx=await browser.newContext({viewport:{width,height:820},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    const page=await ctx.newPage();
    await page.goto(origin+'/fixture-page');
    const evidence=await page.evaluate(async({token,other,width})=>{
      const path='/api/miniapp/vault/media/501/'+width+'?owner_id=7100630';
      const get=async(path,bearer)=>{const r=await fetch(path,{headers:{Authorization:'Bearer '+bearer}});return {status:r.status,body:await r.text(),cache:r.headers.get('Cache-Control')};};
      const original=await get(path,token);
      const switched=await get(path,other);
      await fetch('/fixture-revoke',{method:'POST'});
      const revoked=await get(path,token);
      // A cache-bypassing control proves that the route actually denies this revoked token.
      const direct=await get(path+'&control=1',token);
      await fetch('/fixture-clear',{method:'POST'});
      const legacy='/fixture-legacy-media?width='+width;
      const old=await get(legacy,token);
      await fetch('/fixture-revoke',{method:'POST'});
      const cached=await get(legacy,token);
      const fresh=await fetch(legacy,{cache:'no-store',headers:{Authorization:'Bearer '+token}});
      await fetch('/fixture-clear',{method:'POST'});
      return {original,switched,revoked,direct,legacy:{old:old.status,cached:cached.status,fresh:fresh.status}};
    },{token,other,width});
    console.log(width,JSON.stringify(evidence));
    assert.equal(evidence.original.status,200);
    assert.equal(evidence.original.body,'fixture-owner-private-media');
    assert.equal(evidence.direct.status,revokedStatus);
    assert.equal(evidence.switched.status,403,'cache must not return another owner media');
    assert.equal(evidence.revoked.status,revokedStatus,'cache must not bypass session revocation');
    assert.match(evidence.original.cache,/no-store/);
    assert.deepEqual(evidence.legacy,{old:200,cached:200,fresh:401},'new fetch mode must bypass legacy fresh cache');
    await ctx.close();
  }
} finally {await browser.close();}
