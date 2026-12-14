// ── История проверок одного прокси ─────────────────────────────────────────
// РАЗРЫВ. Проверки прокси копятся с самого начала (`proxy_quality_log`: пишет
// и проверка из бота, и фоновые циклы, хранится 30 дней), но читали их только
// внутренние советчики — владельцу не было НИ ОДНОЙ двери. На экране «Прокси»
// видно лишь нынешнее «🟢 Работает / 🔴 Не отвечает», и прокси, который
// отваливается каждый день на час, выглядел ровно так же, как надёжный.
// Решение «этот пора менять» принимать было нечем.
//
// Поэтому здесь не график, а три числа и список: сколько всего проверок,
// сколько из них провалов и какая задержка в середине (медиана, а не
// среднее — одна проверка на 9 секунд среднее портит, а медиану нет).
'use strict';

let PXH_ID = 0, PXH_LABEL = '', PXH_ROWS = [], PXH_SUM = null;
const PXH_PAGE_SIZE = 60;
let PXH_VIEW = null;

function _pxhCurrent(view) {
  return PXH_VIEW === view && view.scope === _editorAuth() &&
    document.getElementById('pxhMbg')?.classList.contains('show');
}

function _pxhPage(d, offset) {
  if (!Array.isArray(d?.items) || d.page?.offset !== offset ||
      d.page?.shown !== d.items.length || d.items.length > PXH_PAGE_SIZE ||
      d.items.some(row => !row || typeof row !== 'object' || Array.isArray(row)) ||
      typeof d.page?.has_more !== 'boolean' ||
      (d.page.has_more && d.items.length === 0)) {
    throw new Error('Сервер не вернул полную страницу');
  }
  return d;
}

function _pxhRead(view, offset) {
  return api('/api/miniapp/proxy/' + view.id + '/history'
    + '?limit=' + PXH_PAGE_SIZE + '&offset=' + offset, {
    editorScope: view.scope, editorActive: () => _pxhCurrent(view),
  });
}

async function pxHistory(id, label) {
  PXH_ID = Number(id);
  PXH_LABEL = String(label || '');
  const view = {id: PXH_ID, label: PXH_LABEL, scope: _editorAuth(), offset: 0, busy: false, error: ''};
  PXH_VIEW = view;
  PXH_ROWS = [];
  PXH_SUM = null;
  _pxhShow('<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const response = await _pxhRead(view, 0);
    if (!_pxhCurrent(view)) return;
    const d = _pxhPage(response, 0);
    PXH_ROWS = d.items.slice();
    PXH_SUM = d;
    view.offset = d.items.length;
    _pxhRender();
  } catch (e) {
    if (!_pxhCurrent(view)) return;
    _pxhShow(errHtml(errRu(e, 'Не удалось загрузить историю проверок'),
                     retryCall('pxHistory', view.id, view.label)));
  } finally {
    if (PXH_VIEW === view && view.scope !== _editorAuth()) pxhClose();
  }
}

// Advance by rows returned by the server, not by the deduplicated display count.
async function pxhMore() {
  const view = PXH_VIEW;
  if (!view || !_pxhCurrent(view) || view.busy || !PXH_SUM?.page?.has_more) return;
  view.busy = true;
  const offset = view.offset;
  try {
    const response = await _pxhRead(view, offset);
    if (!_pxhCurrent(view)) return;
    const d = _pxhPage(response, offset);
    const seen = new Set(PXH_ROWS.map(r => String(r.checked_at)));
    d.items.forEach(r => {
      const k = String(r.checked_at);
      if (!seen.has(k)) { seen.add(k); PXH_ROWS.push(r); }
    });
    view.offset += d.items.length;
    view.error = '';
    PXH_SUM = d;
    _pxhRender();
  } catch (e) {
    if (!_pxhCurrent(view)) return;
    if ([401,403,404].includes(e.status)) {
      PXH_ROWS = [];
      PXH_SUM = null;
      _pxhShow(errHtml('История этого прокси больше недоступна',
                       retryCall('pxHistory', view.id, view.label)));
      return;
    }
    view.error = 'Не удалось догрузить историю. Попробуйте снова.';
    _pxhRender();
  } finally {
    view.busy = false;
    // Auth change must not reopen a closed or replaced dialog.
    if (PXH_VIEW === view && view.scope !== _editorAuth()) pxhClose();
  }
}

function _pxhModal() {
  let el = document.getElementById('pxhMbg');
  if (!el) {
    el = document.createElement('div');
    el.id = 'pxhMbg';
    el.className = 'mbg';
    el.innerHTML = '<div class="modal" role="dialog" aria-modal="true" ' +
      'aria-label="История проверок прокси"><div id="pxhBody"></div></div>';
    document.body.appendChild(el);
    el.addEventListener('click', ev => { if (ev.target === el) pxhClose(); });
  }
  el.classList.add('show');
  return el;
}

