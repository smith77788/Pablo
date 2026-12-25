// Preserve the screen and editor entry points; no unverified inference or draft transfer.
function mimvoxStore() { return mimvoxStore.state || (mimvoxStore.state = {}); }
function mimvoxCore() { return mimvoxStore().api || (mimvoxStore().api = createMimvoxCore()); }
function openMimvox() { return mimvoxCore().open(); }
function mimvoxFromEditor(id) {
  if (document.getElementById(id)) return openMimvox();
}
function createMimvoxCore() {
  function mvOpen() {
    if (!document.getElementById('s-mimvox')) {
      const el = document.createElement('div');
      el.id = 's-mimvox'; el.className = 'screen';
      el.innerHTML = '<div class="hdr"><button class="back" onclick="back()" aria-label="Назад">←</button>' +
        '<div class="hdr-title">Озвучка Mimvox</div></div>' +
        '<div class="sb" style="padding:12px 16px;overflow-wrap:anywhere;min-width:0">' +
        '<div class="ui-block"><p id="mimvoxConnection" role="status">Озвучка Mimvox недоступна: локальная обработка не подтверждена. Внешняя передача запрещена.</p>' +
        '<p class="hint">Если экран открыт из редактора, черновик остаётся там.</p>' +
        '<button type="button" class="btn btn-s" style="min-height:44px" onclick="back()">Вернуться назад</button></div></div>';
      document.body.appendChild(el);
    }
    push('s-mimvox');
  }
  return {open:mvOpen};
}
