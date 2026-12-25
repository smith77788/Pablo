// Web Speech API: только подтверждённое локальное распознавание.
// https://w3c.github.io/speech-api/ — processLocally + available()
// Маленький держатель состояния остаётся в старте, ядро загружается по обращению.
function _liveDictationStore() {
  return _liveDictationStore.state || (_liveDictationStore.state = {api:null});
}
function liveDictationControls(name) {
  const store = _liveDictationStore();
  return (store.api || (store.api = createLiveDictationCore())).controls(name);
}
function liveDictationStart(name) {
  const store = _liveDictationStore();
  return (store.api || (store.api = createLiveDictationCore())).start(name);
}
function liveDictationStop() {
  const store = _liveDictationStore();
  if (store.api) store.api.stop();
}
function liveDictationCancel(text) {
  const store = _liveDictationStore();
  if (store.api) store.api.cancel(text);
}
function liveDictationSpeak(name) {
  const editor = name === 'vault' ? document.getElementById('vchatInput')
    : name === 'inbox' ? _ibEl('ibReplyText') : null;
  if (editor) { liveDictationCancel(); return openMimvox(); }
}
window.liveDictationControls = liveDictationControls;
window.liveDictationStart = liveDictationStart;
window.liveDictationStop = liveDictationStop;
window.liveDictationCancel = liveDictationCancel;

