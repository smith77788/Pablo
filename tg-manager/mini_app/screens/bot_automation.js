// Правила автоматизации бота: «когда случилось X — сделать Y».
// Раньше заводились только в боте (CRM → Автоматизация); исполняет их
// auto_responder для каждого подключённого бота. Ответ сервера рисуется
// только в том входе и на том экране, где его запросили. Функций три, а
// состояние живёт в window.__botAuto: каждое имя функции и каждая строка
// верхнего уровня остаются в странице первого открытия, а её бюджет почти
// исчерпан (tests/test_miniapp_lazy.py).

async function openBotAutomation(botId) {
  const id = Number(botId);
  if (!Number.isSafeInteger(id) || id <= 0) { toast('Выберите бота в списке'); return; }
  let screen = document.getElementById('s-bot-automation');
  if (!screen) {
    screen = document.createElement('div');
    screen.id = 's-bot-automation';
    screen.className = 'screen';
    screen.innerHTML = '<div class="hdr"><button type="button" class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title">Автоматизация</div></div><div class="sub-sb" id="bot-automation-body" aria-live="polite"></div>';
    document.body.appendChild(screen);
  }
  const body = document.getElementById('bot-automation-body');
  const state = window.__botAuto = {botId:id, scope:_editorAuth(), data:null, busy:new Set()};
  state.current = () => window.__botAuto === state && !!state.scope && state.scope === _editorAuth() &&
    !!document.getElementById('s-bot-automation')?.classList.contains('show');
  body.innerHTML = UI.skeleton(3);
  if (!screen.classList.contains('show')) push('s-bot-automation');
  try {
    const data = await api('/api/miniapp/bot/'+id+'/automation', {editorScope:state.scope, editorActive:state.current});
    if (!state.current()) return;
    state.data = data;
    botAutoRender();
  } catch(error) {
    if (!state.current()) return;
    body.innerHTML = UI.alert({severity:'high', title:'Не удалось загрузить правила', detail:errRu(error),
      buttonHtml:UI.button('Повторить', 'openBotAutomation', id)});
  }
}

