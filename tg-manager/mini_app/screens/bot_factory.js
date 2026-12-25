// Фабрика ботов: сборка бота по шаблону и её отправка.
//
// Вынесено из index.html без изменения поведения. Обычный классический
// скрипт, грузится после основного блока и делит с ним глобальную область.

// Фабрика забывала всё между запусками: режим («создать новых» / «по
// токену»), сколько ботов на аккаунт и как их называть. Владелец, который
// всегда добавляет по токену, каждый раз переключал режим заново.
function _bfRestorePrefs() {
  const p = (typeof loadFormPrefs === 'function') ? (loadFormPrefs('bot_factory') || {}) : {};
  if (p.mode === 'new' || p.mode === 'token') _BF_MODE = p.mode;
  const cnt = document.getElementById('bfCount');
  const c = Number(p.count);
  if (cnt && Number.isInteger(c) && c >= 1 && c <= 10) cnt.value = String(c);
  const nm = document.getElementById('bfNameMode');
  if (nm && (p.name_mode === 'keywords' || p.name_mode === 'num')) nm.value = p.name_mode;
}
function _bfSavePrefs(extra) {
  if (typeof saveFormPrefs === 'function') saveFormPrefs('bot_factory', Object.assign({ mode: _BF_MODE }, extra || {}));
}
function _bfBotsWord(n) { return plural(n, 'бот', 'бота', 'ботов'); }

const _BF_ACCOUNT_PAGE_SIZE = 200;
let _bfReadGeneration = 0;
let _bfReceiptPromise;
let _bfReceiptInit;
let _bfTokenPending = false;
let _bfAccountSelection = new Set();
const _bfEl = id => document.getElementById(id);
const _bfId = value => /^[1-9]\d{0,18}$/.test(String(value ?? ''));
const _bfActive = () => STACK.at(-1) === 's-botfactory';
const _bfAccounts = (selector='#bfAccts .ca-acc-cb:checked') => [...document.querySelectorAll(selector)]
  .filter(cb=>!cb.disabled && _bfId(cb.value));

function _bfShowError(text) {
  const errEl = _bfEl('bfErr');
  errEl.textContent = text;
  errEl.style.display = text ? 'block' : 'none';
}
function _bfAdjustMode() {
  const tokenMode = _BF_MODE === 'token';
  for (const id of ['bfUsername','bfSuffix','bfPreview']) {
    const field = _bfEl(id)?.closest('.field');
    if (field) field.hidden = tokenMode;
  }
  const name = _bfEl('bfName');
  const label = name?.closest('.field')?.querySelector('label');
  const note = name?.closest('.field')?.querySelector('.field-note');
  if (label) label.textContent = tokenMode ? 'Имя бота в Telegram' : 'Имя бота (поддерживает спинтакс)';
  if (note) note.textContent = tokenMode ? 'Telegram получит это имя как написано, без подстановок.'
    : 'Первое слово = имя бота в Telegram. Спинтакс генерирует варианты.';
  if (name) name.placeholder=tokenMode?'Например, Мой ассистент':'{Мой Ассистент|Мой Помощник}';
  const placeholders=tokenMode?['Описание бота','Краткое описание бота']
    :['{Ваш ассистент|Помощник для бизнеса}','{Ассистент|Помощник}'];
  ['bfDesc','bfShortDesc'].forEach((id,i)=>{ const field=_bfEl(id); if (field) field.placeholder=placeholders[i]; });
  for (const [id,active] of [['bfModeNewBtn',!tokenMode],['bfModeTokenBtn',tokenMode]]) {
    _bfEl(id)?.setAttribute('aria-pressed',String(active));
  }
  if (_bfTokenPending) _bfEl('bfBtn').textContent = '⏳ Подключение…';
}

