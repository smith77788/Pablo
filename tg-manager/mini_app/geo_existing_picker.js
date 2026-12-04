const BASE = '/api/miniapp/global_presence';
const LIMIT = 40;
const MAX = 500;
const cleanups = new WeakMap();
const validId = v => typeof v === 'string' && /^[1-9][0-9]{0,18}$/.test(v);

export function geoExistingScope(preset, custom, selection) {
  if (!preset) return null;
  if (preset !== '__custom') {
    const cities = [...selection].map(([id, c]) => ({
      id, label: [c.city_native || c.city || id, c.region_native || c.region, c.country_native || c.country]
        .filter(Boolean).join(' · '), ref: {city_id: id},
    }));
    return {cities, payload: {geo_preset: preset, preset_cities: cities.map(c => c.id)}};
  }
  const cities = [];
  for (const [line, row] of custom.split(/\r?\n|\r/).entries()) {
    if (!row.trim()) continue;
    const head = row.match(/^(?:"((?:[^"]|"")*)"[ \t]*(?=,|$)|([^",]*)(?=,|$))/);
    if (!head) return null;
    const label = (head[1] == null ? head[2] : head[1].replaceAll('""','"')).trim();
    if (!label) continue;
    // Reject multiline quoted CSV: client and server must never disagree on the physical row.
    if (!/^(?:[^"]|"(?:""|[^"])*")*$/.test(row)) return null;
    const index = cities.length;
    const locality = row.slice(head[0].length).replace(/^,/, '').trim().slice(0, 160);
    const detail = [locality, 'строка ' + (line + 1)].filter(Boolean).join(' · ');
    cities.push({id: String(index), label, detail, ref: {city_index: index}});
  }
  return {cities, payload: {custom_cities: custom}};
}

function el(tag, content = '', attrs = {}) {
  const n = document.createElement(tag);
  n.textContent = content;
  for (const [k,v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}
const button = (label, fn, main) => {
  const b = el('button',label,{type:'button',class:main?'btn btn-p':'btn-sm'});
  b.onclick = fn;
  return b;
};
const caption = channel => [channel.title || 'Без названия', channel.username && '@' + channel.username]
  .filter(Boolean).join(' · ');

export function mountGeoExistingPicker(host, {scope, readScope, api, confirm, onSaved, showError}) {
  const {cities: baseCities,payload} = scope;
  let cities = baseCities;
  const fixed = JSON.stringify(payload);
  const prior = cleanups.get(host);
  if (prior?.fixed === fixed && prior.root.isConnected) {
    prior.root.scrollIntoView({block:'nearest'});
    return;
  }
  prior?.stop();
  const picked = new Map();
  const cityByChannel = new Map();
  let rows = [], offset = 0, hasMore = false, revision = 0, loading = false;
  let editing = null, pending = false, finished = false, timer;
  const root = el('section','',{'aria-label':'Существующие каналы в гео-сети'});
  root.style.cssText='margin:12px 0;display:grid;gap:8px;overflow-wrap:anywhere';
  const title = el('h3','Каналы для гео-сети');
  const desc = el('div','Выберите свои каналы и проверьте пары. Названия, адреса и настройки в Telegram не изменятся.');
  const name = el('input','',{class:'inp',maxlength:'120',placeholder:'Название плана (необязательно)','aria-label':'Название плана'});
  const search = el('input','',{class:'inp',maxlength:'100',placeholder:'Поиск по названию или @','aria-label':'Поиск каналов'});
  const density = el('select','',{class:'inp','aria-label':'Каналов на город'});
  const maxDensity = Math.min(50, Math.floor(MAX / Math.max(1,baseCities.length)));
  for (let n=1;n<=maxDensity;n++) density.append(el('option',String(n),{value:String(n)}));
  const densityLabel = el('label','Каналов на город');
  densityLabel.append(density);
  const info = el('div','',{role:'status','aria-live':'polite'});
  const error = el('div','',{role:'alert'});
  const list = el('div','',{'aria-label':'Каналы на странице'});
  list.style.cssText='max-height:240px;overflow:auto';
  const paging = el('div');
  const back = button('← Назад',()=>load(Math.max(0,offset-LIMIT)));
  const next = button('Дальше →',()=>load(offset+LIMIT));
  const bulk = button('Взять с этой страницы',takePage);
  paging.append(back,' ',next,' ',bulk);
  const pairs = el('div','',{'aria-label':'Пары городов и каналов'});
  pairs.style.cssText='max-height:310px;overflow:auto';
  const chooseCity = el('select','',{class:'inp','aria-label':'Новый город для канала'});
  const swap = button('Подтвердить замену', () => {
    const from = editing, to = chooseCity.value;
    if (!from || !picked.has(from) || from===to || !cities.some(c=>c.id===to)) return;
    const A = picked.get(from), B = picked.get(to);
    setPair(from);
    setPair(to);
    setPair(from, B);
    setPair(to, A);
    editing = null;
    paint();
  });
  const swapBox = el('div');
  swapBox.append(chooseCity,swap);
  function fillCityChoices() {
    chooseCity.replaceChildren(...cities.map(city=>el('option',
      [city.label,city.detail].filter(Boolean).join(' · '),{value:city.id})));
  }
  fillCityChoices();
  density.onchange = () => {
    const number = Number(density.value);
    const slots = Array.from({length:number},(_,i)=>baseCities.map(city=>({
      ...city,
      id:i ? city.id + '\x1f' + i : city.id,
      detail:[city.detail,number>1 ? 'канал ' + (i+1) + ' из ' + number : ''].filter(Boolean).join(' · '),
    }))).flat();
    const nextIds = new Set(slots.map(slot=>slot.id));
    if ([...picked.keys()].some(id=>!nextIds.has(id))) {
      density.value=String(cities.length/baseCities.length);
      error.textContent='Сначала уберите каналы из дополнительных мест. Назначения не изменились.';
      return;
    }
    cities=slots;
    editing=null;
    error.textContent='';
    fillCityChoices();
    paint();
  };
  const submit = button('Сохранить гео-сеть',commit,true);
  root.append(title,desc,name,densityLabel,search,info,error,list,paging,el('h4','Предпросмотр: город → канал'),
              pairs,swapBox,submit);
  if (!cities.length || cities.length > MAX) {
    host.replaceChildren(el('div','Выберите от 1 до 500 городов.',{role:'alert'})); return;
  }
  host.replaceChildren(root);
  const modal = host.closest('.mbg');
  if (modal) {
    const close = new MutationObserver(() => {
      if (!modal.classList.contains('show')) {
        close.disconnect();
        revision++;
        clearTimeout(timer);
        root.remove();
      }
    });
    close.observe(modal,{attributes:true,attributeFilter:['class']});
    cleanups.set(host,{fixed,root,stop:()=>{ close.disconnect(); clearTimeout(timer); revision++; }});
  }
  search.oninput = () => {
    clearTimeout(timer);
    revision++;
    loading = true;
    rows = [];
    paint();
    timer = setTimeout(()=>load(0),250);
  };

  function setPair(city, channel) {
    if (picked.has(city)) cityByChannel.delete(picked.get(city).managed_id);
    if (channel) {
      picked.set(city,channel);
      cityByChannel.set(channel.managed_id,city);
    } else picked.delete(city);
  }

  function add(channel) {
    const free = cities.find(city=>!picked.has(city.id));
    if (!free || cityByChannel.has(channel.managed_id)) return;
    setPair(free.id,channel);
  }

  function takePage() {
    if (loading || pending) return;
    for (const channel of rows) add(channel);
    paint();
  }

  function paint() {
    density.disabled = pending || finished || maxDensity <= 1;
    const inactive = pending || finished;
    search.disabled = name.disabled = inactive;
    const limited = picked.size >= cities.length;
    info.textContent = loading ? 'Загружаю каналы…' : `Сопоставлено: ${picked.size} из ${cities.length}`;
    list.replaceChildren();
    if (!loading && !rows.length) list.append(el('div','Нет доступных каналов по этому запросу.'));
    const panel = document.createDocumentFragment();
    for (const channel of rows) {
      const checked = cityByChannel.has(channel.managed_id);
      const label = el('label');
      label.style.display='block';
      const cb = el('input','',{type:'checkbox'});
      cb.checked=checked;
      cb.disabled=inactive || (!checked && limited);
      cb.onchange=()=>{
        if (cityByChannel.has(channel.managed_id)) setPair(cityByChannel.get(channel.managed_id));
        else add(channel);
        editing=null;
        paint();
      };
      label.append(cb,' ',caption(channel));
      panel.append(label);
    }
    list.append(panel);
    back.disabled=inactive || loading || !offset;
    next.disabled=inactive || loading || !hasMore;
    bulk.disabled=inactive || loading || limited || !rows.some(r=>!cityByChannel.has(r.managed_id));
    const pairRows = document.createDocumentFragment();
    for (const city of cities) {
      const c = picked.get(city.id);
      const item = el('div');
      item.append(el('strong',city.label));
      if (city.detail) item.append(el('div',city.detail,{class:'hint'}));
      item.append(el('div',c ? caption(c) : 'Канал не выбран'));
      if (c) {
        const reassign = button('Переназначить',()=>{
          editing=city.id; chooseCity.value=city.id; swapBox.hidden=false; chooseCity.focus();
        });
        reassign.disabled=inactive;
        const drop = button('Убрать',()=>{ setPair(city.id); editing=null; paint(); });
        drop.disabled=inactive;
        item.append(reassign,' ',drop);
      }
      pairRows.append(item);
    }
    pairs.replaceChildren(pairRows);
    swapBox.hidden = !editing || inactive;
    submit.disabled = inactive || !limited;
  }

  async function load(start) {
    if (pending || finished) return;
    const version = ++revision;
    loading = true;
    rows = [];
    error.textContent = '';
    paint();
    try {
      const result = await api(`${BASE}/existing_channels?${new URLSearchParams({
        q:search.value.trim(),limit:String(LIMIT),offset:String(start),
      })}`);
      if (version !== revision || !root.isConnected) return;
      const seen = new Set();
      rows = (result.channels || []).filter(c=>{
        if (!validId(c.managed_id) || seen.has(c.managed_id)) return false;
        seen.add(c.managed_id);
        return true;
      });
      offset=start;
      hasMore=Boolean(result.page?.has_more);
    } catch(e) {
      if (version !== revision || !root.isConnected) return;
      hasMore = false;
      error.textContent=showError(e,'Не удалось загрузить каналы');
      error.append(' ',button('Повторить',()=>load(start)));
    } finally {
      if (version === revision && root.isConnected) { loading=false; paint(); }
    }
  }

  async function commit() {
    if (pending || finished || picked.size !== cities.length) return;
    const unchanged = () => JSON.stringify(readScope()?.payload) === fixed;
    error.textContent = '';
    if (!unchanged()) { error.textContent='Выбор городов изменился. Откройте подбор каналов заново.'; return; }
    pending = true;
    paint();
    try {
      if (!await confirm(`Сохранить ${picked.size} пар город → канал? Изменений в Telegram не будет.`)) return;
      if (!unchanged() || !root.isConnected) return;
      const label = name.value.trim() || 'Гео-сеть из своих каналов';
      const assignments = cities.map(city=>({...city.ref,managed_id:picked.get(city.id).managed_id}));
      const result = await api(BASE+'/from_existing',{
        method:'POST',body:JSON.stringify({...payload,assignments,name_pattern:label}),
      });
      if (!result?.ok || !/^[1-9][0-9]{0,18}$/.test(String(result.plan_id ?? ''))) {
        throw new Error('Сервер не подтвердил сохранение плана');
      }
      finished = true;
      try { await onSaved(result.plan_id,label); }
      catch {
        if (root.isConnected) {
          error.textContent='План сохранён, но карточка не открылась.';
          error.append(' ',button('Открыть сохранённый план',()=>onSaved(result.plan_id,label)));
        }
      }
    } catch(e) {
      if (root.isConnected) error.textContent=showError(e,'Не удалось сохранить план');
    } finally {
      pending = false;
      if(root.isConnected) paint();
    }
  }
  load(0);
}
