// ── Инвайтинг (screens/invite.js) ───────────────────────────────────────────
// Вынесено из index.html: монолит был 1.4 МБ одним файлом, и каждая правка в нём
// рискованнее правки в модуле. Инвайт — самая баноопасная операция продукта,
// поэтому вынесен первым.
//
// Границу кластера задают не имена, а данные: сюда входят все функции экрана
// плюс те, что читают его состояние INV_* (uploadInviteFile,
// selectInviteParseRun, startInviteFromParse). Иначе переменная осталась бы в
// одном файле, а её пользователи — в другом.
//
// Файл подключается ПОСЛЕ главного блока, поэтому свободно пользуется его
// глобалями (api, esc, push, txt, toast, num…). Обратные ссылки из главного
// блока идут либо из обработчиков onclick, либо через ленивую проверку
// `typeof openMassInvite === 'function'` — то есть в момент клика, когда файл
// уже загружен.
'use strict';

let INV_AUDIENCE = null;   // null = ещё не знаем / не применимо
let INV_FILE_PHONES = null;// предразобранный список из файла (phones)
let INV_FILE_REFS = null;  // предразобранный список из файла (user_refs)
let INV_IMPORT_OK = 0;     // распознанных целей в текущем списке (для подтверждения)
let INV_PARSE_RUN = null;   // предвыбранный parse_run_id при заходе «из парсера»
// Сколько активных аккаунтов у владельца ВСЕГО, по счёту сервера. Подтверждение
// раньше считало флот по чекбоксам на экране, а их не больше страницы: при
// флоте в 340 человек читал «Аккаунтов-инвайтеров: 200 — весь подходящий флот».
// Пишется только при пустом поиске: под поисковым срезом это не флот.
let INV_ACC_TOTAL = 0;

// Пресеты безопасности инвайта — заполняют темп+батч+лимит на аккаунт разом
// (инвайт — самая баноопасная операция; консервативные значения по умолчанию).
const INVITE_PRESETS = [
  {k:'safe',   t:'🛡️ Безопасный', pace:'slow',   batch:3,  perAcc:15},
  {k:'normal', t:'⚖️ Обычный',    pace:'normal', batch:5,  perAcc:30},
  {k:'fast',   t:'🚀 Быстрый',    pace:'fast',   batch:10, perAcc:50},
];

function buildInvitePresets() {
  const row = document.getElementById('invitePresetRow');
  if (!row || row.dataset.built) return;
  row.innerHTML = INVITE_PRESETS.map(p =>
    `<span class="preset-chip" onclick="invitePreset('${p.k}')">${esc(p.t)}</span>`).join('');
  row.dataset.built = '1';
}

function startInviteFromParse(runId) {
  const r = (PARSER_RUNS||[]).find(x=>x.id===runId) || {};
  openMassInvite();               // сброс (в т.ч. INV_PARSE_RUN=null)
  INV_PARSE_RUN = runId;
  const s = document.getElementById('massInviteSrc');
  if (s) { s.value = 'parsed'; massInviteSrcToggle(); }
  toast('➕ Инвайт аудитории: '+(r.source||'парсер')+' · '+num(r.total_saved||0)+' — укажите группу');
}

async function loadInviteRetention() {
  try {
    const d = await api('/api/miniapp/invite/retention');
    const el = document.getElementById('invRetention');
    if (!el) return;
    if (d.retention_pct == null) {
      el.innerHTML = '<div style="font-size:var(--fs-md);color:var(--hint)">Нет вступлений за период — ретеншен появится после инвайтов.</div>';
      return;
    }
    const col = d.health==='green'?'var(--green)':d.health==='amber'?'var(--accent)':'var(--red)';
    el.innerHTML = `<div style="display:flex;gap:8px;flex-wrap:wrap">
      <div class="kpi-chip"><div class="kpi-chip-val" style="color:${col}">${d.retention_pct}%</div><div class="kpi-chip-lbl">остались</div></div>
      <div class="kpi-chip"><div class="kpi-chip-val">${num(d.joined)}</div><div class="kpi-chip-lbl">вступили</div></div>
      <div class="kpi-chip"><div class="kpi-chip-val" style="color:var(--red)">${num(d.left)}</div><div class="kpi-chip-lbl">ушли</div></div>
    </div><div style="font-size:var(--fs-xs);color:var(--hint);padding:4px 2px">Отток считается по чатам под модерацией бота.</div>`;
  } catch(e) {
    // Пустой блок читался как «ретеншена нет», хотя цифры просто не доехали.
    const el = document.getElementById('invRetention');
    // errRu, а не e.message: у сетевого сбоя тело исключения английское.
    if (el) el.innerHTML = errHtml(errRu(e, 'Отток не загрузился'),
                                   'loadInviteRetention()');
  }
}

async function loadInviteAnalytics() {
  try {
    const d = await api('/api/miniapp/invite/analytics');
    if (!d.has_data) {
      txt('invAnalytics', '<div style="font-size:var(--fs-md);color:var(--hint);padding:4px 2px">Пока нет истории инвайтов — статистика появится после первого запуска.</div>');
      return;
    }
    const t = d.today || {};
    // Конверсия null при нуле попыток: честнее показать «—», чем 0%.
    const conv = (t.conversion_pct === null || t.conversion_pct === undefined) ? '—' : t.conversion_pct + '%';
    const floodCls = (t.floods || 0) > 0 ? 'var(--red)' : 'var(--green)';
    // Стабильные 7 столбцов: недостающие дни дополняем пустыми слева, иначе
    // 1–2 дня с данными растягивались во всю ширину («кривой» график из 2 полос).
    const wk = (d.week || []).slice(-7);
    while (wk.length < 7) wk.unshift({ day: '', ok: 0, floods: 0, empty: true });
    const maxOk = Math.max(1, ...wk.map(w => +w.ok || 0));
    const hasWeek = wk.some(w => (+w.ok || 0) > 0 || (+w.floods || 0) > 0);
    const bars = wk.map(w => {
      const h = w.empty ? 0 : Math.max(3, Math.round((+w.ok || 0) / maxOk * 34));
      const c = (+w.floods || 0) > 0 ? 'var(--red)' : 'var(--accent)';
      const tip = w.empty ? '' : `${esc(w.day)}: ${w.ok} инвайтов, флудов ${w.floods}`;
      return `<div style="flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center" title="${tip}">
        <div style="width:60%;max-width:14px;height:${h}px;background:${c};border-radius:2px 2px 0 0"></div></div>`;
    }).join('');
    txt('invAnalytics', `
      <div style="display:flex;gap:8px;margin-bottom:8px">
        <div class="kpi-card"><div class="kpi-val" style="color:var(--green)">${num(t.ok||0)}</div><div class="kpi-lbl">Успешно</div></div>
        <div class="kpi-card"><div class="kpi-val" style="color:${floodCls}">${num(t.floods||0)}</div><div class="kpi-lbl">Флудов</div></div>
        <div class="kpi-card"><div class="kpi-val">${conv}</div><div class="kpi-lbl">Конверсия</div></div>
      </div>
      ${hasWeek ? `<div style="display:flex;gap:4px;align-items:flex-end;height:38px;margin-bottom:6px">${bars}</div>
      <div style="font-size:var(--fs-xs);color:var(--hint);margin-bottom:8px">7 дней · красный столбец = были флуды</div>` : ''}
      ${d.best ? `<div style="font-size:var(--fs-sm);color:var(--hint)">🏅 Лучший: ${esc(d.best.label)} — ${d.best.ok} инвайтов, флудов ${d.best.floods}</div>` : ''}
      ${d.worst && (+d.worst.floods > 0) ? `<div style="font-size:var(--fs-sm);color:var(--red);margin-top:2px">⚠️ Проблемный: ${esc(d.worst.label)} — флудов ${d.worst.floods}</div>` : ''}
    `);
  } catch(e) {
    txt('invAnalytics', `<div style="font-size:var(--fs-md);color:var(--hint);padding:4px 2px">Статистика недоступна · <span onclick="loadInviteAnalytics()" style="color:var(--accent);cursor:pointer">повторить</span></div>`);
  }
}

async function loadInviteAdvice() {
  try {
    const d = await api('/api/miniapp/invite/advice');
    const adv = d.advice || [];
    if (!adv.length) {
      // Пустой разбор — тоже ответ, но он должен отличаться от «нет данных».
      txt('invAdvice', `<div style="font-size:var(--fs-md);color:var(--hint);padding:4px 2px">${
        d.has_data
          ? '✅ Поводов вмешаться нет — проверено: ' + (d.checked || []).join(', ') + '.'
          : 'Разбор появится после первого инвайта — пока не на чем считать.'
      }</div>`);
      return;
    }
    txt('invAdvice', adv.map(a => {
      const [col, bg, ico] = ADV_STYLE[a.severity] || ADV_STYLE.info;
      const accs = (a.accounts || []).map(x =>
        `<span onclick="openInviteAccount(${x.id})" style="color:var(--accent);cursor:pointer">${esc(x.label)}</span>`
      ).join(', ');
      return `<div style="background:${bg};border-left:3px solid ${col};border-radius:8px;padding:8px 10px;margin-bottom:6px">
        <div style="font-size:var(--fs-md);font-weight:600;color:${col}">${ico} ${esc(a.title)}</div>
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:3px;line-height:1.45">${esc(a.detail)}</div>
        ${accs ? `<div style="font-size:var(--fs-sm);margin-top:5px">${accs}</div>` : ''}
      </div>`;
    }).join(''));
  } catch (e) {
    txt('invAdvice', `<div style="font-size:var(--fs-md);color:var(--hint);padding:4px 2px">Разбор недоступен · <span onclick="loadInviteAdvice()" style="color:var(--accent);cursor:pointer">повторить</span></div>`);
  }
}

