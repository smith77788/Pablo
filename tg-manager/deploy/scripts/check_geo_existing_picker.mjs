import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const js = readFileSync(new URL('../../mini_app/geo_existing_picker.js', import.meta.url),'utf8');
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320,390,1280]) {
    const page = await browser.newPage({viewport:{width,height:800},colorScheme:width===390?'light':'dark'});
    page.setDefaultTimeout(3500);
    let requests=[];
    await page.route('**/*', route=>{
      const url=new URL(route.request().url());
      if (url.hostname!=='geo.test') return route.abort();
      if(url.pathname.endsWith('.js'))return route.fulfill({body:js,contentType:'text/javascript'});
      if(url.pathname==='/api/miniapp/global_presence/from_existing') {
        requests.push(route.request().postDataJSON());
        return route.fulfill({json:{ok:true,plan_id:'9007199254741010',targets:2,reused:false}});
      }
      if(url.pathname==='/api/miniapp/global_presence/existing_channels') {
        const query=url.searchParams.get('q'), offset=url.searchParams.get('offset');
        const one={managed_id:'9007199254741007',channel_id:'978',title:'Harbor',username:'harbor_news'};
        const two={managed_id:'9007199254741008',channel_id:'979',title:'Weather',username:'weather_daily'};
        const three={managed_id:'9007199254741009',channel_id:'980',title:'Metro',username:'metro_news'};
        const four={managed_id:'9007199254741011',channel_id:'981',title:'Valley',username:'valley_news'};
        const reply=body=>route.fulfill({json:body});
        if(query==='all') return reply({channels:[one,two,three,four],page:{has_more:false}});
        if(query==='stale') return new Promise(resolve=>setTimeout(()=>resolve(reply({channels:[{...one,title:'Wrong response'}]})),700));
        if(query==='later'||offset==='40') return reply({channels:[two],page:{has_more:false}});
        return reply({channels:[one],page:{has_more:true}});
      }
      assert.equal(url.pathname,'/');
      return route.fulfill({contentType:'text/html',body:`
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <style>body{font:14px system-ui;--bg:#fff;--bg2:#eef2f8;--text:#162436;--accent:#1b61b1;--border-input:#a3b2c1;background:var(--bg);color:var(--text)}@media(prefers-color-scheme:dark){body{--bg:#16202e;--bg2:#253144;--text:#f0f4ff;--accent:#8cbdfc;--border-input:#586c84}}</style>
        <div class="mbg show" id="mod"><div id="host"></div></div>
        <script type="module">
          import {mountGeoExistingPicker,geoExistingScope} from '/geo.js';
          const pick=new Map([['one',{city_native:'Harbor City',country:'One'}],['two',{city_native:'Hill Town',country:'Two'}]]);
          const scope=geoExistingScope('fixture','',pick);
          window.current=scope;
          window.custom=geoExistingScope('__custom','"Old, Town", US\\n\\n, ignore\\nNew City, UA',new Map());
          window.twins=geoExistingScope('__custom','Central, Ukraine, UA, East\\nCentral, Canada, CA, West',new Map());
          mountGeoExistingPicker(document.getElementById('host'),{
            scope,readScope:()=>window.current,
            api:(p,x)=>fetch(p,x).then(r=>r.json()),
            confirm:async()=>window.approve!==false,showError:e=>e.message,
            onSaved:id=>{window.receipt=id},
          });
        </script>`
      });
    });
    await page.goto('http://geo.test/');
    await page.getByRole('checkbox',{name:'Harbor · @harbor_news'}).waitFor();
    const toggle=page.getByRole('checkbox',{name:'Harbor · @harbor_news'});
    await toggle.check();
    await page.getByRole('button',{name:'Дальше →'}).click();
    await page.getByRole('button',{name:'Взять с этой страницы'}).click();
    assert.equal(await page.getByRole('button',{name:'Сохранить гео-сеть'}).isVisible(),false);
    const search=page.getByRole('textbox',{name:'Поиск каналов'});
    await search.fill('stale');
    await page.waitForTimeout(300);
    await search.fill('later');
    await page.waitForTimeout(800);
    assert.equal(await page.getByText('Wrong response').count(),0);
    assert.equal(await page.getByRole('checkbox',{name:'Weather · @weather_daily'}).isChecked(),true);
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    assert.equal(await page.getByRole('textbox',{name:'Поиск каналов'}).isVisible(),false);
    assert.equal(await page.getByRole('button',{name:'Сохранить гео-сеть'}).isEnabled(),true);
    await page.getByRole('button',{name:'К выбору каналов'}).click();
    assert.equal(await page.getByRole('checkbox',{name:'Weather · @weather_daily'}).isChecked(),true);
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByRole('button',{name:'Переназначить'}).first().click();
    await page.getByRole('combobox',{name:'Новый город для канала'}).selectOption('two');
    await page.getByRole('button',{name:'Подтвердить замену'}).click();
    const pairs=page.getByLabel('Пары городов и каналов');
    assert.match(await pairs.innerText(),/Harbor City .*One\s+Weather.*Hill Town .*Two\s+Harbor/s);
    const custom=await page.evaluate(()=>window.custom.cities.map(c=>[c.label,c.ref.city_index]));
    assert.deepEqual(custom,[['Old, Town',0],['New City',1]]);
    const twins=await page.evaluate(()=>window.twins.cities.map(c=>[c.label,c.detail,c.ref.city_index]));
    assert.deepEqual(twins,[
      ['Central','Ukraine, UA, East · строка 1',0],
      ['Central','Canada, CA, West · строка 2',1],
    ]);
    assert.equal(await page.getByRole('textbox',{name:'Название плана'}).getAttribute('maxlength'),'120');
    await page.evaluate(()=>{window.approve=false});
    await page.getByRole('button',{name:'Сохранить гео-сеть'}).click();
    assert.deepEqual(requests,[]);
    await page.evaluate(()=>{window.approve=true});
    await page.getByRole('button',{name:'Сохранить гео-сеть'}).click();
    await page.waitForFunction(()=>window.receipt==='9007199254741010');
    assert.equal(requests.length,1);
    assert.deepEqual(requests[0].assignments,[
      {city_id:'one',managed_id:'9007199254741008'},
      {city_id:'two',managed_id:'9007199254741007'},
    ]);
    await page.evaluate(()=>document.getElementById('mod').classList.remove('show'));
    await page.getByRole('button',{name:'Сохранить гео-сеть'}).waitFor({state:'detached'});
    await page.reload();
    const density = page.getByRole('combobox',{name:'Каналов на город'});
    await density.selectOption('2');
    const bulkSearch = page.getByRole('textbox',{name:'Поиск каналов'});
    await bulkSearch.fill('all');
    await page.getByRole('checkbox',{name:'Valley · @valley_news'}).waitFor();
    await page.getByRole('button',{name:'Взять с этой страницы'}).click();
    await density.selectOption('1');
    assert.equal(await density.inputValue(),'2','shrinking cannot silently remove selected channels');
    await page.getByText('Сначала уберите каналы',{exact:false}).waitFor();
    await page.getByRole('button',{name:'Проверить раскладку'}).click();
    await page.getByRole('button',{name:'Сохранить гео-сеть'}).click();
    await page.waitForFunction(()=>window.receipt==='9007199254741010');
    assert.equal(requests.length,2);
    assert.deepEqual(requests[1].assignments,[
      {city_id:'one',managed_id:'9007199254741007'}, {city_id:'two',managed_id:'9007199254741008'},
      {city_id:'one',managed_id:'9007199254741009'}, {city_id:'two',managed_id:'9007199254741011'},
    ]);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    console.log(width,'owned-channel selection across pages, stale search ignored, explicit swap and density, no silent removal, cancelled confirmation sends nothing, exact IDs persisted');
    await page.close();
  }
} finally { await browser.close(); }
