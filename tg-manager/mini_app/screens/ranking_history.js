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
