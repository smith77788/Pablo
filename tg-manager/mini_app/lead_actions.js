// Действия над новым пользователем (S3, lead_actions): то же, что кнопки
// уведомления в боте — в CRM, стадия, заметка, напоминание, ⭐, и выбор
// аккаунта-менеджера. Окно строится здесь; имена людей — данные, через esc().

const STAGES = [['lead', 'Лид'], ['contact', 'Контакт'], ['proposal', 'Предложение'],
  ['negotiation', 'Переговоры'], ['won', 'Выиграно'], ['lost', 'Проиграно']];
const REMIND = [['1h', 'через час'], ['3h', 'через 3 часа'], ['1d', 'завтра'],
  ['3d', 'через 3 дня'], ['7d', 'через неделю']];

function sheet(title) {
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  bg.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="_lat">'
    + '<div class="modal-x" role="button" tabindex="0" aria-label="Закрыть">✕</div>'
    + '<div class="modal-title" id="_lat"></div><div class="_lab"></div></div>';
  bg.querySelector('#_lat').textContent = title;
  const close = () => bg.remove();
  bg.querySelector('.modal-x').onclick = close;
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  return {body: bg.querySelector('._lab'), close, open: () => bg.isConnected};
}

const btn = (cls, label) => '<button type="button" class="btn btn-s ' + cls
  + '" style="flex:1 1 auto;min-width:120px">' + label + '</button>';

async function act(id, path, body, done) {
  try {
    const r = await api('/api/miniapp/lead/' + id + '/' + path,
      {method: 'POST', body: JSON.stringify(body || {})});
    toast(done(r));
    return r;
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не получилось')); return null; }
}

export function openLeadCard(lead, onChange) {
  const id = Number(lead?.id);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const who = lead.username ? '@' + lead.username : (lead.name || 'ID ' + lead.tg_user_id);
  const s = sheet('👤 ' + who);
  const changed = () => { if (typeof onChange === 'function') onChange(); };
  s.body.innerHTML = '<div class="li-sub" style="white-space:normal;margin-bottom:8px">'
    + esc([lead.source, lead.source_title, lead.status, lead.in_crm ? 'в CRM' : ''].filter(Boolean).join(' · '))
    + '</div><div style="display:flex;gap:6px;flex-wrap:wrap">'
    + btn('_lacrm', '📇 В CRM') + btn('_lafav', '⭐ Избранное') + '</div>'
    + '<div class="field" style="margin-top:10px"><label>Стадия сделки</label><div style="display:flex;gap:6px;flex-wrap:wrap">'
    + STAGES.map(([k, l]) => '<button type="button" class="btn btn-s _last" data-k="' + k + '">' + l + '</button>').join('')
    + '</div></div><div class="field"><label>Напомнить связаться</label><div style="display:flex;gap:6px;flex-wrap:wrap">'
    + REMIND.map(([k, l]) => '<button type="button" class="btn btn-s _larem" data-k="' + k + '">' + l + '</button>').join('')
    + '</div></div><div class="field"><label>Заметка в CRM</label>'
    + '<textarea class="inp _lanote" rows="2" maxlength="1000" placeholder="Что важно помнить о человеке" style="width:100%"></textarea>'
    + '<button type="button" class="btn btn-p _lasave" style="width:100%;margin-top:6px">Сохранить заметку</button></div>';
  const q = sel => s.body.querySelector(sel);
  q('._lacrm').onclick = async () => {
    if (await act(id, 'crm', {}, r => r.created ? '📇 В CRM: «' + r.stage_label + '»' : 'Уже в CRM: «' + r.stage_label + '»')) changed();
  };
  q('._lafav').onclick = () => act(id, 'favorite', {}, r => r.favorite ? '⭐ В избранном' : 'Убран из избранного');
  s.body.querySelectorAll('._last').forEach(b => {
    b.onclick = async () => { if (await act(id, 'stage', {stage: b.dataset.k}, r => '🎯 Стадия: «' + r.stage_label + '»')) changed(); };
  });
  s.body.querySelectorAll('._larem').forEach(b => {
    b.onclick = () => act(id, 'remind', {key: b.dataset.k}, r => '⏰ Напомню ' + r.label);
  });
  q('._lasave').onclick = async () => {
    const text = q('._lanote').value.trim();
    if (!text) { toast('Напишите заметку'); return; }
    if (await act(id, 'note', {text}, () => '📝 Заметка сохранена в CRM')) { q('._lanote').value = ''; changed(); }
  };
}

export async function openLeadManager(onChange) {
  const s = sheet('👩‍💼 Аккаунт-менеджер');
  s.body.innerHTML = '<div class="spin-wrap" role="status">Загружаем аккаунты…</div>';
  let d;
  try { d = await api('/api/miniapp/leads/manager_candidates'); }
  catch (e) { if (s.open()) s.body.innerHTML = '<div class="li-sub">' + esc(errRu(e, 'Не удалось загрузить')) + '</div>'; return; }
  if (!s.open()) return;
  const accs = Array.isArray(d.accounts) ? d.accounts : [];
  if (!accs.length) { s.body.innerHTML = '<div class="li-sub" style="white-space:normal">Нет включённых аккаунтов с сессией. Подключите аккаунт — им менеджер пишет людям.</div>'; return; }
  s.body.innerHTML = '<div class="li-sub" style="white-space:normal;margin-bottom:8px">От этого аккаунта менеджер пишет новым людям и принимает их ответы.</div>'
    + '<div class="lst">' + accs.map(a => '<div class="row tap _lam" role="button" tabindex="0" data-id="' + Number(a.id) + '"><div class="row-body"><div class="row-name">'
      + esc(a.label) + (Number(a.id) === Number(d.current) ? ' ✓' : '') + '</div></div></div>').join('') + '</div>';
  s.body.querySelectorAll('._lam').forEach(r => {
    r.onclick = async () => {
      try {
        await api('/api/miniapp/leads/manager', {method: 'POST', body: JSON.stringify({account_id: Number(r.dataset.id)})});
        toast('👩‍💼 Менеджер назначен');
        s.close();
        if (typeof onChange === 'function') onChange();
      } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось назначить')); }
    };
  });
}