async function _bfLoadAccounts(generation) {
  const host = _bfEl('bfAccts');
  host.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const data = await api('/api/miniapp/accounts?filter=active&limit='+_BF_ACCOUNT_PAGE_SIZE);
    if (generation!==_bfReadGeneration) return;
    const rows = listOf(data,'accounts');
    const active = rows.filter(a=>a.is_active && _bfId(a.id));
    const page = data?.page;
    const total = page?.filtered_total;
    let scope = '';
    if (page?.has_more === true) {
      scope = active.length && Number.isSafeInteger(total) && total>rows.length
        ? 'Показано '+num(active.length)+' из '+num(total)+'.'
        : 'Список неполный.';
    } else if (rows.length>=_BF_ACCOUNT_PAGE_SIZE && !(page?.has_more===false && total===rows.length)) {
      scope = 'Полнота списка не подтверждена.';
    }
    const notice = scope ? '<div class="field-note" role="status">'+esc(scope+' Выбор действует только в этом списке.')+'</div>' : '';
    if (!active.length) {
      host.innerHTML = notice || '<div class="empty-inline">Нет активных аккаунтов</div>';
      return;
    }
    host.innerHTML=notice+active.map(a=>{
      const state = String(a.acc_status || 'ok').toLowerCase();
      const owned = Number(a.bots_owned ?? 0);
      const remaining = Math.max(0,BOTFATHER_BOT_CAP-owned);
      const dead = _ACC_DEAD.has(state) || a.has_session === false;
      const blocked = dead || remaining<=0;
      const reason = a.has_session===false ? 'Нет сессии' : dead ? accRu(state) :
        remaining<=0 ? 'Достигнут лимит @BotFather' : 'Мест по текущему списку: '+num(remaining);
      const name = [a.first_name,a.phone].filter(Boolean).join(' · ') || '#'+a.id;
      return `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 0">
        <input type="checkbox" class="ca-acc-cb" value="${esc(a.id)}" data-remaining="${esc(remaining)}" ${blocked?'disabled':''} ${!blocked&&_bfAccountSelection.has(String(a.id))?'checked':''}>
        <span>${esc(name)}<small style="display:block;color:var(--hint)">${esc(reason)}</small></span></label>`;
    }).join('');
  } catch(e) {
    if (generation===_bfReadGeneration) host.innerHTML=errHtml(errRu(e),'openBotFactory()');
  }
}

async function _bfLoadEcosystems(generation) {
  const sel = _bfEl('bfEcosystem');
  const previous = _bfId(sel.value) ? sel.value : '';
  sel.disabled=true;
  sel.dataset.bfLoading='1';
  try {
    const data = await api('/api/miniapp/ecosystems?limit=300');
    if (generation!==_bfReadGeneration) return;
    const options=listOf(data,'ecosystems').filter(e=>_bfId(e.id));
    const unavailable=previous&&!options.some(e=>String(e.id)===previous);
    // Список обрезан потолком запроса (300). Молчаливая обрезка здесь дороже
    // обычного: владелец листает выпадашку, не находит экосистему и решает,
    // что она удалена, — а она просто не поместилась. Число всего набора
    // ручка отдаёт сама (page.total).
    const _ecoTotal=Number(data&&data.page&&data.page.total);
    const _ecoCut=Number.isFinite(_ecoTotal)&&_ecoTotal>options.length;
    sel.innerHTML='<option value="">Не привязывать</option>'+
      (unavailable?`<option value="${esc(previous)}" data-unavailable="1">Прежняя экосистема недоступна</option>`:'')+
      options.map(e=>`<option value="${esc(e.id)}">${esc(e.name||'Экосистема #'+e.id)}</option>`).join('')+
      (_ecoCut?`<option value="" disabled>Показаны первые ${options.length} из ${_ecoTotal} — остальные привяжете в карточке бота</option>`:'');
    sel.value=previous;
  } catch(e) {
    if (generation!==_bfReadGeneration) return;
    sel.innerHTML='<option value="">Не привязывать</option>'+
      (previous?`<option value="${esc(previous)}" data-unavailable="1">Не удалось проверить выбранную экосистему</option>`:'')+
      '<option value="" disabled>Экосистемы не загрузились</option>';
    sel.value=previous;
  } finally {
    if (generation===_bfReadGeneration) {
      sel.disabled=false;
      delete sel.dataset.bfLoading;
    }
  }
}

