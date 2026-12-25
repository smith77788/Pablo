// ── «📑 Парсер материалов»: документы и публикации с доказательствами ──────
// Владелец описывает словами, что ему нужно, и прикладывает образец. Сервер
// собирает схему и объясняет каждое правило; после «Запустить» у каждого
// значения открывается исходный фрагмент, а сомнения приходят вопросами.
//
// Сервер: services/mini_app_doclab.py, смысл — services/doclab. Экран ничего
// не решает сам: приговоры, подписи и проверки приходят готовыми.
'use strict';

// Весь экран — внутри одной функции: в странице остаются два имени (бюджет
// первого открытия, tests/test_miniapp_lazy.py). Нажатия ловит один
// обработчик по data-a, поэтому данные не попадают в код разметки.
let DLAB = null;

function openDocLab(what, arg) {
  if (DLAB) return DLAB(what, arg);
  const S = {tab: 'build', seq: 0, q: '', open: false, off: 0};
  const $ = id => document.getElementById(id);
  const B = '/api/miniapp/doclab';
  const spin = '<div class="spin-wrap"><div class="spin"></div></div>';
  const PAGE = 30;

  // ── Разметка ──────────────────────────────────────────────────────────────
  const btn = (label, a, v, cls, x) =>
    `<button type="button" class="btn ${cls || 'btn-s'}" data-a="${a}" data-v="${esc(v === undefined ? '' : v)}"${x === undefined ? '' : ` data-x="${esc(x)}"`}>${esc(label)}</button>`;
  const ib = (label, a, v, title, off) =>
    `<button type="button" class="dl-ib" data-a="${a}" data-v="${esc(v)}" aria-label="${esc(title)}" title="${esc(title)}"${off ? ' disabled' : ''}>${label}</button>`;
  const hint = t => t ? `<div class="dl-hint">${esc(t)}</div>` : '';
  const block = (title, html) => `<div class="ui-block">${title ? `<div class="ui-block-hdr"><div class="ui-block-title">${esc(title)}</div></div>` : ''}${html}</div>`;
  const chips = (items, on, a) => '<div class="dl-chips" role="group">' + items.map(([k, l]) =>
    `<button type="button" class="chip${k === on ? ' on' : ''}" aria-pressed="${k === on}" data-a="${a}" data-v="${esc(k)}">${esc(l)}</button>`).join('') + '</div>';
  const card = (html, cls) => `<div class="dl-card ${cls || ''}">${html}</div>`;
  const row = (title, sub, a, v, x) => `<button type="button" class="dl-row" data-a="${a}" data-v="${esc(v)}"${x === undefined ? '' : ` data-x="${esc(x)}"`}>` +
    `<span class="row-name">${esc(title)}</span>${sub ? `<span class="dl-hint">${esc(sub)}</span>` : ''}</button>`;
  const opts = (map, on) => Object.entries(map).map(([k, l]) => `<option value="${esc(k)}"${k === on ? ' selected' : ''}>${esc(l)}</option>`).join('');
  const lbl = (text, html) => `<label class="dl-lbl">${esc(text)}${html}</label>`;
  const sw = (id, text, on) => `<label class="chk-row dl-lbl sw"><input type="checkbox" id="${id}"${on ? ' checked' : ''}> <span>${esc(text)}</span></label>`;
  const day = s => new Date(s).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});

  function dlCss() {
    if ($('dlCss')) return;
    const st = document.createElement('style');
    st.id = 'dlCss';
    st.textContent = `
  .dl-hint{display:block;font-size:var(--fs-sm);color:var(--hint);line-height:1.45;overflow-wrap:anywhere}
  .dl-chips{display:flex;gap:6px;overflow-x:auto;padding:8px 16px 2px;scrollbar-width:none}
  .dl-chips .chip{flex:0 0 auto;border:1px solid var(--border);font:inherit;font-size:var(--fs-sm);min-height:36px}
  .dl-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
  .dl-acts .btn{white-space:normal;min-height:40px;max-width:100%;overflow-wrap:anywhere}
  .dl-card{background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);padding:12px;margin-bottom:8px;overflow-wrap:anywhere}
  .dl-card.bad{border-left:3px solid var(--red)}.dl-card.warn{border-left:3px solid var(--orange)}.dl-card.good{border-left:3px solid var(--green)}
  .dl-row{display:block;width:100%;text-align:left;background:none;border:0;border-bottom:1px solid var(--sep);color:inherit;font:inherit;padding:9px 0;min-height:44px;cursor:pointer}
  .dl-row:last-child{border-bottom:0}
  .dl-row .row-name{display:block;white-space:normal;overflow-wrap:anywhere}
  .dl-top{display:flex;gap:6px;align-items:center}.dl-top b{flex:1;min-width:0;overflow-wrap:anywhere}
  .dl-ib{flex:0 0 34px;height:36px;border:0;background:none;color:var(--hint);font-size:16px;cursor:pointer}.dl-ib[disabled]{opacity:.25}
  .dl-pipe{text-align:center;color:var(--hint);line-height:1;margin:-2px 0 6px;font-size:var(--fs-sm)}
  .dl-lbl{display:block;font-size:var(--fs-sm);margin:12px 0 4px}.dl-lbl>.inp,.dl-lbl>.sel{margin-top:4px;width:100%;box-sizing:border-box}
  .dl-lbl.sw{display:flex;gap:10px;align-items:center;min-height:40px;margin:4px 0}.dl-lbl.sw input{width:20px;height:20px;flex:0 0 auto}
  .dl-vals{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px 10px;margin-top:6px}
  .dl-v{background:none;border:0;color:inherit;font:inherit;text-align:left;padding:5px 0;min-height:44px;cursor:pointer;overflow-wrap:anywhere;min-width:0}
  .dl-v small{display:block;color:var(--hint);font-size:var(--fs-xs,11px)}.dl-v.o{color:var(--orange)}.dl-v[disabled]{cursor:default}
  .dl-frag{overflow-x:auto;border:1px solid var(--border);border-radius:var(--radius);background:var(--bg2);margin:8px 0;max-height:46vh}
  .dl-frag table{border-collapse:collapse;font-size:var(--fs-sm)}.dl-frag td{border:1px solid var(--sep);padding:5px 8px;max-width:180px;overflow-wrap:break-word;vertical-align:top}
  .dl-frag td:first-child{color:var(--hint)}
  .dl-frag pre{margin:0;padding:10px;white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;font-size:var(--fs-sm);line-height:1.5}
  .dl-hit{background:var(--accent);color:#fff;border-radius:3px}
  .dl-bar{display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--bg3);margin:6px 0}
  .dl-bar i{display:block}.dl-bar .g{background:var(--green)}.dl-bar .f{background:var(--orange)}.dl-bar .s{background:var(--red)}
  .dl-sh{position:fixed;inset:0;z-index:190;background:var(--overlay-modal,rgba(0,0,0,.5));display:flex;align-items:flex-end;justify-content:center}
  .dl-sh>div{background:var(--bg);width:100%;max-width:560px;max-height:88vh;overflow-y:auto;box-sizing:border-box;border-radius:20px 20px 0 0;padding:16px 16px calc(var(--safe-b,0px) + 20px)}
  .dl-sh h3{flex:1;min-width:0;margin:0;font-size:var(--fs-xl);overflow-wrap:anywhere}`;
    document.head.appendChild(st);
  }

  function dlScreen(id, title) {
    if ($(id)) return;
    const el = document.createElement('div');
    el.className = 'screen';
    el.id = id;
    el.innerHTML = `<div class="hdr"><div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>
      <div class="hdr-title" id="${id}-t">${esc(title)}</div></div><div class="sub-sb"><div id="${id}-b">${spin}</div></div>`;
    el.addEventListener('click', dlClick);
    el.addEventListener('change', e => { if (e.target.id === 'dlFind') { S.q = e.target.value.trim(); records(); } });
    document.body.appendChild(el);
  }

  function dlSheet(title, html) {
    dlCloseSheet();
    const el = document.createElement('div');
    el.className = 'dl-sh';
    el.id = 'dlSheet';
    el.innerHTML = `<div role="dialog" aria-modal="true" aria-label="${esc(title)}"><div class="dl-top" style="margin-bottom:8px">
      <h3>${esc(title)}</h3>${ib('✕', 'close', '', 'Закрыть')}</div>${html}</div>`;
    el.addEventListener('click', e => { if (e.target === el) act.close(); else dlClick(e); });
    el.addEventListener('input', () => { S.dirty = true; });
    document.body.appendChild(el);
  }
  function dlCloseSheet() { const el = $('dlSheet'); if (el) el.remove(); S.dirty = false; }

  // Одно нажатие — одно действие: пока ответа нет, кнопка заперта.
  async function dlClick(e) {
    const el = e.target.closest('[data-a]');
    if (!el || el.disabled || !act[el.dataset.a]) return;
    el.disabled = true;
    try { await act[el.dataset.a](el.dataset.v || '', el.dataset.x || ''); }
    catch (err) { toast('⚠️ ' + errRu(err)); }
    finally { el.disabled = false; }
  }

  const get = path => api(B + path);
  const post = (path, body) => api(B + path, {method: 'POST', body: body instanceof FormData ? body : JSON.stringify(body || {}), timeoutMs: 120000});
  const P = path => `/${Number(S.pid)}${path}`;
  const val = id => ($(id) || {}).value || '';
  const name = f => (S.d.fields.find(x => x.id === f) || {title: f}).title;

  // ── Список ────────────────────────────────────────────────────────────────
  async function dlLoadList() {
    const box = $('s-doclab-b');
    let d;
    try { d = await get(''); }
    catch (e) { box.innerHTML = errHtml(errRu(e), "openDocLab('reload')"); return; }
    S.ref = d;
    box.innerHTML = block('', hint('Опишите словами, что нужно, и приложите прайс, отчёт или выгрузку публикаций. '
        + 'У каждого значения откроется исходный фрагмент, а сомнительное придёт вопросом, а не догадкой. Всё считается внутри Infragram, внешним моделям ничего не передаётся.')
      + `<div class="dl-acts">${btn('📑 Новый разбор', 'new', '', 'btn-p')}</div>`)
      + block('Мои разборы', d.projects.length ? d.projects.map(p => row(p.title,
        p.status === 'draft' ? 'правила собраны, ждут вашего подтверждения'
          : `материалов ${p.materials} · записей ${p.entities}` + (p.open ? ` · расхождений ${p.open}` : ''), 'open', p.id)).join('')
        : UI.empty('Разборов пока нет.')) + '<div style="height:24px"></div>';
  }

  // ── Проект ────────────────────────────────────────────────────────────────
  const live = () => S.d.materials.filter(m => !m.revoked);
  const asks = () => live().flatMap(m => m.result ? m.result.questions.map(q => ({...q, m})) : []);

  async function dlLoad() {
    const n = ++S.seq, box = $('s-doclabp-b');
    let d, ref;
    try { [d, ref] = await Promise.all([get(P('')), S.ref || get('')]); }
    catch (e) { if (n === S.seq) box.innerHTML = errHtml(errRu(e), "openDocLab('project')"); return; }
    if (n !== S.seq) return;
    S.d = d; S.ref = ref;
    dlDraw();
  }

  function dlDraw() {
    const d = S.d, q = asks().length;
    $('s-doclabp-t').textContent = '📑 ' + d.title;
    const tabs = [['build', '🧱 Сборка'], ...(d.status === 'draft' ? [] : [['data', '📋 Результат'], ['ask', '❓ Вопросы' + (q ? ' ' + q : '')]]),
      ['files', '📎 Материалы'], ['lab', '🧪 Надёжность']];
    if (!tabs.some(t => t[0] === S.tab)) S.tab = 'build';
    $('s-doclabp-b').innerHTML = chips(tabs, S.tab, 'tab') + '<div id="dlPane"></div><div style="height:24px"></div>';
    ({build: dlBuild, data, ask, files, lab})[S.tab]();
  }
  const pane = html => { const p = $('dlPane'); if (p) p.innerHTML = html; };

  // Сборка: цепочка блоков, у каждого — предпросмотр и состояние.
  function dlBuild() {
    const d = S.d, ms = live();
    const draft = d.status === 'draft' ? block('', card(`<b>Проверьте правила</b>${hint('Пока вы не нажали «Запустить», ничего не извлекается.')}`
      + [...d.missing.map(t => `В материале не нашлось: ${t}`), ...d.unclear.map(t => `Не понял: ${t}`)].map(t => `<div class="dl-hint">⚠️ ${esc(t)}</div>`).join('')
      + `<div class="dl-acts">${btn('▶ Запустить', 'start', '', 'btn-p')}${btn('✍️ Описать иначе', 'goal')}</div>`, 'good')) : '';
    const rep = i => ms.filter(m => m.result).map(m => m.result.blocks.find(b => b.i === i)).filter(Boolean);
    const last = d.chain.length - 1;
    const cards = d.chain.map((b, i) => {
      const own = b.type === 'normalize' || b.type === 'check';
      let cls = '', html = '';
      if (b.type === 'source') {
        html = ms.length ? ms.map(m => hint(`${m.title}: ${m.error || (m.result ? 'записей ' + m.result.count : 'ждёт обработки')}`)).join('') : hint('Нет материалов — добавьте файл или текст.');
        cls = ms.some(m => m.error) || !ms.length ? 'bad' : '';
      } else if (b.type === 'extract') {
        html = d.fields.map(f => row(`${f.key ? '🔑 ' : ''}${f.title}`, `${S.ref.types[f.type]}${f.required ? ', обязательно' : ''}. ${f.why || ''}`, 'field', f.id)).join('')
          + d.links.map(t => `<div class="dl-hint">🔗 ${esc(t)}: по этой связи проверяется каждая строка</div>`).join('')
          + `<div class="dl-acts">${btn('+ Поле', 'field')}${btn('✍️ Описать иначе', 'goal')}</div>`;
      } else if (b.type === 'normalize') {
        const r = rep(i), n = r.reduce((s, x) => s + x.changed, 0), ex = r.flatMap(x => x.sample)[0];
        html = hint(`«${name(b.field)}»: ${S.ref.norms[b.how]}. Изменено значений: ${n}` + (ex ? `, например «${ex.from}» → «${ex.to}»` : ''));
      } else if (b.type === 'check') {
        const r = rep(i);
        html = b.rules.length ? b.rules.map((x, k) => { const bad = r.reduce((s, y) => s + (y.rules[k] ? y.rules[k].bad : 0), 0), t = r[0] && r[0].rules[k];
          if (bad) cls = 'warn';
          return `<div class="dl-hint">${bad ? '⚠️' : '✅'} ${esc(t ? t.text : name(x.field) + ' ' + S.ref.rules[x.rule])}${bad ? ': нарушено в ' + bad : ''}</div>`; }).join('') : hint('Правил пока нет.');
        html += `<div class="dl-acts">${btn('Правила', 'rules', i)}</div>`;
      } else if (b.type === 'compare') {
        html = hint(`Одна и та же запись узнаётся по полю «${d.fields.filter(f => f.key).map(f => f.title).join(' + ')}». Записей ${d.total}, с расхождениями ${d.open}.`);
        cls = d.open ? 'warn' : '';
      } else {
        html = hint(S.ref.formats[b.format] + (d.personal.length ? (b.personal ? '. Личные данные включены' : '. Без личных данных: ' + d.personal.map(name).join(', ')) : ''))
          + `<div class="dl-acts">${d.status === 'draft' ? '' : btn('⬇️ Скачать', 'save', b.format, 'btn-p')}${btn('Настроить', 'exp', i)}</div>`;
      }
      return card(`<div class="dl-top"><b>${i + 1}. ${esc(S.ref.blocks[b.type])}</b>${own ? ib('↑', 'move', i + ':-1', 'Выше', i < 3) + ib('↓', 'move', i + ':1', 'Ниже', i >= last - 1) : ''}`
        + `${own || b.type === 'compare' ? ib('✕', 'drop', i, 'Убрать блок') : ''}</div>${html}`, cls);
    }).join('<div class="dl-pipe">↓</div>');
    pane(draft + block('Цепочка обработки', cards + `<div class="dl-acts">${btn('+ Нормализация', 'norm')}${btn('+ Проверка', 'add', 'check')}`
      + `${d.chain.some(b => b.type === 'compare') ? '' : btn('+ Сравнение', 'add', 'compare')}${btn('🕓 Версии схемы', 'history')}</div>`)
      + block('', `<div class="dl-acts">${btn('Удалить разбор', 'del')}</div>`));
  }

  // Результат: записи со значениями; любое значение открывается до источника.
  async function data() {
    pane(`<div style="padding:8px 16px 0"><input class="inp" id="dlFind" type="search" placeholder="Поиск по значениям" aria-label="Поиск по значениям" value="${esc(S.q)}" style="width:100%;box-sizing:border-box"></div>`
      + chips([['', 'Все'], ['1', 'Требуют решения']], S.open ? '1' : '', 'only') + `<div id="dlRecs">${spin}</div>`);
    await records();
  }

  async function records(more) {
    const box = $('dlRecs'), n = ++S.seq;
    if (!box) return;
    if (!more) { S.off = 0; S.items = []; }
    let d;
    try { d = await get(P(`/records?limit=${PAGE}&offset=${S.off}&open=${S.open ? 1 : 0}&q=${encodeURIComponent(S.q)}`)); }
    catch (e) { if (n === S.seq) box.innerHTML = errHtml(errRu(e), "openDocLab('data')"); return; }
    if (n !== S.seq || !$('dlRecs')) return;
    S.items = S.items.concat(d.items); S.off = S.items.length; S.mode = d.mode;
    const fs = S.d.fields;
    const one = (r, i) => {
      const head = fs.find(f => f.key) || fs[0];
      const cell = f => { const x = r.fields[f.id] || {}, bad = x.open || (x.s && !['ok', 'empty', 'absent', 'unknown'].includes(x.s));
        return `<button type="button" class="dl-v${bad ? ' o' : ''}" data-a="${d.mode === 'rows' ? 'proof' : 'rec'}" data-v="${d.mode === 'rows' ? r.version + ':' + r.i : i}" data-x="${esc(f.id)}">`
          + `<small>${esc(f.title)}</small>${esc(x.text || (bad ? '⚠️ ' + (x.kind_text || x.note) : '—'))}${x.kind === 'version' ? ' 🔄' : ''}</button>`; };
      return card(`<div class="dl-top"><b>${esc((r.fields[head.id] || {}).text || 'без ключа')}</b>${r.sources > 1 ? `<span class="dl-hint">источников ${r.sources}</span>` : ''}</div>`
        + `<div class="dl-vals">${fs.filter(f => f !== head).map(cell).join('')}</div>`
        + (d.mode === 'rows' ? '' : `<div class="dl-acts">${btn(r.open ? `Разобрать расхождения (${r.open})` : 'Источники и история', 'rec', i)}</div>`), r.open ? 'warn' : '');
    };
    const title = 'Записей: ' + d.total;
    box.innerHTML = block(title, S.items.length ? S.items.map(one).join('') : UI.empty(S.q || S.open ? 'Ничего не нашлось.' : 'Записей нет.'))
      + (S.items.length < d.total ? `<div class="dl-acts" style="padding:0 16px">${btn(`Показать ещё (${S.items.length} из ${d.total})`, 'more')}</div>` : '');
  }

  // Вопросы: одна причина — один вопрос, ответ решает всю колонку.
  function ask() {
    const qs = asks();
    S.qs = qs;
    const loss = live().flatMap(m => m.result ? m.result.losses.map(x => ({...x, m})) : []);
    pane((qs.length ? block('Нужен ваш ответ', qs.map((q, i) => card(`<b>${esc(q.text)}</b>${hint(`${q.m.title} · зависит значений: ${q.cells}`)}`
        + `<div class="dl-acts">${q.options.map((o, k) => btn(o.label, 'answer', i, '', k)).join('')}</div>`, 'warn')).join(''))
      : block('', UI.empty('Вопросов нет: всё прочитано однозначно.')))
      + (loss.length ? block('Полнота материала', loss.map(x => card(`${x.ok ? '✅' : '⚠️'} ${esc(x.text)}${hint(x.m.title)}`, x.ok ? '' : 'bad')).join('')) : '')
      + live().filter(m => m.answers).map(m => `<div class="dl-acts" style="padding:0 16px">${btn('Забыть ответы: ' + m.title, 'forget', m.id)}</div>`).join(''));
  }

  function files() {
    const d = S.d;
    pane(block('', `<div class="dl-acts" style="margin-top:0">${btn('+ Добавить материал', 'file', '', 'btn-p')}</div>`)
      + block('Источники', d.materials.map(m => {
        if (m.revoked) return card(`<b>${esc(m.title)}</b>${hint('Разрешение отозвано: содержимое и выводы из него удалены.')}`);
        const r = m.result, copy = m.copy_of && d.materials.find(x => x.id === m.copy_of);
        return card(`<b>${esc(m.title)}</b>${hint(`${S.ref.origins[m.origin]} · версия ${m.versions[0].n} от ${day(m.versions[0].at)}`)}`
          + (m.error ? `<div class="dl-hint">⚠️ ${esc(m.error)}</div>` : '')
          + (copy ? `<div class="dl-hint">👥 Повторяет ошибки материала «${esc(copy.title)}», поэтому не считается независимым подтверждением</div>` : '')
          + (r ? `<details><summary class="dl-hint">Прочитано записей: ${r.count}. Как понята таблица</summary>`
            + r.columns.map(c => hint(`${name(c.field)} ← ${c.found ? (c.name || 'колонка без названия') + '; ' + c.why.join('; ') : 'не найдено'}`)).join('')
            + r.accounts.map(a => hint(`${a.what}: ${a.n}`)).join('') + (r.loose && d.compare ? hint(`без ключа, поэтому ни с чем не сведены: ${r.loose}`) : '') + '</details>' : '')
          + `<div class="dl-acts">${btn('Новая версия', 'file', m.id)}${btn('Отозвать разрешение', 'revoke', m.id)}</div>`, m.error ? 'bad' : '');
      }).join('')));
  }

  function lab() {
    const t = S.twin;
    pane(block('', hint('Берём ваш материал, портим его копии и смотрим, где схема ответит верно, где честно спросит, а где ошибётся молча. Настоящие данные не меняются.')
        + `<div class="dl-acts">${btn(t ? 'Проверить ещё раз' : '🧪 Проверить надёжность', 'twin', '', 'btn-p')}</div>`)
      + (!t ? '' : !t.cases.length ? block('', UI.empty(t.why)) : block(`Без тихих ошибок: ${t.safe} %`,
        hint(`Само справится ${t.auto} %, остальное спросит. Материал: ${t.material}`)
        + t.cases.map(c => { const n = Math.max(1, c.good + c.flagged + c.silent), w = x => (100 * x / n).toFixed(1) + '%';
          return card(`<b>${esc(c.title)}</b><div class="dl-bar" role="img" aria-label="верно ${w(c.good)}, помечено ${w(c.flagged)}, тихих ошибок ${w(c.silent)}">`
            + `<i class="g" style="width:${w(c.good)}"></i><i class="f" style="width:${w(c.flagged)}"></i><i class="s" style="width:${w(c.silent)}"></i></div>`
            + hint(`верно ${w(c.good)} · спросит ${w(c.flagged)} · тихих ошибок ${w(c.silent)}`), c.verdict === 'bad' ? 'bad' : c.verdict === 'ask' ? 'warn' : 'good'); }).join(''))
        + (t.advice.length ? block('Что усилит схему', t.advice.map(x => card(esc(x))).join('')) : '')));
  }

  // ── Правки схемы ──────────────────────────────────────────────────────────
  async function edit(change, reason) {
    const s = await get(P('/schema'));
    if (change(s) === false) return;
    await post(P('/schema'), {base: s.schema_id, schema: s.schema, chain: s.chain, reason});
    dlCloseSheet();
    S.twin = null;
    await dlLoad();
  }

  const fileForm = first => (first ? lbl('Что извлечь', `<textarea class="inp" id="dlGoal" rows="3" maxlength="1000" placeholder="Название, цена, количество, сумма и дата поставки">${esc(S.said || '')}</textarea>`) : '')
    + lbl('Файл: Excel, CSV, Word, PDF, HTML, выгрузка канала в JSON', '<input class="inp" type="file" id="dlFile" accept=".xlsx,.csv,.tsv,.txt,.docx,.pdf,.html,.htm,.json,.ods,.odt,.rtf">')
    + lbl('или текст', '<textarea class="inp" id="dlText" rows="4" placeholder="Вставьте таблицу или публикации"></textarea>');
  const originSel = () => lbl('На каком основании используете', `<select class="sel" id="dlOrigin">${opts(S.ref.origins, 'own')}</select>`);

  function form(extra) {
    const f = $('dlFile').files[0], text = val('dlText'), fd = new FormData();
    if (!f && !text.trim()) throw new Error('Приложите файл или вставьте текст');
    if (f) fd.append('file', f); else fd.append('text', text);
    if ($('dlOrigin')) fd.append('origin', val('dlOrigin'));
    for (const [k, v] of Object.entries(extra)) if (v) fd.append(k, v);
    return fd;
  }

  const act = {
    async close() { if (S.dirty && !await askConfirm('Закрыть без сохранения?')) return; dlCloseSheet(); },
    tab(v) { S.tab = v; dlDraw(); },
    async open(v) {
      Object.assign(S, {pid: v, tab: 'build', q: '', open: false, twin: null, d: null});
      dlScreen('s-doclabp', '📑 Разбор');
      $('s-doclabp-b').innerHTML = spin;
      push('s-doclabp');
      await dlLoad();
    },
    new() { dlSheet('Новый разбор', fileForm(true) + originSel() + `<div class="dl-acts">${btn('Собрать правила', 'create', '', 'btn-p')}</div>`); },
    async create() {
      const r = await post('', form({goal: val('dlGoal').trim()}));
      dlCloseSheet();
      dlLoadList();
      await act.open(r.id);
    },
    async start() { await post(P('/start')); S.tab = 'data'; await dlLoad(); if (asks().length) toast('Есть вопросы: ' + asks().length); },
    goal() { dlSheet('Описать иначе', lbl('Что извлечь', `<textarea class="inp" id="dlGoal" rows="3" maxlength="1000">${esc(S.d.goal)}</textarea>`)
      + `<div class="dl-acts">${btn('Показать правила', 'compile', '', 'btn-p')}</div><div id="dlNew"></div>`); },
    async compile() {
      const r = await post(P('/compile'), {goal: val('dlGoal')});
      S.next = r.schema;
      const rules = r.schema.fields.map(f => hint((f.key ? '🔑 ' : '') + f.title + ': ' + S.ref.types[f.type] + '. ' + f.why)).join('');
      $('dlNew').innerHTML = rules
        + [...r.missing.map(t => 'Не нашлось: ' + t), ...r.unclear.map(t => 'Не понял: ' + t)].map(t => hint('⚠️ ' + t)).join('')
        + `<div class="dl-acts">${btn('Заменить схему', 'swap', '', 'btn-p')}</div>`;
    },
    async swap() {
      await edit(s => {
        const ids = new Set(S.next.fields.map(f => f.id));
        s.schema = S.next;
        s.chain = s.chain.filter(b => b.type !== 'normalize' || ids.has(b.field)).map(b => b.type === 'check' ? {...b, rules: b.rules.filter(r => ids.has(r.field))} : b);
        if (!S.next.fields.some(f => f.key)) s.chain = s.chain.filter(b => b.type !== 'compare');
      }, 'Новое описание');
    },
    field(id) {
      const f = S.d.fields.find(x => x.id === id) || {title: '', type: 'text'};
      dlSheet(id ? 'Поле «' + f.title + '»' : 'Новое поле', lbl('Название', `<input class="inp" id="dlFieldName" maxlength="60" value="${esc(f.title)}">`)
        + lbl('Тип', `<select class="sel" id="dlType">${opts(S.ref.types, f.type)}</select>`)
        + lbl('Как ещё называется в источниках, через запятую', `<input class="inp" id="dlHints" value="${esc((f.hints || []).map(h => h.replace(/,/g, ' ')).join(', '))}">`)
        + sw('dlKey', 'Ключ: по этому полю узнавать одну и ту же запись', f.key) + sw('dlReq', 'Обязательное', f.required) + hint(f.why)
        + `<div class="dl-acts">${btn('Сохранить', 'fieldSave', id, 'btn-p')}${id ? btn('Удалить поле', 'fieldDel', id) : ''}</div>`);
    },
    fieldSave: id => edit(s => {
      let f = s.schema.fields.find(x => x.id === id);
      if (!f) { f = {}; s.schema.fields.push(f); }
      const type = val('dlType');
      if (f.type && f.type !== type) f.profile = {};
      Object.assign(f, {title: val('dlFieldName'), type, key: $('dlKey').checked, required: $('dlReq').checked,
        hints: val('dlHints').split(',').map(x => x.trim()).filter(Boolean)});
      if (!s.schema.fields.some(x => x.key)) s.chain = s.chain.filter(b => b.type !== 'compare');
    }, 'Правка поля'),
    fieldDel: id => edit(s => {
      s.schema.fields = s.schema.fields.filter(f => f.id !== id);
      s.chain = s.chain.filter(b => b.field !== id).map(b => b.type === 'check' ? {...b, rules: b.rules.filter(r => r.field !== id)} : b);
      if (!s.schema.fields.some(f => f.key)) s.chain = s.chain.filter(b => b.type !== 'compare');
    }, 'Удалено поле'),
    norm() {
      const fs = S.d.fields.filter(f => ['text', 'code'].includes(f.type));
      if (!fs.length) return toast('Текстовых полей нет: числа, деньги и даты уже приведены к одному виду');
      dlSheet('Нормализация', lbl('Поле', `<select class="sel" id="dlF">${fs.map(f => `<option value="${esc(f.id)}">${esc(f.title)}</option>`).join('')}</select>`)
        + lbl('Что сделать', `<select class="sel" id="dlHow">${opts(S.ref.norms)}</select>`)
        + lbl('Словарь замен, если выбран: по строке «было = стало»', '<textarea class="inp" id="dlMap" rows="3"></textarea>')
        + `<div class="dl-acts">${btn('Добавить блок', 'normSave', '', 'btn-p')}</div>`);
    },
    normSave: () => edit(s => {
      const map = Object.fromEntries(val('dlMap').split('\n').map(l => l.split('=')).filter(p => p.length > 1).map(p => [p[0].trim(), p.slice(1).join('=').trim()]));
      s.chain.splice(2, 0, {type: 'normalize', field: val('dlF'), how: val('dlHow'), map});
    }, 'Добавлена нормализация'),
    add: v => edit(s => {
      const at = s.chain.findIndex(b => b.type === 'compare' || b.type === 'export');
      s.chain.splice(at < 0 ? s.chain.length : at, 0, {type: v, rules: []});
    }, 'Добавлен блок'),
    drop: v => edit(s => { s.chain.splice(Number(v), 1); }, 'Убран блок'),
    move: v => edit(s => { const [i, k] = v.split(':').map(Number); [s.chain[i], s.chain[i + k]] = [s.chain[i + k], s.chain[i]]; }, 'Порядок блоков'),
    rules(i) {
      const b = S.d.chain[i];
      dlSheet('Правила проверки', b.rules.map((r, k) => `<div class="dl-top"><b>${esc(name(r.field))} ${esc(S.ref.rules[r.rule])} ${esc([].concat(r.value || '').join(', '))}</b>${ib('✕', 'ruleDel', i + ':' + k, 'Удалить правило')}</div>`).join('')
        + lbl('Поле', `<select class="sel" id="dlF">${S.d.fields.map(f => `<option value="${esc(f.id)}">${esc(f.title)}</option>`).join('')}</select>`)
        + lbl('Условие', `<select class="sel" id="dlRule">${opts(S.ref.rules)}</select>`)
        + lbl('Значение: число или список через запятую', '<input class="inp" id="dlVal">')
        + `<div class="dl-acts">${btn('Добавить правило', 'ruleAdd', i, 'btn-p')}</div>`);
    },
    ruleAdd: i => edit(s => { s.chain[i].rules.push({field: val('dlF'), rule: val('dlRule'), value: val('dlVal')}); }, 'Правило проверки'),
    ruleDel: v => edit(s => { const [i, k] = v.split(':').map(Number); s.chain[i].rules.splice(k, 1); }, 'Правило проверки'),
    exp(i) {
      const b = S.d.chain[i];
      dlSheet('Экспорт', lbl('Формат', `<select class="sel" id="dlFmt">${opts(S.ref.formats, b.format)}</select>`)
        + (S.d.personal.length ? sw('dlPers', 'Включить личные данные: ' + S.d.personal.map(name).join(', '), b.personal) : '')
        + hint('Спорные значения выгружаются пустыми, причина — в колонке «Замечания».') + `<div class="dl-acts">${btn('Сохранить', 'expSave', i, 'btn-p')}</div>`);
    },
    expSave: i => edit(s => { Object.assign(s.chain[i], {format: val('dlFmt'), personal: !!($('dlPers') || {}).checked}); }, 'Настройка экспорта'),
    save: v => openTicketLink(`${B}${P('/export')}?format=${encodeURIComponent(v)}`),
    async history() {
      const d = await get(P('/history'));
      dlSheet('Версии схемы', d.versions.map(v => row(`${v.reason}${v.now ? ' · действует' : ''}`, `${day(v.created_at)} · полей ${v.fields}, блоков ${v.blocks}`, v.now ? 'close' : 'restore', v.id)).join(''));
    },
    async restore(v) {
      if (!await askConfirm('Вернуть эту версию схемы? Текущая останется в истории.')) return;
      await post(P('/schema'), {base: S.d.schema_id, restore: Number(v)});
      dlCloseSheet();
      await dlLoad();
    },
    async del() {
      if (!await askConfirm('Удалить разбор вместе с материалами и результатом? Вернуть будет нельзя.')) return;
      await api(B + P(''), {method: 'DELETE'});
      back();
      await dlLoadList();
    },

    // Материалы и ответы
    file(mid) { dlSheet(mid ? 'Новая версия материала' : 'Добавить материал', fileForm(false) + (mid ? '' : originSel())
      + `<div class="dl-acts">${btn(mid ? 'Обновить' : 'Добавить', 'fileSave', mid, 'btn-p')}</div>`); },
    async fileSave(mid) {
      const r = await post(P('/material'), form({material: mid}));
      dlCloseSheet();
      if (S.d.status !== 'draft') toast(`Обновлено записей: ${r.done.entities + r.done.dropped}`);
      await dlLoad();
    },
    async revoke(mid) {
      if (!await askConfirm('Отозвать разрешение? Содержимое материала, выводы из него и их история будут удалены без возврата.')) return;
      await post(P('/revoke'), {material: Number(mid)});
      await dlLoad();
    },
    async answer(i, k) {
      const q = S.qs[i];
      await post(P('/answer'), {material: q.m.id, field: q.field, kind: q.kind, value: q.options[k].v});
      await dlLoad();
    },
    async forget(mid) { await post(P('/answer'), {material: Number(mid), field: S.d.fields[0].id, kind: 'reset'}); await dlLoad(); },
    async twin() { S.twin = await post(P('/twin')); if (S.tab === 'lab') lab(); },

    // Результат
    only(v) { S.open = !!v; data(); },
    more: () => records(true),
    async rec(i) {
      const r = await post(P('/record'), {key: S.items[i].key});
      const fs = S.d.fields;
      dlSheet((r.fields[(fs.find(f => f.key) || fs[0]).id] || {}).text || 'Запись',
        fs.filter(f => (r.fields[f.id] || {}).why).map(f => card(`<b>${esc(f.title)}: ${esc(r.fields[f.id].kind_text)}</b>${hint(r.fields[f.id].why)}`, r.fields[f.id].open ? 'warn' : '')).join('')
        + (r.sources.filter(s => !s.old).length > 1 ? hint(`Независимых источников: ${r.independent}`) : '')
        + r.sources.map(s => card(`<b>${esc(s.title)}</b>${hint((s.old ? 'прежняя версия ' : 'версия ') + s.n + (s.copy ? ' · повторяет другой источник' : ''))}<div class="dl-vals">`
          + fs.map(f => cell(f, s.fields[f.id], s.version, s.i)).join('') + '</div>')).join('')
        + (r.past.length ? `<details><summary class="dl-hint">Прежние состояния: ${r.past.length}</summary>${r.past.map(l => card(hint(day(l.at))
          + fs.map(f => l.fields[f.id] && l.fields[f.id].text ? hint(f.title + ': ' + l.fields[f.id].text) : '').join(''))).join('')}</details>` : ''));
    },
    async proof(v, fid) {
      const [version, i] = v.split(':').map(Number);
      const r = await post(P('/proof'), {version, i, field: fid}), c = r.cell, g = r.fragment, p = r.proof;
      const li = (k, t) => t ? hint(`${k}: ${t}`) : '';
      dlSheet(name(fid) + (r.value ? ': ' + r.value : ''),
        (c.s !== 'ok' ? card(`<b>${esc(c.note || 'нет значения')}</b>${li('Возможно', (c.alts || []).join(' или '))}${li('В источнике', c.was)}${li('Похоже на', c.fix)}`
          + r.links.map(t => hint('Не сходится ' + t)).join(''), 'warn') : '')
        + (!g ? hint('В этом материале такого поля нет.') : '<div class="dl-frag">' + (g.kind === 'text'
          ? `<pre>${esc(g.before)}<mark class="dl-hit">${esc(g.hit)}</mark>${esc(g.after)}</pre>`
          : '<table>' + g.rows.map((cs, k) => `<tr><td>${g.first_row + k}</td>${cs.map((t, n) => `<td${k === g.r && n === g.c ? ' class="dl-hit"' : ''}>${esc(t)}</td>`).join('')}</tr>`).join('') + '</table>') + '</div>')
        + (g ? card(r.checked ? `⚠️ Проверка не прошла: ${esc(r.checked)}` : '✅ Перепроверено отдельной программой: ' + (r.value ? 'значение выводится из этого фрагмента' : 'фрагмент на месте'), r.checked ? 'bad' : 'good') : '')
        + li('Источник', `${r.material.title}, версия ${r.material.n}, ${r.material.origin}`) + (g ? li('Место', g.kind === 'text' ? `строка текста ${g.line}` : `${g.name}, строка ${g.row}, колонка ${g.col}`) : '')
        + li('Записано', p.raw) + li('Прочтение', r.reading_text) + li('Уверенность', r.level_text) + li('Почему эта колонка', p.why.join('; '))
        + r.steps_text.map(t => li('Нормализация', t)).join('') + li('Отпечаток файла', r.material.file));
      const hit = document.querySelector('#dlSheet .dl-hit');
      if (hit) hit.scrollIntoView({block: 'nearest', inline: 'center'});
    },
  };

  const cell = (f, x, version, i) => { const bad = !['ok', 'empty', 'absent', 'unknown'].includes(x.s);
    return `<button type="button" class="dl-v${bad ? ' o' : ''}" data-a="proof" data-v="${version}:${i}" data-x="${esc(f.id)}"><small>${esc(f.title)}</small>`
      + `${esc(x.text || (bad ? '⚠️ ' : '') + (x.note || '—'))}${x.checked ? ' ✓' : ''}</button>`; };

  DLAB = (w, a) => {
    if (w === 'reload') return dlLoadList();
    if (w === 'project') return a ? act.open(a) : dlLoad();
    if (w === 'data') return records();
    dlCss();
    dlScreen('s-doclab', '📑 Парсер материалов');
    push('s-doclab');
    return dlLoadList();
  };
  return DLAB(what, arg);
}
