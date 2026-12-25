// Scheduled preview: exact selected owner resources, read-only receipt and
// rendering. Mutation handlers remain in channel_manage.js.
function scheduledPreviewIds(raw) {
  if (!Array.isArray(raw) || !raw.length || raw.length > 50) return null;
  const ids = [];
  for (const value of raw) {
    if (!['string','number'].includes(typeof value)) return null;
    const id = Number(value);
    if (!Number.isSafeInteger(id) || !id ||
        (typeof value === 'string' && String(id) !== value)) return null;
    ids.push(id);
  }
  return [...new Set(ids)];
}

function scheduledPreviewReceipt(d, selected) {
  if (d?.ok !== true || !Array.isArray(d.items) || !Number.isSafeInteger(d.total) ||
      d.total < d.items.length || (d.total && !d.items.length) ||
      !Array.isArray(d.selection) || d.selection.length !== selected.length ||
      selected.some(n=>!d.selection.includes(String(n)))) return false;
  const seen = new Set();
  return d.items.every(r => {
    if (!r || !Number.isSafeInteger(r.id) || r.id <= 0 || seen.has(r.id) ||
        !Number.isSafeInteger(r.channel_id) || !selected.includes(r.channel_id) ||
        typeof r.text !== 'string' || typeof r.title !== 'string' || typeof r.slot_at !== 'string') return false;
    seen.add(r.id);
    return true;
  });
}

async function loadChScheduled(chId, boxId) {
  const view = _chScheduledView, box = document.getElementById(boxId);
  if (!view || !box || view.box !== box || view.chId !== chId) return;
  const request = view.request = {};
  const current = () => _chScheduledView === view && view.request === request &&
    view.scope === _editorAuth() && view.scope.proof === _deviceProof && view.scope.token === TK &&
    view.modal.classList.contains('show') && document.getElementById(boxId) === box;
  if (!current()) return;
  let d;
  try {
    d = await api('/api/miniapp/channels/scheduled_posts?limit=200&channel_ids=' + encodeURIComponent(view.ids.join(',')),
                  {editorScope:view.scope, editorActive:current});
    if (!current()) return;
    if (!scheduledPreviewReceipt(d, view.ids)) throw new Error('Отложенные публикации не загрузились');
  } catch (e) {
    if (!current()) return;
    box.innerHTML = errHtml(errRu(e, 'Отложенные публикации не загрузились'),
                            retryCall('loadChScheduled', chId ? Number(chId) : null, boxId));
    return;
  }
  const rows = d.items, total = d.total;
  const head = `<div class="sec" style="margin-top:8px">Стоит в отложенных${total ? ' · ' + num(total) : ''}</div>`;
  if (!rows.length) { box.innerHTML = head + '<div class="lst" style="padding:12px 14px;font-size:var(--fs-md);color:var(--hint)">Пока ничего не стоит.</div>'; return; }
  const chs = [...new Set(rows.map(r => r.channel_id))];
  box.innerHTML = head + '<div class="lst">' + rows.slice(0, 30).map(r => `<div class="li">
      <div class="ava ava-purple">🗓</div>
      <div class="li-body"><div class="li-name">${esc((r.text || 'Пост').slice(0, 60))}</div>
      <div class="li-sub">${esc(_cmWhen(r.slot_at))}${chId ? '' : ' · ' + esc(r.title || '')}</div></div></div>`).join('') + '</div>'
    + (total > Math.min(30,rows.length) ? `<div style="padding:2px 14px 6px;font-size:var(--fs-xs);color:var(--hint)">Показаны ближайшие ${Math.min(30,rows.length)} из ${num(total)}</div>` : '')
    + (total > rows.length
        ? '<p class="hint">Неполный список. Чтобы снять публикации, выберите меньше каналов.</p>'
        : `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="clearChScheduled([${chs.join(',')}])">✖ Снять ещё не вышедшие${total>30?' (все подтверждённые в выбранных каналах)':''}</button>`);
}
