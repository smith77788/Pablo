'use strict';
let agentBridgeConfig = '';
function agentBridgeEnsureScreen() {
  if (document.getElementById('s-agentbridge')) return;
  const screen = document.createElement('div');
  const host = document.getElementById('s-integrations');
  screen.id = 's-agentbridge'; screen.className = 'screen';
  screen.innerHTML = `<div class="hdr"><button type="button" class="back" onclick="back()" aria-label="Назад">←</button><div class="hdr-title">ИИ-агенты</div></div><div class="sub-sb" id="agentBridgeBody"></div>`;
  (host ? host.parentElement : document.body).appendChild(screen);
}
async function openAgentBridge() {
  agentBridgeEnsureScreen(); push('s-agentbridge');
  agentBridgeConfig = '';
  // Номер запроса живёт на самом элементе (data-seq), а не на функции:
  // свойство функции — ссылка-значение, и ленивая нарезка держала бы
  // весь экран в странице первого открытия (services/miniapp_lazy.py).
  const box = document.getElementById('agentBridgeBody');
  const seq = String((Number(box && box.dataset.seq || 0) || 0) + 1);
  if (box) box.dataset.seq = seq;
  const isCurrent = () => { const b = document.getElementById('agentBridgeBody'); return !!b && b.dataset.seq === seq; };
  txt('agentBridgeBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const data = await api('/api/miniapp/agent-bridge/config');
    if (!isCurrent()) return;
    let endpoint = '';
    try {
      const u = new URL(data.endpoint);
      if (u.protocol === 'https:' && u.href === u.origin + '/mcp' &&
          (u.origin === location.origin || u.origin === 'https://infragram.up.railway.app')) endpoint = u.href;
    } catch (_) {}
    if (endpoint) agentBridgeConfig = JSON.stringify({mcpServers:{infragram:{type:'http',url:endpoint,headers:{Authorization:'Bearer ${INFRAGRAM_API_KEY}'}}}}, null, 2) + '\n';
    txt('agentBridgeBody', `<div class="card"><h3>Подключение по MCP</h3>
      <p>Удалённый MCP: только счётчики ресурсов, статусы аккаунтов и операций, сводка CRM. Нет переписок, телефонов, сессий, прокси, токенов, запусков операций и отправок.</p>
      <p>1. Создайте личный API-ключ «Только чтение» в «Интеграциях».</p>
      <p>2. Cursor: HTTP-шаблон .cursor/mcp.json. Claude: коннектор с адресом MCP и Authorization: Bearer, если доступно.</p>
      <p>3. Настройте подстановку INFRAGRAM_API_KEY по версии клиента. В облако — только разрешённые сводки. Шаблон без ключа, секрет не для чата.</p>
      ${endpoint ? `<label>Адрес MCP<input style="width:100%" readonly value="${esc(endpoint)}"></label><button class="btn btn-p" onclick="agentBridgeCopy()">Скопировать шаблон MCP JSON</button> <button class="btn btn-s" onclick="agentBridgeDownload()">Скачать шаблон MCP JSON</button>` : '<p>Внешний адрес ещё не настроен или недопустим. Проверьте PUBLIC_BASE_URL, MINI_APP_URL или RAILWAY_PUBLIC_DOMAIN.</p>'}
      <button class="btn btn-s" onclick="openIntegrations()">К API-ключам</button></div>
      <div class="card"><h3>Совместимость</h3><p>Streamable HTTP, личный Bearer-ключ. Версии: ${esc((data.supported_protocol_versions || [data.protocol_version]).join(', '))}. Метаданные запросов и старая инициализация. Без OAuth и автовхода. Локальный stdio-адаптер — отдельно; публичное руководство ещё не опубликовано.</p>
      <p>Совместимость с Dictator и его закрытым API не заявлена; сверяйте документацию клиента.</p>
      <h3>Обычный чат Telegram</h3><p>Диктовка клавиатуры в чате с ботом: произнесите, проверьте текст и отправьте. Повторный вход не нужен; ответы — по командам бота.</p></div>`);
  } catch (error) {
    if (isCurrent()) txt('agentBridgeBody', errHtml(errRu(error,'Не удалось загрузить настройки ИИ-агентов'),'openAgentBridge()'));
  }
}
function agentBridgeCopy() {
  if (agentBridgeConfig) copyToClipboard(agentBridgeConfig, 'Шаблон скопирован');
}
function agentBridgeDownload() {
  if (!agentBridgeConfig) return;
  const blob = new Blob([agentBridgeConfig], {type:'application/json'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a'); link.href = url; link.download = 'infragram-mcp.json';
  document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
}
