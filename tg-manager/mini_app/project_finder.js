// A private, read-only view of the complete projects response. Never adds API calls.
const pageSize = 12;
const statuses = new Map([['active','Активна'],['paused','На паузе'],['draft','Черновик']]);
function elem(tag, style) {
  const el = document.createElement(tag);
  if (style) el.style.cssText = style;
  return el;
}
function button(label, action) {
  const el = elem('button', 'min-height:44px;white-space:normal');
  el.type = 'button';
  el.className = 'btn btn-s';
  el.textContent = label;
  el.onclick = action;
  return el;
}
const fold = value => String(value ?? '').normalize('NFKC').toLocaleLowerCase('ru').replaceAll('ё', 'е').trim();

export function mountProjectFinder(root, projects, state, actions) {
  const controls = elem('div', 'padding:8px 12px;display:grid;gap:8px');
  const search = elem('input', 'min-height:44px;min-width:0');
  search.className = 'inp';
  search.type = 'search';
  search.maxLength = 100;
  search.value = state.query;
  search.placeholder = 'Название, описание или #ID';
  search.setAttribute('aria-label', 'Поиск по моим сеткам');
  const summary = elem('div', 'overflow-wrap:anywhere');
  summary.className = 'hint';
  summary.setAttribute('role', 'status');
  summary.tabIndex = -1;
  controls.append(search, summary);
  const results = elem('div');
  root.replaceChildren(controls, results);
  actions.bindMenu?.(results);
  const catalog = projects.filter(n => Number.isSafeInteger(n?.id) && n.id > 0)
    .map(n => ({n, text: fold(n.name + ' ' + (n.description || ''))}));
  function render(moveFocus = false) {
    if (!actions.current()) return;
    const term = fold(state.query);
    const exact = term.match(/^#?(\d+)$/)?.[1];
    const words = term.split(/\s+/);
    const matches = !term ? catalog : catalog.filter(({n,text}) =>
      exact ? String(n.id) === exact : words.every(word => text.includes(word)));
    const last = Math.max(0, Math.ceil(matches.length / pageSize) - 1);
    state.page = Math.min(state.page, last);
    const from = state.page * pageSize;
    const entries = matches.slice(from, from + pageSize);
    summary.textContent = entries.length
      ? (term ? 'Найдено ' + matches.length + ' из ' + catalog.length + '. ' : '')
        + (from + 1) + '–' + (from + entries.length) + ' из ' + matches.length
      : term ? 'Совпадений нет в ' + catalog.length + ' сетках.' : 'Нет доступных сеток.';
    results.replaceChildren();
    for (const {n} of entries) {
      const row = elem('div', 'align-items:center;gap:8px');
      row.className = 'li';
      const open = button('', () => {
        if (actions.current()) actions.open(n.id);
      });
      open.style.cssText += ';flex:1;min-width:0;text-align:left;display:grid;justify-content:start;justify-items:start;gap:4px;overflow-wrap:anywhere;background:transparent;border-color:transparent;padding:5px 2px';
      const name = elem('span', 'max-width:100%;overflow-wrap:anywhere');
      name.textContent = n.name || 'Сеть #' + n.id;
      open.append(name);
      const info = elem('small', 'text-align:left;color:var(--hint);max-width:100%;overflow-wrap:anywhere;font-weight:400');
      info.textContent = '#' + n.id + ' · Узлы: ' + (n.node_count || 0) + ' · Рёбра: ' + (n.edge_count || 0) + ' · ' + (statuses.get(n.status) || 'Статус не указан');
      open.append(info);
      if (n.description) {
        const desc = elem('small', 'text-align:left;max-width:100%;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden');
        desc.textContent = n.description;
        open.append(desc);
      }
      row.append(open);
      if (actions.bindMenu) {
        row.dataset.resourceNode = String(n.id);
        const wrap = elem('div');
        wrap.innerHTML = actions.menuMarkup;
        const menu = wrap.firstElementChild;
        if (menu) {
          menu.setAttribute('aria-label', 'Действия: ' + (n.name || '#' + n.id));
          row.append(menu);
        }
      }
      results.append(row);
    }
    if (last) {
      const nav = elem('div', 'display:flex;flex-wrap:wrap;gap:8px;padding:8px 12px');
      const previous = button('Назад по списку', () => {state.page--; render(true);});
      const next = button('Далее по списку', () => {state.page++; render(true);});
      previous.disabled = state.page === 0;
      next.disabled = state.page === last;
      nav.append(previous, next);
      results.append(nav);
    }
    if (moveFocus) {
      summary.focus({preventScroll:true});
      search.scrollIntoView({block:'nearest'});
    }
  }
  search.addEventListener('input', () => {state.query = search.value; state.page = 0; render();});
  render();
}
