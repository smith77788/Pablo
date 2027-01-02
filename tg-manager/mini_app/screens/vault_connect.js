// 🗄 Подключение Хранилища диалогов — окно «в один-два тапа».
//
// Хранилище — одна из главных фишек продукта, а подключить его можно было
// только с экрана Хранилища, о котором новичок не знает. Это окно открывают
// шаг «Быстрого старта» (services/onboarding.py, action vault_connect), ссылка
// #vault_connect из бота и подсказки на главной.
//
// Само подключение делает Telegram, не мы: бота добавляют в «Telegram для
// бизнеса → Чат-боты». Поэтому окно сводит работу к двум действиям —
// скопировать имя бота и вставить его там, — а статус проверяет само, когда
// человек возвращается в приложение из настроек Telegram.

let _vaultOwnerRevision = 0, _vaultExportReceipt = null;
let _VC_OPEN = false;
let _VC_BOT = '';

function _vcBody(st) {
  const bot = _VC_BOT ? '@' + _VC_BOT : 'бота';
  const diag = (st && st.diagnostics) || {};
  const connected = !!(st && st.connected);
  const disabled = !connected && diag.health === 'disabled';
  const status = connected
    ? '<div class="vc-status vc-on">✅ Подключено — переписка сохраняется</div>'
    : (disabled
      ? '<div class="vc-status vc-warn">⏸ Отключено — новые сообщения не сохраняются</div>'
      : '<div class="vc-status vc-off">○ Ещё не подключено</div>');
  const perks =
    '<div class="vc-perks">' +
      '<div>🗑 <b>Удалённые сообщения</b> — остаются у вас, даже если собеседник стёр их или весь диалог</div>' +
      '<div>✏️ <b>Правки</b> — видно, что было написано до изменения</div>' +
      '<div>🔔 <b>Уведомления</b> — бот сообщит, когда кто-то удалит сообщение</div>' +
      '<div>🔎 <b>Поиск и ответ</b> — по всей истории, ответ прямо из архива</div>' +
      '<div>🔒 Всё хранится в зашифрованном виде</div>' +
    '</div>';
  if (connected) {
    return status + perks +
      '<button class="btn btn-p" style="width:100%;margin-top:12px" onclick="vcOpenArchive()">🗄 Открыть Хранилище</button>' +
      '<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="closeVaultConnect()">Готово</button>';
  }
  return status + perks +
    '<div class="vc-steps">' +
      '<div><span class="vc-n">1</span> Скопируйте имя бота</div>' +
      '<div><span class="vc-n">2</span> Настройки Telegram → <b>Telegram для бизнеса</b> → <b>Чат-боты</b></div>' +
      '<div><span class="vc-n">3</span> Вставьте <b>' + esc(bot) + '</b> и разрешите доступ к чатам</div>' +
    '</div>' +
    (_VC_BOT ? '<button class="btn btn-p" style="width:100%;margin-top:12px" onclick="vcCopyBot()">📋 Скопировать ' + esc(bot) + '</button>' : '') +
    '<button class="btn btn-s" id="vcCheckBtn" style="width:100%;margin-top:8px" onclick="vcCheck(true)">🔄 Я подключил — проверить</button>' +
    '<button class="btn btn-d" style="width:100%;margin-top:8px" onclick="closeVaultConnect()">Позже</button>' +
    '<div class="vc-hint">Вернитесь сюда после подключения — статус обновится сам.</div>';
}

