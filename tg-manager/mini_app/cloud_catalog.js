// The catalog only loads metadata. Opening a card never reads file contents.
export function mountCloudCatalog(root, initial, tools) {
  const size = 20;
  root.innerHTML = `<h2 class="sec" style="padding:0;margin:0 0 8px">Мои файлы</h2>
    <div data-views role="group" aria-label="Разделы облака" style="display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px"></div>
    <div data-view-tools style="display:flex;flex-wrap:wrap;align-items:center;gap:6px"></div>
    <form role="search" style="display:flex;align-items:stretch;gap:6px">
      <input type="search" class="inp" style="min-width:0;flex:1" maxlength="200"
        aria-label="Имя файла" placeholder="Имя или расширение">
      <button type="submit" class="btn btn-s">Найти</button>
    </form>
    <p class="hint" role="status" style="margin:8px 0"></p>
    <div data-bulk role="group" aria-label="Действия с выбранными файлами"
      style="display:none;flex-wrap:wrap;gap:6px;margin:0 0 8px"></div>
    <section data-file-card hidden aria-label="Карточка файла"></section>
    <div data-files></div>`;
  const field = root.querySelector('input'), form = root.querySelector('form');
  const status = root.querySelector('[role=status]'), list = root.querySelector('[data-files]');
  const card = root.querySelector('[data-file-card]');
  const views = root.querySelector('[data-views]'), viewTools = root.querySelector('[data-view-tools]');
  const bulk = root.querySelector('[data-bulk]');
  const actionPath = '/api/miniapp/cloud/files/action', foldersPath = '/api/miniapp/cloud/folders';
  let name = initial?.name || '', offset = 0, epoch = 0, busy = false;
  // Где находимся: all | favorites | trash | folder (тогда folder — id папки).
  let view = initial?.view || 'all', folder = initial?.folder || null;
  let info = null, picked = null, shown = [];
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
  // Одно действие за раз: двойное нажатие не отправит запрос дважды.
  async function act(work, failure) {
    if (busy || !tools.current()) return;
    busy = true;
    try { await work(); }
    catch (e) { if (tools.current()) tools.toast(tools.error(e, failure)); }
    finally { busy = false; }
  }
  const post = (path, body) => tools.read(path, {method:'POST',body:JSON.stringify(body || {})});
  function go(nextView, nextFolder = null) {
    view = nextView; folder = nextFolder; offset = 0; picked = null;
    refresh();
  }
  async function change(action, ids, done, extra = {}) {
    await act(async () => {
      const res = await post(actionPath, {action,ids,...extra});
      if (!tools.current()) return;
      picked = null;
      tools.toast(res.changed ? done + (ids.length > 1 ? ': ' + res.changed : '')
        : 'Ничего не изменилось: файлы уже обработаны');
      await refresh(true);
    }, 'Действие не выполнено');
  }
  function chooseFolder(ids, back) {
    const title = el('h3', ids.length > 1 ? `Куда переложить файлы: ${ids.length}` : 'Куда переложить файл');
    title.tabIndex = -1;
    const box = el('div','');
    box.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px';
    const move = (id, label) => {
      const b = button(label, () => change('move', ids, id ? 'Переложено в «' + label + '»' : 'Убрано из папки', {folder_id:id}));
      b.style.overflowWrap = 'anywhere'; b.style.whiteSpace = 'normal';
      return b;
    };
    box.append(button('Назад', back), ...(info?.folders || []).map(f => move(f.id, f.name)), move(null, 'Без папки'),
      button('Новая папка', () => newFolder(async made => {
        const res = await post(actionPath, {action:'move',ids,folder_id:made.id});
        picked = null;
        tools.toast('Переложено в «' + made.name + '»: ' + res.changed);
      })));
    card.replaceChildren(title, box);
    card.hidden = false; list.hidden = true; bulk.style.display = 'none';
    card.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); back(); } };
    title.focus();
  }
  async function newFolder(then) {
    const typed = await tools.ask('Новая папка', {placeholder:'Например, Договоры'});
    if (!typed?.trim()) return;
    await act(async () => {
      const {folder:made} = await post(foldersPath, {name:typed});
      if (then) await then(made); else { view = 'folder'; folder = made.id; offset = 0; picked = null; }
      await refresh(true);
    }, 'Папка не создана');
  }
  function drawViews() {
    const chip = (label, count, on, fn) => {
      const node = el('button', label + (count == null ? '' : ' · ' + count));
      node.type = 'button';
      node.className = 'chip' + (on ? ' on' : '');
      node.style.cssText = 'min-height:44px;max-width:100%;overflow-wrap:anywhere;white-space:normal';
      if (on != null) node.setAttribute('aria-pressed', String(on));
      node.onclick = fn;
      return node;
    };
    views.replaceChildren(
      chip('Все', info?.files, view === 'all', () => go('all')),
      chip('⭐ Избранное', info?.favorites, view === 'favorites', () => go('favorites')),
      ...(info?.folders || []).map(f =>
        chip('📁 ' + f.name, f.files, view === 'folder' && folder === f.id, () => go('folder', f.id))),
      chip('🗑 Корзина', info?.trash, view === 'trash', () => go('trash')),
      chip('＋ Папка', null, null, () => newFolder()));
    viewTools.replaceChildren();
    const here = (info?.folders || []).find(f => f.id === folder);
    if (view === 'folder' && here) {
      viewTools.append(button('Переименовать папку', async () => {
        const typed = await tools.ask('Имя папки', {value:here.name});
        if (!typed?.trim() || typed.trim() === here.name) return;
        await act(async () => { await post(foldersPath + '/' + here.id, {name:typed}); await refresh(true); },
          'Папка не переименована');
      }), button('Удалить папку…', async () => {
        if (!await tools.confirm('Удалить папку «' + here.name + '»? Файлы останутся в облаке без папки.')) return;
        await act(async () => {
          await post(foldersPath + '/' + here.id + '/delete');
          tools.toast('Папка удалена, файлы остались в облаке');
          view = 'all'; folder = null; offset = 0;
          await refresh(true);
        }, 'Папка не удалена');
      }));
    }
    if (view === 'trash' && info?.trash) {
      const note = el('p', `Файлы стираются через ${info.trash_days} дн. после удаления. ` +
        `До этого они занимают место: ${tools.bytes(info.trash_bytes)}.`);
      note.className = 'hint';
      note.style.cssText = 'margin:0;flex:1 1 100%';
      viewTools.append(note, button('Очистить корзину…', async () => {
        if (!await tools.confirm(`Стереть безвозвратно всё из корзины (файлов: ${info.trash})?`)) return;
        await act(async () => {
          const res = await tools.read(actionPath, {method:'POST',timeoutMs:60000,
            body:JSON.stringify({action:'empty_trash'})});
          tools.toast(res.left ? `Стёрто: ${res.deleted}, осталось: ${res.left}. Нажмите ещё раз`
            : `Корзина пуста, стёрто: ${res.deleted}`);
          await tools.reload();
        }, 'Корзина не очищена');
      }));
    }
    for (const u of (info?.uploads || []).filter(x => x.id !== sending)) {
      const pct = Math.floor(u.received_bytes / u.size_bytes * 100);
      const line = el('p', `Не догружен «${u.name}» · ${pct}% из ${tools.bytes(u.size_bytes)}. ` +
        'Чтобы продолжить, выберите этот файл ещё раз.');
      line.className = 'hint';
      line.style.cssText = 'margin:0;flex:1 1 60%;overflow-wrap:anywhere';
      viewTools.append(line, button('Отменить загрузку', async () => {
        if (!await tools.confirm('Отменить загрузку «' + u.name.slice(0,64) + '»? Загруженная часть будет стёрта.')) return;
        await act(async () => {
          await post(uploadsPath + '/' + u.id + '/cancel');
          tools.toast('Загрузка отменена');
          await refresh(true);
        }, 'Загрузка не отменена');
      }));
    }
    viewTools.style.marginBottom = viewTools.childElementCount ? '8px' : '0';
  }
  function drawBulk() {
    bulk.replaceChildren();
    bulk.style.display = shown.length ? 'flex' : 'none';
    if (!shown.length) return;
    if (!picked) {
      bulk.append(button('Выбрать несколько', () => { picked = new Set(); drawBulk(); marks(); }));
      return;
    }
    const all = picked.size === shown.length;
    const ids = () => [...picked];
    const count = el('span', 'Выбрано: ' + picked.size);
    count.style.cssText = 'flex:1 1 100%;font-size:13px';
    bulk.append(count,
      button(all ? 'Снять всё' : 'Вся страница', () => {
        picked = new Set(all ? [] : shown.map(f => f.id)); drawBulk(); marks();
      }));
    if (view === 'trash') {
      bulk.append(button('Восстановить', () => change('restore', ids(), 'Восстановлено'), 'btn-p'));
    } else {
      bulk.append(button('В папку', () => chooseFolder(ids(), () => { card.hidden = true; list.hidden = false; drawBulk(); })),
        view === 'favorites'
          ? button('Убрать из избранного', () => change('unfavorite', ids(), 'Убрано из избранного'))
          : button('В избранное', () => change('favorite', ids(), 'В избранном')),
        button('В корзину', () => change('trash', ids(), 'В корзине')));
    }
    if (!picked.size) bulk.querySelectorAll('button').forEach((b,i) => { if (i) b.disabled = true; });
    bulk.append(button('Отмена', () => { picked = null; drawBulk(); marks(); }));
  }
  function marks() {
    list.querySelectorAll('[data-file]').forEach(row => {
      const on = Boolean(picked?.has(Number(row.dataset.file)));
      if (picked) row.setAttribute('aria-pressed', String(on)); else row.removeAttribute('aria-pressed');
      row.querySelector('[data-mark]').textContent = picked ? (on ? '☑ ' : '☐ ') : '';
    });
  }
  function left(file) {
    const at = Date.parse(file.trashed_at), days = Number(info?.trash_days) || 0;
    if (!at || !days) return '';
    const n = Math.ceil((at + days * 864e5 - Date.now()) / 864e5);
    return n > 0 ? ` · сотрётся через ${n} дн.` : ' · скоро сотрётся';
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
      drawBulk();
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
      actions.append(button('Предпросмотр', () => tools.current() && (tools.kind(file.name) === 'img' ? tools.preview(file.id) : play(file))));
    }
    actions.append(button('Скачать', () => tools.current() && tools.save(file.id), 'btn-p'));
    if (Number.isSafeInteger(file.min_replicas) && file.min_replicas >= 0 && file.min_replicas < target) {
      actions.append(button('Проверить и восстановить копии', () => heal(file.id)));
    }
    if (file.trashed_at) {
      actions.append(button('Восстановить', () => change('restore', [file.id], 'Файл восстановлен')),
        button('Удалить навсегда…', () => erase(file)));
    } else {
      actions.append(
        button(file.is_favorite ? 'Убрать из избранного' : 'В избранное', () => file.is_favorite
          ? change('unfavorite', [file.id], 'Убрано из избранного') : change('favorite', [file.id], 'В избранном')),
        button('В папку', () => chooseFolder([file.id], () => fileCard(file, target, opener))),
        button('Переименовать', async () => {
          const typed = await tools.ask('Имя файла', {value:file.name || ''});
          if (typed?.trim() && typed.trim() !== file.name) await change('rename', [file.id], 'Файл переименован', {name:typed});
        }),
        button('В корзину', () => change('trash', [file.id], 'Файл в корзине')));
    }
    card.replaceChildren(title,details,actions);
    card.hidden = false; list.hidden = true;
    bulk.style.display = 'none';
    card.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); close(); } };
    title.focus();
  }
  async function refresh(focus = false) {
    const run = ++epoch;
    const current = () => run === epoch && tools.current() && root.isConnected;
    if (!current()) return;
    card.hidden = true; card.replaceChildren();
    list.hidden = false; list.replaceChildren();
    shown = []; drawViews(); drawBulk();
    tools.files([]);
    status.textContent = 'Загружаю список…';
    const path = '/api/miniapp/cloud/files?limit=' + size + '&offset=' + offset +
      (view === 'folder' ? '&folder=' + folder : view === 'all' ? '' : '&view=' + view);
    // Счётчики разделов не задерживают список и не прячут его при сбое.
    tools.read(foldersPath).then(data => {
      if (!current()) return;
      info = data;
      if (view === 'folder' && !data.folders?.some(f => f.id === folder)) return go('all');
      drawViews();
      if (view === 'trash') list.querySelectorAll('[data-left]').forEach(node => {
        node.textContent = left(shown.find(f => f.id === Number(node.dataset.left)) || {});
      });
    }).catch(() => {});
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
        : name ? 'По этому имени ничего не найдено.'
        : {trash:'Корзина пуста.',favorites:'В избранном пока пусто.',folder:'В этой папке пока нет файлов.'}[view]
          || 'Файлов пока нет.';
      shown = rows;
      rows.forEach(file => {
        const row = button('', () => {
          if (!picked) return fileCard(file,target,row);
          if (!picked.delete(file.id)) picked.add(file.id);
          drawBulk(); marks();
        });
        row.dataset.file = file.id;
        row.style.cssText = 'display:block;width:100%;min-height:48px;text-align:left;white-space:normal;overflow-wrap:anywhere;margin:0 0 6px';
        const mark = el('span','');
        mark.dataset.mark = '';
        const title = el('span', (file.is_favorite ? '⭐ ' : '') + tools.icon(file.name) + ' ' + (file.name || 'Файл'));
        const date = file.created_at ? ' · ' + dt(file.created_at,'d') : '';
        const hint = el('span', tools.bytes(file.size_bytes) + date + ' · ' + health(file,target));
        hint.style.cssText = 'display:block;color:var(--hint);font-size:12px';
        if (file.trashed_at) {
          const rest = el('span', left(file));
          rest.dataset.left = file.id;
          hint.append(rest);
        }
        row.append(mark,title,hint); list.append(row);
      });
      drawBulk(); marks();
      const nav = el('div','');
      nav.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;margin-top:8px';
      if (offset) nav.append(button('Предыдущая', () => { offset -= size; picked = null; refresh(true); }));
      if (data.page?.has_more && rows.length) nav.append(button('Следующая', () => { offset += size; picked = null; refresh(true); }));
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
  async function erase(file) {
    if (!await tools.confirm('Удалить безвозвратно «' + (file.name || 'Файл').slice(0, 64) + '»?')) return;
    await act(async () => {
      await post('/api/miniapp/cloud/file/' + file.id + '/delete');
      if (!tools.current()) return;
      tools.toast('✅ Удалено');
      await tools.reload();
    }, 'Файл не удалён');
  }
  async function heal(id) {
    await act(async () => {
      tools.toast('♻️ Восстанавливаю копии…');
      const r = await post('/api/miniapp/cloud/file/' + id + '/heal');
      if (r.unhealable) tools.toast('⚠️ Восстановлено копий: ' + (r.restored || 0) + ', но ' + r.unhealable + ' кусков потеряны безвозвратно');
      else tools.toast('✅ Избыточность восстановлена (+' + (r.restored || 0) + ' копий)');
      await refresh();
    }, 'Копии не восстановлены');
  }
  // Проигрыватель берёт файл отрезками прямо по ссылке: видео начинается сразу и
  // перематывается, не скачиваясь целиком. Пропуск в ссылке живёт две минуты,
  // поэтому при отказе берём новый и продолжаем с того же места.
  async function play(file) {
    const ov = document.getElementById('vmediaOverlay');
    if (!ov) return;
    const path = '/api/miniapp/cloud/file/' + file.id + '/download';
    const media = document.createElement(tools.kind(file.name) === 'audio' ? 'audio' : 'video');
    media.controls = true; media.autoplay = true; media.playsInline = true;
    media.style.cssText = 'max-width:100%;width:100%;max-height:74vh;border-radius:10px';
    const note = el('div', ''), box = el('div', ''), row = el('div', '');
    note.setAttribute('role', 'status');
    note.style.cssText = 'color:#fff;margin-top:8px';
    box.style.cssText = 'width:100%;text-align:center';
    row.style.cssText = 'margin-top:12px;display:flex;gap:8px;justify-content:center';
    row.append(button('Скачать', () => tools.save(file.id), 'btn-p'), button('Закрыть', () => { media.pause(); tools.shut(); }));
    box.append(media, note, row);
    ov.replaceChildren(box);
    ov.style.display = 'flex';
    ov.onclick = e => { if (e.target === ov) { media.pause(); tools.shut(); } };
    let at = 0, fails = 0, failedAt = 0;
    media.ontimeupdate = () => {
      if (media.currentTime) at = media.currentTime;
      if (Math.abs(at - failedAt) > 1) fails = 0;
    };
    // Перемотка при истёкшем пропуске: места ещё нет в timeupdate, но оно уже выбрано.
    media.onseeking = () => { if (media.currentTime) at = media.currentTime; };
    async function load() {
      try {
        const url = await tools.ticket(path);
        if (!box.isConnected) return;
        const from = at;
        media.onloadedmetadata = () => { if (from) media.currentTime = from; };
        media.src = url;
      } catch (e) { note.textContent = tools.error(e, 'Не удалось открыть файл'); }
    }
    media.onerror = () => {
      if (!box.isConnected) return;
      failedAt = at;
      if (fails++ < 2) load(); else note.textContent = 'Файл не воспроизводится здесь. Скачайте его.';
    };
    await load();
  }
  let sending = null;
  const uploadsPath = '/api/miniapp/cloud/uploads';
  // Большой файл едет частями. Принятые части сервер помнит, поэтому после обрыва
  // достаточно выбрать тот же файл ещё раз.
  async function uploadParts(file, name, target, say) {
    const st = await post(uploadsPath, {name, size:file.size, key:[name.slice(0,200),file.size,file.lastModified].join('|')});
    sending = st.id;
    const have = new Set(st.received);
    let sent = have.size;
    for (let n = 0; n < st.parts; n++) {
      if (have.has(n)) continue;
      if (!tools.session()) throw Error('Сеанс изменился');
      say(Math.floor(sent / st.parts * 100));
      for (let attempt = 0; ; attempt++) {
        try {
          const fd = new FormData();
          fd.append('file', file.slice(n * st.part_size, (n + 1) * st.part_size), 'part');
          await tools.read(uploadsPath + '/' + st.id + '/parts/' + n, {method:'POST',body:fd,timeoutMs:240000});
          break;
        } catch (e) {
          // Отказ по существу повтор не исправит; обрыв и сбой сервера — исправит.
          if (attempt >= 4 || (e.status >= 400 && e.status < 500 && e.status !== 429)) throw e;
          await new Promise(done => setTimeout(done, 1000 * 2 ** attempt));
        }
      }
      sent++;
    }
    say(100);
    return post(uploadsPath + '/' + st.id + '/finish', {folder_id:target});
  }
  async function upload(input) {
    const files = [...(input?.files || [])];
    if (!files.length) return;
    const msg = document.getElementById('cloudUpMsg');
    const say = t => { if (msg) msg.textContent = t; };
    // Папка, открытая в момент выбора: за время загрузки владелец может уйти в другую.
    const target = view === 'folder' ? folder : null;
    const failed = [], same = [];
    let done = 0;
    input.disabled = true;
    for (const [i, file] of files.entries()) {
      if (!tools.session()) return;
      const name = file.name || 'file';
      const parted = tools.parted?.part_bytes && file.size > tools.parted.part_bytes;
      const max = parted ? tools.parted.max_parted_bytes : tools.max;
      if (max && file.size > max) {
        // Отказ ДО отправки: гонять гигабайты ради 413 в конце — пустая трата
        // времени и трафика пользователя.
        failed.push(`«${name}» — ${tools.bytes(file.size)}, больше предела ${tools.bytes(max)}`);
        continue;
      }
      if (!file.size) { failed.push(`«${name}» — файл пустой`); continue; }
      const label = `⏳ Загружаю ${files.length > 1 ? (i + 1) + ' из ' + files.length + ' · ' : ''}${tools.bytes(file.size)}`;
      say(label + '…');
      try {
        if (parted) {
          const r = await uploadParts(file, name, target, pct => say(label + ' · ' + pct + '%'));
          if (r.duplicate) same.push(r.file); else done++;
          continue;
        }
        const fd = new FormData();
        fd.append('name', name);
        if (target) fd.append('folder_id', String(target));
        fd.append('file', file, name);
        // Минута на связь плюс запас из расчёта скромных 50 КБ/с: на мобильном
        // интернете 30 секунд не хватит даже на несколько мегабайт.
        const budget = Math.min(15 * 60 * 1000, 60000 + (file.size / 1024 / 50) * 1000);
        const r = await tools.read('/api/miniapp/cloud/upload', { method: 'POST', body: fd, timeoutMs: budget });
        if (r.duplicate) same.push(r.file); else done++;
      } catch (e) { failed.push(`«${name}» — ${tools.error(e,'не загружен')}`); }
      finally { sending = null; }
    }
    if (!tools.session()) return;
    // Экран могли закрыть, пока файлы грузились: силой его не открываем.
    if (tools.here()) await tools.reload();
    const out = [];
    if (done) out.push(files.length > 1 ? '✅ Загружено: ' + done : '✅ Загружено');
    if (same.length === 1) {
      const f = same[0];
      out.push(`Такой файл уже есть: «${f.name}»` + (f.folder_name ? `, папка «${f.folder_name}»` : '')
        + (f.restored ? ' — вернул из корзины' : ''));
    } else if (same.length) out.push('Уже были в облаке: ' + same.length);
    if (failed.length) {
      const note = document.getElementById('cloudUpMsg');
      if (note) note.textContent = 'Не загружено: ' + failed.join('; ');
      out.push('⚠️ Не загружено: ' + failed.length);
    }
    tools.toast(out.join('. '));
  }
  form.onsubmit = event => {
    event.preventDefault();
    name = field.value.trim();
    offset = 0; picked = null;
    refresh();
  };
  return {refresh, upload, draft: () => ({name,view,folder})};
}