async function openInviteAccount(accId) {
  push('s-invacc');
  await loadInviteAccount(accId);
}
// Карточка была разбором без выхода: шесть чисел, объяснение лимита и ни одной
// двери — ни к самому аккаунту (прогрев, прокси, статус), ни даже к обновлению
// после сбоя. Повтор зовёт ЗАГРУЗКУ, а не открывашку: та сбрасывает состояние
// экрана, а повтору нужны только данные.
async function loadInviteAccount(accId) {
  txt('invAccBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/invite/account/' + accId);
    const w = d.week || {};
    const kpi = (v, l, c) => `<div class="kpi-card"><div class="kpi-val"${c?` style="color:${c}"`:''}>${v}</div><div class="kpi-lbl">${l}</div></div>`;
    const age = d.age_days == null ? '—' : num(d.age_days) + ' дн.';
    const lim = d.recommended_limit == null ? '—' : num(d.recommended_limit);
    const rem = d.remaining_today == null ? '—' : num(d.remaining_today);
    const pause = d.recommended_pause_s == null ? '—' : d.recommended_pause_s + ' с';
    const notes = ((d.limit_factors || {}).notes) || [];
    txt('invAccBody', `
      <div style="font-size:16px;font-weight:600;margin-bottom:8px">${esc(d.label || ('#'+accId))}</div>
      <div style="display:flex;gap:8px;margin-bottom:10px">
        ${kpi(lim, 'Лимит/сутки')}
        ${kpi(rem, 'Осталось', (d.remaining_today === 0 ? 'var(--orange)' : ''))}
        ${kpi(pause, 'Пауза')}
      </div>
      <div style="display:flex;gap:8px;margin-bottom:10px">
        ${kpi(num(w.ok || 0), 'Успешно / 7дн', 'var(--green)')}
        ${kpi(num(w.floods || 0), 'Флудов / 7дн', (w.floods ? 'var(--red)' : ''))}
        ${kpi(age, 'Возраст')}
      </div>
      ${d.limit_basis ? `<div style="background:var(--bg-select);border-radius:8px;padding:9px 10px;margin-bottom:8px">
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:3px">Почему такой лимит</div>
        <div style="font-size:var(--fs-md);line-height:1.45">${esc(d.limit_basis)}</div>
      </div>` : ''}
      ${notes.length ? `<div style="background:var(--bg-select);border-radius:8px;padding:9px 10px;margin-bottom:8px">
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">Что учтено в аккаунте</div>
        ${notes.map(n=>`<div style="font-size:var(--fs-md);line-height:1.5">• ${esc(n)}</div>`).join('')}
      </div>` : ''}
      <div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.5;padding:2px">
        Лимит и пауза считаются движком по фактам этого аккаунта и не задаются
        вручную: ручное число одно на всю операцию и не знает, что один аккаунт
        год работает чисто, а другой словил флуд вчера.
      </div>
      <div style="display:flex;gap:8px;margin:12px 0 4px">
        <button class="btn btn-p" style="flex:1" onclick="openAccount(${Number(accId)})">👤 Карточка аккаунта</button>
        <button class="btn btn-s" style="flex:1" onclick="loadInviteAccount(${Number(accId)})">↺ Обновить</button>
      </div>
    `);
  } catch (e) {
    txt('invAccBody', errHtml(errRu(e, 'Не удалось загрузить карточку'),
                              `loadInviteAccount(${Number(accId)})`));
  }
}

// Аккаунты-инвайтеры: отбор активных делает СЕРВЕР (?filter=active), а список
// берётся максимальной страницей. Раньше экран звал /accounts без параметров,
// получал первую сотню и фильтровал её клиентом по `a.is_active`. При флоте в
// несколько сотен это врало дважды: нужного инвайтера в списке не было вовсе, а
// «весь подходящий флот» в подтверждении считался по показанной сотне. Клиентский
// `is_active` к тому же пропускал забаненных и спамблокнутых — у них флаг остаётся
// true, и пользователь отмечал аккаунты, обречённые упасть в воркере.
async function _invLoadAccs(q) {
  const wrap = document.getElementById('massInviteAccsWrap');
  if (!wrap) return;
  wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Загрузка аккаунтов…</div>';
  let r;
  try {
    r = await accPickerLoad('active', q);
  } catch(e) {
    wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px">Не удалось загрузить аккаунты</div>';
    // errRu, а не e.message: тело исключения бывает английским («Failed to
    // fetch»), и тогда владелец читал бы на экране слова браузера.
    accPickerSetNote('massInviteAccsWrap', '⚠️ ' + errRu(e, 'Аккаунты не загрузились'));
    return;
  }
  const accs = r.accs;
  if (!q) INV_ACC_TOTAL = r.total;
  accPickerSetNote('massInviteAccsWrap', accPickerNote(r));
  if (accs.length) {
    // Проактивный риск-пульс: помечаем аккаунты, которые исполнитель пропустит
    // для защиты от бана (карантин/под риском) — чтобы пользователь видел ДО запуска.
    const riskBadge = a => a.health_status==='quarantine'
        ? ' <span title="На паузе (риск-пульс) — будет пропущен для защиты" style="color:var(--red)">🛑</span>'
        : a.health_status==='at_risk'
        ? ' <span title="Под риском — будет пропущен для защиты" style="color:var(--orange)">⚠️</span>' : '';
    // «ⓘ» открывает карточку: почему движок даёт этому аккаунту такой лимит и
    // такую паузу. Кнопка вынесена из <label>, иначе тап по ней переключал бы
    // чекбокс вместо перехода.
    wrap.innerHTML = accs.map(a=>`<div style="display:flex;align-items:center;gap:6px;padding:3px 4px;font-size:var(--fs-md)">
      <label class="chk-row" style="display:flex;align-items:center;gap:6px;cursor:pointer;flex:1;min-width:0">
        <input type="checkbox" value="${a.id}" style="accent-color:var(--accent)">
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.first_name||a.phone)} <span style="color:var(--hint)">${a.username?'@'+esc(a.username):''}</span>${riskBadge(a)}</span>
      </label>
      <span class="icon-tap" onclick="openInviteAccount(${a.id})" title="Лимит, пауза и риск этого аккаунта" role="button" tabindex="0" aria-label="Лимит, пауза и риск этого аккаунта" style="color:var(--accent)">ⓘ</span>
    </div>`).join('');
    const flagged = accs.filter(a=>a.health_status==='quarantine'||a.health_status==='at_risk').length;
    if (flagged) {
      wrap.insertAdjacentHTML('afterbegin', `<div style="font-size:var(--fs-sm);color:var(--hint);padding:2px 4px 6px;border-bottom:1px solid var(--sep);margin-bottom:4px">🛡 ${flagged} ${plural(flagged, 'аккаунт', 'аккаунта', 'аккаунтов')} под риск-пульсом — их пропустят для защиты от бана</div>`);
    }
  } else {
    wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px">'
      + (q ? 'По запросу активных аккаунтов не найдено' : 'Нет активных аккаунтов') + '</div>';
  }
}

async function openMassInvite() {
  push('s-massinvite');
  INV_PARSE_RUN = null;
  loadGovernorBar();
  loadInviteAnalytics();
  loadInviteRetention();
  loadInviteAdvice();
  buildInvitePresets();
  INV_PRELAUNCH = null;
  loadInvitePrelaunch();
  txt('massInviteHistory','<div class="spin-wrap"><div class="spin"></div></div>');
  ['massInviteImport','massInviteBatch','massInviteMax','massInvitePerAcc','massInviteWelcome'].forEach(id=>{const e=document.getElementById(id); if(e) e.value='';});
  ['massInviteRights','massInviteListPreview','massInviteReadiness'].forEach(id=>{const e=document.getElementById(id); if(e) e.innerHTML='';});
  INV_IMPORT_OK = 0;
  INV_FILE_REFS = null; INV_FILE_PHONES = null;
  _invApplyPrefs();
  massInviteSrcToggle();
  massInviteMethodToggle();
  INV_RESERVE_ORDER = [];
  ['invSetupAbout','invSetupPost','invPerChannelLimit'].forEach(id=>{const e=document.getElementById(id); if(e) e.value='';});
  const _ovEl = document.getElementById('invOverflow');
  if (_ovEl) { _ovEl.checked = false; invOverflowToggle(); }
  // Заглушка «Загрузка…» лежит ВНУТРИ massInviteAccsWrap, и ниже по функции
  // wrap.innerHTML затирает её насовсем. Поэтому при втором открытии экрана
  // getElementById возвращал null, присваивание падало — а падало оно ДО
  // await, то есть аккаунты-инвайтеры и история дальше не грузились вообще.
  // Пересоздаём заглушку целиком: состояние одинаково на каждом открытии.
  const accsWrapEl = document.getElementById('massInviteAccsWrap');
  if (accsWrapEl) accsWrapEl.innerHTML =
    '<div style="font-size:var(--fs-sm);color:var(--hint)" id="massInviteAccsLoad">Загрузка аккаунтов…</div>';
  accPickerScoped('massInviteAccsWrap', _invLoadAccs);
  // Аккаунты и история по-прежнему грузятся параллельно: загрузку аккаунтов
  // запускаем, но не ждём — свои ошибки она разбирает сама.
  _invLoadAccs('');
  const [opsD] = await Promise.allSettled([
    // Раньше просили общую страницу очереди и отбирали инвайты уже здесь: стоило
    // тридцати другим операциям вытеснить последний инвайт — и экран писал «нет
    // истории инвайтов», хотя она была. Фильтр по типу считает сервер.
    api('/api/miniapp/operations?op_type=mass_invite&limit=10&offset=0'),
  ]);
  // Render history
  if (opsD.status==='fulfilled') {
    const ops = opsD.value.operations||[];
    if (!ops.length) { txt('massInviteHistory', empty('📨','Нет истории инвайтов',
      'Здесь появятся ваши запуски: сколько приглашено, кто отказал и почему')); return; }
    txt('massInviteHistory', ops.map(o=>{
      const pct = o.total_items>0?Math.round((o.done_items||0)/o.total_items*100):0;
      const [bc,bl]=stb(o.status);
      // Кликабельно: открыть детали операции (per-target лог, причина отказов) —
      // именно там видно, почему инвайт/операция сделала 0.
      const _clk = (typeof openOpDetail==='function') ? ` onclick="openOpDetail(${o.id})" style="cursor:pointer"` : '';
      return `<div class="row"${_clk}>
        <div class="row-ico" style="background:var(--bg-blue-16)">📨</div>
        <div class="row-body">
          <div class="row-name">${esc(o.label||'mass_invite')}</div>
          <div class="row-val"><span class="badge ${bc}">${bl}</span> · ${o.done_items||0}/${o.total_items||0}${_invRunTail(o)}</div>
          ${_invRunErr(o)}
          ${o.status==='running'?`<div class="prog" style="margin-top:4px"><div class="prog-fill" style="width:${pct}%"></div></div>`:''}
        </div>
      </div>`;
    }).join(''));
  } else {
    txt('massInviteHistory', empty('⚠️', 'История не загрузилась',
      errRu(opsD.reason, 'Проверьте связь и повторите'),
      {label:'↺ Повторить', fn:retryCall('openMassInvite')}));
  }
}

// Когда запуск был. История инвайтов показывала только «сделано из общего», и
// вчерашний запуск нельзя было отличить от позавчерашнего: владелец решает по
// ней, гнать ли ещё, а без времени это гадание. Время берём завершения, а пока
// операция идёт — создания; нет ни того ни другого — молчим.
function _invRunTail(o) {
  const at = o.finished_at || o.created_at;
  return at ? ' · ' + esc(dt(at)) : '';
}

// Сколько целей упало. Операция со статусом «готово» могла не добрать половину
// приглашений, и такие запуски самые дорогие: выглядят законченными. Счётчик
// приходит с сервера (err_cnt), экран его не считает и при null молчит, а не
// печатает ноль.
function _invRunErr(o) {
  const n = Number(o.err_cnt || 0);
  if (!(n > 0)) return '';
  return '<div class="row-val" style="color:var(--danger)">⚠️ не прошло целей: '
    + num(n) + ' · откройте, чтобы увидеть причины</div>';
}

