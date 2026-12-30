'use strict';
/* Хабы физики и графа, комплаенс, мультигео, клонер и сеть контента, нарративы, самопромо, семантическая память, ДНК аудитории, поиск, люди воронки.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Physics Hub ─────────────────────────────────────────────────
function physToggle(id) {
  const el = document.getElementById('phx-' + id);
  if (el) el.style.display = el.style.display === 'none' ? '' : 'none';
}

function physSetFilter(f) { PHYS_FILTER = f; physRender(); }

function _physOutcomeRu(o) {
  const k = String(o||'').toLowerCase();
  return PHYS_OUTCOME_RU[k] || (o || '—');
}

function _physOutcomeColor(o) {
  const k = String(o||'').toLowerCase();
  if (k === 'done' || k === 'success' || k === 'ok') return 'var(--green)';
  if (k === 'flood_wait' || k === 'partial' || k === 'requeue') return 'var(--orange,#f59e0b)';
  if (k === 'cancelled' || k === 'skipped') return 'var(--hint)';
  return 'var(--red)';
}

async function physTelemetry(id) {
  const box = document.getElementById('phxt-' + id);
  if (!box) return;
  if (box.dataset.loaded) {
    box.style.display = box.style.display === 'none' ? '' : 'none';
    return;
  }
  box.style.display = '';
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">Загружаю…</div>';
  try {
    const rows = await api('/api/miniapp/physics/' + Number(id) + '/telemetry');
    const list = Array.isArray(rows) ? rows : [];
    box.dataset.loaded = '1';
    if (!list.length) {
      box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:6px 0">'
        + 'За сутки этот аккаунт не участвовал ни в одной операции.</div>';
      return;
    }
    box.innerHTML = '<div style="font-size:var(--fs-xs);color:var(--hint);margin:8px 0 4px">'
      + 'Чем занимался за 24 часа</div>' + list.map(function (t) {
      const nm = MASS_OP_LABELS[t.op_type] || esc(t.op_type || '—');
      const fl = Number(t.avg_flood) || 0, du = Number(t.avg_dur) || 0;
      const extra = [
        fl >= 1 ? 'пауза по лимиту ' + _opDuration(Math.round(fl)) : '',
        du >= 1000 ? 'в среднем ' + _opDuration(Math.round(du / 1000)) : ''
      ].filter(Boolean).join(' · ');
      return '<div style="display:flex;justify-content:space-between;gap:8px;font-size:var(--fs-sm);padding:4px 0;border-top:1px solid var(--bg2)">'
        + '<span>' + nm + '<span style="color:' + _physOutcomeColor(t.outcome) + '"> · '
        + esc(_physOutcomeRu(t.outcome)) + '</span>'
        + (extra ? '<div style="color:var(--hint);font-size:var(--fs-xs)">' + esc(extra) + '</div>' : '')
        + '</span><b>' + num(t.cnt || 0) + '</b></div>';
    }).join('');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить телеметрию'),
                            'physTelemetry(' + Number(id) + ')');
  }
}

async function physicsRecalc() {
  const btn = document.getElementById('physicsRecalcBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'Считаю…'; }
  try {
    // Проход щита пересчитывает риск всего флота и сразу применяет политику.
    await api('/api/miniapp/shield/run', {method:'POST', body:'{}'});
    toast('✅ Риск пересчитан');
    openPhysics();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) { btn.disabled = false; btn.textContent = '🔄 Пересчитать сейчас'; } }
}

// ── Graph Hub ───────────────────────────────────────────────────
// Открыть внешний объект в Telegram. В разведке рекламы и в графе каналы чужие:
// своей карточки у них нет, но посмотреть их можно — раньше строка была просто
// текстом, и даже имя канала приходилось переписывать руками.
function openTgUser(uname) {
  const u = String(uname||'').replace(/^@/,'').trim();
  if (!u) { toast('⚠️ У этого канала нет имени — открыть нечем'); return; }
  const url = 'https://t.me/' + u;
  try { if (tg && tg.openTelegramLink) { tg.openTelegramLink(url); return; } } catch(_) {}
  try { window.open(url, '_blank'); } catch(_) { copyToClipboard(url, 'Ссылка скопирована'); }
}

// Открыть ГОТОВУЮ t.me-ссылку (пост в канале, канал). Telegram открывает
// openTelegramLink без выхода из приложения; вне Telegram — новое окно/копия.
function openTgLink(url) {
  url = String(url||'').trim();
  if (!url) { toast('⚠️ Ссылки нет — приватный канал или старый пост'); return; }
  try { if (tg && tg.openTelegramLink) { tg.openTelegramLink(url); return; } } catch(_) {}
  try { window.open(url, '_blank'); } catch(_) { copyToClipboard(url, 'Ссылка скопирована'); }
}

async function openVaPosts(more) {
  if (!more) { VAP_ROWS = []; push('s-va-posts'); txt('vaPostsCnt',''); }
  if (!more) txt('vaPostsList',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/va/posts?limit=50&offset='+VAP_ROWS.length);
    VAP_ROWS = VAP_ROWS.concat(listOf(d,'posts'));
    const posts = VAP_ROWS;
    // Счётчик называет ВСЁ число постов, а не длину показанной страницы.
    const vapTotal = totalOf(d, posts);
    txt('vaPostsCnt', vapTotal ? num(vapTotal)+' '+plural(vapTotal,'пост','поста','постов') : '');
    if (!posts.length) {
      txt('vaPostsList', empty('📝','Пока нет постов','Виртуальный администратор ещё ничего не публиковал, или публикации были до обновления'));
      return;
    }
    txt('vaPostsList', posts.map(p=>{
      const body = esc((p.body||'').replace(/\s+/g,' ').trim()).slice(0,160) || '(без текста)';
      const ch = esc(p.channel_title||'канал');
      const when = p.published_at ? ago(p.published_at) : '';
      const pillar = p.pillar ? ' · '+esc(p.pillar) : '';
      // Клик по посту ведёт в канал к посту. Нет ссылки (приватный без данных
      // или старый пост без msg_id) — честно показываем, строкой-тупиком не притворяемся.
      const canOpen = !!p.link;
      const onclick = canOpen ? `onclick="openTgLink('${escJs(p.link)}')" role="button" tabindex="0"` : '';
      const note = canOpen ? '' : (p.is_private
        ? '<div class="acc-phone" style="color:var(--hint)">🔒 приватный канал — ссылки нет</div>'
        : '<div class="acc-phone" style="color:var(--hint)">ссылка на пост недоступна</div>');
      return `<div class="row" ${onclick}>
        <div class="row-ico" style="background:var(--bg-blue-16)">📝</div>
        <div class="row-body">
          <div class="row-name">${ch}${pillar}</div>
          <div class="row-val">${body}</div>
          <div class="acc-phone" style="color:var(--hint)">${when}</div>
          ${note}
        </div>
        ${canOpen?'<div class="row-right"><span class="chev">›</span></div>':''}
      </div>`;
    }).join('') + moreBtn(posts.length, vapTotal, 'openVaPosts(1)'));
  } catch(e) {
    txt('vaPostsList', empty('⚠️','Не удалось загрузить посты', errRu(e,'Повторите позже'), {label:'↺ Повторить',fn:retryCall('openVaPosts')}));
  }
}

async function openGraphOverlapsMore() {
  try {
    const d = await api('/api/miniapp/graph/overlaps?offset=' + GRAPH_OV.length);
    GRAPH_OV = GRAPH_OV.concat(listOf(d, 'items'));
    GRAPH_OV_TOTAL = totalOf(d, GRAPH_OV);
    _graphOverlapsRender();
  } catch (e) {
    toast(errRu(e, 'Пересечения не догрузились'));
  }
}

async function openGraph() {
  push('s-graph');
  txt('graphStats',_spinnerHtml);
  txt('graphOverlaps',_spinnerHtml);
  try {
    const [st, ov] = await Promise.all([
      api('/api/miniapp/graph'),
      api('/api/miniapp/graph/overlaps')
    ]);
    // Было три строки с числами и сырым словом «Нодов». Теперь понятно, что за
    // число, и видно, куда идти: узлы графа — это ваши каналы.
    txt('graphStats', `
      <div class="row tap" role="button" tabindex="0" onclick="goTab('channels')">
        <div class="row-body"><div class="row-name">Моих каналов в графе</div>
          <div class="row-val" style="color:var(--hint)">открыть список каналов</div></div>
        <div class="row-right" style="display:flex;align-items:center;gap:4px">${num(st.nodes||0)}<span class="chev">›</span></div></div>
      <div class="row"><div class="row-body"><div class="row-name">Связей между каналами</div>
        <div class="row-val" style="color:var(--hint)">сколько раз ваши каналы упоминают друг друга или делят аудиторию</div></div>
        <div class="row-right">${num(st.edges||0)}</div></div>
      <div class="row"><div class="row-body"><div class="row-name">Сильных пересечений</div>
        <div class="row-val" style="color:var(--hint)">пары, где аудитория совпадает больше чем на десятую часть — список ниже</div></div>
        <div class="row-right" style="color:${(st.strong_overlaps||0)?'var(--orange,#f59e0b)':'var(--hint)'}">${num(st.strong_overlaps||0)}</div></div>
    `);
    document.getElementById('m-graph-val').textContent = (st.nodes||0)+' '+plural(st.nodes||0, 'канал', 'канала', 'каналов');
    GRAPH_OV = listOf(ov, 'items');
    GRAPH_OV_TOTAL = totalOf(ov, GRAPH_OV);
    if (!GRAPH_OV.length) { txt('graphOverlaps', empty('🕸','Пересечений не найдено',
      'Граф строится по вашим каналам и их аудиториям; пересечения появятся, когда каналов станет больше одного',
      {label:'📢 К каналам', fn:"goTab('channels')"})); return; }
    _graphOverlapsRender();
  } catch(e) {
    txt('graphStats', '');
    txt('graphOverlaps', errHtml(errRu(e), 'openGraph()'));
  }
}

function _graphOverlapsRender() {
    txt('graphOverlaps', GRAPH_OV.map(r => {
      const pct = (r.overlap_pct||0)*100;
      const col = pct>=50?'var(--red)':(pct>=20?'var(--orange,#f59e0b)':'var(--green)');
      const na = r.title_a || (r.username_a?'@'+r.username_a:'Канал'), nb = r.title_b || (r.username_b?'@'+r.username_b:'Канал');
      return `
      <div class="row">
        <div class="row-body">
          <div class="row-name">${esc(na)} ⟷ ${esc(nb)}</div>
          <div class="row-val" style="color:${col}">Пересечение ${pct.toFixed(1).replace('.',',')}% · общих ${num(r.shared_users||0)}</div>
          <div class="row-val" style="color:var(--hint)">${ago(r.computed_at)}</div>
          <div style="display:flex;gap:6px;margin-top:7px">
            <button class="btn btn-s" style="font-size:var(--fs-xs);padding:5px 9px" onclick="openTgUser('${escJs(String(r.username_a||''))}')">${esc(String(na).substring(0,16))} →</button>
            <button class="btn btn-s" style="font-size:var(--fs-xs);padding:5px 9px" onclick="openTgUser('${escJs(String(r.username_b||''))}')">${esc(String(nb).substring(0,16))} →</button>
          </div>
        </div>
      </div>`;
    }).join('') + moreBtn(GRAPH_OV.length, GRAPH_OV_TOTAL, 'openGraphOverlapsMore()'));
}

// ── Комплаенс ───────────────────────────────────────────────────
async function openCompliance() {
  push('s-compliance');
  COMP_GROUP = ''; COMP_ROWS = []; COMP_TOTAL = 0;
  document.querySelectorAll('#comp-seg .seg-opt').forEach((o,n)=>o.classList.toggle('on', n===0));
  txt('complianceStats',_spinnerHtml);
  txt('complianceList',_spinnerHtml);
  txt('complianceMore','');
  await loadCompliance(false);
}

// Срез по исходу чипом под списком.
function complianceFilter(group, btn) {
  COMP_GROUP = group || '';
  document.querySelectorAll('#comp-seg .seg-opt').forEach(x=>x.classList.remove('on'));
  if (btn) btn.classList.add('on');
  COMP_ROWS = [];
  txt('complianceList',_spinnerHtml);
  txt('complianceMore','');
  loadCompliance(false);
}

// Переход с числа в шапке: «Рисковых 12» обязано вести к этим двенадцати.
function compGo(group) {
  COMP_GROUP = group || '';
  const want = "complianceFilter('" + COMP_GROUP + "'";
  document.querySelectorAll('#comp-seg .seg-opt').forEach(o=>{
    o.classList.toggle('on', (o.getAttribute('onclick')||'').indexOf(want) === 0);
  });
  COMP_ROWS = [];
  txt('complianceList',_spinnerHtml);
  txt('complianceMore','');
  loadCompliance(false);
}

async function loadComplianceMore() { await loadCompliance(true); }

async function loadCompliance(append) {
  try {
    const q = `/api/miniapp/compliance?limit=${COMP_PAGE}&offset=${append?COMP_ROWS.length:0}`
            + (COMP_GROUP?`&group=${encodeURIComponent(COMP_GROUP)}`:'');
    const d = await api(q);
    const t = d.totals||{}; const rep = d.report||{};
    const sr = (rep.success_rate!=null) ? String(rep.success_rate).replace('.',',')+'%' : '—';
    const rows = listOf(d,'recent');
    COMP_ROWS = append ? COMP_ROWS.concat(rows) : rows;
    COMP_TOTAL = (d.recent_total!=null) ? d.recent_total : COMP_ROWS.length;
    // Шапку перерисовываем только на первой странице: числа от среза не зависят.
    if (!append) {
      txt('complianceStats', `
        <div class="row tap" onclick="compGo('')" role="button" tabindex="0"><div class="row-body"><div class="row-name">Всего записей</div><div class="row-val">${num(t.total||0)}</div></div><span class="chev">›</span></div>
        <div class="row tap" onclick="compGo('ok')" role="button" tabindex="0"><div class="row-body"><div class="row-name">Выполнено</div><div class="row-val" style="${kpiTone(t.ok,'green')}">${num(t.ok||0)}</div></div><span class="chev">›</span></div>
        ${t.partial?`<div class="row tap" onclick="compGo('partial')" role="button" tabindex="0"><div class="row-body"><div class="row-name">Частично</div><div class="row-val" style="color:var(--orange)">${num(t.partial)}</div></div><span class="chev">›</span></div>`:''}
        <div class="row tap" onclick="compGo('risk')" role="button" tabindex="0"><div class="row-body"><div class="row-name">Рисковых</div><div class="row-val" style="${kpiTone(t.risk,'red')}">${num(t.risk||0)}</div></div><span class="chev">›</span></div>
        <div class="row"><div class="row-body"><div class="row-name">Успешность (30 дн.)</div><div class="row-val">${sr}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Охват (30 дн.)</div><div class="row-val">${num(rep.distinct_types||0)} тип. · ${num(rep.distinct_ops||0)} опер.</div></div></div>
      `);
      const ct = t.total||0;
      const mEl = document.getElementById('m-compliance-val');
      if (mEl) mEl.textContent = ct + ' ' + plural(ct,'запись','записи','записей');
    }
    compRender();
  } catch(e) {
    if (!append) txt('complianceStats','');
    txt('complianceList', errHtml(errRu(e), 'openCompliance()'));
  }
}

function compRender() {
  if (!COMP_ROWS.length) {
    txt('complianceMore','');
    txt('complianceList', COMP_GROUP
      ? empty('🔍','Таких записей нет',
              `Среди записей журнала нет ${COMP_GROUP_RU[COMP_GROUP]||''}`,
              {label:'Показать все записи', fn:"compGo('')"})
      : empty('📋','Журнал пуст',
              'Здесь появится подписанная запись о каждой операции: что, когда и с каким исходом'));
    return;
  }
  // Внешнего текста в onclick нет — только индекс строки.
  txt('complianceList', COMP_ROWS.map((r,i)=>{
    const cls = COMP_BADGE[r.group] || 'b-gy';
    const alive = !!(r.op_id && r.op_alive);
    const tail = r.op_id
      ? (alive ? '' : ' · операция удалена из очереди')
      : ' · без операции';
    return `<div class="row tap" onclick="${alive?`openOpDetail(${Number(r.op_id)})`:`compShow(${i})`}" role="button" tabindex="0">
        <div class="row-body">
          <div class="row-name">${esc(opRu(r.op_type))}</div>
          <div class="row-val" style="white-space:normal"><span class="badge ${cls}">${esc(outRu(r.outcome))}</span> · ${ago(r.created_at)}${tail}</div>
        </div><span class="chev">›</span></div>`;
  }).join(''));
  txt('complianceMore', moreBtn(COMP_ROWS.length, COMP_TOTAL, 'loadComplianceMore()'));
}

// Запись, по которой открывать нечего: показываем саму запись. Смысл этого
// журнала — доказуемость, поэтому главное в ней — что она подписана.
function compShow(i) {
  const r = COMP_ROWS[i];
  if (!r) return;
  const when = r.created_at ? dt(r.created_at) : '—';
  const lines = [
    opRu(r.op_type),
    'Исход: ' + outRu(r.outcome),
    'Когда: ' + when,
    r.op_id ? ('Операция №' + Number(r.op_id) + ' — удалена из очереди, открывать нечего')
            : 'Запись не привязана к операции в очереди',
    r.signed ? 'Запись подписана HMAC-SHA256 — подделать журнал нельзя'
             : 'Подписи у записи нет',
  ];
  showInfo(lines.join('\n'));
}

// Выгрузка подписанного отчёта соответствия за 30 дней (текст → копирование).
async function exportCompliance() {
  try {
    const d = await api('/api/miniapp/compliance/export?days=30');
    const text = d.text || 'Нет данных.';
    // Один источник правды по буферу обмена; если скопировать не вышло —
    // показываем отчёт, чтобы его можно было забрать глазами.
    if (!await copyToClipboard(text, '📋 Отчёт скопирован в буфер')) {
      await askConfirm('Отчёт соответствия:\n\n' + text);
    }
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка выгрузки'));
  }
}

// ── Multigeo («Гео-сеть» → «Языки бота») ────────────────────────
function mgFillLangSelect(selected, lockToSelected) {
  const sel = document.getElementById('mg-lang');
  const opts = [{code:'', label:'🌐 По умолчанию (все языки)'}]
    .concat((MG_DATA.languages||[]).map(l=>({code:l.code, label:`${l.flag} ${l.name}${mgProfile(l.code)?' ✓':''}`})));
  // Язык, которого нет в списке (настроен раньше, например вьетнамский), тоже
  // правится — добавляем его отдельной строкой.
  if (selected && !opts.some(o=>o.code===selected)) opts.push({code:selected, label:selected.toUpperCase()});
  sel.innerHTML = opts.map(o=>`<option value="${esc(o.code)}">${esc(o.label)}</option>`).join('');
  sel.value = selected||'';
  sel.disabled = !!lockToSelected;
}

function mgLangPicked() {
  const code = document.getElementById('mg-lang').value;
  const p = mgProfile(code||'default');
  MG_EDIT_EXISTING = !!p;
  document.getElementById('mg-name').value = p ? (p.name||'') : '';
  document.getElementById('mg-desc').value = p ? (p.description||'') : '';
  document.getElementById('mg-short').value = p ? (p.short_description||'') : '';
  const isDef = !code;
  document.getElementById('mg-hint').textContent = isDef
    ? 'Профиль по умолчанию видят все, у чьего языка нет своего профиля. Имя обязательно.'
    : (p ? 'Пустое поле сбросится — для него будет показан профиль по умолчанию.'
         : 'Заполните то, что должно отличаться; пустые поля возьмутся из профиля по умолчанию.');
  if (!p && !isDef) {
    const def = mgProfile('default');
    document.getElementById('mg-name').placeholder = def&&def.name ? `Как по умолчанию: ${def.name}` : 'Имя на выбранном языке';
  } else {
    document.getElementById('mg-name').placeholder = 'Имя на выбранном языке';
  }
  document.getElementById('mg-err').textContent='';
  mgCount();
}

function mgCount() {
  const lim = MG_DATA.limits||{};
  [['mg-name','mg-name-cnt',lim.name||64],['mg-desc','mg-desc-cnt',lim.description||512],['mg-short','mg-short-cnt',lim.short_description||120]]
    .forEach(([i,c,m])=>{ const n=(document.getElementById(i).value||'').length; const el=document.getElementById(c);
      el.textContent=`${n}/${m}`; el.style.color = n>m*0.9 ? 'var(--orange,#f0a020)' : 'var(--hint)'; });
}

function openMultigeoSetModal(lang='') {
  if (!mgBotId()) { toast('Сначала выберите бота'); return; }
  const code = (lang==='default') ? '' : (lang||'');
  // Правка конкретного языка — язык закреплён; «Добавить язык» — первый
  // незаполненный язык из списка, а не пустая форма поверх профиля по умолчанию.
  let pick = code;
  if (lang==='' ) {
    const first = (MG_DATA.languages||[]).find(l=>!mgProfile(l.code));
    pick = mgProfile('default') ? (first ? first.code : '') : '';
  }
  mgFillLangSelect(pick, lang!=='' );
  document.getElementById('mg-title').textContent = lang!=='' && mgProfile(lang||'default') ? '✏️ Изменить профиль' : '➕ Профиль на языке';
  mgLangPicked();
  showModal('mo-multigeo');
}

async function submitMultigeoSet() {
  const botId = mgBotId();
  const errEl = document.getElementById('mg-err');
  if (!botId) { errEl.textContent='Выберите бота'; return; }
  const code = document.getElementById('mg-lang').value||'';
  const body = {
    lang: code||'default',
    name: document.getElementById('mg-name').value.trim(),
    description: document.getElementById('mg-desc').value.trim(),
    short_description: document.getElementById('mg-short').value.trim(),
  };
  if (!code && !body.name) { errEl.textContent='У профиля по умолчанию должно быть имя'; return; }
  if (!body.name && !body.description && !body.short_description) {
    errEl.textContent = MG_EDIT_EXISTING ? 'Все поля пусты — чтобы убрать язык, нажмите 🗑 в списке' : 'Заполните хотя бы одно поле';
    return;
  }
  // У существующего профиля пустое поле означает «сбросить» — форма шлёт все
  // три поля с отметкой replace. У нового языка пустые поля просто не трогаем.
  if (MG_EDIT_EXISTING) body.replace = true;
  errEl.textContent='';
  const btn = document.getElementById('mg-save'); btn.disabled = true;
  try {
    const r = await api(`/api/miniapp/bot/${botId}/multigeo`,{method:'POST',body:JSON.stringify(body)});
    if (!r.ok) {
      const FLD = {name:'имя', description:'описание', short_description:'краткое описание'};
      const rs = r.reasons||{};
      const bad = (r.errors||[]).map(f=>(FLD[f]||f) + (rs[f]?` — ${rs[f]}`:''));
      errEl.textContent = bad.length ? 'Telegram не принял: ' + bad.join('; ') : 'Telegram не принял профиль';
      if ((r.saved||[]).length) loadMultigeo();
      return;
    }
    toast('✅ Профиль сохранён: ' + mgLangLabel(code));
    closeModal('mo-multigeo');
    loadMultigeo();
  } catch(e) { errEl.textContent=errRu(e); }
  finally { btn.disabled = false; }
}

async function mgReset(code) {
  const botId = mgBotId();
  if (!botId || !code || code==='default') return;
  if (!await askConfirm(`Убрать профиль «${mgLangLabel(code)}»?\nЛюди с этим языком будут видеть профиль по умолчанию.`)) return;
  try {
    const r = await api(`/api/miniapp/bot/${botId}/multigeo/${encodeURIComponent(code)}`, {method:'DELETE'});
    if (r.ok) toast('🗑 Язык убран: ' + mgLangLabel(code));
    else toast('⚠️ Telegram убрал не всё: ' + Object.values(r.reasons||{}).join('; '));
    loadMultigeo();
  } catch(e) { toast('⚠️ '+errRu(e)); }
}

// Перевод: шаг 1 — выбор языков, шаг 2 — черновики с правкой.
function openMgTranslate() {
  if (!mgBotId()) { toast('Сначала выберите бота'); return; }
  const filled = (MG_DATA.profiles||[]);
  if (!filled.length) { toast('Сначала заполните профиль по умолчанию — его и будем переводить'); return; }
  const src = document.getElementById('mgt-src');
  src.innerHTML = filled.map(p=>`<option value="${esc(p.lang)}">${esc(mgLangLabel(p.lang))}</option>`).join('');
  src.value = mgProfile('default') ? 'default' : filled[0].lang;
  // По умолчанию отмечены языки без своего профиля — их и не хватает.
  MG_TSEL = new Set((MG_DATA.languages||[]).filter(l=>!mgProfile(l.code)).map(l=>l.code));
  document.getElementById('mgt-groups').innerHTML =
    (MG_DATA.groups||[]).map(g=>`<span class="chip" style="flex:0 0 auto" onclick="mgPickGroup('${escJs(g.key)}')">${esc(g.label)}</span>`).join('')
    + `<span class="chip" style="flex:0 0 auto" onclick="mgPickGroup('missing')">Без профиля</span>`
    + `<span class="chip" style="flex:0 0 auto" onclick="mgPickGroup('none')">Снять все</span>`;
  document.getElementById('mgt-name').checked = false;
  document.getElementById('mgt-err').textContent='';
  document.getElementById('mgtStep1').style.display='';
  document.getElementById('mgtStep2').style.display='none';
  mgRenderTLangs();
  showModal('mo-mg-translate');
}

function mgRenderTLangs() {
  document.getElementById('mgt-langs').innerHTML = (MG_DATA.languages||[]).map(l=>{
    const on = MG_TSEL.has(l.code);
    return `<span class="chip${on?' on':''}" style="flex:0 0 auto${on?';background:var(--accent);color:#fff':''}" onclick="mgToggleTLang('${escJs(l.code)}')">${l.flag} ${esc(l.name)}${mgProfile(l.code)?' ✓':''}</span>`;
  }).join('');
  document.getElementById('mgt-cnt').textContent = `выбрано: ${MG_TSEL.size}`;
}

function mgToggleTLang(code) { MG_TSEL.has(code) ? MG_TSEL.delete(code) : MG_TSEL.add(code); mgRenderTLangs(); }

function mgPickGroup(key) {
  if (key==='none') MG_TSEL = new Set();
  else if (key==='missing') MG_TSEL = new Set((MG_DATA.languages||[]).filter(l=>!mgProfile(l.code)).map(l=>l.code));
  else { const g=(MG_DATA.groups||[]).find(x=>x.key===key); (g&&g.codes||[]).forEach(c=>MG_TSEL.add(c)); }
  mgRenderTLangs();
}

async function mgRunTranslate() {
  const botId = mgBotId();
  const err = document.getElementById('mgt-err');
  const src = document.getElementById('mgt-src').value;
  const targets = [...MG_TSEL].filter(c=>c!==src);
  if (!targets.length) { err.textContent='Выберите хотя бы один язык'; return; }
  if (targets.length>30) { err.textContent='За один раз — не больше 30 языков'; return; }
  const filled = targets.filter(c=>mgProfile(c));
  if (filled.length && !await askConfirm(`У ${filled.length} из выбранных языков уже есть свой профиль. Черновик его заменит, если вы его сохраните. Продолжить?`)) return;
  err.textContent='';
  const btn = document.getElementById('mgt-go'); btn.disabled = true; btn.textContent='⏳ ИИ переводит…';
  try {
    const r = await api(`/api/miniapp/bot/${botId}/multigeo/translate`, {method:'POST', body:JSON.stringify({
      source_lang: src, target_langs: targets, translate_name: document.getElementById('mgt-name').checked})});
    MG_DRAFTS = Object.entries(r.drafts||{}).map(([lang,f])=>({lang, ...f}));
    const failed = (r.failed||[]).map(mgLangLabel);
    mgRenderDrafts(failed);
  } catch(e) { err.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent='🪄 Подготовить черновики'; }
}

function mgRenderDrafts(failed) {
  const lim = MG_DATA.limits||{};
  const inp = 'width:100%;padding:8px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-md);margin-top:4px';
  document.getElementById('mgt-drafts').innerHTML = (failed&&failed.length
      ? `<div style="font-size:var(--fs-sm);color:var(--orange,#f0a020);margin-bottom:8px">ИИ не справился: ${esc(failed.join(', '))} — повторите позже или заполните вручную.</div>` : '')
    + MG_DRAFTS.map((d,i)=>`
      <div style="border:1px solid var(--border-input);border-radius:10px;padding:8px;margin-bottom:8px">
        <label class="chk-row" style="font-weight:600;display:block"><input type="checkbox" id="mgd-on-${i}" checked style="vertical-align:middle"> ${esc(mgLangLabel(d.lang))}</label>
        <input id="mgd-name-${i}" maxlength="${lim.name||64}" value="${esc(d.name||'')}" placeholder="Имя" style="${inp}">
        <textarea id="mgd-desc-${i}" maxlength="${lim.description||512}" rows="3" placeholder="Описание" style="${inp};resize:vertical">${esc(d.description||'')}</textarea>
        <input id="mgd-short-${i}" maxlength="${lim.short_description||120}" value="${esc(d.short_description||'')}" placeholder="Краткое описание" style="${inp}">
      </div>`).join('');
  document.getElementById('mgt-apply').textContent = `💾 Сохранить (${MG_DRAFTS.length})`;
  document.getElementById('mgt-err2').textContent='';
  document.getElementById('mgtStep1').style.display='none';
  document.getElementById('mgtStep2').style.display='';
}

function mgTranslateBack() {
  document.getElementById('mgtStep1').style.display='';
  document.getElementById('mgtStep2').style.display='none';
}

async function mgApplyDrafts() {
  const botId = mgBotId();
  const err = document.getElementById('mgt-err2');
  const profiles = MG_DRAFTS.map((d,i)=>document.getElementById(`mgd-on-${i}`).checked ? {
    lang: d.lang,
    name: document.getElementById(`mgd-name-${i}`).value.trim(),
    description: document.getElementById(`mgd-desc-${i}`).value.trim(),
    short_description: document.getElementById(`mgd-short-${i}`).value.trim(),
  } : null).filter(Boolean);
  if (!profiles.length) { err.textContent='Отметьте хотя бы один язык'; return; }
  const btn = document.getElementById('mgt-apply'); btn.disabled = true; btn.textContent='⏳ Сохраняю…';
  try {
    const r = await api(`/api/miniapp/bot/${botId}/multigeo/apply`, {method:'POST', body:JSON.stringify({profiles})});
    const bad = (r.results||[]).filter(x=>!x.ok);
    if (!bad.length) {
      toast(`✅ Сохранено языков: ${r.saved}`);
      closeModal('mo-mg-translate');
    } else {
      err.textContent = `Сохранено ${r.saved} из ${r.total}. Не принято: ` +
        bad.map(x=>`${x.label} (${Object.values(x.errors||{}).join(', ')})`).join('; ');
    }
    loadMultigeo();
  } catch(e) { err.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = `💾 Сохранить (${MG_DRAFTS.length})`; }
}

// Перенос языковых профилей на другие боты — массовой операцией с откатом.
function openMgCopy() {
  const botId = mgBotId();
  if (!botId) { toast('Сначала выберите бота'); return; }
  const filled = MG_DATA.profiles||[];
  if (!filled.length) { toast('У этого бота нет профилей — переносить нечего'); return; }
  const others = MG_BOTS.filter(b=>String(b.bot_id)!==String(botId));
  if (!others.length) { toast('Других ботов нет — добавьте их в разделе «Боты»'); return; }
  document.getElementById('mgc-langs').innerHTML = filled.map(p=>
    `<label class="chk-row" style="font-size:var(--fs-md);flex:0 0 auto"><input type="checkbox" class="mgc-lang" value="${esc(p.lang)}" checked style="vertical-align:middle"> ${esc(mgLangLabel(p.lang))}</label>`).join('');
  document.getElementById('mgc-bots').innerHTML = others.map(b=>
    `<label class="chk-row" style="font-size:var(--fs-md);display:block"><input type="checkbox" class="mgc-bot" value="${b.bot_id}" onchange="mgCopyCount()" style="vertical-align:middle"> @${esc(b.username||'')} ${esc(b.first_name||'')}</label>`).join('');
  document.getElementById('mgc-all').checked = false;
  document.getElementById('mgc-err').textContent='';
  mgCopyCount();
  showModal('mo-mg-copy');
}

function mgCopyAll(on) { document.querySelectorAll('.mgc-bot').forEach(c=>c.checked=on); mgCopyCount(); }

function mgCopyCount() {
  document.getElementById('mgc-cnt').textContent = `выбрано: ${document.querySelectorAll('.mgc-bot:checked').length}`;
}

async function mgRunCopy() {
  const botId = mgBotId();
  const err = document.getElementById('mgc-err');
  const langs = [...document.querySelectorAll('.mgc-lang:checked')].map(c=>c.value);
  const bots = [...document.querySelectorAll('.mgc-bot:checked')].map(c=>Number(c.value));
  if (!langs.length) { err.textContent='Отметьте хотя бы один язык'; return; }
  if (!bots.length) { err.textContent='Отметьте хотя бы один бот'; return; }
  if (!await askConfirm(`Записать ${langs.length} языковых профилей ботам: ${bots.length} шт.?\nТекущие профили этих языков у них заменятся. Откат — в карточке операции.`)) return;
  err.textContent='';
  const btn = document.getElementById('mgc-go'); btn.disabled = true;
  try {
    const r = await api(`/api/miniapp/bot/${botId}/multigeo/copy`, {method:'POST', body:JSON.stringify({langs, bot_ids: bots})});
    closeModal('mo-mg-copy');
    const sk = (r.skipped||[]).length ? ` Пропущено (пустые): ${r.skipped.join(', ')}.` : '';
    toast(`📤 Запущено операций: ${(r.ops||[]).length} · ботов: ${r.bots}.${sk}`);
    if ((r.ops||[]).length===1) { try { openOpDetail(r.ops[0].op_id); } catch(_) {} }
  } catch(e) { err.textContent = errRu(e); }
  finally { btn.disabled = false; }
}

// ── Content Cloner ──────────────────────────────────────────────
function clonerFilter(q) {
  q = String(q||'').trim().toLowerCase();
  document.querySelectorAll('#clonerTargets label.chk-row').forEach(l => {
    l.style.display = (!q || (l.dataset.name||'').includes(q)) ? 'flex' : 'none';
  });
}

// «Все» отмечает только видимые: с поиском — найденные, без поиска — все.
function clonerMarkAll(on) {
  document.querySelectorAll('#clonerTargets label.chk-row').forEach(l => {
    const b = l.querySelector('.cloner-ch');
    if (b && (!on || l.style.display !== 'none')) b.checked = on;
  });
}

function clonerRepeat(id) {
  const r = CLONER_HIST.find(x => Number(x.id) === Number(id)); if (!r) return;
  let p = r.params||r.payload||{};
  if (typeof p === 'string') { try { p = JSON.parse(p); } catch(_) { p = {}; } }
  document.getElementById('clonerSrc').value = p.source || p.source_ref || '';
  if (p.msg_count) document.getElementById('clonerCount').value = p.msg_count;
  clonerRulesFill(p.rules);
  const want = new Set((p.target_refs||[]).map(String));
  let hit = 0;
  document.querySelectorAll('.cloner-ch').forEach(b => {
    b.checked = want.has(b.dataset.ref) || want.has(String(b.value));
    if (b.checked) hit++;
  });
  const miss = want.size - hit;
  toast(miss > 0 ? `↺ Подставлено. ${miss} ${plural(miss,'канала','каналов','каналов')} из прошлого запуска уже нет в списке`
                 : '↺ Подставлено — проверьте и нажмите «Клонировать»');
  document.getElementById('clonerSrc').scrollIntoView({behavior:'smooth', block:'center'});
}

// ── Правила копирования (R9) ──
// Любое правило = копия поста без подписи «переслано из»: пересылка показывает
// оригинал, менять в ней нечего. Сервер проверяет правила ещё раз.
// В модуле только функции (tests/test_miniapp_app_modules_load_order.py):
// блок ставит clonerReset при открытии экрана, а не код верхнего уровня.
function clonerReset() {
  document.getElementById('clonerSrc').value = '';
  document.getElementById('clonerErr').textContent = '';
  clonerRulesMount();
  clonerRulesFill({});
}

function clonerRulesMount() {
  const targets = document.getElementById('clonerTargets');
  if (!targets || document.getElementById('clonerRules')) return;
  const langs = [['','не переводить'],['en','английский'],['ru','русский'],['uk','украинский'],
    ['de','немецкий'],['es','испанский'],['fr','французский'],['it','итальянский'],['pl','польский'],
    ['pt','португальский'],['tr','турецкий'],['kk','казахский']];
  const inp = 'width:100%;background:var(--bg3);border:1px solid var(--border-input);border-radius:var(--radius);padding:8px 10px;font-size:var(--fs-base);color:var(--text);box-sizing:border-box';
  const lbl = 'display:block;font-size:var(--fs-sm);color:var(--hint);margin:8px 0 3px';
  const box = document.createElement('details');
  box.id = 'clonerRules';
  box.style.cssText = 'margin:10px 0 4px';
  box.innerHTML = `<summary style="cursor:pointer;font-size:var(--fs-md);color:var(--text)">✏️ Правила копирования</summary>
    <div class="field-note" style="margin:6px 0">С любым правилом посты уходят копией, без подписи «переслано из». Ничего не задано — обычная пересылка.</div>
    <label for="clonerReplace" style="${lbl}">Замены, по одной в строке: старое = новое</label>
    <textarea id="clonerReplace" rows="3" placeholder="Старое название = Новое название" style="${inp};resize:vertical"></textarea>
    <label for="clonerLink" style="${lbl}">Все ссылки в постах заменить на</label>
    <input id="clonerLink" type="url" placeholder="https://… или t.me/…" style="${inp}">
    <label class="chk-row" style="display:flex;align-items:center;gap:8px;margin-top:8px;font-size:var(--fs-md);color:var(--text)"><input type="checkbox" id="clonerSkipLinks" style="width:18px;height:18px"> Пропускать посты со ссылками</label>
    <label for="clonerTopic" style="${lbl}">Тема форума (номер; только для одного канала-цели)</label>
    <input id="clonerTopic" type="number" min="1" placeholder="не задана" style="${inp}">
    <label for="clonerLang" style="${lbl}">Перевести на</label>
    <select id="clonerLang" style="${inp}">${langs.map(([v,t]) => `<option value="${v}">${t}</option>`).join('')}</select>`;
  targets.parentNode.insertBefore(box, targets.previousElementSibling || targets);
}

// Правила из формы: {rules} (null — правил нет) или {err} с причиной для владельца.
function clonerRules() {
  const val = id => { const el = document.getElementById(id); return el ? el : {value:'', checked:false}; };
  const r = {};
  const pairs = [];
  const lines = String(val('clonerReplace').value || '').split('\n');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    const at = line.indexOf('=');
    const old = at < 0 ? '' : line.slice(0, at).trim();
    if (!old) return {err: `Замена в строке ${i + 1}: нужно «старое = новое»`};
    pairs.push([old, line.slice(at + 1).trim()]);
  }
  if (pairs.length > 50) return {err: 'Замен больше 50'};
  if (pairs.length) r.replace = pairs;
  const link = String(val('clonerLink').value || '').trim();
  if (link) {
    if (!/^(https?:\/\/|(t|telegram)\.me\/)\S+$/i.test(link)) return {err: 'Своя ссылка должна начинаться с https:// или t.me/'};
    r.link = link;
  }
  if (val('clonerSkipLinks').checked) {
    if (link) return {err: 'Либо пропускать посты со ссылками, либо менять ссылки на свою'};
    r.skip_links = true;
  }
  const topic = String(val('clonerTopic').value || '').trim();
  if (topic) {
    if (!/^[1-9]\d*$/.test(topic)) return {err: 'Номер темы — целое положительное число'};
    r.topic_id = Number(topic);
  }
  const lang = String(val('clonerLang').value || '');
  if (lang) r.translate_to = lang;
  return {rules: Object.keys(r).length ? r : null};
}

function clonerRulesFill(rules) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  rules = rules || {};
  set('clonerReplace', (rules.replace || []).map(p => `${p[0]} = ${p[1]}`).join('\n'));
  set('clonerLink', rules.link || '');
  set('clonerTopic', rules.topic_id || '');
  set('clonerLang', rules.translate_to || '');
  const skip = document.getElementById('clonerSkipLinks');
  if (skip) skip.checked = !!rules.skip_links;
  const box = document.getElementById('clonerRules');
  if (box) box.open = Object.keys(rules).length > 0;
}

async function submitCloner() {
  const src = document.getElementById('clonerSrc').value.trim();
  const errEl = document.getElementById('clonerErr');
  errEl.textContent='';
  if (!src) { errEl.textContent='Укажите источник'; return; }
  const boxes = [...document.querySelectorAll('.cloner-ch')];
  const picked = boxes.filter(b=>b.checked).map(b=>Number(b.value));
  const count = Math.max(1, Math.min(100, Number(document.getElementById('clonerCount').value)||10));
  const toAll = !picked.length;
  if (toAll && !boxes.length) { errEl.textContent='Нет каналов, куда клонировать'; return; }
  const n = toAll ? boxes.length : picked.length;
  const {rules, err: rulesErr} = clonerRules();
  if (rulesErr) { errEl.textContent = rulesErr; return; }
  if (rules && rules.topic_id && n !== 1) { errEl.textContent = 'Тему форума можно задать, только когда выбран один канал'; return; }
  const what = rules ? [rules.replace ? `замен: ${rules.replace.length}` : '', rules.link ? 'свои ссылки' : '',
    rules.skip_links ? 'без постов со ссылками' : '', rules.topic_id ? `в тему ${rules.topic_id}` : '',
    rules.translate_to ? `перевод (${rules.translate_to})` : ''].filter(Boolean).join(', ') : '';
  // Публикация наружу необратима, а раньше это уходило в один тап без вопроса.
  const ok = await askConfirm(
    `${rules ? 'Скопировать' : 'Переслать'} ${count} ${plural(count,'пост','поста','постов')} из ${src} в ${n} ${plural(n,'ваш канал','ваших канала','ваших каналов')}?`
    + (rules ? ` Правила: ${what}.` : '')
    + (toAll ? ' Отмечено ничего не было, поэтому уйдёт во все.' : '')
    + ' Отменить публикацию в канале будет нельзя.');
  if (!ok) return;
  try {
    // «Во все» — это ОТСУТСТВИЕ списка: пустой список сервер отбивает как
    // пустой выбор, иначе любой сбой выбора становился бы публикацией во все.
    const _cl = {source:src, msg_count:count};
    if (!toAll) _cl.channel_ids = picked;
    if (rules) { _cl.rules = rules; _cl.mode = 'copy'; }
    await api('/api/miniapp/content_cloner/submit',{method:'POST',body:JSON.stringify(_cl)});
    toast('✅ Операция клонирования запущена');
    document.getElementById('clonerSrc').value='';
    boxes.forEach(b=>{b.checked=false;});
    loadClonerHistory();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Content Mesh ────────────────────────────────────────────────
// Для ждущего репоста время в БУДУЩЕМ, и ago() показывал «только что».
function _meshWhen(iso) {
  const t = iso ? new Date(iso).getTime() : 0;
  if (!t) return 'время не задано';
  const diff = Math.round((t - Date.now()) / 60000);
  if (diff <= 0) return 'вот-вот уйдёт';
  if (diff < 60) return 'уйдёт через ' + diff + ' ' + plural(diff,'минуту','минуты','минут');
  const h = Math.round(diff/60);
  return 'уйдёт через ' + h + ' ' + plural(h,'час','часа','часов');
}

// Очередь репостов (mesh_queue) с самого начала хранит, что ушло, что ждёт и
// что упало с текстом ошибки. Экран показывал из этого одно число.
// Чипы «ждут · ушли · с ошибкой» считали всю очередь, а список под ними был
// последними тридцатью записями по времени: при сорока восьми ошибках среди
// тысяч отправок в списке не было ни одной, и узнать, почему репост не дошёл,
// было негде. Поэтому чип стал дверью в срез очереди, а список говорит, сколько
// в срезе всего.
async function openMeshDetail(meshId, status) {
  push('s-meshdetail');
  loadMeshDetail(meshId, status);
}

async function loadMeshDetail(meshId, status) {
  const st = ['pending','sent','error'].includes(status) ? status : '';
  txt('mdBody',_spinnerHtml);
  try {
    const d = await api(`/api/miniapp/content_mesh/${meshId}`
      + (st ? '?status=' + encodeURIComponent(st) : ''));
    // То же, что у канала и призрака: без самой сетки экран писал «задержка
    // undefined минут». Состояние допускалось кодом — значит оно возможно.
    if (!d.mesh) {
      txt('mdBody', empty('🕸','Сетка не открылась',
        'Сервер не вернул данные сетки. Обновите список и попробуйте снова'));
      return;
    }
    const m = d.mesh||{};
    const q = d.queue||{};
    const targets = d.targets||[];
    const recent = d.recent||[];
    txt('mdTitle','🕸 '+(m.name||'Сеть контента'));
    let h = `<div style="padding:12px 16px">
      <div class="li"><div class="li-body">
        <div class="li-name">${m.enabled?'🟢 Работает':'🔴 Выключена'}</div>
        <div class="li-sub wrap">Источник ${esc(m.source_channel||'не указан')} · задержка ${m.delay_minutes} ${plural(m.delay_minutes,'минута','минуты','минут')}${m.append_text?' · подпись «'+esc(String(m.append_text).slice(0,60))+'»':''}</div>
      </div></div>
      <div style="display:flex;gap:8px;margin:10px 0;flex-wrap:wrap">
        ${_meshChip(meshId, st, 'pending', q.pending||0, 'ждут', '')}
        ${_meshChip(meshId, st, 'sent', q.sent||0, 'ушли', '')}
        ${_meshChip(meshId, st, 'error', q.error||0, 'с ошибкой', (q.error||0)?'var(--red)':'')}
      </div>
      <div style="display:flex;gap:8px;margin-bottom:12px">
        <button class="btn ${m.enabled?'btn-s':'btn-p'}" style="flex:1" onclick="toggleMeshFrom(${meshId})">${m.enabled?'⏸ Выключить':'▶️ Включить'}</button>
        <button class="btn btn-s" style="flex:1" onclick="editMesh(${meshId})">⚙️ Настроить</button>
      </div>
      <div class="sec">Куда репостим (${targets.length})</div>`;
    if (!targets.length) {
      h += empty('🎯','Получателей нет',
        'Пока не задан ни один канал-получатель, сеть читает источник впустую.',
        {label:'+ Добавить канал', fn:`openMeshTargets(${meshId},'${escJs(m.name||'')}')`});
    } else {
      h += '<div class="lst">' + targets.map(t=>`
        <div class="li"><div class="li-body">
          <div class="li-name">${t.enabled?'📡':'⏸'} ${esc(t.target_channel)}</div>
          <div class="li-sub wrap">${t.enabled?'получает репосты':'на паузе — репосты сюда не идут'}</div>
        </div>
        <div class="row-right" style="display:flex;gap:6px">
          <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="toggleMeshTarget(${t.id},${meshId})">${t.enabled?'Пауза':'Включить'}</button>
          <span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Убрать канал" onclick="deleteMeshTargetFrom(${t.id},${meshId}, this)">🗑</span>
        </div></div>`).join('') + '</div>';
      h += `<div style="padding:8px 0"><button class="btn btn-s" style="width:100%" onclick="openMeshTargets(${meshId},'${escJs(m.name||'')}')">+ Добавить канал-получатель</button></div>`;
    }
    h += `<div class="sec" style="margin-top:8px">${st?esc(MESH_Q_RU[st]||st)+' — записи очереди':'Последние репосты'}${
      st?` · <span style="color:var(--accent);cursor:pointer" onclick="loadMeshDetail(${meshId})" role="button" tabindex="0">показать все</span>`:''}</div>`;
    if (!recent.length) {
      h += st
        ? empty('🕐','В этом срезе записей нет',
            'Нажмите «показать все» — и список снова покажет всю очередь.')
        : empty('🕐','Репостов ещё не было',
            m.enabled ? 'Сеть ждёт новый пост в источнике — как появится, он встанет в очередь.'
                      : 'Сеть выключена, поэтому ничего не репостится.');
    } else {
      h += '<div class="lst">' + recent.map(r=>`
        <div class="li"><div class="li-body">
          <div class="li-name">${esc(MESH_Q_RU[r.status]||r.status)} → ${esc(r.target_channel||'канал удалён')}</div>
          <div class="li-sub wrap">Пост №${r.source_msg_id}${r.error_msg?' · '+esc(String(r.error_msg).slice(0,120)):''} · ${r.status==='pending'?_meshWhen(r.scheduled_at):ago(r.sent_at||r.scheduled_at)}</div>
        </div></div>`).join('') + '</div>';
      h += anCap(recent.length, d.recent_total, 'запись', 'записи', 'записей');
    }
    h += `<div style="padding:12px 0"><button class="btn btn-d" style="width:100%" onclick="deleteMesh(${meshId}, this)">🗑 Удалить сеть</button></div></div>`;
    txt('mdBody', h);
  } catch(e) { txt('mdBody', errHtml(errRu(e), `loadMeshDetail(${Number(meshId)},'${st}')`)); }
}

// Чип очереди — дверь в срез по состоянию. Нажатый чип подсвечен и ведёт
// обратно ко всей очереди, иначе из среза было бы не выйти.
function _meshChip(meshId, cur, key, val, label, color) {
  const on = cur === key;
  return `<div class="kpi-chip" style="cursor:pointer${on?';outline:2px solid var(--accent)':''}" role="button" tabindex="0"
    onclick="loadMeshDetail(${meshId}${on?'':`,'${key}'`})">
    <div class="kpi-chip-val"${color?` style="color:${color}"`:''}>${num(val)}</div>
    <div class="kpi-chip-lbl">${label}${on?' ·':''}</div></div>`;
}

async function toggleMeshFrom(meshId) {
  try {
    const r = await api(`/api/miniapp/content_mesh/${meshId}/toggle`,{method:'PUT'});
    toast(r.enabled?'🟢 Сеть включена':'🔴 Сеть выключена');
    openMeshDetail(meshId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleMeshTarget(targetId, meshId) {
  try {
    const r = await api(`/api/miniapp/content_mesh/target/${targetId}/toggle`,{method:'PUT'});
    toast(r.enabled?'📡 Канал снова получает репосты':'⏸ Канал на паузе');
    openMeshDetail(meshId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteMeshTargetFrom(targetId, meshId, el) {
  if (!await confirmDelete('Убрать канал из сети', el)) return;
  try {
    await api(`/api/miniapp/content_mesh/target/${targetId}`,{method:'DELETE'});
    openMeshDetail(meshId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function editMesh(meshId) {
  try {
    const d = await api(`/api/miniapp/content_mesh/${meshId}`);
    const m = d.mesh||{};
    const name = await askPrompt('Название сети', {value: m.name||''});
    if (name === null) return;
    const delay = await askPrompt('Задержка репоста, минут (1–1440)',
      {value: String(m.delay_minutes||30), type:'number'});
    if (delay === null) return;
    const append = await askPrompt('Подпись в конце поста (пусто — без подписи)',
      {value: m.append_text||''});
    if (append === null) return;
    await api(`/api/miniapp/content_mesh/${meshId}`, {method:'PUT', body:JSON.stringify({
      name: String(name), delay_minutes: Number(delay)||30, append_text: String(append),
    })});
    toast('✅ Настройки сохранены');
    openMeshDetail(meshId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteMesh(meshId, el) {
  if (!await confirmDelete('Удалить сеть контента', el)) return;
  try {
    await api(`/api/miniapp/content_mesh/${meshId}`, {method:'DELETE'});
    toast('🗑 Сеть удалена');
    back();
    openContentMesh();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function toggleMesh(meshId, btn) {
  btn.disabled=true;
  try {
    const r = await api(`/api/miniapp/content_mesh/${meshId}/toggle`,{method:'PUT'});
    toast(r.enabled?'🟢 Меш включён':'🔴 Меш выключен');
    openContentMesh();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

function openMeshTargets(meshId, meshName) {
  MT_MESH_ID = meshId;
  document.getElementById('mt-mesh-name').textContent = meshName||('#'+meshId);
  document.getElementById('mt-input').value='';
  showModal('mo-mesh-targets');
  loadMeshTargets();
}

async function loadMeshTargets() {
  const el = document.getElementById('mt-list');
  el.innerHTML = _spinnerHtml;
  try {
    const d = await api(`/api/miniapp/content_mesh/${MT_MESH_ID}/targets`);
    const t = d.targets||[];
    if (!t.length) { el.innerHTML = empty('🎯','Получателей нет','Добавьте канал выше — без получателей сеть ничего не репостит'); return; }
    el.innerHTML = t.map(x=>`
      <div class="row">
        <div class="row-ico" style="background:var(--bg-purple-16)">${x.enabled?'📡':'⏸'}</div>
        <div class="row-body"><div class="row-name">${esc(x.target_channel)}</div></div>
        <div class="row-right"><span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить цель" onclick="deleteMeshTarget(${x.id}, this)">🗑</span></div>
      </div>`).join('');
  } catch(e){ el.innerHTML = errHtml(errRu(e), 'loadMeshTargets()'); }
}

async function addMeshTarget() {
  const v = document.getElementById('mt-input').value.trim();
  if (!v) { toast('❗ Введите канал-цель'); return; }
  try {
    await api(`/api/miniapp/content_mesh/${MT_MESH_ID}/target`,{method:'POST',body:JSON.stringify({target_channel:v})});
    document.getElementById('mt-input').value='';
    toast('✅ Цель добавлена');
    loadMeshTargets();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function deleteMeshTarget(targetId, _el) {
  if (!await confirmDelete('Убрать цель из сети контента', _el)) return;
  try {
    await api(`/api/miniapp/content_mesh/target/${targetId}`,{method:'DELETE'});
    loadMeshTargets();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openMeshModal() {
  accPickerSearchBox('mc-account', _meshLoadAccs);
  showModal('mo-mesh');
  _meshLoadAccs('');
}

async function _meshLoadAccs(q) {
  const el = document.getElementById('mc-account');
  el.innerHTML = '<option value="">— без аккаунта —</option>';
  try {
    const r = await accPickerLoad('', q);
    r.accs.forEach(a => {
      const opt = document.createElement('option');
      opt.value = a.id;
      opt.textContent = (a.first_name||a.phone)+' ('+(a.phone||'')+')'
      el.appendChild(opt);
    });
    accPickerSetNote('mc-account', accPickerNote(r));
  } catch(e) {
    el.innerHTML = '<option value="">— без аккаунта —</option>'
      + '<option value="" disabled>⚠️ Аккаунты не загрузились</option>';
    accPickerSetNote('mc-account', '⚠️ ' + errRu(e,'Аккаунты не загрузились'));
  }
}

async function submitMeshCreate() {
  const errEl = document.getElementById('mc-err');
  errEl.textContent = '';
  const name = document.getElementById('mc-name').value.trim();
  const source_channel = document.getElementById('mc-src').value.trim() || null;
  const source_account_id = document.getElementById('mc-account').value || null;
  const delay_minutes = parseInt(document.getElementById('mc-delay').value)||30;
  const append_text = document.getElementById('mc-append').value.trim() || null;
  if (!name) { errEl.textContent='Введите название'; return; }
  try {
    await api('/api/miniapp/content_mesh',{method:'POST',body:JSON.stringify({
      name, source_channel, source_account_id, delay_minutes, append_text
    })});
    closeModal('mo-mesh');
    toast('✅ Content Mesh создана');
    openContentMesh();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Narrative Engine ────────────────────────────────────────────
async function openNarrativeMore() { NARR_OFFSET = NARR_ROWS.length; await openNarrative(true); }

async function openNarrative(keep) {
  if (!keep) { NARR_ROWS = []; NARR_OFFSET = 0; push('s-narrative'); }
  if (!keep) txt('narrativeList', _spinnerHtml);
  try {
    const d = await api('/api/miniapp/narrative?limit=30&offset='+NARR_OFFSET);
    const _page = listOf(d,'items');
    NARR_ROWS = NARR_OFFSET ? NARR_ROWS.concat(_page) : _page;
    const rows = NARR_ROWS;
    const narrTotal = totalOf(d, rows);
    if (!rows.length) { txt('narrativeList', empty('📖','Кампаний нет','Нажмите + Создать', {label:'📖 Создать кампанию', fn:'openNarrativeModal()'})); return; }
    const typeLabel = {trend:'📈 Тренд',launch:'🚀 Запуск',awareness:'💡 Осведомлённость',counter:'⚔️ Контр'};
    const statusCls = {draft:'b-gy',active:'b-gr',paused:'b-or',completed:'b-bl',cancelled:'b-gy'};
    txt('narrativeList', rows.map(r => `
      <div class="row tap" onclick="openNarrativeDetail(${r.id},'${escJs(r.topic)}')">
        <div class="row-body">
          <div class="row-name">${esc(r.topic)}</div>
          <div class="row-val">${typeLabel[r.campaign_type]||r.campaign_type||'—'} · ${r.spread_hours||0}ч</div>
          <div class="row-val">Постов: ${r.posts_published||0}/${r.posts_total||0} · <span class="badge ${statusCls[r.status]||'b-gy'}">${stb(r.status)[1]}</span></div>
          <div class="row-val" style="color:var(--hint)">${ago(r.created_at)}</div>
        </div>
        <div class="row-right chev">›</div>
      </div>
    `).join('') + moreBtn(rows.length, narrTotal, 'openNarrativeMore()'));
    // Плитка называет ВСЁ число кампаний, а не длину показанной страницы.
    document.getElementById('m-narr-val').textContent = num(narrTotal)+' кампаний';
  } catch(e) { txt('narrativeList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openNarrative', keep)})); }
}

async function openNarrativeDetail(cid, topic) {
  push('s-narrativedetail');
  document.getElementById('narr-name').textContent = topic||'Кампания';
  txt('narr-body', _spinnerHtml);
  try {
    const d = await api(`/api/miniapp/narrative/${cid}?limit=50&offset=0`);
    const c = d.campaign;
    _NARRD_CID = cid;
    _NARRD_POSTS = d.posts||[];
    _NARRD_PAGE = d.page||null;
    const posts = _NARRD_POSTS;
    const typeLabel = {trend:'📈 Тренд',launch:'🚀 Запуск',awareness:'💡 Осведомлённость',counter:'⚔️ Контр'};
    let html = `
      <div class="lst" style="margin:12px 16px 0">
        <div class="row"><div class="row-body"><div class="row-name">Тип</div><div class="row-val">${typeLabel[c.campaign_type]||c.campaign_type}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Статус</div><div class="row-val">${stb(c.status)[1]}</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Время распределения</div><div class="row-val">${c.spread_hours||0}ч</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Прогресс</div><div class="row-val">${c.posts_published||0}/${c.posts_total||0} постов</div></div></div>
        <div class="row"><div class="row-body"><div class="row-name">Послание</div><div class="row-val">${esc(c.core_message)}</div></div></div>
      </div>
      ${(c.status==='active'||c.status==='running'||c.status==='paused'||c.status==='draft')?`<div class="actions" style="padding:8px 16px 0">
        ${c.status==='draft' ? ''
          : c.status==='paused'
          ? `<button class="btn btn-g" onclick="resumeNarrative(${c.id})">▶ Возобновить</button>`
          : `<button class="btn btn-o" onclick="pauseNarrative(${c.id})">⏸ Пауза</button>`}
        <button class="btn btn-d" onclick="cancelNarrative(${c.id}, ${Math.max(0, Number(c.posts_total||0) - Number(c.posts_published||0))})">✕ Отменить кампанию</button>
      </div>`:''}
      <div class="sec" style="margin-top:8px">Посты (${num(totalOf(_NARRD_PAGE, posts))})</div>
      <div id="narrPosts"></div>
    `;
    txt('narr-body', html);
    narrPostsRender();
  } catch(e) { txt('narr-body', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openNarrativeDetail', cid, topic)})); }
}

// Посты кампании листаются. Было жёсткое LIMIT 50: у кампании на три месяца
// посты за пятидесятым не показывались, а подпись «Посты (50)» выдавала это
// за всё их число. Теперь число берётся из конверта страницы, а не из длины
// отданного куска.
function narrPostsRender() {
  const box = document.getElementById('narrPosts');
  if (!box) return;
  if (!_NARRD_POSTS.length) { box.innerHTML = empty('📭','Постов нет','Кампания ещё не разложила посты по каналам и времени'); return; }
  const anglE = {news:'📰',expert:'🎓',story:'📖',stats:'📊',opinion:'💬',question:'❓'};
  box.innerHTML = '<div class="lst" style="margin:0 16px">'
    + _NARRD_POSTS.map(p => {
        const [cls,lbl]=stb(p.status);
        return `<div class="row"><div class="row-body">
            <div class="row-name">${anglE[p.angle]||'•'} ${esc(p.channel_username)} · ${esc(p.angle||'—')}</div>
            <div class="row-val"><span class="badge ${cls}">${lbl}</span> · ${p.published_at?ago(p.published_at):ago(p.scheduled_at)}</div>
          </div></div>`;
      }).join('')
    + '</div>'
    + UI.more({shown: _NARRD_POSTS.length, total: _NARRD_PAGE ? _NARRD_PAGE.total : null,
               maybeMore: !!(_NARRD_PAGE && _NARRD_PAGE.has_more), fn: 'narrPostsMore',
               allLabel: 'Показаны все посты кампании'});
}

async function narrPostsMore() {
  try {
    const d = await api(`/api/miniapp/narrative/${_NARRD_CID}?limit=50&offset=` + _NARRD_POSTS.length);
    _NARRD_POSTS = _NARRD_POSTS.concat(d.posts || []);
    _NARRD_PAGE = d.page || null;
    narrPostsRender();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить посты')); }
}

async function pauseNarrative(cid) {
  try {
    await api(`/api/miniapp/narrative/${cid}/pause`, {method:'POST'});
    toast('⏸ Кампания приостановлена');
    openNarrativeDetail(cid, document.getElementById('narr-name')?.textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function resumeNarrative(cid) {
  try {
    await api(`/api/miniapp/narrative/${cid}/resume`, {method:'POST'});
    toast('▶ Кампания возобновлена');
    openNarrativeDetail(cid, document.getElementById('narr-name')?.textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openNarrativeModal() {
  NC_CHANNELS_SELECTED = new Set();
  txt('nc-selcount', 'Выбрано: 0 каналов');
  txt('nc-channels', _spinnerHtml);
  showModal('mo-narrative');
  try {
    const d = await api('/api/miniapp/channels');
    const chs = d.channels||[];
    if (!chs.length) { txt('nc-channels', empty('📢','Нет каналов','Создайте канал в фабрике — тогда его можно добавить в связку',{label:'📡 Фабрика каналов',fn:'openChannelFactory()'})); return; }
    txt('nc-channels', chs.map(c=>`
      <div class="row tap" onclick="toggleNcChannel(${c.id})">
        <div class="row-ico" id="ncc-${c.id}" style="background:var(--bg-blue-16)">📢</div>
        <div class="row-body">
          <div class="row-name">${esc(c.title||c.username||c.id)}</div>
          <div class="row-val">${c.username?'@'+esc(c.username):''}</div>
        </div>
      </div>
    `).join(''));
  } catch(e) {
    txt('nc-channels', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('openNarrativeModal')}));
  }
}

function toggleNcChannel(id) {
  const ico = document.getElementById('ncc-'+id);
  if (NC_CHANNELS_SELECTED.has(id)) {
    NC_CHANNELS_SELECTED.delete(id);
    if (ico) { ico.textContent='📢'; ico.style.background='rgba(96,165,250,.16)'; }
  } else {
    NC_CHANNELS_SELECTED.add(id);
    if (ico) { ico.textContent='✅'; ico.style.background='rgba(52,211,153,.16)'; }
  }
  txt('nc-selcount', `Выбрано: ${NC_CHANNELS_SELECTED.size} ${plural(NC_CHANNELS_SELECTED.size,'канал','канала','каналов')}`);
}

async function submitNarrativeCreate() {
  const errEl = document.getElementById('nc-err');
  errEl.textContent = '';
  const topic = document.getElementById('nc-topic').value.trim();
  const core_message = document.getElementById('nc-message').value.trim();
  const campaign_type = document.getElementById('nc-type').value;
  const spread_hours = parseInt(document.getElementById('nc-hours').value)||4;
  if (!topic) { errEl.textContent='Введите тему'; return; }
  if (!core_message) { errEl.textContent='Введите послание'; return; }
  if (NC_CHANNELS_SELECTED.size===0) { errEl.textContent='Выберите хотя бы один канал'; return; }
  try {
    await api('/api/miniapp/narrative',{method:'POST',body:JSON.stringify({
      topic, core_message, campaign_type, spread_hours, channel_ids:[...NC_CHANNELS_SELECTED]
    })});
    closeModal('mo-narrative');
    toast('✅ Нарратив-кампания запущена');
    openNarrative();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Self Promo ──────────────────────────────────────────────────
function copySpRefLink() {
  const url = refLink();
  if (!url) { toast('⚠️ Username бота не определён'); return; }
  copyToClipboard(url, '✅ Ссылка скопирована!');
}

function showSelfPromoText(id) {
  const r = (_SP_ROWS||[]).find(x => x.id === id);
  if (!r) return;
  // Показ, а не вопрос: showInfo даёт одну кнопку «ОК», askConfirm дал бы
  // «Отмена/ОК» там, где отменять нечего.
  showInfo((r.title ? r.title + '\n\n' : '') + (r.content || '—'));
}

async function toggleSelfPromo(id,btn) {
  btn.disabled=true;
  try {
    const r = await api(`/api/miniapp/self_promo/${id}/toggle`,{method:'PUT'});
    toast(r.active?'✅ Шаблон включён':'🔴 Шаблон выключен');
    openSelfPromo();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

// Рассылка в личные сообщения необратима и банооопасна, а подтверждение
// спрашивало «запустить рассылку?» не называя ни одного числа: владелец не
// знал ни скольким людям уйдёт, ни с каких ботов. Размер аудитории продукт
// считает сам — но уже ПОСЛЕ запуска, в исполнителе. Спрашиваем до.
async function launchSelfPromo(id,btn) {
  btn.disabled=true; btn.textContent='…';
  let aud = null;
  try { aud = await api('/api/miniapp/self_promo/audience'); }
  catch(_) { /* не узнали размер — спросим без числа, но честно скажем об этом */ }
  btn.disabled=false; btn.textContent='▶ Разослать';
  let msg;
  // Числа здесь — точные, без сокращений num(): «1,0К людям» в подтверждении
  // необратимой рассылки скрывает ровно то, ради чего его показывают.
  if (aud && aud.people) {
    msg = `Разослать ${exactNum(aud.will_send)} ${plural(aud.will_send,'человеку','людям','людям')}`
        + (aud.bots ? `, подписанным на ${exactNum(aud.bots)} ${plural(aud.bots,'вашего бота','ваших ботов','ваших ботов')}` : '')
        + '?\n\nСообщение придёт им в личку от имени бота. Отозвать рассылку нельзя.'
        + (aud.people > aud.cap ? `\n\nВсего подписчиков ${exactNum(aud.people)}, за один запуск уйдёт не больше ${exactNum(aud.cap)}.` : '');
  } else if (aud) {
    msg = 'Подписчиков у ваших ботов сейчас нет — рассылать некому. Всё равно поставить в очередь?';
  } else {
    msg = 'Не удалось посчитать, скольким людям уйдёт рассылка. Запустить всё равно?\n\nСообщение придёт подписчикам ваших ботов в личку. Отозвать рассылку нельзя.';
  }
  if (!await askConfirm(msg)) return;
  btn.disabled=true; btn.textContent='…';
  try {
    const r = await api(`/api/miniapp/self_promo/${id}/launch`,{method:'POST'});
    toast(r.recipients ? `🚀 Рассылка запущена: ${exactNum(r.recipients)} ${plural(r.recipients,'получатель','получателя','получателей')}`
                       : '🚀 Рассылка запущена');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { btn.disabled=false; btn.textContent='▶ Разослать'; }
}

