// ── «Разделы»: пять главных сценариев, каталог свёрнут ────────────────────
// Аудит 14.12.2026, пункт 5: 213 экранов без ядра. Экран «Разделы»
// открывается пятью сценариями роста и заработка на своих ботах и каналах, а
// не шестьюдесятью с лишним плитками. Каталог не удалён: он за кнопкой «Все
// разделы» (#s-more.focus в index.html), его видят поиск, боковое меню и
// переход openSection(<ключ>). Раскрытие помнит браузер зрителя, как и
// Лабораторию: это удобство одного человека, а не данные продукта.

function allSectionsShown() {
  try { return localStorage.getItem('ig_all_sections') === '1'; } catch (_) { return false; }
}

function applyFocusState() {
  const more = document.getElementById('s-more');
  if (!more) return;
  const on = allSectionsShown();
  more.classList.toggle('focus', !on);
  const lbl = document.getElementById('moreAllLbl');
  if (lbl) lbl.textContent = on ? 'Свернуть разделы' : 'Все разделы';
  const cnt = document.getElementById('moreAllCnt');
  if (cnt) {
    const labOn = labEnabled();
    const n = Array.from(more.querySelectorAll('.mgmt-grid[data-section] .mgmt-tile'))
      .filter(t => labOn || t.closest('.mgmt-grid').dataset.section !== 'lab').length;
    cnt.textContent = on ? '' : String(n);
  }
}

function buildMoreFocus() {
  applyFocusState();
  const box = document.getElementById('moreFocus');
  if (!box || box.dataset.built) return;
  // [значок, заголовок, пояснение, обработчик без аргументов или goTab:<вкладка>]
  const MORE_FOCUS = [
    ['🚀', 'Запустить бота или канал', 'Создать, оформить и подключить', 'openFactory'],
    ['👥', 'Собрать аудиторию', 'Парсер чатов и каналов, база контактов', 'openParser'],
    ['📨', 'Написать подписчикам', 'Рассылки ботов и публикации в каналы', 'goTab:broadcasts'],
    ['💰', 'Продавать', 'ИИ-менеджер продаж, заказы и оплаты', 'openSalesManager'],
    ['📊', 'Смотреть результат', 'Деньги, лиды и охват за неделю', 'openUnifiedDashboard'],
  ];
  box.innerHTML = '<div class="ui-sec-title">Главное</div>' + MORE_FOCUS.map(([ico, t, d, fn]) => {
    const call = fn.startsWith('goTab:') ? `goTab('${fn.slice(6)}')` : fn + '()';
    return `<div class="ui-scn" role="button" tabindex="0" onclick="${call}"><span class="ui-scn-ico">${ico}</span>`
      + `<span class="ui-scn-body"><b>${esc(t)}</b><span>${esc(d)}</span></span>`
      + '<span class="ui-scn-go" aria-hidden="true">›</span></div>';
  }).join('');
  box.dataset.built = '1';
  try { modernizeIcons(box); } catch (_) {}
}

function setAllSections(on) {
  try { localStorage.setItem('ig_all_sections', on ? '1' : '0'); } catch (_) {}
  applyFocusState();
}

function toggleAllSections() {
  setAllSections(!allSectionsShown());
}
