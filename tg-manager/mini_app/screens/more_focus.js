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

// Контейнер сценариев и кнопка «Все разделы» ставятся сюда, а не в
// index.html: монолит только худеет (tests/test_miniapp_layer_budget.py).
function _mountMoreFocus(more) {
  if (document.getElementById('moreFocus')) return;
  const after = document.getElementById('moreNoResult');
  if (!after) return;
  after.insertAdjacentHTML('afterend',
    '<div id="moreFocus" class="ui-scn-list"></div>'
    + '<div id="moreAllToggle" class="ui-scn-all" role="button" tabindex="0" onclick="toggleAllSections()">'
    + '<span id="moreAllLbl">Все разделы</span><span id="moreAllCnt" class="ui-scn-cnt"></span></div>');
}

function applyFocusState() {
  const more = document.getElementById('s-more');
  if (!more) return;
  _mountMoreFocus(more);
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

// Перенесены из index.html вместе с крючками сценариев (монолит только худеет).
function buildMoreCategories() {
  buildMoreFocus();
  const more = document.getElementById('s-more');
  const bar = document.getElementById('moreCatBar');
  if (!more || !bar || bar.dataset.built) return;
  const secs = Array.from(more.querySelectorAll('.sec'));
  let html = '<span class="chip on" onclick="moreCategory(\'all\',this)">📂 Все</span>';
  const labOn = labEnabled();
  secs.forEach((s,i)=>{
    s.dataset.catIdx = String(i);
    // Выключенная Лаборатория не получает и чипа: иначе чип вёл бы в пустоту.
    if (s.dataset.section === 'lab' && !labOn) return;
    html += `<span class="chip" data-section="${esc(s.dataset.section||'')}" onclick="moreCategory('${i}',this)">${esc(s.textContent)}</span>`;
  });
  bar.innerHTML = html;
  bar.dataset.built = '1';
  modernizeIcons(more);
}
// Открыть раздел по ключу карты (services/task_sections.py): из плиток главной,
// из бокового меню и из диплинка бота #section:<key>.
function openSection(key) {
  goTab('more');
  buildMoreCategories();
  const more = document.getElementById('s-more');
  const sec = more && more.querySelector('.sec[data-section="' + key + '"]');
  if (!sec) { toast('⚠️ Нет такого раздела'); return false; }
  if (key === 'lab' && !labEnabled()) setLab(true);
  // Раздел открыт по ключу (плитка главной, меню, диплинк) — каталог должен
  // быть виден, иначе переход привёл бы к пяти сценариям вместо раздела.
  if (!allSectionsShown()) setAllSections(true);
  const chip = document.querySelector('#moreCatBar .chip[data-section="' + key + '"]');
  moreCategory(sec.dataset.catIdx, chip);
  return true;
}