// ── Node Modal ──────────────────────────────────────────────────
function openNodeModal() {
  document.getElementById('nodeChatId').value = '';
  document.getElementById('nodeName').value = '';
  document.getElementById('nodeType').value = 'workspace';
  document.getElementById('nodeErr').textContent = '';
  showModal('mo-node');
}

async function submitNodeCreate() {
  const tg_chat_id = document.getElementById('nodeChatId').value.trim();
  const name = document.getElementById('nodeName').value.trim();
  const node_type = document.getElementById('nodeType').value;
  const errEl = document.getElementById('nodeErr');
  const btn = document.getElementById('nodeBtn');
  errEl.textContent = '';
  if (!tg_chat_id) { errEl.textContent = 'Введите Chat ID'; return; }
  if (!name) { errEl.textContent = 'Введите название'; return; }
  btn.disabled = true; btn.textContent = 'Сохраняем...';
  try {
    await api('/api/miniapp/node', {method:'POST', body:JSON.stringify({tg_chat_id: parseInt(tg_chat_id), name, node_type})});
    toast('✅ Нода добавлена');
    closeModal('mo-node');
    openNodes();
  } catch(e) { errEl.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = '➕ Добавить ноду'; }
}

// Выключатель ноды. У рабочего пространства была ровно одна кнопка — 🗑,
// стирающая запись насовсем, хотя экран уже рисует кружок 🟢/⚫ и считает
// «активных»: обратимое выключение жило только в боте.
function nodeActBtn(n) {
  const on = n && n.is_active;
  return '<button class="icon-btn sm" aria-label="' + (on ? 'Выключить узел' : 'Включить узел')
    + '" title="' + (on ? 'Выключить узел' : 'Включить узел')
    + '" onclick="nodeActSet(' + Number(n.id) + ',' + (on ? 'false' : 'true') + ')">'
    + (on ? '⏸' : '▶️') + '</button>';
}

