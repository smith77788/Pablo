// Аналитика только выбранного бота. API передаёт доли в процентах,
// а avg_engagement в сегментах — среднее число сообщений, не процент.
'use strict';

let APB_BOT = 0, APB_REV = 0, APB_LOADING = false;
const APB_WAIT = '<div class="spin-wrap" role="status" aria-label="Загрузка"><div class="spin"></div></div>';
function apbNum(v) { return v == null ? '—' : Number(v).toLocaleString('ru'); }
function apbPct(v) { return v == null ? '—' : apbNum(v) + '%'; }

function openAudiencePerBot() {
  push('s-audience-bot');
  return loadAudiencePerBot();
}

async function loadAudiencePerBot() {
  if (APB_LOADING) return;
  APB_LOADING = true;
  ++APB_REV;
  txt('apbBody', APB_WAIT);
  try {
    const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
    const bots = listOf(d, 'bots').flatMap(b => {
      const id = Number(b.bot_id || b.id);
      return Number.isSafeInteger(id) && id > 0 ? [[id, b]] : [];
    });
    if (!bots.length) {
      APB_BOT = 0;
      txt('apbBody', empty('🤖', 'Ботов пока нет', 'Добавьте бота, чтобы увидеть его аудиторию.'));
      return;
    }
    APB_BOT = bots.some(([id]) => id === APB_BOT) ? APB_BOT : bots[0][0];
    const opts = bots.map(([id, b]) => `<option value="${id}">${esc(b.username ? '@' + b.username : b.first_name || b.title || 'Бот #' + id)}</option>`).join('');
    txt('apbBody', `<div class="field" style="margin:8px 16px"><label for="apbPicker">Выберите бота</label>
      <select id="apbPicker" class="inp" style="min-height:44px" onchange="apbLoadBot(this.value)">${opts}</select></div>
      <div id="apbMetrics" aria-live="polite"></div><div class="sec">Сегменты этого бота</div><div id="apbGroups" aria-live="polite"></div>`);
    document.getElementById('apbPicker').value = APB_BOT;
    return apbLoadBot(APB_BOT);
  } catch (e) {
    txt('apbBody', errHtml(errRu(e, 'Не удалось загрузить список ботов'), retryCall('loadAudiencePerBot')));
  } finally { APB_LOADING = false; }
}

async function apbLoadBot(id) {
  id = Number(id);
  APB_BOT = id;
  const rev = ++APB_REV;
  const retry = retryCall('apbLoadBot', APB_BOT);
  const section = async (target, kind, render, error) => {
    txt(target, APB_WAIT);
    try {
      const d = await api(kind + id);
      if (rev === APB_REV) txt(target, render(d));
    } catch (e) {
      if (rev === APB_REV) txt(target, errHtml(errRu(e, error), retry));
    }
  };
  await Promise.all([
    section('apbMetrics', '/api/miniapp/audience/analyze/', d => _apbNumbers(d), 'Не удалось загрузить показатели'),
    section('apbGroups', '/api/miniapp/audience/segment/', d => _apbSegments(d), 'Не удалось загрузить сегменты'),
  ]);
}

function _apbNumbers(d) {
  if (typeof d?.total_subscribers !== 'number') throw new Error();
  let h = UI.stats([
    { ico:'👥', label:'Подписчиков', value:apbNum(d.total_subscribers) },
    { ico:'⚡', label:'Активных за 7 дней', value:apbNum(d.active_users) },
    { ico:'📈', label:'Доля активных', value:d.total_subscribers ? apbPct(d.active_rate) : '—' },
    { ico:'⏱', label:'Сессия, мин', value:apbNum(d.avg_session_duration_min) },
  ]);
  const rows = [
    ['Удержание за 7 дней', d.total_subscribers ? apbPct(d.retention_7d) : '—'],
    ['Удержание за 30 дней', d.total_subscribers ? apbPct(d.retention_30d) : '—'],
  ];
  if (d.active_users && d.peak_hour != null) rows.push(
    ['Пик активности', String(d.peak_hour).padStart(2, '0') + ':00 · ' + (d.peak_day || '—')]);
  h += '<div class="card" style="margin:10px 16px;padding:12px;line-height:1.8">' +
    rows.map(([k,v]) => `${k}: <b>${esc(v)}</b>`).join('<br>') + '</div>';
  return h;
}

function _apbBotName() {
  const sel = document.getElementById('apbPicker');
  const opt = sel && sel.options[sel.selectedIndex];
  return (opt && opt.textContent) || ('Бот #' + APB_BOT);
}

function _apbSegments(d) {
  if (!Array.isArray(d?.segments)) throw new Error();
  const segments = d.segments;
  if (!segments.length) return '<div class="sec">Сегментов пока нет</div>';
  // Сегмент — это люди, а не число: строка открывает именно тех, кто в нём,
  // срезом ЭТОГО бота. Без этого экран заканчивался на «Спящие · 1 240», и
  // забрать их для рассылки было нечем.
  return '<div class="lst">' + segments.map(s => {
    const open = s.key
      ? ` class="li tap" role="button" tabindex="0" onclick="openAudSegmentForBot('${escJs(String(s.key))}', '${escJs(String(s.name || ''))}', ${Number(APB_BOT)}, '${escJs(_apbBotName())}')"`
      : ' class="li"';
    return `<div${open}>
    <div class="li-body">
      <div class="li-name">${esc(s.name || '')}</div>
      <div class="li-sub" style="white-space:normal;overflow-wrap:anywhere">${apbNum(s.user_count)} чел. · ${apbPct(s.percentage)}${s.avg_engagement ? ' · в среднем ' + apbNum(s.avg_engagement) + ' сообщ.' : ''}</div>
      ${s.description ? '<div class="li-sub" style="white-space:normal;overflow-wrap:anywhere">' + esc(s.description) + '</div>' : ''}
    </div>${s.key ? '<span class="chev">\u203a</span>' : ''}</div>`;
  }).join('') + '</div>';
}
