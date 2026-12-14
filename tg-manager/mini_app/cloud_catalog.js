// The catalog only loads metadata. Opening a card never reads file contents.
export function mountCloudCatalog(root, initial, tools) {
  const size = 20;
  root.innerHTML = `<h2 class="sec" style="padding:0;margin:0 0 8px">Мои файлы</h2>
    <form role="search" style="display:flex;align-items:stretch;gap:6px">
      <input type="search" class="inp" style="min-width:0;flex:1" maxlength="200"
        aria-label="Имя файла" placeholder="Имя или расширение">
      <button type="submit" class="btn btn-s">Найти</button>
    </form>
    <p class="hint" role="status" style="margin:8px 0"></p>
    <section data-file-card hidden aria-label="Карточка файла"></section>
    <div data-files></div>`;
  const field = root.querySelector('input'), form = root.querySelector('form');
  const status = root.querySelector('[role=status]'), list = root.querySelector('[data-files]');
  const card = root.querySelector('[data-file-card]');
  let name = initial || '', offset = 0, epoch = 0;
  field.value = name;
  const el = (tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  function button(label, fn, variant = 'btn-s') {
    const node = el('button',label);
    node.className = 'btn ' + variant;
    node.type = 'button';
    node.style.minHeight = '44px';
    node.onclick = fn;
    return node;
  }
  function health(file, target) {
    const n = file.min_replicas;
    if (!Number.isSafeInteger(n) || n < 0) return 'Копии не проверены';
    if (n === 0) return 'Часть файла недоступна';
    return n < target ? `Копий меньше нормы: ${n} из ${target}` : `Копий: ${n}`;
  }
  function fileCard(file, target, opener) {
    function close() {
      card.hidden = true; card.replaceChildren(); list.hidden = false;
      opener.focus();
    }
    const title = el('h3', file.name || 'Файл');
    title.style.overflowWrap = 'anywhere';
    title.tabIndex = -1;
    const details = el('p', tools.bytes(file.size_bytes) + ' · ' + health(file,target));
    const actions = el('div','');
    actions.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px';
    actions.append(button('К списку', close));
    if (['img','video','audio'].includes(tools.kind(file.name))) {
      actions.append(button('Предпросмотр', () => tools.current() && tools.preview(file.id)));
    }
    actions.append(button('Скачать', () => tools.current() && tools.save(file.id), 'btn-p'));
    if (Number.isSafeInteger(file.min_replicas) && file.min_replicas >= 0 && file.min_replicas < target) {
      actions.append(button('Проверить и восстановить копии', () => tools.current() && tools.heal(file.id)));
    }
    actions.append(button('Удалить…', () => tools.current() && tools.remove(file.id)));
    card.replaceChildren(title,details,actions);
    card.hidden = false; list.hidden = true;
    card.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); close(); } };
    title.focus();
  }
  async function refresh(focus = false) {
    const run = ++epoch;
    const current = () => run === epoch && tools.current() && root.isConnected;
    if (!current()) return;
    card.hidden = true; card.replaceChildren();
    list.hidden = false; list.replaceChildren();
    tools.files([]);
    status.textContent = 'Загружаю список…';
    const path = '/api/miniapp/cloud/files?limit=' + size + '&offset=' + offset;
    try {
      const data = await tools.read(path, name ? {method:'POST',body:JSON.stringify({name})} : {});
      if (!current()) return;
      const rows = data.files;
      if (!Array.isArray(rows) || !Number.isSafeInteger(data.total) || data.total < 0 ||
          rows.some(f=>!f || !Number.isSafeInteger(f.id) || f.id <= 0)) throw Error();
      if (!rows.length && offset && data.total <= offset) {
        offset = Math.max(0, Math.floor((data.total - 1) / size) * size);
        return refresh(focus);
      }
      const target = Number(data.target_replicas) || 2;
      tools.files(rows);
      status.textContent = rows.length ? `${offset + 1}–${offset + rows.length} из ${data.total}`
        : name ? 'По этому имени ничего не найдено.' : 'Файлов пока нет.';
      rows.forEach(file => {
        const row = button('', () => fileCard(file,target,row));
        row.style.cssText = 'display:block;width:100%;min-height:48px;text-align:left;white-space:normal;overflow-wrap:anywhere;margin:0 0 6px';
        const title = el('span', tools.icon(file.name) + ' ' + (file.name || 'Файл'));
        const date = file.created_at ? ' · ' + new Date(file.created_at).toLocaleDateString('ru-RU') : '';
        const hint = el('span', tools.bytes(file.size_bytes) + date + ' · ' + health(file,target));
        hint.style.cssText = 'display:block;color:var(--hint);font-size:var(--ui-fs-sm)';
        row.append(title,hint); list.append(row);
      });
      const nav = el('div','');
      nav.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-top:8px';
      if (offset) nav.append(button('Предыдущая', () => { offset -= size; refresh(true); }));
      if (data.page?.has_more && rows.length) nav.append(button('Следующая', () => { offset += size; refresh(true); }));
      if (name) nav.append(button('Сбросить поиск', () => { name = field.value = ''; offset = 0; field.focus(); refresh(); }));
      list.append(nav);
      if (focus) (list.querySelector('button') || field).focus();
    } catch (_) {
      if (!current()) return;
      status.textContent = 'Не удалось загрузить список.';
      const retry = button('Повторить', () => refresh(true));
      list.append(retry);
      if (focus) retry.focus();
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    name = field.value.trim();
    offset = 0;
    refresh();
  };
  return {refresh, draft: () => name};
}
