// Сбои операций за сутки или неделю (GET /api/miniapp/operations/health).
// Жалоба владельца 21.12.2026: операции падают и зависают, а увидеть, что
// именно ломается, можно было только открыв десятки карточек. Здесь — сводка
// по типам: упали, зависли, без итога, и самые частые ошибки. Только чтение.
const nf = new Intl.NumberFormat('ru');

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function line(row) {
  const parts = [];
  if (row.failed) parts.push('упало ' + nf.format(row.failed));
  if (row.partial) parts.push('частично ' + nf.format(row.partial));
  if (row.stuck) parts.push('зависло ' + nf.format(row.stuck));
  if (row.no_outcome) parts.push('целей без итога ' + nf.format(row.no_outcome));
  return parts.join(' · ');
}

export function renderOperationHealth(host, body) {
  host.replaceChildren();
  const t = body.totals || {};
  const bad = (t.failed || 0) + (t.partial || 0) + (t.stuck || 0);
  host.append(el('p', bad || t.no_outcome
    ? `Из ${nf.format(t.total || 0)} операций: упало ${nf.format(t.failed || 0)}, `
      + `частично ${nf.format(t.partial || 0)}, зависло ${nf.format(t.stuck || 0)}. `
      + `Целей без итога: ${nf.format(t.no_outcome || 0)}.`
    : `Сбоев нет: ${nf.format(t.total || 0)} операций прошли без ошибок.`));
  const rows = (body.types || []).filter(r => r.failed || r.partial || r.stuck || r.no_outcome);
  if (rows.length) {
    const list = el('ul');
    for (const r of rows) {
      const item = el('li');
      item.append(el('b', r.label || r.op_type), document.createTextNode(': ' + line(r)));
      list.append(item);
    }
    host.append(list);
  }
  if ((body.errors || []).length) {
    host.append(el('p', 'Частые ошибки', 'sub'));
    const list = el('ul');
    for (const e of body.errors) {
      const item = el('li');
      item.append(el('b', `${e.label || e.op_type} ×${nf.format(e.count)}`),
        document.createTextNode(': ' + (e.error || '')));
      list.append(item);
    }
    host.append(list);
  }
  // Причины по целям: у частичной операции её текст — сводка, а не причина.
  if ((body.reasons || []).length) {
    host.append(el('p', 'Причины по целям', 'sub'));
    const list = el('ul');
    for (const r of body.reasons) {
      const item = el('li');
      item.append(el('b', `${r.label || r.op_type} ×${nf.format(r.count)}`),
        document.createTextNode(': ' + (r.reason || r.code)));
      list.append(item);
    }
    host.append(list);
  }
  // Прогрев, активность и сетка контента идут мимо очереди операций, в
  // списке операций их нет — здесь их итоги из собственных журналов.
  const bg = body.background || [];
  if (bg.length) {
    host.append(el('p', 'Фоновая работа', 'sub'));
    const list = el('ul');
    for (const b of bg) {
      const item = el('li');
      let text = `: прошло ${nf.format(b.ok)}, упало ${nf.format(b.failed)}`;
      if (b.error) text += '. Чаще всего: ' + b.error;
      item.append(el('b', b.label || b.engine), document.createTextNode(text));
      list.append(item);
    }
    host.append(list);
  }
}

let reportUrl = '';

async function load() {
  const host = document.getElementById('opsHealthReport');
  if (!host) return;
  host.textContent = 'Считаем…';
  try {
    const days = document.getElementById('opsHealthDays').value;
    renderOperationHealth(host, await api(reportUrl + '?days=' + days));
  } catch (e) { host.textContent = e?.message || 'Отчёт недоступен'; }
}

// Блок создаётся из скрипта: монолит index.html расти не может (бюджет слоёв),
// а экран операций входит в первое открытие — поэтому весь код блока здесь.
// Адрес отчёта приходит с экрана операций: так ручку видит проверка «маршрут
// нажимается на экране» (tests/test_routes_the_owner_can_reach.py).
export function mount(before, url) {
  reportUrl = url;
  let box = document.getElementById('opsHealth');
  if (!box) {
    box = el('details', null, 'card');
    box.id = 'opsHealth';
    box.style.margin = '6px 16px';
    const summary = el('summary', 'Сбои операций');
    summary.style.cssText = 'min-height:44px;align-content:center;cursor:pointer;font-weight:600';
    const pick = el('select', null, 'inp');
    pick.id = 'opsHealthDays';
    pick.append(new Option('Сутки', '1'), new Option('Неделя', '7'));
    const host = el('div');
    host.id = 'opsHealthReport';
    host.setAttribute('role', 'status');
    box.append(summary, pick, host);
    box.addEventListener('toggle', () => { if (box.open) load(); });
    pick.addEventListener('change', () => load());
    before.before(box);
  }
  box.open = false;
  box.hidden = before.hidden;
}
