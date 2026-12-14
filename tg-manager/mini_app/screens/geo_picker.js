// Каталог загружается страницами; выбор живёт отдельно от текущей страницы.
const GP_GEO_PICKER = {key:'', sequence:0, selectionRevision:0, cities:[], selected:new Map(), selectedSearch:'', selectedPage:0, offset:0, total:0, filtered:0, next:null, max:500, loading:false, hasPage:false, failure:null, facetData:{}, filters:{}, facetLabels:{}};
function gpCityKey(city) { return String(city.city_id || city.city_slug || city.city || ''); }
function gpSelectedCitySlugs() { return [...GP_GEO_PICKER.selected.keys()]; }
function gpGeoCanStage() {
  return document.getElementById('mo-gp-create')?.geoDraft?.source === false
    && document.getElementById('gpAssetType')?.value === 'channel';
}
function gpGeoLimit() {
  return Math.max(1, Math.floor((gpGeoCanStage() ? 20000 : Math.min(500,GP_GEO_PICKER.max)) /
    (document.getElementById('mo-gp-create')?.geoDraft?.source ? 1 : Math.max(1,Number(document.getElementById('gpPerCity')?.value)||1))));
}
function gpGeoToggle() {
  const key = document.getElementById('gpGeoPreset').value;
  document.getElementById('gpCustomCitiesWrap').style.display = key === '__custom' ? 'block' : 'none';
  document.getElementById('gpPresetCitiesWrap').style.display = key && key !== '__custom' ? 'block' : 'none';
  GP_GEO_PICKER.sequence++;
  GP_GEO_PICKER.key = key;
  GP_GEO_PICKER.cities = [];
  GP_GEO_PICKER.offset = 0; GP_GEO_PICKER.next = null;
  GP_GEO_PICKER.total = 0; GP_GEO_PICKER.filtered = 0; GP_GEO_PICKER.loading = false;
  GP_GEO_PICKER.hasPage=false; GP_GEO_PICKER.failure=null; GP_GEO_PICKER.facetData={};
  GP_GEO_PICKER.selected.clear();
  GP_GEO_PICKER.selectedSearch=''; GP_GEO_PICKER.selectedPage=0;
  GP_GEO_PICKER.filters = {};
  GP_GEO_PICKER.facetLabels = {};
  gpUpdateCityCount();
  if (key && key !== '__custom') { gpGeoRenderFilters({}); gpLoadPresetCities(key, 0, true); }
}
const GP_GEO_FILTER_FIELDS=['q','country_code','region','admin_level','timezone','min_population','max_population','sort'];
function gpGeoReadFilterDraft() {
  return Object.fromEntries(GP_GEO_FILTER_FIELDS.map(field=>[
    field, document.getElementById('gpFilter_'+field)?.value.trim() || '',
  ]));
}
function gpGeoFilterFeedback(text) {
  const notice=document.getElementById('gpGeoFilterFeedback');
  if (notice) notice.textContent=text;
}
function gpGeoFilterDraftChanged() {
  const draft=gpGeoReadFilterDraft();
  const changed=GP_GEO_FILTER_FIELDS.some(key=>(draft[key] || (key==='sort'?'population':''))!==
    (GP_GEO_PICKER.filters[key] || (key==='sort'?'population':'')));
  gpGeoFilterFeedback(changed?'Фильтры ещё не применены. Нажмите «Найти города».':'');
}
function gpGeoCountryChanged() {
  const region=document.getElementById('gpFilter_region');
  if (!region?.value) return gpGeoFilterDraftChanged();
  region.value='';
  gpGeoFilterFeedback('Регион сброшен при смене страны. Нажмите «Найти города».');
}
function gpGeoRenderFilters(facets, preserveDraft=false) {
  const state=GP_GEO_PICKER;
  const host=document.getElementById('gpGeoFilters');
  const settings={...state.filters};
  const active=document.activeElement;
  const focus=preserveDraft && active?.id?.startsWith('gpFilter_') && host.contains?.(active) ? active : null;
  const open=Boolean(document.getElementById('gpGeoFilterDetails')?.open);
  if (preserveDraft) {
    for (const field of GP_GEO_FILTER_FIELDS) {
      const input=document.getElementById('gpFilter_'+field);
      if (input && host.contains?.(input)) settings[field]=input.value;
    }
  }
  const labels = {PPLC:'Столицы',PPLA:'Центры регионов',PPLA2:'Районные центры',PPLA3:'Местные центры (3)',PPLA4:'Местные центры (4)',PPLA5:'Местные центры (5)',PPL:'Населённые пункты',PPLCH:'Исторические столицы',PPLF:'Фермерские поселения',PPLG:'Административные центры',PPLH:'Исторические поселения',PPLL:'Небольшие поселения',PPLQ:'Заброшенные поселения',PPLR:'Религиозные поселения',PPLS:'Группы поселений',PPLW:'Разрушенные поселения',PPLX:'Части населённых пунктов',STLMT:'Поселения'};
  const select = (id,title,items) => {
    const options = [...(items||[])];
    const saved = state.facetLabels[id] || (state.facetLabels[id] = {});
    for (const item of options) saved[String(item.key)] = item.label || item.key;
    const selected = settings[id];
    // Нулевой результат не должен молча сбрасывать выбранную страну или регион.
    if (selected && !options.some(item=>String(item.key)===selected)) options.unshift({key:selected,label:saved[selected]||selected,count:0});
    return `<label style="display:block;min-width:0;font-size:var(--fs-sm)">${esc(title)}<select class="inp" id="gpFilter_${esc(id)}" style="width:100%;min-width:0" onchange="${id==='country_code'?'gpGeoCountryChanged()':'gpGeoFilterDraftChanged()'}"><option value="">Все</option>${options.map(item=>`<option value="${esc(item.key)}" ${esc(selected===String(item.key)?'selected':'')}>${esc(id==='admin_level' ? labels[item.key]||'Другие типы поселений' : item.label||item.key)} (${esc(Number(item.count)||0)})</option>`).join('')}</select></label>`;
  };
  // select() собирает разметку; динамические подписи и значения экранированы выше.
  const filtersHtml = `<label style="font-size:var(--fs-sm)">Поиск по названию<input id="gpFilter_q" class="inp" maxlength="100" placeholder="Город или регион" oninput="gpGeoFilterDraftChanged()" value="${esc(settings.q||'')}" onkeydown="gpGeoSearchKey(event)"></label><details id="gpGeoFilterDetails"${open?' open':''} style="margin-top:8px"><summary>Настройки каталога</summary><div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:8px 0">${select('country_code','Страна',facets.countries)}${select('region','Регион',facets.regions)}${select('admin_level','Тип населённого пункта',facets.admin_levels)}${select('timezone','Часовой пояс',facets.timezones)}<label style="font-size:var(--fs-sm)">Население от<input class="inp" id="gpFilter_min_population" type="number" min="0" max="2000000000" step="1" oninput="gpGeoFilterDraftChanged()" value="${esc(settings.min_population||'')}"></label><label style="font-size:var(--fs-sm)">Население до<input class="inp" id="gpFilter_max_population" type="number" min="0" max="2000000000" step="1" oninput="gpGeoFilterDraftChanged()" value="${esc(settings.max_population||'')}"></label><label style="font-size:var(--fs-sm)">Порядок<select class="inp" id="gpFilter_sort" onchange="gpGeoFilterDraftChanged()"><option value="population">По населению</option><option value="name" ${esc(settings.sort==='name'?'selected':'')}>По названию</option></select></label></div></details><button type="button" class="btn-sm" style="margin-top:8px" onclick="gpGeoApplyFilters()">Найти города</button> <button type="button" class="btn-sm" onclick="gpGeoResetFilters()">Сбросить фильтры</button><div id="gpGeoFilterFeedback" role="status" style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px"></div>`;
  host.innerHTML=filtersHtml;
  if (focus) {
    const field=document.getElementById(focus.id);
    field?.focus?.({preventScroll:true});
    if (field && typeof focus.selectionStart==='number') {
      field.setSelectionRange?.(focus.selectionStart,focus.selectionEnd);
    }
  }
  if (preserveDraft) gpGeoFilterDraftChanged();
}

