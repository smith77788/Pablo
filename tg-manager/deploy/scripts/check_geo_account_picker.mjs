import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {LAUNCH, chromiumOf} from './_chrome.mjs';

const source = readFileSync(new URL('../../mini_app/geo_account_picker.js', import.meta.url), 'utf8');
const browser = await (await chromiumOf()).launch(LAUNCH);
try {
  for (const width of [320, 390, 1280]) {
    const page = await browser.newPage({viewport:{width,height:760}});
    page.setDefaultTimeout(3500);
    await page.route('**/*', route => {
      if (!route.request().url().startsWith('http://geo.test/')) return route.abort();
      if (route.request().url().endsWith('.js')) return route.fulfill({body:source,contentType:'text/javascript'});
      return route.fulfill({contentType:'text/html',body:`
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <input id="q"><div id="rows"></div><div id="note"></div>
        <script type="module">
          import {createGeoAccountPicker} from './geo_account_picker.js';
          const q = document.getElementById('q');
          const rows = document.getElementById('rows');
          const note = document.getElementById('note');
          const a = {id:'9007199254741007',first_name:'East',is_active:true};
          const sets = {
            '': [a, {id:2,first_name:'Paused',is_active:false},
                {id:6,first_name:'Expired',is_active:true,has_session:false}],
            slow: [{id:3,first_name:'Old result',is_active:true}],
            west: [{id:4,first_name:'West',is_active:true}],
            east: [a],
            restricted: [{...a,health_status:'quarantine'}],
          };
          window.picker = createGeoAccountPicker({
            list:rows,currentQuery:()=>q.value,
            load: term=> new Promise((resolve,reject)=>{
              if (term==='error') { reject(new Error('Failed')); return; }
              setTimeout(()=>resolve({accs:sets[term]}),term==='slow'?400:1);
            }),
            statusNote: (_, excluded)=>note.textContent=excluded?'Removed':'',
            showError:()=>rows.textContent='Search failed',
          });
          q.oninput=()=>picker.search(q.value);
          picker.search('');
        </script>
      `});
    });
    await page.goto('http://geo.test/');
    await page.getByRole('checkbox',{name:'East',exact:true}).check();
    assert.equal(await page.getByLabel('Paused · недоступен').isDisabled(),true);
    assert.equal(await page.getByLabel('Expired · недоступен').isDisabled(),true);
    await page.locator('#q').fill('slow');
    await page.locator('#q').fill('west');
    await page.getByLabel('West').check();
    await page.waitForTimeout(500);
    assert.equal(await page.getByText('Old result').count(),0);
    assert.deepEqual(await page.evaluate(()=>picker.ids()),['9007199254741007','4']);
    await page.locator('#q').fill('error');
    await page.getByText('Search failed').waitFor();
    assert.deepEqual(await page.evaluate(()=>picker.ids()),['9007199254741007','4']);
    await page.locator('#q').fill('east');
    assert.equal(await page.getByRole('checkbox',{name:'East',exact:true}).isChecked(),true);
    await page.locator('#q').fill('restricted');
    await page.getByText('Removed').waitFor();
    assert.deepEqual(await page.evaluate(()=>picker.ids()),['4']);
    await page.getByText('Выбрано аккаунтов: 1').click();
    await page.getByRole('button',{name:'Убрать West'}).click();
    assert.deepEqual(await page.evaluate(()=>picker.ids()),[]);
    await page.close();
    console.log(width, 'search preserves exact IDs; ignores stale result; rejects inactive and drops newly restricted selection');
  }
} finally { await browser.close(); }
