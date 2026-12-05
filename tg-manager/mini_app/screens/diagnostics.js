// ── «Состояние системы»: почему сейчас всё работает так, как работает ──────
// Имя не «Диагностика»: так называются уже вкладка модуля «Здоровье»
// (/api/miniapp/diag — пойдут ли операции) и «Диагностика флота»
// (почему операция не исполняется). Этот экран отвечает на третий
// вопрос — что в системе происходит прямо сейчас.
// РАЗРЫВ. Пять ручек отвечали ровно на вопросы, которые владелец задаёт,
// когда «ничего не происходит»: пульс флота (accounts/health), предохранитель
// очереди (circuit_breaker — он останавливает операции после серии отказов),
// живая картина (analytics/realtime: что идёт прямо сейчас, последние
// события, состав флота по статусам), доступность базы (sys_health). Ни одной
// кнопки к ним не было: владелец видел «операции не идут» и не мог узнать,
// что это предохранитель, а не поломка.
//
// Экран собирает их в один ответ на вопрос «что сейчас не так». Каждая часть
// грузится независимо: сбой одной не стирает остальные — ровно на этом
// экране «молчание» и есть симптом, который нельзя скрывать.
'use strict';

let DG_HEALTH = null, DG_CIRCUIT = null, DG_LIVE = null, DG_SYS = null,
    DG_LOADING = false, dgRun;
const dgChecks = [
  ["/api/miniapp/accounts/health", "Аккаунты", d => {
    const h = d?.summary;
    return ["healthy", "at_risk", "quarantine", "total"].every(k => Number.isInteger(h?.[k]) && h[k] >= 0) && (DG_HEALTH = h);
  }],
  ["/api/miniapp/circuit_breaker", "Очередь", d => ["open", "closed"].includes(d?.status) && (DG_CIRCUIT = d)],
  ["/api/miniapp/analytics/realtime", "Активность", d => Array.isArray(d?.active_operations) && (DG_LIVE = d)],
  ["/api/miniapp/sys_health", "База данных", d => ["ok", "degraded"].includes(d?.status) && (DG_SYS = d)],
];

// Все мёртвые статусы (services/account_status.DEAD_STATUSES) обязаны быть
// здесь: пропущенный показался бы владельцу английским ключом из базы.
const DG_ACC_STATUS_RU = {
  active: 'в работе', ok: 'в работе', banned: 'заблокирован',
  spamblock: 'спам-блок', deactivated: 'удалён', deleted: 'удалён в Telegram',
  frozen: 'заморожен', session_expired: 'сессия истекла',
  quarantine: 'на карантине', paused: 'на паузе',
};

function dgAccStatusRu(s) { return DG_ACC_STATUS_RU[s] || String(s || ''); }

async function openDiagnostics() {
  push('s-diagnostics');
  await loadDiagnostics();
}

function loadDiagnostics() { return _dgLoad(); }

async function _dgLoad(retry) {
  const prev = dgRun;
  if (DG_LOADING && prev?.session === TK) return;
  const subset = retry === true && prev?.session === TK && prev.failed.length;
  const checks = subset ? prev.failed : dgChecks;
  if (!subset) DG_HEALTH = DG_CIRCUIT = DG_LIVE = DG_SYS = null;
  const run = dgRun = {session: TK, failed: [], pending: checks.length};
  DG_LOADING = true;
  _dgRender(run);
  await Promise.all(checks.map(async check => {
    let data;
    try { data = await api(check[0]); } catch (_) { data = null; }
    if (run !== dgRun) return;
    if (TK !== run.session) {
      dgRun = null;
      DG_LOADING = false;
      txt('dgBody', '');
      return;
    }
    if (!check[2](data)) run.failed.push(check);
    DG_LOADING = Boolean(--run.pending);
    _dgRender(run);
  }));
}

function _dgRender({failed, pending}) {
  const active = document.activeElement, body = document.getElementById('dgBody');
  const retainFocus = body.contains(active);
  try {
    txt('dgBody', _dgVerdict(failed, pending) + _dgCircuit() + _dgFleet() + _dgLive());
  } catch (e) {
    txt('dgBody', errHtml(errRu(e, 'Не удалось показать сводку'), retryCall('loadDiagnostics')));
  }
  if (retainFocus) {
    const old = active.getAttribute('onclick');
    ((old && [...body.querySelectorAll('button')].find(b => b.getAttribute('onclick') === old))
      || body.querySelector('[role=status]'))?.focus({preventScroll:true});
  }
}