// Темп, способ, режим объёма, лимиты и текст ссылки — с прошлого УДАЧНОГО
// запуска: обычно инвайт гоняют с одними и теми же безопасными настройками,
// а лимит на аккаунт, не заданный по забывчивости, — главный риск бана.
// Рискованные переключатели («один проход», «взять рисковые», «повторный
// инвайт») не запоминаются НАМЕРЕННО: каждый раз это осознанный выбор.
const _INV_PREF_FIELDS = {pace: 'massInvitePace', invite_method: 'massInviteMethod',
  volume_mode: 'massInviteVolMode', batch_size: 'massInviteBatch',
  per_account_limit: 'massInvitePerAcc', link_message: 'massInviteLinkMsg'};

function _invSavePrefs(body) {
  const o = {};
  for (const k in _INV_PREF_FIELDS) o[k] = body[k] == null ? '' : String(body[k]);
  saveFormPrefs('mass_invite', o);
}

function _invApplyPrefs() {
  const p = loadFormPrefs('mass_invite');
  for (const k in _INV_PREF_FIELDS) {
    if (p[k] == null) continue;
    const el = document.getElementById(_INV_PREF_FIELDS[k]);
    if (!el) continue;
    // Значение, которого в списке больше нет, не подставляем — иначе select
    // молча покажет пустоту.
    if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === p[k])) continue;
    el.value = p[k];
  }
}

// Резерв каналов для переливания: id в порядке, в котором оператор их отметил
// (первый отмеченный возьмётся первым).
let INV_RESERVE_ORDER = [];

async function invOverflowToggle() {
  const on = !!document.getElementById('invOverflow')?.checked;
  const box = document.getElementById('invOverflowBox');
  if (box) box.style.display = on ? '' : 'none';
  if (!on) return;
  const wrap = document.getElementById('invReserveWrap');
  if (!wrap) return;
  wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Загрузка каналов…</div>';
  try {
    // Сервер говорит про каждый канал, возьмёт ли его исполнитель: занятые
    // другой кампанией, заполненные или выбывшие в этой и каналы без живого
    // аккаунта-админа он пропустит — показываем это до запуска, а не в итоге.
    const d = await api('/api/miniapp/invite/reserve_options?group=' + encodeURIComponent(_invGroup()));
    const main = (document.getElementById('massInviteGroup')?.value || '').trim().replace(/^@/, '').toLowerCase();
    _invRenderChain(d.chain || [], d.channels || []);
    const list = (d.channels || []).filter(c =>
      !(c.username && c.username.toLowerCase() === main));
    if (!list.length) {
      wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Своих каналов нет. Создайте пустые каналы (фабрика каналов) — они станут резервом.</div>';
      return;
    }
    // Годные — наверх, среди них пустые первыми: резерв это каналы без подписчиков.
    list.sort((a, b) => (b.usable - a.usable) || ((a.member_count || 0) - (b.member_count || 0)));
    // Отмеченный раньше канал, который стал негодным, из резерва убираем.
    INV_RESERVE_ORDER = INV_RESERVE_ORDER.filter(id => list.some(c => c.channel_id === id && c.usable));
    wrap.innerHTML = list.map(c => {
      const id = c.channel_id;
      const on = INV_RESERVE_ORDER.includes(id) ? ' checked' : '';
      const n = c.member_count || 0;
      const off = c.usable ? '' : ' disabled';
      const why = c.usable ? '' :
        `<div style="font-size:var(--fs-xs);color:var(--hint);flex-basis:100%;padding-left:24px">⛔ ${esc(c.reason || 'не подходит')}</div>`;
      return `<label class="chk-row" style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;cursor:${c.usable ? 'pointer' : 'default'};font-size:var(--fs-md);padding:2px 0;${c.usable ? '' : 'opacity:.6'}">
        <input type="checkbox" data-ch="${id}"${on}${off} onchange="invReservePick(${id}, this.checked)">
        <span>${esc(c.title || (c.username ? '@' + c.username : String(id)))}</span>
        <span style="color:var(--hint);margin-left:auto">${n ? n + ' уч.' : 'пустой'}</span>
        <span class="inv-res-pos" data-pos="${id}" style="color:var(--accent);min-width:18px;text-align:right"></span>
        ${why}
      </label>`;
    }).join('');
    _invReserveRenderPos();
  } catch (e) {
    wrap.innerHTML = `<div style="font-size:var(--fs-sm);color:var(--red)">Не удалось загрузить каналы: ${esc(errRu(e, 'проверьте связь и повторите'))}</div>`;
  }
}

// Цепочка каналов кампании: где уже приглашали, сколько и откуда продолжим.
// Без неё оператор не знал, что запуск начнётся не с главного канала, а с
// того, где кампания остановилась, — и что каналы цепочки уже заняты.
function _invRenderChain(chain, chans) {
  const el = document.getElementById('invChainWrap');
  if (!el) return;
  if (!chain.length) { el.innerHTML = ''; return; }
  const byId = {};
  chans.forEach(c => { byId[c.channel_id] = c; });
  const st = {active: '▶️ в работе', full: '✅ заполнен', burned: '⛔ выбыл'};
  const main = _invGroup();
  const rows = chain.map(r => {
    const c = byId[r.channel_id];
    const name = c ? (c.title || (c.username ? '@' + c.username : r.channel_ref)) : r.channel_ref;
    return `<div style="display:flex;gap:6px;font-size:var(--fs-sm);padding:1px 0">
      <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(name)}</span>
      <span style="color:var(--hint)">${st[r.status] || esc(r.status)} · ${num(r.invited_ok || 0)}</span></div>`;
  }).join('');
  // Тем же правилом, что исполнитель: последний активный канал резерва.
  const act = [...chain].reverse().find(r => r.status === 'active' && String(r.channel_ref) !== main);
  const next = act ? (byId[act.channel_id]?.title || act.channel_ref) : '';
  const mrow = chain.find(r => String(r.channel_ref) === main);
  const mainDone = !act && mrow && mrow.status !== 'active';
  el.innerHTML = `<div style="margin-bottom:8px;padding:8px;border-radius:10px;background:var(--bg-select)">
    <div style="font-size:var(--fs-sm);font-weight:600;margin-bottom:4px">📺 Эта кампания уже шла по каналам (приглашено):</div>
    ${rows}
    ${next ? `<div style="font-size:var(--fs-sm);margin-top:4px">Запуск продолжит в «${esc(next)}».</div>` : ''}
    ${mainDone ? '<div style="font-size:var(--fs-sm);margin-top:4px">Главный канал уже закрыт для приглашений — запуск сразу возьмёт канал из резерва.</div>' : ''}
  </div>`;
}

function invReservePick(id, on) {
  INV_RESERVE_ORDER = INV_RESERVE_ORDER.filter(x => x !== id);
  if (on) INV_RESERVE_ORDER.push(id);
  _invReserveRenderPos();
}

function _invReserveRenderPos() {
  document.querySelectorAll('.inv-res-pos').forEach(el => {
    const i = INV_RESERVE_ORDER.indexOf(Number(el.dataset.pos));
    el.textContent = i >= 0 ? '#' + (i + 1) : '';
  });
}

function massInviteMethodToggle() {
  // Поле текста нужно методу «ссылка в ЛС» И фолбэку «недостижимым — ссылка
  // в ЛС» (тот же текст, та же ссылка) — остальным оно ничего не значит, а
  // лишнее поле на экране запуска читается как настройка, которая на
  // что-то влияет.
  const m = document.getElementById('massInviteMethod')?.value;
  const fb = document.getElementById('massInviteLinkFallback')?.checked;
  const f = document.getElementById('massInviteLinkMsgField');
  if (f) f.style.display = (m === 'link' || fb) ? '' : 'none';
}

function massInviteSrcToggle() {
  const src = document.getElementById('massInviteSrc').value;
  const f = document.getElementById('massInviteImportField');
  if (f) f.style.display = (src==='import_list') ? 'block' : 'none';
  const sf = document.getElementById('massInviteSegmentField');
  if (sf) sf.style.display = (src==='segment') ? 'block' : 'none';
  if (src==='segment') loadInviteSegments();
  const pf = document.getElementById('massInviteParseRunField');
  if (pf) pf.style.display = (src==='parsed') ? 'block' : 'none';
  if (src==='parsed') loadInviteParseRuns();
  loadInviteAudienceSize();
  if (src==='import_list') massInviteListPreview();
}

async function loadInviteParseRuns() {
  const sel = document.getElementById('massInviteParseRun');
  if (!sel) return;
  try {
    const d = await api('/api/miniapp/parser/runs');
    // База запуска — все найденные им люди (повторно найденные переходят в
    // неё же), а не только новые: перепарсенный источник с 0 новых — не пустая база.
    const runs = (d.runs||[]).filter(r=>r.status==='done' && (r.total_found||0) > 0);
    const cur = INV_PARSE_RUN ? String(INV_PARSE_RUN) : '';
    sel.innerHTML = '<option value="">— вся аудитория парсера —</option>' +
      runs.map(r=>`<option value="${r.id}"${String(r.id)===cur?' selected':''}>${esc(r.source||('запуск #'+r.id))} (${num(r.total_found)})</option>`).join('');
  } catch(e) {
    // Одинокий пункт «вся аудитория» неотличим от «запусков парсера нет».
    sel.innerHTML = '<option value="">— вся аудитория парсера —</option>'
      + '<option value="" disabled>⚠️ Запуски парсера не загрузились</option>';
  }
}

function selectInviteParseRun() {
  const v = document.getElementById('massInviteParseRun')?.value;
  INV_PARSE_RUN = v ? parseInt(v) : null;
  loadInviteAudienceSize();
}

async function loadInviteSegments() {
  const sel = document.getElementById('massInviteSegment');
  if (!sel || sel.dataset.loaded) return;
  let html = '<option value="">— весь список контактов —</option>';
  // Сегменты собираются из ДВУХ источников. Молчаливый провал любого из них
  // просто убирал часть пунктов: человек видел короткий список и делал вывод,
  // что сегментов у него столько, — и слал инвайт не по той аудитории.
  let lost = false;
  try {
    const o = await api('/api/miniapp/invite/segment_options');
    if (o && o.favorites) html += `<option value="fav">⭐ Избранные (${o.favorites})</option>`;
    (o && o.tags || []).forEach(t => {
      html += `<option value="tag:${esc(t.tag)}">🏷 ${esc(t.tag)} (${t.count})</option>`;
    });
  } catch(e) { lost = true; }
  try {
    const d = await api('/api/miniapp/uch/segments');
    const segs = d.segments||d||[];
    html += (Array.isArray(segs)?segs:[]).map(s=>`<option value="${s.id}">${esc(s.name)}${s.count!=null?` (${s.count})`:''}</option>`).join('');
  } catch(e) { lost = true; }
  if (lost) html += '<option value="" disabled>⚠️ Часть сегментов не загрузилась</option>';
  sel.innerHTML = html;
  sel.dataset.loaded = '1';
}

