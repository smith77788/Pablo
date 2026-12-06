// Signed read-only Geo ledger projection. This never reads Telegram or infers
// the number of targets that belonged to any particular operation attempt.
const rows = [
  ['created_confirmed', 'Создано по журналу'],
  ['existing_confirmed', 'Подключено существующих'],
  ['failed', 'С ошибкой'],
  ['pending', 'Ожидают'],
  ['in_progress', 'В работе по журналу'],
  ['cancelled', 'Отменено'],
  ['unresolved', 'Нужна сверка'],
];
const valid = n => Number.isSafeInteger(n) && n >= 0;

function parse(payload) {
  const c = payload?.counters;
  if (payload?.ok !== true || payload.version !== 1 || c?.scope !== 'whole_plan' ||
    c.remote_verified !== false || c.attempt?.state !== 'not_observed' ||
    c.attempt.submitted_count !== null || !valid(c.total)) return null;
  let remaining = c.total;
  const counts = rows.map(([key,label])=>[label,c.partitions?.[key]]);
  for (const [,count] of counts) {
    if (!valid(count) || count > remaining) return null;
    remaining -= count;
  }
  if (remaining || !valid(c.failed_with_asset) || c.failed_with_asset > c.partitions.failed) return null;
  return {counts,total:c.total,failedWithAsset:c.failed_with_asset};
}

export function mountGeoPlanCounters(details, host, {current,read}) {
  const doc = host.ownerDocument;
  const node = (tag,text='') => {
    const el = doc.createElement(tag);
    el.textContent = text;
    return el;
  };
  const status = node('p');
  status.setAttribute('role','status');
  const body = node('div');
  const retry = node('button','Повторить чтение');
  retry.type = 'button';
  retry.className = 'btn btn-s';
  retry.style.minHeight = '44px';
  const showRetry = shown => {
    retry.hidden = !shown;
    retry.style.display = shown ? '' : 'none';
  };
  showRetry(false);
  host.replaceChildren(status,body,retry);
  let pending = false, finished = false;
  async function open() {
    if (!details.open || !current() || pending || finished) return;
    pending = true;
    showRetry(false);
    status.textContent = 'Загружаем журнал всего плана…';
    try {
      const raw = await read();
      if (!current()) return;
      const snapshot = parse(raw);
      if (!snapshot) throw new Error('Invalid counters');
      finished = true;
      status.textContent = snapshot.total === 0 ? 'В плане пока нет целей.' : 'Целей во всём плане: ' + snapshot.total;
      if (snapshot.total) {
        const list = node('dl');
        list.style.cssText = 'display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px';
        for (const [label,count] of snapshot.counts) {
          const value = node('dd',count);
          value.style.margin = '0';
          list.append(node('dt',label),value);
        }
        body.append(list);
      }
      if (snapshot.failedWithAsset) body.append(node('p',
        'У целей с ошибкой тоже есть запись о ресурсе: ' + snapshot.failedWithAsset + '.'));
      body.append(node('p','Это весь план по локальному журналу. Доступность ресурсов в Telegram не проверялась.'),
        node('p','Сколько целей было в этой попытке, неизвестно.'));
    } catch (error) {
      if (!current()) return;
      status.textContent = error?.status === 404 ? 'Журнал плана недоступен для этой операции.'
        : 'Не удалось прочитать сводку. Число целей неизвестно.';
      showRetry(true);
    } finally { pending = false; }
  }
  retry.onclick = open;
  details.addEventListener('toggle',()=>{
    if (details.open && !retry.hidden) return; // Retry explicitly, not by reopening a failed disclosure.
    if (details.open) open();
  });
  open();
}
