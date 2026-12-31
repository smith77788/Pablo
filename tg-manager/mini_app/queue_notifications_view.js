const NF_DOORS = new Set(['openOpDetail','openAccount','openBot','openChannel',
  'openContactDetail','openBroadcastSearch','openNotificationsFeed','openAccountSessions','openVaultConnect','openVaAdmin','openInbox']);
function notificationDoor(link) {
  if (!link || !NF_DOORS.has(link.fn) || typeof window[link.fn] !== 'function'
      || !['string','number'].includes(typeof link.arg)) return null;
  if (link.fn === 'openAccountSessions' && (typeof link.arg !== 'string' ||
      !/^[1-9][0-9]{0,18}$/.test(link.arg) || (link.arg.length === 19 && link.arg > '9223372036854775807'))) return null;
  if (link.fn === 'openVaultConnect' && link.arg !== 'vault_connect') return null;
  if (link.fn === 'openVaAdmin' && link.arg !== 'va') return null;
  if (link.fn === 'openInbox') return link.arg === 'inbox' ? () => window.openInbox(false) : null;
  return window[link.fn];
}

function compactQueueStyles() {
  if (document.getElementById('compactQueueStyles')) return;
  const link = document.createElement('link');
  Object.assign(link, {id:'compactQueueStyles', rel:'stylesheet', href:new URL('compact_queue_views.css', import.meta.url).href});
  document.head.append(link);
}

export function renderQueueCounters({all, done, running, pending, paused, failed, total, allLabel}, txt, num) {
  compactQueueStyles();
    const fmt = new Intl.NumberFormat('ru', {notation:'compact', maximumFractionDigits:0});
    const stat = ([label, value, color]) => `<div title="${label}: ${num(value)}" aria-label="${label}: ${num(value)}">
      <b style="color:${color}">${value >= 1000 ? fmt.format(value) : num(value)}</b><small>${label}</small></div>`;
    txt('opsKpi', [[(allLabel || (total?'Всего':'Показано')),all,'inherit'],['Готово',done,'var(--green)'],
      ['В работе',running,'var(--blue)'],['В очереди',pending,'inherit'],
      ...(paused ? [['Пауза',paused,'var(--orange)']] : []),['Ошибки',failed,'var(--red)']].map(stat).join(''));
}

// Строки с одним ключом `group` (сервер: services/mini_app_notifications.py
// ::describe) — одно событие для человека: операция от «принята» до итога,
// сводка или совет, который повторяется по расписанию. Показываем самую
// свежую строку группы, остальное — в истории под ней. Лента идёт от новых к
// старым, поэтому первая встреченная строка группы и есть её итог.
export function groupNotifications(rows) {
  const out = [], byKey = new Map();
  for (const it of rows) {
    const key = typeof it.group === 'string' && it.group ? it.group : '';
    const known = key && byKey.get(key);
    if (known) {
      known.items.push(it);
      if (it.unread) known.unread = true;
      continue;
    }
    const g = {head: it, items: [it], unread: !!it.unread};
    if (key) byKey.set(key, g);
    out.push(g);
  }
  return out;
}

const NF_DOOR_LABELS = {openInbox:'Открыть входящие',openAccountSessions:'Проверить сеансы',
  openVaultConnect:'Проверить Хранилище',openVaAdmin:'Открыть администратора',openOpDetail:'Открыть операцию',openBot:'Открыть бота'};
const NF_TONES = new Set(['ok','warn','bad','info','muted']);
const times = k => (k % 10 >= 2 && k % 10 <= 4 && (k % 100 < 12 || k % 100 > 14)) ? 'раза' : 'раз';

