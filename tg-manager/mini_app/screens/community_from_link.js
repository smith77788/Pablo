// Конструктор сообществ → «Сообщество из ссылки»: канал или сайт владельца
// превращается в чат с разделами и базой знаний (community_designer.from_link).
function cbFromLinkCard() {
  return _cbCard('<div style="font-weight:600;margin-bottom:6px">🔗 Чат из вашего канала или сайта</div>' +
    _cbHint('Дайте ссылку. ИИ прочитает открытые публикации, соберёт разделы чата и базу знаний, и бот будет отвечать по ней с первого дня.') +
    '<input id="cbl-link" class="inp" aria-label="Ссылка на канал или сайт" placeholder="@канал или https://сайт.ru">' +
    _cbBtn('✨ Собрать чат', 'cbFromLink()') + '<div id="cbl-out"></div>');
}
async function cbFromLink() {
  const link = _cbVal('cbl-link').trim(), out = document.getElementById('cbl-out');
  if (!link) { toast('Вставьте ссылку на канал или сайт'); return; }
  if (CB.linkBusy) return;
  CB.linkBusy = true;
  out.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>' + _cbHint('Читаю публикации и собираю чат. Это займёт до двух минут.');
  try {
    const r = await api('/api/miniapp/cb/from_link', {method: 'POST', body: JSON.stringify({link})});
    CB.overview = Object.assign(CB.overview || {}, await api('/api/miniapp/cb/overview'));
    const n = r.sections.reduce((s, x) => s + x.posts.length, 0);
    out.innerHTML = `<div style="font-weight:600;margin-top:12px">${esc(r.title)}</div>` +
      _cbHint(`Разделов: ${r.sections.length}, ответов в базе знаний: ${n}`) +
      r.sections.map(s => `<div style="margin-top:8px">${esc(s.title)}</div>` + (s.posts.length ? _cbHint(s.posts.join(' · ')) : '')).join('') +
      _cbBtn('🚀 Создать этот чат', UI.call('cbFromLinkCreate', r.key)) +
      _cbHint('В Telegram пока ничего не создано. Проект сохранён в ваших шаблонах.');
  } catch (e) { out.innerHTML = _cbErr(e, 'Не удалось собрать чат'); }
  finally { CB.linkBusy = false; }
}
function cbFromLinkCreate(key) { cbWizardStart(); CB.wizard.template = key; cbWizardRender(); }
