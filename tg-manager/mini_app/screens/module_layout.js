'use strict';

// Presentation registry. One module cannot add arbitrary markup, routes or permissions.
const MODULE_LAYOUTS = {
  dashboard_analytics: {
    overview: 'Сводка', pulse: 'Пульс аккаунтов', trends: 'Динамика',
    top: 'Топ каналов', seo: 'SEO', geo: 'География', activity: 'Последние события',
    coverage: 'Как читать показатели',
  },
};

function _moduleLayoutAnalytics(copyBar, blocks) {
  const sections = Object.keys(MODULE_LAYOUTS.dashboard_analytics)
    .filter(id => id !== 'coverage').map(id => '<section data-layout-block="' + id + '">' + (blocks[id] || '') + '</section>');
  sections.push('<section data-layout-block="coverage" hidden><div class="hint-box">' +
    '<b>Как читать показатели</b><p>Графики зависят от выбранного периода. Пустой график означает, что данных пока недостаточно.</p></div></section>');
  return copyBar + '<div id="udLayoutEditor"></div><div id="udLayoutBlocks">' + sections.join('') + '</div>';
}

function mountModuleLayout(key, controls, container, activeView, revisit) {
  const catalog = MODULE_LAYOUTS[key];
  const scope = _editorAuth();
  const stack = STACK_REV;
  const path = '/api/miniapp/module-layout/' + key;
  const nodes = new Map(Array.from(container.children, node => [node.dataset.layoutBlock, node]));
  const initialBlocks = Array.from(nodes).filter(([,node]) => !node.hidden).map(([id]) => id);
  const mounted = () => controls.isConnected && container.isConnected && controls.contains(status);
  const current = () => mounted() && activeView() && STACK_REV === stack && _editorAuth() === scope;
  const options = () => ({editorScope: scope, editorActive: current});
  let saved, draft, busy = false, uncertain = false;
  const status = document.createElement('p');
  status.className = 'muted';
  status.setAttribute('role', 'status');
  const panel = document.createElement('div');
  const toggle = mlButton('Настроить страницу', () => {
    if (!current()) return revisit();
    if (!saved || busy) return;
    draft = saved.blocks.slice();
    controls.prepend(panel);
    draw('');
    panel.querySelector('button:not([disabled])')?.focus();
  });
  const readAgain = mlButton('Проверить сохранённое', () => {
    if (current()) return read();
    if (!saved && !busy && mounted() && activeView()) mountModuleLayout(key, controls, container, activeView, revisit);
  });
  controls.replaceChildren(toggle, readAgain, status);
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
    for (const id of order) container.append(nodes.get(id));
  }

  async function read() {
    if (!current() || busy) return;
    busy = true;
    toggle.disabled = true;
    readAgain.setAttribute('aria-disabled', 'true');
    let returnFocus = false;
    info('Читаем сохранённую раскладку…');
    try {
      const data = await api(path, options());
      if (!current()) return;
      if (!mlValidLayout(data)) throw Error();
      saved = data;
      uncertain = false;
      draft = null;
      panel.remove();
      mlSetVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      returnFocus = document.activeElement === readAgain;
      mlSetVisible(readAgain, false);
      mlApplyLayout(saved.blocks);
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
    const save = mlButton('Сохранить', () => write(draft.slice()));
    const reset = mlButton('Сбросить', () => write(null));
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

  async function write(blocks) {
    if (!current() || !saved || !draft || busy || uncertain) return;
    busy = true;
    const revision = saved.revision;
    draw('');
    info('Сохраняем раскладку…');
    try {
      const data = await api(path, {
        ...options(), method: 'PUT', noAuthReplay: true, _pinTried: true,
        body: JSON.stringify({revision, blocks}),
      });
      if (!current()) return;
      if (!mlValidLayout(data) || data.revision !== revision + 1 ||
          (blocks && JSON.stringify(data.blocks) !== JSON.stringify(blocks))) throw Error();
      saved = data;
      mlApplyLayout(data.blocks);
      draft = null;
      panel.remove();
      mlSetVisible(toggle, true);
      toggle.setAttribute('aria-expanded', 'false');
      toggle.focus();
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
      } else if (mounted()) {
        // Discard the stale editor UI, not the possibly admitted write.
        saved = draft = null;
        panel.remove();
        mlApplyLayout(initialBlocks);
        toggle.setAttribute('aria-expanded', 'false');
        mlSetVisible(readAgain, true);
        info('Проверьте сохранённую раскладку заново.');
      }
    }
  }

  void read();
}