async function nodeActSet(nodeId, active) {
  if (!active && !await askConfirm('Выключить узел? Топики и переписка останутся на месте. '
      + 'Включить обратно можно в любой момент — это не удаление.')) return;
  try {
    const r = await api('/api/miniapp/node/' + Number(nodeId) + '/active',
      {method:'POST', body: JSON.stringify({active: !!active})});
    toast(r.message || 'Готово');
    openNodes();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить состояние узла')); }
}

async function deleteNode(nodeId, _el) {
  if (!await confirmDelete('Удалить ноду', _el)) return;
  try {
    await api('/api/miniapp/node/'+nodeId, {method:'DELETE'});
    toast('🗑 Нода удалена');
    openNodes();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── CRM Contact Modal ───────────────────────────────────────────
function openCrmContactModal() {
  ['crmFirstName','crmLastName','crmUsername','crmTgId','crmPhone','crmTags'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('crmContactErr').textContent = '';
  showModal('mo-crm-contact');
}

async function submitCrmContactCreate() {
  const first_name = document.getElementById('crmFirstName').value.trim();
  const last_name = document.getElementById('crmLastName').value.trim();
  const username = document.getElementById('crmUsername').value.trim().replace(/^@/, '');
  const tg_id_raw = document.getElementById('crmTgId').value.trim();
  const phone = document.getElementById('crmPhone').value.trim();
  const tags_raw = document.getElementById('crmTags').value.trim();
  const errEl = document.getElementById('crmContactErr');
  const btn = document.getElementById('crmContactBtn');
  errEl.textContent = '';
  if (!first_name) { errEl.textContent = 'Введите имя'; return; }
  const body = {first_name};
  if (last_name) body.last_name = last_name;
  if (username) body.username = username;
  if (tg_id_raw) body.tg_user_id = parseInt(tg_id_raw);
  if (phone) body.phone = phone;
  if (tags_raw) body.tags = tags_raw.split(',').map(t=>t.trim()).filter(Boolean);
  btn.disabled = true; btn.textContent = 'Сохраняем...';
  try {
    const r = await api('/api/miniapp/crm/contact', {method:'POST', body:JSON.stringify(body)});
    toast('✅ Контакт добавлен');
    closeModal('mo-crm-contact');
    loadCRM(false, true);
    // Сразу карточка нового клиента: этап, сумма и напоминание ставятся там
    // же, без поиска только что добавленного человека в списке.
    if (r?.id) openCrmClient(''+r.id);
  } catch(e) { errEl.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = '➕ Добавить контакт'; }
}

// ── Self Promo Create Modal ─────────────────────────────────────
function openSelfPromoCreateModal() {
  document.getElementById('spStyle').value = 'direct';
  document.getElementById('spTitle').value = '';
  document.getElementById('spContent').value = '';
  document.getElementById('spCtaText').value = '';
  document.getElementById('spCtaUrl').value = '';
  document.getElementById('spAddRef').checked = true;
  document.getElementById('spCreateErr').textContent = '';
  showModal('mo-self-promo');
}

async function submitSelfPromoCreate() {
  const style = document.getElementById('spStyle').value;
  const title = document.getElementById('spTitle').value.trim();
  const content = document.getElementById('spContent').value.trim();
  const cta_text = document.getElementById('spCtaText').value.trim();
  const cta_url = document.getElementById('spCtaUrl').value.trim();
  const errEl = document.getElementById('spCreateErr');
  const btn = document.getElementById('spCreateBtn');
  errEl.textContent = '';
  if (!title) { errEl.textContent = 'Введите заголовок'; return; }
  if (!content) { errEl.textContent = 'Введите текст сообщения'; return; }
  btn.disabled = true; btn.textContent = 'Сохраняем...';
  try {
    // Реферальная ссылка — выбор владельца, а не умолчание исполнителя.
    // Экран не слал этот флаг вовсе, поэтому мини-апп записывал шаблону
    // `add_referral=false`, а исполнитель всё равно подставлял ссылку: столбец
    // существовал, его уважал только бот, и выбор, сделанный в боте, в
    // мини-аппе молча переворачивался.
    const add_referral = !!document.getElementById('spAddRef')?.checked;
    await api('/api/miniapp/self_promo/template', {method:'POST', body:JSON.stringify({style, title, content, cta_text, cta_url, add_referral})});
    toast('✅ Шаблон создан');
    closeModal('mo-self-promo');
    openSelfPromo();
  } catch(e) { errEl.textContent = errRu(e); }
  finally { btn.disabled = false; btn.textContent = '📣 Создать шаблон'; }
}

async function deleteSelfPromoTemplate(id, _el) {
  if (!await confirmDelete('Удалить шаблон', _el)) return;
  try {
    await api('/api/miniapp/self_promo/'+id, {method:'DELETE'});
    toast('🗑 Шаблон удалён');
    openSelfPromo();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Semantic Memory ─────────────────────────────────────────────
// Поиск по парку ботов — на сервере: список отсортирован по числу фактов, и
// отбор по загруженной странице нашёл бы только то, что уже видно.
function semSearch() {
  clearTimeout(_semQT);
  _semQT = setTimeout(() => {
    // id поля — semBotQ, а не semQ: semQ занят поиском ФАКТОВ на соседнем
    // экране, и getElementById отдаёт первый в документе.
    const el = document.getElementById('semBotQ');
    SEM_Q = el ? el.value.trim() : '';
    openSemanticMemory();
  }, 300);
}

function semClearQ() {
  const el = document.getElementById('semBotQ'); if (el) el.value = '';
  SEM_Q = ''; openSemanticMemory();
}

function renderSemSettings(botId) {
  const r = SEM_BOTS.get(Number(botId));
  if (!r) { txt('semSettings', ''); return; }
  const on = r.enabled !== false, ex = r.auto_extract_facts !== false;
  const days = Number(r.max_history_days || 90);
  const opts = [7, 30, 90, 180, 365];
  if (!opts.includes(days)) opts.push(days);
  txt('semSettings', `<div class="card" style="font-size:var(--fs-md);line-height:1.5">
    <div style="font-weight:600;margin-bottom:6px">⚙️ Настройки памяти</div>
    <label class="chk-row" style="display:flex;gap:8px;align-items:flex-start;margin:6px 0;cursor:pointer">
      <input type="checkbox" ${on?'checked':''} onchange="saveSemSettings({enabled:this.checked}, this)" style="margin-top:2px">
      <span><b>Память включена</b><br><span style="color:var(--hint)">Бот записывает диалоги и учитывает их в ИИ-ответах. Выключите — новые сообщения не запоминаются, а то, что уже есть, бот перестаёт использовать.</span></span>
    </label>
    <label class="chk-row" style="display:flex;gap:8px;align-items:flex-start;margin:6px 0;cursor:pointer">
      <input type="checkbox" ${ex?'checked':''} ${on?'':'disabled'} onchange="saveSemSettings({auto_extract_facts:this.checked}, this)" style="margin-top:2px">
      <span><b>Сам выделять факты</b><br><span style="color:var(--hint)">ИИ выписывает из переписки имя, город, интересы, цели — на первом сообщении человека и дальше раз в четыре реплики. Факты, которые вы поправили сами, он не трогает.</span></span>
    </label>
    <div style="display:flex;gap:8px;align-items:center;margin-top:6px">
      <span>Хранить переписку</span>
      <select class="sel" style="flex:0 0 auto;width:auto" onchange="saveSemSettings({max_history_days:Number(this.value)}, this)">
        ${opts.sort((a,b)=>a-b).map(d=>`<option value="${d}" ${d===days?'selected':''}>${d} ${plural(d,'день','дня','дней')}</option>`).join('')}
      </select>
    </div>
    <div style="color:var(--hint);font-size:var(--fs-sm);margin-top:4px">Сообщения старше срока удаляются из базы, факты остаются, пока вы их не сотрёте.</div>
  </div>`);
}

async function saveSemSettings(patch, el) {
  if (!_SEMF_ARGS) return;
  const botId = _SEMF_ARGS[0];
  if (el) el.disabled = true;
  try {
    const r = await api(`/api/miniapp/semantic_memory/${botId}/settings`, {method:'PUT', body: JSON.stringify(patch)});
    const cur = SEM_BOTS.get(Number(botId)) || {bot_id: botId};
    SEM_BOTS.set(Number(botId), Object.assign(cur, {enabled: r.enabled, auto_extract_facts: r.auto_extract_facts, max_history_days: r.max_history_days}));
    toast('✅ Настройки памяти сохранены');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  renderSemSettings(botId);
}

function semSearchSoon() { clearTimeout(_semQTimer); _semQTimer = setTimeout(() => { SEMF_ROWS = []; SEMF_OFFSET = 0; retrySemFacts(); }, 350); }

async function openSemFactsMore() {
  if (!_SEMF_ARGS) return;
  SEMF_OFFSET = SEMF_ROWS.length;
  await openSemFacts(_SEMF_ARGS[0], _SEMF_ARGS[1], true);
}

function retrySemFacts() {
  if (_SEMF_ARGS) openSemFacts(_SEMF_ARGS[0], _SEMF_ARGS[1], true);
}

async function openSemFacts(botId, botName, keep) {
  _SEMF_ARGS = [botId, botName];
  if (!keep) {
    SEMF_ROWS = []; SEMF_OFFSET = 0;
    push('s-semfacts');
    document.getElementById('semfacts-name').textContent = botName + ' — память';
    const qEl = document.getElementById('semQ'); if (qEl) qEl.value = '';
    txt('semfactsList', _spinnerHtml);
  }
  renderSemSettings(botId);
  const q = ((document.getElementById('semQ')||{}).value || '').trim();
  try {
    const d = await api(`/api/miniapp/semantic_memory/${botId}?limit=100&offset=${SEMF_OFFSET}&q=${encodeURIComponent(q)}`);
    const _page = listOf(d,'items');
    SEMF_ROWS = SEMF_OFFSET ? SEMF_ROWS.concat(_page) : _page;
    const rows = SEMF_ROWS;
    const semTotal = totalOf(d, rows);
    if (!rows.length) {
      if (q) { txt('semfactsList', empty('🔎','Никого не нашлось','Поиск идёт по имени, @username и тексту фактов')); return; }
      txt('semfactsList', empty('🧬','Бот ещё ничего не запомнил',
      'Факты о собеседнике извлекаются из переписки: имя, город, интересы, что человек хотел купить. Они появятся, когда с ботом начнут разговаривать.')); return;
    }
    // Map, а не объект: у объекта ключи-числа браузер сортирует по возрастанию,
    // и порядок «свежие факты сверху», который задаёт запрос, терялся —
    // собеседники выстраивались по номеру.
    const byUser = new Map();
    rows.forEach(r => {
      if (!byUser.has(r.user_id)) byUser.set(r.user_id, []);
      byUser.get(r.user_id).push(r);
    });
    txt('semfactsList', [...byUser.entries()].map(([uid2, facts]) => {
      const f0 = facts[0]||{};
      const who = f0.name || (f0.username ? '@'+f0.username : '');
      return `<div class="li tap" onclick="openSemPerson(${Number(uid2)})">
        <div class="row-ico" style="background:var(--bg-purple-16)">👤</div>
        <div class="li-body">
          <div class="li-name">${who ? esc(who) : 'Собеседник без имени'}${f0.name && f0.username ? ' · @'+esc(f0.username) : ''}</div>
          ${facts.map(f=>`<div class="li-sub wrap"><span style="color:var(--hint)">${esc(semFactRu(f.fact_key))}${f.by_owner?' ✍️':''}:</span> ${esc(f.fact_value)}</div>`).join('')}
        </div>
        <button class="btn btn-s" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm);background:var(--bg-red-18);color:var(--red)" onclick="event.stopPropagation();forgetSemUser(${Number(uid2)},${facts.length},this)">Забыть</button>
      </div>`;
    }).join('') + moreBtn(rows.length, semTotal, 'openSemFactsMore()'));
  } catch(e) { txt('semfactsList', errHtml(errRu(e), 'retrySemFacts()')); }
}

function semFactRu(k) { return SEM_FACT_RU[String(k||'').toLowerCase()] || (k || '—'); }

// Бот хранит имя, город, боли и цели живого человека. Стереть это умел только
// Telegram-бот (semantic_memory_hub) — в приложении кнопки не было.
async function forgetSemUser(userId, factCount, el) {
  if (!_SEMF_ARGS) return;
  const botId = _SEMF_ARGS[0];
  const note = `Сотрутся ${factCount} ${plural(factCount,'факт','факта','фактов')}`
    + ' и вся переписка, которую бот о нём помнит. Вернуть нельзя.';
  if (!await confirmDelete('Забыть собеседника', el, note)) return;
  try {
    const r = await api(`/api/miniapp/semantic_memory/${botId}/user/${userId}`, {method:'DELETE'});
    toast(`🗑 Забыто: ${num(r.facts||0)} ${plural(r.facts||0,'факт','факта','фактов')}`);
    // Перерисовка НА МЕСТЕ после удаления: список читается с начала, иначе при
    // нажатом «Показать ещё» страница по старому смещению доклеилась бы к уже
    // показанным строкам — и забытый собеседник остался бы на экране.
    SEMF_ROWS = []; SEMF_OFFSET = 0;
    openSemFacts(_SEMF_ARGS[0], _SEMF_ARGS[1], true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openSemPerson(userId, inPlace) {
  if (!_SEMF_ARGS) return;
  const botId = _SEMF_ARGS[0];
  SEMP_USER = Number(userId);
  if (!inPlace) {
    push('s-semperson');
    txt('sempersonBody', _spinnerHtml);
  }
  try {
    const d = await api(`/api/miniapp/semantic_memory/${botId}/user/${SEMP_USER}?limit=60`);
    SEMP_DATA = d;
    const who = d.name || (d.username ? '@'+d.username : 'Собеседник без имени');
    document.getElementById('sempersonName').textContent = who;
    const known = new Set((d.facts||[]).map(f => f.fact_key));
    const keyOpts = Object.keys(SEM_FACT_RU).map(k =>
      `<option value="${k}">${esc(SEM_FACT_RU[k])}${known.has(k)?' (заменить)':''}</option>`).join('');
    const facts = (d.facts||[]).map(f => `
      <div class="li">
        <div class="li-body">
          <div class="li-sub" style="color:var(--hint)">${esc(semFactRu(f.fact_key))} · ${f.by_owner?'✍️ записали вы':'🤖 выделил ИИ'}</div>
          <div class="li-name wrap" style="font-weight:400">${esc(f.fact_value)}</div>
        </div>
        <div style="display:flex;gap:4px">
          <button class="icon-btn sm" onclick="editSemFact('${escJs(f.fact_key)}')" aria-label="Изменить" title="Изменить">✏️</button>
          <button class="icon-btn sm danger" onclick="deleteSemFact('${escJs(f.fact_key)}', this)" aria-label="Удалить факт" title="Удалить факт">🗑</button>
        </div>
      </div>`).join('') || '<div class="hint" style="padding:10px">Фактов пока нет — добавьте свой ниже или дождитесь, пока ИИ выделит их из переписки.</div>';
    const hist = (d.history||[]).slice().reverse().map(h => `
      <div style="display:flex;justify-content:${h.role==='user'?'flex-start':'flex-end'};margin:4px 0">
        <div style="max-width:85%;padding:7px 10px;border-radius:12px;font-size:var(--fs-md);white-space:pre-wrap;word-break:break-word;background:${h.role==='user'?'var(--bg-input)':'var(--bg-purple-16)'}">
          ${esc(h.text)}<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:2px">${h.role==='user'?'Собеседник':'Бот'} · ${h.created_at?dt(h.created_at, {day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):''}</div>
        </div>
      </div>`).join('');
    const shown = (d.history||[]).length, total = Number(d.messages_total||0);
    txt('sempersonBody', `
      ${d.username?`<div class="hint" style="padding:0 2px 8px">@${esc(d.username)} · ID ${SEMP_USER}</div>`:''}
      <div class="sec">Что бот знает</div>
      <div class="lst">${facts}</div>
      <div class="card" style="margin-top:8px">
        <div style="font-weight:600;font-size:var(--fs-md);margin-bottom:6px">➕ Добавить или поправить факт</div>
        <select id="sempKey" class="sel" style="margin-bottom:6px">${keyOpts}</select>
        <textarea id="sempVal" rows="2" maxlength="2000" placeholder="Например: постоянный клиент, предпочитает доставку вечером" style="width:100%;resize:vertical;padding:8px;border-radius:var(--radius);border:1.5px solid var(--border-input);background:var(--bg-input);color:var(--text);font-size:var(--fs-base)"></textarea>
        <button class="btn btn-p" id="sempSave" style="width:100%;margin-top:6px" onclick="saveSemFact()">💾 Сохранить факт</button>
        <div class="hint" style="font-size:var(--fs-sm);padding-top:4px">Бот увидит это в следующем ответе этому человеку.</div>
      </div>
      <div class="sec">Переписка${total?` · ${num(shown)} из ${num(total)}`:''}</div>
      ${hist || '<div class="hint" style="padding:10px">Переписки в памяти нет: она пишется, когда бот отвечает через ИИ, и удаляется по сроку хранения.</div>'}
      <button class="btn btn-s" style="width:100%;margin-top:12px;background:var(--bg-red-18);color:var(--red)" onclick="forgetSemPerson(this)">🗑 Забыть этого собеседника</button>`);
  } catch(e) { txt('sempersonBody', errHtml(errRu(e), `openSemPerson(${SEMP_USER}, true)`)); }
}

function editSemFact(key) {
  const f = ((SEMP_DATA||{}).facts||[]).find(x => x.fact_key === key);
  const sel = document.getElementById('sempKey'), ta = document.getElementById('sempVal');
  if (!sel || !ta) return;
  sel.value = key; ta.value = f ? f.fact_value : ''; ta.focus();
}

async function saveSemFact() {
  if (!_SEMF_ARGS || !SEMP_USER) return;
  const key = document.getElementById('sempKey').value;
  const value = document.getElementById('sempVal').value.trim();
  if (!value) { toast('Заполните значение'); return; }
  const btn = document.getElementById('sempSave'); btn.disabled = true;
  try {
    await api(`/api/miniapp/semantic_memory/${_SEMF_ARGS[0]}/user/${SEMP_USER}/fact`, {method:'PUT', body: JSON.stringify({key, value})});
    toast('✅ Факт сохранён');
    SEMF_ROWS = []; SEMF_OFFSET = 0;
    openSemPerson(SEMP_USER, true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled = false; }
}

async function deleteSemFact(key, el) {
  if (!_SEMF_ARGS || !SEMP_USER) return;
  if (!await confirmDelete('Удалить факт «'+semFactRu(key)+'»', el)) return;
  try {
    await api(`/api/miniapp/semantic_memory/${_SEMF_ARGS[0]}/user/${SEMP_USER}/fact/${encodeURIComponent(key)}`, {method:'DELETE'});
    toast('🗑 Факт удалён');
    openSemPerson(SEMP_USER, true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function forgetSemPerson(el) {
  if (!_SEMF_ARGS || !SEMP_USER) return;
  const n = ((SEMP_DATA||{}).facts||[]).length;
  const note = `Сотрутся ${n} ${plural(n,'факт','факта','фактов')}`
    + ' и вся переписка, которую бот о нём помнит. Вернуть нельзя.';
  if (!await confirmDelete('Забыть собеседника', el, note)) return;
  try {
    await api(`/api/miniapp/semantic_memory/${_SEMF_ARGS[0]}/user/${SEMP_USER}`, {method:'DELETE'});
    toast('🗑 Собеседник забыт');
    back();
    SEMF_ROWS = []; SEMF_OFFSET = 0;
    openSemFacts(_SEMF_ARGS[0], _SEMF_ARGS[1], true);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Audience DNA ────────────────────────────────────────────────
// Советы приходят из движка с HTML-разметкой (<b>…</b>) — их шлёт бот с
// parse_mode. Экран экранировал всё подряд, и владелец читал «<b>Лучшее время
// публикации:</b>» прямо в тексте. Экранируем, а потом возвращаем только <b>.
function _dnaRecHtml(text) {
  return esc(String(text || '')).replace(/&lt;(\/?b)&gt;/g, '<$1>');
}

function _renderDnaProfile(d) {
  if (!d.computed) {
    return empty('📭','ДНК аудитории ещё не вычислена',
      'Разбор смотрит, когда ваши подписчики активны, какие темы им заходят и сколько из них засыпает. Нажмите — посчитаю по текущей аудитории.',
      {label:'🔄 Рассчитать ДНК', fn:'recomputeDna()'});
  }
  const er = d.avg_engagement_rate ? d.avg_engagement_rate.toFixed(1).replace('.',',')+'%' : 'нет данных';
  const risk = d.churn_risk_pct||0;
  const riskE = risk>40?'🔴':risk>20?'🟡':'🟢';
  const hours = (d.peak_hours||[]);
  const peaksH = hours.map(h=>h+':00').join(', ')||'нет данных';
  const peaksD = (d.peak_days||[]).join(', ')||'нет данных';
  const topics = (d.top_topics||[]);
  const types = (d.best_content_types||[]).join(', ')||'нет данных';
  const recs = (d.recommendations||[]);
  const bid = Number(d.bot_id||_dnaDetailBotId||0);
  // Раньше это была стена фактов без единого действия. Теперь каждая строка,
  // из которой есть что сделать, — кнопка.
  let h = `<div class="li${hours.length?' tap':''}"${hours.length?` onclick="dnaBcastAtPeak(${hours[0]})" role="button" tabindex="0"`:''}>
      <div class="li-body"><div class="li-name">⏰ Пик активности: ${esc(peaksH)}</div>
        <div class="li-sub wrap">${esc(peaksD)}${hours.length?' · нажмите, чтобы запланировать рассылку на пиковый час':''}</div></div>${hours.length?'<span class="chev">›</span>':''}</div>
    <div class="li${risk>0?' tap':''}"${risk>0?' onclick="dnaReactivate()" role="button" tabindex="0"':''}>
      <div class="li-body"><div class="li-name">${riskE} Засыпают: ${risk.toFixed(0)}% аудитории</div>
        <div class="li-sub wrap">Не заходили 14 дней и больше${risk>0?' · нажмите, чтобы написать именно им':''}</div></div>${risk>0?'<span class="chev">›</span>':''}</div>
    <div class="li"><div class="li-body"><div class="li-name">📈 Вовлечённость: ${esc(er)}</div>
      <div class="li-sub wrap">Лучшие форматы: ${esc(types)}</div></div></div>
    <div class="li${topics.length?' tap':''}"${topics.length?` onclick="copyToClipboard('${escJs(topics.join(', '))}','🏷️ Темы скопированы')" role="button" tabindex="0"`:''}>
      <div class="li-body"><div class="li-name">🏷️ Темы аудитории</div>
        <div class="li-sub wrap">${esc(topics.join(', ')||'нет данных')}${topics.length?' · нажмите, чтобы скопировать':''}</div></div></div>
    <div class="li${bid?' tap':''}"${bid?` onclick="openBot(${bid})" role="button" tabindex="0"`:''}>
      <div class="li-body"><div class="li-name">👥 Проанализировано: ${num(d.total_users_analyzed||0)}</div>
        <div class="li-sub wrap">Обновлено ${ago(d.computed_at)}${bid?' · открыть бота':''}</div></div>${bid?'<span class="chev">›</span>':''}</div>`;
  if (recs.length) {
    h += '<div class="sec">💡 Что с этим делать</div><div class="li"><div class="li-body">'
      + recs.map(r=>`<div class="li-sub wrap" style="margin-bottom:4px">${_dnaRecHtml(r)}</div>`).join('')
      + '</div></div>';
  }
  return h;
}

// Рассылка в пиковый час: в форме есть только фиксированные «через N часов»,
// поэтому нужную задержку досыпаем отдельным пунктом и выбираем её.
function dnaBcastAtPeak(hour) {
  const now = new Date();
  let mins = Math.round((hour - now.getUTCHours()) * 60 - now.getUTCMinutes());
  while (mins <= 0) mins += 1440;
  openBcastForBot(_dnaDetailBotId, _dnaBotName || ('Бот #'+_dnaDetailBotId), 0);
  const sc = document.getElementById('bcastSchedule');
  if (sc) {
    const hrs = Math.floor(mins/60), rest = mins%60;
    const label = `⏰ В пик активности (${hour}:00 UTC, через ${hrs} ч ${rest} мин)`;
    let opt = document.getElementById('bcastSchedulePeak');
    if (!opt) { opt = document.createElement('option'); opt.id = 'bcastSchedulePeak'; sc.appendChild(opt); }
    opt.value = String(mins); opt.textContent = label;
    sc.value = String(mins);
  }
  toast('⏰ Рассылка запланирована на пиковый час — осталось написать текст');
}

// Реактивация спящих: тот самый совет из ДНК, теперь с готовым сегментом.
function dnaReactivate() {
  openBcastForBot(_dnaDetailBotId, _dnaBotName || ('Бот #'+_dnaDetailBotId), 0);
  const sg = document.getElementById('bcastSegment');
  if (sg) { sg.value = 'inactive_14d'; updateBcastRecip(); }
  toast('😴 Выбраны спящие подписчики — напишите, чем их вернуть');
}

async function openDnaDetail(botId, botName) {
  _dnaDetailBotId = botId;
  _dnaBotName = botName || '';
  push('s-dna-detail');
  document.getElementById('dnaDetail-name').textContent = '🧬 ' + botName;
  txt('dnaDetailBody', _spinnerHtml);
  try {
    const d = await api(`/api/miniapp/audience_dna/${botId}/profile`);
    txt('dnaDetailBody', _renderDnaProfile(d));
  } catch(e) {
    txt('dnaDetailBody', errHtml(errRu(e), `openDnaDetail(${Number(botId)},'${esc(String(botName||''))}')`));
  }
}

async function recomputeDna() {
  if (!_dnaDetailBotId) return;
  const btn = document.getElementById('dnaRecomputeBtn');
  btn.disabled = true; const oldTxt = btn.textContent; btn.textContent = '⏳ Считаю…';
  txt('dnaDetailBody', _spinnerHtml);
  try {
    const d = await api(`/api/miniapp/audience_dna/${_dnaDetailBotId}/compute`, {method:'POST'});
    txt('dnaDetailBody', _renderDnaProfile(d));
    toast('✅ ДНК обновлён');
  } catch(e) {
    txt('dnaDetailBody', errHtml(errRu(e), 'recomputeDna()'));
    toast('⚠️ '+errRu(e,'Ошибка'));
  } finally {
    btn.disabled = false; btn.textContent = oldTxt;
  }
}

// ── Global Search ───────────────────────────────────────────────
async function submitGlobalSearch(){
  const q=(document.getElementById('gsQuery').value||'').trim();
  const el=document.getElementById('gsResults');
  if(!q){ el.innerHTML='<div class="hint" style="padding:12px">Введите запрос</div>'; return; }
  el.innerHTML=_spinnerHtml;
  try{
    const d=await api('/api/miniapp/global_search',{method:'POST',body:JSON.stringify({query:q,limit:30})});
    const rows=d.results||[];
    if(!rows.length){ el.innerHTML=empty('🔍','Ничего не найдено','Попробуйте другой запрос'); return; }
    const ico={channel:'📢',group:'👥',bot:'🤖',user:'👤'};
    el.innerHTML=rows.map(r=>{
      const badges=(r.verified?' ✅':'')+(r.scam?' ⚠️скам':'');
      const un=r.username?`<span style="opacity:.6">@${esc(r.username)}</span>`:'<span style="opacity:.4">без username</span>';
      const cnt=r.participants!=null?` · ${num(r.participants)}`:'';
      const link=r.username?`https://t.me/${esc(r.username)}`:'';
      const open=link?`onclick="tg?.openTelegramLink?tg.openTelegramLink('${escJs(link)}'):window.open('${escJs(link)}')"`:'';
      return `<div class="row" style="cursor:${link?'pointer':'default'}" ${open}>
        <div style="font-size:20px;margin-right:8px">${ico[r.type]||'•'}</div>
        <div style="flex:1;min-width:0">
          <div style="font-weight:600">${esc(r.title||'—')}${badges}</div>
          <div style="font-size:var(--fs-sm)">${un} · ${esc(objRu(r.type))}${cnt}</div>
        </div></div>`;
    }).join('');
  }catch(e){ el.innerHTML=empty('⚠️','Ошибка',errRu(e)||'Ошибка', {label:'↺ Повторить',fn:retryCall('submitGlobalSearch')}); }
}

// Поиск потерянного контакта: имя профиля + начало @username → фоновая операция
// (нативный поиск + перебор @начало+цифры). Результат — в отчёте операции.
async function submitFindContact(){
  const name=(document.getElementById('fcName').value||'').trim();
  const prefix=(document.getElementById('fcPrefix').value||'').replace(/^@/,'').trim();
  const digits=parseInt(document.getElementById('fcDigits').value||'3',10);
  const err=document.getElementById('fcErr'); const btn=document.getElementById('fcBtn');
  err.textContent='';
  if(!name){ err.textContent='Укажите имя профиля'; return; }
  if(!prefix){ err.textContent='Укажите начало @username'; return; }
  if(!/^[A-Za-z][A-Za-z0-9_]{3,30}$/.test(prefix)){ err.textContent='Начало @username: латиница/цифры/_, от 4 символов, не с цифры'; return; }
  btn.disabled=true; const _t=btn.textContent; btn.textContent='Запускаю…';
  try{
    const d=await api('/api/miniapp/find_contact',{method:'POST',body:JSON.stringify({name,username_prefix:prefix,digits})});
    toast('🔎 Поиск запущен (операция #'+(d.op_id||'?')+') — результат в «Отчётах»');
    if(typeof openOpDetail==='function' && d.op_id){ openOpDetail(d.op_id); }
  }catch(e){ err.textContent=errRu(e,'Ошибка запуска'); }
  finally{ btn.disabled=false; btn.textContent=_t; }
}

// ── Auto Funnels ────────────────────────────────────────────────
async function toggleAutoFunnel(fid, btn) {
  btn.disabled=true;
  try {
    const r = await api(`/api/miniapp/auto_funnel/${fid}/toggle`,{method:'PUT'});
    toast(r.enabled?'🟢 Воронка включена':'🔴 Воронка выключена');
    openAutoFunnels();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

// ── Люди за числом воронки ──────────────────────────────────────
function openFunnelPeople(kind, fid, title, qs) {
  push('s-funnelppl');
  _FPPL = {kind: kind, fid: Number(fid), title: title || '', qs: qs || ''};
  txt('fppl-title', title || '');
  loadFunnelPeople(100);
}

async function loadFunnelPeople(limit) {
  if (!_FPPL) return;
  const cap = Math.max(1, Math.min(Number(limit)||100, 500));
  txt('fpplBody',_spinnerHtml);
  const base = _FPPL.kind === 'auto'
    ? `/api/miniapp/auto_funnel/${_FPPL.fid}/people`
    : `/api/miniapp/funnel/${_FPPL.fid}/people`;
  try {
    const d = await api(base + '?' + (_FPPL.qs ? _FPPL.qs + '&' : '') + 'limit=' + cap);
    const rows = d.items||[];
    const total = Number(d.total||rows.length);
    if (!rows.length) {
      txt('fpplBody', empty('👥','В этом срезе никого нет',
        'Либо число устарело, либо люди уже сдвинулись на другой шаг. Вернитесь и откройте воронку заново.'));
      return;
    }
    let note = anCap(rows.length, total, 'человек', 'человека', 'человек');
    if (total > rows.length && cap < 500) {
      note += `<button class="btn btn-s" style="width:100%;margin:0 0 8px" onclick="loadFunnelPeople(500)">⬇️ Догрузить до 500</button>`;
    }
    txt('fpplBody', note + '<div class="lst">' + rows.map(r=>{
      const who = r.name ? esc(r.name)+(r.username?' · @'+esc(r.username):'')
                : (r.username ? '@'+esc(r.username) : 'Пользователь '+esc(r.user_id));
      const parts = [];
      if (r.status) parts.push(esc(_FPPL_STATUS[r.status]||r.status));
      parts.push('шаг ' + num(r.step||0));
      if (r.fail_count) parts.push('сбоев: ' + num(r.fail_count));
      if (r.next_send_at) parts.push('следующее ' + esc(ago(r.next_send_at)));
      else if (r.completed) parts.push('дошёл до конца');
      else if (r.dropped) parts.push('сошёл');
      return `<div class="li tap" onclick="copyToClipboard('${Number(r.user_id)}','📋 Номер скопирован')" role="button" tabindex="0">
        <div class="row-body"><div class="row-name">${who}</div>
          <div class="li-sub wrap">${parts.join(' · ')}</div></div>
        <span class="chev">›</span></div>`;
    }).join('') + '</div>'
      + `<button class="btn btn-s" style="width:100%;margin:8px 0" onclick="fpplCopyIds()">📋 Скопировать номера (${num(rows.length)}${
          total > rows.length ? ' из ' + num(total) : ''})</button>`);
    _FPPL_ROWS = rows;
  } catch(e) { txt('fpplBody', errHtml(errRu(e), `loadFunnelPeople(${cap})`)); }
}

function fpplCopyIds() {
  if (!_FPPL_ROWS.length) return;
  copyToClipboard(_FPPL_ROWS.map(r=>String(r.user_id)).join('\n'),
    '📋 Скопировано номеров: ' + _FPPL_ROWS.length);
}

async function openFunnelSteps(fid, fname) {
  push('s-afsteps');
  _AF_CUR = fid;
  document.getElementById('afsteps-name').textContent = fname||'Воронка';
  txt('afsteps-body', _spinnerHtml);
  try {
    const d = await api(`/api/miniapp/auto_funnel/${fid}`);
    const f = d.funnel;
    const steps = d.steps||[];
    const runs = d.runs||{};
    const st = runs.by_status||{};
    const wait = runs.waiting_on_step||{};
    let html = `
      <div class="lst" style="margin:12px 16px 0">
        <div class="li tap" onclick="openBot(${Number(f.bot_id||0)})" role="button" tabindex="0"><div class="li-body">
          <div class="li-name">${esc(f.bot_name||f.bot_username||'Бот')}</div>
          <div class="li-sub wrap">${esc(AF_SEG_RU[f.target_segment]||f.target_segment||'')} · ${f.enabled?'🟢 воронка работает':'🔴 воронка выключена'}</div>
        </div><span class="chev">›</span></div>
      </div>
      <div class="sec" style="margin-top:8px">Кто сейчас в воронке</div>`;
    if (!runs.total) {
      // Подсказка здесь ВРАЛА: «люди попадают в воронку сами». Сами они не
      // попадают — `auto_funnel_runs` заполняет ровно один путь, запуск по
      // срезу, и его единственная дверь жила в боте. То есть воронка,
      // собранная в приложении, не отправляла ничего и никогда.
      html += `<div class="hint" style="padding:0 16px 8px">Пока никто. Люди не попадают в воронку сами — её нужно запустить по срезу подписчиков бота; повторный запуск безопасен, тех, кто уже идёт, он не трогает.</div>`;
    } else {
      const _fp = (q, t) => `openFunnelPeople('auto',${fid},'${esc(t)}','${q}')`;
      html += `<div style="display:flex;gap:8px;padding:0 16px 8px;flex-wrap:wrap">
        <div class="kpi-chip" style="cursor:pointer" role="button" tabindex="0" onclick="${_fp('status=active','Идут по воронке')}"><div class="kpi-chip-val">${num(st.active||0)}</div><div class="kpi-chip-lbl">идут ›</div></div>
        <div class="kpi-chip" style="cursor:pointer" role="button" tabindex="0" onclick="${_fp('status=completed','Дошли до конца')}"><div class="kpi-chip-val">${num(st.completed||0)}</div><div class="kpi-chip-lbl">дошли до конца ›</div></div>
        <div class="kpi-chip" style="cursor:pointer" role="button" tabindex="0" onclick="${_fp('status=lost','Сошли с воронки')}"><div class="kpi-chip-val">${num((st.stopped||0)+(st.error||0))}</div><div class="kpi-chip-lbl">сошли ›</div></div>
      </div>`;
    }
    html += `<div class="sec">Шаги воронки (${steps.length})</div>`;
    if (!steps.length) {
      html += empty('📭','Шагов нет',
        'Шаг — это сообщение, которое уйдёт человеку через заданное время после попадания в воронку. Без шагов воронка ничего не отправит.',
        {label:'+ Добавить первый шаг', fn:`afStepAdd(${fid})`});
    } else {
      html += '<div class="lst" style="margin:0 16px">';
      steps.forEach(s2 => {
        const here = wait[String(s2.step_num)]||0;
        html += `
          <div class="li tap" onclick="afStepEdit(${fid},${s2.id})" role="button" tabindex="0">
            <div class="row-ico" style="background:var(--bg-blue-16);font-size:16px;font-weight:700">${s2.step_num}</div>
            <div class="li-body">
              <div class="li-name">Шаг ${s2.step_num} · через ${s2.delay_hours} ${plural(s2.delay_hours,'час','часа','часов')}</div>
              <div class="li-sub wrap">${esc((s2.message_text||'').slice(0,110))}${(s2.message_text||'').length>110?'…':''}</div>
              ${s2.button_text?`<div class="li-sub wrap" style="color:var(--accent)">🔘 ${esc(s2.button_text)}</div>`:''}
              ${here?`<div class="li-sub wrap" style="color:var(--accent);cursor:pointer" role="button" tabindex="0" onclick="event.stopPropagation();openFunnelPeople('auto',${fid},'Ждут шага ${s2.step_num}','status=active&step=${s2.step_num}')">⏳ ждут этого шага: ${num(here)} ›</div>`:''}
            </div><span class="chev">›</span>
          </div>`;
      });
      html += '</div>';
      html += `<div style="padding:12px 16px"><button class="btn btn-p" style="width:100%" onclick="afStepAdd(${fid})">+ Добавить шаг</button></div>`;
    }
    // Запуск по срезу: до этого воронку в приложении можно было собрать, но
    // не включить. Срезы и их подписи приходят с сервером (d.segments).
    AF_LAUNCH_SEG = (d.segments || []);
    if (steps.length) {
      html += `<div style="padding:0 16px 14px"><button class="btn btn-s" style="width:100%" onclick="afLaunch(${fid})">🚀 Поставить в воронку подписчиков</button>
        <div class="hint" style="margin-top:6px">Добавит в воронку всех из выбранного среза, кто в ней ещё не идёт.</div></div>`;
    }
    txt('afsteps-body', html);
  } catch(e) {
    txt('afsteps-body', errHtml(errRu(e), `openFunnelSteps(${Number(fid)},'${esc(String(fname||''))}')`));
  }
}

// Запуск авто-воронки по срезу подписчиков. Отчёт приходит с сервера уже
// по-русски и уже различает «в срезе никого» от «все уже идут»: раньше на
// оба случая экран бота печатал «Запущено: 0».
async function afLaunch(fid) {
  const segs = AF_LAUNCH_SEG.length ? AF_LAUNCH_SEG
    : [{value:'all', label:'Все подписчики бота'}];
  const seg = await askChoice('Кого поставить в воронку',
    segs.map(s2 => ({label: s2.label, value: s2.value})));
  if (!seg) return;
  if (!await askConfirm('Поставить этих подписчиков в воронку? Тех, кто уже идёт по ней, это не затронет.')) return;
  try {
    const r = await api(`/api/miniapp/auto_funnel/${Number(fid)}/launch`,
      {method:'POST', body: JSON.stringify({segment: seg})});
    toast(r.message || 'Готово');
    await openFunnelSteps(fid, document.getElementById('afsteps-name').textContent);
  } catch(e) { toast('❗ ' + errRu(e)); }
}

// Шаги заводились только из Telegram-бота, и экран честно отправлял туда.
// Теперь их можно добавить и поправить здесь.
async function _afStepForm(cur) {
  cur = cur || {};
  const text = await askPrompt('Текст сообщения', {value: cur.message_text||'', multiline:true});
  if (text === null) return null;
  if (!String(text).trim()) { toast('❗ Текст сообщения обязателен'); return null; }
  const delay = await askPrompt('Через сколько часов после попадания в воронку?',
    {value: String(cur.delay_hours!=null?cur.delay_hours:0), type:'number'});
  if (delay === null) return null;
  const btnText = await askPrompt('Подпись кнопки (пусто — без кнопки)', {value: cur.button_text||''});
  if (btnText === null) return null;
  let btnUrl = '';
  if (String(btnText).trim()) {
    btnUrl = await askPrompt('Ссылка кнопки', {value: cur.button_url||'', type:'url'});
    if (btnUrl === null) return null;
  }
  return {message_text: String(text), delay_hours: Number(delay)||0,
          button_text: String(btnText).trim()||null,
          button_url: String(btnUrl||'').trim()||null};
}

async function afStepAdd(fid) {
  const body = await _afStepForm(null);
  if (!body) return;
  try {
    const r = await api(`/api/miniapp/auto_funnel/${fid}/step`, {method:'POST', body:JSON.stringify(body)});
    toast(`✅ Шаг ${r.step_num||''} добавлен`);
    openFunnelSteps(fid, document.getElementById('afsteps-name').textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function afStepEdit(fid, stepId) {
  try {
    const d = await api(`/api/miniapp/auto_funnel/${fid}`);
    const cur = (d.steps||[]).find(x=>x.id===stepId);
    if (!cur) { toast('⚠️ Шаг не найден'); return; }
    const act = await askChoice(`Шаг ${cur.step_num}`, [
      {value:'edit', label:'✏️ Изменить шаг'},
      {value:'del', label:'🗑 Удалить шаг', sub:'следующие шаги сдвинутся по номерам'},
    ]);
    if (act === 'del') {
      if (!await askConfirm(`Удалить шаг ${cur.step_num}?`)) return;
      await api(`/api/miniapp/auto_funnel/${fid}/step/${stepId}`, {method:'DELETE'});
      toast('🗑 Шаг удалён');
      openFunnelSteps(fid, document.getElementById('afsteps-name').textContent);
      return;
    }
    if (act !== 'edit') return;
    const body = await _afStepForm(cur);
    if (!body) return;
    await api(`/api/miniapp/auto_funnel/${fid}/step/${stepId}`, {method:'PUT', body:JSON.stringify(body)});
    toast('✅ Шаг сохранён');
    openFunnelSteps(fid, document.getElementById('afsteps-name').textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openAutofunnelModal() {
  document.getElementById('af-name').value='';
  document.getElementById('af-msg').value='';
  document.getElementById('af-err').textContent='';
  document.getElementById('af-seg').value='all';
  const sel = document.getElementById('af-bot');
  sel.innerHTML='<option value="">Загрузка…</option>';
  showModal('mo-autofunnel');
  try {
    const bots = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const list = bots.bots||bots||[];
    sel.innerHTML=list.length?list.map(b=>`<option value="${b.bot_id}">@${esc(b.username||'')} ${esc(b.first_name||'')}</option>`).join(''):'<option value="">Нет ботов</option>';
  } catch(e) { sel.innerHTML='<option value="">Ошибка загрузки</option>'; }
}

async function submitAutofunnelCreate() {
  const name = document.getElementById('af-name').value.trim();
  const bot_id = document.getElementById('af-bot').value;
  const target_segment = document.getElementById('af-seg').value;
  const first_message = document.getElementById('af-msg').value.trim();
  const errEl = document.getElementById('af-err');
  if (!name) { errEl.textContent='Введите название'; return; }
  if (!bot_id) { errEl.textContent='Выберите бота'; return; }
  errEl.textContent='';
  try {
    await api('/api/miniapp/auto_funnel',{method:'POST',body:JSON.stringify({name,bot_id:+bot_id,target_segment,first_message:first_message||undefined})});
    toast('✅ Авто-воронка создана');
    closeModal('mo-autofunnel');
    openAutoFunnels();
  } catch(e) { errEl.textContent=errRu(e); }
}

async function deleteAutoFunnel(fid, btn) {
  if (!await confirmDelete('Удалить авто-воронку', btn)) return;
  btn.disabled=true;
  try {
    await api(`/api/miniapp/auto_funnel/${fid}`,{method:'DELETE'});
    toast('🗑 Воронка удалена');
    openAutoFunnels();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

// ── Presence Packs ──────────────────────────────────────────────
function openPresencePackModal() {
  ['pp-name','pp-desc','pp-url','pp-label'].forEach(id=>{ const el=document.getElementById(id); if(el) el.value=''; });
  const pe=document.getElementById('pp-err'); if(pe) pe.textContent='';
  showModal('mo-presence-pack');
}

async function submitPresencePackCreate() {
  const name = document.getElementById('pp-name').value.trim();
  const errEl = document.getElementById('pp-err');
  if (!name) { errEl.textContent='Введите название'; return; }
  errEl.textContent='';
  const body = {
    name,
    description: document.getElementById('pp-desc').value.trim()||undefined,
    target_url: document.getElementById('pp-url').value.trim()||undefined,
    target_label: document.getElementById('pp-label').value.trim()||undefined,
  };
  try {
    await api('/api/miniapp/presence_pack',{method:'POST',body:JSON.stringify(body)});
    toast('✅ Связка создана');
    closeModal('mo-presence-pack');
    openPresencePacks();
  } catch(e) { errEl.textContent=errRu(e); }
}

async function deletePresencePack(id, btn) {
  if (!await confirmDelete('Удалить связку', btn)) return;
  btn.disabled=true;
  try {
    await api(`/api/miniapp/presence_pack/${id}`,{method:'DELETE'});
    toast('🗑 Pack удалён');
    openPresencePacks();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

// ── Ecosystems ──────────────────────────────────────────────────
function openEcosystemModal() {
  ['eco-name','eco-desc','eco-region'].forEach(id=>{ const el=document.getElementById(id); if(el) el.value=''; });
  const et=document.getElementById('eco-type'); if(et) et.value='custom';
  const ee=document.getElementById('eco-err'); if(ee) ee.textContent='';
  showModal('mo-ecosystem');
}

async function submitEcosystemCreate() {
  const name = document.getElementById('eco-name').value.trim();
  const errEl = document.getElementById('eco-err');
  if (!name) { errEl.textContent='Введите название'; return; }
  errEl.textContent='';
  const body = {
    name,
    description: document.getElementById('eco-desc').value.trim()||undefined,
    ecosystem_type: document.getElementById('eco-type').value,
    region: document.getElementById('eco-region').value.trim()||undefined,
  };
  try {
    await api('/api/miniapp/ecosystem',{method:'POST',body:JSON.stringify(body)});
    toast('✅ Экосистема создана');
    closeModal('mo-ecosystem');
    openEcosystems();
  } catch(e) { errEl.textContent=errRu(e); }
}

async function deleteEcosystem(id, btn) {
  if (!await confirmDelete('Удалить экосистему', btn)) return;
  btn.disabled=true;
  try {
    await api(`/api/miniapp/ecosystem/${id}`,{method:'DELETE'});
    toast('🗑 Экосистема удалена');
    openEcosystems();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

// Отмена была только в боте: в приложении кампанию можно было создать,
// приостановить и возобновить — но не завершить, то есть единственным
// способом остановить её навсегда оставалась вечная пауза.
//
// Действие НЕОБРАТИМО: статус 'cancelled' обратно не поднимается, а все
// неотправленные посты снимаются с очереди. Поэтому подтверждение называет
// цену — сколько постов ещё не ушло.
async function cancelNarrative(cid, pendingN) {
  const left = Number(pendingN || 0);
  const tail = left ? ' Неотправленных постов: ' + num(left) + '.' : '';
  if (!await askConfirm('Отменить кампанию? Кампания завершится, и все '
      + 'неотправленные посты снимутся с очереди.'
      + tail + ' Вернуть её потом нельзя.')) return;
  try {
    await api(`/api/miniapp/narrative/${cid}/cancel`, {method:'POST'});
    toast('✕ Кампания отменена');
    openNarrativeDetail(cid, document.getElementById('narr-name')?.textContent);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}
