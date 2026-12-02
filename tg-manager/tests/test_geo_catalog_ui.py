"""Exercise the real paginated picker JavaScript with a minimal browser adapter."""
import subprocess
from pathlib import Path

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

})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(["node", "-e", script, str(ROOT / "mini_app/screens/geo_picker.js")], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_creation_always_sends_explicit_catalog_selection():
    html = (ROOT / 'mini_app/index.html').read_text()
    assert 'payload.preset_cities = chosen;' in html
    assert 'payload.geo_selection_explicit = true;' in html
    assert 'gpSelectedCitySlugs().length * perCity > 500' in html
    assert '<script src="screens/geo_picker.js"></script>' in html
