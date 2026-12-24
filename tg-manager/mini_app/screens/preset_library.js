// Библиотека готовых пресетов.
//
// `services/preset_templates` — 67 КБ готовых настроек: 26 пресетов на четыре
// типа актива (канал, группа, бот, пост), у каждого название, описание,
// настраиваемые поля с подстановками {{KEY}} и готовый шаблон. Дверь была
// одна, в боте. Мини-апп показывал только СВОИ шаблоны владельца: библиотеки,
// из которой их берут, там не было вовсе — то есть в мини-аппе человек
// начинал с пустого списка и сочинял описание канала с нуля.
//
// Подстановки делает сервер (`render_template`) — единственный источник
// правды для {{KEY}}: собери их экран сам, и в шаблон уехало бы сырое
// {{COMPANY}}, что людям один раз уже доставалось.
let PL_ROWS = [], PL_TYPES = [], PL_TYPE = '';

async function openPresetLibrary() {
  push('s-presetlib');
  PL_TYPE = '';
  await loadPresetLibrary();
}

async function loadPresetLibrary() {
  const box = document.getElementById('plList');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/preset_library'
      + (PL_TYPE ? '?asset_type=' + encodeURIComponent(PL_TYPE) : ''));
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Библиотека не загрузилась'), 'loadPresetLibrary()');
    return;
  }
  PL_ROWS = listOf(d, 'items');
  PL_TYPES = listOf(d, 'types');
  _plTypesRender();
  if (!PL_ROWS.length) {
    box.innerHTML = empty('📚', 'Пресетов нет', 'Для этого типа актива готовых настроек пока нет.');
    return;
  }
  box.innerHTML = PL_ROWS.map((p, i) => '<div class="card" style="padding:12px;margin:0 0 8px">'
    + '<div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline">'
    + '<div style="font-weight:600">' + esc(p.name) + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(p.asset_label || '') + '</div></div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px;line-height:1.45">'
    + esc(p.description || '') + '</div>'
    + _plPreview(p)
    + '<button class="btn btn-s" style="width:100%;margin-top:8px;font-size:var(--fs-md)" onclick="openPresetClone(' + i + ')">📋 Скопировать в мои шаблоны</button>'
    + '</div>').join('');
}

function _plTypesRender() {
  const box = document.getElementById('plTypes');
  if (!box) return;
  box.innerHTML = '<span class="chip' + (PL_TYPE ? '' : ' on')
    + '" onclick="plSetType(\'\')" role="button" tabindex="0">Все</span>'
    + PL_TYPES.map(t => '<span class="chip' + (PL_TYPE === t.key ? ' on' : '')
      + '" onclick="plSetType(\'' + escJs(t.key) + '\')" role="button" tabindex="0">'
      + esc(t.label) + ' · ' + num(t.count) + '</span>').join('');
}

function plSetType(key) {
  PL_TYPE = key || '';
  loadPresetLibrary();
}

// Предпросмотр зависит от типа: у бота главное — команды и приветствие, у
// канала — название и описание, у поста — текст. Одной «универсальной»
// выжимкой у бота не осталось бы команд, а их и спрашивают в первую очередь.
function _plPreview(p) {
  const v = p.preview || {};
  let h = '';
  if (v.title) h += '<div style="font-size:var(--fs-sm);margin-top:6px">📛 ' + esc(v.title) + '</div>';
  if (v.short) h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">' + esc(v.short) + '</div>';
  if (v.description) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px;white-space:pre-wrap">'
      + esc(v.description) + '</div>';
  }
  if (v.text) {
    h += '<div style="font-size:var(--fs-sm);margin-top:6px;white-space:pre-wrap">' + esc(v.text) + '</div>';
  }
  if (v.welcome) {
    h += '<div style="font-size:var(--fs-sm);margin-top:6px;white-space:pre-wrap">💬 ' + esc(v.welcome) + '</div>';
  }
  const cmds = v.commands || [];
  if (cmds.length) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">🤖 Команд: '
      + num(cmds.length) + '</div>'
      + cmds.map(c => '<div style="font-size:var(--fs-sm);color:var(--hint)">/' + esc(c.command)
        + ' — ' + esc(c.description) + '</div>').join('');
  }
  return h;
}

// Окно настройки строится из JS: каркас в разметке — это вес страницы при
// ПЕРВОМ открытии мини-аппа, а окно нужно только здесь.
function _plModalEnsure() {
  let m = document.getElementById('plMbg');
  if (m) return m;
  m = document.createElement('div');
  m.className = 'mbg';
  m.id = 'plMbg';
  m.setAttribute('onclick', "if(event.target===this)closePresetClone()");
  // Классы — домовые: .mbg > .modal > .modal-x + .modal-title. Своих «mo-*»
  // в таблицах стилей нет вовсе, поэтому крестик был нулевой высоты, а
  // окно — без фона и без скругления.
  m.innerHTML = '<div class="modal">'
    + '<div class="modal-x" onclick="closePresetClone()" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="plMoTitle">Скопировать пресет</div>'
    + '<div id="plFields"></div>'
    + '<div class="field-err" id="prlErr"></div>'
    + '<button class="btn btn-p" data-main style="width:100%;margin-top:8px" onclick="submitPresetClone()">📋 Скопировать</button>'
    + '</div>';
  document.body.appendChild(m);
  return m;
}

let PL_CUR = null;

function openPresetClone(i) {
  PL_CUR = PL_ROWS[i] || null;
  if (!PL_CUR) return;
  _plModalEnsure();
  txt('plMoTitle', 'Пресет: ' + esc(PL_CUR.name));
  const fields = PL_CUR.fields || [];
  txt('plFields', '<div class="field"><label>Название шаблона</label>'
    + '<input id="plName" class="inp" value="' + esc(PL_CUR.name) + '"></div>'
    + (fields.length
        ? fields.map(f => '<div class="field"><label>' + esc(f.label) + '</label>'
            + '<input class="inp" data-pl-key="' + esc(f.key) + '" value="'
            + esc(f.default || '') + '"></div>').join('')
        : '<div style="font-size:var(--fs-sm);color:var(--hint)">У этого пресета нет настраиваемых полей — скопируется как есть.</div>'));
  txt('prlErr', '');
  showModal('plMbg');
}

function closePresetClone() {
  closeModal('plMbg');
}

async function submitPresetClone() {
  if (!PL_CUR) return;
  const subs = {};
  document.querySelectorAll('#plFields [data-pl-key]').forEach(el => {
    subs[el.getAttribute('data-pl-key')] = el.value || '';
  });
  const name = (document.getElementById('plName') || {}).value || '';
  try {
    const r = await api('/api/miniapp/preset_library/clone', {method: 'POST',
      body: JSON.stringify({key: PL_CUR.key, subs, name: name.trim() || null})});
    closePresetClone();
    toast('✅ Шаблон «' + name.trim() + '» скопирован');
    // Уводим туда, где копия лежит: иначе «скопировано» — слово без места.
    if (typeof openAssetTemplates === 'function') openAssetTemplates();
    else if (r && r.id) back();
  } catch (e) {
    txt('prlErr', esc(errRu(e, 'Не удалось скопировать')));
  }
}
