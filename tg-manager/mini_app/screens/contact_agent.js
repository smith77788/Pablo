/* AG-UI 1.0 SSE subset. Sources and licenses: third_party/contact-agent-NOTICE.md. */
(function(root) {
  'use strict';
  const LIMIT = 1024 * 1024;
  function parser(onEvent) {
    let buffer = '', data = [];
    return {
      push(chunk, final) {
        buffer += chunk;
        if (buffer.length > LIMIT) throw new Error('Ответ поиска слишком большой');
        let end;
        while ((end = buffer.indexOf('\n')) >= 0) {
          let line = buffer.slice(0, end); buffer = buffer.slice(end + 1);
          if (line.endsWith('\r')) line = line.slice(0, -1);
          if (line === '') {
            if (data.length) onEvent(JSON.parse(data.join('\n')));
            data = [];
          } else if (line.startsWith('data:')) {
            data.push(line.slice(5).replace(/^ /, ''));
            if (data.reduce((n, value) => n + value.length, 0) > LIMIT)
              throw new Error('Ответ поиска слишком большой');
          }
        }
        if (final && (buffer.trim() || data.length)) throw new Error('Ответ поиска оборвался');
      }
    };
  }
  async function consume(response, ids, onPhase) {
    if (!response.ok) {
      if (response.status === 401) throw new Error('Сессия истекла. Войдите снова.');
      if (response.status === 429) throw new Error('Дождитесь завершения текущего поиска');
      throw new Error('Поиск не выполнен. Повторите запрос.');
    }
    if (!(response.headers.get('Content-Type') || '').startsWith('text/event-stream') || !response.body)
      throw new Error('Сервер вернул неверный ответ');
    let started = false, terminal = false, message = null, messageClosed = false;
    let answer = '', contacts = [], bytes = 0;
    const frame = parser(event => {
      if (!event || typeof event.type !== 'string' || terminal) throw new Error('Неверный порядок ответа');
      if (event.type === 'RUN_ERROR') {
        if(event.code==='AUTH_EXPIRED')throw new Error('Сессия истекла. Войдите снова.');
        if(event.code==='TIMEOUT')throw new Error('Поиск занял слишком много времени. Повторите запрос.');
        throw new Error('Поиск не выполнен. Повторите запрос.');
      }
      if (!started && event.type !== 'RUN_STARTED') throw new Error('Не получено начало поиска');
      switch (event.type) {
        case 'RUN_STARTED':
          if (started || event.runId !== ids.runId || event.threadId !== ids.threadId)
            throw new Error('Ответ относится к другому поиску');
          started = true; break;
        case 'STEP_STARTED': if (onPhase) onPhase('Ищем в ваших контактах…'); break;
        case 'STATE_SNAPSHOT':
          if (!event.snapshot || !Array.isArray(event.snapshot.contacts)) throw new Error('Неверный список контактов');
          contacts = event.snapshot.contacts; break;
        case 'TEXT_MESSAGE_START':
          if (message || event.role !== 'assistant' || typeof event.messageId !== 'string')
            throw new Error('Неверный ответ поиска');
          message = event.messageId; break;
        case 'TEXT_MESSAGE_CONTENT':
          if (!message || messageClosed || event.messageId !== message || typeof event.delta !== 'string')
            throw new Error('Неверный ответ поиска');
          answer += event.delta; break;
        case 'TEXT_MESSAGE_END':
          if (!message || messageClosed || event.messageId !== message) throw new Error('Неверный ответ поиска');
          messageClosed = true; break;
        case 'RUN_FINISHED':
          if (event.runId !== ids.runId || event.threadId !== ids.threadId || !messageClosed)
            throw new Error('Поиск не завершён');
          if (event.outcome && event.outcome.type !== 'success') throw new Error('Поиск не завершён');
          terminal = true; break;
      }
    });
    const reader = response.body.getReader(), decoder = new TextDecoder();
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) { frame.push(decoder.decode(), true); break; }
        bytes += chunk.value.byteLength;
        if (bytes > LIMIT) throw new Error('Ответ поиска слишком большой');
        frame.push(decoder.decode(chunk.value, {stream: true}), false);
      }
      if (!terminal) throw new Error('Связь оборвалась. Повторите поиск.');
      return {answer, contacts};
    } finally {
      try { await reader.cancel(); } catch (_) {}
      reader.releaseLock();
    }
  }
  function newInput(query) {
    const id = () => 'contact-' + (root.crypto && root.crypto.randomUUID
      ? root.crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2));
    return {threadId: id(), runId: id(), protocolVersion: '1.0',
      messages: [{id: id(), role: 'user', content: query}],
      tools: [], context: [], state: {}, forwardedProps: {}};
  }
  const api = {parser, consume, newInput};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.ContactAgent = api;
})(typeof window !== 'undefined' ? window : globalThis);
