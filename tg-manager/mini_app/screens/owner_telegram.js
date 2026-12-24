// Личный Telegram проверяется отдельно от входов в панель и аккаунтов флота.
const OWNER_TELEGRAM_GUARD = {request:0, data:null, busy:false};
function ownerTelegramWhen(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return 'неизвестно';
  return new Date(value * 1000).toLocaleString('ru-RU');
}
function renderOwnerTelegramGuard(data) {
  const panel = document.getElementById('ownerTelegramGuard');
  if (!panel) return;
  const title = '<div class="sec">🛡 Мой Telegram-аккаунт</div>';
  const note = '<p style="font-size:var(--fs-md);color:var(--hint)">Здесь устройства вашего личного Telegram. Входы в Infragram показаны отдельно ниже; код Infragram не заменяет облачный пароль Telegram.</p>';
  if (data.connected !== true || data.verified !== true) {
    const heading = data.connected === true ? 'Принадлежность аккаунта не подтверждена' : 'Личный Telegram не подключён';
    panel.innerHTML = title + '<div class="card" style="padding:12px">' + '<b>' + esc(heading) + '</b>' + note + '<p>' + esc(data.message || 'Для контроля устройств нужна авторизованная сессия именно вашего Telegram-аккаунта.') + '</p><p style="font-size:var(--fs-md)">Нажмите «Подключить мой Telegram», выберите вход по номеру и добавьте свой личный аккаунт. После входа вернитесь сюда и обновите проверку. Аккаунт с другим Telegram ID не будет принят как ваш основной.</p><div class="actions" style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-p" onclick="openAccImportModal()">Подключить мой Telegram</button><button class="btn btn-s" onclick="loadOwnerTelegramGuard()">Проверить подключение</button></div></div>';
    return;
  }
  const account = data.account || {};
  const identity = [account.first_name, account.phone, account.telegram_id ? 'Telegram ID '+account.telegram_id : ''].filter(Boolean).join(' · ');
  const password = data.twofa_on === true ? 'Облачный пароль Telegram включён' : data.twofa_on === false ? 'Облачный пароль Telegram выключен. Включите его в Telegram: Настройки → Конфиденциальность → Двухэтапная аутентификация.' : 'Состояние облачного пароля Telegram не удалось проверить';
  const monitoring = data.monitoring || {};
  const interval = Number(monitoring.interval_seconds);
  const monitorText = monitoring.mode === 'notify_only' ? 'Режим: уведомлять о новых устройствах, без автоматического завершения сеансов.' : 'Режим фоновой проверки не подтверждён.';
  const monitorLast = monitoring.last_checked_at ? 'Последняя проверка устройств: '+String(monitoring.last_checked_at) : 'Время последней проверки ещё не подтверждено.';
  const list = Array.isArray(data.sessions) ? data.sessions : [];
  let html = title + '<div class="card" style="padding:12px"><b>' + esc(identity || 'Ваш Telegram-аккаунт') + '</b>' + note + '<p>' + esc(password) + '</p><p style="font-size:var(--fs-md);color:var(--hint)">' + esc(monitorText) + (Number.isFinite(interval) && interval > 0 ? ' '+esc('Фоновая проверка: интервал '+interval+' сек.; при задержках Telegram дольше.') : '') + '<br>' + esc(monitorLast) + '</p>';
  html += '<button class="btn btn-s" onclick="openOwnerTelegramPassword()">Настроить облачный пароль Telegram</button>';
  if (monitoring.recorded === false) html += '<p style="color:var(--orange)">Список получен, но результат проверки не записан. Повторные уведомления и фоновый контроль пока не подтверждены.</p>';
  if (!data.can_close) html += '<p style="font-size:var(--fs-md);color:var(--orange)">Telegram не разрешает завершать другие устройства из нового сеанса Infragram до истечения 24 часов. При срочной угрозе завершите чужой сеанс с вашего старого устройства: Telegram → Настройки → Устройства.</p>';
  if (data.message) html += '<p style="font-size:var(--fs-md)">' + esc(data.message) + '</p>';
  if (!list.length) html += '<p>Сведения об устройствах не получены. Пустой список не подтверждает отсутствие чужих входов.</p>';
  list.forEach((session, index) => {
    const flags = [session.current ? 'Сеанс Infragram' : '', session.trusted ? 'Это моё устройство' : '', session.reserve ? 'Запасной ключ' : ''].filter(Boolean);
    const label = [session.device, session.platform, session.app].filter(Boolean).join(' · ') || 'Неизвестное устройство';
    const where = [session.country, session.ip].filter(Boolean).join(' · ');
    const protectedSession = session.current || session.reserve || String(session.hash) === '0';
    html += '<div style="border-top:1px solid var(--sep);padding:12px 0;overflow-wrap:anywhere"><b>' + esc(label) + '</b><div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(flags.join(' · ') || 'Доверие не подтверждено') + '</div><div style="font-size:var(--fs-md)">' + esc(where) + '<br>' + esc('Вход: '+ownerTelegramWhen(session.created)) + '<br>' + esc('Активность: '+ownerTelegramWhen(session.active)) + '</div>';
    if (!protectedSession) {
      html += '<div class="actions" style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px"><button class="btn btn-s" onclick="ownerTelegramTrust('+esc(index)+')">' + esc(session.trusted ? 'Снять доверие' : 'Это моё устройство') + '</button>';
      if (data.can_close && !session.trusted) html += '<button class="btn btn-d" onclick="ownerTelegramClose('+esc(index)+')">Завершить сеанс</button>';
      html += '</div>';
    }
    html += '</div>';
  });
  panel.innerHTML = html + '<button class="btn btn-s" onclick="loadOwnerTelegramGuard()">Обновить устройства</button><div id="ownerTelegramActionStatus" role="status" aria-live="polite"></div></div>';
}
async function loadOwnerTelegramGuard() {
  const state = OWNER_TELEGRAM_GUARD;
  const panel = document.getElementById('ownerTelegramGuard');
  if (!panel) return;
  const request = ++state.request;
  state.data = null;
  panel.innerHTML = '<div class="sec">🛡 Мой Telegram-аккаунт</div><div role="status" style="padding:12px">Проверяем личный Telegram и его устройства…</div>';
  try {
    const data = await api('/api/miniapp/owner/telegram');
    if (request !== state.request) return;
    if (!data || typeof data.connected !== 'boolean' || typeof data.verified !== 'boolean') throw new Error('Ответ проверки неполный');
    state.data = data;
    renderOwnerTelegramGuard(data);
  } catch (error) {
    if (request !== state.request) return;
    panel.innerHTML = '<div class="sec">🛡 Мой Telegram-аккаунт</div><div class="card" style="padding:12px"><b>Не удалось проверить защиту Telegram</b><p>' + esc(errRu(error, 'Повторите проверку позже')) + '</p><p>Нельзя подтвердить состояние устройств. Код Infragram защищает панель, но не вход в Telegram.</p><button class="btn btn-s" onclick="loadOwnerTelegramGuard()">Повторить проверку</button></div>';
  }
}
function ownerTelegramTrust(index) { return ownerTelegramAction(index, 'trust'); }
function ownerTelegramClose(index) { return ownerTelegramAction(index, 'close'); }
async function ownerTelegramAction(index, action) {
  const state = OWNER_TELEGRAM_GUARD;
  const data = state.data;
  const session = data && Array.isArray(data.sessions) ? data.sessions[index] : null;
  if (state.busy || !data || data.connected !== true || data.verified !== true || !session || session.current || session.reserve || String(session.hash) === '0') return;
  if (typeof session.hash !== 'string' || !/^-?\d+$/.test(session.hash)) { toast('Не удалось определить сеанс. Обновите список.'); return; }
  if (action === 'close' && (!data.can_close || session.trusted)) return;
  const trust = !session.trusted;
  const prompt = action === 'close' ? 'Завершить этот сеанс вашего Telegram-аккаунта? Устройство потеряет доступ к Telegram.' : trust ? 'Пометить это устройство как ваше? Оно перестанет считаться неизвестным.' : 'Снять доверие с этого устройства?';
  if (!await askConfirm(prompt) || state.data !== data || state.busy) return;
  state.busy = true;
  const status = document.getElementById('ownerTelegramActionStatus');
  if (status) status.textContent = 'Выполняем действие в Telegram…';
  try {
    const body = action === 'trust' ? {hash:session.hash, trust} : {hash:session.hash};
    // Путь пишем целиком, а не склейкой: ручку, собранную из куска строки,
    // не видит проверка «у каждой ручки есть дверь» — она читала этот экран
    // как «бэкенд приехал, нажать нечем».
    const url = action === 'trust'
      ? '/api/miniapp/owner/telegram/session/trust'
      : '/api/miniapp/owner/telegram/session/close';
    const result = await api(url, {method:'POST', body:JSON.stringify(body)});
    if (result && result.ok === false) throw new Error(result.error || 'Telegram не выполнил действие');
    toast(action === 'close' ? 'Сеанс Telegram завершён' : 'Доверие устройству обновлено');
    await loadOwnerTelegramGuard();
  } catch (error) {
    const target = document.getElementById('ownerTelegramActionStatus');
    if (target) target.textContent = errRu(error, 'Не удалось выполнить действие. Обновите устройства.');
    toast(errRu(error, 'Не удалось выполнить действие'));
  } finally { state.busy = false; }
}

function openOwnerTelegramPassword() {
  const data = OWNER_TELEGRAM_GUARD.data;
  const id = Number(data && data.account && data.account.id);
  if (!data || data.connected !== true || data.verified !== true || !Number.isSafeInteger(id) || id <= 0) return;
  openAccProfile(id);
  document.getElementById('apOp').value = '2fa';
  apToggle();
}
