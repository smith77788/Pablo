'use strict';
const _spinnerHtml = '<div class="spin-wrap"><div class="spin"></div></div>';
/* Оболочка приложения: помощники ошибок и API, поиск по функциям, боковое меню, модули из нескольких экранов, главная, обслуживание флота, подсказки «что дальше», черновики форм, список ботов и автоответы.

   Вынесено из главного <script> index.html (разбор монолита). Классический
   скрипт: подключён сразу после главного и делит с ним глобальную область;
   объявления глобальных переменных остаются в index.html. Здесь только функции,
   которые не вызываются при загрузке страницы (их зовут обработчики и экраны),
   поэтому порядок подключения им не важен. */

// ── Error helper ────────────────────────────────────────────────
// Подтверждение удаления обязано называть, ЧТО именно удаляется. В списке из
// сорока строк «Удалить шаблон?» не говорит, попал ли палец в нужную, а
// действие необратимо: человек подтверждал вслепую и узнавал о промахе по
// пропавшей строке.
//
// Имя берём из САМОЙ СТРОКИ, а не прокидываем через onclick: названия приходят
// от пользователя и из Telegram, и апостроф в имени («O'Brien») разорвал бы
// атрибут — кнопка перестала бы работать вовсе.
function rowName(el) {
  if (!el || !el.closest) return '';
  const row = el.closest('.row, .li, label, .card, .lst-item');
  if (!row) {
    // Кнопка не в строке списка, а на экране-карточке (аккаунт, канал): имя
    // объекта там стоит в шапке экрана.
    const scr = el.closest('.screen');
    const hdr = scr && scr.querySelector('.profile-name');
    const ht = hdr ? (hdr.textContent || '').trim().replace(/\s+/g, ' ') : '';
    return ht.length > 48 ? ht.slice(0, 47) + '…' : ht;
  }
  const named = row.querySelector('.row-name, .li-name, .card-title');
  let t = ((named || row).textContent || '').trim().replace(/\s+/g, ' ');
  // Подписи кнопок внутри той же строки («🗑 Удалить», «Отмена») в имя не идут.
  row.querySelectorAll('button, .btn, .icon-btn').forEach(b => {
    const bt = (b.textContent || '').trim();
    if (bt && t.indexOf(bt) >= 0) t = t.split(bt).join(' ').trim().replace(/\s+/g, ' ');
  });
  return t.length > 48 ? t.slice(0, 47) + '…' : t;
}

// what — «Удалить шаблон» без вопросительного знака; note — предупреждение о
// последствиях, если оно есть.
function confirmDelete(what, el, note) {
  const n = rowName(el);
  return askConfirm(what + (n ? ' «' + n + '»' : '') + '?' + (note ? '\n' + note : ''));
}

// An unverifiable resource has no valid retry target.
function invalidResourceNotice(msg) {
  return errorBlockHtml(esc(msg), '<button class="err-retry" data-resource-back onclick="back()">← Назад</button>');
}

// ── API ─────────────────────────────────────────────────────────
// Текст ошибки для путей, которые ходят своим fetch (api() форсит JSON, а
// multipart-загрузке нужен свой Content-Type). Правило то же, что у api():
// сервер кладёт в `error` техническую строку — «Unauthorized», «Failed to
// delete», — и показывать её человеку нельзя: владелец английский не читает, а
// деталь исключения ему всё равно ничего не говорит и может лишнее выдать.
// Берём серверный текст только там, где он написан для человека (4xx), на 401
// говорим про сессию, на 5xx — своей понятной фразой.
function _errText(r, j, fallback) {
  if (r && r.status === 401) return 'Сессия истекла, перезапустите приложение';
  if (r && r.status >= 500) return fallback;
  return (j && (j.message || j.error)) || fallback;
}

// ── Лаборатория: экспериментальные хабы, выключены по умолчанию ───
function toggleLab() {
  const on = !labEnabled();
  setLab(on);
  toast(on ? '🧪 Лаборатория включена — раздел внизу списка' : '🧪 Лаборатория скрыта');
}

// ── Поиск по функциям на экране «Ещё» ───────────────────────────
function filterMore(q) {
  const more = document.getElementById('s-more');
  if (!more) return;
  const query = (q||'').trim().toLowerCase();
  // Поиск находит и плитки выключенной Лаборатории: функция есть — значит
  // по задаче её должно быть можно найти.
  more.classList.toggle('lab-search', !!query);
  // Поиск работает по всем категориям: сбрасываем выбор категории на «Все».
  if (query) {
    document.querySelectorAll('#moreCatBar .chip').forEach((c,i)=>c.classList.toggle('on', i===0));
  }
  let anyVisible = false;
  // Показ/скрытие тайлов по подписи, ОПИСАНИЮ и синонимам намерений. Описания
  // (MODULE_DESCS) и синонимы (MODULE_KEYWORDS) уже существовали, но поиск их
  // не читал — модуль был недостижим по смысловому запросу.
  more.querySelectorAll('.mgmt-tile').forEach(tile => {
    const lbl = (tile.querySelector('.mgmt-tile-lbl')?.textContent || '').trim();
    // + слова, которыми люди уже находили эту плитку (screens/discovery_words.js).
    const learned = typeof discoveryWordsFor === 'function' ? discoveryWordsFor(tile) : '';
    const hay = (lbl + ' ' + (MODULE_DESCS[lbl] || '') + ' '
                 + (MODULE_KEYWORDS[lbl] || '') + ' ' + learned).toLowerCase();
    const match = !query || hay.includes(query);
    tile.style.display = match ? '' : 'none';
    if (match) anyVisible = true;
  });
  // Скрыть пустые секции (заголовок .sec + следующий .mgmt-grid)
  more.querySelectorAll('.mgmt-grid').forEach(grid => {
    const hasVisible = Array.from(grid.querySelectorAll('.mgmt-tile')).some(t => t.style.display !== 'none');
    grid.style.display = hasVisible ? '' : 'none';
    // Заголовок секции — ближайший предыдущий .sec
    let sec = grid.previousElementSibling;
    while (sec && !sec.classList.contains('sec')) sec = sec.previousElementSibling;
    if (sec) sec.style.display = (!query || hasVisible) ? '' : 'none';
    let d = grid.previousElementSibling;
    if (d && d.classList.contains('sec-desc')) d.style.display = (!query || hasVisible) ? '' : 'none';
  });
  const nr = document.getElementById('moreNoResult');
  if (nr) nr.style.display = (query && !anyVisible) ? 'block' : 'none';
  if (query && typeof discoveryEnsureWords === 'function') {
    discoveryEnsureWords();
    discoveryNoteSearch(query, anyVisible);
  }
}

