// Новые пользователи и виртуальный менеджер: кто пришёл к ботам и в каналы,
// кто ответил менеджеру, сводка за неделю и свои шаблоны первого сообщения.
// Нажатие на человека открывает действия (CRM, стадия, заметка, напоминание,
// ⭐) — ES-модуль lead_actions.js; «Назначить» выбирает аккаунт-менеджера.
//
// Сервер: /api/miniapp/leads (services/mini_app_leads.py).

let _ldView;

function closeLeadDesk() {
  if (!_ldView) return;
  _ldView = null;
  document.getElementById('ldMbg')?.replaceChildren();
}

function leadDeskScopeChanged(scope) {
  if (_ldView && _ldView.scope !== scope) closeModal('ldMbg');
}
function _ldCheckScope() { if (_ldView) _editorAuth(); }
for (const event of ['focus','pageshow','storage']) window.addEventListener(event,_ldCheckScope);
document.addEventListener('visibilitychange',_ldCheckScope);

function _ldActive(view) {
  return view && view === _ldView && view.scope === _editorAuth()
    && document.getElementById('ldMbg')?.classList.contains('show');
}

function _ldModal(inner) {
  let el = document.getElementById('ldMbg');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = 'ldMbg';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('ldMbg'); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal" role="dialog" aria-label="Новые пользователи">' +
    `<button class="modal-x" onclick="closeModal('ldMbg')" aria-label="Закрыть">✕</button>` +
    inner + '</div>';
}

async function openLeadDesk() {
  const scope = _editorAuth();
  if (!scope?.token) return;
  const view = _ldView = {scope, seq:0, data:null, busy:false};
  _ldModal('<div class="modal-title">👥 Новые пользователи</div><div class="spin-wrap"><div class="spin"></div></div>');
  showModal('ldMbg');
  await _ldLoad(view);
}

async function _ldLoad(view = _ldView) {
  if (!_ldActive(view)) return;
  const seq = ++view.seq, editorScope = view.scope;
  const editorActive = () => _ldActive(view) && seq === view.seq;
  try {
    const d = await api('/api/miniapp/leads/desk', {editorScope, editorActive});
    if (!editorActive()) return;
    const title = document.getElementById('ldTplTitle')?.value;
    const body = document.getElementById('ldTplBody')?.value;
    view.data = d;
    _ldRender(d);
    if (title != null) document.getElementById('ldTplTitle').value = title;
    if (body != null) document.getElementById('ldTplBody').value = body;
  } catch (e) {
    if (!editorActive()) return;
    if (view.data) { toast(errRu(e, 'Не удалось обновить список')); return; }
    _ldModal('<div class="modal-title">👥 Новые пользователи</div>' +
      `<div style="color:var(--red);font-size:var(--fs-base);padding:8px 0">${esc(errRu(e, 'Не удалось загрузить'))}</div>` +
      '<button class="btn btn-s" style="width:100%" onclick="_ldLoad()">Повторить</button>');
  }
}

function _ldWhen(iso) {
  try { return dt(iso, {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}); }
  catch (_) { return ''; }
}

function _ldRender(d) {
  const st = d.stats || {};
  const m = d.manager;
  const mgr = m
    ? `👩‍💼 Менеджер: <b>${esc(m.label)}</b> — ${m.listening ? 'принимает ответы' : 'подключается…'}`
    : '👩‍💼 Менеджер не назначен.';
  const stats = `За 7 дней: пришло <b>${st.total || 0}</b> (запустили бота ${st.starts || 0}, вступили ${st.joins || 0}, заявок ${st.requests || 0}), в CRM ${st.in_crm || 0}, ответов менеджеру <b>${st.replies || 0}</b>.`;
  const leads = (d.leads || []).map(l => {
    // Номера может не быть вовсе: «ID undefined» читается как поломка.
    const _lid = Number(l.tg_user_id || 0);
    const who = l.username ? '@' + l.username
              : (l.name || (_lid ? 'ID ' + _lid : 'Без имени'));
    const tail = [l.source + (l.source_title ? ' · ' + l.source_title : ''), l.status,
      l.replies ? `ответов: ${l.replies}` : '', l.in_crm ? 'в CRM' : ''].filter(Boolean).join(' · ');
    return `<div class="tap" role="button" tabindex="0" onclick="_ldLead(${Number(l.id)})" style="padding:8px 0;border-top:1px solid var(--sep)">
      <div style="font-size:var(--fs-base)">${esc(who)} <span style="color:var(--hint);font-size:var(--fs-sm)">${esc(_ldWhen(l.last_at))}</span></div>
      <div class="li-sub" style="white-space:normal">${esc(tail)}</div></div>`;
  }).join('') || '<div class="li-sub" style="padding:8px 0">Пока никого. Новые люди появятся здесь после первого уведомления.</div>';
  const tpls = (d.templates || []).map(t => `<div class="row" style="padding:8px 0;border-top:1px solid var(--sep);display:flex;gap:8px;align-items:flex-start">
      <div style="flex:1;min-width:0"><div class="row-name" style="font-size:var(--fs-base)">${esc(t.title)}${t.custom ? '' : ' <span style="color:var(--hint);font-size:var(--fs-sm)">встроенный</span>'}</div>
      <div class="li-sub" style="white-space:pre-wrap">${esc(t.body)}</div></div>
      ${t.custom ? `<button class="btn btn-s" data-template-id="${Number(t.id)}" onclick="_ldEditTpl(${Number(t.id)},this)" aria-label="Изменить шаблон">✏️</button>
      <button class="btn btn-s" data-template-id="${Number(t.id)}" onclick="_ldDelTpl(${Number(t.id)},this)" aria-label="Удалить шаблон">🗑</button>` : ''}</div>`).join('');
  _ldModal(`<div class="modal-title">👥 Новые пользователи</div>
    <p class="li-sub" style="white-space:normal">${mgr} <a href="#" onclick="_ldx('openLeadManager');return false">${m ? 'Сменить' : 'Назначить'}</a></p>
    <p class="li-sub" style="white-space:normal">${stats}</p>
    <div style="font-weight:600;margin-top:10px">Шаблоны сообщений</div>
    ${tpls}
    <div style="padding:8px 0;border-top:1px solid var(--sep)">
      <input id="ldTplTitle" maxlength="32" placeholder="Название кнопки (необязательно)" style="width:100%;margin-bottom:6px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:var(--radius);padding:8px">
      <textarea id="ldTplBody" maxlength="4000" rows="3" placeholder="Текст сообщения человеку" style="width:100%;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:var(--radius);padding:8px"></textarea>
      <button class="btn btn-s" style="width:100%;margin-top:6px" onclick="_ldAddTpl()">➕ Добавить шаблон</button>
    </div>
    <div style="font-weight:600;margin-top:10px">Последние люди</div>
    ${leads}`);
}

