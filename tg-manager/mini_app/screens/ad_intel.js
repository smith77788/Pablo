// ── Разведка рекламы: списки и карточки (screens/ad_intel.js) ──────────────
// Экран и KPI открывает openAdIntel (index.html), состояние — глобальный _adi.
// Здесь: вкладки «Каналы / Рекламодатели / Объявления», поиск, сортировка,
// фильтры, «Показать ещё», карточка канала и карточка рекламодателя.
//
// Доли приходят ДОЛЯМИ: reach_rate 0.35 = охват 35%. Прежний экран печатал
// долю как проценты («ER 0,4%» при охвате 35%).
//
// Классический скрипт: грузится после основного блока index.html.
'use strict';

const ADI_SORTS = {
  channels: [['quality','По качеству'],['roi','💡 Выгоднее на рубль'],
             ['subscribers','По подписчикам'],['reach','По охвату'],
             ['engagement','По вовлечённости'],['ads','По частоте рекламы'],['price','Сначала дешёвые'],
             ['recent','Недавно обновлённые']],
  advertisers: [['placements','По числу размещений'],['channels','По числу каналов'],
                ['views','По просмотрам'],['recent','Недавние']],
  ads: [['recent','Сначала новые']],
  // У рынка сортировать нечего: это сводка, а не список.
  market: [],
};
const ADI_KINDS = [['','Все'],['channel','Каналы'],['bot','Боты'],['site','Сайты'],['invite','Закрытые']];
const ADI_PAGE = 30;

