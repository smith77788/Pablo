"""Execute the real Geo Picker script against bounded local fixtures."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def run_picker(case):
    source = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const widgets=new Map(),requests=[],focuses=[];
const el=id=>{
 if(!widgets.has(id)) widgets.set(id,{style:{},innerHTML:'',textContent:'',value:'',open:false,selectionStart:2,selectionEnd:5,
   setAttribute(){},focus(){focuses.push(id);},setSelectionRange(a,b){this.restored=[a,b];}});
 return widgets.get(id);
};
el('gpGeoFilters').contains=field=>[...widgets].some(([id,value])=>id.startsWith('gpFilter_') && field===value);
el('gpPerCity').value='1';
const doc={getElementById:el,activeElement:null};
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const result=(offset=0,total=101)=>({
  cities:Array.from({length:Math.max(0,Math.min(50,total-offset))},(_,i)=>({city_id:'gn:'+String(offset+i+1),city:'City '+String(offset+i+1)})),
  offset,source_total:101,filtered_total:total,next_offset:offset+50<total?offset+50:null,facets:{},max_selection:500,
});
const ctx=vm.createContext({document:doc, el, doc, focuses, requests, assert, result, esc, URLSearchParams, Map,
  errRu:e=>e.message, toast:()=>{}, api:url=>new Promise((resolve,reject)=>requests.push({url,resolve,reject})),
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
vm.runInContext("GP_GEO_PICKER.key='world';document.getElementById('gpGeoPreset').value='world';",ctx);
(async()=>await vm.runInContext(process.argv[2],ctx))().catch(e=>{console.error(e);process.exitCode=1;});
"""
    out = subprocess.run(
        ["node", "-e", source, str(ROOT / "mini_app/screens/geo_picker.js"), case],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr


def test_filter_reply_does_not_erase_typing_focus_or_open_details():
    run_picker(r"""(async()=>{
el('gpFilter_q').value='first';
GP_GEO_PICKER.filters={q:'first'};
const p=gpLoadPresetCities('world',0);
el('gpFilter_q').value='text typed while waiting';
el('gpFilter_q').id='gpFilter_q';
doc.activeElement=el('gpFilter_q');
el('gpGeoFilterDetails').open=true;
requests[0].resolve(result(0));
await p;
const html=el('gpGeoFilters').innerHTML;
assert.match(html,/value="text typed while waiting"/);
assert.match(html,/<details[^>]* open/);
assert.equal(JSON.stringify(el('gpFilter_q').restored),'[2,5]');
assert.equal(GP_GEO_PICKER.filters.q,'first','unsubmitted text must not change the result scope');
})()""")


def test_offline_page_retry_keeps_offset_and_is_not_painted_as_empty():
    run_picker(r"""(async()=>{
GP_GEO_PICKER.selected.set('gn:4',{city_id:'gn:4',city:'Draft city'});
const p=gpLoadPresetCities('world',50);
requests.shift().reject(new Error('fixture unavailable'));
await p;
assert.match(el('gpGeoStatus').textContent,/не загружен|не загрузились/i);
gpClearCities();
assert.match(el('gpGeoStatus').textContent,/не загружен|не загрузились/i);
assert.doesNotMatch(el('gpPresetCities').innerHTML,/Города не найдены/);
const retry=gpGeoRetryPage();
assert.equal(new URLSearchParams(requests[0].url.split('?')[1]).get('offset'),'50');
requests.shift().resolve(result(50));
await retry;
assert.match(el('gpGeoPages').innerHTML,/51–100 из 101/);
})()""")


def test_fractional_population_is_not_sent_to_catalogue():
    run_picker(r"""(()=>{
el('gpFilter_min_population').value='3.5';
gpGeoApplyFilters();
assert.equal(requests.length,0);
assert.match(el('gpGeoFilterFeedback').textContent,/целое/);
})()""")


def test_empty_out_of_range_and_invalid_payload_are_distinct():
    run_picker(r"""(async()=>{
let p=gpLoadPresetCities('world',100);
requests.shift().resolve(result(100,80));
await p;
assert.match(el('gpPresetCities').innerHTML,/Страница больше недоступна/);
assert.doesNotMatch(el('gpPresetCities').innerHTML,/Города не найдены/);
p=gpLoadPresetCities('world',0);
requests.shift().resolve(result(0,0));
await p;
assert.match(el('gpPresetCities').innerHTML,/Города не найдены/);
p=gpLoadPresetCities('world',0);
requests.shift().resolve({cities:null,total:0});
await p;
assert.match(el('gpGeoStatus').textContent,/не загружен|не загрузились/i);
})()""")
