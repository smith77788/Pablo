// Проверка совместимости и скачивание отдельного проекта. Живого бота не меняет.
'use strict';

let botServerlessState = {botId:null, preview:null, generation:0, downloading:false};

function botServerlessScreen() {
  let screen = document.getElementById('s-bot-serverless');
  if (!screen) {
    screen = document.createElement('div');
    screen.id = 's-bot-serverless';
    screen.className = 'screen';
    screen.innerHTML = '<div class="hdr"><button type="button" class="back" onclick="back()" aria-label="Назад">←</button>' +
      '<div class="hdr-title">Telegram Serverless</div></div><div class="sub-sb" id="bot-serverless-body" aria-live="polite"></div>';
    document.body.appendChild(screen);
  }
  return document.getElementById('bot-serverless-body');
}

async function openBotServerless(botId) {
  const id = Number(botId);
  if (!Number.isSafeInteger(id) || id <= 0) { toast('Выберите бота в списке'); return; }
  const body = botServerlessScreen();
  const generation = botServerlessState.generation + 1;
  botServerlessState = {botId:id, preview:null, generation, downloading:false};
  body.innerHTML = UI.skeleton(3);
  if (!document.getElementById('s-bot-serverless').classList.contains('show')) push('s-bot-serverless');
  try {
    const preview = await api('/api/miniapp/bot/'+id+'/serverless');
    if (botServerlessState.generation !== generation) return;
    botServerlessState.preview = preview;
    botServerlessRender();
  } catch(error) {
    if (botServerlessState.generation !== generation) return;
    body.innerHTML = UI.alert({severity:'high',title:'Не удалось проверить бота',detail:errRu(error),
      buttonHtml:UI.button('Повторить проверку','openBotServerless',id)});
  }
}

function botServerlessRender() {
  const state = botServerlessState, data = state.preview;
  if (!data) return;
  const bot = data.bot || {}, counts = data.supported || {};
  const label = bot.username ? '@'+bot.username : (bot.first_name || 'Бот #'+state.botId);
  botServerlessScreen().innerHTML = UI.block(label,
    '<p>'+UI.esc(data.scope)+'</p>' +
    UI.stats([{label:'Активных автоответов',value:counts.rules}, {label:'Правил /start',value:counts.start},
      {label:'Меню со ссылками',value:counts.menus}])) +
    UI.alert({severity:'medium',title:'Скачивание не переключает бота',
      detail:'Архив содержит тексты и ссылки ваших автоответов. Токены и сессии в него не входят. Сначала проверяйте проект на отдельном тестовом боте.'}) +
    (data.can_export ? UI.ok('Активные настройки совместимы с ограниченным экспортом') :
      UI.block('Экспорт заблокирован', (data.blockers || []).map(item =>
        UI.alert({severity:'high',title:'Нужна отдельная реализация',detail:item.detail})).join(''))) +
    UI.block('Границы проекта', '<ul>'+(data.limitations || []).map(item=>'<li>'+UI.esc(item)+'</li>').join('')+'</ul>') +
    UI.block('Скачать и проверить',
      '<p>В ZIP есть исходный код, проверяемая конфигурация и инструкция на русском. Развёртывание выполняется отдельно через официальный CLI.</p>' +
      '<p><a href="https://core.telegram.org/bots/serverless/" target="_blank" rel="noopener noreferrer" style="display:inline-flex;align-items:center;min-height:28px">Документация Telegram ↗</a></p>' +
      (data.can_export ? '<button type="button" class="ui-btn" id="bot-serverless-download" onclick="downloadBotServerless()"'+
        (state.downloading?' disabled':'')+'>'+(state.downloading?'Подготовка архива…':'Скачать проект ZIP')+'</button>' : '') +
      UI.button('Обновить проверку','openBotServerless',state.botId)) +
    '<div id="bot-serverless-result" role="status"></div>';
}

async function downloadBotServerless() {
  const state = botServerlessState;
  if (state.downloading || !state.preview?.can_export) return;
  state.downloading = true;
  botServerlessRender();
  const path = '/api/miniapp/bot/'+state.botId+'/serverless/export';
  try {
    const request = () => fetchT(path, {method:'POST',credentials:'same-origin',
      headers:{'Authorization':'Bearer '+TK,'Content-Type':'application/json'},
      body:JSON.stringify({revision:state.preview.revision})},30000);
    let response = await request();
    if (response.status === 401) { await _reAuth(); response = await request(); }
    if (!response.ok) {
      let data = null;
      try { data = await response.json(); } catch(_) {}
      throw new Error(_errText(response,data,'Не удалось собрать архив. Повторите проверку.'));
    }
    if (!(response.headers.get('Content-Type') || '').startsWith('application/zip')) {
      throw new Error('Сервер не вернул ZIP. Повторите проверку.');
    }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'infragram-serverless-'+state.botId+'.zip';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
    if (botServerlessState !== state) return;
    document.getElementById('bot-serverless-result').innerHTML = UI.ok('Архив передан браузеру для сохранения. Инструкция — в README.md.');
  } catch(error) {
    if (botServerlessState !== state) return;
    document.getElementById('bot-serverless-result').innerHTML = UI.alert({severity:'high',
      title:'Архив не скачан',detail:errRu(error),buttonHtml:UI.button('Повторить проверку','openBotServerless',state.botId)});
  } finally {
    state.downloading = false;
    if (botServerlessState === state) {
      const button = document.getElementById('bot-serverless-download');
      if (button) { button.disabled = false; button.textContent = 'Скачать проект ZIP'; }
    }
  }
}