// Вердикт — первое, что читает владелец: «всё в порядке» или конкретная
// причина. Порядок причин — по тому, насколько они останавливают работу.
function _dgVerdict(failed, pending) {
  const c = DG_CIRCUIT || {}, h = (DG_HEALTH || {}), sys = DG_SYS || {};
  let ico = '✅', head = 'Проверки пройдены', why = 'База и очередь отвечают.';
  if (sys.status && sys.status !== 'ok') {
    ico = '⛔'; head = 'База данных недоступна';
    why = 'Не перезапускайте операции наугад.';
  } else if (c.status === 'open') {
    const left = Number(c.cooldown_remaining_s || 0);
    ico = '🛑'; head = 'Предохранитель разомкнут';
    why = 'Операции приостановлены после ' + num(c.failures || 0) + ' отказов подряд. ' +
      (left > 0 ? 'Автопроверка через ' + Math.ceil(left / 60) + ' мин.'
                : 'Включится при следующей попытке.') +
      ' Защита остановила очередь.';
  } else if (Number(h.quarantine || 0) > 0) {
    ico = '⚠️'; head = num(h.quarantine) + ' на карантине';
    why = 'Эти аккаунты временно не участвуют в операциях.';
  } else if (Number(h.at_risk || 0) > 0) {
    ico = '⚠️'; head = num(h.at_risk) + ' аккаунтов в зоне риска';
    why = 'Проверьте аккаунты перед запуском.';
  } else if (pending || failed.length || !h.total) {
    ico = '•'; head = pending ? 'Проверяем систему' : failed.length ? 'Нет полной картины' : 'Нет аккаунтов в сводке';
    why = pending || failed.length ? 'Состояние подтверждено не полностью.' : 'Нет данных об аккаунтах.';
  }
  return `<div class="card" role="status" tabindex="-1" style="margin:12px 16px;padding:14px">
    <div style="display:flex;gap:10px;align-items:flex-start">
      <div style="font-size:28px;line-height:1">${ico}</div>
      <div><div style="font-weight:600">${esc(head)}</div>
      <div style="font-size:13px;color:var(--hint);line-height:1.5;margin-top:3px">${esc(why)}${pending ? ' · Ждём: ' + pending : ''}${failed.length ? ' · Не ответили: ' + failed.length + ' (' + failed.map(c => c[1]).join(', ') + ')' : ''}</div></div>
    </div>
    ${!pending && failed.length ? '<button class="btn btn-s" style="margin-top:8px" onclick="_dgLoad(true)">Повторить недоступные</button>' : ''}
  </div>`;
}

function _dgCircuit() {
  const c = DG_CIRCUIT;
  if (!c) return '';
  const open = c.status === 'open';
  return `<div class="sec">🛑 Предохранитель очереди</div>
    <div class="card" style="margin:0 16px;padding:12px">
      <div style="font-size:13px;line-height:1.6">
        Состояние: <b>${open ? 'разомкнут' : 'закрыт'}</b><br>
        Отказов подряд: <b>${num(c.failures || 0)}</b>${open && c.cooldown_remaining_s ? `<br>Включится через: <b>${Math.ceil(Number(c.cooldown_remaining_s) / 60)} мин</b>` : ''}
      </div>
    </div>`;
}

function _dgFleet() {
  const h = DG_HEALTH;
  if (!h) return '';
  const total = Number(h.total || 0);
  let out = '<div class="sec">📱 Пульс флота</div>' + UI.stats([
    { ico: '✅', label: 'В порядке', value: h.healthy || 0 },
    { ico: '⚠️', label: 'В зоне риска', value: h.at_risk || 0 },
    { ico: '🚫', label: 'На карантине', value: h.quarantine || 0 },
    { ico: '📊', label: 'Всего', value: total },
  ]);
  if (total && Number(h.at_risk || 0) + Number(h.quarantine || 0) > 0) {
    out += `<div style="margin:8px 16px"><button class="btn btn-s" style="width:100%" onclick="healthGoAccounts('attention')">Показать проблемные аккаунты</button></div>`;
  }
  return out;
}

function _dgLive() {
  const d = DG_LIVE;
  if (!d) return '';
  const active = listOf(d, 'active_operations');
  const events = listOf(d, 'recent_events');
  const accStatus = d.account_status && typeof d.account_status === 'object' ? d.account_status : {};
  const queue = d.queue_depth && typeof d.queue_depth === 'object' ? d.queue_depth : {};
  let h = '<div class="sec">⚡ Прямо сейчас</div>';
  h += active.length
    ? '<div class="lst">' + active.map(o =>
        `<button type="button" class="li tap" style="width:100%;text-align:left;color:inherit;font:inherit;background:transparent;border:0;border-bottom:1px solid var(--sep)" onclick="openOpDetail(${Number(o.id)})">
          <span class="ava">⚙️</span>
          <span class="li-body"><span class="li-name">${esc(opRu(o.type) + ' #' + o.id)}</span>
          <span class="li-sub">${esc([o.status || '', o.started_at ? ago(o.started_at) : ''].filter(Boolean).join(' · '))}</span></span>
          <span class="chev">›</span>
        </button>`).join('') + '</div>'
    : '<div style="font-size:13px;color:var(--hint);padding:0 16px">В последнем ответе нет активных операций.</div>';

  const qKeys = Object.keys(queue);
  if (qKeys.length) {
    h += '<div class="sec">📥 В очереди по типам</div><div class="card" style="margin:0 16px;padding:12px;font-size:13px;line-height:1.7">' +
      qKeys.map(k => `${esc(opRu(k))}: <b>${num(queue[k])}</b>`).join('<br>') + '</div>';
  }
  const aKeys = Object.keys(accStatus);
  if (aKeys.length) {
    h += '<div class="sec">📱 Флот по состояниям</div><div class="card" style="margin:0 16px;padding:12px;font-size:13px;line-height:1.7">' +
      aKeys.map(k => `${esc(dgAccStatusRu(k))}: <b>${num(accStatus[k])}</b>`).join('<br>') + '</div>';
  }
  if (events.length) {
    h += '<div class="sec">🧾 Последние события</div><div class="lst">' + events.map(e =>
      `<div class="li"><div class="ava">${e.result === 'ok' || e.result === 'success' ? '✅' : (e.result ? '❌' : '•')}</div>
        <div class="li-body"><div class="li-name">${esc(String(e.action || 'действие'))}</div>
        <div class="li-sub">${esc([e.target ? String(e.target) : '', e.occurred_at ? ago(e.occurred_at) : ''].filter(Boolean).join(' · '))}</div></div>
      </div>`).join('') + '</div>';
    h += `<div style="margin:8px 16px"><button class="btn btn-s" style="width:100%" onclick="openActionLog()">Весь журнал действий →</button></div>`;
  }
  return h;
}
