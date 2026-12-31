'use strict';
/* Инструменты ботов и роста: подписчики, ЛС-кампании, глубокие ссылки, команды и профиль, жалобы, накрутка, новые пользователи, диагностика, агент роста, A/B и SEO.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Bot Subscribers ─────────────────────────────────────────────
async function loadMoreSubs() {
  await loadBotSubs(true);
}

// ── DM Campaign modal ───────────────────────────────────────────
function closeCmpModal() { document.getElementById('cmpMbg').classList.remove('show'); }

async function loadCmpSegments() {
  const sel = document.getElementById('cmpSegment');
  if (!sel) return;
  if (CMP_SEGMENTS) { renderCmpSegments(); return; }
  sel.innerHTML = '<option value="">Загрузка…</option>';
  try {
    const d = await api('/api/miniapp/uch/segments');
    CMP_SEGMENTS = d.segments || [];
  } catch(e) {
    CMP_SEGMENTS = [];
    sel.innerHTML = '<option value="">Не удалось загрузить сегменты</option>';
    return;
  }
  renderCmpSegments();
}

function renderCmpSegments() {
  const sel = document.getElementById('cmpSegment');
  if (!sel) return;
  if (!CMP_SEGMENTS.length) {
    sel.innerHTML = '<option value="">Нет сохранённых сегментов — создайте в «Контактах»</option>';
    return;
  }
  sel.innerHTML = CMP_SEGMENTS.map(s=>{
    const cnt = (s.count==null) ? '' : ' · '+num(s.count)+' конт.';
    return `<option value="${s.id}">${esc(s.name||('Сегмент #'+s.id))}${cnt}</option>`;
  }).join('');
}

// Локальный предпросмотр Spintax: тот же {A|B} что движок разворачивает на отправке.
function previewCmpSpintax() {
  const raw = document.getElementById('cmpText').value;
  const el = document.getElementById('cmpSpinPreview');
  if (!raw.trim()) { el.style.display='none'; return; }
  // Порядок обязан совпадать с движком: сначала персонализация, потом спинтакс.
  // Иначе предпросмотр показывал бы «Привет, name!» — ровно тот текст, который
  // раньше и уходил получателям.
  let t = raw
    .replace(/\{name\}/g, 'Иван')
    .replace(/\{first_name\}/g, 'Иван')
    .replace(/\{last_name\}/g, 'Петров')
    .replace(/\{username\}/g, '@ivan');
  let guard = 0;
  while (t.indexOf('{')>=0 && t.indexOf('}')>=0 && guard++ < 50) {
    t = t.replace(/\{([^{}]+)\}/g, (m,g)=>{ const p=g.split('|'); return p[Math.floor(Math.random()*p.length)]; });
  }
  el.textContent = '🎲 ' + t + '  (имя — пример)';
  el.style.display = 'block';
}

async function saveCmp() {
  const name = document.getElementById('cmpName').value.trim();
  const text = document.getElementById('cmpText').value.trim();
  const target_type = document.getElementById('cmpTargetType').value;
  const needBot = (target_type==='bot_users' || target_type==='cohort');
  const target_id = needBot ? document.getElementById('cmpBot').value : null;
  const cohort_type = target_type==='cohort' ? document.getElementById('cmpCohort').value : null;
  const pace = document.getElementById('cmpPace')?.value || 'normal';
  const perAccRaw = document.getElementById('cmpPerAcc').value.trim();
  const errEl = document.getElementById('cmpErr');
  errEl.style.display='none';
  if (!name) { errEl.textContent='Введите название'; errEl.style.display='block'; return; }
  if (!text) { errEl.textContent='Введите текст'; errEl.style.display='block'; return; }
  if (!CMP_EDIT_ID && needBot && !target_id) { errEl.textContent='Выберите бота'; errEl.style.display='block'; return; }
  const payload = {name, text, target_type, target_id, pace, cohort_type};
  if (target_type==='segment') {
    const segId = document.getElementById('cmpSegment')?.value;
    if (!segId) { errEl.textContent='Выберите сегмент (создайте его в «Контактах»)'; errEl.style.display='block'; return; }
    payload.target_id = segId;
  }
  // Пришли «из парсера» — таргетим ИМЕННО тот запуск (backend: parsed_audience +
  // target_id=parse_run_id). Без этого рассылка шла по ВСЕЙ аудитории парсера.
  if (target_type==='parsed_audience' && CMP_PARSE_RUN) payload.target_id = CMP_PARSE_RUN;
  if (target_type==='import_list') {
    const imp = document.getElementById('cmpImport').value.trim();
    if (!imp) { errEl.textContent='Вставьте список получателей'; errEl.style.display='block'; return; }
    payload.import_list = imp;
  }
  if (perAccRaw) payload.per_account_daily = parseInt(perAccRaw);
  payload.quiet_hours = !!document.getElementById('cmpQuiet')?.checked;
  { const _nf=(document.getElementById('cmpNameFb')?.value||'').trim(); if(_nf) payload.name_fallback=_nf; }
  { const _vs = typeof cmpVarValues==='function' ? cmpVarValues() : []; if(_vs.length) payload.variants=_vs; }
  const media = document.getElementById('cmpMedia')?.value.trim();
  if (media) payload.media_url = media;
  const btn = document.getElementById('cmpBtn');
  btn.disabled=true; btn.textContent='⏳ Сохранение...';
  if (CMP_EDIT_ID) {
    try {
      await api('/api/miniapp/dm_campaign/'+CMP_EDIT_ID, {method:'PATCH', body: JSON.stringify({
        name, text, pace,
        per_account_daily: perAccRaw ? parseInt(perAccRaw) : null,
        quiet_hours: !!document.getElementById('cmpQuiet')?.checked,
        media_url: document.getElementById('cmpMedia')?.value.trim() || '',
        name_fallback: (document.getElementById('cmpNameFb')?.value||'').trim(),
        variants: typeof cmpVarValues==='function' ? cmpVarValues() : [],
      })});
      closeCmpModal();
      tg.HapticFeedback?.notificationOccurred('success');
      toast('💾 Изменения сохранены');
      openDmCampaigns();
    } catch(e) {
      errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
      tg.HapticFeedback?.notificationOccurred('error');
    } finally {
      btn.disabled=false; btn.textContent='💾 Сохранить изменения';
    }
    return;
  }
  try {
    const d = await api('/api/miniapp/dm_campaigns', {
      method:'POST',
      body: JSON.stringify(payload)
    });
    closeCmpModal();
    tg.HapticFeedback?.notificationOccurred('success');
    toast('✅ Кампания в ЛС создана · '+num(d.total_targets)+' получателей');
    LOADED['broadcasts']=false; if (CUR==='broadcasts') { LOADED['broadcasts']=true; loadBroadcasts(); }
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='📨 Создать черновик'; }
}

// ── Post to channel modal ───────────────────────────────────────
function openChPostModal(chId) {
  CH_POST_ID = chId;
  document.getElementById('chPostText').value='';
  { const _s=document.getElementById('chPostSchedule'); if(_s) _s.value='0'; }
  document.getElementById('chPostLen').textContent='0';
  document.getElementById('chPostErr').style.display='none';
  document.getElementById('chPostBtn').disabled=false;
  document.getElementById('chPostBtn').textContent='📤 Опубликовать';
  document.getElementById('chPostMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeChPost() { document.getElementById('chPostMbg').classList.remove('show'); }

async function sendChPost() {
  const text = document.getElementById('chPostText').value.trim();
  const errEl = document.getElementById('chPostErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст поста'; errEl.style.display='block'; return; }
  const schedMin = parseInt(document.getElementById('chPostSchedule')?.value||'0')||0;
  const schedLabel = document.getElementById('chPostSchedule')?.selectedOptions[0]?.textContent || 'Сейчас';
  const btn = document.getElementById('chPostBtn');
  btn.disabled=true; btn.textContent='⏳ Публикация...';
  try {
    const payload={text}; if(schedMin>0) payload.schedule_minutes=schedMin;
    const d = await api('/api/miniapp/channel/'+CH_POST_ID+'/post', {
      method:'POST', body: JSON.stringify(payload)
    });
    closeChPost();
    tg.HapticFeedback?.notificationOccurred('success');
    toast(schedMin>0 ? `⏰ Публикация запланирована (${schedLabel.toLowerCase()})` : '✅ Пост поставлен в очередь · op #'+d.op_id);
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled=false; btn.textContent='📤 Опубликовать'; }
}

// Окно «🎁 Реферальная программа» (goRef/closeRef/copyRef) убрано: строка
// настроек ведёт на экран s-referral, который даёт то же и больше — код,
// готовую ссылку с сервера, копирование, «Поделиться», комиссию, начисления
// днями и список приглашённых. Разметки окна в index.html уже нет.

// ── Deep Links ──────────────────────────────────────────────────
async function openDeeplinks(botId) {
  DL_BOT_ID = botId;
  push('s-deeplinks');
  loadDeeplinks();
}

// Ссылка — то, ради чего экран и существует: её отдают людям. Экран показывал
// «?start=promo» и кнопку удаления, а самой ссылки не было нигде.
function dlUrl(i) {
  const l = _DL_ROWS[i];
  if (!l || !_DL_BOT_UNAME) return '';
  return 'https://t.me/' + _DL_BOT_UNAME + '?start=' + l.start_param;
}

function dlCopy(i) {
  const u = dlUrl(i);
  if (!u) { toast('⚠️ У бота нет имени — ссылку не собрать'); return; }
  copyToClipboard(u, '🔗 Ссылка скопирована');
}

function dlShare(i) {
  const l = _DL_ROWS[i], u = dlUrl(i);
  if (!u) { toast('⚠️ У бота нет имени — ссылку не собрать'); return; }
  // Пересылка через Telegram — то, как такой ссылкой пользуются на самом деле.
  const url = 'https://t.me/share/url?url=' + encodeURIComponent(u)
            + '&text=' + encodeURIComponent(l && l.name ? l.name : '');
  try { if (tg && tg.openTelegramLink) { tg.openTelegramLink(url); return; } } catch(_) {}
  copyToClipboard(u, '🔗 Ссылка скопирована');
}

async function loadDeeplinks(more) {
  // Плитки называют ВСЕ ссылки бота, а не показанную страницу: раньше у бота с
  // сорока ссылками было написано «Ссылок 30», а клики складывались по этим же
  // тридцати. Страница доклеивается по смещению, поэтому «Показать ещё»
  // исчезает ровно там, где ссылки закончились.
  if (!more) { _DL_OFFSET = 0; _DL_ROWS = [];
    txt('dlList', '<div class="spin-wrap"><div class="spin"></div></div>');
    txt('dlStats', ''); }
  try {
    const d = await api('/api/miniapp/bot/'+DL_BOT_ID+'/deeplinks?limit=30&offset='+_DL_OFFSET);
    const page = listOf(d,'links');
    const links = more ? _DL_ROWS.concat(page) : page;
    const linksTotal = totalOf(d, links);
    _DL_ROWS = links;
    _DL_OFFSET = links.length;
    _DL_BOT_UNAME = (d.bot_username||'').replace(/^@/,'');
    txt('dlStats', `
      <div class="kpi-card"><div class="kpi-val">${num(linksTotal)}</div><div class="kpi-lbl">Ссылок</div></div>
      <div class="kpi-card"><div class="kpi-val">${num(d.total_clicks)}</div><div class="kpi-lbl">Кликов</div></div>
      <div class="kpi-card"><div class="kpi-val">${num(d.referrals)}</div><div class="kpi-lbl">Рефералов</div></div>
    `);
    if (!links.length) { txt('dlList', empty('🔗','Ссылок пока нет','Ссылка приводит человека в бота с меткой: видно, откуда он пришёл и сколько таких',{label:'➕ Создать ссылку',fn:'openDlModal()'})); return; }
    // Предупреждение собирается в ту же строку, что и список. Раньше оно
    // писалось в dlList, а список доклеивался к его innerHTML — с «Показать
    // ещё» так дописалась бы ВТОРАЯ копия уже показанных ссылок.
    const dlHead = _DL_BOT_UNAME ? '' : `<div style="font-size:var(--fs-sm);color:var(--orange);padding:0 16px 8px;line-height:1.4">⚠️ У бота не записано имя, поэтому ссылку собрать не из чего. Откройте карточку бота и обновите данные.</div>`;
    txt('dlList', dlHead + links.map((l,i)=>`
      <div class="li tap" onclick="dlCopy(${i})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-violet-16)">🔗</div>
        <div class="row-body">
          <div class="row-name">${esc(l.name)}</div>
          <div class="li-sub wrap">${_DL_BOT_UNAME?'t.me/'+esc(_DL_BOT_UNAME)+'?start='+esc(l.start_param):'?start='+esc(l.start_param)}</div>
          <div class="li-sub" style="color:var(--hint)">${num(l.click_count)} ${plural(l.click_count,'клик','клика','кликов')} · ${num(l.unique_users)} ${plural(l.unique_users,'человек','человека','человек')}${l.created_at?' · создана '+esc(ago(l.created_at)):''}</div>
        </div>
        <div class="row-right" style="display:flex;align-items:center;gap:6px" onclick="event.stopPropagation()">
          <button class="btn btn-s" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm)" onclick="dlShare(${i})" aria-label="Переслать">📨</button>
          <button class="btn btn-s" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm)" onclick="renameDl(${Number(l.id)}, '${escJs(String(l.name || ''))}')" aria-label="Переименовать ссылку">✏️</button>
          <button class="btn btn-d" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm)" onclick="deleteDl(${Number(l.id)}, this)" aria-label="Удалить">✕</button>
        </div>
      </div>
    `).join('') + moreBtn(links.length, linksTotal, 'loadDeeplinks(1)'));
  } catch(e) { txt('dlList', errHtml(errRu(e),'loadDeeplinks()')); }
}

function openDlModal() {
  document.getElementById('dlName').value='';
  document.getElementById('dlParam').value='';
  document.getElementById('dlErr').textContent='';
  document.getElementById('dlMbg').classList.add('show');
}

function closeDlModal() { document.getElementById('dlMbg').classList.remove('show'); }

async function saveDl() {
  const name = document.getElementById('dlName').value.trim();
  const param = document.getElementById('dlParam').value.trim();
  const errEl = document.getElementById('dlErr');
  errEl.textContent='';
  if (!name) { errEl.textContent='Введите название'; return; }
  if (!param) { errEl.textContent='Введите start-параметр'; return; }
  if (!/^[a-zA-Z0-9_-]{1,64}$/.test(param)) { errEl.textContent='Только a-z, A-Z, 0-9, _ и - (до 64 символов)'; return; }
  const btn = document.getElementById('dlBtn');
  btn.disabled=true; btn.textContent='Создаю…';
  try {
    await api('/api/miniapp/bot/'+DL_BOT_ID+'/deeplink', {method:'POST', body:JSON.stringify({name,start_param:param})});
    closeDlModal();
    toast('✅ Deep Link создан');
    loadDeeplinks();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='➕ Создать'; }
}

// Имя — единственное, что у ссылки можно поправить безопасно: start_param уже
// роздан людям, а клики и уникальные посетители накоплены на этой строке.
// Раньше опечатка в названии означала «удалить и создать заново» — с потерей
// и ссылки, и счётчиков.
async function renameDl(linkId, current) {
  const said = await askPrompt('Название ссылки', {value: current});
  if (said === null || said === undefined) return;
  const name = String(said).trim();
  if (!name) { toast('⚠️ Назовите ссылку'); return; }
  if (name === String(current || '').trim()) return;
  try {
    const r = await api('/api/miniapp/deeplink/' + Number(linkId),
                        {method: 'POST', body: JSON.stringify({name})});
    toast('✏️ Теперь «' + (r.name || name) + '»');
    loadDeeplinks();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переименовать')); }
}

async function deleteDl(linkId, _el) {
  if (!await confirmDelete('Удалить Deep Link', _el)) return;
  try {
    await api('/api/miniapp/deeplink/'+linkId, {method:'DELETE'});
    toast('✅ Удалено');
    loadDeeplinks();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Engagement ──────────────────────────────────────────────────
async function openEngagement(botId) {
  ENG_BOT_ID = botId;
  push('s-engagement');
  loadEngagement();
}

async function loadEngagement() {
  txt('engGrid', '<div class="spin-wrap" style="grid-column:1/-1"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/bot/'+ENG_BOT_ID+'/engagement');
    // Кампания по когорте считает получателей по журналу активности. Если
    // числа выше посчитаны запасным путём, карточка обещала бы рассылку,
    // которая не найдёт никого.
    const ready = d.cohort_ready !== false;
    let h = ENG_SEGS.map(s=>{
      const n = d[s.key]||0;
      const pc = d.total?Math.round(n/d.total*100):0;
      const act = (ready && n) ? ` onclick="startCampaignFromCohort('${s.key}')" role="button" tabindex="0" style="background:${s.color};text-align:center;cursor:pointer"`
                               : ` style="background:${s.color};text-align:center"`;
      return `<div class="card"${act}>
        <div style="font-size:28px">${s.ico}</div>
        <div style="font-size:24px;font-weight:700;margin:4px 0">${num(n)}</div>
        <div style="font-size:var(--fs-sm);color:var(--hint)">${s.label}</div>
        <div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${pc}% · ${s.when}</div>
        ${(ready && n) ? '<div style="font-size:var(--fs-xs);color:var(--accent);margin-top:4px">Написать им ›</div>' : ''}
      </div>`;
    }).join('');
    if (!ready) {
      h += `<div style="grid-column:1/-1" class="card">
        <div style="font-size:var(--fs-md);color:var(--hint)">Числа посчитаны по последнему визиту подписчика, а рассылка по когорте берёт журнал активности — его сейчас прочитать не удалось. Пока он недоступен, написать когорте отсюда нельзя.</div>
      </div>`;
    } else if (!d.total) {
      h += `<div style="grid-column:1/-1">${empty('👥','У бота ещё нет подписчиков',
        'Как только люди начнут ему писать, они разойдутся по этим четырём группам, и каждой можно будет написать отдельно.')}</div>`;
    }
    if (ready && d.total) {
      h += `<div style="grid-column:1/-1" class="card" id="engTag">
        <div style="font-size:var(--fs-md);font-weight:600">🏷 Теги по активности</div>
        <div style="font-size:var(--fs-sm);color:var(--hint);margin:4px 0 8px">Каждый подписчик получит тег activity:hot, warm, cold или lost по последнему визиту. По тегам можно фильтровать CRM и делать рассылки. Старые теги activity: заменятся. Тариф Enterprise.</div>
        <button class="btn btn-s" onclick="engAutotag(this)">Расставить теги</button>
      </div>`;
    }
    txt('engGrid', h);
  } catch(e) { txt('engGrid', `<div style="grid-column:1/-1">${errHtml(errRu(e), 'loadEngagement()')}</div>`); }
}

// «Авто-теги по активности» из бота: один прогон на бота, ответ — сколько
// подписчиков попало в каждую группу.
async function engAutotag(btn) {
  const bot = ENG_BOT_ID, box = document.getElementById('engTag');
  if (!box || btn.disabled) return;
  btn.disabled = true; btn.textContent = 'Расставляю…';
  try {
    const d = await api('/api/miniapp/bot/'+bot+'/engagement/autotag', {method:'POST', body:'{}'});
    if (bot !== ENG_BOT_ID || !box.isConnected) return;
    if (d.locked) {
      // Текст про тариф без кнопки — тупик: читать некуда нажать.
      box.innerHTML = UI.alert({severity:'medium', title:'🔒 Теги по активности — с тарифа Enterprise',
        detail:'Данные по активности копятся и сейчас, откроются после смены тарифа.',
        buttonHtml: UI.button('Тарифы и оплата', 'openBilling')});
      return;
    }
    box.innerHTML = '<div style="font-size:var(--fs-md);font-weight:600">✅ Теги расставлены</div>'
      + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">'
      + ENG_SEGS.map(s => s.ico+' activity:'+s.key+' — '+num(d[s.key]||0)).join('<br>') + '</div>';
  } catch(e) {
    if (box.isConnected) { btn.disabled = false; btn.textContent = 'Расставить теги'; }
    toast('⚠️ '+errRu(e, 'Не удалось расставить теги'));
  }
}

// Тот же мост, что startCampaignFromParse: с экрана аудитории — сразу в
// рассылку по ИМЕННО этой группе, без повторного выбора бота и когорты.
function startCampaignFromCohort(key) {
  const seg = ENG_SEGS.find(x=>x.key===key) || {label:key, when:''};
  openCmpModal();
  const tt = document.getElementById('cmpTargetType');
  tt.value = 'cohort';
  updateCmpTargetBot();
  const bot = document.getElementById('cmpBot');
  if (bot) bot.value = String(ENG_BOT_ID);
  const co = document.getElementById('cmpCohort');
  if (co) co.value = key;
  document.getElementById('cmpName').value = 'Рассылка · ' + seg.label.toLowerCase();
  toast(`📨 Пишем группе «${seg.label}» — введите текст`);
}

// ── Bot Commands ────────────────────────────────────────────────
function openCmdModal() {
  const read = _cmdReady();
  if (!read) return;
  closeCmdModal();
  const modal = document.getElementById('cmdMbg');
  modal.commandRead = read;
  modal.classList.add('show');
}

function closeCmdModal() {
  const modal = document.getElementById('cmdMbg');
  modal.commandRead = null;
  modal.classList.remove('show');
  for (const id of ['cmdName','cmdDesc']) document.getElementById(id).value='';
  document.getElementById('cmdErr').textContent='';
  const btn = document.getElementById('cmdSaveBtn');
  btn.disabled=false; btn.textContent='➕ Добавить';
}

async function saveCmd() {
  const modal = document.getElementById('cmdMbg'), read = modal.commandRead;
  const active = () => _cmdCurrent(read) && modal.commandRead === read && modal.classList.contains('show');
  if (!active() || !read.commands || read.mutating) return;
  const cmd = document.getElementById('cmdName').value.trim();
  const desc = document.getElementById('cmdDesc').value.trim();
  const errEl = document.getElementById('cmdErr');
  errEl.textContent='';
  if (!cmd) { errEl.textContent='Введите команду'; return; }
  if (!desc) { errEl.textContent='Введите описание'; return; }
  const merged = read.commands.filter(c=>c.command!==cmd);
  merged.push({command:cmd, description:desc});
  const btn = document.getElementById('cmdSaveBtn');
  read.mutating=true; _botCommandControls(false);
  btn.disabled=true; btn.textContent='Сохраняю…';
  try {
    await _cmdWrite(read, merged, active);
    if (!active()) throw Error('Результат не подтверждён');
    closeCmdModal();
    toast('✅ Команда добавлена');
    loadBotCommands();
  } catch(e) {
    if (_cmdFailure(read)) txt('cmdList', errHtml(errRu(e), retryCall('loadBotCommands')));
  }
  finally { read.mutating=false; }
}

// ── Bot Stats (detailed) ────────────────────────────────────────
// Куда ведёт каждое число статистики. Одной таблицей, а не строкой в onclick:
// имя бота уходит вторым аргументом, и подставлять его в разметку опасно —
// в именах ботов бывают кавычки.
function bstatsGo(where) {
  if (!botStatsViewActive() || !window._bstatsLast) return;
  const id = BSTATS_BOT_ID, name = BSTATS_BOT_NAME;
  if (!id) return;
  if (where === 'subs') return openBotSubs(id, name);
  if (where === 'funnels') return openBotFunnels(id, name);
  if (where === 'relay') return openRelay(id, name);
  if (where === 'ar') return openArScreen();
  if (where === 'bcast') return openBcastForBot(id, name, BSTATS_SUBS);
}

// ── Profile Setter ──────────────────────────────────────────────
function setterCleanChanged() {
  const v = (document.getElementById('setterCleanOp')||{}).value;
  const w = document.getElementById('setterResetPassWrap');
  if (w) w.style.display = v==='reset_2fa' ? '' : 'none';
}

function setterNamePool(kind) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  if (kind==='bio') set('setterAbout', SETTER_POOLS.bio);
  else { set('setterFirstName', SETTER_POOLS[kind].first); set('setterLastName', SETTER_POOLS[kind].last); }
  previewProfileSetter();
}

function setterPreviewStale() { txt('setterPreview', ''); }

function pickSetterAvatars(btn) {
  const picker = document.createElement('input');
  picker.type = 'file'; picker.accept = 'image/*'; picker.multiple = true;
  picker.style.display = 'none';
  picker.onchange = async () => {
    const files = [...(picker.files||[])];
    picker.remove();
    if (!files.length) return;
    const label = btn.textContent;
    btn.disabled = true;
    const ta = document.getElementById('setterAvatarUrls');
    let ok = 0;
    for (let i=0; i<files.length; i++) {
      const file = files[i];
      btn.textContent = `⏳ Загружаю ${i+1} из ${files.length}…`;
      if (file.size > MEDIA_UPLOAD_MAX) { toast('⚠️ Файл больше 20 МБ пропущен'); continue; }
      try {
        const d = await uploadInlineMedia(file, 120000);
        if (d.url && ta) { ta.value = (ta.value.trim() ? ta.value.trim()+'\n' : '') + d.url; ok++; }
      } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); }
    }
    btn.disabled = false; btn.textContent = label;
    renderSetterAvatars();
    if (ok) toast(`✅ Загружено фото: ${num(ok)}`);
  };
  document.body.appendChild(picker);
  picker.click();
}

async function previewProfileSetter() {
  const box = document.getElementById('setterPreview');
  if (!box) return;
  const v = id => (document.getElementById(id)||{}).value||'';
  const body = SETTER_OP==='username'
    ? {username: v('setterUsername').trim()}
    : {first_name: v('setterFirstName'), last_name: v('setterLastName'), about: v('setterAbout')};
  if (!Object.values(body).some(x=>x.trim())) { box.innerHTML = '<div class="field-note">Заполните поля — покажем примеры</div>'; return; }
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/profile_setter/preview', {method:'POST', body:JSON.stringify(body)});
    if (SETTER_OP==='username') {
      txt('setterPreview', `<div class="card" style="font-size:var(--fs-md)">${(d.usernames||[]).map(u=>'@'+esc(u)).join('<br>')}</div>`);
      return;
    }
    const rows = (d.samples||[]).map(s=>`<div class="row"><div class="row-ico">👤</div><div class="row-body"><div class="row-name">${esc([s.first_name,s.last_name].filter(Boolean).join(' ')||'— имя не меняется —')}</div><div class="row-val">${esc(s.about||'')}</div></div></div>`).join('');
    const same = d.distinct <= 1
      ? '<div style="color:var(--orange);font-size:var(--fs-sm);margin-top:4px">⚠️ У всех аккаунтов выйдет одно и то же — добавьте варианты {а|б}</div>' : '';
    const long = (d.too_long||[]).length
      ? `<div style="color:var(--orange);font-size:var(--fs-sm);margin-top:4px">✂️ Обрежется по лимиту Telegram: ${esc(d.too_long.join(', '))}</div>` : '';
    txt('setterPreview', `<div class="lst">${rows}</div>${same}${long}`);
  } catch(e) { box.innerHTML = errHtml(errRu(e,'Не удалось показать примеры'), 'previewProfileSetter()'); }
}

function setterToggleAcc(id, on) {
  if (on) SETTER_PICKED.add(id); else SETTER_PICKED.delete(id);
  txt('setterPickedN', `Выбрано: ${num(SETTER_PICKED.size)} из ${num(SETTER_ACCS.length)}`);
}

function setterSelectAll(on) {
  const q = ((document.getElementById('setterAccSearch')||{}).value||'').trim().toLowerCase();
  SETTER_ACCS.filter(a => !q || [a.phone,a.first_name,a.username,a.persona].join(' ').toLowerCase().includes(q))
    .forEach(a => on ? SETTER_PICKED.add(a.id) : SETTER_PICKED.delete(a.id));
  renderSetterAccounts();
}

async function showSetterTwofa(el) {
  if (!await askConfirm('Показать сохранённые пароли 2FA? Не открывайте их при посторонних.')) return;
  try {
    const d = await api('/api/miniapp/profile_setter/twofa', {method:'POST', body:'{}'});
    const items = d.items||[];
    const text = items.map(i=>`${i.phone||('#'+i.id)}${i.name?' ('+i.name+')':''}: ${i.twofa}`).join('\n');
    txt('setterPreview', `<div class="card" style="font-size:var(--fs-sm)"><div style="font-weight:600;margin-bottom:6px">🔐 Пароли 2FA (${num(items.length)})</div><pre style="white-space:pre-wrap;word-break:break-all;font-size:var(--fs-sm);margin:0">${esc(text)}</pre><button class="btn btn-s" style="width:100%;margin-top:8px;font-size:var(--fs-md)" onclick="copyText(this.previousElementSibling.textContent)">📋 Скопировать</button></div>`);
    const w = document.getElementById('setterPreviewWrap'); if (w) w.style.display = '';
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось получить пароли')); }
}

async function submitProfileSetter(canary) {
  const errEl = document.getElementById('setterErr');
  errEl.textContent='';
  const acc_count = parseInt(document.getElementById('setterCount').value)||0;
  const op = SETTER_OP==='cleanup' ? ((document.getElementById('setterCleanOp')||{}).value||'close_sessions') : SETTER_OP;
  const body = {op, acc_count, canary: !!canary};
  if (SETTER_PICK_MODE==='manual') {
    if (!SETTER_PICKED.size) { errEl.textContent='Отметьте аккаунты в списке'; return; }
    body.account_ids = SETTER_ACCS.map(a=>a.id).filter(i=>SETTER_PICKED.has(i));
  }
  const v = id => ((document.getElementById(id)||{}).value||'').trim();
  if (op==='name') {
    body.first_name = v('setterFirstName');
    body.last_name = v('setterLastName');
    body.about = v('setterAbout');
    if (!body.first_name && !body.last_name && !body.about) { errEl.textContent='Заполните хотя бы одно поле'; return; }
  } else if (op==='avatar') {
    body.avatar_urls = _setterAvatarList();
    if (!body.avatar_urls.length) { errEl.textContent='Добавьте хотя бы одну картинку'; return; }
  } else if (op==='username') {
    body.username = v('setterUsername');
    if (!body.username) { errEl.textContent='Укажите шаблон юзернейма'; return; }
  } else if (op==='2fa') {
    body.random_password = !!(document.getElementById('setter2faRandom')||{}).checked;
    body.new_password = body.random_password ? '' : v('setter2faNew');
    body.current_password = v('setter2faCur');
    body.hint = v('setter2faHint');
    if (!body.random_password && !body.new_password) { errEl.textContent='Введите новый пароль'; return; }
  } else if (op==='privacy') {
    body.privacy_key = v('setterPrivKey');
    body.privacy_allow = v('setterPrivAllow')==='1';
  } else if (op==='reset_2fa') {
    body.current_password = v('setterResetPass');
  }
  // Операция идёт по нескольким аккаунтам сразу и не откатывается. Отдельно
  // про 2FA: пароль ставится НА аккаунты, и если он потеряется, потеряются и
  // они — это единственное действие здесь, которое нельзя исправить повтором.
  const _setterN = canary ? 1 : (body.account_ids ? body.account_ids.length : (acc_count > 0 ? acc_count : 0));
  // Предложный падеж: «на 40 аккаунтах», а не «на 40 аккаунтов».
  const _setterScale = _setterN
    ? `${num(_setterN)} ${plural(_setterN,'аккаунте','аккаунтах','аккаунтах')}`
    : 'всех подходящих аккаунтах';
  const _setterWhat = {name:'Сменить имя и описание', avatar:'Сменить аватар', username:'Сменить юзернейм',
    '2fa':'Поставить пароль двухфакторной защиты', privacy:'Изменить приватность',
    close_sessions:'Закрыть все чужие сеансы', remove_avatar:'Удалить все фото профиля',
    clear_bio:'Очистить описание', reset_2fa:'Снять пароль двухфакторной защиты'}[op] || 'Изменить оформление';
  const _setterWarn = SETTER_OP==='2fa'
    ? '\n\n⚠️ Запишите пароль. Потеряете его — потеряете доступ к этим аккаунтам, восстановить его нечем. Он сохранится у аккаунтов зашифрованным — посмотреть можно на этом экране.'
    : (op==='close_sessions' ? '\n\n⚠️ Все остальные устройства и программы, где открыты эти аккаунты, будут отключены.' : '');
  const _setterTry = canary ? '\n\n🧪 Это проба: сначала один аккаунт. Проверьте результат и запускайте на всех.' : '';
  if (!await askConfirm(`${_setterWhat} на ${_setterScale}?${_setterWarn}${_setterTry}`)) return;
  const btn = document.getElementById(canary ? 'setterCanaryBtn' : 'setterBtn');
  const label = btn.textContent;
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await api('/api/miniapp/profile_setter', {method:'POST', body:JSON.stringify(body)});
    if (canary) {
      toast(`🧪 Проба запущена (#${r.op_id}) — проверьте аккаунт и жмите «Запустить»`);
      openOpDetail(r.op_id);
    } else {
      toast(`✅ ${r.label} — поставлено в очередь (#${r.op_id})`);
      back();
    }
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent=label; }
}

// ── Reporter ────────────────────────────────────────────────────
async function openReporter() {
  push('s-reporter');
  txt('reporterHistory','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    // Фильтр по типу считает сервер: раньше брали общую страницу очереди и
    // отбирали свои операции здесь — стоило другим вытеснить последнюю, и
    // экран писал «истории нет», хотя она была.
    const d = await api('/api/miniapp/operations?op_type=report_peer&limit=10&offset=0');
    const ops = d.operations||[];
    txt('reporterHistory', ops.length ? ops.map(o=>`
      <div class="row tap" onclick="openOpDetail(${Number(o.id)})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-red-16)">🚨</div>
        <div class="row-body">
          <div class="row-name">${esc(o.label||'Жалоба')}</div>
          <div class="row-val"><span class="badge ${stb(o.status)[0]}">${stb(o.status)[1]}</span> · ${num(o.done_items||0)}/${num(o.total_items||0)}</div>
        </div><span class="chev">›</span>
      </div>
    `).join('') : empty('🚨','Жалоб ещё не было','Здесь появятся ваши запуски и их результат'));
  } catch(e) {
    txt('reporterHistory', errHtml(errRu(e), 'openReporter()'));
  }
}

async function submitReporter() {
  const target = document.getElementById('reporterTarget').value.trim();
  const reason = document.getElementById('reporterReason').value;
  const acc_count = parseInt(document.getElementById('reporterAccCount').value)||5;
  const errEl = document.getElementById('reporterErr');
  if (!target) { errEl.textContent='Укажите цель'; return; }
  if (!await askConfirm(`Отправить ${acc_count} ${plural(acc_count,'репорта','репортов','репортов')} на «${target}»?`)) return;
  const btn = document.getElementById('reporterBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await api('/api/miniapp/reporter',{method:'POST',body:JSON.stringify({target,reason,acc_count})});
    toast(`🚨 Репорт поставлен в очередь (#${r.op_id})`);
    errEl.textContent='';
    openReporter();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='🚨 Отправить репорт'; }
}

async function openComplaints(seed = '', category = '') {
  const sel = document.getElementById('cmpCategory');
  const target = document.getElementById('cmpTarget');
  const evidence = document.getElementById('cmpEvidence');
  const context = document.getElementById('cmpContext');
  if (seed && seed !== target.value.trim()) {
    if ((target.value || evidence.value || context.value) &&
        !await askConfirm('Заменить черновик и очистить старые доказательства и описание?')) return;
    target.value = seed;
    evidence.value = '';
    context.value = '';
    sel.value = '';
    invalidateComplaintDraft();
  }
  push('s-complaints');
  loadComplaintPickers();
  const generation = ++CMP_CATEGORY_LOAD;
  try {
    const d = await api('/api/miniapp/report_channels');
    if (generation !== CMP_CATEGORY_LOAD) return;
    const selected = sel.value || category;
    const cats = (d && d.categories) || [];
    // Адрес ручной подачи и внеплатформенные органы приходят с сервера
    // (abuse_report.categories_public): экран их не выдумывает.
    window._CMP_CATS = cats;
    sel.innerHTML = '<option value="">Выберите категорию</option>' +
      cats.map(c=>`<option value="${esc(c.key)}">${esc(c.label)}</option>`).join('');
    const value = sel.querySelectorAll('option');
    if ([...value].some(o => o.value === selected)) sel.value = selected;
    if (!sel.value) invalidateComplaintDraft();
  } catch(e) {
    if (generation !== CMP_CATEGORY_LOAD) return;
    if (!sel.value)
      sel.innerHTML = '<option value="">Категории недоступны. Вернитесь и откройте раздел заново.</option>';
  }
  _loadComplaintHistory();
}

// Короткие русские слова для разбивки журнала по состояниям. Длинные
// подписи строк приходят с сервера (status_label), здесь нужны именно
// короткие — и ни одного машинного слова на экране.
function _cmpStatusRu(code) {
  // Словарь внутри функции: код вне функций в ленивом куске исполнился бы
  // при загрузке модуля (храповик tests/test_miniapp_app_modules_load_order).
  const words = {
    submitted: 'отправлено',
    sent: 'отправлено',
    send_failed: 'не ушло',
    no_mailbox: 'нет ящика',
    needs_review: 'нужна проверка',
    draft: 'черновик',
    '?': 'без состояния',
  };
  return words[code] || String(code || 'без состояния');
}

// Журнал дел: страница и настоящая догрузка. Раньше бралась одна страница в
// тридцать записей и под ней стояло «остальные не поместились» — тридцать
// первое дело нельзя было открыть ни поиском по срезу, ни кнопкой.
function _cmpHist() {
  // Состояние живёт на объекте, а не в переменной модуля: код вне функций в
  // ленивом куске исполнился бы при загрузке, а объявлять его в index.html —
  // значит платить байтами первого открытия.
  if (!window._cmpHistState) window._cmpHistState = {rows: [], total: 0};
  return window._cmpHistState;
}

async function loadMoreComplaintHistory() {
  await _loadComplaintHistory(true);
}

async function _loadComplaintHistory(more) {
  const box = document.getElementById('cmpHistory');
  const q = (document.getElementById('cmpHistQ')?.value || '').trim();
  const st = document.getElementById('cmpHistStatus')?.value || '';
  try {
    const qs = new URLSearchParams();
    if (q) qs.set('q', q);
    if (st) qs.set('status', st);
    const H = _cmpHist();
    if (more) qs.set('offset', String(H.rows.length));
    const suffix = qs.toString() ? ('?' + qs.toString()) : '';
    const d = await api('/api/miniapp/complaint/history' + suffix) || {};
    const page = Array.isArray(d.email) ? d.email : [];
    if (more) {
      const known = new Set(H.rows.map(r => String(r.ref_id)));
      H.rows = H.rows.concat(page.filter(r => !known.has(String(r.ref_id))));
    } else {
      H.rows = page;
    }
    H.total = Number(d.total || H.rows.length);
    let rows = H.rows;
    const note = UI.more({shown: rows.length, total: H.total,
      fn: 'loadMoreComplaintHistory', allLabel: 'Показаны все дела'});
    const bySt = {};
    rows.forEach(r => {
      const s = r.status === 'sent' ? 'submitted' : (r.status || '?');
      bySt[s] = (bySt[s] || 0) + 1;
    });
    // Разбивка считается по тому, что ЗАГРУЖЕНО, и подписана по-русски:
    // раньше владельцу показывали «12× submitted · 3× send_failed».
    const counts = Object.keys(bySt).length
      ? `<div class="field-note" style="padding:6px 2px">${Object.entries(bySt)
          .map(([k, n]) => `${n}× ${_cmpStatusRu(k)}`).join(' · ')}
          <span class="dim">— по показанным</span></div>` : '';
    txt('cmpHistory', rows.length
      ? note + counts + rows.map(r=>{
          const stx = r.status_label
            || (r.status==='sent' || r.status==='submitted' ? '📨 Запрос отправлен (решение за модерацией)'
              : r.status==='send_failed' ? '⚠️ не ушло' : r.status==='no_mailbox' ? '📭 нет ящика'
              : r.status==='needs_review' ? '🔍 нужна проверка' : esc(r.status||''));
          const api = r.api_status ? ` · API: ${esc(String(r.api_status))}` : '';
          const ev = (r.evidence || []).slice(0, 4).map(x =>
            `<div class="row-val" style="padding-left:8px">🔗 ${esc(x)}</div>`).join('');
          const ch = r.channel === 'mtproto' ? '🤖 in-app' : '📧 почта';
          return `<div class="row"><div class="row-name">${esc(r.ref_id||'')} · ${esc(r.target||'')} · ${esc(r.category_label||r.category||'')}</div>
            <div class="row-val">${ch} · ${stx}${api}${r.recipient?(' → '+esc(r.recipient)):''} · ${ago(r.created_at)}</div>
            ${ev}</div>`;
        }).join('')
      : empty('📧','Ничего не найдено','Здесь появятся отправленные письма в органы. Запись «отправлено» не означает, что Telegram уже принял решение.'));
  } catch(e) { txt('cmpHistory', empty('📧','История недоступна','')); }
}

function parseComplaintReference(raw) {
  const value = raw.trim();
  const direct = /^@([A-Za-z][A-Za-z0-9_]{3,31})$/.exec(value);
  const match = /^(?:https:\/\/)?t\.me\/(?:s\/)?(c\/[1-9][0-9]{0,18}|[A-Za-z][A-Za-z0-9_]{3,31})(?:\/([1-9][0-9]{0,18}))?\/?$/i.exec(direct ? 'https://t.me/' + direct[1] : value);
  if (!match) return null;
  const key = match[1].toLowerCase();
  if (!match[2] && key.startsWith('c/')) return null;
  if (/^(addstickers|addemoji|addtheme|boost|confirmphone|giftcode|invoice|joinchat|login|proxy|setlanguage|share|socks)$/.test(key)) return null;
  return { url: 'https://t.me/' + key + (match[2] ? '/' + match[2] : ''), post: !!match[2], key };
}

function makeComplaintDraft(rawTarget, rawEvidence, label, context) {
  const target = parseComplaintReference(rawTarget);
  if (!target) throw new Error('Укажите @имя ресурса или прямую ссылку на сообщение Telegram без дополнительных параметров.');
  if (!label) throw new Error('Выберите категорию нарушения.');
  const refs = rawEvidence.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (refs.length > 30) throw new Error('Добавьте не больше 30 ссылок на конкретное нарушение.');
  const evidence = new Set(target.post ? [target.url] : []);
  for (const line of refs) {
    const post = parseComplaintReference(line);
    if (!post || !post.post) throw new Error('В доказательствах нужны прямые ссылки на сообщения, по одной в строке. Не вставляйте сам материал.');
    if (post.key !== target.key) throw new Error('Ссылка ведёт на другой ресурс. Проверьте цель или подготовьте отдельную жалобу.');
    evidence.add(post.url);
  }
  if (!evidence.size) throw new Error('Добавьте хотя бы одну ссылку на сообщение.');
  if (evidence.size > 30) throw new Error('Добавьте не больше 30 ссылок на конкретное нарушение.');
  const facts = context.trim();
  if (facts.length < 20) throw new Error('Опишите, что проверить, минимум в 20 символах.');
  if (facts.length > 2000 || /(?:data:|base64[,;])/i.test(facts)) throw new Error('Оставьте только краткое текстовое описание без вложений.');
  const links = [...evidence];
  return { url: links[0], text: [
    'Прошу проверить возможное нарушение правил Telegram.',
    'Ресурс: ' + target.url,
    'Категория: ' + label,
    'Что проверить: ' + facts,
    'Ссылки на сообщения:', ...links,
  ].join('\n') };
}

function invalidateComplaintDraft() {
  CMP_EVIDENCE_URL = '';
  document.getElementById('cmpDraft').value = '';
  document.getElementById('cmpResult').hidden = true;
  document.getElementById('complaintErr').textContent = '';
  const where = document.getElementById('cmpWhere');
  if (where) where.innerHTML = '';
}

// Куда нести черновик руками. Раньше экран отдавал текст и молчал о том,
// кому его слать, а для CSAM — ещё и о NCMEC с IWF, хотя в боте черновик их
// называет. Узел создаётся из JS: страница первого открытия не растёт.
function _cmpWhereNode() {
  let where = document.getElementById('cmpWhere');
  if (!where) {
    const box = document.getElementById('cmpResult');
    if (!box) return null;
    where = document.createElement('div');
    where.id = 'cmpWhere';
    where.style.marginTop = '8px';
    box.appendChild(where);
  }
  return where;
}

function _cmpWhereHtml(cat) {
  if (!cat) return '';
  const lines = [];
  if (cat.recipient) {
    lines.push('<div class="field-note">Адрес для ручной подачи: <b>'
      + UI.esc(cat.recipient) + '</b></div>');
  } else {
    lines.push('<div class="field-note">Почтового адреса для этой категории нет: '
      + 'подавайте через саму жалобу в Telegram.</div>');
  }
  if ((cat.escalate || []).length) {
    lines.push('<div class="field-note">Вне Telegram, подаёт сам владелец: '
      + cat.escalate.map(x => UI.esc(x)).join(' · ') + '</div>');
  }
  if (cat.key === 'copyright') {
    lines.push('<div class="field-note">Авторские права: подавайте только как '
      + 'правообладатель или его представитель.</div>');
  }
  lines.push('<div class="field-note">Infragram не открывал публикацию и ничего '
    + 'не отправлял: это только черновик.</div>');
  return lines.join('');
}

function submitComplaint() {
  invalidateComplaintDraft();
  const category = document.getElementById('cmpCategory');
  try {
    const draft = makeComplaintDraft(document.getElementById('cmpTarget').value,
      document.getElementById('cmpEvidence').value, category.value && category.selectedOptions[0]?.textContent,
      document.getElementById('cmpContext').value);
    CMP_EVIDENCE_URL = draft.url;
    const cat = (window._CMP_CATS || []).find(c => c.key === category.value) || null;
    // Адрес входит и в сам текст: скопированный черновик без получателя
    // владелец нёс бы «куда-нибудь».
    document.getElementById('cmpDraft').value = draft.text
      + (cat && cat.recipient ? '\nАдрес для ручной подачи: ' + cat.recipient : '')
      + '\nЧерновик. Не отправлен.';
    const where = _cmpWhereNode();
    if (where) where.innerHTML = _cmpWhereHtml(cat);
    document.getElementById('cmpResult').hidden = false;
    document.getElementById('cmpOpenEvidence').focus();
  } catch(e) {
    document.getElementById('complaintErr').textContent = errRu(e, 'Не удалось подготовить черновик. Проверьте поля.');
  }
}

// ── Единая отправка: /api/miniapp/complaint/submit ──────────────
// Backend (services/mini_app_protection.complaint_submit) ставит in-app
// жалобу флотом (mass_report, повод из abuse_report.tg_reason_for) и шлёт
// письма с выбранных ящиков. Здесь только выбор и честный отчёт.
async function loadComplaintPickers() {
  const fEl = document.getElementById('cmpFleetPick');
  const mEl = document.getElementById('cmpMailboxPick');
  if (fEl) fEl.innerHTML = '<div class="field-note">Загружаю аккаунты…</div>';
  if (mEl) mEl.innerHTML = '<div class="field-note">Загружаю ящики…</div>';
  try {
    const d = await api('/api/miniapp/strike/status');
    const fleet = (d && d.fleet) || [];
    const mbx = (d && d.mailboxes) || [];
    if (fEl) {
      fEl.innerHTML = fleet.length ? fleet.map(a =>
        `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 0;cursor:pointer">
          <input type="checkbox" class="cmpFleetCb" value="${esc(String(a.id))}">
          <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.label||('#'+a.id))}</span>
        </label>`
      ).join('') + `<div style="display:flex;gap:8px;margin:4px 0 8px">
          <button type="button" class="btn btn-s" onclick="complaintPickAll('fleet',true)">Выбрать все</button>
          <button type="button" class="btn btn-s" onclick="complaintPickAll('fleet',false)">Снять все</button>
        </div>` : '<div class="field-note">Нет активных аккаунтов флота. Оставьте только почтовый вектор.</div>';
    }
    if (mEl) {
      mEl.innerHTML = mbx.length ? mbx.map(m =>
        `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 0;cursor:pointer">
          <input type="checkbox" class="cmpMbxCb" value="${esc(String(m.id))}">
          <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.email||('#'+m.id))}</span>
        </label>`
      ).join('') + `<div style="display:flex;gap:8px;margin:4px 0 8px">
          <button type="button" class="btn btn-s" onclick="complaintPickAll('mailbox',true)">Выбрать все</button>
          <button type="button" class="btn btn-s" onclick="complaintPickAll('mailbox',false)">Снять все</button>
        </div>` : '<div class="field-note">Нет подключённых ящиков. Подключите SMTP — иначе уйдёт только in-app жалоба.</div>';
    }
  } catch(e) {
    if (fEl) fEl.innerHTML = empty('📇','Не удалось загрузить аккаунты','');
    if (mEl) mEl.innerHTML = empty('📭','Не удалось загрузить ящики','');
  }
}

function complaintPickAll(kind, on) {
  const cls = kind === 'fleet' ? '.cmpFleetCb' : '.cmpMbxCb';
  document.querySelectorAll(cls).forEach(cb => { cb.checked = !!on; });
}

function _complaintCollectPicks() {
  const account_ids = [...document.querySelectorAll('.cmpFleetCb:checked')]
    .map(cb => parseInt(cb.value)).filter(n => !isNaN(n));
  const mailbox_ids = [...document.querySelectorAll('.cmpMbxCb:checked')]
    .map(cb => parseInt(cb.value)).filter(n => !isNaN(n));
  return {account_ids, mailbox_ids};
}

async function submitComplaintUnified() {
  const errEl = document.getElementById('complaintErr');
  errEl.textContent = '';
  const target = (document.getElementById('cmpTarget')?.value || '').trim();
  const category = document.getElementById('cmpCategory')?.value || '';
  const categoryLabel = document.getElementById('cmpCategory')?.selectedOptions?.[0]?.textContent || category;
  const reportText = (document.getElementById('cmpContext')?.value || '').trim();
  const evidence = (document.getElementById('cmpEvidence')?.value || '').trim();
  if (!target) { errEl.textContent = 'Укажите цель жалобы (@username или ссылку)'; return; }
  if (!category) { errEl.textContent = 'Выберите категорию нарушения'; return; }
  const picks = _complaintCollectPicks();
  if (!picks.account_ids.length && !picks.mailbox_ids.length) {
    errEl.textContent = 'Отметьте хотя бы один аккаунт флота или почтовый ящик';
    return;
  }
  if (reportText.length < 20) {
    errEl.textContent = 'Опишите, что проверить — минимум 20 символов';
    return;
  }
  // Валидация как у backend (report_case.check_evidence): цель и ссылки/ID,
  // не материал. ЧЕРНОВИК (makeComplaintDraft) строже — для ручной жалобы
  // в Telegram; сюда пускаем и @цель без отдельной ссылки на пост.
  const refs = evidence ? evidence.split(/\r?\n/).map(s => s.trim()).filter(Boolean) : [];
  if (!refs.length && !parseComplaintReference(target)) {
    errEl.textContent = 'Укажите @имя, t.me-ссылку или ID цели';
    return;
  }
  // Peer без отдельных ссылок: доказательством считаем саму цель (как в
  // черновике для сообщения). Email-вектор всё равно требует ссылки —
  // backend отклонит письмо, in-app пойдёт.
  const evidenceOut = refs.length ? refs : [target];
  if (/data:|base64[,;]/i.test(refs.join(' ') + reportText)) {
    errEl.textContent = 'Нельзя прикладывать сам материал — только ссылки и ID';
    return;
  }
  const who = [
    picks.account_ids.length ? `${picks.account_ids.length} акк.` : '',
    picks.mailbox_ids.length ? `${picks.mailbox_ids.length} ящ.` : '',
  ].filter(Boolean).join(' + ');
  // Предпросмотр дела: что именно уйдёт. Подтверждение — отдельное действие.
  const evPreview = evidenceOut.slice(0, 5).map(x => '• ' + x).join('\n')
    + (evidenceOut.length > 5 ? `\n… ещё ${evidenceOut.length - 5}` : '');
  if (!await askConfirm(
    `Жалоба на ${target}\nКатегория: ${categoryLabel}\nКто: ${who}\n\n`
    + (evPreview ? `Доказательства:\n${evPreview}\n\n` : 'Доказательства: только цель (без ссылок на сообщения)\n\n')
    + `Что проверить:\n${reportText.slice(0, 280)}${reportText.length > 280 ? '…' : ''}\n\n`
    + 'In-app жалобы пойдут с отмеченных аккаунтов, письма — с ваших ящиков. '
    + 'Отменить отправленное нельзя. Решение о блокировке принимает Telegram.')) return;
  const btn = document.getElementById('complaintSendBtn');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ Отправляю…'; }
  try {
    const r = await api('/api/miniapp/complaint/submit', {
      method: 'POST',
      body: JSON.stringify({
        target, category, account_ids: picks.account_ids, mailbox_ids: picks.mailbox_ids,
        report_text: reportText, evidence: evidenceOut,
        context: reportText,
        user_confirmed: true,
        rights_holder: (document.getElementById('cmpRights')?.value || '').trim(),
      }),
    });
    const inApp = r && r.in_app;
    const email = r && r.email;
    const parts = [];
    if (inApp && inApp.op_id) parts.push(`in-app: операция #${inApp.op_id}, аккаунтов ${inApp.accounts}`);
    else if (inApp && inApp.error) parts.push('in-app: ' + inApp.error);
    if (email && email.sent) parts.push(`письма: отправлено ${email.sent}`);
    else if (email && email.error) parts.push('письма: ' + email.error);
    else if (email && email.message) parts.push('письма: ' + email.message);
    else if (email && email.status) parts.push('письма: ' + (email.status_label || email.status));
    if (r && r.ok) {
      const warn = (r.evidence_warnings || []).join(' · ');
      toast('🚨 Запросы отправлены. ' + (parts.join(' · ') || '')
        + (warn ? '\n⚠️ ' + warn : '')
        + '\nРешение о блокировке принимает Telegram.');
      invalidateComplaintDraft();
      const t = document.getElementById('cmpTarget'); if (t) t.value = '';
      _loadComplaintHistory();
    } else {
      errEl.textContent = parts.join(' · ') || 'Жалоба не отправлена';
    }
  } catch(e) {
    // 409 — дубль уже уходил; это не сетевой сбой, а честный отказ.
    errEl.textContent = errRu(e, 'Не удалось отправить жалобу');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🚨 Отправить жалобу'; }
  }
}

function openComplaintEvidence() {
  if (!CMP_EVIDENCE_URL) return;
  const webApp = window.Telegram?.WebApp;
  if (typeof webApp?.openTelegramLink === 'function') webApp.openTelegramLink(CMP_EVIDENCE_URL);
  else window.open(CMP_EVIDENCE_URL, '_blank', 'noopener,noreferrer');
}

async function submitComplianceScan() {
  const raw = document.getElementById('cscanResources').value.trim();
  const resources = raw.split(/[\s,]+/).map(s=>s.trim()).filter(Boolean);
  const per_resource_limit = parseInt(document.getElementById('cscanLimit').value)||50;
  const acc_count = parseInt(document.getElementById('cscanAccCount').value)||2;
  const errEl = document.getElementById('cscanErr');
  if (!resources.length) { errEl.textContent='Укажите хотя бы один ресурс'; return; }
  const btn = document.getElementById('cscanBtn');
  btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const r = await api('/api/miniapp/compliance_scan',{method:'POST',body:JSON.stringify({resources,per_resource_limit,acc_count})});
    toast(`🛡️ Проверка ${r.resources} ресурсов в очереди (#${r.op_id})`);
    errEl.textContent='';
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='🛡️ Запустить проверку'; }
}

// ── Boost (Накрутка) ────────────────────────────────────────────
function boostToggleEmoji(e) {
  if (BOOST_EMOJI_PICK.has(e)) BOOST_EMOJI_PICK.delete(e); else BOOST_EMOJI_PICK.add(e);
  boostRenderEmoji();
}

function boostSetRate(n) {
  const el = document.getElementById('boostRate');
  if (el) el.value = String(n);
  boostRateNote();
}

function boostPickAllFleet(on) {
  document.querySelectorAll('.boostFleetCb').forEach(cb => { cb.checked = !!on; });
}

function useBoostPreset(i) {
  const p = _boostPresets()[i]; if (!p) return;
  _boostApply(p); toast('Набор «'+p.name+'» подставлен');
}

async function saveBoostPreset() {
  const name = ((await askPrompt('Название набора', {placeholder:'Например: реакции на новый пост'})) || '').trim().slice(0, 40);
  if (!name) return;
  const list = _boostPresets().filter(p => p.name !== name);
  list.unshift(Object.assign({name}, _boostSnapshot()));
  saveFormPrefs('boostPresets', {list: list.slice(0, 12)});
  renderBoostPresets(); toast('💾 Набор «'+name+'» сохранён');
}

async function delBoostPreset(i, _el) {
  const list = _boostPresets(); const p = list[i]; if (!p) return;
  if (!await confirmDelete('Удалить набор «'+p.name+'»', _el)) return;
  list.splice(i, 1); saveFormPrefs('boostPresets', {list}); renderBoostPresets();
}

// ── Новые пользователи ──────────────────────────────────────────
// Экспорт CSV — открываем ссылку с токеном в внешнем браузере (надёжно в TMA)
async function exportCSV(path, origin) {
  await openTicketLink(path, '✅ Файл открывается для скачивания…', origin);
}

function _withTicket(path, ticket) {
  return path + (path.includes('?')?'&':'?') + 'ticket=' + encodeURIComponent(ticket);
}

// Открыть ссылку с пропуском во внешнем браузере. Telegram разрешает openLink
// только в ответ на касание, а пропуск приходит запросом — касание к этому
// моменту может «остыть». Тогда спрашиваем ещё раз: нажатие «Да» — новое касание.
// Пропуск для выгрузки из конкретного экрана: запрос привязан к сеансу этого
// экрана и не переигрывает вход после смены сеанса.
async function _originTicket(path, origin) {
  const d = await _apiRaw('/api/miniapp/url_ticket', {method:'POST',
    body: JSON.stringify({path: path.split('?')[0]}), ...origin});
  if (!d || !d.ticket) throw new Error('Не удалось получить ссылку');
  return d.ticket;
}
async function openTicketLink(path, okMsg, origin) {
  const active=origin?.editorActive || (()=>true);
  if(!active())return;
  let url;
  try { url = location.origin + _withTicket(path, await (origin ? _originTicket(path, origin) : urlTicket(path))); }
  catch(e) { if(active())toast('⚠️ ' + errRu(e, 'Не удалось подготовить файл')); return; }
  const open = () => {
    if(!active())return;
    try { tg.openLink(url, {try_instant_view:false}); }
    catch(_) { window.open(url, '_blank'); }
  };
  try { open(); }
  catch(_) {
    if (!active() || !await askConfirm('Файл готов. Открыть?')) return;
    open();
  }
  if (okMsg&&active()) toast(okMsg);
}

async function exportOpsCSV() {
  const project=OPS_PROJECT_ID, scope=_editorAuth(), revision=STACK_REV, epoch=OPS_EXPORT_EPOCH;
  const active=()=>!!scope?.token&&!!scope.proof&&scope.proof===_deviceProof&&
    scope===_editorAuth()&&revision===STACK_REV&&epoch===OPS_EXPORT_EPOCH&&
    STACK.at(-1)==='s-ops'&&project===OPS_PROJECT_ID;
  if(!active())return;
  const key='operation-export:'+revision+':'+epoch;
  if(scope.pending.has(key))return;
  // Keep only one request for this view. The generic POST deduper keys
  // tickets by path, so it cannot distinguish old from new project views.
  const claim={};
  scope.pending.set(key,claim);
  try {
    if (OPS_TOTAL > OPS_EXPORT_CAP) {
      const ok = await askConfirm(`В истории ${num(OPS_TOTAL)} операций, а в файл `
        + `уйдут последние ${num(OPS_EXPORT_CAP)}. Остальные в выгрузку не попадут. `
        + `Скачать?`);
      if (!ok) return;
    }
    if(!active())return;
    // Download the whole owned history slice, not the rendered list page.
    // Only a current owned project can request bounded latest-target evidence.
    await exportCSV('/api/miniapp/operations/export' + (project ? '?project_id='+encodeURIComponent(project)+'&target_counts=1' : ''),
              {editorScope:scope,editorActive:active});
  } finally {
    if(scope.pending.get(key)===claim)scope.pending.delete(key);
  }
}

function nuSwitch(which) {
  subscriberFeedRevision++;
  const onBots = which==='bots';
  document.getElementById('nuTabBots').classList.toggle('on', onBots);
  document.getElementById('nuTabPlat').classList.toggle('on', !onBots);
  document.getElementById('nuViewBots').style.display = onBots?'':'none';
  document.getElementById('nuViewPlat').style.display = onBots?'none':'';
  if (!onBots) loadPlatformUsers();
}

function watchBotSubscriberProof(read) {
  let check = globalThis.checkBotSubscriberProof;
  if (!check) {
    const screen = document.getElementById('s-botsubs');
    if (!screen) return;
    check = globalThis.checkBotSubscriberProof = scope => {
      const active = check.read;
      if (!active || (active.scope === scope && scope.token && scope.proof && scope.proof === _deviceProof)) return;
      check.read = null;
      if (_botScreenReads.get('s-botsubs') !== active) return;
      _botScreenReads.delete('s-botsubs');
      const host = document.getElementById('bsList');
      subscriberListScopes.delete(host);
      BS_NAME = BS_TAG = '';
      BS_BOT_ID = BS_OFFSET = BS_TOTAL = 0;
      txt('bs-name','Подписчики');
      txt('bs-cnt','');
      txt('bsList',invalidResourceNotice('Сеанс изменился. Откройте список заново.'));
      document.getElementById('bs-more').style.display = 'none';
    };
    const sync = () => { if (check.read) check(_editorAuth()); };
    for (const event of ['focus','pageshow','storage']) window.addEventListener(event,sync);
    document.addEventListener('visibilitychange',sync);
    new MutationObserver(sync).observe(screen,{attributeFilter:['class']});
  }
  check.read = read;
  check(read.scope);
}

// «Показать ещё» на ленте подписчиков: экран уже открыт, поэтому повторно
// push() делать нельзя — иначе в стеке появится второй такой же экран.
async function openSubscriberCard(botId, userId, origin) {
  const host=origin?.closest('#bsList,#newUsersList'), screen=host?.closest('.screen');
  const scope=_editorAuth(), nav=STACK_REV, feed=subscriberFeedRevision;
  const valid=id=>Number.isSafeInteger(id)&&id>0;
  if(!host||!valid(botId)||!valid(userId)||!scope?.token||!scope.proof||scope.proof!==_deviceProof||
     subscriberListScopes.get(host)!==scope) return;
  const attached=()=>origin.isConnected&&host.contains(origin)&&screen?.classList.contains('show')&&
    nav===STACK_REV&&subscriberListScopes.get(host)===scope&&_editorAuth()===scope&&scope.proof===_deviceProof&&
    (host.id==='bsList'?Number(BS_BOT_ID)===botId:feed===subscriberFeedRevision&&document.getElementById('nuTabBots')?.classList.contains('on'));
  if(!attached()) return;
  const key=botId+':'+userId;
  if(subscriberOpen?.key===key&&subscriberOpen.active()) return;
  const ticket={key}, active=()=>subscriberOpen===ticket&&attached();
  ticket.active=active; subscriberOpen=ticket;
  try {
    const r=await api('/api/miniapp/bot_user/contact',{method:'POST',editorScope:scope,editorActive:attached,
      body:JSON.stringify({bot_id:botId,user_id:userId})});
    if(!active()) return;
    if(r?.ok===true&&typeof r.contact_id==='string'&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(r.contact_id))
      openContactDetail(r.contact_id);
    else toast('⚠️ Не удалось подтвердить карточку');
  } catch(e) {
    if(active()) toast('⚠️ '+errRu(e,'Не удалось открыть карточку'));
  } finally {
    if(subscriberOpen===ticket) subscriberOpen=null;
  }
}

async function openNewUsersMore() { NU_OFFSET = NU_ROWS.length; await openNewUsers(true); }

// days — окно периода (с плитки «Итоги»: 7/30). Без него — вся история, как при
// входе из меню. Окно нужно, чтобы число на плитке совпало с тем, что открылось.
async function openNewUsers(keep, days) {
  if (!keep) { NU_ROWS = []; NU_OFFSET = 0; NU_DAYS = Number(days) || 0; push('s-newusers'); }
  if (!keep) nuSwitch('bots');
  if (!keep) {
    // Подзаголовок честно говорит про окно: иначе «за 30 дней» на плитке и
    // «вся история» в списке снова читаются как расхождение.
    const sub = document.getElementById('nuBotsSub');
    if (sub) sub.textContent = NU_DAYS > 0
      ? ('Люди, написавшие вашим ботам за ' + NU_DAYS + ' дней. Обновляется сам.')
      : 'Пользователи, написавшие вашим ботам. Список обновляется сам.';
  }
  const host=document.getElementById('newUsersList'), scope=_editorAuth(), nav=STACK_REV, load=++subscriberFeedLoad;
  if (!keep) { subscriberListScopes.delete(host); txt('newUsersList','<div class="spin-wrap"><div class="spin"></div></div>'); }
  const active=()=>nav===STACK_REV&&load===subscriberFeedLoad&&_editorAuth()===scope&&
    scope?.token&&scope.proof&&scope.proof===_deviceProof&&document.getElementById('s-newusers')?.classList.contains('show');
  if(!active()||(keep&&subscriberListScopes.get(host)!==scope)) {
    if(!keep) txt('newUsersList',invalidResourceNotice('Сеанс изменился. Откройте список заново.'));
    return;
  }
  // Подписчики ботов
  try {
    const d = await api('/api/miniapp/new_users?limit=100&offset='+NU_OFFSET
                        + (NU_DAYS > 0 ? '&days='+NU_DAYS : ''),{editorScope:scope,editorActive:active});
    if(!active()) return;
    const _page = listOf(d,'users');
    NU_ROWS = NU_OFFSET ? NU_ROWS.concat(_page) : _page;
    const us = NU_ROWS;
    const nuTotal = totalOf(d, us);
    if (!us.length) { txt('newUsersList', empty('🆕','Пока нет подписчиков','Появятся, как только кто-то напишет вашим ботам')); }
    else txt('newUsersList', us.map(u=>{
      const nm = u.first_name || (u.username?'@'+u.username:'Пользователь '+u.user_id);
      // Строка — дверь к человеку: карточка контакта (CRM, сделка, история).
      // Раньше подписчик был тупиком — нажать было нечего.
      const tap = u.bot_id ? ` style="cursor:pointer" role="button" tabindex="0" onclick="openSubscriberCard(${Number(u.bot_id)},${Number(u.user_id)},this)"` : '';
      // Один человек — одна строка; если он писал нескольким ботам, показываем
      // «через N ботов» вместо повтора его же в списке.
      const via = (u.bot_count && u.bot_count > 1)
        ? `через ${num(u.bot_count)} ${plural(u.bot_count,'бот','бота','ботов')}`
        : (u.bot_username ? '@'+esc(u.bot_username) : '');
      return `<div class="row"${tap}>
        <div class="row-ico" style="background:var(--bg-green-16)">👤</div>
        <div class="row-body">
          <div class="row-name">${esc(nm)}</div>
          <div class="row-val" style="color:var(--hint)">${via}${via?' · ':''}${u.first_seen?ago(u.first_seen):''}</div>
        </div>
        ${u.bot_id?'<div class="row-right"><span class="chev">›</span></div>':''}
      </div>`;
    }).join('') + moreBtn(us.length, nuTotal, 'openNewUsersMore()'));
    subscriberListScopes.set(host,scope);
  } catch(e) {
    if(!active()) return;
    if(keep) { toast('⚠️ '+errRu(e,'Не удалось догрузить подписчиков')); return; }
    txt('newUsersList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openNewUsers', false, NU_DAYS)}));
  }
  // Проверяем доступ к ленте платформы (только админ) — показываем вкладку, если есть
  try {
    const p = await api('/api/miniapp/platform_users',{editorScope:scope,editorActive:active});
    if(!active()) return;
    _platUsersCache = p;
    document.getElementById('nuTabPlat').style.display='';
  } catch(_) { /* не админ — вкладка скрыта */ }
}

