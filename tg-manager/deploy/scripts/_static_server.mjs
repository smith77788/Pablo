// Крошечный статик-сервер для браузерных проверок.
//
// Страницу приложения НЕЛЬЗЯ открывать как file://: динамический `import()`
// под file:// отказывает по CORS, и экран с ленивым куском выглядит сломанным
// не по своей вине (а если такой кусок молча не грузится — проверка измеряет
// пустоту и зовёт её чистой). Боевой сервер отдаёт приложение по HTTP, значит
// и проверка обязана. Отдаём ровно каталог mini_app/, адрес /miniapp/… тоже
// понимаем: так приложение отдаётся в бою.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';

const TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon',
  '.woff2': 'font/woff2'};

export async function startStaticServer(dir) {
  const root = path.resolve(dir);
  const server = http.createServer((req, res) => {
    let name = decodeURIComponent(new URL(req.url, 'http://x').pathname)
      .replace(/^\/+/, '') || 'index.html';
    if (name === 'miniapp' || name === 'miniapp/') name = 'index.html';
    if (name.startsWith('miniapp/')) name = name.slice('miniapp/'.length);
    const file = path.resolve(root, name);
    if (!file.startsWith(root + path.sep) && file !== root) {
      res.writeHead(403); res.end(); return;
    }
    fs.readFile(file, (err, body) => {
      if (err) { res.writeHead(404); res.end(); return; }
      res.writeHead(200, {'Content-Type': TYPES[path.extname(file)]
        || 'application/octet-stream'});
      res.end(body);
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  return {
    origin: `http://127.0.0.1:${server.address().port}`,
    close: () => new Promise(resolve => server.close(resolve)),
  };
}
