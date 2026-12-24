// ── Вкладка «Ядро» Конструктора сообществ ───────────────────────────────────
// Места первого состава, платный вход, статусы за вклад, метки и возврат.
// Сервер: services/mini_app_community_core.py (/api/miniapp/cb/community/*/core).
// Массовое (метки, исключения, приглашения) уходит операцией в очередь.
'use strict';

let _ccData = null;

function _ccName(p) { return p.name || (p.username ? '@' + p.username : 'id ' + p.tg_user_id); }
function _ccNum(id, label, value) {
  return `<label style="display:block;margin:6px 0">${esc(label)}<input id="cc-${id}" class="inp" type="number" min="0" inputmode="numeric" value="${Number(value)}"></label>`;
}
function _ccChk(id, label, on) {
  return `<label class="chk-row" style="display:block;padding:6px 0"><input type="checkbox" id="cc-${id}"${on ? ' checked' : ''}> ${esc(label)}</label>`;
}

async function cbPaneCore() {
  const cid = Number(CB.com.id);
  try {
    const d = await api(_cbPath('/core'));
    if (CB.tab !== 'core' || Number(CB.com.id) !== cid) return;
    _ccData = d;
  } catch (e) { _cbPane(_cbErr(e)); return; }
  _ccRender();
}

function _ccRender() {
  const d = _ccData, s = d.settings, st = d.stats;
  const pct = s.founder_limit ? Math.min(100, Math.round(st.seats * 100 / s.founder_limit)) : 0;
  let h = _cbCard('<div style="font-weight:600">Первый состав</div>' +
    (s.enabled
      ? `<div style="font-size:var(--fs-xl);font-weight:700;margin:6px 0">${st.seats} из ${Number(s.founder_limit)}</div>` +
        `<div style="height:8px;border-radius:4px;background:var(--bg);overflow:hidden"><div style="height:8px;width:${pct}%;background:var(--green)"></div></div>` +
        _cbHint(`Свободно ${st.free}` + (st.held ? `, ещё ${st.held} держим под открытыми счетами` : '') + '.') +
        (s.gate_link ? '<div style="margin-top:8px">Ссылка для входа</div>' +
          `<input class="inp" readonly aria-label="Ссылка для входа" value="${esc(s.gate_link)}">` +
          _cbBtn('Скопировать ссылку', 'ccCopyLink()') : '')
      : _cbHint('Одна кнопка, и группа начинает расти сама. Подойдёт и для чата на десять человек.') +
        ['Вы и те, кто уже в группе, получаете номер и метку рядом с именем',
         'В группе выходит объявление с кнопкой «Моя ссылка для друзей»',
         'Новые люди входят сами, а за приведённых друзей получают место',
         'Активным движок сам выдаёт статусы и показывает, кто привёл больше всех'].map((t, i) =>
          `<div style="margin:6px 0">${i + 1}. ${t}</div>`).join('') +
        _cbHint('Число мест подберём по размеру группы, ' + (s.join_stars ? `вход ${Number(s.join_stars)} ⭐` : 'вход бесплатный') + '. Условия меняются ниже в любой момент.')) +
    (s.enabled ? _cbBtn('Позвать людей', 'ccShare()') + _cbBtn('Выключить', 'ccToggle(false)', 'sec')
      : s.enabled_at ? _cbBtn('Включить снова', 'ccToggle(true)') : _cbBtn('Запустить', 'ccQuick()')));

  if (s.enabled) {
    h += _cbCard('<div style="font-weight:600">Сейчас</div>' +
      `<div style="margin:4px 0">Оплаченный доступ: ${st.paid}</div>` +
      `<div style="margin:4px 0">Получено: ${st.stars_total} ⭐, за 30 дней ${st.stars_month} ⭐</div>` +
      `<div style="margin:4px 0">Пришло по приглашениям: ${st.invited}, засчитано ${st.counted}</div>` +
      `<div style="margin:4px 0">Знакомств через связных: ${st.connects}, с пользой ${st.connects_useful}</div>` +
      `<div style="margin:4px 0">Вернулось бывших: ${st.returned} из ${st.returnees}</div>` +
      (st.unseated && st.free ? _cbBtn(`Закрепить места за теми, кто уже здесь (${st.unseated})`, 'ccLaunch()') : '') +
      _cbBtn('Обновить метки', UI.call('ccRun', 'tags'), 'sec') +
      (st.expired ? _cbBtn(`Исключить не продливших (${st.expired})`, UI.call('ccRun', 'remove'), 'sec') : ''));

    const wait = d.people.filter(p => p.state === 'proposed'), act = d.people.filter(p => p.state === 'active');
    const row = (p, btns) => '<div class="row"><div class="row-body">' +
      `<div class="row-title">${esc(_ccName(p))} · ${esc(p.status_label)}</div>` +
      `<div class="row-sub">Вклад ${Number(p.score)}${p.below ? ' · ниже порога' : ''}</div>` +
      p.evidence.map(w => `<div class="row-sub">${esc(w)}</div>`).join('') + `<div style="margin-top:6px">${btns}</div></div></div>`;
    h += `<div class="sec">Заслужили статус · ${wait.length}</div><div class="lst">` +
      (wait.map(p => row(p, UI.button('Выдать', 'ccDecide', p.tg_user_id, p.status, 'approve') + ' ' +
        UI.button('Не сейчас', 'ccDecide', p.tg_user_id, p.status, 'reject'))).join('') ||
        '<div class="empty">Пока никого. Вклад пересчитывается каждые 6 часов.</div>') + '</div>';
    if (act.length) h += `<div class="sec">Статусы действуют · ${act.length}</div><div class="lst">` +
      act.map(p => row(p, UI.button('Снять', 'ccDecide', p.tg_user_id, p.status, 'revoke'))).join('') + '</div>';
    if (d.leaders.length) h += '<div class="sec">Кто приводит людей</div><div class="lst">' + d.leaders.map(p =>
      `<div class="row"><div class="row-body"><div class="row-title">${esc(_ccName(p))}</div>` +
      `<div class="row-sub">засчитано ${Number(p.counted)}, пришло по ссылке ${Number(p.came)}</div></div></div>`).join('') + '</div>';
    if (d.seats.length) h += `<div class="sec">Последние места</div><div class="lst">` + d.seats.map(p =>
      `<div class="row"><div class="row-body"><div class="row-title">№${Number(p.seat_no)} ${esc(_ccName(p))}</div>` +
      `<div class="row-sub">${esc(p.source_label)}</div></div>${UI.button('Отозвать', 'ccDecide', p.tg_user_id, 'seat', 'revoke')}</div>`).join('') + '</div>';
    h += '<div class="sec">Вернуть бывших участников</div>' + _cbCard(
      _cbHint('Вставьте список: @имя, ссылка или id. Каждый войдёт по ссылке бесплатно и займёт место первого состава. ' +
              'id надёжнее имени: имя человек может сменить, и его займёт другой.') +
      '<textarea id="cc-ret" class="inp" rows="4" aria-label="Список бывших участников"></textarea>' + _cbBtn('Добавить в список', 'ccReturnees()') +
      (st.to_invite ? _cbBtn(`Написать им от бота (${st.to_invite})`, UI.call('ccRun', 'invite_back'), 'sec') : ''));
  }

  const bots = '<option value="">Не выбран</option>' + d.bots.map(b =>
    `<option value="${Number(b.bot_id)}"${Number(b.bot_id) === Number(s.bot_id) ? ' selected' : ''}>${esc(b.label)}</option>`).join('');
  h += (s.enabled ? '<details class="cb-advanced">' : `<details class="cb-advanced"${s.enabled_at ? ' open' : ''}>`) +
    '<summary style="padding:12px 16px;min-height:44px;cursor:pointer">Условия и платный вход</summary>' + _cbCard('<div style="font-weight:600">Вход и продление</div>' +
    _ccNum('founder_limit', 'Мест в первом составе', s.founder_limit) +
    _ccNum('join_stars', 'Вступление, ⭐ (0 — вход бесплатный)', s.join_stars) +
    _ccNum('renew_stars', 'Продление, ⭐ (0 — не продлевается)', s.renew_stars) +
    _ccNum('period_days', 'Срок доступа, дней', s.period_days) +
    _ccNum('grace_days', 'Отсрочка после срока, дней', s.grace_days) +
    `<label style="display:block;margin:6px 0">Бот, на который придут звёзды<select id="cc-bot_id" class="inp">${bots}</select></label>` +
    _cbHint('Первый состав платит один раз. Когда места закончатся, вступление даёт доступ на срок, дальше — продление. ' +
            'При сроке 30 дней Telegram продлевает сам.') +
    _ccChk('open_entry', 'При бесплатном входе принимать заявки сразу, без меня', s.open_entry) +
    _ccChk('status_covers_fee', 'Кто держит статус за вклад, не платит за продление', s.status_covers_fee) +
    _ccChk('return_former', 'Бывшие участники возвращаются бесплатно', s.return_former) +
    _ccChk('auto_remove', 'Исключать не продливших без моего решения', s.auto_remove) +
    _cbHint('Исключаются только те, у кого был оплаченный срок, и только после двух напоминаний и отсрочки. Первый прогон — не больше трёх человек.'));
  h += _cbCard('<div style="font-weight:600">Приглашения</div>' +
    _ccNum('invite_seat', 'Сколько друзей дают бесплатное место (0 — нельзя)', s.invite_seat) +
    _ccNum('invite_days', 'Дней доступа за каждого друга', s.invite_days) +
    _cbHint('Личную ссылку получает и тот, кто ещё не вошёл: вместо оплаты он приводит друзей. Друг засчитывается, ' +
            'когда оплатит вход или две недели участвует.') +
    _ccChk('milestones', 'Объявлять в группе, сколько мест осталось', s.milestones) +
    _ccChk('promote_engine', 'Кнопка новичкам «Сделать такое сообщество себе» с вашей партнёрской ссылкой', s.promote_engine));
  h += _cbCard('<div style="font-weight:600">Статусы и метки</div>' +
    [['label_founder', 'Первый состав'], ['label_core', 'Ядро: помогает и делится опытом'],
     ['label_node', 'Связной: знакомит людей'], ['label_mod', 'Модерация']].map(([k, l]) =>
      `<label style="display:block;margin:6px 0">${esc(l)}<input id="cc-${k}" class="inp" maxlength="16" value="${esc(s[k])}"></label>`).join('') +
    _cbHint('Метка видна рядом с именем в группе: до 16 знаков, без эмодзи.') +
    '<label style="display:block;margin:6px 0">Кто выдаёт статусы<select id="cc-autonomy" class="inp">' +
    `<option value="review"${s.autonomy === 'review' ? ' selected' : ''}>Движок предлагает, решаю я</option>` +
    `<option value="auto"${s.autonomy === 'auto' ? ' selected' : ''}>Движок выдаёт и снимает сам</option></select></label>` +
    _ccNum('core_min', 'Порог для «Ядра», очков', s.core_min) + _ccNum('node_min', 'Порог для «Связного», очков', s.node_min) +
    _cbBtn('Сохранить', 'ccSave()') + (s.enabled || s.enabled_at ? '' : _cbBtn('Запустить на этих условиях', 'ccToggle(true)', 'sec'))) +
    '</details>';
  _cbPane(h);
}

