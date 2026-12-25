// ── «Мои кнопки» на экранах модулей (часть «🧩 Конструктора») ──────────────
// Владелец ставит на любой экран свои кнопки: переход в другой модуль,
// быстрое действие или запуск своей цепочки конструктора. Кнопки идут
// полоской под шапкой экрана; правка — кнопкой «✏️» в полоске, а на пустом
// экране — пунктом «Настройки» в меню Telegram (⋮), который ведёт сюда же.
//
// Каталог и подписи — с сервера (services/screen_panels.py). Переход
// нажимает настоящую плитку раздела, поэтому ведёт туда же, куда плитка.
'use strict';

let MPN = null;

// Состояние и помощники — внутри одной функции: в странице остаются только
// имена четырёх точек входа (бюджет первого открытия, tests/test_miniapp_lazy.py).
function _mpS() {
  if (MPN) return MPN;
  const S = {data: null, loading: null, sid: '', draft: []};
  S.load = () => {
    if (S.data) return Promise.resolve(S.data);
    if (!S.loading) {
      S.loading = api('/api/miniapp/screen_panels').then(d => {
        S.data = (d && d.panels && d.catalog) ? d : {panels: {}, catalog: {tiles: [], actions: [], flows: [], max: 8}};
        try { localStorage.setItem('mpHas', Object.keys(S.data.panels).length ? '1' : ''); } catch (_) {}
        return S.data;
      }).catch(() => null).finally(() => { S.loading = null; });
    }
    return S.loading;
  };
  S.tile = label => Array.from(document.querySelectorAll('#s-more .mgmt-tile'))
    .find(t => ((t.querySelector('.mgmt-tile-lbl') || {}).textContent || '').trim() === label) || null;
  S.label = b => {
    const c = (S.data || {}).catalog || {};
    if (b.kind === 'tile') {
      const t = S.tile(b.key), ico = t ? ((t.querySelector('.mgmt-tile-ico') || {}).textContent || '').trim() : '';
      return t ? (ico ? ico + ' ' : '') + b.key : '';
    }
    if (b.kind === 'action') return ((c.actions || []).find(a => a.key === b.key) || {}).label || '';
    if (b.kind === 'flow') { const f = (c.flows || []).find(f => Number(f.key) === Number(b.key)); return f ? '▶️ ' + f.label : ''; }
    return '';
  };
  S.list = sid => ((S.data || {}).panels[sid] || []).filter(b => S.label(b));
  S.render = sid => {
    const scr = document.getElementById(sid);
    if (!scr || !S.data) return;
    let strip = scr.querySelector(':scope > .mp-strip');
    const list = S.list(sid);
    if (!list.length) { if (strip) strip.remove(); return; }
    if (!strip) {
      strip = document.createElement('div');
      strip.className = 'filter-chips mp-strip';
      strip.style.cssText = 'display:flex;gap:6px;overflow-x:auto;padding:6px 16px;flex-wrap:nowrap';
      let after = scr.querySelector(':scope > .hdr');
      if (after && after.nextElementSibling && after.nextElementSibling.classList.contains('mod-tabs')) after = after.nextElementSibling;
      if (after) after.after(strip); else scr.prepend(strip);
    }
    strip.innerHTML = list.map((b, i) =>
      `<span class="chip" role="button" tabindex="0" onclick="mpRun(${i})">${esc(S.label(b))}</span>`).join('') +
      '<span class="chip" role="button" tabindex="0" onclick="mpEdit()" aria-label="Настроить кнопки экрана">✏️</span>';
  };
  // Быстрые действия: ключи — services/screen_panels.QUICK_ACTIONS.
  S.action = key => {
    const later = f => setTimeout(f, 350);
    switch (key) {
      case 'new_deal': openDeals(); later(() => openDealModal(null)); break;
      case 'new_contact': openCRM(); later(() => openCrmContactModal()); break;
      case 'inbox': openInbox(true); break;
      case 'add_bot': openBotAddModal(); break;
      case 'add_account': openAccImportModal(); break;
      case 'new_operation': openOpCreate(); break;
      case 'mass_publish': openMassPub(); break;
      case 'new_flow': openFlows(); later(() => flw('flwNewSheet')); break;
      default: toast('⚠️ Действие недоступно');
    }
  };
  S.sheet = () => {
    const c = S.data.catalog, title = (document.querySelector('#' + S.sid + ' .hdr-title') || {}).textContent || 'экран';
    const ch = (op, i, txt2, aria) => `<span class="chip" role="button" tabindex="0" onclick="mpEd('${op}',${i})" aria-label="${aria}">${txt2}</span>`;
    const cur = S.draft.length ? '<div class="lst">' + S.draft.map((b, i) =>
      `<div class="li"><div class="row-body"><div class="row-name">${esc(S.label(b) || '—')}</div></div>` +
      ch('up', i, '↑', 'Выше') + ch('down', i, '↓', 'Ниже') + ch('drop', i, '✕', 'Убрать') + '</div>').join('') + '</div>'
      : '<div class="li-sub wrap" style="margin-bottom:8px">Своих кнопок на этом экране пока нет.</div>';
    const has = (k, key) => S.draft.some(b => b.kind === k && String(b.key) === String(key));
    const add = (kind, items, lab) => items.filter(x => !has(kind, x.key)).map(x =>
      `<span class="chip" role="button" tabindex="0" onclick="mpEd('add',0,'${kind}','${escJs(String(x.key))}')">${esc(lab(x))}</span>`).join(' ');
    const secs = {};
    (c.tiles || []).forEach(t => { (secs[t.section] = secs[t.section] || []).push(t); });
    const row = h => `<div style="display:flex;flex-wrap:wrap;gap:6px">${h}</div>`;
    const html = `<div class="li-sub wrap" style="margin-bottom:10px">Кнопки появятся под шапкой экрана «${esc(title.trim())}». Не больше ${Number(c.max) || 8}.</div>` + cur +
      `<div class="sec">⚡ Быстрые действия</div>` + row(add('action', c.actions || [], a => a.label)) +
      ((c.flows || []).length ? `<div class="sec">🧩 Мои цепочки</div>` + row(add('flow', c.flows, f => '▶️ ' + f.label)) : '') +
      `<div class="sec">↗️ Переходы в модули</div>` + Object.keys(secs).map(s =>
        `<div class="li-sub" style="margin:6px 0 4px">${esc(s)}</div>` + row(add('tile', secs[s], t => t.key))).join('') +
      `<div style="display:flex;gap:8px;margin-top:14px"><button class="btn btn-p" style="flex:1" onclick="mpEd('save',0)">Сохранить</button>
         <button class="btn btn-s" onclick="mpEd('reset',0)">Вернуть как было</button></div>`;
    let el = document.getElementById('mpSheet');
    if (!el) {
      el = document.createElement('div');
      el.id = 'mpSheet';
      el.style.cssText = 'position:fixed;inset:0;z-index:9000;display:flex;align-items:flex-end;justify-content:center;background:rgba(0,0,0,.5)';
      el.addEventListener('click', e => { if (e.target === el) el.remove(); });
      document.body.appendChild(el);
    }
    el.innerHTML = `<div role="dialog" aria-modal="true" style="background:var(--bg2);border-radius:20px 20px 0 0;width:100%;max-width:520px;max-height:86vh;overflow:auto;padding:16px">
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px"><div class="modal-title" style="flex:1;margin:0">🧩 Мои кнопки на экране</div>
      <span class="icon-btn" role="button" tabindex="0" onclick="mpEd('close',0)" aria-label="Закрыть">✕</span></div>${html}</div>`;
  };
  MPN = S;
  return S;
}

