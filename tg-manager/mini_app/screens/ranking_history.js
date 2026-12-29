// ── История позиций слова и запись замера вручную ──────────────────────────
// РАЗРЫВ. Экран «Рейтинг» показывал ТЕКУЩУЮ позицию и стрелку тренда, а две
// ручки, на которых всё это и держится, не звал никто:
//   • /api/miniapp/ranking/history/{keyword_id} — вся история замеров. Без
//     неё владелец видел «#7 📉 -2» и не мог сказать, это разовый провал
//     или слово падает третью неделю;
//   • /api/miniapp/ranking/record — запись замера вручную.
//
// ПОПРАВКА (29.11.2026, в тот же день). Первая версия этого объяснения
// утверждала, что автопроверки позиций в продукте нет вовсе и история не
// наполняется никак. Это НЕПРАВДА: `services/ranking_checker.py` поднимается
// из `main.py` и раз в час обходит все активные ключи, записывая позицию в
// `search_rankings` — ту самую историю. Проверил после того, как написал;
// запомнить на будущее: «такого в продукте нет» — утверждение, которое надо
// подтверждать grep'ом, а не памятью о прочитанном коде.
//
// Что в этом месте правда и зачем ручная запись всё равно нужна: обход
// требует СВОБОДНОГО доверенного аккаунта (`_get_all_active_accounts` плюс
// `try_claim_account`), и у владельца без аккаунтов или с занятым флотом ключ
// пропускается молча — в журнал уходит warning, на экран ничего. Плюс
// позицию, увиденную глазами в своём клиенте, записать было нечем.
'use strict';

let RKH_ID = 0, RKH_WORD = '', RKH_ROWS = [];
// Страница истории по СМЕЩЕНИЮ. Раньше листали ростом самого потолка (к
// запрашиваемому limit прибавляли 60, не больше 365): на пределе ручки кнопка
// «Показать ещё» оставалась и перестала что-либо менять, а замеры за 365-м
// были недостижимы вовсе. Имя прежней переменной здесь намеренно не названо:
// сторож ищет его по тексту файла и нашёл бы собственное объяснение.
const RKH_PAGE_SIZE = 60;
let RKH_PAGE = null;

async function rkHistory(id, keyword) {
  RKH_ID = Number(id);
  RKH_WORD = String(keyword || '');
  RKH_ROWS = [];
  RKH_PAGE = null;
  _rkhShow('<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/ranking/history/' + RKH_ID
                        + '?limit=' + RKH_PAGE_SIZE + '&offset=0');
    RKH_ROWS = listOf(d, 'history');
    RKH_PAGE = d && d.page || null;
    globalThis.__rkhActive = typeof d?.is_active === 'boolean' ? d.is_active : null;
    _rkhRender();
  } catch (e) {
    _rkhShow(errHtml(errRu(e, 'Не удалось загрузить историю позиций'),
                     retryCall('rkHistory', RKH_ID, RKH_WORD)));
  }
}

function _rkhModal() {
  let el = document.getElementById('rkhMbg');
  if (!el) {
    el = document.createElement('div');
    el.id = 'rkhMbg';
    el.className = 'mbg';
    el.innerHTML = '<div class="modal" role="dialog" aria-modal="true" ' +
      'aria-label="История позиций"><div id="rkhBody"></div></div>';
    document.body.appendChild(el);
    el.addEventListener('click', ev => { if (ev.target === el) rkhClose(); });
  }
  el.classList.add('show');
  return el;
}

function _rkhShow(html) {
  _rkhModal();
  txt('rkhBody', html);
}

function rkhClose() {
  const el = document.getElementById('rkhMbg');
  if (el) el.classList.remove('show');
}

