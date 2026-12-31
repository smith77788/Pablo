'use strict';
/* Утилиты, настройки, оплата, админ-панель, платежи платформы, отчёты об ошибках, «повторить с правками».

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Utils ───────────────────────────────────────────────────────
function pctRu(v) {
  // Процент в русском виде: запятая вместо точки и прочерк вместо пустого поля.
  // Сервер округляет до десятых (`round(x, 1)`), и значение уходило в текст
  // сырым: владелец видел «93.8%» — точка в русском тексте такая же чужая
  // деталь, как латинская буква. А когда считать было нечего, сервер присылал
  // null, и на экране оказывалось «null%».
  if (v === null || v === undefined || v === '') return '—';
  v = +v;
  if (!isFinite(v)) return '—';
  const s = (Math.round(v * 10) / 10).toFixed(1);
  return (s.endsWith('.0') ? s.slice(0, -2) : s).replace('.', ',');
}

// Копирование в буфер обмена — единственная честная дверь.
//
// navigator.clipboard существует только в защищённом контексте, а встроенный
// браузер Telegram даёт его не всегда. Прежние вызовы делали одно из двух и оба
// раза обманывали: `navigator.clipboard?.writeText(x).then(...)` при отсутствии
// clipboard возвращал undefined, и `.then` падал TypeError мимо своего же
// .catch — пользователь не получал ни текста, ни сообщения; а
// `navigator.clipboard?.writeText(x); toast('✅ Скопировано')` писал «Скопировано»
// всегда. На экспорте сессии аккаунта это означало «сессия скопирована» при
// пустом буфере — и потерю самого ценного, что есть у аккаунта.
//
// Возвращает true только если копирование реально произошло.
async function copyToClipboard(text, okMsg, current) {
  if (current && !current()) return false;
  const s = (text === null || text === undefined) ? '' : String(text);
  if (!s) { toast('⚠️ Нечего копировать'); return false; }
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(s);
      if (current && !current()) return false;
      toast(okMsg || '📋 Скопировано');
      return true;
    }
  } catch(_) {}
  if (current && !current()) return false;
  // Запасной путь для незащищённого контекста: скрытое поле + execCommand.
  try {
    const ta = document.createElement('textarea');
    ta.value = s;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:-1000px;left:-1000px;opacity:0';
    document.body.appendChild(ta);
    ta.select();
    try { ta.setSelectionRange(0, s.length); } catch(_) {}
    const ok = !!(document.execCommand && document.execCommand('copy'));
    document.body.removeChild(ta);
    if (ok) { toast(okMsg || '📋 Скопировано'); return true; }
  } catch(_) {}
  toast('⚠️ Буфер обмена недоступен — скопируйте текст вручную');
  return false;
}

// Совместимость: прежнее имя осталось у части вызовов.
function copyText(t) { return copyToClipboard(t); }

// Честный прогресс операции: done не может превышать total (защита от «34/17»
// у операций, перевыполненных при ретрае/пере-подхвате со старыми счётчиками).
// Одна кнопка «Показать ещё» на все списки с потолком. Без неё экран молча
// обрывался на первой странице: тридцать из восьмидесяти выглядели как «всё,
// что есть», и владелец действовал по неполному списку, не зная об этом.
// Вид и текст — те же, что у списка контактов, где эта кнопка появилась первой.
// Кнопка «ещё» ОТКЛЮЧАЕТ СЕБЯ на время загрузки и ВОЗВРАЩАЕТСЯ, если загрузка
// не удалась.
//
// Смещение следующей страницы каждый загрузчик мини-аппа считает одинаково — по
// длине уже показанного списка. Пока ответ не пришёл, длина не меняется, и
// второе нажатие просит у сервера ТО ЖЕ САМОЕ: та же страница дописывается
// второй раз, в списке дубли, счётчик «N из M» перескакивает. Нажимают второй
// раз не от нетерпения — кнопка на нажатие никак не отвечала, а отсутствие
// ответа читается как непопадание.
//
// Возврат обязателен: часть загрузчиков на ошибке только показывает всплывашку
// и выходит, НИЧЕГО не перерисовывая (`loadMoreStrike`), — без возврата кнопка
// залипла бы «Загружаю…» навсегда, и страница стала бы недостижимой. Если
// загрузка удалась, список перерисован и прежнего узла в документе уже нет:
// `isConnected` это и ловит, поэтому возврат ничего не портит.
function uxMoreGuard(btn, run) {
  if (!btn || btn.disabled) return;
  // These pagers own their pending guard and keep the button focused.
  if (btn.closest?.('[data-rmch-footer],#farm-body>.ui-more')) return run();
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Загружаю…';
  const back = () => {
    if (!btn.isConnected) return;
    btn.disabled = false;
    btn.textContent = label;
  };
  let r;
  try { r = run(); } catch (e) { back(); throw e; }
  if (r && typeof r.then === 'function') r.then(back, back); else back();
}

function progFrac(o) {
  const t=o.total_items||0, d=o.done_items||0;
  return num(t>0?Math.min(d,t):d)+'/'+num(t);
}

// Таймзона: значение <input datetime-local> (ЛОКАЛЬНОЕ настенное время) → UTC ISO
// для бэка (он парсит fromisoformat с заменой Z). new Date(local) трактует строку как
// локальную — верно; new Date(local+'Z') трактовал бы как UTC (сдвиг на оффсет — баг).
function localToUtcIso(v) { return v ? new Date(v).toISOString() : null; }

// Date → значение для <input datetime-local> в ЛОКАЛЬНОМ времени (не toISOString,
// который вернул бы UTC и поле показало бы чужое время).
function toLocalInput(d) {
  const p = n => String(n).padStart(2,'0');
  return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+'T'+p(d.getHours())+':'+p(d.getMinutes());
}

// Перезагрузка текущей корневой вкладки. Безопасно только когда стек пуст —
// тогда видимый экран это ровно s-CUR, и loadTab(CUR) обновляет именно его.
// На вложенных экранах (STACK>0) reload вкладки обновил бы не тот экран, поэтому
// кнопку «Повторить» там не показываем (см. empty()).
function reloadView() {
  try {
    if (typeof STACK !== 'undefined' && STACK.length) return;
    if (typeof LOADED !== 'undefined') LOADED[CUR] = false;
    loadTab(CUR);
  } catch(_) {}
}

// Shared shell for screens with the existing keyboard refresh control.
// Titles are text, and only the calling screen supplies a refresh function.
function _mountClassicScreen(id, title, refresh, {titleId,tabs,burger}={}) {
  const current = document.getElementById(id);
  if (current) return current;
  const screen = document.createElement('div');
  screen.className = 'screen';
  screen.id = id;
  const key = esc(id);
  const nav = burger ? '<button type="button" class="hdr-burger" onclick="back()" aria-label="Назад">‹</button>' :
    '<div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>';
  const reload = burger ? '<div class="hdr-burger"'+ (refresh ?
    ' role="button" tabindex="0" aria-label="Обновить" title="Обновить">⟳' : '>') + '</div>' :
    '<div class="icon-btn" role="button" tabindex="0" aria-label="Обновить" style="margin-left:auto">🔄</div>';
  screen.innerHTML = '<div class="hdr">' + nav +
    '<div class="hdr-title"' + (titleId ? ' id="' + key + '-title"' : '') + '>' + esc(title) + '</div>' + reload + '</div>' +
    // Fixed module names, keys and labels only; nothing comes from API data.
    (tabs ? '<div class="filter-chips mod-tabs" '+(tabs==='money' ?
      'data-module="crm" data-tab="money" aria-label="Вкладки модуля «CRM»"' :
      'data-module="integrations" data-tab="connect" aria-label="Вкладки модуля «Интеграции»"')+' role="tablist"></div>' : '') +
    '<div class="sb"><div id="' + key + '-body"' + (burger?' class="sb-pass"':'') +
    ' style="padding:6px 0"><div class="spin-wrap"><div class="spin"></div></div></div></div>';
  if (refresh) screen.querySelector('.hdr').lastElementChild.onclick = refresh;
  document.body.appendChild(screen);
  return screen;
}

// Поле ответа в Хранилище — одна строка с resize:none, и длинный ответ
// прятался в прокрутку одной строки: видно было только последнюю. Растим
// высоту под текст до потолка (дальше прокрутка), и возвращаем к одной строке
// после отправки.
function autoGrowInput(el) {
  if (!el) return;
  el.style.height = 'auto';
  const max = parseInt(el.style.maxHeight) || 120;
  el.style.height = Math.min(el.scrollHeight, max) + 'px';
}

// Ctrl/⌘+Enter в поле ответа отправляет — как в Telegram и почте. В
// многострочном поле обычный Enter оставляем под перенос строки, поэтому
// отправка только с модификатором. Вешать на onkeydown поля ответа.
function sendOnCtrlEnter(ev, fn) {
  if (ev && ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
    ev.preventDefault();
    if (typeof fn === 'function') fn();
    return false;
  }
  return true;
}

// Исходы. Список обязан покрывать всё, что продукт пишет в журнал
// соответствия (словарь — services/compliance_engine.OUTCOME_RU, сверяет
// test_compliance_screen_counts_real_outcomes): английское слово на экране у
// владельца, который по-английски не читает, — это немой экран.
function outRu(v) {
  return {success:'✓ Успешно', ok:'✓ Успешно', done:'✓ Выполнено', ban:'⛔ Бан',
          flood_wait:'⏳ Лимит Telegram', error:'✕ Ошибка', failed:'✕ Не прошло',
          partial:'◐ Частично', blocked:'🚫 Заблокировано',
          cancelled:'⊘ Отменено владельцем', abuse_report:'⚖️ Основание жалобы',
          unknown:'· Без исхода',
          skipped:'— Пропущено', timeout:'⏱ Таймаут'}[String(v||'').toLowerCase()] || (v || '—');
}

// showInfo — стилизованное информ-сообщение (замена нативного alert). Использует
// Telegram showAlert (нативный стиль платформы), fallback на window.alert.
function showInfo(msg) {
  return new Promise(res => {
    try {
      if (tg && tg.showAlert) { tg.showAlert(String(msg), () => res()); return; }
    } catch(_) {}
    window.alert(msg); res();
  });
}

// Выбор одного варианта из списка. Родного диалога с вариантами у Telegram
// нет, а подставлять номер в askPrompt — заставлять владельца считать строки.
// options: [{value, label, sub}]. Возвращает value или null.
function askChoice(title, options, lifecycle) {
  // С какого размера списку нужен поиск: пять-шесть строк видно сразу, и поле
  // над ними только отняло бы место. Объявление живёт ВНУТРИ функции: в
  // модуле экранов исполняемый при загрузке код запрещён — порядок
  // подключения снова стал бы важен (tests/test_miniapp_app_modules_load_order).
  const ASK_CHOICE_FIND_FROM = 8;
  options = options || [];
  return new Promise(res => {
    const bg = document.createElement('div');
    bg.className = 'mbg show';
    bg.style.zIndex = '9999';
    const rows = options.map((o, i) =>
      // display:block — у .btn строка-flex, и подпись вставала СБОКУ от
      // названия, сжимая обе в узкие колонки.
      '<button class="btn btn-s _acr" data-i="' + i + '" style="display:block;width:100%;text-align:left;margin-bottom:6px;min-height:44px;overflow-wrap:anywhere">'
      + esc(o.label || String(o.value))
      + (o.sub ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">' + esc(o.sub) + '</div>' : '')
      + '</button>').join('');
    // Длинный список руками не пролистывают: в окне помещается пять-шесть
    // строк, а шаблонов, аккаунтов или каналов бывает сотня. Поле поиска
    // появляется только там, где листать действительно долго: на списке из
    // пяти строк оно само стало бы лишней строкой. Отбор идёт по тому, что
    // УЖЕ пришло, — новый запрос к серверу отсюда не уходит, поэтому и
    // обещать «найдено всё» нельзя: сколько строк пришло, столько и ищем.
    const withFind = options.length > ASK_CHOICE_FIND_FROM;
    bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_act"><div class="modal-title" id="_act">' + esc(title || 'Выберите') + '</div>'
      + (withFind
         ? '<input class="input-l" id="_acq" type="search" autocomplete="off"'
           + ' placeholder="Поиск среди ' + options.length + '"'
           + ' aria-label="Поиск по списку" style="margin-top:8px">'
           + '<div id="_acn" class="hint" role="status" hidden>Ничего не подошло</div>'
         : '')
      + '<div style="max-height:52vh;overflow-y:auto;margin-top:8px">' + rows + '</div>'
      + '<button class="btn btn-d" id="_acc" style="width:100%;margin-top:8px">Отмена</button></div>';
    document.body.appendChild(bg);
    let completed = false;
    const done = v => {
      if (completed) return;
      completed = true;
      bg.remove(); res(v);
    };
    if (lifecycle?.dismissOnNavigation) {
      bg.setAttribute('data-dismiss-choice-on-back','');
      bg.dismissChoiceOnNavigation = () => done(null);
      lifecycle.captureDismiss?.(bg.dismissChoiceOnNavigation);
    }
    bg.querySelectorAll('._acr').forEach(b => {
      b.onclick = () => done(options[Number(b.dataset.i)].value);
    });
    const find = bg.querySelector('#_acq');
    if (find) {
      // Поле НЕ получает фокус само: на телефоне это выкинуло бы клавиатуру
      // поверх списка, который человек открыл, чтобы посмотреть.
      const none = bg.querySelector('#_acn');
      const hay = options.map(o => ((o.label || String(o.value)) + ' ' + (o.sub || '')).toLowerCase());
      find.addEventListener('input', () => {
        const q = find.value.trim().toLowerCase();
        let shown = 0;
        bg.querySelectorAll('._acr').forEach(b => {
          const ok = !q || hay[Number(b.dataset.i)].includes(q);
          b.hidden = !ok;
          if (ok) shown++;
        });
        if (none) none.hidden = shown > 0;
      });
    }
    const cancel=bg.querySelector('#_acc');
    cancel.onclick=()=>done(null);
    cancel.focus();
    bg.onkeydown=e=>{if(e.key==='Escape')done(null);};
    bg.onclick = e => { if (e.target === bg) done(null); };
  });
}

async function addCatalogResourceToProject(type, id, label, editorActive, trigger) {
  const visit = editorActive ? STACK_REV : null;
  const active = () => !editorActive || visit === STACK_REV && editorActive();
  if (!active()) return;
  // Unscoped channel and bot cards still use the default API options.
  const opts = editorActive ? {editorScope:_editorAuth(),editorActive:active} : undefined;
  let dismiss;
  try {
    const data = await api('/api/miniapp/networks', opts);
    if (!active()) return;
    const projects = data.networks || [];
    if (!projects.length) { toast('Сначала создайте проект'); return; }
    const projectId = await askChoice('Добавить ресурс в проект', projects.map(project => ({
      value: project.id, label: project.name, sub: '#' + project.id,
    })), opts && {
      dismissOnNavigation:true,
      captureDismiss: cancel => {
        dismiss = cancel;
        trigger.projectPickerDismiss?.();
        trigger.projectPickerDismiss = cancel;
      },
    });
    if (projectId == null || !active()) return;
    const project = projects.find(item => item.id === projectId);
    if (!project) return;
    const result = await api('/api/miniapp/networks/' + project.id + '/nodes', {
      ...opts, ...(opts && {noAuthReplay:true}),
      method: 'POST', body: JSON.stringify({type, object_id: id, label: Array.from(label).slice(0, 200).join('')}),
    });
    if (active()) toast(result.already_linked ? 'Ресурс уже в проекте' : 'Ресурс добавлен в проект');
  } catch (error) {
    if (active()) toast(errRu(error, 'Не удалось добавить ресурс в проект'));
  } finally {
    if (dismiss && trigger.projectPickerDismiss === dismiss) delete trigger.projectPickerDismiss;
  }
}

function showModal(id) {
  const el=document.getElementById(id);
  if(el) el.classList.add('show');
}

// ── Settings ────────────────────────────────────────────────────
function _loadLocalSettings() {
  try { return JSON.parse(localStorage.getItem(_SETTINGS_KEY)||'{}'); } catch { return {}; }
}

function _saveLocalSettings(s) {
  localStorage.setItem(_SETTINGS_KEY, JSON.stringify(s));
}

// 🪞 Бот-зеркало: запасной вход в панель через собственный бот владельца.
async function loadMirror() {
  const box = document.getElementById('mirrorStatus');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap" style="padding:8px"><div class="spin"></div></div>';
  let d;
  try { d = await api('/api/miniapp/mirror'); }
  catch (e) { box.innerHTML = errHtml(errRu(e,'Не удалось загрузить'), 'loadMirror()'); return; }
  if (!d.mini_app_ready) {
    box.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint)">Панель-мини-апп не настроена на сервере — зеркало открывать нечему. Обратитесь к администратору.</div>';
    return;
  }
  const m = d.mirror;
  if (m && m.username) {
    box.innerHTML =
      `<div style="display:flex;align-items:center;gap:10px;padding:8px 0">
         <div class="ava ava-green" style="flex:0 0 auto">🪞</div>
         <div style="flex:1 1 auto;min-width:0">
           <div style="font-weight:600">Зеркало подключено</div>
           <div style="font-size:var(--fs-md)"><a href="https://t.me/${esc(m.username)}" onclick="openTgLink('https://t.me/${escJs(m.username)}');return false" style="color:var(--accent)">@${esc(m.username)} ↗</a></div>
           <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">Полная копия: пишите этому боту команды (/start и др.) или откройте панель кнопкой меню «🚀». Работает, даже если основной бот недоступен. Отвечать начинает в течение минуты после подключения.</div>
         </div>
       </div>
       <button class="btn btn-d" onclick="mirrorDisconnect()" style="width:100%;margin-top:8px;font-size:var(--fs-md);padding:9px">🗑 Отключить зеркало</button>`;
  } else {
    box.innerHTML =
      `<input type="text" id="mirrorToken" placeholder="123456:AA... — токен из @BotFather" autocomplete="off"
         style="width:100%;padding:10px 12px;margin-bottom:8px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-md)">
       <button class="btn btn-p" onclick="mirrorConnect(this)" style="width:100%;font-size:var(--fs-base);padding:11px">🪞 Подключить моего бота</button>
       <div id="mirrorErr" style="color:var(--red);font-size:var(--fs-md);margin-top:6px"></div>`;
  }
}

async function mirrorConnect(btn) {
  const inp = document.getElementById('mirrorToken');
  const errEl = document.getElementById('mirrorErr');
  if (errEl) errEl.textContent = '';
  const token = (inp && inp.value || '').trim();
  if (!token) { if (errEl) errEl.textContent = 'Вставьте токен бота из @BotFather'; return; }
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Подключаю…'; }
  try {
    const d = await api('/api/miniapp/mirror', {method:'POST', body:JSON.stringify({token})});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('🪞 Зеркало подключено' + (d && d.username ? ' · @'+d.username : ''));
    if (d && d.menu_ok === false) toast('⚠️ Бот сохранён, но кнопку меню выставить не вышло — повторите подключение');
    loadMirror();
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '🪞 Подключить моего бота'; }
    if (errEl) errEl.textContent = errRu(e, 'Не удалось подключить зеркало');
  }
}

async function mirrorDisconnect() {
  if (!await askConfirm('Отключить бот-зеркало?\n\nЕго кнопка меню перестанет открывать панель. Токен будет забыт. Подписчики и настройки самого бота в Telegram не трогаются.')) return;
  try {
    await api('/api/miniapp/mirror', {method:'DELETE'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('🗑 Зеркало отключено');
    loadMirror();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось отключить'));
  }
}

// Переключатель темы. Рисуем из кода, а не разметкой: подпись выбранного
// пункта должна совпадать с тем, что реально применено, а применяет тему
// бутстрап в начале документа (он же знает про «авто»).
function renderThemeRow() {
  const box = document.getElementById('set-theme');
  if (!box || typeof UI === 'undefined' || !UI.segmented) return;
  const mode = (typeof window.__themeMode === 'function') ? window.__themeMode() : 'auto';
  box.innerHTML = UI.segmented(
    [{ value: 'auto', label: 'Авто' }, { value: 'light', label: '☀️ Светлая' },
     { value: 'dark', label: '🌙 Тёмная' }, { value: 'eva', label: '⚠️ Ева' }],
    mode, 'setAppTheme');
}

// Кнопка «очистить память» спрашивает ДО, а не после: шаг необратим, и
// названо в вопросе ровно то, что исчезнет.
async function forgetLocalData() {
  if (!await askConfirm('Забыть закреплённые и недавние разделы, историю поиска, ' +
                        '«продолжить», кэш списков и выбор темы на этом устройстве? ' +
                        'Данные в облаке останутся.')) return;
  const n = (typeof uxForgetLocal === 'function') ? uxForgetLocal() : 0;
  if (typeof window.__setTheme === 'function') window.__setTheme('auto');
  renderThemeRow();
  try { uxPinnedHome(); uxResumeHome(); } catch(_) {}
  const body = document.getElementById('navBody');
  if (body) { body.dataset.built = ''; try { buildDrawer(); } catch(_) {} }
  toast(n ? '🧹 Забыто записей: ' + n : '🧹 Забывать было нечего');
}

function setAppTheme(mode) {
  if (typeof window.__setTheme === 'function') window.__setTheme(mode);
  renderThemeRow();
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_) {}
}

async function openSettings() {
  push('s-settings');
  const uid = window._tgUid || (tg.initDataUnsafe?.user?.id);
  if (uid) txt('set-uid-val', String(uid));
  const s = _loadLocalSettings();
  const setChk = (id, val, def=false) => {
    const el = document.getElementById(id);
    if (el) el.checked = (val !== undefined ? val : def);
  };
  setChk('set-notif-ops', s.notif_ops, true);
  setChk('set-notif-error', s.notif_error, true);
  setChk('set-notif-newuser', s.notif_new_user, true);
  setChk('set-notif-position', s.notif_position, true);
  setChk('set-notif-flood', s.notif_flood, true);
  setChk('set-notif-deploy', s.notif_deploy, true);
  const ppEl = document.getElementById('set-proxy-policy');
  if (ppEl) ppEl.value = s.proxy_policy || 'allow_direct';
  txt('set-save-msg','');
  txt('set-err','');
  try { loadHomeScreenStatus(); } catch(_) {}
  try { renderFullscreenRow(); } catch(_) {}
  try { loadMirror(); } catch(_) {}
  try { renderFormMemoryStatus(); } catch(_) {}
  try { renderThemeRow(); } catch(_) {}
  try { loadAiAdmin(); } catch(_) {}
  try { loadAiAutopilot(); } catch(_) {}
  try { ntEntryRow(); } catch(_) {}
  document.getElementById('m-settings-val').textContent = '⚙️';
  try {
    // Источник правды — бэкенд (notification_settings + get_proxy_policy). Раньше
    // тумблеры уведомлений показывали ЛОКАЛЬНЫЙ кэш, поэтому изменение через бота
    // не отражалось в мини-аппе — тумблер «врал». Теперь все тумблеры и политика
    // прокси берутся из ответа сервера.
    const backend = await api('/api/miniapp/settings');
    if (backend) {
      setChk('set-notif-ops', backend.notif_ops, true);
      setChk('set-notif-error', backend.notif_error, true);
      setChk('set-notif-newuser', backend.notif_new_user, true);
      setChk('set-notif-position', backend.notif_position, true);
      setChk('set-notif-flood', backend.notif_flood, true);
      setChk('set-notif-deploy', backend.notif_deploy, true);
      setChk('set-notif-leads', backend.notif_leads, true);
      setChk('set-notif-reports', backend.notif_reports, true);
      setChk('set-notif-advice', backend.notif_advice, true);
      setChk('set-digest-only', backend.digest_only, false);
      setChk('set-quiet', backend.quiet_enabled, false);
      const qw = document.getElementById('set-quiet-window');
      const qv = (backend.quiet_start ?? 23) + '-' + (backend.quiet_end ?? 8);
      if (qw && [...qw.options].some(o => o.value === qv)) qw.value = qv;
      if (backend.quiet_held) txt('set-quiet-hint', 'Сейчас в сводке ждут: ' + num(backend.quiet_held) + '. Ограничения и флуд аккаунтов приходят сразу.');
      if (ppEl && backend.proxy_policy) ppEl.value = backend.proxy_policy;
      setChk('set-proxy-autofailover', backend.proxy_auto_failover, false);
      _fillTzSelect(backend.tz);
    }
  } catch(e) {
    // Молчать здесь нельзя, и дело не только в выходе из ошибки. Выше
    // написано, почему источник правды — сервер: локальный кэш ВРАЛ, когда
    // настройки меняли через бота. Молчаливый откат к кэшу возвращает ровно
    // ту беду, от которой этот запрос и завели, — а экран при этом выглядит
    // как рабочий. Нашлось обходом на пятисотках: «СБОЙ СКРЫТ s-settings».
    //
    // Сохранять то, чего не видели, тем более нельзя: кнопка «Сохранить»
    // отправила бы кэш и значения по умолчанию поверх настроек, которых
    // владелец не видел. Тот же замок уже стоит на заметке о боте
    // (`_botNoteLoad`: `state.ready`) и на выборе валюты ниже.
    _fillTzSelect(null);
    const box = document.getElementById('set-err');
    if (box) {
      box.innerHTML = esc(errRu(e, 'Настройки не загрузились'))
        + ' <span style="color:var(--accent);cursor:pointer;text-decoration:underline" '
        + 'onclick="openSettings()">↺ Повторить</span>';
    }
    const scr = document.getElementById('s-settings');
    if (scr) scr.dataset.settingsLoaded = '';
  }
  const _scrOk = document.getElementById('s-settings');
  if (_scrOk && !document.getElementById('set-err').textContent) {
    _scrOk.dataset.settingsLoaded = '1';
  }
  try {
    const m = await api('/api/miniapp/money_settings');
    const cs = document.getElementById('set-currency');
    if (cs && m && Array.isArray(m.choices)) {
      cs.textContent = '';
      m.choices.forEach(c => cs.appendChild(new Option(c, c, false, c === m.currency)));
      cs.dataset.loaded = m.currency || '';
    }
  } catch(e) {
    // Валюта не загрузилась — список не выдаёт пустоту за выбор.
    const cs = document.getElementById('set-currency');
    if (cs && !cs.dataset.loaded) cs.innerHTML = '<option value="">Не загрузилось — откройте настройки заново</option>';
    console.warn('money_settings', e);
  }
}

function _fillTzSelect(cur) {
  const el = document.getElementById('set-tz');
  if (!el) return;
  let dev = '';
  try { dev = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch(_) {}
  const list = SET_TZ_LIST.slice();
  [cur, dev].forEach(z => { if (z && !list.includes(z)) list.unshift(z); });
  const pick = cur || dev || 'Europe/Moscow';
  el.textContent = '';
  list.forEach(z => {
    const label = z.replace('_', ' ') + (z === dev ? ' (как на устройстве)' : '');
    el.appendChild(new Option(label, z, false, z === pick));
  });
}

async function exportMyData() {
  try {
    const {downloadOwnerArchive} = await import(new URL('owner_archive.js', document.baseURI));
    if (STACK.at(-1) === 's-settings') downloadOwnerArchive('/api/miniapp/my_data/export');
  } catch (_) { toast('Не загрузилась выгрузка. Повторите.'); }
}

async function deleteMyData() {
  const word = 'ПОДТВЕРЖДАЮ';
  // Два шага, как у лидеров: сначала вопрос, потом слово. Слово защищает от
  // промаха пальцем по полю, вопрос — от промаха по самой кнопке.
  if (!await askConfirm('Удалить ВСЕ ваши данные: аккаунты, ботов, контакты, рассылки, ключи API? Вернуть их будет нельзя.')) return;
  const typed = await askPrompt('Удалить все ваши данные? Вернуть их будет нельзя. Чтобы удалить, введите слово ' + word, {placeholder: word});
  if (typed == null) return;
  if (String(typed).trim() !== word) { toast('Слово не совпало — ничего не удалено'); return; }
  try {
    const r = await api('/api/miniapp/my_data/delete', {method:'POST', body: JSON.stringify({confirm: word})});
    toast('✅ Удалено записей: ' + num(r.deleted_rows || 0));
  } catch(e) { toast('⚠️ ' + errRu(e, 'Удалить не получилось, ничего не изменено')); }
}

async function saveSettings() {
  // Настройки не пришли — сохранять нечего и опасно: на экране кэш и значения
  // по умолчанию, а на сервере настоящие настройки, которых владелец не видел.
  const _scr = document.getElementById('s-settings');
  if (_scr && _scr.dataset.settingsLoaded !== '1') {
    const box = document.getElementById('set-err');
    if (box) {
      box.innerHTML = 'Настройки ещё не загрузились — сохранение затёрло бы те,'
        + ' что на сервере. <span style="color:var(--accent);cursor:pointer;'
        + 'text-decoration:underline" onclick="openSettings()">↺ Повторить</span>';
    }
    return;
  }
  const s = {
    notif_ops: document.getElementById('set-notif-ops')?.checked ?? true,
    notif_error: document.getElementById('set-notif-error')?.checked ?? true,
    notif_new_user: document.getElementById('set-notif-newuser')?.checked ?? true,
    notif_position: document.getElementById('set-notif-position')?.checked ?? true,
    notif_flood: document.getElementById('set-notif-flood')?.checked ?? true,
    notif_deploy: document.getElementById('set-notif-deploy')?.checked ?? true,
    notif_leads: document.getElementById('set-notif-leads')?.checked ?? true,
    notif_reports: document.getElementById('set-notif-reports')?.checked ?? true,
    notif_advice: document.getElementById('set-notif-advice')?.checked ?? true,
    digest_only: !!document.getElementById('set-digest-only')?.checked,
    proxy_policy: document.getElementById('set-proxy-policy')?.value || 'allow_direct',
    proxy_auto_failover: !!document.getElementById('set-proxy-autofailover')?.checked,
  };
  _saveLocalSettings(s);
  // Тихие часы считаются по местному времени — пояс берём у браузера.
  const _qw = (document.getElementById('set-quiet-window')?.value || '23-8').split('-');
  s.quiet_enabled = !!document.getElementById('set-quiet')?.checked;
  s.quiet_start = Number(_qw[0]); s.quiet_end = Number(_qw[1]);
  // Пояс — из выбора человека; по умолчанию там стоит пояс устройства.
  s.tz = document.getElementById('set-tz')?.value || null;
  if (!s.tz) { try { s.tz = Intl.DateTimeFormat().resolvedOptions().timeZone || null; } catch(_) { s.tz = null; } }
  try {
    await api('/api/miniapp/settings', {method:'POST', body: JSON.stringify(s)});
    const cs = document.getElementById('set-currency');
    if (cs && cs.value && cs.value !== cs.dataset.loaded) {
      await api('/api/miniapp/money_settings', {method:'POST', body: JSON.stringify({currency: cs.value})});
      cs.dataset.loaded = cs.value;
    }
  } catch(e) {
    // Тумблеры уведомлений и тихие часы живут только на сервере: «сохранено»
    // при отказе было бы неправдой.
    toast('⚠️ ' + errRu(e, 'Настройки не сохранились'));
    return;
  }
  const msgEl = document.getElementById('set-save-msg');
  if (msgEl) { msgEl.style.display='block'; msgEl.textContent='✅ Настройки сохранены'; setTimeout(()=>msgEl.style.display='none', 2500); }
}

// ── Billing ─────────────────────────────────────────────────────
// Что даёт тариф — ТОЛЬКО с сервера, из тех же значений, по которым гейтится
// доступ. Написанный здесь руками список успел разойтись с ними: бесплатному
// обещали «50 аккаунтов» при фактическом нуле и «базовые рассылки», которые на
// деле платные, а платному — «500 аккаунтов» вместо безлимита. Человек читал
// экран, платил и получал не то.
function _planLines(plan) {
  const m = (window._planMatrix || []).find(p => p.plan === plan);
  if (!m) return null;
  const lines = (m.limits || [])
    .filter(l => Number(l.value) !== 0)
    .map(l => `✅ ${l.label}: ${l.display}`);
  (m.features || []).forEach(f => lines.push((f.included ? '✅ ' : '❌ ') + f.label));
  return lines;
}

function pickTier(key) {
  window._tier = key;
  rebuildPlanPrices();
  renderBillingPlans();
}

// Остаток бесплатных операций месяца. Владелец видел квоту только как отказ
// «бесплатные N операций исчерпаны» — уже после тапа по работе. Узел строится
// из JS: страница первого открытия не растёт. Нет числа с сервера — нет и
// строки: выдуманный остаток хуже молчания.
function _billingQuota(sub) {
  const host = document.getElementById('billingExpires');
  if (!host || !host.parentNode) return;
  let box = document.getElementById('billingQuota');
  if (!box) {
    box = document.createElement('div');
    box.id = 'billingQuota';
    box.className = 'field-note';
    box.style.marginTop = '4px';
    host.parentNode.insertBefore(box, host.nextSibling);
  }
  const words = sub && sub.free_ops_words;
  box.textContent = words ? ('Квота: ' + words) : '';
  box.style.color = (sub && Number(sub.free_ops_left) === 0)
    ? 'var(--red)' : 'var(--hint)';
}

async function openBilling() {
  push('s-billing');
  txt('billingHistory','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const sub = await api('/api/miniapp/subscription');
    const plan = sub.plan || 'free';
    const nameMap = {free:'Бесплатный', paid:'Платный'};
    txt('billingPlanName', nameMap[plan] || plan);
    const badge = document.getElementById('billingPlanBadge');
    if (badge) {
      if (plan==='paid') {
        // Название КУПЛЕННОГО тарифа (Старт/Про/Бизнес). Раньше любому
        // платному здесь стояло «ПРО» — и подписчику «Старт» тоже.
        badge.textContent = sub.tier_name ? String(sub.tier_name).toUpperCase() : 'ПОДПИСКА';
        badge.style.cssText='background:var(--bg-violet-16);border:1px solid rgba(167,139,250,.5);border-radius:20px;padding:3px 10px;font-size:var(--fs-xs);font-weight:600';
      } else {
        // Значок повторял бы название тарифа слово в слово. Прячем целиком:
        // пустой значок оставлял рядом с названием серую таблетку ни о чём.
        badge.textContent='';
        badge.style.cssText='display:none';
      }
    }
    const expEl = document.getElementById('billingExpires');
    if (expEl) {
      if (sub.expires_at && sub.is_active) {
        const d = new Date(sub.expires_at);
        expEl.textContent = `Действует до: ${d.toLocaleDateString('ru-RU')}`;
        expEl.style.color = 'var(--green)';
      } else if (plan==='paid') {
        expEl.textContent = 'Истёк';
        expEl.style.color = 'var(--red)';
      } else {
        expEl.textContent = 'Бессрочно';
        expEl.style.color = 'var(--hint)';
      }
    }
    document.getElementById('m-billing-val').textContent = nameMap[plan]||plan;
    _billingQuota(sub);
    let feats = _planLines(plan);
    // Лимит аккаунтов — свойство тарифа, а не уровня доступа: у «paid» в
    // матрице стоит ∞, а у тарифа «Старт» — 10. Показываем лимит своего тарифа.
    if (feats && sub.tier) {
      const capTxt = (sub.account_cap == null) ? '∞' : ('до ' + num(sub.account_cap));
      feats = feats.map(f => /Telegram-аккаунт/i.test(f) ? ('✅ Telegram-аккаунтов: ' + capTxt) : f);
      window._tier = sub.tier;   // продление — того же тарифа по умолчанию
    }
    if (!feats) {
      // Матрица не доехала (сеть). Выдумывать состав тарифа нельзя — про него
      // принимают решение о покупке.
      txt('billingFeaturesList', `<div class="card" style="padding:12px 16px;font-size:var(--fs-md);color:var(--hint)">
        Состав тарифа не загрузился.
        <button class="btn btn-s" style="margin-top:8px" onclick="openBilling()">↺ Повторить</button></div>`);
    } else {
      txt('billingFeaturesList', `<div class="card" style="padding:12px 16px">${feats.map(f=>`<div style="padding:5px 0;font-size:var(--fs-md);${f.startsWith('❌')?'color:var(--hint)':'color:var(--text)'}">${esc(f)}</div>`).join('')}</div>`);
    }
    renderBillingPlans();
  } catch(e) {
    // Раньше здесь стояло txt('billingPlanName','Бесплатный'): запрос упал, а
    // экран уверенно называл тариф бесплатным. Человек, который платит, видел
    // «Бесплатный» и список тарифов с предложением купить то, что у него уже
    // есть. Тем же правилом чуть выше объяснён состав тарифа: выдумывать то,
    // по чему принимают решение о покупке, нельзя. Честный ответ — «не знаем».
    txt('billingPlanName','Тариф не загрузился');
    txt('billingExpires', esc(errRu(e,'Нет связи с сервером')));
    const bb = document.getElementById('billingPlanBadge');
    if (bb) bb.style.display = 'none';
    txt('billingFeaturesList', `<div class="card" style="padding:12px 16px;font-size:var(--fs-md);color:var(--hint)">
      Не удалось узнать ваш тариф.
      <button class="btn btn-s" style="margin-top:8px" onclick="openBilling()">↺ Повторить</button></div>`);
  }
  await _billingHistory();
}

function renderBillingPlans() {
    const chips = _tierList().map(t => `
      <div class="card" style="flex:1;padding:10px 8px;min-height:auto;cursor:pointer;text-align:center;${t.key===window._tier?'border:1px solid rgba(167,139,250,.8);background:var(--bg-violet-16)':''}" onclick="pickTier('${escJs(t.key)}')">
        <div style="font-weight:700;font-size:var(--fs-base)">${esc(t.name)}</div>
        <div style="font-size:var(--fs-md);color:var(--accent)">$${esc(String(t.price))}/мес</div>
        <div style="font-size:var(--fs-xs);color:var(--hint)">${esc(t.accounts)}</div>
      </div>`).join('');
    const head = chips ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin:0 2px 6px">Возможности у тарифов одинаковые — различается размер флота.</div>
      <div style="display:flex;gap:6px;margin-bottom:10px">${chips}</div>` : '';
    txt('billingPlansList', head + _PLAN_PRICES.map(p=>`
      <div class="card" style="padding:14px 16px;margin-bottom:8px;min-height:auto;cursor:pointer;${p.popular?'border:1px solid rgba(167,139,250,.5)':''}" onclick="initPayment('${escJs(p.key)}','${escJs(p.label)}','${escJs(p.price)}')">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <div>
            <div style="font-weight:600;font-size:var(--fs-lg)">${p.label} ${p.popular?'<span style="background:rgba(167,139,250,.3);border-radius:10px;padding:2px 7px;font-size:var(--fs-xs)">Популярный</span>':''}</div>
            ${p.save?`<div style="font-size:var(--fs-sm);color:var(--green)">Экономия ${p.save}</div>`:''}
          </div>
          <div style="font-size:20px;font-weight:700;color:var(--accent)">${p.price}</div>
        </div>
      </div>
    `).join(''));
}

async function _billingHistory(more) {
  // История оплат листается. Раньше экран брал первые двадцать строк и
  // показывал их как всю историю: владелец, сверяющий списания с продлениями,
  // не мог дойти до двадцать первой оплаты вообще.
  if (!more) { PAY_ROWS = []; PAY_PAGE = null; }
  try {
    const d = await api('/api/miniapp/payments?limit=20&offset=' + PAY_ROWS.length);
    PAY_ROWS = PAY_ROWS.concat(d.items || []);
    PAY_PAGE = d.page || null;
    _billingHistoryRender();
  } catch(e) {
    if (PAY_ROWS.length) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить')); return; }
    txt('billingHistory', empty('⚠️','Ошибка загрузки истории',errRu(e),{label:'↺ Повторить',fn:'openBilling()'}));
  }
}

function _billingHistoryRender() {
  if (!PAY_ROWS.length) {
    txt('billingHistory', empty('💳','Платежей нет','История оплат появится здесь'));
    return;
  }
  const PLANS = {paid:'Подписка',starter:'Подписка',pro:'Подписка',enterprise:'Подписка',
                 strike:'Массовые жалобы',host_server:'Аренда сервера'};
  const ST = {confirmed:'✓ Оплачен',pending:'⏳ Ждёт оплаты',confirming:'⏳ Подтверждается',
              expired:'Истёк',failed:'Ошибка'};
  txt('billingHistory', PAY_ROWS.map(p => `
        <div class="row">
          <div class="row-ico" style="background:rgba(52,211,153,.12)">💳</div>
          <div class="row-body">
            <div class="row-name">${esc(PLANS[p.plan]||p.plan||'—')}${Number(p.period_months)>0?' · '+esc(p.period_months)+' мес.':''}</div>
            <div class="row-val">${esc(p.currency||'—')} · $${esc(p.amount_usd||0)}</div>
            <div class="row-val" style="color:var(--hint)">${esc(ago(p.created_at))}</div>
          </div>
          <div class="row-right"><span class="badge ${p.status==='confirmed'?'b-gr':'b-gy'}">${esc(ST[p.status]||'—')}</span></div>
        </div>
      `).join('')
    + UI.more({shown: PAY_ROWS.length, total: PAY_PAGE ? PAY_PAGE.total : null,
               maybeMore: !!(PAY_PAGE && PAY_PAGE.has_more), fn: 'billingHistoryMore',
               allLabel: 'Показаны все платежи'}));
}

function billingHistoryMore() { _billingHistory(true); }

function initPayment(planKey, label, price) {
  // Имя бота — только из конфигурации сервера. Раньше при неизвестном имени
  // открывался @infragram_bot — чужой бот, которому человек понёс бы деньги.
  const botUsername = (window._botUsername || '').replace(/^@/, '');
  if (tg && tg.openTelegramLink && botUsername) {
    tg.openTelegramLink(`https://t.me/${botUsername}?start=pay_${planKey}`);
  } else {
    toast(`❗ Для оплаты перейдите в бот и выберите тариф «${label}» (${price})`);
  }
}

// ── Admin Panel ─────────────────────────────────────────────────
// Воронка онбординга (services/onboarding.activation_report): сколько начали
// за 30 дней, какая доля закрыла каждый шаг, медиана времени до первого
// результата. Без этого блока «мерить время до первого результата» из плана
// было обещанием: момент записывался, но нигде не считался.
function _admOnboardingHtml(o) {
  if (!o) return '<div class="hint" style="margin:12px 16px">Воронка онбординга не загрузилась.</div>';
  let h = '<div class="sec" style="margin-top:14px">📈 Онбординг за ' + num(o.days) + ' дней</div>';
  if (!o.started) return h + '<div class="hint" style="margin:0 16px 12px">Никто ещё не открывал чеклист в этом окне.</div>';
  const pct = (a, b) => b ? Math.round(100 * a / b) + '%' : '—';
  const dur = sec => sec == null ? '—' : sec < 3600 ? Math.max(1, Math.round(sec / 60)) + ' мин'
    : sec < 86400 ? Math.floor(sec / 3600) + ' ч ' + Math.round(sec % 3600 / 60) + ' мин'
    : Math.floor(sec / 86400) + ' дн ' + Math.round(sec % 86400 / 3600) + ' ч';
  h += '<div class="lst">' +
    '<div class="row"><div class="row-body"><div class="row-name">Начали</div></div><div class="row-val">' + num(o.started) + '</div></div>' +
    '<div class="row"><div class="row-body"><div class="row-name">Дошли до первого результата</div></div><div class="row-val">' + num(o.activated) + ' · ' + pct(o.activated, o.started) + '</div></div>' +
    '<div class="row"><div class="row-body"><div class="row-name">Время до результата, медиана</div></div><div class="row-val">' + esc(dur(o.median_to_result_s)) + '</div></div>';
  (o.steps || []).forEach(st => {
    h += '<div class="row"><div class="row-body"><div class="row-name">' + esc(st.title) + '</div></div><div class="row-val">' + num(st.done) + ' · ' + pct(st.done, o.started) + '</div></div>';
  });
  h += '</div>';
  if ((o.goals || []).length) {
    h += '<div class="hint" style="margin:8px 16px 12px">Цели: ' + o.goals.map(g => esc(g.title) + ' — ' + num(g.started)).join(' · ') + '</div>';
  }
  return h;
}

async function openAdminStats() {
  push('s-admin-stats');
  txt('adm-stats-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const s = await api('/api/miniapp/admin/stats');
    // Плитка: с onclick — кликабельная (курсор + переход), без — просто показатель.
    const tile = (ico, lbl, val, act) =>
      `<div class="mgmt-tile"${act ? ` style="cursor:pointer" onclick="${act}"` : ''}>`
      + `<div class="mgmt-tile-ico">${ico}</div><div class="mgmt-tile-lbl">${lbl}`
      + `${act ? ' ›' : ''}</div><div class="mgmt-tile-val">${val}</div></div>`;
    let html = '<div class="mgmt-grid">';
    html += tile('👥', 'Юзеры', s.total_users||0, 'openAdminUsers()');
    html += tile('💳', 'Подписки', s.active_subs||0, 'openAdminUsers()');
    html += tile('🤖', 'Боты', s.total_bots||0, '');
    html += tile('📡', 'Каналы', s.total_channels||0, '');
    html += tile('📱', 'Аккаунты', s.total_accounts||0, '');
    html += tile('⚙️', 'Операции/день', s.ops_today||0, 'openAdminOps()');
    html += tile('⏳', 'В очереди', s.ops_pending||0, 'openAdminOps()');
    html += tile('🔄', 'Выполняется', s.ops_running||0, 'openAdminOps()');
    html += '</div>';
    html += _admOnboardingHtml(s.onboarding);
    html += _admDoorMovesHtml(s.door_moves);
    html += _admDiscoveryHtml(s.discovery_words);
    html += _admRarestHtml(s.feature_opens);
    html += '<div class="sec">🧠 Квота ИИ</div><div id="admLlmQuota"><div class="spin-wrap"><div class="spin"></div></div></div>';
    html += '<div class="sec">⚙️ Моторы платформы</div><div id="admProcs"><div class="spin-wrap"><div class="spin"></div></div></div>';
    html += '<div class="sec">🗄 Копия базы</div><div id="admBackup"><div class="spin-wrap"><div class="spin"></div></div></div>';
    html += '<div class="sec">📡 Радар Telegram</div><div id="admRadar"><div class="spin-wrap"><div class="spin"></div></div></div>';
    txt('adm-stats-body', html);
    // Своим запросом: он читает общую память лимитов (llm_cooldowns) и
    // поднимает её кэш принудительно, а сводка сервиса ходит по десятку
    // таблиц — складывать их в один ответ значит задерживать весь экран.
    loadAdminLlmQuota();
    loadAdminBackup();
    loadAdminProcesses();
    loadAdminRadar();
  } catch(e) { txt('adm-stats-body', errHtml(errRu(e), retryCall('openAdminStats'))); }
}

// Квота ИИ: сколько запросов ушло за сутки и что сейчас стоит на паузе.
//
// `services/llm_gate` держит общую память о лимитах провайдеров: ответ 429
// ставит модель (или весь провайдер на суточной квоте) на паузу до сброса,
// паузы переживают рестарт и видны всем процессам, а `llm_usage` считает
// запросы, успехи и упоры в лимит. У движка для экрана даже написаны две
// готовые двери — `usage_today()` с docstring «(для экрана)» и
// `active_pauses()`, — и их не звал НИКТО. То есть когда квота кончалась, ИИ
// замолкал молча: виртуальный администратор не писал посты, ИИ-менеджер не
// отвечал, а причину нельзя было узнать нигде, кроме логов.
async function loadAdminLlmQuota() {
  const box = document.getElementById('admLlmQuota');
  if (!box) return;
  let d;
  try {
    d = await api('/api/miniapp/admin/llm_quota');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Квота ИИ не прочиталась'), retryCall('loadAdminLlmQuota'));
    return;
  }
  const usage = listOf(d, 'usage'), pauses = listOf(d, 'pauses');
  const share = Number(d.limited_share || 0);
  // Пауза — это ОТВЕТ на вопрос «почему ИИ молчит», поэтому она стоит
  // первой и красится, а не прячется под таблицей расхода.
  let html = '';
  if (pauses.length) {
    html += '<div class="card" style="padding:12px;margin:0 16px 8px;border-left:3px solid var(--orange)">'
      + '<div style="font-weight:600;font-size:var(--fs-base)">⏸ Сейчас на паузе: ' + num(pauses.length) + '</div>'
      + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">Пока пауза держится, к этим моделям не идёт ни одного запроса.</div>'
      + pauses.slice(0, 12).map(p => '<div style="font-size:var(--fs-sm);margin-top:6px">'
          + '<span style="font-weight:600">' + esc(p.key || '') + '</span>'
          + (p.reason ? ' — ' + esc(p.reason) : '')
          + (p.until ? '<div style="color:var(--hint)">до ' + esc(String(p.until).slice(0, 16).replace('T', ' ')) + '</div>' : '')
          + '</div>').join('')
      + (pauses.length > 12 ? '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">и ещё ' + num(pauses.length - 12) + '</div>' : '')
      + '</div>';
  } else {
    html += '<div class="card" style="padding:12px;margin:0 16px 8px">'
      + '<div style="font-size:var(--fs-md)">✅ Пауз по лимитам нет — ИИ отвечает</div></div>';
  }
  if (!usage.length) {
    // Ноль запросов за сутки — это тоже ответ, и он не «всё хорошо»: значит
    // ИИ сегодня не звали вовсе (или учёт не пишется).
    html += '<div class="card" style="padding:12px;margin:0 16px 8px">'
      + '<div style="font-size:var(--fs-md);color:var(--hint)">За сегодня обращений к ИИ не было.</div></div>';
  } else {
    html += '<div class="card" style="padding:12px;margin:0 16px 8px">'
      + '<div style="font-size:var(--fs-md);font-weight:600">За сегодня: ' + num(d.calls_today || 0) + ' '
      + plural(d.calls_today || 0, 'запрос', 'запроса', 'запросов')
      + (d.limited_today ? ', из них в лимит ' + num(d.limited_today)
          + ' (' + Math.round(share * 100) + '%)' : '')
      + '</div>'
      + usage.map(u => '<div style="display:flex;justify-content:space-between;gap:8px;font-size:var(--fs-sm);margin-top:6px">'
          + '<div>' + esc(u.provider || '') + '</div>'
          + '<div style="color:var(--hint)">' + num(u.ok || 0) + ' ок'
          + (u.limited ? ' · <span style="color:var(--orange)">' + num(u.limited) + ' в лимит</span>' : '')
          + '</div></div>').join('')
      + '</div>';
  }
  box.innerHTML = html;
}

// Копия базы: три разных беды выглядели одинаково — никак.
//
// Единственным следом бэкапа была строка platform_settings, и читал её только
// сам планировщик. Выключенные бэкапы, включённые «в никуда» и давно не
// снимавшиеся выглядели на экране одинаково: пока ничего не видно, владелец
// считает, что копия есть. Снять бэкап отсюда нельзя намеренно — дамп всей
// базы уходит документом в чат, это не кнопка экрана.
async function loadAdminBackup() {
  const box = document.getElementById('admBackup');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/admin/backup');
    const bad = !d.enabled || !d.destination || d.overdue || d.age_hours === null;
    const row = (name, val) => '<div class="row"><div class="row-body">'
      + '<div class="row-name">' + name + '</div></div>'
      + '<div class="row-val">' + val + '</div></div>';
    box.innerHTML = '<div class="row"><div class="row-ico">' + (bad ? '⚠️' : '✅')
      + '</div><div class="row-body"><div class="row-name">' + esc(d.words || '')
      + '</div></div></div>'
      + row('Снимается раз в', num(d.interval_hours) + ' ч')
      + row('Шифрование архива', d.encrypted ? 'включено' : 'выключено')
      + row('Таблиц не попадает в копию', num(d.excluded_tables))
      + (d.mark_error
        ? '<div class="lst-more-note">Отметку о последнем бэкапе прочитать не '
          + 'удалось: ' + esc(d.mark_error) + '. Это не «копии нет» — мы не '
          + 'смогли посмотреть.</div>' : '')
      + '<div class="hint" style="margin-top:6px">Снять копию по требованию — '
      + 'командой /backup в боте: дамп всей базы уходит документом в чат, '
      + 'поэтому кнопки на экране у него нет.</div>';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e), 'loadAdminBackup()');
  }
}

// Моторы платформы: живые процессы по хартбитам.
//
// Хартбиты пишутся в process_heartbeats с самого начала, и читали их только
// сторожа внутри кода. Упавший и не поднявшийся мотор владелец замечал по
// тишине: операции переставали выполняться, а экран оставался прежним.
// Имя машины на экран не выносим — хватает pid и хвоста.
async function loadAdminProcesses() {
  const box = document.getElementById('admProcs');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/admin/processes');
    const mins = s => s < 90 ? num(s) + ' с назад'
      : (s < 5400 ? num(Math.round(s / 60)) + ' мин назад'
                  : num(Math.round(s / 3600)) + ' ч назад');
    let h = '<div class="row"><div class="row-ico">'
      + (d.alive_executors ? '✅' : '⚠️') + '</div><div class="row-body">'
      + '<div class="row-name">' + (d.alive_executors
        ? 'Живых процессов: ' + num(d.alive) + ', из них исполнителей: '
          + num(d.alive_executors)
        : 'Живых исполнителей нет — операции сейчас никто не выполняет')
      + '</div><div class="row-val">живым считается тот, кто бился в последние '
      + num(d.alive_window_s) + ' с</div></div></div>';
    if (!(d.rows || []).length) {
      h += '<div class="lst-more-note">За сутки не бился ни один процесс. Это не '
        + '«всё хорошо»: либо платформа не запущена, либо хартбиты не пишутся.</div>';
    }
    h += (d.rows || []).map(r => '<div class="row"><div class="row-ico">'
      + (r.alive ? '🟢' : '🔴') + '</div><div class="row-body">'
      + '<div class="row-name">' + esc(r.worker) + ' · ' + esc(r.role) + '</div>'
      + '<div class="row-val">' + (r.alive ? 'бился ' : 'молчит, последний раз ')
      + mins(r.age_s) + '</div></div></div>').join('');
    if (d.silent) {
      h += '<div class="lst-more-note">Молчащих процессов за сутки: ' + num(d.silent)
        + '. Это либо перезапуск, либо упавший мотор — красные строки выше.</div>';
    }
    if (d.alive_executors > 1 && !d.multi_allowed) {
      h += '<div class="lst-more-note">⚠️ Исполнителей больше одного, а '
        + 'мульти-режим не включён: они будут мешать друг другу лимитами.</div>';
    }
    box.innerHTML = h;
  } catch(e) {
    box.innerHTML = errHtml(errRu(e), 'loadAdminProcesses()');
  }
}

// Радар Telegram: сводки живут в своей таблице, и два исхода — «Telegram
// отказал» и «ответа не было» — не видел никто: кнопки уходят админам в бот
// одним сообщением на черновик, а сорвавшуюся публикацию не показывал ни один
// экран. GET /api/miniapp/admin/radar
async function loadAdminRadar() {
  const box = document.getElementById('admRadar');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/admin/radar');
    let h = '<div class="row"><div class="row-ico">'
      + (!d.enabled ? '⚪' : (d.needs_attention ? '⚠️' : '✅'))
      + '</div><div class="row-body"><div class="row-name">'
      + esc(d.words || '') + '</div>'
      + (d.enabled ? '<div class="row-val">сводка: '
          + (d.kind === '24h' ? 'за сутки' : 'за неделю') + ', в '
          + num(d.hour_msk) + ':00 МСК</div>' : '')
      + '</div></div>';
    if (d.pending) {
      h += '<div class="lst-more-note">Ждут решения админов: ' + num(d.pending)
        + '. Кнопки «Опубликовать / Перегенерировать / Отклонить» пришли в бот.</div>';
    }
    if (!(d.items || []).length) {
      h += '<div class="lst-more-note">Сводок ещё не было. Это не «радар '
        + 'работает молча»: пока он выключен или канал не задан, сводки не '
        + 'готовятся вовсе.</div>';
    }
    h += (d.items || []).map(r => '<div class="row"><div class="row-ico">'
      + (r.published ? '🟢' : (r.status === 'publish_failed'
          || r.status === 'publish_unknown' ? '🔴' : '⚪'))
      + '</div><div class="row-body"><div class="row-name">' + esc(r.period)
      + '</div><div class="row-val">' + esc(r.status_ru) + '</div>'
      + (r.error ? '<div class="row-val">' + esc(r.error) + '</div>' : '')
      + '</div></div>').join('');
    if (d.needs_attention) {
      h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
    }
    box.innerHTML = h;
  } catch(e) {
    box.innerHTML = errHtml(errRu(e), 'loadAdminRadar()');
  }
}

async function admOpsWindow(d) { ADM_OPS_DAYS = d; ADM_OPS_TYPE = ''; await openAdminOps(true); }

// Фильтр журнала — по уже загруженным строкам, без похода на сервер: повторное
// нажатие снимает его, и это видно по подписи.
//
// Строка зовёт себя НОМЕРОМ, а не значением: сырой `op_type` в разметку не
// попадает вовсе (его английский вид владельцу не показывают — это держит
// tests/test_miniapp_speaks_russian.py), а тип берётся из своего списка.
async function admOpsType(i) {
  const t = (typeof i === 'number') ? (ADM_OPS_TYPES[i] || '') : String(i || '');
  ADM_OPS_TYPE = (ADM_OPS_TYPE === t) ? '' : t;
  for (const el of document.querySelectorAll('#adm-ops-body .row.tap[data-opi]')) {
    el.classList.toggle('on', !!ADM_OPS_TYPE
      && ADM_OPS_TYPES[+el.getAttribute('data-opi')] === ADM_OPS_TYPE);
  }
  // Фильтр по типу теперь серверный: перезапрашиваем ленту, а не режем
  // загруженную страницу. Пока ответ не пришёл, показываем, что идёт работа,
  // — иначе непонятно, фильтр пустой или просто не нажалось.
  ADM_OPS_FEED = []; ADM_OPS_FEED_TOTAL = null;
  txt('adm-ops-feed', '<div class="spin-wrap" role="status"><div class="spin"></div></div>');
  try {
    const d = await api(_admOpsFeedQuery(0));
    ADM_OPS_FEED = d.audit || [];
    ADM_OPS_FEED_TOTAL = d.total != null ? d.total : ADM_OPS_FEED.length;
    admOpsFeed();
  } catch (e) {
    txt('adm-ops-feed', errHtml(errRu(e, 'Не удалось загрузить журнал'),
                                retryCall('admOpsType', ADM_OPS_TYPE)));
  }
}

function _admOpsWinRu() {
  return ADM_OPS_DAYS === 1 ? 'за сутки' : 'за ' + ADM_OPS_DAYS + ' дней';
}

function admOpsFeed() {
  const rows = ADM_OPS_FEED;
  const total = ADM_OPS_FEED_TOTAL == null ? rows.length : ADM_OPS_FEED_TOTAL;
  const shown = rows.length === total ? num(total) : num(rows.length) + ' из ' + num(total);
  const head = ADM_OPS_TYPE
    ? `<div class="sec" style="margin-top:12px">Цели ${esc(_admOpsWinRu())} · только ${esc(opRu(ADM_OPS_TYPE))} (${shown})
         <span class="chip" onclick="admOpsType(-1)" role="button" tabindex="0" style="margin-left:8px">× Сбросить</span></div>`
    : `<div class="sec" style="margin-top:12px">Цели ${esc(_admOpsWinRu())} (${shown})</div>`;
  const body = rows.length ? '<div class="lst">' + rows.map(f => `<div class="row"><div class="row-body">
        <div class="row-name">${esc(f.label || opRu(f.op_type))} · #${f.op_id} · владелец ${esc(String(f.owner_id))}</div>
        <div class="row-val" style="white-space:normal">${esc(f.target||'')} ${f.message?'— '+esc(String(f.message).slice(0,140)):''}
          <span class="badge ${String(f.status).toLowerCase()==='ok'?'b-gr':'b-rd'}">${esc(_opLogStRu(f.status))}</span></div>
      </div></div>`).join('') + '</div>'
    : empty('📋', ADM_OPS_TYPE ? 'Целей этого типа ' + _admOpsWinRu() + ' не было'
                                : 'Целей ' + _admOpsWinRu() + ' не было',
            ADM_OPS_TYPE ? 'Снимите фильтр, чтобы увидеть остальные'
                         : 'Переключите окно — за больший срок может быть видно');
  txt('adm-ops-feed', head + body
    + moreBtn(rows.length, total, 'admOpsFeedMore()'));
}

async function admOpsFeedMore() {
  try {
    const d = await api(_admOpsFeedQuery(ADM_OPS_FEED.length));
    ADM_OPS_FEED = ADM_OPS_FEED.concat(d.audit || []);
    ADM_OPS_FEED_TOTAL = d.total != null ? d.total : ADM_OPS_FEED.length;
    admOpsFeed();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить журнал')); }
}

function _admOpsFeedQuery(offset) {
  const p = new URLSearchParams();
  p.set('days', ADM_OPS_DAYS);
  if (ADM_OPS_TYPE) p.set('op_type', ADM_OPS_TYPE);
  p.set('limit', 100); p.set('offset', offset || 0);
  return '/api/miniapp/admin/audit?' + p.toString();
}

async function openAdminOps(keep) {
  if (!keep) { ADM_OPS_DAYS = 7; ADM_OPS_TYPE = ''; push('s-admin-ops'); }
  txt('adm-ops-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const [st, au] = await Promise.all([
      api('/api/miniapp/admin/ops/stats?days=' + ADM_OPS_DAYS),
      api(_admOpsFeedQuery(0)).catch(() => ({audit: [], total: null})),
    ]);
    const rows = st.stats || [];
    const win = ADM_OPS_WIN.map(([d, lbl]) => `<div class="seg-opt${d === ADM_OPS_DAYS ? ' on' : ''}"`
      + ` onclick="admOpsWindow(${d})" role="button" tabindex="0">${lbl}</div>`).join('');
    let html = `<div style="display:flex;gap:8px;align-items:center;padding:0 0 10px">
        <div class="seg" style="flex:1">${win}</div>
        <div class="chip" onclick="openAdminOps(true)" role="button" tabindex="0" title="Обновить">⟳</div>
      </div>`;
    html += `<div class="sec">По типам за ${ADM_OPS_DAYS === 1 ? 'сутки' : ADM_OPS_DAYS + ' дней'}</div>`;
    // Строка типа — действие: ведёт к целям этого типа в журнале ниже.
    ADM_OPS_TYPES = rows.map(r => r.op_type);
    html += rows.length ? '<div class="lst">' + rows.map((r, i) => `<div class="row tap" data-opi="${i}"
        onclick="admOpsType(${i})" role="button" tabindex="0"><div class="row-body">
        <div class="row-name">${esc(r.type_ru || opRu(r.op_type))}</div>
        <div class="row-val">Всего ${num(r.total)} · готово ${num(r.done)} · ошибок ${num(r.failed)}${r.fail_pct?` (${r.fail_pct}%)`:''}${r.avg_duration_s!=null?' · в среднем '+esc(_opDuration(r.avg_duration_s)):''}</div>
      </div>${r.fail_pct>=20?'<div class="row-right"><span class="badge b-rd">много ошибок</span></div>':''}</div>`).join('') + '</div>'
      : empty('⚙️', ADM_OPS_DAYS === 1 ? 'За сутки операций не было' : `За ${ADM_OPS_DAYS} дней операций не было`,
              'Переключите окно — за больший срок может быть видно');
    html += '<div id="adm-ops-feed"></div>';
    txt('adm-ops-body', html);
    ADM_OPS_FEED = au.audit || [];
    ADM_OPS_FEED_TOTAL = au.total != null ? au.total : ADM_OPS_FEED.length;
    admOpsFeed();
  } catch(e) { txt('adm-ops-body', errHtml(errRu(e), 'openAdminOps()')); }
}

async function openAdminActions(more = false) {
  if (!more) { ADM_ACT_ROWS = []; push('s-admin-actions'); txt('adm-actions-body', '<div class="spin-wrap"><div class="spin"></div></div>'); }
  try {
    const d = await api('/api/miniapp/admin/actions?limit=100&offset=' + ADM_ACT_ROWS.length);
    ADM_ACT_ROWS = ADM_ACT_ROWS.concat(d.actions || []);
    const who = (id, un) => un ? '@' + esc(un) : esc(String(id || '—'));
    const html = ADM_ACT_ROWS.length ? '<div class="lst">' + ADM_ACT_ROWS.map(a => `<div class="row"><div class="row-body">
        <div class="row-name">${esc(a.action_ru || a.action)}</div>
        <div class="row-val" style="white-space:normal">Кто: ${who(a.admin_id, a.admin_username)}${a.target_user_id?' · над: '+who(a.target_user_id, a.target_username):''} · ${a.created_at?dt(a.created_at):''}</div>
      </div></div>`).join('') + '</div>' + moreBtn(ADM_ACT_ROWS.length, d.total, 'openAdminActions(true)')
      : empty('📜', 'Действий админов ещё не было');
    txt('adm-actions-body', html);
  } catch(e) { txt('adm-actions-body', errHtml(errRu(e), 'openAdminActions()')); }
}

// ── Платежи платформы ───────────────────────────────────────────
async function openAdminPayments(more = false) {
  if (!more) { ADM_PAY_ROWS = []; if (!document.getElementById('s-admin-payments').classList.contains('show')) push('s-admin-payments');
    txt('adm-pay-body', '<div class="spin-wrap"><div class="spin"></div></div>'); }
  try {
    const d = await api('/api/miniapp/admin/payments?limit=50&offset=' + ADM_PAY_ROWS.length
      + (ADM_PAY_FILTER ? '&status=' + encodeURIComponent(ADM_PAY_FILTER) : ''));
    ADM_PAY_ROWS = ADM_PAY_ROWS.concat(d.payments || []);
    const rv = d.revenue || {}, bs = d.by_status || {};
    const usd = v => '$' + num(Math.round(Number(v) || 0));
    const chip = (k, lbl) => `<button class="btn ${ADM_PAY_FILTER===k?'btn-p':'btn-s'}" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admPayFilter('${k}')">${lbl}${k&&bs[k]!=null?' · '+num(bs[k]):''}</button>`;
    const who = p => p.username ? '@' + esc(p.username) : esc(p.first_name || String(p.user_id));
    const rows = ADM_PAY_ROWS.map(p => `<div class="row" role="button" tabindex="0" onclick="openAdminUserDetail(${Number(p.user_id)})"><div class="row-body">
        <div class="row-name">${who(p)} · ${esc(p.tier_name || p.tier || p.plan)}${p.period_months ? ' · ' + num(p.period_months) + ' мес' : ''}</div>
        <div class="row-val" style="white-space:normal">${usd(p.amount_usd)} · ${esc(String(p.amount_crypto))} ${esc(p.currency)} · ${esc(p.status_ru)} · ${p.created_at ? dt(p.created_at) : ''}</div>
      </div><span class="chev">›</span></div>`).join('');
    txt('adm-pay-body',
      `<div class="kpi-row" style="padding:6px 16px 10px">
         <div class="kpi-card"><div class="kpi-val">${usd(rv.usd_30d)}</div><div class="kpi-lbl">Выручка 30 дн</div></div>
         <div class="kpi-card"><div class="kpi-val">${usd(rv.usd_all)}</div><div class="kpi-lbl">За всё время</div></div>
         <div class="kpi-card"><div class="kpi-val">${num(rv.payers || 0)}</div><div class="kpi-lbl">Платили</div></div>
       </div>
       <div style="display:flex;gap:6px;flex-wrap:wrap;padding:0 16px 10px">${chip('', 'Все')}${Object.keys(ADM_PAY_ST).map(k => chip(k, ADM_PAY_ST[k])).join('')}</div>`
      + (ADM_PAY_ROWS.length ? '<div class="lst">' + rows + '</div>' + moreBtn(ADM_PAY_ROWS.length, d.total, 'openAdminPayments(true)')
        : (ADM_PAY_FILTER ? empty('🔍', 'В этом срезе платежей нет', 'Снимите срез, чтобы увидеть все', {label: 'Показать все', fn: "admPayFilter('')"})
                          : empty('💳', 'Платежей ещё не было'))));
  } catch(e) { txt('adm-pay-body', errHtml(errRu(e), 'openAdminPayments()')); }
}

function admPayFilter(st) { ADM_PAY_FILTER = st || ''; openAdminPayments(); }

// ── Отчёты об ошибках ───────────────────────────────────────────
async function openAdminReports(more = false) {
  if (!more) { ADM_REP_ROWS = []; if (!document.getElementById('s-admin-reports').classList.contains('show')) push('s-admin-reports');
    txt('adm-rep-body', '<div class="spin-wrap"><div class="spin"></div></div>'); }
  try {
    const d = await api('/api/miniapp/admin/reports?limit=50&offset=' + ADM_REP_ROWS.length
      + (ADM_REP_FILTER ? '&status=' + encodeURIComponent(ADM_REP_FILTER) : ''));
    ADM_REP_ROWS = ADM_REP_ROWS.concat(d.reports || []);
    const bs = d.by_status || {}, sts = d.statuses || {};
    const chip = (k, lbl) => `<button class="btn ${ADM_REP_FILTER===k?'btn-p':'btn-s'}" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admRepFilter('${k}')">${lbl}${k&&bs[k]!=null?' · '+num(bs[k]):''}</button>`;
    const who = r => r.username ? '@' + esc(r.username) : esc(r.first_name || String(r.user_id));
    const opts = cur => Object.keys(sts).map(k => `<option value="${esc(k)}"${k===cur?' selected':''}>${esc(sts[k])}</option>`).join('');
    const rows = ADM_REP_ROWS.map(r => `<div class="row" style="align-items:flex-start"><div class="row-body">
        <div class="row-name">#${Number(r.id)} · ${who(r)} · ${r.created_at ? dt(r.created_at) : ''}</div>
        <div class="row-val" style="white-space:pre-wrap;color:var(--text)">${esc(r.description)}</div>
        ${r.has_screenshot ? '<div class="row-val">📸 Есть скриншот — откройте отчёт в боте (/admin)</div>' : ''}
        ${r.notes ? '<div class="row-val">📝 ' + esc(r.notes) + '</div>' : ''}
        <select class="inp" style="margin-top:6px;max-width:200px" aria-label="Статус отчёта" onchange="admSetReportStatus(${Number(r.id)}, this.value)">${opts(r.status)}</select>
      </div></div>`).join('');
    txt('adm-rep-body',
      `<div style="display:flex;gap:6px;flex-wrap:wrap;padding:6px 16px 10px">${chip('', 'Все')}${Object.keys(ADM_REP_ST).map(k => chip(k, ADM_REP_ST[k])).join('')}</div>`
      + (ADM_REP_ROWS.length ? '<div class="lst">' + rows + '</div>' + moreBtn(ADM_REP_ROWS.length, d.total, 'openAdminReports(true)')
        : (ADM_REP_FILTER ? empty('🔍', 'В этом срезе отчётов нет', 'Снимите срез, чтобы увидеть все', {label: 'Показать все', fn: "admRepFilter('')"})
                          : empty('🐞', 'Отчётов об ошибках нет'))));
  } catch(e) { txt('adm-rep-body', errHtml(errRu(e), 'openAdminReports()')); }
}

function admRepFilter(st) { ADM_REP_FILTER = st || ''; openAdminReports(); }

async function admSetReportStatus(id, st) {
  try {
    const r = await api('/api/miniapp/admin/report/' + Number(id) + '/status', {method: 'POST', body: JSON.stringify({status: st})});
    toast('✅ Отчёт #' + Number(id) + ': ' + (r.status_ru || st));
    const row = ADM_REP_ROWS.find(x => x.id === id); if (row) row.status = st;
  } catch(e) { toast('⚠️ ' + errRu(e, 'Статус не сохранился')); openAdminReports(); }
}

// ── «Повторить с правками» ──────────────────────────────────────
// Окно с полями, которые можно поправить (текст, числа, паузы, флажки), и тем,
// что копируется как есть (каналы, аккаунты, люди). Копия — ПОЛНЫЙ новый
// прогон по тем же целям, и окно говорит это до запуска.
async function openOpClone(opId) {
  let d;
  try { d = await api('/api/miniapp/operation/' + Number(opId) + '/editable'); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось открыть правку')); return; }
  if (!d.can_clone) { toast('⚠️ ' + (d.why || 'Копию сейчас запустить нельзя')); return; }
  const old = document.getElementById('mo-op-clone'); if (old) old.remove();
  const bg = document.createElement('div');
  bg.className = 'mbg show'; bg.id = 'mo-op-clone';
  const field = f => {
    const id = 'opc-' + f.key;
    if (f.kind === 'bool') return `<label class="chk-row"><input type="checkbox" id="${esc(id)}"${f.value ? ' checked' : ''}> ${esc(f.label)}</label>`;
    if (f.kind === 'text') return `<div class="field"><label for="${esc(id)}">${esc(f.label)}</label><textarea id="${esc(id)}" rows="4" maxlength="4096" style="width:100%">${esc(f.value)}</textarea></div>`;
    return `<div class="field"><label for="${esc(id)}">${esc(f.label)}${f.kind === 'seconds' ? ', секунд' : ''}</label><input type="number" min="0" id="${esc(id)}" value="${esc(String(f.value))}" inputmode="numeric"></div>`;
  };
  const ctx = (d.context || []).map(c => `<div style="font-size:var(--fs-sm);margin:0 0 3px"><span style="color:var(--hint)">${esc(c.label)}:</span> ${esc(c.value)}</div>`).join('');
  bg.innerHTML = '<div class="modal">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть" onclick="document.getElementById(\'mo-op-clone\').remove()">✕</div>'
    + '<div class="modal-title">✏️ Повторить с правками</div>'
    + ((d.fields || []).length ? d.fields.map(field).join('')
       : '<div style="font-size:var(--fs-md);color:var(--hint);margin:0 0 10px">Править у этой операции нечего — копия пойдёт с теми же настройками.</div>')
    + (ctx ? '<div style="margin:6px 0 10px"><div style="font-size:var(--fs-sm);font-weight:600;color:var(--hint);margin-bottom:4px">Копируется как есть</div>' + ctx + '</div>' : '')
    + '<div style="font-size:var(--fs-sm);color:var(--orange);margin:0 0 10px">Копия — новый полный прогон по тем же целям'
    + (d.total_items ? ' (' + num(d.total_items) + ')' : '') + '. Уже сделанное в исходной операции она не пропускает.</div>'
    + '<div class="field-err" id="opc-err"></div>'
    + `<button class="btn btn-p" id="opc-go" style="width:100%" onclick="submitOpClone(${Number(opId)})">🚀 Запустить копию</button></div>`;
  bg.onclick = e => { if (e.target === bg) bg.remove(); };
  document.body.appendChild(bg);
  window._OPC_FIELDS = d.fields || [];
}

async function submitOpClone(opId) {
  const changes = {};
  (window._OPC_FIELDS || []).forEach(f => {
    const el = document.getElementById('opc-' + f.key);
    if (!el) return;
    const v = f.kind === 'bool' ? el.checked : (f.kind === 'text' ? el.value : Number(el.value));
    if (f.kind === 'text' ? String(v).trim() !== String(f.value).trim() : v !== f.value) changes[f.key] = v;
  });
  const btn = document.getElementById('opc-go'), err = document.getElementById('opc-err');
  if (btn) { btn.disabled = true; btn.textContent = 'Запускаю…'; }
  try {
    const r = await api('/api/miniapp/operation/' + Number(opId) + '/clone', {method: 'POST', body: JSON.stringify({changes})});
    const m = document.getElementById('mo-op-clone'); if (m) m.remove();
    toast('✅ Копия запущена · операция #' + r.new_id);
    if (r.new_id) openOpDetail(r.new_id);
  } catch (e) {
    if (err) err.textContent = errRu(e, 'Копия не запустилась');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🚀 Запустить копию'; }
  }
}

// Поиск по пользователям платформы — НА СЕРВЕРЕ: страница сотней последних, и
// отбор по ней не нашёл бы никого, кто в неё не попал.
function admUsersSearch() {
  clearTimeout(_admUsersT);
  _admUsersT = setTimeout(() => {
    const el = document.getElementById('admUsersQ');
    ADM_USERS_Q = el ? el.value.trim() : '';
    ADM_USERS_OFFSET = 0;
    openAdminUsers(true);
  }, 350);
}

function admUsersMore() { ADM_USERS_OFFSET += ADM_USERS_PAGE; openAdminUsers(true); }

function admUsersClearQ() {
  const el = document.getElementById('admUsersQ'); if (el) el.value = '';
  ADM_USERS_Q = ''; openAdminUsers(true);
}

async function openAdminUsers(keep) {
  if (!keep) { ADM_USERS_Q = ''; ADM_USERS_OFFSET = 0; }
  if (!keep) push('s-admin-users');
  txt('adm-users-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/admin/users?limit=' + ADM_USERS_PAGE
                        + '&offset=' + ADM_USERS_OFFSET
                        + '&q=' + encodeURIComponent(ADM_USERS_Q));
    const users = listOf(d,'users');
    const usersTotal = totalOf(d, users);
    // Пустой список рисовал пустой div: экран оставался заголовком над
    // чернотой — ни слова о том, что это, пусто или сломалось. Замерено
    // обходом на пустых ответах: ни одного знака на всём экране.
    if (!users.length) {
      // Пустой поиск и пустая платформа — разные ответы: совет к ним разный.
      txt('adm-users-body', ADM_USERS_Q
        ? empty('🔍','Никого не нашлось',
                'По запросу «' + esc(ADM_USERS_Q) + '» совпадений нет')
          + '<button class="btn btn-s" style="width:100%;margin-top:8px" '
          + 'onclick="admUsersClearQ()">Сбросить поиск</button>'
        : empty('👥','Пользователей нет',
                'Здесь появятся все, кто открыл мини-апп хотя бы раз'));
      return;
    }
    let html = '<div style="display:flex;flex-direction:column;gap:8px">';
    for (const u of users) {
      html += `<div class="mgmt-tile" style="cursor:pointer" onclick="openAdminUserDetail(${u.user_id})">
        <div class="mgmt-tile-ico">👤</div>
        <div class="mgmt-tile-body">
          <div class="mgmt-tile-lbl">${esc(u.first_name||u.username||u.user_id)}</div>
          <div class="mgmt-tile-val">${esc(u.plan_ru || u.current_plan || 'Бесплатный')} · ${u.created_at?dt(u.created_at,'d'):''}</div>
        </div>
      </div>`;
    }
    html += '</div>';
    html = `<div class="field-note">Показано ${num(users.length)} из ${num(usersTotal)}${
      ADM_USERS_Q ? ' по запросу «' + esc(ADM_USERS_Q) + '»' : ''}</div>` + html
      + moreBtn(users.length, usersTotal, 'admUsersMore()');
    txt('adm-users-body', html);
  } catch(e) { txt('adm-users-body', errHtml(errRu(e), retryCall('openAdminUsers'))); }
}

async function openAdminUserDetail(userId) {
  ADM_UD_ID = userId;
  push('s-admin-user-detail');
  txt('adm-ud-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/admin/user/' + userId);
    const u = d.user;
    const isPaid = (u.current_plan && u.current_plan !== 'free');
    const banned = !!u.is_banned;
    let html = `<div class="sec">Пользователь ${u.user_id}</div>`;
    html += `<div style="padding:12px 16px;background:var(--bg);border-radius:14px">`;
    html += `<div>👤 ${esc(u.first_name||'')} ${esc(u.username?'@'+u.username:'')}</div>`;
    html += `<div>💳 Подписка: <b>${esc(u.plan_ru || u.current_plan || 'Бесплатный')}</b>${u.plan_expires_at?' до '+dt(u.plan_expires_at,'d'):''}</div>`;
    html += `<div>${banned?'🚫 <b style="color:var(--red)">Забанен</b>':'✅ Активен'}</div>`;
    // Три числа были тупиком: в поддержке («мой бот перестал отвечать»)
    // владелец видел счётчик и шёл в базу руками. Теперь каждое — дверь в
    // список. Ноль дверью не делаем: открывать пустое незачем.
    const udCnt = (icon, label, n, kind) => (Number(n) > 0
      ? `<div role="button" tabindex="0" style="cursor:pointer;display:flex;`
        + `justify-content:space-between;align-items:center;min-height:32px" `
        + `onclick="openAdminUserAssets('${kind}')">`
        + `<span>${icon} ${label}: <b>${num(n)}</b></span><span class="chev">›</span></div>`
      : `<div>${icon} ${label}: <b>0</b></div>`);
    html += udCnt('🤖', 'Ботов', d.bots, 'bots');
    html += udCnt('📡', 'Каналов', d.channels, 'channels');
    html += udCnt('📱', 'Аккаунтов', d.accounts, 'accounts');
    html += `<div>📅 Регистрация: ${u.created_at?dt(u.created_at,'d'):'—'}</div>`;
    html += '</div>';
    // Действия админа
    html += `<div class="sec" style="margin-top:12px">Действия</div><div style="display:flex;flex-direction:column;gap:8px">`;
    if (isPaid) {
      html += `<button class="btn" onclick="admUserRevoke()">💳 Отозвать подписку</button>`;
    } else {
      html += `<button class="btn btn-p" onclick="admUserGrant(1)">💳 Выдать подписку (1 мес)</button>`;
      html += `<button class="btn" onclick="admUserGrant(12)">💳 Выдать на 12 мес</button>`;
    }
    if (banned) {
      html += `<button class="btn" onclick="admUserUnban()">✅ Разбанить</button>`;
    } else {
      html += `<button class="btn btn-d" onclick="admUserBan()">🚫 Забанить</button>`;
    }
    html += '</div>';
    txt('adm-ud-body', html);
  } catch(e) { txt('adm-ud-body', errHtml(errRu(e), retryCall('openAdminUserDetail', userId))); }
}

async function openAdminUserAssets(kind) {
  if (!ADM_UD_ID) return;
  // Вид проверяем по списку, а не по истинности: чужое значение делало
  // `d[вид]` пустым, и экран показывал общий «Что-то пошло не так» вместо
  // данных — ошибку, по которой не понять ничего.
  ADM_UA_KIND = ADM_UA_KINDS.includes(kind) ? kind : 'bots';
  push('s-admin-user-assets');
  txt('adm-ua-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  loadAdminUserAssets();
}

async function admUaTab(kind) { ADM_UA_KIND = ADM_UA_KINDS.includes(kind) ? kind : 'bots'; loadAdminUserAssets(); }

async function loadAdminUserAssets() {
  if (!ADM_UD_ID) return;
  try {
    const d0 = await api('/api/miniapp/admin/user/' + ADM_UD_ID + '/assets?limit=200');
    // Поле, пришедшее не списком (сменился контракт, ответил не тот
    // адрес), роняло экран на `.map`, и вместо данных вставал общий
    // «Что-то пошло не так» — ошибка, по которой не понять ничего.
    const lst = v => Array.isArray(v) ? v : [];
    const d = { bots: lst(d0.bots), channels: lst(d0.channels),
                accounts: lst(d0.accounts) };
    // В закладке — ИТОГ, а не длина страницы: у владельца с тремя сотнями
    // ботов потолок обрезает список, и «Боты · 200» читалось бы как «их 200».
    const total = k => { const t = d0[k + '_total']; return (t == null ? d[k].length : Number(t)); };
    const tab = (k, lbl) => `<button class="btn ${ADM_UA_KIND===k?'btn-p':'btn-s'}"`
      + ` style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admUaTab('${k}')">`
      + `${lbl} · ${num(total(k))}</button>`;
    let h = '<div style="display:flex;gap:6px;flex-wrap:wrap;padding:0 16px 10px">'
      + tab('bots', '🤖 Боты')
      + tab('channels', '📡 Каналы')
      + tab('accounts', '📱 Аккаунты')
      + '</div>';
    // Обрыв называем прямо на экране: список, который выглядит как весь
    // список, — это ложь в один шаг, а итог рядом с ним — в два.
    const shown = d[ADM_UA_KIND].length, all = total(ADM_UA_KIND);
    if (all > shown) {
      h += `<div class="hint" style="padding:0 16px 10px">Показаны первые `
        + `${num(shown)} из ${num(all)} — остальные на этом экране не видны.</div>`;
    }
    const when = v => v ? dt(v,'d') : '—';
    let rows = '';
    if (ADM_UA_KIND === 'bots') {
      rows = (d.bots||[]).map(b => `<div class="row"><div class="row-body">
          <div class="row-name">${esc(b.username ? '@'+b.username : (b.first_name || 'без имени'))}</div>
          <div class="row-val" style="white-space:normal">${b.is_active?'✅ активен':'⏸ отключён'} · id ${num(b.bot_id)} · с ${when(b.added_at)}</div>
        </div></div>`).join('');
    } else if (ADM_UA_KIND === 'channels') {
      rows = (d.channels||[]).map(c => `<div class="row"><div class="row-body">
          <div class="row-name">${esc(c.title || (c.username ? '@'+c.username : 'без названия'))}</div>
          <div class="row-val" style="white-space:normal">${c.username?'@'+esc(c.username)+' · ':''}${num(c.members_count)} ${plural(c.members_count,'участник','участника','участников')} · с ${when(c.added_at)}</div>
        </div></div>`).join('');
    } else {
      rows = (d.accounts||[]).map(a => `<div class="row"><div class="row-body">
          <div class="row-name">${esc(a.username ? '@'+a.username : (a.first_name || a.phone_masked || 'аккаунт'))}</div>
          <div class="row-val" style="white-space:normal">${esc(a.phone_masked||'')} · ${a.is_active?'✅ активен':'⏸ отключён'} · последний раз ${when(a.last_used)}</div>
        </div></div>`).join('');
    }
    const KIND_RU = {bots: 'Ботов', channels: 'Каналов', accounts: 'Аккаунтов'};
    txt('adm-ua-body', h + (rows ? '<div class="lst">' + rows + '</div>'
      : empty('📭', KIND_RU[ADM_UA_KIND] + ' нет',
              'У этого пользователя в этом разделе пусто')));
  } catch (e) {
    txt('adm-ua-body', errHtml(errRu(e), retryCall('loadAdminUserAssets')));
  }
}

async function admUserGrant(months) {
  if (!ADM_UD_ID) return;
  try {
    await api('/api/miniapp/admin/user/'+ADM_UD_ID+'/grant', {method:'POST', body:JSON.stringify({months})});
    toast('✅ Подписка выдана ('+months+' мес)');
    openAdminUserDetail(ADM_UD_ID);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function admUserRevoke() {
  if (!ADM_UD_ID) return;
  if (!await askConfirm('Отозвать подписку у пользователя?')) return;
  try {
    await api('/api/miniapp/admin/user/'+ADM_UD_ID+'/revoke', {method:'POST'});
    toast('✅ Подписка отозвана');
    openAdminUserDetail(ADM_UD_ID);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function admUserBan() {
  if (!ADM_UD_ID) return;
  if (!await askConfirm('Забанить пользователя? Он потеряет доступ.')) return;
  try {
    await api('/api/miniapp/admin/user/'+ADM_UD_ID+'/ban', {method:'POST'});
    toast('🚫 Забанен');
    openAdminUserDetail(ADM_UD_ID);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function admUserUnban() {
  if (!ADM_UD_ID) return;
  try {
    await api('/api/miniapp/admin/user/'+ADM_UD_ID+'/unban', {method:'POST'});
    toast('✅ Разбанен');
    openAdminUserDetail(ADM_UD_ID);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openAdminBroadcast() {
  push('s-admin-broadcast');
  // Экран был пустой: поле ввода и кнопка. Самое далеко идущее действие
  // продукта владелец запускал, не зная НИ скольким людям оно уйдёт (число он
  // видел впервые в окне подтверждения), НИ что уже рассылали — а повтор того
  // же текста чаще всего означает «первое нажатие не ответило».
  txt('adm-bc-who', 'Считаем получателей…');
  txt('adm-bc-last', '');
  const t = await massTargets('admin_broadcast');
  txt('adm-bc-who', t
    ? ('Получат' + massScale(t, 'человек', 'человека', 'человек')
       + '. Забаненные не получат.')
    : 'Число получателей узнать не удалось — оно будет в подтверждении.');
  loadAdminBroadcastLast();
}

// Последние рассылки — из журнала админских действий. Числа здесь двери:
// строка открывает журнал, где видно, кто и что разослал.
async function loadAdminBroadcastLast() {
  try {
    const d = await api('/api/miniapp/admin/broadcast/recent?limit=5');
    const rows = d.broadcasts || [];
    if (!rows.length) { txt('adm-bc-last', ''); return; }
    const rowsHtml = rows.map(r => {
      const head = esc(String(r.text || '').slice(0, 80))
        + (String(r.text || '').length > 80 ? '…' : '');
      const when = r.created_at ? dt(r.created_at) : '';
      // «Не дошло до конца» — это незакрытая запись: рассылку оборвал
      // передеплой или таймаут шлюза, и часть людей письмо не получила.
      const tail = when + ' · ушло ' + num(r.sent || 0) + ' из ' + num(r.recipients || 0)
        + (Number(r.failed || 0) ? ', не дошло ' + num(r.failed) : '')
        + (r.finished ? '' : ' · ОБОРВАЛАСЬ');
      return '<div class="row" role="button" tabindex="0" onclick="openAdminActions()">'
        + '<div class="row-body"><div class="row-name">' + (head || '—') + '</div>'
        + '<div class="row-val" style="white-space:normal">' + tail + '</div></div>'
        + '<span class="chev">›</span></div>';
    }).join('');
    // Пять последних — потолок, и о нём говорим: «уже рассылали» без числа
    // читается как «всего было столько».
    const allBc = (d.total == null ? rows.length : Number(d.total));
    const note = allBc > rows.length
      ? `<div class="hint" style="padding:0 16px 8px">Показаны последние `
        + `${num(rows.length)} из ${num(allBc)}; весь журнал — в «Действиях `
        + `админов».</div>`
      : '';
    txt('adm-bc-last', '<div class="sec" style="margin-top:16px">Уже рассылали</div>'
      + note + '<div class="lst">' + rowsHtml + '</div>');
  } catch (e) {
    txt('adm-bc-last', errHtml(errRu(e, 'Прежние рассылки не загрузились'),
                               retryCall('loadAdminBroadcastLast')));
  }
}

async function submitAdminBroadcast() {
  const text = document.getElementById('adm-bc-text')?.value?.trim();
  if (!text) { toast('❗ Введите текст'); return; }
  const abT = await massTargets('admin_broadcast');
  if (abT && abT.total === 0) { toast('⚠️ Некому рассылать: активных пользователей нет'); return; }
  if (!await askConfirm('Разослать сообщение всем пользователям платформы'
      + massScale(abT, 'человек', 'человека', 'человек') + '?'
      + '\n\nСообщения уйдут живым людям — отменить отправку нельзя.')) return;
  // Кнопка гаснет на время отправки. Рассылка идёт внутри запроса (0.05 с на
  // человека), ответа нет секунды — живая кнопка здесь означала второе
  // нажатие, то есть второе сообщение каждому живому человеку. Сервер такой
  // повтор тоже отбивает (окно 90 секунд по отпечатку текста), но первым
  // рубежом должна быть сама кнопка: до сервера запрос может и не дойти.
  const btn = document.getElementById('adm-bc-send');
  if (btn) {
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = '📢 Отправляем…';
  }
  try {
    const r = await api('/api/miniapp/admin/broadcast', {method:'POST', body:JSON.stringify({text})});
    if (r && r.duplicate) {
      // Не «отправлено 0»: ноль здесь означал бы «не сработало», и владелец
      // нажал бы в третий раз.
      toast('↺ Эта рассылка уже ушла: ' + (r.sent||0) + ' из ' + (r.recipients||0)
            + '. Второй раз не отправляю.');
    } else {
      toast('✅ Отправлено: ' + (r.sent||0) + ' ' + plural(r.sent||0,'пользователю','пользователям','пользователям'));
    }
    back();
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
  finally {
    if (btn) { btn.disabled = false; btn.textContent = '📢 Отправить'; }
  }
}

// ── 🧠 ИИ платформы (только администратор) ──────────────────────────────────
// Раньше ключи провайдеров меняли только в боте («Админка» → «AI-ключи»), а
// паузы шлюза по лимиту не снимались никак: пополнил счёт или сменил ключ —
// ИИ всё равно молчал до конца паузы. Решение владельца: всё сначала в
// мини-аппе. Блок вставляется в «Настройки» перед «Безопасностью» и виден
// только администратору (сервер проверяет права сам: /api/miniapp/admin/ai).
// ── Автопилот ассистента (настройка владельца) ─────────────────────────────
// Жил только в чате бота: в мини-аппе нельзя было ни увидеть, выполняет ли
// ассистент действия без переспроса, ни выключить это. Секция монтируется
// динамически — index.html не растёт.
function _apilotMount() {
  let box = document.getElementById('set-ai-autopilot');
  if (box) return box;
  const scr = document.getElementById('s-settings');
  if (!scr) return null;
  const anchor = [...scr.querySelectorAll('.sec')].find(s => /Безопасность/.test(s.textContent || ''));
  box = document.createElement('div');
  box.id = 'set-ai-autopilot';
  if (anchor) anchor.parentNode.insertBefore(box, anchor); else scr.appendChild(box);
  return box;
}

function _apilotSec() { return '<div class="sec" style="margin-top:16px">🤖 Автопилот ассистента</div>'; }

function _apilotRow(on) {
  // Подпись говорит, что именно меняет тумблер: снимается ровно шаг
  // подтверждения в чате, защиты исполнителей остаются.
  const sub = on
    ? 'Ассистент выполняет действия сразу, не переспрашивая. Канарейка, лимиты и карантин аккаунтов работают как обычно.'
    : 'Ассистент спрашивает подтверждение перед каждым действием.';
  return _apilotSec()
    + '<div class="card" style="padding:14px 16px">'
    + '<div class="li" style="cursor:default;padding:0">'
    + '<div class="ava ' + (on ? 'ava-blue' : 'ava-teal') + '">' + (on ? '🔵' : '⚪️') + '</div>'
    + '<div class="li-body"><div class="li-name">' + (on ? 'Включён' : 'Выключен') + '</div>'
    + '<div class="li-sub">' + esc(sub) + '</div></div>'
    + '<div class="li-right"><div class="toggle ' + (on ? 'on' : 'off') + '" id="set-apilot-tgl" '
    + 'role="button" tabindex="0" aria-label="Автопилот ассистента" '
    + 'onclick="toggleAiAutopilot(this)"></div></div>'
    + '</div></div>';
}

async function loadAiAutopilot() {
  const box = _apilotMount();
  if (!box) return;
  box.innerHTML = _apilotSec()
    + '<div class="card" style="padding:14px 16px;color:var(--hint)">Загружаю…</div>';
  try {
    const d = await api('/api/miniapp/ai/autopilot');
    box.innerHTML = _apilotRow(!!(d && d.on));
  } catch (e) {
    // «Выключен» вместо «не прочитали» — ложь про настройку владельца.
    box.innerHTML = _apilotSec()
      + '<div class="card" style="padding:14px 16px">'
      + '<div style="color:var(--orange)">⚠️ Не удалось прочитать: ' + esc(errRu(e, 'ответ не пришёл')) + '</div>'
      + '<button class="btn btn-s" style="margin-top:8px" onclick="loadAiAutopilot()">↺ Повторить</button>'
      + '</div>';
  }
}

async function toggleAiAutopilot(el) {
  if (!el || el.dataset.busy) return;
  const want = !el.classList.contains('on');
  if (want && !await askConfirm('Включить автопилот ассистента?\n\n'
      + 'Ассистент начнёт выполнять действия сразу, без подтверждения в чате. '
      + 'Это массовые операции по живым аккаунтам — защиты исполнителей '
      + '(канарейка, лимиты, карантин) остаются, но спрашивать он перестанет.')) return;
  el.dataset.busy = '1';
  try {
    const d = await api('/api/miniapp/ai/autopilot',
      {method:'POST', body: JSON.stringify({on: want})});
    const now = !!(d && d.on);
    const box = document.getElementById('set-ai-autopilot');
    if (box) box.innerHTML = _apilotRow(now);
    toast(now ? '🔵 Автопилот включён' : '⚪️ Автопилот выключен');
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить'));
    // Тумблер остаётся в состоянии, которое реально лежит в базе.
    loadAiAutopilot();
  } finally { if (el) delete el.dataset.busy; }
}

function _aiaMount() {
  let box = document.getElementById('set-ai-admin');
  if (box) return box;
  const scr = document.getElementById('s-settings');
  if (!scr) return null;
  const anchor = [...scr.querySelectorAll('.sec')].find(s => /Безопасность/.test(s.textContent || ''));
  box = document.createElement('div');
  box.id = 'set-ai-admin';
  if (anchor) anchor.parentNode.insertBefore(box, anchor); else scr.appendChild(box);
  return box;
}

function _aiaTime(iso) {
  try { return dt(iso, {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'}); }
  catch (_) { return String(iso || ''); }
}

// Пауза «groq/модель» — одна модель, «groq» — весь провайдер,
// «openrouter:free» — бесплатные модели провайдера.
function _aiaPauseWhat(key) {
  const k = String(key || '');
  if (k.includes('/')) return 'модель ' + k.slice(k.indexOf('/') + 1);
  if (k.includes(':')) return 'бесплатные модели';
  return 'весь провайдер';
}

async function loadAiAdmin() {
  if (window._AUTH_IS_ADMIN !== true) {
    const old = document.getElementById('set-ai-admin');
    if (old) old.innerHTML = '';
    return;
  }
  const box = _aiaMount();
  if (!box) return;
  box.innerHTML = '<div class="sec" style="margin-top:16px">🧠 ИИ платформы</div>'
    + '<div class="card" style="padding:14px 16px;color:var(--hint)">Загружаю…</div>';
  try {
    _aiaRender(await api('/api/miniapp/admin/ai'));
  } catch (e) {
    box.innerHTML = '<div class="sec" style="margin-top:16px">🧠 ИИ платформы</div>'
      + `<div class="card" style="padding:14px 16px">⚠️ ${esc(errRu(e, 'Не удалось загрузить состояние ИИ'))}
         <button class="btn btn-s" style="margin-top:8px" onclick="loadAiAdmin()">Повторить</button></div>`;
  }
}

function _aiaRender(st) {
  const box = _aiaMount();
  if (!box || !st) return;
  const provs = Array.isArray(st.providers) ? st.providers : [];
  const usage = Array.isArray(st.usage) ? st.usage : [];
  const pauses = Array.isArray(st.pauses) ? st.pauses : [];
  const free = provs.filter(p => p.configured && !(p.paused || []).some(x => !String(x.key).includes('/')));
  const head = free.length
    ? `✅ Могут отвечать: ${free.map(p => esc(p.label)).join(', ')}`
    : '⚠️ Сейчас ни один провайдер не может ответить: ИИ во всех модулях молчит и даёт подсказки по правилам.';
  const rows = provs.map(p => {
    const id = escJs(p.id);
    const src = p.stored ? 'ключ задан здесь' : (p.from_server ? 'ключ из настроек сервера' : 'ключ не задан');
    const pz = (p.paused || []).map(x => `<div style="font-size:var(--fs-sm);color:var(--warn,#d98a00);margin-top:4px">
        ⏸ ${esc(_aiaPauseWhat(x.key))} на паузе до ${esc(_aiaTime(x.until))} — ${esc(x.reason || 'лимит')}</div>`).join('');
    return `<div style="padding:10px 0;border-bottom:1px solid var(--sep)">
      <div style="font-size:var(--fs-base)">${p.configured ? '✅' : '⚪️'} <b>${esc(p.label)}</b>${p.model ? ` · <span style="color:var(--hint)">${esc(p.model)}</span>` : ''}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint)">${esc(src)}</div>
      ${pz}
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
        <button class="btn btn-s" onclick="aiaKeyForm('${id}')">${p.configured ? '🔄 Заменить ключ' : '🔑 Задать ключ'}</button>
        ${p.stored ? `<button class="btn btn-s" onclick="aiaKeyDelete('${id}')">🗑 Удалить</button>` : ''}
        ${(p.paused || []).length ? `<button class="btn btn-s" onclick="aiaClearPauses('${id}')">▶️ Снять паузу</button>` : ''}
      </div>
      <div id="aia-form-${esc(p.id)}"></div>
    </div>`;
  }).join('');
  const use = usage.length
    ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:10px">Запросов сегодня: ${usage.map(u =>
        `${esc(u.label)} — ${num(u.calls)}${u.limited ? ` (упёрлись в лимит: ${num(u.limited)})` : ''}`).join('; ')}</div>`
    : '';
  box.innerHTML = `<div class="sec" style="margin-top:16px">🧠 ИИ платформы</div>
    <div class="card" style="padding:14px 16px">
      <div style="font-size:var(--fs-md);line-height:1.4">${head}</div>
      ${rows}
      <label style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 0;border-bottom:1px solid var(--sep)">
        <span style="font-size:var(--fs-base)">🆓 Claude без ключа<div style="font-size:var(--fs-sm);color:var(--hint)">Работает, только если доступ к Claude настроен на сервере</div></span>
        <input type="checkbox" ${st.ambient ? 'checked' : ''} onchange="aiaAmbient(this.checked)">
      </label>
      ${use}
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:12px">
        <button class="btn btn-p" onclick="aiaCheck()">⚡ Проверить сейчас</button>
        ${pauses.length ? '<button class="btn btn-s" onclick="aiaClearPauses(\'\')">▶️ Снять все паузы</button>' : ''}
      </div>
      <div id="aia-check" style="margin-top:8px"></div>
      <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:8px">Ключи хранятся зашифрованными и не показываются. Новый ключ сразу снимает паузы своего провайдера.</div>
    </div>`;
}

function aiaKeyForm(pid) {
  const el = document.getElementById('aia-form-' + pid);
  if (!el) return;
  if (el.innerHTML) { el.innerHTML = ''; return; }
  el.innerHTML = `<div style="display:flex;gap:6px;margin-top:8px">
    <input id="aia-key-${esc(pid)}" class="inp" type="password" autocomplete="off" spellcheck="false" placeholder="Вставьте ключ" style="flex:1">
    <button class="btn btn-p" onclick="aiaKeySave('${escJs(pid)}', this)">Сохранить</button></div>`;
  const inp = document.getElementById('aia-key-' + pid);
  if (inp) inp.focus();
}

async function aiaKeySave(pid, btn) {
  const inp = document.getElementById('aia-key-' + pid);
  const key = inp ? String(inp.value || '').trim() : '';
  if (!key) { toast('⚠️ Вставьте ключ'); return; }
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/miniapp/admin/ai/key', { method: 'POST', body: JSON.stringify({ provider: pid, key }) });
    if (inp) inp.value = '';
    _aiaRender(r);
    toast('✅ Ключ сохранён' + (r && r.cleared ? ', паузы сняты' : ''));
    aiaCheck();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить ключ'));
    if (btn) btn.disabled = false;
  }
}

async function aiaKeyDelete(pid) {
  if (!await askConfirm('Удалить ключ? Если в настройках сервера есть свой ключ, ИИ перейдёт на него, иначе этот провайдер отключится.')) return;
  try {
    _aiaRender(await api('/api/miniapp/admin/ai/key/delete', { method: 'POST', body: JSON.stringify({ provider: pid }) }));
    toast('🗑 Ключ удалён');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось удалить ключ')); }
}

async function aiaClearPauses(pid) {
  if (!await askConfirm('Снять паузы? ИИ сразу начнёт снова обращаться к провайдеру. Если его лимит ещё не сбросился, пауза встанет снова.')) return;
  try {
    const r = await api('/api/miniapp/admin/ai/pauses/clear', { method: 'POST', body: JSON.stringify({ provider: pid || '' }) });
    _aiaRender(r);
    toast('▶️ Пауз снято: ' + num((r && r.cleared) || 0) + '. Если лимит не сбросился, провайдер снова поставит паузу.');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось снять паузы')); }
}

async function aiaAmbient(on) {
  try {
    _aiaRender(await api('/api/miniapp/admin/ai/ambient', { method: 'POST', body: JSON.stringify({ on: !!on }) }));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить')); loadAiAdmin(); }
}

async function aiaCheck() {
  const out = document.getElementById('aia-check');
  if (!out) return;
  out.innerHTML = '<div style="color:var(--hint)">Проверяю каждого провайдера…</div>';
  try {
    const r = await api('/api/miniapp/ai/test', { method: 'POST', body: '{}' });
    const list = (r && Array.isArray(r.providers)) ? r.providers : [];
    out.innerHTML = list.length ? list.map(p => `<div style="font-size:var(--fs-sm);padding:2px 0">
        ${p.ok ? '✅' : '❌'} ${esc(p.name)}${p.model ? ' · ' + esc(p.model) : ''} — ${p.ok ? num(p.ms) + ' мс' : esc(p.reason || 'не отвечает')}</div>`).join('')
      : '<div style="font-size:var(--fs-sm)">⚠️ Ни один ключ не задан.</div>';
  } catch (e) { out.innerHTML = `<div style="font-size:var(--fs-sm)">⚠️ ${esc(errRu(e, 'Проверка не удалась'))}</div>`; }
}
