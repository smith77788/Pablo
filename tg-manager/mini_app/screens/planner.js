// «Запланировано» — всё, что продукт сделает сам по времени, на одном экране.
//
// Раньше отложенные рассылки бота жили в карточке каждого бота отдельно,
// отложенные публикации — в общей очереди операций вперемешку с историей, а
// повторяемые круги автопостинга вообще нигде не были видны как расписание.
// Перенести время было нельзя — только отменить и завести заново.
//
// Здесь: сводка «что впереди» по дням, перенос времени, смена текста и
// повтора, снятие повтора, отмена и итог последних запусков. Сервер —
// services/mini_app_planner.py; запускают по-прежнему scheduler.py и op_worker.

let _PL_DATA, _PL_VIEW, _PL_TOKEN, _PL_READ = 0;
// Сколько прошедших запусков просим у сервера. Экран рос из «тридцати
// последних», и тридцать из ста выглядели ровно как сто из ста.
let _PL_LIMIT = 0;
let _PL_FORM = null;

function _plRepeatList(bot = false) {
  // Списки раскрываются только при входе в редактор.
  return bot ? [[0,'Один раз','none'],[1440,'Ежедневно','daily'],[10080,'Еженедельно','weekly']]
    : [[0,'Один раз'],[60,'Каждый час'],[180,'Каждые 3 часа'],[360,'Каждые 6 часов'],
       [720,'Каждые 12 часов'],[1440,'Ежедневно'],[10080,'Еженедельно']];
}

function plRepeatLabel(min) {
  const m = Number(min) || 0;
  if (m <= 0) return '';
  if (m === 1440) return 'ежедневно';
  if (m === 10080) return 'еженедельно';
  if (m % 1440 === 0) return 'каждые ' + (m / 1440) + ' дн.';
  if (m === 60) return 'каждый час';
  if (m % 60 === 0) return 'каждые ' + (m / 60) + ' ч';
  return 'каждые ' + m + ' мин';
}

function _plScreen() {
  let el = document.getElementById('s-planner');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'screen';
  el.id = 's-planner';
  el.innerHTML =
    '<div class="hdr">' +
      '<div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>' +
      '<div class="hdr-title">🗓 Запланировано</div>' +
      '<div class="hdr-meta"><button class="btn btn-p" style="padding:7px 14px;font-size:var(--fs-md)" onclick="plNew()">+ Запланировать</button></div>' +
    '</div>' +
    '<div class="sb"><button class="btn btn-s" style="margin:8px 12px" id="plFindToggle" aria-expanded="false" onclick="plFindContent()">Поиск публикаций</button><div id="plBody" style="padding:6px 0">' +
      '<div class="spin-wrap"><div class="spin"></div></div>' +
    '</div></div>';
  document.body.appendChild(el);
  return el;
}

async function openPlanner() {
  _plScreen();
  push('s-planner');
  if (_PL_TOKEN !== TK) {
    plClose();
    _PL_DATA = _PL_VIEW = null; _PL_TOKEN = TK; _PL_LIMIT = _PL_PICK_LIMIT = 0;
  }
  const finder = document.getElementById('plFinder');
  if (finder && _plSearchToken !== TK) {
    finder.remove();
    document.getElementById('plBody').hidden = false;
    _plFindLabel(false);
    _plSearchSeq++;
  } else if (finder && !finder.hidden) plFindPage();
  await plLoad();
}

async function plLoad() {
  const body = document.querySelector('#s-planner.show #plBody');
  if (!body) return;
  const seq = ++_PL_READ, token = TK;
  const live = () => seq === _PL_READ && token === TK && body.closest('.screen.show');
  if (!_PL_DATA) body.innerHTML = '<p role="status">Загрузка…</p>';
  try {
    const [data,{mountPlannerAgenda}] = await Promise.all([
      api('/api/miniapp/planner?limit=' + (_PL_LIMIT || 30)), import(new URL('planner_agenda.js', document.baseURI))
    ]);
    if (!live()) return;
    _PL_DATA = data;
    _PL_VIEW ||= {};
    mountPlannerAgenda(body, data, _PL_VIEW, {
      esc:x=>esc(x), num:x=>num(x), stb:x=>stb(x), plRepeatLabel:x=>plRepeatLabel(x),
      title:x=>_plTitle(x), more:()=>plHistMore(),
      edit:(k,id)=>plEdit(k,id), cancel:(k,id)=>plCancel(k,id),
      stop:(_,id)=>plStopRepeat(id), detail:(_,id)=>openOpDetail(id),
    });
  } catch (e) {
    if (!live()) return;
    _PL_DATA = null;
    body.innerHTML = errHtml(errRu(e, 'Не удалось загрузить запланированное'), retryCall('plLoad'));
  }
}

