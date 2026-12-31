// Защита от накрутки/ботов — экран на карточке бота.
// Включается ОТДЕЛЬНО на каждого бота (по умолчанию выкл). Реагирует на резкий
// всплеск новых подписчиков; помечает/чистит накрученных. Самодостаточный экран.

let _fgBotId = null;
let _fgData = null;

const FG_MODES = [
  ['off', '⚪️ Выключена', 'Ничего не меняем — накрутка работает как есть.'],
  ['detect', '👁 Наблюдение', 'Только фиксируем всплеск и предупреждаем вас. Аудиторию не трогаем.'],
  ['protect', '🛡 Защита', 'Помечаем подписчиков всплеска и убираем их из аудитории рассылок и статистики.'],
  ['block', '⛔️ Блок', 'То же + подозрительным не даём ничего: ни автоответа, ни воронки, ни ИИ-менеджера.'],
];


async function openFloodGuard(botId) {
  _fgBotId = botId;
  _mountClassicScreen('s-floodguard','🛡 Защита от накрутки',()=>openFloodGuard(_fgBotId),{burger:true});
  push('s-floodguard');
  const body = document.getElementById('s-floodguard-body');
  // Обёртка с id должна быть прозрачна для правил канта (.sb-pass).
  if (body && !body.classList.contains('sb-pass')) {
    body.outerHTML = body.outerHTML.replace(
      'id="s-floodguard-body"', 'id="s-floodguard-body" class="sb-pass"');
  }
  const bodyEl = document.getElementById('s-floodguard-body');
  bodyEl.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    _fgData = await api('/api/miniapp/flood/' + botId);
    bodyEl.innerHTML = _fgRender(_fgData);
    fgLoadEpisodes();
  } catch (e) {
    // errHtml всегда даёт кнопку выхода; своя вёрстка ошибки оставляла
    // экран без единой кнопки, а таббар на подэкране скрыт.
    bodyEl.innerHTML = errHtml(errRu(e, 'Настройки защиты не загрузились'), 'openFloodGuard(' + JSON.stringify(botId) + ')');
  }
}