// Зовёт push(): экран открылся — нарисовать его полоску и включить пункт меню.
async function mpOnPush(sid) {
  const S = _mpS();
  S.sid = sid;
  try {
    const st = tg && tg.SettingsButton;
    if (st && !S.menu) {
      S.menu = true;
      tg.onEvent('settingsButtonClicked', () => mpEdit());
      st.show();
    }
  } catch (_) {}
  const d = await S.load();
  if (S.sid !== sid) return;
  if (d) { S.render(sid); return; }
  // Свои кнопки есть, а загрузить их не вышло — сказать об этом на экране,
  // а не молча показать экран без них.
  let has = '';
  try { has = localStorage.getItem('mpHas') || ''; } catch (_) {}
  const scr = document.getElementById(sid);
  if (!has || !scr || scr.querySelector(':scope > .mp-strip')) return;
  const strip = document.createElement('div');
  strip.className = 'filter-chips mp-strip';
  strip.style.cssText = 'display:flex;gap:6px;padding:6px 16px';
  strip.innerHTML = `<span class="chip" role="button" tabindex="0" onclick="this.parentNode.remove();mpOnPush('${escJs(sid)}')">⚠️ Мои кнопки не загрузились · повторить</span>`;
  const hdr = scr.querySelector(':scope > .hdr');
  if (hdr) hdr.after(strip); else scr.prepend(strip);
}

