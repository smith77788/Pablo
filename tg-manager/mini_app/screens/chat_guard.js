// ── «Охрана чатов»: настройки модерации своих групп и предупреждения ────────
// РАЗРЫВ. `services/chat_guard` построен целиком: чистка системного шума,
// приветствие новичку, антиспам ссылок и пересылок, капча, антифлуд,
// стоп-слова, ночной режим, ограничение новичков, предупреждения с
// наказанием. Всё это было подключено к ОДНОЙ панели в Telegram-боте
// (`/guard`), а в мини-аппе отсутствовало полностью — ни экрана, ни ручки.
// То есть настроить охрану своей группы владелец мог только из переписки с
// ботом, а посмотреть, кому выданы предупреждения, не мог нигде: снять варн
// можно было лишь командой в ответ на сообщение человека.
//
// Экран: список чатов под охраной, настройки выбранного (тумблеры, числа,
// выбор действия, стоп-слова, приветствие) и список предупреждённых со
// снятием. Подписи и причины — по-русски; значения пишет сервер.
'use strict';

let GRD_CHATS = [], GRD_DEFAULTS = {}, GRD_OPEN = null, GRD_WARNS = null,
    GRD_WARNS_TOTAL = 0, GRD_LOADING = false, GRD_TOTAL = 0, GRD_WARN_RUN = 0, GRD_WARN_SCOPE = null;

// Подписи настроек. Экран НЕ печатает ключи (`antiflood`, `warn_action`) —
// это то же, что показать владельцу имя столбца.
const GRD_LABELS = {
  clean_service: 'Чистить системные сообщения',
  clean_join: '· «вошёл в группу»',
  clean_leave: '· «покинул группу»',
  clean_other: '· закрепления, смена фото и названия',
  antispam_links: 'Удалять ссылки от не-админов',
  antispam_forward: 'Удалять пересылки от не-админов',
  captcha: 'Капча новичку «Я не бот»',
  antiflood: 'Антифлуд',
  night_mode: 'Ночной режим (чат закрыт)',
  newbie_restrict: 'Новичку первые минуты без медиа и ссылок',
  welcome_ttl: 'Удалять приветствие через, сек (0 — не удалять)',
  max_warns: 'Предупреждений до наказания',
  mute_minutes: 'Мьют, минут',
  captcha_timeout: 'На капчу даётся, сек',
  flood_count: 'Сообщений для флуда',
  flood_window: 'за столько секунд',
  night_from: 'Ночь с, час',
  night_to: 'Ночь до, час',
  night_tz: 'Часовой пояс (смещение от UTC)',
  newbie_minutes: 'Ограничение новичка, минут',
  warn_action: 'При лимите предупреждений',
  captcha_action: 'Не прошёл капчу',
  flood_action: 'Флудеру',
  stopwords_action: 'При стоп-слове',
};
// Ключи настроек по НОМЕРУ: в атрибут-обработчик уходит индекс, а не строка.
// JSON.stringify в onclick рвёт разметку на первом же апострофе в данных, и
// это стережёт `test_ui_no_json_in_onclick`.
const GRD_KEYS = Object.keys(GRD_LABELS);
function guardKey(i) { return GRD_KEYS[Number(i)] || ''; }

const GRD_ACTION_RU = {mute: 'мьют', ban: 'бан', kick: 'кик', warn: 'предупреждение',
                      delete: 'удалить сообщение'};
