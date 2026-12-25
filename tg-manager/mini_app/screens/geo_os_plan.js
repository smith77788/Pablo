// Проект Гео-сети: план, проверка, история.
//
// Подтверждение и запуск разнесены намеренно: подтверждение записывает согласие
// на ровно эти изменения, запуск передаёт их в очередь операций. Любая правка
// или изменившийся факт аннулирует подтверждение на сервере.
'use strict';

function goSteps() {
  return {
    ready: {ready: 'Готово к запуску', blocked: 'Есть конфликт', waits: 'Ждёт другого ресурса', manual: 'Решить вручную'},
    stages: {intent: '📝', approval: '🤝', queued: '⏳', partial: '◐', error: '✕', unknown: '?', actual: '✓', void: '⊘'},
    stageRu: {intent: 'намерение', approval: 'подтверждение', queued: 'в очереди', partial: 'частично', error: 'ошибка',
            unknown: 'неизвестно', actual: 'факт', void: 'аннулировано'},
  };
}

// ── План ────────────────────────────────────────────────────────────────────

function goBatch(batch) { _go.batch = batch; goRender(); }

// Подтвердить можно только сохранённую версию, поэтому выбор считается от неё.
function _goChosen() {
  const {plan, scout} = _go.view, batch = _goBatchNow();
  return batch === 'scout' ? scout.addresses
    : plan.changes.filter(c => c.readiness === 'ready' && (c.action === 'update') === (batch === 'edits')).map(c => c.address);
}

// Правки созданных ресурсов подтверждаются отдельно: переименование не должно
// уехать заодно с созданием.
function _goBatchNow() {
  const {plan, scout} = _go.view, want = _go.batch;
  if (plan.edits && (want === 'edits' || !plan.creates)) return 'edits';
  return scout.useful && want !== 'all' ? 'scout' : 'all';
}

