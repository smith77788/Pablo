// 📲 Мини-апп на главном экране телефона (Telegram Bot API 8.0).
//
// Лидеры (ManyChat, amoCRM) живут на главном экране как приложение: открыл
// иконку — и ты в работе. Мини-апп до сих пор открывался только через бот:
// найти чат, нажать «Открыть». Telegram с версии 8.0 умеет положить ярлык
// мини-аппа на главный экран (tg.addToHomeScreen) и сказать, лежит ли он
// уже там (tg.checkHomeScreenStatus).
//
// Строка в настройках показывает честное состояние: уже добавлено, можно
// добавить, или клиент Telegram этого не умеет (тогда — что обновить).
function _hsSupported() {
  try { return !!(tg && tg.isVersionAtLeast && tg.isVersionAtLeast('8.0') && tg.addToHomeScreen); }
  catch (_) { return false; }
}
function _hsRender(status) {
  const lbl = document.getElementById('set-home-status');
  const btn = document.getElementById('set-home-btn');
  if (!lbl || !btn) return;
  if (!_hsSupported()) {
    lbl.textContent = 'Обновите Telegram: ярлык доступен с версии 8.0';
    btn.style.display = 'none';
    return;
  }
  if (status === 'added') {
    lbl.textContent = 'Уже на главном экране';
    btn.style.display = 'none';
  } else if (status === 'unsupported') {
    lbl.textContent = 'Это устройство не поддерживает ярлыки';
    btn.style.display = 'none';
  } else {
    lbl.textContent = 'Открывать одним касанием, без чата с ботом';
    btn.style.display = '';
  }
}
function loadHomeScreenStatus() {
  _hsRender('unknown');
  if (!_hsSupported() || !tg.checkHomeScreenStatus) return;
  try { tg.checkHomeScreenStatus(st => _hsRender(st)); } catch (_) {}
}
function addAppToHomeScreen() {
  if (!_hsSupported()) { _hsRender('unknown'); return; }
  try { tg.addToHomeScreen(); } catch (_) { toast('⚠️ Telegram не открыл добавление ярлыка'); }
}
try {
  if (tg && tg.onEvent) {
    tg.onEvent('homeScreenAdded', () => { _hsRender('added'); toast('📲 Ярлык добавлен на главный экран'); });
    tg.onEvent('homeScreenChecked', e => _hsRender(e && e.status));
  }
} catch (_) {}

// Второстепенные блоки загружаются при открытии, а не конкурируют со
// сводкой, уведомлениями и онбордингом за подключения WebView при старте.
const homeDetailPanelState = new WeakMap();
function refreshOpenHomePanels() {
  const panels = [
    // Полоса Хранилища отсюда ушла вместе со своим контейнером: он больше не
    // внутри этой секции, и грузить его дважды незачем (см. loadHome).
    ['homeProjectsFold', () => Promise.all([loadHomeProjects(), vaultPromoHome()])],
    ['homeMetricsFold', () => loadHomeMetrics()],
    ['homeHealthFold', () => loadOrganismPulse()],
  ];
  panels.forEach(([id, loader]) => {
    const fold = document.getElementById(id);
    if (!fold) return;
    let state = homeDetailPanelState.get(fold);
    if (!state) {
      state = {session:null, requested:false, pending:false};
      homeDetailPanelState.set(fold, state);
      fold.addEventListener('toggle', () => refreshHomePanel(fold, state, loader, false));
    }
    refreshHomePanel(fold, state, loader, true);
  });
}

async function refreshHomePanel(fold, state, loader, force) {
  if (!fold.open || !TK) return;
  const session = TK;
  if (state.session !== session) {
    state.session = session;
    state.requested = false;
    state.pending = false;
  }
  if (state.pending || (state.requested && !force)) return;
  state.pending = true;
  state.requested = true;
  try {
    await loader();
  } finally {
    if (state.session === session) state.pending = false;
  }
}

