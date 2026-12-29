// SEO-пульс бота (S3, seo): то же, что «🔍 SEO» и «📜 История» у бота в боте.
// Проверка берёт профиль бота у Telegram, история — общая с ботом. Сверху —
// оценка, лучшая и худшая, и что изменилось с прошлой проверки. Советы и
// подписи приходят с сервера и выводятся через esc().

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_spt">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_spt"></div><div class="_spb"></div></div>';
  bg.querySelector('#_spt').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._spb'), close};
}

function color(score) {
  return score >= 75 ? 'var(--green)' : score >= 45 ? 'var(--orange)' : 'var(--red)';
}

function delta(d) {
  if (d === null || d === undefined) return '';
  if (d > 0) return ' <span style="color:var(--green)">↗ +' + d + '</span>';
  if (d < 0) return ' <span style="color:var(--red)">↘ ' + d + '</span>';
  return ' <span class="li-sub">→ 0</span>';
}

function list(title, items) {
  if (!items || !items.length) return '';
  return '<div class="row-name" style="margin-top:10px">' + title + '</div>'
    + items.map(t => '<div class="li-sub" style="white-space:normal;padding:2px 0">' + esc(t) + '</div>').join('');
}

function render(s, botId, d) {
  if (d.locked) {
    s.body.innerHTML = UI.alert({severity:'medium', title:'SEO-пульс — с тарифа Starter',
      detail:'Проверка бота и история оценок откроются после смены тарифа.',
      buttonHtml: UI.button('Тарифы и оплата', 'openBilling')});
    return;
  }
  const checks = d.checks || [];
  const head = checks.length
    ? '<div style="display:flex;gap:12px;align-items:baseline;margin-bottom:6px">'
      + '<div style="font-size:28px;font-weight:700;color:' + color(d.latest) + '">' + d.latest + '<span class="li-sub">/100</span></div>'
      + '<div class="li-sub">лучшая ' + d.best + ' · худшая ' + d.worst + ' · проверок ' + d.count + '</div></div>'
    : '<div class="li-sub" style="white-space:normal;margin-bottom:6px">Проверок ещё не было. Проверка смотрит имя, описания, команды и аудиторию бота.</div>';
  const tips = checks.length ? checks[0].tips : [];
  s.body.innerHTML = head
    + '<button type="button" class="btn btn-p _spc" style="width:100%;margin:6px 0">🔍 Проверить сейчас</button>'
    + list('✅ Исправлено с прошлой проверки', d.fixed)
    + list('⚠️ Появилось с прошлой проверки', d.appeared)
    + list('💡 Что улучшить', tips)
    + (checks.length ? '<div class="row-name" style="margin-top:10px">История</div>'
      + checks.map(c => '<div class="li-sub" style="padding:2px 0">' + esc(c.checked_at ? ago(c.checked_at) : '—')
        + ' · <b style="color:' + color(c.score) + '">' + c.score + '</b>' + delta(c.delta) + '</div>').join('') : '');
  const btn = s.body.querySelector('._spc');
  btn.onclick = async () => {
    btn.disabled = true; btn.textContent = '⏳ Проверяю…';
    try {
      const r = await api('/api/miniapp/seo/bot/' + encodeURIComponent(botId) + '/check', {method: 'POST'});
      toast('📈 SEO-оценка: ' + r.score + '/100');
      render(s, botId, r);
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Не удалось проверить SEO бота'));
      btn.disabled = false; btn.textContent = '🔍 Проверить сейчас';
    }
  };
}

export default async function openSeoPulse(botId) {
  const s = sheet('📈 SEO-пульс бота');
  s.body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/seo/history?type=bot&id=' + encodeURIComponent(botId));
    render(s, botId, d);
  } catch (e) { s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось загрузить историю')) + '</div>'; }
}
