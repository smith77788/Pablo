/* Один вход; адаптеры только открывают существующие формы, не запускают операции. */
const resources = [
  ['channel', 'Канал', 'канала'],
  ['group', 'Чат', 'чата'],
  ['bot', 'Бот', 'бота'],
];
const modes = [
  ['ordinary', 'Обычное создание'],
  ['geo', 'Геосеть по городам'],
];
const notes = {
  ordinary: 'Настройте ресурсы без привязки к городам.',
  geo: 'Выберите города и настройте общие шаблоны ресурсов.',
};
const lastChoice = new WeakMap();
const mounted = new WeakMap();

function optionGroup(name, label, options, value) {
  return `<fieldset style="border:0;padding:0;margin:0 0 12px;min-width:0">
    <legend class="field-note">${label}</legend>
    <div style="display:flex;flex-wrap:wrap;gap:6px">
    ${options.map(([key, text]) => `<label class="btn btn-s" style="min-height:44px;max-width:100%">
      <input type="radio" name="${name}" value="${key}" ${key === value ? 'checked' : ''}>
      <span style="white-space:normal;overflow-wrap:anywhere">${text}</span>
    </label>`).join('')}
    </div>
  </fieldset>`;
}

export function mountFactoryStudio(host, {ordinary, geo, onClose, trigger, initial} = {}) {
  mounted.get(host)?.();
  const previous = lastChoice.get(host) || {resource: 'channel', mode: 'ordinary'};
  const kind = resources.some(([id]) => id === initial?.resource) ? initial.resource : previous.resource;
  const scope = modes.some(([id]) => id === initial?.mode) ? initial.mode : previous.mode;
  const controller = new AbortController();
  const current = () => !controller.signal.aborted && host.contains(form);
  const dispose = () => controller.abort();
  mounted.set(host, dispose);
  host.innerHTML = `<form>
    ${optionGroup('resource', 'Что создать', resources, kind)}
    ${optionGroup('mode', 'Как создать', modes, scope)}
    <p class="field-note" aria-live="polite" data-studio-note></p>
    <p class="field-note" role="alert" hidden data-studio-error></p>
    <div style="display:flex;flex-wrap:wrap;gap:8px">
      <button type="submit" class="btn btn-p" data-studio-continue></button>
      <button type="button" class="btn btn-s" data-studio-cancel>Отмена</button>
    </div>
  </form>`;
  const form = host.querySelector('form');
  const note = form.querySelector('[data-studio-note]');
  const error = form.querySelector('[data-studio-error]');
  const submit = form.querySelector('[data-studio-continue]');
  const cancel = form.querySelector('[data-studio-cancel]');
  const options = [...form.querySelectorAll('input,button')];
  let pending = false;
  const selection = () => ({
    resource: form.elements.resource.value,
    mode: form.elements.mode.value,
  });

  function render() {
    const {resource, mode} = selection();
    lastChoice.set(host, {resource, mode});
    const label = resources.find(([id]) => id === resource)?.[2];
    note.textContent = notes[mode] || '';
    submit.textContent = pending ? 'Открываю…' : `Открыть настройки ${label}`;
    form.setAttribute('aria-busy', String(pending));
    options.forEach(option => { option.disabled = pending; });
  }

  function close() {
    if (pending || !current()) return;
    dispose();
    onClose?.();
    if (trigger?.isConnected) trigger.focus({preventScroll: true});
  }

  const listener = {signal: controller.signal};
  cancel.addEventListener('click', close, listener);
  form.addEventListener('change', () => {
    error.hidden = true;
    render();
  }, listener);
  form.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      event.preventDefault();
      close();
    } else if (event.key === 'Tab' && host.closest('[aria-modal="true"]')) {
      const stops = options.filter(node => !node.disabled && (node.type !== 'radio' || node.checked));
      if (document.activeElement === stops.at(event.shiftKey ? 0 : -1) && stops.length) {
        event.preventDefault();
        stops.at(event.shiftKey ? -1 : 0).focus();
      }
    }
  }, listener);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (pending || !current()) return;
    const {resource, mode} = selection();
    const adapter = (mode === 'geo' ? geo : ordinary)?.[resource];
    if (typeof adapter !== 'function') {
      error.textContent = 'Настройки для этого режима пока недоступны.';
      error.hidden = false;
      return;
    }
    pending = true;
    error.hidden = true;
    render();
    try {
      await adapter({signal: controller.signal, current});
    } catch (_) {
      if (!current()) return;
      error.textContent = 'Не удалось открыть настройки. Ваш выбор сохранён, попробуйте ещё раз.';
      error.hidden = false;
    } finally {
      if (current()) {
        pending = false;
        render();
        if (!error.hidden) submit.focus({preventScroll: true});
      }
    }
  }, listener);

  render();
  form.querySelector('[name="resource"]:checked')?.focus({preventScroll: true});
  return dispose;
}

export function presentFactoryStudio({initial, trigger, close, ordinary, geo}) {
  const modal = document.createElement('div');
  modal.id = 'mo-factory-studio';
  modal.dataset.factoryStudio = '';
  modal.className = 'mbg show';
  const host = document.createElement('div');
  host.className = 'modal';
  host.setAttribute('role', 'dialog');
  host.setAttribute('aria-modal', 'true');
  host.setAttribute('aria-label', 'Фабрика ресурсов');
  modal.append(host);
  document.body.append(modal);
  const dismiss = () => close(modal.id);
  const adapt = entries => Object.fromEntries(Object.entries(entries).map(([type, open]) => [
    type, async ({current}) => {
      if (!current()) return;
      await open({current});
      if (current()) dismiss();
    },
  ]));
  try {
    modal.disposeFactoryStudio = mountFactoryStudio(host, {
      ordinary: adapt(ordinary), geo: adapt(geo), initial, trigger, onClose: dismiss,
    });
    modal.onclick = event => { if (event.target === modal) dismiss(); };
  } catch (error) {
    dismiss();
    throw error;
  }
}