async function loadPlatformUsers() {
  const listEl = document.getElementById('platUsersList');
  if (!listEl) return;
  listEl.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = _platUsersCache || await api('/api/miniapp/platform_users');
    _platUsersCache = null; // одноразовый кэш с openNewUsers
    const st = document.getElementById('platStats');
    if (st) st.innerHTML =
      `<div class="kpi-mini"><div class="kpi-mini-v">${d.total||0}</div><div class="kpi-mini-l">всего</div></div>`+
      `<div class="kpi-mini"><div class="kpi-mini-v" style="color:var(--green)">+${d.today||0}</div><div class="kpi-mini-l">сегодня</div></div>`;
    const us = d.users||[];
    if (!us.length) { listEl.innerHTML = empty('👑','Пока нет пользователей','Новые клиенты @MEXAHI3MBOT появятся здесь'); return; }
    listEl.innerHTML = us.map(u=>{
      const nm = u.first_name || (u.username?'@'+u.username:'Пользователь '+u.user_id);
      const plan = (u.plan||'free');
      const planColor = plan==='free' ? 'var(--hint)' : 'var(--green)';
      return `<div class="row">
        <div class="row-ico" style="background:var(--bg-purple-16)">👤</div>
        <div class="row-body">
          <div class="row-name">${esc(nm)} ${u.username?`<span style="color:var(--hint);font-weight:400">@${esc(u.username)}</span>`:''}</div>
          <div class="row-val" style="color:var(--hint)">ID ${u.user_id} · ${u.joined_at?ago(u.joined_at):''}</div>
        </div>
        <div class="row-right" style="color:${planColor};font-weight:600;text-transform:uppercase;font-size:var(--fs-xs)">${esc(plan)}</div>
      </div>`;
    }).join('');
  } catch(e) {
    listEl.innerHTML = empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('loadPlatformUsers')});
  }
}

