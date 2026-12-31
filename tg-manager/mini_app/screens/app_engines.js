'use strict';
/* Движки: позиции в поиске, конструктор сети, движок сценариев, аналитика аудитории.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── RANKING ENGINE ──────────────────────────────────────────────
// Проверка по требованию. Та же дверь, что у кнопки в боте; ответ 409 означает
// «проверять нечем», и это не ошибка связи, а причина.
async function rkCheckNow(botId) {
  const host = document.getElementById('rankingChecker');
  if (host) host.innerHTML = '<div class="card" style="padding:12px;margin-bottom:8px"><div style="font-size:var(--fs-md)">Проверяем позиции вашим аккаунтом Telegram. Это занимает до двух минут: между словами нужна пауза, иначе Telegram ограничит аккаунт.</div></div>';
  try {
    const r = await api('/api/miniapp/ranking/check',
                        {method:'POST', body:JSON.stringify({bot_id: Number(botId)})});
    toast('✅ Проверено слов: ' + num((r && r.checked) || 0));
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось проверить позиции'));
  }
  loadRanking();
}

// Список ключевых слов только рос: снять слово было нечем, хотя маршрут есть.
async function untrackRankingKeyword(id, el) {
  if (!await confirmDelete('Снять слово с отслеживания', el, 'История замеров по нему удалится.')) return;
  try {
    await api('/api/miniapp/ranking/untrack', {method:'POST', body:JSON.stringify({keyword_id:id})});
    toast('✅ Слово снято с отслеживания');
    loadRanking();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

function filterRanking(filter, el) {
  _rankingFilter = filter;
  document.querySelectorAll('#rankingFilter .chip').forEach(c => c.classList.remove('on'));
  if (el) el.classList.add('on');
  loadRanking();
}

function openRankingAddModal() {
  if (!BOTS.length) { toast('❗ Сначала загрузите боты'); return; }
  document.getElementById('rkAddBot').innerHTML = BOTS.map(b => {
    const name = b.username ? '@' + b.username : (b.first_name || 'Бот #' + b.bot_id);
    return `<option value="${b.bot_id}">${esc(name)}</option>`;
  }).join('');
  document.getElementById('rkAddKeyword').value = '';
  document.getElementById('rkAddErr').style.display = 'none';
  document.getElementById('rkAddBtn').disabled = false;
  document.getElementById('rkAddBtn').textContent = '🔍 Добавить';
  document.getElementById('mo-ranking-add').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

async function submitRankingAdd() {
  const keyword = document.getElementById('rkAddKeyword').value.trim();
  const bot_id = document.getElementById('rkAddBot').value;
  const region = document.getElementById('rkAddRegion').value;
  const errEl = document.getElementById('rkAddErr');
  errEl.style.display = 'none';
  if (!keyword) { errEl.textContent = 'Введите ключевое слово'; errEl.style.display = 'block'; return; }
  const btn = document.getElementById('rkAddBtn');
  btn.disabled = true; btn.textContent = '⏳ Добавление...';
  try {
    await api('/api/miniapp/ranking/keywords', { method: 'POST', body: JSON.stringify({ keyword, bot_id, region }) });
    closeModal('mo-ranking-add');
    tg.HapticFeedback?.notificationOccurred('success');
    toast('✅ Ключевое слово добавлено');
    loadRanking();
  } catch(e) {
    errEl.textContent = 'Ошибка: ' + errRu(e); errEl.style.display = 'block';
    tg.HapticFeedback?.notificationOccurred('error');
  } finally { btn.disabled = false; btn.textContent = '🔍 Добавить'; }
}

// ── NETWORK BUILDER ─────────────────────────────────────────────
async function loadNetworkInventory(btn) {
  const failure = 'Не загрузилась сверка. Повторите.';
  btn.disabled = true;
  try {
    const tool = await import(new URL('network_inventory.js', document.baseURI) + (btn.dataset.retry || ''));
    if (btn.closest('.screen.show')) {
      if (_toastLast.msg === failure) hideToast();
      const view = _netInventoryView;
      tool.openNetworkInventory(view?.token === TK && view?.id === _currentNetId ? view.data : null);
    }
  } catch (_) {
    btn.dataset.retry = '?retry=' + Date.now();
    toast(failure);
  } finally { btn.disabled = false; }
}

async function openNetworkBuilder(projectId) {
  push('s-network-builder');
  loadNetworkBuilder();
  loadCrosspost();
  if (Number.isSafeInteger(projectId) && projectId > 0) {
    await selectNetwork(projectId);
    if (_currentNetId === projectId && STACK.at(-1) === 's-network-builder') {
      document.getElementById('netTopologyCanvas').scrollIntoView({block: 'start'});
    }
  }
}

async function loadCrosspost(more) {
  const el = document.getElementById('crosspostList');
  if (!el) return;
  if (!more) { CROSSPOST_ROWS = []; CROSSPOST_TOTAL = 0; }
  try {
    const d = await api('/api/miniapp/crosspost/links?limit=100&offset=' + CROSSPOST_ROWS.length);
    CROSSPOST_ROWS = CROSSPOST_ROWS.concat(listOf(d,'links'));
    const links = CROSSPOST_ROWS;
    CROSSPOST_TOTAL = Number(totalOf(d, links));
    const cpTotal = CROSSPOST_TOTAL;
    if (!links.length) { el.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">Правил нет. Добавьте ребро «кросспостинг» в связку и разверните её.</div>'; return; }
    el.innerHTML = moreBtn(links.length, cpTotal, 'crosspostShowAll()')
      + links.map(l=>`<div class="row">
      <div class="row-ico" style="background:${l.enabled?'var(--bg-green-16)':'rgba(113,113,122,.16)'}">🔁</div>
      <div class="row-body"><div class="row-name" style="font-size:var(--fs-md)">${esc(l.source_title)} → ${esc(l.target_title)}</div>
      <div class="row-val">переслано ${num(l.forwarded_total||0)}${l.last_run_at?' · '+ago(l.last_run_at):' · ещё не запускалось'}</div></div>
    </div>`).join('');
  } catch(e) {
    // Пустой блок читался как «правил нет» — а правила могли быть, просто
    // запрос не дошёл. Ошибка с кнопкой «Повторить» отличает одно от другого.
    el.innerHTML = errHtml(errRu(e), 'loadCrosspost()');
  }
}

function crosspostShowAll() {
  loadCrosspost(true);
}

async function runCrosspost() {
  try {
    const r = await launchWithPreview('/api/miniapp/crosspost/run', {method:'POST', body:'{}'},
      'Запустить кросспостинг по всем включённым правилам? Посты уйдут в каналы.');
    if (!r) return;
    toast('🔁 Кросспостинг запущен'+(r.op_id?` · операция #${r.op_id}`:''));
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка'));
  }
}

async function loadNetworkBuilder() {
  const request = ++netFinderRequest, token = TK;
  const current = () => request === netFinderRequest && token === TK && STACK.at(-1) === 's-network-builder';
  if (netFinderToken !== token || !netFinderState) {
    netFinderToken = token;
    netFinderState = {query:'', page:0};
  }
  const root = document.getElementById('netBuilderList');
  const restore = root.contains(document.activeElement);
  root.innerHTML = '<div class="spin-wrap" role="status" aria-label="Загружаем сетки"><div class="spin"></div></div>';
  for (const id of ['nb-total','nb-nodes','nb-edges','nb-active']) document.getElementById(id).textContent = '—';
  try {
    const d = await api('/api/miniapp/networks');
    if (!current()) return;
    const nets = d.networks;
    if (!Array.isArray(nets)) throw Error('Не удалось загрузить сетки');
    document.getElementById('nb-total').textContent = nets.length;
    document.getElementById('nb-nodes').textContent = nets.reduce((s, n) => s + (n.node_count || 0), 0);
    document.getElementById('nb-edges').textContent = nets.reduce((s, n) => s + (n.edge_count || 0), 0);
    document.getElementById('nb-active').textContent = nets.filter(n => n.status === 'active').length;
    if (!nets.length) {
      txt('netBuilderList', empty('🕸️', 'Нет сеток', 'Создайте первую сеть', {label:'🕸️ Создать сеть', fn:'openNetBuilderCreateModal()'}));
      return;
    }
    let finder;
    try { finder = await import(new URL('project_finder.js', document.baseURI) + netFinderRetry); }
    catch (error) { netFinderRetry = '?retry=' + Date.now(); throw error; }
    if (!current()) return;
    finder.mountProjectFinder(root, nets, netFinderState, {
      current,
      open: async id => {
        const detail = await selectNetwork(id);
        if (detail && current() && _currentNetId === id) {
          const heading = document.getElementById('netTopologyTitle');
          heading.focus({preventScroll:true});
          heading.scrollIntoView({block:'start'});
        }
      },
      menuMarkup: d.resource_menu === true ? resourceMenuButton() : '',
      bindMenu: d.resource_menu === true ? results => bindResourceActionRows(results, (id, trigger) => {
        const n = nets.find(item => String(item.id) === id);
        if (n && current()) openNetworkResourceActions(n, trigger);
      }) : null,
    });
    if (restore) root.querySelector('input')?.focus({preventScroll:true});
  } catch(e) {
    if (current()) txt('netBuilderList', errHtml(errRu(e), retryCall('loadNetworkBuilder')));
  }
}

async function showNetDeployPlan(accountId) {
  if (!_currentNetId) { toast('❗ Выберите сеть'); return; }
  const projectId = _currentNetId;
  const revision = ++netDeployRequest;
  netDeployPreview = null;
  txt('netDeployPlan','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const query = accountId ? '?account_id=' + encodeURIComponent(accountId) : '';
    const p = await api('/api/miniapp/networks/' + projectId + '/deploy_plan' + query);
    if (projectId !== _currentNetId || revision !== netDeployRequest) return;
    netDeployPreview = {projectId, plan: p};
    const {mountNetworkPlan} = await import(new URL('network_deploy_plan.js', document.baseURI));
    if (projectId === _currentNetId && revision === netDeployRequest) {
      mountNetworkPlan(document.getElementById('netDeployPlan'), p, esc, empty, {
        deploy: () => deployNet(), pick: () => pickNetDeployAccount(),
        folder: () => folderFromNet(), solve: id => reconcileNetCreation(id),
      });
      setNetActiveLaunch({id:document.getElementById('netActiveLaunch').dataset.op});
    }
  } catch(e) {
    if (projectId !== _currentNetId || revision !== netDeployRequest) return;
    txt('netDeployPlan', empty('⚠️','Ошибка',errRu(e)||'Не удалось построить план', {label:'↺ Повторить',fn:retryCall('showNetDeployPlan')}));
  }
}

async function pickNetDeployAccount() {
  const preview = netDeployPreview;
  if (!preview || preview.projectId !== _currentNetId) return;
  const query = await askPrompt('Найти активный аккаунт', {placeholder: 'Имя, username или телефон'});
  if (query === null || preview !== netDeployPreview) return;
  try {
    const result = await accPickerLoad('active', query.trim());
    if (preview !== netDeployPreview || preview.projectId !== _currentNetId) return;
    if (!result.accs.length) { toast('Аккаунты не найдены'); return; }
    const account = await askChoice(accPickerNote(result) || 'Выберите исполнителя', result.accs.map(a => ({
      value: a.id, label: a.first_name || a.username || 'Аккаунт', sub: '#' + a.id,
    })));
    if (account && preview === netDeployPreview && preview.projectId === _currentNetId) {
      await showNetDeployPlan(account);
    }
  } catch(e) { toast(errRu(e, 'Не удалось загрузить аккаунты')); }
}

async function reconcileNetCreation(nodeId) {
  const view = netDeployPreview, project = _currentNetId;
  const current = () => view === netDeployPreview && project === _currentNetId && STACK.at(-1) === 's-network-builder';
  if (!view?.plan.blockers?.some(b => b.code === 'creation_unconfirmed' && b.node_id === nodeId)) return;
  const q = await askPrompt('Найти уже созданный канал или чат', {placeholder:'Имя, @имя или ID. Пусто — недавние.'});
  if (q == null || !current()) return;
  const path = '/api/miniapp/networks/' + project + '/reconcile_creation';
  try {
    const d = await api(path + '?' + new URLSearchParams({node_id:nodeId,q:q.trim().replace(/^@/,'')}));
    if (!current()) return;
    if (!d.items?.length) { toast('В каталоге нет совпадений. Сначала обновите список своих ресурсов.'); return; }
    const id = await askChoice(d.more ? 'Первые 30. Уточните поиск, если нужного ресурса нет.' : 'Какой ресурс уже создан?', d.items.map(x => ({
      value:x.id, label:x.title, sub:(x.username ? '@' + x.username + ' · ' : '') + '#' + x.id,
    })));
    const match = d.items.find(x => x.id === id);
    if (!match || !current() || !await askConfirm('Привязать «' + match.title + '» (#' + id + ')? В Telegram ничего не создастся.') || !current()) return;
    await api(path, {method:'POST', body:JSON.stringify({node_id:nodeId, resource_id:id})});
    if (!current()) return;
    toast('Ресурс подтверждён. Проверьте оставшиеся шаги.');
    await selectNetwork(project);
    if (project === _currentNetId && STACK.at(-1) === 's-network-builder') await showNetDeployPlan();
  } catch(e) { if (current()) toast(errRu(e, 'Не удалось сверить ресурс')); }
}

function setNetActiveLaunch(ref) {
  const link = document.getElementById('netActiveLaunch');
  const id = String(ref?.id || '');
  link.hidden = !/^[1-9]\d*$/.test(id);
  link.dataset.op = link.hidden ? '' : id;
  link.style.display = link.hidden ? 'none' : '';
  const deploy = document.querySelector('#netDeployPlan [data-net-act="deploy"]');
  if (deploy) deploy.style.display = link.hidden ? '' : 'none';
}

async function offerNetLaunchReceipt(view) {
  if (!view.data?.project_pilot) return;
  try {
    if (!localStorage.getItem('infragram_project_launch_receipts')) return;
    const store = await import(new URL('project_launch_resume.js', document.baseURI));
    const current = () => view === _netInventoryView && view.token === TK && STACK.at(-1) === 's-network-builder';
    if (!current()) return;
    const id = view.id, digest = store.pendingProjectLaunch(id);
    if (!digest) return;
    const button = document.getElementById('netLaunchReceipt');
    button.hidden = false;
    button.onclick = async () => {
      if (!current() || button.disabled) return;
      if (store.pendingProjectLaunch(id) !== digest) {
        button.hidden = true;
        toast('Срок проверки истёк. Откройте журнал проекта.');
        return;
      }
      button.disabled = true;
      try {
        const r = await api('/api/miniapp/networks/' + id + '/deploy_receipt',
          {method:'POST',body:JSON.stringify({digest})});
        if (!current()) return;
        if (!/^[1-9]\d*$/.test(r.operation_id)) throw Error();
        store.forgetProjectLaunch(id,digest);
        button.hidden = true;
        openOpDetail(r.operation_id);
      } catch (_) {
        if (current()) toast('Пока не удалось подтвердить запуск. Можно проверить ещё раз.');
      } finally {
        if (current()) button.disabled = false;
      }
    };
  } catch (e) {
    // Молчание здесь стоило владельцу двери: у него В ХРАНИЛИЩЕ УСТРОЙСТВА
    // лежит неподтверждённый запуск, а кнопка «подтвердить» просто не
    // появляется — экран выглядит так, будто подтверждать нечего. Говорим
    // один раз за открытие экрана: эта функция зовётся на каждый рендер
    // описи, и тост на каждый был бы шумом, который учат не читать.
    if (!NET_RECEIPT_WARNED) {
      NET_RECEIPT_WARNED = true;
      toast('⚠️ Не удалось проверить неподтверждённые запуски: ' + errRu(e, 'ответ не пришёл'));
    }
  }
}

async function deployNet() {
  if (document.getElementById('netActiveLaunch').dataset.op) return;
  const preview = netDeployPreview;
  if (netDeploySubmitting || !preview?.plan.ready || preview.projectId !== _currentNetId) return;
  const {projectId, plan} = preview;
  const view = _netInventoryView;
  const current = () => view === _netInventoryView && view.token === TK && projectId === _currentNetId && STACK.at(-1) === 's-network-builder';
  const path = '/api/miniapp/networks/' + projectId;
  const body = JSON.stringify(plan.requires_account ? {account_id: plan.executor.id, approval: plan.approval} : {});
  let resume, digest;
  const resolved = () => {
    if (!digest) return;
    resume.forgetProjectLaunch(projectId,digest);
    if (current()) {
      const button = document.getElementById('netLaunchReceipt');
      if (button) button.hidden = true;
    }
  };
  netDeploySubmitting = true;
  try {
    const executor = plan.executor ? '\nИсполнитель: ' + plan.executor.label + ' · #' + plan.executor.id : '\nИсполнителя выберет очередь из вашего парка.';
    const message = 'Развернуть проект #' + projectId + '?\nСоздать: ' + plan.create + ', связать: ' + plan.wire + executor;
    if (!await askConfirm(message) || preview !== netDeployPreview || !current()) return;
    if (plan.requires_account && globalThis.crypto?.subtle) {
      try {
        resume = await import(new URL('project_launch_resume.js', document.baseURI));
        digest = await resume.rememberProjectLaunch(projectId,plan.approval,current);
      } catch (_) {}
      if (preview !== netDeployPreview || !current()) { resolved(); return; }
    }
    const r = await api(path + '/deploy', {method:'POST', body});
    if (!current()) return;
    const id = r.operation_id || (Number.isSafeInteger(r.op_id) ? String(r.op_id) : '');
    if (!id) throw Error('Запуск не подтверждён');
    resolved();
    setNetActiveLaunch({id});
    toast('Поставлено в очередь · операция #' + id);
    openOpDetail(id);
  } catch(e) {
    if (!current()) return;
    if (plan.requires_account) {
      try {
        const r = await api(path + '/deploy_receipt', {method:'POST', body});
        if (!current()) return;
        if (!/^[1-9]\d*$/.test(r.operation_id)) throw Error();
        resolved();
        if (r.in_flight) setNetActiveLaunch({id:r.operation_id});
        openOpDetail(r.operation_id);
      } catch (_) {
        if (current()) {
          toast('Статус запуска не подтверждён. Проверьте журнал проекта перед повтором.');
          if (digest) offerNetLaunchReceipt(view);
        }
      }
      return;
    }
    let running;
    try {
      const d = await api(path);
      if (d.id === projectId) running = d.active_launch;
    } catch (_) {
      if (current()) toast('⚠️ Не удалось проверить запуск. Обновите карточку проекта.');
      return;
    }
    if (!current()) return;
    setNetActiveLaunch(running);
    toast(running ? 'У проекта уже есть активный запуск' : '⚠️ ' + errRu(e,'Запуск не подтверждён'));
  } finally {
    netDeploySubmitting = false;
  }
}

// «Развернул связку → раздал одной ссылкой»: собираем общую папку прямо из
// каналов связки, без ручного отбора на отдельном экране.
async function folderFromNet() {
  if (!_currentNetId) { toast('❗ Выберите сеть'); return; }
  if (!await askConfirm('Собрать общую папку из каналов этой связки и получить одну ссылку-приглашение?')) return;
  try {
    const r = await api('/api/miniapp/chatlist_folders', {method:'POST', body:JSON.stringify({instance_id:_currentNetId})});
    toast(`📁 Папка из ${r.chat_count} ${plural(r.chat_count,'чат','чата','чатов')} создаётся — ссылка появится в «Общих папках»`);
    if(r.op_id) pollOpResult(r.op_id, 'Общая папка');
  } catch(e) {
    toast('⚠️ '+errRu(e,'Ошибка').substring(0,140));
  }
}

async function selectNetwork(netId) {
  netDeployPreview = null;
  netDeployRequest++;
  _currentNetId = netId;
  const inventory = _netInventoryView = {token:TK, id:netId, data:null};
  const title = document.getElementById('netTopologyTitle');
  title.textContent = 'Загружаем схему…';
  document.getElementById('netTopologyCanvas').replaceChildren();
  const publish = document.getElementById('netPublishProject');
  const journal = document.getElementById('netProjectOps');
  const history = document.getElementById('netTopologyHistory');
  const receipt = document.getElementById('netLaunchReceipt');
  receipt.hidden = true;
  receipt.disabled = false;
  receipt.onclick = null;
  history.hidden = true;
  history.open = false;
  journal.hidden = publish.hidden = true;
  setNetActiveLaunch();
  const el = document.getElementById('netTopologyNodes');
  el.style.display = 'none';
  const placeholder = document.getElementById('netTopologyEmpty');
  if (placeholder) placeholder.hidden = true;
  window._lastNetData = null;
  txt('netDeployPlan','');
  txt('netNodesList','');
  txt('netEdgesList','');
  try {
    const d = await api('/api/miniapp/networks/' + netId);
    if (inventory !== _netInventoryView || inventory.token !== TK) return;
    if (d.id !== netId) throw Error('Схема не подтверждена');
    inventory.data = d;
    title.textContent = d.name || ('Сеть #' + netId);
    el.style.display = 'block';
    journal.hidden = false;
    publish.hidden = !d.project_pilot;
    setNetActiveLaunch(inventory.data?.active_launch);
    offerNetLaunchReceipt(inventory);
    window._lastNetData = d;
    renderNetTopology(d);
    renderNetNodesEdges(d);
    renderProjectTopologyHistory(d.topology_history);
    history.hidden = false;
    return true;
  } catch(e) {
    if (inventory !== _netInventoryView || inventory.token !== TK) return;
    title.textContent = 'Не удалось открыть схему';
    toast('⚠️ ' + errRu(e,'Ошибка'));
  }
}

function renderProjectTopologyHistory(entries) {
  const rows = Array.isArray(entries) ? entries : [];
  txt('netTopologyHistoryEntries', rows.length ? rows.map(event => {
    const time = event.occurred_at ? dt(event.occurred_at) : '';
    const checkLink = /^[1-9]\d*$/.test(event.operation_id)
      ? `<button type="button" class="btn btn-s" data-operation-id="${esc(event.operation_id)}"
                 onclick="openOpDetail(this.dataset.operationId)">Открыть проверку</button>` : '';
    return `<div class="li"><div class="li-body"><div class="li-name">${esc(event.label)}</div>
      <div class="li-sub">${esc([event.target, time].filter(Boolean).join(' · '))}</div></div>${checkLink}</div>`;
  }).join('') : '<div class="li">Пока нет записей об изменениях</div>');
}

function renderNetTopology(d) {
  const canvas = document.getElementById('netTopologyCanvas');
  const nodes = d.nodes || [];
  const edges = d.edges || [];
  canvas.replaceChildren();
  if (!nodes.length) return;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('width', '100%');
  svg.setAttribute('height', '180');
  svg.setAttribute('viewBox', '0 0 300 180');

  const nodePositions = {};
  nodes.forEach((n, i) => {
    const angle = (2 * Math.PI * i) / nodes.length;
    const cx = 150 + 70 * Math.cos(angle);
    const cy = 90 + 60 * Math.sin(angle);
    nodePositions[n.id] = { x: cx, y: cy };
  });

  edges.forEach(e => {
    const from = nodePositions[e.from_id], to = nodePositions[e.to_id];
    if (from && to) {
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('x1', from.x); line.setAttribute('y1', from.y);
      line.setAttribute('x2', to.x); line.setAttribute('y2', to.y);
      line.setAttribute('stroke', 'rgba(59,182,166,.3)');
      line.setAttribute('stroke-width', '2');
      svg.appendChild(line);
    }
  });

  const icoMap = { bot: '🤖', channel: '📡', group: '👥', account: '📱' };
  nodes.forEach(n => {
    const pos = nodePositions[n.id];
    const text = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    text.setAttribute('x', pos.x); text.setAttribute('y', pos.y + 5);
    text.setAttribute('text-anchor', 'middle');
    text.setAttribute('font-size', '16');
    text.textContent = icoMap[n.type] || '⚫';
    svg.appendChild(text);

    const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
    circle.setAttribute('cx', pos.x); circle.setAttribute('cy', pos.y);
    circle.setAttribute('r', '14');
    circle.setAttribute('fill', 'rgba(59,182,166,.12)');
    circle.setAttribute('stroke', 'rgba(59,182,166,.4)');
    circle.setAttribute('stroke-width', '1.5');
    svg.insertBefore(circle, text);
  });

  canvas.appendChild(svg);
}

function renderNetNodesEdges(d) {
  const nodes = d.nodes || [];
  const edges = d.edges || [];
  const icoMap = { bot: '🤖', channel: '📡', group: '👥', account: '📱' };
  const pilot = d.project_pilot === true;

  // Узел шаблона ещё не привязан к объекту: object_id у него пуст. Печатать
  // «ID: null» нельзя — это читается как поломка, а не как «создадим при
  // развёртывании».
  txt('netNodesList', nodes.map(n => `<div class="li" data-resource-node="${Number(n.id)}">
    <div class="ava ava-blue">${icoMap[n.type] || '⚫'}</div>
    <div class="li-body">
      <div class="li-name">${esc(n.label || objRu(n.type))}</div>
      <div class="li-sub">${esc(objRu(n.type))} · ${n.object_id ? 'ID: ' + esc(n.object_id_text ?? n.object_id) : 'создастся при развёртывании'}${n.resource_available === false ? ' · недоступен в каталоге' : ''}</div>
    </div>
    <div class="li-right">${resourceMenuButton()}</div>
  </div>`).join('') || '<div class="empty-inline">Нет узлов</div>');

  bindResourceActionRows(document.getElementById('netNodesList'), (nodeId, trigger) => {
    const node = nodes.find(item => String(item.id) === nodeId);
    if (node) openProjectResourceActions(node, trigger, pilot ? Number(d.id) : null);
  });

  txt('netEdgesList', edges.map(e => `<div class="li">
    <div class="ava ava-green">🔗</div>
    <div class="li-body">
      <div class="li-name">${esc(e.from_label || '#')} → ${esc(e.to_label || '#')}</div>
      <div class="li-sub">${esc(objRu(e.type || 'forward'))}</div>
    </div>
    <div class="li-right"><span class="icon-tap" style="font-size:16px" onclick="removeNetEdge(${e.id}, this)" role="button" tabindex="0" aria-label="Удалить">🗑</span></div>
  </div>`).join('') || '<div class="empty-inline">Нет рёбер</div>');
}

async function openNetBuilderCreateModal(template, trigger) {
  const screen = STACK.at(-1);
  try {
    const {startNetworkForm} = await import(new URL('network_form.js', document.baseURI));
    if (screen === STACK.at(-1)) startNetworkForm(template, trigger, {
      api, path: '/api/miniapp/networks', errRu, toast, closeModal,
      refresh: () => loadNetworkBuilder(), select: id => selectNetwork(id),
      current: () => screen === STACK.at(-1),
    });
  } catch(e) { toast('Не удалось открыть форму. Повторите.'); }
}

function queueProjectCatalog() {
  ++projectCatalogRequest;
  clearTimeout(projectCatalogTimer);
  txt('nbCatalogItems','');
  document.getElementById('nbNodeId').value='';
  projectCatalogTimer=setTimeout(()=>loadProjectCatalog(),200);
}

async function loadProjectCatalog(offset=0) {
  clearTimeout(projectCatalogTimer);
  const el=id=>document.getElementById('nb'+id), pid=_currentNetId, rev=++projectCatalogRequest;
  if(el('Catalog').hidden) return;
  const current=()=>rev===projectCatalogRequest && pid===_currentNetId;
  el('NodeId').value='';
  txt('nbCatalogItems',''); txt('nbCatalogStatus','Загрузка…');
  const step=(name,n)=>`<button class="btn btn-s" onclick="loadProjectCatalog(${n})">${name}</button>`;
  try {
    const p=new URLSearchParams({type:el('NodeType').value,q:el('CatalogQuery').value.trim(),offset,unlinked:1});
    const d=await api('/api/miniapp/networks/'+pid+'/catalog?'+p);
    if(!current()) return;
    if(offset && !d.items.length) return loadProjectCatalog();
    txt('nbCatalogItems',d.items.map(i=>`<button class="btn btn-s" style="width:100%;min-height:44px"
      data-id="${esc(i.id)}" onclick="document.getElementById('nbNodeId').value=this.dataset.id">${esc(i.label)} · ${esc(i.username||i.id)}</button>`).join(''));
    txt('nbCatalogStatus',d.items.length?`${offset+1}–${offset+d.items.length} из ${num(d.page.total)} `
      +(offset?step('Назад',offset-30):'')+(d.page.has_more?step('Дальше',offset+d.items.length):''):'Нет непривязанных ресурсов');
  } catch(e) {
    if(current()) txt('nbCatalogStatus',esc(errRu(e))+' '+step('Повторить',offset));
  }
}

function openNetAddNodeModal() {
  if (!_currentNetId) { toast('❗ Выберите сеть'); return; }
  ++projectForm;
  document.getElementById('nbNodeId').value = '';
  document.getElementById('nbCatalogQuery').value = '';
  document.getElementById('nbCatalog').hidden = !window._lastNetData?.project_pilot;
  document.getElementById('nbNodeLabel').value = '';
  document.getElementById('nbNodeErr').style.display = 'none';
  document.getElementById('mo-net-node').classList.add('show');
  loadProjectCatalog();
  tg.HapticFeedback?.impactOccurred('medium');
}

async function submitNetAddNode(btn) {
  const project=_currentNetId, form=projectForm;
  const current=()=>project===_currentNetId && form===projectForm;
  if(btn?.disabled) return;
  const type = document.getElementById('nbNodeType').value;
  const object_id = document.getElementById('nbNodeId').value.trim();
  const label = document.getElementById('nbNodeLabel').value.trim();
  const errEl = document.getElementById('nbNodeErr');
  errEl.style.display = 'none';
  if (!object_id) { errEl.textContent = 'Введите ID объекта'; errEl.style.display = 'block'; return; }
  if(btn) btn.disabled=true;
  try {
    const r = await api(`/api/miniapp/networks/${project}/nodes`, { method: 'POST', body: JSON.stringify({ type, object_id, label }) });
    if(!current()) return;
    closeModal('mo-net-node');
    toast(r.already_linked ? 'Ресурс уже в проекте' : '✅ Узел добавлен');
    selectNetwork(project);
  } catch(e) { if(current()) {errEl.textContent=errRu(e); errEl.style.display='block';} }
  finally {if(btn) btn.disabled=false;}
}

async function removeNetNode(nodeId, _el) {
  if (!await confirmDelete('Убрать из проекта', _el, 'Ресурс останется в Telegram.')) return;
  try {
    await api(`/api/miniapp/networks/nodes/${nodeId}`, { method: 'DELETE' });
    toast('Ресурс убран из проекта');
    selectNetwork(_currentNetId);
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

function openNetAddEdgeModal() {
  if (!_currentNetId) { toast('❗ Выберите сеть'); return; }
  const nodes = document.querySelectorAll('#netNodesList .li');
  if (nodes.length < 2) { toast('❗ Нужно минимум 2 узла'); return; }
  selectNetwork(_currentNetId).then(() => {
    const d = window._lastNetData;
    if (!d) return;
    const opts = (d.nodes || []).map(n => `<option value="${n.id}">${esc(n.label || n.type + ' #' + n.object_id)}</option>`).join('');
    document.getElementById('nbEdgeFrom').innerHTML = opts;
    document.getElementById('nbEdgeTo').innerHTML = opts;
    document.getElementById('nbEdgeErr').style.display = 'none';
    document.getElementById('mo-net-edge').classList.add('show');
  });
}

async function submitNetAddEdge() {
  const from_id = parseInt(document.getElementById('nbEdgeFrom').value);
  const to_id = parseInt(document.getElementById('nbEdgeTo').value);
  const type = document.getElementById('nbEdgeType').value;
  const errEl = document.getElementById('nbEdgeErr');
  errEl.style.display = 'none';
  if (from_id === to_id) { errEl.textContent = 'Узлы должны быть разными'; errEl.style.display = 'block'; return; }
  try {
    const r = await api(`/api/miniapp/networks/${_currentNetId}/edges`, { method: 'POST', body: JSON.stringify({ from_id, to_id, type }) });
    closeModal('mo-net-edge');
    toast(r.already_linked ? 'Связь уже есть' : '✅ Связь добавлена');
    selectNetwork(_currentNetId);
  } catch(e) { errEl.textContent = 'Ошибка: ' + errRu(e); errEl.style.display = 'block'; }
}

async function removeNetEdge(edgeId, _el) {
  if (!await confirmDelete('Удалить ребро', _el)) return;
  try {
    await api(`/api/miniapp/networks/edges/${edgeId}`, { method: 'DELETE' });
    toast('🗑 Ребро удалено');
    selectNetwork(_currentNetId);
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

// ── WORKFLOW ENGINE ─────────────────────────────────────────────
function openWorkflowCreateModal() {
  if (!BOTS.length) { toast('❗ Сначала загрузите боты'); return; }
  document.getElementById('wfCreateBot').innerHTML = '<option value="">Все мои боты</option>' + BOTS.map(b => {
    const name = b.username ? '@' + b.username : (b.first_name || 'Бот #' + b.bot_id);
    return `<option value="${b.bot_id}">${esc(name)}</option>`;
  }).join('');
  document.getElementById('wfCreateName').value = '';
  document.getElementById('wfCreateDesc').value = '';
  document.getElementById('wfCreateTrigger').value = 'start';
  document.getElementById('wfCreateTriggerVal').value = '';
  wfTriggerHint('wfCreate');
  document.getElementById('wfCreateErr').style.display = 'none';
  document.getElementById('wfCreateBtn').disabled = false;
  document.getElementById('mo-wf-create').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

async function submitWorkflowCreate() {
  const name = document.getElementById('wfCreateName').value.trim();
  const bot_id = document.getElementById('wfCreateBot').value || undefined;
  const description = document.getElementById('wfCreateDesc').value.trim();
  const errEl = document.getElementById('wfCreateErr');
  errEl.style.display = 'none';
  if (!name) { errEl.textContent = 'Введите название'; errEl.style.display = 'block'; return; }
  const btn = document.getElementById('wfCreateBtn');
  btn.disabled = true; btn.textContent = '⏳ Создание...';
  try {
    const trigger_type = document.getElementById('wfCreateTrigger').value;
    const trigger_value = document.getElementById('wfCreateTriggerVal').value.trim();
    if (trigger_type !== 'manual' && trigger_type !== 'start' && !trigger_value) {
      errEl.textContent = 'Укажите значение для способа запуска'; errEl.style.display = 'block';
      btn.disabled = false; btn.textContent = '🔄 Создать'; return;
    }
    const d = await api('/api/miniapp/workflows', { method: 'POST', body: JSON.stringify({ name, bot_id, description, trigger_type, trigger_value }) });
    closeModal('mo-wf-create');
    tg.HapticFeedback?.notificationOccurred('success');
    toast('✅ Сценарий создан');
    loadWorkflows();
  } catch(e) {
    errEl.textContent = 'Ошибка: ' + errRu(e); errEl.style.display = 'block';
  } finally { btn.disabled = false; btn.textContent = '🔄 Создать'; }
}

function wfTriggerHint(prefix) {
  const t = document.getElementById(prefix + 'Trigger').value;
  const inp = document.getElementById(prefix + 'TriggerVal');
  inp.style.display = (t === 'manual' || t === 'paid' || t === 'webhook') ? 'none' : 'block';
  inp.placeholder = WF_TRIGGER_PH[t] || '';
}

async function createWorkflowFromTemplate(tpl) {
  if (!BOTS.length) { toast('❗ Сначала подключите бота'); return; }
  try {
    const d = await api('/api/miniapp/workflows/templates');
    _wfTpl = (d.templates || []).find(t => t.key === tpl);
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); return; }
  if (!_wfTpl) { toast('⚠️ Шаблон не найден'); return; }
  _wfTplBots = new Set([Number(BOTS[0].bot_id)]);
  document.getElementById('wfTplTitle').textContent = '✨ ' + _wfTpl.label;
  document.getElementById('wfTplName').value = _wfTpl.label;
  document.getElementById('wfTplTrigger').textContent = 'Запуск: ' + (_wfTpl.trigger || 'вручную');
  document.getElementById('wfTplActivate').checked = true;
  document.getElementById('wfTplErr').style.display = 'none';
  _wfTplBotsRender();
  txt('wfTplTexts', _wfTpl.steps.map((st, i) => (st.type === 'message' || st.type === 'ask')
    ? `<div class="field"><label>Шаг ${i + 1} · ${st.type === 'ask' ? 'вопрос' : 'сообщение'}</label><textarea class="input-bc" rows="2" data-wftpl="${i}">${esc(st.text || '')}</textarea></div>`
    : '').join(''));
  document.getElementById('mo-wf-tpl').classList.add('show');
}

function _wfTplBotsRender() {
  txt('wfTplBots', BOTS.map(b => {
    const id = Number(b.bot_id);
    const name = b.username ? '@' + b.username : (b.first_name || 'Бот #' + id);
    return `<label class="chk-row" style="display:flex;gap:8px;align-items:center;padding:4px 2px;cursor:pointer"><input type="checkbox" ${_wfTplBots.has(id) ? 'checked' : ''} onchange="if(this.checked)_wfTplBots.add(${id});else _wfTplBots.delete(${id});"> <span>${esc(name)}</span></label>`;
  }).join(''));
}

function _wfTplAll() { BOTS.forEach(b => _wfTplBots.add(Number(b.bot_id))); _wfTplBotsRender(); }

async function submitWfTemplate() {
  const errEl = document.getElementById('wfTplErr');
  const fail = m => { errEl.textContent = m; errEl.style.display = 'block'; };
  errEl.style.display = 'none';
  if (!_wfTplBots.size) return fail('Отметьте хотя бы одного бота');
  const name = document.getElementById('wfTplName').value.trim();
  if (!name) return fail('Введите название');
  const texts = {};
  document.querySelectorAll('#wfTplTexts textarea[data-wftpl]').forEach(el => { texts[el.dataset.wftpl] = el.value; });
  const bots = Array.from(_wfTplBots);
  const btn = document.getElementById('wfTplBtn');
  btn.disabled = true;
  try {
    const d = await api('/api/miniapp/workflows', { method: 'POST', body: JSON.stringify({ name, template: _wfTpl.key, bot_id: bots[0], texts }) });
    if (bots.length > 1) await api(`/api/miniapp/workflows/${d.id}/bots`, { method: 'POST', body: JSON.stringify({ bot_ids: bots }) });
    closeModal('mo-wf-tpl');
    let on = false;
    if (document.getElementById('wfTplActivate').checked) {
      const chk = await api(`/api/miniapp/workflows/${d.id}/check`);
      const probs = (chk && chk.problems) || [];
      if (!probs.some(p => p.level === 'block') && (!probs.length || await askConfirm('Перед включением:\n• ' + probs.map(p => p.text).join('\n• ') + '\n\nВсё равно включить?'))) {
        await api(`/api/miniapp/workflows/${d.id}`, { method: 'PATCH', body: JSON.stringify({ active: true }) });
        on = true;
      }
    }
    tg.HapticFeedback?.notificationOccurred('success');
    toast(on ? '✅ Сценарий создан и включён' + (bots.length > 1 ? ' на ' + bots.length + ' ботах' : '') : '✅ Сценарий создан — проверьте и включите');
    loadWorkflows();
    openWorkflowDetail(d.id, name);
  } catch(e) { fail('Ошибка: ' + errRu(e)); }
  finally { btn.disabled = false; }
}

async function openWorkflowDetail(wfId, wfName) {
  _currentWfId = wfId;
  const view = _wfView = {wfId};
  push('s-workflow-detail');
  document.getElementById('wfd-name').textContent = '🔄 ' + wfName;
  txt('wfd-body', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/workflows/' + wfId);
    if (!_wfHere(view)) return;
    view.revision = d.edit_revision;
    const steps = d.steps || [];
    _wfSteps = steps;
    // Зеркало воронки или автоворонки: шаги, включение и удаление живут в их
    // разделе, здесь — цель, статистика и журнал по людям.
    const legacy = !!d.legacy_kind;
    let html = '';
    // Почему сценарий не заработает — до того, как владелец его включит, а
    // не после жалоб подписчиков.
    const wfProblems = legacy ? [] : (d.problems || []);
    if (!legacy && d.problems_error) {
      // Пустой список помех означает «можно включать». Сбой проверки — это
      // НЕ «всё готово», и зелёный свет тут был бы ложью.
      html += '<div class="hint" style="margin:0 14px 8px;padding:8px 10px;border-radius:8px;'
        + 'background:var(--bg-orange-12, rgba(255,149,0,.12))"><b>⚠️ Проверку перед '
        + 'включением выполнить не удалось</b><br>' + esc(d.problems_error)
        + '<br>Это не значит, что помех нет: мы их не посмотрели.</div>';
    }
    if (wfProblems.length) {
      const blocks = wfProblems.filter(p => p.level === 'block');
      html += `<div class="hint" style="margin:0 14px 8px;padding:8px 10px;border-radius:8px;background:${blocks.length ? 'var(--bg-red-12, rgba(255,59,48,.12))' : 'var(--bg-orange-12, rgba(255,149,0,.12))'}">
        <b>${blocks.length ? '⛔ Сценарий не заработает' : '⚠️ Проверьте перед включением'}</b><br>${wfProblems.map(p => (p.level === 'block' ? '⛔ ' : '⚠️ ') + esc(p.text)).join('<br>')}</div>`;
    }

    _wfBotIds = (d.bot_ids && d.bot_ids.length) ? d.bot_ids.map(Number) : (d.bot_id ? [Number(d.bot_id)] : []);
    {
      const nm = id => { const b = (BOTS || []).find(x => Number(x.bot_id) === id); return b && b.username ? '@' + b.username : '#' + id; };
      let botsLine;
      if (!_wfBotIds.length) botsLine = 'все мои боты';
      else if (_wfBotIds.length === 1) botsLine = d.bot_username ? '@' + d.bot_username : nm(_wfBotIds[0]);
      else botsLine = _wfBotIds.slice(0, 3).map(nm).join(', ') + (_wfBotIds.length > 3 ? ' и ещё ' + (_wfBotIds.length - 3) : '') + ' (' + _wfBotIds.length + ')';
      html += `<div class="hint" style="margin:0 14px 8px;display:flex;justify-content:space-between;align-items:center;gap:8px"><span>🤖 Боты: ${esc(botsLine)}</span>${legacy ? '' : `<button class="btn btn-s" style="padding:4px 10px;font-size:var(--fs-sm);flex:0 0 auto" onclick="openWfBotsModal()">Изменить</button>`}</div>`;
    }
    if (legacy) {
      html += `<div class="hint" style="margin:0 14px 8px">🔗 ${esc(d.legacy_note || '')}${d.active ? '' : ' Сейчас воронка выключена.'}</div>`;
    } else html += `<div style="display:flex;gap:8px;padding:4px 16px 8px">
      <button class="btn btn-p" onclick="toggleWorkflow(${wfId},${d.active ? 'false' : 'true'})" style="flex:1 1 auto;font-size:var(--fs-md);padding:8px">${d.active ? '⏸ Пауза' : '▶️ Активировать'}</button>
      <button class="btn btn-s" onclick="runWorkflowTest(${wfId}, this)" style="flex:1 1 auto;font-size:var(--fs-md);padding:8px">🧪 Тестовый запуск</button>
      <button class="btn btn-s" onclick="copyWorkflow(${wfId}, this)" style="flex:0 0 auto;padding:8px 14px;font-size:var(--fs-md)" aria-label="Копия">📄</button>
      <button class="btn btn-s" onclick="exportWorkflow(${wfId}, this)" style="flex:0 0 auto;padding:8px 14px;font-size:var(--fs-md)" aria-label="Выгрузить" title="Выгрузить сценарий текстом">📤</button>
      <button class="btn btn-r" onclick="deleteWorkflow(${wfId}, this)" style="flex:0 0 auto;padding:8px 14px;font-size:var(--fs-md)" aria-label="Удалить">🗑</button>
    </div>`;
    // Способ запуска: без него включённый сценарий не запустится сам.
    const trig = d.trigger_type || 'manual';
    const trigOpts = Object.entries(d.triggers || {}).map(([k, v]) =>
      `<option value="${esc(k)}"${k === trig ? ' selected' : ''}>${esc(v)}</option>`).join('');
    // Подсказки для триггера «событие»: код события и его подпись по-русски.
    const evOpts = Object.entries(d.events || {}).map(([k, v]) =>
      `<option value="${esc(k)}">${esc(v)}</option>`).join('');
    if (!legacy) html += `<div class="sec">⚡ Когда запускать</div>
      <div style="padding:0 16px 8px">
        <select id="wfdTrigger" class="sel" onchange="wfTriggerHint('wfd')">${trigOpts}</select>
        <input type="text" id="wfdTriggerVal" class="inp" style="margin-top:6px" list="wfdEventList" value="${esc(d.trigger_value || '')}">
        <datalist id="wfdEventList">${evOpts}</datalist>
        <label class="chk-row" style="margin-top:6px"><input type="checkbox" id="wfdReentry" ${d.allow_reentry ? 'checked' : ''}> Можно проходить повторно</label>
        ${trig === 'webhook' && d.inbound_url ? `<div class="hint" style="margin-top:6px">🔗 POST-запрос на этот адрес запускает сценарий. Тело: {"user_id": 123, "vars": {"order": "A-17"}}, переменные — подстановки {{order}} в шагах. Человек должен уже знать бота.</div>
        <div style="display:flex;gap:6px;margin-top:6px">
          <input type="text" id="wfdInboundUrl" class="inp" style="flex:1 1 auto" readonly value="${esc(d.inbound_url)}" aria-label="Адрес входящего вебхука">
          <button class="btn btn-s" style="flex:0 0 auto;padding:8px 12px" onclick="copyToClipboard(document.getElementById('wfdInboundUrl').value)" aria-label="Скопировать адрес">📋</button>
          <button class="btn btn-s" style="flex:0 0 auto;padding:8px 12px" onclick="rotateWorkflowInbound(${wfId}, this)" aria-label="Новый адрес" title="Выдать новый адрес, старый перестанет работать">🔄</button>
        </div>` : ''}
        <button class="btn btn-s" style="width:100%;margin-top:6px" onclick="saveWorkflowTrigger(${wfId})">💾 Сохранить способ запуска</button>
        <div style="display:flex;gap:6px;margin-top:6px">
          <input type="text" id="wfdSendWindow" class="inp" style="flex:1 1 auto" placeholder="Писать только в часы, например 09-21" value="${esc(d.send_window || '')}">
          <input type="number" id="wfdMaxPerDay" class="inp" style="flex:0 0 110px" min="0" max="50" placeholder="≤ в сутки" aria-label="Не больше сообщений человеку в сутки" value="${d.max_per_day || ''}">
          <button class="btn btn-s" style="flex:0 0 auto" onclick="saveWorkflowSendWindow(${wfId})" aria-label="Сохранить часы отправки" title="Сохранить часы отправки">🌙</button>
        </div>
        <div class="hint" style="margin-top:4px">Второе поле — сколько сообщений за сутки человек может получить от всех сценариев бота, прежде чем этот подождёт. Часы — по времени человека. Ночью сообщение подождёт утра; ответ на только что нажатую кнопку уходит сразу.</div>
        ${(!d.active && trig !== 'manual') ? '<div class="hint" style="margin-top:6px">Сценарий выключен — сам он не запустится, пока вы его не активируете.</div>' : ''}
      </div>`;
    // Цель: достигнута — прогон завершается сам, дожим больше не идёт.
    const goal = d.goal_type || '';
    const goalOpts = '<option value="">Без цели</option>' + Object.entries(d.goals || {}).map(([k, v]) =>
      `<option value="${esc(k)}"${k === goal ? ' selected' : ''}>${esc(v)}</option>`).join('');
    html += `<div class="sec">🎯 Цель сценария</div>
      <div style="padding:0 16px 8px">
        <select id="wfdGoal" class="sel" onchange="wfGoalHint()">${goalOpts}</select>
        <input type="text" id="wfdGoalVal" class="inp" style="margin-top:6px" list="wfdEventList" value="${esc(d.goal_value || '')}" placeholder="Тег или событие">
        <div class="hint" style="margin-top:4px">Когда цель достигнута, человек выходит из сценария: оплатившему не придёт напоминание об оплате.</div>
        <button class="btn btn-s" style="width:100%;margin-top:6px" onclick="saveWorkflowGoal(${wfId})">💾 Сохранить цель</button>
      </div>`;
    html += _wfStatsSummary(d.stats);
    // Черновик: люди идут по опубликованной версии, пока её не заменят.
    if (!legacy && d.draft) {
      html += `<div class="sec">📝 Черновик шагов</div>
      <div class="hint" style="margin:0 16px 6px">Ниже — черновик. Люди сейчас проходят версию ${Number(d.steps_version) || 1} (${(d.published_steps || []).length} шаг.), пока вы не опубликуете правки. Тестовый запуск идёт по черновику.</div>
      <div style="display:flex;gap:8px;padding:0 16px 8px">
        <button class="btn btn-p" id="wfdPublishBtn" tabindex="0" style="flex:1 1 auto;min-height:36px;font-size:var(--fs-md)" onclick="publishWorkflowDraft(${Number(wfId)}, this)">🚀 Опубликовать</button>
        <button class="btn btn-s" id="wfdDiscardBtn" tabindex="0" style="flex:1 1 auto;min-height:36px;font-size:var(--fs-md)" onclick="discardWorkflowDraft(${Number(wfId)}, this)">↩️ Отменить черновик</button>
      </div>`;
    } else if (!legacy && d.active) {
      html += `<div class="hint" style="margin:0 16px 6px">Версия ${Number(d.steps_version) || 1}. Сценарий включён: правка шагов попадёт в черновик и дойдёт до людей после публикации.</div>`;
    }

    if (!steps.length) {
      html += empty('📝', 'Нет шагов', 'Нажмите + Шаг для добавления', {label:'➕ Добавить шаг', fn:'openWfAddStepModal()'});
    } else {
      // Схема со стрелками — screens/workflow_map.js.
      html += `<div style="padding:0 16px 8px"><button class="btn btn-s" style="width:100%" onclick="openWorkflowMap(${Number(wfId)})">🗺 Схема сценария</button></div>`;
      html += '<div class="funnel-flow">';
      steps.forEach((s, i) => {
        const typeIcons = { message: '💬', delay: '⏳', condition: '🔀', action: '⚡', webhook: '🌐', ask: '❓', invoice: '💳', split: '🎲', wait: '⏸', ai: '🤖' };
        const typeColors = { message: 'var(--blue)', delay: 'var(--orange)', condition: 'var(--purple)', action: 'var(--green)', webhook: 'var(--teal)', ask: 'var(--blue)', invoice: 'var(--green)', split: 'var(--purple)', wait: 'var(--orange)', ai: 'var(--purple)' };
        const typeNames = { message: 'СООБЩЕНИЕ', delay: 'ЗАДЕРЖКА', condition: 'УСЛОВИЕ', action: 'ДЕЙСТВИЕ', webhook: 'ВЕБХУК', ask: 'ВОПРОС', invoice: 'СЧЁТ', split: 'A/B-ДЕЛЕНИЕ', wait: 'ЖДАТЬ СОБЫТИЯ', ai: 'ОТВЕТ ИИ' };
        // Шаг без type ронял ВЕСЬ экран: undefined.toUpperCase() — TypeError,
        // он уходил в общий catch, и вместо сценария показывалась ошибка. Такие
        // шаги писал POST /workflow/create, требовавший ключ action вместо type.
        // Бэкенд теперь один язык и проверяет, а экран всё равно не падает на
        // данных, которые уже лежат в базе с тех времён.
        const stype = typeof s.type === 'string' ? s.type : '';
        const color = typeColors[stype] || 'var(--hint)';
        const icon = typeIcons[stype] || '•';
        const label = typeNames[stype] || (stype ? stype.toUpperCase() : 'ШАГ НЕИЗВЕСТНОГО ТИПА');
        const condName = (d.conditions || {})[s.condition] || s.condition;
        const actName = (d.actions || {})[s.action] || s.action;
        let body = s.text || (s.media ? 'Без подписи' : '') || (s.condition ? condName + (s.condition_value ? ': ' + s.condition_value : '') : '')
          || s.url || (s.action ? actName + (s.value ? ': ' + s.value : '') + (s.goto ? ' → шаг ' + s.goto : '') : '')
          || (stype === 'delay' ? 'Пауза перед следующим шагом' : stype === 'wait' ? 'Ждёт, пока с человеком не случится событие' : (stype === 'split' ? 'Случайное деление людей по веткам' : 'Нечего показать: шаг сохранён без параметров'));
        // Детали, без которых шаг не понять: куда ведут кнопки, куда пишется ответ.
        const extra = [];
        (s.buttons || []).forEach(b => extra.push('🔘 ' + b.text + (b.url ? ' (ссылка)' : (b.goto ? ' → шаг ' + b.goto : ' → дальше'))));
        if (s.media) extra.push({ photo: '🖼 фото', video: '🎬 видео', document: '📎 файл' }[s.media_kind || 'photo'] + ' прикреплено');
        if (stype === 'ask') extra.push('💾 в поле «' + s.save_as + '»' + (s.validate && s.validate !== 'any' ? ' · проверка: ' + s.validate : ''));
        if (stype === 'invoice') extra.push((s.currency === 'XTR' ? '⭐ ' + s.amount + ' звёзд' : (s.amount / 100) + ' ' + s.currency) + ' · ' + (s.title || ''));
        if (stype === 'ai') extra.push(s.save_as ? '💾 ответ ИИ в поле «' + s.save_as + '», не отправляется' : '💬 ответ ИИ уходит человеку' + (s.fallback ? ' · запасной текст есть' : ''));
        if (stype === 'wait') extra.push('⏸ ждёт «' + ((d.events || {})[s.event] || s.event) + '»' + (s.value ? ': ' + s.value : '') + ' · до ' + Math.round((s.timeout_minutes || 1440) / 60) + ' ч');
        if (stype === 'webhook') extra.push('🔁 повторов при сбое: ' + (s.retries ?? 3) + (s.save_as ? ' · 💾 ответ в {{' + s.save_as + '_…}}' : ''));
        if (s.else_goto) extra.push((stype === 'webhook' ? 'не удалось' : 'иначе') + ' → шаг ' + s.else_goto);
        if (s.timeout_goto) extra.push('нет ответа → шаг ' + s.timeout_goto);
        if (stype === 'delay' && s.until_field) extra.push('📅 до даты из поля «' + s.until_field + '»' + (s.offset_minutes ? (s.offset_minutes < 0 ? ', за ' + (-s.offset_minutes) : ', через ' + s.offset_minutes) + ' мин' : ''));
        if (stype === 'delay' && s.until_time) extra.push('до ' + s.until_time + ' по времени человека' + (s.weekdays_only ? ', только будни' : ''));
        (s.branches || []).forEach(b => extra.push('🎲 ' + b.label + ' · ' + b.weight + '% → шаг ' + b.goto));
        // У черновика своя нумерация шагов: счётчики опубликованной версии к нему не относятся.
        const st = d.draft ? null : ((d.stats || {}).steps || {})[String(i)];
        if (st) {
          const labels = (d.stats || {}).outcome_labels || {};
          const parts = Object.entries(st.outcomes || {}).map(([k, n]) => {
            if (k.startsWith('button:')) { const b = (s.buttons || [])[parseInt(k.slice(7), 10)]; return '«' + (b ? b.text : k) + '» ' + n; }
            if (k.startsWith('branch:')) { const b = (s.branches || [])[parseInt(k.slice(7), 10)]; return (b ? b.label : k) + ' ' + n; }
            return (labels[k] || k) + ' ' + n;
          });
          extra.push('👥 дошли ' + (st.reached || 0) + (parts.length ? ' · ' + parts.join(' · ') : ''));
        }
        const sp = ((d.stats || {}).splits || {})[String(i)];
        if (sp && sp.result) {
          const r = sp.result;
          const name = idx => ((s.branches || [])[idx] || {}).label || String.fromCharCode(65 + idx);
          extra.push(r.confident ? '🏆 Ветка ' + name(r.winner) + ' надёжно лучше'
            : (r.leader !== null && r.leader !== undefined ? '📈 Пока впереди ' + name(r.leader) + ', данных мало для вывода' : ''));
        }
        const isLast = i === steps.length - 1;
        html += `<div class="ffstep">
          <div class="ffstep-line">
            <div class="ffstep-dot" style="background:${color}">${icon}</div>
            ${!isLast ? '<div class="ffstep-tail"></div>' : ''}
          </div>
          <div class="ffstep-body" style="border-left:3px solid ${color}">
            <div class="ffstep-delay" style="color:${color};display:flex;justify-content:space-between;gap:6px"><span>${i + 1}. ${esc(label)} ${s.delay_minutes ? '· ' + s.delay_minutes + ' мин' : (s.until_time ? '· до ' + esc(s.until_time) : '')}</span>${legacy ? '' : `<span style="display:flex;gap:4px">${i > 0 ? `<span class="icon-btn sm" role="button" tabindex="0" aria-label="Поднять шаг" onclick="moveWorkflowStep(${wfId}, ${i}, ${i - 1}, this)">↑</span>` : ''}${!isLast ? `<span class="icon-btn sm" role="button" tabindex="0" aria-label="Опустить шаг" onclick="moveWorkflowStep(${wfId}, ${i}, ${i + 1}, this)">↓</span>` : ''}<span class="icon-btn sm" role="button" tabindex="0" aria-label="Изменить шаг" onclick="openWfAddStepModal(${i})">✏️</span><span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить шаг" onclick="deleteWorkflowStep(${wfId}, ${i}, this)">🗑</span></span>`}</div>
            <div class="ffstep-text">${esc(body)}</div>
            ${extra.length ? '<div class="hint" style="margin-top:4px">' + extra.map(esc).join('<br>') + '</div>' : ''}
          </div>
        </div>`;
      });
      html += '</div>';
    }

    if (d.runs_error) {
      html += '<div class="sec" style="margin-top:12px">📊 Последние запуски</div>'
        + '<div class="hint" style="margin:0 14px 8px">⚠️ Журнал запусков не '
        + 'прочитался: ' + esc(d.runs_error) + '. Это не «запусков не было».</div>';
    }
    if (d.runs && d.runs.length) {
      html += '<div class="sec" style="margin-top:12px">📊 Последние запуски</div>';
      // Статусы прогона пишут движок и удаление сценария: pending, running,
      // cancelled. 'completed' не писал никто, зато 'cancelled' попадал в
      // ветку «иначе» и отменённый прогон показывался как «🔵 В работе».
      const runNames = { done: '✅ Выполнен', completed: '✅ Выполнен', failed: '❌ Ошибка',
                         cancelled: '🚫 Отменён', pending: '⏳ Ожидает', running: '🔵 В работе',
                         waiting: '💬 Ждёт ответа', expired: '⌛ Не ответил в срок',
                         stopped: '⛔ Получатель недоступен' };
      const runColors = { done: 'var(--green)', completed: 'var(--green)', failed: 'var(--red)',
                          cancelled: 'var(--hint)', pending: 'var(--orange)', running: 'var(--blue)',
                          waiting: 'var(--blue)', expired: 'var(--hint)', stopped: 'var(--orange)' };
      html += '<div class="lst">' + d.runs.slice(0, 5).map(r => {
        const st = (r.status || '').toLowerCase();
        const sc = runColors[st] || 'var(--hint)';
        return `<div class="li" role="button" tabindex="0" onclick="openWorkflowRunLog(${r.id})">
          <div class="ava" style="background:${sc}15;color:${sc}">${r.goal_reached_at ? '🎯' : '▶️'}</div>
          <div class="li-body">
            <div class="li-name">${runNames[st] || esc(st || 'неизвестно')}</div>
            <div class="li-sub">Шаг ${Math.min((r.current_step || 0) + 1, r.total_steps || 0)}/${r.total_steps || 0} · ${ago(r.started_at)}${r.source ? ' · из «' + esc(r.source) + '»' : ''}${r.error_message ? ' · ' + esc(r.error_message) : ''}</div>
          </div>
          ${['running', 'waiting', 'pending'].includes(st) ? `<div class="li-right"><button class="btn btn-s" style="padding:4px 10px;font-size:var(--fs-sm)" onclick="event.stopPropagation();cancelWorkflowRun(${r.id})">⏹ Стоп</button></div>` : ''}
          ${st === 'failed' ? `<div class="li-right"><button class="btn btn-s" style="padding:4px 10px;font-size:var(--fs-sm)" onclick="event.stopPropagation();retryWorkflowRun(${r.id})">🔁 Повторить</button></div>` : ''}
        </div>`;
      }).join('') + '</div>';
      if (d.runs.some(r => (r.status || '').toLowerCase() === 'failed')) {
        html += `<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="retryWorkflowFailed(${wfId}, this)">🔁 Повторить все упавшие за неделю</button>`;
      }
    }

    txt('wfd-body', html);
    wfTriggerHint('wfd');
    wfGoalHint();
  } catch(e) { if (!_wfHere(view)) return; txt('wfd-body', errHtml(errRu(e), retryCall('openWorkflowDetail', wfId, wfName))); }
}

// Сумма оплаты для экрана: звёзды целыми, валюта — из копеек/центов.
function _wfMoney(amount, currency) {
  const a = Number(amount || 0);
  return currency === 'XTR' ? '⭐ ' + num(a) : num(Math.round(a) / 100) + ' ' + esc(currency || '');
}

// Сводка сценария: сколько людей, сколько дошло до цели, выручка, источники.
function _wfStatsSummary(stats) {
  if (!stats || !stats.runs || !Number(stats.runs.total)) return '';
  const r = stats.runs;
  const total = Number(r.total || 0);
  const conv = stats.conversion === 'goal' ? Number(r.goal || 0) : Number(r.completed || 0);
  const rate = total ? Math.round(conv * 1000 / total) / 10 : 0;
  const rev = (stats.revenue || []).map(x => _wfMoney(x.amount, x.currency) + ' (' + x.payments + ')').join(' · ');
  let html = `<div class="sec">📈 Результат</div>
    <div class="hint" style="margin:0 16px 4px">Людей: ${num(total)} · сейчас в сценарии: ${num(r.active || 0)} · ${stats.conversion === 'goal' ? 'дошли до цели' : 'прошли до конца'}: ${num(conv)} (${String(rate).replace('.', ',')}%)${Number(r.dropped || 0) ? ' · отвалились: ' + num(r.dropped) : ''}</div>`;
  if (rev) html += `<div class="hint" style="margin:0 16px 4px">💰 Выручка: ${rev}</div>`;
  const src = (stats.sources || []).filter(x => x.source);
  if (src.length) {
    html += `<div class="hint" style="margin:0 16px 8px">🔗 Источники (параметр ссылки): ` +
      src.map(x => '«' + esc(x.source) + '» ' + x.runs + ' чел.' + (x.paid ? ', оплатили ' + x.paid : '') + (x.goals ? ', цель ' + x.goals : '')).join(' · ') + '</div>';
  }
  // Воронка по шагам для каждого источника: где отваливается какой трафик.
  const fun = (stats.funnel_by_source || []).filter(x => Number(x.runs));
  if (src.length && fun.length) {
    html += `<div class="sec">🔻 Воронка по источникам</div>` + fun.map(x => {
      const parts = Object.entries(x.steps || {}).map(([i, n]) =>
        'шаг ' + (Number(i) + 1) + ': ' + n + ' (' + Math.round(n * 100 / x.runs) + '%)');
      return `<div class="hint" style="margin:0 16px 4px"><b>${x.source ? '«' + esc(x.source) + '»' : 'без источника'}</b> · ${num(x.runs)} чел. — ${parts.join(' → ') || 'ещё никто не дошёл до шагов'}</div>`;
    }).join('');
  }
  return html;
}

function wfGoalHint() {
  const g = document.getElementById('wfdGoal');
  const v = document.getElementById('wfdGoalVal');
  if (!g || !v) return;
  v.style.display = (g.value === 'tag_added' || g.value === 'event' || g.value === 'deal_stage') ? 'block' : 'none';
  v.placeholder = g.value === 'tag_added' ? 'Имя тега'
    : (g.value === 'deal_stage' ? 'Этап: выиграна, проиграна, переговоры…' : 'Выберите событие из подсказок к полю');
}

async function saveWorkflowGoal(wfId) {
  const goal_type = document.getElementById('wfdGoal').value;
  const goal_value = document.getElementById('wfdGoalVal').value.trim();
  try {
    await api(`/api/miniapp/workflows/${wfId}`, { method: 'PATCH', body: JSON.stringify({ goal_type, goal_value }) });
    toast('✅ Цель сохранена');
    _wfReopen();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function openWorkflowRunLog(runId) {
  document.getElementById('mo-wf-runlog').classList.add('show');
  txt('wfRunLogBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api(`/api/miniapp/workflow/run/${runId}/log`);
    const labels = d.outcome_labels || {};
    const who = d.username ? '@' + d.username : (d.first_name || (d.chat_id ? 'id ' + d.chat_id : 'без получателя'));
    let html = `<div class="hint" style="margin-bottom:8px">👤 ${esc(who)}${d.source ? ' · пришёл из «' + esc(d.source) + '»' : ''} · начат ${ago(d.started_at)}${d.goal_reached_at ? ' · 🎯 цель достигнута' : ''}</div>`;
    const rows = d.steps_log || [];
    if (!rows.length) {
      html += empty('🧾', 'Журнал пуст', 'Шаги этого прогона ещё не выполнялись');
    } else {
      html += '<div class="lst">' + rows.map(x => {
        let what = labels[x.outcome] || x.outcome;
        if (x.outcome.startsWith('button:')) what = 'нажал кнопку';
        if (x.outcome.startsWith('branch:')) what = 'попал в ветку';
        const money = x.amount ? ' · ' + _wfMoney(x.amount, x.currency) : '';
        return `<div class="li"><div class="li-body">
          <div class="li-name">Шаг ${x.step_idx + 1} · ${esc(what)}${money}</div>
          <div class="li-sub">${x.detail ? esc(x.detail) + ' · ' : ''}${ago(x.created_at)}</div>
        </div></div>`;
      }).join('') + '</div>';
    }
    if (d.status === 'failed') {
      html += `<div class="hint" style="margin-top:8px">❌ ${esc(d.error_message || 'Сбой')}</div>
        <button class="btn btn-p" style="width:100%;margin-top:8px" onclick="retryWorkflowRun(${runId})">🔁 Повторить с шага сбоя</button>`;
    }
    txt('wfRunLogBody', html);
  } catch(e) { txt('wfRunLogBody', errHtml(errRu(e), retryCall('openWorkflowRunLog', runId))); }
}

function _wfReopen() {
  openWorkflowDetail(_currentWfId, document.getElementById('wfd-name').textContent.replace('🔄 ', ''));
}

async function saveWorkflowTrigger(wfId) {
  const trigger_type = document.getElementById('wfdTrigger').value;
  const trigger_value = document.getElementById('wfdTriggerVal').value.trim();
  const allow_reentry = document.getElementById('wfdReentry').checked;
  try {
    await api(`/api/miniapp/workflows/${wfId}`, { method: 'PATCH', body: JSON.stringify({ trigger_type, trigger_value, allow_reentry }) });
    toast('✅ Способ запуска сохранён');
    _wfReopen();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function rotateWorkflowInbound(wfId, btn) {
  if (!await askConfirm('Выдать новый адрес? Старый сразу перестанет запускать сценарий.')) return;
  btn.disabled = true;
  try {
    const d = await api(`/api/miniapp/workflows/${wfId}/inbound_token`, { method: 'POST', body: '{}' });
    document.getElementById('wfdInboundUrl').value = d.inbound_url || '';
    toast('🔗 Новый адрес готов — обновите его во внешней системе');
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
  finally { btn.disabled = false; }
}

async function saveWorkflowSendWindow(wfId) {
  const send_window = document.getElementById('wfdSendWindow').value.trim();
  const max_per_day = document.getElementById('wfdMaxPerDay').value.trim();
  try {
    const d = await api(`/api/miniapp/workflows/${wfId}/send_window`, { method: 'POST', body: JSON.stringify({ send_window, max_per_day }) });
    toast((d.send_window ? '🌙 Пишем людям только ' + d.send_window : '🌙 Пишем в любое время')
      + (d.max_per_day ? ' · не больше ' + d.max_per_day + ' в сутки от всех сценариев' : ''));
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function runWorkflowTest(wfId, el) {
  if (el) el.disabled = true;
  try {
    const d = await api(`/api/miniapp/workflow/${wfId}/execute`, { method: 'POST', body: '{}' });
    toast('🧪 Запущено — сообщения придут вам в бота');
    setTimeout(_wfReopen, 4000);
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
  finally { if (el) el.disabled = false; }
}

function _wfHere(view) {
  return view && view===_wfView && STACK.at(-1)==='s-workflow-detail';
}

function _wfVersion(view) {
  if (!view?.revision) throw Object.assign(new Error('Откройте свежую версию сценария'),{status:412});
  return {'If-Match':view.revision};
}

function _wfWriteError(error,view) {
  if (!_wfHere(view)) return;
  toast('⚠️ '+errRu(error,'Ошибка'));
  if (error.status===412 && !document.getElementById('mo-wf-step').classList.contains('show')) _wfReopen();
}

async function refreshWorkflowEditor() {
  const form=_wfForm;
  if (!await askConfirm('Обновить шаги? Скопируйте введённый текст, если хотите перенести его в свежую версию.')) return;
  if (form!==_wfForm || !document.getElementById('mo-wf-step').classList.contains('show')) return;
  closeModal('mo-wf-step');
  if (_wfHere(_wfView)) _wfReopen();
}

async function deleteWorkflowStep(wfId, idx, el) {
  const view=_wfView;
  if (!_wfHere(view) || String(view.wfId)!==String(wfId)) return;
  if (!await confirmDelete('Удалить шаг ' + (idx + 1), el) || !_wfHere(view)) return;
  try {
    await api(`/api/miniapp/workflows/${wfId}/steps/${idx}`, { method: 'DELETE', headers:_wfVersion(view) });
    toast('🗑 Шаг удалён');
    if (_wfHere(view)) _wfReopen();
  } catch(e) { _wfWriteError(e,view); }
}

async function publishWorkflowDraft(wfId, el) {
  const view=_wfView;
  if (!_wfHere(view) || String(view.wfId)!==String(wfId)) return;
  if (el) el.disabled = true;
  try {
    const r = await api(`/api/miniapp/workflows/${wfId}/publish`, { method: 'POST', headers:_wfVersion(view), body: '{}' });
    toast('🚀 Опубликована версия ' + ((r && r.steps_version) || '') + ': новые люди пойдут по ней');
    if (_wfHere(view)) _wfReopen();
  } catch(e) { _wfWriteError(e,view); }
  finally { if (el) el.disabled = false; }
}

async function discardWorkflowDraft(wfId, el) {
  const view=_wfView;
  if (!_wfHere(view) || String(view.wfId)!==String(wfId)) return;
  if (!await confirmDelete('Отменить черновик', el) || !_wfHere(view)) return;
  try {
    await api(`/api/miniapp/workflows/${wfId}/discard_draft`, { method: 'POST', headers:_wfVersion(view), body: '{}' });
    toast('↩️ Черновик отменён');
    if (_wfHere(view)) _wfReopen();
  } catch(e) { _wfWriteError(e,view); }
}

// Упавший прогон продолжается с шага, на котором сломался: уже
// отправленное человеку второй раз не уходит.
async function retryWorkflowRun(runId) {
  try {
    await api(`/api/miniapp/workflow/run/${runId}/retry`, { method: 'POST', body: '{}' });
    toast('🔁 Прогон продолжен с шага сбоя');
    closeModal('mo-wf-runlog');
    _wfReopen();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function retryWorkflowFailed(wfId, el) {
  if (el) el.disabled = true;
  try {
    const d = await api(`/api/miniapp/workflow/${wfId}/retry_failed`, { method: 'POST', body: '{}' });
    toast(d.retried ? `🔁 Повторено прогонов: ${d.retried}` + (d.skipped ? ` · пропущено: ${d.skipped}` : '') : 'Упавших прогонов за неделю нет');
    _wfReopen();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
  finally { if (el) el.disabled = false; }
}

async function cancelWorkflowRun(runId) {
  try {
    await api(`/api/miniapp/workflow/run/${runId}/cancel`, { method: 'POST', body: '{}' });
    toast('⏹ Прогон остановлен');
    _wfReopen();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

async function toggleWorkflow(wfId, active) {
  try {
    if (active === 'true') {
      // Проверка до включения: блокирующее — отказ с причиной, остальное —
      // предупреждение, которое владелец подтверждает осознанно.
      const chk = await api(`/api/miniapp/workflows/${wfId}/check`);
      const probs = (chk && chk.problems) || [];
      const blocks = probs.filter(p => p.level === 'block');
      if (blocks.length) {
        await askConfirm('Сценарий не заработает:\n• ' + blocks.map(p => p.text).join('\n• ') + '\n\nИсправьте это и включите снова.');
        return;
      }
      if (probs.length && !await askConfirm('Перед включением:\n• ' + probs.map(p => p.text).join('\n• ') + '\n\nВсё равно включить?')) return;
    }
    await api(`/api/miniapp/workflows/${wfId}`, { method: 'PATCH', body: JSON.stringify({ active: active === 'true' }) });
    toast(active === 'true' ? '▶️ Активирован' : '⏸ На паузе');
    back();
    loadWorkflows();
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

// Выгрузка — текст JSON в буфер обмена: им делятся и хранят как резервную копию.
async function exportWorkflow(wfId, el) {
  if (el) el.disabled = true;
  try {
    const d = await api(`/api/miniapp/workflows/${wfId}/export`);
    await copyToClipboard(JSON.stringify(d), '📤 Сценарий скопирован — вставьте его в «Загрузить» в другом аккаунте');
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
  finally { if (el) el.disabled = false; }
}

async function importWorkflow() {
  const data = await askPrompt('Вставьте выгрузку сценария', { multiline: true });
  if (!data) return;
  let bot_id;
  if (BOTS && BOTS.length) {
    const pick = await askChoice('Для какого бота?', BOTS.map(b => ({ value: b.bot_id, label: '@' + (b.username || b.bot_id) }))
      .concat([{ value: 'none', label: 'Без бота' }]));
    if (pick === null) return;
    if (pick !== 'none') bot_id = pick;
  }
  try {
    const d = await api('/api/miniapp/workflows/import', { method: 'POST', body: JSON.stringify({ data, bot_id }) });
    toast(`📥 Загружен · шагов: ${d.steps}` + (d.adapted_steps ? ` · поправить: ${d.adapted_steps}` : '') + ' · он выключен');
    loadWorkflows();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
}

// Копия рождается выключенной: на другом боте её сначала правят, потом включают.
async function copyWorkflow(wfId, el) {
  let bot_id;
  if (BOTS && BOTS.length > 1) {
    const pick = await askChoice('Для какого бота копия?', [{ value: 'same', label: 'Тот же бот' }]
      .concat(BOTS.map(b => ({ value: b.bot_id, label: '@' + (b.username || b.bot_id) }))));
    if (pick === null) return;
    if (pick !== 'same') bot_id = pick;
  }
  if (el) el.disabled = true;
  try {
    const d = await api(`/api/miniapp/workflows/${wfId}/copy`, { method: 'POST', body: JSON.stringify({ bot_id }) });
    toast('📄 Создана копия «' + d.name + '» — она выключена');
    back();
    loadWorkflows();
  } catch(e) { toast('⚠️ ' + errRu(e, 'Ошибка')); }
  finally { if (el) el.disabled = false; }
}

async function deleteWorkflow(wfId, _el) {
  if (!await confirmDelete('Удалить сценарий', _el)) return;
  try {
    await api(`/api/miniapp/workflows/${wfId}`, { method: 'DELETE' });
    toast('🗑 Удалён');
    back();
    loadWorkflows();
  } catch(e) { toast('⚠️ ' + errRu(e,'Ошибка')); }
}

async function openWfBotsModal() {
  if (!_currentWfId) return;
  // Раньше тут стояло «Сначала загрузите боты» — совет, которому с этого
  // экрана последовать нельзя. И вторая половина беды: поиск в окне идёт ПО
  // ЗАГРУЖЕННЫМ, а список ботов приходит страницей по 500, то есть бот за
  // потолком страницы для сценария не существовал вовсе и «Ничего не
  // найдено» было неправдой. Грузим сами и берём весь список (потолок ручки
  // 5000).
  if (!BOTS.length || BOTS_TOTAL > BOTS.length) {
    try {
      const d = await api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT);
      BOTS = listOf(d, 'bots');
      BOTS_TOTAL = Number(totalOf(d, BOTS));
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Список ботов не загрузился'));
      if (!BOTS.length) return;
    }
  }
  _wfBotsPick = new Set(_wfBotIds);
  document.getElementById('wfBotsFilter').value = '';
  document.getElementById('wfBotsErr').style.display = 'none';
  _wfBotsRender();
  document.getElementById('mo-wf-bots').classList.add('show');
}

function _wfBotsRender() {
  const q = (document.getElementById('wfBotsFilter').value || '').trim().toLowerCase();
  const list = BOTS.filter(b => !q || String(b.username || b.first_name || b.bot_id).toLowerCase().includes(q));
  txt('wfBotsList', list.map(b => {
    const id = Number(b.bot_id);
    const name = b.username ? '@' + b.username : (b.first_name || 'Бот #' + id);
    return `<label class="chk-row" style="display:flex;gap:8px;align-items:center;padding:6px 2px;cursor:pointer"><input type="checkbox" ${_wfBotsPick.has(id) ? 'checked' : ''} onchange="_wfBotsToggle(${id}, this.checked)"> <span>${esc(name)}</span>${b.is_active === false ? '<span class="hint">· отключён</span>' : ''}</label>`;
  }).join('') || '<div class="hint">Ничего не найдено среди ' + num(BOTS.length) + '</div>');
  document.getElementById('wfBotsCount').textContent = _wfBotsPick.size ? 'Отмечено ботов: ' + _wfBotsPick.size : 'Не отмечено — сценарий будет на всех ваших ботах';
}

function _wfBotsToggle(id, on) { if (on) _wfBotsPick.add(id); else _wfBotsPick.delete(id); _wfBotsRender(); }

function _wfBotsAll(on) {
  const q = (document.getElementById('wfBotsFilter').value || '').trim().toLowerCase();
  BOTS.filter(b => !q || String(b.username || b.first_name || b.bot_id).toLowerCase().includes(q))
    .forEach(b => { if (on) _wfBotsPick.add(Number(b.bot_id)); else _wfBotsPick.delete(Number(b.bot_id)); });
  _wfBotsRender();
}

async function submitWfBots() {
  const btn = document.getElementById('wfBotsBtn');
  const errEl = document.getElementById('wfBotsErr');
  errEl.style.display = 'none';
  btn.disabled = true;
  try {
    const r = await api(`/api/miniapp/workflows/${_currentWfId}/bots`, { method: 'POST', body: JSON.stringify({ bot_ids: Array.from(_wfBotsPick) }) });
    closeModal('mo-wf-bots');
    const notes = (r.results || []).filter(x => x.reason).map(x => (x.username ? '@' + x.username : '#' + x.bot_id) + ': ' + x.reason);
    if (notes.length) await askConfirm('Подключено ботов: ' + (r.connected || 0) + (r.skipped ? ', пропущено: ' + r.skipped : '') + '\n\n• ' + notes.slice(0, 15).join('\n• ') + (notes.length > 15 ? '\n…и ещё ' + (notes.length - 15) : ''));
    else toast(r.connected ? '✅ Сценарий на ботах: ' + r.connected : '✅ Сценарий на всех ваших ботах');
    _wfReopen();
  } catch(e) { errEl.textContent = errRu(e); errEl.style.display = 'block'; }
  finally { btn.disabled = false; }
}

async function moveWorkflowStep(wfId, from, to, el) {
  const view=_wfView;
  if (!_wfHere(view) || String(view.wfId)!==String(wfId)) return;
  if (el) el.style.pointerEvents = 'none';
  try {
    const r = await api(`/api/miniapp/workflows/${wfId}/steps/${from}/move`, { method: 'POST', headers:_wfVersion(view), body: JSON.stringify({ to }) });
    toast(r && r.draft ? '↕️ Шаг переставлен в черновике' : '↕️ Шаг переставлен');
    if (_wfHere(view)) _wfReopen();
  } catch(e) { _wfWriteError(e,view); if (el) el.style.pointerEvents = ''; }
}

// Шаг → поля модалки: та же форма, что при добавлении, только заполненная.
function _wfFillStepModal(s) {
  const set = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = v; };
  const typeEl = document.getElementById('wfStepType');
  typeEl.value = s.type || 'message';
  typeEl.dispatchEvent(new Event('change'));
  set('wfStepMsg', s.text || '');
  if (s.type === 'message') {
    set('wfStepMedia', s.media || '');
    if (s.media_kind) set('wfStepMediaKind', s.media_kind);
    set('wfStepButtons', (s.buttons || []).map(b => b.url ? b.text + ' | ' + b.url : (b.goto ? b.text + ' -> ' + b.goto : b.text)).join('\n'));
  } else if (s.type === 'ask') {
    set('wfStepSaveAs', s.save_as); set('wfStepValidate', s.validate || 'any');
  } else if (s.type === 'delay') {
    set('wfStepDelay', s.delay_minutes || ''); set('wfStepUntil', s.until_time || '');
    set('wfStepUntilField', s.until_field || ''); set('wfStepOffset', s.offset_minutes || '');
    const wd = document.getElementById('wfStepWeekdays'); if (wd) wd.checked = !!s.weekdays_only;
  } else if (s.type === 'split') {
    set('wfStepBranches', (s.branches || []).map(b => b.label + ' ' + b.weight + (b.goto ? ' -> ' + b.goto : '')).join('\n'));
  } else if (s.type === 'condition') {
    set('wfStepCondition', s.condition); set('wfStepConditionVal', s.condition_value || ''); set('wfStepElseGoto', s.else_goto || '');
  } else if (s.type === 'action') {
    set('wfStepAction', s.action); set('wfStepActionVal', s.action === 'goto' ? (s.goto || s.value || '') : (s.value || ''));
  } else if (s.type === 'invoice') {
    set('wfStepInvTitle', s.title || ''); set('wfStepInvAmount', s.amount || ''); if (s.currency) set('wfStepInvCurrency', s.currency);
  } else if (s.type === 'ai') {
    set('wfStepAiPrompt', s.text || ''); set('wfStepAiSaveAs', s.save_as || ''); set('wfStepAiFallback', s.fallback || '');
  } else if (s.type === 'wait') {
    set('wfStepWaitEvent', s.event || ''); set('wfStepWaitValue', s.value || '');
    set('wfStepWaitTimeout', s.timeout_minutes || ''); set('wfStepWaitTimeoutGoto', s.timeout_goto || '');
  } else if (s.type === 'webhook') {
    set('wfStepUrl', s.url || ''); set('wfStepWhSaveAs', s.save_as || '');
    set('wfStepWhRetries', s.retries ?? ''); set('wfStepWhElseGoto', s.else_goto || '');
  }
}

function openWfAddStepModal(editIdx) {
  if (!_wfHere(_wfView)) return;
  _wfEditIdx = (typeof editIdx === 'number' && _wfSteps[editIdx]) ? editIdx : null;
  _wfForm={view:_wfView, idx:_wfEditIdx};
  document.getElementById('wfRefreshSteps').style.display='none';
  document.getElementById('wfStepSubmitBtn').disabled=false;
  ['wfStepMsg', 'wfStepDelay', 'wfStepConditionVal', 'wfStepButtons', 'wfStepSaveAs', 'wfStepMedia',
   'wfStepElseGoto', 'wfStepActionVal', 'wfStepInvTitle', 'wfStepInvAmount', 'wfStepUrl',
   'wfStepWhSaveAs', 'wfStepWhRetries', 'wfStepWhElseGoto',
   'wfStepWaitEvent', 'wfStepWaitValue', 'wfStepWaitTimeout', 'wfStepWaitTimeoutGoto',
   'wfStepAiPrompt', 'wfStepAiSaveAs', 'wfStepAiFallback',
   'wfStepUntil', 'wfStepUntilField', 'wfStepOffset', 'wfStepBranches']
    .forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
  document.getElementById('wfStepErr').style.display = 'none';
  const editing = _wfEditIdx !== null;
  document.getElementById('wfStepTitle').textContent = editing ? '✏️ Шаг ' + (_wfEditIdx + 1) : '➕ Добавить шаг';
  document.getElementById('wfStepSubmitBtn').textContent = editing ? '💾 Сохранить шаг' : '➕ Добавить шаг';
  if (editing) _wfFillStepModal(_wfSteps[_wfEditIdx]);
  document.getElementById('mo-wf-step').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function wfStepTypeChanged(v) {
  const show = (id, on) => { document.getElementById(id).style.display = on ? 'block' : 'none'; };
  show('wfStepMsgField', ['message', 'ask', 'invoice'].includes(v));
  document.getElementById('wfStepMsgLbl').textContent = v === 'ask' ? 'Вопрос' : (v === 'invoice' ? 'Описание счёта' : 'Текст сообщения');
  show('wfStepButtonsField', v === 'message');
  show('wfStepMediaField', v === 'message');
  show('wfStepAskField', v === 'ask');
  show('wfStepDelayField', v === 'delay');
  show('wfStepConditionField', v === 'condition');
  show('wfStepActionField', v === 'action');
  show('wfStepInvoiceField', v === 'invoice');
  show('wfStepWebhookField', v === 'webhook');
  show('wfStepSplitField', v === 'split');
  show('wfStepWaitField', v === 'wait');
  show('wfStepAiField', v === 'ai');
}

// «A 50 -> 3» — ветка A-деления: название, доля, шаг перехода.
function _wfParseBranches(raw) {
  return (raw || '').split('\n').map(l => l.trim()).filter(Boolean).map((l, i) => {
    const g = l.split('->');
    const head = g[0].trim().split(/\s+/);
    const weight = parseInt(head[head.length - 1], 10);
    const label = isNaN(weight) ? head.join(' ') : head.slice(0, -1).join(' ');
    return { label: label || String.fromCharCode(65 + i), weight: isNaN(weight) ? 50 : weight,
             goto: g.length > 1 ? (parseInt(g[1], 10) || undefined) : undefined };
  });
}

// «Текст -> 3», «Текст | https://…», «Текст» — в кнопки шага.
function _wfParseButtons(raw) {
  return (raw || '').split('\n').map(l => l.trim()).filter(Boolean).map(l => {
    const u = l.split('|');
    if (u.length > 1) return { text: u[0].trim(), url: u.slice(1).join('|').trim() };
    const g = l.split('->');
    if (g.length > 1) return { text: g[0].trim(), goto: parseInt(g[1], 10) || undefined };
    return { text: l };
  });
}

async function submitWfAddStep() {
  const form=_wfForm, modal=document.getElementById('mo-wf-step');
  const btn=document.getElementById('wfStepSubmitBtn');
  if (!form || btn.disabled || !modal.classList.contains('show')) return;
  const val = id => (document.getElementById(id).value || '').trim();
  const type = val('wfStepType');
  const text = val('wfStepMsg');
  const errEl = document.getElementById('wfStepErr');
  errEl.style.display = 'none';
  const fail = m => { errEl.textContent = m; errEl.style.display = 'block'; };
  const payload = { type };
  if (type === 'message') {
    const media = val('wfStepMedia');
    if (!text && !media) return fail('Введите текст сообщения или добавьте вложение');
    payload.text = text;
    if (media) { payload.media = media; payload.media_kind = val('wfStepMediaKind'); }
    const buttons = _wfParseButtons(val('wfStepButtons'));
    if (buttons.length) payload.buttons = buttons;
  } else if (type === 'ask') {
    if (!text) return fail('Введите вопрос');
    if (!val('wfStepSaveAs')) return fail('Укажите поле, куда сохранить ответ');
    Object.assign(payload, { text, save_as: val('wfStepSaveAs'), validate: val('wfStepValidate') });
  } else if (type === 'delay') {
    const until = val('wfStepUntil');
    if (val('wfStepUntilField')) {
      payload.until_field = val('wfStepUntilField');
      payload.offset_minutes = parseInt(val('wfStepOffset'), 10) || 0;
    } else if (until) {
      payload.until_time = until;
      payload.weekdays_only = document.getElementById('wfStepWeekdays').checked;
    } else {
      const m = parseInt(val('wfStepDelay'), 10);
      if (!m) return fail('Укажите задержку в минутах или время');
      payload.delay_minutes = m;
    }
  } else if (type === 'split') {
    const branches = _wfParseBranches(val('wfStepBranches'));
    if (branches.length < 2) return fail('Нужно хотя бы две ветки');
    payload.branches = branches;
  } else if (type === 'condition') {
    Object.assign(payload, { condition: val('wfStepCondition'), condition_value: val('wfStepConditionVal') });
    const eg = parseInt(val('wfStepElseGoto'), 10);
    if (eg) payload.else_goto = eg;
  } else if (type === 'action') {
    Object.assign(payload, { action: val('wfStepAction'), value: val('wfStepActionVal') });
  } else if (type === 'invoice') {
    Object.assign(payload, { title: val('wfStepInvTitle'), text, amount: parseInt(val('wfStepInvAmount'), 10), currency: val('wfStepInvCurrency') });
  } else if (type === 'ai') {
    if (!val('wfStepAiPrompt')) return fail('Напишите, что должен сделать ИИ');
    payload.text = val('wfStepAiPrompt');
    if (val('wfStepAiSaveAs')) payload.save_as = val('wfStepAiSaveAs');
    if (val('wfStepAiFallback')) payload.fallback = val('wfStepAiFallback');
  } else if (type === 'wait') {
    if (!val('wfStepWaitEvent')) return fail('Выберите событие');
    payload.event = val('wfStepWaitEvent');
    if (val('wfStepWaitValue')) payload.value = val('wfStepWaitValue');
    const wt = parseInt(val('wfStepWaitTimeout'), 10);
    if (wt) payload.timeout_minutes = wt;
    const wg = parseInt(val('wfStepWaitTimeoutGoto'), 10);
    if (wg) payload.timeout_goto = wg;
  } else if (type === 'webhook') {
    payload.url = val('wfStepUrl');
    if (val('wfStepWhSaveAs')) payload.save_as = val('wfStepWhSaveAs');
    if (val('wfStepWhRetries') !== '') payload.retries = parseInt(val('wfStepWhRetries'), 10);
    const weg = parseInt(val('wfStepWhElseGoto'), 10);
    if (weg) payload.else_goto = weg;
  }
  let stale=false;
  btn.disabled=true;
  const here=()=>_wfForm===form && modal.classList.contains('show');
  try {
    if (!_wfHere(form.view)) throw Object.assign(new Error(),{status:412});
    const editing = form.idx !== null;
    const opts={headers:_wfVersion(form.view),body:JSON.stringify(payload)};
    const r=editing
      ? await api(`/api/miniapp/workflows/${form.view.wfId}/steps/${form.idx}`,{...opts,method:'PUT'})
      : await api(`/api/miniapp/workflows/${form.view.wfId}/steps`,{...opts,method:'POST'});
    if (!here() || !_wfHere(form.view)) return;
    closeModal('mo-wf-step');
    _wfEditIdx = null;
    toast(editing ? (r && r.draft ? '✅ Шаг изменён в черновике' : '✅ Шаг изменён')
                  : (r && r.draft ? '✅ Шаг добавлен в черновик' : '✅ Шаг добавлен'));
    _wfReopen();
  } catch(e) {
    if (!here()) return;
    stale=e.status===412;
    fail(stale?'Сценарий изменился. Введённое осталось в форме. Скопируйте правку и обновите шаги.':'Ошибка: '+errRu(e));
    if(stale) document.getElementById('wfRefreshSteps').style.display='';
  } finally {
    if (_wfForm===form && !stale) btn.disabled=false;
  }
}

// ── AUDIENCE ANALYTICS ──────────────────────────────────────────
function filterAudSegment(i, el) {
  // Раньше смена чипа перезагружала весь экран по сети ради фильтра по уже
  // загруженному списку: лишний запрос и мигание всех блоков.
  _audSegFilter = (i === null || i === undefined) ? null : (_AUD_SEGMENTS[i]||{}).name;
  renderAudSegmentChips(_AUD_SEGMENTS);
  renderAudSegments(_AUD_SEGMENTS);
}

async function openAudSegment(i) {
  const seg = _AUD_SEGMENTS[i];
  if (!seg || !seg.key) return;
  push('s-audseg');
  txt('audseg-title', seg.name||'');
  _AUDSEG = {key: seg.key, name: seg.name||''};
  loadAudSegment(100);
}

async function loadAudSegment(limit) {
  if (!_AUDSEG) return;
  const cap = Math.max(1, Math.min(Number(limit)||100, 500));
  txt('audsegBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const d = await api('/api/miniapp/audience_analytics/segment?key='
      + encodeURIComponent(_AUDSEG.key) + '&limit=' + cap
      + (_AUDSEG.bot ? '&bot_id=' + Number(_AUDSEG.bot) : ''));
    _AUDSEG_ROWS = d.items||[];
    _AUDSEG_TOTAL = Number(d.total||_AUDSEG_ROWS.length);
    if (!_AUDSEG_ROWS.length) {
      txt('audsegBody', empty('👥','В сегменте пусто',
        'Записанной активности по этим подписчикам нет'));
      return;
    }
    let note = anCap(_AUDSEG_ROWS.length, _AUDSEG_TOTAL,
                     'человек', 'человека', 'человек');
    if (_AUDSEG_TOTAL > _AUDSEG_ROWS.length) {
      note += cap < 500
        ? `<button class="btn btn-s" style="width:100%;margin:0 0 8px" onclick="loadAudSegment(500)">⬇️ Догрузить до 500</button>`
        : `<div class="lst-more-note">Больше 500 человек за раз экран не отдаёт. ${_AUDSEG.bot ? 'Это уже срез одного бота — берите номера рассылкой по сегменту.' : 'Сузьте сегмент по боту (раздел «Аудитория бота») или берите номера рассылкой по сегменту.'}</div>`;
    }
    txt('audsegBody', note +
      `<div class="lst">` + _AUDSEG_ROWS.map(r=>{
        const who = r.name ? esc(r.name)+(r.username?' · @'+esc(r.username):'')
                  : (r.username ? '@'+esc(r.username) : 'Пользователь '+esc(r.user_id));
        return `<div class="li tap" onclick="copyToClipboard('${Number(r.user_id)}','📋 Номер скопирован')" role="button" tabindex="0">
          <div class="row-body"><div class="row-name">${who}</div>
            <div class="li-sub wrap">${num(r.msgs||0)} ${plural(r.msgs||0,'сообщение','сообщения','сообщений')}${
              r.last_seen?' · был(а) '+esc(ago(r.last_seen)):' · активности не было'}</div></div>
          <span class="chev">›</span></div>`;
      }).join('') + `</div>`
      + `<button class="btn btn-s" style="width:100%;margin:8px 0" onclick="audSegCopyIds()">📋 Скопировать номера (${num(_AUDSEG_ROWS.length)}${
          _AUDSEG_TOTAL > _AUDSEG_ROWS.length ? ' из ' + num(_AUDSEG_TOTAL) : ''})</button>`);
  } catch(e) { txt('audsegBody', errHtml(errRu(e),'loadAudSegment('+cap+')')); }
}

function audSegCopyIds() {
  if (!_AUDSEG_ROWS.length) return;
  const partial = _AUDSEG_TOTAL > _AUDSEG_ROWS.length
    ? ' из ' + _AUDSEG_TOTAL + ' — остальные не загружены' : '';
  copyToClipboard(_AUDSEG_ROWS.map(r=>String(r.user_id)).join('\n'),
    '📋 Скопировано номеров: ' + _AUDSEG_ROWS.length + partial);
}

// Тот же экран, но срезом ОДНОГО бота: аудитория бота показывала «Спящие ·
// 1 240» и на этом заканчивалась, хотя ручка умела считать по боту с самого
// начала. Экран сегмента сам советовал «сузьте сегмент по боту» — двери к
// этому не было.
function openAudSegmentForBot(key, name, botId, botName) {
  if (!key) return;
  _audSegOpen(String(key), String(name || ''), Number(botId) || 0,
              String(botName || ''));
}

function _audSegOpen(key, name, botId, botName) {
  push('s-audseg');
  txt('audseg-title', name + (botId && botName ? ' · ' + botName : ''));
  _AUDSEG = {key: key, name: name, bot: botId || 0, botName: botName || ''};
  loadAudSegment(100);
}
