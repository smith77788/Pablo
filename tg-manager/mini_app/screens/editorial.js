// Редактор канала (Virtual Channel Administrator): правила, по которым пост
// проверяется перед публикацией, и совет редактора на подтверждении.
// Совет — не запрет: публиковать можно как есть. Правила общие для всех
// каналов владельца (массовая публикация идёт сразу во все).

let _edEpoch = 0, _edEdits = 0;
// Канал, чьи правила открыты (виртуальный администратор канала); null — общие.
let _edChannel = null;

function _edPath(path = '/api/miniapp/editorial/policy') {
  return path + (_edChannel ? '?channel=' + encodeURIComponent(_edChannel) : '');
}

function _edScreen() {
  let el = document.getElementById('s-editorial');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-editorial';
  el.innerHTML =
    '<div class="hdr">' +
      '<button class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title"></div>' +
    '</div>' +
    '<div class="sub-sb"><div id="s-editorial-body">' +
      '<div class="spin-wrap"><div class="spin"></div></div>' +
    '</div></div>';
  document.body.appendChild(el);
  return el;
}

function _edActive(view) {
  return view === _edEpoch && STACK.at(-1) === 's-editorial';
}

async function openEditorialRules(channelId, draft = '') {
  _edChannel = channelId ? String(channelId) : null;
  const view = ++_edEpoch;
  _edScreen();
  push('s-editorial');
  const body = document.getElementById('s-editorial-body');
  body.oninput = () => {
    ++_edEdits;
    document.getElementById('edTryOut').textContent = '';
  };
  document.querySelector('#s-editorial .hdr-title').textContent = _edChannel ? 'Правила · '+_edChannel : 'Общие правила';
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api(_edPath());
    if (_edActive(view)) {
      body.innerHTML = _edRender(d.policy || {});
      document.getElementById('edTry').value = draft;
    }
  } catch (e) {
    if (_edActive(view)) body.innerHTML = errHtml(errRu(e), 'openEditorialRules(_edChannel)');
  }
}