function goPlan() {
  const p = _go, {plan, scout, approval} = p.view, chosen = _goChosen(), batch = _goBatchNow();
  const batches = [...(scout.useful ? [{value: 'scout', label: `Разведка: ${scout.size}`}] : []),
    ...(plan.creates ? [{value: 'all', label: `Создать: ${plan.creates}`}] : []), ...(plan.edits ? [{value: 'edits', label: `Изменить: ${plan.edits}`}] : [])];
  if (!plan.total) return `<div class="go-pad">${UI.empty('План появится, когда в проекте будут города и компоненты.')}
    <div class="go-actions">${goBtn('Собрать сеть', 'btn btn-p', 'goPane', 'design')}</div></div>`;
  const live = approval?.status === 'approved' && !p.draft;
  const step = live ? _goApproved(approval) : `
      ${approval?.status === 'void' ? UI.alert({severity: 'medium', title: `Подтверждение №${approval.id} аннулировано`, detail: approval.void_reason}) : ''}
      ${plan.violations.map(v => UI.alert({severity: 'high', title: v.text, detail: 'Пока правило нарушено, план подтвердить нельзя.',
        buttonHtml: UI.button('Варианты решения', 'goPane', 'check')})).join('')}
      ${plan.counts.ready ? `${batches.length > 1 ? UI.segmented(batches, batch, 'goBatch') : ''}
        ${batch === 'edits' ? '<p class="go-dim">Правки уже созданных каналов и групп. Перед каждой карточка сверяется с Telegram: если её успели изменить, она не трогается.</p>' : ''}
        ${batch === 'scout' ? `<p class="go-dim">Эти ${goCount(scout.size, 'ресурс', 'ресурса', 'ресурсов')} проверят все виды риска сразу (${scout.risks}): каждый аккаунт, страну, компонент и язык.
          ${scout.naive_covers < scout.risks ? `Первые ${scout.size} по списку проверили бы ${scout.naive_covers}.` : ''}</p>` : ''}
        ${p.draft ? UI.alert({title: 'План посчитан по черновику', detail: 'Подтверждается только сохранённая версия.', buttonHtml: UI.button('Сохранить версию', 'goSave')})
          : batch === 'edits' || plan.can_approve ? `<div class="go-actions">${goBtn(`Подтвердить: ${chosen.length}`, 'btn btn-p', 'goApprove')}</div>
            <p class="go-dim">Подтверждение ничего не меняет в Telegram. Запуск — отдельным нажатием.</p>` : ''}`
        : plan.changes.length ? '' : UI.ok('Сеть соответствует проекту: менять нечего.')}`;
  const picked = new Set(live ? approval.addresses : chosen);
  return `<div class="go-pad">
    <div class="go-kpi">${['ready', 'waits', 'blocked', 'manual'].map(k => `<div class="${plan.counts[k] ? '' : 'is-zero'}"><b>${UI.num(plan.counts[k])}</b><span>${{ready: 'готово', waits: 'ждёт', blocked: 'конфликт', manual: 'вручную'}[k]}</span></div>`).join('')}</div>
    ${approval?.status === 'launched' ? _goLaunched(approval) : ''}${step}</div>
    ${['blocked', 'manual', 'ready', 'waits'].map(k => {
      const rows = plan.changes.filter(c => c.readiness === k), max = p.rows;
      return rows.length ? `<details class="go-fold go-pad"${k === 'ready' || rows.length < 6 ? ' open' : ''}><summary>${goSteps().ready[k]}: ${UI.num(rows.length)}</summary>
        <div class="go-list">${rows.slice(0, max).map(c => `<button type="button" class="go-row" onclick="${UI.call('goNode', goAddr(c.address))}">
          <span class="go-row-ico" aria-hidden="true">${goWords().kinds[c.kind]}</span><span class="go-row-main"><b>${UI.esc(c.title)}</b>
          <span class="go-dim">${UI.esc(c.conflicts[0]?.text || (k === 'ready' && c.action === 'create' ? p.view.accounts[c.account]?.label || c.status : c.status))}</span></span>
          ${picked.has(c.address) ? '<span class="go-tag is-good">в партии</span>' : ''}<span class="chev">›</span></button>`).join('')}</div>
        ${UI.more({shown: Math.min(max, rows.length), total: rows.length, fn: 'goMoreRows'})}</details>` : '';
    }).join('')}
    <p class="go-dim go-pad">Соответствуют проекту: ${UI.num(plan.kept)} из ${UI.num(plan.total)}. Отпечаток плана ${plan.digest.slice(0, 10)}.</p>`;
}

function _goSplit(a) {
  const edits = a.addresses.map(x => _go.changes.get(x)).filter(c => c?.action === 'update');
  return {edits, creates: a.addresses.length - edits.length};
}

function _goApproved(a) {
  return `<div class="go-proof is-confirmed"><b>Подтверждено: ${goCount(a.addresses.length, 'ресурс', 'ресурса', 'ресурсов')}</b>
      <div class="go-dim">Версия ${a.version_no}, ${ago(a.approved_at)}. Ещё ничего не запущено.</div></div>
    <div class="go-actions">${goBtn(_goSplit(a).edits.length ? 'Запустить правки' : 'Запустить создание', 'btn btn-p', 'goLaunch', a.id)}${goBtn('Проверить план', 'btn btn-s', 'goReproduce', a.id)}</div>`;
}

function _goLaunched(a) {
  const ops = _go.view.operations, waiting = [..._go.nodes.values()].some(n => n.evidence?.stage === 'prepared');
  return `<div class="go-proof is-exists"><b>Запущено: ${goCount(a.addresses.length, 'ресурс', 'ресурса', 'ресурсов')}</b>
      <div class="go-dim">Версия ${a.version_no}, ${ago(a.launched_at)}. ${waiting ? 'Часть не попала в очередь: можно повторить постановку.' : ''}</div>
      <div class="go-actions">${ops.slice(0, 2).map(o => `<button type="button" class="btn btn-s" onclick="${UI.call('openOpDetail', o.id)}">Операция №${UI.esc(o.id)}${o.in_flight ? ' · идёт' : ''}</button>`).join('')}
        ${waiting ? goBtn('Поставить в очередь', 'btn btn-p', 'goLaunch', a.id) : ''}${goBtn('Проверить план', 'btn btn-s', 'goReproduce', a.id)}</div></div>`;
}