// ── Диагностика ─────────────────────────────────────────────────
// Экран печатал стену чисел и галочек, и ни одна строка никуда не вела:
// «Ошибок за 24ч: 7» — а каких, смотреть негде; «Всего / активны 28 / 3» — а
// что с остальными; «CF relay выкл» — английским по-русски. Теперь каждая
// строка, которая называет проблему, ведёт туда, где её чинят, а итог сказан
// одной фразой сверху: пойдут операции или нет.
async function runDiag() {
  const btn=document.getElementById('diagBtn'); btn.disabled=true; btn.textContent='Проверяю…';
  txt('diagResult','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/diag');
    const yn = v => v ? '<span style="color:var(--green)">✓ есть</span>' : '<span style="color:var(--red)">✗ нет</span>';
    const env=d.env||{}, acc=d.accounts||{}, q=d.queue||{}, lt=d.live_test||{};
    // Строка-ссылка: то же, что обычная строка списка, но с шевроном и
    // переходом. Без этого диагностика называла проблему и бросала на ней.
    const go = (name, val, fn, sub) => `<div class="li tap" onclick="${fn}" role="button" tabindex="0">
        <div class="li-body"><div class="li-name">${name}</div>${sub?`<div class="li-sub wrap">${sub}</div>`:''}</div>
        <div class="li-right">${val}</div><span class="chev">›</span></div>`;
    const plain = (name, val, sub) => `<div class="li">
        <div class="li-body"><div class="li-name">${name}</div>${sub?`<div class="li-sub wrap">${sub}</div>`:''}</div>
        <div class="li-right">${val}</div></div>`;

    const checked = lt.outcome === 'confirmed' && lt.ok === true;
    const deferred = lt.outcome === 'deferred';
    const summary = checked ? 'Подключение проверено' : deferred ? 'Проверка подключения отложена' : 'Подключение не подтверждено';
    let html = `<div class="card" style="margin-bottom:10px;background:${checked?'var(--bg-green-16)':'var(--bg-2)'}">
      <div style="font-size:var(--fs-lg);font-weight:600">${summary}</div>
      <div style="font-size:var(--fs-md);color:var(--hint);margin-top:4px">${checked
        ? 'Ответил один аккаунт. Ограничения Telegram и готовность операций не проверялись.'
        : deferred ? 'Эта проверка не открывала соединение. Можно проверить ещё раз позже.'
          : 'Результат проверки одного аккаунта не определяет готовность всего флота.'}</div>
    </div>`;

    html += `<div class="sec">Доступы и связь</div><div class="lst">
      ${plain('Ключи Telegram', yn(env.api_configured),
              env.api_configured?'':'Без них продукт не может подключиться к Telegram — настраивается на сервере, не из приложения.')}
      ${plain('Обходной канал связи', env.cf_relay?'включён':'выключен',
              'Запасной путь к Telegram, когда прямой закрыт. Выключенный — не поломка.')}
      ${plain('Общий прокси', env.tg_proxy?'включён':'выключен',
              'Используется, когда у аккаунта нет своего.')}
    </div>`;

    html += `<div class="sec">Аккаунты</div><div class="lst">
      ${go('Всего аккаунтов', num(acc.total||0), "goTab('accounts')",
           `Из них активных ${num(acc.active||0)}`)}
      ${go('С сохранённой сессией', `<span style="color:${(acc.with_session||0)?'var(--green)':'var(--red)'}">${num(acc.with_session||0)}</span>`,
           "goTab('accounts')",
           (acc.with_session||0) ? '' : 'Без сессии аккаунт в операциях не участвует.')}
      ${go('Со своим прокси', num(acc.with_proxy||0), 'openProxies()',
           `Без отдельного прокси аккаунта: ${num(Math.max(0,(acc.total||0)-(acc.with_proxy||0)))}.`)}
    </div>`;

    html += `<div class="sec">Очередь операций</div><div class="lst">
      ${go('Ждут очереди', num(q.pending||0), "opsGo('pending')")}
      ${go('Выполняются сейчас', num(q.running||0), "opsGo('running')")}
      ${go('Прошли за сутки', `<span style="${kpiTone(q.done_24h,'green')}">${num(q.done_24h||0)}</span>`, "opsGo('done')")}
      ${go('Недоведены за сутки', `<span style="${kpiTone(q.partial_24h,'red')}">${num(q.partial_24h||0)}</span>`, "opsGo('partial')",
           (q.partial_24h||0) ? 'Оборвались на половине — часть целей не обработана.' : '')}
      ${go('Упали за сутки', `<span style="${kpiTone(q.failed_24h,'red')}">${num(q.failed_24h||0)}</span>`, "opsGo('failed')",
           (q.failed_24h||0) ? 'Откройте, чтобы увидеть, какие именно и почему.' : '')}
    </div>`;

    html += `<div class="sec">Живая проверка подключения</div><div class="lst" data-diag-connection>
      <div class="li"><div class="row-ico" style="background:${checked?'var(--bg-green-16)':'var(--bg-2)'}">${checked?'✅':'ℹ️'}</div>
        <div class="li-body"><div class="li-name">${summary}</div>
        <div class="li-sub wrap">${lt.account?((deferred?'Выбран аккаунт ':'Аккаунт: ')+esc(lt.account)):''}${(checked||lt.outcome==='unconfirmed')&&lt.status&&lt.status!=='unknown'?(' · '+esc(accRu(lt.status))):''}${checked&&lt.latency_ms!=null?(' · проверка за '+num(lt.latency_ms)+' мс'):''}${checked&&lt.via_proxy!=null?(lt.via_proxy?' · настроен прокси аккаунта':' · без отдельного прокси аккаунта'):''}</div>
        ${lt.reason?`<div class="li-sub wrap">${esc(lt.reason)}</div>`:''}
        </div></div>
    </div>`;
    if (!checked && !deferred) {
      html += `<div style="display:flex;gap:8px;margin-top:8px">
        <button class="btn btn-p" style="flex:1" onclick="goTab('accounts')">К аккаунтам</button>
        <button class="btn btn-s" style="flex:1" onclick="openProxies()">К прокси</button>
      </div>`;
    }
    txt('diagResult', html);
  } catch(e) {
    txt('diagResult', errHtml(errRu(e), 'runDiag()'));
  } finally { btn.disabled=false; btn.textContent='▶️ Запустить диагностику'; }
}

