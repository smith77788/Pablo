// Обещания по всем клиентам: «пришлём счёт до пятницы», «оплачу в
// понедельник». Реестр живёт в services/crm_promises, а показывался только
// внутри карточки одного клиента: владелец с сотней клиентов так не узнаёт,
// где горит. Данные даёт services/mini_app_promises.
//
// Текст обещания — слова человека из переписки, то есть ДАННЫЕ: он проходит
// через esc(), как и имя клиента.

let _PR_WHO = '';   // '', 'us' или 'client' — чей срез показан

function _prWhoChip(key, label, on) {
  return '<span class="chip' + (on ? ' on' : '') + '" role="button" tabindex="0" '
    + 'onclick="promisesWho(\'' + key + '\')">' + label + '</span>';
}

function _prRow(p) {
  const days = Number(p.overdue_days);
  const late = p.broken
    ? '<span style="color:var(--danger)">🔥 просрочено' + (days > 0 ? ' на ' + num(days) + ' дн.' : ' сегодня') + '</span>'
    : (p.status === 'check' ? '<span style="color:var(--hint)">проверьте срок</span>'
                            : '<span style="color:var(--hint)">' + (p.due_at ? 'срок ' + esc(dt(p.due_at)) : 'без срока') + '</span>');
  const open = p.contact_id
    ? ' <button class="btn btn-s" onclick="openContactTimeline(\'' + esc(p.contact_id) + '\')">Карточка</button>'
    : '';
  const id = Number(p.id);
  // Закрывает обещание человек: автозакрытия в реестре нет нарочно.
  // «Проверьте срок» — разбор ИИ, и подтвердить его тоже может только владелец.
  const acts = (p.status === 'check'
      ? ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'open\')">Срок верен</button>'
      : '')
    + ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'done\')">Сделано</button>'
    + ' <button class="btn btn-s" onclick="promiseSet(' + id + ', \'cancelled\')">Снять</button>';
  // Откуда обещание взялось. «Нашёл ИИ» — не придирка, а право владельца не
  // верить на слово: рядом стоит цитата из переписки, по которой видно, на
  // чём ИИ основал обещание. Цитата — слова человека, то есть данные.
  const basis = (p.source === 'ai')
    ? '<div class="row-val" style="white-space:normal;color:var(--hint)">🤖 нашёл ИИ в переписке'
      + (p.quote ? ': «' + esc(String(p.quote).slice(0, 160)) + '»' : ' — цитаты не сохранилось')
      + '</div>'
    : '<div class="row-val" style="color:var(--hint)">✍️ записано руками</div>';
  return '<div class="row"><div class="row-body">'
    + '<div class="row-name">' + (p.ours ? '🫱 Мы — ' : '🫲 Клиент — ') + esc(p.name) + '</div>'
    + '<div class="row-val" style="white-space:normal">' + esc(String(p.text || '').slice(0, 200)) + '</div>'
    + basis
    + '<div class="row-val">' + late + open + acts + '</div>'
    + '</div></div>';
}

async function promiseSet(id, status) {
  try {
    await api('/api/miniapp/promises/' + Number(id) + '/status',
      {method: 'POST', body: JSON.stringify({status: status})});
    toast(status === 'done' ? '✅ Обещание закрыто'
        : (status === 'cancelled' ? '✅ Обещание снято' : '✅ Срок подтверждён'));
  } catch (e) {
    // Молча «обновить список» нельзя: владелец решит, что сделано, а оно нет.
    toast('⚠️ ' + errRu(e));
  }
  return loadPromises();
}

async function promisesWho(who) {
  _PR_WHO = (_PR_WHO === who) ? '' : who;
  return loadPromises();
}

async function openPromises() {
  push('s-promises');
  await loadPromises();
}

async function loadPromises() {
  const box = document.getElementById('prBody');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    // Срез всегда в одном и том же месте запроса, даже когда он пустой: путь,
    // склеенный по условию, нельзя сопоставить с ручкой — ни глазами, ни
    // храповиком tests/test_a_sent_filter_is_a_read_filter.py. Пустое значение
    // ручка понимает как «без среза».
    const d = await api('/api/miniapp/promises?who=' + encodeURIComponent(_PR_WHO));
    const items = d.items || [];
    const chips = '<div style="padding:0 16px 8px">'
      + _prWhoChip('us', '🫱 Наши', _PR_WHO === 'us') + ' '
      + _prWhoChip('client', '🫲 Клиентов', _PR_WHO === 'client')
      + '</div>';
    if (!items.length) {
      // Пусто под срезом и пусто вообще — разные вещи, и говорить об этом
      // надо разными словами: иначе «обещаний нет» прозвучит про всех.
      box.innerHTML = chips + empty('🤝',
        _PR_WHO ? 'В этом срезе обещаний нет' : 'Обещаний пока нет',
        _PR_WHO
          ? 'Снимите срез, чтобы увидеть остальные обещания.'
          : 'Обещания появляются сами: ИИ читает переписку и вылавливает «пришлём счёт до пятницы» или «оплачу в понедельник». Можно добавить и руками — в карточке клиента.');
      return;
    }
    const head = d.broken
      ? '<div style="margin:0 16px 8px;padding:8px 10px;border-radius:10px;background:var(--bg2);font-size:var(--fs-sm)">'
        + '🔥 Просрочено: ' + num(d.broken) + (d.broken_ours ? ', из них наших ' + num(d.broken_ours) : '')
        + '. Клиенту отсюда ничего не уходит: напомнить или снять обещание можете только вы.</div>'
      : '';
    const tail = d.more
      ? '<div style="padding:8px 16px;color:var(--hint);font-size:var(--fs-sm)">Показаны первые '
        + num(d.show) + ' — закройте лишние, и список станет короче.</div>'
      : '';
    box.innerHTML = chips + head
      + items.map(function (p) { return _prRow(p); }).join('')
      + tail;
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'loadPromises()');
  }
}
