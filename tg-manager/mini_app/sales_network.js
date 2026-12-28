// «Сеть Infragram» для продавца: всё, что приводит покупателей из сети, на одном
// экране. Ручки — services/mini_app_sales_network.py. ES-модуль: грузится по
// кнопке «Сеть Infragram» на главной продаж. Имена — данные, только через esc().

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_snt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_snt"></div><div class="_snb"></div></div>';
  bg.querySelector('#_snt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._snb'), close};
}

const ITEMS = [
  ['in_search', '🛍 Покупатели находят вас в любом чате',
    'Человек пишет в любом чате «@{bot} пуховик до 5000» или «@{bot} сравни пуховик» — ' +
    'ваши товары в наличии попадают в список с кнопкой написать вашему менеджеру.'],
  ['published', '✅ Покупатели видят, что вам можно доверять',
    'Кто перешлёт ваше сообщение боту @{bot}, увидит число выполненных заказов и ' +
    'покупателей за полгода. Переписки и имена покупателей не видны никому.'],
  ['join_lead', '🤝 Заявка в канал становится клиентом',
    'Человеку, подавшему заявку в ваш канал или группу, менеджер пишет первым и ' +
    'спрашивает, что он ищет. Заявки одобряете вы, как раньше.'],
];

function render(box, d, reload) {
  const bot = esc(d.main_bot || 'бот');
  let h = '<div style="color:var(--hint);margin:0 2px 10px">Три способа получать покупателей ' +
    'из сети Infragram без рекламы. Каждый включается одной кнопкой и выключается так же.</div>';
  for (const [key, title, text] of ITEMS) {
    const on = !!d[key];
    h += '<div class="row" style="align-items:flex-start"><div class="row-body">' +
      '<div class="row-name">' + title + '</div>' +
      '<div class="row-val" style="white-space:normal">' + text.split('{bot}').join(bot) + '</div>' +
      '</div><button class="btn ' + (on ? 'btn-s' : 'btn-p') + '" data-k="' + key + '" data-on="' +
      (on ? '0' : '1') + '" style="min-width:96px">' + (on ? 'Выключить' : 'Включить') +
      '</button></div>';
  }
  if (d.published) {
    h += '<div class="sec">Ваша история продаж</div><div class="row"><div class="row-body">' +
      '<div class="row-val">За полгода выполнено заказов: ' + num(d.done) + ', покупателей: ' +
      num(d.buyers) + '</div></div></div>';
  }
  const link = 't.me/' + (d.main_bot || '') + '?start=seller';
  h += '<div class="sec">Строка для профиля и канала</div>' +
    '<div class="row"><div class="row-body"><div class="row-val" style="white-space:normal">' +
    'Проверить продавца: ' + esc(link) + '</div></div>' +
    '<button class="btn btn-s" data-copy="1">Копировать</button></div>';
  if (!(d.shops || []).length) {
    h += '<div class="ui-alert is-medium"><div class="ui-alert-body"><div class="ui-alert-title">' +
      'Чтобы вас находили, нужен менеджер продаж с ботом и товарами в наличии.</div></div></div>';
  } else {
    h += '<div class="sec">Менеджер в личке канала</div>' +
      '<div class="row-val" style="white-space:normal;margin:0 2px 6px">Подписчики пишут каналу ' +
      '«сколько стоит?» — отвечает ваш менеджер. В Telegram: канал → Управление каналом → ' +
      'Администраторы → добавьте бота менеджера и разрешите ему личные сообщения канала.</div>' +
      d.shops.map(s => '<div class="row"><div class="row-ico">🤖</div><div class="row-body">' +
        '<div class="row-name">' + esc(s.name) + '</div><div class="row-val">@' + esc(s.bot) +
        ' · в наличии: ' + num(s.products) + (s.products ? '' :
          ' · <span style="color:var(--red)">нечего показать в поиске</span>') +
        '</div></div></div>').join('');
  }
  box.innerHTML = h;
  box.querySelectorAll('button[data-k]').forEach(b => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        const r = await api('/api/miniapp/sales/infragram',
          {method: 'POST', body: JSON.stringify({key: b.dataset.k, on: b.dataset.on === '1'})});
        render(box, Object.assign({main_bot: d.main_bot}, r), reload);
        toast(b.dataset.on === '1' ? '✅ Включено' : 'Выключено');
      } catch (e) {
        b.disabled = false;
        toast('⚠️ ' + errRu(e));
      }
    };
  });
  const c = box.querySelector('button[data-copy]');
  if (c) c.onclick = () => copyToClipboard('Проверить продавца: ' + link, '📋 Скопировано');
}

export async function openSalesNetwork() {
  const s = sheet('🌐 Сеть Infragram');
  s.body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  const load = async () => {
    try {
      render(s.body, await api('/api/miniapp/sales/infragram'), load);
    } catch (e) {
      s.body.innerHTML = '<div class="ui-empty">' + esc(errRu(e, 'Не загрузилось')) + '</div>';
    }
  };
  await load();
}