async function goApprove() {
  const p = _go;
  if (await goSend(`/api/miniapp/geo_os/${_go.id}/approve`, {digest: p.view.plan.digest, addresses: _goChosen()}, '🤝 Подтверждено. Ничего ещё не запущено')) _goLoad(p);
}

async function goLaunch(id) {
  const p = _go, a = p.view.approval;
  const {edits, creates} = _goSplit(a), moved = edits.filter(c => !c.reversible).length;
  if (!await askConfirm([creates ? `Создать в Telegram ресурсов: ${creates}? Каждый получит аватар и первый пост. Удалить созданное можно будет только вручную.` : '',
    edits.length ? `Изменить в Telegram ресурсов: ${edits.length}? Подписчики сразу увидят новое оформление.` : '',
    moved ? `У ${moved} сменится адрес: старые ссылки перестанут работать.` : ''].filter(Boolean).join(' '))) return;
  if (await goSend(`/api/miniapp/geo_os/${_go.id}/launch`, {approval_id: id}, '⏳ Передано в очередь операций')) _goLoad(p);
}

async function goReproduce(id) {
  const p = _go;
  goSheet('Проверка плана', goWait());
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/approvals/${id}`);
    txt('goSheetBody', `${d.same ? UI.ok('План пересобран из сохранённых проекта и фактов и совпал полностью.')
      : UI.alert({severity: 'high', title: 'Пересобранный план не совпал', detail: 'Правила сборки с тех пор изменились. Запуск такого плана закрыт.'})}
      <div class="go-list">${d.changes.map(c => `<div class="go-row"><span class="go-row-ico">${goWords().kinds[c.kind]}</span><span class="go-row-main"><b>${UI.esc(c.title)}</b>
        <span class="go-dim">${c.action === 'update' ? UI.esc(c.status) + ' · ' : c.payload.planned_username ? '@' + UI.esc(c.payload.planned_username) + ' · ' : ''}${UI.esc(p.view.accounts[c.account]?.label || '')}</span></span></div>`).join('')}</div>`);
  } catch (e) { txt('goSheetBody', errHtml(errRu(e, 'План не проверен'), retryCall('goReproduce', id))); }
}

// ── Проверка: причины, радиус отказа, сценарии, вопрос ──────────────────────

function goCheck() {
  return `<div class="go-pad"><div id="goAdvice">${goWait()}</div>
    <div class="sec">Проиграть сбои на модели</div>
    <p class="go-dim">Отказ аккаунта, обрыв, неполные данные, правка на ходу. Всё на копии: в Telegram ничего не уходит.</p>
    <div id="goScenarios">${_go.scenarios ? _goScenarios() : `<div class="go-actions">${goBtn('Проиграть сценарии', 'btn btn-s', 'goSimulate')}</div>`}</div>
    <div class="sec">Спросить помощника</div>
    <textarea class="inp" id="goAsk" rows="2" maxlength="1000" placeholder="Почему часть ресурсов не готова?" aria-label="Вопрос помощнику"></textarea>
    <div class="go-actions">${goBtn('Спросить', 'btn btn-s', 'goAskSend')}</div><div id="goAnswer" role="status"></div></div>`;
}

function _goBody(extra) { return JSON.stringify({...extra, ...(_go.draft ? {design: _go.draft} : {})}); }

async function goAdvice() {
  const p = _go, seq = p.seq;
  try {
    p.advice = p.advice || await api(`/api/miniapp/geo_os/${p.id}/advice`, {method: 'POST', body: _goBody()});
    if (_go !== p || seq !== p.seq || p.tab !== 'check') return;
    const a = p.advice, worst = a.blast.worst;
    txt('goAdvice', `${a.findings.map((f, i) => `<div class="go-find"><b>${UI.esc(f.text)}</b>
        <span class="go-dim">${f.addresses.length ? `Затронуто: ${UI.num(f.count)}. ` : ''}Причина: ${UI.esc(goWhere(f.origin))}</span>
        ${f.fixes.map((x, n) => `<button type="button" class="go-fix" onclick="${UI.call('goFix', i, n)}"><span class="go-row-main"><b>${UI.esc(x.title)}</b>
          <span class="go-dim">конфликтов ${UI.num(x.before)} → ${UI.num(x.after)}, готово ${UI.num(x.ready_before)} → ${UI.num(x.ready_after)}${x.weakens ? ' · ослабляет ваше правило' : ''}</span></span><span class="chev">›</span></button>`).join('')
          || '<span class="go-dim">Готового решения нет: измените настройку сами.</span>'}
        ${f.addresses.length ? goBtn('Открыть место', 'btn btn-s', 'goNode', goAddr(f.addresses[0])) : ''}</div>`).join('') || UI.ok('Противоречий в проекте нет.')}
      ${a.findings.length ? `<p class="go-dim">Каждый вариант пересчитан на вашем проекте: показаны только те, что убирают конфликты и не создают новых. Проверено: ${a.checked}.</p>` : ''}
      ${a.gaps.length ? `<div class="sec">Чего не хватает в данных</div>${a.gaps.map(g => `<div class="go-line">${UI.esc(g)}</div>`).join('')}` : ''}
      ${worst ? `<div class="sec">Если что-то откажет</div>${a.blast.domains.slice(0, 5).map(x => `<div class="go-line"><b>${UI.esc(x.label)}</b>
          <span class="go-dim">без управления ${UI.num(x.lost)} из ${UI.num(a.blast.total)}${x.countries_lost.length ? `, целиком: ${UI.esc(x.countries_lost.join(', ').toUpperCase())}` : ''}</span>
          <svg class="go-mix" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true"><rect class="go-fill-missing" width="${100 * x.lost / a.blast.total}" height="4"/></svg></div>`).join('')}
        ${a.rebalance ? `<button type="button" class="go-fix" onclick="${UI.call('goFix', -1, 0)}"><span class="go-row-main"><b>Распределить ровнее</b>
          <span class="go-dim">худшая потеря ${UI.num(a.rebalance.before)} → ${UI.num(a.rebalance.after)}, закрепится новых: ${UI.num(a.rebalance.moved)}</span></span><span class="chev">›</span></button>` : ''}` : ''}`);
  } catch (e) { if (_go === p && seq === p.seq) txt('goAdvice', errHtml(errRu(e, 'Проверка не выполнена'), retryCall('goAdvice'))); }
}