// ── Мотор роста (единый хаб) ────────────────────────────────────
function growthHubSetDays(n) {
  GROWTH_DAYS = n;
  saveFormPrefs('growthhub', {days: n});
  growthHubLoad();
}

// ── Агент роста: продвижение в нише + ИИ-комментинг ─────────────
function _gv(id) { const e=document.getElementById(id); return e ? e.value : ''; }

function growthSegVal(id) {
  const on = document.querySelector('#'+id+' .seg-opt.on');
  return on ? on.dataset.v : '';
}

function growthSeg(el) {
  el.parentElement.querySelectorAll('.seg-opt').forEach(x=>x.classList.toggle('on', x===el));
  growthUpdateSummary(); aicUpdateSummary();
}

function growthTab(t) {
  _growthTab = t;
  document.querySelectorAll('#growthTabs .seg-opt').forEach(x=>x.classList.toggle('on', x.dataset.v===t));
  const show = {promo:'growthPanePromo', comment:'growthPaneComment', history:'growthPaneHistory'};
  Object.entries(show).forEach(([k,id])=>{ const e=document.getElementById(id); if(e) e.style.display = k===t ? '' : 'none'; });
  if (t==='history') { loadGrowthHistory(); loadAicFootprint(); }
}

function _growthSave() {
  try {
    const st = {f:{}, s:{}, c:{}};
    GROWTH_FIELDS.forEach(id=>{ st.f[id]=_gv(id); });
    GROWTH_SEGS.forEach(id=>{ st.s[id]=growthSegVal(id); });
    GROWTH_CHECKS.forEach(id=>{ const e=document.getElementById(id); if(e) st.c[id]=e.checked; });
    localStorage.setItem(GROWTH_FORM_KEY, JSON.stringify(st));
  } catch(e) { /* приватный режим — просто не помним */ }
}