function massInviteListPreview() {
  const ta = document.getElementById('massInviteImport');
  const el = document.getElementById('massInviteListPreview');
  if (!ta || !el) return;
  // Ручной ввод отменяет ранее загруженный файл.
  INV_FILE_REFS = null; INV_FILE_PHONES = null;
  const raw = ta.value.trim();
  if (!raw) { el.textContent=''; INV_IMPORT_OK = 0; return; }
  clearTimeout(_invPreviewT);
  _invPreviewT = setTimeout(async () => {
    try {
      const d = await api('/api/miniapp/invite/parse_list', {method:'POST', body:JSON.stringify({import_list: raw, group: _invGroup()})});
      INV_IMPORT_OK = d.total || 0;
      const parts = [];
      if (d.phones) parts.push(`📞 номеров: <b>${num(d.phones)}</b>`);
      if (d.user_refs) parts.push(`👤 @username/ID: <b>${num(d.user_refs)}</b>`);
      let html = parts.length
        ? `<span style="color:var(--green)">✓ распознано ${d.total}</span> · ${parts.join(' · ')}`
        : `<span style="color:var(--red)">Ничего не распознано</span>`;
      html += _invDedupLine(d);
      if (d.unrecognized_count) {
        const sample = (d.unrecognized||[]).slice(0,5).map(esc).join(', ');
        html += `<div style="color:var(--orange,#e6a100);margin-top:2px">⚠️ не распознано строк: ${d.unrecognized_count}${sample?` (${sample}${d.unrecognized_count>5?'…':''})`:''}</div>`;
      }
      el.innerHTML = html;
    } catch (e) {
      // Пустота читалась как «в списке никого»: владелец вставил список и
      // решил бы, что строки не распознаны, хотя разбор просто не ответил.
      el.innerHTML = '<span style="color:var(--orange)">⚠️ Список не удалось '
        + 'разобрать: ' + esc(errRu(e, 'ответ не пришёл'))
        + '. Операция считает список сама при запуске.</span>';
    }
  }, 350);
}

async function uploadInviteFile() {
  const inp = document.getElementById('massInviteFile');
  const el = document.getElementById('massInviteListPreview');
  if (!inp || !inp.files || !inp.files[0]) return;
  const f = inp.files[0];
  if (el) el.innerHTML = '<span style="color:var(--hint)">Читаю файл…</span>';
  try {
    const fd = new FormData();
    fd.append('file', f);
    fd.append('group', _invGroup());
    const d = await api('/api/miniapp/invite/parse_file', {method:'POST', body: fd});
    INV_FILE_REFS = d.user_refs || [];
    INV_FILE_PHONES = d.phones || [];
    INV_IMPORT_OK = d.total || 0;
    const parts = [];
    if (INV_FILE_PHONES.length) parts.push(`📞 номеров: <b>${num(INV_FILE_PHONES.length)}</b>`);
    if (INV_FILE_REFS.length) parts.push(`👤 @username/ID: <b>${num(INV_FILE_REFS.length)}</b>`);
    let html = `<span style="color:var(--green)">📎 из файла «${esc(f.name)}»: ${d.total}</span>${parts.length?' · '+parts.join(' · '):''}`;
    html += _invDedupLine(d);
    if (el) el.innerHTML = html;
    const ta = document.getElementById('massInviteImport');
    if (ta) ta.value = '';   // файл заменяет ручной ввод
    toast('Файл загружен: '+d.total);
  } catch(e) {
    INV_FILE_REFS = null; INV_FILE_PHONES = null;
    if (el) el.innerHTML = '<span style="color:var(--red)">'+esc(errRu(e, 'Не удалось прочитать файл'))+'</span>';
  } finally { inp.value=''; }
}

// Фильтры аудитории парсера — одна сборка для счётчика и для запуска, чтобы
// счётчик считал ровно то, что возьмёт операция.
function _invAudFilters() {
  const _af = {};
  if (document.getElementById('invFltUsername')?.checked) _af.with_username = true;
  if (document.getElementById('invFltNotBot')?.checked) _af.not_bot = true;
  if (document.getElementById('invFltPremium')?.checked) _af.premium = true;
  if (document.getElementById('invFltActive')?.checked) _af.active = true;
  return _af;
}

async function loadInviteAudienceSize() {
  const el = document.getElementById('massInviteAudience');
  if (!el) return;
  const src = document.getElementById('massInviteSrc').value;
  if (src === 'import_list') { INV_AUDIENCE = null; el.textContent=''; return; }
  el.textContent = 'Считаю аудиторию…';
  try {
    let url = '/api/miniapp/invite/audience?source=' + encodeURIComponent(src);
    if (src === 'parsed' && INV_PARSE_RUN) url += '&parse_run_id=' + INV_PARSE_RUN;
    // Канал и фильтры — чтобы число совпало с тем, что реально возьмёт прогон:
    // уже приглашённые сюда, «не приглашать» и повторы исполнитель отбросит.
    const _g = _invGroup();
    if (_g) url += '&group=' + encodeURIComponent(_g);
    const _af = _invAudFilters();
    if (src === 'parsed' && Object.keys(_af).length) url += '&aud_filters=' + encodeURIComponent(JSON.stringify(_af));
    if (src === 'segment') {
      const s = _inviteSegSel();
      if (s.saved_segment_id) url += '&saved_segment_id=' + s.saved_segment_id;
      else if (s.segment_filters) url += '&segment_filters=' + encodeURIComponent(JSON.stringify(s.segment_filters));
    }
    const d = await api(url);
    INV_AUDIENCE = (d.total === null || d.total === undefined) ? null : +d.total;
    if (INV_AUDIENCE === null) { el.textContent = ''; return; }
    if (!INV_AUDIENCE) {
      // Пустой источник — не тупик: говорим, откуда взять аудиторию.
      el.innerHTML = `<span style="color:var(--orange)">⚠️ Источник пуст — приглашать некого.</span> ${esc(d.hint||'')}`;
      return;
    }
    const b = d.breakdown;
    // «Пригласить повторно» включён — уже приглашённых исполнитель не отсеет.
    const reinv = !!document.getElementById('massInviteReinvite')?.checked;
    if (b && reinv) { b.fresh += b.already; b.already = 0; }
    const fresh = b ? b.fresh : INV_AUDIENCE;
    const capped = d.capped_at && fresh > d.capped_at
      ? ` · за прогон возьмём ${num(d.capped_at)}, остальных — продолжением` : '';
    let html = `👥 Доступно целей: <b>${num(INV_AUDIENCE)}</b>`;
    if (b) {
      const drop = [];
      if (b.already) drop.push(`уже приглашались сюда: ${num(b.already)}`);
      if (b.opted_out) drop.push(`в реестре «не приглашать»: ${num(b.opted_out)}`);
      if (b.repeats) drop.push(`повторы в списке: ${num(b.repeats)}`);
      if (drop.length) html += ` · пойдёт в прогон: <b>${num(fresh)}</b><div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">Отсеются — ${drop.join(', ')}</div>`;
      // Просил не писать, но в реестре его нет: реестр наполняет тап оператора,
      // а просьба осталась словами в переписке. Инвайт — самая баноопасная
      // операция, и приглашение такому человеку кончается жалобой. Запрета
      // нет: решает владелец, но знать он должен ДО запуска.
      if (b.asked_stop_note) {
        html += `<div style="color:var(--orange);margin-top:4px">⚠️ ${esc(b.asked_stop_note)}</div>`;
      }
      if (!fresh) {
        html += `<div style="color:var(--orange);margin-top:4px">⚠️ Новых для этого канала нет — все уже приглашались или стоят в реестре «не приглашать». Соберите свежую аудиторию.</div>`;
      }
    }
    el.innerHTML = html + capped;
    loadInvitePreflight(fresh);
    loadInvitePrelaunch();
  } catch (e) {
    // Ноль здесь означал бы «пусто» и оттолкнул бы от запуска рабочей
    // операции — поэтому числа не придумываем. Но и молчать нельзя: пустое
    // место читалось как «размер считать не нужно», а владелец заказывает
    // операцию, не зная, на сколько человек она пойдёт.
    INV_AUDIENCE = null;
    el.innerHTML = '<span style="color:var(--hint)">⚠️ Размер аудитории '
      + 'узнать не удалось: ' + esc(errRu(e, 'ответ не пришёл'))
      + ' <button class="btn btn-s" onclick="loadInviteAudienceSize()">'
      + 'Повторить</button></span>';
  }
}

async function massInviteGrantAdmin() {
  const group = document.getElementById('massInviteGroup')?.value.trim();
  if (!group) { toast('Укажите группу'); return; }
  if (!await askConfirm('Выдать всем вашим аккаунтам право приглашать в «'+group+'»?\n\nНужен аккаунт-админ чата с правом «Назначать администраторов» — он назначит остальных.')) return;
  try {
    // Отмеченные аккаунты проверяются первыми: иначе промоутер искался среди
    // горсти аккаунтов с наименьшими id, а отказ говорил «ни один не админ».
    const _tk = [...document.querySelectorAll('#massInviteAccsWrap input[type=checkbox]:checked')]
      .map(c=>parseInt(c.value)).filter(n=>!isNaN(n));
    const _body = {group}; if (_tk.length) _body.account_ids = _tk;
    const r = await api('/api/miniapp/invite/grant_admin', {method:'POST', body:JSON.stringify(_body)});
    if (r.no_promoter) { toast('⚠️ '+(r.message||'Нет аккаунта-админа чата')); return; }
    toast('🛡 Выдаю права инвайтерам (операция #'+r.op_id+')');
    setTimeout(checkInviteRights, 1500);  // обновим баннер после запуска
  } catch(e) { toast('⚠️ '+errRu(e, 'Не удалось выполнить')); }
}

