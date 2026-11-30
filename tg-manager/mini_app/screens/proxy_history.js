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

async function pxHistory(id, label) {
  PXH_ID = Number(id);
  PXH_LABEL = String(label || '');
  PXH_ROWS = [];
  PXH_SUM = null;
  _pxhShow('<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/proxy/' + PXH_ID + '/history'
                        + '?limit=' + PXH_PAGE_SIZE + '&offset=0');
    PXH_ROWS = listOf(d, 'items');
    PXH_SUM = d || null;
    _pxhRender();
  } catch (e) {
    _pxhShow(errHtml(errRu(e, 'Не удалось загрузить историю проверок'),
                     retryCall('pxHistory', PXH_ID, PXH_LABEL)));
  }
}

// Догрузка следующей страницы: смещение считается от числа уже показанных
// строк, прежние остаются на месте. Повторы отсекаем по времени проверки —
// страница может перехлестнуться, если проверка прошла между запросами.
async function pxhMore() {
  if (!PXH_ID) return;
  try {
    const d = await api('/api/miniapp/proxy/' + PXH_ID + '/history'
                        + '?limit=' + PXH_PAGE_SIZE + '&offset=' + PXH_ROWS.length);
    const seen = new Set(PXH_ROWS.map(r => String(r.checked_at)));
    listOf(d, 'items').forEach(r => {
      const k = String(r.checked_at);
      if (!seen.has(k)) { seen.add(k); PXH_ROWS.push(r); }
    });
    if (d) PXH_SUM = d;
    _pxhRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить историю')); }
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
  const el = document.getElementById('pxhMbg');
  if (el) el.classList.remove('show');
}

function _pxhRender() {
  const rows = PXH_ROWS;
  const sum = PXH_SUM || {};
  let h = `<div class="modal-title">🕘 ${esc(PXH_LABEL || ('Прокси #' + PXH_ID))}</div>`;
  if (!rows.length) {
    h += `<div style="font-size:13px;color:var(--hint);line-height:1.6">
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
    h += UI.more({
      shown: rows.length,
      total: (sum.page && sum.page.total != null) ? sum.page.total : null,
      maybeMore: !!(sum.page && sum.page.has_more),
      fn: 'pxhMore()',
      allLabel: 'Показаны все проверки',
    });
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
