'use strict';
let agentBridgeConfig = null;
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
  agentBridgeConfig = null;
  txt('agentBridgeBody','<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    const data = await api('/api/miniapp/agent-bridge/config');
    agentBridgeConfig = data;
    txt('agentBridgeBody', `<div class="card"><h3>Подключение по MCP</h3>
      <p>ИИ-клиент с поддержкой Streamable HTTP MCP получает только счётчики ресурсов, технические статусы аккаунтов, статусы операций и сводку CRM вашего владельца.</p>
      <p>Переписка, телефоны, сессии, прокси и токены не передаются. Отправка сообщений и запуск операций через этот интерфейс недоступны.</p>
      <p>1. В «Интеграциях» создайте личный API-ключ с областью «чтение».</p>
      <p>2. В настройках вашего MCP-клиента укажите адрес и заголовок Authorization: Bearer. Ключ храните в секретах клиента или переменной INFRAGRAM_API_KEY.</p>
      <p>3. Скачайте шаблон и замените переменную средствами вашего клиента. Синтаксис настроек и подстановка переменных зависят от клиента; шаблон не содержит ключа.</p>
      ${data.endpoint ? `<label>Адрес MCP<input style="width:100%" readonly value="${esc(data.endpoint)}"></label><button class="btn btn-p" onclick="agentBridgeDownload()">Скачать шаблон MCP JSON</button>` : '<p>Внешний адрес ещё не настроен. Администратору нужно проверить внешний HTTPS-адрес сервера в настройках PUBLIC_BASE_URL, MINI_APP_URL или RAILWAY_PUBLIC_DOMAIN.</p>'}
      <button class="btn btn-s" onclick="openIntegrations()">К API-ключам</button></div>
      <div class="card"><h3>Совместимость</h3><p>Нужен клиент, который умеет Streamable HTTP MCP и личный Bearer-ключ. Поддерживаемые версии: ${esc((data.supported_protocol_versions || [data.protocol_version]).join(', '))}. В новой версии клиент передаёт метаданные каждого запроса; старый способ инициализации также сохранён. Настройка OAuth и автоматическая авторизация не предоставляются.</p>
      <p>Это общий интерфейс Infragram для ИИ-агентов. Готовый официальный плагин Dictator и подключение к его закрытому API не заявлены. Поддержку MCP проверяйте в документации выбранного приложения.</p>
      <h3>Обычный чат Telegram</h3><p>Для голосового ввода откройте существующий чат с ботом Infragram и используйте диктовку клавиатуры: произнесите запрос, проверьте полученный текст и отправьте его. Повторный вход в Telegram не нужен. Это обычное сообщение боту; доступные ответы определяются его командами.</p></div>`);
  } catch (error) {
    txt('agentBridgeBody', errHtml(errRu(error,'Не удалось загрузить настройки ИИ-агентов'),'openAgentBridge()'));
  }
}
function agentBridgeDownload() {
  if (!agentBridgeConfig || !agentBridgeConfig.endpoint) return;
  const blob = new Blob([JSON.stringify(agentBridgeConfig.mcp_config, null, 2)+'\n'], {type:'application/json'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a'); link.href = url; link.download = 'infragram-mcp.json';
  document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
}