function createLiveDictationCore() {
  'use strict';
  let active = null, pending = null, epoch = 0;
  function recognitionClass() {
    const policy = document.permissionsPolicy || document.featurePolicy;
    try {
      if (policy && typeof policy.allowsFeature === 'function' && !policy.allowsFeature('microphone')) return null;
    } catch (_) { /* Старый/неизвестный Policy API не определяет доступность. */ }
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    return Recognition && Recognition.prototype && "processLocally" in Recognition.prototype &&
      typeof Recognition.available === "function" ? Recognition : null;
  }
  function context(name) {
    if (name !== 'vault' && name !== 'inbox') return null;
    const el = id => name === 'vault' ? document.getElementById(id) : _ibEl(id);
    return {el, editor: el(name === 'vault' ? 'vchatInput' : 'ibReplyText'),
      peer: name === 'vault' ? VAULT_CHAT : (_ibPeer || {}).peer_user_id,
      readonly: name === 'vault' && (VAULT_READ_ONLY ||
        (typeof VAULT_CAN_REPLY !== 'undefined' && !VAULT_CAN_REPLY))};
  }
  function valid(s) {
    const now = context(s.name);
    return active === s && now && !now.readonly && now.peer === s.peer &&
      now.editor === s.editor && now.el(s.name + 'Dictation') === s.host &&
      (typeof TK === 'undefined' ? null : TK) === s.proof &&
      s.editor.isConnected && s.editor.getClientRects().length > 0 &&
      !s.editor.disabled && !s.editor.readOnly && s.editor.value === s.expected;
  }
  function status(s, text) {
    const node = s.host.querySelector('[data-dictation-status]');
    if (node) node.textContent = text;
  }
  function interim(s, text) {
    const node = s.host.querySelector('[data-dictation-interim]');
    if (node) node.textContent = text;
  }
  function buttons(s, busy) {
    const start = s.host.querySelector('[data-dictation-start]');
    if (start) start.disabled = busy;
    s.host.querySelectorAll('[data-dictation-session]').forEach(b => { b.hidden = !busy; });
  }
  function finish(s, text, abort) {
    if (active !== s) return;
    active = null;
    clearTimeout(s.timer);
    s.observer.disconnect();
    s.editor.removeEventListener('input', s.onInput);
    s.rec.onstart = s.rec.onresult = s.rec.onerror = s.rec.onend = null;
    interim(s, ''); buttons(s, false); status(s, text);
    if (abort) { try { s.rec.abort(); } catch (_) {} }
  }
  function cancel(text) {
    epoch++;
    if (pending) {
      const check = pending; pending = null;
      buttons(check, false); status(check, text || 'Проверка локальной диктовки отменена.');
    }
    if (active) finish(active, text || 'Диктовка отменена. Уже добавленный текст можно редактировать.', true);
  }
  function controls(name) {
    if (name !== 'vault' && name !== 'inbox') return '';
    const available = !!recognitionClass() && window.isSecureContext === true;
    return `<div id="${name}Dictation" style="min-width:0;max-width:100%;margin-top:6px;overflow-wrap:anywhere">
      <div style="font-size:var(--fs-xs);color:var(--hint)">${available
        ? 'Диктовка только на устройстве, если установлен локальный русский язык. Проверим наличие перед микрофоном. Текст остаётся черновиком.'
        : 'Локальная диктовка недоступна в этом браузере. Введите текст вручную.'}</div>
      ${available ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
      <button type="button" class="btn btn-s" data-dictation-start style="min-height:44px;min-width:44px;white-space:normal" onclick="liveDictationStart('${name}')">🎙 Диктовать</button>
      <button type="button" class="btn btn-s" data-dictation-session hidden style="min-height:44px;min-width:44px;white-space:normal" onclick="liveDictationStop()">Остановить</button>
      <button type="button" class="btn btn-s" data-dictation-session hidden style="min-height:44px;min-width:44px;white-space:normal" onclick="liveDictationCancel()">Отменить</button></div>` : ''}
      <div data-dictation-status role="status" aria-live="polite" style="font-size:var(--fs-sm)"></div>
      <button type="button" class="btn btn-s" style="min-height:44px;margin-top:4px" onclick="liveDictationSpeak('${name}')">🎙 Озвучить черновик</button>
      <div data-dictation-interim aria-label="Промежуточный текст диктовки" style="font-size:var(--fs-sm);color:var(--hint);white-space:pre-wrap"></div></div>`;
  };
  async function start(name) {
    cancel();
    const request = epoch;
    const c = context(name), Recognition = recognitionClass();
    if (!c || !c.editor || !c.peer || c.readonly) return;
    const host = c.el(name + 'Dictation');
    if (!host) return;
    const hint = text => { const n = host.querySelector('[data-dictation-status]'); if (n) n.textContent = text; };
    if (!Recognition || window.isSecureContext !== true) { hint('Локальная диктовка недоступна. Введите текст вручную.'); return; }
    const expected = c.editor.value;
    const proof = typeof TK === 'undefined' ? null : TK;
    const current = () => {
      const now = context(name);
      return request === epoch && now && !now.readonly && now.peer === c.peer && now.editor === c.editor &&
        now.el(name + 'Dictation') === host && c.editor.isConnected && c.editor.getClientRects().length > 0 &&
        !c.editor.disabled && !c.editor.readOnly && c.editor.value === expected && !document.hidden &&
        (typeof TK === 'undefined' ? null : TK) === proof;
    };
    if (!current()) return;
    const check = pending = {host};
    buttons(check, true); hint('Проверяем наличие локальной модели…');
    let local, checkTimer;
    try {
      local = await Promise.race([Recognition.available({langs:['ru-RU'],processLocally:true}),
        new Promise(resolve => {checkTimer = setTimeout(() => resolve(null), 5000);})]);
    } catch (_) { if (current()) hint('Не удалось подтвердить локальную модель. Введите текст вручную.'); return; }
    finally {
      clearTimeout(checkTimer);
      if (pending === check) { pending = null; buttons(check, false); }
    }
    if (!current()) {
      if (request === epoch && context(name)?.el(name + 'Dictation') === host) hint('Проверка отменена: редактор или черновик изменился.');
      return;
    }
    if (local !== 'available') { hint('Локальная модель русского языка недоступна. Введите текст вручную.'); return; }
    let rec;
    try {
      rec = new Recognition();
      rec.processLocally = true;
      if (rec.processLocally !== true) throw new Error('local recognition unavailable');
    } catch (_) { hint('Не удалось подтвердить локальную диктовку. Введите текст вручную.'); return; }
    if (!current()) return;
    const s = {name, editor: c.editor, peer: c.peer, host, proof, expected: c.editor.value, rec, listening: false, timer: null, finalIndexes: new Set()};
    s.observer = new MutationObserver(() => { if (!valid(s)) finish(s, 'Диктовка остановлена: редактор или диалог изменился.', true); });
    s.onInput = () => { if (!valid(s)) finish(s, 'Диктовка остановлена: черновик изменился.', true); };
    active = s;
    if (!valid(s)) { active = null; return; }
    s.observer.observe(document.body, {subtree:true, childList:true, attributes:true, attributeFilter:['class','style','hidden','disabled','readonly']});
    s.editor.addEventListener('input', s.onInput);
    rec.lang = 'ru-RU'; rec.continuous = true; rec.interimResults = true;
    buttons(s, true); status(s, 'Ожидаем разрешение браузера на микрофон…');
    rec.onstart = () => {
      if (valid(s)) { s.listening = true; status(s, 'Слушаю… Финальные фразы добавляются в черновик.'); }
      else finish(s, 'Диктовка остановлена.', true);
    };
    rec.onresult = event => {
      if (!valid(s)) { finish(s, 'Диктовка остановлена: редактор или диалог изменился.', true); return; }
      let pending = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i], text = String(result[0].transcript || '').trim();
        if (!result.isFinal) { pending += (pending ? ' ' : '') + text; continue; }
        if (!text || s.finalIndexes.has(i)) continue;
        s.finalIndexes.add(i);
        const next = s.editor.value + (s.editor.value && !/\s$/.test(s.editor.value) ? ' ' : '') + text;
        if (s.editor.maxLength > 0 && next.length > s.editor.maxLength) {
          finish(s, 'Достигнут предел длины черновика. Последняя фраза не добавлена.', true); return;
        }
        s.expected = next; s.editor.value = next;
        s.editor.dispatchEvent(new Event('input', {bubbles:true}));
        if (!valid(s)) return;
      }
      interim(s, pending ? 'Распознаётся: ' + pending : '');
    };
    rec.onerror = event => {
      const messages = {'not-allowed':'Нет разрешения на микрофон. Разрешите доступ в настройках браузера или введите текст.',
        'service-not-allowed':'Служба распознавания недоступна в этом браузере.', 'audio-capture':'Микрофон недоступен.',
        'network':'Локальное распознавание недоступно. Внешняя передача запрещена.', 'no-speech':'Речь не распознана. Можно повторить диктовку.',
        'language-not-supported':'Браузер не поддерживает распознавание русского языка.'};
      finish(s, messages[event.error] || 'Диктовка прервана браузером. Введите текст или повторите.', true);
    };
    rec.onend = () => finish(s, 'Диктовка завершена. Проверьте и отредактируйте черновик перед отправкой.', false);
    // Не оставляем незавершённый запрос разрешения или микрофон без ограничения.
    s.timer = setTimeout(() => finish(s, 'Диктовка остановлена по времени. При необходимости запустите снова.', true), 120000);
    try {
      if (rec.processLocally !== true) throw new Error('local recognition unavailable');
      rec.start();
    } catch (_) { finish(s, 'Не удалось запустить локальную диктовку. Введите текст вручную.', true); }
  };
  function stop() {
    if (pending) { cancel(); return; }
    const s = active;
    if (!s) return;
    if (!valid(s)) { cancel(); return; }
    status(s, 'Завершаем распознавание…');
    clearTimeout(s.timer);
    s.timer = setTimeout(() => finish(s, 'Диктовка остановлена. Проверьте черновик.', true), 1500);
    try { s.rec.stop(); } catch (_) { finish(s, 'Диктовка остановлена.', true); }
  };
  window.addEventListener('pagehide', () => cancel());
  // Системное окно разрешения может забрать фокус до onstart.
  window.addEventListener('blur', () => { if (pending || (active && active.listening)) cancel(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) cancel(); });
  return {controls, start, stop, cancel};
}
