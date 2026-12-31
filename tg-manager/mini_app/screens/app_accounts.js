'use strict';
/* Аккаунты: профиль, прокси, заметка, стадии, кластер и метка, сброс остывания, выгрузка сессии, массовые действия и живая консоль аккаунта.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Accounts ────────────────────────────────────────────────────
async function removeChannel(chId, _el, label) {
  const note = 'Он пропадёт из списков и не будет браться в работу; импорт с аккаунтов его не вернёт. Сам канал в Telegram не удаляется — для этого «💥 Удалить в Telegram». Вернуть: «🗑 Удалённые и недоступные».';
  const confirmed = label
    ? await askConfirm(`Убрать «${label}» из Infragram?\n${note}`)
    : await confirmDelete('Удалить из системы канал', _el, note);
  if (!confirmed) return;
  try {
    await api(`/api/miniapp/channel/${chId}`, {method:'DELETE'});
    toast('🗑 Канал удалён из системы');
    back(); loadAccounts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openRemovedChannels(channelId = '', more) {
  channelId = String(channelId || '');
  const modal = document.getElementById('mo-removed-channels');
  const box = document.getElementById('rmChList');
  if (!modal || !box) return;
  if (!more) {
    if (TK === false) return;
    box.removalView?.watch.abort();
    const opened = box.removalView = {channelId, auth:_editorAuth(), rows:[], loading:false, watch:new AbortController()};
    // Вернулись в приложение под другим входом: список и кнопки «Вернуть»
    // прежнего входа закрываются, а не ждут нажатия.
    const check = () => {
      if (box.removalView !== opened) return opened.watch.abort();
      if (opened.auth === _editorAuth() && TK !== false) return;
      _clearRemovedChannelView(opened);
      closeModal('mo-removed-channels');
    };
    const signal = {signal:opened.watch.signal};
    for (const event of ['focus', 'pageshow', 'storage']) window.addEventListener(event, check, signal);
    document.addEventListener('visibilitychange', check, signal);
    showModal('mo-removed-channels');
    box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  }
  const view = box.removalView;
  const current = () => {
    if (view !== box.removalView || !box.isConnected || !modal.classList.contains('show')) return false;
    if (view.auth === _editorAuth()) return true;
    box.innerHTML = errHtml('Сеанс изменился. Откройте список заново.', retryCall('openRemovedChannels', channelId));
    return false;
  };
  if (!view || view.channelId !== channelId || view.loading || !current()) return;
  const footer = more ? box.querySelector('[data-rmch-footer]') : null;
  if (more && !footer) return;
  const retry = retryCall('openRemovedChannels', channelId, 1);
  const off = more ? view.rows.length : 0;
  view.loading = true;
  if (footer) {
    footer.setAttribute('aria-busy', 'true');
    const button = footer.querySelector('button');
    if (button) {
      // Native disabled drops keyboard focus in Chromium. view.loading already
      // blocks repeat activation, so keep focus until the response is rendered.
      button.setAttribute('aria-disabled', 'true');
      button.textContent = 'Загружаю…';
    }
  }
  const renderFooter = html => {
    const focus = footer.contains(document.activeElement);
    footer.removeAttribute('aria-busy');
    footer.innerHTML = html;
    if (focus) (footer.querySelector('button') || footer).focus({preventScroll:true});
  };
  try {
    const d = await api('/api/miniapp/channels/removed?limit=200&offset=' + off +
      (channelId ? '&channel_id=' + encodeURIComponent(channelId) : ''));
    if (!current()) return;
    if (!Array.isArray(d) && !Array.isArray(d?.channels))
      throw new Error('Получен некорректный список ресурсов');
    const page = listOf(d, 'channels');
    const rows = off ? view.rows.concat(page) : page;
    const total = totalOf(d, rows);
    if (!rows.length) {
      box.innerHTML = empty('✅', 'Пусто', channelId
        ? 'Этот ресурс уже отсутствует в списке восстановления'
        : 'Удалённых и недоступных каналов нет');
      return;
    }
    const html = page.map(c => {
      const id = String(c.channel_id_text ?? c.channel_id);
      const name = c.title || (c.username ? '@'+c.username : 'Канал #'+c.channel_id);
      const why = c.reason === 'gone'
        ? '<span class="badge b-rd">⛔ Недоступен в Telegram</span>'
        : '<span class="badge b-gy">🗑 Удалён вами</span>';
      const hint = c.reason === 'gone' && c.detail ? `<div class="li-sub">${esc(c.detail)}</div>` : '';
      const unavailable = c.can_restore === false
        ? `<div class="li-sub">${esc(c.restore_reason || 'Нет сохранённой привязки к аккаунту')}</div>` : '';
      const restore = unavailable ? '' :
        `<button class="btn btn-s" style="padding:6px 10px;min-width:0;font-size:var(--fs-sm)" data-restore-channel="${esc(id)}" data-restore-scope="${esc(channelId)}" onclick="restoreRemovedChannel(this.dataset.restoreChannel, this)">↩️ Вернуть</button>`;
      return `<div class="li" style="cursor:default"><div class="li-body"><div class="li-name">${esc(name)}</div>${why}${hint}${unavailable}</div>${restore}</div>`;
    }).join('');
    const next = moreBtn(rows.length, total, retry);
    if (footer) {
      footer.insertAdjacentHTML('beforebegin', html);
      renderFooter(page.length || !next ? next :
        errHtml('Список изменился. Обновите его.', retryCall('openRemovedChannels', channelId)));
    } else {
      box.innerHTML = html + '<div data-rmch-footer aria-live="polite" tabindex="-1">' + next + '</div>';
    }
    view.rows = rows;
  } catch(e) {
    if (!current()) return;
    if (footer) renderFooter(errHtml(errRu(e, 'Не удалось загрузить следующую страницу'), retry));
    else box.innerHTML = errHtml(errRu(e), retryCall('openRemovedChannels', channelId));
  } finally {
    view.loading = false;
  }
}

function _clearRemovedChannelView(view) {
  const box = document.getElementById('rmChList');
  if (!box || box.removalView !== view) return;
  view.watch.abort();
  box.removalView = null;
  box.replaceChildren();
}

function _removedChannelViewActive(view) {
  const modal = document.getElementById('mo-removed-channels'), box = document.getElementById('rmChList');
  return !!view && box?.removalView === view && box.isConnected && !!modal?.classList.contains('show')
    && TK !== false && _editorAuth() === view.auth;
}

async function restoreRemovedChannel(chId, el) {
  const box = document.getElementById('rmChList'), view = box?.removalView;
  const active = () => _removedChannelViewActive(view);
  if (!active() || !el || !el.isConnected || !box.contains(el) || el.disabled
      || el.dataset.restoreChannel !== String(chId)) return;
  const path = '/api/miniapp/channel/' + encodeURIComponent(chId) + '/restore';
  const key = 'POST ' + path + ' ';
  // Запись не делится с другим входом и не повторяется после перевхода;
  // принятая запись может завершиться после закрытия, но окно не откроет.
  const pending = view.auth.pending;
  if (pending.has(key)) return;
  el.disabled = true;
  const task = _apiRaw(path, {method:'POST', editorScope:view.auth, editorActive:active, noAuthReplay:true});
  pending.set(key, task);
  try {
    await task;
    if (!active()) return;
    toast('↩️ Канал возвращён в систему — он снова в списке каналов');
    await openRemovedChannels(view.channelId);
  } catch(e) {
    if (active()) toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {
    if (pending.get(key) === task) pending.delete(key);
    if (active() && el.isConnected) el.disabled = false;
  }
}

// ── Профиль аккаунта (модалка) ──────────────────────────────────
function openAccProfile(id, op) {
  AP_ACC_ID = id;
  AP_MASS = false;
  const e=document.getElementById('apErr'); if(e) e.textContent='';
  document.getElementById('apOp').value=op||'name';
  apToggle();
  showModal('mo-acc-profile');
}

// ── Прокси аккаунта ─────────────────────────────────────────────
async function openAccProxy(id, currentPid) {
  const scope=_editorAuth();
  if(!scope?.token || !Number.isSafeInteger(Number(id)) || Number(id)<=0) return;
  const modal=document.getElementById('mo-acc-proxy');
  const sel=document.getElementById('apxSel'), btn=document.getElementById('apxBtn'), err=document.getElementById('apxErr');
  const original=String(currentPid??'');
  const message=value=>{ err.textContent=value; err.style.display=value?'block':'none'; };
  const edit=APX_EDIT={id,scope,sel,btn,message,ready:false,busy:false,changed:false};
  const current=edit.current=()=>APX_EDIT===edit && scope===_editorAuth() && modal.classList.contains('show');
  const valid=edit.valid=()=>edit.ready && edit.changed && sel.value!==original && !sel.selectedOptions[0]?.disabled && sel.selectedIndex>=0;
  message(''); btn.disabled=true; btn.textContent='Сохранить'; sel.disabled=true;
  sel.replaceChildren(new Option('Загрузка…',''));
  sel.onchange=()=>{ if(current() && !edit.busy){edit.changed=true;btn.disabled=!valid();} };
  showModal('mo-acc-proxy');
  try {
    const d=await api('/api/miniapp/proxies?limit='+PROXY_PICK_LIMIT+'&offset=0',{editorScope:scope,editorActive:current});
    if(!current()) return;
    const list=Array.isArray(d)?d:d?.proxies;
    if(!Array.isArray(list)) throw Error('Не удалось загрузить список прокси');
    const options=[new Option('🚫 Без прокси (напрямую / CF relay)','')];
    const seen=new Set();
    for(const p of list){
      const pid=String(p?.id??'');
      if(!/^[1-9][0-9]{0,15}$/.test(pid)||seen.has(pid)||typeof p.id==='number'&&!Number.isSafeInteger(p.id)) throw Error('Не удалось загрузить список прокси');
      seen.add(pid);
      options.push(new Option((p.label||p.proxy_url||'Прокси #'+pid)+(p.geo_country?' · '+p.geo_country:''),pid));
    }
    if(!options.some(o=>o.value===original)){
      const retained=new Option('Текущий прокси остаётся','__retain');
      retained.disabled=true; options.unshift(retained);
      message('Текущий прокси остаётся: его нет в загруженном списке.');
    }
    sel.replaceChildren(...options);
    sel.insertAdjacentHTML('beforeend',_proxyTruncOption(d,list.length));
    sel.value=options[0].value==='__retain'?'__retain':original;
    edit.ready=true; sel.disabled=false;
  } catch(e) {
    if(!current()) return;
    sel.replaceChildren(new Option('Ошибка загрузки',''));
    message(errRu(e,'Не удалось загрузить список прокси'));
  }
}

async function submitAccProxy() {
  const edit=APX_EDIT;
  if(!edit?.current() || edit.busy || !edit.valid()) return;
  const {sel,btn,message,id,scope,current}=edit;
  const proxy_id=sel.value||null;
  edit.busy=true; sel.disabled=true; btn.disabled=true; btn.textContent='Сохраняю…'; message('');
  try {
    const result=await api('/api/miniapp/account/'+id+'/proxy',{method:'POST',body:JSON.stringify({proxy_id}),editorScope:scope,editorActive:current});
    if(!current()) return;
    if(result?.ok!==true||(proxy_id===null?result.proxy_id!==null:String(result.proxy_id)!==proxy_id)){
      edit.ready=false;
      message('Не удалось подтвердить изменение. Перечитайте карточку аккаунта.');
      return;
    }
    toast(proxy_id?'✅ Прокси назначен':'✅ Прокси снят');
    closeModal('mo-acc-proxy');
    openAccount(id);
  } catch(e) { if(current()){edit.ready=false;message(errRu(e,'Не удалось подтвердить изменение')+' Перечитайте карточку аккаунта.');} }
  finally { if(current()){edit.busy=false;sel.disabled=!edit.ready;btn.disabled=!edit.valid();btn.textContent='Сохранить';} }
}

// ── Заметка аккаунта ────────────────────────────────────────────
function showAccEditor(kind,id,prefix) {
  const modal=document.getElementById('mo-acc-'+kind);
  accEditor?.modal.classList.remove('show');
  const btn=document.getElementById(prefix+'Btn'),err=document.getElementById(prefix+'Err');
  accEditor={kind,id,session:_editorAuth(),modal,btn,err};
  err.textContent=''; btn.disabled=false; btn.textContent='Сохранить';
  showModal(modal.id);
}

async function saveAccEditor(kind, body, update, message) {
  if(!accEditor) return;
  const editor=accEditor, {id,session,modal,btn,err}=editor;
  const shown=()=>editor===accEditor && modal.classList.contains('show');
  if(editor.kind!==kind || btn.disabled || !shown()) return;
  err.textContent=''; btn.disabled=true; btn.textContent='Сохраняю…';
  try {
    await api('/api/miniapp/account/'+id+'/'+kind,{method:'POST',body:JSON.stringify(body),editorScope:session});
    if(!shown() || session!==_editorAuth()) return;
    const detail=window._accDetail, same=String(detail?.id)===String(id);
    if(same) Object.assign(detail,update);
    toast(message); closeModal(modal.id);
    if(kind==='meta' && same && STACK.at(-1)==='s-accdetail') openAccount(id);
  } catch(e){ if(shown() && session===_editorAuth()) err.textContent=errRu(e,'Ошибка'); }
  finally {
    if(shown()){
      btn.disabled=session!==_editorAuth(); btn.textContent='Сохранить';
      if(btn.disabled) err.textContent='Сеанс изменился. Откройте форму заново.';
    }
  }
}

// Проект аккаунта — подпись, по которой владелец делит аккаунты по задачам
// (в боте: Аккаунт → CRM → Проект). Пустое значение снимает проект.
async function setAccProject(id) {
  const session = _editorAuth(), cur = window._accDetail;
  const same = () => String(window._accDetail?.id) === String(id) && session === _editorAuth();
  const v = await askPrompt('Проект аккаунта', {value: (same() && cur.project) || '', placeholder: 'Например: магазин; пусто — без проекта'});
  if (v === null || !same()) return;
  try {
    const r = await api('/api/miniapp/account/'+id+'/project', {method:'POST', body:JSON.stringify({project:v}), editorScope:session});
    if (!same()) return;
    window._accDetail.project = r.project || null;
    toast(r.project ? '✅ Проект: '+r.project : '✅ Проект снят');
    if (STACK.at(-1) === 's-accdetail') openAccount(id);
  } catch(e) { if (same()) toast('⚠️ '+errRu(e, 'Не удалось сохранить проект')); }
}

function openAccNote(id, item = window._accDetail) {
  document.getElementById('antText').value=item?.account_notes||'';
  showAccEditor('note',id,'ant');
}

function submitAccNote() {
  const note=document.getElementById('antText').value.trim();
  return saveAccEditor('note',{note},{account_notes:note},'✅ Заметка сохранена');
}

// ── CRM-статусы аккаунта (жизненный цикл) ───────────────────────
// Этап — это пометка владельца («куда я его определил»), а не здоровье.
// Значок «✅ Готов» у имени рядом с бейджем состояния «🔧 Нужна починка»
// читался как противоречие: аккаунт и готов, и сломан. Поэтому этап пишется
// словом «Этап:» и без значка — значки в строке остаются только у состояния.
function stageBadge(stage) {
  const s = ACC_STAGES[stage]; if(!s) return '';
  return `<span class="badge" style="background:var(--sep);color:var(--hint)" title="Этап работы — его ставите вы, на состояние аккаунта он не влияет">Этап: ${s.label.toLowerCase()}</span>`;
}

// ── Кластер / метка аккаунта ────────────────────────────────────
function openAccMeta(id, d = window._accDetail || {}) {
  document.getElementById('amLabel').value=d.first_name||'';
  document.getElementById('amCluster').value=d.cluster||'';
  document.getElementById('amStage').value=d.stage||'';
  showAccEditor('meta',id,'am');
}

function submitAccMeta() {
  const label=document.getElementById('amLabel').value.trim();
  const cluster=document.getElementById('amCluster').value.trim();
  const stage=document.getElementById('amStage').value;
  if(!label){ document.getElementById('amErr').textContent='Укажите метку'; return; }
  return saveAccEditor('meta',{label,cluster,stage},
    {first_name:label,cluster:cluster||null,stage:stage||null},'✅ Сохранено');
}

function openMassStage() {
  if (!_massSelCount()) { toast('❗ Выберите хотя бы один аккаунт'); return; }
  massStageScope = _massSel();
  const e=document.getElementById('msErr'); if(e) e.textContent='';
  showModal('mo-acc-stage');
}

async function submitMassStage() {
  const err=document.getElementById('msErr'); err.textContent='';
  const stage=document.getElementById('msStage').value;
  if (!massStageScope) { err.textContent='Не выбраны аккаунты'; return; }
  const btn=document.getElementById('msBtn'); btn.disabled=true; btn.textContent='Применяю…';
  try {
    const r=await api('/api/miniapp/accounts/mass',{method:'POST',body:JSON.stringify({op:'set_stage', target_stage:stage, ...massStageScope})});
    const nm = stage ? (ACC_STAGES[stage]?ACC_STAGES[stage].label:stage) : 'без статуса';
    toast(`✅ Перемещено в «${nm}»: ${r.count}`);
    closeModal('mo-acc-stage'); toggleAccSelMode(); loadAccounts();
  } catch(e){ err.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='Применить'; }
}

function apToggle() {
  const op=document.getElementById('apOp').value;
  const show=(id,on)=>{const el=document.getElementById(id);if(el)el.style.display=on?'':'none';};
  show('apF-name', op==='name'); show('apF-avatar', op==='avatar'); show('apF-2fa', op==='2fa');
  show('apF-username', op==='username'); show('apF-privacy', op==='privacy');
  show('apF-reset2fa', op==='reset_2fa'||op==='known_2fa');
  const info=document.getElementById('apF-info'); if(info){ info.textContent = AP_INFO[op]||''; info.style.display = AP_INFO[op]?'':'none'; }
}

async function submitAccProfile() {
  const errEl=document.getElementById('apErr'); errEl.textContent='';
  const op=document.getElementById('apOp').value;
  // «Получить код входа» — инлайн, одиночный аккаунт.
  if(op==='login_code'){
    if(AP_MASS){ errEl.textContent='Код входа доступен только для одного аккаунта'; return; }
    const btn=document.getElementById('apBtn'); btn.disabled=true; btn.textContent='Читаю…';
    try{
      await requestAccountLoginCode(AP_ACC_ID);
    }catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
    finally{ btn.disabled=false; btn.textContent='Применить'; }
    return;
  }
  if(op==='known_2fa'){
    if(AP_MASS){ errEl.textContent='Только для одного аккаунта'; return; }
    const pw=document.getElementById('apResetCurPass').value.trim();
    if(!pw){ errEl.textContent='Укажите пароль 2FA'; return; }
    const btn=document.getElementById('apBtn'); btn.disabled=true; btn.textContent='Сверяю…';
    try{
      await api(`/api/miniapp/account/${AP_ACC_ID}/twofa_known`,{method:'POST',body:JSON.stringify({password:pw})});
      toast('✅ Пароль 2FA верный и сохранён'); closeModal('mo-acc-profile'); openAccount(AP_ACC_ID);
    }catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
    finally{ btn.disabled=false; btn.textContent='Применить'; }
    return;
  }
  // «Проверка ограничений» одиночного — инлайн, вердикт сразу.
  if(op==='check_restriction' && !AP_MASS){
    const btn=document.getElementById('apBtn'); btn.disabled=true; btn.textContent='Проверяю…';
    try{
      const r=await api(`/api/miniapp/account/${AP_ACC_ID}/check_restriction`,{method:'POST'});
      if(r.deleted) toast('❌ Аккаунт удалён / не авторизован');
      else if(r.restricted) toast('⛔ Ограничен: '+(r.reason||'без причины'));
      else toast('✅ Аккаунт жив, без ограничений'+(r.username?(' (@'+r.username+')'):''));
    }catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
    finally{ btn.disabled=false; btn.textContent='Применить'; }
    return;
  }
  const payload={op};
  if(op==='name'){ payload.first_name=document.getElementById('apFirst').value.trim(); payload.last_name=document.getElementById('apLast').value.trim(); payload.about=document.getElementById('apAbout').value.trim(); if(!payload.first_name){errEl.textContent='Укажите имя';return;} }
  else if(op==='avatar'){ payload.avatar_url=document.getElementById('apAvatar').value.trim(); if(!payload.avatar_url){errEl.textContent='Укажите ссылку';return;} }
  else if(op==='username'){ payload.username=document.getElementById('apUsername').value.trim().replace(/^@/,''); if(!payload.username){errEl.textContent='Укажите username';return;} }
  else if(op==='privacy'){ payload.privacy_key=document.getElementById('apPrivKey').value; payload.privacy_allow=document.getElementById('apPrivAllow').value==='1'; }
  else if(op==='reset_2fa'){ payload.current_password=document.getElementById('apResetCurPass').value.trim(); if(!payload.current_password){errEl.textContent='Укажите текущий пароль 2FA';return;} }
  else if(op==='2fa'){ payload.new_password=document.getElementById('apNewPass').value.trim(); payload.current_password=document.getElementById('apCurPass').value.trim(); payload.hint=document.getElementById('apHint').value.trim(); if(!payload.new_password){errEl.textContent='Укажите новый пароль';return;} }
  else if(op==='close_sessions'||op==='clear_bio'||op==='remove_username'||op==='remove_avatar'||op==='set_online'||op==='check_restriction'){ /* без полей (check_restriction здесь — только масс-режим) */ }
  else { errEl.textContent='Неизвестная операция'; return; }
  const btn=document.getElementById('apBtn'); btn.disabled=true; btn.textContent='Применяю…';
  try {
    let r;
    if (AP_MASS) {
      // Массовый режим меняет РЕАЛЬНЫЕ аккаунты, и часть операций не откатить:
      // 2FA-пароль потом не вспомнить, закрытые сессии не вернуть. Одиночный
      // режим спрашивать не обязан — там видно, чей это аккаунт; в массовом
      // человек не видит списка и должен узнать, скольких это коснётся.
      const _apOpt = document.querySelector('#apOp option[value="' + op + '"]');
      const _apWhat = _apOpt ? (_apOpt.textContent || op).trim() : op;
      const {selection, count: _apN} = AP_MASS_SCOPE;
      const _apWarn = (op === '2fa')
        ? '\n\n⚠️ Пароль 2FA восстановить нельзя. Потеряете его — потеряете аккаунты.'
        : (op === 'close_sessions')
        ? '\n\n⚠️ Сторонние сессии закроются без возврата: где аккаунт был залогинен, туда придётся входить заново.'
        : (op === 'reset_2fa')
        ? '\n\n⚠️ Защита аккаунтов будет снята.'
        : '';
      if (!await askConfirm('«' + _apWhat + '» на ' + _apN + ' '
            + plural(_apN, 'аккаунте', 'аккаунтах', 'аккаунтах') + '?' + _apWarn)) {
        return;  // кнопку вернёт finally этого же try
      }
      Object.assign(payload, selection);
      r = await api('/api/miniapp/accounts/mass', {method:'POST', body:JSON.stringify(payload)});
      toast(`✅ Поставлено в очередь для ${r.count??_apN} аккаунтов`);
      closeModal('mo-acc-profile');
      toggleAccSelMode();
    } else {
      r = await api(`/api/miniapp/account/${AP_ACC_ID}/profile`,{method:'POST',body:JSON.stringify(payload)});
      // единичный аккаунт исполняется инлайн — показываем реальный результат
      toast('✅ '+(r.label||'Готово')+' — выполнено');
      closeModal('mo-acc-profile');
    }
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='Применить'; }
}

