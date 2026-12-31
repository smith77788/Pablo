'use strict';
/* Контакты: связанные устройства, код Infragram и секретное слово, сводка, группы контактов, умные теги, облако, напоминания.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Связанные устройства ────────────────────────────────────────
// Вне Telegram вход в мини-апп идёт по коду связывания из бота, и браузер
// запоминается надолго. Посмотреть, что связано, и отозвать лишнее было
// нечем: маршруты есть, экрана не было.
// Входы владельца (services/owner_sessions): кто вошёл в Infragram, с какого
// устройства и откуда. Чужой вход завершается здесь же; о входе с нового
// устройства приходит сообщение в бот.
function ownSessHtml(s) {
  if (s && s.unavailable) return '<div class="sec">Входы в Infragram</div><div style="padding:12px">Не удалось проверить входы. <button class="btn btn-o" onclick="openDevices()">Повторить</button></div>';
  const list = (s && s.sessions) || [];
  const live = list.filter(x => !x.revoked);
  const others = live.filter(x => !x.current);
  let html = `<div class="sec" style="margin-top:4px">Входы в Infragram</div>
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;padding:0 2px 8px">
      Каждое устройство, с которого открывали Infragram. Если видите незнакомое — завершите его.
      О входе с нового устройства приходит сообщение в бот.
    </div>`;
  if (!list.length) return html + empty('🔐','Входов пока нет','Они появятся после следующего открытия приложения');
  html += '<div class="lst">';
  list.forEach(x => {
    const where = [x.country, x.ip].filter(Boolean).join(' · ');
    const when = x.revoked ? 'завершён' : (x.current ? 'это устройство' : (x.last_seen_at ? 'был ' + ago(x.last_seen_at) : ''));
    html += `<div class="li">
      <div class="ava" style="background:${x.revoked?'var(--sep)':(x.current?'var(--bg-green-16)':'rgba(96,165,250,.15)')}">${x.revoked?'🚫':(x.current?'🟢':'📱')}</div>
      <div class="li-body">
        <div class="li-name">${esc(x.label)}${x.current?' <span class="badge b-gr">это вы</span>':''}</div>
        <div class="li-sub">${esc(x.kind_ru)}${where?' · '+esc(where):''}</div>
        <div class="li-sub">${esc(when)}${x.created_at?' · вход '+ago(x.created_at):''}</div>
      </div>
      ${(x.revoked||x.current) ? '' : `<div class="li-right"><button class="btn btn-d" style="font-size:var(--fs-xs)" onclick="ownSessRevoke(${Number(x.id)})">Завершить</button></div>`}
    </div>`;
  });
  html += '</div>';
  if (list.length >= Number(s.limit||50)) {
    html += `<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">Показаны последние ${Number(s.limit||50)} входов.</div>`;
  }
  if (others.length) {
    html += `<div class="actions" style="padding:10px 0 4px"><button class="btn btn-o" style="width:100%" onclick="ownSessRevokeOthers()">🚪 Завершить все входы, кроме этого (${others.length})</button></div>`;
  }
  return html;
}

// ── Код Infragram: вторая стена перед сливом данных (services/owner_guard) ───
// Блок на экране «Мои входы»: поставить/сменить/снять код. Когда код стоит,
// опасные действия (экспорт сессии, показ паролей 2FA, удаление) спрашивают
// его — это делает сам api() на ответе need_pin, см. askOwnerPin ниже.
function ownGuardHtml(g) {
  g = g || {};
  if (g.has_pin) {
    return `<div class="card" style="margin-bottom:14px;padding:14px 16px">
      <div style="font-weight:600;font-size:var(--fs-base)">🔑 Код Infragram включён</div>
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin:6px 0 10px">
        Код спрашивается перед сливом данных: экспортом сессии, показом паролей 2FA,
        удалением. ${g.locked ? '<b style="color:var(--red)">Ввод временно заблокирован после ошибок.</b>' : ''}
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-s" style="flex:1" onclick="ownGuardChange()">Сменить код</button>
        <button class="btn btn-d" style="flex:1" onclick="ownGuardRemove()">Снять код</button>
      </div></div>`;
  }
  return `<div class="card" style="margin-bottom:14px;padding:14px 16px">
    <div style="font-weight:600;font-size:var(--fs-base)">🔑 Код Infragram выключен</div>
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin:6px 0 10px">
      Вход подтверждает только Telegram. Код — ваша вторая стена: его спросят перед
      сливом данных, даже если кто-то открыл ваш Telegram. По желанию.
    </div>
    <button class="btn btn-p" style="width:100%" onclick="ownGuardSet()">Поставить код</button></div>`;
}

async function ownGuardSet() {
  const pin = await askPrompt('Новый код Infragram', {type:'number', placeholder:'4–8 цифр'});
  if (pin == null) return;
  const pin2 = await askPrompt('Повторите код', {type:'number', placeholder:'ещё раз'});
  if (pin2 == null) return;
  if (String(pin).trim() !== String(pin2).trim()) { toast('⚠️ Коды не совпали'); return; }
  try {
    await api('/api/miniapp/owner/guard/set', {method:'POST', body:JSON.stringify({pin:String(pin).trim()})});
    toast('🔑 Код поставлен'); openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

async function ownGuardChange() {
  const cur = await askPrompt('Текущий код', {type:'number'});
  if (cur == null) return;
  const pin = await askPrompt('Новый код', {type:'number', placeholder:'4–8 цифр'});
  if (pin == null) return;
  try {
    await api('/api/miniapp/owner/guard/set', {method:'POST',
      body:JSON.stringify({current:String(cur).trim(), pin:String(pin).trim()})});
    toast('🔑 Код сменён'); openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

async function ownGuardRemove() {
  if (!await askConfirm('Снять код Infragram? Опасные действия перестанут спрашивать код.')) return;
  const cur = await askPrompt('Текущий код', {type:'number'});
  if (cur == null) return;
  try {
    await api('/api/miniapp/owner/guard/remove', {method:'POST',
      body:JSON.stringify({current:String(cur).trim()})});
    toast('Код снят'); openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

async function ownSessRevoke(id) {
  if (!await askConfirm('Завершить этот вход? Устройство потеряет доступ к Infragram.\n\nЕсли вход был через Telegram, а устройство не ваше, — кто-то открыл ваш Telegram: завершите чужие сеансы и там (Настройки → Устройства).')) return;
  try {
    await api('/api/miniapp/owner/sessions/revoke', {method:'POST', body:JSON.stringify({id})});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('🚪 Вход завершён');
    loadAccOwnerSessions();
    openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось завершить вход')); }
}

async function ownSessRevokeOthers() {
  if (!await askConfirm('Завершить все входы в Infragram, кроме этого устройства?')) return;
  try {
    const r = await api('/api/miniapp/owner/sessions/revoke', {method:'POST', body:JSON.stringify({others:true})});
    tg.HapticFeedback?.notificationOccurred('success');
    toast('🚪 Завершено входов: ' + Number(r.revoked||0));
    loadAccOwnerSessions();
    openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось завершить входы')); }
}

// ── Секретное слово против фишинга (services/owner_safeword) ────
// Слово владельца, которое показывает КАЖДАЯ наша тревога. Сообщение без него —
// подделка. Блок на экране «Мои входы»: задать/сменить/снять.
function ownSafewordHtml(w) {
  const phrase = (w && w.phrase) || '';
  if (phrase) {
    return `<div class="card" style="margin-bottom:14px;padding:14px 16px">
      <div style="font-weight:600;font-size:var(--fs-base)">🛟 Секретное слово задано</div>
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin:6px 0 8px">
        Его показывает каждая наша тревога. Сообщение «от Infragram» без этого слова —
        подделка, по ссылкам из него не переходите.
      </div>
      <div style="font-size:var(--fs-lg);font-weight:700;padding:8px 12px;background:var(--bg3);border-radius:var(--radius);margin-bottom:10px">${esc(phrase)}</div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-s" style="flex:1" onclick="ownSafewordSet()">Сменить</button>
        <button class="btn btn-d" style="flex:1" onclick="ownSafewordClear()">Снять</button>
      </div></div>`;
  }
  return `<div class="card" style="margin-bottom:14px;padding:14px 16px">
    <div style="font-weight:600;font-size:var(--fs-base)">🛟 Секретное слово против фишинга</div>
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin:6px 0 10px">
      Задайте короткую фразу, которую знаете только вы. Её покажет каждая наша
      тревога — и вы сразу отличите настоящее сообщение от поддельного. По желанию.
    </div>
    <button class="btn btn-p" style="width:100%" onclick="ownSafewordSet()">Задать слово</button></div>`;
}

async function ownSafewordSet() {
  const v = await askPrompt('Секретное слово', {placeholder:'2–48 символов', value:''});
  if (v == null) return;
  const phrase = String(v).trim();
  if (!phrase) { toast('⚠️ Пустое слово'); return; }
  try {
    await api('/api/miniapp/owner/safeword', {method:'POST', body:JSON.stringify({phrase})});
    toast('🛟 Слово сохранено'); openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

async function ownSafewordClear() {
  if (!await askConfirm('Снять секретное слово? Тревоги перестанут его показывать.')) return;
  try {
    await api('/api/miniapp/owner/safeword', {method:'POST', body:JSON.stringify({phrase:''})});
    toast('Слово снято'); openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Не удалось')); }
}

// Опасная ручка требует код Infragram, а он ещё не задан (запись пароля
// 2FA, выгрузка сессии и tdata, код входа). Раньше человек упирался в текст
// ошибки и сам искал раздел; теперь api() предлагает сразу открыть «Мои
// входы», где код ставится. Отказ оставляет ошибку на месте, как раньше.
// Живёт рядом с openDevices, а не в index.html: монолит только худеет.
async function pinSetupError(msg) {
  const e = new Error(msg); e.need_pin_setup = true;
  if (await askConfirm(msg + '\n\nОткрыть «Мои входы»?')) { e.cancelled = true; closeAllModals(); openDevices(); }
  return e;
}

async function openDevices() {
  push('s-devices');
  txt('devBody', '<div style="padding:4px 0" id="ownerTelegramGuard"></div><div id="devPanelBody"><div class="spin-wrap"><div class="spin"></div></div></div>');
  loadOwnerTelegramGuard();
  try {
    const [d, s, g, w] = await Promise.all([
      api('/api/miniapp/devices'),
      api('/api/miniapp/owner/sessions').catch(() => ({unavailable: true})),
      api('/api/miniapp/owner/guard').catch(() => ({has_pin: false})),
      api('/api/miniapp/owner/safeword').catch(() => ({phrase: ''})),
    ]);
    const rows = d.devices || [];
    let html = `<div style="padding:12px 16px">` + ownGuardHtml(g) + ownSafewordHtml(w) + ownSessHtml(s) + `
      <div class="sec" style="margin-top:14px">Связанные браузеры</div>
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin-bottom:10px">
        Это браузеры, которым вы разрешили вход по коду из бота. Внутри Telegram
        связывание не нужно, поэтому здесь его и не видно. Отзыв действует сразу:
        устройство больше не обменяет свой ключ на доступ.
      </div>`;
    const live = rows.filter(r => !r.revoked);
    if (!rows.length) {
      html += empty('💻','Связанных устройств нет','Вход только из Telegram — это нормально');
    } else {
      html += '<div class="lst">';
      rows.forEach(r => {
        const when = r.last_seen_at ? 'был ' + ago(r.last_seen_at)
                   : (r.paired_at ? 'связан ' + ago(r.paired_at) : '');
        html += `<div class="li">
          <div class="ava" style="background:${r.revoked?'var(--sep)':'rgba(96,165,250,.15)'}">${r.revoked?'🚫':'💻'}</div>
          <div class="li-body">
            <div class="li-name">${esc(r.label || 'Устройство')}</div>
            <div class="li-sub">${r.revoked ? 'отозвано' : esc(when)}</div>
          </div>
          ${r.revoked ? '' : `<div class="li-right"><button class="btn btn-s" style="font-size:var(--fs-xs)" onclick="revokeDevice(${Number(r.id)})">Отозвать</button></div>`}
        </div>`;
      });
      html += '</div>';
      // Сервер отдаёт последние 50. Молчать об этом нельзя: список выглядел бы
      // полным.
      if (rows.length >= 50) {
        html += `<div style="font-size:var(--fs-sm);color:var(--hint);padding:8px 2px">Показаны последние 50 записей.</div>`;
      }
      if (!live.length) {
        html += `<div style="font-size:var(--fs-md);color:var(--hint);padding:8px 2px">Действующих устройств нет — все отозваны.</div>`;
      }
    }
    html += '</div>';
    txt('devPanelBody', html);
  } catch(e) { txt('devPanelBody', errHtml(errRu(e), 'openDevices()')); }
}

async function revokeDevice(id) {
  if (!await askConfirm('Отозвать доступ этому устройству?\n\nЕсли это браузер, в котором вы сейчас, придётся войти заново по новому коду из бота (/pair).')) return;
  try {
    const r = await api('/api/miniapp/devices/revoke', {method:'POST', body:JSON.stringify({id})});
    toast(r.ok ? 'Доступ отозван' : 'Это устройство уже было отозвано');
    loadAccOwnerSessions();
    openDevices();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Сводка: цифры за сутки и ряды по дням ───────────────────────
function dashSetMetric(m, el) {
  DASH_METRIC = m;
  saveFormPrefs('dash', {metric: m});
  document.querySelectorAll('#dashMetricChips .chip').forEach(c=>c.classList.remove('on'));
  if (el) el.classList.add('on');
  loadDashboardSeries();
}

function dashSetDays(n, el) {
  DASH_DAYS = n;
  saveFormPrefs('dash', {days: n});
  document.querySelectorAll('#dashDayChips .chip').forEach(c=>c.classList.remove('on'));
  if (el) el.classList.add('on');
  loadDashboardSeries();
}

// ── Группы контактов ────────────────────────────────────────────
async function openContactGroups() {
  push('s-contactgroups');
  txt('cgBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/groups');
    const groups = d.groups || [];
    CONTACT_GROUPS = groups;
    let html = `<div style="padding:12px 16px">
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin-bottom:10px">
        Группа — ваша папка контактов. Состав набирается в списке контактов:
        включите выбор, отметьте нужных и нажмите «📁 В группу».
      </div>
      <button class="btn btn-p" style="width:100%;margin-bottom:10px" onclick="cgCreate()">➕ Новая группа</button>`;
    if (!groups.length) {
      html += empty('📁','Групп пока нет','Заведите первую — например «Клиенты» или «Партнёры»');
    } else {
      html += '<div class="lst">';
      groups.forEach(g => {
        const cnt = Number(g.member_count || 0);
        html += `<div class="li">
          <div class="li-body" onclick="cgOpenContacts(${Number(g.id)},'${escJs(String(g.name||''))}')" role="button" tabindex="0">
            <div class="li-name">${g.color?`<span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:${esc(g.color)};margin-right:6px"></span>`:''}${esc(g.name||'Без названия')}</div>
            <div class="li-sub">${cnt ? 'Контактов: '+num(cnt) : 'пусто'}</div>
          </div>
          <div class="li-right" style="display:flex;gap:8px;align-items:center">
            <span class="icon-tap" onclick="event.stopPropagation();cgRename(${Number(g.id)},'${escJs(String(g.name||''))}')" role="button" tabindex="0" aria-label="Переименовать группу" title="Переименовать">✏️</span>
            <span class="icon-tap" onclick="event.stopPropagation();cgDelete(${Number(g.id)},this)" role="button" tabindex="0" aria-label="Удалить группу" title="Удалить">🗑</span>
          </div>
        </div>`;
      });
      html += '</div>';
    }
    html += '</div>';
    txt('cgBody', html);
  } catch(e) { txt('cgBody', errHtml(errRu(e), 'openContactGroups()')); }
}

async function cgCreate() {
  const name = await askPrompt('Название группы', {placeholder:'например, Клиенты'});
  if (!name || !name.trim()) return;
  try {
    await api('/api/miniapp/uch/groups', {method:'POST', body:JSON.stringify({name:name.trim()})});
    toast('✅ Группа создана');
    openContactGroups();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function cgRename(id, cur) {
  const name = await askPrompt('Новое название', {value: cur, placeholder:'название группы'});
  if (!name || !name.trim() || name.trim() === cur) return;
  try {
    await api('/api/miniapp/uch/groups/'+id, {method:'PUT', body:JSON.stringify({name:name.trim()})});
    toast('✅ Переименовано');
    openContactGroups();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function cgDelete(id, el) {
  if (!await confirmDelete('Удалить группу', el, 'Контакты останутся на месте — исчезнет только папка.')) return;
  try {
    await api('/api/miniapp/uch/groups/'+id, {method:'DELETE'});
    toast('🗑 Группа удалена');
    if (CONTACT_GROUP && CONTACT_GROUP.id === id) { CONTACT_GROUP = null; }
    openContactGroups();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Открыть список контактов, отфильтрованный по группе. Фильтр виден полосой
// над списком — молчаливый фильтр читается как «контактов стало меньше».
function cgOpenContacts(id, name) {
  CONTACT_GROUP = {id, name};
  CONTACT_ACCOUNT = null;
  back();                     // уходим с экрана групп
  openContacts();             // тот же вход, что и из плиток
}

function cgClearGroup() {
  CONTACT_GROUP = null;
  CONTACT_ACCOUNT = null;
  cgRenderBanner();
  loadContacts();
}

// Отправить выбранные контакты в группу.
async function bulkGroupSelected() {
  if (!CONTACT_SELECTED.size) { toast('❗ Сначала отметьте контакты'); return; }
  let groups = CONTACT_GROUPS;
  try {
    const d = await api('/api/miniapp/uch/groups');
    groups = d.groups || [];
    CONTACT_GROUPS = groups;
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); return; }
  if (!groups.length) {
    toast('⚠️ Групп ещё нет — создайте первую');
    openContactGroups();
    return;
  }
  const pick = await askChoice('В какую группу?', groups.map(g => ({
    value: String(g.id),
    label: (g.name||'Без названия') + ' · ' + num(Number(g.member_count||0)),
  })));
  if (!pick) return;
  try {
    const r = await api('/api/miniapp/uch/bulk/group', {method:'POST',
      body:JSON.stringify({contact_ids:[...CONTACT_SELECTED], group_id:Number(pick), action:'add'})});
    const added = Number(r.added||0);
    // Ноль — не ошибка: значит все выбранные уже были в группе. Молчать об
    // этом нельзя, иначе кажется, что кнопка не сработала.
    toast(added ? `📁 Добавлено: ${added}` : 'Все выбранные уже были в этой группе');
    CONTACT_SELECTED.clear(); CONTACT_SELECT_MODE = false;
    document.getElementById('contactBulkBar').style.display = 'none';
    loadContacts();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Ещё массовые действия. Отдельной кнопкой на каждое панель бы не выдержала:
// на 360px помещается пять-шесть, а сервер умеет вдвое больше.
async function bulkMoreSelected() {
  if (!CONTACT_SELECTED.size) { toast('❗ Сначала отметьте контакты'); return; }
  const n = CONTACT_SELECTED.size;
  const opts = [
    {value:'untag',   label:'🏷 Снять тег',        sub:'убрать один тег у отмеченных'},
    {value:'imp',     label:'❗ Важность',          sub:'обычный, важный, ключевой'},
    {value:'rating',  label:'⭐ Оценка',            sub:'от 1 до 5, или снять'},
    {value:'ungroup', label:'📁 Убрать из группы',  sub:'состав группы, сами контакты останутся'},
    {value:'export',  label:'📤 Выгрузить',          sub:'файл только с отмеченными'},
  ];
  const pick = await askChoice(`Что сделать с ${n} ${plural(n,'контактом','контактами','контактами')}?`, opts);
  if (!pick) return;
  if (pick === 'untag')   return bulkUntagSelected();
  if (pick === 'imp')     return bulkImportanceSelected();
  if (pick === 'rating')  return bulkRatingSelected();
  if (pick === 'ungroup') return bulkUngroupSelected();
  if (pick === 'export')  return bulkExportSelected();
}

// Выгрузить ТОЛЬКО отмеченных. Раньше экспорт умел «все контакты», и отобрать
// нужных можно было лишь вручную в уже скачанном файле.
async function bulkExportSelected() {
  const fmt = await askChoice('В каком формате?', [
    {value:'csv',  label:'📄 CSV',     sub:'таблица: Excel, Google Sheets'},
    {value:'vcf',  label:'📇 VCF',     sub:'визитки: телефонная книга'},
    {value:'json', label:'{ } JSON',   sub:'для переноса и скриптов'},
  ]);
  if (!fmt) return;
  uchExportSelected(fmt);
}

// Итог массового действия: снять выбор и перечитать список. Ноль изменённых —
// не ошибка, но и не молчание: значит у отмеченных уже было это значение.
function _bulkDone(changed, okMsg, nothingMsg) {
  toast(changed ? okMsg.replace('{n}', num(changed)) : nothingMsg);
  CONTACT_SELECTED.clear(); CONTACT_SELECT_MODE = false;
  const bar = document.getElementById('contactBulkBar');
  if (bar) bar.style.display = 'none';
  loadContacts();
}

async function submitUchBulkField(path, payload) {
  const ids = Array.from(new Set(payload.contact_ids)).sort();
  if (!ids.length) return {updated:0, unchanged:0, unavailable:0};
  const planned = {...payload,contact_ids:ids};
  const intent = JSON.stringify([path,planned]);
  let key = UCH_BULK_PENDING.get(intent);
  let receiptOnly = false;
  if (key) {
    const choice = await askChoice('Ответ на предыдущую правку не получен', [
      {value:'check',label:'Проверить прошлый результат',sub:'Не выполнять правку заново'},
      {value:'new',label:'Выполнить как новую правку',sub:'Может изменить более свежие значения'}
    ]);
    if (choice !== 'check' && choice !== 'new') return null;
    if (choice === 'new') key = null;
    else receiptOnly = true;
  }
  if (!key) {
    if (typeof crypto === 'undefined' || typeof crypto.randomUUID !== 'function')
      throw new Error('Обновите Telegram: безопасный ключ повтора недоступен');
    if (!UCH_BULK_PENDING.has(intent) && UCH_BULK_PENDING.size >= 30)
      throw new Error('Слишком много незавершённых правок. Сначала проверьте их результат.');
    key = crypto.randomUUID();
    UCH_BULK_PENDING.set(intent,key);
  }
  try {
    const result = await api(path, {method:'POST',body:JSON.stringify({...planned,request_id:key,receipt_only:receiptOnly})});
    if (UCH_BULK_PENDING.get(intent) === key) UCH_BULK_PENDING.delete(intent);
    return result;
  } catch (e) {
    // The server may have committed before the connection dropped. Keep
    // the same key for an explicit receipt lookup within this session.
    if ([400,401,403,409].includes(e?.status) && UCH_BULK_PENDING.get(intent) === key)
      UCH_BULK_PENDING.delete(intent);
    throw e;
  }
}

function _uchBulkFieldDone(result) {
  const updated = Number(result.updated || 0);
  const unchanged = Number(result.unchanged || 0);
  const unavailable = Number(result.unavailable || 0);
  const parts = ['Изменено: '+num(updated)];
  if (unchanged) parts.push('уже так: '+num(unchanged));
  if (unavailable) parts.push('недоступно: '+num(unavailable));
  const summary = (result.replayed ? 'Прошлый результат, без новой записи. ' : '')+parts.join(' · ');
  _bulkDone(updated, summary, summary);
}

async function bulkUntagSelected() {
  const tag = await askPrompt('Какой тег снять?', {placeholder:'название тега'});
  if (!tag || !tag.trim()) return;
  try {
    const r = await api('/api/miniapp/uch/bulk/untag', {method:'POST',
      body:JSON.stringify({contact_ids:[...CONTACT_SELECTED], tag: tag.trim()})});
    _bulkDone(Number(r.updated||0), '🏷 Тег снят у {n}', 'Ни у кого из отмеченных этого тега не было');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function bulkImportanceSelected() {
  const lvl = await askChoice('Какая важность?', CONTACT_IMPORTANCE);
  if (lvl === null) return;
  try {
    const r = await submitUchBulkField('/api/miniapp/uch/bulk/importance', {contact_ids:[...CONTACT_SELECTED], level: Number(lvl)});
    if (!r) return;
    _uchBulkFieldDone(r);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function bulkRatingSelected() {
  const opts = [{value:'0', label:'Снять оценку', sub:'без оценки'}];
  for (let i = 1; i <= 5; i++) opts.push({value:String(i), label:'⭐'.repeat(i)});
  const r0 = await askChoice('Какую оценку поставить?', opts);
  if (r0 === null) return;
  try {
    const r = await submitUchBulkField('/api/miniapp/uch/bulk/rating', {contact_ids:[...CONTACT_SELECTED], rating: Number(r0)});
    if (!r) return;
    _uchBulkFieldDone(r);
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function bulkUngroupSelected() {
  let groups = [];
  try { groups = (await api('/api/miniapp/uch/groups')).groups || []; }
  catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); return; }
  if (!groups.length) { toast('⚠️ Групп ещё нет'); return; }
  const gid = await askChoice('Из какой группы убрать?', groups.map(g => ({
    value: String(g.id),
    label: (g.name||'Без названия'),
    sub: 'Контактов: ' + num(Number(g.member_count||0)),
  })));
  if (!gid) return;
  try {
    const r = await api('/api/miniapp/uch/bulk/group', {method:'POST',
      body:JSON.stringify({contact_ids:[...CONTACT_SELECTED], group_id:Number(gid), action:'remove'})});
    _bulkDone(Number(r.removed||0), '📁 Убрано из группы: {n}', 'Никого из отмеченных в этой группе не было');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Умные теги: правила и метки ─────────────────────────────────
function stTagName(tag) { return ST_TAG_RU[tag] || tag; }

function stCondText(c) {
  if (!c || !c.field) return 'условие не задано';
  const f = ST_FIELDS[c.field];
  const fname = f ? f.t : c.field;
  const op = c.op || '';
  if (op === 'not_empty') return fname + ' — заполнено';
  // «Premium равно да» читается коряво; у флага пишем просто «Premium — да».
  if (f && f.kind === 'bool' && (op === 'eq' || op === 'neq')) {
    const yes = (op === 'eq') === (c.value === true);
    return fname + ' — ' + (yes ? 'да' : 'нет');
  }
  const v = (c.value === undefined || c.value === null) ? '' : c.value;
  return fname + ' ' + (ST_OPS[op] || op) + ' ' + v;
}

function stToggleForm() { ST_FORM_OPEN = !ST_FORM_OPEN; openUchSmartTags(); }

async function openUchSmartTags() {
  push('s-uchsmarttags');
  txt('stBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const [rd, td] = await Promise.all([
      api('/api/miniapp/uch/smart-tags/rules'),
      api('/api/miniapp/uch/smart-tags'),
    ]);
    const rules = rd.rules || [];
    const tags = td.tags || [];
    const custom = rules.filter(r => r.source !== 'builtin');
    const builtin = rules.filter(r => r.source === 'builtin');

    let html = `<div style="padding:12px 16px">
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin-bottom:10px">
        Правило само вешает метку на контакт, который под него подходит. Метки
        никуда не отправляются — по ним удобно фильтровать и собирать сегменты.
        Изменения применяются кнопкой «⚡ Применить» вверху.
      </div>`;

    html += `<div class="sec">Свои правила${custom.length?' · '+custom.length:''}</div>`;
    if (!custom.length) {
      html += `<div class="empty-inline">Пока пусто — заведите первое ниже</div>`;
    } else {
      html += '<div class="lst" style="margin-top:6px">';
      custom.forEach(r => {
        const on = r.is_active !== false;
        html += `<div class="li">
          <div class="li-body">
            <div class="li-name">${esc(r.name||'Без названия')} ${on?'':'<span style="font-size:var(--fs-xs);color:var(--hint)">· выключено</span>'}</div>
            <div class="li-sub">${esc(stCondText(r.conditions))} → метка «${esc(stTagName(r.tag))}»</div>
          </div>
          <div class="li-right" style="display:flex;gap:6px;align-items:center">
            <button class="btn btn-s icon-tap" style="font-size:var(--fs-xs)" onclick="stToggleRule(${Number(r.id)})">${on?'Выключить':'Включить'}</button>
            <span class="icon-tap" onclick="stDeleteRule(${Number(r.id)},this)" role="button" tabindex="0" aria-label="Удалить правило" title="Удалить">🗑</span>
          </div>
        </div>`;
      });
      html += '</div>';
    }

    if (ST_FORM_OPEN) {
      html += `<div class="lst" style="margin-top:10px;padding:12px">
        <div style="font-size:var(--fs-md);font-weight:600;margin-bottom:8px">Новое правило</div>
        <input class="inp" id="stName" placeholder="Название, например «Клиенты с компанией»" style="margin-bottom:6px">
        <input class="inp" id="stTag" placeholder="Метка, например «клиент»" style="margin-bottom:6px">
        <select class="inp" id="stField" onchange="stFormSync()" style="margin-bottom:6px">
          ${Object.keys(ST_FIELDS).map(k=>`<option value="${k}">${esc(ST_FIELDS[k].t)}</option>`).join('')}
        </select>
        <select class="inp" id="stOp" onchange="stFormSync()" style="margin-bottom:6px">
          ${Object.keys(ST_OPS).map(k=>`<option value="${k}">${esc(ST_OPS[k])}</option>`).join('')}
        </select>
        <div id="stValWrap" style="margin-bottom:8px"></div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-p" style="flex:1" onclick="stCreateRule()">Сохранить</button>
          <button class="btn btn-s" onclick="stToggleForm()">Отмена</button>
        </div>
      </div>`;
    } else {
      html += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="stToggleForm()">➕ Своё правило</button>`;
    }

    html += `<div class="sec" style="margin-top:16px">Встроенные правила · ${builtin.length}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint);padding:2px 0 6px">Работают всегда, удалить их нельзя.</div>
      <div class="lst">`;
    builtin.forEach(r => {
      html += `<div class="li"><div class="li-body">
        <div class="li-name">${esc(r.name)}</div>
        <div class="li-sub">${esc(stCondText(r.conditions))} → метка «${esc(stTagName(r.tag))}»</div>
      </div></div>`;
    });
    html += '</div>';

    html += `<div class="sec" style="margin-top:16px">Метки на контактах${tags.length?' · '+tags.length:''}</div>`;
    if (!tags.length) {
      html += `<div style="font-size:var(--fs-md);color:var(--hint);padding:6px 0">Ни одной метки ещё не проставлено. Нажмите «⚡ Применить» вверху.</div>`;
    } else {
      html += '<div class="lst">';
      tags.forEach(t => {
        const src = t.source === 'builtin' ? 'встроенное правило' : 'своё правило';
        html += `<div class="li"><div class="li-body">
          <div class="li-name">${esc(stTagName(t.tag))}</div>
          <div class="li-sub">Контактов: ${num(t.cnt)} · ${src}</div>
        </div></div>`;
      });
      html += '</div>';
    }

    html += '</div>';
    txt('stBody', html);
    if (ST_FORM_OPEN) stFormSync();
  } catch(e) { txt('stBody', errHtml(errRu(e), 'openUchSmartTags()')); }
}

// Поле значения зависит от выбранного поля и оператора: «заполнено» значения
// не требует, у флага значение — да/нет, у числа — число.
function stFormSync() {
  const wrap = document.getElementById('stValWrap');
  if (!wrap) return;
  const f = ST_FIELDS[document.getElementById('stField').value] || {};
  const op = document.getElementById('stOp').value;
  if (op === 'not_empty') { wrap.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Значение не нужно: проверяем, что поле не пустое.</div>'; return; }
  if (f.kind === 'bool') {
    wrap.innerHTML = '<select class="inp" id="stVal"><option value="true">да</option><option value="false">нет</option></select>';
    return;
  }
  const ph = f.kind === 'num' ? 'число' : 'значение';
  wrap.innerHTML = `<input class="inp" id="stVal" placeholder="${ph}"${f.kind==='num'?' inputmode="numeric"':''}>`;
}

async function stCreateRule() {
  const name = (document.getElementById('stName').value||'').trim();
  const tag  = (document.getElementById('stTag').value||'').trim();
  const field = document.getElementById('stField').value;
  const op = document.getElementById('stOp').value;
  if (!name) { toast('❗ Дайте правилу название'); return; }
  if (!tag)  { toast('❗ Укажите метку, которую правило будет вешать'); return; }
  const cond = {field, op};
  if (op !== 'not_empty') {
    const el = document.getElementById('stVal');
    let v = el ? el.value : '';
    const kind = (ST_FIELDS[field]||{}).kind;
    if (kind === 'bool') v = (v === 'true');
    else if (kind === 'num') {
      if (v === '' || isNaN(Number(v))) { toast('⚠️ Значение должно быть числом'); return; }
      v = Number(v);
    } else if (!String(v).trim()) { toast('❗ Укажите значение'); return; }
    cond.value = v;
  }
  try {
    await api('/api/miniapp/uch/smart-tags/rules', {method:'POST', body:JSON.stringify({name, tag, conditions:cond})});
    toast('✅ Правило сохранено. Нажмите «⚡ Применить», чтобы разложить метки.');
    ST_FORM_OPEN = false;
    openUchSmartTags();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function stToggleRule(id) {
  try {
    const r = await api('/api/miniapp/uch/smart-tags/rules/'+id+'/toggle', {method:'PUT'});
    toast(r.is_active ? 'Правило включено' : 'Правило выключено');
    openUchSmartTags();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function stDeleteRule(id, el) {
  if (!await confirmDelete('Удалить правило', el, 'Уже проставленные метки останутся.')) return;
  try {
    await api('/api/miniapp/uch/smart-tags/rules/'+id, {method:'DELETE'});
    toast('🗑 Правило удалено');
    openUchSmartTags();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function applySmartTags() {
  toast('⚡ Применяю правила...');
  try {
    const d = await api('/api/miniapp/uch/smart-tags/apply', {method:'POST'});
    const added = d.applied||0, matched = d.matched||0;
    // Ноль новых меток при непустых совпадениях — не ошибка, а «всё уже
    // разложено». Раньше счётчик считал попытки и показывал число, которого в
    // базе не было.
    toast(added
      ? `✅ Новых меток: ${added} · совпадений: ${matched} · правил: ${d.rules_checked||0}`
      : (matched ? `Всё уже разложено: совпадений ${matched}, новых меток нет`
                 : `Ни один контакт не подошёл под правила (правил: ${d.rules_checked||0})`));
    openUchSmartTags();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

async function uchExport(fmt, opts) {
  const f = (fmt === 'vcf' || fmt === 'json') ? fmt : 'csv';
  opts = opts || {};
  const params = (opts.slice ? contactFilterParams() : new URLSearchParams());
  if (opts.ids && opts.ids.length) {
    if (opts.ids.length > UCH_EXPORT_CAP) {
      toast('⚠️ За раз выгружается не больше ' + num(UCH_EXPORT_CAP) + ' контактов');
      return;
    }
    params.set('ids', opts.ids.join(','));
  }
  // Отказ сервера открылся бы в браузере как JSON — поэтому про слишком
  // большой срез говорим здесь, числом, которое владелец только что видел.
  if (opts.slice && CONTACT_SLICE_TOTAL != null && CONTACT_SLICE_TOTAL > UCH_EXPORT_CAP) {
    toast('⚠️ В срезе ' + num(CONTACT_SLICE_TOTAL) + ' контактов, за раз выгружается ' + num(UCH_EXPORT_CAP) + '. Сузьте фильтр.');
    return;
  }
  // Токен сессии в адрес не кладём — пропуск на этот путь (openTicketLink).
  await openTicketLink('/api/miniapp/uch/export/' + f + '?' + params.toString());
}

function uchExportSelected(fmt) {
  const ids = [...CONTACT_SELECTED];
  if (!ids.length) { toast('⚠️ Никто не выбран'); return; }
  uchExport(fmt, {ids});
}

function cdExportVcard() {
  if (!CURRENT_CONTACT_ID) return;
  uchExport('vcf', {ids: [CURRENT_CONTACT_ID]});
}

async function openUchExport() {
  push('s-uchexport');
  const n = CONTACT_SLICE_TOTAL;
  let html = `<div style="padding:16px">
    <div class="sec">Текущий срез${n!=null?' · '+num(n):''}</div>
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin:4px 0 8px">
      То, что сейчас в списке: поиск, фильтр, стадия, группа, аккаунт. Выгрузка
      считается теми же условиями, что и список.
    </div>
    <div style="display:flex;gap:8px">
      <button class="btn btn-p" style="flex:1" onclick="uchExport('csv',{slice:true})">📄 CSV</button>
      <button class="btn btn-p" style="flex:1" onclick="uchExport('vcf',{slice:true})">📇 VCF</button>
      <button class="btn btn-p" style="flex:1" onclick="uchExport('json',{slice:true})">{ } JSON</button>
    </div>
    <div class="sec" style="margin-top:16px">Все контакты</div>
    <div style="display:flex;gap:8px;margin-top:8px">
      <button class="btn btn-s" style="flex:1" onclick="uchExport('csv')">📄 CSV</button>
      <button class="btn btn-s" style="flex:1" onclick="uchExport('vcf')">📇 VCF</button>
      <button class="btn btn-s" style="flex:1" onclick="uchExport('json')">{ } JSON</button>
    </div>
  </div>`;
  txt('expBody', html);
}

function openUchCleanup() {
  push('s-uchcleanup');
  const html = `<div style="padding:14px 16px">
    <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin-bottom:12px">
      Личные контакты можно пометить — они <b>останутся в списке</b>, но <b>не будут
      попадать в рассылки и инвайты по сегментам</b>. А по фильтру (страна из номера
      или тег) можно массово пометить личными или удалить.
    </div>
    <div class="sec">Фильтр</div>
    <div style="display:flex;gap:8px;margin:8px 0">
      <input id="uchClCountry" class="inp" placeholder="Страна ISO (RU, US, UA…)" style="flex:1;text-transform:uppercase">
      <input id="uchClTag" class="inp" placeholder="Тег" style="flex:1">
    </div>
    <button class="btn btn-s" style="width:100%;margin-bottom:6px" onclick="uchClPreview()">🔎 Предпросмотр — сколько попадёт</button>
    <div id="uchClCount" style="font-size:var(--fs-md);text-align:center;color:var(--hint);margin-bottom:10px"></div>
    <button class="btn btn-s" style="width:100%;margin-bottom:6px" onclick="uchClExclude(true)">🙈 Пометить личными (убрать из работы)</button>
    <button class="btn btn-s" style="width:100%;margin-bottom:6px" onclick="uchClExclude(false)">↩️ Снять пометку «личный»</button>
    <button class="btn btn-s" style="width:100%;color:var(--red);margin-bottom:16px" onclick="uchClDelete()">🗑 Удалить всё под фильтр (безвозвратно)</button>
    <div style="font-size:var(--fs-sm);color:var(--hint)">Совет: сначала «Предпросмотр», затем действие. Пустой фильтр ничего не тронет.</div>
  </div>`;
  txt('uchCleanBody', html);
}

function _uchClFilter() {
  const country = (document.getElementById('uchClCountry').value || '').trim().toUpperCase();
  const tag = (document.getElementById('uchClTag').value || '').trim();
  return { country: country || undefined, tag: tag || undefined };
}

async function uchClPreview() {
  const f = _uchClFilter();
  if (!f.country && !f.tag) { toast('❗ Задайте страну или тег'); return; }
  try {
    const d = await api('/api/miniapp/uch/filter/preview', { method: 'POST', body: JSON.stringify(f) });
    document.getElementById('uchClCount').textContent = 'Под фильтр попадает: ' + (d.count || 0) + ' контактов';
  } catch (e) { toast(errRu(e,'Ошибка')); }
}

async function uchClExclude(excluded) {
  const f = _uchClFilter();
  if (!f.country && !f.tag) { toast('❗ Задайте страну или тег'); return; }
  try {
    const d = await api('/api/miniapp/uch/filter/exclude', { method: 'POST', body: JSON.stringify({ ...f, excluded: excluded }) });
    toast((excluded ? 'Помечено личными: ' : 'Снято пометок: ') + (d.updated || 0));
  } catch (e) { toast(errRu(e,'Ошибка')); }
}

async function uchClDelete() {
  const f = _uchClFilter();
  if (!f.country && !f.tag) { toast('❗ Задайте страну или тег'); return; }
  // Предпросмотр был советом («сначала лучше сделать предпросмотр»), а не
  // частью действия: удалить безвозвратно можно было, ни разу не увидев, сколько
  // контактов попадёт. Теперь считаем сами и называем число в подтверждении.
  let uchN = null;
  try {
    const pv = await api('/api/miniapp/uch/filter/preview', { method: 'POST', body: JSON.stringify(f) });
    uchN = Number(pv.count || 0);
    document.getElementById('uchClCount').textContent = 'Под фильтр попадает: ' + uchN + ' контактов';
  } catch (e) { uchN = null; }
  if (uchN === 0) { toast('⚠️ Под фильтр не попадает ни одного контакта'); return; }
  const uchScale = (uchN === null)
    ? 'все контакты под фильтр (узнать их число не удалось)'
    : uchN + ' ' + plural(uchN, 'контакт', 'контакта', 'контактов') + ' под фильтр';
  if (!await askConfirm('Удалить БЕЗВОЗВРАТНО ' + uchScale + '?\n\nВосстановить их будет нечем.')) return;
  try {
    const d = await api('/api/miniapp/uch/filter/delete', { method: 'POST', body: JSON.stringify({ ...f, confirm: true }) });
    toast('✅ Удалено: ' + (d.deleted || 0));
    document.getElementById('uchClCount').textContent = '';
  } catch (e) { toast(errRu(e,'Ошибка')); }
}

// ── Облако: шифрованное распределённое хранилище файлов ─────────
function _cloudBytes(n) {
  n = Number(n) || 0;
  if (n <= 0) return '0 Б';
  if (n < 1024) return n + ' Б';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1).replace('.',',') + ' КБ';
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1).replace('.',',') + ' МБ';
  return (n / 1024 / 1024 / 1024).toFixed(2).replace('.',',') + ' ГБ';
}

async function openCloud() {
  const same = STACK.at(-1) === 's-cloud';
  const token = TK, previous = same && cloudView?.token === TK ? cloudView.draft?.() : '';
  const view = {token};
  cloudView = view;
  _CLOUD_FILES = {};
  const current = () => cloudView === view && TK === token && STACK.at(-1) === 's-cloud';
  if (!same) push('s-cloud');
  txt('cloudBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const st = await api('/api/miniapp/cloud/status');
    if (!current()) return;
    if (!st.access) {
      txt('cloudBody', `<div style="padding:16px">
        <div style="font-size:var(--fs-base);line-height:1.6;color:var(--hint)">
          ☁️ <b>Облако</b> — ваши файлы шифруются (AES-256-GCM), режутся на куски и
          распределяются по хранилищу. Скачивание — обратная сборка с проверкой
          целостности. Никто, кроме вас, не соберёт файл обратно.
        </div>
        <div style="margin-top:14px;padding:12px;border:1px solid var(--border);border-radius:12px;background:var(--bg2);font-size:var(--fs-md)">
          Доступ к облаку — по подписке.
        </div>
        <button class="btn btn-p" style="width:100%;margin-top:12px" onclick="openBilling()">💳 Посмотреть подписку</button>
      </div>`);
      return;
    }
    const limit = Number(st.limit_bytes) || 0;
    const used = Number(st.used_bytes) || 0;
    // Потолок ОДНОЙ загрузки приходит с сервера: зашитое в UI число разъедется
    // с сервером при первой же смене лимита и снова начнёт врать пользователю.
    _CLOUD_MAX_UPLOAD = Number(st.max_upload_bytes) || 0;
    const quotaLine = limit > 0
      ? `${_cloudBytes(used)} из ${_cloudBytes(limit)}`
      : `${_cloudBytes(used)} · безлимит`;
    const pct = limit > 0 ? Math.min(100, Math.round(used / limit * 100)) : 0;
    const bar = limit > 0
      ? `<div style="height:6px;background:var(--bg3);border-radius:4px;overflow:hidden;margin-top:6px">
           <div style="height:100%;width:${pct}%;background:var(--accent)"></div></div>`
      : '';
    let head = `<div style="padding:14px 16px">
      <div style="font-size:var(--fs-md);color:var(--hint);line-height:1.5;margin-bottom:10px">
        Файлы шифруются и хранятся распределённо. ${st.admin ? 'Вы владелец — безлимит.' : ''}
      </div>
      <div style="padding:12px;border:1px solid var(--border);border-radius:12px;background:var(--bg2);margin-bottom:12px">
        <div style="font-size:var(--fs-md);font-weight:600">💾 ${quotaLine}</div>${bar}
      </div>
      <label class="btn btn-p" style="width:100%;margin-bottom:6px;display:block;text-align:center;cursor:pointer">
        ⬆️ Загрузить файлы
        <input type="file" id="cloudFileInput" multiple style="display:none" onchange="cloudUpload(this)">
      </label>
      <div id="cloudUpMsg" style="font-size:var(--fs-sm);text-align:center;color:var(--hint);min-height:14px;margin-bottom:8px">${
        _CLOUD_MAX_UPLOAD ? 'Один файл — до ' + _cloudBytes(_CLOUD_MAX_UPLOAD) : ''}</div>
      <!-- Обёртка уже держит боковой отступ 16px, а .sec добавляет свой:
           заголовок секции уезжал вправо на 32px, вдвое дальше остального. -->
      <div id="cloudFiles"></div>
    </div>`;
    txt('cloudBody', head);
    const {mountCloudCatalog} = await import(new URL('cloud_catalog.js', document.baseURI));
    if (!current()) return;
    const catalog = mountCloudCatalog(document.getElementById('cloudFiles'), previous, {
      read:(...args)=>api(...args), current, bytes:n=>_cloudBytes(n), kind:n=>_cloudKind(n), icon:n=>_cloudIcon(n),
      files: rows => { _CLOUD_FILES = Object.fromEntries(rows.map(f => [f.id,f])); },
      save:id=>cloudSave(id), preview:id=>cloudOpenFile(id),
      ask:(...a)=>askPrompt(...a), confirm:m=>askConfirm(m), toast:m=>toast(m), error:(e,m)=>errRu(e,m), reload:()=>openCloud(),
      max:_CLOUD_MAX_UPLOAD, session:()=>TK===token, here:()=>STACK.at(-1)==='s-cloud',
    });
    Object.assign(view,catalog);
    await view.refresh();
  } catch (e) { if (current()) txt('cloudBody', errHtml(errRu(e), 'openCloud()')); }
}

// Тип файла по расширению имени → вид/иконка (для различения файлов в списке
// и выбора предпросмотра). Содержимое зашифровано, поэтому судим по имени.
function _cloudExt(name) { const m = /\.([a-z0-9]+)$/i.exec(name || ''); return m ? m[1].toLowerCase() : ''; }

function _cloudKind(name) {
  const e = _cloudExt(name);
  if (['jpg','jpeg','png','gif','webp','heic','bmp','svg'].includes(e)) return 'img';
  if (['mp4','mov','avi','mkv','webm','m4v'].includes(e)) return 'video';
  if (['mp3','ogg','wav','m4a','aac','flac'].includes(e)) return 'audio';
  if (e === 'pdf') return 'pdf';
  if (['doc','docx','txt','rtf'].includes(e)) return 'doc';
  if (['xls','xlsx','csv'].includes(e)) return 'sheet';
  if (['zip','rar','7z','tar','gz'].includes(e)) return 'arch';
  return 'file';
}

function _cloudIcon(name) {
  return { img:'🖼', video:'🎬', audio:'🎵', pdf:'📕', doc:'📄', sheet:'📊', arch:'📦', file:'📎' }[_cloudKind(name)] || '📎';
}


async function uploadInlineMedia(file, timeoutMs) {
  const uploadToken = TK;
  const fd = new FormData();
  fd.append('file', file, file.name || 'file');
  try {
    const result = await api('/api/miniapp/media/upload', { method:'POST', body:fd, timeoutMs });
    if (result.url) return result;
    throw new Error('Сервер не вернул ссылку');
  } catch (error) {
    if ((error.status && error.status < 500) || error.paywall || error.cancelled ||
        TK !== uploadToken || !globalThis.crypto?.subtle || !file.arrayBuffer) throw error;
    // The upload may already be committed. Only the digest goes over the wire.
    try {
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()));
      const sha256 = Array.from(digest, b => b.toString(16).padStart(2,'0')).join('');
      for (let attempt = 0; attempt < 2 && TK === uploadToken; attempt++) {
        try {
          const receipt = await api('/api/miniapp/media/receipt', {
            method:'POST', body:JSON.stringify({sha256}), timeoutMs:3500
          });
          if (receipt.url) return receipt;
          break;
        } catch (checkError) {
          if (checkError.status !== 404 || attempt) throw checkError;
          await new Promise(resolve => setTimeout(resolve, 450));
        }
      }
    } catch (checkError) {
      console.warn('media receipt unavailable', checkError.status || 'network');
    }
    throw error;
  }
}

function pickMediaInto(inputId, btn, accept) {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = accept || 'image/*';
  picker.style.display = 'none';
  picker.onchange = async () => {
    const file = picker.files && picker.files[0];
    picker.remove();
    if (!file) return;
    if (file.size > MEDIA_UPLOAD_MAX) { toast('⚠️ Файл больше 20 МБ'); return; }
    const label = btn.textContent;
    btn.disabled = true; btn.textContent = '⏳ Загружаю…';
    try {
      const budget = Math.min(10 * 60 * 1000, 60000 + (file.size / 1024 / 50) * 1000);
      const d = await uploadInlineMedia(file, budget);
      const inp = document.getElementById(inputId);
      if (inp) { inp.value = d.url || ''; inp.dispatchEvent(new Event('input')); }
      toast('✅ Файл загружен, ссылка подставлена');
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); }
    finally { btn.disabled = false; btn.textContent = label; }
  };
  document.body.appendChild(picker);
  picker.click();
}

// Как pickMediaInto, но ссылку ДОПИСЫВАЕТ новой строкой — для полей-альбомов
// (несколько медиа по одной ссылке на строку), чтобы загрузка второго файла не
// затирала первый.
function pickMediaAppend(inputId, btn, accept) {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = accept || 'image/*';
  picker.style.display = 'none';
  picker.onchange = async () => {
    const file = picker.files && picker.files[0];
    picker.remove();
    if (!file) return;
    if (file.size > MEDIA_UPLOAD_MAX) { toast('⚠️ Файл больше 20 МБ'); return; }
    const label = btn.textContent;
    btn.disabled = true; btn.textContent = '⏳ Загружаю…';
    try {
      const budget = Math.min(10 * 60 * 1000, 60000 + (file.size / 1024 / 50) * 1000);
      const d = await uploadInlineMedia(file, budget);
      const inp = document.getElementById(inputId);
      if (inp && d.url) {
        const prev = inp.value.replace(/\s+$/, '');
        inp.value = (prev ? prev + '\n' : '') + d.url;
        inp.dispatchEvent(new Event('input'));
      }
      toast('✅ Файл загружен, ссылка добавлена');
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось загрузить')); }
    finally { btn.disabled = false; btn.textContent = label; }
  };
  document.body.appendChild(picker);
  picker.click();
}

// Сама загрузка — в cloud_catalog.js: он приезжает только вместе с экраном облака.
async function cloudUpload(input) { await cloudView?.upload?.(input); }

// Сохранить файл на устройство. В Telegram WebView программный клик по ссылке-
// загрузке НЕ качает — поэтому сначала пробуем нативный загрузчик Telegram
// (Bot API 8.0+): он сам скачивает файл системно. Заголовок ему не передать,
// поэтому в адресе — пропуск на этот путь (urlTicket), не токен сессии. Фолбэк для
// старых клиентов — blob-ссылка (срабатывает не везде, поэтому и есть предпросмотр).
async function cloudSave(fileId) {
  const f = _CLOUD_FILES[fileId] || {};
  const name = f.name || 'file';
  const path = '/api/miniapp/cloud/file/' + fileId + '/download';
  if (tg && typeof tg.downloadFile === 'function') {
    try {
      tg.downloadFile({ url: location.origin + _withTicket(path, await urlTicket(path)), file_name: name });
      return;
    } catch (_) {}
  }
  toast('⏳ Готовлю файл…');
  try {
    const r = await fetchT(path, { headers: { 'Authorization': 'Bearer ' + TK } });
    if (!r.ok) {
      const j = await r.json().catch(() => null);
      throw new Error(_errText(r, j, 'Не удалось скачать файл — попробуйте позже'));
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => { try { URL.revokeObjectURL(url); } catch (_) {} }, 4000);
  } catch (e) { toast(errRu(e,'Ошибка')); }
}

// Открыть файл в приложении: картинку/видео/аудио показываем прямо здесь (сразу
// видно, какой это файл), для остального — карточка с именем и кнопкой сохранить.
// Переиспользуем оверлей и закрытие от хранилища (closeVaultMedia освобождает blob).
async function cloudOpenFile(fileId) {
  const f = _CLOUD_FILES[fileId] || {};
  const name = f.name || 'файл';
  const ov = document.getElementById('vmediaOverlay');
  if (!ov) return;
  ov.style.display = 'flex';
  ov.onclick = e => { if (e.target === ov) closeVaultMedia(); };
  ov.innerHTML = '<div style="color:#fff;font-size:var(--fs-base)">⏳ Открываю файл…</div>';
  try {
    const r = await fetchT('/api/miniapp/cloud/file/' + fileId + '/download',
                           { headers: { 'Authorization': 'Bearer ' + TK } });
    if (!r.ok) {
      let m = 'Не удалось открыть файл';
      try { const j = await r.json(); m = j.message || j.error || m; } catch (_) {}
      ov.innerHTML = `<div style="color:#fff;font-size:var(--fs-base);text-align:center;max-width:80%">${esc(m)}
          <div style="margin-top:14px"><button class="btn btn-s" onclick="closeVaultMedia()">Закрыть</button></div></div>`;
      return;
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    VAULT_MEDIA_URL = url;
    const kind = _cloudKind(name);
    let view;
    if (kind === 'img') view = `<img src="${url}" alt="${esc(name || 'Файл')}" style="max-width:100%;max-height:74vh;border-radius:10px">`;
    else if (kind === 'video') view = `<video src="${url}" controls autoplay style="max-width:100%;max-height:74vh;border-radius:10px"></video>`;
    else if (kind === 'audio') view = `<audio src="${url}" controls autoplay style="width:100%"></audio>`;
    else view = `<div style="color:#fff;text-align:center">
        <div style="font-size:52px">${_cloudIcon(name)}</div>
        <div style="font-size:var(--fs-base);margin-top:8px;word-break:break-word;max-width:80vw">${esc(name)}</div>
        <div style="font-size:var(--fs-sm);opacity:.7;margin-top:4px">${_cloudBytes(f.size_bytes)}</div></div>`;
    ov.innerHTML = `<div style="max-width:100%;text-align:center">
        ${view}
        <div style="margin-top:12px;display:flex;gap:8px;justify-content:center">
          <button class="btn btn-p" style="padding:8px 16px;font-size:var(--fs-md)" onclick="cloudSave(${fileId})">⬇️ Сохранить</button>
          <button class="btn btn-s" style="padding:8px 16px;font-size:var(--fs-md)" onclick="closeVaultMedia()">Закрыть</button>
        </div></div>`;
  } catch (e) {
    ov.innerHTML = `<div style="color:#fff;font-size:var(--fs-base);text-align:center">${esc(errRu(e,'Ошибка'))}
        <div style="margin-top:14px"><button class="btn btn-s" onclick="closeVaultMedia()">Закрыть</button></div></div>`;
  }
}

async function openUchGraph() {
  push('s-uchgraph');
  txt('graphBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/graph/stats');
    const total = d.total_relationships||0;
    const types = d.by_type||[];
    if (!total) {
      txt('graphBody', empty('🕸','Связи ещё не рассчитаны',
        'Движок сверяет карточки между собой и находит пересечения: один номер телефона, одинаковое имя в Telegram, одна компания, один аккаунт-источник. Пока ни одного пересечения не посчитано.',
        {label:'🔄 Рассчитать связи', fn:'computeGraph()'}));
      return;
    }
    const top = types.length ? types[0].relationship_type : '';
    let html = `<div style="padding:12px 16px">
      <div class="kpi-card${top?' tap-card':''}" style="margin-bottom:12px"${top?` onclick="openUchGraphType('${escJs(top)}')" role="button" tabindex="0"`:''}><div class="kpi-val">${num(total)}</div><div class="kpi-lbl">${plural(total,'Связь','Связи','Связей')} между контактами${top?' · нажмите, чтобы увидеть пары':''}</div></div>`;
    if (types.length) {
      html += '<div class="sec">По типам — нажмите, чтобы увидеть пары</div>';
      types.forEach(t=>{
        html += `<div class="li tap" onclick="openUchGraphType('${escJs(t.relationship_type)}')" role="button" tabindex="0"><div class="li-body"><div class="li-name">${esc(uchRelRu(t.relationship_type))}</div><div class="li-sub wrap">${num(t.cnt)} ${plural(t.cnt,'связь','связи','связей')}${uchRelHint(t.relationship_type)?' · '+esc(uchRelHint(t.relationship_type)):''}</div></div><span class="chev">›</span></div>`;
      });
    }
    if (d.strongest&&d.strongest.length) {
      html += '<div class="sec" style="margin-top:8px">Самые уверенные пары</div>';
      d.strongest.forEach(r=>{ html += _uchPairRow(r); });
    }
    html += `<div class="sec" style="margin-top:12px">Пересчёт</div>
      <button class="btn btn-s" style="width:100%" onclick="computeGraph()">🔄 Пересчитать связи по всем контактам</button>
      <div class="hint" style="margin-top:6px">Связи не обновляются сами: после загрузки новых контактов пересчитайте, иначе граф покажет старую картину.</div></div>`;
    txt('graphBody', html);
  } catch(e) { txt('graphBody', errHtml(errRu(e), 'openUchGraph()')); }
}

function _uchPairWhy(p) {
  // Причина связи лежит в metadata — её и показываем, иначе «90%» ничего не значит.
  const m = p.metadata || {};
  if (m.phone) return 'номер ' + String(m.phone);
  if (m.username) return 'имя @' + String(m.username);
  if (m.company) return 'компания ' + String(m.company);
  if (m.account_id) return 'аккаунт №' + String(m.account_id);
  return '';
}

function _uchPairRow(r) {
  // Пара — это две карточки, и обе должны открываться: раньше строка была
  // мёртвым текстом «Имя ↔ Имя», и до самих контактов добраться было нельзя.
  const why = _uchPairWhy(r);
  const a = r.a_name || 'Без имени', b = r.b_name || 'Без имени';
  return `<div class="li" style="flex-direction:column;align-items:stretch">
    <div class="li-body" style="margin-bottom:8px"><div class="li-name">${esc(a)} ↔ ${esc(b)}</div><div class="li-sub wrap">${esc(uchRelRu(r.relationship_type))} · уверенность ${Math.round((r.strength||0)*100)}%${why?' · '+esc(why):''}</div></div>
    <div style="display:flex;gap:8px">
      <span class="chip" style="flex:1 1 0;min-width:0" onclick="openContactDetail('${escJs(String(r.contact_a_id||''))}')" role="button" tabindex="0">👤&nbsp;<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a)}</span></span>
      <span class="chip" style="flex:1 1 0;min-width:0" onclick="openContactDetail('${escJs(String(r.contact_b_id||''))}')" role="button" tabindex="0">👤&nbsp;<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(b)}</span></span>
    </div>
  </div>`;
}

async function openUchGraphType(relType) {
  push('s-uchgraphtype');
  txt('grtTitle','🔗 '+uchRelRu(relType));
  txt('grtBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/graph/pairs?type='+encodeURIComponent(relType));
    const pairs = d.pairs||[];
    if (!pairs.length) {
      txt('grtBody', empty('🔗','Пар этого типа нет',
        'Либо связи этого типа ещё не посчитаны, либо контакты по нему не пересекаются.',
        {label:'🔄 Пересчитать связи', fn:'computeGraph()'}));
      return;
    }
    let html = `<div style="padding:12px 16px">
      <div class="hint" style="margin-bottom:10px">${esc(uchRelHint(relType)||uchRelRu(relType))}. Нажмите на имя — откроется карточка контакта.</div>`;
    pairs.forEach(r=>{ html += _uchPairRow(r); });
    // Предыдущий экран назвал число связей этого типа. Список приезжает с
    // потолком, и без этой строки экран противоречил бы тому числу молча.
    html += anCap(pairs.length, d.total, 'пара', 'пары', 'пар');
    html += '</div>';
    txt('grtBody', html);
  } catch(e) { txt('grtBody', errHtml(errRu(e), `openUchGraphType('${relType}')`)); }
}

async function computeGraph() {
  toast('🕸 Рассчитываю связи...');
  try {
    const d = await api('/api/miniapp/uch/graph/compute', {method:'POST'});
    toast(`✅ Найдено ${d.count||0} связей`);
    openUchGraph();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// ── Напоминания по контактам ────────────────────────────────────
async function openUchReminders() {
  push('s-uchreminders');
  txt('remBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/reminders');
    const overdue = listOf(d,'overdue');
    const upcoming = listOf(d,'upcoming');
    // Один массив на оба раздела: в обработчики уходит только индекс, а имя
    // контакта — внешний текст, которому в onclick не место.
    REM_ROWS = overdue.concat(upcoming);
    _remDeals(listOf(d, 'deals'));
    _remDealsFailed(!!d.deals_failed);
    if (!REM_ROWS.length && !_remDeals().length && !_remDealsFailed()) {
      txt('remBody', empty('⏰','Напоминаний нет',
        'Напоминание ставится в карточке контакта — здесь собираются все, что скоро или уже просрочены',
        {label:'📇 К контактам', fn:'openContacts()'}));
      return;
    }
    let html = '';
    if (overdue.length) {
      const lateTotal = Number(d.overdue_total || overdue.length);
      html += `<div class="sec" style="color:var(--red)">⚠️ Просроченные · ${num(lateTotal)}</div>`;
      html += overdue.map((r,i)=>remRow(r,i,true)).join('');
      // Под потолком — самые старые; остальные появятся, когда эти снимут.
      html += anCap(overdue.length, lateTotal, 'напоминание', 'напоминания', 'напоминаний');
    }
    if (upcoming.length) {
      html += '<div class="sec" style="margin-top:8px">⏰ Ближайшие</div>';
      html += upcoming.map((r,i)=>remRow(r,overdue.length+i,false)).join('');
    }
    html += _remDealsHtml();
    txt('remBody', html);
  } catch(e) { txt('remBody', errHtml(errRu(e), 'openUchReminders()')); }
}

function remRow(r, i, late) {
  const when = r.next_reminder_at
    ? (late ? ('просрочено ' + ago(r.next_reminder_at))
            : dt(r.next_reminder_at))
    : 'без даты';
  const uname = r.username ? `<span class="row-right icon-tap" onclick="event.stopPropagation();remWrite(${i})" role="button" tabindex="0" title="Написать в Telegram" aria-label="Написать в Telegram">✉️</span>` : '';
  return `<div class="li" style="margin:0 16px 8px;display:block">
    <div class="li tap" style="padding:0" onclick="remOpen(${i})" role="button" tabindex="0">
      <div class="li-body">
        <div class="li-name">${esc(r.contact_name||'?')}</div>
        <div class="li-sub wrap">${esc(r.next_reminder_text||'Без описания')}</div>
        <div class="li-sub wrap" style="${late?'color:var(--red)':''}">${when}</div>
      </div>${uname}<span class="chev">›</span></div>
    <div style="display:flex;gap:6px;padding-top:8px">
      <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remDone(${i})">✅ Готово</button>
      <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remSnooze(${i},1)">⏭ На день</button>
      <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remSnooze(${i},7)">⏭ На неделю</button>
    </div></div>`;
}

// ── Напоминания по сделкам ──────────────────────────────────────
// Приходили в Telegram с кнопками «Завтра / Через неделю / Снять», а на этом
// экране их не было вовсе: владелец, который ведёт сделки, видел
// «Напоминаний нет». Действия идут той же дверью, что и кнопки в боте.
// Состояние живёт на window, а не объявлением верхнего уровня: в модуле
// экранов исполняемый при загрузке код запрещён
// (tests/test_miniapp_app_modules_load_order), и такие строки попадают в
// страницу первого открытия.
function _remDeals(v) {
  if (v !== undefined) window._REM_DEALS = v;
  return window._REM_DEALS || [];
}
function _remDealsFailed(v) {
  if (v !== undefined) window._REM_DEALS_FAILED = v;
  return !!window._REM_DEALS_FAILED;
}

function _remDealsHtml() {
  if (_remDealsFailed()) {
    // Молчать нельзя: пустой раздел прочитался бы как «по сделкам тихо».
    return '<div class="sec" style="margin-top:8px">🤝 По сделкам</div>'
      + '<div style="margin:0 16px;color:var(--orange);font-size:var(--fs-sm)">'
      + '⚠️ Не удалось прочитать напоминания по сделкам. '
      + '<button class="btn btn-s" onclick="openUchReminders()">↺ Повторить</button></div>';
  }
  if (!_remDeals().length) return '';
  return '<div class="sec" style="margin-top:8px">🤝 По сделкам · '
    + num(_remDeals().length) + '</div>'
    + _remDeals().map((r, i) => _remDealRow(r, i)).join('');
}

function _remDealRow(r, i) {
  const late = !!r.overdue;
  const when = r.next_reminder_at
    ? (late ? ('просрочено ' + ago(r.next_reminder_at)) : dt(r.next_reminder_at))
    : 'без даты';
  // Сумма — по валюте строки: складывать разные валюты нельзя, и здесь
  // складывать нечего, но подписать валюту обязаны.
  const money = (r.value != null && Number(r.value) > 0)
    ? ' · ' + num(r.value) + ' ' + esc(r.currency || '')
    : '';
  return '<div class="li" style="margin:0 16px 8px;display:block">'
    + '<div class="li tap" style="padding:0" onclick="remDealOpen(' + i + ')" role="button" tabindex="0">'
    + '<div class="li-body"><div class="li-name">' + esc(r.title || 'Сделка без названия') + '</div>'
    + '<div class="li-sub wrap">' + esc(r.next_reminder_text || 'Без описания') + money + '</div>'
    + '<div class="li-sub wrap" style="' + (late ? 'color:var(--red)' : '') + '">' + when + '</div>'
    + '</div><span class="chev">›</span></div>'
    + '<div style="display:flex;gap:6px;padding-top:8px">'
    + '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remDealAct(' + i + ',0)">✅ Готово</button>'
    + '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remDealAct(' + i + ',1)">⏭ На день</button>'
    + '<button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:8px 4px" onclick="remDealAct(' + i + ',7)">⏭ На неделю</button>'
    + '</div></div>';
}

function remDealOpen(i) {
  const r = _remDeals()[i];
  if (!r || !Number(r.id)) return;
  // Доска со срезом «пора заняться»: карточки по id отдельного экрана нет,
  // а этот срез и есть то, из чего пришло напоминание.
  if (typeof openDealsDue === 'function') openDealsDue();
  else toast('⚠️ Доска сделок ещё не загрузилась — попробуйте ещё раз');
}

// days === 0 — снять напоминание совсем; иначе перенос на days дней.
async function remDealAct(i, days) {
  const r = _remDeals()[i];
  if (!r || !Number(r.id)) return;
  const body = days ? {days: days} : {clear: true};
  try {
    await api('/api/miniapp/uch/deal/' + Number(r.id) + '/reminder',
      {method: 'POST', body: JSON.stringify(body)});
    toast(!days ? '✅ Напоминание снято'
          : (days === 1 ? '⏭ Напомню завтра' : '⏭ Напомню через неделю'));
    openUchReminders();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось изменить напоминание')); }
}

function remOpen(i) {
  const r = REM_ROWS[i];
  if (r && r.contact_id) openContactDetail(r.contact_id);
}

function remWrite(i) {
  const r = REM_ROWS[i];
  if (r && r.username) openTgUser(r.username);
}

async function remDone(i) {
  const r = REM_ROWS[i];
  if (!r || !r.contact_id) return;
  try {
    await api(`/api/miniapp/uch/contacts/${encodeURIComponent(r.contact_id)}/crm/reminder`,
      {method:'POST', body: JSON.stringify({remind_at: null, text: ''})});
    toast('✅ Напоминание снято');
    openUchReminders();
  } catch(e) { toast('⚠️ ' + errRu(e,'Не удалось снять напоминание')); }
}

async function remSnooze(i, days) {
  const r = REM_ROWS[i];
  if (!r || !r.contact_id) return;
  // Считаем от СЕЙЧАС, а не от прежней даты: отложить просроченное на день
  // означает «напомни завтра», а не «напомни ещё раз во вчера+1».
  const when = new Date(Date.now() + days*86400000);
  try {
    await api(`/api/miniapp/uch/contacts/${encodeURIComponent(r.contact_id)}/crm/reminder`,
      {method:'POST', body: JSON.stringify({remind_at: when.toISOString(),
                                            text: r.next_reminder_text || ''})});
    toast(days===1 ? '⏭ Напомню завтра' : '⏭ Напомню через неделю');
    openUchReminders();
  } catch(e) { toast('⚠️ ' + errRu(e,'Не удалось отложить')); }
}

function openUchSyncCenter() {
  push('s-uchsynccenter');
  txt('syncBody','<div class="spin-wrap"><div class="spin"></div></div>');
  setTimeout(()=>{ loadSyncCenter(); }, 100);
}

// Экран показывал «Всего контактов: N» и плоский список «Аккаунт #12 — 340
// контактов». Список строился по contact_sources, то есть аккаунт, с которого
// синхронизация ПАДАЕТ, в нём просто отсутствовал: сессия протухла, контакты
// не идут, и узнать об этом было негде. Причина при этом пишется с самого
// начала — sync_account кладёт в contact_sync_log понятный русский текст.
async function loadSyncCenter() {
  try {
    const d = await api('/api/miniapp/uch/sync_center');
    const accs = d.accounts||[];
    const r = d.running;
    let html = `<div style="padding:12px 16px">
      <div style="display:flex;gap:8px;margin-bottom:12px">
        <div class="kpi-card" style="flex:1;text-align:center"><div class="kpi-val">${num(d.total||0)}</div><div class="kpi-lbl">Контактов собрано</div></div>
        <div class="kpi-card" style="flex:1;text-align:center"><div class="kpi-val" style="font-size:18px">${d.last_sync?ago(d.last_sync):'ни разу'}</div><div class="kpi-lbl">Последний сбор</div></div>
      </div>`;
    if (r) {
      const pc = r.total>0 ? Math.min(100, Math.round(r.done/r.total*100)) : 0;
      html += `<div class="card" style="margin-bottom:12px;background:var(--bg-blue-16)">
        <div style="font-size:var(--fs-base);margin-bottom:6px">🔄 Идёт сбор контактов: ${num(r.done)} из ${num(r.total)} ${plural(r.total,'аккаунта','аккаунтов','аккаунтов')}</div>
        <div style="height:6px;background:var(--sep);border-radius:3px;overflow:hidden"><div style="height:100%;width:${pc}%;background:var(--accent)"></div></div>
        <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">Контакты появляются по мере обработки — экран обновится сам.</div>
      </div>`;
    }
    if (d.failed) {
      html += `<div class="card" style="margin-bottom:12px;background:var(--bg-red-16);font-size:var(--fs-md)">
        ⚠️ С ${num(d.failed)} ${plural(d.failed,'аккаунта','аккаунтов','аккаунтов')} контакты не идут — причина указана в строке аккаунта.
      </div>`;
    }
    if (!accs.length) {
      html += empty('🔄','Аккаунтов пока нет',
        'Контакты собираются с подключённых аккаунтов Telegram. Подключите хотя бы один — и здесь появится, что он принёс.',
        {label:'Перейти к аккаунтам', fn:'goTab(\'accounts\')'});
      txt('syncBody', html+'</div>');
      return;
    }
    html += '<div class="sec">Что принёс каждый аккаунт</div><div class="lst">';
    accs.forEach(a=>{
      const who = esc(a.name || a.phone || ('Аккаунт ' + a.account_id));
      let sub, ico, bg;
      if (a.error) {
        sub = `<span style="color:var(--red)">${esc(a.error)}</span> · попытка ${ago(a.last_sync)}`;
        ico = '⚠️'; bg = 'var(--bg-red-16)';
      } else if (!a.has_session) {
        sub = 'Нет сохранённой сессии — аккаунт в сборе не участвует';
        ico = '🔌'; bg = 'var(--bg2)';
      } else if (!a.last_sync) {
        sub = 'Ни разу не собирался';
        ico = '⏳'; bg = 'var(--bg2)';
      } else {
        sub = `${num(a.contact_count)} ${plural(a.contact_count,'контакт','контакта','контактов')} · собран ${ago(a.last_sync)}`
            + (a.last_created ? ` · новых ${num(a.last_created)}` : '');
        ico = '✅'; bg = 'var(--bg-green-16)';
      }
      html += `<div class="li">
        <div class="row-ico" style="background:${bg}">${ico}</div>
        <div class="li-body">
          <div class="li-name">${who}${a.phone && a.name ? ' · '+esc(a.phone) : ''}</div>
          <div class="li-sub wrap">${sub}</div>
        </div>
      </div>`;
    });
    html += '</div>';
    html += `<div style="margin-top:12px"><button class="btn btn-p" style="width:100%"${r?' disabled':''} onclick="syncContacts()">${r?'🔄 Сбор уже идёт':'🔄 Собрать контакты со всех аккаунтов'}</button></div></div>`;
    txt('syncBody', html);
  } catch(e) { txt('syncBody', errHtml(errRu(e), 'loadSyncCenter()')); }
}

function openUchAI() {
  push('s-uchai');
  if (!AI_CHAT_HISTORY.length) {
    document.getElementById('aiChat').innerHTML = `<div style="text-align:center;padding:40px 20px;color:var(--hint)">
      <div style="font-size:48px;margin-bottom:12px">🤖</div>
      <div style="font-size:var(--fs-lg);margin-bottom:8px">ИИ-ассистент контактов</div>
      <div style="font-size:var(--fs-md)">Задайте вопрос о ваших контактах</div>
    </div>`;
  }
  document.getElementById('aiInput').focus();
}

function appendAiMsg(role, text) {
  const chat = document.getElementById('aiChat');
  const isUser = role === 'user';
  chat.insertAdjacentHTML('beforeend', `<div style="margin-bottom:12px;display:flex;${isUser?'justify-content:flex-end':''}">
    <div style="max-width:85%;padding:10px 14px;border-radius:14px;font-size:var(--fs-base);${isUser?'background:var(--bubble-out);color:var(--text);border-bottom-right-radius:4px':'background:var(--bubble-in);color:var(--text);border-bottom-left-radius:4px'}">
      <div style="white-space:pre-wrap">${esc(text)}</div>
    </div>
  </div>`);
  chat.scrollTop = chat.scrollHeight;
}

function appendAiContacts(contacts) {
  if (!Array.isArray(contacts) || !contacts.length) return;
  const chat = document.getElementById('aiChat');
  const list = document.createElement('div');
  list.style.cssText = 'margin-bottom:12px;padding:8px;background:var(--sep);border-radius:10px';
  contacts.forEach(c => {
    if (!c || typeof c.id !== 'string') return;
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'btn';
    button.style.cssText = 'display:block;width:100%;min-height:44px;text-align:left;white-space:normal';
    button.textContent = String(c.name || 'Контакт') + (c.extra ? ' · ' + String(c.extra) : '');
    button.onclick = () => openContactDetail(c.id);
    list.appendChild(button);
  });
  chat.appendChild(list); chat.scrollTop = chat.scrollHeight;
}

function setAiSearchBusy(busy) {
  document.getElementById('aiSend').disabled = busy;
  document.querySelectorAll('#s-uchai .chip').forEach(button => { button.disabled = busy; });
  document.getElementById('aiStop').hidden = !busy;
  document.getElementById('aiStop').disabled = false;
  document.getElementById('aiChat').setAttribute('aria-busy', String(busy));
}

function stopAiQuery() {
  if (!AI_ACTIVE_RUN) return;
  AI_ACTIVE_RUN.abort();
  document.getElementById('aiStop').disabled = true;
  document.getElementById('aiSearchStatus').textContent = 'Прерываем соединение…';
}

function retryAiQuery() {
  if (AI_ACTIVE_RUN || !AI_LAST_QUERY) return;
  document.getElementById('aiInput').value = AI_LAST_QUERY;
  sendAiQuery();
}

async function sendAiQuery() {
  if (AI_ACTIVE_RUN) return;
  const input = document.getElementById('aiInput');
  const q = input.value.trim();
  if (!q || q.length > 2000) { input.focus(); return; }
  const controller = new AbortController();
  AI_ACTIVE_RUN = controller; AI_LAST_QUERY = q;
  const status = document.getElementById('aiSearchStatus');
  const retry = document.getElementById('aiRetry');
  retry.hidden = true; setAiSearchBusy(true);
  status.textContent = 'Ищем в ваших контактах…';
  input.value = '';
  appendAiMsg('user', q);
  AI_CHAT_HISTORY.push({role:'user', text:q});
  let timedOut = false;
  const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 30000);
  try {
    let body = ContactAgent.newInput(q);
    // A POST stream cannot be resumed. Retry is explicit and creates a fresh runId.
    const initialToken = TK;
    const post = () => fetch('/api/miniapp/uch/ai/run', {
      method:'POST', signal:controller.signal,
      headers:{'Authorization':'Bearer '+TK, 'Content-Type':'application/json', 'Accept':'text/event-stream'},
      body:JSON.stringify(body)
    });
    let response = await post();
    if(response.status === 401){
      try{await response.body?.cancel();}catch(_){}
      await _reAuth();
      if(!TK||TK===initialToken)throw new Error('Сессия истекла. Войдите снова.');
      if(controller.signal.aborted)throw new DOMException('Прервано','AbortError');
      body = ContactAgent.newInput(q);
      response = await post();
    }
    const d = await ContactAgent.consume(response, body, phase => { status.textContent = phase; });
    if (controller.signal.aborted) throw new DOMException('Прервано', 'AbortError');
    appendAiMsg('assistant', d.answer);
    appendAiContacts(d.contacts);
    AI_CHAT_HISTORY.push({role:'assistant', text:d.answer});
    status.textContent = 'Поиск завершён';
  } catch(e) {
    retry.hidden = false;
    status.textContent = controller.signal.aborted
      ? (timedOut ? 'Поиск занял слишком много времени. Повторите запрос.' : 'Соединение прервано. Результат не получен.')
      : errRu(e, 'Поиск не выполнен. Повторите запрос.');
  } finally {
    clearTimeout(timeout);
    if (AI_ACTIVE_RUN === controller) { AI_ACTIVE_RUN = null; setAiSearchBusy(false); }
    input.focus();
  }
}

function quickAi(q) {
  if (AI_ACTIVE_RUN) return;
  document.getElementById('aiInput').value = q;
  sendAiQuery();
}

// Экран был страницей чисел без единого перехода: «Premium 3 412» — и всё,
// кто это, не посмотреть. Числа, для которых у списка контактов есть срез,
// стали переходами; остальные оставлены числами, притворяться нечем.
function csGoContacts(filter) {
  CONTACT_FILTER = filter || null;
  CONTACT_GROUP = null;
  CONTACT_ACCOUNT = null;
  back();
  openContacts();
  // Подсветить сегмент, в который попали.
  document.querySelectorAll('#contactFilterSeg .seg-opt').forEach((el, i) => {
    const map = [null, 'favorite', 'premium', 'multi', 'mutual'];
    el.classList.toggle('on', map[i] === CONTACT_FILTER);
  });
}

function csGoAccountContacts(accId, name) {
  CONTACT_FILTER = null;
  CONTACT_GROUP = null;
  CONTACT_ACCOUNT = {id: accId, name: name || ('Аккаунт #' + accId)};
  back();
  openContacts();
}

async function openContactStats() {
  push('s-contactstats');
  txt('csBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/uch/stats');
    const accs = d.account_stats||[];
    const go = (lbl, val, filter) =>
      `<div class="row" onclick="csGoContacts(${filter?`'${filter}'`:'null'})" role="button" tabindex="0">`
      + `<div class="row-body"><div class="row-name">${lbl}</div><div class="row-val">${val}</div></div>`
      + `<div class="row-right"><span class="chev">›</span></div></div>`;
    const plain = (lbl, val) =>
      `<div class="row"><div class="row-body"><div class="row-name">${lbl}</div><div class="row-val">${val}</div></div></div>`;
    let html = `<div class="lst" style="margin:12px 16px 0">
      ${go('Всего контактов', num(d.total||0), null)}
      ${go('Premium', '💎 '+num(d.premium||0), 'premium')}
      ${go('Избранные', '⭐ '+num(d.favorites||0), 'favorite')}
      ${plain('С username', num(d.with_username||0))}
      ${plain('С телефоном', '📱 '+num(d.with_phone||0))}
      ${plain('С заметками', '📝 '+num(d.notes||0))}
      ${plain('Тегов', '🏷 '+num(d.tags||0))}
      <div class="row" onclick="back();openContactGroups()" role="button" tabindex="0">
        <div class="row-body"><div class="row-name">Групп</div><div class="row-val">📂 ${num(d.groups||0)}</div></div>
        <div class="row-right"><span class="chev">›</span></div>
      </div>
      ${plain('Последняя синхронизация', d.last_sync?dt(d.last_sync):'—')}
    </div>`;
    if (accs.length) {
      html += `<div class="sec" style="margin-top:8px">📡 По аккаунтам</div><div class="lst" style="margin:0 16px">`;
      accs.forEach(a=>{
        const nm = a.account_name || ('Аккаунт #'+a.account_id);
        html += `<div class="row" onclick="csGoAccountContacts(${Number(a.account_id)},'${escJs(nm)}')" role="button" tabindex="0">
          <div class="row-body"><div class="row-name">${esc(nm)}</div><div class="row-val">${num(a.contact_count)} ${plural(a.contact_count,'контакт','контакта','контактов')}</div></div>
          <div class="row-right"><span class="chev">›</span></div></div>`;
      });
      html += '</div>';
    }
    txt('csBody', html);
  } catch(e) { txt('csBody', errHtml(errRu(e), 'openContactStats()')); }
}