function gpGeoSearchKey(event) {
  // Enter confirms an IME candidate first, not a search. Some engines report 229 on the final composing key.
  if (event.key!=='Enter' || event.isComposing || event.keyCode===229 || event.repeat) return;
  event.preventDefault();
  gpGeoApplyFilters();
}
function gpGeoApplyFilters() {
  const filters=gpGeoReadFilterDraft();
  for (const field of ['min_population','max_population']) {
    if (filters[field] && (!/^[0-9]+$/.test(filters[field]) || Number(filters[field])>2000000000)) {
      gpGeoFilterFeedback('Население: укажите целое число от 0 до 2 000 000 000.');
      document.getElementById('gpFilter_'+field)?.focus?.();
      return;
    }
  }
  if (filters.min_population && filters.max_population && Number(filters.min_population)>Number(filters.max_population)) {
    gpGeoFilterFeedback('Население «от» не может быть больше «до».');
    return;
  }
  filters.sort = filters.sort === 'name' ? 'name' : 'population';
  GP_GEO_PICKER.filters=filters;
  gpGeoFilterFeedback('');
  return gpLoadPresetCities(GP_GEO_PICKER.key,0);
}
function gpGeoResetFilters() {
  GP_GEO_PICKER.filters={};
  gpGeoRenderFilters(GP_GEO_PICKER.facetData);
  return gpLoadPresetCities(GP_GEO_PICKER.key,0);
}
function gpGeoRetryPage() {
  const {key,failure}=GP_GEO_PICKER;
  if (failure) return gpLoadPresetCities(key,failure.offset,failure.initial);
}
async function gpLoadPresetCities(key, offset=0, initial=false) {
  const state=GP_GEO_PICKER;
  if (!key || key==='__custom' || key!==state.key) return;
  const sequence=++state.sequence;
  state.loading=true;
  state.hasPage=false;
  state.failure=null;
  state.cities=[];
  gpGeoRenderCities();
  const query=new URLSearchParams({cities:key,offset:String(offset),limit:'50',...state.filters,sort:state.filters.sort==='name'?'name':'population'});
  try {
    const data=await api('/api/miniapp/geo_presets?'+query.toString());
    if (sequence!==state.sequence || key!==state.key) return;
    const pageOffset=Number(data?.offset ?? offset);
    const total=Number(data?.source_total ?? data?.total);
    const filtered=Number(data?.filtered_total ?? data?.total);
    const next=data?.next_offset ?? null;
    if (!Array.isArray(data?.cities) || data.cities.some(city=>!city || !gpCityKey(city)) ||
        ![pageOffset,total,filtered].every(value=>Number.isSafeInteger(value) && value>=0) ||
        filtered>total || data.cities.length!==Math.min(50,Math.max(0,filtered-pageOffset)) ||
        (next!==null && (!Number.isSafeInteger(next) || next<=pageOffset || next>=filtered))) {
      throw new Error('Каталог вернул неполный ответ.');
    }
    state.loading=false;
    state.hasPage=true;
    state.cities=data.cities;
    state.offset=pageOffset;
    state.total=total;
    state.filtered=filtered;
    state.next=next;
    state.max=Number(data.max_selection)||500;
    state.facetData=data.facets||{};
    // Сохраняем привычный выбор небольших пресетов; большой каталог требует явного выбора.
    if (initial && state.filtered<=state.cities.length && state.filtered<=gpGeoLimit()) {
      state.cities.forEach(city=>state.selected.set(gpCityKey(city),city));
    }
    gpGeoRenderFilters(state.facetData,true);
    gpGeoRenderCities();
  } catch(error) {
    if (sequence!==state.sequence || key!==state.key) return;
    state.loading=false;
    state.hasPage=false;
    state.cities=[];
    state.failure={offset,initial};
    gpGeoRenderCities();
  }
}
function gpGeoRenderCities() {
  const state=GP_GEO_PICKER;
  const list=document.getElementById('gpPresetCities');
  list.setAttribute?.('aria-busy',String(state.loading));
  const pages=document.getElementById('gpGeoPages');
  const canSelect=state.hasPage && !state.loading && !state.failure && !!state.cities.length;
  for (const button of document.getElementById('gpPresetCitiesWrap')?.querySelectorAll?.(
    'button[onclick="gpToggleAllCities()"],#gpGeoRange button'
  ) || []) button.disabled=!canSelect;
  pages.innerHTML='';
  if (state.loading || state.failure || !state.hasPage) {
    list.innerHTML=state.loading?'<div style="padding:12px">Загрузка городов…</div>'
      :state.failure?'<div style="padding:8px;color:var(--red)">Не удалось показать эту страницу.</div><button type="button" class="btn-sm" onclick="gpGeoRetryPage()">Повторить эту страницу</button>':'';
    gpUpdateCityCount();
    return;
  }
  if (!state.cities.length && state.filtered>0) {
    list.innerHTML='<div style="padding:8px">Страница больше недоступна для этих фильтров.</div><button type="button" class="btn-sm" onclick="gpLoadPresetCities(GP_GEO_PICKER.key,0)">К первой странице</button>';
    gpUpdateCityCount();
    return;
  }
  list.innerHTML=state.cities.length ? state.cities.map((city,index)=>`<label class="chk-row" style="display:flex;gap:8px;align-items:flex-start;padding:8px 0;border-bottom:1px solid var(--sep)"><input type="checkbox" class="gp-city-cb" value="${esc(gpCityKey(city))}" ${esc(state.selected.has(gpCityKey(city))?'checked':'')} onchange="gpGeoChoose(${esc(index)},this.checked)" style="flex-shrink:0;margin-top:4px"><span>${esc(city.city_native||city.city)}<small style="display:block;color:var(--hint)">${esc([city.region_native||city.region,city.country_native||city.country,city.population ? Number(city.population).toLocaleString('ru-RU')+' чел.' : ''].filter(Boolean).join(' · '))}</small></span></label>`).join('') : '<div style="padding:12px">Города не найдены. Измените фильтры.</div>';
  pages.innerHTML=state.filtered===0?'':`<button type="button" class="btn-sm" ${esc(state.offset===0?'disabled':'')} onclick="gpLoadPresetCities(GP_GEO_PICKER.key,Math.max(0,GP_GEO_PICKER.offset-50))">← Назад</button><span style="font-size:var(--fs-sm)">${esc(state.filtered ? state.offset+1 : 0)}–${esc(state.offset+state.cities.length)} из ${esc(state.filtered)}</span><button type="button" class="btn-sm" ${esc(state.next===null?'disabled':'')} onclick="gpLoadPresetCities(GP_GEO_PICKER.key,GP_GEO_PICKER.next)">Далее →</button>`;
  gpUpdateCityCount();
}
function gpGeoChoose(index,checked) {
  if(GP_GEO_PICKER.loading)return;
  GP_GEO_PICKER.selectionRevision++;
  const city=GP_GEO_PICKER.cities[index]; if (!city) return;
  const key=gpCityKey(city);
  if (checked && !GP_GEO_PICKER.selected.has(key) && GP_GEO_PICKER.selected.size>=gpGeoLimit()) toast('Достигнут лимит городов для выбранного числа ресурсов на город');
  else if (checked) GP_GEO_PICKER.selected.set(key,city);
  else GP_GEO_PICKER.selected.delete(key);
  gpGeoRenderCities();
}
function gpToggleAllCities() {
  const state=GP_GEO_PICKER;
  if(state.loading || state.failure || !state.cities.length)return;
  state.selectionRevision++;
  const remove=state.cities.every(city=>state.selected.has(gpCityKey(city)));
  let capped=false;
  for (const city of state.cities) {
    const key=gpCityKey(city);
    if (remove) state.selected.delete(key);
    else if (state.selected.has(key)||state.selected.size<gpGeoLimit()) state.selected.set(key,city);
    else capped=true;
  }
  if(capped) toast('Выбрано до лимита ресурсов. Остальные города можно включить в следующий план');
  gpGeoRenderCities();
}
function gpGeoQuickPickOptions() {
  const state=GP_GEO_PICKER;
  const input=document.getElementById('gpGeoTake');
  const perCity=Number(document.getElementById('gpPerCity')?.value);
  const max=state.hasPage && !state.loading && !state.failure && gpGeoCanStage()
    && Number.isSafeInteger(perCity) && perCity>=1 && perCity<=50
    ? Math.min(gpGeoLimit(),state.filtered) : 0;
  const suggested=Math.min(max,1000);
  const value=input?.validity?.badInput ? NaN : input?.value ? Number(input.value) : suggested;
  return {input,perCity,max,suggested,value,valid:Number.isSafeInteger(value) && value>=1 && value<=max};
}
function gpGeoQuickPickPreview() {
  const {input,perCity,max,suggested,value,valid}=gpGeoQuickPickOptions();
  if (input) {
    input.max=String(Math.max(1,max));
    input.placeholder=suggested ? String(suggested) : '';
  }
  const hint=document.getElementById('gpGeoTakeHint');
  if (hint) hint.textContent=!max ? 'Быстрый выбор недоступен для текущей страницы.'
    : valid ? 'Замена черновика: '+value+' городов · '+(value*perCity)+' целей.'
    : 'Доступный диапазон: 1–'+max+' городов.';
}
async function gpGeoSelectCount(button) {
  const s=GP_GEO_PICKER, seq=s.sequence, {value,valid}=gpGeoQuickPickOptions();
  if(!valid) return toast('Укажите число городов в доступном диапазоне');
  const revision=++s.selectionRevision;
  button.disabled=true;
  try {
    const q=new URLSearchParams({cities:s.key,...s.filters,take:String(value)});
    const d=await api('/api/miniapp/geo_presets?'+q);
    if(seq!==s.sequence||revision!==s.selectionRevision||!gpGeoCanStage()||value>gpGeoLimit())return;
    if(!Array.isArray(d.cities)||new Set(d.cities.map(gpCityKey)).size!==value)
      return toast('По этим фильтрам меньше '+value+' городов');
    s.selected=new Map(d.cities.map(c=>[gpCityKey(c),c]));
    s.selectedSearch=''; s.selectedPage=0;
    gpGeoRenderCities();
  } catch(e){if(seq===s.sequence && revision===s.selectionRevision)toast(errRu(e,'Не удалось выбрать города'));}
  finally{button.disabled=false;}
}
function gpClearCities() {
  const state=GP_GEO_PICKER;
  state.selectionRevision++;
  state.selected.clear();
  state.selectedSearch=''; state.selectedPage=0;
  gpGeoRenderCities();
}
function gpGeoRemoveSelectedKey(key) {
  if (!GP_GEO_PICKER.selected.has(key)) return;
  GP_GEO_PICKER.selectionRevision++;
  GP_GEO_PICKER.selected.delete(key);
  gpGeoRenderCities();
}
function gpGeoSelectedSearch(value) {
  GP_GEO_PICKER.selectedSearch=value.slice(0,100);
  GP_GEO_PICKER.selectedPage=0;
  gpGeoQuickPickPreview();
  gpGeoRenderSelected();
}
function gpGeoSelectedMove(delta) {
  GP_GEO_PICKER.selectedPage+=delta;
  gpGeoQuickPickPreview();
  gpGeoRenderSelected();
}
function gpGeoRenderSelected() {
  const host=document.getElementById('gpGeoSelected');
  if (!host) return;
  const state=GP_GEO_PICKER;
  if (!state.selected.size) {
    host.innerHTML='<div style="padding:8px;color:var(--hint)">Пока ничего не выбрано</div>';
    return;
  }
  const size=16, query=state.selectedSearch.trim().toLowerCase();
  const matches=[...state.selected.entries()].filter(([key,city])=>!query || [
    key,city.city,city.city_native,city.region,city.region_native,city.country,city.country_native,
  ].some(name=>String(name||'').toLowerCase().includes(query)));
  const last=Math.max(0,Math.ceil(matches.length/size)-1);
  state.selectedPage=Math.max(0,Math.min(last,state.selectedPage));
  const start=state.selectedPage*size;
  const slice=matches.slice(start,start+size);
  const results=`<div role="status" style="font-size:var(--fs-sm);color:var(--hint)">${matches.length
      ?'Выбранные: '+(start+1)+'–'+(start+slice.length)+' из '+matches.length
      :'Нет выбранных городов по этому фильтру.'}</div>
    <div>${slice.map(([key,city])=>{
      const label=city.city_native||city.city||key;
      const where=[city.country_native||city.country,city.region_native||city.region].filter(Boolean).join(' · ');
      return `<button type="button" class="btn-sm" style="max-width:100%;white-space:normal;margin:3px;min-height:44px"
        data-gp-selected-key="${esc(key)}" onclick="gpGeoRemoveSelectedKey(this.dataset.gpSelectedKey)"
        aria-label="Убрать ${esc(label)}${where?', '+esc(where):''}">${esc(label)}${where?' · '+esc(where):''} ×</button>`;
    }).join('')}</div>
    ${last?`<div style="display:flex;gap:8px;flex-wrap:wrap">
      <button type="button" class="btn-sm" ${state.selectedPage===0?'disabled':''} onclick="gpGeoSelectedMove(-1)">Предыдущие</button>
      <button type="button" class="btn-sm" ${state.selectedPage===last?'disabled':''} onclick="gpGeoSelectedMove(1)">Следующие</button>
    </div>`:''}`;
  const existing=host.querySelector?.('#gpGeoSelectedResults');
  if (existing) {
    existing.innerHTML=results;
    const input=host.querySelector('#gpGeoSelectedSearch');
    if (input && input.value!==state.selectedSearch) input.value=state.selectedSearch;
  } else {
    host.innerHTML=`<label>Поиск в черновике<input type="search" class="inp" id="gpGeoSelectedSearch" maxlength="100"
      value="${esc(state.selectedSearch)}" oninput="gpGeoSelectedSearch(this.value)"></label>
      <div id="gpGeoSelectedResults">${results}</div>`;
  }
}
function gpUpdateCityCount() {
  const state=GP_GEO_PICKER;
  const range=document.getElementById('gpGeoRange'); if(range)range.hidden=!gpGeoCanStage();
  const summary=document.getElementById('gpCreateSummary');
  const mode=document.getElementById('gpGeoPreset')?.value;
  const perCity=Number(document.getElementById('gpPerCity')?.value);
  const n=mode==='__custom' ? (document.getElementById('gpCustomCities')?.value || '').split(/\r?\n/).filter(line=>line.trim()).length : state.selected.size;
  const mixed=document.getElementById('mo-gp-create')?.geoDraft?.source===2;
  if(summary) summary.textContent=mixed ? 'Смешанный план: сверьте подбор своих и новых каналов.'
    : !n ? 'Города пока не выбраны.'
    : !Number.isInteger(perCity)||perCity<1||perCity>50 ? 'Укажите от 1 до 50 ресурсов на город.'
    : n>gpGeoLimit() ? 'Лимит превышен: уменьшите число городов или ресурсов на город.'
    : 'Городов: '+n+' · на город: '+perCity+' · целей: '+(n*perCity);
  const count=document.getElementById('gpCitiesCount'); if(count) count.textContent=state.selected.size;
  const status=document.getElementById('gpGeoStatus');
  if (status) {
    const selectedText='Выбрано: '+state.selected.size+' / '+gpGeoLimit()+'.';
    status.textContent=state.loading?'Загрузка городов… '+selectedText
      : state.failure?'Каталог не загружен. '+selectedText+' Черновик сохранён.'
      : state.hasPage?`В каталоге: ${state.total}. По фильтрам: ${state.filtered}. ${selectedText}`
      : selectedText;
  }
  gpGeoQuickPickPreview();
  gpGeoRenderSelected();
}