function _fgRender(d) {
  const cfg = (d && d.config) || { mode: 'off', threshold_per_min: 30 };
  const ep = d && d.episode;
  const suspects = (d && d.suspect_count) || 0;
  let h = '';

  const on = cfg.mode && cfg.mode !== 'off';

  // Короткий статус-баннер: включена/выключена
  h += '<div style="padding:10px 12px;border-radius:10px;margin-bottom:10px;background:' +
    (on ? 'rgba(52,211,153,.10)' : 'var(--bg2)') + '">' +
    '<b>' + (on ? '🛡 Защита включена' : '⚪️ Защита выключена') + '</b>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">' +
    (on ? 'Бот под наблюдением. Обычные подписчики не затрагиваются — реагируем только на резкий всплеск.'
        : 'Ничего не меняется. Если вы намеренно используете накрутку для продвижения — так и оставьте.') +
    '</div></div>';

  // «Как это работает» — раскрывающийся блок, чтобы не пугать простыней текста
  h += '<details style="margin-bottom:12px;background:var(--bg2);border-radius:10px;padding:8px 12px">' +
    '<summary style="cursor:pointer;font-weight:500">❓ Как это работает и что выбрать</summary>' +
    '<div style="font-size:var(--fs-md);color:var(--hint);margin-top:8px;line-height:1.5">' +
    '<p>Защита ловит <b>накрутку по скорости</b>: если на бота вдруг подписывается ' +
    'намного больше людей в минуту, чем обычно, — это почти всегда боты. Такой всплеск ' +
    'нельзя «замаскировать под живого», поэтому обойти защиту, в отличие от проверки по ' +
    'аватаркам и именам, нельзя.</p>' +
    '<p><b>Настраивается на каждого бота отдельно</b> — можно защитить рабочего бота с ' +
    'клиентами и оставить открытым бота, которого вы продвигаете накруткой.</p>' +
    '<p><b>Что выбрать:</b><br>' +
    '• Продвигаете бота накруткой ради выдачи → <b>Выключена</b>.<br>' +
    '• Хотите просто видеть атаки → <b>Наблюдение</b>.<br>' +
    '• Бот с живой аудиторией и рассылками → <b>Защита</b> (рекомендуем).<br>' +
    '• Идёт жёсткая атака, нужно отсечь всё → <b>Блок</b>.</p>' +
    '<p><b>Что значит «накрученный» подписчик:</b> он остаётся в базе, но исключается из ' +
    'аудитории рассылок и статистики — реклама и цепочки на него не тратятся. В режиме ' +
    '«Блок» ему вдобавок не отвечает ни автоответчик, ни воронка, ни ИИ-менеджер.</p>' +
    '<p>Пометки полностью обратимы кнопкой «Снять флаги» — если вдруг под раздачу попали ' +
    'живые люди.</p>' +
    '</div></details>';

  // Статус атаки / счётчик
  if (ep) {
    h += '<div style="padding:10px 12px;background:rgba(248,113,113,.10);border-radius:10px;margin-bottom:10px">' +
      '<div style="color:var(--red);font-weight:600">⚠️ Прямо сейчас идёт всплеск</div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">Пик: ' +
      esc(String(ep.peak_per_min || 0)) + ' новых/мин · помечено в этой атаке: ' +
      esc(String(ep.suspected_count || 0)) + '. Можно «Заблокировать волну» и «Очистить» ниже.</div></div>';
  }
  h += '<div style="display:flex;gap:8px;margin-bottom:14px">' +
    '<div style="flex:1;padding:10px;background:var(--bg2);border-radius:10px">' +
    '<div style="font-size:20px;font-weight:600">' + suspects + '</div>' +
    '<div style="font-size:var(--fs-xs);color:var(--hint)">помечено накрученными (вне рассылок)</div></div></div>';

  // Режим
  h += '<div class="sec">1. Режим защиты</div>';
  h += FG_MODES.map(m => {
    const rec = (m[0] === 'protect') ? ' <span style="color:var(--accent);font-size:var(--fs-xs)">рекомендуем</span>' : '';
    return '<label style="display:flex;gap:10px;align-items:flex-start;padding:9px;border-radius:8px;' +
      'background:var(--bg2);margin-bottom:6px;cursor:pointer">' +
      '<input type="radio" name="fg_mode" value="' + m[0] + '"' + (cfg.mode === m[0] ? ' checked' : '') +
      ' style="margin-top:3px">' +
      '<div><div style="font-weight:500">' + esc(m[1]) + rec + '</div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(m[2]) + '</div></div></label>';
  }).join('');

  // Порог
  h += '<div class="sec">2. Порог срабатывания</div>';
  h += '<div class="field"><label>Сколько новых подписчиков в минуту считать всплеском</label>' +
    '<input type="number" id="fg_threshold" min="1" value="' + (parseInt(cfg.threshold_per_min, 10) || 30) + '">' +
    '<div class="field-note">Ставьте чуть выше вашего обычного притока.<br>' +
    '• Небольшой бот (до сотен подписчиков в день): <b>20–40</b>.<br>' +
    '• Активный/крупный бот: <b>80–150</b>.<br>' +
    'Слишком низкий порог → под подозрение попадёт живой рост; слишком высокий → ' +
    'часть накрутки проскочит. Начните с 30 и подстройте по факту.</div></div>';

  // Restrict Bot Usage — жёсткая заморозка неподтверждённых при всплеске.
  // Отдельно от режима выше: там метки для аудитории, здесь бот вообще не
  // отвечает неподтверждённому человеку (включая реакцию на /start).
  h += '<div class="sec">3. Жёсткая заморозка (Restrict Bot Usage)</div>';
  h += '<label style="display:flex;gap:10px;align-items:flex-start;padding:9px;border-radius:8px;' +
    'background:var(--bg2);margin-bottom:6px;cursor:pointer">' +
    '<input type="checkbox" id="fg_rbu"' + (cfg.rbu_enabled ? ' checked' : '') + ' style="margin-top:3px">' +
    '<div><div style="font-weight:500">⛔️ Замораживать неподтверждённых при всплеске</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint)">Пока идёт всплеск /start, человек, ещё не ' +
    'доказавший, что он живой (обычное сообщение, не /start), не получает от бота ничего — ни ответа ' +
    'на /start, ни ссылок. Доказал — размораживается навсегда.</div></div></label>';
  h += '<label style="display:flex;gap:10px;align-items:flex-start;padding:9px;border-radius:8px;' +
    'background:var(--bg2);margin-bottom:6px;cursor:pointer">' +
    '<input type="checkbox" id="fg_rbu_blank"' + (cfg.rbu_blank_description ? ' checked' : '') + ' style="margin-top:3px">' +
    '<div><div style="font-weight:500">🙈 Скрывать описание бота при всплеске</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint)">На время всплеска описание бота гасится и ' +
    'возвращается после. Внимание: описание в Telegram общее, поэтому на время всплеска его не увидят ' +
    'и живые новички.</div></div></label>';

  h += '<button class="btn btn-p" style="width:100%;margin:6px 0 6px" onclick="fgSave()">💾 Сохранить настройки</button>';
  h += '<button class="btn btn-s" style="width:100%;margin:0 0 4px" onclick="fgApplyAll()">📋 Применить эти настройки ко всем ботам</button>';
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 18px">Тот же режим и порог встанут на каждого вашего бота — не нужно открывать их по одному.</div>';

  // Быстрые действия
  h += '<div class="sec">4. Быстрая очистка и блок</div>';
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
    'Если атака уже прошла или защита была выключена — пометьте и уберите накрученных вручную.</div>';
  h += '<div style="display:flex;gap:8px;margin-bottom:4px">' +
    '<input type="number" id="fg_minutes" min="1" value="10" class="inp" style="flex:1" placeholder="минут">' +
    '<button class="btn btn-s" style="flex:2" onclick="fgFlagRecent()">🚫 Заблокировать волну</button></div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">Пометит всех, кто подписался за указанное число минут ' +
    '(например, за время атаки). Их можно потом «Очистить».</div>';
  h += '<button class="btn btn-s" style="width:100%;margin-bottom:4px" onclick="fgPurge(false)">🧹 Очистить накрученных — мягко</button>';
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">Убирает помеченных из аудитории рассылок. Строки остаются — можно вернуть кнопкой ниже.</div>';
  h += '<button class="btn btn-s" style="width:100%;color:var(--red);margin-bottom:4px" onclick="fgPurge(true)">🗑 Удалить накрученных — безвозвратно</button>';
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">Полностью удаляет помеченных из базы бота. Отменить нельзя.</div>';
  h += '<button class="btn btn-s" style="width:100%;margin-bottom:20px" onclick="fgUnflag()">↩️ Снять все флаги (вернуть в аудиторию)</button>';
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 24px">Используйте, если защита пометила живых людей — снимает флаг «накрутка» со всех и возвращает их в аудиторию.</div>';
  h += '<div id="fgEpisodes" class="lst"></div>';
  return h;
}

