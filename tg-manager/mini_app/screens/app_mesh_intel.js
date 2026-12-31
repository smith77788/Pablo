'use strict';
/* Виртуальный слой, сеть ботов, A/B-эксперименты, здоровье, щит аккаунтов, разведка рекламы, роли сети, входящие, ключи API.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Virtual Layer: модель поведения аудитории ───────────────────
// Тренды слоя (шаг 3): моментум 7 дней, конверсия воронки, лучшие источники.
// Пусто/ошибка аналитики → пустая строка, основная сводка не страдает.
function _vlAnalyticsHtml(an) {
  if (!an) return '';
  let h = '';
  const m = an.momentum;
  if (m && (m.hot_now || m.hot_prev || m.lost_now || m.lost_prev)) {
    const V = { heating: ['🔥','Аудитория разогревается','var(--red)'],
                cooling: ['🧊','Аудитория остывает','var(--hint)'],
                mixed:   ['➖','Без явного тренда','var(--orange)'] }[m.verdict] || ['➖','',''];
    const arrow = x => x === 'up' ? '↑' : x === 'down' ? '↓' : '→';
    const wd = m.window_days || 7;
    h += `<div class="sec">📈 Тренды · ${wd} дн. против прошлых ${wd}</div>`;
    h += `<div class="card" style="border-left:3px solid ${V[2]};margin-bottom:8px">
      <div style="font-weight:600;font-size:var(--fs-base)">${V[0]} ${esc(V[1])}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px;line-height:1.5">
        Дошли до «готов купить»: <b>${num(m.hot_now)}</b> ${arrow(m.hot_dir)} (было ${num(m.hot_prev)})<br>
        Ушли в потерю: <b>${num(m.lost_now)}</b> ${arrow(m.lost_dir)} (было ${num(m.lost_prev)})
      </div></div>`;
  }
  const conv = (an.conversion || []).filter(c => c.reached > 0);
  if (conv.length) {
    h += '<div class="sec">Конверсия воронки · дошли до ступени</div><div class="lst">';
    h += conv.map(c => `<div class="row"><div class="row-body">
      <div class="row-name">${esc(c.label)} · ${num(c.reached)}</div>
      ${c.conv_pct != null ? `<div class="row-val">конверсия с прошлой ступени: ${c.conv_pct}%</div>` : ''}
    </div></div>`).join('') + '</div>';
  }
  const src = an.by_source || [];
  if (src.length) {
    h += '<div class="sec">Лучшие источники · довели до квалификации+</div><div class="lst">';
    h += src.map(s => `<div class="row"><div class="row-body">
      <div class="row-name">${esc(s.label)}</div>
      <div class="row-val">${num(s.count)} чел.</div></div></div>`).join('') + '</div>';
  }
  return h;
}

// Часы → «5 ч», «2,5 дн.»: медиана пути до покупки бывает и часами, и неделями.
function _vlHours(h) {
  if (h == null) return '—';
  if (h < 1) return 'меньше часа';
  if (h < 48) return Math.round(h) + ' ч';
  return (Math.round(h / 24 * 10) / 10).toString().replace('.', ',') + ' дн.';
}

// Вкладка «Аналитика»: период, конверсия, время до покупки, утечки, драйверы.
async function openVLayerAnalytics(days) {
  if (days !== undefined) VL_DAYS = days;
  _vlTab('analytics');
  try {
    const q = VL_DAYS ? ('?days=' + VL_DAYS) : '';
    const an = await api('/api/miniapp/vlayer/analytics' + q);
    const P = [[7,'7 дней'],[30,'30 дней'],[90,'90 дней'],[0,'Всё время']];
    let html = '<div class="filter-chips" style="padding:0 0 8px">' + P.map(([d,l]) =>
      `<div class="chip${(VL_DAYS||0)===d?' on':''}" onclick="openVLayerAnalytics(${d})">${l}</div>`).join('') + '</div>';
    const conv = (an.conversion || []).filter(c => c.reached > 0);
    if (!conv.length && !(an.leaks||[]).length && !(an.drivers||[]).length) {
      html += empty('📭','За этот период движения не было','Выберите период шире или загляните позже — переходы появятся по мере переписки.');
      txt('vlayerBody', html); return;
    }
    // Главные числа одной строкой плиток.
    const tt = an.time_to || {};
    html += `<div class="kpi-row" style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:8px">
      <div class="card" style="text-align:center;padding:10px"><div style="font-size:18px;font-weight:700">${an.overall_pct != null ? an.overall_pct + '%' : '—'}</div><div style="font-size:var(--fs-xs);color:var(--hint)">из «присматривается» купили</div></div>
      <div class="card" style="text-align:center;padding:10px"><div style="font-size:18px;font-weight:700">${_vlHours(tt.ready_hours)}</div><div style="font-size:var(--fs-xs);color:var(--hint)">путь до «готов купить»${tt.ready_n ? ' · ' + num(tt.ready_n) + ' чел.' : ''}</div></div>
      <div class="card" style="text-align:center;padding:10px"><div style="font-size:18px;font-weight:700">${_vlHours(tt.purchased_hours)}</div><div style="font-size:var(--fs-xs);color:var(--hint)">путь до покупки${tt.purchased_n ? ' · ' + num(tt.purchased_n) + ' чел.' : ''}</div></div>
    </div>
    <div style="font-size:var(--fs-xs);color:var(--hint);padding:0 2px 8px;line-height:1.4">Время — медиана: у половины людей путь короче, у половины длиннее. Считается от первого замеченного действия человека.</div>`;
    html += _vlAnalyticsHtml(an);
    // Где теряем людей — главное, что можно исправить.
    const leaks = an.leaks || [];
    if (leaks.length) {
      html += '<div class="sec">🕳 Где теряем людей</div>';
      html += '<div style="padding:0 16px 6px;font-size:var(--fs-sm);color:var(--hint);line-height:1.4">«Ушли» — отказ, отписка, блокировка. «Остыли» — замолчали, и ступень истекла. Остывающих спасает касание раньше срока, ушедших — другой оффер.</div>';
      const lmax = Math.max(...leaks.map(x => x.total), 1);
      html += leaks.map(x => `<div style="padding:7px 16px">
        <div style="display:flex;justify-content:space-between;font-size:var(--fs-md);margin-bottom:3px">
          <span>${x.worst ? '⚠️ ' : ''}С «${esc(x.label)}»</span>
          <span><b>${num(x.total)}</b> <span style="color:var(--hint)">· ушли ${num(x.lost)} · остыли ${num(x.cooled)}</span></span></div>
        <div style="height:6px;background:var(--sep);border-radius:3px;overflow:hidden">
          <div style="height:100%;width:${Math.max(4, Math.round(x.total / lmax * 100))}%;background:${x.worst ? 'var(--red)' : 'var(--orange)'};border-radius:3px"></div></div>
      </div>`).join('');
    }
    // Что двигает людей вверх.
    const dr = an.drivers || [];
    if (dr.length) {
      html += '<div class="sec">⚡ Что двигает людей вверх</div><div class="lst">';
      html += dr.map(x => `<div class="row"><div class="row-body">
        <div class="row-name">${esc(x.label || x.reason)}</div>
        <div class="row-val">${num(x.count)} чел. продвинулись по воронке</div></div></div>`).join('') + '</div>';
      html += `<div style="padding:4px 16px 0;font-size:var(--fs-sm);color:var(--hint)">Действие двигает не туда, куда надо? Поменяйте его ступень во вкладке <a href="#" onclick="openVLayerRules();return false">⚙️ Правила</a>.</div>`;
    }
    html += '<div style="height:16px"></div>';
    txt('vlayerBody', html);
  } catch(e) { txt('vlayerBody', errHtml(errRu(e), 'openVLayerAnalytics()')); }
}

async function openVLayerRules() {
  _vlTab('rules');
  try {
    const d = await api('/api/miniapp/vlayer/rules');
    VL_RULES = d;
    txt('vlayerBody', _vlRulesHtml(d));
  } catch(e) { txt('vlayerBody', errHtml(errRu(e), 'openVLayerRules()')); }
}

function _vlRulesHtml(d) {
  // Неполный ответ (старый сервер посреди деплоя, сбой части полей) — честная
  // ошибка с повтором, а не экран из «undefined» и не TypeError.
  if (!d || !d.rules || !d.defaults || !d.limits || !Array.isArray(d.targets) || !Array.isArray(d.hot_at)
      || !d.rules.signal_target || !d.defaults.signal_target || !d.rules.ttl_hours
      || !d.rules.audience || !d.rules.bot || !d.defaults.audience || !d.defaults.bot)
    return errHtml('Правила модели не загрузились целиком', 'openVLayerRules()');
  const r = d.rules, def = d.defaults;
  const opt = (list, cur) => list.map(t => `<option value="${esc(t.value)}"${t.value === cur ? ' selected' : ''}>${esc(t.label)}</option>`).join('');
  let h = `<div style="font-size:var(--fs-sm);color:var(--hint);padding:2px 16px 8px;line-height:1.5">
    Модель ставит человека на ступень по его действиям и снимает со ступени, если он долго молчит.
    Здесь вы решаете, что значит каждое действие для вашего бизнеса. Изменения действуют на
    <b>новые</b> действия и на ближайший пересчёт остывания.</div>`;
  const ch = d.changed || [];
  h += ch.length
    ? `<div class="card" style="margin-bottom:8px;border-left:3px solid var(--accent,#7c3aed)"><div style="font-weight:600;font-size:var(--fs-md)">Изменено относительно стандарта</div><div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px;line-height:1.5">${ch.map(esc).join('<br>')}</div></div>`
    : `<div class="card" style="margin-bottom:8px"><div style="font-size:var(--fs-md)">✅ Работают стандартные правила</div></div>`;
  // 1. Действие → ступень.
  h += '<div class="sec">1. Действие человека → ступень</div>';
  h += '<div style="padding:0 16px 6px;font-size:var(--fs-sm);color:var(--hint);line-height:1.4">Действие поднимает человека до выбранной ступени (вниз не опускает). «Потерян» — сразу в потерянные. «Не учитывать» — действие игнорируется.</div><div class="lst">';
  h += (d.signals || []).map(sg => {
    const cur = r.signal_target[sg.key], dv = def.signal_target[sg.key];
    return `<div class="row"><div class="row-body"><div class="row-name">${esc(sg.label)}</div>
      ${cur !== dv ? `<div class="row-val">стандарт: ${esc((d.targets.find(t => t.value === dv) || {}).label || dv)}</div>` : ''}</div>
      <select class="vl-in" data-vlsig="${esc(sg.key)}" style="flex:0 0 auto;max-width:48%">${opt(d.targets, cur)}</select></div>`;
  }).join('');
  h += (d.locked || []).map(sg => `<div class="row" style="opacity:.6"><div class="row-body"><div class="row-name">${esc(sg.label)}</div><div class="row-val">всегда → ${esc(sg.target_label)}: оплата — факт, а не догадка</div></div></div>`).join('');
  h += '</div>';
  // 2. Срок жизни ступени.
  h += '<div class="sec">2. Сколько живёт ступень без новых действий</div>';
  h += `<div style="padding:0 16px 6px;font-size:var(--fs-sm);color:var(--hint);line-height:1.4">Если человек молчит дольше — он съезжает на ступень ниже. Дорогой товар думают неделями — ставьте больше; быстрые покупки — меньше. От ${d.limits.ttl_min} до ${d.limits.ttl_max} ч.</div><div class="lst">`;
  h += (d.ttl_rungs || []).map(t => `<div class="row"><div class="row-body"><div class="row-name">${esc(t.label)}</div>
      <div class="row-val">стандарт: ${num(def.ttl_hours[t.value])} ч</div></div>
      <input class="vl-in" type="number" inputmode="numeric" min="${d.limits.ttl_min}" max="${d.limits.ttl_max}" data-vlttl="${esc(t.value)}" value="${r.ttl_hours[t.value]}" style="flex:0 0 90px;width:90px"> <span style="font-size:var(--fs-sm);color:var(--hint);margin-left:4px">ч</span></div>`).join('');
  h += '</div>';
  // 3. Пороги горячего.
  const thr = (key, title, hint) => {
    const c = r[key], dc = def[key];
    return `<div class="sec">${title}</div>
      <div style="padding:0 16px 6px;font-size:var(--fs-sm);color:var(--hint);line-height:1.4">${hint} Стандарт: от «${esc((d.hot_at.find(x => x.value === dc.hot_at) || {}).label || '')}», ${dc.min_count} чел. и ${Math.round(dc.min_share * 100)}%.</div>
      <div class="lst">
      <div class="row"><div class="row-body"><div class="row-name">Горячим считать человека от ступени</div></div>
        <select class="vl-in" data-vlcas="${key}:hot_at" style="flex:0 0 auto;max-width:48%">${opt(d.hot_at, c.hot_at)}</select></div>
      <div class="row"><div class="row-body"><div class="row-name">Минимум горячих, чел.</div></div>
        <input class="vl-in" type="number" inputmode="numeric" min="1" data-vlcas="${key}:min_count" value="${c.min_count}" style="flex:0 0 90px;width:90px"></div>
      <div class="row"><div class="row-body"><div class="row-name">И не меньше доли, %</div></div>
        <input class="vl-in" type="number" inputmode="numeric" min="1" max="100" data-vlcas="${key}:min_share" value="${Math.round(c.min_share * 100)}" style="flex:0 0 90px;width:90px"></div>
      </div>`;
  };
  h += thr('audience', '3. Когда аудитория «горячая»', 'Нужны оба условия: и число, и доля. Тёплой считается половина порога.');
  h += thr('bot', '4. Когда бот «горячий»', 'То же, но по людям одного бота — порог ниже, аудитория у бота меньше.');
  h += `<div class="sec">5. Список «вот-вот остынут»</div><div class="lst">
    <div class="row"><div class="row-body"><div class="row-name">Показывать тех, кто остынет в ближайшие</div><div class="row-val">стандарт: ${def.cooling_window_hours} ч</div></div>
    <input class="vl-in" type="number" inputmode="numeric" min="1" max="168" id="vlCoolWin" value="${r.cooling_window_hours}" style="flex:0 0 90px;width:90px"> <span style="font-size:var(--fs-sm);color:var(--hint);margin-left:4px">ч</span></div></div>`;
  h += `<div style="padding:12px 0 4px"><button class="btn btn-p" data-main style="width:100%" onclick="vlRulesSave()">💾 Сохранить правила</button></div>
    <div style="padding:4px 16px"><button class="btn btn-s" style="width:100%" onclick="vlRulesReset()">↺ Вернуть стандартные</button></div>
    <div style="height:16px"></div>`;
  return h;
}

async function vlRulesSave() {
  if (!VL_RULES) return;
  const rules = JSON.parse(JSON.stringify(VL_RULES.rules));
  document.querySelectorAll('#vlayerBody [data-vlsig]').forEach(el => { rules.signal_target[el.dataset.vlsig] = el.value; });
  document.querySelectorAll('#vlayerBody [data-vlttl]').forEach(el => { rules.ttl_hours[el.dataset.vlttl] = parseInt(el.value, 10); });
  document.querySelectorAll('#vlayerBody [data-vlcas]').forEach(el => {
    const [k, f] = el.dataset.vlcas.split(':');
    rules[k][f] = f === 'hot_at' ? el.value : f === 'min_share' ? (parseFloat(el.value) || 0) / 100 : parseInt(el.value, 10);
  });
  const cw = document.getElementById('vlCoolWin');
  if (cw) rules.cooling_window_hours = parseInt(cw.value, 10);
  try {
    const d = await api('/api/miniapp/vlayer/rules', {method:'POST', body: JSON.stringify({rules})});
    VL_RULES = d;
    txt('vlayerBody', _vlRulesHtml(d));
    toast('✅ Правила сохранены');
  } catch(e) { toast('⚠️ ' + errRu(e)); }
}

async function vlRulesReset() {
  if (!await askConfirm('Вернуть стандартные правила модели? Ваши настройки будут сброшены.')) return;
  try {
    const d = await api('/api/miniapp/vlayer/rules/reset', {method:'POST', body:'{}'});
    VL_RULES = d;
    txt('vlayerBody', _vlRulesHtml(d));
    toast('↺ Стандартные правила');
  } catch(e) { toast('⚠️ ' + errRu(e)); }
}

// Ручной перевод на ступень: слой видит только то, что прошло через систему,
// а отказ по телефону или ошибочный «Потерян» исправить было нечем.
async function vlSetStage(entityId, value, label) {
  try {
    await api('/api/miniapp/vlayer/entity/' + 'user/' + encodeURIComponent(entityId) + '/stage',
      {method:'POST', body: JSON.stringify({value})});
    toast('✅ Теперь: ' + label);
  } catch(e) { toast('⚠️ ' + errRu(e)); return; }
  openVLayerEntity('user', entityId);
}

// Список людей на одной ступени воронки: число на экране обязано открываться
// срезом тех самых людей (принцип проекта), а не оставаться числом.
async function openVLayerSegment(value) {
  document.querySelectorAll('#vlTabs .chip').forEach(c => c.classList.toggle('on', c.dataset.t === 'overview'));
  txt('vlayerBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/vlayer/segment/' + encodeURIComponent(value));
    const people = d.people || [];
    let html = `<div class="row" onclick="openVLayer()" style="cursor:pointer">
      <div class="row-body"><div class="row-name">← К сводке модели</div></div></div>`;
    const total = (d.total != null) ? d.total : people.length;
    const shown = (total > people.length)
      ? `показано ${num(people.length)} из ${num(total)}`
      : `${num(total)} чел.`;
    html += `<div class="sec">${esc(d.label || value)} · ${shown}</div>`;
    if (!people.length) {
      html += empty('🤷','Пусто','На этой ступени сейчас никого нет');
    } else {
      html += '<div class="lst">' + people.map(p => {
        const who = p.name || _vlWho({entity_type: p.entity_type, entity_id: p.entity_id});
        const decay = _vlDecayText(p);
        return `<div class="row" onclick="openVLayerEntity('${escJs(String(p.entity_type||'user'))}','${escJs(p.entity_id)}')" style="cursor:pointer">
          <div class="row-body"><div class="row-name">${esc(who)}</div>
            <div class="row-val">уверенность ${Math.round((p.confidence||0)*100)}%${decay ? ' · ' + esc(decay) : ''} · история →</div></div>
        </div>`;
      }).join('') + '</div>';
    }
    html += '<div style="height:16px"></div>';
    txt('vlayerBody', html);
  } catch(e) { txt('vlayerBody', errHtml(errRu(e), "openVLayerSegment('" + value + "')")); }
}

// История переходов одной сущности: текущее значение не отвечает на вопрос
// «как он сюда пришёл», а третий заход по кругу и первый подъём дожимают
// по-разному.
async function openVLayerEntity(entityType, entityId) {
  document.querySelectorAll('#vlTabs .chip').forEach(c => c.classList.toggle('on', c.dataset.t === 'overview'));
  txt('vlayerBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/vlayer/entity/' + encodeURIComponent(entityType)
      + '/' + encodeURIComponent(entityId));
    const who = d.name || _vlWho({entity_type: entityType, entity_id: entityId});
    const cur = d.current || {};
    let html = `<div class="row" onclick="openVLayer()" style="cursor:pointer">
      <div class="row-body"><div class="row-name">← К сводке модели</div></div></div>`;
    const g = cur.guide || {};
    const decay = _vlDecayText(cur);
    html += `<div class="card" style="margin:8px 0">
      <div style="font-weight:600;font-size:var(--fs-lg)">${esc(who)}</div>
      <div style="font-size:var(--fs-md);color:var(--hint);margin-top:3px">
        ${cur.label ? esc(cur.label) : 'Состояние не записано'}${cur.confidence != null ? ' · уверенность ' + Math.round(cur.confidence * 100) + '%' : ''}</div>
      ${g.meaning ? `<div style="font-size:var(--fs-sm);margin-top:6px;line-height:1.4">${esc(g.meaning)}</div>` : ''}
      ${decay ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">⏳ ${esc(decay)}</div>` : ''}
      ${d.pattern_label ? `<div style="font-size:var(--fs-md);margin-top:6px">${esc(d.pattern_label)}</div>` : ''}
      ${g.action ? `<div style="font-size:var(--fs-sm);margin-top:6px;color:var(--accent,#7c3aed)"><b>Что делать:</b> ${esc(g.action)}</div>` : ''}
    </div>`;
    // История отвечает «как пришёл», но действовать по ней было нечем:
    // человек виден, а открыть его карточку и написать неоткуда.
    if (entityType === 'user') {
      html += `<button class="btn btn-p" style="width:100%;margin-bottom:10px"
        onclick="openContactDetail('${escJs(entityId)}')">👤 Открыть карточку контакта</button>`;
      // Оплата часто проходит мимо системы — отметить покупку должно быть можно
      // прямо здесь, иначе модель так и будет считать покупателя «по кругу».
      if (cur.value !== 'purchased') {
        html += `<button class="btn btn-s" style="width:100%;margin-bottom:10px"
          onclick="vlMarkPurchased('${escJs(entityId)}', false)">✅ Отметить: купил</button>`;
      }
      const ST = [['new','Новый'],['curious','Присматривается'],['interested','Интерес'],
                  ['qualified','Квалифицирован'],['ready','Готов купить'],['purchased','Купил'],['lost','Потерян']];
      html += '<div class="sec">Перевести на ступень вручную</div>';
      html += '<div style="padding:0 16px 4px;font-size:var(--fs-sm);color:var(--hint);line-height:1.4">Если вы знаете больше модели — например, человек отказался по телефону. Переход попадёт в историю.</div>';
      html += '<div class="filter-chips">' + ST.map(([v, l]) => v === cur.value
        ? `<div class="chip on">${l}</div>`
        : `<div class="chip" onclick="vlSetStage('${escJs(entityId)}','${v}','${l}')">${l}</div>`).join('') + '</div>';
    }
    const tr = d.transitions || [];
    html += '<div class="sec">История переходов</div>';
    if (!tr.length) {
      html += '<div style="padding:10px;color:var(--hint);font-size:var(--fs-md)">Переходов ещё не было</div>';
    } else {
      html += '<div class="lst">' + tr.slice().reverse().map(t => `<div class="row">
        <div class="row-body">
          <div class="row-name">${t.from_label ? esc(t.from_label) + ' → ' : ''}${esc(t.to_label || '')}</div>
          <div class="row-val">${t.at ? dt(t.at) : ''}${(t.reason_label || t.reason) ? ' · ' + esc(t.reason_label || t.reason) : ''}</div>
        </div></div>`).join('') + '</div>';
    }
    html += '<div style="height:16px"></div>';
    txt('vlayerBody', html);
  } catch(e) {
    txt('vlayerBody', errHtml(errRu(e), "openVLayerEntity('" + entityType + "','" + entityId + "')"));
  }
}

// Отметить покупку: модель снимает «ходит по кругу», CRM ставит «Выиграно».
async function vlMarkPurchased(entityId, backToOverview) {
  try {
    await api('/api/miniapp/vlayer/entity/' + 'user/' + encodeURIComponent(entityId) + '/purchased',
      {method: 'POST', body: '{}'});
    toast('✅ Отмечено: купил');
  } catch(e) {
    toast('⚠️ ' + errRu(e));
    return;
  }
  if (backToOverview) openVLayer(); else openVLayerEntity('user', entityId);
}

// ── Bot Mesh: задачи, которые боты передают друг другу ──────────
function meshDropText(r) {
  if (!r) return '';
  return MESH_DROP[r] || r;
}

async function meshNewTask() {
  let bots;
  try { bots = await meshBots(); }
  catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); return; }
  if (bots.length < 2) {
    toast('❗ Нужно хотя бы два подключённых бота: один запускает, второй принимает');
    return;
  }
  const opt = b => ({value:String(b.bot_id), label:meshBotLabel(b),
                     sub:b.first_name && b.username ? b.first_name : ''});
  const origin = await askChoice('Какой бот запускает цепочку?', bots.map(opt));
  if (origin === null) return;
  const route = [];
  for (let i = 0; i < 8; i++) {
    const rest = bots.filter(b => String(b.bot_id) !== origin || route.length);
    const opts = rest.map(opt);
    if (route.length) opts.unshift({value:'__done', label:'✅ Маршрут готов',
                                    sub:'шагов: '+route.length});
    const pick = await askChoice(
      route.length ? 'Кому передать после шага '+route.length+'?' : 'Кому передать первым?',
      opts);
    if (pick === null) return;
    if (pick === '__done') break;
    route.push(Number(pick));
  }
  if (!route.length) return;
  const text = ((await askPrompt('Что передать по цепочке?',
    {placeholder:'текст задачи — увидят боты маршрута', multiline:true})) || '').trim();
  const names = route.map(id => {
    const b = bots.find(x => Number(x.bot_id) === id);
    return b ? meshBotLabel(b) : ('бот #'+id);
  });
  const ok = await askConfirm('Запустить цепочку?\n\n' + names.join(' → ')
    + '\n\nПередача между ботами работает, только если режим общения с ботами включён у каждого из них в @BotFather.');
  if (!ok) return;
  try {
    const r = await api('/api/miniapp/mesh/task', {method:'POST', body:JSON.stringify({
      origin_bot: Number(origin), route: route.map(b => ({bot:b})), text })});
    if (r.sent === false) { toast('⚠️ '+(r.error||'Telegram не принял передачу')); }
    else { toast('✅ Цепочка запущена'); }
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  openBotMesh();
}

async function meshStopTask() {
  if (!_MESH_TASK_ID) return;
  const ok = await askConfirm('Прервать цепочку?\n\nЗадача будет помечена брошенной. Уже сделанные передачи не отменятся.');
  if (!ok) return;
  try {
    await api('/api/miniapp/mesh/task/'+encodeURIComponent(_MESH_TASK_ID)+'/drop',
              {method:'POST'});
    toast('✅ Цепочка прервана');
    openBotMeshTask(_MESH_TASK_ID, true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openNotaryMore() { NOTARY_OFFSET = (NOTARY_WATCHES||[]).length; await openNotary(true); }

async function openNotary(keep) {
  if (!keep) { NOTARY_WATCHES = []; NOTARY_OFFSET = 0; push('s-notary'); }
  if (!keep) txt('notaryList', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/notary?limit=100&offset='+NOTARY_OFFSET);
    const _page = listOf(d,'watches');
    NOTARY_WATCHES = NOTARY_OFFSET ? (NOTARY_WATCHES||[]).concat(_page) : _page;
    const notaryTotal = totalOf(d, NOTARY_WATCHES);
    const el = document.getElementById('m-notary-val');
    // Плитка называет ВСЁ число наблюдений, а не длину показанной страницы.
    if (el) el.textContent = notaryTotal ? notaryTotal + ' под наблюдением' : '';
    if (!NOTARY_WATCHES.length) {
      txt('notaryList', empty('⚖️','Нет заверений',
        'Поставьте купленное размещение под наблюдение — получите протокол с хронологией',
        {label:'⚖️ Заверить размещение', fn:'openNotaryNew()'}));
      return;
    }
    txt('notaryList', NOTARY_WATCHES.map(w=>`
      <div class="li tap" onclick="openNotaryCert(${w.id})">
        <div class="ava ava-purple">⚖️</div>
        <div class="li-body">
          <div class="li-name">${esc(w.channel_title || (w.channel_ref ? '@'+w.channel_ref : 'Канал не указан'))}</div>
          <div class="li-sub">${esc(w.verdict_label||'')} · проверок ${num(w.checks_done||0)}${w.signed?' · 🔏 подписан':''}</div>
        </div>
        <span class="chev">›</span>
      </div>`).join('') + moreBtn(NOTARY_WATCHES.length, notaryTotal, 'openNotaryMore()'));
  } catch(e) { txt('notaryList', errHtml(errRu(e),'openNotary()')); }
}

function openNotaryNew() {
  push('s-notarynew');
  ['ntChannel','ntMsg','ntAdv'].forEach(id=>{ const el=document.getElementById(id); if(el) el.value=''; });
  const h = document.getElementById('ntHours'); if (h) h.value = '24';
}

async function submitNotary() {
  const channel = (document.getElementById('ntChannel').value||'').trim();
  if (!channel) { toast('❗ Укажите канал'); return; }
  const body = {
    channel,
    msg_id: (document.getElementById('ntMsg').value||'').trim() || null,
    hours: Number((document.getElementById('ntHours').value||'24').replace(',','.')) || 24,
    advertiser: (document.getElementById('ntAdv').value||'').trim() || null,
  };
  try {
    await api('/api/miniapp/notary', {method:'POST', body: JSON.stringify(body)});
    toast('⚖️ Под наблюдением');
    back(); openNotary();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function openNotaryCert(id) {
  push('s-notarycert');
  txt('notaryCert', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/notary/'+id);
    const f = d.facts || {}, w = d.watch || {};
    // Что ОБЕЩАЛИ и когда пост пропал — главные факты спора с каналом, и
    // именно их на экране не было: сервер отдавал и окно размещения, и
    // absent_since, а протокол показывал только «последний раз на месте».
    const _dt = v => v ? dt(v) : '—';
    const pf = _dt(w.promised_from), pu = _dt(w.promised_until);
    const promisedNote = f.absent_since
      ? ('🔴 пропал ' + _dt(f.absent_since))
      : (f.held_min_h != null
          ? 'Пост не пропадал ни в одной проверке'
          : 'Проверок пока не было');
    // Подпись показываем только подтверждённую: «подписано, но не сходится» —
    // хуже, чем без подписи вовсе.
    const sigRow = d.signed
      ? (d.signature_valid
          ? '<div class="row"><div class="row-body"><div class="row-name">Подпись</div><div class="row-val" style="color:var(--green)">🔏 подтверждена</div></div></div>'
          : '<div class="row"><div class="row-body"><div class="row-name">Подпись</div><div class="row-val" style="color:var(--red)">⚠️ не сходится — протокол изменён</div></div></div>')
      : '';
    const burst = d.burst
      ? `<div class="card" style="border-left:3px solid var(--orange);margin:8px 0">
           <div style="font-weight:600;font-size:var(--fs-md)">⚠️ Подозрение на накрутку просмотров</div>
           <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px;line-height:1.4">
             +${num(d.burst.gained)} просмотров за один интервал — ${d.burst.factor}× обычного темпа.
             Это сигнал, а не доказательство.</div>
         </div>` : '';
    txt('notaryCert', `
      <div style="padding:10px 2px 4px">
        <div style="font-size:16px;font-weight:700">${esc(d.verdict_label||'')}</div>
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px;line-height:1.45">${esc(d.verdict_hint||'')}</div>
      </div>
      ${burst}
      <div class="lst">
        ${w.channel_ref ? `<div class="row"><div class="row-body"><div class="row-name">Канал</div><div class="row-val">${esc(w.channel_title || w.channel_ref)}${w.advertiser ? ' · рекламодатель: ' + esc(w.advertiser) : ''}</div></div></div>` : ''}
        <div class="row"><div class="row-body"><div class="row-name">Обещанное размещение</div><div class="row-val">${pf} → ${pu}</div>
          <div class="row-val" style="color:var(--hint)">${promisedNote}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Впервые зафиксирован</div><div class="row-val">${f.first_seen_at?dt(f.first_seen_at):'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Последний раз на месте</div><div class="row-val">${f.last_seen_at?dt(f.last_seen_at):'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Подтверждённое удержание</div><div class="row-val">${f.held_min_h!=null?('не менее '+Number(f.held_min_h).toFixed(1).replace('.',',')+' ч'):'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Просмотры</div><div class="row-val">${f.views_first!=null?(num(f.views_first)+' → '+num(f.views_last)):'—'}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Наблюдений</div><div class="row-val">${num(f.n_total||0)} · покрытие ${Math.round((f.coverage||0)*100)}%</div>
          <div class="row-val" style="color:var(--hint)">на месте ${num(f.n_present||0)} · отсутствует ${num(f.n_absent||0)} · не удалось проверить ${num(f.n_unknown||0)}</div></div></div>
        ${sigRow}
      </div>
      <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap">
        <button class="btn btn-s" style="flex:1 1 auto;min-width:120px" onclick="notaryCheckNow(${id})">🔄 Проверить сейчас</button>
        <button class="btn btn-s" style="flex:1 1 auto;min-width:120px" onclick="copyNotaryCert()">📄 Скопировать протокол</button>
        <button class="btn btn-d" style="flex:1 1 auto;min-width:120px" onclick="notaryCancel(${id})">⏹ Снять с наблюдения</button>
      </div>
      <div class="sec">Журнал наблюдений</div>
      <div class="lst">${(d.journal||[]).slice(0,50).map(o=>{
        const ico = o.state==='present'?'🟢':o.state==='absent'?'🔴':'⚪';
        const lbl = o.state==='present'?'на месте':o.state==='absent'?'отсутствует':'не удалось';
        return `<div class="row"><div class="row-body">
          <div class="row-name">${ico} ${lbl}${o.views!=null?(' · '+num(o.views)):''}</div>
          <div class="row-val">${o.observed_at?dt(o.observed_at):''}${o.detail?(' · '+esc(String(o.detail).substring(0,60))):''}</div>
        </div></div>`;
      }).join('') || '<div style="padding:10px;color:var(--hint);font-size:var(--fs-md)">Наблюдений пока нет</div>'}</div>
      <div style="height:16px"></div>`);
    NOTARY_CERT_TEXT = d.certificate || '';
  } catch(e) { txt('notaryCert', errHtml(errRu(e), retryCall('openNotaryCert', id))); }
}

function copyNotaryCert() { copyText(NOTARY_CERT_TEXT || ''); }

async function notaryCheckNow(id) {
  toast('🔄 Смотрю…');
  try {
    const r = await api('/api/miniapp/notary/'+id+'/check', {method:'POST'});
    const lbl = {present:'🟢 пост на месте', absent:'🔴 поста нет', unknown:'⚪ посмотреть не удалось'}[r.state] || r.state;
    toast(lbl);
    openNotaryCert(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function notaryCancel(id) {
  if (!await askConfirm('Снять размещение с наблюдения? Журнал и протокол останутся.')) return;
  try {
    await api('/api/miniapp/notary/'+id, {method:'DELETE'});
    toast('⏹ Снято с наблюдения');
    back(); openNotary();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function openFoldersMore() { FOLDERS_OFFSET = FOLDERS_ROWS.length; await openFolders(true); }

async function openFolders(keep) {
  if (!keep) { FOLDERS_ROWS = []; FOLDERS_OFFSET = 0; push('s-folders'); }
  if (!keep) txt('foldersList','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/chatlist_folders?limit=100&offset='+FOLDERS_OFFSET);
    const _page = listOf(d,'folders');
    FOLDERS_ROWS = FOLDERS_OFFSET ? FOLDERS_ROWS.concat(_page) : _page;
    const fs = FOLDERS_ROWS;
    const foldersTotal = totalOf(d, fs);
    if (!fs.length) { txt('foldersList', empty('📁','Пока нет папок','Соберите подборку своих каналов и раздайте одну ссылку', {label:'📁 Собрать папку', fn:'openFolderCompose()'})); return; }
    txt('foldersList', fs.map(f=>{
      const st = f.status;
      const color = st==='ready'?'var(--green)':st==='failed'?'var(--red,#ef4444)':'var(--hint)';
      const line = st==='ready' ? (f.invite_link||'ссылка готова')
                 : st==='failed' ? (f.error||'ошибка') : 'создаётся…';
      return `<div class="row" style="border-left:3px solid ${color}">
        <div class="row-ico" style="background:var(--bg2)">📁</div>
        <div class="row-body" ${st==='ready'?`onclick="copyText('${escJs(f.invite_link||'')}')" style="cursor:pointer"`:''}>
          <div class="row-name">${esc(f.title)} · ${f.chat_count||0} ${plural(f.chat_count||0,'чат','чата','чатов')}${f.join_count?' · добавили '+f.join_count:''}</div>
          <div class="row-val" style="word-break:break-all">${esc(String(line).substring(0,90))}</div>
        </div>
        <div class="row-right" style="display:flex;gap:4px">
          ${st==='ready'&&f.invite_link?`<button class="icon-btn sm" onclick="shareFolder(${f.id})" aria-label="Поделиться" title="Поделиться ссылкой">📤</button>`:''}
          <button class="icon-btn sm" onclick="recomposeFolder(${f.id})" aria-label="Собрать заново" title="${st==='failed'?'Повторить':'Собрать заново с правкой состава'}">${st==='failed'?'🔁':'📋'}</button>
          <button class="icon-btn sm danger" onclick="deleteFolder(${f.id}, this)" aria-label="Удалить" title="Удалить">🗑</button>
        </div>
      </div>`;
    }).join('') + moreBtn(fs.length, foldersTotal, 'openFoldersMore()'));
  } catch(e) { txt('foldersList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openFolders', keep)})); }
}

async function deleteFolder(id, _el){
  if(!await confirmDelete('Удалить папку из списка', _el, 'Сама папка в Telegram останется.')) return;
  try{ await api('/api/miniapp/chatlist_folders/'+id,{method:'DELETE'}); toast('🗑 Удалено'); openFolders(); }
  catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Ссылка папки — в окно «Поделиться» Telegram.
function shareFolder(id){
  const f=(FOLDERS_ROWS||[]).find(x=>x.id===id); if(!f||!f.invite_link) return;
  const u='https://t.me/share/url?url='+encodeURIComponent(f.invite_link)+'&text='+encodeURIComponent(f.title||'');
  try { tg.openTelegramLink(u); } catch(_) { copyText(f.invite_link); }
}

// Папку в Telegram после экспорта не перестроить, поэтому правка состава —
// новая папка с тем же набором, отмеченным заранее (и повтор неудавшейся).
function recomposeFolder(id){
  const f=(FOLDERS_ROWS||[]).find(x=>x.id===id); if(!f) return;
  openFolderCompose({title:f.title, ids:f.chat_ids||[]});
}

async function openFolderCompose(preset){
  push('s-foldercompose');
  preset = (preset && preset.ids) ? preset : null;
  FC_SEL = new Set(preset ? preset.ids.map(Number) : []);
  document.getElementById('fcTitle').value = preset ? (preset.title||'') : '';
  document.getElementById('fdErr').textContent='';
  txt('fcChannels','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    // Свои каналы берём из уже существующего списка каналов владельца.
    const d = await api('/api/miniapp/channels');
    const chans = (d.channels||[]).filter(c=>c.channel_id||c.chat_id);
    if (!chans.length) { txt('fcChannels', empty('📢','Нет своих каналов','Сначала импортируйте свои каналы')); return; }
    txt('fcChannels', chans.map(c=>{
      const cid = c.channel_id||c.chat_id;
      return `<label class="row" style="cursor:pointer">
        <div class="row-body"><div class="row-name">${esc(c.title||('#'+cid))}</div>
          ${c.username?`<div class="row-val">@${esc(c.username)}</div>`:''}</div>
        <div class="row-right"><input type="checkbox" value="${cid}" ${FC_SEL.has(Number(cid))?'checked':''} onchange="fcToggle(${cid},this.checked)"></div>
      </label>`;
    }).join(''));
  } catch(e){ txt('fcChannels', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openFolderCompose')})); }
}

function fcToggle(cid, on){ if(on) FC_SEL.add(cid); else FC_SEL.delete(cid); }

async function submitFolder(){
  const title=document.getElementById('fcTitle').value.trim();
  const err=document.getElementById('fdErr'); err.textContent='';
  const ids=[...FC_SEL];
  if(!ids.length){ err.textContent='Отметьте хотя бы один канал'; return; }
  const btn=document.getElementById('fdBtn'); btn.disabled=true; btn.textContent='Создаю…';
  try{
    const r=await api('/api/miniapp/chatlist_folders',{method:'POST',body:JSON.stringify({title, chat_ids:ids})});
    toast(`📁 Папка из ${r.chat_count} ${plural(r.chat_count,'чат','чата','чатов')} создаётся — ссылка появится в списке`);
    if(r.op_id) pollOpResult(r.op_id, 'Общая папка');
    back(); openFolders();
  }catch(e){ err.textContent=errRu(e,'Ошибка'); }
  finally{ btn.disabled=false; btn.textContent='📁 Создать и получить ссылку'; }
}

async function rehabLoadMore() {
  RHB_OFFSET = RHB_ROWS.length;
  await openRehab(true);
}

// Срезы списка живут на самом экране: «Нужен разбор» раньше уводил в список
// аккаунтов со спам-блоком, где вперемешку и те, кого система ещё
// вытаскивает, и замороженные — то есть не туда, куда звал счётчик.
function rehabView(v) {
  RHB_VIEW = v || 'all';
  document.querySelectorAll('#rehabSeg .seg-opt').forEach(o =>
    o.classList.toggle('on', o.dataset.v === RHB_VIEW));
  RHB_ROWS = []; RHB_OFFSET = 0;
  txt('rehabList','<div class="spin-wrap"><div class="spin"></div></div>');
  openRehab(true);
}

function rehabRestLabel(h) {
  h = Number(h)||0;
  if (!h) return 'без отдыха';
  return h % 24 ? `${h} ч` : `${h/24} ${plural(h/24,'сутки','суток','суток')}`;
}

function rehabWhen(iso) {
  if (!iso) return '';
  try { return dt(iso, {day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}); }
  catch(_) { return ''; }
}

function rehabFlow(s) {
  // Под строкой — самое важное «когда»: дата от Telegram, отдых, следующий шаг.
  if (s.release_in_seconds!=null) return `📅 Telegram снимет ограничение ${esc(rehabWhen(s.release_at))} · через ${esc(humanDur(s.release_in_seconds))}`;
  if (s.rest_in_seconds!=null) return `😴 Отдыхает ещё ${esc(humanDur(s.rest_in_seconds))}, потом вернётся в операции`;
  if (s.next_in_seconds!=null && s.active) return s.next_in_seconds<60 ? 'следующий шаг вот-вот' : 'следующий шаг через '+esc(humanDur(s.next_in_seconds));
  return '';
}

async function openRehab(keep) {
  if (!keep) {
    push('s-rehab');
    txt('rehabStats','<div class="spin-wrap"><div class="spin"></div></div>');
    txt('rehabList','');
    RHB_ROWS = []; RHB_OFFSET = 0; RHB_TOTAL = 0;
  }
  try {
    const d = await api('/api/miniapp/rehab?limit=100&view=' + encodeURIComponent(RHB_VIEW) + '&offset=' + RHB_OFFSET);
    RHB_SET = d.settings || null; RHB_PACES = d.pace_labels || {};
    // Счётчики — это срезы списка ниже, а не просто цифры: нажатие
    // переключает срез на этом же экране.
    txt('rehabStats',`
      <div class="kpi-card tap-card" onclick="rehabView('active')" role="button" tabindex="0"><div class="kpi-val" style="color:var(--blue,#3b82f6)">${num(d.in_progress||0)}</div><div class="kpi-lbl">Восстанавливаются ›</div></div>
      <div class="kpi-card tap-card" onclick="rehabView('freed')" role="button" tabindex="0"><div class="kpi-val" style="${kpiTone(d.freed,'green')}">${num(d.freed||0)}</div><div class="kpi-lbl">Возвращены ›</div></div>
      <div class="kpi-card tap-card" onclick="rehabView('attention')" role="button" tabindex="0"><div class="kpi-val" style="color:${(d.stuck||0)?'var(--orange,#f59e0b)':'var(--hint)'}">${num(d.stuck||0)}</div><div class="kpi-lbl">Нужен разбор ›</div></div>
    `);
    const facts = [];
    if (d.success_pct!=null) facts.push(`Успешно возвращено <b>${d.success_pct}%</b> из завершённых`);
    if (d.avg_hours_to_free!=null) facts.push(`в среднем за <b>${esc(humanDur(Math.round(d.avg_hours_to_free*3600)))}</b>`);
    if (d.waiting_release) facts.push(`ждут даты от Telegram: <b>${num(d.waiting_release)}</b>`);
    if (d.frozen) facts.push(`заморожены, нужна ваша апелляция: <b>${num(d.frozen)}</b>`);
    if (d.relapses) facts.push(`повторных блоков: <b>${num(d.relapses)}</b>`);
    txt('rehabFacts', facts.join(' · '));
    const paused = !!(RHB_SET && RHB_SET.paused);
    txt('rehabBanner', paused ? `<div style="margin:0 16px 10px;background:var(--bg2);border-left:3px solid var(--orange,#f59e0b);border-radius:8px;padding:10px 12px;font-size:var(--fs-md);line-height:1.4">
        ⏸ <b>Восстановление на паузе.</b> Автоматика ничего не делает с аккаунтами, пока вы не продолжите.
        <button class="btn btn-g" style="width:100%;margin-top:8px" onclick="rehabBulk('resume')">▶ Продолжить восстановление</button></div>` : '');
    // Кнопка живёт по ЧЕСТНОМУ числу с сервера, а не по разнице двух плиток:
    // заморозку отсекают два признака, и «застрявшие минус замороженные»
    // показывало кнопку там, где перезапускать было некого.
    RHB_RESTARTABLE = d.restartable != null ? Number(d.restartable)
      : Math.max(0, (d.stuck||0) - (d.frozen||0));
    const stuckBtn = RHB_RESTARTABLE > 0
      ? `<button class="btn btn-o" style="flex:1" onclick="rehabBulk('restart_stuck')">🔁 Ещё попытка застрявшим (${num(RHB_RESTARTABLE)})</button>` : '';
    const pauseBtn = (!paused && (d.in_progress||0)) ? `<button class="btn btn-o" style="flex:1" onclick="rehabBulk('pause')">⏸ Пауза</button>` : '';
    txt('rehabBulk', (stuckBtn||pauseBtn) ? `<div style="display:flex;gap:8px;padding:0 16px 10px">${stuckBtn}${pauseBtn}</div>` : '');
    txt('m-rehab-val', (d.in_progress||0) ? `${d.in_progress} в работе${(d.stuck||0)?' · '+d.stuck+' ⚠️':''}` : ((d.stuck||0)?`${d.stuck} ждут разбора`:'нет ограниченных'));
    const _page = listOf(d, 'accounts');
    RHB_ROWS = RHB_OFFSET ? RHB_ROWS.concat(_page) : _page;
    RHB_TOTAL = totalOf(d, RHB_ROWS);
    const accs = RHB_ROWS;
    if (!accs.length) {
      txt('rehabList', RHB_VIEW === 'all'
        ? empty('🩹','Восстанавливать некого', 'Ни один аккаунт не под спам-блоком — это хорошая новость',
            {label:'📱 К аккаунтам', fn:"healthGoAccounts('all','')"})
        : empty('🩹','В этом срезе пусто','Посмотрите другие вкладки', {label:'Все', fn:"rehabView('all')"}));
      return;
    }
    txt('rehabList', accs.map(a=>{
      const s = a.state||{};
      const col = REHAB_COLOR[s.phase] || 'var(--hint)';
      const flow = rehabFlow(s);
      return `
      <div class="row" style="border-left:3px solid ${col}">
        <div class="row-ico" style="background:var(--bg2)">${s.attention?'🛠':'🩹'}</div>
        <div class="row-body" onclick="rehabDetail(${Number(a.acc_id)})" role="button" tabindex="0" style="cursor:pointer">
          <div class="row-name">${esc(a.first_name||a.phone||('#'+a.acc_id))} ›</div>
          <div class="row-val">${esc(s.label||'')}${s.attempts?` · попытка ${s.attempts}/${s.max_attempts}`:''}${s.relapses?` · 🔁 ${s.relapses}`:''}</div>
          ${flow?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${flow}</div>`:''}
          ${s.hint?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px;line-height:1.35">${esc(s.hint)}</div>`:''}
        </div>
        <div class="row-right" style="display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end">
          ${s.active?`<button class="btn btn-g" style="padding:5px 9px;font-size:var(--fs-sm);min-width:0" onclick="rehabAct(${a.acc_id},'now')" aria-label="Сделать шаг сейчас">⏩</button>`:''}
          ${s.active?`<button class="btn btn-o" style="padding:5px 9px;font-size:var(--fs-sm);min-width:0" onclick="rehabAct(${a.acc_id},'off')" aria-label="Остановить">⏹</button>`:''}
          ${s.restartable?`<button class="btn btn-g" style="padding:5px 9px;font-size:var(--fs-sm);min-width:0" onclick="rehabAct(${a.acc_id},'restart')" aria-label="Запустить заново">🔁</button>`:''}
        </div>
      </div>`;
    }).join('') + moreBtn(accs.length, RHB_TOTAL, 'rehabLoadMore()'));
  } catch(e) {
    txt('rehabStats','');
    txt('rehabList', errHtml(errRu(e), 'openRehab()'));
  }
}

// Карточка восстановления: всё, что автоматика делала с аккаунтом, по шагам.
// Раньше была одна строка «заметка», которую затирал каждый следующий шаг.
async function rehabDetail(accId) {
  showModal('mo-rehab-detail');
  txt('rehabDetailBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(`/api/miniapp/rehab/${Number(accId)}/history`);
    const a = d.account||{}, s = a.state||{}, ev = d.events||[];
    const col = REHAB_COLOR[s.phase] || 'var(--hint)';
    const flow = rehabFlow(s);
    const facts = [];
    if (a.first_seen) facts.push(`На восстановлении с ${esc(rehabWhen(a.first_seen))}`);
    facts.push(`запросов снятия: ${num(a.appeal_count||0)}`);
    facts.push(`перепроверок: ${num(a.attempts||0)} из ${num(s.max_attempts||0)}`);
    if (a.warm_actions) facts.push(`тихих действий: ${num(a.warm_actions)}`);
    if (a.kind) facts.push(a.kind==='temp' ? 'блок временный' : 'похоже на постоянный блок');
    const btns = [];
    if (s.active) btns.push(`<button class="btn btn-g" style="flex:1" onclick="rehabAct(${Number(accId)},'now')">⏩ Шаг сейчас</button>`);
    if (s.active) btns.push(`<button class="btn btn-o" style="flex:1" onclick="rehabAct(${Number(accId)},'off')">⏹ Остановить</button>`);
    if (s.restartable) btns.push(`<button class="btn btn-g" style="flex:1" onclick="rehabAct(${Number(accId)},'restart')">🔁 Запустить заново</button>`);
    if (s.active || (s.attention && !s.frozen)) btns.push(`<button class="btn btn-o" style="flex:1" onclick="rehabAppealNow(${Number(accId)})">🛡 Обжаловать сейчас</button>`);
    txt('rehabDetailBody', `
      <div class="modal-title">🩹 ${esc(a.first_name||a.phone||('#'+accId))}</div>
      <div style="background:var(--bg);border-left:3px solid ${col};border-radius:8px;padding:10px 12px">
        <div style="font-weight:600;font-size:var(--fs-base)">${esc(s.label||'')}</div>
        ${flow?`<div style="font-size:var(--fs-sm);margin-top:4px">${flow}</div>`:''}
        ${s.hint?`<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:5px;line-height:1.4">${esc(s.hint)}</div>`:''}
        <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px;line-height:1.4">${facts.join(' · ')}</div>
      </div>
      ${btns.length?`<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">${btns.join('')}</div>`:''}
      <button class="btn btn-s" style="width:100%;margin-top:8px" onclick="closeModal('mo-rehab-detail');openAccount(${Number(accId)})">📱 Карточка аккаунта</button>
      <div class="sec" style="padding-left:0">История шагов</div>
      ${ev.length ? ev.map(e=>`<div style="display:flex;gap:10px;padding:7px 0;border-top:1px solid var(--sep);font-size:var(--fs-md)">
          <div style="flex:1;line-height:1.35">${esc(e.label||e.step)}${e.detail?`<div style="font-size:var(--fs-xs);color:var(--hint)">${esc(e.detail)}</div>`:''}</div>
          <div style="font-size:var(--fs-xs);color:var(--hint);white-space:nowrap">${esc(ago(e.at))}</div></div>`).join('')
        : '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">Шагов пока не записано — история ведётся с этого обновления</div>'}
      ${d.capped?`<div style="font-size:var(--fs-xs);color:var(--hint);padding-top:6px">Показаны последние ${num(ev.length)} из ${num(d.events_total||0)} шагов</div>`:''}`);
  } catch(e) {
    txt('rehabDetailBody', errHtml(errRu(e), `rehabDetail(${Number(accId)})`));
  }
}

async function rehabAppealNow(accId) {
  closeModal('mo-rehab-detail');
  await appealSpamblock(accId);
  openRehab(true);
}

async function rehabAct(accId, action) {
  if (action==='off' && !await askConfirm('Выключить авто-восстановление для этого аккаунта?\nСистема перестанет пытаться снять с него ограничение.')) return;
  if (action==='restart' && !await askConfirm('Запустить восстановление заново?\nПопытки обнулятся, аккаунт снова пройдёт аппеляцию и тихий прогрев.')) return;
  try {
    await api(`/api/miniapp/rehab/${accId}/${action}`, {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast({now:'⏩ Шаг будет сделан в ближайшем цикле', off:'⏹ Восстановление выключено', restart:'🔁 Восстановление перезапущено'}[action]||'Готово');
    closeModal('mo-rehab-detail');
    openRehab(true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

async function rehabBulk(action) {
  if (action==='restart_stuck' && !await askConfirm(
      (RHB_RESTARTABLE
        ? `Дать ещё одну попытку ${num(RHB_RESTARTABLE)} ${plural(RHB_RESTARTABLE,'аккаунту','аккаунтам','аккаунтам')}, которых автоматика отдала на разбор?`
        : 'Дать ещё одну попытку всем, кого автоматика отдала на разбор?')
      + '\nЗамороженные аккаунты не затрагиваются — их обжалуете вы. Аккаунты стартуют вразнобой в течение часа.')) return;
  if (action==='pause' && !await askConfirm('Поставить всё восстановление на паузу?\nАккаунты останутся в списке, но автоматика ничего с ними не будет делать.')) return;
  try {
    const r = await api(`/api/miniapp/rehab_bulk/${action}`, {method:'POST'});
    toast({restart_stuck:`🔁 Перезапущено: ${num(r.count||0)}`, pause:'⏸ Восстановление на паузе', resume:'▶ Восстановление продолжается'}[action]||'Готово');
    openRehab(true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); }
}

function rehabFillSettings(s) {
  const sel = document.getElementById('rhsPace');
  sel.innerHTML = Object.entries(RHB_PACES).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('');
  sel.value = s.pace || 'normal';
  document.getElementById('rhsPaused').checked = !!s.paused;
  document.getElementById('rhsAppeal').checked = s.auto_appeal !== false;
  document.getElementById('rhsNotifyFreed').checked = s.notify_freed !== false;
  document.getElementById('rhsNotifyStuck').checked = s.notify_stuck !== false;
  document.getElementById('rhsMax').value = s.max_rechecks || 8; txt('rhsMaxVal', String(s.max_rechecks || 8));
  document.getElementById('rhsRest').value = s.rest_hours ?? 24; txt('rhsRestVal', rehabRestLabel(s.rest_hours ?? 24));
}

async function openRehabSettings() {
  txt('rhsErr','');
  showModal('mo-rehab-settings');
  try {
    const d = await api('/api/miniapp/rehab/settings');
    RHB_PACES = d.pace_labels || RHB_PACES; RHB_DEFAULTS = d.defaults || null;
    rehabFillSettings(d.settings || {});
  } catch(e) { txt('rhsErr', esc(errRu(e,'Не удалось загрузить настройки'))); }
}

function rehabSettingsDefaults() { if (RHB_DEFAULTS) rehabFillSettings(RHB_DEFAULTS); }

async function saveRehabSettings() {
  const btn = document.getElementById('rhsSave'); btn.disabled = true;
  txt('rhsErr','');
  try {
    const body = {
      paused: document.getElementById('rhsPaused').checked,
      auto_appeal: document.getElementById('rhsAppeal').checked,
      pace: document.getElementById('rhsPace').value,
      max_rechecks: Number(document.getElementById('rhsMax').value),
      rest_hours: Number(document.getElementById('rhsRest').value),
      notify_freed: document.getElementById('rhsNotifyFreed').checked,
      notify_stuck: document.getElementById('rhsNotifyStuck').checked,
    };
    await api('/api/miniapp/rehab/settings', {method:'POST', body: JSON.stringify(body)});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('✅ Настройки восстановления сохранены');
    closeModal('mo-rehab-settings');
    openRehab(true);
  } catch(e) { txt('rhsErr', esc(errRu(e,'Не удалось сохранить'))); }
  finally { btn.disabled = false; }
}

// Длинную ошибку строка не вмещает: раньше её обрезало на 70 символах и
// остаток пропадал, хотя именно в нём обычно сказано, что делать.
function wlogTap(i) {
  const a = _WL_ACTS[i]; if (!a) return;
  const err = a.error ? String(a.error) : '';
  if (err.length > 70) { showInfo(err); return; }
  if (a.target) { openTgUser(a.target); return; }
  if (err) { showInfo(err); return; }
  toast('👌 Действие прошло без замечаний');
}

function wlogToggleFails(on) {
  _WL_FAIL_ONLY = !!on;
  wlogRender();
}

function wlogRender() {
  const rows = _WL_FAIL_ONLY ? _WL_ACTS.filter(a=>!a.success) : _WL_ACTS;
  if (!rows.length) {
    txt('wlogList', _WL_FAIL_ONLY
      ? empty('✅','Неудачных действий нет','Из загруженных действий все прошли успешно')
      : empty('🌱','Действий пока нет','План ещё ни разу не отработал день'));
    return;
  }
  txt('wlogList', rows.map(a=>{
    const i = _WL_ACTS.indexOf(a);
    const err = a.error ? String(a.error) : '';
    return `<div class="li tap" onclick="wlogTap(${i})" role="button" tabindex="0">
      <div class="row-ico" style="background:${a.success?'var(--bg-green-16)':'var(--bg2)'}">${a.success?'✅':'❌'}</div>
      <div class="row-body">
        <div class="row-name">${esc(WLOG_ACTION[a.action]||a.action)}${a.target?' · '+esc(String(a.target).substring(0,40)):''}</div>
        <div class="li-sub wrap">${esc(ago(a.at))}${err?' · '+esc(err.substring(0,70)):''}</div>
      </div><span class="chev">›</span></div>`;
  }).join('') + (_WL_FAIL_ONLY ? '' : moreBtn(_WL_ACTS.length, _WL_TOTAL, 'openWarmupLog(_WL_ID, 1)')));
}

async function openWarmupLog(planId, more) {
  if (!more) {
    push('s-warmuplog');
    _WL_ID = planId; _WL_FAIL_ONLY = false; _WL_ACTS = []; _WL_TOTAL = 0;
    txt('wlogHead','');
    txt('wlogList','<div class="spin-wrap"><div class="spin"></div></div>');
  }
  try {
    const _off = more ? _WL_ACTS.length : 0;
    const d = await api('/api/miniapp/warmup/'+planId+'/log?limit=60&offset='+_off);
    const p = d.plan||{}, h = p.health||{}, w = d.week||{}, c = d.circle||{};
    const col = WARMUP_STATE_COLOR[h.state] || 'var(--hint)';
    // Управление планом жило только в списке прогрева, а решение «остановить»
    // принимают здесь — увидев, что все действия падают.
    const ctl = [];
    if (p.status==='active') ctl.push(`<button class="btn btn-o" style="flex:1" onclick="pauseWarmupPlan(${planId})">⏸ Пауза</button>`);
    if (p.status==='paused' && h.resumable) ctl.push(`<button class="btn btn-g" style="flex:1" onclick="resumeWarmupPlan(${planId})">▶ Продолжить</button>`);
    if (p.status==='active' || p.status==='paused') ctl.push(`<button class="btn btn-o" style="flex:1" onclick="cancelWarmupPlan(${planId})">⏹ Остановить</button>`);
    txt('wlogHead',`
      <div style="background:var(--bg2);border-left:3px solid ${col};border-radius:8px;padding:11px 13px">
        <div style="font-weight:600;font-size:var(--fs-base)">${esc(h.label||'')} · День ${p.current_day||0}/${p.target_days||0}</div>
        ${h.hint?`<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:5px;line-height:1.4">${esc(h.hint)}</div>`:''}
        <div style="font-size:var(--fs-sm);margin-top:7px">За 7 дней: <b style="${kpiTone(w.ok,'green')}">${w.ok||0}</b> успешных · <b style="color:${(w.fail||0)?'var(--red,#ef4444)':'var(--hint)'}">${w.fail||0}</b> неудачных</div>
        ${p.last_action_at?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px">Последнее действие: ${esc(ago(p.last_action_at))}</div>`:'<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px">Действий ещё не было</div>'}
        ${c.size?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:5px;line-height:1.4">Круг каналов: <b>${c.size}</b>${c.found?` · нашёл сам: <b>${c.found}</b>`:''}${
          (c.examples&&c.examples.length)?`<br>${c.examples.map((x,i)=>
            `<span class="link-tap" onclick="wlogOpenChannel(${i})" role="button" tabindex="0" style="color:var(--accent)">${esc(x)}</span>`).join(', ')}`:''}</div>`:''}
      </div>
      ${ctl.length?`<div style="display:flex;gap:8px;margin-top:10px">${ctl.join('')}</div>`:''}`);
    _WL_CIRCLE = c.examples||[];
    _WL_ACTS = _off ? _WL_ACTS.concat(listOf(d, 'actions')) : listOf(d, 'actions');
    _WL_TOTAL = totalOf(d, _WL_ACTS);
    // Фильтр по загруженным действиям, а не по всей истории: так и написано,
    // чтобы число под фильтром не спорило с недельной сводкой выше. Поэтому
    // же в подписи стоит «из N»: раньше журнал обрезался шестьюдесятью
    // строками молча, и «Все 60» читались как вся история прогрева.
    const fails = _WL_ACTS.filter(a=>!a.success).length;
    if (_WL_ACTS.length && fails) {
      txt('wlogSeg', `<div class="seg">
        <div class="seg-opt on" onclick="wlogSeg(false,this)" role="button" tabindex="0">Все ${_WL_ACTS.length}${_WL_TOTAL > _WL_ACTS.length ? ' из '+num(_WL_TOTAL) : ''}</div>
        <div class="seg-opt" onclick="wlogSeg(true,this)" role="button" tabindex="0">Неудачные ${fails}</div>
      </div>`);
    } else { txt('wlogSeg',''); }
    wlogRender();
  } catch(e) {
    txt('wlogHead',''); txt('wlogSeg','');
    txt('wlogList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openWarmupLog', planId)}));
  }
}

function wlogOpenChannel(i) {
  const ref = _WL_CIRCLE[i];
  if (ref) openTgUser(ref);
}

function wlogSeg(failOnly, el) {
  if (el && el.parentNode) {
    el.parentNode.querySelectorAll('.seg-opt').forEach(o=>o.classList.remove('on'));
    el.classList.add('on');
  }
  wlogToggleFails(failOnly);
}

async function deleteWarmupPlan(id, _el) {
  if (!await confirmDelete('Удалить план прогрева', _el)) return;
  try {
    await api(`/api/miniapp/warmup/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    openWarmup();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function pauseWarmupPlan(id) {
  try {
    await api(`/api/miniapp/warmup/${id}/pause`, {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('⏸ Прогрев на паузе'); openWarmup();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function resumeWarmupPlan(id) {
  try {
    await api(`/api/miniapp/warmup/${id}/resume`, {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('▶ Прогрев возобновлён'); openWarmup();
  } catch(e) {
    // Отказ сервера здесь — содержательный («аккаунт забанен», «спам-блок»),
    // его нельзя обрезать до 60 символов: именно он объясняет, что делать.
    toast('⚠️ '+errRu(e,'Ошибка').substring(0,180));
    openWarmup();
  }
}

async function cancelWarmupPlan(id) {
  if (!await askConfirm('Отменить прогрев? Аккаунт вернётся в рабочее состояние.')) return;
  try {
    await api(`/api/miniapp/warmup/${id}/cancel`, {method:'POST'});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('⏹ Прогрев отменён'); openWarmup();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── A/B Experiments ─────────────────────────────────────────────
async function openExperiments() {
  push('s-experiments');
  txt('experimentsList','<div class="spin-wrap"><div class="spin"></div></div>');
  EXP_ROWS = []; EXP_PAGE = null;
  await expLoadPage();
}

// Эксперименты листаются. Было жёсткое LIMIT 50 и подпись «N экспериментов» по
// длине страницы: сравнить сегодняшний опыт с прошлогодним было нельзя — его
// просто не существовало на экране, а число в плитке раздела было неверным и
// выдавалось как факт.
async function expLoadPage() {
  try {
    const d = await api('/api/miniapp/experiments?limit=50&offset=' + EXP_ROWS.length);
    EXP_ROWS = EXP_ROWS.concat(d.experiments || []);
    EXP_PAGE = d.page || null;
    expRender();
  } catch(e) {
    if (EXP_ROWS.length) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить')); return; }
    txt('experimentsList', errHtml(errRu(e), 'openExperiments()'));
  }
}

function expRender() {
  const total = EXP_PAGE && EXP_PAGE.total != null ? EXP_PAGE.total : EXP_ROWS.length;
  txt('m-exp-cnt', num(total)+' экспериментов');
  if (!EXP_ROWS.length) {
    txt('experimentsList', empty('🧪','Экспериментов ещё нет',
      'Эксперимент показывает двум половинам пользователей разные тексты приветствия или авто-ответа и считает, какой сработал лучше',
      {label:'+ Создать эксперимент', fn:'openExpModal()'}));
    return;
  }
  txt('experimentsList', EXP_ROWS.map(e=>`
      <div class="row tap" onclick="openExpDetail(${Number(e.id)},'${escJs(e.name)}')">
        <div class="row-ico" style="background:var(--bg-yellow-16)">🧪</div>
        <div class="row-body">
          <div class="row-name">${esc(e.name)}</div>
          <div class="row-val">${EXP_STATUS[e.status]||e.status||'—'} · @${esc(e.bot_username||'')} · ${EXP_TYPE[e.experiment_type]||e.experiment_type||'—'} · ${esc(e.variant_count||0)} вариантов</div>
        </div>
        <div class="row-right chev">›</div>
      </div>
    `).join('')
    + UI.more({shown: EXP_ROWS.length, total: EXP_PAGE ? EXP_PAGE.total : null,
               maybeMore: !!(EXP_PAGE && EXP_PAGE.has_more), fn: 'expLoadPage',
               allLabel: 'Показаны все эксперименты'}));
}

async function openExpDetail(id, name) {
  push('s-expdetail');
  txt('expdetail-title','🧪 '+esc(name));
  txt('expdetailBody','<div class="spin-wrap"><div class="spin"></div></div>');
  _EXP_CUR = id;
  try {
    const d = await api(`/api/miniapp/experiment/${id}`);
    const vars = d.variants||[];
    const total_impr = vars.reduce((s,v)=>s+(v.impressions||0),0);
    const total_conv = vars.reduce((s,v)=>s+(v.conversions||0),0);
    const vd = d.verdict||{};
    const minS = d.min_sample||30;
    // Экран был витриной: три числа и список вариантов, из действий — только
    // «Удалить». Запуск, пауза и выбор победителя жили только в боте.
    let h = `<div style="display:flex;gap:10px;padding:8px 0 12px;flex-wrap:wrap">
        <div class="kpi-card"><div class="kpi-val" style="font-size:var(--fs-lg)">${EXP_STATUS[d.status]||d.status||'—'}</div><div class="kpi-lbl">Статус</div></div>
        <div class="kpi-card"><div class="kpi-val">${num(total_impr)}</div><div class="kpi-lbl">Показов</div></div>
        <div class="kpi-card"><div class="kpi-val">${num(total_conv)}</div><div class="kpi-lbl">Конверсий</div></div>
      </div>`;
    if (d.bot_username) h += `<div class="li tap" onclick="openBot(${Number(d.bot_id||0)})" role="button" tabindex="0"><div class="li-body"><div class="li-name">@${esc(d.bot_username)}</div><div class="li-sub">${EXP_TYPE[d.experiment_type]||esc(d.experiment_type||'')} · бот эксперимента</div></div><span class="chev">›</span></div>`;
    h += _expVerdict(vd, vars, minS, d.winner_variant_id);
    h += '<div class="sec">Варианты — нажмите, чтобы объявить победителя или скопировать текст</div><div class="lst">';
    const best = vd.leader;
    h += vars.map(v=>{
      const cr = v.impressions>0?((v.conversions/v.impressions)*100).toFixed(1).replace('.',',')+'%':'—';
      const mark = d.winner_variant_id===v.id ? ' 🏆' : (best===v.id && (v.impressions||0)>0 ? ' ⭐' : '');
      const need = Math.max(0, minS - (v.impressions||0));
      return `<div class="li tap" onclick="openExpVariant(${id},${v.id})" role="button" tabindex="0">
          <div class="li-body">
            <div class="li-name">${esc(v.name)}${mark}</div>
            <div class="li-sub wrap">${esc((v.content||'(текст пуст)').slice(0,110))}${(v.content||'').length>110?'…':''}</div>
            <div class="li-sub wrap" style="margin-top:2px">Показов ${num(v.impressions||0)} · конверсия ${cr} · доля показа ${v.weight??0}%${need>0?' · до оценки не хватает '+num(need):''}</div>
          </div><span class="chev">›</span>
        </div>`;
    }).join('');
    h += '</div>';
    h += `<div class="sec" style="margin-top:12px">Управление</div><div style="display:flex;flex-direction:column;gap:8px;padding:0 0 12px">`;
    if (d.status !== 'active') h += `<button class="btn btn-p" onclick="expSetStatus(${id},'active')" style="width:100%">▶️ Запустить</button>`;
    if (d.status === 'active') h += `<button class="btn btn-s" onclick="expSetStatus(${id},'paused')" style="width:100%">⏸ Поставить на паузу</button>`;
    if (d.status !== 'completed') h += `<button class="btn btn-s" onclick="expPickWinner(${id})" style="width:100%">🏆 Выбрать победителя и завершить</button>`;
    h += `<button class="btn btn-d" onclick="deleteExp(${id}, this)" style="width:100%">🗑 Удалить эксперимент</button></div>`;
    txt('expdetailBody', h);
  } catch(e) {
    txt('expdetailBody', errHtml(errRu(e), `openExpDetail(${Number(id)},'${esc(String(name||''))}')`));
  }
}

// Можно ли верить отрыву. Раньше экран показывал «CR: 12,3%» и молчал о том,
// что при тридцати показах это шум, — и эксперимент останавливали рано.
function _expVerdict(vd, vars, minS, winnerId) {
  const byId = {}; (vars||[]).forEach(v=>byId[v.id]=v);
  if (winnerId && byId[winnerId]) {
    return `<div class="li" style="background:var(--bg-green-16);border-radius:10px;margin-bottom:8px"><div class="li-body"><div class="li-name">🏆 Победитель: ${esc(byId[winnerId].name)}</div><div class="li-sub wrap">Эксперимент завершён, этот текст можно ставить основным</div></div></div>`;
  }
  if (vd.confident && byId[vd.winner]) {
    return `<div class="li tap" style="background:var(--bg-green-16);border-radius:10px;margin-bottom:8px" onclick="expSetWinner(${Number(_EXP_CUR)},${Number(vd.winner)})" role="button" tabindex="0"><div class="li-body"><div class="li-name">📈 Отрыв статистически значим: ${esc(byId[vd.winner].name)}</div><div class="li-sub wrap">Нажмите, чтобы объявить победителем и завершить</div></div><span class="chev">›</span></div>`;
  }
  if (byId[vd.leader]) {
    return `<div class="li" style="background:var(--bg2);border-radius:10px;margin-bottom:8px"><div class="li-body"><div class="li-name">📊 Пока впереди: ${esc(byId[vd.leader].name)}</div><div class="li-sub wrap">Выборки мало для уверенного вывода — нужно от ${num(minS)} показов на вариант</div></div></div>`;
  }
  return `<div class="li" style="background:var(--bg2);border-radius:10px;margin-bottom:8px"><div class="li-body"><div class="li-name">⏳ Данных пока нет</div><div class="li-sub wrap">Показы появятся, когда эксперимент запущен и бот начнёт отвечать</div></div></div>`;
}

async function openExpVariant(expId, variantId) {
  try {
    const d = await api(`/api/miniapp/experiment/${expId}`);
    const v = (d.variants||[]).find(x=>x.id===variantId);
    if (!v) { toast('⚠️ Вариант не найден'); return; }
    const cr = v.impressions>0?((v.conversions/v.impressions)*100).toFixed(1).replace('.',',')+'%':'—';
    const act = await askChoice(`${v.name} · конверсия ${cr}`, [
      {value:'copy', label:'📋 Скопировать текст варианта'},
      {value:'win', label:'🏆 Назначить победителем', sub:'эксперимент будет завершён'},
    ]);
    if (act === 'copy') { await copyToClipboard(v.content||'', '📋 Текст варианта скопирован'); return; }
    if (act === 'win') await expSetWinner(expId, variantId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function expSetStatus(id, status) {
  const what = status==='active' ? 'Запустить эксперимент?'
    : status==='paused' ? 'Поставить эксперимент на паузу?'
    : 'Завершить эксперимент?';
  if (!await askConfirm(what)) return;
  try {
    await api(`/api/miniapp/experiment/${id}/status`, {method:'POST', body:JSON.stringify({status})});
    toast(status==='active'?'▶️ Запущен':status==='paused'?'⏸ На паузе':'✅ Завершён');
    openExpDetail(id, document.getElementById('expdetail-title').textContent.replace(/^🧪\s*/,''));
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function expPickWinner(id) {
  try {
    const d = await api(`/api/miniapp/experiment/${id}`);
    const vars = d.variants||[];
    if (!vars.length) { toast('⚠️ У эксперимента нет вариантов'); return; }
    const pick = await askChoice('Кого объявить победителем?', vars.map(v=>({
      value: v.id, label: v.name,
      sub: `показов ${v.impressions||0} · конверсия ${v.impressions>0?((v.conversions/v.impressions)*100).toFixed(1).replace('.',',')+'%':'—'}`,
    })));
    if (pick) await expSetWinner(id, pick);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function expSetWinner(expId, variantId) {
  if (!await askConfirm('Назначить победителем и завершить эксперимент?')) return;
  try {
    await api(`/api/miniapp/experiment/${expId}/winner`, {method:'POST', body:JSON.stringify({variant_id:variantId})});
    toast('🏆 Победитель назначен, эксперимент завершён');
    openExpDetail(expId, document.getElementById('expdetail-title').textContent.replace(/^🧪\s*/,''));
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteExp(id, _el) {
  if (!await confirmDelete('Удалить эксперимент', _el)) return;
  try {
    await api(`/api/miniapp/experiment/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    back(); back();
    openExperiments();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openExpModal() {
  const el = document.getElementById('ec-bot');
  el.innerHTML = '<option value="">Загрузка…</option>';
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = d.bots || d || [];
    el.innerHTML = bots.length
      ? bots.map(b=>`<option value="${b.bot_id}">@${esc(b.username||b.first_name)}</option>`).join('')
      : '<option value="">Нет ботов</option>';
  } catch(e) { el.innerHTML = '<option value="">Ошибка</option>'; }
  showModal('mo-exp');
}

async function submitExpCreate() {
  const errEl = document.getElementById('ec-err');
  errEl.textContent = '';
  const bot_id = document.getElementById('ec-bot').value;
  const name = document.getElementById('ec-name').value.trim();
  const experiment_type = document.getElementById('ec-type').value;
  const va_name = document.getElementById('ec-va-name').value.trim() || 'Вариант А';
  const va_text = document.getElementById('ec-va-text').value.trim();
  const vb_name = document.getElementById('ec-vb-name').value.trim() || 'Вариант Б';
  const vb_text = document.getElementById('ec-vb-text').value.trim();
  if (!bot_id) { errEl.textContent='Выберите бота'; return; }
  if (!name) { errEl.textContent='Введите название'; return; }
  if (!va_text || !vb_text) { errEl.textContent='Заполните оба варианта'; return; }
  try {
    await api('/api/miniapp/experiment',{method:'POST',body:JSON.stringify({
      bot_id:parseInt(bot_id), name, experiment_type,
      variants:[
        {name:va_name, content:va_text, weight:50},
        {name:vb_name, content:vb_text, weight:50}
      ]
    })});
    closeModal('mo-exp');
    toast('✅ Эксперимент создан');
    openExperiments();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Health Dashboard ────────────────────────────────────────────
// Числа на этом экране раньше были просто числами: «17 забанено» — и всё,
// какие именно, не посмотреть. Теперь цифра ведёт в список аккаунтов под
// этим срезом, а строка флуд-события — в карточку того аккаунта.
// stage — необязательный второй срез (CRM-этап, напр. «прогрев»): на
// командном центре есть статусы, которых нет среди плиток-фильтров, зато они
// есть среди этапов. Без него «Прогрев» вёл бы во «все аккаунты» — это враньё.
function healthGoAccounts(filter, stage, accPool) {
  ACC_FILTER = filter || 'all';
  ACC_STAGE_FILTER = stage || '';
  ACC_POOL_FILTER = accPool || '';
  // Другой срез — прежняя страна с ним не едет, иначе список молча пуст.
  ACC_GEO_FILTER = ''; ACC_GEO_TITLE = '';
  goTab('accounts');
  accPoolBanner();
  // Подсветить плитку выбранного среза, чтобы было видно, куда попали.
  document.querySelectorAll('#accKpi .acc-kpi-card').forEach(x => {
    x.classList.toggle('on', x.getAttribute('data-filter') === ACC_FILTER);
  });
  document.querySelectorAll('#stageChips .st-chip').forEach(x => {
    x.classList.toggle('on', x.getAttribute('data-stage') === ACC_STAGE_FILTER);
  });
  reloadAccounts();
}

// ── Account Shield ──────────────────────────────────────────────
async function shieldSave(patch, okMsg) {
  try {
    const r = await api('/api/miniapp/shield/config', {method:'POST', body:JSON.stringify(patch)});
    SHIELD_CFG = r.config || SHIELD_CFG;
    toast('✅ ' + okMsg);
    openShield();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function shieldPick(field, steps, title) {
  const v = await askChoice(title, steps.map(([value,label,sub]) => ({value,label,sub})));
  if (v === null) return;
  shieldSave({[field]: Number(v)}, 'Сохранено');
}

function shieldToggle(field) {
  shieldSave({[field]: !SHIELD_CFG[field]}, SHIELD_CFG[field] ? 'Выключено' : 'Включено');
}

async function shieldPickMode(field) {
  const v = await askChoice('Что щиту можно делать с опасным аккаунтом?',
    SHIELD_MODES.map(([value,label,sub]) => ({value,label,sub})));
  if (v === null) return;
  shieldSave({[field || 'response_mode']: v}, 'Реакция щита сохранена');
}

function shieldPreset(name) {
  if (name === 'custom') { toast('Свой профиль — меняйте пороги в настройках ниже'); return; }
  shieldSave({preset: name}, 'Профиль «' + SHIELD_PRESET_LABELS[name][0].replace(/^\S+\s/,'') + '» включён');
}

async function shieldRunNow() {
  const btn = document.getElementById('shieldRunBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Проверяю…'; }
  try {
    const r = await api('/api/miniapp/shield/run', {method:'POST', body:'{}'});
    const parts = [];
    if (r.paused) parts.push('на паузе: ' + r.paused);
    if (r.cooled) parts.push('охлаждено: ' + r.cooled);
    if (r.warned) parts.push('предупреждений: ' + r.warned);
    if (r.resumed) parts.push('возвращено: ' + r.resumed);
    if (r.failed) parts.push('не применилось: ' + r.failed);
    toast('🛡 Проверено ' + (r.checked||0) + ' акк.' + (parts.length ? ' · ' + parts.join(', ') : ' · угроз нет'));
    openShield();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '🔍 Проверить сейчас'; } }
}

async function shieldResume(accId, _el) {
  try {
    await api('/api/miniapp/shield/resume', {method:'POST', body:JSON.stringify({account_id:Number(accId)})});
    toast('▶️ Аккаунт снова в работе');
    openShield();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Исключения: аккаунты, которых щит не трогает (личный, тестовый, уже
// прогретый «тяжеловес»). Мультивыбор из своих аккаунтов.
async function shieldPickExempt() {
  // Своя модалка здесь просила 500 аккаунтов, а ручка режет limit до 200 НА
  // СЕРВЕРЕ: пикер получал двести строк и показывал их как весь флот, то
  // есть двести первый аккаунт в исключения было не внести никак. Теперь
  // общий пикер: страница с сервера, поиск по всему флоту и честная подпись.
  const picked = await pickAccounts({
    title: 'Кого щит не трогает',
    multi: true,
    filter: 'all',
    preselected: (SHIELD_CFG.exempt_account_ids || []),
  });
  if (picked === null) return;
  shieldSave({exempt_account_ids: picked}, picked.length ? 'Исключений: ' + picked.length : 'Исключений нет');
}

function shieldHistFilter(f) { SHIELD_HIST_FILTER = f; openShield(); }

// Поиск по флоту — на СЕРВЕРЕ: двести чипов на странице ищут глазами, а
// отбор по загруженной странице нашёл бы только то, что уже видно.
function cwAccSearch() {
  clearTimeout(_cwAccQT);
  _cwAccQT = setTimeout(() => {
    const el = document.getElementById('cwAccQ');
    CW_ACC_Q = el ? el.value.trim() : '';
    cwLoadAccounts();
  }, 300);
}

function shieldShowAllHeld() {
  SHIELD_HELD_LIMIT = 500;
  openShield();
}

// ── Разведка рекламы ────────────────────────────────────────────
function openAdIntelModal(prefill) {
  document.getElementById('adIntelCh').value = prefill ? String(prefill) : '';
  document.getElementById('adIntelErr').textContent='';
  document.getElementById('adIntelBtn').disabled=false;
  document.getElementById('adIntelBtn').textContent='🚀 Запустить сканирование';
  // «Разведать все (N)» подставляет найденное пачкой, и она бывает больше
  // предела: пересчитываем сразу, не дожидаясь правки поля руками.
  adIntelCountCh();
  document.getElementById('adIntelMbg').classList.add('show');
}

function closeAdIntelModal() {
  document.getElementById('adIntelMbg').classList.remove('show');
}

async function submitAdIntelChannel() {
  const raw = document.getElementById('adIntelCh').value.trim();
  const errEl = document.getElementById('adIntelErr');
  if (!raw) { errEl.textContent='Укажите хотя бы один канал'; return; }
  const list = _adIntelList(raw);
  if (list.length > AD_INTEL_BATCH) {
    errEl.textContent = 'За раз — не больше ' + num(AD_INTEL_BATCH)
      + ' каналов. Сейчас их ' + num(list.length) + '.';
    return;
  }
  const btn = document.getElementById('adIntelBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await api('/api/miniapp/ad_intel/channel',{method:'POST',body:JSON.stringify({channels:raw})});
    const q = r.queued||[], rej = r.rejected||[];
    toast(q.length>1 ? `📡 Поставлено на разведку: ${q.length} ${plural(q.length,'канал','канала','каналов')}`
                     : `📡 Сканирование запущено (#${r.op_id})`);
    if (q.length===1 && r.op_id) pollOpResult(r.op_id, 'Разведка рекламы');
    if (rej.length) {
      errEl.textContent = 'Не приняты: ' + rej.map(x=>x.input).join(', ') + ' — ' + rej[0].reason;
      document.getElementById('adIntelCh').value = rej.map(x=>x.input).join('\n');
    } else {
      closeAdIntelModal();
    }
    openAdIntel();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='🚀 Запустить сканирование'; }
}

async function openAdIntel(tab) {
  push('s-adintel');
  if (tab) _adi.tab = tab;
  txt('adIntelStats','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('adIntelAlert','');
  try {
    const d = await api('/api/miniapp/ad_intel');
    const q = Number(d.avg_quality)||0;
    txt('adIntelStats',`
      <div class="kpi-card tap" role="button" tabindex="0" onclick="adIntelTab('channels')"><div class="kpi-val">${num(d.total_channels||0)}</div><div class="kpi-lbl">Каналов</div></div>
      <div class="kpi-card tap" role="button" tabindex="0" onclick="adIntelTab('advertisers')"><div class="kpi-val">${num(d.total_advertisers||0)}</div><div class="kpi-lbl">Рекламодателей</div></div>
      <div class="kpi-card tap" role="button" tabindex="0" onclick="adIntelTab('ads')"><div class="kpi-val">${num(d.ads_7d||0)}</div><div class="kpi-lbl">Объявлений за 7 дней</div></div>
      <div class="kpi-card"><div class="kpi-val">${q.toFixed(0)}<span style="font-size:var(--fs-sm);color:var(--hint)">/100</span></div><div class="kpi-lbl">Среднее качество</div></div>
    `);
    txt('m-adintel-val',`${d.total_channels||0} каналов · ${d.total_placements||0} размещений`);
    const notes = [];
    const failed = d.failed_channels||0, sus = d.suspicious_channels||0;
    if (failed) notes.push(`⚠️ ${failed} ${plural(failed,'канал','канала','каналов')} не удалось обновить — причина в карточке канала`);
    if (sus) notes.push(`🚩 У ${sus} ${plural(sus,'канала','каналов','каналов')} есть признаки накрутки`);
    // Кто сейчас рекламируется активнее всех — быстрый вход в карточку.
    const leaders = (d.top_advertisers ? d.top_advertisers.map(a =>
      `<span class="chip tap" role="button" tabindex="0" onclick="openAdAdvertiser('${escJs(a.username)}')">${esc((a.kind==='site'||a.kind==='invite') ? a.username : '@'+a.username)} · ${num(a.placements||0)} в ${num(a.channels||0)} ${plural(a.channels||0,'канале','каналах','каналах')}</span>`) : []).slice(0,5).join('');
    const lead = leaders ? `<div class="field-note" style="padding:0 16px 4px">Активнее всех рекламируются:</div><div class="filter-chips" style="padding:0 16px 8px">${leaders}</div>` : '';
    // Следующий слой рынка: каналы, которые рекламируются у разведанных, но
    // сами ещё не разведаны. Одна кнопка ставит на разведку всех сразу.
    const disc = d.discover || [];
    const discHtml = disc.length ? `<div class="field-note" style="padding:0 16px 4px">🔭 Следующий слой рынка — рекламируются у ваших, но ещё не разведаны:</div>
      <div class="filter-chips" style="padding:0 16px 4px">${disc.slice(0,8).map(a =>
        `<span class="chip tap" role="button" tabindex="0" onclick="openAdAdvertiser('${escJs(a.username)}')">@${esc(a.username)} · в ${num(a.channels||0)} ${plural(a.channels||0,'канале','каналах','каналах')}</span>`).join('')}</div>
      <div style="padding:0 16px 8px"><button class="btn btn-s" onclick="openAdIntelModal('${escJs(disc.map(a=>'@'+a.username).join(' '))}')">📡 Разведать все (${disc.length})</button></div>` : '';
    txt('adIntelAlert', (notes.length ? `<div class="card" style="margin:0 16px 8px;font-size:var(--fs-md)">${notes.map(esc).join('<br>')}</div>` : '') + lead + discHtml);
    if (!d.total_channels) {
      // Пусто: вкладки и поиск ни к чему — одна понятная дверь.
      adIntelShowTab('channels');
      txt('adIntelChannels', empty('📡','Каналов на разведке нет',
        'Добавьте чужие каналы — система соберёт по ним рекламодателей, цену размещения, охват и вовлечённость',
        {label:'➕ Добавить каналы', fn:'openAdIntelModal()'}));
      txt('adIntelMore','');
      return;
    }
    adIntelReload();
  } catch(e) {
    txt('adIntelStats','');
    txt('adIntelChannels', errHtml(errRu(e), 'openAdIntel()'));
    txt('adIntelAdv','');
    txt('adIntelAds','');
    txt('adIntelMore','');
  }
}

// ── Network role modal ──────────────────────────────────────────
// ── Кластеры ботов: имена групп, их размеры и уборка ───
// Список, размеры и создание жили только в боте («Мои кластеры»), а мини-апп
// давал вписать имя вслепую: опечатка делала «кластер» из одного бота.
// Блок строится из JS, состояние — в `window._CL`.
function clMount() {
  const anchor = document.getElementById('networkClusters');
  if (!anchor || document.getElementById('clBox')) return;
  const d = document.createElement('div');
  d.id = 'clBox';
  d.innerHTML = '<div class="sec">🔗 Кластеры</div>'
    + '<div style="display:flex;gap:6px;padding:0 16px 6px">'
    + '<input type="text" id="clName" class="inp" placeholder="Имя нового кластера" style="flex:1;min-width:0">'
    + '<button class="btn btn-p" onclick="clCreate()">Создать</button></div>'
    + '<div id="clMsg" style="font-size:var(--fs-sm);color:var(--hint);padding:0 16px 4px"></div>'
    + '<div id="clList" style="padding:0 16px 12px"></div>';
  anchor.parentNode.insertBefore(d, anchor.nextSibling);
}

async function clLoad() {
  clMount();
  const list = document.getElementById('clList');
  if (list) list.innerHTML = _spinnerHtml;
  try {
    window._CL = await api('/api/miniapp/clusters');
    clRender();
  } catch(e) {
    if (list) list.innerHTML = errHtml(errRu(e,'Кластеры не прочитались'), 'clLoad()');
  }
}

function clRender() {
  const list = document.getElementById('clList');
  if (!list) return;
  const rows = ((window._CL || {}).clusters) || [];
  if (!rows.length) {
    list.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">'
      + 'Кластеров пока нет. Создайте имя и назначьте его ботам кнопкой «Роль».</div>';
    return;
  }
  list.innerHTML = rows.map(c => '<div class="row">'
    + '<div class="row-ico" style="background:var(--bg-blue-16)">🔗</div>'
    + '<div class="row-body"><div class="row-name">' + esc(c.name) + '</div>'
    + '<div class="row-sub">' + num(c.bots) + ' '
    + plural(c.bots, 'бот', 'бота', 'ботов') + ' · ' + num(c.people) + ' '
    + plural(c.people, 'человек', 'человека', 'человек')
    + (c.declared ? '' : ' · имени нет в списке — похоже на опечатку') + '</div></div>'
    + '<button class="btn" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="clRename('
    + JSON.stringify(c.name) + ',' + Number(c.bots) + ')">Переименовать</button>'
    + '<button class="btn" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="clDelete('
    + JSON.stringify(c.name) + ',' + Number(c.bots) + ')">Убрать</button></div>').join('');
}

function clNote(text, bad) {
  const el = document.getElementById('clMsg');
  if (!el) return;
  el.style.color = bad ? 'var(--red)' : 'var(--hint)';
  el.textContent = text;
}

async function clCreate() {
  const name = ((document.getElementById('clName') || {}).value || '').trim();
  if (!name) { clNote('Впишите имя кластера', true); return; }
  try {
    const r = await api('/api/miniapp/cluster', {method:'POST',
      body:JSON.stringify({name})});
    clNote(r.created ? '✅ Создан: ' + r.name : 'Такой кластер уже был', false);
    const f = document.getElementById('clName');
    if (f) f.value = '';
    await clLoad();
  } catch(e) {
    clNote('⚠️ ' + errRu(e,'Не создался'), true);
  }
}

// Переименование кластера: опечатку в имени раньше лечили «создать новое,
// перевесить каждого бота руками, убрать старое», и до конца этой цепочки
// сетевые рассылки по старому кластеру ботов уже не брали. Имя, которое
// занято, — это слияние: его подтверждают отдельно.
async function clRename(name, bots) {
  const next = await askPrompt('Новое имя кластера «' + name + '»', {value: name});
  const clean = (next || '').trim();
  if (!clean || clean === name) return;
  const exists = (((window._CL || {}).clusters) || []).some(c => c.name === clean);
  if (exists && !await askConfirm('Кластер «' + clean + '» уже есть. Объединить с ним «'
      + name + '»? ' + (bots ? 'Боты (' + bots + ') перейдут в «' + clean + '»'
                             : 'Ботов в нём нет — уйдёт только имя')
      + ', и два кластера станут одним. Разделить их обратно одной кнопкой будет нельзя.')) return;
  try {
    const r = await api('/api/miniapp/cluster/' + encodeURIComponent(name) + '/rename',
      {method:'POST', body:JSON.stringify(exists ? {name: clean, merge: true} : {name: clean})});
    clNote((r.merged ? '✅ Объединён с «' : '✅ Теперь «') + r.name + '» · ботов в нём: '
      + Number(r.bots || 0), false);
    await clLoad();
  } catch(e) {
    clNote('⚠️ ' + errRu(e,'Не переименовался'), true);
  }
}

async function clDelete(name, bots) {
  if (!await askConfirm('Убрать кластер «' + name + '»? ' + (bots
      ? 'Боты (' + bots + ') останутся, но потеряют эту группу: сетевые '
        + 'рассылки по ней их больше не возьмут.'
      : 'Ботов в нём нет — уйдёт только имя.'))) return;
  try {
    const r = await api('/api/miniapp/cluster/' + encodeURIComponent(name), {method:'DELETE'});
    clNote('✅ Убран. Отвязано ботов: ' + Number(r.detached || 0), false);
    await clLoad();
  } catch(e) {
    clNote('⚠️ ' + errRu(e,'Не убрался'), true);
  }
}

function openNetRoleModal(botId, botName, curRole, curCluster) {
  NET_ROLE_BOT_ID = botId;
  document.getElementById('netRoleBotName').textContent = '@'+botName;
  document.getElementById('netRoleSel').value = curRole||'general';
  document.getElementById('netRoleErr').textContent = '';
  document.getElementById('netRoleMbg').classList.add('show');
  nrClusterMount(curCluster || '');
}

// Поле кластера создаётся из JS: монолиту index.html расти нельзя. Раньше
// окно меняло только роль, а сервер в той же правке ставил кластер
// «default» — группа бота молча терялась. Теперь кластер виден и выбирается
// из уже существующих имён, а не вписывается вслепую.
async function nrClusterMount(cur) {
  const sel = document.getElementById('netRoleSel');
  if (!sel) return;
  let box = document.getElementById('nrClusterField');
  if (!box) {
    box = document.createElement('div');
    box.id = 'nrClusterField';
    box.className = 'field';
    box.innerHTML = '<label>Кластер</label><select id="nrClusterSel" class="sel"></select>';
    const field = sel.closest('.field');
    if (field && field.parentNode) field.parentNode.insertBefore(box, field.nextSibling);
  }
  const pick = document.getElementById('nrClusterSel');
  if (!pick) return;
  pick.innerHTML = '<option value="">— оставить как есть —</option>'
    + (cur ? '<option value="' + esc(cur) + '">' + esc(cur) + ' (сейчас)</option>' : '');
  try {
    const d = await api('/api/miniapp/clusters');
    (d.clusters || []).forEach(c => {
      if (c.name === cur) return;
      const o = document.createElement('option');
      o.value = c.name;
      o.textContent = c.name + ' (' + c.bots + ')';
      pick.appendChild(o);
    });
  } catch(_) { /* список кластеров — подсказка; роль меняется и без него */ }
  pick.value = cur || '';
}

function closeNetRoleModal() { document.getElementById('netRoleMbg').classList.remove('show'); }

async function saveNetRole() {
  const role = document.getElementById('netRoleSel').value;
  const errEl = document.getElementById('netRoleErr');
  if (!NET_ROLE_BOT_ID) return;
  const cluster = (document.getElementById('nrClusterSel') || {}).value || '';
  const body = cluster ? {role, cluster} : {role};
  try {
    await api('/api/miniapp/bot/'+NET_ROLE_BOT_ID+'/role', {method:'PUT', body:JSON.stringify(body)});
    toast('✅ Роль изменена');
    closeNetRoleModal();
    openNetwork();
  } catch(e) { errEl.textContent = errRu(e,'Ошибка'); }
}

// ── Relay / Inbox ───────────────────────────────────────────────
async function openRelayMore() {
  if (!_RELAY_LIST_ARGS) return;
  await openRelay(_RELAY_LIST_ARGS[0], _RELAY_LIST_ARGS[1], true);
}

async function openRelay(botId, botName, keep) {
  _RELAY_LIST_ARGS = [botId, botName];
  RELAY_BOT_ID = botId;
  // При догрузке экран уже открыт: повторный push положил бы его в историю
  // второй раз (кнопка «назад» вела бы на тот же экран), а спиннер стёр бы
  // уже показанные диалоги.
  if (!keep) {
    txt('relay-title', '💬 Входящие · '+esc(botName||''));
    push('s-relay');
    txt('relay-toggle','');
    txt('relayList','<div class="spin-wrap"><div class="spin"></div></div>');
  }
  try {
    // Check relay_enabled status
    const bot = BOTS.find(b=>b.bot_id===botId)||CUR_BOT;
    const enabled = bot?.relay_enabled!==false;
    txt('relay-toggle', `<button class="btn ${enabled?'btn-o':'btn-p'}" style="flex:0 0 auto;padding:7px 14px;font-size:var(--fs-md)" onclick="toggleRelay(${botId},${!enabled})">${enabled?'⏸ Выкл':'▶ Вкл'}</button>`);
    // Страницы по СМЕЩЕНИЮ: у бота с тысячей написавших список обрывался на
    // пятидесятом молча, и диалог старше пятидесятого был недостижим вовсе.
    if (!keep) { RELAYS_ROWS = []; }
    const d = await api('/api/miniapp/bot/'+botId+'/relay/sessions?limit=50&offset='
                        + RELAYS_ROWS.length);
    RELAYS_ROWS = RELAYS_ROWS.concat(listOf(d,'sessions'));
    const sessions = RELAYS_ROWS;
    const relSesTotal = totalOf(d, sessions);
    if (!sessions.length) { txt('relayList', empty('💬','Нет диалогов','Пользователи ещё не написали')); return; }
    txt('relayList', sessions.map(s=>`
      <div class="row tap" onclick="openRelaySession(${s.id},'${escJs(s.name)}')">
        <div class="row-ico" style="background:var(--bg-blue-16)">💬</div>
        <div class="row-body">
          <div class="row-name">${s.username?'@'+esc(s.username):esc(s.name)}</div>
          <div class="row-val">${num(s.messages_count)} сообщений · ${ago(s.last_activity)}</div>
        </div>
        <div class="row-right chev">›</div>
      </div>
    `).join('') + moreBtn(sessions.length, relSesTotal, 'openRelayMore()'));
  } catch(e) { txt('relayList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openRelay', botId, botName)})); }
}

async function toggleRelay(botId, enable) {
  try {
    await api('/api/miniapp/bot/'+botId+'/relay/toggle', {method:'PUT', body:JSON.stringify({enabled:enable})});
    toast(enable?'▶ Relay включён':'⏸ Relay выключен');
    openRelay(botId, '');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openRelaySessionMore() {
  if (!_RELAY_ARGS) return;
  RELAY_OFFSET = RELAY_ROWS.length;
  await openRelaySession(_RELAY_ARGS[0], _RELAY_ARGS[1], true);
}

function retryRelaySession() {
  if (_RELAY_ARGS) openRelaySession(_RELAY_ARGS[0], _RELAY_ARGS[1], true);
}

async function openRelaySession(sessionId, name, keep) {
  _RELAY_ARGS = [sessionId, name];
  if (!keep) { RELAY_ROWS = []; RELAY_OFFSET = 0; txt('relaymsgs-title', '💬 '+esc(name)); push('s-relaymsgs'); }
  if (!keep) txt('relayMsgBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/relay/session/'+sessionId+'/messages?limit=100&offset='+RELAY_OFFSET);
    const _page = listOf(d,'messages');
    RELAY_ROWS = RELAY_OFFSET ? RELAY_ROWS.concat(_page) : _page;
    const msgs = RELAY_ROWS;
    const relTotal = totalOf(d, msgs);
    if (!msgs.length) { txt('relayMsgBody', empty('💬','Нет сообщений','')); return; }
    document.getElementById('relayMsgBody').innerHTML = msgs.map(m=>{
      const isOut = m.direction==='out';
      return `<div style="display:flex;flex-direction:column;align-items:${isOut?'flex-end':'flex-start'}">
        <div style="background:${isOut?'var(--bubble-out)':'var(--bubble-in)'};color:var(--text);border-radius:12px;padding:8px 12px;max-width:85%;font-size:var(--fs-base);word-break:break-word">${esc(m.text)}</div>
        <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${isOut?'↑ Отправлено':'↓ Получено'} ${ago(m.created_at)}</div>
      </div>`;
    }).join('') + moreBtn(msgs.length, relTotal, 'openRelaySessionMore()')
      + `<button class="btn btn-d" style="width:100%;margin-top:12px" onclick="closeRelaySession(${Number(sessionId)})">🗑 Закрыть диалог</button>`;
    // Scroll to bottom
    const el = document.getElementById('relayMsgBody');
    el.scrollTop = el.scrollHeight;
  } catch(e) { txt('relayMsgBody', errHtml(errRu(e), 'retryRelaySession()')); }
}

// «Закрыть диалог», как в боте: диалог удаляется вместе с перепиской, новое
// сообщение того же человека откроет новый.
async function closeRelaySession(sessionId) {
  if (!await askConfirm('Закрыть диалог? Переписка удалится. Если человек напишет снова, откроется новый диалог.')) return;
  try {
    await api('/api/miniapp/relay/session/'+sessionId, {method:'DELETE'});
    toast('🗑 Диалог закрыт');
    if (!_RELAY_ARGS || _RELAY_ARGS[0] !== sessionId || STACK.at(-1) !== 's-relaymsgs') return;
    back();
    RELAYS_ROWS = RELAYS_ROWS.filter(r => r.id !== sessionId);
    document.querySelectorAll('#relayList .row').forEach(r => {
      if ((r.getAttribute('onclick')||'').startsWith('openRelaySession('+sessionId+',')) r.remove();
    });
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось закрыть диалог')); }
}

// ── API Keys ────────────────────────────────────────────────────
async function revokeApiKey(keyId) {
  if (!await askConfirm('Отключить API ключ?')) return;
  try {
    await api('/api/miniapp/api_key/'+keyId, {method:'DELETE'});
    toast('🔑 Ключ отключён');
    openApiKeys();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function openApiKeyModal() {
  document.getElementById('ak-name').value='';
  const _akRo = document.getElementById('ak-readonly'); if (_akRo) _akRo.checked=false;
  document.getElementById('ak-err').textContent='';
  document.getElementById('ak-result').style.display='none';
  document.getElementById('ak-btns').style.display='flex';
  document.getElementById('ak-submit').disabled=false;
  document.getElementById('ak-submit').textContent='Создать';
  showModal('mo-apikey');
}

async function submitApiKeyCreate() {
  const name = document.getElementById('ak-name').value.trim()||'Mini App Key';
  const errEl = document.getElementById('ak-err');
  const btn = document.getElementById('ak-submit');
  btn.disabled=true; btn.textContent='⏳ Создание...';
  errEl.textContent='';
  try {
    const ro = document.getElementById('ak-readonly')?.checked;
    const r = await api('/api/miniapp/api_key',{method:'POST',body:JSON.stringify({name, scopes: ro ? ['read'] : ['read','write']})});
    _lastApiKey = r.key;
    document.getElementById('ak-key-display').textContent = r.key;
    document.getElementById('ak-result').style.display='block';
    document.getElementById('ak-btns').innerHTML='<button class="btn btn-p" onclick="closeModal(\'mo-apikey\');openApiKeys()" style="flex:1 1 auto;width:100%">✅ Готово</button>';
    toast('✅ API ключ создан');
    openApiKeys();
  } catch(e) { errEl.textContent=errRu(e); btn.disabled=false; btn.textContent='Создать'; }
}

function copyApiKey() {
  if (_lastApiKey) {
    copyToClipboard(_lastApiKey);
  }
}

// Разбор — тот же, что на сервере (`_ad_intel_inputs`): по пробелам, запятым
// и точкам с запятой, без повторов без учёта регистра. Считать иначе значит
// обещать не то число, которое проверит сервер.
function _adIntelList(raw) {
  const seen = new Set(), out = [];
  String(raw || '').split(/[\s,;]+/).forEach(x => {
    const v = x.trim();
    if (v && !seen.has(v.toLowerCase())) { seen.add(v.toLowerCase()); out.push(v); }
  });
  return out;
}

function adIntelCountCh() {
  const list = _adIntelList((document.getElementById('adIntelCh')||{}).value);
  const over = Math.max(0, list.length - AD_INTEL_BATCH);
  const btn = document.getElementById('adIntelBtn');
  txt('adIntelCount', !list.length ? ''
    : over ? 'Каналов в списке: ' + num(list.length) + ' · за раз принимается '
             + num(AD_INTEL_BATCH) + ', уберите ' + num(over)
    : 'Каналов в списке: ' + num(list.length));
  if (btn) {
    btn.disabled = !!over;
    btn.textContent = over ? 'Уберите ' + num(over) + ' ' + plural(over, 'канал', 'канала', 'каналов')
                           : '🚀 Запустить сканирование';
  }
}
