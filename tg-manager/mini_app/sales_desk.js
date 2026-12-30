// Пульт продаж: диалоги, которые бот-продавец передал человеку. То же, что
// кнопки «🙋 Взять диалог» / «↩️ Вернуть боту» и ответ на уведомление в боте
// (bot/handlers/sales_desk.py). ES-модуль: грузится по нажатию «Ждут живого
// человека» на главной продаж. Ручки — services/mini_app_sales_desk.py.
// Имена и тексты клиентов — данные, в разметку только через esc().


function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_sdt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_sdt"></div><div class="_sdb"></div></div>';
  bg.querySelector('#_sdt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._sdb'), close, open: () => bg.isConnected};
}

export function dialogPath(d) {
  return '/api/miniapp/sales/desk/' + encodeURIComponent(d.bot_id) + '/' + encodeURIComponent(d.chat_id);
}

async function post(path, body) {
  return api(path, {method: 'POST', body: JSON.stringify(body || {})});
}

function card(d, i) {
  const state = d.mine ? '🙋 у вас' : (d.taken ? '🙋 у команды' : '⏳ ждёт человека');
  return '<div class="card" style="padding:10px;margin:8px 0">'
    + '<div style="font-weight:600;overflow-wrap:anywhere">' + esc(d.client) + ' · ' + esc(d.bot) + '</div>'
    + '<div class="li-sub" style="margin:2px 0">' + esc(state) + '</div>'
    + (d.last ? '<div class="li-sub" style="white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0">«'
      + esc(d.last) + '»</div>' : '')
    + '<textarea class="inp _sdtxt" data-i="' + i + '" rows="2" maxlength="4000" '
    + 'placeholder="Ответ клиенту от имени бота" style="width:100%"></textarea>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
    + '<button type="button" class="btn btn-p _sdsend" data-i="' + i + '" style="flex:1 1 auto">Отправить</button>'
    + (d.mine ? '' : '<button type="button" class="btn btn-s _sdtake" data-i="' + i + '" style="flex:1 1 auto">🙋 Взять</button>')
    + '<button type="button" class="btn btn-s _sdback" data-i="' + i + '" style="flex:1 1 auto">↩️ Вернуть боту</button>'
    + '<button type="button" class="btn btn-s _sddraft" data-i="' + i + '" style="flex:1 1 auto">🎧 Черновик ответа</button>'
    + '</div></div>';
}

// Очередь по сгорающим деньгам (services/money_queue.py, №19). Порядок и все
// подписи приходят с сервера: соберёт их экран — и «оценка по среднему заказу»
// легко превратится в обещание, а на новой валюте бот и мини-апп скажут разное.
function queueBlock(q) {
  const rows = (q && q.rows) || [];
  if (!rows.length) return '';
  return '<div class="card" style="padding:10px;margin:8px 0">'
    + '<div style="font-weight:600">💸 Сначала самые дорогие минуты</div>'
    + '<div class="li-sub" style="white-space:normal;margin:2px 0 6px">' + esc(q.note) + '</div>'
    + rows.map((r, i) => '<div class="li-sub" style="white-space:normal;margin:4px 0">'
        + (i + 1) + '. ждёт ' + esc(r.wait)
        + (r.unknown
            ? ' · сумма неизвестна — в конце очереди, число не придумываем'
            : ' · сгорает ≈ ' + esc(r.burn) + ' за минуту · заказ ' + esc(r.value)
              + ' (' + esc(r.source) + ')')
        + (r.taken_by ? ' · 🙋 у человека' : '')
        + (r.summary ? '<div style="opacity:.8">«' + esc(r.summary) + '»</div>' : '')
        + '</div>').join('')
    + '</div>';
}