function _growthRestore() {
  let st = null;
  try { st = JSON.parse(localStorage.getItem(GROWTH_FORM_KEY)||'null'); } catch(e) { st = null; }
  if (!st) return;
  Object.entries(st.f||{}).forEach(([id,v])=>{ const e=document.getElementById(id); if(e && v!=null && v!=='') e.value=v; });
  Object.entries(st.s||{}).forEach(([id,v])=>{
    document.querySelectorAll('#'+id+' .seg-opt').forEach(x=>x.classList.toggle('on', x.dataset.v===String(v)));
  });
  Object.entries(st.c||{}).forEach(([id,v])=>{ const e=document.getElementById(id); if(e) e.checked=!!v; });
}

function _growthEta(groups, pace) {
  const p = GROWTH_PACE_MIN[pace] || GROWTH_PACE_MIN.standard;
  const lo = groups*p.jp[0] + Math.max(0,groups-1)*p.bw[0];
  const hi = groups*p.jp[1] + Math.max(0,groups-1)*p.bw[1];
  const f = m => m>=90 ? (Math.round(m/6)/10).toString().replace('.',',')+' ч' : m+' мин';
  return f(lo)+' – '+f(hi);
}

function _aicList() {
  return _gv('aicChannels').split(/[\s,]+/).map(x=>x.trim()
    .replace(/^https?:\/\/(www\.)?t(elegram)?\.me\//i,'').replace(/^@/,'').replace(/\/.*$/,''))
    .filter(Boolean).filter((x,i,a)=>a.indexOf(x)===i);
}

function growthUpdateSummary() {
  const len = _gv('growthPromo').length;
  const l = document.getElementById('growthPromoLen'); if (l) l.textContent = num(len);
  const groups = parseInt(growthSegVal('growthGroupsSeg'))||5;
  const pace = growthSegVal('growthPaceSeg')||'standard';
  const p = GROWTH_PACE_MIN[pace];
  const ph = document.getElementById('growthPaceHint');
  if (ph) ph.textContent = `Пауза после вступления ${p.jp[0]}–${p.jp[1]} мин, между группами ${p.bw[0]}–${p.bw[1]} мин.`
    + (pace==='careful' ? ' Для новых и недавно прогретых аккаунтов.' : '');
  const acc = Math.max(1, Math.min(10, parseInt(_gv('growthAccCount'))||3));
  const niche = _gv('growthNiche').trim(), geo = _gv('growthGeo').trim();
  const box = document.getElementById('growthSummary');
  if (box) box.innerHTML = niche
    ? `Найдём до <b>${groups}</b> ${plural(groups,'группы','групп','групп')} по теме «${esc(niche)}»${geo?` в регионе «${esc(geo)}»`:''}, `
      + `вступим и опубликуем текст с ${num(acc)} ${plural(acc,'аккаунта','аккаунтов','аккаунтов')}. `
      + `Займёт примерно <b>${_growthEta(groups,pace)}</b>. Группы, где вы уже публиковались, пропускаются.`
    : 'Укажите нишу — здесь появится, что именно сделает агент.';
  _growthSave();
}

function aicUpdateSummary() {
  const list = _aicList();
  const n = parseInt(growthSegVal('aicPostsSeg'))||1;
  const acc = Math.max(1, Math.min(10, parseInt(_gv('aicAccCount'))||3));
  const box = document.getElementById('aicSummary');
  if (box) box.innerHTML = list.length
    ? `${num(list.length)} ${plural(list.length,'канал','канала','каналов')} × до ${n} ${plural(n,'комментария','комментариев','комментариев')}, `
      + `с ${num(acc)} ${plural(acc,'аккаунта','аккаунтов','аккаунтов')} по очереди. Пауза между каналами 20–45 сек.`
    : 'Добавьте каналы — здесь появится, что именно будет сделано.';
  _growthSave();
}

async function openGrowth() {
  push('s-growth');
  ['growthErr','aicErr'].forEach(id=>{ const e=document.getElementById(id); if(e) e.textContent=''; });
  _growthRestore();
  growthUpdateSummary(); aicUpdateSummary();
  growthTab(_growthTab);
}

async function loadGrowthHistory() {
  txt('growthHistory','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    // Фильтр по типу считает сервер: раньше брали общую страницу очереди и
    // отбирали свои операции здесь — стоило другим вытеснить последнюю, и
    // экран писал «истории нет», хотя она была. Комментинг запускается с
    // этого же экрана, поэтому и в истории он свой.
    const d = await api('/api/miniapp/operations?op_type=niche_growth_post,ai_comment&limit=20&offset=0');
    const ops = d.operations||[];
    txt('growthHistory', ops.length ? ops.map(o=>{
      const isC = o.op_type==='ai_comment';
      return `
      <div class="row tap" onclick="openOpDetail(${Number(o.id)})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-green-16)">${isC?'💬':'🌿'}</div>
        <div class="row-body">
          <div class="row-name">${esc(o.label||(isC?'ИИ-комментинг':'Продвижение'))}</div>
          <div class="row-val"><span class="badge ${stb(o.status)[0]}">${stb(o.status)[1]}</span> · ${num(o.done_items||0)}/${num(o.total_items||0)}</div>
        </div><span class="chev">›</span>
      </div>`;}).join('') : empty('🌿','Запусков ещё не было','Продвижение и комментинг появятся здесь'));
  } catch(e) {
    txt('growthHistory', errHtml(errRu(e), 'loadGrowthHistory()'));
  }
}

async function loadAicFootprint(more) {
  const box = document.getElementById('aicFootprint');
  if (!box) return;
  if (!more) txt('aicFootprint','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const off = more ? AIC_FP.length : 0;
    const d = await api('/api/miniapp/ai_comments/footprint?limit=20&offset=' + off);
    const page = listOf(d,'channels');
    AIC_FP = off ? AIC_FP.concat(page) : page;
    AIC_FP_TOTAL = totalOf(d, AIC_FP);
    if (!AIC_FP.length) {
      txt('aicFootprintNote','');
      txt('aicFootprint', empty('💬','Следов ещё нет','Запустите комментинг — здесь появятся каналы, где он отметился'));
      txt('aicFootprintMore','');
      return;
    }
    txt('aicFootprintNote', 'Всего комментариев: ' + num(d.posts_total || 0)
      + ' в ' + num(AIC_FP_TOTAL) + ' ' + plural(AIC_FP_TOTAL,'канале','каналах','каналах') + '.');
    txt('aicFootprint', AIC_FP.map(c => {
      const name = c.username ? '@' + c.username : (c.title || 'Канал ' + c.channel_id);
      const open = c.username
        ? `<button type="button" class="btn btn-s" onclick="openTgUser('${escJs(c.username)}')" aria-label="Открыть ${esc(name)} в Telegram">↗</button>`
        : '';
      const op = c.last_op_id
        ? `<button type="button" class="btn btn-s" onclick="openOpDetail(${Number(c.last_op_id)})" aria-label="Открыть последнюю операцию">›</button>`
        : '';
      return `<div class="row">
        <div class="row-ico" style="background:var(--bg-green-16)">💬</div>
        <div class="row-body">
          <div class="row-name">${esc(name)}</div>
          <div class="row-val">${num(c.comments)} ${plural(c.comments,'комментарий','комментария','комментариев')} · последний ${ago(c.last_at)}</div>
        </div>
        <div class="row-right">${open}${op}</div>
      </div>`;
    }).join(''));
    txt('aicFootprintMore', moreBtn(AIC_FP.length, AIC_FP_TOTAL, 'loadAicFootprint(true)'));
  } catch (e) {
    txt('aicFootprintNote','');
    txt('aicFootprint', errHtml(errRu(e, 'Не удалось показать след комментинга'),
                                retryCall('loadAicFootprint')));
    txt('aicFootprintMore','');
  }
}

async function submitGrowth(dryRun) {
  const errEl=document.getElementById('growthErr'); errEl.textContent='';
  const niche=_gv('growthNiche').trim();
  const geo=_gv('growthGeo').trim();
  const promo_text=_gv('growthPromo').trim();
  const acc_count=Math.max(1, Math.min(10, parseInt(_gv('growthAccCount'))||3));
  const max_groups=parseInt(growthSegVal('growthGroupsSeg'))||5;
  const pace=growthSegVal('growthPaceSeg')||'standard';
  const minM=parseInt(_gv('growthMinMembers')); const maxM=parseInt(_gv('growthMaxMembers'));
  if(!niche){ errEl.textContent='Укажите нишу'; return; }
  if(!dryRun && !promo_text){ errEl.textContent='Укажите рекламный текст'; return; }
  if(maxM>0 && minM>maxM){ errEl.textContent='«Участников от» больше, чем «до»'; return; }
  const body = {niche, geo, promo_text, acc_count, max_groups, pace, dry_run: !!dryRun,
    min_members: isNaN(minM)?50:minM, max_members: isNaN(maxM)?0:maxM,
    keywords: _gv('growthKeywords'), exclude_words: _gv('growthExclude')};
  // Пост в чужие группы видят посторонние, и он ложится в риск бана аккаунта:
  // масштаб и длительность называем до запуска.
  if (!dryRun && !await askConfirm(
      `Опубликовать текст в ${num(max_groups)} ${plural(max_groups,'группе','группах','группах')} `
      + `с ${num(acc_count)} ${plural(acc_count,'аккаунта','аккаунтов','аккаунтов')}?\n\n`
      + `Займёт примерно ${_growthEta(max_groups,pace)}. Посты увидят участники групп, а аккаунты берут на себя риск бана.`)) return;
  const btn=document.getElementById(dryRun?'growthPreviewBtn':'growthBtn'); const label=btn.textContent;
  btn.disabled=true; btn.textContent=dryRun?'Ищу группы…':'Запускаю…';
  try {
    const r=await api('/api/miniapp/growth',{method:'POST',body:JSON.stringify(body)});
    // Оценку после запуска берём С СЕРВЕРА (eta_min/eta_max): она посчитана по
    // тем же паузам, которыми операция реально живёт, и это последнее число,
    // которое владелец видит перед тем, как закрыть экран.
    const eta = (r.eta_max ? ' · займёт ~' + num(r.eta_min||0) + '–' + num(r.eta_max) + ' мин' : '');
    toast(dryRun ? `🔍 Ищу группы (#${r.op_id}) — список будет в истории` : `🌿 Продвижение запущено (#${r.op_id})${eta}`);
    growthTab('history');
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent=label; }
}

async function submitAiComment() {
  const errEl=document.getElementById('aicErr'); errEl.textContent='';
  const niche=_gv('aicNiche').trim();
  const tone=_gv('aicTone');
  const acc_count=Math.max(1, Math.min(10, parseInt(_gv('aicAccCount'))||3));
  const list=_aicList();
  if(!list.length){ errEl.textContent='Укажите хотя бы один канал'; return; }
  if(list.length>50){ errEl.textContent='Не больше 50 каналов за запуск'; return; }
  const posts=parseInt(growthSegVal('aicPostsSeg'))||1;
  // Комментарии пишут ЖИВЫЕ аккаунты в чужих каналах: это видно посторонним и
  // ложится в риск бана, поэтому масштаб называем до запуска.
  if (!await askConfirm(
      `Комментировать в ${num(list.length)} ${plural(list.length,'канале','каналах','каналах')} `
      + `(до ${posts} под каждым) с ${num(acc_count)} ${plural(acc_count,'аккаунта','аккаунтов','аккаунтов')}?\n\n`
      + 'Комментарии увидят посторонние, а аккаунты берут на себя риск бана.')) return;
  const btn=document.getElementById('aicBtn'); btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const r=await api('/api/miniapp/ai_comment',{method:'POST',body:JSON.stringify({
      channels:list, niche, tone, acc_count, posts_per_channel: posts,
      post_pick: growthSegVal('aicPickSeg')||'random', length: growthSegVal('aicLenSeg')||'short',
      max_post_age_hours: parseInt(_gv('aicMaxAge'))||0, extra_instruction: _gv('aicExtra').trim(),
      join_discussion: !!(document.getElementById('aicJoin')||{}).checked,
      skip_commented: !!(document.getElementById('aicSkipDone')||{}).checked})});
    toast(`💬 ИИ-комментинг запущен: ${r.channels||list.length} каналов (#${r.op_id})`);
    growthTab('history');
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='💬 Запустить ИИ-комментинг'; }
}

// ── A/B результаты рассылки ─────────────────────────────────────
async function openAbResults() {
  push('s-abresults');
  txt('abResults','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/ab/results');
    if (!d.batch || !(d.variants||[]).length) {
      txt('abResults', empty('🧪','Тестов ещё не было',
        'A/B включается при запуске рассылки: половина получит одну копию, половина другую, и здесь будет видно, какая сработала',
        {label:'📨 К рассылкам', fn:"goTab('broadcasts')"}));
      return;
    }
    const maxRate = Math.max(1, ...d.variants.map(v=>v.rate||0));
    let h = '';
    if (d.winner) h += `<div class="row" style="background:var(--bg-green-16);border-radius:10px;margin-bottom:8px"><div class="row-ico">🏆</div><div class="row-body"><div class="row-name">Победитель: ${esc(d.winner)}</div><div class="row-val">Отрыв статистически значим</div></div></div>`;
    else if (d.leader) h += `<div class="row" style="background:var(--bg2);border-radius:10px;margin-bottom:8px"><div class="row-ico">📈</div><div class="row-body"><div class="row-name">Лидер: ${esc(d.leader)}</div><div class="row-val">Выборки пока мало для уверенного вывода</div></div></div>`;
    // Доставка варианта — это отправки, а не только проценты: строка ведёт в
    // карточку операции (цели, ошибки, повтор неудавшихся). Отправок на
    // вариант может быть несколько — тогда открываем первую и говорим,
    // сколько их всего, вместо молчаливого выбора.
    h += d.variants.map(v=>{
      const w = Math.round((v.rate/maxRate)*100);
      const ops = Array.isArray(v.ops) ? v.ops : [];
      const door = ops.length
        ? ` onclick="abOpenVariant(${ops[0]},${ops.length})" role="button" tabindex="0" style="padding:8px 0;cursor:pointer"`
        : ' style="padding:8px 0"';
      return `<div${door}>
        <div style="display:flex;justify-content:space-between;font-size:var(--fs-md);margin-bottom:4px"><b>${esc(v.label)}${ops.length?' <span style="color:var(--hint);font-weight:400">›</span>':''}</b><span>${pctRu(v.rate)}% · ${num(v.delivered)}/${num(v.sent)}</span></div>
        <div style="height:8px;background:var(--bg2);border-radius:6px;overflow:hidden"><div style="height:100%;width:${w}%;background:var(--accent)"></div></div>
      </div>`;
    }).join('');
    // Follow-up по победителю: дослать выигравший текст тем, кто получил
    // проигравший вариант. Доступно, когда есть победитель или хотя бы лидер.
    const champ = d.winner || d.leader;
    if (champ) {
      h += `<div style="margin-top:12px;padding:10px;background:var(--bg2);border-radius:10px">
        <div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.5;margin-bottom:8px">Дослать текст «<b>${esc(champ)}</b>» получателям проигравших вариантов (они получили худшую копию). Победителей не трогаем.</div>
        <label class="chk-row" style="font-size:var(--fs-sm);color:var(--hint);cursor:pointer;display:block;margin-bottom:8px"><input type="checkbox" id="abFollowupStrict" ${d.winner?'':'checked'} style="vertical-align:middle"> Только при статзначимом победителе</label>
        <button class="btn btn-p" id="abFollowupBtn" onclick="runAbFollowup(${d.batch})" style="width:100%">📨 Дослать победителем${d.winner?'':' (по лидеру)'}</button>
        <div id="abFollowupMsg" style="font-size:var(--fs-sm);margin-top:8px"></div>
      </div>`;
    }
    txt('abResults', h);
  } catch(e) {
    // Соседний тред перевёл текст ошибки на русский (errRu), здесь добавилась
    // кнопка «Повторить» — нужно и то и другое.
    txt('abResults', errHtml(errRu(e, 'Не удалось загрузить'), 'openAbResults()'));
  }
}

