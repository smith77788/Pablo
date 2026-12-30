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

const PICKER_STYLE = `
.gep{--line:var(--border-input,#6b7789);--panel:var(--bg2,#f0f4f8);--canvas:var(--bg,#fff);--ink:var(--text,#182231);--gep-accent:var(--accent,#2e72c8);display:grid;gap:12px;margin:12px 0;border:1px solid var(--line);border-radius:18px;padding:12px;background:var(--canvas);color:var(--ink);overflow-wrap:anywhere}
.gep [hidden]{display:none!important}.gep :focus-visible{outline:2px solid var(--gep-accent);outline-offset:3px}
.gep__head{display:grid;gap:6px}.gep__kicker{font-size:11px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;color:var(--gep-accent)}
.gep__title{margin:0;font-size:clamp(18px,5vw,24px);line-height:1.16;letter-spacing:-.022em}
.gep__desc,.gep__meta{font-size:12px;line-height:1.42;opacity:.84}
.gep__tabs,.gep__paging,.gep__row-actions,.gep__footer{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.gep .btn-sm{appearance:none;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:7px 10px;min-height:36px;color:var(--ink);font-family:inherit;line-height:1.2;font-size:12px;font-weight:650;cursor:pointer}
.gep .btn-sm:disabled{opacity:.55;cursor:default}
.gep__tabs>.btn-sm,.gep__footer>.btn,.gep__footer>.btn-sm{flex:1 1 110px;min-height:44px}
.gep__tabs .btn-sm[aria-current="step"]{background:var(--canvas);color:var(--ink);border:1.5px solid var(--gep-accent);font-weight:750}
.gep__progress{display:block;width:100%;height:6px;accent-color:var(--gep-accent)}
.gep__form,.gep__review{display:grid;gap:9px;min-width:0}.gep__control{display:grid;gap:4px;min-width:0;font-weight:650;font-size:12px}
.gep__control>.inp{font-size:16px;min-height:44px;min-width:0;width:100%;box-sizing:border-box}
.gep__list,.gep__pairs{display:grid;gap:5px;max-height:248px;overflow:auto;overscroll-behavior:contain}
.gep__card,.gep__pair{display:grid;grid-template-columns:24px minmax(0,1fr);gap:8px;align-items:center;padding:8px;border:1px solid var(--line);border-radius:12px;min-height:46px;background:var(--panel);cursor:pointer;box-sizing:border-box}
.gep__card[data-picked="true"]{border-color:var(--gep-accent);box-shadow:inset 3px 0 var(--gep-accent)}
.gep__card input{width:18px;height:18px;accent-color:var(--gep-accent)}
.gep__card strong,.gep__pair strong{font-size:14px;line-height:1.25;display:block}
.gep__pair{grid-template-columns:minmax(0,1fr);align-items:start;gap:4px;cursor:default}
.gep__row-actions .btn-sm,.gep__paging .btn-sm{min-height:40px;white-space:normal}
.gep__empty{padding:10px;border:1px dashed var(--line);border-radius:10px;font-size:13px;line-height:1.45}
.gep__alert:not(:empty){border-inline-start:3px solid var(--red,#c73345);padding:7px 8px;background:var(--panel);font-size:13px}
.gep__footer{padding-top:5px;border-top:1px solid var(--line)}
.gep__compact{font-size:13px;margin:0}
@media (min-width:560px){.gep{padding:16px}.gep__filters{display:grid;grid-template-columns:minmax(0,2fr) minmax(116px,1fr);gap:8px}}
`;

