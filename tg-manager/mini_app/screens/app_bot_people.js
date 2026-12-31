'use strict';
/* Фабрика ботов, персоны, проверка номеров, рефералы и выплаты, память ИИ, комьюнити, подарки, инвайтер.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Bot Factory ─────────────────────────────────────────────────
// Отметить/снять все аккаунты в пикере фабрики ботов.
function bfAccAll(on) {
  // Неактивный (мёртвый или упёршийся в лимит) аккаунт «Выбрать все» не берёт.
  document.querySelectorAll('#bfAccts .ca-acc-cb').forEach(cb => { cb.checked = !!on && !cb.disabled; });
}

function bfSetMode(mode) {
  _BF_MODE = (mode === 'token') ? 'token' : 'new';
  if (typeof _bfSavePrefs === 'function') _bfSavePrefs();
  const isNew = _BF_MODE === 'new';
  const nf = document.getElementById('bfNewFields');
  const tf = document.getElementById('bfTokenField');
  if (nf) nf.style.display = isNew ? '' : 'none';
  if (tf) tf.style.display = isNew ? 'none' : '';
  const bn = document.getElementById('bfModeNewBtn');
  const bt = document.getElementById('bfModeTokenBtn');
  if (bn) bn.className = 'btn ' + (isNew ? 'btn-p' : 'btn-s');
  if (bt) bt.className = 'btn ' + (isNew ? 'btn-s' : 'btn-p');
  const btn = document.getElementById('bfBtn');
  if (btn) btn.textContent = isNew ? '🏭 Создать ботов' : '➕ Добавить бота';
}

// ── Persona Hub ─────────────────────────────────────────────────
function personaTemplate(k) {
  const t = PERSONA_TEMPLATES[k]; if (!t) return;
  const set = (id,v) => { const el=document.getElementById(id); if (el) el.value = v; };
  set('pStyle', t.style); set('pTone', t.tone); set('pAge', t.age); set('pNiche', t.niche);
  set('pInterests', t.interests); set('pBio', t.bio); set('pBackstory', t.backstory);
  set('pGender', t.gender||''); set('pEmoji', t.emoji||'rare'); set('pLiteracy', t.literacy||'casual');
  const n = document.getElementById('pName'); if (n && !n.value.trim()) n.focus();
}

function _personaBody() {
  const v = id => ((document.getElementById(id)||{}).value||'').trim();
  return {
    persona_name: v('pName'),
    account_id: v('pAccount'),
    speech_style: v('pStyle')||'casual',
    tone: v('pTone')||'positive',
    niche: v('pNiche'),
    bio: v('pBio'),
    backstory: v('pBackstory'),
    interests: v('pInterests'),
    age: parseInt(v('pAge')||'25'),
    gender: v('pGender'),
    city: v('pCity'),
    occupation: v('pOccupation'),
    emoji_level: v('pEmoji')||'rare',
    literacy: v('pLiteracy')||'casual',
    taboo_topics: v('pTaboo'),
    sample_messages: v('pSamples').split('\n').map(x=>x.trim()).filter(Boolean).slice(0,30),
    memory_enabled: !!(document.getElementById('pMemory')||{}).checked,
    persona_id: parseInt(v('pEditId'))||0,
    ai_provider: (v('pModel').split('|')[0]||''),
    ai_model: (v('pModel').split('|')[1]||''),
    creativity: parseInt(v('pCreativity')||'60'),
    quality: v('pQuality')||'fast',
    split_messages: !!(document.getElementById('pSplit')||{}).checked,
    sleep_from: v('pSleepFrom'),
    sleep_to: v('pSleepTo'),
    utc_offset: v('pUtcOffset'),
  };
}

function editPersona(id) {
  const p = PERSONAS.find(x=>x.id===id); if (!p) return;
  const set = (k,v) => { const el=document.getElementById(k); if (el) el.value = v==null?'':v; };
  set('pEditId', p.id); set('pName', p.persona_name); set('pStyle', p.speech_style||'casual');
  set('pTone', p.tone||'positive'); set('pNiche', p.niche); set('pBio', p.bio); set('pBackstory', p.backstory);
  set('pInterests', (p.interests||[]).join(', ')); set('pAge', p.age||25);
  set('pGender', p.gender||''); set('pCity', p.city); set('pOccupation', p.occupation);
  set('pEmoji', p.emoji_level||'rare'); set('pLiteracy', p.literacy||'casual');
  set('pTaboo', p.taboo_topics); set('pSamples', (p.sample_messages||[]).join('\n')); txt('pSamplesNote', esc(p.style_summary||''));
  { const m = document.getElementById('pMemory'); if (m) m.checked = p.memory_enabled !== false; }
  fillPersonaModels(p.ai_provider ? `${p.ai_provider}|${p.ai_model||''}` : '');
  set('pCreativity', p.creativity==null?60:p.creativity); txt('pCreativityVal', String(p.creativity==null?60:p.creativity));
  set('pQuality', p.quality||'fast');
  { const sp = document.getElementById('pSplit'); if (sp) sp.checked = p.split_messages !== false; }
  set('pSleepFrom', p.sleep_from); set('pSleepTo', p.sleep_to); set('pUtcOffset', p.utc_offset);
  fillPersonaAccounts(p.account_id ? String(p.account_id) : '');
  txt('pFormTitle', `Изменить персону «${esc(p.persona_name)}»`);
  txt('pSubmit', '💾 Сохранить');
  const c = document.getElementById('pCancelEdit'); if (c) c.style.display = '';
  const t = document.getElementById('pFormTitle'); if (t && t.scrollIntoView) t.scrollIntoView({behavior:'smooth'});
}

function resetPersonaForm() {
  ['pEditId','pName','pNiche','pBio','pBackstory','pInterests','pTryMsg','pGender','pCity','pOccupation','pTaboo','pSamples'].forEach(id=>{const el=document.getElementById(id);if(el)el.value='';}); txt('pSamplesNote','');
  const a = document.getElementById('pAge'); if (a) a.value='25';
  { const e = document.getElementById('pEmoji'); if (e) e.value='rare'; }
  { const l = document.getElementById('pLiteracy'); if (l) l.value='casual'; }
  { const m = document.getElementById('pMemory'); if (m) m.checked = true; }
  ['pSleepFrom','pSleepTo','pUtcOffset'].forEach(id=>{const el=document.getElementById(id);if(el)el.value='';});
  { const c = document.getElementById('pCreativity'); if (c) c.value='60'; txt('pCreativityVal','60'); }
  { const q = document.getElementById('pQuality'); if (q) q.value='fast'; }
  { const sp = document.getElementById('pSplit'); if (sp) sp.checked = true; }
  fillPersonaModels('');
  txt('pFormTitle','Создать персону'); txt('pSubmit','🎭 Создать персону'); txt('pTryOut',''); txt('pErr','');
  const c = document.getElementById('pCancelEdit'); if (c) c.style.display = 'none';
  fillPersonaAccounts('auto');
}

async function previewPersona(btn) {
  const body = _personaBody();
  if (!body.persona_name) { txt('pErr','Сначала укажите имя персоны'); return; }
  txt('pErr','');
  body.message = ((document.getElementById('pTryMsg')||{}).value||'').trim();
  const label = btn.textContent; btn.disabled = true; btn.textContent = '⏳ Думает…';
  try {
    const d = await api('/api/miniapp/persona/preview', {method:'POST', body:JSON.stringify(body)});
    const parts = (d.parts&&d.parts.length ? d.parts : [d.reply||'']).map(x=>`<div style="margin-top:4px">🎭 ${esc(x)}</div>`).join('');
    const others = (d.candidates||[]).filter(c=>c!==d.reply);
    const how = (d.candidates||[]).length > 1
      ? `<div class="field-note" style="margin-top:6px">Выбрано из ${d.candidates.length} ${d.picked_by==='judge'?'ИИ-судьёй':'по приметам живой речи'}${d.why?': '+esc(d.why):''}</div>`
        + (others.length?`<div class="field-note">Отклонены: ${others.map(c=>'«'+esc(c)+'»').join(' · ')}</div>`:'')
      : '';
    txt('pTryOut', `<div class="card" style="font-size:var(--fs-md)"><div class="field-note">Собеседник: ${esc(d.asked||'')}</div>${parts}${how}${d.model?`<div class="field-note">Модель: ${esc(d.model)}</div>`:''}${d.style?`<div class="field-note">Манера: ${esc(d.style)}</div>`:''}</div>`);
  } catch(e) { txt('pTryOut', `<div style="color:var(--red);font-size:var(--fs-md)">${esc(errRu(e,'Не удалось получить ответ'))}</div>`); }
  finally { btn.disabled = false; btn.textContent = label; }
}

async function samplesFromMyChats(btn) {
  const label = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Читаю ваши сообщения…'; }
  try {
    const d = await api('/api/miniapp/persona/style_from_my_chats');
    if (!(d.samples||[]).length) { toast('ℹ️ '+(d.note||'Своих сообщений не нашлось')); return; }
    const el = document.getElementById('pSamples'); if (el) el.value = d.samples.join('\n');
    txt('pSamplesNote', esc(d.summary || d.note || ''));
    toast(`✍️ Взято ${num(d.samples.length)} образцов — проверьте и сохраните персону`);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) { btn.disabled = false; btn.textContent = label; } }
}

// Память персоны: что она рассказала о себе и что говорила. Владелец видит,
// правит факты (модель могла записать лишнее) и может стереть всё.
async function openPersonaMemory(id) {
  const box = document.getElementById('personaMemory'); if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api(`/api/miniapp/persona/${id}/memory`);
    const items = (d.items||[]).map(x=>`<div class="row"><div class="row-body" style="min-width:0">
        <div class="row-val">${esc(x.kind_label||x.kind||'')}${x.where?' · '+esc(x.where):''}${x.at?' · '+esc(ago(x.at)):''}</div>
        <div class="row-name" style="white-space:normal;font-weight:400">${esc(x.text)}</div></div></div>`).join('');
    box.innerHTML = `<div class="card" style="margin:10px 0">
      <div class="sec" style="padding:0 0 6px">🧠 Память «${esc(d.persona_name)}»${d.memory_enabled?'':' — выключена'}</div>
      <div class="field"><label>Что персона рассказала о себе</label>
        <textarea id="pmFacts" rows="3" maxlength="900" placeholder="Пока пусто: факты появятся, когда персона наговорит о себе" class="ff-control">${esc(d.self_facts||'')}</textarea>
        <div class="field-note">Персона держится этих фактов во всех чатах. Модель могла записать лишнее — поправьте.</div></div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
        <button class="btn btn-s" style="flex:1;font-size:var(--fs-md);padding:8px" onclick="savePersonaFacts(${id}, this)">💾 Сохранить факты</button>
        <button class="btn btn-o" style="flex:1;font-size:var(--fs-md);padding:8px" onclick="rebuildPersonaFacts(${id}, this)">♻️ Собрать из сказанного</button>
        <button class="btn btn-d" style="flex:1;font-size:var(--fs-md);padding:8px" onclick="forgetPersona(${id}, this)">🧽 Забыть всё</button>
      </div>
      <div class="field-note">Сказано: ${num(d.total||0)} ${plural(d.total||0,'сообщение','сообщения','сообщений')}</div>
      <div class="lst">${items || empty('🧠','Пока ничего','Персона ещё не говорила в прогреве и комментариях')}</div>
      ${typeof personaPeersHtml === 'function' ? personaPeersHtml(id, d) : ''}
      <button class="btn btn-o" style="width:100%;margin-top:6px;font-size:var(--fs-md);padding:8px" onclick="txt('personaMemory','')">Скрыть</button>
    </div>`;
    if (box.scrollIntoView) box.scrollIntoView({behavior:'smooth'});
  } catch(e) { box.innerHTML = errHtml(errRu(e,'Память не открылась'), 'openPersonaMemory(' + Number(id) + ')'); }
}

async function savePersonaFacts(id, btn) {
  const facts = ((document.getElementById('pmFacts')||{}).value||'').trim();
  if (btn) btn.disabled = true;
  try {
    await api(`/api/miniapp/persona/${id}/memory`, {method:'PUT', body:JSON.stringify({self_facts:facts})});
    toast('💾 Факты сохранены');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) btn.disabled = false; }
}

async function rebuildPersonaFacts(id, btn) {
  const label = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Собираю…'; }
  try {
    const d = await api(`/api/miniapp/persona/${id}/memory/rebuild`, {method:'POST', body:'{}'});
    toast(d.self_facts ? '♻️ Факты собраны' : ('ℹ️ '+(d.note||'Нечего собирать')));
    openPersonaMemory(id);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) { btn.disabled = false; btn.textContent = label; } }
}

async function forgetPersona(id, el) {
  if (!await askConfirm('Стереть всё, что персона помнит: сказанное, факты о себе и знакомых? Это не отменить.')) return;
  try {
    const d = await api(`/api/miniapp/persona/${id}/memory`, {method:'DELETE'});
    toast(`🧽 Забыто: ${num(d.deleted||0)}`);
    openPersonaMemory(id);
    openPersonas();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function applyPersonaProfile(id, el) {
  const p = PERSONAS.find(x=>x.id===id); if (!p) return;
  const about = (p.bio||'').slice(0,70);
  if (!await askConfirm(`Поставить в профиль аккаунта имя «${p.persona_name}»${about?' и описание «'+about+'»':''}?`)) return;
  try {
    const r = await api(`/api/miniapp/persona/${id}/apply_profile`, {method:'POST', body:'{}'});
    toast(`🎨 Оформление поставлено в очередь (#${r.op_id})`);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function togglePersona(id, active) {
  try {
    await api(`/api/miniapp/persona/${id}/toggle`,{method:'PUT'});
    toast(active?'⚫ Деактивировано':'🟢 Активировано');
    openPersonas();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deletePersona(id, _el) {
  if (!await confirmDelete('Удалить персону', _el)) return;
  try {
    await api(`/api/miniapp/persona/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    if (parseInt((document.getElementById('pEditId')||{}).value)===id) resetPersonaForm();
    openPersonas();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function submitPersona() {
  const body = _personaBody();
  const errEl = document.getElementById('pErr');
  if (!body.persona_name) { if(errEl) errEl.textContent='Укажите имя персоны'; return; }
  if(errEl) errEl.textContent='';
  const editId = parseInt((document.getElementById('pEditId')||{}).value)||0;
  const btn = document.getElementById('pSubmit');
  if(btn) { btn.disabled=true; btn.textContent= editId ? 'Сохраняю…' : 'Создание...'; }
  try {
    await api(editId ? `/api/miniapp/persona/${editId}` : '/api/miniapp/persona', {
      method: editId ? 'PUT' : 'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify(body)
    });
    toast(editId ? '💾 Персона сохранена' : '🎭 Персона создана!');
    resetPersonaForm();
    openPersonas();
  } catch(e) {
    if(errEl) errEl.textContent='Ошибка: '+errRu(e);
    toast(editId ? '⚠️ Ошибка сохранения' : '⚠️ Ошибка создания');
  } finally {
    if(btn) { btn.disabled=false; btn.textContent = (parseInt((document.getElementById('pEditId')||{}).value)||0) ? '💾 Сохранить' : '🎭 Создать персону'; }
  }
}

// ── Phone Checker ───────────────────────────────────────────────
async function openPhoneChecker() {
  push('s-phonechecker');
  txt('phoneCheckHistory','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    // Фильтр по типу считает сервер: раньше брали общую страницу очереди и
    // отбирали свои операции здесь — стоило другим вытеснить последнюю, и
    // экран писал «истории нет», хотя она была.
    const d = await api('/api/miniapp/operations?op_type=phone_check&limit=10&offset=0');
    const ops = d.operations||[];
    if (!ops.length) { txt('phoneCheckHistory', empty('📞','Проверок ещё не было','Здесь появятся ваши проверки и их результат')); return; }
    txt('phoneCheckHistory', ops.map(o=>`
      <div class="row tap" onclick="openOpDetail(${Number(o.id)})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-blue-16)">📞</div>
        <div class="row-body">
          <div class="row-name">${esc(o.label||'Проверка номеров')}</div>
          <div class="row-val"><span class="badge ${stb(o.status)[0]}">${stb(o.status)[1]}</span> · ${num(o.done_items||0)}/${num(o.total_items||0)} проверено</div>
        </div><span class="chev">›</span>
      </div>
    `).join(''));
  } catch(e) {
    txt('phoneCheckHistory', errHtml(errRu(e), 'openPhoneChecker()'));
  }
}

async function submitPhoneCheck() {
  const phones = document.getElementById('phoneCheckInput').value.trim();
  const errEl = document.getElementById('phoneCheckErr');
  if (!phones) { errEl.textContent='Введите номера телефонов'; return; }
  const btn = document.getElementById('phoneCheckBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await launchWithPreview('/api/miniapp/phone_check',{method:'POST',body:JSON.stringify({phones})},
      'Проверить номера через аккаунты флота? Номера попадут в их контакты на время проверки.');
    if (!r) return;
    // Потолок партии и отброшенное считаем вслух: раньше из двух тысяч номеров
    // проверялись первые пятьсот, и тост сообщал только это число.
    const extra = [];
    if (r.truncated>0) extra.push(`осталось на следующий раз: ${r.truncated}`);
    if (r.duplicates>0) extra.push(`дублей: ${r.duplicates}`);
    if (r.invalid>0) extra.push(`не номера: ${r.invalid}`);
    toast(`📞 Запущена проверка ${r.count} ${plural(r.count,'номера','номеров','номеров')} (#${r.op_id})`
      + (extra.length?` · ${extra.join(' · ')}`:''));
    errEl.textContent='';
    openPhoneChecker();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='🔍 Проверить'; }
}

// ── Referral Dashboard ──────────────────────────────────────────
function refLink() {
  // Сервер отдаёт готовую ссылку (`ref_link`). Раньше её строили только из
  // window._botUsername, и если он не определился — «Скопировать» отвечало
  // отказом, хотя код есть. Ссылку читает ещё и экран самопиара.
  if (REF_LINK) return REF_LINK;
  const u = (window._botUsername||'').replace(/^@/,'');
  if (!u || !REF_CODE) return null;
  return `https://t.me/${u}?start=${REF_CODE}`;
}
function refCopyCode() { if (REF_CODE) copyToClipboard(REF_CODE, 'Код скопирован'); }

function refCopyLink() { if (REF_LINK) copyToClipboard(REF_LINK, 'Ссылка скопирована'); }

function refShare() {
  if (!REF_LINK) { toast('⚠️ Ссылки пока нет'); return; }
  const url = 'https://t.me/share/url?url=' + encodeURIComponent(REF_LINK)
    + '&text=' + encodeURIComponent('Присоединяйся к Infragram по моей ссылке — семь дней Starter бесплатно');
  try { tg.openTelegramLink(url); } catch(_) { copyToClipboard(REF_LINK, 'Ссылка скопирована'); }
}

// Первое действие: короткий выбор вместо одного инвайта — инвайту нужна
// собранная аудитория и своя группа, у новичка их нет.
function _onboardFirstList() {
  return [
    {value:'openWarmup',     label:'🔥 Прогреть аккаунт',    sub:'Безопасный старт: аккаунт ведёт себя как живой, первый день — сегодня'},
    {value:'openParser',     label:'🎯 Собрать аудиторию',   sub:'Участники группы или канала конкурента — база для инвайта и рассылки'},
    {value:'openMassInvite', label:'📨 Пригласить в группу', sub:'Если аудитория уже собрана'},
  ];
}

// Магазин открывается в чате с ботом: туда проще прислать ссылку на канал или фото прайса.
function openShopInBot() {
  const u = (window._botUsername||'').replace(/^@/,'');
  if (!u) { toast('Откройте чат с ботом и отправьте /shop'); return; }
  const url = `https://t.me/${u}?start=sell`;
  try { tg.openTelegramLink(url); } catch(_) { copyToClipboard(url, 'Ссылка скопирована'); }
}

function refRenderList() {
  // Три состояния, а показывали два: ждали 'paid', который сервер не отдавал
  // никогда, и оплативший реферал выглядел как просто зарегистрированный.
  const REF_ST = {paid:'✅ Оплатил', active:'🚀 Активен', pending:'📋 Зарегистрирован'};
  const chip = (k, lbl) => `<span class="lf-chip${REF_ST_FILTER===k?' on':''}" role="button" tabindex="0" aria-pressed="${REF_ST_FILTER===k}" onclick="refFilter('${k}')">${lbl}</span>`;
  // У каждого чипа — своё число. Два из трёх срезов стояли без него, и было
  // не понять, стоит ли туда заходить. Пустой срез не показываем вовсе, кроме
  // того, что сейчас включён: иначе чипа, которым его снять, не осталось бы.
  const _refChip = (k, lbl, n) => ((n > 0 || REF_ST_FILTER === k)
    ? chip(k, lbl + ' ' + num(n || 0)) : '');
  txt('referralChips', REF_COUNTS.all > 0
    ? chip('', 'Все ' + num(REF_COUNTS.all))
      + _refChip('paid', '✅ Оплатили', REF_COUNTS.paid)
      + _refChip('active', '🚀 Активны', REF_COUNTS.active)
      + _refChip('pending', '📋 Без активности', REF_COUNTS.pending) : '');
  txt('referralList', REF_ROWS.length ? REF_ROWS.map(r=>`
      <div class="row">
        <div class="row-ico" style="background:var(--bg-green-16)">👤</div>
        <div class="row-body">
          <div class="row-name">@${esc(r.username||r.id)}</div>
          <div class="row-val">${REF_ST[r.status]||'📋 Зарегистрирован'} · ${r.created_at?dt(r.created_at,'d'):''}</div>
        </div>
      </div>
    `).join('') : empty('🔍','По этому срезу никого','Смените срез', {label:'Показать всех', fn:"refFilter('')"}));
  txt('referralMore', moreBtn(REF_ROWS.length, REF_SHOWN, 'refLoadMore()'));
}

function _refQuery(offset) {
  return '/api/miniapp/referral/detail?limit=50&offset=' + offset + (REF_ST_FILTER ? '&status=' + REF_ST_FILTER : '');
}

async function refFilter(st) {
  REF_ST_FILTER = st || '';
  txt('referralList','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(_refQuery(0));
    REF_ROWS = d.referrals || [];
    REF_SHOWN = d.shown_total != null ? d.shown_total : REF_ROWS.length;
    refRenderList();
  } catch(e) { txt('referralList', errHtml(errRu(e), 'openReferral()')); }
}

async function refLoadMore() {
  try {
    const d = await api(_refQuery(REF_ROWS.length));
    const known = new Set(REF_ROWS.map(r => String(r.id)));
    (d.referrals || []).forEach(r => { if (!known.has(String(r.id))) REF_ROWS.push(r); });
    if (d.shown_total != null) REF_SHOWN = d.shown_total;
    refRenderList();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось догрузить')); }
}

async function openReferral() {
  push('s-referral');
  txt('referralStats','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('referralCode','');
  txt('referralList','');
  try {
    const d = await api('/api/miniapp/referral/detail');
    txt('referralStats',`
      <div class="kpi-card"><div class="kpi-val">${REFERRAL_TIER[d.tier]||d.tier||'—'}</div><div class="kpi-lbl">Уровень</div></div>
      <div class="kpi-card"><div class="kpi-val">${d.referral_count||0}</div><div class="kpi-lbl">Рефералов</div></div>
      <div class="kpi-card"><div class="kpi-val">${d.paid_count||0}</div><div class="kpi-lbl">Оплативших</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.total_earned,'green')}">$${Number(d.total_earned||0).toFixed(2).replace('.',',')}</div><div class="kpi-lbl">Заработано</div></div>
      ${Number(d.bonus_days||0)?`<div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.bonus_days,'green')}">+${num(d.bonus_days)}</div><div class="kpi-lbl">дней подписки</div></div>`:''}
    `);
    // Вторая награда программы — ДНИ подписки с каждой оплаты приглашённого
    // (referral_commissions). Экран показывал только денежную комиссию
    // амбассадора, а дни владелец видел один раз во всплывшем уведомлении и
    // больше нигде.
    txt('referralBonus', Number(d.bonus_days||0)
      ? `<div class="lst"><div class="row"><div class="row-body">
           <div class="row-name">Начислено дней подписки</div>
           <div class="row-val" style="white-space:normal">${num(d.bonus_count)} ${plural(Number(d.bonus_count||0),'начисление','начисления','начислений')} · ${d.bonus_pct||0}% от срока, который оплачивают приглашённые</div>
         </div><div class="row-right" style="${kpiTone(d.bonus_days,'green')}">+${num(d.bonus_days)} ${plural(Number(d.bonus_days||0),'день','дня','дней')}</div></div></div>`
      : `<div class="hint" style="padding:0 16px 8px">Пока ни одного начисления днями. С каждой оплаты приглашённого вам идёт ${d.bonus_pct||0}% его срока подписки.</div>`);
    txt('m-ref-val',`${d.referral_count||0} рефералов · ${d.commission_rate||0}% комиссия`);
    // Экран показывал голый код и писал «Поделитесь кодом!» — поделиться было
    // нечем: ни копирования, ни ссылки. Бот отдаёт t.me/<бот>?start=<код>
    // с кнопкой «Поделиться» с самого начала.
    REF_LINK = d.ref_link || '';
    if (d.ref_code) REF_CODE = d.ref_code;
    if (d.ref_code) {
      txt('referralCode',`
        <div class="lst">
          <div class="row tap" onclick="refCopyCode()" role="button" tabindex="0">
            <div class="row-body"><div class="row-name">Ваш реферальный код</div>
              <div class="row-val" style="color:var(--purple-light);font-size:16px;font-weight:600">${esc(d.ref_code)}</div></div>
            <div class="row-right">📋 Копировать</div></div>
          ${d.ref_link?`<div class="row tap" onclick="refCopyLink()" role="button" tabindex="0">
            <div class="row-body"><div class="row-name">Ссылка для друзей</div>
              <div class="row-val" style="white-space:normal;word-break:break-all">${esc(d.ref_link)}</div></div>
            <div class="row-right">📋</div></div>`:''}
          <div class="row"><div class="row-body"><div class="row-name">Комиссия</div></div><div class="row-right" style="${kpiTone(d.commission_rate,'green')}">${d.commission_rate||0}%</div></div>
        </div>
        ${d.ref_link?'<div style="padding:10px 16px"><button class="btn btn-p" style="width:100%" onclick="refShare()">📤 Поделиться ссылкой</button></div>':''}
      `);
    }
    // Выплаты грузятся своей ручкой и ДО раннего возврата на пустом списке
    // рефералов: комиссия может быть начислена и у того, чьи рефералы уже
    // отвалились из среза.
    loadRefPayouts();
    REF_ROWS = d.referrals||[];
    REF_SHOWN = d.shown_total != null ? d.shown_total : REF_ROWS.length;
    REF_COUNTS = {all: d.referral_count||0, paid: d.paid_count||0,
                  active: d.active_count||0, pending: d.pending_count||0};
    REF_ST_FILTER = '';
    const refs = REF_ROWS;
    if (!refs.length) {
      txt('referralChips',''); txt('referralMore','');
      txt('referralList', empty('🤝','Пока никто не пришёл',
        d.ref_link?'Отправьте ссылку — приглашённый получит семь дней Starter бесплатно'
                  :'Реферальный код появится после первого входа в бота',
        d.ref_link?{label:'📤 Поделиться ссылкой', fn:'refShare()'}:null));
      return;
    }
    refRenderList();
  } catch(e) {
    txt('referralStats','');
    txt('referralList', errHtml(errRu(e), 'openReferral()'));
  }
}

// ── Выплата заработанной комиссии ───────────────────────────────
function refPayoutRender() {
  const b = (REF_PAYOUT && REF_PAYOUT.balance) || {};
  const reqs = REF_PAY_ROWS;
  const usd = v => '$' + Number(v || 0).toFixed(2).replace('.', ',');
  const avail = Number(b.available || 0), minUsd = Number(b.min_usd || 10);
  const open = reqs.find(r => r.status === 'pending' || r.status === 'approved');
  let h = `<div class="lst">
    <div class="row"><div class="row-body"><div class="row-name">Можно запросить</div>
      <div class="row-val" style="${kpiTone(avail, 'green')}">${usd(avail)}</div></div></div>
    ${Number(b.on_hold || 0) ? `<div class="row"><div class="row-body"><div class="row-name">В заявках</div>
      <div class="row-val">${usd(b.on_hold)}</div></div></div>` : ''}
    ${Number(b.paid_out || 0) ? `<div class="row"><div class="row-body"><div class="row-name">Уже выплачено</div>
      <div class="row-val">${usd(b.paid_out)}</div></div></div>` : ''}
  </div>`;
  if (open) {
    h += `<div class="li" style="background:var(--bg2);border-radius:10px;margin-top:8px"><div class="li-body">
      <div class="li-name">\u23f3 Заявка на ${usd(open.amount_usd)} — ${esc(open.status_ru || '')}</div>
      <div class="li-sub wrap">${esc(open.method_ru || '')} · ${esc(open.wallet || '')}${
        open.created_at ? ' · ' + ago(open.created_at) : ''}</div>
    </div></div>`;
  } else if (avail + 0.0001 < minUsd) {
    h += `<div class="li-sub wrap" style="padding:8px 2px">Выплата возможна от ${usd(minUsd)}. Приглашайте — комиссия накапливается сама.</div>`;
  } else {
    h += `<div style="padding:10px 0"><button class="btn btn-p" style="width:100%" onclick="refAskPayout()">\ud83d\udcb8 Запросить выплату</button></div>`;
  }
  const done = reqs.filter(r => r.status === 'paid' || r.status === 'rejected');
  if (done.length) {
    h += `<div class="li-sub wrap" style="padding:6px 2px 2px">История заявок · ${num(done.length)} из ${num(REF_PAY_TOTAL)}</div><div class="lst">`
      + done.map(r => `<div class="row"><div class="row-body">
          <div class="row-name">${usd(r.amount_usd)} · ${esc(r.status_ru || '')}</div>
          <div class="row-val" style="white-space:normal">${esc(r.method_ru || '')}${
            r.processed_at ? ' · ' + ago(r.processed_at) : ''}${
            r.admin_note ? ' · ' + esc(r.admin_note) : ''}</div></div></div>`).join('')
      + `</div>`
      + moreBtn(REF_PAY_ROWS.length, REF_PAY_TOTAL, 'loadRefPayouts(true)');
  }
  txt('referralPayout', h);
}

async function loadRefPayouts(more) {
  // Долистывание идёт смещением, а не растущим limit: потолок ручки — 200,
  // и «показать ещё» ростом предела молча упёрлось бы в него навсегда.
  if (!more) { REF_PAY_ROWS = []; REF_PAY_TOTAL = 0; }
  try {
    const d = await api('/api/miniapp/referral/payouts?limit=20&offset=' + REF_PAY_ROWS.length);
    REF_PAYOUT = d;
    REF_PAY_ROWS = REF_PAY_ROWS.concat(listOf(d, 'requests'));
    REF_PAY_TOTAL = Number(totalOf(d, REF_PAY_ROWS));
    refPayoutRender();
  } catch(e) { txt('referralPayout', errHtml(errRu(e), 'loadRefPayouts()')); }
}

async function refAskPayout() {
  const b = (REF_PAYOUT && REF_PAYOUT.balance) || {};
  const avail = Number(b.available || 0), minUsd = Number(b.min_usd || 10);
  if (avail + 0.0001 < minUsd) { toast('⚠️ Пока нечего выплачивать'); return; }
  const last = ((REF_PAYOUT && REF_PAYOUT.requests) || [])[0];
  const wallet = await askPrompt('Кошелёк для выплаты (USDT TRC-20)',
    {value: (last && last.wallet) || '', placeholder: 'T...'});
  if (wallet === null) return;
  const w = String(wallet).trim();
  if (w.length < 10) { toast('⚠️ Кошелёк слишком короткий'); return; }
  const amt = await askPrompt('Сумма выплаты в долларах', {type: 'number', value: String(avail)});
  if (amt === null) return;
  const a = Number(amt);
  if (!(a >= minUsd)) { toast('⚠️ Минимум $' + minUsd); return; }
  if (a > avail) { toast('⚠️ Доступно только $' + avail.toFixed(2)); return; }
  if (!await askConfirm('Запросить выплату $' + a.toFixed(2) + ' на ' + w + '?')) return;
  try {
    const r = await api('/api/miniapp/referral/payout', {method: 'POST',
      body: JSON.stringify({amount_usd: a, method: 'usdt_trc20', wallet: w})});
    toast('✅ Заявка #' + Number(r.id) + ' принята');
    await loadRefPayouts();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Заявку не приняли')); }
}

// ── Журнал попыток зайти в закрытый раздел ──────────────────────
async function openAdminSecurity(more = false) {
  if (!more) { ADM_SEC_ROWS = []; if (!document.getElementById('s-admin-security').classList.contains('show')) push('s-admin-security');
    txt('adm-sec-body', '<div class="spin-wrap"><div class="spin"></div></div>'); }
  try {
    const d = await api('/api/miniapp/admin/security?limit=50&offset=' + ADM_SEC_ROWS.length);
    ADM_SEC_ROWS = ADM_SEC_ROWS.concat(d.violations || []);
    const who = r => r.username ? '@' + esc(r.username) : esc(r.first_name || String(r.user_id));
    const rows = ADM_SEC_ROWS.map(r => {
      const det = r.details || {};
      return `<div class="row" style="align-items:flex-start"><div class="row-body">
        <div class="row-name">${who(r)} · ${esc(r.attempt_ru || r.attempt_type || '')}</div>
        <div class="row-val" style="white-space:normal">${det.section ? 'Раздел: ' + esc(String(det.section)) + ' · ' : ''}${
          det.path ? esc(String(det.path)) + ' · ' : ''}${r.ip_address ? esc(String(r.ip_address)) + ' · ' : ''}${
          r.created_at ? dt(r.created_at) : ''}</div>
      </div></div>`;
    }).join('');
    const tops = (d.by_type || []).map(b =>
      `<div class="row"><div class="row-body"><div class="row-name">${esc(b.attempt_ru || b.attempt_type)}</div></div>
       <div class="row-right"><span class="badge b-rd">${num(b.n)}</span></div></div>`).join('');
    txt('adm-sec-body',
      (tops ? '<div class="sec">Чего пытались</div><div class="lst">' + tops + '</div>' : '')
      + (ADM_SEC_ROWS.length
        ? '<div class="sec">Последние попытки · всего ' + num(d.total || 0) + '</div><div class="lst">' + rows + '</div>'
          + moreBtn(ADM_SEC_ROWS.length, d.total, 'openAdminSecurity(true)')
        : empty('🛡', 'Попыток не было', 'Сюда попадают входы в закрытые разделы от тех, у кого нет прав')));
  } catch(e) { txt('adm-sec-body', errHtml(errRu(e), 'openAdminSecurity()')); }
}

// ── Заявки на выплату: сторона владельца платформы ──────────────
async function openAdminPayouts(more = false) {
  if (!more) { ADM_PO_ROWS = []; if (!document.getElementById('s-admin-payouts').classList.contains('show')) push('s-admin-payouts');
    txt('adm-po-body', '<div class="spin-wrap"><div class="spin"></div></div>'); }
  try {
    const d = await api('/api/miniapp/admin/payouts?limit=50&offset=' + ADM_PO_ROWS.length
      + (ADM_PO_FILTER ? '&status=' + encodeURIComponent(ADM_PO_FILTER) : ''));
    ADM_PO_ROWS = ADM_PO_ROWS.concat(d.requests || []);
    const usd = v => '$' + Number(v || 0).toFixed(2).replace('.', ',');
    const chip = (k, lbl) => `<button class="btn ${ADM_PO_FILTER===k?'btn-p':'btn-s'}" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admPoFilter('${k}')">${lbl}</button>`;
    const who = r => r.username ? '@' + esc(r.username) : esc(r.first_name || String(r.user_id));
    const rows = ADM_PO_ROWS.map(r => `<div class="row" style="align-items:flex-start"><div class="row-body">
        <div class="row-name">#${Number(r.id)} · ${who(r)} · ${usd(r.amount_usd)}</div>
        <div class="row-val" style="white-space:normal">${esc(r.method_ru || '')} · ${esc(r.wallet || '')} · ${esc(r.status_ru || '')}${
          r.created_at ? ' · ' + dt(r.created_at) : ''}</div>
        ${r.admin_note ? '<div class="row-val" style="white-space:normal">📝 ' + esc(r.admin_note) + '</div>' : ''}
        ${r.status === 'pending' || r.status === 'approved' ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
          ${r.status === 'pending' ? `<button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admPoDecide(${Number(r.id)},'approve')">✅ Одобрить</button>
          <button class="btn btn-d" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admPoDecide(${Number(r.id)},'reject')">🚫 Отклонить</button>` : ''}
          <button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="admPoDecide(${Number(r.id)},'paid')">💸 Отметить выплаченной</button>
        </div>` : ''}
      </div></div>`).join('');
    txt('adm-po-body',
      `<div class="kpi-row" style="padding:6px 16px 10px">
         <div class="kpi-card"><div class="kpi-val">${usd(d.waiting_usd)}</div><div class="kpi-lbl">Ждёт выплаты</div></div>
         <div class="kpi-card"><div class="kpi-val">${num(d.total || 0)}</div><div class="kpi-lbl">Заявок в срезе</div></div>
       </div>
       <div style="display:flex;gap:6px;flex-wrap:wrap;padding:0 16px 10px">${chip('', 'Все')}${Object.keys(ADM_PO_ST).map(k => chip(k, ADM_PO_ST[k])).join('')}</div>`
      + (ADM_PO_ROWS.length ? '<div class="lst">' + rows + '</div>' + moreBtn(ADM_PO_ROWS.length, d.total, 'openAdminPayouts(true)')
        : (ADM_PO_FILTER ? empty('🔍', 'В этом срезе заявок нет', 'Снимите срез, чтобы увидеть все', {label: 'Показать все', fn: "admPoFilter('')"})
                         : empty('💸', 'Заявок на выплату нет'))));
  } catch(e) { txt('adm-po-body', errHtml(errRu(e), 'openAdminPayouts()')); }
}

function admPoFilter(st) { ADM_PO_FILTER = st || ''; openAdminPayouts(); }

// «Выплачено» гасит начисления комиссии в журнале — это необратимо, поэтому
// спрашиваем прямо и называем сумму.
async function admPoDecide(id, action) {
  const row = ADM_PO_ROWS.find(r => r.id === id) || {};
  const amt = '$' + Number(row.amount_usd || 0).toFixed(2);
  let note = '';
  if (action === 'reject') {
    const n = await askPrompt('Причина отказа — её увидит получатель', {value: ''});
    if (n === null) return;
    note = String(n).trim();
    if (!note) { toast('⚠️ Без причины отказ не отправить'); return; }
  } else if (action === 'paid') {
    if (!await askConfirm('Отметить заявку #' + Number(id) + ' на ' + amt
        + ' выплаченной? Начисления комиссии на эту сумму погасятся.')) return;
  } else {
    if (!await askConfirm('Одобрить заявку #' + Number(id) + ' на ' + amt + '?')) return;
  }
  try {
    const r = await api('/api/miniapp/admin/payouts/' + Number(id), {method: 'POST',
      body: JSON.stringify({action, note})});
    toast('✅ Заявка #' + Number(id) + ': ' + (r.status_ru || r.status));
    openAdminPayouts();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Решение не сохранилось')); openAdminPayouts(); }
}

// ── AI Memory ───────────────────────────────────────────────────
function openAiMemoryModal(id) {
  const m = id ? AIMEM_ROWS.find(r => r.id === id) : null;
  AIMEM_EDIT_ID = m ? m.id : null;
  document.getElementById('aiMemModalTitle').textContent = m ? '🧠 Правка записи' : '🧠 Новая запись в памяти';
  document.getElementById('aiMemKind').value = (m && MEM_KIND[m.kind]) ? m.kind : 'note';
  document.getElementById('aiMemTitle').value = m ? (m.title || '') : '';
  document.getElementById('aiMemBody').value = m ? (m.body || '') : '';
  document.getElementById('aiMemTags').value = m ? (m.tags || []).join(', ') : '';
  document.getElementById('aiMemPinned').checked = !!(m && m.pinned);
  document.getElementById('aiMemErr').textContent='';
  document.getElementById('aiMemBtn').disabled=false;
  document.getElementById('aiMemMbg').classList.add('show');
}

function closeAiMemoryModal() { document.getElementById('aiMemMbg').classList.remove('show'); }

async function submitAiMemory() {
  const title = document.getElementById('aiMemTitle').value.trim();
  const body = document.getElementById('aiMemBody').value.trim();
  const kind = document.getElementById('aiMemKind').value;
  const tags = document.getElementById('aiMemTags').value;
  const pinned = document.getElementById('aiMemPinned').checked;
  const errEl = document.getElementById('aiMemErr');
  if (!body) { errEl.textContent='Заполните содержимое'; return; }
  const btn = document.getElementById('aiMemBtn');
  btn.disabled=true; btn.textContent='Сохраняю…';
  try {
    const payload = JSON.stringify({title, body, kind, tags, pinned});
    if (AIMEM_EDIT_ID) await api(`/api/miniapp/ai_memory/${AIMEM_EDIT_ID}`, {method:'PUT', body:payload});
    else await api('/api/miniapp/ai_memory', {method:'POST', body:payload});
    toast(AIMEM_EDIT_ID ? '🧠 Запись обновлена' : '🧠 Запись сохранена');
    closeAiMemoryModal();
    openAiMemory(false, true);
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='💾 Сохранить'; }
}

function aiMemSearchSoon() {
  clearTimeout(_aiMemTimer);
  _aiMemTimer = setTimeout(() => openAiMemory(false, true), 350);
}

function aiMemSetKind(k) { AIMEM_KIND = (k === 'all') ? '' : k; openAiMemory(false, true); }

async function openAiMemoryMore() { AIMEM_OFFSET = AIMEM_ROWS.length; await openAiMemory(true); }

async function toggleAiMemPin(id, el) {
  const m = AIMEM_ROWS.find(r => r.id === id);
  if (!m) return;
  if (el) el.disabled = true;
  try {
    await api(`/api/miniapp/ai_memory/${id}`, {method:'PUT', body: JSON.stringify({pinned: !m.pinned})});
    toast(m.pinned ? 'Запись откреплена' : '📌 Запись закреплена');
    openAiMemory(false, true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); if (el) el.disabled = false; }
}

async function deleteAiMem(id, _el) {
  if (!await confirmDelete('Удалить запись из ИИ-памяти', _el)) return;
  try {
    await api(`/api/miniapp/ai_memory/${id}`,{method:'DELETE'});
    toast('🗑 Удалено');
    openAiMemory(false, true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Ноды-комьюнити (mini-Discord) ───────────────────────────────
function openCommunityCreate() {
  ['ccTitle','ccChatId','ccDesc'].forEach(id=>{const e=document.getElementById(id); if(e) e.value='';});
  const er=document.getElementById('ccErr'); if(er) er.textContent='';
  showModal('mo-community-create');
}

async function submitCommunityCreate() {
  const title=(document.getElementById('ccTitle').value||'').trim();
  const chat=(document.getElementById('ccChatId').value||'').trim();
  const desc=(document.getElementById('ccDesc').value||'').trim();
  const er=document.getElementById('ccErr');
  if(!title){er.textContent='Укажите название';return;}
  if(!chat){er.textContent='Укажите Chat ID';return;}
  try {
    await api('/api/miniapp/community/node',{method:'POST',body:JSON.stringify({title,tg_chat_id:chat,description:desc})});
    closeModal('mo-community-create');
    openCommunity();
  } catch(e){ er.textContent=errRu(e,'Ошибка'); }
}

// Название и chat_id берём из кэша списка, а не из атрибута onclick — см.
// комментарий у рендера списка сообществ.
async function openCommunityNode(id, title, chatId) {
  const _n = (CUR_CNODES || []).find(x => String(x.id) === String(id)) || {};
  if (title === undefined) title = _n.title;
  if (chatId === undefined) chatId = _n.tg_chat_id;
  _CUR_CNODE = id; _CUR_CNODE_CHAT = chatId;
  push('s-communitynode');
  txt('cnodeTitle','🏛 '+(title||'Сообщество'));
  txt('cnodeChannels','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('cnodeActions',`
    <button class="btn btn-p" onclick="inviteToCommunity(${id},${chatId})" style="flex:0 0 auto">➕ Пригласить аудиторию</button>
    <button class="btn btn-s" onclick="livenCommunity(${id})" style="flex:0 0 auto">🏛 Оживить флотом</button>
    <button class="btn btn-s" onclick="openCommunityMembers(${id})" style="flex:0 0 auto">🛡 Участники и роли</button>
    <button class="btn btn-d" onclick="deleteCommunityNode(${id}, this)" style="flex:0 0 auto">🗑 Убрать</button>`);
  try {
    const d = await api('/api/miniapp/community/node/'+id+'/channels');
    const chs = d.channels||[];
    txt('cnodeChannels', chs.length ? chs.map(c=>`<div class="row">
      <div class="row-ico" style="background:var(--bg-blue-16)">#</div>
      <div class="row-body"><div class="row-name">${esc(c.name||('топик '+c.tg_topic_id))}</div></div>
    </div>`).join('') : empty('#','Каналов нет','Добавьте канал — создастся форум-топик'));
  } catch(e) { txt('cnodeChannels', errHtml(errRu(e), retryCall('openCommunityNode', id, title, chatId))); }
}

async function addCommunityChannel() {
  if (!_CUR_CNODE) return;
  const name = await askPrompt('Название канала (топика):');
  if (!name) return;
  try {
    const r = await launchWithPreview('/api/miniapp/community/node/'+_CUR_CNODE+'/channels',{method:'POST',body:JSON.stringify({name})},
      'Создать канал «'+name+'» в сообществе?');
    if (!r) return;
    toast('🖥 Канал создаётся'+(r.op_id?` · операция #${r.op_id}`:''));
    setTimeout(()=>openCommunityNode(_CUR_CNODE, document.getElementById('cnodeTitle').textContent.replace('🏛 ','')), 1500);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteCommunityNode(id, _el) {
  if (!await confirmDelete('Убрать из списка сообщество', _el, 'Сама группа в Telegram останется.')) return;
  try { await api('/api/miniapp/community/node/'+id,{method:'DELETE'}); back(); openCommunity(); } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Пригласить аудиторию в ноду = инвайт в её супергруппу (переиспользуем инвайт).
// Голый числовой tg_chat_id инвайту почти бесполезен: аккаунт-приглашатель,
// который никогда не видел этот чат, его не резолвит (см. community_node_invite_link
// на бэке) — поэтому сначала выпускаем ссылку через аккаунт флота, реально
// состоящий в ноде (community_node_members, заполняется «Оживить»), и уже её
// подставляем в поле инвайта.
async function inviteToCommunity(nodeId, chatId) {
  await openMassInvite();
  const g = document.getElementById('massInviteGroup');
  if (g) g.value = 'Получаю ссылку…';
  try {
    const r = await api('/api/miniapp/community/node/'+nodeId+'/invite_link');
    if (g) g.value = (r && r.invite_link) ? r.invite_link : String(chatId || '');
    toast(r && r.invite_link
      ? '🏛 Ссылка ноды подставлена — выберите источник аудитории'
      : '⚠️ Ссылку получить не удалось — подставлен голый ID, инвайт может не сработать');
  } catch (e) {
    if (g) g.value = String(chatId || '');
    toast('⚠️ '+errRu(e,'Не удалось получить ссылку ноды'));
  }
}

async function livenCommunity(id) {
  const n = await askPrompt('Сколько аккаунтов флота ввести в сообщество?', {value:'5'});
  if (!n) return;
  try {
    const r = await launchWithPreview('/api/miniapp/community/node/'+id+'/liven',{method:'POST',body:JSON.stringify({count:parseInt(n)||5})},
      'Ввести аккаунты флота в сообщество? Они вступят в группу от своего имени.');
    if (!r) return;
    toast('🏛 Оживление запущено'+(r.op_id?` · операция #${r.op_id}`:''));
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openCommunityMembers(id) {
  _CUR_CNODE = id; _CMEMBER_SEL = new Set();
  push('s-communitymembers');
  txt('cmembersList','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('cmembersStats','');
  try {
    const d = await api('/api/miniapp/community/node/'+id+'/members');
    const st = d.stats||{};
    txt('cmembersStats',`<div class="kpi-chip"><div class="kpi-chip-val">${num(st.members||0)}</div><div class="kpi-chip-lbl">участников</div></div><div class="kpi-chip"><div class="kpi-chip-val">${num(st.staff||0)}</div><div class="kpi-chip-lbl">стафф</div></div>`);
    const ms = d.members||[];
    if (!ms.length) { txt('cmembersList', empty('🏛','Пусто','Нажмите «Оживить флотом», чтобы ввести аккаунты')); return; }
    txt('cmembersList', ms.map(m=>{
      const nm = esc(m.first_name||(m.username?'@'+m.username:('Аккаунт '+m.account_id)));
      const rl = m.role==='admin'?'👑 админ':m.role==='moderator'?'🛡 модератор':'участник';
      return `<label class="row tap" style="cursor:pointer">
        <input type="checkbox" onchange="toggleCMember(${m.account_id}, this)" style="margin-right:8px">
        <div class="row-body"><div class="row-name">${nm}</div><div class="row-val">${rl}</div></div>
      </label>`;
    }).join(''));
  } catch(e){ txt('cmembersList', errHtml(errRu(e), retryCall('openCommunityMembers', id))); }
}

function toggleCMember(aid, el) { if (el.checked) _CMEMBER_SEL.add(aid); else _CMEMBER_SEL.delete(aid); }

async function setCommunityStaff(role) {
  if (!_CUR_CNODE) return;
  const ids = [..._CMEMBER_SEL];
  if (!ids.length) { toast('❗ Отметьте аккаунты'); return; }
  if (!await askConfirm(`Назначить ${ids.length} ${plural(ids.length,'аккаунта','аккаунтов','аккаунтов')} ${role==='admin'?'админами':'модераторами'} ноды?`)) return;
  try {
    const r = await api('/api/miniapp/community/node/'+_CUR_CNODE+'/staff',{method:'POST',body:JSON.stringify({role, account_ids:ids})});
    toast('🛡 Роли назначаются'+(r.op_id?` · операция #${r.op_id}`:''));
    setTimeout(()=>openCommunityMembers(_CUR_CNODE), 1500);
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openNodeThreads(nodeId, nodeName) {
  push('s-nodethreads');
  await loadNodeThreads(nodeId, nodeName);
}

// Повтор после сбоя зовёт ЗАГРУЗКУ, а не открывашку: открывашка сбрасывает
// состояние экрана (заголовок, фильтр, страницу), а повтор обязан вернуть
// только данные. В стек повторный push того же верхнего id ничего не кладёт —
// экраны синглтоны, это уже починено в самом push().
async function loadNodeThreads(nodeId, nodeName) {
  NT_NODE = nodeId; NT_NAME = nodeName || ''; NT_ROWS = []; NT_FILTER = 'open';
  txt('nodethreads-title','🖥 '+esc(nodeName));
  txt('nodethreadsList','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(`/api/miniapp/node/${nodeId}/threads`);
    NT_ROWS = listOf(d,'threads');
    if (!NT_ROWS.length) {
      txt('nodethreadsList', empty('📋','Нет топиков',
        'Топик создаётся сам, когда нода начинает вести аккаунт, прокси или работника',
        {label:'К нодам', fn:'back()'}));
      return;
    }
    ntRender();
  } catch(e) {
    txt('nodethreadsList', errHtml(errRu(e), `loadNodeThreads(${nodeId},'${escJs(nodeName)}')`));
  }
}

// Закрыть отработавшую ветку узла. Список был только для чтения: номер видно,
// перейти в переписку можно, а закрыть — нечем, это умел лишь бот.
function ntStateBtn(t) {
  const open = t.status === 'open';
  return '<button class="icon-btn sm" aria-label="' + (open ? 'Закрыть ветку' : 'Открыть ветку')
    + '" title="' + (open ? 'Закрыть ветку' : 'Открыть ветку')
    + '" onclick="event.stopPropagation();ntSetState(' + Number(t.id) + ','
    + (open ? 'true' : 'false') + ')">' + (open ? '🔒' : '🔓') + '</button>';
}

async function ntSetState(threadId, closed) {
  if (closed && !await askConfirm('Закрыть ветку? Тема в супергруппе закроется, переписка '
      + 'останется. Открыть обратно можно здесь же.')) return;
  try {
    const r = await api('/api/miniapp/node/thread/' + Number(threadId) + '/state',
      {method:'POST', body: JSON.stringify({closed: !!closed})});
    if (!r.ok) { toast('⚠️ ' + (r.reason || 'Telegram не подтвердил действие')); return; }
    toast(r.message || 'Готово');
    const row = NT_ROWS.find(x => Number(x.id) === Number(threadId));
    if (row) row.status = r.status || (closed ? 'archived' : 'open');
    ntRender();
  } catch(e) { toast('❗ ' + errRu(e, 'Не удалось изменить ветку')); }
}

function ntSetFilter(f) { NT_FILTER = f; ntRender(); }

function ntRender() {
  const open = NT_ROWS.filter(t=>t.status==='open').length;
  const closed = NT_ROWS.length - open;
  const chip = (f,lbl) => `<span class="chip${NT_FILTER===f?' on':''}" role="button" tabindex="0"
      onclick="ntSetFilter('${f}')">${lbl}</span>`;
  const rows = NT_ROWS.filter(t => NT_FILTER==='all' ? true
                                 : NT_FILTER==='open' ? t.status==='open' : t.status!=='open');
  const body = rows.length ? rows.map((t,i)=>{
    const name = t.topic_name || (t.entity_type+' #'+t.entity_id);
    const go = t.tg_link ? `openTgLink('${escJs(t.tg_link)}')`
                         : `toast('⚠️ У этого топика нет номера ветки — открывать нечего')`;
    const card = (t.entity_type==='account' && t.entity_id)
      ? `<button class="icon-btn sm" onclick="event.stopPropagation();openAccount(${Number(t.entity_id)})"
           aria-label="Карточка аккаунта" title="Карточка аккаунта">👤</button>` : '';
    return `
      <div class="row" onclick="${go}" role="button" tabindex="0" style="cursor:pointer">
        <div class="row-ico" style="background:var(--bg-blue-16)">${THREAD_ENTITY[t.entity_type]||'📌'}</div>
        <div class="row-body">
          <div class="row-name">${esc(name)}</div>
          <div class="row-val">${t.status==='open'?'🟢 Открыт':'⚫ Закрыт'} · ${esc(objRu(t.entity_type))}
            · ${t.tg_link?'открыть ветку':'без ветки'}</div>
        </div>
        <div class="row-right" style="display:flex;gap:6px;align-items:center">
          ${card}${ntStateBtn(t)}<span style="color:var(--hint);font-size:var(--fs-sm)">#${t.tg_thread_id||''}</span>
        </div>
      </div>`;
  }).join('') : empty('📋', NT_FILTER==='open'?'Открытых топиков нет':'Закрытых топиков нет',
      'Смотреть все — вот эта кнопка', {label:'Все топики', fn:"ntSetFilter('all')"});
  txt('nodethreadsList', `<div style="display:flex;gap:6px;flex-wrap:wrap;padding:10px 16px 4px">
      ${chip('open','🟢 Открытые · '+open)}
      ${chip('closed','⚫ Закрытые · '+closed)}
      ${chip('all','Все · '+NT_ROWS.length)}
    </div>` + body);
}

// ── Подарки: инвентарь и передача ───────────────────────────────
function _giftsQuery(offset) {
  return '/api/miniapp/gifts?limit=100&offset=' + offset
    + (GIFT_ONLY ? '&only=' + GIFT_ONLY : '') + (GIFT_ACC ? '&account_id=' + GIFT_ACC : '');
}

function giftsFilterRender() {
  const box = document.getElementById('giftsFilter'); if (!box) return;
  if (!GIFT_ACCS.length) { box.innerHTML = ''; return; }
  const chip = (on, lbl, fn) => `<span class="lf-chip${on?' on':''}" role="button" tabindex="0" aria-pressed="${on}" onclick="${fn}">${lbl}</span>`;
  box.innerHTML = chip(!GIFT_ONLY, 'Все', "giftsSetFilter('',null)")
    + chip(GIFT_ONLY==='transferable', '📤 Можно передать', "giftsSetFilter('transferable',null)")
    + (GIFT_ACCS.length > 1
      ? `<select class="sel" style="width:auto;max-width:60%" aria-label="Аккаунт" onchange="giftsSetFilter(null, Number(this.value))">`
        + `<option value="0">Все аккаунты</option>`
        + GIFT_ACCS.map(a => `<option value="${Number(a.account_id)}"${Number(a.account_id)===GIFT_ACC?' selected':''}>${esc(a.name||('#'+a.account_id))} · ${num(a.n)}</option>`).join('')
        + `</select>` : '');
}

async function giftsSetFilter(only, acc) {
  if (only !== null) GIFT_ONLY = only;
  if (acc !== null) GIFT_ACC = acc || 0;
  GIFT_SEL = new Set();
  txt('giftsList','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(_giftsQuery(0));
    GIFT_ROWS = listOf(d,'items');
    GIFT_SHOWN = d.shown_total != null ? d.shown_total : GIFT_ROWS.length;
    giftsFilterRender();
    if (!GIFT_ROWS.length) { txt('giftsList', empty('🔍','По этому срезу пусто','Смените срез', {label:'Показать все', fn:"giftsSetFilter('',0)"})); txt('giftsBar',''); txt('giftsMore',''); return; }
    giftsRender();
  } catch(e) { txt('giftsList', errHtml(errRu(e), 'openGifts()')); }
}

async function giftsLoadMore() {
  try {
    const d = await api(_giftsQuery(GIFT_ROWS.length));
    const known = new Set(GIFT_ROWS.map(g => g.id));
    listOf(d,'items').forEach(g => { if (!known.has(g.id)) GIFT_ROWS.push(g); });
    if (d.shown_total != null) GIFT_SHOWN = d.shown_total;
    giftsRender();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось догрузить')); }
}

// ── Отчёты о переносе подарков ──────────────────────────────────
// Отчёт складывался в базу, и его не читал никто: владелец переносил подарки,
// часть срывалась, и разбор причин оставался невидимым.
// GET /api/miniapp/gifts/reports
function _giftRepBox() {
  let box = document.getElementById('giftReports');
  if (box) return box;
  const anchor = document.getElementById('giftsBar');
  if (!anchor || !anchor.parentNode) return null;
  box = document.createElement('div');
  box.id = 'giftReports';
  box.style.padding = '0 0 16px';
  anchor.parentNode.insertBefore(box, anchor.nextSibling);
  return box;
}

async function loadGiftReports() {
  const box = _giftRepBox(); if (!box) return;
  box.innerHTML = _spinnerHtml;
  let d;
  try {
    d = await api('/api/miniapp/gifts/reports?limit=20&offset=0');
    if (d?.ok !== true || !Array.isArray(d.items) || !Number.isSafeInteger(d.total))
      throw new Error('Отчёты о переносе не загрузились');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Отчёты о переносе не загрузились'),
                            'loadGiftReports()');
    return;
  }
  window._GIFT_REP = {rows: d.items, total: d.total, note: d.note};
  _giftRepPaint();
}

async function giftReportsMore() {
  const st = window._GIFT_REP; if (!st) return;
  const d = await api('/api/miniapp/gifts/reports?limit=20&offset=' + st.rows.length)
    .catch(e => { toast('Не дочитал список: ' + errRu(e, 'ошибка')); throw e; });
  if (d?.ok !== true || !Array.isArray(d.items)) { toast('Не дочитал список'); return; }
  st.rows = st.rows.concat(d.items);
  if (Number.isSafeInteger(d.total)) st.total = d.total;
  _giftRepPaint();
}

function _giftRepPaint() {
  const st = window._GIFT_REP, box = document.getElementById('giftReports');
  if (!st || !box) return;
  const head = '<div class="sec">🧾 Отчёты о переносе</div>';
  if (!st.total) {
    box.innerHTML = head + '<div class="lst-more-note">Переносов ещё не было. '
      + esc(st.note || '') + '</div>';
    return;
  }
  box.innerHTML = head + '<div class="lst">' + st.rows.map(r => {
    const who = r.recipient ? ('кому: ' + esc(r.recipient)) : 'получатель не записан';
    const errs = (r.errors || []).map(e => esc(e.reason) + ' · ' + num(e.count)).join('<br>');
    const acts = (r.next_actions || []).map(a => '→ ' + esc(a)).join('<br>');
    return `<div class="li"><div class="ava ava-orange">🧾</div>
      <div class="li-body"><div class="li-name">${esc(r.words || '')}</div>
      <div class="li-sub">${who} · аккаунтов ${num(r.accounts_used)}${r.completed_at ? ' · ' + esc(_cmWhen ? _cmWhen(r.completed_at) : r.completed_at) : ''}</div>`
      + (errs ? `<div class="li-sub">${errs}</div>` : '')
      + (acts ? `<div class="li-sub">${acts}</div>` : '')
      + '</div></div>';
  }).join('') + '</div>'
    + UI.more({shown: st.rows.length, total: st.total, fn: 'giftReportsMore'})
    + '<div class="lst-more-note">' + esc(st.note || '') + '</div>';
}

async function openGifts() {
  push('s-gifts');
  loadGiftReports();
  GIFT_SEL = new Set();
  GIFT_ONLY = ''; GIFT_ACC = 0;
  txt('giftsStats','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('giftsList','');
  txt('giftsBar','');
  txt('giftsMore','');
  try {
    const d = await api(_giftsQuery(0));
    txt('giftsStats',`
      <div class="kpi-card"><div class="kpi-val">${d.total||0}</div><div class="kpi-lbl">Всего подарков</div></div>
      <div class="kpi-card"><div class="kpi-val" style="${kpiTone(d.transferable,'green')}">${d.transferable||0}</div><div class="kpi-lbl">Передаваемых</div></div>
    `);
    txt('m-gifts-val',`${d.total||0} подарков · ${d.transferable||0} передаваемых`);
    GIFT_ROWS = listOf(d,'items');
    GIFT_SHOWN = d.shown_total != null ? d.shown_total : GIFT_ROWS.length;
    GIFT_ACCS = Array.isArray(d.accounts) ? d.accounts : [];
    giftsFilterRender();
    if (!GIFT_ROWS.length) {
      txt('giftsList', empty('🎁','Нет подарков',
        d.note || 'Нажмите «📡 Скан», чтобы собрать подарки со всех аккаунтов',
        {label:'📡 Сканировать', fn:'scanGifts()'}));
      return;
    }
    giftsRender();
  } catch(e) {
    txt('giftsStats','');
    txt('giftsList', errHtml(errRu(e), 'openGifts()'));
  }
}

// Внешнего текста в onclick нет — только индекс строки.
function giftsRender() {
  txt('giftsList', GIFT_ROWS.map((i,n)=>{
    const can = !!i.is_transferable;
    const on = GIFT_SEL.has(n);
    const who = esc(i.first_name || i.phone || 'аккаунт');
    const cost = i.stars_cost ? ('⭐ ' + num(i.stars_cost)) : 'без списания';
    return `<div class="row tap" onclick="giftToggle(${n})" role="button" tabindex="0">
      <div class="row-ico" style="background:${can?'var(--bg-green-16)':'var(--bg2)'}">${on?'✅':(i.is_unique?'💎':i.is_premium?'⭐':'🎁')}</div>
      <div class="row-body">
        <div class="row-name">${esc(i.gift_type||'Подарок')}</div>
        <div class="row-val" style="white-space:normal">${who} · ${cost} · ${can?'можно передать':'передать нельзя'}</div>
      </div></div>`;
  }).join(''));
  txt('giftsMore', moreBtn(GIFT_ROWS.length, GIFT_SHOWN, 'giftsLoadMore()'));
  giftsBar();
}

function giftToggle(n) {
  const g = GIFT_ROWS[n];
  if (!g) return;
  if (!g.is_transferable) {
    toast('🚫 Этот подарок Telegram передавать не разрешает');
    return;
  }
  if (GIFT_SEL.has(n)) GIFT_SEL.delete(n); else GIFT_SEL.add(n);
  giftsRender();
}

function giftsSelectAll() {
  const all = GIFT_ROWS.map((g,n)=>g.is_transferable?n:-1).filter(n=>n>=0);
  GIFT_SEL = new Set(GIFT_SEL.size === all.length ? [] : all);
  giftsRender();
}

function giftsBar() {
  const can = GIFT_ROWS.filter(g=>g.is_transferable).length;
  if (!can) {
    txt('giftsBar','<div class="li-sub wrap" style="text-align:center">Среди найденных подарков нет ни одного, который Telegram разрешает передавать</div>');
    return;
  }
  const n = GIFT_SEL.size;
  const stars = [...GIFT_SEL].reduce((s,i)=>s+Number((GIFT_ROWS[i]||{}).stars_cost||0),0);
  txt('giftsBar', `
    <button class="btn btn-s" style="width:100%;margin-bottom:8px" onclick="giftsSelectAll()">${n===can?'Снять выбор':'Выбрать все передаваемые · '+num(can)}</button>
    <button class="btn btn-p" style="width:100%" ${n?'':'disabled'} onclick="giftsTransferStart()">📤 Передать выбранные${n?' · '+num(n)+(stars?' · ⭐ '+num(stars):''):''}</button>`);
}

// ── Шаг получателя ──────────────────────────────────────────────
function giftsTransferStart() {
  if (!GIFT_SEL.size) { toast('❗ Выберите подарки'); return; }
  push('s-gifttransfer');
  const n = GIFT_SEL.size;
  const stars = [...GIFT_SEL].reduce((s,i)=>s+Number((GIFT_ROWS[i]||{}).stars_cost||0),0);
  txt('gtSummary',`
    <div class="row"><div class="row-body"><div class="row-name">Уйдёт подарков</div><div class="row-val">${num(n)}</div></div></div>
    <div class="row"><div class="row-body"><div class="row-name">Расход на передачу</div><div class="row-val">${stars?('⭐ '+num(stars)):'без списания'}</div></div></div>
    <div class="row"><div class="row-body"><div class="row-name">Отменить передачу нельзя</div><div class="li-sub wrap">Подарки уйдут получателю, вернуть их сможет только он</div></div></div>`);
  gtLoadSaved();
}

async function gtLoadSaved(more) {
  if (!more) { GIFT_RECIPS = []; GIFT_RECIPS_TOTAL = 0; }
  try {
    const d = await api('/api/miniapp/gifts/recipients?limit=100&offset=' + GIFT_RECIPS.length);
    GIFT_RECIPS = GIFT_RECIPS.concat(listOf(d,'recipients'));
    GIFT_RECIPS_TOTAL = Number(totalOf(d, GIFT_RECIPS));
    const gtTotal = GIFT_RECIPS_TOTAL;
    if (!GIFT_RECIPS.length) { txt('gtSaved',''); return; }
    // `moreBtn` сам печатает «показать ещё · N из M» — число владелец видит,
    // а не догадывается, что список кончился.
    txt('gtSaved', '<div class="sec">Сохранённые получатели</div>'
      + moreBtn(GIFT_RECIPS.length, gtTotal, 'gtShowAllSaved()')
      + GIFT_RECIPS.map((r,n)=>`
      <div class="row tap" onclick="gtPickSaved(${n})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-blue-16)">${r.is_main_admin?'👑':'👤'}</div>
        <div class="row-body"><div class="row-name">${esc(r.name||('@'+(r.username||'')))}</div>
          <div class="row-val">@${esc(r.username||'')}</div></div>
        <span class="icon-tap" onclick="event.stopPropagation();gtDelSaved(${n},this)" role="button" tabindex="0" aria-label="Удалить получателя">🗑</span></div>`).join(''));
  } catch(e) {
    // Пустота вместо списка здесь особенно дорога: передача подарка
    // необратима, а без сохранённых получателей владелец вводит ник руками —
    // и опечатка уходит чужому человеку навсегда. Нашлось обходом на
    // пятисотках: «СБОЙ СКРЫТ s-gifttransfer».
    txt('gtSaved', '<div class="sec">Сохранённые получатели</div>'
      + errHtml(errRu(e, 'Сохранённые получатели не загрузились — '
                         + 'вводите ник вручную внимательно'),
                retryCall('gtLoadSaved')));
  }
}

// Удалить сохранённого получателя, как «🗑» в боте. Подарки уже
// переданные не трогаются: удаляется только запись в списке.
async function gtDelSaved(n, el) {
  const r = GIFT_RECIPS[n];
  if (!r || !await confirmDelete('Удалить получателя', el)) return;
  try {
    await api('/api/miniapp/gifts/recipients/' + Number(r.id), {method:'DELETE'});
    toast('✅ Получатель удалён');
    gtLoadSaved();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось удалить получателя')); }
}

function gtShowAllSaved() {
  // Передача подарка необратима: выбрать не того получателя из-за того, что
  // нужный не влез в страницу, дороже лишнего запроса.
  gtLoadSaved(true);
}

function gtPickSaved(n) {
  const r = GIFT_RECIPS[n];
  if (!r) return;
  const el = document.getElementById('gtRecipient');
  if (el) el.value = '@' + (r.username||'');
}

function gtRecipInput() { /* поле читается при отправке */ }