// ── Боковая навигация (drawer) ──────────────────────────────────
function buildDrawer() {
  // quiet на ВСЁ чтение: getElementById('navBody'/'s-more') без него гидратировал
  // отложенные экраны и тянул /api на pin/repaint.
  const _build = () => {
  const body = document.getElementById('navBody');
  if (!body || body.dataset.built) return;
  let html = '';
  // 1) Верхний блок — основные вкладки
  html += '<div class="nav-cat">Навигация</div>';
  [['home','📊','Итоги'],['bots','🤖','Боты'],['accounts','📱','Аккаунты'],
   ['broadcasts','✉️','Сообщения'],['more','🧭','Разделы']].forEach(([tab,ico,lbl])=>{
    html += `<div class="nav-item" data-tab="${tab}" onclick="navGo('${tab}',null)"><span class="ni-ico">${ico}</span>${esc(lbl)}</div>`;
  });
  // 1.5) Своё: закреплённое и недавнее (screens/ux_kit.js). Каталог — 80+
  //      разделов, а человек ходит в пять-шесть; раньше их искали заново
  //      каждый день. В `seen` эти пункты НЕ добавляем: они не заменяют
  //      каталог, а стоят над ним ярлыками.
  if (typeof uxNavBlocks === 'function') html += uxNavBlocks();
  // 2) Полный каталог — динамически из экрана «Ещё» (все секции и плитки), НО
  //    без дублей: верхние вкладки (Дашборд/Боты/Аккаунты/Рассылки/Все функции)
  //    и повторяющиеся ярлыки не выводятся повторно; секция «Быстрые действия»
  //    пропускается целиком (она дублирует навигацию и живёт на главном).
  const more = (typeof __lzQuiet === 'function')
    ? __lzQuiet(() => document.getElementById('s-more'))
    : document.getElementById('s-more');
  // Отложенный каталог (#s-more) не наполняем ради звезды в меню: гидратация
  // тянула chunk'и и /api на pin/repaint (test_home_workbench_dom).
  if (more && !more.hasAttribute('data-lz')) {
    // «Рассылки» — та же вкладка, что «Сообщения» сверху: второй раз не выводим.
    const seen = new Set(['итоги','боты','аккаунты','рассылки','сообщения','разделы']);
    const labOn = labEnabled();
    const _norm = s => (s||'').toLowerCase().replace(/\s+/g,' ').trim();
    more.querySelectorAll('.sec').forEach(sec=>{
      const secName = _norm(sec.textContent);
      if (sec.dataset.section === 'lab' && !labOn) return;  // Лаборатория выключена
      let grid = sec.nextElementSibling;
      while (grid && !grid.classList.contains('mgmt-grid')) grid = grid.nextElementSibling;
      if (!grid) return;
      const tiles = grid.querySelectorAll('.mgmt-tile');
      if (!tiles.length) return;
      let items = '';
      tiles.forEach(tile=>{
        const lbl = ((tile.querySelector('.mgmt-tile-lbl')||{}).textContent||'').trim();
        if (!lbl) return;
        const key = _norm(lbl);
        if (seen.has(key)) return;   // уже есть выше — не дублируем
        seen.add(key);
        const icoEl = tile.querySelector('.mgmt-tile-ico');
        const ico = (icoEl && (icoEl.dataset.emoji || icoEl.textContent||'').trim()) || '•';
        const handler = (tile.getAttribute('onclick')||'').replace(/"/g,'&quot;');
        const desc = MODULE_DESCS[lbl] || '';
        if (desc && !tile.title) tile.title = desc;  // tooltip на плитке каталога
        // Пояснение — цветом --hint, а не прозрачностью поверх основного текста:
        // opacity:.55 опускала контраст ниже читаемого.
        const descHtml = desc ? `<span class="ni-desc">${esc(desc)}</span>` : '';
        // has-desc: у пункта с пояснением значок выравнивается по ПЕРВОЙ строке,
        // иначе он повисал между названием и пояснением.
        // Переход запоминается (блок «Недавние»), а звезда закрепляет пункт
        // наверху каталога — обе памяти живут в screens/ux_kit.js.
        const q = (typeof uxNavQ === 'function') ? uxNavQ : (x => String(x));
        // Переход запоминается дважды: как «недавнее» в каталоге и как «то
        // место», куда предлагает вернуться главный экран.
        const remember = `uxNavRemember('${q(lbl)}','${q(ico)}','${q(handler)}'); uxRememberScreen('${q(lbl)}','${q(handler)}')`;
        const pinned = (typeof uxNavPinned === 'function') && uxNavPinned(lbl);
        const star = `<span class="ni-pin" role="button" tabindex="0" aria-label="${pinned?'Открепить':'Закрепить'}" onclick="event.stopPropagation(); uxNavPin('${q(lbl)}','${q(ico)}','${q(handler)}')">${pinned?'★':'☆'}</span>`;
        items += `<div class="nav-item${desc?' has-desc':''}" onclick="closeDrawer(); ${remember}; ${handler}"><span class="ni-ico">${ico}</span><span class="ni-body"><span>${esc(lbl)}</span>${descHtml}</span>${star}</div>`;
      });
      if (items) html += `<div class="nav-cat">${esc((sec.textContent||'').trim())}</div>` + items;  // категорию — только если есть непустые пункты
    });
  }
  body.innerHTML = html;
  body.dataset.built = '1';
  };
  if (typeof __lzQuiet === 'function') __lzQuiet(_build); else _build();
}

// Каталог — 82 раздела в 11 категориях, больше шести экранов прокрутки на
// телефоне. Найти в нём «Прогрев» или «Нотариус» можно было только глазами.
// Фильтр ищет и по названию, и по пояснению («бан» находит «Дэшборд
// здоровья» по строке «риски бана»), поэтому раздел находится по задаче, а не
// по точному имени. Регистр и «ё» не мешают.
// Запрос и текст пункта приводятся к одному виду ОДНОЙ функцией: разъедься
// они, поиск молча перестал бы находить по регистру или по «ё».
function navNorm(s) { return (s || '').toLowerCase().replace(/ё/g, 'е').trim(); }

function navFilter(v) {
  const body = document.getElementById('navBody');
  if (!body) return;
  const q = navNorm(v);
  const items = [...body.querySelectorAll('.nav-item')];
  let shown = 0;
  items.forEach(el => {
    const hay = navNorm(el.textContent);
    const hit = !q || hay.indexOf(q) >= 0;
    el.style.display = hit ? '' : 'none';
    if (hit) shown++;
  });
  // Заголовок категории без единого видимого пункта — пустая строка на экране.
  body.querySelectorAll('.nav-cat').forEach(cat => {
    let n = cat.nextElementSibling, any = false;
    while (n && !n.classList.contains('nav-cat')) {
      if (n.classList.contains('nav-item') && n.style.display !== 'none') { any = true; break; }
      n = n.nextElementSibling;
    }
    cat.style.display = any ? '' : 'none';
  });
  // Строка «ничего не найдено» лежит в разметке и только показывается: так
  // её видно при чтении HTML, и она не зависит от порядка выполнения.
  const none = document.getElementById('navFindEmpty');
  if (none) none.style.display = shown ? 'none' : '';
  const clear = document.getElementById('navClear');
  const count = document.getElementById('navMatchCount');
  if (clear) clear.hidden = !v;
  if (count) {
    count.hidden = !q;
    count.textContent = q ? 'Найдено: ' + shown : '';
  }
}

function clearNavSearch() {
  const field = document.getElementById('navFind');
  if (!field) return;
  field.value = '';
  navFilter('');
  field.focus({preventScroll:true});
}

function openDrawer(trigger) {
  const drawer = document.getElementById('navDrawer');
  if (!drawer || drawer.classList.contains('on') || document.body.classList.contains('wide')) return;
  buildDrawer(); markDrawerActive();
  const f = document.getElementById('navFind');
  if (f) { f.value = ''; navFilter(''); }
  navDrawerTrigger = trigger || document.activeElement;
  if (navDrawerTrigger?.getAttribute('aria-controls') === 'navDrawer') {
    navDrawerTrigger.setAttribute('aria-expanded', 'true');
  }
  document.getElementById('navOverlay')?.classList.add('on');
  drawer.classList.add('on');
  drawer.removeAttribute('inert');
  // Flush visibility before moving focus from the trigger; an async
  // fallback covers WebViews that apply inert on the next frame.
  const close = document.getElementById('navClose');
  if (close && close.getClientRects().length) close.focus({preventScroll:true});
  if (!drawer.contains(document.activeElement)) {
    setTimeout(() => {
      if (drawer.classList.contains('on') && !drawer.contains(document.activeElement)) {
        close?.focus({preventScroll:true});
      }
    }, 35);
  }
  try { tg.HapticFeedback?.impactOccurred('light'); } catch(_) {}
}

function navGo(tab, fn) {
  closeDrawer();
  try {
    if (tab) { goTab(tab); }
    else if (fn && typeof window[fn] === 'function') { window[fn](); }
  } catch(e) { try { toast('⚠️ Не удалось открыть раздел'); } catch(_) {} }
}

// Полоса действий над выделением (`.sel-bar`) прибита к низу окна и лежит
// ПОВЕРХ списка — места в потоке она не занимает. Пока ей это место не
// выделяли, последние строки списка оставались под ней навсегда: прокрутка
// уже в упоре, достать их нечем. Нашёл обход экранов, когда научился нажимать
// «Все» и мерить закрытое в упоре: на вкладке «Аккаунты» закрыто 4 элемента,
// на вкладке «Боты» — 6.
//
// Высоту берём у самой полосы, а не числом: она зависит от того, сколько
// кнопок действий и в сколько рядов они легли, и на 320 это не то же, что на
// 390. Отступ в 12 пикселей — зазор между полосой и последней строкой.
function syncSelBarGap(wrapId) {
  const wrap = document.getElementById(wrapId);
  if (!wrap) return;
  const scr = wrap.closest('.screen');
  if (!scr) return;
  const bar = wrap.querySelector('.sel-bar');
  const open = !!bar && wrap.style.display !== 'none';
  // Ящик ищем ПО ФАКТУ, а не по классу `.sb`. Первая правка ставила запас
  // именно ему — и на вкладках помогла, а на экране каналов нет: там
  // прокручивается не он, запас уходил туда, где его никто не крутит, и обход
  // нашёл восемь закрытых элементов ровно там, где «уже исправлено».
  // Переполнение само по себе ещё не прокрутка: на экране массовой публикации
  // `div.field` переполнен на семь пикселей при `overflow:visible`. Нужен тот
  // ящик, который МОЖНО прокрутить.
  const scrolls = (el) => {
    const oy = getComputedStyle(el).overflowY;
    return oy === 'auto' || oy === 'scroll' || oy === 'overlay';
  };
  const scrolled = [scr, ...scr.querySelectorAll('*')]
    .find(el => el.scrollHeight - el.clientHeight > 4 && scrolls(el));
  // Ящик-держатель: `.sb`, а на вложенных экранах его нет — там прокручивается
  // сам `.screen` (`overflow-y:auto`), а `.sub-sb` внутри него с
  // `overflow:visible`. Давать запас `.sub-sb` бесполезно: прокручивают не
  // его. Проверено замером 25.12.2026, после того как такая правка СНЯЛА
  // запас на пуле прокси (было 134, стало 0).
  const holder = scr.querySelector('.sb') || scr;
  // Запас нужен ОБОИМ, когда это разные элементы, и вот почему. На вкладке
  // «Боты» прокручивается сам список, а «Загрузить ещё» лежит СЛЕДОМ за ним,
  // внутри общего `.sb`: запас, выданный только прокручиваемому ящику,
  // оказывался ВНУТРИ списка, а кнопка под полосой — обход экранов находил её
  // там даже после того, как запас «уже выдали» (14.12.2026,
  // «button.btn под button.mini-btn «Загрузить ещё · показано 25»»).
  // Лишний отступ у непрокручиваемого контейнера ничего не портит: он просто
  // кончается ниже последней строки.
  const boxes = [scrolled, holder].filter((el, i, a) => el && a.indexOf(el) === i);
  // Базовый отступ ящика запоминаем ОДИН раз, пока запаса ещё нет. Раньше
  // на каждом расчёте запас снимался (`paddingBottom = ''`), чтобы прочитать
  // базу заново, — и это само по себе ломало прокрутку: без запаса ящик
  // становится короче, браузер прижимает scrollTop к новому пределу, а когда
  // запас возвращается, прокрутка остаётся прижатой. Наблюдатель за размером
  // полосы срабатывает и после того, как список докручен до упора, поэтому
  // содержимое съезжало обратно под полосу — обход в режиме сбоя видел под
  // ней пустое состояние пула прокси и кнопку «➕ Добавить» даже с запасом в
  // 190 точек (26.12.2026).
  for (const b of boxes) {
    if (b._selGapBase === undefined) {
      b.style.paddingBottom = '';
      b._selGapBase = getComputedStyle(b).paddingBottom || '0px';
    }
  }
  if (!open) {
    for (const b of boxes) b.style.paddingBottom = '';
    return;
  }
  // Запас — это НЕ высота полосы. Полоса прибита на `bottom:60px`, то есть
  // между ней и низом ящика есть ещё зазор, и его тоже надо отыграть: иначе
  // при докрученной до упора прокрутке последняя строка встаёт ровно под
  // полосу. Так и было на пуле прокси: запас 136 (высота + 12) при
  // необходимых 238 — обход в режиме сбоя нашёл под полосой пустое состояние
  // и его кнопку «➕ Добавить» (25.12.2026).
  //
  // Считаем перекрытие: сколько видимой высоты ящика съедает полоса. Числом
  // не задать — высота полосы зависит от числа кнопок и ширины экрана, а
  // нижний зазор у вкладки и у вложенного экрана разный (таббар).
  // Полоса МЕНЯЕТ высоту, пока ей пользуются: «Выбрано: 0» и «Выбрано: 25» —
  // разная длина строки, кнопки действий переносятся во второй ряд, и на
  // узком экране полоса растёт на полсотни пикселей. Запас считался ОДИН раз,
  // при открытии полосы, и после «Все» снова не хватал: обход в режиме сбоя
  // видел кнопку «➕ Добавить» под подросшей полосой даже с запасом 190.
  // Следим за размером самой полосы — один наблюдатель на полосу, заводится
  // при первом же расчёте.
  if (typeof ResizeObserver === 'function' && !wrap._selBarWatch) {
    wrap._selBarWatch = new ResizeObserver(() => {
      // Перерасчёт идёт тем же путём: ветка «полоса закрыта» снимет запас.
      syncSelBarGap(wrapId);
    });
    wrap._selBarWatch.observe(bar);
  }
  const barTop = bar.getBoundingClientRect().top;
  const twelve = 12;
  for (const b of boxes) {
    const rect = b.getBoundingClientRect();
    const bottom = Math.min(rect.bottom, window.innerHeight);
    const h = Math.max(0, Math.round(bottom - barTop)) + twelve;
    const want = `calc(${b._selGapBase} + ${h}px)`;
    // Пишем, только если значение ДРУГОЕ: запись той же строки всё равно
    // пересчитывает раскладку, наблюдатель срабатывает снова, и расчёт
    // гоняет сам себя, сбивая прокрутку на каждом круге.
    if (b.style.paddingBottom !== want) b.style.paddingBottom = want;
  }
}

// ── Модули из нескольких экранов ────────────────────────────────
function modTab(mod, key) {
  const m = SCREEN_MODULES[mod];
  const t = m && m.tabs.find(x => x.key === key);
  if (!t) return;
  const visit=++_moduleTabVisit, top = STACK[STACK.length - 1];
  if (mod==='factory' && top==='s-botfactory' && t.sid==='s-chanfactory') {
    const origin=document.getElementById(top), rev=STACK_REV, tab=CUR, auth=_editorAuth();
    const current=()=>visit===_moduleTabVisit && STACK.at(-1)===top && STACK_REV===rev &&
      CUR===tab && auth===_editorAuth() && origin?.classList.contains('show');
    // Only replace the previous tab once the destination code is loaded.
    return openChannelFactory(key==='groups', {current, beforeOpen:()=>{
      STACK.pop();origin.classList.remove('show');
    }});
  }
  if (top !== t.sid && m.tabs.some(x => x.sid === top)) {
    STACK.pop();
    document.getElementById(top)?.classList.remove('show');
  }
  // Вкладка может называть свою открывашку именем: функции модулей экранов
  // на старте ещё нет, и реестр в index.html не вправе на неё ссылаться.
  if (typeof t.open === 'string') {
    const fn = window[t.open];
    if (typeof fn !== 'function') { toast('Экран ещё не загрузился — повторите'); return; }
    fn();
  } else {
    t.open();
  }
  _markModTab(mod, key);
}

function openSearchHub(tab) { modTab('search', tab || 'bots'); }

function openFactory(tab) {
  if (tab && tab !== 'geo') return modTab('factory', tab);
  return openFactoryStudio(tab === 'geo' ? {mode:'geo'} : undefined);
}

async function openFactoryStudio(initial) {
  const trigger = document.activeElement, screen = STACK.at(-1), tab = CUR;
  const current = () => screen === STACK.at(-1) && tab === CUR;
  if (document.querySelector('[data-factory-studio]')) return;
  try {
    const {presentFactoryStudio} = await import(new URL('factory_studio.js', document.baseURI));
    if (!current() || document.querySelector('[data-factory-studio]')) return;
    presentFactoryStudio({initial, trigger, close: id => closeModal(id),
      ordinary: {
        channel:gate=>openChannelFactory(false,gate), group:gate=>openChannelFactory(true,gate),
        bot:async () => { await openBotFactory(); if (STACK.at(-1) === 's-botfactory') bfSetMode('new'); }
      },
      geo: {
        channel:() => openGpCreateModal('channel'), group:() => openGpCreateModal('group'),
        bot:() => openGpCreateModal('bot')
      }
    });
  } catch(e) {
    if (current()) modTab('factory', 'bots');
    toast(errRu(e, 'Не удалось открыть фабрику'));
  }
}

function openScenarios(tab) { modTab('scenarios', tab || 'all'); }

function openHealthHub(tab) { modTab('health', tab || 'accounts'); }

function openContentHub(tab) { modTab('content', tab || 'once'); }

function openMemoryHub(tab) { modTab('memory', tab || 'notes'); }

function openInfraHub(tab) { modTab('infra', tab || 'pools'); }

function openGeoHub(tab) { modTab('geo', tab || 'cities'); }

function openGrowthModule(tab) { modTab('growth', tab || 'plan'); }

function openIntegrationsHub(tab) { modTab('integrations', tab || 'connect'); }

function openProfilesHub(tab) { modTab('profiles', tab || 'set'); }

function openCrmHub(tab) { modTab('crm', tab || 'clients'); }

function openAudienceHub(tab) { modTab('audience', tab || 'segments'); }

function openShieldHub(tab) { modTab('shield', tab || 'accounts'); }

function openBotNet(tab) {
  modTab('botnet', tab || 'bots');
  // Через `window`, а не голой ссылкой: иначе блок кластеров осядет в
  // странице первого открытия (tests/test_miniapp_lazy.py).
  try { window['clLoad'] && window['clLoad'](); } catch(_) {}
}

// ── Обслуживание флота «всё разом» ──────────────────────────────
// Единый проход по ботам+аккаунтам+каналам параллельно (ручка fleet/sweep).
// «Мёртвое» = бот с отозванным токеном + аккаунт с терминальным статусом;
// «не ответившие» не удаляются. Каналам живой проверки пока нет — счёт и
// отметки блокировок Telegram, которые ставит сторож ограничений.
function _fleetSweepHtml(d, cleaned) {
  const b = d.bots||{}, a = d.accounts||{}, c = d.channels||{};
  const del = (x) => (cleaned && x.deleted!=null) ? ` · 🗑 удалено ${x.deleted}` : '';
  return [
    `🤖 Боты: всего ${b.total||0} · 🔴 мёртвых ${b.dead||0} · ⚪ не ответили ${b.unknown||0}${del(b)}${b.changed_since_check ? ` · изменились за время проверки: ${b.changed_since_check}` : ''}`,
    `📱 Аккаунты: 🔴 мёртвых ${a.dead||0}${del(a)}`,
    // Заблокированные Telegram каналы проход УЖЕ знает (их метит сторож
    // ограничений), и молчать о них рядом со словом «скоро» было неправдой:
    // такой канал не участвует ни в автопостинге, ни в рассылках. Очистка их
    // не трогает — отметка снимается сама, если Telegram снимет блокировку.
    // null — это «не знаю» (нет колонки), а не «ноль».
    `📡 Каналы: ${c.total||0}${c.blocked ? ` · ⛔️ заблокировано Telegram ${c.blocked} — не в работе, очистка их не трогает` : (c.blocked === 0 ? ' · ⛔️ заблокированных нет' : '')} · живой проверки доступности пока нет`,
  ].map(r=>`<div>${r}</div>`).join('');
}

function _showFleetResult(d, cleaned) {
  const box = document.getElementById('fleetSweepResult');
  if (box) { box.style.display=''; box.innerHTML = _fleetSweepHtml(d, cleaned); }
}

async function fleetCheckAll() {
  const btn=document.getElementById('fleetCheckBtn');
  if(btn){btn.disabled=true;btn.textContent='Проверяю…';}
  try {
    const d = await api('/api/miniapp/fleet/sweep', {method:'POST', body:JSON.stringify({delete:false})});
    _showFleetResult(d, false);
    toast(`🩺 Мёртвых во флоте: ${d.dead_total||0}`);
  } catch(e){ toast('⚠️ '+errRu(e,'Не удалось проверить')); }
  finally { if(btn){btn.disabled=false;btn.textContent='🩺 Проверить всё';} }
}

async function fleetCleanupAll() {
  let d;
  try { d = await api('/api/miniapp/fleet/sweep', {method:'POST', body:JSON.stringify({delete:true, preview:true})}); }
  catch(e){ toast('⚠️ '+errRu(e,'Ошибка')); return; }
  _showFleetResult(d, false);
  const n = d.dead_total||0;
  if (!n) { toast('✅ Мёртвого во флоте не найдено 👍'); return; }
  const b=d.bots||{}, a=d.accounts||{};
  if (!await askConfirm(`Удалить мёртвое по всему флоту?\n\n🤖 Ботов (токен отозван): ${b.dead||0}\n📱 Аккаунтов (бан / деактивация / удалён): ${a.dead||0}\n\nУ ботов сохранятся подписчики и история. Потерянные аккаунты удаляются из Infragram без возможности восстановления.`)) return;
  const btn=document.getElementById('fleetCleanBtn');
  if(btn){btn.disabled=true;btn.textContent='Чищу…';}
  try {
    const r = await api('/api/miniapp/fleet/sweep', {method:'POST', body:JSON.stringify({delete:true, preview:false})});
    _showFleetResult(r, true);
    toast(`🧹 Удалено мёртвого: ${r.deleted_total||0}`);
    if (typeof loadHome==='function') loadHome();
  } catch(e){ toast('⚠️ '+errRu(e,'Ошибка очистки')); }
  finally { if(btn){btn.disabled=false;btn.textContent='🧹 Очистить мёртвое';} }
}

// Это первый экран нового владельца: кнопка, которая молча ничего не делает,
// читается как «приложение сломано». Раньше и неизвестный шаг, и отсутствующая
// функция давали ровно тишину.
function onboardStep(kind, param) {
  const fname = _ONBOARD_ACT[kind];
  const f = fname && window[fname];
  if (typeof f !== 'function') {
    toast('⚠️ Шаг «' + String(kind || '—').substring(0, 24) + '» не открывается — сообщите нам');
    return false;
  }
  (param !== undefined && param !== null && param !== '') ? f(param) : f();
  return true;
}

async function onboardFirstAction() {
  const fname = await askChoice('С чего начать?', _onboardFirstList());
  if (!fname) return;
  const f = window[fname];
  if (typeof f !== 'function') { toast('⚠️ Раздел не открывается — сообщите нам'); return; }
  f();
}

async function onboardSetGoal(goal) {
  try { tg.HapticFeedback && tg.HapticFeedback.selectionChanged(); } catch(_) {}
  try {
    await api('/api/miniapp/onboarding/goal', {method:'POST', body:JSON.stringify({goal: goal})});
  } catch(e) { toast('⚠️ ' + errRu(e)); return; }
  loadOnboarding();
}

function onboardChangeGoal() {
  const el = document.getElementById('onboardCard');
  if (el && el._last) el.innerHTML = _onboardGoalCard(el._last);
}

function onboardDismiss() {
  const el = document.getElementById('onboardCard');
  try { if (el && el._dismissKey) localStorage.setItem(el._dismissKey, '1'); } catch(_) {}
  if (el) { el.style.display='none'; el.innerHTML=''; }
}

// 📈 Пульс-отчёт (дайджест) — цельная картина проекта с трендами и действиями.
function _digTrend(t) {
  if (!t || t.dir==='flat') return '';
  const arrow = t.dir==='up' ? '↑' : '↓';
  const col = t.good===true ? 'var(--green)' : (t.good===false ? 'var(--red)' : 'var(--hint)');
  const sign = t.delta>0 ? '+' : '';
  return ` <span style="color:${col};font-size:var(--fs-xs);font-weight:700">${arrow}${sign}${t.delta}</span>`;
}

function _digStat(st) {
  const g = DIG_GO[st.id];
  const val = `<span style="font-size:var(--fs-base);font-weight:600">${st.value}${esc(st.suffix||'')}${_digTrend(st.trend)}</span>`;
  if (!g) {
    return `<div style="display:flex;justify-content:space-between;align-items:baseline;padding:5px 0;border-bottom:1px solid var(--sep)">
      <span style="font-size:var(--fs-md);color:var(--hint)">${esc(st.label)}</span>${val}</div>`;
  }
  return `<div class="tap" role="button" tabindex="0" onclick="${g.fn}"
      style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:7px 0;border-bottom:1px solid var(--sep);cursor:pointer;min-height:38px">
    <span style="font-size:var(--fs-md);min-width:0">${esc(st.label)}
      <span style="display:block;font-size:var(--fs-xs);color:var(--hint)">${esc(g.sub)}</span></span>
    <span style="display:flex;align-items:center;gap:4px;white-space:nowrap">${val}<span class="chev">›</span></span></div>`;
}

function pulseActionLabel(a) {
  return ({vault:'Открыть Хранилище', governor:'Открыть инвайт', operation:'Открыть операцию',
    segment_hot:'Написать оффер', intents:'Сигналы намерения', purge_dead:'Проверить проблемные аккаунты',
    campaign:'Планировщик', invite:'Запустить инвайт', geo:'Гео-сеть', growth:'Мотор роста', bots:'Сеть ботов', community:'Комьюнити', chatwarmup:'Разогрев чата', seo:'Оптимизировать SEO', retention:'Удержание приглашённых', health:'Открыть здоровье', vlayer:'Дожать горячих'})[a&&a.kind] || 'Открыть';
}

async function openDigest() {
  push('s-digest');
  const el = document.getElementById('digestBody');
  el.innerHTML = _spinnerHtml;
  loadDigestWeek();
  try {
    const d = await api('/api/miniapp/organism/digest');
    let h = `<div style="background:var(--bg2);border-radius:14px;padding:14px 16px;margin-bottom:12px">
      <div style="font-size:var(--fs-lg);font-weight:700;line-height:1.4">${esc(d.headline||'')}</div>`;
    if (d.narrative) h += `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:8px;line-height:1.5">${esc(d.narrative)}</div>`;
    if (!d.has_prev) h += `<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:8px;opacity:.7">Тренды появятся со следующего отчёта.</div>`;
    h += '</div>';
    (d.sections||[]).forEach(sec=>{
      const stats = (sec.stats||[]).map(_digStat).join('');
      // Последний сбой приходит структурой: тип операции переводим здесь —
      // раньше в отчёт уходило сырое «mass_invite».
      const f = sec.fail;
      const fail = f ? `<div class="tap" role="button" tabindex="0" onclick="opsGo('failed')"
          style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px;line-height:1.4;cursor:pointer">
          Последний сбой: ${esc(opRu(f.op_type))} — ${esc(f.reason||'без причины')} <span class="chev">›</span></div>` : '';
      h += `<div style="background:var(--bg);border:1px solid var(--sep);border-radius:12px;padding:10px 14px;margin-bottom:10px">
        <div style="font-size:var(--fs-md);font-weight:700;margin-bottom:4px">${esc(sec.title)}</div>
        ${stats}
        ${sec.note?`<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px;line-height:1.4">${esc(sec.note)}</div>`:''}
        ${fail}
      </div>`;
    });
    const recs = d.recommendations||[];
    if (recs.length) {
      h += `<div class="sec" style="margin-top:6px">Рекомендации</div>`;
      h += '<div style="display:flex;flex-direction:column;gap:8px">';
      h += recs.map(s=>{
        const sv = ORG_SEV[s.severity]||ORG_SEV.info;
        return `<div style="border-left:3px solid ${sv.c};background:var(--bg2);border-radius:0 10px 10px 0;padding:9px 12px">
          <div style="font-size:var(--fs-md);font-weight:600">${sv.e} ${esc(s.title)}</div>
          <div style="font-size:var(--fs-sm);color:var(--hint);margin-top:2px;line-height:1.4">${esc(s.why)}</div>
          <button class="btn btn-s" style="margin-top:8px;font-size:var(--fs-sm);padding:6px 12px" onclick="runPulseActionById('${escJs(_pulseKeep(s))}')">▶ ${esc(pulseActionLabel(s.action))}</button>
        </div>`;
      }).join('');
      h += '</div>';
    } else {
      // Без рекомендаций экран заканчивался цифрами и тупиком. Пусть ведёт
      // дальше: в пульс организма и в очередь операций.
      h += `<div class="sec" style="margin-top:6px">Что дальше</div>
        <div style="display:flex;gap:8px;padding:0 0 8px">
          <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:9px 6px" onclick="openFleetDoctor()">🩺 Диагностика флота</button>
          <button class="btn btn-s" style="flex:1;font-size:var(--fs-sm);padding:9px 6px" onclick="openOps()">📋 Очередь операций</button>
        </div>`;
    }
    // Место под заглушённые подсказки создаёт сам экран: index.html — худеющая
    // оболочка, и новый контейнер ей не нужен.
    el.innerHTML = h + '<div id="digestSilenced"></div>';
    loadSilencedHints();
  } catch(e) { el.innerHTML = errHtml(errRu(e),'openDigest()'); }
}

async function loadDigestWeek(days) {
  if (days) DW_DAYS = days;
  const el = document.getElementById('digestWeek');
  if (!el) return;
  let d;
  try {
    d = await api('/api/miniapp/organism/week?days=' + DW_DAYS);
  } catch (e) {
    el.innerHTML = errHtml(errRu(e, 'Отчёт за период не собрался'), 'loadDigestWeek()');
    return;
  }
  const per = DW_DAYS === 1 ? 'за день' : 'за ' + DW_DAYS + ' ' + plural(DW_DAYS, 'день', 'дня', 'дней');
  let h = '<div style="display:flex;gap:8px;margin:10px 0 8px">'
    + [[1, 'День'], [7, 'Неделя'], [30, 'Месяц']].map(([n, lbl]) =>
        '<button class="btn ' + (DW_DAYS === n ? 'btn-p' : 'btn-s')
        + '" style="flex:1;font-size:var(--fs-sm);padding:8px 6px" onclick="loadDigestWeek(' + n + ')">'
        + lbl + '</button>').join('')
    + '</div>';
  const sales = listOf(d, 'sales');
  h += '<div class="sec" style="margin-top:2px">Продажи ' + esc(per) + '</div>';
  if (!sales.length) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 0 8px">Заказов за период не было.</div>';
  } else {
    h += '<div class="lst">' + sales.map(r =>
      '<div class="row"><div class="row-body">'
      + '<div class="row-name">' + esc(r.revenue_text || '') + '</div>'
      + '<div class="row-val">' + num(r.paid) + ' из ' + num(r.orders) + ' '
      + plural(r.orders, 'заказа', 'заказов', 'заказов') + ' оплачено'
      + (r.revenue_prev ? ' · прошлый период ' + esc(r.revenue_prev_text || '') : '')
      + '</div></div></div>').join('') + '</div>';
  }
  const scen = listOf(d, 'scenarios');
  h += '<div class="sec" style="margin-top:8px">Сценарии ' + esc(per) + '</div>';
  if (!scen.length) {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 0 8px">За период в сценарии никто не заходил.</div>';
  } else {
    h += '<div class="lst">' + scen.map(r =>
      '<div class="row"><div class="row-body">'
      + '<div class="row-name">' + esc(r.name || ('Сценарий ' + r.id)) + '</div>'
      + '<div class="row-val">зашло ' + num(r.started) + ' · до цели ' + num(r.goals)
      + ' · завершено ' + num(r.completed)
      + (r.failed ? ' · <span style="color:var(--red)">сломалось ' + num(r.failed) + '</span>' : '')
      + '</div></div></div>').join('') + '</div>';
  }
  const on = d.daily_enabled === true;
  h += '<div class="card" style="padding:11px 13px;margin:10px 0 0">'
    + '<div style="font-weight:600;font-size:var(--fs-md)">📅 Утренняя сводка за день</div>'
    + '<div style="font-size:var(--fs-sm);color:var(--hint);margin:4px 0 8px">'
    + (on ? 'Приходит каждое утро в Telegram.'
          : 'Сейчас приходит только недельный отчёт по понедельникам.') + '</div>'
    + '<button class="btn ' + (on ? 'btn-o' : 'btn-p')
    + '" style="width:100%;font-size:var(--fs-md)" onclick="toggleDigestDaily(' + (on ? 'false' : 'true') + ')">'
    + (on ? 'Не присылать каждый день' : 'Присылать каждый день') + '</button></div>';
  el.innerHTML = h;
}

async function toggleDigestDaily(on) {
  try {
    await api('/api/miniapp/organism/daily', {method: 'POST', body: JSON.stringify({on: !!on})});
    toast(on ? 'Утренняя сводка включена' : 'Утренняя сводка выключена');
  } catch (e) {
    toast(errRu(e, 'Не удалось переключить сводку'));
    return;
  }
  loadDigestWeek();
}

// Быстрый запуск разогрева по ссылке на чат — из карточки чата, каталога ниши
// и любого другого места, где чат уже открыт. Своей формы не просит: настройки
// (темп, часы, лимиты) правятся на экране разогрева, куда мы и уводим.
async function startChatWarmup(ref, btn) {
  const chat = String(ref || '').trim().replace(/^@/, '');
  // Вступить в чат флот может только по публичной ссылке или инвайту: по
  // внутреннему id чужой аккаунт чат даже не найдёт. Поэтому без @ника —
  // не молчаливый отказ и не тупик, а экран разогрева с объяснением.
  if (!chat) {
    toast('⚠️ У этого чата нет публичной ссылки — вставьте инвайт-ссылку вручную');
    openChatWarmup();
    return;
  }
  const shown = '@' + chat;
  if (!await askConfirm(`Запустить разогрев чата ${shown} флотом?\n\n`
      + 'Аккаунты вступят в чат и будут вести в нём осмысленный диалог: между собой и с участниками. '
      + 'Темп, часы работы и лимиты можно поправить на экране «Разогрев чата».')) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/miniapp/chatwarmup/session', {method:'POST', body:JSON.stringify({
      chat_ref: '@' + chat,
      mode:'mixed', intensity:'normal'})}) || {};
    tg.HapticFeedback?.notificationOccurred('success');
    // Как и на экране разогрева: потолок флота на чат не срабатывает молча.
    const od = (r.omitted_detail||[]).map(x => `${x.reason} — ${x.count}`).join('; ');
    toast('🔥 Разогрев запущен' + (r.accounts ? ` · аккаунтов: ${num(r.accounts)}` : '')
      + (r.omitted > 0 ? ` · не вошли ${num(r.omitted)}${od ? `: ${od}` : ''}` : ''));
    openChatWarmup();
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось запустить разогрев'));
  } finally { if (btn) btn.disabled = false; }
}

// ── Настройки разогрева (schema_v300) ───────────────────────────
function _cwReadSettings(p){
  const v = id => (document.getElementById(p+id)||{}).value;
  const from=v('From'), to=v('To');
  const out = {lang:v('Lang'), reply_len:v('Len'), react_pct:Number(v('React')||0),
    daily_limit:Number(v('Daily')||0), per_account_daily:Number(v('PerAcc')||0),
    max_messages:Number(v('Max')||0),
    active_from: from===''?null:Number(from), active_to: to===''?null:Number(to)};
  const days=v('Days'); if (days!==undefined && days!=='keep') out.stop_after_days=Number(days||0);
  return out;
}

async function cwOpenEdit(){
  if(!CW_DETAIL_ID) return;
  let s;
  try { s = (await api(`/api/miniapp/chatwarmup/session/${CW_DETAIL_ID}`)).session || {}; }
  catch(e){ toast('⚠️ '+errRu(e,'Не удалось открыть настройки')); return; }
  CW_EDIT = s;
  const old=document.getElementById('mo-cw-edit'); if(old) old.remove();
  const bg=document.createElement('div'); bg.className='mbg show'; bg.id='mo-cw-edit';
  const modeSel='<select id="cwEMode" class="inp" style="width:100%">'
    + _cwOpts([['mixed','🔀 Смешанный'],['engage','🗣 Вовлечение'],['seed','🌱 Оживление']], s.mode||'mixed') + '</select>';
  const intSel='<select id="cwEInt" class="inp" style="width:100%">'
    + _cwOpts([['calm','🐢 Спокойно'],['normal','⚖️ Обычно'],['active','⚡ Активно']], s.intensity||'normal') + '</select>';
  bg.innerHTML='<div class="modal"><div class="modal-x" role="button" tabindex="0" aria-label="Закрыть" onclick="document.getElementById(\'mo-cw-edit\').remove()">✕</div>'
    + '<div class="modal-title">⚙️ Настройки разогрева</div>'
    + `<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:8px">${esc(s.chat_ref||'')}</div>`
    + `<div class="field" style="margin-bottom:8px"><label>Режим</label>${modeSel}</div>`
    + `<div class="field" style="margin-bottom:8px"><label>Темы через запятую</label><input id="cwETopics" class="inp" type="text" maxlength="500" value="${esc(s.topics||'')}" placeholder="пусто — любые"></div>`
    + `<div class="field" style="margin-bottom:8px"><label>Интенсивность</label>${intSel}</div>`
    + _cwSettingsHtml('cwE', s)
    + '<div class="field-err" id="cwEErr"></div>'
    + '<button class="btn btn-p" id="cwESave" style="width:100%" onclick="cwSaveEdit()">💾 Сохранить</button></div>';
  bg.onclick=e=>{ if(e.target===bg) bg.remove(); };
  document.body.appendChild(bg);
}

async function cwSaveEdit(){
  const body=Object.assign(_cwReadSettings('cwE'), {
    mode:document.getElementById('cwEMode').value,
    intensity:document.getElementById('cwEInt').value,
    topics:document.getElementById('cwETopics').value.trim()});
  const btn=document.getElementById('cwESave'), err=document.getElementById('cwEErr');
  if(btn){btn.disabled=true;btn.textContent='Сохраняю…';}
  try{
    await api(`/api/miniapp/chatwarmup/session/${CW_DETAIL_ID}/settings`,{method:'POST',body:JSON.stringify(body)});
    const m=document.getElementById('mo-cw-edit'); if(m) m.remove();
    toast('✅ Настройки разогрева сохранены');
    cwDetailLoad();
  }catch(e){ if(err) err.textContent=errRu(e,'Не сохранилось'); }
  finally{ if(btn){btn.disabled=false;btn.textContent='💾 Сохранить';} }
}

function _cwChipStyle(el,on){el.style.background=on?'var(--accent-soft-2)':'rgba(var(--fg-rgb),.06)';el.style.borderColor=on?'var(--accent)':'transparent';}

function cwToggleAcc(id){
  if(CW_ACCS.has(id)) CW_ACCS.delete(id); else CW_ACCS.add(id);
  const el=document.querySelector(`#cwAccs .cw-chip[data-id="${id}"]`); if(el)_cwChipStyle(el,CW_ACCS.has(id));
}

function cwAccClearQ(){
  const el = document.getElementById('cwAccQ'); if (el) el.value = '';
  CW_ACC_Q = ''; cwLoadAccounts();
}

function cwToggleAllAccs(){
  // «Все» = все ЗАГРУЖЕННЫЕ: отметить то, чего на экране нет, нельзя.
  const all=CW_ACCS.size<CW_ACC_ALL.length;
  CW_ACCS=new Set(all?CW_ACC_ALL.map(a=>a.id):[]);
  document.querySelectorAll('#cwAccs .cw-chip').forEach(el=>_cwChipStyle(el,all));
}

// Несколько чатов за раз: через пробел, запятую или с новой строки. Каждый
// чат — своя сессия через ту же ручку, что и одиночный запуск.
function _cwChats(raw){
  return [...new Set(String(raw||'').split(/[\s,;]+/).map(x=>x.trim()).filter(Boolean))].slice(0,20);
}

async function cwStart(){
  const chats=_cwChats(document.getElementById('cwChat').value);
  if(!chats.length){toast('❗ Укажите чат');return;}
  const topics=document.getElementById('cwTopics').value.trim();
  const extra=(document.getElementById('cwNewSettings')||{}).innerHTML ? _cwReadSettings('cwN') : {};
  saveFormPrefs('chatwarmup', {mode:CW_MODE, intensity:CW_INT, topics:topics, settings:extra});
  if (chats.length>1 && !await askConfirm(`Запустить разогрев в ${chats.length} чатах с одними настройками?`)) return;
  let ok=0, accs=0; const fails=[], omitted=[];
  for (const chat of chats) {
    try{
      const r=await api('/api/miniapp/chatwarmup/session',{method:'POST',
        body:JSON.stringify(Object.assign({chat_ref:chat,account_ids:[...CW_ACCS],mode:CW_MODE,topics:topics,intensity:CW_INT}, extra))});
      ok++; accs+=r.accounts||0;
      // Потолок флота на чат (30) раньше срабатывал молча, а потом называл
      // только число. Теперь видно и причину: «не поместился в потолок» и
      // «нет строки сессии» — это разные новости и разные действия.
      const od=(r.omitted_detail||[]).map(d=>`${d.reason} — ${d.count}`).join('; ');
      if (r.omitted>0) omitted.push(`не вошли ${r.omitted}${od?`: ${od}`:''}`);
    }catch(e){ fails.push(`${chat}: ${errRu(e,'Ошибка')}`); }
  }
  if (chats.length===1) {
    if (ok) toast(`💬 Разогрев запущен: ${accs} акк.` + (omitted.length?` · ${omitted[0]}`:''));
    else toast('⚠️ '+fails[0].split(': ').slice(1).join(': '));
  } else {
    toast(`💬 Запущено в ${ok} из ${chats.length} чатов` + (fails.length?` · ошибка: ${fails[0]}`:'').substring(0,200));
  }
  if (ok) document.getElementById('cwChat').value = fails.map(f=>f.split(': ')[0]).join(' ');
  cwLoad();
}

function cwOpenDetail(id){ CW_DETAIL_ID=id; push('s-cwdetail'); cwDetailLoad(); }

async function cwDetailLoad(more){
  const el=document.getElementById('cwDetailBody'); if(!el||!CW_DETAIL_ID) return;
  if(!more){ CW_LOG=[]; CW_LOG_TOTAL=0; el.innerHTML=_spinnerHtml; }
  try{
    const _off = more ? CW_LOG.length : 0;
    const r=await api(`/api/miniapp/chatwarmup/session/${CW_DETAIL_ID}?limit=60&offset=${_off}`);
    CW_LOG = _off ? CW_LOG.concat(listOf(r,'log')) : listOf(r,'log');
    CW_LOG_TOTAL = totalOf(r, CW_LOG);
    const s=r.session||{}, accs=r.by_account||[], lg=CW_LOG;
    const badge=s.status==='active'?'🟢 активен':(s.status==='paused'?'⏸ пауза':'⏹ остановлен');
    const modeLbl=({mixed:'смешанный',engage:'вовлечение',seed:'оживление'})[s.mode]||s.mode||'';
    let html_hint='';
    // Что мешает прямо сейчас: самая свежая запись не про отправку.
    const stall=lg.find(x=>x.status!=='ok');
    if(r.hint){
      html_hint=`<div style="font-size:var(--fs-sm);line-height:1.5;padding:10px 12px;margin-bottom:10px;border-radius:var(--radius);background:rgba(var(--fg-rgb),.06);border-left:3px solid var(--orange)">⚠️ ${esc(r.hint)}</div>`;
    }
    let html=`<div class="sec">${esc(s.chat_ref||'')}</div>
      <div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.6;margin-bottom:10px">
        ${badge} · ${esc(modeLbl)} · аккаунтов ${s.accounts||0}<br>
        Отправлено сообщений: <b>${s.messages_sent||0}</b>${s.last_run_at?` · последний ход ${ago(s.last_run_at)}`:''}<br>
        ${esc(_cwSettingsLine(s))}
      </div>` + html_hint;
    if(stall && (!lg.length || lg[0].id===stall.id)){
      html+=`<div style="font-size:var(--fs-sm);line-height:1.5;padding:10px 12px;margin-bottom:10px;border-radius:var(--radius);background:rgba(var(--fg-rgb),.06)">
        <b>Сейчас мешает:</b> ${esc(stall.reason||'причина не указана')}
        ${stall.repeats>1?` <span style="color:var(--hint)">(подряд ${stall.repeats})</span>`:''}</div>`;
    }
    // Почему молчит прямо сейчас — по живым данным, а не по журналу.
    const dg=r.diagnose||{};
    const notReady=(dg.accounts||[]).filter(a=>!a.ok);
    if((dg.global||[]).length||notReady.length){
      html+='<div class="sec">Почему молчит сейчас</div>';
      html+='<div style="font-size:var(--fs-sm);line-height:1.6;padding:10px 12px;margin-bottom:10px;border-radius:var(--radius);background:rgba(var(--fg-rgb),.06)">';
      (dg.global||[]).forEach(g=>{ html+=`⚠️ ${esc(g)}<br>`; });
      if(dg.accounts?.length&&Number.isInteger(dg.ready)) html+=`Аккаунты без явных помех: <b>${dg.ready}</b> из ${dg.accounts.length}`;
      if(notReady.length) html+='<br>'+notReady.slice(0,12).map(a=>`• ${esc(a.label)} — ${esc(a.reason)}`).join('<br>');
      html+='</div>';
    }
    html+='<div class="sec">Кто что написал</div>';
    html+= accs.length
      ? '<div class="lst">'+accs.map(a=>`<div class="li"><div class="li-body"><div class="li-name">${esc(a.label||('#'+a.account_id))}</div>
          <div class="li-sub">написал ${a.sent} · пропусков ${a.missed}${a.last_at?` · ${ago(a.last_at)}`:''}</div></div></div>`).join('')+'</div>'
      : '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:10px">Ходов ещё не было.</div>';
    html+='<div class="sec">Журнал ходов</div>';
    html+= lg.length
      ? '<div class="lst">'+lg.map(x=>{
          const ic=x.status==='ok'?'✅':(x.status==='error'?'⚠️':'⏭');
          const head=`${ic} ${esc(x.label||'флот')} · ${esc(CW_KIND_LBL[x.kind]||x.kind||'')}`;
          const body=x.status==='ok'
            ? esc(x.text||'')+(x.reply_to?`<br><span style="color:var(--hint)">в ответ — ${esc(x.reply_to)}</span>`:'')
            : esc(x.reason||'')+(x.repeats>1?` <span style="color:var(--hint)">(подряд ${x.repeats})</span>`:'');
          return `<div class="li"><div class="li-body"><div class="li-name" style="font-size:var(--fs-sm)">${head}</div>
            <div class="li-sub" style="white-space:normal">${body}</div>
            <div class="li-sub" style="color:var(--hint)">${x.at?ago(x.at):''}</div></div></div>`;
        }).join('')+'</div>'+moreBtn(lg.length, CW_LOG_TOTAL, 'cwDetailLoad(1)')
      : '<div style="font-size:var(--fs-sm);color:var(--hint)">Пока пусто. Записи появятся после первого хода флота.</div>';
    el.innerHTML=html;
  }catch(e){el.innerHTML=errHtml(errRu(e),'cwDetailLoad()');}
}

// Настройки сессии одной строкой — чтобы видеть их, не открывая окно правки.
function _cwSettingsLine(s){
  const parts=[(CW_LANGS.find(x=>x[0]===(s.lang||'ru'))||[0,'Русский'])[1]];
  if(s.active_from!=null&&s.active_to!=null) parts.push(`${String(s.active_from).padStart(2,'0')}:00–${String(s.active_to).padStart(2,'0')}:00`);
  else parts.push('круглосуточно');
  if(s.daily_limit) parts.push(`до ${s.daily_limit} в сутки`);
  if(s.per_account_daily) parts.push(`до ${s.per_account_daily} на аккаунт`);
  if(s.ends_at) parts.push('до '+dt(s.ends_at,'d'));
  if(s.max_messages) parts.push(`стоп после ${s.max_messages}`);
  return '⚙️ '+parts.join(' · ');
}

async function cwStatus(id,st){
  try{
    await api(`/api/miniapp/chatwarmup/session/${id}/status`,{method:'POST',body:JSON.stringify({status:st})});
    cwLoad();
  }catch(e){toast('⚠️ '+errRu(e,'Ошибка'));}
}

// 🩺 Диагностика флота — почему операции не исполняются.
function openFleetDoctor(){push('s-fleetdoctor'); fleetDoctorLoad();}

async function fleetDoctorLoad(){
  const el=document.getElementById('fleetDoctorBody'); if(!el) return;
  const request = el.fleetDoctorRequest = {};
  const current = () => el.fleetDoctorRequest === request &&
    document.getElementById('s-fleetdoctor')?.classList.contains('show');
  el.innerHTML=_spinnerHtml;
  try{
    const d=await api('/api/miniapp/fleet/diagnose');
    if(!current()) return;
    const v=d.verdict||{}, f=d.funnel||{};
    const okc=v.ok?'rgba(52,211,153,.12)':'rgba(251,191,36,.12)';
    const fix=FD_FIX[v.key];
    let h=`<div style="background:${okc};border-radius:14px;padding:14px 16px;margin-bottom:12px">
      <div style="font-size:var(--fs-lg);font-weight:700;line-height:1.4">${v.ok?'🟢':'🟠'} ${esc(v.text||'—')}</div>${
      fix?`<button class="btn btn-p" style="width:100%;margin-top:10px" onclick="${fix.fn}">${fix.label}</button>`:''}</div>`;
    // Воронка отбора: где обнуляется — красным. Каждый шаг открывает тех, кто
    // на нём отсеялся: «Готовы к инвайту: 0» без списка больных не лечится.
    const steps=[['Всего аккаунтов','total'],['Активны','active'],['С живой сессией','with_session'],
      ['Не мёртвые (статус)','alive'],['Не в кулдауне','not_cooldown'],
      ['Готовы к вступлению','operable_join'],['Готовы к инвайту/рассылке','operable_invite']];
    h+='<div style="background:var(--bg);border:1px solid var(--sep);border-radius:12px;padding:8px 14px;margin-bottom:10px">';
    h+='<div style="font-size:var(--fs-md);font-weight:700;margin:4px 0 6px">Воронка отбора аккаунтов</div>';
    let prev=null;
    steps.forEach(([lbl,key])=>{
      const val=f[key]||0;
      const drop=(prev!==null && prev>0 && val===0);  // здесь отсеялись все
      const lost=(prev!==null) ? Math.max(prev-val,0) : 0;
      const tap=(key!=='total');
      h+=`<div ${tap?`class="tap" onclick="fdBlocked('${key}')" role="button" tabindex="0"`:''}
        style="display:flex;justify-content:space-between;align-items:center;padding:7px 0;border-bottom:1px solid var(--sep)">
        <span style="font-size:var(--fs-md);color:${drop?'var(--red)':'var(--hint)'}">${drop?'⛔ ':''}${esc(lbl)}${
          lost?`<span style="color:var(--orange)"> · отсеялось ${num(lost)}</span>`:''}</span>
        <span style="font-size:var(--fs-base);font-weight:600;color:${drop?'var(--red)':'inherit'}">${val}${
          tap?' <span class="chev">›</span>':''}</span></div>`;
      if(key!=='operable_invite') prev=val;
    });
    h+='</div>';
    // Конфиг + залипшие.
    const tg=d.config&&d.config.telethon_ready;
    if(tg===false) h+='<div style="background:rgba(248,113,113,.10);border-radius:10px;padding:10px 12px;margin-bottom:10px;font-size:var(--fs-sm);color:var(--red)">⛔ TG_API_ID / TG_API_HASH не заданы — ни один аккаунт не подключится. Укажите их в переменных окружения.</div>';
    // Транспорт: как аккаунты выходят в сеть (частый корень «подключение падает»).
    const tr=d.transport||{};
    if(tr.total===null) h+='<p>Настройки транспорта не удалось проверить.</p>';
    if(tr.total){
      const warn=(tr.direct_only>0 && !tr.cf_relay_configured && !tr.ipv6_configured && !tr.global_proxy);
      h+=`<div class="tap" onclick="openProxies()" role="button" tabindex="0"
        style="background:${warn?'rgba(251,191,36,.10)':'var(--bg)'};border:1px solid var(--sep);border-radius:12px;padding:10px 14px;margin-bottom:10px">
        <div style="font-size:var(--fs-md);font-weight:700;margin-bottom:4px">🌐 Транспорт (выход в сеть) <span class="chev">›</span></div>
        <div style="font-size:var(--fs-sm);color:var(--hint);line-height:1.6">
          Со своим прокси: <b style="color:${tr.with_proxy?'var(--green)':'var(--hint)'}">${tr.with_proxy||0}</b> ·
          со своим CF-релеем: <b>${tr.with_relay||0}</b> ·
          без своего прокси и релея: <b style="color:${warn?'var(--orange)':'inherit'}">${tr.direct_only||0}</b><br>
          CF-релей: ${tr.cf_relay_configured?'✅':'—'} · IPv6: ${tr.ipv6_configured?'✅':'—'} · глоб. прокси: ${tr.global_proxy?'✅':'—'}
        </div>
        ${warn?'<div style="font-size:var(--fs-xs);color:var(--orange);margin-top:6px;line-height:1.4">⚠️ Для части аккаунтов не заданы индивидуальные настройки транспорта. Фактический маршрут не проверялся.</div>':''}
      </div>`;
    }
    // Что сейчас занято: числа вели в никуда, хотя экран операций умеет
    // показать ровно эти срезы.
    const st=d.stuck||{};
    const tally=n=>Number.isSafeInteger(n)&&n>=0 ? num(n) : '—';
    const running=tally(st.running_ops), pending=tally(st.pending_ops), leases=tally(f.in_operation);
    h+=`<div style="display:flex;gap:8px;margin:0 0 10px">
      <div class="kpi-card tap-card" onclick="opsGo('running')" role="button" tabindex="0">
        <div class="kpi-val">${running}</div><div class="kpi-lbl">В работе ›</div></div>
      <div class="kpi-card tap-card" onclick="opsGo('pending')" role="button" tabindex="0">
        <div class="kpi-val">${pending}</div><div class="kpi-lbl">В очереди ›</div></div>
      <div class="kpi-card">
        <div class="kpi-val">${leases}</div><div class="kpi-lbl">${f.stale_operation_flags===undefined?'Занято акк.':'Аренды в БД'}</div></div>
    </div>`;
    if([running,pending,leases].includes('—'))
      h+='<div class="hint" role="status">Не все показатели подтверждены.</div>';
    if(f.stale_operation_flags)h+=`<div class="hint">Старые флаги без аренды: ${num(f.stale_operation_flags)}</div>`;
    // Последние реальные ошибки операций — тап открывает саму операцию.
    _FD_ERRS=d.recent_errors||[];
    if(_FD_ERRS.length){
      h+='<div class="sec" style="margin-top:4px">Последние ошибки операций</div>';
      h+=_FD_ERRS.map((e,i)=>`<div ${e.id?`class="tap" onclick="openOpDetail(${Number(e.id)})" role="button" tabindex="0"`:''}
        style="background:var(--bg2);border-radius:10px;padding:8px 12px;margin-bottom:6px">
        <div style="font-size:var(--fs-sm);font-weight:600">${esc(e.op||'')}${
          e.finished_at?`<span style="color:var(--hint);font-weight:400"> · ${esc(ago(e.finished_at))}</span>`:''}${
          e.id?' <span class="chev">›</span>':''}</div>
        <div style="font-size:var(--fs-xs);color:var(--red);margin-top:2px;line-height:1.4">${esc(e.error||'')}</div></div>`).join('');
    }
    el.innerHTML=h;
  }catch(e){ if(current()) el.innerHTML=errHtml(errRu(e),'fleetDoctorLoad()'); }
}

// Кто отсеялся на шаге воронки: имя аккаунта и чем он болен, тап — в карточку.
async function fdBlocked(step){
  push('s-fdblocked');
  const el=document.getElementById('fdbBody');
  if(!el) return;
  const scope=_editorAuth(), visit=STACK_REV, request=el.fdbRequest={};
  const current=()=>el.isConnected && el.fdbRequest===request &&
    STACK_REV===visit && STACK.at(-1)==='s-fdblocked' && scope===_editorAuth();
  txt('fdb-title', FD_STEP_TITLE[step]||'');
  txt('fdbBody',_spinnerHtml);
  try{
    const d=await api('/api/miniapp/fleet/diagnose/blocked?step='+encodeURIComponent(step),
      {editorScope:scope,editorActive:current});
    if(!current()) return;
    const items=d.items||[];
    if(!items.length){
      txt('fdbBody', empty('✅','На этом шаге никто не отсеялся',
        'Все аккаунты, дошедшие до этого шага, его прошли'));
      return;
    }
    txt('fdbBody', `<div class="lst">`+items.map(a=>
      `<div class="li tap" onclick="openAccount(${Number(a.id)})" role="button" tabindex="0">
         <div class="row-body"><div class="row-name">${esc(a.label||('Аккаунт '+a.id))}</div>
           <div class="li-sub wrap">${esc(a.reason||'')}</div></div>
         <span class="chev">›</span></div>`).join('')+`</div>`);
  }catch(e){ if(current()) txt('fdbBody', errHtml(errRu(e),"fdBlocked('"+esc(step)+"')")); }
}

function runPulseActionById(key) {
  const a = _PULSE_ACTIONS[key];
  // Раньше отсутствующий ключ давал полную тишину: нажатие без единого отклика.
  // Так бывает, когда карточка пережила перерисовку Пульса и её действие уже
  // забыто, — человеку надо сказать это, а не делать вид, что он не нажимал.
  if (!a) { toast('⚠️ Карточка устарела — обновляю подсказки'); loadOrganismPulse(); return; }
  runPulseAction(a);
}

// «✕» у подсказки Пульса раньше отклоняла её НАВСЕГДА одним тапом, без
// подтверждения: человек гасил важный сигнал и узнавал об этом, только когда
// проблема выстреливала. Заглушить на срок можно было лишь кнопкой под
// сообщением бота — то есть тому, кто нашёл то самое сообщение в переписке.
// Сроки те же, что в боте (services/organism/brain.py: SNOOZE_PRESETS).
async function dismissPulse(id) {
  const pick = await askChoice('Скрыть подсказку', [
    {value:'6h',  label:'Заглушить на 6 часов'},
    {value:'24h', label:'Заглушить на сутки'},
    {value:'3d',  label:'Заглушить на 3 дня'},
    {value:'7d',  label:'Заглушить на неделю'},
    {value:'off', label:'Больше не напоминать',
     sub:'Эта подсказка не вернётся. Остальные уведомления продолжат приходить.'},
  ]);
  if (!pick) return;
  if (pick === 'off') {
    try { await api('/api/miniapp/organism/dismiss', {method:'POST', body:JSON.stringify({id})}); loadOrganismPulse(); }
    catch(e){ toast('⚠️ Не удалось скрыть: ' + errRu(e,'ошибка связи')); }
    return;
  }
  try {
    const d = await api('/api/miniapp/organism/snooze',
      {method:'POST', body:JSON.stringify({id, code: pick})});
    // Срок говорит сервер в поясе владельца: сами время не считаем.
    toast('🔕 Заглушено на ' + d.label + ' — ' + d.until_text);
    loadOrganismPulse();
  } catch(e){ toast('⚠️ Не удалось заглушить: ' + errRu(e,'ошибка связи')); }
}

// ── Заглушённые подсказки: путь назад ────────────────────────────────────────
// Экрана восстановления в мини-аппе не было вовсе: вернуть уведомления можно
// было только командой бота /unmute и только ВСЕ разом. «Больше не напоминать»
// оставалось ловушкой — важный сигнал возвращался лишь вместе с теми
// подсказками, которые владелец заглушил осознанно.
async function loadSilencedHints() {
  const box = document.getElementById('digestSilenced');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/organism/silenced');
    const items = (d && d.items) || [];
    // Молчит ничего — раздела нет: пустой блок владельцу не нужен.
    if (!items.length) { box.innerHTML = ''; return; }
    box.innerHTML = '<div class="sec" style="margin-top:6px">Заглушённые подсказки</div>'
      + items.map(i =>
        '<div class="row"><div class="row-ico">🔕</div><div class="row-body">'
        + '<div class="row-name">' + esc(i.title || i.id) + '</div>'
        + '<div class="row-val">' + esc(i.kind === 'dismissed'
            ? 'больше не напоминать' : 'заглушено ' + (i.until_text || ''))
        + (i.note ? ' · ' + esc(i.note) : '') + '</div></div>'
        + UI.button('🔔 Вернуть', 'unmuteHint', i.id) + '</div>').join('')
      + '<button class="btn btn-s" style="width:100%;margin-top:8px" onclick="unmuteHint()">🔔 Вернуть все</button>';
  } catch (e) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 2px">'
      + esc(errRu(e, 'Не удалось прочитать заглушённые подсказки')) + '</div>';
  }
}

async function unmuteHint(id) {
  if (!id && !await askConfirm('Вернуть все заглушённые подсказки? Они снова начнут приходить.')) return;
  try {
    const d = await api('/api/miniapp/organism/unmute',
      { method: 'POST', body: JSON.stringify(id ? { id } : {}) });
    toast('🔔 Вернул подсказок: ' + d.restored);
    loadSilencedHints();
    loadOrganismPulse();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось вернуть')); }
}

// ── Copilot: контекстные подсказки «Что делать дальше» ──────────
// Открывает нужный раздел по подсказке: вкладка (nav) или глобальная
// функция открытия экрана (fn). Пользователю не нужно искать раздел сам.
function copilotOpen(nav, fn, id) {
  if (id) copilotFeedback(id, 'opened');
  try {
    if (nav) { goTab(nav); }
    else if (fn && typeof window[fn] === 'function') { window[fn](); }
    else { toast('⚠️ Раздел недоступен'); }
  } catch(e) { try { toast('⚠️ Не удалось открыть раздел'); } catch(_){} }
}

// Связка «итог операции → следующий модуль», открытие экрана. arg — «kind:param»
// из services/op_chain; маршрут один на обе двери — runPulseAction.
function openChainStep(screen) {
  const s = String(screen || '');
  const i = s.indexOf(':');
  return runPulseAction({kind: i > 0 ? s.slice(0, i) : s, param: i > 0 ? s.slice(i + 1) : null});
}

// Связка, запускаемая одним нажатием: следующая операция по тому, что
// произвела предыдущая. Клиент шлёт только «op_id:шаг» — цели сервер берёт из
// сохранённого итога операции сам (подменить их отсюда нельзя).
async function launchChainStep(arg) {
  const s = String(arg || '');
  const i = s.indexOf(':');
  const opId = parseInt(s.slice(0, i), 10), step = s.slice(i + 1);
  if (!(opId > 0) || !step) { toast('⚠️ Шаг устарел — откройте операцию заново'); return; }
  if (!await askConfirm('Запустить следующий шаг по итогу операции #' + opId + '?')) return;
  try {
    const r = await api('/api/miniapp/op_chain/launch', {method:'POST', body:JSON.stringify({op_id: opId, step})});
    toast((r.message || '✅ Запущено') + ((r.op_ids && r.op_ids.length === 1) ? ' · операция #' + r.op_ids[0] : ''));
    if (r.op_ids && r.op_ids.length === 1) pollOpResult(r.op_ids[0], r.message || 'Следующий шаг');
  } catch(e) { toast('⚠️ ' + errRu(e, 'Шаг не запустился').substring(0, 140)); }
}

// Реакция на подсказку уходит на сервер: копайлот поднимает то, чем владелец
// пользуется, и прячет отложенное на всех устройствах (services/next_actions).
function copilotFeedback(id, kind) {
  // Учёт реакции — не загрузка экрана: его сбой ничего не прячет от
  // владельца, подсказка уже скрыта или открыта на этом устройстве.
  api('/api/miniapp/next_actions/feedback', {method:'POST', body:JSON.stringify({id, kind})})
    .catch(e => console.warn('copilot feedback', e));
}

function copilotDismiss(id) {
  try {
    const obj = copilotDismissed();
    obj[id] = Date.now() + (_copilotSnooze[id] || 24)*3600*1000;
    localStorage.setItem('infragram_copilot_dismiss', JSON.stringify(obj));
  } catch(_) {}
  copilotFeedback(id, 'snoozed');
  loadNextActions();
}

function copilotToggle() {
  try { localStorage.setItem('infragram_copilot_expanded', copilotExpanded() ? '0' : '1'); } catch(_) {}
  renderNextActions(getCached('infragram_cache_nextact') || []);
}

// Применить подсказку в один клик (сервер сам решает безопасное действие по id).
async function copilotApply(id, btn) {
  if (btn) { btn.dataset._t = btn.textContent; btn.disabled = true; btn.textContent = '⏳…'; }
  try {
    const r = await api('/api/miniapp/next_actions/apply', {method:'POST', body:JSON.stringify({id})});
    toast('✅ ' + errRu(r,'Готово'));
    try { tg.HapticFeedback?.notificationOccurred('success'); } catch(_){}
    loadNextActions(true);                 // состояние изменилось — обновляем подсказки
    setTimeout(()=>{ try{ loadHome(); }catch(_){} }, 400);  // и KPI
  } catch(e) {
    toast('❌ ' + errRu(e,'Не удалось применить'));
    try { tg.HapticFeedback?.notificationOccurred('error'); } catch(_){}
    if (btn) { btn.disabled = false; btn.textContent = btn.dataset._t || 'Применить'; }
  }
}

// ── Часто используемые разделы (персонально, по реальным кликам) ───
// Разбор аргументов простого вызова: 'a', 42, null, true — без eval.
function _parseArgs(argStr) {
  const out = [];
  argStr = (argStr || '').trim();
  if (!argStr) return out;
  // Простой сплит по запятым верхнего уровня (аргументы примитивны).
  argStr.split(',').forEach(raw => {
    const t = raw.trim();
    if (t === '') return;
    if ((t[0] === "'" && t[t.length-1] === "'") || (t[0] === '"' && t[t.length-1] === '"')) {
      out.push(t.slice(1, -1));
    } else if (t === 'null') { out.push(null); }
    else if (t === 'true') { out.push(true); }
    else if (t === 'false') { out.push(false); }
    else if (/^-?\d+(\.\d+)?$/.test(t)) { out.push(Number(t)); }
    else { out.push(t); } // fallback — строка как есть
  });
  return out;
}

function replayAction(onclick) {
  const fn = _fnNameOf(onclick);
  if (!fn || typeof window[fn] !== 'function') { toast('⚠️ Раздел недоступен'); return; }
  const am = /\((.*)\)\s*;?\s*$/.exec(onclick);
  const args = am ? _parseArgs(am[1]) : [];
  try { window[fn].apply(window, args); }
  catch(e) { try { toast('⚠️ Не удалось открыть раздел'); } catch(_){} }
}

function replayFrequent(i) {
  const x = _FREQ_ITEMS[i];
  if (x && x.onclick) replayAction(x.onclick);
}

function clearFrequent() {
  try { localStorage.removeItem(_FREQ_KEY); } catch(_) {}
  renderFrequent();
  toast('✅ Список очищен');
}

// ── Персистентность форм: настройки и черновики (localStorage) ───
// Применяет сохранённые значения к полям по карте {prefKey: elementId}.
// Чекбоксы — по .checked, остальные — по .value.
function applyFormPrefs(key, map) {
  const p = loadFormPrefs(key);
  for (const k in map) {
    if (p[k] == null) continue;
    const el = document.getElementById(map[k]); if (!el) continue;
    if (el.type === 'checkbox') el.checked = !!p[k]; else el.value = p[k];
  }
}

function loadDraft(key) { try { return localStorage.getItem('infragram_draft_' + key) || ''; } catch(_) { return ''; } }

function clearDraft(key) { try { localStorage.removeItem('infragram_draft_' + key); } catch(_) {} }

// Сколько форм помнят значения и сколько черновиков лежит на устройстве.
function formMemoryCounts() {
  let drafts = 0;
  try { for (let i = 0; i < localStorage.length; i++) { if ((localStorage.key(i) || '').startsWith('infragram_draft_')) drafts++; } } catch(_) {}
  return { forms: Object.keys(_fpAll()).length, drafts };
}

function renderFormMemoryStatus() {
  const c = formMemoryCounts();
  txt('set-fp-status', (c.forms || c.drafts)
    ? `Форм: ${c.forms}, черновиков: ${c.drafts}. Сброс вернёт значения по умолчанию.`
    : 'Пусто: формы откроются со значениями по умолчанию.');
}

async function resetFormMemory() {
  const c = formMemoryCounts();
  if (!c.forms && !c.drafts) { toast('Сбрасывать нечего'); return; }
  if (!await askConfirm(`Сбросить запомненные значения ${c.forms} форм и ${c.drafts} черновиков на этом устройстве? Данные на сервере не меняются.`)) return;
  try {
    localStorage.removeItem(_FP_KEY);
    const keys = [];
    for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i) || ''; if (k.startsWith('infragram_draft_')) keys.push(k); }
    keys.forEach(k => localStorage.removeItem(k));
  } catch(_) {}
  renderFormMemoryStatus();
  toast('✅ Формы откроются со значениями по умолчанию');
}

// ── Bots ────────────────────────────────────────────────────────
// Состояние бота одним словом: ok | degraded | broken | off (services/bot_health.py).
// Старые ответы без health не должны выпадать из срезов — отсюда запасной разбор.
function _botState(b) {
  const h = (b && b.health) || {};
  if (h.state) return h.state;
  return (b && b.is_active) ? 'ok' : 'off';
}

function _botsFiltered() {
  const q = BOT_SEARCH;
  return BOTS.filter(b => {
    const st = _botState(b);
    if (BOT_FILTER === 'ok'      && st !== 'ok') return false;
    if (BOT_FILTER === 'problem' && st !== 'broken' && st !== 'degraded') return false;
    if (BOT_FILTER === 'off'     && st !== 'off') return false;
    if (!q) return true;
    return ((b.first_name||'') + ' @' + (b.username||'') + ' ' + (b.bot_id||'')).toLowerCase().includes(q);
  });
}

// ── Режим выбора ботов и массовая рассылка ──────────────────────
async function submitQuickBroadcast() {
  const text=document.getElementById('quickBcText').value.trim();
  const errEl=document.getElementById('quickBcErr'); errEl.textContent='';
  if(!text){ errEl.textContent='Введите текст'; return; }
  if(!BOTS.length){ errEl.textContent='Нет ботов. Добавьте бота в разделе 🤖'; return; }
  // Подтверждение обещает ровно то, что уйдёт. BOTS — загруженный срез: пока
  // остаток не подгружен, «всем ботам» было бы неправдой.
  const _partial = (typeof BOT_TOTAL === 'number' && BOT_TOTAL > BOTS.length);
  const preview = (_partial
      ? `Разослать сообщение ${BOTS.length} ${plural(BOTS.length,'загруженному боту','загруженным ботам','загруженным ботам')} из ${BOT_TOTAL}?\nОстальные не получат — сначала нажмите «Загрузить ещё» в списке ботов.`
      : `Разослать сообщение всем ${BOTS.length} ${plural(BOTS.length,'боту','ботам','ботам')}?`)
    + `\n\n«${text.slice(0,160)}${text.length>160?'…':''}»`;
  if(!await askConfirm(preview)) return;
  const btn=document.getElementById('quickBcBtn'); btn.disabled=true; btn.textContent='⏳ Отправка…';
  try {
    const r=await api('/api/miniapp/network_broadcast',{method:'POST',body:JSON.stringify({text,bot_ids:BOTS.map(b=>b.bot_id)})});
    toast(`📢 Рассылка запущена: ${r.broadcasts_created||BOTS.length} ботов, ${r.total_recipients||0} получателей`);
    document.getElementById('quickBcText').value='';
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
  finally { btn.disabled=false; btn.textContent='📢 Отправить всем'; }
}

async function submitQuickChannel() {
  const link=document.getElementById('quickChLink').value.trim();
  const errEl=document.getElementById('quickChErr'); errEl.textContent='';
  if(!link){ errEl.textContent='Введите ссылку на канал'; return; }
  if(!link.startsWith('http') && !link.startsWith('@')){ errEl.textContent='Формат: https://t.me/channel или @username'; return; }
  try {
    const r=await launchWithPreview('/api/miniapp/channel/add',{method:'POST',body:JSON.stringify({channel_identifier:link})},
      'Взять канал '+link+' под управление? Аккаунт флота вступит в него.');
    if(!r) return;
    toast(`⏳ Поставлено в очередь (#${r.op_id}) — вступаем в ${link}…`);
    document.getElementById('quickChLink').value='';
    if(r.op_id) pollOpResult(r.op_id, 'Вступление в канал');
  } catch(e){ errEl.textContent=errRu(e,'Ошибка'); }
}

// ── Auto-replies ────────────────────────────────────────────────
async function openArScreen() {
  if (!CUR_BOT) return;
  txt('ar-name', 'Авто-ответы · '+esc(CUR_BOT.name));
  txt('arList', _spinnerHtml);
  push('s-autoreplies');
  loadAiStatus();
  await loadArList();
}

// Статус AI для владельца — почему AI-автоответчик может молчать (раньше видел
// только админ). Быстрый статус (какие провайдеры настроены) + live-проверка.
async function loadAiStatus() {
  const box = document.getElementById('aiStatusBox');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/ai/status');
    if (!d.configured) {
      box.innerHTML = `<div class="li" style="cursor:default"><div class="ava ava-orange">⚠️</div><div class="li-body"><div class="li-name">ИИ не настроен</div><div class="li-sub">${esc(d.hint||'Авто-ответы с ИИ работать не будут.')}</div></div></div>`;
      return;
    }
    // Claude — основной путь ИИ, но в списке providers его нет (он не
    // OpenAI-совместимый): без отдельной строки владелец с одним ключом Claude
    // видел пустой блок.
    const rows = (d.claude ? [{name:'Claude', model:(d.claude_models||[]).join(', ')}] : []).concat(d.providers||[]);
    box.innerHTML = rows.map(p=>`<div class="li" style="cursor:default"><div class="ava ava-blue">🧠</div><div class="li-body"><div class="li-name">${esc(p.name)}</div><div class="li-sub">${esc(p.model||'')}</div></div><span class="badge b-gy">ключ задан</span></div>`).join('');
  } catch(e) { box.innerHTML = errHtml(errRu(e),'loadAiStatus()'); }
}

async function testAi(btn) {
  const box = document.getElementById('aiStatusBox');
  if (btn) btn.textContent = 'Проверяю…';
  try {
    const d = await api('/api/miniapp/ai/test', {method:'POST'});
    const provs = d.providers||[];
    box.innerHTML = provs.length ? provs.map(p=>`<div class="li" style="cursor:default"><div class="ava ${p.ok?'ava-green':'ava-red'}">${p.ok?'✅':'❌'}</div><div class="li-body"><div class="li-name">${esc(p.name)}</div><div class="li-sub">${p.ok ? p.ms+' мс' : esc(p.reason||'сбой')}${(p.models||[p.model]).filter(Boolean).length ? ' · '+esc((p.models||[p.model]).filter(Boolean).join(', ')) : ''}</div></div><span class="badge ${p.ok?'b-gr':'b-rd'}">${p.ok?'работает':'сбой'}</span></div>`).join('') : empty('🧠','ИИ не настроен','Задайте ключи провайдеров ИИ');
    toast(d.any_ok ? '✅ ИИ отвечает' : '⚠️ ИИ не отвечает');
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
  finally { if (btn) btn.textContent = 'Проверить →'; }
}

async function loadArList() {
  if (!CUR_BOT) return;
  try {
    const d = await api('/api/miniapp/bot/'+CUR_BOT.id+'/auto_replies');
    renderArList(d.auto_replies||[]);
  } catch(e) {
    txt('arList', errHtml(errRu(e),'loadArList()'));
  }
}

function renderArList(items) {
  renderArList.items = items;
  const el = document.getElementById('arList');
  if (!items.length) { el.innerHTML=empty('💬','Нет авто-ответов','Правило: на сообщение/ключевое слово бот отвечает автоматически',{label:'➕ Добавить правило',fn:'openArModal()'}); return; }
  el.innerHTML = items.map(r=>{
    const trig = r.trigger_type==='keyword'?`🔑 ${esc(r.keyword||'?')}`:r.trigger_type==='start'?'🚀 /start':'📬 Любое';
    const meta = [];
    if (r.fired!=null) meta.push(`✅ ${num(r.fired)}×`);
    if (r.priority) meta.push(`⭐ ${r.priority}`);
    if (r.reply_delay_sec) meta.push(`⏱ ${r.reply_delay_sec}с`);
    if (r.active_from_hour!=null && r.active_to_hour!=null) meta.push(`🕐 ${r.active_from_hour}–${r.active_to_hour} ч`);
    const metaHtml = meta.length?`<div class="li-sub" style="color:var(--hint);font-size:var(--fs-sm)">${meta.join(' · ')}</div>`:'';
    return `<div class="li">
      <div class="ava ava-blue">💬</div>
      <div class="li-body">
        <div class="li-name">${trig}</div>
        <div class="li-sub">${esc((r.response_text||'').substring(0,50))}${(r.response_text||'').length>50?'…':''}</div>
        ${metaHtml}
      </div>
      <div class="li-right">
        <div class="toggle ${r.is_active?'on':'off'}" onclick="toggleAr(${r.id},this)"></div>
        <span class="icon-btn sm" role="button" tabindex="0" aria-label="Изменить авто-ответ" title="Изменить" onclick="editAr(${r.id})">✏️</span>
        <span class="icon-btn sm danger" role="button" tabindex="0" aria-label="Удалить авто-ответ" onclick="deleteAr(${r.id}, this)">🗑</span>
      </div>
    </div>`;
  }).join('');
}

async function toggleAr(id, el) {
  const wasOn = el.classList.contains('on');
  el.classList.toggle('on',!wasOn); el.classList.toggle('off',wasOn);
  try {
    await api('/api/miniapp/auto_reply/'+id+'/toggle', {method:'PUT'});
    toast(wasOn?'Авто-ответ выключен':'Авто-ответ включён');
  } catch(e) {
    el.classList.toggle('on',wasOn); el.classList.toggle('off',!wasOn);
    toast('⚠️ '+errRu(e,'Ошибка'));
  }
}

// Диалог здесь был декоративным. `tg.showConfirm(...)` возвращает undefined
// (см. telegram-web-app.js), поэтому `?? await doDeleteAr(id)` срабатывал ВСЕГДА:
// авто-ответ удалялся в момент касания 🗑, ещё до ответа пользователя, — а если
// тот жал «ОК», удаление уходило вторым запросом. Нажатая «Отмена» не отменяла
// ничего. Тот же диалог, но через общий askConfirm, который ждёт ответа.
async function deleteAr(id, _el) {
  if (!await confirmDelete('Удалить авто-ответ', _el)) return;
  await doDeleteAr(id);
}

async function doDeleteAr(id) {
  try {
    await api('/api/miniapp/auto_reply/'+id, {method:'DELETE'});
    toast('✅ Удалено'); loadArList();
  } catch(e) { toast('⚠️ '+errRu(e,'Ошибка')); }
}

// Кнопки правила лежат в базе с экранированным текстом (escape_html на
// сервере), а поле формы — сырой текст «Подпись | ссылка».
function arButtonsText(buttons) {
  let b = buttons;
  if (typeof b === 'string') { try { b = JSON.parse(b); } catch (_) { b = null; } }
  if (!Array.isArray(b)) return '';
  const un = t => String(t || '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#x27;|&#39;/g, "'").replace(/&amp;/g, '&');
  return b.filter(x => x && x.text && x.url).map(x => un(x.text) + ' | ' + x.url).join('\n');
}

// Правка правила: раньше опечатку в ответе исправляли удалением и созданием
// заново, и вместе с правилом пропадал счётчик срабатываний.
function editAr(id) {
  const r = (renderArList.items || []).find(x => Number(x.id) === Number(id));
  if (!r) return;
  openArModal();
  openArModal.editId = r.id;
  txt('arModalTitle', '✏️ Изменить авто-ответ');
  document.getElementById('arType').value = r.trigger_type || 'keyword';
  document.getElementById('arKw').value = r.keyword || '';
  { const _m=document.getElementById('arMatch'); if(_m) _m.value = r.match_mode || 'contains'; }
  { const _b=document.getElementById('arButtons'); if(_b) _b.value = arButtonsText(r.buttons); }
  document.getElementById('arText').value = r.response_text || '';
  const put = (k, v) => { const e = document.getElementById(k); if (e) e.value = (v == null || v === 0 && k !== 'arFromHour' && k !== 'arToHour') ? '' : String(v); };
  put('arPriority', r.priority); put('arDelay', r.reply_delay_sec);
  put('arFromHour', r.active_from_hour); put('arToHour', r.active_to_hour);
  toggleArKw();
}

// Вставка подстановки {{TOKEN}} в поле по позиции курсора. Сервер
// (broadcaster/auto_responder → replace_placeholders) заменит её на имя/ник/
// бота/дату/время получателя при отправке; раньше про эти подстановки в UI не
// было ни слова. Общий помощник — чтобы форма рассылки и авто-ответа не плодили
// свои копии.
function insTok(elId, tok) {
  const el = document.getElementById(elId);
  if (!el) return;
  const t = '{{' + tok + '}}';
  const s = (el.selectionStart != null) ? el.selectionStart : el.value.length;
  const e = (el.selectionEnd != null) ? el.selectionEnd : el.value.length;
  el.value = el.value.slice(0, s) + t + el.value.slice(e);
  const pos = s + t.length;
  el.focus();
  try { el.setSelectionRange(pos, pos); } catch (_) {}
  if (elId === 'bcastText') { const l = document.getElementById('bcastLen'); if (l) l.textContent = String(el.value.length); }
}

function arInsertToken(tok) { insTok('arText', tok); }

function openArModal() {
  AR_SAVE_BOT = CUR_BOT?.id;
  openArModal.editId = null;
  txt('arModalTitle', '💬 Новый авто-ответ');
  document.getElementById('arType').value='keyword';
  document.getElementById('arKw').value='';
  { const _m=document.getElementById('arMatch'); if(_m) _m.value='contains'; }
  { const _b=document.getElementById('arButtons'); if(_b) _b.value=''; }
  document.getElementById('arText').value='';
  ['arPriority','arDelay','arFromHour','arToHour'].forEach(id=>{const e=document.getElementById(id); if(e) e.value='';});
  document.getElementById('arErr').style.display='none';
  toggleArKw();
  document.getElementById('arMbg').classList.add('show');
  tg.HapticFeedback?.impactOccurred('medium');
}

function closeArModal() { document.getElementById('arMbg').classList.remove('show'); }

function toggleArKw() {
  const show = document.getElementById('arType').value==='keyword';
  document.getElementById('arKwField').style.display=show?'block':'none';
}

async function saveAutoReply() {
  const type = document.getElementById('arType').value;
  const kw = document.getElementById('arKw').value.trim();
  const text = document.getElementById('arText').value.trim();
  const errEl = document.getElementById('arErr');
  errEl.style.display='none';
  if (!text) { errEl.textContent='Введите текст ответа'; errEl.style.display='block'; return; }
  if (type==='keyword' && !kw) { errEl.textContent='Введите ключевое слово'; errEl.style.display='block'; return; }
  const btn = document.getElementById('arBtn');
  btn.disabled=true; btn.textContent='Сохранение...';
  try {
    const match_mode = document.getElementById('arMatch')?.value || 'contains';
    const buttons = parseInlineButtons(document.getElementById('arButtons')?.value||'');
    const _body = {trigger_type:type, keyword:kw||null, response_text:text, match_mode};
    if (buttons.length) _body.buttons = buttons;
    const _pri = document.getElementById('arPriority').value.trim();
    const _del = document.getElementById('arDelay').value.trim();
    const _fh = document.getElementById('arFromHour').value.trim();
    const _th = document.getElementById('arToHour').value.trim();
    if (_pri) _body.priority = parseInt(_pri);
    if (_del) _body.reply_delay_sec = parseInt(_del);
    if (_fh!=='' && _th==='') { errEl.textContent='Укажите оба часа рабочего окна'; errEl.style.display='block'; btn.disabled=false; btn.textContent='💾 Сохранить'; return; }
    if (_th!=='' && _fh==='') { errEl.textContent='Укажите оба часа рабочего окна'; errEl.style.display='block'; btn.disabled=false; btn.textContent='💾 Сохранить'; return; }
    if (_fh!=='') { _body.active_from_hour = parseInt(_fh); _body.active_to_hour = parseInt(_th); }
    const _editId = openArModal.editId;
    if (_editId) {
      // Правка шлёт поле целиком: пустое окно часов = круглосуточно.
      if (_fh==='') { _body.active_from_hour = null; _body.active_to_hour = null; }
      await api('/api/miniapp/auto_reply/'+Number(_editId), {method:'PUT', body:JSON.stringify(_body)});
    } else {
      await api('/api/miniapp/bot/'+AR_SAVE_BOT+'/auto_reply', {
        method:'POST', body:JSON.stringify(_body)
      });
    }
    closeArModal(); toast(_editId ? '✅ Авто-ответ сохранён' : '✅ Авто-ответ создан'); loadArList();
  } catch(e) {
    errEl.textContent='Ошибка: '+errRu(e); errEl.style.display='block';
  } finally { btn.disabled=false; btn.textContent='💾 Сохранить'; }
}

function toggleFunnel(id,el) {
  const view=BOT_FUNNEL_VIEW, nav=STACK_REV;
  const retained=()=>view?.ready&&view===BOT_FUNNEL_VIEW&&view.switches?.get(id)===el&&
    el.isConnected&&STACK.includes('s-botfunnels')&&TK!==false&&view.scope===_editorAuth();
  const active=()=>retained()&&nav===STACK_REV&&STACK.at(-1)==='s-botfunnels';
  if(!el||el.disabled||!active())return;
  return changeFunnelStatus(id,view.scope,active,retained,on=>paintBotFunnelSwitch(el,on),busy=>el.disabled=busy,el.getAttribute('role')!=='switch');
}

function _loadChannelFactoryDraft() {
  if (window._cfDraft) return window._cfDraft;
  if (!_cfDraftLoad) {
    const path=new URL('channel_factory_draft.js', document.baseURI).href;
    // A failed module fetch can stay cached for its URL. Retrying is explicit.
    _cfDraftLoad=import(_cfDraftRetry ? path+'?retry='+_cfDraftRetry : path).then(
      module=>window._cfDraft=module, error=>{++_cfDraftRetry;throw error;}
    ).finally(()=>{_cfDraftLoad=null;});
  }
  return _cfDraftLoad;
}