// ── Редактирование канала (модалка) ─────────────────────────────
function openChanEdit(id) {
  CE_CH_ID = id;
  const e=document.getElementById('ceErr'); if(e) e.textContent='';
  document.getElementById('ceValue').value='';
  document.getElementById('ceOp').value='title'; ceToggle();
  showModal('mo-chan-edit');
}

function ceToggle() {
  const op=document.getElementById('ceOp').value;
  const lbl = op==='about'?'Новое описание *':op==='username'?'Новый username (без @) *':op==='avatar'?'Ссылка на картинку *':'Новое название *';
  document.getElementById('ceLbl').textContent = lbl;
  // Для аватара показываем загрузчик файла и подсказку; значение — URL картинки.
  const _isAv = op==='avatar';
  const _pick=document.getElementById('ceAvatarPick'); if(_pick) _pick.style.display=_isAv?'block':'none';
  const _hint=document.getElementById('ceAvatarHint'); if(_hint) _hint.style.display=_isAv?'block':'none';
  const _val=document.getElementById('ceValue'); if(_val) _val.placeholder=_isAv?'https://… или загрузите файл':'';
}

async function submitChanEdit() {
  const errEl=document.getElementById('ceErr'); errEl.textContent='';
  const op=document.getElementById('ceOp').value;
  const value=document.getElementById('ceValue').value.trim();
  if(!value){ errEl.textContent='Укажите значение'; return; }
  const btn=document.getElementById('ceBtn'); btn.disabled=true; btn.textContent='Применяю…';
  try {
    const r=await api(`/api/miniapp/channel/${CE_CH_ID}/edit`,{method:'POST',body:JSON.stringify({op,value})});
    toast(`✅ Поставлено в очередь (#${r.op_id})`); closeModal('mo-chan-edit');
    if(r.op_id) pollOpResult(r.op_id, 'Изменение канала');
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='Применить'; }
}

