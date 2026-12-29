// Общий выбор аккаунтов из своего флота.
//
// ЗАЧЕМ ОДНА ДВЕРЬ. Пикеры аккаунтов были написаны по месту — каждый свой
// модалкой, и все одинаково неверно: просили `?limit=500`, а ручка
// `/api/miniapp/accounts` режет limit до 200 НА СЕРВЕРЕ (min(200, …)). То
// есть пикер получал двести строк вместо пятисот, а показывал их как весь
// флот: у владельца с тремя сотнями аккаунтов двести первого в выборе не
// было, и внести его, например, в исключения щита было нельзя никак. Ни
// подписи «показано N из M», ни догрузки, ни поиска по флоту ни в одном из
// них не было — поиск, если и был, фильтровал ровно те двести строк, что
// доехали.
//
// Здесь всё это один раз: страница с сервера, поиск НА СЕРВЕРЕ (`q`),
// догрузка и честная подпись с итогом по всему флоту.
async function pickAccounts(opts) {
  opts = opts || {};
  const multi = opts.multi !== false;
  const filter = opts.filter || 'all';
  const title = opts.title || (multi ? 'Выберите аккаунты' : 'Выберите аккаунт');
  const chosen = new Set((opts.preselected || []).map(Number));
  let rows = [], total = 0, q = '', loading = false, capped = false;

  const label = a => a.first_name || (a.username ? '@' + a.username : '')
    || a.phone || ('#' + a.id);

  return new Promise(res => {
    const bg = document.createElement('div');
    bg.className = 'mbg show';
    bg.style.zIndex = '9999';
    bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_apt">'
      + '<div class="modal-title" id="_apt">' + esc(title) + '</div>'
      + '<input id="_apq" type="search" placeholder="Поиск по имени, нику или номеру" '
      + 'style="width:100%;margin-top:8px;padding:9px 11px;border-radius:10px;'
      + 'border:1px solid var(--border);background:var(--bg2);color:var(--text);font-size:var(--fs-base)">'
      + '<div id="_apl" style="max-height:48vh;overflow-y:auto;margin-top:8px">'
      + '<div class="spin-wrap"><div class="spin"></div></div></div>'
      + '<div id="_apm" style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px"></div>'
      + '<div style="display:flex;gap:8px;margin-top:8px">'
      + (multi ? '<button class="btn btn-p" id="_apok" style="flex:1 1 auto">Готово</button>' : '')
      + '<button class="btn btn-d" id="_apc" style="flex:1 1 auto">Отмена</button></div></div>';
    document.body.appendChild(bg);

    const done = v => { try { document.body.removeChild(bg); } catch (_) {} res(v); };
    const box = bg.querySelector('#_apl');
    const meta = bg.querySelector('#_apm');

    function _apRender() {
      if (!rows.length) {
        // Пустое состояние отвечает на вопрос «почему пусто»: при поиске это
        // не «аккаунтов нет», а «по этому запросу нет».
        box.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint);padding:10px 2px">'
          + (q ? 'По запросу ничего не нашлось.' : 'Аккаунтов пока нет.') + '</div>';
        meta.textContent = '';
        return;
      }
      box.innerHTML = rows.map(a =>
        '<label style="display:flex;align-items:center;gap:10px;padding:8px 4px;'
        + 'min-height:40px;border-bottom:1px solid var(--bg2)">'
        + '<input type="' + (multi ? 'checkbox' : 'radio') + '" name="_apr" class="_apx" '
        + 'value="' + Number(a.id) + '"' + (chosen.has(Number(a.id)) ? ' checked' : '') + '>'
        + '<span style="flex:1 1 auto;font-size:var(--fs-base)">' + esc(label(a))
        + (a.phone && a.first_name ? '<span style="color:var(--hint)"> · ' + esc(a.phone) + '</span>' : '')
        + '</span></label>').join('')
;
      // Подпись честная: итог считает сервер по всему флоту с тем же срезом,
      // и про достигнутый предел пикера она говорит прямо.
      meta.textContent = 'Показано ' + num(rows.length) + ' из ' + num(total)
        + (multi ? ' · выбрано ' + num(chosen.size) : '')
        + (capped ? ' · остальные достанет поиск' : '');
      box.querySelectorAll('._apx').forEach(inp => {
        inp.onchange = () => {
          const id = Number(inp.value);
          if (!multi) { done(id); return; }
          if (inp.checked) chosen.add(id); else chosen.delete(id);
          meta.textContent = 'Показано ' + num(rows.length) + ' из ' + num(total)
            + ' · выбрано ' + num(chosen.size);
        };
      });
    }

    async function _apLoad() {
      if (loading) return;
      loading = true;
      box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
      try {
        // Данные берёт ОБЩАЯ дверь пикеров (`accPickerLoad`): она знает про
        // серверный потолок в 200 строк и сама добирает страницы. Свой
        // запрос здесь означал бы вторую реализацию загрузки флота, которая
        // разойдётся с первой на следующем же фильтре.
        const r = await accPickerLoad(filter === 'all' ? '' : filter, q);
        rows = r.accs;
        total = r.total;
        capped = r.more;
        _apRender();
      } catch (e) {
        box.innerHTML = errHtml(errRu(e, 'Аккаунты не загрузились'), '');
        meta.textContent = '';
      } finally { loading = false; }
    }

    const inp = bg.querySelector('#_apq');
    let t = null;
    inp.oninput = () => {
      // Поиск уходит НА СЕРВЕР, поэтому ищется по всему флоту, а не по
      // доехавшей странице; задержка — чтобы не бить ручку на каждую букву.
      clearTimeout(t);
      t = setTimeout(() => { q = inp.value.trim(); _apLoad(); }, 300);
    };
    const ok = bg.querySelector('#_apok');
    if (ok) ok.onclick = () => done(Array.from(chosen));
    bg.querySelector('#_apc').onclick = () => done(null);
    bg.onkeydown = e => { if (e.key === 'Escape') done(null); };
    bg.onclick = e => { if (e.target === bg) done(null); };
    _apLoad();
  });
}