async function goFix(finding, fix) {
  const a = _go.advice;
  if (await goApply((finding < 0 ? a.rebalance : a.findings[finding].fixes[fix]).design)) toast('Добавлено в черновик');
}

async function goSimulate() {
  const p = _go, seq = p.seq;
  txt('goScenarios', goWait());
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/simulate`, {method: 'POST', body: _goBody()});
    if (_go !== p || seq !== p.seq || p.tab !== 'check') return;
    p.scenarios = d.scenarios;
    txt('goScenarios', _goScenarios());
  } catch (e) { if (_go === p) txt('goScenarios', errHtml(errRu(e, 'Сценарии не выполнены'), retryCall('goSimulate'))); }
}
function _goScenarios() {
  return _go.scenarios.map(s => `<details class="go-fold"${s.ok ? '' : ' open'}><summary>${s.ok ? '✅' : '⚠️'} ${UI.esc(s.title)}</summary>
      ${s.checks.map(c => `<div class="go-line">${c.ok ? '✓' : '✕'} ${UI.esc(c.title)}<div class="go-dim">${UI.esc(c.detail)}</div></div>`).join('')}
      ${s.steps.length ? `<div class="go-dim">Ход: ${s.steps.slice(0, 12).map(x => UI.esc(x.text)).join(' → ')}${s.steps.length > 12 ? ' …' : ''}</div>` : ''}</details>`).join('') +
    `<p class="go-dim">${UI.esc(_go.scenarios[0].limits)}</p>`;
}

async function goAskSend() {
  const p = _go, question = document.getElementById('goAsk').value.trim();
  if (!question) return toast('Напишите вопрос');
  txt('goAnswer', goWait());
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/ask`, {method: 'POST', body: JSON.stringify({question}), timeoutMs: 90000});
    if (_go !== p || !document.getElementById('goAnswer')) return;
    txt('goAnswer', d.privacy_blocked === true ? UI.alert({title: 'Локальная модель недоступна', detail: 'Внешняя передача данных запрещена. Проверки выше остаются в силе.'})
      : !d.ok ? UI.alert({title: 'Модель сейчас не отвечает', detail: 'Проверки выше считаются без неё и остаются в силе.'})
      : `<div class="go-proof"><div class="go-answer">${UI.esc(d.answer)}</div>
        ${d.refs.filter(a => p.nodes.has(a)).map(a => goBtn(UI.esc(p.nodes.get(a).title), 'chip', 'goNode', goAddr(a))).join('')}
        <div class="go-dim">Ответ модели по сохранённой версии. Решение остаётся за вами.${d.dropped_refs ? ` Убрано ссылок на несуществующее: ${d.dropped_refs}.` : ''}</div></div>`);
  } catch (e) { if (_go === p) txt('goAnswer', errHtml(errRu(e, 'Ответа нет'), retryCall('goAskSend'))); }
}