function botAutoRender(syncOnly) {
  const state = window.__botAuto, data = state?.data;
  if (!data) return;
  // Незнакомый ключ называется как есть, но ОТСУТСТВИЕ ключа — это «не
  // указано», а не слово «undefined» на экране: живой обход читал строку
  // «Когда: undefined / Что сделать: undefined» как название правила.
  const label = (list, key, blank) => {
    const k = oneOf(key);
    if (!k) return blank || 'не указано';
    return (list || []).find(item => item.key === k)?.label || k;
  };
  if (!syncOnly) {
    const bot = data.bot || {}, rules = data.rules || [];
    const title = bot.username ? '@' + bot.username : (bot.first_name || 'Бот #' + state.botId);
    const btn = (text, kind, id, arg) => '<button type="button" class="btn btn-s" style="min-height:40px" onclick="' +
      UI.call('botAutoDo', kind, id, arg) + '"' + (state.busy.has(id) ? ' disabled' : '') + '>' + text + '</button>';
    const ruleHtml = rule => {
      let value = String(rule.action_value || '');
      if (rule.action_type === 'subscribe_funnel') {
        value = (data.funnels || []).find(f => String(f.id) === value)?.name || 'цепочка удалена';
      } else if (value.length > 120) value = value.slice(0, 120) + '…';
      return '<div class="li" style="cursor:default;align-items:flex-start"><div class="li-body">' +
        '<div class="li-name">' + UI.esc(rule.name || 'Правило #' + rule.id) + '</div>' +
        '<span class="badge ' + (rule.is_active ? 'b-gr">Работает' : 'b-gy">Выключено') + '</span>' +
        '<div class="li-sub">Когда: ' + UI.esc(label(data.triggers, rule.trigger_type, 'событие не указано')
          + (rule.trigger_value ? ': ' + rule.trigger_value : '')) + '</div>' +
        '<div class="li-sub">Что сделать: ' + UI.esc(label(data.actions, rule.action_type, 'действие не указано')
          + (value ? ': ' + value : '')) + '</div>' +
        '<div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">' +
        (data.can_edit || rule.is_active ? btn(rule.is_active ? 'Выключить' : 'Включить', 'active', rule.id, rule.is_active ? 0 : 1) : '') +
        (data.can_edit ? btn('Изменить', 'edit', rule.id, 0) : '') +
        btn('Удалить', 'delete', rule.id, 0) + '</div></div></div>';
    };
    const options = list => (list || []).map(item => '<option value="' + UI.esc(item.key) + '">' + UI.esc(item.label) + '</option>').join('');
    const funnels = (data.funnels || []).map(f => '<option value="' + Number(f.id) + '">' + UI.esc(f.name) + (f.is_active ? '' : ' (выключена)') + '</option>').join('');
    const plan = String(data.min_plan || '').replace(/^./, c => c.toUpperCase());
    const form = !data.can_edit
      // Сообщение про тариф без единой кнопки — тупик: владелец читает, что
      // нужен другой тариф, и ему некуда нажать. Ведём на экран тарифов.
      ? UI.alert({severity:'medium', title:'Новые правила — с тарифа ' + plan,
                  detail:'Созданные раньше правила можно выключить и удалить.',
                  buttonHtml: UI.button('Тарифы и оплата', 'openBilling')})
      // Правка правила места не занимает, поэтому при полном потолке форма
      // остаётся доступной для изменения — иначе «изменить» означало бы
      // «сперва удалить», то есть остаться без правила совсем.
      : (rules.length >= data.max_rules && !state.editing)
      ? UI.alert({severity:'medium', title:'У бота ' + data.max_rules + ' правил', detail:'Удалите лишние, чтобы добавить новое.'})
      : UI.block(state.editing ? 'Изменить правило' : 'Новое правило',
        '<div class="field"><label class="field-label" for="baTrigger">Когда</label>' +
        '<select id="baTrigger" class="inp" onchange="botAutoRender(1)">' + options(data.triggers) + '</select></div>' +
        '<div class="field" id="baTriggerValueField"><label class="field-label" for="baTriggerValue" id="baTriggerValueLabel"></label>' +
        '<input id="baTriggerValue" class="inp" maxlength="64" autocomplete="off"></div>' +
        '<div class="field"><label class="field-label" for="baAction">Что сделать</label>' +
        '<select id="baAction" class="inp" onchange="botAutoRender(1)">' + options(data.actions) + '</select></div>' +
        '<div class="field" id="baTextField"><label class="field-label" for="baText" id="baTextLabel"></label>' +
        '<textarea id="baText" class="inp" rows="3" maxlength="4096"></textarea></div>' +
        '<div class="field" id="baFunnelField"><label class="field-label" for="baFunnel">Цепочка</label>' +
        (funnels ? '<select id="baFunnel" class="inp">' + funnels + '</select>'
          : '<div class="field-note">У бота нет цепочек. Создайте её в разделе «Воронки».</div>') + '</div>' +
        '<div class="field"><label class="field-label" for="baName">Название (необязательно)</label>' +
        '<input id="baName" class="inp" maxlength="100" autocomplete="off"></div>' +
        '<button type="button" class="ui-btn" id="baSave" onclick="' +
          (state.editing ? UI.call('botAutoDo', 'save', state.editing, 0) : 'botAutoDo(\'create\',0,0)') + '">' +
          (state.editing ? 'Сохранить изменения' : 'Сохранить правило') + '</button>' +
        (state.editing ? UI.button('Отменить правку', 'botAutoCancelEdit') : '') +
        '<div id="baStatus" class="field-note" role="status"></div>');
    document.getElementById('bot-automation-body').innerHTML = UI.block(title,
      '<p>Правило срабатывает само: например, отправляет приветствие новому пользователю или ставит тег по ключевому слову.</p>' +
      UI.stats([{label:'Работает', value:rules.filter(r => r.is_active).length}, {label:'Всего правил', value:rules.length}])) +
      (rules.length ? UI.block('Правила', '<div class="lst">' + rules.map(ruleHtml).join('') + '</div>')
        : UI.empty('Правил пока нет. Добавьте первое ниже.')) + form;
  }
  const trigger = document.getElementById('baTrigger'), action = document.getElementById('baAction');
  if (!trigger || !action) return;
  const t = (data.triggers || []).find(x => x.key === trigger.value);
  const a = (data.actions || []).find(x => x.key === action.value);
  const funnel = action.value === 'subscribe_funnel', text = document.getElementById('baText');
  document.getElementById('baTriggerValueField').style.display = t?.value ? '' : 'none';
  document.getElementById('baTriggerValueLabel').textContent = t?.value || '';
  document.getElementById('baFunnelField').style.display = funnel ? '' : 'none';
  document.getElementById('baTextField').style.display = funnel ? 'none' : '';
  document.getElementById('baTextLabel').textContent = a?.value || '';
  text.maxLength = action.value === 'send_message' ? 4096 : 64;
  text.rows = action.value === 'send_message' ? 3 : 1;
  // Форму правки заполняем ОДИН раз на вход в режим: иначе каждая
  // перерисовка (смена события или действия) затирала бы то, что владелец
  // уже набрал.
  if (state.editing && state.editFill) {
    const r = (data.rules || []).find(x => x.id === state.editing);
    state.editFill = false;
    if (r) {
      trigger.value = r.trigger_type || trigger.value;
      action.value = r.action_type || action.value;
      document.getElementById('baTriggerValue').value = r.trigger_value || '';
      document.getElementById('baName').value = r.name || '';
      const fsel = document.getElementById('baFunnel');
      if (r.action_type === 'subscribe_funnel') { if (fsel) fsel.value = String(r.action_value || ''); }
      else text.value = r.action_value || '';
      botAutoRender(1);
    }
  }
}