// История всплесков.
//
// Экран показывал ТОЛЬКО идущий сейчас эпизод: закончился всплеск — и он
// исчезал совсем. А решение «включать ли защиту» принимается именно по
// прошлым всплескам: один случайный пик и три пика за неделю требуют разного.
async function fgLoadEpisodes(days) {
  const box = document.getElementById('fgEpisodes');
  if (!box) return;
  if (days) window._FGE_DAYS = Number(days) || 30;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/flood/' + _fgBotId + '/episodes?days='
      + (window._FGE_DAYS || 30));
    const seg = UI.segmented([{value:'7',label:'7 дней'},{value:'30',label:'30 дней'},
      {value:'90',label:'90 дней'}], String(d.days || 30), 'fgLoadEpisodes');
    let h = '<div class="sec">📈 Что уже было</div>' + seg;
    if (!(d.rows || []).length) {
      h += '<div class="lst-more-note">За ' + num(d.days) + ' дн. всплесков не '
        + 'записано. ' + esc(d.note || '') + '</div>';
      box.innerHTML = h;
      return;
    }
    h += (d.rows || []).map(r => {
      const when = r.started_at ? new Date(r.started_at) : null;
      const at = (when && !isNaN(when))
        ? when.toLocaleString('ru-RU', {dateStyle:'short', timeStyle:'short'}) : '';
      const live = r.status === 'active';
      return '<div class="row"><div class="row-ico" style="background:var(--bg-orange-16)">'
        + (live ? '🔥' : '📈') + '</div><div class="row-body">'
        + '<div class="row-name">' + (live ? 'Идёт сейчас · ' : '') + esc(at)
        + ' · пик ' + num(r.peak_per_min) + '/мин</div>'
        + '<div class="row-val">' + esc(r.words)
        + (r.length_min ? ' · длился ' + num(r.length_min) + ' мин' : '')
        + '</div></div></div>';
    }).join('');
    h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
    box.innerHTML = h;
  } catch(e) {
    // Пустое место читалось бы как «всплесков не было».
    box.innerHTML = errHtml('История всплесков не прочиталась: ' + errRu(e),
      'fgLoadEpisodes()');
  }
}

