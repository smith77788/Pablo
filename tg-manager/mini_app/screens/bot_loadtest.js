// ── Нагрузочный тест бота (screens/bot_loadtest.js) ─────────────────────────
// Экран показывает ступенчатый тест вебхука/API: прогресс, график ступеней,
// итог — «бот держит ~N запросов в секунду». Запуск в одно нажатие из карточки
// бота. Используется SSE-поток /api/miniapp/bot/{id}/loadtest.
'use strict';

let _ltBotId = 0, _ltBotName = '', _ltRunning = false, _ltSteps = [];

async function openBotLoadtest(botId, botName) {
  // Новый вход — гасим прошлый поток. Иначе «назад» и снова «Запустить»
  // открывал ВТОРОЙ SSE на тот же бот, пока первый ещё лил ступени.
  if (_ltAbort) {
    try { _ltAbort.abort(); } catch (_) {}
    _ltAbort = null;
  }
  _ltBotId = botId;
  _ltBotName = botName || 'бот';
  _ltRunning = false;
  _ltSteps = [];
  push('s-bot-loadtest');
  txt('ltTitle', '⚡ Нагрузочный тест');
  txt('ltBot', esc(_ltBotName));
  txt('ltBody', _ltIdleHtml());
}

function _ltIdleHtml() {
  return `
    <div class="card" style="margin-top:12px">
      <div class="card-body" style="text-align:center;padding:20px 16px">
        <div style="font-size:40px;margin-bottom:12px">🚀</div>
        <div style="font-size:var(--fs-lg);font-weight:600;margin-bottom:8px">Проверьте, сколько выдержит ваш бот</div>
        <div class="hint" style="margin-bottom:16px">Нагрузка растёт ступенями (1→2→5→10→20→50 в секунду), пока бот не начнёт тормозить.</div>
        <button class="btn btn-p" style="width:100%;font-size:var(--fs-lg);padding:12px" onclick="_ltStart()">Запустить тест</button>
      </div>
    </div>
    <div class="card" style="margin-top:8px">
      <div class="card-body" style="padding:12px 16px">
        <div class="field-label" style="margin-bottom:4px">Дополнительно (необязательно)</div>
        <div class="hint" style="margin-bottom:8px">Если у вебхука задан secret_token</div>
        <input id="ltSecret" class="inp" placeholder="webhook secret" autocomplete="off" style="margin-bottom:8px">
        <div class="hint" style="margin-bottom:8px">Ваш chat_id — чтобы ответы бота приходили вам</div>
        <input id="ltChatId" class="inp" placeholder="chat_id" inputmode="numeric" autocomplete="off">
      </div>
    </div>`;
}

function _ltStart() {
  if (_ltRunning) return;
  if (_ltAbort) {
    try { _ltAbort.abort(); } catch (_) {}
    _ltAbort = null;
  }
  _ltRunning = true;
  _ltSteps = [];
  txt('ltBody', '<div class="spin-wrap"><div class="spin"></div></div><div id="ltLog" style="padding:12px 16px"></div>');
  const body = {};
  const secret = (document.getElementById('ltSecret') || {}).value;
  const chatId = (document.getElementById('ltChatId') || {}).value;
  if (secret) body.webhook_secret = secret;
  if (chatId) body.chat_id = parseInt(chatId, 10);

  const ctrl = new AbortController();
  _ltAbort = ctrl;
  fetch('/api/miniapp/bot/' + _ltBotId + '/loadtest', {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + TK},
    body: JSON.stringify(body),
    signal: ctrl.signal,
  }).then(async resp => {
    if (!resp.ok) {
      const t = await resp.text().catch(() => 'ошибка');
      _ltDone('Ошибка: ' + t);
      return;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const lines = buf.split('\n');
      buf = lines.pop();
      for (const line of lines) {
        if (line.startsWith('data: ')) {
          try { _ltEvent(JSON.parse(line.slice(6))); } catch (_) {}
        }
      }
    }
    if (!_ltRunning) return;
    _ltDone('Тест завершён.');
  }).catch(e => {
    if (e.name === 'AbortError') return;
    const body = document.getElementById('ltBody');
    if (body) body.querySelector('.spin-wrap')?.remove();
    _ltDone('Ошибка соединения: ' + e.message);
  });
}

