// ── Community Builder Workspace (screens/community_builder.js) ──────────────
// Единое рабочее пространство сообществ: выбрать свою группу, применить
// шаблон (Infragram Society и другие), настроить структуру, просмотреть и
// развернуть инфраструктуру, а дальше — участники, маркетплейс, контент,
// ИИ-менеджер, модерация, автоматизация и аналитика.
//
// Сервер: services/mini_app_community_builder.py (/api/miniapp/cb/*).
// Всё, что трогает Telegram (развёртывание, публикации, приглашения), уходит
// операцией в общую очередь — экран показывает её ход и итог.
//
// Текст из данных — только через esc(): названия групп и профили участников
// приходят из Telegram.
'use strict';

const CB = {
  overview: null, com: null, cfg: null, dirty: false, tab: 'dash',
  preview: null, parts: [], force: [], wizard: null, opsTimer: null,
  secOpen: -1, membersQ: '', listingsStatus: 'pending', contentTab: 'drafts',
};

// Справочники экрана строятся при первом обращении: так они уезжают в ленивый
// кусок вместе с кодом экрана и не утяжеляют первое открытие мини-аппа.
let _CBK = null;
function _cbk() {
  return _CBK || (_CBK = {
    tabs: [
  ['dash', '📊 Обзор'], ['deploy', '🚀 Развёртывание'], ['structure', '🧱 Структура'],
  ['templates', '📐 Шаблоны'], ['content', '✍️ Контент-студия'], ['ai', '🤖 ИИ-менеджер'],
  ['agents', '🧑‍💼 Администрация'], ['brain', '🧠 Коллективный разум'],
  ['members', '👥 Участники'], ['graph', '🕸 Граф'], ['opps', '🎯 Возможности'],
  ['market', '🛒 Маркетплейс'], ['exchange', '🔁 Биржа и сделки'], ['trust', '🔐 Доверие'],
  ['ventures', '🚀 Проекты'],
  ['moderation', '🛡 Модерация'],
  ['automation', '⚙️ Автоматизация'], ['analytics', '📈 Аналитика'], ['settings', '🔧 Настройки'],
],
    status: {
  draft: '📝 Не развёрнуто', deploying: '⏳ Развёртывается', deployed: '✅ Развёрнуто',
  partial: '⚠️ Развёрнуто частично', failed: '⛔ Ошибка развёртывания', archived: '🗄 В архиве',
},
    action: {
  create: ['➕ Создать', 'var(--green)'], update: ['✏️ Обновить', 'var(--orange)'],
  skip: ['· Без изменений', 'var(--hint)'], blocked: ['⛔ Прервано', 'var(--red)'],
},
    result: {create: '➕', update: '✏️', skip: '·', blocked: '⛔', failed: '❌'},
    op_st: {pending: '⏳ В очереди', running: '⚙️ Выполняется', done: '✅ Готово', partial: '⚠️ Частично',
                  failed: '⛔ Ошибка', cancelled: '✖️ Отменено', paused: '⏸ Пауза'},
    colors: [0x6FB9F0, 0xFFD67E, 0xCB86DB, 0x8EEE98, 0xFF93B2, 0xFB6F5F],
    lkinds: {'': 'обычный раздел', offer: 'предложения (/offer)', request: 'запросы (/request)',
                   job: 'вакансии (/job, /cv)', project: 'проекты (/project)', partnership: 'партнёрства (/partner)'},
  });
}


function _cbScreen(id, title) {
  let el = document.getElementById(id);
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = id;
  el.innerHTML =
    '<div class="hdr"><div class="back" onclick="cbBack()" role="button" tabindex="0" aria-label="Назад">←</div>' +
    `<div class="hdr-title" id="${id}-title">${esc(title)}</div></div>` +
    `<div class="sub-sb"><div id="${id}-body"><div class="spin-wrap"><div class="spin"></div></div></div></div>`;
  document.body.appendChild(el);
  return el;
}

function cbBack() {
  if (CB.opsTimer) { clearInterval(CB.opsTimer); CB.opsTimer = null; }
  back();
}

function _cbBody(id) { return document.getElementById(id + '-body'); }
function _cbErr(e, fb) { return '<div class="empty">' + esc(errRu(e, fb || 'Не удалось загрузить')) + '</div>'; }
function _cbBtn(label, onclick, kind) {
  return `<button type="button" class="btn${kind === 'sec' ? ' btn-sec' : ''}" style="margin:4px 4px 4px 0" onclick="${onclick}">${esc(label)}</button>`;
}
function _cbCard(inner) { return `<div class="card" style="margin:8px 16px;padding:12px">${inner}</div>`; }
function _cbHint(t) { return `<div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.45;margin:4px 0">${esc(t)}</div>`; }
function _cbDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString('ru-RU', {day: 'numeric', month: 'short'}) + ' ' +
    d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
}
function _cbVal(id) { const el = document.getElementById(id); return el ? el.value : ''; }
function _cbChk(id) { const el = document.getElementById(id); return !!(el && el.checked); }

// ═══ Главный экран: список сообществ и мастер создания ══════════════════════

async function openCommunityBuilder() {
  _cbScreen('s-cb', '🏛 Конструктор сообществ');
  push('s-cb');
  await cbLoadOverview();
}

async function cbLoadOverview() {
  const body = _cbBody('s-cb');
  try {
    CB.overview = await api('/api/miniapp/cb/overview');
  } catch (e) { body.innerHTML = _cbErr(e); return; }
  const o = CB.overview = Object.assign({communities: [], templates: [], kinds: {}}, CB.overview || {});
  o.communities = o.communities || []; o.templates = o.templates || [];
  const tile = document.getElementById('m-cb-val');
  if (tile) tile.textContent = o.communities.length ? `${o.communities.length} ${plural(o.communities.length, 'сообщество', 'сообщества', 'сообществ')}` : '';
  let h = _cbCard(
    '<div style="font-weight:600;margin-bottom:6px">Community Builder</div>' +
    _cbHint('Выберите свою группу, примените шаблон — например, Infragram Society — настройте разделы и запустите развёртывание. ' +
            'Бот создаст темы, иконки, описания, стартовые материалы, правила, навигацию, закрепы, приветствие и модерацию. ' +
            'Повторный запуск не создаёт дублей: он только обновляет изменённое.') +
    _cbBtn('➕ Новое сообщество', 'cbWizardStart()') +
    _cbBtn('⚙️ Мои каналы и чаты', 'openChannels()', 'sec') +
    _cbHint('Настройки существующих каналов и чатов открываются в общем списке ресурсов.'));
  h += '<div class="sec">Ваши сообщества</div><div class="lst">';
  if (!o.communities.length) h += '<div class="empty">Пока нет сообществ. Нажмите «Новое сообщество».</div>';
  for (const c of o.communities) {
    const pend = (c.pending_listings || 0) + (c.pending_drafts || 0);
    h += `<div class="row tap" onclick="${UI.call('openCbCommunity', c.id)}"><div class="row-body">` +
      `<div class="row-title">${esc(c.title)}${(c.langs || []).length ? ' ' + esc((c.langs || []).map(_cbFlag).join('')) : ''}</div>` +
      `<div class="row-sub">${esc(_cbk().status[c.status] || c.status)} · разделов ${c.sections} · участников ${c.members}` +
      (pend ? ` · <span style="color:var(--orange)">ждут решения: ${pend}</span>` : '') + '</div></div>' +
      '<div class="row-arr">›</div></div>';
  }
  h += '</div>';
  body.innerHTML = h;
}

function cbWizardStart() {
  CB.wizard = {step: 1, chat: '', check: null, template: 'infragram_society',
               lang: (CB.overview || {}).default_lang || 'ru', mode: 'auto', account: ''};
  cbWizardRender();
}
function cbWizardMode(m) { CB.wizard.mode = m; CB.wizard.check = null; cbWizardRender(); }

function _cbAddBotLink() {
  const u = (CB.overview || {}).bot_username;
  if (!u) return '';
  const rights = 'change_info+delete_messages+restrict_members+invite_users+pin_messages+manage_topics';
  return `https://t.me/${encodeURIComponent(u)}?startgroup=cb&admin=${rights}`;
}

function cbWizardRender() {
  const w = CB.wizard, o = CB.overview || {};
  const body = _cbBody('s-cb');
  let h = '';
  if (w.step === 1) {
    h += _cbCard('<div style="font-weight:600">Шаг 1 из 3 — группа</div>' +
      '<div class="filter-chips" style="flex-wrap:wrap;padding:6px 0">' +
      `<div class="chip${w.mode === 'auto' ? ' on' : ''}" onclick="${UI.call('cbWizardMode', 'auto')}">✨ Создать за меня</div>` +
      `<div class="chip${w.mode === 'existing' ? ' on' : ''}" onclick="${UI.call('cbWizardMode', 'existing')}">📎 Своя группа</div></div>` +
      (w.mode === 'auto'
        ? _cbHint('Бот создаст супергруппу вашим аккаунтом, включит «Темы» и сам станет администратором с нужными правами. '
                  + 'Группу вы выберете на шаге 3. Создание запускается только по вашему подтверждению.')
        : _cbHint('Нужна ваша супергруппа с включёнными «Темами», где бот назначен администратором с правами: '
                  + (o.required_rights || []).join(', ') + '.')));
    if (w.mode === 'auto') {
      h += _cbCard(_cbBtn('Дальше → шаблон', 'cbWizardStep(2)'));
    } else {
      if (_cbAddBotLink()) {
        h += _cbCard(`<a class="btn btn-sec" style="display:inline-block;margin:2px 0" href="${esc(_cbAddBotLink())}" target="_blank" rel="noopener">➕ Добавить бота в группу с нужными правами</a>`);
      }
      if ((o.candidates || []).length) {
        h += '<div class="sec">Группы, где бот уже администратор</div><div class="lst">';
        o.candidates.forEach((c, i) => {
          h += `<div class="row tap" onclick="${UI.call('cbWizardPick', i)}"><div class="row-body">` +
            `<div class="row-title">${esc(c.title || 'Группа')}</div><div class="row-sub">${c.username ? '@' + esc(c.username) : esc(String(c.chat_id))}</div></div><div class="row-arr">›</div></div>`;
        });
        h += '</div>';
      }
      h += _cbCard('<div style="font-weight:600;margin-bottom:6px">Или укажите группу</div>' +
        `<input id="cbw-chat" class="inp" placeholder="@username, ссылка t.me/… или id -100…" value="${esc(w.chat)}">` +
        _cbBtn('🔍 Проверить группу', 'cbWizardCheck()'));
      if (w.check) h += _cbCheckHtml(w.check);
      if (w.check && w.check.chat_id && w.check.owner_is_admin !== false) {
        h += _cbCard(_cbBtn('Дальше → шаблон', 'cbWizardStep(2)') +
          (w.check.ok ? '' : _cbHint('Можно продолжить и исправить права позже — перед развёртыванием группа проверяется ещё раз.')));
      }
    }
  } else if (w.step === 2) {
    h += _cbCard('<div style="font-weight:600">Шаг 2 из 3 — шаблон</div>' +
      _cbHint('Шаблон — стартовая конфигурация: разделы, правила, приветствие и материалы. Всё можно изменить после.'));
    h += '<div class="lst">';
    (o.templates || []).forEach((t, i) => {
      const on = t.key === w.template;
      h += `<div class="row tap" onclick="${UI.call('cbWizardTpl', i)}" style="${on ? 'background:var(--sel,rgba(80,140,255,.12))' : ''}"><div class="row-body">` +
        `<div class="row-title">${on ? '✅ ' : ''}${esc(t.title)}</div>` +
        `<div class="row-sub">${esc(t.kind_label)} · разделов ${t.sections}${t.builtin ? '' : ' · ваш шаблон'}<br>${esc(t.description)}</div></div></div>`;
    });
    h += '</div>';
    const tl = ((o.templates || []).find(x => x.key === w.template) || {}).lang || 'ru';
    h += '<div class="sec">🌐 Язык сообщества</div>' + _cbCard(
      _cbHint('На этом языке будут названия тем, описания, правила, навигация, команды бота и материалы ИИ. ' +
              'Позже можно добавить темы на других языках — во вкладке «Структура».') +
      '<div class="filter-chips" style="flex-wrap:wrap;padding:4px 0">' +
      _cbLangs().map(l => `<div class="chip${w.lang === l.code ? ' on' : ''}" onclick="${UI.call('cbWizardLang', l.code)}">${esc(l.flag + ' ' + l.label)}</div>`).join('') + '</div>' +
      (w.lang !== tl ? _cbHint(`Шаблон написан на языке «${_cbLangLabel(tl)}» — ИИ переведёт его при создании, это займёт до пары минут.`) : ''));
    h += _cbCard(_cbBtn('← Назад', 'cbWizardStep(1)', 'sec') + _cbBtn('Дальше →', 'cbWizardStep(3)'));
  } else {
    const t = (o.templates || []).find(x => x.key === w.template) || {};
    let inner = '<div style="font-weight:600">Шаг 3 из 3 — параметры</div>' +
      _cbHint('Название и описание группы можно оставить из шаблона.') +
      `<div style="margin-top:8px">Название группы</div><input id="cbw-title" class="inp" maxlength="128" placeholder="${esc(t.title || '')}">` +
      `<div style="margin-top:8px">Описание группы</div><textarea id="cbw-desc" class="inp" maxlength="255" rows="3" placeholder="из шаблона"></textarea>`;
    if (w.mode === 'auto') {
      const accs = o.accounts || [];
      inner += '<div style="margin-top:10px">Каким аккаунтом создать группу</div>';
      if (!accs.length) {
        inner += _cbHint('⚠️ Нет активного аккаунта. Добавьте аккаунт в разделе «Аккаунты» — им бот создаст группу.');
      } else {
        inner += `<select id="cbw-acc" class="inp"><option value="">авто — выберу здоровый аккаунт</option>` +
          accs.map(a => `<option value="${a.id}"${String(w.account) === String(a.id) ? ' selected' : ''}>${esc(a.label)}</option>`).join('') + '</select>';
      }
      inner += '<div style="margin-top:10px">' + _cbBtn('← Назад', 'cbWizardStep(2)', 'sec') +
        (accs.length ? _cbBtn('🚀 Создать группу и развернуть', 'cbWizardCreateAuto()') : '') + '</div>' +
        _cbHint('Аккаунт создаст супергруппу, бот станет администратором, затем запустится развёртывание. Это необратимо и делается только сейчас, по этой кнопке.');
    } else {
      inner += '<div style="margin-top:10px">' + _cbBtn('← Назад', 'cbWizardStep(2)', 'sec') + _cbBtn('✅ Создать сообщество', 'cbWizardCreate()') + '</div>' +
        _cbHint('После создания откроется рабочее пространство: проверьте структуру, посмотрите предпросмотр и запустите развёртывание.');
    }
    h += _cbCard(inner);
  }
  body.innerHTML = h;
}

function cbWizardStep(n) { CB.wizard.step = n; cbWizardRender(); }
function cbWizardLang(code) { CB.wizard.lang = code; cbWizardRender(); }
function cbWizardTpl(i) { CB.wizard.template = CB.overview.templates[i].key; cbWizardRender(); }
function cbWizardPick(i) {
  const c = CB.overview.candidates[i];
  CB.wizard.chat = String(c.chat_id);
  cbWizardCheck();
}

function _cbCheckHtml(c) {
  if (!c) return '';
  let h = `<div style="font-weight:600">${c.ok ? '✅ Группа готова' : '⚠️ Нужно исправить'}</div>`;
  if (c.title) h += `<div>${esc(c.title)}${c.username ? ' · @' + esc(c.username) : ''}</div>`;
  if (c.chat_id) h += `<div style="font-size:var(--fs-sm);color:var(--hint)">Темы: ${c.is_forum ? 'включены' : 'выключены'}</div>`;
  for (const p of c.problems || []) h += `<div style="color:var(--orange);margin-top:4px">• ${esc(p)}</div>`;
  return _cbCard(h);
}

async function cbWizardCheck() {
  const inp = document.getElementById('cbw-chat');
  if (inp && inp.value.trim()) CB.wizard.chat = inp.value.trim();
  if (!CB.wizard.chat) { toast('Укажите группу'); return; }
  toast('Проверяю группу…');
  try {
    CB.wizard.check = await api('/api/miniapp/cb/inspect', {method: 'POST', body: JSON.stringify({chat: CB.wizard.chat})});
  } catch (e) { CB.wizard.check = {ok: false, problems: [errRu(e, 'Проверка не удалась')]}; }
  cbWizardRender();
}

