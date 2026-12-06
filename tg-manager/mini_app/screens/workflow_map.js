// 🗺 Схема сценария: шаги и все переходы между ними одной картинкой.
//
// Экран сценария показывал шаги столбцом, а переходы — строкой текста у шага
// («иначе → шаг 7», «🔘 Хочу купить → шаг 2»). Куда на самом деле ведёт
// ветка, приходилось собирать в голове, прыгая глазами по номерам. У лидеров
// (ManyChat, Salebot) сценарий — это схема со стрелками. Здесь — та же схема,
// только для чтения: шаги прямоугольниками сверху вниз, следующий шаг —
// короткой стрелкой, прыжки и ветки — дугами справа с подписью, конец
// сценария — отдельным узлом. У каждого шага — сколько людей до него дошло.
//
// Правила переходов повторяют исполнитель (services/workflow_runtime.py):
// номера шагов с единицы, переход за конец — завершение, у «условия» без
// «иначе» ветка «нет» заканчивает сценарий, у ожиданий без timeout_goto
// «нет ответа» — тоже.
const _WFM_NAME = {message:'💬 Сообщение',delay:'⏳ Пауза',condition:'🔀 Условие',action:'⚡ Действие',webhook:'🌐 Вебхук',ask:'❓ Вопрос',invoice:'💳 Счёт',split:'🎲 A/B-деление',wait:'⏸ Ждать события',ai:'🤖 Ответ ИИ'};
let _wfmRequest = 0, _wfmEdit;

// Переходы шага i (с нуля) в виде {from, to, label}; to — индекс шага или
// 'end'. Чистая функция: её проверяет тест в Node.
function wfEdges(steps) {
  const n = steps.length;
  const tgt = g => { const k = parseInt(g, 10); return (k >= 1 && k <= n) ? k - 1 : 'end'; };
  const next = i => (i + 1 < n ? i + 1 : 'end');
  const out = [];
  steps.forEach((s, i) => {
    const t = (s && typeof s.type === 'string') ? s.type : '';
    const add = (to, label) => out.push({ from: i, to, label: label || '' });
    if (t === 'split') {
      const br = s.branches || [];
      if (!br.length) add(next(i));
      br.forEach((b, k) => add(b.goto ? tgt(b.goto) : next(i), (b.label || String.fromCharCode(65 + k)) + ' · ' + (b.weight || 0) + '%'));
    } else if (t === 'condition') {
      add(next(i), 'да');
      add(s.else_goto ? tgt(s.else_goto) : 'end', 'нет');
    } else if (t === 'message') {
      const br = (s.buttons || []).filter(b => !b.url);
      if (!br.length) { add(next(i)); return; }
      br.forEach(b => add(b.goto ? tgt(b.goto) : next(i), '«' + String(b.text || '').slice(0, 18) + '»'));
      add(s.timeout_goto ? tgt(s.timeout_goto) : 'end', 'нет ответа');
    } else if (t === 'ask') {
      add(next(i), 'ответил');
      add(s.timeout_goto ? tgt(s.timeout_goto) : 'end', 'нет ответа');
    } else if (t === 'invoice') {
      add(next(i), 'оплатил');
      add(s.timeout_goto ? tgt(s.timeout_goto) : 'end', 'не оплатил');
    } else if (t === 'wait') {
      add(next(i), 'дождался');
      add(s.timeout_goto ? tgt(s.timeout_goto) : 'end', 'не дождался');
    } else if (t === 'webhook' && s.else_goto) {
      add(next(i), 'ок');
      add(tgt(s.else_goto), 'сбой');
    } else if (t === 'action' && s.action === 'goto') {
      add(s.goto ? tgt(s.goto) : 'end', 'переход');
    } else if (t === 'action' && s.action === 'stop') {
      add('end', 'стоп');
    } else {
      add(next(i));
    }
  });
  return out;
}

