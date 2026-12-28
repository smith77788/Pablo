// Проект Гео-сети: сборка — города, компоненты, исполнители, правила.
//
// Одновременно открыт один шаг, а любая настройка правится по одной: у сети
// на сотню ресурсов общая форма была бы нечитаемой. Настройку можно задать
// на любом уровне (проект → компонент → страна → регион → город → ресурс);
// редактор для всех уровней один — goSetting.
'use strict';

function goKit() {
  return {
    fields: {
      name: {title: 'Название', tokens: true}, username: {title: 'Адрес @', tokens: true, hint: 'Пусто — ресурс без публичного адреса.'},
      about: {title: 'Описание', tokens: true, long: true},
      first_post: {title: 'Первый пост', tokens: true, long: true, hint: 'Пусто — выйдет короткий пост с названием.'},
      language: {title: 'Язык', hint: 'Код языка, например ru или de.'},
      timezone: {title: 'Часовой пояс', hint: 'Например, Europe/Berlin.'},
      role: {title: 'Кто создаёт'}, account: {title: 'Аккаунт', hint: 'Закрепить один аккаунт вместо выбора по роли.'},
      right: {title: 'Нужные права', hint: 'По этому значению сверяются права на существующих ресурсах.'},
    },
    tokens: {'{{CITY_NAME}}': 'город', '{{CITY_LOC}}': 'в городе', '{{CITY_SLUG}}': 'город латиницей', '{{REGION}}': 'регион',
            '{{COUNTRY}}': 'страна', '{{COUNTRY_CODE}}': 'код страны'},
    palette: [
      {key: 'news', kind: 'channel', title: 'Новости', settings: {name: 'Новости {{CITY_NAME}}', username: 'news_{{CITY_SLUG}}'}},
      {key: 'chat', kind: 'group', title: 'Чат', settings: {name: 'Чат {{CITY_NAME}}', username: 'chat_{{CITY_SLUG}}'}},
      {key: 'events', kind: 'channel', title: 'Афиша', settings: {name: 'Афиша {{CITY_NAME}}', username: 'events_{{CITY_SLUG}}'}},
      {key: 'help', kind: 'bot', title: 'Справка', settings: {name: 'Справка {{CITY_NAME}}', username: 'help_{{CITY_SLUG}}_bot'}},
      {key: 'channel', kind: 'channel', title: 'Канал', settings: {name: '{{CITY_NAME}}'}},
      {key: 'group', kind: 'group', title: 'Группа', settings: {name: '{{CITY_NAME}}'}},
    ],
    laws: {
      max_per_account: ['Не больше ресурсов на один аккаунт', 'шт.'], max_share: ['Не больше доли сети на одном аккаунте', '%'],
      min_accounts: ['Сеть держат не меньше аккаунтов', 'шт.'], fresh_days: ['Проверка Telegram считается свежей', 'дн.'],
    },
  };
}

function goStep(step) { _go.step = _go.step === step ? '' : step; goRender(); }

function _goStepCard(key, number, title, summary, done, body) {
  const on = _go.step === key;
  return `<section class="go-step${on ? ' on' : ''}"><button type="button" class="go-step-head" aria-expanded="${on}" onclick="${UI.call('goStep', key)}">
      <span class="go-step-n${done ? ' is-done' : ''}">${done ? '✓' : number}</span><span class="go-row-main"><b>${title}</b><span class="go-dim">${summary}</span></span>
      <span class="chev">${on ? '⌄' : '›'}</span></button>${on ? `<div class="go-step-body">${body()}</div>` : ''}</section>`;
}

