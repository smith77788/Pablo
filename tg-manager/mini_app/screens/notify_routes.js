// Каналы уведомлений о ботах: отдельный канал-приёмник на каждую сеть проектов.
// Маршрут = куда (канал, где главный бот админ) + какие боты + какие события
// («запустили бота», «заявка на вступление»). Одно событие уходит во все
// подходящие каналы; личка — страховка, её можно выключить у маршрута.
//
// Сервер: /api/miniapp/notify_routes (services/mini_app_notify_routes.py).

let _nrData = null;
const _nrTests = new Set();
let _nrSeq = 0, _nrBusy = false, _nrWait, _nrEdit = null;   // маршрут в редакторе (копия), null — список

function _nrModal(inner) {
  let el = document.getElementById('nrMbg');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = 'nrMbg';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('nrMbg'); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal" role="dialog" aria-label="Каналы уведомлений">' +
    `<button class="modal-x" onclick="closeModal('nrMbg')" aria-label="Закрыть">✕</button>` +
    inner + '</div>';
  el.querySelector(".modal-x").focus();
}

async function openNotifyRoutes() {
  _nrEdit = null;
  _nrData = null;
  _nrModal('<div class="modal-title">📡 Каналы уведомлений</div><div class="spin-wrap"><div class="spin"></div></div>');
  showModal('nrMbg');
  document.querySelector('#nrMbg button').focus();
  await _nrLoad();
}

async function _nrLoad() {
  const seq = ++_nrSeq;
  try {
    await _nrWait?.catch(() => {});
    if (!_nrCurrent(seq)) return;
    const d = await api('/api/miniapp/notify_routes');
    if (!_nrCurrent(seq)) return;
    _nrData = d;
    _nrEdit ? _nrRenderEdit() : _nrRenderList();
  } catch (e) {
    if (!_nrCurrent(seq)) return;
    if (_nrEdit) { toast(errRu(e)); return; }
    _nrModal('<div class="modal-title">📡 Каналы уведомлений</div>' +
      `<div style="color:var(--red);font-size:var(--fs-base);padding:8px 0">${esc(errRu(e, 'Не удалось загрузить'))}</div>` +
      '<button class="btn btn-s" style="width:100%" onclick="_nrLoad()">Повторить</button>');
  }
}

function _nrCurrent(seq) { return seq === _nrSeq && !!document.getElementById('nrMbg')?.classList.contains('show'); }

async function _nrWrite(path, method, body) {
  try { return await (_nrWait = api('/api/miniapp/notify_routes' + path, {method, body})); }
  finally { _nrWait = null; }
}

function _nrBotName(id) {
  if (Number(id) === 0) return 'Каналы с главным ботом';
  const b = (_nrData?.bots || []).find(x => Number(x.bot_id) === Number(id));
  return b ? b.title : 'бот #' + id;
}

function _nrHowTo() {
  const d = _nrData || {};
  return `<p class="li-sub" style="white-space:normal">
    Дайте ${d.bot_username ? '@' + esc(d.bot_username) : 'главному боту'} право публикации в своём канале.
    ${d.add_url ? `<span><a href="${esc(d.add_url)}" onclick="try{tg.openTelegramLink('${escJs(d.add_url)}');return false}catch(_){return true}" style="color:var(--accent)">➕ Добавить бота в канал</a> · <button class="btn btn-s" onclick="_nrLoad()">Обновить</button></span>` : ''}
  </p>`;
}

