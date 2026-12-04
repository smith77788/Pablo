'use strict';

const NETWORK_INVENTORY_KINDS = {
  channel: 'Канал', group: 'Группа', bot: 'Бот', account: 'Профиль',
};
const NETWORK_INVENTORY_STATES = {
  same: 'Совпадает', changed: 'Изменилось', conflict: 'Разный тип',
  desired: 'Нет в текущем списке', existing: 'Нет в плане',
};

function networkInventoryParse(source) {
  if (source.length > 512 * 1024) return {error: 'Вставьте до 512 КБ текста.'};
  const rows = new Map(), issues = [];
  const lines = source.replace(/^\uFEFF/, '').split(/\r\n|\r|\n/);
  if (lines.length > 5002) return {error: 'Вставьте до 5000 строк на список.'};
  const seen = new Map();
  for (let n = 0; n < lines.length; n++) {
    if (!lines[n].trim()) continue;
    const fields = lines[n].split('\t').map(s => s.trim().normalize('NFC'));
    if (n === 0 && fields.join('\t') === 'type\tkey\tname\tproject') continue;
    const [type, raw, name, project] = fields;
    if (fields.length !== 4 || !Object.hasOwn(NETWORK_INVENTORY_KINDS, type) ||
        !/^[a-z0-9][a-z0-9._-]{0,47}$/i.test(raw || '') ||
        !name || name.length > 120 || !project || project.length > 80 ||
        /[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/.test(name + project)) {
      issues.push({line:n + 1, error:'проверьте тип, ключ, название и проект'});
      continue;
    }
    const key = raw.toLowerCase();
    if (seen.has(key)) {
      issues.push({line:n + 1, error:'ключ уже в строке ' + seen.get(key)});
      continue;
    }
    seen.set(key, n + 1);
    rows.set(key, {key, type, name, project});
  }
  if (rows.size > 5000) return {error: 'Вставьте до 5000 строк на список.'};
  return {rows, issues};
}

function networkInventoryCompare(current, desired) {
  const counts = Object.fromEntries(Object.keys(NETWORK_INVENTORY_STATES).map(k => [k, 0]));
  const rows = [];
  for (const key of new Set([...desired.keys(), ...current.keys()])) {
    const before = current.get(key), after = desired.get(key);
    const state = !before ? 'desired' : !after ? 'existing' : before.type !== after.type ? 'conflict'
      : before.name !== after.name || before.project !== after.project ? 'changed' : 'same';
    counts[state]++;
    rows.push({key, before, after, state});
  }
  return {rows, counts};
}

// Use the exact local resource ID, never the rounded JS projection.
function networkInventoryProject(data) {
  if (!data || !Array.isArray(data.nodes)) return null;
  const label = (value,n) => (value || '').replace(/[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+/g,' ').trim().slice(0,n);
  const title = label(data.name,80) || 'Сетка ' + data.id;
  const rows = new Map();
  let skipped = 0;
  for (const node of data.nodes) {
    const type = node.type === 'chat' ? 'group' : node.type, id = node.object_id_text;
    const key = type + '-' + id;
    if (node.resource_available !== true || !Object.hasOwn(NETWORK_INVENTORY_KINDS,type) ||
        typeof id !== 'string' || !/^-?[1-9]\d{0,18}$/.test(id) || rows.has(key)) {
      skipped++;
      continue;
    }
    rows.set(key,[type,key,label(node.label,120) || key,title].join('\t'));
  }
  const text = [...rows.values()].join('\n');
  return {title,text,count:rows.size,skipped,error:networkInventoryParse(text).error};
}

export function openNetworkInventory(project) {
  let screen = document.getElementById('s-network-inventory');
  if (!screen) {
    screen = document.createElement('section');
    screen.id = 's-network-inventory';
    screen.className = 'screen';
    screen.innerHTML = `<div class="hdr"><button class="back" type="button" aria-label="Назад">←</button>
      <div class="hdr-title">Сверка сетки</div></div><div style="padding:8px 12px 16px">
      <p class="field-note">Сверьте план со своими ресурсами. Данные остаются во вкладке. Запросов в Telegram нет.</p>
      <details><summary>Формат для вставки из таблицы</summary><p class="field-note">4 столбца: тип (channel, group, bot, account), постоянный внутренний ключ, название, проект. Один ключ на ресурс, регистр ключа не важен. Не вставляйте пароли и токены.</p>
      <pre style="white-space:pre-wrap">channel&#9;news-ua&#9;Новости&#9;Ровно</pre></details>
      <label>Что уже есть<textarea class="inp" style="box-sizing:border-box;max-width:100%" rows="3" spellcheck="false"></textarea></label>
      <label>Что должно быть<textarea class="inp" style="box-sizing:border-box;max-width:100%" rows="3" spellcheck="false"></textarea></label>
      <p class="field-note" data-import-note></p>
      <div style="display:flex;flex-wrap:wrap;gap:6px"><button type="button" class="btn btn-s">Взять из сетки</button>
      <button type="button" class="btn btn-s">Скопировать в план</button>
      <button type="button" class="btn btn-p">Сверить</button>
      <button type="button" class="btn btn-s">Очистить</button></div>
      <p class="field-note" role="status"></p><div data-inventory-report></div></div>`;
    const [current, desired] = screen.querySelectorAll('textarea');
    const [backBtn, load, copy, submit, reset] = screen.querySelectorAll('button');
    const status = screen.querySelector('[role=status]');
    const report = screen.querySelector('[data-inventory-report]');
    const clear = () => { report.replaceChildren(); status.textContent = ''; };
    const update = () => { copy.disabled = !current.value.trim(); };
    const wipe = () => { current.value = desired.value = ''; clear(); update(); };
    const note = screen.querySelector('[data-import-note]');
    let source = null, token;
    async function replace(field, value) {
      const prev = field.value, snapshot = source, key = TK;
      if (!value || (prev && !await askConfirm('Заменить текст в этом поле?'))) return;
      if (TK !== key || source !== snapshot || field.value !== prev || !screen.classList.contains('show')) return;
      field.value = value;
      field.dispatchEvent(new Event('input'));
      field.focus();
    }
    load.addEventListener('click',() => { if (!source?.error) replace(current,source?.text); });
    copy.addEventListener('click',() => { replace(desired,current.value); });
    backBtn.addEventListener('click', () => { back(); });
    for (const field of [current, desired]) field.addEventListener('input', () => {
      clear(); update();
      status.textContent = 'Списки изменены. Сверьте заново.';
    });
    reset.addEventListener('click', async () => {
      if (!(current.value || desired.value)) return;
      if (await askConfirm('Очистить оба списка сверки?')) { wipe(); current.focus(); }
    });
    submit.addEventListener('click', () => {
      clear();
      const lists = [networkInventoryParse(current.value), networkInventoryParse(desired.value)];
      for (const [i, list] of lists.entries()) {
        for (const message of list.error ? [list.error] : list.issues.slice(0, 12)
          .map(issue => 'Строка ' + issue.line + ': ' + issue.error)
          .concat(list.issues.length > 12 ? ['Других ошибок: ' + (list.issues.length - 12)] : [])) {
          const p = document.createElement('p');
          p.textContent = (i ? 'План. ' : 'Текущий список. ') + message;
          report.append(p);
        }
      }
      if (report.children.length) { status.textContent = 'Исправьте ввод. Результаты не рассчитаны.'; return; }
      const result = networkInventoryCompare(lists[0].rows, lists[1].rows);
      if (!result.rows.length) { status.textContent = 'Вставьте хотя бы одну строку.'; return; }
      status.textContent = 'Текущий список: ' + lists[0].rows.size + ' · План: ' + lists[1].rows.size;
      networkInventoryRender(report, result);
    });
    document.getElementById('content').append(screen);
    screen.addEventListener('inventoryopen', ({detail}) => {
      if (token !== TK) wipe();
      token = TK;
      source = networkInventoryProject(detail);
      load.disabled = !source?.text || !!source.error;
      note.textContent = source ? source.title + ': ' + source.count + ' связанных, пропущено ' +
        source.skipped + '.' + (source.error ? ' ' + source.error : '') : 'Выберите сетку или вставьте список.';
      update();
    });
  }
  screen.dispatchEvent(new CustomEvent('inventoryopen',{detail:project}));
  push(screen.id);
}

function networkInventoryRender(report, result) {
  const filter = document.createElement('select'), query = document.createElement('input'), summary = document.createElement('p');
  const list = document.createElement('ol'), controls = document.createElement('div');
  const prev = document.createElement('button'), next = document.createElement('button');
  filter.setAttribute('aria-label', 'Результат сверки');
  filter.className = query.className = 'inp';
  filter.style.cssText = query.style.cssText = 'box-sizing:border-box;max-width:100%';
  query.type = 'search'; query.placeholder = 'Ключ, название или проект';
  query.setAttribute('aria-label', query.placeholder);
  filter.add(new Option('Все · ' + result.rows.length, ''));
  for (const [key, name] of Object.entries(NETWORK_INVENTORY_STATES)) {
    if (result.counts[key]) filter.add(new Option(name + ' · ' + result.counts[key], key));
  }
  list.style.cssText = 'padding-left:22px;overflow-wrap:anywhere';
  summary.className = 'field-note';
  summary.setAttribute('aria-live', 'polite');
  controls.style.cssText = 'display:flex;gap:6px;justify-content:space-between';
  prev.textContent = 'Предыдущие'; next.textContent = 'Дальше';
  for (const b of [prev, next]) { b.type = 'button'; b.className = 'btn btn-s'; }
  let offset = 0;
  const render = () => {
    const term = query.value.trim().toLowerCase();
    const rows = result.rows.filter(r => (!filter.value || r.state === filter.value) &&
      (!term || [r.key, r.before?.name, r.before?.project, r.after?.name, r.after?.project]
        .some(s => s?.toLowerCase().includes(term))));
    const end = Math.min(offset + 30, rows.length);
    summary.textContent = rows.length ? (offset + 1) + '–' + end + ' из ' + rows.length : 'Ничего не найдено';
    const text = r => r ? NETWORK_INVENTORY_KINDS[r.type] + ' · ' + r.name + ' · ' + r.project : '—';
    list.start = offset + 1;
    list.replaceChildren(...rows.slice(offset, end).map(r => {
      const li = document.createElement('li'), info = document.createElement('small');
      li.style.marginBottom = '8px';
      li.textContent = r.key + ' · ' + NETWORK_INVENTORY_STATES[r.state];
      info.style.display = 'block';
      info.textContent = r.state === 'same' ? text(r.after) :
        'Было: ' + text(r.before) + ' → План: ' + text(r.after);
      li.append(info);
      return li;
    }));
    prev.disabled = !offset; next.disabled = end === rows.length;
  };
  filter.addEventListener('change', () => { offset = 0; render(); });
  query.addEventListener('input', () => { offset = 0; render(); });
  prev.addEventListener('click', () => { offset -= 30; render(); });
  next.addEventListener('click', () => { offset += 30; render(); });
  controls.append(prev, next);
  report.append(filter, query, summary, controls, list);
  render();
}
