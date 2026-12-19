// ── Инвайтинг на карточке контакта (screens/contact_invite_link.js) ────────
// Первопричина: invite_target_log/contact_opt_out хранят инвайты/отказы как
// строки-target'ы, изолированно от unified_contacts — карточка контакта не
// могла показать «приглашался N раз» и не давала поставить opt-out без
// ручного ввода username/телефона. Бэкенд (services/contact_invite_link.py +
// 3 эндпоинта uch_contact_*) уже готов и протестирован; этот файл — тонкий
// UI-слой поверх него.
//
// Подключается ОДНОЙ строкой из openContactDetail(id) в index.html —
// самостоятельный аддитивный блок в конце карточки, не трогает остальной
// рендер. Экран s-contactdetail уже существует — здесь только новая секция.
'use strict';

function _cilEnsureBox() {
  let box = document.getElementById('cilBox');
  if (box) return box;
  const host = document.getElementById('cdBody');
  if (!host) return null;
  host.insertAdjacentHTML('beforeend',
    '<div class="sec" style="margin-top:8px">📨 Инвайтинг</div>' +
    '<div id="cilBox" style="padding:4px 16px 12px"></div>');
  return document.getElementById('cilBox');
}

let _cilRead;

async function renderContactInviteLink(contactId) {
  const origin = currentContactRefresh();
  if (!origin || origin.id !== contactId) return;
  const box = _cilEnsureBox();
  if (!box) return;
  const read = _cilRead = {};
  const attached = () => _cilRead === read && box.isConnected &&
    document.getElementById('cilBox') === box;
  const active = () => attached() && origin.valid();
  const settle = () => {
    if (active()) return true;
    if (attached() && box.closest('.screen')?.classList.contains('show')) box.innerHTML = errHtml('Карточка или сеанс изменились. Откройте контакт заново.', null);
    return false;
  };
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/uch/contacts/' + contactId + '/invite_history',
      {editorScope:origin.scope,editorActive:active});
    if (!settle()) return;
    box.innerHTML = _cilRender(d);
    const button = box.querySelector('button[data-invite-choice]');
    if (button) {
      const live = () => active() && origin.live() && box.contains(button);
      const optedOut = d.opted_out;
      button.onclick = () => optedOut ? _cilAllow(origin, live, button) : _cilOptOut(origin, live, button);
    }
  } catch (e) {
    if (settle()) box.innerHTML = errHtml(errRu(e), retryCall('renderContactInviteLink', contactId));
  }
}

function _cilRender(d) {
  const hist = d.history || [];
  const optedOut = d.opted_out;
  const histHtml = hist.length
    ? '<div class="lst" style="margin:6px 0">' + hist.slice(0, 10).map(h =>
        '<div class="row"><div class="row-body">' +
        '<div class="row-name">' + esc(h.group_key || '—') + '</div>' +
        '<div class="row-val">' + esc(String(h.created_at || '').slice(0, 16).replace('T', ' ')) +
        '</div></div></div>'
      ).join('') + '</div>'
    : '<div style="font-size:var(--fs-md);color:var(--hint);padding:4px 0">Инвайтов не найдено</div>';
  const badge = typeof optedOut !== 'boolean' ? '<span class="badge">Статус ограничения не подтверждён</span>' : optedOut
    ? '<span class="badge b-rd">🚫 В реестре «не приглашать»</span>'
    : '<span class="badge b-gr">✅ Можно приглашать</span>';
  const btn = typeof optedOut !== 'boolean' ? '' : optedOut
    ? '<button class="btn btn-s" data-invite-choice style="flex:0 0 auto">' +
      '✅ Разрешить приглашать</button>'
    : '<button class="btn btn-s" data-invite-choice style="flex:0 0 auto">' +
      '🚫 Не приглашать</button>';
  return '<div style="margin-bottom:6px">' + badge + '</div>' + histHtml +
    '<div style="margin-top:6px">' + btn + '</div>';
}

function _cilOptOut(origin, live, button) {
  return _cilChange(origin, live, button, '/opt_out', '🚫 Добавлено в реестр «не приглашать»');
}

function _cilAllow(origin, live, button) {
  return _cilChange(origin, live, button, '/allow_invite', '✅ Ограничение снято');
}

async function _cilChange(origin, live, button, path, success) {
  if (typeof live !== 'function' || !live()) return;
  const key = 'cil:' + origin.id, pending = origin.scope.pending;
  if (pending.has(key)) return;
  pending.set(key, true);
  button.disabled = true;
  try {
    const result = await api('/api/miniapp/uch/contacts/' + origin.id + path,
      {method:'POST', body:'{}', editorScope:origin.scope, editorActive:live, noAuthReplay:true});
    if (!live()) return;
    if (result?.ok !== true) { toast('Изменение не подтверждено. Проверьте статус.'); return; }
    toast(success);
    await renderContactInviteLink(origin.id);
  } catch (e) {
    if (live()) toast('Не удалось подтвердить изменение: ' + errRu(e, 'ошибка'));
  } finally {
    pending.delete(key);
    if (live()) button.disabled = false;
  }
}