function _ccForm() {
  const out = {};
  ['founder_limit', 'join_stars', 'renew_stars', 'period_days', 'grace_days', 'core_min', 'node_min', 'invite_seat', 'invite_days',
   'bot_id', 'autonomy', 'label_founder', 'label_core', 'label_node', 'label_mod'].forEach(k => { out[k] = _cbVal('cc-' + k); });
  ['open_entry', 'status_covers_fee', 'return_former', 'auto_remove', 'milestones', 'promote_engine'].forEach(k => { out[k] = _cbChk('cc-' + k); });
  return out;
}

async function _ccPost(path, body, done) {
  try {
    const d = await api(_cbPath('/core' + path), {method: 'POST', body: JSON.stringify(body)});
    toast(typeof done === 'function' ? done(d) : done);
    return d;
  } catch (e) { toast('⚠️ ' + errRu(e)); return null; }
}

async function ccSave() {
  const d = await _ccPost('/settings', _ccForm(), '✅ Сохранено');
  if (d) { _ccData = d; _ccRender(); }
}
async function ccQuick() {
  if (!await askConfirm('Запустить? Бот включит вход по заявке, закрепит места за теми, кто уже в группе, и напишет в неё одно объявление.')) return;
  const d = await _ccPost('/settings', {enabled: true, quick: true}, '✅ Работает. Теперь позовите людей');
  if (d) { _ccData = d; _ccRender(); }
}
function ccShare() {
  const wa = window.Telegram && window.Telegram.WebApp;
  if (wa && typeof wa.openTelegramLink === 'function') wa.openTelegramLink(_ccData.share);
  else ccCopyLink();
}
async function ccToggle(on) {
  if (!await askConfirm(on
    ? 'Включить ядро? Бот создаст ссылку для входа по заявке, сам ответит на заявки, закрепит места за теми, кто уже в группе, и запретит участникам менять себе метки.' +
      (_cbChk('cc-auto_remove') ? ' Тех, кто не продлит оплату после двух напоминаний и отсрочки, исключит сам.' : '')
    : 'Выключить ядро? Места и статусы сохранятся, приём оплат и напоминания остановятся, подписки участников будут отменены.')) return;
  const d = await _ccPost('/settings', Object.assign(_ccForm(), {enabled: !!on}), on ? '✅ Ядро включено' : 'Ядро выключено');
  if (d) { _ccData = d; _ccRender(); }
}
async function ccLaunch() {
  if (!await askConfirm('Закрепить бессрочные места за участниками, которых бот видел в группе? Первыми — те, кто вступил раньше.')) return;
  if (await _ccPost('/launch', {}, d => `✅ Закреплено мест: ${d.seated}`)) cbPaneCore();
}
async function ccDecide(tg, what, decision) {
  if (decision === 'revoke' && !await askConfirm(what === 'seat' ? 'Отозвать место? Доступ перестанет быть бессрочным.' : 'Снять статус?')) return;
  if (await _ccPost('/member/' + Number(tg), {what, decision}, '✅ Готово')) cbPaneCore();
}
async function ccReturnees() {
  if (await _ccPost('/returnees', {text: _cbVal('cc-ret')}, d => `✅ Добавлено: ${d.added}`)) cbPaneCore();
}
async function ccRun(action) {
  const ask = {remove: 'Исключить тех, у кого вышли срок и отсрочка? Вернуться они смогут по ссылке, продлив доступ.',
    invite_back: 'Отправить каждому из списка одно личное сообщение с приглашением вернуться?'}[action];
  if (ask && !await askConfirm(ask)) return;
  await _ccPost('/run', {action}, '⏳ Запущено — ход в «Развёртывании»');
}
function ccCopyLink() { copyToClipboard(_ccData.settings.gate_link, '✅ Ссылка скопирована'); }