function _bfEnsureReceipt() {
  if (!_bfReceiptPromise) {
    _bfReceiptPromise=Promise.resolve().then(()=>_bfReceiptInit?.())
      .then(()=>_bfEl('bfReceipt').factoryReceipt)
      .finally(()=>{_bfReceiptPromise=null;});
  }
  return _bfReceiptPromise;
}

async function openBotFactory() {
  _bfReceiptInit=()=>initFactoryReceipt('bfReceipt',body=>api('/api/miniapp/bot_factory/create_new',{method:'POST',body:JSON.stringify(body)}));
  // Повторный вызов после создания — обновление на месте: настройки, что
  // владелец только что выставил, не перетираем сохранёнными.
  const refresh = STACK.length && STACK[STACK.length - 1] === 's-botfactory';
  const host = _bfEl('bfAccts');
  if (host.querySelector('.ca-acc-cb')) _bfAccountSelection=new Set(_bfAccounts().map(cb=>cb.value));
  const generation=++_bfReadGeneration;
  push('s-botfactory');
  if (!refresh) _bfRestorePrefs();
  const submit=_bfEl('bfBtn');
  // Opt out of the delegated 1.2 s cosmetic lock: it could unlock a pending
  // write or leave this button disabled forever after a mode switch.
  submit.dataset.waiting='factory';
  submit.disabled=_bfTokenPending;
  txt('botFactoryStats','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('botFactoryRecent','');
  bfSetMode(_BF_MODE);
  for (const id of ['bfModeNewBtn','bfModeTokenBtn']) {
    const button=_bfEl(id);
    if (button && !button.dataset.bfUiMode) {
      button.dataset.bfUiMode='1';
      button.dataset.waiting='factory';
      button.addEventListener('click',()=>{
        _bfShowError('');
        _bfAdjustMode();
      });
    }
  }
  _bfAdjustMode();
  await Promise.all([
    _bfEnsureReceipt().catch(()=>{}),
    _bfLoadAccounts(generation),_bfLoadEcosystems(generation),_bfLoadRecent(generation),
  ]);
}

async function _bfLoadRecent(generation) {
  try {
    const d = await api('/api/miniapp/bot_factory');
    if (generation !== _bfReadGeneration) return;
    txt('botFactoryStats',`
      <div class="kpi-card"><div class="kpi-val">${d.total||0}</div><div class="kpi-lbl">Всего ботов</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.active,'green')}">${d.active||0}</div><div class="kpi-lbl">Активных</div></div>
    `);
    { const _v=`${d.total||0} ${_bfBotsWord(d.total||0)} · ${d.active||0} ${plural(d.active||0,'активный','активных','активных')}`;
      txt('m-botfactory-val',_v); txt('m-botfactory-val-2',_v); }
    const recent = Array.isArray(d.recent) ? d.recent.filter(b=>_bfId(b.bot_id)) : [];
    // Созданный бот открывается тапом: строка была просто текстом, и к
    // только что собранному боту шли через общий список ботов.
    txt('botFactoryRecent', recent.length ? recent.map(b=>`
      <div class="row tap" onclick="openBot(${Number(b.bot_id)})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click()}" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-green-16)">${b.is_active?'🟢':'🔴'}</div>
        <div class="row-body">
          <div class="row-name">@${esc(b.username||b.first_name||b.bot_id)}</div>
          <div class="row-val">${(b.added_at||b.created_at)?new Date(b.added_at||b.created_at).toLocaleDateString('ru-RU'):''}</div>
        </div>
        <span class="chev">›</span>
      </div>
    `).join('') : empty('🤖','Нет ботов','Добавьте первого бота'));
  } catch(e) {
    if (generation !== _bfReadGeneration) return;
    txt('botFactoryStats','');
    txt('botFactoryRecent', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openBotFactory')}));
  }
}

async function submitBotFactory() {
  if (!_bfActive() || _bfTokenPending || _bfEl('bfBtn').disabled) return;
  const generation=_bfReadGeneration, mode=_BF_MODE;
  const token = document.getElementById('bfToken').value.trim();
  const name = document.getElementById('bfName').value.trim();
  const username = document.getElementById('bfUsername').value.trim();
  const desc = document.getElementById('bfDesc').value.trim();
  const shortDesc = document.getElementById('bfShortDesc').value.trim();
  const ecosystemId = document.getElementById('bfEcosystem').value;
  const btn = document.getElementById('bfBtn');
  const current=()=>_bfActive() && generation===_bfReadGeneration && mode===_BF_MODE;
  const showError=text=>{ if (current()) _bfShowError(text); };
  showError('');
  if (!name) { showError(mode==='new'?'Введите имя бота (можно спинтакс)':'Введите имя, которое увидят в Telegram'); _bfEl('bfName').focus(); return; }
  const ec=_bfEl('bfEcosystem');
  if (ec.dataset.bfLoading) { showError('Дождитесь проверки списка экосистем.'); return; }
  if (ecosystemId && (!_bfId(ecosystemId) || ec.selectedOptions?.[0]?.dataset.unavailable)) {
    showError('Выберите доступную экосистему или «Не привязывать».');
    const details=ec.closest('details');
    if (details) details.open=true;
    ec.focus();
    return;
  }
  const limit=mode==='new' ? {username:32,desc:4096,shortDesc:2048} : {username:Infinity,desc:512,shortDesc:120};
  const long=Object.entries({bfName:[name,128,'Имя'],bfUsername:[username,limit.username,'Шаблон адреса'],
    bfDesc:[desc,limit.desc,'Описание'],bfShortDesc:[shortDesc,limit.shortDesc,'Краткое описание']})
    .find(([,args])=>[...args[0]].length>args[1]);
  if (long) {
    const [id,[,max,label]]=long;
    showError(label+': не больше '+max+' символов.');
    const field=_bfEl(id);
    const details=field.closest('details');
    if (details) details.open=true;
    field.focus();
    return;
  }

  // РЕЖИМ «создать новых» — реальная операция через @BotFather (как в боте).
  if (mode === 'new') {
    const selected=_bfAccounts('#bfAccts .ca-acc-cb:checked');
    const accts=selected.map(cb=>Number(cb.value));
    if (accts.some(id=>!Number.isSafeInteger(id))) {
      showError('Не удалось прочитать номер аккаунта. Обновите список.');
      return;
    }
    const cnt = Number(document.getElementById('bfCount').value);
    if (!Number.isInteger(cnt) || cnt < 1 || cnt > 10) { showError('Укажите целое число ботов на аккаунт: от 1 до 10'); return; }
    if (!accts.length) { showError('Выберите аккаунт для @BotFather'); return; }
    if (selected.some(cb=>Number(cb.dataset.remaining)<cnt)) {
      showError('На одном из выбранных аккаунтов меньше свободных мест. Уменьшите количество или снимите его выбор.');
      _bfEl('bfCount').focus();
      return;
    }
    const total = accts.length * cnt;
    const bfNameMode = document.getElementById('bfNameMode')?.value || 'keywords';
    const payload = {
      account_ids: accts, count: cnt, name_template: name, uname_template: username, name_mode: bfNameMode,
      bot_username_suffix: document.getElementById('bfSuffix')?.value || 'bot',
      description: desc, short_description: shortDesc,
      ecosystem_id: ecosystemId || null,
    };
    const formState=()=>JSON.stringify([_bfAccounts().map(cb=>cb.value),
      ...['bfName','bfUsername','bfDesc','bfShortDesc','bfEcosystem','bfCount','bfNameMode','bfSuffix'].map(id=>_bfEl(id)?.value)]);
    const snapshot=formState();
    let receipt;
    try { receipt=_bfEl('bfReceipt').factoryReceipt || await _bfEnsureReceipt(); }
    catch(e) { showError('Не удалось подготовить проверку запуска. Обновите экран и повторите.'); return; }
    if (!current()) return;
    if (snapshot!==formState()) { showError('Настройки изменились. Нажмите запуск ещё раз.'); return; }
    if (!receipt) { showError('Проверка запуска недоступна. Обновите экран и повторите.'); return; }
    if (receipt.blocked()) return;
    await guardFactoryWrite(document.getElementById('s-botfactory'),{
      summary:`Создать ${total} ${_bfBotsWord(total)} через @BotFather? Аккаунтов: ${accts.length}. Боты появятся в Telegram.`,
      extra:()=>[current(),_BF_MODE],
      perform:()=>receipt.submit(payload),
      success:r=>{
      if (!r) return;
      receipt.acknowledge(r);
      _bfSavePrefs({count:cnt,name_mode:bfNameMode});
      tg.HapticFeedback?.notificationOccurred('success');
      const id=r.operation_id||r.op_id;
      toast(`🏭 В очереди: ${r.count || total} ${_bfBotsWord(r.count || total)} · #${id}`);
      if (id) pollOpResult(id,'Фабрика ботов');
      openBotFactory();
      },
      failure:e=>showError(errRu(e)),
      stale:()=>showError('Настройки изменились. Подтвердите заново.'),
    });
    return;
  }

  // По токену добавляется один готовый бот. Адрес сервер здесь не меняет.
  if (!token) { showError('Введите токен бота'); _bfEl('bfToken').focus(); return; }
  if (token.length>200 || !/^\d+:[A-Za-z0-9_-]{30,}$/.test(token)) {
    showError('Неверный формат токена. Вставьте токен из @BotFather.');
    _bfEl('bfToken').focus();
    return;
  }
  const tokenFields=['bfToken','bfName','bfDesc','bfShortDesc','bfEcosystem'];
  const original=tokenFields.map(id=>_bfEl(id).value);
  const clean=text=>String(text ?? '').replaceAll(token,'[токен скрыт]');
  _bfTokenPending=true;
  btn.disabled=true;
  btn.textContent='⏳ Подключение…';
  try {
    const r=await api('/api/miniapp/bot_factory/create',{method:'POST',body:JSON.stringify({
      token,name,description:desc,short_description:shortDesc,ecosystem_id:ecosystemId || null,
    })});
    if (r?.ok!==true || !_bfId(r.bot_id)) throw new Error('Сервер не подтвердил подключение бота.');
    const unchanged=tokenFields.every((id,i)=>_bfEl(id).value===original[i]);
    if (_bfEl('bfToken').value===original[0]) _bfEl('bfToken').value='';
    const warnings=Array.isArray(r.settings_warnings)?r.settings_warnings.map(clean):[];
    const applied=Array.isArray(r.applied_settings)?r.applied_settings.length:0;
    const bot=r.username ? '@'+clean(r.username) : '#'+r.bot_id;
    toast(r.already_exists?'ℹ️ Бот уже добавлен. Настройки не менялись.'
      : warnings.length ? 'Бот '+bot+' добавлен, часть настроек не подтверждена.'
      : '✅ Бот '+bot+' добавлен'+(applied?' · настроек применено: '+applied:''));
    if (current()) {
      if (warnings.length) showError(warnings.join(' · '));
      if (unchanged && !r.already_exists && !warnings.length) {
        for (const id of ['bfName','bfDesc','bfShortDesc']) _bfEl(id).value='';
      }
      tg.HapticFeedback?.notificationOccurred('success');
      void _bfLoadRecent(generation);
    }
  } catch(e) {
    showError(clean(errRu(e)));
    if (current()) tg.HapticFeedback?.notificationOccurred('error');
  } finally {
    _bfTokenPending=false;
    btn.disabled=false;
    if (_bfActive()) {
      bfSetMode(_BF_MODE);
      _bfAdjustMode();
    }
  }
}