// Выход из режима правки: форма снова заводит НОВОЕ правило, и это видно
// по её заголовку и кнопке, а не только по тому, что поля опустели.
function botAutoCancelEdit() {
  const state = window.__botAuto;
  if (!state || !state.editing) return;
  state.editing = 0;
  state.editFill = false;
  botAutoRender();
}

// kind: create — новое правило из формы; active — включить (arg 1) или
// выключить (arg 0); delete — удалить после подтверждения.
async function botAutoDo(kind, ruleId, arg) {
  const state = window.__botAuto, data = state?.data;
  if (!data || !state.current()) return;
  const key = kind === 'create' ? 'new' : Number(ruleId);
  const rule = (data.rules || []).find(r => r.id === key);
  if (state.busy.has(key) || (kind !== 'create' && !rule)) return;
  if (kind === 'edit') {
    // Открыть правило в форме: ничего не отправляем, пока владелец не
    // нажмёт «Сохранить изменения».
    state.editing = rule.id;
    state.editFill = true;
    botAutoRender();
    document.getElementById('baSave')?.scrollIntoView({block:'center'});
    return;
  }
  const base = '/api/miniapp/bot/' + state.botId + '/automation';
  const opts = {editorScope:state.scope, editorActive:state.current};
  state.busy.add(key);
  try {
    if (kind === 'create') {
      const action = document.getElementById('baAction').value;
      document.getElementById('baSave').disabled = true;
      document.getElementById('baStatus').textContent = 'Сохраняем правило…';
      const reply = await api(base, {...opts, method:'POST', body:JSON.stringify({
        trigger_type:document.getElementById('baTrigger').value,
        trigger_value:document.getElementById('baTriggerValue').value,
        action_type:action,
        action_value:action === 'subscribe_funnel' ? (document.getElementById('baFunnel')?.value || '') : document.getElementById('baText').value,
        name:document.getElementById('baName').value.trim()})});
      if (!state.current()) return;
      if (reply?.ok !== true || !reply.rule) throw new Error('Сервер не подтвердил правило. Обновите список.');
      data.rules = (data.rules || []).concat([reply.rule]);
      toast('Правило сохранено');
    } else if (kind === 'save') {
      const action = document.getElementById('baAction').value;
      document.getElementById('baSave').disabled = true;
      document.getElementById('baStatus').textContent = 'Сохраняем изменения…';
      const reply = await api(base + '/' + rule.id, {...opts, method:'POST', body:JSON.stringify({
        trigger_type:document.getElementById('baTrigger').value,
        trigger_value:document.getElementById('baTriggerValue').value,
        action_type:action,
        action_value:action === 'subscribe_funnel' ? (document.getElementById('baFunnel')?.value || '') : document.getElementById('baText').value,
        name:document.getElementById('baName').value.trim()})});
      if (!state.current()) return;
      if (reply?.ok !== true || !reply.rule) throw new Error('Сервер не подтвердил изменение. Обновите список.');
      // Рисуем то, что ВЕРНУЛ сервер: обрезанное название или подчищенное
      // значение иначе остались бы на экране в том виде, в каком их набрали.
      data.rules = (data.rules || []).map(r => r.id === reply.rule.id ? reply.rule : r);
      state.editing = 0;
      state.editFill = false;
      toast('Правило изменено');
    } else if (kind === 'active') {
      botAutoRender();
      const reply = await api(base + '/' + rule.id + '/active', {...opts, method:'POST', body:JSON.stringify({active:!!arg})});
      if (!state.current()) return;
      if (reply?.ok !== true || reply.is_active !== !!arg) throw new Error('Сервер не подтвердил изменение. Обновите список.');
      rule.is_active = reply.is_active;
    } else if (kind === 'delete') {
      if (!await askConfirm('Удалить правило «' + (rule.name || '#' + rule.id).slice(0, 80) + '»?') || !state.current()) return;
      botAutoRender();
      await api(base + '/' + rule.id, {...opts, method:'DELETE'});
      if (!state.current()) return;
      data.rules = data.rules.filter(r => r.id !== rule.id);
      toast('Правило удалено');
    }
  } catch(error) {
    if (!state.current()) return;
    const status = (kind === 'create' || kind === 'save') && document.getElementById('baStatus');
    if (status) status.textContent = errRu(error, 'Правило не сохранено. Повторите.');
    else toast(errRu(error, 'Не удалось изменить правило'));
    if (kind === 'create' || kind === 'save') return;
  } finally {
    state.busy.delete(key);
    const save = document.getElementById('baSave');
    if (save && window.__botAuto === state) save.disabled = false;
  }
  if (state.current()) botAutoRender();
}