async function mpRun(i) {
  const S = _mpS(), b = S.list(S.sid)[i];
  if (!b) return;
  if (b.kind === 'tile') {
    const t = S.tile(b.key);
    if (t) t.click(); else toast('⚠️ Модуль недоступен');
  } else if (b.kind === 'flow') {
    if (!await askConfirm('Запустить цепочку «' + S.label(b).replace('▶️ ', '') + '»? Действия выполнятся по-настоящему.')) return;
    try {
      await api('/api/miniapp/flows/' + Number(b.key) + '/run', {method: 'POST', body: JSON.stringify({})});
      toast('▶️ Цепочка запущена — итог в «Конструкторе», в её запусках');
    } catch (e) { toast('⚠️ ' + errRu(e)); }
  } else {
    S.action(String(b.key));
  }
}

async function mpEdit() {
  const S = _mpS();
  const d = await S.load();
  if (!d) { toast('⚠️ Не удалось загрузить кнопки'); return; }
  const scr = document.getElementById(S.sid);
  if (!S.sid || !scr || !scr.classList.contains('show')) { toast('Откройте экран модуля, чтобы настроить его кнопки'); return; }
  S.draft = (d.panels[S.sid] || []).slice();
  S.sheet();
}

// Правка набора в листе: add | up | down | drop | reset | save | close.
async function mpEd(op, i, kind, key) {
  const S = _mpS(), a = S.draft, max = Number(((S.data || {}).catalog || {}).max) || 8;
  const close = () => { const el = document.getElementById('mpSheet'); if (el) el.remove(); };
  if (op === 'close') { close(); return; }
  if (op === 'add') {
    if (a.length >= max) { toast('⚠️ Не больше ' + max + ' кнопок на экране'); return; }
    a.push({kind, key: kind === 'flow' ? Number(key) : key});
  } else if (op === 'up' || op === 'down') {
    const j = i + (op === 'up' ? -1 : 1);
    if (j < 0 || j >= a.length) return;
    [a[i], a[j]] = [a[j], a[i]];
  } else if (op === 'drop') {
    a.splice(i, 1);
  } else if (op === 'save' || op === 'reset') {
    if (op === 'reset') S.draft = [];
    try {
      const r = await api('/api/miniapp/screen_panels/' + encodeURIComponent(S.sid),
        {method: 'PUT', body: JSON.stringify({buttons: S.draft})});
      S.data.panels[S.sid] = r.buttons || [];
      close();
      S.render(S.sid);
      toast(S.draft.length ? '✅ Кнопки экрана сохранены' : '✅ Экран как было');
    } catch (e) { toast('⚠️ ' + errRu(e)); }
    return;
  }
  S.sheet();
}
