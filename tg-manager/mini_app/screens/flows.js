// ── «🧩 Конструктор»: цепочки из узлов-модулей, как в n8n ──────────────────
// Модули Infragram жили каждый сам по себе. Здесь владелец собирает цепочку
// на схеме: узел запуска (событие, расписание, вебхук, вручную) → условия,
// паузы, переменные → действия модулей (уведомить, написать через бота, тег,
// сделка в CRM, сценарий, HTTP-запрос). Узлы перетаскиваются, связь ведётся
// нажатием на выход узла и затем на узел, куда вести.
//
// Каталог узлов, подписи и проверка схемы — на сервере
// (services/flow_engine.py): экран только рисует. Исполнитель —
// services/flow_runtime.py; «Выполнить» заводит прогон, а экран опрашивает
// его и подсвечивает узлы: прошёл, ошибка, ждёт паузы.
'use strict';

// Состояние и весь код экрана — внутри одной функции: в странице остаются
// только четыре имени (бюджет первого открытия, tests/test_miniapp_lazy.py).
// Обработчики разметки зовут flw('имя', …).
let FLW = null;

// Разметка двух экранов строится здесь, а не лежит в index.html: монолит
// страницы только худеет (deploy/scripts/miniapp_layer_budget.py).
function openFlows() { return _flwApi()._openFlows(); }
function loadFlows() { return _flwApi()._loadFlows(); }
function openFlowEditor(id) { return _flwApi()._openFlowEditor(id); }
function flw(name, ...args) {
  const f = _flwApi()[name];
  return typeof f === 'function' ? f(...args) : undefined;
}