async function loadInvitePreflight(audience) {
  const el = document.getElementById('massInvitePreflight');
  if (!el) return;
  el.innerHTML = '<span style="color:var(--hint)">Проверяю флот…</span>';
  try {
    const _op = document.getElementById('massInviteOnePass')?.checked ? '&one_pass=1' : '';
    const d = await api('/api/miniapp/invite/preflight?audience=' + (audience||0) + _op);
    const a = d.accounts || {};
    const passLine = (audience && d.est_passes)
      ? (d.one_pass
          ? '<span style="color:var(--green)">✅ Уйдёт за один проход</span>'
          : `<span style="color:var(--orange,#e6a100)">🔁 ~${d.est_passes} ${plural(d.est_passes, 'проход', 'прохода', 'проходов')}</span> (суточный лимит флота ~${num(d.per_pass||0)})`)
      : '';
    const parts = [];
    parts.push(`🛡 Пригодно аккаунтов: <b>${num(d.usable||0)}</b> из ${num(a.total||0)}`);
    if (a.with_proxy) parts.push(`🔒 с прокси: ${num(a.with_proxy)}`);
    if (a.direct) parts.push(`🌐 без прокси: ${num(a.direct)}`);
    if (a.proxy_broken) parts.push(`🚫 прокси битый: ${num(a.proxy_broken)}`);
    if (a.quarantined) parts.push(`⏸ на отдыхе: ${num(a.quarantined)}`);
    const warns = (d.warnings||[]).map(w =>
      `<div style="margin-top:4px;padding:6px 8px;background:var(--card-2,rgba(255,180,0,.08));border-radius:8px;line-height:1.4">${esc(w)}</div>`
    ).join('');
    // ВЕРДИКТ, а не ещё одно число. Сервер считает `can_launch`, и при нуле
    // пригодных аккаунтов экран показывал только «Пригодно аккаунтов: 0» среди
    // пяти других чисел: владелец нажимал «Запустить» и узнавал об этом из
    // отказа. Причину называем по тем же счётчикам, а запуску не мешаем —
    // предстартовая проверка не предохранитель (отказ придёт с сервера).
    let verdict = '';
    if (d.can_launch === false) {
      const why = !a.total
        ? 'Аккаунтов нет вовсе — добавьте хотя бы один.'
        : (a.quarantined && a.quarantined >= (a.total - (a.proxy_broken || 0)))
          ? 'Все аккаунты под риск-пульсом — дайте им отдохнуть и вернитесь.'
          : (a.proxy_broken
            ? 'У пригодных аккаунтов битые прокси — почините прокси или снимите привязку.'
            : 'Ни один аккаунт не годится для инвайта прямо сейчас.');
      verdict = '<div style="margin-top:6px;padding:7px 9px;border-radius:8px;line-height:1.4;'
        + 'background:rgba(255,80,80,.10);color:var(--red)">🚫 <b>Запускать нечем.</b> '
        + esc(why) + '</div>';
    }
    el.innerHTML =
      `<div style="line-height:1.5">${parts.join(' · ')}` + (passLine?` · ${passLine}`:'') + `</div>`
      + verdict + warns;
  } catch (e) {
    // Запуску не мешаем (проверка не предохранитель), но пустота читалась
    // как «проверка прошла»: предстартовые предупреждения — единственное
    // место, где видно нехватку аккаунтов и прав ДО старта.
    el.innerHTML = '<div style="margin-top:4px;padding:6px 8px;background:'
      + 'var(--card-2,rgba(255,180,0,.08));border-radius:8px;line-height:1.4">'
      + '⚠️ Предстартовую проверку выполнить не удалось: '
      + esc(errRu(e, 'ответ не пришёл')) + '. Запуск не заблокирован. '
      + '<button class="btn btn-s" onclick="loadInvitePreflight('
      + (Number(audience) || 0) + ')">Повторить'
      + '</button></div>';
  }
}

async function submitMassInvite() {
  const group = document.getElementById('massInviteGroup').value.trim();
  const source = document.getElementById('massInviteSrc').value;
  const errEl = document.getElementById('massInviteErr');
  if (!group) { errEl.textContent='Укажите группу'; return; }
  if (INV_AUDIENCE === 0 && source !== 'import_list') {
    errEl.textContent = 'Источник пуст — приглашать некого. Смените источник или соберите аудиторию.';
    return;
  }
  const body = {group, source};
  if (document.getElementById('invSafeMode')?.checked) body.safe_mode = true;
  if (document.getElementById('invDaughterGroups')?.checked) body.use_daughter_groups = true;
  // Витрина осмысленна только вместе с дочерними группами: сама по себе она
  // добавляет звено, но не темп. Исполнитель требует обе, здесь не мешаем
  // отправить — он же и рассудит, чтобы правило жило в одном месте.
  if (document.getElementById('invShowcase')?.checked) body.use_showcase = true;
  // Переливание по резерву каналов: порядок резерва — порядок отметок.
  if (document.getElementById('invOverflow')?.checked) {
    if (body.use_daughter_groups) {
      errEl.textContent = 'Резерв каналов и «Мать-Дочка» не совмещаются — выберите что-то одно.';
      return;
    }
    if (!INV_RESERVE_ORDER.length) {
      errEl.textContent = 'Отметьте хотя бы один пустой канал в резерве.';
      return;
    }
    body.reserve_channels = INV_RESERVE_ORDER.slice();
    const lim = parseInt(document.getElementById('invPerChannelLimit')?.value || '0', 10);
    if (lim > 0) body.per_channel_limit = lim;
    const about = (document.getElementById('invSetupAbout')?.value || '').trim();
    const post = (document.getElementById('invSetupPost')?.value || '').trim();
    if (about || post) body.channel_setup = {
      about, post,
      apply_main: !!document.getElementById('invSetupMain')?.checked,
    };
  }
  // Пришли «из парсера» — инвайтим ИМЕННО тот запуск (backend фильтрует по
  // parse_run_id в исполнителе). Иначе source=parsed брал бы всю аудиторию.
  if (source==='parsed' && INV_PARSE_RUN) body.parse_run_id = INV_PARSE_RUN;
  if (source==='segment') {
    // Тот же разбор, что и в превью аудитории: весь список / избранные / тег /
    // сохранённый сегмент. Иначе показанное число разойдётся с приглашёнными.
    const s = _inviteSegSel();
    if (s.saved_segment_id) body.saved_segment_id = s.saved_segment_id;
    else if (s.segment_filters) body.segment_filters = s.segment_filters;
  }
  if (source==='import_list') {
    // Список из файла (уже разобран) имеет приоритет над текстом.
    if ((INV_FILE_REFS && INV_FILE_REFS.length) || (INV_FILE_PHONES && INV_FILE_PHONES.length)) {
      if (INV_FILE_REFS && INV_FILE_REFS.length) body.user_refs = INV_FILE_REFS;
      if (INV_FILE_PHONES && INV_FILE_PHONES.length) body.phones = INV_FILE_PHONES;
      INV_IMPORT_OK = (INV_FILE_REFS?.length||0) + (INV_FILE_PHONES?.length||0);
    } else {
      const imp = document.getElementById('massInviteImport').value.trim();
      if (!imp) { errEl.textContent='Вставьте список или загрузите файл для инвайта'; return; }
      body.import_list = imp;
      // Свежий разбор перед запуском: не даём стартовать по нераспознанному списку.
      try {
        const chk = await api('/api/miniapp/invite/parse_list', {method:'POST', body:JSON.stringify({import_list: imp})});
        if (!chk.total) { errEl.textContent='В списке не распознано ни одной цели — проверьте формат (номер с «+» или 11+ цифр, @username или ID).'; return; }
        INV_IMPORT_OK = chk.total;
      } catch(e) {
        // Комментарий выше обещает «не даём стартовать по нераспознанному
        // списку», но пустой catch давал стартовать именно по нему: проверка
        // упала — и запуск шёл дальше, как будто список разобран. Не смогли
        // проверить — не запускаем.
        errEl.textContent = 'Не удалось проверить список: ' + errRu(e, 'ошибка связи')
          + '. Запуск не начат — повторите.';
        return;
      }
    }
  }
  const checked = [...document.querySelectorAll('#massInviteAccsWrap input[type=checkbox]:checked')].map(c=>parseInt(c.value));
  // Над списком можно выбрать всю экосистему: тогда сервер берёт все её живые
  // аккаунты (account_select), а отметки ниже не учитываются.
  const E = accPickerEco('massInviteAccsWrap'), _ecoN = E.eco ? E.n : -1;
  if (E.err) { errEl.textContent = E.err; return; }
  if (_ecoN > 0) Object.assign(body, accPickerPayload('massInviteAccsWrap', checked));
  else if (checked.length) body.account_ids = checked;
  body.pace = document.getElementById('massInvitePace').value;
  const _b = document.getElementById('massInviteBatch').value.trim();
  const _m = document.getElementById('massInviteMax').value.trim();
  const _pa = document.getElementById('massInvitePerAcc').value.trim();
  if (_b) body.batch_size = parseInt(_b);
  if (_m) body.max_invites = parseInt(_m);
  if (_pa) body.per_account_limit = parseInt(_pa);
  const _onePass = document.getElementById('massInviteOnePass')?.checked;
  if (_onePass) body.one_pass = true;
  // Паритет с ботом: способ инвайта + режим объёма.
  body.invite_method = document.getElementById('massInviteMethod')?.value || 'direct';
  // Фолбэк «недостижимым — ссылка в ЛС»: включён по умолчанию (как и
  // promote_trick), отправляем явно только при снятой галочке.
  const _linkFallbackOn = document.getElementById('massInviteLinkFallback')?.checked !== false;
  if (!_linkFallbackOn) body.link_fallback = false;
  // Свой текст для «ссылки в ЛС»: без него весь флот шлёт одну и ту же фразу.
  // Нужен и основному методу link, и фолбэку — оба используют одно поле.
  if (body.invite_method === 'link' || _linkFallbackOn) {
    const _lm = (document.getElementById('massInviteLinkMsg')?.value||'').trim();
    if (_lm) body.link_message = _lm;
  }
  // Повторный инвайт: итог операции прямо советует «отключите дедуп» —
  // до этого контрола для такого не было ни на одной поверхности.
  if (document.getElementById('massInviteReinvite')?.checked) body.skip_invited = false;
  // Обе механики МЕНЯЮТ состав админов чата и включены по умолчанию — отправляем
  // явно, чтобы снятая галочка действительно выключала их, а не молча теряла.
  if (document.getElementById('massInviteAutoPromote') &&
      !document.getElementById('massInviteAutoPromote').checked) body.auto_promote = false;
  if (document.getElementById('massInvitePromoteTrick') &&
      !document.getElementById('massInvitePromoteTrick').checked) body.promote_trick = false;
  // Принудительно взять РИСКОВЫЕ аккаунты (снять кулдаун/карантин) — «если очень
  // нужно». По умолчанию OFF: рисковые копятся, и без этого работает лишь часть флота.
  if (document.getElementById('massInviteIncludeRisky')?.checked) body.include_risky = true;
  const _vm = document.getElementById('massInviteVolMode')?.value;
  if (_vm === 'progressive') body.volume_mode = 'progressive';
  // Шов «Инвайт → Welcome»: приветствие вступившим одной транзакцией.
  const _wm = (document.getElementById('massInviteWelcome')?.value||'').trim();
  if (_wm) body.welcome_message = _wm;
  // A/B приветствие: собрать варианты (A = основное поле, B/C — доп.).
  const _wab = document.getElementById('miWelcomeAbOn');
  if (_wab && _wab.checked) {
    const _wv = [_wm,
      (document.getElementById('miWelcomeVarB').value||'').trim(),
      (document.getElementById('miWelcomeVarC').value||'').trim()].filter(Boolean);
    if (_wv.length >= 2) body.welcome_variants = _wv;
  }
  // Фильтры аудитории (только с username / не бот / premium / активные) —
  // применяются в исполнителе теми же условиями, что парсер-вью.
  const _af = _invAudFilters();
  if (Object.keys(_af).length) body.aud_filters = _af;
  // Инвайт — самая баноопасная операция → подтверждение перед запуском.
  // Без лимита на аккаунт риск бана максимальный — предупреждаем явно.
  const _paceLbl = {auto:'🤖 авто (по состоянию флота)', slow:'🐢 медленно', normal:'⚖️ обычный', fast:'⚡ быстро'}[body.pace] || body.pace;
  const _warn = _pa ? '' : '\n\n⚠️ Лимит на аккаунт не задан — риск бана выше. Задайте его в «⚙️ Лимиты».';
  const _opWarn = _onePass ? '\n\n🚀 Режим «один проход»: аккаунты работают до потолка ёмкости (≈50/аккаунт) по живым сигналам флуда, без предсказанного суточного лимита. Это ЗАМЕТНО выше риск бана — используйте на прогретых аккаунтах с прокси.' : '';
  // Самая баноопасная операция продукта спрашивала согласие, называя темп, но
  // не масштаб: сколько человек пригласят и сколькими аккаунтами. Для списка из
  // файла число было, для остальных источников — нет, хотя INV_AUDIENCE к этому
  // моменту уже посчитан и показан на экране.
  const _tgtLine = (source==='import_list')
    ? (INV_IMPORT_OK ? '\nЦелей в списке: '+INV_IMPORT_OK+'.' : '')
    : (INV_AUDIENCE ? '\nПригласят: до '+INV_AUDIENCE+' '+plural(INV_AUDIENCE,'человека','человек','человек')+'.' : '');
  // Кем приглашают: отмеченные аккаунты либо весь подходящий флот. Аккаунты под
  // риск-пульсом исполнитель пропустит — это видно на экране, но в момент
  // согласия человек смотрит в диалог, а не в список.
  // Без отметок инвайтит ВЕСЬ подходящий флот — его размер знает сервер
  // (INV_ACC_TOTAL), а не чекбоксы на экране: их не больше одной страницы.
  const _allBoxes = document.querySelectorAll('#massInviteAccsWrap input[type=checkbox]');
  const _accN = _ecoN > 0 ? _ecoN : (checked.length || INV_ACC_TOTAL || _allBoxes.length);
  const _accLine = _accN
    ? '\nАккаунтов-инвайтеров: '+_accN+(_ecoN > 0 ? ' (все живые аккаунты экосистемы)'
        : checked.length ? ' (отмечены вами)' : ' — весь подходящий флот')+'.'
    : '';
  if (!(await askConfirm('Запустить массовый инвайт в «'+group+'»?\nТемп: '+_paceLbl+'.'+_tgtLine+_accLine+_warn+_opWarn+invPrelaunchConfirmLine()+'\n\nСовет: начните с малого лимита на аккаунт, проверьте результат в истории, затем масштабируйте.'))) return;
  const btn = document.getElementById('massInviteBtn');
  btn.disabled=true; btn.textContent='Запускаю…';
  try {
    const r = await api('/api/miniapp/mass_invite',{method:'POST',body:JSON.stringify(body)});
    toast(`📨 Инвайт запущен (#${r.op_id})`);
    _invSavePrefs(body);
    errEl.textContent='';
    openMassInvite();
  } catch(e) { errEl.textContent=errRu(e, 'Не удалось запустить инвайт'); }
  finally { btn.disabled=false; btn.textContent='🚀 Запустить инвайт'; }
}

