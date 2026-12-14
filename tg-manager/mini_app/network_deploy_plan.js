function renderNetworkPlan(p, esc, empty) {
  const steps = p.steps||[], blocked = p.blockers||[];
  if (!steps.length && !blocked.length && !p.local_links) return empty('🔗','Нечего разворачивать','Добавьте узлы и рёбра в связку');
  const facts = Object.entries(p.factories||{}).map(([f,n])=>`${n}× ${f}`).join(', ');
  let h = `<div class="row" style="background:var(--bg2);border-radius:10px;margin:6px 0">
    <div class="row-ico">${p.ready?'✅':'⚠️'}</div>
    <div class="row-body"><div class="row-name">Создать: ${p.create}, связать: ${p.wire}</div>
    <div class="row-val">${facts?esc(facts):''}</div></div></div>`;
  if (blocked.length) {
    h += `<details open><summary class="sec">Что мешает запуску · ${blocked.length}</summary><ul style="padding:0 30px;overflow-wrap:anywhere">`
      + blocked.map(b=>`<li>${esc(b.text)}${b.code === 'creation_unconfirmed' && Number.isSafeInteger(b.node_id)
        ? ` <button class="btn btn-s" data-net-act="solve" data-node="${b.node_id}">Сверить узел</button>` : ''}</li>`).join('') + '</ul></details>';
  }
  if (p.local_links) h += `<div class="field-note">Связей только в схеме: ${p.local_links}. В Telegram они ничего не меняют.</div>`;
  h += steps.map((s,i)=>`<div class="row"><div class="row-ico" style="background:${s.kind==='create'?'var(--bg-purple-16)':'var(--bg-blue-16)'}">${i+1}</div>
    <div class="row-body"><div class="row-name" style="font-size:var(--ui-fs-sm);white-space:normal">${esc(s.text)}</div></div></div>`).join('');
  if (p.executor) h += `<div class="hint">Исполнитель: ${esc(p.executor.label)} · #${p.executor.id}</div>`;
  if (p.requires_account && p.ready) {
    h += `<button class="btn btn-s" data-net-act="pick">${p.executor ? 'Сменить исполнителя' : 'Выбрать исполнителя'}</button>`;
  }
  if (p.ready && (!p.requires_account || p.approval)) {
    h += `<button class="btn btn-p" style="width:100%;margin-top:8px" data-net-act="deploy">🚀 Развернуть связку</button>`;
    h += `<div class="hint" style="font-size:var(--ui-fs-xs);color:var(--hint);padding:6px 2px">Постановка в очередь не означает, что Telegram создал ресурс.</div>`;
  }
  h += `<button class="btn btn-s" style="width:100%;margin-top:6px" data-net-act="folder">📁 Собрать общую папку из каналов связки</button>`;
  return h;
}

export function mountNetworkPlan(panel, p, esc, empty, actions) {
  panel.innerHTML = renderNetworkPlan(p, esc, empty);
  panel.querySelectorAll('[data-net-act]').forEach(button => {
    button.onclick = () => actions[button.dataset.netAct](Number(button.dataset.node));
  });
}