function _flwApi() {
  if (FLW && FLW.api) return FLW.api;
  function _flwState() {
    if (!FLW) FLW = {cat: null, flow: null, sel: null, link: null, view: {x: 24, y: 24, k: 1},
                     saveT: 0, saving: false, dirty: false, run: null, pollT: 0, seq: 0};
    return FLW;
  }

  function _flwScreens() {
    if (document.getElementById('s-flows')) return;
    const host = (document.getElementById('s-actionlog') || document.querySelector('.screen')).parentNode;
    const back = '<div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>';
    host.insertAdjacentHTML('beforeend', `
      <div class="screen" id="s-flows" data-reload="loadFlows"><div class="hdr">${back}
        <div class="hdr-title">🧩 Конструктор</div>
        <div class="hdr-meta"><button class="btn btn-p" style="padding:7px 14px;font-size:var(--fs-md)" onclick="flw('flwNewSheet')">+ Цепочка</button></div></div>
        <div class="sub-sb"><div id="flwList" style="margin:0 16px"></div></div></div>
      <div class="screen" id="s-flowedit"><div class="hdr">${back}
        <div class="hdr-title" id="flwTitle">🧩 Цепочка</div><div class="hdr-meta" id="flwHdr"></div></div>
        <div id="flwEditor"></div></div>`);
  }

  function _openFlows() {
    _flwScreens();
    push('s-flows');
    loadFlows();
  }

  async function _loadFlows() {
    const box = document.getElementById('flwList');
    if (!box) return;
    box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
    let d;
    try { d = await api('/api/miniapp/flows'); }
    catch (e) { box.innerHTML = errHtml(errRu(e), 'loadFlows()'); return; }
    const items = d.items || [];
    const intro = '<div style="color:var(--hint);font-size:var(--fs-sm);margin:4px 0 12px;line-height:1.5">' +
      'Соберите цепочку из модулей: когда что-то случилось — проверить условие и сделать действия ' +
      'в CRM, боте или другой системе. Без ИИ, токены не тратятся.</div>' +
      '<button type="button" class="btn btn-s" style="width:100%;margin-bottom:12px;white-space:normal" onclick="openSpaces()">🧬 Спроектировать сообщество словами</button>';
    if (!items.length) {
      box.innerHTML = intro + empty('🧩', 'Цепочек пока нет',
        'Начните с готовой — например, «новый заказ → уведомить меня, тег и сделка»',
        {label: '+ Создать цепочку', fn: "flw('flwNewSheet')"});
      return;
    }
    const st = {done: '✅', failed: '❌', waiting: '⏸', running: '⏳', cancelled: '⏹'};
    box.innerHTML = intro + '<div class="lst">' + items.map(f =>
      `<div class="li tap" role="button" tabindex="0" onclick="openFlowEditor(${Number(f.id)})">
         <div class="row-body"><div class="row-name">${esc(f.name || 'Цепочка')}</div>
           <div class="li-sub wrap">${f.is_active ? '🟢 Включена' : '⚪️ Выключена'} · узлов: ${Number(f.nodes) || 0}` +
           `${(f.triggers || []).length ? ' · ' + esc(f.triggers.join(', ')) : ''}` +
           `${f.last_status ? ' · последний запуск ' + (st[f.last_status] || '') : ''}</div>
           ${f.last_status === 'failed' && f.last_error ? `<div class="li-sub wrap" style="color:var(--red)">${esc(f.last_error)}</div>` : ''}</div>
         <span class="chev">›</span></div>`).join('') + '</div>';
  }

  async function _flwCatalog() {
    const S = _flwState();
    if (!S.cat) S.cat = await api('/api/miniapp/flows/catalog');
    return S.cat;
  }

  async function flwNewSheet() {
    let cat;
    try { cat = await _flwCatalog(); } catch (e) { toast('⚠️ ' + errRu(e)); return; }
    const rows = [{key: '', label: 'Пустая цепочка'}].concat(cat.templates || []).map(t =>
      `<div class="li tap" role="button" tabindex="0" onclick="flw('flwCreate','${escJs(t.key)}')">
         <div class="row-body"><div class="row-name">${t.key ? '📋 ' : '➕ '}${esc(t.label)}</div></div>
         <span class="chev">›</span></div>`).join('');
    _flwSheet('Новая цепочка', '<div class="lst">' + rows + '</div>');
  }

  async function flwCreate(tpl) {
    _flwSheetClose();
    let d;
    try { d = await api('/api/miniapp/flows', {method: 'POST', body: JSON.stringify({template: tpl || ''})}); }
    catch (e) { toast('⚠️ ' + errRu(e)); return; }
    openFlowEditor(d.flow.id);
  }

  // ── Редактор ────────────────────────────────────────────────────────────────

  function _flwCss() {
    if (document.getElementById('flwCss')) return;
    const st = document.createElement('style');
    st.id = 'flwCss';
    st.textContent = `
  #flwEditor{display:flex;flex-direction:column;height:calc(var(--tg-viewport-stable-height,100vh) - 64px)}
  .flw-bar{display:flex;gap:6px;padding:6px 12px;overflow-x:auto;align-items:center;flex:0 0 auto}
  .flw-bar .btn{padding:7px 12px;font-size:var(--fs-sm);white-space:nowrap}
  .flw-note{margin:0 12px 6px;padding:8px 10px;border-radius:10px;font-size:var(--fs-sm);line-height:1.45;background:var(--bg2);border:1px solid var(--sep)}
  .flw-note.bad{border-color:var(--red)}.flw-note.ok{border-color:var(--green)}
  .flw-cv{position:relative;flex:1 1 auto;overflow:hidden;touch-action:none;background:
    radial-gradient(circle,var(--sep) 1px,transparent 1px) 0 0/22px 22px;border-top:1px solid var(--sep)}
  .flw-world{position:absolute;left:0;top:0;transform-origin:0 0}
  .flw-edges{position:absolute;left:0;top:0;width:1px;height:1px;overflow:visible;pointer-events:none}
  .flw-edges path.e{fill:none;stroke-width:2.2}
  .flw-edges path.h{fill:none;stroke:transparent;stroke-width:16;pointer-events:stroke;cursor:pointer}
  .flw-edges text{font-size:var(--fs-xs);fill:var(--hint)}
  .flw-node{position:absolute;width:170px;height:64px;border-radius:12px;background:var(--bg2);
    border:1.5px solid var(--sep);box-shadow:0 2px 8px rgba(0,0,0,.12);user-select:none;cursor:grab}
  .flw-node.sel{border-color:var(--accent,#2ea6ff)}
  .flw-node.trg{border-left:5px solid var(--accent,#2ea6ff)}
  .flw-node.ok{border-color:var(--green);box-shadow:0 0 0 2px rgba(52,199,89,.35)}
  .flw-node.err{border-color:var(--red);box-shadow:0 0 0 2px rgba(255,59,48,.35)}
  .flw-node.wait{border-color:#f5a623;box-shadow:0 0 0 2px rgba(245,166,35,.35)}
  .flw-node .t{padding:8px 10px 0;font-size:var(--fs-md);font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .flw-node .s{padding:2px 10px;font-size:var(--fs-xs);color:var(--hint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .flw-in,.flw-out{position:absolute;width:16px;height:16px;border-radius:50%;background:var(--bg);border:2px solid var(--hint)}
  .flw-in{left:-9px;top:23px}
  .flw-out{right:-9px;cursor:crosshair}
  .flw-out.on{background:var(--accent,#2ea6ff);border-color:var(--accent,#2ea6ff)}
  .flw-out i{position:absolute;left:18px;top:-1px;font-style:normal;font-size:var(--fs-xs);color:var(--hint);white-space:nowrap}
  .flw-sheet{position:fixed;inset:0;z-index:9000;display:flex;align-items:flex-end;justify-content:center;background:rgba(0,0,0,.5)}
  .flw-sheet>div{background:var(--bg2);border-radius:20px 20px 0 0;width:100%;max-width:520px;max-height:86vh;overflow:auto;
    padding:16px 16px calc(16px + var(--safe-b,0px))}
  .flw-sheet h3{margin:0 0 6px;font-size:17px}
  .flw-chip{display:inline-block;margin:0 6px 6px 0;padding:4px 9px;border-radius:12px;background:var(--bg);border:1px solid var(--sep);font-size:var(--fs-sm);cursor:pointer}
  .flw-pre{white-space:pre-wrap;word-break:break-word;font-size:var(--fs-sm);background:var(--bg);border-radius:8px;padding:8px;max-height:180px;overflow:auto}
  `;
    document.head.appendChild(st);
  }

  async function _openFlowEditor(id) {
    _flwScreens();
    const S = _flwState();
    if (S.dirty) await flwSave();
    _flwCss();
    push('s-flowedit');
    const seq = ++S.seq;
    S.flow = null; S.sel = null; S.link = null; S.run = null; S.dirty = false;
    clearTimeout(S.pollT);
    const ed = document.getElementById('flwEditor');
    ed.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
    try {
      await _flwCatalog();
      const f = await api('/api/miniapp/flows/' + Number(id));
      if (seq !== S.seq) return;
      S.flow = f;
    } catch (e) { ed.innerHTML = errHtml(errRu(e), 'openFlowEditor(' + Number(id) + ')'); return; }
    S.view = {x: 24, y: 24, k: 1};
    ed.innerHTML = `
      <div class="flw-bar">
        <button class="btn btn-p" onclick="flw('flwPalette')">+ Узел</button>
        <button class="btn btn-s" onclick="flw('flwRun')">▶️ Выполнить</button>
        <button class="btn btn-s" id="flwActBtn" onclick="flw('flwToggle')"></button>
        <button class="btn btn-s" onclick="flw('flwHistory')">🕘 Запуски</button>
        <button class="btn btn-s" onclick="flw('flwZoom',1.2)" aria-label="Крупнее">＋</button>
        <button class="btn btn-s" onclick="flw('flwZoom',1/1.2)" aria-label="Мельче">－</button>
        <button class="btn btn-s" onclick="flw('flwFit')">⤢</button>
        <button class="btn btn-s" onclick="flw('flwRename')">✏️</button>
        <button class="btn btn-s" onclick="flw('flwDelete')" aria-label="Удалить цепочку">🗑</button>
      </div>
      <div id="flwNote"></div>
      <div class="flw-cv" id="flwCv"><div class="flw-world" id="flwWorld">
        <svg class="flw-edges" id="flwEdges"></svg><div id="flwNodes"></div></div></div>`;
    _flwBindCanvas();
    _flwHeader();
    _flwProblems(S.flow.problems);
    _flwRender();
    flwFit();
  }

  function _flwHeader() {
    const S = _flwState(), f = S.flow;
    if (!f) return;
    txt('flwTitle', '🧩 ' + esc(f.name || 'Цепочка'));
    const b = document.getElementById('flwActBtn');
    if (b) b.textContent = f.is_active ? '🟢 Включена' : '⚪️ Выключена';
    const h = document.getElementById('flwHdr');
    if (h) h.innerHTML = `<span style="font-size:var(--fs-sm);color:var(--hint)">${S.saving ? 'Сохраняю…' : (S.dirty ? 'Не сохранено' : 'Сохранено')}</span>`;
  }

  function _flwNote(html, cls) {
    const n = document.getElementById('flwNote');
    if (n) n.innerHTML = html ? `<div class="flw-note ${cls || ''}">${html}</div>` : '';
  }

  function _flwProblems(list) {
    if (list && list.length && !(_flwState().flow || {}).is_active) {
      _flwNote('Чтобы включить цепочку: ' + list.slice(0, 3).map(esc).join('; ') + (list.length > 3 ? '…' : ''));
    } else _flwNote('');
  }

  function _flwSpec(type) {
    return ((_flwState().cat || {}).nodes || []).find(n => n.type === type) || {label: type, ico: '•', fields: [], outputs: ['main']};
  }

  function _flwSummary(node) {
    const sp = _flwSpec(node.type), p = node.params || {}, cat = _flwState().cat || {};
    const opt = (k) => { const f = (sp.fields || []).find(x => x.key === k); const o = f && (f.options || []).find(o => o[0] === p[k]); return o ? o[1] : ''; };
    switch (node.type) {
      case 'trigger.event': return opt('event');
      case 'trigger.schedule': return p.mode === 'every' ? 'каждые ' + p.minutes + ' мин' : 'каждый день в ' + (p.at || '');
      case 'trigger.webhook': return 'POST на адрес цепочки';
      case 'trigger.manual': return 'кнопкой «Выполнить»';
      case 'trigger.operation': { const t = (cat.op_types || []).find(o => o.key === p.op_type); return (t ? t.label : 'любая операция') + ', ' + opt('outcome').toLowerCase(); }
      case 'logic.if': return (p.value || '') + ' ' + opt('op') + ' ' + (p.compare || '');
      case 'logic.delay': return p.minutes + ' мин';
      case 'logic.set': return (p.name || '') + ' = ' + (p.value || '');
      case 'act.tag': return opt('mode') + ': ' + (p.tag || '');
      case 'act.deal': case 'act.deal_stage': return opt('stage');
      case 'act.scenario': { const w = (cat.workflows || []).find(w => w.id === p.workflow_id); return w ? w.label : 'сценарий не выбран'; }
      case 'act.http': return (p.method || '') + ' ' + (p.url || '');
      case 'act.repeat_op': { const o = (cat.operations || []).find(o => o.id === p.op_id); return o ? o.label : 'операция не выбрана'; }
      case 'act.broadcast': return opt('segment') + ': ' + (p.text || '');
      default: return p.text || '';
    }
  }

  function _flwOutY(i, n) { return Math.round(64 * (i + 1) / (n + 1)); }

  function _flwRender() {
    const S = _flwState(), g = S.flow && S.flow.graph;
    if (!g) return;
    const st = {};
    if (S.run) {
      (S.run.node_log || []).forEach(e => { st[e.node] = e.status === 'error' ? 'err' : 'ok'; });
      (S.run.waiting || []).forEach(id => { if (!st[id]) st[id] = 'wait'; });
    }
    const labels = (S.cat || {}).out_labels || {};
    document.getElementById('flwNodes').innerHTML = g.nodes.map(n => {
      const sp = _flwSpec(n.type), outs = sp.outputs || ['main'];
      const trg = String(n.type).startsWith('trigger.');
      const ports = outs.map((o, i) => `<div class="flw-out${S.link && S.link.from === n.id && S.link.out === o ? ' on' : ''}" data-out="${esc(o)}" style="top:${_flwOutY(i, outs.length) - 8}px">${labels[o] ? `<i>${esc(labels[o])}</i>` : ''}</div>`).join('');
      return `<div class="flw-node${trg ? ' trg' : ''}${S.sel === n.id ? ' sel' : ''}${st[n.id] ? ' ' + st[n.id] : ''}" data-id="${esc(n.id)}" style="left:${Number(n.x)}px;top:${Number(n.y)}px">
        ${trg ? '' : '<div class="flw-in"></div>'}
        <div class="t">${esc(sp.ico || '')} ${esc(n.name || sp.label)}</div>
        <div class="s">${esc(_flwSummary(n))}</div>${ports}</div>`;
    }).join('');
    _flwEdges();
    _flwApplyView();
  }

  function _flwEdges() {
    const S = _flwState(), g = S.flow.graph;
    const by = {};
    g.nodes.forEach(n => { by[n.id] = n; });
    const color = {main: 'var(--hint)', yes: 'var(--green)', no: '#f5a623', error: 'var(--red)'};
    const labels = (S.cat || {}).out_labels || {};
    let h = '';
    g.edges.forEach((e, i) => {
      const a = by[e.from], b = by[e.to];
      if (!a || !b) return;
      const outs = _flwSpec(a.type).outputs || ['main'];
      const oi = Math.max(0, outs.indexOf(e.out));
      const x1 = a.x + 170, y1 = a.y + _flwOutY(oi, outs.length), x2 = b.x, y2 = b.y + 32;
      const dx = Math.max(40, Math.abs(x2 - x1) / 2);
      const d = `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
      h += `<path class="e" d="${d}" stroke="${color[e.out] || color.main}"${e.out === 'error' ? ' stroke-dasharray="5 4"' : ''}/>` +
           `<path class="h" d="${d}" data-edge="${i}"/>`;
      if (labels[e.out]) h += `<text x="${(x1 + x2) / 2}" y="${(y1 + y2) / 2 - 4}">${esc(labels[e.out])}</text>`;
    });
    document.getElementById('flwEdges').innerHTML = h;
  }

  function _flwApplyView() {
    const v = _flwState().view, w = document.getElementById('flwWorld');
    if (w) w.style.transform = `translate(${v.x}px,${v.y}px) scale(${v.k})`;
  }

  function flwZoom(f, cx, cy) {
    const S = _flwState(), v = S.view, cv = document.getElementById('flwCv');
    if (!cv) return;
    const r = cv.getBoundingClientRect();
    const px = cx === undefined ? r.width / 2 : cx, py = cy === undefined ? r.height / 2 : cy;
    const k = Math.min(2.2, Math.max(0.35, v.k * f));
    v.x = px - (px - v.x) * (k / v.k); v.y = py - (py - v.y) * (k / v.k); v.k = k;
    _flwApplyView();
  }

  function flwFit() {
    const S = _flwState(), cv = document.getElementById('flwCv'), g = S.flow && S.flow.graph;
    if (!cv || !g) return;
    if (!g.nodes.length) { S.view = {x: 24, y: 24, k: 1}; _flwApplyView(); return; }
    const xs = g.nodes.map(n => n.x), ys = g.nodes.map(n => n.y);
    const minX = Math.min(...xs), minY = Math.min(...ys), maxX = Math.max(...xs) + 200, maxY = Math.max(...ys) + 80;
    const r = cv.getBoundingClientRect();
    const k = Math.min(1.2, Math.max(0.35, Math.min((r.width - 32) / (maxX - minX), (r.height - 32) / (maxY - minY))));
    S.view = {k, x: 16 - minX * k + Math.max(0, (r.width - 32 - (maxX - minX) * k) / 2), y: 16 - minY * k};
    _flwApplyView();
  }

  function _flwBindCanvas() {
    const cv = document.getElementById('flwCv');
    if (!cv) return;
    let drag = null;
    cv.addEventListener('pointerdown', ev => {
      const S = _flwState();
      const out = ev.target.closest('.flw-out'), node = ev.target.closest('.flw-node'), hit = ev.target.closest('.h');
      if (out && node) {
        ev.stopPropagation();
        S.link = {from: node.dataset.id, out: out.dataset.out};
        toast('Теперь нажмите на узел, куда вести связь');
        _flwRender();
        return;
      }
      if (hit) { flwEdgeTap(Number(hit.dataset.edge)); return; }
      if (node) {
        const n = S.flow.graph.nodes.find(x => x.id === node.dataset.id);
        drag = {kind: 'node', n, sx: ev.clientX, sy: ev.clientY, x0: n.x, y0: n.y, moved: false};
      } else {
        drag = {kind: 'pan', sx: ev.clientX, sy: ev.clientY, x0: S.view.x, y0: S.view.y, moved: false};
      }
      try { cv.setPointerCapture(ev.pointerId); } catch (_) {}
    });
    cv.addEventListener('pointermove', ev => {
      if (!drag) return;
      const S = _flwState(), dx = ev.clientX - drag.sx, dy = ev.clientY - drag.sy;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 6) return;
      drag.moved = true;
      if (drag.kind === 'node') {
        drag.n.x = Math.round(drag.x0 + dx / S.view.k); drag.n.y = Math.round(drag.y0 + dy / S.view.k);
        const el = document.querySelector(`#flwNodes .flw-node[data-id="${CSS.escape(drag.n.id)}"]`);
        if (el) { el.style.left = drag.n.x + 'px'; el.style.top = drag.n.y + 'px'; }
        _flwEdges();
      } else {
        S.view.x = drag.x0 + dx; S.view.y = drag.y0 + dy; _flwApplyView();
      }
    });
    const end = () => {
      if (!drag) return;
      const d = drag; drag = null;
      const S = _flwState();
      if (d.kind === 'node') {
        if (d.moved) { _flwChanged(); return; }
        if (S.link && S.link.from !== d.n.id) { _flwLink(d.n.id); return; }
        S.link = null;
        flwNodeSheet(d.n.id);
      } else if (!d.moved && S.link) {
        S.link = null; _flwRender();
      }
    };
    cv.addEventListener('pointerup', end);
    cv.addEventListener('pointercancel', () => { drag = null; });
    cv.addEventListener('wheel', ev => {
      ev.preventDefault();
      const r = cv.getBoundingClientRect();
      flwZoom(ev.deltaY < 0 ? 1.1 : 1 / 1.1, ev.clientX - r.left, ev.clientY - r.top);
    }, {passive: false});
  }

  function _flwLink(to) {
    const S = _flwState(), g = S.flow.graph, l = S.link;
    S.link = null;
    const target = g.nodes.find(n => n.id === to);
    if (target && String(target.type).startsWith('trigger.')) { toast('⚠️ В узел запуска связь вести нельзя'); _flwRender(); return; }
    if (!g.edges.some(e => e.from === l.from && e.out === l.out && e.to === to)) {
      g.edges.push({from: l.from, out: l.out, to});
      _flwChanged();
    }
    _flwRender();
  }

  async function flwEdgeTap(i) {
    const g = _flwState().flow.graph;
    if (!g.edges[i]) return;
    if (!await askConfirm('Удалить эту связь?')) return;
    g.edges.splice(i, 1);
    _flwChanged();
    _flwRender();
  }

  // Каждая правка сохраняется сама через полторы секунды: на телефоне кнопку
  // «Сохранить» забывают, а выход «назад» тогда терял бы всю схему.
  function _flwChanged() {
    const S = _flwState();
    S.dirty = true;
    _flwHeader();
    clearTimeout(S.saveT);
    S.saveT = setTimeout(() => flwSave(), 1500);
  }

  async function flwSave() {
    const S = _flwState(), f = S.flow;
    if (!f || S.saving) return !S.dirty;
    clearTimeout(S.saveT);
    if (!S.dirty) return true;
    S.saving = true; _flwHeader();
    try {
      const d = await api('/api/miniapp/flows/' + Number(f.id), {method: 'PUT',
        body: JSON.stringify({name: f.name, graph: f.graph, revision: f.revision})});
      // Схему оставляем свою (узлы могли сдвинуть, пока шёл ответ), берём ревизию.
      f.revision = d.flow.revision; f.is_active = d.flow.is_active; f.inbound_url = d.flow.inbound_url;
      f.problems = d.flow.problems;
      S.dirty = false;
      _flwProblems(f.problems);
      return true;
    } catch (e) {
      toast('⚠️ Не сохранено: ' + errRu(e));
      return false;
    } finally {
      S.saving = false; _flwHeader();
    }
  }

  function _flwNewId() {
    const ids = new Set(_flwState().flow.graph.nodes.map(n => n.id));
    for (let i = 1; i < 999; i++) if (!ids.has('n' + i)) return 'n' + i;
    return 'n' + Date.now() % 100000;
  }

  function flwPalette() {
    const S = _flwState(), cat = S.cat;
    const html = (cat.groups || []).map(g => `<div class="sec">${esc(g.title)}</div><div class="lst">` +
      cat.nodes.filter(n => n.group === g.key).map(n =>
        `<div class="li tap" role="button" tabindex="0" onclick="flw('flwAddNode','${escJs(n.type)}')">
           <div class="row-body"><div class="row-name">${esc(n.ico)} ${esc(n.label)}</div>
           <div class="li-sub wrap">${esc(n.desc || '')}</div></div></div>`).join('') + '</div>').join('');
    _flwSheet('Добавить узел', (S.link ? '<div class="flw-note">Новый узел сразу будет связан с выбранным выходом.</div>' : '') + html);
  }

  function flwAddNode(type) {
    const S = _flwState(), g = S.flow.graph, sp = _flwSpec(type);
    if (g.nodes.length >= (S.cat.max_nodes || 40)) { toast('⚠️ В цепочке не больше ' + (S.cat.max_nodes || 40) + ' узлов'); return; }
    const params = {};
    (sp.fields || []).forEach(f => { if (f.default !== undefined) params[f.key] = f.default; });
    const from = S.link ? g.nodes.find(n => n.id === S.link.from) : (S.sel ? g.nodes.find(n => n.id === S.sel) : g.nodes[g.nodes.length - 1]);
    const cv = document.getElementById('flwCv').getBoundingClientRect(), v = S.view;
    const node = {id: _flwNewId(), type, name: '', params,
      x: from ? from.x + 230 : Math.round((cv.width / 2 - v.x) / v.k - 85),
      y: from ? from.y + (g.edges.filter(e => e.from === from.id).length * 90) : Math.round((cv.height / 3 - v.y) / v.k)};
    g.nodes.push(node);
    if (S.link && !String(type).startsWith('trigger.')) g.edges.push({from: S.link.from, out: S.link.out, to: node.id});
    S.link = null; S.sel = node.id;
    _flwSheetClose();
    _flwChanged();
    _flwRender();
    flwNodeSheet(node.id);
  }

  // ── Настройки узла ──────────────────────────────────────────────────────────

  function _flwVisible(f, p) {
    if (f.show_if && p[f.show_if[0]] !== f.show_if[1]) return false;
    if (f.hide_if && f.hide_if.slice(1).includes(p[f.hide_if[0]])) return false;
    return true;
  }

  function _flwDataChips() {
    const S = _flwState(), keys = ['chat_id', 'bot_id', 'deal_id', 'event_type'];
    const run = S.run && S.run.data;
    if (run && run.event) Object.keys(run.event).slice(0, 20).forEach(k => keys.push('event.' + k));
    if (S.flow.graph.nodes.some(n => n.type === 'trigger.operation'))
      ['op_name', 'status_ru', 'done', 'total', 'error'].forEach(k => keys.push('event.' + k));
    S.flow.graph.nodes.filter(n => n.type === 'logic.set' && n.params.name).forEach(n => keys.push('vars.' + n.params.name));
    S.flow.graph.nodes.filter(n => n.type === 'act.http').forEach(n => keys.push(n.id + '.body'));
    keys.push('error');
    return [...new Set(keys)];
  }

  function flwNodeSheet(id) {
    const S = _flwState(), n = S.flow.graph.nodes.find(x => x.id === id);
    if (!n) return;
    S.sel = id;
    _flwRender();
    const sp = _flwSpec(n.type), p = n.params || {}, cat = S.cat;
    let h = `<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">${esc(sp.desc || '')}</div>`;
    h += `<div class="field"><label>Название узла (необязательно)</label><input class="inp-sm" id="flwF__name" value="${esc(n.name || '')}" placeholder="${esc(sp.label)}"></div>`;
    (sp.fields || []).forEach(f => {
      const v = p[f.key] === undefined || p[f.key] === null ? '' : p[f.key];
      const vis = _flwVisible(f, p) ? '' : ' style="display:none"';
      let input;
      if (f.kind === 'select') {
        input = `<select class="inp-sm" id="flwF_${esc(f.key)}" onchange="flw('flwFieldChanged','${escJs(id)}')">` +
          (f.options || []).map(o => `<option value="${esc(o[0])}"${String(v) === String(o[0]) ? ' selected' : ''}>${esc(o[1])}</option>`).join('') + '</select>';
      } else if (f.kind === 'bot' || f.kind === 'workflow' || f.kind === 'operation') {
        const list = f.kind === 'bot' ? (cat.bots || []) : f.kind === 'workflow' ? (cat.workflows || []) : (cat.operations || []);
        input = `<select class="inp-sm" id="flwF_${esc(f.key)}"><option value="">${f.kind === 'bot' && f.optional ? '— из события —' : '— выберите —'}</option>` +
          list.map(o => `<option value="${Number(o.id)}"${Number(v) === Number(o.id) ? ' selected' : ''}>${esc(o.label)}</option>`).join('') + '</select>';
      } else if (f.kind === 'optype') {
        input = `<select class="inp-sm" id="flwF_${esc(f.key)}"><option value="">— любая —</option>` +
          (cat.op_types || []).map(o => `<option value="${esc(o.key)}"${String(v) === String(o.key) ? ' selected' : ''}>${esc(o.label)}</option>`).join('') + '</select>';
      } else if (f.kind === 'textarea') {
        input = `<textarea class="inp-sm" rows="4" id="flwF_${esc(f.key)}">${esc(v)}</textarea>`;
      } else {
        input = `<input class="inp-sm" id="flwF_${esc(f.key)}" ${f.kind === 'number' ? 'type="number" inputmode="numeric"' : ''} value="${esc(v)}">`;
      }
      h += `<div class="field" data-fkey="${esc(f.key)}"${vis}><label>${esc(f.label)}</label>${input}</div>`;
    });
    if (n.type === 'trigger.webhook') {
      h += S.flow.inbound_url
        ? `<div class="field"><label>Адрес для POST-запроса</label><div class="flw-pre">${esc(S.flow.inbound_url)}</div>
             <span class="flw-chip" onclick="flw('flwCopy','${escJs(S.flow.inbound_url)}')">📋 Скопировать</span></div>`
        : '<div class="flw-note">Адрес появится, когда цепочка сохранится.</div>';
    }
    if (!String(n.type).startsWith('trigger.') && (sp.fields || []).some(f => ['text', 'textarea'].includes(f.kind))) {
      h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin:4px 0">Данные из цепочки — нажмите, чтобы вставить в поле, где курсор:</div>' +
        _flwDataChips().map(k => `<span class="flw-chip" onmousedown="event.preventDefault()" onclick="flw('flwInsert','${escJs(k)}')">{{${esc(k)}}}</span>`).join('');
    }
    const last = S.run && (S.run.node_log || []).filter(e => e.node === id).pop();
    if (last) {
      const out = S.run.data && S.run.data.nodes ? S.run.data.nodes[id] : null;
      h += `<div class="sec">Последний запуск</div><div class="flw-note ${last.status === 'error' ? 'bad' : 'ok'}">` +
        (last.status === 'error' ? '❌ ' + esc(last.note || 'ошибка') : '✅ Выполнен' + (last.note ? ': ' + esc(last.note) : '')) + '</div>' +
        (out ? `<div class="flw-pre">${esc(JSON.stringify(out, null, 1))}</div>` : '');
    }
    h += `<div style="display:flex;gap:8px;margin-top:14px;flex-wrap:wrap">
      <button class="btn btn-p" style="flex:1" onclick="flw('flwNodeApply','${escJs(id)}')">Готово</button>
      <button class="btn btn-s" onclick="flw('flwNodeDup','${escJs(id)}')">Копия</button>
      <button class="btn btn-s" onclick="flw('flwNodeDel','${escJs(id)}')">🗑 Удалить</button></div>`;
    _flwSheet(esc(sp.ico) + ' ' + esc(sp.label), h);
    document.querySelectorAll('.flw-sheet textarea, .flw-sheet input').forEach(el => el.addEventListener('focus', () => { S.focus = el; }));
  }

  function flwFieldChanged(id) {
    const S = _flwState(), n = S.flow.graph.nodes.find(x => x.id === id), sp = _flwSpec(n.type);
    const p = {};
    (sp.fields || []).forEach(f => { const el = document.getElementById('flwF_' + f.key); if (el) p[f.key] = el.value; });
    document.querySelectorAll('.flw-sheet [data-fkey]').forEach(row => {
      const f = (sp.fields || []).find(x => x.key === row.dataset.fkey);
      row.style.display = f && _flwVisible(f, p) ? '' : 'none';
    });
  }

  function flwInsert(key) {
    const el = _flwState().focus;
    if (!el || !document.body.contains(el)) { toast('Сначала нажмите на поле с текстом'); return; }
    const ins = '{{' + key + '}}', s = el.selectionStart || el.value.length, e = el.selectionEnd || s;
    el.value = el.value.slice(0, s) + ins + el.value.slice(e);
    el.focus();
    try { el.setSelectionRange(s + ins.length, s + ins.length); } catch (_) {}
  }

  function flwCopy(text) {
    try { navigator.clipboard.writeText(text); toast('📋 Скопировано'); }
    catch (_) { toast('Не удалось скопировать — выделите адрес вручную'); }
  }

  function flwNodeApply(id) {
    const S = _flwState(), n = S.flow.graph.nodes.find(x => x.id === id);
    if (!n) return;
    const sp = _flwSpec(n.type), p = {};
    (sp.fields || []).forEach(f => {
      const el = document.getElementById('flwF_' + f.key);
      if (!el) return;
      p[f.key] = f.kind === 'number' ? Number(el.value || 0)
        : ['bot', 'workflow', 'operation'].includes(f.kind) ? (el.value ? Number(el.value) : null) : el.value;
    });
    n.params = p;
    n.name = (document.getElementById('flwF__name') || {}).value || '';
    _flwSheetClose();
    _flwChanged();
    _flwRender();
  }

  function flwNodeDup(id) {
    const S = _flwState(), g = S.flow.graph, n = g.nodes.find(x => x.id === id);
    if (!n) return;
    if (g.nodes.length >= (S.cat.max_nodes || 40)) { toast('⚠️ Узлов уже максимум'); return; }
    const c = JSON.parse(JSON.stringify(n));
    c.id = _flwNewId(); c.x += 30; c.y += 80;
    g.nodes.push(c);
    S.sel = c.id;
    _flwSheetClose(); _flwChanged(); _flwRender();
  }

  async function flwNodeDel(id) {
    const S = _flwState(), g = S.flow.graph;
    if (!await askConfirm('Удалить узел и его связи?')) return;
    g.nodes = g.nodes.filter(n => n.id !== id);
    g.edges = g.edges.filter(e => e.from !== id && e.to !== id);
    S.sel = null;
    _flwSheetClose(); _flwChanged(); _flwRender();
  }

  // ── Запуск, включение, история ──────────────────────────────────────────────

  async function flwRun() {
    const S = _flwState(), f = S.flow;
    if (!f) return;
    if (!await flwSave()) return;
    if (!await askConfirm('Выполнить цепочку сейчас? Действия выполнятся по-настоящему: сообщения уйдут, сделки создадутся.')) return;
    let d;
    try { d = await api('/api/miniapp/flows/' + Number(f.id) + '/run', {method: 'POST', body: JSON.stringify({})}); }
    catch (e) { toast('⚠️ ' + errRu(e)); return; }
    _flwNote('⏳ Выполняю…' + (d.note ? ' ' + esc(d.note) : ''));
    _flwPoll(d.run_id, 0, d.note || '');
  }

  async function _flwPoll(runId, n, note) {
    const S = _flwState();
    clearTimeout(S.pollT);
    if (!document.getElementById('s-flowedit')?.classList.contains('show')) return;
    let r;
    try { r = await api('/api/miniapp/flow_runs/' + Number(runId)); }
    catch (e) { _flwNote('⚠️ ' + esc(errRu(e)), 'bad'); return; }
    S.run = r;
    _flwRender();
    _flwRunNote(r, note);
    if (r.status === 'running' || (r.status === 'waiting' && !r.node_log.length)) {
      if (n < 40) S.pollT = setTimeout(() => _flwPoll(runId, n + 1, note), 1200);
      else _flwNote('⏳ Цепочка ещё выполняется. Итог появится в истории её запусков.');
    }
  }

  function _flwRunNote(r, note) {
    const ok = (r.node_log || []).filter(e => e.status === 'ok').length;
    const pre = note ? esc(note) + '. ' : '';
    if (r.status === 'done') _flwNote(`✅ ${pre}Цепочка прошла: узлов ${ok}. Нажмите на узел, чтобы увидеть его данные.`, 'ok');
    else if (r.status === 'failed') _flwNote(`❌ ${pre}${esc(r.error || 'Ошибка')}`, 'bad');
    else if (r.status === 'waiting') _flwNote(`⏸ ${pre}Цепочка ждёт паузы — продолжит сама. Узлов пройдено: ${ok}.`);
    else if (r.status === 'cancelled') _flwNote('⏹ Запуск остановлен');
    else _flwNote('⏳ Выполняю…');
  }

  async function flwToggle() {
    const S = _flwState(), f = S.flow;
    if (!f) return;
    if (!await flwSave()) return;
    try {
      const d = await api('/api/miniapp/flows/' + Number(f.id) + '/active', {method: 'POST', body: JSON.stringify({active: !f.is_active})});
      f.is_active = d.is_active;
      toast(f.is_active ? '🟢 Цепочка включена' : '⚪️ Цепочка выключена');
      _flwProblems(f.problems);
    } catch (e) { toast('⚠️ ' + errRu(e)); }
    _flwHeader();
  }

  async function flwHistory() {
    const S = _flwState(), f = S.flow;
    let d;
    try { d = await api('/api/miniapp/flows/' + Number(f.id) + '/runs'); }
    catch (e) { toast('⚠️ ' + errRu(e)); return; }
    const st = {done: '✅ Прошла', failed: '❌ Ошибка', waiting: '⏸ Ждёт паузы', running: '⏳ Идёт', cancelled: '⏹ Остановлена'};
    const kind = {event: 'событие', schedule: 'расписание', webhook: 'вебхук', test: 'вручную'};
    S.runs = d.items || [];
    const h = S.runs.length ? '<div class="lst">' + S.runs.map((r, i) =>
      `<div class="li tap" role="button" tabindex="0" onclick="flw('flwShowRun',${i})">
         <div class="row-body"><div class="row-name">${st[r.status] || esc(r.status)} · ${esc(kind[r.trigger] || r.trigger)}</div>
         <div class="li-sub wrap">${r.created_at ? esc(new Date(r.created_at).toLocaleString('ru-RU')) : ''} · узлов: ${Number(r.steps)}${r.error ? ' · ' + esc(r.error) : ''}</div></div>
         <span class="chev">›</span></div>`).join('') + '</div>' +
        (Number(d.total) > S.runs.length ? `<div class="li-sub" style="margin-top:8px">Показаны последние ${S.runs.length} из ${Number(d.total)}</div>` : '')
      : empty('🕘', 'Запусков ещё не было', 'Нажмите «Выполнить» или включите цепочку');
    _flwSheet('Запуски цепочки', h);
  }

  function flwShowRun(i) {
    const S = _flwState(), r = (S.runs || [])[i];
    if (!r) return;
    S.run = r;
    _flwSheetClose();
    _flwRender();
    _flwRunNote(r, '');
  }

  async function flwRename() {
    const S = _flwState(), f = S.flow;
    const name = await askPrompt('Название цепочки', {value: f.name || ''});
    if (name === null || name === undefined) return;
    f.name = String(name).trim().slice(0, 80) || 'Цепочка';
    _flwChanged();
  }

  async function flwDelete() {
    const S = _flwState(), f = S.flow;
    if (!await askConfirm('Удалить цепочку «' + (f.name || '') + '» и историю её запусков?')) return;
    try { await api('/api/miniapp/flows/' + Number(f.id), {method: 'DELETE'}); }
    catch (e) { toast('⚠️ ' + errRu(e)); return; }
    clearTimeout(S.saveT); S.dirty = false; S.flow = null;
    toast('🗑 Цепочка удалена');
    back();
    loadFlows();
  }

  // ── Нижний лист ─────────────────────────────────────────────────────────────

  function _flwSheet(title, html) {
    _flwSheetClose();
    const el = document.createElement('div');
    el.className = 'flw-sheet';
    el.id = 'flwSheet';
    el.innerHTML = `<div role="dialog" aria-modal="true"><div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
        <h3 style="flex:1">${title}</h3><span class="icon-btn" role="button" tabindex="0" onclick="flw('_flwSheetClose')" aria-label="Закрыть">✕</span></div>${html}</div>`;
    el.addEventListener('click', e => { if (e.target === el) _flwSheetClose(); });
    document.body.appendChild(el);
  }

  function _flwSheetClose() {
    const el = document.getElementById('flwSheet');
    if (el) el.remove();
  }

  // Не «api»: так зовётся общая функция запросов, и имя её затенило бы.
  const fns = {_flwState, _openFlows, _loadFlows, _flwCatalog, flwNewSheet, flwCreate, _flwCss, _openFlowEditor, _flwHeader, _flwNote, _flwProblems, _flwSpec, _flwSummary, _flwOutY, _flwRender, _flwEdges, _flwApplyView, flwZoom, flwFit, _flwBindCanvas, _flwLink, flwEdgeTap, _flwChanged, flwSave, _flwNewId, flwPalette, flwAddNode, _flwVisible, _flwDataChips, flwNodeSheet, flwFieldChanged, flwInsert, flwCopy, flwNodeApply, flwNodeDup, flwNodeDel, flwRun, _flwPoll, _flwRunNote, flwToggle, flwHistory, flwShowRun, flwRename, flwDelete, _flwSheet, _flwSheetClose};
  _flwState().api = fns;
  return fns;
}
