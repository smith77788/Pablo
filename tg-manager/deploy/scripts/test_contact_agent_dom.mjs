import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';

// Запуск из корня tg-manager; приложение и внешние ресурсы не загружаются.
const root = process.cwd();
const {chromiumOf, LAUNCH} = await import(pathToFileURL(path.join(root, 'deploy/scripts/_chrome.mjs')).href);
const chromium = await chromiumOf();
const browser = await chromium.launch({...LAUNCH, args:[...(LAUNCH.args || []), '--no-sandbox']});
try {
  const page = await browser.newPage();
  await page.route(/^https?:\/\//, route => route.abort());
  await page.setContent('<div id="aiChat"></div>');
  const html = fs.readFileSync(path.join(root, 'mini_app/index.html'), 'utf8');
  const start = html.indexOf('function appendAiMsg(role, text) {');
  const end = html.indexOf('let AI_ACTIVE_RUN = null;', start);
  assert.ok(start >= 0 && end > start, 'Не найдены точные границы функций чата');
  await page.addScriptTag({content: `
    window.openedContacts = [];
    function openContactDetail(id) { window.openedContacts.push(id); }
    function esc(text) {
      const node = document.createElement('div');
      node.textContent = String(text);
      return node.innerHTML;
    }
    ${html.slice(start, end)}
  `});
  const result = await page.evaluate(() => {
    const id = '\" onclick=alert(1)';
    const name = '<img src=x onerror=alert(1)>';
    appendAiContacts([{id, name}]);
    const first = document.querySelector('#aiChat button');
    first.click();
    appendAiMsg('user', 'Следующий запрос <script>alert(1)</script>');
    appendAiMsg('assistant', 'Следующий ответ');
    const current = document.querySelector('#aiChat button');
    current.click();
    return {
      sameNode: first === current,
      opened: window.openedContacts,
      text: current.textContent,
      images: document.querySelectorAll('#aiChat img').length,
      scripts: document.querySelectorAll('#aiChat script').length,
    };
  });
  assert.equal(result.sameNode, true, 'Добавление сообщения пересоздало кнопку контакта');
  assert.deepEqual(result.opened, ['\" onclick=alert(1)', '\" onclick=alert(1)'], 'Обработчик карточки потерян после нового сообщения');
  assert.equal(result.text, '<img src=x onerror=alert(1)>');
  assert.equal(result.images, 0);
  assert.equal(result.scripts, 0);
  console.log('Проверено: кнопка контакта сохраняет DOM-узел, обработчик и экранирование после новых сообщений.');
} finally {
  await browser.close();
}
