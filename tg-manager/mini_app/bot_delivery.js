// Owner-only diagnostics. The URL and Telegram error are data, never markup.
function element(tag, text, style) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (style) el.style.cssText = style;
  return el;
}
function action(label, onClick, kind = 's') {
  const button = element('button', label, 'min-height:44px;white-space:normal');
  button.type = 'button';
  button.className = 'btn btn-' + kind;
  button.onclick = onClick;
  return button;
}
function safeError(value) {
  return typeof value === 'string' ? value
    .replace(/https?:\/\/\S+/gi, '[адрес скрыт]')
    .replace(/\b\d{5,}:[\w-]{10,}\b/g, '[токен скрыт]') : '';
}
function formatDate(seconds) {
  if (!Number.isSafeInteger(seconds) || seconds < 1) return '';
  const date = new Date(seconds * 1000);
  return Number.isFinite(date.getTime()) ? date.toLocaleString('ru-RU') : '';
}

export async function mountBotDelivery(root, ctx) {
  let busy = false;
  const status = element('p', '', 'margin:0;overflow-wrap:anywhere');
  status.setAttribute('role', 'status');
  const tools = element('div', '', 'display:flex;gap:8px;flex-wrap:wrap');
  const refresh = action('Проверить снова', () => load());
  tools.append(refresh);
  const body = element('div', '', 'display:grid;gap:12px;min-width:0');
  const card = element('section', '', 'display:grid;gap:12px;margin:12px 0;padding:14px');
  card.className = 'card';
  card.append(status, tools, body);
  root.replaceChildren(card);

  async function load(outcome = '') {
    if (busy || !ctx.current()) return;
    busy = refresh.disabled = true;
    status.textContent = 'Проверяем статус в Telegram…';
    body.replaceChildren();
    try {
      const d = await ctx.read();
      if (!ctx.current()) return;
      if (typeof d?.url !== 'string' || !Number.isSafeInteger(d.pending_update_count) || d.pending_update_count < 0) {
        throw Error();
      }
      const installed = Boolean(d.url);
      status.textContent = installed ? 'Вебхук настроен' : 'Вебхук не установлен';
      const pending = element('strong', 'Ожидают доставки: ' + d.pending_update_count.toLocaleString('ru-RU'));
      body.append(pending);
      if (outcome) {
        const message = outcome === 'accepted' ? (installed
          ? 'Telegram подтвердил отключение, но вебхук сейчас снова установлен.'
          : 'Telegram подтвердил отключение.')
          : 'Ответ на отключение не подтверждён. Выше показано состояние по новой проверке.';
        body.append(element('p', message, 'margin:0;overflow-wrap:anywhere'));
      }
      if (!installed) {
        body.append(element('p', 'Telegram не сообщает, запущен ли сейчас опрос обновлений.', 'margin:0'));
        return;
      }
      const last = safeError(d.last_error_message), date = formatDate(d.last_error_date);
      if (last || date) {
        const note = element('div', '', 'display:grid;gap:6px;overflow-wrap:anywhere');
        note.append(element('strong', 'Последняя ошибка Telegram' + (date ? ' · ' + date : '')));
        if (last) note.append(element('div', last));
        body.append(note);
      }
      try {
        const url = new URL(d.url);
        if (url.protocol === 'https:' || url.protocol === 'http:') {
          body.append(element('div', 'Приёмник: ' + url.host, 'overflow-wrap:anywhere'));
        }
      } catch (_) { /* The raw URL is only shown on explicit request. */ }
      const details = element('details');
      const summary = element('summary', 'Адрес и параметры', 'min-height:44px;cursor:pointer;padding:10px 0');
      const list = element('div', '', 'display:grid;gap:8px;overflow-wrap:anywhere');
      details.append(summary, list);
      details.addEventListener('toggle', () => {
        list.replaceChildren();
        if (!details.open || !ctx.current()) return;
        list.append(element('small', 'В полном адресе может быть секрет. Не делитесь им.'),
          element('code', d.url, 'overflow-wrap:anywhere;user-select:all'),
          action('Скопировать адрес', () => { if (ctx.current()) ctx.copy(d.url); }));
        if (Number.isSafeInteger(d.max_connections) && d.max_connections > 0) {
          list.append(element('div', 'Максимум соединений: ' + d.max_connections));
        }
        if (Array.isArray(d.allowed_updates) && d.allowed_updates.length) {
          list.append(element('div', 'Типы обновлений: ' + d.allowed_updates.filter(s => typeof s === 'string').join(', ')));
        }
      });
      body.append(details);
      if (!outcome) {
        const stop = action('Отключить вебхук', () => disconnect(stop), 'd');
        body.append(stop);
      }
    } catch (_) {
      if (ctx.current()) status.textContent = outcome
        ? 'Не удалось подтвердить итог. Проверьте статус снова.'
        : 'Не удалось узнать статус. Проверьте снова.';
    } finally {
      busy = refresh.disabled = false;
    }
  }

  async function disconnect(button) {
    if (!ctx.current() || busy) return;
    busy = button.disabled = refresh.disabled = true;
    let outcome;
    try {
      if (!await ctx.confirm() || !ctx.current()) return;
      const r = await ctx.disconnect();
      outcome = r?.ok === true ? 'accepted' : 'uncertain';
    } catch (_) {
      outcome = 'uncertain';
    } finally {
      busy = button.disabled = refresh.disabled = false;
    }
    if (ctx.current()) {
      await load(outcome);
      if (ctx.current()) refresh.focus({preventScroll:true});
    }
  }

  await load();
}