function _nrRenderList() {
  const d = _nrData || {};
  const routes = d.routes || [];
  const ev = d.events || {};
  const rows = routes.map(r => {
    const bots = r.bot_ids == null ? 'все боты' : r.bot_ids.map((...a) => _nrBotName(...a)).join(', ');
    const events = (r.events || []).map(e => ev[e] || e).join(' · ');
    return `<div class="li">
      <button class="btn btn-s li-body" style="display:block;flex:1;min-width:0;min-height:44px;text-align:left" onclick="nrouteOpen(${Number(r.id)})">
        <div class="li-name">${esc(r.name || r.chat_title || 'Канал #' + r.chat_id)}</div>
        <div class="li-sub">${r.enabled ? 'Включён' : 'На паузе'} · ${esc(r.chat_title || String(r.chat_id))} · ${esc(bots)}</div>
        <div class="li-sub">${esc(events)}${r.details === false ? ' · только счётчик' : ''}${r.mute_dm ? ' · без лички' : ''}</div>
        ${r.last_error ? `<div class="li-sub" style="color:var(--red)">⚠️ ${esc(r.last_error)}</div>` : ''}
      </button>
      <button class="btn btn-s" style="min-height:44px;min-width:44px" aria-label="${r.enabled ? 'Поставить на паузу' : 'Включить'}" onclick="nrouteQuickToggle(${Number(r.id)}, this)">${r.enabled ? '⏸' : '▶'}</button></div>`;
  }).join('');
  _nrModal(`<div class="modal-title">📡 Каналы уведомлений</div>
    ${routes.length ? `<div class="lst">${rows}</div>` : '<p class="li-sub">Маршрутов пока нет.</p>'}
    <button class="btn btn-p" style="width:100%;margin-top:10px" onclick="nrouteOpen(0)">Новый маршрут</button>
    <button class="btn btn-s" style="width:100%;min-height:44px;margin-top:8px" onclick="_nrCrmAlerts()">Входящие CRM в личке бота</button>
    ${_nrHowTo()}`);
}

async function _nrCrmAlerts(enabled = null) {
  const seq = ++_nrSeq;
  const heading = '<div class="modal-title">Входящие CRM в личке бота</div>';
  const back = '<button class="btn btn-s" style="min-height:44px" onclick="_nrLoad()">Назад к каналам</button>';
  _nrModal(heading + '<p role="status">Проверяем настройку…</p>' + back);
  try {
    const d = await api('/api/miniapp/crm/inbound_notifications', enabled === null ? {} :
      {method:'POST', body:JSON.stringify({enabled})});
    if (!_nrCurrent(seq)) return;
    if (d?.ok !== true || typeof d.enabled !== 'boolean' || typeof d.effective !== 'boolean' ||
        !['batched','digest'].includes(d.delivery_mode)) throw Error();
    const state = d.effective ? 'Включены' : d.enabled ?
      'Отключена общая настройка «Лиды и заявки»' : 'Выключены';
    _nrModal(heading +
      '<p role="status">'+state+'</p>' +
      '<p class="li-sub">Только новые входящие подключённых аккаунтов флота, которые уже сохраняются в CRM. Бот присылает счётчик без имён и текста, только в вашу личку. Telegram Business и старые сообщения не входят.</p>' +
      '<p class="li-sub">'+(d.delivery_mode==='digest' ? 'Доставка по расписанию сводки.' : 'Входящие группируются; не чаще одного сообщения за пять минут.')+
      (d.quiet_enabled ? ' Учитываются тихие часы.' : '')+'</p>' +
      '<button class="btn btn-p" style="min-height:44px" onclick="_nrCrmAlerts('+(!d.enabled)+')">'+
      (d.enabled ? 'Выключить уведомления' : 'Включить уведомления')+'</button> '+back);
  } catch (_) {
    if (!_nrCurrent(seq)) return;
    _nrModal(heading + '<p role="status">Настройку не удалось подтвердить. Проверьте её ещё раз.</p>' +
      '<button class="btn btn-s" style="min-height:44px" onclick="_nrCrmAlerts()">Проверить</button> '+back);
  }
}

function nrouteOpen(id) {
  if (_nrBusy) return;
  ++_nrSeq;
  const r = (_nrData?.routes || []).find(x => Number(x.id) === Number(id));
  _nrEdit = r ? JSON.parse(JSON.stringify(r)) : {
    id: null, name: '', chat_id: _nrData.chats?.length === 1 ? _nrData.chats[0].chat_id : 0,
    bot_ids: null, events: Object.keys(_nrData?.events || {start: 1, join_request: 1, join: 1}),
    mute_dm: false, enabled: true, details: true,
  };
  _nrRenderEdit();
}

