// Keep opaque request and operation IDs only, never the factory form.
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

function confirmedId(value) {
  if (typeof value !== 'string' && !Number.isSafeInteger(value)) return '';
  const id = String(value);
  return /^[1-9]\d{0,18}$/.test(id) ? id : '';
}

export function wireFactoryReceipt(panel, {scope, send, opened}) {
  let inFlight = false;
  const lastScope = 'last:' + scope;
  const render = (message, allowClose=false, id='', busy=false) => {
    panel.hidden = !message;
    panel.replaceChildren();
    if (!message) return;
    const explanation = document.createElement('p');
    explanation.setAttribute('role','status');
    explanation.textContent = message;
    explanation.style.margin = '0 0 8px';
    panel.append(explanation);
    const add = (label, handler) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-s';
      button.style.cssText = 'min-height:44px;margin:0 6px 6px 0;white-space:normal';
      button.textContent = label;
      button.onclick = handler;
      panel.append(button);
    };
    if (id) add('Открыть операцию',()=>opened(id));
    else if (!busy && receiptStore(scope)) {
      add('Проверить запуск',()=>resolve(false));
      if (allowClose) add('Закрыть запрос без запуска',()=>resolve(true));
    }
  };
  const resultId = data => confirmedId(data.operation_id ?? data.op_id);
  const showAccepted = (id, focus=false) => {
    render('Запуск принят · №' + id + '. Итог будет в операции.',false,id);
    if (focus && panel.getClientRects().length) panel.querySelector('button')?.focus();
  };
  const remember = (id,focus=false) => {
    if (!scope.startsWith('device:')) receiptStore(lastScope,id);
    showAccepted(id,focus);
  };
  const unknown = 'Ответ на запуск не получен. Проверьте его, прежде чем запускать ещё раз.';
  const resolved = data => {
    const id = resultId(data);
    if (id) {
      remember(id,true);
    } else {
      render(data.abandoned ? 'Запрос закрыт. Можно подтвердить новый запуск.' :
        'Запуск был принят, но его запись удалена из журнала.');
    }
  };
  const resolve = async abandon => {
    const key = receiptStore(scope);
    if (inFlight || !key) return;
    inFlight = true;
    render('Проверяем предыдущий запуск…',false,'',true);
    try {
      const result = await send({request_id:key,[abandon?'abandon_request':'receipt_only']:true});
      if (!resultId(result) && !result.abandoned && !result.removed) {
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
  const lastId = confirmedId(receiptStore(lastScope));
  if (receiptStore(scope)) render(unknown);
  else if (lastId && !scope.startsWith('device:')) showAccepted(lastId);
  else render('');
  return {
    blocked() {
      if (!receiptStore(scope)) return false;
      if (panel.hidden) render(unknown);
      panel.querySelector('button')?.focus();
      return true;
    },
    acknowledge(result) {
      if (receiptStore(scope) === result.factoryRequest) receiptStore(scope,null);
      const id = resultId(result);
      if (id) remember(id);
    },
    async submit(payload) {
      if (receiptStore(scope)) { render(unknown); return null; }
      const key = crypto.randomUUID?.();
      if (!key) throw new Error('Обновите Telegram: безопасный запуск недоступен.');
      receiptStore(scope,key);
      render('Отправляем подтверждённый запуск…',false,'',true);
      try {
        const result = await send({...payload,request_id:key});
        if (!resultId(result) && !result.abandoned && !result.removed) {
          throw new Error('Сервер не подтвердил запуск.');
        }
        if (result.abandoned || result.removed) {
          if (receiptStore(scope) === key) receiptStore(scope,null);
          resolved(result);
          return null;
        }
        // The caller may have left or edited the form while awaiting the
        // response. Keep the receipt unless it actually displayed success.
        render('Запуск принят. Можно открыть операцию после проверки.');
        return {...result,factoryRequest:key};
      } catch (error) {
        if ([400,403,409].includes(error.status) || error.paywall || error.cancelled) {
          if (receiptStore(scope) === key) receiptStore(scope,null);
          const last = confirmedId(receiptStore(lastScope));
          if (last) showAccepted(last);
          else render('');
          throw error;
        }
        render(unknown);
        return null;
      }
    },
  };
}
