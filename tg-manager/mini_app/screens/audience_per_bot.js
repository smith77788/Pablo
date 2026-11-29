// ── «Аудитория по ботам»: разбор одного бота, а не всего хозяйства ─────────
// РАЗРЫВ. Экран «Аналитика аудитории» показывает сегменты и активность по
// ВСЕМ ботам владельца сразу. Две ручки, считающие то же самое по ОДНОМУ
// боту — /api/miniapp/audience/analyze/{bot_id} и /audience/segment/{bot_id}
// — не звал никто: там удержание за 7 и 30 дней, часы и дни пика, средняя
// длина сессии и состав сегментов именно этого бота. Владелец с пятью
// ботами видел средние по больнице и не мог ответить, какой из них держит
// людей, а какой их теряет.
//
// Экран: выбор бота → его цифры → его сегменты. Один бот за раз: сравнение
// средних по разным ботам в одной таблице врало бы ровно тем же, чем
// врала общая сводка.
'use strict';

let APB_BOTS = [], APB_BOT = null, APB_DATA = null, APB_SEGMENTS = [],
    APB_LOADING = false;

const APB_WEEKDAY_RU = ['воскресенье', 'понедельник', 'вторник', 'среда',
                        'четверг', 'пятница', 'суббота'];

// Сервер отдаёт день пика либо числом (0–6), либо уже строкой: приводим к
// одному виду здесь, иначе на экране однажды окажется «3».
function apbDayRu(v) {
  if (v === null || v === undefined || v === '') return '';
  const n = Number(v);
  if (Number.isInteger(n) && n >= 0 && n <= 6) return APB_WEEKDAY_RU[n];
  return String(v);
}

function apbHourRu(v) {
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0 || n > 23) return '';
  return String(n).padStart(2, '0') + ':00';
}

function apbPct(v) {
  const n = Number(v || 0);
  // Доля приходит и как 0.42, и как 42 — различаем по величине: больше
  // единицы это уже проценты.
  const pct = n > 1 ? n : n * 100;
  return (Math.round(pct * 10) / 10).toFixed(1).replace('.', ',') + '%';
}

async function openAudiencePerBot() {
  push('s-audience-bot');
  txt('apbBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadAudiencePerBot();
}

async function loadAudiencePerBot() {
  if (APB_LOADING) return;
  APB_LOADING = true;
  try {
    const d = await api('/api/miniapp/bots');
    APB_BOTS = listOf(d, 'bots');
    if (!APB_BOT && APB_BOTS.length) APB_BOT = Number(APB_BOTS[0].bot_id || APB_BOTS[0].id);
    _apbRender();
    if (APB_BOT) await apbLoadBot(APB_BOT);
  } catch (e) {
    txt('apbBody', errHtml(errRu(e, 'Не удалось загрузить список ботов'),
                           retryCall('loadAudiencePerBot')));
  } finally { APB_LOADING = false; }
}

async function apbLoadBot(botId) {
  APB_BOT = Number(botId);
  APB_DATA = null; APB_SEGMENTS = [];
  _apbRender('<div class="spin-wrap"><div class="spin"></div></div>');
  // Разбор и сегменты — независимые ручки: если данных для разбора нет
  // (бот новый), сегменты всё равно показываем, и наоборот. Пустой экран
  // вместо половины ответа — это потеря того, что уже посчитано.
  const [an, seg] = await Promise.allSettled([
    api('/api/miniapp/audience/analyze/' + APB_BOT),
    api('/api/miniapp/audience/segment/' + APB_BOT),
  ]);
  APB_DATA = an.status === 'fulfilled' ? an.value : null;
  APB_SEGMENTS = seg.status === 'fulfilled' ? listOf(seg.value, 'segments') : [];
  const err = an.status === 'rejected' ? errRu(an.reason, '') : '';
  _apbRender(null, err);
}

function _apbBotName(b) {
  return String(b.username ? '@' + b.username : (b.first_name || b.title || ('Бот #' + (b.bot_id || b.id))));
}

function _apbRender(busy, err) {
  const chips = APB_BOTS.map(b => {
    const id = Number(b.bot_id || b.id);
    return `<span class="chip${APB_BOT === id ? ' on' : ''}" role="button" tabindex="0" ` +
      `onclick="apbLoadBot(${id})">${esc(_apbBotName(b))}</span>`;
  }).join('');
  if (!APB_BOTS.length) {
    txt('apbBody', empty('🤖', 'Ботов пока нет',
      'Добавьте бота — и здесь появится разбор его аудитории: удержание, часы пика, состав сегментов.'));
    return;
  }
  let body = busy || '';
  if (!busy) {
    body = _apbNumbers(err) + _apbSegments();
  }
  txt('apbBody', `<div class="lf-chips" role="group" aria-label="Выбор бота">${chips}</div>` + body);
}

function _apbNumbers(err) {
  const d = APB_DATA;
  if (!d) {
    return empty('📊', 'Разбора пока нет',
      err ? ('Сервер ответил: ' + err)
          : 'Данных для разбора ещё недостаточно: цифры появятся, когда у бота наберётся история посещений.');
  }
  let h = UI.stats([
    { ico: '👥', label: 'Подписчиков', value: d.total_subscribers || 0 },
    { ico: '⚡', label: 'Активных', value: d.active_users || 0 },
    { ico: '📈', label: 'Доля активных', value: apbPct(d.active_rate) },
    { ico: '⏱', label: 'Сессия, мин', value: Math.round(Number(d.avg_session_duration_min || 0)) },
  ]);
  const rows = [
    ['Удержание за 7 дней', apbPct(d.retention_7d)],
    ['Удержание за 30 дней', apbPct(d.retention_30d)],
    ['Час пика', apbHourRu(d.peak_hour)],
    ['День пика', apbDayRu(d.peak_day)],
  ].filter(r => r[1]);
  if (rows.length) {
    h += '<div class="card" style="margin:10px 16px;padding:12px;font-size:13px;line-height:1.8">' +
      rows.map(([k, v]) => `${esc(k)}: <b>${esc(v)}</b>`).join('<br>') + '</div>';
    h += `<div style="font-size:12px;color:var(--hint);margin:0 16px 8px">Удержание — доля тех, кто вернулся к боту за этот срок. Час и день пика — когда людей больше всего: по ним и стоит ставить рассылку.</div>`;
  }
  return h;
}

function _apbSegments() {
  if (!APB_SEGMENTS.length) return '';
  return '<div class="sec">Сегменты этого бота</div><div class="lst">' +
    APB_SEGMENTS.map(s => `<div class="li" style="display:block;padding:11px 14px">
      <div style="display:flex;align-items:center;gap:10px">
        <div class="ava">👥</div>
        <div class="li-body">
          <div class="li-name">${esc(String(s.name || ''))}</div>
          <div class="li-sub">${esc([num(s.user_count || 0) + ' чел.', apbPct(s.percentage),
            s.avg_engagement ? 'вовлечённость ' + apbPct(s.avg_engagement) : ''].filter(Boolean).join(' · '))}</div>
        </div>
      </div>
      ${s.description ? `<div style="font-size:12px;color:var(--hint);margin-top:6px">${esc(String(s.description))}</div>` : ''}
    </div>`).join('') + '</div>';
}
