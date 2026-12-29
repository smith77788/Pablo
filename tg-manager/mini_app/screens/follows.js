// ── «Наблюдение»: что изменилось у объектов, за которыми следим ────────────
//
// РАЗРЫВ. Слежение за объектом (смена юзернейма или имени у конкурента,
// канала, бота) было построено целиком: таблицы `entity_follows` и
// `entity_follow_events`, фоновый сторож `services/follow_checker.py`, кнопка
// и список в боте. В мини-аппе этого не было вовсе — ни списка, ни способа
// поставить объект под наблюдение, ни истории изменений. Больше того, само
// изменение существовало ровно один раз: сторож отправлял уведомление в бот,
// помечал событие `notified=TRUE`, и дальше увидеть его было нельзя нигде.
// Владелец, не открывший бот вовремя, о смене юзернейма конкурента узнать не
// мог ниоткуда, хотя запись о ней лежала в базе.
'use strict';

let FW_ROWS = [], FW_TOTAL = 0, FW_CHANGES = [], FW_CHANGES_TOTAL = 0,
    FW_TAB = 'changes', FW_LOADING = false;
const FW_LIMIT = 50;

function fwIco(type) {
  return {channel: '📢', supergroup: '👥', group: '👥', bot: '🤖'}[type] || '👤';
}

function fwName(row) {
  return row.display_name || (row.username ? '@' + row.username : null)
      || ('Объект ' + row.entity_id);
}

function openFollows(tab) {
  if (tab) FW_TAB = tab === 'list' ? 'list' : 'changes';
  push('s-follows');
  return loadFollows();
}

async function loadFollows(more) {
  if (FW_LOADING) return;
  FW_LOADING = true;
  if (!more) txt('fwBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    // Два списка независимы — берём разом, а не друг за другом.
    const offList = more && FW_TAB === 'list' ? FW_ROWS.length : 0;
    const offChg = more && FW_TAB === 'changes' ? FW_CHANGES.length : 0;
    const [list, changes] = await Promise.all([
      api('/api/miniapp/follows?limit=' + FW_LIMIT + '&offset=' + offList),
      api('/api/miniapp/follows/changes?limit=' + FW_LIMIT + '&offset=' + offChg),
    ]);
    const lrows = listOf(list, 'follows');
    FW_ROWS = offList ? FW_ROWS.concat(lrows) : lrows;
    FW_TOTAL = totalOf(list, FW_ROWS);
    const crows = listOf(changes, 'changes');
    FW_CHANGES = offChg ? FW_CHANGES.concat(crows) : crows;
    FW_CHANGES_TOTAL = totalOf(changes, FW_CHANGES);
    fwRender();
  } catch (e) {
    txt('fwBody', errHtml(errRu(e, 'Не удалось загрузить наблюдение'),
                          'loadFollows()'));
  } finally { FW_LOADING = false; }
}

function fwSetTab(tab) {
  FW_TAB = tab === 'list' ? 'list' : 'changes';
  fwRender();
}

function fwRender() {
  const seg = '<div class="seg" style="margin:8px 16px">'
    + `<div class="seg-opt${FW_TAB === 'changes' ? ' on' : ''}" role="button" tabindex="0" onclick="fwSetTab('changes')">Изменения ${num(FW_CHANGES_TOTAL)}</div>`
    + `<div class="seg-opt${FW_TAB === 'list' ? ' on' : ''}" role="button" tabindex="0" onclick="fwSetTab('list')">Под наблюдением ${num(FW_TOTAL)}</div>`
    + '</div>';
  // Наблюдение ставится прямо здесь: раньше только из истории проверок даты
  // регистрации, и с пустого экрана поставить его было нельзя.
  const add = '<div style="margin:0 16px 12px"><button class="btn btn-p" style="width:100%"'
    + ' onclick="fwAddPrompt()">＋ Поставить под наблюдение</button></div>';
  txt('fwBody', seg + add + (FW_TAB === 'changes' ? fwChangesHtml() : fwListHtml()));
}

