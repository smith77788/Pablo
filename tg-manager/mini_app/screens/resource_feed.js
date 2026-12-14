// Внутренний отбор Infragram по сохранённым источникам владельца.
'use strict';
let RF = {mode:'added', source:'', topic:'', q:'', rows:[], page:{}, loading:false, version:0};

function rfEnsureScreen() {
  if (document.getElementById('s-resourcefeed')) return;
  const host = document.getElementById('s-contentmesh');
  const el = document.createElement('div');
  el.id = 's-resourcefeed'; el.className = 'screen';
  el.innerHTML = `<div class="hdr"><button type="button" class="back" onclick="back()" aria-label="Назад">←</button><div class="hdr-title">Лента ресурсов</div></div>
    <div class="sub-sb">
    <div class="card"><p>Сохранённые материалы ваших источников. «Для работы» — ваши образцы и совпадения с рубриками редакции. Это внутренний отбор Infragram, а не Telegram For You. Чтение не подписывает на каналы и не запускает сбор.</p><p class="hint">Перевод запускается только кнопкой: первые 12 000 символов материала передаются настроенному ИИ-провайдеру Infragram. Результат может содержать ошибки; оригинал доступен рядом.</p>
    <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-s" onclick="rfMode('added')" id="rfAdded">Добавленные</button><button class="btn btn-s" onclick="rfMode('work')" id="rfWork">Для работы</button></div>
    <label>Источник<select id="rfSource" onchange="rfFilters()" style="width:100%"></select></label>
    <label>Тема редакции<select id="rfTopic" onchange="rfFilters()" style="width:100%"></select></label>
    <form onsubmit="event.preventDefault();rfFilters()"><label>Поиск<input id="rfSearch" maxlength="200" placeholder="Текст или источник" style="width:100%"></label><button class="btn btn-s" type="submit">Найти</button></form>
    <button class="btn btn-s" onclick="rfReset()">Сбросить фильтры</button></div>
    <div id="rfBody"></div></div>`;
  (host ? host.parentElement : document.body).appendChild(el);
}
async function openResourceFeed() {
  rfEnsureScreen(); push('s-resourcefeed');
  await rfLoad(false);
}
function rfMode(mode) { RF.mode=mode; rfLoad(false); }
function rfFilters() {
  RF.source=document.getElementById('rfSource').value;
  RF.topic=document.getElementById('rfTopic').value;
  RF.q=document.getElementById('rfSearch').value.trim(); rfLoad(false);
}
function rfReset() { RF.source='';RF.topic='';RF.q='';rfLoad(false); }
async function rfLoad(more) {
  if (more && RF.loading) return;
  const version=++RF.version;
  RF.loading=true;
  if (!more) {RF.rows=[]; txt('rfBody','<div class="spin-wrap"><div class="spin"></div></div>');}
  const offset=more?RF.rows.length:0;
  const p=new URLSearchParams({mode:RF.mode,source:RF.source,topic:RF.topic,q:RF.q,limit:30,offset:offset});
  try {
    const d=await api('/api/miniapp/resource_feed?'+p.toString());
    if(version!==RF.version)return;
    RF.rows=more?RF.rows.concat(d.items||[]):(d.items||[]); RF.page=d.page||{};
    const options=(all,chosen,label)=>'<option value="">'+label+'</option>'+all.map(v=>`<option value="${esc(v)}" ${v===chosen?'selected':''}>${esc(v)}</option>`).join('');
    txt('rfSource',options(d.sources||[],RF.source,'Все источники'));
    txt('rfTopic',options(d.topics||[],RF.topic,'Все темы'));
    document.getElementById('rfSearch').value=RF.q;
    document.getElementById('rfAdded').classList.toggle('btn-p',RF.mode==='added');
    document.getElementById('rfWork').classList.toggle('btn-p',RF.mode==='work');
    rfRender();
  } catch(e) {
    if(version!==RF.version)return;
    if(more)toast(errRu(e,'Не удалось загрузить следующую страницу'));
    else txt('rfBody',errHtml(errRu(e),'rfLoad(false)'));
  } finally {if(version===RF.version)RF.loading=false;}
}
function rfRender() {
  if(!RF.rows.length){
    txt('rfBody',empty('📰','Материалов пока нет',
      RF.source||RF.topic||RF.q?'Попробуйте снять фильтры.':RF.mode==='work'?'Выберите понравившиеся или свои образцы и рубрики в редакции канала. Здесь появятся совпадения из сохранённых материалов.':'Лента использует уже собранные материалы каналов-образцов вашей редакции. Источники настраиваются в «Каналах-образцах» администратора вашего канала; чтение ленты не запускает сбор.',
      {label:RF.source||RF.topic||RF.q?'Сбросить фильтры':'Каналы и источники',fn:RF.source||RF.topic||RF.q?'rfReset()':'openChannels()'}));return;
  }
  txt('rfBody',`<p>Показано ${num(RF.rows.length)} из ${num(RF.page.total||0)}</p>`+RF.rows.map((r,i)=>{
    const date=new Date(r.published_at);
    const when=Number.isNaN(date.getTime())?'':date.toLocaleString('ru-RU');
    // URL заново ограничен публичными t.me ссылками; остальной контент — текст.
    const url=/^https:\/\/t\.me\/[A-Za-z][A-Za-z0-9_]{3,31}\/[0-9]+$/.test(r.url||'')?r.url:'';
    return `<article class="card" style="overflow-wrap:anywhere"><strong>@${esc(r.source)}</strong><div class="hint">${esc(when)}</div><p class="hint">${esc(r.reason)}</p>
      <div style="white-space:pre-wrap">${esc(r.showTranslation?r.translation:r.text)}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">${url?`<a class="btn btn-s" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Оригинал в Telegram</a>`:''}
      <button class="btn btn-s" onclick="rfTranslate(${i})" ${r.translating?'disabled':''}>${r.translating?'Переводим…':r.showTranslation?'Показать оригинал':r.translation?'Показать перевод':'Перевести на русский'}</button></div>
      ${r.truncated&&r.showTranslation?'<p class="hint">Переведены первые 12 000 символов.</p>':''}</article>`;
  }).join('')+(RF.page.has_more?'<button class="btn btn-s" onclick="uxMoreGuard(this,()=>(rfLoad(true)))">Показать ещё</button>':''));
}
async function rfTranslate(index) {
  const r=RF.rows[index];if(!r||r.translating)return;
  if(r.translation){r.showTranslation=!r.showTranslation;rfRender();return;}
  r.translating=true;rfRender();
  try {
    const d=await api('/api/miniapp/resource_feed/translate',{method:'POST',body:JSON.stringify({key:r.key})});
    r.translation=d.translation;r.showTranslation=true;r.truncated=!!d.truncated;
  } catch(e){toast(errRu(e,'Не удалось перевести. Оригинал доступен.'));}
  finally {r.translating=false;rfRender();}
}