export function renderQueueNotifications({
  unread, kinds, pref, unreadOnly, rows, hasMore, expanded, txt, esc, empty, num, ago, dayLabel, read, setKind, toggleUnread, resetFilters, reload, loadMore, current = () => true,
}) {
  compactQueueStyles();
  const focus = document.activeElement?.id;
  const n = v => (typeof num === 'function' ? num(v) : String(v));
  // Чипы вместо выпадающего списка: категории видны сразу, и пустые не
  // показываются (сервер считает события по категориям). Выбранная видна
  // всегда, даже если события в ней закончились, — иначе отбор не снять.
  const shown = kinds.filter(k => k.key === pref || k.count === undefined || k.count > 0);
  txt('nfChips', `<div class="nf-chips" role="group" aria-label="Отбор уведомлений">
    <button class="nf-chip" id="nfUnread" aria-pressed="${!!unreadOnly}" aria-label="Только непрочитанные">Новые${unread ? '<small>'+n(unread)+'</small>' : ''}</button>
    <span class="nf-chip-sep" aria-hidden="true"></span>
    <button class="nf-chip" id="nfKind-all" data-nf-kind="" aria-pressed="${!pref}">Все</button>${shown.map(k =>
      `<button class="nf-chip" id="nfKind-${esc(k.key)}" data-nf-kind="${esc(k.key)}" aria-pressed="${pref===k.key}">${esc(k.label)}${k.unread ? '<small>'+n(k.unread)+'</small>' : ''}</button>`).join('')}
    </div><button class="nf-chip" id="nfRefresh" aria-label="Обновить уведомления">↻</button>`);
  document.getElementById('nfRefresh')?.addEventListener('click', reload);
  document.querySelectorAll('#nfChips [data-nf-kind]').forEach(el =>
    el.addEventListener('click', () => setKind(el.dataset.nfKind)));
  document.getElementById('nfUnread')?.addEventListener('click', toggleUnread);
  const act = document.getElementById('nfReadAll');
  if (act) act.style.display = unread ? '' : 'none';

  if (!rows.length) {
    // Пустое состояние отвечает на вопрос «почему пусто», а не советует
    // наугад: отбор и «только непрочитанные» — самые частые причины.
    txt('nfList', (pref || unreadOnly)
      ? empty('🔍', 'Ничего не найдено',
              unreadOnly ? 'Непрочитанных уведомлений нет' : 'В этом типе событий пока пусто') +
        '<button class="btn btn-s" id="nfReset">Сбросить отбор</button>'
      : empty('🔔', 'Уведомлений пока нет',
              'Здесь появятся события Infragram'));
    document.getElementById('nfReset')?.addEventListener('click', resetFilters);
    txt('nfMore', '');
    if (focus?.startsWith('nf')) document.getElementById(focus)?.focus({preventScroll:true});
    return;
  }
  const groups = groupNotifications(rows.filter(it => /^[1-9][0-9]{0,18}$/.test(String(it.id))));
  const when = it => it.live ? 'сейчас' : (it.created_at ? String(ago(it.created_at) || '').replace(/ назад$/, '').replace('только что', 'сейчас') : '');
  const status = it => it.status && NF_TONES.has(it.status.tone) && it.status.label
    ? `<span class="nf-st nf-${it.status.tone}">${esc(it.status.label)}</span> · ` : '';
  // Лента — это история, а историю читают по дням: без разделителей тридцать
  // строк «2 часа назад / вчера / 12 ноября» сливаются в одну стену.
  let dayBefore = '';
  txt('nfList', groups.map(g => {
    const it = g.head, id = String(it.id), day = dayLabel(it.created_at);
    const sep = !it.live && day && day !== dayBefore ? `<div class="nav-cat">${esc(day)}</div>` : '';
    if (!it.live && day) dayBefore = day;
    const rest = g.items.slice(1);
    const meta = status(it) + esc(it.kind || '') + (it.ref ? ' · ' + esc(it.ref) : '')
      + (rest.length && !it.ref ? ' · ещё ' + n(rest.length) + ' ' + times(rest.length) : '');
    const hist = rest.length ? `<ul class="nf-hist">${rest.slice(0, 5).map(x =>
      `<li>${esc(x.status?.label || x.headline || x.title || '')} · ${esc(when(x))}</li>`).join('')}${
      rest.length > 5 ? `<li>и ещё ${n(rest.length - 5)}</li>` : ''}</ul>` : '';
    const door = notificationDoor(it.link);
    const kindClass = /^notify_[a-z]+$/.test(it.kind_key || '') ? ' nf-k-' + it.kind_key : '';
    return sep + `<details id="nf-${id}" class="nf-row${g.unread || it.live ? ' nf-new' : ''}"${expanded.has('nf-'+id)?' open':''}>
      <summary id="nf-summary-${id}"><span class="nf-ico${kindClass}" aria-hidden="true">${esc(it.icon || '🔔')}</span>
        <span class="nf-main">
          <span class="nf-title">${g.unread ? '<span class="nf-sr">Новое. </span>' : ''}${esc(it.headline || it.title || '')}</span>
          <span class="nf-meta">${meta}</span>
        </span>
        <span class="nf-side"><span>${esc(when(it))}</span>${g.unread || it.live ? '<span class="nf-dot" aria-hidden="true"></span>' : ''}</span>
      </summary><div class="nf-extra">${esc(it.body || '')}${hist}${door ? '<div><button class="btn btn-s" data-nf-open>'+(
        NF_DOOR_LABELS[it.link.fn] || 'Открыть')+' →</button></div>' : ''}</div></details>`;
  }).join(''));
  const byId = new Map(groups.map(g => [String(g.head.id), g]));
  const unreadIds = id => (byId.get(id)?.items || []).filter(x => x.unread).map(x => String(x.id));
  document.querySelectorAll('#nfList details').forEach(el => {
    const id = el.id.slice(3);
    el.querySelector('summary').addEventListener('click', () => {
      const ids = unreadIds(id);
      if (el.isConnected && current() && !el.open && ids.length) read(ids.length === 1 ? ids[0] : ids);
    });
    el.querySelector('[data-nf-open]')?.addEventListener('click', () => {
      if (!el.isConnected || !current()) return;
      const link = byId.get(id)?.head.link;
      const door = notificationDoor(link);
      if (door) {
        const ids = unreadIds(id);
        if (ids.length) read(ids.length === 1 ? ids[0] : ids);
        door(link.arg);
      }
    });
  });
  txt('nfMore', hasMore
    ? `<button class="btn btn-s" id="nfMoreButton" style="width:100%">Загрузить ещё</button>`
    : '');
  document.getElementById('nfMoreButton')?.addEventListener('click', loadMore);
  if (focus?.startsWith('nf')) document.getElementById(focus)?.focus({preventScroll:true});
}

