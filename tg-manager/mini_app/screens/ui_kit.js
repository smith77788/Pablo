// ── Дизайн-система: компоненты (screens/ui_kit.js) ─────────────────────────
// Начало компонентного слоя мини-аппа. Каждый компонент — чистая функция
// «данные → HTML-строка» с классом .ui-<имя> из ui_kit.css. Экран собирает
// разметку из этих функций и не пишет style="…" руками: так все новые экраны
// выглядят одинаково, а правка вида делается в одном месте.
//
// Правила (docs/DESIGN_SYSTEM.md):
//   • текст из данных ВСЕГДА проходит через UI.esc — имена приходят из
//     Telegram и от пользователя;
//   • обработчик передаётся именем глобальной функции и аргументами-числами
//     или ключами, а не строкой кода из данных;
//   • новый компонент сначала сюда, потом на экран.
//
// Файл — классический скрипт, как остальные screens/*.js: грузится после
// основного блока index.html и делит с ним глобальную область.
'use strict';

const UI = (() => {
  function uiEsc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  // Атрибут onclick из имени функции и простых аргументов (числа и ключи
  // [a-z0-9_-]). Всё остальное отбрасывается: код из данных не исполняем.
  function call(fn, ...args) {
    if (!/^[A-Za-z_$][\w$]*$/.test(String(fn || ''))) return '';
    const safe = args.map(a => (typeof a === 'number' && isFinite(a)) ? String(a)
      : (/^[a-z0-9_-]{1,40}$/i.test(String(a)) ? "'" + a + "'" : 'null'));
    return uiEsc(fn + '(' + safe.join(',') + ')');
  }
  function uiNum(n) {
    if (n === null || n === undefined || n === '') return '—';
    const v = Number(n);
    if (!isFinite(v)) return '—';
    return Math.round(v).toLocaleString('ru-RU');
  }
  function block(title, bodyHtml, link) {
    const l = link ? `<span class="ui-link" onclick="${call(link.fn, ...(link.args || []))}">${uiEsc(link.label)}</span>` : '';
    return `<div class="ui-block"><div class="ui-block-hdr"><div class="ui-block-title">${uiEsc(title)}</div>${l}</div>${bodyHtml}</div>`;
  }
  function resourceFold(title, hint, bodyHtml, expanded = false) {
    return `<details class="ui-resource-fold"${expanded ? ' open' : ''}>
      <summary><span class="ui-resource-title">${uiEsc(title)}</span>
        <span class="ui-resource-hint">${uiEsc(hint)}</span></summary>
      <div class="ui-resource-body">${bodyHtml}</div>
    </details>`;
  }
  function group(title, bodyHtml, link) {
    const l = link ? `<span class="ui-link" onclick="${call(link.fn, ...(link.args || []))}">${uiEsc(link.label)}</span>` : '';
    return `<div class="ui-group"><div class="ui-group-hdr"><div class="ui-group-title">${uiEsc(title)}</div>${l}</div><div class="ui-group-body">${bodyHtml}</div></div>`;
  }
  // value === null → «нет данных»: ноль и отсутствие данных — разные ответы.
  function stat({ ico, label, value, delta, sub, fn, args }) {
    // Не число и не строка — это не значение, а объект или массив, и на
    // экране он печатался как «[object Object]». Для владельца это не
    // «нет данных», а поломка: плитка «Узлы» так показывала
    // «[object Object],[object Object]». Считаем такое отсутствием данных.
    const empty = value === null || value === undefined
      || (typeof value !== 'string' && typeof value !== 'number');
    let d = '';
    if (!empty && delta !== null && delta !== undefined && isFinite(delta)) {
      d = `<span class="${delta >= 0 ? 'ui-up' : 'ui-down'}" title="к прошлому периоду той же длины">${delta >= 0 ? '▲' : '▼'} ${Math.abs(delta)}%</span>`;
    }
    const oc = fn ? ` onclick="${call(fn, ...(args || []))}" role="button" tabindex="0"` : '';
    return `<div class="ui-stat"${oc}>` +
      `<div class="ui-stat-lbl">${ico ? `<span>${uiEsc(ico)}</span>` : ''}${uiEsc(label)}</div>` +
      `<div class="ui-stat-val${empty ? ' is-empty' : ''}">${empty ? 'нет данных' : uiEsc(value)}</div>` +
      `<div class="ui-stat-sub">${[d, uiEsc(sub || '')].filter(Boolean).join(' · ')}</div></div>`;
  }
  function stats(items) { return `<div class="ui-stats">${items.map(stat).join('')}</div>`; }
  // Карточка «требует внимания». Кнопку рисует экран (у него свой обработчик),
  // сюда приходит готовая разметка кнопки или ничего.
  function alert({ severity, title, detail, buttonHtml }) {
    const sev = ['high', 'medium'].includes(severity) ? ' is-' + severity : '';
    return `<div class="ui-alert${sev}"><div class="ui-alert-body">` +
      `<div class="ui-alert-title">${uiEsc(title)}</div>` +
      (detail ? `<div class="ui-alert-detail">${uiEsc(detail)}</div>` : '') +
      (buttonHtml || '') + `</div></div>`;
  }
  function button(label, fn, ...args) {
    return `<span class="ui-btn" role="button" tabindex="0" onclick="${call(fn, ...args)}">${uiEsc(label)}</span>`;
  }
  function sectionTile({ key, ico, title, desc }) {
    return `<div class="ui-section" role="button" tabindex="0" onclick="${call('openSection', key)}">` +
      `<div class="ui-section-ico">${uiEsc(ico)}</div><div class="ui-section-title">${uiEsc(title)}</div>` +
      (desc ? `<div class="ui-section-desc">${uiEsc(desc)}</div>` : '') + `</div>`;
  }
  function sections(items) { return `<div class="ui-sections">${items.map(sectionTile).join('')}</div>`; }
  function ok(text) { return `<div class="ui-ok"><span>✅</span><span>${uiEsc(text)}</span></div>`; }
  function uiEmpty(text) { return `<div class="ui-empty">${uiEsc(text)}</div>`; }
  // Переключатель из 2–4 вариантов (период, режим показа): активный подсвечен
  // и помечен aria-pressed, нажатие зовёт fn(value). Кнопки по 32px — пальцем
  // попадают и на телефоне.
  function segmented(options, active, fn) {
    return `<div class="ui-seg" role="group">` + options.map(o =>
      `<button type="button" class="ui-seg-btn${o.value === active ? ' on' : ''}" aria-pressed="${o.value === active}" ` +
      `onclick="${call(fn, o.value)}">${uiEsc(o.label)}</button>`).join('') + `</div>`;
  }
  // Догрузка списка — ОДНА дверь на все экраны.
  //
  // Почти каждый список мини-аппа просил у сервера первые 30–100 строк и
  // рисовал их без единого слова о том, что строк больше: «показано 30» и
  // «всего 30» выглядят на экране одинаково, и владелец считал, что у него
  // тридцать ботов. Поэтому подпись здесь обязательная, а кнопка — только
  // когда звать есть куда.
  //
  // total === null означает «сервер не сказал сколько всего»: тогда честно
  // пишем только показанное, а кнопку рисуем, пока последняя страница пришла
  // полной (экран передаёт maybeMore).
  function more({ shown, total, fn, maybeMore, allLabel }) {
    const s = Number(shown) || 0;
    const t = (total === null || total === undefined || !isFinite(Number(total)))
      ? null : Number(total);
    const hasMore = t === null ? !!maybeMore : s < t;
    if (!hasMore) {
      if (!s) return '';
      return `<div class="ui-more"><div class="ui-more-note">${uiEsc(allLabel || 'Показано всё')}: ${uiNum(s)}</div></div>`;
    }
    const note = t === null ? `Показано ${uiNum(s)}` : `Показано ${uiNum(s)} из ${uiNum(t)}`;
    return `<div class="ui-more"><div class="ui-more-note">${note}</div>` +
      // Через общий охранник: второе нажатие до ответа просило ту же страницу
      // с тем же смещением и дописывало её второй раз (разбор — у uxMoreGuard).
      (fn ? `<button type="button" class="ui-more-btn" onclick="uxMoreGuard(this,()=>(${call(fn)}))">Загрузить ещё</button>` : '') +
      `</div>`;
  }
  function skeleton(n) { return `<div class="ui-stats">${'<div class="ui-skel"></div>'.repeat(n || 4)}</div>`; }
  // Внутренние имена с префиксом ui*: function esc/num уже объявлены в
  // index.html, и одноимённые объявления ловит test_miniapp_no_dup_functions.
  return { resourceFold, esc: uiEsc, call, num: uiNum, block, group, stat, stats, alert, button, sectionTile, sections, ok,
           empty: uiEmpty, skeleton, segmented, more };
})();