function gtPay(src, btn) {
  GIFT_PAY = src || 'auto';
  document.querySelectorAll('#gt-seg .seg-opt').forEach(x=>x.classList.remove('on'));
  if (btn) btn.classList.add('on');
}

async function giftsTransferSubmit() {
  const el = document.getElementById('gtRecipient');
  const recipient = (el ? el.value : '').trim();
  if (!recipient) { toast('❗ Укажите @username получателя'); return; }
  const ids = [...GIFT_SEL].map(i=>(GIFT_ROWS[i]||{}).id).filter(Boolean);
  if (!ids.length) { toast('❗ Выберите подарки'); return; }
  const btn = document.getElementById('gtGo');
  if (btn) { btn.disabled = true; btn.textContent = 'Проверяю…'; }
  try {
    // Сначала предпросмотр: сервер отсеивает непередаваемое и считает расход,
    // и владелец подтверждает то, что уйдёт на самом деле.
    const pv = await api('/api/miniapp/gifts/transfer/preview', {method:'POST',
      body: JSON.stringify({inventory_ids: ids, recipient, payment_source: GIFT_PAY})});
    if (pv.recipient_error) { toast('⚠️ ' + pv.recipient_error); return; }
    const parts = [`Передать @${pv.recipient} ${num(pv.count)} ${plural(pv.count,'подарок','подарка','подарков')}?`];
    if (pv.stars) parts.push(`Спишется на передачу: ⭐ ${num(pv.stars)}.`);
    if (pv.skipped) parts.push(`Пропущено как непередаваемые: ${num(pv.skipped)}.`);
    parts.push('Отменить передачу нельзя.');
    if (!await askConfirm(parts.join('\n'))) return;
    const r = await api('/api/miniapp/gifts/transfer', {method:'POST',
      body: JSON.stringify({inventory_ids: ids, recipient, payment_source: GIFT_PAY})});
    // Предупреждения проверки плана (например, источник оплаты может быть
    // недоступен) показываем отдельно: в тосте они бы затёрли друг друга, а
    // уходят реальные подарки — такое владелец должен прочитать.
    const warns = r.warnings||[];
    if (warns.length) await showInfo(warns.join('\n\n'));
    toast(`📤 Передача поставлена в очередь: ${num(r.count||pv.count)}`);
    GIFT_SEL = new Set();
    if (r.op_id) openOpDetail(r.op_id); else back();
  } catch(e) {
    toast('⚠️ ' + errRu(e,'Не удалось поставить передачу'));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '📤 Передать'; }
  }
}

async function scanGifts() {
  try {
    const r = await api('/api/miniapp/gifts/scan',{method:'POST'});
    toast(`📡 Сканирование запущено (#${r.op_id})`);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Mass Inviter ────────────────────────────────────────────────
// Разобрать выбор сегмента инвайта в адресацию для бэкенда.
//   ''        → весь список контактов (без фильтров)
//   'fav'     → избранные
//   'tag:XXX' → по тегу XXX
//   число     → сохранённый сегмент по id
// Единая точка разбора, чтобы превью аудитории и запуск не разошлись.
function _inviteSegSel() {
  const v = document.getElementById('massInviteSegment')?.value || '';
  if (v === 'fav') return {segment_filters:{favorite_only:true}};
  if (v.indexOf('tag:') === 0) return {segment_filters:{tag: v.slice(4)}};
  if (/^\d+$/.test(v)) return {saved_segment_id: parseInt(v, 10)};
  return {};
}
