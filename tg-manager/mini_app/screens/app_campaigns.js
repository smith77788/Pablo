'use strict';
/* Единая кампания и её планировщик, Stars, Ghost, пикеры аккаунтов, вебхук бота, проверка регистрации, ЛС-кампании, разогрев аккаунтов.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Единая кампания: один спек → операции по всем выбранным ресурсам ───
function openUniCampaign(kind) {
  push('s-unicampaign');
  UC_CH_SEL = new Set(); UC_ACC_SEL = new Set(); UC_BOT_SEL = new Set(); UC_CH_TOTAL = 0; UC_CHAT_SEL = new Map();
  const one = Object.prototype.hasOwnProperty.call(UC_KIND_BOX, kind || '') ? kind : '';
  txt('ucTitle', one ? UC_KIND_TITLE[one] : '🚀 Всё сразу');
  txt('ucWhereSec', one ? 'Куда' : 'Куда — отметьте ресурсы');
  for (const row of document.querySelectorAll('#s-unicampaign .uc-kind-row')) {
    row.style.display = (!one || row.dataset.ucKind === UC_KIND_BOX[one]) ? 'flex' : 'none';
  }
  document.getElementById('ucBotSeg').value = 'all_each';
  const _bb = document.getElementById('ucBots'); if (_bb) _bb.dataset.loaded = '';
  { const _b = document.getElementById('ucChats'); if (_b) _b.dataset.loaded = ''; }
  { const _q = document.getElementById('ucChatQ'); if (_q) _q.value = ''; }
  txt('ucChatCount', '0');
  document.getElementById('ucChatScope').value = 'all';
  document.getElementById('ucName').value = '';
  document.getElementById('ucText').value = '';
  document.getElementById('ucWhen').value = '';
  document.getElementById('ucDelay').value = '3';
  document.getElementById('ucSilent').checked = false;
  for (const id of ['ucKChannels','ucKChats','ucKBots','ucKDm']) document.getElementById(id).checked = false;
  if (UC_KIND_BOX[kind]) document.getElementById(UC_KIND_BOX[kind]).checked = true;
  document.getElementById('ucChScope').value = 'all';
  document.getElementById('ucErr').style.display = 'none';
  ucCount();
  ucKindToggle();
}

function ucCount() {
  txt('ucLen', String((document.getElementById('ucText').value || '').length));
}

function ucKindToggle() {
  const on = id => document.getElementById(id).checked;
  const show = (id, vis) => { const e = document.getElementById(id); if (e) e.style.display = vis ? 'block' : 'none'; };
  show('ucChWrap', on('ucKChannels'));
  show('ucChatsWrap', on('ucKChats'));
  show('ucBotsWrap', on('ucKBots'));
  show('ucDmWrap', on('ucKDm'));
  const pick = document.getElementById('ucChScope').value === 'pick';
  show('ucChPickWrap', on('ucKChannels') && pick);
  const botPick = on('ucKBots') && document.getElementById('ucBotSeg').value === 'selected_bots';
  show('ucBotPickWrap', botPick);
  if (botPick) _ucLoadBots();
  if (on('ucKChannels')) _ucLoadChannels();
  const chatPick = document.getElementById('ucChatScope').value === 'pick';
  show('ucAccWrap', on('ucKChats') && !chatPick);
  show('ucChatPickWrap', on('ucKChats') && chatPick);
  if (on('ucKChats') && !chatPick) {
    accPickerSearchBox('ucAccounts', _ucLoadAccs);
    _ucLoadAccs('');
  }
  if (on('ucKChats') && chatPick) _ucLoadChats();
}

function ucChatSearch() {
  clearTimeout(_ucChatQTimer);
  _ucChatQTimer = setTimeout(() => {
    const b = document.getElementById('ucChats'); if (b) b.dataset.loaded = '';
    _ucLoadChats();
  }, 350);
}

async function _ucLoadChats() {
  const box = document.getElementById('ucChats');
  if (!box || box.dataset.loaded === '1') return;
  box.innerHTML = _spinnerHtml;
  const q = (document.getElementById('ucChatQ').value || '').trim();
  try {
    const d = await api(`/api/miniapp/campaign/chats?q=${encodeURIComponent(q)}`);
    const rows = d.chats || [];
    if (!rows.length) {
      box.innerHTML = q
        ? empty('🔍', 'Ничего не найдено', 'Попробуйте другое название')
        : empty('💬', 'Нет групп', 'Импортируйте группы аккаунтов в «Каналы» или выберите «Во все группы выбранных аккаунтов»');
      return;
    }
    box.innerHTML = rows.map(c => {
      const k = c.acc_id + ':' + c.chat_id;
      return `<div class="row tap" onclick="ucToggleChat(${c.acc_id}, ${c.chat_id})">
        <div class="row-ico" id="ucg-${c.acc_id}-${c.chat_id}" style="background:var(--bg-blue-16)">${UC_CHAT_SEL.has(k) ? '✅' : '💬'}</div>
        <div class="row-body">
          <div class="row-name">${esc(c.title || c.username || String(c.chat_id))}</div>
          <div class="row-val">${(c.members || 0).toLocaleString('ru-RU')} уч. · с аккаунта ${esc(c.acc_label || ('#' + c.acc_id))}</div>
        </div>
      </div>`;
    }).join('') + (d.total > rows.length
      ? `<div style="padding:8px;font-size:var(--fs-sm);color:var(--hint)">Показаны ${rows.length} из ${d.total}. Уточните поиском.</div>` : '');
    box.dataset.loaded = '1';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить группы'), '_ucLoadChats()');
  }
}

function ucToggleChat(accId, chatId) {
  const k = accId + ':' + chatId;
  if (UC_CHAT_SEL.has(k)) UC_CHAT_SEL.delete(k); else UC_CHAT_SEL.set(k, [accId, chatId]);
  const ico = document.getElementById('ucg-' + accId + '-' + chatId);
  if (ico) ico.textContent = UC_CHAT_SEL.has(k) ? '✅' : '💬';
  txt('ucChatCount', String(UC_CHAT_SEL.size));
}

// {acc_id: [chat_id, …]} — формат targets.chats.chat_ids для campaign_hub.
function _ucPickedChats() {
  const out = {};
  for (const [acc, chat] of UC_CHAT_SEL.values()) (out[acc] = out[acc] || []).push(chat);
  return out;
}

async function _ucLoadChannels() {
  const box = document.getElementById('ucChannels');
  if (!box || box.dataset.loaded === '1') return;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/channels');
    const chs = d.channels || [];
    UC_CH_TOTAL = chs.length;
    if (!chs.length) {
      box.innerHTML = empty('📢','Нет каналов','Создайте канал в «Фабрике каналов» или импортируйте');
      return;
    }
    box.innerHTML = chs.map(c => `
      <div class="row tap" onclick="ucToggleChannel(${c.id})">
        <div class="row-ico" id="ucc-${c.id}" style="background:var(--bg-blue-16)">📢</div>
        <div class="row-body">
          <div class="row-name">${esc(c.title||c.username||c.id)}</div>
          <div class="row-val">${c.username?'@'+esc(c.username)+' · ':''}${(c.member_count||c.members_count||0).toLocaleString('ru-RU')} подп.</div>
        </div>
      </div>`).join('');
    box.dataset.loaded = '1';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить каналы'), 'openUniCampaign()');
  }
}

async function _ucLoadBots() {
  const box = document.getElementById('ucBots');
  if (!box || box.dataset.loaded === '1') return;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = (d.bots || []).filter(b => b.is_active);
    box.innerHTML = bots.length
      ? bots.map(b => `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 0;font-size:var(--fs-base)">
          <input type="checkbox" class="uc-bot-cb" value="${esc(b.bot_id)}" ${UC_BOT_SEL.has(Number(b.bot_id))?'checked':''} onchange="ucToggleBot(Number(this.value), this.checked)">
          <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis">@${esc(b.username || b.first_name || b.bot_id)}</span>
          <span style="color:var(--hint);font-size:var(--fs-sm)">${esc(num(b.subscriber_count || 0))} подп.</span></label>`).join('')
      : '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">Нет активных ботов</div>';
    box.dataset.loaded = '1';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить ботов'), 'ucKindToggle()');
  }
}

function ucToggleBot(id, on) {
  if (on) UC_BOT_SEL.add(id); else UC_BOT_SEL.delete(id);
  txt('ucBotCount', String(UC_BOT_SEL.size));
}

function ucToggleChannel(id) {
  if (UC_CH_SEL.has(id)) UC_CH_SEL.delete(id); else UC_CH_SEL.add(id);
  const ico = document.getElementById('ucc-' + id);
  if (ico) ico.textContent = UC_CH_SEL.has(id) ? '✅' : '📢';
  txt('ucChCount', String(UC_CH_SEL.size));
}

// Аккаунты берём тем же помощником, что и остальные пикеры: он просит
// серверный максимум, ищет на сервере и подписывает «показаны N из M» —
// иначе выбор молча ограничился бы первой сотней.
async function _ucLoadAccs(q) {
  const box = document.getElementById('ucAccounts');
  if (!box) return;
  try {
    const r = await accPickerLoad('active', q);
    const live = r.accs;
    box.innerHTML = live.length
      ? live.map(a=>`<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:4px 0;font-size:var(--fs-base)">
          <input type="checkbox" class="uc-acc-cb" value="${a.id}" ${UC_ACC_SEL.has(a.id)?'checked':''} onchange="ucToggleAcc(${a.id}, this.checked)">
          ${esc(a.phone||a.first_name||('#'+a.id))}</label>`).join('')
      : `<div style="font-size:var(--fs-md);color:var(--hint)">${q ? 'По запросу активных не найдено' : 'Нет активных аккаунтов'}</div>`;
    accPickerSetNote('ucAccounts', accPickerNote(r));
  } catch(e) {
    box.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint)">Не удалось загрузить аккаунты</div>';
    accPickerSetNote('ucAccounts', '');
  }
}

function ucToggleAcc(id, on) {
  if (on) UC_ACC_SEL.add(id); else UC_ACC_SEL.delete(id);
}

function _ucSpec() {
  const on = id => document.getElementById(id).checked;
  const name = (document.getElementById('ucName').value || '').trim();
  const text = (document.getElementById('ucText').value || '').trim();
  const when = (document.getElementById('ucWhen').value || '').trim();
  const targets = {};
  if (on('ucKChannels')) {
    const t = {enabled: true};
    // Пустой список = «во все управляемые каналы» (поведение mass_publish).
    if (document.getElementById('ucChScope').value === 'pick') t.channel_ids = [...UC_CH_SEL];
    targets.channels = t;
  }
  if (on('ucKChats')) {
    if (document.getElementById('ucChatScope').value === 'pick') {
      const picked = _ucPickedChats();
      targets.chats = {enabled: true, acc_ids: Object.keys(picked).map(Number), chat_ids: picked};
    } else {
      targets.chats = {enabled: true, acc_ids: [...UC_ACC_SEL]};
    }
  }
  if (on('ucKBots')) {
    const seg = document.getElementById('ucBotSeg').value;
    targets.bots = {enabled: true, segment: seg};
    if (seg === 'selected_bots') targets.bots.selected_bot_ids = [...UC_BOT_SEL];
  }
  if (on('ucKDm')) targets.dm = {enabled: true, target_type: document.getElementById('ucDmTarget').value};
  const settings = {
    silent: on('ucSilent'),
    delay_seconds: parseInt(document.getElementById('ucDelay').value) || 0,
  };
  if (when) settings.scheduled_for = new Date(when).toISOString();
  return {name: name || 'Кампания', content: {text}, settings, targets};
}

// Что именно уйдёт — словами и числами, ДО нажатия. Экран массовой публикации
// уже учил: подтверждение без числа адресатов — это подпись не глядя.
function _ucSummary(spec) {
  const out = [];
  const t = spec.targets;
  if (t.channels) {
    out.push(t.channels.channel_ids
      ? `каналы: ${t.channels.channel_ids.length} выбрано`
      : `каналы: ВСЕ мои${UC_CH_TOTAL?' ('+UC_CH_TOTAL+')':''}`);
  }
  if (t.chats) out.push(t.chats.chat_ids
    ? `чаты: ${UC_CHAT_SEL.size} выбрано (с ${t.chats.acc_ids.length} акк.)`
    : `чаты аккаунтов: ${t.chats.acc_ids.length} (по операции на аккаунт)`);
  if (t.bots) out.push(t.bots.selected_bot_ids
    ? `подписчики выбранных ботов: ${t.bots.selected_bot_ids.length}`
    : 'подписчики ботов: по рассылке на каждого бота');
  if (t.dm) out.push(t.dm.target_type === 'contacts' ? 'ЛС: все контакты' : 'ЛС: подписчики всех ботов');
  return out;
}

async function launchUniCampaign() {
  const err = document.getElementById('ucErr');
  const btn = document.getElementById('ucBtn');
  err.style.display = 'none';
  const spec = _ucSpec();
  const fail = m => { err.textContent = m; err.style.display = 'block'; tg.HapticFeedback?.notificationOccurred('error'); };
  if (!spec.content.text) return fail('Введите текст сообщения');
  const kinds = Object.keys(spec.targets);
  if (!kinds.length) return fail('Отметьте хотя бы один ресурс: каналы, чаты, боты или ЛС');
  if (spec.targets.chats && spec.targets.chats.chat_ids && !spec.targets.chats.acc_ids.length) return fail('Отметьте группы или выберите «Во все группы выбранных аккаунтов»');
  if (spec.targets.chats && !spec.targets.chats.acc_ids.length) return fail('Для рассылки по чатам выберите хотя бы один аккаунт');
  if (spec.targets.channels && spec.targets.channels.channel_ids && !spec.targets.channels.channel_ids.length) return fail('Отметьте каналы или выберите «Во все мои каналы»');
  if (spec.targets.bots && spec.targets.bots.selected_bot_ids && !spec.targets.bots.selected_bot_ids.length) return fail('Отметьте ботов или выберите «Все подписчики каждого бота»');

  const lines = _ucSummary(spec);
  const later = spec.settings.scheduled_for ? ' Запуск отложен на выбранное время.' : '';
  if (!await askConfirm('Кампания уйдёт по ' + lines.length + ' направлениям:\n\n• '
      + lines.join('\n• ') + '\n\nПо каждому ресурсу встанет своя операция — '
      + 'останавливать их придётся по отдельности в «Операциях».' + later + ' Запустить?')) return;

  btn.disabled = true; btn.textContent = '⏳ Запуск...';
  try {
    const d = await api('/api/miniapp/campaign/launch', {method:'POST', body:JSON.stringify(spec)});
    const started = (d.children || []).length;
    // Отказ отдельной ветки не валит кампанию — движок копит причины в errors.
    // Промолчать о них значит соврать, что ушло всё.
    if (d.errors && d.errors.length) {
      toast(`⚠️ Запущено операций: ${started}. Не ушло: ${d.errors.join('; ')}`);
    } else {
      tg.HapticFeedback?.notificationOccurred('success');
      toast(`✅ Кампания запущена · операций: ${started}`);
    }
    LOADED['broadcasts'] = false;
    openOps();
  } catch(e) {
    fail('Ошибка: ' + errRu(e));
  } finally {
    btn.disabled = false; btn.textContent = '🚀 Запустить кампанию';
  }
}

// ── Планировщик кампании (цель → план по ёмкости) ───────────────
async function computeCampaignPlan() {
  const goal = parseInt(document.getElementById('cpGoal').value) || 0;
  const deadline = parseInt(document.getElementById('cpDeadline').value) || 7;
  const method = document.getElementById('cpMethod').value || 'direct';
  const el = document.getElementById('cpResult');
  if (goal < 1) { el.innerHTML = '<div style="color:var(--red);font-size:var(--fs-md)">Укажите цель (+N участников)</div>'; return; }
  el.innerHTML = _spinnerHtml;
  try {
    const p = await api('/api/miniapp/campaign/plan', {method:'POST', body:JSON.stringify({goal_count:goal, deadline_days:deadline, method})});
    CAMPAIGN_PLAN = p;
    const okColor = p.feasible ? 'var(--green)' : 'var(--orange)';
    const row = (k,v)=>`<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--sep)"><span style="color:var(--hint)">${k}</span><b>${v}</b></div>`;
    el.innerHTML =
      `<div style="padding:12px;background:var(--bg2);border-radius:12px;margin-top:4px">
        <div style="font-size:var(--fs-base);font-weight:600;color:${okColor};margin-bottom:8px">${esc(p.verdict||'')}</div>
        ${row('Флот (активных)', p.fleet_accounts)}
        ${row('Дневная ёмкость', p.daily_capacity+' инв./сут')}
        ${row('Доля вступивших', Math.round(p.join_yield*100)+'%')}
        ${row('Нужно пригласить', p.invites_needed)}
        ${row('Нужно в день (к сроку)', p.needed_daily)}
        ${row('При текущей ёмкости', (p.days_at_capacity!=null?('~'+p.days_at_capacity+' дн.'):'—'))}
        ${row('Рекоменд. лимит/аккаунт', p.recommended_per_account)}
        ${p.extra_accounts?row('Не хватает аккаунтов', '+'+p.extra_accounts):''}
      </div>
      <button class="btn btn-p" data-main style="width:100%;margin-top:10px" onclick="launchFromPlan()">🚀 Открыть инвайт с этими настройками</button>`;
  } catch(e){ el.innerHTML = '<div style="color:var(--red);font-size:var(--fs-md)">'+esc(errRu(e,'Ошибка'))+'</div>'; }
}

async function launchFromPlan() {
  if (!CAMPAIGN_PLAN) return;
  const group = (document.getElementById('cpGroup').value||'').trim();
  const method = document.getElementById('cpMethod').value || 'direct';
  const welcome = (document.getElementById('cpWelcome').value||'').trim();
  const perAcc = CAMPAIGN_PLAN.recommended_per_account || '';
  await openMassInvite();  // сбрасывает поля — заполняем ПОСЛЕ
  const set = (id,v)=>{ const e=document.getElementById(id); if(e&&v!=null&&v!=='') e.value=v; };
  set('massInviteGroup', group);
  const mEl = document.getElementById('massInviteMethod'); if (mEl) mEl.value = method;
  set('massInvitePerAcc', perAcc);
  set('massInviteWelcome', welcome);
  toast('⚙️ Настройки из плана подставлены — выберите источник аудитории и запустите');
}

// Глобальный губернатор темпа: показывает, замедляет ли давление флот прямо сейчас.
async function loadGovernorBar() {
  const el = document.getElementById('governorBar');
  if (!el) return;
  try {
    const g = await api('/api/miniapp/fleet/governor');
    if (g.level === 'green') { el.style.display = 'none'; return; }  // спокойно — не отвлекаем
    const c = g.level === 'red' ? 'var(--red)' : 'var(--orange)';
    el.style.display = 'block';
    el.style.background = g.level === 'red' ? 'rgba(248,113,113,.12)' : 'rgba(251,191,36,.12)';
    // Числа печатаем через проверку: при частичном ответе сервера в баннер
    // уезжало «Губернатор темпа: ×undefined · давление undefined/100», а это
    // владелец читает как поломку, а не как «нет данных». И десятичный
    // разделитель русский: «×1,5», а не «×1.5».
    const gmOk = typeof g.multiplier === 'number' && isFinite(g.multiplier);
    const gsOk = typeof g.score === 'number' && isFinite(g.score);
    // Ни множителя, ни давления — предупреждать не о чем: жёлтая полоса без
    // единой цифры только пугает. Молчим, как и при спокойном флоте.
    if (!gmOk && !gsOk) { el.style.display = 'none'; return; }
    const gm = gmOk ? String(+g.multiplier.toFixed(2)).replace('.', ',') : '—';
    const gs = gsOk ? g.score : '—';
    el.innerHTML = `<b style="color:${c}">${esc(g.emoji||'')} Губернатор темпа: ×${gm}</b> · риск бана ${gs}/100<br>`
      + `<span style="color:var(--hint)">${esc(g.explain||'')}</span>`;
  } catch(e) { el.style.display = 'none'; }
}

function _invGroup(){ return (document.getElementById('massInviteGroup')?.value||'').trim(); }

function _invDedupLine(d){
  if (d && d.already_invited) return `<div style="color:var(--hint);margin-top:2px">♻️ уже приглашались: <b>${num(d.already_invited)}</b> · 🆕 новых: <b>${num(d.new)}</b> (уже приглашённых пропущу)</div>`;
  return '';
}

// Вступить всеми аккаунтами в группу (для прямого инвайта нужно членство).
async function joinAllToGroup() {
  const g = document.getElementById('massInviteGroup');
  const el = document.getElementById('massInviteReadiness');
  if (!g) return;
  const group = g.value.trim();
  if (!group) { toast('❗ Укажите группу'); return; }
  // Сколько аккаунтов реально пойдут вступать — считаем тем же отбором, что и
  // сама операция, вместе с её потолком.
  const jaT = await massTargets('join_all');
  if (jaT && jaT.total === 0) { toast('✅ Нет активных аккаунтов с сессией — вступать некем'); return; }
  if (!(await askConfirm('Вступить активными аккаунтами в «'+group+'»'
      + massScaleCapped(jaT, 'аккаунт', 'аккаунта', 'аккаунтов')
      + '?\nНужно для прямого инвайта. Идемпотентно — уже вступившие не пострадают.'))) return;
  if (el) el.innerHTML = '<span style="color:var(--hint)">Ставлю операцию вступления…</span>';
  try {
    const r = await api('/api/miniapp/invite/join_all', {method:'POST', body:JSON.stringify({group})});
    // Потолок вступления — двести аккаунтов; у владельца с большим флотом
    // «вступить всеми» брало двести и не говорило об остальных.
    const jaTaken = Number(r.accounts || 0), jaAll = Number(r.accounts_eligible || 0);
    const jaRest = jaAll > jaTaken
      ? ` Взято ${num(jaTaken)} самых доверенных из ${num(jaAll)} — остальные можно добавить вторым запуском.`
      : '';
    if (el) el.innerHTML = `<div style="padding:8px 10px;background:var(--bg2);border-radius:10px;line-height:1.6">🚪 Вступление запущено фоном (операция #${r.op_id}) — ${jaTaken} акк. вступают в «${esc(group)}».${jaRest}${esc(r.note?' '+r.note:'')} Прогресс — в разделе «Операции».</div>`;
    toast('✅ Вступление запущено (операция #'+r.op_id+')');
  } catch(e) { if (el) el.innerHTML = '<span style="color:var(--red)">'+esc(errRu(e,'Ошибка'))+'</span>'; }
}

// ── Stars Hub ───────────────────────────────────────────────────
async function openStarsMore() {
  try {
    const d = await api('/api/miniapp/stars?offset=' + STARS_EXPS.length);
    STARS_EXPS = STARS_EXPS.concat(d.experiments || []);
    if (d.total_exps != null) STARS_EXPS_TOTAL = d.total_exps;
    _starsExpsRender();
  } catch (e) {
    toast(errRu(e, 'Тесты не догрузились'));
  }
}

async function openStars() {
  push('s-stars');
  txt('starsStats',_spinnerHtml);
  txt('starsExps','');
  try {
    const d = await api('/api/miniapp/stars');
    txt('starsStats',`
      <div class="kpi-card"><div class="kpi-val">⭐ ${d.total_revenue||0}</div><div class="kpi-lbl">Заработано</div></div>
      <div class="kpi-card"><div class="kpi-val">${d.total_conversions||0}</div><div class="kpi-lbl">Конверсий</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.active_exps,'green')}">${d.active_exps||0}</div><div class="kpi-lbl">Активных A/B</div></div>
      <div class="kpi-card"><div class="kpi-val">${d.total_exps||0}</div><div class="kpi-lbl">Всего тестов</div></div>
    `);
    txt('m-stars-val',`⭐${d.total_revenue||0} · ${d.active_exps||0} активных`);
    STARS_EXPS = d.experiments||[];
    STARS_EXPS_TOTAL = (d.total_exps != null ? d.total_exps : STARS_EXPS.length);
    if (!STARS_EXPS.length) { txt('starsExps', empty('⭐','Тестов цены ещё не было',
      'Тест показывает половине пользователей одну цену в звёздах, половине другую, и считает, какая приносит больше.',
      {label:'+ Создать тест цены', fn:'openStarsExpModal()'})); return; }
    _starsExpsRender();
  } catch(e) {
    txt('starsStats','');
    txt('starsExps', errHtml(errRu(e), 'openStars()'));
  }
}

function _starsExpsRender() {
    txt('starsExps', STARS_EXPS.map(e=>{
      const crA = e.impressions_a>0?((e.conversions_a/e.impressions_a)*100).toFixed(1).replace('.',',')+'%':'—';
      const crB = e.impressions_b>0?((e.conversions_b/e.impressions_b)*100).toFixed(1).replace('.',',')+'%':'—';
      const winner = e.winner?` · 🏆 ${e.winner.toUpperCase()}`:'';
      const isActive = e.status === 'active';
      return `<div class="row">
        <div class="row-ico" style="background:var(--bg-yellow-16)">🧪</div>
        <div class="row-body" onclick="openStarsExp(${e.id})" role="button" tabindex="0" style="cursor:pointer">
          <div class="row-name">${esc(e.name)}${winner}</div>
          <div class="row-val">${STARS_STATUS[e.status]||e.status||'—'} · цена ⭐${e.price_a??'—'} покупают ${crA} · цена ⭐${e.price_b??'—'} покупают ${crB}</div>
        </div>
        <div class="row-right">
          <button class="btn ${isActive?'btn-d':'btn-p'}" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="toggleStarsExp(${e.id})">${isActive?'⏸':'▶️'}</button>
        </div>
      </div>`;
    }).join('') + moreBtn(STARS_EXPS.length, STARS_EXPS_TOTAL, 'openStarsMore()'));
}

// Оценку достоверности (хи-квадрат) движок считает раз в шесть часов и
// показывал её только в Telegram-боте. В мини-аппе строка давала два процента
// и кнопку паузы — понять, можно ли уже менять цену, было нельзя.
async function openStarsExp(expId) {
  push('s-starsexp');
  txt('sxBody',_spinnerHtml);
  try {
    const d = await api(`/api/miniapp/stars/experiment/${expId}`);
    const e = d.experiment||{};
    const v = d.verdict||{};
    const recs = d.recommendations||[];
    txt('sxTitle','⭐ '+(e.name||'Тест цены'));
    _SX_CUR = e;
    const pct = x => (x*100).toFixed(1).replace('.',',')+'%';
    // Счёт идёт по ЛЮДЯМ, когда журнал событий есть: человек, зашедший за
    // покупкой пять раз, давал ветке пять «испытаний», и порог брался быстрее
    // правды. Для тестов старше журнала сервер отдаёт basis='views' — тогда
    // показываем прежние счётчики показов и говорим об этом прямо.
    const byPeople = (v.basis||'views') === 'people';
    const arm = (letter, price, isWin) => {
      const base = byPeople ? (v['people_'+letter]||0) : (e['impressions_'+letter]||0);
      const hit  = byPeople ? (v['buyers_'+letter]||0) : (e['conversions_'+letter]||0);
      const rev  = byPeople ? (v['stars_'+letter]||0) : (e['revenue_'+letter]||0);
      const cr   = v['cr_'+letter]||0;
      const seen = byPeople
        ? `Увидели ${num(base)} ${plural(base,'человек','человека','человек')} · купили ${num(hit)} · покупают ${pct(cr)}`
        : `Показана ${num(base)} ${plural(base,'раз','раза','раз')} · купили ${num(hit)} · покупают ${pct(cr)}`;
      return `
      <div class="li"><div class="li-body">
        <div class="li-name">${isWin?'🏆 ':''}Цена ⭐${num(price)}</div>
        <div class="li-sub wrap">${seen}</div>
        <div class="li-sub wrap">Принесла ⭐${num(rev)}</div>
      </div></div>`;
    };
    let h = `<div style="padding:12px 16px">
      <div class="li"><div class="li-body">
        <div class="li-name">${STARS_STATUS[e.status]||esc(e.status||'')}</div>
        <div class="li-sub wrap">Что продаём: ${esc(STARS_CTYPE_RU[e.content_type]||e.content_type||'—')} · создан ${ago(e.created_at)}</div>
      </div></div>
      <div class="sec">Варианты цены</div><div class="lst">
      ${arm('a', e.price_a, (e.winner||'')==='a')}
      ${arm('b', e.price_b, (e.winner||'')==='b')}
      </div>
      <div class="li-sub wrap" style="padding:2px 4px 0">${byPeople
        ? 'Считаем по людям: повторные заходы одного человека — один голос.'
        : 'Этот тест старше журнала по людям, поэтому счёт идёт по показам: один человек мог увидеть цену несколько раз.'}</div>
      <div class="sec">Можно ли уже верить</div>`;
    if (e.winner) {
      h += `<div class="li" style="background:var(--bg-green-16);border-radius:10px"><div class="li-body">
        <div class="li-name">🏆 Победила цена ⭐${num(e.winner==='a'?e.price_a:e.price_b)}</div>
        <div class="li-sub wrap">Тест завершён${e.significance!=null?', вероятность случайности '+(e.significance*100).toFixed(1).replace('.',',')+'%':''}. Эту цену можно ставить основной.</div>
      </div></div>`;
    } else if (!v.enough_data) {
      h += `<div class="li" style="background:var(--bg2);border-radius:10px"><div class="li-body">
        <div class="li-name">⏳ Данных пока мало</div>
        <div class="li-sub wrap">Вывод делается от ${num(v.min_impressions||v.need_per_arm||100)} ${byPeople?'человек':'показов'} на каждую цену. Не хватает: ${num(v.need_a||0)} по первой и ${num(v.need_b||0)} по второй.</div>
      </div></div>`;
    } else if (v.confident) {
      h += `<div class="li tap" style="background:var(--bg-green-16);border-radius:10px" onclick="evaluateStarsExp(${expId})" role="button" tabindex="0"><div class="li-body">
        <div class="li-name">📈 Разница не случайна</div>
        <div class="li-sub wrap">Вероятность совпадения ${(v.p_value*100).toFixed(1).replace('.',',')}%. Нажмите, чтобы подвести итог и закрыть тест.</div>
      </div><span class="chev">›</span></div>`;
    } else {
      h += `<div class="li" style="background:var(--bg2);border-radius:10px"><div class="li-body">
        <div class="li-name">🤝 Цены идут вровень</div>
        <div class="li-sub wrap">${byPeople?'Людей':'Показов'} хватает, но разница укладывается в случайность (вероятность совпадения ${(v.p_value*100).toFixed(1).replace('.',',')}%). Пусть тест поработает ещё.</div>
      </div></div>`;
    }
    if (recs.length) {
      h += '<div class="sec">💡 Что это даёт</div><div class="li"><div class="li-body">'
        + recs.map(r=>`<div class="li-sub wrap" style="margin-bottom:4px">${esc(r)}</div>`).join('')
        + '</div></div>';
    }
    h += `<div style="display:flex;flex-direction:column;gap:8px;padding:12px 0">
      <button class="btn ${e.status==='active'?'btn-s':'btn-p'}" onclick="toggleStarsExpHere(${expId})">${e.status==='active'?'⏸ Приостановить':'▶️ Запустить'}</button>
      ${e.status!=='completed'?`<button class="btn btn-s" onclick="evaluateStarsExp(${expId})">🏁 Подвести итог сейчас</button>`:''}
      <button class="btn btn-s" onclick="repeatStarsExp()">🔁 Новый тест на основе этого</button>
      <button class="btn btn-d" onclick="deleteStarsExp(${expId}, this)">🗑 Удалить тест</button>
    </div></div>`;
    txt('sxBody', h);
  } catch(e) { txt('sxBody', errHtml(errRu(e), `openStarsExp(${Number(expId)})`)); }
}

// Пауза/запуск прямо с карточки теста. Общий toggleStarsExp возвращает на
// список, а здесь владелец смотрит именно этот тест — перерисовываем на месте.
async function toggleStarsExpHere(expId) {
  try {
    const r = await api(`/api/miniapp/stars/experiment/${expId}/toggle`,{method:'PUT'});
    toast(r.status==='active'?'▶️ Активен':'⏸ Пауза');
    openStarsExp(expId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function evaluateStarsExp(expId) {
  if (!await askConfirm('Подвести итог теста? Если разница достоверна, тест закроется и победитель зафиксируется.')) return;
  try {
    const r = await api(`/api/miniapp/stars/experiment/${expId}/evaluate`, {method:'POST'});
    toast(r.completed ? '🏆 Победитель определён, тест завершён'
                      : '📊 Пока без вывода — разница в пределах случайности');
    openStarsExp(expId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteStarsExp(expId, el) {
  if (!await confirmDelete('Удалить тест цены', el)) return;
  try {
    await api(`/api/miniapp/stars/experiment/${expId}`, {method:'DELETE'});
    toast('🗑 Тест удалён');
    back();
    openStars();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openStarsExpModal(prefill) {
  const el = document.getElementById('se-bot');
  el.innerHTML = '<option value="">Загрузка…</option>';
  document.getElementById('se-err').textContent = '';
  showModal('mo-starsexp');
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = d.bots || d || [];
    el.innerHTML = bots.length
      ? bots.map(b=>`<option value="${b.bot_id}">@${esc(b.username||b.first_name)}</option>`).join('')
      : '<option value="">Нет ботов</option>';
  } catch(e) { el.innerHTML = '<option value="">Ошибка</option>'; }
  if (prefill) {
    const set = (id, v) => { if (v != null && v !== '') document.getElementById(id).value = v; };
    set('se-bot', prefill.bot_id); set('se-ctype', prefill.content_type);
    set('se-name', prefill.name); set('se-pa', prefill.price_a); set('se-pb', prefill.price_b);
  } else {
    applyFormPrefs('starsexp', {bot_id:'se-bot', content_type:'se-ctype'});
  }
}

// Победила цена — новый тест ставит её против следующей ступени (на треть
// выше): так ищут потолок, не теряя найденного. Нет победителя — те же цены.
function repeatStarsExp() {
  const e = _SX_CUR; if (!e) return;
  let pa = e.price_a, pb = e.price_b;
  if (e.winner === 'a' || e.winner === 'b') {
    pa = e.winner === 'a' ? e.price_a : e.price_b;
    pb = Math.max(pa + 1, Math.round(pa * 4 / 3));
  }
  openStarsExpModal({bot_id: e.bot_id, content_type: e.content_type,
    name: (e.name || 'Тест цены') + ' · повтор', price_a: pa, price_b: pb});
}

async function submitStarsExp() {
  const errEl = document.getElementById('se-err');
  errEl.textContent = '';
  const bot_id = document.getElementById('se-bot').value;
  const name = document.getElementById('se-name').value.trim();
  const content_type = document.getElementById('se-ctype').value;
  const price_a = parseInt(document.getElementById('se-pa').value)||50;
  const price_b = parseInt(document.getElementById('se-pb').value)||100;
  if (!bot_id) { errEl.textContent='Выберите бота'; return; }
  if (!name) { errEl.textContent='Введите название'; return; }
  if (price_a < 1 || price_b < 1) { errEl.textContent='Цены должны быть > 0'; return; }
  try {
    await api('/api/miniapp/stars/experiment',{method:'POST',body:JSON.stringify({
      bot_id:parseInt(bot_id), name, content_type, price_a, price_b
    })});
    saveFormPrefs('starsexp', {bot_id, content_type});
    closeModal('mo-starsexp');
    toast('✅ A/B тест создан');
    openStars();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

async function toggleStarsExp(id) {
  try {
    const r = await api(`/api/miniapp/stars/experiment/${id}/toggle`,{method:'PUT'});
    toast(r.status==='active'?'▶️ Активен':'⏸ Пауза');
    openStars();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Ghost Engine ────────────────────────────────────────────────
async function openGhost() {
  push('s-ghost');
  txt('ghostList',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/ghost');
    const profiles = d.profiles||[];
    _ghostBulkRender(profiles);
    txt('m-ghost-val',`${profiles.filter(p=>p.enabled).length} активных · ${profiles.length} ${plural(profiles.length,'профиль','профиля','профилей')}`);
    if (!profiles.length) { txt('ghostList', empty('👻','Призрачных профилей нет',
      'Призрак сам заходит в Telegram за аккаунт: читает диалоги, обновляет «в сети», изредка ставит реакции. Аккаунт выглядит живым и меньше похож на брошенный.',
      {label:'+ Создать профиль', fn:'openGhostModal()'})); return; }
    txt('ghostList', profiles.map(p=>`
      <div class="row">
        <div class="row-ico" style="background:var(--bg-violet-16)">${p.enabled?'🟢':'⚫'}</div>
        <div class="row-body" onclick="openGhostDetail(${p.id})" role="button" tabindex="0" style="cursor:pointer">
          <div class="row-name">${esc(p.first_name||p.phone)} ${GHOST_PERSONA[p.personality]||p.personality||'—'}</div>
          <div class="row-val">${p.daily_cap} действий в день · ${p.active_hours_start}:00–${p.active_hours_end}:00 · нажмите, чтобы посмотреть, что он делал</div>
        </div>
        <div class="row-right" style="display:flex;gap:6px">
          <button class="btn ${p.enabled?'btn-d':'btn-p'}" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="toggleGhost(${p.id},${p.enabled})">${p.enabled?'Выкл':'Вкл'}</button>
          <button class="icon-btn sm danger" onclick="deleteGhost(${p.id}, this)" aria-label="Удалить" title="Удалить">🗑</button>
        </div>
      </div>
    `).join(''));
  } catch(e) {
    txt('ghostList', errHtml(errRu(e), 'openGhost()'));
  }
}

// Журнал действий призрака вёлся с самого начала (ghost_action_log), но экран
// его не показывал: владелец видел настройки и не мог проверить, работает ли
// призрак вообще. Здесь — сколько сделано сегодня из потолка и что именно.
async function openGhostDetail(id) {
  push('s-ghostdetail');
  _GHOST_CUR = id;
  txt('ghdBody',_spinnerHtml);
  try {
    const d = await api(`/api/miniapp/ghost/${id}`);
    // Без профиля экран рисовался из пустоты и писал «Окно активности
    // undefined:00–undefined:00». Состояние этот код сам допускал
    // (`d.profile||{}`) — значит и сказать о нём надо словами.
    if (!d.profile) {
      txt('ghdBody', empty('👻','Призрак не открылся',
        'Сервер не вернул профиль. Обновите список и попробуйте снова'));
      return;
    }
    const p = d.profile||{};
    txt('ghdTitle','👻 '+(p.first_name||p.phone||'Призрак'));
    const cap = p.daily_cap||0, done = d.today_actions||0;
    const pct = cap>0 ? Math.min(100, Math.round(done/cap*100)) : 0;
    const logs = d.log||[];
    let h = `<div style="padding:12px 16px">
      <div class="li"><div class="li-body">
        <div class="li-name">${p.enabled?'🟢 Включён':'⚫ Выключен'} · ${GHOST_PERSONA[p.personality]||esc(p.personality||'')}</div>
        <div class="li-sub wrap">Окно активности ${p.active_hours_start}:00–${p.active_hours_end}:00, пауза между действиями ${p.cooldown_minutes} мин${p.is_active===false?' · ⚠️ аккаунт выключен, призрак не выйдет на связь':''}</div>
      </div></div>
      <div style="padding:10px 0 4px">
        <div style="display:flex;justify-content:space-between;font-size:var(--fs-md);margin-bottom:4px"><b>Сегодня: ${num(done)} из ${num(cap)}</b><span style="color:var(--hint)">${pct}%</span></div>
        <div style="height:8px;background:var(--bg2);border-radius:6px;overflow:hidden"><div style="height:100%;width:${pct}%;background:var(--accent)"></div></div>
      </div>
      <div style="display:flex;gap:8px;margin:12px 0">
        <button class="btn ${p.enabled?'btn-s':'btn-p'}" style="flex:1" onclick="toggleGhost(${id},${!!p.enabled});back()">${p.enabled?'⚫ Выключить':'🟢 Включить'}</button>
        <button class="btn btn-s" style="flex:1" onclick="editGhost(${id})">⚙️ Настроить</button>
      </div>
      <div class="sec">Что делал</div>`;
    if (!logs.length) {
      h += empty('🕐','Действий пока не было',
        p.enabled
          ? 'Призрак выходит на связь только в своё окно активности и с паузами — первая запись появится, когда окно откроется.'
          : 'Профиль выключен, поэтому действий нет. Включите — и призрак начнёт заходить за аккаунт.',
        p.enabled ? null : {label:'🟢 Включить', fn:`toggleGhost(${id},false)`});
    } else {
      h += '<div class="lst">' + logs.map(l=>{
        const bad = l.result!=='ok';
        return `<div class="li"><div class="li-body">
          <div class="li-name">${bad?'⚠️ ':'✅ '}${esc(l.action_ru||l.action_type||'')}</div>
          <div class="li-sub wrap">${esc(l.result_ru||l.result||'')}${l.target?' · '+esc(l.target):''}${l.error_msg?' · '+esc(String(l.error_msg).slice(0,120)):''} · ${ago(l.executed_at)}</div>
        </div></div>`;
      }).join('') + '</div>';
      // Журнал приезжает последними тридцатью. Без этой строки владелец,
      // который открыл экран проверить, на чём призрак спотыкается, принимал
      // тридцать записей за весь журнал.
      h += anCap(logs.length, d.log_total, 'запись', 'записи', 'записей');
    }
    h += `<div style="padding:12px 0"><button class="btn btn-d" style="width:100%" onclick="deleteGhost(${id}, this)">🗑 Удалить профиль</button></div></div>`;
    txt('ghdBody', h);
  } catch(e) { txt('ghdBody', errHtml(errRu(e), `openGhostDetail(${Number(id)})`)); }
}

// Настройки профиля меняются на месте: раньше, чтобы изменить потолок или
// часы, профиль нужно было удалить и создать заново.
async function editGhost(id) {
  try {
    const d = await api(`/api/miniapp/ghost/${id}`);
    const p = d.profile||{};
    const persona = await askChoice('Характер призрака', [
      {value:'ghost', label:'👻 Призрак', sub:'только читает и обновляет «в сети»'},
      {value:'watcher', label:'👁 Наблюдатель', sub:'читает чаще, иногда реагирует'},
      {value:'active', label:'🌟 Активный', sub:'реакции и пересылки в «Избранное»'},
    ]);
    if (!persona) return;
    const cap = await askPrompt('Сколько действий в день?', {value:String(p.daily_cap||8), type:'number'});
    if (cap === null) return;
    const hs = await askPrompt('С какого часа активен? (0–23)', {value:String(p.active_hours_start||9), type:'number'});
    if (hs === null) return;
    const he = await askPrompt('До какого часа активен? (0–23)', {value:String(p.active_hours_end||23), type:'number'});
    if (he === null) return;
    await api(`/api/miniapp/ghost/${id}`, {method:'PUT', body:JSON.stringify({
      personality: persona, daily_cap: Number(cap),
      active_hours_start: Number(hs), active_hours_end: Number(he),
      cooldown_minutes: Number(p.cooldown_minutes||60),
    })});
    toast('✅ Настройки сохранены');
    openGhostDetail(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleGhost(id, enabled) {
  try {
    await api(`/api/miniapp/ghost/${id}/toggle`,{method:'PUT'});
    toast(enabled?'⚫ Отключён':'🟢 Включён');
    openGhost();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteGhost(id, _el) {
  if (!await confirmDelete('Удалить призрачный профиль', _el)) return;
  try {
    await api(`/api/miniapp/ghost/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    openGhost();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Пикеры аккаунтов: список не обрывается молча ────────────────
// Пауза и запуск всех профилей разом: остановить присутствие флота (например,
// на волну банов) раньше можно было только «Выкл» на каждой строке.
function _ghostBulkRender(profiles) {
  const box = document.getElementById('ghostBulk'); if (!box) return;
  const on = profiles.filter(p=>p.enabled).length, off = profiles.length - on;
  GHOST_BULK_ON = on;
  if (profiles.length < 2) { box.style.display = 'none'; return; }
  box.style.display = 'flex';
  txt('ghostBulk', (on ? `<button class="btn btn-s" style="flex:1;font-size:var(--fs-md)" onclick="ghostBulkToggle(false)">⏸ Выключить всех (${on})</button>` : '')
    + (off ? `<button class="btn btn-s" style="flex:1;font-size:var(--fs-md)" onclick="ghostBulkToggle(true)">▶️ Включить всех (${off})</button>` : ''));
}

async function ghostBulkToggle(enabled) {
  // Число стоит на кнопке, а подтверждение говорило «на всех аккаунтах»: на
  // флоте, где призрак включён у двух из сорока, это читается как «у сорока».
  const _gn = Number(GHOST_BULK_ON || 0);
  if (!enabled && !await askConfirm((_gn
      ? `Выключить призрака на ${num(_gn)} ${plural(_gn,'аккаунте','аккаунтах','аккаунтах')}?`
      : 'Выключить призрака на всех аккаунтах?')
    + ' Настройки сохранятся, включить можно так же одной кнопкой.')) return;
  try {
    const r = await api('/api/miniapp/ghost/bulk_toggle', {method:'PUT', body:JSON.stringify({enabled})});
    toast((enabled ? '▶️ Включено: ' : '⏸ Выключено: ') + num(r.changed||0));
    openGhost();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function ghostAllToggled() {
  const all = document.getElementById('gc-all').checked;
  document.getElementById('gc-account').disabled = all;
}

async function openGhostModal() {
  accPickerSearchBox('gc-account', _ghostLoadAccs);
  const all = document.getElementById('gc-all');
  if (all) { all.checked = false; ghostAllToggled(); }
  // Форма помнит последние настройки: профили обычно ставят одинаковые.
  applyFormPrefs('ghost', {personality:'gc-personality', start:'gc-start', end:'gc-end', cap:'gc-cap'});
  showModal('mo-ghost');
  _ghostLoadAccs('');
}

async function _ghostLoadAccs(q) {
  const el = document.getElementById('gc-account');
  el.innerHTML = '<option value="">Загрузка…</option>';
  try {
    const r = await accPickerLoad('', q);
    el.innerHTML = r.accs.length
      ? r.accs.map(a=>`<option value="${a.id}">${esc(a.first_name||a.phone)} ${a.phone?'('+a.phone+')':''}</option>`).join('')
      : `<option value="">${q ? 'По запросу ничего не найдено' : 'Нет аккаунтов'}</option>`;
    accPickerSetNote('gc-account', accPickerNote(r));
  } catch(e) {
    el.innerHTML = '<option value="">Ошибка загрузки</option>';
    accPickerSetNote('gc-account', '⚠️ ' + errRu(e,'Аккаунты не загрузились'));
  }
}

async function submitGhostCreate() {
  const errEl = document.getElementById('gc-err');
  errEl.textContent = '';
  const account_id = document.getElementById('gc-account').value;
  const personality = document.getElementById('gc-personality').value;
  const active_hours_start = parseInt(document.getElementById('gc-start').value)||9;
  const active_hours_end = parseInt(document.getElementById('gc-end').value)||23;
  const daily_cap = parseInt(document.getElementById('gc-cap').value)||8;
  const toAll = !!(document.getElementById('gc-all')||{}).checked;
  if (!toAll && !account_id) { errEl.textContent='Выберите аккаунт'; return; }
  try {
    const fields = {personality, active_hours_start, active_hours_end, daily_cap};
    let msg = '✅ Призрачный профиль создан';
    if (toAll) {
      const r = await api('/api/miniapp/ghost/bulk',{method:'POST',body:JSON.stringify(fields)});
      msg = r.created ? `✅ Призрак добавлен на ${num(r.created)} ${plural(r.created,'аккаунт','аккаунта','аккаунтов')}`
                      : 'У всех рабочих аккаунтов призрак уже есть';
    } else {
      await api('/api/miniapp/ghost',{method:'POST',body:JSON.stringify(
        Object.assign({account_id:parseInt(account_id)}, fields))});
    }
    saveFormPrefs('ghost', {personality, start:active_hours_start, end:active_hours_end, cap:daily_cap});
    closeModal('mo-ghost');
    toast(msg);
    openGhost();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Bot Webhook ─────────────────────────────────────────────────
async function openBotWebhook(botId, botName) {
  if (!/^[1-9]\d*$/.test(String(botId)) || !Number.isSafeInteger(Number(botId))) return;
  const view = botDeliveryView = {token:TK};
  const name = botName || 'Бот #' + botId;
  const shortName = name.length > 44 ? name.slice(0, 42) + '…' : name;
  const current = () => view === botDeliveryView && view.token === TK && STACK.at(-1) === 's-webhook';
  const title = document.getElementById('webhook-title');
  title.textContent = 'Вебхук · ' + name;
  title.style.overflowWrap = 'anywhere';
  const root = document.getElementById('webhookBody');
  push('s-webhook');
  root.textContent = 'Подготавливаем диагностику…';
  const path = '/api/miniapp/bot/' + botId + '/webhook';
  try {
    const {mountBotDelivery} = await import(new URL('bot_delivery.js', document.baseURI) + botDeliveryRetry);
    if (!current()) return;
    await mountBotDelivery(root, {
      current,
      read: () => api(path),
      copy: address => copyToClipboard(address, 'Адрес скопирован'),
      confirm: () => askConfirm('Отключить вебхук у «' + shortName + '» (#' + botId + ')? Приёмник перестанет получать обновления этим способом. Эта команда не удаляет очередь.'),
      disconnect: () => api(path,{method:'DELETE'}),
    });
  } catch (_) {
    if (!current()) return;
    botDeliveryRetry = '?retry=' + Date.now();
    txt('webhookBody', errHtml('Не удалось открыть диагностику', retryCall('openBotWebhook',botId,name)));
  }
}

// ── Полный разбор объекта ───────────────────────────────────────
// Разбор идёт ОПЕРАЦИЕЙ: ему нужен свободный доверенный аккаунт, и один
// объект занимает до минуты. Отчёт читается в карточке операции (opdetail),
// поэтому после постановки сразу открываем её.
function openEntityAnalysisModal() {
  document.getElementById('entAnTarget').value = '';
  document.getElementById('entAnErr').textContent = '';
  document.getElementById('entAnBtn').disabled = false;
  document.getElementById('entAnMbg').classList.add('show');
}

function closeEntityAnalysisModal() { document.getElementById('entAnMbg').classList.remove('show'); }

async function submitEntityAnalysis() {
  const target = document.getElementById('entAnTarget').value.trim();
  const errEl = document.getElementById('entAnErr');
  if (!target) { errEl.textContent = 'Укажите канал, группу или пользователя'; return; }
  const btn = document.getElementById('entAnBtn');
  btn.disabled = true; btn.textContent = 'Отправляю…';
  try {
    const r = await api('/api/miniapp/entity_analysis',
                        {method:'POST', body:JSON.stringify({target})});
    closeEntityAnalysisModal();
    toast('📋 Разбор поставлен в очередь');
    // Открываем карточку операции: отчёт появится там же, когда разбор дойдёт.
    if (r && r.op_id) openOpDetail(Number(r.op_id));
  } catch(e) { errEl.textContent = errRu(e,'Не удалось поставить разбор'); }
  finally { btn.disabled = false; btn.textContent = '📋 Разобрать'; }
}

// ── Reg Checker ─────────────────────────────────────────────────
function openRegCheckModal() {
  document.getElementById('regCheckTarget').value='';
  document.getElementById('regCheckErr').textContent='';
  document.getElementById('regCheckBtn').disabled=false;
  document.getElementById('regCheckMbg').classList.add('show');
}

function closeRegCheckModal() { document.getElementById('regCheckMbg').classList.remove('show'); }

async function submitRegCheck() {
  const target = document.getElementById('regCheckTarget').value.trim();
  const errEl = document.getElementById('regCheckErr');
  if (!target) { errEl.textContent='Введите цель'; return; }
  const btn = document.getElementById('regCheckBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await api('/api/miniapp/reg_check',{method:'POST',body:JSON.stringify({target})});
    toast(`📅 Задача поставлена (#${r.op_id})`);
    closeRegCheckModal();
    openRegCheck();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='🔍 Проверить'; }
}

function openRegCheckMore() {
  const history = REGCHK_HISTORY;
  if (!history || !history.hasMore || history.pending || !STACK.includes('s-regcheck') || history.session !== _editorAuth()) return;
  return _loadRegCheckHistory(history, true);
}

async function regFollows() {
  try { (await import(new URL('entity_follows.js', document.baseURI))).openFollows(); }
  catch(e) { toast('⚠️ '+errRu(e, 'Раздел не загрузился')); }
}

async function openRegCheck() {
  push('s-regcheck');
  const history = REGCHK_HISTORY = {session:_editorAuth(), rows:[], pending:false, hasMore:false};
  // Пустая история обязана вести к первому действию, а не только говорить «пусто».
  const emptyHistory = () => empty('📅','История пуста','Нажмите Проверить',
    {label:'📅 Проверить', fn:'openRegCheckModal()'});
  // Пагинация истории: кнопка «Показать ещё» и смещение по уже показанным.
  const pager = (n, total) => moreBtn(n, total, 'openRegCheckMore()');
  const pageQS = 'limit=30'; // потолок страницы; догрузка — openRegCheckMore
  txt('regCheckList',_spinnerHtml);
  txt('regCheckPager','');
  return _loadRegCheckHistory(history, false, emptyHistory, pager, pageQS);
}

async function _loadRegCheckHistory(history, more, emptyHistory, pager) {
  const viewAttached = () => REGCHK_HISTORY === history && STACK.includes('s-regcheck');
  const sessionCurrent = () => TK !== false && _editorAuth() === history.session;
  const current = () => viewAttached() && sessionCurrent();
  const focusPager = more && document.getElementById('regCheckPager').contains(document.activeElement);
  const offset = more ? history.rows.length : 0;
  history.pending = true;
  if (more) {
    const loading = document.querySelector('#regCheckPager button');
    if (loading) { loading.disabled = true; loading.textContent = 'Загрузка…'; }
  }
  try {
    const d = await api('/api/miniapp/reg_check/history?limit=30&offset='+offset,
      {editorScope:history.session, editorActive:viewAttached});
    if (!current()) return;
    const page = Array.isArray(d) ? d : (d?.checks ?? d?.items);
    if (!Array.isArray(page) || page.some(c=>!c || typeof c !== 'object' || Array.isArray(c))
        || (d?.total != null && (!Number.isSafeInteger(d.total) || d.total < 0))) {
      throw new Error('Не удалось подтвердить данные истории');
    }
    const checks = more ? history.rows.concat(page) : page;
    const rcTotal = totalOf(d, checks);
    if (!page.length && rcTotal > checks.length) {
      throw new Error('Не удалось подтвердить данные истории');
    }
    const rendered = checks.length ? checks.map(_regCheckRow).join('')
      : (emptyHistory ? emptyHistory() : empty('📅','История пуста','Нажмите Проверить', {label:'📅 Проверить', fn:'openRegCheckModal()'}));
    history.rows = checks;
    history.hasMore = page.length > 0 && rcTotal > checks.length;
    txt('regCheckList', '<button class="btn btn-s" style="width:100%;margin-bottom:8px" onclick="regFollows()">📌 За кем слежу</button>' + rendered);
    txt('regCheckPager',history.hasMore ? (pager ? pager(checks.length, rcTotal) : moreBtn(checks.length, rcTotal, 'openRegCheckMore()')) : '');
  } catch(e) {
    if (!current()) return;
    if (more) {
      txt('regCheckPager','<div class="card">Не удалось загрузить следующую страницу. Уже загруженные проверки сохранены.'
        + '<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="openRegCheckMore()">Повторить загрузку</button></div>');
    } else {
      txt('regCheckList', errHtml(errRu(e), 'openRegCheck()'));
    }
  } finally {
    history.pending = false;
    if (viewAttached() && !sessionCurrent()) {
      REGCHK_HISTORY = null;
      txt('regCheckPager','');
      txt('regCheckList',errHtml('Сеанс изменился. Загрузите историю снова.', 'openRegCheck()'));
    } else if (current() && focusPager && STACK.at(-1) === 's-regcheck'
               && document.activeElement === document.body) {
      document.querySelector('#regCheckPager button')?.focus({preventScroll:true});
    }
  }
}

// Одна строка истории проверок.
//
// ЧТО ЗДЕСЬ БЫЛО НЕ ТАК. Строка печатала `c.method` СЫРЫМ: владелец читал
// «id_interpolation» — машинное слово по-английски, — и видел оценку с
// погрешностью в полгода ровно так же, как точную дату канала. По этой дате
// решают, покупать ли канал и верить ли незнакомому аккаунту: одинаковый вид
// у разных по надёжности ответов — это ложь о деньгах, а не неудобство.
//
// Подпись метода, пометка «не раньше» и границы диапазона приходят С СЕРВЕРА
// (`_REG_METHOD_RU` в services/mini_app_api.py) — тем же списком, что у бота.
// Богатые колонки кэша (диапазон, флаги, участники, DC) лежали там с
// schema_v93/v94 и на экран не отдавались вовсе.
function _regCheckRow(c) {
  const ico = {channel:'📢', supergroup:'👥', group:'👥', bot:'🤖'}[c.entity_type] || '👤';
  const dateValue = typeof c.reg_date === 'string' ? Date.parse(c.reg_date) : NaN;
  const date = Number.isFinite(dateValue)
    ? (c.lower_bound_only ? 'не раньше ' : '') + dt(dateValue,'d')
    : '❓ Дата не определена';
  const flags = (c.verified ? ' ✅' : '') + (c.premium ? ' ⭐' : '')
    + (c.scam ? ' ⛔' : '') + (c.fake ? ' ⛔' : '');
  const range = (c.confidence_lo && c.confidence_hi)
    ? '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">Диапазон: '
      + esc(String(c.confidence_lo).slice(0,10)) + ' … '
      + esc(String(c.confidence_hi).slice(0,10)) + '</div>'
    : '';
  const extra = []
    .concat(c.participants_count ? [num(c.participants_count) + ' 👥'] : [])
    .concat(c.dc_id ? ['DC' + esc(String(c.dc_id))] : [])
    .concat(c.checked_at ? [ago(c.checked_at)] : []);
  return '<div class="card" style="padding:10px 12px;margin:0 0 6px">'
    + '<div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline">'
    // `min-width:0` и перенос: без них длинный псевдоним не ужимался (дети
    // flex по умолчанию не уже своего содержимого) и уезжал за экран — на
    // 320 обход намерил правый край 342 на двадцати пяти строках подряд.
    + '<div style="font-weight:600;font-size:var(--fs-base);min-width:0;overflow-wrap:anywhere">' + ico + ' '
    + esc(c.entity_name || c.username || (c.entity_id == null ? 'Объект без названия' : String(c.entity_id))) + flags + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(c.type_label || '') + '</div></div>'
    + '<div style="font-size:var(--fs-base);margin-top:3px">📅 ' + esc(date) + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">'
    + esc(c.method_label || '') + '</div>'
    + range
    + (extra.length ? '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">'
        + extra.join(' · ') + '</div>' : '')
    // Дверь к наблюдению: id и тип объекта в строке уже есть, поэтому
    // наблюдение ставится без повторного разбора ссылки. В боте такая кнопка
    // была с самого начала, в мини-аппе — нет, и список наблюдения тоже.
    + '<div style="display:flex;gap:6px;margin-top:8px">'
    + '<button class="btn btn-s" style="flex:1;padding:8px 10px;font-size:var(--fs-sm)" onclick="fwFollow('
    + Number(c.entity_id) + ", '" + escJs(String(c.entity_name || c.username || c.entity_id))
    + '\')">📌 Следить</button>'
    + '<button class="btn btn-s" style="flex:1;padding:8px 10px;font-size:var(--fs-sm)" onclick="openFollows()">👀 Наблюдение</button>'
    + '</div>'
    + '</div>';
}

// ── DM Campaigns ────────────────────────────────────────────────
async function openDmCampaigns(more) {
  // Поля вариантов ставим здесь же: модалка лежит в разметке всегда, а код,
  // до которого нельзя дойти по вызовам, ленивая нарезка оставляет в странице
  // первого открытия (services/miniapp_lazy.py).
  cmpVarMount();
  if (!more) {
    push('s-dmcampaigns');
    txt('dmStats',_spinnerHtml);
    txt('dmList','');
    CUR_DM_CAMPAIGNS = []; DM_CMP_TOTAL = 0;
  }
  try {
    const _off = more ? CUR_DM_CAMPAIGNS.length : 0;
    const d = await api('/api/miniapp/dm_campaigns?limit=50&offset='+_off);
    const cmp = _off ? CUR_DM_CAMPAIGNS.concat(listOf(d, 'campaigns')) : listOf(d, 'campaigns');
    CUR_DM_CAMPAIGNS = cmp;
    const cmpTotal = totalOf(d, cmp);
    DM_CMP_TOTAL = cmpTotal;
    // Счёт по статусам приходит с сервера по ВСЕЙ выборке: посчитанный по
    // загруженной странице, он отвечал «сколько идёт среди свежих пятидесяти».
    const sc = d.status_counts || {};
    const running = sc.running != null ? sc.running : cmp.filter(c=>c.status==='running').length;
    const done = sc.done != null ? sc.done : cmp.filter(c=>c.status==='done').length;
    txt('dmStats',`
      <div class="kpi-card"><div class="kpi-val">${cmpTotal}</div><div class="kpi-lbl">Всего</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:var(--green)">${running}</div><div class="kpi-lbl">Запущено</div></div>
      <div class="kpi-card"><div class="kpi-val">${done}</div><div class="kpi-lbl">Завершено</div></div>
    `);
    txt('m-dm-cnt', cmpTotal+' кампаний');
    if (!cmp.length) { txt('dmList', empty('✉️','Нет кампаний','Нажмите + Новая', {label:'✉️ Новая кампания', fn:'openCmpModal()'})); return; }
    txt('dmList', cmp.map(c=>{
      const tot = c.total_targets||0, snt = c.sent_count||0, fl = c.fail_count||0;
      const pct = tot ? Math.min(100, Math.round((snt+fl)*100/tot)) : 0;
      // Срок считает сервер тем же движком, что выдерживает паузы между
      // отправками. Показываем только пока есть что отправлять.
      const etaTxt = (c.eta_seconds && (c.status==='running'||c.status==='paused'||c.status==='draft'))
        ? ' · ⏳ ~'+humanDur(c.eta_seconds) : '';
      const failTxt = fl ? ` · ❌ ${fl}` : '';
      // Доля ответов — то, ради чего рассылку запускают. Показываем, только
      // когда она посчитана: процента нет — строки нет, а не ноль процентов.
      const replyTxt = _dmReplyTxt(c);
      const bar = (c.status==='running'||c.status==='paused')
        ? `<div style="height:4px;background:var(--bg);border-radius:2px;margin-top:5px;overflow:hidden">
             <div style="height:100%;width:${pct}%;background:var(--green)"></div>
           </div>` : '';
      return `
      <div class="row">
        <div class="row-ico" style="background:var(--bg-blue-16)">✉️</div>
        <div class="row-body tap" onclick="openDmReport(${c.id})" title="Показать отчёт: кому дошло и почему нет">
          <div class="row-name">${esc(c.name)}</div>
          <div class="row-val">${DM_STATUS[c.status]||c.status||'—'} · 🎯 ${esc(DM_TARGET[c.target_type]||c.target_type||'—')} · ${snt}/${tot} отправлено${failTxt}${etaTxt}${replyTxt}</div>
          ${bar}
        </div>
        <div class="row-right" style="display:flex;gap:6px;align-items:center">
          ${c.status==='draft'?`<button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Запустить" onclick="launchDm(${c.id},'draft')">▶</button>`:''}
          ${c.status==='paused'?`<button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Возобновить (продолжит с места остановки)" onclick="launchDm(${c.id},'paused')">▶ Возобновить</button>`:''}
          ${c.status==='running'?`<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Пауза — можно будет возобновить с места остановки" onclick="pauseDm(${c.id})">⏸</button>`:''}
          ${c.status==='failed'?`<button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Повторить запуск (уже отправленным повторно не пойдёт)" onclick="launchDm(${c.id},'failed')">↺ Повторить</button>`:''}
          ${c.status!=='running'?`<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Изменить текст и настройки" onclick="editDm(${c.id})">✏️</button>`:''}
          <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" title="Новая кампания с этим текстом и настройками" onclick="copyDm(${c.id})">📋</button>
          <button class="icon-btn sm danger" onclick="deleteDm(${c.id},'${c.status}', this)" aria-label="Удалить" title="Удалить">🗑</button>
        </div>
      </div>`;
    }).join('') + moreBtn(cmp.length, cmpTotal, 'openDmCampaigns(1)'));
  } catch(e) {
    txt('dmStats','');
    txt('dmList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openDmCampaigns')}));
  }
}

function dmErrRu(raw) {
  const s = String(raw||'').trim();
  if (!s) return '';
  // FLOOD_WAIT_60 и SLOWMODE_WAIT_10 — один и тот же класс с числом в хвосте.
  const key = s.toUpperCase().replace(/[^A-Z_]/g,'').replace(/_+$/,'');
  return DM_ERR_RU[key] || DM_ERR_RU[key.replace(/_WAIT.*$/,'_WAIT')] || s;
}

// Кто за id: в CRM и в спарсенной аудитории имя почти всегда есть, и
// «Пётр» в отчёте читается, а «id 783215441» — нет.
function dmrWho(r) {
  if (r.name) return esc(r.name) + (r.username ? ' · @' + esc(r.username) : '');
  if (r.username) return '@' + esc(r.username);
  return 'Пользователь ' + esc(r.tg_user_id);
}

function dmrRow(src, i) {
  const r = (src === 'rep' ? _DMR_RECENT : _DMR_LOG)[i];
  if (!r) return '';
  const err = r.error_msg ? String(r.error_msg) : '';
  return `<div class="li tap" onclick="dmrTap('${src}',${i})" role="button" tabindex="0">
    <div class="row-body">
      <div class="row-name">${dmrWho(r)}</div>
      <div class="li-sub wrap">${esc(DM_LOG_STATUS[r.status]||r.status)}${
        err ? ' · ' + esc(dmErrRu(err).slice(0, 80)) : ''}${
        r.sent_at ? ' · ' + esc(ago(r.sent_at)) : ''}</div>
    </div><span class="chev">›</span></div>`;
}

// Тап по получателю: длинную причину показываем целиком (в строку влезает
// 80 символов, а суть бывает в хвосте), иначе копируем номер — с ним можно
// найти человека в CRM или передать в другой инструмент.
function dmrTap(src, i) {
  const r = (src === 'rep' ? _DMR_RECENT : _DMR_LOG)[i];
  if (!r) return;
  const err = r.error_msg ? String(r.error_msg) : '';
  if (err.length > 80) { showInfo(err); return; }
  copyToClipboard(String(r.tg_user_id), '📋 Номер скопирован');
}

function dmrCopyIds(src) {
  const rows = (src === 'rep' ? _DMR_RECENT : _DMR_LOG);
  if (!rows.length) return;
  copyToClipboard(rows.map(r=>String(r.tg_user_id)).join('\n'),
    '📋 Скопировано номеров: ' + rows.length);
}

function dmrGoStatus(i) {
  const s = _DMR_STATUSES[i]; if (!s) return;
  openDmLog({status:String(s.status), reason:'', title:(DM_LOG_STATUS[s.status]||String(s.status))});
}

function dmrGoReason(i) {
  const e = _DMR_ERRS[i]; if (!e) return;
  openDmLog({status:'', reason:String(e.reason), title:'Причина недоставки'});
}

async function openDmReport(id) {
  push('s-dmreport');
  _DMR_ID = id;
  txt('dmrBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/dm_campaign/'+id+'/report');
    const c = d.campaign||{};
    txt('dmr-title', c.name || ('Кампания №'+id));
    _DMR_STATUSES = d.by_status||[];
    _DMR_ERRS = d.top_errors||[];
    _DMR_RECENT = d.recent||[];
    const accs = d.by_account||[];
    let h = '';
    // Сколько осталось: экран показывал только исходы уже отправленных, и
    // понять «кампания прошла полностью или встала на трети» было нельзя.
    const sent = Number(c.sent_count||0), fail = Number(c.fail_count||0);
    const tot = Number(c.total_targets||0);
    const left = tot ? Math.max(tot - sent - fail, 0) : 0;
    h += `<div style="display:flex;gap:10px;padding:0 0 10px">
      <div class="kpi-card tap-card" onclick="openDmLog({status:'sent',reason:'',title:'Доставлено'})" role="button" tabindex="0">
        <div class="kpi-val" style="${kpiTone(sent,'green')}">${num(sent)}</div><div class="kpi-lbl">Дошло ›</div></div>
      <div class="kpi-card tap-card" onclick="openDmLog({failed:true,title:'Не дошло'})" role="button" tabindex="0">
        <div class="kpi-val" style="color:${fail?'var(--red)':'var(--hint)'}">${num(fail)}</div><div class="kpi-lbl">Не дошло ›</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:${left?'var(--orange)':'var(--hint)'}">${
        tot ? num(left) : '—'}</div><div class="kpi-lbl">Осталось</div></div>
    </div>`;
    // Кампания, начатая до исправления журнала: часть получателей без id
    // записана без имени — сервер объясняет это словами.
    // Ответили ли вообще: ради ответов рассылку и запускают. Процент — только
    // от тех отправок, по которым ответ ВИДЕН: у аккаунта без сбора входящих
    // мы не знаем, ответили ему или нет, и «нет ответа» было бы враньём.
    h += _dmrRepliesHtml(d.replies) + _dmrVariantsHtml(d.variants);
    h += _dmrFollowupHtml(d.replies);
    h += '<button class="btn btn-s" style="width:100%;margin:0 0 10px"'
      + ' onclick="dmrReportCsv()">📄 Отчёт файлом (CSV)</button>';
    if (d.legacy_note) {
      h += `<div class="li-sub wrap" style="padding:0 4px 10px">${esc(d.legacy_note)}</div>`;
    }
    if (!_DMR_STATUSES.length) {
      h += empty('📭','Отправок ещё не было','Отчёт заполнится, как только кампания начнёт отправлять');
    } else {
      // Каждая строка сводки ведёт к списку тех, кто за числом стоит: раньше
      // отчёт отвечал «заблокировали: 54» и не отвечал «кто именно».
      h += `<div class="sec">Исходы</div><div class="lst">` + _DMR_STATUSES.map((s,i)=>
        `<div class="li tap" onclick="dmrGoStatus(${i})" role="button" tabindex="0">
           <div class="row-body"><div class="row-name">${esc(DM_LOG_STATUS[s.status]||s.status)}</div></div>
           <div class="row-right"><span class="badge b-bl">${num(s.n)}</span></div><span class="chev">›</span></div>`).join('') + `</div>`;
      if (_DMR_ERRS.length) {
        h += `<div class="sec">Частые причины недоставки</div><div class="lst">` + _DMR_ERRS.map((e,i)=>
          `<div class="li tap" onclick="dmrGoReason(${i})" role="button" tabindex="0">
             <div class="row-body"><div class="row-name" style="font-weight:400">${esc(dmErrRu(e.reason))}</div>${
               dmErrRu(e.reason) !== String(e.reason) ? `<div class="li-sub wrap">${esc(e.reason)}</div>` : ''}</div>
             <div class="row-right"><span class="badge b-rd">${num(e.n)}</span></div><span class="chev">›</span></div>`).join('') + `</div>`;
      }
      if (accs.length) {
        // Аккаунт, который сыплет ошибками, чинят в его карточке — тап ведёт
        // туда, а не оставляет владельца с номером на руках. Порядок задаёт
        // сервер: сначала те, у кого больше сбоев, — иначе на большом флоте
        // проблемный аккаунт не попадал в ответ вовсе.
        const accTot = Number(d.accounts_total || accs.length);
        h += `<div class="sec">По аккаунтам${accTot > accs.length
          ? ' · показано ' + num(accs.length) + ' из ' + num(accTot)
          : ''}</div>`;
        if (accTot > accs.length) {
          h += `<div class="li-sub wrap" style="padding:0 4px 6px">Сначала те, у кого больше сбоев.</div>`;
        }
        h += `<div class="lst">` + accs.map(a=>
          `<div class="li tap" onclick="openAccount(${Number(a.account_id)})" role="button" tabindex="0">
             <div class="row-body"><div class="row-name">${esc(a.label||('Аккаунт '+a.account_id))}</div>
               <div class="li-sub wrap">✅ ${num(a.sent||0)} · ❌ ${num(a.failed||0)}</div></div>
             <span class="chev">›</span></div>`).join('') + `</div>`;
      }
      if (_DMR_RECENT.length) {
        h += `<div class="sec">Последние отправки</div><div class="lst">`
           + _DMR_RECENT.slice(0,20).map((r,i)=>dmrRow('rep',i)).join('') + `</div>`;
        // Сколько получателей всего: лента обрезана и сервером, и этим
        // срезом, и раньше число знал только сервер — кнопка обещала «всех»,
        // не говоря, сколько их.
        const recTot = Number(d.recent_total || _DMR_RECENT.length);
        if (recTot > 20) {
          h += moreBtn(Math.min(_DMR_RECENT.length, 20), recTot,
                       `openDmLog({status:'',reason:'',title:'Все получатели'})`);
        }
      }
    }
    txt('dmrBody', h);
  } catch(e) {
    txt('dmrBody', errHtml(errRu(e),'openDmReport('+id+')'));
  }
}

// Список получателей кампании под фильтром: исход (status) или причина
// недоставки (reason). Пустой фильтр — все подряд.
async function openDmLog(q) {
  if (_DMR_ID == null) return;
  _DMRL_Q = {status:(q&&q.status)||'', reason:(q&&q.reason)||'',
             failed:!!(q&&q.failed), replies:!!(q&&q.replies),
             title:(q&&q.title)||'Получатели'};
  _DMRL_OFFSET = 0; _DMRL_TOTAL = 0; _DMR_LOG = [];
  push('s-dmrlog');
  txt('dmrl-title', _DMRL_Q.title);
  txt('dmrlBody',_spinnerHtml);
  loadDmLogPage();
}

// Страница журнала по СМЕЩЕНИЮ. Раньше «Показать ещё» удваивало limit, и на
// пятистах — предел самой ручки — список упирался в стену: кнопка оставалась
// (всего больше показанного), но нажатие уже ничего не добавляло, а «номера»
// копировались те же пятьсот. Для списка, который открывают, чтобы вычистить
// мёртвые контакты, недостижимая запись — это запись, которую не вычистить.
async function loadDmLogPage() {
  if (!_DMRL_Q) return;
  try {
    const p = new URLSearchParams({limit:'100', offset:String(_DMRL_OFFSET)});
    // Ответившие живут в том же экране списка: новый экран ради одного списка
    // владельцу не нужен, а разметка монолита за него платит.
    if (_DMRL_Q.replies) return loadDmRepliesPage(p);
    if (_DMRL_Q.status) p.set('status', _DMRL_Q.status);
    if (_DMRL_Q.reason) p.set('reason', _DMRL_Q.reason);
    if (_DMRL_Q.failed) p.set('failed', '1');
    const d = await api('/api/miniapp/dm_campaign/'+_DMR_ID+'/log?'+p.toString());
    const page = listOf(d, 'items');
    _DMR_LOG = _DMRL_OFFSET ? _DMR_LOG.concat(page) : page;
    _DMRL_TOTAL = totalOf(d, _DMR_LOG);
    if (!_DMR_LOG.length) {
      txt('dmrlBody', empty('📭','Таких получателей нет',
        'По этому фильтру в журнале кампании пока нет ни одной записи'));
      return;
    }
    txt('dmrlBody',
      `<div class="lst">` + _DMR_LOG.map((r,i)=>dmrRow('log',i)).join('') + `</div>`
      + moreBtn(_DMR_LOG.length, _DMRL_TOTAL, 'openDmLogMore()')
      // Список нужен не для чтения, а для работы: выгрузить в другой канал,
      // вычистить из базы, передать коллеге. Без копирования это тупик. Кнопка
      // называет ровно то, что скопирует: «500 из 1 200» — не «1 200».
      + `<button class="btn btn-s" style="width:100%;margin:8px 0" onclick="dmrCopyIds('log')">📋 Скопировать номера (${_DMRL_TOTAL > _DMR_LOG.length ? num(_DMR_LOG.length)+' из '+num(_DMRL_TOTAL) : num(_DMR_LOG.length)})</button>`);
  } catch(e) {
    txt('dmrlBody', errHtml(errRu(e),'loadDmLogPage()'));
  }
}

function openDmLogMore() {
  if (!_DMRL_Q) return;
  _DMRL_OFFSET = _DMR_LOG.length;
  loadDmLogPage();
}

// Правка неидущей кампании: раньше опечатка в тексте означала удалить её и
// собрать заново — заново выбрать аудиторию, темп, лимит на аккаунт, медиа.
function editDm(id) {
  // Объект берём из кэша списка, а не из атрибута: встроенный в onclick
  // JSON.stringify ломался на апострофе в названии («О'Брайен») — апостроф
  // закрывал атрибут раньше времени.
  const c = (CUR_DM_CAMPAIGNS||[]).find(x=>String(x.id)===String(id));
  if (!c) { toast('⚠️ Кампания не найдена — обновите список'); return; }
  openCmpModal();                      // сброс полей и CMP_EDIT_ID=null
  CMP_EDIT_ID = c.id;
  document.getElementById('cmpName').value = c.name || '';
  document.getElementById('cmpText').value = c.text_template || '';
  document.getElementById('cmpLen').textContent = (c.text_template||'').length;
  const p = c.params || {};
  const pc = document.getElementById('cmpPace'); if (pc) pc.value = p.pace || 'normal';
  const pa = document.getElementById('cmpPerAcc'); if (pa) pa.value = p.per_account_daily || '';
  const md = document.getElementById('cmpMedia'); if (md) md.value = p.media_url || '';
  const q = document.getElementById('cmpQuiet'); if (q) q.checked = p.quiet_hours !== false;
  const nf = document.getElementById('cmpNameFb'); if (nf) nf.value = p.name_fallback || '';
  cmpVarFill(p);
  // Аудиторию не трогаем: показываем как есть и блокируем выбор.
  const tt = document.getElementById('cmpTargetType');
  if (tt) {
    const want = c.target_type || 'all_bots';
    // Устаревшие цели (например 'crm') из списка убраны, но кампании с ними
    // ещё живут — без этого поле показало бы пустоту вместо аудитории.
    if (!Array.from(tt.options).some(o=>o.value===want)) {
      tt.add(new Option(DM_TARGET[want] || want, want));
    }
    tt.value = want;
    tt.disabled = true;
  }
  updateCmpTargetBot();
  document.getElementById('cmpBtn').textContent = '💾 Сохранить изменения';
  const sent = c.sent_count || 0;
  if (sent) {
    const e = document.getElementById('cmpErr');
    e.textContent = `Уже отправлено ${sent} — им ушёл прежний текст. Новый получат только оставшиеся.`;
    e.style.display = 'block';
  }
}

// Копия кампании: тот же текст, вложение и темп — для другой аудитории.
// Раньше удачный текст переносили руками через буфер, а настройки (темп,
// лимит на аккаунт, тихие часы, запасное имя) набирали заново. Аудиторию
// НЕ копируем: та же аудитория второй раз — это повторная ЛС тем же людям.
function copyDm(id) {
  const c = (CUR_DM_CAMPAIGNS||[]).find(x=>String(x.id)===String(id));
  if (!c) { toast('⚠️ Кампания не найдена — обновите список'); return; }
  openCmpModal();
  document.getElementById('cmpName').value = (c.name || 'Кампания') + ' · копия';
  document.getElementById('cmpText').value = c.text_template || '';
  document.getElementById('cmpLen').textContent = (c.text_template||'').length;
  const p = c.params || {};
  const pc = document.getElementById('cmpPace'); if (pc) pc.value = p.pace || 'normal';
  const pa = document.getElementById('cmpPerAcc'); if (pa) pa.value = p.per_account_daily || '';
  const md = document.getElementById('cmpMedia'); if (md) md.value = p.media_url || '';
  const q = document.getElementById('cmpQuiet'); if (q) q.checked = p.quiet_hours !== false;
  const nf = document.getElementById('cmpNameFb'); if (nf) nf.value = p.name_fallback || '';
  if (typeof cmpVarFill === 'function') cmpVarFill(p);
  const e = document.getElementById('cmpErr');
  e.textContent = 'Текст и настройки скопированы. Выберите аудиторию: тем, кому уже писала исходная кампания, эта напишет ещё раз.';
  e.style.display = 'block';
}

async function pauseDm(id) {
  if (!await askConfirm('Поставить кампанию на паузу?\n\nОстановится в течение минуты, продолжить можно будет с места остановки.')) return;
  try {
    await api(`/api/miniapp/dm_campaign/${id}/pause`,{method:'POST'});
    toast('⏸ Пауза · остановится в течение минуты');
    openDmCampaigns();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function launchDm(id, status) {
  const resuming = status==='paused';
  // Возобновление безопасно: dm_engine пропускает уже обработанных получателей
  // (dm_campaign_log), поэтому повторной рассылки тем же людям не будет.
  const retrying = status==='failed';
  const msg = resuming
    ? 'Возобновить кампанию? Продолжит с места остановки (уже отправленным повторно не пойдёт).'
    : retrying
      ? 'Повторить запуск? Уже отправленным получателям повторно не пойдёт — движок пропускает их по журналу.'
      : 'Запустить кампанию?';
  if (!await askConfirm(msg + await _dmAudienceNote(id))) return;
  try {
    await api(`/api/miniapp/dm_campaign/${id}/launch`,{method:'POST'});
    toast(resuming ? '▶️ Кампания возобновлена' : retrying ? '↻ Запуск повторён' : '▶️ Кампания запущена');
    openDmCampaigns();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteDm(id, status, _el) {
  // Удаление идущей кампании останавливает рассылку (движок видит исчезнувшую
  // строку и выходит) и стирает журнал отправок — значит и отчёт, и защиту от
  // повторной отправки тем же людям. Об этом надо предупредить.
  const _n = rowName(_el);
  const _nm = _n ? ' «' + _n + '»' : '';
  const msg = status==='running'
    ? 'Удалить ИДУЩУЮ кампанию' + _nm + '?\n\nРассылка остановится, а журнал отправок будет стёрт — отчёт пропадёт, и при новой кампании эти люди смогут получить сообщение повторно.\n\nЕсли нужно просто прерваться — используйте паузу.'
    : 'Удалить кампанию' + _nm + '?\n\nЖурнал отправок будет стёрт вместе с ней: отчёт пропадёт, и при новой кампании эти люди смогут получить сообщение повторно.';
  if (!await askConfirm(msg)) return;
  try {
    await api(`/api/miniapp/dm_campaign/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    openDmCampaigns();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Account Warmup ──────────────────────────────────────────────
function _warmupMode(edit) {
  WARMUP_EDIT_ID = edit || null;
  document.getElementById('warmupAccField').style.display = edit ? 'none' : '';
  document.getElementById('warmupPlanField').style.display = edit ? 'none' : '';
  txt('warmupModalTitle', edit ? '✏️ Изменить план прогрева' : '🌱 Запустить прогрев');
  document.getElementById('warmupBtn').textContent = edit ? '💾 Сохранить' : '🚀 Запустить прогрев';
  ['warmupProfile','warmupNiche'].forEach(id => {
    const sel = document.getElementById(id);
    const keep = sel.querySelector('option[data-keep]');
    if (edit && !keep) sel.insertAdjacentHTML('afterbegin', _WU_KEEP);
    if (!edit && keep) keep.remove();
    if (edit) sel.value = '';
  });
  const det = document.querySelector('#warmupMbg details');
  if (det) det.open = !!edit;
}

function _warmupAccCount() {
  const n = document.getElementById('warmupAccSel').selectedOptions.length;
  txt('warmupAccCnt', n ? '· выбрано '+n : '');
  const b = document.getElementById('warmupBtn');
  if (!WARMUP_EDIT_ID) b.textContent = n>1 ? `🚀 Запустить прогрев · ${n} акк.` : '🚀 Запустить прогрев';
}

function _warmupAccAll(on) {
  [...document.getElementById('warmupAccSel').options].forEach(o => { if (o.value) o.selected = on; });
  _warmupAccCount();
}

function openWarmupEdit(planId) {
  const p = _WU_PLANS.find(x => x.id === planId); if (!p) return;
  document.getElementById('warmupErr').textContent='';
  document.getElementById('warmupBtn').disabled=false;
  _warmupMode(planId);
  document.getElementById('warmupChannels').value='';
  document.getElementById('warmupDaily').value = p.daily_actions || '';
  document.getElementById('warmupDays').value = p.target_days || '';
  txt('warmupModalTitle', '✏️ ' + esc(p.first_name||p.phone||'План') + ' · день ' + (p.current_day||0));
  document.getElementById('warmupMbg').classList.add('show');
}

async function openWarmupModal() {
  document.getElementById('warmupErr').textContent='';
  document.getElementById('warmupBtn').disabled=false;
  _warmupMode(null);
  document.getElementById('warmupChannels').value='';
  document.getElementById('warmupDaily').value='';
  document.getElementById('warmupDays').value='';
  applyFormPrefs('warmup', {plan:'warmupPlan', profile:'warmupProfile', niche:'warmupNiche', daily:'warmupDaily', days:'warmupDays'});
  document.getElementById('warmupMbg').classList.add('show');
  accPickerSearchBox('warmupAccSel', _warmupLoadAccs);
  _warmupLoadAccs('');
}

// Отбор активных считает СЕРВЕР (?filter=active), а не клиент по загруженной
// странице. Прежний клиентский фильтр врал в обе стороны: acc_status у здорового
// аккаунта бывает NULL (эндпоинт отдаёт его как 'ok') — такой аккаунт из прогрева
// выпадал; а выключенный аккаунт со старым acc_status='active' в список попадал,
// хотя прогревать его нечем. Серверный срез ещё и отбрасывает banned/spamblock и
// тех, кто в cooldown.
async function _warmupLoadAccs(q) {
  const sel = document.getElementById('warmupAccSel');
  sel.innerHTML='<option value="">Загрузка…</option>';
  try {
    const r = await accPickerLoad('active', q);
    sel.innerHTML = r.accs.length
      ? r.accs.map(a=>`<option value="${a.id}">${esc(a.first_name||a.phone)} · ${esc(a.phone||'')}</option>`).join('')
      : `<option value="">${q ? 'По запросу активных не найдено' : 'Нет активных аккаунтов'}</option>`;
    _warmupAccCount();
    accPickerSetNote('warmupAccSel', accPickerNote(r));
  } catch(e) {
    sel.innerHTML='<option value="">Ошибка загрузки</option>';
    accPickerSetNote('warmupAccSel', '⚠️ ' + errRu(e,'Аккаунты не загрузились'));
  }
}

function closeWarmupModal() { document.getElementById('warmupMbg').classList.remove('show'); }

async function bulkWarmup() {
  // «ВСЕХ активных без плана» — набор заметно уже, чем «все активные»: из него
  // выпадают заблокированные и те, у кого план уже идёт. Считаем его же.
  const wuT = await massTargets('warmup_bulk');
  if (wuT && wuT.total === 0) {
    toast('⚠️ Нет подходящих аккаунтов: все уже греются или недоступны');
    return;
  }
  if (!await askConfirm('Запустить прогрев для активных аккаунтов без плана'
      + massScaleCapped(wuT, 'аккаунт', 'аккаунта', 'аккаунтов')
      + '?\nРежим: обычный, поведение: смешанное.')) return;
  toast('🔥 Запускаю массовый прогрев…');
  try {
    const r = await api('/api/miniapp/warmup/bulk_start', {method:'POST', body:JSON.stringify({plan_type:'standard', profile_type:'mixed', niche:'general'})});
    toast(r.started>0 ? `✅ Прогрев запущен для ${r.started} аккаунтов` + (r.left>0 ? ` · ещё ${r.left} без плана — нажмите снова` : '') : (r.note||'Нет подходящих аккаунтов'));
    openWarmup();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function submitWarmup() {
  const plan_type = document.getElementById('warmupPlan').value;
  const profile_type = document.getElementById('warmupProfile').value;
  const niche = document.getElementById('warmupNiche').value;
  const custom_channels = document.getElementById('warmupChannels').value.trim();
  const dailyRaw = document.getElementById('warmupDaily').value.trim();
  const daysRaw = document.getElementById('warmupDays').value.trim();
  const errEl = document.getElementById('warmupErr');
  errEl.textContent='';
  const btn = document.getElementById('warmupBtn');
  const btnText = btn.textContent;
  if (WARMUP_EDIT_ID) {
    const payload = {};
    if (profile_type) payload.profile_type = profile_type;
    if (niche) payload.niche = niche;
    if (custom_channels) payload.custom_channels = custom_channels;
    if (dailyRaw) payload.daily_actions = parseInt(dailyRaw);
    if (daysRaw) payload.target_days = parseInt(daysRaw);
    btn.disabled=true; btn.textContent='Сохраняю…';
    try {
      const r = await api('/api/miniapp/warmup/'+WARMUP_EDIT_ID, {method:'PUT', body:JSON.stringify(payload)});
      toast(`💾 План обновлён: ${r.daily_actions} действ./день, ${r.target_days} дн.` + (r.status==='paused'?' · остаётся на паузе':''));
      closeWarmupModal(); openWarmup();
    } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
    finally { btn.disabled=false; btn.textContent=btnText; }
    return;
  }
  const ids = [...document.getElementById('warmupAccSel').selectedOptions].map(o=>parseInt(o.value)).filter(Boolean);
  if (!ids.length) { errEl.textContent='Выберите аккаунт'; return; }
  // Сервер (`_WARMUP_MANY_MAX`) отбивает ВЕСЬ запрос, если выбрано больше:
  // без этой проверки владелец узнавал о пределе уже после отбора.
  if (ids.length > WARMUP_MANY_MAX) {
    errEl.textContent = 'За раз — не больше ' + num(WARMUP_MANY_MAX)
      + ' аккаунтов. Сейчас их ' + num(ids.length) + '.';
    return;
  }
  const payload = ids.length===1 ? {account_id: ids[0]} : {account_ids: ids};
  Object.assign(payload, {plan_type, profile_type, niche});
  if (custom_channels) payload.custom_channels = custom_channels;
  if (dailyRaw) payload.daily_actions = parseInt(dailyRaw);
  if (daysRaw) payload.target_days = parseInt(daysRaw);
  saveFormPrefs('warmup', {plan:plan_type, profile:profile_type, niche, daily:dailyRaw, days:daysRaw});
  btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const r = await api('/api/miniapp/warmup',{method:'POST',body:JSON.stringify(payload)});
    if (ids.length===1) {
      const chNote = r.custom_channels ? `, ${r.custom_channels} своих каналов` : '';
      toast(`🌱 Прогрев запущен (#${r.op_id}): ${r.daily_actions} действ./день${chNote}`);
    } else {
      const ref = r.refused||[];
      let msg = `🌱 Прогрев запущен: ${r.started} из ${ids.length}`;
      if (ref.length) msg += ` · не запущено ${ref.length}: ${ref[0].reason}`;
      toast(msg);
      if (!r.started) { errEl.textContent = ref.length ? ref[0].reason : 'Ни один аккаунт не подошёл'; return; }
    }
    closeWarmupModal();
    openWarmup();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent=btnText; }
}

// Пауза и возобновление всех планов разом — по одному запросу на план через
// те же ручки, что и кнопки строки (проверки возобновления — те же).
async function warmupBulk(action) {
  const want = action==='pause' ? 'active' : 'paused';
  const ids = _WU_PLANS.filter(p => p.status===want && (action==='pause' || !p.health || p.health.resumable!==false)).map(p=>p.id);
  if (!ids.length) { toast(action==='pause' ? 'Нет активных планов' : 'Нет планов, которые можно возобновить'); return; }
  if (!await askConfirm((action==='pause'?'Поставить на паузу':'Возобновить')+` планов прогрева: ${ids.length}?`)) return;
  let ok = 0, fail = 0, firstErr = '';
  for (const id of ids) {
    try { await api(action==='pause' ? `/api/miniapp/warmup/${id}/pause` : `/api/miniapp/warmup/${id}/resume`, {method:'POST'}); ok++; }
    catch(e) { fail++; if (!firstErr) firstErr = errRu(e,'Ошибка'); }
  }
  toast((action==='pause'?'⏸ На паузе: ':'▶ Возобновлено: ')+ok + (fail?` · не вышло ${fail}: ${firstErr}`.substring(0,160):''));
  openWarmup();
}

async function openWarmup(more) {
  // Планы листаются: флот из двух сотен аккаунтов давал ровно 50 строк, а
  // «Всего планов» рядом показывало настоящее число — экран противоречил сам
  // себе, и плана за пятидесятым нельзя было ни открыть, ни остановить.
  if (more) { openWarmupPage(true); return; }
  push('s-warmup');
  _WU_PLANS = []; _WU_PAGE = null;
  txt('warmupStats',_spinnerHtml);
  txt('warmupList','');
  const warnBox = document.getElementById('warmupWarn');
  if (warnBox) { warnBox.style.display='none'; warnBox.innerHTML=''; }
  try {
    const d = await api('/api/miniapp/warmup?limit=50&offset=0');
    const att = d.attention||0;
    txt('warmupStats',`
      <div class="kpi-card"><div class="kpi-val">${d.total||0}</div><div class="kpi-lbl">Всего планов</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.active,'green')}">${d.active||0}</div><div class="kpi-lbl">Активных</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:${att?'var(--orange,#f59e0b)':'var(--hint)'}">${att}</div><div class="kpi-lbl">Требуют внимания</div></div>
    `);
    txt('m-warmup-val',`${d.active||0} активных · ${d.total||0} планов${att?' · '+att+' ⚠️':''}`);
    if (warnBox && att) {
      warnBox.innerHTML = `<div style="background:var(--bg2);border-left:3px solid var(--orange,#f59e0b);border-radius:8px;padding:10px 12px;font-size:var(--fs-md)">
        ⚠️ ${att} ${att===1?'план стоит':'планов стоят'} и сами не пойдут: аккаунт забанен, выключен, ограничен или не отвечает.
        Такие планы отмечены ниже — откройте план, чтобы увидеть, на чём именно он споткнулся.</div>`;
      warnBox.style.display = '';
    }
    const plans = d.plans||[];
    _WU_PLANS = plans;
    _WU_PAGE = d.page||null;
    const bulkBox = document.getElementById('warmupBulk');
    if (bulkBox) bulkBox.style.display = plans.some(p=>p.status==='active'||p.status==='paused') ? 'flex' : 'none';
    wuSessions();
    if (!plans.length) { txt('warmupList', empty('🌱','Нет планов прогрева','Нажмите + Запустить', {label:'🌱 Запустить прогрев', fn:'openWarmupModal()'})); return; }
    warmupRenderList();
  } catch(e) {
    txt('warmupStats','');
    txt('warmupList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openWarmup')}));
  }
}

function warmupRenderList() {
  txt('warmupList', _WU_PLANS.map(p=>{
      const h = p.health || {state:'running', label:(WARMUP_STATUS[p.status]||p.status), hint:'', resumable:p.status==='paused'};
      const col = WARMUP_STATE_COLOR[h.state] || 'var(--hint)';
      return `
      <div class="row" style="border-left:3px solid ${col}">
        <div class="row-ico" style="background:var(--bg-green-16)">🌱</div>
        <div class="row-body" onclick="openWarmupLog(${p.id})" style="cursor:pointer">
          <div class="row-name">${esc(p.first_name||p.phone)} ${WARMUP_PLAN[p.plan_type]||p.plan_type||'—'}</div>
          <div class="row-val">${esc(h.label)} · День ${p.current_day||0}/${p.target_days||0}</div>
          ${h.hint?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:3px;line-height:1.35">${esc(h.hint)}</div>`:''}
        </div>
        <div class="row-right" style="display:flex;gap:5px">
          ${p.pause_reason==='restricted'?`<button class="btn btn-g" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="openRehab()" title="Восстановление">🩹</button>`:''}
          ${p.status==='active'?`<button class="btn btn-o" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="pauseWarmupPlan(${p.id})" aria-label="Приостановить прогрев">⏸</button>`:''}
          ${(p.status==='paused'&&h.resumable)?`<button class="btn btn-g" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="resumeWarmupPlan(${p.id})" aria-label="Возобновить прогрев">▶</button>`:''}
          ${(p.status==='active'||p.status==='paused')?`<button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="openWarmupEdit(${p.id})" aria-label="Изменить план" title="Изменить темп, дни, характер">✏️</button>`:''}
          ${(p.status==='active'||p.status==='paused')?`<button class="btn btn-o" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="cancelWarmupPlan(${p.id})" aria-label="Остановить">⏹</button>`:''}
          <button class="icon-btn sm danger" onclick="deleteWarmupPlan(${p.id}, this)" aria-label="Удалить" title="Удалить">🗑</button>
        </div>
      </div>`;
    }).join('')
      + UI.more({shown: _WU_PLANS.length,
                 total: _WU_PAGE ? _WU_PAGE.total : null,
                 maybeMore: !!(_WU_PAGE && _WU_PAGE.has_more), fn: 'warmupMore',
                 allLabel: 'Показаны все планы прогрева'}));
}

// Догрузка следующей страницы планов. Шапка и счётчики уже на экране —
// перерисовываем только список, иначе каждая догрузка мигала бы всем экраном.
async function openWarmupPage() {
  try {
    const d = await api('/api/miniapp/warmup?limit=50&offset=' + _WU_PLANS.length);
    _WU_PLANS = _WU_PLANS.concat(d.plans || []);
    _WU_PAGE = d.page || null;
    warmupRenderList();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить планы')); }
}

function warmupMore() { openWarmupPage(); }

// Сессии прогрева, заведённые в боте (несколько аккаунтов и список целей,
// обход раз в сутки). Блок под планами появляется, только если такие сессии
// есть. kind: '' — перечитать список; 'log' — журнал сессии id; 'active' или
// 'paused' — сменить состояние; 'delete' — удалить после подтверждения.
async function wuSessions(kind, id) {
  let box = document.getElementById('wuSess');
  const list = document.getElementById('warmupList');
  if (!box && list) { box = document.createElement('div'); box.id = 'wuSess'; list.insertAdjacentElement('afterend', box); }
  if (!box || box.dataset.busy) return;
  const scope = _editorAuth(), here = () => box.isConnected && scope === _editorAuth();
  const base = '/api/miniapp/warmup/sessions';
  box.dataset.busy = '1';
  try {
    if (kind === 'log') {
      const d = await api(base + '/' + Number(id));
      if (!here()) return;
      const el = document.getElementById('wuSessLog' + Number(id));
      if (el) el.innerHTML = (d.log || []).map(l => '<div class="li-sub">' + (l.success ? '✅ ' : '❌ ') +
        esc(l.action) + (l.target ? ' → ' + esc(l.target) : '') + (l.account_name ? ' · ' + esc(l.account_name) : '') + '</div>').join('')
        || '<div class="li-sub">Действий ещё не было</div>';
      if (el && d.truncated) el.insertAdjacentHTML('beforeend', '<div class="li-sub">Показаны последние 15 действий</div>');
      return;
    }
    if (kind === 'delete' && !await askConfirm('Удалить сессию прогрева #' + Number(id) + '? Журнал её действий тоже удалится.')) return;
    if (kind === 'delete') await api(base + '/' + Number(id), {method:'DELETE'});
    else if (kind) await api(base + '/' + Number(id) + '/status', {method:'POST', body:JSON.stringify({status:kind})});
    const d = await api(base);
    if (!here()) return;
    const rows = d.sessions || [];
    // Строка без номера сессии не рисуется вовсе: её кнопки звали бы
    // /warmup_sessions/NaN, а её журнал получал бы id `wuSessLogundefined` —
    // живой обход находил по два таких узла с одним id. И каждое число идёт
    // через num(), а подпись через oneOf(): поле, которого в ответе нет,
    // печаталось на экране словом «undefined», и владелец читал его как
    // НАЗВАНИЕ, а не как «данных нет».
    const _wuRows = rows.filter(s => Number.isFinite(Number(s && s.id)));
    box.innerHTML = !_wuRows.length ? '' : '<div class="sec">Сессии прогрева из бота</div>' + _wuRows.map(s =>
      '<div class="li" style="cursor:default;align-items:flex-start"><div class="li-body">' +
      '<div class="li-name">Сессия #' + Number(s.id) + ' · ' + esc(oneOf(s.plan_label, 'план без названия')) + '</div>' +
      '<div class="li-sub">' + esc(oneOf(s.status_label, 'состояние неизвестно')) + ' · день ' + num(s.current_day) + ' из ' + num(s.target_days) + ' · ' +
      num(s.accounts) + ' акк. → ' + num(s.targets) + ' целей · до ' + num(s.daily_actions) + ' действий в день</div>' +
      '<div id="wuSessLog' + s.id + '"></div><div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">' +
      '<button type="button" class="btn btn-s" style="min-height:40px" onclick="wuSessions(\'log\',' + s.id + ')">Журнал</button>' +
      '<button type="button" class="btn btn-s" style="min-height:40px" onclick="wuSessions(\'' + (s.status === 'active' ? 'paused' : 'active') + '\',' + s.id + ')">' +
      (s.status === 'active' ? 'Пауза' : 'Вернуть в работу') + '</button>' +
      '<button type="button" class="btn btn-s" style="min-height:40px" onclick="wuSessions(\'delete\',' + s.id + ')">Удалить</button>' +
      '</div></div></div>').join('') + (d.has_more ? '<div class="li-sub">Показаны 50 последних из ' + num(d.total) + '</div>' : '');
  } catch (e) {
    if (here()) toast('⚠️ ' + errRu(e, 'Не удалось загрузить сессии прогрева'));
  } finally {
    delete box.dataset.busy;
  }
}

function _dmrRepliesHtml(r) {
  if (!r || !Number(r.sent || 0)) return '';
  const val = r.share === null || r.share === undefined ? '—' : (r.share + '%');
  const tone = r.share === null || r.share === undefined ? 'color:var(--hint)'
    : kpiTone(Number(r.share), 'green');
  return `<div style="display:flex;gap:10px;padding:0 0 10px">
      <div class="kpi-card tap-card" onclick="openDmLog({replies:true,title:'Кто ответил'})"
           role="button" tabindex="0">
        <div class="kpi-val" style="${tone}">${num(r.replied || 0)}</div>
        <div class="kpi-lbl">Ответили ›</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${tone}">${val}</div>
        <div class="kpi-lbl">Доля ответов</div></div>
    </div>
    <div class="li-sub wrap" style="padding:0 4px 10px">${esc(r.note || '')}</div>`;
}

// A/B-варианты текста. Поля создаёт модуль, а не монолит index.html: монолиту
// расти нельзя. Один текст — поля пустые, и кампания ведёт себя как прежде.
function cmpVarMount() {
  const nf = document.getElementById('cmpNameFb');
  if (!nf || document.getElementById('cmpVarB')) return;
  const box = document.createElement('div');
  // Своё имя блоку нужно, чтобы отметка «поля уже заполнены» лежала на нём, а
  // не в переменной модуля (см. cmpVarSeen). Имени нет в mini_app/lazy_boot.txt,
  // поэтому ленивую нарезку оно никуда не пришпиливает.
  box.id = 'cmpVarBox';
  box.style.marginTop = '10px';
  box.innerHTML = '<label style="font-size:var(--fs-sm);color:var(--hint)">'
    + 'A/B-варианты текста (необязательно)</label>'
    + '<textarea id="cmpVarB" rows="3" maxlength="4096" class="ff-control ff-gap"'
    + ' placeholder="Вариант B — второй текст"></textarea>'
    + '<textarea id="cmpVarC" rows="3" maxlength="4096" class="ff-control ff-gap"'
    + ' placeholder="Вариант C — третий текст"></textarea>'
    + '<div class="li-sub wrap">Кому какой вариант — решает продукт, по одному'
    + ' и тому же правилу: при перезапуске человек получит тот же текст.'
    + ' Сравнение по ответам появится в отчёте кампании.</div>';
  nf.parentNode.insertBefore(box, nf.nextSibling);
  cmpVarSeen(box);
}

// Модалку открывают кнопки монолита index.html, которому расти нельзя.
// Обёртка над openCmpModal не годится (ссылка-значение тянет код в первый
// экран: +409 Б gzip), и за `#cmpMbg` следить тоже нельзя — это селектор из
// mini_app/lazy_boot.txt, и упоминание пришпиливает функцию туда же. Поэтому
// следим за СВОИМ блоком: появился на экране — модалку открыли.
// Отметка «поля уже заполнены» живёт НА САМОМ блоке (data-filled), а не в
// переменной модуля: переменная модуля — это код, исполняемый при загрузке
// модуля, а он запрещён (tests/test_miniapp_app_modules_load_order.py).
function cmpVarSeen(box) {
  if (typeof IntersectionObserver !== 'function') return;
  new IntersectionObserver(function (es) {
    if (!es.some(e => e.isIntersecting)) return;
    // Правка и копия заполняют поля сами, сразу после открытия: их значения
    // не трогаем, иначе владелец потерял бы свой же текст.
    if (box.dataset.filled === '1') box.dataset.filled = '';
    else cmpVarFill(null);
  }).observe(box);
}

function cmpVarFill(p) {
  cmpVarMount();
  const box = document.getElementById('cmpVarBox');
  if (p && box) box.dataset.filled = '1';
  const v = (p && p.variants) || [];
  const b = document.getElementById('cmpVarB'); if (b) b.value = v[0] || '';
  const c = document.getElementById('cmpVarC'); if (c) c.value = v[1] || '';
}

function cmpVarValues() {
  return [document.getElementById('cmpVarB')?.value || '',
          document.getElementById('cmpVarC')?.value || ''].map(x => x.trim()).filter(Boolean);
}

// Сравнение вариантов в отчёте: победителя объявляем, только когда он есть.
function _dmrVariantsHtml(v) {
  if (!v || !(v.items || []).length) return '';
  const rows = v.items.map(function (it) {
    const val = it.share === null || it.share === undefined ? '—' : (it.share + '%');
    const win = v.winner !== null && v.winner !== undefined && it.variant === v.winner;
    return '<div class="li"><div class="row-body"><div class="row-name">'
      + (win ? '🏆 ' : '') + 'Вариант ' + esc(it.label) + '</div>'
      + '<div class="li-sub wrap">Ответили ' + num(it.replied || 0) + ' из '
      + num(it.measured || 0) + ', по которым ответ виден'
      + _dmrVariantMoney(it) + '</div></div>'
      + '<div class="row-right"><span class="badge b-bl">' + esc(val) + '</span></div></div>';
  }).join('');
  return '<div class="sec">A/B-варианты</div><div class="lst">' + rows + '</div>'
    + (v.verdict ? '<div class="li-sub wrap" style="padding:6px 4px 10px">'
        + esc(v.verdict) + '</div>' : '')
    + (v.money_verdict ? '<div class="li-sub wrap" style="padding:0 4px 10px">💰 '
        + esc(v.money_verdict) + '</div>' : '')
    + _dmrKeepWinnerHtml(v);
}

// Самое дешёвое касание — второе по тому, кто первое уже видел. Собрать его
// руками (выгрузить журнал, вычесть ответивших, вставить список) на тысяче
// получателей не делает никто, поэтому кнопка стоит прямо в отчёте.
function _dmrFollowupHtml(r) {
  if (!r || !Number(r.sent || 0)) return '';
  return '<button class="btn btn-s" style="width:100%;margin:0 0 10px" '
    + 'onclick="dmrFollowup()">📣 Собрать дожим по молчавшим</button>';
}

async function dmrFollowup() {
  const id = _DMR_ID;
  if (id == null) return;
  let d;
  try {
    d = await api('/api/miniapp/dm_campaign/' + id + '/followup');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось посчитать молчавших')); return; }
  // Сколько их — считает база, и только по тем аккаунтам, где ответ вообще
  // виден. Поэтому и число, и объяснение берём с сервера, а не считаем тут.
  if (!Number(d.silent || 0) || !(d.targets || []).length) {
    toast('📭 ' + (d.note || 'Дожимать некого')); return;
  }
  if (!await askConfirm('Собрать черновик «' + (d.name || 'Дожим') + '»?\n\n'
      + (d.note || ''))) return;
  try {
    // Создаёт кампанию ОДНА дверь на весь продукт — та же, что и обычную
    // (ратчет tests/test_dm_campaign_single_create_route.py). Дожим идёт
    // через неё со своим списком получателей, а не заводит вторую.
    const r = await api('/api/miniapp/dm_campaigns', {
      method: 'POST',
      body: JSON.stringify({name: d.name, text: d.text,
                            target_type: 'import_list', import_list: d.targets})
    });
    const n = Number(r.total_targets || d.targets.length);
    toast('✅ Черновик собран: ' + num(n) + ' '
      + plural(n, 'получатель', 'получателя', 'получателей'));
    openDmCampaigns();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось собрать дожим')); }
}

// Продают не ответы. Текст, на который охотно спрашивают «сколько стоит?» и
// никто не покупает, выигрывал A/B и проигрывал кассе. Суммы печатаются ПО
// ВАЛЮТАМ: рубли с евро в одно число не складываются.
function _dmrVariantMoney(it) {
  const rev = it.revenue || [];
  if (!it.buyers && !rev.length) return '';
  const money = rev.map(function (r) {
    return num(Math.round((r.total_cents || 0) / 100)) + ' ' + esc(r.currency || '');
  }).join(' + ');
  const who = it.buyers
    ? num(it.buyers) + ' ' + plural(it.buyers, 'покупатель', 'покупателя', 'покупателей')
    : '';
  return '<br>💰 ' + [who, money].filter(Boolean).join(' · ');
}

// Победителя мало назвать — на него надо перевести ОСТАВШУЮСЯ аудиторию, и
// это делалось руками: скопировать текст, стереть варианты, пересоздать
// кампанию. Кнопка стоит ровно там, где победитель и назван.
function _dmrKeepWinnerHtml(v) {
  const has = v.forced !== null && v.forced !== undefined;
  if (has) {
    const it = (v.items || []).filter(function (x) { return x.variant === v.forced; })[0];
    return '<div class="li-sub wrap" style="padding:0 4px 6px">🏆 Всем оставшимся пишем '
      + 'вариантом ' + esc((it && it.label) || String(v.forced)) + '.</div>'
      + '<button class="btn btn-s" style="width:100%;margin:0 0 10px" '
      + 'onclick="dmrKeepWinner(true)">↩️ Вернуть чередование вариантов</button>';
  }
  if (v.winner === null || v.winner === undefined) return '';
  const it = (v.items || []).filter(function (x) { return x.variant === v.winner; })[0];
  return '<button class="btn btn-s" style="width:100%;margin:0 0 10px" '
    + 'onclick="dmrKeepWinner(false)">🏆 Писать всем оставшимся вариантом '
    + esc((it && it.label) || '') + '</button>';
}

async function dmrKeepWinner(off) {
  if (!off && !await askConfirm('Писать всем оставшимся победившим вариантом?\n\n'
      + 'Уже отправленным это ничего не меняет, а тексты кампании остаются на '
      + 'месте: отчёт по вариантам продолжит читаться как раньше. Вернуть '
      + 'чередование можно тем же тапом.')) return;
  try {
    await api('/api/miniapp/dm_campaign/' + _DMR_ID + '/keep_winner',
      {method: 'POST', body: JSON.stringify({off: !!off})});
    toast(off ? '↩️ Чередование вариантов вернули' : '🏆 Победивший вариант закреплён');
    openDmReport(_DMR_ID);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить вариант')); }
}

// Кто ответил: строка ведёт в саму переписку, а не в ещё один список чисел.
async function loadDmRepliesPage(p) {
  try {
    const d = await api('/api/miniapp/dm_campaign/' + _DMR_ID + '/replies?' + p.toString());
    const page = listOf(d, 'items');
    _DMR_LOG = _DMRL_OFFSET ? _DMR_LOG.concat(page) : page;
    _DMRL_TOTAL = totalOf(d, _DMR_LOG);
    if (!_DMR_LOG.length) {
      txt('dmrlBody', empty('📭', 'Ответивших пока нет',
        'Ответом считаем входящее от того же человека после нашей отправки'));
      return;
    }
    txt('dmrlBody', '<div class="lst">' + _DMR_LOG.map(function (r, i) {
      // Номера может не быть вовсе: «ID undefined» читается как поломка.
      const _pid = Number(r.peer_user_id || 0);
      const nm = r.name || (r.username ? '@' + r.username
                : (_pid ? 'ID ' + _pid : 'Без имени'));
      const when = r.reply_at ? dt(r.reply_at) : '';
      const vr = r.variant === null || r.variant === undefined ? ''
        : ' · вариант ' + esc(String.fromCharCode(65 + Number(r.variant)));
      return '<div class="li tap" onclick="dmrOpenPeer(' + i + ')" role="button" tabindex="0">'
        + '<div class="row-body"><div class="row-name">' + esc(nm) + '</div>'
        + '<div class="li-sub wrap">Ответ ' + esc(when) + esc(vr) + '</div></div>'
        + '<span class="chev">›</span></div>';
    }).join('') + '</div>' + moreBtn(_DMR_LOG.length, _DMRL_TOTAL, 'openDmLogMore()'));
  } catch (e) {
    txt('dmrlBody', errHtml(errRu(e), 'loadDmLogPage()'));
  }
}

function dmrOpenPeer(i) {
  const r = (_DMR_LOG || [])[i];
  if (!r) { toast('⚠️ Строка не найдена — обновите список'); return; }
  if (typeof openInboxWith !== 'function') {
    toast('⚠️ Переписки ещё не загрузились — попробуйте ещё раз');
    return;
  }
  openInboxWith(r.peer_user_id, r.name);
}

// Отчёт файлом: на экране его листают, а работают с ним в таблице — вычистить
// мёртвые контакты, отдать коллеге, сверить с площадкой. Собирает файл сервер
// тем же журналом, а не экран из загруженной страницы.
function dmrReportCsv() {
  if (_DMR_ID == null) { toast('⚠️ Сначала откройте отчёт кампании'); return; }
  return openTicketLink('/api/miniapp/dm_campaign/' + _DMR_ID + '/report.csv',
    '✅ Файл отчёта кампании открывается…');
}

// Доля ответов в строке списка: пусто, пока мерить не на чем.
function _dmReplyTxt(c) {
  if (!c || c.reply_share === null || c.reply_share === undefined) return '';
  return ' · 💬 ' + c.reply_share + '% ответов из ' + num(c.reply_measured || 0);
}

// Кого рассылка тронет НА САМОМ ДЕЛЕ — до запуска, а не в отчёте, когда
// аккаунты уже писали. Аудиторию считает тем же чтением, что и движок:
// получатели, отсев реестра «не писать», прошлые прогоны, срок по темпу.
// Сбой подсчёта не блокирует запуск (решать владельцу), но и не рисует ноль:
// ноль здесь читался бы как «рассылка никого не тронет».
async function _dmAudienceNote(id) {
  try {
    const d = await api('/api/miniapp/dm_campaign/' + Number(id) + '/audience');
    if (!d || !d.ok) return '\n\nАудиторию посчитать не удалось — запуск покажет её в отчёте.';
    const n = Number(d.targets || 0);
    if (!n) {
      return '\n\n⚠️ Получателей сейчас НЕТ: всем из этой аудитории уже писали, '
        + 'либо они в реестре «не писать». Запуск закончится ничем.';
    }
    let s = '\n\nПолучит сообщение: ' + num(n) + ' '
      + plural(n, 'человек', 'человека', 'человек');
    if (d.eta_seconds) s += ' · займёт ~' + humanDur(d.eta_seconds);
    if (d.opted_out) s += '\nПропустим по реестру «не писать»: ' + num(d.opted_out);
    if (d.already) s += '\nУже обработано в прошлых прогонах: ' + num(d.already);
    // Просил не писать, но в реестре его нет: реестр наполняет тап оператора, а
    // просьба осталась словами в переписке. Запрета нет — решает владелец, — но
    // сказать об этом надо ДО запуска, а не в отчёте.
    if (d.asked_stop_note) s += '\n\n⚠️ ' + d.asked_stop_note;
    return s;
  } catch (e) {
    return '\n\nАудиторию посчитать не удалось (' + errRu(e) + ').';
  }
}

// ── Запущенные кампании (волны по нескольким ресурсам) ──────────────────────
//
// Запустить кампанию было можно, посмотреть одну — по идентификатору, а
// списка не было: id жил в памяти экрана, и закрытое приложение уносило волну
// навсегда. Раздел создаёт себе место само (разметка страницы только
// сокращается) и зовётся из загрузки экрана рассылок.
// GET /api/miniapp/campaigns/launched
function _waveBox() {
  let box = document.getElementById('waveList');
  if (box) return box;
  const anchor = document.getElementById('cmpList');
  if (!anchor || !anchor.parentNode) return null;
  box = document.createElement('div');
  box.id = 'waveList';
  anchor.parentNode.insertBefore(box, anchor.nextSibling);
  return box;
}

async function loadLaunchedCampaigns() {
  const box = _waveBox(); if (!box) return;
  box.innerHTML = _spinnerHtml;
  let d;
  try {
    d = await api('/api/miniapp/campaigns/launched?limit=20&offset=0');
    if (d?.ok !== true || !Array.isArray(d.items) || !Number.isSafeInteger(d.total))
      throw new Error('Кампании не загрузились');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Кампании не загрузились'),
                            'loadLaunchedCampaigns()');
    return;
  }
  window._WAVES = {rows: d.items, total: d.total, note: d.note};
  _wavePaint();
}

async function waveMore() {
  const st = window._WAVES; if (!st) return;
  const d = await api('/api/miniapp/campaigns/launched?limit=20&offset=' + st.rows.length)
    .catch(e => { toast('Не дочитал список: ' + errRu(e, 'ошибка')); throw e; });
  if (d?.ok !== true || !Array.isArray(d.items)) { toast('Не дочитал список'); return; }
  st.rows = st.rows.concat(d.items);
  if (Number.isSafeInteger(d.total)) st.total = d.total;
  _wavePaint();
}

function _wavePaint() {
  const st = window._WAVES, box = document.getElementById('waveList');
  if (!st || !box) return;
  const head = '<div class="sec-row" style="margin-top:4px"><div class="sec">'
    + 'Кампании по нескольким ресурсам</div></div>';
  if (!st.total) {
    box.innerHTML = head + '<div class="lst-more-note">Таких кампаний ещё не было. '
      + 'Здесь окажется каждая запущенная волна — вместе с тем, что по ней уже '
      + 'сделано.</div>';
    return;
  }
  box.innerHTML = head + '<div class="lst">' + st.rows.map(c => `<div class="li tap"
      onclick="openCampaignProgress(${Number(c.id)})">
      <div class="ava ava-orange">🌊</div>
      <div class="li-body"><div class="li-name">${esc(c.name || 'Кампания')}</div>
      <div class="li-sub">${esc(c.words || '')}</div></div>
      <span class="badge ${c.failed || c.status === 'failed' ? 'bad' : (c.running ? 'warn' : 'ok')}">${esc(c.status_ru || '')}</span>
    </div>`).join('') + '</div>'
    + UI.more({shown: st.rows.length, total: st.total, fn: 'waveMore'})
    + '<div class="lst-more-note">' + esc(st.note || '') + '</div>';
}

// Окно карточки создаём в коде: разметка страницы только сокращается.
function _waveModal(inner) {
  let el = document.getElementById('mo-wave');
  if (!el) {
    el = document.createElement('div');
    el.className = 'mbg';
    el.id = 'mo-wave';
    el.addEventListener('click', ev => { if (ev.target === el) closeModal('mo-wave'); });
    document.body.appendChild(el);
  }
  el.innerHTML = '<div class="modal">'
    + '<div class="modal-x" onclick="closeModal(\'mo-wave\')" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + inner + '</div>';
  return el;
}

// Карточка одной кампании: тот же прогресс, но по видам ресурсов.
async function openCampaignProgress(cid) {
  if (!Number.isSafeInteger(cid) || cid <= 0) return;
  let d;
  try {
    d = await api('/api/miniapp/campaign/' + encodeURIComponent(cid));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Кампания не открылась')); return; }
  const kinds = d.kinds || {}, t = d.totals || {};
  const names = {channels: 'Каналы', chats: 'Группы', bots: 'Боты', dm: 'Личные сообщения'};
  const rows = Object.keys(kinds).map(k => {
    const v = kinds[k] || {};
    return `<div class="li"><div class="ava ava-orange">📦</div>
      <div class="li-body"><div class="li-name">${esc(names[k] || k)}</div>
      <div class="li-sub">сделано ${num(v.done || 0)} из ${num(v.total || 0)} · операций ${num(v.ops || 0)}`
      + (v.failed ? ' · сорвалось ' + num(v.failed) : '') + '</div></div></div>';
  }).join('');
  _waveModal(`<div class="modal-title">🌊 ${esc(d.name || 'Кампания')}</div>
    <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">${esc(window._WAVES?.rows?.find(x => x.id === cid)?.words || '')}</div>
    <div class="lst">${rows || '<div class="lst-more-note">Операций по кампании ещё нет.</div>'}</div>
    <div class="lst-more-note">Всего: сделано ${num(t.done || 0)} из ${num(t.total || 0)}, операций ${num(t.ops || 0)}${t.failed ? ', сорвалось ' + num(t.failed) : ''}.</div>
    <button class="btn btn-s" style="width:100%;margin-top:8px" onclick="closeModal('mo-wave');openOps()">⚙️ Открыть операции</button>`);
  showModal('mo-wave');
}
