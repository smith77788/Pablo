// Озвучка через отдельный сервер Mimvox. Текст остаётся черновиком: отправки нет.
function mimvoxStore() { return mimvoxStore.state || (mimvoxStore.state = {}); }
function mimvoxCore() { return mimvoxStore().api || (mimvoxStore().api = createMimvoxCore()); }
function openMimvox(text) { return mimvoxCore().open(text); }
function mimvoxGenerate() { return mimvoxCore().generate(); }
function mimvoxCancel() { return mimvoxCore().cancel(); }
function mimvoxInvalidate() { return mimvoxCore().invalidate(); }
function mimvoxFromEditor(id) {
  const editor = document.getElementById(id);
  if (editor) return openMimvox(editor.value);
}

function createMimvoxCore() {
  'use strict';
  let revision = 0, settings = null, controller = null, audioUrl = null, timer = null;
  const byId = id => document.getElementById(id);
  const visible = () => byId('s-mimvox')?.classList.contains('show');
  function mvNote(text) { const n = byId('mimvoxStatus'); if (n) n.textContent = text; }
  function mvReleaseAudio() {
    const audio = byId('mimvoxAudio');
    if (audio) { audio.pause(); audio.removeAttribute('src'); audio.load(); }
    if (audioUrl) URL.revokeObjectURL(audioUrl);
    audioUrl = null;
    byId('mimvoxResult')?.replaceChildren();
  }
  function mvStopWaiting() {
    revision++;
    if (controller) controller.abort();
    controller = null;
    clearTimeout(timer); timer = null;
    mvReleaseAudio();
    mvBusy(false);
  }
  function mvBusy(value) {
    const form = byId('mimvoxForm');
    if (form) form.querySelectorAll('input,select,textarea,button[type=submit]').forEach(el => { el.disabled = value; });
    const mvCancel = byId('mimvoxCancel');
    if (mvCancel) { mvCancel.hidden = !value; mvCancel.style.display = value ? '' : 'none'; }
  }
  function mvEnsureScreen() {
    if (byId('s-mimvox')) return;
    const el = document.createElement('div');
    el.id = 's-mimvox'; el.className = 'screen';
    el.innerHTML = '<div class="hdr"><button class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title">Озвучка Mimvox</div><button class="back" onclick="openMimvox()" aria-label="Проверить подключение">⟳</button></div>' +
      '<div class="sb" style="padding:12px 16px;overflow-wrap:anywhere;min-width:0">' +
      '<div class="ui-block" style="margin:0 0 12px"><p>Озвучьте текст своим голосом или голосом, на использование которого получено разрешение. Аудио можно прослушать и скачать. Сообщения и публикации автоматически не отправляются.</p>' +
      '<p class="hint">Озвучка доступна только при подтверждённой локальной обработке. Внешняя передача текста запрещена.</p></div>' +
      '<div id="mimvoxConnection" role="status" aria-live="polite"></div>' +
      '<form id="mimvoxForm" class="field" hidden oninput="mimvoxInvalidate()" onchange="mimvoxInvalidate()" onsubmit="event.preventDefault();mimvoxGenerate()">' +
      '<label for="mimvoxText">Текст для озвучки</label><textarea id="mimvoxText" rows="7" maxlength="4096" style="width:100%;box-sizing:border-box" placeholder="Введите текст или откройте озвучку из редактора"></textarea>' +
      '<p class="hint">До 4096 символов. Шаблоны и варианты спинтакса нужно раскрыть перед озвучкой.</p>' +
      '<label for="mimvoxVoice">Доступный голос</label><select id="mimvoxVoice" style="width:100%;min-height:44px"></select>' +
      '<label for="mimvoxLanguage">Язык текста</label><input id="mimvoxLanguage" maxlength="8" placeholder="Автоматически, либо ru, en, uk…" pattern="[a-z]{2,3}(-[A-Za-z]{2,4})?" style="width:100%;box-sizing:border-box;min-height:44px">' +
      '<label for="mimvoxFormat">Формат файла</label><select id="mimvoxFormat" style="width:100%;min-height:44px"><option value="mp3">MP3</option><option value="wav">WAV</option><option value="opus">Opus</option></select>' +
      '<label class="chk-row" style="min-height:44px;align-items:center;margin:12px 0"><input id="mimvoxConsent" type="checkbox" required> Подтверждаю право использовать выбранный голос</label>' +
      '<button type="submit" class="btn btn-p" style="min-height:44px;width:100%">Создать аудио</button></form>' +
      '<button id="mimvoxCancel" class="btn btn-s" hidden onclick="mimvoxCancel()" style="display:none;min-height:44px;width:100%;margin-top:8px">Отменить ожидание</button>' +
      '<p id="mimvoxStatus" role="status" aria-live="polite"></p><div id="mimvoxResult"></div></div>';
    document.body.appendChild(el);
    // Навигация общая для всех экранов; скрытый экран не сохраняет аудио или запрос.
    new MutationObserver(() => { if (!visible() && (controller || audioUrl)) mvStopWaiting(); })
      .observe(el, {attributes:true, attributeFilter:['class']});
    window.addEventListener('pagehide', mvStopWaiting);
    document.addEventListener('visibilitychange', () => { if (document.hidden) mvStopWaiting(); });
  }
  async function mvOpen(text) {
    mvEnsureScreen();
    const draft = typeof text === 'string' ? text : byId('mimvoxText').value;
    mvStopWaiting(); settings = null;
    push('s-mimvox');
    const current = ++revision;
    byId('mimvoxText').value = draft;
    byId('mimvoxConsent').checked = false;
    byId('mimvoxForm').hidden = true;
    byId('mimvoxConnection').textContent = 'Проверяем сервер и доступные голоса…';
    mvNote('');
    try {
      const data = await api('/api/miniapp/mimvox');
      if (current !== revision || !visible()) return;
      settings = data;
      byId('mimvoxConnection').textContent = data.message || (data.ready ? 'Сервер готов к озвучке.' : 'Сервер пока не готов.');
      if (data.privacy_blocked) return;
      if (!data.configured || !data.enabled) {
        byId('mimvoxConnection').textContent += ' Администратор должен настроить адрес сервера, токен и доступ к голосам в конфигурации Infragram, затем включить интеграцию.';
        return;
      }
      if (!data.ready || !Array.isArray(data.voices) || !data.voices.length) return;
      const voice = byId('mimvoxVoice'); voice.replaceChildren();
      data.voices.forEach(item => {
        const opt = document.createElement('option');
        opt.value = item.id; opt.textContent = item.name + (item.language ? ' · ' + item.language : '');
        voice.appendChild(opt);
      });
      byId('mimvoxText').maxLength = Math.min(4096, Number(data.max_chars) || 4096);
      byId('mimvoxForm').hidden = false;
    } catch (e) {
      if (current !== revision || !visible()) return;
      byId('mimvoxConnection').textContent = errRu(e, 'Не удалось проверить сервер. Нажмите «Проверить подключение» и повторите.');
    }
  }
  async function mvGenerate() {
    if (controller || !settings?.configured || !settings?.enabled || !settings?.ready || !Array.isArray(settings.voices) || !visible()) return;
    const text = byId('mimvoxText').value.trim();
    const voice = byId('mimvoxVoice').value;
    const format = byId('mimvoxFormat').value;
    const language = byId('mimvoxLanguage').value.trim();
    if (!text || [...text].length > Math.min(4096, Number(settings.max_chars) || 4096)) { mvNote('Введите текст в пределах указанной длины.'); return; }
    if (!byId('mimvoxConsent').checked) { mvNote('Подтвердите право использовать голос.'); return; }
    if (!settings.voices.some(item => String(item.id) === voice)) { mvNote('Выберите доступный голос.'); return; }
    if (language && !/^[a-z]{2,3}(?:-[A-Za-z]{2,4})?$/.test(language)) { mvNote('Укажите код языка, например ru или en.'); return; }
    mvReleaseAudio();
    const current = ++revision, ac = new AbortController();
    controller = ac; mvBusy(true); mvNote('Создаём аудио. При первом запуске модель может загружаться дольше обычного…');
    timer = setTimeout(() => ac.abort(), 185000);
    const body = JSON.stringify({text, voice, format, consent:true, ...(language ? {language} : {})});
    const request = () => fetch('/api/miniapp/mimvox/speech', {method:'POST', cache:'no-store', signal:ac.signal,
      headers:{'Authorization':'Bearer '+TK, 'Content-Type':'application/json'}, body});
    try {
      let response = await request();
      if (response.status === 401) { await _reAuth(); if (ac.signal.aborted || current !== revision) return; response = await request(); }
      if (!response.ok) {
        let error = null;
        try { error = await response.json(); } catch (_) { /* Не показываем HTML шлюза. */ }
        throw new Error(typeof error?.error === 'string' && /[а-яё]/i.test(error.error) ? error.error : 'Не удалось создать аудио. Проверьте подключение и повторите.');
      }
      const mime = (response.headers.get('Content-Type') || '').split(';')[0];
      if (!['audio/mpeg','audio/mp3','audio/wav','audio/x-wav','audio/ogg','audio/opus'].includes(mime)) throw new Error('Сервер вернул неподдерживаемый формат аудио.');
      const blob = await response.blob();
      if (ac.signal.aborted || current !== revision || !visible()) return;
      if (byId('mimvoxText').value.trim() !== text || byId('mimvoxVoice').value !== voice ||
          byId('mimvoxLanguage').value.trim() !== language || byId('mimvoxFormat').value !== format || !byId('mimvoxConsent').checked) {
        mvNote('Текст или параметры изменились. Создайте аудио заново.'); return;
      }
      if (!blob.size || blob.size > 20 * 1024 * 1024) throw new Error('Аудиофайл пустой или превышает допустимый размер.');
      audioUrl = URL.createObjectURL(blob);
      const audio = document.createElement('audio'); audio.id = 'mimvoxAudio'; audio.controls = true; audio.src = audioUrl; audio.style.width = '100%';
      const download = document.createElement('a'); download.href = audioUrl; download.download = 'infragram-mimvox.' + format;
      download.textContent = 'Скачать аудио'; download.className = 'btn btn-s'; download.style.minHeight = '44px';
      byId('mimvoxResult').replaceChildren(audio, download);
      mvNote('Аудио готово. Прослушайте результат перед использованием. Это синтезированная речь.');
    } catch (e) {
      if (current !== revision || !visible()) return;
      mvNote(e?.name === 'AbortError' ? 'Время ожидания истекло. Сервер мог продолжить обработку; проверьте его перед повтором.' : errRu(e, 'Не удалось связаться с сервером озвучки. Попробуйте позже.'));
    } finally {
      if (current === revision) { clearTimeout(timer); timer = null; controller = null; mvBusy(false); }
    }
  }
  function mvCancel() { mvStopWaiting(); mvNote('Ожидание отменено. Обработка на сервере могла продолжиться.'); }
  function mvInvalidate() {
    // Отключение фокусированного поля само вызывает change в браузере.
    // Во время запроса поля заблокированы, а перед результатом сверяем снимок.
    if (audioUrl) { mvStopWaiting(); mvNote('Текст или параметры изменились. Создайте аудио заново.'); }
  }
  return {open:mvOpen, generate:mvGenerate, cancel:mvCancel, invalidate:mvInvalidate};
}