function _plTitle(it) {
  return it.title || opRu(it.op_type);
}

// «Загрузить ещё» для истории: сервер отдаёт её одним куском (две выборки
// сливаются и сортируются по времени), поэтому просим больший потолок, а не
// следующее окно по OFFSET — иначе строки на стыке повторялись бы.
async function plHistMore() {
  _PL_LIMIT = (_PL_LIMIT || 30) + 30;
  await plLoad();
}

function _plFind(k, id) {
  const all = ((_PL_DATA && _PL_DATA.upcoming) || []);
  return all.find(it => String(it.id) === String(id) && (k === 'b' ? it.kind === 'broadcast' : it.kind === 'operation'));
}

// ── Форма: изменить / создать ────────────────────────────────────────────────

function _plModal() {
  let el = document.getElementById('plMbg');
  if (el) return el;
  el = document.createElement('div');
  el.className = 'mbg';
  el.id = 'plMbg';
  el.onclick = (e) => { if (e.target === el) plClose(); };
  el.innerHTML = '<div class="modal"><div class="modal-x" onclick="plClose()" role="button" tabindex="0" aria-label="Закрыть">✕</div><div id="plModalBody"></div></div>';
  document.body.appendChild(el);
  return el;
}
function plClose() { const el = document.getElementById('plMbg'); if (el) el.classList.remove('show'); _PL_FORM = null; }
function _plShow(html) {
  const el = _plModal();
  document.getElementById('plModalBody').innerHTML = html;
  el.classList.add('show');
  try { tg.HapticFeedback?.impactOccurred('medium'); } catch (_) {}
}

function _plRepeatSelect(opts, cur) {
  return '<select id="plRepeat">' + opts.map(o =>
    `<option value="${Number(o[0])}"${Number(o[0]) === Number(cur) ? ' selected' : ''}>${esc(o[1])}</option>`).join('') + '</select>';
}

function _plForm({title, sub, text, when, repeat, repeatOpts, btn}) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return `<div class="modal-title">${esc(title)}</div>
    ${sub ? `<div style="font-size:var(--fs-md);color:var(--hint);margin:-4px 0 10px">${esc(sub)}</div>` : ''}
    ${text !== undefined ? `<div class="field"><label>Текст сообщения</label><textarea id="plText" rows="5" maxlength="4096">${esc(text)}</textarea></div>` : ''}
    <div class="field"><label for="plWhen">Дата и время (${esc(zone || 'по вашим часам')})</label><input type="datetime-local" id="plWhen" value="${esc(when)}" oninput="plWhenChanged()">
      <div class="preset-row" style="margin-top:6px">
        <span class="chip" role="button" tabindex="0" onclick="plQuickWhen('h1')">Через час</span>
        <span class="chip" role="button" tabindex="0" onclick="plQuickWhen('eve')">Ближайшие 19:00</span>
        <span class="chip" role="button" tabindex="0" onclick="plQuickWhen('tom')">Завтра 10:00</span>
        <span class="chip" role="button" tabindex="0" onclick="plQuickWhen('week')">Через неделю в 10:00</span>
      </div></div>
    <div class="field"><label>Повтор</label>${_plRepeatSelect(repeatOpts, repeat)}
      <div class="field-note">Повтор добавляет следующий запуск.</div></div>
    <div class="field-err" id="plErr"></div>
    <button class="btn btn-p" data-main id="plBtn" onclick="plSave()" style="width:100%">${esc(btn)}</button>`;
}

// Быстрые пресеты времени: datetime-local на телефоне набирать муторно, а
// рассылки чаще всего ставят «через час», «на вечер», «на завтра утром» или
// «через неделю». Заполняют то же поле #plWhen локальным временем устройства.
function plQuickWhen(kind) {
  let d = new Date();
  if (kind === 'h1') { d = new Date(Math.ceil((d.getTime() + 3600000) / 60000) * 60000); }
  else if (kind === 'eve') { d.setHours(19, 0, 0, 0); if (d <= new Date()) d.setDate(d.getDate() + 1); }
  else if (kind === 'tom') { d.setDate(d.getDate() + 1); d.setHours(10, 0, 0, 0); }
  else if (kind === 'week') { d.setDate(d.getDate() + 7); d.setHours(10, 0, 0, 0); }
  else return;
  const el = document.getElementById('plWhen');
  if (el) {
    el.value = toLocalInput(d);
    if (_PL_FORM) _PL_FORM.instant = d;
  }
}

