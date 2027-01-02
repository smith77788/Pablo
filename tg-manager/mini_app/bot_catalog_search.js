let view, version = 0, timer;
const validScope=scope=>scope?.token&&scope.proof&&scope.proof===_deviceProof;
function retireCatalog(scope) {
  const current=view;
  if(!current || current.scope===scope&&validScope(scope))return;
  view=null;version++;clearTimeout(timer);current.life.abort();
  current.rows.replaceChildren();
  current.input.value='';current.input.disabled=true;
  current.select.value='all';current.select.disabled=true;
  current.note.textContent='Сеанс изменился. Откройте поиск заново.';
}
window.botCatalogScopeChanged=retireCatalog;
const pagePath='/api/miniapp/find?';
export function openBotCatalog(initial) {
  const scope=_editorAuth();
  retireCatalog(scope);
  if(!validScope(scope))return;
  let screen=document.getElementById('s-bot-catalog');
  if (!screen) {
    screen=document.createElement('section');
    screen.id='s-bot-catalog';
    screen.className='screen';
    screen.innerHTML=`<div class="hdr">
      <button class="back" aria-label="Назад">←</button>
      <div class="hdr-title">Мои подключённые боты</div></div>
      <div style="padding:10px 12px">
      <label>Найти бота<input class="inp" type="search" maxlength="64" placeholder="Имя, @имя, псевдоним или #ID"></label>
      <label>Настройка работы<select class="inp">
      <option value="all">Все свои</option><option value="enabled">Включены</option><option value="paused">На паузе</option></select></label>
      <p class="field-note" role="status"></p><div data-results></div></div>`;
    document.getElementById('content').append(screen);
  }
  const input=screen.querySelector('input'), select=screen.querySelector('select');
  const note=screen.querySelector('[role=status]'), rows=screen.querySelector('[data-results]');
  view?.life.abort();
  const opened=view={scope,rows,note,input,select,life:new AbortController()};
  input.disabled=select.disabled=false;
  if(initial) input.value=initial;
  const sync=()=>retireCatalog(_editorAuth());
  const events={signal:opened.life.signal};
  ['focus','pageshow','storage'].forEach(event=>window.addEventListener(event,sync,events));
  document.addEventListener('visibilitychange',sync,events);
  const present=()=>{
    sync();
    return opened===view&&screen.classList.contains('show');
  };

  const local=(tag,text,css)=>{const el=document.createElement(tag);el.textContent=text;if(css)el.className=css;return el;};
  const control=(title,fn)=>{const el=local('button',title,'btn btn-s');el.type='button';el.onclick=fn;return el;};

  async function load(offset=0) {
    if(!present())return;
    clearTimeout(timer);
    const seq=++version, q=input.value.trim();
    rows.replaceChildren();
    if(q.replace(/^[@#]/,'').length<2) {note.textContent='Введите хотя бы два символа';return;}
    const active=()=>present()&&seq===version;
    note.textContent='Ищу во всём каталоге…';
    try {
      const d=await api(pagePath+new URLSearchParams({scope:'own_bots',q,state:select.value,offset}),
        {editorScope:scope,editorActive:active});
      if(!active()) return;
      if(!d.items.length && offset) {load(0);return;}
      note.textContent=d.page.total?`${offset+1}–${offset+d.items.length} из ${d.page.total}`:'Своих ботов по запросу не найдено';
      for(const b of d.items) {
        if(!/^[1-9][0-9]*$/.test(b.id)) continue;
        const card=local('div','','li'), body=local('div','','li-body');
        const names=[b.username,b.extra_username].filter(Boolean).map(s=>'@'+s).join(' · ');
        const name=b.title||names||'Бот #'+b.id;
        const handles = local('div',names,'li-sub');
        handles.style.cssText='white-space:normal;overflow-wrap:anywhere';
        body.append(local('div',name,'li-name'),handles,
          local('div',b.is_active===true?'Включён':b.is_active===false?'На паузе':'Настройка неизвестна','li-sub'));
        const open=control('Открыть',()=>{if(active())openBot(b.id);});
        open.setAttribute('aria-label','Открыть '+name);
        open.style.minHeight='44px';
        card.append(body,open);rows.append(card);
      }
      if(offset) rows.append(control('Назад по списку',()=>{if(active())load(offset-30);}));
      if(d.page.has_more) rows.append(control('Дальше',()=>{if(active())load(offset+30);}));
    } catch(e) {
      if(!active())return;
      note.textContent=errRu(e,'Каталог недоступен');
      rows.append(control('Повторить',()=>{if(active())load(offset);}));
    }
  }

  screen.querySelector('.back').onclick=()=>back();
  input.oninput=()=>{
    if(!present())return;
    version++;clearTimeout(timer);rows.replaceChildren();note.textContent='';
    timer=setTimeout(()=>load(),230);
  };
  select.onchange=()=>load();
  push(screen.id);
  input.focus();
  load();
}