function abOpenVariant(opId, count){
  if (count > 1) toast(`Отправок у варианта: ${count}. Открываю первую.`);
  openOpDetail(opId);
}

async function runAbFollowup(batch){
  const btn=document.getElementById('abFollowupBtn');
  const msg=document.getElementById('abFollowupMsg');
  if(btn){ btn.disabled=true; btn.textContent='⏳ Запускаю…'; }
  if(msg) msg.textContent='';
  try{
    // Строгость — ОСОЗНАННЫЙ выбор владельца, а не умолчание сервера. Дослать
    // «победителя» на двадцати отправках значит разослать живым людям текст,
    // выигравший случайно: follow-up идёт тем же bulk_dm_adhoc, то есть это
    // массовая ЛС. Без этой галочки ручка всегда работала по лидеру, хотя
    // умеет требовать статзначимость (require_confident).
    const strict = !!document.getElementById('abFollowupStrict')?.checked;
    const r=await api('/api/miniapp/ab/followup',{method:'POST',
      body:JSON.stringify({batch, require_confident: strict})});
    if(r&&r.ok){
      tg.HapticFeedback?.notificationOccurred?.('success');
      if(msg){ msg.style.color='var(--green)';
        msg.innerHTML=`✅ Запущено: <b>${num(r.targets)}</b> получателей · ${num((r.op_ids||[]).length)} операц. · победитель «${esc(r.winner)}»`; }
      if(btn){ btn.textContent='✅ Отправлено'; }
    } else {
      if(msg){ msg.style.color='var(--red)'; msg.textContent='⚠️ Не удалось запустить'; }
      if(btn){ btn.disabled=false; btn.textContent='📨 Дослать победителем'; }
    }
  }catch(e){
    tg.HapticFeedback?.notificationOccurred?.('error');
    if(msg){ msg.style.color='var(--red)'; msg.textContent='⚠️ '+errRu(e,'Ошибка'); }
    if(btn){ btn.disabled=false; btn.textContent='📨 Дослать победителем'; }
  }
}

