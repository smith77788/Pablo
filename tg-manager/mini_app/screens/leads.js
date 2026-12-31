// ── «🆕 Новые люди»: лиды из уведомлений и действия по ним ─────────────────
//
// РАЗРЫВ. Модуль нового пользователя построен целиком (таблицы user_leads /
// lead_actions / virtual_managers, движок services/lead_desk.py, кнопки в
// уведомлении), а в мини-аппе не было ни одной ручки: владелец, открывший
// приложение, не видел ни одного нового человека, пришедшего к нему за день,
// и не мог сделать с ним ничего. Самое срочное событие продукта жило только в
// переписке с ботом, и листать её назад приходилось руками.
//
// Чего здесь сознательно нет: отправка сообщения человеку от бота или от
// виртуального менеджера. Это необратимое действие наружу, и его шаги (текст
// в личке, пульс аккаунта, операция ЛС) живут в боте. Экран говорит это
// прямо, а не делает вид, что кнопки просто нет.
'use strict';

let LD_SUM_ERR = '';
let LD_ROWS = [], LD_TOTAL = 0, LD_KIND = '', LD_DAYS = 7, LD_SUM = null,
    LD_KINDS = [], LD_LOADING = false, LD_TAB = 'people',
    LD_FEED = [], LD_FEED_TOTAL = 0;
const LD_LIMIT = 50;

function openLeads() {
  push('s-leads');
  return loadLeads();
}

function _ldQuery(offset) {
  return '/api/miniapp/leads?limit=' + LD_LIMIT + '&offset=' + (offset || 0)
    + '&days=' + Number(LD_DAYS)
    + (LD_KIND ? '&kind=' + encodeURIComponent(LD_KIND) : '');
}

async function loadLeads(more) {
  if (LD_LOADING) return;
  LD_LOADING = true;
  if (!more) txt('ldBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(_ldQuery(more ? LD_ROWS.length : 0));
    const rows = listOf(d, 'leads');
    LD_ROWS = more ? LD_ROWS.concat(rows) : rows;
    LD_TOTAL = totalOf(d, LD_ROWS);
    LD_SUM = d.summary || null;
    LD_SUM_ERR = d.summary_error || '';
    LD_KINDS = listOf(d, 'kinds');
    ldRender();
  } catch (e) {
    txt('ldBody', errHtml(errRu(e, 'Не удалось загрузить новых людей'),
                          'loadLeads()'));
  } finally { LD_LOADING = false; }
}

async function loadLeadFeed(more) {
  if (LD_LOADING) return;
  LD_LOADING = true;
  try {
    const d = await api('/api/miniapp/leads/actions?limit=' + LD_LIMIT
                        + '&offset=' + (more ? LD_FEED.length : 0));
    const rows = listOf(d, 'actions');
    LD_FEED = more ? LD_FEED.concat(rows) : rows;
    LD_FEED_TOTAL = totalOf(d, LD_FEED);
    ldRender();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось загрузить журнал'));
  } finally { LD_LOADING = false; }
}

function ldSetKind(kind) {
  LD_KIND = kind || '';
  LD_ROWS = [];
  loadLeads();
}

function ldSetDays(days) {
  LD_DAYS = Number(days) || 7;
  LD_ROWS = [];
  loadLeads();
}

function ldSetTab(tab) {
  LD_TAB = tab === 'feed' ? 'feed' : 'people';
  if (LD_TAB === 'feed' && !LD_FEED.length) return loadLeadFeed();
  ldRender();
}

function ldRender() {
  const seg = '<div class="seg" style="margin:8px 16px">'
    + `<div class="seg-opt${LD_TAB === 'people' ? ' on' : ''}" role="button" tabindex="0" onclick="ldSetTab('people')">Люди ${num(LD_TOTAL)}</div>`
    + `<div class="seg-opt${LD_TAB === 'feed' ? ' on' : ''}" role="button" tabindex="0" onclick="ldSetTab('feed')">Что сделано</div>`
    + '</div>';
  txt('ldBody', seg + (LD_TAB === 'feed' ? ldFeedHtml() : ldPeopleHtml()));
}