function _edRender(p) {
  const dup = Math.round((Number(p.dup_threshold) || 0.6) * 1000) / 10;
  const dupOpts = Array.from(new Set([30, 40, 50, 60, 70, 80, 90, 100, dup])).sort((a,b)=>a-b).map(function (x) {
    return '<option value="' + x + '"' + (x === dup ? ' selected' : '') + '>' + x + '%</option>';
  }).join('');
  const maxChars = p.max_chars < 4096 ? p.max_chars : '';
  const pillars = (p.pillars || []).map(x => x.name + ': ' + x.weight).join('\n');
  const mode = ['manual', 'semi', 'autonomous'].indexOf(p.autonomy_mode) >= 0 ? p.autonomy_mode : 'manual';
  const modeOpt = function (val, label) {
    return '<option value="' + val + '"' + (val === mode ? ' selected' : '') + '>' + label + '</option>';
  };
  return _edChannelActions(p) +
    '<div class="sec">Режим администратора</div>' +
    '<div class="lst" style="padding:14px">' +
      '<div class="field"><label for="edMode">Что редактор делает с браком</label>' +
        '<select id="edMode">' +
          modeOpt('manual', 'Только советует — не блокирует') +
          modeOpt('semi', 'Блокирует запрещённые слова и начала') +
          modeOpt('autonomous', 'Блокирует любые нарушения и повторы') +
        '</select>' +
        '<div class="field-note">Причины остановки видны в итоге операции.</div></div>' +
    '</div>' +
    '<div class="sec">Повторы</div>' +
    '<div class="lst" style="padding:14px">' +
      '<div class="field"><label for="edDup">Порог совпадения текста</label>' +
        '<select id="edDup">' + dupOpts + '</select>' +
        '<div class="field-note">Ниже порог — строже проверка.</div></div>' +
    '</div>' +
    '<div class="sec">Голос канала</div>' +
    '<div class="lst" style="padding:14px">' +
      '<div style="display:flex;gap:10px">' +
        '<div class="field" style="flex:1"><label for="edEmoji">Эмодзи, не больше</label>' +
          '<input type="number" id="edEmoji" min="0" max="100" inputmode="numeric" placeholder="без лимита" value="' + esc(p.max_emoji) + '"></div>' +
        '<div class="field" style="flex:1"><label for="edCta">Призывов, не больше</label>' +
          '<input type="number" id="edCta" min="0" max="20" inputmode="numeric" placeholder="без лимита" value="' + esc(p.max_cta) + '"></div>' +
      '</div>' +
      '<div style="display:flex;gap:10px">' +
        '<div class="field" style="flex:1"><label for="edMin">Длина от</label>' +
          '<input type="number" id="edMin" min="0" max="4096" inputmode="numeric" placeholder="0" value="' + esc(p.min_chars) + '"></div>' +
        '<div class="field" style="flex:1"><label for="edMax">Длина до</label>' +
          '<input type="number" id="edMax" min="1" max="4096" inputmode="numeric" placeholder="4096" value="' + esc(maxChars) + '"></div>' +
      '</div>' +
      '<div class="field"><label for="edWords">Запрещённые слова</label>' +
        '<textarea id="edWords" rows="3" placeholder="через запятую или с новой строки">' + esc((p.forbidden_words || []).join(', ')) + '</textarea>' +
        '<div class="field-note">До 100 слов. Регистр не важен, ищется и внутри слов.</div></div>' +
      '<div class="field"><label for="edOpenings">Запрещённые начала поста</label>' +
        '<textarea id="edOpenings" rows="2" placeholder="например: друзья, всем привет">' + esc((p.banned_openings || []).join(', ')) + '</textarea>' +
        '<div class="field-note">Например: «всем привет».</div></div>' +
    '</div>' +
    '<div class="sec">Рубрики канала</div>' +
    '<div class="lst" style="padding:14px">' +
      '<div class="field"><label for="edPillars">Рубрика и её вес</label>' +
        '<textarea id="edPillars" rows="4" oninput="edPillarsPreview()" placeholder="Новости: 3&#10;Полезное: 2&#10;Реклама: 1">' +
          esc(pillars) +
        '</textarea>' +
        '<div class="field-note">По одной на строку: «Новости: 3». До 12 рубрик, вес 1–10.</div>' +
        '<div id="edPillarsPrev" style="font-size:var(--fs-sm);line-height:1.5;margin-top:6px">' +
          _edPillarsHtml(pillars) + '</div></div>' +
      '<div class="field-err" id="edErr" role="alert"></div>' +
      '<button class="btn btn-p" id="edSaveBtn" onclick="saveEditorialRules()" style="width:100%;min-height:44px">Сохранить правила</button>' +
    '</div>' +
    '<div class="sec">Проверка по правилам в форме</div>' +
    '<div class="lst" style="padding:14px">' +
      '<div class="field"><textarea id="edTry" rows="4" maxlength="4096" aria-label="Текст поста" placeholder="Текст поста"></textarea></div>' +
      '<button class="btn btn-s" id="edTryBtn" onclick="tryEditorialReview()" style="width:100%;min-height:44px">Проверить</button>' +
      '<div id="edTryOut" role="status" style="font-size:var(--fs-md);line-height:1.5"></div>' +
    '</div>';
}

// Доли рубрик в процентах — сразу при наборе, тем же разбором, что и сервер
// (channel_brain_store.validate_pillars): «Название: доля», доля 1…10,
// без доли — 1, двоеточие без числа — часть названия. «Новости: 3,
// Реклама: 1» читается как вес, а не процент, и без подсказки это неочевидно.
function _edPillarShares(text) {
  const items = [], errors = [], seen = {};
  String(text || '').split('\n').forEach(function (line) {
    if (!line.trim()) return;
    const i = line.lastIndexOf(':');
    let name = line, w = '';
    if (i > 0 && /^-?\d+$/.test(line.slice(i + 1).trim())) { name = line.slice(0, i); w = line.slice(i + 1).trim(); }
    name = name.split(/\s+/).filter(Boolean).join(' ');
    if (!name) return;
    if (seen[name.toLowerCase()]) { errors.push('«' + name + '» указана дважды'); return; }
    const weight = w === '' ? 1 : parseInt(w, 10);
    if (!(weight >= 1 && weight <= 10)) { errors.push('«' + name + '»: доля от 1 до 10'); return; }
    seen[name.toLowerCase()] = 1;
    items.push({name: name, weight: weight});
  });
  if (items.length > 12) errors.push('Рубрик не больше 12, сейчас ' + items.length);
  const sum = items.reduce(function (a, x) { return a + x.weight; }, 0);
  items.forEach(function (x) { x.pct = sum ? Math.round(x.weight * 100 / sum) : 0; });
  return {items: items, errors: errors};
}

