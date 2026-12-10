// Новые пользователи и виртуальный менеджер: кто пришёл к ботам и в каналы,
// кто ответил менеджеру, сводка за неделю и свои шаблоны первого сообщения.
// Действия над человеком (написать, CRM, стадия) — в уведомлении о нём.
//
// Сервер: /api/miniapp/leads (services/mini_app_leads.py).

let _ldData = null, _ldDataScope = null;
let _ldSeq = 0, _ldBusy = false;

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
  _ldData = null;
  _ldDataScope = null;
  _ldModal('<div class="modal-title">👥 Новые пользователи</div><div class="spin-wrap"><div class="spin"></div></div>');
  showModal('ldMbg');
  await _ldLoad();
}

async function _ldLoad() {
  const seq = ++_ldSeq, editorScope = _editorAuth();
  try {
    const d = await api('/api/miniapp/leads', {editorScope});
    if (seq !== _ldSeq) return;
    if (editorScope !== _editorAuth()) throw new Error('Сеанс изменился. Повторите загрузку.');
    _ldData = d;
    _ldDataScope = editorScope;
    _ldRender();
  } catch (e) {
    if (seq !== _ldSeq) return;
    _ldModal('<div class="modal-title">👥 Новые пользователи</div>' +
      `<div style="color:var(--red);font-size:14px;padding:8px 0">${esc(errRu(e, 'Не удалось загрузить'))}</div>` +
      '<button class="btn btn-s" style="width:100%" onclick="_ldLoad()">Повторить</button>');
  }
}

function _ldWhen(iso) {
  try { return new Date(iso).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}); }
  catch (_) { return ''; }
}

function _ldRender() {
  const d = _ldData || {};
  const st = d.stats || {};
  const m = d.manager;
  const mgr = m
    ? `👩‍💼 Менеджер: <b>${esc(m.label)}</b> — ${m.listening ? 'принимает ответы' : 'подключается…'}`
    : '👩‍💼 Менеджер не назначен. Нажмите «От менеджера» в уведомлении о новом пользователе — бот предложит выбрать аккаунт.';
  const stats = `За 7 дней: пришло <b>${st.total || 0}</b> (запустили бота ${st.starts || 0}, вступили ${st.joins || 0}, заявок ${st.requests || 0}), в CRM ${st.in_crm || 0}, ответов менеджеру <b>${st.replies || 0}</b>.`;
  const leads = (d.leads || []).map(l => {
    const who = l.username ? '@' + l.username : (l.name || 'ID ' + l.tg_user_id);
    const tail = [l.source + (l.source_title ? ' · ' + l.source_title : ''), l.status,
      l.replies ? `ответов: ${l.replies}` : '', l.in_crm ? 'в CRM' : ''].filter(Boolean).join(' · ');
    return `<div style="padding:8px 0;border-top:1px solid var(--sep)">
      <div style="font-size:14px">${esc(who)} <span style="color:var(--hint);font-size:12px">${esc(_ldWhen(l.last_at))}</span></div>
      <div class="li-sub" style="white-space:normal">${esc(tail)}</div></div>`;
  }).join('') || '<div class="li-sub" style="padding:8px 0">Пока никого. Новые люди появятся здесь после первого уведомления.</div>';
  const tpls = (d.templates || []).map(t => `<div class="row" style="padding:8px 0;border-top:1px solid var(--sep);display:flex;gap:8px;align-items:flex-start">
      <div style="flex:1;min-width:0"><div class="row-name" style="font-size:14px">${esc(t.title)}${t.custom ? '' : ' <span style="color:var(--hint);font-size:12px">встроенный</span>'}</div>
      <div class="li-sub" style="white-space:pre-wrap">${esc(t.body)}</div></div>
      ${t.custom ? `<button class="btn btn-s" data-template-id="${Number(t.id)}" onclick="_ldDelTpl(${Number(t.id)},this)" aria-label="Удалить шаблон">🗑</button>` : ''}</div>`).join('');
  _ldModal(`<div class="modal-title">👥 Новые пользователи</div>
    <p class="li-sub" style="white-space:normal">${mgr}</p>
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

async function _ldAddTpl() {
  if (_ldBusy) return;
  const body = (document.getElementById('ldTplBody')?.value || '').trim();
  const title = (document.getElementById('ldTplTitle')?.value || '').trim();
  if (!body) { toast('Напишите текст шаблона'); return; }
  _ldBusy = true;
  try {
    await api('/api/miniapp/leads/templates', {method: 'POST', body: JSON.stringify({title, body})});
    toast('Шаблон добавлен');
    await _ldLoad();
  } catch (e) {
    toast(errRu(e, 'Не удалось сохранить шаблон'));
  } finally { _ldBusy = false; }
}

async function _ldDelTpl(id, button) {
  if (_ldBusy || !Number.isSafeInteger(id) || id <= 0) return;
  const editorScope = _editorAuth();
  const data = _ldData;
  const modal = document.getElementById('ldMbg');
  const editorActive = () => Boolean(editorScope.token && editorScope === _editorAuth() &&
    editorScope === _ldDataScope && data === _ldData &&
    modal?.classList.contains('show') && button?.isConnected &&
    modal.contains(button) && button.dataset.templateId === String(id));
  if (!editorActive()) return;
  _ldBusy = true;
  try {
    if (!await confirmDelete('Удалить шаблон', button) || !editorActive()) return;
    await api('/api/miniapp/leads/templates/' + id, {method: 'DELETE', editorScope, editorActive});
    if (!editorActive()) return;
    toast('Шаблон удалён');
    await _ldLoad();
  } catch (e) {
    if (editorActive()) toast(errRu(e, 'Не удалось удалить шаблон'));
  } finally { _ldBusy = false; }
}
