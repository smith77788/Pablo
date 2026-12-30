// «🎯 План роста» — цели по каналам и ботам, прогресс и рычаги на своих данных.
//
// Сервер: services/mini_app_growth_plan.py (логика — services/growth_plan.py).
// Все числа, вердикты и подписи приходят с сервера готовыми по-русски; экран
// их только показывает. Состояние — объект GP, объявлен в index.html.

const _gpNum = n => Number(n || 0).toLocaleString('ru-RU');
const _GP_STATE_COLOR = {done: 'var(--green)', ahead: 'var(--green)', on_track: 'var(--accent)',
  behind: 'var(--orange, #e6a23c)', stalled: 'var(--red)', overdue: 'var(--red)'};

async function gpLoad() {
  const box = document.getElementById('gpGoals');
  if (!box) return;
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  gpCloseNew();
  // История целей — часть этого же экрана: план, собранный раньше, должен
  // быть виден при открытии, а не только сразу после сборки.
  try { loadIntentHistory(); } catch (_) {}
  try {
    GP.data = await api('/api/miniapp/growth/goals');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Не удалось загрузить цели'), 'gpLoad()');
    return;
  }
  const goals = GP.data.goals || [];
  if (!goals.length) {
    const a = GP.data.assets || {};
    const none = !(a.channels || []).length && !(a.bots || []).length;
    box.innerHTML = none
      ? empty('🎯', 'Пока нечего растить', 'Добавьте канал или бота — и поставьте ему цель.')
      : empty('🎯', 'Целей пока нет', 'Поставьте цель каналу или боту: план покажет, успеваете ли вы и чем расти.', {label: '+ Поставить цель', fn: 'gpOpenNew()'});
    return;
  }
  box.innerHTML = _gpSummary(goals) + goals.map(_gpGoalRow).join('');
}

// Сводка над списком: с десятком целей не видно, сколько из них горит, пока
// не пролистаешь каждую карточку.
function _gpSummary(goals) {
  const n = {ok: 0, bad: 0, done: 0, active: 0};
  for (const g of goals) {
    const st = (g.progress || {}).state;
    if (g.status === 'done' || st === 'done') { n.done++; continue; }
    n.active++;
    if (st === 'behind' || st === 'stalled' || st === 'overdue') n.bad++;
    else n.ok++;
  }
  const parts = [`в работе: ${n.active}`];
  if (n.ok) parts.push(`<span style="color:var(--green)">успеваете: ${n.ok}</span>`);
  if (n.bad) parts.push(`<span style="color:var(--red)">отстают: ${n.bad}</span>`);
  if (n.done) parts.push(`выполнено: ${n.done}`);
  return `<div class="field-note" id="gpSummary" style="padding:6px 4px 8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">` +
    `<span style="flex:1;min-width:0">${parts.join(' · ')}</span>` +
    `<span class="sec-btn" onclick="gpCopyReport()" role="button" tabindex="0">📋 Отчёт</span></div>`;
}

// Отчёт по целям текстом — переслать партнёру или вставить в заметку.
// Сначала отстающие: ради них отчёт и пересылают.
function gpReportText(goals) {
  const bad = g => ['behind', 'stalled', 'overdue'].includes((g.progress || {}).state) && g.status !== 'done';
  const list = (goals || []).slice().sort((a, b) => Number(bad(b)) - Number(bad(a)));
  const lines = ['План роста: целей ' + list.length];
  for (const g of list) {
    const p = g.progress || {};
    lines.push('• ' + (g.asset_kind === 'bot' ? '🤖 ' : '📡 ') + (g.name || '') + ' — ' + (g.state_ru || '') + ': ' +
      _gpNum(p.current) + ' из ' + _gpNum(p.target) + ' (' + (Number(p.pct) || 0) + '%), до ' + (g.deadline_ru || '') +
      (p.need_per_day && g.status !== 'done' ? ', нужно ' + _gpNum(p.need_per_day) + ' в день' : ''));
  }
  return lines.join('\n');
}

function gpCopyReport() {
  const goals = (GP.data && GP.data.goals) || [];
  if (!goals.length) { toast('Нечего копировать'); return; }
  copyToClipboard(gpReportText(goals), '📋 Отчёт скопирован');
}

function _gpBar(p) {
  const color = _GP_STATE_COLOR[p.state] || 'var(--accent)';
  return `<div style="height:8px;border-radius:4px;background:var(--bg3);overflow:hidden;margin:6px 0 4px">
    <div style="height:100%;width:${Number(p.pct) || 0}%;background:${color};border-radius:4px"></div></div>`;
}

