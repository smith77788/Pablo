// ── Модуль «Инфраструктура» (screens/infra.js) ─────────────────────────────
// Вкладки «Пулы и аудит», «Топология» и полный журнал аудита.
//
// Что было не так (10.11.2026, скриншоты владельца):
//   • пулы нельзя было создать: пустой экран отправлял «назначить на карточке
//     аккаунта», а такой настройки в мини-аппе не было нигде — только в боте;
//   • журнал показывал латиницу («warmup», «day 8») и красный крестик без
//     причины, десять строк, без фильтра и без перехода к операции;
//   • карта связей печатала все каналы аккаунта одной строкой через запятую.
//
// Файл — классический скрипт: грузится после основного блока index.html и
// делит с ним глобальную область (api, esc, escJs, num, plural, txt, push…).
'use strict';

// В operation_audit.action попадает не только тип операции (его переводит
// opRu), но и собственные действия воркера и прогрева. Сервер присылает
// готовую подпись (action_ru); словарь — запасной путь для старых ответов.
const AUDIT_RU = {
  gp_create_bot:     'создан бот',
  gp_create_group:   'создана группа',
  gp_create_channel: 'создан канал',
  join:              'вступление',
  leave:             'выход',
  publish:           'публикация',
  view:              'просмотры',
  reaction:          'реакции',
  warmup:            'прогрев аккаунта',
  peer_flood:        'спам-ограничение Telegram',
};
function auditRu(a) { return AUDIT_RU[String(a || '').toLowerCase()] || opRu(a); }

const _AUDIT_TONE = {
  ok:   {ico: '✅', bg: '52,211,153'},
  warn: {ico: '⚠️', bg: '251,191,36'},
  fail: {ico: '❌', bg: '248,113,113'},
};
// Тон строки, если сервер старый и tone не прислал.
function _auditTone(a) {
  if (a.tone) return a.tone;
  const r = String(a.result || '').toLowerCase();
  if (['success', 'ok', 'done', 'requested'].includes(r)) return 'ok';
  if (['partial', 'flood_wait', 'skipped'].includes(r)) return 'warn';
  return 'fail';
}