// ── Прогноз перед запуском ────────────────────────────────────────────────
// `services/intelligence_engine.get_pre_launch_intelligence` — единая оценка
// перед запуском: риск с причинами и блокерами, прогноз времени и доли
// успеха, давление на инфраструктуру и сколько аккаунтов пригодно с причиной
// отказа по каждому. Её зовут пять мест, и все пять — в боте. Мини-апп
// запускал ту же операцию, называя в подтверждении масштаб и темп, но не риск
// и не прогноз: «сколько это займёт» и «сколько дойдёт» узнавали по факту.
let INV_PRELAUNCH = null;

function _invTargetCount() {
  const s = document.getElementById('massInviteSrc');
  if (s && s.value === 'import_list') return INV_IMPORT_OK || 0;
  return INV_AUDIENCE || 0;
}

async function loadInvitePrelaunch() {
  const el = document.getElementById('invPrelaunch');
  if (!el) return;
  const items = _invTargetCount();
  if (!items) {
    // Прогноз без числа целей — это прогноз ни о чём: движок считает время и
    // долю успеха ОТ масштаба.
    INV_PRELAUNCH = null;
    el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px">'
      + 'Прогноз появится, когда будет известно число целей: выберите источник аудитории.</div>';
    return;
  }
  el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px">Считаю прогноз…</div>';
  let d;
  try {
    d = await api('/api/miniapp/prelaunch?op_type=mass_invite&items=' + items);
  } catch (e) {
    INV_PRELAUNCH = null;
    el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px">'
      + esc(errRu(e, 'Прогноз не посчитался')) + ' — запуску это не мешает.</div>';
    return;
  }
  INV_PRELAUNCH = d;
  el.innerHTML = _invPrelaunchHtml(d);
}

function _invPrelaunchHtml(d) {
  const r = d.risk || {}, p = d.prediction || {}, pr = d.pressure || {}, a = d.accounts || {};
  const col = !d.go ? 'var(--red)'
            : r.level === 'high' || r.level === 'critical' ? 'var(--orange)'
            : 'var(--green)';
  let h = '<div style="border-left:3px solid ' + col + ';background:var(--bg2);border-radius:0 10px 10px 0;padding:9px 12px;line-height:1.55">'
    + '<div style="font-size:var(--fs-md);font-weight:600">' + (d.go ? '🚀' : '🚫') + ' '
    + esc(r.emoji || '') + ' Риск ' + num(r.score || 0) + '/100'
    + (pr.label ? ' · давление ' + esc((pr.emoji || '') + ' ' + pr.label) : '') + '</div>';
  if (p.text) h += '<div style="font-size:var(--fs-sm);margin-top:3px">' + esc(p.text) + '</div>';
  if (p.expected_failed) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint)">Не дойдёт примерно ' + num(p.expected_failed)
      + ' ' + plural(p.expected_failed, 'цель', 'цели', 'целей') + '.</div>';
  }
  if (a.total) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint)">Пригодных аккаунтов: '
      + num(a.recommended || 0) + ' из ' + num(a.total) + '.</div>';
  }
  // Блокеры и причины — русские строки движка, целиком: обрезанный список
  // блокеров читается как «больше ничего не мешает».
  (r.blockers || []).forEach(b => {
    h += '<div style="font-size:var(--fs-sm);color:var(--red);margin-top:3px">⛔️ ' + esc(b) + '</div>';
  });
  (r.reasons || []).forEach(x => {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">• ' + esc(x) + '</div>';
  });
  (r.recommendations || []).forEach(x => {
    h += '<div style="font-size:var(--fs-sm);margin-top:2px">💡 ' + esc(x) + '</div>';
  });
  if (d.warning) h += '<div style="font-size:var(--fs-sm);color:var(--orange);margin-top:3px">⚠️ ' + esc(d.warning) + '</div>';
  if (!d.go && d.go_reason) {
    h += '<div style="font-size:var(--fs-sm);color:var(--red);margin-top:3px">' + esc(d.go_reason) + '</div>';
  }
  // Непригодные аккаунты с причиной: без неё «пригодных 3 из 40» снова не
  // говорит, что лечить.
  const skipped = (a.skipped || []).slice(0, 5);
  if (skipped.length) {
    h += '<details style="margin-top:5px"><summary style="font-size:var(--fs-sm);color:var(--hint);cursor:pointer">'
      + 'Почему остальные не подходят</summary>'
      + skipped.map(x => '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px">'
          + esc(x.label) + ' — ' + esc(x.reason) + '</div>').join('')
      + '</details>';
  }
  h += '<button class="btn btn-s" style="margin-top:7px;font-size:var(--fs-sm);padding:6px 12px" onclick="loadInvitePrelaunch()">↺ Пересчитать</button>';
  return h + '</div>';
}

// Строка прогноза для диалога подтверждения: согласие даётся в диалоге, а не
// на экране, и риск обязан быть там же.
function invPrelaunchConfirmLine() {
  const d = INV_PRELAUNCH;
  if (!d) return '';
  const r = d.risk || {}, p = d.prediction || {};
  let s = '\n\nПрогноз: ' + (p.text || '') + '\nРиск: ' + (r.emoji || '') + ' ' + num(r.score || 0) + '/100.';
  if ((r.blockers || []).length) s += '\n⛔️ ' + r.blockers.join('\n⛔️ ');
  if (!d.go && d.go_reason) s += '\n' + d.go_reason;
  return s;
}

// ── Реестр «не приглашать» ────────────────────────────────────────────────
// Глобальный реестр `services/contact_opt_out`: цели исключаются из ВСЕХ
// будущих кампаний, а не только из текущей группы (`invite_target_log`
// дедупит инвайты лишь внутри одной группы). Управлять им можно было только
// из бота: в мини-аппе отказ ставился поштучно из карточки контакта, а
// увидеть весь реестр или снять отказ было нельзя.
let INV_OPTOUT = [], INV_OPTOUT_TOTAL = 0;

// Клик по заголовку раскрывашки приходит ДО того, как браузер её раскроет:
// грузим список следующим тиком, иначе список рисуется в ещё закрытый блок.
// Отдельной функцией, а не setTimeout прямо в onclick: сторож
// tests/test_no_dead_onclick_handlers требует именованную открывашку, и он
// прав — по имени видно, что делает кнопка.
// Дверь в реестр ОТТУДА, где отказ и ставят. Реестр живёт раскрывашкой на
// экране массового инвайта, и это было его единственное место: экран лидов
// обещал «снять отметку можно в разделе отказов», а раздела, который можно
// открыть, не было вовсе — оператор искал его глазами по восьмидесяти
// разделам. Отказ же ставят из переписки, из доски и из лидов.
async function openOptOutRegistry() {
  await openMassInvite();
  const box = document.getElementById('invOptoutList');
  const det = box && box.closest('details');
  if (!det) { toast('⚠️ Реестр отказов не найден на экране инвайта'); return; }
  det.open = true;
  loadInviteOptout();
  det.scrollIntoView({block: 'center'});
}

function invOptoutOpen() {
  setTimeout(loadInviteOptout, 0);
}

