const botThumbs = new Map(), botThumbRequests = new Map();
let botThumbSession, botThumbObserver, botThumbPending = [], botThumbLoading = 0;

export function setupCompactBotCards(wrap, api, getSession) {
  botThumbObserver?.disconnect();
  botThumbPending = [];
  if (botThumbSession !== getSession()) {
    botThumbSession = getSession();
    botThumbs.clear();
    botThumbRequests.clear();
  }
  if (!getSession() || typeof IntersectionObserver !== 'function') return;

  const draw = (node, value) => {
    if (!value || !node.isConnected || node.querySelector('img')) return;
    const img = new Image();
    img.alt = '';
    img.onerror = () => img.remove();
    img.src = 'data:image/jpeg;base64,' + value;
    node.append(img);
  };
  const drain = () => {
    while (botThumbLoading < 3 && botThumbPending.length) {
      const node = botThumbPending.shift(), id = node.dataset.botPhoto, session = getSession();
      if (!node.isConnected || session !== botThumbSession) continue;
      const saved = botThumbs.get(id);
      if (saved && saved.until > Date.now()) { draw(node, saved.value); continue; }
      const previous = botThumbRequests.get(id);
      if (previous) {
        previous.then(value => { if (session === getSession()) draw(node, value); });
        continue;
      }
      botThumbLoading++;
      const job = api('/api/miniapp/bot/' + id + '/avatar', {timeoutMs:7500}).then(r => {
        if (session !== getSession() || session !== botThumbSession) return null;
        const value = typeof r?.avatar === 'string' && /^[A-Za-z0-9+/=]{1,87400}$/.test(r.avatar) ? r.avatar : null;
        botThumbs.set(id, {value, until: Date.now() + (value ? 300000 : 30000)});
        if (botThumbs.size > 64) botThumbs.delete(botThumbs.keys().next().value);
        return value;
      }).catch(() => null).finally(() => {
        if (botThumbRequests.get(id) === job) botThumbRequests.delete(id);
        botThumbLoading--;
        drain();
      });
      botThumbRequests.set(id, job);
      job.then(value => { if (session === getSession()) draw(node, value); });
    }
  };
  const observer = new IntersectionObserver(entries => {
    if (botThumbObserver !== observer) return;
    for (const entry of entries) if (entry.isIntersecting) {
      observer.unobserve(entry.target);
      botThumbPending.push(entry.target);
    }
    drain();
  });
  botThumbObserver = observer;
  wrap.querySelectorAll('[data-bot-photo]').forEach(node => observer.observe(node));
}


export function renderCompactBotCards(wrap, list, {
  gradients, selected, checked, dead, unknown, selecting, resourceId, menuButton, escape, format, choose, open, api, getSession
}) {
  wrap.className = 'bot-cards bc-grid';
  if (!document.getElementById('bot-compact-rules')) {
    const style = document.createElement('style');
    style.id = 'bot-compact-rules';
    style.textContent = `.bc-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,306px),1fr))}.bc-card{display:flex;align-items:center;min-width:0;background:var(--bg2);border:1px solid var(--border);border-radius:12px;padding-right:4px}.bc-open{display:flex;align-items:center;gap:8px;min-width:0;flex:1;min-height:64px;border:0;background:none;padding:6px 8px;color:var(--text);text-align:left;font:inherit;cursor:pointer}.bc-open[aria-pressed=true]{box-shadow:inset 0 0 0 2px var(--accent)}.bc-ava{position:relative;display:grid;place-items:center;flex:0 0 36px;height:36px;overflow:hidden;border-radius:9px;color:white;font-size:var(--ui-fs-sm);font-weight:700}.bc-ava img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}.bc-copy{display:grid;gap:2px;min-width:0;flex:1}.bc-name{font-size:var(--ui-fs-sm);font-weight:700;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere}.bc-handle{font-size:var(--ui-fs-xs);color:var(--hint);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.bc-meta{display:flex;align-items:center;gap:4px 7px;flex-wrap:wrap;font-size:var(--ui-fs-xs);color:var(--hint)}.bc-meta .badge{font-size:var(--ui-fs-xs);padding:2px 5px}`;
    document.head.append(style);
  }
  wrap.innerHTML = list.map(b=>{
    // Показываем ИМЯ бота (first_name) как основную подпись, @username — второй
    // строкой (раньше выводился только @username, имя не было видно вовсе).
    const name = b.first_name || (b.username?'@'+b.username:'Бот #'+b.bot_id);
    // Второй username на app/ai/agent/game (Telegram, 2026) — рядом с основным.
    const handle = [(b.first_name && b.username) ? '@'+b.username : '',
                    b.extra_username ? '@'+b.extra_username : ''].filter(Boolean).join(' · ');
    const initials = Array.from((b.first_name || b.username || 'Бот').replace(/^@/, '')).slice(0,2).join('').toUpperCase();
    const grad = gradients[b.bot_id % gradients.length];
    const active = b.is_active, sel = selected.has(b.bot_id);
    const id = resourceId(b);
    const h = b.health || {}, chk = checked[b.bot_id];
    const label = chk === dead ? 'Токен отозван'
      : chk === unknown ? 'Не ответил'
      : h.label && h.state && h.state !== 'ok' && (active || h.state === 'dead') ? h.label
      : active ? 'Активен' : 'На паузе';
    const badge = `<span class="badge ${active && label === 'Активен' ? 'b-gr' : 'b-gy'}">${escape(label)}</span>`;

    const photo = b.is_owned === true && /^[1-9]\d*$/.test(id) ? `data-bot-photo="${escape(id)}"` : '';
    return `<div class="bc-card" ${!selecting && id ? `data-resource-node="${escape(id)}"` : ''} ${sel ? 'aria-current="true"' : ''}>
      <button type="button" class="bc-open" ${selecting ? `aria-pressed="${sel}"` : ''} data-bot-id="${escape(id || String(b.bot_id))}">
        <span class="bc-ava" aria-hidden="true" style="background:${grad}" ${photo}>${escape(initials)}</span>
        <span class="bc-copy">
          <span class="bc-name">${escape(name)}</span>
          ${handle ? `<span class="bc-handle">${escape(handle)}</span>` : ''}
          <span class="bc-meta"><span>${format(b.subscriber_count || 0)} подписч.</span>${badge}${selecting ? `<span>${sel ? '✓ Выбран' : 'Выбрать'}</span>` : ''}</span>
        </span>
      </button>
      ${!selecting && id ? menuButton() : ''}
    </div>`;
  }).join('');

  wrap.querySelectorAll('[data-bot-id]').forEach((button, i) => {
    const bot = list[i];
    button.onclick = event => selecting ? choose(bot.bot_id, event) : open(button.dataset.botId);
  });
  setupCompactBotCards(wrap, api, getSession);
}
