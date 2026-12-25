// Точка во все города Гео-сети: копия менеджера продаж в каждого бота Гео-сети без
// менеджера и ссылка с меткой города (services/geo_shop_network.py,
// ручка POST /api/miniapp/sales/persona/{pid}/geo_deploy). ES-модуль: грузится по
// нажатию «🌍 Во все города» в редакторе точки (screens/sales_manager.js).
// Названия городов и ботов — данные, в разметку только через esc().

// step: 0 — экран с городом-образцом; 1 — показать, куда уйдут копии; 2 — создать.
export async function geoDeploy(step, p) {
  const out = () => document.getElementById('spGeoOut');
  const ref = () => (document.getElementById('spGeoRef') || {}).value || '';
  const row = (x, extra) => '<div class="row"><div class="row-body"><div class="row-name">' +
    esc(x.city) + (x.username ? ' · @' + esc(x.username) : '') + '</div>' +
    (extra ? '<div class="row-val" style="overflow-wrap:anywhere">' + extra + '</div>' : '') +
    '</div></div>';
  if (step === 0) {
    _spScreen('s-salesgeo', '🌍 Точка во все города', '');
    push('s-salesgeo');
    document.getElementById('s-salesgeo-body').innerHTML =
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
      'Скопирую эту точку в каждого бота Гео-сети, у которого ещё нет менеджера: настройки, ' +
      'прайс, базу знаний, доставку и промокоды. В каждом боте заведу ссылку с меткой города — ' +
      'по ней сводка «Откуда клиенты» покажет заказы по городам.</div>' +
      '<label style="font-size:var(--fs-sm);color:var(--hint);display:block;margin:0 2px 4px">' +
      'Город в текстах этой точки (заменю на город бота)</label>' +
      '<input type="text" id="spGeoRef" class="inp" style="width:100%;margin-bottom:8px" ' +
      'placeholder="Например: Варшава" maxlength="100">' +
      '<button class="btn btn-p" style="width:100%" onclick="spGeoDeploy(1)">Показать города</button>' +
      '<div id="spGeoOut" style="margin-top:10px"></div>';
    return;
  }
  const o = out();
  if (!o) return;
  o.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/sales/persona/' + p.id + '/geo_deploy',
      { method: 'POST', body: JSON.stringify({ reference_city: ref().trim(), dry_run: step === 1 }) });
  } catch (e) { o.innerHTML = ''; toast(errRu(e, 'Ошибка')); return; }
  if (!out()) return;
  if (!d.bots) {
    o.innerHTML = '<div class="row"><div class="row-body"><div class="row-name">Ботов Гео-сети пока нет</div>' +
      '<div class="row-val">Создайте ботов по городам в Фабрике → Гео-сеть, затем вернитесь сюда.</div></div></div>';
    return;
  }
  let h = '';
  if (step === 1) {
    h += '<div class="sec">Копии появятся в ' + d.created.length + ' из ' + d.bots + ' ботов</div>' +
      d.created.map(x => row(x, esc(x.name))).join('');
  } else {
    h += '<div class="sec">✅ Создано копий: ' + d.created.length + '</div>' +
      d.created.map(x => row(x, x.link ? 'Ссылка для канала города: ' + esc(x.link) : '')).join('');
    if (d.failed.length)
      h += '<div class="sec">⚠️ Не получилось: ' + d.failed.length + '</div>' +
        d.failed.map(x => row(x, esc(x.reason))).join('');
  }
  if (d.skipped.length)
    h += '<div class="sec">Пропущено: ' + d.skipped.length + '</div>' +
      d.skipped.map(x => row(x, esc(x.reason))).join('');
  if (step === 1 && d.created.length)
    h += '<button class="btn btn-p" style="width:100%;margin-top:10px" onclick="this.disabled=true;spGeoDeploy(2)">Создать ' +
      d.created.length + ' ' + plural(d.created.length, 'копию', 'копии', 'копий') + '</button>';
  if (step === 2 && d.created.length)
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">Цены, адрес и часы у ' +
      'городов могут отличаться — поправьте их в каждой копии. Оплату в чате подключите в каждом ' +
      'боте отдельно. Для новых каналов Гео-сети вставьте {{BOT_LINK}} в первый пост — туда ' +
      'подставится ссылка на бота того же города.</div>';
  o.innerHTML = h;
}