async function fgSave() {
  try {
    await api('/api/miniapp/flood/' + _fgBotId,
      { method: 'PATCH', body: JSON.stringify(_fgFormValues()) });
    toast('Сохранено ✅');
    openFloodGuard(_fgBotId);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось, попробуйте ещё раз')); }
}

async function fgFlagRecent() {
  const minutes = parseInt((document.getElementById('fg_minutes') || {}).value || '10', 10) || 10;
  // window.confirm во встроенном браузере Telegram часто блокируется: диалог не
  // показывался, вызов возвращал false — и кнопка просто не срабатывала.
  // Сколько людей попадёт под пометку — С СЕРВЕРА и тем же условием, которым
  // работает сама пометка: на окне в 10 минут под неё попадало и трое, и три
  // тысячи, а подтверждение называло только минуты. Пометка исключает людей
  // из рассылок и открывает кнопку «удалить безвозвратно».
  let _fw = null;
  try {
    _fw = await api('/api/miniapp/flood/' + _fgBotId + '/recent?minutes=' + minutes);
  } catch (e) { _fw = null; }
  const _wn = _fw ? Number(_fw.would_flag || 0) : null;
  if (_wn === 0) { toast('ℹ️ За последние ' + minutes + ' мин никто не присоединился'); return; }
  if (!await askConfirm(_wn != null
      ? ('Пометить накрученными ' + num(_wn) + ' ' + plural(_wn, 'подписчика', 'подписчиков', 'подписчиков')
         + ', присоединившихся за последние ' + minutes + ' мин?\n\nОни перестанут получать рассылки, и их можно будет удалить одной кнопкой.')
      : ('Пометить всех, кто присоединился за последние ' + minutes + ' мин, как накрученных?'))) return;
  try {
    const r = await api('/api/miniapp/flood/' + _fgBotId + '/flag-recent',
      { method: 'POST', body: JSON.stringify({ minutes: minutes }) });
    toast('Помечено: ' + (r.flagged || 0));
    openFloodGuard(_fgBotId);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось, попробуйте ещё раз')); }
}

// Подтверждение называет, скольких затронет: «удалить безвозвратно» без
// числа подписывает владельца на неизвестный объём. Ноль — нечего и спрашивать.
function _fgPurgeText(hard, n) {
  const who = n > 0 ? (n + ' ' + plural(n, 'накрученного подписчика', 'накрученных подписчика', 'накрученных подписчиков')) : 'накрученных подписчиков';
  return hard ? 'Удалить ' + who + ' БЕЗВОЗВРАТНО?' : 'Убрать ' + who + ' из аудитории (мягко, можно вернуть)?';
}
async function fgPurge(hard) {
  const n = Number((_fgData && _fgData.suspect_count) || 0);
  if (_fgData && _fgData.suspect_count != null && n === 0) { toast('ℹ️ Помеченных как накрутка нет'); return; }
  const msg = _fgPurgeText(hard, n);
  if (!await askConfirm(msg)) return;
  try {
    const r = await api('/api/miniapp/flood/' + _fgBotId + '/purge',
      { method: 'POST', body: JSON.stringify({ hard: !!hard }) });
    toast('Обработано: ' + (r.purged || 0));
    openFloodGuard(_fgBotId);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось, попробуйте ещё раз')); }
}

async function fgUnflag() {
  // Снятие флагов называет своё число тем же счётчиком, которым подписана
  // чистка: «со всех подписчиков» без числа читается как «со всей аудитории».
  const _un = Number((_fgData && _fgData.suspect_count) || 0);
  if (_fgData && _fgData.suspect_count != null && _un === 0) {
    toast('ℹ️ Помеченных как накрутка нет — снимать нечего'); return;
  }
  if (!await askConfirm(_fgData && _fgData.suspect_count != null
      ? ('Снять флаг «накрутка» с ' + num(_un) + ' ' + plural(_un, 'подписчика', 'подписчиков', 'подписчиков') + '?')
      : 'Снять флаги «накрутка» со всех подписчиков этого бота?')) return;
  try {
    const r = await api('/api/miniapp/flood/' + _fgBotId + '/unflag', { method: 'POST', body: '{}' });
    toast('Снято флагов: ' + (r.unflagged || 0));
    openFloodGuard(_fgBotId);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось, попробуйте ещё раз')); }
}

// Режим и порог настраивались на каждого бота по отдельности: при десятке
// ботов владелец открывал экран десять раз. Здесь те же значения уходят на все
// боты через тот же проверенный по владельцу PATCH.
function _fgFormValues() {
  const modeEl = document.querySelector('input[name="fg_mode"]:checked');
  return {
    mode: modeEl ? modeEl.value : 'off',
    threshold_per_min: parseInt((document.getElementById('fg_threshold') || {}).value || '30', 10) || 30,
    rbu_enabled: !!(document.getElementById('fg_rbu') || {}).checked,
    rbu_blank_description: !!(document.getElementById('fg_rbu_blank') || {}).checked,
  };
}

async function fgApplyAll() {
  const v = _fgFormValues();
  let bots = [];
  try { const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT); bots = (d && d.bots) || d || []; }
  catch (e) { toast('⚠️ ' + errRu(e, 'Боты не загрузились')); return; }
  if (!Array.isArray(bots) || !bots.length) { toast('Нет ботов'); return; }
  const label = (FG_MODES.find(m => m[0] === v.mode) || ['', v.mode])[1];
  if (!await askConfirm('Поставить «' + label + '», порог ' + v.threshold_per_min +
      '/мин на всех ботов (' + bots.length + ')?')) return;
  let ok = 0, fail = 0;
  for (const b of bots) {
    const id = b.bot_id != null ? b.bot_id : b.id;
    if (id == null) { fail++; continue; }
    try {
      await api('/api/miniapp/flood/' + encodeURIComponent(id),
        { method: 'PATCH', body: JSON.stringify(v) });
      ok++;
    } catch (_) { fail++; }
  }
  toast(fail ? ('Готово: ' + ok + ', не получилось: ' + fail) : ('Применено ко всем ботам: ' + ok + ' ✅'));
  openFloodGuard(_fgBotId);
}
