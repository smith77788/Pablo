// Keep ticket/ZIP state in this run, not in markup, app cache or local storage.
const FILE = 'infragram_my_data.zip';
let running = false;

export async function downloadOwnerArchive(path) {
  if (running) return;
  const screen = document.getElementById('s-settings');
  const button = screen?.querySelector('[onclick="exportMyData()"]');
  if (!button) return;
  const token = TK, oldLabel = button.textContent;
  let closed = false, onLeave;
  const observer = new MutationObserver(changes => {
    if (screen.classList.contains('show') && changes.length === 1) return;
    closed = true;
    onLeave?.();
  });
  const current = () => !closed && token === TK && screen.classList.contains('show');
  observer.observe(screen, {attributes:true,attributeOldValue:true,attributeFilter:['class']});
  running = true;
  button.setAttribute('aria-disabled', 'true');
  button.textContent = 'Готовим выгрузку…';
  try {
    if (tg?.initData) {
      if (!tg.isVersionAtLeast?.('8.0') || !tg.downloadFile) {
        if (current()) toast('Обновите Telegram или получите архив командой /my_data в боте.');
        return;
      }
      const issued = performance.now();
      const url = location.origin + _withTicket(path, await urlTicket(path));
      if (!current()) return;
      button.textContent = 'Скачать ZIP в Telegram';
      button.removeAttribute('aria-disabled');
      // Restore a real user gesture after the async ticket request. Telegram's
      // own confirmation is the only dialog, and the URL never enters the DOM.
      await new Promise((resolve, reject) => {
        const cutOff = setTimeout(() => {
          if (current()) toast('Ссылка устарела. Подготовьте выгрузку снова.');
          disarm();
          resolve(null);
        }, Math.max(0, 75000 - (performance.now() - issued)));
        const disarm = () => {
          clearTimeout(cutOff);
          button.removeEventListener('click', fire, true);
        };
        onLeave = () => { disarm(); resolve(null); };
        const fire = event => {
          event.stopImmediatePropagation();
          disarm();
          if (!current() || performance.now() - issued > 75000) { resolve(null); return; }
          button.textContent = 'Ждём подтверждения Telegram…';
          button.setAttribute('aria-disabled', 'true');
          // A client that never answers must not keep the button busy forever.
          const timeout = setTimeout(() => resolve(null), 90000);
          onLeave = () => { clearTimeout(timeout); resolve(null); };
          try {
            tg.downloadFile({url, file_name:FILE}, accepted => {
              clearTimeout(timeout);
              resolve(accepted);
            });
          } catch (e) {
            clearTimeout(timeout);
            reject(e);
          }
        };
        button.addEventListener('click', fire, true);
      }).then(accepted => {
        if (!current()) return;
        toast(accepted === true ? 'Telegram начал скачивание.'
          : accepted === false ? 'Скачивание не началось.' : 'Telegram не подтвердил скачивание. Можно повторить.');
      });
      return;
    }
    // Browser embeddings without Telegram use the current signed session directly.
    if (!await askConfirm('Скачать личный ZIP-архив на это устройство?') || !current()) return;
    const response = await fetchT(path, {headers:{Authorization:'Bearer ' + token}, cache:'no-store'}, 120000);
    if (!response.ok || !/^application\/zip\b/i.test(response.headers.get('content-type') || '')) {
      throw new Error(response.status === 401 ? 'Сессия истекла, откройте Infragram заново.' : 'Не удалось подготовить архив.');
    }
    const blob = await response.blob();
    if (!current()) return;
    const href = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = href;
    a.download = FILE;
    document.body.append(a);
    try { a.click(); } finally {
      a.remove();
      setTimeout(() => URL.revokeObjectURL(href), 4000);
    }
  } catch (_) {
    if (current()) toast('Не удалось запустить скачивание. Повторите в настройках или используйте /my_data в боте.');
  } finally {
    observer.disconnect();
    running = false;
    button.textContent = oldLabel;
    button.removeAttribute('aria-disabled');
  }
}
