// Only the opaque request ID is kept on the device, never the factory form.
const receipts = new Map();

function receiptStore(scope, key) {
  const storageKey = 'if:factory-launch:' + scope;
  if (key === undefined) {
    try {
      return receipts.get(scope) || localStorage.getItem(storageKey);
    } catch (_) {
      return receipts.get(scope);
    }
  }
  receipts.delete(scope);
  try {
    if (key) localStorage.setItem(storageKey,key);
    else localStorage.removeItem(storageKey);
  } catch (_) { if (key) receipts.set(scope,key); }
}

export function wireFactoryReceipt(panel, {scope, send, opened}) {
  let inFlight = false;
  const render = (message, allowClose=false) => {
    panel.hidden = !message;
    panel.replaceChildren();
    if (!message) return;
    const explanation = document.createElement('p');
    explanation.setAttribute('role','status');
    explanation.textContent = message;
    explanation.style.margin = '0 0 8px';
    panel.append(explanation);
    if (!receiptStore(scope)) return;
    const add = (label, handler) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-s';
      button.style.cssText = 'min-height:44px;margin:0 6px 6px 0;white-space:normal';
      button.textContent = label;
      button.onclick = handler;
      panel.append(button);
    };
    add('Проверить запуск',()=>resolve(false));
    if (allowClose) add('Закрыть запрос без запуска',()=>resolve(true));
  };
  const unknown = 'Ответ на запуск не получен. Проверьте его, прежде чем запускать ещё раз.';
  const resolved = data => {
    if (data.operation_id || data.op_id) {
      render('');
      opened(data.operation_id || data.op_id);
    } else {
      render(data.abandoned ? 'Запрос закрыт. Можно подтвердить новый запуск.' :
        'Запуск был принят, но его запись удалена из журнала.');
    }
  };
  const resolve = async abandon => {
    const key = receiptStore(scope);
    if (inFlight || !key) return;
    inFlight = true;
    render('Проверяем предыдущий запуск…');
    panel.querySelectorAll('button').forEach(button=>button.disabled=true);
    try {
      const result = await send({request_id:key,[abandon?'abandon_request':'receipt_only']:true});
      if (!result.operation_id && !result.op_id && !result.abandoned && !result.removed) {
        throw new Error('Сервер не подтвердил результат.');
      }
      if (receiptStore(scope) === key) receiptStore(scope,null);
      resolved(result);
    } catch (error) {
      render(error.status === 404 ? 'Подтверждения пока нет. Можно проверить снова или закрыть запрос, не создавая ресурсы.' :
        'Не удалось проверить запуск. Повторите проверку.',error.status === 404);
    } finally {
      inFlight = false;
    }
  };
  render(receiptStore(scope) ? unknown : '');
  return {
    blocked() {
      if (!receiptStore(scope)) return false;
      if (panel.hidden) render(unknown);
      panel.querySelector('button')?.focus();
      return true;
    },
    acknowledge(result) {
      if (receiptStore(scope) === result.factoryRequest) receiptStore(scope,null);
      render('');
    },
    async submit(payload) {
      if (receiptStore(scope)) { render(unknown); return null; }
      const key = crypto.randomUUID?.();
      if (!key) throw new Error('Обновите Telegram: безопасный запуск недоступен.');
      receiptStore(scope,key);
      try {
        const result = await send({...payload,request_id:key});
        if (!result.operation_id && !result.op_id && !result.abandoned && !result.removed) {
          throw new Error('Сервер не подтвердил запуск.');
        }
        if (result.abandoned || result.removed) {
          if (receiptStore(scope) === key) receiptStore(scope,null);
          resolved(result);
          return null;
        }
        // The caller may have left or edited the form while awaiting the
        // response. Keep the receipt unless it actually displayed success.
        render('Запуск принят. Откройте его в журнале.');
        return {...result,factoryRequest:key};
      } catch (error) {
        if ([400,403,409].includes(error.status) || error.paywall || error.cancelled) {
          if (receiptStore(scope) === key) receiptStore(scope,null);
          throw error;
        }
        render(unknown);
        return null;
      }
    },
  };
}