function _nrRenderEdit() {
  const d = _nrData || {};
  const r = _nrEdit;
  const chats = d.chats || [];
  const hasChat = chats.some(c => String(c.chat_id) === String(r.chat_id));
  const chatOpts = (hasChat ? '' : '<option value="">Выберите доступный канал</option>') + chats.map(c => `<option value="${esc(String(c.chat_id))}" ${String(c.chat_id) === String(r.chat_id) ? 'selected' : ''}>${esc(c.title)}</option>`).join('');
  const all = r.bot_ids == null;
  const sel = new Set((r.bot_ids || []).map(Number));
  const check = (label, on, fn) => `<label class="chk-row" style="display:flex;align-items:center;gap:8px;min-height:44px;border-bottom:1px solid var(--sep);overflow-wrap:anywhere">
    <input type="checkbox" ${on ? 'checked' : ''} onchange="${fn}">
    <span>${label}</span></label>`;
  const botRows = all ? '' : [{bot_id: 0, title: 'Главный бот'}].concat(d.bots || []).map(b =>
    check(esc(b.title), sel.has(Number(b.bot_id)), 'nrouteToggleBot(' + Number(b.bot_id) + ',this.checked)')).join('');
  const evRows = Object.entries(d.events || {}).map(([k, label]) =>
    check(esc(label), (r.events || []).includes(k), "nrouteToggleEvent('" + escJs(k) + "',this.checked)")).join('');
  const field = 'width:100%;min-height:44px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:var(--radius);padding:6px 8px;font-size:var(--fs-base);box-sizing:border-box';
  _nrModal(`<div class="modal-title">${r.id ? 'Настройка маршрута' : 'Новый маршрут'}</div>
    <fieldset id="nrFields" style="border:0;padding:0;margin:0;min-width:0">
    <input style="${field}" maxlength="60" aria-label="Название маршрута" placeholder="Название" value="${esc(r.name || '')}" oninput="_nrEdit.name=this.value">
    <div class="sec" style="margin:10px 0 4px">Куда слать</div>
    ${chats.length ? `<select aria-label="Канал назначения" style="${field}" onchange="_nrEdit.chat_id=Number(this.value)">${chatOpts}</select>` : '<div style="font-size:var(--fs-base);color:var(--red)">Нет подключённых каналов</div>'}
    ${_nrHowTo()}
    <div class="sec" style="margin:10px 0 4px">Какие боты</div>
    ${check('Все боты (включая новые)', all, 'nrouteAllBots(this.checked)')}
    <div style="max-height:220px;overflow:auto">${botRows}</div>
    <div class="sec">События</div>${evRows}
    ${check('Подробная карточка с кнопками (имя, TG ID, @username, телефон). Выключите, если канал видят посторонние: придёт только счётчик', r.details !== false, '_nrEdit.details=this.checked')}
    ${check('Без копии в личку, если доставлено в канал', r.mute_dm, '_nrEdit.mute_dm=this.checked')}
    ${check('Маршрут включён', r.enabled, '_nrEdit.enabled=this.checked')}
    <div role="status" id="nrErr" style="color:var(--red);font-size:var(--fs-md);min-height:16px"></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
      <button class="btn btn-p" style="flex:1 1 100%" onclick="nrouteSave()">Сохранить</button>
      ${r.id ? `<button class="btn btn-s" id="nrTestButton" style="flex:1" ${_nrTests.has(Number(r.id)) ? 'disabled' : ''} onclick="nrouteTest(${Number(r.id)}, this)">Проверить сохранённый</button>
      <button class="btn btn-d" style="flex:1" onclick="nrouteDelete(${Number(r.id)})">🗑 Удалить</button>` : ''}
      <button class="btn btn-s" style="flex:1 1 100%" onclick="nrouteList()">← К списку</button>
    </div></fieldset>`);
}

function nrouteList() {
  if (_nrBusy) return;
  ++_nrSeq;
  _nrEdit = null;
  _nrRenderList();
}

function nrouteAllBots(on) {
  if (_nrBusy) return;
  _nrEdit.bot_ids = on ? null : [];
  _nrRenderEdit();
  document.querySelector('#nrFields input[type=checkbox]').focus();
}

function nrouteToggleBot(id, on) {
  const s = new Set((_nrEdit.bot_ids || []).map(Number));
  if (on) s.add(Number(id)); else s.delete(Number(id));
  _nrEdit.bot_ids = [...s];
}

