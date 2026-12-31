// «Что дальше» на карточке объекта (services/object_next, /api/miniapp/object/<вид>/<id>/next).
// Сервер по состоянию самого аккаунта, канала или бота выбирает до трёх шагов в другие модули, каждый
// с причиной. Шаг только открывает штатное окно модуля — то же, что кнопка ниже на карточке:
// предпросмотр, подтверждение и проверки флота остаются у модуля. Подписи и причины — данные
// сервера, в разметку идут через textContent.

export default async function objectNext(kind, id, box, current) {
  if (!box || !/^(account|channel|bot)$/.test(kind) || !/^-?[1-9]\d*$/.test(String(id))) return;
  const alive = () => box.isConnected && (!current || current());
  let d;
  try {
    d = await api('/api/miniapp/object/' + kind + '/' + encodeURIComponent(String(id)) + '/next');
  } catch (_) {
    return; // подсказки — не главное на карточке: без них она работает как раньше
  }
  if (!alive()) return;
  const steps = (d && Array.isArray(d.steps) ? d.steps : [])
    .filter(s => s && typeof s.fn === 'string' && typeof window[s.fn] === 'function');
  box.replaceChildren();
  if (!steps.length) return;
  const head = document.createElement('div');
  head.className = 'sec';
  head.style.marginTop = '8px';
  head.textContent = 'Что дальше';
  const list = document.createElement('div');
  list.className = 'lst';
  for (const s of steps) {
    const row = document.createElement('div');
    row.className = 'li tap';
    row.setAttribute('role', 'button');
    row.tabIndex = 0;
    const body = document.createElement('div');
    body.className = 'li-body';
    const name = document.createElement('div');
    name.className = 'li-name';
    name.textContent = String(s.label || '');
    const sub = document.createElement('div');
    sub.className = 'li-sub';
    sub.textContent = String(s.reason || '');
    body.append(name, sub);
    const chev = document.createElement('span');
    chev.className = 'chev';
    chev.textContent = '›';
    row.append(body, chev);
    const go = () => {
      if (!alive() || typeof window[s.fn] !== 'function') return;
      const args = Array.isArray(s.args) ? s.args : [];
      try { window[s.fn](...args); } catch (_) { toast('⚠️ Не удалось открыть'); }
    };
    row.onclick = go;
    row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } };
    list.append(row);
  }
  box.append(head, list);
}
