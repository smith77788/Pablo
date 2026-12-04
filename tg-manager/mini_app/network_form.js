// Только схема в Infragram. Действия в Telegram начинаются отдельно через «План».
let pending = false;

export function startNetworkForm(template, trigger, deps) {
  const byId = id => document.getElementById(id);
  const modal = byId('mo-net-create');
  if (modal.classList.contains('show') || pending) return;
  const name = byId('nbCreateName'), description = byId('nbCreateDesc');
  const picker = byId('nbCreateTemplate'), error = byId('nbCreateErr');
  const button = byId('nbCreateBtn');
  const label = 'Создать схему';
  const close = () => deps.closeModal(modal.id);
  const active = () => deps.current() && modal.classList.contains('show');
  name.value = description.value = '';
  picker.value = template || '';
  error.style.display = 'none';
  name.removeAttribute('aria-invalid');
  button.disabled = false;
  button.textContent = label;
  const observer = new MutationObserver(() => {
    if (modal.classList.contains('show')) return;
    observer.disconnect();
    modal.onkeydown = null;
    if (deps.current()) trigger?.focus();
  });
  observer.observe(modal, {attributes: true, attributeFilter: ['class']});
  modal.classList.add('show');
  name.focus();
  modal.onkeydown = event => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      close();
    } else if (event.key === 'Tab') {
      const targets = [...modal.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled)')];
      if (targets.length && document.activeElement === targets.at(event.shiftKey ? 0 : -1)) {
        event.preventDefault();
        targets.at(event.shiftKey ? -1 : 0).focus();
      }
    }
  };

  function report(message) {
    error.textContent = message;
    error.style.display = 'block';
  }

  button.onclick = async () => {
    if (pending || !active()) return;
    const value = name.value.trim();
    if (!value) {
      report('Введите название схемы.');
      name.setAttribute('aria-invalid', 'true');
      name.focus();
      return;
    }
    name.removeAttribute('aria-invalid');
    error.style.display = 'none';
    pending = button.disabled = name.disabled = description.disabled = picker.disabled = true;
    button.textContent = 'Сохраняю схему…';
    let result;
    let uncertain = false;
    try {
      result = await deps.api(deps.path, {
        method: 'POST', body: JSON.stringify({
          name: value, template: picker.value, description: description.value.trim(),
        }),
      });
      if (result?.ok !== true || !Number.isSafeInteger(result.id) || result.id < 1) throw new Error();
    } catch (err) {
      uncertain = !(err.status >= 400 && err.status < 500);
      if (active()) {
        report(uncertain ? 'Сервер не подтвердил результат. Проверьте список, прежде чем создавать схему ещё раз.'
          : deps.errRu(err, 'Не удалось сохранить схему.'));
      }
    } finally {
      pending = name.disabled = description.disabled = picker.disabled = button.disabled = false;
      button.textContent = label;
    }

    if (!active()) {
      if (deps.current() && (result?.ok || uncertain)) deps.refresh();
      return;
    }
    if (uncertain) {
      button.textContent = 'Проверить список сеток';
      button.onclick = () => { close(); deps.refresh(); };
      button.focus();
      return;
    }
    if (!result?.ok) return;
    close();
    deps.refresh();
    deps.toast('Схема сохранена. В Telegram пока ничего не создано.');
    await deps.select(result.id);
    if (!deps.current() || window._lastNetData?.id !== result.id) return;
    const planButton = byId('netTopologyNodes').querySelector('button[onclick="showNetDeployPlan()"]');
    planButton?.focus({preventScroll: true});
    byId('netTopologyCanvas').scrollIntoView({block: 'start'});
  };
  name.oninput = () => {
    if (!name.hasAttribute('aria-invalid')) return;
    name.removeAttribute('aria-invalid');
    error.style.display = 'none';
  };
  name.onkeydown = event => {
    if (event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    button.click();
  };
}
