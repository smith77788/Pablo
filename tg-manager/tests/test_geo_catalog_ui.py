"""Exercise the real paginated picker JavaScript with a minimal browser adapter."""
import subprocess
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]


def test_picker_selection_pagination_limits_and_races():
    script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const elements=new Map();
const element=id=>{if(!elements.has(id)) elements.set(id,{value:id==='gpPerCity'?'1':'',style:{},innerHTML:'',textContent:''});return elements.get(id)};
let requests=[];
const context={document:{getElementById:element},URLSearchParams,Map,console,esc:s=>String(s).replaceAll('<','&lt;').replaceAll('"','&quot;'),errRu:e=>e.message,toast:()=>{},api:url=>new Promise((resolve,reject)=>requests.push({url,resolve,reject}))};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const run=code=>vm.runInContext(code,context);
const response=(start,total=100)=>({cities:Array.from({length:50},(_,i)=>({city_id:'gn:'+(start+i),city:'City '+(start+i)})),source_total:100000,filtered_total:total,offset:start,next_offset:start===0?50:null,facets:{},max_selection:500});
(async()=>{
run("GP_GEO_PICKER.key='ru'");
let p=run("gpLoadPresetCities('ru',0,true)");
assert(!requests[0].url.includes('paged='));assert(requests[0].url.includes('offset=0'));requests.shift().resolve(response(0));await p;
assert.equal(run('gpSelectedCitySlugs().length'),0,'large catalog must not auto select');
run('gpGeoChoose(0,true)');assert.equal(run('gpSelectedCitySlugs()[0]'),'gn:0');
p=run("gpLoadPresetCities('ru',50)");requests.shift().resolve(response(50));await p;
run('gpGeoChoose(0,true)');assert.equal(run('gpSelectedCitySlugs().length'),2,'selection survives pages');
element('gpPerCity').value='50';run('gpToggleAllCities()');assert.equal(run('gpSelectedCitySlugs().length'),10,'respect total target cap');
run('gpClearCities()');assert.equal(run('gpSelectedCitySlugs().length'),0);
const old=run("gpLoadPresetCities('ru',0)");const oldRequest=requests.shift();
const fresh=run("gpLoadPresetCities('ru',50)");requests.shift().resolve(response(50));await fresh;
oldRequest.resolve(response(0));await old;assert.equal(run('GP_GEO_PICKER.offset'),50,'stale responses ignored');
assert(element('gpPresetCities').innerHTML.includes('gn:50'));
assert(!element('gpPresetCities').innerHTML.includes('gn:0"'));
run(`GP_GEO_PICKER.cities=[{city_id:'gn:9',city_native:'<img src=x onerror=alert(1)>',region:'<svg onload=alert(1)>'}];gpGeoRenderCities()`);
assert(!element('gpPresetCities').innerHTML.includes('<img'));
assert(!element('gpPresetCities').innerHTML.includes('<svg'));
run(`gpGeoRenderFilters({countries:[{key:'\"/><img src=x>',label:'<svg onload=alert(1)>',count:1}]})`);
assert(!element('gpGeoFilters').innerHTML.includes('<img'));
assert(!element('gpGeoFilters').innerHTML.includes('<svg'));

run("GP_GEO_PICKER.filters={country_code:'ru',region:'Moscow',admin_level:'PPLX'};gpGeoRenderFilters({countries:[{key:'ru',label:'Россия',count:5}],regions:[{key:'Moscow',label:'Москва',count:5}],admin_levels:[{key:'PPLX',count:5}]});gpGeoRenderFilters({});");
const filters=element('gpGeoFilters').innerHTML;
assert(filters.includes('value="ru" selected>Россия (0)'));
assert(filters.includes('value="Moscow" selected>Москва (0)'));
assert(filters.includes('value="PPLX" selected>Части населённых пунктов (0)'));
run("GP_GEO_PICKER.filters.sort=''");
p=run("gpLoadPresetCities('ru',0)");assert(requests[0].url.includes('sort=population'));requests.shift().resolve(response(0));await p;
element('gpGeoPreset').value='country_de';run('gpGeoToggle();gpToggleAllCities();gpGeoChoose(0,true)');
assert.equal(run('GP_GEO_PICKER.cities.length'),0);
assert.equal(run('gpSelectedCitySlugs().length'),0,'old country cannot be selected during loading');
requests.shift().resolve(response(50));await new Promise(setImmediate);
assert.equal(run('gpSelectedCitySlugs().length'),0);
element('mo-gp-create').geoDraft={source:false};
element('gpAssetType').value='channel';
element('gpPerCity').value='1';
element('gpGeoTake').value='1';
const bulk=run('gpGeoSelectCount({disabled:false})');
const bulkRequest=requests.shift();
run('gpGeoChoose(0,true)');
bulkRequest.resolve({cities:[{city_id:'gn:777',city:'Other'}]});await bulk;
assert.deepEqual([...run('gpSelectedCitySlugs()')],['gn:50'],'late bulk reply must not replace newer manual choice');
assert(element('gpCreateSummary').textContent.includes('целей: 1'));
element('gpGeoPreset').value='__custom';
element('gpCustomCities').value='Рівне\n  \nЛьвів';
element('gpPerCity').value='3';
run('gpUpdateCityCount()');
assert.equal(element('gpCreateSummary').textContent,'Городов: 2 · на город: 3 · целей: 6');

})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(["node", "-e", script, str(ROOT / "mini_app/screens/geo_picker.js")], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_creation_always_sends_explicit_catalog_selection():
    html = miniapp_source()
    guard = (ROOT / 'mini_app/factory_confirm.js').read_text()
    assert 'cities:()=>gpSelectedCitySlugs()' in html
    assert 'payload.preset_cities = chosen;' in guard
    assert 'payload.geo_selection_explicit = true;' in guard
    assert 'const staged = count > 500;' in guard
    assert '(staged?{staged_channels:true}:{})' in guard
    assert '<script src="screens/geo_picker.js"></script>' in html


def test_wizard_hides_unrelated_steps_preserves_inputs_and_respects_source():
    script = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const elements=new Map();
let active,opens=0;
const modal={scrollTop:200};
const elm=id=>{
  if(!elements.has(id)) elements.set(id,{value:'',hidden:false,textContent:'',
    focus(){active=id;},querySelector(){return modal;}});
  return elements.get(id);
};
const context=vm.createContext({
  document:{getElementById:elm}, openGpExistingChannels:()=>{opens++;},
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
const run=program=>vm.runInContext(program,context);
const draft={step:'geo',source:false};
elm('mo-gp-create').geoDraft=draft;
elm('gpPerCity').value='20';
run('gpRenderStep()');
assert.equal(run('gpGeoLimit()'),25,'hidden settings must not expand catalogue limits');
assert.equal(elm('gpGeoFlow').hidden,false);
assert.equal(elm('gpNewFlow').hidden,true);
assert.equal(elm('gpStepConfirm').hidden,true);
run('gpNextStep()');
assert.equal(draft.step,'geo');
assert.match(elm('gpCreateErr').textContent,/Выберите каталог/);
assert.equal(active,'gpGeoPreset');
elm('gpGeoPreset').value='__custom';
run('gpNextStep()');
assert.match(elm('gpCreateErr').textContent,/Введите хотя бы один город/);
elm('gpCustomCities').value='Львів';
run('gpNextStep()');
assert.equal(draft.step,'settings');
assert.match(elm('gpStepTitle').textContent,/2 из 2/);
assert.equal(active,'gpStepTitle');
assert.equal(modal.scrollTop,0);
assert.equal(elm('gpGeoFlow').hidden,true);
assert.equal(elm('gpStepConfirm').hidden,false);
elm('gpNamePattern').value='Новости';
run('gpPreviousStep();gpNextStep()');
assert.equal(elm('gpNamePattern').value,'Новости');
assert.equal(elm('gpCustomCities').value,'Львів');
run('gpPreviousStep()');
draft.source=true;
run('gpNextStep()');
assert.equal(draft.step,'assign');
assert.equal(elm('gpExistingFlow').hidden,false);
assert.equal(elm('gpStepConfirm').hidden,true);
assert.equal(opens,1);
run('gpPreviousStep()');
draft.source=2;
run('gpNextStep()');
assert.match(elm('gpStepTitle').textContent,/2 из 3/);
run("gpGoStep('settings')");
assert.match(elm('gpStepTitle').textContent,/3 из 3/);
run('gpPreviousStep()');
assert.equal(draft.step,'assign');
assert.equal(opens,2);
'''
    result = subprocess.run(["node", "-e", script, str(ROOT / "mini_app/screens/geo_picker.js")], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
