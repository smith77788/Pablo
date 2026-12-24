// Сторис аккаунта и его метки с предупреждениями (S3, модуль «аккаунты»).
// В боте это «📖 Сторис» у аккаунта и метки с предупреждениями в его CRM.
// Окно строится здесь же, без разметки в index.html. Тексты из Telegram и
// пометки владельца — данные: всё выводится через esc() или textContent.

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_axt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_axt"></div><div class="_axb"></div></div>';
  bg.querySelector('#_axt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {bg, body: bg.querySelector('._axb'), close, open: () => bg.isConnected};
}

const hint = t => '<div style="font-size:var(--fs-sm);color:var(--hint);margin:6px 0">' + esc(t) + '</div>';
const MEDIA = {photo: 'фото', video: 'видео'};

export async function openAccountStories(accId) {
  const id = Number(accId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const s = sheet('📖 Сторис аккаунта');
  s.body.innerHTML = '<div class="spin-wrap" role="status">Читаем истории…</div>';
  let d;
  try {
    d = await api('/api/miniapp/account/' + id + '/stories');
  } catch (e) {
    if (s.open()) s.body.innerHTML = hint(errRu(e, 'Не удалось прочитать истории'));
    return;
  }
  if (!s.open()) return;
  const list = Array.isArray(d?.stories) ? d.stories : [];
  if (!list.length) { s.body.innerHTML = hint('Активных историй нет.'); return; }
  s.body.innerHTML = hint('Активных историй: ' + list.length)
    + '<div class="lst" style="max-height:44vh;overflow-y:auto">' + list.slice(0, 50).map(st =>
      '<div class="row"><div class="row-body"><div class="row-name">'
      + (st.pinned ? '📌 ' : '') + '№' + Number(st.id) + ' · ' + esc(MEDIA[st.media_type] || st.media_type || 'медиа')
      + (st.date ? ' · ' + esc(new Date(st.date).toLocaleString('ru-RU')) : '')
      + '</div><div class="row-val">' + (st.caption ? esc(String(st.caption).slice(0, 120)) : 'без подписи')
      + '</div></div></div>').join('') + '</div>'
    + '<div style="display:flex;gap:8px;margin-top:10px">'
    + '<button type="button" class="btn btn-s _axe" style="flex:1 1 auto">📥 В чат с ботом</button>'
    + '<button type="button" class="btn btn-d _axd" style="flex:1 1 auto">🗑 Удалить все</button></div>';
  const busy = (b, on, label) => { b.disabled = on; if (label) b.textContent = label; };
  const exp = s.body.querySelector('._axe'), del = s.body.querySelector('._axd');
  exp.onclick = async () => {
    busy(exp, true, 'Отправляем…');
    try {
      const r = await api('/api/miniapp/account/' + id + '/stories/export', {method: 'POST', body: '{}'});
      toast('📥 Файл со списком историй (' + Number(r.count) + ') отправлен в чат с ботом');
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось выгрузить')); }
    if (s.open()) busy(exp, false, '📥 В чат с ботом');
  };
  del.onclick = async () => {
    if (!await askConfirm('Удалить все ' + list.length + ' активных историй аккаунта? Вернуть их будет нельзя.')) return;
    if (!s.open()) return;
    busy(del, true, 'Удаляем…');
    try {
      const r = await api('/api/miniapp/account/' + id + '/stories/delete_all', {method: 'POST', body: '{}'});
      toast('✅ Удалено историй: ' + Number(r.deleted));
      s.close();
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Не удалось удалить'));
      if (s.open()) busy(del, false, '🗑 Удалить все');
    }
  };
}

function chips(box, items, onRemove) {
  box.innerHTML = items.length ? items.map((t, i) =>
    '<span class="badge" style="display:inline-flex;gap:6px;align-items:center;margin:0 6px 6px 0">'
    + esc(t) + '<button type="button" class="_axr" data-i="' + i + '" aria-label="Убрать" '
    + 'style="background:none;border:0;color:var(--hint);padding:0 2px;cursor:pointer">✕</button></span>').join('')
    : '<span style="font-size:var(--fs-sm);color:var(--hint)">Нет</span>';
  box.querySelectorAll('._axr').forEach(b => { b.onclick = () => onRemove(Number(b.dataset.i)); });
}

export async function openAccountMarks(accId) {
  const id = Number(accId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const s = sheet('🏷 Метки и предупреждения');
  s.body.innerHTML = '<div class="spin-wrap" role="status">Загружаем…</div>';
  let d;
  try {
    d = await api('/api/miniapp/account/' + id + '/marks');
  } catch (e) {
    if (s.open()) s.body.innerHTML = hint(errRu(e, 'Не удалось прочитать метки'));
    return;
  }
  if (!s.open()) return;
  const state = {labels: [...(d.labels || [])], warnings: [...(d.warnings || [])]};
  const field = (key, title, note, max) =>
    '<div class="field"><label>' + title + '</label>' + hint(note)
    + '<div class="_axc" data-k="' + key + '"></div>'
    + '<div style="display:flex;gap:6px"><input class="inp _axi" data-k="' + key + '" maxlength="' + max
    + '" placeholder="Добавить" style="flex:1 1 auto"><button type="button" class="btn btn-s _axa" data-k="'
    + key + '">＋</button></div></div>';
  s.body.innerHTML = field('labels', 'Метки', 'Свои пометки: «основной», «для рассылок»', 50)
    + field('warnings', 'Предупреждения', 'Что помнить: «частые флуды», «не использовать для ЛС»', 100)
    + '<div class="_axm" role="status" style="font-size:var(--fs-sm);color:var(--red);min-height:1em"></div>'
    + '<button type="button" class="btn btn-p _axs" style="width:100%;margin-top:8px">Сохранить</button>';
  const draw = k => chips(s.body.querySelector('._axc[data-k="' + k + '"]'), state[k],
    i => { state[k].splice(i, 1); draw(k); });
  const add = k => {
    const inp = s.body.querySelector('._axi[data-k="' + k + '"]');
    const v = inp.value.trim().replace(/\s+/g, ' ');
    if (v && !state[k].includes(v) && state[k].length < 20) state[k].push(v);
    inp.value = ''; draw(k);
  };
  ['labels', 'warnings'].forEach(k => {
    draw(k);
    s.body.querySelector('._axa[data-k="' + k + '"]').onclick = () => add(k);
    s.body.querySelector('._axi[data-k="' + k + '"]').onkeydown = e => { if (e.key === 'Enter') add(k); };
  });
  const save = s.body.querySelector('._axs'), msg = s.body.querySelector('._axm');
  save.onclick = async () => {
    ['labels', 'warnings'].forEach(k => { if (s.body.querySelector('._axi[data-k="' + k + '"]').value.trim()) add(k); });
    save.disabled = true; msg.textContent = '';
    try {
      await api('/api/miniapp/account/' + id + '/marks', {method: 'POST', body: JSON.stringify(state)});
      toast('✅ Метки сохранены');
      s.close();
    } catch (e) {
      if (s.open()) { msg.textContent = errRu(e, 'Не удалось сохранить'); save.disabled = false; }
    }
  };
}