async function loadInviteOptout(more) {
  const box = document.getElementById('invOptoutList');
  if (!box) return;
  if (!more) { INV_OPTOUT = []; INV_OPTOUT_TOTAL = 0; }
  if (!more) box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Читаю реестр…</div>';
  try {
    const d = await api('/api/miniapp/invite/optout?limit=50&offset=' + INV_OPTOUT.length);
    INV_OPTOUT = INV_OPTOUT.concat(listOf(d, 'items'));
    INV_OPTOUT_TOTAL = totalOf(d, INV_OPTOUT);
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Реестр не прочитался'), 'loadInviteOptout()');
    return;
  }
  txt('invOptoutCnt', INV_OPTOUT_TOTAL ? num(INV_OPTOUT_TOTAL) + ' '
      + plural(INV_OPTOUT_TOTAL, 'цель', 'цели', 'целей') : 'пуст');
  if (!INV_OPTOUT.length) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Реестр пуст — '
      + 'никого не исключаем.</div><div id="invOptoutCand"></div>';
    loadOptoutCandidates();
    return;
  }
  box.innerHTML = '<div class="lst">' + INV_OPTOUT.map(r =>
    '<div class="row"><div class="row-body">'
    + '<div class="row-name">' + esc(r.target) + '</div>'
    + (r.reason ? '<div class="row-val">' + esc(r.reason) + '</div>' : '')
    + '<div class="row-val" style="color:var(--hint)">добавлено ' + ago(r.created_at) + '</div>'
    + '</div><button class="btn btn-s" style="flex:0 0 auto;font-size:var(--fs-sm);padding:6px 10px" '
    + 'onclick="removeInviteOptout(\'' + escJs(r.target) + '\', this)">✖️ Убрать</button></div>').join('')
    + '</div>' + moreBtn(INV_OPTOUT.length, INV_OPTOUT_TOTAL, 'loadInviteOptout(true)')
    + '<div id="invOptoutCand"></div>';
  loadOptoutCandidates();
}

// Просьбу «больше не пишите» продукт уже замечает в переписке и считает перед
// запуском, но внести человека в реестр можно было, только открыв его
// разговор. Здесь они списком, рядом с самим реестром: тап — и он в реестре.
// Пустой список не молчит: говорит, сколько разговоров осмотрено.
async function loadOptoutCandidates() {
  const box = document.getElementById('invOptoutCand');
  if (!box) return;
  box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:10px">'
    + 'Смотрю, кто просил не писать…</div>';
  let d;
  try {
    d = await api('/api/miniapp/invite/optout/candidates');
  } catch (e) {
    box.innerHTML = errHtml(errRu(e, 'Не посмотрели, кто просил не писать'),
                            'loadOptoutCandidates()');
    return;
  }
  const items = listOf(d, 'items');
  const scanned = Number(d.scanned || 0);
  if (!items.length) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:10px">'
      + 'Среди последних ' + num(scanned) + ' '
      + plural(scanned, 'разговора', 'разговоров', 'разговоров')
      + ' просьб «больше не пишите» не нашлось.</div>';
    return;
  }
  box.innerHTML = '<div class="sec" style="margin-top:10px">Похоже, просили не писать</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 4px 6px">Осмотрены '
    + 'последние ' + num(scanned) + ' разговоров, по последней реплике. В реестре их '
    + 'нет — значит, рассылки и приглашения к ним пойдут.</div>'
    + '<div class="lst">' + items.map(function (r, i) {
      // Номера может не быть вовсе (разговор без него приходит из старых
      // записей): «ID undefined» человек читает как поломку, а не как
      // безымянного собеседника.
      const pid = Number(r.peer_user_id || 0);
      const nm = r.name || (r.username ? '@' + r.username
                : (pid ? 'ID ' + pid : 'Без имени'));
      return '<div class="row" id="invCand' + i + '"><div class="row-body">'
        + '<div class="row-name">' + esc(nm) + '</div>'
        + '<div class="row-val wrap" style="color:var(--hint)">«'
        + esc(String(r.last_text || '')) + '»</div></div>'
        + '<button class="btn btn-s" style="flex:0 0 auto;font-size:var(--fs-sm);'
        + 'padding:6px 10px" onclick="optoutCandidate(' + Number(r.peer_user_id)
        + ',' + i + ')">🚫 В реестр</button></div>';
    }).join('') + '</div>';
}

async function optoutCandidate(pid, i) {
  const row = document.getElementById('invCand' + i);
  const btn = row && row.querySelector('button');
  if (btn) { btn.disabled = true; btn.textContent = '⏳'; }
  try {
    // Та же дверь, что у ручного ввода: отдельной её заводить незачем.
    await api('/api/miniapp/invite/optout/add', {method: 'POST',
      body: JSON.stringify({targets: String(Number(pid)),
                            reason: 'просил не писать в переписке'})});
    toast('🚫 Внесён в реестр — рассылки и приглашения его обойдут');
    loadInviteOptout();
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '🚫 В реестр'; }
    toast('⚠️ ' + errRu(e, 'Не удалось внести в реестр'));
  }
}

async function addInviteOptout() {
  const ta = document.getElementById('invOptoutInput');
  const rs = document.getElementById('invOptoutReason');
  const targets = (ta && ta.value || '').trim();
  if (!targets) { toast('❗ Укажите, кого добавить'); return; }
  let d;
  try {
    d = await api('/api/miniapp/invite/optout/add', {method: 'POST',
      body: JSON.stringify({targets, reason: (rs && rs.value || '').trim() || null})});
  } catch (e) { toast(errRu(e, 'Не удалось добавить')); return; }
  // Нераспознанные строки называем: «@ник с точкой» или телефон с опечаткой в
  // реестр не попадут, и узнать об этом надо сейчас, а не из новой кампании.
  if (d.bad_count) {
    toast('⚠️ Добавлено ' + num(d.added_count) + ', не распознано: ' + (d.bad || []).join(', '));
  } else {
    toast('🚫 Добавлено в реестр: ' + num(d.added_count));
  }
  if (ta) ta.value = '';
  if (rs) rs.value = '';
  loadInviteOptout();
}

async function removeInviteOptout(target, el) {
  // Подтверждение называет объект через общую дверь confirmDelete (строка
  // реестра — её row-name); без кнопки — по самой цели.
  const ok = el
    ? await confirmDelete('Убрать из реестра «не приглашать»', el, 'После этого цель снова попадёт в будущие кампании.')
    : await askConfirm('Убрать «' + target + '» из реестра «не приглашать»?\nПосле этого цель снова попадёт в будущие кампании.');
  if (!ok) return;
  try {
    await api('/api/miniapp/invite/optout/remove', {method: 'POST',
      body: JSON.stringify({target})});
  } catch (e) { toast(errRu(e, 'Не удалось убрать')); return; }
  toast('✅ Убрано из реестра');
  loadInviteOptout();
}

// ── База согласий ───────────────────────────────────────────────────────────
// Кто дал согласие (источник, дата) и как база делится: запускавшим бота —
// ботом, остальных добавляет флот в суточных лимитах. Срок считает сервер.
// Одна функция с номером действия, а не шесть: каждое имя ленивой функции
// стоит байтов в карте первого открытия, а её бюджет общий на всё приложение.
// Разметка строится при первом открытии по той же причине.
// 0 — открыть, 1 — сводка и отчёт, 2 — загрузить базу, 3 — разослать ботом,
// 4 — остаток в инвайт флотом, 5 — согласия из подписчиков бота,
// 6 — ЛС от выбранных аккаунтов флота, 7 — выбрать все аккаунты.
// Сколько человек достанет бот — из сводки, чтобы подтверждение рассылки
// называло масштаб. null = сводки ещё не было.
var _INV_CONSENT_VIA_BOT = null;