function fwChangesHtml() {
  if (!FW_CHANGES.length) {
    return empty('🔔', 'Изменений пока не было',
                 FW_TOTAL ? 'Следим за ' + num(FW_TOTAL) + ' — сообщим, как только что-то изменится'
                          : 'Нажмите «Поставить под наблюдение» и введите канал, чат или аккаунт');
  }
  return '<div class="lst" style="margin:0 16px">' + FW_CHANGES.map(c => {
    const was = [], now = [];
    if (c.old_username || c.new_username) {
      was.push('@' + (c.old_username || '—'));
      now.push('@' + (c.new_username || '—'));
    }
    if (c.old_name || c.new_name) {
      was.push(c.old_name || '—');
      now.push(c.new_name || '—');
    }
    return '<div class="row"><div class="row-ico" style="background:var(--bg-orange-16)">'
      + fwIco(c.entity_type) + '</div><div class="row-body">'
      + '<div class="row-name">' + esc(c.change_label || 'Изменился') + '</div>'
      + '<div class="row-val wrap">' + esc(was.join(' · ')) + ' → '
      + esc(now.join(' · ')) + '</div>'
      + (c.detected_at ? '<div class="li-sub">' + esc(ago(c.detected_at)) + '</div>' : '')
      + '</div></div>';
  }).join('') + '</div>'
    + moreBtn(FW_CHANGES.length, FW_CHANGES_TOTAL, 'loadFollows(1)');
}

function fwListHtml() {
  if (!FW_ROWS.length) {
    return empty('👀', 'Под наблюдением никого',
                 'Нажмите «Поставить под наблюдение» и введите @username или ссылку');
  }
  return '<div class="lst" style="margin:0 16px">' + FW_ROWS.map(r =>
    '<div class="row"><div class="row-ico" style="background:var(--bg-blue-16)">'
    + fwIco(r.entity_type) + '</div><div class="row-body">'
    + '<div class="row-name">' + esc(fwName(r)) + '</div>'
    + '<div class="row-val">' + esc(r.type_label || '')
    + (r.last_checked_at ? ' · проверен ' + esc(ago(r.last_checked_at))
                         : ' · ещё не проверялся')
    + '</div>'
    + (r.label ? '<div class="li-sub wrap">' + esc(r.label) + '</div>' : '')
    + '</div><div class="row-right">'
    + '<button class="btn btn-s" style="padding:8px 10px" onclick="fwUnfollow('
    + Number(r.entity_id) + ')" aria-label="Снять с наблюдения">✕</button>'
    + '</div></div>').join('') + '</div>'
    + moreBtn(FW_ROWS.length, FW_TOTAL, 'loadFollows(1)');
}

// Снятие с наблюдения спрашивает: журнал изменений привязан к слежению и
// уходит вместе с ним (ON DELETE CASCADE), то есть это не только «перестать
// следить», но и «забыть, что менялось».
async function fwUnfollow(entityId) {
  if (!await askConfirm('Снять объект с наблюдения?\n\nЗамеченные по нему изменения тоже исчезнут — журнал привязан к слежению.')) return;
  try {
    await api('/api/miniapp/follows/' + Number(entityId), {method: 'DELETE'});
    toast('🔕 Снято с наблюдения');
    FW_ROWS = []; FW_CHANGES = [];
    await loadFollows();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось снять')); }
}

// Дверь из истории проверок: id и тип объекта там уже есть, поэтому наблюдение
// ставится без повторного разбора ссылки.
async function fwFollow(entityId, name) {
  try {
    const r = await api('/api/miniapp/follows', {
      method: 'POST',
      body: JSON.stringify({entity_id: Number(entityId),
                            label: String(name || '').slice(0, 64)}),
    });
    toast(r && r.added === false
      ? '👀 Уже под наблюдением'
      : '📌 Следим: сообщим при смене имени или юзернейма');
    FW_ROWS = []; FW_CHANGES = [];
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось поставить наблюдение')); }
}

// Новое наблюдение с этого экрана: @username, ссылка t.me или номер. Объект,
// который уже проверяли, ставится сразу. Незнакомый уходит на проверку даты
// регистрации, и она сама ставит его под наблюдение, когда узнает объект.
async function fwAddPrompt() {
  const raw = await askPrompt('За кем следить', {
    placeholder: '@username или ссылка t.me/…', type: 'text'});
  const target = String(raw || '').trim();
  if (!target) return;
  try {
    const r = await api('/api/miniapp/follows', {
      method: 'POST', body: JSON.stringify({target: target, check: true})});
    if (r && r.pending) {
      toast('🔍 Проверяю объект — поставлю под наблюдение, как только узнаю его');
    } else {
      toast(r && r.added === false
        ? '👀 Уже под наблюдением'
        : '📌 Следим: сообщим при смене имени или юзернейма');
    }
    FW_ROWS = []; FW_CHANGES = [];
    FW_TAB = 'list';
    await loadFollows();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось поставить наблюдение')); }
}