function adiPct(x, digits) {
  const v = (Number(x)||0) * 100;
  return v.toFixed(digits == null ? (v < 10 ? 1 : 0) : digits).replace('.', ',') + '%';
}
function adiRub(n) { return n ? '~' + num(n) + ' ₽' : '—'; }
function adiAgo(iso) { return iso ? ago(iso) : ''; }
// Сайт рекламодателя — во внешнем браузере: openTelegramLink открывает только t.me.
function adiOpenSite(domain) {
  const url = 'https://' + String(domain || '').replace(/^https?:\/\//, '');
  try { if (tg && tg.openLink) { tg.openLink(url, {try_instant_view:false}); return; } } catch(_) {}
  try { window.open(url, '_blank'); } catch(_) { copyToClipboard(url, 'Ссылка скопирована'); }
}

// ── Вкладки ──────────────────────────────────────────────────────────────

function adIntelShowTab(tab) {
  _adi.tab = tab;
  document.querySelectorAll('#adIntelTabs .chip').forEach(c =>
    c.classList.toggle('on', c.dataset.tab === tab));
  const ids = {channels:'adIntelChannels', advertisers:'adIntelAdv', ads:'adIntelAds',
               market:'adIntelMarket'};
  Object.entries(ids).forEach(([t,id]) => {
    const el = document.getElementById(id);
    if (el) el.style.display = t === tab ? '' : 'none';
  });
  const sel = document.getElementById('adIntelSort');
  if (sel) {
    const opts = ADI_SORTS[tab] || [];
    if (!opts.some(o => o[0] === _adi.sort)) _adi.sort = opts.length ? opts[0][0] : '';
    sel.innerHTML = '';
    opts.forEach(([k,l]) => sel.add(new Option(l, k, false, k === _adi.sort)));
    sel.style.display = opts.length > 1 ? '' : 'none';
  }
  const q = document.getElementById('adIntelQ');
  if (q) {
    // У рынка поиск по строке не к чему применять: это сводка по нише, а не
    // список. Оставить поле значило бы предложить действие, которое ничего
    // не делает.
    q.style.display = tab === 'market' ? 'none' : '';
    q.placeholder = tab === 'ads' ? 'Поиск по тексту или рекламодателю'
                  : tab === 'advertisers' ? 'Поиск рекламодателя' : 'Поиск канала';
  }
}

function adIntelTab(tab) {
  if (_adi.tab !== tab) { _adi.niche = ''; _adi.kind = ''; }
  adIntelShowTab(tab);
  adIntelReload();
}

function adIntelSearch() {
  clearTimeout(_adiSearchT);
  _adiSearchT = setTimeout(adIntelReload, 350);
}

function adIntelSetFilter(key, val) {
  _adi[key] = (key === 'clean' || key === 'erid') ? !_adi[key] : val;
  // Бюджет сузил список — сортировка «выгоднее на рубль» и есть ответ на
  // вопрос, ради которого бюджет вводят.
  if (key === 'budget' && Number(val) > 0 && _adi.sort === 'quality') _adi.sort = 'roi';
  adIntelReload();
}

function adIntelReload() {
  _adi.q = (document.getElementById('adIntelQ')?.value || '').trim();
  const sel = document.getElementById('adIntelSort');
  if (sel && sel.value) _adi.sort = sel.value;
  _adi.offset = 0;
  adIntelShowTab(_adi.tab);
  adIntelLoad(false);
}

function adIntelMore() {
  _adi.offset += ADI_PAGE;
  adIntelLoad(true);
}

async function adIntelLoad(append) {
  const tab = _adi.tab;
  if (tab === 'market') { await adIntelMarketLoad(); return; }
  const box = {channels:'adIntelChannels', advertisers:'adIntelAdv', ads:'adIntelAds'}[tab];
  const el = document.getElementById(box);
  if (!el) return;
  if (!append) el.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  txt('adIntelMore', '');
  const p = new URLSearchParams({limit: ADI_PAGE, offset: _adi.offset});
  if (_adi.q) p.set('q', _adi.q);
  if (_adi.sort) p.set('sort', _adi.sort);
  let url;
  if (tab === 'channels') {
    if (_adi.niche) p.set('niche', _adi.niche);
    if (_adi.clean) p.set('clean', '1');
    if (Number(_adi.budget) > 0) p.set('budget', Number(_adi.budget));
    url = '/api/miniapp/ad_intel/channels?' + p;
  } else if (tab === 'advertisers') {
    if (_adi.kind) p.set('kind', _adi.kind);
    url = '/api/miniapp/ad_intel/advertisers?' + p;
  } else {
    if (_adi.erid) p.set('erid', '1');
    if (_adi.days) p.set('days', _adi.days);
    url = '/api/miniapp/ad_intel/ads?' + p;
  }
  try {
    const d = await api(url);
    const items = d.items || [];
    // Показанное копится для выгрузки: CSV отдаёт ровно то, что видно.
    adIntelLoad.items = (append && adIntelLoad.tab === tab ? adIntelLoad.items || [] : []).concat(items);
    adIntelLoad.tab = tab;
    if (tab === 'channels') adIntelFiltersChannels(d.niches || []);
    else if (tab === 'advertisers') adIntelFiltersAdv();
    else adIntelFiltersAds();
    const html = tab === 'channels' ? items.map((...a) => adIntelChannelRow(...a)).join('')
               : tab === 'advertisers' ? items.map((...a) => adIntelAdvRow(...a)).join('')
               : items.map(a => adIntelAdRow(a, true)).join('');
    if (!append && !items.length) {
      const filtered = _adi.q || _adi.niche || _adi.kind || _adi.clean || _adi.erid || _adi.days;
      el.innerHTML = filtered
        ? empty('🔍', 'Ничего не найдено', 'Измените поиск или снимите фильтр')
        : tab === 'advertisers'
          ? empty('🏢', 'Рекламодателей пока нет', 'В рекламе добавленных каналов ещё не нашлось ссылок на рекламодателей. Разведка обновляет каналы раз в сутки и дополнит список сама', {label:'➕ Добавить каналы', fn:'openAdIntelModal()'})
          : empty('📰', 'Рекламных постов пока нет', 'В последних 100 постах добавленных каналов реклама не найдена. Разведка обновляет каналы раз в сутки', {label:'➕ Добавить каналы', fn:'openAdIntelModal()'});
    } else if (append) {
      el.insertAdjacentHTML('beforeend', html);
    } else {
      el.innerHTML = html;
    }
    const shown = _adi.offset + items.length;
    const csv = adIntelLoad.items.length
      ? `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="adIntelExportCsv()">⬇️ Выгрузить показанное в CSV · ${num(adIntelLoad.items.length)}</button>` : '';
    txt('adIntelMore', (d.has_more
      ? `<button class="btn btn-s" style="width:100%" onclick="uxMoreGuard(this,()=>(adIntelMore()))">Показать ещё · ${num(shown)} из ${num(d.total||0)}</button>`
      : (d.total ? `<div class="field-note" style="text-align:center">Всего: ${num(d.total)}</div>` : '')) + csv);
  } catch (e) {
    if (!append) el.innerHTML = errHtml(errRu(e), 'adIntelReload()');
    else toast('⚠️ ' + errRu(e));
  }
}

function adiChip(label, on, fn) {
  return `<span class="chip${on ? ' on' : ''}" role="button" tabindex="0" onclick="${fn}">${esc(label)}</span>`;
}

// Бюджет закупки. Экран умел сортировать по качеству и по цене ПО
// ОТДЕЛЬНОСТИ, то есть наверху оказывались и «дорогой хороший», и «дешёвый
// никакой», а вопрос «куда вложить сто тысяч» приходилось считать в голове:
// рекомендации с ROI и фильтром по бюджету были только в боте
// (`ad_intelligence.get_recommendations`). Теперь то же на экране — сортировка
// «выгоднее на рубль» и потолок цены.
const ADI_BUDGETS = [[0, 'Любой бюджет'], [5000, 'до 5 000 ₽'],
                     [20000, 'до 20 000 ₽'], [100000, 'до 100 000 ₽']];
async function adIntelBudgetAsk() {
  const v = await askPrompt('Бюджет на одно размещение, ₽', {type: 'number'});
  if (v === null) return;
  const n = Math.max(0, Math.min(2000000000, parseInt(String(v).replace(/[^0-9]/g, ''), 10) || 0));
  adIntelSetFilter('budget', n);
}
function adIntelFiltersChannels(niches) {
  const chips = [adiChip('Все ниши', !_adi.niche, "adIntelSetFilter('niche','')")]
    .concat(niches.map(n => adiChip(`${n.niche} · ${n.count}`, _adi.niche === n.niche,
      `adIntelSetFilter('niche','${escJs(n.niche)}')`)));
  chips.push(adiChip('✅ Без признаков накрутки', _adi.clean, "adIntelSetFilter('clean')"));
  const b = Number(_adi.budget) || 0;
  ADI_BUDGETS.forEach(([v, l]) =>
    chips.push(adiChip(l, b === v, `adIntelSetFilter('budget',${v})`)));
  // Свой потолок — если он уже задан и не совпал с готовыми, показываем его.
  if (b > 0 && !ADI_BUDGETS.some(([v]) => v === b))
    chips.push(adiChip('до ' + num(b) + ' ₽', true, "adIntelBudgetAsk()"));
  chips.push(adiChip('✏️ Свой бюджет', false, "adIntelBudgetAsk()"));
  txt('adIntelFilters', chips.join(''));
}
function adIntelFiltersAdv() {
  txt('adIntelFilters', ADI_KINDS.map(([k,l]) =>
    adiChip(l, _adi.kind === k, `adIntelSetFilter('kind','${k}')`)).join(''));
}
function adIntelFiltersAds() {
  const chips = [[0,'За всё время'],[7,'7 дней'],[30,'30 дней']].map(([d,l]) =>
    adiChip(l, (_adi.days||0) === d, `adIntelSetFilter('days',${d})`));
  chips.push(adiChip('С маркировкой erid', _adi.erid, "adIntelSetFilter('erid')"));
  txt('adIntelFilters', chips.join(''));
}

// ── Выгрузка ─────────────────────────────────────────────────────────────
// Подборка каналов под закупку, список рекламодателей или объявлений —
// в таблицу одним файлом, с теми же отборами и сортировкой, что на экране.
// Доли — в процентах, как на экране, а не долями.
function adIntelCsv(tab, items) {
  const pct = x => ((Number(x) || 0) * 100).toFixed(1).replace('.', ',');
  const heads = {
    channels: ['Канал', 'Ссылка', 'Подписчики', 'Охват, %', 'ER, %', 'Рекламы в неделю', 'Цена поста, ₽', 'Качество', 'Ниша'],
    advertisers: ['Рекламодатель', 'Тип', 'Размещений', 'Каналов', 'Просмотров', 'Последний раз'],
    ads: ['Дата', 'Канал', 'Рекламодатель', 'Просмотры', 'ER, %', 'erid', 'Текст'],
  };
  const row = {
    channels: c => [c.title || '', c.username ? 'https://t.me/' + c.username : '', c.subscribers || 0, pct(c.reach_rate),
      pct(c.engagement_rate), String(c.ads_per_week || 0).replace('.', ','), c.ad_price_rub || '', Math.round(Number(c.quality_score) || 0), c.niche || ''],
    advertisers: a => [a.username || '', a.kind_label || a.kind || '', a.placements || 0, a.channels || 0, a.views || 0, a.last_seen || ''],
    ads: a => [a.date || '', a.channel ? '@' + a.channel : '', a.advertiser || '', a.views || 0, pct(a.er), a.has_erid ? 'да' : 'нет',
      String(a.text || '').replace(/\s+/g, ' ').slice(0, 500)],
  };
  if (!heads[tab]) return '';
  const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  return [heads[tab]].concat((items || []).map(row[tab])).map(r => r.map(q).join(';')).join('\r\n');
}

function adIntelExportCsv() {
  const tab = adIntelLoad.tab, items = adIntelLoad.items || [];
  if (!items.length) { toast('Нечего выгружать'); return; }
  const name = {channels: 'kanaly', advertisers: 'reklamodateli', ads: 'obyavleniya'}[tab] || 'razvedka';
  const blob = new Blob(['\ufeff' + adIntelCsv(tab, items)], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'razvedka_' + name + '_' + new Date().toISOString().slice(0, 10) + '.csv';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  toast('⬇️ Выгружено: ' + num(items.length));
}

// ── Строки ───────────────────────────────────────────────────────────────

// Подпись рекламодателя и канала: @ник только когда ник есть.
//
// Было `'@' + a.username` без запасного варианта, и у строки без ника экран
// назывался «🏢 @undefined» — обход экранов 14.12.2026 поймал это и на канале
// («📺 @undefined»). Ник здесь ещё и КЛЮЧ: карточка открывается только по нему,
// поэтому строка без ника не должна выглядеть нажимаемой — иначе владелец
// попадает на пустой экран с ошибкой вместо честного «ник неизвестен».
function adiWho(kind, username, fallback) {
  const site = kind === 'site' || kind === 'invite';
  const v = oneOf(username);
  return v ? (site ? v : '@' + v) : (fallback || 'без ника');
}
function adiChanName(c) {
  return c.channel_id ? chanName(c) : oneOf(c.title, atName(c.username), 'Канал');
}
// Атрибуты нажимаемой строки — или ничего, если открывать нечего.
function adiTapAttrs(username, call) {
  return oneOf(username) ? ` tap" role="button" tabindex="0" onclick="${call}` : '"';
}

function adIntelChannelRow(c) {
  const nm = adiChanName(c);
  const flags = (c.fraud_flags || []).length;
  const sub = [
    c.username ? '@' + esc(c.username) : '',
    num(c.subscribers || 0) + ' подписчиков',
    'охват ' + adiPct(c.reach_rate),
    'ER ' + adiPct(c.engagement_rate),
    c.ads_per_week ? String(c.ads_per_week).replace('.', ',') + ' рекл./нед.' : 'без рекламы',
    c.ad_price_rub ? 'пост ' + adiRub(c.ad_price_rub) : '',
  ].filter(Boolean).join(' · ');
  const warn = c.last_error ? '⚠️ ' : (flags ? '🚩 ' : '');
  return `
    <div class="row${adiTapAttrs(c.username, `openAdChannel('${escJs(c.username)}')`)}>
      <div class="row-ico" style="background:var(--bg-yellow-16)">📺</div>
      <div class="row-body">
        <div class="row-name">${warn}${esc(nm)}</div>
        <div class="row-val">${sub}</div>
      </div>
      <div class="row-right" style="display:flex;align-items:center;gap:5px"><span style="color:var(--orange);font-size:var(--fs-md)" title="Качество для размещения">${(Number(c.quality_score)||0).toFixed(0)}/100</span><span class="chev">›</span></div>
    </div>`;
}

function adIntelAdvRow(a) {
  const ico = {bot:'🤖', site:'🌐', invite:'🔒'}[a.kind] || '📣';
  const nm = adiWho(a.kind, a.username, 'Рекламодатель без ника');
  return `
    <div class="row${adiTapAttrs(a.username, `openAdAdvertiser('${escJs(a.username)}')`)}>
      <div class="row-ico" style="background:var(--bg-violet-16)">${ico}</div>
      <div class="row-body">
        <div class="row-name">${esc(nm)}</div>
        <div class="row-val">${esc(a.kind_label || '')}${a.kind_label ? ' · ' : ''}${num(a.placements||0)} ${plural(a.placements||0,'размещение','размещения','размещений')} в ${num(a.channels||0)} ${plural(a.channels||0,'канале','каналах','каналах')} · ${num(a.views||0)} просмотров</div>
      </div>
      <div class="row-right" style="display:flex;align-items:center;gap:5px"><span style="color:var(--hint);font-size:var(--fs-md)">${adiAgo(a.last_seen)}</span><span class="chev">›</span></div>
    </div>`;
}

function adIntelAdRow(a, showChannel) {
  const who = a.advertiser
    ? `<span class="tap" role="button" tabindex="0" style="color:var(--accent)" onclick="event.stopPropagation();openAdAdvertiser('${escJs(a.advertiser)}')">${esc(a.advertiser_kind === 'site' || a.advertiser_kind === 'invite' ? a.advertiser : '@' + a.advertiser)}</span>`
    : '<span style="color:var(--hint)">рекламодатель не определён</span>';
  const where = showChannel && a.channel
    ? `<span class="tap" role="button" tabindex="0" onclick="event.stopPropagation();openAdChannel('${escJs(a.channel)}')">в ${esc(a.channel_title || '@' + a.channel)}</span> · ` : '';
  const badge = a.has_erid ? '<span style="color:var(--green)">erid</span> · ' : '';
  const why = (a.reasons || []).slice(0, 3).join(', ');
  const open = a.channel && a.msg_id ? `openTgUser('${escJs(a.channel)}/${Number(a.msg_id)}')` : '';
  return `
    <div class="card${open ? ' tap' : ''}" ${open ? `role="button" tabindex="0" onclick="${open}"` : ''} style="margin:0 16px 8px">
      <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">${where}${badge}${adiAgo(a.date)} · ${num(a.views||0)} просмотров · ER ${adiPct(a.er)}</div>
      <div style="font-size:var(--fs-md);white-space:pre-wrap;max-height:7.5em;overflow:hidden">${esc(a.text || '')}</div>
      <div style="font-size:var(--fs-sm);margin-top:6px">Рекламодатель: ${who}</div>
      ${why ? `<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">Почему реклама: ${esc(why)} · уверенность ${Number(a.confidence)||0}%</div>` : ''}
    </div>`;
}

// ── Карточка канала ──────────────────────────────────────────────────────

async function openAdChannel(username) {
  push('s-adchan');
  txt('adChanTitle', '📺 ' + esc(atName(username) || 'Канал'));
  txt('adChanBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const c = await api('/api/miniapp/ad_intel/channel/' + encodeURIComponent(username));
    // Запасное имя — то, по которому экран и открыли: без него ответ без
    // `title` и `username` давал заголовок «📺 @undefined». (Эту же находку
    // параллельно закрыла соседняя ветка; здесь она закрыта общей дверью —
    // `@` появляется только при наличии ника, и при пустом ответе остаётся
    // честное «Канал».)
    txt('adChanTitle', '📺 ' + esc(oneOf(c.title, atName(c.username), atName(username), 'Канал')));
    const kpi = (v, l) => `<div class="kpi-card"><div class="kpi-val">${v}</div><div class="kpi-lbl">${l}</div></div>`;
    const flags = (c.fraud_flags || []);
    const err = c.last_error ? `<div class="card" style="margin:0 16px 8px;font-size:var(--fs-md)">⚠️ Последнее обновление не удалось: ${esc(c.last_error)}</div>` : '';
    const fraud = flags.length
      ? `<div class="card" style="margin:0 16px 8px;font-size:var(--fs-md)">🚩 Признаки накрутки:<br>${flags.map(f => '• ' + esc(f)).join('<br>')}</div>`
      : (c.posts_scanned ? '<div class="field-note" style="padding:0 16px 8px">✅ Признаков накрутки не найдено</div>' : '');
    const advs = (c.advertisers || []).map(a => adIntelAdvRow({
      username: a.username, kind: a.kind, kind_label: a.kind_label,
      placements: a.posts, channels: 1, views: a.views, last_seen: a.last_seen})).join('');
    const ads = (c.ads || []).map(a => adIntelAdRow(a, false)).join('');
    txt('adChanBody', `
      ${err}
      <div class="kpi-row" style="padding:8px 16px 10px">
        ${kpi((Number(c.quality_score)||0).toFixed(0) + '<span style="font-size:var(--fs-sm);color:var(--hint)">/100</span>', 'Качество')}
        ${kpi(num(c.subscribers||0), 'Подписчиков')}
        ${kpi(adiPct(c.reach_rate), 'Охват поста')}
        ${kpi(adiPct(c.engagement_rate), 'Вовлечённость')}
      </div>
      <div class="lst">
        <div class="row"><div class="row-body"><div class="row-name">Средние просмотры поста</div></div><div class="row-right">${num(c.views_avg||0)}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Оценка цены поста</div><div class="row-val">просмотры × средний CPM ниши ÷ 1000 — для сравнения каналов, не прайс</div></div><div class="row-right">${adiRub(c.ad_price_rub)}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Реклама</div><div class="row-val">доля среди последних ${num(c.posts_scanned||0)} постов</div></div><div class="row-right">${String(c.ads_per_week||0).replace('.', ',')} в неделю · ${adiPct(c.ad_share, 0)}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Повторные закупки</div><div class="row-val">рекламодатель вернулся второй раз — значит, канал принёс ему результат</div></div><div class="row-right">${(c.advertisers||[]).length ? num(c.repeat_advertisers||0) + ' из ' + num((c.advertisers||[]).length) + ' · ' + adiPct(c.repeat_share, 0) : '—'}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Формат рекламы</div><div class="row-val">${c.ads_deleted ? 'удалено каналом: ' + num(c.ads_deleted) + (c.ad_life_median_h != null ? ', живёт ~' + String(c.ad_life_median_h).replace('.', ',') + ' ч' : '') : 'удалённой рекламы не замечено'}</div></div><div class="row-right">${esc(c.ad_format || '—')}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Ниши</div></div><div class="row-right" style="max-width:60%;text-align:right">${esc((c.niches||[]).join(', ') || 'не определены')}</div></div>
        <div class="row"><div class="row-body"><div class="row-name">Обновлено</div></div><div class="row-right">${c.last_scanned ? adiAgo(c.last_scanned) : '—'}</div></div>
        <label class="row" style="cursor:pointer"><div class="row-body"><div class="row-name">Обновлять раз в сутки</div><div class="row-val">Аккаунт только читает последние посты</div></div><div class="row-right"><input type="checkbox" ${c.auto_rescan ? 'checked' : ''} onchange="adChannelAuto('${escJs(c.username)}', this.checked)"></div></label>
      </div>
      ${fraud}
      <div style="display:flex;gap:8px;padding:8px 16px">
        <button class="btn btn-p" style="flex:1 1 auto" onclick="adChannelRescan('${escJs(c.username)}')">🔄 Обновить сейчас</button>
        <button class="btn btn-s" style="flex:1 1 auto" onclick="openTgUser('${escJs(c.username)}')">Открыть в Telegram</button>
      </div>
      <div class="sec">Рекламодатели в канале</div>
      <div class="lst">${advs || empty('🏢', 'Рекламодателей не найдено', 'В рекламе этого канала нет ссылок, по которым можно назвать рекламодателя')}</div>
      <div class="sec" style="margin-top:8px">Рекламные посты</div>
      ${ads || empty('📰', 'Рекламы не найдено', 'Среди последних постов рекламы нет — это плюс для размещения: аудитория не перегружена')}
      <div style="padding:16px"><button class="btn btn-d" style="width:100%" onclick="adChannelDelete('${escJs(c.username)}')">Убрать с разведки</button></div>
    `);
  } catch (e) {
    txt('adChanBody', errHtml(errRu(e), `openAdChannel('${escJs(username)}')`));
  }
}

async function adChannelRescan(username) {
  try {
    const r = await api('/api/miniapp/ad_intel/channel/' + encodeURIComponent(username) + '/rescan', {method:'POST', body:'{}'});
    toast('🔄 Обновление запущено');
    if (r.op_id) pollOpResult(r.op_id, 'Разведка рекламы');
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

async function adChannelAuto(username, on) {
  try {
    await api('/api/miniapp/ad_intel/channel/' + encodeURIComponent(username) + '/auto', {method:'POST', body:JSON.stringify({on: !!on})});
    toast(on ? '✅ Канал будет обновляться раз в сутки' : 'Автообновление выключено');
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

async function adChannelDelete(username) {
  if (!await askConfirm(`Убрать @${username} с разведки? Его рекламные посты удалятся, счётчики рекламодателей пересчитаются.`)) return;
  try {
    await api('/api/miniapp/ad_intel/channel/' + encodeURIComponent(username), {method:'DELETE'});
    toast('Канал убран с разведки');
    back();
    openAdIntel();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
}

// ── Карточка рекламодателя ───────────────────────────────────────────────

async function openAdAdvertiser(username) {
  push('s-adadv');
  txt('adAdvTitle', '🏢 ' + esc(oneOf(username, 'Рекламодатель')));
  txt('adAdvBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const a = await api('/api/miniapp/ad_intel/advertiser/' + encodeURIComponent(username));
    // Запасной ник — тот, по которому экран открыли (находка соседней ветки);
    // форму подписи даёт общая дверь, поэтому пустой ответ не превращается в
    // «🏢 @undefined».
    txt('adAdvTitle', '🏢 ' + esc(adiWho(a.kind, oneOf(a.username, username), 'Рекламодатель без ника')));
    const kpi = (v, l) => `<div class="kpi-card"><div class="kpi-val">${v}</div><div class="kpi-lbl">${l}</div></div>`;
    const chans = (a.channels_list || []).map(c => `
      <div class="row${adiTapAttrs(c.username, `openAdChannel('${escJs(c.username)}')`)}>
        <div class="row-ico" style="background:var(--bg-yellow-16)">📺</div>
        <div class="row-body"><div class="row-name">${esc(adiChanName(c))}</div>
          <div class="row-val">${num(c.posts)} ${plural(c.posts,'пост','поста','постов')} · ${num(c.views)} просмотров · ${num(c.subscribers)} подписчиков${c.ad_price_rub ? ' · пост ' + adiRub(c.ad_price_rub) : ''}</div></div>
        <div class="row-right" style="display:flex;align-items:center;gap:5px"><span style="color:var(--hint);font-size:var(--fs-md)">${adiAgo(c.last_seen)}</span><span class="chev">›</span></div>
      </div>`).join('');
    const openHref = a.kind === 'site' ? `adiOpenSite('${escJs(a.username)}')`
                   : `openTgUser('${escJs(a.username)}')`;
    const track = a.can_track
      ? (a.tracked
          ? `<button class="btn btn-s" style="flex:1 1 auto" onclick="openAdChannel('${escJs(a.username)}')">📡 Уже на разведке</button>`
          : `<button class="btn btn-p" style="flex:1 1 auto" onclick="openAdIntelModal('@${escJs(a.username)}')">📡 Поставить на разведку</button>`)
      : '';
    txt('adAdvBody', `
      <div class="kpi-row" style="padding:8px 16px 10px">
        ${kpi(num(a.placements||0), 'Размещений')}
        ${kpi(num(a.channels||0), 'Каналов')}
        ${kpi(num(a.views||0), 'Просмотров')}
      </div>
      <div class="field-note" style="padding:0 16px 8px">${esc(a.kind_label || 'Рекламодатель')}${a.niche ? ' · ниша: ' + esc(a.niche) : ''} · впервые замечен ${adiAgo(a.first_seen)}, последний раз ${adiAgo(a.last_seen)}</div>
      <div style="display:flex;gap:8px;padding:0 16px 8px">
        ${track}
        <button class="btn btn-s" style="flex:1 1 auto" onclick="${openHref}">Открыть</button>
      </div>
      <div class="sec">Где размещался</div>
      <div class="lst">${chans || empty('📺', 'Каналов нет', '')}</div>
      <div class="sec" style="margin-top:8px">Его рекламные посты</div>
      ${(a.ads || []).map(x => adIntelAdRow(x, true)).join('') || empty('📰', 'Постов нет', '')}
    `);
  } catch (e) {
    txt('adAdvBody', errHtml(errRu(e), `openAdAdvertiser('${escJs(username)}')`));
  }
}

// ── Рынок рекламы по нише ──────────────────────────────────────────────────
//
// `ad_intelligence.get_market_report` отвечает на вопрос, с которого
// начинается закупка: сколько в этой нише стоит размещение в среднем, какие
// каналы в ней лучшие и кто в ней вообще покупает рекламу за месяц. Дверь к
// отчёту была ОДНА, в боте. Экран разведки показывал СПИСКИ — каналы,
// рекламодатели, объявления, — то есть строки по одной, и ни одной цифры по
// нише: «дорого или нормально» владелец без отчёта сказать не мог.
//
// Считает отчёт ДВИЖОК: средняя цена и топ по нише — его запросы, и второй
// их источник расходился бы с ботом на первом изменении формулы.
function adIntelMarketNiche(n) {
  _adi.marketNiche = (_adi.marketNiche === n) ? '' : n;
  adIntelMarketLoad();
}

function adIntelMarketAllNiches() {
  // Просим все ниши разом: их число — десятки, а не тысячи, и второй экран
  // под список чипов был бы дороже самого списка.
  _adi.marketNicheLimit = 200;
  adIntelMarketLoad();
}

async function adIntelMarketLoad() {
  const el = document.getElementById('adIntelMarket');
  if (!el) return;
  el.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  txt('adIntelFilters', '');
  txt('adIntelMore', '');
  let d;
  try {
    d = await api('/api/miniapp/ad_intel/market?limit='
      + (_adi.marketNicheLimit || 30)
      + (_adi.marketNiche ? '&niche=' + encodeURIComponent(_adi.marketNiche) : ''));
  } catch (e) {
    el.innerHTML = errHtml(errRu(e, 'Отчёт по рынку не загрузился'), 'adIntelMarketLoad()');
    return;
  }
  const niches = listOf(d, 'niches');
  const top = listOf(d, 'top_channels');
  const advs = listOf(d, 'active_advertisers');
  // Ниши — из своих же строк: предложить нишу, которой нет ни в одном
  // канале, значит обещать пустой отчёт.
  // Чипы ниш обрывались на тридцатой МОЛЧА: ниши за потолком на экране не
  // существовало, и отчёт по ней был недостижим — при том, что каналы этой
  // ниши в разведке есть. Потолок остаётся (больше тридцати чипов — стена),
  // но он назван, и остальные ниши догружаются.
  const nichesTotal = Number(d.niches_total != null ? d.niches_total : niches.length);
  const nichesCut = nichesTotal > niches.length
    ? '<div style="font-size:var(--fs-xs);color:var(--hint);padding:0 0 6px">Показано '
      + num(niches.length) + ' ' + plural(niches.length, 'ниша', 'ниши', 'нишей')
      + ' из ' + num(nichesTotal)
      + ' · <span onclick="adIntelMarketAllNiches()" style="color:var(--accent);cursor:pointer">показать все</span></div>'
    : '';
  const chips = '<div class="filter-chips" style="padding:0 0 8px">'
    + adiChip('Все ниши', !_adi.marketNiche, "adIntelMarketNiche('')")
    + niches.map(n => adiChip(n.niche + ' · ' + num(n.channels),
        _adi.marketNiche === n.niche,
        'adIntelMarketNiche(' + JSON.stringify(n.niche) + ')')).join('')
    + '</div>' + nichesCut;
  if (!Number(d.total_channels || 0)) {
    el.innerHTML = chips + empty('📈', 'По этой нише данных нет',
      _adi.marketNiche
        ? 'Ни один просканированный канал не отнесён к этой нише. Снимите фильтр или добавьте каналы.'
        : 'Добавьте каналы в разведку — средняя цена и лучшие площадки считаются по просканированным.',
      { label: '➕ Добавить каналы', fn: 'openAdIntelModal()' });
    return;
  }
  // Средняя цена — главная цифра экрана: ради неё отчёт и открывают.
  let html = chips
    + '<div class="card" style="padding:14px;margin:0 0 8px">'
    + '<div style="font-size:var(--fs-sm);color:var(--hint)">Средняя цена размещения'
    + (_adi.marketNiche ? ' в нише «' + esc(_adi.marketNiche) + '»' : '') + '</div>'
    + '<div style="font-size:24px;font-weight:700;margin-top:2px">' + adiRub(d.avg_price) + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">Каналов: ' + num(d.total_channels)
    + ' · среднее качество ' + num(d.avg_quality) + ' из 100'
    + ' · рекламных постов ' + num(d.total_ad_posts) + '</div></div>';
  if (top.length) {
    html += '<div class="sec" style="padding-left:0">Лучшие площадки</div>'
      + top.map(c => '<div class="li tap" onclick="openAdChannel(\''
        + escJs(c.channel_username || '') + '\')"><div class="li-body">'
        + '<div class="li-name">' + esc(c.channel_title || c.channel_username || '') + '</div>'
        + '<div class="li-sub">' + num(c.subscribers) + ' подписчиков · качество '
        + num(Math.round(Number(c.quality_score) || 0)) + ' · ' + adiRub(c.ad_price_est) + '</div>'
        + '</div><div class="li-right">›</div></div>').join('');
  }
  if (advs.length) {
    html += '<div class="sec" style="padding-left:0">Кто покупает здесь рекламу · 30 дней</div>'
      + '<div style="font-size:var(--fs-sm);color:var(--hint);margin:0 0 6px">Вернувшийся рекламодатель — честный сигнал: он увидел результат и заплатил снова.</div>'
      + advs.map(a => '<div class="li"><div class="li-body">'
        + '<div class="li-name">@' + esc(a.advertiser_username || '') + '</div>'
        + '<div class="li-sub">' + num(a.placements_count) + ' '
        + plural(a.placements_count, 'размещение', 'размещения', 'размещений')
        + (a.niche ? ' · ' + esc(a.niche) : '')
        + (a.last_seen_at ? ' · ' + ago(a.last_seen_at) : '') + '</div></div></div>').join('');
  }
  el.innerHTML = html;
}