const GRD_CHOICES = {
  warn_action: ['mute', 'ban', 'kick'],
  captcha_action: ['kick', 'ban'],
  flood_action: ['mute', 'warn', 'delete'],
  stopwords_action: ['delete', 'warn', 'mute'],
};
// Группы настроек: тумблер-переключатель сам по себе ничего не говорит, пока
// неясно, какую защиту он включает.
const GRD_GROUPS = [
  {title: '🧹 Системный шум', bools: ['clean_service', 'clean_join', 'clean_leave', 'clean_other'], nums: [], choices: []},
  {title: '👋 Приветствие', bools: [], nums: ['welcome_ttl'], choices: [], welcome: true},
  {title: '🚫 Антиспам', bools: ['antispam_links', 'antispam_forward'], nums: [], choices: []},
  {title: '⚠️ Предупреждения', bools: [], nums: ['max_warns', 'mute_minutes'], choices: ['warn_action']},
  {title: '🤖 Капча', bools: ['captcha'], nums: ['captcha_timeout'], choices: ['captcha_action']},
  {title: '🌊 Антифлуд', bools: ['antiflood'], nums: ['flood_count', 'flood_window'], choices: ['flood_action']},
  {title: '🔇 Стоп-слова', bools: [], nums: [], choices: ['stopwords_action'], stopwords: true},
  {title: '🌙 Ночной режим', bools: ['night_mode'], nums: ['night_from', 'night_to', 'night_tz'], choices: []},
  {title: '🆕 Новички', bools: ['newbie_restrict'], nums: ['newbie_minutes'], choices: []},
];

