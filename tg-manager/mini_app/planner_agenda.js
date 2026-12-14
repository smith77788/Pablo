const MODES = [['upcoming','По датам'],['active','В работе'],['history','История'],['issues','Проблемы']];
const LIVE = new Set(['running','processing']);
const PROBLEM = new Set(['failed','missed','partial']);
const DATE = {day:'numeric',month:'long'};
const TIME = {hour:'2-digit',minute:'2-digit'};
const safeId = raw => (typeof raw === 'string' || Number.isSafeInteger(raw))
  && /^[1-9][0-9]*$/.test(String(raw)) ? String(raw) : '';

function localDay(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isFinite(+d) ? [d.getFullYear(), d.getMonth()+1, d.getDate()].join('-') : '';
}
function dayLabel(iso, today, tomorrow) {
  const key = localDay(iso);
  if (key === today) return 'Сегодня';
  if (key === tomorrow) return 'Завтра';
  return key ? new Date(iso).toLocaleDateString('ru-RU',{weekday:'long',...DATE}) : 'Без даты';
}
function summary(it,num) {
  const r = it.result || {};
  if (it.status === 'missed') return 'Время прошло, пока бот был недоступен';
  if (it.kind === 'broadcast' && it.result) {
    return 'Доставлено '+num(r.sent || 0)+(r.total?' из '+num(r.total):'')+(r.failed?' · не доставлено '+num(r.failed):'');
  }
  if (r.error && PROBLEM.has(it.status)) return r.error;
  return r.total && !['pending','scheduled'].includes(it.status) ? 'Выполнено '+num(r.done || 0)+' из '+num(r.total) : '';
}
function row(it,{esc,num,stb,plRepeatLabel,title},history) {
  const broadcast = it.kind === 'broadcast', kind = broadcast ? 'b' : 'o';
  const states = {pending:['b-or','Ожидает'],scheduled:['b-or','Ожидает'],processing:['b-gr','Отправляется'],
    paused:['b-or','На паузе'],missed:['b-rd','Пропущено']};
  const [css,label] = broadcast && it.status === 'done' ? ['b-bl','Отправлено'] : states[it.status] || stb(it.status);
  const d = new Date(it.when);
  const when = localDay(it.when) ? d.toLocaleString('ru-RU',history ? {...DATE,...TIME} : TIME) : 'Без времени';
  const id = safeId(it.id), repeat = plRepeatLabel(it.repeat_min);
  const text = (it.text || '').slice(0,90);
  const result = summary(it,num);
  const action = (label,name) => `<button type="button" class="btn btn-s" data-pl-action="${name}"
    data-pl-id="${id}" data-pl-kind="${kind}">${label}</button>`;
  const primary = id ? [
    !broadcast && action('Подробнее','detail'),
    it.editable && action('Изменить','edit')
  ].filter(Boolean).join('') : '';
  const secondary = id && !history ? [
    it.cancellable && action('Отменить','cancel'),
    !broadcast && it.repeat_min > 0 && action('Снять повтор','stop')
  ].filter(Boolean).join('') : '';
  return `<li class="pl-agenda-row"><div class="pl-agenda-row-head"><h3>${esc(title(it) || 'Без названия')}</h3>
    <span class="badge ${esc(css)}">${esc(label)}</span></div>
    <p>${esc(when)} · ${broadcast?'Рассылка бота':'Операция'}${repeat?' · '+esc(repeat):''}</p>
    ${text?`<p>${esc(text)}${(it.text||'').length>90?'…':''}</p>`:''}
    ${result?`<p>${esc(result)}</p>`:''}
    ${primary||secondary?`<div class="pl-agenda-actions">${primary}
    ${secondary?`<details><summary aria-label="Другие действия: ${esc(title(it)||'запуск')}">Ещё</summary>${secondary}</details>`:''}</div>`:''}</li>`;
}

