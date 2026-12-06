// Каталог загружается страницами; выбор живёт отдельно от текущей страницы.
const GP_GEO_PICKER = {key:'', sequence:0, selectionRevision:0, cities:[], selected:new Map(), offset:0, total:0, filtered:0, next:null, max:500, loading:false, filters:{}, facetLabels:{}};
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
  GP_GEO_PICKER.selected.clear();
  GP_GEO_PICKER.filters = {};
  GP_GEO_PICKER.facetLabels = {};
  gpUpdateCityCount();
  if (key && key !== '__custom') { gpGeoRenderFilters({}); gpLoadPresetCities(key, 0, true); }
}
function gpGeoRenderFilters(facets) {
  const state = GP_GEO_PICKER;
  const labels = {PPLC:'Столицы',PPLA:'Центры регионов',PPLA2:'Районные центры',PPLA3:'Местные центры (3)',PPLA4:'Местные центры (4)',PPLA5:'Местные центры (5)',PPL:'Населённые пункты',PPLCH:'Исторические столицы',PPLF:'Фермерские поселения',PPLG:'Административные центры',PPLH:'Исторические поселения',PPLL:'Небольшие поселения',PPLQ:'Заброшенные поселения',PPLR:'Религиозные поселения',PPLS:'Группы поселений',PPLW:'Разрушенные поселения',PPLX:'Части населённых пунктов',STLMT:'Поселения'};
  const select = (id,title,items) => {
    const options = [...(items||[])];
    const saved = state.facetLabels[id] || (state.facetLabels[id] = {});
    for (const item of options) saved[String(item.key)] = item.label || item.key;
    const selected = state.filters[id];
    // Нулевой результат не должен молча сбрасывать выбранную страну или регион.
    if (selected && !options.some(item=>String(item.key)===selected)) options.unshift({key:selected,label:saved[selected]||selected,count:0});
    return `<label style="display:block;min-width:0;font-size:12px">${esc(title)}<select class="inp" id="gpFilter_${esc(id)}" style="width:100%;min-width:0"><option value="">Все</option>${options.map(item=>`<option value="${esc(item.key)}" ${esc(selected===String(item.key)?'selected':'')}>${esc(id==='admin_level' ? labels[item.key]||'Другие типы поселений' : item.label||item.key)} (${esc(Number(item.count)||0)})</option>`).join('')}</select></label>`;
  };
  // select() собирает разметку; динамические подписи и значения экранированы выше.
  const filtersHtml = `<label style="font-size:12px">Поиск по названию<input id="gpFilter_q" class="inp" maxlength="100" placeholder="Город или районный центр" value="${esc(state.filters.q||'')}" onkeydown="if(event.key==='Enter'){event.preventDefault();gpGeoApplyFilters()}"></label><details style="margin-top:8px"><summary>Настройки каталога</summary><div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:8px 0">${select('country_code','Страна',facets.countries)}${select('region','Регион',facets.regions)}${select('admin_level','Тип населённого пункта',facets.admin_levels)}${select('timezone','Часовой пояс',facets.timezones)}<label style="font-size:12px">Население от<input class="inp" id="gpFilter_min_population" type="number" min="0" value="${esc(state.filters.min_population||'')}"></label><label style="font-size:12px">Население до<input class="inp" id="gpFilter_max_population" type="number" min="0" value="${esc(state.filters.max_population||'')}"></label><label style="font-size:12px">Порядок<select class="inp" id="gpFilter_sort"><option value="population">По населению</option><option value="name" ${esc(state.filters.sort==='name'?'selected':'')}>По названию</option></select></label></div></details><button type="button" class="btn-sm" style="margin-top:8px" onclick="gpGeoApplyFilters()">Найти города</button> <button type="button" class="btn-sm" onclick="gpGeoResetFilters()">Сбросить фильтры</button>`;
  document.getElementById('gpGeoFilters').innerHTML = filtersHtml;
}
function gpGeoApplyFilters() {
  const filters = {};
  for (const field of ['q','country_code','region','admin_level','timezone','min_population','max_population','sort']) filters[field] = document.getElementById('gpFilter_'+field)?.value.trim() || '';
  for (const field of ['min_population','max_population']) if (filters[field] && (!Number.isFinite(Number(filters[field])) || Number(filters[field])<0)) { toast('Укажите неотрицательное население'); return; }
  if (filters.min_population && filters.max_population && Number(filters.min_population)>Number(filters.max_population)) { toast('Население «от» должно быть меньше «до»'); return; }
  filters.sort = filters.sort === 'name' ? 'name' : 'population';
  GP_GEO_PICKER.filters = filters;
  gpLoadPresetCities(GP_GEO_PICKER.key,0);
}
function gpGeoResetFilters() { GP_GEO_PICKER.filters={}; gpLoadPresetCities(GP_GEO_PICKER.key,0); }
async function gpLoadPresetCities(key, offset=0, initial=false) {
  const state = GP_GEO_PICKER;
  const sequence = ++state.sequence;
  state.loading=true;
  state.cities=[];
  document.getElementById('gpPresetCities').innerHTML = '<div style="padding:12px">Загрузка городов…</div>';
  document.getElementById('gpGeoPages').innerHTML='';
  const query = new URLSearchParams({cities:key,offset:String(offset),limit:'50',...state.filters,sort:state.filters.sort==='name'?'name':'population'});
  try {
    const data = await api('/api/miniapp/geo_presets?'+query.toString());
    if (sequence!==state.sequence || key!==state.key) return;
    state.loading=false;
    state.cities=data.cities||[]; state.offset=Number(data.offset)||0;
    state.total=Number(data.source_total ?? data.total)||0;
    state.filtered=Number(data.filtered_total ?? data.total)||0;
    state.next=data.next_offset ?? null; state.max=Number(data.max_selection)||500;
    // Сохраняем привычный выбор небольших пресетов; большой каталог требует явного выбора.
    if (initial && state.filtered<=state.cities.length && state.filtered<=gpGeoLimit()) state.cities.forEach(city=>state.selected.set(gpCityKey(city),city));
    gpGeoRenderFilters(data.facets||{});
    gpGeoRenderCities();
  } catch(error) {
    if (sequence!==state.sequence) return;
    state.loading=false; state.cities=[];
    document.getElementById('gpPresetCities').innerHTML='<div style="color:var(--red)">'+esc(errRu(error,'Города не загрузились'))+'</div><button type="button" class="btn-sm" onclick="gpLoadPresetCities(GP_GEO_PICKER.key,0)">Повторить</button>';
    document.getElementById('gpGeoStatus').textContent='Загрузка не завершена. Сохранённый выбор доступен ниже.';
  }
}
function gpGeoRenderCities() {
  const state=GP_GEO_PICKER;
  document.getElementById('gpPresetCities').innerHTML=state.cities.length ? state.cities.map((city,index)=>`<label class="chk-row" style="display:flex;gap:8px;align-items:flex-start;padding:8px 0;border-bottom:1px solid var(--sep)"><input type="checkbox" class="gp-city-cb" value="${esc(gpCityKey(city))}" ${esc(state.selected.has(gpCityKey(city))?'checked':'')} onchange="gpGeoChoose(${esc(index)},this.checked)" style="flex-shrink:0;margin-top:4px"><span>${esc(city.city_native||city.city)}<small style="display:block;color:var(--hint)">${esc([city.region_native||city.region,city.country_native||city.country,city.population ? Number(city.population).toLocaleString('ru-RU')+' чел.' : ''].filter(Boolean).join(' · '))}</small></span></label>`).join('') : '<div style="padding:12px">Города не найдены. Измените фильтры.</div>';
  document.getElementById('gpGeoPages').innerHTML=`<button type="button" class="btn-sm" ${esc(state.offset===0?'disabled':'')} onclick="gpLoadPresetCities(GP_GEO_PICKER.key,Math.max(0,GP_GEO_PICKER.offset-50))">← Назад</button><span style="font-size:12px">${esc(state.filtered ? state.offset+1 : 0)}–${esc(state.offset+state.cities.length)} из ${esc(state.filtered)}</span><button type="button" class="btn-sm" ${esc(state.next===null?'disabled':'')} onclick="gpLoadPresetCities(GP_GEO_PICKER.key,GP_GEO_PICKER.next)">Далее →</button>`;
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
  if(state.loading)return;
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
async function gpGeoSelectCount(button) {
  const s=GP_GEO_PICKER, seq=s.sequence, revision=++s.selectionRevision, value=Number(document.getElementById('gpGeoTake').value);
  if(s.loading||!gpGeoCanStage()||!Number.isInteger(value)||value<1||value>gpGeoLimit())
    return toast('Укажите число городов в пределах лимита');
  button.disabled=true;
  try {
    const q=new URLSearchParams({cities:s.key,...s.filters,take:String(value)});
    const d=await api('/api/miniapp/geo_presets?'+q);
    if(seq!==s.sequence||revision!==s.selectionRevision||!gpGeoCanStage()||value>gpGeoLimit())return;
    if(!Array.isArray(d.cities)||new Set(d.cities.map(gpCityKey)).size!==value)
      return toast('По этим фильтрам меньше '+value+' городов');
    s.selected=new Map(d.cities.map(c=>[gpCityKey(c),c]));
    gpGeoRenderCities();
  } catch(e){if(seq===s.sequence && revision===s.selectionRevision)toast(errRu(e,'Не удалось выбрать города'));}
  finally{button.disabled=false;}
}
function gpClearCities() { GP_GEO_PICKER.selectionRevision++; GP_GEO_PICKER.selected.clear(); gpGeoRenderCities(); }
function gpGeoRemoveSelected(index) { const key=gpSelectedCitySlugs()[index]; GP_GEO_PICKER.selectionRevision++; GP_GEO_PICKER.selected.delete(key); gpGeoRenderCities(); }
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
  const status=document.getElementById('gpGeoStatus'); if(status) status.textContent=`В каталоге: ${state.total}. По фильтрам: ${esc(state.filtered)}. Выбрано: ${state.selected.size} / ${gpGeoLimit()}. Выбор сохраняется между страницами.`;
  const selected=document.getElementById('gpGeoSelected'); if(selected) selected.innerHTML=[...state.selected.values()].slice(0,100).map((city,index)=>`<button type="button" class="btn-sm" style="max-width:100%;white-space:normal;margin:3px" onclick="gpGeoRemoveSelected(${esc(index)})" aria-label="Убрать ${esc(city.city_native||city.city)}">${esc(city.city_native||city.city)} ×</button>`).join('') || '<div style="padding:8px;color:var(--hint)">Пока ничего не выбрано</div>';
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