function _vcEl() {
  let bg = document.getElementById('vcMbg');
  if (bg) return bg;
  bg = document.createElement('div');
  bg.className = 'mbg';
  bg.id = 'vcMbg';
  bg.style.zIndex = '9998';
  bg.innerHTML =
    '<style>' +
      '#vcMbg .vc-status{font-size:var(--fs-md);font-weight:700;padding:8px 10px;border-radius:10px;margin-top:8px}' +
      '#vcMbg .vc-on{background:var(--bg-green-16,rgba(52,199,89,.16));color:var(--green)}' +
      '#vcMbg .vc-warn{background:rgba(251,191,36,.14);color:var(--orange)}' +
      '#vcMbg .vc-off{background:var(--bg2);color:var(--hint)}' +
      '#vcMbg .vc-perks{display:flex;flex-direction:column;gap:6px;margin-top:10px;font-size:var(--fs-md);line-height:1.4}' +
      '#vcMbg .vc-note{margin-top:10px;font-size:var(--fs-sm);line-height:1.45;padding:8px 10px;border-radius:10px;background:rgba(251,191,36,.12)}' +
      '#vcMbg .vc-steps{display:flex;flex-direction:column;gap:6px;margin-top:12px;font-size:var(--fs-md);line-height:1.4}' +
      '#vcMbg .vc-n{display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;background:var(--accent);color:#fff;font-size:var(--fs-xs);font-weight:700;margin-right:6px}' +
      '#vcMbg .vc-hint{font-size:var(--fs-xs);color:var(--hint);text-align:center;margin-top:8px}' +
    '</style>' +
    '<div class="modal">' +
      '<div class="modal-title">🗄 Хранилище диалогов</div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">Ваша переписка не пропадёт — даже если её удалят.</div>' +
      '<div id="vcBody"><div class="spin-wrap"><div class="spin"></div></div></div>' +
    '</div>';
  bg.onclick = e => { if (e.target === bg) closeVaultConnect(); };
  document.body.appendChild(bg);
  return bg;
}

async function openVaultConnect() {
  const bg = _vcEl();
  bg.classList.add('show');
  _VC_OPEN = true;
  await vcCheck(false);
}

function closeVaultConnect() {
  _VC_OPEN = false;
  const bg = document.getElementById('vcMbg');
  if (bg) bg.classList.remove('show');
}

// Проверка статуса. manual — нажата кнопка: тогда и отрицательный итог
// говорим вслух, иначе кнопка «проверить» выглядит как ничего не сделавшая.
async function vcCheck(manual) {
  const body = document.getElementById('vcBody');
  if (!body) return;
  const btn = document.getElementById('vcCheckBtn');
  if (btn) { btn.disabled = true; btn.textContent = '🔄 Проверяю…'; }
  let st = null;
  try {
    st = await api('/api/miniapp/vault/status');
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Не удалось узнать статус'), 'vcCheck(true)');
    return;
  }
  const wasOff = body.dataset.connected !== '1';
  _VC_BOT = (st && st.bot_username) || _VC_BOT;
  body.innerHTML = _vcBody(st);
  body.dataset.connected = st && st.connected ? '1' : '0';
  if (st && st.connected && wasOff && body.dataset.seen === '1') {
    try { tg.HapticFeedback && tg.HapticFeedback.notificationOccurred('success'); } catch (_) {}
    toast('✅ Хранилище подключено');
    if (typeof loadOnboarding === 'function') loadOnboarding();
  } else if (manual && !(st && st.connected)) {
    toast('Пока не видим подключения — проверьте, что бот добавлен в «Чат-боты»');
  }
  body.dataset.seen = '1';
}

function vcCopyBot() {
  if (!_VC_BOT) return;
  try { tg.HapticFeedback && tg.HapticFeedback.impactOccurred('light'); } catch (_) {}
  copyToClipboard('@' + _VC_BOT, '📋 Скопировано — вставьте в «Чат-боты»');
}

function vcOpenArchive() {
  closeVaultConnect();
  openVault();
}

// Человек ушёл в настройки Telegram и вернулся — проверяем сами, без кнопки.
function _vcOnReturn() {
  if (_VC_OPEN && document.visibilityState !== 'hidden') vcCheck(false);
}
try { document.addEventListener('visibilitychange', _vcOnReturn); } catch (_) {}
try { tg && tg.onEvent && tg.onEvent('activated', _vcOnReturn); } catch (_) {}