// Карточка человека и выбор менеджера — ES-модуль lead_actions.js (S3).
async function _ldx(fn, arg) {
  try { const m = await import(new URL('lead_actions.js', document.baseURI)); arg ? m[fn](arg, () => _ldLoad()) : m[fn](() => _ldLoad()); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Раздел не загрузился')); }
}
function _ldLead(id) { const l = (_ldView?.data?.leads || []).find(x => Number(x.id) === id); if (l) _ldx('openLeadCard', l); }

async function _ldAddTpl() {
  const view = _ldView;
  if (!_ldActive(view) || !view.data || view.busy) return;
  const input = document.getElementById('ldTplBody'), titleInput = document.getElementById('ldTplTitle');
  const originalBody = input?.value || '', originalTitle = titleInput?.value || '';
  const body = originalBody.trim(), title = originalTitle.trim();
  if (!body) { toast('Напишите текст шаблона'); return; }
  const editorScope = view.scope, editorActive = () => _ldActive(view) && input.isConnected;
  view.busy = true;
  try {
    await api('/api/miniapp/leads/templates', {method:'POST', body:JSON.stringify({title, body}), editorScope, editorActive});
    if (!editorActive()) return;
    if (input.value === originalBody && titleInput.value === originalTitle) {
      input.value = ''; titleInput.value = '';
    }
    toast('Шаблон добавлен');
    await _ldLoad(view);
  } catch (e) {
    if (editorActive()) toast(errRu(e, 'Не удалось сохранить шаблон'));
  } finally { view.busy = false; }
}

// Шаблон жил «только создать и удалить»: опечатку в тексте на четыре тысячи
// знаков владелец правил, стирая шаблон и набирая его заново. Заголовок
// остаётся прежним — он подпись кнопки, а не часть текста.
async function _ldEditTpl(id, button) {
  const view = _ldView;
  if (!_ldActive(view) || !view.data || view.busy || !Number.isSafeInteger(id) || id <= 0) return;
  const tpl = (view.data.templates || []).find(t => Number(t.id) === id);
  if (!tpl) return;
  const editorScope = view.scope, data = view.data;
  const editorActive = () => _ldActive(view) && data === view.data &&
    button?.isConnected && button.dataset.templateId === String(id);
  const said = await askPrompt('Текст шаблона', {value: tpl.body, multiline: true});
  if (said === null || said === undefined || !editorActive()) return;
  const body = String(said).trim();
  if (!body) { toast('Напишите текст шаблона'); return; }
  if (body === String(tpl.body || '').trim()) return;   // ничего не поменялось
  view.busy = true;
  try {
    await api('/api/miniapp/leads/templates/' + id, {method: 'POST',
      body: JSON.stringify({body, title: tpl.title || ''}), editorScope, editorActive});
    if (!editorActive()) return;
    toast('Шаблон изменён');
    await _ldLoad(view);
  } catch (e) {
    if (editorActive()) toast(errRu(e, 'Не удалось изменить шаблон'));
  } finally { view.busy = false; }
}

async function _ldDelTpl(id, button) {
  const view = _ldView;
  if (!_ldActive(view) || !view.data || view.busy || !Number.isSafeInteger(id) || id <= 0) return;
  const editorScope = view.scope, data = view.data;
  const editorActive = () => _ldActive(view) && data === view.data &&
    button?.isConnected && button.closest('#ldMbg') && button.dataset.templateId === String(id);
  if (!editorActive()) return;
  view.busy = true;
  try {
    if (!await confirmDelete('Удалить шаблон', button) || !editorActive()) return;
    await api('/api/miniapp/leads/templates/' + id, {method:'DELETE', editorScope, editorActive});
    if (!editorActive()) return;
    toast('Шаблон удалён');
    await _ldLoad(view);
  } catch (e) {
    if (editorActive()) toast(errRu(e, 'Не удалось удалить шаблон'));
  } finally { view.busy = false; }
}
