// Карточка бота и её подэкраны: включение/выключение, воронки, боты аккаунта,
// рассылка для бота, профиль и аватар, подписчики, заметка, команды,
// статистика и SEO-подсказки.
//
// Вынесено из index.html без изменения поведения. Список и фильтры —
// в bots_list.js, фабрика — в bot_factory.js, сетка — в bot_mesh.js.
//
// Обычный классический скрипт: глобальная область общая с index.html, грузится
// ПОСЛЕ основного блока, поэтому объявления глобальных переменных экрана
// остаются в index.html.

let _botCardSequence = 0, _botCardProofWatch;
function retireBotDetailProof(scope) {
  if (!CUR_BOT?.scope || CUR_BOT.scope === scope) return;
  _botCardProofWatch?.abort();
  _botCardProofWatch = null;
  ++_botCardSequence;
  CUR_BOT = null;
  prepareResourceCardMenu('bd-resource-menu', 'bot', '');
  txt('bd-name', 'Бот');
  txt('bd-body', errHtml('Сеанс изменился. Откройте карточку заново из списка.', null));
}
const _botScreenReads = new Map();
function _botStartRead(screen, botId) {
  const read = {botId, token: TK};
  _botScreenReads.set(screen, read);
  return read;
}
function _botOwnsRead(screen, read) {
  return !!read && _botScreenReads.get(screen) === read && read.token === TK;
}
function _botShowsRead(screen, read) {
  return _botOwnsRead(screen, read) && document.getElementById(screen)?.classList.contains('show');
}
async function openBot(botId) {
  const session = _editorAuth(), seq = ++_botCardSequence;
  const verifiedProof = !!session.proof && !!session.token && session.proof === _deviceProof;
  _botCardProofWatch?.abort();
  _botCardProofWatch = null;
  const expected = typeof botId === 'string' ? botId : Number.isSafeInteger(botId) ? String(botId) : '';
  const valid = /^[1-9]\d{0,18}$/.test(expected) && (expected.length < 19 || expected <= '9223372036854775807');
  const resourceMenu = prepareResourceCardMenu('bd-resource-menu', 'bot', expected, () => active());
  const b = valid && verifiedProof && BOTS.find(x => catalogResourceId(x, 'bot') === expected);
  const name = b?(b.username?'@'+b.username:(b.first_name||'Бот #'+expected)):'Бот';
  CUR_BOT = valid && verifiedProof ? {id:botId, name, scope:session} : null;
  txt('bd-name', esc(name));
  txt('bd-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-botdetail');
  const depth = STACK.length;
  const visible = () => seq === _botCardSequence && STACK.length === depth &&
    STACK.at(-1) === 's-botdetail' && document.getElementById('s-botdetail')?.classList.contains('show');
  const active = () => visible() && session === _editorAuth();
  if (!verifiedProof) {
    txt('bd-body', errHtml('Сеанс изменился. Откройте карточку заново из списка.', null));
    return;
  }
  if (!valid) {
    txt('bd-body', invalidResourceNotice('Не удалось определить точный ID бота. Откройте карточку из списка.'));
    return;
  }
  const watch = _botCardProofWatch = new AbortController();
  const checkProof = () => retireBotDetailProof(_editorAuth());
  const opts = {signal:watch.signal};
  for (const event of ['focus','pageshow','storage']) window.addEventListener(event, checkProof, opts);
  document.addEventListener('visibilitychange', checkProof, opts);
  try {
    const d = await api('/api/miniapp/bot/'+expected, {editorScope:session, editorActive:active});
    if (!visible()) return;
    if (!active()) throw new Error('Сеанс изменился');
    if (String(CUR_BOT?.id) !== expected) return;
    const actual = d?.bot;
    const id = actual?.bot_id;
    if (id !== Number(expected) || !Number.isInteger(id)
        || ('bot_id_text' in actual ? actual.bot_id_text : Number.isSafeInteger(id) && String(id)) !== expected) {
      throw new Error('Ответ не совпал с выбранным ботом.');
    }
    // Existing action handlers use numeric IDs. Never offer them for an
    // identity they cannot represent faithfully.
    if (!Number.isSafeInteger(id)) {
      const title = actual.first_name || (actual.username ? '@'+actual.username : 'Бот');
      txt('bd-body', `<div class="card"><div class="bot-phdr-name">${esc(title)}</div>
        <p class="field-note">ID ${expected} · Доступен только просмотр.</p>
        <p>Подписчики: ${num(d.total_subscribers||0)}</p></div>`);
      return;
    }
    CUR_BOT.name = actual.username ? '@'+actual.username : (actual.first_name || 'Бот #'+expected);
    CUR_BOT.d = d;
    txt('bd-body', buildBotDetail(d));
    resourceMenu(actual);
    modernizeIcons(document.getElementById('s-botdetail'));
  } catch(e) {
    if (!visible()) return;
    if (!active()) {
      retireBotDetailProof(_editorAuth());
      return;
    }
    txt('bd-body', errHtml(errRu(e), retryCall('openBot', botId)));
  }
}

// Пауза и удаление — РАЗНЫЕ действия. Пауза (⏸/▶️) обратима здесь же: бот
// остаётся в списке, перестаёт забирать обновления и не берётся в работу.
// Удаление (🗑) убирает бота из системы: из всех списков и из работы.
// Раньше «убрать» и «выключить» писали один флаг, поэтому удалить бота было
// нельзя вовсе — он всегда оставался в списке с кнопкой «Вернуть в работу».
const _botActionPending = new Set();

function botActionOrigin(botId, trigger) {
  const id = String(botId);
  const screen = trigger?.closest('.screen');
  const scope = _editorAuth(), revision = STACK_REV;
  const here = STACK.at(-1) || 's-' + CUR;
  const card = screen?.id === 's-botdetail' ? CUR_BOT : null;
  const data = card?.d;
  const active = () => Boolean(trigger?.isConnected && screen?.id === here &&
    screen.classList.contains('show') && STACK_REV === revision && (STACK.at(-1) || 's-' + CUR) === here &&
    _editorAuth() === scope && TK !== false &&
    (here !== 's-botdetail' || (CUR_BOT === card && card?.scope === scope && card?.d === data && String(data?.bot?.bot_id) === id)));
  if (!/^[1-9]\d{0,18}$/.test(id) || (id.length === 19 && id > '9223372036854775807') || !active()) return null;
  return {id, screen, scope, active};
}

function _startBotAction(botId, origin) {
  const id = String(botId);
  if (origin?.id !== id || !origin.active() || _botActionPending.has(id)) return null;
  _botActionPending.add(id);
  let departed = false;
  const changes = records => {
    if (records.length && (!origin.screen.classList.contains('show') ||
      records.some(row => !(row.oldValue || '').split(/\s+/).includes('show')))) departed = true;
  };
  const observer = new MutationObserver(changes);
  observer.observe(origin.screen, {attributes:true, attributeFilter:['class'], attributeOldValue:true});
  const active = () => {
    changes(observer.takeRecords());
    return !departed && origin.active();
  };
  return {scope:origin.scope, active, finish:() => {observer.disconnect(); _botActionPending.delete(id);}};
}