// Вход в архив, подтверждённый текущим сеансом и владельцем.
async function openVault(refreshOnly, folder) {
  if (!refreshOnly) push('s-vault');
  VAULT_FOLDER = folder || 'all';
  document.getElementById('vaultConnect').style.display = 'none';
  const s = document.getElementById('vaultSearch'); if (s) s.value = '';
  txt('vaultList','<div class="spin-wrap"><div class="spin"></div></div>');
  const analytics = document.getElementById('vaultAnalytics');
  const scope = _editorAuth();
  const revision = _vaultOwnerRevision, receipt = _vaultExportReceipt = {};
  const view = {owner:VAULT_OWNER_ID, scope, ready:false};
  analytics._vaultView = view;
  analytics.innerHTML = '';
  // Сеанс, владелец и экран — те же, что при открытии: иначе ответ уже чужой.
  const current = () => revision === _vaultOwnerRevision && receipt === _vaultExportReceipt &&
    vaultAnalyticsCurrent(analytics, view);
  if (!current()) { txt('vaultList', errHtml('Сеанс изменился. Откройте хранилище заново.', 'openVault()')); return; }
  try {
    const st = await api(vaultPath('/api/miniapp/vault/status'), {editorScope:scope,editorActive:current});
    if (!current()) return;
    VAULT_VIEWER_ID = Number(st.viewer_id || 0) || null;
    VAULT_OWNER_ID = Number(st.owner_id || st.viewer_id || 0) || null;
    view.ready = Number.isSafeInteger(VAULT_OWNER_ID) && VAULT_OWNER_ID > 0 &&
      VAULT_OWNER_ID === (view.owner || VAULT_VIEWER_ID);
    view.owner = VAULT_OWNER_ID;
    VAULT_READ_ONLY = !!st.read_only;
    VAULT_CAN_REPLY = !!st.can_reply;
    Object.assign(receipt, {scope, owner:VAULT_OWNER_ID, viewer:VAULT_VIEWER_ID, revision});
    const settingsBtn = document.getElementById('vaultSettingsBtn');
    if (settingsBtn) settingsBtn.style.display = VAULT_READ_ONLY ? 'none' : '';
    const mode = document.getElementById('vaultOwnerMode');
    if (mode) mode.textContent = VAULT_READ_ONLY
      ? 'Режим администратора: только просмотр, без ответов и изменения настроек.'
      : 'Просматривается ваше хранилище.';
    if (st.is_admin) loadVaultOwners();
    else { const bar = document.getElementById('vaultOwnerBar'); if (bar) bar.style.display = 'none'; }
    const diag = st.diagnostics || {};
    // Диагностика «зависания»: если давно нет свежих сообщений или подключение
    // отвалилось — показываем понятный баннер с причиной и как переподключить.
    if (!st.connected || diag.health === 'disabled' || diag.health === 'never') {
      renderVaultConnect(st.bot_username, diag);
    } else if (diag.health === 'stale') {
      renderVaultStale(st.bot_username, diag);
    }
    await reloadVaultDialogs();
  } catch(e) { if (!current()) return; txt('vaultList', errHtml(errRu(e),'openVault()')); }
  if (current() && view.ready) loadVaultAnalytics();
}

// Разрешение на выдачу файла живёт только в исходном контексте.
function vaultExportScope(chatId) {
  const scope = _editorAuth(), nav = STACK_REV, owner = VAULT_OWNER_ID, viewer = VAULT_VIEWER_ID;
  const revision = _vaultOwnerRevision, screen = STACK.at(-1);
  const info = chatId != null ? _vaultInfoRequest : null, receipt = _vaultExportReceipt;
  return () => TK && scope === _editorScope && scope.token === TK &&
    scope.proof && scope.proof === _deviceProof && scope.proof === _editorProof() && owner && viewer &&
    receipt && receipt === _vaultExportReceipt && receipt.scope === scope &&
    receipt.owner === owner && receipt.viewer === viewer && receipt.revision === revision &&
    owner === VAULT_OWNER_ID && viewer === VAULT_VIEWER_ID && revision === _vaultOwnerRevision &&
    nav === STACK_REV && screen === STACK.at(-1) &&
    (chatId == null ? screen === 's-vault' && document.getElementById(screen)?.classList.contains('show')
      : info?.ready && !VAULT_READ_ONLY && info.scope === scope && vaultInfoAttached(info, chatId));
}
