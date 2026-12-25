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
  Object.assign(link, {id:'compactQueueStyles', rel:'stylesheet', href:'/miniapp/compact_queue_views.css'});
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

export function renderQueueNotifications({
  unread, kinds, pref, unreadOnly, rows, hasMore, expanded, txt, esc, empty, num, ago, dayLabel, read, setKind, toggleUnread, resetFilters, reload, loadMore, current = () => true,
}) {
  compactQueueStyles();
  const focus = document.activeElement?.id;
  txt('nfChips', `<select class="inp" id="nfCategory" aria-label="Категория уведомлений">
    <option value="">Все категории</option>${kinds.map(k =>
      `<option value="${esc(k.key)}"${pref===k.key?' selected':''}>${esc(k.label)}</option>`).join('')}</select>
    <button class="btn btn-s" id="nfUnread" aria-label="Только непрочитанные" aria-pressed="${unreadOnly}">Новые${unread ? ' · '+num(unread) : ''}</button><button class="btn btn-s" id="nfRefresh" aria-label="Обновить уведомления">↻</button>`);
  document.getElementById('nfRefresh')?.addEventListener('click', reload);
  document.getElementById('nfCategory')?.addEventListener('change', e => setKind(e.currentTarget.value));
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
  // Лента — это история, а историю читают по дням: без разделителей тридцать
  // строк «2 часа назад / вчера / 12 ноября» сливаются в одну стену.
  let dayBefore = '';
  txt('nfList', rows.map(it => {
    const id = it.id, day = dayLabel(it.created_at);
    if (!/^[1-9][0-9]{0,18}$/.test(id)) return '';
    const when = it.live ? 'идёт сейчас' : (it.created_at ? ago(it.created_at) : '');
    const sep = !it.live && day && day !== dayBefore ? `<div class="nav-cat">${esc(day)}</div>` : '';
    if (!it.live && day) dayBefore = day;
    return sep + `<details id="nf-${id}"${expanded.has('nf-'+id)?' open':''}>
      <summary id="nf-summary-${id}"><span aria-hidden="true">${esc(it.icon)}</span>
        <span class="li-body">
          <span class="li-name">${it.live || it.unread ? '<span style="color:var(--accent)">● </span>' : ''}${esc(it.title)}</span>
          <span class="li-sub">${it.unread ? 'Новое · ' : ''}${esc(it.kind)} · ${esc(when)}</span>
        </span><span aria-hidden="true">⌄</span>
      </summary><div class="nf-extra">${esc(it.body || '')}${notificationDoor(it.link) ? '<div><button class="btn btn-s" data-nf-open>'+(
        {openInbox:'Открыть входящие',openAccountSessions:'Проверить сеансы',openVaultConnect:'Проверить Хранилище',openVaAdmin:'Открыть администратора',openOpDetail:'Открыть операцию',openBot:'Открыть бота'}[it.link.fn] || 'Открыть')+' →</button></div>' : ''}</div></details>`;
  }).join(''));
  document.querySelectorAll('#nfList details').forEach(el => {
    const id = el.id.slice(3);
    el.querySelector('summary').addEventListener('click', () => {
      if (el.isConnected && current() && !el.open) read(id);
    });
    el.querySelector('[data-nf-open]')?.addEventListener('click', () => {
      if (!el.isConnected || !current()) return;
      const link = rows.find(x => x.id === id)?.link;
      const door = notificationDoor(link);
      if (door) { read(id); door(link.arg); }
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
