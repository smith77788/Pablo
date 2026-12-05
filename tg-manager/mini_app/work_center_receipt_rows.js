const WORK_CENTER_RECEIPT_LABELS = new Map([
  ['favorite','Избранное'], ['importance','Важность'], ['rating','Оценка']
]);
export function renderWorkCenterReceiptRows(results, {esc,num,workCenterTime}) {
    const rows = results.map(r => {
      const title = WORK_CENTER_RECEIPT_LABELS.get(r.operation) || 'Правка контактов';
      const count = n => Number.isSafeInteger(n) && n >= 0 ? num(n) : '—';
      return `<li><h3>${title}</h3><p>${esc(workCenterTime(r.completed_at))}</p>
        <p>Изменено: ${count(r.updated)} · уже так: ${count(r.unchanged)} · недоступно: ${count(r.unavailable)}</p></li>`;
    }).join('');
    return `<ul class="fleet-registry-results">${rows}</ul>`;
}