// Замер владелец ставит сам: открыл поиск Telegram, нашёл свой бот на
// четвёртой строке — записал 4. «Не нашёл» — это тоже замер, и он записывается
// пустым значением, иначе провалы не видны вовсе.
async function rkRecord(notFound) {
  if (!RKH_ID) return;
  let pos = null;
  if (!notFound) {
    const raw = ((await askPrompt('На какой строке поиска сейчас бот?',
      { placeholder: 'например 4' })) || '').trim();
    if (!raw) return;
    pos = Number(raw.replace(/[^\d]/g, ''));
    if (!Number.isInteger(pos) || pos < 1 || pos > 1000) {
      toast('⚠️ Нужно число от 1 до 1000');
      return;
    }
  } else if (!await askConfirm('Записать, что бота в поиске не нашлось?')) {
    return;
  }
  try {
    await api('/api/miniapp/ranking/record', { method: 'POST',
      body: JSON.stringify({ keyword_id: RKH_ID, position: notFound ? null : pos }) });
    toast('✅ Замер записан');
    await rkHistory(RKH_ID, RKH_WORD);
    // Обновляем и сам список: там же стоит текущая позиция и тренд, иначе
    // экран за спиной остался бы со старым числом.
    if (typeof loadRanking === 'function') loadRanking();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось записать замер')); }
}

// Догрузка следующей страницы: прежние строки остаются на месте, новые
// доклеиваются. Повторы отсекаем по паре (время замера, позиция) — страница
// может перехлестнуться, если между запросами добавился свежий замер.
async function rkhMore() {
  if (!RKH_ID) return;
  try {
    const d = await api('/api/miniapp/ranking/history/' + RKH_ID
                        + '?limit=' + RKH_PAGE_SIZE + '&offset=' + RKH_ROWS.length);
    const seen = new Set(RKH_ROWS.map(r => String(r.checked_at) + '|' + String(r.position)));
    listOf(d, 'history').forEach(r => {
      const k = String(r.checked_at) + '|' + String(r.position);
      if (!seen.has(k)) { seen.add(k); RKH_ROWS.push(r); }
    });
    RKH_PAGE = d && d.page || null;
    _rkhRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить историю')); }
}

function _rkhRender() {
  const rows = RKH_ROWS;
  let h = `<div class="modal-title">📈 ${esc(RKH_WORD || 'История позиций')}</div>`;
  if (!rows.length) {
    h += `<div style="font-size:var(--fs-md);color:var(--hint);line-height:1.6">
      Замеров пока нет. Позиция в поиске Telegram не считается сама: откройте
      поиск, найдите своего бота по этому слову и запишите строку, на которой
      он стоит. Из этих замеров и собирается история с трендом.
    </div>`;
  } else {
    // Сравнение «лучше/хуже» — по МЕНЬШЕ: первая строка поиска это #1.
    const known = rows.filter(r => r.position != null).map(r => Number(r.position));
    const best = known.length ? Math.min.apply(null, known) : null;
    const worst = known.length ? Math.max.apply(null, known) : null;
    h += UI.stats([
      { ico: '📊', label: 'Замеров', value: rows.length },
      { ico: '🥇', label: 'Лучшая', value: best === null ? '—' : '#' + best },
      { ico: '🥉', label: 'Худшая', value: worst === null ? '—' : '#' + worst },
    ]);
    h += '<div class="lst" style="margin-top:8px">' + rows.map(r => {
      const pos = r.position == null ? 'не найден' : '#' + Number(r.position);
      const when = r.checked_at || r.created_at || r.recorded_at;
      return `<div class="li"><div class="li-body">
        <div class="li-name">${esc(pos)}</div>
        <div class="li-sub">${esc(when ? ago(when) : '')}</div>
      </div></div>`;
    }).join('') + '</div>';
    // Сколько замеров осталось за потолком. Итог приходит с сервера; если он
    // его не посчитал, пишем только показанное и не выдумываем общее число.
    h += UI.more({
      shown: rows.length,
      total: RKH_PAGE && RKH_PAGE.total != null ? RKH_PAGE.total : null,
      maybeMore: !!(RKH_PAGE && RKH_PAGE.has_more),
      fn: 'rkhMore()',
      allLabel: 'Показаны все замеры',
    });
  }
  h += `<div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap">
    <button class="btn btn-p" style="flex:1 1 auto" onclick="rkRecord(false)">Записать замер</button>
    <button class="btn btn-s" style="flex:1 1 auto" onclick="rkRecord(true)">Не нашёлся</button>
  </div>
  ${typeof globalThis.__rkhActive === 'boolean' ? _rkhPauseHtml() : ''}
  <button class="btn btn-s" style="width:100%;margin-top:8px" onclick="rkhClose()">Закрыть</button>`;
  txt('rkhBody', h);
}

function _rkhPauseHtml() {
  const on = globalThis.__rkhActive;
  if (typeof on !== 'boolean') return '';
  return '<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="rkhPause()">'
    + (on ? '⏸ Не проверять автоматически' : '▶ Проверять снова') + '</button>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">'
    + (on ? 'Автопроверка идёт по этому слову.' : 'Слово на паузе: автопроверка его пропускает, история сохраняется.') + '</div>';
}

// Пауза автопроверки слова, как «⏸/▶» в боте: слово с историей остаётся,
// фоновый обход его пропускает и аккаунты на него не тратит.
async function rkhPause() {
  const id = RKH_ID, next = !globalThis.__rkhActive;
  if (!id || typeof globalThis.__rkhActive !== 'boolean') return;
  try {
    const r = await api('/api/miniapp/ranking/keyword/' + id + '/active',
      { method: 'POST', body: JSON.stringify({ active: next }) });
    if (id !== RKH_ID) return;
    globalThis.__rkhActive = !!r.is_active;
    toast(r.is_active ? '▶ Слово снова проверяется' : '⏸ Слово на паузе');
    _rkhRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить проверку')); }
}

// ══════════════════════════════════════════════════════════════════════
// ── RANKING ENGINE ───────────────────────────────────────────────────
// ══════════════════════════════════════════════════════════════════════
let _rankingFilter = 'all';

async function openRanking() {
  push('s-ranking');
  loadRanking();
}

async function loadRanking() {
  txt('rankingKeywords', '<div class="spin-wrap"><div class="spin"></div></div>');
  txt('rankingAlerts', '<div class="spin-wrap"><div class="spin"></div></div>');
  // Своим запросом, а не внутри /ranking: раздел листается, и подмешивать
  // его страницы в общую сводку значило бы тянуть всю историю сразу.
  loadRankingSearchEvents();
  try {
    const d = await api('/api/miniapp/ranking');
    const kw = d.keywords || [];
    const alerts = d.alerts || [];

    document.getElementById('rk-total').textContent = kw.length;
    document.getElementById('rk-top3').textContent = kw.filter(k => k.position != null && k.position <= 3).length;
    document.getElementById('rk-top10').textContent = kw.filter(k => k.position != null && k.position <= 10).length;
    const rkAl = document.getElementById('rk-alerts');
    rkAl.textContent = alerts.length;
    rkAl.style.color = alerts.length ? 'var(--orange)' : '';

    renderRankingChecker(d.checker, kw);
    renderRankingList(kw);
    renderRankingAlerts(alerts);
    renderRankingChart(kw);
  } catch(e) {
    txt('rankingKeywords', errHtml(errRu(e), 'loadRanking()'));
    txt('rankingAlerts', '');
  }
}

// Подпись о состоянии автопроверки. Молчит, когда проверять есть чем и
// проверка идёт: лишняя строка под рабочим списком учит её не читать.
function renderRankingChecker(checker, kw) {
  const host = document.getElementById('rankingChecker');
  if (!host) return;
  if (!kw || !kw.length) { host.innerHTML = ''; return; }
  const c = checker || {};
  if (c.ok === false) {
    host.innerHTML = `<div class="card" style="padding:12px;margin-bottom:8px;background:var(--bg-orange-16)">
      <b>Позиции сейчас не проверяются</b>
      <div style="font-size:var(--fs-md);color:var(--hint);margin-top:4px">Позицию в поиске
      смотрят вашим аккаунтом Telegram, а свободного аккаунта нет: он не подключён
      или занят операцией. Пока так, «не проверено» у слова не изменится само.</div>
      <button class="btn btn-s" style="margin-top:8px" onclick="goTab('accounts')">Подключить аккаунт</button>
    </div>`;
    return;
  }
  if (c.ok === null || c.ok === undefined) { host.innerHTML = ''; return; }
  // Проверять есть чем: показываем, как часто идёт обход, и даём проверить
  // сейчас — в боте такая кнопка была, а здесь приходилось ждать часа.
  const every = Number(c.interval_hours) || 1;
  const bots = [...new Set(kw.map(k => Number(k.bot_id)).filter(Boolean))];
  const btn = bots.length === 1
    ? `<button class="btn btn-s" style="margin-top:8px" onclick="rkCheckNow(${bots[0]})">Проверить сейчас</button>`
    : '';
  host.innerHTML = `<div class="card" style="padding:10px 12px;margin-bottom:8px">
    <div style="font-size:var(--fs-md);color:var(--hint)">Позиции проверяются сами
    ${every === 1 ? 'каждый час' : 'каждые ' + every + ' ч'} — вашим аккаунтом Telegram.</div>
    ${btn}</div>`;
}

function renderRankingList(kw) {
  let filtered = kw;
  if (_rankingFilter === 'improved') filtered = kw.filter(k => k.trend > 0);
  else if (_rankingFilter === 'dropped') filtered = kw.filter(k => k.trend < 0);
  else if (_rankingFilter === 'top3') filtered = kw.filter(k => k.position != null && k.position <= 3);

  if (!filtered.length) {
    txt('rankingKeywords', empty('🏆', 'Нет ключевых слов', 'Нажмите + для добавления'));
    return;
  }
  txt('rankingKeywords', filtered.map(k => {
    const pos = k.position;
    const posStr = pos != null ? '#' + pos : '—';
    const pc = pos != null ? (pos <= 3 ? 'b-gr' : pos <= 10 ? 'b-bl' : pos <= 30 ? 'b-or' : 'b-gy') : 'b-gy';
    const trend = k.trend > 0 ? '📈 +' + k.trend : k.trend < 0 ? '📉 ' + k.trend : '';
    const trendColor = k.trend > 0 ? 'var(--green)' : k.trend < 0 ? 'var(--red)' : 'var(--hint)';
    const region = k.region || 'ru';
    const regionFlags = { ru: '🇷🇺', ua: '🇺🇦', kz: '🇰🇿', global: '🌍' };
    return `<div class="li">
      <div class="ava ava-teal">🏆</div>
      <div class="li-body">
        <div class="li-name">${esc(k.keyword)}</div>
        <div class="li-sub">${regionFlags[region] || ''} ${esc(k.bot_username || '—')} · ${k.last_checked ? ago(k.last_checked) : 'не проверено'}</div>
      </div>
      <div class="li-right col end">
        <span class="badge ${pc}">${posStr}</span>
        <span style="font-size:var(--fs-xs);color:${trendColor}">${trend}</span>
      </div>
      <span class="icon-tap" onclick="rkHistory(${Number(k.id)},'${escJs(k.keyword)}')" role="button" tabindex="0" aria-label="История позиций и запись замера" title="История позиций · записать замер">📈</span>
      <span class="icon-tap" onclick="untrackRankingKeyword(${Number(k.id)},this)" role="button" tabindex="0" aria-label="Снять слово с отслеживания" title="Снять с отслеживания">🗑</span>
    </div>`;
  }).join(''));
}

function renderRankingAlerts(alerts) {
  if (!alerts.length) {
    txt('rankingAlerts', '<div class="empty-inline">Нет оповещений</div>');
    return;
  }
  txt('rankingAlerts', alerts.map(a => {
    const type = a.type === 'improved' ? '📈' : a.type === 'dropped' ? '📉' : '🔔';
    const color = a.type === 'improved' ? 'var(--green)' : a.type === 'dropped' ? 'var(--red)' : 'var(--orange)';
    return `<div class="li">
      <div class="ava" style="background:${color}22;color:${color}">${type}</div>
      <div class="li-body">
        <div class="li-name">${esc(a.keyword)}</div>
        <div class="li-sub" style="color:${color}">${esc(a.message||'')}</div>
      </div>
      <div class="li-right"><span style="font-size:var(--fs-xs);color:var(--hint)">${ago(a.created_at)}</span></div>
    </div>`;
  }).join(''));
}

// Подтверждённые изменения в поиске Telegram.
//
// В продукте два ряда оповещений, и экран показывал только ХУДШИЙ.
// `ranking_engine` пишет `ranking_alerts` по ОДНОМУ наблюдению: выдача
// Telegram дрожит, бот то виден, то нет, и оповещение приходит на каждое
// дрожание. `services/search_observer` — конвейер с окном подтверждения:
// событие становится правдой только после второго независимого наблюдения в
// течение шести часов. Эти подтверждённые события уходили одним сообщением в
// Telegram и не показывались больше НИГДЕ — пропустил сообщение, и картину
// не восстановить.
//
// Подпись события приходит С СЕРВЕРА (_SEARCH_EVENT_RU): в схеме CHECK на
// три значения, и четвёртое экран назвал бы машинным словом.
let RSE_ROWS = [], RSE_TOTAL = 0;

async function loadRankingSearchEvents(more) {
  if (!more) { RSE_ROWS = []; RSE_TOTAL = 0; }
  const box = document.getElementById('rankingEvents');
  if (!box) return;
  if (!RSE_ROWS.length) box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/ranking/search_events?limit=30&offset=' + RSE_ROWS.length);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Изменения не загрузились'), 'loadRankingSearchEvents()');
    return;
  }
  RSE_ROWS = RSE_ROWS.concat(listOf(d, 'items'));
  RSE_TOTAL = totalOf(d, RSE_ROWS);
  if (!RSE_ROWS.length) {
    // Пусто здесь — это ОТВЕТ, а не отсутствие данных: подтверждённых
    // изменений не было, то есть позиции держатся. Так и говорим.
    box.innerHTML = '<div class="empty-inline">Подтверждённых изменений не было — позиции держатся</div>';
    return;
  }
  box.innerHTML = RSE_ROWS.map(e => {
    const color = e.event_type === 'APPEARED' ? 'var(--green)'
      : e.event_type === 'DISAPPEARED' ? 'var(--red)' : 'var(--orange)';
    const move = (e.old_rank != null || e.new_rank != null)
      ? ' · ' + (e.old_rank != null ? '#' + num(e.old_rank) : 'нет')
        + ' → ' + (e.new_rank != null ? '#' + num(e.new_rank) : 'нет')
      : '';
    return '<div class="li"><div class="li-body">'
      + '<div class="li-name">' + esc(e.keyword || '')
      + (e.bot_username ? ' · @' + esc(e.bot_username) : '') + '</div>'
      + '<div class="li-sub" style="color:' + color + '">'
      + esc(e.event_label || '') + esc(move) + '</div></div>'
      + '<div class="li-right"><span style="font-size:var(--fs-xs);color:var(--hint)">'
      + ago(e.confirmed_at || e.occurred_at) + '</span></div></div>';
  }).join('')
    + moreBtn(RSE_ROWS.length, RSE_TOTAL, 'loadRankingSearchEvents(true)');
}