// Плитки считает СЕРВЕР за выбранный период: сумма по загруженной странице
// менялась бы от нажатия «показать ещё» и не отвечала бы на вопрос «сколько
// людей пришло за неделю».
function ldSummaryHtml() {
  // Сбой подсчёта рисовался НУЛЯМИ: «0 за 7 дн., 0 запустили» читается как
  // «никто не пришёл», а это «мы не посчитали».
  if (LD_SUM_ERR) {
    return '<div class="li-sub" style="white-space:normal;margin:0 16px 10px">'
      + '⚠️ Сводку за период посчитать не удалось: ' + esc(LD_SUM_ERR)
      + '. Сами люди ниже — это живой список.</div>';
  }
  if (!LD_SUM) return '';
  const s = LD_SUM;
  const tile = (v, l, color) => '<div class="kpi-mini"><div class="kpi-mini-v"'
    + (color ? ' style="color:var(--' + color + ')"' : '') + '>' + num(v || 0)
    + '</div><div class="kpi-mini-l">' + l + '</div></div>';
  return '<div style="display:flex;gap:6px;margin:0 16px 10px">'
    + tile(s.total, 'за ' + num(LD_DAYS) + ' дн.')
    + tile(s.starts, 'запустили')
    + tile(s.joins, 'вступили')
    + tile(s.in_crm, 'в CRM', 'green')
    + '</div>';
}

function ldFiltersHtml() {
  const chip = (on, label, call) =>
    `<span class="lf-chip${on ? ' on' : ''}" role="button" tabindex="0" aria-pressed="${on}" onclick="${call}">${label}</span>`;
  const kinds = '<div class="lf-chips" role="group" aria-label="Источник">'
    + chip(!LD_KIND, 'Все', "ldSetKind('')")
    + LD_KINDS.map(k => chip(LD_KIND === k.key, esc(k.label),
                             "ldSetKind('" + escJs(k.key) + "')")).join('')
    + '</div>';
  const days = '<div class="lf-chips" role="group" aria-label="Период сводки">'
    + [7, 30, 90].map(d => chip(LD_DAYS === d, num(d) + ' дн.',
                                'ldSetDays(' + d + ')')).join('')
    + '</div>';
  return '<div style="margin:0 16px 8px">' + kinds + days + '</div>';
}

function ldPeopleHtml() {
  const head = ldSummaryHtml() + ldFiltersHtml();
  if (!LD_ROWS.length) {
    return head + empty('🆕', LD_KIND ? 'В этом источнике никого' : 'Новых людей пока нет',
      LD_KIND ? 'Снимите фильтр источника'
              : 'Здесь появятся те, кто запустил бота, вступил в чат или подал заявку');
  }
  return head + '<div class="lst" style="margin:0 16px">' + LD_ROWS.map(r =>
    '<div class="row tap" role="button" tabindex="0" onclick="openLeadCard('
    + Number(r.id) + ')">'
    + '<div class="row-ico" style="background:var(--bg-green-16)">'
    + (r.source_kind === 'join' ? '👥' : r.source_kind === 'join_request' ? '📝' : '🤖')
    + '</div><div class="row-body">'
    + '<div class="row-name">' + esc(r.name) + (r.is_premium ? ' ⭐' : '')
    + (r.in_crm ? ' <span class="badge b-gr">в CRM</span>' : '') + '</div>'
    + '<div class="row-val wrap">' + esc(r.source_label)
    + (r.source_title ? ' · ' + esc(r.source_title) : '')
    + (r.last_event_at ? ' · ' + esc(ago(r.last_event_at)) : '') + '</div>'
    + (r.last_action_label ? '<div class="li-sub">' + esc(r.last_action_label) + '</div>' : '')
    + '</div><span class="chev">›</span></div>').join('') + '</div>'
    + moreBtn(LD_ROWS.length, LD_TOTAL, 'loadLeads(1)');
}

