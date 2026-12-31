'use strict';
/* Жалобы и их история, парсер и операции над базами аудитории, сделки, пространства, промо, очистка аккаунтов, отчёты, шаблоны, перехват ключей, рой.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Strike ──────────────────────────────────────────────────────
async function loadOfficialReportChannels() {
  const box = document.getElementById('officialReportChannels');
  const select = document.getElementById('reportChannelCategory');
  if (!box || !select) return;
  try {
    const data = await api('/api/miniapp/report_channels');
    if (!select.options.length) {
      for (const category of data.categories) {
        const option = document.createElement('option');
        option.value = category.key;
        option.textContent = category.label;
        select.appendChild(option);
      }
    }
    box.replaceChildren();
    for (const channel of data.channels) {
      if (channel.categories.length && !channel.categories.includes(select.value)) continue;
      const row = document.createElement('div');
      row.className = 'field-note';
      const link = document.createElement('a');
      link.textContent = channel.label + (channel.kind === 'email' ? ': ' + channel.address : ' ↗');
      link.href = channel.kind === 'email' ? 'mailto:' + channel.address : channel.address;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      row.appendChild(link);
      const source = document.createElement('a');
      source.textContent = ' · Официальная инструкция';
      source.href = channel.source;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
      row.appendChild(source);
      box.appendChild(row);
    }
  } catch(e) { box.textContent = errRu(e, 'Не удалось загрузить получателей. Раскройте раздел повторно.'); }
}

// ── История жалоб: поиск, срезы, группировка по цели, разбор записи ───
function _strikeHistQuery(offset) {
  let u = '/api/miniapp/strike/history?limit=30&offset=' + (offset || 0);
  if (STRIKE_Q) u += '&q=' + encodeURIComponent(STRIKE_Q);
  if (STRIKE_STATE) u += '&state=' + encodeURIComponent(STRIKE_STATE);
  if (STRIKE_GROUP) u += '&group=1';
  return u;
}

function _strikeTakePage(hist, more) {
  const ops = (hist && hist.operations) || [];
  STRIKE_OPS = more ? STRIKE_OPS.concat(ops.filter(o => !o.in_progress)) : ops;
  if (hist && hist.targets_summary) STRIKE_TARGETS_SUM = hist.targets_summary;
  const tg = (hist && hist.targets) || [];
  STRIKE_TARGETS = more ? STRIKE_TARGETS.concat(tg) : tg;
  if (hist && hist.targets_total != null) STRIKE_TARGETS_TOTAL = Number(hist.targets_total) || 0;
  else if (!more) STRIKE_TARGETS_TOTAL = tg.length;
  STRIKE_PAGE = (hist && hist.page) || null;
}

// Каркас управления строится из JS: разметка экрана грузится при первом
// открытии мини-аппа, а этот блок нужен только тем, кто открыл жалобы.
function _strikeEnsureControls() {
  if (document.getElementById('strikeCtl')) return;
  const list = document.getElementById('strikeList');
  if (!list || !list.parentNode) return;
  const box = document.createElement('div');
  box.id = 'strikeCtl';
  box.className = 'sb-pass';   // поиск с тем же кантом 16 px, что у тела экрана
  box.innerHTML = '<input type="text" id="strikeSearch" class="inp" placeholder="🔍 Найти цель" aria-label="Поиск по истории жалоб" autocomplete="off" oninput="onStrikeSearch(this.value)" style="margin:0 0 8px">'
    + '<div class="lf-chips" id="strikeChips" role="group" aria-label="Срез истории жалоб"></div>';
  list.parentNode.insertBefore(box, list.previousElementSibling || list);
}

function _strikeRenderChips() {
  const box = document.getElementById('strikeChips');
  if (!box) return;
  const defs = [['', 'Все'], ['active', '⚔️ В работе'], ['down', '🎯 Сняты'],
                ['up', '⚠️ Цель не заблокирована'], ['unknown', '— Не проверено']];
  box.innerHTML = defs.map(([k, l]) =>
    `<span class="lf-chip${STRIKE_STATE === k && !STRIKE_GROUP ? ' on' : ''}" role="button" tabindex="0" aria-pressed="${STRIKE_STATE === k && !STRIKE_GROUP}" onclick="strikeSetState('${k}')">${l}</span>`).join('')
    + `<span class="lf-chip${STRIKE_GROUP ? ' on' : ''}" role="button" tabindex="0" aria-pressed="${STRIKE_GROUP}" onclick="strikeToggleGroup()">🗂 По целям</span>`;
}

function onStrikeSearch(v) {
  STRIKE_Q = String(v || '').trim();
  if (STRIKE_QT) clearTimeout(STRIKE_QT);
  STRIKE_QT = setTimeout(reloadStrikeList, 350);
}

function strikeSetState(k) { STRIKE_STATE = k || ''; STRIKE_GROUP = false; reloadStrikeList(); }

function strikeToggleGroup() { STRIKE_GROUP = !STRIKE_GROUP; STRIKE_STATE = ''; reloadStrikeList(); }

async function reloadStrikeList() {
  txt('strikeList', _spinnerHtml);
  try { _strikeTakePage(await api(_strikeHistQuery(0)), false); }
  catch(e) { txt('strikeList', errHtml(errRu(e), 'reloadStrikeList()')); return; }
  renderStrikeList();
}

async function loadMoreStrike() {
  const off = STRIKE_OPS.filter(o => !o.in_progress).length;
  try { _strikeTakePage(await api(_strikeHistQuery(off)), true); }
  catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); return; }
  renderStrikeList();
}

// Свод «по целям» тоже страница: без этой кнопки владелец с длинной историей
// видел сотню целей как все цели, по которым он когда-либо работал.
async function loadMoreStrikeTargets() {
  try { _strikeTakePage(await api(_strikeHistQuery(STRIKE_TARGETS.length)), true); }
  catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); return; }
  renderStrikeList();
}

function _strikeDownBadge(vs, blocked) {
  return vs === 'down' ? '<span class="badge b-gr">🎯 цель снята</span>'
    : vs === 'up' ? '<span class="badge b-or">⚠️ цель не заблокирована</span>'
    : (blocked ? '<span class="badge b-gy">заблокирован</span>' : '<span class="badge b-gy">— не проверено</span>');
}

function renderStrikeList() {
  _strikeRenderChips();
  if (STRIKE_GROUP) {
    if (!STRIKE_TARGETS.length) { txt('strikeList', empty('🗂', 'Целей не найдено', STRIKE_Q ? 'Измените поиск' : 'Жалоб пока не было')); return; }
    // Плитки считает СЕРВЕР по всем целям: сумма по загруженной странице
    // менялась бы от нажатия «показать ещё» и не отвечала бы на вопрос
    // «сколько целей я снял».
    const sm = STRIKE_TARGETS_SUM;
    const kpi = sm ? `<div style="display:flex;gap:6px;margin:0 0 10px">`
      + `<div class="kpi-mini"><div class="kpi-mini-v">${num(sm.targets)}</div><div class="kpi-mini-l">целей</div></div>`
      + `<div class="kpi-mini"><div class="kpi-mini-v">${num(sm.runs)}</div><div class="kpi-mini-l">запусков</div></div>`
      + `<div class="kpi-mini"><div class="kpi-mini-v" style="color:var(--green)">${num(sm.down)}</div><div class="kpi-mini-l">снято</div></div>`
      + `<div class="kpi-mini"><div class="kpi-mini-v" style="color:var(--orange)">${num(sm.up)}</div><div class="kpi-mini-l">стоят</div></div>`
      + `</div>` : '';
    txt('strikeList', kpi + STRIKE_TARGETS.map((t, i) => `<div class="row" style="cursor:pointer" role="button" tabindex="0" onclick="strikeOpenTarget(${i})">
        <div class="row-ico" style="background:var(--bg-red-16)">🎯</div>
        <div class="row-body"><div class="row-name">${esc(t.target)} ${_strikeDownBadge(t.verified_status)}</div>
        <div class="row-val">Запусков: ${num(t.runs)} · жалоб: ${num(t.reports)}${t.last_at ? ' · ' + ago(t.last_at) : ''}</div></div>
        <div class="row-right"><span class="chev">›</span></div></div>`).join('')
      + moreBtn(STRIKE_TARGETS.length, STRIKE_TARGETS_TOTAL, 'loadMoreStrikeTargets()'));
    return;
  }
  const ops = STRIKE_OPS;
  if (!ops.length) {
    txt('strikeList', (STRIKE_Q || STRIKE_STATE)
      ? empty('🔍', 'Ничего не найдено', 'Измените поиск или срез')
      : empty('⚔️','Жалоб пока не было', STRIKE_HAS_ACCESS ? 'Нажмите «+ Запустить» чтобы создать операцию' : 'Приобретите лицензию в боте'));
    return;
  }
  let html = ops.map((op, i) => {
    const [cls,lbl]=stb(op.status);
    if (op.in_progress) {
      const pct = op.total ? Math.round(op.processed/op.total*100) : 0;
      const bar = op.total ? `<div style="height:3px;background:var(--sep);border-radius:3px;margin-top:4px"><div style="height:3px;background:var(--red);border-radius:3px;width:${pct}%"></div></div>` : '';
      const open = op.op_id ? ` style="cursor:pointer" role="button" tabindex="0" onclick="openOpDetail(${Number(op.op_id)})"` : '';
      // Отложенный заход настойчивой эскалации — отдельная подача, не «в очереди».
      if (op.escalation) {
        const when = op.scheduled_for ? dt(op.scheduled_for) : '';
        return `<div class="row"${open}>
          <div class="row-ico" style="background:var(--bg-red-16)">🔁</div>
          <div class="row-body">
            <div class="row-name">${esc(op.label)} <span class="badge b-gy">⏳ под эскалацией</span></div>
            <div class="row-val">Заход ${num(op.escalation_round||0)+1} · следующий: ${esc(when)}</div>
          </div>
        </div>`;
      }
      return `<div class="row"${open}>
        <div class="row-ico" style="background:var(--bg-red-16)">⚔️</div>
        <div class="row-body">
          <div class="row-name">${esc(op.label)}</div>
          <div class="row-val"><span class="badge ${cls}">${lbl}</span> · ${num(op.processed)}/${num(op.total)} акк. · ${ago(op.created_at)}</div>
          ${bar}
        </div>
      </div>`;
    }
    // Завершённый страйк — РЕАЛЬНАЯ эффективность, честный статус цели и
    // одной строкой — почему не дал результата.
    const m = op.metrics||{};
    const vs = m.verified_status || (m.verified_down ? 'down' : 'unknown');
    const escBadge = m.spambot_escalation ? ' · 🤖 SpamBot-эскалация' : '';
    return `<div class="row" style="cursor:pointer" role="button" tabindex="0" onclick="openStrikeDetail(${i})">
      <div class="row-ico" style="background:var(--bg-red-16)">⚔️</div>
      <div class="row-body">
        <div class="row-name">${esc(op.label)} ${_strikeDownBadge(vs, m.blocked)}</div>
        <div class="row-val">💥 ${num(m.reports_total||0)} жалоб · ${num(m.accounts_used||0)} акк.${m.admins_reported?` · 👤 админов: ${num(m.admins_reported)}`:''}${m.network_reports?` · 🕸 сеть: ${num(m.network_reports)}`:''}${escBadge} · ${ago(op.created_at)}</div>
        ${op.why ? `<div class="row-val" style="color:var(--orange);white-space:normal">${esc(op.why)}</div>` : ''}
      </div>
      <div class="row-right"><span class="chev">›</span></div>
    </div>`;
  }).join('');
  const p = STRIKE_PAGE;
  if (p && p.has_more) html += `<div style="padding:8px"><button class="btn btn-s" style="width:100%" onclick="uxMoreGuard(this,()=>(loadMoreStrike()))">Загрузить ещё</button></div>`;
  txt('strikeList', html);
}

function strikeOpenTarget(i) {
  const t = STRIKE_TARGETS[i];
  if (!t) return;
  STRIKE_GROUP = false; STRIKE_STATE = ''; STRIKE_Q = t.target;
  const inp = document.getElementById('strikeSearch');
  if (inp) inp.value = t.target;
  reloadStrikeList();
}

// Разбор одной записи: цель, причина, векторы, исход по аккаунтам и что
// делать дальше. Окно строится тем же способом, что строка журнала операции.
function openStrikeDetail(i) {
  const op = STRIKE_OPS[i];
  if (!op || op.in_progress) return;
  const m = op.metrics || {};
  const row = (k, v) => `<div style="display:flex;justify-content:space-between;gap:10px;padding:3px 0"><span style="color:var(--hint)">${k}</span><b>${v}</b></div>`;
  const acc = [m.accounts_ok ? row('✅ Аккаунтов отработало', num(m.accounts_ok)) : '',
               m.accounts_flood ? row('⏳ Во флуд-паузе', num(m.accounts_flood)) : '',
               m.accounts_banned ? row('🚫 В бане', num(m.accounts_banned)) : '',
               m.accounts_failed ? row('❌ С ошибкой', num(m.accounts_failed)) : ''].join('');
  const sb = {sent:'отправлена', skipped:'не запускалась', error:'ошибка'}[m.spambot_state] || '—';
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal">'
    + '<div class="modal-title" style="word-break:break-word">🎯 ' + esc(op.target || 'Цель') + '</div>'
    // Две разные вещи: операция (она завершена) и цель в Telegram (снята или
    // нет). Значок «ещё активна» читался как «операция идёт», хотя все
    // аккаунты отработали, а в списке операций её нет.
    + '<div style="margin-bottom:10px"><span class="badge b-gy">Операция завершена</span> ' + _strikeDownBadge(m.verified_status, m.blocked)
    + (op.created_at ? ' <span style="font-size:var(--fs-sm);color:var(--hint)">' + esc(dt(op.created_at)) + '</span>' : '') + '</div>'
    + '<div style="font-size:var(--fs-base);max-height:55vh;overflow-y:auto">'
    + (op.reason ? row('Причина', esc(op.reason)) : '')
    + row('Всего жалоб', num(m.reports_total || 0))
    + row('На саму цель', num(m.peer_reported || 0))
    + row('На сообщения', num(m.msgs_reported || 0) + (m.msgs_fetched ? ' из ' + num(m.msgs_fetched) : ''))
    + (m.pinned_reported ? row('На закреп', num(m.pinned_reported)) : '')
    + (m.admins_reported ? row('На админов', num(m.admins_reported)) : '')
    + (m.network_reports ? row('По сети каналов', num(m.network_reports)) : '')
    + row('Аккаунтов задействовано', num(m.accounts_used || 0)) + acc
    + row('SpamBot-эскалация', sb)
    + row('Форма abuse', m.abuse_form_ok ? 'отправлена' : 'нет')
    + (m.duration_s ? row('Длительность', esc(_opDuration(m.duration_s))) : '')
    + (op.why ? '<div style="margin-top:10px;color:var(--orange);white-space:normal">' + esc(op.why) + '</div>' : '')
    // Куда ушло обращение: подробности писем лежали в базе и не читались.
    + '<div id="strikeLetters" style="margin-top:10px"></div>'
    + '</div>'
    + (STRIKE_HAS_ACCESS ? '<button class="btn btn-p" data-act="repeat" style="width:100%;margin-top:14px">↺ Повторить по этой цели</button>' : '')
    + '<button class="btn btn-s" data-act="close" style="width:100%;margin-top:8px">Закрыть</button></div>';
  const close = () => { try { bg.remove(); } catch(_) {} };
  bg.querySelector('[data-act="close"]').onclick = close;
  const rep = bg.querySelector('[data-act="repeat"]');
  if (rep) rep.onclick = () => { close(); strikeRepeat(op.target, op.reason); };
  bg.onclick = (e) => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  strikeLoadLetters(op.target, bg);
}

// Куда ушло обращение по этой цели (services/strike_engine → strike_reports).
// Подробности отправки — адреса, успех и ошибка отправителя — лежали в базе и
// не читались ничем. Формулировки скупые намеренно: отправлено — это не
// «принято» и тем более не решение модерации.
async function strikeLoadLetters(target, bg) {
  if (!target) return;
  const box = bg.querySelector('#strikeLetters');
  if (!box) return;
  let d;
  try {
    d = await api('/api/miniapp/strike/letters?target=' + encodeURIComponent(target));
  } catch (e) {
    if (bg.isConnected) box.innerHTML = '<div style="color:var(--hint);white-space:normal">'
      + esc(errRu(e, 'Подробности отправки не прочитались')) + '</div>';
    return;
  }
  if (!bg.isConnected) return;
  if (!d.found) {
    box.innerHTML = '<div style="color:var(--hint);white-space:normal">' + esc(d.note) + '</div>';
    return;
  }
  const rows = (d.letters || []).map(l =>
    '<div style="display:flex;justify-content:space-between;gap:10px;padding:3px 0">'
    + '<span style="color:var(--hint);overflow-wrap:anywhere">' + esc(l.to || l.label) + '</span>'
    + '<b style="color:' + (l.ok ? 'var(--green)' : 'var(--orange)') + '">'
    + (l.ok ? 'отправлено' : esc(l.error || 'не отправлено')) + '</b></div>').join('');
  box.innerHTML = '<div style="font-weight:600;margin-bottom:4px">Куда ушло обращение</div>'
    + (rows || '<div style="color:var(--hint)">Письма не отправлялись.</div>')
    + '<div style="display:flex;justify-content:space-between;gap:10px;padding:3px 0">'
    + '<span style="color:var(--hint)">Форма abuse</span><b>'
    + (d.form_ok ? 'отправлена' : esc(d.form_error || 'нет')) + '</b></div>'
    + '<div style="color:var(--hint);white-space:normal;margin-top:6px">' + esc(d.note) + '</div>';
}

// Повтор по той же цели: мастер открывается сразу на выборе категории, с
// подставленной целью; прежняя категория отмечается, если она ещё есть.
// Запуск — по-прежнему только после явного подтверждения в мастере.
function strikeRepeat(target, reason) {
  openStrikeModal();
  const inp = document.getElementById('strikeTargetInput');
  if (!inp) return;
  inp.value = target || '';
  strikeNextStep1();
  const cats = (_STRIKE_STATUS && _STRIKE_STATUS.categories) || [];
  const r = String(reason || '').toLowerCase();
  const c = cats.find(x => String(x.key).toLowerCase() === r || String(x.label).toLowerCase() === r);
  if (c) strikeSelectCat(c.key, c.label);
}

async function openStrike() {
  push('s-strike');
  txt('strikeList',_spinnerHtml);
  document.getElementById('strikeStats').innerHTML='';
  txt('strikeAccessBar','');
  txt('strikeHdrBtn','');
  try {
    const [hist, status] = await Promise.all([
      api(_strikeHistQuery(0)),
      api('/api/miniapp/strike/status'),
    ]);
    _STRIKE_STATUS = status;

    // Access bar
    if (status.has_access) {
      txt('strikeAccessBar', `<div class="strike-access-bar ok">
        <div class="strike-access-ico">✅</div>
        <div class="strike-access-body">
          <div class="strike-access-title">Жалобы доступны</div>
          <div class="strike-access-sub">Режим: ${esc(STRIKE_MODES[status.mode] || STRIKE_MODES.normal)} · Лицензия навсегда</div>
        </div>
      </div>`);
      txt('strikeHdrBtn', `<button class="btn btn-p" style="flex:0 0 auto;padding:7px 14px;font-size:var(--fs-md);background:var(--red);border-color:var(--red)" onclick="openStrikeModal()">+ Запустить</button>`);
    } else {
      txt('strikeAccessBar', `<div class="strike-access-bar">
        <div class="strike-access-ico">🔒</div>
        <div class="strike-access-body">
          <div class="strike-access-title">Жалобы недоступны</div>
          <div class="strike-access-sub">Нужна лицензия — её выдают по подписке</div>
        </div>
        <button class="btn btn-p" style="padding:6px 12px;font-size:var(--fs-sm);min-width:0" onclick="openBilling()">Подписка</button>
      </div>`);
    }

    // Stats — реальные метрики эффективности из завершённых страйков
    const ops = hist.operations||[];
    const doneOps = ops.filter(o=>o.status==='done');
    const running = ops.filter(o=>o.in_progress).length;
    const totalReports = doneOps.reduce((s,o)=>s+((o.metrics&&o.metrics.reports_total)||0),0);
    const downCount = doneOps.filter(o=>o.metrics&&o.metrics.verified_down).length;
    document.getElementById('strikeStats').innerHTML=`
      <div class="kpi-card"><div class="kpi-val">${ops.length}</div><div class="kpi-lbl">Операций</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:var(--green)">${doneOps.length}</div><div class="kpi-lbl">Завершено</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:var(--orange)">${running}</div><div class="kpi-lbl">В работе</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:var(--red)">${num(totalReports)}</div><div class="kpi-lbl">Жалоб</div></div>
      <div class="kpi-card"><div class="kpi-val" style="color:var(--green)">${downCount}</div><div class="kpi-lbl">Целей снято</div></div>
    `;

    STRIKE_HAS_ACCESS = !!status.has_access;
    _strikeEnsureControls();
    _strikeTakePage(hist, false);
    renderStrikeList();
  } catch(e) {
    txt('strikeList', errHtml(errRu(e), 'openStrike()'));
  }
}

function openStrikeModal() {
  if (!_STRIKE_STATUS?.has_access) { toast('✅ Нет доступа к массовым жалобам'); return; }
  _STRIKE_TARGET = '';
  _STRIKE_CAT = null;
  document.getElementById('strikeTargetInput').value = '';
  { const _w=document.getElementById('strikeWaves'); if(_w) _w.value='3'; const _m=document.getElementById('strikeMaxAcc'); if(_m) _m.value=''; }
  document.getElementById('strikeStep1').style.display = '';
  document.getElementById('strikeStep2').style.display = 'none';
  document.getElementById('strikeStep3').style.display = 'none';
  document.getElementById('strikeMTitle').textContent = '⚔️ Новые жалобы — шаг 1 из 3';
  showModal('mo-strike');
  setTimeout(()=>document.getElementById('strikeTargetInput').focus(), 200);
}

function closeStrikeModal() {
  closeModal('mo-strike');
}

function strikeNextStep1() {
  const val = (document.getElementById('strikeTargetInput').value||'').trim();
  if (!val || val.length < 3) { toast('⚠️ Введите корректный username или ссылку'); return; }
  _STRIKE_TARGET = val;
  document.getElementById('strikeTgtLabel').textContent = val;
  document.getElementById('strikeMTitle').textContent = '⚔️ Новые жалобы — шаг 2 из 3';
  const cats = _STRIKE_STATUS?.categories || [];
  const SEVER_COLOR = {CRITICAL:'var(--red)',HIGH:'var(--orange)',MEDIUM:'var(--blue)'};
  document.getElementById('strikeCatGrid').innerHTML = cats.map(c=>
    `<div class="mgmt-tile" onclick="strikeSelectCat('${escJs(c.key)}','${escJs(c.label)}')" style="border:1.5px solid transparent" id="scat-${esc(c.key)}">
      <div class="mgmt-tile-ico" style="color:${SEVER_COLOR[c.severity]||'var(--text)'}">🚨</div>
      <div class="mgmt-tile-lbl">${esc(c.label)}</div>
    </div>`
  ).join('');
  document.getElementById('strikeStep1').style.display = 'none';
  document.getElementById('strikeStep2').style.display = '';
}

function strikeSelectCat(key, label) {
  _STRIKE_CAT = {key, label};
  // Highlight selected
  document.querySelectorAll('[id^="scat-"]').forEach(el => el.style.borderColor = 'transparent');
  const el = document.getElementById(`scat-${key}`);
  if (el) el.style.borderColor = 'var(--red)';
  // Show preview
  document.getElementById('strikeMTitle').textContent = '⚔️ Новые жалобы — шаг 3 из 3';
  txt('strikePreviewBox', `
    <div class="strike-preview-row"><div class="strike-preview-lbl">🎯 Цель:</div><div class="strike-preview-val">${esc(_STRIKE_TARGET)}</div></div>
    <div class="strike-preview-row"><div class="strike-preview-lbl">⚠️ Категория:</div><div class="strike-preview-val">${esc(label)}</div></div>
    <div class="strike-preview-row"><div class="strike-preview-lbl">📡 Метод:</div><div class="strike-preview-val">Telegram Trust & Safety + юр-письма</div></div>
  `);
  // Списки выбора: владелец ВИДИТ и РЕШАЕТ, какими аккаунтами и с каких ящиков
  // бить. По умолчанию отмечено всё (прежнее поведение «все доступные»).
  strikeRenderPicks();
  // Честное предупреждение о векторе. Массовые in-app жалобы сами по себе почти
  // никогда не удаляют канал (Telegram взвешивает репутацию жалующегося, а не число
  // репортов). Реально к удалению приводит юридический вектор — письма в abuse@/
  // dmca@ Telegram + жалоба в App Store/Google Play — а он работает лишь при
  // подключённых SMTP-ящиках. Если их нет — говорим прямо ДО запуска.
  const _ev = _STRIKE_STATUS && _STRIKE_STATUS.email_vector;
  const _warnEl = document.getElementById('strikeVectorWarn');
  if (_warnEl) {
    if (_ev && _ev.configured === false) {
      _warnEl.style.display = '';
      _warnEl.innerHTML = '⚠️ <b>Юридический вектор выключен.</b> Подключены только '
        + 'массовые in-app жалобы — они <b>почти никогда не удаляют канал</b>. '
        + 'Удаление даёт письмо в abuse@/dmca@ Telegram (нужны SMTP-ящики в '
        + 'настройках массовых жалоб) + жалоба в App Store/Google Play на приложение Telegram.';
    } else if (_ev && _ev.configured === true) {
      _warnEl.style.display = '';
      _warnEl.innerHTML = '✅ Юридический вектор включён (' + (_ev.accounts||0)
        + ' SMTP). Он и решает; массовые жалобы — вспомогательные. '
        + 'Гарантировать удаление не может ни один инструмент — решение за Telegram.';
    } else {
      _warnEl.style.display = 'none';
    }
  }
  document.getElementById('strikeStep2').style.display = 'none';
  document.getElementById('strikeStep3').style.display = '';
}

// Рендер списков выбора аккаунтов флота и почтовых ящиков на шаге 3.
// Источник — _STRIKE_STATUS.fleet / .mailboxes (их отдаёт /strike/status).
function strikeRenderPicks() {
  const fleet = (_STRIKE_STATUS && _STRIKE_STATUS.fleet) || [];
  const mbx = (_STRIKE_STATUS && _STRIKE_STATUS.mailboxes) || [];
  const fEl = document.getElementById('strikeFleetPick');
  const mEl = document.getElementById('strikeMailboxPick');
  const cEl = document.getElementById('strikeFleetCount');
  if (cEl) cEl.textContent = fleet.length ? `· отмечено ${fleet.length}/${fleet.length}` : '';
  if (fEl) {
    fEl.innerHTML = fleet.length ? fleet.map(a =>
      `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 6px;cursor:pointer;border-radius:8px">
        <input type="checkbox" class="strikeFleetCb" value="${esc(String(a.id))}" checked onchange="strikeUpdateCounts()">
        <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.label||('#'+a.id))}</span>
      </label>`
    ).join('') : '<div class="field-note" style="padding:6px">Нет активных аккаунтов. Операция уйдёт только юр-письмами (если отмечен ящик).</div>';
  }
  if (mEl) {
    mEl.innerHTML = mbx.length ? mbx.map(m =>
      `<label class="chk-row" style="display:flex;align-items:center;gap:8px;padding:6px 6px;cursor:pointer;border-radius:8px">
        <input type="checkbox" class="strikeMbxCb" value="${esc(String(m.id))}" checked onchange="strikeUpdateCounts()">
        <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.email||('#'+m.id))}${m.auth_type==='oauth'?' <span style=\"color:var(--hint)\">(OAuth)</span>':''}</span>
      </label>`
    ).join('') : '<div class="field-note" style="padding:6px">Нет подключённых ящиков. Юр-вектор (письма) выключен — подключите SMTP в настройках. Без него массовые жалобы почти никогда не удаляют канал.</div>';
  }
  strikeUpdateCounts();
}

function strikePickAll(kind, on) {
  const cls = kind === 'fleet' ? '.strikeFleetCb' : '.strikeMbxCb';
  document.querySelectorAll(cls).forEach(cb => { cb.checked = !!on; });
  strikeUpdateCounts();
}

function strikeUpdateCounts() {
  const cEl = document.getElementById('strikeFleetCount');
  if (!cEl) return;
  const all = document.querySelectorAll('.strikeFleetCb').length;
  const on = document.querySelectorAll('.strikeFleetCb:checked').length;
  cEl.textContent = all ? `· отмечено ${on}/${all}` : '';
}

// Собрать отмеченные id. Пустой выбор аккаунтов при наличии аккаунтов означает
// «не выбрано ничего» — это осознанный выбор, но тогда флот не участвует; бэкенд
// примет это как legal-only, если отмечен хотя бы один ящик.
function strikeCollectPicks() {
  const acc = Array.from(document.querySelectorAll('.strikeFleetCb:checked'))
    .map(cb => parseInt(cb.value)).filter(n => !isNaN(n));
  const mbx = Array.from(document.querySelectorAll('.strikeMbxCb:checked'))
    .map(cb => parseInt(cb.value)).filter(n => !isNaN(n));
  return {account_ids: acc, mailbox_ids: mbx};
}

function strikeBackStep() {
  document.getElementById('strikeStep3').style.display = 'none';
  document.getElementById('strikeStep2').style.display = '';
  document.getElementById('strikeMTitle').textContent = '⚔️ Новые жалобы — шаг 2 из 3';
}

async function strikeLaunch() {
  if (!_STRIKE_TARGET || !_STRIKE_CAT) return;
  if (!await askConfirm('Правовое подтверждение\n\nЖалобы подаются в Telegram только на РЕАЛЬНО противоправный контент выбранной категории. Ложные массовые жалобы на легальные ресурсы — нарушение и могут навредить вашим аккаунтам.\n\nПодтверждаете, что цель содержит нарушение категории «'+(_STRIKE_CAT.label||_STRIKE_CAT.key)+'»?')) return;
  const btn = document.getElementById('strikeLaunchBtn');
  btn.disabled = true; btn.textContent = '⏳ Запуск...';
  try {
    const _waves = parseInt(document.getElementById('strikeWaves')?.value)||3;
    const _maxAccRaw = document.getElementById('strikeMaxAcc')?.value.trim();
    const _picks = strikeCollectPicks();
    // Пустой выбор И по аккаунтам, И по ящикам — операции нечем работать.
    // Говорим прямо ДО запроса, а не ловим 400 с сервера.
    if (!_picks.account_ids.length && !_picks.mailbox_ids.length) {
      toast('⚠️ Отметьте хотя бы один аккаунт или почтовый ящик');
      btn.disabled = false; btn.textContent = '⚔️ Отправить жалобы';
      return;
    }
    const _payload = {target: _STRIKE_TARGET, category: _STRIKE_CAT.key, num_waves: _waves,
                      account_ids: _picks.account_ids, mailbox_ids: _picks.mailbox_ids};
    if (_maxAccRaw) _payload.max_accounts = parseInt(_maxAccRaw);
    const _restrikeRaw = document.getElementById('strikeRestrikeH')?.value.trim();
    if (_restrikeRaw !== '' && _restrikeRaw != null) _payload.min_restrike_hours = parseInt(_restrikeRaw);
    if (document.getElementById('strikeForce')?.checked) _payload.force = true;
    if (document.getElementById('strikePersist')?.checked) _payload.persist = true;
    const d = await api('/api/miniapp/strike/launch', {
      method: 'POST',
      body: JSON.stringify(_payload),
    });
    closeStrikeModal();
    { const _mb = d.mailboxes||0;
      const _parts = [];
      if (d.accounts) _parts.push(`${d.accounts} аккаунтов`);
      if (_mb) _parts.push(`${_mb} ящиков`);
      if (d.accounts) _parts.push(`${d.num_waves||_waves} волн`);
      toast(d.accounts
        ? `✅ Жалобы пошли — ${_parts.join(', ')}`
        : `✅ Запущен юр-вектор — ${_mb} ящиков (письма abuse@/dmca@)`); }
    openStrike();
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка'));
    btn.disabled = false; btn.textContent = '⚔️ Отправить жалобы';
  }
}

function openStrikeComplaintDraft() {
  document.getElementById('mo-strike').classList.remove('show');
  const typed = document.getElementById('strikeTargetInput').value.trim();
  return openComplaints(typed || '', typed ? (_STRIKE_CAT?.key || '') : '');
}

function closeTakedownKit() { document.getElementById('mo-takedown').classList.remove('show'); }

function copyComplaintText(i) { copyText(_TAKEDOWN_TEXTS[i] || ''); }

async function openTakedownKit() {
  if (!_STRIKE_TARGET) { toast('❗ Сначала укажите цель'); return; }
  document.getElementById('mo-takedown').classList.add('show');
  const box = document.getElementById('takedownKitBody');
  box.innerHTML = _spinnerHtml;
  try {
    const q = 'target='+encodeURIComponent(_STRIKE_TARGET)
            + '&reason='+encodeURIComponent((_STRIKE_CAT&&_STRIKE_CAT.key)||'other');
    const kit = await api('/api/miniapp/strike/takedown_kit?'+q);
    // Текст жалобы в кэш, в атрибут — только индекс: JSON.stringify не
    // экранирует апостроф, а атрибут обёрнут в апострофы, поэтому любой
    // «don't» или «О'Брайен» в шаблоне рвал разметку и кнопка умирала.
    _TAKEDOWN_TEXTS = (kit.channels||[]).map(
      c => (c.subject?('Subject: '+c.subject+'\n\n'):'') + (c.body||''));
    box.innerHTML = (kit.channels||[]).map((c,i)=>{
      const link = c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener" style="color:var(--accent)">${esc(c.url)}</a>` : '<span style="color:var(--hint)">через приложение (см. инструкцию)</span>';
      const full = (c.subject?('Subject: '+c.subject+'\n\n'):'') + (c.body||'');
      return `<div style="border:1px solid var(--line,#333);border-radius:10px;padding:10px 12px;margin-bottom:10px">
        <div style="font-weight:600;margin-bottom:4px">${i+1}. ${esc(c.title)}</div>
        <div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.5;margin-bottom:6px">${esc(c.how)}</div>
        <div style="font-size:var(--fs-sm);margin-bottom:6px">🔗 ${link}</div>
        <textarea readonly style="width:100%;min-height:96px;font-size:var(--fs-xs);background:var(--bg3);color:var(--fg);border:1px solid var(--line,#333);border-radius:var(--radius);padding:8px">${esc(full)}</textarea>
        <button class="btn" style="width:100%;margin-top:6px;background:var(--bg)" onclick="copyComplaintText(${i})">📄 Скопировать текст</button>
      </div>`;
    }).join('') || '<div class="empty-inline">Нет доступных каналов</div>';
  } catch(e) {
    box.innerHTML = errHtml(errRu(e), 'openTakedownKit()');
  }
}

// ── Audience Parser ─────────────────────────────────────────────
async function openParser() {
  push('s-parser');
  // Вторая половина Парсера — документы и публикации (screens/doc_lab.js).
  if (!document.getElementById('parserDocs')) document.getElementById('parserRunsPane').parentElement.insertAdjacentHTML('afterbegin',
    '<button class="btn btn-s" id="parserDocs" onclick="openDocLab()" style="width:100%;min-height:44px;margin:4px 0">📑 Разобрать документы и публикации</button>');
  showParserTab('runs');
  loadParserRuns();
}

function showParserTab(tab) {
  document.getElementById('parserRunsPane').style.display = tab==='runs'?'':'none';
  document.getElementById('parserAudiencePane').style.display = tab==='audience'?'':'none';
  document.getElementById('parserTabRuns').className = tab==='runs'?'btn btn-p':'btn btn-s';
  document.getElementById('parserTabAudience').className = tab==='audience'?'btn btn-p':'btn btn-s';
  if (tab==='audience') loadParsedAudience('');
}

async function loadParserRunsMore() { PRUNS_OFFSET = (PARSER_RUNS||[]).length; await loadParserRuns(true); }

async function loadParserRuns(keep) {
  if (!keep) { PARSER_RUNS = []; PRUNS_OFFSET = 0; }
  if (!keep) txt('parserRunList',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/parser/runs?limit=30&offset='+PRUNS_OFFSET);
    const _page = listOf(d,'runs');
    // PARSER_RUNS — он же хранилище для «→ в рассылку», поэтому страница
    // доклеивается в него, а не в отдельный массив.
    PARSER_RUNS = PRUNS_OFFSET ? (PARSER_RUNS||[]).concat(_page) : _page;
    const runs = PARSER_RUNS;
    const prTotal = totalOf(d, runs);
    if (!runs.length) { txt('parserRunList', empty('⏱','Нет запусков','Запустите первый парсинг', {label:'▶ Запустить парсинг', fn:'openParserModal()'})); return; }
    // Причина обрыва и оговорка о полноте — целиком, отдельной строкой: раньше
    // её резало до 60 знаков, и «Список подписчиков канала Telegram…» не
    // доходил до того, что делать дальше.
    const kindRu = {members:'участники', active:'активные', comments:'комментаторы'};
    txt('parserRunList', runs.map(r=>`
      <div class="row">
        <div class="row-ico" style="background:var(--bg-yellow-16)">🔭</div>
        <div class="row-body">
          <div class="row-name">${esc(r.source)} · ${esc(kindRu[r.parse_type]||r.parse_type||'разбор')}</div>
          <div class="row-val">${stb(r.status)[1]} · найдено ${num(r.total_found)}${r.total_found?' · новых '+num(r.total_saved):''}</div>
          <div class="row-val" style="color:var(--hint)">${ago(r.started_at)}</div>
          ${r.error?`<div class="row-val" style="color:${r.status==='failed'?'var(--red)':'var(--hint)'};white-space:normal">⚠️ ${esc(r.error)}</div>`:''}
        </div>
        <div class="row-right" style="display:flex;flex-direction:column;gap:4px">
        ${r.status==='done'&&r.total_found>0?`
          <button class="btn btn-p" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="startCampaignFromParse(${r.id})">📨 В рассылку</button>
          <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="startInviteFromParse(${r.id})">➕ В инвайт</button>
          <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="showParserRunAudience(${r.id})">👥 Люди</button>`:''}
          ${r.status!=='running'&&r.status!=='pending'?`<button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="repeatParserRun(${r.id})" title="Запустить ещё раз с тем же источником">🔁 Повторить</button>`:''}
          ${r.status!=='running'&&r.status!=='pending'&&r.total_saved>0?`<button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="dropParseAudience(${r.id},${Number(r.total_saved)||0})" title="Убрать собранных этим прогоном людей из аудитории">🗑 Убрать аудиторию</button>`:''}
        </div>
      </div>
    `).join('') + moreBtn(runs.length, prTotal, 'loadParserRunsMore()'));
    // Сумма по ВСЕЙ истории приходит с сервера: посчитать её по показанной
    // странице нельзя — при 200 запусках вышла бы сумма последних тридцати.
    const savedAll = (d && d.saved_total != null)
      ? d.saved_total
      : runs.filter(r=>r.status==='done').reduce((s,r)=>s+r.total_saved,0);
    txt('m-parser-cnt', num(savedAll)+' спарсено');
  } catch(e) { txt('parserRunList', errHtml(errRu(e), 'loadParserRuns()')); }
}

// ── Операции над базами аудитории ───────────────────────────────
async function toggleAudOps() {
  const box = document.getElementById('audOpsBox');
  if (!box) return;
  if (box.style.display !== 'none') { box.style.display = 'none'; return; }
  box.style.display = '';
  box.innerHTML = _spinnerHtml;
  try {
    // Свой запрос, а не PARSER_RUNS: на экране показаны первые тридцать, а
    // собирать базу можно из любой. Берём только те, в которых есть люди —
    // пустая база в операции не значит ничего.
    const d = await api('/api/miniapp/parser/runs?limit=200');
    AUD_OPS_RUNS = listOf(d, 'runs').filter(r => r.status === 'done' && r.total_saved > 0);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e), 'toggleAudOps()');
    return;
  }
  AUD_OPS_SEL = [];
  renderAudOps();
}

function renderAudOps() {
  const box = document.getElementById('audOpsBox');
  if (!box) return;
  if (!AUD_OPS_RUNS.length) {
    box.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint)">Готовых баз с людьми пока нет — сначала разберите источник.</div>';
    return;
  }
  const rows = AUD_OPS_RUNS.map(r => {
    const i = AUD_OPS_SEL.indexOf(r.id);
    return '<div onclick="audOpsPick(' + r.id + ')" style="display:flex;align-items:center;gap:8px;padding:7px 0;border-bottom:1px solid var(--border);cursor:pointer">'
      + '<div style="width:22px;text-align:center;font-size:var(--fs-md);font-weight:600;color:' + (i < 0 ? 'var(--hint)' : 'var(--blue)') + '">' + (i < 0 ? '○' : (i + 1)) + '</div>'
      + '<div style="flex:1 1 auto;min-width:0"><div style="font-size:var(--fs-md)">' + esc(r.source || ('База #' + r.id)) + '</div>'
      + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + num(r.total_saved) + ' ' + plural(r.total_saved, 'человек', 'человека', 'человек') + '</div></div></div>';
  }).join('');
  // Что именно произойдёт — текстом, с номерами: у вычитания результат
  // зависит от того, какую базу выбрали первой, и молчать об этом нельзя.
  const n = AUD_OPS_SEL.length;
  const hint = n === 0 ? 'Выберите базы — порядок выбора важен для вычитания.'
    : (n === 1 ? 'Выбрана одна база: можно снять дубли. Для объединения и вычитания выберите ещё.'
               : 'Основная для вычитания — №1, остальные вычитаются из неё.');
  box.innerHTML = '<div style="font-size:var(--fs-md);font-weight:600;margin-bottom:6px">🧮 Новая база из существующих</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">Исходные базы не меняются — создаётся новая. Отменить можно, убрав её аудиторию.</div>'
    + rows
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin:8px 0">' + esc(hint) + '</div>'
    + '<div style="display:flex;flex-wrap:wrap;gap:6px">'
    + '<button class="btn btn-p" style="flex:1 1 auto;font-size:var(--fs-sm);padding:9px 6px" onclick="audOpsRun(\'merge\')">➕ Объединить</button>'
    + '<button class="btn btn-s" style="flex:1 1 auto;font-size:var(--fs-sm);padding:9px 6px" onclick="audOpsRun(\'exclude\')">➖ Вычесть из №1</button>'
    + '<button class="btn btn-s" style="flex:1 1 auto;font-size:var(--fs-sm);padding:9px 6px" onclick="audOpsRun(\'dedup\')">🧹 Снять дубли</button>'
    + '</div>';
}

function audOpsPick(id) {
  const i = AUD_OPS_SEL.indexOf(id);
  if (i < 0) AUD_OPS_SEL.push(id); else AUD_OPS_SEL.splice(i, 1);
  renderAudOps();
}

async function audOpsRun(op) {
  const sel = AUD_OPS_SEL.slice();
  if (op === 'merge' && sel.length < 2) { toast('Выберите минимум две базы'); return; }
  if (op === 'exclude' && sel.length < 2) { toast('Выберите основную базу и хотя бы одну для вычитания'); return; }
  if (op === 'dedup' && sel.length !== 1) { toast('Для снятия дублей выберите ровно одну базу'); return; }
  const nameOf = id => {
    const r = AUD_OPS_RUNS.find(x => x.id === id);
    return r ? (r.source || ('База #' + id)) : ('База #' + id);
  };
  const what = op === 'merge' ? ('Объединить ' + sel.length + ' баз в одну?')
    : op === 'exclude' ? ('Вычесть из «' + nameOf(sel[0]) + '» людей из ' + (sel.length - 1) + ' других баз?')
    : ('Снять дубли в «' + nameOf(sel[0]) + '»?');
  if (!await askConfirm(what + '\n\nИсходные базы останутся как есть — появится новая.')) return;
  const label = await askPrompt('Название новой базы', {placeholder: 'можно не заполнять'});
  if (label === null) return;
  const body = op === 'merge' ? {op: op, run_ids: sel}
    : op === 'exclude' ? {op: op, base_run_id: sel[0], minus_run_ids: sel.slice(1)}
    : {op: op, run_id: sel[0]};
  if (label) body.label = label;
  try {
    const d = await api('/api/miniapp/parser/runs/combine',
      {method: 'POST', body: JSON.stringify(body)});
    // Текст серверный: сколько людей в новой базе, знает только он.
    toast(d.message || ('Готово: ' + num((d && d.count) || 0)));
    const box = document.getElementById('audOpsBox');
    if (box) box.style.display = 'none';
    AUD_OPS_SEL = [];
    await loadParserRuns();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось собрать базу')); }
}

// Убрать аудиторию неудачного прогона. Собранные люди не просто лежат: по
// `parsed_audiences` считаются цели инвайта и рассылки ЛС, то есть разбор не
// той группы молча портил выбор аудитории каждой следующей массовой операции,
// а убрать его было нечем — ни на экране, ни в боте.
async function dropParseAudience(runId, saved) {
  const n = Number(saved) || 0;
  if (!(await askConfirm('Убрать из аудитории ' + num(n) + ' человек, собранных этим прогоном?'
      + ' Запись о самом прогоне останется, людей вернёт только повторный разбор.'))) return;
  try {
    const d = await api('/api/miniapp/parser/audience/delete',
      {method:'POST', body: JSON.stringify({run_id: Number(runId)})});
    toast('🗑 Убрано из аудитории: ' + num((d && d.removed) || 0));
    await loadParserRuns();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось убрать аудиторию')); }
}

// Пол — фильтр по parsed_audiences.gender ('' | 'm' | 'f'), состояние в
// window.AUD_GENDER (свои глобальные модуль не объявляет). Разметку делает
// сервер по имени (audGender), без неё фильтр отдал бы пустой список.
function cycleAudGender() { window.AUD_GENDER = {'':'m', m:'f', f:''}[window.AUD_GENDER||'']; loadParsedAudience(AUD_SOURCE); }
async function audGender() {
  try {
    const d = await api('/api/miniapp/parser/audience/gender', {method:'POST', body:'{}'});
    toast('🚻 Размечено ' + num(d.total) + ': ♂ ' + num(d.m) + ' · ♀ ' + num(d.f) + ' · не понять ' + num(d.unknown));
    loadParsedAudience(AUD_SOURCE);
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось разметить пол')); }
}

function audFilterQS() {
  let qs = window.AUD_GENDER ? '&gender=' + window.AUD_GENDER : '';
  if (AUD_SOURCE) qs += '&source='+encodeURIComponent(AUD_SOURCE);
  if (AUD_Q) qs += '&q='+encodeURIComponent(AUD_Q);
  for (const k in AUD_FILTERS) if (AUD_FILTERS[k]) qs += '&'+k+'=1';
  if (AUD_LAST_SEEN>0) qs += '&last_seen='+AUD_LAST_SEEN;
  return qs;
}

// Ввод в поля поиска бил запросом на КАЖДУЮ букву: «крипта» — шесть запросов
// к таблице на сотни тысяч строк, и ответы возвращались вперемешку.
function _audDebounced(fn) {
  if (AUD_T) clearTimeout(AUD_T);
  AUD_T = setTimeout(fn, 350);
}

function onAudSource(v) { _audDebounced(() => loadParsedAudience(v)); }

function onAudQuery(v) { AUD_Q = (v||'').trim(); _audDebounced(() => loadParsedAudience(AUD_SOURCE)); }

function toggleAudFilter(k) { AUD_FILTERS[k] = !AUD_FILTERS[k]; loadParsedAudience(AUD_SOURCE); }

function cycleLastSeen() {
  const i = AUD_LAST_SEEN_STEPS.indexOf(AUD_LAST_SEEN);
  AUD_LAST_SEEN = AUD_LAST_SEEN_STEPS[(i+1) % AUD_LAST_SEEN_STEPS.length];
  loadParsedAudience(AUD_SOURCE);
}

async function audLoadMore() {
  const b = document.getElementById('audMoreBtn');
  if (b) { b.disabled = true; b.textContent = 'Загружаю…'; }
  await loadParsedAudience(AUD_SOURCE, true);
}

async function exportAudience(fmt) {
  const f = (fmt==='txt'||fmt==='json') ? fmt : 'csv';
  await openTicketLink('/api/miniapp/parser/audience/export?format='+f+audFilterQS());
}

async function loadParsedAudience(source, append) {
  AUD_SOURCE = source||'';
  if (!append) { AUD_ROWS = []; AUD_OFFSET = 0; AUD_TOTAL = 0; txt('parserAudList',_spinnerHtml); }
  try {
    const d = await api('/api/miniapp/parser/audience?limit='+AUD_PAGE+'&offset='+AUD_OFFSET+audFilterQS());
    const users = d.users||[];
    AUD_ROWS = AUD_ROWS.concat(users);
    AUD_OFFSET += users.length;
    AUD_TOTAL = Number(d.total||0);
    const sl = d.slices||{};
    const chip = (k,lbl)=>`<button class="btn ${AUD_FILTERS[k]?'btn-p':'btn-s'}" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="toggleAudFilter('${k}')">${lbl}</button>`;
    const filterBar = `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
      ${chip('premium','⭐ Premium'+(sl.premium!=null?' '+num(sl.premium):''))}
      ${chip('with_username','@ Username'+(sl.with_username!=null?' '+num(sl.with_username):''))}
      ${chip('with_phone','📱 С телефоном'+(sl.with_phone!=null?' '+num(sl.with_phone):''))}
      ${chip('active','🔥 Активные'+(sl.active!=null?' '+num(sl.active):''))}
      <button class="btn ${AUD_LAST_SEEN>0?'btn-p':'btn-s'}" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="cycleLastSeen()" title="Был в сети не позже N дней назад">👁 ${AUD_LAST_SEEN>0?'≤'+AUD_LAST_SEEN+'д':'Был в сети'}</button>
      ${chip('not_bot','🚫🤖 Не боты')}
      <button class="btn ${window.AUD_GENDER?'btn-p':'btn-s'}" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="cycleAudGender()" title="Пол по имени — сначала «Разметить пол»">🚻 ${{m:'♂ Мужчины',f:'♀ Женщины'}[window.AUD_GENDER]||'Пол'}</button>
      <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="audGender()" title="Оценить пол всей аудитории по имени">🏷 Разметить пол</button>
      <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="exportAudience('csv')">📥 CSV</button>
      <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="exportAudience('txt')" title="@username/id построчно — для инвайтера">📄 TXT</button>
      <button class="btn btn-s" style="flex:0 0 auto;padding:6px 10px;font-size:var(--fs-sm)" onclick="exportAudience('json')">🗂 JSON</button>
    </div>`;
    // Раньше шапка обещала «Найдено: 18 432», а под ней лежали ровно 50 строк
    // без единого намёка на обрыв и без способа дойти до остальных. Теперь
    // счётчик говорит и сколько НАЙДЕНО, и сколько ПОКАЗАНО, а кнопка внизу
    // догружает следующую страницу.
    const shown = AUD_ROWS.length;
    const header = `<div class="sec" style="margin-bottom:4px">Найдено: ${num(AUD_TOTAL)}${shown < AUD_TOTAL ? ` · показано ${num(shown)}` : ''}</div>`;
    if (!shown) {
      const sub = (AUD_Q || AUD_SOURCE) ? 'Под этот поиск никто не подошёл' : 'Нет пользователей под фильтр';
      txt('parserAudList', filterBar+header+empty('👥','Пусто',sub));
      return;
    }
    const more = shown < AUD_TOTAL
      ? `<div style="padding:10px 0"><button class="btn btn-s" id="audMoreBtn" style="width:100%" onclick="uxMoreGuard(this,()=>(audLoadMore()))">Загрузить ещё ${num(Math.min(AUD_PAGE, AUD_TOTAL - shown))}</button></div>`
      : '';
    txt('parserAudList', filterBar+header+AUD_ROWS.map((u,i)=>`
      <div class="row tap" role="button" tabindex="0" onclick="audCopyOne(${i})" title="Скопировать @username или ID">
        <div class="row-body">
          <div class="row-name">${u.username?'@'+esc(u.username):(esc(u.name)||(Number(u.tg_user_id||0)?'ID '+Number(u.tg_user_id):'Без имени'))}${u.is_premium?' ⭐':''}${u.is_bot?' 🤖':''}${u.has_phone?' 📱':''}</div>
          <div class="row-val">${esc(u.source_title)||u.source_type} · ${ago(u.parsed_at)}</div>
        </div>
      </div>
    `).join('')+more);
  } catch(e) {
    // Обрыв на догрузке не должен стирать то, что человек уже видит.
    if (append) { const b = document.getElementById('audMoreBtn'); if (b) { b.disabled = false; b.textContent = '↺ Не загрузилось, повторить'; } toast('⚠️ '+errRu(e,'Ошибка').substring(0,120)); return; }
    txt('parserAudList', errHtml(errRu(e), 'loadParsedAudience(AUD_SOURCE)'));
  }
}

// Тап по человеку копирует его @username, а без него — ID: чтобы написать
// одному человеку или проверить его вручную, раньше приходилось выгружать
// всю аудиторию файлом.
function audHandle(u) {
  if (!u) return '';
  return u.username ? '@' + u.username : (u.tg_user_id ? String(u.tg_user_id) : '');
}

function audCopyOne(i) {
  const h = audHandle(AUD_ROWS[i]);
  if (!h) { toast('У этого человека нет ни @username, ни ID'); return; }
  copyToClipboard(h, '📋 Скопировано: ' + h);
}

function openParserModal() {
  document.getElementById('parserSrc').value='';
  document.getElementById('parserLimit').value='500';
  document.getElementById('parserType').value='members';
  document.getElementById('parserDays').value='30';
  document.getElementById('parserErr').textContent='';
  // Восстанавливаем последние настройки (тип/лимит/дни), но не источник —
  // источник обычно каждый раз новый.
  applyFormPrefs('parser', {type:'parserType', limit:'parserLimit', days:'parserDays'});
  parserTypeToggle();
  document.getElementById('parserMbg').classList.add('show');
}

// Быстрое действие с экрана канала: та же модалка парсера, только источник
// уже подставлен этим каналом.
function openParserForChannel(chId) {
  const c = CUR_CHANNELS.find(x=>x.channel_id==chId);
  openParserModal();
  document.getElementById('parserSrc').value = c && c.username ? c.username : String(chId);
}

function parserTypeToggle() {
  // окно активности нужно и для «Активные», и для «Комментаторы»
  const t = document.getElementById('parserType').value;
  const windowed = (t==='active' || t==='comments');
  document.getElementById('parserDaysField').style.display = windowed?'block':'none';
}

function closeParserModal() { document.getElementById('parserMbg').classList.remove('show'); }

// Несколько источников за раз: каждый — свой прогон через ту же ручку.
function _parserSources(raw) {
  const out = [];
  String(raw||'').split(/[\s,;]+/).forEach(x => {
    const v = x.trim().replace(/^@/,'').replace(/.*t\.me\//,'').replace(/\/+$/,'');
    if (v && !out.includes(v)) out.push(v);
  });
  return out.slice(0, 20);
}

async function submitParser() {
  const srcs = _parserSources(document.getElementById('parserSrc').value);
  const errEl = document.getElementById('parserErr');
  errEl.textContent='';
  if (!srcs.length) { errEl.textContent='Введите источник'; return; }
  const btn = document.getElementById('parserBtn');
  btn.disabled=true; btn.textContent='Ставлю в очередь…';
  const opts = {
    parse_type: document.getElementById('parserType').value,
    limit: parseInt(document.getElementById('parserLimit').value)||500,
    days_back: parseInt(document.getElementById('parserDays').value)||30,
  };
  // Запоминаем использованные настройки для следующего запуска.
  saveFormPrefs('parser', {
    type: document.getElementById('parserType').value,
    limit: document.getElementById('parserLimit').value,
    days: document.getElementById('parserDays').value,
  });
  const ok = [], fails = [];
  try {
    for (const src of srcs) {
      try {
        const r = await api('/api/miniapp/parser/submit', {method:'POST', body:JSON.stringify(Object.assign({source_ref: src}, opts))});
        ok.push(r.op_id);
      } catch(e) {
        fails.push(src+': '+errRu(e,'Ошибка'));
        // Отказ по тарифу одинаков для всех — дальше не идём.
        if (e && (e.status===403 || e.paywall)) break;
      }
    }
    if (!ok.length) { errEl.textContent = fails[0] || 'Ошибка'; return; }
    closeParserModal();
    toast(srcs.length===1 ? `✅ Парсинг поставлен в очередь (#${ok[0]})`
      : `✅ В очереди прогонов: ${ok.length} из ${srcs.length}` + (fails.length?` · ошибка: ${fails[0]}`.substring(0,160):''));
    loadParserRuns();
  } finally { btn.disabled=false; btn.textContent='🚀 Запустить'; }
}

// Повтор прогона: та же форма с источником и типом прошлого запуска.
function repeatParserRun(id) {
  const r = (PARSER_RUNS||[]).find(x => x.id===id); if (!r) return;
  openParserModal();
  document.getElementById('parserSrc').value = r.source || '';
  if (r.parse_type) { document.getElementById('parserType').value = r.parse_type; parserTypeToggle(); }
}

// Собранные люди одного прогона: вкладка «Аудитория» с фильтром по источнику.
function showParserRunAudience(id) {
  const r = (PARSER_RUNS||[]).find(x => x.id===id); if (!r) return;
  showParserTab('audience');
  const inp = document.getElementById('parserSearch'); if (inp) inp.value = r.source || '';
  loadParsedAudience(r.source || '');
}

// ── Новая сделка (простая сделка, crm_deals) ────────────────────
function openDealModal(deal, preStage) {
  _DEAL_EDIT_ID = deal && deal.deal_id ? Number(deal.deal_id) : 0;
  _DEAL_EDIT_ORIG = deal || null;
  const setv=(id,v)=>{ const el=document.getElementById(id); if(el) el.value=v; };
  setv('dealTitle', deal ? (deal.title||'') : '');
  setv('dealContact', deal ? (deal.contact||'') : '');
  setv('dealNotes', deal ? (deal.notes||'') : '');
  setv('dealValue', deal ? String(Number(deal.value)||0) : '0');
  const ds=document.getElementById('dealStage');
  if(ds) { ds.value=deal ? (deal.stage||'lead') : (preStage || 'lead'); ds.disabled=!!deal; }
  // Валюта по умолчанию — основная валюта владельца (её знает доска).
  const dc=document.getElementById('dealCurrency');
  if(dc) dc.value=(deal && deal.currency) || (typeof _DK!=='undefined' && _DK && _DK.currency) || dc.value || 'RUB';
  const dt=document.getElementById('dealModalTitle'); if(dt) dt.textContent=deal ? '✏️ Изменить сделку' : '💼 Новая сделка';
  const sb=document.getElementById('dealSaveBtn'); if(sb) sb.textContent=deal ? '💾 Сохранить' : '➕ Создать';
  const de=document.getElementById('dealErr'); if(de) de.textContent='';
  const dm=document.getElementById('dealMbg'); if(dm) dm.classList.add('show');
}

function closeDealModal() { document.getElementById('dealMbg').classList.remove('show'); }

async function saveDeal() {
  const title = document.getElementById('dealTitle').value.trim();
  const errEl = document.getElementById('dealErr');
  errEl.textContent='';
  if (!title) { errEl.textContent='Введите название'; return; }
  const btn = document.getElementById('dealSaveBtn');
  const editId = _DEAL_EDIT_ID;
  btn.disabled=true; btn.textContent=editId ? 'Сохраняю…' : 'Создаю…';
  const body = {
    title,
    contact: document.getElementById('dealContact').value.trim(),
    stage: document.getElementById('dealStage').value,
    value: parseFloat(document.getElementById('dealValue').value)||0,
    currency: document.getElementById('dealCurrency').value,
    notes: document.getElementById('dealNotes').value.trim(),
  };
  // Доска отдаёт контакт и заметки обрезанными: нетронутые не отправляем,
  // иначе сохранение стёрло бы их хвост.
  const orig = _DEAL_EDIT_ORIG;
  if (editId && orig && orig.cut) {
    if (body.contact === (orig.contact || '')) delete body.contact;
    if (body.notes === (orig.notes || '')) delete body.notes;
  }
  try {
    if (editId) {
      await api('/api/miniapp/crm/deal/' + editId, {method:'PUT', body:JSON.stringify(body)});
      closeDealModal();
      toast('✅ Сделка сохранена');
    } else {
      const r = await api('/api/miniapp/crm/deal', {method:'POST', body:JSON.stringify(body)});
      closeDealModal();
      toast(`✅ Сделка #${r.deal_id} создана`);
    }
    if (typeof loadDealsBoard === 'function') loadDealsBoard();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent=editId ? '💾 Сохранить' : '➕ Создать'; }
}

// ── Workspaces ──────────────────────────────────────────────────
async function openWorkspaces() {
  push('s-workspaces');
  loadWorkspaces();
}

async function loadWorkspaces() {
  txt('wsList', _spinnerHtml);
  try {
    const d = await api('/api/miniapp/workspaces');
    const ws = d.workspaces||[];
    txt('m-ws-cnt', ws.length+' пространств');
    if (!ws.length) { txt('wsList', empty('🏢','Пространств пока нет',
      'Пространство — это общий доступ к вашим ботам и каналам для другого человека: он входит по коду приглашения.',
      {label:'+ Создать пространство', fn:'openWsModal()'})); return; }
    txt('wsList', ws.map(w=>`
      <div class="row">
        <div class="row-ico" style="background:var(--bg-blue-16)">🏢</div>
        <div class="row-body" onclick="openWsDetail(${w.id})" role="button" tabindex="0" style="cursor:pointer">
          <div class="row-name">${esc(w.name)}</div>
          <div class="row-val">${w.member_count} ${plural(w.member_count,'участник','участника','участников')} · ${WS_ROLE_RU[w.role]||WS_ROLE_RU.member}</div>
          ${w.description?`<div class="row-val" style="color:var(--hint)">${esc(w.description)}</div>`:''}
        </div>
          <div class="row-right"><button class="btn btn-d" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm)" onclick="leaveWs(${w.id},'${escJs(w.role)}')" aria-label="${w.role==='owner'?'Удалить пространство':'Выйти из пространства'}">${w.role==='owner'?'🗑':'🚪'}</button></div>
      </div>
    `).join(''));
  } catch(e) { txt('wsList', errHtml(errRu(e), 'loadWorkspaces()')); }
}

// Состав пространства и выписка приглашений в продукте были, но только в
// Telegram-боте: мини-апп показывал «3 участника» и кнопку выхода, а кто эти
// трое — узнать было негде. Вход в пространство даёт доступ к ботам владельца
// (токен отдаётся расшифрованным) и к его каналам, поэтому состав должен быть
// на виду, а лишнего участника надо уметь убрать.
async function openWsDetail(wsId) {
  push('s-wsdetail');
  txt('wsdBody',_spinnerHtml);
  try {
    const d = await api('/api/miniapp/workspace/'+wsId);
    const w = d.workspace||{};
    const ms = d.members||[];
    txt('wsdTitle','🏢 '+(w.name||'Пространство'));
    const who = m => esc(m.first_name || (m.username ? '@'+m.username : 'Пользователь ' + m.user_id));
    let h = `<div class="card" style="font-size:var(--fs-md);color:var(--hint);margin-bottom:8px">
      ${w.description?esc(w.description)+'<br>':''}Ваша роль: ${WS_ROLE_RU[d.my_role]||WS_ROLE_RU.member}. ${d.my_role==='owner'
        ? 'Каждый участник работает с вашими ботами и каналами.'
        : 'Здесь вы работаете с ботами и каналами владельца пространства.'}
    </div>
    <div class="sec">Кто в пространстве (${ms.length})</div><div class="lst">`;
    h += ms.map(m=>`<div class="li"><div class="li-body">
        <div class="li-name">${who(m)}${m.is_me?' · это вы':''}</div>
        <div class="li-sub wrap">${WS_ROLE_RU[m.role]||WS_ROLE_RU.member}${m.username?' · @'+esc(m.username):''} · вошёл ${ago(m.joined_at)}</div>
      </div>${(d.can_invite && !m.is_me && m.role!=='owner')
        ? `<button class="btn btn-d" style="padding:5px 10px;min-width:0;font-size:var(--fs-sm)" onclick="removeWsMember(${wsId},${m.user_id},this)">Исключить</button>`
        : ''}</div>`).join('');
    h += '</div>';
    if (d.can_invite) {
      h += `<div class="sec">Пригласить</div>
      <div class="card" style="font-size:var(--fs-md);color:var(--hint)">
        Код даёт войти пяти людям и работает ${num(d.invite_ttl_days||7)} ${plural(d.invite_ttl_days||7,'день','дня','дней')}, потом перестаёт.
        ${d.live_invites ? 'Сейчас действует '+num(d.live_invites)+' '+plural(d.live_invites,'код','кода','кодов')+'.' : 'Действующих кодов нет.'}
      </div>
      <button class="btn btn-p" style="width:100%;margin-top:8px" onclick="createWsInvite(${wsId})">🔗 Выписать код приглашения</button>`;
      if (_WS_INVITE && _WS_INVITE.wsId === wsId) {
        h += `<div class="card" style="margin-top:8px;background:var(--bg-green-16)">
          <div style="font-size:var(--fs-md);color:var(--hint);margin-bottom:6px">Перешлите этот код тому, кого приглашаете. Войти по нему смогут ${num(_WS_INVITE.uses)} ${plural(_WS_INVITE.uses,'человек','человека','человек')} в течение ${num(_WS_INVITE.ttl)} ${plural(_WS_INVITE.ttl,'дня','дней','дней')}.</div>
          <div style="font-family:monospace;font-size:var(--fs-md);word-break:break-all;user-select:all">${esc(_WS_INVITE.code)}</div>
          <button class="btn btn-s" style="width:100%;margin-top:8px" onclick="copyToClipboard('${escJs(_WS_INVITE.code)}','🔗 Код скопирован')">📋 Скопировать код</button>
        </div>`;
      }
    }
    h += `<div style="display:flex;flex-direction:column;gap:8px;padding:12px 0">
      <button class="btn btn-d" onclick="leaveWs(${wsId},'${escJs(d.my_role||'member')}')">${d.my_role==='owner'?'🗑 Удалить пространство':'🚪 Выйти из пространства'}</button>
    </div>`;
    txt('wsdBody', h);
  } catch(e) { txt('wsdBody', errHtml(errRu(e), `openWsDetail(${Number(wsId)})`)); }
}

async function createWsInvite(wsId) {
  try {
    const r = await api(`/api/miniapp/workspace/${wsId}/invite`, {method:'POST'});
    _WS_INVITE = {wsId: wsId, code: r.code, ttl: r.ttl_days||7, uses: r.uses||5};
    copyToClipboard(r.code, '🔗 Код скопирован');
    openWsDetail(wsId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function removeWsMember(wsId, memberId, el) {
  if (!await confirmDelete('Исключить участника', el,
      'Он потеряет доступ к вашим ботам и каналам.')) return;
  try {
    await api(`/api/miniapp/workspace/${wsId}/member/${memberId}`, {method:'DELETE'});
    toast('🚪 Участник исключён');
    openWsDetail(wsId);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function joinWsByCode() {
  const code = await askPrompt('Код приглашения', {placeholder:'Вставьте код, который вам прислали'});
  if (!code) return;
  try {
    const r = await api('/api/miniapp/workspace/join', {method:'POST', body:JSON.stringify({code:code.trim()})});
    toast('✅ Вы вошли в пространство');
    loadWorkspaces();
    openWsDetail(r.ws_id);
  } catch(e) { toast('⚠️ '+errRu(e,'Код неверный или истёк')); }
}

function openWsModal() {
  WS_CREATE_KEY = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
    ? crypto.randomUUID() : null;
  document.getElementById('wsName').value='';
  document.getElementById('wsDesc').value='';
  document.getElementById('wsErr').textContent='';
  document.getElementById('wsErr').style.display='none';
  const btn = document.getElementById('wsSaveBtn');
  btn.disabled=false;
  btn.textContent='➕ Создать';
  document.getElementById('wsMbg').classList.add('show');
}

function closeWsModal() { document.getElementById('wsMbg').classList.remove('show'); }

async function saveWorkspace() {
  const name = document.getElementById('wsName').value.trim();
  const errEl = document.getElementById('wsErr');
  errEl.textContent='';
  errEl.style.display='none';
  if (!name) { errEl.textContent='Введите название'; errEl.style.display='block'; return; }
  const btn = document.getElementById('wsSaveBtn');
  if (btn.disabled) return;
  const key = WS_CREATE_KEY;
  const body = {name, description:document.getElementById('wsDesc').value.trim()};
  if (key) body.request_id = key;
  btn.disabled=true; btn.textContent='Создаю…';
  try {
    await api('/api/miniapp/workspace', {method:'POST', body:JSON.stringify(body)});
    if (key === WS_CREATE_KEY && document.getElementById('wsMbg').classList.contains('show')) {
      closeWsModal();
      toast('✅ Пространство создано');
    }
    loadWorkspaces();
  } catch(e) {
    if (key === WS_CREATE_KEY) { errEl.textContent=errRu(e,'Ошибка'); errEl.style.display='block'; }
  } finally {
    if (key === WS_CREATE_KEY) { btn.disabled=false; btn.textContent='➕ Создать'; }
  }
}

async function leaveWs(wsId, role) {
  const msg = role==='owner' ? 'Удалить пространство? Участники потеряют доступ.' : 'Покинуть пространство?';
  if (!await askConfirm(msg)) return;
  try {
    await api('/api/miniapp/workspace/'+wsId, {method:'DELETE'});
    toast(role==='owner' ? '🗑 Пространство удалено' : '🚪 Вы покинули пространство');
    // Кнопка есть и на карточке самого пространства: после удаления она
    // показывала бы уже несуществующее пространство, пока не нажать «назад».
    if (STACK[STACK.length-1] === 's-wsdetail') back();
    loadWorkspaces();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── SMM-панели ──────────────────────────────────────────────────
// Форма заказа ТРЕБУЕТ панель, а добавить её можно было только в боте
// командой /promo: тупик посреди собственного экрана. Ключ панели сюда
// никогда не приходит — он шифруется на сервере и наружу не отдаётся.
function smmRenderPanels(panels) {
  const add = '<div style="padding:8px 16px">'
    + '<button class="btn btn-s" onclick="smmPanelAdd()">➕ Добавить панель</button></div>';
  if (!panels || !panels.length) {
    txt('promoPanelList', add + empty('📡', 'Нет SMM-панелей',
      'Панель нужна, чтобы запускать накрутку по заказу. Добавьте её прямо здесь'));
    return;
  }
  txt('promoPanelList', add + panels.map(p => `
    <div class="row">
      <div class="row-body">
        <div class="row-name">${esc(p.name)} ${p.is_active ? '🟢' : '🔴'}</div>
        <div class="row-val">${esc(p.api_url)}</div>
        <div class="row-val" style="color:var(--hint)">${p.last_checked
          ? 'Баланс ' + esc(String(p.balance)) + ' · проверен ' + ago(p.last_checked)
          : 'Баланс не проверялся — ключ ещё не подтверждён'}</div>
      </div>
      <div class="row-right" style="display:flex;gap:6px;align-items:center">
        <button class="icon-btn sm" title="Проверить баланс" aria-label="Проверить баланс"
          onclick="smmPanelCheck(${Number(p.id)})">💰</button>
        <button class="icon-btn sm" title="${p.is_active ? 'Выключить' : 'Включить'}"
          aria-label="${p.is_active ? 'Выключить панель' : 'Включить панель'}"
          onclick="smmPanelToggle(${Number(p.id)})">${p.is_active ? '⏸' : '▶️'}</button>
        <button class="icon-btn sm danger" title="Убрать панель" aria-label="Убрать панель"
          onclick="smmPanelDelete(${Number(p.id)},${JSON.stringify(String(p.name || ''))})">🗑</button>
      </div>
    </div>`).join(''));
}

// Обновить ТОЛЬКО список панелей: перекачивать весь экран продвижения
// (заказы, склад, страницы) ради одной строки незачем.
async function smmLoadPanels() {
  try {
    const d = await api('/api/miniapp/smm/panels');
    if (window.PROMO_DATA) PROMO_DATA.panels = d.panels || [];
    smmRenderPanels(d.panels || []);
  } catch(e) { toast('⚠️ ' + errRu(e, 'Панели не загрузились')); }
}

async function smmPanelAdd() {
  const name = await askPrompt('Название панели', {placeholder:'Например: GlobalSMM'});
  if (!name) return;
  const api_url = await askPrompt('Адрес API панели',
    {placeholder:'https://panel.example/api/v2', type:'url'});
  if (!api_url) return;
  const api_key = await askPrompt('API-ключ панели',
    {placeholder:'Хранится зашифрованным, наружу не отдаётся'});
  if (!api_key) return;
  const service_id = await askPrompt('ID сервиса для подписчиков Telegram',
    {placeholder:'Можно оставить пустым'});
  try {
    const r = await api('/api/miniapp/smm/panel', {method:'POST', body: JSON.stringify(
      {name, api_url, api_key, service_id: service_id || ''})});
    toast(r.message || 'Готово');
    smmLoadPanels();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось добавить панель')); }
}

async function smmPanelToggle(pid) {
  try {
    const r = await api('/api/miniapp/smm/panel/' + Number(pid) + '/toggle', {method:'POST'});
    toast(r.message || 'Готово');
    smmLoadPanels();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить панель')); }
}

async function smmPanelCheck(pid) {
  toast('Спрашиваю баланс…');
  try {
    const r = await api('/api/miniapp/smm/panel/' + Number(pid) + '/check', {method:'POST'});
    toast(r.ok ? (r.message || 'Готово') : ('⚠️ ' + (r.reason || 'Панель не ответила')));
    if (r.ok) smmLoadPanels();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Проверка не прошла')); }
}

async function smmPanelDelete(pid, name) {
  if (!await askConfirm('Убрать панель «' + name + '»? Заказы, уже отправленные '
      + 'на панель, это не отменит — панель просто уйдёт из списка.')) return;
  try {
    const r = await api('/api/miniapp/smm/panel/' + Number(pid), {method:'DELETE'});
    toast(r.message || 'Готово');
    smmLoadPanels();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось убрать панель')); }
}

// ── Promo Platform ──────────────────────────────────────────────
// На складе ботов не было ни одного действия: строка только показывала
// статус. Кнопки строятся здесь — странице первого открытия расти нельзя.
function promoBotBtns(b) {
  if (!b || !b.id) return '';
  return '<button class="icon-btn sm danger" aria-label="Убрать со склада"'
    + ' title="Убрать со склада" onclick="deletePromoBot(' + Number(b.id) + ','
    + JSON.stringify(String(b.bot_username || '')) + ')">🗑</button>';
}

async function deletePromoBot(botId, username) {
  if (!await askConfirm('Убрать @' + username + ' со склада? Сам бот в Telegram '
      + 'останется — он просто уйдёт из списка на продвижение.')) return;
  try {
    const r = await api('/api/miniapp/promo/warehouse/bot/' + Number(botId), {method:'DELETE'});
    toast(r.message || 'Готово');
    loadPromo();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Не удалось убрать бота')); }
}
async function cancelPromoOrder(orderId) {
  if (!await askConfirm('Отменить заказ?')) return;
  try {
    await api('/api/miniapp/promo/order/'+orderId+'/cancel', {method:'POST'});
    toast('⚠️ Заказ отменён');
    loadPromo();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function openPromoOrderModal() {
  document.getElementById('promoKw').value='';
  document.getElementById('promoPos').value='1';
  document.getElementById('promoSubs').value='';
  document.getElementById('promoOrderErr').textContent='';
  const botSel = document.getElementById('promoOrderBot');
  const panelSel = document.getElementById('promoOrderPanel');
  const bots = (PROMO_DATA&&PROMO_DATA.bots||[]).filter(b=>b.status!=='transferred');
  const panels = (PROMO_DATA&&PROMO_DATA.panels||[]).filter(p=>p.is_active);
  // Пустая выпадашка «— не выбран —» ничего не объясняла: пользователь заполнял
  // форму, жал «Создать заказ» и упирался в отказ. Склад и панель — это условие
  // запуска, поэтому про их отсутствие говорим сразу и рядом с полем.
  botSel.innerHTML = bots.length
    ? '<option value="">— не выбран —</option>' + bots.map(b=>`<option value="${b.id}">@${esc(b.bot_username)} (${esc(BOT_STATUS[b.status]||b.status)})</option>`).join('')
    : '<option value="">Склад пуст — добавьте бота</option>';
  panelSel.innerHTML = panels.length
    ? '<option value="">— не выбрана —</option>' + panels.map(p=>`<option value="${p.id}">${esc(p.name)}</option>`).join('')
    : '<option value="">Активных панелей нет</option>';
  const miss = [];
  if (!bots.length) miss.push('склад ботов пуст — добавьте бота кнопкой «📦 Склад»');
  if (!panels.length) miss.push('нет активной SMM-панели — её добавляют в боте командой /promo');
  const errEl = document.getElementById('promoOrderErr');
  if (miss.length) errEl.textContent = 'Заказ создать можно, но запустить накрутку не получится: ' + miss.join('; ') + '.';
  document.getElementById('promoOrderMbg').classList.add('show');
}

function closePromoOrderModal() { document.getElementById('promoOrderMbg').classList.remove('show'); }

async function savePromoOrder() {
  const keyword = document.getElementById('promoKw').value.trim();
  const target_position = parseInt(document.getElementById('promoPos').value)||1;
  const target_subs = parseInt(document.getElementById('promoSubs').value)||null;
  const bot_id = parseInt(document.getElementById('promoOrderBot').value)||null;
  const smm_panel_id = parseInt(document.getElementById('promoOrderPanel').value)||null;
  const errEl = document.getElementById('promoOrderErr');
  errEl.textContent='';
  if (!keyword) { errEl.textContent='Введите ключевое слово'; return; }
  const btn = document.getElementById('promoOrderBtn');
  btn.disabled=true; btn.textContent='Создаю…';
  try {
    const r = await api('/api/miniapp/promo/order', {method:'POST', body:JSON.stringify({keyword, target_position, target_subs, bot_id, smm_panel_id})});
    closePromoOrderModal();
    toast(`✅ Заказ #${r.order_id} создан`);
    loadPromo();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='➕ Создать заказ'; }
}

async function boostPromoOrder(orderId) {
  if (!await askConfirm('Запустить накрутку по заказу?')) return;
  try {
    const r = await api('/api/miniapp/promo/order/'+orderId+'/boost', {method:'POST'});
    toast(`🚀 Накрутка запущена (SMM #${r.smm_order_id})`);
    loadPromo();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function openPromoBotModal() {
  document.getElementById('promoBotUsername').value='';
  document.getElementById('promoBotErr').textContent='';
  document.getElementById('promoBotMbg').classList.add('show');
}

function closePromoBotModal() { document.getElementById('promoBotMbg').classList.remove('show'); }

async function savePromoBot() {
  const bot_username = document.getElementById('promoBotUsername').value.trim().replace(/^@/,'');
  const errEl = document.getElementById('promoBotErr');
  errEl.textContent='';
  if (!bot_username) { errEl.textContent='Введите username бота'; return; }
  const btn = document.getElementById('promoBotBtn');
  btn.disabled=true; btn.textContent='Добавляю…';
  try {
    const r = await api('/api/miniapp/promo/warehouse/bot', {method:'POST', body:JSON.stringify({bot_username})});
    closePromoBotModal();
    toast(`✅ @${bot_username} добавлен. Готов к работе: ${ago(r.ready_at)}`);
    loadPromo();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='➕ Добавить'; }
}

// ── Account Cleaner ─────────────────────────────────────────────
async function openCleaner(preselectIds) {
  CLEANER_SEL = new Set((preselectIds||[]).map(Number));
  push('s-cleaner');
  cleanerLoadPrefs();
  selectCleanerOp(CLEANER_OP);
  loadCleanerAccounts();
}

function cleanerLoadPrefs() {
  const p = loadFormPrefs('cleaner');
  if (p.op && CLEANER_OP_INFO[p.op]) CLEANER_OP = p.op;
  CLEANER_KINDS = p.kinds || 'all';
  CLEANER_CMODE = p.cmode || 'all';
  applyFormPrefs('cleaner', {keep_own:'cleanerKeepOwn', white:'cleanerWhite', days:'cleanerDays', keep_bots:'cleanerKeepBots', dry:'cleanerDry'});
  cleanerSetKinds(CLEANER_KINDS, true);
  cleanerSetCMode(CLEANER_CMODE, true);
}

function cleanerSavePrefs() {
  const v = id => document.getElementById(id);
  saveFormPrefs('cleaner', {op:CLEANER_OP, kinds:CLEANER_KINDS, cmode:CLEANER_CMODE,
    keep_own:v('cleanerKeepOwn').checked, white:v('cleanerWhite').value,
    days:v('cleanerDays').value, keep_bots:v('cleanerKeepBots').checked, dry:v('cleanerDry').checked});
}

function _cleanerChips(rowId, attr, val) {
  document.querySelectorAll('#'+rowId+' .chip').forEach(c=>c.classList.toggle('on', c.dataset[attr]===val));
}

function cleanerSetKinds(k, silent) { CLEANER_KINDS = k; _cleanerChips('cleanerKinds','k',k); if(!silent) cleanerSavePrefs(); }

function cleanerSetCMode(m, silent) { CLEANER_CMODE = m; _cleanerChips('cleanerCMode','m',m); if(!silent) cleanerSavePrefs(); }

function cleanerSetDays(n) { document.getElementById('cleanerDays').value = n; cleanerSavePrefs(); }

function selectCleanerOp(op) {
  if (!CLEANER_OP_INFO[op]) op = 'leave_all_chats';
  CLEANER_OP = op;
  _cleanerChips('cleanerOps','op',op);
  const show = (id, on) => { const el=document.getElementById(id); if (el) el.style.display = on?'':'none'; };
  show('cleanerOptLeave', op==='leave_all_chats');
  show('cleanerOptAge', op==='leave_all_chats' || op==='delete_private_dialogs');
  show('cleanerOptBots', op==='delete_private_dialogs');
  show('cleanerOptContacts', op==='delete_contacts');
  show('cleanerOptDry', op!=='read_all_dialogs');
  txt('cleanerOpHint', esc(CLEANER_OP_INFO[op].hint));
  cleanerSavePrefs();
  cleanerUpdateBtn();
}

async function loadCleanerAccounts() {
  txt('cleanerAccList', _spinnerHtml);
  try {
    const d = await api('/api/miniapp/cleaner/accounts');
    CLEANER_ACCS = d.accounts||[];
    const ids = new Set(CLEANER_ACCS.map(a=>a.id));
    CLEANER_SEL = new Set([...CLEANER_SEL].filter(i=>ids.has(i)));
    renderCleanerAccounts();
  } catch(e) { txt('cleanerAccList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('loadCleanerAccounts')})); }
}

function _cleanerVisible() {
  const q = (document.getElementById('cleanerSearch').value||'').trim().toLowerCase().replace(/^@/,'');
  if (!q) return CLEANER_ACCS;
  return CLEANER_ACCS.filter(a => [a.name,a.username,a.phone].some(x => String(x||'').toLowerCase().includes(q)));
}

function renderCleanerAccounts() {
  if (!CLEANER_ACCS.length) { txt('cleanerAccList', empty('📵','Нет аккаунтов с сессией','Добавьте аккаунт в разделе «Аккаунты»')); cleanerUpdateBtn(); return; }
  const list = _cleanerVisible();
  if (!list.length) { txt('cleanerAccList', empty('🔍','Никого не нашлось','Измените запрос')); cleanerUpdateBtn(); return; }
  txt('cleanerAccList', list.map(a=>{
    const on = CLEANER_SEL.has(a.id);
    const sub = [a.username?'@'+a.username:'', a.phone].filter(Boolean).join(' · ');
    const own = a.asset_count>0 ? `<div class="row-val" style="color:var(--orange)">🛡 ведёт каналов: ${a.asset_count}</div>` : '';
    return `<div class="row tap${on?' on':''}" onclick="toggleCleanerAcc(${a.id})" id="cleanerAcc-${a.id}">
      <div class="row-ico" style="background:var(--bg-blue-16)">${on?'✅':'📱'}</div>
      <div class="row-body"><div class="row-name">${esc(a.name)}</div>${sub?`<div class="row-val">${esc(sub)}</div>`:''}${own}</div>
    </div>`;
  }).join(''));
  cleanerUpdateBtn();
}

function toggleCleanerAcc(id) {
  if (CLEANER_SEL.has(id)) CLEANER_SEL.delete(id); else CLEANER_SEL.add(id);
  renderCleanerAccounts();
}

function cleanerSelectAll(on) {
  const vis = _cleanerVisible();
  vis.forEach(a => { if (on) CLEANER_SEL.add(a.id); else CLEANER_SEL.delete(a.id); });
  renderCleanerAccounts();
}

function cleanerUpdateBtn() {
  const btn = document.getElementById('cleanerBtn'); if (!btn) return;
  const n = CLEANER_SEL.size;
  const over = Math.max(0, n - CLEANER_MAX_ACCS);
  txt('cleanerSelCnt', n ? '· выбрано ' + num(n)
      + (over ? ' · это на ' + num(over) + ' больше предела в ' + num(CLEANER_MAX_ACCS) : '') : '');
  const dry = CLEANER_OP!=='read_all_dialogs' && document.getElementById('cleanerDry').checked;
  btn.disabled = !n || !!over;
  btn.className = 'btn ' + (dry || CLEANER_OP==='read_all_dialogs' ? 'btn-p' : 'btn-d');
  btn.textContent = !n ? 'Выберите аккаунты'
    : over ? 'Снимите ' + num(over) + ' ' + plural(over, 'аккаунт', 'аккаунта', 'аккаунтов')
    : (dry ? '🧪 Посчитать' : '🚀 Запустить') + ' · ' + n + ' акк.';
}

function cleanerBody() {
  const v = id => document.getElementById(id);
  return {op: CLEANER_OP, account_ids: [...CLEANER_SEL],
    kinds: CLEANER_KINDS, keep_own: v('cleanerKeepOwn').checked, whitelist: v('cleanerWhite').value,
    inactive_days: parseInt(v('cleanerDays').value||'0',10)||0, keep_bots: v('cleanerKeepBots').checked,
    contacts_mode: CLEANER_CMODE, dry_run: CLEANER_OP!=='read_all_dialogs' && v('cleanerDry').checked};
}

async function submitCleaner() {
  const errEl = document.getElementById('cleanerErr');
  if (!CLEANER_SEL.size) { errEl.textContent='Выберите аккаунты'; return; }
  const body = cleanerBody();
  const info = CLEANER_OP_INFO[CLEANER_OP];
  const n = CLEANER_SEL.size;
  if (!body.dry_run && info.irreversible) {
    const parts = [`${info.title[0].toUpperCase()+info.title.slice(1)} — аккаунтов: ${n}.`];
    if (CLEANER_OP==='leave_all_chats') {
      parts.push(body.kinds==='channels'?'Только каналы.':body.kinds==='groups'?'Только группы.':'Все группы и каналы.');
      parts.push(body.keep_own?'Свои каналы и чаты, где аккаунт админ, останутся.':'⚠️ Свои каналы тоже будут покинуты.');
    }
    if (body.inactive_days && CLEANER_OP!=='delete_contacts') parts.push(`Только где тихо дольше ${body.inactive_days} дн.`);
    if (CLEANER_OP==='delete_contacts') parts.push(body.contacts_mode==='non_mutual'?'Только невзаимные контакты.':'Все контакты.');
    parts.push('', 'Действие необратимо. Не уверены — сначала включите «Пробный прогон».');
    if (!await askConfirm(parts.join('\n'))) return;
  }
  const btn = document.getElementById('cleanerBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  errEl.textContent='';
  try {
    const r = await api('/api/miniapp/cleaner/submit', {method:'POST', body:JSON.stringify(body)});
    const extra = r.skipped ? ` (пропущено: ${r.skipped})` : '';
    toast(`✅ ${r.label} — в очереди: ${r.count}${extra}. Итог — в «Операциях».`);
    if (body.dry_run) { cleanerUpdateBtn(); return; }
    back();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); cleanerUpdateBtn(); }
}

// ── Error Report ────────────────────────────────────────────────
async function openErrorReport() {
  push('s-errreport');
  document.getElementById('errRepText').value='';
  document.getElementById('errRepErr').textContent='';
  loadErrReports();
}

// Ответ на отчёт писали в заметки разбора, и он никогда не доходил до того,
// кто отчёт прислал: экран показывал только статус и первые 120 символов
// собственного текста.
function errRepTap(i) {
  const r = _ERR_REPS[i]; if (!r) return;
  const parts = ['Отчёт №' + r.id + ' · ' + (ERR_REP_STATUS[r.status] || r.status),
                 '', String(r.description || '')];
  if (r.answer) parts.push('', '— Ответ —', String(r.answer));
  showInfo(parts.join('\n'));
}

async function loadErrReports(more) {
  // Отчёты листаются: было жёсткое LIMIT 20, то есть двадцать первый отчёт —
  // и ответ разбора в нём — до отправителя не доходил вообще.
  if (!more) {
    _ERR_REPS = []; _ERR_PAGE = null;
    txt('errRepList', _spinnerHtml);
  }
  try {
    const d = await api('/api/miniapp/error_reports?limit=20&offset=' + _ERR_REPS.length);
    _ERR_REPS = _ERR_REPS.concat(d.reports || []);
    _ERR_PAGE = d.page || null;
    _errRepsRender();
  } catch(e) {
    if (_ERR_REPS.length) { toast('⚠️ ' + errRu(e, 'Не удалось подгрузить')); return; }
    txt('errRepList', empty('⚠️','Ошибка',errRu(e), {label:'↺ Повторить',fn:retryCall('loadErrReports')}));
  }
}

function _errRepsRender() {
  if (!_ERR_REPS.length) {
    txt('errRepList', empty('🐛','Отчётов пока нет',
      'Опишите проблему в поле выше — отчёт появится здесь, и сюда же придёт ответ по нему'));
    return;
  }
  txt('errRepList', _ERR_REPS.map((r,i)=>`
      <div class="li tap" onclick="errRepTap(${i})" role="button" tabindex="0">
        <div class="row-body">
          <div class="row-name">№${esc(r.id)} · ${esc(ERR_REP_STATUS[r.status]||r.status)}${
            r.answer?' · <span style="color:var(--green)">есть ответ</span>':''}</div>
          <div class="li-sub wrap">${esc(String(r.description||'').slice(0,120))}${
            String(r.description||'').length>120?'…':''}</div>
          <div class="li-sub" style="color:var(--hint)">${esc(ago(r.created_at))}</div>
        </div><span class="chev">›</span></div>
    `).join('')
    + UI.more({shown: _ERR_REPS.length, total: _ERR_PAGE ? _ERR_PAGE.total : null,
               maybeMore: !!(_ERR_PAGE && _ERR_PAGE.has_more), fn: 'errRepsMore',
               allLabel: 'Показаны все отчёты'}));
}

function errRepsMore() { loadErrReports(true); }

async function submitErrReport() {
  const description = document.getElementById('errRepText').value.trim();
  const errEl = document.getElementById('errRepErr');
  errEl.textContent='';
  if (description.length < 10) { errEl.textContent='Минимум 10 символов'; return; }
  const btn = document.getElementById('errRepBtn');
  btn.disabled=true; btn.textContent='Отправляю…';
  try {
    const r = await api('/api/miniapp/error_report', {method:'POST', body:JSON.stringify({description, context:{screen:CUR}})});
    document.getElementById('errRepText').value='';
    toast(`✅ Отчёт #${r.report_id} отправлен, спасибо!`);
    loadErrReports();
  } catch(e) { errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='📤 Отправить'; }
}

// ── Asset Templates ─────────────────────────────────────────────
function filterAssetTpl(type, btn) {
  _atFilter=type;
  document.querySelectorAll('#s-assettemplates .btn').forEach(b=>b.classList.remove('btn-p'));
  if (btn) btn.classList.add('btn-p');
  loadAssetTpl(type);
}

async function loadAssetTplMore() { AT_OFFSET = AT_ROWS.length; await loadAssetTpl(AT_TYPE, true); }

async function deleteAssetTpl(id, btn) {
  if (!await confirmDelete('Удалить шаблон', btn)) return;
  btn.disabled=true;
  try {
    await api(`/api/miniapp/asset_template/${id}`,{method:'DELETE'});
    toast('🗑 Шаблон удалён');
    loadAssetTpl(_atFilter);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); btn.disabled=false; }
}

function openAssetTplModal() {
  document.getElementById('at-name').value='';
  document.getElementById('at-text').value='';
  document.getElementById('at-err').textContent='';
  showModal('mo-asset-tpl');
}

async function submitAssetTplCreate() {
  const name = document.getElementById('at-name').value.trim();
  const text = document.getElementById('at-text').value.trim();
  const errEl = document.getElementById('at-err');
  if (!name) { errEl.textContent='Введите название'; return; }
  if (!text) { errEl.textContent='Введите текст шаблона'; return; }
  errEl.textContent='';
  try {
    await api('/api/miniapp/asset_template',{method:'POST',body:JSON.stringify({name,text})});
    toast('✅ Шаблон создан');
    closeModal('mo-asset-tpl');
    loadAssetTpl(_atFilter);
  } catch(e) { errEl.textContent=errRu(e); }
}

// ── Infra Health Center ─────────────────────────────────────────
async function ihResolve(id, el) {
  if (!await askConfirm('Снять оповещение?\n\nОно исчезнет из списка. Если причина осталась, детектор найдёт её снова.')) return;
  if (el) el.disabled = true;
  try {
    await api('/api/miniapp/infra_health/anomaly/'+Number(id)+'/resolve', {method:'POST'});
    toast('✅ Снято');
    openInfraHealth();
  } catch(e) { if (el) el.disabled = false; toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Снять все разом: раньше каждое оповещение снималось своим подтверждением.
async function ihResolveAll(n) {
  if (!await askConfirm(`Снять все оповещения (${n})?\n\nЕсли причина осталась, детектор найдёт её снова через пять минут.`)) return;
  try {
    const r = await api('/api/miniapp/infra_health/resolve_all', {method:'POST'});
    toast(`✅ Снято: ${num(r.resolved||0)}`);
    openInfraHealth();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Не присылать в Telegram сообщения об этом типе. Раньше заглушить тревогу
// можно было только кнопкой под сообщением бота.
async function ihMute(type, mutedNow) {
  let hours;
  if (mutedNow) hours = 0;
  else {
    const v = await askChoice('Не присылать сообщения об этом в Telegram', [
      {value:'24',  label:'🔕 На сутки', sub:'на экране оповещение останется'},
      {value:'168', label:'🔕 На неделю', sub:''},
    ]);
    if (v === null) return;
    hours = Number(v);
  }
  try {
    await api('/api/miniapp/infra_health/mute/'+encodeURIComponent(type),
              {method:'POST', body:JSON.stringify({hours})});
    toast(hours ? '🔕 Не буду присылать' : '🔔 Снова присылаю');
    openInfraHealth();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function openInfraHealthMore() { await openInfraHealth(true); }

// ── Перехват ключей ─────────────────────────────────────────────
async function openKeywordWatch() {
  push('s-kwwatch');
  KW_ROWS = []; KW_HITS = [];
  txt('kwwList', _spinnerHtml);
  txt('kwHits', _spinnerHtml);
  await Promise.all([loadKwWatchers(), loadKwHits()]);
}

async function loadKwWatchers(more) {
  if (!more) { KW_ROWS = []; KW_TOTAL = null; }
  try {
    const d = await api('/api/miniapp/keyword_watchers?offset=' + KW_ROWS.length);
    KW_ROWS = KW_ROWS.concat(listOf(d, 'items'));
    KW_TOTAL = totalOf(d, KW_ROWS);
    txt('m-kw-val', KW_TOTAL ? num(KW_TOTAL) + ' ' + plural(KW_TOTAL, 'перехват', 'перехвата', 'перехватов') : '');
    if (d && d.hits_total != null) KW_HITS_TOTAL = d.hits_total;
    _kwRender();
  } catch (e) {
    txt('kwwList', errHtml(errRu(e, 'Перехваты не загрузились'), 'loadKwWatchers()'));
  }
}

function _kwRender() {
  const active = KW_ROWS.filter(r => r.status === 'active').length;
  txt('kwStats', UI.stats([
    {ico: '🎯', label: 'Перехватов', value: num(KW_TOTAL || 0)},
    {ico: '🟢', label: 'Ловят сейчас', value: num(active)},
    {ico: '📥', label: 'Поймано лидов', value: num(KW_HITS_TOTAL || 0)},
  ]));
  if (!KW_ROWS.length) {
    txt('kwwList', empty('🎯', 'Перехватов нет',
      'Выберите чат, в котором ваш аккаунт уже состоит, и слова, по которым ищут вас: «ищу подрядчика», «нужен бот». Новые сообщения с этими словами попадут сюда и в Telegram.',
      {label: '+ Добавить перехват', fn: 'openKwModal()'}));
    return;
  }
  txt('kwwList', '<div class="lst">' + KW_ROWS.map(r => {
    const kws = Array.isArray(r.keywords) ? r.keywords : _kwParse(r.keywords);
    const paused = r.status !== 'active';
    return `<div class="row">
      <div class="row-ico" style="background:var(--bg-blue-16)">🎯</div>
      <div class="row-body">
        <div class="row-name">${esc(r.chat_title || r.chat_ref || 'чат')}</div>
        <div class="row-val" style="white-space:normal">${esc(kws.slice(0, 8).join(', '))}${kws.length > 8 ? ' и ещё ' + num(kws.length - 8) : ''}</div>
        <div class="row-val">${esc(r.status_label || '')} · поймано ${num(r.hits_count || 0)} · читает ${esc(r.account_name || ('аккаунт #' + (r.account_id || 0)))}</div>
        ${r.last_error ? `<div class="row-val" style="white-space:normal;color:var(--red)">${esc(r.last_error)}</div>` : ''}
        <div class="row-val" style="color:var(--hint)">${r.last_checked_at ? 'проверено ' + ago(r.last_checked_at) : 'ещё не проверялся'}</div>
      </div>
      <div class="row-right" style="display:flex;gap:6px;align-items:center">
        <button class="btn ${paused ? 'btn-p' : 'btn-s'}" style="padding:5px 9px;font-size:var(--fs-sm)" aria-label="${paused ? 'Возобновить' : 'Приостановить'}"
          onclick="kwToggle(${Number(r.id)}, ${paused ? 1 : 0})">${paused ? '▶️' : '⏸'}</button>
        <button class="btn btn-s" style="padding:5px 9px;font-size:var(--fs-sm)" aria-label="Изменить слова перехвата"
          onclick="kwWords(${Number(r.id)}, '${escJs(kws.join(', '))}')">✏️</button>
        <button class="btn btn-s" style="padding:5px 9px;font-size:var(--fs-sm);color:var(--red)" aria-label="Удалить отслеживание"
          onclick="kwDelete(${Number(r.id)}, '${escJs(String(r.chat_title || r.chat_ref || ''))}')">🗑</button>
      </div>
    </div>`;
  }).join('') + '</div>' + moreBtn(KW_ROWS.length, KW_TOTAL, 'loadKwWatchers(1)'));
}

// Ключи приходят из jsonb: asyncpg отдаёт его СТРОКОЙ, и перебор строки дал бы
// по одному символу в строку списка.
function _kwParse(raw) {
  if (Array.isArray(raw)) return raw;
  try { const v = JSON.parse(raw || '[]'); return Array.isArray(v) ? v : []; }
  catch (e) { return []; }
}

async function loadKwHits(more) {
  if (!more) { KW_HITS = []; }
  try {
    const d = await api('/api/miniapp/keyword_hits?offset=' + KW_HITS.length);
    KW_HITS = KW_HITS.concat(listOf(d, 'items'));
    KW_HITS_TOTAL = totalOf(d, KW_HITS);
  } catch (e) {
    txt('kwHits', errHtml(errRu(e, 'Лиды не загрузились'), 'loadKwHits()'));
    return;
  }
  if (!KW_HITS.length) {
    txt('kwHits', empty('📥', 'Пока ничего не поймано',
      'Как только в чате напишут сообщение с вашим словом, лид появится здесь и придёт в Telegram'));
    return;
  }
  txt('kwHits', '<div class="lst">' + KW_HITS.map(h => `
    <div class="row">
      <div class="row-body">
        <div class="row-name">${esc(h.matched_keyword || 'совпадение')}${h.from_username ? ' · @' + esc(h.from_username) : ''}</div>
        <div class="row-val" style="white-space:normal">${esc(String(h.text || '').substring(0, 300))}</div>
        <div class="row-val" style="color:var(--hint)">${esc(h.chat_ref || '')} · ${ago(h.caught_at)}${h.delivered ? '' : ' · в Telegram не дошло'}</div>
      </div>
      ${h.from_username ? `<div class="row-right"><button class="btn btn-s" style="padding:5px 9px;font-size:var(--fs-sm)"
        onclick="openTgUser('${escJs(String(h.from_username))}')">Написать</button></div>` : ''}
    </div>`).join('') + '</div>'
    + moreBtn(KW_HITS.length, KW_HITS_TOTAL, 'loadKwHits(1)'));
}

// Каркас окна строится ЗДЕСЬ, а не лежит в разметке страницы: код функции
// уезжает в ленивый кусок, разметка — нет. Замерено на этом окне: вынос снял
// 62 байта gzip из бюджета первого открытия (179 806 -> 179 744). Немного,
// потому что СОДЕРЖИМОЕ окна ленивый разрез выносит и так (services/
// miniapp_lazy.defer_markup) — в странице остаётся только строка каркаса с id
// и onclick. Значит и «шесть десятков окон» — это килобайта четыре, а не
// шесть: оценку стоит проверить замером, прежде чем переписывать их все.
function _kwModalEnsure() {
  if (document.getElementById('kwMbg')) return;
  const el = document.createElement('div');
  el.className = 'mbg';
  el.id = 'kwMbg';
  el.onclick = (e) => { if (e.target === el) closeKwModal(); };
  el.innerHTML = `<div class="modal">
    <div class="modal-x" onclick="closeKwModal()" role="button" tabindex="0" aria-label="Закрыть">✕</div>
    <div class="modal-title">🎯 Новый перехват</div>
    <div class="field"><label>Чат или канал</label><input type="text" id="kwChat" placeholder="@chatname, t.me/chatname или -1001234567890"></div>
    <div class="field-note">Аккаунт должен УЖЕ состоять в этом чате: перехват только читает новые сообщения, он никуда не вступает.</div>
    <div class="field"><label>Аккаунт-читатель</label><select id="kwAcc"><option value="">Загрузка…</option></select></div>
    <div class="field"><label>Ключевые слова</label><input type="text" id="kwWords" placeholder="ищу подрядчика, нужен бот, посоветуйте"></div>
    <div class="field-note">Через запятую. Совпадение ищется без учёта регистра в новых сообщениях чата.</div>
    <div class="field-err" id="kwErr"></div>
    <button class="btn btn-p" data-main id="kwBtn" onclick="submitKwWatcher()" style="width:100%">🎯 Начать ловить</button>
  </div>`;
  document.body.appendChild(el);
}

async function openKwModal() {
  _kwModalEnsure();
  document.getElementById('kwChat').value = '';
  document.getElementById('kwWords').value = '';
  document.getElementById('kwErr').textContent = '';
  document.getElementById('kwMbg').classList.add('show');
  const sel = document.getElementById('kwAcc');
  try {
    // Общая дверь пикеров: она знает серверный потолок и добирает страницы,
    // а приписка под выпадашкой честно говорит, если показано не всё.
    const r = await accPickerLoad('active', '');
    const accs = r.accs;
    sel.innerHTML = accs.length
      ? accs.map(a => `<option value="${Number(a.id)}">${esc(a.first_name || a.phone || ('аккаунт #' + a.id))}</option>`).join('')
      : '<option value="">Нет живых аккаунтов</option>';
    accPickerSetNote('kwAcc', accPickerNote(r));
  } catch (e) {
    sel.innerHTML = '<option value="">Аккаунты не загрузились</option>';
  }
}

function closeKwModal() {
  const el = document.getElementById('kwMbg');
  if (el) el.classList.remove('show');
}

async function submitKwWatcher() {
  const chat = document.getElementById('kwChat').value.trim();
  const words = document.getElementById('kwWords').value.trim();
  const acc = document.getElementById('kwAcc').value;
  const err = document.getElementById('kwErr');
  if (!chat) { err.textContent = 'Укажите чат или канал'; return; }
  if (!words) { err.textContent = 'Укажите хотя бы одно ключевое слово'; return; }
  if (!acc) { err.textContent = 'Выберите аккаунт, который уже состоит в этом чате'; return; }
  const btn = document.getElementById('kwBtn');
  btn.disabled = true;
  try {
    await api('/api/miniapp/keyword_watcher', {method: 'POST', body: JSON.stringify({
      chat_ref: chat, keywords: words, account_id: Number(acc)})});
    closeKwModal();
    toast('🎯 Перехват включён');
    loadKwWatchers();
  } catch (e) {
    // 409 — не отказ, а развилка: этот чат уже ловится этим аккаунтом.
    // Второй перехват того же чата давал бы двойные находки во «Входящих» и
    // двойное чтение чата аккаунтом, поэтому предлагаем добавить слова туда.
    if (e && e.status === 409 && e.body && e.body.watcher_id) {
      const had = _kwParse(e.body.keywords);
      const add = words.split(',').map(w => w.trim().toLowerCase()).filter(Boolean);
      const fresh = add.filter(w => !had.some(h => String(h).toLowerCase() === w));
      if (!fresh.length) {
        err.textContent = 'Этот чат уже ловится этим аккаунтом с теми же словами';
        return;
      }
      const yes = await askConfirm('Этот чат уже под перехватом на этом аккаунте.\n\nДобавить ' +
        fresh.length + ' ' + plural(fresh.length, 'новое слово', 'новых слова', 'новых слов') +
        ' в существующий перехват? Второй перехват того же чата читал бы его дважды.');
      if (!yes) { err.textContent = 'Этот чат уже под перехватом на этом аккаунте'; return; }
      try {
        await api('/api/miniapp/keyword_watcher/' + Number(e.body.watcher_id) + '/keywords',
          {method: 'POST', body: JSON.stringify({keywords: had.concat(fresh).join(', ')})});
        closeKwModal();
        toast('🎯 Слова добавлены в перехват');
        loadKwWatchers();
      } catch (e2) {
        err.textContent = errRu(e2, 'Слова не добавились в существующий перехват');
      }
      return;
    }
    err.textContent = errRu(e, 'Не удалось создать перехват');
  } finally {
    btn.disabled = false;
  }
}

async function kwToggle(id, turnOn) {
  try {
    await api(`/api/miniapp/keyword_watcher/${Number(id)}/status`, {method: 'POST',
      body: JSON.stringify({status: turnOn ? 'active' : 'paused'})});
    toast(turnOn ? '🟢 Ловит' : '⏸ Пауза');
    loadKwWatchers();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось переключить перехват')); }
}

// Слова были единственной настройкой перехвата, которую нельзя было поправить:
// опечатка означала «удалить и завести заново», а вместе с перехватом терялись
// и пойманные им упоминания. Чат и аккаунт тут не меняются — это другой
// перехват, и его заводят отдельно.
async function kwWords(id, current) {
  const said = await askPrompt('Слова перехвата',
    {value: current, multiline: true,
     placeholder: 'ищу подрядчика, нужен бот'});
  if (said === null || said === undefined) return;
  const want = String(said).trim();
  if (!want) { toast('⚠️ Нужно хотя бы одно слово'); return; }
  if (want === String(current || '').trim()) return;   // ничего не поменялось
  try {
    const r = await api(`/api/miniapp/keyword_watcher/${Number(id)}/keywords`,
      {method: 'POST', body: JSON.stringify({keywords: want})});
    toast('✏️ Слов в перехвате: ' + num((r.keywords || []).length));
    loadKwWatchers();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Слова не изменены')); }
}

async function kwDelete(id, name) {
  // `confirmDelete` вторым аргументом ждёт ЭЛЕМЕНТ строки (из него берёт имя),
  // поэтому здесь прямой askConfirm: передай строку — имя в вопрос не попадёт.
  // `askConfirm` принимает ОДНО сообщение: второй аргумент молча пропал бы, и
  // владелец не прочитал бы, что лиды остаются.
  if (!await askConfirm(`Удалить перехват «${name || 'без названия'}»?\n`
      + 'Уже пойманные лиды останутся на месте — пропадёт только слежение.')) return;
  try {
    await api(`/api/miniapp/keyword_watcher/${Number(id)}`, {method: 'DELETE'});
    toast('🗑 Перехват удалён');
    loadKwWatchers();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось удалить перехват')); }
}

// ── Swarm ───────────────────────────────────────────────────────
// Экран показывал «🟢 В рою / ⚫ Выключен» и отсылал владельца наружу: «Рой
// включается на карточке бота в Telegram-боте». Переключателя у мини-аппа не
// было вовсе — только у бота. Роль меняется через давно существующий
// PUT /bot/{id}/role, которым здесь тоже никто не пользовался.
async function swarmToggle(botId, on) {
  try {
    await api('/api/miniapp/bot/'+Number(botId)+'/swarm',
              {method:'POST', body:JSON.stringify({enabled: !on})});
    toast(on ? '⚫ Бот выведен из роя' : '🟢 Бот в рою');
    openSwarm();
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось изменить участие бота в рою')); }
}

async function swarmRole(botId, cluster) {
  const role = await askChoice('Какая роль у бота в рою?', [
    {value:'entry',      label:'🚪 Вход',      sub:'принимает новых — им рой кормит трафик'},
    {value:'conversion', label:'💰 Конверсия', sub:'доводит до покупки'},
    {value:'retention',  label:'🔄 Удержание', sub:'возвращает тех, кто ушёл'},
    {value:'general',    label:'🤖 Общий',     sub:'без специализации'},
  ]);
  if (role === null) return;
  try {
    await api('/api/miniapp/bot/'+Number(botId)+'/role',
              {method:'PUT', body:JSON.stringify({role, cluster: cluster || 'default'})});
    toast('✅ Роль сохранена');
    openSwarm();
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось сохранить роль бота')); }
}

async function swarmWeights() {
  try { (await import(new URL('network_routing.js', document.baseURI))).openRoutingWeights(); }
  catch(e) { toast('⚠️ '+errRu(e, 'Раздел не загрузился')); }
}

async function openSwarmMore() { await openSwarm(true); }

async function openSwarm(keep) {
  if (!keep) {
    SWARM_ROWS = [];
    push('s-swarm');
    txt('swarmList',_spinnerHtml);
  }
  try {
    const d = await api('/api/miniapp/swarm?limit=30&offset=' + SWARM_ROWS.length);
    // `listOf` читает и конверт, и голый массив: закэшированный Telegram'ом
    // старый экран остаётся рабочим.
    SWARM_ROWS = SWARM_ROWS.concat(listOf(d,'items'));
    const rows = SWARM_ROWS;
    const swTotal = totalOf(d, rows);
    if (!rows.length) { txt('swarmList', empty('🐝','Ботов для роя нет',
      'Рой распределяет трафик между ботами по их ролям и результатам — для этого нужен хотя бы один подключённый бот',
      {label:'🤖 К ботам', fn:"goTab('bots')"})); return; }
    txt('swarmList', `<button class="btn btn-s" style="width:100%;margin-bottom:8px" onclick="swarmWeights()">⚖️ Веса маршрутов</button>` + rows.map(r=>{
      const score = r.score?r.score.toFixed(2).replace('.',','):'—';
      const ctr = r.ctr?(r.ctr*100).toFixed(1).replace('.',',')+'%':'—';
      const cvr = r.conversion_rate?(r.conversion_rate*100).toFixed(1).replace('.',',')+'%':'—';
      const d1 = r.retention_d1?(r.retention_d1*100).toFixed(0)+'%':'—';
      const d7 = r.retention_d7?(r.retention_d7*100).toFixed(0)+'%':'—';
      const cluster = (r.cluster||'default').replace(/'/g, '');
      return `
        <div class="row">
          <div class="row-ico" style="background:var(--bg-yellow-16)">🤖</div>
          <div class="row-body">
            <div class="row-name">${esc(r.first_name||'?')} ${r.username?'@'+esc(r.username):''}</div>
            <div class="row-val">${SWARM_ROLES[r.bot_role]||esc(r.bot_role||'—')} · ${r.swarm_enabled?'🟢 В рою':'⚫ Выключен'} · Оценка: ${score}</div>
            <div class="row-val">Клики: ${ctr} · Конверсия: ${cvr} · Возврат: за день ${d1} · за неделю ${d7}</div>
            ${r.cluster&&r.cluster!=='default'?`<div class="row-val" style="color:var(--hint)">Кластер: ${esc(r.cluster)}</div>`:''}
          </div>
          <div class="row-right" style="flex-direction:column;gap:4px">
            <button class="btn ${r.swarm_enabled?'btn-o':'btn-g'}" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="swarmToggle(${Number(r.bot_id)},${r.swarm_enabled?'true':'false'})">${r.swarm_enabled?'Вывести':'В рой'}</button>
            <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="swarmRole(${Number(r.bot_id)},'${escJs(cluster)}')">Роль</button>
          </div>
        </div>
      `;
    }).join('') + moreBtn(rows.length, swTotal, 'openSwarmMore()'));
    // Оба числа — с сервера: по показанной странице они были бы занижены.
    const enabled = (d && d.in_swarm != null)
      ? Number(d.in_swarm) : rows.filter(r=>r.swarm_enabled).length;
    document.getElementById('m-swarm-val').textContent = `${num(enabled)} в рое / ${num(swTotal)} всего`;
  } catch(e) { txt('swarmList', errHtml(errRu(e), 'openSwarm()')); }
}

// ── Presence Packs ──────────────────────────────────────────────
async function openPresencePacksMore() { PP_OFFSET = PP_ROWS.length; await openPresencePacks(true); }

// Диаграмма сегментов аудитории (вынесена из index.html: монолит только худеет).
function renderAudSegChart(segments) {
  const el = document.getElementById('audSegChart');
  if (!segments.length) { el.innerHTML = '<div class="empty-inline">Нет данных</div>'; return; }
  const maxCount = Math.max(...segments.map(s => s.count || 0), 1);
  el.innerHTML = segments.slice(0, 8).map(s => {
    const pct = ((s.count || 0) / maxCount * 100).toFixed(0);
    return `<div style="display:flex;align-items:center;gap:8px;padding:4px 0">
      <span style="font-size:var(--fs-xs);color:var(--hint);min-width:70px;text-align:right">${esc(s.name)}</span>
      <div style="flex:1;height:18px;background:var(--bg);border-radius:4px;overflow:hidden">
        <div style="height:100%;width:${pct}%;background:${s.color || 'var(--accent)'};border-radius:4px;transition:width .5s"></div>
      </div>
      <span style="font-size:var(--fs-xs);font-weight:600;min-width:40px">${num(s.count || 0)}</span>
    </div>`;
  }).join('');
}
