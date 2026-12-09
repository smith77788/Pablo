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
  let observedAt = null;
  if (c.observed_at !== undefined) {
    if (typeof c.observed_at !== 'string' ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/.test(c.observed_at)) return null;
    const stamp = new Date(c.observed_at);
    if (!Number.isFinite(stamp.valueOf()) || stamp.toISOString().slice(0,19) !== c.observed_at.slice(0,19)) return null;
    observedAt = stamp.toLocaleString('ru-RU');
  }
  return {counts,total:c.total,failedWithAsset:c.failed_with_asset,observedAt};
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
  const refresh = node('button','Повторить чтение');
  refresh.type = 'button';
  refresh.className = 'btn btn-s';
  refresh.style.minHeight = '44px';
  const showRefresh = shown => {
    refresh.hidden = !shown;
    refresh.style.display = shown ? '' : 'none';
  };
  showRefresh(false);
  host.replaceChildren(status,body,refresh);
  let pending = false, requested = false, hasSnapshot = false;
  async function open() {
    if (!details.open || !current() || pending) return;
    requested = pending = true;
    refresh.disabled = true;
    status.textContent = hasSnapshot
      ? 'Обновляем журнал… Ниже предыдущий снимок.' : 'Загружаем журнал всего плана…';
    try {
      const raw = await read();
      if (!current()) return;
      const snapshot = parse(raw);
      if (!snapshot) throw new Error('Invalid counters');
      hasSnapshot = true;
      refresh.textContent = 'Обновить сводку';
      status.textContent = snapshot.total === 0 ? 'В плане пока нет целей.' : 'Целей во всём плане: ' + snapshot.total;
      body.replaceChildren(node('p',snapshot.observedAt
        ? 'Снимок журнала: ' + snapshot.observedAt + '. Не обновляется автоматически.'
        : 'Время снимка неизвестно. Не обновляется автоматически.'));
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
      refresh.textContent = 'Повторить чтение';
      if ([401,403,404].includes(error?.status)) {
        body.replaceChildren();
        hasSnapshot = false;
        status.textContent = 'Журнал плана недоступен для этой операции.';
      } else {
        status.textContent = hasSnapshot
          ? 'Не удалось обновить сводку. Показан предыдущий снимок.'
          : 'Не удалось прочитать сводку. Число целей неизвестно.';
      }
    } finally {
      pending = false;
      if (current()) {
        refresh.disabled = false;
        showRefresh(true);
      }
    }
  }
  refresh.onclick = open;
  details.addEventListener('toggle',()=>{
    if (!requested && details.open) open();
  });
  open();
}
