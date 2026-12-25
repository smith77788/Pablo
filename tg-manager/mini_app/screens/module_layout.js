'use strict';

// Presentation registry. One module cannot add arbitrary markup, routes or permissions.
function _moduleLayoutCatalog(key) {
  if (key === 'dashboard_analytics') return {
    overview: 'Сводка', pulse: 'Пульс аккаунтов', trends: 'Динамика',
    top: 'Топ каналов', seo: 'SEO', geo: 'География', activity: 'Последние события',
    coverage: 'Как читать показатели',
  };
  if (key === 'audience_segments') return {
    aud_overview: 'Сводка аудитории', aud_segments: 'Сегменты аудитории',
    aud_insights: 'Инсайты аудитории', aud_guide: 'О сегментах',
  };
  return null;
}

function _resetModuleLayouts(next) {
  document.getElementById('udLayoutEditor')?._moduleLayoutRetire?.(next);
  document.querySelector('[data-audience-layout-editor]')?._moduleLayoutRetire?.(next);
}
globalThis._resetModuleLayouts = _resetModuleLayouts;
function _checkModuleLayoutProof() {
  if (_editorProof() !== _deviceProof &&
      document.querySelector('#udLayoutEditor,[data-audience-layout-editor]')) _resetModuleLayouts(_editorAuth());
}
if (typeof document !== 'undefined') {
  for (const event of ['focus', 'pageshow', 'storage']) window.addEventListener(event, _checkModuleLayoutProof);
  document.addEventListener('visibilitychange', _checkModuleLayoutProof);
}

function layoutEl(tag) { return document.createElement(tag); }

