// Offline, extracted exact product function: node tg-manager/deploy/scripts/check_channel_scheduled_receipts.mjs [channel_scheduled_preview.js path]
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
const path=process.argv[2] || fileURLToPath(new URL('../../mini_app/screens/channel_scheduled_preview.js',import.meta.url));
const src=readFileSync(path,'utf8');
if(!src.includes('async function loadChScheduled(')) throw Error('Function not found');
async function check(source) {
  const results=[];
  const box={innerHTML:''};
  const scope={token:'fixture',proof:'proof'};
  const view={scope,chId:101,ids:[101],box,modal:{classList:{contains:()=>true}}};
  const row=i=>({id:i+1,channel_id:101,title:'Fixture',slot_at:'2030-01-01T00:00:00Z',text:'Synthetic '+i});
  let receipt;
  let calls=[];
  let retry;
  const make = new Function('document','api','errHtml','errRu','retryCall','num','esc','_cmWhen',
    '_chScheduledView','_editorAuth','_deviceProof','TK', source+'\nreturn loadChScheduled;');
  const load=make({getElementById:()=>box},async (...args)=>{calls.push(args); if(receipt instanceof Error) throw receipt; return receipt;},(message,token)=>'ERR '+message+' '+token,(_,fallback)=>fallback,(fn,...args)=>{retry={fn,args};return 'RETRY';},String,String,String,view,()=>scope,'proof','fixture');
  async function test(name,payload,expected) {
    calls=[]; retry=undefined; box.innerHTML=''; receipt=payload;
    try {
      await load(101,'fixture');
      const actual=box.innerHTML;
      if(calls.length!==1 || calls[0].length!==2 || calls[0][1].editorScope!==scope ||
         !calls[0][1].editorActive() || calls[0][0]!=='/api/miniapp/channels/scheduled_posts?limit=200&channel_ids=101') throw Error('unexpected request');
      if(expected==='error') {
        if(!actual.startsWith('ERR ') || !actual.includes('RETRY') || actual.includes('clearChScheduled') || actual.includes('Пока ничего не стоит.')) throw Error('unexpected render: '+actual.slice(0,150));
        if(retry.fn!=='loadChScheduled' || JSON.stringify(retry.args)!=='[101,"fixture"]') throw Error('bad retry scope');
        receipt={ok:true,items:[],total:0,selection:['101']}; await load(...retry.args);
        if(!box.innerHTML.includes('Пока ничего не стоит.') || calls.length!==2) throw Error('retry failed');
      } else if(expected==='empty') {
        if(!actual.includes('Пока ничего не стоит.') || actual.includes('clearChScheduled') || retry) throw Error('not true empty');
      } else if(expected==='partial') {
        if(!actual.includes('Показаны ближайшие 30 из 201') || !actual.includes('Synthetic 0') || actual.includes('Synthetic 30') || actual.includes('clearChScheduled') || !actual.includes('Неполный список') || retry) throw Error('invalid page');
      } else if(expected==='complete') {
        if(!actual.includes('clearChScheduled([101])') || retry) throw Error('missing scoped clear');
      }
      results.push([name,'PASS']);
    }catch(e){results.push([name,'FAIL',String(e.message)]);}
  }
  await test('true-empty',{selection:['101'],ok:true,items:[],total:0},'empty');
  await test('valid-complete',{selection:['101'],ok:true,items:[row(1)],total:1},'complete');
  await test('wrong-channel',{selection:['101'],ok:true,items:[{...row(1),channel_id:102}],total:1},'error');
  await test('duplicate-row',{selection:['101'],ok:true,items:[row(1),row(1)],total:2},'error');
  await test('valid-partial',{selection:['101'],ok:true,items:Array.from({length:200},(_,i)=>row(i)),total:201},'partial');
  await test('contradictory-empty',{selection:['101'],ok:true,items:[],total:1},'error');
  await test('contradictory-short-count',{selection:['101'],ok:true,items:[row(1)],total:0},'error');
  await test('missing-count',{selection:['101'],ok:true,items:[]},'error');
  await test('missing-list',{selection:['101'],ok:true,total:0},'error');
  await test('wrong-list',{selection:['101'],ok:true,total:0,items:{}},'error');
  await test('false-receipt',{selection:['101'],ok:false,total:0,items:[]},'error');
  await test('missing-receipt',{selection:['101'],total:0,items:[]},'error');
  await test('null-receipt',null,'error');
  await test('transport-error',new Error('fixture'),'error');
  await test('legacy-global-empty',{ok:true,items:[],total:0},'error');
  await test('legacy-global-coincident',{ok:true,items:[row(1)],total:1},'error');
  await test('wrong-selection-echo',{ok:true,items:[row(1)],total:1,selection:['102']},'error');
  return results;
}
const result=await check(src);
for(const row of result) console.log(row.join(' '));
process.exitCode=result.some(row=>row[1]!=='PASS')?1:0;
