// Веса маршрутов роя (S3, network): то же, что «⚖️ Веса роутинга» в боте.
// Вес решает, с какой вероятностью пользователь из бота-входа попадёт в этот
// бот кластера. Окно строится здесь; имена ботов — данные, через esc().

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_nrt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_nrt"></div><div class="_nrb"></div></div>';
  bg.querySelector('#_nrt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._nrb'), close};
}

const fmt = w => Number(w || 0).toFixed(1).replace('.', ',');

function render(s, items) {
  if (!items.length) {
    s.body.innerHTML = '<div class="li-sub" style="white-space:normal">В рою нет ботов. Включите рой у бота кнопкой «В рой» — тогда у него появится вес.</div>';
    return;
  }
  s.body.innerHTML = '<div class="li-sub" style="white-space:normal;margin-bottom:8px">Вес решает, какая доля пользователей из бота-входа попадёт в бот своего кластера. 1 — обычный, 2 — вдвое больше, 0 — не получает.</div>'
    + items.map(it => '<div class="row" style="padding:8px 0;border-top:1px solid var(--sep);display:flex;gap:8px;align-items:center">'
      + '<div style="flex:1;min-width:0"><div class="row-name">' + esc(it.username ? '@' + it.username : (it.name || String(it.bot_id))) + '</div>'
      + '<div class="li-sub">' + esc(it.cluster) + ' · вес ' + fmt(it.weight) + ' · ' + Number(it.share || 0) + '% трафика</div></div>'
      + '<input class="inp _nrw" inputmode="decimal" maxlength="5" data-id="' + Number(it.bot_id) + '" value="' + fmt(it.weight) + '" aria-label="Вес" style="width:64px">'
      + '<button type="button" class="btn btn-s _nrs" data-id="' + Number(it.bot_id) + '">Сохранить</button></div>').join('')
    + '<button type="button" class="btn btn-o _nrr" style="width:100%;margin-top:10px">Сбросить все веса до 1</button>';
  s.body.querySelectorAll('._nrs').forEach(b => {
    b.onclick = async () => {
      const inp = s.body.querySelector('._nrw[data-id="' + b.dataset.id + '"]');
      try {
        const r = await api('/api/miniapp/network/routing/' + Number(b.dataset.id),
          {method: 'POST', body: JSON.stringify({weight: inp ? inp.value : ''})});
        toast('⚖️ Вес сохранён: ' + fmt(r.weight));
        render(s, r.items || []);
      } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось сохранить вес')); }
    };
  });
  s.body.querySelector('._nrr').onclick = async () => {
    try {
      const r = await api('/api/miniapp/network/routing/reset', {method: 'POST', body: '{}'});
      toast('⚖️ Веса сброшены — трафик делится поровну');
      render(s, r.items || []);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось сбросить веса')); }
  };
}

export async function openRoutingWeights() {
  const s = sheet('⚖️ Веса маршрутов');
  s.body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/network/routing');
    if (d.locked) {
      s.body.innerHTML = UI.alert({severity:'medium', title:'Веса маршрутов — с тарифа Enterprise',
        detail:'Маршруты работают и сейчас, настройка весов откроется после смены тарифа.',
        buttonHtml: UI.button('Тарифы и оплата', 'openBilling')});
      return;
    }
    render(s, d.items || []);
  } catch (e) { s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось загрузить веса')) + '</div>'; }
}