function nrouteToggleEvent(k, on) {
  const s = new Set(_nrEdit.events || []);
  if (on) s.add(k); else s.delete(k);
  _nrEdit.events = [...s];
}

// Пауза/включение прямо из списка: раньше, чтобы временно заглушить канал,
// надо было открыть его, снять галочку «Включён» и сохранить. Шлём тот же
// маршрут с перевёрнутым флагом в ту же ручку сохранения (upsert по id).
async function nrouteQuickToggle(id, btn) {
  const r = (_nrData?.routes || []).find(x => Number(x.id) === Number(id));
  if (!r || _nrBusy) return;
  const seq = _nrSeq;
  _nrBusy = true;
  btn.disabled = true;
  try {
    await _nrWrite('', 'POST', JSON.stringify({...r, enabled: !r.enabled}));
    toast(r.enabled ? '⏸ Канал на паузе' : '📡 Канал включён');
    if (_nrCurrent(seq)) await _nrLoad();
  } catch (e) {
    toast(errRu(e, 'Не удалось изменить'));
  } finally { _nrBusy = false; btn.disabled = false; }
}

async function nrouteSave() {
  const err = document.getElementById('nrErr');
  if (_nrBusy || !_nrEdit) return;
  const r = _nrEdit, seq = _nrSeq;
  if (!(_nrData.chats || []).some(c => String(c.chat_id) === String(r.chat_id)) ||
      !r.events?.length || r.bot_ids?.length === 0) {
    err.textContent = 'Выберите доступный канал, ботов и события';
    return;
  }
  err.textContent = '';
  const fields = document.getElementById('nrFields');
  _nrBusy = fields.disabled = true;
  try {
    await _nrWrite('', 'POST', JSON.stringify(r));
    toast('Маршрут сохранён');
    if (_nrCurrent(seq)) {
      _nrEdit = null;
      await _nrLoad();
    }
  } catch (e) { err.textContent = errRu(e, 'Не удалось сохранить'); }
  finally { _nrBusy = fields.disabled = false; }
}

async function nrouteTest(id, btn) {
  const rid = Number(id), edit = _nrEdit, seq = _nrSeq;
  if (_nrBusy || !Number.isSafeInteger(rid) || rid <= 0 || Number(edit?.id) !== rid ||
      !_nrCurrent(seq) || _nrTests.has(rid)) return;
  const current = () => edit === _nrEdit && _nrCurrent(seq);
  const status = text => {
    const err = current() ? document.getElementById('nrErr') : null;
    if (err) err.textContent = text;
  };
  const uncertain = 'Не удалось подтвердить доставку. Проверьте канал перед повтором.';
  _nrTests.add(rid);
  if (btn) btn.disabled = true;
  status('');
  try {
    const result = await api('/api/miniapp/notify_routes/' + rid + '/test', {
      method: 'POST', body: '{}',
    });
    if (!current()) return;
    if (result?.ok === true) toast('🔔 Тестовое сообщение отправлено в канал');
    else status(uncertain);
  } catch (e) {
    // Only these responses establish rejection before/during the send. A
    // transport timeout or a failed acknowledgement might follow delivery.
    const refused = [400, 401, 403, 404].includes(e?.status);
    status(refused ? errRu(e, 'Канал не принял сообщение') : uncertain);
  } finally {
    _nrTests.delete(rid);
    if (btn) btn.disabled = false;
    if (_nrCurrent(_nrSeq) && Number(_nrEdit?.id) === rid) {
      const active = document.getElementById('nrTestButton');
      if (active) active.disabled = false;
    }
  }
}

async function nrouteDelete(id) {
  const seq = _nrSeq;
  if (_nrBusy || !await askConfirm('Удалить маршрут? Канал в Telegram останется.')) return;
  if (!_nrCurrent(seq) || _nrBusy) return;
  _nrBusy = true;
  try {
    await _nrWrite('/' + Number(id), 'DELETE');
    toast('Маршрут удалён');
    if (_nrCurrent(seq)) { _nrEdit = null; await _nrLoad(); }
  } catch (e) { toast(errRu(e, 'Не удалось удалить')); }
  finally { _nrBusy = false; }
}
