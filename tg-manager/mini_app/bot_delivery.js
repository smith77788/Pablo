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
// Telegram называет причину последней неудачной доставки СВОИМИ словами и
// только по-английски («Connection timed out», «Wrong response from the
// webhook: 502 Bad Gateway»). Владелец по-английски не читает, а именно эта
// строка объясняет, почему бот молчит, — то есть единственная строка на экране,
// ради которой на него и заходят, была для него нечитаемой.
//
// Исходную строку мы НЕ прячем: перевод ставится над ней, а она остаётся
// подписью. Причин у Telegram немного и они устойчивы, но список заведомо
// неполный, поэтому незнакомая причина показывается как есть, а не подменяется
// общими словами «что-то пошло не так» — это была бы потеря единственной
// зацепки.
const WEBHOOK_WHY = [
  [/too many requests[^0-9]*(\d+)/i, (m) =>
    `Telegram придержал доставку из-за частоты запросов: повтор примерно через ${m[1]} с. Это ограничение платформы, его надо переждать.`],
  [/wrong response from the webhook:\s*(\d{3})/i, (m) =>
    `Приёмник ответил кодом ${m[1]} вместо 200. Telegram считает доставку неудачной и повторяет её; проверьте журнал приёмника.`],
  [/connection timed out|read timeout|timeout expired/i, () =>
    'Приёмник не ответил за отведённое Telegram время. Проверьте, что сервер запущен и отвечает быстро, не дожидаясь обработки.'],
  [/connection refused/i, () =>
    'Приёмник отказал в соединении: по этому адресу и порту никто не слушает.'],
  [/failed to resolve host|no address associated with hostname|name or service not known/i, () =>
    'Адрес приёмника не находится в DNS. Проверьте домен и его записи.'],
  [/ssl error|certificate|wrong version number|handshake/i, () =>
    'Telegram не принял сертификат приёмника. Нужен действующий HTTPS с полной цепочкой сертификатов.'],
  [/unauthorized|forbidden/i, () =>
    'Приёмник ответил «доступ запрещён». Проверьте секрет вебхука и правила доступа.'],
];
function explainError(value) {
  for (const [pattern, say] of WEBHOOK_WHY) {
    const m = String(value).match(pattern);
    if (m) return say(m);
  }
  return '';
}
// `URL.host` отдаёт домен в punycode: «пример.рф» превращается в
// «xn--e1afmkfd.xn--p1ai», и владелец не узнаёт собственный сервер — а строку
// «Приёмник» читают ровно затем, чтобы убедиться, что обновления уходят туда,
// куда задумано. Разбирать punycode в браузере нечем, зато юникодное написание
// лежит там, где владелец его и ввёл: в самом адресе.
//
// Логин и пароль вырезаются всегда: в authority они стоят до «@», и в них
// бывает секрет. Поэтому же `https://пример.рф@evil.com/` даёт «evil.com» —
// юникод в логине настоящего домена не делает.
function typedHost(raw, host) {
  const authority = (String(raw).match(/^[A-Za-z][A-Za-z0-9+.-]*:\/\/([^/?#]*)/) || [])[1] || '';
  const typed = authority.slice(authority.lastIndexOf('@') + 1);
  // Невидимые знаки и переключатели направления письма на экран не идут: ими
  // домен маскируют под чужой, а польза от них нулевая.
  if (/[\s\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/.test(typed)) return host;
  return /[^\u0000-\u007f]/.test(typed) ? typed : host;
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
        if (last) {
          const why = explainError(last);
          if (why) note.append(element('div', why));
          // Исходные слова Telegram остаются на экране всегда: по ним ищут в
          // поиске и их цитируют в поддержку.
          note.append(element(why ? 'small' : 'div', last,
            why ? 'color:var(--hint)' : ''));
        }
        body.append(note);
      }
      try {
        const url = new URL(d.url);
        if (url.protocol === 'https:' || url.protocol === 'http:') {
          const shown = typedHost(d.url, url.host);
          body.append(element('div', 'Приёмник: ' + shown, 'overflow-wrap:anywhere'));
          // Показали не то, что в адресе на самом деле, — говорим и настоящее:
          // по нему ищут в DNS и его цитируют в поддержку.
          if (shown !== url.host) {
            body.append(element('small', url.host,
              'color:var(--hint);overflow-wrap:anywhere'));
          }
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