// Строка журнала. Нажатие разворачивает подробности: причина сбоя по-русски,
// исходный текст ошибки, аккаунт и операция — с переходом в них.
function infraAuditRowHtml(a) {
  const kind = _auditTone(a);
  const tone = _AUDIT_TONE[kind] || _AUDIT_TONE.fail;
  const when = a.occurred_at ? dt(a.occurred_at) : '';
  const short = v => v.length > 64 ? v.slice(0, 63) + '…' : v;
  const sub = [when, a.account_label, a.target].filter(Boolean).map(v => esc(short(String(v)))).join(' · ');
  return `<details><summary class="row tap" style="min-height:44px">
      <div class="row-ico" style="background:rgba(${tone.bg},.16)">${tone.ico}</div>
      <div class="row-body" style="min-width:0;overflow-wrap:anywhere">
        <div class="row-name">${esc(a.action_ru || auditRu(a.action))}</div>
        <div class="row-val wrap">${sub}</div>
        ${kind !== 'ok' && a.error_ru ? `<div class="row-val wrap">${esc(short(String(a.error_ru)))}</div>` : ''}
      </div></summary>${_infraAuditDetail(a)}</details>`;
}
function _infraAuditDetail(a) {
  const line = (k, v) => v ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:4px"><b>${esc(k)}:</b> ${v}</div>` : '';
  const btns = [];
  if (a.operation_id) btns.push(`<button class="mini-btn" onclick="openOpDetail(${Number(a.operation_id)})">📋 Операция #${Number(a.operation_id)}</button>`);
  if (a.account_id) btns.push(`<button class="mini-btn" onclick="openAccount(${Number(a.account_id)})">👤 Аккаунт</button>`);
  return `<div style="margin-top:6px;padding:8px 10px;border-radius:10px;background:var(--bg)">`
    + line('Итог', esc(a.result_ru || a.result || ''))
    + line('Объект', `<span style="overflow-wrap:anywhere">${esc(a.target || '')}</span>`)
    + line('Аккаунт', esc(a.account_label || '') + (a.account_pool ? ` · пул «${esc(infraPoolLabel(a.account_pool))}»` : ''))
    + line('Пауза Telegram', a.flood_wait_s ? `${num(a.flood_wait_s)} с` : '')
    + line('Длительность', a.duration_ms ? `${num(a.duration_ms)} мс` : '')
    + line('Технические подробности', a.error_raw ? `<code style="word-break:break-word">${esc(a.error_raw)}</code>` : '')
    + (btns.length ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">${btns.join('')}</div>` : '')
    + `</div>`;
}
// ── Пулы ────────────────────────────────────────────────────────────────────
const INFRA_SYS_POOLS = {primary: 'Основной', monitoring: 'Под наблюдением', cooldown: 'На остывании'};
function infraPoolLabel(p) { return p ? (INFRA_SYS_POOLS[p] || p) : 'Без пула'; }
let INFRA_POOLS = [];          // последняя сводка пулов: для выбора пула в диалогах
let INFRA_UNPOOLED = {total: 0, alive: 0};

function _infraPoolRow(p, i) {
  const bits = [`${num(p.total)} ${plural(p.total, 'аккаунт', 'аккаунта', 'аккаунтов')}`];
  if (p.alive !== p.total) bits.push(`рабочих ${num(p.alive)}`);
  if (p.cooldown) bits.push(`на паузе ${num(p.cooldown)}`);
  if (p.dead) bits.push(`потеряно ${num(p.dead)}`);
  if (p.avg_trust != null) bits.push(`траст ${p.avg_trust}%`);
  const health = p.total ? p.alive / p.total : 0;
  const ico = p.system ? ({primary: '🟢', monitoring: '🟡', cooldown: '🔴'}[p.pool] || '🗂') : '🗂';
  return `<div class="row">
      <div class="row-ico tap" style="background:var(--bg-blue-16)" onclick="infraPoolOpen(${i})">${ico}</div>
      <div class="row-body tap" onclick="infraPoolOpen(${i})" role="button" tabindex="0">
        <div class="row-name">${esc(p.label || infraPoolLabel(p.pool))}</div>
        <div class="row-val">${bits.join(' · ')}</div>
        ${p.hint ? `<div class="row-val" style="opacity:.7">${esc(p.hint)}</div>` : ''}
        <div style="height:4px;border-radius:2px;background:var(--sep);margin-top:6px;overflow:hidden">
          <div style="height:100%;width:${Math.round(health * 100)}%;background:var(--${health >= .8 ? 'green' : health >= .5 ? 'orange' : 'red'})"></div>
        </div>
      </div>
      <div class="row-right"><button class="icon-btn sm" onclick="infraPoolMenu(${i})" aria-label="Действия с пулом" title="Действия с пулом">⋯</button></div>
    </div>`;
}

async function openInfra() {
  push('s-infra');
  txt('infraStats', '<div class="spin-wrap"><div class="spin"></div></div>');
  txt('infraPools', '');
  txt('infraAudit', '');
  infraPressure();
  try {
    const d = await api('/api/miniapp/infra');
    // Каждое число открывает свой список.
    const iCard = (val, lbl, style, go) =>
      `<div class="kpi-card tap-card" onclick="${go}" role="button" tabindex="0">`
      + `<div class="kpi-val"${style ? ` style="${style}"` : ''}>${num(val)}</div>`
      + `<div class="kpi-lbl">${lbl} ›</div></div>`;
    txt('infraStats',
        iCard(d.active_accounts || 0, 'Активных акк', kpiTone(d.active_accounts, 'green'), "healthGoAccounts('active','')")
      + iCard(d.flood_24h || 0, 'Флуд 24ч', kpiTone(d.flood_24h, 'orange'), 'openHealth()')
      + iCard(d.ops_24h || 0, 'Операций 24ч', '', 'openOps()')
      + iCard(d.warmup_active || 0, 'На прогреве', '', 'openWarmup()')
      + iCard(d.fails_24h || 0, 'Сбоев 24ч', kpiTone(d.fails_24h, 'red'), "openInfraAudit('fail','24h')"));
    txt('m-infra-val', `${d.active_accounts || 0} акк · ${d.flood_24h || 0} флуд`);

    INFRA_POOLS = d.pools_full || (d.pools || []).map(p => ({pool: p.pool, label: infraPoolLabel(p.pool), total: p.cnt, alive: p.cnt}));
    INFRA_UNPOOLED = d.unpooled || {total: 0, alive: 0};
    const actions = `<div style="display:flex;gap:8px;flex-wrap:wrap;padding:4px 16px 10px">
        <button class="mini-btn" onclick="infraPoolCreate()">➕ Новый пул</button>
        <button class="mini-btn" onclick="infraPoolRebalance()">⚖️ Разложить по здоровью</button>
      </div>`;
    if (d.pools_error) {
      // «Пулов пока нет» на сбое чтения — это обещание, что их нет.
      txt('infraPools', errHtml('Пулы не прочитались: ' + d.pools_error,
        'openInfra()'));
    } else if (!INFRA_POOLS.length) {
      // Пул — колонка аккаунта, а не отдельная сущность: «пустого пула» не
      // бывает. Поэтому создание = сразу назначить кого-то.
      txt('infraPools', actions + empty('📦', 'Пулов пока нет',
        'Пул — группа аккаунтов под одну задачу: «Инвайт», «Прогрев», «Резерв». Откройте пул в списке аккаунтов, выберите «Весь срез» — и любое массовое действие пойдёт только по нему',
        {label: '➕ Создать пул', fn: 'infraPoolCreate()'}));
    } else {
      txt('infraPools', actions + INFRA_POOLS.map(_infraPoolRow).join('')
        + (INFRA_UNPOOLED.total ? `<div class="row tap" onclick="healthGoAccounts('all','','__none__')" role="button" tabindex="0">
            <div class="row-ico" style="background:var(--sep)">⚪</div>
            <div class="row-body"><div class="row-name">Без пула</div>
              <div class="row-val">${num(INFRA_UNPOOLED.total)} ${plural(INFRA_UNPOOLED.total, 'аккаунт', 'аккаунта', 'аккаунтов')} не входят ни в один пул</div></div>
            <div class="row-right"><button class="mini-btn" onclick="event.stopPropagation();infraPoolCreate()">В пул</button></div>
          </div>` : ''));
    }
    const audit = d.audit || [];
    if (d.audit_error) {
      // «Записей пока нет» и «журнал не прочитался» — разные вещи.
      txt('infraAudit', errHtml('Журнал действий не прочитался: ' + d.audit_error,
        'openInfra()'));
    } else txt('infraAudit', audit.length
      ? audit.map(a => infraAuditRowHtml(a)).join('')
        + `<div class="row tap" onclick="openInfraAudit()" role="button" tabindex="0"><div class="row-body"><div class="row-name" style="color:var(--blue)">Весь журнал с фильтрами ›</div></div></div>`
      : empty('📋', 'Записей пока нет', 'Здесь появятся последние действия над аккаунтами и операциями'));
  } catch (e) {
    txt('infraStats', '');
    txt('infraAudit', errHtml(errRu(e), 'openInfra()'));
  }
}

// ИИ-аналитик инфраструктуры. Шесть анализаторов `services/infra_copilot`
// (доверие аккаунтов, прокси, очередь, запас мощности, память, время суток)
// имели дверь только в Telegram-боте: экран «Инфра» показывал СОСТОЯНИЕ и ни
// одного вывода — почему доверие падает и что делать.
let ICO_ROWS = [], ICO_TOTAL = null, ICO_BY_SEV = null;
async function infraCopilot(more) {
  if (!more) {
    ICO_ROWS = []; ICO_TOTAL = null;
    txt('infraCopilot', '<div class="spin-wrap"><div class="spin"></div></div>');
  }
  try {
    const d = await api('/api/miniapp/infra/copilot?offset=' + ICO_ROWS.length);
    ICO_ROWS = ICO_ROWS.concat(listOf(d, 'items'));
    ICO_TOTAL = totalOf(d, ICO_ROWS);
    ICO_BY_SEV = (d && d.by_severity) || null;
  } catch (e) {
    txt('infraCopilot', errHtml(errRu(e, 'Разбор не прошёл'), 'infraCopilot()'));
    return;
  }
  _infraCopilotRender();
  window['icoSnoozeLoad'] && window['icoSnoozeLoad']();
}

// Выключатель предупреждений аналитика. Разбор в мини-аппе есть, а управлять
// его уведомлениями было нечем: кнопки «😴 1ч / 6ч / 24ч» жили только под
// сообщением бота. Состояние — в `window._ICS`.
async function icoSnoozeLoad() {
  const box = document.getElementById('infraCopilot');
  if (!box) return;
  let row = document.getElementById('icoSnooze');
  if (!row) {
    row = document.createElement('div');
    row.id = 'icoSnooze';
    row.style.cssText = 'padding:4px 16px 10px';
    box.parentNode.insertBefore(row, box.nextSibling);
  }
  try {
    window._ICS = await api('/api/miniapp/infra/copilot/snooze');
    icoSnoozeRender();
  } catch (e) {
    row.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">'
      + esc(errRu(e, 'Состояние уведомлений неизвестно')) + '</div>';
  }
}

function icoSnoozeRender() {
  const row = document.getElementById('icoSnooze');
  const d = window._ICS || {};
  if (!row) return;
  if (d.snoozed) {
    row.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding-bottom:4px">'
      + '🔕 Предупреждения аналитика молчат ещё ' + esc(d.remaining || '') + '</div>'
      + '<button class="mini-btn" onclick="icoSnoozeSet(0)">🔔 Присылать снова</button>';
    return;
  }
  row.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding-bottom:4px">'
    + '🔔 Предупреждения аналитика приходят</div>'
    + (d.options || [{hours:1,label:'1 час'}]).map(o =>
        '<button class="mini-btn" style="margin-right:6px" onclick="icoSnoozeSet('
        + Number(o.hours) + ')">😴 ' + esc(o.label) + '</button>').join('');
}

async function icoSnoozeSet(hours) {
  try {
    const r = await api('/api/miniapp/infra/copilot/snooze',
      {method:'POST', body: JSON.stringify({hours: Number(hours)})});
    toast(r.message || 'Готово');
    const st = window._ICS || {};
    st.snoozed = !!r.snoozed; st.remaining = r.remaining || '';
    window._ICS = st;
    icoSnoozeRender();
  } catch (e) { toast('❗ ' + errRu(e, 'Не удалось изменить уведомления')); }
}
function _infraCopilotRender() {
  const sev = ICO_BY_SEV || {};
  let out = '';
  // Счётчики приходят по ВСЕМУ разбору, а не по странице: «критичных: 1» не
  // должно превращаться в ноль от прокрутки.
  if (ICO_TOTAL) {
    out += UI.stats([
      {ico: '🔴', label: 'Критично', value: num(sev.critical || 0)},
      {ico: '🟠', label: 'Предупреждений', value: num(sev.warning || 0)},
      {ico: '🟢', label: 'Возможностей', value: num(sev.opportunity || 0)},
    ]);
  }
  if (!ICO_ROWS.length) {
    out += `<div class="lst"><div class="row"><div class="row-body">
      <div class="row-name">✅ Разбор не нашёл проблем</div>
      <div class="row-val" style="white-space:normal">Доверие аккаунтов, прокси, очередь операций и запас мощности — в норме. Разбор идёт по шести направлениям и смотрит на последние сутки.</div>
    </div></div></div>`;
  } else {
    out += '<div class="lst">' + ICO_ROWS.map(r => `
      <div class="row">
        <div class="row-body">
          <div class="row-name">${esc(r.severity_label || '')} ${esc(r.title || '')}</div>
          <div class="row-val" style="white-space:normal">${esc(r.explanation || '')}</div>
          <div class="row-val" style="white-space:normal;color:var(--hint)">💡 ${esc(r.recommendation || '')}</div>
          <div class="row-val" style="color:var(--hint)">${esc(r.category_label || '')}</div>
        </div>
      </div>`).join('') + '</div>'
      + moreBtn(ICO_ROWS.length, ICO_TOTAL, 'infraCopilot(1)');
  }
  out += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="infraCopilot()">↺ Разобрать заново</button>`;
  txt('infraCopilot', out);
}

// Давление на инфраструктуру. `services/infra_pressure` — единственная цифра
// продукта, отвечающая «можно ли сейчас запускать массовое»: балл 0–100 по
// кулдаунам, ограничениям, плотности флуда, глубине очереди, сбоям прокси и
// падению доверия. Три двери к нему были в боте, в мини-аппе — ни одной, и
// массовые операции запускались вслепую.
async function infraPressure() {
  txt('infraPressure', '<div class="spin-wrap"><div class="spin"></div></div>');
  let d;
  try {
    d = await api('/api/miniapp/infra/pressure');
  } catch (e) {
    txt('infraPressure', errHtml(errRu(e, 'Давление не посчитано'), 'infraPressure()'));
    return;
  }
  if (d.failed) {
    // Движок fail-soft и при сбое отдаёт балл 0. Ноль читается как «всё
    // спокойно», поэтому сбой говорим словами, а балл не показываем.
    txt('infraPressure', errHtml('Давление не посчиталось — показать ноль было бы неправдой.',
                                 'infraPressure()'));
    return;
  }
  const score = d.score || 0;
  const col = score >= 81 ? 'var(--red)' : score >= 61 ? 'var(--orange)'
            : score >= 31 ? 'var(--yellow,#eab308)' : 'var(--green)';
  const bd = d.breakdown || {};
  let out = '<div class="card" style="padding:12px;margin:0 0 8px">'
    + '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px">'
    + '<div style="font-size:26px;font-weight:700;color:' + col + '">' + num(score) + '<span style="font-size:var(--fs-base);color:var(--hint)">/100</span></div>'
    + '<div style="font-size:var(--fs-md);color:' + col + '">' + esc((d.level_emoji || '') + ' ' + (d.level_label || '')) + '</div></div>'
    + '<div style="height:8px;border-radius:5px;background:var(--bg2);margin:8px 0 2px;overflow:hidden">'
    + '<div style="height:100%;width:' + Math.max(2, Math.min(100, score)) + '%;background:' + col + '"></div></div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint)">' + esc(infraPressureHint(score)) + '</div></div>';
  const comp = listOf(d, 'components');
  if (comp.length) {
    out += '<div class="lst">' + comp.map(c =>
      '<div class="row"><div class="row-body"><div class="row-name">' + esc(c.label) + '</div>'
      + '<div class="row-val">' + num(c.score) + '/100</div></div></div>').join('') + '</div>';
  }
  out += UI.stats([
    {ico: '⏳', label: 'На кулдауне', value: num(bd.cooldown_accounts || 0)},
    {ico: '⛔️', label: 'С ограничениями', value: num(bd.restricted_accounts || 0)},
    {ico: '📉', label: 'Низкое доверие', value: num(bd.low_trust_accounts || 0)},
    {ico: '⚙️', label: 'Операций в работе', value: num(bd.active_ops || 0)},
  ]);
  const pools = listOf(d, 'pools');
  if (pools.length > 1) {
    out += '<div class="sec" style="margin:8px 0 4px;padding:0">По пулам</div><div class="lst">'
      + pools.map(p =>
        '<div class="row"><div class="row-body"><div class="row-name">'
        + esc((p.pressure_emoji || '') + ' ' + (p.label || p.pool)) + '</div>'
        + '<div class="row-val">' + num(p.score) + '/100 · ' + num(p.accounts || 0) + ' '
        + plural(p.accounts || 0, 'аккаунт', 'аккаунта', 'аккаунтов') + '</div></div></div>').join('')
      + '</div>';
  }
  txt('infraPressure', out);
}
function infraPressureHint(score) {
  if (score >= 81) return 'Критическая нагрузка — массовые операции сейчас лучше не запускать.';
  if (score >= 61) return 'Высокая нагрузка — снизьте темп и число целей.';
  if (score >= 31) return 'Умеренная нагрузка — массовое можно, но следите за флудом.';
  return 'Запас есть — массовые операции можно запускать.';
}

// Советник инфраструктуры (`services/infra_advisor`): проверка флота
// правилами. Отдаёт готовую русскую карточку «что не так и куда идти чинить»;
// дверей было две, обе в боте.
let IAD_ROWS = [], IAD_TOTAL = null, IAD_BY_SEV = null;
async function infraAdvice(more) {
  if (!more) {
    IAD_ROWS = []; IAD_TOTAL = null;
    txt('infraAdvice', '<div class="spin-wrap"><div class="spin"></div></div>');
  }
  try {
    const d = await api('/api/miniapp/infra/advice?offset=' + IAD_ROWS.length);
    IAD_ROWS = IAD_ROWS.concat(listOf(d, 'items'));
    IAD_TOTAL = totalOf(d, IAD_ROWS);
    IAD_BY_SEV = (d && d.by_severity) || null;
  } catch (e) {
    txt('infraAdvice', errHtml(errRu(e, 'Проверка не прошла'), 'infraAdvice()'));
    return;
  }
  _infraAdviceRender();
}
function _infraAdviceRender() {
  const sev = IAD_BY_SEV || {};
  let out = '';
  if (IAD_TOTAL) {
    out += UI.stats([
      {ico: '🔴', label: 'Критично', value: num(sev.critical || 0)},
      {ico: '🟠', label: 'Предупреждений', value: num(sev.warning || 0)},
      {ico: '🔵', label: 'К сведению', value: num(sev.info || 0)},
    ]);
  }
  if (!IAD_ROWS.length) {
    out += `<div class="lst"><div class="row"><div class="row-body">
      <div class="row-name">✅ Правила ничего не нашли</div>
      <div class="row-val" style="white-space:normal">Долгих кулдаунов, тяжёлого флуда, мёртвых прокси и провалов доверия нет.</div>
    </div></div></div>`;
  } else {
    out += '<div class="lst">' + IAD_ROWS.map(r => `
      <div class="row">
        <div class="row-body">
          <div class="row-name">${esc((r.icon || '') + ' ' + (r.title || ''))}</div>
          <div class="row-val" style="white-space:normal">${esc(r.text || '')}</div>
          <div class="row-val" style="color:var(--hint)">${esc(r.severity_label || '')}</div>
        </div>
      </div>`).join('') + '</div>'
      + moreBtn(IAD_ROWS.length, IAD_TOTAL, 'infraAdvice(1)');
  }
  out += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="infraAdvice()">↺ Проверить заново</button>`;
  txt('infraAdvice', out);
}

function infraPoolOpen(i) {
  const p = INFRA_POOLS[i];
  if (p) healthGoAccounts('all', '', p.pool);
}

async function infraPoolMenu(i) {
  const p = INFRA_POOLS[i];
  if (!p) return;
  const lbl = p.label || infraPoolLabel(p.pool);
  const choice = await askChoice(`Пул «${lbl}»`, [
    {value: 'open', label: '📱 Открыть аккаунты пула', sub: 'список, где можно выбрать «Весь срез» и запустить массовое действие'},
    {value: 'add', label: '➕ Добавить аккаунты без пула', sub: INFRA_UNPOOLED.total ? `сейчас без пула: ${num(INFRA_UNPOOLED.total)}` : 'аккаунтов без пула нет'},
    {value: 'pick', label: '☑️ Добавить выбранные аккаунты', sub: 'откроется список аккаунтов в режиме выбора'},
    {value: 'journal', label: '📋 Журнал этого пула'},
    {value: 'rename', label: '✏️ Переименовать', sub: 'имя существующего пула — объединит два пула в один'},
    {value: 'dissolve', label: '🗑 Распустить пул', sub: 'аккаунты останутся, у них снимется пул'},
  ]);
  if (!choice) return;
  if (choice === 'open') return infraPoolOpen(i);
  if (choice === 'journal') return openInfraAudit('all', '7d', p.pool);
  if (choice === 'pick') return infraPickAccounts();
  try {
    if (choice === 'add') {
      if (!INFRA_UNPOOLED.total) { toast('Все аккаунты уже в пулах'); return; }
      if (!await askConfirm(`Добавить в пул «${lbl}» все аккаунты без пула (${num(INFRA_UNPOOLED.total)})?`)) return;
      const r = await api('/api/miniapp/infra/pools/assign', {method: 'POST',
        body: JSON.stringify({pool: p.pool, mode: 'unpooled'})});
      toast(`✅ В пул «${lbl}» добавлено: ${num(r.count || 0)}`);
    } else if (choice === 'rename') {
      const name = await askPrompt(`Новое название пула «${lbl}»`, {value: lbl, placeholder: 'Например: Инвайт'});
      if (!name || !name.trim() || name.trim() === lbl) return;
      const r = await api('/api/miniapp/infra/pools/rename', {method: 'POST',
        body: JSON.stringify({from: p.pool, to: name.trim()})});
      toast(`✅ Пул переименован в «${r.label}» · аккаунтов: ${num(r.count || 0)}`);
    } else if (choice === 'dissolve') {
      if (!await askConfirm(`Распустить пул «${lbl}»? У ${num(p.total)} ${plural(p.total, 'аккаунта', 'аккаунтов', 'аккаунтов')} снимется пул, сами аккаунты останутся.`)) return;
      const r = await api('/api/miniapp/infra/pools/dissolve', {method: 'POST',
        body: JSON.stringify({pool: p.pool})});
      toast(`✅ Пул распущен · аккаунтов: ${num(r.count || 0)}`);
    }
    openInfra();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

// Создать пул. Пул живёт на аккаунтах, поэтому создать его — значит сразу
// назначить: всем без пула или выбранным в списке.
async function infraPoolCreate() {
  const name = await askPrompt('Название нового пула', {placeholder: 'Например: Инвайт, Прогрев, Резерв'});
  if (!name || !name.trim()) return;
  const how = await askChoice(`Кого положить в пул «${name.trim()}»?`, [
    {value: 'unpooled', label: `Все аккаунты без пула (${num(INFRA_UNPOOLED.total || 0)})`,
     sub: 'быстрый способ разложить новые аккаунты'},
    {value: 'pick', label: 'Выбрать аккаунты в списке', sub: 'отметьте нужные и нажмите «🗂 В пул»'},
  ]);
  if (!how) return;
  if (how === 'pick') { INFRA_PENDING_POOL = name.trim(); return infraPickAccounts(); }
  if (!INFRA_UNPOOLED.total) { toast('Аккаунтов без пула нет — выберите аккаунты в списке'); return; }
  try {
    const r = await api('/api/miniapp/infra/pools/assign', {method: 'POST',
      body: JSON.stringify({pool: name.trim(), mode: 'unpooled'})});
    toast(`✅ Пул «${r.label}» создан · аккаунтов: ${num(r.count || 0)}`);
    openInfra();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}
let INFRA_PENDING_POOL = '';   // имя пула, которое создают через выбор в списке
function infraPickAccounts() {
  goTab('accounts');
  setTimeout(() => {
    try { if (!ACC_SEL_MODE) toggleAccSelMode(); } catch (_) {}
    toast('Отметьте аккаунты и нажмите «🗂 В пул»');
  }, 150);
}

// Автораспределение по здоровью: сначала показать, что изменится.
async function infraPoolRebalance() {
  try {
    const d = await api('/api/miniapp/infra/pools/rebalance');
    if (!d.total) { await showInfo('✅ Все аккаунты уже лежат в подходящих пулах — менять нечего.'); return; }
    const by = {};
    (d.changes || []).forEach(c => { by[c.to_label] = (by[c.to_label] || 0) + 1; });
    const lines = Object.keys(by).map(k => `• «${k}»: ${num(by[k])}`).join('\n');
    const ex = (d.changes || []).slice(0, 5).map(c => `${c.label}: ${c.from_label} → ${c.to_label}`).join('\n');
    const ok = await askConfirm(
      `Разложить по здоровью ${num(d.total)} ${plural(d.total, 'аккаунт', 'аккаунта', 'аккаунтов')}?\n\n${lines}\n\nНапример:\n${ex}\n\n`
      + 'Правило: траст от 75% без предупреждений — «Основной»; траст ниже 30% или предупреждения — «Под наблюдением»; на паузе после флуда — «На остывании». Остальные не трогаются.');
    if (!ok) return;
    const r = await api('/api/miniapp/infra/pools/rebalance', {method: 'POST', body: '{}'});
    toast(`✅ Разложено: ${num(r.changed || 0)}`);
    openInfra();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function pickPool(label) {
  const d = await api('/api/miniapp/infra/pools');
  const ch = await askChoice(label, (d.pools || []).map(p => ({
    value:'p:'+p.pool, label:p.label,
  })).concat([{value:'new',label:'Создать'}, {value:'none',label:'Без пула'}]));
  if (!ch) return null;
  if (ch !== 'new') return ch === 'none' ? '' : ch.slice(2);
  return (await askPrompt('Название пула'))?.trim() || null;
}

let INFRA_POOL_BUSY = false;
async function runAccPool() {
  const sel = _massSel();
  if (INFRA_POOL_BUSY || !_massSelCount()) return;
  INFRA_POOL_BUSY = true;
  try {
    const value = INFRA_PENDING_POOL || await pickPool('Назначить пул');
    if (value == null) return;
    const send = (pool_plan, confirmation) => api('/api/miniapp/accounts/mass', {
      method:'POST', body:JSON.stringify({op: 'set_pool', value, ...sel, pool_plan, confirmation})
    });
    const p = await send('preview');
    const kept = `Без изменений: ${num(p.unchanged)} · недоступно: ${num(p.unavailable)}`;
    if (!p.count) { toast(kept); return; }
    if (!await askConfirm(`«${p.label}»: изменить ${num(p.count)}. ${kept}. Применить?`)) return;
    const apply = () => send('apply', p.confirmation);
    const r = await apply().catch(e => {
      if (e.status && e.status < 500) throw e;
      return apply();
    });
    INFRA_PENDING_POOL = '';
    toast(`Изменено: ${num(r.count)}. ${kept}`);
    if (ACC_SEL_MODE) toggleAccSelMode();
    reloadAccounts();
  } catch (e) { toast('⚠️ ' + errRu(e)); }
  finally { INFRA_POOL_BUSY = false; }
}

// Строка «Пул» в карточке аккаунта: раньше пул нельзя было ни увидеть, ни
// сменить на карточке, хотя экран пулов отправлял именно туда.
function accPoolRowHtml(a) {
  if (!a || !a.id) return '';
  return `<div class="sec" style="margin-top:8px">Пул</div>
    <div class="lst"><div class="row tap" onclick="accSetPool(${Number(a.id)})" role="button" tabindex="0">
      <div class="row-ico" style="background:var(--bg-blue-16)">🗂</div>
      <div class="row-body"><div class="row-name">${esc(infraPoolLabel(a.pool))}</div>
        <div class="row-val">Группа аккаунтов под одну задачу — по ней фильтруются массовые действия</div></div>
      <div class="row-right">Сменить ›</div></div></div>`;
}
async function accSetPool(accId) {
  try {
    const target = await pickPool('Пул аккаунта');
    if (target == null) return;
    const r = await api('/api/miniapp/infra/pools/assign', {method: 'POST',
      body: JSON.stringify({pool: target, mode: 'ids', account_ids: [accId]})});
    toast(target ? `🗂 Пул: «${r.label}»` : '🗂 Пул снят');
    openAccount(accId);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

// ── Полный журнал аудита ────────────────────────────────────────────────────
let IA = {result: 'all', period: '7d', pool: '', action: '', q: '', rows: [], total: 0, offset: 0};
const IA_RESULTS = [['all', 'Все'], ['fail', '❌ Сбои'], ['warn', '⚠️ Предупреждения'], ['ok', '✅ Успешные']];
const IA_PERIODS = [['24h', '24 часа'], ['7d', '7 дней'], ['30d', '30 дней'], ['all', 'Всё время']];

function openInfraAudit(result, period, poolName) {
  push('s-infraaudit');
  IA = {result: result || 'all', period: period || '7d', pool: poolName || '', action: '', q: '',
        rows: [], total: 0, offset: 0};
  const qi = document.getElementById('iaSearch');
  if (qi) { qi.value = ''; qi.setAttribute('aria-label', 'Поиск по журналу'); }
  loadInfraAudit(true);
}
function iaSet(key, val) {
  IA[key] = IA[key] === val && key === 'action' ? '' : val;
  loadInfraAudit(true);
}
function iaSearch(v) {
  IA.q = v.trim().slice(0, 64);
  loadInfraAudit(true, 350);
}
function _iaButton(key, value, label) {
  const on = IA[key] === value;
  return `<button class="chip${on ? ' on' : ''}" style="min-height:44px;color:var(--text)"
    aria-pressed="${on}" onclick="iaSet('${key}','${escJs(value)}')">${label}</button>`;
}
function _iaChips() {
  const bar = (key, pairs) => `<div class="filter-chips" style="padding:4px 16px">${pairs.map(([v,l]) => _iaButton(key,v,l)).join('')}</div>`;
  const remove = (key, label) => IA[key] ? bar(key, [['', esc(label) + ' ×']]) : '';
  return bar('result', IA_RESULTS) + bar('period', IA_PERIODS)
    + remove('pool', 'Пул: ' + infraPoolLabel(IA.pool))
    + remove('action', 'Действие: ' + auditRu(IA.action));
}
async function loadInfraAudit(reset, delay) {
  if (reset) {
    IA = {...IA, rows: [], offset: 0, total: 0, busy: false};
    const focus = document.activeElement?.closest('#iaFilters button')?.getAttribute('onclick');
    txt('iaFilters', _iaChips());
    if (focus) Array.from(document.querySelectorAll('#iaFilters button'))
      .find(b => b.getAttribute('onclick') === focus)?.focus({preventScroll:true});
    txt('iaSummary', '');
    txt('iaList', '<div role="status" class="sec">Загрузка записей…</div>');
  }
  const state = IA;
  if (state.busy) return;
  state.busy = true;
  if (delay) await new Promise(r => setTimeout(r, delay));
  if (state !== IA) return;
  const {result, period, offset, pool, action, q} = state;
  const p = new URLSearchParams({result, period, offset, limit: 30, pool, action, q});
  if (reset) p.set('summary', '1');
  try {
    const d = await api('/api/miniapp/infra/audit?' + p);
    if (state !== IA) return;
    if (!d || !Array.isArray(d.rows) || !Number.isInteger(d.total)) throw new Error();
    if (!d.rows.length && offset < d.total) {
      const msg = errHtml('Журнал изменился. Обновите выборку.', 'loadInfraAudit(true)');
      if (reset) txt('iaList', msg);
      else txt('iaMore', msg);
      return;
    }
    IA.offset += d.rows.length;
    IA.total = d.total;
    const previous = IA.rows.length;
    const seen = new Set(IA.rows.map(a => a.id));
    IA.rows = IA.rows.concat(d.rows.filter(a => a.id == null || !seen.has(a.id)));
    if (reset && d.summary) txt('iaSummary', _iaSummaryHtml(d.summary));
    _iaRender(previous);
  } catch (e) {
    if (state !== IA) return;
    const error = errHtml(errRu(e, 'Журнал недоступен'), `loadInfraAudit(${reset})`);
    if (reset) txt('iaList', error);
    else txt('iaMore', error);
  } finally {
    state.busy = false;
  }
}
function _iaSummaryHtml(s) {
  const stats = UI.stats([
    {label:'Всего', value:num(s.total)}, {label:'Успешно', value:num(s.ok)},
    {label:'Предупреждения', value:num(s.warn)}, {label:'Сбои', value:num(s.fail)},
  ]);
  return `<details style="margin:8px 16px"><summary class="row tap" style="min-height:44px">
    Сводка за период · без фильтров списка</summary>${stats}
    ${(s.top_errors || []).map(g => `<div class="sec">${esc(g.reason)} · ${num(g.count)}</div>`).join('')}
    <div class="filter-chips">${(s.actions || []).map(a =>
      _iaButton('action', a.action, esc(a.action_ru) + ' · ' + num(a.count))).join('')}</div></details>`;
}
function _iaRender(previous) {
  if (!IA.rows.length) {
    txt('iaList', empty('📋', 'Записей по этим фильтрам нет', 'Смените период, поиск или фильтр',
      {label: 'Сбросить фильтры', fn: "iaReset()"}));
    return;
  }
  if (!previous) txt('iaList', '<button id="iaCsvBtn" class="btn btn-s" style="width:100%" onclick="iaExportCsv()"></button><div id="iaRows"></div><div id="iaMore"></div>');
  const n = IA.rows.length;
  txt('iaCsvBtn', 'CSV · ' + num(n) + ' ' + plural(n, 'запись', 'записи', 'записей'));
  document.getElementById('iaRows').insertAdjacentHTML('beforeend',
    IA.rows.slice(previous).map(a => infraAuditRowHtml(a)).join(''));
  txt('iaMore', moreBtn(IA.offset, IA.total, 'loadInfraAudit(false)'));
}
// Журнал с теми же отборами — в таблицу: разбор сбоев с поддержкой или
// по пулам удобнее в таблице, чем листая строки на телефоне. Причина —
// по-русски, рядом исходный текст ошибки.
function iaCsv(rows) {
  const head = ['Когда', 'Действие', 'Итог', 'Аккаунт', 'Пул', 'Объект', 'Причина', 'Ошибка как есть', 'Пауза Telegram, с', 'Операция'];
  const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""').replace(/\s+/g, ' ') + '"';
  return [head].concat((rows || []).map(a => [
    a.occurred_at || '', a.action_ru || auditRu(a.action), a.result_ru || a.result || '',
    a.account_label || '', a.account_pool ? infraPoolLabel(a.account_pool) : '', a.target || '',
    a.error_ru || '', a.error_raw || '', a.flood_wait_s || '', a.operation_id || '',
  ])).map(r => r.map(q).join(';')).join('\r\n');
}

function iaExportCsv() {
  if (!IA.rows.length) { toast('Нечего выгружать'); return; }
  const blob = new Blob(['\ufeff' + iaCsv(IA.rows)], {type: 'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'zhurnal_infrastruktury_' + new Date().toISOString().slice(0, 10) + '.csv';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  toast('⬇️ Выгружено записей: ' + num(IA.rows.length));
}

function iaReset() {
  IA.result = 'all'; IA.period = '30d'; IA.action = ''; IA.pool = ''; IA.q = '';
  const qi = document.getElementById('iaSearch');
  if (qi) qi.value = '';
  loadInfraAudit(true);
}

// ── Топология ───────────────────────────────────────────────────────────────
let TOPO = {accounts: [], bots: [], q: '', view: 'accounts', open: {},
            botActive: {}, nodesCut: 0};

async function openTopology() {
  push('s-topology');
  txt('topoStats', '<div class="spin-wrap"><div class="spin"></div></div>');
  txt('topoBody', '');
  try {
    const d = await api('/api/miniapp/topology');
    // «Связи» и «Подписчики» сводного списка не имеют — остаются числами,
    // а не притворяются кнопками.
    txt('topoStats', `
      <div class="kpi-card tap-card" onclick="healthGoAccounts('all','')" role="button" tabindex="0"><div class="kpi-val">${num(d.accounts || 0)}</div><div class="kpi-lbl">Аккаунтов ›</div></div>
      <div class="kpi-card tap-card" onclick="goTab('channels')" role="button" tabindex="0"><div class="kpi-val">${num(d.channels || 0)}</div><div class="kpi-lbl">Каналов ›</div></div>
      <div class="kpi-card tap-card" onclick="goTab('bots')" role="button" tabindex="0"><div class="kpi-val">${num(d.bots || 0)}</div><div class="kpi-lbl">Ботов ›</div></div>
      <div class="kpi-card"><div class="kpi-val">${num(d.bot_users_total || 0)}</div><div class="kpi-lbl">Людей в ботах</div></div>
    `);
    txt('topoBody', `<div class="spin-wrap"><div class="spin"></div></div>`);
    // Выключен ли бот, знает ТОЛЬКО /topology/nodes: у /links этого поля нет,
    // и выключенный бот рисовался в карте ровно как рабочий — а по нему не
    // идут ни рассылки, ни сценарии. Узлы берём вторым рейсом и не роняем ими
    // карту: их сбой означает «про выключенность не знаем», а не «всё
    // работает», поэтому значок ставится только по явному false.
    const [links, nodes] = await Promise.all([
      api('/api/miniapp/topology/links'),
      // Потолок узлов был 50 на вид, молча: у владельца с шестьюдесятью
      // ботами десять последних на карте не существовали, в том числе
      // ВЫКЛЮЧЕННЫЕ — обрезка гасила ровно то предупреждение, ради которого
      // узлы и запрашиваются. Просим просторный потолок и запоминаем, полон
      // ли ответ: о необрезанном остатке мы не знаем ничего, и молчать об
      // этом значит выдавать «не знаем» за «работает».
      api('/api/miniapp/topology/nodes?limit=1000').catch(() => null),
    ]);
    TOPO.botActive = {};
    TOPO.nodesCut = 0;
    const _np = nodes && nodes.page;
    if (_np && _np.has_more && _np.total != null) TOPO.nodesCut = Math.max(0, _np.total - _np.shown);
    listOf(nodes || {}, 'nodes').forEach(n => {
      if (n && n.type === 'bot' && typeof n.active === 'boolean') {
        TOPO.botActive[String(n.id).replace(/^bot_/, '')] = n.active;
      }
    });
    TOPO.accounts = links.accounts || [];
    TOPO.bots = links.bots || [];
    TOPO.orphans = links.orphan_channels || 0;
    TOPO.channelLinks = d.channel_links || 0;
    if (!TOPO.accounts.some(a => (a.channels || []).length) && !TOPO.bots.length) {
      txt('topoBody', empty('🗺', 'Связей пока нет',
        'Связь появляется, когда аккаунт становится админом канала или группы, или когда человек приходит в вашего бота',
        {label: '📢 К каналам', fn: "goTab('channels')"}));
      return;
    }
    txt('topoBody', `
      <div id="topoInsights"></div>
      <div class="filter-chips" style="padding:8px 16px 4px" role="tablist">
        <span class="chip" data-v="accounts" role="tab" tabindex="0" onclick="topoView('accounts')">📱 Аккаунты и каналы</span>
        <span class="chip" data-v="bots" role="tab" tabindex="0" onclick="topoView('bots')">🤖 Боты</span>
      </div>
      <div style="padding:4px 16px 8px"><input class="input-l" id="topoSearch" placeholder="Поиск: аккаунт, канал, @ник" oninput="topoSearch(this.value)"></div>
      <div class="lst" id="topoLinks"></div>`);
    _topoInsights();
    topoView(TOPO.view);
  } catch (e) {
    txt('topoStats', '');
    txt('topoBody', empty('⚠️', 'Ошибка', errRu(e), {label: '↺ Повторить', fn: retryCall('openTopology')}));
  }
}
function _topoInsights() {
  const accs = TOPO.accounts;
  const withCh = accs.filter(a => (a.channels || []).length);
  const noCh = accs.length - withCh.length;
  const totalCh = withCh.reduce((s, a) => s + a.channels.length, 0);
  const avg = withCh.length ? (totalCh / withCh.length) : 0;
  const top = withCh.slice().sort((a, b) => b.channels.length - a.channels.length)[0];
  const share = top && totalCh ? Math.round(100 * top.channels.length / totalCh) : 0;
  const row = (ico, name, val, warn, go) => `<div class="row${go ? ' tap' : ''}"${go ? ` onclick="${go}" role="button" tabindex="0"` : ''}>
      <div class="row-ico" style="background:var(--bg-${warn ? 'red' : 'blue'}-16)">${ico}</div>
      <div class="row-body"><div class="row-name">${name}</div><div class="row-val">${val}</div></div>${go ? '<div class="row-right">›</div>' : ''}</div>`;
  let html = '<div class="lst">';
  html += row('📊', 'Как устроена сеть',
    `${num(withCh.length)} из ${num(accs.length)} аккаунтов держат каналы · в среднем ${avg.toFixed(1).replace('.', ',')} на аккаунт`);
  // Риск концентрации: потеря одного аккаунта — потеря доли сети.
  if (top && share >= 40 && withCh.length > 1) {
    html += row('⚠️', 'Слишком много на одном аккаунте',
      `${esc(top.label)} держит ${num(top.channels.length)} ${plural(top.channels.length, 'канал', 'канала', 'каналов')} (${share}% сети) — потеря этого аккаунта ударит по всей сети. Добавьте других админов`,
      true, `openAccount(${Number(top.acc_id)})`);
  }
  if (noCh > 0) html += row('💤', 'Аккаунты без каналов', `${num(noCh)} — ими можно расширить сеть или сделать резервными админами`);
  // Выключенный бот не отдаёт ошибку — он просто молчит, и заметить это можно
  // было только по пустым итогам рассылки.
  const offBots = TOPO.bots.filter(b => TOPO.botActive[String(b.bot_id)] === false);
  if (offBots.length) html += row('🔌', 'Выключенные боты',
    `${num(offBots.length)} ${plural(offBots.length, 'бот', 'бота', 'ботов')} — рассылки и сценарии по ним не идут`,
    true, "topoView('bots')");
  // Узлы приехали обрезанными — значит про остаток мы не знаем, включены они
  // или нет. Это надо сказать, а не считать остаток рабочим.
  if (TOPO.nodesCut > 0) html += row('❔', 'Состояние части сети неизвестно',
    `${num(TOPO.nodesCut)} ${plural(TOPO.nodesCut, 'узел', 'узла', 'узлов')} не поместились в ответ — выключенные среди них не отмечены`);
  if (TOPO.orphans > 0) html += row('🧩', 'Каналы без аккаунта-владельца',
    `${num(TOPO.orphans)} — их аккаунт удалён из флота, управлять ими сейчас нечем`, true, "goTab('channels')");
  html += '</div>';
  txt('topoInsights', html);
}
function topoView(v) {
  TOPO.view = v;
  document.querySelectorAll('#topoBody .filter-chips .chip').forEach(c => c.classList.toggle('on', c.dataset.v === v));
  _topoRender();
}
let _topoT = null;
function topoSearch(v) {
  clearTimeout(_topoT);
  _topoT = setTimeout(() => { TOPO.q = String(v || '').trim().toLowerCase(); _topoRender(); }, 200);
}
function topoToggle(accId) {
  TOPO.open[accId] = !TOPO.open[accId];
  _topoRender();
}
function _chName(c) { return c.title || (c.username ? '@' + c.username : '#' + c.channel_id); }
function _topoRender() {
  const q = TOPO.q;
  if (TOPO.view === 'bots') {
    const bots = TOPO.bots.filter(b => !q || String(b.label || '').toLowerCase().includes(q));
    txt('topoLinks', bots.length ? bots.map(b => {
      const off = TOPO.botActive[String(b.bot_id)] === false;
      return `
      <div class="row tap" onclick="openBot(${Number(b.bot_id)})" role="button" tabindex="0">
        <div class="row-ico" style="background:var(--bg-${off ? 'orange' : 'purple'}-16)">🤖</div>
        <div class="row-body"><div class="row-name">${esc(b.label)}${off ? ' <span class="badge b-gy">выключен</span>' : ''}</div>
          <div class="row-val">${num(b.subscribers || 0)} ${plural(b.subscribers || 0, 'активный подписчик', 'активных подписчика', 'активных подписчиков')}${off ? ' · рассылки и сценарии по нему не идут' : ''}</div></div>
        <div class="row-right">›</div>
      </div>`; }).join('') : empty('🤖', q ? 'Ничего не найдено' : 'Ботов нет', ''));
    return;
  }
  const accs = TOPO.accounts.map(a => {
    const chs = a.channels || [];
    if (!q) return {a, chs, hit: false};
    const self = String(a.label || '').toLowerCase().includes(q);
    const m = chs.filter(c => _chName(c).toLowerCase().includes(q) || String(c.username || '').toLowerCase().includes(q));
    return (self || m.length) ? {a, chs: self ? chs : m, hit: true} : null;
  }).filter(x => x && (x.chs.length || x.hit))
    .sort((x, y) => y.chs.length - x.chs.length);
  if (!accs.length) { txt('topoLinks', empty('🔍', 'Ничего не найдено', 'Поиск идёт по имени аккаунта, названию канала и @нику')); return; }
  txt('topoLinks', accs.map(({a, chs, hit}) => {
    const open = hit || TOPO.open[a.acc_id];
    const nCh = chs.filter(c => c.kind !== 'group').length;
    const nGr = chs.length - nCh;
    const parts = [];
    if (nCh) parts.push(`${num(nCh)} ${plural(nCh, 'канал', 'канала', 'каналов')}`);
    if (nGr) parts.push(`${num(nGr)} ${plural(nGr, 'группа', 'группы', 'групп')}`);
    if (!parts.length) parts.push('нет каналов');
    if (a.pool) parts.push(`пул «${esc(infraPoolLabel(a.pool))}»`);
    const list = open && chs.length ? `<div style="display:flex;flex-direction:column;gap:4px;margin-top:8px">` + chs.map(c => `
        <div class="tap" onclick="event.stopPropagation();openChannel(${Number(c.channel_id)})" role="button" tabindex="0"
             style="display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:8px;background:var(--bg)">
          <span>${c.kind === 'group' ? '👥' : '📢'}</span>
          <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(_chName(c))}</span>
          ${c.members != null ? `<span style="font-size:var(--fs-sm);color:var(--hint)">${num(c.members)}</span>` : ''}
        </div>`).join('') + `</div>` : '';
    return `<div class="row" style="align-items:flex-start">
        <div class="row-ico tap" style="background:var(--bg-blue-16)" onclick="openAccount(${Number(a.acc_id)})" role="button" tabindex="0" title="Карточка аккаунта">📱</div>
        <div class="row-body tap" onclick="topoToggle(${Number(a.acc_id)})" role="button" tabindex="0">
          <div class="row-name">${esc(a.label)}${a.is_active === false ? ' <span class="badge b-gy">выключен</span>' : ''}</div>
          <div class="row-val">${parts.join(' · ')}</div>
          ${list}
        </div>
        ${chs.length ? `<div class="row-right" style="cursor:pointer" onclick="topoToggle(${Number(a.acc_id)})">${open ? '▾' : '▸'}</div>` : ''}
      </div>`;
  }).join(''));
}

// Оценка здоровья 0–100: цвет и полоска — те же пороги, что печатает бот
// (recovery_engine.take_health_snapshot — один источник числа на обе
// поверхности, второго счётчика здоровья не заводить).
function ihScoreColor(v) {
  if (v >= 80) return 'var(--green)';
  if (v >= 50) return 'var(--orange)';
  return 'var(--red)';
}

function ihScoreWord(v) {
  if (v >= 80) return 'в норме';
  if (v >= 60) return 'есть к чему присмотреться';
  if (v >= 40) return 'заметно просела';
  return 'плохо';
}

// Попросить движок самовосстановления пройтись сейчас. В боте это кнопка
// «🔄 Запустить», и из мини-аппа её не было: владелец, увидевший оповещение,
// мог только ждать следующего цикла (пятнадцать минут).
async function ihRecoverNow(btn) {
  if (!await askConfirm('Запустить самопочинку сейчас?\n\nДвижок проверит аккаунты, прокси, очередь и зависшие операции и починит то, что чинится само. Операции он не отменяет.')) return;
  if (btn) { btn.disabled = true; btn.textContent = '🔄 Чиню…'; }
  try {
    const r = await api('/api/miniapp/infra_health/recover', {method:'POST'});
    const n = Number(r.total || 0), c = r.counts || {};
    if (!n) toast('✅ Чинить нечего — движок не нашёл, что поправить');
    else {
      const ok = Number(c.success || 0), obs = Number(c.observed || 0);
      let t = '🔄 Действий: ' + num(n);
      if (ok) t += '; починено: ' + num(ok);
      if (obs) t += '; требуют проверки: ' + num(obs);
      toast(t);
    }
    openInfraHealth();
  } catch(e) {
    if (btn) { btn.disabled = false; btn.textContent = '🔄 Починить сейчас'; }
    toast('⚠️ ' + errRu(e, 'Ошибка'));
  }
}

function ihAnomalyName(t) { return (IH_ANOMALY[t] || [])[0] || (t || 'находка'); }

function ihAnomalyGo(t) { return (IH_ANOMALY[t] || [])[1] || ''; }

function ihAnomalyAct(t) { return (IH_ANOMALY[t] || [])[2] || 'Открыть'; }

function ihRecoveryRu(t) { return IH_RECOVERY[t] || (t || '—'); }

function ihActionRu(a) { return IH_ACTION[a] || (a || '—'); }

async function openInfraHealth(keep) {
  if (!keep) {
    IH_REC = [];
    push('s-infrahealth');
    txt('ihAlerts','<div class="spin-wrap"><div class="spin"></div></div>');
    txt('ihRecovery','<div class="spin-wrap"><div class="spin"></div></div>');
    loadImmunity();
    loadDropouts();
    loadTrustTrend();
  }
  try {
    const d = await api('/api/miniapp/infra_health?limit=20&offset=' + IH_REC.length);
    const alerts = d.alerts||[];
    const sevCls = {info:'b-bl',warning:'b-or',error:'b-rd',critical:'b-rd'};
    if (d && d.alerts_error) {
      // «Оповещений нет» на сбое чтения — это обещание, что всё хорошо.
      txt('ihAlerts', errHtml('Оповещения не прочитались: ' + d.alerts_error,
        'openInfraHealth()'));
    } else if (!alerts.length) {
      txt('ihAlerts', empty('✅','Оповещений нет','Детектор проверяет ошибки, очередь, флуд и доверие аккаунтов каждые пять минут',
        {label:'⚙️ Посмотреть операции', fn:'openOps()'}));
    } else {
      // Одна карточка на эпизод (см. anomaly_detector.get_active_anomalies).
      txt('ihAlerts', alerts.map(a=>{
        const go = ihAnomalyGo(a.alert_type);
        const t = esc(String(a.alert_type||'').replace(/[^a-z_]/g,''));
        const occ = Number(a.occurrences||1);
        const since = a.first_seen_at ? 'длится с '+ago(a.first_seen_at) : '';
        const last = (occ > 1 && a.last_seen_at) ? ` · подтверждено ${num(occ)} ${plural(occ,'раз','раза','раз')}, последний — ${ago(a.last_seen_at)}` : '';
        const muted = !!a.muted_until;
        return `
        <div class="row"${go?` onclick="${go}" role="button" tabindex="0" style="cursor:pointer"`:''}>
          <div class="row-ico" style="background:var(--bg-red-16)">⚠️</div>
          <div class="row-body">
            <div class="row-name"><span class="badge ${sevCls[a.severity]||'b-gy'}">${esc(sevRu(a.severity))}</span> ${esc(a.title)}</div>
            ${a.description?`<div class="row-val" style="white-space:normal;line-height:1.35">${esc(a.description)}</div>`:''}
            <div class="row-val">${esc(ihAnomalyName(a.alert_type))}${a.affected_count?' · затронуто: '+num(a.affected_count):''}</div>
            <div class="row-val" style="color:var(--hint);white-space:normal">${since}${last}${muted?' · 🔕 в Telegram не присылаю':''}</div>
            <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">
              ${go?`<button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="event.stopPropagation();${go}">${esc(ihAnomalyAct(a.alert_type))}</button>`:''}
              <button class="btn btn-s" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="event.stopPropagation();ihMute('${t}',${muted})">${muted?'🔔 Присылать снова':'🔕 Не присылать'}</button>
              ${a.id?`<button class="btn btn-g" style="padding:5px 10px;font-size:var(--fs-sm);min-width:0" onclick="event.stopPropagation();ihResolve(${Number(a.id)},this)">Снять</button>`:''}
            </div>
          </div>
        </div>`;
      }).join(''));
      // Раньше каждое оповещение снималось своим подтверждением.
      const box = document.getElementById('ihAlerts');
      if (box && alerts.length > 1) box.insertAdjacentHTML('afterbegin',
        `<div style="display:flex;justify-content:flex-end;padding:8px 14px"><button class="btn btn-g" style="padding:5px 12px;font-size:var(--fs-sm);min-width:0" onclick="ihResolveAll(${alerts.length})">Снять все</button></div>`);
    }
    // Своей плитки у инфраструктуры больше нет (вкладка модуля «Здоровье»), а
    // голый getElementById на снятой плитке ронял экран.
    txt('m-ih-val', (d && d.alerts_error) ? 'Состояние неизвестно'
      : (alerts.length ? `${alerts.length} ${plural(alerts.length,'оповещение','оповещения','оповещений')}` : 'Всё в норме'));
    // Оценка приходит только с первой страницей: «показать ещё» листает
    // журнал починок и снимок здоровья не трогает — поэтому не затираем.
    if (!keep) {
      const h = (d && d.health) || {};
      const sc = (h.score === null || h.score === undefined) ? null : Number(h.score);
      const btn = '<button class="btn btn-p" style="padding:7px 14px;font-size:var(--fs-md);min-width:0" onclick="ihRecoverNow(this)">🔄 Починить сейчас</button>';
      if (d && d.health_error) {
        // «Оценки пока нет» на сбое — это «ещё не считали», а тут не прочли.
        txt('ihScore', errHtml('Оценка здоровья не прочиталась: ' + d.health_error,
          'openInfraHealth()'));
      } else if (sc === null || !isFinite(sc)) {
        txt('ihScore', `<div class="lst"><div class="row"><div class="row-body">
          <div class="row-name">Оценки пока нет</div>
          <div class="row-val" style="white-space:normal">Движок самовосстановления считает её сам раз в пятнадцать минут. Можно не ждать и попросить его пройтись сейчас.</div>
          <div style="margin-top:8px">${btn}</div>
        </div></div></div>`);
      } else {
        const pts = (h.trend || []).map(x => Number(x.score)).filter(x => isFinite(x));
        const spark = pts.length > 1
          ? pts.slice(-16).map(x => '▁▂▃▄▅▆▇█'[Math.min(7, Math.floor(x / 12.5))]).join('')
          : '';
        const width = Math.max(0, Math.min(100, sc));
        txt('ihScore', `<div class="lst"><div class="row"><div class="row-body">
          <div class="row-name" style="color:${ihScoreColor(sc)}">${num(sc)}/100 · ${esc(ihScoreWord(sc))}</div>
          <div style="height:8px;border-radius:4px;background:var(--bg-input);overflow:hidden;margin:6px 0">
            <div style="height:100%;width:${width}%;background:${ihScoreColor(sc)}"></div>
          </div>
          ${spark ? `<div class="row-val" style="color:var(--hint)">За сутки: <span style="letter-spacing:1px">${esc(spark)}</span>${h.min != null ? ` · минимум ${num(h.min)}, максимум ${num(h.max)}, в среднем ${num(h.avg)}` : ''}</div>` : '<div class="row-val" style="color:var(--hint);white-space:normal">Тренд появится после нескольких циклов — снимок пока один.</div>'}
          <div style="margin-top:8px">${btn}</div>
        </div></div></div>`);
      }
    }
    IH_REC = IH_REC.concat(listOf(d,'recovery'));
    const recovery = IH_REC;
    // Итог называет сервер по всей таблице.
    const recTotal = (d && d.recovery_total != null) ? Number(d.recovery_total) : recovery.length;
    if (d && d.recovery_error) {
      // Сбой чтения журнала — не пустая история. Раньше экран показывал
      // «История пока пуста» и в том, и в другом случае.
      txt('ihRecovery', errHtml('Журнал самопочинок не прочитался: '
        + d.recovery_error, 'openInfraHealth()'));
    } else if (!recovery.length) {
      txt('ihRecovery', empty('🔄','История пока пуста','Здесь будут действия восстановления и операции, требующие проверки'));
    } else {
      txt('ihRecovery', recovery.map(r=>`
        <div class="row">
          <div class="row-body">
            <div class="row-name">${esc(r.type_ru || ihRecoveryRu(r.recovery_type))} · ${esc(r.action_ru || ihActionRu(r.action))}</div>
            ${r.about ? `<div class="row-val">${esc(r.about)}</div>` : ''}
            <div class="row-val"><span class="badge ${sevCls[r.severity]||'b-gy'}">${esc(sevRu(r.severity))}</span> · ${r.status==='observed'?'Не восстановлена':stb(r.status)[1]}</div>
            <div class="row-val" style="color:var(--hint)">${ago(r.created_at)}</div>
          </div>
        </div>
      `).join('') + moreBtn(recovery.length, recTotal, 'openInfraHealthMore()'));
    }
  } catch(e) {
    txt('ihAlerts', errHtml(errRu(e), 'openInfraHealth()'));
    txt('ihScore','');
    txt('ihRecovery','');
  }
}

async function loadImmunity(more) {
  try {
    const off = more ? IMM_PAUSED.length : 0;
    const d = await api('/api/miniapp/immunity?limit=50&offset=' + off);
    const page = (d && d.paused) || [], sigs = (d && d.signatures) || [];
    IMM_PAUSED = more ? IMM_PAUSED.concat(page) : page;
    IMM_PAUSED_TOTAL = (d && d.paused_total != null) ? d.paused_total : IMM_PAUSED.length;
    const paused = IMM_PAUSED;
    let out = '';
    if (d && d.enabled === false) {
      out += `<div class="lst"><div class="row"><div class="row-body">
        <div class="row-name">⚪ Предохранитель выключен</div>
        <div class="row-val" style="white-space:normal">Серии банов не останавливают операции автоматически — следите за оповещениями выше сами.</div>
      </div></div></div>`;
    } else if (!paused.length) {
      out += `<div class="lst"><div class="row"><div class="row-body">
        <div class="row-name">✅ Ничего не приостановлено</div>
        <div class="row-val" style="white-space:normal">Операции ставятся как обычно. Предохранитель остановит их сам, если аккаунты начнут умирать серией.</div>
      </div></div></div>`;
    } else {
      out += '<div class="lst">' + paused.map(r => `
        <div class="row">
          <div class="row-ico" style="background:var(--bg-orange-16,var(--bg-red-16))">⏸</div>
          <div class="row-body">
            <div class="row-name">${esc(r.action_label||'⚠️ Ограничение')}</div>
            <div class="row-val" style="white-space:normal">${esc(r.op_type_label||opRu(r.op_type)||'Все типы операций')}</div>
            <div class="row-val" style="white-space:normal;color:var(--hint)">${esc(r.reason||'')}</div>
            <div class="row-val">снимется ${ago(r.until)}${r.auto===false?' · поставлено вручную':''}</div>
          </div>
        </div>`).join('') + '</div>'
        + moreBtn(paused.length, IMM_PAUSED_TOTAL, 'loadImmunity(true)');
    }
    if (sigs.length) {
      const hot = sigs.filter(x => (x.threat_level||'calm') !== 'calm');
      const show = hot.length ? hot : sigs.slice(0, 3);
      out += `<div class="sec" style="margin-top:8px">Что убивает аккаунты</div><div class="lst">`
        + show.map(x => `
        <div class="row"><div class="row-body">
          <div class="row-name">${esc(x.threat_label||'')} ${esc(String(x.signature||'').substring(0,48))}</div>
          <div class="row-val">за сутки потеряно ${num(x.deaths_24h||0)} из ${num(x.exposures_24h||0)} · за час ${num(x.deaths_1h||0)}</div>
          <div class="row-val" style="color:var(--hint)">обновлено ${ago(x.updated_at)}</div>
        </div></div>`).join('') + '</div>'
        + (Number(d && d.signatures_total) > show.length
            ? `<p class="hint">Показаны ${num(show.length)} из ${num(d.signatures_total)} связок — остальные спокойны.</p>`
            : '');
    }
    txt('ihImmunity', out);
  } catch (e) {
    // Пустой блок читается как «ничего не приостановлено» — а приостановка
    // держит ТИП ОПЕРАЦИЙ, то есть ровно обратное тому, что человек увидит.
    txt('ihImmunity', errHtml(errRu(e, 'Не удалось узнать, что приостановлено'),
                              retryCall('loadImmunity')));
  }
}

// Кто выбыл из флота.
//
// Журнал выбытия (account_dropouts) существовал ради ОДНОГО сообщения в личку:
// «аккаунт выбыл». Пропустил сообщение — и потери флота нигде не видны. А это
// главный ответ на вопрос, не слишком ли быстро мы гоним аккаунты: десять
// выбывших за месяц с одной причиной — это не невезение, это режим работы.
// Место под блок создаём здесь: index.html только худеет.
async function loadDropouts(days) {
  let box = document.getElementById('ihDropouts');
  if (!box) {
    const rec = document.getElementById('ihRecovery');
    if (!rec) return;
    box = document.createElement('div');
    box.id = 'ihDropouts';
    box.className = 'lst';
    rec.parentNode.insertBefore(box, rec);
  }
  if (days) window._IHD_DAYS = Number(days) || 30;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/accounts/dropouts?days=' + (window._IHD_DAYS || 30));
    const seg = UI.segmented([{value:'7',label:'7 дней'},{value:'30',label:'30 дней'},
      {value:'90',label:'90 дней'}], String(d.days || 30), 'loadDropouts');
    let h = '<div class="sec">⚰️ Кто выбыл из флота</div>' + seg;
    if (!(d.rows || []).length) {
      h += '<div class="lst-more-note">За ' + num(d.days) + ' дн. монитор не '
        + 'записал ни одного выбытия. ' + esc(d.note || '') + '</div>';
      box.innerHTML = h;
      return;
    }
    h += '<div class="lst-more-note">Всего за ' + num(d.days) + ' дн.: '
      + num(d.total) + '. ' + (d.by_reason || []).map(r => esc(r.reason) + ' — '
      + num(r.count)).join(' · ') + '</div>';
    h += (d.rows || []).map(r => {
      const when = r.detected_at ? new Date(r.detected_at) : null;
      const at = (when && !isNaN(when))
        ? when.toLocaleString('ru-RU', {dateStyle:'short', timeStyle:'short'}) : '';
      const go = r.gone ? '' : 'openAccount(' + Number(r.account_id) + ')';
      return '<div class="row"' + (go ? ' onclick="' + go + '" role="button" tabindex="0" style="cursor:pointer"' : '')
        + '><div class="row-ico" style="background:var(--bg-red-16)">⚰️</div>'
        + '<div class="row-body"><div class="row-name">' + esc(r.label)
        + (r.gone ? ' · карточки уже нет' : '') + '</div>'
        + '<div class="row-val">' + esc(r.reason) + (at ? ' · ' + esc(at) : '')
        + '</div></div>' + (go ? '<div class="row-right"><span class="chev">›</span></div>' : '')
        + '</div>';
    }).join('');
    h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
    box.innerHTML = h;
  } catch(e) {
    // Пустое место читается как «потерь нет» — поэтому говорим о сбое.
    box.innerHTML = errHtml('Журнал выбытия не прочитался: ' + errRu(e), 'loadDropouts()');
  }
}

// У кого падает доверие.
//
// История доверия писалась каждые полчаса с самого начала и чистилась по
// сроку — а читать её не читал НИКТО. Экран показывал только сегодняшнее
// число: аккаунт, у которого доверие сползает третью неделю, и аккаунт,
// который только что поднялся с нуля, выглядели одинаково, хотя делать с ними
// надо противоположное.
async function loadTrustTrend(days) {
  let box = document.getElementById('ihTrust');
  if (!box) {
    const rec = document.getElementById('ihRecovery');
    if (!rec) return;
    box = document.createElement('div');
    box.id = 'ihTrust';
    box.className = 'lst';
    rec.parentNode.insertBefore(box, rec);
  }
  if (days) window._IHT_DAYS = Number(days) || 14;
  box.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/accounts/trust_trend?days=' + (window._IHT_DAYS || 14));
    const seg = UI.segmented([{value:'7',label:'7 дней'},{value:'14',label:'14 дней'},
      {value:'30',label:'30 дней'}], String(d.days || 14), 'loadTrustTrend');
    let h = '<div class="sec">📉 У кого падает доверие</div>' + seg;
    if (!(d.rows || []).length) {
      h += '<div class="lst-more-note">За ' + num(d.days) + ' дн. падений доверия '
        + 'больше ' + num(d.min_drop) + '% нет. ' + esc(d.note || '') + '</div>';
      box.innerHTML = h;
      return;
    }
    h += (d.rows || []).map(r => {
      const go = r.gone ? '' : 'openAccount(' + Number(r.account_id) + ')';
      return '<div class="row"' + (go ? ' onclick="' + go + '" role="button" tabindex="0" style="cursor:pointer"' : '')
        + '><div class="row-ico" style="background:var(--bg-orange-16)">📉</div>'
        + '<div class="row-body"><div class="row-name">' + esc(r.label)
        + (r.gone ? ' · карточки уже нет' : '') + '</div>'
        + '<div class="row-val">' + esc(r.words) + ' · замеров ' + num(r.points)
        + '</div></div>'
        + '<div class="row-right" style="color:var(--red)">−' + num(r.drop) + '%</div>'
        + '</div>';
    }).join('');
    h += '<div class="lst-more-note">' + esc(d.note || '') + '</div>';
    box.innerHTML = h;
  } catch(e) {
    // Пустое место читалось бы как «доверие у всех ровное».
    box.innerHTML = errHtml('История доверия не прочиталась: ' + errRu(e), 'loadTrustTrend()');
  }
}