function plWhenChanged() {
  if (_PL_FORM) _PL_FORM.instant = null;
}

function _plParseWhen(value, known) {
  const d = new Date(value);
  if (isNaN(d.getTime())) return {error:'Выберите дату и время'};
  if (known && toLocalInput(known) === value) return {date:known};
  // Date chooses the earlier instant for a repeated wall time and advances
  // across a gap silently. Do neither for a manually entered schedule.
  if (toLocalInput(d) !== value) return {error:'Этого времени нет из-за перевода часов. Выберите другое.'};
  const offset = d.getTimezoneOffset();
  const nextOffset = new Date(d.getTime() + 86400000).getTimezoneOffset();
  if (nextOffset > offset && toLocalInput(new Date(d.getTime() + (nextOffset - offset) * 60000)) === value) {
    return {error:'Это время наступает дважды из-за перевода часов. Выберите другое.'};
  }
  return {date:d};
}

function _plDefaultWhen() {
  const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(10, 0, 0, 0);
  return toLocalInput(d);
}

function plEdit(k, id) {
  const it = _plFind(k, id);
  if (!it) { toast('⚠️ Пункт уже не в расписании — обновите экран'); return; }
  const original = it.when ? new Date(it.when) : null;
  const instant = original && Number.isFinite(original.getTime()) ? original : null;
  _PL_FORM = {mode: k === 'b' ? 'edit-b' : 'edit-o', id, revision: it.edit_revision, instant, token: TK};
  _plShow(_plForm({
    title: '✏️ Изменить запуск', sub: _plTitle(it),
    text: k === 'b' ? (it.text || '') : undefined,
    when: instant ? toLocalInput(instant) : _plDefaultWhen(),
    repeat: it.repeat_min, repeatOpts: _plRepeatOpts(it.repeat_min), btn: '💾 Сохранить',
  }));
}

// Нестандартный период (заведённый в другом месте) не теряется при правке.
function _plRepeatOpts(cur) {
  const m = Number(cur) || 0;
  const opts = _plRepeatList();
  if (!opts.some(o => o[0] === m)) opts.push([m, plRepeatLabel(m)]);
  return opts;
}

function plNew() {
  _PL_FORM = null;
  _plShow(`<div class="modal-title">🗓 Что запланировать?</div>
    <div class="lst">
      <div class="li" role="button" tabindex="0" onclick="plPickBot()"><div class="ava ava-orange">📨</div><div class="li-body"><div class="li-name">Рассылка подписчикам бота</div><div class="li-sub">Текст, время и повтор</div></div><span class="chev">›</span></div>
      <div class="li" role="button" tabindex="0" onclick="plClose();openMassPub()"><div class="ava ava-orange">📡</div><div class="li-body"><div class="li-name">Публикация в каналы</div><div class="li-sub">Время запуска и повтор — внизу формы публикации</div></div><span class="chev">›</span></div>
      <div class="li" role="button" tabindex="0" onclick="plPickOp()"><div class="ava ava-orange">🔁</div><div class="li-body"><div class="li-name">Повторить операцию по расписанию</div><div class="li-sub">Прошедшую публикацию, рассылку или проверку флота</div></div><span class="chev">›</span></div>
    </div>`);
}

function _plOpenPicker(title) {
  _PL_FORM = null;
  _plShow('<div class="modal-title">' + title + '</div><div id="plPick"><div class="spin-wrap"><div class="spin"></div></div></div>');
  const box = document.getElementById('plPick'), token = TK;
  return () => token === TK && box.isConnected && box.closest('.mbg.show')
    && document.getElementById('s-planner')?.classList.contains('show') ? box : null;
}

async function plPickBot() {
  const activeBox = _plOpenPicker('📨 Выберите бота');
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = (d.bots || []).filter(b => b.is_active);
    const box = activeBox();
    if (!box) return;
    box.innerHTML = bots.length ? '<div class="lst">' + bots.map(b =>
      `<div class="li" role="button" tabindex="0" onclick="plNewBroadcast(${Number(b.bot_id)})"><div class="ava ava-orange">🤖</div><div class="li-body"><div class="li-name">@${esc(b.username || b.first_name || b.bot_id)}</div><div class="li-sub">${esc(num(b.subscriber_count || 0))} подп.</div></div><span class="chev">›</span></div>`
    ).join('') + '</div>' : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">Нет активных ботов — добавьте бота во вкладке «Боты».</div>';
  } catch (e) {
    const box = activeBox();
    if (box) box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить ботов'), retryCall('plPickBot'));
  }
}