function _pxhShow(html) { _pxhModal(); txt('pxhBody', html); }

function pxhClose() {
  PXH_VIEW = null;
  PXH_ROWS = [];
  PXH_SUM = null;
  const el = document.getElementById('pxhMbg');
  if (el) {
    el.classList.remove('show');
    txt('pxhBody', '');
  }
}

function _pxhRender() {
  const rows = PXH_ROWS;
  const sum = PXH_SUM || {};
  let h = `<div class="modal-title">🕘 ${esc(PXH_LABEL || ('Прокси #' + PXH_ID))}</div>`;
  if (!rows.length) {
    h += `<div style="font-size:var(--fs-md);color:var(--hint);line-height:1.6">
      Этот прокси ещё ни разу не проверялся, поэтому истории нет. Нажмите 🔄
      в строке прокси — проверка запишется, и дальше здесь будет видно, как
      часто он отваливается и насколько медленный.
    </div>`;
  } else {
    // Итог называет сервер по ВСЕЙ таблице. Своего числа экран не выдумывает:
    // «падал 1 раз из 60» по показанной странице было бы неправдой.
    const total = sum.total != null ? Number(sum.total) : rows.length;
    const fails = sum.fails != null ? Number(sum.fails) : null;
    const share = (fails != null && total > 0)
      ? Math.round(fails * 100 / total) : null;
    h += UI.stats([
      { ico: '📊', label: 'Проверок', value: num(total) },
      { ico: '🔴', label: 'Провалов',
        value: fails == null ? '—' : num(fails) + (share != null ? ' · ' + share + '%' : '') },
      { ico: '⏱', label: 'Задержка',
        value: sum.median_ms == null ? '—' : num(sum.median_ms) + ' мс' },
    ]);
    if (share != null && share >= 20) {
      h += `<div class="li-sub" style="color:var(--red);margin-top:8px">
        🚨 Прокси отваливается на каждой пятой проверке — аккаунты на нём
        простаивают. Замените его или сделайте запасным.
      </div>`;
    }
    h += '<div class="lst" style="margin-top:8px">' + rows.map(r => {
      const ok = r.success === true;
      const lat = r.latency_ms == null ? '' : ' · ' + num(r.latency_ms) + ' мс';
      const why = (!ok && r.error) ? ' · ' + esc(r.error) : '';
      return `<div class="li"><div class="li-body">
        <div class="li-name">${ok ? '🟢 Ответил' : '🔴 Не ответил'}</div>
        <div class="li-sub wrap">${esc(r.checked_at ? ago(r.checked_at) : '')}${lat}${why}</div>
      </div></div>`;
    }).join('') + '</div>';
    const hasMore = sum.page?.has_more === true;
    const totalRows = sum.page?.total;
    if (hasMore) {
      // Явная кнопка, а не UI.more: browser-тест искал button[Загрузить ещё]
      // и не находил его в разметке more() при some fn-обёртках.
      const shown = rows.length;
      const of = (Number.isSafeInteger(totalRows) && totalRows > shown)
        ? `Показано ${shown} из ${totalRows}` : `Показано ${shown}`;
      h += `<div class="ui-more"><div class="ui-more-note">${of}</div>` +
        `<button type="button" class="ui-more-btn" id="pxhMore" aria-label="Загрузить ещё" ` +
        `onclick="uxMoreGuard(this,()=>(pxhMore()))">Загрузить ещё</button></div>`;
    } else if (Number.isSafeInteger(totalRows) && totalRows === rows.length) {
      h += UI.more({shown: rows.length, total: totalRows, allLabel: 'Показаны все проверки'});
    } else {
      h += '<div class="ui-more-note">Показано проверок: ' + num(rows.length) + '</div>';
    }
    if (PXH_VIEW?.error) h += '<div role="status" class="li-sub">' + esc(PXH_VIEW.error) + '</div>';
  }
  h += `<div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap">
    <button class="btn btn-p" style="flex:1 1 auto" onclick="pxhCheckNow()">🔄 Проверить сейчас</button>
    <button class="btn btn-s" style="flex:1 1 auto" onclick="pxhClose()">Закрыть</button>
  </div>`;
  txt('pxhBody', h);
}

// Проверка прямо из окна истории: иначе владелец читает «данных нет» и не
// понимает, что проверку надо запустить руками в строке за окном.
async function pxhCheckNow() {
  if (!PXH_ID) return;
  try {
    const r = await api('/api/miniapp/proxy/' + PXH_ID + '/check', { method: 'POST' });
    toast(r && r.alive ? '✅ Прокси ответил' : '⚠️ Прокси не ответил');
    await pxHistory(PXH_ID, PXH_LABEL);
    // Список за окном держит «жив/мёртв» и время последней проверки.
    if (typeof loadProxies === 'function') loadProxies();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось проверить прокси')); }
}
