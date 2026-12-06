// The counts are journal records, not distinct targets or failed actions.
export function renderOperationReview(host, journal, onPick) {
  host.replaceChildren();
  const packet = journal.packet;
  const counts = packet?.counts || {};
  const found = [
    ['error', 'Ошибки'], ['timeout', 'Таймауты'], ['flood', 'Ожидание Telegram']
  ].filter(([key])=>Number.isSafeInteger(counts[key]) && counts[key] > 0);
  const p = document.createElement('p');
  p.className = 'hint';
  p.style.margin = '0 0 8px';
  if (journal.error) p.textContent = 'Причины пока недоступны: журнал не загрузился.';
  else if (packet?.journal_pruned) p.textContent = 'Причины больше недоступны: срок хранения журнала истёк.';
  else if (journal.scoped) p.textContent = 'В журнале включён поиск или срез по аккаунту.';
  else if (found.length) p.textContent = 'Разобрать журнал · число записей, не целей';
  else if (journal.terminalIssue) p.textContent = 'В журнале нет записей об ошибках. Проверьте итог операции ниже.';
  else return;
  host.append(p);
  host.hidden = false;
  const buttons = document.createElement('div');
  buttons.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap';
  const add = (label, key) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-s';
    button.style.minHeight = '44px';
    button.textContent = label;
    button.onclick = () => onPick(key);
    buttons.append(button);
  };
  if (journal.error) add('К повтору загрузки журнала', null);
  else if (journal.scoped) add('К журналу', null);
  else if (!packet?.journal_pruned) for (const [key,label] of found) add(`${label} · ${counts[key]}`, key);
  host.append(buttons);
}
