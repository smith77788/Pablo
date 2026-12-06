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
  const c = parseInt(p.count, 10);
  if (cnt && c >= 1 && c <= 10) cnt.value = String(c);
  const nm = document.getElementById('bfNameMode');
  if (nm && (p.name_mode === 'keywords' || p.name_mode === 'num')) nm.value = p.name_mode;
}
function _bfSavePrefs(extra) {
  if (typeof saveFormPrefs === 'function') saveFormPrefs('bot_factory', Object.assign({ mode: _BF_MODE }, extra || {}));
}
function _bfBotsWord(n) { return plural(n, 'бот', 'бота', 'ботов'); }

async function openBotFactory() {
  initFactoryReceipt('bfReceipt',body=>api('/api/miniapp/bot_factory/create_new',{method:'POST',body:JSON.stringify(body)}));
  // Повторный вызов после создания — обновление на месте: настройки, что
  // владелец только что выставил, не перетираем сохранёнными.
  const refresh = STACK.length && STACK[STACK.length - 1] === 's-botfactory';
  push('s-botfactory');
  if (!refresh) _bfRestorePrefs();
  txt('botFactoryStats','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('botFactoryRecent','');
  bfSetMode(_BF_MODE);
  // Аккаунты для режима «создать новых»: каждый выбранный пишет @BotFather.
  _renderContactAccPicker('bfAccts', [], {botLimit: true});
  // Пока идёт запрос, в выпадашке висели экосистемы с ПРОШЛОГО открытия — и
  // бот привязывался к той, которую человек выбрал из устаревшего списка.
  { const _bfE = document.getElementById('bfEcosystem');
    if (_bfE) _bfE.innerHTML = '<option value="">Загрузка экосистем…</option>'; }
  // Load ecosystems
  try {
    const ecos = await api('/api/miniapp/ecosystems?limit=300');
    const sel = document.getElementById('bfEcosystem');
    // Раньше /api/miniapp/ecosystems отдавал МАССИВ, а здесь читали
    // ecos.ecosystems — у массива такого поля нет, выражение всегда давало [],
    // и в выпадашке навсегда оставалось одно «Не привязывать». С 25.11.2026
    // ручка отдаёт конверт страницы ({ecosystems, page}), поэтому читаем обе
    // формы одной дверью listOf — она и есть защита от следующей такой смены.
    const ecoList = listOf(ecos, 'ecosystems');
    sel.innerHTML = '<option value="">Не привязывать</option>' +
      ecoList.map(e=>`<option value="${e.id}">${esc(e.name||'Экосистема #'+e.id)}</option>`).join('');
  } catch(e) {
    const sel = document.getElementById('bfEcosystem');
    if (sel) sel.innerHTML = '<option value="">Не привязывать</option>'
      + '<option value="" disabled>⚠️ Экосистемы не загрузились</option>';
  }
  // Load stats and recent
  try {
    const d = await api('/api/miniapp/bot_factory');
    txt('botFactoryStats',`
      <div class="kpi-card"><div class="kpi-val">${d.total||0}</div><div class="kpi-lbl">Всего ботов</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.active,'green')}">${d.active||0}</div><div class="kpi-lbl">Активных</div></div>
    `);
    { const _v=`${d.total||0} ${_bfBotsWord(d.total||0)} · ${d.active||0} ${plural(d.active||0,'активный','активных','активных')}`;
      txt('m-botfactory-val',_v); txt('m-botfactory-val-2',_v); }
    const recent = d.recent||[];
    // Созданный бот открывается тапом: строка была просто текстом, и к
    // только что собранному боту шли через общий список ботов.
    txt('botFactoryRecent', recent.length ? recent.map(b=>`
      <div class="row tap" onclick="openBot(${Number(b.bot_id)})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-green-16)">${b.is_active?'🟢':'🔴'}</div>
        <div class="row-body">
          <div class="row-name">@${esc(b.username||b.first_name||b.bot_id)}</div>
          <div class="row-val">${(b.added_at||b.created_at)?new Date(b.added_at||b.created_at).toLocaleDateString('ru-RU'):''}</div>
        </div>
        <span class="chev">›</span>
      </div>
    `).join('') : empty('🤖','Нет ботов','Добавьте первого бота'));
  } catch(e) {
    txt('botFactoryStats','');
    txt('botFactoryRecent', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openBotFactory')}));
  }
}

async function submitBotFactory() {
  if (document.getElementById('bfBtn').disabled) return;
  const token = document.getElementById('bfToken').value.trim();
  const name = document.getElementById('bfName').value.trim();
  const username = document.getElementById('bfUsername').value.trim();
  const desc = document.getElementById('bfDesc').value.trim();
  const shortDesc = document.getElementById('bfShortDesc').value.trim();
  const ecosystemId = document.getElementById('bfEcosystem').value;
  const errEl = document.getElementById('bfErr');
  const btn = document.getElementById('bfBtn');
  const showError=text=>{errEl.textContent=text;errEl.style.display=text?'block':'none';};
  showError('');
  if (!name) { showError('Введите имя бота (можно спинтакс)'); return; }

  // РЕЖИМ «создать новых» — реальная операция через @BotFather (как в боте).
  if (_BF_MODE === 'new') {
    const receipt=document.getElementById('bfReceipt').factoryReceipt;
    if (!receipt || receipt.blocked()) return;
    const accts = [...document.querySelectorAll('#bfAccts .ca-acc-cb:checked')].map(cb => +cb.value);
    const cnt = Number(document.getElementById('bfCount').value);
    if (!Number.isInteger(cnt) || cnt < 1 || cnt > 10) { showError('Укажите целое число ботов на аккаунт: от 1 до 10'); return; }
    if (!accts.length) { showError('Выберите аккаунт для @BotFather'); return; }
    const total = accts.length * cnt;
    const bfNameMode = document.getElementById('bfNameMode')?.value || 'keywords';
    const payload = {
      account_ids: accts, count: cnt, name_template: name, uname_template: username, name_mode: bfNameMode,
      bot_username_suffix: document.getElementById('bfSuffix')?.value || 'bot',
      description: desc, short_description: shortDesc,
      ecosystem_id: ecosystemId ? Number(ecosystemId) : null,
    };
    await guardFactoryWrite(document.getElementById('s-botfactory'),{
      summary:`Создать ${total} ${_bfBotsWord(total)} через @BotFather на ${accts.length} аккаунтах? Боты появятся в Telegram.`,
      extra:()=>_BF_MODE,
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

  // РЕЖИМ «по токену» — регистрация уже созданного бота.
  if (!token) { showError('Введите токен бота'); return; }
  btn.disabled = true; btn.textContent = '⏳ Создание...';
  try {
    const r = await api('/api/miniapp/bot_factory/create', {method:'POST', body:JSON.stringify({
      token, name, username, description: desc, short_description: shortDesc,
      ecosystem_id: ecosystemId ? +ecosystemId : null,
    })});
    tg.HapticFeedback?.notificationOccurred('success');
    // Честный итог: один бот, синхронно, с перечнем реально применённых настроек.
    const applied = (r && r.applied_settings || []).length;
    toast(r && r.already_exists
      ? 'ℹ️ Бот уже был добавлен'
      : `✅ Бот @${(r && r.username) || ''} добавлен${applied ? ` · настроек применено: ${applied}` : ''}`);
    if (r?.settings_warnings?.length) showError(r.settings_warnings.join(' · '));
    document.getElementById('bfToken').value = '';
    document.getElementById('bfName').value = '';
    document.getElementById('bfUsername').value = '';
    document.getElementById('bfDesc').value = '';
    document.getElementById('bfShortDesc').value = '';
    openBotFactory();
  } catch(e) {
    showError(errRu(e));
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled = false; bfSetMode(_BF_MODE); }
}
