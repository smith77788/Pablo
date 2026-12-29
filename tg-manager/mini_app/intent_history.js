// История целей навигатора (S3, intent_engine): то же, что «📜 История целей»
// и смена стратегии в боте. Карточка цели показывает прогноз сразу по всем
// четырём стратегиям, и выбрать можно по цифрам. Тексты целей и этапов —
// данные, выводятся через esc().

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_iht">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_iht"></div><div class="_ihb"></div></div>';
  const close = () => bg.remove();
  const setTitle = t => { bg.querySelector('#_iht').textContent = t; };
  setTitle(title);
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._ihb'), close, setTitle};
}

const SPIN = '<div class="spin-wrap"><div class="spin"></div></div>';

function fc(f) {
  if (!f) return '';
  return '⏱ ~' + f.minutes + ' мин · риск ' + f.risk + '% · успех ' + f.success + '%';
}

function renderList(s, d, prev) {
  s.setTitle('📜 История целей');
  if (d.locked) {
    s.body.innerHTML = UI.alert({severity:'medium', title:'Цели навигатора — с тарифа Starter',
      detail:'История целей и смена стратегии откроются после смены тарифа.',
      buttonHtml: UI.button('Тарифы и оплата', 'openBilling')});
    return;
  }
  const items = (prev || []).concat(d.items || []);
  if (!items.length) {
    s.body.innerHTML = '<div class="li-sub" style="white-space:normal">Целей пока нет. Опишите задачу словами и соберите план, или поставьте цель в боте.</div>';
    return;
  }
  s.body.innerHTML = (d.total > items.length
    ? '<div class="li-sub" style="margin-bottom:6px">Показано ' + items.length + ' из ' + d.total + '</div>' : '')
    + items.map(it => '<div class="row _iho" role="button" tabindex="0" data-id="' + Number(it.id)
      + '" style="padding:8px 0;border-top:1px solid var(--sep);cursor:pointer">'
      + '<div class="row-name">' + esc(it.type_label) + ' · ' + esc(it.status_label) + '</div>'
      + '<div class="li-sub" style="white-space:normal">' + esc(it.description.slice(0, 120)) + '</div>'
      + '<div class="li-sub">' + esc(it.strategy_label) + (it.forecast ? ' · ' + esc(fc(it.forecast)) : '')
      + (it.created_at ? ' · ' + esc(ago(it.created_at)) : '') + '</div></div>').join('')
    + (d.has_more ? '<button type="button" class="btn btn-s _ihm" style="width:100%;margin-top:8px">Показать ещё</button>' : '');
  const more = s.body.querySelector('._ihm');
  if (more) more.onclick = () => loadList(s, items);
  s.body.querySelectorAll('._iho').forEach(el => {
    el.onclick = () => openCard(s, Number(el.dataset.id));
  });
}

function renderCard(s, c) {
  s.setTitle('🎯 ' + c.type_label);
  const rows = (c.strategies || []).map(st => {
    const cur = st.strategy === c.strategy;
    return '<div style="display:flex;gap:8px;align-items:center;padding:6px 0;border-top:1px solid var(--sep)">'
      + '<div style="flex:1;min-width:0"><div class="row-name">' + esc(st.label) + (cur ? ' ✓' : '') + '</div>'
      + '<div class="li-sub">' + esc(fc(st)) + '</div></div>'
      + (c.editable && !cur ? '<button type="button" class="btn btn-o _ihs" data-s="' + esc(st.strategy) + '">Выбрать</button>' : '')
      + '</div>';
  }).join('');
  s.body.innerHTML = '<div class="li-sub" style="white-space:normal">' + esc(c.description) + '</div>'
    + '<div class="li-sub" style="margin-top:4px">' + esc(c.status_label) + '</div>'
    + (c.steps.length ? '<div class="row-name" style="margin-top:10px">Этапы</div>'
      + c.steps.map(t => '<div class="li-sub" style="white-space:normal">' + esc(t) + '</div>').join('') : '')
    + (c.risks.length ? '<div class="row-name" style="margin-top:10px">Риски</div>'
      + c.risks.map(t => '<div class="li-sub" style="white-space:normal">' + esc(t) + '</div>').join('') : '')
    + '<div class="row-name" style="margin-top:10px">Стратегии</div>' + rows
    + (c.editable ? '' : '<div class="li-sub" style="white-space:normal;margin-top:6px">Стратегию меняют до запуска цели.</div>')
    + '<button type="button" class="btn btn-s _ihback" style="width:100%;margin-top:10px">◀️ Ко всем целям</button>';
  s.body.querySelector('._ihback').onclick = () => loadList(s);
  s.body.querySelectorAll('._ihs').forEach(b => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        const r = await api('/api/miniapp/intents/' + Number(c.id) + '/strategy',
          {method: 'POST', body: JSON.stringify({strategy: b.dataset.s})});
        toast('Стратегия: ' + r.strategy_label);
        renderCard(s, r);
      } catch (e) { b.disabled = false; toast('⚠️ ' + errRu(e, 'Не удалось сменить стратегию')); }
    };
  });
}

async function openCard(s, id) {
  s.body.innerHTML = SPIN;
  try { renderCard(s, await api('/api/miniapp/intents/' + Number(id))); }
  catch (e) { s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось открыть цель')) + '</div>'; }
}

async function loadList(s, prev) {
  const have = prev || [];
  if (!have.length) s.body.innerHTML = SPIN;
  try { renderList(s, await api('/api/miniapp/intents?limit=50&offset=' + have.length), have); }
  catch (e) { s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось загрузить цели')) + '</div>'; }
}

export default async function openIntentHistory() {
  loadList(sheet('📜 История целей'));
}