// Draft step is UI state only; save remains owned by the original confirmation guard.
function gpRenderStep() {
  const el=id=>document.getElementById(id);
  const draft=el('mo-gp-create')?.geoDraft;
  if (!draft) return;
  const step=draft.step || 'geo';
  const assign=step==='assign';
  const settings=step==='settings';
  const total=draft.source===2 ? 3 : 2;
  const index=settings && total===3 ? 3 : (assign || settings ? 2 : 1);
  const title=assign ? 'Подбор каналов' : settings ? 'Настройки ресурсов' : 'География';
  el('gpStepTitle').textContent=index+' из '+total+' · '+title;
  el('gpGeoFlow').hidden=step!=='geo';
  el('gpExistingFlow').hidden=!assign;
  el('gpNewFlow').hidden=!settings;
  el('gpStepBack').hidden=step==='geo';
  el('gpStepNext').hidden=step!=='geo';
  el('gpStepNext').textContent=draft.source ? 'К подбору каналов' : 'К настройкам';
  el('gpStepConfirm').hidden=!settings;
  el('gpStepConfirm').textContent=draft.source===2 ? 'Проверить смешанный план' : 'Проверить план';
}
function gpGoStep(step) {
  const root=document.getElementById('mo-gp-create'), draft=root.geoDraft;
  if (!draft || draft.step===step) return;
  draft.step=step;
  document.getElementById('gpCreateErr').textContent='';
  gpRenderStep();
  document.getElementById('gpStepTitle').focus({preventScroll:true});
  root.querySelector('.modal').scrollTop=0;
}
function gpPreviousStep() {
  const draft=document.getElementById('mo-gp-create').geoDraft;
  if (draft) gpGoStep(draft.step==='settings' && draft.source===2 ? 'assign' : 'geo');
}
function gpNextStep() {
  const draft=document.getElementById('mo-gp-create').geoDraft;
  if (!draft || draft.step!=='geo') return;
  const preset=document.getElementById('gpGeoPreset');
  const custom=document.getElementById('gpCustomCities');
  const n=preset.value==='__custom' ? custom.value.split(/\r?\n/).filter(line=>line.trim()).length : gpSelectedCitySlugs().length;
  const error=document.getElementById('gpCreateErr');
  if (!preset.value || !n) {
    error.textContent=GP_GEO_PICKER.loading ? 'Дождитесь загрузки и выберите города.'
      : !preset.value ? 'Выберите каталог или свой список городов.'
      : preset.value==='__custom' ? 'Введите хотя бы один город.' : 'Выберите хотя бы один город из каталога.';
    (preset.value==='__custom' ? custom : preset).focus();
    return;
  }
  if (draft.source) {
    gpGoStep('assign');
    void openGpExistingChannels();
  } else {
    gpGoStep('settings');
  }
}