// «Что пишут боту»: самые частые слова в сообщениях подписчиков (keyword_stats
// копит auto_responder). Раньше — только в боте (SEO → Ключевые слова).
// Сколько слов уходит в буфер: описание бота — 120 знаков, ответы длиннее,
// но список из сотни слов в них не вставляют. Потолок назван на кнопке.
const BOT_WORDS_COPY_MAX = 30;
let _BW_WORDS = [];
function _bwCopyCount() { return Math.min(_BW_WORDS.length, BOT_WORDS_COPY_MAX); }
// Копировать одно слово по касанию строки: его ищут в переписке руками.
async function botWordsCopy() {
  const list = _BW_WORDS.slice(0, BOT_WORDS_COPY_MAX);
  if (!list.length) { toast('Пока нечего копировать'); return; }
  await copyToClipboard(list.join(', '), 'Слова скопированы');
}

async function openBotWords(botId) {
  const id = Number(botId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  let screen = document.getElementById('s-bot-words');
  if (!screen) {
    screen = document.createElement('div');
    screen.id = 's-bot-words';
    screen.className = 'screen';
    screen.innerHTML = '<div class="hdr"><button type="button" class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title">Что пишут боту</div></div><div class="sub-sb" id="bot-words-body" aria-live="polite"></div>';
    document.body.appendChild(screen);
  }
  const body = document.getElementById('bot-words-body'), scope = _editorAuth();
  const token = body.dataset.token = String(Date.now()) + ':' + id;
  const current = () => body.dataset.token === token && scope === _editorAuth() && screen.classList.contains('show');
  body.innerHTML = UI.skeleton(2);
  if (!screen.classList.contains('show')) push('s-bot-words');
  try {
    const d = await api('/api/miniapp/bot/' + id + '/words', {editorScope:scope, editorActive:current});
    if (!current()) return;
    const title = d.bot?.username ? '@' + d.bot.username : (d.bot?.first_name || 'Бот #' + id);
    if (d.locked) {
      body.innerHTML = UI.alert({severity:'medium', title:'Доступно с тарифа ' + String(d.min_plan || '').replace(/^./, c => c.toUpperCase()),
        detail:'Слова подписчиков копятся и сейчас, откроются после смены тарифа.',
        buttonHtml: UI.button('Тарифы и оплата', 'openBilling')});
      return;
    }
    const words = d.words || [], top = words[0]?.count || 1;
    // Экран советовал «добавьте популярные слова в описание бота», но сделать
    // с ними на экране было нечего: ни одной кнопки — владелец переписывал
    // слова глазами в другое окно. Список кладётся в буфер одной кнопкой, по
    // убыванию частоты и без чисел: его вставляют в описание и в ответы.
    _BW_WORDS = words.map(w => String(w && w.word || '')).filter(Boolean);
    body.innerHTML = UI.block(title,
      '<p>Самые частые слова в сообщениях подписчиков. Добавьте популярные в описание бота и ответы: так его легче найти и понять.</p>' +
      UI.stats([{label:'Разных слов', value:d.total_words}, {label:'Упоминаний', value:d.total_mentions}]) +
      (_BW_WORDS.length
        ? UI.button('📋 Скопировать ' + _bwCopyCount() + ' '
            + plural(_bwCopyCount(), 'слово', 'слова', 'слов'), 'botWordsCopy')
        : '')) +
      (words.length ? UI.block('Чаще всего', '<div class="lst">' + words.map(w =>
        '<div class="li" style="cursor:default"><div class="li-body"><div class="li-name">' + UI.esc(w.word) + '</div>' +
        '<div style="height:6px;border-radius:3px;background:var(--bg2);margin-top:6px"><div style="height:6px;border-radius:3px;background:var(--accent,#2481cc);width:' +
        Math.max(4, Math.round(w.count / top * 100)) + '%"></div></div></div><div class="li-sub">' + UI.num(w.count) + '</div></div>').join('') + '</div>')
        : UI.empty('Пока нет данных: слова копятся по мере сообщений подписчиков.'));
  } catch (error) {
    if (!current()) return;
    body.innerHTML = UI.alert({severity:'high', title:'Не удалось загрузить слова', detail:errRu(error),
      buttonHtml:UI.button('Повторить', 'openBotWords', id)});
  }
}
