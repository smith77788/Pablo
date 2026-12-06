// ── Плашка «идёт операция» (screens/op_live_bar.js) ────────────────────────
// Массовая операция — это минуты и часы работы флота, и всё это время о ней
// не было видно НИЧЕГО, кроме экрана очереди. Запустив инвайт и уйдя в
// контакты, владелец узнавал об окончании только из личного сообщения бота;
// опрос в приложении (`pollOpResult`) сдаётся через минуту словами «ещё
// выполняется — см. Очередь операций», то есть отправляет человека искать
// самому.
//
// Теперь поверх всех экранов висит узкая плашка: что идёт, сколько сделано и
// сколько осталось. Нажатие ведёт в саму операцию. Числа приходят из той же
// ручки, что значки вкладок (`/api/miniapp/badges`), поэтому второго опроса
// нет — только чаще, пока работа идёт.
'use strict';

const OP_BAR_FAST = 20e3;     // как часто обновляем, пока операция идёт
let _opBarId = null;
let _opBarData = null;
let _opBarTimer = null;

function renderOpLiveBar(op, stale = false) {
  let bar = document.getElementById('opLiveBar');
  if (!op || !op.id) {
    _opBarId = null;
    _opBarData = null;
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
    clearTimeout(_opBarTimer);
    _opBarTimer = null;
    return;
  }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'opLiveBar';
    bar.className = 'op-live';
    bar.setAttribute('role', 'button');
    bar.tabIndex = 0;
    bar.onkeydown = (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      e.preventDefault();
      if (e.key === 'Enter' && !e.repeat) bar.click();
    };
    bar.onkeyup = (e) => {
      if (e.key !== ' ') return;
      e.preventDefault();
      bar.click();
    };
    document.body.appendChild(bar);
  }
  _opBarId = op.id;
  _opBarData = op;
  const count = value => typeof value === 'number'
    || (typeof value === 'string' && /^\d+$/.test(value)) ? Number(value) : NaN;
  const total = count(op.total);
  const done = count(op.done);
  const measured = !stale && Number.isSafeInteger(total) && Number.isSafeInteger(done)
    && total > 0 && done >= 0 && done <= total;
  const finishing = measured && done === total;
  // Это счётчик обработки, а не подтверждённый итог. Даже если все цели
  // обработаны, API вернул ещё работающую операцию: не показываем «100%» до
  // завершения. Несогласованные счётчики не заменяем выдуманным прогрессом.
  const pct = measured ? Math.floor(done * 100 / total) : 0;
  let eta = '';
  try {
    if (measured && !finishing && typeof _opEta === 'function') {
      eta = _opEta(done, total, op.started_at);
    }
  } catch (_) { eta = ''; }
  const label = op.label || 'Операция';
  const progress = stale ? 'Не удалось обновить статус'
    : measured ? num(done) + ' из ' + num(total) : 'Прогресс уточняется';
  const status = finishing ? 'Итог ещё не подтверждён' : eta;
  // На узком экране конец строки скрывается. Важный статус ставим раньше
  // названия, чтобы длинное имя операции не спрятало отсутствие данных.
  const description = stale ? progress + ' · ' + label
    : finishing ? status + ' · ' + label + ' · ' + progress
    : label + ' · ' + progress + (status ? ' · ' + status : '');
  bar.setAttribute('aria-label', 'Открыть операцию №' + op.id + ': ' + description);
  bar.innerHTML =
    '<span class="op-live-ico" aria-hidden="true">⚙️</span>' +
    '<span class="op-live-txt">' + esc(description) + '</span>' +
    '<span class="op-live-pct" aria-hidden="true">' + (measured && !finishing ? pct + '%' : '…') + '</span>' +
    '<span class="op-live-fill" aria-hidden="true" style="width:' + pct + '%"></span>';
  bar.onclick = () => {
    if (typeof openOpDetail === 'function') openOpDetail(op.id);
  };
}

// Последнее состояние полезно как ссылка, но на сетевом сбое больше
// нельзя показывать его цифры как текущие.
function markOpLiveBarStale() {
  if (_opBarData) renderOpLiveBar(_opBarData, true);
}

// Пока операция идёт, числа устаревают за секунды, поэтому спрашиваем чаще
// обычного — но тем же запросом, что значки вкладок.
function opLiveBarTick() {
  clearTimeout(_opBarTimer);
  if (!_opBarId) return;
  _opBarTimer = setTimeout(() => {
    if (typeof refreshTabBadges === 'function') refreshTabBadges(true);
  }, OP_BAR_FAST);
}