function plNewBroadcast(botId) {
  _PL_FORM = {mode: 'new-b', id: botId, token: TK};
  _plShow(_plForm({
    title: '📨 Рассылка по расписанию', text: '', when: _plDefaultWhen(),
    repeat: 0, repeatOpts: _plRepeatList(true), btn: '⏰ Запланировать',
  }));
}

let _PL_PICK_LIMIT = 0;
async function plPickMore() {
  _PL_PICK_LIMIT = (_PL_PICK_LIMIT || 30) + 30;
  await plPickOp();
}

async function plPickOp() {
  const activeBox = _plOpenPicker('🔁 Какую операцию повторять?');
  try {
    const d = await api('/api/miniapp/planner/candidates?limit=' + (_PL_PICK_LIMIT || 30));
    const items = d.items || [];
    const pg = d.page || null;
    const box = activeBox();
    if (!box) return;
    box.innerHTML = items.length ? '<div class="lst">' + items.map(o =>
      `<div class="li" role="button" tabindex="0" onclick="plNewOp(${Number(o.id)})"><div class="ava ava-orange">⚙️</div><div class="li-body"><div class="li-name">${esc(o.title || opRu(o.op_type))}</div><div class="li-sub">${esc((o.text || '').substring(0, 70) || opRu(o.op_type))}${o.finished_at ? ' · ' + esc(ago(o.finished_at)) : ''}</div></div><span class="chev">›</span></div>`
    ).join('') + '</div>' + UI.more({shown: items.length, total: pg ? pg.total : null,
        maybeMore: !!(pg && pg.has_more), fn: 'plPickMore()',
        allLabel: 'Показано всё, что можно повторять'})
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">Пока нечего повторять: здесь появятся завершённые публикации, рассылки и проверки флота.</div>';
  } catch (e) {
    const box = activeBox();
    if (box) box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить операции'), retryCall('plPickOp'));
  }
}

function plNewOp(opId) {
  _PL_FORM = {mode: 'new-o', id: opId, token: TK};
  _plShow(_plForm({
    title: '🔁 Повторить по расписанию', sub: 'Та же работа, те же цели — в выбранное время',
    when: _plDefaultWhen(), repeat: 1440, repeatOpts: _plRepeatList(), btn: '⏰ Запланировать',
  }));
}

async function plSave() {
  const f = _PL_FORM;
  if (!f || f.saving) return;
  const errEl = document.getElementById('plErr');
  const fail = (m) => { errEl.textContent = m; errEl.style.display = 'block'; };
  if (f.token !== TK) return fail('Сессия изменилась. Откройте форму заново.');
  errEl.style.display = 'none';
  const whenVal = document.getElementById('plWhen').value;
  const {date:dt, error} = _plParseWhen(whenVal, f.instant);
  if (error) return fail(error);
  if (dt <= new Date()) return fail('Время должно быть в будущем');
  const repeat = Number(document.getElementById('plRepeat').value) || 0;
  const textEl = document.getElementById('plText');
  const text = textEl?.value.trim();
  if (textEl && !text) return fail('Введите текст');
  const btn = document.getElementById('plBtn');
  const label = btn.textContent;
  f.saving = true;
  btn.disabled = true; btn.textContent = '⏳ Сохранение…';
  try {
    const editing=f.mode.startsWith('edit-'), run_at=dt.toISOString();
    let path, headers, payload={run_at,repeat_min:repeat,text};
    if (editing) {
      if (!f.revision) return fail('Обновите календарь.');
      headers={'If-Match':f.revision};
      path=(f.mode==='edit-b'?'/api/miniapp/planner/broadcast/':'/api/miniapp/planner/operation/')+f.id;
    } else if (f.mode === 'new-b') {
      const kind=_plRepeatList(true).find(o=>o[0]===repeat)?.[2]||'none';
      path='/api/miniapp/bot/'+f.id+'/schedule';
      payload={text,execute_at:run_at,repeat:kind};
    } else {
      path='/api/miniapp/planner/operation/'+f.id+'/schedule';
    }
    await api(path,{method:'POST',headers,body:JSON.stringify(payload)});
    if (f.token !== TK) return;
    if (_PL_FORM===f) plClose();
    toast(editing?'✅ Сохранено':'✅ Запланировано');
    await plLoad();
  } catch (e) {
    if (_PL_FORM === f && f.token === TK) fail(errRu(e, 'Не удалось сохранить'));
  } finally {
    f.saving = false;
    btn.disabled = false; btn.textContent = label;
  }
}