// ── SEO объекта: анализ находимости (чистые эвристики, без сети) ───
// Выбранный объект владельца ({entity_type, entity_id, label}) живёт на
// window, а не объявлением верхнего уровня: исполняемый при загрузке код в
// модуле экранов запрещён (tests/test_miniapp_app_modules_load_order), и
// такая строка попадает в страницу первого открытия.
function _seoEnt(v) {
  if (v !== undefined) window._SEO_ENT = v;
  return window._SEO_ENT || null;
}

// Разметка выбора объекта и история живут здесь, а не в index.html: страница
// первого открытия только уменьшается, а этот экран открывают по кнопке.
function _seoMount() {
  const box = document.querySelector('#s-seoobj .sub-sb');
  if (!box || document.getElementById('seoEntBox')) return;
  const d = document.createElement('div');
  d.id = 'seoEntBox';
  d.style.cssText = 'padding:4px 0';
  d.innerHTML = '<div class="sec">Объект</div><div id="seoEntRow"></div>'
    + '<div id="seoEntList" style="display:none"></div>';
  const form = box.querySelector('div[style*="flex-direction:column"]');
  if (form) box.insertBefore(d, form); else box.appendChild(d);
  const h = document.createElement('div');
  h.id = 'seoHistory';
  h.style.cssText = 'padding:0 16px 8px';
  box.appendChild(h);
}

function _seoEntHtml() {
  if (!_seoEnt()) return '<div class="row tap" onclick="seoEntPick()">'
    + '<div class="row-ico" style="background:var(--bg-blue-16)">🎯</div>'
    + '<div class="row-body"><div class="row-name">Выбрать бота или канал</div>'
    + '<div class="row-sub">Тогда проверка попадёт в историю объекта</div></div></div>';
  return '<div class="row tap" onclick="seoEntPick()">'
    + '<div class="row-ico" style="background:var(--bg-green-16)">🎯</div>'
    + '<div class="row-body"><div class="row-name">' + esc(_seoEnt().label) + '</div>'
    + '<div class="row-sub">' + (_seoEnt().entity_type === 'bot' ? 'Бот' : 'Канал')
    + ' · проверки сохраняются</div></div>'
    + '<div class="row-right" style="color:var(--hint)">сменить</div></div>';
}

function openSeoObj() {
  push('s-seoobj');
  txt('seoResult','');
  _seoMount();
  const row = document.getElementById('seoEntRow');
  if (row) row.innerHTML = _seoEntHtml();
  loadSeoHistory();
}

async function seoEntPick() {
  _seoMount();
  const box = document.getElementById('seoEntList');
  if (!box) return;
  if (box.style.display === 'block') { box.style.display = 'none'; return; }
  box.style.display = 'block';
  box.innerHTML = _spinnerHtml;
  try {
    const [bd, cd] = await Promise.all([
      api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT).catch(() => ({})),
      api('/api/miniapp/channels').catch(() => ({})),
    ]);
    const bots = bd.bots || [], chs = cd.channels || [];
    let h = '';
    if (bots.length) h += '<div class="sec">Боты</div>' + bots.map(b =>
      '<div class="row tap" onclick="seoEntSet(\'bot\',' + Number(b.bot_id) + ','
      + JSON.stringify('@' + (b.username || b.first_name || b.bot_id)) + ')">'
      + '<div class="row-ico" style="background:var(--bg-blue-16)">🤖</div>'
      + '<div class="row-body"><div class="row-name">@'
      + esc(b.username || b.first_name || b.bot_id) + '</div></div></div>').join('');
    if (chs.length) h += '<div class="sec">Каналы</div>' + chs.map(c =>
      '<div class="row tap" onclick="seoEntSet(\'channel\',' + Number(c.id) + ','
      + JSON.stringify(c.username ? '@' + c.username : (c.title || String(c.id))) + ')">'
      + '<div class="row-ico" style="background:var(--bg-blue-16)">📢</div>'
      + '<div class="row-body"><div class="row-name">'
      + esc(c.username ? '@' + c.username : (c.title || c.id)) + '</div></div></div>').join('');
    box.innerHTML = h || empty('🎯','Нет ботов и каналов',
      'Проверить можно и так — просто впишите поля руками');
  } catch(e) {
    box.innerHTML = errHtml(errRu(e,'Не удалось загрузить объекты'), 'seoEntPick()');
  }
}

function seoEntSet(kind, entId, label) {
  _seoEnt({entity_type: kind, entity_id: Number(entId), label: String(label || '')});
  const list = document.getElementById('seoEntList');
  if (list) { list.style.display = 'none'; list.innerHTML = ''; }
  const row = document.getElementById('seoEntRow');
  if (row) row.innerHTML = _seoEntHtml();
  const u = document.getElementById('seoUser');
  if (u && !u.value && _seoEnt().label.charAt(0) === '@') u.value = _seoEnt().label;
  loadSeoHistory();
}

function _seoTrend(cur, prev) {
  if (prev == null) return '';
  if (cur > prev) return ' <span style="color:var(--green)">↗ +' + (cur - prev) + '</span>';
  if (cur < prev) return ' <span style="color:var(--red)">↘ ' + (cur - prev) + '</span>';
  return ' <span style="color:var(--hint)">→ без перемен</span>';
}

async function loadSeoHistory() {
  const box = document.getElementById('seoHistory');
  if (!box) return;
  if (!_seoEnt()) { box.innerHTML = ''; return; }
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/seo/history?entity_type=' + encodeURIComponent(_seoEnt().entity_type)
      + '&entity_id=' + encodeURIComponent(_seoEnt().entity_id));
    const hist = d.history || [];
    if (!hist.length) {
      box.innerHTML = '<div class="sec">История проверок</div>'
        + '<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">'
        + 'Проверок ещё не было. Запустите разбор — он сохранится здесь и в боте.</div>';
      return;
    }
    box.innerHTML = '<div class="sec">История проверок</div>' + hist.map((r, i) => {
      const prev = i + 1 < hist.length ? hist[i + 1].score : null;
      const col = r.score >= 70 ? 'var(--green)' : r.score >= 40 ? 'var(--accent)' : 'var(--red)';
      return '<div class="row"><div class="row-ico" style="background:var(--bg2);color:' + col
        + ';font-weight:700">' + Number(r.score) + '</div>'
        + '<div class="row-body"><div class="row-name">' + esc(dt(r.checked_at))
        + _seoTrend(Number(r.score), prev) + '</div>'
        + (r.tips && r.tips.length
          ? '<div class="row-sub" style="white-space:normal">' + esc(r.tips[0]) + '</div>' : '')
        + '</div></div>';
    }).join('');
  } catch(e) {
    box.innerHTML = errHtml(errRu(e,'Не удалось загрузить историю'), 'loadSeoHistory()');
  }
}

async function runSeoAnalyze() {
  const gv = id => (document.getElementById(id)?.value||'').trim();
  const kw = gv('seoKw').split(',').map(s=>s.trim()).filter(Boolean);
  txt('seoResult','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const payload = {
      title: gv('seoTitle'), username: gv('seoUser'),
      description: gv('seoDesc'), keywords: kw
    };
    if (_seoEnt()) { payload.entity_type = _seoEnt().entity_type; payload.entity_id = _seoEnt().entity_id; }
    const d = await api('/api/miniapp/seo/analyze', {method:'POST', body:JSON.stringify(payload)});
    const gc = d.grade==='green'?'var(--green)':d.grade==='amber'?'var(--accent)':'var(--red)';
    const gl = d.grade==='green'?'Отлично':d.grade==='amber'?'Средне':'Слабо';
    let h = `<div style="display:flex;align-items:center;gap:12px;padding:10px 0">
      <div style="width:56px;height:56px;border-radius:50%;border:3px solid ${gc};display:flex;align-items:center;justify-content:center;font-size:20px;font-weight:700;color:${gc}">${d.score}</div>
      <div><div style="font-weight:600;color:${gc}">${gl}</div><div style="font-size:var(--fs-sm);color:var(--hint)">Находимость в поиске Telegram</div></div>
    </div>`;
    const issues = d.issues||[];
    if (issues.length) h += `<div class="sec">Что мешает</div>` + issues.map(i=>`
      <div class="row"><div class="row-ico" style="background:var(--bg-red-16)">⚠️</div><div class="row-body"><div class="row-name" style="font-size:var(--fs-md)">${esc(i)}</div></div></div>`).join('');
    const tips = d.tips||[];
    if (tips.length) h += `<div class="sec" style="margin-top:8px">Рекомендации</div>` + tips.map(t=>`
      <div class="row"><div class="row-ico" style="background:var(--bg-green-16)">💡</div><div class="row-body"><div class="row-name" style="font-size:var(--fs-md);white-space:normal">${esc(t)}</div></div></div>`).join('');
    const kh = d.keyword_hit||{};
    const kk = Object.keys(kh);
    if (kk.length) h += `<div class="sec" style="margin-top:8px">Целевые ключи</div>` + kk.map(k=>`
      <div class="row"><div class="row-ico" style="background:${kh[k]?'var(--bg-green-16)':'var(--bg-red-16)'}">${kh[k]?'✅':'❌'}</div><div class="row-body"><div class="row-name" style="font-size:var(--fs-md)">${esc(k)}</div></div></div>`).join('');
    if (_seoEnt()) h += '<div style="font-size:var(--fs-sm);padding:6px 0;color:'
      + (d.saved ? 'var(--hint)">✅ Проверка записана в историю ' + esc(_seoEnt().label)
                 : 'var(--red)">⚠️ В историю записать не удалось') + '</div>';
    txt('seoResult', h);
    if (_seoEnt()) loadSeoHistory();
  } catch(e) {
    txt('seoResult', empty('⚠️','Ошибка',errRu(e)||'Не удалось проанализировать', {label:'↺ Повторить',fn:retryCall('runSeoAnalyze')}));
  }
}

// Тумблер авто-переоптимизации ботов при падении позиции (opt-in)
async function toggleReopt(el) {
  try {
    await api('/api/miniapp/ranking/reopt_setting', {method:'POST', body:JSON.stringify({enabled:el.checked})});
    toast(el.checked ? '✅ Авто-переоптимизация включена' : 'Авто-переоптимизация выключена');
  } catch(e) {
    el.checked = !el.checked;
    toast('⚠️ '+errRu(e,'Ошибка'));
  }
}

// Применить SEO-предложение к каналу в один клик (замыкает петлю анализ→применение)
async function applySeo(chanId, btn) {
  if (!await askConfirm('Применить SEO-описание к каналу? Название и username не изменятся.')) return;
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await api('/api/miniapp/seo/apply', {method:'POST', body:JSON.stringify({chan_id:chanId,fields:['about']})});
    const parts = Object.keys(r.applied||{});
    if (r.partial) {
      const errs = Object.entries(r.errors||{}).map(([k,v])=>`${k}: ${v}`).join('; ');
      toast('⚠️ Частично применено ('+parts.join(', ')+'). Ошибки: '+errs);
    } else {
      toast('✅ SEO применено: '+(parts.join(', ')||'без изменений'));
    }
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Применить'; }
  }
}

// Массовое применение SEO по всей сетке (в очередь — результат в боте/операциях)
async function applySeoAll() {
  // «Всех каналов» без числа читается как «всей сетки»: предложений может быть
  // три из двухсот каналов. И ноль предложений — это не повод подтверждать
  // операцию, которая ничего не сделает.
  if (!SEO_APPLY_N) {
    toast(SEO_SUG_N
      ? 'Предложения есть, но ни у одного канала нет управляющего аккаунта'
      : 'Готовых SEO-предложений нет — запустите SEO-анализ в боте');
    return;
  }
  if (!await askConfirm('Обновить описания у ' + num(SEO_APPLY_N) + ' '
      + plural(SEO_APPLY_N, 'канала', 'каналов', 'каналов')
      + ' с готовыми предложениями? Названия и username не изменятся.')) return;
  try {
    const r = await api('/api/miniapp/seo/apply_all', {method:'POST'});
    const n = Number(r.count || 0);
    // Если сервер взял другое число каналов, чем обещало подтверждение, это
    // надо СКАЗАТЬ: иначе владелец запомнит своё число, а операция пойдёт по
    // другому, и расхождение всплывёт только в журнале.
    toast('✅ Поставлено в очередь: ' + num(n) + ' '
      + plural(n, 'канал', 'канала', 'каналов')
      + (n !== SEO_APPLY_N ? ' (не ' + num(SEO_APPLY_N) + ' — список изменился)' : '')
      + '. Результат — в операциях/боте.');
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка'));
  }
}