export function plannerAgendaHTML(d,view,ctx,now=new Date()) {
  const {esc,num}=ctx;
  const counts=d.counts||{}, up=d.upcoming||[], hist=d.history||[];
  const mode=MODES.some(([k])=>k===view.mode)?view.mode:'upcoming';
  const active=up.filter(it=>LIVE.has(it.status)||it.status==='paused');
  const pending=up.filter(it=>!LIVE.has(it.status)&&it.status!=='paused');
  const problems=hist.filter(it=>PROBLEM.has(it.status));
  const today=localDay(now), next=new Date(now); next.setDate(next.getDate()+1);
  const tomorrow=localDay(next);
  const dates=new Map([[today,'Сегодня'],[tomorrow,'Завтра']]);
  pending.forEach(it=>{
    const k=localDay(it.when);
    if (k && !dates.has(k)) dates.set(k,dayLabel(it.when,today,tomorrow));
  });
  const selected=dates.has(view.date)?view.date:'';
  const clipped=Number.isSafeInteger(counts.upcoming)&&up.length<counts.upcoming;
  const limited=!!d.page?.has_more, ceiling=hist.length>=300;
  const rows=(items, history=false)=>`<ul class="pl-agenda-list">${items.map(it=>row(it,ctx,history)).join('')}</ul>`;
  const section=(label,items,history=false)=>items.length?`<section><h2>${esc(label)}</h2>${rows(items,history)}</section>`:'';
  const empty=text=>`<p class="pl-agenda-empty">${text}</p>`;
  const bands=MODES.map(([k,label])=>`<button type="button" data-pl-mode="${k}" class="btn btn-s" aria-pressed="${k===mode}">${label}</button>`).join('');
  const picker=mode==='upcoming'?`<div class="pl-agenda-date"><label>Дата<select class="inp" data-pl-date>
    <option value="">Все даты</option>${[...dates].map(([k,v])=>`<option value="${k}"${k===selected?' selected':''}>${esc(v)}</option>`).join('')}
    </select></label><button type="button" class="btn btn-s" data-pl-today>Сегодня</button></div>`:'';
  const cut=clipped?`<p>Ближайшие: ${num(up.length)} из ${num(counts.upcoming)}. Не все будущие запуски загружены.</p>`:'';
  const meta=counts.next_24h==null?'':`<p>За 24 часа: ${num(counts.next_24h)} · Повторяются: ${num(counts.recurring||0)}</p>`;
  let content;
  if(mode==='active') {
    content=section('Выполняются',active.filter(it=>LIVE.has(it.status)))+section('На паузе',active.filter(it=>it.status==='paused'));
    if (!content) content=empty(clipped?'В загруженной части нет текущих запусков.':'Нет текущих запусков и пауз.');
  } else if(mode==='history'||mode==='issues') {
    const shown=mode==='issues'?problems:hist;
    content=`<p>За 14 дней · загружено ${num(hist.length)}${Number.isSafeInteger(d.page?.total)?' из '+num(d.page.total):''}</p>`
      +(mode==='issues'?'<p>Ошибки, пропуски и частичные итоги.</p>':'')
      +(shown.length?rows(shown,true):empty(limited?'В загруженных запусках нет совпадений.':'Нет совпадений за 14 дней.'))
      +(limited ? ceiling ? '<p>Загружены последние 300 запусков. Можно искать публикации по всему периоду.</p>'
        : '<button type="button" class="btn btn-s" data-pl-more>Загрузить ещё из истории</button>' : '');
  } else {
    const groups=new Map();
    for(const item of pending) {
      const key=localDay(item.when);
      if (selected && key!==selected) continue;
      if(!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(item);
    }
    content=[...groups.values()].map(items=>section(dayLabel(items[0].when,today,tomorrow),items)).join('')
      || empty(clipped?'В загруженной части на эту дату запусков нет.':'На эту дату ничего не запланировано.');
  }
  return `<div class="pl-agenda-nav" aria-label="Раздел расписания" role="group">${bands}</div>
    ${picker}<div class="pl-agenda-note" role="status">${mode==='upcoming'?meta:''}${mode==='active'||mode==='upcoming'?cut:''}</div>
    <div class="pl-agenda-results">${content}</div>`;
}

export function mountPlannerAgenda(body,data,view,ctx) {
  view.mode ||= 'upcoming';
  const selector='[data-pl-mode],[data-pl-date],[data-pl-today],[data-pl-more]';
  const actions={edit:ctx.edit,cancel:ctx.cancel,stop:ctx.stop,detail:ctx.detail};
  const css=`<style>
    #plBody{padding:8px 12px!important}
    #plBody .pl-agenda-nav{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px}
    #plBody .pl-agenda-nav button{min-height:44px;padding:4px;font-size:var(--ui-fs-sm);white-space:normal}
    #plBody button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent)}
    #plBody .pl-agenda-date{display:flex;align-items:end;gap:6px;margin:8px 0}
    #plBody .pl-agenda-date label{flex:1;min-width:0;font-size:var(--ui-fs-sm)}
    #plBody .pl-agenda-date select,#plBody button{min-height:44px}
    #plBody p{font-size:var(--ui-fs-sm);margin:4px 0;overflow-wrap:anywhere;color:var(--hint)}
    #plBody h2{font-size:var(--ui-fs);margin:14px 0 6px}
    #plBody h3{font-size:var(--ui-fs);margin:0;min-width:0;overflow-wrap:anywhere}
    #plBody .pl-agenda-list{list-style:none;padding:0;margin:0}
    #plBody .pl-agenda-row{border-top:1px solid var(--sep);padding:7px 0}
    #plBody .pl-agenda-row-head,#plBody .pl-agenda-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
    #plBody .pl-agenda-row-head{justify-content:space-between}
    #plBody .pl-agenda-actions details>summary{min-height:44px;align-items:center;cursor:pointer}
    #plBody .pl-agenda-empty{padding:12px 0}
    #plBody :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
  </style>`;
  const paint=focus=>{
    body.innerHTML=css+plannerAgendaHTML(data,view,ctx);
    if (focus) body.querySelector(focus)?.focus({preventScroll:true});
    for (const button of body.querySelectorAll('[data-pl-action]')) {
      const {plAction,plKind,plId}=button.dataset;
      if (safeId(plId) && Object.hasOwn(actions,plAction)) {
        button.onclick=()=>actions[plAction](plKind,plId);
      }
    }
    for(const node of body.querySelectorAll(selector)) {
      if(node.matches('[data-pl-date]')) node.onchange=()=>{view.date=node.value;paint('[data-pl-date]');};
      else node.onclick=()=>{
        if(node.matches('[data-pl-more]')) {node.disabled=true;ctx.more();return;}
        if(node.matches('[data-pl-today]')) {view.date=localDay(new Date());paint('[data-pl-today]');return;}
        view.mode=node.dataset.plMode;
        paint('[data-pl-mode='+view.mode+']');
      };
    }
  };
  const current=body.contains(document.activeElement) && document.activeElement.matches(selector);
  paint(current?'[data-pl-mode='+view.mode+']':null);
}