// Шаги, до которых не ведёт ни один переход от первого шага. Такой шаг не
// получит ни одного человека: обычно это ветка, на которую забыли сослаться
// после правки номеров. На схеме его видно только по пустому «👥», поэтому
// говорим прямо и обводим красным.
function wfUnreachable(steps) {
  const n = steps.length;
  if (!n) return [];
  const seen = new Set([0]), queue = [0], outgoing = steps.map(() => []);
  for (const {from,to} of wfEdges(steps)) if (to !== 'end') outgoing[from].push(to);
  for (let j = 0; j < queue.length; j++) {
    for (const i of outgoing[queue[j]]) if (!seen.has(i)) { seen.add(i); queue.push(i); }
  }
  const out = [];
  for (let i = 0; i < n; i++) if (!seen.has(i)) out.push(i);
  return out;
}

function _wfmSvg(steps, stats, editable) {
  const n = steps.length, W = 230, H = 50;
  const edges = wfEdges(steps), y = i => 8 + i * 78;
  const straight = e => e.to === e.from + 1 || (e.to === 'end' && e.from === n - 1 && !e.label);
  const lanes = edges.filter(e => !straight(e)).length;
  const width = lanes ? Math.max(350, 260 + 14 * lanes) : 232;
  const lost = new Set(wfUnreachable(steps));
  const marker = 'marker-end="url(#wfmArr)"';
  let svg = `<svg width="${width}" height="${y(n)+36}" style="display:block;max-width:none" role="${editable ? 'group' : 'img'}" aria-label="Схема сценария">
   <defs><marker id="wfmArr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--hint)"/></marker></defs>`;
  const slots = {};
  let lane = 0, labels = '';
  edges.forEach(e => {
    const to = e.to === 'end' ? n : e.to;
    if (straight(e)) {
      svg += `<line x1="115" x2="115" y1="${y(e.from)+H}" y2="${y(to)-2}" stroke="var(--hint)" ${marker}/>`;
      if (e.label) svg += `<text x="121" y="${y(to)-8}" font-size="11" fill="var(--hint)">${esc(e.label)}</text>`;
    } else {
      const slot = slots[e.from] = (slots[e.from] || 0) + 1;
      const from = y(e.from) + 8 + (slot - 1) * 13, end = y(to) + (to === n ? 12 : H/2);
      svg += `<path d="M${W},${from} H${244+14*lane++} V${end} H${to===n ? 166 : W}" fill="none" stroke="var(--accent)" ${marker}/>`;
      if (e.label) labels += `<text x="234" y="${from-2}" font-size="11" fill="var(--accent)" stroke="var(--bg)" stroke-width="3" paint-order="stroke">${esc(e.label)}</text>`;
    }
  });
  steps.forEach((s, i) => {
    const {reached:r, dropped:dr} = stats?.steps?.[i] || {};
    const summary = s.text || s.condition || s.action || s.url || (s.delay_minutes ? s.delay_minutes+' мин' : s.until_time);
    const body = String(summary || '').replace(/\s+/g, ' ').slice(0, dr ? 20 : 32);
    svg += `<g transform="translate(0 ${y(i)})"><rect width="${W}" height="${H}" rx="10" fill="var(--bg2)" stroke="${lost.has(i) ? 'var(--red)' : 'var(--border-strong)'}"${lost.has(i) ? ' stroke-dasharray="4 3"' : ''}/>
      <text x="10" y="19" font-size="12" font-weight="700" fill="var(--text)">${i+1}. ${esc(_WFM_NAME[s.type] || s.type || 'Шаг')}</text>
      <text x="10" y="37" font-size="11" fill="var(--hint)">${esc(body)}</text>
      ${r != null ? `<text x="220" y="19" text-anchor="end" fill="var(--hint)" font-size="11">👥 ${num(r)}</text>` : ''}
      ${dr ? `<text x="220" y="37" text-anchor="end" fill="var(--red)" font-size="11">↘ ${num(dr)} ушли</text>` : ''}
      ${editable ? `<foreignObject width="${W}" height="${H}"><button class="wfm-edit" aria-label="Изменить шаг ${i+1}" onclick="wfMapEditStep(${i})"></button></foreignObject>` : ''}</g>`;
  });
  return svg + labels + `<rect x="65" y="${y(n)}" width="100" height="24" rx="12" fill="var(--bg3)"/>
    <text x="115" y="${y(n)+16}" font-size="11" text-anchor="middle" fill="var(--hint)">🏁 Конец</text></svg>`;
}