async function plCancel(k, id) {
  const it = _plFind(k, id);
  const chain = it && it.repeat_min > 0 ? ' Это повторяемое действие — отмена снимает и все следующие запуски.' : '';
  if (!await askConfirm('Отменить запланированный запуск?' + chain + ' Вернуть его нельзя — только запланировать заново.')) return;
  try {
    if (k === 'b') await api('/api/miniapp/schedule/' + id + '/cancel', {method: 'POST'});
    else await api('/api/miniapp/operation/' + id + '/cancel', {method: 'POST'});
    toast('Отменено');
    await plLoad();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось отменить')); }
}

async function plStopRepeat(id) {
  if (!await askConfirm('Снять повтор? Ближайший запуск пройдёт как запланирован, следующие ставиться не будут.')) return;
  try {
    await api('/api/miniapp/planner/operation/' + id + '/stop_repeat', {method: 'POST'});
    toast('Повтор снят');
    await plLoad();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось снять повтор')); }
}

// This path reads owned channel publication records only, without scheduling anything.
let _plSearchSeq = 0, _plSearchTimer, _plSearchToken;
function _plFindLabel(open) {
  const toggle = document.getElementById('plFindToggle');
  toggle.textContent = open ? 'К календарю' : 'Поиск публикаций';
  toggle.setAttribute('aria-expanded',open);
}
function plFindContent() {
  let pane = document.getElementById('plFinder');
  if (!pane) {
    pane = document.createElement('section');
    pane.id = 'plFinder';
    pane.hidden = true;
    pane.style.padding = '8px 12px';
    pane.innerHTML = `<label>Найти публикацию<input class="inp" type="search" maxlength="120"
      placeholder="Текст, название или #ID" oninput="plFindType()" aria-label="Поиск публикаций"></label>
      <label>Период<select class="inp" id="plFindScope" onchange="plFindPage()">
      <option value="upcoming">В планах и в работе</option><option value="history">История за 14 дней</option>
      </select></label><p class="field-note" role="status"></p><div id="plFound"></div>`;
    document.getElementById('plBody').before(pane);
  }
  _plSearchToken = TK;
  pane.hidden = !pane.hidden;
  document.getElementById('plBody').hidden = !pane.hidden;
  _plFindLabel(!pane.hidden);
  _plSearchSeq++;
  if (!pane.hidden) { pane.querySelector('input').focus(); plFindPage(); }
}
function plFindType() {
  clearTimeout(_plSearchTimer);
  _plSearchSeq++;
  document.getElementById('plFound').replaceChildren();
  _plSearchTimer = setTimeout(()=>plFindPage(),250);
}
async function plFindPage(offset=0) {
  const pane = document.getElementById('plFinder'), list = document.getElementById('plFound');
  const screen = document.getElementById('s-planner');
  if (!pane || pane.hidden || !screen?.classList.contains('show')) return;
  const q = pane.querySelector('input').value.trim(), scope = document.getElementById('plFindScope').value;
  const note = pane.querySelector('[role=status]'), seq = ++_plSearchSeq, token = TK;
  list.replaceChildren();
  if (q.length < 2) {note.textContent = 'Введите хотя бы 2 символа';return;}
  const live = ()=>seq === _plSearchSeq && token === TK && !pane.hidden && screen.classList.contains('show');
  note.textContent = 'Ищу по всему периоду…';
  try {
    const d = await api('/api/miniapp/planner?'+new URLSearchParams({content_q:q,scope:scope,offset:offset}));
    if (!live()) return;
    if (offset && !d.items.length) {plFindPage(0);return;}
    note.textContent = d.page.total ? `${offset+1}–${offset+d.items.length} из ${d.page.total}` : 'Публикаций не найдено';
    list.innerHTML = d.items.map(r=>`<div class="li"><div class="li-body"><div class="li-name">${esc(r.title)}</div>
      <div class="li-sub">${esc(r.text)}</div><div class="li-sub">${esc(r.when ? dt(r.when) : 'Без даты')}
      · ${esc(stb(r.status)[1])}</div></div>
      ${/^[1-9][0-9]*$/.test(r.id)?`<button class="btn btn-s" onclick="openOpDetail(this.dataset.id)" data-id="${r.id}">Открыть</button>`:''}</div>`).join('')
      + (offset ? `<button class="btn btn-s" onclick="plFindPage(${offset-30})">Назад по списку</button> ` : '')
      + (d.page.has_more ? `<button class="btn btn-s" onclick="plFindPage(${offset+30})">Дальше</button>` : '');
  } catch (e) {
    if (!live()) return;
    note.textContent = errRu(e,'Поиск публикаций недоступен');
    const retry = document.createElement('button');
    retry.className = 'btn btn-s';
    retry.textContent = 'Повторить';
    retry.onclick = ()=>plFindPage(offset);
    list.append(retry);
  }
}
