let revision = 0;

export async function renderFactoryNamePreview(prefix, endpoint, api, esc, errRu) {
  const ticket = ++revision, isBot = prefix === 'bf';
  const title = (document.getElementById(isBot?'bfName':'cfTitle')?.value || '').trim();
  const unameTpl = (document.getElementById(isBot?'bfUsername':'cfUname')?.value || '').trim();
  const box = document.getElementById(isBot?'bfPreview':'cfPreview');
  if (!box) return;
  if (!title && !unameTpl) { box.innerHTML = '<div style="font-size:12px;color:var(--hint)">Введите название и/или шаблон @username для предпросмотра.</div>'; return; }
  const mode = () => !isBot && !!document.getElementById('cfExactUname')?.checked;
  const count = () => document.querySelectorAll('#cfAccts .ca-acc-cb:checked').length *
    Math.max(1, parseInt(document.getElementById('cfCount')?.value) || 1);
  const exact = mode(), exactCount = count();
  const fresh = () => ticket === revision
    && unameTpl === (document.getElementById(isBot?'bfUsername':'cfUname')?.value || '').trim()
    && exact === mode() && (!exact || exactCount === count());
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const r = await api(endpoint, {method:'POST', body:JSON.stringify({
      title, username_template: unameTpl, count: 8, for_bot: isBot, username_exact: exact, exact_count: exactCount,
    })});
    if (!fresh()) {
      if (ticket === revision) box.textContent = 'Шаблон или количество изменились. Откройте предпросмотр ещё раз.';
      return;
    }
    const items = (r && r.items) || [];
    if (!items.length) { box.innerHTML = '<div class="empty-inline">Вариантов пока нет</div>'; return; }
    box.innerHTML =
      '<div style="font-size:12px;color:var(--hint);margin-bottom:4px">Так будут названы первые ресурсы:</div>'
      + '<div style="background:var(--bg2);border:1px solid var(--sep);border-radius:10px;padding:8px 12px">'
      + items.map((it,i)=>`<div style="display:flex;justify-content:space-between;gap:8px;font-size:13px;padding:2px 0;${i?'border-top:1px solid var(--sep)':''}">`
          + `<span style="color:var(--text)">${esc(it.title||'—')}</span>`
          + `<span style="color:var(--accent)">${esc(it.username||'')}</span></div>`).join('')
      + '</div>';
  } catch(e) { if (fresh()) box.innerHTML = `<div style="font-size:12px;color:var(--red)">${esc(errRu(e,'Ошибка'))}</div>`; }
}

