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

function _moduleLayoutAnalytics(copyBar, blocks) {
  const sections = Object.keys(_moduleLayoutCatalog('dashboard_analytics'))
    .filter(id => id !== 'coverage').map(id => '<section data-layout-block="' + id + '">' + (blocks[id] || '') + '</section>');
  sections.push('<section data-layout-block="coverage" hidden><div class="hint-box">' +
    '<b>Как читать показатели</b><p>Графики зависят от выбранного периода. Пустой график означает, что данных пока недостаточно.</p></div></section>');
  return copyBar + '<div id="udLayoutEditor"></div><div id="udLayoutBlocks">' + sections.join('') + '</div>';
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

function mountModuleLayout(key, controls, container, activeView, revisit, label = 'Настроить страницу', retained) {
  const catalog = _moduleLayoutCatalog(key);
  if (!catalog) return;
  const scope = _editorAuth();
  const visit = {};
  controls._moduleLayoutVisit = visit;
  controls.replaceChildren();
  const stack = STACK_REV;
  const path = '/api/miniapp/module-layout/' + key;
  const nodes = new Map(Array.from(container.children, node => [node.dataset.layoutBlock, node]));
  const initialBlocks = retained?.defaults ?? Array.from(nodes).filter(([,node]) => !node.hidden).map(([id]) => id);
  const mounted = () => controls._moduleLayoutVisit === visit && controls.isConnected && container.isConnected;
  const proofBound = () => !!TK && !!scope?.proof && scope.proof === _deviceProof;
  const current = () => mounted() && activeView() && STACK_REV === stack &&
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
  const status = document.createElement('p');
  status.className = 'muted';
  status.tabIndex = -1;
  status.setAttribute('role', 'status');
  const panel = document.createElement('div');
  const toggle = mlButton(label, () => {
    if (!current()) return revisit();
    if (!saved || busy) return;
    draft = saved.blocks.slice();
    controls.prepend(panel);
    draw('');
    panel.querySelector('button:not([disabled])')?.focus();
  });
  const readAgain = mlButton('Проверить сохранённое', () => {
    if (current()) return read();
    if (!saved && !busy && mounted() && activeView()) mountModuleLayout(key, controls, container, activeView, revisit, label, retained);
  });
  controls.append(toggle, readAgain, status);
  toggle.disabled = true;
  mlSetVisible(readAgain, false);
  toggle.setAttribute('aria-expanded', 'false');

  function mlButton(label, click, id) {
    const el = document.createElement('button');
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
  function mlSetVisible(el, visible) {
    el.hidden = !visible;
    el.style.display = visible ? '' : 'none';
  }

  function mlValidLayout(data) {
    return Number.isSafeInteger(data?.revision) && data.revision >= 0 && Array.isArray(data.blocks) &&
      data.blocks.every(id => typeof id === 'string' && nodes.has(id)) && new Set(data.blocks).size === data.blocks.length;
  }

  function mlApplyLayout(order) {
    const visible = new Set(order);
    for (const [id, node] of nodes) mlSetVisible(node, visible.has(id));
    // Reorder around the focused block without disconnecting it. Hidden
    // siblings do not affect the visible order or require a DOM move.
    let next = null;
    for (const id of [...order].reverse()) {
      const node = nodes.get(id);
      let sibling = node.nextElementSibling;
      while (sibling?.hidden) sibling = sibling.nextElementSibling;
      if (sibling !== next && !node.contains(document.activeElement)) container.insertBefore(node, next);
      next = node;
    }
  }

  function mlConfirmLayout(data) {
    saved = data;
    if (retained) retained.confirmed = data.blocks.slice();
    mlApplyLayout(data.blocks);
  }

  async function read() {
    if (!current() || busy) return;
    busy = true;
    toggle.disabled = true;
    readAgain.setAttribute('aria-disabled', 'true');
    let returnFocus = false;
    info('Читаем сохранённую раскладку…');
    try {
      const data = await request();
      if (!current()) return;
      if (!mlValidLayout(data)) throw Error();
      mlConfirmLayout(data);
      uncertain = false;
      draft = null;
      panel.remove();
      mlSetVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      returnFocus = document.activeElement === readAgain;
      mlSetVisible(readAgain, false);
      info('');
    } catch (_) {
      if (!current()) return;
      mlSetVisible(readAgain, true);
      info('Не удалось проверить раскладку. Обновите её перед изменением.');
    } finally {
      busy = false;
      if (current()) {
        readAgain.removeAttribute('aria-disabled');
        toggle.disabled = !saved || uncertain;
        if (returnFocus) toggle.focus();
      } else if (!saved && mounted()) {
        // A superseded first read must neither apply its response nor strand the controls.
        readAgain.removeAttribute('aria-disabled');
        mlSetVisible(readAgain, true);
        info('Проверьте сохранённую раскладку заново.');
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

  function mlBlockRow(id, index) {
    const entry = document.createElement('div');
    entry.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0';
    const name = document.createElement('span');
    name.textContent = catalog[id];
    name.style.cssText = 'flex:1 1 110px;overflow-wrap:anywhere';
    entry.append(name);
    const control = (caption, action, suffix) => {
      const b = mlButton(caption, action, id + ':' + suffix);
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
    mlSetVisible(toggle, false);
    toggle.setAttribute('aria-expanded', 'true');
    panel.replaceChildren();
    panel.className = 'card';
    panel.setAttribute('aria-label', 'Редактор страницы');
    const title = document.createElement('b');
    title.textContent = 'Блоки страницы · предпросмотр ниже';
    panel.append(title);
    draft.forEach((id, i) => panel.append(mlBlockRow(id, i)));
    const available = Object.keys(catalog).filter(id => !draft.includes(id));
    if (available.length) {
      const label = document.createElement('p');
      label.textContent = 'Доступные блоки';
      panel.append(label, ...available.map(id => mlBlockRow(id, -1)));
    }
    const save = mlButton('Сохранить', e => write(draft.slice(), e.currentTarget));
    const reset = mlButton('Сбросить', e => write(null, e.currentTarget));
    const cancel = mlButton('Отмена', () => {
      if (!current() || busy) return;
      mlApplyLayout(saved.blocks);
      draft = null;
      panel.remove();
      mlSetVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      toggle.focus();
    });
    save.disabled = reset.disabled = busy || uncertain;
    cancel.disabled = busy;
    for (const b of [save, reset, cancel]) b.style.margin = '4px';
    panel.append(save, reset, cancel);
    mlApplyLayout(draft);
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
      if (!mlValidLayout(data) || data.revision !== revision + 1 ||
          JSON.stringify(data.blocks) !== JSON.stringify(blocks ?? initialBlocks)) throw Error();
      mlConfirmLayout(data);
      draft = null;
      panel.remove();
      mlSetVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      info(blocks ? 'Раскладка сохранена' : 'Исходная раскладка восстановлена');
    } catch (failure) {
      if (!current()) return;
      uncertain = true;
      mlSetVisible(readAgain, true);
      info(failure?.status === 409 ? 'Раскладка изменилась в другом окне. Проверьте сохранённое.' :
        'Сохранение не подтверждено. Сначала проверьте сохранённое.');
    } finally {
      busy = false;
      if (current()) {
        toggle.disabled = uncertain;
        draw('');
        if (document.activeElement === status) (uncertain ? readAgain : toggle).focus();
      } else if (mounted()) {
        // The old write may have been admitted. Discard its UI state without
        // interpreting the receipt or replaying the write under the new proof.
        saved = draft = null;
        const restoreFocus = activeView() && document.activeElement === status;
        panel.remove();
        mlApplyLayout(_editorAuth() === scope ? retained?.confirmed ?? initialBlocks : initialBlocks);
        toggle.setAttribute('aria-expanded', 'false');
        mlSetVisible(readAgain, true);
        info('Проверьте сохранённую раскладку заново.');
        if (restoreFocus) readAgain.focus({preventScroll: true});
      }
    }
  }

  controls._moduleLayoutRetire = next => {
    if (!mounted() || (next?.proof === scope.proof && proofBound())) return;
    saved = draft = null;
    uncertain = true;
    panel.remove();
    mlApplyLayout(initialBlocks);
    toggle.disabled = true;
    toggle.setAttribute('aria-expanded', 'false');
    mlSetVisible(toggle, false);
    mlSetVisible(readAgain, true);
    info('Сеанс изменился. Проверьте сохранённую раскладку после входа.');
  };

  if (!proofBound()) {
    controls._moduleLayoutRetire(scope);
    return;
  }
  // Same-card confirmed blocks are presentation only. Editing still waits for a fresh CAS revision.
  if (retained) mlApplyLayout(retained.confirmed ?? initialBlocks);
  void read();
}

// Keep the canvas and fixed navigation in the original DOM and order.
// Move existing section nodes: their IDs, filter events and live renderer stay intact.
function mountAudienceModuleLayout() {
  const screen = document.getElementById('s-audience-analytics');
  if (!screen) return;
  let controls = screen.querySelector('[data-audience-layout-editor]');
  let container = screen.querySelector('[data-audience-layout-blocks]');
  if (!controls || !container) {
    const stats = document.getElementById('audAnaKpi');
    const chips = document.getElementById('audSegmentChips');
    const segments = document.getElementById('audSegmentsList');
    const insights = document.getElementById('audInsightsList');
    const prefix = [stats, chips?.previousElementSibling, chips, segments, insights?.previousElementSibling, insights];
    const root = stats?.parentElement;
    if (!root || prefix.some((node, i) => !node || node.parentElement !== root ||
        i > 0 && node.previousElementSibling !== prefix[i - 1])) return;
    controls = document.createElement('div');
    controls.dataset.audienceLayoutEditor = '';
    controls.style.margin = '0 16px';
    container = document.createElement('div');
    container.dataset.audienceLayoutBlocks = '';
    stats.before(controls, container);
    for (const [id, group] of [
      ['aud_overview', [stats]], ['aud_segments', prefix.slice(1, 4)], ['aud_insights', prefix.slice(4)],
    ]) {
      const block = document.createElement('section');
      block.dataset.layoutBlock = id;
      block.append(...group);
      container.append(block);
    }
    const guide = document.createElement('section');
    guide.dataset.layoutBlock = 'aud_guide';
    guide.className = 'empty-inline';
    guide.textContent = 'Сегменты группируют аудиторию по активности. Отсутствие данных не означает, что аудитория неактивна.';
    container.append(guide);
  }
  const parts = Array.from(container.children);
  for (const id of Object.keys(_moduleLayoutCatalog('audience_segments'))) {
    const block = parts.find(x => x.dataset.layoutBlock === id);
    if (!block) return;
    block.hidden = id === 'aud_guide';
    block.style.display = block.hidden ? 'none' : '';
    container.append(block);
  }
  mountModuleLayout('audience_segments', controls, container,
    () => STACK.at(-1) === 's-audience-analytics', () => mountAudienceModuleLayout());
}