// Сторис, метки и предупреждения — ES-модуль account_extras.js (S3).
async function accExtras(fn, id) {
  try { (await import('/miniapp/account_extras.js'))[fn](id); }
  catch(e) { toast('⚠️ '+errRu(e, 'Раздел не загрузился')); }
}

// ── Тот же выбор целей у списков аккаунтов (ТЗ 27.05, единый выбор целей) ──
// Над списком с галочками — выбор «Отмеченные ниже» или «Все живые аккаунты
// экосистемы». Экосистема уходит на сервер как account_select и разворачивается
// в account_ids тем же решателем, что считает число в подтверждении
// (services/target_sets.py), поэтому флот больше двухсот строк, которые
// доехали в список, берётся целиком, а не «сколько успел отметить».
// Состояние живёт на самом списке (data-атрибут), чтобы в модуле не было
// переменных вне функций.
async function accPickerScoped(anchorId, reload) {
  accPickerSearchBox(anchorId, reload);
  const anchor = document.getElementById(anchorId);
  if (!anchor || !anchor.parentNode || document.getElementById(anchorId + '__eco')) return;
  let ecos = [];
  try { ecos = await targetScopeEcosystems(); } catch (_) { return; }
  if (!ecos.length || document.getElementById(anchorId + '__eco')) return;
  const wrap = document.createElement('div');
  wrap.style.cssText = 'margin-bottom:6px';
  const sel = document.createElement('select');
  sel.id = anchorId + '__eco';
  sel.className = 'inp';
  sel.setAttribute('aria-label', 'Какие аккаунты');
  sel.style.cssText = 'width:100%;box-sizing:border-box';
  sel.appendChild(new Option('Отмеченные ниже', ''));
  ecos.forEach(e => sel.appendChild(new Option('Все живые аккаунты экосистемы «' + e.name + '»', String(e.id))));
  const note = document.createElement('div');
  note.id = anchorId + '__econote';
  note.className = 'field-note';
  wrap.appendChild(sel);
  wrap.appendChild(note);
  const search = document.getElementById(anchorId + '__q');
  anchor.parentNode.insertBefore(wrap, search || anchor);
  sel.onchange = async () => {
    const eco = Number(sel.value) || 0;
    anchor.dataset.scopeEco = eco ? String(eco) : '';
    anchor.dataset.scopeCount = '';
    anchor.style.opacity = eco ? '.45' : '';
    anchor.style.pointerEvents = eco ? 'none' : '';
    if (search) search.style.display = eco ? 'none' : '';
    if (!eco) { note.textContent = ''; return; }
    note.textContent = 'Считаю аккаунты экосистемы…';
    const r = await targetScopeCount(accPickerSelect(eco));
    if (String(eco) !== anchor.dataset.scopeEco) return;
    if (r.error) { note.textContent = '⚠️ ' + r.error; return; }
    anchor.dataset.scopeCount = String(r.count);
    note.textContent = r.count
      ? 'Возьмём ' + num(r.count) + ' ' + plural(r.count, 'живой аккаунт', 'живых аккаунта', 'живых аккаунтов')
        + ' экосистемы. Галочки ниже не учитываются.'
      : '⚠️ В этой экосистеме нет живых аккаунтов.';
  };
}

function accPickerSelect(eco) {
  return {kind: 'account', slice: {filter: 'active'}, ecosystem: Number(eco)};
}

// Что положить в запрос запуска: либо выбор экосистемы, либо отмеченные id.
// Вместе их сервер не принимает (services/mini_app_targets.py).
function accPickerPayload(anchorId, ids) {
  const eco = Number(document.getElementById(anchorId)?.dataset.scopeEco) || 0;
  return eco ? {account_select: accPickerSelect(eco)} : {account_ids: ids};
}

// Сколько аккаунтов возьмёт запуск: число экосистемы с сервера или отмеченные.
// null — экосистема выбрана, но число ещё не посчитано или не посчиталось.
function accPickerCount(anchorId, ids) {
  const a = document.getElementById(anchorId);
  if (!a || !Number(a.dataset.scopeEco)) return ids.length;
  return a.dataset.scopeCount === '' || a.dataset.scopeCount == null ? null : Number(a.dataset.scopeCount);
}