let _ltAbort = null;

function _ltEvent(ev) {
  const log = document.getElementById('ltLog');
  if (!log) return;
  if (ev.event === 'info') {
    const mode = ev.mode === 'webhook' ? 'вебхук' : 'Bot API (getMe)';
    log.innerHTML = `<div class="hint" style="margin-bottom:8px">${esc(ev.bot)} · ${esc(mode)}</div>
                     <div id="ltSteps"></div><div id="ltVerdict"></div>`;
  } else if (ev.event === 'step_start') {
    const el = document.getElementById('ltSteps');
    if (el) el.innerHTML += `<div id="ltStep${ev.rps}" class="row" style="min-height:36px;opacity:.5">
      <div class="row-ico"><div class="spin" style="width:18px;height:18px;border-width:2px"></div></div>
      <div class="row-body"><div class="row-name">${ev.rps}/с</div>
      <div class="row-val">идёт…</div></div></div>`;
  } else if (ev.event === 'step_done') {
    _ltSteps.push(ev);
    const el = document.getElementById('ltStep' + ev.target_rps);
    if (el) {
      const ok = ev.passed;
      const ico = ok ? '✅' : '⚠️';
      const p50 = ev.p50_ms != null ? Math.round(ev.p50_ms) : '—';
      const p95 = ev.p95_ms != null ? Math.round(ev.p95_ms) : '—';
      const detail = `ok ${ev.ok}/${ev.completed}  p50 ${p50} мс  p95 ${p95} мс` +
                     (ev.rate_limited_429 ? `  429: ${ev.rate_limited_429}` : '') +
                     (ev.error_pct > 0 ? `  ошибок ${ev.error_pct.toFixed(1)}%` : '');
      el.style.opacity = '1';
      el.innerHTML = `<div class="row-ico">${esc(ico)}</div>
        <div class="row-body"><div class="row-name">${esc(String(ev.target_rps))}/с</div>
        <div class="row-val">${esc(detail)}</div></div>`;
    }
  } else if (ev.event === 'done') {
    _ltRunning = false;
    const el = document.getElementById('ltVerdict');
    if (el) {
      el.innerHTML = `<div class="card" style="margin-top:12px">
        <div class="card-body" style="padding:16px;text-align:center">
          <div style="font-size:28px;margin-bottom:8px">${ev.max_rps > 0 ? '✅' : '⚠️'}</div>
          <div style="font-size:var(--fs-lg);font-weight:600">${esc(ev.verdict)}</div>
        </div></div>
        <button class="btn btn-s" style="width:100%;margin-top:12px" onclick="openBotLoadtest(${_ltBotId},'${escJs(_ltBotName)}')">Повторить</button>`;
    }
  } else if (ev.event === 'error') {
    _ltDone('Ошибка: ' + ev.message);
  }
}

function _ltDone(msg) {
  _ltRunning = false;
  // Спиннер в ltBody гасим всегда: иначе при ошибке/финише экран остаётся
  // в вечной загрузке без кнопок.
  const body = document.getElementById('ltBody');
  if (body) {
    const sp = body.querySelector('.spin-wrap');
    if (sp) sp.remove();
  }
  const log = document.getElementById('ltLog');
  if (log && !document.getElementById('ltVerdict')?.innerHTML) {
    log.innerHTML += `<div class="card" style="margin-top:12px"><div class="card-body" style="padding:16px;text-align:center">
      <div style="font-size:var(--fs-lg)">${esc(msg)}</div></div></div>
      <button class="btn btn-s" style="width:100%;margin-top:12px" onclick="openBotLoadtest(${_ltBotId},'${escJs(_ltBotName)}')">Повторить</button>`;
  }
}