function renderRankingChart(kw) {
  const canvas = document.getElementById('rankingChart');
  const emptyEl = document.getElementById('rankingChartEmpty');
  // Пустой холст в 160px оставался на экране вместе с надписью «добавьте
  // слова»: карточка графика зияла пустотой в две трети экрана. Нет данных —
  // нет холста.
  if (!canvas || !kw.length) { if (emptyEl) emptyEl.style.display = 'block'; if (canvas) canvas.style.display = 'none'; return; }
  if (emptyEl) emptyEl.style.display = 'none';
  canvas.style.display = 'block';
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  canvas.width = rect.width * dpr;
  canvas.height = 160 * dpr;
  canvas.style.height = '160px';
  ctx.scale(dpr, dpr);
  const W = rect.width, H = 160;
  ctx.clearRect(0, 0, W, H);

  const withPos = kw.filter(k => k.history && k.history.length > 1);
  if (!withPos.length) {
    // Причина пустого графика бывает разной, и валить всё на «добавьте слова»
    // нечестно: слова могут быть, а замеров ещё нет.
    if (emptyEl) {
      emptyEl.textContent = kw.length
        ? 'Замеров пока мало: график появится после второй проверки позиций.'
        : 'Добавьте ключевые слова для отслеживания';
      emptyEl.style.display = 'block';
    }
    canvas.style.display = 'none';
    return;
  }
  const maxPos = Math.max(...withPos.flatMap(k => k.history.map(h => h.position)), 1);
  const colors = ['#5fb6ca', '#4a98ea', '#e8ad51', '#b16de8', '#e47272', '#76c45e', '#5e84e9'];

  withPos.slice(0, 7).forEach((k, idx) => {
    const hist = k.history;
    ctx.beginPath();
    ctx.strokeStyle = colors[idx % colors.length];
    ctx.lineWidth = 2;
    hist.forEach((h, i) => {
      const x = (i / (hist.length - 1)) * (W - 20) + 10;
      const y = (h.position / maxPos) * (H - 30) + 15;
      i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    });
    ctx.stroke();
    const last = hist[hist.length - 1];
    ctx.fillStyle = colors[idx % colors.length];
    ctx.font = '10px -apple-system, sans-serif';
    ctx.fillText(k.keyword.substring(0, 10), (W - 20) + 12, (last.position / maxPos) * (H - 30) + 19);
  });
}