function mountModuleLayout(key, host, canvas, active, reopen, label = 'Настроить страницу', memo) {
  const catalog = _moduleLayoutCatalog(key);
  if (!catalog) return;
  const scope = _editorAuth();
  const visit = {};
  host._moduleLayoutVisit = visit;
  host.replaceChildren();
  const stack = STACK_REV;
  const path = '/api/miniapp/module-layout/' + key;
  const nodes = new Map(Array.from(canvas.children, node => [node.dataset.layoutBlock, node]));
  const defaults = memo?.defaults ?? Array.from(nodes).filter(([,node]) => !node.hidden).map(([id]) => id);
  const attached = () => host._moduleLayoutVisit === visit && host.isConnected && canvas.isConnected;
  const proofBound = () => !!TK && !!scope?.proof && scope.proof === _deviceProof;
  const current = () => attached() && active() && STACK_REV === stack &&
    _editorAuth() === scope && proofBound();
  async function request(opts) {
    // The shared fetch timeout ends at headers. A stalled JSON body still
    // needs a deadline, and a late response must not revive this attempt.
    let live = true, timer;
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => {
        live = false;
        reject(new Error('Ответ не подтверждён'));
      }, 20000);
    });
    try {
      // Layout saves already have a local latch and a server revision CAS.
      // After explicit readback, do not attach a new save to a retired body.
      const send = opts?.method === 'PUT' ? _apiRaw : api;
      return await Promise.race([
        send(path, {...opts, editorScope: scope, editorActive: () => live && current()}),
        deadline,
      ]);
    } finally {
      live = false;
      clearTimeout(timer);
    }
  }
  let saved, draft, busy = false, uncertain = false;
  const status = layoutEl('p');
  status.className = 'muted';
  status.tabIndex = -1;
  status.setAttribute('role', 'status');
  const panel = layoutEl('div');
  const toggle = makeButton(label, () => {
    if (!current()) return reopen();
    if (!saved || busy) return;
    draft = saved.blocks.slice();
    host.prepend(panel);
    draw('');
    panel.querySelector('button:not([disabled])')?.focus();
  });
  const retry = makeButton('Проверить сохранённое', () => {
    if (current()) return read();
    if (!saved && !busy && attached() && active()) mountModuleLayout(key, host, canvas, active, reopen, label, memo);
  });
  host.append(toggle, retry, status);
  toggle.disabled = true;
  setVisible(retry, false);
  toggle.setAttribute('aria-expanded', 'false');

  function makeButton(label, click, id) {
    const el = layoutEl('button');
    el.type = 'button';
    el.className = 'btn btn-s';
    el.textContent = label;
    el.style.cssText = 'width:auto;min-height:44px';
    if (id) el.dataset.layoutFocus = id;
    el.addEventListener('click', click);
    return el;
  }

  function info(message) { status.textContent = message; }

  // Button styles explicitly set display, so an HTML hidden attribute alone
  // does not hide .btn on all current browsers.
  function setVisible(el, visible) {
    el.hidden = !visible;
    el.style.display = visible ? '' : 'none';
  }

  function valid(data) {
    return Number.isSafeInteger(data?.revision) && data.revision >= 0 && Array.isArray(data.blocks) &&
      data.blocks.every(id => typeof id === 'string' && nodes.has(id)) && new Set(data.blocks).size === data.blocks.length;
  }

  function applyLayout(order) {
    const visible = new Set(order);
    for (const [id, node] of nodes) setVisible(node, visible.has(id));
    // Reorder around the focused block without disconnecting it. Hidden
    // siblings do not affect the visible order or require a DOM move.
    let next = null;
    for (const id of [...order].reverse()) {
      const node = nodes.get(id);
      let sibling = node.nextElementSibling;
      while (sibling?.hidden) sibling = sibling.nextElementSibling;
      if (sibling !== next && !node.contains(document.activeElement)) canvas.insertBefore(node, next);
      next = node;
    }
  }

  function confirmLayout(data) {
    saved = data;
    if (memo) memo.confirmed = data.blocks.slice();
    applyLayout(data.blocks);
  }

  async function read() {
    if (!current() || busy) return;
    busy = true;
    toggle.disabled = true;
    retry.setAttribute('aria-disabled', 'true');
    let refocus = false;
    info('Читаем сохранённую раскладку…');
    try {
      const data = await request();
      if (!current()) return;
      if (!valid(data)) throw Error();
      confirmLayout(data);
      uncertain = false;
      draft = null;
      panel.remove();
      setVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      refocus = document.activeElement === retry;
      setVisible(retry, false);
      info('');
    } catch (_) {
      if (!current()) return;
      setVisible(retry, true);
      info('Не проверено.');
    } finally {
      busy = false;
      if (current()) {
        retry.removeAttribute('aria-disabled');
        toggle.disabled = !saved || uncertain;
        if (refocus) toggle.focus();
      } else if (!saved && attached()) {
        // A superseded first read must neither apply its response nor strand the host.
        retry.removeAttribute('aria-disabled');
        setVisible(retry, true);
        info('Проверьте сохранённое.');
      }
    }
  }

  function move(id, delta, focus) {
    if (!current() || busy || !draft || uncertain) return;
    const i = draft.indexOf(id), j = i + delta;
    if (i < 0 || j < 0 || j >= draft.length) return;
    [draft[i], draft[j]] = [draft[j], draft[i]];
    draw(focus);
  }

  function blockRow(id, index) {
    const entry = layoutEl('div');
    entry.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0';
    const name = layoutEl('span');
    name.textContent = catalog[id];
    name.style.cssText = 'flex:1 1 110px;overflow-wrap:anywhere';
    entry.append(name);
    const control = (caption, action, suffix) => {
      const b = makeButton(caption, action, id + ':' + suffix);
      b.setAttribute('aria-label', caption + ': ' + catalog[id]);
      b.disabled = busy || uncertain;
      entry.append(b);
      return b;
    };
    if (index < 0) {
      control('Добавить', () => {
        if (!current() || busy || uncertain || !draft || draft.includes(id)) return;
        draft.push(id); draw(id + ':remove');
      }, 'add');
    } else {
      const up = control('↑', () => move(id, -1, id + ':up'), 'up');
      const down = control('↓', () => move(id, 1, id + ':down'), 'down');
      up.setAttribute('aria-label', 'Выше: ' + catalog[id]);
      down.setAttribute('aria-label', 'Ниже: ' + catalog[id]);
      up.disabled ||= index === 0;
      down.disabled ||= index === draft.length - 1;
      control('Убрать', () => {
        if (!current() || busy || uncertain || !draft) return;
        draft = draft.filter(x => x !== id); draw(id + ':add');
      }, 'remove');
    }
    return entry;
  }

  function draw(focus) {
    if (!current() || !draft) return;
    setVisible(toggle, false);
    toggle.setAttribute('aria-expanded', 'true');
    panel.replaceChildren();
    panel.className = 'card';
    panel.setAttribute('aria-label', 'Редактор страницы');
    const title = layoutEl('b');
    title.textContent = 'Предпросмотр ниже';
    panel.append(title);
    draft.forEach((id, i) => panel.append(blockRow(id, i)));
    const unused = Object.keys(catalog).filter(id => !draft.includes(id));
    if (unused.length) {
      const label = layoutEl('p');
      label.textContent = 'Ещё блоки';
      panel.append(label, ...unused.map(id => blockRow(id, -1)));
    }
    const save = makeButton('Сохранить', e => write(draft.slice(), e.currentTarget));
    const reset = makeButton('Сбросить', e => write(null, e.currentTarget));
    const cancel = makeButton('Отмена', () => {
      if (!current() || busy) return;
      applyLayout(saved.blocks);
      draft = null;
      panel.remove();
      setVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      toggle.focus();
    });
    save.disabled = reset.disabled = busy || uncertain;
    cancel.disabled = busy;
    for (const b of [save, reset, cancel]) b.style.margin = '4px';
    panel.append(save, reset, cancel);
    applyLayout(draft);
    if (focus) {
      const all = [...panel.querySelectorAll('[data-layout-focus]:not([disabled])')];
      (all.find(el => el.dataset.layoutFocus === focus) ||
       all.find(el => el.dataset.layoutFocus.split(':')[0] === focus.split(':')[0]) || save).focus();
    }
  }

  async function write(blocks, button) {
    if (!current() || !saved || !draft || busy || uncertain) return;
    busy = true;
    const revision = saved.revision;
    // Redrawing disables and replaces the focused action. Hold its focus only
    // until the user moves elsewhere or the current receipt arrives.
    const ownsFocus = document.activeElement === button;
    draw('');
    info('Сохраняем раскладку…');
    if (ownsFocus) status.focus({preventScroll: true});
    try {
      const data = await request({
        method: 'PUT', noAuthReplay: true, _pinTried: true,
        body: JSON.stringify({revision, blocks}),
      });
      if (!current()) return;
      if (!valid(data) || data.revision !== revision + 1 ||
          JSON.stringify(data.blocks) !== JSON.stringify(blocks ?? defaults)) throw Error();
      confirmLayout(data);
      draft = null;
      panel.remove();
      setVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      info(blocks ? 'Раскладка сохранена' : 'Исходная раскладка восстановлена');
    } catch (failure) {
      if (!current()) return;
      uncertain = true;
      setVisible(retry, true);
      info(failure?.status === 409 ? 'Изменена в другом окне. Проверьте сохранённое.' :
        'Сохранение не подтверждено. Проверьте сохранённое.');
    } finally {
      busy = false;
      if (current()) {
        toggle.disabled = uncertain;
        draw('');
        if (document.activeElement === status) (uncertain ? retry : toggle).focus();
      } else if (attached()) {
        // The old write may have been admitted. Discard its UI state without
        // interpreting the receipt or replaying the write under the new proof.
        saved = draft = null;
        const refocus = active() && document.activeElement === status;
        panel.remove();
        applyLayout(_editorAuth() === scope ? memo?.confirmed ?? defaults : defaults);
        toggle.setAttribute('aria-expanded', 'false');
        setVisible(retry, true);
        info('Проверьте сохранённое.');
        if (refocus) retry.focus({preventScroll: true});
      }
    }
  }

  host._moduleLayoutRetire = next => {
    if (!attached() || (next?.proof === scope.proof && proofBound())) return;
    saved = draft = null;
    uncertain = true;
    panel.remove();
    applyLayout(defaults);
    toggle.disabled = true;
    toggle.setAttribute('aria-expanded', 'false');
    setVisible(toggle, false);
    setVisible(retry, true);
    info('Сеанс изменился. Проверьте сохранённое.');
  };

  if (!proofBound()) {
    host._moduleLayoutRetire(scope);
    return;
  }
  // Same-card confirmed blocks are presentation only. Editing still waits for a fresh CAS revision.
  if (memo) applyLayout(memo.confirmed ?? defaults);
  void read();
}