function _wfmModal() {
  let mo = document.getElementById('mo-wf-map');
  if (mo) return mo;
  mo = document.createElement('div');
  mo.className = 'mbg';
  mo.id = 'mo-wf-map';
  mo.setAttribute('onclick', "if(event.target===this)closeModal('mo-wf-map')");
  mo.innerHTML =
    '<div class="modal" role="dialog" aria-labelledby="wfMapTitle">' +
      '<style>#wfMapTitle{overflow-wrap:anywhere}.wfm-edit{width:100%;height:100%;background:none;border:0;border-radius:10px}.wfm-edit:focus-visible{outline:2px solid var(--accent);outline-offset:-3px}</style>' +
      '<button class="modal-x" onclick="closeModal(\'mo-wf-map\')" aria-label="Закрыть">✕</button>' +
      '<div class="modal-title" id="wfMapTitle">🗺 Схема сценария</div>' +
      '<div id="wfMapBody"></div>' +
    '</div>';
  document.body.appendChild(mo);
  return mo;
}

// Название берётся из ответа API, а не из onclick: строка в атрибуте-обработчике
// рвёт разметку на апострофе.
async function openWorkflowMap(wfId) {
  const mo = _wfmModal(), id = Number(wfId), request = ++_wfmRequest;
  const current = () => request === _wfmRequest && mo.classList.contains('show');
  _wfmEdit = null;
  txt('wfMapTitle', '🗺 Схема сценария');
  txt('wfMapBody', '<div class="spin-wrap" role="status" aria-label="Загрузка схемы"><div class="spin"></div></div>');
  mo.classList.add('show');
  mo.querySelector('.modal-x').focus();
  let d;
  try {
    d = await api('/api/miniapp/workflows/' + id);
    if (!Array.isArray(d?.steps)) throw new Error('Ответ не содержит схему');
  }
  catch (e) { if (current()) txt('wfMapBody', errHtml(errRu(e), 'openWorkflowMap(' + id + ')')); return; }
  if (!current()) return;
  if (d.name) txt('wfMapTitle', '🗺 ' + esc(d.name));
  const steps = d.steps;
  if (!steps.length) { txt('wfMapBody', empty('🗺', 'Шагов пока нет', 'Добавьте шаги, чтобы увидеть переходы.')); return; }
  const version = JSON.stringify(steps);
  const same = () => Number(_currentWfId) === id && JSON.stringify(_wfSteps) === version;
  const editable = !d.legacy_kind && same();
  if (editable) _wfmEdit = i => {
    if (!current()) return;
    if (!same() || !_wfSteps[i]) { toast('Сценарий изменился. Откройте схему заново.'); return; }
    closeModal('mo-wf-map');
    openWfAddStepModal(i);
  };
  const lost = wfUnreachable(steps);
  txt('wfMapBody', (d.draft ? '<p class="hint">Черновик. Статистика относится к опубликованной версии.</p>' : '') + (lost.length ? '<p class="hint">⚠ Недостижимые шаги: ' + lost.map(i => i+1).join(', ') + '</p>' : '') +
    '<p class="hint">' + (editable ? 'Нажмите шаг, чтобы изменить. ' : 'Только просмотр. ') +
    'Прокрутка вправо показывает ветки. Счётчики: дошли до шага / ушли после него.</p>' +
    '<div style="overflow-x:auto;overscroll-behavior-x:contain" tabindex="0" role="region" aria-label="Переходы между шагами">' +
    _wfmSvg(steps,d.draft ? null : d.stats,editable) + '</div>');
}

function wfMapEditStep(i) { _wfmEdit?.(i); }
