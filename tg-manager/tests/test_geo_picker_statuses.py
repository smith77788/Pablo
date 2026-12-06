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


def test_all_selected_cities_can_be_found_and_removed_without_a_request():
    run_picker(r"""(()=>{
  for(let i=1;i<=121;i++) GP_GEO_PICKER.selected.set('gn:'+i,{city_id:'gn:'+i,city:'City '+i});
  gpUpdateCityCount();
  assert.match(el('gpGeoSelected').innerHTML,/Выбранные: 1–16 из 121/);
  gpGeoSelectedMove(7);
  assert.match(el('gpGeoSelected').innerHTML,/113–121 из 121/);
  gpGeoSelectedSearch('City 121');
  assert.match(el('gpGeoSelected').innerHTML,/data-gp-selected-key="gn:121"/);
  assert.doesNotMatch(el('gpGeoSelected').innerHTML,/data-gp-selected-key="gn:120"/);
  gpGeoRemoveSelectedKey('gn:121');
  assert.equal(GP_GEO_PICKER.selected.size,120);
  assert.match(el('gpGeoSelected').innerHTML,/Нет выбранных городов по этому фильтру/);
  assert.equal(requests.length,0);
})()""")


def test_search_enter_only_submits_after_ime_composition():
    run_picker(r"""(()=>{
gpGeoRenderFilters({});
const handler=el('gpGeoFilters').innerHTML.match(/onkeydown="([^"]+)"/)[1];
const key=(extra)=>new Function('event','gpGeoSearchKey',handler)({
  key:'Enter', preventDefault(){prevented++}, ...extra
},gpGeoSearchKey);
let submissions=0,prevented=0;
gpGeoApplyFilters=()=>submissions++;
key({isComposing:true});
key({keyCode:229});
key({repeat:true});
assert.equal(submissions,0);
assert.equal(prevented,0);
key({});
assert.equal(submissions,1);
assert.equal(prevented,1);
})()""")


def test_superseded_success_and_failure_cannot_replace_current_page():
    run_picker(r"""(async()=>{
const earlier=gpLoadPresetCities('world',0,true);
const failed=gpLoadPresetCities('world',50);
const latest=gpLoadPresetCities('world',100);
requests[2].resolve(result(100));
await latest;
requests[1].reject(new Error('old request failed'));
requests[0].resolve(result(0,1));
await Promise.all([earlier,failed]);
assert.equal(GP_GEO_PICKER.offset,100);
assert.equal(GP_GEO_PICKER.failure,null);
assert.equal(GP_GEO_PICKER.loading,false);
assert.equal(GP_GEO_PICKER.selected.size,0);
assert.match(el('gpPresetCities').innerHTML,/City 101/);
})()""")


def test_quick_pick_checks_available_count_and_shows_draft_preview():
    run_picker(r"""(async()=>{
el('mo-gp-create').geoDraft={source:false};
el('gpAssetType').value='channel';
el('gpPerCity').value='4';
Object.assign(GP_GEO_PICKER,{hasPage:true,filtered:8});
GP_GEO_PICKER.selected.set('old',{city_id:'old'});
const input=el('gpGeoTake');
input.value='1000';
gpUpdateCityCount();
assert.equal(String(input.max),'8');
assert.match(el('gpGeoTakeHint').textContent,/1–8/);
await gpGeoSelectCount({});
assert.equal(requests.length,0);
assert.equal(GP_GEO_PICKER.selected.size,1);
input.value='';
gpUpdateCityCount();
assert.equal(String(input.placeholder),'8');
assert.match(el('gpGeoTakeHint').textContent,/8 городов.*32 целей/);
const selection=gpGeoSelectCount({});
assert.equal(new URLSearchParams(requests[0].url.split('?')[1]).get('take'),'8');
requests[0].resolve(result(0,8));
await selection;
assert.equal(GP_GEO_PICKER.selected.size,8);
assert.match(el('gpCreateSummary').textContent,/целей: 32/);
})()""")
