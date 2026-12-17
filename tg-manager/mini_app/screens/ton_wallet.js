// TON Connect подключает внешний кошелёк; публичный портфель не подтверждает личность.
'use strict';
// Держатель состояния мал; ядро экрана попадает в ленивый JS приложения.
function tonWalletStore() { return tonWalletStore.state ||= {}; }
function tonWalletCore() { return tonWalletStore().api ||= createTonWalletCore(); }
function openTonWallet() { return tonWalletCore().open(); }
function tonWalletConnect() { return tonWalletCore().connect(); }
function tonWalletDisconnect() { return tonWalletCore().disconnect(); }
function tonWalletClear() { return tonWalletCore().clear(); }
function tonWalletWatch() { return tonWalletCore().watch(); }
function tonWalletMore() { return tonWalletCore().more(); }
function tonWalletRefresh() { return tonWalletCore().refresh(); }
function tonWalletStaking() { return tonWalletCore().staking(); }

function createTonWalletCore() {
  let sdkPromise, connector, connecting = false, revision = 0;
  let current = null, items = [], offset = 0, more = false, loading = false;
  const storageKey = 'infragram_ton_watch';
  const byId = id => document.getElementById(id);
  const esc = value => String(value == null ? '' : value).replace(/[&<>"']/g,
    c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function note(message) { byId('tonStatus').textContent = message; }
  function ensureScreen() {
    if (byId('s-tonwallet')) return;
    const el = document.createElement('div');
    el.id = 's-tonwallet'; el.className = 'screen';
    el.innerHTML = `<div class="hdr"><button class="back" onclick="back()" aria-label="Назад">←</button><div class="hdr-title">Кошелёк TON</div></div>
      <div class="sub-sb">
      <div class="card" style="overflow-wrap:anywhere">
        <p>Подключите свой кошелёк через TON Connect. Ключи и средства остаются в вашем кошельке.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn btn-p" id="tonConnect" onclick="tonWalletConnect()">Подключить кошелёк</button>
        <button class="btn btn-s" id="tonDisconnect" onclick="tonWalletDisconnect()" hidden>Отключить</button></div>
        <p id="tonConnection" class="hint">Кошелёк не подключён</p>
        <form onsubmit="event.preventDefault();tonWalletWatch()">
          <label for="tonAddress">Публичный адрес для наблюдения</label>
          <input id="tonAddress" class="inp" maxlength="80" autocomplete="off" spellcheck="false" placeholder="EQ… или 0:…" style="width:100%;box-sizing:border-box">
          <label for="tonNetwork">Сеть</label><select id="tonNetwork" style="width:100%;min-height:44px"><option value="mainnet">Основная сеть</option><option value="testnet">Тестовая сеть</option></select>
          <button class="btn btn-s" type="submit">Показать портфель</button>
        </form>
        <p class="hint">Наблюдение за адресом не доказывает владение. Подключение без TON Proof не служит входом в Infragram.</p>
        <button class="btn btn-s" onclick="tonWalletClear()">Очистить наблюдение</button>
      </div>
      <div id="tonStatus" role="status" class="hint" style="padding:12px 16px" aria-live="polite"></div>
      <div id="tonPortfolio" style="overflow-wrap:anywhere"></div>
      <div class="card"><h3>Стейкинг</h3><p>Tonstakers — внешний сервис для основной сети. Условия, комиссии и риски проверяйте в сервисе. Любое действие подтверждайте в своём кошельке.</p>
        <button class="btn btn-s" id="tonStaking" onclick="tonWalletStaking()">Открыть Tonstakers ↗</button>
        <p class="hint">Telegram-подарки остаются в разделе подарков; здесь отображаются только NFT указанного адреса в сети TON.</p></div></div>`;
    (byId('s-gifts')?.parentElement || document.body).appendChild(el);
    // Общая библиотека и все её сетевые соединения запускаются только по нажатию.
    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
      if (saved && typeof saved.address === 'string' && ['mainnet','testnet'].includes(saved.network)) {
        byId('tonAddress').value = saved.address.slice(0,80); byId('tonNetwork').value = saved.network;
      }
    } catch (_) { /* Недоступное хранилище не блокирует просмотр. */ }
  }
  function open() { ensureScreen(); push('s-tonwallet'); }
  function loadSdk() {
    if (window.TON_CONNECT_UI?.TonConnectUI) return Promise.resolve();
    if (sdkPromise) return sdkPromise;
    sdkPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      const timer = setTimeout(() => { script.remove(); reject(new Error('sdk')); }, 20000);
      script.src = '/miniapp/vendor/tonconnect-ui-6.2.0.min.js';
      script.onload = () => { clearTimeout(timer); window.TON_CONNECT_UI?.TonConnectUI ? resolve() : reject(new Error('sdk')); };
      script.onerror = () => { clearTimeout(timer); script.remove(); reject(new Error('sdk')); };
      document.head.appendChild(script);
    }).catch(error => { sdkPromise = null; throw error; });
    return sdkPromise;
  }
  function statusChanged(wallet) {
    if (!wallet?.account) {
      byId('tonConnection').textContent = 'Кошелёк не подключён';
      byId('tonDisconnect').hidden = true;
      return;
    }
    const account = wallet.account;
    if (!['-239','-3'].includes(String(account.chain))) {
      note('Сеть подключённого кошелька не поддерживается'); return;
    }
    byId('tonConnection').textContent = 'Подключён: ' + account.address + ' · без подтверждения личности';
    byId('tonDisconnect').hidden = false;
    byId('tonAddress').value = account.address;
    byId('tonNetwork').value = String(account.chain) === '-3' ? 'testnet' : 'mainnet';
    watch();
  }
  async function connect() {
    if (connecting) return;
    connecting = true; byId('tonConnect').disabled = true; note('Открываем выбор кошелька…');
    try {
      await loadSdk();
      if (!connector) {
        const provider = new window.TON_CONNECT_UI.TonConnect({
          manifestUrl: location.origin + '/tonconnect-manifest.json',
          walletsListSource: location.origin + '/miniapp/vendor/ton-wallets/wallets-v2.json',
          analytics: {mode:'off'}
        });
        connector = new window.TON_CONNECT_UI.TonConnectUI({connector:provider, language:'ru'});
        connector.onStatusChange(statusChanged, () => note('Не удалось подключить кошелёк. Повторите попытку'));
      }
      if (connector.wallet) statusChanged(connector.wallet);
      else await connector.openModal();
      note('Подключение подтверждается в вашем кошельке');
    } catch (_) { note('Не удалось открыть TON Connect. Проверьте соединение и повторите попытку'); }
    finally { connecting = false; byId('tonConnect').disabled = false; }
  };
  async function disconnect() {
    try { if (connector) await connector.disconnect(); statusChanged(null); clear(); }
    catch (_) { note('Не удалось отключить кошелёк. Повторите попытку'); }
  };
  function clear() {
    revision++; current = null; items = []; offset = 0; more = false; loading = false;
    byId('tonAddress').value = ''; byId('tonPortfolio').innerHTML = ''; note('Наблюдение очищено');
    try { sessionStorage.removeItem(storageKey); } catch (_) {}
  };
  function formatTon(nano) {
    const n = BigInt(nano), whole = n / 1000000000n;
    const fraction = String(n % 1000000000n).padStart(9,'0').replace(/0+$/,'');
    return whole.toString() + (fraction ? ',' + fraction : '');
  }
  function watch() {
    current = {address:byId('tonAddress').value.trim(), network:byId('tonNetwork').value};
    items = []; offset = 0; more = false; return loadPortfolio(false);
  };
  async function loadPortfolio(next) {
    if (!current || (next && (loading || !more))) return;
    const version = ++revision, selected = {...current}, pageOffset = next ? offset : 0;
    loading = true; note('Загружаем публичные данные TONAPI…');
    if (!next) byId('tonPortfolio').innerHTML = '';
    try {
      const data = await api('/api/miniapp/ton-wallet/portfolio?' + new URLSearchParams({...selected,limit:'20',offset:String(pageOffset)}));
      if (version !== revision) return;
      items = next ? items.concat(data.items) : data.items;
      offset = data.offset + data.limit; more = data.has_more;
      const balance = formatTon(data.balance_nano);
      byId('tonPortfolio').innerHTML = `<div class="card"><h3>${esc(balance)} TON</h3><p>${esc(selected.network === 'testnet' ? 'Тестовая' : 'Основная')} сеть · публичный портфель</p>
        <p>${esc(data.address)}</p><p class="hint">Источник: TONAPI · ${esc(new Date(data.updated_at).toLocaleString('ru-RU'))}</p>
        <button class="btn btn-s" onclick="tonWalletRefresh()">Обновить</button><h3>NFT · показано ${items.length}</h3>
        ${items.length ? items.map(item => `<div class="card"><strong>${esc(item.name)}</strong><p>${esc(item.collection)}</p><p class="hint">${esc(item.address)}</p></div>`).join('') : '<p>На этой странице NFT не найдены</p>'}
        ${more ? '<button class="btn btn-s" onclick="uxMoreGuard(this,()=>(tonWalletMore()))">Показать ещё NFT</button>' : ''}</div>`;
      try { sessionStorage.setItem(storageKey,JSON.stringify(selected)); } catch (_) {}
      note('Портфель обновлён. Владение адресом не подтверждено');
    } catch (_) {
      if (version !== revision) return;
      note('Не удалось получить портфель. Проверьте адрес, сеть и соединение');
      if (!next) byId('tonPortfolio').innerHTML = '<button class="btn btn-s" onclick="tonWalletRefresh()">Повторить</button>';
    } finally { if (version === revision) loading = false; }
  }
  async function staking() {
    if (byId('tonNetwork').value !== 'mainnet') { note('Tonstakers предназначен для основной сети. Переключите сеть перед переходом'); return; }
    if (await askConfirm('Открыть официальный сервис Tonstakers? Проверьте условия и риски. Подключение и каждое действие подтверждаются в вашем кошельке.')) {
      try {
        if (typeof tg !== 'undefined' && tg.openLink) {
          tg.openLink('https://app.tonstakers.com/', {try_instant_view:false}); return;
        }
      } catch (_) {}
      window.open('https://app.tonstakers.com/','_blank','noopener,noreferrer');
    }
  };
  return {open, connect, disconnect, clear, watch, more:() => loadPortfolio(true), refresh:() => loadPortfolio(false), staking};
}