function goBuilder() {
  const net = _go.view.design, plan = _go.view.plan, accounts = new Set(net.roles.flatMap(r => r.accounts));
  const countries = new Map();
  net.places.forEach(x => countries.set(x.country || 'Без страны', (countries.get(x.country || 'Без страны') || 0) + 1));
  const rules = Object.keys(net.laws).length, exceptions = Object.keys(net.overrides).length;
  return `<div class="go-pad">
    ${_goStepCard('cities', 1, 'Города', net.places.length ? `${goCount(net.places.length, 'город', 'города', 'городов')} · ${goCount(countries.size, 'страна', 'страны', 'стран')}` : 'Где будет сеть',
      net.places.length, () => _goCities(net, countries))}
    ${_goStepCard('parts', 2, 'Компоненты', net.components.length ? UI.esc(net.components.map(c => c.title).join(', ')) : 'Что появится в каждом городе', net.components.length, () => _goParts(net))}
    ${_goStepCard('people', 3, 'Исполнители', accounts.size ? `${goCount(accounts.size, 'аккаунт', 'аккаунта', 'аккаунтов')} в ролях: ${net.roles.length}` : 'Какие аккаунты создают ресурсы', accounts.size, () => _goRoles(net))}
    ${_goStepCard('laws', 4, 'Правила сети', rules ? `Задано: ${rules}` : 'Необязательно: пределы, которые план не нарушит', rules, () => _goLaws(net))}
    ${_goStepCard('rest', 5, 'Исключения', exceptions ? `Задано: ${exceptions}` : 'Необязательно: где настройки отличаются', exceptions, () => _goOverrides(net))}
    <div class="go-result"><b>Получится ресурсов: ${UI.num(plan.total)}</b>
      <span class="go-dim">готово ${UI.num(plan.counts.ready)}, ждёт других ${UI.num(plan.counts.waits)}, с конфликтом ${UI.num(plan.counts.blocked)}</span>
      ${plan.problems ? goBtn('Разобрать конфликты', 'btn btn-s', 'goPane', 'check') : plan.total ? goBtn('Посмотреть план', 'btn btn-s', 'goPane', 'plan') : ''}</div></div>`;
}

// ── Города ──────────────────────────────────────────────────────────────────

function _goCities(net, countries) {
  return `${[...countries].map(([name, n]) => `<div class="go-row"><span class="go-row-main"><b>${UI.esc(name)}</b><span class="go-dim">${goCount(n, 'город', 'города', 'городов')}</span></span>
      ${goBtn('Убрать', 'btn btn-s', 'goDropCountry', goAddr(name))}</div>`).join('')}
    <div class="go-actions">${goBtn('+ Из каталога', 'btn btn-p', 'goCatalog')}${goBtn('+ Списком', 'btn btn-s', 'goCityText')}</div>
    ${net.places.length ? '<p class="go-dim">Один город убирается из его карточки на карте.</p>' : ''}`;
}

async function goDropCountry(ref) {
  const net = goDesign(), name = _goRefs[ref], left = net.places.filter(x => (x.country || 'Без страны') !== name);
  if (!await askConfirm(`Убрать из проекта: ${name}, городов ${net.places.length - left.length}? Созданные ресурсы останутся в Telegram.`)) return;
  net.places = left;
  goApply(net);
}