function _edPillarsHtml(text) {
  const r = _edPillarShares(text);
  if (!r.items.length && !r.errors.length) return '';
  return (r.items.length ? '<div style="color:var(--hint)">Выйдет: ' +
      r.items.map(function (x) { return esc(x.name) + ' ' + x.pct + '%'; }).join(' · ') + '</div>' : '') +
    r.errors.map(function (e) { return '<div style="color:var(--red)">⚠️ ' + esc(e) + '</div>'; }).join('');
}

function edPillarsPreview() {
  const box = document.getElementById('edPillarsPrev');
  const ta = document.getElementById('edPillars');
  if (box && ta) box.innerHTML = _edPillarsHtml(ta.value);
}

// У канала: взять общие правила за основу (форма заполняется, сохраняет
// владелец) или снять свои правила и вернуться к общим.
function _edChannelActions(p) {
  if (!_edChannel) return '';
  return '<div id="edChannelAct" style="display:grid;gap:6px;margin:8px 16px">' +
    (p.configured ? 'Свои правила канала' : 'Канал наследует общие правила') +
    (p.configured
      ? '<button class="btn btn-s" onclick="edResetToGeneral()">↩️ Вернуться к общим правилам</button>'
      : '<button class="btn btn-s" onclick="edCopyGeneral()">📋 Взять общие правила за основу</button>') +
    '</div>';
}

async function edCopyGeneral() {
  const view = _edEpoch, edit = _edEdits;
  try {
    const d = await api('/api/miniapp/editorial/policy');
    if (!_edActive(view) || edit !== _edEdits) return;
    const g = d.policy || {};
    if (!g.configured) { toast('Общие правила ещё не заданы'); return; }
    // Форма — это правила канала; помечаем как «свои», чтобы кнопка
    // сменилась на возврат к общим только после сохранения.
    const text = document.getElementById('edTry').value;
    ++_edEdits;
    document.getElementById('s-editorial-body').innerHTML = _edRender({...g, configured: false});
    document.getElementById('edTry').value = text;
    toast('📋 Общие правила в форме — поправьте и сохраните');
  } catch (e) {
    if (_edActive(view)) toast('⚠️ ' + errRu(e));
  }
}

async function edResetToGeneral() {
  const view = _edEpoch, path = _edPath();
  if (!_edChannel || !await askConfirm('Снять правила этого канала и вернуть общие?') || !_edActive(view)) return;
  const btn = document.getElementById('edSaveBtn');
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  ++_edEdits;
  try {
    await api(path, {method: 'DELETE'});
    if (_edActive(view)) openEditorialRules(_edChannel, document.getElementById('edTry').value);
  } catch (e) {
    if (_edActive(view)) toast('⚠️ ' + errRu(e));
  } finally {
    btn.disabled = false;
  }
}

function _edWords(id) {
  return (document.getElementById(id).value || '')
    .split(/[,\n]/).map(function (s) { return s.trim(); }).filter(Boolean);
}

function _edPolicy() {
  const v = function (id) { const x = document.getElementById(id).value.trim(); return x === '' ? null : x; };
  return {
    dup_threshold: Number(document.getElementById('edDup').value) / 100,
    max_emoji: v('edEmoji'),
    max_cta: v('edCta'),
    min_chars: v('edMin'),
    max_chars: v('edMax'),
    forbidden_words: _edWords('edWords'),
    banned_openings: _edWords('edOpenings'),
  };
}