async function render(s) {
  s.body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try { d = await api('/api/miniapp/sales/desk'); } catch (e) { if (s.open()) s.body.innerHTML = '<div class="li-sub">⚠️ ' + esc(errRu(e)) + '</div>'; return; }
  if (!s.open()) return;
  // Очередь не обязана сойтись с пультом: её сбой не прячет сами диалоги.
  const q = await api('/api/miniapp/sales/desk/queue').catch(() => null);
  if (!s.open()) return;
  const rows = d.dialogs || [];
  const sh = d.shift || {};
  // Смена в командах продаж — как кнопка «Выйти на смену» в /team бота.
  const shift = sh.teams ? '<div class="card" style="padding:10px;margin:8px 0"><div class="li-sub" style="white-space:normal">'
    + (sh.on ? '🟢 Вы на смене: заявки приходят вам.' : '⚪ Вы не на смене: заявки вам не приходят.') + '</div>'
    + '<button type="button" class="btn btn-s _sdshift" style="width:100%;margin-top:6px">'
    + (sh.on ? '⏸ Уйти со смены' : '▶️ Выйти на смену') + '</button></div>' : '';
  if (!rows.length) {
    s.body.innerHTML = shift + queueBlock(q)
      + '<div class="li-sub" style="white-space:normal">✅ Сейчас никто не ждёт живого человека: '
      + 'все диалоги ведёт бот.</div>';
  } else s.body.innerHTML = shift + queueBlock(q)
    + '<div class="li-sub" style="white-space:normal">Бот молчит, пока диалог у человека. '
    + 'Без ответа диалог вернётся боту сам через ' + esc(String(d.auto_return_hours)) + ' ч.</div>'
    + rows.map(card).join('');
  const sb = s.body.querySelector('._sdshift');
  if (sb) sb.onclick = async () => {
    sb.disabled = true;
    try {
      await post('/api/miniapp/sales/desk/shift', {on: !sh.on});
      toast(sh.on ? 'Вы не на смене' : 'Вы на смене');
      if (s.open()) await render(s);
    } catch (e) { sb.disabled = false; toast('⚠️ ' + errRu(e, 'Не получилось')); }
  };
  const at = b => rows[Number(b.dataset.i)];
  const busy = async (b, fn) => { b.disabled = true; try { await fn(); } finally { b.disabled = false; } };
  s.body.querySelectorAll('._sdsend').forEach(b => {
    b.onclick = () => busy(b, async () => {
      const box = s.body.querySelector('._sdtxt[data-i="' + b.dataset.i + '"]');
      const text = (box?.value || '').trim();
      if (!text) { toast('⚠️ Напишите ответ клиенту'); return; }
      try { await post(dialogPath(at(b)) + '/reply', {text}); toast('✅ Ответ ушёл клиенту'); if (s.open()) await render(s); }
      catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось отправить')); }
    });
  });
  // Черновик по последней реплике клиента (services/voice_to_work.py, №21).
  // Раньше он приходил карточкой ТОЛЬКО в бот: человек за пультом в мини-аппе
  // слушал голосовое и писал ответ заново. Ручка ничего не отправляет —
  // черновик встаёт в поле ответа, а отправляет его человек сам.
  s.body.querySelectorAll('._sddraft').forEach(b => {
    b.onclick = () => busy(b, async () => {
      try {
        const d2 = await api(dialogPath(at(b)) + '/draft');
        if (d2.reason) { toast(d2.reason); return; }
        const box = s.body.querySelector('._sdtxt[data-i="' + b.dataset.i + '"]');
        if (box && d2.draft) {
          box.value = d2.draft;
          box.focus();
        }
        toast(d2.gist ? '🎧 ' + d2.gist : '🎧 Черновик готов — проверьте перед отправкой');
      } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось собрать черновик')); }
    });
  });
  s.body.querySelectorAll('._sdtake').forEach(b => {
    b.onclick = () => busy(b, async () => {
      try { await post(dialogPath(at(b)) + '/take'); toast('🙋 Диалог у вас: бот молчит'); if (s.open()) await render(s); }
      catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось забрать диалог')); }
    });
  });
  s.body.querySelectorAll('._sdback').forEach(b => {
    b.onclick = () => busy(b, async () => {
      try {
        const r = await post(dialogPath(at(b)) + '/return');
        toast(r.returned ? '↩️ Диалог снова ведёт бот' : 'Диалог уже у бота');
        if (s.open()) await render(s);
      } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось вернуть диалог')); }
    });
  });
}

export async function openSalesDesk() {
  await render(sheet('🙋 Ждут живого человека'));
}