async function _goAddPlaces(body) {
  try {
    const got = (await api('/api/miniapp/geo_os/places', {method: 'POST', body: JSON.stringify(body)})).places;
    const net = goDesign(), have = new Set(net.places.map(x => x.id)), fresh = got.filter(x => !have.has(x.id));
    net.places.push(...fresh);
    if (fresh.length && !await goApply(net)) return;
    closeModal('goMbg');
    toast(fresh.length ? `Добавлено городов: ${fresh.length}` : 'Эти города уже в проекте');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Города не добавлены')); }
}

function goCityText() {
  goSheet('Города списком', `<p class="go-dim">По одному в строке. Страну можно указать через запятую: «Прага, Чехия».</p>
    <textarea class="inp" id="goCities" rows="7" aria-label="Список городов"></textarea>
    <div class="go-actions">${goBtn('Добавить', 'btn btn-p', 'goCityTextAdd')}</div>`);
}
function goCityTextAdd() {
  const text = document.getElementById('goCities').value.trim();
  if (text) _goAddPlaces({text}); else toast('Впишите хотя бы один город');
}

let _goCat = null;
async function goCatalog() {
  _goCat = {seq: 0, key: '', q: '', picked: new Set(), rows: [], total: null};
  goSheet('Каталог городов', goWait());
  try {
    _goCat.presets = (await api('/api/miniapp/geo_presets')).presets;
    txt('goSheetBody', `<input class="inp" type="search" placeholder="Страна или регион мира" aria-label="Поиск каталога" oninput="goCatalogList(this.value)"><div id="goCat"></div>`);
    goCatalogList('');
  } catch (e) { txt('goSheetBody', errHtml(errRu(e, 'Каталог не загрузился'), retryCall('goCatalog'))); }
}
function goCatalogList(query) {
  const want = query.trim().toLowerCase(), rows = _goCat.presets.map((x, i) => [x, i]).filter(([x]) => x.label.toLowerCase().includes(want));
  txt('goCat', `<div class="go-scroll">${rows.slice(0, 60).map(([x, i]) => `<button type="button" class="go-row" onclick="${UI.call('goCatalogOpen', i)}">
      <span class="go-row-main"><b>${UI.esc(x.label)}</b></span><span class="go-dim">${UI.num(x.count)}</span><span class="chev">›</span></button>`).join('') || UI.empty('Такого каталога нет.')}</div>
    ${UI.more({shown: Math.min(60, rows.length), total: rows.length})}`);
}
async function goCatalogOpen(index) {
  _goCat.key = _goCat.presets[index].key;
  txt('goSheetBody', `<b>${UI.esc(_goCat.presets[index].label)}</b>
    <input class="inp" type="search" placeholder="Найти город" aria-label="Найти город" oninput="goCatalogFind(this.value)">
    <div class="go-actions" id="goTop"></div><div class="go-scroll" id="goCat"></div>
    <div class="go-actions">${goBtn('Добавить выбранные', 'btn btn-p', 'goCatalogAdd')}</div><p class="go-dim" id="goPicked" role="status"></p>`);
  _goCatalogLoad();
}
function goCatalogFind(value) { clearTimeout(_goFind); _goFind = setTimeout(() => { _goCat.q = value.trim(); _goCatalogLoad(); }, 300); }
// Города каталога идут страницами по сотне. Раньше бралась ровно одна
// страница и под списком стояло «Показано 100 из 2437» без единой кнопки:
// сто первый город нельзя было отметить вовсе, оставалось угадывать его
// поиском. Индексы галочек считаются от cat.rows, поэтому догрузка
// дописывает в тот же массив.
function _goCatalogRows(cat) {
  return cat.rows.map((c, i) => `<label class="chk-row go-row"><input type="checkbox" ${cat.picked.has(c.city_id) ? 'checked' : ''} onchange="goCatalogPick(${i},this.checked)">
      <span class="go-row-main"><b>${UI.esc(c.city_native || c.city)}</b><span class="go-dim">${UI.esc(c.region_native || c.region || '')}</span></span>
      <span class="go-dim">${c.population ? UI.num(c.population) : ''}</span></label>`).join('');
}

function _goCatalogHtml(cat) {
  if (!cat.rows.length) return UI.empty('Город не нашёлся.');
  return _goCatalogRows(cat) + UI.more({shown: cat.rows.length, total: cat.total,
    fn: 'goCatalogMore', allLabel: 'Показаны все города каталога'});
}

async function goCatalogMore() {
  const cat = _goCat, seq = cat.seq;
  try {
    const d = await api('/api/miniapp/geo_presets?' + new URLSearchParams(
      {cities: cat.key, limit: '100', q: cat.q, offset: String(cat.rows.length)}));
    if (cat !== _goCat || seq !== cat.seq) return;
    const known = new Set(cat.rows.map(c => String(c.city_id)));
    const add = (d.cities || []).filter(c => !known.has(String(c.city_id)));
    cat.rows = cat.rows.concat(add);
    cat.total = add.length ? (d.filtered_total != null ? d.filtered_total : null) : cat.rows.length;
    txt('goCat', _goCatalogHtml(cat));
    _goPickedNote();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Города не догрузились')); }
}

async function _goCatalogLoad() {
  const cat = _goCat, seq = ++cat.seq;
  txt('goCat', goWait());
  try {
    const d = await api('/api/miniapp/geo_presets?' + new URLSearchParams({cities: cat.key, limit: '100', q: cat.q}));
    if (cat !== _goCat || seq !== cat.seq) return;
    cat.rows = d.cities;
    cat.total = d.filtered_total;
    txt('goTop', cat.q ? '' : [5, 10, 25, 50].filter(n => n <= d.cities.length).map(n => goBtn(`${n} крупнейших`, 'chip', 'goCatalogTop', n)).join(''));
    txt('goCat', _goCatalogHtml(cat));
    _goPickedNote();
  } catch (e) { if (cat === _goCat && seq === cat.seq) txt('goCat', errHtml(errRu(e, 'Города не загрузились'), '_goCatalogLoad()')); }
}
function _goPickedNote() { txt('goPicked', _goCat.picked.size ? `Выбрано: ${UI.num(_goCat.picked.size)}` : 'Отметьте города или возьмите крупнейшие'); }
function goCatalogPick(i, on) { const id = _goCat.rows[i].city_id; on ? _goCat.picked.add(id) : _goCat.picked.delete(id); _goPickedNote(); }
function goCatalogTop(n) {
  _goCat.picked = new Set(_goCat.rows.slice(0, n).map(c => c.city_id));
  document.querySelectorAll('#goCat input').forEach((el, i) => { el.checked = i < n; });
  _goPickedNote();
}
function goCatalogAdd() {
  if (!_goCat.picked.size) return toast('Сначала отметьте города');
  _goAddPlaces({preset: _goCat.key, ids: [..._goCat.picked]});
}

// ── Компоненты: нажать или перетащить ───────────────────────────────────────

function _goParts(net) {
  const sample = c => (_go.kids.size && [..._go.nodes.values()].find(n => n.component === c.key)) || null;
  return `${net.components.length ? '' : `<p class="go-dim">Готовая сеть для каждого города, дальше меняйте как угодно:</p>
      <div class="go-actions">${goBtn('Новости и чат', 'btn btn-p', 'goStarter', 2)}${goBtn('Новости, чат, афиша', 'btn btn-s', 'goStarter', 3)}</div>`}
    <p class="go-dim">Нажмите на заготовку или перетащите её в сеть. Если бросить на готовый компонент, новый создастся после него.</p>
    <div class="go-palette">${goKit().palette.map((x, i) => `<button type="button" class="go-tile" data-go-drag="${i}" onpointerdown="goDragStart(event,${i})" onclick="${UI.call('goPart', i)}">
      <span aria-hidden="true">${goWords().kinds[x.kind]}</span>${x.title}</button>`).join('')}</div>
    <div class="go-drop" id="goDrop"><div class="go-dim">В каждом городе</div>
      ${net.components.map((c, i) => `<button type="button" class="go-part" data-go-part="${i}" onclick="${UI.call('goPartSheet', i)}">
        <span class="go-row-ico" aria-hidden="true">${goWords().kinds[c.kind]}</span><span class="go-row-main"><b>${UI.esc(c.title)}</b>
        <span class="go-dim">${sample(c) ? 'Например: ' + UI.esc(sample(c).title) + (sample(c).username ? ' · @' + UI.esc(sample(c).username) : '') : 'Появится после выбора городов'}</span>
        ${c.needs.length ? `<span class="go-dim">↳ после: ${UI.esc(c.needs.map(n => net.components.find(x => x.key === n)?.title || n).join(', '))}</span>` : ''}</span><span class="chev">›</span></button>`).join('')
      || '<div class="go-empty-drop">Перетащите сюда первую заготовку</div>'}</div>`;
}

// Готовый набор: новости первыми, остальное создаётся после них.
function goStarter(size) {
  const net = goDesign();
  goKit().palette.slice(0, size).forEach((x, i) => net.components.push({key: x.key, kind: x.kind, title: x.title, needs: i ? ['news'] : [], settings: {...x.settings}}));
  goApply(net);
}

function goPart(index, after) {
  const net = goDesign(), from = goKit().palette[index], used = new Set(net.components.map(c => c.key));
  let n = 1;
  while (used.has(from.key + (n > 1 ? n : ''))) n++;
  const tail = n > 1 ? n : '', settings = {...from.settings};
  // Второй такой же компонент сразу получает своё имя и адрес: иначе оба
  // претендовали бы на один @, и проект начался бы с конфликта.
  if (tail) {
    settings.name += ' ' + tail;
    if (settings.username) settings.username = settings.username.replace('_{{CITY_SLUG}}', tail + '_{{CITY_SLUG}}');
  }
  net.components.push({key: from.key + tail, kind: from.kind, title: from.title + (tail && ' ' + tail),
                     needs: after == null ? [] : [net.components[after].key], settings});
  goApply(net);
}

function goDragStart(ev, index) {
  if (ev.button) return;
  const tile = ev.currentTarget, x0 = ev.clientX, y0 = ev.clientY;
  let ghost = null, over = null;
  const target = e => {
    const el = document.elementFromPoint(e.clientX, e.clientY);
    return el?.closest('[data-go-part]') || el?.closest('#goDrop');
  };
  const move = e => {
    if (!ghost && Math.hypot(e.clientX - x0, e.clientY - y0) < 8) return;
    if (!ghost) {
      ghost = tile.cloneNode(true);
      ghost.classList.add('is-ghost');
      document.body.append(ghost);
      document.getElementById('goDrop').classList.add('is-ready');
    }
    ghost.style.transform = `translate(${e.clientX - 44}px,${e.clientY - 60}px)`;
    const now = target(e);
    if (now !== over) { over?.classList.remove('is-over'); now?.classList.add('is-over'); over = now; }
  };
  const end = e => {
    document.removeEventListener('pointermove', move);
    document.removeEventListener('pointerup', end);
    document.removeEventListener('pointercancel', end);
    if (!ghost) return;
    ghost.remove();
    over?.classList.remove('is-over');
    document.getElementById('goDrop')?.classList.remove('is-ready');
    // Отпускание после переноса браузер считает ещё и нажатием на плитку.
    const stop = c => { c.stopPropagation(); c.preventDefault(); };
    tile.addEventListener('click', stop, {capture: true, once: true});
    setTimeout(() => tile.removeEventListener('click', stop, {capture: true}), 0);
    if (e.type === 'pointerup' && over) goPart(index, over.dataset.goPart == null ? null : Number(over.dataset.goPart));
  };
  document.addEventListener('pointermove', move);
  document.addEventListener('pointerup', end);
  document.addEventListener('pointercancel', end);
}

function goPartSheet(index) {
  const net = _go.view.design, c = net.components[index], ref = goAddr('component:' + c.key);
  goSheet(c.title, `${_goSettingRows(ref, c.settings, ['name', 'username', 'about', 'first_post', 'role', 'right'])}
    ${net.components.length > 1 ? `<div class="sec">Создавать после</div>${net.components.filter(x => x !== c).map(x => `<label class="chk-row go-row"><input type="checkbox" ${c.needs.includes(x.key) ? 'checked' : ''}
      onchange="goNeeds(${index},${net.components.indexOf(x)},this)"><span class="go-row-main"><b>${UI.esc(x.title)}</b></span></label>`).join('')}` : ''}
    <div class="go-actions">${goBtn('Переименовать', 'btn btn-s', 'goPartName', index)}${goBtn('Убрать компонент', 'btn btn-s', 'goPartDrop', index)}</div>`);
}
async function goNeeds(index, other, box) {
  const net = goDesign(), key = net.components[other].key, c = net.components[index];
  c.needs = box.checked ? [...c.needs, key] : c.needs.filter(k => k !== key);
  if (!await goApply(net)) box.checked = !box.checked;
}
async function goPartName(index) {
  const net = goDesign(), name = (await askPrompt('Название компонента', {value: net.components[index].title}) || '').trim();
  if (!name) return;
  net.components[index].title = name;
  if (await goApply(net)) goPartSheet(index);
}
async function goPartDrop(index) {
  const net = goDesign(), c = net.components[index];
  if (!await askConfirm(`Убрать «${c.title}» из всех городов проекта? Созданные ресурсы останутся в Telegram.`)) return;
  net.components.splice(index, 1);
  net.components.forEach(x => { x.needs = x.needs.filter(k => k !== c.key); });
  for (const a of Object.keys(net.overrides)) if (a.endsWith('#' + c.key) || a.startsWith('res:') && a.endsWith('/' + c.key)) delete net.overrides[a];
  closeModal('goMbg');
  goApply(net);
}

// ── Исполнители и правила ───────────────────────────────────────────────────

function _goRoles(net) {
  const accounts = _go.view.accounts;
  return `${net.roles.map((r, i) => {
    const off = r.accounts.filter(a => !accounts[a]?.usable);
    return `<div class="go-row"><span class="go-row-main"><b>${UI.esc(r.title)}</b><span class="go-dim">${goCount(r.accounts.length, 'аккаунт', 'аккаунта', 'аккаунтов')}${off.length ? `, не готовы: ${off.length}` : ''}</span>
      ${off.slice(0, 3).map(a => `<span class="go-dim">${UI.esc(accounts[a]?.label || 'Аккаунт удалён')}: ${UI.esc(accounts[a]?.reason || 'недоступен')}</span>`).join('')}</span>
      ${goBtn('Аккаунты', 'btn btn-s', 'goRoleAccounts', i)}${net.roles.length > 1 ? goBtn('✕', 'go-x', 'goRoleDrop', i) : ''}</div>`;
  }).join('')}
    <div class="go-actions">${goBtn(net.roles.length ? '+ Ещё роль' : 'Выбрать аккаунты', net.roles.length ? 'btn btn-s' : 'btn btn-p', 'goRoleAdd')}</div>
    <p class="go-dim">Внутри роли аккаунт выбирается сам: сначала с адресом в той же стране, затем наименее загруженный.</p>`;
}
async function goRoleAccounts(index) {
  const net = goDesign(), picked = await pickAccounts({title: net.roles[index].title, preselected: net.roles[index].accounts});
  if (!picked) return;
  net.roles[index].accounts = picked.sort((a, b) => a - b);
  goApply(net);
}
async function goRoleAdd() {
  const net = goDesign(), first = !net.roles.length;
  const title = first ? 'Создатели' : (await askPrompt('Название роли', {placeholder: 'Например, Германия'}) || '').trim();
  if (!title) return;
  const picked = await pickAccounts({title});
  if (!picked?.length) return;
  let n = 1;
  while (net.roles.some(r => r.key === 'role' + n)) n++;
  net.roles.push({key: 'role' + n, title, accounts: picked.sort((a, b) => a - b)});
  if (first) net.defaults.role = 'role' + n;
  goApply(net);
}
async function goRoleDrop(index) {
  const net = goDesign(), gone = net.roles.splice(index, 1)[0];
  if (!await askConfirm(`Убрать роль «${gone.title}»?`)) return;
  for (const s of [net.defaults, ...net.components.map(c => c.settings), ...Object.values(net.overrides).map(o => o.settings || {})])
    if (s.role === gone.key) delete s.role;
  if (!net.defaults.role && net.roles.length) net.defaults.role = net.roles[0].key;
  goApply(net);
}

function _goLaws(net) {
  return Object.entries(goKit().laws).map(([key, [title, unit]]) => `<label class="go-row"><span class="go-row-main"><b>${title}</b>
      <span class="go-dim">${key === 'fresh_days' && !net.laws[key] ? 'Сейчас 14 дн.' : net.laws[key] ? '' : 'Не ограничено'}</span></span>
      <input class="inp go-short" type="number" inputmode="numeric" min="1" value="${net.laws[key] || ''}" aria-label="${title}, ${unit}" onchange="goLaw('${key}',this)"> ${unit}</label>`).join('') +
    '<p class="go-dim">План с нарушенным правилом нельзя подтвердить.</p>';
}
async function goLaw(key, input) {
  const net = goDesign();
  if (input.value.trim()) net.laws[key] = Number(input.value); else delete net.laws[key];
  if (!await goApply(net)) input.value = _go.view.design.laws[key] || '';
}

// ── Исключения на любом уровне ──────────────────────────────────────────────

function _goOverrides(net) {
  const rows = Object.entries(net.overrides);
  return (rows.slice(0, 60).map(([a, o]) => `<div class="go-row"><span class="go-row-main"><b>${UI.esc(goWhere(a))}</b>
      <span class="go-dim">${o.skip === true ? 'исключено из сети' : o.skip === false ? 'возвращено в сеть' : ''}
      ${Object.entries(o.settings || {}).map(([k, v]) => `${goKit().fields[k].title}: ${UI.esc(goValue(k, v))}`).join('; ')}</span></span>
      ${goBtn('✕', 'go-x', 'goOverrideDrop', goAddr(a))}</div>`).join('') || '<p class="go-dim">Откройте страну, город или ресурс на карте и нажмите «Настроить».</p>') +
    (rows.length > 60 ? UI.more({shown: 60, total: rows.length}) : '');
}
function goOverrideDrop(ref) {
  const net = goDesign();
  delete net.overrides[_goRefs[ref]];
  goApply(net);
}

// Слой настроек по адресу: у проекта, компонента и любого места — свой.
function _goLayer(net, address, create) {
  if (address === 'project') return net.defaults;
  if (address.startsWith('component:')) return net.components.find(c => c.key === address.slice(10)).settings;
  if (!net.overrides[address]) { if (!create) return {}; net.overrides[address] = {}; }
  return net.overrides[address].settings || (create ? net.overrides[address].settings = {} : {});
}

function _goSettingRows(ref, own, keys) {
  return keys.map(k => `<button type="button" class="go-row" onclick="${UI.call('goSetting', ref, k)}"><span class="go-row-main"><span class="go-dim">${goKit().fields[k].title}</span>
    <b>${k in own ? UI.esc(goValue(k, own[k])) : 'как у общего'}</b></span><span class="chev">›</span></button>`).join('');
}

function goLayerSheet(ref) {
  const p = _go, address = _goRefs[ref], net = p.view.design, [place, only] = address.split('#');
  const level = place.split(':')[0], geo = ['country', 'region', 'city'].includes(level), o = net.overrides[address] || {};
  const scopes = geo && net.components.length > 1 ? `<div class="go-states">${goBtn('Все компоненты', 'chip' + (only ? '' : ' on'), 'goLayerSheet', goAddr(place))}${net.components.map(c =>
    goBtn(UI.esc(c.title), 'chip' + (only === c.key ? ' on' : ''), 'goLayerSheet', goAddr(place + '#' + c.key))).join('')}</div>` : '';
  goSheet(place === 'project' ? 'Настройки всей сети' : p.nodes.get(place)?.title || goWhere(place), `
    <p class="go-dim">${place === 'project' ? 'Действуют везде, где не задано своё.' : 'Действуют только здесь и сильнее общих.'}</p>${scopes}
    ${_goSettingRows(ref, _goLayer(net, address), Object.keys(goKit().fields))}
    ${place === 'project' ? '' : `<div class="go-actions">${goBtn(o.skip ? 'Вернуть в сеть' : 'Исключить из сети', 'btn btn-s', 'goSkip', ref)}
      ${level === 'city' && !only ? goBtn('Убрать город', 'btn btn-s', 'goCityDrop', ref) : ''}</div>`}`);
}

async function goSkip(ref) {
  const net = goDesign(), address = _goRefs[ref], o = net.overrides[address] || {}, off = !o.skip;
  if (off && !await askConfirm(`Исключить из сети: ${goWhere(address)}? Созданное останется в Telegram, вернуть можно в «Сборка → Исключения».`)) return;
  if (off) net.overrides[address] = {...o, skip: true};
  else { delete o.skip; if (!Object.keys(o.settings || {}).length) delete net.overrides[address]; }
  closeModal('goMbg');
  goApply(net);
}
async function goCityDrop(ref) {
  const net = goDesign(), id = _goRefs[ref].slice(5);
  if (!await askConfirm(`Убрать город «${goWhere(_goRefs[ref])}» из проекта? Созданное останется в Telegram.`)) return;
  net.places = net.places.filter(x => x.id !== id);
  closeModal('goMbg');
  goApply(net);
}

function goSetting(ref, key) {
  const p = _go, address = _goRefs[ref], own = _goLayer(p.view.design, address), f = goKit().fields[key], value = own[key] ?? '';
  const node = p.nodes.get(address), choices = key === 'role' ? p.view.design.roles.map(r => [r.key, r.title])
    : key === 'right' ? [['creator', 'создатель'], ['admin', 'администратор']]
    : key === 'account' ? Object.entries(p.view.accounts).map(([id, a]) => [id, a.label + (a.usable ? '' : ` (${a.reason})`)]) : null;
  const field = choices ? `<select class="inp" id="goValue" aria-label="${f.title}">${choices.map(([v, t]) => `<option value="${UI.esc(v)}"${String(value) === v ? ' selected' : ''}>${UI.esc(t)}</option>`).join('')}</select>`
    : f.long ? `<textarea class="inp" id="goValue" rows="5" aria-label="${f.title}">${UI.esc(value)}</textarea>`
      : `<input class="inp" id="goValue" value="${UI.esc(value)}" aria-label="${f.title}" autocapitalize="off" autocomplete="off">`;
  goSheet(f.title, `<p class="go-dim">Где действует: ${UI.esc(goWhere(address))}</p>${field}
    ${f.tokens ? `<div class="go-states">${Object.entries(goKit().tokens).map(([t, label]) => goBtn('+ ' + label, 'chip', 'goToken', goAddr(t))).join('')}</div>` : ''}
    ${f.hint ? `<p class="go-dim">${f.hint}</p>` : ''}
    <div class="go-actions">${goBtn('Применить', 'btn btn-p', 'goSettingSave', ref, key)}
      ${key in own ? goBtn('Как у общего', 'btn btn-s', 'goSettingSave', ref, key, 1) : ''}${node?.level === 'resource' ? goBtn('Назад', 'btn btn-s', 'goNode', ref) : ''}</div>`);
}
function goToken(ref) {
  const el = document.getElementById('goValue'), token = _goRefs[ref];
  el.setRangeText(token, el.selectionStart, el.selectionEnd, 'end');
  el.focus();
}
async function goSettingSave(ref, key, reset) {
  const net = goDesign(), address = _goRefs[ref], layer = _goLayer(net, address, true), value = document.getElementById('goValue').value;
  if (reset) delete layer[key]; else layer[key] = key === 'account' ? Number(value) : value.trim();
  const o = net.overrides[address];
  if (o && !Object.keys(o.settings || {}).length && o.skip === undefined) delete net.overrides[address];
  if (await goApply(net)) { closeModal('goMbg'); toast('Добавлено в черновик'); }
}