async function saveEditorialRules() {
  const view = _edEpoch;
  const errEl = document.getElementById('edErr');
  const btn = document.getElementById('edSaveBtn');
  if (!btn || btn.disabled) return;
  const edit = ++_edEdits;
  errEl.style.display = 'none';
  const payload = {..._edPolicy(), autonomy_mode: document.getElementById('edMode').value,
    pillars: document.getElementById('edPillars').value};
  btn.disabled = true; btn.textContent = '⏳ Сохраняю…';
  try {
    const d = await api(_edPath(), { method: 'PUT', body: JSON.stringify(payload) });
    if (!_edActive(view)) return;
    if (_edChannel && d.policy?.configured) {
      const box = document.getElementById('edChannelAct');
      if (box) box.outerHTML = _edChannelActions(d.policy);
    }
    tg.HapticFeedback?.notificationOccurred('success');
    toast(edit === _edEdits ? '✅ Правила сохранены' : '✅ Сохранено. Новые правки ещё не сохранены');
  } catch (e) {
    if (!_edActive(view)) return;
    errEl.textContent = errRu(e, 'Не удалось сохранить');
    errEl.style.display = 'block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally {
    btn.disabled = false; btn.textContent = 'Сохранить правила';
  }
}

// Совет редактора в виде HTML-блока ('' — замечаний нет).
function editorialAdviceHtml(r, preview) {
  if (!r || !r.needs_review || !(r.reasons || []).length) return '';
  return '<div style="padding:10px 12px;border-radius:10px;background:rgba(251,146,60,.10);line-height:1.5">' +
    '<b>✍️ Редактор советует проверить:</b><br>' +
    r.reasons.map(function (x) { return '• ' + esc(x); }).join('<br>') +
    (preview ? '' : '<br><span style="opacity:.7">Это подсказка — публиковать можно как есть.</span>') + '</div>';
}

async function tryEditorialReview() {
  const draft = document.getElementById('edTry');
  const out = document.getElementById('edTryOut');
  const text = draft.value.trim();
  if (!text) { draft.focus(); return; }
  const btn = document.getElementById('edTryBtn');
  const view = _edEpoch, edit = _edEdits;
  const current = () => _edActive(view) && edit === _edEdits;
  btn.disabled = true;
  out.textContent = 'Проверяю…';
  try {
    const r = await api(_edPath('/api/miniapp/editorial/review'), {
      method: 'POST', body: JSON.stringify({text, policy: _edPolicy()}),
    });
    if (current()) out.innerHTML = editorialAdviceHtml(r, true) || 'Замечаний нет';
  } catch (e) {
    if (current()) out.innerHTML = errHtml(errRu(e, 'Не удалось проверить'), 'tryEditorialReview()');
  } finally {
    btn.disabled = false;
  }
}

// Совет перед массовой публикацией. Fail-soft: сбой проверки не мешает
// публиковать и не пугает ложной тревогой — возвращаем null.
async function editorialReviewForConfirm(text) {
  try {
    return await api('/api/miniapp/editorial/review', {
      method: 'POST', body: JSON.stringify({ text: text }), timeoutMs: 8000,
    });
  } catch (e) {
    return null;
  }
}

// Рубрика в массовой публикации: список из правил редактора, подсказка
// «следующей лучше …» выбрана заранее. Нет рубрик — поля не видно.
async function loadMpPillars() {
  const wrap = document.getElementById('mpPillarWrap');
  const sel = document.getElementById('mpPillar');
  if (!wrap || !sel) return;
  wrap.style.display = 'none';
  sel.innerHTML = '';
  let d;
  try { d = await api('/api/miniapp/editorial/policy'); } catch (e) { return; }
  const list = ((d && d.policy && d.policy.pillars) || []).map(function (x) { return x.name; });
  if (!list.length) return;
  const next = d.next_pillar || '';
  sel.innerHTML = '<option value="">Без рубрики</option>' + list.map(function (n) {
    return '<option value="' + esc(n) + '"' + (n === next ? ' selected' : '') + '>' + esc(n) +
      (n === next ? ' — советует редактор' : '') + '</option>';
  }).join('');
  wrap.style.display = 'block';
}
