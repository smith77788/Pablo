// Слежение за объектами (S3, reg_checker): то же, что «📌 Следить» и /follows
// в боте. Когда у объекта меняется имя или username, бот пишет владельцу.
// Окно строится здесь; имена объектов — данные, через esc().

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_eft">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_eft"></div><div class="_efb"></div></div>';
  bg.querySelector('#_eft').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._efb'), close};
}

const ICO = {channel: '📢', supergroup: '👥', group: '👥', bot: '🤖'};

function render(s, items) {
  s.body.innerHTML = '<div class="li-sub" style="white-space:normal;margin-bottom:8px">Когда у объекта меняется имя или username, бот напишет вам. Следить можно за тем, что уже разбирали.</div>'
    + '<div style="display:flex;gap:6px;margin-bottom:8px"><input class="inp _eft" maxlength="64" placeholder="@username или номер" style="flex:1;min-width:0">'
    + '<button type="button" class="btn btn-p _efa">Следить</button></div>'
    + (items.length ? items.map(it => '<div class="row" style="padding:8px 0;border-top:1px solid var(--sep);display:flex;gap:8px;align-items:center">'
      + '<div style="flex:1;min-width:0"><div class="row-name">' + (ICO[it.entity_type] || '👤') + ' ' + esc(it.name || (it.username ? '@' + it.username : String(it.entity_id))) + '</div>'
      + '<div class="li-sub">' + esc([it.username ? '@' + it.username : '', it.label, it.checked_at ? 'проверен ' + ago(it.checked_at) : 'ещё не проверяли'].filter(Boolean).join(' · ')) + '</div></div>'
      + '<button type="button" class="btn btn-o _efr" data-id="' + esc(String(it.entity_id)) + '">Не следить</button></div>').join('')
      : '<div class="li-sub" style="padding:8px 0">Пока ни за кем не следите.</div>');
  const add = async () => {
    const v = s.body.querySelector('._eft').value.trim();
    if (!v) { toast('Укажите @username или номер'); return; }
    try {
      const r = await api('/api/miniapp/follows', {method: 'POST', body: JSON.stringify({target: v})});
      toast(r.added ? '📌 Слежу' : 'Уже в списке слежения');
      render(s, r.items || []);
    } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось добавить')); }
  };
  s.body.querySelector('._efa').onclick = add;
  s.body.querySelector('._eft').onkeydown = e => { if (e.key === 'Enter') add(); };
  s.body.querySelectorAll('._efr').forEach(b => {
    b.onclick = async () => {
      try {
        const r = await api('/api/miniapp/follows/' + encodeURIComponent(b.dataset.id), {method: 'DELETE'});
        toast('🔕 Больше не слежу');
        render(s, r.items || []);
      } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось убрать')); }
    };
  });
}

export async function openFollows() {
  const s = sheet('📌 За кем слежу');
  s.body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/follows');
    render(s, d.items || []);
  } catch (e) { s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось загрузить список')) + '</div>'; }
}