// Сводная строка прогрева в списке операций (S1). Ход прогрева в чатах —
// отдельная операция очереди, при активной сессии их сотни в сутки, поэтому
// список операций их не отдаёт. Здесь — строка на сессию за сутки
// (GET /api/miniapp/operations/warmup_sessions): ходов, удачных, ошибок и
// последняя причина. Тап открывает ходы по типу. Только чтение. Состояние
// списка (OPS_*) — общие переменные главного скрипта.
const wnf = new Intl.NumberFormat('ru');

function wEl(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function warmupHost() {
  let box = document.getElementById('opsWarmup');
  const list = document.getElementById('opsList');
  if (!box && list) {
    box = wEl('div', null, 'lst');
    box.id = 'opsWarmup';
    list.before(box);
  }
  return box;
}

function warmupRow(s, open) {
  const item = wEl('div', null, 'li');
  item.style.cssText = 'display:block;cursor:pointer;padding:11px 14px';
  item.dataset.warmupSession = String(s.session_id);
  const parts = ['ходов ' + wnf.format(s.turns || 0), 'удачных ' + wnf.format(s.ok || 0)];
  if (s.errors) parts.push('ошибок ' + wnf.format(s.errors));
  if (s.active) parts.push('идёт сейчас');
  item.append(wEl('div', s.label || 'Прогрев в чате', 'li-name'), wEl('div', parts.join(' · '), 'li-sub'));
  if (s.last_reason) {
    const why = wEl('div', s.last_reason, 'li-sub');
    why.style.color = 'var(--hint)';
    item.append(why);
  }
  item.addEventListener('click', open);
  return item;
}

export async function renderWarmupSummary(revision) {
  const box = warmupHost();
  if (!box) return;
  // С фильтром или в журнале проекта ходы либо уже в списке, либо не нужны.
  if (OPS_TYPE || OPS_FILTER || OPS_SEARCH || OPS_ERRORS_ONLY || OPS_PROJECT_ID) {
    box.replaceChildren();
    return;
  }
  let d;
  try {
    d = await api('/api/miniapp/operations/warmup_sessions?days=1&limit=5');
  } catch (_) {
    return;
  }
  if (revision !== OPS_LOAD_REVISION) return;
  const open = () => {
    const sel = document.getElementById('opsType');
    if (sel) sel.value = 'chat_warmup';
    window.onOpsType('chat_warmup');
  };
  const sessions = (d && d.sessions) || [];
  const nodes = sessions.map(s => warmupRow(s, open));
  if (nodes.length) nodes.unshift(wEl('p', 'Прогрев в чатах за сутки', 'sub'));
  // Сводка нарочно короткая — пять строк над списком. Но молчать про остальные
  // нельзя: при десятке активных сессий экран показывал пять и выглядел как
  // «вот все». Остаток назван, и тап по нему открывает ходы прогрева целиком.
  const total = Number((d && d.total) || sessions.length);
  if (total > sessions.length) {
    const rest = wEl('div', 'Ещё сессий: ' + wnf.format(total - sessions.length)
                            + ' — открыть все ходы прогрева', 'li-sub');
    rest.style.cssText = 'padding:9px 14px;cursor:pointer;color:var(--link,#3b82f6)';
    rest.setAttribute('role', 'button');
    rest.tabIndex = 0;
    rest.addEventListener('click', open);
    nodes.push(rest);
  }
  box.replaceChildren(...nodes);
}