// Keep the canvas and fixed navigation in the original DOM and order.
// Move existing section nodes: their IDs, filter events and live renderer stay intact.
function mountAudienceModuleLayout() {
  const screen = document.getElementById('s-audience-analytics');
  if (!screen) return;
  let host = screen.querySelector('[data-audience-layout-editor]');
  let canvas = screen.querySelector('[data-audience-layout-blocks]');
  if (!host || !canvas) {
    const stats = document.getElementById('audAnaKpi');
    const chips = document.getElementById('audSegmentChips');
    const segments = document.getElementById('audSegmentsList');
    const insights = document.getElementById('audInsightsList');
    const prefix = [stats, chips?.previousElementSibling, chips, segments, insights?.previousElementSibling, insights];
    const root = stats?.parentElement;
    if (!root || prefix.some((node, i) => !node || node.parentElement !== root ||
        i > 0 && node.previousElementSibling !== prefix[i - 1])) return;
    host = layoutEl('div');
    host.dataset.audienceLayoutEditor = '';
    host.style.margin = '0 16px';
    canvas = layoutEl('div');
    canvas.dataset.audienceLayoutBlocks = '';
    stats.before(host, canvas);
    for (const [id, group] of [
      ['aud_overview', [stats]], ['aud_segments', prefix.slice(1, 4)], ['aud_insights', prefix.slice(4)],
    ]) {
      const block = layoutEl('section');
      block.dataset.layoutBlock = id;
      block.append(...group);
      canvas.append(block);
    }
    const guide = layoutEl('section');
    guide.dataset.layoutBlock = 'aud_guide';
    guide.className = 'empty-inline';
    guide.textContent = 'Сегменты: нет данных ≠ нет активности.';
    canvas.append(guide);
  }
  const parts = Array.from(canvas.children);
  for (const id of Object.keys(_moduleLayoutCatalog('audience_segments'))) {
    const block = parts.find(x => x.dataset.layoutBlock === id);
    if (!block) return;
    block.hidden = id === 'aud_guide';
    block.style.display = block.hidden ? 'none' : '';
    canvas.append(block);
  }
  mountModuleLayout('audience_segments', host, canvas,
    () => STACK.at(-1) === 's-audience-analytics', () => mountAudienceModuleLayout());
}