async function openChatGuard() {
  push('s-chatguard');
  GRD_OPEN = null;
  GRD_WARNS = null;
  txt('guardBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadChatGuard();
}

// Страницами, а не одним куском на 200 строк: у владельца с сетью групп
// двести первый чат просто не существовал, причём молча — ни подписи
// «показаны N из M», ни кнопки догрузки. Итог называет сервер по всей
// таблице (`total`), поэтому подпись честная и при включённых фильтрах.
async function loadChatGuard(more) {
  if (GRD_LOADING) return;
  GRD_LOADING = true;
  try {
    const off = more ? (GRD_CHATS || []).length : 0;
    const d = await api('/api/miniapp/guard/chats?limit=50&offset=' + off);
    const rows = listOf(d, 'chats');
    GRD_CHATS = off ? (GRD_CHATS || []).concat(rows) : rows;
    GRD_TOTAL = totalOf(d, GRD_CHATS);
    GRD_DEFAULTS = (d && d.defaults) || {};
    txt('m-guard-cnt', GRD_TOTAL ? num(GRD_TOTAL) + ' под охраной' : '');
    _guardRender();
  } catch (e) {
    txt('guardBody', errHtml(errRu(e, 'Не удалось загрузить охрану чатов'),
                          retryCall('loadChatGuard')));
  } finally { GRD_LOADING = false; }
}

function _guardChat(id) { return GRD_CHATS.find(c => String(c.chat_id) === String(id)) || null; }

function _guardRender() {
  if (!GRD_CHATS.length) {
    // Пустое состояние отвечает на вопрос «почему пусто»: чат попадает под
    // охрану не кнопкой здесь, а выдачей боту прав администратора.
    txt('guardBody', empty('🛡', 'Нет чатов под охраной',
      'Добавьте своего бота в группу администратором с правом удалять сообщения — чат появится здесь сам.'));
    return;
  }
  if (GRD_OPEN == null) { txt('guardBody', _guardList()); return; }
  txt('guardBody', _guardDetail());
}

function _guardList() {
  return _guardListRows() + moreBtn(GRD_CHATS.length, GRD_TOTAL, 'loadChatGuard(1)');
}

function _guardListRows() {
  return GRD_CHATS.map(c => {
    const st = c.settings || {};
    // Что включено — одной строкой: список тумблеров без сводки заставляет
    // открывать каждый чат, чтобы понять, охраняется ли он вообще.
    const on = [];
    if (st.clean_service) on.push('чистка шума');
    if (st.antispam_links || st.antispam_forward) on.push('антиспам');
    if (st.captcha) on.push('капча');
    if (st.antiflood) on.push('антифлуд');
    if ((st.stopwords || []).length) on.push('стоп-слов ' + num((st.stopwords || []).length));
    if (st.night_mode) on.push('ночной режим');
    return '<div class="row" onclick="guardOpen(' + Number(c.chat_id) + ')" style="cursor:pointer">'
      + '<div class="row-ico" style="background:var(--bg-blue-16)">🛡</div>'
      + '<div class="row-body"><div class="row-name">' + esc(c.title || ('Чат ' + c.chat_id)) + '</div>'
      + '<div class="row-val">' + (c.is_active ? (on.length ? esc(on.join(' · ')) : 'охрана без включённых правил') : '⚠️ бот больше не администратор') + '</div>'
      + (c.warned ? '<div class="row-val" style="color:var(--yellow)">⚠️ с предупреждениями: ' + num(c.warned) + '</div>' : '')
      + '</div><div class="row-right">›</div></div>';
  }).join('');
}

function _guardNum(key, val) {
  return '<div style="display:flex;align-items:center;gap:8px;padding:5px 0">'
    + '<div style="flex:1 1 auto;font-size:var(--fs-md)">' + esc(GRD_LABELS[key] || key) + '</div>'
    + '<input type="number" id="guard-' + key + '" value="' + esc(String(val == null ? '' : val))
    + '" onchange="guardSetNum(' + GRD_KEYS.indexOf(key) + ')" '
    + 'style="width:84px;background:var(--bg3);border:1px solid var(--border-input);border-radius:8px;padding:6px 8px;font-size:var(--fs-md);color:var(--text);outline:none">'
    + '</div>';
}

function _guardBool(key, val) {
  return '<div onclick="guardToggle(' + GRD_KEYS.indexOf(key) + ')" style="display:flex;align-items:center;gap:8px;padding:7px 0;cursor:pointer">'
    + '<div style="width:22px;text-align:center">' + (val ? '✅' : '⬜️') + '</div>'
    + '<div style="flex:1 1 auto;font-size:var(--fs-md)">' + esc(GRD_LABELS[key] || key) + '</div></div>';
}

function _guardChoice(key, val) {
  const opts = (GRD_CHOICES[key] || []).map(v =>
    '<button class="btn ' + (String(val) === v ? 'btn-p' : 'btn-s') + '" style="flex:1 1 auto;font-size:var(--fs-sm);padding:7px 4px" '
    + 'onclick="guardSetChoice(' + GRD_KEYS.indexOf(key) + ',' + (GRD_CHOICES[key] || []).indexOf(v) + ')">' + esc(GRD_ACTION_RU[v] || v) + '</button>').join('');
  return '<div style="padding:5px 0"><div style="font-size:var(--fs-md);margin-bottom:4px">' + esc(GRD_LABELS[key] || key) + '</div>'
    + '<div style="display:flex;gap:6px">' + opts + '</div></div>';
}

function _guardDetail() {
  const c = _guardChat(GRD_OPEN);
  if (!c) return errHtml('Чат не найден', retryCall('loadChatGuard'));
  const st = c.settings || {};
  let html = '<button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:9px 6px;margin-bottom:8px" onclick="guardBackToList()">← Все чаты под охраной</button>'
    + '<div style="font-size:var(--fs-lg);font-weight:600;margin-bottom:2px">' + esc(c.title || ('Чат ' + c.chat_id)) + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:10px">'
    + (c.is_active ? 'Охрана активна' : '⚠️ Бот больше не администратор — правила не применяются')
    + (c.username ? ' · @' + esc(c.username) : '') + '</div>';
  for (const g of GRD_GROUPS) {
    html += '<div style="margin-top:10px;padding:10px 12px;border-radius:var(--radius);background:var(--bg2)">'
      + '<div style="font-size:var(--fs-md);font-weight:600;margin-bottom:4px">' + esc(g.title) + '</div>';
    for (const k of g.bools) html += _guardBool(k, st[k]);
    for (const k of g.nums) html += _guardNum(k, st[k]);
    for (const k of g.choices) html += _guardChoice(k, st[k]);
    if (g.welcome) {
      html += '<div style="font-size:var(--fs-md);margin:6px 0 4px">Текст приветствия (пусто — не приветствовать)</div>'
        + '<textarea id="guard-welcome_text" rows="3" onchange="guardSetText()" placeholder="Привет! Правила чата…" '
        + 'style="width:100%;box-sizing:border-box;background:var(--bg3);border:1px solid var(--border-input);border-radius:8px;padding:8px;font-size:var(--fs-md);color:var(--text);outline:none">'
        + esc(st.welcome_text || '') + '</textarea>';
    }
    if (g.stopwords) {
      html += '<div style="font-size:var(--fs-md);margin:6px 0 4px">Слова, по одному в строке (' + num((st.stopwords || []).length) + ')</div>'
        + '<textarea id="guard-stopwords" rows="4" onchange="guardSetStopwords()" placeholder="каждое слово с новой строки" '
        + 'style="width:100%;box-sizing:border-box;background:var(--bg3);border:1px solid var(--border-input);border-radius:8px;padding:8px;font-size:var(--fs-md);color:var(--text);outline:none">'
        + esc((st.stopwords || []).join('\n')) + '</textarea>';
    }
    html += '</div>';
  }
  html += '<div style="margin-top:12px"><button class="btn btn-s" style="width:100%;font-size:var(--fs-md);padding:10px 6px" onclick="guardWarnings()">⚠️ Предупреждения в этом чате'
    + (c.warned ? ' (' + num(c.warned) + ')' : '') + '</button></div>'
    + '<div id="guardWarnBox" style="margin-top:8px">' + (GRD_WARNS && GRD_WARN_SCOPE === _editorAuth() ? _guardWarnList() : '') + '</div>';
  return html;
}

function guardBackToList() { GRD_OPEN = null; GRD_WARNS = null; _guardRender(); }
function guardOpen(id) { GRD_OPEN = String(id); GRD_WARNS = null; _guardRender(); }

// Одна дверь на все изменения: сервер отвечает ПОЛНЫМ набором настроек, его и
// кладём в строку чата. Своя правка поля на клиенте означала бы, что экран
// показывает то, чего в базе может не быть.
async function _guardSave(key, value) {
  const c = _guardChat(GRD_OPEN);
  if (!c) return;
  const body = {key: key};
  if (value !== undefined) body.value = value;
  try {
    const d = await api('/api/miniapp/guard/chat/' + c.chat_id + '/setting',
      {method: 'POST', body: JSON.stringify(body)});
    c.settings = (d && d.settings) || c.settings;
    _guardRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Настройка не сохранена')); }
}

async function guardToggle(i) {
  const key = guardKey(i);
  if (key) await _guardSave(key);
}
async function guardSetChoice(i, j) {
  const key = guardKey(i);
  const value = (GRD_CHOICES[key] || [])[Number(j)];
  if (key && value) await _guardSave(key, value);
}
async function guardSetNum(i) {
  const key = guardKey(i);
  const el = key && document.getElementById('guard-' + key);
  if (!el) return;
  await _guardSave(key, Number(el.value));
}
async function guardSetText() {
  const el = document.getElementById('guard-welcome_text');
  if (!el) return;
  await _guardSave('welcome_text', el.value.trim());
}
async function guardSetStopwords() {
  const el = document.getElementById('guard-stopwords');
  if (!el) return;
  await _guardSave('stopwords', el.value.split('\n'));
}

function _guardWarnList() {
  const rows = GRD_WARNS || [];
  if (!rows.length) return '<div style="font-size:var(--fs-md);color:var(--hint)">Предупреждений ни у кого нет.</div>';
  return '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">Показано ' + num(rows.length) + ' из ' + num(GRD_WARNS_TOTAL) + '</div>'
    + rows.map(w => '<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border)">'
      + '<div style="flex:1 1 auto;font-size:var(--fs-md)">ID ' + esc(String(w.user_id)) + ' · ' + num(w.warns) + ' '
      + plural(w.warns, 'предупреждение', 'предупреждения', 'предупреждений')
      + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(ago(w.updated_at)) + '</div></div>'
      + '<button class="btn btn-s" style="flex:0 0 auto;font-size:var(--fs-sm);padding:6px 10px" onclick="guardResetWarns(' + Number(w.user_id) + ')">Снять</button></div>').join('')
    + moreBtn(rows.length, GRD_WARNS_TOTAL, 'guardWarnings(1)');
}

// guard_warnings.updated_at is TIMESTAMPTZ; API emits datetime.isoformat() or null.
function _guardWarningDate(v) {
  if (v === null) return true;
  if (typeof v !== 'string') return false;
  const m = /^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(v);
  if (!m || m[0] !== v) return false;
  const y = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
  const leap = y%4===0 && (y%100!==0 || y%400===0);
  return y>0 && day<=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31][month-1] && !!dtOf(v);
}

async function guardWarnings(more) {
  const c = _guardChat(GRD_OPEN);
  if (!c) return;
  const box = document.getElementById('guardWarnBox'), scope = _editorAuth(), rev = STACK_REV, run = ++GRD_WARN_RUN;
  const current = () => run === GRD_WARN_RUN && !!box?.isConnected && rev === STACK_REV
    && STACK.at(-1) === 's-chatguard' && _guardChat(GRD_OPEN) === c
    && !!scope.token && scope.proof === _deviceProof && scope === _editorAuth();
  if (!current()) return;
  const off = more && GRD_WARN_SCOPE === scope ? (GRD_WARNS || []).length : 0;
  if (!off) { GRD_WARNS = null; GRD_WARNS_TOTAL = 0; GRD_WARN_SCOPE = null; }
  if (box && !off) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/guard/chat/' + c.chat_id
      + '/warnings?limit=50&offset=' + off,{editorScope:scope,editorActive:current});
    if (!current()) return;
    const rows = d?.warnings, total = d?.total, page = d?.page;
    if (!Array.isArray(rows) || !Number.isSafeInteger(total) || total < off || off && total !== GRD_WARNS_TOTAL
      || rows.length !== Math.min(50,total-off) || page?.offset !== off || page.limit !== 50
      || page.shown !== rows.length || page.total !== total || page.has_more !== (off+rows.length<total)
      || !rows.every(w=>Number.isSafeInteger(w?.user_id) && w.user_id>0 && Number.isSafeInteger(w.warns) && w.warns>0
        && _guardWarningDate(w.updated_at)))
      throw Error('Предупреждения не подтверждены');
    const merged = off ? (GRD_WARNS || []).concat(rows) : rows;
    if (new Set(merged.map(w=>w.user_id)).size !== merged.length) throw Error('Предупреждения не подтверждены');
    GRD_WARNS = merged;
    GRD_WARNS_TOTAL = total;
    GRD_WARN_SCOPE = scope;
  } catch (e) {
    if (current()) {
      GRD_WARNS = null; GRD_WARNS_TOTAL = 0; GRD_WARN_SCOPE = null;
      box.innerHTML = errHtml(errRu(e, 'Не удалось получить предупреждения'), 'guardWarnings()');
    }
    return;
  }
  if (current()) box.innerHTML = _guardWarnList();
}

async function guardResetWarns(userId) {
  const c = _guardChat(GRD_OPEN);
  if (!c) return;
  if (!await askConfirm('Снять все предупреждения с участника ID ' + userId + '?')) return;
  try {
    const d = await api('/api/miniapp/guard/chat/' + c.chat_id + '/warnings/reset',
      {method: 'POST', body: JSON.stringify({user_id: Number(userId)})});
    toast(d.message || 'Предупреждения сняты');
    await guardWarnings();
    await loadChatGuard();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось снять предупреждения')); }
}