async function botPowerConfirm(botId, name, isActive, trigger, origin = botActionOrigin(botId, trigger)) {
  const action = _startBotAction(botId, origin);
  if (!action) return;
  try {
    if (isActive) {
      if (!await askConfirm(`Поставить бота ${name} на паузу?\n\nОн перестанет забирать обновления и не будет браться в работу. Подписчики, воронки и история сохранятся — вернуть можно здесь же кнопкой «Вернуть в работу».`)) return;
    }
    if (!action.active()) return;
    await api('/api/miniapp/bot/'+botId+'/toggle', {method:'PUT', body:JSON.stringify({active:!isActive}),
      editorScope:action.scope, editorActive:action.active});
    if (!action.active()) return;
    toast(isActive ? '⏸ Бот на паузе — данные сохранены' : '🟢 Бот вернулся в работу');
    loadBots();
    if (document.getElementById('s-botdetail')?.classList.contains('show') &&
        String(CUR_BOT?.id) === String(botId)) openBot(botId);
  } catch(e) {
    if (action.active()) toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {action.finish();}
}

async function botDeleteConfirm(botId, name, trigger, origin = botActionOrigin(botId, trigger)) {
  const action = _startBotAction(botId, origin);
  if (!action) return;
  try {
    if (!await askConfirm(`Удалить бота ${name} из системы?\n\nОн пропадёт из всех списков и больше не будет браться в работу. Подписчики и история сохраняются в базе: чтобы вернуть бота, добавьте тот же токен заново.`) || !action.active()) return;
    await api('/api/miniapp/bot/'+botId, {method:'DELETE', editorScope:action.scope, editorActive:action.active});
    if (!action.active()) return;
    toast('🗑 Бот удалён из системы');
    if (document.getElementById('s-botdetail')?.classList.contains('show') &&
        String(CUR_BOT?.id) === String(botId)) back();
    loadBots();
  } catch(e) {
    if (action.active()) toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {action.finish();}
}

function buildBotDetail(d) {
  const b = d.bot;
  const bname = b.username ? '@'+b.username : (b.first_name || 'Бот #'+b.bot_id);
  const initials = (b.first_name||bname).replace('@','').slice(0,2).toUpperCase();
  const grad = BOT_GRADS[b.bot_id % BOT_GRADS.length];
  const bid = b.bot_id;
  // В обработчики имя идёт JS-экраном: esc() там раскодируется обратно (см. escJs).
  const bnJs = escJs(CUR_BOT.name);

  // Почему бот молчит — и что с этим делать. Раньше карточка молчащего бота
  // выглядела как карточка рабочего: «🟢 Активен», подписчики пишут, ответа
  // нет, и объяснения нигде. Восстановление тоже не подсказывалось, а
  // единственный доступный путь (удалить и добавить заново) стирал аудиторию.
  const bh = b.health || {};
  const pausedByCheck = b.cleanup_paused && !b.is_active;
  const bhBanner = pausedByCheck
    ? '<div class="field-note">Бот отключён по результатам проверки. История и настройки доступны. Для действий в Telegram верните бота в работу.</div>'
    : (bh.state && bh.state!=='ok' && bh.hint)
    ? `<div style="margin:8px 0;padding:11px 13px;background:var(--bg2);border-left:3px solid ${bh.attention?'var(--red,#ef4444)':'var(--orange,#f59e0b)'};border-radius:8px">
         <div style="font-weight:600;font-size:var(--fs-base)">${esc(bh.label)}</div>
         <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:5px;line-height:1.45">${esc(bh.hint)}</div>
         ${bh.kind==='unauthorized'?`<button class="btn btn-p" style="width:100%;margin-top:9px;font-size:var(--fs-md);padding:9px" onclick="openBotTokenFix()">🔑 Вставить новый токен</button>`:''}
       </div>`
    : '';

  // Management sections as tile grids
  const mgmtSections = [
    { title:'Рассылки и воронки', tiles:[
      {ico:'📢',lbl:'Рассылка',       fn:`openBcastForBot(${bid},'${bnJs}',${d.active_subscribers})`},
      {ico:'🔄',lbl:'Воронки',        fn:`openBotFunnels(${bid},'${bnJs}')`},
      {ico:'💬',lbl:'Авто-ответы',    fn:`openArScreen()`},
      {ico:'🧑‍💼',lbl:'Менеджер',      fn:`openSalesManager(${bid})`},
      {ico:'⏰',lbl:'Расписание',     fn:`openSchedule(${bid},'${bnJs}')`},
      {ico:'🔀',lbl:'Авто-воронки',  fn:`openAutoFunnels()`},
      {ico:'⚙️',lbl:'Автоматизация',  fn:`openBotAutomation(${bid})`},
      {ico:'🎯',lbl:'Аудитория',      fn:`openAudience(${bid},'${bnJs}')`},
      {ico:'🛡',lbl:'Защита от накрутки', fn:`openFloodGuard(${bid})`},
    ]},
    { title:'Аналитика', tiles:[
      {ico:'👥',lbl:'Подписчики',     fn:`openBotSubs(${bid},'${bnJs}')`},
      {ico:'🔥',lbl:'Активность',     fn:`openEngagement(${bid})`},
      {ico:'💬',lbl:'Что пишут',      fn:`openBotWords(${bid})`},
      {ico:'🔍',lbl:'Позиции',        fn:`openRanking()`},
      {ico:'📈',lbl:'SEO-пульс',      requiresActive:true, fn:`botSeoPulse(${bid})`},
      {ico:'🧬',lbl:'ДНК аудит.',     fn:`openAudienceDna()`},
      {ico:'🧠',lbl:'ИИ Память',      fn:`openAiMemory()`},
    ]},
    { title:'Инструменты', tiles:[
      {ico:'🌐',lbl:'Глобал. поиск',  fn:`openGlobalSearch()`},
      {ico:'🔗',lbl:'Диплинки',       fn:`openDeeplinks(${bid})`},
      {ico:'⌨️',lbl:'Команды',        requiresActive:true, fn:`openBotCommands(${bid})`},
      {ico:'🔗',lbl:'Вебхук',        requiresActive:true, fn:`openBotWebhook(${bid},'${bnJs}')`},
      {ico:'☁️',lbl:'Экспорт в Telegram Serverless', fn:`openBotServerless(${bid})`},
      {ico:'⚡',lbl:'Нагрузочный тест', fn:`openBotLoadtest(${bid},'${bnJs}')`},
      {ico:'🌍',lbl:'Мультигео',      requiresActive:true, fn:`openMultigeo()`},
      {ico:'📝',lbl:'Заметка',        fn:`openBotNote(${bid})`},
      {ico:'🏷',lbl:'Доп. username',  fn:`openBotExtraUsername(${bid})`},
    ]},
  ];

  const bcasts = (d.recent_broadcasts||[]).length
    ? `<div class="bc-table">
        <div class="bc-head"><span>Рассылка</span><span style="text-align:center">✓</span><span style="text-align:center">✕</span><span>Статус</span></div>
        ${d.recent_broadcasts.slice(0,4).map(bc=>`<div class="bc-row">
          <div style="overflow:hidden;min-width:0"><div class="bc-cell">${esc((bc.message_text||'').substring(0,28))}${(bc.message_text||'').length>28?'…':''}</div>${bc.status_note?`<div class="bc-note">${esc(bc.status_note)}</div>`:''}</div>
          <div class="bc-num" style="color:var(--green)">${num(bc.sent_count)}</div>
          <div class="bc-num" style="color:var(--red)">${num(bc.failed_count)}</div>
          <div class="bc-cell"><span class="badge ${stb(bc.status)[0]}">${stb(bc.status)[1]}</span></div>
        </div>`).join('')}
      </div>`
    : `<div class="lst"><div style="padding:14px;font-size:var(--fs-base);color:var(--hint)">Рассылок ещё не было</div></div>`;

  const subs = (d.recent_users||[]).length
    ? `<div class="lst">${d.recent_users.slice(0,5).map(u=>`<div class="li" style="cursor:default">
        <div class="ava ava-teal">👤</div>
        <div class="li-body">
          <div class="li-name">${esc(u.first_name||(u.username?'@'+u.username:'Пользователь '+u.user_id))}</div>
          <div class="li-sub">${u.is_active?'🟢 Активен':'🔴 Неактивен'} · ${ago(u.last_seen)}</div>
        </div>
      </div>`).join('')}</div>`
    : `<div class="lst"><div style="padding:14px;font-size:var(--fs-base);color:var(--hint)">Подписчиков нет</div></div>`;

  return `
    <div class="bot-phdr">
      <div class="bot-phdr-ava" style="background:${grad}">${esc(initials)}</div>
      <div class="bot-phdr-body">
        <div class="bot-phdr-name">${esc(bname)}</div>
        ${b.extra_username?`<div class="bot-phdr-sub" title="${b.extra_username_verified?'Проверено: ведёт на этого бота':'Ещё не подтверждено'}">также @${esc(b.extra_username)}${b.extra_username_verified?' ✓':' · не проверен'}</div>`:''}
        ${b.username?`<div class="bot-phdr-sub"><button type="button" class="btn btn-s ui-profile-external" onclick="openTgUser('${escJs(b.username)}')">Открыть в Telegram ↗</button></div>`:''}
        ${(bh.state&&bh.state!=='ok')?`<span class="badge b-gy" style="background:var(--bg2);color:${bh.attention?'var(--red,#ef4444)':'var(--orange,#f59e0b)'}">${esc(bh.label)}</span>`
          : (b.is_active?'<span class="badge b-gr">🟢 Активен</span>':'<span class="badge b-gy">Выключен</span>')}
      </div>
    </div>
    ${bhBanner}
    <div class="kpi-bar">
      <div class="kpi-col"><div class="kpi-val" style="color:var(--green)">${num(d.active_subscribers)}</div><div class="kpi-lbl">Активных</div></div>
      <div class="kpi-col"><div class="kpi-val">${num(d.total_subscribers)}</div><div class="kpi-lbl">Всего подп.</div></div>
      <div class="kpi-col"><div class="kpi-val" style="color:var(--orange)">${num(d.active_funnels)}</div><div class="kpi-lbl">Воронок</div></div>
      <div class="kpi-col"><div class="kpi-val" style="color:var(--blue)">${num(d.auto_replies)}</div><div class="kpi-lbl">Авто-отв.</div></div>
    </div>
    <div class="ui-resource-actions" role="group" aria-label="Основные действия бота">
      ${b.is_active
        ? `<button type="button" class="btn btn-p" onclick="openRelay(${bid},'${bnJs}')">💬 Входящие</button>`
        : `<button type="button" class="btn btn-p" onclick="botPowerConfirm(${bid},'${bnJs}',false,this)">▶ Вернуть в работу</button>`}
      <button type="button" class="btn btn-s" onclick="openBotStats(${bid},'${bnJs}')">📊 Статистика</button>
      ${b.is_owned === true && b.is_active === true ? `
        <button type="button" class="btn btn-s" onclick="openBotProfile(${bid})">🎨 Профиль бота</button>
        <button type="button" class="btn btn-s" onclick="openBotCardSettings(${Number(bid)})">⚙️ Настройки Telegram</button>` : ''}
    </div>
    ${mgmtSections.map(section => {
      const tiles = section.tiles.filter(tile => !tile.requiresActive || b.is_active);
      return UI.resourceFold(section.title, 'Инструментов: ' + tiles.length, `
        <div class="ui-resource-grid">${tiles.map(tile => `
          <button type="button" class="btn btn-s" onclick="${tile.fn}">${tile.ico} ${tile.lbl}</button>
        `).join('')}</div>`);
    }).join('')}
    ${UI.resourceFold('Последняя активность', 'Рассылки и подписчики', `
      <div class="sec">Последние рассылки</div>${bcasts}
      <div class="sec">Последние подписчики</div>${subs}`)}
    ${UI.resourceFold('Управление ботом', 'Пауза и удаление из системы', `
      <div class="ui-resource-grid">
        ${!b.is_active?`<button type="button" class="btn btn-s" onclick="openRelay(${bid},'${bnJs}')">💬 История входящих</button>`:''}
        ${b.is_active?`<button type="button" class="btn btn-s" onclick="botPowerConfirm(${bid},'${bnJs}',true,this)">⏸ На паузу</button>`:''}
        <button type="button" class="btn btn-d" onclick="botDeleteConfirm(${bid},'${bnJs}',this)" aria-label="Удалить бота">🗑 Удалить из системы</button>
      </div>`)}
    <div style="height:16px"></div>`;
}

// ── Bot Funnels ────────────────────────────────────────
async function openBotFunnels(botId, botName) {
  const screen = 's-botfunnels', read = _botStartRead(screen, botId);
  const session = _editorAuth();
  const visible = () => _botScreenReads.get(screen) === read &&
    document.getElementById(screen)?.classList.contains('show');
  const active = () => visible() && TK !== false && session === _editorAuth();
  const view = BOT_FUNNEL_VIEW = {botId, botName, active, scope:session, ready:false};
  document.getElementById('bfCreate').disabled=true;
  txt('bf-name', 'Воронки · '+esc(botName));
  txt('bfList', '<div class="spin-wrap"><div class="spin"></div></div>');
  push('s-botfunnels');
  try {
    const d = await api('/api/miniapp/bot/'+botId+'/funnels', {editorScope:session, editorActive:active});
    if (!visible()) return;
    if (!active()) throw new Error('Сеанс изменился');
    if (!Array.isArray(d?.funnels)) throw new Error('Не удалось подтвердить список воронок.');
    const fns = d.funnels, ids=new Set(fns.map(f=>f?.id));
    if(ids.size!==fns.length||[...ids].some(id=>!Number.isInteger(id)||id<1||id>2147483647))
      throw new Error('Ответ не совпал со списком воронок.');
    view.ready=true;
    document.getElementById('bfCreate').disabled=false;
    if (!fns.length) { txt('bfList', empty('🔄','Нет воронок','Воронка ведёт подписчика по шагам автоматически',
      {label:'➕ Создать воронку', fn:'openFunnelModal()'})); return; }
    txt('bfList', fns.map(f=>`<div class="li tap" onclick="openFunnelDetail(${f.id},'${escJs(f.name||'Воронка')}')">
      <div class="ava ava-orange">🔄</div>
      <div class="li-body">
        <div class="li-name">${esc(f.name||'Воронка')}</div>
        <div class="li-sub">Активных: ${num(f.active_subs||0)} · Завершено: ${num(f.total_subs||0)}</div>
      </div>
      <div class="li-right">
        <button type="button" data-funnel-switch="${f.id}" onclick="event.stopPropagation();toggleFunnel(${f.id},this)"></button>
        <span class="chev">›</span>
      </div>
    </div>`).join(''));
    view.switches=new Map([...document.querySelectorAll('#bfList [data-funnel-switch]')].map(el=>[Number(el.dataset.funnelSwitch),el]));
    view.uncertain=id=>paintBotFunnelSwitch(view.switches.get(id),null);
    for(const f of fns){
      const key='funnel-check:'+f.id;
      if(typeof f.is_active!=='boolean')session.pending.set(key,true);
      paintBotFunnelSwitch(view.switches.get(f.id),session.pending.has(key)?null:f.is_active);
    }
  } catch(e) {
    if (!visible()) return;
    if (!active()) {
      txt('bf-name', 'Воронки');
      txt('bfList', errHtml('Сеанс изменился. Откройте воронки заново из карточки бота.', null));
      return;
    }
    txt('bfList', errHtml(errRu(e), retryCall('openBotFunnels', botId, botName)));
  }
}

// Боты, СОЗДАННЫЕ через этот аккаунт (managed_bots.acc_id). Боты, добавленные по
// токену вручную, к аккаунту не привязаны и сюда не попадают — только в общий
// раздел. Выбор → карточка бота (openBot) с управлением.
async function openAccountBots(accId) {
  const screen = 's-accbots', id = typeof accId === 'string' && /^[1-9]\d{0,9}$/.test(accId) ? Number(accId) : accId;
  const valid = Number.isInteger(id) && id > 0 && id <= 2147483647;
  const read = _botStartRead(screen, id), session = _editorAuth();
  ACC_CONSOLE_ID = valid ? id : null;
  const visible = () => _botScreenReads.get(screen) === read && ACC_CONSOLE_ID === id &&
    document.getElementById(screen)?.classList.contains('show');
  const active = () => visible() && _botOwnsRead(screen, read) && session === _editorAuth();
  push('s-accbots');
  txt('accbotList', '<div class="spin-wrap"><div class="spin"></div></div>');
  if (!valid) {
    txt('accbotList', invalidResourceNotice('Не удалось определить аккаунт. Откройте карточку из списка.'));
    return;
  }
  try {
    const d = await api('/api/miniapp/account/'+id+'/bots', {editorScope:session, editorActive:active});
    if (!visible()) return;
    if (!active()) throw new Error('Сеанс изменился');
    const list = d?.bots;
    if (!Array.isArray(list) || !Number.isSafeInteger(d.total) || d.total < list.length) {
      throw new Error('Не удалось подтвердить список ботов.');
    }
    // Older servers do not send the account ID. The scoped URL still
    // applies; require a match whenever the identity field is present.
    if ('account_id' in d && d.account_id !== id) throw new Error('Ответ не совпал с выбранным аккаунтом.');
    const ids = new Set();
    const rows = list.map(b => {
      const exact = b && catalogResourceId(b, 'bot');
      if (!/^[1-9]\d{0,18}$/.test(exact || '') || (exact.length === 19 && exact > '9223372036854775807')
          || !Number.isInteger(b.bot_id) || Number(exact) !== b.bot_id || ids.has(exact)) {
        throw new Error('Не удалось подтвердить список ботов.');
      }
      ids.add(exact);
      const title = b.first_name || (b.username ? '@'+b.username : 'Бот #'+exact);
      const sub = [b.username?'@'+esc(b.username):'', b.is_active?'🟢 активен':'⚪ выключен'].filter(Boolean).join(' · ');
      return `<button type="button" class="li tap" aria-label="${esc(title)}" style="width:100%;text-align:left" onclick="openBot('${exact}')">
        <span class="row-ico" style="background:var(--bg-green-16)">🤖</span>
        <span class="li-body"><span class="li-name">${esc(title)}</span><span class="li-sub">${sub}</span></span>
        <span class="li-right"><span class="chev">›</span></span></button>`;
    });
    if (!list.length && !d.total && d.account_id === id) {
      txt('accbotList', empty('🤖','У аккаунта нет ботов',
        'Боты, созданные через этот аккаунт в фабрике, появятся здесь. Добавленные по токену вручную — в общем разделе «Боты».'));
      return;
    }
    if (!list.length) throw new Error('Не удалось подтвердить список ботов.');
    txt('accbotList', rows.join('') + anCap(list.length, d.total, 'бот', 'бота', 'ботов'));
  } catch(e) {
    if (!visible()) return;
    txt('accbotList', active() ? errHtml(errRu(e), retryCall('openAccountBots', id))
      : invalidResourceNotice('Сеанс изменился. Откройте карточку заново из списка.'));
  }
}

function openBcastForBot(botId, botName, recipCount) {
  if (!BOTS.length) BOTS = [{bot_id:botId, username:botName.replace('@',''), subscriber_count:recipCount}];
  fillBcastBots(botId);
  document.getElementById('bcastText').value='';
  { const _bb=document.getElementById('bcastButtons'); if(_bb) _bb.value=''; }
  { const _bs=document.getElementById('bcastSilent'); if(_bs) _bs.checked=false; }
  { const _sg=document.getElementById('bcastSegment'); if(_sg) _sg.value='all'; }
  { const _sc=document.getElementById('bcastSchedule'); if(_sc) _sc.value='0'; }
  document.getElementById('bcastLen').textContent='0';
  document.getElementById('bcastErr').style.display='none';
  document.getElementById('bcastBtn').disabled=false;
  document.getElementById('bcastBtn').textContent='📢 Отправить';
  updateBcastRecip();
  _restoreBcastForm();
  document.getElementById('bcastMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function fillBcastBots(selectedId) {
  const sel = document.getElementById('bcastBot');
  sel.innerHTML = BOTS.map(b=>{
    const name = b.username?'@'+b.username:(b.first_name||'Бот #'+b.bot_id);
    return `<option value="${b.bot_id}" data-subs="${b.subscriber_count||0}" ${b.bot_id==selectedId?'selected':''}>${esc(name)} (${num(b.subscriber_count||0)} подп.)</option>`;
  }).join('');
  sel.addEventListener('change', updateBcastRecip);
}

const _botProfileModal = 'mo-bot-profile-one';
const _botProfileFields = [
  ['name', 'bpoName', 'Имя'],
  ['description', 'bpoDesc', 'Описание'],
  ['short_description', 'bpoShort', 'Краткое описание'],
];

function _botProfileBusy(read, busy) {
  read.busy = busy;
  if (!_botOwnsRead(_botProfileModal, read)) return;
  const modal = document.getElementById(_botProfileModal);
  modal.querySelectorAll('input, textarea, button').forEach(el => { el.disabled = busy; });
  modal.querySelector('#bpoBtn').textContent = busy && read.saving ? 'Сохраняю…' : 'Сохранить';
}

function _botProfileError(message = '') {
  const err = document.getElementById('bpoErr');
  err.setAttribute('role', 'alert');
  err.textContent = message;
  err.style.display = message ? 'block' : 'none';
}

function openBotProfile(botId) {
  BP_BOT_ID = botId;
  const read = _botStartRead(_botProfileModal, botId);
  for (const id of [..._botProfileFields.map(field => field[1]), 'bpoAvatar']) {
    document.getElementById(id).value = '';
  }
  _botProfileError();
  _botProfileBusy(read, false);
  showModal(_botProfileModal);
}

async function setBotAvatar() {
  await _botChangeAvatar(false);
}

async function deleteBotAvatar() {
  await _botChangeAvatar(true);
}

async function _botChangeAvatar(remove) {
  const read = _botScreenReads.get(_botProfileModal);
  const active = () => _botShowsRead(_botProfileModal, read);
  if (!active() || read.busy) return;
  const input = document.getElementById('bpoAvatar');
  const url = input.value.trim();
  _botProfileError();
  if (!remove) {
    let parsed;
    try { parsed = new URL(url); } catch (_) {}
    if (parsed?.protocol !== 'https:' || parsed.username || parsed.password) {
      _botProfileError('Вставьте публичный https URL картинки');
      return;
    }
  }
  const failure = remove ? 'Не удалось удалить аватар' : 'Не удалось поставить аватар';
  _botProfileBusy(read, true);
  try {
    if (remove && (!await askConfirm('Удалить аватар бота?') || !active())) return;
    const opts = remove ? {method:'DELETE'} : {method:'POST',body:JSON.stringify({photo_url:url})};
    const r = await api('/api/miniapp/bot/'+read.botId+'/avatar', opts);
    if (!active()) return;
    if (r.ok === true) {
      if (remove) input.value = '';
      toast(remove ? '✅ Аватар удалён' : '✅ Аватар обновлён');
    } else _botProfileError(failure);
  } catch(e) {
    if (active()) _botProfileError(errRu(e,failure));
  } finally {
    _botProfileBusy(read, false);
  }
}

async function submitBotProfile() {
  const read = _botScreenReads.get(_botProfileModal);
  const active = () => _botShowsRead(_botProfileModal, read);
  if (!active() || read.busy) return;
  _botProfileError();
  const requested = _botProfileFields.map(([key,id,label]) => ({
    key, input:document.getElementById(id), label,
  })).map(field => ({...field,value:field.input.value.trim()})).filter(field => field.value);
  if (!requested.length) {
    _botProfileError('Заполните хотя бы одно поле');
    return;
  }
  const payload = Object.fromEntries(requested.map(({key,value}) => [key,value]));
  read.saving = true;
  _botProfileBusy(read, true);
  try {
    const r = await api('/api/miniapp/bot/'+read.botId+'/profile',{
      method:'POST',body:JSON.stringify(payload),
    });
    if (!active()) return;
    const rejected = requested.filter(field => r.results?.[field.key] !== true);
    if (!rejected.length && r.ok === true) {
      toast('✅ Профиль бота обновлён');
      closeModal(_botProfileModal);
      return;
    }
    if (r.ok === true && rejected.length < requested.length && rejected.length > 0) {
      requested.filter(field => r.results?.[field.key] === true).forEach(field => { field.input.value = ''; });
      _botProfileError('Сохранено частично. Не удалось обновить: '+rejected.map(f=>f.label).join(', ')+'.');
    } else {
      _botProfileError('Не удалось подтвердить изменения профиля. Проверьте поля и повторите попытку.');
    }
  } catch(e) {
    if (active()) _botProfileError(errRu(e,'Не удалось обновить профиль'));
  } finally {
    read.saving = false;
    _botProfileBusy(read, false);
  }
}

async function openBotSubs(botId, botName, tag = '') {
  const scope = _editorAuth(), read = _botStartRead('s-botsubs', botId);
  read.scope = scope;
  subscriberListScopes.delete(document.getElementById('bsList'));
  BS_BOT_ID = botId;
  BS_OFFSET = 0;
  BS_TAG = (tag || '');
  BS_NAME = botName || '';
  txt('bs-name', esc(BS_TAG ? '#'+BS_TAG+' · '+botName : 'Подписчики · '+botName));
  txt('bs-cnt', '');
  BS_Q = '';
  { const si = document.getElementById('bsSearch'); if (si) si.value = ''; }
  // Срез по состоянию — у каждого бота свой: чип, оставшийся от прошлого бота,
  // показал бы часть аудитории как всю.
  BS_ACTIVE = '';
  document.querySelectorAll('#s-botsubs [data-bsact]').forEach(el => {
    el.classList.toggle('on', !el.getAttribute('data-bsact'));
  });
  txt('bsList', '<div class="spin-wrap"><div class="spin"></div></div>');
  const more = document.getElementById('bs-more');
  more.style.display='none';
  const btn = more.querySelector('button');
  if (btn) btn.disabled = false;
  push('s-botsubs');
  watchBotSubscriberProof(read);
  await loadBotSubs(false);
}

// Поиск по подписчикам. У бота бывают десятки тысяч подписчиков, и найти
// одного человека можно было только прокруткой: срез по тегу был, поиска нет.
// Отбор делает СЕРВЕР (иначе искали бы по загруженной странице, то есть среди
// первых пятидесяти), поэтому ввод с паузой — чтобы не слать запрос на букву.
var BS_Q = '', _bsSearchTimer = null;
function bsSearchChanged() {
  clearTimeout(_bsSearchTimer);
  _bsSearchTimer = setTimeout(() => {
    const el = document.getElementById('bsSearch');
    const next = ((el && el.value) || '').trim().slice(0, 64);
    if (next === BS_Q) return;
    BS_Q = next;
    BS_OFFSET = 0;
    loadBotSubs(false);
  }, 350);
}

// Срез подписчиков (тег и поиск) собирается ОДНОЙ дверью: просмотр и выгрузка
// обязаны спрашивать одно и то же, иначе владелец сузит список и скачает всю
// аудиторию, а заметит это только в Excel.
function bsSliceQS(tag, needle) {
  return (tag ? '&tag='+encodeURIComponent(tag) : '')
       + (needle ? '&q='+encodeURIComponent(needle) : '')
       + (BS_ACTIVE ? '&active='+encodeURIComponent(BS_ACTIVE) : '');
}

// Активные и заблокировавшие бота — разные аудитории. Отбор делает СЕРВЕР:
// по загруженной странице он нашёл бы активных только среди первых пятидесяти,
// а счётчик «из N» отвечал бы на другой вопрос, чем список под ним.
var BS_ACTIVE = '';
// Загруженные строки подписчиков: меню тегов должно знать, что уже стоит.
var BS_ROWS = [];

// Дойдёт ли до человека рассылка. У рассылки это ТРИ колонки (is_active,
// is_blocked, suspect — так считают broadcaster, авто-воронка, кампания
// согласий и ЛС), а список знал только первую: заблокировавший бота стоял
// «Активен» и в число получателей не попадал, то есть два честных числа
// продукта расходились без объяснения.
function bsWillGet(u) {
  return !!u.is_active && !u.is_blocked && !u.suspect;
}
function bsReach(u) {
  if (!u.is_active) return '🔴 Неактивен';
  if (u.is_blocked) return '🚫 Заблокировал бота';
  if (u.suspect) return '⚠️ Помечен подозрительным';
  return '🟢 Получит рассылку';
}
function setBsActive(v) {
  BS_ACTIVE = (v === 'yes' || v === 'no') ? v : '';
  document.querySelectorAll('#s-botsubs [data-bsact]').forEach(el => {
    el.classList.toggle('on', (el.getAttribute('data-bsact') || '') === BS_ACTIVE);
  });
  BS_OFFSET = 0;
  loadBotSubs(false);
}

// Теги подписчика РУКАМИ. Писала их только автоматизация, а владелец мог лишь
// смотреть: завести сегмент «эти пятеро спрашивали про опт» было нечем, хотя
// срез по тегу на экране уже работает. Снять тег можно там же, где поставить.
async function bsTagMenu(userId) {
  const read = _botScreenReads.get('s-botsubs');
  if (!read || !read.botId) { toast('⚠️ Бот не выбран'); return; }
  const row = (BS_ROWS || []).find(r => Number(r.user_id) === Number(userId));
  const have = (row && row.tags) ? row.tags.slice() : [];
  const opts = [{value:'__add', label:'➕ Поставить тег'}].concat(
    have.map(t => ({value:t, label:'➖ Снять тег #' + t})));
  const pick = await askChoice('Теги подписчика', opts);
  if (!pick) return;
  let tag = pick, action = 'remove';
  if (pick === '__add') {
    action = 'add';
    const raw = await askPrompt('Какой тег поставить?',
      {placeholder:'например: опт'});
    if (raw === null) return;
    tag = String(raw).trim().replace(/^#/, '').slice(0, 64);
    if (!tag) { toast('⚠️ Тег не указан'); return; }
  }
  try {
    const r = await api('/api/miniapp/bot/'+read.botId+'/subscriber/'+userId+'/tag',
      {method:'POST', body: JSON.stringify({tag: tag, action: action})});
    if (row) row.tags = (r && r.tags) || [];
    toast(action === 'add' ? '✅ Тег #'+tag+' поставлен' : '✅ Тег #'+tag+' снят');
    BS_OFFSET = 0;
    loadBotSubs(false);
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось изменить теги')); }
}

// Массовая пометка ТЕКУЩЕГО среза. Помечать тысячу человек по одному — не
// работа, а срез уже есть: фильтр → тег → рассылка по тегу. Подтверждение
// называет число из счётчика сервера, а не длину загруженной страницы.
async function bsTagAll() {
  const read = _botScreenReads.get('s-botsubs');
  if (!read || !read.botId) { toast('⚠️ Бот не выбран'); return; }
  if (!BS_TOTAL) { toast('⚠️ В этом срезе никого нет'); return; }
  const act = await askChoice('Тег всему срезу: ' + num(BS_TOTAL) + ' '
    + plural(BS_TOTAL, 'подписчик', 'подписчика', 'подписчиков'), [
      {value:'add', label:'➕ Поставить тег всем в срезе'},
      {value:'remove', label:'➖ Снять тег у всех в срезе'}]);
  if (!act) return;
  const raw = await askPrompt(act === 'add' ? 'Какой тег поставить?' : 'Какой тег снять?',
    {placeholder:'например: опт'});
  if (raw === null) return;
  const tag = String(raw).trim().replace(/^#/, '').slice(0, 64);
  if (!tag) { toast('⚠️ Тег не указан'); return; }
  if (!await askConfirm((act === 'add' ? 'Поставить тег #' : 'Снять тег #') + tag
      + (act === 'add' ? ' у ' : ' у ') + num(BS_TOTAL) + ' '
      + plural(BS_TOTAL, 'подписчика', 'подписчиков', 'подписчиков')
      + ' в текущем срезе?')) return;
  try {
    const r = await api('/api/miniapp/bot/'+read.botId+'/subscribers/tag_all',
      {method:'POST', body: JSON.stringify({
        tag: tag, action: act,
        slice_tag: BS_TAG || '', q: BS_Q || '', active: BS_ACTIVE || ''})});
    // Честное число: сколько строк РЕАЛЬНО изменилось. Повтор даёт ноль, и это
    // правда, а не поломка, — поэтому так и пишем.
    const n = Number(r.changed || 0);
    toast(n
      ? '✅ ' + (act === 'add' ? 'Тег поставлен: ' : 'Тег снят: ') + num(n) + ' из '
        + num(Number(r.in_slice || 0))
      : (act === 'add' ? 'Тег уже стоял у всех в срезе' : 'Этого тега в срезе не было'));
    BS_OFFSET = 0;
    loadBotSubs(false);
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось изменить теги среза')); }
}

// Выгрузка подписчиков тем же срезом, что на экране.
async function exportBotSubs() {
  const read = _botScreenReads.get('s-botsubs');
  if (!read || !read.botId) { toast('⚠️ Бот не выбран'); return; }
  if (!BS_TOTAL) { toast('⚠️ В этом срезе некого выгружать'); return; }
  await exportCSV('/api/miniapp/bot/'+read.botId+'/subscribers/export?'
                  + bsSliceQS(BS_TAG, BS_Q).slice(1));
}

async function loadBotSubs(append) {
  const screen = 's-botsubs', read = _botScreenReads.get(screen);
  const host=document.getElementById('bsList'), scope=read?.scope;
  const attached=()=>!!read&&_botScreenReads.get(screen)===read&&read.scope===_editorAuth()&&scope?.token&&scope.proof&&scope.proof===_deviceProof;
  const active=()=>attached()&&document.getElementById(screen)?.classList.contains('show');
  if (!active() || read.loading) return;
  const moreBtn = document.querySelector('#bs-more button');
  const id = read.botId, offset = BS_OFFSET, tag = BS_TAG, needle = BS_Q;
  read.loading = true;
  if (moreBtn) moreBtn.disabled = true;
  try {
    const d = await api('/api/miniapp/bot/'+id+'/subscribers?offset='+offset
                       + bsSliceQS(tag, needle),{editorScope:scope,editorActive:active});
    if (!active()) return;
    const subs = d.subscribers||[];
    BS_ROWS = append ? BS_ROWS.concat(subs) : subs.slice();
    BS_TOTAL = d.total||0;
    // «Найдено» — при ЛЮБОМ срезе: «40 000 подписчиков» над списком активных
    // было бы верным числом на неверный вопрос.
    txt('bs-cnt', ((needle || BS_ACTIVE) ? 'найдено ' : '')
        + num(BS_TOTAL)+' '+plural(BS_TOTAL,'подписчик','подписчика','подписчиков'));
    if (!subs.length && !append) {
      // Причина пустого ответа у поиска, тега и пустой базы разная: «нет
      // подписчиков» на опечатке в поиске — неверная причина, а она хуже
      // отсутствия причины.
      txt('bsList', needle
        ? empty('🔍','Никого не нашлось','По запросу «'+esc(needle)+'» среди подписчиков совпадений нет',
                {label:'Показать всех', fn:'bsSearchClear()'})
        : BS_ACTIVE
        ? empty('👥', BS_ACTIVE==='yes'?'Получателей нет':'Все получат рассылку',
                BS_ACTIVE==='yes'
                  ? 'Рассылка сейчас никого не застанет: все неактивны, заблокировали бота или помечены подозрительными'
                  : 'Никто не выпал из аудитории рассылки',
                {label:'Все подписчики', fn:"setBsActive('')"})
        : BS_TAG
        ? empty('🏷','Никого с этим тегом','Тег #'+esc(BS_TAG)+' сейчас ни на кого не стоит',
                {label:'Все подписчики',
                 fn:`openBotSubs(${BS_BOT_ID}, '${escJs(BS_NAME)}')`})
        : empty('👥','Нет подписчиков','Бот ещё не получил подписчиков'));
      return;
    }
    const html = subs.map(u=>{
      const name = u.first_name||(u.username?'@'+u.username:'Пользователь '+u.user_id);
      // Строка была тупиком (cursor:default): список людей, с которыми нельзя
      // ничего сделать. Дверь уже есть — карточка контакта по Telegram-id.
      return `<div class="li" onclick="openSubscriberCard(${Number(id)}, ${Number(u.user_id)},this)"
           role="button" tabindex="0" style="cursor:pointer">
        <div class="ava ava-teal">👤</div>
        <div class="li-body">
          <div class="li-name">${esc(name)}${u.username?' <span style="color:var(--hint)">@'+esc(u.username)+'</span>':''}</div>
          <div class="li-sub">${bsReach(u)} · ${ago(u.last_seen)}${
            (u.tags&&u.tags.length)?' · '+u.tags.map(t=>'#'+esc(t)).join(' '):''}</div>
        </div>
        <span class="badge ${bsWillGet(u)?'b-gr':'b-gy'}">#${u.user_id}</span>
        <span class="icon-btn" role="button" tabindex="0" title="Теги подписчика"
          onclick="event.stopPropagation();bsTagMenu(${u.user_id})">🏷</span>
      </div>`;
    }).join('');
    if (append) {
      document.getElementById('bsList').insertAdjacentHTML('beforeend', html);
    } else {
      txt('bsList', html);
    }
    subscriberListScopes.set(host,scope);
    BS_OFFSET += subs.length;
    const moreEl = document.getElementById('bs-more');
    moreEl.style.display = (subs.length > 0 && BS_OFFSET < BS_TOTAL) ? 'block' : 'none';
  } catch(e) {
    if (!active()) return;
    if (!append) txt('bsList', errHtml(errRu(e), retryCall('loadBotSubs', append)));
    else toast('⚠️ '+errRu(e,'Не удалось догрузить подписчиков'));
  } finally {
    read.loading = false;
    if (attached() && moreBtn) moreBtn.disabled = false;
  }
}

function updateCmpTargetBot() {
  const type = document.getElementById('cmpTargetType').value;
  const bf = document.getElementById('cmpBotField');
  const cf = document.getElementById('cmpCohortField');
  const imf = document.getElementById('cmpImportField');
  const sf = document.getElementById('cmpSegmentField');
  const needBot = (type==='bot_users' || type==='cohort');
  bf.style.display = needBot ? 'block' : 'none';
  if (cf) cf.style.display = (type==='cohort') ? 'block' : 'none';
  if (imf) imf.style.display = (type==='import_list') ? 'block' : 'none';
  if (sf) {
    sf.style.display = (type==='segment') ? 'block' : 'none';
    if (type==='segment') loadCmpSegments();
  }
  if (needBot) {
    document.getElementById('cmpBot').innerHTML = BOTS.length ? BOTS.map(b=>{
      const name = b.username?'@'+b.username:(b.first_name||'Бот #'+b.bot_id);
      return `<option value="${b.bot_id}">${esc(name)} (${num(b.subscriber_count||0)} подп.)</option>`;
    }).join('') : '<option value="">Нет ботов — добавьте бота</option>';
  }
}

// Дополнительный @username (…app/ai/agent/game). Ставится у @BotFather — у
// Bot API метода нет, — здесь только привязка с проверкой на сервере.
const BOT_EXTRA_SUFFIXES = ['app','ai','agent','game'];
let BEU_BOT_ID = 0;
function _beuBase(v) {
  let u = (v||'').trim().replace(/^@/,'').replace(/^(https?:\/\/)?(t|telegram)\.me\//i,'');
  const low = u.toLowerCase();
  for (const suf of ['agent','game','app','bot','ai']) {
    if (low.endsWith(suf) && low.length > suf.length) return u.slice(0, -suf.length);
  }
  return u;
}
function _beuChips() {
  const base = _beuBase(document.getElementById('beuInput').value) || (CUR_BOT && CUR_BOT.name || '').replace('@','').replace(/_?bot$/i,'');
  document.getElementById('beuChips').innerHTML = BOT_EXTRA_SUFFIXES.map(s=>
    `<button class="btn" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="document.getElementById('beuInput').value='${escJs(base)}'+'${s}';_beuChips()">…${s}</button>`).join('');
}
function openBotExtraUsername(botId) {
  BEU_BOT_ID = botId;
  const b = (CUR_BOT && CUR_BOT.d && CUR_BOT.d.bot) || {};
  const inp = document.getElementById('beuInput');
  inp.value = b.extra_username || '';
  inp.oninput = _beuChips;
  document.getElementById('beuErr').textContent = '';
  document.getElementById('beuClear').style.display = b.extra_username ? '' : 'none';
  _beuChips();
  showModal('mo-bot-extra-un');
}
async function saveBotExtraUsername(clear) {
  const inp = document.getElementById('beuInput');
  const err = document.getElementById('beuErr');
  const btn = document.getElementById(clear ? 'beuClear' : 'beuBtn');
  const username = clear ? '' : inp.value.trim().replace(/^@/,'');
  err.textContent = '';
  if (!clear) {
    const low = username.toLowerCase();
    if (!/^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(username)) { err.textContent = 'Латиница, цифры и «_», 5–32 символа, начинается с буквы'; return; }
    if (low.endsWith('bot')) { err.textContent = 'Это основной формат «…bot». Дополнительный оканчивается на app, ai, agent или game'; return; }
    if (!['app','ai','agent','game','gay'].some(s=>low.endsWith(s))) { err.textContent = 'Должен оканчиваться на app, ai, agent или game'; return; }
  }
  btn.disabled = true;
  try {
    const r = await api('/api/miniapp/bot/'+BEU_BOT_ID+'/extra_username', {method:'PUT', body:JSON.stringify({username})});
    const d = CUR_BOT && CUR_BOT.id==BEU_BOT_ID && CUR_BOT.d;
    if (d) {
      d.bot.extra_username = r.extra_username; d.bot.extra_username_verified = r.verified;
      txt('bd-body', buildBotDetail(d));
      modernizeIcons(document.getElementById('s-botdetail'));
    }
    closeModal('mo-bot-extra-un');
    toast(!r.extra_username ? '🗑 Дополнительный username отвязан'
      : (r.verified ? '✅ @'+r.extra_username+' привязан и проверен' : '⚠️ @'+r.extra_username+' сохранён, но не проверен: '+(r.hint||'повторим позже')));
  } catch(e) { err.textContent = errRu(e, 'Не удалось сохранить'); }
  finally { btn.disabled = false; }
}

let _botNote;
function _botNoteClose() {
  if (!_botNote) return;
  _botNote = null;
  const ta = document.getElementById('noteText');
  ta.value = '';
  ta.readOnly = document.getElementById('noteSave').disabled = true;
  ta.placeholder = 'Откройте заметку из карточки бота';
  document.getElementById('noteErr').textContent = '';
}

function _botNoteCurrent(state) {
  return !!state && state === _botNote && state.scope === _editorAuth() &&
    document.getElementById('s-botnote').classList.contains('show');
}

function _syncBotNoteScope() { if (_botNote) _editorAuth(); }
for (const event of ['focus','pageshow','storage']) window.addEventListener(event,_syncBotNoteScope);
document.addEventListener('visibilitychange',_syncBotNoteScope);

// A reopened note must read after a pending local write, not beside it.
async function _botNoteLoad(botId) {
  if (!Number.isSafeInteger(botId) || botId < 1) return;
  const state = _botNote = {botId, scope:_editorAuth()};
  const active = () => _botNoteCurrent(state);
  const ta = document.getElementById('noteText');
  const err = document.getElementById('noteErr');
  const save = document.getElementById('noteSave');
  err.textContent = ta.value = '';
  ta.readOnly = save.disabled = true;
  ta.placeholder = 'Загрузка заметки…';
  try {
    await state.scope.noteWrites?.get(botId)?.catch(()=>{});
    if (!active()) return;
    const d = await api('/api/miniapp/bot/'+botId+'/note', {editorScope:state.scope,editorActive:active});
    if (!active()) return;
    if (typeof d?.note !== 'string') throw Error('Заметка не подтверждена');
    ta.value = d.note;
    ta.readOnly = save.disabled = false;
    state.ready = true;
    ta.placeholder = 'Например: продажи, тест, клиент X…';
  } catch(e) {
    if (!active()) return;
    ta.placeholder = 'Заметка не загрузилась';
    err.textContent = errRu(e, 'Не удалось загрузить заметку') + ' ';
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'btn btn-s';
    retry.textContent = 'Повторить';
    retry.onclick = () => active() && _botNoteLoad(botId);
    err.append(retry);
  }
}


async function openBotNote(botId) {
  const id = Number(botId);
  if (!Number.isSafeInteger(id) || id < 1 || String(id) !== String(botId)) return;
  push('s-botnote');
  await _botNoteLoad(id);
}

async function saveBotNote() {
  const state = _botNote, active = () => _botNoteCurrent(state);
  if (!active() || !state.ready || state.saving) return;
  const ta = document.getElementById('noteText'), save = document.getElementById('noteSave');
  const err = document.getElementById('noteErr');
  const note = ta.value.trim();
  state.saving = ta.readOnly = save.disabled = true;
  err.textContent = '';
  const writes = state.scope.noteWrites ??= new Map();
  const write = api('/api/miniapp/bot/'+state.botId+'/note', {
    method:'PUT', body:JSON.stringify({note}), editorScope:state.scope, editorActive:active
  });
  writes.set(state.botId, write);
  try {
    const r = await write;
    if (!active()) return;
    if (r?.ok !== true) throw Error('Не удалось подтвердить сохранение');
    toast(note ? '✅ Заметка сохранена' : '🗑 Заметка удалена');
    back();
  } catch(e) {
    if (active()) err.textContent = errRu(e, 'Не удалось сохранить заметку');
  } finally {
    writes.delete(state.botId);
    if (active()) state.saving = ta.readOnly = save.disabled = false;
  }
}

let _cmdScope, _cmdLife;
const _cmdWrites = new Set();
const _cmdPending = id => [..._cmdWrites].some(r=>r.botId === id);
function _cmdRetire(scope) {
  if (!_cmdScope || _cmdScope === scope && scope.proof === _deviceProof) return;
  _cmdLife?.abort();
  _cmdScope = CMD_BOT_ID = null;
  CMD_LIST = [];
  _botScreenReads.delete('s-botcommands');
  window.closeCmdModal?.();
  _botCommandControls(false);
  txt('cmdList', errHtml('Сеанс изменился. Откройте заново.', null));
}
function _cmdCurrent(read) {
  const scope = _editorAuth();
  _cmdRetire(scope);
  return !!read && _botScreenReads.get('s-botcommands') === read && read.scope === scope &&
    scope === _cmdScope && scope.token && scope.proof === _deviceProof &&
    read.rev === STACK_REV && read.botId === CMD_BOT_ID &&
    document.getElementById('s-botcommands')?.classList.contains('show');
}
function _cmdReady() {
  const read = _botScreenReads.get('s-botcommands');
  return _cmdCurrent(read) && read.commands && !read.mutating ? read : null;
}
async function openBotCommands(botId) {
  const scope = _editorAuth();
  if (!scope.proof || !scope.token || scope.proof !== _deviceProof) return;
  _cmdLife?.abort();
  _cmdScope = scope;
  CMD_BOT_ID = String(botId);
  window.closeCmdModal?.();
  push('s-botcommands');
  const opts = {signal:(_cmdLife = new AbortController()).signal};
  const sync = () => _cmdRetire(_editorAuth());
  for (const event of ['focus','pageshow','storage']) window.addEventListener(event, sync, opts);
  document.addEventListener('visibilitychange', sync, opts);
  loadBotCommands();
}

function _botCommandControls(ready) {
  const screen = document.getElementById('s-botcommands');
  const add = screen?.querySelector('[onclick="openCmdModal()"]');
  const clear = screen?.querySelector('[onclick="clearBotCommands()"]');
  if (add) add.disabled = !ready;
  if (clear) clear.disabled = !ready || !CMD_LIST.length;
  screen?.querySelectorAll('[data-bot-cmd-delete]').forEach(btn => { btn.disabled = !ready; });
}

async function loadBotCommands() {
  const screen = 's-botcommands';
  const scope = _editorAuth();
  if (scope !== _cmdScope || !scope.token || scope.proof !== _deviceProof ||
      !document.getElementById(screen)?.classList.contains('show')) return;
  if (_cmdPending(CMD_BOT_ID)) {
    CMD_LIST = [];
    _botCommandControls(false);
    txt('cmdList', errHtml('Список временно недоступен. Повторите позже.', retryCall('loadBotCommands')));
    return;
  }
  const read = _botStartRead(screen, CMD_BOT_ID);
  read.scope = scope; read.rev = STACK_REV;
  window.closeCmdModal?.();
  CMD_LIST = [];
  _botCommandControls(false);
  txt('cmdList', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/bot/'+read.botId+'/commands',
      {editorScope:scope, editorActive:()=>_cmdCurrent(read)});
    if (!_cmdCurrent(read)) return;
    if (!Array.isArray(d.commands) || !d.commands.every(c=>typeof c?.command === 'string' && typeof c.description === 'string'))
      throw Error('Сервер не вернул список команд');
    read.commands = CMD_LIST = d.commands;
    txt('cmdList', d.commands.length ? d.commands.map((c,i)=>`
      <div class="row">
        <div class="row-body">
          <div class="row-name">/${esc(c.command)}</div>
          <div class="row-val">${esc(c.description)}</div>
        </div>
        <div class="row-right"><button class="btn btn-d" style="padding:8px 14px;min-width:44px;min-height:44px;font-size:var(--fs-sm)" data-bot-cmd-delete onclick="confirmBotCommandRemoval(${i})" aria-label="Удалить команду /${esc(c.command)}">✕</button></div>
      </div>
    `).join('') : empty('⌨️','Нет команд','Добавьте первую команду'));
    _botCommandControls(true);
  } catch(e) {
    if (_cmdFailure(read)) txt('cmdList', errHtml(errRu(e), retryCall('loadBotCommands')));
  }
}

async function clearBotCommands() {
  await confirmBotCommandRemoval(null);
}

function _cmdFailure(read) {
  if (!_cmdCurrent(read)) return;
  read.commands = null; CMD_LIST = [];
  window.closeCmdModal?.();
  _botCommandControls(false);
  return true;
}
async function _cmdWrite(read, commands, active) {
  if (_cmdPending(read.botId)) throw Error('Список временно недоступен');
  _cmdWrites.add(read);
  try {
    const r = await api('/api/miniapp/bot/'+read.botId+'/commands', {method:'PUT', body:JSON.stringify({commands}),
      editorScope:read.scope, editorActive:active, noAuthReplay:true});
    if (r?.ok !== true) throw Error('Результат не подтверждён');
  } finally { _cmdWrites.delete(read); }
}
async function confirmBotCommandRemoval(index) {
  const read = _cmdReady();
  if (!read) return;
  const {commands} = read, n = commands.length;
  const clear = index === null, cmd = clear ? null : commands[index];
  if (!n || (!clear && !cmd)) return;
  const message = clear
    ? 'Удалить все ' + n + ' ' + plural(n, 'команду', 'команды', 'команд') + ' бота?\n\nМеню команд у бота в Telegram опустеет.'
    : 'Удалить команду /' + cmd.command + '?';
  read.mutating = true;
  _botCommandControls(false);
  try {
    if (!await askConfirm(message) || !_cmdCurrent(read)) return;
    const remaining = clear ? [] : commands.filter((_,i) => i !== index);
    await _cmdWrite(read, remaining, ()=>_cmdCurrent(read));
    if (!_cmdCurrent(read)) return;
    toast(clear ? '🗑 Все команды удалены' : '🗑 Команда /'+cmd.command+' удалена');
    await loadBotCommands();
  } catch(e) {
    if (_cmdFailure(read)) txt('cmdList', errHtml(errRu(e), retryCall('loadBotCommands')));
  } finally {
    read.mutating = false;
    if (_cmdCurrent(read)) _botCommandControls(!!read.commands);
  }
}

let _botStatsView;
function botStatsScopeChanged(scope) {
  _cmdRetire(scope);
  retireBotDetailProof(scope);
  globalThis.checkBotSubscriberProof?.(scope);
  globalThis.botCatalogScopeChanged?.(scope);
  const view = _botStatsView;
  if (!view || view.scope === scope && scope.proof === _deviceProof) return;
  botStatsCloseView(true);
}
function botStatsCloseView(changed = false) {
  const view = _botStatsView;
  if (!view) return;
  _botStatsView = null;
  view.life.abort();
  BSTATS_BOT_ID = null; BSTATS_BOT_NAME = ''; BSTATS_SUBS = 0;
  window._bstatsLast = null;
  txt('bstats-title', '📊 Статистика бота');
  txt('bstatsChart', ''); txt('bstatsDetails', '');
  txt('bstatsGrid', changed ? '<p>Сеанс изменился. Откройте статистику заново из карточки бота.</p>' : '');
}
function botStatsViewCurrent(view) {
  const scope = _editorAuth();
  botStatsScopeChanged(scope);
  return !!view && _botStatsView === view && view.scope === scope && STACK.includes('s-botstats');
}
function botStatsViewActive() {
  return botStatsViewCurrent(_botStatsView) &&
    document.getElementById('s-botstats')?.classList.contains('show');
}

async function openBotStats(botId, botName) {
  const scope = _editorAuth();
  botStatsScopeChanged(scope);
  if (!scope?.proof || !scope.token || scope.proof !== _deviceProof) {
    toast('Сеанс изменился. Откройте приложение заново.'); return;
  }
  _botStatsView?.life.abort();
  const view = _botStatsView = {scope, life:new AbortController()};
  const sync = () => botStatsScopeChanged(_editorAuth());
  const opts = {signal:view.life.signal};
  ['focus','pageshow','storage'].forEach(event => window.addEventListener(event, sync, opts));
  document.addEventListener('visibilitychange', sync, opts);
  BSTATS_SUBS = 0;
  window._bstatsLast = null;
  BSTATS_BOT_ID = botId;
  BSTATS_BOT_NAME = botName || '';
  txt('bstats-title', '📊 ' + esc(botName || 'Статистика бота'));
  push('s-botstats');
  txt('bstatsGrid', '<div class="spin-wrap" style="grid-column:1/-1"><div class="spin"></div></div>');
  txt('bstatsChart', '');
  txt('bstatsDetails', '');
  try {
    const d = await api('/api/miniapp/bot/'+botId+'/stats', {editorScope:scope, editorActive:()=>botStatsViewCurrent(view)});
    if (!botStatsViewCurrent(view)) return;
    // Четырнадцать чисел, из которых не нажималось ни одно: «Воронок 3» — а
    // каких, «Рассылок 12» — а чем кончились. Каждое число ведёт туда, где
    // стоит то, что оно посчитало.
    const kpis = [
      {v:num(d.aud_total),l:'Аудитория',go:'bstatsGo("subs")'},
      {v:'+'+num(d.aud_today),l:'Новых за 24ч',go:'bstatsGo("subs")'},
      {v:num(d.broadcasts_total),l:'Рассылок',go:'bstatsGo("bcast")'},
      {v:num(d.broadcasts_sent),l:'Отправлено',go:'bstatsGo("bcast")'},
      {v:num(d.active_replies),l:'Авто-ответов',go:'bstatsGo("ar")'},
      {v:num(d.active_funnels),l:'Воронок',go:'bstatsGo("funnels")'},
      {v:num(d.relay_sessions),l:'Диалогов',go:'bstatsGo("relay")'},
      {v:num(d.funnel_users),l:'В воронках',go:'bstatsGo("funnels")'},
    ];
    txt('bstatsGrid', kpis.map(k=>`<div class="card" style="text-align:center;cursor:pointer" onclick='${k.go}' role="button" tabindex="0"><div style="font-size:22px;font-weight:700">${k.v}</div><div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${k.l} ›</div></div>`).join(''));
    // Draw simple bar chart for daily growth
    const daily = d.daily_growth||[];
    if (daily.length) {
      const maxC = Math.max(...daily.map(d2=>d2.count),1);
      const bars = daily.map(d2=>{
        const h = Math.max(4, Math.round(d2.count/maxC*60));
        // ММ-ДД читалось как «10-05»: в русской записи это пятое октября,
        // а выглядело как десятое мая. Переворачиваем в ДД.ММ.
        const date = d2.date.slice(8,10) + '.' + d2.date.slice(5,7);
        return `<div style="display:flex;flex-direction:column;align-items:center;gap:3px;flex:1">
          <div style="font-size:var(--fs-xs);color:var(--hint)">${num(d2.count)}</div>
          <div style="width:100%;height:${h}px;background:#7c3aed;border-radius:3px"></div>
          <div style="font-size:var(--fs-xs);color:var(--hint)">${date}</div>
        </div>`;
      }).join('');
      txt('bstatsChart', `<div style="display:flex;align-items:flex-end;gap:4px;height:80px">${bars}</div>`);
    } else {
      txt('bstatsChart', '<div class="empty-inline">Пока не из чего строить график: нужны хотя бы сутки с новыми подписчиками</div>');
    }
    const compl = d.funnel_total_subs ? Math.round(d.funnel_completed/d.funnel_total_subs*100) : 0;
    const dRow = (name, val, go) => `<div class="li tap" onclick='${go}' role="button" tabindex="0">
      <div class="li-body"><div class="li-name">${name}</div></div>
      <div class="li-right">${val}</div><span class="chev">›</span></div>`;
    txt('bstatsDetails',
      dRow('Входящих сообщений', num(d.msg_in), 'bstatsGo("relay")')
      + dRow('Исходящих сообщений', num(d.msg_out), 'bstatsGo("relay")')
      + dRow('Новых диалогов за 24ч', num(d.relay_today), 'bstatsGo("relay")')
      + dRow('Завершили воронку', num(d.funnel_completed)+' ('+compl+'%)', 'bstatsGo("funnels")')
      + dRow('Покинули воронку', num(d.funnel_dropped||0), 'bstatsGo("funnels")')
      + dRow('Рост за 7 дней', '+'+num(d.aud_week), 'bstatsGo("subs")')
      + '<div style="margin-top:10px"><button class="btn btn-s" style="width:100%" onclick="botStatsCopy()">📋 Скопировать сводку</button></div>');
    BSTATS_SUBS = d.aud_total||0;
    window._bstatsLast = d;
  } catch(e) {
    if (!botStatsViewCurrent(view)) return;
    txt('bstatsChart', ''); txt('bstatsDetails', '');
    txt('bstatsGrid', `<div style="grid-column:1/-1">${errHtml(errRu(e), retryCall('openBotStats', botId, botName))}</div>`);
  }
}

// Сводка статистики бота текстом — переслать или вставить в отчёт, не
// переписывая цифры с экрана. Как «Скопировать сводку» в дашборде.
function botStatsText(d, name) {
  d = d || {};
  const compl = d.funnel_total_subs ? Math.round(d.funnel_completed / d.funnel_total_subs * 100) : 0;
  return [
    '📊 Статистика бота' + (name ? ' ' + name : ''),
    '',
    '👥 Аудитория: ' + num(d.aud_total || 0),
    '➕ Новых за 24ч: ' + num(d.aud_today || 0),
    '📈 Рост за 7 дней: +' + num(d.aud_week || 0),
    '📢 Рассылок: ' + num(d.broadcasts_total || 0) + ' · отправлено ' + num(d.broadcasts_sent || 0),
    '💬 Диалогов: ' + num(d.relay_sessions || 0) + ' · входящих ' + num(d.msg_in || 0) + ' · исходящих ' + num(d.msg_out || 0),
    '🔄 Воронок: ' + num(d.active_funnels || 0) + ' · в них ' + num(d.funnel_users || 0) +
      ' · завершили ' + num(d.funnel_completed || 0) + ' (' + compl + '%)',
    '🤖 Авто-ответов: ' + num(d.active_replies || 0),
  ].join('\n');
}

function botStatsCopy() {
  const d = window._bstatsLast;
  if (!botStatsViewActive() || !d) {
    toast('⚠️ Статистика ещё не загружена'); return;
  }
  copyToClipboard(botStatsText(d, BSTATS_BOT_NAME), '📋 Сводка статистики скопирована');
}

// SEO-пульс бота: проверка как «🔍 SEO» в боте и история с тем, что изменилось.
async function botSeoPulse(botId) {
  try { (await import('/miniapp/seo_pulse.js')).openSeoPulse(botId); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось открыть SEO-пульс')); }
}

// Применить рекомендацию по переоптимизации бота (имя/краткое описание) в один клик
async function applyBotSeo(botId, btn) {
  if (!await askConfirm('Применить рекомендацию (имя/краткое описание) к боту?')) return;
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await api('/api/miniapp/seo/apply_bot', {method:'POST', body:JSON.stringify({bot_id:botId})});
    const parts = r.applied||[];
    const errs = (r.errors||[]).join('; ');
    // «⚠️ без изменений» читалось как сбой, хотя бот уже совпадал с рекомендацией.
    toast(parts.length ? ('✅ Применено: '+parts.join(', ')+(errs?(' · ошибки: '+errs):''))
      : (errs ? ('⚠️ Не применилось: '+errs) : 'ℹ️ Менять нечего: бот уже совпадает с рекомендацией'));
    openSeo();
  } catch(e) {
    toast('⚠️ '+errRu(e,'Не удалось применить рекомендацию'));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Применить'; }
  }
}


// Снять поиск по подписчикам одним нажатием из пустого состояния.
function bsSearchClear() {
  const el = document.getElementById('bsSearch');
  if (el) el.value = '';
  BS_Q = '';
  BS_OFFSET = 0;
  loadBotSubs(false);
}
