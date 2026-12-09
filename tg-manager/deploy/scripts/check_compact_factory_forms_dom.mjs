import {chromiumOf, LAUNCH} from './_chrome.mjs';
import path from 'node:path';
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const root = path.resolve('mini_app');
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH, args: ['--no-sandbox', '--disable-dev-shm-usage']});
try {
const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
let submits=0;
await page.route('**/*',async route=>{
 const u=new URL(route.request().url());
 if(u.host!=='infragram.test')return route.abort();
 if(u.pathname.startsWith('/miniapp')){
  const name = u.pathname.slice('/miniapp/'.length) || 'index.html';
  const file = path.resolve(root, name);
  if (!file.startsWith(root + path.sep)) return route.abort();
  const types = {'.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html'};
  try {return await route.fulfill({body:await readFile(file), contentType:types[path.extname(file)] || 'application/octet-stream'});}catch{return route.abort();}
 }
 if(route.request().method()==='POST')submits++;
 return route.fulfill({json:[]});
});
await page.goto('https://infragram.test/miniapp/');
const facts=await page.evaluate(async()=>{
 const geo=document.querySelector('#mo-gp-create');
 const guard=await import('/miniapp/factory_confirm.js');
 geo.classList.add('show'); geo.geoDraft={source:false};
 document.querySelector('#gpGeoPreset').value='__custom';gpGeoToggle();
 document.querySelector('#gpCustomCities').value='Рівне\n\nЛьвів';
 document.querySelector('#gpNamePattern').value='Канал';
 const per=document.querySelector('#gpPerCity');
 per.value='3';per.dispatchEvent(new Event('input'));
 const compact=document.querySelector('#gpRefName').closest('details').open===false && document.querySelector('#gpAvatarStyle').closest('details').open===false;
 const summary=document.querySelector('#gpCreateSummary').textContent;
 let payload, preview, saves=0;
 const settings={accounts:()=>[1],cities:()=>[],labels:{channel:'Канал'}, save:(_root,spec)=>{saves++;preview=spec.summary;return spec.perform();},request:p=>{payload=p;}};
 // An invalid quantity must not open confirmation.
 per.value='3.5';await guard.submitGeoFactory(geo,settings);
 const invalid=document.querySelector('#gpCreateErr').textContent;
 per.value='3';await guard.submitGeoFactory(geo,settings);
 const btn=document.querySelector('#bfBtn');btn.disabled=false;
 document.querySelector('#bfCount').value='1.5';
 document.querySelector('#bfName').value='Бот';
 document.querySelector('#bfReceipt').factoryReceipt={blocked:()=>false};
 await submitBotFactory();
 return {compact,summary,invalid,saves,payload,preview,botError:document.querySelector('#bfErr').textContent, masked:document.querySelector('#bfToken').type==='password', botDetails:document.querySelector('#bfDesc').closest('details').open===false, channelDetails:document.querySelector('#cfFirstPost').closest('details').open===false};
});
assert(facts.compact && facts.masked && facts.botDetails && facts.channelDetails);
assert.equal(facts.summary,'Городов: 2 · на город: 3 · целей: 6');
assert.match(facts.invalid,/от 1 до 50/);
assert.equal(facts.saves,1);
assert.equal(facts.payload.per_city,3);
assert.match(facts.preview,/Городов: 2/);
assert.match(facts.botError,/от 1 до 10/);
assert.equal(submits,0);
console.log('390×844 touch Chromium: compact panels, masked token, valid Geo draft/summary, rejected invalid Geo + Bot quantities, no production requests');
}finally{await browser.close();}