function ldFeedHtml() {
  if (!LD_FEED.length) {
    return empty('📋', 'Действий пока не было',
                 'Отметка в CRM, избранное и отказ от сообщений появятся здесь');
  }
  return '<div class="lst" style="margin:0 16px">' + LD_FEED.map(a =>
    '<div class="row"><div class="row-ico" style="background:var('
    + (a.ok ? '--bg-blue-16' : '--bg-red-16') + ')">'
    + (a.ok ? '✓' : '✕') + '</div><div class="row-body">'
    + '<div class="row-name">' + esc(a.label) + ' · ' + esc(a.who) + '</div>'
    + '<div class="row-val wrap">'
    + (a.via ? esc(a.via) + ' · ' : '') + (a.at ? esc(ago(a.at)) : '')
    + (a.detail ? ' · ' + esc(a.detail) : '') + '</div>'
    + '</div></div>').join('') + '</div>'
    + moreBtn(LD_FEED.length, LD_FEED_TOTAL, 'loadLeadFeed(1)');
}

let LD_CARD = null;
async function openLeadCard(leadId) {
  try {
    LD_CARD = await api('/api/miniapp/leads/' + Number(leadId));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось открыть карточку')); return; }
  const l = LD_CARD.lead || {};
  const acts = listOf(LD_CARD, 'actions');
  const body = '<div style="font-size:var(--fs-base);line-height:1.7;margin-bottom:10px">'
    + '<b>' + esc(l.name || '') + '</b>' + (l.is_premium ? ' ⭐' : '') + '<br>'
    + esc(l.source_label || '')
    + (l.source_title ? ' · ' + esc(l.source_title) : '') + '<br>'
    + (l.first_seen_at ? 'Впервые: ' + esc(ago(l.first_seen_at)) + '<br>' : '')
    + 'Событий: ' + num(l.events || 1)
    + (l.in_crm ? ' · <span style="color:var(--green)">уже в CRM</span>' : '')
    + '</div>'
    + '<div style="display:flex;flex-direction:column;gap:6px">'
    + '<button class="btn btn-p" onclick="ldToCrm(' + Number(l.id) + ')">📇 В CRM</button>'
    + '<button class="btn btn-s" onclick="ldFavorite(' + Number(l.id) + ')">⭐ В избранное</button>'
    + '<button class="btn btn-s" onclick="ldStage(' + Number(l.id) + ')">🎯 Стадия сделки'
    + (l.stage_label ? ' · ' + esc(l.stage_label) : '') + '</button>'
    + '<button class="btn btn-s" onclick="ldRemind(' + Number(l.id) + ')">⏰ Напомнить связаться</button>'
    + '<button class="btn btn-s" onclick="ldNote(' + Number(l.id) + ')">📝 Заметка</button>'
    + '<button class="btn btn-s" onclick="ldOptOut(' + Number(l.id) + ')">🚫 Не писать</button>'
    + '</div>'
    // Честно про то, чего экран не делает: обещать отправку кнопкой, за
    // которой нет ни выбора текста, ни проверки пульса аккаунта, нельзя.
    + '<div style="margin-top:10px;font-size:var(--fs-sm);color:var(--hint);line-height:1.45">'
    + 'Написать человеку от бота или от виртуального менеджера можно из уведомления в боте: там выбирается текст и проверяется состояние аккаунта перед отправкой.</div>'
    + (acts.length
        ? '<div class="sec">Что уже делали</div><div class="lst">' + acts.map(a =>
            '<div class="row"><div class="row-body"><div class="row-name">'
            + esc(a.label) + (a.ok ? '' : ' — не удалось') + '</div>'
            + '<div class="row-val wrap">' + (a.at ? esc(ago(a.at)) : '')
            + (a.detail ? ' · ' + esc(a.detail) : '') + '</div></div></div>').join('')
          + '</div>'
        : '');
  showInfo('🆕 ' + (l.name || 'Новый человек'), body);
}

// Стадии воронки и сроки напоминания берём С СЕРВЕРА и запоминаем на время
// сессии: свой список на экране разъехался бы с движком, и кнопка начала бы
// предлагать срок, которого движок не знает, — ровно тот отказ «кнопка
// устарела», который видно в боте.
let LD_OPTIONS = null;

async function _ldOptions() {
  if (LD_OPTIONS) return LD_OPTIONS;
  LD_OPTIONS = await api('/api/miniapp/leads/options');
  return LD_OPTIONS;
}

async function ldStage(leadId) {
  let opts;
  try { opts = await _ldOptions(); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось получить список стадий')); return; }
  const stages = listOf(opts, 'stages');
  if (!stages.length) { toast('⚠️ Список стадий пуст'); return; }
  const stage = await askChoice('Стадия сделки',
    stages.map(x => ({label: x.label, value: x.key})));
  if (!stage) return;
  try {
    const r = await api('/api/miniapp/leads/' + Number(leadId) + '/stage',
                        {method: 'POST', body: JSON.stringify({stage})});
    toast('🎯 Стадия: ' + ((r && r.stage_label) || stage));
    LD_ROWS = []; LD_FEED = [];
    await loadLeads();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось перевести по воронке')); }
}

async function ldRemind(leadId) {
  let opts;
  try { opts = await _ldOptions(); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось получить сроки')); return; }
  const list = listOf(opts, 'remind');
  if (!list.length) { toast('⚠️ Список сроков пуст'); return; }
  const when = await askChoice('Когда напомнить',
    list.map(x => ({label: x.label, value: x.key})));
  if (!when) return;
  try {
    const r = await api('/api/miniapp/leads/' + Number(leadId) + '/remind',
                        {method: 'POST', body: JSON.stringify({when})});
    // Очередь доставки могла напоминание не принять. Срок в CRM при этом
    // записан — говорим ровно то, что произошло, а не «готово».
    toast(r && r.queued === false
      ? '⚠️ Срок записан в CRM, но очередь напоминаний его не приняла'
      : '⏰ Напомню ' + ((r && r.label) || ''));
    LD_FEED = [];
    await loadLeads();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось поставить напоминание')); }
}

async function ldNote(leadId) {
  const text = ((await askPrompt('Заметка о человеке',
    {multiline: true, placeholder: 'Что важно помнить'})) || '').trim();
  if (!text) return;
  try {
    await api('/api/miniapp/leads/' + Number(leadId) + '/note',
              {method: 'POST', body: JSON.stringify({text})});
    toast('📝 Заметка сохранена');
    LD_FEED = [];
    await loadLeads();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось сохранить заметку')); }
}

async function ldToCrm(leadId) {
  try {
    const r = await api('/api/miniapp/leads/' + Number(leadId) + '/crm',
                        {method: 'POST'});
    toast(r && r.created === false ? '📇 Уже был в CRM'
                                   : '📇 Контакт и сделка «Лид» созданы');
    LD_ROWS = []; LD_FEED = [];
    await loadLeads();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось завести контакт')); }
}

async function ldFavorite(leadId) {
  try {
    const r = await api('/api/miniapp/leads/' + Number(leadId) + '/favorite',
                        {method: 'POST'});
    toast(r && r.favorite ? '⭐ В избранном' : '☆ Убрано из избранного');
    LD_FEED = [];
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось отметить')); }
}

// «Не писать» меняет поведение рассылок ЛС и инвайта, то есть это настройка
// защиты, а не пометка: спрашиваем и говорим, что именно изменится.
async function ldOptOut(leadId) {
  if (!await askConfirm('Больше не писать этому человеку?\n\nЕго id и ник уйдут в реестр отказов — рассылки в ЛС и приглашения будут его пропускать. Снять отметку можно в реестре отказов — он открывается кнопкой из переписки с этим человеком.')) return;
  try {
    await api('/api/miniapp/leads/' + Number(leadId) + '/opt_out',
              {method: 'POST'});
    toast('🚫 Записано: рассылки и инвайт его пропустят');
    LD_FEED = [];
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось записать отказ')); }
}