export function mountGeoExistingPicker(host, {scope, readScope, api, confirm, onSaved, showError, onMixedReview, onReviewChanged}) {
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
  let step = 0, reviewPage = 0, version = 0, appearance = 0, interrupted = false;
  const visible = () => !modal || modal.classList.contains('show');
  const edited = () => { version++; onReviewChanged?.(); };

  const mixed = Boolean(onMixedReview);
  const root = el('section','',{'aria-label':'Существующие каналы в гео-сети',class:'gep'});
  const head = el('header','',{class:'gep__head'});
  const title = el('h3','Подбор каналов',{class:'gep__title',tabindex:'-1'});
  const desc = el('div',mixed ? 'Ваши каналы не изменятся. Настройки и запуск действуют только для новых каналов.' : 'Ваши каналы останутся без изменений в Telegram.',{class:'gep__desc'});
  head.append(el('div',mixed ? 'Гео-сеть · свои + новые' : 'Гео-сеть · свои каналы',{class:'gep__kicker'}),title,desc);
  const steps = el('nav','',{class:'gep__tabs','aria-label':'Этапы подбора'});
  function goStep(value) {
    if (pending || finished) return;
    step=value;
    editing=null;
    error.textContent='';
    paint();
    title.focus({preventScroll:true});
  }
  const chooseStep = button('1. Каналы',()=>goStep(0));
  const reviewStep = button('2. Раскладка',()=>goStep(1));
  steps.append(chooseStep,reviewStep);
  const name = el('input','',{class:'inp',maxlength:'120',placeholder:'Название плана (необязательно)','aria-label':'Название плана'});
  const search = el('input','',{class:'inp',maxlength:'100',placeholder:'Поиск по названию или @','aria-label':'Поиск каналов'});
  const density = el('select','',{class:'inp','aria-label':'Каналов на город'});
  const maxDensity = Math.min(50, Math.floor(MAX / Math.max(1,baseCities.length)));
  for (let n=1;n<=maxDensity;n++) density.append(el('option',String(n),{value:String(n)}));
  const densityLabel = el('label','Каналов на город',{class:'gep__control'});
  densityLabel.append(density);
  const named = el('label','Название сети',{class:'gep__control'}); named.append(name);
  const searching = el('label','Поиск',{class:'gep__control'}); searching.append(search);
  const filters = el('div','',{class:'gep__filters'}); filters.append(searching,densityLabel);
  const info = el('div','',{class:'gep__meta',role:'status','aria-live':'polite'});
  const progress = el('progress','',{class:'gep__progress','aria-label':'Заполненность плана'});
  const error = el('div','',{class:'gep__alert',role:'alert'});
  const list = el('div','',{'aria-label':'Каналы на странице',class:'gep__list'});
  const paging = el('div','',{class:'gep__paging'});
  const back = button('← Назад',()=>load(Math.max(0,offset-LIMIT)));
  const next = button('Дальше →',()=>load(offset+LIMIT));
  const bulk = button('Взять с этой страницы',takePage);
  paging.append(back,' ',next,' ',bulk);
  const pairs = el('div','',{'aria-label':'Пары городов и каналов',class:'gep__pairs'});
  const reviewPaging = el('div','',{class:'gep__paging'});
  const reviewPrev = button('Предыдущие города',()=>{reviewPage--;paint();});
  const reviewNext = button('Следующие города',()=>{reviewPage++;paint();});
  const reviewRange = el('span','',{class:'gep__meta'});
  reviewPaging.append(reviewPrev,reviewRange,reviewNext);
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
  const swapBox = el('div','',{class:'gep__row-actions'});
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
      slot:i,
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
    edited();
    reviewPage=0;
    editing=null;
    error.textContent='';
    fillCityChoices();
    paint();
  };
  const submit = button(mixed ? 'К настройкам новых' : 'Сохранить гео-сеть',commit,true);
  const review = button('Проверить раскладку',()=>goStep(1),true);
  const backToChoose = button('К выбору каналов',()=>goStep(0));
  const chooseBody = el('div','',{class:'gep__form'});
  chooseBody.append(filters,list,paging);
  const reviewBody = el('div','',{class:'gep__review'});
  if (!mixed) reviewBody.append(named);
  reviewBody.append(el('h4','Город → канал',{class:'gep__compact'}),pairs,reviewPaging,swapBox);
  const footer = el('div','',{class:'gep__footer'}); footer.append(review,backToChoose,submit);
  root.append(el('style',PICKER_STYLE),head,steps,info,progress,error,chooseBody,reviewBody,footer);
  if (!cities.length || cities.length > MAX) {
    host.replaceChildren(el('div','Выберите от 1 до 500 городов.',{role:'alert'})); return;
  }
  host.replaceChildren(root);
  const modal = host.closest('.mbg');
  if (modal) {
    const close = new MutationObserver(records => {
      const shown = visible();
      // Observe a close followed by reopen in the same turn too.
      const wasClosed = !shown || records.some(r=>!(' '+r.oldValue+' ').includes(' show '));
      if (wasClosed) {
        appearance++;
        revision++;
        clearTimeout(timer);
        interrupted ||= loading;
        loading=false;
      }
      if (shown && interrupted) {
        interrupted=false;
        load(offset);
      }
    });
    close.observe(modal,{attributes:true,attributeFilter:['class'],attributeOldValue:true});
    const stop=()=>{ close.disconnect();clearTimeout(timer);revision++;appearance++;root.remove(); };
    host.disposeGeoPicker=stop;
    cleanups.set(host,{fixed,root,stop});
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
    edited();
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
    search.disabled = name.disabled = chooseStep.disabled = reviewStep.disabled = inactive;
    const limited = picked.size >= cities.length;
    const inReview = step === 1;
    chooseBody.hidden = review.hidden = inReview;
    reviewBody.hidden = backToChoose.hidden = submit.hidden = !inReview;
    (inReview ? reviewStep : chooseStep).setAttribute('aria-current','step');
    (inReview ? chooseStep : reviewStep).removeAttribute('aria-current');
    title.textContent=inReview ? 'Проверьте раскладку' : 'Подберите каналы';
    info.textContent = loading && !inReview ? 'Загружаю каналы…' :
      (mixed ? `Свои: ${picked.size} · новых: ${cities.length-picked.size} · городов: ${baseCities.length}`
        : `Сопоставлено: ${picked.size} из ${cities.length} · городов: ${baseCities.length}`);
    progress.max=cities.length;
    progress.value=picked.size;
    review.disabled=backToChoose.disabled=inactive;
    list.replaceChildren();
    if (!loading && !rows.length) list.append(el('div','Свободных каналов не найдено. Попробуйте другой запрос.',{class:'gep__empty'}));
    const panel = document.createDocumentFragment();
    for (const channel of rows) {
      const checked = cityByChannel.has(channel.managed_id);
      const label = el('label','',{class:'gep__card','data-picked':String(checked)});
      const cb = el('input','',{type:'checkbox','aria-label':caption(channel),'data-managed':channel.managed_id});
      cb.checked=checked;
      cb.disabled=inactive || (!checked && limited);
      cb.onchange=()=>{
        if (cityByChannel.has(channel.managed_id)) setPair(cityByChannel.get(channel.managed_id));
        else add(channel);
        editing=null;
        paint();
        list.querySelector(`[data-managed="${channel.managed_id}"]`)?.focus({preventScroll:true});
      };
      const identity = el('div');
      identity.append(el('strong',channel.title || 'Без названия'));
      identity.append(el('div',channel.username ? '@'+channel.username : 'Без публичного адреса',{class:'gep__meta'}));
      label.append(cb,identity);
      panel.append(label);
    }
    list.append(panel);
    back.disabled=next.disabled=inactive || loading;
    back.hidden=!offset;
    next.hidden=!hasMore;
    bulk.hidden=limited || !rows.some(r=>!cityByChannel.has(r.managed_id));
    bulk.disabled=inactive || loading;
    const pairRows = document.createDocumentFragment();
    const pageSize=32;
    const lastPage=Math.floor((cities.length-1)/pageSize);
    reviewPage=Math.max(0,Math.min(reviewPage,lastPage));
    const start=reviewPage*pageSize;
    reviewPaging.hidden=lastPage===0;
    reviewPrev.disabled=inactive || reviewPage===0;
    reviewNext.disabled=inactive || reviewPage===lastPage;
    reviewRange.textContent=`${start+1}–${Math.min(start+pageSize,cities.length)} из ${cities.length}`;
    for (const city of inReview ? cities.slice(start,start+pageSize) : []) {
      const c = picked.get(city.id);
      const item = el('div','',{class:'gep__pair'});
      item.append(el('strong',city.label));
      if (city.detail) item.append(el('div',city.detail,{class:'gep__meta'}));
      item.append(el('div',c ? caption(c) : (mixed ? 'Будет создан новый канал' : 'Канал не выбран'),{class:'gep__meta'}));
      if (c) {
        const reassign = button('Переназначить',()=>{
          editing=city.id; chooseCity.value=city.id; swapBox.hidden=false; chooseCity.focus();
        });
        reassign.disabled=inactive;
        const drop = button('Убрать',()=>{ setPair(city.id); editing=null; paint(); });
        drop.disabled=inactive;
        const actions = el('div','',{class:'gep__row-actions'}); actions.append(reassign,drop); item.append(actions);
      }
      pairRows.append(item);
    }
    pairs.replaceChildren(pairRows);
    swapBox.hidden = !editing || inactive;
    submit.disabled = inactive || (mixed ? !picked.size || limited : !limited);
  }

  async function load(start) {
    if (pending || finished) return;
    const version = ++revision;
    loading = true;
    rows = [];
    error.textContent = '';
    paint();
    try {
      const result = await api(`/api/miniapp/global_presence/existing_channels?${new URLSearchParams({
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
    if (pending || finished || step !== 1 || !visible()) return;
    const epoch=appearance;
    const current=()=>visible() && epoch===appearance && root.isConnected;
    const unchanged = () => JSON.stringify(readScope()?.payload) === fixed;
    if (mixed) {
      if (!picked.size || picked.size === cities.length) return;
      if (!unchanged()) { error.textContent='Выбор городов изменился. Откройте подбор заново.'; return; }
      const reviewed = version;
      onMixedReview(() => {
        if (!root.isConnected || !unchanged() || reviewed !== version) return null;
        return {
          perCity:cities.length/baseCities.length, total:cities.length,
          assignments:cities.filter(city=>picked.has(city.id))
            .map(city=>({...city.ref,slot:city.slot ?? 0,managed_id:picked.get(city.id).managed_id})),
        };
      });
      return;
    }
    if (picked.size !== cities.length) return;
    error.textContent = '';
    if (!unchanged()) { error.textContent='Выбор городов изменился. Откройте подбор каналов заново.'; return; }
    pending = true;
    paint();
    try {
      // Нативного confirm() внутри Telegram WebView может не быть вовсе: он
      // возвращал undefined, и кнопка «Сохранить» молча не срабатывала.
      if (!await askConfirm(`Сохранить ${picked.size} пар город → канал? Изменений в Telegram не будет.`)) return;
      if (!unchanged() || !current()) return;
      const label = name.value.trim() || 'Гео-сеть из своих каналов';
      const assignments = cities.map(city=>({...city.ref,managed_id:picked.get(city.id).managed_id}));
      const result = await api('/api/miniapp/global_presence/from_existing',{
        method:'POST',body:JSON.stringify({...payload,assignments,name_pattern:label}),
      });
      if (!result?.ok || !/^[1-9][0-9]{0,18}$/.test(String(result.plan_id ?? ''))) {
        throw new Error('Сервер не подтвердил сохранение плана');
      }
      finished = true;
      if (!current() || !unchanged()) {
        if (root.isConnected) {
          error.textContent='План сохранён.';
          error.append(' ',button('Открыть сохранённый план',()=>onSaved(result.plan_id,label)));
        }
        return;
      }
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
