export function showOperationLogRow(l, badge, status, esc) {
  let when = '';
  try { if (l.created_at) when = new Date(l.created_at).toLocaleString('ru-RU'); } catch(_) {}
  const bg = document.createElement('div');
  bg.className = 'mbg show';
  bg.style.zIndex = '9999';
  const msg = (l.message || '').trim();
  bg.innerHTML = '<div class="modal">'
    + '<div class="modal-title" style="word-break:break-word">' + esc(l.target || 'Цель') + '</div>'
    + '<div style="margin-bottom:10px;font-size:12px;color:var(--hint)">'
    + '<span class="badge ' + badge + '">' + esc(status) + '</span>'
    + (l.step_num != null ? ' · шаг ' + esc(String(l.step_num)) : '')
    + (l.acc_name ? ' · аккаунт ' + esc(l.acc_name) : '')
    + (when ? ' · ' + esc(when) : '') + '</div>'
    + '<div style="white-space:pre-wrap;word-break:break-word;font-size:14px;line-height:1.5;max-height:55vh;overflow-y:auto">'
    + (msg ? esc(msg.split('; ').join('\n')) : '<span style="color:var(--hint)">Подробностей нет: по этой цели записан только итог.</span>')
    + '</div>'
    + '<button class="btn btn-s" style="width:100%;margin-top:14px">Закрыть</button></div>';
  const close = () => { try { bg.remove(); } catch(_) {} };
  bg.querySelector('button').onclick = close;
  bg.onclick = (e) => { if (e.target === bg) close(); };
  document.body.appendChild(bg);
  bg.querySelector('button').focus();
}
