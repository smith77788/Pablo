const unavailable = new Set(['banned', 'deactivated', 'session_expired', 'spamblock', 'deleted', 'frozen']);
const canChoose = a => Boolean(a.is_active) && a.has_session !== false &&
  !unavailable.has(a.acc_status) && a.health_status !== 'quarantine';

export function createGeoAccountPicker({list, load, currentQuery, statusNote, showError}) {
  let sequence = 0;
  const selected = new Map();
  const summary = document.createElement('details');
  const count = document.createElement('summary');
  const chosen = document.createElement('div');
  chosen.style.cssText = 'max-height:128px;overflow:auto';
  summary.append(count, chosen);
  list.after(summary);

  function renderSelection() {
    summary.hidden = !selected.size;
    count.textContent = 'Выбрано аккаунтов: ' + selected.size;
    const fragment = document.createDocumentFragment();
    for (const [id, name] of selected) {
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'btn-sm';
      remove.textContent = name + ' ×';
      remove.setAttribute('aria-label', 'Убрать ' + name);
      remove.onclick = () => {
        selected.delete(id);
        const visible = [...list.querySelectorAll('input')].find(input => input.value === id);
        if (visible) visible.checked = false;
        renderSelection();
      };
      fragment.append(remove);
    }
    chosen.replaceChildren(fragment);
  }
  renderSelection();

  function showAccounts(data, query) {
    const fragment = document.createDocumentFragment();
    let excluded = 0;
    for (const a of data.accs) {
      const id = String(a.id);
      if (!/^[1-9][0-9]{0,18}$/.test(id)) continue;
      const name = a.phone || a.first_name || ('#' + id);
      const label = document.createElement('label');
      label.className = 'chk-row';
      label.style.cssText = 'display:flex;align-items:center;gap:8px;padding:6px 0;font-size:var(--ui-fs-sm)';
      const choice = document.createElement('input');
      choice.type = 'checkbox';
      choice.value = id;
      choice.className = 'gp-acc-cb';
      const ok = canChoose(a);
      if (!ok && selected.delete(id)) excluded++;
      choice.disabled = !ok;
      choice.checked = ok && selected.has(id);
      choice.onchange = () => {
        if (choice.checked) selected.set(id, name);
        else selected.delete(id);
        renderSelection();
      };
      label.append(choice, name + (ok ? '' : ' · недоступен'));
      fragment.append(label);
    }
    if (!fragment.childNodes.length) fragment.append(query ? 'По запросу ничего не найдено' : 'Нет аккаунтов');
    list.replaceChildren(fragment);
    renderSelection();
    return excluded;
  }

  return {
    ids: () => [...selected.keys()],
    reset() {
      sequence++;
      selected.clear();
      summary.open = false;
      renderSelection();
    },
    async search(query = '') {
      const req = ++sequence;
      list.textContent = 'Загрузка аккаунтов…';
      statusNote();
      const latest = () => req === sequence && query === currentQuery();
      try {
        const data = await load(query);
        if (!latest()) return;
        const excluded = showAccounts(data, query);
        statusNote(data, excluded);
      } catch (error) {
        if (latest()) showError(error);
      }
    }
  };
}