function _gpGoalRow(g) {
  // Сводка над списком давно читает `g.progress || {}`, а строка читала поле
  // напрямую: одна цель без прогресса роняла ВЕСЬ список, и владелец видел
  // «Не удалось загрузить цели» вместо девяти исправных целей.
  const p = g.progress || {}, color = _GP_STATE_COLOR[p.state] || 'var(--accent)';
  return `<div class="row tap" onclick="gpOpenGoal(${Number(g.id)})" role="button" tabindex="0">
    <div class="row-ico" style="background:var(--bg-purple-16)">${g.asset_kind === 'bot' ? '🤖' : '📡'}</div>
    <div class="row-body">
      <div class="row-name">${esc(g.name)} <span style="color:${color};font-weight:600;font-size:var(--fs-sm)">${esc(g.state_ru)}</span></div>
      ${_gpBar(p)}
      <div class="row-val">${esc(_gpNum(p.current))} из ${esc(_gpNum(p.target))} · ${esc(String(p.pct))}% · до ${esc(g.deadline_ru)}</div>
    </div><span class="chev">›</span>
  </div>`;
}

// ── Новая цель и правка ────────────────────────────────────────────────────

// pick — «channel:ID» или «bot:ID»: после выполненной цели следующую ставят
// тому же каналу, а не первому в списке.
function gpOpenNew(pick) {
  if (!GP.data) return;
  GP.edit = null;
  const a = GP.data.assets || {}, sel = document.getElementById('gpAsset');
  const busy = new Set((GP.data.goals || []).filter(g => g.status === 'active').map(g => g.asset_kind + ':' + g.asset_id));
  sel.innerHTML = '';
  for (const c of (a.channels || [])) if (!busy.has('channel:' + c.id)) sel.add(new Option(`📡 ${c.name} · ${_gpNum(c.current)}`, 'channel:' + c.id));
  for (const b of (a.bots || [])) if (!busy.has('bot:' + b.id)) sel.add(new Option(`🤖 ${b.name} · ${_gpNum(b.current)}`, 'bot:' + b.id));
  if (!sel.options.length) { toast('У всех ваших каналов и ботов уже есть цель'); return; }
  if (pick && [...sel.options].some(o => o.value === pick)) sel.value = pick;
  document.getElementById('gpAssetWrap').style.display = 'block';
  txt('gpNewSec', 'Новая цель');
  txt('gpNewBtn', '🎯 Поставить цель');
  document.getElementById('gpDays').value = '30';
  document.getElementById('gpNewErr').style.display = 'none';
  document.getElementById('gpNewWrap').style.display = 'block';
  gpAssetChanged();
  document.getElementById('gpNewWrap').scrollIntoView({behavior: 'smooth', block: 'center'});
}

function gpCloseNew() {
  const w = document.getElementById('gpNewWrap');
  if (w) w.style.display = 'none';
}

function _gpPickedAsset() {
  const [kind, id] = (document.getElementById('gpAsset').value || ':').split(':');
  const list = ((GP.data.assets || {})[kind === 'bot' ? 'bots' : 'channels'] || []);
  return {kind, id: Number(id), asset: list.find(x => Number(x.id) === Number(id))};
}

function gpAssetChanged() {
  const {asset} = _gpPickedAsset();
  const cur = asset ? Number(asset.current) : 0;
  txt('gpNowNote', `Сейчас: ${_gpNum(cur)}`);
  // Подсказка по умолчанию — заметный, но достижимый шаг: +50% или +100 человек.
  document.getElementById('gpTarget').value = String(cur + Math.max(100, Math.round(cur * 0.5)));
}

async function gpSaveGoal() {
  const err = document.getElementById('gpNewErr');
  err.style.display = 'none';
  const target = parseInt(document.getElementById('gpTarget').value, 10);
  const days = parseInt(document.getElementById('gpDays').value, 10);
  const btn = document.getElementById('gpNewBtn');
  btn.disabled = true;
  try {
    if (GP.edit) {
      await api(`/api/miniapp/growth/goal/${Number(GP.edit)}/update`, {method: 'POST', body: JSON.stringify({target, days})});
      toast('✅ Цель обновлена');
    } else {
      const {kind, id} = _gpPickedAsset();
      await api('/api/miniapp/growth/goal', {method: 'POST', body: JSON.stringify({asset_kind: kind, asset_id: id, target, days})});
      toast('🎯 Цель поставлена');
    }
    tg.HapticFeedback?.notificationOccurred('success');
    gpLoad();
  } catch (e) {
    err.textContent = errRu(e, 'Не удалось сохранить цель');
    err.style.display = 'block';
  } finally {
    btn.disabled = false;
  }
}