async function getChannelInviteLink(chId) {
  toast('🔗 Получаю ссылку…');
  try {
    const r=await api(`/api/miniapp/channel/${chId}/invite_link`);
    if(r.invite_link){
      const copied = await copyToClipboard(r.invite_link, '🔗 Ссылка скопирована');
      // Ссылку показываем всегда: если буфер недоступен, её нужно забрать глазами.
      if(tg?.showPopup){ tg.showPopup({title:'Инвайт-ссылка', message:r.invite_link, buttons:[{type:'ok'}]}); }
      else if(!copied){ toast('🔗 '+r.invite_link); }
    } else { toast('⚠️ Ссылка недоступна'); }
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function promoteChannel(chId) {
  // Раньше кнопка сразу делала админами ВЕСЬ флот. Теперь — выбор: один аккаунт
  // из флота, пользователь по @юзернейму, или (как прежде) весь флот.
  const choice = await askChoice('Назначить администратора', [
    {label:'👤 Один аккаунт флота', sub:'Выбрать из списка и сделать админом', value:'one'},
    {label:'🔗 По @юзернейму', sub:'Назначить админом по юзернейму', value:'uname'},
    {label:'👥 Весь флот админами', sub:'Сделать админами все аккаунты', value:'all'},
  ]);
  if (!choice) return;
  if (choice === 'all') return promoteChannelAll(chId);
  if (choice === 'uname') {
    const u = ((await askPrompt('Юзернейм пользователя', {placeholder:'@username'}))||'').trim();
    if (!u) return;
    return _promoteOne(chId, {username: u.replace(/^@/,'')});
  }
  // Выбор одного аккаунта флота — общим пикером: `?limit=500` здесь молча
  // превращался в двести строк (ручка режет потолок на сервере), а список в
  // askChoice ни итога не называл, ни поиска не имел, то есть двести первый
  // аккаунт администратором назначить было нельзя.
  const picked = await pickAccounts({
    title: 'Кого сделать админом', multi: false, filter: 'active',
  });
  if (!picked) return;
  return _promoteOne(chId, {account_id: picked});
}

async function promoteChannelAll(chId) {
  if(!await askConfirm('Назначить ВСЕ аккаунты администраторами этого канала?')) return;
  try {
    const r=await api(`/api/miniapp/channel/${chId}/promote`,{method:'POST'});
    toast(`👑 Поставлено в очередь (#${r.op_id})`);
    if(r.op_id) pollOpResult(r.op_id, 'Назначение админов');
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function _promoteOne(chId, payload) {
  toast('👑 Назначаю администратора…');
  try {
    const r = await api(`/api/miniapp/channel/${chId}/promote_one`,{method:'POST',body:JSON.stringify(payload)});
    tg.HapticFeedback?.notificationOccurred('success');
    toast(r.label || '✅ Готово');
  } catch(e){ toast('⚠️ '+errRu(e,'Не удалось назначить администратора')); }
}

async function postStory(id) {
  const media_url = ((await askPrompt('Фото/видео для истории', {placeholder:'http/https ссылка'}))||'').trim();
  if(!media_url) return;
  const caption = ((await askPrompt('Подпись к истории', {placeholder:'необязательно', multiline:true}))||'').trim();
  toast('📸 Публикую историю…');
  try {
    const r = await api(`/api/miniapp/account/${id}/post_story`,{method:'POST',body:JSON.stringify({media_url,caption,period_hours:24})});
    toast(r.label || '✅ История опубликована');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function appealSpamblock(id) {
  if(!await askConfirm('Запросить снятие спамблока через @SpamBot для этого аккаунта?')) return;
  toast('🛡 Обращаюсь к @SpamBot…');
  try {
    const r = await api(`/api/miniapp/account/${id}/spamblock_appeal`, {method:'POST'});
    toast(r.label || '✅ Готово');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function massCheckAccounts() {
  // Глубина проверки — выбор владельца: быстрая годится для ежедневного
  // взгляда на флот, полная нужна, когда подозревают спамблок.
  const mode = await askChoice('Как проверить все аккаунты?', [
    {value:'full', label:'🔍 Полная', sub:'Сессия, удаление, заморозка и спамблок через @SpamBot. Дольше, каждый аккаунт пишет @SpamBot.'},
    {value:'quick', label:'⚡ Быстрая', sub:'Только сессия, удаление и заморозка. Спамблок не проверяется.'},
  ]);
  if (!mode) return;
  if (!await askConfirm('Проверить все аккаунты? Рабочие, ошибочно отключённые, будут восстановлены.')) return;
  try {
    const r = await api('/api/miniapp/accounts/check', {method:'POST', body: JSON.stringify({spambot: mode === 'full'})});
    toast(`🔍 Проверка ${r.count} ${plural(r.count,'аккаунту','аккаунтам','аккаунтам')} запущена (#${r.op_id}). Результат придёт в бот.`);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Поднять флот: снять залипшие блокировки с переподключённого флота ───
// ── Поднять флот: снять залипшие блокировки с переподключённого флота ──────
async function reviveFleet() {
  // Скольких поднимет — С СЕРВЕРА и тем же условием, которым работает сам
  // подъём: текст перечислял, ЧТО снимется, но на флоте с одним залипшим и на
  // флоте, где залипли все двести, он был одинаковым.
  let _rv = null;
  try { _rv = await api('/api/miniapp/accounts/revive/preview'); } catch(e) { _rv = null; }
  if (_rv && !_rv.stuck) {
    toast(_rv.busy_skipped
      ? `🚀 Залипших нет · ${num(_rv.busy_skipped)} заняты операцией`
      : '🚀 Залипших блокировок нет — флот и так свободен');
    return;
  }
  const _rn = _rv ? Number(_rv.stuck||0) : null;
  if (!await askConfirm((_rn!=null
      ? `Поднять флот: снять залипшие блокировки с ${num(_rn)} ${plural(_rn,'аккаунта','аккаунтов','аккаунтов')}?`
      : 'Поднять флот?')
    + '\n\nСнимется зависший «в работе», кулдаун, обнулённое доверие — недавно переподключённый флот сразу заработает.'
    + (_rv && _rv.busy_skipped ? `\nЗаняты операцией и не тронуты: ${num(_rv.busy_skipped)}.` : '')
    + '\nРеально мёртвые сессии монитор пометит заново.')) return;
  try {
    const r = await api('/api/miniapp/accounts/revive', {method:'POST'});
    const _busy = r.busy_skipped || 0;
    toast(`🚀 Флот поднят: разблокировано ${r.revived||0} аккаунтов`
          + (_busy ? `, ${_busy} заняты операцией и не тронуты` : ''));
    if (typeof loadAccounts==='function') loadAccounts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Unbind proxy ────────────────────────────────────────────────
async function unbindAccProxy(id) {
  if (!await askConfirm('Снять прокси с этого аккаунта? Он будет работать напрямую.')) return;
  try {
    await api(`/api/miniapp/account/${id}/proxy`, {method:'POST', body:JSON.stringify({proxy_id:null})});
    toast('🔌 Прокси снят');
    openAccount(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Export session ──────────────────────────────────────────────
async function exportAccSession(id) {
  if (!await askConfirm('Экспортировать сессию аккаунта? Сессия будет скопирована в буфер обмена.')) return;
  try {
    const r = await api(`/api/miniapp/account/${id}/action/export_session`, {method:'POST'});
    if (r.session) {
      await copyToClipboard(r.session, '💾 Сессия скопирована в буфер обмена');
    } else {
      toast(errRu(r,'⚠️ Не удалось экспортировать'));
    }
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Export tdata (Telegram Desktop) ─────────────────────────────
// Сессия → папка tdata: открыть аккаунт в Telegram Desktop у себя. Один ключ
// с двух адресов Telegram отзывает, поэтому аккаунт по умолчанию ставится на
// паузу в Infragram. Архив приходит документом в чат с ботом.
async function exportAccTdata(id) {
  if (!await askConfirm('Выгрузить tdata? Аккаунт встанет на паузу.')) return;
  const pass = await askPrompt('Пароль tdata (можно пусто)');
  if (pass === null) return;
  try {
    const r = await api(`/api/miniapp/account/${id}/action/export_tdata`,
      {method:'POST', body: JSON.stringify({pause: true, passcode: pass || ''})});
    if (r.zip_b64) {
      const a = document.createElement('a');
      a.href = 'data:application/zip;base64,' + r.zip_b64; a.download = r.filename;
      document.body.appendChild(a); a.click(); a.remove();
    }
    toast('🗂 ' + r.filename + (r.sent ? ' в чате с ботом' : ''));
    openAccount(id);
  } catch(e) { if (!e || !e.cancelled) toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Reset cooldown ──────────────────────────────────────────────
async function resetAccCooldown(id) {
  if (!await askConfirm('Сбросить кулдаун этого аккаунта? Аккаунт станет доступен немедленно.')) return;
  try {
    await api(`/api/miniapp/account/${id}/action/reset_cooldown`, {method:'POST'});
    toast('⚡ Кулдаун сброшен');
    openAccount(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function renderChPreview(list, total, active) {
  const el = document.getElementById('chPreview');
  if (!el) return;
  if (!list.length) { el.innerHTML=empty('📡','Нет каналов','Создайте сеть каналов или импортируйте существующие',
      {label:'📡 Фабрика каналов', fn:'openChannelFactory()'}); return; }
  const totalN = (total!=null ? total : list.length);
  const preview = list.slice(0,3);
  const more = totalN - 3;
  el.innerHTML = preview.map(c=>{
    const name = c.title||(c.username?'@'+c.username:'Канал #'+c.channel_id);
    const type = c.type==='supergroup'?'💬':c.type==='channel'?'📡':'💬';
    return `<div class="li tap" role="button" tabindex="0" data-chpreview>
      <div class="ava ava-purple">${type}</div>
      <div class="li-body">
        <div class="li-name">${esc(name)}</div>
        <div class="li-sub">${num(c.member_count||0)} участников</div>
      </div>
      <span class="chev">›</span>
    </div>`;
  }).join('') + (more>0
    ? `<div class="li tap" role="button" tabindex="0" data-chpreview><div class="ava ava-purple">+${more}</div><div class="li-body"><div class="li-name">Показать все ${totalN} каналов</div></div><span class="chev">›</span></div>`
    : '');
  el.querySelectorAll('[data-chpreview]').forEach((node,i)=>{
    const open=()=>{
      if(!active()) return;
      if(i===preview.length) return openChannels();
      const id=catalogResourceId(preview[i],'channel');
      if(id) openChannel(id);
    };
    node.onclick=open;
    node.onkeydown=e=>{
      if(e.key!=='Enter'&&e.key!==' ') return;
      e.preventDefault();
      open();
    };
  });
}

function isOnCooldown(a) {
  return a.cooldown_until && new Date(a.cooldown_until) > new Date();
}

// Наблюдаемость: сколько осталось паузы (аудит — «когда продолжит»), а не сухая дата.
function cooldownLeft(iso) {
  try {
    const ms = new Date(iso) - new Date();
    if (ms <= 0) return 'скоро продолжит';
    const min = Math.round(ms / 60000);
    if (min < 60) return `— продолжит через ~${min} мин`;
    const h = Math.round(min / 60);
    if (h < 24) return `— продолжит через ~${h} ч`;
    return `до ${dt(iso,'d')}`;
  } catch(_) { return ''; }
}

// Maps phone prefix to country flag emoji
function phoneFlag(phone) {
  if (!phone) return '🌐';
  const p = String(phone).replace(/\D/g,'');
  if (p.startsWith('7') || p.startsWith('8')) return '🇷🇺';
  if (p.startsWith('380')) return '🇺🇦';
  if (p.startsWith('375')) return '🇧🇾';
  if (p.startsWith('374')) return '🇦🇲';
  if (p.startsWith('995')) return '🇬🇪';
  if (p.startsWith('998')) return '🇺🇿';
  if (p.startsWith('1')) return '🇺🇸';
  if (p.startsWith('44')) return '🇬🇧';
  if (p.startsWith('49')) return '🇩🇪';
  if (p.startsWith('33')) return '🇫🇷';
  if (p.startsWith('34')) return '🇪🇸';
  if (p.startsWith('86')) return '🇨🇳';
  if (p.startsWith('91')) return '🇮🇳';
  if (p.startsWith('55')) return '🇧🇷';
  if (p.startsWith('62')) return '🇮🇩';
  if (p.startsWith('84')) return '🇻🇳';
  return '🌐';
}

function _accQuery(offset) {
  const p = new URLSearchParams();
  if (ACC_FILTER && ACC_FILTER!=='all') p.set('filter', ACC_FILTER);
  if (ACC_STAGE_FILTER) p.set('stage', ACC_STAGE_FILTER);
  if (ACC_POOL_FILTER) p.set('pool', ACC_POOL_FILTER);
  if (ACC_GEO_FILTER) p.set('geo', ACC_GEO_FILTER);
  if (ACC_SEARCH) p.set('q', ACC_SEARCH);
  if (ACC_TAG_FILTER) p.set('tag', ACC_TAG_FILTER);
  p.set('offset', offset); p.set('limit', 100);
  return '/api/miniapp/accounts?'+p.toString()+fleetSortQS('accounts');
}

function onAccSearch(v) {
  ACC_SEARCH = (v||'').trim();
  clearTimeout(_accSearchT);
  _accSearchT = setTimeout(reloadAccounts, 350);
}

// Срез по CRM-статусу (комбинируется с фильтром здоровья, серверно)
function filterStage(stage) {
  ACC_STAGE_FILTER = (ACC_STAGE_FILTER===stage) ? '' : stage;  // повторный клик снимает
  document.querySelectorAll('#stageChips .st-chip').forEach(x=>{
    x.classList.toggle('on', x.getAttribute('data-stage')===ACC_STAGE_FILTER);
  });
  reloadAccounts();
}

function renderStageChips(byStage) {
  const box = document.getElementById('stageChips');
  if(!box) return;
  const entries = Object.keys(ACC_STAGES).filter(k => (byStage||{})[k]);
  if(!entries.length){ box.style.display='none'; box.innerHTML=''; ACC_STAGE_FILTER=''; return; }
  box.style.display='flex';
  const chip=(stage,label,count,on)=>`<span class="st-chip${on?' on':''}" data-stage="${stage}" onclick="filterStage('${stage}')" style="flex:none;cursor:pointer;font-size:var(--fs-sm);padding:6px 10px;border-radius:20px;border:1.5px solid ${on?'var(--accent)':'rgba(var(--fg-rgb),.12)'};background:${on?'var(--accent-soft-2)':'rgba(var(--fg-rgb),.04)'};color:var(--text);white-space:nowrap">${label} ${count}</span>`;
  let html = chip('', 'Все', Object.values(byStage).reduce((a,b)=>a+b,0), ACC_STAGE_FILTER==='');
  html += entries.map(k=>chip(k, ACC_STAGES[k].emoji+' '+ACC_STAGES[k].label, byStage[k], ACC_STAGE_FILTER===k)).join('');
  box.innerHTML = html;
}

function updateAccKpi(list, stats) {
  // Предпочитаем серверную агрегацию (по всем аккаунтам); список ограничен LIMIT 100.
  const all    = (stats && stats.total!=null)    ? stats.total    : list.length;
  // Честный «активный» — ровно тот, кого берёт дверь выбора аккаунтов на
  // сервере: есть сессия, статус не из мёртвых, кулдаун не идёт. Раньше здесь
  // исключались только 'banned' и 'spamblock', и запасной подсчёт считал
  // готовыми аккаунты без сессии и с отозванной сессией — те, которых не
  // берёт ни одна операция.
  const active = (stats && stats.active!=null)   ? stats.active   : list.filter(a=>a.is_active&&a.has_session!==false&&!isOnCooldown(a)&&!ACC_DEAD_STATUSES.includes(a.acc_status)).length;
  const cd     = (stats && stats.cooldown!=null) ? stats.cooldown : list.filter(a=>isOnCooldown(a)).length;
  const spam   = (stats && stats.spamblock!=null)? stats.spamblock: list.filter(a=>a.acc_status==='spamblock').length;
  const banned = (stats && stats.banned!=null)   ? stats.banned   : list.filter(a=>a.acc_status==='banned').length;
  // ВНИМАНИЕ: это НЕ набор мёртвых статусов (ACC_DEAD_STATUSES), а более узкий
  // набор статусов для отдельной проверки; спам-блок сюда не входит.
  const dead   = (stats && stats.dead!=null)     ? stats.dead     : list.filter(a=>['banned','deactivated','session_expired'].includes(a.acc_status)).length;
  // Простаивают из-за прокси. Запасной подсчёт по загруженной странице —
  // строго proxy_alive === false: непроверенный прокси мёртвым не считаем.
  const pdown  = (stats && stats.proxy_down!=null) ? stats.proxy_down
                 : list.filter(a=>a.has_proxy && a.proxy_alive === false).length;
  // Тревожный цвет — только когда есть о чём тревожиться. Красный ноль читается
  // как проблема, хотя «0 забанено» — лучшая новость на этом экране. Исходный
  // цвет из разметки запоминаем один раз и возвращаем, как только счётчик ожил.
  const el = (id, v) => {
    const e = document.getElementById(id); if (!e) return;
    e.textContent = v;
    if (e.dataset.tone === undefined) e.dataset.tone = e.style.color || '';
    e.style.color = Number(v) > 0 ? e.dataset.tone : '';
  };
  el('kpi-all', all); el('kpi-active', active); el('kpi-cd', cd); el('kpi-spam', spam); el('kpi-ban', banned); el('kpi-dead', dead);
  el('kpi-proxydown', pdown);
  // Карточку показываем только когда есть о чём говорить — иначе она просто
  // занимает место в и без того плотной строке.
  const pdc = document.querySelector('[data-filter="proxy_down"]');
  if (pdc) pdc.style.display = pdown > 0 ? '' : 'none';
  // Кнопка массового сброса кулдауна. Видна только когда остывающие есть:
  // набор на сервере шире счётчика (там же риск-карантин), поэтому число в
  // подписи — нижняя граница, а точное «сброшено N из M» печатает сервер.
  const rc = document.getElementById('resetCooledBtn');
  if (rc) { rc.style.display = cd>0 ? 'block' : 'none'; el('resetCooledN', cd); }
}

// Кнопка-лечение в строке аккаунта. Что именно чинить, решает сервер
// (services/account_fix.py) — здесь только рендер. Функцию проверяем на
// существование: подсказка не должна превращаться в мёртвый тап, если экран
// вырезали или переименовали.
function _fixBtn(f) {
  if (!f || !f.fn || typeof window[f.fn] !== 'function') return '';
  const args = (f.args || []).map(v => {
    if (v === null || v === undefined) return 'null';
    if (typeof v === 'number') return String(v);
    return `'${String(v).replace(/[^\w@.-]/g, '')}'`;   // строки — только безопасные символы
  }).join(',');
  const cls = f.tone === 'danger' ? 'acc-fix danger' : 'acc-fix';
  return `<button class="${cls}" title="${esc(f.reason || '')}" `
    + `onclick="event.stopPropagation();${f.fn}(${args})">${esc(f.label || 'Исправить')}</button>`;
}

// ── Режим выбора аккаунтов и массовые действия ──────────────────
function toggleAccSelMode() {
  ACC_SEL_MODE = !ACC_SEL_MODE;
  ACC_SEL.clear();
  ACC_SEL_ALL_FILTERED = false;
  const btn = document.getElementById('accSelToggle');
  if (btn) btn.textContent = ACC_SEL_MODE ? '✖️ Отмена' : '☑️ Выбрать';
  document.getElementById('accSelBar').style.display = ACC_SEL_MODE ? '' : 'none';
  syncSelBarGap('accSelBar');
  renderAccounts(_accFiltered());
  updateAccSelBar();
}

function _accFiltered() {
  // Фильтрация теперь серверная (reloadAccounts) — CUR_ACCS уже содержит только
  // аккаунты текущего среза (фильтр здоровья + CRM-статус + поиск), поэтому
  // клиентского дофильтра нет. Функция сохранена: её зовёт режим выбора.
  return CUR_ACCS;
}

function toggleAccSel(id, ev) {
  // Shift+клик — диапазон от прошлого клика (fleet_tools.js).
  if (!fleetRangePick('accounts', CUR_ACCS.map(a=>a.id), ACC_SEL, id, ev)) {
    if (ACC_SEL.has(id)) ACC_SEL.delete(id); else ACC_SEL.add(id);
    // Одно касание — одна строка. Перерисовка всего списка на каждое касание
    // стоила секунды на длинном списке и слабом телефоне.
    const row = !fleetIsWide() && document.querySelector('#accList .acc-row[data-acc-id="' + id + '"]');
    const acc = row && CUR_ACCS.find(a => a.id === id);
    if (row && acc) { row.outerHTML = accRowHtml(acc); updateAccSelBar(); return; }
  }
  renderAccounts(_accFiltered());
  updateAccSelBar();
}

function updateAccSelBar() {
  const el = document.getElementById('accSelCount');
  if (el) el.textContent = ACC_SEL_ALL_FILTERED
    ? 'Весь срез: '+(ACC_FILTERED_TOTAL||0)
    : 'Выбрано: '+ACC_SEL.size;
  const w = document.getElementById('accSelWholeLink');
  if (w) { w.textContent = ACC_SEL_ALL_FILTERED ? '✓ Весь срез' : 'Весь срез'; w.classList.toggle('on', ACC_SEL_ALL_FILTERED); }
}

// Селектор для масс-действия: либо конкретные id, либо весь серверный срез.
function _massSel() {
  if (ACC_SEL_ALL_FILTERED) {
    return {select_all_filtered: true, filter: ACC_FILTER, stage: ACC_STAGE_FILTER,
            q: ACC_SEARCH, pool: ACC_POOL_FILTER, geo: ACC_GEO_FILTER, tag: ACC_TAG_FILTER};
  }
  return {account_ids: [...ACC_SEL]};
}

function _massSelCount() {
  return ACC_SEL_ALL_FILTERED ? Math.min(ACC_FILTERED_TOTAL||0, FLEET_MASS_CAP) : ACC_SEL.size;
}

async function runAccMass(op) {
  if (op==='delete'&&ACC_SEL_ALL_FILTERED) return toast('Отметьте аккаунты: срез не удаляется');
  const selection = _massSel();
  const n = _massSelCount();
  if (!n) { toast('❗ Выберите хотя бы один аккаунт'); return; }
  if (_accMassPending?.current()) return;
  const view = _accListState, revision = STACK_REV, session = _editorAuth();
  const expected = JSON.stringify(selection);
  const whole = ACC_SEL_ALL_FILTERED, confirmedTotal = ACC_FILTERED_TOTAL;
  const sameOrigin = () => CUR === 'accounts' && !STACK.length
    && revision === STACK_REV && session === _editorAuth();
  const ticket = {
    current: () => _accMassPending === ticket && sameOrigin()
      && ACC_SEL_MODE && _accListCurrent(view) && view.ready
      && !view.pending && !view.firstFailed && _massSelCount() === n
      && (!whole || ACC_FILTERED_TOTAL === confirmedTotal)
      && JSON.stringify(_massSel()) === expected,
  };
  const confirmStillCurrent = () => {
    if (ticket.current()) return true;
    if (sameOrigin()) toast('Выбор изменился. Откройте действие и подтвердите снова.');
    return false;
  };
  _accMassPending = ticket;
  const confirmMsg = op==='leave_all'
    ? `Выйти из всех чатов на ${n} аккаунтах? Действие необратимо.`
    : op==='scan' ? `Сканировать ресурсы на ${n} аккаунтах?`
    : op==='check' ? `Проверить ${n} аккаунтов?`
    : op==='delete' ? `🗑 УДАЛИТЬ ${n} аккаунтов безвозвратно? Сессии и все связанные данные будут стёрты. Отменить нельзя.`
    : op==='detach_proxy' ? `Снять прокси с ${n} аккаунтов? Они будут работать напрямую (без прокси). Внимание: сессию, созданную через прокси, нельзя было использовать с двух IP одновременно.` : null;
  // Срез больше потолка — говорим ДО запуска, сколько не войдёт.
  const over = whole ? Math.max(0, (confirmedTotal||0) - FLEET_MASS_CAP) : 0;
  try {
    if (!confirmStillCurrent()) return;
    if (over && !await askConfirm(`Под фильтром ${num(confirmedTotal)} аккаунтов, за раз берём ${num(FLEET_MASS_CAP)}. Не войдут ${num(over)} — запустите для них ещё раз. Продолжить?`)) return;
    if (!confirmStillCurrent()) return;
    // Удаление необратимо, а статус аккаунта проверяется не постоянно: среди
    // отмеченных может оказаться ЖИВОЙ со старым состоянием «мёртв». Что
    // именно будет стёрто, считает сервер — и говорит ДО подтверждения.
    let wipe = '';
    if (op === 'delete') {
      let plan;
      try {
        plan = await api('/api/miniapp/accounts/mass/preview', {
          method:'POST', body:JSON.stringify({account_ids: selection.account_ids || []}),
          editorScope:session, editorActive:ticket.current,
        });
      } catch(e) { toast('⚠️ '+errRu(e,'Не удалось проверить, что будет стёрто')); return; }
      if (!ticket.current()) return;
      wipe = '\n\n' + plan.words
        + (plan.alive ? '\nЖивые аккаунты удалять не обязательно: сперва «Проверить».' : '');
    }
    if (confirmMsg && !await askConfirm(confirmMsg + wipe)) return;
    if (!confirmStillCurrent()) return;
    const r = await api('/api/miniapp/accounts/mass', {
      method:'POST', body:JSON.stringify({op, ...selection}),
      editorScope:session, editorActive:ticket.current,
    });
    if (!ticket.current()) return;
    // Ноль — честный результат, а не отсутствие поля. `r.count || n` превращал
    // нулевой эффект в ложный успех для всех выбранных аккаунтов.
    const cnt = Number.isFinite(Number(r.count)) ? Number(r.count) : n;
    // delete / detach_proxy / set_stage — мгновенные DB-действия, не очередь
    if (op==='delete') toast(`🗑 Удалено аккаунтов: ${cnt}`);
    else if (op==='detach_proxy') toast(`✅ Снят прокси с ${cnt} аккаунтов — работают напрямую`);
    else if (op==='check' && r.op_id && typeof accCheckStarted==='function') {
      // Итог по группам — плашкой над списком (screens/acc_check_groups.js).
      accCheckStarted(r.op_id, cnt);
      toast(`✅ Проверка запущена: ${cnt} аккаунтов. Итог по группам — над списком.`);
    }
    else toast(`✅ Поставлено в очередь для ${cnt} аккаунтов. Результат — в боте.`);
    if (r.capped) toast(`Не вошло сверх ${num(FLEET_MASS_CAP)}: ${num(r.capped)} — запустите ещё раз`);
    toggleAccSelMode();
    if (op==='delete' || op==='detach_proxy') loadAccounts();
  } catch(e) {
    if (ticket.current()) toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {
    if (_accMassPending === ticket) _accMassPending = null;
  }
}

function openMassProfile() {
  const count = _massSelCount();
  if (!count) { toast('❗ Выберите хотя бы один аккаунт'); return; }
  AP_MASS_SCOPE = {selection: _massSel(), count};
  AP_MASS = true;
  const e=document.getElementById('apErr'); if(e) e.textContent='';
  document.getElementById('apOp').value='name';
  apToggle();
  showModal('mo-acc-profile');
}

// ── Живая консоль аккаунта: диалоги / чат / контакты ────────────
function openAccountContactsFromDialogs() {
  const origin = ACC_DIALOG_ORIGIN;
  if (accountConsoleOriginActive(origin,'s-accdialogs')) return openAccountContacts(origin.sourceId);
}

function openAccountDialogFromList(accId, peer) {
  const origin = ACC_DIALOG_ORIGIN;
  if (!accountConsoleOriginActive(origin,'s-accdialogs') || origin.accId !== String(accId)
      || !Object.hasOwn(ACC_DIALOGS, peer)) return;
  return openAccountChat(origin.accId, peer);
}

async function openAccountChat(accId, peer, name, accessHash) {
  const key = String(accId), scope = _editorAuth(), previous = ACC_CHAT_TARGET;
  const usableDialogs = ACC_DIALOG_ORIGIN?.accId === key && ACC_DIALOG_ORIGIN.scope === scope;
  const target = {accId:key, sourceId:accId, peer:String(peer), scope,
    hash:(accessHash != null && accessHash !== '') ? accessHash
      : (usableDialogs ? ACC_DIALOG_HASH[peer] ?? null : null),
    history:0, sending:false};
  ACC_CHAT_TARGET = target;
  ACC_CONSOLE_ID = accId;
  const inp = document.getElementById('achatInput');
  if (inp) {
    if (previous?.accId !== target.accId || previous.peer !== target.peer
        || previous.hash !== target.hash || previous.scope !== target.scope) inp.value = '';
    inp.disabled = false;
  }
  txt('achat-title', esc(name || (usableDialogs ? ACC_DIALOGS[peer] : '') || 'Чат'));
  // Keep the existing display rule, never borrow a peer from another account.
  ACC_CHAT_USER = usableDialogs ? ACC_DIALOG_USER[peer] || '' : '';
  const _warmBtn = document.getElementById('achat-warm');
  const _kind = usableDialogs ? ACC_DIALOG_KIND[peer] || '' : '';
  if (_warmBtn) _warmBtn.style.display = (_kind === 'group' || _kind === 'channel') ? '' : 'none';
  push('s-accchat');
  await reloadAccountChat();
}

async function sendAccountChat() {
  const inp = document.getElementById('achatInput'), target = ACC_CHAT_TARGET;
  if (!inp || !accountChatActive(target)) { dropAccountChatOnScopeChange(target); return; }
  const text = inp.value.trim();
  if (!text || target.sending) return;
  const b = {text};
  if (target.hash != null && target.hash !== '') b.access_hash = String(target.hash);
  await submitAccountChat(target, '/send', JSON.stringify(b), inp.value, 'Не отправлено');
}

function pickAccountChatFile() {
  const target = ACC_CHAT_TARGET, oldInput = document.getElementById('achatFile');
  if (!oldInput || !accountChatActive(target)) { dropAccountChatOnScopeChange(target); return; }
  if (target.sending) return;
  // Each native picker owns a distinct input. An old onchange cannot
  // consume the intent or caption of a replacement picker.
  const input = oldInput.cloneNode(false);
  input.chatPick = {target, caption:document.getElementById('achatInput')?.value || ''};
  oldInput.replaceWith(input);
  input.click();
}

async function sendAccountFile(input) {
  const pick = input.chatPick;
  input.chatPick = null;
  const f = input.files?.[0];
  input.value = '';
  if (!f || !pick || input !== document.getElementById('achatFile')
      || !accountChatActive(pick.target) || pick.target.sending) {
    dropAccountChatOnScopeChange(pick?.target);
    return;
  }
  if (f.size > 20*1024*1024) { toast('⚠️ Файл больше 20 МБ'); return; }
  const fd = new FormData();
  fd.append('file', f, f.name);
  const caption = pick.caption.trim();
  if (caption) fd.append('caption', caption);
  const hash = pick.target.hash;
  if (hash != null && hash !== '') fd.append('access_hash', String(hash));
  await submitAccountChat(pick.target, '/send_file', fd, pick.caption, 'Файл не отправлен');
}

async function submitAccountChat(target, suffix, body, draft, errorText) {
  const inp = document.getElementById('achatInput');
  const active = () => accountChatActive(target);
  if (!inp || !active() || target.sending) return;
  target.sending = true;
  inp.disabled = true;
  try {
    const result = await api(accountChatPath(target)+suffix,{
      method:'POST', body, editorScope:target.scope, editorActive:active,
      // Upload itself can take a while; server processing starts afterwards.
      ...(suffix === '/send_file' ? {timeoutMs:600000} : {})
    });
    if (!active()) { dropAccountChatOnScopeChange(target); return; }
    if (result?.ok === false) throw new Error(errorText);
    if (inp.value === draft) inp.value = '';
    await reloadAccountChat();
  } catch(e) {
    if (active()) {
      const message = !Number.isInteger(e?.status)
        ? 'Не удалось подтвердить отправку. Проверьте чат перед повтором.'
        : errRu(e,errorText);
      toast('⚠️ '+message);
    } else dropAccountChatOnScopeChange(target);
  } finally {
    target.sending = false;
    if (active()) { inp.disabled = false; inp.focus(); }
  }
}

async function openAccountChannels(accId) {
  const account = typeof accId === 'string' ? accId : Number.isSafeInteger(accId) ? String(accId) : '';
  if (!/^[1-9]\d{0,9}$/.test(account) || Number(account) > 2147483647) return;
  const session = _editorAuth();
  if (!TK) return;
  const view = _accChannelsView = {};
  ACC_CONSOLE_ID = accId;
  push('s-accchannels');
  const panel = document.getElementById('acchanList'), tools = document.getElementById('acchanTools');
  const visible = () => _accChannelsView === view && ACC_CONSOLE_ID === accId
    && document.getElementById('s-accchannels')?.classList.contains('show');
  const current = () => visible() && session === _editorAuth() && _accChannelProofBound(session);
  const retry = retryCall('openAccountChannels', account);
  const unavailable = () => invalidResourceNotice('Сеанс изменился. Откройте список заново из карточки аккаунта.');
  if (!panel || !tools) return;
  if (!current()) { _clearAccountChannelView(true); return; }
  tools.hidden = true; tools.style.display = '';
  const showTools = () => { tools.hidden = false; tools.style.display = 'flex'; };
  tools.onclick = event => {
    const btn = event.target.closest('button');
    if (!btn || tools.hidden || !current()) return;
    if (btn.hasAttribute('data-account-channel-scan'))
      accAction(accId,'scan','Сканировать каналы/группы этого аккаунта и завести их сюда?',
        {editorScope:session,editorActive:current});
    if (btn.hasAttribute('data-account-channel-create')) openChannelFactory(undefined,{current});
  };
  panel.onclick = event => {
    const btn = event.target.closest('button[data-account-channel]');
    if (btn && panel.contains(btn) && current()) openChannel(btn.dataset.accountChannel);
  };
  txt('acchanList', '<div class="spin-wrap" role="status" aria-label="Загрузка каналов и чатов"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/account/'+account+'/channels',{editorScope:session,editorActive:current});
    if (!visible()) return;
    if (!current()) { txt('acchanList', unavailable()); return; }
    const list = d?.channels;
    if (!Array.isArray(list) || !Number.isSafeInteger(d.total) || d.total < list.length
        || (!list.length && d.total !== 0)) throw new Error('Не удалось прочитать список каналов и чатов');
    if (!list.length) {
      showTools();
      txt('acchanList', empty('📡','У аккаунта нет каналов/чатов',
        'Создайте новый или запустите «Скан ресурсов» — найдём, где состоит этот аккаунт'));
      return;
    }
    const rendered = list.map(c => {
      if (!c || typeof c !== 'object') throw new Error('Не удалось прочитать список каналов и чатов');
      const id = catalogResourceId(c, 'channel');
      const negative = id.startsWith('-'), digits = negative ? id.slice(1) : id;
      const exact = /^[1-9]\d{0,18}$/.test(digits) &&
        (digits.length < 19 || digits <= (negative ? '9223372036854775808' : '9223372036854775807'));
      const name = esc(c.title || (c.username ? '@'+c.username : exact ? 'Канал #'+id : 'Канал'));
      const isChan = c.type === 'channel';
      const type = isChan ? '📡 Канал' : '💬 Чат/группа';
      const body = '<span class="row-ico" aria-hidden="true" style="background:var(--bg-blue-16)">'+(isChan?'📡':'💬')+'</span>'
        +'<span class="li-body"><span class="li-name">'+name+'</span><span class="li-sub" style="display:block">'+type+' · '+num(c.member_count||0)+' участников</span></span>';
      return exact
        ? '<button type="button" class="li tap" style="width:100%" data-account-channel="'+id+'">'
            +body+'<span class="li-right" aria-hidden="true"><span class="chev">›</span></span></button>'
        : '<div class="li">'+body+'<span class="li-right">Нет точного ID</span></div>';
    });
    showTools();
    txt('acchanList', rendered.join('') + anCap(list.length, d.total, 'канал', 'канала', 'каналов'));
  } catch(e) {
    if (!visible()) return;
    txt('acchanList', current()?errHtml(errRu(e,'Не удалось прочитать список каналов и чатов'),retry):unavailable());
  }
}

function filterAccountContacts() {
  if (!accountConsoleOriginActive(ACC_CONTACT_ORIGIN,'s-acccontacts')) return;
  const q = (document.getElementById('accContSearch').value || '').toLowerCase();
  renderAccountContacts(ACC_CONTACTS.filter(c =>
    (c.name||'').toLowerCase().includes(q) || (c.username||'').toLowerCase().includes(q)));
}

// Открыть чат с контактом. Есть @username → резолв по нему; иначе по id+access_hash
// (InputPeerUser) — так пишем и тем, с кем ещё не было общей переписки.
function writeContact(id) {
  const origin = ACC_CONTACT_ORIGIN;
  if (!accountConsoleOriginActive(origin,'s-acccontacts')) return;
  const c = ACC_CONTACTS.find(x => String(x.id) === String(id));
  if (!c) return;
  const peer = c.username ? ('@'+c.username) : String(c.id);
  openAccountChat(origin.accId, peer, c.name, c.username ? null : c.access_hash);
}

function toggleAccContSelect() {
  ACC_CONT_SEL = ACC_CONT_SEL ? null : new Set();
  const bulk = document.getElementById('accContBulk');
  if (bulk) bulk.style.display = ACC_CONT_SEL ? 'block' : 'none';
  if (ACC_CONT_SEL) document.getElementById('accContSelCount').textContent = '0';
  filterAccountContacts();
}

function toggleAccContPick(id) {
  if (!ACC_CONT_SEL) return;
  if (ACC_CONT_SEL.has(id)) ACC_CONT_SEL.delete(id); else ACC_CONT_SEL.add(id);
  document.getElementById('accContSelCount').textContent = ACC_CONT_SEL.size;
  filterAccountContacts();
}

// Массовая отправка выбранным — через безопасный DM-движок (operation_bus:
// bulk_dm_adhoc с темпом/флуд-контролем), НЕ наивным циклом. Работает по
// @username; без него получатель в adhoc-путь не попадает.
function writeSelectedContacts() {
  if (!ACC_CONT_SEL || !ACC_CONT_SEL.size) { toast('❗ Выберите контакты'); return; }
  const chosen = ACC_CONTACTS.filter(c => ACC_CONT_SEL.has(c.id) && c.username);
  const skipped = ACC_CONT_SEL.size - chosen.length;
  if (!chosen.length) { toast('⚠️ У выбранных нет @username — массовая отправка идёт по @username'); return; }
  document.getElementById('accContMsgHint').innerHTML =
    `Получателей: <b>${chosen.length}</b>` + (skipped ? ` · пропущено без @username: ${skipped}` : '') +
    `<br>Отправка через этот аккаунт со своим темпом (защита от бана).`;
  document.getElementById('accContMsgText').value = '';
  document.getElementById('accContMsgErr').textContent = '';
  showModal('mo-acccont-msg');
}

async function submitAccContMsg() {
  const text = document.getElementById('accContMsgText').value.trim();
  const err = document.getElementById('accContMsgErr');
  if (!text) { err.textContent = 'Введите текст'; return; }
  const usernames = ACC_CONTACTS.filter(c => ACC_CONT_SEL && ACC_CONT_SEL.has(c.id) && c.username).map(c => c.username);
  if (!usernames.length) { err.textContent = 'Нет получателей с @username'; return; }
  // Сообщение уходит ЖИВЫМ людям и отозвать его нельзя. Спрашиваем здесь же и
  // называем, скольким именно: человек выбирал контакты галочками и мог
  // промахнуться, а часть выбранных без @username отсеялась молча.
  const _dmSkipped = (ACC_CONT_SEL ? ACC_CONT_SEL.size : usernames.length) - usernames.length;
  if (!await askConfirm('Отправить сообщение ' + usernames.length + ' '
        + plural(usernames.length, 'человеку', 'людям', 'людям') + '?'
        + (_dmSkipped > 0
            ? '\n' + _dmSkipped + ' из выбранных без @username — им не уйдёт.'
            : '')
        + '\nОтозвать отправленное нельзя.')) return;
  try {
    const r = await api('/api/miniapp/dm/adhoc_send', {method:'POST',
      body: JSON.stringify({usernames, text, account_ids: [ACC_CONSOLE_ID]})});
    closeModal('mo-acccont-msg');
    toast(`📨 Рассылка запущена (#${r.op_id}) — ${r.recipients||usernames.length} получателей`);
    toggleAccContSelect();
  } catch(e) { err.textContent = errRu(e,'Ошибка'); }
}

async function checkAccPublicChannelCapacity(accId, button) {
  const result = button.parentElement.querySelector('[role="status"]');
  button.disabled = true;
  result.textContent = 'Проверяем в Telegram…';
  try {
    const data = await api(`/api/miniapp/account/${accId}/public_channel_capacity`, {method:'POST'});
    const text = {available:'Доступно', limit_reached:'Достигнут лимит'}[data.status]
      || {busy:'Аккаунт занят. Повторите позже.', flood_wait:'Telegram отложил проверку.'}[data.reason]
      || 'Не удалось проверить';
    const checked = data.checked_at ? ' · ' + dt(data.checked_at) : '';
    const wait = data.reason === 'flood_wait' && Number(data.retry_after) > 0
      ? ' Повторите через ' + humanDur(Number(data.retry_after)) + '.' : '';
    result.textContent = text + wait + checked;
  } catch (error) {
    result.textContent = errRu(error, 'Не удалось проверить');
  } finally {
    button.disabled = false;
  }
}

// Допуск аккаунта: что ему можно в его состоянии (services/account_clearance).
// Ограниченный аккаунт (спам-блок, карантин, прогрев, заморозка) не выбывает
// из всех операций — безопасные он выполняет, и карточка говорит это прямо.
function accClearanceHtml(c) {
  if (!c || !c.limited) return '';
  const can = (c.can||[]).map(x=>esc(x.label)).join(', ');
  const cannot = (c.cannot||[]).map(x=>esc(x.label)).join(', ');
  const why = (c.conditions||[]).map(x=>x.why).filter(Boolean).map(esc).join('; ');
  return `<div class="acc-clearance" style="margin:8px 14px 0;padding:12px;border-radius:12px;background:rgba(96,165,250,.10);font-size:var(--fs-md);line-height:1.45;color:var(--hint)">
    <b>🛡 Что можно этому аккаунту</b><br>
    ${can?`<span style="color:var(--green)">✅ Можно: ${can}</span><br>`:''}
    ${cannot?`<span>⛔ Нельзя: ${cannot}</span><br>`:''}
    ${why?`<span style="opacity:.8">${why}</span><br>`:''}
    <span style="opacity:.8">${esc(c.note||'')}</span>
  </div>`;
}

// Чат консоли аккаунта: жив ли открытый композер и путь к его диалогу. Нужны
// только этому модулю, поэтому живут здесь, а не в монолите index.html.
function accountChatActive(target) {
  return ACC_CHAT_TARGET === target && accountConsoleOriginActive(target,'s-accchat');
}
function accountChatPath(target) {
  return '/api/miniapp/account/'+encodeURIComponent(target.accId)+'/dialog/'+encodeURIComponent(target.peer);
}

function buildAccDetail(d) {
  const a = d.account||{};
  const caps = d.capabilities||{};
  const warmup = d.warmup;
  const ops = d.recent_ops||[];

  const name = a.first_name || (a.username ? '@'+a.username : a.phone || 'Аккаунт');
  const initials = name.slice(0,2).toUpperCase();
  const avatarColors = ['pava-blue','pava-green','pava-orange','pava-purple','pava-teal'];
  const avatarCls = avatarColors[(a.id||0) % avatarColors.length];

  const trust = accountTrustPercent(a);
  const trustColor = trust>=80?'var(--green)':trust>=50?'var(--orange)':'var(--red)';
  const cd = a.cooldown_until && new Date(a.cooldown_until) > new Date();

  let statusBadge = '';
  if (a.acc_status==='session_expired') statusBadge = '<span class="badge b-or">🔑 Нужна переавторизация — в боте: Аккаунты → Переавторизатор</span>';
  else if (!a.is_active) statusBadge = '<span class="badge b-gy">Выключен</span>';
  else if (a.acc_status==='banned') statusBadge = '<span class="badge b-rd">🚫 Заблокирован</span>';
  else if (a.acc_status==='spamblock') statusBadge = '<span class="badge b-rd">🚫 Спам-блок — идёт реабилитация</span>';
  else if (cd) statusBadge = `<span class="badge b-or">⏸ На паузе ${cooldownLeft(a.cooldown_until)}</span>`;
  else statusBadge = '<span class="badge b-gr">🟢 Активен</span>';
  // Метка с сервера — та же, что в строке списка (account_verdict). Цепочка
  // выше остаётся запасным путём, когда метки нет (просмотр админа).
  const _v = d.verdict;
  if (_v && typeof ACC_VERDICT_STYLE !== 'undefined' && ACC_VERDICT_STYLE[_v.level]) {
    const _vs = ACC_VERDICT_STYLE[_v.level];
    statusBadge = `<span class="badge ${_vs.cls}">${_vs.icon ? _vs.icon + ' ' : ''}${esc(accVerdictLabel(_v))}</span>`
      + (_v.level !== 'ok' && _v.reason ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">${esc(_v.reason)}</div>` : '');
  }

  if (caps.is_premium) statusBadge += ' <span class="badge" style="background:rgba(251,191,36,.18);color:var(--orange)">⭐ Premium</span>';
  if (a.stage && ACC_STAGES[a.stage]) statusBadge += ' '+stageBadge(a.stage);

  // Почему «активный» аккаунт не работает: риск-пульс объясняет паузу и путь к фиксу.
  const reasonHuman = accReasonHuman(a.status_reason);
  let healthBanner = '';
  const _h = d.health;
  if (_h && (_h.status==='quarantine' || _h.status==='at_risk') && a.is_active
      && a.acc_status!=='banned' && a.acc_status!=='session_expired') {
    const q = _h.status==='quarantine';
    // Причину считает пульс — он единственный знает, что именно сработало.
    // Раньше экран пересказывал её своими двумя-тремя полями, а когда
    // причиной были статус, отсутствие сессии или счётчик отказов, писал
    // «иммунная система зафиксировала риск»: пауза без причины.
    const parts = [];
    if (_h.restrictions) parts.push(`ограничений за неделю: ${_h.restrictions}`);
    if (_h.floods) parts.push(`FloodWait: ${_h.floods}`);
    if (_h.trust_score!=null && _h.trust_score<0.4) parts.push(`низкий траст: ${Math.round(_h.trust_score*100)}%`);
    const why = _h.reason || (parts.length ? parts.join(' · ') : 'иммунная система зафиксировала риск');
    healthBanner = `<div style="margin:8px 14px 0;padding:12px;border-radius:12px;background:${q?'rgba(248,113,113,.10)':'rgba(251,191,36,.10)'};font-size:var(--fs-md);line-height:1.4;color:var(--hint)">
      ${q?'🛑 <b>Аккаунт на паузе</b>':'⚠️ <b>Аккаунт под риском</b>'} — массовые операции его ${q?'пропускают':'берегут'}, чтобы не поймать бан.<br>
      <span style="opacity:.8">Причина: ${esc(why)}.</span><br>
      ${reasonHuman?`<span style="opacity:.8">Последний сбой: ${esc(reasonHuman)}</span><br>`:''}
      <span style="opacity:.8">${esc(_h.advice || (_h.needs_owner
        ? 'Само это не пройдёт: пауза держится не из-за нагрузки.'
        : (q?'Дайте аккаунту отлежаться (3+ дней без действий) или запустите щадящий прогрев — пульс снимет паузу автоматически.':'Снизьте нагрузку и запустите прогрев — риск спадёт сам.')))}</span>
    </div>`;
  } else if (reasonHuman && a.acc_status!=='ok' && a.acc_status!=='active') {
    // Баннер риска не сработал (напр. активный кулдаун / session_expired), но есть
    // машинная причина последнего сбоя — всё равно показать «почему не работает».
    healthBanner = `<div style="margin:8px 14px 0;padding:12px;border-radius:12px;background:rgba(251,191,36,.10);font-size:var(--fs-md);line-height:1.4;color:var(--hint)">
      <b>Последний сбой аккаунта:</b> ${esc(reasonHuman)}
    </div>`;
  }

  // Безопасность аккаунта — одна картина выживаемости. Запасной ключ (второй
  // наш сеанс) оживляет аккаунт при смерти основной сессии; 2FA без сохранённого
  // у нас пароля восстановить нельзя; чужие сеансы могут выкинуть наш.
  const sec = d.security;
  const securityHtml = !sec ? '' : (() => {
    const rows = [];
    // Сигналы атаки — первыми: они требуют действия сейчас.
    if (sec.reset_until)
      rows.push(['🚨','var(--red)','Кто-то сбрасывает пароль 2FA',`Сброс сработает ${dt(sec.reset_until)}. Нажмите, чтобы отменить`, `accSecAction(${a.id},'decline_reset')`]);
    if (sec.password_changed)
      rows.push(['🚨','var(--red)','Пароль 2FA сменили не через Infragram','Сохранённый пароль больше не подходит. Нажмите, чтобы закрыть чужие сеансы, пока наш сеанс жив', `accSecAction(${a.id},'close_foreign')`]);
    // 2FA
    if (sec.has_2fa && sec.twofa_saved)
      rows.push(['🔑','var(--green)','2FA включён','Пароль сохранён у нас — аккаунт можно восстановить']);
    else if (sec.has_2fa && !sec.twofa_saved)
      rows.push(['⚠️','var(--orange)','2FA включён, пароль НЕ сохранён','Если сессия умрёт, войти заново без пароля не выйдет. Нажмите, чтобы записать известный пароль', `openAccProfile(${a.id},'known_2fa')`]);
    else
      rows.push(['🔓', sec.guard && sec.guard.twofa ? 'var(--hint)' : 'var(--orange)','2FA не установлен', sec.guard && sec.guard.twofa ? 'Автозащита поставит свой пароль, когда сессия повзрослеет (сутки). Нажмите — поставить вручную' : 'Без 2FA угонщик с кодом входит и забирает аккаунт. Нажмите, чтобы поставить пароль', `openAccProfile(${a.id})`]);
    // Запасной ключ
    if (sec.has_reserve)
      rows.push(['🗝','var(--green)','Запасной ключ есть','Второй наш сеанс. Если основная сессия умрёт — флот поднимет аккаунт сам, без SMS']);
    else
      rows.push(['🗝', sec.guard && sec.guard.reserve ? 'var(--hint)' : 'var(--orange)','Запасного ключа нет', sec.guard && sec.guard.reserve ? 'Автозащита заведёт его автоматически (из сеанса старше суток)' : 'Нажмите, чтобы включить автозащиту: запасной ключ — тогда смерть сессии не потеряет аккаунт', 'openShield()']);
    // Чужие сеансы
    if (sec.foreign_sessions > 0)
      rows.push(['🚨','var(--red)',`Чужих сеансов: ${Number(sec.foreign_sessions)}`,'Нажмите, чтобы разобрать: пометить свои или закрыть чужие', `openAccSessions(${a.id})`]);
    const rowHtml = rows.map(r => `<div class="row"${r[4]?` onclick="${r[4]}" style="cursor:pointer"`:''}>
        <div class="row-ico" style="background:var(--bg2)">${r[0]}</div>
        <div class="row-body"><div class="row-name" style="color:${r[1]}">${r[2]}</div>
          <div style="font-size:var(--fs-sm);color:var(--hint);white-space:normal;margin-top:2px">${esc(r[3])}</div></div>
        ${r[4]?'<div class="row-right"><span class="chev">›</span></div>':''}
      </div>`).join('');
    return `<div class="lst">${rowHtml}</div>`;
  })();

  const warmupHtml = `
    <div class="sec" style="margin-top:8px">Прогрев аккаунта</div>
    <div class="lst">
      ${warmup ? `<div class="row"><div class="row-ico" style="background:var(--bg-green-16)">🔥</div>
        <div class="row-body"><div class="row-name">День прогрева</div>
          <div class="row-val">${warmup.current_day||0} / ${warmup.target_days||21}</div>
        </div>
        <div class="row-right"><span class="badge ${warmup.status==='active'?'b-gr':warmup.status==='completed'?'b-bl':'b-gy'}">${
          {active:'▶ Идёт',completed:'✓ Завершён',paused:'⏸ Пауза'}[warmup.status]||warmup.status||'—'
        }</span></div>
      </div>` : '<div style="padding:12px 14px;font-size:var(--fs-base);color:var(--hint)">Прогрев не запущен</div>'}
    </div>
    <div class="actions" style="padding-top:4px">
      ${(warmup&&warmup.status==='paused')?`<button class="btn btn-g" onclick="resumeWarmup(${a.id},${warmup.id})">▶ Возобновить</button>`:''}
      ${(!warmup||(warmup.status!=='active'&&warmup.status!=='paused'))?`<button class="btn btn-g" onclick="startWarmup(${a.id},'standard')">🔥 Запустить (стандарт)</button>`:''}
      ${warmup&&warmup.status==='active'?`<button class="btn btn-o" onclick="pauseWarmup(${a.id})">⏸ Пауза</button>`:''}
    </div>`;

  // Восстановление. Карточка ограниченного аккаунта была тупиком: статус
  // «ограничен» — и ни слова о том, что система его уже вытаскивает (или
  // давно сдалась и ждёт решения человека).
  const rh = d.rehab;
  const rehabHtml = rh ? `
    <div class="lst">
      <div class="row" style="border-left:3px solid ${REHAB_COLOR[rh.phase]||'var(--hint)'}">
        <div class="row-ico" style="background:var(--bg2)">${rh.attention?'🛠':'🩹'}</div>
        <div class="row-body">
          <div class="row-name">${esc(rh.label||'')}</div>
          ${(rh.active&&rh.next_in_seconds!=null)?`<div class="row-val">следующий шаг ${rh.next_in_seconds<60?'вот-вот':'через '+humanDur(rh.next_in_seconds)}</div>`:''}
          ${rh.hint?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px;line-height:1.35">${esc(rh.hint)}</div>`:''}
        </div>
      </div>
    </div>
    <div class="actions" style="padding-top:4px">
      <button class="btn btn-g" onclick="openRehab()">🩹 Открыть восстановление</button>
    </div>` : '';

  function cap(ico, name2, val, cls) {
    const vc = val===true?'cap-yes':val===false?'cap-no':'cap-warn';
    const vs = val===true?'✓ Да':val===false?'✗ Нет':'Не проверено';
    return `<div class="cap-item">
      <div class="cap-ico">${ico}</div>
      <div class="cap-body"><div class="cap-name">${name2}</div><div class="cap-val ${cls||vc}">${vs}</div></div>
    </div>`;
  }

  // Возможности никто не оценивал, пока это умел только бот: у всего флота
  // стояло «Не проверено», и обновить его из мини-аппа было нечем. Кнопка и
  // дата оценки строятся здесь же.
  const capsNote = caps.last_discovery
    ? 'Базовая оценка по статусу и доверию, обновлена ' + ago(caps.last_discovery)
    : 'Возможности ещё не оценивались.';
  const capsHtml = `
    <div class="sec" style="margin-top:8px">Возможности</div>
    <div style="padding:0 16px 6px;font-size:var(--fs-sm);color:var(--hint)">
      ${esc(capsNote)}
      <button class="mini-btn" style="margin-left:6px" onclick="accCapsDiscover()">🔄 Оценить</button>
    </div>
    <div class="cap-grid">
      ${cap('💬','Личные сообщения', caps.can_dm, '')}
      ${cap('👥','Инвайт в группы', caps.can_invite, '')}
      ${cap('📡','Создать канал', caps.can_create_channel, '')}
      ${cap('🤖','Создать бота', caps.can_create_bot, '')}
      ${cap('🔗','Юзернейм', caps.can_set_username, '')}
      ${cap('🔒','2FA', caps.has_2fa, caps.has_2fa?'cap-yes':'cap-warn')}
    </div>`;

  const limitsHtml = (caps.daily_dm_limit||caps.daily_invite_limit) ? `
    <div class="sec" style="margin-top:4px">Лимиты в сутки</div>
    <div class="lst">
      ${caps.daily_dm_limit?`<div class="row"><div class="row-ico" style="background:var(--bg-blue-16)">💬</div><div class="row-body"><div class="row-name">Личных сообщений</div></div><div class="row-right">${caps.daily_dm_limit}</div></div>`:''}
      ${caps.daily_invite_limit?`<div class="row"><div class="row-ico" style="background:var(--bg-green-16)">👥</div><div class="row-body"><div class="row-name">Инвайтов</div></div><div class="row-right">${caps.daily_invite_limit}</div></div>`:''}
    </div>` : '';

  const recentOpsHtml = ops.length ? `
    <div class="sec" style="margin-top:8px">Последние операции</div>
    <div class="lst">${ops.map(o=>{
      const [bc,bl]=stb(o.status);
      return `<div class="li" style="cursor:default">
        <div class="ava ava-orange">⚙️</div>
        <div class="li-body"><div class="li-name">${esc(o.label||opRu(o.op_type)||'операция')}</div>
          <div class="li-sub">${progFrac(o)} · ${ago(o.created_at)}</div>
        </div>
        <span class="badge ${bc}">${bl}</span>
        ${Number.isSafeInteger(Number(o.id)) && Number(o.id) > 0
          ? `<button type="button" class="btn btn-s ui-resource-operation" onclick="openOpDetail(${Number(o.id)})" aria-label="Открыть операцию">›</button>` : ''}
      </div>`;
    }).join('')}</div>` : '';

  // Прокси / IP аккаунта — через что он выходит в сеть и уникален ли IP. Тап —
  // сменить прокси (модалка предвыбирает текущий). Прямой ответ на «мой реальный IP».
  const tp = d.transport || null;
  const _tpIco = !tp?'':tp.kind==='proxy'?'🌐':tp.kind==='ipv6'?'🧬':'⚠️';
  const _tpColor = (tp&&tp.unique)?'var(--green)':'var(--orange)';
  let _tpDetail = '';
  if (tp && tp.kind==='proxy') {
    const alive = tp.is_alive===true?'🟢':tp.is_alive===false?'🔴 не отвечает':'';
    _tpDetail = `${esc(tp.label||'')}${tp.host?((tp.label?' · ':'')+'<span style="opacity:.85">'+esc(tp.host)+'</span>'):''} ${alive}`;
  } else if (tp && tp.kind==='ipv6') {
    _tpDetail = 'IPv6 — уникальный IP на аккаунт';
  } else if (tp) {
    _tpDetail = 'общий IP — назначьте прокси для изоляции 1:1';
  }
  // Строку показываем только когда транспорт известен (owner-просмотр); в admin
  // межтенантном виде transport отсутствует — не вводим в заблуждение.
  const transportRow = !tp ? '' : `
    <div class="lst" style="margin:8px 14px 0">
      <div class="row" onclick="openAccProxy(${a.id}, ${a.proxy_id||'null'})" style="cursor:pointer">
        <div class="row-ico" style="background:rgba(var(--accent-rgb),.14)">${_tpIco}</div>
        <div class="row-body">
          <div class="row-name">Прокси / IP</div>
          <div class="row-val" style="color:${_tpColor};white-space:normal">${esc(tp.title||'')}</div>
          <div style="font-size:var(--fs-sm);opacity:.75;white-space:normal;margin-top:2px">${_tpDetail}</div>
        </div>
        <div class="row-right"><span class="chev">›</span></div>
      </div>
    </div>`;

  return `
    <div class="profile-hdr">
      <div class="profile-ava ${avatarCls}">${esc(initials)}</div>
      <div class="profile-name">${esc(name)}</div>
      ${a.username?`<div class="profile-sub" style="cursor:pointer;color:var(--accent);min-height:32px;display:flex;align-items:center" onclick="openTgUser('${escJs(a.username)}')" role="button" tabindex="0">@${esc(a.username)} ↗</div>`:''}
      <div class="profile-badges">${statusBadge}</div>
      ${a.project?`<div class="profile-sub">📁 ${esc(a.project)}</div>`:''}
    </div>
    ${healthBanner}
    ${accClearanceHtml(d.clearance)}
    ${accBusinessBotHtml(d.business_bot, a.id)}
    ${transportRow}

    <div class="ui-resource-actions" role="group" aria-label="Основные действия аккаунта">
      <button type="button" class="btn btn-p" onclick="checkAccount(${a.id})">🔍 Проверить</button>
      <button type="button" class="btn ${a.foreign_sessions>0?'btn-o':'btn-s'}" onclick="openAccSessions(${a.id})">🔐 Сеансы${a.foreign_sessions>0?` · чужих: ${Number(a.foreign_sessions)}`:''}</button>
      ${a.acc_status==='session_expired'?`<button type="button" class="btn btn-s" onclick="reauthAccount(${a.id})">Переавторизация</button>`:''}
    </div>

    ${securityHtml ? UI.resourceFold('Безопасность аккаунта', 'Двухфакторная защита, сеансы и восстановление',
        securityHtml, Boolean(sec.reset_until || sec.password_changed || sec.foreign_sessions)) : ''}
    ${rehabHtml ? UI.resourceFold('Восстановление', 'Прогресс и следующий шаг', rehabHtml, Boolean(rh.attention)) : ''}
    ${UI.resourceFold('Ресурсы аккаунта', 'Диалоги, контакты, каналы и боты', `
      <div class="ui-resource-grid">
        <button class="btn btn-s" onclick="openAccountDialogs(${a.id})" style="flex:1 1 auto;font-size:var(--fs-base);padding:13px 6px">💬 Диалоги</button>
        <button class="btn btn-s" onclick="openAccountContacts(${a.id})" style="flex:1 1 auto;font-size:var(--fs-base);padding:13px 6px">📇 Контакты</button>
        <button class="btn btn-s" onclick="openAccountChannels(${a.id})" style="flex:1 1 auto;font-size:var(--fs-base);padding:13px 6px">📡 Каналы и чаты</button>
        <button class="btn btn-s" onclick="openAccountBots(${a.id})" style="flex:1 1 auto;font-size:var(--fs-base);padding:13px 6px">🤖 Боты</button>
      </div>`)}
    ${UI.resourceFold('Настройки аккаунта', 'Профиль, заметка, метки и подключение', `
      <div class="ui-resource-grid">
        <button class="btn btn-s" onclick="openAccProfile(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🎨 Профиль</button>
        <button class="btn btn-s" onclick="accAction(${a.id},'scan','Сканировать каналы/группы аккаунта?')" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🔎 Скан ресурсов</button>
        <button class="btn btn-s" onclick="appealSpamblock(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🛡 Снять спамблок</button>
        <button class="btn btn-s" onclick="accAction(${a.id},'read_all','Пометить все диалоги прочитанными?')" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">📖 Прочитать всё</button>
        <button class="btn btn-s" onclick="postStory(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">📸 История</button>
        <button class="btn btn-s" onclick="accExtras('openAccountStories',${a.id})">📖 Сторис</button>
        <button class="btn btn-s" onclick="openAccProxy(${a.id}, ${a.proxy_id||'null'})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🌐 Прокси</button>
        <button class="btn btn-s" onclick="unbindAccProxy(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🔌 Снять прокси</button>
        <button class="btn btn-s" onclick="openAccNote(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">📝 Заметка</button>
        <button class="btn btn-s" onclick="openAccMeta(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🏷 Кластер/метка</button>
        <button class="btn btn-s" onclick="accExtras('openAccountMarks',${a.id})">⚠️ Пометки</button>
        <button class="btn btn-s" onclick="setAccProject(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">📁 Проект</button>
        <button type="button" class="btn btn-s" onclick="toggleAccount(${a.id})">${a.is_active?'⏸ Выключить':'▶ Включить'}</button>
      </div>`)}
    ${UI.resourceFold('Особые действия', 'Авторизация, сеанс и очистка', `
      <div class="ui-resource-grid">
        <button type="button" class="btn btn-s" onclick="requestAccountLoginCode(${a.id})">📩 Получить код авторизации</button>
        <button class="btn btn-s" onclick="accAction(${a.id},'leave_all','Выйти из ВСЕХ чатов этого аккаунта?')" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🚪 Выйти из всех</button>
        <button class="btn btn-s" onclick="accAction(${a.id},'delete_pm','Удалить ВСЕ личные диалоги этого аккаунта? История ЛС будет очищена.')" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🗑 Удалить ЛС</button>
        <button class="btn btn-s" onclick="exportAccSession(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">💾 Экспорт сессии</button>
        <button class="btn btn-s" onclick="exportAccTdata(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">🗂 Скачать tdata</button>
        <button class="btn btn-s" onclick="resetAccCooldown(${a.id})" style="flex:1 1 auto;min-width:88px;font-size:var(--fs-md);padding:10px 6px">⚡ Сброс кулдауна</button>
        <button type="button" class="btn btn-d" onclick="deleteAccount(${a.id}, this)">🗑 Удалить аккаунт</button>
      </div>`)}

    ${UI.resourceFold('Данные и возможности', 'Профиль, лимиты и доступность действий', `
    <div class="lst">
      ${a.phone?`<div class="row" data-copy="${esc(a.phone)}" data-copy-what="Телефон скопирован" title="Удерживайте, чтобы скопировать"><div class="row-ico" style="background:var(--bg-green-16)">📞</div><div class="row-body"><div class="row-name">Телефон</div><div class="row-val">${esc(a.phone)}</div></div></div>`:''}
      ${a.tg_user_id?`<div class="row" data-copy="${a.tg_user_id}" data-copy-what="Telegram ID скопирован" title="Удерживайте, чтобы скопировать"><div class="row-ico" style="background:var(--bg-blue-16)">🆔</div><div class="row-body"><div class="row-name">Telegram ID</div><div class="row-val">${a.tg_user_id}</div></div></div>`:''}
      <div class="row"><div class="row-ico" style="background:rgba(20,184,166,.16)">🛡</div>
        <div class="row-body">
          <div class="row-name">Уровень доверия</div>
          ${trust === null
            ? '<div class="row-val">Нет оценки</div>'
            : `<div class="row-val" style="color:${trustColor};font-weight:600">${trust}%</div>
               <div class="trust-bar"><div class="trust-fill" style="width:${trust}%;background:${trustColor}"></div></div>`}
        </div>
      </div>
      ${a.added_at?`<div class="row"><div class="row-ico" style="background:rgba(113,113,122,.16)">📅</div><div class="row-body"><div class="row-name">Добавлен</div><div class="row-val">${dt(a.added_at,'d')}</div></div></div>`:''}
      ${a.last_used?`<div class="row"><div class="row-ico" style="background:var(--bg-purple-16)">🕐</div><div class="row-body"><div class="row-name">Последнее использование</div><div class="row-val">${ago(a.last_used)}</div></div></div>`:''}
    </div>

    ${capsHtml}
    ${d.public_channel_capacity_available ? `<div class="lst" style="margin-top:8px;padding:12px">
      <div class="row-name">Публичные юзернеймы каналов и супергрупп</div>
      <div class="row-val" role="status" style="white-space:normal">Проверка ещё не запускалась</div>
      <button type="button" class="btn btn-s" style="margin-top:8px"
        onclick="checkAccPublicChannelCapacity(${a.id},this)">Проверить доступность</button>
    </div>` : ''}
    ${limitsHtml}
    ${typeof accPoolRowHtml === 'function' ? accPoolRowHtml(a) : ''}`)}
    ${UI.resourceFold('Активность аккаунта', 'Последние операции и статус прогрева', `
      ${warmupHtml}${recentOpsHtml}`)}
    <div style="height:16px"></div>`;
}

// Бот Infragram — бизнес-бот аккаунта (services/account_business_bot): через
// него менеджер продаж ведёт переписку с клиентами. Статус и причина отказа
// (отказ Telegram, у бота не включён бизнес-режим, пауза) — с сервера.
function accBusinessBotHtml(b, id) {
  if (!b) return '';
  const color = b.connected ? 'var(--green)' : 'var(--orange)';
  const n = Number(id);
  const scopes = (b.scopes||[]).map(x=>`<button type="button" class="btn btn-s${x.key===b.scope?' btn-p':''}" style="margin:6px 6px 0 0" onclick="setAccBizScope(${n},'${escJs(x.key)}',this)">${esc(x.title)}</button>`).join('');
  return `<div class="acc-clearance acc-bizbot" style="margin:8px 14px 0;padding:12px;border-radius:12px;background:rgba(96,165,250,.10);font-size:var(--fs-md);line-height:1.45;color:var(--hint)">
    <b>🤖 Бизнес-бот Infragram</b> · <span style="color:${color}">${esc(b.title||'')}</span>
    ${b.reason?`<br>${esc(b.reason)}`:''}
    ${(b.rights||[]).length?`<br>Может: ${esc(b.rights.join(', '))}`:''}
    ${(b.extra_rights||[]).length?`<br><span style="color:var(--orange)">Лишние права: ${esc(b.extra_rights.join(', '))}. Менеджеру продаж они не нужны, их можно снять в настройках Telegram для бизнеса на аккаунте.</span>`:''}
    ${b.connected&&scopes?`<br>Кого видит бот:<br>${scopes}`:''}
    ${b.can_retry?`<br><button type="button" class="btn btn-s" style="margin-top:8px" onclick="retryAccBusinessBot(${n},this)">🔁 ${b.status==='off'||b.status==='disabled'?'Подключить снова':'Подключить ещё раз'}</button>`:''}
    ${b.can_disconnect?`<br><button type="button" class="btn btn-s" style="margin-top:8px" onclick="offAccBusinessBot(${n},this)">⏸ Отключить на аккаунте</button>`:''}
  </div>`;
}

async function retryAccBusinessBot(id, button) {
  button.disabled = true;
  try {
    const r = await api(`/api/miniapp/account/${id}/business_bot`, {method:'POST'});
    toast(`🤖 Подключение поставлено в очередь (#${r.op_id}).`);
    if (r.op_id) pollOpResult(r.op_id, 'Подключение бизнес-бота');
  } catch(e) {
    toast('⚠️ '+errRu(e,'Не удалось поставить подключение'));
    button.disabled = false;
  }
}

function redrawAccBizBot(button, b, id) {
  const box = button.closest('.acc-bizbot');
  if (box && b) box.outerHTML = accBusinessBotHtml(b, id);
}

async function setAccBizScope(id, scope, button) {
  button.disabled = true;
  try {
    const r = await api(`/api/miniapp/account/${id}/business_bot/scope`, {method:'POST', body:JSON.stringify({scope})});
    toast(r.op_id ? '🤖 Telegram применит выбор через минуту-другую.' : '🤖 Выбор сохранён.');
    if (r.op_id) pollOpResult(r.op_id, 'Бизнес-бот: кого видит');
    redrawAccBizBot(button, r.business_bot, id);
  } catch(e) {
    toast('⚠️ '+errRu(e,'Не удалось сохранить выбор'));
    button.disabled = false;
  }
}

async function offAccBusinessBot(id, button) {
  if (!await askConfirm('Отключить бизнес-бота на этом аккаунте? Менеджер продаж перестанет отвечать его клиентам. Вернуть можно кнопкой «Подключить снова».')) return;
  button.disabled = true;
  try {
    const r = await api(`/api/miniapp/account/${id}/business_bot/off`, {method:'POST'});
    toast(`⏸ Отключение поставлено в очередь (#${r.op_id}).`);
    if (r.op_id) pollOpResult(r.op_id, 'Отключение бизнес-бота');
  } catch(e) {
    toast('⚠️ '+errRu(e,'Не удалось отключить'));
    button.disabled = false;
  }
}

function closeAccProxy() {
  if (!APX_EDIT) return;
  const {sel,btn,message}=APX_EDIT;
  APX_EDIT=null;
  sel.onchange=null; sel.replaceChildren(); sel.disabled=true;
  btn.disabled=true; message('');
}

function accProxyScopeChanged(scope) {
  if(APX_EDIT && APX_EDIT.scope!==scope) closeModal('mo-acc-proxy');
}

function renderAccountContacts(list) {
  if (!list.length) { txt('accContList', empty('📇','Нет контактов','В адресной книге аккаунта пусто')); return; }
  const sel = ACC_CONT_SEL;
  txt('accContList', list.map(c => {
    const ico = c.is_bot ? '🤖' : '👤';
    const sub = [c.username?'@'+esc(c.username):'', c.phone?esc(c.phone):''].filter(Boolean).join(' · ');
    if (sel) {
      // Режим выбора: массовая отправка работает по @username, остальных не выбрать.
      const on = sel.has(c.id);
      const canPick = !!c.username;
      return `<div class="li ${canPick?'tap':''}" ${canPick?`onclick="toggleAccContPick(${c.id})"`:''} style="${canPick?'':'opacity:.45'}">
        <div class="acc-check ${on?'on':''}">${on?'✓':''}</div>
        <div class="li-body"><div class="li-name">${esc(c.name)}${c.premium?' ⭐':''}</div><div class="li-sub">${sub||'без @username'}</div></div></div>`;
    }
    // Обычный режим: написать можно ЛЮБОМУ контакту (по @username или по id+hash).
    return `<div class="li"><div class="row-ico" style="background:var(--bg-green-16)">${ico}</div>
      <div class="li-body"><div class="li-name">${esc(c.name)}${c.premium?' ⭐':''}</div><div class="li-sub">${sub}</div></div>
      <div class="li-right"><button class="btn btn-s" style="padding:5px 12px;font-size:var(--fs-sm)" onclick="event.stopPropagation();writeContact(${c.id})" aria-label="Написать">✍️</button></div></div>`;
  }).join(''));
}

async function openAccountContacts(accId) {
  const origin = {accId:String(accId), sourceId:accId, scope:_editorAuth()};
  ACC_CONTACT_ORIGIN = origin;
  const active = () => ACC_CONTACT_ORIGIN === origin && accountConsoleOriginActive(origin,'s-acccontacts');
  const settle = () => recordCoveredAccountRead(origin,'s-acccontacts',ACC_CONTACT_ORIGIN === origin);
  ACC_CONSOLE_ID = accId;
  ACC_CONTACTS = [];
  ACC_CONT_SEL = null;  // выходим из режима выбора при каждом открытии
  push('s-acccontacts');
  txt('accContList', '<div class="spin-wrap"><div class="spin"></div></div>');
  const s = document.getElementById('accContSearch'); if (s) s.value = '';
  const bulk = document.getElementById('accContBulk'); if (bulk) bulk.style.display = 'none';
  try {
    const d = await api('/api/miniapp/account/'+accId+'/contacts',{editorScope:origin.scope,editorActive:active});
    if (!active()) { settle(); return; }
    ACC_CONTACTS = d.contacts || [];
    renderAccountContacts(ACC_CONTACTS);
  } catch(e) { if (active()) txt('accContList', errHtml(errRu(e),'openAccountContacts('+accId+')')); else settle(); }
}

async function reloadAccountChat() {
  const body = document.getElementById('achatBody'), target = ACC_CHAT_TARGET;
  if (!body || !accountChatActive(target)) { dropAccountChatOnScopeChange(target); return; }
  const seq = ++target.history;
  const active = () => accountChatActive(target) && seq === target.history;
  const settle = () => recordCoveredAccountRead(target,'s-accchat',ACC_CHAT_TARGET === target && seq === target.history);
  const hashQuery = target.hash != null && target.hash !== '' ? '?access_hash='+encodeURIComponent(target.hash) : '';
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api(accountChatPath(target)+'/history'+hashQuery,{editorScope:target.scope,editorActive:active});
    if (!active()) { settle(); return; }
    if (d.peer_name) txt('achat-title', esc(d.peer_name));
    const msgs = d.messages || [];
    if (!msgs.length) { body.innerHTML = '<div class="empty-inline" style="padding:30px 12px">Нет сообщений — напишите первым</div>'; return; }
    body.innerHTML = msgs.map(m => {
      const out = m.out;
      const media = m.media ? `<div style="opacity:.85;font-size:var(--fs-sm);margin-bottom:2px">${esc(m.media)}</div>` : '';
      const text = m.text ? `<div style="white-space:pre-wrap;word-break:break-word">${esc(m.text)}</div>` : '';
      const time = m.date ? dt(m.date) : '';
      return `<div style="display:flex;${out?'justify-content:flex-end':''};margin-bottom:8px">
        <div style="max-width:82%;padding:8px 12px;border-radius:14px;font-size:var(--fs-base);${out?'background:var(--bubble-out);color:var(--text);border-bottom-right-radius:4px':'background:var(--bubble-in);color:var(--text);border-bottom-left-radius:4px'}">
          ${media}${text}<div style="font-size:var(--fs-xs);opacity:.5;margin-top:3px;text-align:right">${time}</div>
        </div></div>`;
    }).join('');
    body.scrollTop = body.scrollHeight;
  } catch(e) {
    if (active()) body.innerHTML = errHtml(errRu(e),'reloadAccountChat()');
    else settle();
  }
}

async function openAccountDialogs(accId) {
  const origin = {accId:String(accId), sourceId:accId, scope:_editorAuth()};
  ACC_DIALOG_ORIGIN = origin;
  const active = () => ACC_DIALOG_ORIGIN === origin && accountConsoleOriginActive(origin,'s-accdialogs');
  const settle = () => recordCoveredAccountRead(origin,'s-accdialogs',ACC_DIALOG_ORIGIN === origin);
  ACC_CONSOLE_ID = accId;
  ACC_DIALOGS = {}; ACC_DIALOG_HASH = {}; ACC_DIALOG_KIND = {}; ACC_DIALOG_USER = {};
  push('s-accdialogs');
  txt('adlgList', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/account/'+accId+'/dialogs', {editorScope:origin.scope, editorActive:active});
    if (!active()) { settle(); return; }
    const list = d.dialogs || [];
    ACC_DIALOGS = {}; ACC_DIALOG_HASH = {};
    list.forEach(dg => {
      ACC_DIALOGS[dg.id] = dg.name; ACC_DIALOG_HASH[dg.id] = dg.access_hash;
      ACC_DIALOG_KIND[dg.id] = dg.kind || ''; ACC_DIALOG_USER[dg.id] = dg.username || '';
    });
    if (!list.length) { txt('adlgList', empty('💬','Нет диалогов','У аккаунта пока нет переписок')); return; }
    txt('adlgList', list.map(dg => {
      const ico = {user:'👤',bot:'🤖',group:'👥',channel:'📡'}[dg.kind] || '💬';
      const last = dg.last_media ? esc(dg.last_media) : esc(dg.last_text || '');
      const pref = dg.last_out ? '<span style="opacity:.55">Вы: </span>' : '';
      const unread = dg.unread > 0 ? `<span class="badge b-bl">${dg.unread}</span>` : '';
      return `<div class="li tap" onclick="openAccountDialogFromList(${accId},'${dg.id}')">
        <div class="row-ico" style="background:var(--bg-blue-16)">${ico}</div>
        <div class="li-body"><div class="li-name">${esc(dg.name)}${dg.pinned?' 📌':''}</div>
          <div class="li-sub">${pref}${last}</div></div>
        <div class="li-right">${unread}<span class="chev">›</span></div>
      </div>`;
    }).join(''));
  } catch(e) { if (active()) txt('adlgList', errHtml(errRu(e),'openAccountDialogs('+accId+')')); else settle(); }
}

// Базовая переоценка возможностей флота. Точную проверку это не подменяет и
// так и говорит.
async function accCapsDiscover() {
  try {
    const r = await api('/api/miniapp/accounts/capabilities/discover', {method:'POST'});
    toast(r.message || 'Готово');
    const cur = window._accDetail;
    if (cur && cur.id) openAccount(cur.id);
  } catch(e) { toast('❗ ' + errRu(e, 'Не удалось оценить возможности')); }
}