function renderSetterAvatars() {
  const urls = _setterAvatarList();
  txt('setterAvatarThumbs', urls.slice(0,50).map((u,i)=>
    `<div style="position:relative"><img src="${esc(u)}" alt="" loading="lazy" style="width:52px;height:52px;border-radius:50%;object-fit:cover;background:var(--bg2)" onerror="this.style.opacity=.3"><span style="position:absolute;right:-2px;bottom:-2px;font-size:var(--fs-xs);background:var(--bg2);border-radius:8px;padding:0 4px">${i+1}</span></div>`
  ).join('') + (urls.length ? `<div class="field-note" style="width:100%">${num(urls.length)} ${plural(urls.length,'фото','фото','фото')} в наборе</div>` : ''));
}

function selectSetterOp(op) {
  SETTER_OP = op;
  ['name','avatar','username','2fa','privacy','cleanup'].forEach(o=>{
    const btn = document.getElementById('setterTab-'+o);
    if (btn) btn.className = o===op ? 'btn btn-p' : 'btn btn-s';
  });
  const show = (id, on) => { const el = document.getElementById(id); if (el) el.style.display = on ? '' : 'none'; };
  show('setterNameFields', op==='name');
  show('setterAvatarFields', op==='avatar');
  show('setterUsernameFields', op==='username');
  show('setter2faFields', op==='2fa');
  show('setterPrivacyFields', op==='privacy');
  show('setterCleanupFields', op==='cleanup');
  // Предпросмотр есть только у того, что раскрывается по шаблону.
  show('setterPreviewWrap', op==='name' || op==='username');
  txt('setterPreview', '');
  if (op==='avatar') renderSetterAvatars();
}

function boostRateNote() {
  const note = document.getElementById('boostRateNote');
  const rate = Math.max(1, Math.min(120000, parseInt(document.getElementById('boostRate')?.value) || 3));
  const n = parseInt(document.getElementById('boostStartsPerAcc')?.value) || 5;
  if (!note) return;
  // Интервал между /start — в миллисекундах (не в секундах).
  const gapMs = 60000 / rate;
  const totalMs = n <= 1 ? 0 : (n - 1) * gapMs;
  const fmtMs = (ms) => ms < 1 ? ms.toFixed(3) + ' мс'
    : ms < 1000 ? Math.round(ms * 10) / 10 + ' мс'
    : (Math.round(ms / 100) / 10) + ' с';
  note.textContent = n <= 1
    ? `1 /start сразу. Интервал ${fmtMs(gapMs)} между /start. Все аккаунты — одновременно.`
    : `${n} стартов · интервал ${fmtMs(gapMs)} · около ${fmtMs(totalMs)} с аккаунта. Все выбранные аккаунты работают одновременно.`;
}

function renderBoostPresets() {
  const row = document.getElementById('boostPresetRow'); if (!row) return;
  const ICO = {views:'👁', reactions:'❤', stories:'📖', subscribers:'👥', bot_starts:'🚀'};
  row.innerHTML = _boostPresets().map((p, i) =>
    `<span class="preset-chip" role="button" tabindex="0" onclick="useBoostPreset(${i})">${ICO[p.type]||'🚀'} ${esc(p.name)}</span>`
    + `<span class="preset-chip" role="button" tabindex="0" aria-label="Удалить набор" title="Удалить набор" onclick="delBoostPreset(${i}, this)">✕</span>`).join('')
    + '<span class="preset-chip" role="button" tabindex="0" onclick="saveBoostPreset()">💾 Сохранить набор</span>';
}

function _boostApply(snap) {
  if (!snap || !snap.type) return;
  boostSetType(snap.type);
  Object.entries(snap.fields || {}).forEach(([id, v]) => {
    const el = document.getElementById(id); if (el && v != null) el.value = v;
  });
  if (Array.isArray(snap.emojis)) { BOOST_EMOJI_PICK.clear(); snap.emojis.forEach(e => BOOST_EMOJI_PICK.add(e)); }
  if (snap.type === 'reactions') boostRenderEmoji();
}

async function botCatalogGo(b) {
  const s=_botListSession(),n=STACK_REV,e='Не загрузился поиск. Повторите.',
    ok=()=>s&&s===_botListSession()&&n===STACK_REV&&b.closest('.screen.show');
  if(!ok())return;
  b.disabled=true;
  try{const c=await import(new URL('bot_catalog_search.js', document.baseURI)+(b.dataset.retry||''));
    if(ok()){if(_toastLast.msg===e)hideToast();c.openBotCatalog(BOT_SEARCH);}}
  catch{if(ok()){b.dataset.retry='?retry='+Date.now();toast(e);}}
  finally{b.disabled=false;}
}

// Теги подписчиков как АУДИТОРИЯ рассылки. Теги у бота были давно (их пишет
// автоматизация, по ним работает срез списка и выгрузка), а рассылке они были
// недоступны: «только тем, у кого стоит #опт» продукт не умел нигде. Условие
// собирает общая дверь сервера (broadcaster.segment_clause), поэтому счётчик
// получателей, предпросмотр и отправка берут ОДНУ аудиторию.
async function loadBcastTagOptions() {
  const sel = document.getElementById('bcastSegment');
  const bot = document.getElementById('bcastBot');
  if (!sel || !bot || !bot.value) return;
  // Прошлые теги убираем: они от прошлого бота, а тег чужого бота — пустая
  // аудитория, и рассылка «никому» выглядела бы как поломка.
  sel.querySelectorAll('option[data-tagopt]').forEach(o => o.remove());
  try {
    const d = await api('/api/miniapp/bot/'+encodeURIComponent(bot.value)+'/tags');
    for (const t of (d.tags || [])) {
      // Пустой тег — пустая аудитория, а подпись «С тегом #undefined» ещё и
      // предлагает её выбрать. Строка без имени тега пропускается целиком:
      // выбирать в ней нечего (14.12.2026, найдено обходом экранов).
      const _tag = oneOf(t.tag);
      if (!_tag) continue;
      const o = document.createElement('option');
      o.value = 'tag:' + _tag;
      o.textContent = 'С тегом #' + _tag + ' (' + num(t.count) + ')';
      o.setAttribute('data-tagopt', '1');
      sel.appendChild(o);
    }
  } catch(_) { /* теги — уточнение выбора, а не условие его работы */ }
}

// Управление тегом целиком: переименовать у всех или снять у всех.
// Переименования не было нигде — ни в мини-аппе, ни в боте (там только
// удаление), поэтому опечатка в теге, который уже раздала автоматизация,
// лечилась снятием у всех и расстановкой заново, то есть никак.
async function botTagMenu(botId, tag, cnt) {
  const act = await askChoice('Тег #' + tag + ' · ' + num(cnt) + ' '
    + plural(cnt, 'человек', 'человека', 'человек'), [
      {value:'rename', label:'✏️ Переименовать у всех'},
      {value:'delete', label:'🗑 Снять у всех'}]);
  if (!act) return;
  try {
    if (act === 'rename') {
      const raw = await askPrompt('Новое имя тега', {value: tag, placeholder:'например: опт'});
      if (raw === null) return;
      const next = String(raw).trim().replace(/^#/, '').slice(0, 64);
      if (!next || next === tag) { toast('Имя не изменилось'); return; }
      const r = await api('/api/miniapp/bot/'+botId+'/tag',
        {method:'PATCH', body: JSON.stringify({tag: tag, new_tag: next})});
      // Говорим и «было», и «перенесено»: у кого новый тег уже стоял, второй
      // строки не появилось, и числа законно расходятся.
      toast('✅ #' + tag + ' → #' + next + ': ' + num(Number(r.moved||0)) + ' из '
        + num(Number(r.had||0)));
    } else {
      if (!await askConfirm('Снять тег #' + tag + ' у ' + num(cnt) + ' '
          + plural(cnt, 'подписчика', 'подписчиков', 'подписчиков')
          + '? Срезы и рассылки по этому тегу перестанут кого-либо находить.')) return;
      const r = await api('/api/miniapp/bot/'+botId+'/tag?tag='+encodeURIComponent(tag),
        {method:'DELETE'});
      toast('✅ Тег снят у ' + num(Number(r.removed||0)));
    }
    // Перерисовываем ТОТ экран, на котором стоит список тегов (аудитория
    // бота), а не статистику: перерисовка чужого экрана оставила бы старые
    // числа под новым тостом.
    if (typeof loadAudience === 'function') {
      loadAudience(botId, typeof AUD_NAME !== 'undefined' ? AUD_NAME : '');
    }
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось изменить тег')); }
}

// Подпись одна на оба места: и у списка, и у переключателя галочки. Когда
// страница короче флота, она прямо называет оба числа — иначе «из 500»
// читалось как «это все аккаунты».
function _setterPickedLine() {
  const shown = SETTER_ACCS.length;
  const total = Math.max(Number(SETTER_TOTAL || 0), shown);
  return 'Выбрано: ' + num(SETTER_PICKED.size) + ' из ' + num(shown)
    + (total > shown ? ' · показаны первые ' + num(shown) + ' из ' + num(total) : '');
}


// ── SEO: ключевые слова, предложения по каналам и по ботам ──────────────────
// Переехало сюда из index.html целиком: там место на счету, а здесь видно, что
// ВСЕ ТРИ списка обрываются на двадцатой строке. Раньше обрывок показывался
// как весь список: «двадцать предложений» и «двадцать из восьмидесяти»
// выглядели одинаково. Итоги считает сервер.
// Три списка SEO приходят страницами по двадцать строк. Здесь — одна
// отрисовка строки на список и одна догрузка: «Загрузить ещё» дорисовывает
// теми же руками, что и первая страница, иначе вторая выглядела бы иначе.
// Подпись и кнопка — общая дверь UI.more, та же, что у ниш и рынка хостов.
//
// Описание списков — ФУНКЦИЯ, а не константа верхнего уровня: объявление
// верхнего уровня ленивой нарезке не поддаётся и осталось бы в странице
// первого открытия (бюджет test_first_open_budget). По той же причине
// состояние лежит в window._SEO.
function _seoList(kind) {
  return ({
    keywords: {
      box: 'seoKeywords', all: 'Показаны все ключевые слова', more: 'seoMoreKeywords',
      row: (k) => `
      <div class="row">
        <div class="row-ico" style="background:var(--bg-green-16)">🔍</div>
        <div class="row-body"><div class="row-name">${esc(k.keyword)}</div></div>
        <div class="row-right" style="color:var(--hint)">${k.search_count||0} ${plural(k.search_count||0,'поиск','поиска','поисков')}</div>
      </div>`,
      none: () => empty('🔍','Нет ключевых слов','Добавьте слово во вкладке «Позиции ботов»',{label:'🤖 К позициям ботов', fn:'openRanking()'}),
    },
    suggestions: {
      box: 'seoSuggestions', all: 'Показаны все предложения', more: 'seoMoreSuggestions',
      row: (s) => `
      <div class="row">
        <div class="row-ico" style="background:var(--bg-purple-16)">✨</div>
        <div class="row-body">
          <div class="row-name">${esc(s.channel_title||s.channel_username||s.chan_id)}</div>
          <div class="row-val">${s.title?'Название: '+esc(s.title.slice(0,40)):''} ${s.username?'@'+esc(s.username):''}</div>
        </div>
        <button class="btn btn-p" style="flex:0 0 auto;padding:6px 12px;font-size:var(--fs-sm)" onclick="applySeo(${s.chan_id}, this)">Применить</button>
      </div>`,
      none: () => empty('✨','Нет SEO-предложений','Запустите SEO-анализ в боте'),
    },
    bots: {
      box: 'seoBotSuggestions', all: 'Показаны все рекомендации', more: 'seoMoreBots',
      row: (b) => `
      <div class="row">
        <div class="row-ico" style="background:var(--bg-blue-16)">🤖</div>
        <div class="row-body">
          <div class="row-name">${esc(b.bot_username?'@'+b.bot_username:('Бот '+b.bot_id))}</div>
          <div class="row-val">${b.name?'Имя: '+esc(b.name.slice(0,42)):''}${b.applied_at?' · ✅ применено':''}</div>
        </div>
        <button class="btn btn-p" style="flex:0 0 auto;padding:6px 12px;font-size:var(--fs-sm)" onclick="applyBotSeo(${b.bot_id}, this)">Применить</button>
      </div>`,
      none: () => empty('🤖','Нет рекомендаций для ботов','Включите авто-переоптимизацию — рекомендации появятся при падении позиций'),
    },
  })[kind];
}

function seoRender(kind) {
  const L = _seoList(kind);
  const st = window._SEO || (window._SEO = {rows:{}, total:{}});
  if (!L) return;
  const rows = st.rows[kind] || [];
  const total = st.total[kind];
  txt(L.box, (rows.length ? rows.map(L.row).join('') : L.none())
    + (rows.length ? UI.more({shown: rows.length,
        total: (total === null || total === undefined) ? null : total,
        maybeMore: true, fn: L.more, allLabel: L.all}) : ''));
}

// Догрузка: отдельная дверь на список, потому что общая UI.more зовёт функцию
// без аргументов.
function seoMoreKeywords() { return seoMore('keywords'); }
function seoMoreSuggestions() { return seoMore('suggestions'); }
function seoMoreBots() { return seoMore('bots'); }

async function seoMore(kind) {
  const L = _seoList(kind);
  if (!L) return;
  const st = window._SEO || (window._SEO = {rows:{}, total:{}});
  const off = (st.rows[kind] || []).length;
  try {
    const d = await api('/api/miniapp/seo/list?kind=' + encodeURIComponent(kind)
      + '&offset=' + off + '&limit=20');
    const items = d.items || [];
    st.rows[kind] = (st.rows[kind] || []).concat(items);
    const p = d.page || {};
    if (p.total !== null && p.total !== undefined) st.total[kind] = Number(p.total);
    seoRender(kind);
  } catch(e) {
    // Страница не дочиталась — показанное остаётся на месте, но молчать
    // нельзя: иначе «ещё» выглядит как «больше ничего нет».
    toast('Не дочитал список: ' + errRu(e));
    throw e;
  }
}

async function openSeo() {
  push('s-seo');
  txt('seoKeywords','<div class="spin-wrap"><div class="spin"></div></div>');
  txt('seoSuggestions','');
  const st = window._SEO = {rows:{}, total:{}};
  try {
    const d = await api('/api/miniapp/seo');
    st.rows.keywords = d.keywords||[];
    st.total.keywords = Number(d.keywords_total);
    seoRender('keywords');
    st.rows.suggestions = d.suggestions||[];
    st.total.suggestions = Number(d.suggestions_total);
    SEO_SUG_N = st.rows.suggestions.length;
    // Сколько каналов затронет «Применить всем» — считает СЕРВЕР тем же
    // условием, которым пойдёт операция. Лента показывает последние двадцать
    // предложений, и её длина отвечала на другой вопрос: предложений могло
    // быть больше, чем влезло, или двадцать штук на три канала.
    SEO_APPLY_N = Number(d.apply_all_channels || 0);
    seoRender('suggestions');
    st.rows.bots = d.bot_suggestions||[];
    st.total.bots = Number(d.bot_suggestions_total);
    seoRender('bots');
  } catch(e) {
    txt('seoKeywords', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openSeo')}));
  }
}
