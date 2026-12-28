// 📊 Два блока внизу админской «Статистики» (openAdminStats в app_settings.js).
//
// «Переехавшие функции»: помогает ли указатель «функция переехала»
// (screens/door_moves.js) — скольким владельцам показан, сколько открыли
// функцию через него, сколько сняли.
// «Чем ищут функции»: слова, которыми люди находили плитки, когда поиск их
// не знал (screens/discovery_words.js). «Общее» — слово уже работает у всех;
// остальные — подсказка, какие синонимы дописать плиткам.
function _admListHtml(head, list, row) {
  if (!list || !list.length) return '';
  return '<div class="sec" style="margin-top:14px">' + head + '</div><div class="lst">'
    + list.map(x => {
      const [name, sub, val] = row(x);
      return '<div class="row"><div class="row-body"><div class="row-name">' + name + '</div>'
        + (sub ? '<div class="hint">' + sub + '</div>' : '') + '</div><div class="row-val">' + val + '</div></div>';
    }).join('') + '</div>';
}

function _admDoorMovesHtml(list) {
  return _admListHtml('🚪 Переехавшие функции', list, m => [esc(m.title), esc(m.to),
    num(m.shown) + ' · открыли ' + num(m.opened) + ' ('
      + (m.shown ? Math.round(100 * m.opened / m.shown) + '%' : '—') + ') · сняли ' + num(m.dismissed)]);
}

function _admDiscoveryHtml(rep) {
  const top = (rep && rep.top) || [];
  const head = '🔎 Чем ищут функции' + (rep && rep.total > top.length ? ' · ' + num(top.length) + ' из ' + num(rep.total) : '');
  return _admListHtml(head, top, w => ['«' + esc(w.word) + '»', esc(w.title),
    num(w.owners) + (w.shared ? ' · общее' : '')]);
}

// Плитки, которые реже всего открывают за 30 дней (services/feature_opens.py).
function _admRarestHtml(rep) {
  if (!rep || !rep.total) return '';
  const head = '🕳 Реже всего открывают · ' + num(rep.active) + ' владельцев открывали плитки за ' + num(rep.days) + ' дней';
  return _admListHtml(head, rep.rarest || [], f => [esc(f.title), esc(f.where),
    num(f.owners)]);
}