// ── Экран одной цели ───────────────────────────────────────────────────────

// График ряда (дата, число): линия факта и пунктир «от старта к цели».
function _gpChart(g) {
  const pts = (g.series || []).map(([d, v]) => [new Date(d + 'T00:00:00Z').getTime(), Number(v)]);
  if (pts.length < 2) return '<div class="field-note" style="padding:6px 2px">График появится, когда наберётся история за несколько дней.</div>';
  const p = g.progress || {}, W = 320, H = 110, pad = 6;
  const t0 = pts[0][0], t1 = Math.max(pts[pts.length - 1][0], new Date(g.deadline + 'T00:00:00Z').getTime());
  const vals = pts.map(x => x[1]).concat([p.target, p.baseline]);
  const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(1, hi - lo);
  const x = t => pad + (W - 2 * pad) * (t - t0) / Math.max(1, t1 - t0);
  const y = v => H - pad - (H - 2 * pad) * (v - lo) / span;
  const line = pts.map((q, i) => (i ? 'L' : 'M') + x(q[0]).toFixed(1) + ' ' + y(q[1]).toFixed(1)).join(' ');
  const s0 = new Date(g.started_on + 'T00:00:00Z').getTime();
  const plan = `M${x(Math.max(s0, t0)).toFixed(1)} ${y(p.baseline).toFixed(1)} L${x(t1).toFixed(1)} ${y(p.target).toFixed(1)}`;
  const color = _GP_STATE_COLOR[p.state] || 'var(--accent)';
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="График роста и план" style="width:100%;height:auto;display:block;margin:6px 0">
    <path d="${plan}" fill="none" stroke="var(--hint)" stroke-width="1.5" stroke-dasharray="4 4"/>
    <path d="${line}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>
  </svg>
  <div class="field-note" style="padding:0 2px 4px">Сплошная — как растёт на деле, пунктир — как нужно, чтобы успеть${g.asset_kind === 'bot' ? '. У бота ряд собран по дням прихода людей' : ''}</div>`;
}

async function gpOpenGoal(id) {
  const gid = Number(id);
  push('s-growthgoal');
  document.getElementById('gpGoalBody').style.display = 'none';
  document.getElementById('gpGoalHead').innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let g;
  try {
    g = await api(`/api/miniapp/growth/goal/${gid}/plan`);
  } catch (e) {
    document.getElementById('gpGoalHead').innerHTML = errHtml(errRu(e, 'Не удалось загрузить цель'), 'gpOpenGoal(' + esc(gid) + ')');
    return;
  }
  GP.goal = g;
  const p = g.progress || {}, color = _GP_STATE_COLOR[p.state] || 'var(--accent)';
  // Название цели — это ЗАГОЛОВОК КАНАЛА ИЗ TELEGRAM (`growth_plan` берёт его
  // из `title`), то есть внешний текст. Склейка клала его в innerHTML без esc:
  // разметка в названии канала исполнялась бы на экране владельца, а пустое
  // название печаталось словом «undefined» (поймано обходом 14.12.2026).
  txt('gpGoalTitle', '🎯 ' + esc(oneOf(g.name, g.title, 'Цель роста')));
  const chip = (v, l) => `<div class="kpi-chip"><div class="kpi-chip-val">${esc(v)}</div><div class="kpi-chip-lbl">${esc(l)}</div></div>`;
  const pace = p.pace == null ? '—' : String(p.pace).replace('.', ',');
  document.getElementById('gpGoalHead').innerHTML = `
    <div style="font-size:var(--fs-lg);font-weight:600;color:${color}">${esc(g.state_ru)}</div>
    <div style="font-size:var(--fs-md);line-height:1.5;padding:4px 0 6px;white-space:normal">${esc(p.verdict)}</div>
    ${_gpBar(p)}
    <div style="display:flex;gap:8px;padding:6px 0;flex-wrap:wrap">
      ${chip(_gpNum(p.current) + ' / ' + _gpNum(p.target), 'сейчас / цель')}
      ${chip(_gpNum(p.remaining), 'осталось')}
      ${chip(p.days_left > 0 ? _gpNum(p.days_left) : '0', 'дней до срока')}
      ${chip(_gpNum(p.need_per_day), 'нужно в день')}
      ${chip(pace, p.pace_is_recent ? 'в день за неделю' : 'в день в среднем')}
    </div>
    ${_gpChart(g)}`;
  document.getElementById('gpToday').innerHTML = (g.today || []).map((t, i) => `
    <div class="row tap" onclick="gpAct(GP.goal.today[${i}].action)" role="button" tabindex="0">
      <div class="row-ico" style="background:var(--bg-green-16)">${i + 1}</div>
      <div class="row-body"><div class="row-name" style="white-space:normal">${esc(t.text)}</div></div>
      <span class="chev">›</span>
    </div>`).join('');
  txt('gpCoverage', (g.coverage || {}).text || '');
  document.getElementById('gpLevers').innerHTML = (g.levers || []).map((lv, i) => {
    const est = lv.estimate ? `<span style="color:var(--green)">от +${esc(_gpNum(lv.estimate[0]))} до +${esc(_gpNum(lv.estimate[1]))}</span>` : '';
    return `<div class="row tap" onclick="gpAct(GP.goal.levers[${i}].action)" role="button" tabindex="0">
      <div class="row-ico" style="background:${lv.ready ? 'var(--bg-green-16)' : 'var(--bg3)'}">${lv.ready ? '✅' : '⚪'}</div>
      <div class="row-body">
        <div class="row-name" style="white-space:normal">${esc(lv.title)} ${est}</div>
        <div class="row-val" style="white-space:normal">${esc((lv.facts || []).join(' · '))}</div>
        ${lv.missing ? `<div class="row-val" style="white-space:normal;color:var(--orange, #e6a23c)">${esc(lv.missing)}</div>` : ''}
        <div class="row-val" style="white-space:normal;color:var(--hint);font-size:var(--fs-xs)">${esc(lv.estimate_note || '')}</div>
      </div><span class="chev">›</span>
    </div>`;
  }).join('');
  const log = g.log || [];
  document.getElementById('gpLog').innerHTML = log.length ? log.map(o => {
    const after = o.after == null ? '' : ` · за 3 дня после: ${o.after >= 0 ? '+' : ''}${_gpNum(o.after)}`;
    return `<div class="row tap" onclick="openOpDetail(${Number(o.op_id)})" role="button" tabindex="0">
      <div class="row-ico" style="background:var(--bg-blue-16)">📌</div>
      <div class="row-body">
        <div class="row-name" style="white-space:normal">${esc(o.what)}</div>
        <div class="row-val" style="white-space:normal">${esc(o.day_ru)} · <span class="badge ${stb(o.status)[0]}">${stb(o.status)[1]}</span> · ${esc(_gpNum(o.done))} из ${esc(_gpNum(o.total))}${esc(after)}</div>
      </div><span class="chev">›</span>
    </div>`;
  }).join('') + '<div class="field-note" style="padding:8px 4px">«За 3 дня после» — весь прирост за эти дни, а не только от этого действия.</div>'
    : empty('📌', 'Действий по росту ещё не было', 'Начните с первого дела из списка «Сегодня».');
  document.getElementById('gpGoalBody').style.display = 'block';
}

// Действие рычага: сервер называет вид, экран знает, какой раздел открыть.
function gpAct(a) {
  const g = GP.goal;
  if (!a || !g) return;
  switch (a.kind) {
    case 'self_promo': return gpOpenSelfPromo(g.asset_kind, g.asset_id);
    case 'invite':
      openCampaignPlanner();
      if (a.goal) document.getElementById('cpGoal').value = String(a.goal);
      if (a.days) document.getElementById('cpDeadline').value = String(a.days);
      return;
    case 'accounts': return goTab('accounts');
    case 'parser': return openParser();
    case 'va': return openVaAdmin();
    case 'niche': return openNiche();
    case 'growth_agent': return openGrowth();
    case 'seo': return openSeoObj();
    case 'boost': return openBoost();
    case 'edit_goal': return gpEditGoal();
    case 'new_goal': back(); return gpOpenNew(g.asset_kind + ':' + g.asset_id);
    default: return;
  }
}

// Самопиар с уже выбранной целью продвижения.
async function gpOpenSelfPromo(kind, id) {
  await openSelfPromo();
  if (!SPC.data) {
    try { SPC.data = await api('/api/miniapp/selfpromo/overview'); }
    catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось открыть самопиар')); return; }
  }
  const mine = (SPC.data.campaigns || []).find(c => c.target_kind === kind && Number(c.target_ref) === Number(id));
  if (mine) spcOpenEditor(mine.id); else spcOpenEditor(null, {target_kind: kind, target_ref: id});
}

// Форма правки живёт на экране списка целей, поэтому его надо ОТКРЫТЬ, а не
// надеяться, что он остался в истории: план открывают и из уведомления.
function gpEditGoal() {
  const g = GP.goal;
  // Форма правки трогает ЧЕТЫРЕ поля прогресса. Цель без прогресса сюда
  // доходить не должна, но если дойдёт, половина формы уже перерисована, и
  // владелец останется на экране с пустыми полями и без объяснения. Поэтому
  // неполную цель разворачиваем до того, как что-то менять.
  if (!g || !g.progress) { toast('⚠️ Цель ещё не загрузилась, откройте её заново'); return; }
  // А НЕПОЛНЫЙ блок прогресса (пришёл, но без отдельных полей) форму ронять не
  // должен тем более: обход экранов 14.12.2026 поймал здесь
  // `THREW: Cannot read properties of undefined (reading 'current')`.
  const pr = g.progress || {};
  if (typeof CUR !== 'undefined' && CUR === 'growthhub') back(); else push('s-growthhub');
  GP.edit = g.id;
  document.getElementById('gpAssetWrap').style.display = 'none';
  txt('gpNewSec', 'Изменить цель: ' + esc(oneOf(g.name, g.title, 'без названия')));
  txt('gpNewBtn', '💾 Сохранить');
  txt('gpNowNote', pr.current != null
    ? `Сейчас: ${_gpNum(pr.current)} · старт был с ${_gpNum(pr.baseline)}`
    : 'Текущее значение не пришло — цель и срок менять это не мешает.');
  document.getElementById('gpTarget').value = pr.target != null ? String(pr.target) : '';
  const left = Math.max(1, Number(pr.days_left) || 30);
  const sel = document.getElementById('gpDays');
  if (![...sel.options].some(o => o.value === String(left))) sel.add(new Option(`${left} дн. — как сейчас`, String(left)), 0);
  sel.value = String(left);
  document.getElementById('gpNewErr').style.display = 'none';
  document.getElementById('gpNewWrap').style.display = 'block';
  document.getElementById('gpNewWrap').scrollIntoView({behavior: 'smooth', block: 'center'});
}

async function gpDeleteGoal() {
  const g = GP.goal;
  if (!g) return;
  if (!await askConfirm(`Удалить цель «${g.name}»?\nКанал или бот останутся, исчезнет только сама цель и её прогресс.`)) return;
  try {
    await api(`/api/miniapp/growth/goal/${Number(g.id)}/delete`, {method: 'POST', body: '{}'});
    toast('🗑 Цель удалена');
    back();
    gpLoad();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось удалить цель'));
  }
}

// ── Планировщик намерений ─────────────────────────────────────────────────
// `services/intent_planner` разбирает описание на человеческом языке, считает
// запас аккаунтов и прокси и отдаёт план по шагам (семь готовых
// построителей). Дверь была одна, в боте: мини-апп требовал от владельца
// знать, КАКИМ из сорока инструментов решается его задача — то есть ровно то
// знание, ради отсутствия которого этот движок и написан.
const IH_STATUS_RU = {
  draft: 'черновик', ready: 'готова', executing: 'выполняется',
  completed: 'завершена', failed: 'сбой', cancelled: 'отменена',
};

const INTENT_RU = {
  presence: 'Присутствие в гео',
  network: 'Построить сеть',
  audit: 'Проверить и починить',
  sync: 'Синхронизация',
  strike: 'Жалобы и удар',
  visibility: 'Видимость в поиске',
  growth: 'Рост подписчиков',
  broadcast: 'Рассылка',
  custom: 'Своя задача',
};

async function buildIntentPlan() {
  const ta = document.getElementById('intentPlanInput');
  const out = document.getElementById('intentPlanOut');
  if (!ta || !out) return;
  const description = (ta.value || '').trim();
  if (description.length < 3) { toast('❗ Опишите задачу несколькими словами'); return; }
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/intent/plan', {method: 'POST',
      body: JSON.stringify({description})});
  } catch (e) {
    out.innerHTML = errHtml(errRu(e, 'План не собрался'), 'buildIntentPlan()');
    return;
  }
  const p = d.plan || {}, r = d.resources || {};
  const steps = listOf(d, 'steps');
  let h = '<div style="border-left:3px solid var(--accent,#7c3aed);background:var(--bg);border-radius:0 10px 10px 0;padding:10px 12px;line-height:1.55">'
    + '<div style="font-size:var(--fs-md);font-weight:600">'
    + esc(INTENT_RU[d.intent_type] || INTENT_RU.custom)
    + (p.goal ? ' · ' + esc(p.goal) : '') + '</div>';
  // Запас ресурсов — рядом с планом: план на двадцать объектов при трёх
  // живых аккаунтах читается иначе, чем сам по себе.
  h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">Есть: '
    + num(r.accounts_available || 0) + ' '
    + plural(r.accounts_available || 0, 'аккаунт', 'аккаунта', 'аккаунтов')
    + ' · ' + num(r.proxies_available || 0) + ' '
    + plural(r.proxies_available || 0, 'прокси', 'прокси', 'прокси')
    + (r.active_operations ? ' · в работе ' + num(r.active_operations) + ' оп.' : '')
    + '</div>';
  if (!steps.length) {
    h += '<div style="font-size:var(--fs-sm);margin-top:5px">Шагов план не предложил — опишите задачу конкретнее.</div>';
  } else {
    h += '<div style="margin-top:6px">' + steps.map(st =>
      '<div style="font-size:var(--fs-sm);margin-top:3px">' + esc(st) + '</div>').join('') + '</div>';
  }
  if (p.n_accounts_selected != null && p.n_accounts_available != null
      && p.n_accounts_selected < p.n_accounts_available) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px">Для плана берутся '
      + num(p.n_accounts_selected) + ' из ' + num(p.n_accounts_available)
      + ' — остальные не подходят по доверию или без сессии.</div>';
  }
  // Честно: план сохранён или нет. «История» без записи — обещание пустоты.
  h += d.saved
    ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px">Цель сохранена — найдёте её в «Истории целей» ниже.</div>'
    : '<div style="font-size:var(--fs-xs);color:var(--orange);margin-top:6px">⚠️ В историю записать не удалось — план есть только на этом экране.</div>';
  h += _ihToolHtml(d.tool);
  out.innerHTML = h + '</div>';
  if (d.saved) loadIntentHistory();
}

// ── История целей ──────────────────────────────────────────────────────────
// Была только в боте (cb_intent_history). План, собранный в мини-аппе,
// исчезал вместе с закрытым окном. Секция монтируется динамически —
// index.html не растёт.
function _ihMount() {
  let box = document.getElementById('intentHistory');
  if (box) return box;
  const out = document.getElementById('intentPlanOut');
  if (!out || !out.parentNode) return null;
  box = document.createElement('div');
  box.id = 'intentHistory';
  box.style.marginTop = '10px';
  out.parentNode.appendChild(box);
  return box;
}

function _ihRow(it) {
  const st = IH_STATUS_RU[it.status] || it.status || '';
  return '<div class="li" role="button" tabindex="0" onclick="openIntentDetail(' + Number(it.id) + ')">'
    + '<div class="ava ava-purple">🧭</div>'
    + '<div class="li-body"><div class="li-name">' + esc(it.description || 'Без описания') + '</div>'
    + '<div class="li-sub">' + esc(INTENT_RU[it.intent_type] || INTENT_RU.custom)
    + (st ? ' · ' + esc(st) : '')
    + (it.created_at ? ' · ' + dt(it.created_at, 'd') : '') + '</div></div></div>';
}

async function loadIntentHistory() {
  const box = _ihMount();
  if (!box) return;
  box.innerHTML = '<div class="sec" style="margin-top:4px">📜 История целей</div>'
    + '<div style="color:var(--hint);font-size:var(--fs-sm)">Загружаю…</div>';
  try {
    const d = await api('/api/miniapp/intent/history');
    const items = listOf(d, 'intents');
    box.innerHTML = '<div class="sec" style="margin-top:4px">📜 История целей</div>'
      + (items.length
         ? '<div class="lst">' + items.map(_ihRow).join('') + '</div>'
         : '<div style="color:var(--hint);font-size:var(--fs-sm)">Пока пусто — соберите первый план выше.</div>');
  } catch (e) {
    // Пустой список вместо сбоя прочитался бы как «целей не было».
    box.innerHTML = '<div class="sec" style="margin-top:4px">📜 История целей</div>'
      + '<div style="color:var(--orange);font-size:var(--fs-sm)">⚠️ Не удалось прочитать: '
      + esc(errRu(e, 'ответ не пришёл'))
      + ' <button class="btn btn-s" onclick="loadIntentHistory()">↺ Повторить</button></div>';
  }
}

async function openIntentDetail(id) {
  const out = document.getElementById('intentPlanOut');
  if (!out) return;
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  let d;
  try {
    d = await api('/api/miniapp/intent/' + Number(id));
  } catch (e) {
    out.innerHTML = errHtml(errRu(e, 'Цель не открылась'), 'openIntentDetail()');
    return;
  }
  const steps = listOf(d, 'steps');
  let h = '<div style="border-left:3px solid var(--accent,#7c3aed);background:var(--bg);border-radius:0 10px 10px 0;padding:10px 12px;line-height:1.55">'
    + '<div style="font-size:var(--fs-md);font-weight:600">'
    + esc(INTENT_RU[d.intent_type] || INTENT_RU.custom)
    + (d.description ? ' · ' + esc(d.description) : '') + '</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px">'
    + esc(IH_STATUS_RU[d.status] || d.status || '')
    + (d.created_at ? ' · ' + dt(d.created_at, 'd') : '') + '</div>';
  h += steps.length
    ? '<div style="margin-top:6px">' + steps.map(st =>
        '<div style="font-size:var(--fs-sm);margin-top:3px">' + esc(st) + '</div>').join('') + '</div>'
    : '<div style="font-size:var(--fs-sm);margin-top:5px">Шагов в этой цели не сохранилось.</div>';
  // Запас ресурсов тут не показываем: он был верен на момент сборки плана,
  // а сейчас другой — старое число выдало бы себя за сегодняшнее.
  h += _ihForecastHtml(d.forecast);
  h += _ihGateHtml(d.gate);
  h += _ihStrategyHtml(Number(d.id), d.strategy, listOf(d, 'strategies'));
  h += _ihToolHtml(d.tool);
  h += _ihLifeHtml(Number(d.id), d.status, listOf(d, 'statuses'));
  out.innerHTML = h + '</div>';
}

// Запускается ли это вообще. Бот перед запуском считает ворота и называет
// причины отказа; экран об этом молчал, и «план готов» читалось как «можно
// запускать» там, где нужна ручная проверка.
function _ihGateHtml(g) {
  if (!g || !g.known) return '';
  if (g.go) return '<div style="font-size:var(--fs-sm);color:var(--green);margin-top:6px">'
    + '✅ Запуск разрешён' + ((g.warnings || []).length
      ? ' · с оговорками: ' + esc(g.warnings.join('; ')) : '') + '</div>';
  return '<div style="font-size:var(--fs-sm);color:var(--red);margin-top:6px">'
    + '🛑 Автозапуск недоступен' + ((g.blockers || []).length
      ? ': ' + esc(g.blockers.join('; ')) : ' — нужна ручная проверка') + '</div>';
}

// Жизненный цикл цели: закрыть её руками и сказать, помогло ли. И то и
// другое умел только бот, а в мини-аппе цель висела «запланированной».
function _ihLifeHtml(id, status, statuses) {
  if (!id) return '';
  if (status === 'completed' || status === 'failed' || status === 'cancelled') {
    return '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:8px">'
      + 'Цель закрыта: ' + esc(IH_STATUS_RU[status] || status) + '</div>'
      + (status === 'completed' ? _ihFeedbackHtml(id) : '');
  }
  return '<div style="margin-top:8px">'
    + '<div style="font-size:var(--fs-xs);color:var(--hint);margin-bottom:4px">Закрыть цель</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap">'
    + statuses.map(st => '<div class="chip" onclick="setIntentStatus(' + id + ','
      + JSON.stringify(st.key) + ')">' + esc(st.title) + '</div>').join('')
    + '</div><div id="ihLifeMsg" style="font-size:var(--fs-sm);color:var(--hint);padding-top:4px"></div></div>';
}

function _ihFeedbackHtml(id) {
  return '<div style="margin-top:6px">'
    + '<div style="font-size:var(--fs-xs);color:var(--hint);margin-bottom:4px">Помогло?</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap">'
    + '<div class="chip" onclick="sendIntentFeedback(' + id + ',true)">Да</div>'
    + '<div class="chip" onclick="sendIntentFeedback(' + id + ',false)">Нет</div>'
    + '</div><div id="ihLifeMsg" style="font-size:var(--fs-sm);color:var(--hint);padding-top:4px"></div></div>';
}

function _ihLifeNote(text, bad) {
  const el = document.getElementById('ihLifeMsg');
  if (!el) return;
  el.style.color = bad ? 'var(--red)' : 'var(--hint)';
  el.textContent = text;
}

async function setIntentStatus(id, status) {
  if (!await askConfirm('Закрыть цель? Она уйдёт из работы и останется в истории '
      + 'с этой отметкой.')) return;
  _ihLifeNote('Записываю…', false);
  try {
    await api('/api/miniapp/intent/' + Number(id) + '/status',
      {method:'POST', body:JSON.stringify({status: status})});
    await loadIntentHistory();
    await openIntentDetail(Number(id));
  } catch(e) {
    _ihLifeNote('⚠️ ' + errRu(e,'Состояние не записалось'), true);
  }
}

async function sendIntentFeedback(id, helpful) {
  _ihLifeNote('Записываю…', false);
  try {
    await api('/api/miniapp/intent/' + Number(id) + '/feedback',
      {method:'POST', body:JSON.stringify({helpful: !!helpful})});
    _ihLifeNote(helpful ? '✅ Спасибо, учтём' : '✅ Записал, что не помогло', false);
    await loadIntentHistory();
  } catch(e) {
    _ihLifeNote('⚠️ ' + errRu(e,'Отзыв не записался'), true);
  }
}

// Дверь к инструменту: план называл шаги, а открыть его было негде. Имя
// открывашки и подпись приходят с сервера (intent_planner.MINIAPP_TOOLS) —
// второй копии списка в экране нет.
function _ihToolHtml(tool) {
  if (!tool || !tool.open) return '';
  return '<button class="btn btn-s" style="width:100%;margin-top:8px" '
    + 'onclick="openIntentTool(' + JSON.stringify(String(tool.open)) + ')">'
    + esc(tool.label || 'Открыть инструмент') + '</button>';
}

function openIntentTool(name) {
  const fn = window[name];
  // Мёртвая кнопка молчала бы: экран ещё не загружен — скажем словами.
  if (typeof fn !== 'function') {
    toast('⚠️ Раздел ещё не загрузился — попробуйте ещё раз');
    return;
  }
  fn();
}

// Прогноз: срок, риск и шанс успеха. Считает движок (forecast_execution) —
// здесь только подписи. Пустой прогноз не рисуем: нули выглядели бы расчётом.
function _ihForecastHtml(f) {
  if (!f || f.duration_minutes == null) return '';
  const pct = v => (v == null) ? '—' : Math.round(Number(v) * 100) + '%';
  return '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">'
    + '⏱ примерно ' + num(f.duration_minutes) + ' '
    + plural(f.duration_minutes, 'минута', 'минуты', 'минут')
    + ' · риск ' + pct(f.risk_score)
    + ' · шанс успеха ' + pct(f.success_probability)
    + '</div>';
}

// Выбор стратегии: настройка с реальным влиянием на срок и риск. Была только
// в боте, мини-апп всегда писал «сбалансированную».
function _ihStrategyHtml(id, cur, choices) {
  if (!id || !choices.length) return '';
  const hint = (choices.find(c => c.key === cur) || {}).hint || '';
  return '<div style="margin-top:8px">'
    + '<div style="font-size:var(--fs-xs);color:var(--hint);margin-bottom:4px">Стратегия</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap">'
    + choices.map(c => '<div class="chip' + (c.key === cur ? ' on' : '') + '" '
        + 'role="button" tabindex="0" style="min-height:36px" '
        + 'onclick="setIntentStrategy(' + id + ',' + JSON.stringify(c.key) + ')">'
        + esc(c.label) + '</div>').join('')
    + '</div>'
    + (hint ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:4px">'
              + esc(hint) + '</div>' : '')
    + '</div>';
}

async function setIntentStrategy(id, key) {
  const out = document.getElementById('intentPlanOut');
  try {
    await api('/api/miniapp/intent/' + Number(id) + '/strategy',
      {method: 'POST', body: JSON.stringify({strategy: key})});
    toast('✅ Стратегия сохранена');
    // Перечитываем карточку, а не правим её на месте: прогноз пересчитывает
    // сервер, и показать свой вариант значило бы угадать его.
    openIntentDetail(id);
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Стратегия не сохранена'));
    if (out) openIntentDetail(id);
  }
}

// Карточка «Ресурсы в экосистеме» открытой цели. Жила в монолите, хотя
// рисует кусок ЭТОГО экрана и зовётся только отсюда.
function gpMembershipCard(m) {
  if (!m) return '';
  const state = m.unavailable_check ? 'Не удалось проверить связи. Откройте план заново.' :
    `В экосистеме: ${num(m.linked)} · Без связи: ${num(m.missing)}` +
    (m.unavailable ? ` · Недоступно в каталоге: ${num(m.unavailable)}` : '');
  return '<div class="card"><strong>Ресурсы в экосистеме</strong><p role="status">' + state + '</p>' +
    (m.shared ? '<p class="hint">Связи общей экосистемы проверяются вручную.</p>' :
      m.missing && /^[a-f0-9]{64}$/.test(m.revision) ?
      `<button class="btn btn-s" style="min-height:44px" onclick="gpRestoreMembership(this,'${m.revision}',${Number(m.missing)})">Связать готовые ресурсы</button>` : '') + '</div>';
}
