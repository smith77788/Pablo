// «Прямые приглашения»: конкретный человек, который ждёт приглашения, и
// доказанный итог (services/direct_invite, /api/miniapp/direct_invites).
// Вторая вкладка модуля «Приглашения» (SCREEN_MODULES.invites).
//
// Экран не выводит статус сам: подпись, причина, решающие записи и доступные
// кнопки приходят с сервера. Правила экрана:
//   • ответ на прошлый запрос не рисуется поверх нового (номер запроса);
//   • если ответ на действие потерялся, экран не гадает, а перечитывает журнал;
//   • пока открыта форма с набранным текстом, автообновление её не трогает.
//
// Весь экран — одна функция-модуль. Первое открытие мини-аппа платит за каждое
// имя верхнего уровня (карта ленивых кусков), поэтому наверху только входы на
// экран, а кнопки зовут одну дверь: diDo('имя', …).
'use strict';

let DI_KIT = null;
function _diKit() {
  DI_KIT = DI_KIT || _diModule();
  return DI_KIT;
}
async function openDirectInvites() { return _diKit().diOpenList(); }
async function diNextPage() { return _diKit().diMore(); }
function diDo(name, ...args) { return _diKit()[name](...args); }

function _diModule() {
  const DI = {items: null, next: null, listSeq: 0, more: '', one: null, oneId: 0, oneSeq: 0, stale: '',
            poll: 0, pollStep: 0, busy: {}, repeat: null, channels: null, max: 20, form: null, formSeq: 0};

  const DI_TONE = {confirmed: 'good', already: 'good', present: 'good', refused: 'bad', conflict: 'bad',
                   unknown: 'warn', blocked: 'warn', not_applied: 'warn', left: 'warn'};
  const DI_ICON = {confirmed: '✅', already: '✅', present: '✅', refused: '⛔', conflict: '⚠️', unknown: '❔',
                   blocked: '✋', not_applied: '↩️', left: '🚪', planned: '✉️', withdrawn: '✖️'};
  const DI_URL = '/api/miniapp/direct_invites';

  function _diScreen(sid, title, tabs) {
    let el = document.getElementById(sid);
    if (el) return el;
    if (!document.getElementById('diCss')) {
      const css = document.createElement('link');
      css.id = 'diCss'; css.rel = 'stylesheet'; css.href = 'direct_invite.css';
      document.head.appendChild(css);
    }
    el = document.createElement('div');
    el.className = 'screen';
    el.id = sid;
    el.innerHTML = '<div class="hdr"><div class="back" onclick="back()" role="button" tabindex="0" aria-label="Назад">←</div>' +
      `<div class="hdr-title">${title}</div></div>` +
      (tabs ? '<div class="filter-chips mod-tabs" data-module="invites" data-tab="direct" role="tablist" aria-label="Вкладки модуля «Приглашения»"></div>' : '') +
      `<div class="sub-sb di-body" id="${sid}-body"></div>`;
    document.body.appendChild(el);
    if (tabs && typeof _renderModuleTabs === 'function') _renderModuleTabs(el);
    return el;
  }
  function _diPut(sid, html) {
    const el = document.getElementById(sid + '-body');
    if (el) el.innerHTML = html;
  }
  function _diShown(sid) { return !!document.getElementById(sid)?.classList.contains('show'); }
  function _diWhen(sec) {
    if (!sec) return '';
    return new Date(sec * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
  }
  // Сервер хранит @username без «@», а числовой id — как есть.
  function _diWho(person) { return (/^[a-z]/i.test(person) ? '@' : '') + person; }
  // Неполная запись не роняет экран: недостающее показывается пустым, а не ошибкой.
  function _diSafe(x) {
    return {...x, person: x.person || 'Без имени', channel: x.channel || {title: 'Чат не указан'},
      actions: x.actions || [], pivots: x.pivots || [], history: x.history || []};
  }
  function _diBtn(label, fn, args, primary, busy) {
    return `<button type="button" class="btn ${primary ? 'btn-p' : 'btn-s'} di-btn" onclick="${UI.call('diDo', fn, ...args)}"${busy ? ' disabled' : ''}>${esc(label)}</button>`;
  }
  function _diBadge(x) {
    const tone = x.running ? 'run' : (DI_TONE[x.status] || 'none');
    const label = x.running ? 'В работе' : x.label;
    return `<span class="di-badge is-${tone}"><span aria-hidden="true">${x.running ? '⏳' : (DI_ICON[x.status] || '•')}</span> ${esc(label)}</span>`;
  }
  function _diError(text, fn, args) {
    return `<div role="alert">${UI.alert({severity: 'high', title: 'Не удалось загрузить', detail: text,
      buttonHtml: _diBtn('Повторить', fn, args || [])})}</div>`;
  }

  // ── Список ────────────────────────────────────────────────────────────────
  async function diOpenList() {
    _diScreen('s-directinvite', '📨 Приглашения', true);
    push('s-directinvite');
    await diLoad();
  }

  async function diLoad() {
    const seq = ++DI.listSeq;
    if (!DI.items) _diPut('s-directinvite', UI.skeleton(4));
    try {
      const d = await api(DI_URL);
      if (seq !== DI.listSeq) return;
      DI.items = (d.items || []).map(x => _diSafe(x));
      DI.next = d.next || null;
      DI.more = '';
      _diListRender();
    } catch (e) {
      if (seq !== DI.listSeq) return;
      const text = errRu(e, 'Список приглашений не прочитался');
      if (!DI.items) _diPut('s-directinvite', _diError(text, 'diLoad'));
      else { DI.more = 'Показаны прежние данные. ' + text; _diListRender(); }
    }
  }

  async function diMore() {
    const seq = DI.listSeq;
    if (!DI.next) return diLoad();
    try {
      const d = await api(DI_URL + '?before=' + DI.next);
      if (seq !== DI.listSeq) return;
      const have = new Set(DI.items.map(x => x.id));
      DI.items = DI.items.concat((d.items || []).filter(x => !have.has(x.id)).map(x => _diSafe(x)));
      DI.next = d.next || null;
      DI.more = '';
    } catch (e) {
      if (seq !== DI.listSeq) return;
      DI.more = errRu(e, 'Следующая страница не загрузилась');
    }
    _diListRender();
  }

  function _diReady() {
    return (DI.items || []).filter(x => x.status === 'planned' && !x.running && x.actions.includes('send')).slice(0, DI.max);
  }

  function _diListRender() {
    const items = DI.items || [];
    const ready = _diReady();
    let h = _diBtn('Новое приглашение', 'diNew', [], true);
    if (DI.more) h += `<div role="alert">${UI.alert({severity: 'medium', title: 'Обновить не удалось', detail: DI.more, buttonHtml: _diBtn('Обновить', 'diLoad', [])})}</div>`;
    if (!items.length) {
      h += UI.empty('Здесь будут приглашения людям, которые их ждут. По каждому видно, чем оно закончилось и почему.');
      return _diPut('s-directinvite', h);
    }
    if (ready.length > 1) h += _diBtn('Отправить готовые: ' + ready.length, 'diSendReady', [], false, DI.busy.ready);
    h += '<ul class="di-list">' + items.map(x =>
      `<li><button type="button" class="di-card" onclick="${UI.call('diDo', 'diOpenOne', x.id)}">` +
      `<span class="di-card-top"><b>${esc(_diWho(x.person))}</b>${_diBadge(x)}</span>` +
      `<span class="di-sub">${esc(x.channel.title)}</span>` +
      `<span class="di-why">${esc(x.why)}</span></button></li>`).join('') + '</ul>';
    h += UI.more({shown: items.length, total: null, fn: 'diNextPage', maybeMore: !!DI.next});
    _diPut('s-directinvite', h);
  }

  async function diSendReady() {
    const ready = _diReady();
    if (!ready.length || DI.busy.ready) return;
    const names = ready.map(x => `${_diWho(x.person)} в «${x.channel.title}»`).join('\n');
    DI.busy.ready = true;
    _diListRender();
    try {
      if (!await askConfirm('Отправить приглашения?\n' + names)) return;
      await api('/api/miniapp/direct_invites/run', {method: 'POST', body: JSON.stringify({ids: ready.map(x => x.id), mode: 'send'})});
      toast('🚀 Поставлено в очередь: ' + ready.length);
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Ответ не пришёл. Сверяю с журналом'));
    } finally {
      DI.busy.ready = false;
      await diLoad();
    }
  }

  // ── Карточка ──────────────────────────────────────────────────────────────
  async function diOpenOne(id) {
    _diScreen('s-directinvite-one', 'Приглашение');
    if (DI.oneId !== id) { DI.one = null; DI.repeat = null; }
    DI.oneId = id;
    DI.stale = '';
    DI.pollStep = 0;
    _diOneRender();
    push('s-directinvite-one');
    await diOneLoad();
  }

  function _diApply(raw) {
    const invite = _diSafe(raw);
    DI.one = invite;
    DI.stale = '';
    const i = (DI.items || []).findIndex(x => x.id === invite.id);
    if (i >= 0) { DI.items[i] = invite; _diListRender(); }
  }

  async function diOneLoad() {
    const id = DI.oneId, seq = ++DI.oneSeq;
    clearTimeout(DI.poll);
    try {
      const d = await api(DI_URL + '/' + id);
      if (seq !== DI.oneSeq) return;
      _diApply(d.invite);
    } catch (e) {
      if (seq !== DI.oneSeq) return;
      DI.stale = errRu(e, 'Приглашение не прочиталось');
    }
    _diOneRender();
    _diPollNext();
  }

  // Пока операция идёт, карточка обновляется сама, всё реже; на скрытом экране — нет.
  function _diPollNext() {
    clearTimeout(DI.poll);
    if (!DI.one?.running || !_diShown('s-directinvite-one')) return;
    const wait = Math.min(3000 * Math.pow(1.4, DI.pollStep++), 30000);
    DI.poll = setTimeout(() => {
      if (!_diShown('s-directinvite-one')) return;
      if (document.hidden) return _diPollNext();
      diOneLoad();
    }, wait);
  }

  function _diFacts(x) {
    const c = x.consent || {};
    const basis = c.from === 'base' ? 'Из базы согласий: ' + c.source : 'С ваших слов';
    const rows = [
      ['Кого', _diWho(x.person)],
      ['Куда', x.channel.title + (x.channel.username ? ' (@' + String(x.channel.username).replace(/^@/, '') + ')' : '')],
      ['От чьего имени', x.account],
      ['Почему ждёт', basis + (c.note ? '. ' + c.note : '')],
      ['Участие проверено', x.as_of ? _diWhen(x.as_of) : 'Ещё не проверялось'],
    ];
    return '<dl class="di-facts">' + rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('') + '</dl>';
  }

  function _diOneRender() {
    const x = DI.one, sid = 's-directinvite-one';
    if (!x) return _diPut(sid, DI.stale ? _diError(DI.stale, 'diOneLoad') : UI.skeleton(3));
    const busy = !!DI.busy[x.id];
    const act = a => x.actions.includes(a);
    let h = '';
    if (DI.stale) h += `<div role="alert">${UI.alert({severity: 'medium', title: 'Показаны прежние данные', detail: DI.stale, buttonHtml: _diBtn('Обновить', 'diOneLoad', [])})}</div>`;
    if (!x.chain_ok) h += UI.alert({severity: 'high', title: 'Журнал изменён после записи', detail: 'Отпечатки записей не сходятся. Итогу ниже нельзя доверять.'});
    h += `<section class="di-result" aria-live="polite">${_diBadge(x)}<p class="di-why">${esc(x.why)}</p>` +
      (x.component_label ? `<p class="di-sub"><b>Где причина:</b> ${esc(x.component_label)}</p>` : '') +
      (x.missing ? `<p class="di-sub"><b>Чего не хватает:</b> ${esc(x.missing)}</p>` : '') +
      (x.step && !x.running ? `<p class="di-sub"><b>Что сделать:</b> ${esc(x.step)}</p>` : '') +
      (x.running ? '<p class="di-sub">Операция выполняется. Карточка обновится сама.</p>' : '') + '</section>';
    const primary = act('send') ? 'send' : act('check') ? 'check' : '';
    let b = '';
    if (act('send')) b += _diBtn('Отправить приглашение', 'diRun', ['send'], primary === 'send', busy);
    if (act('check')) b += _diBtn('Проверить', 'diRun', ['check'], primary === 'check', busy);
    if (act('repeat') && DI.repeat === null) b += _diBtn('Пригласить ещё раз', 'diRepeatOpen', [], false, busy);
    if (act('withdraw')) b += _diBtn('Отозвать', 'diWithdraw', [], false, busy);
    if (b) h += `<div class="di-actions">${b}</div>`;
    if (act('repeat') && DI.repeat !== null) {
      h += '<div class="di-form"><label for="diRepeatNote">Почему можно пригласить ещё раз</label>' +
        '<p class="di-sub" id="diRepeatHint">Прошлое приглашение могло сработать, а человек мог сам уйти. Повторяйте, только если он об этом просит.</p>' +
        `<textarea id="diRepeatNote" class="inp" rows="3" maxlength="300" aria-describedby="diRepeatHint" oninput="diDo('diRepeatText',this.value)">${esc(DI.repeat)}</textarea>` +
        `<div class="di-actions">${_diBtn('Разрешить повтор', 'diRepeatSave', [], true, busy)}${_diBtn('Отмена', 'diRepeatClose', [], false, busy)}</div></div>`;
    }
    h += _diFacts(x);
    h += `<h3 class="di-h">История</h3><p class="di-sub">${x.pivots.length ? 'Отмечены записи, без которых итог был бы другим.' : 'Записи только добавляются, изменить их нельзя.'}</p>` +
      '<ol class="di-history">' + x.history.map(e =>
        `<li class="${e.decisive ? 'is-key' : ''}"><time>${esc(_diWhen(e.at))}</time><span>${esc(e.text)}` +
        `${e.decisive ? ' <em>решающая запись</em>' : ''}</span></li>`).join('') + '</ol>' +
      `<p class="di-sub">Отпечаток приглашения: ${esc(x.digest)}. ${x.chain_ok ? 'Журнал цел.' : 'Журнал нарушен.'}</p>`;
    _diPut(sid, h);
  }

  // Любое действие. Потерянный ответ ничего не говорит о том, дошёл ли запрос,
  // поэтому после сбоя экран перечитывает журнал, а не объявляет неудачу.
  async function _diAct(path, body, done) {
    const id = DI.oneId;
    if (DI.busy[id]) return;
    DI.busy[id] = true;
    clearTimeout(DI.poll);
    _diOneRender();
    let ok = false;
    try {
      const d = await api(path, {method: 'POST', body: JSON.stringify(body)});
      ok = true;
      if (d.invite && DI.oneId === id) { DI.oneSeq++; _diApply(d.invite); }
      toast(done);
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Ответ не пришёл. Сверяю с журналом'));
    } finally {
      delete DI.busy[id];
    }
    if (DI.oneId === id) {
      if (ok) DI.repeat = null;
      DI.pollStep = 0;
      _diOneRender();
      await diOneLoad();
    }
    return ok;
  }

  async function diRun(mode) {
    const x = DI.one;
    if (!x || DI.busy[x.id]) return;
    if (mode === 'send' && !await askConfirm(`Пригласить ${_diWho(x.person)} в «${x.channel.title}» от имени «${x.account}»?`)) return;
    if (DI.oneId !== x.id) return;
    await _diAct('/api/miniapp/direct_invites/run', {ids: [x.id], mode}, mode === 'send' ? '🚀 Приглашение в очереди' : '🔎 Проверка в очереди');
  }
  async function diWithdraw() {
    const x = DI.one;
    if (!x || DI.busy[x.id]) return;
    if (!await askConfirm('Отозвать приглашение? Если запрос в Telegram уже ушёл, вернуть его нельзя.')) return;
    if (DI.oneId !== x.id) return;
    await _diAct(DI_URL + '/' + x.id + '/withdraw', {}, '✅ Отзыв записан');
  }
  function diRepeatOpen() { DI.repeat = ''; _diOneRender(); document.getElementById('diRepeatNote')?.focus(); }
  function diRepeatText(v) { DI.repeat = v; }
  function diRepeatClose() { DI.repeat = null; _diOneRender(); }
  async function diRepeatSave() {
    const note = (DI.repeat || '').trim();
    if (!note) { toast('❗ Напишите, почему можно пригласить ещё раз'); document.getElementById('diRepeatNote')?.focus(); return; }
    await _diAct(DI_URL + '/' + DI.oneId + '/repeat', {note}, '✅ Повтор разрешён. Теперь отправьте приглашение');
  }

  // ── Новое приглашение ─────────────────────────────────────────────────────
  function _diBlank() { return {person: '', consent_note: '', renewed: false, result: null}; }

  async function diNew() {
    _diScreen('s-directinvite-new', 'Новое приглашение');
    if (!DI.form) DI.form = {channel: 0, people: [_diBlank()], checked: false, error: ''};
    push('s-directinvite-new');
    _diFormRender();
    await diChannels();
  }

  async function diChannels() {
    const seq = ++DI.formSeq;
    if (!DI.form) return;
    DI.form.channelsError = '';
    try {
      const d = await api('/api/miniapp/direct_invites/channels');
      if (seq !== DI.formSeq) return;
      DI.channels = d.channels || [];
      DI.max = d.max_people || 20;
    } catch (e) {
      if (seq !== DI.formSeq || !DI.form) return;
      DI.form.channelsError = errRu(e, 'Список чатов не прочитался');
    }
    // Человек мог начать печатать, пока грузился список: форму целиком не трогаем.
    _diPutChannels();
  }

  function _diChannelsHtml() {
    const f = DI.form;
    if (f.channelsError && !DI.channels) return _diError(f.channelsError, 'diChannels');
    if (!DI.channels) return UI.skeleton(1);
    if (!DI.channels.length) return UI.empty('Нет чатов, к которым подключён ваш аккаунт. Добавьте канал или группу в разделе «Каналы».');
    const cur = DI.channels.find(c => c.id === f.channel);
    return '<label for="diChannel">Куда пригласить</label>' +
      `<select id="diChannel" class="inp" onchange="diDo('diChannelSet',this.value)"><option value="0">Выберите чат</option>` +
      DI.channels.map(c => `<option value="${Number(c.id)}"${c.id === f.channel ? ' selected' : ''}>${esc(c.title)}</option>`).join('') + '</select>' +
      `<p class="di-sub" id="diFrom">${cur ? 'Пригласит аккаунт «' + esc(cur.account) + '»' : ''}</p>`;
  }
  function _diPutChannels() {
    const el = document.getElementById('diChannels');
    if (el && DI.form) el.innerHTML = _diChannelsHtml();
  }
  function diChannelSet(v) {
    const f = DI.form;
    f.channel = Number(v) || 0;
    diTouched();
    if (f.base) { f.base = {q: f.base.q}; _diPutBase(); if (f.channel) diBaseLoad(); }
    _diPutChannels(); document.getElementById('diChannel')?.focus();
  }

  // ── Выбор из базы согласий ────────────────────────────────────────────────
  // Согласие уже записано: источник и дата приходят из базы, писать пояснение не нужно.
  function _diBaseHtml() {
    const f = DI.form;
    if (!f.base) return _diBtn('Выбрать из базы согласий', 'diBaseToggle', []);
    return '<section class="di-form"><h3 class="di-h">Кто ждёт приглашения</h3>' +
      (f.channel ? `<label for="diBaseQ">Имя или источник согласия</label><input id="diBaseQ" class="inp" type="search" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="64" value="${esc(f.base.q || '')}" oninput="diDo('diBaseFind',this.value)">` : '') +
      `<div id="diBaseList" aria-live="polite">${_diBaseListHtml()}</div>${_diBtn('Свернуть базу', 'diBaseToggle', [])}</section>`;
  }
  function _diBaseListHtml() {
    const f = DI.form, b = f.base;
    if (!f.channel) return '<p class="di-sub">Сначала выберите чат: в списке останутся те, кого туда ещё не приглашали.</p>';
    if (b.error && !b.items) return _diError(b.error, 'diBaseLoad');
    if (!b.items) return UI.skeleton(2);
    const n = b.counts, all = n.waiting + n.invited + n.refused + n.phone;
    const hidden = [n.invited && 'приглашение сюда уже есть: ' + n.invited, n.refused && 'просили не приглашать: ' + n.refused,
      n.phone && 'известен только телефон: ' + n.phone].filter(Boolean).join(', ');
    let h = '';
    if (!b.items.length) {
      h = UI.empty(!all ? 'База согласий пуста. Загрузите файл с согласиями на вкладке «Массовый инвайт» или впишите человека ниже.'
        : n.waiting ? 'По этому запросу никого не нашлось.' : 'В базе не осталось тех, кого можно пригласить в этот чат.');
    } else {
      const picked = new Set(f.people.map(p => p.person));
      h = '<ul class="di-list">' + b.items.map((x, i) => `<li><label class="chk-row di-check"><input type="checkbox"${picked.has(x.person) ? ' checked' : ''} onchange="diDo('diBasePick',${i},this)">` +
        `<span class="di-why"><b>${esc(_diWho(x.person))}</b><span class="di-sub">${esc(_diBasis(x))}</span></span></label></li>`).join('') + '</ul>';
      if (b.error) h += `<p class="di-problem is-bad" role="alert">${esc(b.error)}</p>`;
      if (b.next) h += _diBtn('Показать ещё', 'diBaseLoad', [1]);
    }
    return h + (hidden ? `<p class="di-sub">Не показаны: ${esc(hidden)}.</p>` : '');
  }
  function _diBasis(x) {
    return x.source + ', ' + new Date(x.at * 1000).toLocaleDateString('ru-RU', {day: 'numeric', month: 'short', year: 'numeric'}) + (x.old ? ', больше полугода назад' : '');
  }
  function _diPutBase(listOnly) {
    const el = document.getElementById(listOnly ? 'diBaseList' : 'diBase');
    if (el && DI.form) el.innerHTML = listOnly ? _diBaseListHtml() : _diBaseHtml();
  }
  function diBaseToggle() {
    const f = DI.form;
    f.base = f.base ? null : {q: ''};
    _diPutBase();
    if (f.base && f.channel) diBaseLoad();
  }
  function diBaseFind(q) {
    const b = DI.form?.base;
    if (!b) return;
    b.q = q;
    clearTimeout(b.timer);
    b.timer = setTimeout(() => { if (DI.form?.base === b) diBaseLoad(); }, 300);
  }
  async function diBaseLoad(more) {
    const f = DI.form, b = f?.base;
    if (!b || !f.channel) return;
    const seq = b.seq = (b.seq || 0) + 1;
    const after = more && b.next ? '&after=' + encodeURIComponent(b.next) : '';
    b.error = '';
    try {
      const d = await api('/api/miniapp/direct_invites/waiting?channel_id=' + f.channel + '&q=' + encodeURIComponent((b.q || '').trim()) + after);
      if (DI.form?.base !== b || seq !== b.seq) return;
      b.items = (after ? b.items : []).concat(d.items || []);
      b.next = d.next || null;
      b.counts = {waiting: 0, invited: 0, refused: 0, phone: 0, ...d.counts};
    } catch (e) {
      if (DI.form?.base !== b || seq !== b.seq) return;
      b.error = errRu(e, 'База согласий не прочиталась');
      if (!after) b.items = null;   // прежний список отвечал на другой запрос
    }
    _diPutBase(true);
  }
  function diBasePick(i, box) {
    const f = DI.form, x = f.base?.items?.[i];
    if (!x) return;
    const rest = f.people.filter(p => p.person !== x.person && (p.person.trim() || p.consent_note.trim()));
    if (box.checked && rest.length >= DI.max) { box.checked = false; toast(`❗ За один раз не больше ${DI.max} человек`); return; }
    if (box.checked) rest.push({..._diBlank(), person: x.person, basis: _diBasis(x)});
    f.people = rest.length ? rest : [_diBlank()];
    diTouched();
    _diPutPeople();
  }
  function _diPutPeople() {
    const el = document.getElementById('diPeople');
    if (el) el.innerHTML = DI.form.people.map(_diPersonHtml).join('');
  }

  // Правка после проверки отменяет её: сохранить можно только проверенное.
  function diTouched() {
    const f = DI.form;
    if (!f || !f.checked) return;
    f.checked = false;
    const el = document.getElementById('diFormActions');
    if (el) el.innerHTML = _diFormActions();
  }
  function diField(i, key, value) { const p = DI.form?.people[i]; if (p) { p[key] = value; p.result = null; diTouched(); } }
  function diAddPerson() {
    if (DI.form.people.length >= DI.max) { toast(`❗ За один раз не больше ${DI.max} человек`); return; }
    DI.form.people.push(_diBlank());
    DI.form.checked = false;
    _diFormRender();
    document.getElementById('diPerson' + (DI.form.people.length - 1))?.focus();
  }
  function diDropPerson(i) {
    DI.form.people.splice(i, 1);
    if (!DI.form.people.length) DI.form.people.push(_diBlank());
    DI.form.checked = false;
    _diFormRender();
    document.getElementById('diPerson' + Math.max(0, i - 1))?.focus();
  }

  function _diPersonHtml(p, i) {
    const r = p.result, n = DI.form.people.length;
    const bad = (r?.problems || []).some(x => x.level === 'error');
    let h = `<fieldset class="di-form"><legend>${n > 1 ? 'Человек ' + (i + 1) : 'Кого пригласить'}</legend>` +
      // Согласие могли убрать из базы, пока форма открыта: тогда нужны слова владельца.
      (p.basis && !(r?.problems || []).some(x => x.code === 'no_consent') ? `<p class="di-why" id="diPerson${i}" tabindex="-1"><b>${esc(_diWho(p.person))}</b></p><p class="di-sub">Из базы согласий: ${esc(p.basis)}</p>` :
      `<label for="diPerson${i}">@username или id</label>` +
      `<input id="diPerson${i}" class="inp" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="64" value="${esc(p.person)}"${bad ? ` aria-invalid="true" aria-describedby="diProblem${i}"` : ''} oninput="diDo('diField',${i},'person',this.value)">` +
      `<label for="diNote${i}">Почему человек ждёт приглашения</label>` +
      `<textarea id="diNote${i}" class="inp" rows="2" maxlength="300" placeholder="Например: попросил добавить в переписке 20 декабря" oninput="diDo('diField',${i},'consent_note',this.value)">${esc(p.consent_note)}</textarea>`);
    if (r) {
      h += `<div id="diProblem${i}">` + r.problems.map(x => `<p class="di-problem is-${x.level === 'error' ? 'bad' : 'warn'}"><b>${esc(x.text)}.</b> ${esc(x.fix)}</p>`).join('') +
        (r.ready ? `<p class="di-problem is-good">${r.consent?.from === 'base' ? 'Согласие есть в базе: ' + esc(r.consent.source) : 'Можно приглашать'}</p>` : '') +
        (r.open_id ? _diBtn('Открыть прошлое приглашение', 'diOpenOne', [Number(r.open_id)]) : '') + '</div>';
    }
    if (p.renewed || (r?.problems || []).some(x => x.code === 'prior_invite'))
      h += `<label class="chk-row di-check"><input type="checkbox" ${p.renewed ? 'checked' : ''} onchange="diDo('diField',${i},'renewed',this.checked)"> Человек сам просит пригласить снова</label>`;
    if (n > 1 || p.basis) h += _diBtn('Убрать', 'diDropPerson', [i]);
    return h + '</fieldset>';
  }

  function _diFormActions() {
    const f = DI.form;
    if (!f.checked) return _diBtn('Проверить', 'diCheck', [], true, DI.busy.form);
    return _diBtn('Сохранить и отправить', 'diSave', [1], true, DI.busy.form) + _diBtn('Только сохранить', 'diSave', [0], false, DI.busy.form);
  }
  function _diFormRender() {
    const f = DI.form;
    if (!f) return;
    _diPut('s-directinvite-new', `<div class="di-form" id="diChannels">${_diChannelsHtml()}</div>` +
      `<div id="diBase">${_diBaseHtml()}</div><div id="diPeople">${f.people.map(_diPersonHtml).join('')}</div>` + _diBtn('Добавить ещё человека', 'diAddPerson', []) +
      `<p class="di-problem is-bad" role="alert" id="diFormError">${esc(f.error)}</p>` +
      `<div class="di-actions" id="diFormActions">${_diFormActions()}</div>` +
      '<p class="di-sub">После сохранения приглашение нельзя изменить, только отозвать. Отправит его один выбранный аккаунт: другой его не подменит.</p>');
  }

  // Одна дверь для проверки и сохранения; форма, изменённая за время запроса, ответа не принимает.
  async function _diCompile(save) {
    const f = DI.form;
    if (!f || DI.busy.form) return null;
    const people = f.people.filter(p => p.person.trim());
    f.error = !f.channel ? 'Выберите чат' : !people.length ? 'Укажите, кого пригласить' : '';
    if (f.error) { _diFormRender(); return null; }
    f.people = people;
    const snapshot = () => JSON.stringify({channel_id: f.channel, save,
      people: f.people.map(p => ({person: p.person.trim(), consent_note: p.consent_note, renewed: p.renewed}))});
    const sent = snapshot();
    DI.busy.form = true;
    _diFormRender();
    try {
      const d = await api('/api/miniapp/direct_invites/compile', {method: 'POST', body: sent});
      if (DI.form !== f || snapshot() !== sent) {
        if (!save) toast('❗ Форма изменилась, проверьте ещё раз');
        return save ? d.items : null;
      }
      f.people.forEach(p => { p.result = null; });
      d.items.forEach(x => { f.people[x.row].result = x; });
      f.people = f.people.filter(p => p.result);   // повтор одного человека сервер складывает в первую строку
      f.checked = d.items.length > 0 && d.items.every(x => x.ready);
      return d.items;
    } catch (e) {
      f.error = errRu(e, 'Ответ не пришёл') + (save ? '. Проверьте список: приглашения могли сохраниться' : '');
      return null;
    } finally {
      DI.busy.form = false;
      if (DI.form === f) _diFormRender();
    }
  }
  async function diCheck() {
    await _diCompile(false);
    document.querySelector('#s-directinvite-new [aria-invalid="true"]')?.focus();
  }

  async function diSave(send) {
    const f = DI.form;
    if (!f?.checked || DI.busy.form) return;
    const title = (DI.channels || []).find(c => c.id === f.channel)?.title || '';
    if (send && !await askConfirm(`Пригласить в «${title}»?\n` + f.people.map(p => p.person.trim()).join('\n'))) return;
    const items = await _diCompile(true);
    if (!items) return;
    const ids = items.filter(x => x.id).map(x => x.id);
    if (ids.length < items.length) { if (ids.length) toast(`Сохранено ${ids.length} из ${items.length}. Остальные отмечены`); f.people = f.people.filter(p => !p.result?.id); _diFormRender(); }
    else DI.form = null;
    if (!ids.length) return;
    let note = '✅ Сохранено: ' + ids.length;
    if (send) {
      try {
        await api('/api/miniapp/direct_invites/run', {method: 'POST', body: JSON.stringify({ids, mode: 'send'})});
        note = '🚀 Поставлено в очередь: ' + ids.length;
      } catch (e) {
        note = '⚠️ Приглашения сохранены, но запуск не подтверждён. ' + errRu(e, 'Проверьте список');
      }
    }
    toast(note);
    DI.items = null;
    if (DI.form === null && _diShown('s-directinvite-new')) {
      back();
      if (ids.length === 1) { diLoad(); return diOpenOne(ids[0]); }
    }
    await diLoad();
  }

  return {diOpenList, diLoad, diMore, diSendReady, diOpenOne, diOneLoad, diRun, diWithdraw, diRepeatOpen, diRepeatText, diRepeatClose, diRepeatSave, diNew, diChannels, diChannelSet, diBaseToggle, diBaseFind, diBaseLoad, diBasePick, diTouched, diField, diAddPerson, diDropPerson, diCheck, diSave};
}