async function invConsent(act) {
  const $ = id => document.getElementById(id);
  if (act === 0) {
    const body = $('invConsentBody');
    if (body && !body.innerHTML) body.innerHTML = '<div style=\"padding:0 14px 14px\"><div style=\"font-size:var(--fs-sm);color:var(--hint)\">Колонки: ник/ID/телефон, согласие (да/нет/дата), источник. Без колонки согласия укажите источник для всего файла. Чат для приглашения — из поля «Группа / канал» выше.</div> <input id=\"invConsentSource\" class=\"inp\" placeholder=\"Источник согласия\"> <input id=\"invConsentFile\" type=\"file\" class=\"inp\"> <button class=\"btn btn-s\" style=\"width:100%\" onclick=\"invConsent(2)\">📥 Загрузить базу</button> <button class=\"btn btn-s\" style=\"width:100%\" onclick=\"invConsent(5)\">🤖 Согласия = подписчики выбранного бота</button> <div id=\"invConsentSummary\"></div> <select id=\"invConsentBot\" class=\"sel\"></select> <textarea id=\"invConsentText\" class=\"inp\" rows=\"3\" placeholder=\"Текст приглашения\"></textarea> <button class=\"btn btn-p\" style=\"width:100%\" onclick=\"invConsent(3)\">📨 Разослать ботом</button> <button class=\"btn btn-s\" style=\"width:100%\" onclick=\"invConsent(7)\">☑️ Выбрать все аккаунты</button> <select id=\"invConsentMgr\" class=\"sel\" multiple></select> <button class=\"btn btn-p\" style=\"width:100%\" onclick=\"invConsent(6)\">👥 Разослать с выбранных аккаунтов</button> <button class=\"btn btn-s\" style=\"width:100%\" onclick=\"invConsent(4)\">👥 Остаток — в инвайт флотом</button> <div id=\"invConsentCamps\"></div></div>';
    setTimeout(() => invConsent(1), 0);
    return;
  }
  let d;
  if (act === 1) {
    const box = $('invConsentSummary');
    if (!box) return;
    try {
      d = await api('/api/miniapp/invite/consent/summary');
    } catch (e) {
      box.innerHTML = errHtml(errRu(e, 'Сводка не посчиталась'), 'invConsent(1)');
      return;
    }
    _INV_CONSENT_VIA_BOT = Number(d.via_bot) || 0;
    const f = d.fleet || {};
    box.innerHTML = '<div style="font-size:var(--fs-sm);line-height:1.6">' + esc(
      'В базе ' + num(d.total) + ': ботом ' + num(d.via_bot) + ', флотом ' + num(d.via_fleet)
      + ', отказались ' + num(d.opted_out) + '. '
      + (f.days == null ? 'Нет живых аккаунтов.' : 'Флот: ' + num(f.daily_capacity) + ' в сутки, около ' + num(f.days) + ' дн.')
      + (d.via_fleet > d.channel_cap ? ' В канал напрямую можно добавить только первых ' + d.channel_cap + '.' : '')) + '</div>';
    const mg = $('invConsentMgr');
    if (mg && !mg.options.length) {
      try {
        const a = await api('/api/miniapp/accounts?filter=active&limit=500');
        mg.innerHTML = (a.accounts || []).map(x => '<option value="' + x.id + '">' + esc(x.first_name || x.phone || ('#' + x.id)) + '</option>').join('');
      } catch (e) { /* без списка аккаунтов сводка всё равно полезна */ }
    }
    const sel = $('invConsentBot');
    if (sel && !sel.options.length) {
      try {
        const b = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
        sel.innerHTML = listOf(b, 'bots').map(x => '<option value="' + x.bot_id + '">@' + esc(x.username || x.bot_id) + '</option>').join('');
      } catch (e) { /* без списка ботов сводка всё равно полезна */ }
    }
    try {
      const c = await api('/api/miniapp/invite/consent/campaigns');
      $('invConsentCamps').innerHTML = listOf(c, 'items').map(x => '<div style="font-size:var(--fs-sm);margin-top:6px">' + esc(
        (x.chat_title || 'Чат') + ': назначено ' + num(x.recipients) + ', доставлено ' + num(x.delivered)
        + ', вступило ' + num(x.joined) + ', отписалось ' + num(x.opted_out)) + '</div>').join('');
    } catch (e) { $('invConsentCamps').innerHTML = errHtml(errRu(e, 'Отчёт не прочитался'), 'invConsent(1)'); }
    return;
  }
  if (act === 2) {
    const file = $('invConsentFile').files[0];
    if (!file) { toast('❗ Выберите файл'); return; }
    const fd = new FormData();
    fd.append('file', file);
    fd.append('source', $('invConsentSource').value.trim());
    try {
      d = await api('/api/miniapp/invite/consent/import', {method: 'POST', body: fd});
    } catch (e) { toast(errRu(e, 'База не загрузилась')); return; }
    toast('✅ В базе: ' + num(d.saved) + ', пропущено: ' + num(d.no_consent + d.unclear + d.no_source + d.bad_target));
  } else if (act === 3) {
    const chat = ($('massInviteGroup').value || '').trim();
    if (!chat) { toast('❗ Укажите группу или канал в поле выше'); return; }
    // Масштаб, а не только намерение: это ЛС живым людям, и «всем» без числа
    // не даёт отличить двадцать человек от двадцати тысяч. Число берём из
    // сводки (`via_bot` — ровно те, кого достанет бот), её ручка уже
    // посчитала; нет сводки — честно говорим, что число неизвестно.
    const _n = _INV_CONSENT_VIA_BOT;
    const _scale = _n == null ? 'из базы согласий (число уточняется)'
      : num(_n) + ' ' + plural(_n, 'человеку', 'людям', 'людям') + ' из базы согласий';
    if (_n === 0) { toast('Ботом достать некого: в базе нет его подписчиков'); return; }
    if (!await askConfirm('Разослать приглашение ' + _scale + '?\n\nСообщение уйдёт в личку от вашего бота.')) return;
    try {
      d = await api('/api/miniapp/invite/consent/campaign', {method: 'POST', body: JSON.stringify({
        chat, bot_id: $('invConsentBot').value, text: $('invConsentText').value})});
    } catch (e) { toast(errRu(e, 'Рассылка не запущена')); return; }
    toast('📨 Поставлено: ' + num(d.recipients) + ' приглашений');
  } else if (act === 5) {
    try {
      d = await api('/api/miniapp/invite/consent/import_bot', {method: 'POST', body: JSON.stringify({bot_id: $('invConsentBot').value})});
    } catch (e) { toast(errRu(e, 'Не получилось')); return; }
    toast('✅ Согласия из @' + d.bot + ': ' + num(d.saved));
  } else if (act === 7) {
    for (const o of $('invConsentMgr').options) o.selected = true;
    return;
  } else if (act === 6) {
    const chat = ($('massInviteGroup').value || '').trim();
    const ids = Array.from($('invConsentMgr').selectedOptions).map(o => o.value);
    if (!chat || !ids.length) { toast('❗ Укажите группу выше и выберите аккаунты'); return; }
    if (!await askConfirm('Разослать приглашение в ЛС с выбранных аккаунтов флота (' + ids.length + ')? Темп — по суточным лимитам ЛС каждого.')) return;
    try {
      d = await api('/api/miniapp/invite/consent/manager', {method: 'POST', body: JSON.stringify({
        chat, bot_id: $('invConsentBot').value, manager_ids: ids, text: $('invConsentText').value})});
    } catch (e) { toast(errRu(e, 'Рассылка не запущена')); return; }
    const f = d.forecast || {};
    toast('👤 В очереди ' + num(d.recipients) + ', ~' + num(f.per_day) + ' в день' + (f.days ? ', дней: ' + num(f.days) : '')
      + (d.no_username ? '. Без @ника (только бот): ' + num(d.no_username) : ''));
  } else if (act === 4) {
    try { d = await api('/api/miniapp/invite/consent/fleet'); } catch (e) { toast(errRu(e, 'Список не получен')); return; }
    if (!d.total) { toast('Флоту добавлять некого'); return; }
    $('massInviteSrc').value = 'import_list';
    massInviteSrcToggle();
    $('massInviteImport').value = d.targets.join('\n');
    massInviteListPreview();
    toast('👥 В список инвайта: ' + num(d.total));
    return;
  }
  invConsent(1);
}

// Быстрое действие с экрана канала: тот же запуск, что и обычный «Массовый
// инвайт», только группа уже подставлена — не нужно искать канал заново.
async function openMassInviteForChannel(chId) {
  const c = CUR_CHANNELS.find(x=>x.channel_id==chId);
  await openMassInvite();  // сбрасывает поля — заполняем ПОСЛЕ
  const g = document.getElementById('massInviteGroup');
  // Подставляем ПРИГОДНОЕ для инвайта: @username, иначе инвайт-ссылку. Голый
  // числовой id инвайту бесполезен (его не разрезолвить) — именно из-за него
  // в поле появлялись «цифры». Ссылку берём с бэка (у приватных/без @).
  let ref = (c && c.username) ? '@'+c.username : '';
  if (g) g.value = ref || 'Получаю ссылку…';
  if (!ref) {
    try {
      const r = await api('/api/miniapp/channel/'+chId+'/invite_link');
      if (r && r.invite_link) ref = r.invite_link;
    } catch(_) {}
    // Последний фолбэк — id в формате -100…, который аккаунт-админ разрешает.
    if (!ref) ref = '-100' + String(chId).replace(/^-?100/, '');
    if (g) g.value = ref;
  }
  checkInviteRights();
  // Канал из своего списка — сразу показываем готовность флота: кто в канале,
  // кто админ, кому нужно вступить. Раньше она шла только по кнопке, и экран
  // выглядел так, будто флот не виден вовсе.
  loadFleetReadiness();
  toast(ref.startsWith('@')||ref.startsWith('http')
    ? '🎯 Канал подставлен — выберите источник аудитории и запустите'
    : '🎯 Канал подставлен по ID (у него нет @ и ссылки) — проверьте права аккаунта');
}

// Проверка прав ДО запуска: есть ли аккаунт-админ целевого чата, способный
// раздать право приглашать. Живой Telegram-вызов → только по blur поля группы.
let _rightsT = null;
function checkInviteRights() {
  const g = document.getElementById('massInviteGroup');
  const el = document.getElementById('massInviteRights');
  if (!g || !el) return;
  const group = g.value.trim();
  if (!group) { el.innerHTML=''; return; }
  clearTimeout(_rightsT);
  el.innerHTML = '<span style="color:var(--hint)">Проверяю права в чате…</span>';
  _rightsT = setTimeout(async () => {
    try {
      // Отмеченные аккаунты уходят в проверку первыми: живьём проверяется
      // горсть, и без подсказки владельца его аккаунт-админ мог в неё не попасть.
      const _tk = [...document.querySelectorAll('#massInviteAccsWrap input[type=checkbox]:checked')]
        .map(c=>parseInt(c.value)).filter(n=>!isNaN(n));
      const d = await api('/api/miniapp/invite/rights_check?group=' + encodeURIComponent(group)
        + (_tk.length ? '&account_ids=' + _tk.join(',') : ''));
      const _sc = d.scanned || d.usable || 0, _fl = d.fleet || _sc;
      const _ofAll = _fl > _sc ? ` из ${num(_fl)}` : '';
      const _pickHint = _fl > _sc
        ? ' Проверены не все: отметьте ниже аккаунт, который админ этого чата, и проверка пойдёт с него.'
        : '';
      const box = (bg, col, html) => `<div style="padding:7px 9px;background:${bg};border-left:3px solid ${col};border-radius:8px;line-height:1.4">${html}</div>`;
      if (d.has_promoter) {
        el.innerHTML = box('rgba(52,211,153,.10)', 'var(--green)',
          `<span style="color:var(--green)">✓ Есть аккаунт-админ${d.promoter_label?' ('+esc(d.promoter_label)+')':''}</span> — право приглашать раздастся остальным автоматически.`
          + `<div style="margin-top:6px"><button class="btn btn-p" style="padding:5px 10px;font-size:var(--fs-sm)" onclick="massInviteGrantAdmin()">🛡 Выдать право приглашать всем сейчас</button></div>`);
      } else if (d.has_inviter) {
        el.innerHTML = box('rgba(251,191,36,.10)', 'var(--orange)',
          `⚠️ Есть аккаунт с правом приглашать, но нет админа с правом «Назначать администраторов» — остальные инвайтеры право <b>не получат</b>. Сделайте один аккаунт админом чата с этим правом, чтобы работал весь флот.`);
      } else if (!d.usable) {
        el.innerHTML = box('rgba(248,113,113,.10)', 'var(--red)', '⚠️ Нет доступных аккаунтов для проверки.');
      } else if (!d.checked) {
        // Ни один аккаунт не ответил о правах: не в чате или не подключился.
        // Это НЕ «админа нет» — проверить было некому.
        el.innerHTML = box('rgba(251,191,36,.10)', 'var(--orange)',
          `⚠️ Права проверить не удалось: ни один из ${num(_sc)}${_ofAll} проверенных аккаунтов не состоит в чате или не подключился. Нажмите «Вступить всеми», затем проверьте готовность флота.`);
      } else {
        el.innerHTML = box('rgba(248,113,113,.10)', 'var(--red)',
          `⚠️ Среди проверенных аккаунтов (${num(_sc)}${_ofAll}) нет админа этого чата. Инвайтеры <b>вступят, но не смогут приглашать</b>. Сделайте один свой аккаунт админом чата с правом «Назначать администраторов» и включите его в операцию.${_pickHint}`);
      }
    } catch (e) {
      // Пустота здесь обходилась дороже всего: владелец читал её как
      // «права в порядке» и запускал инвайт флотом без админа — аккаунты
      // вступают, приглашать не могут, а Telegram видит заход толпы.
      // Запуску не мешаем (проверка не предохранитель), но молчать нельзя.
      el.innerHTML = '<div style="padding:7px 9px;background:rgba(251,191,36,.10);'
        + 'border-left:3px solid var(--orange);border-radius:8px;line-height:1.4">'
        + '⚠️ Права в чате проверить не удалось: ' + esc(errRu(e, 'ответ не пришёл'))
        + '. Запуск не заблокирован, но админа среди инвайтеров никто не '
        + 'подтвердил. <button class="btn btn-s" onclick="checkInviteRights()">'
        + 'Проверить снова</button></div>';
    }
  }, 400);
}
