'use strict';
/* Короткие ссылки, прокси и пул прокси, добавление аккаунта и способы входа, расписание рассылок, авторегистрация.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Короткие ссылки («bit.ly для себя») ─────────────────────────
async function lnkLoadMore() { LNK_OFFSET = LNK_ROWS.length; await lnkLoad(true); }

function _lnkSearchDebounced() { if (_LNK_T) clearTimeout(_LNK_T); _LNK_T = setTimeout(() => lnkLoad(), 350); }

function openLinks() {
  push('s-links');
  ['lnkUrl','lnkCode','lnkTitle','lnkTags','lnkUtmSource','lnkUtmMedium','lnkUtmCampaign','lnkExpires'].forEach(id=>{
    const el=document.getElementById(id); if(el) el.value='';
  });
  const _qr=document.getElementById('lnkQr'); if(_qr) _qr.checked=false;
  const _adv=document.getElementById('lnkAdv'); if(_adv) _adv.style.display='none';
  const _chev=document.getElementById('lnkAdvChev'); if(_chev) _chev.textContent='▸';
  const _res=document.getElementById('lnkResult'); if(_res){ _res.style.display='none'; _res.innerHTML=''; }
  const _err=document.getElementById('lnkErr'); if(_err) _err.style.display='none';
  const _btn=document.getElementById('lnkBtn'); if(_btn){ _btn.disabled=false; _btn.textContent='✂️ Сократить'; }
  lnkLoad();
}

// Находка поиска по своему: своего экрана у одной ссылки нет, поэтому ведём
// в раздел ссылок с ТЕМ ЖЕ запросом в строке поиска — в список найденного, а
// не в строку, которую владельцу пришлось бы искать там заново (тот же приём,
// что у рассылок: openBroadcastSearch).
function openLinkSearch(q) {
  openLinks();
  const el = document.getElementById('lnkSearch');
  if (el) el.value = q == null ? '' : String(q);
  lnkLoad();
}

function lnkToggleAdv() {
  const a=document.getElementById('lnkAdv'), c=document.getElementById('lnkAdvChev');
  if(!a) return;
  const show = a.style.display==='none';
  a.style.display = show ? 'block' : 'none';
  if(c) c.textContent = show ? '▾' : '▸';
}

function lnkGenCode() {
  // Случайный читаемый код (base58 без похожих символов) — как «Generate» в bit.ly.
  const abc='123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz';
  let s=''; for(let i=0;i<7;i++) s+=abc[Math.floor(Math.random()*abc.length)];
  const el=document.getElementById('lnkCode'); if(el) el.value=s;
}

function _lnkBaseLabel(base) {
  // Короткая подпись домена рядом с полем кода: «infragram.app/»
  try { const u=new URL(base); return u.host + '/'; } catch(_) { return (base||'').replace(/^https?:\/\//,'') + '/'; }
}

async function lnkCreate() {
  const err=document.getElementById('lnkErr'); err.style.display='none';
  const url=(document.getElementById('lnkUrl').value||'').trim();
  if(!url){ err.textContent='Вставьте длинную ссылку'; err.style.display='block'; return; }
  const body={
    target_url:url,
    code:(document.getElementById('lnkCode').value||'').trim()||undefined,
    title:(document.getElementById('lnkTitle').value||'').trim()||undefined,
    tags:(document.getElementById('lnkTags').value||'').trim()||undefined,
    qr:!!document.getElementById('lnkQr').checked,
    utm:{
      utm_source:(document.getElementById('lnkUtmSource').value||'').trim(),
      utm_medium:(document.getElementById('lnkUtmMedium').value||'').trim(),
      utm_campaign:(document.getElementById('lnkUtmCampaign').value||'').trim(),
    },
  };
  const _exp=(document.getElementById('lnkExpires').value||'').trim();
  if(_exp){ const d=new Date(_exp); if(!isNaN(d)) body.expires_at=d.toISOString(); }
  const btn=document.getElementById('lnkBtn'); btn.disabled=true; btn.textContent='Сокращаю…';
  try {
    const r=await api('/api/miniapp/links/create',{method:'POST',body:JSON.stringify(body)});
    lnkRenderResult(r);
    toast(r.existing ? 'Ссылка уже была — показываю её' : '✅ Короткая ссылка готова');
    lnkLoad();
  } catch(e){ err.textContent=errRu(e,'Не удалось создать ссылку'); err.style.display='block'; }
  finally { btn.disabled=false; btn.textContent='✂️ Сократить'; }
}

function _lnkEsc(s){ return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

function lnkRenderResult(r) {
  const box=document.getElementById('lnkResult'); if(!box) return;
  const su=r.short_url||'';
  let html='<div style="background:rgba(80,220,160,.08);border:1px solid rgba(80,220,160,.25);border-radius:12px;padding:12px">';
  html+='<div style="font-size:var(--fs-sm);opacity:.7;margin-bottom:4px">Короткая ссылка</div>';
  html+='<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">';
  html+='<a href="'+_lnkEsc(su)+'" target="_blank" style="font-weight:600;word-break:break-all">'+_lnkEsc(su)+'</a>';
  html+='<button class="btn btn-s" onclick="lnkCopy(\''+_lnkEsc(su).replace(/'/g,"\\'")+'\')">📋 Копировать</button>';
  html+='</div>';
  if(r.qr){ html+='<div style="margin-top:10px;text-align:center"><img src="'+_lnkEsc(r.qr)+'" alt="QR" style="width:160px;height:160px;background:#fff;border-radius:8px;padding:6px"></div>'; }
  html+='</div>';
  box.innerHTML=html; box.style.display='block';
}

async function lnkLoad(keep) {
  const list=document.getElementById('lnkList'); if(!list) return;
  if(!keep){ LNK_ROWS=[]; LNK_OFFSET=0; }
  try {
    const q=(document.getElementById('lnkSearch')?.value||'').trim();
    const sort=document.getElementById('lnkSort')?.value||'recent';
    const r=await api('/api/miniapp/links?limit=100&offset='+LNK_OFFSET
      +(q?'&q='+encodeURIComponent(q):'')+(sort==='clicks'?'&sort=clicks':''));
    LNK_BASE=r.base||LNK_BASE;
    const bl=document.getElementById('lnkBase'); if(bl) bl.textContent=_lnkBaseLabel(LNK_BASE);
    const _page=listOf(r,'links');
    LNK_ROWS = LNK_OFFSET ? LNK_ROWS.concat(_page) : _page;
    LNK_TOTAL = totalOf(r, LNK_ROWS);
    lnkRenderList(LNK_ROWS);
  } catch(e){ list.innerHTML='<div style="padding:14px;opacity:.6;font-size:var(--fs-md)">Не удалось загрузить: '+_lnkEsc(errRu(e,'ошибка'))+'</div>'; }
}

function lnkRenderList(items) {
  const list=document.getElementById('lnkList');
  // Число рядом с заголовком — сколько ссылок ВСЕГО, а не сколько влезло на
  // страницу: длина страницы, выданная за итог, прятала остальные.
  const cnt=document.getElementById('lnkCount');
  if(cnt) cnt.textContent = items.length
    ? ('· ' + (LNK_TOTAL > items.length
        ? num(items.length) + ' из ' + num(LNK_TOTAL) : num(LNK_TOTAL || items.length)))
    : '';
  if(!items.length){
    const _q=(document.getElementById('lnkSearch')?.value||'').trim();
    list.innerHTML='<div style="padding:14px;opacity:.6;font-size:var(--fs-md)">'+(_q?'Ничего не найдено — измените запрос.':'Пока ссылок нет — создайте первую выше.')+'</div>'; return; }
  let html='';
  for(const it of items){
    const su=it.short_url||'';
    const dim=(it.disabled||it.expired)?'opacity:.5;':'';
    let badge='';
    if(it.disabled) badge=' <span style="font-size:var(--fs-xs);color:#ffb020">⏸ выкл</span>';
    else if(it.expired) badge=' <span style="font-size:var(--fs-xs);color:var(--red)">⏳ истекла</span>';
    html+='<div class="li" style="'+dim+'display:block;padding:10px 12px">';
    html+='<div style="display:flex;justify-content:space-between;gap:8px;align-items:center">';
    html+='<a href="'+_lnkEsc(su)+'" target="_blank" style="font-weight:600;word-break:break-all">'+_lnkEsc(su)+'</a>'+badge;
    html+='<span style="font-size:var(--fs-sm);opacity:.7;white-space:nowrap">👁 '+(it.clicks||0)+'</span>';
    html+='</div>';
    if(it.title) html+='<div style="font-size:var(--fs-sm);opacity:.75;margin-top:2px">'+_lnkEsc(it.title)+'</div>';
    html+='<div style="font-size:var(--fs-xs);opacity:.55;margin-top:2px;word-break:break-all">→ '+_lnkEsc(it.target_url)+'</div>';
    if(it.tags) html+='<div style="font-size:var(--fs-xs);opacity:.6;margin-top:2px">🏷 '+_lnkEsc(it.tags)+'</div>';
    if(it.last_click_at||it.expires_at) html+='<div style="font-size:var(--fs-xs);opacity:.55;margin-top:2px">'
      +(it.last_click_at?'Последний переход: '+_lnkEsc(ago(it.last_click_at)):'')
      +(it.last_click_at&&it.expires_at?' · ':'')
      +(it.expires_at?'Действует до '+_lnkEsc(dt(it.expires_at, {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})):'')+'</div>';
    const c=_lnkEsc(it.code).replace(/'/g,"\\'");
    html+='<div style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">';
    html+='<button class="btn btn-s" onclick="lnkCopy(\''+_lnkEsc(su).replace(/'/g,"\\'")+'\')" title="Копировать">📋</button>';
    html+='<button class="btn btn-s" onclick="lnkShowQr(\''+c+'\')">📱 QR</button>';
    html+='<button class="btn btn-s" onclick="lnkEdit(\''+c+'\')" title="Изменить">✏️</button>';
    html+='<button class="btn btn-s" onclick="lnkToggle(\''+c+'\','+(it.disabled?'false':'true')+')">'+(it.disabled?'▶ Вкл':'⏸ Выкл')+'</button>';
    html+='<button class="btn btn-s" onclick="lnkDelete(\''+c+'\')" title="Удалить">🗑</button>';
    html+='</div></div>';
  }
  html += moreBtn(items.length, LNK_TOTAL, 'lnkLoadMore()');
  list.innerHTML=html;
}

async function lnkCopy(text) {
  // Единый источник правды для буфера — хелпер copyToClipboard (честная подпись
  // об успехе и запасной путь для незащищённого контекста). Прямой вызов
  // navigator.clipboard здесь обманывал подписью при отказе.
  await copyToClipboard(text, '📋 Скопировано');
}

async function lnkShowQr(code) {
  try {
    const r=await api('/api/miniapp/links/qr',{method:'POST',body:JSON.stringify({code})});
    if(!r.qr){ toast('QR недоступен'); return; }
    let ov=document.getElementById('lnkQrOverlay');
    if(!ov){ ov=document.createElement('div'); ov.id='lnkQrOverlay';
      ov.style.cssText='position:fixed;inset:0;background:rgba(0,0,0,.7);display:flex;align-items:center;justify-content:center;z-index:9999';
      ov.onclick=()=>ov.remove(); document.body.appendChild(ov); }
    ov.innerHTML='<div style="background:#fff;border-radius:16px;padding:16px;text-align:center"><img src="'+_lnkEsc(r.qr)+'" alt="QR-код ссылки" style="width:220px;height:220px"><div style="color:#333;font-size:var(--fs-sm);margin-top:6px;word-break:break-all">'+_lnkEsc(r.short_url||'')+'</div><div style="color:#888;font-size:var(--fs-xs);margin-top:6px">нажмите, чтобы закрыть</div></div>';
  } catch(e){ toast(errRu(e,'QR недоступен')); }
}

// Правка ссылки: адрес, название, теги, срок. Код и клики остаются — ссылку
// уже раздали людям.
function _lnkLocalDt(iso) {
  if (!iso) return '';
  const d = new Date(iso); if (isNaN(d)) return '';
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+'T'+p(d.getHours())+':'+p(d.getMinutes());
}

function lnkEdit(code) {
  const it = LNK_ROWS.find(x => x.code === code); if (!it) return;
  const bg = document.createElement('div');
  bg.className = 'mbg show'; bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal"><div class="modal-title">✏️ Ссылка /'+_lnkEsc(code)+'</div>'
    + '<div class="field"><label>Куда ведёт</label><input id="_leUrl" type="url"></div>'
    + '<div class="field"><label>Название</label><input id="_leTitle" maxlength="200"></div>'
    + '<div class="field"><label>Теги через запятую</label><input id="_leTags" maxlength="400"></div>'
    + '<div class="field"><label>Действует до (пусто — бессрочно)</label><input id="_leExp" type="datetime-local"></div>'
    + '<div class="field-err" id="_leErr"></div>'
    + '<button class="btn btn-p" id="_leSave" style="width:100%">💾 Сохранить</button>'
    + '<button class="btn btn-d" id="_leCancel" style="width:100%;margin-top:6px">Отмена</button></div>';
  document.body.appendChild(bg);
  const $ = id => bg.querySelector('#'+id);
  $('_leUrl').value = it.target_url || '';
  $('_leTitle').value = it.title || '';
  $('_leTags').value = it.tags || '';
  $('_leExp').value = _lnkLocalDt(it.expires_at);
  const close = () => { try { document.body.removeChild(bg); } catch(_) {} };
  $('_leCancel').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  $('_leSave').onclick = async () => {
    const err = $('_leErr'); err.style.display = 'none';
    const body = {code, target_url: $('_leUrl').value.trim(), title: $('_leTitle').value.trim(),
                  tags: $('_leTags').value.trim(), expires_at: ''};
    const ex = $('_leExp').value;
    if (ex) { const d = new Date(ex); if (!isNaN(d)) body.expires_at = d.toISOString(); }
    $('_leSave').disabled = true;
    try {
      await api('/api/miniapp/links/update', {method:'POST', body: JSON.stringify(body)});
      close(); toast('💾 Ссылка сохранена'); lnkLoad();
    } catch(e) {
      err.textContent = errRu(e, 'Не удалось сохранить'); err.style.display = 'block';
      $('_leSave').disabled = false;
    }
  };
}

async function lnkToggle(code, disabled) {
  try { await api('/api/miniapp/links/toggle',{method:'POST',body:JSON.stringify({code,disabled})}); lnkLoad(); }
  catch(e){ toast(errRu(e,'Не удалось изменить')); }
}

async function lnkDelete(code) {
  if(!await askConfirm('Удалить ссылку? Переходы по ней перестанут работать.')) return;
  try { await api('/api/miniapp/links/delete',{method:'POST',body:JSON.stringify({code})}); toast('Удалено'); lnkLoad(); }
  catch(e){ toast(errRu(e,'Не удалось удалить')); }
}

function openMassPub(projectId, channelId) {
  const validProject = Number.isSafeInteger(projectId) && projectId > 0;
  const exactChannel = Number.isSafeInteger(channelId) || typeof channelId === 'string' ? String(channelId) : '';
  if ((projectId != null && !validProject) ||
      (channelId != null && (!validProject || !/^-?[1-9]\d{0,18}$/.test(exactChannel)))) {
    toast('Не удалось определить канал или проект');
    return;
  }
  projectId = validProject ? projectId : null;
  MP_PROJECT_ID = projectId;
  MP_PROJECT_CHANNEL_ID = exactChannel || null;
  const option = document.getElementById('mpProjectOption');
  option.hidden = !projectId;
  option.disabled = !projectId;
  option.textContent = MP_PROJECT_CHANNEL_ID ? 'Выбранный канал проекта' : 'Каналы проекта';
  document.getElementById('mpText').value='';
  document.getElementById('mpLen').textContent='0';
  { const _c=document.getElementById('mpCanary'); if(_c) _c.value='0'; }
  { const _s=document.getElementById('mpSchedule'); if(_s) _s.value=''; }
  { const _md=document.getElementById('mpMedia'); if(_md) _md.value=''; }
  { const _ip=document.getElementById('mpImagePrompt'); if(_ip) _ip.value=''; }
  { const _w=document.getElementById('mpImageWrap'); if(_w){ _w.dataset.aiAvailable='no'; _w.style.display='none'; } }
  { const _ir=document.getElementById('mpImageRequired'); if(_ir) _ir.checked=false; }
  if (typeof renderMpImageNote === 'function') renderMpImageNote();
  { const _n=document.getElementById('mpCanaryNote'); if(_n) _n.style.display='none'; }
  { const _e=document.getElementById('mpEditorial'); if(_e) _e.innerHTML=''; }
  document.getElementById('mpErr').style.display='none';
  document.getElementById('mpBtn').disabled=false;
  // Сброс выбора каналов (режим «Выбрать»): начинаем со «Все», picker свёрнут.
  MP_PICKED = new Set();
  { const _sc=document.getElementById('mpScope'); if(_sc){ _sc.value=projectId?'project':'all'; _sc.disabled=Boolean(projectId); } }
  { const _pc=document.getElementById('mpPickCount'); if(_pc) _pc.textContent='0'; }
  { const _mc=document.getElementById('mpChannels'); if(_mc) _mc.dataset.loaded=''; }
  if (typeof mpScopeToggle === 'function') mpScopeToggle();
  buildMpPresets();
  push('s-masspub');
  loadMpTargets();
  loadMpOps();
  if (typeof loadMpPillars === 'function') loadMpPillars();
}

// Масштаб массового действия ДО нажатия. Возвращает {total, sample} либо null,
// если узнать не удалось — тогда подтверждение обязано сказать это вслух, а не
// молчать: эти действия необратимы, а часть из них бьёт по живым людям.
async function massTargets(op, accId) {
  try {
    let u = '/api/miniapp/mass_targets?op=' + encodeURIComponent(op);
    if (accId) u += '&acc_id=' + encodeURIComponent(accId);
    const d = await api(u);
    return {total: Number(d.total||0), sample: d.sample||[], cap: (d.cap!=null ? Number(d.cap) : null)};
  } catch(e) { return null; }
}

// Предпросмотр и подтверждение перед массовой операцией (замысел, пункт 8).
// Сервер проходит ТОТ ЖЕ обработчик запуска с ?preview=1 до постановки в
// очередь и вместо постановки отвечает, что встанет: действие, число целей и
// аккаунтов флота, когда старт (services/op_preview.py). Числа в подтверждении
// берутся из того же кода, что потом поставит операцию, — разойтись им негде.
// Возвращает ответ запуска или null, если человек передумал или предпросмотр
// не удался (тогда ничего не запущено и тост уже показан).
async function launchWithPreview(path, opts, question) {
  const u = path + (path.includes('?') ? '&' : '?') + 'preview=1';
  let p;
  try { p = await api(u, opts); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось подготовить запуск')); return null; }
  if (!p || p.preview !== true) {
    // Обработчик ответил, не дойдя до постановки: операция уже идёт.
    if (p && p.op_id) { toast('⏳ Это уже выполняется · операция #' + p.op_id); return null; }
    toast('⚠️ Не удалось показать, что будет сделано. Ничего не запущено.');
    return null;
  }
  if (p.blocked) { toast('⏸ ' + p.blocked); return null; }
  const lines = (p.lines || []).slice();
  if (p.scheduled_for) {
    const at = new Date(p.scheduled_for);
    if (!isNaN(at) && at - Date.now() > 60000)
      lines.push('Старт: позже, ' + at.toLocaleString('ru-RU', {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'}) + ' — флот сейчас загружен');
  }
  const text = (question || 'Запустить?') + (lines.length ? '\n\n' + lines.join('\n') : '');
  if (!await askConfirm(text)) return null;
  return api(path, opts);
}

// Строка «— их N» или честное «число узнать не удалось».
function massScale(t, one, few, many) {
  if (!t) return ' (узнать их число не удалось)';
  return ' — их ' + t.total + ' ' + plural(t.total, one, few, many);
}

// То же, но с потолком операции: у части действий бэкенд берёт лишь первые N
// подходящих. Согласие на «всеми аккаунтами», когда дойдёт только до двухсот,
// — это согласие не на то, что произойдёт.
function massScaleCapped(t, one, few, many) {
  if (!t) return ' (узнать их число не удалось)';
  if (t.cap && t.total > t.cap) {
    return ': подходящих ' + t.total + ', но за раз берутся первые ' + t.cap;
  }
  return ' — их ' + t.total + ' ' + plural(t.total, one, few, many);
}

// Имя канала для человека: @username, иначе заголовок, иначе id.
function _mpChName(c) {
  if (!c) return '';
  if (c.username) return '@'+c.username;
  if (c.title) return c.title;
  return 'канал #'+c.channel_id;
}

// Перечислить адресатов словами, не вываливая двести строк в диалог.
function _mpChList(list, cap) {
  const lim = cap || 5;
  const names = list.slice(0, lim).map(_mpChName);
  const rest = list.length - names.length;
  return names.join(', ') + (rest > 0 ? ' и ещё '+rest : '');
}

async function loadMpTargets() {
  MP_TOTAL = null; MP_SAMPLE = [];
  { const _w = document.getElementById('mpImageWrap'); if (_w) _w.dataset.aiAvailable='no'; }
  txt('mpTargets', '<span style="opacity:.7">Считаю, сколько каналов получат пост…</span>');
  renderMpBtn();
  const projectId = MP_PROJECT_ID;
  const channelId = MP_PROJECT_CHANNEL_ID;
  try {
    const query = projectId ? 'project_id='+encodeURIComponent(projectId)
      +(channelId === null ? '' : '&project_channel_id='+encodeURIComponent(channelId)) : 'sample=12';
    const d = await api('/api/miniapp/mass_publish/targets?'+query);
    if (projectId !== MP_PROJECT_ID || channelId !== MP_PROJECT_CHANNEL_ID) return;
    MP_TOTAL = Number(d.total || 0);
    MP_SAMPLE = d.sample || [];
    { const _w = document.getElementById('mpImageWrap');
      if (_w) {
        _w.dataset.aiAvailable = d.ai_image === true ? 'yes' : 'no';
        _w.style.display = d.ai_image === true || (document.getElementById('mpImagePrompt')?.value || '').trim() ? '' : 'none';
      }
    }
    if (!MP_TOTAL) {
      txt('mpTargets', projectId ? (channelId === null ? 'В проекте нет доступных каналов' : 'Канал больше не доступен в проекте') : empty('📡','Публиковать некуда','Ни одного канала, принадлежащего вам, не найдено',
          {label:'📡 Фабрика каналов', fn:'openChannelFactory()'}));
    } else {
      const who = MP_SAMPLE.length ? '<br><span style="opacity:.7">'+esc(_mpChList(MP_SAMPLE, 4))+'</span>' : '';
      txt('mpTargets', '📡 Пост получат <b>'+String(MP_TOTAL)+'</b> '+plural(MP_TOTAL,'канал','канала','каналов')+who);
    }
  } catch(e) {
    if (projectId !== MP_PROJECT_ID || channelId !== MP_PROJECT_CHANNEL_ID) return;
    // Не тупик: публиковать по-прежнему можно, но подтверждение честно скажет,
    // что число адресатов неизвестно.
    txt('mpTargets', errHtml('Не удалось узнать число каналов: '+errRu(e,''), 'loadMpTargets()'));
  }
  renderMpCanaryNote();
  renderMpBtn();
}

// «Сколько раз» имеет смысл только у повтора: без него поле прячем.
function renderMpRepeatCount() {
  const rep = parseInt(document.getElementById('mpRepeat')?.value || '0') || 0;
  const w = document.getElementById('mpRepeatCountWrap');
  if (w) w.style.display = rep > 0 ? '' : 'none';
}

// Галочка «без картинки не публиковать» нужна только при заданном описании.
function renderMpImageNote() {
  const has = !!(document.getElementById('mpImagePrompt')?.value || '').trim();
  const row = document.getElementById('mpImageReqRow');
  if (row) row.style.display = has ? '' : 'none';
  renderMpMediaNote();
}

// Ссылки медиа: по одной на строку. Возвращает список непустых строк.
function mpMediaUrls() {
  return (document.getElementById('mpMedia')?.value || '')
    .split(/\r?\n/).map(s => s.trim()).filter(Boolean);
}

// Своё медиа и ИИ-картинка взаимоисключимы (у поста одно вложение). Когда задано
// одно — показываем это в подписи второго и подсвечиваем конфликт.
function renderMpMediaNote() {
  const note = document.getElementById('mpMediaNote');
  if (!note) return;
  const urls = mpMediaUrls();
  const imgOn = (document.getElementById('mpImageWrap')?.style.display !== 'none')
    && !!(document.getElementById('mpImagePrompt')?.value || '').trim();
  if (urls.length && imgOn) {
    note.style.color = 'var(--orange)';
    note.textContent = '⚠️ Задано и своё медиа, и описание ИИ-картинки. Оставьте что-то одно — очистите описание выше или это поле.';
  } else if (urls.length > 1) {
    note.style.color = '';
    note.textContent = urls.length + ' ' + plural(urls.length, 'файл уйдёт', 'файла уйдут', 'файлов уйдут') + ' альбомом, текст поста станет подписью. До 10 в альбоме.';
  } else {
    note.style.color = '';
    note.textContent = 'Публичные https-ссылки на фото/видео/файл. Текст поста станет подписью. Своё медиа и ИИ-картинку одновременно задать нельзя — оставьте описание выше пустым.';
  }
}

// Подпись кнопки = то, что случится по нажатию. Раньше она обещала «во все
// каналы», не называя их числа.
function renderMpBtn() {
  const btn = document.getElementById('mpBtn');
  if (!btn) return;
  const canary = Math.max(0, parseInt(document.getElementById('mpCanary')?.value)||0);
  if (MP_PROJECT_ID && MP_TOTAL == null) {
    btn.textContent = '📡 Загрузите список каналов проекта';
  } else if (MP_TOTAL === 0) {
    // Ноль каналов — это знание, а не незнание: кнопка не должна обещать
    // публикацию, которой не во что уйти.
    btn.textContent = '📡 Нет каналов для публикации';
  } else if (canary > 0) {
    const n = (MP_TOTAL != null) ? Math.min(canary, MP_TOTAL) : canary;
    btn.textContent = '🐤 Тест: опубликовать в '+String(n)+' '+plural(n,'канал','канала','каналов');
  } else if (MP_TOTAL != null && MP_TOTAL > 0) {
    btn.textContent = '📡 Опубликовать в '+String(MP_TOTAL)+' '+plural(MP_TOTAL,'канал','канала','каналов');
  } else {
    btn.textContent = '📡 Опубликовать во все каналы';
  }
}

// «Тест на N каналов» при N ≥ всего каналов — это не тест, а полная публикация
// под видом канарейки. Раньше она так и уходила, а тост рапортовал «🐤 Тест».
function renderMpCanaryNote() {
  const el = document.getElementById('mpCanaryNote');
  if (!el) return;
  const canary = Math.max(0, parseInt(document.getElementById('mpCanary')?.value)||0);
  if (!canary || MP_TOTAL == null || MP_TOTAL === 0) { el.style.display='none'; return; }
  if (canary >= MP_TOTAL) {
    el.style.display='block';
    el.style.color='var(--orange)';
    el.textContent = '⚠️ У вас '+String(MP_TOTAL)+' '+plural(MP_TOTAL,'канал','канала','каналов')
      + ' — тест на '+num(canary)+' это публикация во все. Уменьшите число или поставьте 0.';
  } else {
    el.style.display='block';
    el.style.color='';
    el.textContent = 'Пост уйдёт в первые '+String(canary)+' '+plural(canary,'канал','канала','каналов')
      + ' из '+String(MP_TOTAL)+'. Остальные '+String(MP_TOTAL-canary)+' не затронуты.';
  }
}

function onMpCanaryInput() { renderMpCanaryNote(); renderMpBtn(); }

async function loadMpOps() {
  const projectId = MP_PROJECT_ID;
  try {
    // Раньше брали общую страницу очереди (30 строк) и отбирали публикации уже
    // здесь: стоило запустить тридцать инвайтов после последней публикации — и
    // экран писал «Нет операций публикации», хотя они были. Фильтр по типу
    // теперь считает сервер, так что пустой ответ действительно значит «нет».
    const scope = projectId ? '&project_id='+projectId : '';
    const d = await api('/api/miniapp/operations?op_type=mass_publish&limit=5&offset=0'+scope);
    if (projectId !== MP_PROJECT_ID) return;
    const ops = d.operations||[];
    const opsTotal = (d.total != null) ? d.total : ops.length;
    if (!ops.length) { txt('mpOpsList', empty('📡','Нет операций публикации','Здесь появятся ваши массовые публикации')); return; }
    txt('mpOpsList', ops.map(o=>{
      const pct = o.total_items>0?Math.round((o.done_items||0)/o.total_items*100):0;
      const [bc,bl]=stb(o.status);
      return `<div class="li tap" style="display:block;padding:11px 14px" onclick="openOpDetail(${Number(o.id)})" role="button" tabindex="0">
        <div style="display:flex;align-items:center;gap:10px">
          <div class="ava ava-purple">📡</div>
          <div class="li-body">
            <div class="li-name">Массовая публикация${(o.scheduled_for&&new Date(o.scheduled_for)>new Date())?' <span class="badge b-or">⏰ '+dt(o.scheduled_for)+'</span>':''}</div>
            <div class="li-sub">${progFrac(o)} каналов · ${ago(o.created_at)}${(o.scheduled_for&&new Date(o.scheduled_for)>new Date())?' · <a href="#" onclick="event.stopPropagation();cancelOp('+o.id+');return false" style="color:var(--red)">отменить</a>':''}</div>
          </div>
          <span class="badge ${bc}">${bl}</span>
        </div>
        ${o.status==='running'?`<div class="prog" style="margin-top:7px"><div class="prog-fill" style="width:${pct}%"></div></div>`:''}
      </div>`;
    }).join('') + (opsTotal > ops.length
      ? `<div class="li tap" onclick="openOps(MP_PROJECT_ID)"><div class="li-body"><div class="li-name">Вся история публикаций — ${opsTotal}</div></div><span class="chev">›</span></div>`
      : ''));
  } catch(e) {
    // Молча обнулять список нельзя: пустая область читается как «публикаций
    // нет», хотя на деле не удалось их прочитать.
    txt('mpOpsList', errHtml('Не удалось загрузить операции публикации: '+errRu(e,''), 'loadMpOps()'));
  }
}

function mpScopeToggle() {
  const scope = document.getElementById('mpScope')?.value || 'all';
  const wrap = document.getElementById('mpPickWrap');
  const canaryField = document.getElementById('mpCanary') ? document.getElementById('mpCanary').closest('.field') : null;
  if (scope === 'pick') {
    if (wrap) wrap.style.display = 'block';
    if (canaryField) canaryField.style.display = 'none';  // ручной выбор сам ограничивает набор
    loadMpChannelPicker();
  } else {
    if (wrap) wrap.style.display = 'none';
    if (canaryField) canaryField.style.display = scope === 'project' ? 'none' : '';
  }
}

function mpChanSearch() {
  clearTimeout(_mpChanT);
  _mpChanT = setTimeout(() => {
    const el = document.getElementById('mpChanQ');
    MP_CHAN_Q = el ? el.value.trim() : '';
    MP_CHAN_OFFSET = 0;
    loadMpChannelPicker(true);
  }, 350);
}

function mpChanMore() { MP_CHAN_OFFSET = MP_CHAN_SHOWN.length; loadMpChannelPicker(true); }

function mpChanPickAll() {
  // Отметить всё, что в отборе: на сотне каналов это сто нажатий вручную.
  // Отметки по другим отборам НЕ снимаются — выбор копится, как и был.
  for (const id of MP_CHAN_SHOWN) if (!MP_PICKED.has(id)) toggleMpChannel(id);
}

function mpChanPickNone() {
  for (const id of MP_CHAN_SHOWN) if (MP_PICKED.has(id)) toggleMpChannel(id);
}

async function loadMpChannelPicker(force) {
  const box = document.getElementById('mpChannels');
  if (!box || (!force && box.dataset.loaded === '1')) return;
  if (force) box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/channels?limit=' + MP_CHAN_PAGE
                        + '&offset=' + MP_CHAN_OFFSET
                        + '&search=' + encodeURIComponent(MP_CHAN_Q));
    const chs = listOf(d,'channels');
    const chTotal = totalOf(d, chs);
    MP_CHAN_SHOWN = (MP_CHAN_OFFSET ? MP_CHAN_SHOWN : []).concat(
      chs.map(c => Number(c.id)).filter(Boolean));
    const note = document.getElementById('mpChanNote');
    if (note) {
      // min-height — не косметика: по ссылке в одну строку текста пальцем не
      // попасть, и это стережёт test_miniapp_glyph_tap_targets.
      const act = (fn, t) => ` · <span role="button" tabindex="0" style="display:inline-block;min-height:30px;line-height:30px;color:var(--blue);cursor:pointer" onclick="${fn}">${t}</span>`;
      note.innerHTML = chs.length
        ? 'Показано ' + num(chs.length) + ' из ' + num(chTotal)
          + (MP_CHAN_Q ? ' по запросу «' + esc(MP_CHAN_Q) + '»' : '')
          + act('mpChanPickAll()', 'отметить все') + act('mpChanPickNone()', 'снять')
        : '';
    }
    if (!chs.length && !MP_CHAN_OFFSET) {
      // Пустой поиск и отсутствие каналов — разные ответы.
      box.innerHTML = MP_CHAN_Q
        ? empty('🔍','Ничего не нашлось','По запросу «' + esc(MP_CHAN_Q) + '» каналов нет')
        : empty('📢','Нет каналов','Создайте канал в «Фабрике каналов» или импортируйте');
      box.dataset.loaded = '1';
      return;
    }
    const pageHtml = chs.map(function(c){ return '' +
      '<div class="row tap" onclick="toggleMpChannel('+c.id+')">' +
        '<div class="row-ico" id="mpc-'+c.id+'" style="background:rgba(96,165,250,.16)">📢</div>' +
        '<div class="row-body">' +
          '<div class="row-name">'+esc(c.title||c.username||c.id)+'</div>' +
          '<div class="row-val">'+(c.username?'@'+esc(c.username)+' · ':'')+((c.member_count||c.members_count||0).toLocaleString('ru-RU'))+' подп.</div>' +
        '</div></div>'; }).join('');
    const more = moreBtn(MP_CHAN_SHOWN.length, chTotal, 'mpChanMore()');
    box.innerHTML = (MP_CHAN_OFFSET ? box.innerHTML.replace(/<div style="margin[^"]*">[\s\S]*$/, '') : '') + pageHtml + more;
    // Отметки переживают поиск и догрузку: MP_PICKED хранит id, а не строки.
    for (const id of MP_CHAN_SHOWN) {
      if (!MP_PICKED.has(id)) continue;
      const ico = document.getElementById('mpc-' + id);
      if (ico) { ico.textContent = '✅'; ico.style.background = 'rgba(52,211,153,.16)'; }
    }
    box.dataset.loaded = '1';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить каналы'), 'loadMpChannelPicker()');
  }
}

function toggleMpChannel(id) {
  const ico = document.getElementById('mpc-'+id);
  if (MP_PICKED.has(id)) { MP_PICKED.delete(id); if(ico){ico.textContent='📢';ico.style.background='rgba(96,165,250,.16)';} }
  else { MP_PICKED.add(id); if(ico){ico.textContent='✅';ico.style.background='rgba(52,211,153,.16)';} }
  const c = document.getElementById('mpPickCount'); if (c) c.textContent = MP_PICKED.size;
}

async function sendMassPublish() {
  const text = document.getElementById('mpText').value.trim();
  const delay = parseInt(document.getElementById('mpDelay').value);
  const scope = document.getElementById('mpScope') ? document.getElementById('mpScope').value : 'all';
  const projectId = scope === 'project' ? MP_PROJECT_ID : null;
  const projectChannelId = projectId ? MP_PROJECT_CHANNEL_ID : null;
  const canary = scope === 'all' ? Math.max(0, parseInt(document.getElementById('mpCanary')?.value)||0) : 0;
  const errEl = document.getElementById('mpErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст'; errEl.style.display='block'; return; }
  let pickedIds = null;
  if (scope === 'pick') {
    pickedIds = [...MP_PICKED];
    if (!pickedIds.length) { errEl.textContent='Отметьте хотя бы один канал'; errEl.style.display='block'; return; }
  }
  const projectTargets = scope === 'project' ? [...MP_SAMPLE] : [];
  if (scope === 'project' && (!projectId || !projectTargets.length)) {
    errEl.textContent='Загрузите список каналов проекта';
    errEl.style.display='block';
    return;
  }
  if (scope !== 'pick' && MP_TOTAL === 0) {
    errEl.textContent='Публиковать некуда: ни одного вашего канала не найдено. Создайте канал в «Фабрике каналов» или импортируйте существующие.';
    errEl.style.display='block'; return;
  }
  // Расписание: datetime-local — локальное время; в UTC ISO для бэка. Должно быть
  // в будущем.
  let scheduled_for = null;
  const _schRaw = document.getElementById('mpSchedule')?.value;
  if (_schRaw) {
    const _d = new Date(_schRaw);
    if (isNaN(_d.getTime())) { errEl.textContent='Некорректное время'; errEl.style.display='block'; return; }
    if (_d.getTime() <= Date.now()) { errEl.textContent='Время публикации должно быть в будущем'; errEl.style.display='block'; return; }
    scheduled_for = _d.toISOString();
  }
  // Повтор: минуты в бэк, а в подтверждение — подпись самого варианта
  // («каждый день»): пересчёт из минут уже давал однажды «каждые 1 дн.».
  const _repMin = parseInt(document.getElementById('mpRepeat')?.value || '0') || 0;
  const _repLbl = (() => {
    const e = document.getElementById('mpRepeat');
    return (_repMin > 0 && e && e.selectedIndex >= 0)
      ? (e.options[e.selectedIndex].textContent || '').trim().toLowerCase() : '';
  })();
  const _repCount = _repMin > 0 ? (parseInt(document.getElementById('mpRepeatCount')?.value || '0') || 0) : 0;
  const _imgPrompt = (document.getElementById('mpImagePrompt')?.value || '').trim();
  const _imgWrap = document.getElementById('mpImageWrap');
  if (_imgPrompt && _imgWrap?.dataset.aiAvailable !== 'yes') {
    if (_imgWrap) _imgWrap.style.display = '';
    errEl.textContent = 'Генерация картинок не подключена. Очистите описание, если хотите продолжить без ИИ-картинки.';
    errEl.style.display = 'block'; return;
  }
  // Своё медиа (фото/видео/файл) — по одной ссылке на строку; несколько = альбом.
  // Сервер проверяет ссылки SSRF-гардом, здесь — только явные ошибки ввода, чтобы
  // не ставить операцию, которая всё равно отобьётся.
  const _mediaUrls = mpMediaUrls();
  if (_mediaUrls.length && _imgPrompt) {
    errEl.textContent = 'Нельзя задать и своё медиа, и описание ИИ-картинки. Оставьте что-то одно.';
    errEl.style.display = 'block'; return;
  }
  if (_mediaUrls.length > 10) {
    errEl.textContent = 'В альбом помещается до 10 файлов. Уберите лишние ссылки.';
    errEl.style.display = 'block'; return;
  }
  const _badMedia = _mediaUrls.find(u => !/^https:\/\//i.test(u));
  if (_badMedia) {
    errEl.textContent = 'Ссылка на медиа должна начинаться с https:// — проверьте: ' + _badMedia.slice(0, 60);
    errEl.style.display = 'block'; return;
  }
  const _mediaNote = _mediaUrls.length
    ? '\n\nМедиа: ' + (_mediaUrls.length > 1 ? _mediaUrls.length + ' ' + plural(_mediaUrls.length, 'файл альбомом', 'файла альбомом', 'файлов альбомом') : '1 файл') + ', текст станет подписью.'
    : '';
  const _repNote = (_repMin > 0 ? '\n\nПовтор: ' + _repLbl
      + (_repCount > 0 ? ', всего ' + _repCount + ' ' + plural(_repCount, 'раз', 'раза', 'раз') : '')
      + '. Останавливается в «Очереди операций».' : '')
    + _mediaNote
    + (_imgPrompt ? '\n\nКартинка: нарисует ИИ по описанию' + (document.getElementById('mpImageRequired')?.checked ? ', без неё пост не уйдёт.' : '. Не получится — пост уйдёт текстом.') : '');
  // Совет редактора: повтор недавнего поста и правила канала. Это подсказка,
  // а не запрет — она дописывается в подтверждение, решает человек.
  const _edBox = document.getElementById('mpEditorial');
  if (_edBox) _edBox.innerHTML = '';
  let edNote = '';
  // Пока редактор смотрит текст, кнопка занята: иначе второе нажатие
  // запускает второй круг проверки и два подтверждения подряд.
  const _mpB = document.getElementById('mpBtn');
  if (_mpB) { _mpB.disabled = true; _mpB.textContent = '✍️ Редактор смотрит текст…'; }
  let _edR = null;
  try {
    _edR = (typeof editorialReviewForConfirm === 'function') ? await editorialReviewForConfirm(text) : null;
  } finally {
    if (_mpB) { _mpB.disabled = false; renderMpBtn(); }
  }
  if (_edR && _edR.needs_review && (_edR.reasons||[]).length) {
    if (_edBox) _edBox.innerHTML = editorialAdviceHtml(_edR);
    edNote = '✍️ Редактор советует проверить:\n' + _edR.reasons.map(function(x){return '• '+x;}).join('\n') + '\n\n';
  }
  // Канарейка: публикуем в первые N каналов (backend поддерживает channel_ids).
  // Полная публикация во ВСЕ каналы необратима → подтверждение, которое обязано
  // назвать число адресатов. Раньше оно спрашивало «во ВСЕ ваши каналы?», и
  // человек подтверждал, не зная, три их или триста.
  let channel_ids = null;
  if (projectId) {
    const when = scheduled_for ? '\nЗапуск: '+dt(scheduled_for) : '';
    if (!(await askConfirm(edNote+'Опубликовать в '+num(projectTargets.length)+' '+plural(projectTargets.length,'канале','каналах','каналах')+' проекта?\n\n'
        + _mpChList(projectTargets, 12) + when + _repNote))) return;
    channel_ids = projectTargets.map(channel => channel.channel_id_text ?? channel.channel_id);
  } else if (scope === 'pick') {
    // Ручной выбор каналов (поглощённый «Быстрый пост»): публикуем ровно в
    // отмеченные. Канарейка тут не нужна — набор и так ограничен вручную.
    const when = scheduled_for
      ? '\n\nЗапуск: '+dt(scheduled_for)+'. До этого операцию можно отменить в «Очереди операций».'
      : '\n\nПосле старта публикацию нельзя отменить.';
    if (!(await askConfirm(edNote+'Опубликовать в '+num(pickedIds.length)+' '+plural(pickedIds.length,'выбранный канал','выбранных канала','выбранных каналов')+'?'+when+_repNote))) return;
    channel_ids = pickedIds;
  } else if (canary > 0) {
    let targets;
    try {
      // Берём адресатов ровно из того набора, в который уйдёт полная публикация.
      // Раньше тест брал их из /channels — списка шире: он добавляет каналы
      // экосистем и рабочих пространств, которых массовая публикация не
      // касается, так что «тест» проверял не тот набор.
      targets = await api('/api/miniapp/mass_publish/targets?sample='+canary);
    } catch(e) { errEl.textContent='Не удалось загрузить каналы: '+errRu(e,''); errEl.style.display='block'; return; }
    MP_TOTAL = Number(targets.total||0);
    const sample = targets.sample||[];
    const ids = sample.map(c=>c.channel_id).filter(x=>x!=null);
    if (!ids.length) { errEl.textContent='Нет каналов для теста'; errEl.style.display='block'; return; }
    if (canary >= MP_TOTAL) {
      // Полная публикация под видом канарейки: раньше она так и уходила, а тост
      // рапортовал «🐤 Тест-публикация».
      errEl.textContent = 'У вас '+MP_TOTAL+' '+plural(MP_TOTAL,'канал','канала','каналов')
        + ', а тест запрошен на '+canary+' — это публикация во все. Уменьшите число или поставьте 0.';
      errEl.style.display='block';
      renderMpCanaryNote();
      return;
    }
    if (!(await askConfirm(edNote+'Тест-публикация в '+ids.length+' '+plural(ids.length,'канал','канала','каналов')+':\n\n'
        + _mpChList(sample, 6) + '\n\nОстальные '+(MP_TOTAL-ids.length)+' не затронуты. Отменить публикацию после старта нельзя.'+_repNote))) return;
    channel_ids = ids;
  } else {
    const whereTo = (MP_TOTAL != null && MP_TOTAL > 0)
      ? 'во все ваши каналы — их '+num(MP_TOTAL)+' '+plural(MP_TOTAL,'канал','канала','каналов')
      : 'во ВСЕ ваши каналы (узнать их число не удалось)';
    const when = scheduled_for
      ? '\n\nЗапуск: '+dt(scheduled_for)+'. До этого момента операцию можно отменить в «Очереди операций».'
      : '\n\nПосле старта публикацию нельзя отменить. Совет: сначала протестируйте на нескольких.';
    // Отложенная публикация раньше уходила вообще без подтверждения: достаточно
    // было заполнить дату — и пост уезжал во все каналы с одного нажатия.
    if (!(await askConfirm(edNote+'Опубликовать '+whereTo+'?'+when+_repNote))) return;
  }
  const btn = document.getElementById('mpBtn');
  btn.disabled=true; btn.textContent='⏳ Добавление в очередь...';
  try {
    const payload = {text, delay};
    if (channel_ids) payload.channel_ids = channel_ids;
    if (projectId) payload.project_id = projectId;
    if (projectChannelId !== null) payload.project_channel_id = projectChannelId;
    { const _p=document.getElementById('mpPillar'); if (_p && _p.value) payload.pillar = _p.value; }
    if (scheduled_for) payload.scheduled_for = scheduled_for;
    if (_repMin > 0) payload.repeat_interval_min = _repMin;
    if (_repMin > 0 && _repCount > 0) payload.repeat_count = _repCount;
    if (_imgPrompt) {
      payload.media_prompt = _imgPrompt;
      if (document.getElementById('mpImageRequired')?.checked) payload.require_media = true;
    }
    if (_mediaUrls.length) payload.media_urls = _mediaUrls;
    const d = await api('/api/miniapp/mass_publish', {method:'POST', body: JSON.stringify(payload)});
    document.getElementById('mpText').value='';
    document.getElementById('mpLen').textContent='0';
    { const _md=document.getElementById('mpMedia'); if(_md) _md.value=''; renderMpMediaNote(); }
    { const _s=document.getElementById('mpSchedule'); if(_s) _s.value=''; }
    { const _r=document.getElementById('mpRepeat'); if(_r) _r.value='0'; }
    { const _rc=document.getElementById('mpRepeatCount'); if(_rc) _rc.value=''; }
    renderMpRepeatCount();
    { const _ip=document.getElementById('mpImagePrompt'); if(_ip) _ip.value=''; }
    { const _ir=document.getElementById('mpImageRequired'); if(_ir) _ir.checked=false; }
    renderMpImageNote();
    { const _e=document.getElementById('mpEditorial'); if(_e) _e.innerHTML=''; }
    tg.HapticFeedback?.notificationOccurred('success');
    const _when = scheduled_for ? (' на '+dt(scheduled_for)) : '';
    const _repToast = _repMin > 0 ? ' · 🔁 ' + _repLbl : '';
    toast((scheduled_for?'📅 Запланировано'+_when+' · ':(canary>0?'🐤 Тест-публикация · ':'✅ Публикация запущена · '))+d.total+' '+plural(d.total,'канал','канала','каналов')+' · операция #'+d.op_id+_repToast);
    { const _c=document.getElementById('mpCanary'); if(_c) _c.value='0'; }
    renderMpCanaryNote();
    loadMpOps();
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; renderMpBtn(); }
}

// ── Proxies ─────────────────────────────────────────────────────
function openProxies() {
  push('s-proxies');
  txt('proxyList', _spinnerHtml);
  loadProxies();
}

async function loadTransport() {
  const el = document.getElementById('transportStatus');
  if (!el) return;
  try {
    const r = await api('/api/miniapp/transport');
    const modeTxt = {ipv6:'🧬 свой IPv6 (уникальный IP)', cf_relay:'☁️ CF-релей (общий IP)', direct:'➡️ прямое (IP датацентра)'}[r.default_mode_for_naked] || '—';
    el.innerHTML = `Сейчас для аккаунтов без прокси: <b>${modeTxt}</b>.`
      + `<br><span style="opacity:.7">Прокси: ${r.proxies||0} · аккаунтов на прокси: ${r.accounts_with_proxy||0}`
      + (r.ipv6_subnet ? ` · IPv6: <code>${esc(r.ipv6_subnet)}</code>` : '') + `</span>`;
    const inp = document.getElementById('ipv6Subnet');
    if (inp && r.ipv6_subnet && !inp.value) inp.value = r.ipv6_subnet;
  } catch(e) { el.innerHTML = '<span style="color:var(--hint)">Не удалось узнать способ выхода в сеть: '+esc(errRu(e))+'</span>'; }
}

async function detachAllProxies() {
  if (!await askConfirm('Отвязать прокси у ВСЕХ аккаунтов и работать напрямую (без прокси)?\n\nАккаунты будут подключаться с реального IP сервера. Приоритет: свой IPv6 → CF-релей → прямое. Внимание: сессию, созданную через прокси, нельзя использовать с двух IP одновременно.')) return;
  try {
    const r = await api('/api/miniapp/accounts/mass', {method:'POST',
      body: JSON.stringify({op:'detach_proxy', select_all_filtered:true, filter:'all'})});
    toast(`✅ Прокси отвязан у ${r.count||0} аккаунтов — работают напрямую`);
    loadTransport();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,140)); }
}

async function saveIpv6Subnet() {
  const subnet = (document.getElementById('ipv6Subnet').value||'').trim();
  if (subnet && !await askConfirm(`Включить свой IPv6 (${subnet}) для аккаунтов без прокси? Сработает только если у сервера есть маршрутизируемая подсеть IPv6 и включён режим ядра AnyIP.`)) return;
  const btn = document.getElementById('ipv6SaveBtn');
  if (btn) { btn.disabled=true; btn.textContent='💾 …'; }
  try {
    const r = await api('/api/miniapp/transport/ipv6', {method:'POST', body: JSON.stringify({subnet})});
    toast(r.ipv6_subnet ? `✅ IPv6 включён: ${r.ipv6_subnet}` : '✅ IPv6 выключен');
    loadTransport();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,140)); }
  finally { if(btn){ btn.disabled=false; btn.textContent='💾 Сохранить IPv6-подсеть'; } }
}

// Счётчики парка над списком. Числа — серверные по всему парку (counts), а не
// по загруженной странице; без них — «—», а не цифра со страницы.
function _renderProxyKpi(d, total) {
  const c = d && d.counts && d.counts.alive != null ? d.counts : null;
  if (!total) { txt('proxyKpi', ''); return; }
  const card = (ico, val, lbl, f, color) =>
    `<div class="kpi-card" role="button" tabindex="0" style="cursor:pointer" onclick="openProxyPool('${f}')">`
    + `<div class="kpi-val"${color ? ' style="color:var(--' + color + ')"' : ''}>${esc(String(val))}</div>`
    + `<div class="kpi-lbl">${ico} ${esc(lbl)}</div></div>`;
  txt('proxyKpi',
    card('🔎', num(total), 'Всего', 'all')
    + card('🟢', c ? num(c.alive) : '—', 'Живых', 'alive', 'green')
    + card('🔴', c ? num(c.dead) : '—', 'Мёртвых', 'dead', 'red')
    + card('⏱', c && c.avg_latency != null ? c.avg_latency + 'мс' : '—', 'Задержка', 'all'));
}

async function loadBudgetRadar(more) {
  if (!more) { PXB_ROWS = []; PXB_TOTAL = null; }
  try {
    const d = await api('/api/miniapp/budget_radar?offset=' + PXB_ROWS.length);
    PXB_ROWS = PXB_ROWS.concat(listOf(d, 'leaks'));
    PXB_TOTAL = (d && d.leak_count != null) ? d.leak_count : PXB_ROWS.length;
    PXB_SUM = d;
    _pxBudgetRender();
  } catch (e) {
    txt('pxBudget', errHtml(errRu(e, 'Экономика парка не посчиталась'), 'loadBudgetRadar()'));
  }
}

function _pxBudgetRender() {
  const d = PXB_SUM || {}, cur = d.currency || '';
  const money = x => num(Math.round(Number(x) || 0)) + (cur ? ' ' + cur : '');
  const burned = d.burned || {};
  // Итоги считаются по ВСЕМУ списку на сервере, а не по показанной странице:
  // иначе «теряете N в месяц» менялось бы от того, долистал ли владелец.
  let out = UI.stats([
    // `tone` у UI.stat нет — лишний ключ молча ничего не делает; состояние
    // говорим подписью.
    {ico: '💸', label: 'Впустую в месяц', value: money(d.monthly_waste),
     sub: (d.monthly_waste > 0 ? 'платите и не получаете' : 'чисто')},
    {label: 'В год', value: money(d.annual_waste)},
    {label: 'Утечек', value: num(PXB_TOTAL || 0)},
    {label: 'Прокси в парке', value: num(d.proxies_total || 0)},
  ]);
  if (burned.count) {
    out += `<div class="lst"><div class="row"><div class="row-body">
      <div class="row-name">🔥 Сгоревшие регистрации: ${num(burned.count)}</div>
      <div class="row-val" style="white-space:normal">умерли в первые ${num(burned.days)} ${plural(burned.days,'день','дня','дней')} жизни за последние ${num(burned.window)} ${plural(burned.window,'день','дня','дней')} — это ${money(burned.cost)}</div>
    </div></div></div>`;
  }
  if (!PXB_ROWS.length) {
    out += `<div class="lst"><div class="row"><div class="row-body">
      <div class="row-name">✅ Напрасных трат не нашлось</div>
      <div class="row-val" style="white-space:normal">Каждый прокси парка везёт хотя бы один работающий аккаунт.</div>
    </div></div></div>`;
  } else {
    out += '<div class="lst">' + PXB_ROWS.map(r => `
      <div class="row">
        <div class="row-body">
          <div class="row-name">${esc(r.label || 'утечка')} · ${esc(r.proxy || ('#' + (r.proxy_id || 0)))}</div>
          <div class="row-val">аккаунтов ${num(r.assigned_total || 0)}, из них мёртвых ${num(r.assigned_dead || 0)} · ${money(r.monthly_waste)} в месяц</div>
          <div class="row-val" style="white-space:normal;color:var(--hint)">💡 ${esc(r.fix || '')}</div>
        </div>
        ${r.proxy_id ? `<div class="row-right"><button class="btn btn-s" style="padding:5px 9px;font-size:var(--fs-sm)" aria-label="История проверок прокси"
          onclick="pxHistory(${Number(r.proxy_id)}, '${escJs(String(r.proxy || ''))}')">🕘</button></div>` : ''}
      </div>`).join('') + '</div>'
      + moreBtn(PXB_ROWS.length, PXB_TOTAL, 'loadBudgetRadar(1)');
  }
  txt('pxBudget', out);
}

async function loadProxies() {
  loadCfPoolStatus(); loadTransport(); loadBudgetRadar();
  try {
    const d = await api('/api/miniapp/proxies?limit='+PROXY_PICK_LIMIT+'&offset=0');
    const items = d.proxies||[];
    // Число в шапке считалось по странице и называло её всем парком.
    const totalProxies = (d.total != null) ? d.total : items.length;
    txt('m-proxy-cnt', totalProxies ? totalProxies+' прокси' : 'Нет прокси');
    _renderProxyKpi(d, totalProxies);
    if (!items.length) { txt('proxyList', empty('🌐','Нет прокси','Добавьте SOCKS5/HTTP прокси',{label:'➕ Добавить прокси',fn:'openProxyModal()'})); return; }
    // Числа на кнопках — ПО ВСЕМУ парку (d.counts считает их запросом), а не
    // по загруженной странице. Раньше три `items.filter(...)` считали по
    // странице, и у владельца с парком больше потолка (ручка отдаёт максимум
    // 1000) кнопка «Переселить с мёртвых» могла вообще не показаться при
    // живых мёртвых прокси: её видимость стоит на этих же числах. Если
    // агрегат недоступен (лаг миграции — сервер тогда отдаёт только total),
    // честно падаем на страницу.
    const _pc = (d && d.counts) || {};
    PROXY_SCALE = _pc;
    const backupCount = _pc.backup != null ? Number(_pc.backup)
      : items.filter(p=>p.is_backup).length;
    // Переселение показываем, только когда есть куда и откуда: failover умеет
    // лишь прокси, помеченные резервными, и у пользователя без резерва
    // аккаунты с мёртвого прокси просто стояли.
    const deadCount = _pc.dead != null ? Number(_pc.dead)
      : items.filter(p=>p.is_alive===false).length;
    const liveCount = _pc.alive != null ? Number(_pc.alive)
      : items.filter(p=>p.is_alive!==false).length;
    const failoverBar = `<div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap">
        <button class="btn btn-p" style="flex:1 1 45%" onclick="runProxyFailover()">🛟 Failover (резерв: ${backupCount})</button>
        ${((_pc.evacuable!=null?_pc.evacuable:(deadCount&&liveCount?1:0))&&liveCount)?`<button class="btn btn-s" style="flex:1 1 45%" onclick="evacuateDeadProxies()">🚚 Переселить с мёртвых (${num(_pc.evacuable!=null?_pc.evacuable:deadCount)} ${_pc.evacuable!=null?plural(_pc.evacuable,'аккаунт','аккаунта','аккаунтов'):'прокси'})</button>`:''}
      </div>`;
    txt('proxyList', failoverBar + items.map(p=>{
      const alive = p.is_alive===true?'🟢':p.is_alive===false?'🔴':'⚪';
      const type = (p.proxy_type||'socks5').toUpperCase();
      const host = (p.proxy_url||'').split('@').pop();
      const checkedAt = p.last_check?' · '+ago(p.last_check):'';
      const backupBadge = p.is_backup?' 🛟':'';
      const backupIco = p.is_backup?'🛟':'⚪';
      // Сколько аккаунтов на прокси — это и срочность («мёртвый с 12 аккаунтами»
      // против «мёртвого запасного без единого»), и причина будущего отказа
      // удаления: назначенный прокси не удаляется, пока назначение не снято.
      const accN = Number(p.acc_count||0);
      const accNote = accN ? ` · 👤 ${accN}` : '';
      const stranded = (p.is_alive===false && accN)
        ? `<div class="li-sub" style="color:var(--red)">🚨 ${accN} аккаунтов простаивают — переселите на живой прокси</div>`
        : '';
      // Устойчивость за неделю: «жив сейчас» ничего не говорит о том, падает
      // ли этот прокси каждый день. Нет истории — молчим, ноль проверок это
      // «не знаю», а не «всё хорошо».
      const st = p.stability;
      const stNote = !st ? '' : `<div class="li-sub" style="color:var(--${
        st.uptime>=99?'hint':st.uptime>=90?'orange':'red'})">За неделю ${st.uptime}% на связи${
        st.fails?` · ${st.fails} ${plural(st.fails,'срыв','срыва','срывов')}`:''}${
        st.worst_ms?` · худшая задержка ${st.worst_ms} мс`:''}</div>`;
      return `<div class="li">
        <div class="ava ava-blue">🌐</div>
        <div class="li-body">
          <div class="li-name">${esc(p.label||host||'Прокси #'+p.id)}${backupBadge}</div>
          <div class="li-sub wrap">${type} · ${alive} ${p.is_alive===true?'Работает':p.is_alive===false?'Не отвечает':'Не проверен'}${checkedAt}${accNote}</div>
          ${stranded}
          ${stNote}
        </div>
        <div class="li-right">
          <span class="icon-btn sm" role="button" tabindex="0" title="Резервный прокси" aria-label="Пометить прокси резервным" onclick="toggleProxyBackup(${p.id})">${backupIco}</span>
          <span class="icon-btn sm" role="button" tabindex="0" aria-label="Проверить прокси" onclick="checkProxy(${p.id},this)">🔄</span>
          <span class="icon-btn sm" role="button" tabindex="0" title="История проверок" aria-label="История проверок прокси" onclick="pxHistory(${Number(p.id)}, '${escJs(p.label||host||('Прокси #'+p.id))}')">🕘</span>
          <span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить прокси" onclick="deleteProxy(${p.id},${Number(p.acc_count||0)}, this)">🗑</span>
        </div>
      </div>`;
    }).join(''));
  } catch(e) {
    txt('proxyList', errHtml(errRu(e),'loadProxies()'));
  }
}

async function toggleProxyBackup(id){
  try{
    const r=await api(`/api/miniapp/proxy/${id}/backup`,{method:'POST'});
    toast(r.is_backup?'🛟 Помечен резервным':'Снята пометка резерва');
    loadProxies();
  }catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function runProxyFailover(){
  // Failover умеет только прокси, помеченные резервными: без единого резерва
  // он проверит парк и не переведёт никого. Отказ до тапа честнее отчёта «0».
  const _fbk = Number(PROXY_SCALE.backup||0);
  if (!_fbk) { toast('🛟 Нет резервных прокси — переводить не на что. Пометьте прокси резервным (🛟 в строке).'); return; }
  const _fstr = Number(PROXY_SCALE.evacuable||0);
  if(!await askConfirm(`Проверить все прокси (${num(PROXY_SCALE.total||0)}) и перевести аккаунты с мёртвым прокси на резервные?\n\nРезервных прокси: ${num(_fbk)}.`
    + (_fstr?`\nСейчас на мёртвых прокси: ${num(_fstr)} ${plural(_fstr,'аккаунт','аккаунта','аккаунтов')}.`
            :'\nСейчас аккаунтов на мёртвых прокси нет — проверка может их найти.'))) return;
  toast('🛟 Проверяю прокси…');
  try{
    const r=await api('/api/miniapp/proxy/failover',{method:'POST'});
    const reassigned=(r.reassigned||[]).length;
    const stuck=(r.still_dead_no_backup||[]).length;
    let msg=`✅ Проверено: ${r.checked||0} · живых: ${r.healthy||0}`;
    if(reassigned) msg+=` · переведено на резерв: ${reassigned}`;
    if(stuck) msg+=` · без резерва: ${stuck}`;
    toast(msg);
    loadProxies();
  }catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function evacuateDeadProxies(){
  // Переселяются АККАУНТЫ, а не прокси, и только те, чей прокси сторож
  // подтвердил мёртвым стриком отказов. Называем это число до запуска.
  const _ev = PROXY_SCALE.evacuable;
  if (_ev === 0) { toast('🚚 Аккаунтов на подтверждённо мёртвых прокси нет — переселять некого.'); return; }
  if(!await askConfirm((_ev!=null?`Переселить ${num(_ev)} ${plural(_ev,'аккаунт','аккаунта','аккаунтов')} с мёртвых прокси на живые?`
                                 :'Перевести аккаунты с мёртвых прокси на живые?')
    + (_ev!=null?`\nЖивых прокси в пуле: ${num(PROXY_SCALE.pool_live||0)}.`:'')
    + '\n\nАккаунт на мёртвом прокси не работает вообще, поэтому переезд лучше простоя — но если живых прокси мало, изоляция по IP станет неполной.')) return;
  toast('🚚 Переселяю…');
  try{
    const r=await api('/api/miniapp/proxy/evacuate',{method:'POST'});
    toast('✅ '+(r.note||`Переселено: ${r.moved||0}`));
    // Про ухудшение изоляции говорим отдельно и не в общем потоке тостов.
    if(r.isolation_note) setTimeout(()=>toast(r.isolation_note.substring(0,180)), 1200);
    loadProxies();
  }catch(e){ toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

function openProxyModal() {
  document.getElementById('proxyUrl').value='';
  document.getElementById('proxyLabel').value='';
  document.getElementById('proxyErr').style.display='none';
  document.getElementById('proxyBtn').disabled=false;
  document.getElementById('proxyBtn').textContent='➕ Добавить';
  document.getElementById('proxyMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeProxyModal() { document.getElementById('proxyMbg').classList.remove('show'); }

async function saveProxy() {
  const url = document.getElementById('proxyUrl').value.trim();
  const label = document.getElementById('proxyLabel').value.trim();
  const errEl = document.getElementById('proxyErr');
  errEl.style.display='none';
  if (!url) { errEl.textContent='Введите URL прокси'; errEl.style.display='block'; return; }
  const btn = document.getElementById('proxyBtn');
  btn.disabled=true; btn.textContent='⏳ Добавление...';
  try {
    const r = await api('/api/miniapp/proxy', {method:'POST', body: JSON.stringify({proxy_url:url, label:label||null})});
    closeProxyModal();
    tg.HapticFeedback?.notificationOccurred('success');
    const d = r.detected;
    toast('✅ Прокси добавлен' + (d ? ' · ' + (d.ok ? _pxProto(d.scheme) : 'не ответил') : ''));
    loadProxies();
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='➕ Добавить'; }
}

// ── Добавление аккаунта в мини-аппе (импорт сессий) ─────────────
function closeAccImportModal() {
  accStopQrPoll();
  if(typeof accPhoneAutoStop==='function') accPhoneAutoStop();
  document.getElementById('accImportMbg').classList.remove('show');
}

// ── Способы входа в аккаунт (строка / номер / QR) ───────────────
function _accErr(msg){ const e=document.getElementById('accImportErr'); if(!msg){e.style.display='none';return;} e.textContent=msg; e.style.display='block'; }

function _accProxy(){ const sel=document.getElementById('accImportProxy'); const opt=sel.options[sel.selectedIndex]; return { id: sel.value||null, url:(opt&&opt.dataset&&opt.dataset.url)||null }; }

// Создать НОВЫЙ прокси прямо в форме импорта: сохраняем в список пользователя и
// сразу выбираем — чтобы он закрепился за аккаунтом при любом способе входа
// (строка/номер/QR/файл), а не только при импорте строк сессий.
async function addAccImportProxy(){
  const inp=document.getElementById('accImportProxyNew');
  const url=(inp.value||'').trim();
  if(!url){ _accErr('Вставьте URL прокси'); return; }
  // Формат проверяет сервер (services/proxy_format): он принимает и строки
  // поставщиков без схемы и называет причину отказа по-русски.
  if(!/:\d|proxy\?/i.test(url)){ _accErr('Нужен порт: host:port:login:pass'); return; }
  const btn=document.getElementById('accImportProxyAddBtn'); btn.disabled=true; btn.textContent='…';
  try{
    const r=await api('/api/miniapp/proxy',{method:'POST',body:JSON.stringify({proxy_url:url})});
    if(!r||!r.ok||!r.id){ _accErr('Не удалось добавить прокси'); return; }
    const sel=document.getElementById('accImportProxy');
    let o=Array.from(sel.options).find(x=>x.value===String(r.id));
    if(!o){ o=document.createElement('option'); o.value=String(r.id); o.dataset.url=url; o.textContent=(url.split('@').pop()); sel.appendChild(o); }
    else { o.dataset.url=url; }
    sel.value=String(r.id);
    inp.value=''; _accErr('');
    tg.HapticFeedback?.notificationOccurred?.('success');
  }catch(e){ _accErr(errRu(e,'Ошибка сети при добавлении прокси')); }
  finally{ btn.disabled=false; btn.textContent='+ Добавить'; }
}

function _accDone(r){
  accStopQrPoll(); accPhoneAutoStop();
  // Сюда приходят только входы по одному аккаунту (номер, QR, 2FA): файлы
  // и архивы идут пачкой (screens/accounts_list.js) со своим итогом.
  const res=document.getElementById('accImportResult');
  res.innerHTML = '<div style="color:var(--green)">✅ Аккаунт добавлен'+(r&&r.username?(' @'+esc(r.username)):'')+'</div>';
  res.style.display='block';
  tg.HapticFeedback?.notificationOccurred('success'); toast('✅ Аккаунт добавлен');
  if (typeof loadAccounts==='function') loadAccounts(); else if (typeof loadTab==='function') loadTab('accounts');
  setTimeout(closeAccImportModal, 1100);
}

// Вход по номеру ───────────────────────────────────────
// Номер принимаем в ЛЮБОМ виде: с пробелами/дефисами/скобками, с «+» или без.
// Оставляем только цифры и вешаем один «+» — так же нормализует бэкенд.
function normalizePhone(raw){
  const digits=(raw||'').replace(/\D/g,'');
  return (digits.length>=7 && digits.length<=15) ? ('+'+digits) : null;
}

// Повторный запрос кода ──────────────────────────────────
// Telegram не всегда присылает код с первого раза. Одиночный повтор — кнопкой;
// непрерывный — автоповтором, который сам пейсится по timeout из ответа и
// останавливается на FloodWait (чтобы не усугублять ограничение).
function _accResendNote(msg){ const n=document.getElementById('accPhoneResendNote'); if(n&&msg) n.textContent=msg; }

// Админ-регулировка темпа автоповтора: запросов в минуту (1–60). Сохраняем в
// localStorage. Пусто/невалидно → 0 (осторожный режим по умолчанию).
function _accSaveRpm(){
  const inp=document.getElementById('accPhoneRpm'); if(!inp) return;
  const n=parseInt(inp.value,10);
  try{
    if(Number.isFinite(n)&&n>=1) localStorage.setItem('acc_resend_rpm',String(n));
    else localStorage.removeItem('acc_resend_rpm');
  }catch(_){}
}

function _accResendRpm(){
  try{ const n=parseInt(localStorage.getItem('acc_resend_rpm'),10);
       return (Number.isFinite(n)&&n>=1)?n:0; }catch(_){ return 0; }  // без верхнего потолка
}

// Пауза до следующего запроса. Админ задал запросов/мин → РОВНО 60/rpm, без
// искусственного пола: сколько указал — столько и исполняем (ограничение темпа
// дальше держит только реальный FloodWait от Telegram). Пусто → рекомендация
// Telegram (timeout), но не чаще раза в 15 с.
function _accResendDelayMs(serverTimeout){
  const rpm=_accResendRpm();
  if(rpm>0) return Math.round(60000/rpm);
  return Math.max((serverTimeout||0),15)*1000;
}

async function submitAccImport() {
  const raw=document.getElementById('accImportText').value.trim();
  const sel=document.getElementById('accImportProxy');
  let proxyId=sel.value||null;                         // закрепим за аккаунтом
  // Адрес выбранного прокси не присылаем: сервер берёт его из хранилища по id
  // и через него же проверяет сессию. Сырой URL уходит только в одном случае —
  // пользователь вставил НОВЫЙ прокси и не нажал «Добавить»; тогда
  // import_sessions сам создаст user_proxy и закрепит его.
  let proxyUrl=null;
  const newProxy=(document.getElementById('accImportProxyNew').value||'').trim();
  if(!proxyId && newProxy){ proxyUrl=newProxy; }
  const err=document.getElementById('accImportErr'); err.style.display='none';
  const res=document.getElementById('accImportResult'); res.style.display='none';
  if (!raw) { err.textContent='Вставьте хотя бы одну строку сессии'; err.style.display='block'; return; }
  const btn=document.getElementById('accImportBtn');
  btn.disabled=true; btn.textContent='⏳ Проверяю и импортирую…';
  try {
    const r=await api('/api/miniapp/import_sessions', {method:'POST', body: JSON.stringify({sessions:raw, proxy_url:proxyUrl, proxy_id:proxyId})});
    const imp=r.imported||0, fail=r.failed||0;
    const errs=(r.errors||[]).slice(0,8);
    // Честный итог: сколько реально добавлено/провалено + причины (см. правило
    // «рапорт об успехе без эффекта»).
    let html=`<div style="color:${imp?'var(--green)':'var(--hint)'}">✅ Импортировано: <b>${imp}</b></div>`;
    // Тот же аккаунт с новой сессией — не новый аккаунт и не ошибка: сессия
    // обновлена у уже подключённого, дубль не создан.
    if (r.updated) html+=`<div style="color:var(--hint)">🔄 Обновлена сессия у подключённых: <b>${r.updated}</b></div>`;
    if (fail) html+=`<div style="color:var(--red)">✕ Не удалось: <b>${fail}</b></div>`;
    // Изоляция по IP — итог, который раньше нигде не показывался: партия
    // садилась за один выход, и человек узнавал об этом только из отдельного
    // аудита прокси, если вообще открывал его.
    const iso=r.isolation;
    if (imp && iso) {
      html += iso.proxies_used
        ? `<div style="margin-top:6px;opacity:.85">🔌 Разложено по прокси: <b>${iso.proxies_used}</b>${iso.without_proxy?` · без прокси: <b>${iso.without_proxy}</b>`:''}</div>`
        : `<div style="margin-top:6px;opacity:.85">🔌 Все аккаунты без прокси — выходят с общего IP сервера</div>`;
    }
    if (r.isolation_note) html+=`<div style="margin-top:6px;padding:8px 10px;background:var(--bg2);border-left:3px solid var(--orange,#f59e0b);border-radius:6px;font-size:var(--fs-sm);line-height:1.4">${esc(r.isolation_note)}</div>`;
    if (errs.length) html+=`<div style="margin-top:6px;opacity:.8">${errs.map(e=>'• '+esc(e)).join('<br>')}</div>`;
    res.innerHTML=html; res.style.display='block';
    if (imp) {
      tg.HapticFeedback?.notificationOccurred('success');
      toast('✅ Добавлено аккаунтов: '+imp);
      if (typeof loadAccounts==='function') loadAccounts(); else if (typeof loadTab==='function') loadTab('accounts');
      try { loadOnboarding(); } catch(_) {}   // закрывает шаг «Подключить аккаунты»
      // Не закрываем окно, если есть что сказать про изоляцию: предупреждение
      // об общем IP важнее скорости закрытия.
      if (!fail && !r.isolation_note) setTimeout(closeAccImportModal, 900);
    } else {
      tg.HapticFeedback?.notificationOccurred('error');
    }
  } catch(e) {
    err.textContent='Ошибка: '+errRu(e,'не удалось импортировать'); err.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='➕ Импортировать'; }
}

// accN — сколько аккаунтов на этом прокси. Сервер такое удаление всё равно не
// пропустит (409: аккаунты ушли бы напрямую и рискуют AUTH_KEY_DUPLICATED), но
// объяснить это лучше ДО тапа, а не отказом после.
async function deleteProxy(id, accN, _el) {
  accN = Number(accN||0);
  if (accN) {
    await showInfo(`Прокси назначен ${accN} аккаунт(ам) — удалить его нельзя.\n\n`
      + `Сначала снимите назначение («Снять прокси» в карточке аккаунта) или переселите `
      + `аккаунты на живой прокси, иначе они уйдут напрямую с общего IP.`);
    return;
  }
  if (!await confirmDelete('Удалить прокси', _el, 'Действие необратимо.')) return;
  try {
    await api('/api/miniapp/proxy/'+id, {method:'DELETE'});
    toast('✅ Удалено'); loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function exportProxies() {
  try {
    const r = await api('/api/miniapp/proxy/export?format=json');
    const list = r.proxies||[];
    if (!list.length) { toast('✅ Нет прокси для экспорта'); return; }
    const header = ['ID','Метка','URL (маска)','Тип','Гео','Активен','Живой','Проверен','Резерв','Назначен аккаунтам'];
    const rows = [header].concat(list.map(p=>[
      p.id, p.label||'', p.url||'', p.type||'', p.geo||'',
      p.active?'да':'нет', (p.alive==null?'?':(p.alive?'да':'нет')),
      p.last_check||'', p.backup?'да':'нет', p.assigned||0
    ]));
    const csv = rows.map(r=>r.map(c=>'"'+String(c).replace(/"/g,'""')+'"').join(',')).join('\n');
    const blob = new Blob(['﻿'+csv], {type:'text/csv;charset=utf-8'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'proxies_'+new Date().toISOString().slice(0,10)+'.csv';
    a.click(); URL.revokeObjectURL(a.href);
    toast(`📤 Экспортировано: ${list.length}`);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function cleanupDeadProxies() {
  // Удаляются только мёртвые И НЕ назначенные: подпись называла всех мёртвых,
  // а у владельца, чьи мёртвые прокси все заняты аккаунтами, операция ничего
  // не делала и объясняла это уже постфактум.
  const _df = PROXY_SCALE.dead_free, _da = Number(PROXY_SCALE.dead_assigned||0);
  if (_df === 0) {
    toast(_da ? `🧹 Все мёртвые прокси (${num(_da)}) назначены аккаунтам — удалять нечего. Сначала «Переселить с мёртвых».`
              : '🧹 Подтверждённо мёртвых прокси нет. Сначала стоит «Проверить все».');
    return;
  }
  if (!await askConfirm((_df!=null?`Удалить ${num(_df)} подтверждённо ${plural(_df,'мёртвый прокси','мёртвых прокси','мёртвых прокси')}?`
                                 :'Удалить подтверждённо мёртвые прокси?')
    + (_da?`\nЕщё ${num(_da)} мёртвых назначены аккаунтам и НЕ трогаются.`:'\nНазначенные аккаунтам и непроверенные НЕ трогаются.')
    + '\nСначала стоит «Проверить все».')) return;
  try {
    const r = await api('/api/miniapp/proxy/cleanup_dead', {method:'POST'});
    let msg = `🧹 Удалено: ${r.removed||0}`;
    if (r.skipped_assigned) msg += ` · пропущено (назначены): ${r.skipped_assigned}`;
    toast(msg);
    loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleProxyStats() {
  const box = document.getElementById('proxyStatsBox');
  if (box.style.display !== 'none') { box.style.display='none'; return; }
  box.style.display='block';
  box.innerHTML = _spinnerHtml;
  try {
    const r = await api('/api/miniapp/proxy_stats');
    const list = r.proxies||[];
    if (!list.length) { box.innerHTML = '<div style="opacity:.7">Прокси нет.</div>'; return; }
    let h = '<div style="opacity:.6;margin-bottom:6px">Здоровье — durable (из «Проверить все»); скорость/успешность — с момента старта воркера (не durable).</div>';
    h += list.map(p=>{
      const health = (p.alive==null?'⚪ не проверен':(p.alive?'🟢 живой':'🔴 мёртв'));
      const rate = (p.total_checks>0? `${pctRu(p.success_rate)}% · ${p.avg_latency_ms}мс · ${p.total_checks} пров.` : 'нет замеров');
      const assigned = p.assigned>0? `🔗 ${p.assigned} акк.` : 'не назначен';
      const nm = esc(p.label||p.url||('Прокси #'+p.id));
      return `<div class="li" style="display:block;padding:8px 10px">
        <div class="li-name">${nm}${p.geo?(' · '+esc(p.geo)):''}${p.active?'':' · ⏸ выкл'}</div>
        <div class="li-sub">${health} · ${assigned}</div>
        <div class="li-sub">⚡ ${rate}</div>
      </div>`;
    }).join('');
    box.innerHTML = h + '<div id="proxyOutages" class="lst"></div>';
    loadProxyOutages();
  } catch(e) { box.innerHTML = errHtml(errRu(e),'toggleProxyStats()'); }
}

// Какие ИМЕННО прокси падают.
//
// Простой флота из-за прокси считался одним числом на всю сеть, а этот экран
// показывал только «жив/мёртв СЕЙЧАС»: прокси, падавший шесть раз за месяц и
// поднявшийся к утру, выглядел здоровым. Действие у владельца одно — заменить
// тот самый прокси, и он не знал какой.
async function loadProxyOutages(days) {
  const box = document.getElementById('proxyOutages');
  if (!box) return;
  if (days) window._PO_DAYS = Number(days) || 30;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/proxy_outages?days=' + (window._PO_DAYS || 30));
    const rows = d.rows || [];
    const seg = UI.segmented([{value:'7',label:'7 дней'},{value:'30',label:'30 дней'},
      {value:'90',label:'90 дней'}], String(d.days || 30), 'loadProxyOutages');
    let h = '<div class="sec">💥 Кто из прокси падает</div>' + seg;
    if (!rows.length) {
      h += '<div class="lst-more-note">За ' + num(d.days) + ' дн. падений прокси не '
        + 'записано. Это не «прокси идеальны»: пишутся только падения, замеченные '
        + 'сторожем, — если он не работал, записей тоже нет.</div>';
      box.innerHTML = h;
      return;
    }
    h += rows.map(r => {
      const nm = esc(r.label || r.url || ('Прокси #' + r.proxy_id));
      const state = r.open_now ? '🔴 лежит сейчас'
        : (r.alive === false ? '🔴 мёртв' : (r.alive == null ? '⚪ не проверен' : '🟢 поднялся'));
      const when = r.last_started_at ? new Date(r.last_started_at) : null;
      const last = (when && !isNaN(when))
        ? when.toLocaleString('ru-RU', {dateStyle:'short', timeStyle:'short'}) : '';
      return '<div class="li" style="display:block;padding:8px 10px">'
        + '<div class="li-name">' + nm + (r.geo ? ' · ' + esc(r.geo) : '')
        + (r.gone ? ' · 🗑 удалён из парка' : '') + '</div>'
        + '<div class="li-sub">' + state + ' · падений: ' + num(r.outages)
        + ' · потеряно ' + num(r.account_hours) + ' аккаунто-часов</div>'
        + (r.accounts_now ? '<div class="li-sub">Сейчас стоят из-за него: '
            + num(r.accounts_now) + '</div>' : '')
        + (last ? '<div class="li-sub">Последнее падение: ' + esc(last) + '</div>' : '')
        + '</div>';
    }).join('');
    h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
    box.innerHTML = h;
  } catch(e) {
    box.innerHTML = errHtml(errRu(e), 'loadProxyOutages()');
  }
}

async function rotateProxies() {
  // Ротация имеет смысл только когда в пуле есть куда перемешивать: на одном
  // живом прокси она честно вернёт «Ротировано: 0», и понять почему нельзя.
  const _rn = PROXY_SCALE.rotatable, _rp = Number(PROXY_SCALE.pool_live||0);
  if (_rn === 0) { toast('🔁 Свободных активных аккаунтов нет — все заняты операциями или выключены.'); return; }
  if (PROXY_SCALE.pool_live != null && _rp < 2) {
    toast('🔁 В пуле '+(_rp?'один живой прокси':'нет живых прокси')+' — перемешивать не между чем. Добавьте прокси или проверьте парк.');
    return;
  }
  if (!await askConfirm((_rn!=null?`Перемешать назначения прокси у ${num(_rn)} ${plural(_rn,'аккаунта','аккаунтов','аккаунтов')} по ${num(_rp)} ${plural(_rp,'живому прокси','живым прокси','живым прокси')}?`
                                 :'Перемешать назначения прокси по всем активным аккаунтам?')
    + '\n\nИзоляция (1 аккаунт = 1 прокси) сохраняется; занятые операцией аккаунты пропускаются, а прокси, которые не отвечают, в пул не берутся.')) return;
  try {
    const r = await api('/api/miniapp/proxy/rotate', {method:'POST', body: JSON.stringify({})});
    let msg = `🔁 Ротировано: ${r.rotated}`;
    if (r.skipped_busy) msg += ` · занято: ${r.skipped_busy}`;
    if (r.skipped_no_proxy) msg += ` · без прокси: ${r.skipped_no_proxy}`;
    // Мёртвые прокси в пул не берём — иначе ротация переселила бы аккаунты
    // на заведомо нерабочий. Говорим об этом, чтобы их заменили.
    if (r.skipped_dead) msg += ` · не отвечают: ${r.skipped_dead}`;
    toast(msg);
    loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function saveCfCreds() {
  const api_token = document.getElementById('cfToken').value.trim();
  const account_id = document.getElementById('cfAccountId').value.trim();
  const subdomain = document.getElementById('cfSubdomain').value.trim();
  if (!account_id) { toast('❗ Укажите ID аккаунта'); return; }
  const btn = document.getElementById('cfSaveCredsBtn');
  btn.disabled=true; btn.textContent='💾 Сохраняю…';
  try {
    await api('/api/miniapp/cf/credentials', {method:'POST', body: JSON.stringify({api_token, account_id, subdomain})});
    document.getElementById('cfToken').value='';  // не держим токен в поле
    toast('✅ Доступы сохранены');
    loadCfPoolStatus();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
  finally { btn.disabled=false; btn.textContent='💾 Сохранить доступы'; }
}

async function loadCfPoolStatus() {
  const el = document.getElementById('cfPoolStatus');
  if (!el) return;
  try {
    const r = await api('/api/miniapp/cf/pool/status');
    const w = r.total_workers||0, a = r.total_accounts_with_relay||0;
    const c = r.credentials||{};
    // префилл некритичных полей (токен никогда не отдаётся)
    if (c.account_id && !document.getElementById('cfAccountId').value) document.getElementById('cfAccountId').value = c.account_id;
    if (c.subdomain && !document.getElementById('cfSubdomain').value) document.getElementById('cfSubdomain').value = c.subdomain;
    const credLine = c.ready ? '🔑 доступы заданы ✓' : (c.has_token ? '🔑 нет ID аккаунта' : '🔑 доступы не заданы');
    let deployLine = '';
    const ld = r.last_deploy;
    if (ld) {
      if (ld.running) {
        deployLine = `<br><span style="color:var(--orange)">⏳ Деплой идёт: ${ld.ok||0}/${ld.count||0}…</span>`;
      } else if ((ld.errors||[]).length && !ld.ok) {
        deployLine = `<br><span style="color:var(--red)">⚠️ Деплой не удался (${ld.ok||0}/${ld.count||0}):</span>`
                   + (ld.errors||[]).slice(0,3).map(e=>`<br><span style="color:var(--red);opacity:.85;font-size:.85em">• ${esc(String(e).substring(0,180))}</span>`).join('');
      } else if (ld.ok) {
        deployLine = `<br><span style="color:var(--green)">✅ Задеплоено: ${ld.ok}/${ld.count||0}`
                   + ((ld.errors||[]).length ? ` (ошибок: ${ld.errors.length})` : '') + `</span>`;
      }
    }
    el.innerHTML = (w ? `☁️ Воркеров: <b>${w}</b> · аккаунтов с релеем: <b>${a}</b>` : 'Пул ещё не задеплоен.')
                   + `<br><span style="opacity:.7">${credLine}</span>` + deployLine;
    // авто-подсказка + префилл поля count по числу аккаунтов, которым нужен релей
    const need = r.relay_needed, act = r.active_accounts;
    const hint = document.getElementById('cfAutoHint');
    if (hint && typeof need === 'number') {
      const cntEl = document.getElementById('cfPoolCount');
      // префилл только если пользователь не трогал (=дефолт 10) и есть кому раздать
      if (cntEl && need > 0 && (cntEl.value==='10' || cntEl.value==='')) cntEl.value = need;
      hint.textContent = need > 0
        ? `💡 Рекомендуем ${need} ${plural(need,'воркер','воркера','воркеров')} — по числу аккаунтов без прокси. Всего активных: ${act}. Оставьте 0/пусто = авто. ⚠️ Cloudflare даёт общий IP на пул (не 1:1) — для уникального IP на аккаунт нужны прокси.`
        : `Все ${act} активных аккаунтов уже с прокси — релей не требуется.`;
    }
  } catch(e) { el.textContent = '—'; }
}

async function checkCfWorkers() {
  const btn = document.getElementById('cfCheckBtn');
  if (btn) { btn.disabled=true; btn.textContent='🩺 Проверяю…'; }
  try {
    const r = await api('/api/miniapp/cf/pool/check', {method:'POST'});
    const uniq = typeof r.unique_ips==='number' ? ` · уник. IP: ${r.unique_ips}` : '';
    const colos = (r.colos||[]).length ? ` · гео: ${(r.colos||[]).join(', ')}` : '';
    toast(`🩺 Живых: ${r.alive||0}/${r.checked||0}${uniq}${colos}`);
    // Честно предупреждаем: если Cloudflare отдаёт мало уникальных IP на много
    // воркеров — это НЕ изоляция (все аккаунты на общем IP = риск бана).
    if (typeof r.unique_ips==='number' && r.alive>1 && r.unique_ips<=1) {
      setTimeout(()=>toast('⚠️ Cloudflare отдаёт 1 общий IP на весь пул — это НЕ уникальный IP на аккаунт. Для изоляции 1:1 используйте прокси.'), 1500);
    }
    loadCfPoolStatus();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
  finally { if(btn){ btn.disabled=false; btn.textContent='🩺 Проверить'; } }
}

async function assignCfRelay() {
  const btn = document.getElementById('cfAssignBtn');
  if (btn) { btn.disabled=true; btn.textContent='🔗 …'; }
  try {
    const r = await api('/api/miniapp/cf/pool/assign', {method:'POST'});
    if (!r.pool_size) toast('❗ Сначала задеплойте пул воркеров');
    else toast(`🔗 Роздано аккаунтам: ${r.assigned||0} (пул ${r.pool_size})`);
    loadCfPoolStatus(); loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
  finally { if(btn){ btn.disabled=false; btn.textContent='🔗 Раздать'; } }
}

async function clearCfPool() {
  if (!await askConfirm('Снести весь пул CF Workers и снять релей с аккаунтов? Воркеры удалятся из Cloudflare.')) return;
  const btn = document.getElementById('cfClearBtn');
  if (btn) { btn.disabled=true; btn.textContent='🗑 …'; }
  try {
    const r = await api('/api/miniapp/cf/pool/clear', {method:'POST'});
    toast(`🗑 Удалено воркеров: ${r.workers_deleted||0} · снят релей с ${r.accounts_cleared||0} акк.`);
    loadCfPoolStatus(); loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
  finally { if(btn){ btn.disabled=false; btn.textContent='🗑 Снести'; } }
}

async function deployCfPool() {
  const raw = document.getElementById('cfPoolCount').value.trim();
  const count = raw==='' ? 0 : (parseInt(raw)||0);  // 0/пусто → авто (по числу аккаунтов)
  const label = count>0 ? `${count}` : 'авто (по числу аккаунтов)';
  if (!await askConfirm(`Развернуть Cloudflare-воркеры (${label}) и раздать аккаунтам без прокси? Деплой идёт в фоне (~несколько минут для больших пулов).`)) return;
  const btn = document.getElementById('cfDeployBtn');
  btn.disabled=true; btn.textContent='☁️ Запускаю…';
  try {
    const r = await api('/api/miniapp/cf/pool/deploy', {method:'POST', body: JSON.stringify({count, name_prefix:'tg-relay'})});
    if (r.started) {
      toast(`☁️ Деплой ${r.count} ${plural(r.count,'воркер','воркера','воркеров')} запущен${plural(r.count,'','о','о')} в фоне — статус обновится сам`);
      // опрашиваем статус ~1 минуту, пока фоновый деплой идёт
      let n=0; const iv=setInterval(()=>{ loadCfPoolStatus(); if(++n>=12) clearInterval(iv); }, 5000);
    } else {
      // Ручка /cf/pool/deploy отвечает сразу и ВСЕГДА со started: сам деплой
      // идёт в фоне. Поля assigned в ответе нет и не было: раздача адресов
      // аккаунтам происходит уже внутри фоновой задачи. Раньше эта ветка
      // печатала число назначенных аккаунтов из несуществующего поля — то
      // есть на ветке, куда попадают только отказы, владелец читал бодрое
      // «назначено: 0». Теперь ветка говорит правду: не запустилось.
      toast('⚠️ Деплой не запустился. Проверьте доступы Cloudflare в настройках пула.');
    }
    loadCfPoolStatus(); loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
  finally { btn.disabled=false; btn.textContent='☁️ Задеплоить пул'; }
}

async function checkProxy(id, el) {
  if (el) { el.textContent='⏳'; el.style.pointerEvents='none'; }
  try {
    const r = await api('/api/miniapp/proxy/'+id+'/check', {method:'POST'});
    const healed = r.healed ? ' · теперь ' + _pxProto(r.healed.to) : '';
    toast(r.alive ? `🟢 Работает${r.latency_ms!=null?' · '+r.latency_ms+'мс':''}${healed}` : `🔴 Не отвечает${r.error?' · '+r.error:''}`);
    loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); if(el){el.textContent='🔄';el.style.pointerEvents='';} }
}

async function checkAllProxies() {
  toast('🔄 Проверяю все прокси…');
  try {
    const r = await api('/api/miniapp/proxies/check_all', {method:'POST'});
    const pxTotal = Number(r.total || r.checked || 0);
    // Остаток называем вслух: «проверено 200» при трёхстах прокси читалось
    // как «проверены все», и мёртвая прокси за двухсотой не всплывала никогда.
    toast(`✅ Проверено: ${r.checked}${pxTotal > Number(r.checked || 0) ? ' из ' + num(pxTotal) : ''} · 🟢 живых: ${r.alive}${r.healed.length ? ' · 🔧 ' + r.healed.length : ''}`);
    loadProxies();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function _pxProto(s) { return s == 'mtproto' ? 'MTProto' : String(s).toUpperCase(); }

function toggleProxyImport() {
  const b = document.getElementById('proxyImportBox');
  b.style.display = b.style.display==='none' ? 'block' : 'none';
}

async function checkProxyIsolation() {
  const box = document.getElementById('proxyIsolationBox');
  box.style.display='block';
  box.innerHTML = _spinnerHtml;
  try {
    const r = await api('/api/miniapp/proxies/isolation_check');
    let h = '';
    if (r.isolation_ok) {
      h = `<div style="color:var(--green)">✅ Изоляция в порядке: ${r.with_proxy}/${r.total_active} на уникальных IP прокси${r.on_relay?`, ещё ${r.on_relay} на CF-релее`:''}.</div>`;
    } else {
      if ((r.shared_ip_groups||[]).length) {
        h += `<div style="color:var(--red)">⚠️ Общий IP (риск бана):</div>`;
        h += r.shared_ip_groups.map(g=>`<div>• <code>${esc(g.ip)}</code> — ${g.count} ${plural(g.count,'аккаунт','аккаунта','аккаунтов')}: ${g.account_ids.join(', ')}</div>`).join('');
      }
      if ((r.accounts_without_proxy||[]).length) {
        h += `<div style="color:var(--orange);margin-top:4px">🔌 Без изоляции (ни прокси, ни релея): ${r.accounts_without_proxy.length} (${r.accounts_without_proxy.slice(0,20).join(', ')})</div>`;
      }
    }
    if (typeof r.on_relay==='number' && r.on_relay) {
      h += `<div style="color:var(--orange)">☁️ На CF-релее: ${r.on_relay} ${plural(r.on_relay,'аккаунт','аккаунта','аккаунтов')} — Cloudflare даёт <b>общий</b> IP на пул, это <b>не</b> уникальный IP на аккаунт. Считать изолированными нельзя; для 1:1 — прокси.</div>`;
    }
    if ((r.relay_shared_groups||[]).length) {
      h += `<div style="color:var(--orange);margin-top:4px">☁️ Один воркер на несколько аккаунтов (слабее изоляция — задеплойте пул ≥ числу аккаунтов):</div>`;
      h += r.relay_shared_groups.map(g=>`<div>• ${g.count} акк.: ${g.account_ids.slice(0,10).join(', ')}</div>`).join('');
    }
    if ((r.datacenter_warnings||[]).length) {
      h += `<div style="color:var(--orange);margin-top:4px">🏢 Datacenter IP: ${r.datacenter_count}</div>`;
    }
    box.innerHTML = h;
  } catch(e) { box.innerHTML = '<div class="err-msg-txt">⚠️ '+esc(errRu(e,'Ошибка'))+'</div>'; }
}

async function submitProxyImport() {
  const el = document.getElementById('proxyImport');
  const raw = (el.value || '').trim();
  if (!raw) { toast('❗ Вставьте список прокси'); return; }
  const lines = raw.split(/[\n,;]+/).map(s => s.trim()).filter(Boolean);
  const chunks = [];
  for (let i = 0; i < lines.length; i += PROXY_IMPORT_CHUNK)
    chunks.push(lines.slice(i, i + PROXY_IMPORT_CHUNK));
  let added = 0, skipped = 0, dup = 0, done = 0, lost = 0, silent = 0;
  try {
    for (let i = 0; i < chunks.length; i++) {
      if (chunks.length > 1) toast(`⏳ Пачка ${i + 1} из ${chunks.length} · прокси: ${num(lines.length)}`);
      const r = await api('/api/miniapp/proxies/import',
        {method:'POST', body:JSON.stringify({proxies: chunks[i].join('\n')})});
      added += r.added || 0; skipped += r.skipped || 0; dup += r.duplicates || 0;
      silent += (r.unanswered || 0) + (r.unchecked || 0);
      done = i + 1;
      // Сервер снизил пачку ниже нашей — остаток этой пачки не ушёл, и дальше
      // идти нельзя: иначе снова потеряем строки молча.
      if (r.overflow > 0) { lost = r.overflow; break; }
    }
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка'));
  }
  // Что не ушло — остаётся в поле: иначе повторить было бы нечем.
  const sent = done * PROXY_IMPORT_CHUNK - lost;
  const left = lines.slice(Math.max(0, sent));
  el.value = left.join('\n');
  if (added || skipped || dup) {
    let msg = `✅ Добавлено: ${num(added)}`;
    if (dup) msg += ` · уже были: ${num(dup)}`;
    if (skipped) msg += ` · не прокси: ${num(skipped)}`;
    if (silent) msg += ` · без ответа: ${num(silent)}`;
    if (left.length) msg += ` · осталось в поле: ${num(left.length)}`;
    toast(msg);
  }
  if (!left.length) toggleProxyImport();
  loadProxies();
}

// ── Proxy Pool Manager ──────────────────────────────────────────
// Поиск и срезы по парку прокси. Своей плитки у экрана нет: это часть раздела
// «Прокси», и открывается он тапом по счётчику («Живых», «Мёртвых», …).
function openProxyPool(filter) {
  push('s-proxy-pool');
  txt('proxyPoolList',_spinnerHtml);
  const inp = document.getElementById('ppSearch'); if (inp) inp.value = '';
  PP_SEARCH = '';
  const want = ['all','alive','dead','backup'].includes(filter) ? filter : 'all';
  PP_FILTER = want;
  document.querySelectorAll('#proxyPoolSeg .seg-opt').forEach(o =>
    o.classList.toggle('on', (o.getAttribute('onclick')||'').includes("'"+want+"'")));
  loadProxyPool();
}

// Срез уходит на сервер: «🔴 Мёртвые» показывает ВСЕХ мёртвых парка, а не
// мёртвых среди загруженной страницы. Поиск остаётся на клиенте — адрес
// прокси лежит в базе зашифрованным, искать по нему запросом нечем.
function _ppStateQS() {
  return (PP_FILTER && PP_FILTER !== 'all') ? '&state=' + encodeURIComponent(PP_FILTER) : '';
}

function _ppApplyCounts(d) {
  const c = (d.counts && d.counts.total != null) ? d.counts : null;
  PP_TOTAL = (d.total != null) ? d.total : _proxyPoolData.length;
  // В плитке «Всего» — весь парк и при срезе: «живых 3 из 500» это ответ,
  // «живых 3 из 3» — тавтология. PP_TOTAL же считает текущий срез, потому
  // что по нему идёт догрузка.
  const parkTotal = (c && c.total != null) ? c.total : PP_TOTAL;
  const page = _proxyPoolData;
  const known = c && c.alive != null;
  // Без серверного агрегата считать можно только по загруженному. Пока парк не
  // догружен целиком, это НЕ ответ на вопрос «сколько живых всего»: подставить
  // сюда число со страницы значило бы выдать непроверенное за проверенное.
  // Лучше «—», чем цифра, которой нельзя верить.
  const partial = !known && page.length < PP_TOTAL;
  const alive = known ? c.alive : page.filter(p=>p.is_alive===true).length;
  const dead  = known ? c.dead  : page.filter(p=>p.is_alive===false).length;
  let avgLat = known ? c.avg_latency : null;
  if (avgLat == null) {
    const l = page.filter(p=>p.latency_ms).map(p=>p.latency_ms);
    avgLat = l.length ? Math.round(l.reduce((a,b)=>a+b,0)/l.length) : null;
  }
  txt('pp-total', num(parkTotal));
  txt('pp-alive', partial ? '—' : num(alive));
  txt('pp-dead', partial ? '—' : num(dead));
  txt('pp-avg-latency', (partial || avgLat == null) ? '—' : avgLat+'мс');
  // Подпись плиток говорит, что именно посчитано: весь парк или одна страница.
  const lbl = document.querySelector('#proxyPoolKpi .card .card-lbl');
  if (lbl) lbl.textContent = known ? 'Всего' : 'Показано';
}

async function loadProxyPool() {
  try {
    // Перезагрузка после действия в строке не должна схлопывать догруженный
    // список обратно до одной страницы.
    const want = Math.min(Math.max(PP_PAGE, _proxyPoolData.length), 1000);
    fleetToolsInit('proxies');
    const d = await api('/api/miniapp/proxies?limit='+want+'&offset=0'+_ppStateQS()+fleetSortQS('proxies'));
    _proxyPoolData = d.proxies||[];
    _ppApplyCounts(d);
    renderProxyPoolBars(_proxyPoolData);
    renderProxyPoolList(_ppFiltered());
    renderPpLoadMore();
  } catch(e) {
    txt('proxyPoolList', errHtml(errRu(e),'loadProxyPool()'));
    txt('ppLoadMore','');
  }
}

async function loadMoreProxies() {
  if (PP_LOADING) return;
  PP_LOADING = true;
  const box = document.getElementById('ppLoadMore');
  if (box) box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/proxies?limit='+PP_PAGE+'&offset='+_proxyPoolData.length+_ppStateQS()+fleetSortQS('proxies'));
    const known = new Set(_proxyPoolData.map(p=>String(p.id)));
    (d.proxies||[]).forEach(p => { if (!known.has(String(p.id))) _proxyPoolData.push(p); });
    _ppApplyCounts(d);
    renderProxyPoolBars(_proxyPoolData);
    renderProxyPoolList(_ppFiltered());
  } catch(e) {
    // Крутилка снимается здесь же, а не только в finally: гейт
    // tests/test_no_stuck_spinner.py требует, чтобы выход из ошибки был виден
    // прямо в обработчике, — и он прав, потому что тост уходит, а крутилка нет.
    txt('ppLoadMore','');
    toast('⚠️ '+errRu(e,'Не удалось догрузить'));
  } finally {
    PP_LOADING = false;
    renderPpLoadMore();
  }
}

function _ppFiltered() {
  let list = _proxyPoolData;
  if (PP_FILTER==='alive') list = list.filter(p=>p.is_alive===true);
  else if (PP_FILTER==='dead') list = list.filter(p=>p.is_alive===false);
  else if (PP_FILTER==='backup') list = list.filter(p=>p.is_backup);
  const q = PP_SEARCH.trim().toLowerCase();
  if (q) list = list.filter(p =>
    String(p.label||'').toLowerCase().indexOf(q) !== -1 ||
    String(p.proxy_url||'').toLowerCase().indexOf(q) !== -1);
  return list;
}

function onPpSearch(v) {
  PP_SEARCH = v || '';
  clearTimeout(_ppSearchT);
  _ppSearchT = setTimeout(() => { renderProxyPoolList(_ppFiltered()); renderPpLoadMore(); }, 200);
}

// Остаток — честной строкой. Поиск и срез идут по загруженному, и об этом
// сказано прямо: иначе «ничего не найдено» читалось бы как «такого прокси нет».
function renderPpLoadMore() {
  const box = document.getElementById('ppLoadMore');
  if (!box) return;
  const loaded = _proxyPoolData.length;
  if (loaded >= PP_TOTAL || !PP_TOTAL) { box.innerHTML=''; return; }
  // Срез теперь считает сервер, поэтому оговорка осталась только у поиска:
  // по адресу прокси запросом не поищешь — он лежит зашифрованным.
  const narrowed = !!PP_SEARCH.trim();
  box.innerHTML = `<button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:10px" onclick="uxMoreGuard(this,()=>(loadMoreProxies()))">Загрузить ещё · показано ${num(loaded)} из ${num(PP_TOTAL)}</button>`
    + (narrowed ? `<div class="lst-more-note">Поиск идёт по загруженным ${num(loaded)} из ${num(PP_TOTAL)} — догрузите остальные, если нужного нет.</div>` : '');
}

function renderProxyPoolBars(items) {
  const el = document.getElementById('proxyPoolBars');
  if (!el) return;
  const withLat = items.filter(p=>p.latency_ms).slice(0,20);
  if (!withLat.length) { el.innerHTML='<div class="empty-inline" style="width:100%">Нет данных о задержке</div>'; return; }
  const max = Math.max(...withLat.map(p=>p.latency_ms));
  el.innerHTML = withLat.map(p=>{
    const h = Math.max(3, Math.round((p.latency_ms||0)/max*46));
    const c = p.is_alive===true?'var(--green)':p.is_alive===false?'var(--red)':'var(--hint)';
    return `<div style="flex:1;height:${h}px;background:${c};border-radius:2px 2px 0 0;min-height:3px" title="${esc(p.label||'')}: ${p.latency_ms}мс"></div>`;
  }).join('');
}

function renderProxyPoolList(items) {
  // Подсветка активного сохранённого вида идёт за фильтром и поиском.
  if (typeof _fxMarkViews === 'function') _fxMarkViews('proxies');
  const el = document.getElementById('proxyPoolList');
  if (!items.length) {
    // «Нет прокси» под активным поиском — неправда: прокси есть, просто ни один
    // не подошёл. Предложение «добавьте» здесь тоже не то, что нужно человеку.
    const narrowed = (PP_FILTER !== 'all') || !!PP_SEARCH.trim();
    el.innerHTML = narrowed
      ? empty('🔍','Ничего не подошло',
              `Под срез и поиск не попал ни один из загруженных ${num(_proxyPoolData.length)} прокси.`,
              {label:'Сбросить', fn:'resetPpFilters()'})
      : empty('🌐','Нет прокси','Добавьте SOCKS5/HTTP прокси',{label:'➕ Добавить',fn:'openProxyModal()'});
    return;
  }
  el.innerHTML = items.map(p=>{
    const alive = p.is_alive===true?'🟢':p.is_alive===false?'🔴':'⚪';
    // Режим выбора (screens/fleet_tools.js): строка — переключатель, Shift — диапазон.
    if (PP_SEL_MODE) {
      const sel = PP_SEL.has(p.id);
      return `<div class="li tap ${sel?'sel':''}" onclick="togglePpSel(${p.id},event)">
        <div class="acc-check ${sel?'on':''}">${sel?'✓':''}</div>
        <div class="ava ava-blue">🌐</div>
        <div class="li-body"><div class="li-name">${esc(p.label||(p.proxy_url||'').split('@').pop()||'Прокси #'+p.id)}${p.is_backup?' 🛟':''}</div>
        <div class="li-sub">${alive}${p.acc_count?' · 📱'+p.acc_count:''}</div></div>
      </div>`;
    }
    const type = (p.proxy_type||'socks5').toUpperCase();
    const host = (p.proxy_url||'').split('@').pop();
    // Задержка у мёртвого прокси — цифра из прошлого и ни о чём не говорит,
    // а место в строке занимает.
    const lat = (p.is_alive!==false && p.latency_ms) ? p.latency_ms+'мс' : '';
    // На 360px под эту строку остаётся ~110px при нужных 220: многоточие
    // съедало ровно то, ради чего на неё смотрят. Поэтому слово о состоянии
    // пишем там, где оно НЕСЁТ смысл: у живого прокси его заменяет задержка
    // (она и есть доказательство, что он жив), у мёртвого и непроверенного
    // слово остаётся. Полная формулировка — в title, для наведения и озвучки.
    const stWord = p.is_alive===true?'Работает':p.is_alive===false?'Не отвечает':'Не проверен';
    const stShort = (p.is_alive===true && lat) ? '' : ' '+stWord;
    const backup = p.is_backup?' 🛟':'';
    const accounts = p.acc_count ? ' · 📱'+p.acc_count : '';
    return `<div class="li">
      <div class="ava ava-blue">🌐</div>
      <div class="li-body">
        <div class="li-name">${esc(p.label||host||'Прокси #'+p.id)}${backup}</div>
        <div class="li-sub wrap" title="${esc(stWord)}">${type} · ${alive}${stShort}${lat?' · '+lat:''}${accounts}</div>
      </div>
      <div class="li-right">
        <span class="icon-btn sm" role="button" tabindex="0" title="Резервный" aria-label="Пометить прокси резервным" onclick="toggleProxyBackup(${p.id})">${p.is_backup?'🛟':'⚪'}</span>
        <span class="icon-btn sm" role="button" tabindex="0" aria-label="Проверить прокси" onclick="checkProxy(${p.id},this)">🔄</span>
        <span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить прокси" onclick="deleteProxy(${p.id},${Number(p.acc_count||0)}, this)">🗑</span>
      </div>
    </div>`;
  }).join('');
}

function resetPpFilters() {
  PP_SEARCH = '';
  const inp = document.getElementById('ppSearch'); if (inp) inp.value = '';
  const seg = document.querySelectorAll('#proxyPoolSeg .seg-opt');
  seg.forEach(o=>o.classList.remove('on'));
  if (seg.length) seg[0].classList.add('on');
  if (PP_FILTER !== 'all') {
    PP_FILTER = 'all';
    _proxyPoolData = [];
    txt('proxyPoolList',_spinnerHtml);
    txt('ppLoadMore','');
    loadProxyPool();
    return;
  }
  renderProxyPoolList(_ppFiltered());
  renderPpLoadMore();
}

function proxyPoolFilter(filter, el) {
  document.querySelectorAll('#proxyPoolSeg .seg-opt').forEach(o=>o.classList.remove('on'));
  if(el) el.classList.add('on');
  if (PP_FILTER === filter) return;
  PP_FILTER = filter;
  // Перезагружаем с сервера: иначе срез резал бы только загруженное.
  // Накопленную страницу сбрасываем, чтобы «показано N из M» считало срез.
  _proxyPoolData = [];
  txt('proxyPoolList',_spinnerHtml);
  txt('ppLoadMore','');
  loadProxyPool();
}

async function proxyPoolCheckAll() {
  toast('🔄 Проверяю все прокси…');
  try { await checkAllProxies(); loadProxyPool(); } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function proxyPoolCleanDead() {
  const dead = _proxyPoolData.filter(p=>p.is_alive===false);
  if (!dead.length) { toast('🟢 Нет мёртвых прокси'); return; }
  if (!await askConfirm(`Удалить ${dead.length} ${plural(dead.length,'мёртвый','мёртвых','мёртвых')} прокси?`)) return;
  try {
    for (const p of dead) { await api('/api/miniapp/proxy/'+p.id, {method:'DELETE'}); }
    toast(`🧹 Удалено ${dead.length} прокси`);
    loadProxyPool();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Broadcast Schedule (Mass Messaging Pro) ─────────────────────
async function openBroadcastSchedule() {
  push('s-broadcast-schedule');
  txt('bcSchedList',_spinnerHtml);
  txt('bcAbList',_spinnerHtml);
  txt('bcAnalyticsBars','');
  txt('bcAnalyticsList','');
  loadBroadcastSchedule();
}

async function loadBroadcastSchedule() {
  try {
    // Плитки считались по странице в тридцать строк и выдавались за всю
    // историю: «Доставка 94%» означала «по последним тридцати рассылкам», а
    // «Запланировано 3» — «три среди последних тридцати». Берём счётчики и
    // суммы с сервера, по всей истории; страницу просим больше, чтобы списки
    // ниже были полнее.
    const d = await api('/api/miniapp/broadcasts?limit=200&offset=0');
    const all = d.broadcasts||[];
    const c = d.counts || {};
    const t = d.totals || {};
    const scheduled = all.filter(b=>b.status==='pending'||b.scheduled_at);
    const done = all.filter(b=>b.status==='done'||b.status==='completed');
    // Итог по ВСЕЙ истории считает сервер. Если он не посчитался, подмена
    // суммой по странице вернула бы ровно ту ложь, ради которой это и
    // переносили на сервер: «Доставка 94%» по последним тридцати рассылкам.
    const aggFailed = !!d.totals_error;
    const totalSent = (t.sent != null) ? t.sent : (aggFailed ? null : all.reduce((s,b)=>(s+(b.sent_count||0)),0));
    const totalFailed = (t.failed != null) ? t.failed : (aggFailed ? null : all.reduce((s,b)=>(s+(b.failed_count||0)),0));
    const delivery = (totalSent != null && totalFailed != null && (totalSent+totalFailed)>0)
      ? Math.round(totalSent/(totalSent+totalFailed)*100)+'%' : '—';
    _bcSchedData = scheduled;
    txt('bs-pending', num(c.pending != null ? c.pending : scheduled.length));
    txt('bs-done', num((c.done != null || c.completed != null)
                       ? (c.done||0)+(c.completed||0) : done.length));
    txt('bs-delivery', delivery);
    // Если запланированных на сервере больше, чем доехало в страницу, список
    // ниже неполон — и это надо сказать, а не показать «вот всё, что есть».
    const schedNote = document.getElementById('bcSchedNote');
    if (schedNote && aggFailed) {
      schedNote.innerHTML = '<div class="lst-more-note">⚠️ Итог по всей истории '
        + 'не посчитался: ' + esc(d.totals_error) + '. Доставляемость показана '
        + 'прочерком, а не суммой по этой странице.</div>';
    } else if (schedNote) schedNote.innerHTML =
      (c.pending != null && c.pending > scheduled.length)
        ? `<div class="lst-more-note">Показаны ${String(scheduled.length)} из ${String(c.pending)} запланированных — остальные в истории рассылок.</div>`
        : '';
    const abList = all.filter(b=>b.ab_variant);
    txt('bs-ab-active', num(abList.length));
    _bcAbData = abList;
    renderBcScheduleList(scheduled);
    renderBcAbList(abList);
    renderBcAnalytics(all, d.total, t);
  } catch(e) {
    txt('bcSchedList', errHtml(errRu(e),'loadBroadcastSchedule()'));
    txt('bcAbList', empty('🧪','Не загрузилось',''));
  }
}

function renderBcScheduleList(items) {
  const el = document.getElementById('bcSchedList');
  if (!items.length) { el.innerHTML=empty('📅','Нет запланированных','Создайте через + ', {label:'📅 Запланировать', fn:'openBcScheduleModal()'}); return; }
  el.innerHTML = items.map(b=>{
    const [bc,bl]=stb(b.status);
    const time = b.scheduled_at ? dt(b.scheduled_at) : '—';
    const bot = b.bot_username?'@'+b.bot_username:'#'+b.bot_id;
    return `<div class="li">
      <div class="ava ava-blue">📅</div>
      <div class="li-body">
        <div class="li-name">${esc((b.message_text||'').substring(0,30))}</div>
        <div class="li-sub">${esc(bot)} · ${time}</div>
      </div>
      <span class="badge ${bc}">${bl}</span>
    </div>`;
  }).join('');
}

function renderBcAbList(items) {
  const el = document.getElementById('bcAbList');
  if (!items.length) { el.innerHTML=empty('🧪','A/B тестов пока нет','Создайте варианты текста и сравните отклик',{label:'🧪 Открыть A/B тесты',fn:'openExperiments()'}); return; }
  el.innerHTML = items.map(b=>{
    const winsA = b.ab_wins_a||0, winsB = b.ab_wins_b||0;
    const total = winsA+winsB;
    const pctA = total>0 ? Math.round(winsA/total*100) : 50;
    return `<div class="li" style="cursor:default">
      <div class="ava" style="background:rgba(192,132,252,.15);color:var(--purple)">🧪</div>
      <div class="li-body">
        <div class="li-name">${esc((b.message_text||'').substring(0,28))}</div>
        <div class="li-sub">А: ${winsA} (${pctA}%) · Б: ${winsB}</div>
        <div class="prog"><div class="prog-fill" style="width:${pctA}%;background:var(--blue)"></div></div>
      </div>
      <span class="badge ${pctA>=50?'b-bl':'b-pu'}">${pctA>=50?'А лидирует':'Б лидирует'}</span>
    </div>`;
  }).join('');
}

// serverTotal и serverTotals приходят с сервера по ВСЕЙ истории. Без них
// строка считалась по странице и спорила с плитками над собой: плитка
// «Доставка» брала общие суммы, а «Всего рассылок» — длину страницы, то есть
// у владельца с тысячей рассылок писала «Всего рассылок: 200».
function renderBcAnalytics(items, serverTotal, serverTotals) {
  const el = document.getElementById('bcAnalyticsBars');
  const labels = document.getElementById('bcAnalyticsLabels');
  const list = document.getElementById('bcAnalyticsList');
  if (!items.length) { if(el) el.innerHTML=''; if(labels) labels.innerHTML=''; if(list) list.innerHTML=''; return; }
  const st = serverTotals || {};
  const sent = (st.sent != null) ? st.sent : items.reduce((s,b)=>(s+(b.sent_count||0)),0);
  const failed = (st.failed != null) ? st.failed : items.reduce((s,b)=>(s+(b.failed_count||0)),0);
  const totalBcasts = (serverTotal != null) ? serverTotal : items.length;
  const byBot = {};
  items.forEach(b=>{
    const k = b.bot_username||b.bot_id||'—';
    if(!byBot[k]) byBot[k]={sent:0,failed:0,count:0};
    byBot[k].sent+=(b.sent_count||0);
    byBot[k].failed+=(b.failed_count||0);
    byBot[k].count++;
  });
  const bots = Object.entries(byBot).sort((a,b)=>b[1].sent-a[1].sent).slice(0,7);
  const maxSent = Math.max(1,...bots.map(([,v])=>v.sent));
  if(el) el.innerHTML = bots.map(([name,v])=>{
    const h = Math.max(3, Math.round(v.sent/maxSent*50));
    return `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:2px">
      <div style="width:100%;height:${h}px;background:var(--accent);border-radius:2px 2px 0 0;min-height:3px"></div>
    </div>`;
  }).join('');
  if(labels) labels.innerHTML = bots.map(([name])=>`<span style="font-size:var(--fs-xs);color:var(--hint)">@${esc((name||'').substring(0,6))}</span>`).join('');
  // Столбцы по ботам строятся по загруженной странице — если история длиннее,
  // говорим об этом, а не выдаём срез за всю картину.
  const barNote = document.getElementById('bcAnalyticsNote');
  if (barNote) barNote.innerHTML = (serverTotal != null && serverTotal > items.length)
    ? `<div class="lst-more-note">Столбцы по последним ${num(items.length)} рассылкам из ${num(serverTotal)}.</div>`
    : '';
  if(list) list.innerHTML = `<div class="li" style="cursor:default">
    <div class="ava ava-teal">📊</div>
    <div class="li-body">
      <div class="li-name">Всего рассылок: ${num(totalBcasts)}</div>
      <div class="li-sub">Отправлено: ${num(sent)} · Ошибки: ${num(failed)} · Доставка: ${sent+failed>0?Math.round(sent/(sent+failed)*100):'—'}%</div>
    </div>
  </div>`;
}

function openBcScheduleModal() {
  if (!BOTS.length) { toast('❗ Сначала загрузите список ботов'); goTab('bots'); return; }
  const sel = document.getElementById('bs-bot');
  sel.innerHTML = BOTS.map(b=>`<option value="${b.bot_id}">@${esc(b.username||'')} (${num(b.subscriber_count||0)} подп.)</option>`).join('');
  document.getElementById('bs-text').value='';
  document.getElementById('bs-ab-toggle').checked=false;
  document.getElementById('bsAbWrap').style.display='none';
  document.getElementById('bs-ab-text').value='';
  document.getElementById('bs-err').style.display='none';
  const now = new Date();
  now.setMinutes(now.getMinutes()+60);
  // datetime-local показывает ЛОКАЛЬНОЕ время: toISOString() дал бы UTC, и у
  // пользователя с ненулевым смещением дефолт «через час» съезжал бы на величину
  // смещения (для UTC+3 — на 3 часа в прошлое).
  document.getElementById('bs-datetime').value = toLocalInput(now);
  document.getElementById('mo-bc-schedule').classList.add('show');
}

// Быстрые пресеты времени для любого <input datetime-local>: datetime-local на
// телефоне набирать муторно, а планируют почти всегда «через час», «на вечер»,
// «на завтра утром» или «через неделю». Кладёт в поля локальное время
// устройства (вечер не уходит в прошлое). Общий помощник — чтобы разные формы
// не плодили свои копии логики.
function dtQuick(elId, kind) {
  const el = document.getElementById(elId);
  if (!el) return;
  const d = new Date();
  if (kind === 'h1') { d.setHours(d.getHours() + 1); d.setSeconds(0, 0); }
  else if (kind === 'eve') { d.setHours(19, 0, 0, 0); if (d <= new Date()) d.setDate(d.getDate() + 1); }
  else if (kind === 'tom') { d.setDate(d.getDate() + 1); d.setHours(10, 0, 0, 0); }
  else if (kind === 'week') { d.setDate(d.getDate() + 7); d.setHours(10, 0, 0, 0); }
  else return;
  el.value = toLocalInput(d);
}

async function submitBcSchedule() {
  const errEl = document.getElementById('bs-err');
  errEl.style.display='none';
  const botId = document.getElementById('bs-bot').value;
  const text = document.getElementById('bs-text').value.trim();
  const segment = document.getElementById('bs-segment').value;
  const datetime = document.getElementById('bs-datetime').value;
  const repeat = document.getElementById('bs-repeat').value;
  const abToggle = document.getElementById('bs-ab-toggle').checked;
  if (!text) { errEl.textContent='Введите текст сообщения'; errEl.style.display='block'; return; }
  if (!datetime) { errEl.textContent='Укажите дату и время'; errEl.style.display='block'; return; }
  try {
    // Время уходит в UTC-ISO: operation_queue.scheduled_for — TIMESTAMPTZ, и
    // наивная локальная строка трактовалась бы как UTC → рассылка уходила бы со
    // сдвигом на часовой пояс пользователя.
    const body = {bot_id:parseInt(botId), message_text:text, segment,
                  scheduled_at:localToUtcIso(datetime), repeat};
    if (abToggle) {
      body.ab_variant = 'B';
      body.ab_text_b = document.getElementById('bs-ab-text').value.trim();
      body.ab_split = parseInt(document.getElementById('bs-ab-split').value)||50;
    }
    const r = await api('/api/miniapp/broadcasts/schedule', {method:'POST', body:JSON.stringify(body)});
    toast('📅 Рассылка запланирована');
    closeModal('mo-bc-schedule');
    loadBroadcastSchedule();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); errEl.style.display='block'; }
}

// ── Авторегистрация ─────────────────────────────────────────────
// Параметры устройства: что закреплено за авторегом. Блок строится из JS —
// страница первого открытия от этого не растёт. Состояние лежит в
// `window._ARD`, а не в переменной модуля: объявление верхнего уровня
// ленивой нарезке не поддаётся и стоило бы ~400 байт на каждом открытии
// (урок из tests/test_miniapp_lazy.py).
function _ardMount() {
  const box = document.querySelector('#s-autoreg .sub-sb');
  if (!box || document.getElementById('ardBox')) return;
  const d = document.createElement('div');
  d.id = 'ardBox';
  d.innerHTML = '<div class="sec">🧬 Параметры устройства</div><div id="ardRows"></div>';
  const kpi = document.getElementById('autoregProKpi');
  if (kpi && kpi.nextSibling) box.insertBefore(d, kpi.nextSibling); else box.appendChild(d);
}

function _ardRender() {
  const box = document.getElementById('ardRows');
  if (!box) return;
  if (!window._ARD) { box.innerHTML = ''; return; }
  // Строка объекта собирается здесь же: каждое имя функции стоит байтов в
  // карте кусков на первом открытии (tests/test_miniapp_lazy.py).
  const row = (title, val, field) => '<div class="row tap" onclick="ardPick(\'' + field + '\')">'
    + '<div class="row-ico" style="background:' + (val ? 'var(--bg-green-16)' : 'var(--bg2)') + '">'
    + (val ? '📱' : '🎲') + '</div>'
    + '<div class="row-body"><div class="row-name">' + title + '</div>'
    + '<div class="row-sub">' + (val ? esc(val) : 'Авто — случайный при каждой регистрации')
    + '</div></div></div>';
  box.innerHTML = row('Производитель', window._ARD.manufacturer, 'manufacturer')
    + row('Версия Telegram', window._ARD.app_version, 'app_version')
    + '<div id="ardList" style="display:none"></div>'
    + ((window._ARD.manufacturer || window._ARD.app_version)
      ? '<div style="padding:8px 0"><button class="btn" onclick="ardReset()">🎲 Вернуть на авто</button></div>'
      : '')
    + '<div id="ardMsg" style="font-size:var(--fs-sm);color:var(--hint);padding:2px 0"></div>';
}

async function ardLoad() {
  _ardMount();
  const box = document.getElementById('ardRows');
  if (box) box.innerHTML = _spinnerHtml;
  try {
    window._ARD = await api('/api/miniapp/autoreg/device');
    _ardRender();
  } catch(e) {
    if (box) box.innerHTML = errHtml(errRu(e,'Не удалось прочитать параметры устройства'),
                                     'ardLoad()');
  }
}

function ardPick(field) {
  const box = document.getElementById('ardList');
  if (!box || !window._ARD) return;
  if (box.style.display === 'block' && box.dataset.field === field) {
    box.style.display = 'none'; return;
  }
  box.dataset.field = field;
  box.style.display = 'block';
  const vals = (field === 'manufacturer' ? window._ARD.manufacturers : window._ARD.app_versions) || [];
  const cur = field === 'manufacturer' ? window._ARD.manufacturer : window._ARD.app_version;
  box.innerHTML = '<div class="row tap" onclick="ardSet(' + JSON.stringify(field) + ',null)">'
    + '<div class="row-ico" style="background:var(--bg2)">' + (cur ? '🎲' : '✅') + '</div>'
    + '<div class="row-body"><div class="row-name">Авто (любой)</div></div></div>'
    + vals.map(v => '<div class="row tap" onclick="ardSet(' + JSON.stringify(field) + ','
      + JSON.stringify(String(v)) + ')">'
      + '<div class="row-ico" style="background:var(--bg2)">' + (cur === v ? '✅' : '📱') + '</div>'
      + '<div class="row-body"><div class="row-name">' + esc(v) + '</div></div></div>').join('');
}

async function ardSet(field, val) {
  if (!window._ARD) return;
  const body = {manufacturer: window._ARD.manufacturer, app_version: window._ARD.app_version};
  body[field] = val;
  await _ardSave(body);
}

async function ardReset() {
  if (!await askConfirm('Вернуть параметры устройства на авто? Авторег снова будет '
      + 'брать случайное устройство на каждую регистрацию.')) return;
  await _ardSave({manufacturer: null, app_version: null});
}

async function _ardSave(body) {
  const msg = document.getElementById('ardMsg');
  if (msg) { msg.style.color = 'var(--hint)'; msg.textContent = 'Сохраняю…'; }
  try {
    window._ARD = await api('/api/miniapp/autoreg/device', {method:'POST', body:JSON.stringify(body)});
    _ardRender();
    const m2 = document.getElementById('ardMsg');
    if (m2) m2.textContent = '✅ Сохранено';
    tg.HapticFeedback?.notificationOccurred?.('success');
  } catch(e) {
    if (msg) { msg.style.color = 'var(--red)'; msg.textContent = '⚠️ ' + errRu(e,'Не сохранилось'); }
    tg.HapticFeedback?.notificationOccurred?.('error');
  }
}

async function openAutoreg() {
  push('s-autoreg');
  txt('autoregProList',_spinnerHtml);
  txt('autoregProMore','');
  loadAutoregPro();
  // Через `window`, а не голой ссылкой: нарезка держит в странице всё, что
  // открывашка экрана зовёт по имени, и блок устройства стоил бы байты на
  // КАЖДОМ открытии мини-аппа (урок из tests/test_miniapp_lazy.py).
  try { window['ardLoad'] && window['ardLoad'](); } catch(_) {}
}

async function loadAutoregProMore() { _arpOffset = _arpData.length; await loadAutoregPro(true); }

async function loadAutoregPro(keep) {
  if (!keep) { _arpData = []; _arpOffset = 0; }
  try {
    const d = await api('/api/miniapp/autoreg?limit='+ARP_PAGE+'&offset='+_arpOffset);
    const page = listOf(d, 'recent');
    _arpData = _arpOffset ? _arpData.concat(page) : page;
    const total = d.total_accounts||0;
    _arpTotal = (d.page && d.page.total != null) ? d.page.total : total;
    txt('arp-total', num(total));
    txt('arp-success', num(d.success_accounts||0));
    txt('arp-pending', num(d.pending_registrations||0));
    txt('arp-failed', num(d.failed_accounts||0));
    txt('m-autoreg-val', total+' '+plural(total, 'аккаунт', 'аккаунта', 'аккаунтов'));
    renderAutoregProBars(d.by_day||[]);
    autoregProApplyFilter();
  } catch(e) {
    txt('autoregProList', errHtml(errRu(e),'loadAutoregPro()'));
    txt('autoregProMore','');
  }
}

// Срез считается по ЗАГРУЖЕННЫМ строкам, и это сказано вслух: «🟢 Активные 12»
// из тридцати загруженных — не то же, что все активные во флоте, а молчать об
// этом значит выдавать страницу за весь ответ.
function autoregProApplyFilter() {
  let rows = _arpData;
  const f = _arpFilter;
  if (f==='active') rows = rows.filter(a=>a.acc_status==='active');
  else if (f==='pending') rows = rows.filter(a=>a.acc_status==='pending');
  else if (f==='failed') rows = rows.filter(a=>a.acc_status==='banned'||a.acc_status==='error');
  renderAutoregProList(rows);
  const el = document.getElementById('autoregProMore');
  if (!el) return;
  const more = moreBtn(_arpData.length, _arpTotal, 'loadAutoregProMore()');
  el.innerHTML = more + ((f!=='all' && _arpData.length)
    ? `<div style="font-size:var(--fs-xs);color:var(--hint);text-align:center">В срезе ${num(rows.length)} из ${num(_arpData.length)} загруженных${_arpTotal>_arpData.length?' (всего '+num(_arpTotal)+')':''}</div>`
    : '');
}

// byDay приходит С СЕРВЕРА: по всем аккаунтам за неделю, а не по странице.
function renderAutoregProBars(byDay) {
  const el = document.getElementById('autoregProBars');
  const labels = document.getElementById('autoregProLabels');
  if (!el) return;
  const rows = (byDay||[]).filter(r=>r && r.date);
  if (!rows.length) { el.innerHTML='<div class="empty-inline" style="width:100%">За неделю новых аккаунтов не было</div>'; if(labels) labels.innerHTML=''; return; }
  const days = rows.map(r=>[String(r.date), Number(r.count)||0])
                   .sort((a,b)=>a[0].localeCompare(b[0])).slice(-7);
  const max = Math.max(1,...days.map(d=>d[1]));
  el.innerHTML = days.map(([,v])=>{
    const h = Math.max(3, Math.round(v/max*46));
    return `<div style="flex:1;height:${h}px;background:var(--accent);border-radius:2px 2px 0 0;min-height:3px"></div>`;
  }).join('');
  if(labels) labels.innerHTML = days.map(([d])=>`<span>${d.slice(5)}</span>`).join('');
}

function renderAutoregProList(items) {
  const el = document.getElementById('autoregProList');
  if (!items.length) { el.innerHTML=empty('📱','Нет аккаунтов','Запустите пакетную регистрацию'); return; }
  el.innerHTML = items.map(a=>{
    const status = a.acc_status||'—';
    const sc = status==='active'?'b-gr':status==='banned'?'b-rd':status==='pending'?'b-or':'b-gy';
    const phone = a.phone||'—';
    const name = a.first_name||a.username||phone;
    const date = (a.added_at||a.created_at) ? dt(a.added_at||a.created_at,'d') : '';
    return `<div class="li">
      <div class="ava ava-green">📱</div>
      <div class="li-body">
        <div class="li-name">${esc(name)}</div>
        <div class="li-sub">${esc(phone)} · ${date}</div>
      </div>
      <span class="badge ${sc}">${esc(accRu(status))}</span>
    </div>`;
  }).join('');
}

function openAutoregProModal() {
  document.getElementById('arp-count').value='10';
  document.getElementById('arp-err').style.display='none';
  document.getElementById('arp-btn').disabled=false;
  document.getElementById('arp-btn').textContent='📱 Запустить пакет';
  document.getElementById('mo-autoreg-pro').classList.add('show');
}

async function submitAutoregPro() {
  const errEl = document.getElementById('arp-err');
  errEl.style.display='none';
  const count = parseInt(document.getElementById('arp-count').value)||10;
  const country = document.getElementById('arp-country').value;
  if (count<1||count>50) { errEl.textContent='Количество: от 1 до 50'; errEl.style.display='block'; return; }
  if (!await askConfirm(`Зарегистрировать ${count} ${plural(count,'аккаунт','аккаунта','аккаунтов')} через SMS-сервис? Списываются средства сервиса за номера.`)) return;
  const btn = document.getElementById('arp-btn');
  btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const r = await api('/api/miniapp/autoreg', {method:'POST', body:JSON.stringify({count, country})});
    toast(`📱 Авторегистрация ${r.count} акк. запущена (#${r.op_id}). Прогресс — в разделе Операции.`);
    closeModal('mo-autoreg-pro');
    loadAutoregPro();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); errEl.style.display='block'; }
  finally { btn.disabled=false; btn.textContent='📱 Запустить пакет'; }
}

async function autoregProCheckAll() {
  toast('🔍 Проверяю все аккаунты…');
  try {
    await api('/api/miniapp/accounts/check_all', {method:'POST'});
    toast('✅ Проверка запущена');
    loadAutoregPro();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function autoregProFilter(filter, el) {
  document.querySelectorAll('#autoregProSeg .seg-opt').forEach(o=>o.classList.remove('on'));
  if(el) el.classList.add('on');
  _arpFilter = filter;
  autoregProApplyFilter();
}