// ── История ─────────────────────────────────────────────────────────────────

function goHistory() {
  return `<div class="go-pad"><div class="sec">Версии проекта</div><div id="goVersions">${goWait()}</div>
    <div class="sec">Журнал: что известно и откуда</div><div id="goJournal">${goWait()}</div>
    <div class="go-actions">${goBtn('Убрать проект в архив', 'btn btn-s', 'goArchive')}</div></div>`;
}

async function goHistoryLoad(more) {
  const p = _go;
  if (!more) p.versions = [];
  try {
    // Сверка записывает в журнал то, что изменилось с прошлого раза.
    if (!more) await api(`/api/miniapp/geo_os/${p.id}/observe`, {method: 'POST', body: '{}'});
    const d = await api(`/api/miniapp/geo_os/${p.id}/versions?limit=20&offset=${p.versions.length}`);
    if (_go !== p || p.tab !== 'history') return;
    p.versions.push(...d.versions);
    const head = p.view.project.head_no;
    txt('goVersions', `<div class="go-list">${p.versions.map(v => `<button type="button" class="go-row" onclick="${UI.call('goVersion', v.version_no)}">
        <span class="go-row-main"><b>Версия ${v.version_no}${v.version_no === head ? ' · сейчас' : ''}</b>
        <span class="go-dim">${UI.esc(v.note || 'Без пометки')} · ${ago(v.created_at)}</span></span>${v.launches ? '<span class="go-tag is-good">запускалась</span>' : ''}<span class="chev">›</span></button>`).join('')}</div>
      ${UI.more({shown: p.versions.length, total: d.total, fn: 'goVersionsMore'})}`);
  } catch (e) { if (_go === p) txt('goVersions', errHtml(errRu(e, 'История не загрузилась'), retryCall('goHistoryLoad'))); }
  if (!more) { p.events = []; goJournalLoad(); }
}
function goVersionsMore() { return goHistoryLoad(1); }