async function cbWizardCreate() {
  const w = CB.wizard;
  if (w.busy) return;
  const t = ((CB.overview || {}).templates || []).find(x => x.key === w.template) || {};
  if (w.lang && w.lang !== (t.lang || 'ru')) toast('🌐 Перевожу шаблон на язык «' + _cbLangLabel(w.lang) + '» — до пары минут…');
  w.busy = true;
  try {
    const r = await api('/api/miniapp/cb/community', {method: 'POST', body: JSON.stringify({
      chat: w.check && w.check.chat_id ? String(w.check.chat_id) : w.chat, template_key: w.template,
      lang: w.lang || '',
      title: _cbVal('cbw-title').trim(), description: _cbVal('cbw-desc').trim() || null})});
    CB.wizard = null;
    toast('✅ Сообщество создано');
    await cbLoadOverview();
    openCbCommunity(r.community.id, 'deploy');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось создать')); }
  finally { if (CB.wizard) CB.wizard.busy = false; }
}

async function cbWizardCreateAuto() {
  const w = CB.wizard;
  if (w.busy) return;
  w.account = _cbVal('cbw-acc');
  const title = _cbVal('cbw-title').trim();
  if (!await askConfirm('Создать супергруппу вашим аккаунтом и ввести бота администратором? '
      + 'Это реальное создание группы в Telegram, его нельзя отменить. Сразу после — развёртывание.')) return;
  w.busy = true;
  toast('🏛 Создаю группу — это займёт до пары минут…');
  try {
    await api('/api/miniapp/cb/create_group', {method: 'POST', body: JSON.stringify({
      template_key: w.template, lang: w.lang || '',
      title: title, description: _cbVal('cbw-desc').trim() || null,
      account_id: w.account || null})});
    CB.wizard = null;
    toast('🚀 Запущено: создание группы и развёртывание. Прогресс — в списке операций.');
    await cbLoadOverview();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось запустить создание')); }
  finally { if (CB.wizard) CB.wizard.busy = false; }
}

// ═══ Рабочее пространство сообщества ═══════════════════════════════════════

async function openCbCommunity(id, tab) {
  _cbScreen('s-cbc', '🏛 Сообщество');
  push('s-cbc');
  CB.tab = tab || 'dash';
  CB.preview = null; CB.force = []; CB.secOpen = -1;
  await cbLoadCommunity(id);
}

async function cbLoadCommunity(id) {
  const body = _cbBody('s-cbc');
  try {
    const d = await api('/api/miniapp/cb/community/' + Number(id));
    CB.com = d.community; CB.permLabels = d.permission_labels; CB.ledger = d.ledger_stats;
    if (d.langs) CB.langs = d.langs;
    CB.cfg = JSON.parse(JSON.stringify(CB.com.config)); CB.dirty = false; CB.preview = null; CB.force = [];
  } catch (e) { body.innerHTML = _cbErr(e); return; }
  const t = document.getElementById('s-cbc-title');
  if (t) t.textContent = '🏛 ' + CB.com.title;
  cbRender();
}

function cbTab(k) { CB.tab = k; cbRender(); }

function cbRender() {
  const body = _cbBody('s-cbc');
  const primary = [['dash', 'Обзор'], ['structure', 'Настройки'], ['brain', 'Знания'], ['ai', 'Контент']];
  const chips = '<div class="filter-chips" style="padding:8px 16px;gap:4px;flex-wrap:wrap">' +
    primary.map(([k, label]) => '<button type="button" class="chip' + (CB.tab === k ? ' on' : '') +
      '" style="flex:1;min-height:44px;padding:6px" onclick="' + UI.call('cbTab', k) + '">' + esc(label) + '</button>').join('') +
    '<select class="inp" aria-label="Все разделы сообщества" style="width:100%;margin:4px 0 0" onchange="cbTab(this.value)">' +
    '<option value="' + esc(CB.tab) + '">Ещё разделы…</option>' +
    _cbk().tabs.filter(([k]) => !primary.some(([p]) => p === k)).map(([k,label]) =>
      '<option value="' + esc(k) + '"' + (CB.tab === k ? ' selected' : '') + '>' + esc(label) + '</option>').join('') +
    '</select></div>';
  body.innerHTML = chips + '<div id="cb-pane"><div class="spin-wrap"><div class="spin"></div></div></div>';
  if (CB.opsTimer && CB.tab !== 'deploy' && CB.tab !== 'automation') { clearInterval(CB.opsTimer); CB.opsTimer = null; }
  switch (CB.tab) {
    case 'deploy': return cbPaneDeploy();
    case 'structure': return cbPaneStructure();
    case 'templates': return cbPaneTemplates();
    case 'content': return cbPaneContent();
    case 'ai': return cbPaneAi();
    case 'members': return cbPaneMembers();
    case 'graph': return cbPaneGraph();
    case 'agents': return cbPaneAgents();
    case 'brain': return cbPaneBrain();
    case 'opps': return cbPaneOpps();
    case 'market': return cbPaneMarket();
    case 'exchange': return cbPaneExchange();
    case 'trust': return cbPaneTrust();
    case 'ventures': return cbPaneVentures();
    case 'moderation': return cbPaneModeration();
    case 'automation': return cbPaneAutomation();
    case 'analytics': return cbPaneAnalytics();
    case 'settings': return cbPaneSettings();
    default: return cbPaneDash();
  }
}

function _cbPane(h) { const p = document.getElementById('cb-pane'); if (p) p.innerHTML = h; }
function _cbPath(p) { return '/api/miniapp/cb/community/' + Number(CB.com.id) + p; }
function _cbSections() { return (CB.cfg.sections || []); }
function _cbSecLabel(key) {
  const s = _cbSections().find(x => x.key === key);
  return s ? `${s.emoji || ''} ${s.title}`.trim() : (key || 'General');
}
function _cbSecOptions(sel, withEmpty) {
  return (withEmpty ? `<option value="">— общий раздел —</option>` : '') +
    _cbSections().filter(s => s.enabled !== false).map(s =>
      `<option value="${esc(s.key)}"${s.key === sel ? ' selected' : ''}>${esc(_cbSecLabel(s.key))}</option>`).join('');
}

// ── Обзор ───────────────────────────────────────────────────────────────────
// Единственный следующий шаг: чтобы владелец всегда знал, что делать дальше,
// а не искал нужную вкладку среди восемнадцати. Чистая функция (состояние +
// аналитика → один шаг) — её проверяет tests/test_community_builder_next_step.py.
function _cbNextStep(c, st) {
  const info = (c && c.chat_info) || {};
  const m = (st && st.members) || {};
  const problems = info.problems || [];
  if (c && (c.status === 'draft' || !c.last_deploy_at)) {
    return {icon: '🚀', title: 'Следующий шаг: развернуть сообщество',
      text: 'Структура готова. Разверните её — в группе создадутся темы, правила и стартовые материалы.',
      btn: '🚀 Развернуть', fn: "cbTab('deploy')"};
  }
  if (problems.length) {
    return {icon: '⚠️', title: 'Следующий шаг: устранить проблемы группы',
      text: problems[0], btn: '🔄 Проверить группу', fn: "cbTab('deploy')"};
  }
  if ((m.members ?? 0) <= 1) {
    return {icon: '👥', title: 'Следующий шаг: пригласить участников',
      text: 'Сообщество развёрнуто. Пригласите первых участников — без людей разделы и материалы не оживут.',
      btn: '👥 Участники', fn: "cbTab('members')"};
  }
  if (st && (st.inactive_sections || []).length) {
    return {icon: '✨', title: 'Следующий шаг: оживить разделы',
      text: `${st.inactive_sections.length} раздел(ов) без активности за 30 дней. Добавьте материалы или запустите ИИ-контент.`,
      btn: '✨ Контент', fn: "cbTab('ai')"};
  }
  return {icon: '✅', title: 'Всё идёт хорошо',
    text: 'Сообщество развёрнуто и активно. Загляните в «Контент» и «Знания», чтобы поддерживать его живым.',
    btn: null, fn: null};
}

async function cbPaneDash() {
  const c = CB.com, r = c.last_result || {}, info = c.chat_info || {};
  let st = null;
  try { st = await api(_cbPath('/analytics?days=30')); } catch (e) { st = null; }
  const m = (st && st.members) || {};
  const ns = _cbNextStep(c, st);
  let h = _cbCard(`<div style="display:flex;gap:10px;align-items:flex-start">` +
    `<div style="font-size:22px;line-height:1">${ns.icon}</div><div style="flex:1">` +
    `<div style="font-weight:600">${esc(ns.title)}</div>` +
    `<div style="color:var(--hint);font-size:var(--fs-sm);margin-top:2px">${esc(ns.text)}</div>` +
    (ns.btn ? `<div style="margin-top:8px">${_cbBtn(ns.btn, ns.fn)}</div>` : '') +
    `</div></div>`);
  h += UI.stats([
    {ico: '👥', label: 'Участников', value: m.members ?? null, sub: m.new_7d ? `+${m.new_7d} за неделю` : ''},
    {ico: '💬', label: 'Активных за 7 дней', value: m.active_7d ?? null},
    {ico: '✅', label: 'Верифицировано', value: m.verified ?? null, sub: m.profiles ? `профилей: ${m.profiles}` : ''},
    {ico: '🛒', label: 'Ждут проверки', value: (st && st.listings && st.listings.pending) ?? null, fn: 'cbTab', args: ['market']},
  ]);
  h += _cbCard(`<div style="font-weight:600">${esc(_cbk().status[c.status] || c.status)}</div>` +
    `<div>${esc(info.title || c.title)}${info.username ? ' · @' + esc(info.username) : ''}</div>` +
    (c.last_deploy_at ? `<div style="color:var(--hint);font-size:var(--fs-sm)">Последнее развёртывание: ${_cbDate(c.last_deploy_at)}</div>` : '') +
    (r.summary ? `<div style="margin-top:6px">${esc(r.summary)}</div>` : '') +
    ((info.problems || []).length ? (info.problems || []).map(p => `<div style="color:var(--orange)">• ${esc(p)}</div>`).join('') : '') +
    '<div style="margin-top:8px">' + _cbBtn('🚀 Развёртывание', "cbTab('deploy')") + _cbBtn('✏️ Настроить сообщество', "cbTab('structure')", 'sec') + '</div>');
  if (st && (st.structure_tips || []).length) {
    h += '<div class="sec">Подсказки ИИ-менеджера</div>' + st.structure_tips.map(s => _cbCard(esc(s))).join('');
  }
  if (st && (st.inactive_sections || []).length) {
    h += '<div class="sec">Неактивные разделы (30 дней)</div><div class="lst">' +
      st.inactive_sections.map(s => `<div class="row"><div class="row-body"><div class="row-title">${esc(s.title)}</div></div></div>`).join('') + '</div>';
  }
  _cbPane(h);
}

// ── Развёртывание ───────────────────────────────────────────────────────────
function cbPaneDeploy() {
  const parts = (CB.overview && CB.overview.parts) || {};
  let h = _cbCard('<div style="font-weight:600;margin-bottom:6px">Что развернуть</div>' +
    _cbHint('Без отметок — всё. Отметьте части для выборочного развёртывания или обновления.') +
    Object.entries(parts).map(([k, l]) =>
      `<label class="chk-row" style="display:flex;gap:8px;align-items:center;padding:4px 0"><input type="checkbox" ${CB.parts.includes(k) ? 'checked' : ''} onchange="${UI.call('cbTogglePart', k)}"> ${esc(l)}</label>`).join('') +
    '<div style="margin-top:8px">' + _cbBtn('👁 Предпросмотр', 'cbPreview()', 'sec') + _cbBtn(CB.com.status === 'draft' ? '🚀 Развернуть' : '✅ Применить изменения', 'cbDeploy()') + _cbBtn('🔄 Проверить группу', 'cbRecheck()', 'sec') + '</div>' +
    (CB.dirty ? '<div style="color:var(--orange);margin-top:6px">Есть несохранённые изменения структуры — сохраните их во вкладке «Структура».</div>' : ''));
  if (CB.preview) {
    const cnt = CB.preview.counts || {};
    h += `<div class="sec">Предпросмотр: создать ${cnt.create || 0}, обновить ${cnt.update || 0}, без изменений ${cnt.skip || 0}${cnt.blocked ? ', прервано ' + cnt.blocked : ''}</div><div class="lst">`;
    for (const it of CB.preview.items) {
      if (it.action === 'skip' && CB.preview.items.length > 40 && !CB.showSkip) continue;
      const [lbl, col] = _cbk().action[it.action] || [it.action, ''];
      const forced = CB.force.includes(it.key);
      h += `<div class="row"><div class="row-body"><div class="row-title">${esc(it.label)}</div>` +
        `<div class="row-sub"><span style="color:${col}">${esc(lbl)}</span> · ${esc(it.reason)} · ${esc(it.part_label)}` +
        (it.action === 'blocked' ? `<br><label class="chk-row"><input type="checkbox" ${forced ? 'checked' : ''} onchange="cbToggleForce(${CB.preview.items.indexOf(it)})"> пересоздать (проверьте, что в группе нет такого элемента)</label>` : '') +
        '</div></div></div>';
    }
    if (!CB.showSkip && CB.preview.items.length > 40 && cnt.skip) h += `<div class="row tap" onclick="cbShowSkip()"><div class="row-body"><div class="row-sub">Показать элементы без изменений (${cnt.skip})</div></div></div>`;
    h += '</div>';
  }
  h += '<div class="sec">Операции сообщества</div><div class="lst" id="cb-ops"><div class="spin-wrap"><div class="spin"></div></div></div>';
  const r = CB.com.last_result || {};
  if ((r.items || []).length) {
    h += '<div class="sec">Отчёт последнего прогона</div><div class="lst">' + r.items.filter(i => i.result !== 'skip').map(i =>
      `<div class="row"><div class="row-body"><div class="row-title">${_cbk().result[i.result] || ''} ${esc(i.label)}</div><div class="row-sub">${esc(i.note || '')}</div></div></div>`).join('') + '</div>';
  }
  _cbPane(h);
  cbLoadOps();
  if (!CB.opsTimer) CB.opsTimer = setInterval(() => cbLoadOps(), 4000);
}

function cbShowSkip() { CB.showSkip = true; cbPaneDeploy(); }
function cbTogglePart(k) {
  CB.parts = CB.parts.includes(k) ? CB.parts.filter(x => x !== k) : CB.parts.concat([k]);
  CB.preview = null; CB.force = [];
}
function cbToggleForce(i) {
  const k = CB.preview.items[i].key;
  CB.force = CB.force.includes(k) ? CB.force.filter(x => x !== k) : CB.force.concat([k]);
}

async function cbPreview() {
  if (CB.dirty) { await cbReviewChanges(); return; }
  const cid = Number(CB.com.id), scope = _editorAuth(), revision = CB.configRevision || 0;
  const parts = JSON.stringify(CB.parts), force = JSON.stringify(CB.force);
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth() &&
    (CB.configRevision || 0) === revision && parts === JSON.stringify(CB.parts) && force === JSON.stringify(CB.force);
  try {
    const preview = await api('/api/miniapp/cb/community/' + cid + '/preview',
      {method:'POST', body:JSON.stringify({only:CB.parts,force_keys:CB.force}), editorScope:scope,editorActive:active});
    if (!active()) return;
    CB.preview = preview; CB.showSkip = false;
    if (CB.tab === 'deploy') cbPaneDeploy();
  } catch(e) { if(active()) toast('⚠️ ' + errRu(e, 'Предпросмотр не удался')); }
}

async function cbDeploy() {
  if (CB.deployBusy || CB.configSaveBusy || CB.reviewBusy) return;
  if (CB.dirty || !CB.preview) { await cbReviewChanges(); return; }
  const cid = Number(CB.com.id), scope = _editorAuth(), preview = CB.preview;
  const body = JSON.stringify({only:CB.parts,force_keys:CB.force});
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth() && !CB.dirty && !CB.configSaveBusy && !CB.reviewBusy &&
    preview === CB.preview && body === JSON.stringify({only:CB.parts,force_keys:CB.force});
  const what = CB.parts.length ? 'выбранные части' : 'всю инфраструктуру';
  if (!await askConfirm('Применить ' + what + ' в группе «' + ((CB.com.chat_info || {}).title || CB.com.title) +
    '»? Существующие разделы и сообщения обновятся на месте.')) return;
  if (!active() || CB.deployBusy) return;
  CB.deployBusy = true;
  try {
    const r = await api('/api/miniapp/cb/community/' + cid + '/deploy',
      {method:'POST',body,editorScope:scope,editorActive:active});
    if (!active()) return;
    toast(r.already ? 'Развёртывание уже идёт' : '🚀 Изменения поставлены в очередь');
    CB.force = []; CB.preview = null;
    if (CB.tab === 'deploy') cbLoadOps();
  } catch(e) { if(active()) toast('⚠️ ' + errRu(e, 'Не удалось запустить')); }
  finally { CB.deployBusy = false; }
}

async function cbRecheck() {
  try {
    const c = await api(_cbPath('/recheck'), {method: 'POST', body: '{}'});
    CB.com.chat_info = c;
    toast(c.ok ? '✅ Группа готова к развёртыванию' : '⚠️ ' + (c.problems || []).join('; '));
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

async function cbLoadOps() {
  const el = document.getElementById('cb-ops');
  if (!el) { if (CB.opsTimer) { clearInterval(CB.opsTimer); CB.opsTimer = null; } return; }
  let d;
  try { d = await api(_cbPath('/ops')); } catch (e) { el.innerHTML = _cbErr(e); return; }
  const ops = d.ops || [];
  if (!ops.length) { el.innerHTML = '<div class="empty">Операций ещё не было</div>'; return; }
  const running = ops.some(o => o.status === 'pending' || o.status === 'running');
  el.innerHTML = ops.slice(0, 15).map(o => {
    const pct = o.total_items ? Math.round(100 * (o.done_items || 0) / o.total_items) : null;
    const _lbl = (typeof OP_RU !== 'undefined') ? OP_RU : {};
    const label = _lbl[o.op_type] || 'Операция';
    return `<div class="row tap" onclick="openOpDetail(${Number(o.id)})"><div class="row-body"><div class="row-title">${esc(label)} №${Number(o.id)}</div>` +
      `<div class="row-sub">${esc(_cbk().op_st[o.status] || o.status)}${pct !== null && o.status === 'running' ? ` · ${o.done_items}/${o.total_items} (${pct}%)` : ''} · ${_cbDate(o.created_at)}` +
      (o.summary ? `<br>${esc(o.summary)}` : '') + '</div></div><div class="row-arr">›</div></div>';
  }).join('') + (Number(d.total) > Math.min(15, ops.length) ? _cbHint(`Показаны последние ${Math.min(15, ops.length)} из ${Number(d.total)}. Остальные — в разделе «Операции».`) : '');
  // Прогон закончился — обновим статус и отчёт сообщества.
  if (CB._wasRunning && !running) { CB._wasRunning = false; await cbLoadCommunity(CB.com.id); return; }
  CB._wasRunning = running;
}

// ── Структура: визуальный редактор ─────────────────────────────────────────
// ── Языки ───────────────────────────────────────────────────────────────────
function _cbLangs() { return CB.langs || (CB.overview && CB.overview.langs) || []; }
function _cbLang(code) { return _cbLangs().find(l => l.code === code); }
function _cbFlag(code) { const l = _cbLang(code); return l ? l.flag : ''; }
function _cbLangLabel(code) { const l = _cbLang(code); return l ? `${l.flag} ${l.label}` : code; }
function _cbLangSelect(id, exclude) {
  return `<select id="${id}" class="inp">` + _cbLangs().filter(l => !(exclude || []).includes(l.code)).map(l =>
    `<option value="${l.code}">${esc(l.flag + ' ' + l.label)}</option>`).join('') + '</select>';
}

function _cbLangBlock() {
  const main = CB.cfg.lang || 'ru';
  const used = [main, ...new Set(_cbSections().filter(s => s.lang && s.enabled !== false).map(s => s.lang))];
  const secs = _cbSections().map((s, i) =>
    `<label class="chk-row" style="display:block;padding:2px 0"><input type="checkbox" id="cbv-${i}"> ${esc((s.emoji || '') + ' ' + s.title)}${s.lang ? ' · ' + esc(_cbLangLabel(s.lang)) : ''}</label>`).join('');
  return '<div class="sec">🌐 Языки</div>' + _cbCard(
    `<div>Язык сообщества: <b>${esc(_cbLangLabel(main))}</b>` +
    (used.length > 1 ? ` · темы на языках: ${esc(used.map(_cbLangLabel).join(', '))}` : '') + '</div>' +
    _cbHint('На языке сообщества — названия тем, описания, правила, навигация, команды бота и материалы ИИ. ' +
            'Перевод делает ИИ; ключи разделов не меняются, поэтому развёртывание обновит уже созданные темы и сообщения на месте, без дублей.') +
    '<div style="margin-top:6px">Перевести всё сообщество на</div>' + _cbLangSelect('cb-lang-all', [main]) +
    _cbBtn('🌐 Перевести сообщество', 'cbTranslateAll()', 'sec') +
    '<div style="margin-top:12px;font-weight:600">Темы на других языках</div>' +
    _cbHint('Копия выбранных разделов на другом языке — отдельная тема рядом с оригиналом, например «💬 General chat 🇬🇧». ' +
            'Участники с Telegram на этом языке увидят меню команд бота на нём же.') +
    _cbLangSelect('cb-lang-ver', [main]) +
    '<div style="margin:6px 0">' + _cbBtn('Выбрать все', 'cbVerAll(true)', 'sec') + _cbBtn('Снять все', 'cbVerAll(false)', 'sec') + '</div>' +
    secs + _cbBtn('➕ Добавить языковые версии', 'cbAddLangVersions()'));
}

function cbTitleTranslateHtml() {
  const entries = [{key:'*',title:CB.cfg?.group?.title||''}, ..._cbSections().map(s=>({key:s.key,title:s.title||''}))];
  return '<div class="sec">Названия на русском</div>' + _cbCard(
    '<div id="cb-title-translation">' + _cbHint('Перевести только выбранные названия сообщества и тем. Описания, тексты, правила и языковые настройки не меняются.') +
    '<details><summary style="min-height:46px;padding:8px 0;cursor:pointer">Выбрать названия (' + entries.length + ')</summary>' +
    entries.map(x=>'<label class="chk-row" style="display:flex;min-height:44px;overflow-wrap:anywhere"><input type="checkbox" data-title-select value="'+esc(x.key)+'"'+(x.title.trim()?' checked':' disabled')+'> '+esc((x.key==='*'?'Сообщество: ':'') + (x.title||'Без названия'))+'</label>').join('') + '</details>' +
    '<button class="btn btn-sec" type="button" data-title-preview style="min-height:46px">Перевести названия на русский</button>' +
    '<div data-title-status role="status" aria-live="polite"></div><div data-title-result style="overflow-wrap:anywhere"></div>' +
    '<button class="btn" type="button" data-title-apply disabled style="min-height:46px">Применить выбранные к черновику</button></div>');
}

function cbBindTitleTranslate() {
  const root=document.getElementById('cb-title-translation');
  if(!root) return;
  const cid=Number(CB.com?.id), scope=_editorAuth(), cfg=CB.cfg;
  const preview=root.querySelector('[data-title-preview]'), apply=root.querySelector('[data-title-apply]'),
    status=root.querySelector('[data-title-status]'), results=root.querySelector('[data-title-result]');
  let staged=null, busy=false;
  const mounted=()=>root.isConnected && document.getElementById('cb-title-translation')===root &&
    Number(CB.com?.id)===cid && CB.tab==='structure' && scope===_editorAuth() && CB.cfg===cfg;
  const selection=()=>Array.from(root.querySelectorAll('[data-title-select]:checked')).map(el=>{
    const s=el.value==='*'?cfg.group:cfg.sections.find(s=>s.key===el.value);
    return {key:el.value,title:String(s?.title||'').trim()};
  });
  const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
  const validTitle=(t,key)=>typeof t==='string' && t.trim()===t && t.length>0 &&
    Array.from(t).length<=(key==='*'?128:124) && !/[\x00-\x1f\x7f]/.test(t);
  const clear=()=>{staged=null;results.replaceChildren();apply.disabled=true;};
  for(const check of root.querySelectorAll('[data-title-select]'))check.addEventListener('change',()=>{
    clear();status.textContent='Выбор изменён. Переведите выбранные названия заново.';
  });
  preview.addEventListener('click',async()=>{
    if(!mounted()||busy)return;
    if(CB.translating||CB.configSaveBusy||CB.reviewBusy){status.textContent='Дождитесь завершения перевода, сохранения или проверки.';return;}
    const items=selection(), rev=CB.configRevision||0;clear();
    const current=()=>mounted()&&(CB.configRevision||0)===rev&&same(items,selection());
    if(!items.length||!items.every(x=>validTitle(x.title,x.key))){status.textContent='Выберите непустые названия допустимой длины.';return;}
    busy=true;preview.disabled=true;
    const task={};CB.titleTranslationTask=task;CB.translating=true;
    try{
      const consent=await askConfirm('Передать только '+items.length+' выбранных названий настроенным ИИ-провайдерам для перевода? Описания, правила и сообщения не передаются. Изменений в Telegram не будет.');
      if(!consent){if(current())status.textContent='Перевод отменён.';return;}
      if(!current()||CB.configSaveBusy||CB.reviewBusy){if(mounted())status.textContent='Черновик занят или изменён. Повторите перевод.';return;}
      status.textContent='ИИ переводит названия…';
      const r=await api('/api/miniapp/cb/community/'+cid+'/translate',{method:'POST',
        body:JSON.stringify({mode:'titles_ru',consent_ai:true,items}),editorScope:scope,editorActive:current});
      if(!current()||CB.configSaveBusy||CB.reviewBusy){if(mounted())status.textContent='Черновик занят или изменён. Повторите перевод.';return;}
      if(r?.ok!==true||!Array.isArray(r.items)||r.items.length!==items.length||
          !r.items.every((x,i)=>x && x.key===items[i].key && x.before===items[i].title && validTitle(x.after,x.key)))
        throw Error('Перевод не подтверждён.');
      staged={items,rows:r.items,rev};
      for(const [i,row] of r.items.entries()){
        const label=document.createElement('label');label.className='chk-row';label.style.display='block';label.style.padding='6px 0';
        const box=document.createElement('input');box.type='checkbox';box.checked=true;box.dataset.titleResult=String(i);
        label.append(box,document.createTextNode(' '+row.before+' → '+row.after));results.append(label);
      }
      status.textContent='Проверьте русский вариант. Ничего не сохранено.';
      apply.disabled=false;
    }catch(e){if(current())status.textContent=errRu(e,'Не удалось перевести названия');}
    finally{busy=false;if(CB.titleTranslationTask===task){CB.titleTranslationTask=null;CB.translating=false;}if(mounted()){preview.disabled=false;if(!current()){clear();status.textContent='Черновик изменился. Переведите названия заново.';}}}
  });
  apply.addEventListener('click',()=>{
    if(!mounted()||busy||!staged)return;
    if(CB.translating||CB.configSaveBusy||CB.reviewBusy){status.textContent='Дождитесь завершения текущего действия.';return;}
    if((CB.configRevision||0)!==staged.rev||!same(staged.items,selection())){
      clear();status.textContent='Черновик изменился. Переведите названия заново.';return;
    }
    const chosen=Array.from(results.querySelectorAll('[data-title-result]:checked')).map(el=>staged.rows[Number(el.dataset.titleResult)]);
    if(!chosen.length){status.textContent='Выберите хотя бы одно название.';return;}
    if(!chosen.every(row=>row&&validTitle(row.after,row.key)&&(row.key==='*'||cfg.sections.some(s=>s.key===row.key))))return;
    for(const row of chosen){const dest=row.key==='*'?cfg.group:cfg.sections.find(s=>s.key===row.key);dest.title=row.after;}
    _cbMark();cbPaneStructure();toast('Названия обновлены в черновике. Проверьте и сохраните изменения.');
  });
}

function cbVerAll(on) { _cbSections().forEach((s, i) => { const el = document.getElementById('cbv-' + i); if (el) el.checked = on; }); }

async function _cbTranslate(body, busyText) {
  if (CB.translating) { toast('Перевод уже идёт…'); return null; }
  CB.translating = true;
  toast(busyText);
  try {
    return await api(_cbPath('/translate'), {method: 'POST', body: JSON.stringify(Object.assign({config: CB.cfg}, body))});
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось перевести')); return null; }
  finally { CB.translating = false; }
}

function _cbTranslated(r, msg) {
  if (!r) return;
  CB.cfg = r.config; CB.secOpen = -1; _cbMark(); cbPaneStructure();
  toast(msg + ' Проверьте тексты и нажмите «Сохранить структуру», затем «Развёртывание».');
}

async function cbTranslateAll() {
  const lang = _cbVal('cb-lang-all');
  if (!lang) return;
  if (!await askConfirm(`Перевести всё сообщество на язык «${_cbLangLabel(lang)}» и сделать его основным? Разделы со своим языком останутся как есть. В группе ничего не изменится до развёртывания.`)) return;
  const r = await _cbTranslate({mode: 'all', lang}, '🌐 ИИ переводит сообщество — до пары минут…');
  _cbTranslated(r, `✅ Переведено: ${r ? r.lang_label : ''}.`);
}

async function cbAddLangVersions() {
  const lang = _cbVal('cb-lang-ver');
  const keys = _cbSections().filter((s, i) => _cbChk('cbv-' + i)).map(s => s.key);
  if (!lang) return;
  if (!keys.length) { toast('Отметьте разделы, для которых нужна языковая версия'); return; }
  const r = await _cbTranslate({mode: 'versions', lang, keys}, `🌐 ИИ готовит ${keys.length} ${plural(keys.length, 'тему', 'темы', 'тем')} на языке «${_cbLangLabel(lang)}»…`);
  _cbTranslated(r, `✅ Добавлено тем: ${r ? (r.added || []).length : 0}.`);
}

async function cbSetSecLang(i, lang) {
  const s = CB.cfg.sections[i];
  const before = s.lang || CB.cfg.lang || 'ru', after = lang || CB.cfg.lang || 'ru';
  const hasText = !!(s.title || s.description || (s.posts || []).length);
  if (before !== after && hasText &&
      await askConfirm(`Перевести тексты раздела «${s.title}» на язык «${_cbLangLabel(after)}»? «Нет» — только сменить язык, тексты останутся как есть.`)) {
    const r = await _cbTranslate({mode: 'section', key: s.key, lang: after}, '🌐 ИИ переводит раздел…');
    if (r) {
      const open = i;
      _cbTranslated(r, '✅ Раздел переведён.');
      if (!lang) { CB.cfg.sections[open].lang = ''; }
      CB.secOpen = open; cbPaneStructure();
      return;
    }
  }
  s.lang = lang; _cbMark(); cbPaneStructure();
}

function _cbMark() { CB.dirty = true; CB.configRevision = (CB.configRevision || 0) + 1; CB.preview = null; CB.force = []; const b = document.getElementById('cb-save-bar'); if (b) b.style.display = ''; }

async function cbReviewChanges() {
  if (CB.reviewBusy || CB.configSaveBusy) return;
  CB.reviewBusy = true;
  const cid = Number(CB.com.id), scope = _editorAuth(), revision = CB.configRevision || 0;
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth();
  try {
    if (CB.dirty) {
      const r = await api('/api/miniapp/cb/community/' + cid + '/config',
        {method:'PUT', body:JSON.stringify({config:CB.cfg}), editorScope:scope, editorActive:active});
      if (!active()) return;
      CB.com.config = r.config;
      if ((CB.configRevision || 0) !== revision) { toast('Есть новые правки. Проверьте их повторно.'); return; }
      CB.cfg = JSON.parse(JSON.stringify(r.config)); CB.dirty = false; CB.preview = null; CB.force = [];
    }
    CB.preview = null; CB.force = [];
    const parts = JSON.stringify(CB.parts);
    const preview = await api('/api/miniapp/cb/community/' + cid + '/preview',
      {method:'POST', body:JSON.stringify({only:CB.parts,force_keys:[]}), editorScope:scope,editorActive:active});
    if (!active() || (CB.configRevision || 0) !== revision || parts !== JSON.stringify(CB.parts)) return;
    CB.preview = preview;
    cbTab('deploy');
  } catch (e) { if (active()) toast('⚠️ ' + errRu(e, 'Не удалось проверить изменения')); }
  finally { CB.reviewBusy = false; }
}

function cbPaneStructure() {
  const c = CB.cfg, g = c.group || {}, w = c.welcome || {};
  let h = `<div id="cb-save-bar" style="position:sticky;top:0;z-index:5;padding:8px 16px;background:var(--bg)">` +
    _cbBtn('💾 Сохранить', 'cbSaveConfig()') + _cbBtn('👁 Проверить изменения', 'cbReviewChanges()', 'sec') + _cbBtn('Отменить', 'cbDiscard()', 'sec') + '</div>';
  h += cbTitleTranslateHtml() + _cbLangBlock();
  h += '<div class="sec">Группа</div>' + _cbCard(
    'Название<input class="inp" maxlength="128" value="' + esc(g.title || '') + '" oninput="cbSetGroup(\'title\', this.value)">' +
    '<div style="margin-top:8px">Описание (до 255 символов)</div><textarea class="inp" rows="3" maxlength="255" oninput="cbSetGroup(\'description\', this.value)">' + esc(g.description || '') + '</textarea>' +
    '<div style="margin-top:8px">Аватар</div><select class="inp" onchange="cbSetAvatar(this.value)">' +
    [['keep', 'не менять'], ['generate', 'сгенерировать по названию'], ['upload', 'своя картинка']].map(([v, l]) =>
      `<option value="${v}"${(g.avatar || {}).mode === v ? ' selected' : ''}>${l}</option>`).join('') + '</select>' +
    ((g.avatar || {}).mode === 'upload' ? `<input type="file" accept="image/*" onchange="cbUploadAvatar(this)" style="margin-top:6px">` +
      ((g.avatar || {}).url ? `<div style="font-size:var(--fs-sm);color:var(--hint)">Загружено ✅</div>` : '') : ''));
  h += '<div class="sec">Разделы-темы</div>' + _cbHint('Порядок, названия, иконки, правила и стартовые материалы. Отключённый раздел не разворачивается.');
  h += '<div class="lst">';
  _cbSections().forEach((s, i) => {
    const open = CB.secOpen === i;
    h += `<div class="row" style="flex-wrap:wrap"><div class="row-body tap" onclick="cbSecToggle(${i})">` +
      `<div class="row-title" style="${s.enabled === false ? 'opacity:.5' : ''}">${esc((s.emoji || '') + ' ' + s.title)}${s.general ? ' · General' : ''}${s.closed ? ' 🔒' : ''}${s.lang ? ' · ' + esc(_cbLangLabel(s.lang)) : ''}</div>` +
      `<div class="row-sub">${esc(s.description || s.purpose || '')}<br>материалов: ${(s.posts || []).length}${s.listing_kind ? ' · ' + esc(_cbk().lkinds[s.listing_kind]) : ''}</div></div>` +
      `<div style="display:flex;gap:4px"><span class="ui-btn" onclick="cbSecMove(${i},-1)">↑</span><span class="ui-btn" onclick="cbSecMove(${i},1)">↓</span></div>`;
    if (open) h += '<div style="width:100%">' + _cbSecEditor(s, i) + '</div>';
    h += '</div>';
  });
  h += '</div>' + _cbCard(_cbBtn('➕ Добавить раздел', 'cbSecAdd()', 'sec'));
  h += '<details class="cb-advanced"><summary style="padding:12px 16px;min-height:44px;cursor:pointer">Правила сообщества</summary>' + _cbCard(
    `<textarea class="inp" rows="10" oninput="cbSetRoot('rules', this.value)">${esc(c.rules || '')}</textarea>` +
    `<label class="chk-row" style="display:block;margin-top:6px"><input type="checkbox" ${c.pin_rules !== false ? 'checked' : ''} onchange="cbSetRoot('pin_rules', this.checked)"> закрепить правила</label>`);
  h += '</details><details class="cb-advanced"><summary style="padding:12px 16px;min-height:44px;cursor:pointer">Приветствие новых участников</summary>' + _cbCard(
    `<label class="chk-row"><input type="checkbox" ${w.enabled !== false ? 'checked' : ''} onchange="cbSetWelcome('enabled', this.checked)"> приветствовать</label>` +
    `<textarea class="inp" rows="7" oninput="cbSetWelcome('text', this.value)">${esc(w.text || '')}</textarea>` +
    _cbHint('{name} — имя участника. Приветствие отправляет бот «Охраны чатов».') +
    'Удалять приветствие через, сек (0 — не удалять)<input class="inp" type="number" min="0" max="86400" value="' + Number(w.ttl || 0) + '" oninput="cbSetWelcome(\'ttl\', Number(this.value))">');
  const nav = c.navigation || {};
  h += '</details><details class="cb-advanced"><summary style="padding:12px 16px;min-height:44px;cursor:pointer">Навигация и команды</summary>' + _cbCard(
    `<label class="chk-row" style="display:block"><input type="checkbox" ${nav.enabled !== false ? 'checked' : ''} onchange="cbSetNav('enabled', this.checked)"> сообщение-навигация с кнопками на все разделы</label>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" ${nav.pin !== false ? 'checked' : ''} onchange="cbSetNav('pin', this.checked)"> закрепить навигацию</label>` +
    'Заголовок навигации<input class="inp" value="' + esc(nav.title || '') + '" oninput="cbSetNav(\'title\', this.value)">' +
    `<label class="chk-row" style="display:block;margin-top:6px"><input type="checkbox" ${c.commands !== false ? 'checked' : ''} onchange="cbSetRoot('commands', this.checked)"> показать участникам команды бота (/me, /find, /offer…)</label>`);
  h += '</details><details class="cb-advanced"><summary style="padding:12px 16px;min-height:44px;cursor:pointer">Права участников</summary>' + _cbCard(Object.entries(CB.permLabels || {}).map(([k, l]) =>
    `<label class="chk-row" style="display:block;padding:3px 0"><input type="checkbox" ${(c.permissions || {})[k] ? 'checked' : ''} onchange="${UI.call('cbSetPerm', k)}"> ${esc(l)}</label>`).join(''));
  _cbPane(h + '</details>');
  cbBindTitleTranslate();
}

function _cbSecEditor(s, i) {
  const posts = (s.posts || []).map((p, j) =>
    _cbCard(`<div style="display:flex;justify-content:space-between"><b>Материал ${j + 1}</b><span class="ui-btn" onclick="cbPostDel(${i},${j})">🗑</span></div>` +
      `Заголовок<input class="inp" value="${esc(p.title || '')}" oninput="cbSetPost(${i},${j},'title',this.value)">` +
      `Текст<textarea class="inp" rows="8" maxlength="4096" oninput="cbSetPost(${i},${j},'body',this.value)">${esc(p.body || '')}</textarea>` +
      `<label class="chk-row"><input type="checkbox" ${p.pin ? 'checked' : ''} onchange="cbSetPost(${i},${j},'pin',this.checked)"> закрепить в разделе</label>`)).join('');
  const intro = cbIntroPreview(s);
  return `<div style="padding:8px 0">` +
    `<div style="display:grid;grid-template-columns:70px 1fr;gap:6px">` +
    `<input class="inp" maxlength="8" value="${esc(s.emoji || '')}" oninput="cbSetSec(${i},'emoji',this.value)" placeholder="эмодзи">` +
    `<input class="inp" maxlength="120" value="${esc(s.title || '')}" oninput="cbSetSec(${i},'title',this.value)" placeholder="Название"></div>` +
    `<div>Язык раздела <select class="inp" onchange="cbSetSecLang(${i},this.value)">` +
    `<option value=""${s.lang ? '' : ' selected'}>как у сообщества (${esc(_cbLangLabel(CB.cfg.lang || 'ru'))})</option>` +
    _cbLangs().filter(l => l.code !== (CB.cfg.lang || 'ru')).map(l =>
      `<option value="${l.code}"${s.lang === l.code ? ' selected' : ''}>${esc(l.flag + ' ' + l.label)}</option>`).join('') + '</select></div>' +
    `Описание<textarea class="inp" rows="2" oninput="cbSetSec(${i},'description',this.value)">${esc(s.description || '')}</textarea>` +
    `Назначение<textarea class="inp" rows="2" oninput="cbSetSec(${i},'purpose',this.value)">${esc(s.purpose || '')}</textarea>` +
    `Правила публикации (по одному в строке)<textarea class="inp" rows="3" oninput="cbSetSecRules(${i},this.value)">${esc((s.rules || []).join('\n'))}</textarea>` +
    `Приветствие раздела<textarea class="inp" rows="2" oninput="cbSetSec(${i},'welcome',this.value)">${esc(s.welcome || '')}</textarea>` +
    `Цвет иконки (если в Telegram нет иконки под эмодзи): ` + _cbk().colors.map(col =>
      `<span onclick="cbSetSec(${i},'icon_color',${col});cbPaneStructure()" style="display:inline-block;width:22px;height:22px;border-radius:50%;margin:2px;cursor:pointer;background:#${col.toString(16).padStart(6, '0')};${s.icon_color === col ? 'outline:2px solid var(--text)' : ''}"></span>`).join('') +
    `<div>Вид раздела <select class="inp" onchange="cbSetSec(${i},'listing_kind',this.value)">` +
    Object.entries(_cbk().lkinds).map(([k, l]) => `<option value="${k}"${(s.listing_kind || '') === k ? ' selected' : ''}>${l}</option>`).join('') + '</select></div>' +
    `<label class="chk-row" style="display:block"><input type="checkbox" ${s.enabled !== false ? 'checked' : ''} onchange="cbSetSec(${i},'enabled',this.checked)"> раздел включён</label>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" ${s.closed ? 'checked' : ''} onchange="cbSetSec(${i},'closed',this.checked)"> только администраторы пишут (тема закрыта)</label>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" ${s.general ? 'checked' : ''} onchange="cbSetGeneral(${i},this.checked)"> это общий раздел General</label>` +
    '<div class="sec">Как будет выглядеть описание раздела</div>' +
    `<div style="white-space:pre-wrap;background:var(--card,rgba(127,127,127,.08));border-radius:12px;padding:10px;font-size:var(--fs-sm)">${esc(intro)}</div>` +
    '<div class="sec">Стартовые материалы</div>' + posts +
    _cbBtn('➕ Материал', `cbPostAdd(${i})`, 'sec') + _cbBtn('🗑 Удалить раздел', `cbSecDel(${i})`, 'sec') + '</div>';
}

function cbIntroPreview(s) {
  const t = `${s.emoji ? s.emoji + ' ' : ''}${s.title || ''}`;
  const parts = [t];
  if (s.description) parts.push('', s.description);
  const L = _cbLang(s.lang || (CB.cfg && CB.cfg.lang) || 'ru') || {};
  if (s.purpose && s.purpose !== s.description) parts.push('', (L.purpose || 'Назначение') + ': ' + s.purpose);
  if ((s.rules || []).length) parts.push('', (L.section_rules || 'Правила раздела') + ':', ...(s.rules || []).map(r => '• ' + r));
  if (s.welcome) parts.push('', s.welcome);
  return parts.join('\n');
}

function cbSecToggle(i) { CB.secOpen = CB.secOpen === i ? -1 : i; cbPaneStructure(); }
function cbSetGroup(k, v) { CB.cfg.group = CB.cfg.group || {}; CB.cfg.group[k] = v; _cbMark(); }
function cbSetAvatar(v) { CB.cfg.group.avatar = {mode: v, url: (CB.cfg.group.avatar || {}).url || ''}; _cbMark(); cbPaneStructure(); }
async function cbUploadAvatar(inp) {
  const f = inp.files && inp.files[0];
  if (!f) return;
  try {
    const r = await uploadInlineMedia(f, 60000);
    CB.cfg.group.avatar = {mode: 'upload', url: r.url}; _cbMark(); cbPaneStructure();
    toast('✅ Картинка загружена — сохраните структуру');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); }
}
function cbSetRoot(k, v) { CB.cfg[k] = v; _cbMark(); }
function cbSetWelcome(k, v) { CB.cfg.welcome = CB.cfg.welcome || {}; CB.cfg.welcome[k] = v; _cbMark(); }
function cbSetNav(k, v) { CB.cfg.navigation = CB.cfg.navigation || {}; CB.cfg.navigation[k] = v; _cbMark(); }
function cbSetPerm(k) { CB.cfg.permissions = CB.cfg.permissions || {}; CB.cfg.permissions[k] = !CB.cfg.permissions[k]; _cbMark(); }
function cbSetSec(i, k, v) { CB.cfg.sections[i][k] = v; _cbMark(); }
function cbSetSecRules(i, v) { CB.cfg.sections[i].rules = v.split('\n').map(x => x.trim()).filter(Boolean); _cbMark(); }
function cbSetGeneral(i, v) {
  CB.cfg.sections.forEach((s, j) => { s.general = v && j === i; });
  _cbMark(); cbPaneStructure();
}
function cbSetPost(i, j, k, v) { CB.cfg.sections[i].posts[j][k] = v; _cbMark(); }
function cbSecMove(i, d) {
  const a = CB.cfg.sections, j = i + d;
  if (j < 0 || j >= a.length) return;
  [a[i], a[j]] = [a[j], a[i]];
  CB.secOpen = CB.secOpen === i ? j : CB.secOpen;
  _cbMark(); cbPaneStructure();
}
function cbSecAdd() {
  let n = CB.cfg.sections.length + 1, key = 'section' + n;
  while (CB.cfg.sections.some(s => s.key === key)) key = 'section' + (++n);
  CB.cfg.sections.push({key, emoji: '💬', title: 'Новый раздел', description: '', purpose: '', rules: [], welcome: '',
                        posts: [], closed: false, general: false, enabled: true, icon_color: _cbk().colors[n % 6], listing_kind: '', lang: ''});
  CB.secOpen = CB.cfg.sections.length - 1;
  _cbMark(); cbPaneStructure();
}
async function cbSecDel(i) {
  if (!await askConfirm('Удалить раздел из конфигурации? Уже созданная тема в Telegram останется — удалите её в группе вручную, если нужно.')) return;
  CB.cfg.sections.splice(i, 1); CB.secOpen = -1; _cbMark(); cbPaneStructure();
}
function cbPostAdd(i) {
  const s = CB.cfg.sections[i]; s.posts = s.posts || [];
  let n = s.posts.length + 1, key = 'p' + n;
  while (s.posts.some(p => p.key === key)) key = 'p' + (++n);
  s.posts.push({key, title: '', body: '', pin: false}); _cbMark(); cbPaneStructure();
}
async function cbPostDel(i, j) {
  if (!await askConfirm('Удалить материал из конфигурации? Опубликованное сообщение в группе останется.')) return;
  CB.cfg.sections[i].posts.splice(j, 1); _cbMark(); cbPaneStructure();
}
async function cbSaveConfig() {
  if (CB.configSaveBusy || CB.reviewBusy) return;
  CB.configSaveBusy = true;
  const cid = Number(CB.com.id), scope = _editorAuth(), revision = CB.configRevision || 0;
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth();
  try {
    const r = await api('/api/miniapp/cb/community/' + cid + '/config',
      {method:'PUT', body:JSON.stringify({config:CB.cfg}), editorScope:scope, editorActive:active});
    if (!active()) return;
    CB.com.config = r.config; CB.preview = null; CB.force = [];
    if ((CB.configRevision || 0) === revision) { CB.cfg = JSON.parse(JSON.stringify(r.config)); CB.dirty = false; }
    toast(CB.dirty ? 'Сохранена предыдущая правка. Новые изменения ещё не сохранены.' : '✅ Сохранено. Нажмите «Проверить изменения», затем примените их.');
    if (CB.tab === 'structure') cbPaneStructure();
  } catch (e) { if(active()) toast('⚠️ ' + errRu(e, 'Не удалось сохранить')); }
  finally { CB.configSaveBusy = false; }
}

function cbDiscard() { if(CB.configSaveBusy || CB.reviewBusy) { toast('Дождитесь завершения сохранения и проверки'); return; } CB.configRevision = (CB.configRevision || 0) + 1; CB.cfg = JSON.parse(JSON.stringify(CB.com.config)); CB.dirty = false; CB.preview = null; CB.force = []; cbPaneStructure(); }

// ── Шаблоны ─────────────────────────────────────────────────────────────────
function cbPaneTemplates() {
  const ts = (CB.overview && CB.overview.templates) || [];
  let h = _cbCard('<div style="font-weight:600">Шаблоны сообществ</div>' +
    _cbHint('Применить шаблон — заменить конфигурацию этого сообщества. Разделы с теми же ключами останутся теми же темами в Telegram, новые — создадутся при развёртывании.') +
    _cbBtn('💾 Сохранить текущую конфигурацию как шаблон', 'cbSaveAsTemplate()', 'sec'));
  h += '<div class="lst">';
  ts.forEach((t, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(t.title)}${t.key === CB.com.template_key ? ' · текущий' : ''}</div>` +
      `<div class="row-sub">${esc(t.kind_label)} · разделов ${t.sections}${t.builtin ? ' · встроенный' : ' · ваш'}<br>${esc(t.description)}</div>` +
      `<div>${UI.button('Применить', 'cbApplyTemplate', i)} ${UI.button('Экспорт', 'cbExportTemplate', i)}${t.builtin ? '' : ' ' + UI.button('Удалить', 'cbDeleteTemplate', i)}</div>` +
      '</div></div>';
  });
  h += '</div>';
  h += '<div class="sec">🪄 Спроектировать по описанию</div>' + _cbCard(
    _cbHint('Опишите словами, каким должно быть сообщество: для кого, о чём, какие разделы и порядки нужны. ИИ спроектирует темы, правила, приветствие и стартовые материалы. Ничего не публикуется, пока вы не проверите план и не запустите развёртывание.') +
    '<textarea id="cb-design-text" class="inp" rows="5" placeholder="Например: закрытый клуб владельцев Telegram-каналов о крипте, 200 человек. Нужны разделы для обмена рекламой, кейсов, вакансий и вопросов по монетизации. Без флуда, объявления только от админов."></textarea>' +
    '<div style="margin:6px 0">Язык сообщества <select id="cb-design-lang" class="inp">' +
    _cbLangs().map(l => `<option value="${l.code}"${l.code === ((CB.cfg && CB.cfg.lang) || 'ru') ? ' selected' : ''}>${esc(l.flag + ' ' + l.label)}</option>`).join('') +
    '</select></div>' +
    _cbBtn('🪄 Спроектировать', 'cbDesign()') + '<div id="cb-design-out"></div>');
  h += '<div class="sec">Импорт шаблона</div>' + _cbCard(
    '<textarea id="cb-import" class="inp" rows="6" placeholder="Вставьте JSON шаблона (формат infragram.community.v1)"></textarea>' +
    '<input type="file" accept=".json,application/json" onchange="cbImportFile(this)" style="margin:6px 0">' +
    _cbBtn('📥 Импортировать', 'cbImportTemplate()'));
  h += '<div id="cb-export"></div>';
  _cbPane(h);
}

async function cbDesign() {
  const ta = document.getElementById('cb-design-text');
  const out = document.getElementById('cb-design-out');
  const text = (ta && ta.value || '').trim();
  if (text.length < 20) { toast('Опишите сообщество подробнее — хотя бы пару предложений'); return; }
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>' + _cbHint('ИИ проектирует структуру — это занимает до двух минут.');
  try {
    const r = await api('/api/miniapp/cb/design', {method: 'POST', body: JSON.stringify({text, lang: _cbVal('cb-design-lang') || 'ru'})});
    CB.designed = r.config;
    const secs = (r.config.sections || []).map(x =>
      `<div class="row"><div class="row-body"><div class="row-title">${esc((x.emoji || '') + ' ' + x.title)}${x.general ? ' · общий чат' : ''}${x.closed ? ' · только админы' : ''}</div>` +
      `<div class="row-sub">${esc(x.purpose || x.description || '')}<br>правил: ${(x.rules || []).length} · материалов: ${(x.posts || []).length}</div></div></div>`).join('');
    out.innerHTML = `<div style="font-weight:600;margin-top:10px">${esc(r.config.title || 'Проект сообщества')}</div>` +
      _cbHint(`Разделов: ${r.sections}, стартовых материалов: ${r.posts}. Правила и приветствие — во вкладке «Структура» после применения.`) +
      '<div class="lst">' + secs + '</div>' +
      _cbBtn('✅ Применить к этому сообществу', 'cbDesignApply()') + ' ' + _cbBtn('💾 Сохранить как шаблон', 'cbDesignSave()', 'sec');
  } catch (e) { out.innerHTML = errHtml(errRu(e, 'Не удалось спроектировать'), 'cbDesign()'); }
}
async function cbDesignApply() {
  if (!CB.designed || CB.configSaveBusy || CB.reviewBusy) return;
  const cid = Number(CB.com.id), scope = _editorAuth(), revision = CB.configRevision || 0;
  const config = JSON.parse(JSON.stringify(CB.designed));
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth();
  if (!await askConfirm('Заменить конфигурацию этого сообщества спроектированной? Темы с теми же ключами сохранятся. Изменения в Telegram потребуют отдельного применения.')) return;
  if (!active() || (CB.configRevision || 0) !== revision || CB.configSaveBusy || CB.reviewBusy) return;
  CB.configSaveBusy = true; CB.preview = null; CB.force = [];
  try {
    const r = await api('/api/miniapp/cb/community/' + cid + '/config',
      {method:'PUT',body:JSON.stringify({config}),editorScope:scope,editorActive:active});
    if (!active()) return;
    CB.com.config = r.config; CB.preview = null; CB.force = [];
    if ((CB.configRevision || 0) === revision) {
      CB.cfg = JSON.parse(JSON.stringify(r.config)); CB.dirty = false;
      CB.configRevision = revision + 1;
      toast('✅ Конфигурация сохранена. Проверьте изменения.');
      cbTab('structure');
    } else toast('Новые правки сохранены в редакторе. Проверьте их перед применением.');
  } catch(e) { if(active()) toast('⚠️ ' + errRu(e)); }
  finally { CB.configSaveBusy = false; }
}

async function cbDesignSave() {
  if (!CB.designed) return;
  try {
    const r = await api('/api/miniapp/cb/template', {method: 'POST', body: JSON.stringify({config: CB.designed, title: CB.designed.title || ''})});
    toast('💾 Шаблон «' + (r.title || CB.designed.title || '') + '» сохранён');
    await _cbReloadTemplates();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function _cbReloadTemplates() {
  try { CB.overview = await api('/api/miniapp/cb/overview'); } catch (e) { /* список шаблонов обновится при следующем входе */ }
}
async function cbApplyTemplate(i) {
  if (CB.configSaveBusy || CB.reviewBusy) return;
  const t = CB.overview.templates[i], cid = Number(CB.com.id), scope = _editorAuth(), revision = CB.configRevision || 0;
  const active = () => Number(CB.com?.id) === cid && scope === _editorAuth();
  if (!await askConfirm('Применить шаблон «' + t.title + '»? Конфигурация будет заменена; новый ключ раздела создаст новую тему при применении.')) return;
  if (!active() || (CB.configRevision || 0) !== revision || CB.configSaveBusy || CB.reviewBusy) return;
  CB.configSaveBusy = true; CB.preview = null; CB.force = [];
  try {
    const r = await api('/api/miniapp/cb/community/' + cid + '/apply_template',
      {method:'POST',body:JSON.stringify({template_key:t.key}),editorScope:scope,editorActive:active});
    if (!active()) return;
    CB.com.config = r.config; CB.com.template_key = t.key; CB.preview = null; CB.force = [];
    if ((CB.configRevision || 0) === revision) {
      CB.cfg = JSON.parse(JSON.stringify(r.config)); CB.dirty = false; CB.configRevision = revision + 1;
      toast('✅ Шаблон сохранён. Проверьте изменения.'); cbTab('structure');
    } else toast('Новые правки остались в редакторе. Проверьте их перед применением.');
  } catch(e) { if(active()) toast('⚠️ ' + errRu(e)); }
  finally { CB.configSaveBusy = false; }
}

async function cbExportTemplate(i) {
  const t = CB.overview.templates[i];
  try {
    const r = await api('/api/miniapp/cb/template/' + encodeURIComponent(t.key) + '/export');
    const blob = new Blob([r.json], {type: 'application/json'});
    const url = URL.createObjectURL(blob);
    document.getElementById('cb-export').innerHTML = _cbCard(`<div style="font-weight:600">Экспорт «${esc(t.title)}»</div>` +
      `<a class="btn btn-sec" href="${url}" download="${esc(r.filename)}">⬇️ Скачать файл</a>` +
      `<textarea class="inp" rows="8" readonly>${esc(r.json)}</textarea>`);
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbDeleteTemplate(i) {
  const t = CB.overview.templates[i];
  if (!await askConfirm(`Удалить ваш шаблон «${t.title}»? Сообщества, созданные из него, не изменятся.`)) return;
  try { await api('/api/miniapp/cb/template/' + encodeURIComponent(t.key), {method: 'DELETE'}); await _cbReloadTemplates(); cbPaneTemplates(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbSaveAsTemplate() {
  const title = prompt('Название шаблона', CB.com.title + ' — шаблон');
  if (!title) return;
  try {
    await api(_cbPath('/save_as_template'), {method: 'POST', body: JSON.stringify({title})});
    toast('✅ Шаблон сохранён'); await _cbReloadTemplates(); cbPaneTemplates();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbImportFile(inp) {
  const f = inp.files && inp.files[0];
  if (!f) return;
  f.text().then(t => { document.getElementById('cb-import').value = t; });
}
async function cbImportTemplate() {
  const raw = _cbVal('cb-import').trim();
  if (!raw) { toast('Вставьте JSON шаблона'); return; }
  try {
    const r = await api('/api/miniapp/cb/template', {method: 'POST', body: JSON.stringify({json: raw})});
    toast(`✅ Импортировано: ${r.title}`); await _cbReloadTemplates(); cbPaneTemplates();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Шаблон не прошёл проверку')); }
}

// ── Контент: черновики, база знаний, опросы и мероприятия ───────────────────
function cbContentTab(k) { CB.contentTab = k; cbPaneContent(); }

async function cbPaneContent() {
  const tabs = [['drafts', 'Публикации'], ['kb', 'База знаний'], ['events', 'Опросы и мероприятия']];
  let h = '<div class="filter-chips" style="padding:0 16px 8px">' + tabs.map(([k, l]) =>
    `<div class="chip${CB.contentTab === k ? ' on' : ''}" onclick="${UI.call('cbContentTab', k)}">${l}</div>`).join('') + '</div>';
  try {
    if (CB.contentTab === 'drafts') h += await _cbDraftsHtml();
    else if (CB.contentTab === 'kb') h += await _cbKbHtml();
    else h += await _cbEventsHtml();
  } catch (e) { h += _cbErr(e); }
  _cbPane(h);
}

async function _cbDraftsHtml() {
  const d = await api(_cbPath('/ai'));
  CB.ai = d;
  let h = _cbCard('<div style="font-weight:600">Новая публикация</div>' +
    `Раздел<select id="cb-np-sec" class="inp">${_cbSecOptions('', true)}</select>` +
    'Заголовок<input id="cb-np-title" class="inp">Текст<textarea id="cb-np-body" class="inp" rows="6" maxlength="4000"></textarea>' +
    _cbBtn('💾 В черновики', 'cbDraftCreate()'));
  h += '<div class="sec">Публикации и черновики</div>';
  h += (d.drafts || []).length ? d.drafts.map(x => _cbDraftCard(x)).join('') : '<div class="empty">Черновиков нет. Попросите ИИ-менеджера подготовить материал или напишите сами.</div>';
  return h;
}

function _cbDraftCard(x) {
  const fc = x.fact_check || {};
  let facts = '';
  if (fc.checked === false) facts = `<div style="color:var(--orange)">⚠️ ${esc(fc.note || 'проверка фактов не выполнена')}</div>`;
  else if (fc.claims && fc.claims.length) {
    facts = '<details><summary>Проверка фактов: ' + (fc.unverified ? `<span style="color:var(--orange)">не подтверждено ${fc.unverified}</span>` : '✅ всё подтверждено источниками') + '</summary>' +
      fc.claims.map(c => `<div>• ${c.status === 'confirmed' ? '✅' : c.status === 'contradicted' ? '❌' : '❔'} ${esc(c.claim)}${c.note ? ' — ' + esc(c.note) : ''}</div>`).join('') + '</details>';
  }
  const src = (x.sources || []).length ? '<details><summary>Источники: ' + x.sources.length + '</summary>' +
    x.sources.map(s => `<div>• ${esc(s.title)} <span style="color:var(--hint)">${esc(s.source || '')}</span></div>`).join('') + '</details>' : '';
  const editable = ['draft', 'approved', 'failed'].includes(x.status);
  return _cbCard(`<div style="display:flex;justify-content:space-between;gap:8px"><b>${esc(x.title || x.kind_label)}</b><span style="color:var(--hint);font-size:var(--fs-sm)">${esc(x.status_label)}</span></div>` +
    `<div style="font-size:var(--fs-sm);color:var(--hint)">${esc(x.kind_label)} · ${esc(_cbSecLabel(x.section_key))} · ${_cbDate(x.created_at)}${x.scheduled_for ? ' · выйдет ' + _cbDate(x.scheduled_for) : ''}</div>` +
    (editable ? `<input class="inp" id="cbd-t-${x.id}" value="${esc(x.title || '')}"><textarea class="inp" id="cbd-b-${x.id}" rows="8">${esc(x.body)}</textarea>` +
      `Раздел<select class="inp" id="cbd-s-${x.id}">${_cbSecOptions(x.section_key, true)}</select>`
      : `<div style="white-space:pre-wrap;margin-top:6px">${esc(x.body)}</div>`) +
    facts + src + (x.error ? `<div style="color:var(--red)">${esc(x.error)}</div>` : '') +
    (editable ? '<div style="margin-top:6px">' + UI.button('💾 Сохранить', 'cbDraftSave', x.id) + ' ' + UI.button('📣 Опубликовать', 'cbDraftPublish', x.id) + ' ' +
      UI.button('🗓 Запланировать', 'cbDraftSchedule', x.id) + ' ' + UI.button('✖️ Отклонить', 'cbDraftReject', x.id) + '</div>' : ''));
}

async function cbDraftCreate() {
  try {
    await api(_cbPath('/ai/draft'), {method: 'POST', body: JSON.stringify({kind: 'post', section_key: _cbVal('cb-np-sec'),
      title: _cbVal('cb-np-title'), body: _cbVal('cb-np-body')})});
    toast('✅ Черновик создан'); cbPaneContent();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbDraftSave(id) {
  try {
    await api(_cbPath('/ai/draft/' + Number(id)), {method: 'PUT', body: JSON.stringify({title: _cbVal('cbd-t-' + id),
      body: _cbVal('cbd-b-' + id), section_key: _cbVal('cbd-s-' + id)})});
    toast('✅ Сохранено');
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbDraftPublish(id, when) {
  if (document.getElementById('cbd-b-' + id)) await cbDraftSave(id);
  if (!when && !await askConfirm('Опубликовать материал в сообществе сейчас?')) return;
  try {
    await api(_cbPath('/ai/draft/' + Number(id) + '/publish'), {method: 'POST', body: JSON.stringify({scheduled_for: when || null})});
    toast(when ? '🗓 Запланировано' : '📣 Публикуется'); cbRefreshPane();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbDraftSchedule(id) {
  const v = prompt('Когда опубликовать? Формат: ГГГГ-ММ-ДД ЧЧ:ММ (ваше время)', new Date(Date.now() + 3600e3).toISOString().slice(0, 16).replace('T', ' '));
  if (!v) return;
  const d = new Date(v.replace(' ', 'T'));
  if (isNaN(d)) { toast('Неверная дата'); return; }
  cbDraftPublish(id, d.toISOString());
}
async function cbDraftReject(id) {
  try { await api(_cbPath('/ai/draft/' + Number(id) + '/reject'), {method: 'POST', body: '{}'}); toast('Отклонено'); cbRefreshPane(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbRefreshPane() { if (CB.tab === 'ai') cbPaneAi(); else cbPaneContent(); }

async function _cbKbHtml() {
  const d = await api(_cbPath('/kb'));
  CB.kb = d.items || [];
  let h = _cbCard('<div style="font-weight:600">Материал базы знаний</div>' +
    '<input type="hidden" id="cb-kb-id">Заголовок<input id="cb-kb-title" class="inp">Текст<textarea id="cb-kb-body" class="inp" rows="7"></textarea>' +
    'Теги через запятую<input id="cb-kb-tags" class="inp">' + _cbBtn('💾 Сохранить', 'cbKbSave()') +
    _cbHint('Участники ищут по базе командой /kb. Материалы старше 90 дней без проверки помечаются как требующие обновления.'));
  h += '<div class="lst">' + (CB.kb.length ? CB.kb.map((a, i) =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(a.title)}${a.stale ? ' <span style="color:var(--orange)">· проверить</span>' : ''}${a.status !== 'active' ? ' · ' + esc(a.status === 'outdated' ? 'устарел' : 'в архиве') : ''}</div>` +
    `<div class="row-sub">${esc(a.body.slice(0, 160))}…</div><div>${UI.button('Править', 'cbKbEdit', i)} ${a.tg_message_id ? '' : UI.button('📣 В раздел', 'cbKbPublish', a.id)} ${UI.button('🤖 Актуализировать', 'cbKbRefresh', a.id)} ${UI.button('🗑', 'cbKbDelete', a.id)}</div></div></div>`).join('') : '<div class="empty">База пуста</div>') + '</div>';
  return h;
}
function cbKbEdit(i) {
  const a = CB.kb[i];
  document.getElementById('cb-kb-id').value = a.id;
  document.getElementById('cb-kb-title').value = a.title;
  document.getElementById('cb-kb-body').value = a.body;
  document.getElementById('cb-kb-tags').value = (a.tags || []).join(', ');
  window.scrollTo(0, 0);
}
async function cbKbSave() {
  try {
    await api(_cbPath('/kb'), {method: 'POST', body: JSON.stringify({id: Number(_cbVal('cb-kb-id')) || null,
      title: _cbVal('cb-kb-title'), body: _cbVal('cb-kb-body'), tags: _cbVal('cb-kb-tags').split(',').map(x => x.trim()).filter(Boolean),
      section_key: 'kb'})});
    toast('✅ Сохранено'); cbPaneContent();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbKbPublish(id) {
  try { await api(_cbPath('/kb/' + Number(id) + '/publish'), {method: 'POST', body: '{}'}); toast('📣 Публикуется в базе знаний'); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbKbDelete(id) {
  if (!await askConfirm('Удалить материал из базы знаний?')) return;
  try { await api(_cbPath('/kb/' + Number(id)), {method: 'DELETE'}); cbPaneContent(); } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbKbRefresh(id) {
  toast('🤖 ИИ проверяет материал…');
  try {
    await api(_cbPath('/ai/generate'), {method: 'POST', body: JSON.stringify({kind: 'kb_update', kb_article_id: Number(id), section_key: 'kb'})});
    toast('✅ Черновик обновления готов — во вкладке «Публикации»'); CB.contentTab = 'drafts'; cbPaneContent();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

async function _cbEventsHtml() {
  const d = await api(_cbPath('/events'));
  let h = _cbCard('<div style="font-weight:600">Новый опрос или мероприятие</div>' +
    '<select id="cb-ev-kind" class="inp"><option value="poll">📊 Опрос</option><option value="event">📅 Мероприятие</option></select>' +
    `Раздел<select id="cb-ev-sec" class="inp">${_cbSecOptions('announcements', true)}</select>` +
    'Вопрос или название<input id="cb-ev-title" class="inp" maxlength="300">' +
    'Варианты опроса (по одному в строке)<textarea id="cb-ev-opts" class="inp" rows="4"></textarea>' +
    'Детали мероприятия<textarea id="cb-ev-details" class="inp" rows="3"></textarea>' +
    'Дата мероприятия<input id="cb-ev-when" class="inp" type="datetime-local">' + _cbBtn('💾 Создать', 'cbEventCreate()'));
  h += '<div class="lst">' + ((d.items || []).length ? d.items.map(e =>
    `<div class="row"><div class="row-body"><div class="row-title">${e.kind === 'poll' ? '📊' : '📅'} ${esc(e.title)}</div>` +
    `<div class="row-sub">${esc({draft: 'черновик', scheduled: 'запланировано', published: 'опубликовано', failed: 'ошибка', cancelled: 'отменено'}[e.status] || e.status)} · ${esc(_cbSecLabel(e.section_key))}` +
    (e.kind === 'poll' ? '<br>' + (e.options || []).map(esc).join(' / ') : '') + '</div>' +
    (['draft', 'failed'].includes(e.status) ? `<div>${UI.button('📣 Опубликовать', 'cbEventPublish', e.id)}</div>` : '') + '</div></div>').join('') : '<div class="empty">Пока нет</div>') + '</div>';
  return h;
}
async function cbEventCreate() {
  const when = _cbVal('cb-ev-when');
  try {
    await api(_cbPath('/event'), {method: 'POST', body: JSON.stringify({kind: _cbVal('cb-ev-kind'), section_key: _cbVal('cb-ev-sec'),
      title: _cbVal('cb-ev-title'), details: _cbVal('cb-ev-details'), options: _cbVal('cb-ev-opts').split('\n').map(x => x.trim()).filter(Boolean),
      starts_at: when ? new Date(when).toISOString() : null})});
    toast('✅ Создано'); cbPaneContent();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbEventPublish(id) {
  try { await api(_cbPath('/event/' + Number(id) + '/publish'), {method: 'POST', body: '{}'}); toast('📣 Публикуется'); cbPaneContent(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── ИИ-менеджер ─────────────────────────────────────────────────────────────
async function cbPaneAi() {
  let ins, ai;
  try { [ins, ai] = await Promise.all([api(_cbPath('/ai/insights')), api(_cbPath('/ai?status=draft'))]); }
  catch (e) { _cbPane(_cbErr(e)); return; }
  CB.ai = ai; CB.ins = ins;
  let h = _cbCard('<div style="font-weight:600">Подготовить материал</div>' +
    `Вид<select id="cb-ai-kind" class="inp">${['post', 'news', 'discussion', 'education'].map(k => `<option value="${k}">${esc(ai.kinds[k])}</option>`).join('')}</select>` +
    `Раздел<select id="cb-ai-sec" class="inp">${_cbSecOptions('', true)}</select>` +
    'Тема (необязательно)<input id="cb-ai-topic" class="inp" placeholder="например: как проверять канал перед посевом">' +
    _cbBtn('🤖 Подготовить черновик', 'cbAiGenerate()') + _cbBtn('🗞 Дайджест дня', "cbAiDigest('daily')", 'sec') + _cbBtn('🗞 Дайджест недели', "cbAiDigest('weekly')", 'sec') +
    _cbHint('Материалы появляются черновиками — публикуете вы. Новости берутся из источников во вкладке «Автоматизация» и проходят проверку фактов. ИИ не пишет от имени участников.'));
  h += '<div class="sec">Черновики на проверке</div>' + ((ai.drafts || []).length ? ai.drafts.map(x => _cbDraftCard(x)).join('') : '<div class="empty">Нет черновиков</div>');
  h += '<div class="sec">Контент-план</div>' + _cbCard(
    ((ins.content_plan || []).length ? ins.content_plan.map((p, i) =>
      `<div style="padding:4px 0">${esc(p.date)} · ${esc(p.section)} · ${esc(p.kind_label)}${p.topic ? '<br><b>' + esc(p.topic) + '</b>' : ''}${p.kb_article_id ? '<br>📚 ' + esc(p.kb_title || ('Материал #' + p.kb_article_id)) : ''} ${UI.button('🤖 Черновик', 'cbPlanDraft', i)}</div>`).join('') : _cbHint('Плана нет')) +
    _cbBtn('📅 Составить план на неделю', 'cbAiPlan()', 'sec'));
  h += '<div class="sec">Интересы участников</div>' + _cbCard((ins.interests || []).length ? ins.interests.map(i => `${esc(i.label)} <span style="color:var(--hint)">${i.count}</span>`).join(' · ') : _cbHint('Появятся, когда участники заполнят профили (/me).'));
  if ((ins.structure_tips || []).length) h += '<div class="sec">Улучшения структуры</div>' + ins.structure_tips.map(s => _cbCard(esc(s))).join('');
  h += '<div class="sec">Деловые возможности для участников</div>' + _cbCard((ins.opportunities || []).length ? ins.opportunities.slice(0, 15).map(o =>
    `<div>• <b>${esc(o.member)}</b> ← ${esc(o.kind)} «${esc(o.listing)}» <span style="color:var(--hint)">(${esc(o.why)})</span></div>`).join('') : _cbHint('Подбор появится, когда будут опубликованы предложения и заполнены профили.'));
  h += '<div class="sec">Поиск партнёров</div>' + _cbCard((ins.partners || []).length ? ins.partners.slice(0, 15).map(p =>
    `<div>• <b>${esc(p.seeker)}</b> ищет «${esc(p.seeks)}» → <b>${esc(p.partner)}</b> (${esc(p.offers)})</div>`).join('') : _cbHint('Пары появятся, когда участники укажут «Ищу» в профиле.'));
  if ((ins.stale_kb || []).length) h += '<div class="sec">База знаний: пора проверить</div>' + _cbCard(ins.stale_kb.map(a => `<div>• ${esc(a.title)} ${UI.button('🤖 Актуализировать', 'cbKbRefresh', a.id)}</div>`).join(''));
  h += '<div class="sec">Эффективность публикаций</div>' + _cbCard((ins.performance || []).length ? ins.performance.map(p =>
    `<div>• ${esc(p.title)} — сообщений в разделе за 3 дня после: ${p.messages_after} (до: ${p.messages_before}) ${p.lift > 0 ? '▲' : p.lift < 0 ? '▼' : ''}</div>`).join('') +
    _cbHint('Оценка грубая: активность раздела вокруг даты публикации.') : _cbHint('Появится после первых публикаций.'));
  _cbPane(h);
}
async function cbAiGenerate() {
  toast('🤖 Готовлю черновик… это может занять до минуты');
  try {
    await api(_cbPath('/ai/generate'), {method: 'POST', timeoutMs: 120000, body: JSON.stringify({kind: _cbVal('cb-ai-kind'),
      section_key: _cbVal('cb-ai-sec'), topic: _cbVal('cb-ai-topic')})});
    toast('✅ Черновик готов'); cbPaneAi();
  } catch (e) { toast('⚠️ ' + errRu(e, 'ИИ не ответил')); }
}
async function cbAiDigest(period) {
  try { await api(_cbPath('/ai/digest'), {method: 'POST', body: JSON.stringify({period})}); toast('✅ Дайджест готов'); cbPaneAi(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbAiPlan() {
  toast('📅 Составляю план…');
  try { await api(_cbPath('/ai/plan'), {method: 'POST', timeoutMs: 90000, body: JSON.stringify({days: 7})}); cbPaneAi(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbPlanDraft(i) {
  const p = CB.ins.content_plan[i];
  toast('🤖 Готовлю черновик…');
  try {
    await api(_cbPath('/ai/generate'), {method: 'POST', timeoutMs: 120000, body: JSON.stringify({kind: p.kind, section_key: p.section_key, topic: p.topic, kb_article_id: p.kb_article_id})});
    toast('✅ Черновик готов'); cbPaneAi();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Участники и компании ────────────────────────────────────────────────────
async function cbPaneMembers() {
  let d, co;
  const q = encodeURIComponent(CB.membersQ || '');
  try { [d, co] = await Promise.all([api(_cbPath('/members?q=' + q + '&sort=' + (CB.membersSort || 'activity'))), api(_cbPath('/companies'))]); }
  catch (e) { _cbPane(_cbErr(e)); return; }
  CB.members = d.items || []; CB.roles = d.roles || {};
  let h = '<div style="padding:0 16px"><input class="inp" placeholder="Поиск: имя, специализация, компания, интересы" value="' + esc(CB.membersQ || '') + '" onchange="cbMembersSearch(this.value)"></div>' +
    '<div class="filter-chips" style="padding:6px 16px">' + [['activity', 'По активности'], ['reputation', 'По репутации'], ['recent', 'Новые']].map(([k, l]) =>
      `<div class="chip${(CB.membersSort || 'activity') === k ? ' on' : ''}" onclick="${UI.call('cbMembersSort', k)}">${l}</div>`).join('') + '</div>';
  h += `<div class="sec">Участники · ${d.total}</div><div class="lst">`;
  if (!CB.members.length) h += '<div class="empty">Участники появятся, когда люди вступят или напишут в группе. Профиль они заполняют командой /me.</div>';
  CB.members.forEach((m, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(m.full_name || m.username || m.tg_user_id)}${m.username ? ' · @' + esc(m.username) : ''} ${m.verified ? '✅' : ''}</div>` +
      `<div class="row-sub">${esc(m.role_label)} · репутация ${m.reputation} · сообщений ${m.messages}${m.in_chat ? '' : ' · вышел'}` +
      (m.specialization || m.company ? `<br>${esc([m.specialization, m.company].filter(Boolean).join(', '))}` : '') +
      (m.looking_for ? `<br>Ищет: ${esc(m.looking_for)}` : '') +
      (m.offers ? `<br>Предлагает: ${esc(m.offers)}` : '') +
      `<br>${m.open_to_intro ? '🤝 открыт к знакомствам' : '🔒 знакомства выключены'} · ${esc({public: 'видно всем', members: 'видно участникам', admins: 'только администрации'}[m.visibility] || 'видно участникам')}` + '</div>' +
      `<div><select class="inp" style="width:auto;display:inline-block" onchange="cbMemberRole(${i}, this.value)">` +
      Object.entries(CB.roles).map(([k, l]) => `<option value="${k}"${m.role === k ? ' selected' : ''}>${esc(l)}</option>`).join('') + '</select> ' +
      UI.button(m.verified ? 'Снять верификацию' : '✅ Верифицировать', 'cbMemberVerify', i) + ' ' + UI.button('⛔ Скрыть из каталога', 'cbMemberBan', i) + ' ' + UI.button('🔐 Доверие', 'cbTrustOpen', m.tg_user_id) + '</div></div></div>';
  });
  h += '</div>';
  h += '<div class="sec">Каталог компаний и сервисов</div>' + _cbCard(
    'Название<input id="cb-co-name" class="inp">Категория<input id="cb-co-cat" class="inp" placeholder="SMM-панель, сетка каналов, разработка…">' +
    'Описание<textarea id="cb-co-desc" class="inp" rows="3"></textarea>Сайт или канал<input id="cb-co-web" class="inp">' +
    '<label class="chk-row"><input type="checkbox" id="cb-co-ver"> проверенная компания</label><br>' + _cbBtn('💾 Сохранить компанию', 'cbCompanySave()'));
  h += '<div class="lst">' + ((co.items || []).length ? co.items.map(c =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(c.name)} ${c.verified ? '✅' : ''}</div><div class="row-sub">${esc(c.category)}${c.website ? ' · ' + esc(c.website) : ''}<br>${esc(c.description)}</div><div>${UI.button('🗑', 'cbCompanyDel', c.id)}</div></div></div>`).join('') : '<div class="empty">Компаний пока нет</div>') + '</div>';
  _cbPane(h);
}
function cbMembersSearch(v) { CB.membersQ = v; cbPaneMembers(); }
function cbMembersSort(k) { CB.membersSort = k; cbPaneMembers(); }
async function _cbMemberSet(i, body) {
  const m = CB.members[i];
  try { await api(_cbPath('/member/' + Number(m.tg_user_id)), {method: 'POST', body: JSON.stringify(body)}); toast('✅ Сохранено'); cbPaneMembers(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbMemberRole(i, role) { _cbMemberSet(i, {role}); }
function cbMemberVerify(i) { _cbMemberSet(i, {verified: !CB.members[i].verified}); }
async function cbMemberBan(i) {
  if (!await askConfirm('Скрыть участника из каталога и рейтинга? Это не блокирует его в группе — для этого есть модерация.')) return;
  _cbMemberSet(i, {banned: true});
}
async function cbCompanySave() {
  try {
    await api(_cbPath('/company'), {method: 'POST', body: JSON.stringify({name: _cbVal('cb-co-name'), category: _cbVal('cb-co-cat'),
      description: _cbVal('cb-co-desc'), website: _cbVal('cb-co-web'), verified: _cbChk('cb-co-ver')})});
    toast('✅ Сохранено'); cbPaneMembers();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbCompanyDel(id) {
  if (!await askConfirm('Удалить компанию из каталога сообщества?')) return;
  try { await api(_cbPath('/company/' + Number(id)), {method: 'DELETE'}); cbPaneMembers(); } catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Маркетплейс ─────────────────────────────────────────────────────────────
async function cbPaneMarket() {
  let d;
  try { d = await api(_cbPath('/listings?status=' + encodeURIComponent(CB.listingsStatus || ''))); } catch (e) { _cbPane(_cbErr(e)); return; }
  let h = '<div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' + [['pending', 'На проверке'], ['published', 'Опубликовано'], ['rejected', 'Отклонено'], ['', 'Все']].map(([k, l]) =>
    `<div class="chip${CB.listingsStatus === k ? ' on' : ''}" onclick="cbListingsFilter('${k}')">${l}</div>`).join('') + '</div>';
  h += '<div class="lst">';
  if (!(d.items || []).length) h += '<div class="empty">Пусто. Участники публикуют командами /offer, /request, /job, /cv, /project, /partner — публикации приходят сюда на проверку.</div>';
  for (const l of d.items || []) {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(l.kind_label)}: ${esc(l.title)}</div>` +
      `<div class="row-sub">${esc(l.status_label)}${l.category ? ' · ' + esc(l.category) : ''}${l.price != null ? ' · ' + Number(l.price).toLocaleString('ru-RU') + ' ₽' : ''} · ${esc(l.author_name || '—')}${l.author_verified ? ' ✅' : ''}${l.author_reputation ? ' · репутация ' + l.author_reputation : ''} · ${_cbDate(l.created_at)}` +
      (l.body ? `<div style="white-space:pre-wrap;margin-top:4px">${esc(l.body)}</div>` : '') +
      (l.reject_reason ? `<div style="color:var(--orange)">${esc(l.reject_reason)}</div>` : '') + '</div>' +
      (['pending', 'approved'].includes(l.status) ? `<div>${UI.button('✅ Опубликовать', 'cbListingApprove', l.id)} ${UI.button('❌ Отклонить', 'cbListingReject', l.id)}</div>` : '') +
      (l.status === 'published' ? `<div>${UI.button('Закрыть', 'cbListingClose', l.id)}</div>` : '') + '</div></div>';
  }
  h += '</div><div class="sec">Опубликовать от администрации</div>' + _cbCard(
    `<select id="cb-ls-kind" class="inp">${Object.entries(d.kinds || {}).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('')}</select>` +
    'Заголовок<input id="cb-ls-title" class="inp">Текст<textarea id="cb-ls-body" class="inp" rows="5"></textarea>' +
    'Категория<input id="cb-ls-cat" class="inp" placeholder="Трафик, разработка, дизайн…">Цена, ₽ (пусто — по договорённости)<input id="cb-ls-price" class="inp" inputmode="decimal">' +
    _cbHint('Участники указывают цену и категорию строками «Цена: 5000» и «Категория: …» в тексте /offer. Опубликованное предложение заказывают ответом /order — заказ появится во вкладке «Биржа и сделки».') +
    _cbBtn('📣 Опубликовать', 'cbListingCreate()'));
  _cbPane(h);
}
function cbListingsFilter(k) { CB.listingsStatus = k; cbPaneMarket(); }
async function _cbListingDecision(id, decision, reason) {
  try {
    await api(_cbPath('/listing/' + Number(id) + '/decision'), {method: 'POST', body: JSON.stringify({decision, reason: reason || ''})});
    toast(decision === 'approve' ? '📣 Одобрено — публикуется' : 'Готово'); cbPaneMarket();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbListingApprove(id) { _cbListingDecision(id, 'approve'); }
function cbListingReject(id) { const r = prompt('Причина отказа (увидите в журнале модерации)', ''); if (r !== null) _cbListingDecision(id, 'reject', r); }
function cbListingClose(id) { _cbListingDecision(id, 'close'); }
async function cbListingCreate() {
  try {
    await api(_cbPath('/listing'), {method: 'POST', body: JSON.stringify({kind: _cbVal('cb-ls-kind'), title: _cbVal('cb-ls-title'), body: _cbVal('cb-ls-body'),
      category: _cbVal('cb-ls-cat'), price: _cbVal('cb-ls-price')})});
    toast('📣 Публикуется'); cbPaneMarket();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Биржа: заказы, споры, отзывы ────────────────────────────────────────────
// Сделки ведут сами участники кнопками в личных сообщениях бота; здесь
// владелец видит оборот, историю каждого заказа и решает споры.
async function cbPaneExchange() {
  let d;
  const st = CB.ordersStatus || 'open';
  try { d = await api(_cbPath('/exchange?status=' + encodeURIComponent(st))); } catch (e) { _cbPane(_cbErr(e)); return; }
  CB.exchange = d;
  const s = d.stats || {};
  let h = UI.stats([
    {ico: '🔁', label: 'В работе', value: s.open ?? 0},
    {ico: '✅', label: 'Завершено', value: s.completed ?? 0, sub: s.completion_rate != null ? Math.round(s.completion_rate * 100) + '% доводят до конца' : ''},
    {ico: '💰', label: 'Оборот, ₽', value: Number(s.volume_rub || 0).toLocaleString('ru-RU'), sub: 'по завершённым, со слов сторон'},
    {ico: '⭐', label: 'Средняя оценка', value: s.avg_rating ?? '—', sub: (s.reviews || 0) + ' отзывов'},
    {ico: '⚖️', label: 'Споров открыто', value: s.disputes_open ?? 0},
  ]);
  h += _cbCard(_cbHint('Заказ создаёт участник ответом /order на опубликованное предложение. Дальше стороны жмут кнопки в личке бота: принять → в работе → сдано → подтвердить. Деньги через бота не проходят — цена здесь договорённость сторон. Спор решает администрация: здесь видна вся история заказа.'));
  h += '<div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' + [['open', 'Открытые'], ['disputed', 'Споры'], ['completed', 'Завершённые'], ['cancelled', 'Отменённые'], ['', 'Все']].map(([k, l]) =>
    `<div class="chip${st === k ? ' on' : ''}" onclick="${UI.call('cbOrdersFilter', k)}">${l}</div>`).join('') + '</div>';
  h += `<div class="sec">Заказы · ${d.total}</div><div class="lst">`;
  if (!d.orders.length) h += '<div class="empty">Заказов в этом срезе нет.</div>';
  d.orders.forEach((o, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">№${o.id} · ${esc(o.title)} · ${esc(o.status_label)}</div>` +
      `<div class="row-sub">${esc(o.buyer_name || o.buyer_tg)} → ${esc(o.seller_name || o.seller_tg)} · ${o.price != null ? Number(o.price).toLocaleString('ru-RU') + ' ' + esc(o.currency) : 'цена по договорённости'} · ${_cbDate(o.updated_at)}` +
      (o.status === 'disputed' && o.dispute_reason ? `<br>⚖️ Причина спора: ${esc(o.dispute_reason)}` : '') + '</div>' +
      `<div>${UI.button('📜 История', 'cbOrderOpen', i)}` +
      (o.status === 'disputed' ? ' ' + Object.entries(d.resolutions || {}).map(([k, l]) => UI.button(l, 'cbOrderResolve', i, k)).join(' ') : '') +
      '</div></div></div>';
  });
  h += '</div>';
  if (d.total > d.orders.length) h += `<div class="empty">Показаны последние ${d.orders.length} из ${d.total}. Сузьте срез фильтром выше.</div>`;
  h += '<div id="cb-order-card"></div>';
  _cbPane(h);
}
function cbOrdersFilter(k) { CB.ordersStatus = k; cbPaneExchange(); }
async function cbOrderOpen(i) {
  const o = CB.exchange && CB.exchange.orders[i];
  const box = document.getElementById('cb-order-card');
  if (!o || !box) return;
  let d;
  try { d = await api(_cbPath('/order/' + Number(o.id))); } catch (e) { box.innerHTML = _cbErr(e); return; }
  const x = d.order;
  let h = `<div class="sec">История заказа №${x.id}</div>` + _cbCard(
    (x.details ? `<div style="white-space:pre-wrap">${esc(x.details)}</div>` : '') +
    '<div class="lst">' + x.events.map(e => `<div class="row"><div class="row-body"><div class="row-title">${esc(_cbOrderSt(e.from_status) ? _cbOrderSt(e.from_status) + ' → ' : '')}${esc(_cbOrderSt(e.to_status))}</div><div class="row-sub">${esc(e.actor)} · ${_cbDate(e.created_at)}${e.note ? '<br>' + esc(e.note) : ''}</div></div></div>`).join('') + '</div>' +
    (x.reviews.length ? '<div class="sec">Отзывы</div><div class="lst">' + x.reviews.map(r =>
      `<div class="row"><div class="row-body"><div class="row-title">${'⭐'.repeat(Number(r.stars) || 0)}${r.hidden ? ' · скрыт' : ''}</div><div class="row-sub">${esc(r.body || 'без текста')}</div><div>${UI.button(r.hidden ? 'Показать' : 'Скрыть отзыв', 'cbReviewHide', r.id, r.hidden ? 0 : 1)}</div></div></div>`).join('') + '</div>' : ''));
  box.innerHTML = h;
  box.scrollIntoView({behavior: 'smooth'});
}
function _cbOrderSt(k) { return k ? ((CB.exchange && CB.exchange.statuses) || {})[k] || k : ''; }
async function cbOrderResolve(i, resolution) {
  const o = CB.exchange && CB.exchange.orders[i];
  if (!o) return;
  const label = (CB.exchange.resolutions || {})[resolution] || '';
  if (!await askConfirm(`Решить спор по заказу №${o.id}: ${label}? Решение окончательное, стороны получат уведомление.`)) return;
  const note = prompt('Пояснение для сторон (необязательно)', '') || '';
  try {
    await api(_cbPath('/order/' + Number(o.id) + '/resolve'), {method: 'POST', body: JSON.stringify({resolution, note})});
    toast('⚖️ Решение записано, стороны уведомляются');
    cbPaneExchange();
  } catch (e) { toast('⚠️ ' + errRu(e)); cbPaneExchange(); }
}
async function cbReviewHide(id, hide) {
  try { await api(_cbPath('/review/' + Number(id) + '/hide'), {method: 'POST', body: JSON.stringify({hidden: !!Number(hide)})}); toast('Готово'); cbPaneExchange(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Проекты участников (Venture Engine) ─────────────────────────────────────
// Проект заводит участник командой /venture, команду набирает /join. Здесь
// администрация видит все проекты, подбор кандидатов по графу и вехи.
async function cbPaneVentures() {
  let d;
  const st = CB.ventureStage || 'active';
  try { d = await api(_cbPath('/ventures?stage=' + encodeURIComponent(st))); } catch (e) { _cbPane(_cbErr(e)); return; }
  CB.ventures = d;
  let h = _cbCard(_cbHint('Участник заводит проект командой /venture (название, проблема, нужные роли), другие подают заявку /join. Автор решает заявки кнопками в личке бота. Прогресс — вехи с подтверждением «что сделано». Проект без событий 30 дней помечается как застывший.'));
  h += '<div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' + [['active', 'Активные'], ['idea', 'Идеи'], ['mvp', 'Первая версия'], ['closed', 'Закрытые'], ['', 'Все']].map(([k, l]) =>
    `<div class="chip${st === k ? ' on' : ''}" onclick="${UI.call('cbVenturesFilter', k)}">${l}</div>`).join('') + '</div>';
  h += `<div class="sec">Проекты · ${d.total}</div><div class="lst">`;
  if (!d.items.length) h += '<div class="empty">Проектов в этом срезе нет.</div>';
  for (const v of d.items) {
    h += `<div class="row"><div class="row-body"><div class="row-title">№${v.id} · ${esc(v.title)} · ${esc(v.stage_label)}${v.stale ? ' · 💤 застыл' : ''}</div>` +
      `<div class="row-sub">автор ${esc(v.lead_name || v.lead_tg)} · команда ${v.team} · открытых ролей ${v.open_roles}${v.open_role_titles ? ' (' + esc(v.open_role_titles) + ')' : ''} · заявок ${v.pending_apps} · вехи ${v.ms_done}/${v.ms_total}</div>` +
      `<div>${UI.button('Открыть', 'cbVentureOpen', v.id)}</div></div></div>`;
  }
  h += '</div><div id="cb-venture-card"></div>';
  _cbPane(h);
}
function cbVenturesFilter(k) { CB.ventureStage = k; cbPaneVentures(); }
async function cbVentureOpen(id) {
  const box = document.getElementById('cb-venture-card');
  if (!box) return;
  let d;
  try { d = await api(_cbPath('/venture/' + Number(id))); } catch (e) { box.innerHTML = _cbErr(e); return; }
  const v = d.venture;
  CB.venture = d;
  let h = `<div class="sec">№${v.id} «${esc(v.title)}»</div>` + _cbCard(
    (v.problem ? `<div style="white-space:pre-wrap">${esc(v.problem)}</div>` : '') +
    `Этап<select id="cb-vn-stage" class="inp">${Object.entries(d.stages).map(([k, l]) => `<option value="${k}"${v.stage === k ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>` +
    _cbBtn('Сменить этап', 'cbVentureStage()'));
  h += '<div class="sec">Команда и роли</div><div class="lst">' + (v.roles.length ? v.roles.map(r =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(r.title)} · ${r.status === 'filled' ? '✅ ' + esc(r.filled_name || r.filled_by_tg) : r.status === 'open' ? 'ищут' : 'отменена'}</div></div></div>`).join('') : '<div class="empty">Ролей нет</div>') + '</div>';
  h += _cbCard('Новая роль<input id="cb-vn-role" class="inp">' + _cbBtn('➕ Добавить роль', 'cbVentureRole()'));
  if (d.candidates.length) h += '<div class="sec">Кого позвать (по графу)</div><div class="lst">' + d.candidates.map(c =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(c.name)} → ${esc(c.role)}${c.open_to_intro ? '' : ' · 🔒 не открыт к знакомствам'}</div><div class="row-sub">${esc(c.why)}</div></div></div>`).join('') + '</div>';
  const apps = v.applications.filter(a => a.status === 'pending');
  h += `<div class="sec">Заявки · ждут ${apps.length}</div><div class="lst">` + (v.applications.length ? v.applications.map(a =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(a.name || a.tg_user_id)} → ${esc(a.role_title)} · ${esc(a.status_label)}</div><div class="row-sub">${esc(a.note || '')}</div>` +
    (a.status === 'pending' ? `<div>${UI.button('✅ Взять', 'cbVentureApp', a.id, 1)} ${UI.button('✖️ Отклонить', 'cbVentureApp', a.id, 0)}</div>` : '') + '</div></div>').join('') : '<div class="empty">Заявок не было</div>') + '</div>';
  h += `<div class="sec">Вехи · ${v.progress.done}/${v.progress.total}</div><div class="lst">` + v.milestones.map(m =>
    `<div class="row"><div class="row-body"><div class="row-title">${m.done_at ? '✅' : '○'} ${esc(m.title)}${m.due_date ? ' · до ' + esc(m.due_date) : ''}</div>${m.evidence ? `<div class="row-sub">${esc(m.evidence)}</div>` : ''}` +
    (m.done_at ? '' : `<div>${UI.button('Отметить выполненной', 'cbMilestoneDone', m.id)}</div>`) + '</div></div>').join('') + '</div>';
  h += _cbCard('Новая веха<input id="cb-vn-ms" class="inp">Срок<input id="cb-vn-due" class="inp" type="date">' + _cbBtn('➕ Добавить веху', 'cbVentureMilestone()'));
  h += '<div class="sec">Лента проекта</div><div class="lst">' + v.events.map(e =>
    `<div class="row"><div class="row-body"><div class="row-sub">${_cbDate(e.created_at)} · ${esc(e.actor)} · ${esc(e.note)}</div></div></div>`).join('') + '</div>';
  box.innerHTML = h;
  box.scrollIntoView({behavior: 'smooth'});
}
async function _cbVenturePost(path, body, okMsg) {
  const id = CB.venture && CB.venture.venture.id;
  try { await api(_cbPath(path), {method: 'POST', body: JSON.stringify(body)}); toast(okMsg); await cbPaneVentures(); if (id) cbVentureOpen(id); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbVentureStage() { _cbVenturePost('/venture/' + Number(CB.venture.venture.id) + '/stage', {stage: _cbVal('cb-vn-stage')}, 'Этап изменён'); }
function cbVentureRole() { _cbVenturePost('/venture/' + Number(CB.venture.venture.id) + '/role', {title: _cbVal('cb-vn-role')}, 'Роль добавлена'); }
function cbVentureMilestone() { _cbVenturePost('/venture/' + Number(CB.venture.venture.id) + '/milestone', {title: _cbVal('cb-vn-ms'), due: _cbVal('cb-vn-due')}, 'Веха добавлена'); }
function cbVentureApp(aid, accept) { _cbVenturePost('/venture_app/' + Number(aid), {accept: !!Number(accept)}, Number(accept) ? 'Принят в команду' : 'Отклонено'); }
function cbMilestoneDone(mid) {
  const evidence = prompt('Что именно сделано? Ссылка, цифра или результат — без этого веха не закрывается.', '');
  if (evidence) _cbVenturePost('/milestone/' + Number(mid) + '/done', {evidence}, '✅ Веха закрыта');
}

// ── Протокол доверия ────────────────────────────────────────────────────────
// Три слоя раздельно: заявлено (профиль), подтверждено (кем и как), вычислено
// (сделки, оценки, споры, стаж). Оценка — сумма слагаемых с объяснением.
function cbTrustOpen(tg) { CB.trustTg = Number(tg) || 0; cbTab('trust'); }
async function cbPaneTrust() {
  let v, p = null;
  try {
    v = await api(_cbPath('/verifications'));
    if (CB.trustTg) p = await api(_cbPath('/trust/' + Number(CB.trustTg)));
  } catch (e) { _cbPane(_cbErr(e)); return; }
  CB.trustMeta = v;
  let h = _cbCard(_cbHint('Откройте участника кнопкой «🔐 Доверие» во вкладке «Участники». Подтверждайте только то, что действительно проверили, и указывайте способ — участники видят его в карточке /trust.'));
  if (p) {
    const x = p.profile, c = x.computed;
    h += `<div class="sec">${esc(x.name)}${x.username ? ' · @' + esc(x.username) : ''} — доверие ${x.score}/100</div>`;
    h += _cbCard('<b>Из чего оценка</b><br>' + (x.explain.length ? x.explain.map(esc).join('<br>') : 'пока ничего: нет ни подтверждений, ни истории'));
    h += '<div class="sec">Заявлено участником</div>' + _cbCard(Object.keys(x.declared).length ? Object.entries(x.declared).map(([k, val]) =>
      `<b>${esc({specialization: 'Специализация', company: 'Компания', about: 'О себе', looking_for: 'Ищет', offers: 'Предлагает', interests: 'Интересы'}[k] || k)}:</b> ${esc(Array.isArray(val) ? val.join(', ') : val)}`).join('<br>') : 'Профиль не заполнен');
    h += '<div class="sec">Подтверждено администрацией</div><div class="lst">' + (x.verified.length ? x.verified.map(z =>
      `<div class="row"><div class="row-body"><div class="row-title">${esc(z.field_label)}${z.value ? ': ' + esc(z.value) : ''}</div><div class="row-sub">${esc(z.method_label)} · ${esc(z.verified_by || '')} · ${_cbDate(z.created_at)}${z.note ? '<br>' + esc(z.note) : ''}</div><div>${UI.button('Отозвать', 'cbTrustRevoke', z.id)}</div></div></div>`).join('') : '<div class="empty">Ничего не подтверждено</div>') + '</div>';
    h += _cbCard(`Что подтверждаете<select id="cb-tr-field" class="inp">${Object.entries(p.fields).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select>` +
      'Значение (компания, навык, должность)<input id="cb-tr-value" class="inp">' +
      `Как проверено<select id="cb-tr-method" class="inp">${Object.entries(p.methods).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select>` +
      'Заметка<input id="cb-tr-note" class="inp">' + _cbBtn('✅ Подтвердить', 'cbTrustVerify()'));
    h += '<div class="sec">Из истории</div>' + UI.stats([
      {ico: '🤝', label: 'Сделок', value: c.deals_as_seller + c.deals_as_buyer, sub: `исполнитель ${c.deals_as_seller}, заказчик ${c.deals_as_buyer}`},
      {ico: '⭐', label: 'Оценка', value: c.avg_rating ?? '—', sub: c.reviews + ' отзывов'},
      {ico: '⚖️', label: 'Проиграно споров', value: c.disputes_lost},
      {ico: '📅', label: 'В сообществе, дн.', value: c.tenure_days},
    ]);
    if (x.reviews.length) h += '<div class="lst">' + x.reviews.map(r => `<div class="row"><div class="row-body"><div class="row-title">${'⭐'.repeat(Number(r.stars) || 0)} · ${esc(r.author || 'участник')}</div><div class="row-sub">${esc(r.body || 'без текста')}</div></div></div>`).join('') + '</div>';
  }
  h += `<div class="sec">Действующие подтверждения · ${v.total}</div><div class="lst">` + (v.items.length ? v.items.map(z =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(z.name || z.tg_user_id)} · ${esc(z.field_label)}${z.value ? ': ' + esc(z.value) : ''}</div><div class="row-sub">${esc(z.method_label)} · ${_cbDate(z.created_at)}</div><div>${UI.button('Открыть', 'cbTrustOpen', z.tg_user_id)}</div></div></div>`).join('') : '<div class="empty">Подтверждений пока нет</div>') + '</div>';
  _cbPane(h);
}
async function cbTrustVerify() {
  try {
    await api(_cbPath('/trust/' + Number(CB.trustTg) + '/verify'), {method: 'POST', body: JSON.stringify({
      field: _cbVal('cb-tr-field'), value: _cbVal('cb-tr-value'), method: _cbVal('cb-tr-method'), note: _cbVal('cb-tr-note')})});
    toast('✅ Подтверждено'); cbPaneTrust();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbTrustRevoke(id) {
  if (!await askConfirm('Отозвать подтверждение? Оно останется в истории как отозванное.')) return;
  const reason = prompt('Причина отзыва', '') || '';
  try { await api(_cbPath('/verification/' + Number(id) + '/revoke'), {method: 'POST', body: JSON.stringify({reason})}); toast('Отозвано'); cbPaneTrust(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Модерация и закрытые клубы ──────────────────────────────────────────────
async function cbPaneModeration() {
  let d, cl;
  try { [d, cl] = await Promise.all([api(_cbPath('/moderation')), api(_cbPath('/clubs'))]); } catch (e) { _cbPane(_cbErr(e)); return; }
  const m = CB.cfg.moderation || {};
  const g = (d.guard || {}).settings || {};
  const chk = (k, l) => `<label class="chk-row" style="display:block;padding:3px 0"><input type="checkbox" id="cbm-${k}" ${(m[k] ?? g[k]) ? 'checked' : ''}> ${esc(l)}</label>`;
  const num = (k, l) => `<div>${esc(l)} <input class="inp" style="width:90px;display:inline-block" type="number" id="cbm-${k}" value="${Number(m[k] ?? g[k] ?? 0)}"></div>`;
  let h = _cbCard('<div style="font-weight:600">Модерация группы</div>' +
    _cbHint(d.guard ? (d.guard.is_active ? '«Охрана чатов» активна в этой группе.' : 'Охрана выключена — бот не администратор или был удалён.') : 'Охрана включится при развёртывании.') +
    chk('captcha', 'Капча новичку «Я не бот»') + num('captcha_timeout', 'Время на капчу, сек') +
    chk('antiflood', 'Антифлуд') + num('flood_count', 'Сообщений…') + num('flood_window', '…за секунд') +
    chk('antispam_links', 'Удалять ссылки от не-админов') + chk('antispam_forward', 'Удалять пересылки от не-админов') +
    chk('newbie_restrict', 'Новичкам — без медиа и ссылок первые минуты') + num('newbie_minutes', 'Минут ограничения') +
    num('max_warns', 'Предупреждений до наказания') +
    `<div>Наказание <select id="cbm-warn_action" class="inp" style="width:auto;display:inline-block">${[['mute', 'ограничить'], ['kick', 'исключить'], ['ban', 'заблокировать']].map(([v, l]) => `<option value="${v}"${(m.warn_action || g.warn_action) === v ? ' selected' : ''}>${l}</option>`).join('')}</select></div>` +
    'Стоп-слова (через запятую)<textarea id="cbm-stopwords" class="inp" rows="2">' + esc((m.stopwords || g.stopwords || []).join(', ')) + '</textarea>' +
    _cbBtn('💾 Применить сейчас', 'cbModerationSave()') + _cbHint('Применяется сразу — без развёртывания.'));
  h += `<div class="sec">Предупреждения · ${(d.warnings || []).length}</div><div class="lst">` + ((d.warnings || []).length ? d.warnings.slice(0, 30).map(w =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(String(w.user_id))}</div><div class="row-sub">предупреждений: ${w.count}</div></div></div>`).join('') : '<div class="empty">Нет</div>') + '</div>';
  h += '<div class="sec">Закрытые клубы</div>' + _cbCard('<div style="font-weight:600">Новый клуб — отдельная приватная группа</div>' +
    _cbHint('Добавьте бота администратором в приватную группу клуба с правом «Пригласительные ссылки». Участники, подходящие под правило, получат персональные одноразовые ссылки.') +
    'Группа клуба<input id="cb-club-chat" class="inp" placeholder="id -100… или @username">Название<input id="cb-club-title" class="inp">' +
    '<label class="chk-row"><input type="checkbox" id="cb-club-ver" checked> только верифицированные</label><br>Минимальная репутация<input id="cb-club-rep" class="inp" type="number" value="0">' +
    _cbBtn('➕ Добавить клуб', 'cbClubSave()'));
  h += '<div class="lst">' + ((cl.items || []).length ? cl.items.map(c =>
    `<div class="row"><div class="row-body"><div class="row-title">🔐 ${esc(c.title)}</div><div class="row-sub">${c.access_rule.verified ? 'верифицированные' : 'все'}${c.access_rule.min_reputation ? ' · репутация от ' + c.access_rule.min_reputation : ''} · приглашено ${c.invited}</div>` +
    `<div>${UI.button('Кто проходит', 'cbClubMembers', c.id)} ${UI.button('🔗 Разослать приглашения', 'cbClubInvite', c.id)}</div><div id="cb-club-m-${Number(c.id)}"></div></div></div>`).join('') : '<div class="empty">Клубов нет</div>') + '</div>';
  h += '<div class="sec">Журнал модерации</div><div class="lst">' + ((d.mod_log || []).length ? d.mod_log.map(l =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(l.action_label)}</div><div class="row-sub">${esc(l.details)} · ${esc(l.actor)} · ${_cbDate(l.created_at)}</div></div></div>`).join('') : '<div class="empty">Пусто</div>') + '</div>';
  _cbPane(h);
}
async function cbModerationSave() {
  const keys = ['captcha', 'antiflood', 'antispam_links', 'antispam_forward', 'newbie_restrict'];
  const nums = ['captcha_timeout', 'flood_count', 'flood_window', 'newbie_minutes', 'max_warns'];
  const mod = {};
  keys.forEach(k => { mod[k] = _cbChk('cbm-' + k); });
  nums.forEach(k => { mod[k] = Number(_cbVal('cbm-' + k)) || 1; });
  mod.warn_action = _cbVal('cbm-warn_action');
  mod.stopwords = _cbVal('cbm-stopwords').split(',').map(x => x.trim()).filter(Boolean);
  try {
    await api(_cbPath('/moderation'), {method: 'POST', body: JSON.stringify({moderation: mod})});
    CB.cfg.moderation = Object.assign({}, CB.cfg.moderation, mod); CB.com.config.moderation = CB.cfg.moderation;
    toast('✅ Модерация применена');
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbClubSave() {
  try {
    await api(_cbPath('/club'), {method: 'POST', body: JSON.stringify({chat: _cbVal('cb-club-chat'), title: _cbVal('cb-club-title'),
      rule: {verified: _cbChk('cb-club-ver'), min_reputation: Number(_cbVal('cb-club-rep')) || 0}})});
    toast('✅ Клуб добавлен'); cbPaneModeration();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbClubMembers(id) {
  const el = document.getElementById('cb-club-m-' + Number(id));
  try {
    const d = await api(_cbPath('/club/' + Number(id) + '/members'));
    el.innerHTML = (d.items || []).length ? d.items.map(m => `<div>• ${esc(m.full_name || m.username || m.tg_user_id)}${esc(m.invite_link ? ' — ' + m.invite_link : ' — ещё не приглашён')}</div>`).join('') : _cbHint('Под правило пока никто не подходит.');
  } catch (e) { el.innerHTML = _cbErr(e); }
}
async function cbClubInvite(id) {
  if (!await askConfirm('Создать персональные одноразовые ссылки всем, кто проходит правило, и отправить их в личные сообщения (дойдёт тем, кто запускал бота)?')) return;
  try { await api(_cbPath('/club/' + Number(id) + '/invite'), {method: 'POST', body: '{}'}); toast('🔐 Приглашения рассылаются — ход в «Развёртывании»'); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Автоматизация: ИИ-настройки, источники, операции ────────────────────────
async function cbPaneAutomation() {
  let ai;
  try { ai = await api(_cbPath('/ai')); } catch (e) { _cbPane(_cbErr(e)); return; }
  const s = ai.settings;
  const days = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
  let h = _cbCard('<div style="font-weight:600">Автономность ИИ-менеджера</div>' +
    Object.entries(ai.autonomy).map(([k, l]) => `<label style="display:block;padding:4px 0"><input type="radio" name="cb-aut" value="${k}" ${s.autonomy === k ? 'checked' : ''}> ${esc(l)}</label>`).join(''));
  h += _cbCard('<div style="font-weight:600">Расписание (время МСК)</div>' +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-daily" ${s.daily_digest ? 'checked' : ''}> ежедневный дайджест в</label><input id="cba-dh" class="inp" type="number" min="0" max="23" value="${Number(s.daily_hour)}">` +
    `<label class="chk-row" style="display:block;margin-top:6px"><input type="checkbox" id="cba-weekly" ${s.weekly_digest ? 'checked' : ''}> еженедельный дайджест</label>` +
    `<select id="cba-wd" class="inp">${days.map((d, i) => `<option value="${i}"${Number(s.weekly_day) === i ? ' selected' : ''}>${d}</option>`).join('')}</select>` +
    `<input id="cba-wh" class="inp" type="number" min="0" max="23" value="${Number(s.weekly_hour)}">` +
    `Раздел для дайджестов<select id="cba-sec" class="inp">${_cbSecOptions(s.digest_section, true)}</select>`);
  h += _cbCard('<div style="font-weight:600">Стиль и проверка</div>' +
    `Тон<input id="cba-tone" class="inp" value="${esc(s.tone)}">Аудитория<input id="cba-aud" class="inp" value="${esc(s.audience)}">` +
    `Объём<select id="cba-len" class="inp">${[['short', 'коротко'], ['medium', 'средне'], ['long', 'подробно']].map(([v, l]) => `<option value="${v}"${s.length === v ? ' selected' : ''}>${l}</option>`).join('')}</select>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-emoji" ${s.emoji ? 'checked' : ''}> эмодзи</label>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-fc" ${s.fact_check ? 'checked' : ''}> проверять факты по источникам</label>` +
    `Приоритетные темы (через запятую)<input id="cba-focus" class="inp" value="${esc((s.focus_topics || []).join(', '))}">` +
    `Запрещено<input id="cba-forb" class="inp" value="${esc(s.forbidden)}">` + _cbBtn('💾 Сохранить настройки', 'cbAiSettingsSave()'));
  h += _cbCard('<div style="font-weight:600">🤖 Живой агент в чате</div>' +
    _cbHint('Отвечает участникам в группе на вопросы по базе знаний — без команд. Если в базе ответа нет, молчит. Отвечает не чаще раза в ~25 секунд на чат, со ссылками на источники.') +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-live" ${s.live_answers ? 'checked' : ''}> включить живого агента</label>` +
    `Когда отвечать<select id="cba-livemode" class="inp">${[['mentions', 'только когда обратились к боту (@упоминание или реплай)'], ['questions', 'на любой вопрос в чате']].map(([v, l]) => `<option value="${v}"${s.live_mode === v ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>` +
    _cbHint('Агент отвечает только по одобренной базе знаний. Чтобы ему было что отвечать, наполните её во вкладке «Знания» (импорт архива) и «Контент-студия».') +
    _cbBtn('💾 Сохранить настройки', 'cbAiSettingsSave()'));
  h += '<div class="sec">Источники новостей (RSS/Atom)</div>' + _cbCard(
    ((ai.sources || []).length ? ai.sources.map(x => `<div>• ${esc(x.title || x.url)} <span style="color:var(--hint)">${x.last_error ? '⚠️ ' + esc(x.last_error) : x.last_fetch_at ? 'ок, ' + _cbDate(x.last_fetch_at) : 'ещё не читался'}</span> ${UI.button('🗑', 'cbSourceDel', x.id)}</div>`).join('') : _cbHint('Источников нет.')) +
    'Ссылка на ленту<input id="cba-src-url" class="inp" placeholder="https://…/rss">Название<input id="cba-src-title" class="inp">' + _cbBtn('➕ Добавить источник', 'cbSourceAdd()', 'sec'));
  h += '<div class="sec">Мониторинг операций</div><div class="lst" id="cb-ops"></div>';
  _cbPane(h);
  cbLoadOps();
}
async function cbAiSettingsSave() {
  const aut = document.querySelector('input[name="cb-aut"]:checked');
  const body = {autonomy: aut ? aut.value : 'review', daily_digest: _cbChk('cba-daily'), daily_hour: Number(_cbVal('cba-dh')),
    weekly_digest: _cbChk('cba-weekly'), weekly_day: Number(_cbVal('cba-wd')), weekly_hour: Number(_cbVal('cba-wh')),
    digest_section: _cbVal('cba-sec'), tone: _cbVal('cba-tone'), audience: _cbVal('cba-aud'), length: _cbVal('cba-len'),
    emoji: _cbChk('cba-emoji'), fact_check: _cbChk('cba-fc'), forbidden: _cbVal('cba-forb'),
    live_answers: _cbChk('cba-live'), live_mode: _cbVal('cba-livemode'),
    focus_topics: _cbVal('cba-focus').split(',').map(x => x.trim()).filter(Boolean)};
  try { await api(_cbPath('/ai/settings'), {method: 'PUT', body: JSON.stringify(body)}); toast('✅ Настройки сохранены'); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbSourceAdd() {
  try { await api(_cbPath('/ai/source'), {method: 'POST', body: JSON.stringify({url: _cbVal('cba-src-url'), title: _cbVal('cba-src-title')})}); cbPaneAutomation(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbSourceDel(id) {
  if (!await askConfirm('Удалить источник новостей? ИИ-менеджер перестанет его читать.')) return;
  try { await api(_cbPath('/ai/source/' + Number(id)), {method: 'DELETE'}); cbPaneAutomation(); } catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Аналитика ───────────────────────────────────────────────────────────────
async function cbPaneAnalytics() {
  const days = CB.days || 30;
  let d;
  try { d = await api(_cbPath('/analytics?days=' + days)); } catch (e) { _cbPane(_cbErr(e)); return; }
  const m = d.members || {};
  let h = '<div style="padding:0 16px 8px">' + UI.segmented([{value: 7, label: '7 дней'}, {value: 30, label: '30 дней'}, {value: 90, label: '90 дней'}], days, 'cbDays') + '</div>';
  h += UI.stats([
    {ico: '👥', label: 'Участников', value: m.members ?? null, sub: `+${m.new_7d || 0} за неделю`},
    {ico: '💬', label: 'Активных за 7 дней', value: m.active_7d ?? null},
    {ico: '🪪', label: 'Заполнили профиль', value: m.profiles ?? null},
    {ico: '📣', label: 'Опубликовано предложений', value: (d.listings || {}).published ?? null},
  ]);
  const max = Math.max(1, ...(d.daily || []).map(x => x.messages));
  h += '<div class="sec">Сообщения по дням</div>' + _cbCard((d.daily || []).length ? '<div style="display:flex;align-items:flex-end;gap:2px;height:110px">' +
    d.daily.map(x => `<div title="${esc(x.day)}: ${x.messages} сообщ., +${x.joins} / −${x.leaves}" style="flex:1;background:var(--accent,#5b8cff);border-radius:3px 3px 0 0;min-height:2px;height:${Math.round(100 * x.messages / max)}%"></div>`).join('') + '</div>' +
    `<div style="font-size:var(--fs-sm);color:var(--hint)">Вступили: ${d.daily.reduce((a, x) => a + x.joins, 0)} · вышли: ${d.daily.reduce((a, x) => a + x.leaves, 0)}</div>` : _cbHint('Данные появятся, когда в группе начнут писать.'));
  h += '<div class="sec">Активность разделов</div><div class="lst">' + (d.sections || []).map(s =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(s.title)}${s.closed ? ' 🔒' : ''}</div><div class="row-sub">сообщений: ${s.messages}</div></div></div>`).join('') + '</div>';
  if ((d.structure_tips || []).length) h += '<div class="sec">Что улучшить</div>' + d.structure_tips.map(s => _cbCard(esc(s))).join('');
  h += '<div class="sec">Лидеры репутации</div><div class="lst">' + ((d.top_members || []).filter(x => x.reputation > 0).map(x =>
    `<div class="row"><div class="row-body"><div class="row-title">${esc(x.full_name || x.username || x.tg_user_id)} ${x.verified ? '✅' : ''}</div><div class="row-sub">репутация ${x.reputation} · сообщений ${x.messages}</div></div></div>`).join('') || '<div class="empty">Пока никого</div>') + '</div>';
  h += '<div class="sec">Интересы участников</div>' + _cbCard((d.interests || []).map(i => `${esc(i.label)} (${i.count})`).join(' · ') || _cbHint('Нет данных'));
  _cbPane(h);
}
function cbDays(v) { CB.days = Number(v); cbPaneAnalytics(); }

// ── Настройки ───────────────────────────────────────────────────────────────
function cbPaneSettings() {
  const c = CB.com, info = c.chat_info || {};
  let h = _cbCard('<div style="font-weight:600">Группа</div>' +
    `<div>${esc(info.title || c.title)}${info.username ? ' · @' + esc(info.username) : ''}</div>` +
    `<div style="color:var(--hint);font-size:var(--fs-sm)">id ${esc(String(c.tg_chat_id))} · темы ${info.is_forum ? 'включены' : 'выключены'}</div>` +
    ((info.missing_rights || []).length ? `<div style="color:var(--orange)">Не хватает прав бота: ${esc(info.missing_rights.join(', '))}</div>` : '') +
    _cbBtn('🔄 Проверить группу и права', 'cbRecheck()', 'sec') +
    (_cbAddBotLink() ? `<a class="btn btn-sec" style="display:inline-block;margin:4px 0" href="${esc(_cbAddBotLink())}" target="_blank" rel="noopener">➕ Выдать боту права заново</a>` : ''));
  h += _cbCard('<div style="font-weight:600">Шаблон</div>' + `<div>Создано из: ${esc(c.template_key || '—')}</div>` + _cbBtn('💾 Сохранить как шаблон', 'cbSaveAsTemplate()', 'sec'));
  h += _cbCard('<div style="font-weight:600">Журнал развёртывания</div>' +
    `<div>Элементов развёрнуто: ${(CB.ledger || {}).done || 0}${(CB.ledger || {}).failed ? ', с ошибкой: ' + CB.ledger.failed : ''}${(CB.ledger || {}).claimed ? ', прервано: ' + CB.ledger.claimed : ''}</div>`);
  h += _cbCard('<div style="font-weight:600">Архив</div>' + _cbHint('Сообщество уйдёт из списка; группа и всё, что в ней создано, останутся в Telegram.') + _cbBtn('🗄 В архив', 'cbArchive()', 'sec'));
  _cbPane(h);
}
async function cbArchive() {
  if (!await askConfirm('Убрать сообщество в архив? В Telegram ничего не удаляется.')) return;
  try { await api(_cbPath(''), {method: 'DELETE'}); cbBack(); cbLoadOverview(); } catch (e) { toast('⚠️ ' + errRu(e)); }
}


// ── Граф сообщества ─────────────────────────────────────────────────────────
// Узлы — то, что участники сообщили сами (/me, заявки биржи) или завёл
// владелец; у каждого видно происхождение: заявлено / подтверждено / вычислено.
async function cbPaneGraph() {
  const q = CB.graphQ || '', kinds = CB.graphKinds || '';
  let d, v;
  try {
    [d, v] = await Promise.all([
      api(_cbPath('/graph?q=' + encodeURIComponent(q) + '&kinds=' + encodeURIComponent(kinds) + (CB.graphStale ? '&stale=1' : ''))),
      api(_cbPath('/graph/view?kinds=' + encodeURIComponent(kinds) + (CB.graphCenter ? '&center=' + Number(CB.graphCenter) : '')))]);
  } catch (e) { _cbPane(_cbErr(e)); return; }
  const st = d.stats;
  CB.graphKindsMap = st.kinds;
  let h = UI.stats([
    {ico: '👤', label: 'Участников в графе', value: st.by_kind.member},
    {ico: '🧩', label: 'Компетенций', value: st.by_kind.skill},
    {ico: '🔎', label: 'Потребностей', value: st.by_kind.need},
    {ico: '🔗', label: 'Связей', value: st.edges},
  ]);
  h += _cbCard(_cbHint('Граф строится только из того, что участники сообщили сами (/me, «Ищу», «Предлагаю», заявки биржи), и из карточек, которые вы завели. Переписка не читается. Подтверждённое вами отмечено отдельно от заявленного.') +
    `<input id="cb-graph-q" class="inp" placeholder="Поиск: навык, компания, актив…" value="${esc(q)}" onkeydown="if(event.key==='Enter')cbGraphSearch()">` +
    '<div class="filter-chips" style="flex-wrap:wrap;margin-top:6px">' +
    [['', 'Все']].concat(Object.entries(st.kinds)).map(([k, l]) => `<div class="chip${kinds === k ? ' on' : ''}" onclick="${UI.call('cbGraphKind', k)}">${esc(l)}</div>`).join('') +
    `<div class="chip${CB.graphStale ? ' on' : ''}" onclick="cbGraphStale()">⏳ Устаревшие · ${st.stale}</div></div>` +
    _cbBtn('🔄 Пересобрать из профилей', 'cbGraphRebuild()', 'sec') + _cbBtn('➕ Добавить узел', 'cbGraphAddForm()', 'sec') +
    '<div id="cb-graph-add"></div>');
  h += '<div class="sec">Карта' + (CB.graphCenter ? ' · окрестность узла ' + _cbBtn('Показать всё', 'cbGraphCenter(0)', 'sec') : '') + '</div>';
  h += _cbCard(_cbGraphSvg(v));
  h += `<div class="sec">Узлы · ${d.total}</div><div class="lst">`;
  if (!d.items.length) h += '<div class="empty">Ничего не нашлось. Граф наполняется, когда участники заполняют профиль командой /me в группе.</div>';
  d.items.forEach(e => {
    h += `<div class="row tap" onclick="cbGraphOpen(${Number(e.id)})"><div class="row-body"><div class="row-title">${esc(e.emoji + ' ' + e.title)}</div>` +
      `<div class="row-sub">${esc(e.kind_label)} · связей ${Number(e.degree)} · ${esc(e.provenance_label)} · ${esc(e.visibility_label)}${e.stale ? ' · ⏳ давно не подтверждалось' : ''}</div></div></div>`;
  });
  h += '</div><div id="cb-graph-card"></div>';
  if (st.top_skills.length) h += '<div class="sec">Компетенции сообщества</div>' + _cbCard(st.top_skills.map(x => `${esc(x.title)} · ${Number(x.members)}`).join('<br>'));
  _cbPane(h);
}

function _cbGraphSvg(v) {
  const nodes = v.nodes || [], edges = v.edges || [];
  if (!nodes.length) return _cbHint('Пока пусто.');
  const W = 340, H = 340, cx = W / 2, cy = H / 2;
  const pos = {};
  const center = CB.graphCenter ? nodes.find(n => n.id === Number(CB.graphCenter)) : null;
  const ring = center ? nodes.filter(n => n !== center) : nodes;
  if (center) pos[center.id] = [cx, cy];
  const order = ring.slice().sort((a, b) => (a.kind > b.kind ? 1 : a.kind < b.kind ? -1 : a.id - b.id));
  order.forEach((n, i) => {
    const a = 2 * Math.PI * i / Math.max(1, order.length);
    const r = center ? 130 : (i % 2 ? 150 : 115);
    pos[n.id] = [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  });
  const col = {member: 'var(--accent)', skill: 'var(--green)', need: 'var(--orange)', service: '#8e7cc3',
               company: '#5b9bd5', project: '#e06666', asset: '#c27ba0', resource: '#999'};
  let svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:420px;display:block;margin:auto">`;
  edges.forEach(e => {
    const a = pos[e.src_id], b = pos[e.dst_id];
    if (!a || !b) return;
    svg += `<line x1="${a[0].toFixed(1)}" y1="${a[1].toFixed(1)}" x2="${b[0].toFixed(1)}" y2="${b[1].toFixed(1)}" stroke="var(--hint)" stroke-opacity="0.35" stroke-width="${e.provenance === 'verified' ? 1.6 : 0.8}"${e.rel === 'needs' ? ' stroke-dasharray="3 2"' : ''}><title>${esc(e.rel_label)}</title></line>`;
  });
  nodes.forEach(n => {
    const p = pos[n.id];
    if (!p) return;
    const big = center && n.id === center.id;
    svg += `<g style="cursor:pointer" onclick="cbGraphCenter(${Number(n.id)})"><circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${big ? 9 : 5}" fill="${col[n.kind] || 'var(--hint)'}"${n.provenance === 'verified' ? ' stroke="var(--text)" stroke-width="1.5"' : ''}><title>${esc(n.emoji + ' ' + n.title)}</title></circle>` +
      (nodes.length <= 40 || big ? `<text x="${(p[0] + 7).toFixed(1)}" y="${(p[1] + 3).toFixed(1)}" font-size="8" fill="var(--text)">${esc(n.title.slice(0, 18))}</text>` : '') + '</g>';
  });
  return svg + '</svg>' + _cbHint('Цвет — вид узла, обводка — подтверждено, пунктир — «ищет». Нажмите на узел, чтобы увидеть его окрестность.');
}

function cbGraphSearch() { CB.graphQ = (document.getElementById('cb-graph-q') || {}).value || ''; cbPaneGraph(); }
function cbGraphKind(k) { CB.graphKinds = k; cbPaneGraph(); }
function cbGraphStale() { CB.graphStale = !CB.graphStale; cbPaneGraph(); }
function cbGraphCenter(id) { CB.graphCenter = Number(id) || 0; cbPaneGraph().then(() => { if (id) cbGraphOpen(id); }); }

async function cbGraphRebuild() {
  try {
    const r = await api(_cbPath('/graph/rebuild'), {method: 'POST', body: '{}'});
    toast(`✅ Граф пересобран: участников ${r.members}, компаний ${r.companies}, заявок ${r.listings}`);
    cbPaneGraph();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

async function cbGraphOpen(id) {
  const el = document.getElementById('cb-graph-card');
  if (!el) return;
  el.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let e;
  try { e = (await api(_cbPath('/graph/entity/' + Number(id)))).entity; } catch (err) { el.innerHTML = errHtml(errRu(err, 'Не удалось загрузить узел'), 'cbGraphOpen(' + Number(id) + ')'); return; }
  CB.graphOpen = e;
  let h = `<div style="font-weight:600">${esc(e.emoji + ' ' + e.title)}</div>` +
    _cbHint(`${e.kind_label} · ${e.provenance_label}${e.verify_note ? ' (' + e.verify_note + ')' : ''} · ${e.visibility_label}${e.stale ? ' · давно не подтверждалось' : ''}`) +
    (e.description ? `<div style="margin:6px 0;white-space:pre-wrap">${esc(e.description)}</div>` : '');
  if (e.links.length) {
    h += '<div style="margin-top:6px">' + e.links.map(l => `<div>• ${esc(l.rel_label)} — <a href="#" onclick="cbGraphCenter(${Number(l.id)});return false">${esc(l.emoji + ' ' + l.title)}</a> <span style="color:var(--hint)">${esc(l.edge_provenance_label)}</span></div>`).join('') + '</div>';
  } else h += _cbHint('Связей нет.');
  h += '<div style="margin-top:8px">' +
    _cbBtn(e.provenance === 'verified' ? 'Снять подтверждение' : '✅ Подтвердить', 'cbGraphVerify()', 'sec') +
    _cbBtn('🕒 Данные актуальны', 'cbGraphFresh()', 'sec') +
    (e.kind === 'project' ? _cbBtn('👥 Собрать команду', 'cbGraphTeam()') : '') +
    (e.kind !== 'member' ? _cbBtn('🗄 В архив', 'cbGraphArchive()', 'sec') : '') + '</div><div id="cb-graph-team"></div>';
  el.innerHTML = _cbCard(h);
  el.scrollIntoView({behavior: 'smooth', block: 'start'});
}

async function cbGraphVerify() {
  const e = CB.graphOpen;
  if (!e) return;
  let note = '';
  if (e.provenance !== 'verified') {
    note = prompt('Чем подтверждено? (например: «скрин статистики канала», «договор»)', '');
    if (note === null) return;
  }
  try {
    await api(_cbPath('/graph/entity/' + Number(e.id) + '/verify'), {method: 'POST', body: JSON.stringify({verified: e.provenance !== 'verified', note})});
    toast('Сохранено'); cbGraphOpen(e.id);
  } catch (err) { toast('⚠️ ' + errRu(err)); }
}
async function cbGraphFresh() {
  const e = CB.graphOpen;
  if (!e) return;
  try { await api(_cbPath('/graph/entity/' + Number(e.id) + '/confirm'), {method: 'POST', body: '{}'}); toast('Отмечено как актуальное'); cbGraphOpen(e.id); }
  catch (err) { toast('⚠️ ' + errRu(err)); }
}
async function cbGraphArchive() {
  const e = CB.graphOpen;
  if (!e || !await askConfirm(`Убрать «${e.title}» из графа в архив? Связи останутся в истории, в подборе узел участвовать перестанет.`)) return;
  try { await api(_cbPath('/graph/entity/' + Number(e.id)), {method: 'DELETE'}); toast('В архиве'); CB.graphOpen = null; cbPaneGraph(); }
  catch (err) { toast('⚠️ ' + errRu(err)); }
}
async function cbGraphTeam() {
  const e = CB.graphOpen, el = document.getElementById('cb-graph-team');
  if (!e || !el) return;
  el.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const t = await api(_cbPath('/graph/entity/' + Number(e.id) + '/team'));
    if (!t.roles) { el.innerHTML = _cbHint('У проекта не указаны роли. Добавьте проект заново с перечнем ролей.'); return; }
    el.innerHTML = '<div style="margin-top:8px;font-weight:600">Команда</div>' +
      t.team.map(m => `<div>• <b>${esc(m.role)}</b>: ${esc(m.member)} <span style="color:var(--hint)">— ${esc(m.why)}${m.alternatives.length ? '; ещё: ' + esc(m.alternatives.join(', ')) : ''}</span></div>`).join('') +
      (t.missing.length ? `<div style="color:var(--orange);margin-top:4px">Не нашлось в сообществе: ${esc(t.missing.join(', '))}</div>` : '');
  } catch (err) { el.innerHTML = errHtml(errRu(err, 'Не удалось собрать команду'), 'cbGraphTeam()'); }
}

async function cbGraphAddForm() {
  const el = document.getElementById('cb-graph-add');
  if (!el) return;
  let ms = [];
  try { ms = (await api(_cbPath('/members?limit=200'))).items || []; } catch (e) { /* без списка — узел сообщества */ }
  const kinds = Object.entries(CB.graphKindsMap || {}).filter(([k]) => k !== 'member');
  el.innerHTML = '<div style="margin-top:8px">' +
    '<select id="cb-ga-kind" class="inp">' + kinds.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('') + '</select>' +
    '<input id="cb-ga-title" class="inp" placeholder="Название (например: «Канал о крипте 80К», «API парсинга чатов»)">' +
    '<textarea id="cb-ga-desc" class="inp" rows="3" placeholder="Описание: цифры, условия, контакты для связи"></textarea>' +
    '<input id="cb-ga-roles" class="inp" placeholder="Для проекта — нужные роли через запятую: разработчик ботов, дизайнер, юрист">' +
    '<select id="cb-ga-owner" class="inp"><option value="">— узел сообщества, без владельца —</option>' +
    ms.map(m => `<option value="${Number(m.tg_user_id)}">${esc(m.full_name || m.username || m.tg_user_id)}</option>`).join('') + '</select>' +
    '<select id="cb-ga-vis" class="inp"><option value="members">Видно участникам</option><option value="public">Видно всем</option><option value="admins">Только администрации</option></select>' +
    _cbBtn('💾 Добавить', 'cbGraphAdd()') + '</div>';
}
async function cbGraphAdd() {
  const g = id => (document.getElementById(id) || {}).value || '';
  const body = {kind: g('cb-ga-kind'), title: g('cb-ga-title').trim(), description: g('cb-ga-desc').trim(),
                roles: g('cb-ga-roles').split(',').map(x => x.trim()).filter(Boolean),
                owner_tg_user_id: g('cb-ga-owner') ? Number(g('cb-ga-owner')) : null, visibility: g('cb-ga-vis')};
  if (!body.title) { toast('Укажите название'); return; }
  try { const r = await api(_cbPath('/graph/entity'), {method: 'POST', body: JSON.stringify(body)}); toast('✅ Добавлено'); await cbPaneGraph(); cbGraphOpen(r.entity.id); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Возможности ─────────────────────────────────────────────────────────────
async function cbPaneOpps() {
  let d;
  try { d = await api(_cbPath('/opportunities')); } catch (e) { _cbPane(_cbErr(e)); return; }
  CB.opps = d;
  const s = d.intro_stats || {};
  let h = UI.stats([
    {ico: '🎯', label: 'Совпадений', value: d.matches.length},
    {ico: '🔁', label: 'Взаимных пар', value: d.mutual.length},
    {ico: '🤝', label: 'Знакомств принято', value: s.accepted ?? 0, sub: s.accept_rate != null ? `${s.accept_rate}% от решённых` : ''},
    {ico: '💼', label: 'С результатом', value: s.success ?? 0, sub: s.success_rate != null ? `${s.success_rate}% от принятых` : ''},
  ]);
  h += _cbCard(_cbHint('Подбор идёт по графу: потребность участника («Ищу», запросы биржи) ↔ компетенции, услуги и активы других. У каждой рекомендации — причина. Знакомство уходит адресату запросом, контакт откроется только после его согласия. Участники сами видят подбор командой /match — там только те, кто открыт к знакомствам.'));
  h += '<div class="sec">Кто кому может помочь</div><div class="lst">';
  if (!d.matches.length) h += '<div class="empty">Совпадений пока нет. Они появятся, когда участники заполнят «Ищу» и «Предлагаю» в профиле (/me) или опубликуют запросы на бирже.</div>';
  d.matches.slice(0, 40).forEach((m, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(m.seeker || 'участник')} → ${esc(m.candidate)}${m.open_to_intro ? '' : ' · 🔒 не открыт к знакомствам'}</div>` +
      `<div class="row-sub">${esc(m.why)} · оценка ${m.score}</div>` +
      `<div>${UI.button('🤝 Предложить знакомство', 'cbIntroFromMatch', i)}</div></div></div>`;
  });
  h += '</div>';
  if (d.mutual.length) {
    h += '<div class="sec">Взаимовыгодные пары</div><div class="lst">' + d.mutual.map(p =>
      `<div class="row"><div class="row-body"><div class="row-title">${esc(p.a)} ⇄ ${esc(p.b)}</div><div class="row-sub">${esc(p.why)}</div></div></div>`).join('') + '</div>';
  }
  h += '<div class="sec">Знакомства</div><div class="lst">';
  if (!d.intros.length) h += '<div class="empty">Запросов знакомства ещё не было.</div>';
  d.intros.forEach((x, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(x.from_name || x.from_tg)} → ${esc(x.to_name || x.to_tg)} · ${esc(x.status_label)}</div>` +
      `<div class="row-sub">${esc(x.reason)} · ${_cbDate(x.created_at)}${x.origin !== 'member' ? ' · предложено администрацией' : ''}${x.outcome ? ' · итог: ' + esc(x.outcome_label) + (x.outcome_note ? ' — ' + esc(x.outcome_note) : '') : ''}</div>` +
      (x.status === 'accepted' && !x.outcome ? '<div>' + Object.entries(d.outcomes).map(([k, l]) => UI.button(l, 'cbIntroOutcome', i, k)).join(' ') + '</div>' : '') +
      '</div></div>';
  });
  h += '</div>';
  _cbPane(h);
}

async function cbIntroFromMatch(i) {
  const m = CB.opps && CB.opps.matches[i];
  if (!m) return;
  const reason = prompt(`Причина знакомства — её увидит ${m.candidate}:`, `${m.seeker || 'Участник'} ищет «${m.need}», а у вас есть «${m.via}».`);
  if (reason === null) return;
  try {
    await api(_cbPath('/intro'), {method: 'POST', body: JSON.stringify({from_tg: m.seeker_id, to_tg: m.candidate_id, reason, entity_id: m.need_id})});
    toast('📨 Запрос отправляется адресату в личные сообщения');
    cbPaneOpps();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbIntroOutcome(i, outcome) {
  const x = CB.opps && CB.opps.intros[i];
  if (!x) return;
  const note = outcome === 'no_result' ? '' : (prompt('Коротко: что получилось? (необязательно)', '') || '');
  try {
    await api(_cbPath('/intro/' + Number(x.id) + '/outcome'), {method: 'POST', body: JSON.stringify({outcome, note})});
    toast('Итог записан'); cbPaneOpps();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}


// ── Администрация: команда ИИ-агентов ──────────────────────────────────────
// Агенты кладут ПРЕДЛОЖЕНИЯ в общий журнал. Применяет владелец; при
// автономности «авто» — само, но только безопасное (черновики, сводки).
async function cbPaneAgents() {
  const cid = Number(CB.com?.id), pane = document.getElementById('cb-pane'), scope = _editorAuth();
  const view = CB.agentsView = (CB.agentsView || 0) + 1;
  const active = () => !!scope && scope === _editorAuth() && Number(CB.com?.id) === cid &&
    CB.tab === 'agents' && CB.agentsView === view && pane?.isConnected && pane.closest('.screen.show');
  let d;
  try { d = await api(_cbPath('/agents' + (CB.agentsFilter ? '?status=' + CB.agentsFilter : '')),
    {editorScope:scope, editorActive:active}); } catch (e) { if (active()) _cbPane(_cbErr(e)); return; }
  if (!active()) return;
  CB.agents = d;
  const open = d.agents.reduce((n, a) => n + a.proposed, 0);
  let h = UI.stats([
    {ico: '🧑‍💼', label: 'Агентов включено', value: d.agents.filter(a => a.enabled && a.autonomy !== 'manual').length},
    {ico: '📥', label: 'Ждут решения', value: open},
    {ico: '✅', label: 'Применено', value: d.agents.reduce((n, a) => n + a.applied, 0)},
  ]);
  h += _cbCard(_cbHint('Каждый агент читает реальные данные сообщества и предлагает действия с объяснением. Публикация и письма людям — только после вашего решения. «Авто» применяет само лишь безопасное: черновики и сводки, которые всё равно проходят согласование.'));
  h += '<div class="sec">Команда</div><div class="lst">';
  d.agents.forEach((a, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(a.emoji + ' ' + a.title)}${a.proposed ? ' · 📥 ' + a.proposed : ''}</div>` +
      `<div class="row-sub">${esc(a.role)}<br>Инструменты: ${esc(a.tools.join(', '))}<br>Критерий качества: ${esc(a.quality)}` +
      `<br>Последний запуск: ${a.last_run_at ? _cbDate(a.last_run_at) + ' — ' + esc(a.last_result) : 'ещё не запускался'}</div>` +
      `<div><select class="inp" style="width:auto;display:inline-block" onchange="cbAgentSet(${i}, 'autonomy', this.value)">` +
      Object.entries(d.autonomy).map(([k, l]) => `<option value="${k}"${a.autonomy === k ? ' selected' : ''}>${esc(l)}</option>`).join('') + '</select> ' +
      `<select class="inp" style="width:auto;display:inline-block" onchange="cbAgentSet(${i}, 'every_hours', this.value)">` +
      [[1, 'каждый час'], [6, 'раз в 6 ч'], [12, 'раз в 12 ч'], [24, 'раз в день'], [168, 'раз в неделю']].map(([v, l]) => `<option value="${v}"${Number(a.every_hours) === v ? ' selected' : ''}>${l}</option>`).join('') + '</select> ' +
      UI.button(a.enabled ? '⏸ Выключить' : '▶️ Включить', 'cbAgentToggle', i) + ' ' + UI.button('▶ Запустить сейчас', 'cbAgentRun', i) + '</div></div></div>';
  });
  h += '</div>';
  h += '<div class="sec">Журнал действий</div><div class="filter-chips" style="padding:0 16px 8px;flex-wrap:wrap">' +
    [['', 'Все']].concat(Object.entries(d.statuses)).map(([k, l]) => `<div class="chip${(CB.agentsFilter || '') === k ? ' on' : ''}" onclick="${UI.call('cbAgentsFilter', k)}">${esc(l)}</div>`).join('') + '</div><div class="lst">';
  const pickable = d.actions.filter(x=>_cbKnowledgeCanSelect(x));
  if (pickable.length) {
    h += '<div class="row"><div class="row-body" data-cb-knowledge-tools>' +
      '<button type="button" class="btn btn-sec" data-cb-knowledge-all>Выбрать видимые (до 20)</button> ' +
      '<button type="button" class="btn btn-p" data-cb-knowledge-apply disabled>Применить выбранные</button>' +
      '<div role="status" data-cb-knowledge-count>Выбрано: 0</div></div></div>';
  }
  if (!d.actions.length) h += '<div class="empty">Агенты ещё ничего не предложили. Включите нужных и нажмите «Запустить сейчас».</div>';
  d.actions.forEach((x, i) => {
    h += `<div class="row"><div class="row-body"><div class="row-title">${esc(x.agent)} · ${esc(x.kind_label)}: ${esc(x.title)}</div>` +
      `<div class="row-sub">${esc(x.body).slice(0, 600)}<br>${esc(x.status_label)} · ${_cbDate(x.created_at)}${x.result ? ' · ' + esc(x.result) : ''}</div>` +
      (_cbKnowledgeCanSelect(x) ? '<label style="display:flex;align-items:center;gap:8px;min-height:44px">' +
        '<input type="checkbox" data-cb-knowledge-id="' + Number(x.id) + '">' +
        '<span>Выбрать материал</span></label>' : '') +
      (x.status === 'proposed' ? '<div>' + (x.can_apply ? UI.button('✅ Применить', 'cbAgentAct', i, 'apply', view) + ' ' : '') + UI.button(x.can_apply ? 'Отклонить' : 'Понятно', 'cbAgentAct', i, 'reject', view) + '</div>' : '') +
      '</div></div>';
  });
  h += '</div>' + (d.actions_total > d.actions.length ? _cbHint(`Показаны последние ${d.actions.length} из ${d.actions_total}.`) : '');
  _cbPane(h);
  pane.cbKnowledgeView = active;
  // A covered journal still belongs to its old proof when the shell regains focus.
  pane.cbAgentsWatch?.abort();
  const watch = pane.cbAgentsWatch = new AbortController(), renderedRoot = pane.firstElementChild;
  const retire = () => {
    if (!pane.isConnected || CB.tab !== 'agents' || Number(CB.com?.id) !== cid ||
        pane.cbKnowledgeView !== active || pane.firstElementChild !== renderedRoot) {
      watch.abort();
      return;
    }
    if (scope === _editorAuth()) return;
    watch.abort();
    pane.cbKnowledgeView = null;
    if (CB.agents === d) CB.agents = null;
    pane.innerHTML = '<div class="empty">Сеанс изменился. Откройте журнал заново.</div>';
  };
  for (const event of ['focus', 'pageshow', 'storage']) window.addEventListener(event, retire, {signal: watch.signal});
  document.addEventListener('visibilitychange', retire, {signal: watch.signal});
  // In-app Back reveals this screen without moving window focus.
  const reveal = new MutationObserver(retire);
  reveal.observe(pane.closest('.screen'), {attributes:true, attributeFilter:['class']});
  watch.signal.addEventListener('abort', () => reveal.disconnect(), {once:true});
  const selectAll = pane.querySelector('[data-cb-knowledge-all]');
  const apply = pane.querySelector('[data-cb-knowledge-apply]');
  if (selectAll) selectAll.onclick = () => { if (active()) cbKnowledgeSelect(1); };
  if (apply) apply.onclick = () => active() && cbKnowledgeSelect(2);
  for (const box of pane.querySelectorAll('[data-cb-knowledge-id]')) {
    box.onchange = () => { if (active()) cbKnowledgeSelect(0); };
  }

  function _cbKnowledgeCanSelect(x) {
    return x?.agent_key === 'knowledge_curator' && x.kind === 'kb_candidate' &&
      x.status === 'proposed' && x.can_apply === true && Number.isSafeInteger(Number(x.id)) && Number(x.id) > 0;
  }
  function cbKnowledgeSelect(mode) {
    if (mode === 2) return applySelected();
    if (mode === 1) return selectVisible();
    if (mode === 0) updateSelection();

    function updateSelection() {
      const pane = document.getElementById('cb-pane');
      const count = pane?.querySelectorAll('[data-cb-knowledge-id]:checked').length || 0;
      const label = pane?.querySelector('[data-cb-knowledge-count]');
      const apply = pane?.querySelector('[data-cb-knowledge-apply]');
      if (label) label.textContent = 'Выбрано: ' + count + (count > 20 ? ' · максимум 20' : '');
      if (apply) apply.disabled = !pane.cbKnowledgeView?.() || !!pane.cbKnowledgePending || count === 0 || count > 20;
    }
    function selectVisible() {
      const pane = document.getElementById('cb-pane');
      if (!pane?.cbKnowledgeView?.() || pane.cbKnowledgePending) return;
      [...pane.querySelectorAll('[data-cb-knowledge-id]')].forEach((box,i) => { box.checked = i < 20; });
      updateSelection();
    }
    async function applySelected() {
      const pane = document.getElementById('cb-pane'), cid = Number(CB.com?.id), scope = _editorAuth();
      const rendered = pane?.cbKnowledgeView, revision = STACK_REV;
      const active = () => rendered?.() && pane.cbKnowledgeView === rendered && scope === _editorAuth() &&
        Number(CB.com?.id) === cid && revision === STACK_REV;
      if (!active() || pane.cbKnowledgePending) return;
      const visibleIds = new Set((CB.agents?.actions || []).filter(x=>_cbKnowledgeCanSelect(x)).map(x=>Number(x.id)));
      const selected = () => [...new Set([...pane.querySelectorAll('[data-cb-knowledge-id]:checked')]
        .map(box=>Number(box.dataset.cbKnowledgeId)).filter(id=>visibleIds.has(id)))];
      const ids = selected();
      if (!ids.length || ids.length > 20) return;
      pane.cbKnowledgePending = true;
      updateSelection();
      try {
        if (!await askConfirm('Применить материалы к базе знаний: ' + ids.length +
          '? Совпадающие заголовки обновят статьи. В Telegram ничего не уйдёт.') || !active()) return;
        const current = selected();
        if (current.length !== ids.length || current.some(id=>!ids.includes(id))) {
          toast('Выбор изменился. Подтвердите заново.');
          return;
        }
        let applied = 0, failed = 0, uncertain = false;
        for (const id of ids) {
          if (!active()) return;
          try {
            const r = await api('/api/miniapp/cb/community/' + cid + '/agent_action/' + id,
              {method:'POST', body:JSON.stringify({decision:'apply_knowledge'}), editorScope:scope, editorActive:active, noAuthReplay:true});
            const a = r?.action;
            if (a?.id !== id || a.community_id !== cid || a.agent_key !== 'knowledge_curator' || a.kind !== 'kb_candidate') {
              uncertain = true; break;
            }
            if (r.ok === true && a.status === 'applied') applied++;
            else if (r.ok === false && a.status === 'failed') failed++;
            else { uncertain = true; break; }
          } catch (_) {
            uncertain = true;
            break; // Do not continue after a request with an unconfirmed outcome.
          }
        }
        if (!active()) return;
        toast('Применено: ' + applied + ' · отказ: ' + failed +
          (uncertain ? ' · результат последнего запроса не подтверждён. Проверьте журнал.' : ''));
        await cbPaneAgents();
      } finally {
        pane.cbKnowledgePending = false;
        // The same pane may already hold a newer, valid journal selection.
        if (pane.cbKnowledgeView?.()) updateSelection();
      }
    }
  }
}
function cbAgentsFilter(k) { CB.agentsFilter = k; cbPaneAgents(); }
async function _cbAgentSave(a, patch) {
  try {
    await api(_cbPath('/agent/' + encodeURIComponent(a.key) + '/config'), {method: 'POST', body: JSON.stringify(Object.assign({enabled: a.enabled, autonomy: a.autonomy, every_hours: a.every_hours}, patch))});
    toast('Сохранено'); cbPaneAgents();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}
function cbAgentSet(i, k, v) { const a = CB.agents.agents[i]; if (a) _cbAgentSave(a, {[k]: k === 'every_hours' ? Number(v) : v}); }
function cbAgentToggle(i) { const a = CB.agents.agents[i]; if (a) _cbAgentSave(a, {enabled: !a.enabled}); }
async function cbAgentRun(i) {
  const a = CB.agents.agents[i];
  if (!a) return;
  toast('⏳ ' + a.title + ' работает…');
  try { const r = await api(_cbPath('/agent/' + encodeURIComponent(a.key) + '/run'), {method: 'POST', body: '{}'}); toast(`${a.title}: ${r.result}${r.auto_applied ? ', применено само: ' + r.auto_applied : ''}`); cbPaneAgents(); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbAgentAct(i, decision, view) {
  const pane = document.getElementById('cb-pane'), scope = _editorAuth(), revision = STACK_REV;
  const cid = Number(CB.com?.id), journal = CB.agents, x = journal?.actions?.[i], root = pane?.firstElementChild;
  const active = () => view === CB.agentsView && journal === CB.agents &&
    revision === STACK_REV && scope === _editorAuth() && pane?.firstElementChild === root && pane?.cbKnowledgeView?.();
  if (!x || !active()) return;
  const unknown = 'Результат не подтверждён. Проверьте журнал.';
  if (decision === 'apply' && x.kind === 'intro' && !await askConfirm('Отправить адресату запрос знакомства в личные сообщения? Контакт откроется, только если он согласится.')) return;
  if (!active()) return;
  try {
    const r = await api('/api/miniapp/cb/community/' + cid + '/agent_action/' + Number(x.id),
      {method:'POST', body:JSON.stringify({decision}), editorScope:scope, editorActive:active, noAuthReplay:true});
    if (!active()) return;
    const a = r?.action;
    let msg = unknown;
    if (decision === 'reject') {
      if (r?.ok === true) msg = 'Отклонено';
    } else if (a?.id === x.id && a.community_id === cid && a.kind === x.kind && a.agent_key === x.agent_key) {
      const result = typeof a.result === 'string' ? a.result : '';
      if (r.ok === true && a.status === 'applied') msg = '✅ ' + (result || 'Применено');
      else if (r.ok === false && a.status === 'failed') msg = '⚠️ ' + (result || 'Не получилось');
    }
    toast(msg);
    cbPaneAgents();
  } catch (e) {
    if (!active()) return;
    if (e?.invalidSuccessBody) {
      toast(unknown);
      cbPaneAgents();
    } else toast('⚠️ ' + errRu(e));
  }
}

// ── Коллективный разум ─────────────────────────────────────────────────────
async function cbPaneBrain() {
  const cid = Number(CB.com.id), scope = _editorAuth(), view = (CB.brainView || 0) + 1;
  CB.brainView = view;
  const active = () => Number(CB.com?.id) === cid && CB.tab === 'brain' && CB.brainView === view && scope === _editorAuth();
  let d;
  try { d = await api(_cbPath('/brain'), {editorScope:scope,editorActive:active}); }
  catch (e) { if(active()) _cbPane(_cbErr(e)); return; }
  if (!active()) return;
  CB.brainSources = d.imports || [];
  const st = d.stats, on = new Set(d.brain_sections || []);
  let h = UI.stats([
    {ico: '🧠', label: 'Материалов в базе', value: st.kb_active, sub: st.kb_from_brain ? `из обсуждений: ${st.kb_from_brain}` : ''},
    {ico: '💬', label: 'Сообщений на разборе', value: st.messages_pending, sub: `хранится ${st.messages_kept}, срок ${st.retention_days} дн.`},
    {ico: '⏳', label: 'Устарело', value: st.kb_stale},
  ]);
  h += cbBrainImportHtml(d) + cbBrainCatalogHtml();
  if (Array.isArray(d.knowledge_catalog)) {
    const enabled = new Set(d.knowledge_feeds || []);
    h += '<div class="sec">Проверенные публичные источники</div>' + _cbCard(
      _cbHint('Официальные ленты релизов, до одной проверки в сутки. Отмеченные источники дают предложения куратору, но не публикуют материалы автоматически.') +
      d.knowledge_catalog.map(x => {
        const status = (d.knowledge_status || {})[x.key] || {};
        return '<label class="chk-row" style="display:block;padding:6px 0"><input type="checkbox" class="cb-brain-feed" value="' +
          esc(x.key) + '"' + (enabled.has(x.key) ? ' checked' : '') + '> ' + esc(x.title) +
          '<div class="row-sub">' + esc(status.last_result || 'Ещё не проверялся') + (status.last_fetch_at ? ' · '+esc(_cbDate(status.last_fetch_at)) : '') + '</div></label>';
      }).join('') + _cbBtn('💾 Сохранить источники', 'cbBrainFeedsSave(this)'));
  }
  h += _cbCard('<div style="font-weight:600">Где собирать знания</div>' +
    _cbHint(`Коллективный разум сохраняет сообщения ТОЛЬКО из отмеченных разделов и только на ${st.retention_days} дней — чтобы куратор знаний извлёк из них материалы со ссылкой на источник. Остальная переписка не сохраняется. Сообщите участникам об этом в правилах раздела.`) +
    _cbSections().filter(x => x.enabled !== false).map(x => `<label class="chk-row" style="display:block;padding:3px 0"><input type="checkbox" class="cb-brain-sec" value="${esc(x.key)}"${on.has(x.key) ? ' checked' : ''}> ${esc((x.emoji || '') + ' ' + x.title)}</label>`).join('') +
    _cbBtn('💾 Сохранить', 'cbBrainSave()'));
  h += '<div class="sec">Спросить базу</div>' + _cbCard(
    '<input id="cb-brain-q" class="inp" placeholder="Вопрос, как его задал бы участник" onkeydown="if(event.key===\'Enter\')cbBrainAsk()">' +
    _cbBtn('🔎 Найти и ответить', 'cbBrainAsk()') + '<div id="cb-brain-out"></div>' +
    _cbHint('Тот же ответ участники получают в группе командой /ask. Ответ строится только по найденным источникам; если их нет — так и пишется.'));
  if (d.experts.length) {
    h += '<div class="sec">Каталог опыта</div><div class="lst">' + d.experts.map(x =>
      `<div class="row"><div class="row-body"><div class="row-title">${esc(x.name)} · материалов ${Number(x.articles)}</div><div class="row-sub">${esc(x.topics.join(', ') || 'без тегов')}</div></div></div>`).join('') + '</div>';
  }
  h += _cbCard(_cbHint('Извлечение знаний, обновление устаревшего и поиск противоречий делает агент «Куратор знаний» — во вкладке «Администрация».') + _cbBtn('🧑‍💼 Открыть администрацию', "cbTab('agents')", 'sec'));
  _cbPane(h);
  cbBindBrainCatalog(cid, scope, active);
}
function cbBrainCatalogHtml() {
  return '<div class="sec">Источники Куратора знаний</div>' + _cbCard(
    '<div id="cb-source-catalog">' +
    _cbHint('Вставьте ссылки на сайты и открытые имена Telegram, по одной в строке. Можно добавить название после тире. Проверка формата не означает, что содержимое уже изучено.') +
    '<label for="cb-catalog-text">Ссылки источников</label><textarea class="inp" id="cb-catalog-text" rows="4" maxlength="16000" style="width:100%;box-sizing:border-box" placeholder="https://example.org/ — Название"></textarea>' +
    '<button class="btn btn-sec" type="button" data-catalog-preview style="min-height:46px">Проверить список</button>' +
    '<div data-catalog-review style="overflow-wrap:anywhere"></div>' +
    '<button class="btn" type="button" data-catalog-confirm disabled style="min-height:46px">Передать Куратору</button>' +
    '<div data-catalog-status role="status" aria-live="polite"></div>' +
    '<div style="font-weight:600;margin-top:10px">Предложенные источники</div>' +
    '<div data-catalog-list style="overflow-wrap:anywhere"></div>' +
    '<button class="btn btn-sec" type="button" data-catalog-refresh style="min-height:46px">Обновить список</button>' +
    '</div>');
}

function cbBindBrainCatalog(cid, scope, active) {
  const root = document.getElementById('cb-source-catalog');
  if (!root) return;
  const input = root.querySelector('textarea'), check = root.querySelector('[data-catalog-preview]'),
    submit = root.querySelector('[data-catalog-confirm]'), review = root.querySelector('[data-catalog-review]'),
    status = root.querySelector('[data-catalog-status]'), listing = root.querySelector('[data-catalog-list]'),
    refresh = root.querySelector('[data-catalog-refresh]');
  const current = () => root.isConnected && document.getElementById('cb-source-catalog') === root && active();
  const path = '/api/miniapp/cb/community/' + cid + '/brain/source-catalog';
  let staged = null, busy = false, read = 0;
  const opts = () => ({editorScope:scope, editorActive:current});
  const clearPreview = () => { staged = null; review.textContent = ''; submit.disabled = true; };
  const whole = x => Number.isSafeInteger(x) && x >= 0;
  const record = x => x && typeof x.title === 'string' && x.title.length > 0 && Array.from(x.title).length <= 140 &&
    typeof x.url === 'string' && x.url.startsWith('https://') && ['telegram_handle','website'].includes(x.kind);
  const records = (x, max) => Array.isArray(x) && x.length <= max && x.every(record);
  const showItems = (target, items, saved) => {
    target.replaceChildren();
    for (const item of items) {
      const row = document.createElement('div'); row.style.margin = '6px 0';
      const title = document.createElement('strong'); title.textContent = item.title;
      row.append(title, document.createElement('br'), document.createTextNode(item.url));
      const detail = document.createElement('div'); detail.className = 'hint';
      detail.textContent = (item.kind === 'telegram_handle' ? 'Telegram · ' : 'Сайт · ') +
        (saved ? ({dismissed:'Отклонён',acknowledged:'Принят к сведению'}[item.status] || 'Предложен') + ', не изучен' : 'не проверен');
      row.append(detail); target.append(row);
    }
  };
  const load = async () => {
    if (!current()) return;
    const seq = ++read; listing.textContent = 'Загрузка…';
    try {
      const r = await api(path, opts());
      if (!current() || seq !== read) return;
      if (r?.ok !== true || !records(r.items, 200) || !r.items.every(x => x.studied === false && ['nominated','dismissed','acknowledged'].includes(x.status)))
        throw Error('Некорректный ответ каталога.');
      showItems(listing, r.items, true);
      if (!r.items.length) listing.textContent = 'Источников пока нет.';
    } catch (e) {
      if (current() && seq === read) listing.textContent = 'Не удалось получить список. Нажмите «Обновить список».';
    }
  };
  input.addEventListener('input', () => { clearPreview(); status.textContent = 'Список изменён. Проверьте его перед передачей.'; });
  refresh.addEventListener('click', load);
  check.addEventListener('click', async () => {
    if (!current() || busy) return;
    const raw = input.value; clearPreview();
    if (!raw.trim()) { status.textContent = 'Вставьте ссылки.'; return; }
    busy = true; check.disabled = true; status.textContent = 'Проверка формата…';
    try {
      const r = await api('/api/miniapp/cb/community/' + cid + '/brain/source-catalog/preview', {...opts(), method:'POST', body:JSON.stringify({text:raw})});
      if (!current() || input.value !== raw) return;
      if (r?.ok !== true || !records(r.items, 40) || !r.items.length || !whole(r.duplicates) || r.items.length + r.duplicates > 40 ||
          typeof r.fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(r.fingerprint))
        throw Error('Некорректный предпросмотр.');
      staged = {raw, fingerprint:r.fingerprint, count:r.items.length, duplicates:r.duplicates};
      showItems(review, r.items, false);
      status.textContent = 'Готово к передаче: ' + r.items.length + '. Повторы: ' + r.duplicates + '.';
      submit.disabled = false;
    } catch (e) { if (current() && input.value === raw) status.textContent = errRu(e, 'Не удалось проверить список'); }
    finally { busy = false; if (current()) check.disabled = false; }
  });
  submit.addEventListener('click', async () => {
    if (!current() || busy || !staged || input.value !== staged.raw) return;
    const snapshot = staged;
    busy = true; submit.disabled = true; check.disabled = true; input.disabled = true;
    status.textContent = 'Передаём список…';
    try {
      const r = await api(path, {...opts(), method:'POST', body:JSON.stringify({text:snapshot.raw, fingerprint:snapshot.fingerprint, confirmed:true})});
      if (!current()) return;
      if (r?.ok !== true || !whole(r.added) || !whole(r.existing) ||
          r.added + r.existing !== snapshot.count || r.duplicates !== snapshot.duplicates)
        throw Error('Сохранение не подтверждено.');
      input.value = ''; clearPreview();
      status.textContent = 'Добавлено источников: ' + r.added + '. Уже в списке: ' + r.existing + '. Содержимое ещё не изучено.';
      await load();
    } catch (e) {
      if (!current()) return;
      clearPreview(); status.textContent = 'Результат сохранения не подтверждён. Обновите список перед повтором.';
      await load();
    } finally { busy = false; if (current()) { check.disabled = false; input.disabled = false; } }
  });
  load();
}
async function cbBrainSave() {
  const keys = Array.from(document.querySelectorAll('.cb-brain-sec')).filter(x => x.checked).map(x => x.value);
  try { await api(_cbPath('/brain/sections'), {method: 'POST', body: JSON.stringify({brain_sections: keys})}); toast(keys.length ? `Сбор знаний включён в разделах: ${keys.length}` : 'Сбор знаний выключен'); }
  catch (e) { toast('⚠️ ' + errRu(e)); }
}
async function cbBrainFeedsSave(button) {
  const context = cbBrainArchiveContext();
  if (!context.active() || CB.brainWrite?.scope === context.scope) return;
  const keys = Array.from(document.querySelectorAll('.cb-brain-feed:checked')).map(x => x.value);
  const marker = {scope: context.scope};
  CB.brainWrite = marker;
  if (button) button.disabled = true;
  try {
    const r = await api(context.path + '/brain/sections', {method:'POST',
      body:JSON.stringify({knowledge_feeds:keys}), editorScope:context.scope,
      editorActive:context.active, noAuthReplay:true});
    if (!context.active()) return;
    if (!r || r.ok !== true || !Array.isArray(r.knowledge_feeds) ||
        JSON.stringify([...r.knowledge_feeds].sort()) !== JSON.stringify([...keys].sort())) {
      toast('Итог сохранения неизвестен. Обновите состояние.'); return;
    }
    toast('✅ Источники сохранены'); await cbPaneBrain();
  } catch(e) { if (context.active()) toast('⚠️ ' + errRu(e)); }
  finally { if (CB.brainWrite === marker) CB.brainWrite = null; if(button?.isConnected) button.disabled = false; }
}
async function cbBrainAsk() {
  const q = ((document.getElementById('cb-brain-q') || {}).value || '').trim();
  const el = document.getElementById('cb-brain-out');
  if (!el) return;
  if (q.length < 5) { toast('Напишите вопрос подробнее'); return; }
  el.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const r = await api(_cbPath('/brain/ask'), {method: 'POST', body: JSON.stringify({q})});
    if (!r.found) { el.innerHTML = _cbHint('В одобренной базе знаний ответа нет.'); return; }
    el.innerHTML = (r.answer ? `<div style="margin:8px 0;white-space:pre-wrap">${esc(r.answer)}</div>` : _cbHint(r.ai === false ? 'ИИ не ответил — ниже то, что нашлось.' : '')) +
      r.sources.map((x, i) => `<div style="margin:4px 0">[${i + 1}] ${x.link ? `<a href="${esc(x.link)}" target="_blank" rel="noopener">${esc(x.title)}</a>` : esc(x.title)}<div style="color:var(--hint);font-size:var(--fs-sm)">${esc(x.snippet)}</div></div>`).join('');
  } catch (e) { el.innerHTML = errHtml(errRu(e, 'Не удалось найти ответ'), 'cbBrainAsk()'); }
}


// История чужого чата: отдельно от шаблонов и без автоматической публикации.
function cbBrainImportHtml(d) {
  const sources = d.imports || [];
  if (d.import_enabled === false) return _cbCard(_cbHint('Загрузка архивов появится после завершения обновления обработчиков. Существующая база знаний доступна.'));
  let h = '<div class="sec">📚 Архив переписки</div>' + _cbCard(
    _cbHint('Telegram Desktop → меню чата → Экспорт истории чата → JSON без медиа. Выберите result.json. До 25 МБ на файл; большую историю можно загрузить несколькими экспортами по датам. Повторные сообщения не дублируются.') +
    '<label class="chk-row" style="display:flex;min-height:44px"><input id="cb-brain-consent" type="checkbox"> Есть разрешение владельца чата на перенос знаний. Я проверил архив на чужие персональные данные.</label>' +
    '<input id="cb-brain-files" type="file" multiple accept=".json,application/json" aria-label="Архивы переписки Telegram" style="width:100%;max-width:100%;min-width:0;margin:8px 0">' +
    _cbBtn('📥 Загрузить архив', 'cbBrainUploadArchive(this)') +
    '<div id="cb-brain-import-result" role="status" aria-live="polite"></div>' +
    _cbHint('После загрузки архив ждёт отдельного разрешения на разбор ИИ. Знания станут доступны участникам после одобрения материалов в «Администрации».'));
  if (sources.length) {
    h += '<div class="lst">' + sources.map((s,i) =>
      '<div class="row"><div class="row-body" style="min-width:0;overflow-wrap:anywhere"><div class="row-title">' + esc(s.title) +
      '</div><div class="row-sub">Сообщений: ' + Number(s.messages_total) + ', обсуждений: ' + Number(s.threads_total) +
      '. Осталось: ' + Number(s.messages_pending ?? 0) + '. ' + (s.ready ? 'Разбор разрешён.' : 'Разбор на паузе.') +
      '</div></div>' + UI.button('Удалить архив','cbBrainRemoveArchive',i) + '</div>').join('') + '</div>';
    const calls = sources.reduce((n,s) => n + Number(s.calls_left || 0), 0);
    h += _cbCard(_cbHint('Оценка: до ' + calls + ' вызовов модели для оставшихся фрагментов. Куратор разбирает до 30 обсуждений и 12 пакетов за проход, раз в час; первый проход — в ближайшем фоновом цикле. Итоги сохраняются после каждого пакета.') +
      _cbBtn('🧠 Разрешить фоновый разбор', 'cbBrainScheduleArchive(this)') +
      _cbBtn('⏸ Приостановить архивы', 'cbBrainPauseArchive(this)', 'sec') +
      _cbBtn('🔄 Обновить состояние', 'cbPaneBrain()', 'sec') +
      _cbBtn('✅ Проверить предложения', "cbTab('agents')", 'sec') +
      _cbBtn('📅 Контент-план', "cbTab('ai')", 'sec') +
      _cbHint('Куратор не публикует импортированные знания автоматически. При паузе текущий разбор может завершиться.'));
  }
  return h;
}

function cbBrainArchiveContext() {
  const cid = Number(CB.com?.id), scope = _editorAuth(), view = CB.brainView;
  return {cid,scope,path:'/api/miniapp/cb/community/' + cid,
    active:() => Number(CB.com?.id) === cid && CB.tab === 'brain' && view === CB.brainView && scope === _editorAuth()};
}

async function cbBrainUploadArchive(button) {
  const context = cbBrainArchiveContext(), input = document.getElementById('cb-brain-files');
  const files = Array.from(input?.files || []), out = document.getElementById('cb-brain-import-result');
  if (!context.active() || CB.brainWrite?.scope === context.scope) return;
  if (!files.length) { toast('Выберите result.json из Telegram Desktop'); return; }
  if (!_cbChk('cb-brain-consent')) { toast('Подтвердите разрешение на использование архива'); return; }
  if (files.some(f => !f.size || f.size > 25 * 1024 * 1024)) { toast('Нужны непустые JSON-файлы размером до 25 МБ каждый'); return; }
  const task = {scope:context.scope};
  CB.brainWrite = task; button.disabled = true;
  let complete = 0, added = 0;
  try {
    for (const file of files) {
      if (!context.active()) return;
      out.textContent = 'Загрузка архива ' + (complete + 1) + ' из ' + files.length + '…';
      const data = new FormData(); data.append('consent','true'); data.append('file',file);
      const r = await api(context.path + '/brain/import', {method:'POST',body:data,timeoutMs:180000,
        editorScope:context.scope,editorActive:context.active});
      if (!context.active()) return;
      complete++; added += Number(r.import.added || 0);
      out.textContent = 'Загружено архивов: ' + complete + '. Добавлено сообщений: ' + added + '.';
    }
    if (context.active()) { input.value = ''; toast('✅ Архив сохранён. Добавлено сообщений: ' + added); await cbPaneBrain(); }
  } catch (e) {
    if (context.active()) out.textContent = 'Загружено архивов: ' + complete + ' из ' + files.length +
      '. ' + errRu(e, 'Не удалось загрузить архив') + '. Повторная загрузка не дублирует сохранённые сообщения.';
  } finally {
    if (CB.brainWrite === task) CB.brainWrite = null;
    if (button.isConnected) button.disabled = false;
  }
}

async function cbBrainScheduleArchive(button) {
  const context = cbBrainArchiveContext();
  if (!context.active() || CB.brainWrite?.scope === context.scope) return;
  const calls = (CB.brainSources || []).reduce((n,s) => n + Number(s.calls_left || 0), 0);
  if (!await askConfirm('Разрешить передачу архива подключённой ИИ-модели и ежечасный разбор куратором? Оценка — до ' + calls + ' вызовов для оставшихся фрагментов. Материалы сначала попадут вам на проверку.')) return;
  if (!context.active() || CB.brainWrite?.scope === context.scope) return;
  const task = {scope:context.scope}; CB.brainWrite = task;
  button.disabled = true;
  try {
    await api(context.path + '/brain/import/schedule',{method:'POST',body:JSON.stringify({consent:true}),
      editorScope:context.scope,editorActive:context.active});
    if(context.active()) { toast('✅ Фоновый разбор разрешён. Результаты — в «Администрации».'); await cbPaneBrain(); }
  } catch(e) { if(context.active()) toast('⚠️ ' + errRu(e)); }
  finally { if(CB.brainWrite === task) CB.brainWrite = null; if(button.isConnected) button.disabled = false; }
}

async function cbBrainPauseArchive(button) {
  const context = cbBrainArchiveContext();
  if(!context.active() || CB.brainWrite?.scope === context.scope) return;
  const task = {scope:context.scope}; CB.brainWrite = task;
  button.disabled = true;
  try {
    await api(context.path + '/brain/import/schedule',{method:'POST',body:JSON.stringify({pause:true}),
      editorScope:context.scope,editorActive:context.active});
    if(context.active()) { toast('Архивы приостановлены'); await cbPaneBrain(); }
  } catch(e) { if(context.active()) toast('⚠️ ' + errRu(e)); }
  finally { if(CB.brainWrite === task) CB.brainWrite = null; if(button.isConnected) button.disabled = false; }
}

async function cbBrainRemoveArchive(index) {
  const context = cbBrainArchiveContext(), source = (CB.brainSources || [])[index];
  if(!source || !context.active() || CB.brainWrite?.scope === context.scope) return;
  if(!await askConfirm('Удалить архив «' + source.title + '» и его предложения на проверке? Одобренные материалы и журнал решений останутся.')) return;
  if(!context.active() || CB.brainWrite?.scope === context.scope) return;
  const task = {scope:context.scope}; CB.brainWrite = task;
  try {
    await api(context.path + '/brain/import/' + Number(source.id), {method:'DELETE',
      editorScope:context.scope,editorActive:context.active});
    if(context.active()) await cbPaneBrain();
  } catch(e) { if(context.active()) toast('⚠️ ' + errRu(e)); }
  finally { if(CB.brainWrite === task) CB.brainWrite = null; }
}
