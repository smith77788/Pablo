// ── «🧬 Проекты сообществ»: один проект — шесть представлений ─────────────
// Владелец описывает сообщество словами, сервер собирает проект и сразу
// проверяет его: договоры разделов, прохождение ролей двойником, советы.
// Дерево, связи, карточки, телефон, текст и настройки рисуются из ОДНОГО
// ответа сервера, поэтому разойтись не могут. Любая правка сначала
// показывает последствия, если от неё кому-то станет хуже.
//
// Сервер: services/mini_app_spaces.py, смысл — services/spacelab. Экран
// ничего не решает сам: подписи, проверки и советы приходят готовыми.
// В Telegram без вопроса ничего не уходит: группу создаёт и меняет прежняя
// операция «Конструктора сообществ» после подтверждения.
'use strict';

// Весь экран — внутри одной функции: в странице остаются два имени (бюджет
// первого открытия, tests/test_miniapp_lazy.py). Нажатия ловит один
// обработчик по data-a, поэтому данные не попадают в код разметки.
let SPROJ = null;

function openSpaces(what, arg) {
  if (SPROJ) return SPROJ(what, arg);
  const S = {tab: 'build', view: 'tree', branch: 'main', seq: 0};
  const $ = id => document.getElementById(id);
  const B = '/api/miniapp/spaces';
  const spin = '<div class="spin-wrap"><div class="spin"></div></div>';

  // ── Разметка ──────────────────────────────────────────────────────────────
  const btn = (label, a, v, cls) =>
    `<button type="button" class="btn ${cls || 'btn-s'}" data-a="${a}" data-v="${esc(v === undefined ? '' : v)}">${esc(label)}</button>`;
  const hint = t => `<div class="spc-hint">${esc(t)}</div>`;
  const block = (title, html) => `<div class="ui-block">${title ? `<div class="ui-block-hdr"><div class="ui-block-title">${esc(title)}</div></div>` : ''}${html}</div>`;
  const chips = (items, on, a) => `<div class="spc-chips" role="group">` + items.map(([k, l]) =>
    `<button type="button" class="chip${k === on ? ' on' : ''}" aria-pressed="${k === on}" data-a="${a}" data-v="${esc(k)}">${esc(l)}</button>`).join('') + '</div>';
  const row = (title, sub, a, v, extra) => `<div class="spc-row"><button type="button" class="spc-main" data-a="${a}" data-v="${esc(v)}">` +
    `<span class="row-name">${esc(title)}</span>${sub ? `<span class="spc-hint">${esc(sub)}</span>` : ''}</button>${extra || ''}</div>`;
  const list = (items, icons) => items.map(x => `<div class="spc-li">${(icons || {})[x.kind] || '•'} ${esc(x.text)}</div>`).join('');
  // Длинный перечень сворачиваем: одна причина часто бьёт сразу по всем ролям.
  const fold = (items, n) => list(items.slice(0, n), ICON) + (items.length > n
    ? `<details><summary class="spc-li">и ещё ${items.length - n}</summary>${list(items.slice(n), ICON)}</details>` : '');
  const ICON = {add: '➕', del: '➖', set: '✏️', move: '↕️', won: '🟢', lost: '🔴', steps: '🟡'};

  function css() {
    if ($('spcCss')) return;
    const st = document.createElement('style');
    st.id = 'spcCss';
    st.textContent = `
  .spc-hint{display:block;font-size:var(--fs-sm);color:var(--hint);line-height:1.45;overflow-wrap:anywhere}
  .spc-chips{display:flex;gap:6px;overflow-x:auto;padding:8px 16px 2px;scrollbar-width:none}
  .spc-chips .chip{flex:0 0 auto;border:1px solid var(--border);font:inherit;font-size:var(--fs-sm);min-height:36px}
  .spc-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
  .spc-acts .btn{white-space:normal;min-height:40px;max-width:100%;overflow-wrap:anywhere}
  .spc-card{background:var(--bg2);border:1px solid var(--border);border-radius:var(--radius);padding:12px;margin-bottom:8px;overflow-wrap:anywhere}
  .spc-card.bad{border-left:3px solid var(--red)}.spc-card.warn{border-left:3px solid var(--orange)}
  .spc-card.good{border-left:3px solid var(--green)}
  .spc-row{display:flex;align-items:center;border-bottom:1px solid var(--sep);background:var(--bg2)}
  .spc-row:first-child{border-radius:var(--radius) var(--radius) 0 0}.spc-row:last-child{border-bottom:0}
  .spc-main{flex:1;min-width:0;display:block;text-align:left;background:none;border:0;color:inherit;font:inherit;padding:10px 12px;min-height:44px;cursor:pointer}
  .spc-main .row-name{display:block;white-space:normal;overflow-wrap:anywhere}
  .spc-ib{flex:0 0 36px;height:44px;border:0;background:none;color:var(--hint);font-size:16px;cursor:pointer}
  .spc-ib[disabled]{opacity:.25}
  .spc-acts+.spc-hint{margin-top:8px}
  .spc-sub{padding-left:22px}
  .spc-li{font-size:var(--fs-sm);line-height:1.45;padding:3px 0;overflow-wrap:anywhere}
  .spc-lbl{display:block;font-size:var(--fs-sm);margin:12px 0 4px;color:var(--text)}
  .spc-lbl.sw{display:flex;gap:10px;align-items:center;min-height:36px;margin:4px 0}
  .spc-lbl.sw input{width:20px;height:20px;flex:0 0 auto}
  .spc-code{font-family:ui-monospace,Menlo,monospace;font-size:var(--fs-sm);line-height:1.5;min-height:52vh;white-space:pre-wrap}
  .spc-g{display:block;width:100%;height:auto;touch-action:pan-y}
  .spc-g rect{fill:var(--bg2);stroke:var(--border-strong,var(--border));cursor:pointer}
  .spc-g .on rect{stroke:var(--accent);stroke-width:2}.spc-g .dim{opacity:.22}
  .spc-g text{fill:var(--text);font-size:var(--fs-sm);pointer-events:none}
  .spc-g path{fill:none;stroke:var(--hint);stroke-width:1.3;opacity:.45}.spc-g path.on{stroke:var(--accent);opacity:1;stroke-width:2}
  .spc-ph{border:1px solid var(--border-strong,var(--border));border-radius:22px;overflow:hidden;background:var(--bg);max-width:380px;margin:0 auto}
  .spc-ph-h{padding:12px 14px;background:var(--bg2);border-bottom:1px solid var(--sep);font-weight:700;display:flex;gap:8px;align-items:center;overflow-wrap:anywhere}
  .spc-msg{background:var(--bg2);border-radius:4px 14px 14px 14px;padding:9px 12px;margin:10px 12px;font-size:var(--fs-sm);line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere}
  .spc-sh{position:fixed;inset:0;z-index:190;background:var(--overlay-modal,rgba(0,0,0,.5));display:flex;align-items:flex-end;justify-content:center}
  .spc-sh>div{background:var(--bg);width:100%;max-width:560px;max-height:88vh;overflow-y:auto;border-radius:20px 20px 0 0;padding:16px 16px calc(var(--safe-b,0px) + 20px)}
  .spc-sh h3{flex:1;min-width:0;margin:0;font-size:var(--fs-xl);overflow-wrap:anywhere}`;
    document.head.appendChild(st);
  }

  function screen(id, title) {
    if ($(id)) return;
    const el = document.createElement('div');
    el.className = 'screen';
    el.id = id;
    el.innerHTML = `<div class="hdr"><div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>
      <div class="hdr-title" id="${id}-t">${esc(title)}</div></div><div class="sub-sb"><div id="${id}-b">${spin}</div></div>`;
    el.addEventListener('click', click);
    document.body.appendChild(el);
  }

  function sheet(title, html) {
    closeSheet();
    const el = document.createElement('div');
    el.className = 'spc-sh';
    el.id = 'spcSheet';
    el.innerHTML = `<div role="dialog" aria-modal="true" aria-label="${esc(title)}"><div style="display:flex;gap:8px;align-items:flex-start;margin-bottom:8px">
      <h3>${esc(title)}</h3><button type="button" class="spc-ib" data-a="close" aria-label="Закрыть">✕</button></div>${html}</div>`;
    el.addEventListener('click', e => { if (e.target === el) act.close(); else click(e); });
    el.addEventListener('input', () => { S.dirty = true; });
    document.body.appendChild(el);
  }
  function closeSheet() { const el = $('spcSheet'); if (el) el.remove(); S.dirty = false; }

  // Одно нажатие — одно действие: пока ответа нет, кнопка заперта.
  async function click(e) {
    const el = e.target.closest('[data-a]');
    if (!el || el.disabled || !act[el.dataset.a]) return;
    const lock = el.tagName === 'BUTTON';
    if (lock) el.disabled = true;
    try { await act[el.dataset.a](el.dataset.v || '', el); }
    catch (err) { toast('⚠️ ' + errRu(err)); }
    finally { if (lock) el.disabled = false; }
  }

  const get = path => api(`${B}${path}`);
  const post = (path, body) => api(`${B}${path}`, {method: 'POST', body: JSON.stringify(body || {})});
  const P = path => `/${Number(S.pid)}${path}`;
  const br = () => '?branch=' + encodeURIComponent(S.branch);

  // ── Список проектов ───────────────────────────────────────────────────────
  async function loadList() {
    const box = $('s-spaces-b');
    let d;
    try { d = await get(''); }
    catch (e) { box.innerHTML = errHtml(errRu(e), "openSpaces('reload')"); return; }
    S.list = d;
    const used = new Set(d.projects.map(p => p.community_id));
    const free = d.communities.filter(c => !used.has(c.id));
    box.innerHTML = block('', hint('Опишите сообщество словами — получится проект, который проверяет сам себя: '
        + 'каждая роль проходит свой путь до того, как что-то появится в Telegram.')
      + `<div class="spc-acts">${btn('✍️ Описать словами', 'new', 'community', 'btn-p')}${btn('🗂 Моё рабочее место', 'new', 'workbench')}</div>`)
      + block('Проекты', d.projects.length ? `<div class="spc-list">${d.projects.map(p => row(p.title,
        (p.kind === 'workbench' ? 'рабочее место' : p.community ? 'сообщество «' + p.community + '»' : 'ещё не связан с сообществом')
        + ` · версий ${p.versions}` + (p.drafts > 0 ? ` · черновиков ${p.drafts}` : ''), 'open', p.id, '<span class="chev">›</span>')).join('')}</div>`
        : UI.empty('Проектов пока нет. Опишите сообщество или возьмите готовое ниже.'))
      + (free.length ? block('Взять действующее сообщество', free.map(c => row('🏛 ' + c.title, 'проект соберётся из его настроек', 'fromCom', c.id)).join('')) : '')
      + block('Начать с шаблона', d.templates.map(t => row('📐 ' + t.title, '', 'fromTpl', t.key)).join(''))
      + '<div style="height:24px"></div>';
  }

  function draftHtml(r) {
    const d = r.draft, tw = d.twin && d.twin.summary;
    const head = {persona: 'Роли', section: 'Разделы', page: 'Страницы', tile: 'Модули'};
    let h = `<div class="spc-card good"><b>${esc(d.title)}</b>` + (tw ? hint(`Роли достигают ${tw.reached} из ${tw.goals} целей, в среднем за ${tw.steps ?? '—'} действий. Спам остановлен в ${tw.stopped} из ${tw.attacks} случаев.`) : '') + '</div>';
    if (d.unclear.length) h += `<div class="spc-card warn"><b>Не понял и не добавил</b>${hint(d.unclear.map(x => '«' + x + '»').join(', '))}</div>`;
    if (d.conflicts.length) h += `<div class="spc-card bad"><b>Пожелания спорят между собой</b>${d.conflicts.map(x => hint(typeof x === 'string' ? x : x.text || x.title || '')).join('')}</div>`;
    d.findings.forEach(f => { h += finding(f, -1); });
    Object.keys(head).forEach(t => {
      const ns = d.nodes.filter(n => n.type === t);
      if (ns.length) h += `<div class="spc-lbl"><b>${head[t]}</b></div>` + ns.map(n => `<div class="spc-li">${esc(n.title)}<span class="spc-hint">${esc(n.why.text || '')}</span></div>`).join('');
    });
    return h;
  }

  // ── Проект ────────────────────────────────────────────────────────────────
  async function load() {
    const n = ++S.seq, box = $('s-space-b');
    let d;
    try { d = await get(P('') + br()); }
    catch (e) { if (n === S.seq) box.innerHTML = errHtml(errRu(e), "openSpaces('project')"); return; }
    if (n !== S.seq) return;              // пока ждали, открыли другой проект
    S.d = d; S.adv = S.hist = S.life = null; S.txt = null;
    draw();
  }

  const nodes = (type, parent) => Object.entries(S.d.space.nodes)
    .filter(([, n]) => n.type === type && (parent === undefined || n.parent === parent))
    .sort((a, b) => a[1].pos - b[1].pos || (a[0] < b[0] ? -1 : 1));
  const spec = t => S.d.catalog.types[t];
  function name(id) {
    const n = S.d.space.nodes[id];
    if (!n) return id;
    if (n.type === 'persona') return (spec('persona').fields[0].options.find(o => o[0] === n.role) || ['', n.role])[1];
    if (n.type === 'tile') return n.label || n.ref;
    if (spec(n.type).single) return spec(n.type).emoji + ' ' + spec(n.type).title;
    return ((n.emoji || '') + ' ' + (n.title || n.key)).trim();
  }
  const bad = id => S.d.findings.filter(f => (f.nodes || []).includes(id));
  const mark = id => { const b = bad(id); return b.length ? (b.some(f => f.level === 'error') ? '🔴 ' : '🟠 ') : ''; };
  const why = n => { const w = n.why || {}; return w.text || ({owner: 'добавили вы', ai: 'предложил ИИ', advisor: 'по совету'})[w.src] || ''; };
  const text = v => String(v || '').replace(/\{\{\s*([\p{L}\p{N}_-]{1,40})\s*\}\}/gu, (m, k) => {
    const f = S.d.facts.find(x => x.key === k.toLowerCase()); return f && f.value ? f.value : m; });

  function draw() {
    const d = S.d, com = d.kind === 'community', nf = d.findings.length;
    $('s-space-t').textContent = (com ? '🧬 ' : '🗂 ') + (d.space.meta.title || 'Проект');
    const tabs = com ? [['build', '🧱 Устройство'], ['check', nf ? `🩺 Проверка · ${nf}` : '🩺 Проверка'], ['advice', '💡 Советы'],
      ['versions', '🕰 Версии'], ['facts', '📚 Факты'], ['ship', '🚀 Выпуск']]
      : [['build', '🗂 Страницы'], ['versions', '🕰 Версии']];
    let h = chips(tabs, S.tab, 'tab');
    if (d.branches.length > 1) h += chips(d.branches.map(b => [b.name, b.name === 'main' ? '⭐ Основная' : '✏️ ' + b.name]), S.branch, 'branch');
    if (S.branch !== 'main') h += block('', `<div class="spc-card warn">Вы в черновике «${esc(S.branch)}». Основная версия не меняется.
      <div class="spc-acts">${btn('Принять в основную', 'merge', S.branch, 'btn-p')}${btn('Удалить черновик', 'dropBranch', S.branch)}</div></div>`);
    $('s-space-b').innerHTML = h + '<div id="spcPane"></div><div style="height:28px"></div>';
    pane();
  }

  function pane() {
    const box = $('spcPane');
    if (!box) return;
    box.innerHTML = (panes[S.tab] || panes.build)();
    // Выбранная вкладка не должна оставаться за краем полосы.
    document.querySelectorAll('#s-space .spc-chips').forEach(c => {
      const on = c.querySelector('.on');
      if (on) c.scrollLeft = on.offsetLeft - c.offsetLeft - (c.clientWidth - on.offsetWidth) / 2;
    });
  }

  const panes = {
    build() {
      const com = S.d.kind === 'community';
      const v = [['tree', '☰ Дерево'], ['graph', '🕸 Связи'], ['cards', '🃏 Карточки'], ['phone', '📱 Телефон'], ['text', '⌨️ Текст'], ['set', '⚙️ Настройки']];
      const views = com ? v : [['tree', '☰ Дерево'], ['open', '▶️ Открыть'], ['text', '⌨️ Текст']];
      if (!views.some(x => x[0] === S.view)) S.view = 'tree';
      return chips(views, S.view, 'view') + vws[S.view]();
    },
    check() {
      const t = S.d.twin, s = t.summary, by = {};
      t.runs.forEach((r, i) => { (by[r.who] = by[r.who] || []).push([r, i]); });
      return block('', `<div class="spc-card ${s.reached === s.goals ? 'good' : 'bad'}"><b>${s.reached} из ${s.goals} целей достижимы</b>` +
          hint(`Среднее число действий: ${s.steps ?? '—'}. Спам остановлен: ${s.stopped} из ${s.attacks}.`) + hint(t.note) + '</div>')
        + block('Что исправить', S.d.findings.map((f, i) => finding(f, i)).join('') || UI.ok('Проблем не найдено'))
        + (S.d.truth.community ? block('Замысел против жизни', lifeHtml()) : '')
        + block('Как роли проходят свой путь', Object.entries(by).map(([who, rs]) => `<div class="spc-card"><b>${esc(who)}</b>` +
          rs.map(([r, i]) => `<details><summary class="spc-li">${r.ok ? '🟢' : '🔴'} ${esc(r.goal)}${r.ok ? ` · ${r.trace.length} действ.` : ''}</summary>` +
            `<div class="spc-hint">${r.trace.map(esc).join(' → ')}${r.ok ? '' : ' → ⛔ ' + esc(r.why)}</div>` +
            (r.node && S.d.space.nodes[r.node] ? btn('Открыть ' + name(r.node), 'edit', r.node) : '') + '</details>').join('') + '</div>').join(''))
        + block('Попытки спама', t.attacks.map(a => `<div class="spc-li">${a.ok ? '🟢' : '🔴'} ${esc(a.title)}: ${a.ok ? 'остановит ' : 'пройдёт, выключено — '}${esc(a.by)}</div>`).join(''));
    },
    advice() {
      if (!S.adv) { loadPart('adv', get(P('/advice') + br())); return spin; }
      const n = S.adv.now, sc = x => `ошибок ${x.errors}, целей ${x.reached} из ${x.goals}, действий ${x.steps ?? '—'}, разделов ${x.sections}, спам ${x.stopped} из 4`;
      return block('', `<div class="spc-card"><b>Сейчас</b>${hint(sc(n))}</div>`)
        + (S.adv.options.length ? S.adv.options.map((o, i) => block('', `<div class="spc-card good"><b>${esc(o.title)}</b>${hint(o.idea)}` +
          `<div class="spc-lbl">Станет</div>${hint(sc(o.score))}<div class="spc-lbl">Почему</div>${o.notes.map(x => `<div class="spc-li">• ${esc(x)}</div>`).join('')}` +
          `<details><summary class="spc-li">Что изменится · ${o.changes.length}</summary>${list(o.changes, ICON)}${list(o.people, ICON)}</details>` +
          `<div class="spc-acts">${btn('Принять', 'takeAdvice', i, 'btn-p')}${btn('В черновик', 'draftAdvice', i)}${btn('Больше не предлагать', 'rejectAdvice', i)}</div></div>`)).join('')
          : block('', UI.ok('Лучшего устройства я не нашёл: все варианты либо хуже, либо уже отклонены вами.')));
    },
    versions() {
      if (!S.hist) { loadPart('hist', get(P('/history') + br())); return spin; }
      return block('', `<div class="spc-acts">${btn('✏️ Новый черновик', 'newBranch', '', 'btn-p')}</div>` +
          hint('Черновик — отдельная линия правок. Его можно свести с основной версией по полям или удалить.'))
        + block('Журнал решений', S.hist.versions.map((v, i) => `<div class="spc-card"><b>${esc(v.reason || v.source_label)}</b>` +
          hint(`${new Date(v.created_at).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'})} · ${v.source_label}`) +
          list(v.changes.slice(0, 4), ICON) + (v.changes.length > 4 ? hint(`и ещё ${v.changes.length - 4}`) : '') +
          `<div class="spc-acts">${v.parent_id ? btn('Отменить это решение', 'undo', v.id) : ''}${i ? btn('Вернуть эту версию', 'restore', v.id) : ''}` +
          v.changes.filter(c => c.kind === 'del' && !S.d.space.nodes[c.id]).slice(0, 3).map(c => btn('Вернуть ' + c.text, 'revive', v.parent_id + '|' + c.id)).join('') +
          '</div></div>').join('') + (S.hist.versions.length >= 200 ? hint('Показаны последние 200 решений, более ранние хранятся в проекте.') : ''));
    },
    facts() {
      const cl = {known: 'good', assumed: 'warn', stale: 'bad', missing: 'bad'};
      return block('', hint('Пишите в текстах {{цена}} вместо самой цены. Когда факт изменится или устареет, вы увидите каждый текст, который на нём держится.') +
          `<div class="spc-acts">${btn('+ Факт', 'fact', '', 'btn-p')}</div>`)
        + block('', S.d.facts.map(f => `<div class="spc-card ${cl[f.status]}"><b>${esc(f.key)}</b>: ${esc(f.value || '—')}` +
          hint([f.status_label, f.source_label, f.ref, f.valid_days ? `проверять раз в ${f.valid_days} дн.` : ''].filter(Boolean).join(' · ')) +
          (f.used_in.length ? hint('Держатся: ' + f.used_in.map(u => u.title).join(', ')) : hint('Нигде не используется')) +
          `<div class="spc-acts">${btn(f.value ? 'Изменить' : 'Заполнить', 'fact', f.key)}${f.value ? btn('Проверил, верно', 'factOk', f.key) + btn('История', 'factLog', f.key) + btn('Удалить', 'factDel', f.key) : ''}</div></div>`).join('')
          || UI.empty('Фактов пока нет'));
    },
    ship() {
      const t = S.d.truth, c = t.counts || {};
      if (S.branch !== 'main') return block('', UI.empty('Выпускается только основная версия. Сначала примите черновик.'));
      if (!t.community) {
        const used = new Set((S.list || {projects: []}).projects.map(p => p.community_id));
        const free = ((S.list || {}).communities || []).filter(x => !used.has(x.id));
        return newGroup(t.creating) + (free.length && !(t.creating && t.creating.active) ? block('Или записать в сообщество', free.map(x => row('🏛 ' + x.title, 'его разделы и тексты заменит проект', 'apply', x.id)).join('')) : '');
      }
      const st = {idea: '💡 только в проекте', saved: '📝 записано, в группе ещё нет', stuck: '⛔ прервано'};
      return (t.drift ? block('', `<div class="spc-card bad"><b>Сообщество меняли мимо проекта</b>${hint('Заберите эти правки, иначе запись проекта их бы затёрла.')}` +
          `<div class="spc-acts">${btn('Забрать правки', 'pull', '', 'btn-p')}</div></div>`) : '')
        + block('🏛 ' + t.community.title, `<div class="spc-card">` +
          `<div class="spc-li">💡 Только в проекте: <b>${Number(c.idea) || 0}</b></div><div class="spc-li">📝 Записано, в группе ещё нет: <b>${Number(c.saved) || 0}</b></div>` +
          `<div class="spc-li">✅ Подтверждено в Telegram: <b>${Number(c.live) || 0}</b></div>${c.stuck ? `<div class="spc-li">⛔ Прервано: <b>${c.stuck}</b></div>` : ''}` +
          (t.error ? hint(t.error) : '') +
          `<div class="spc-acts">${t.changed && !t.drift ? btn('Записать в сообщество', 'apply', t.community.id, 'btn-p') : ''}` +
          `${btn('Открыть развёртывание', 'deploy', t.community.id, t.changed ? '' : 'btn-p')}</div>${hint('Запись меняет только настройки сообщества. В группу изменения попадут из «Развёртывания» по вашему подтверждению.')}</div>`)
        + (t.left_behind && t.left_behind.length ? block('', `<div class="spc-card warn">Темы удалённых разделов останутся в группе: ${esc(t.left_behind.join(', '))}. Развёртывание тем не удаляет.</div>`) : '')
        + (t.items.length ? block('Что ещё не в группе', t.items.map(i => `<div class="spc-li">${esc(i.label)}<span class="spc-hint">${st[i.state]}${i.note ? ' · ' + esc(i.note) : ''}</span></div>`).join('') +
          (t.items.length >= 120 ? hint('Показаны первые 120, полный список — в «Развёртывании».') : '')) : '');
    },
  };

  // Группа рождается прямо отсюда: одно подтверждение, дальше виден ход, а
  // готовое сообщество сервер сам привяжет к проекту.
  function newGroup(run) {
    clearTimeout(S.poll);
    if (run && run.active) {
      const n = S.seq;
      S.poll = setTimeout(() => { if (n === S.seq && S.tab === 'ship' && $('s-space').classList.contains('show') && !$('spcSheet')) load(); }, 5000);
      return block('Новая группа', `<div class="spc-card warn"><b>⏳ Группа создаётся</b>${hint('Обычно до пары минут. Экран обновится сам, проект свяжется с группой без ваших действий.')}${run.note ? hint('Ждёт: ' + run.note) : ''}</div>`);
    }
    const last = run ? `<div class="spc-card ${run.status === 'done' ? 'good' : 'bad'}"><b>Прошлая попытка</b>${hint(run.note || 'Завершилась без пояснения')}</div>` : '';
    if (!S.cb) { loadPart('cb', api('/api/miniapp/cb/overview')); return block('Новая группа', last + spin); }
    const accs = S.cb.accounts || [];
    return block('Новая группа', last + `<div class="spc-card">` + (accs.length
      ? hint('Ваш аккаунт создаст группу с темами, бот станет администратором и развернёт разделы проекта.') +
        `<label class="spc-lbl">Каким аккаунтом<select class="inp" id="spcAcc"><option value="">Любым подходящим</option>${accs.map(a => `<option value="${esc(a.id)}">${esc(a.label)}</option>`).join('')}</select></label>`
      : hint('Чтобы создать группу отсюда, нужен подключённый аккаунт Telegram. Или создайте группу сами и привяжите её.')) +
      `<div class="spc-acts">${accs.length ? btn('🚀 Создать группу', 'birth', '', 'btn-p') : ''}${btn('Группа уже есть', 'template', '')}</div></div>`);
  }

  function lifeHtml() {
    if (!S.life) { loadPart('life', get(P('/life')).catch(e => ({err: errRu(e)}))); return spin; }
    if (S.life.err) return `<div class="spc-card bad"><b>Не удалось посчитать активность</b>${hint(S.life.err)}<div class="spc-acts">${btn('Повторить', 'lifeAgain', '')}</div></div>`;
    const L = S.life, st = {silent: '⚪️ тихо', reference: '📌 для чтения', absent: '📝 ещё не в группе'};
    return `<div class="spc-card ${L.enough && !L.findings.length ? 'good' : ''}"><b>${L.enough ? (L.findings.length ? 'Есть что поправить' : 'Разделы живут') : 'Данных пока мало'}</b>` +
      hint(L.need || `Сообщений за ${L.days} дн.: ${L.total}. Считаем только количество, тексты не читаем.`) +
      (L.rows.length ? `<details><summary class="spc-li">По разделам · ${L.rows.length}</summary>${L.rows.map(r => `<div class="spc-li">${esc(r.title)}: ${st[r.state] || '🟢 ' + Number(r.messages)}</div>`).join('')}</details>` : '') + '</div>' +
      (S.branch === 'main' ? L.findings.map((f, i) => finding(f, 'L' + i)).join('') : '');
  }

  // Вкладка с отдельным запросом: ответ рисуем, только если её ещё смотрят.
  function loadPart(key, promise) {
    const n = S.seq;
    promise.then(d => { if (n !== S.seq) return; S[key] = d; if ($('spcPane')) pane(); })
      .catch(e => { if (n === S.seq && $('spcPane')) $('spcPane').innerHTML = errHtml(errRu(e), "openSpaces('project')"); });
  }

  function finding(f, i) {
    return `<div class="spc-card ${f.level === 'error' ? 'bad' : 'warn'}"><b>${esc(f.title)}</b>${hint(f.why || '')}` +
      (i < 0 ? '' : `<div class="spc-acts">${(f.fixes || []).map((x, k) => btn('🔧 ' + x.label, 'fix', i + '|' + k, k ? '' : 'btn-p')).join('')}` +
        (f.nodes || []).filter(id => S.d.space.nodes[id]).slice(0, 2).map(id => btn('Открыть ' + name(id), 'edit', id)).join('') + '</div>') + '</div>';
  }

  // ── Представления одной модели ────────────────────────────────────────────
  const move = (id, k, n) => `<button type="button" class="spc-ib" data-a="up" data-v="${esc(id)}" aria-label="Выше: ${esc(name(id))}"${k ? '' : ' disabled'}>↑</button>` +
    `<button type="button" class="spc-ib" data-a="down" data-v="${esc(id)}" aria-label="Ниже: ${esc(name(id))}"${k < n - 1 ? '' : ' disabled'}>↓</button>`;
  const vws = {
    tree() {
      if (S.d.kind !== 'community') {
        return nodes('page').map(([id], k, a) => block('', row(name(id), '', 'edit', id, move(id, k, a.length)) +
          nodes('tile', id).map(([t, n], j, b) => `<div class="spc-sub">${row(name(t), why(n), 'edit', t, move(t, j, b.length))}</div>`).join('') +
          `<div class="spc-acts">${btn('+ Модуль', 'addTile', id)}</div>`)).join('') + block('', `<div class="spc-acts">${btn('+ Страница', 'add', 'page', 'btn-p')}</div>`);
      }
      return block('Роли', nodes('persona').map(([id, n]) => row(mark(id) + name(id), why(n), 'edit', id)).join('') + `<div class="spc-acts">${btn('+ Роль', 'add', 'persona')}</div>`)
        + block('Разделы', nodes('section').map(([id, n], k, a) => row(mark(id) + name(id) + (n.enabled ? '' : ' · выключен'), why(n), 'edit', id, move(id, k, a.length)) +
          nodes('post', id).map(([p]) => `<div class="spc-sub">${row('📄 ' + name(p), '', 'edit', p)}</div>`).join('')).join('')
          + `<div class="spc-acts">${btn('+ Раздел', 'add', 'section', 'btn-p')}</div>`)
        + block('Общее', Object.keys(S.d.catalog.types).filter(t => spec(t).single).map(t => row(mark(t) + name(t), why(S.d.space.nodes[t]), 'edit', t)).join(''));
    },
    graph() {
      const L = nodes('persona').map(x => x[0]), E = S.d.edges, hit = new Set(E.flatMap(e => [e.from, e.to]));
      const R = nodes('section').map(x => x[0]).concat(Object.keys(S.d.catalog.types).filter(t => spec(t).single && hit.has(t)));
      const H = 42, at = {}, h = Math.max(L.length, R.length) * H + 8, sel = S.sel && S.d.space.nodes[S.sel] ? S.sel : '';
      L.forEach((id, i) => { at[id] = [2, i * H + 6, 118]; });
      R.forEach((id, i) => { at[id] = [178, i * H + 6, 138]; });
      const near = new Set([sel]);
      const lines = E.filter(e => at[e.from] && at[e.to]).map(e => {
        const a = at[e.from], b = at[e.to], on = sel && (e.from === sel || e.to === sel), y1 = a[1] + 16, y2 = b[1] + 16;
        if (on) { near.add(e.from); near.add(e.to); }
        const p = a[0] < 100 ? `M120 ${y1} C150 ${y1} 148 ${y2} 178 ${y2}` : `M316 ${y1} C340 ${y1} 340 ${y2} 316 ${y2}`;
        return `<path class="${on ? 'on' : ''}" d="${p}"/>`;
      }).join('');
      const cut = s => { const a = Array.from(s); return a.length > 16 ? a.slice(0, 15).join('') + '…' : s; };
      const boxes = L.concat(R).map(id => { const [x, y, w] = at[id];
        return `<g class="${id === sel ? 'on' : sel && !near.has(id) ? 'dim' : ''}" data-a="sel" data-v="${esc(id)}" role="button" tabindex="0" aria-label="${esc(name(id))}"><rect x="${x}" y="${y}" width="${w}" height="32" rx="9"/><text x="${x + 8}" y="${y + 20}">${esc(mark(id) + cut(name(id)))}</text></g>`; }).join('');
      const rel = sel ? E.filter(e => e.from === sel || e.to === sel) : [];
      return block('', hint(sel ? '' : 'Слева роли, справа то, на что они опираются. Нажмите, чтобы увидеть связи.') +
        `<svg class="spc-g" viewBox="0 0 342 ${h}" role="group" aria-label="Связи проекта">${lines}${boxes}</svg>`)
        + (sel ? block(name(sel), `<div class="spc-card">${rel.map(e => `<div class="spc-li">${e.from === sel ? '→ ' + esc(name(e.to)) : '← ' + esc(name(e.from))}<span class="spc-hint">${esc(e.rel)}</span></div>`).join('') || hint('Ни с чем не связан')}` +
          `<div class="spc-acts">${btn('Изменить', 'edit', sel, 'btn-p')}</div></div>`) : '');
    },
    cards() {
      return block('', nodes('section').map(([id, n]) => {
        const need = S.d.edges.filter(e => e.to === id), b = bad(id);
        return `<div class="spc-card ${b.some(f => f.level === 'error') ? 'bad' : b.length ? 'warn' : ''}"><b>${esc(name(id))}</b>${hint(n.purpose || n.description)}` +
          (need.length ? `<div class="spc-li">Нужен: ${esc([...new Set(need.map(e => name(e.from)))].join(', '))}</div>` : hint('Никто из ролей на него не опирается')) +
          (why(n) ? hint('Почему здесь: ' + why(n)) : '') + b.map(f => `<div class="spc-li">🔴 ${esc(f.title)}</div>`).join('') +
          `<div class="spc-acts">${btn('Изменить', 'edit', id)}</div></div>`; }).join('') || UI.empty('Разделов пока нет'));
    },
    phone() {
      const N = S.d.space.nodes, t = S.topic && N[S.topic] ? S.topic : '';
      if (t) {
        const n = N[t], msgs = [n.description, n.rules.length ? 'Правила раздела:\n' + n.rules.map(r => '• ' + r).join('\n') : '', n.welcome]
          .concat(nodes('post', t).map(([, p]) => (p.title ? p.title + '\n\n' : '') + (p.text || p.body || ''))).filter(Boolean);
        return block('', `<div class="spc-ph"><div class="spc-ph-h"><button type="button" class="spc-ib" data-a="topic" data-v="" aria-label="К списку тем">‹</button>${esc(name(t))}</div>` +
          (msgs.map(m => `<div class="spc-msg">${esc(text(m))}</div>`).join('') || `<div class="spc-msg">${esc('Пока пусто')}</div>`) +
          `<div class="spc-hint" style="padding:10px 14px;border-top:1px solid var(--sep)">${n.closed ? '🔒 Писать могут только администраторы' : '💬 Сообщение'}</div></div>`);
      }
      return block('', `<div class="spc-ph"><div class="spc-ph-h">${esc(text(N.group.title || S.d.space.meta.title))}</div>` +
        (N.welcome.enabled && N.welcome.text ? `<div class="spc-msg">${esc(text(N.welcome.text.replace(/\{name\}/g, 'Анна')))}</div>` : '') +
        nodes('section').filter(([, n]) => n.enabled).map(([id, n]) => row(name(id), text(n.purpose || n.description), 'topic', id, n.closed ? '<span class="spc-ib" style="line-height:44px;text-align:center">🔒</span>' : '')).join('') + '</div>' +
        hint('Так увидит группу участник. Факты уже подставлены в тексты.'));
    },
    text() {
      if (S.txt === null) { loadPart('txt', get(P('/script') + br()).then(d => d.text)); return spin; }
      return block('', hint('Тот же проект текстом: правьте, копируйте, присылайте. Неверная строка ничего не сохранит.') +
        `<textarea class="inp spc-code" id="spcText" aria-label="Проект текстом" spellcheck="false">${esc(S.txt)}</textarea>` +
        `<div class="spc-acts">${btn('Сохранить', 'saveText', '', 'btn-p')}${btn('Копировать', 'copyText', '')}</div>`);
    },
    set() {
      return block('Проект', `<div class="spc-card">${hint(S.d.space.meta.goal || 'Назначение не описано')}<div class="spc-acts">${btn('Название, цель, предел разделов', 'edit', 'meta')}</div></div>`)
        + Object.keys(S.d.catalog.types).filter(t => spec(t).single).map(t => { const n = S.d.space.nodes[t];
          return block('', `<div class="spc-card"><b>${esc(name(t))}</b>${spec(t).fields.map(f => `<div class="spc-li">${esc(f.label)}: <b>${esc(showVal(f, n[f.key]))}</b></div>`).join('')}` +
            `<div class="spc-acts">${btn('Изменить', 'edit', t)}</div></div>`); }).join('');
    },
    open() {
      return nodes('page').map(([id]) => block(name(id), `<div class="spc-acts">${nodes('tile', id).map(([t, n]) => btn(name(t), 'run', n.ref, 'btn-p')).join('') || hint('Модулей пока нет')}</div>`)).join('')
        || block('', UI.empty('Страниц пока нет'));
    },
  };
  function showVal(f, v) {
    if (typeof v === 'boolean') return v ? 'да' : 'нет';
    if (Array.isArray(v)) return v.join('; ') || '—';
    const o = (f.options || []).find(x => x[0] === v), s = String(o ? o[1] : v ?? '');
    return s.length > 90 ? s.slice(0, 87) + '…' : s || '—';
  }

  // ── Правки ────────────────────────────────────────────────────────────────
  const META = [{key: 'title', label: 'Название проекта', kind: 'text', limit: 128}, {key: 'goal', label: 'Назначение', kind: 'long', limit: 2000},
    {key: 'max_sections', label: 'Не больше разделов (0 — без предела)', kind: 'int', limit: 60}];

  function field(f, v) {
    const at = `data-f="${esc(f.key)}"`, lim = `maxlength="${Number(f.limit) || 200}"`;
    if (f.kind === 'bool') return `<label class="chk-row spc-lbl sw"><input type="checkbox" ${at}${v ? ' checked' : ''}><span>${esc(f.label)}</span></label>`;
    let c;
    if (f.kind === 'enum') c = `<select class="inp" ${at}>${f.options.map(o => `<option value="${esc(o[0])}"${o[0] === v ? ' selected' : ''}>${esc(o[1] || '—')}</option>`).join('')}</select>`;
    else if (f.kind === 'long' || f.kind === 'list') c = `<textarea class="inp" rows="4" ${at}${f.kind === 'long' ? ' ' + lim : ''}>${esc(Array.isArray(v) ? v.join('\n') : v)}</textarea>`;
    else c = `<input class="inp" ${at} ${f.kind === 'int' ? 'type="number" inputmode="numeric" min="0"' : lim} value="${esc(v)}">`;
    return `<label class="spc-lbl">${esc(f.label)}${f.kind === 'list' ? ' (по одному на строке)' : ''}${c}</label>`;
  }

  // Прочитать форму: только изменённые поля становятся правками.
  function formOps() {
    const {id, fields, now} = S.form, ops = [];
    fields.forEach(f => {
      const el = document.querySelector(`#spcSheet [data-f="${f.key}"]`);
      if (!el) return;
      let v = f.kind === 'bool' ? el.checked : el.value;
      if (f.kind === 'int') v = Number(v) || 0;
      if (f.kind === 'list') v = v.split('\n').map(x => x.trim()).filter(Boolean);
      if (JSON.stringify(v) !== JSON.stringify(now[f.key])) ops.push(id === 'meta' ? {op: 'meta', field: f.key, value: v} : {op: 'set', id, field: f.key, value: v});
    });
    return ops;
  }

  function effects(p) {
    return (p.problems.length ? '<div class="spc-lbl"><b>Появятся проблемы</b></div>' + p.problems.map(f => finding(f, -1)).join('') : '') +
      (p.people.length ? '<div class="spc-lbl"><b>Для людей</b></div>' + fold(p.people, 3) : '') +
      '<div class="spc-lbl"><b>Изменится</b></div>' + (fold(p.changes, 8) || hint('Ничего')) + (p.solved ? hint(`Исчезнет проблем: ${p.solved}`) : '');
  }

  // Правка без потерь сохраняется сразу; с потерями — после явного «всё равно».
  async function change(body, reason, extra) {
    const p = await post(P('/preview'), {branch: S.branch, ...body});
    if (!p.changes.length) { closeSheet(); toast('Изменений нет'); return; }
    S.next = {...body, reason, ...(extra || {})};
    if (!p.problems.length && !p.people.some(x => x.kind === 'lost')) return commit();
    S.dirty = false;
    sheet('Проверьте последствия', effects(p) + `<div class="spc-acts">${btn('Сохранить всё равно', 'commit', '', 'btn-p')}${btn('Не сохранять', 'close', '')}</div>`);
  }

  async function commit() {
    const r = await post(P('/edit'), {branch: S.branch, head: S.d.head, ...S.next});
    done(r, '✅ Сохранено');
  }

  function done(r, msg) {
    closeSheet();
    if (r.conflicts && r.conflicts.length) {
      S.branch = r.branch;
      toast(`⚠️ То же самое изменили в другом месте. Ваша работа цела — она в черновике «${r.branch}»`);
    } else toast(r.merged ? msg + ' и сведено с параллельной правкой' : msg);
    loadList();
    return load();
  }

  async function mergeSheet() {
    const m = S.mrg, p = await post(P('/merge'), {from: m.from, to: 'main', choose: m.choose});
    m.heads = p.heads;
    if (!m.all) m.all = p.conflicts;
    const pick = (c, side, label, v) => `<button type="button" class="btn ${m.choose[c.ref] === side ? 'btn-p' : 'btn-s'}" aria-pressed="${m.choose[c.ref] === side}" data-a="pick" data-v="${esc(side + '|' + c.ref)}">${label}: ${esc(showVal({}, v))}</button>`;
    sheet(`Принять «${m.from}»`, (m.all.length ? '<div class="spc-lbl"><b>Одно и то же изменено по-разному — выберите</b></div>' + m.all.map(c =>
      `<div class="spc-card ${m.choose[c.ref] ? 'good' : 'warn'}"><b>${esc(c.label)}</b>${hint('Было: ' + showVal({}, c.base))}<div class="spc-acts">${pick(c, 'ours', 'Основная', c.ours)}${pick(c, 'theirs', 'Черновик', c.theirs)}</div></div>`).join('') : '') +
      (p.semantic.length ? '<div class="spc-lbl"><b>По отдельности верно, вместе — ошибка</b></div>' + p.semantic.map(f => finding(f, -1)).join('') : '') + effects(p) +
      `<div class="spc-acts">${p.conflicts.length ? hint(`Осталось решить: ${p.conflicts.length}`) : btn('Принять в основную', 'mergeSave', '', 'btn-p')}</div>`);
  }

  async function advise(i, branch) {
    const o = S.adv.options[Number(i)];
    if (branch) S.branch = (await post(P('/branch'), {name: '', branch: S.branch})).branch;
    S.next = {ops: o.ops, reason: `Совет «${o.title}»`, advice: true};
    return commit();
  }

  function swap(id, dir) {
    const n = S.d.space.nodes[id], a = nodes(n.type, n.parent), i = a.findIndex(x => x[0] === id), p = k => a[k] ? a[k][1].pos : null;
    const near = p(i + dir), far = p(i + 2 * dir);
    if (near === null) return null;
    return change({ops: [{op: 'set', id, field: 'pos', value: far === null ? near + dir : (near + far) / 2}]}, `Место: ${name(id)}`);
  }

  async function make(body) {
    const r = await post('', body);
    closeSheet();
    await act.open(r.id);
    loadList();
  }

  const uniq = p => { let i = 1; while (S.d.space.nodes[p + i]) i++; return i; };
  const own = {src: 'owner', text: ''};

  // ── Действия ──────────────────────────────────────────────────────────────
  const act = {
    async close() { if (S.dirty && !await askConfirm('Закрыть без сохранения?')) return; closeSheet(); },
    tab(v) { S.tab = v; draw(); },
    view(v) { S.view = v; pane(); },
    branch(v) { S.branch = v; return load(); },
    sel(v) { S.sel = S.sel === v ? '' : v; pane(); },
    topic(v) { S.topic = v; pane(); },
    open(v) {
      S.pid = Number(v); S.tab = 'build'; S.view = 'tree'; S.branch = 'main'; S.sel = S.topic = ''; S.d = null;
      screen('s-space', '🧬 Проект');
      $('s-space-b').innerHTML = spin;
      push('s-space');
      return load();
    },
    new(kind) {
      const said = S.said || '';
      S.said = '';
      S.make = {kind};
      const wb = kind === 'workbench';
      sheet(wb ? 'Моё рабочее место' : 'Опишите сообщество', hint(wb ? 'По строке на страницу: название, двоеточие и нужные модули.'
          : 'Для кого оно, что люди там делают, чего быть не должно. Можно указать предел: «до 6 разделов».') +
        `<textarea class="inp" id="spcGoal" rows="5" maxlength="4000" style="margin-top:8px" aria-label="Описание" placeholder="${wb ? 'Утро: Входящие, CRM&#10;Рассылки: Рассылки, Шаблоны, Запланировано' : 'Клуб предпринимателей: знакомства, вакансии, предложения услуг. Без рекламы, до 7 разделов'}"></textarea>` +
        `<div class="spc-acts">${btn('Собрать проект', 'compile', '', 'btn-p')}${wb ? '' : btn('✨ Собрать с ИИ', 'compile', 'ai')}</div><div id="spcDraft" style="margin-top:12px"></div>`);
      if (!said) { $('spcGoal').focus(); return null; }
      $('spcGoal').value = said;
      return act.compile('');
    },
    async compile(ai) {
      const t = $('spcGoal').value.trim(), box = $('spcDraft'), body = {kind: S.make.kind, text: t, ai: !!ai};
      if (!t) { toast('Опишите словами, что нужно'); return; }
      box.innerHTML = spin;
      let r;
      try { r = await api('/api/miniapp/spaces/compile', {method: 'POST', body: JSON.stringify(body)}); }
      catch (e) { box.innerHTML = ''; toast('⚠️ ' + errRu(e)); return; }
      S.make.body = {...body, ...(r.space ? {space: r.space} : {})};
      box.innerHTML = '<div class="spc-acts" style="margin:0 0 10px">' + btn('Создать этот проект', 'create', '', 'btn-p') + '</div>' + draftHtml(r);
      box.scrollIntoView({block: 'start'});
    },
    // Текст поправили после показа — сначала снова показываем, что получится.
    create() { return $('spcGoal').value.trim() === S.make.body.text ? make(S.make.body) : act.compile(S.make.body.ai ? 'ai' : ''); },
    fromCom(v) { return make({community_id: Number(v)}); },
    fromTpl(v) { return make({template: v}); },
    edit(id) {
      const n = id === 'meta' ? S.d.space.meta : S.d.space.nodes[id], fields = id === 'meta' ? META : spec(n.type).fields;
      const single = id === 'meta' || spec(n.type).single, w = id === 'meta' ? '' : why(n);
      S.form = {id, fields, now: n};
      sheet(id === 'meta' ? 'Проект' : name(id), (w ? hint('Почему здесь: ' + w) : '') + (id === 'meta' ? '' : bad(id).map(f => finding(f, -1)).join('')) +
        fields.filter(f => f.key !== 'ref').map(f => field(f, n[f.key])).join('') +
        `<div class="spc-acts">${btn('Сохранить', 'save', '', 'btn-p')}${n.type === 'section' ? btn('+ Материал', 'addPost', id) : ''}` +
        `${single ? '' : btn('Удалить', 'del', id)}</div>`);
    },
    save() { return change({ops: formOps()}, S.form.id === 'meta' ? 'Настройки проекта' : 'Правка: ' + name(S.form.id)); },
    commit,
    del(id) { return change({ops: [{op: 'del', id}]}, 'Удалено: ' + name(id)); },
    up(id) { return swap(id, -1); },
    down(id) { return swap(id, 1); },
    add(type) {
      const f = spec(type).fields.filter(x => ['title', 'emoji', 'func', 'purpose', 'role'].includes(x.key));
      S.add = {type};
      const used = new Set(nodes('persona').map(x => x[1].role));
      sheet('Новое: ' + spec(type).title.toLowerCase(), f.map(x => field(x.key === 'role' ? {...x, options: x.options.filter(o => !used.has(o[0]))} : x, '')).join('') +
        `<div class="spc-acts">${btn('Добавить', 'addSave', '', 'btn-p')}</div>`);
    },
    addSave() {
      const {type, parent} = S.add, node = {type, why: own, parent: parent || ''}, last = nodes(type, parent || '').pop();
      document.querySelectorAll('#spcSheet [data-f]').forEach(el => { node[el.dataset.f] = el.value.trim(); });
      if ('title' in node && !node.title) { toast('Впишите название'); return null; }
      const pre = {section: 's:new_', persona: 'r:', page: 'g:page_', post: 'p:new_'}[type], i = uniq(pre);
      node.pos = last ? last[1].pos + 1 : 1;
      node.key = type === 'persona' ? node.role : pre.slice(2) + i;
      if (type === 'section') node.enabled = true;
      return change({ops: [{op: 'add', id: type === 'persona' ? pre + node.role : pre + i, node}]}, 'Добавлено: ' + (node.title || spec(type).title));
    },
    addPost(id) {
      S.add = {type: 'post', parent: id};
      sheet('Новый материал', spec('post').fields.filter(x => x.kind === 'text' || x.kind === 'long').slice(0, 2).map(x => field(x, '')).join('') +
        `<div class="spc-acts">${btn('Добавить', 'addSave', '', 'btn-p')}</div>`);
    },
    addTile(id) {
      const by = {};
      S.add = {page: id};
      S.d.modules.forEach((m, i) => { (by[m.group] = by[m.group] || []).push([m, i]); });
      sheet('Какой модуль добавить', Object.entries(by).map(([g, ms]) => `<div class="spc-lbl"><b>${esc(g)}</b></div><div class="spc-acts" style="margin-top:4px">${ms.map(([m, i]) => btn(m.label, 'tilePick', i)).join('')}</div>`).join(''));
    },
    tilePick(i) {
      const m = S.d.modules[Number(i)], page = S.add.page, k = uniq('t:new_'), last = nodes('tile', page).pop();
      return change({ops: [{op: 'add', id: 't:new_' + k, node: {type: 'tile', key: 'new_' + k, parent: page, pos: last ? last[1].pos + 1 : 1, ref: m.ref, label: m.label, why: own}}]}, 'Добавлен модуль: ' + m.label);
    },
    // Модуль открывает тот же обработчик, что и плитка «Разделов»: прав это не добавляет.
    run(ref) {
      const k = ref.slice(ref.indexOf(':') + 1), M = _mpS();
      if (ref.startsWith('action:')) return M.action(k);
      const t = M.tile(k);
      if (!t) { toast('⚠️ Модуль недоступен'); return null; }
      return t.click();
    },
    fix(v) { const [i, k] = v.split('|'), f = i[0] === 'L' ? S.life.findings[i.slice(1)] : S.d.findings[i]; return change({ops: f.fixes[k].ops}, f.fixes[k].label); },
    lifeAgain() { S.life = null; pane(); },
    takeAdvice(i) { return advise(i, false); },
    draftAdvice(i) { return advise(i, true); },
    async rejectAdvice(i) { await post(P('/reject'), {id: S.adv.options[Number(i)].id}); S.adv = null; pane(); },
    saveText() { return change({text: $('spcText').value}, 'Правка текстом'); },
    async copyText() { await navigator.clipboard.writeText($('spcText').value); toast('Скопировано'); },
    async newBranch() { S.branch = (await post(P('/branch'), {name: '', branch: S.branch})).branch; S.tab = 'build'; toast(`Создан «${S.branch}»`); loadList(); return load(); },
    async dropBranch(v) {
      if (!await askConfirm(`Удалить «${v}»? Правки из него в основную версию не попадут.`)) return null;
      await post(P('/branch/delete'), {name: v});
      S.branch = 'main'; loadList();
      return load();
    },
    merge(v) { S.mrg = {from: v, choose: {}}; return mergeSheet(); },
    pick(v) { const i = v.indexOf('|'); S.mrg.choose[v.slice(i + 1)] = v.slice(0, i); return mergeSheet(); },
    async mergeSave() {
      const m = S.mrg;
      await post(P('/merge'), {from: m.from, to: 'main', choose: m.choose, save: true, heads: m.heads});
      // Принятый черновик больше не нужен: его правки и версии остаются в журнале.
      await post(P('/branch/delete'), {name: m.from});
      S.branch = 'main';
      return done({}, '✅ Черновик принят');
    },
    async undo(v) { return done(await post(P('/undo'), {branch: S.branch, head: S.d.head, version: Number(v)}), '✅ Решение отменено, остальное сохранено'); },
    async restore(v) {
      const p = await post(P('/preview'), {branch: S.branch, version: Number(v)});
      if (!p.changes.length) { toast('Эта версия не отличается от нынешней'); return; }
      sheet('Вернуть эту версию?', effects(p) + `<div class="spc-acts">${btn('Вернуть', 'restoreOk', v, 'btn-p')}${btn('Оставить как есть', 'close', '')}</div>`);
    },
    async restoreOk(v) { return done(await post(P('/restore'), {branch: S.branch, head: S.d.head, version: Number(v)}), '✅ Версия возвращена'); },
    async revive(v) {
      const i = v.indexOf('|');
      return done(await post(P('/restore'), {branch: S.branch, head: S.d.head, version: Number(v.slice(0, i)), node: v.slice(i + 1)}), '✅ Возвращено');
    },
    fact(k) {
      const f = S.d.facts.find(x => x.key === k) || {}, src = [['owner', 'знаю сам'], ['document', 'из документа'], ['url', 'со страницы'], ['guess', 'предположение']];
      sheet(k ? 'Факт «' + k + '»' : 'Новый факт', (k ? '' : field({key: 'key', label: 'Ключ — одно слово, например цена', kind: 'text', limit: 40}, '')) +
        field({key: 'value', label: 'Значение', kind: 'long', limit: 1000}, f.value || '') + field({key: 'source', label: 'Откуда известно', kind: 'enum', options: src}, f.source || 'owner') +
        field({key: 'ref', label: 'Документ или ссылка', kind: 'text', limit: 500}, f.ref || '') + field({key: 'valid_days', label: 'Перепроверять раз в столько дней (0 — не нужно)', kind: 'int'}, f.valid_days || 0) +
        `<div class="spc-acts">${btn('Сохранить', 'factSave', k, 'btn-p')}</div>`);
    },
    async factSave(k) {
      const b = {key: k};
      document.querySelectorAll('#spcSheet [data-f]').forEach(el => { b[el.dataset.f] = el.value; });
      await post(P('/fact'), b);
      return done({}, '✅ Факт записан');
    },
    async factOk(k) {
      const f = S.d.facts.find(x => x.key === k);
      await post(P('/fact'), {key: k, value: f.value, source: ['guess', 'ai'].includes(f.source) ? 'owner' : f.source, ref: f.ref, valid_days: f.valid_days});
      return done({}, '✅ Подтверждено сегодня');
    },
    async factDel(k) {
      if (!await askConfirm(`Удалить факт «${k}»? Тексты с ним останутся без значения.`)) return null;
      await post(P('/fact/delete'), {key: k});
      return done({}, 'Факт удалён');
    },
    async factLog(k) {
      const d = await get(P('/fact/history') + '?key=' + encodeURIComponent(k)), a = {set: '✏️', confirm: '✅ подтверждён', delete: '➖ удалён'};
      sheet('История: ' + k, d.fact_log.map(x => `<div class="spc-li">${a[x.action] || ''} ${esc(x.value || '')}<span class="spc-hint">${esc(String(x.created_at).slice(0, 10))}${x.ref ? ' · ' + esc(x.ref) : ''}</span></div>`).join(''));
    },
    async apply(v) {
      const c = S.d.truth.community || S.list.communities.find(x => x.id === Number(v)), first = !S.d.truth.community;
      if (!await askConfirm(`Записать проект в сообщество «${c ? c.title : ''}»?` + (first ? ' Его разделы и тексты будут заменены проектом.' : '') + ' Группа в Telegram изменится только после развёртывания.')) return null;
      await post(P('/apply'), {head: S.d.head, community_id: Number(v)});
      return done({}, '✅ Записано. Осталось развернуть');
    },
    async pull() {
      const r = await post(P('/pull'));
      if (r.merged) return done({}, '✅ Правки сообщества в проекте');
      S.branch = r.branch;
      return done({}, `⚠️ Есть спорные места — решите их в черновике «${r.branch}»`);
    },
    deploy(v) { return openCbCommunity(Number(v), 'deploy'); },
    async birth() {
      const acc = $('spcAcc').value;
      if (!await askConfirm('Создать новую группу в Telegram вашим аккаунтом и развернуть в ней этот проект? Создание группы нельзя отменить.')) return null;
      const t = await post(P('/template'));
      await api('/api/miniapp/cb/create_group', {method: 'POST', body: JSON.stringify({template_key: t.key, lang: t.lang, account_id: acc || null})});
      return done({}, '🚀 Создаём группу');
    },
    async template() {
      const t = await post(P('/template'));
      await openCommunityBuilder();
      cbWizardStart();
      CB.wizard.template = t.key;
      cbWizardRender();
      toast('Проект выбран шаблоном');
    },
  };

  SPROJ = (w, a) => {
    if (w === 'reload') return loadList();
    if (w === 'project') return a ? act.open(a) : load();
    css();
    screen('s-spaces', '🧬 Проекты сообществ');
    push('s-spaces');
    if (w !== 'new') return loadList();
    // Описание уже написали на предыдущем экране — сразу показываем, что вышло.
    loadList();
    S.said = String(a || '').trim();
    return act.new('community');
  };
  return SPROJ(what, arg);
}
