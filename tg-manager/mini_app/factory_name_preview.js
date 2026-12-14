let revision = 0;

export async function renderFactoryNamePreview(prefix, endpoint, api, esc, errRu, view) {
  const root=document.getElementById('s-chanfactory');
  const current=()=>prefix!=='cf' || (root.cfVersion===view && root.classList.contains('show'));
  if (!current()) return;
  const ticket = ++revision, isBot = prefix === 'bf';
  const field = id => (document.getElementById(id)?.value || '').trim();
  const snapshot = () => {
    const title = field(isBot?'bfName':'cfTitle'), username_template = field(isBot?'bfUsername':'cfUname');
    const exact = !isBot && !!document.getElementById('cfExactUname')?.checked;
    const total = document.querySelectorAll((isBot?'#bfAccts':'#cfAccts')+' .ca-acc-cb:checked').length
      * Math.max(1, parseInt(field(isBot?'bfCount':'cfCount')) || 1);
    const ordered = !exact && !!username_template && field(isBot?'bfNameMode':'cfNameMode') === 'keywords';
    return {title, username_template, count:8, for_bot:isBot, username_exact:exact, exact_count:total,
      username_ordered:ordered, ordered_count:total, bot_username_suffix:isBot?field('bfSuffix')||'bot':undefined};
  };
  const sent = snapshot(), payload = JSON.stringify(sent);
  const box = document.getElementById(isBot?'bfPreview':'cfPreview');
  if (!box) return;
  if (!sent.title && !sent.username_template) { box.textContent = 'Введите название или шаблон @ для предпросмотра.'; return; }
  const fresh = () => current() && ticket === revision && payload === JSON.stringify(snapshot());
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const r = await api(endpoint, {method:'POST', body:payload});
    if (!fresh()) {
      if (current() && ticket === revision) box.textContent = 'Шаблон или количество изменились. Откройте предпросмотр ещё раз.';
      return;
    }
    const items = (r && r.items) || [];
    if (!items.length) { box.innerHTML = '<div class="empty-inline">Вариантов пока нет</div>'; return; }
    box.innerHTML =
      '<div style="font-size:var(--ui-fs-sm);color:var(--hint);margin-bottom:4px">Так будут названы первые ресурсы:</div>'
      + '<div style="background:var(--bg2);border:1px solid var(--sep);border-radius:10px;padding:8px 12px">'
      + items.map((it,i)=>`<div style="display:flex;justify-content:space-between;gap:8px;font-size:var(--ui-fs-sm);padding:2px 0;${i?'border-top:1px solid var(--sep)':''}">`
          + `<span style="color:var(--text)">${esc(it.title||'—')}</span>`
          + `<span style="color:var(--accent)">${esc(it.username||'')}</span></div>`).join('')
      + '</div>';
  } catch(e) { if (fresh()) box.innerHTML = `<div style="font-size:var(--ui-fs-sm);color:var(--red)">${esc(errRu(e,'Ошибка'))}</div>`; }
}

