let active;

export function showOperationLogRow(l, index, rows, badgeOf, statusOf) {
  active?.close();
  const items = rows.slice();
  const origin = document.activeElement;
  const list = document.getElementById('oplogList');
  const screen = document.getElementById('s-opdetail');
  const d = document.createElement('dialog');
  d.className = 'oplog-review';
  d.style.cssText = 'margin:auto;box-sizing:border-box;width:min(560px,calc(100% - 24px));max-height:88vh;max-height:calc(100dvh - 24px);'
    + 'padding:16px;border:1px solid var(--sep);border-radius:16px;background:var(--bg2);color:var(--text);overflow:auto';
  d.setAttribute('aria-labelledby','oplog-review-title');

  const create = (parent, tag, text, css) => {
    const el = document.createElement(tag);
    el.textContent = text;
    if (css) el.style.cssText = css;
    parent.append(el);
    return el;
  };
  create(d,'style','.oplog-review::backdrop{background:rgba(0,0,0,.58)}');
  const heading = create(d,'h2','','margin:0 0 8px;font-size:var(--ui-fs-lg);overflow-wrap:anywhere;outline:none');
  heading.id = 'oplog-review-title';
  heading.tabIndex = -1;
  const context = create(d,'p','','margin:0 0 12px;color:var(--hint);overflow-wrap:anywhere');
  const status = create(context,'span','');
  const meta = create(context,'span','');
  const reason = create(d,'div','','white-space:pre-wrap;overflow-wrap:anywhere;max-height:48dvh;overflow:auto');
  reason.tabIndex = 0;
  reason.setAttribute('aria-label','Подробности записи');
  const action = (parent, text, fn) => {
    const b = create(parent,'button',text,'min-height:44px;white-space:normal;overflow-wrap:anywhere');
    b.type = 'button';
    b.className = 'btn btn-s';
    b.onclick = fn;
    return b;
  };
  const toolbar = create(d,'div','','display:flex;flex-wrap:wrap;gap:6px;margin-top:12px');
  const feedback = create(d,'p','','margin:6px 0 0;font-size:var(--ui-fs-sm);min-height:18px;color:var(--hint)');
  feedback.setAttribute('role','status');
  const previous = action(toolbar,'Предыдущая',()=>move(-1));
  const next = action(toolbar,'Следующая',()=>move(1));
  const copy = action(toolbar,'Скопировать причину',async()=>{
    const message = l.message || '';
    const current = l;
    try {
      await navigator.clipboard.writeText(message);
      if (d.open && current === l) feedback.textContent = 'Причина скопирована';
    } catch (_) {
      if (!d.open || current !== l) return;
      const range = document.createRange();
      range.selectNodeContents(reason);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      feedback.textContent = 'Автокопирование недоступно. Скопируйте выделенный текст.';
    }
  });
  action(toolbar,'Закрыть',()=>d.close());
  let closed = false;
  const observer = new MutationObserver(() => {
    if (!screen?.classList.contains('show') || !list?.isConnected) d.close();
  });
  d.addEventListener('close',()=>{
    closed = true;
    observer.disconnect();
    d.remove();
    if (active === d) active = null;
    if (screen?.classList.contains('show') && origin?.isConnected) origin.focus();
  },{once:true});
  d.addEventListener('click',e=>{
    if (e.target !== d) return;
    const r = d.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) d.close();
  });

  function render() {
    const msg = l.message || '';
    heading.textContent = l.target || 'Цель';
    status.className = 'badge '+(l.publication?'b-or':badgeOf(l.status));
    status.textContent = l.publication?.label || statusOf(l.status);
    const date = new Date(l.created_at || '');
    meta.textContent = [
      items.length > 1 && `${index+1} из ${items.length} загруженных`,
      l.publication?.target_id ? 'цель #'+l.publication.target_id
        : l.publication?.channel_id ? 'ресурс #'+l.publication.channel_id : l.step_num != null && 'шаг '+l.step_num,
      l.acc_name && 'аккаунт '+l.acc_name,
      !Number.isNaN(date.valueOf()) && date.toLocaleString('ru-RU'),
    ].filter(Boolean).map(x=>' · '+x).join('');
    reason.textContent = msg.trim() ? msg : 'Подробностей нет: по этой цели записан только итог.';
    reason.scrollTop = 0;
    copy.disabled = !msg.trim();
    previous.disabled = index < 1;
    next.disabled = index+1 === items.length;
    if (items.length === 1) previous.hidden = next.hidden = true;
    feedback.textContent = '';
  }
  function move(step) {
    if (closed || !items[index+step]) return;
    index += step;
    l = items[index];
    render();
    heading.focus();
  }

  render();
  document.body.append(d);
  active = d;
  d.showModal();
  heading.focus();
  if (screen) {
    observer.observe(screen,{attributes:true,attributeFilter:['class']});
    observer.observe(screen,{childList:true,subtree:true});
  }
}