async function loadHomeMetrics() {
  const panel = document.getElementById('homeMetricsFold');
  if (!panel?.open || !TK) return;
  const session = TK;
  if (loadHomeMetrics.pending === session) return;
  const retry = panel.contains(document.activeElement) &&
    document.activeElement.matches('#homeDataStatus button');
  const status = document.getElementById('homeDataStatus');
  const cached = loadHomeMetrics.lastSession === session ? loadHomeMetrics.lastData : null;
  if (!cached && loadHomeMetrics.lastSession !== session) {
    for (const id of ['kpiScroll','miniChart','actList']) {
      document.getElementById(id)?.replaceChildren();
    }
  }
  loadHomeMetrics.pending = session;
  homeLoadState('homeDataStatus', cached ? 'Обновляем показатели. Пока показаны предыдущие данные.' : 'Загружаем показатели…');
  if (retry) status?.focus({preventScroll:true});
  try {
    const d = await api('/api/miniapp/dashboard');
    if (session !== TK) return;
    if (!d || (!Array.isArray(d.recent_activity) &&
        (d.recent_activity != null || !Object.prototype.hasOwnProperty.call(d, 'bots')))) {
      throw new Error('Нет данных в ответе');
    }
    const items = (d.recent_activity || []).filter(row => row && typeof row === 'object');
    renderCards({...d,recent_activity:items});
    renderAct(items);
    loadHomeMetrics.lastSession = session;
    loadHomeMetrics.lastData = d;
    homeLoadState('homeDataStatus', '');
  } catch(e) {
    if (session !== TK) return;
    homeLoadState('homeDataStatus', cached
      ? 'Не удалось обновить показатели. Показаны предыдущие данные, они могут быть устаревшими.'
      : 'Показатели недоступны. Это не нулевые значения.', true);
    if (!cached) {
      for (const id of ['kpiScroll','miniChart','actList']) {
        document.getElementById(id)?.replaceChildren();
      }
    }
  } finally {
    if (loadHomeMetrics.pending === session) loadHomeMetrics.pending = null;
  }
}

// Группируем записи по локальным календарным датам, а не по номеру дня
// недели: семь суток считаются корректно даже при переводе часов.
function homeActivityWeek(activities, now = new Date()) {
  const key = d => [d.getFullYear(), d.getMonth(), d.getDate()].join('-');
  const week = Array.from({length:7}, (_, i) => ({
    date: new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6 + i),
    count: 0,
  }));
  const byDay = new Map(week.map(item => [key(item.date), item]));
  for (const item of activities) {
    if (!item?.created_at) continue;
    const date = new Date(item.created_at);
    if (!Number.isFinite(date.getTime()) || date > now) continue;
    const day = byDay.get(key(date));
    if (day) day.count += 1;
  }
  return week;
}

function renderMiniChart(acts) {
  const el = document.getElementById('miniChart');
  if (!el) return;
  const days = homeActivityWeek(acts);
  const total = days.reduce((sum, day) => sum + day.count, 0);
  if (!total) {
    el.innerHTML = empty('📅', 'Нет недавних операций', 'В полученной ленте нет операций за последние 7 календарных дней.');
    return;
  }
  const max = Math.max(...days.map(day => day.count));
  const label = days.map(day => day.date.toLocaleDateString('ru-RU') + ': ' + day.count).join(', ');
  el.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px;gap:8px">
    <span style="font-size:var(--fs-sm);font-weight:600;color:var(--hint)">Из последних 10 операций, не полная статистика</span>
    <span class="badge b-bl">${total} в срезе</span>
  </div>
  <div class="mini-bars" role="img" aria-label="${esc(label)}">${days.map(({date,count})=>`<div class="mini-bar-col">
    <div class="mini-bar-item" style="height:${Math.max(3,Math.round(count/max*48))}px;background:${count>0?'linear-gradient(to top,var(--btn),rgba(96,165,250,.45))':'rgba(var(--fg-rgb),.06)'}"></div>
    <div class="mini-bar-lbl">${date.toLocaleDateString('ru-RU',{weekday:'short'})}</div>
  </div>`).join('')}</div>`;
}