async function goJournalLoad() {
  const p = _go, last = p.events.at(-1);
  try {
    const d = await api(`/api/miniapp/geo_os/${p.id}/journal?limit=30${last ? '&before=' + last.id : ''}`);
    if (_go !== p || p.tab !== 'history') return;
    p.events.push(...d.events);
    txt('goJournal', p.events.map(x => goEvent(x)).join('') + UI.more({shown: p.events.length, total: null, maybeMore: d.has_more, fn: 'goJournalLoad'}));
  } catch (e) { if (_go === p) txt('goJournal', errHtml(errRu(e, 'Журнал не загрузился'), retryCall('goJournalLoad'))); }
}

function goEvent(e) {
  const link = e.address && _go.nodes.has(e.address) && !goSheetOpen() ? goBtn('Открыть', 'go-crumb', 'goNode', goAddr(e.address)) : '';
  return `<div class="go-event is-${e.stage}"><i aria-hidden="true">${goSteps().stages[e.stage]}</i><div><div>${UI.esc(e.text)}</div>
    <div class="go-dim">${goSteps().stageRu[e.stage]} · ${UI.esc(e.source)} · ${ago(e.at)} ${link}</div></div></div>`;
}

async function goVersion(number) {
  const p = _go, head = p.view.project.head_no;
  goSheet('Версия ' + number, goWait());
  try {
    if (number === head) {
      const d = number > 1 ? await api(`/api/miniapp/geo_os/${p.id}/compare?from=${number - 1}&to=${number}`) : null;
      txt('goSheetBody', d ? `<p class="go-dim">Действующая версия. Чем она отличается от версии ${number - 1}:</p>${goDiffHtml(d)}` : '<p class="go-dim">Действующая и единственная версия.</p>');
      return;
    }
    const d = await api(`/api/miniapp/geo_os/${p.id}/restore/${number}`);
    txt('goSheetBody', `<p class="go-dim">Если вернуть эту версию вместо версии ${head}:</p>${goDiffHtml(d)}
      ${d.irreversible.length ? `<div class="sec">Что не вернётся само: ${UI.num(d.irreversible.length)}</div>${d.irreversible.slice(0, 30).map(x =>
        `<div class="go-line"><b>${UI.esc(x.title)}</b><div class="go-dim">${UI.esc(x.text)}</div></div>`).join('')}` : ''}
      <p class="go-dim">Вернутся настройки проекта, новой версией. В Telegram ничего не изменится.</p>
      <div class="go-actions">${goBtn('Вернуть настройки', 'btn btn-p', 'goRestore', number)}</div>`);
  } catch (e) { txt('goSheetBody', errHtml(errRu(e, 'Версия не открылась'), retryCall('goVersion', number))); }
}

async function goRestore(number) {
  const p = _go;
  if (p.draft && !await askConfirm('На устройстве есть несохранённый черновик. Сбросить его и вернуть версию ' + number + '?')) return;
  const d = await goSend(`/api/miniapp/geo_os/${_go.id}/restore/${number}`, {base_no: p.view.project.head_no}, 'Настройки возвращены новой версией');
  if (!d) return;
  p.draft = null;
  _goDraftWrite(p);
  closeModal('goMbg');
  _goLoad(p);
}

async function goArchive() {
  const p = _go;
  if (!await askConfirm('Убрать проект в архив? Подтверждения отменятся. Ресурсы в Telegram и идущие операции останутся.')) return;
  try {
    await api(`/api/miniapp/geo_os/${p.id}`, {method: 'DELETE'});
    p.draft = null;
    _goDraftWrite(p);
    back();
    openGeoOs();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Проект не убран')); }
}

// Спросить Telegram о ресурсах без свежего ответа. Только чтение, поэтому без подтверждения плана.
async function goVerify() {
  const p = _go;
  if (await goSend(`/api/miniapp/geo_os/${p.id}/verify`, {}, '⏳ Проверка поставлена в очередь')) _goLoad(p);
}
