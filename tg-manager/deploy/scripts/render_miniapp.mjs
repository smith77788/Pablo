/**
 * Render the Telegram mini-app (mini_app/index.html) headlessly for visual/layout
 * verification — the project previously had NO way to render it (CLAUDE.md:
 * «в песочнице нет рендера Telegram-мини-аппа»), so UI bugs (clipping, dead
 * screens) shipped unverified. This stubs window.Telegram.WebApp + fetch and
 * screenshots any screen at a mobile viewport, and reports clipped content.
 *
 * Usage:
 *   node deploy/scripts/render_miniapp.mjs [screenTab] [outDir]
 *       screenTab: home|accounts|bots|broadcasts|more  (default: home)
 *   node deploy/scripts/render_miniapp.mjs sweep <файл-со-списком-функций>
 *       Открывает ПО ОЧЕРЕДИ каждый экран из списка (по одной open-функции на
 *       строку) и отчитывается об ошибках JS и обрезанном содержимом. Список
 *       строится из исходника; экранов, открываемых без аргументов, — 114, а
 *       вкладок, которые умел проверять прежний режим, — 5.
 *
 * ПРО МЕРКУ ОБРЕЗКИ — это главное здесь. Прежняя проверка сравнивала
 * `document.documentElement.scrollWidth` с `window.innerWidth` и была
 * СТРУКТУРНО ПУСТОЙ: в этом приложении `html,body{overflow:hidden}` и
 * `.screen{overflow-x:hidden}`, поэтому scrollWidth не может превысить
 * innerWidth НИКОГДА. Строка «h-overflow: OK» печаталась всегда, на любом
 * экране и при любой вёрстке.
 *
 * И беда тут другой формы: слишком широкое содержимое не прокручивается, а
 * ОБРЕЗАЕТСЯ — владелец просто не видит правую часть кнопки или числа.
 * Поэтому мерится правый край самих элементов внутри показанного экрана.
 * Элементы внутри предка с `overflow-x:auto|scroll` не считаются: полоса
 * чипов прокручивается сама, её содержимое за краем доступно, а не потеряно
 * (без этого исключения мерка давала шесть ложных находок на полосах чипов).
 *
 * Каждый запуск печатает САМОПРОВЕРКУ: в показанный экран подставляется
 * заведомо широкий элемент, и мерка обязана его назвать. Без этой строки
 * «обрезки нет» не значит ничего — ровно так прежняя проверка и молчала.
 *
 * Requires Playwright + a Chromium build. Resolves both from common locations;
 * override with PLAYWRIGHT_JS and CHROME_BIN env vars.
 */
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
const path = require('path');
const fs = require('fs');

const { LAUNCH: _LAUNCH, chromiumOf } = await import('./_chrome.mjs');
const chromium = await chromiumOf();

const arg1 = process.argv[2] || 'home';
const sweepMode = arg1 === 'sweep';
const tab = sweepMode ? 'home' : arg1;
const outDir = sweepMode ? '.' : (process.argv[3] || '.');
const sweepList = sweepMode ? (process.argv[3] || '') : '';

// Путь к Chromium и к Playwright — из общего ./_chrome.mjs: пятая копия
// списка путей жила здесь.
const browser = await chromium.launch(_LAUNCH);
// Ширина окна — главный множитель обрезки, и 390 (iPhone 14) её почти не
// вызывает. Узкие телефоны в ходу: 320 — iPhone SE первого поколения и
// недорогие Android. MINIAPP_WIDTH позволяет прогнать обход по обеим.
const VW = Number(process.env.MINIAPP_WIDTH) || 390;
// Высота окна — второй множитель обрезки, и 844 (iPhone 14) её почти не
// вызывает. Настоящая низкая высота в ходу постоянно: у мини-аппа Telegram
// при открытой клавиатуре окно ужимается примерно вдвое, и прибитая к низу
// полоса закрывает как раз то поле, в которое печатают. MINIAPP_HEIGHT
// позволяет прогнать весь обход на такой высоте — мерки менять не надо.
const VH = Number(process.env.MINIAPP_HEIGHT) || 844;
const ctx = await browser.newContext({ viewport: { width: VW, height: VH }, deviceScaleFactor: sweepMode ? 1 : 2 });
// Локальный eval не должен обращаться к внешним сервисам даже через img/script.
let localOrigin = process.env.MINIAPP_LOCAL_ORIGIN || '';
if (localOrigin && !/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(localOrigin)) {
  throw new Error('MINIAPP_LOCAL_ORIGIN должен быть loopback HTTP origin');
}
// Восемнадцать модулей приложение грузит ПО АБСОЛЮТНОМУ пути
// (`import('/miniapp/planner_agenda.js')`), и под `file://` такой путь ведёт в
// корень файловой системы: импорт отказывает, экран уходит в общую ошибку, а
// обход сообщает «ОТВЕТИЛ ОШИБКОЙ» про приложение, которое в проде работает.
// Так молчали планировщик, облако, строитель сетей и лента уведомлений. Поэтому
// обход сам поднимает статику на loopback и открывает приложение по http —
// ровно как его открывает Телеграм. Отдаём и `/`, и `/miniapp/`: первым грузится
// страница, вторым — её модули.
let autoServer = null;
if (!localOrigin) {
  const http = require('http');
  const MIME = { '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8', '.html': 'text/html; charset=utf-8',
    '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml',
    '.png': 'image/png', '.jpg': 'image/jpeg', '.ico': 'image/x-icon', '.woff2': 'font/woff2' };
  const dir = path.resolve(process.cwd(), 'mini_app');
  autoServer = http.createServer((req, res) => {
    let p = decodeURIComponent(String(req.url || '/').split('?')[0]);
    if (p === '/') p = '/index.html';
    if (p.startsWith('/miniapp/')) p = p.slice('/miniapp'.length);
    const f = path.resolve(dir, '.' + p);
    // Наружу из `mini_app` не отдаём ничего: путь приходит из страницы.
    if (f !== dir && !f.startsWith(dir + path.sep)) { res.writeHead(403); res.end(); return; }
    fs.readFile(f, (e, b) => {
      if (e) { res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' }); res.end('нет файла'); return; }
      res.writeHead(200, { 'content-type': MIME[path.extname(f)] || 'application/octet-stream' });
      res.end(b);
    });
  });
  await new Promise((ok, bad) => { autoServer.once('error', bad); autoServer.listen(0, '127.0.0.1', ok); });
  localOrigin = 'http://127.0.0.1:' + autoServer.address().port;
}
await ctx.route(/^https?:\/\//, route => {
  if (localOrigin && new URL(route.request().url()).origin === localOrigin) {
    return route.continue();
  }
  return route.abort();
});
const page = await ctx.newPage();
// MINIAPP_THEME=light|dark — какой темой «клиента Telegram» открыть приложение.
// Приложение красится по WebApp.colorScheme и themeParams, поэтому заглушка
// отдаёт стандартные цвета Telegram для выбранной схемы. Без переменной —
// пустые themeParams и тёмная схема, как раньше.
await page.addInitScript((t) => { window.__RENDER_THEME = t; }, process.env.MINIAPP_THEME || '');
// Приложение, не найдя SDK Телеграма, один раз подтягивает его с telegram.org и
// на `onload` делает `location.reload()` (mini_app/index.html, ~90). В обходе
// это срывало весь прогон на случайном экране: страница перезагружалась в
// середине `page.evaluate`, и Playwright падал с «Resulting promise was garbage
// collected» — ни отчёта, ни охвата, причём через раз. Метку попытки ставим
// заранее: приложение видит, что ретрай уже был, и скрипт не подключает.
// addInitScript выполняется до скриптов страницы на КАЖДОЙ навигации, поэтому
// метка есть и после любой перезагрузки.
await page.addInitScript(() => {
  try { sessionStorage.setItem('__sdk_cdn_try', '1'); } catch (_) {}
});
// Одной метки мало, и это выяснилось обходом: ветка «ретрай уже был» СНИМАЕТ
// метку (`sessionStorage.removeItem(RK)`), так что после первой загрузки она
// пропадает — и любая следующая навигация снова тянет скрипт с telegram.org,
// снова зовёт `location.reload()` и снова рвёт `page.evaluate` на случайном
// экране (в прогоне 06.11.2026 — `openShieldCheck`). Поэтому запрос к CDN
// отменяем совсем: `onload` не наступает, перезагрузки нет. Обход проверяет
// приложение, а не доступность telegram.org, и локальная копия SDK в
// репозитории есть (mini_app/telegram-web-app.js).
// Своё окно ввода приложения (`askPrompt`) ждёт нажатия «ОК» и без него не
// возвращается НИКОГДА: функция за ним выглядела как «НЕ ВЕРНУЛАСЬ за 15 с»
// (в прогоне 25.12.2026 — `saveCurrentSegment`), то есть мерка обвиняла экран
// в вечном спиннере, которого у живого человека нет. Диалоги Telegram уже
// отвечают заглушкой; это — то же самое для окна, нарисованного самим
// приложением: ждём появления поля, подставляем значение и жмём «ОК».
// Нажимаем именно кнопку, а не подменяем askPrompt: подмена проверяла бы
// мерку, а не приложение — нажатие проходит тот же путь, что у человека.
await page.addInitScript(() => {
  const NAME = 'Проба обхода';
  const press = () => {
    const field = document.getElementById('_apf');
    const ok = document.getElementById('_apo');
    if (!field || !ok) return;
    if (!field.value) field.value = NAME;
    window.__askPromptAnswered = (window.__askPromptAnswered || 0) + 1;
    ok.click();
  };
  const start = () => {
    try {
      new MutationObserver(press).observe(document.body, {childList: true, subtree: true});
      press();
    } catch (_) {}
  };
  if (document.body) start();
  else document.addEventListener('DOMContentLoaded', start, {once: true});
});
await page.route('**://telegram.org/**', (route) => route.abort());
await page.route('**://*.telegram.org/**', (route) => route.abort());
await page.addInitScript((mode) => {
  const fat = mode === 'fat';
  const TH = window.__RENDER_THEME;
  const TP = TH === 'light'
    ? { bg_color:'#ffffff', secondary_bg_color:'#efeff4', text_color:'#000000', hint_color:'#8e8e93', link_color:'#2481cc', button_color:'#2481cc', button_text_color:'#ffffff', accent_text_color:'#2481cc', destructive_text_color:'#e53935', header_bg_color:'#ffffff', section_bg_color:'#ffffff' }
    : TH === 'dark'
    ? { bg_color:'#17212b', secondary_bg_color:'#232e3c', text_color:'#f5f5f5', hint_color:'#708499', link_color:'#6ab3f3', button_color:'#5288c1', button_text_color:'#ffffff', accent_text_color:'#6ab2f2', destructive_text_color:'#ec3942', header_bg_color:'#17212b', section_bg_color:'#17212b' }
    : {};
  // Заглушку надо ДЕРЖАТЬ, а не просто поставить. Рядом с index.html лежит
  // настоящий telegram-web-app.js, он грузится и делает `window.Telegram = {...}`,
  // затем `window.Telegram.WebApp = ...` — то есть затирает заглушку, и
  // initData становится пустой. Приложение уходит в ветку связывания
  // устройства, поверх всего встаёт оверлей ввода кода, boot() до конца не
  // доходит: любой снимок — это фотография окна входа, а не приложения.
  // Поэтому и `Telegram`, и `Telegram.WebApp` отдаются через getter с
  // глотающим setter: присваивание SDK молча проходит и ничего не меняет
  // (бросать нельзя — упадёт сам SDK, а с ним и загрузка страницы).
  const WA = { ready(){}, expand(){}, initData:'stub-init-data', initDataUnsafe:{ user:{ id:1, first_name:'Test' } }, colorScheme: TH === 'light' ? 'light' : 'dark', themeParams: TP, MainButton:{show(){},hide(){},setText(){},onClick(){}}, BackButton:{show(){},hide(){},onClick(){}}, HapticFeedback:{impactOccurred(){},notificationOccurred(){}}, onEvent(){}, offEvent(){}, openTelegramLink(){}, showAlert(_t, cb){ if (typeof cb === 'function') cb(); }, showConfirm(_t, cb){ if (typeof cb === 'function') cb(true); }, showPopup(_p, cb){ if (typeof cb === 'function') cb('ok'); }, close(){}, setHeaderColor(){}, setBackgroundColor(){} };
  const TGSTUB = {};
  Object.defineProperty(TGSTUB, 'WebApp', { get: () => WA, set: () => {}, configurable: true });
  Object.defineProperty(window, 'Telegram', { get: () => TGSTUB, set: () => {}, configurable: true });
  const ok = (o) => new Response(JSON.stringify(o), { status: 200, headers: { 'Content-Type': 'application/json' } });
  const EMPTY = { ok:true, token:'stub-token', accounts:[], bots:[], channels:[], keywords:[], alerts:[], suggestions:[], bot_suggestions:[], rows:[], items:[], stats:{}, total:0, count:0, presets:[], recent:[], history:[], top_channels:[], recent_activity:[], by_stage:[] };
  if (mode === 'fail' || mode === 'fail-en') {
    // Третий режим: бэкенд отвечает пятисоткой на всё, кроме входа. Вход
    // оставлен рабочим намеренно — иначе поверх всего встанет окно входа, и
    // проверяться будет оно одно, а не поведение экранов при сбое.
    // Пятый режим (fail-en): тело ошибки ПО-АНГЛИЙСКИ — ровно то, что отдаёт
    // Telethon/asyncpg, если текст пройдёт мимо `_owner_ru` на сервере.
    // Владелец по-английски не читает, и единственное место, где видно, дошла
    // ли такая фраза до ЭКРАНА, — обход. Статическая проверка разметки этого
    // не покажет: текст приходит в ответе, а не лежит в вёрстке.
    const errBody = mode === 'fail-en'
      ? { error: 'Chat admin privileges are required to do that' }
      : { error: 'Внутренняя ошибка' };
    // Счётчик отданных пятисоток. Нужен, чтобы отличить экран, который СБОЙ
    // СКРЫЛ, от экрана, который к серверу вовсе не обращался (форма,
    // инструкция, локальный расчёт): требовать разметку ошибки от второго —
    // ложная находка, а ложная находка в такой мерке дороже пропущенной.
    window.__failServed = 0;
    // И ОТДЕЛЬНО — по открывашке, при которой запрос НАЧАЛСЯ. Общий счётчик
    // отвечает на вопрос «сколько пятисоток отдано странице», а находка
    // спрашивает другое: «скрыл ли сбой ЭТОТ экран». Запрос, начатый прошлой
    // открывашкой, доезжает уже на следующем экране, и общий счётчик вешал
    // чужую пятисотку на него: находка «СБОЙ СКРЫТ» переезжала с экрана на
    // экран от прогона к прогону (openComplaints, openBotWebhook,
    // igNewWebhook, nrOpenAssets) без единой правки в приложении — верный
    // признак, что мерка отчитывалась о своём тайминге. Паузы перед обнулением
    // не хватает: запрос живёт дольше любой разумной паузы. Метка ставится в
    // момент ВЫЗОВА fetch, то есть тем кодом, который и будет разбирать ответ.
    window.__failByFn = {};
    // И адреса: без них находка «СБОЙ СКРЫТ» недоказуема. Экран
    // `s-uchcleanup` — чистая форма, к серверу при открытии не обращается
    // вовсе, а пятисотки ему приписывались: запрос запускал ЧУЖОЙ таймер,
    // оставшийся от прошлого экрана, и метка по открывашке его не отсекает —
    // он действительно НАЧАЛСЯ в это окно. Отличить своё от чужого можно
    // только по адресу, поэтому он идёт в находку.
    window.__failUrls = {};
    const boom = (url) => {
      window.__failServed = (window.__failServed || 0) + 1;
      const who = window.__sweepFn || '(вне обхода)';
      window.__failByFn[who] = (window.__failByFn[who] || 0) + 1;
      (window.__failUrls[who] = window.__failUrls[who] || []).push(
        String(url).replace(/^https?:\/\/[^/]+/, '').slice(0, 120));
      return new Response(JSON.stringify(errBody),
        { status: 500, headers: { 'Content-Type': 'application/json' } });
    };
    window.fetch = async (u) => {
      const url = String(u || '');
      if (url.indexOf('/auth') >= 0 || url.indexOf('/config') >= 0) return ok(EMPTY);
      return boom(url);
    };
    return;
  }
  if (!fat) { window.fetch = async () => ok(EMPTY); return; }
  // «Толстые» данные: длинные строки — главная причина обрезки по ширине.
  // Пустой ответ проверяет только пустые состояния экранов.
  const LONG = 'Канал про автоматизацию и продвижение в Телеграме без границ';
  const row = (i) => ({
    id: i, acc_id: i, bot_id: i, channel_id: -1000000000000 - i, user_id: 1000 + i,
    contact_id: i, keyword_id: i, op_id: i, rental_id: i, offering_id: i,
    name: LONG, title: LONG, label: LONG, first_name: LONG, last_name: LONG,
    username: 'очень_длинный_псевдоним_пользователя_' + i, phone: '+7999000' + i,
    text: LONG + ' ' + LONG, message_text: LONG, note: LONG, reason: LONG,
    status: 'active', phase: 'warming', state: 'running', kind: 'note',
    created_at: '2026-10-30T04:00:00Z', updated_at: '2026-10-30T04:00:00Z',
    finished_at: '2026-10-30T04:00:00Z', checked_at: '2026-10-30T04:00:00Z',
    started_at: '2026-10-30T04:00:00Z', next_send_at: '2026-10-30T04:00:00Z',
    count: 1234567, total: 1234567, value: 1234567, price: 1234567,
    position: 7, prev_position: 12, pos: 7, prev_pos: 12, trust_score: 88,
    is_active: true, enabled: true, has_session: true, ok: true,
    action: 'Проверка аккаунтов и очистка мёртвых разом',
  });
  const ROWS = Array.from({ length: 25 }, (_, i) => row(i + 1));
  const ARRAY_KEYS = ['accounts','bots','channels','keywords','alerts','suggestions',
    'bot_suggestions','rows','items','presets','recent','history','top_channels',
    'recent_activity','by_stage','orders','files','contacts','groups','links',
    'proxies','personas','experiments','workflows','nodes','edges','deals',
    'templates','segments','warnings','people','operations','ops','sessions',
    'members','devices','plans','rules','tags','meshes','targets','variants',
    'steps','funnels','subscribers','logs','events','reminders','duplicates',
    'conflicts','networks','instances','ecosystems','gifts','stars','strikes',
    'users','posts',
    // Добавлено 06.11.2026: эти экраны обход считал «спокойно пустыми» — то
    // есть не мерил вовсе, а пустота была его собственной. Все четыре ключа
    // на всех своих маршрутах — СПИСКИ записей (services/mini_app_accounts.py:
    // dialogs; mini_app_bots.py и mini_app_presence.py: profiles;
    // mini_app_api.py: campaigns; mini_app_networks.py: pairs).
    'dialogs','campaigns','profiles','pairs',
    // Та же причина, второй заход: расписания (mini_app_bots.py),
    // рассылки (mini_app_broadcast.py), жалобы (mini_app_admin.py и
    // mini_app_api.py), команды бота (mini_app_bots.py), разбивка
    // кампании по аккаунтам и верхние ошибки (mini_app_dm.py) — везде
    // списки записей.
    'schedules','broadcasts','reports','commands','by_account','top_errors'];
  const __respond = async (u) => {
    const url = String(u || '');
    const o = { ok:true, token:'stub-token', total: 1234567, count: 1234567, stats: {}, page: { limit: 25, offset: 0, has_more: true } };
    for (const k of ARRAY_KEYS) o[k] = ROWS;
    // `warnings` у бэкенда — список СТРОК (services/mini_app_fleet.py), а не
    // записей, и экран печатает их через esc(). Общий список записей давал там
    // «[object Object]» — находку, которой в приложении нет.
    o.warnings = [LONG + '. Проверьте нагрузку на аккаунты.',
                  'Часть прокси не отвечает — операции будут падать.'];
    // Форма берётся по адресу, а не одна на всех. Список операций читает
    // `i.action` как СТРОКУ, а чеклист активации — `s.action.kind` без всякой
    // проверки: одной плоской строкой обе формы не удовлетворить, и заглушка
    // неизбежно ломала одно из двух. Сломанное место уходило в отчёт ошибкой
    // JS, которой в приложении нет (бэкенд отдаёт обе формы правильно, см.
    // services/onboarding.py), а выдуманная находка в следующий раз
    // закрывается списком исключений — и дыра оказывается там, где её не было.
    // Одно и то же имя поля на разных адресах значит разное. `proxies` на
    // `/transport` — ЧИСЛО прокси (services/mini_app_api.py: transport_get),
    // а на экране прокси — список записей; `accounts`, `channels`, `bots` на
    // `/topology` — счётчики (services/mini_app_parser.py:
    // topology_overview), а в списках — записи. Заглушка, раздающая одну
    // форму по имени поля, печатала на этих двух экранах
    // «[object Object],[object Object]» — подсказку о беде, которой в
    // приложении нет. Подсказка, которую нельзя закрыть, со временем
    // перестаёт читаться вся целиком, и настоящая уходит вместе с ней.
    if (url.indexOf('/transport') >= 0) {
      o.proxies = 12; o.accounts_with_proxy = 34;
    }
    if (url.indexOf('/topology') >= 0 && url.indexOf('/topology/') < 0) {
      o.accounts = 25; o.channels = 14; o.bots = 7;
      o.channel_links = 31; o.bot_users_total = 1234567;
    }
    // Экран рефералов рисует копирование кода, ссылку и «Поделиться» ТОЛЬКО
    // при `ref_code` (index.html: openReferral). Без него у экрана не
    // остаётся ни одного действия — и мерка действий объявила бы мёртвым
    // экран, который просто не накормлен. Отчёт, зовущий на работу, которой
    // нет, — та же ложь, что пропущенная беда.
    // Пост открывается по `link`, а подпись к нему берётся из `body` и
    // `channel_title` (index.html: openVaPosts). Общая запись этих полей не
    // знает, и экран оставался без единого действия — «не накормлен», а не
    // мёртв.
    if (url.indexOf('/va/posts') >= 0) {
      o.posts = ROWS.slice(0, 10).map((r, i) => ({
        ...r, body: LONG + ' ' + LONG, channel_title: LONG, pillar: 'польза',
        published_at: '2026-10-30T04:00:00Z',
        link: 'https://t.me/c/1234567890/' + (i + 1), is_private: false,
      }));
    }
    // Двери ДВЕ, и формы у них разные: `/referral` отдаёт `code` и
    // `total_referrals` (mini_app_api.referral), `/referral/detail` —
    // `ref_code`, `ref_link`, `referral_count` и прочее
    // (referral_overview_detail). Пока ветка искала подстроку '/referral',
    // обе получали форму второй: строка настроек читала `d.code`, не
    // находила его и писала «Получить реферальный код», а окно по нажатию
    // не открывалось вовсе — проверять там было нечего, и мерки окон молча
    // осматривали пустую коробку.
    // Сообщество (конструктор): экран читает `d.community.config.sections`
    // и сразу же `CB.com.title`, поэтому без своей ветки он падал в «не
    // накормлен заглушкой» — действия в коде есть, на экране ни одного.
    // Адрес ровно `/cb/community/<id>`: у того же экрана десятки вложенных
    // путей (`/analytics`, `/ai`, `/brain`), и они сюда попадать не должны.
    if (/\/cb\/community\/\d+$/.test(url)) {
      // Свой разбор id, а не общий `uid`: тот объявлен НИЖЕ по файлу, и
      // обращение к нему отсюда даёт ReferenceError во временной мёртвой
      // зоне. Заглушка при этом не отвечает ошибкой, а падает целиком —
      // экран показывает «Нет соединения с сервером», и выглядит это как
      // беда приложения, а не как опечатка в заглушке.
      const cbId = Number((String(url).match(/\/(\d+)$/) || [])[1] || 1);
      const sec = (k, emoji, title) => ({ key: k, emoji, title, enabled: true,
        kind: 'forum', purpose: LONG, rules: LONG, lang: 'ru' });
      o.community = {
        id: cbId, key: 'club', title: LONG, status: 'live',
        tg_chat_id: -1001234567890, kind: 'club',
        chat_info: { title: LONG, username: 'my_community_chat', members: 1240,
                     problems: [] },
        last_result: { done: 7, failed: 0, claimed: 1 },
        last_deploy_at: '2026-12-10T10:00:00Z',
        created_at: '2026-10-01T10:00:00Z', updated_at: '2026-12-10T10:00:00Z',
        ai_settings: { enabled: true, tone: 'friendly', autopost: false },
        threads: { welcome: 2, rules: 3, market: 4 },
        links: { welcome: 'https://t.me/my_community_chat/2' },
        config: { lang: 'ru', title: LONG, kind: 'club', sections: [
          sec('welcome', '👋', 'Знакомство'), sec('rules', '📜', LONG),
          sec('market', '🛒', 'Барахолка'), sec('help', '🆘', 'Помощь'),
        ] },
      };
      o.ledger_stats = { done: 7, failed: 0, claimed: 1 };
      o.permission_labels = { can_send_messages: 'Писать сообщения',
        can_send_photos: 'Отправлять фото', can_invite_users: 'Приглашать' };
      o.langs = [
        { code: 'ru', flag: '🇷🇺', label: 'Русский', native: 'Русский',
          purpose: LONG, section_rules: LONG },
        { code: 'en', flag: '🇬🇧', label: 'Английский', native: 'English',
          purpose: LONG, section_rules: LONG },
      ];
    }
    // Доска сделок: карточка с `contact_id` НЕ в форме uuid отбрасывается
    // молча (`_dkCard`: `if (!DK_UUID.test(c.contact_id)) return '';`).
    // Заглушка отвечала строками с `id: 1`, поэтому колонки рисовались, а
    // карточек в них не было ни одной: главное содержимое экрана не видела
    // ни одна мерка, и окно карточки сделки оставалось пустым, потому что
    // `dkOpenCard` ищет карточку в загруженной доске.
    if (/\/crm\/board(\?|$)/.test(url)) {
      const UU = (i) => '00000000-0000-4000-8000-00000000000' + i;
      const stages = [['lead', 'Лид'], ['contact', 'Контакт'],
                      ['proposal', 'Предложение'], ['negotiation', 'Переговоры'],
                      ['won', 'Выиграна'], ['lost', 'Проиграна']];
      o.columns = stages.map(([stage, label], k) => ({
        stage, label, count: 2, deal_count: 1,
        by_currency: { RUB: 120000 + k * 1000 }, has_more: k === 0,
        cards: [0, 1].map((n) => ({
          ...row(1), contact_id: UU(k * 2 + n + 1), stage,
          name: n ? LONG : 'Пётр Иванов', company: LONG, username: 'длинный_ник_' + n,
          deal_value: 50000 + n, currency: 'RUB',
          next_reminder_at: n ? '2026-10-29T04:00:00Z' : null,
          next_reminder_text: LONG, last_message_preview: LONG,
          last_interaction_at: '2026-10-30T04:00:00Z',
        })),
        deals: [{ deal_id: k + 1, title: LONG, contact: 'Пётр Иванов',
                  value: 70000, currency: 'RUB', stage,
                  updated_at: '2026-10-30T04:00:00Z' }],
      }));
      o.total = 12; o.deals_total = 6; o.reminders_7d = 3;
      o.per_stage = Object.fromEntries(stages.map(([st], k) => [st, 2 + k]));
    }
    // «Входящие» не было у заглушки вовсе: список получал объект без
    // `threads`, рисовал «Входящих пока нет», а переписка не открывалась
    // НИКОГДА — `openInboxThread(i)` берёт i-ю строку из `_ibRows` и молча
    // возвращается, если её нет. Экран переписки числился в непроверенных
    // пробным вызовом, и мерки его не видели ни разу.
    if (/\/inbox(\?|$)/.test(url)) {
      o.threads = ROWS.slice(0, 6).map((r, i) => ({
        ...r, peer_user_id: 5000 + i, name: i === 2 ? '' : r.first_name,
        username: i === 2 ? '' : r.username,
        waiting: i % 2 === 0, unread: i % 3, last_text: LONG + ' ' + LONG,
        last_at: '2026-10-30T04:00:00Z',
        intent: 'buy', intent_label: 'хочет купить',
        channels: [{ source: i === 1 ? 'relay' : 'listener', label: LONG }],
      }));
      o.waiting = 3; o.total = 6;
    } else if (/\/inbox\/\d+$/.test(url)) {
      o.messages = ROWS.slice(0, 8).map((r, i) => ({
        direction: i % 2 ? 'out' : 'in', text: LONG + ' ' + LONG,
        channel: 'Релей бота', at: '2026-10-30T04:00:00Z',
      }));
      o.truncated = true;
      o.contact_id = '00000000-0000-4000-8000-000000000001';
    }
    // Экран чужих сеансов проверяет КАЖДЫЙ hash на целое число Telegram и
    // отказывается от списка целиком, если хоть один не такой. Общий список
    // ROWS этого не даёт, и экран оставался непромеренным: «ОТВЕТИЛ ОШИБКОЙ»
    // значит, что любая мерка по нему ничего не означает.
    if (/\/sessions(\?|$)/.test(url)) {
      o.ok = true;
      o.can_close = true;
      o.sessions = [
        { hash: '7000000000000000001', device: 'iPhone 14', app: 'Telegram iOS 10.2',
          country: 'Россия', ip: '203.0.113.7', created: '2026-11-02T10:00:00Z',
          active: '2026-12-16T21:40:00Z', trusted: true, official: true },
        { hash: '-7000000000000000002', device: 'Chrome на Windows',
          app: 'Telegram Web 7.4', country: 'Германия', ip: '198.51.100.22',
          created: '2026-12-01T08:15:00Z', active: '2026-12-14T03:12:00Z',
          trusted: false, official: false },
      ];
    }
    if (/\/referral(\?|$)/.test(url)) {
      o.code = 'REF123456';
      o.total_clicks = 42;
      o.total_referrals = 3;
    } else if (url.indexOf('/referral') >= 0) {
      o.ref_code = 'REF123456';
      o.ref_link = 'https://t.me/infragram_bot?start=REF123456';
      o.tier = 'bronze'; o.commission_rate = 20;
      o.referral_count = 3; o.paid_count = 1; o.total_earned = 12.5;
      o.referrals = ROWS.slice(0, 5).map((r, i) => ({ ...r, status: ['paid', 'active', 'pending'][i % 3] }));
    }
    // `/ai/forecast` — число, а не список: `expected_buyers` это сумма
    // вероятностей (services/ai_predict.py, forecast). Заглушка его не давала,
    // и экран прогноза печатал «Ожидаем покупателей за 30 дней: undefined» —
    // подсказку о беде, которой в приложении нет: сервер это поле отдаёт
    // всегда, у `forecast` один возврат. Проверено, что все 45 мест
    // `esc(String(...))` в мини-аппе либо защищены в разметке, либо поле
    // гарантировано сервером; оставить подсказку значило бы приучить себя её
    // не читать, а вместе с ней уйдёт и настоящая.
    // Шаблон виджета — не плоская запись: экран сразу читает `t.fields.map`
    // (screens/widgets.js: _wgRenderFields), без всякой проверки, потому что
    // сервер поля отдаёт всегда (services/bot_widgets.py: templates_public —
    // id, name, desc, fields, votes, packed). Общая запись `fields` не знала,
    // и экран падал с «Cannot read properties of undefined (reading 'map')» —
    // находкой, которой в приложении нет, а заодно печатал «undefined» вместо
    // названий шаблонов.
    // Последние рассылки всем пользователям: экран показывает их строками, и
    // одна из них нарочно ОБОРВАННАЯ (без finished) — это то состояние, ради
    // которого строки и появились, и его вёрстку обход иначе не увидит.
    if (url.indexOf('/admin/broadcast/recent') >= 0) {
      o.broadcasts = [
        { id: 31, admin_id: 1, created_at: new Date(Date.now() - 36e5).toISOString(),
          text: 'Платформа переезжает в субботу с 10:00 до 14:00 по Москве, '
            + 'в это время рассылки и автопостинг будут на паузе',
          recipients: 1842, sent: 1842, failed: 0, finished: true },
        { id: 30, admin_id: 1, created_at: new Date(Date.now() - 864e5).toISOString(),
          text: 'Новые тарифы с первого числа', recipients: 1840, sent: 612,
          failed: 7, finished: false },
      ];
    }
    if (url.indexOf('/widgets/templates') >= 0) {
      o.templates = [
        { id: 'poll', name: 'Опрос с голосами', desc: LONG, votes: true, packed: 2048,
          fields: [{ key: 'q', label: 'Вопрос', kind: 'text', max: 140, need: true },
                   { key: 'o', label: 'Варианты (каждый с новой строки, 2–6)',
                     kind: 'options', need: true }] },
        { id: 'countdown', name: 'Отсчёт до события', desc: LONG, votes: false, packed: 1536,
          fields: [{ key: 't', label: 'Заголовок', kind: 'text', max: 80, need: true,
                     hint: 'Например: До старта распродажи' },
                   { key: 'at', label: 'Дата и время события', kind: 'when', need: true }] },
      ];
      o.limits = { max_bytes: 10240, per_day: 50, left_today: 37 };
    }
    if (url.indexOf('/ai/forecast') >= 0) {
      o.expected_buyers = 7.5; o.buyers = 12; o.horizon_days = 30;
    }
    // ЭКРАНЫ ДЕТАЛЕЙ отдают сущность ОТДЕЛЬНЫМ ключом: `d.contact`, `d.plan`,
    // `d.eco`, `d.funnel`, `d.user`, `d.campaign`, `d.bot`, `d.crm`,
    // `d.endpoint` — и читают его БЕЗ проверки (`const c = d.contact;` и сразу
    // `c.name`). Плоская запись такого ключа не даёт, экран падал на TypeError
    // и показывал «Что-то пошло не так» — одиннадцать экранов обход не видел
    // вовсе, а в отчёте они лежали среди «почти мёртвых»: приговор по
    // экранам, о которых ничего не известно.
    //
    // Ключи раздаются ПО АДРЕСУ, а не всем сразу: `plan` на `/subscription` —
    // НАЗВАНИЕ тарифа строкой (index.html: updatePlan(d.plan, …)), и общая
    // запись нарисовала бы там «[object Object]» — выдуманную находку. Та же
    // причина, по которой `proxies` и `accounts` разведены по адресам выше.
    const ent = (extra) => ({ ...row(1), ...(extra || {}) });
    // Id из адреса. Карточки сверяют, ЧТО им ответили: «ответ не совпал с
    // выбранным каналом» — не находка о приложении, а заглушка, вернувшая
    // чужую запись. Пока она отвечала единицей всегда, совпадение держалось
    // случайно — на пробном вызове с id 1.
    const uid = (String(url).match(/\/(\d+)(?=[/?]|$)/) || [])[1] || '1';
    if (url.indexOf('/uch/contacts/') >= 0) o.contact = ent({ tags: ['клиент'] });
    // Воронка тоже сверяет `funnel.id` с запрошенным, а ветка была только у
    // `/auto_funnel/`: по адресу `/funnel/<id>/steps` ключа не приходило вовсе,
    // и экран отвечал «ответ не совпал с выбранной воронкой» — то есть любая
    // мерка по нему ничего не означала.
    if (/\/funnel\/\d+\/steps/.test(url)) {
      o.funnel = ent({ id: Number(uid), name: 'Воронка для новых подписчиков',
        trigger_type: 'keyword', keyword: 'старт', is_active: true });
      o.steps = ROWS.slice(0, 4).map((r, i) => ({
        ...r, order: i + 1, delay_minutes: i * 30,
        text: 'Шаг ' + (i + 1) + ': письмо подписчику', kind: 'message' }));
      o.step_stats = o.steps.map((_, i) => ({ reached: 120 - i * 25, dropped: 25 }));
    }
    // Карточка аккаунта сверяет `account.id` с запрошенным и без совпадения
    // показывает «ответ не совпал с выбранным аккаунтом» — это её работа, а
    // не беда. Заглушка обязана отвечать той записью, которую просили.
    if (url.indexOf('/account/') >= 0) {
      o.account = ent({ id: Number(uid), tg_user_id: 42000 + Number(uid),
        phone_masked: '+7········21', username: 'рабочий_аккаунт',
        first_name: 'Рабочий аккаунт', is_active: true });
      o.account_id = Number(uid);
    }
    // `virtual_admin` в плане — ОБЪЕКТ настроек (services/geo_va_link.py:
    // config_from_plan), и экран читает `va.enabled`, `va.topic`,
    // `va.publish_mode`. С `true` вместо объекта строка администратора и
    // кнопка повторного подключения не рисовались вовсе: обход числил экран
    // «не накормленным», хотя действия в коде есть.
    if (url.indexOf('/global_presence/') >= 0) {
      o.plan = ent({ status: 'pending', asset_type: 'channel',
        geo_selection: JSON.stringify({ countries: ['RU', 'KZ'],
          virtual_admin: { enabled: true, topic: 'городские новости',
                           publish_mode: 'auto', lead_contact: '@менеджер' } }) });
      o.targets_total = 25;
    }
    if (url.indexOf('/ecosystem/') >= 0) o.eco = ent({ health_score: 0.82 });
    if (url.indexOf('/auto_funnel/') >= 0) {
      o.funnel = ent({ is_active: true });
      o.steps = ROWS.slice(0, 6).map((r, i) => ({ ...r, step_num: i + 1, delay_hours: 3 * (i + 1) }));
      o.runs = { by_status: { running: 7, done: 12, failed: 1 },
                 waiting_on_step: { 1: 3, 2: 4 } };
    }
    // ВАЖЕН ПОРЯДОК: `/admin/user/{id}/assets` — тоже `/admin/user/`, но здесь
    // те же имена значат СПИСКИ, а не числа. Пока ветка была одна, экран
    // списков получал `bots: 7`, падал на `7.map` и уходил в отчёт как
    // «ОТВЕТИЛИ ОШИБКОЙ» — находка заглушки, которой в приложении нет.
    if (url.indexOf('/admin/user/') >= 0 && url.indexOf('/assets') >= 0) {
      o.bots = ROWS.slice(0, 7).map((r, i) => ({
        bot_id: 5000 + i, username: 'shopbot_' + i, first_name: 'Бот ' + i,
        is_active: i < 5, added_at: '2026-09-1' + (i % 9) + 'T10:00:00Z' }));
      o.channels = ROWS.slice(0, 14).map((r, i) => ({
        id: 300 + i, channel_id: -1001000 - i,
        title: 'Канал про автоматизацию и продвижение №' + i,
        username: i % 3 ? 'chan_' + i : '', type: 'channel',
        members_count: 1200 * (i + 1), added_at: '2026-08-0' + (i % 9) + 'T10:00:00Z' }));
      o.accounts = ROWS.slice(0, 25).map((r, i) => ({
        id: 700 + i, phone_masked: '+7········' + (10 + (i % 89)),
        username: i % 4 ? 'worker_' + i : '', first_name: 'Аккаунт ' + i,
        tg_user_id: 42000 + i, is_active: i < 20,
        last_used: '2026-11-0' + (1 + (i % 5)) + 'T09:00:00Z',
        added_at: '2026-07-0' + (i % 9) + 'T10:00:00Z' }));
    } else if (url.indexOf('/admin/user/') >= 0) {
      // `plan_ru` — НАЗВАНИЕ тарифа по-русски (services/mini_app_admin.py):
      // без него образец текста показывал «💳 Подписка: pro», и читатель отчёта
      // думал, что экран всё ещё печатает код тарифа.
      o.user = ent({ current_plan: 'pro', plan_ru: 'Про', is_banned: false });
      // `bots` тут ЧИСЛО (index.html: «🤖 Ботов: ${d.bots}»), а не список —
      // та же разводка по адресам, что у `proxies` и `accounts`.
      o.bots = 7; o.accounts = 25; o.channels = 14;
    }
    if (url.indexOf('/narrative/') >= 0) o.campaign = ent({ kind: 'trend', campaign_type: 'trend' });
    if (url.indexOf('/miniapp/bot/') >= 0) {
      o.bot = ent({ health: { silent: true, reason: 'webhook_conflict', since: '2026-10-30T04:00:00Z' } });
    }
    if (url.indexOf('/crm_connections/') >= 0) {
      o.crm = ent({ provider: 'bitrix24', account: 'портал.bitrix24.ru',
                    url: 'https://портал.bitrix24.ru/rest/1/код/', synced_records: 1234 });
      o.stages = ROWS.slice(0, 4).map((r, i) => ({ ...r, kind: ['new', 'won', 'lost', 'work'][i] }));
    }
    if (url.indexOf('/deliveries') >= 0) {
      o.endpoint = ent({ kind: 'sheets', target: 'https://docs.google.com/spreadsheets/d/abc' });
      o.deliveries = ROWS.slice(0, 10).map((r, i) => ({
        ...r, status: ['delivered', 'pending', 'failed', 'skipped'][i % 4],
        attempts: 1 + (i % 3), status_code: 200 }));
    }
    // Пара дублей — это ДВЕ вложенные карточки
    // (services/contacts_hub/trust_engine.py), и экран читает
    // `dp.contact_a.name` без проверки.
    if (url.indexOf('/uch/duplicates') >= 0) {
      o.duplicates = ROWS.slice(0, 12).map((r, i) => ({
        contact_a: { id: r.id, name: LONG },
        contact_b: { id: r.id + 100, name: LONG + ' (второй)' },
        confidence: 0.95 - i * 0.05,
        reasons: ['same_phone', 'same_username'],
        reason_labels: ['один номер телефона', 'одинаковый ник'],
      }));
      o.skipped_groups = 3;
    }
    // Запись ИИ-памяти обязана иметь `body`: экран режет его
    // (`m.body.slice(0, 40)`) ещё до всякой проверки. Своего ключа у заглушки
    // не было, а `listOf` подставлял общий список записей — и экран падал.
    if (url.indexOf('/ai_memory') >= 0) {
      o.memories = ROWS.slice(0, 12).map((r, i) => ({
        ...r, body: LONG + ' ' + LONG, kind: ['note', 'fact', 'person'][i % 3],
        pinned: i === 0, tags: ['клиенты', 'продажи'],
      }));
    }
    // Тринадцать экранов обход видел, но без данных: действия в их коде есть, а
    // на экране ни одного — рисовать нечего. Приговор по ним невозможен, и
    // прежний вывод «ожидаемой пользы мало» был догадкой: ровно такую догадку
    // уже опровергли одиннадцать упавших экранов, среди которых нашёлся
    // s-aimemory, невидимый по числам в принципе.
    if (url.indexOf('/channel/') >= 0) {
      // Карточка канала требует ЧИСЛОВОЙ id и его же строкой — без них она
      // отказывается показывать данные («ответ не совпал с выбранным каналом
      // или чатом»), и это правильно: иначе на экране смешались бы действия
      // по одной записи с данными другой.
      o.channel = ent({ id: Number(uid), channel_id: Number(uid), channel_id_text: uid,
        members: 123456, linked_account_id: 1, invite_link: 'https://t.me/+кодприглашения' });
      o.linked_account = ent({});
      o.member_growth = ROWS.slice(0, 7).map((r, i) => ({ ...r, day: `2026-10-2${i}`, members: 1000 + i * 37 }));
      o.posts_published = 42;
      o.recent_ops = ROWS.slice(0, 5);
    }
    // Детали операции отдают саму операцию ВЕРХНИМ уровнем, и экран
    // проверяет `!o.id` — у общего ответа этого поля не было вовсе, экран
    // писал «не найдена». Формы `params_view` и `quick_actions` взяты у
    // services/op_params_view.py и services/op_quick_actions.py.
    if (url.indexOf('/operation/') >= 0) {
      Object.assign(o, ent({ op_type: 'invite_users', status: 'running',
        total_items: 1000, done_items: 250, duration_s: 3600,
        summary: LONG,
        accounts_impact: ROWS.slice(0, 4).map((r, i) => ({
          ...r, floods: i, max_wait: 60 * (i + 1) })),
        params_view: [{ label: 'Канал', value: LONG }, { label: 'Пауза', value: '45 с' }],
        quick_actions: [{ id: 'repeat', label: 'Повторить на остатке',
                          fn: 'opRepeat(1)', reason: 'часть целей не дошла' }] }));
    }
    if (url.indexOf('/audience') >= 0) {
      o.growth = ROWS.slice(0, 7).map((r, i) => ({ ...r, day: `2026-10-2${i}`, count: 10 + i }));
      o.new_today = 12; o.new_7d = 84; o.new_30d = 310; o.active = 1200;
      o.tags = ['клиенты', 'вебинар', 'оплатившие'];
    }
    if (url.indexOf('/engagement') >= 0) {
      o.hot = 142; o.warm = 310; o.cold = 540; o.lost = 1204; o.cohort_ready = true;
    }
    if (url.indexOf('/threads') >= 0) {
      o.threads = ROWS.slice(0, 8).map((r, i) => ({
        ...r, entity_type: ['channel', 'bot', 'account'][i % 3], entity_id: r.id,
        tg_thread_id: 100 + i, topic_name: LONG, status: i % 2 ? 'open' : 'closed' }));
    }
    if (url.indexOf('/ghost/') >= 0) {
      // Имена полей взяты у экрана (index.html: openGhostDetail), иначе он
      // печатает «Окно активности undefined:00–undefined:00» — подсказку о
      // беде, которой в приложении нет.
      o.profile = ent({ is_running: true, mode: 'reader', active_hours_start: 9,
                        active_hours_end: 21, cooldown_minutes: 45 });
      o.log = ROWS.slice(0, 10).map((r, i) => ({ ...r, action: 'прочитал диалог', at: '2026-10-30T04:0' + i + ':00Z' }));
      o.log_total = 120; o.today_actions = 7;
    }
    if (url.indexOf('/webhook') >= 0) {
      o.url = 'https://пример.рф/telegram/вебхук';
      o.allowed_updates = ['message', 'callback_query', 'my_chat_member'];
      o.pending_update_count = 3; o.max_connections = 40;
      o.last_error_message = 'Connection timed out';
    }
    if (url.indexOf('/warmup/') >= 0) {
      o.plan = ent({ phase: 'warming', day: 4 });
      o.week = { '2026-10-26': 5, '2026-10-27': 7 };
      o.circle = { joined: 3, read: 12, reacted: 4 };
      o.actions = ROWS.slice(0, 10).map((r, i) => ({ ...r, kind: 'join_channel', at: '2026-10-30T04:0' + i + ':00Z' }));
    }
    if (url.indexOf('/content_mesh/') >= 0) {
      o.mesh = ent({ delay_minutes: 15, source_channel: LONG, is_active: true,
                     append_text: LONG });
      o.targets = ROWS.slice(0, 6).map((r) => ({ ...r, source_channel: LONG, delay_minutes: 15 }));
      // Срез очереди репостов: экран печатает «Пост №${r.source_msg_id}».
      o.recent = ROWS.slice(0, 8).map((r, i) => ({
        ...r, source_msg_id: 1000 + i, error_msg: i === 2 ? LONG : null,
        status: ['pending', 'sent', 'error'][i % 3],
        scheduled_at: '2026-10-30T04:00:00Z', sent_at: '2026-10-30T04:05:00Z' }));
      o.recent_total = 400;
      o.queue = { pending: 12, sent: 340, error: 48 };
    }
    if (url.indexOf('/admin/actions') >= 0) {
      o.actions = ROWS.slice(0, 20).map((r, i) => ({
        ...r, action: 'ban_user', action_ru: 'Заблокировал пользователя',
        admin_id: 1000 + i, admin_username: 'админ_' + i,
        target_user_id: 2000 + i, target_username: 'клиент_' + i }));
    }
    // Шаг трассы читается по именам from_name/to_name и по id ботов владельца
    // (services/mini_app_parser.py: mesh_task_detail), а не по `bot_name`:
    // с чужими ключами экран рисовал «undefined → undefined» и ни одной
    // двери, и обход числил его «не накормленным».
    if (url.indexOf('/mesh/task/') >= 0) {
      Object.assign(o, ent({ status: 'running', depth: 2, origin_name: LONG,
        origin_id: 7012345678, drop_reason: null,
        hops: ROWS.slice(0, 5).map((r, i) => ({
          step: i, from_name: LONG, to_name: '@исполнитель_' + i,
          from_id: 7012345678, to_id: 7012345679,
          capability: 'написать пост', outcome: ['accepted', 'handled', 'dropped', 'failed'][i % 4],
          reason: i % 4 === 2 ? 'no_capability' : null,
          created_at: '2026-10-30T04:00:00Z' })) }));
    }
    if (url.indexOf('/invite/account/') >= 0) {
      Object.assign(o, ent({ label: LONG, age_days: 120, recommended_limit: 35,
        recommended_pause_s: 45, remaining_today: 12, limit_basis: 'возраст и прогрев',
        limit_factors: { notes: ['возраст 120 дней', 'прогрев пройден',
                                 'флудов за неделю нет'] },
        week: { ok: 120, floods: 0 } }));
    }
    // Сводка оформления и охват администратора — это ИМЕНА ПОЛЕЙ запроса
    // (services/mini_app_presence.py): `applicable` включает блок пакетных
    // операций, а `eligible > installed` — кнопку повторного подключения.
    // Ключи `total`/`covered` не читает никто.
    if (url.indexOf('/global_presence/') >= 0) {
      o.dressing = { done: 3, applicable: 3, with_avatar: 2, with_username: 3 };
      o.virtual_admin_coverage = { eligible: 6, installed: 2, enabled: 4 };
    }
    // Ответ выбирает ВЕТКУ экрана. У облака первая же строка — калитка
    // `if (!st.access)`: без доступа экран рисует платный барьер (текст и
    // «Посмотреть подписку»), и обход мерил ровно барьер, а сам экран —
    // квота, загрузка файла, список — не мерился ни разу. Числа «1 действие,
    // 246 знаков» были правдой про барьер и ничего не говорили про экран.
    // Поля — у services/mini_app_cloud.py: cloud_status.
    if (url.indexOf('/cloud/status') >= 0) {
      o.access = true; o.admin = false; o.used_bytes = 1234567890;
      o.limit_bytes = 5368709120; o.max_upload_bytes = 2147483648;
    }
    // Сводка операций платформы отдаёт `stats` СПИСКОМ по типам
    // (services/mini_app_admin.py: admin_ops_stats), а общий ответ держит в
    // этом ключе объект — экран падал на `rows.map`.
    if (url.indexOf('/admin/ops/stats') >= 0) {
      o.stats = ['invite_users', 'mass_dm', 'warmup_accounts', 'parse_audience'].map((t, i) => ({
        op_type: t, type_ru: ['Инвайт участников', 'Массовая рассылка в личные',
                              'Прогрев аккаунтов', 'Парсинг аудитории'][i],
        total: 1234 - i * 100, done: 1000 - i * 100, failed: i * 60,
        fail_pct: i * 12.5, avg_duration_s: 60 * (i + 1) + 0.5,
      }));
    }
    if (url.indexOf('/onboarding') >= 0) {
      o.activated = false; o.next_step = 1; o.done = 3; o.total = ROWS.length;
      o.steps = ROWS.map((r, i) => ({ ...r, done: i < 3, optional: i % 4 === 0,
        hint: LONG, cta: 'Подключить аккаунты', action: { kind: 'import_accounts' } }));
    }
    // Последние пять экранов из «показывать нечего»: у них ключи по-своему
    // устроены, и общая запись их не даёт. Формы — у ручек, которые отдают.
    if (url.indexOf('/miniapp/broadcasts') >= 0) {
      // services/mini_app_broadcast.py: counts — по статусам, totals — за всю
      // историю; экран считал доставляемость именно по ним.
      // Статусы — те, что ставит database/db.py: update_broadcast
      // (pending/sending/done/failed/partial/cancelled). Экран считает
      // запланированными `pending` и всё со scheduled_at, выполненными —
      // `done`: выдуманный 'scheduled' не попадал ни в одну из групп, и
      // экран оставался пустым по вине заглушки.
      o.counts = { pending: 3, sending: 1, done: 28, failed: 2 };
      o.totals = { sent: 12400, failed: 180 };
      o.broadcasts = ROWS.slice(0, 12).map((r, i) => ({
        ...r, bot_id: 7012345678, bot_username: 'бот_' + i,
        status: ['pending', 'sending', 'done', 'failed'][i % 4],
        text: LONG, sent_count: 400 - i * 10, failed_count: i,
        total_users: 420, scheduled_at: '2026-11-07T09:00:00Z',
        created_at: '2026-10-30T04:00:00Z' }));
    }
    if (url.indexOf('/dm_campaign/') >= 0) {
      // services/mini_app_dm.py: отчёт кампании.
      Object.assign(o, { campaign: ent({ status: 'running', sent_count: 1200,
          fail_count: 80, total_targets: 1500, target_type: 'contacts' }),
        by_status: [{ status: 'sent', n: 1200 }, { status: 'failed', n: 80 },
                    { status: 'skipped', n: 20 }],
        by_account: ROWS.slice(0, 6).map((r, i) => ({ account_id: 1000 + i,
          label: 'Аккаунт ' + (1000 + i), sent: 300 - i * 20, failed: i * 3 })),
        top_errors: [{ reason: 'PEER_FLOOD', n: 42 },
                     { reason: 'USER_IS_BLOCKED', n: 18 },
                     { reason: 'без описания', n: 5 }] });
    }
    if (url.indexOf('/audience_dna/') >= 0) {
      // services/mini_app_api.py: _dna_to_dict + recommendations.
      Object.assign(o, { computed: true, bot_id: 7012345678,
        peak_hours: [9, 13, 20], peak_days: [1, 3, 5],
        best_content_types: ['видео', 'опрос'], avg_engagement_rate: 7.4,
        churn_risk_pct: 12.5, top_topics: ['переезд', 'упаковка', 'склад'],
        total_users_analyzed: 4210, computed_at: '2026-10-30T04:00:00Z',
        recommendations: [LONG, 'Публикуйте опросы по средам в 13:00.'] });
    }
    if (url.indexOf('/uch/graph/stats') >= 0) {
      // services/contacts_hub/relationship_engine.py: get_graph_stats.
      Object.assign(o, { total_relationships: 318,
        by_type: [{ relationship_type: 'колледж', n: 120 },
                  { relationship_type: 'работа', n: 98 },
                  { relationship_type: 'семья', n: 100 }],
        strongest: ROWS.slice(0, 8).map((r, i) => ({
          contact_a_id: 'c0ffee00-0000-0000-0000-00000000000' + i,
          contact_b_id: 'c0ffee00-0000-0000-0000-00000000010',
          a_name: LONG, b_name: LONG + ' (второй)',
          relationship_type: 'работа', strength: 0.95 - i * 0.05 })) });
    }
    if (url.indexOf('/ab/results') >= 0) {
      // services/mini_app_api.py: ab_results — победитель и лидер это ПОДПИСИ
      // вариантов, а не индексы.
      Object.assign(o, { batch: 7, winner: 'Вариант Б', leader: 'Вариант Б',
        confident: true,
        variants: [{ label: 'Вариант А', sent: 500, delivered: 40, rate: 8.0, ops: [11] },
                   { label: 'Вариант Б', sent: 500, delivered: 65, rate: 13.0, ops: [12, 13] }] });
    }
    // Четыре подсказки «undefined» и «[object Object]» из обхода 06.11.2026 —
    // все четыре мои: общая запись по имени ключа не знает полей, которые
    // читает экран, а `dialogs` на аналитике хранилища — вообще ЧИСЛО.
    if (url.indexOf('/vault/analytics') >= 0) {
      // services/mini_app_api.py: vault_analytics — диалогов тут СТОЛЬКО, а
      // не список. Общая запись печатала «[object Object],[object Object]».
      o.dialogs = 128; o.reply_rate_pct = 76; o.median_response_min = 42;
      o.busiest_hour = 13; o.unanswered_dialogs = 3;
      o.top_peers = ROWS.slice(0, 3).map((r, i) => ({ chat_id: -100123456789 - i,
        name: LONG, count: 120 - i * 10 }));
    }
    if (url.indexOf('/miniapp/ghost') >= 0) {
      // Строка призрака печатает лимит и окно активности числами, без
      // подстановки: «undefined действий в день · undefined:00».
      o.profiles = ROWS.slice(0, 8).map((r, i) => ({ ...r, daily_cap: 10 + i,
        active_hours_start: 9, active_hours_end: 22, cooldown_minutes: 45,
        personality: 'friendly', enabled: i % 2 === 0, is_active: true }));
      o.today_actions = 4;
    }
    if (url.indexOf('/multigeo') >= 0) {
      // services/mini_app_bots.py: multigeo_get — профиль на ЯЗЫК.
      o.profiles = ['', 'ru', 'en', 'de'].map((lang) => ({
        lang, name: LONG, description: LONG + ' ' + LONG, short_description: LONG }));
    }
    // План роста читает `progress` БЕЗ проверки — и экран цели, и строка в
    // списке, и форма правки. Своего ключа у заглушки не было, общий объект
    // `progress` не содержал, и экран цели падал на `p.state` ещё до первой
    // отрисовки: обход числил его «не накормленным», а правку цели —
    // находкой «THREW: reading 'current'». Один ключ закрывает три места.
    if (url.indexOf('/growth/goal') >= 0) {
      const prog = { state: 'ok', verdict: 'Темп держится: к сроку выходите с запасом.',
        current: 1200, baseline: 900, target: 2000, remaining: 800, pct: 60,
        days_left: 24, need_per_day: 34, pace: 31, pace_is_recent: true };
      Object.assign(o, {
        id: 1, name: LONG, state_ru: 'Идём по плану', status: 'live',
        asset_kind: 'channel', asset_id: 1,
        deadline: '2027-01-07', deadline_ru: '7 января', started_on: '2026-12-01',
        progress: prog,
        series: ROWS.slice(0, 7).map((r, i) => [`2026-12-0${i + 1}`, 900 + i * 50]),
        today: ROWS.slice(0, 3).map((r, i) => ({ text: LONG, action: { kind: ['invite', 'parser', 'self_promo'][i] } })),
        levers: ROWS.slice(0, 3).map((r, i) => ({ title: LONG, ready: i === 0,
          facts: ['аккаунтов 25', 'прокси 14'], estimate: [100 + i * 50, 300 + i * 50],
          estimate_note: 'оценка по вашим прошлым запускам', missing: i === 2 ? 'не хватает прокси' : null,
          action: { kind: 'accounts' } })),
        log: ROWS.slice(0, 4).map((r, i) => ({ op_id: 500 + i, what: LONG,
          day_ru: `${10 + i} декабря`, status: ['done', 'running', 'failed', 'done'][i],
          done: 10 + i, total: 12 + i, after: i === 1 ? null : 120 - i * 10 })),
        coverage: { text: 'Считаем по 25 аккаунтам из 25 — данных хватает.' },
      });
      o.goals = ROWS.slice(0, 4).map((r, i) => ({ ...r, name: LONG, status: 'live',
        state_ru: 'Идём по плану', deadline_ru: '7 января',
        progress: { ...prog, state: ['ok', 'behind', 'done', 'stalled'][i] } }));
      o.assets = { channels: ROWS.slice(0, 3), bots: ROWS.slice(0, 3) };
    }
    // Настройки денег отказываются рисоваться, пока валюта не из списка
    // доступных: без этих двух ключей экран уходил в «Нет данных о валюте».
    if (url.indexOf('/money_settings') >= 0) {
      o.currency = 'RUB';
      o.choices = ['RUB', 'USD', 'EUR', 'KZT'];
      o.manual_rates = { USD: 92.5, EUR: 100.1 };
    }
    // Магазин серверов читает ДОСТУП булевым: любое другое значение он честно
    // называет «Статус доступа неизвестен» и дальше не идёт.
    if (url.indexOf('/host_server/status') >= 0) {
      o.has_access = true; o.plan_ru = 'Про'; o.servers_total = 3;
    }
    // СТРАНИЦА, А НЕ ПРОСТО СПИСОК. Эти три экрана сверяют страницу с тем,
    // что просили: смещение из адреса, `shown` против длины списка, `has_more`
    // против итога. Любое несовпадение они честно называют ошибкой и ничего не
    // рисуют — и обход числил их «ОТВЕТИЛИ ОШИБКОЙ», то есть сообщал о
    // заглушке, а не о приложении.
    const qnum = (k, d) => {
      const m = String(url).match(new RegExp('[?&]' + k + '=(\\d+)'));
      return m ? Number(m[1]) : d;
    };
    if (url.indexOf('/farm/resources') >= 0) {
      const off = qnum('offset', 0);
      o.items = ROWS.slice(0, 12).map((r, i) => ({ ...r, kind: ['channel', 'bot', 'account'][i % 3],
        state: ['ready', 'warming', 'given'][i % 3], label: LONG, given_to: i % 3 === 2 ? 'клиент_' + i : null }));
      o.total = 12 + off; o.offset = off; o.limit = qnum('limit', 100);
    }
    if (url.indexOf('/host_server/market') >= 0) {
      const off = qnum('offset', 0);
      const rows = ROWS.slice(0, 12).map((r, i) => ({ ...r, id: 400 + i, title: LONG,
        price_stars: 500 + i * 50, cpu: 2, ram_gb: 4, disk_gb: 80, geo_ru: 'Нидерланды',
        owner_username: 'продавец_' + i, is_active: true }));
      o.offerings = rows;
      o.page = { offset: off, shown: rows.length, has_more: false, total: rows.length + off };
    }
    if (url.indexOf('/miniapp/audit') >= 0) {
      const off = qnum('offset', 0), lim = qnum('limit', 50);
      const rows = ROWS.slice(0, 12).map((r, i) => ({ ...r, entry_id: 900 + off + i,
        what: LONG, verdict: ['ok', 'fail', 'skip'][i % 3], day_ru: `${10 + (i % 9)} декабря`,
        who: 'владелец', at: '2026-12-1' + (i % 9) + 'T10:00:00Z' }));
      o.entries = rows;
      o.page = { offset: off, limit: lim, shown: rows.length, has_more: false,
                 total: rows.length + off };
    }
    // Аудитория бота: показатели и сегменты грузятся двумя ручками, и обе
    // требуют своего («число подписчиков» и «массив сегментов»). Без них экран
    // рисовал выбор бота и две ошибки под ним — обход числил его «ОТВЕТИЛ
    // ОШИБКОЙ», то есть сообщал о заглушке.
    if (url.indexOf('/audience/analyze/') >= 0) {
      o.total_subscribers = 12400; o.active_users = 3100; o.active_rate = 0.25;
      o.avg_session_duration_min = 4.2; o.retention_7d = 0.44; o.retention_30d = 0.21;
      o.peak_hour = 19; o.peak_day = 'вторник';
    }
    if (url.indexOf('/audience/segment/') >= 0) {
      o.segments = ROWS.slice(0, 5).map((r, i) => ({
        name: ['Ядро', 'Новички', 'Спящие', 'Покупатели', 'Наблюдатели'][i],
        user_count: 3100 - i * 400, percentage: 0.25 - i * 0.03,
        avg_engagement: 12 - i, description: LONG }));
    }
    // Безопасность админа и уборка ограничений: действия в коде экранов есть,
    // а на экране их не было — заглушка отдавала пустоту, и обход мерил
    // законное «ничего не найдено» вместо населённой разметки. Строки длинные
    // намеренно: именно на них ломается обрезка в один ряд.
    if (url.indexOf('/admin/security') >= 0) {
      const off = qnum('offset', 0);
      o.violations = ROWS.slice(0, 12).map((r, i) => ({ ...r,
        user_id: 5000 + off + i, username: i % 2 ? 'очень_длинный_псевдоним_' + i : null,
        first_name: LONG, attempt_ru: ['Вход в закрытый раздел', 'Чужая операция',
          'Подбор кода'][i % 3], attempt_type: 'section',
        ip_address: '203.0.113.' + (i + 1),
        details: { section: LONG, path: '/api/miniapp/admin/' + 'очень-длинный-путь-' + i },
        created_at: '2026-12-1' + (i % 9) + 'T10:00:00Z' }));
      o.by_type = [{ attempt_ru: 'Вход в закрытый раздел', attempt_type: 'section', n: 41 },
                   { attempt_ru: 'Чужая операция', attempt_type: 'foreign_op', n: 7 }];
      // Итог НАМЕРЕННО больше страницы: при `total === shown` кнопка «Показать
      // ещё» не рисуется вовсе, и экран выглядит «без единого действия», хотя
      // в коде они есть — обход так и писал «не накормлен заглушкой».
      o.total = 48 + off;
    }
    // Озвучка Mimvox: форма скрыта, пока сервер не подтвердил готовность и не
    // прислал голоса. Без этого экран открывался пустым — «ни одного действия».
    if (url.indexOf('/miniapp/mimvox') >= 0) {
      o.configured = true; o.enabled = true; o.ready = true; o.max_chars = 4096;
      o.message = 'Сервер готов к озвучке.';
      o.voices = [{ id: 'anna', name: 'Анна', language: 'ru' },
                  { id: 'oleg', name: 'Олег', language: 'ru' },
                  { id: 'kate', name: 'Kate', language: 'en' }];
    }
    // Карточка рекламодателя: заглушка не отдавала ей ничего, и обход мерил
    // три нуля и два «ничего нет» — то есть пустую карточку вместо живой.
    if (url.indexOf('/ad_intel/advertiser/') >= 0) {
      const name = decodeURIComponent(String(url).split('/advertiser/')[1] || 'рекламодатель')
        .replace(/[?#].*$/, '');
      o.username = name; o.kind = 'channel'; o.kind_label = 'Рекламодатель';
      o.niche = 'маркетинг и автоматизация';
      o.placements = 48; o.channels = 9; o.views = 1240000;
      o.first_seen = '2026-06-02T10:00:00Z'; o.last_seen = '2026-12-12T10:00:00Z';
      o.can_track = true; o.tracked = false;
      o.channels_list = ROWS.slice(0, 9).map((r, i) => ({ ...r, username: 'канал_' + i,
        title: LONG, posts: 12 - i, views: 140000 - i * 9000, subscribers: 61000 - i * 4000,
        ad_price_rub: 25000 - i * 1500, last_seen: '2026-12-1' + (i % 9) + 'T10:00:00Z' }));
      o.ads = ROWS.slice(0, 6).map((r, i) => ({ ...r, id: 800 + i, text: LONG,
        channel_username: 'канал_' + i, channel_title: LONG, views: 90000 - i * 7000,
        er: 0.08 - i * 0.005, date: '2026-12-1' + (i % 9) + 'T10:00:00Z' }));
    }
    if (url.indexOf('/restrictions/problems') >= 0) {
      o.problems = ROWS.slice(0, 9).map((r, i) => ({ ...r,
        id_text: '-100' + (7000 + i), kind: ['channel', 'group', 'bot'][i % 3],
        title: LONG, status: ['restricted', 'unreachable', 'hidden'][i % 3],
        status_label: ['Заблокирован', 'Недоступен', 'Скрыт из поиска'][i % 3],
        dead: i % 3 === 1, reason: LONG }));
    }
    // Instagram: переписка читает `thread` объектом, а синхронизация сверяет
    // `account_id` с запрошенным и требует строковый (или пустой) статус.
    // Аккаунты Instagram: экран истории переписки открывается ТОЛЬКО у
    // профессионального активного аккаунта (кнопку «История переписки» рядом с
    // остальными он и рисует только им). Пока заглушка отдавала другой вид,
    // экран в полном обходе показывал «Импорт недоступен» и числился «не
    // накормлен», хотя в одиночном прогоне (список аккаунтов ещё не загружен)
    // открывался целиком. Расхождение одиночного и полного прогона — всегда
    // состояние, оставленное прошлым экраном.
    if (url.indexOf('/instagram/accounts') >= 0) {
      o.accounts = ROWS.slice(0, 3).map((r, i) => ({ ...r, id: i + 1,
        // Имя в Instagram по правилам площадки латиницей и до 30 знаков;
        // кириллическое отбрасывалось проверкой `igProfileLink`, и кнопка
        // «Открыть в Instagram ↗» не появлялась в обходе ни разу. Первое имя
        // ровно в 30 знаков — заодно нагрузка на ширину.
        username: ['my_shop_with_a_very_long_name1', 'second_profile', 'personal.one'][i],
        kind: i === 2 ? 'personal' : 'professional',
        status: 'active', followers: 12400 - i * 3000, token_expires_at: '2027-03-01T10:00:00Z' }));
    }
    if (url.indexOf('/instagram/messages') >= 0) {
      o.thread = ent({ id: Number(uid) || 1, peer_name: LONG,
        peer_username: 'client.from.instagram_00001',
        peer_id: 9001, account_username: 'my_shop_with_a_very_long_name1',
        can_reply: true, stage: 'new' });
      o.messages = ROWS.slice(0, 8).map((r, i) => ({ ...r, text: LONG,
        direction: i % 2 ? 'outgoing' : 'incoming', status: ['sent', 'delivered', 'failed'][i % 3],
        created_at: '2026-12-1' + (i % 9) + 'T10:00:00Z', attachments: [] }));
      o.total = 8; o.next_before_id = 0;
    }
    if (url.indexOf('/instagram/sync') >= 0) {
      o.account_id = Number((String(url).match(/account_id=(\d+)/) || [])[1] || 1);
      o.status = 'done'; o.active = false; o.finished_cycle = true; o.has_more = false;
      o.op_id = 777; o.counts = { imported: 12, existing: 3, skipped: 1, errors: 0 };
      o.last_sync_at = '2026-12-13T10:00:00Z';
    }
    if (url.indexOf('/chatwarmup/session/') >= 0) {
      // Разбивка по аккаунтам тут про ходы: «написал N · пропусков M».
      o.by_account = ROWS.slice(0, 5).map((r, i) => ({ account_id: 1000 + i,
        label: LONG, sent: 12 - i, missed: i,
        last_at: '2026-10-30T04:00:00Z' }));
    }
    // ОТВЕТ-МАССИВ. Пять ручек отдают не объект, а голый список записей
    // (`_json_resp([dict(r) for r in rows])`), и заглушка, всегда отвечавшая
    // объектом, оставляла эти экраны пустыми — пустоту создавала она сама, а
    // в отчёте они лежали в «показывать нечего — действий мало законно».
    // Поля названы по тем, которые читает экран; ручка отдаёт колонки запроса
    // ровно под этими именами.
    const ARR = [
      ['/miniapp/swarm', (r, i) => ({ ...r, bot_id: 7012345678 + i, bot_role: 'хаб',
        score: 90 - i * 3, ctr: 12.5 - i, conversion_rate: 4.2, retention_d1: 55,
        retention_d7: 21, swarm_enabled: i % 2 === 0, cluster: 'кластер ' + (i % 3 + 1) })],
      ['/miniapp/ecosystems', (r, i) => ({ ...r, ecosystem_type: 'сеть каналов',
        status: 'active', health_score: 0.82, risk_level: ['low', 'mid', 'high'][i % 3],
        region: 'RU', member_count: 12 - i })],
      ['/miniapp/physics', (r, i) => ({ ...r, account_id: 1000 + i, risk_score: 90 - i * 4,
        ban_probability: 0.42, ops_24h: 18, flood_rate_1h: 0.3,
        last_flood_at: '2026-10-30T04:00:00Z', computed_at: '2026-10-30T04:00:00Z' })],
      ['/miniapp/graph/overlaps', (r, i) => ({ ...r, title_a: LONG, title_b: LONG + ' (2)',
        username_a: 'канал_' + i, username_b: 'канал_' + (i + 1),
        overlap_pct: 45 - i * 2, shared_users: 1200 - i * 50,
        computed_at: '2026-10-30T04:00:00Z' })],
      ['/miniapp/content_meshes', (r, i) => ({ ...r, enabled: i % 2 === 0,
        source_channel: 'источник_' + i, delay_minutes: 30 * (i + 1),
        targets_count: 4, pending_posts: i })],
    ];
    for (const [route, make] of ARR) {
      if (url.indexOf(route) >= 0) return ok(ROWS.slice(0, 12).map(make));
    }
    return ok(o);
  };
  // Заглушка, упавшая исключением, НЕ отвечает ошибкой — она падает целиком,
  // и приложение показывает «Нет соединения с сервером». Выглядит это как
  // беда приложения, хотя беда в заглушке: живой случай — обращение к `uid`
  // из ветки, которая стоит выше его объявления (временная мёртвая зона).
  // Поэтому каждое падение запоминается и называется вслух в конце прогона.
  window.__stubThrew = [];
  window.fetch = async (u) => {
    try {
      return await __respond(u);
    } catch (e) {
      window.__stubThrew.push(String(u || '') + ' :: ' + ((e && e.message) || e));
      throw e;
    }
  };}, !sweepMode ? 'empty'
   : process.env.MINIAPP_FAIL_EN ? 'fail-en'
   : process.env.MINIAPP_FAIL ? 'fail'
   : process.env.MINIAPP_EMPTY ? 'empty' : 'fat');

// MINIAPP_EMPTY — обход на ПУСТЫХ ответах. Толстые данные проверяют вёрстку, а
// пустые — другое свойство: сказал ли экран хоть слово, когда показывать
// нечего. Экран, нарисовавший один заголовок и ничего больше, читается как
// поломка приложения; в этом и состоит находка.
// Мерка немоты нужна обоим режимам без данных: и когда показывать нечего, и
// когда бэкенд отвечает ошибкой. Экран, промолчавший в ответ на сбой, —
// отдельная беда: человек видит пустоту и не знает, сломалось или просто пусто.
const emptyMode = !!(process.env.MINIAPP_EMPTY || process.env.MINIAPP_FAIL
                     || process.env.MINIAPP_FAIL_EN);
// Режим СБОЯ — не то же, что режим пустоты. На пустых данных спокойное
// «Нет диалогов» правильно; на пятисотке оно врёт: человек видит пустоту и
// идёт искать несуществующую причину вместо того, чтобы повторить. Признак
// ошибки для этого уже есть (ACTIONS.erred), но до сих пор ни один приговор
// его в этом режиме не читал — то есть обход гонялся, а вопрос, ради которого
// режим заведён, не задавался.
const failMode = !!process.env.MINIAPP_FAIL;
// Фраза, которой заглушка отвечает на всё в режиме сбоя. `errRu` отдаёт
// сообщение сервера как есть, если в нём есть кириллица, — значит экран,
// честно сказавший о сбое своими словами (а не разметкой `errHtml`), эту
// фразу покажет. Поэтому приговор читает ДВА признака, и хватает любого:
// разметку ошибки или фразу сервера на экране.
//
// Проверено на себе: первая версия признака знала только разметку, и первой
// же находкой стал `openBotNote` — экран, который о сбое говорит, просто
// своим `#noteErr` и со своей ссылкой «↺ Повторить». Мерка, знающая одну
// форму записи, объявляет бедой чужую форму — ровно то, за чем здесь следят
// самопроверки.
//
// В режиме fail-en фраза приходит по-английски, `errRu` подставляет
// СОБСТВЕННЫЙ текст экрана (у каждого свой), и признак по фразе там не
// работает — поэтому приговор только для MINIAPP_FAIL. Английский в том
// режиме ловит своя мерка.
const FAIL_PHRASE = 'Внутренняя ошибка';
// Слово о сбое — не только стандартная фраза `errRu` про пятисотку. Экран
// вправе сказать своими словами, и два экрана так и говорят: вебхук — «Не
// удалось узнать статус», жалобы — «Категории недоступны. Вернитесь и
// откройте раздел заново». Пока признак искал одну фразу, оба попадали в
// находки «СБОЙ СКРЫТ», хотя ничего не скрывали: мерка требовала не честности,
// а определённой формулировки. Список — только про НЕУДАЧУ, и ни одно слово
// из него не встречается в спокойном состоянии («нет данных», «пусто»).
const FAIL_WORDS = /Не удалось|Не удаётся|не удалось|недоступн|Ошибка|ошибка загруз|Сбой|сбой|не отвечает|Попробуйте ещё раз|не подтвержд|Не подтвержд/;
const saidFail = (t) => String(t || '').indexOf(FAIL_PHRASE) >= 0 || FAIL_WORDS.test(String(t || ''));
// Текст всего экрана целиком — для поиска фразы. `ACTIONS.sample` обрезан до
// 220 знаков, и фраза, сказанная ниже, в него не попадает.
const SCREEN_TEXT = () => {
  const scr = document.querySelector('.screen.show');
  if (!scr) return { text: '', id: null };
  let t = '';
  for (const el of scr.children) {
    if (el.classList && (el.classList.contains('hdr') || el.classList.contains('nav'))) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    t += ' ' + (el.innerText || el.textContent || '');
  }
  return { text: t.replace(/\s+/g, ' ').trim(), id: scr.id };
};
// Потолок ожидания одной открывашки. Открывашки честно ждут сеть, поэтому
// потолок щедрый: он ловит «не вернётся никогда», а не «отвечает медленно».
const OPENER_MS = Number(process.env.MINIAPP_OPENER_MS) || 15000;
const failEnMode = !!process.env.MINIAPP_FAIL_EN;
let enToastSeen = 0;

let live = [];
page.on('pageerror', e => live.push('PAGEERROR: ' + String(e.message).slice(0, 160)));
// Свидетель навигаций. Сорванный вызов («Resulting promise was garbage
// collected») я дважды объяснял перезагрузкой страницы — и дважды лечил не то:
// ни метка в sessionStorage, ни отмена запросов к telegram.org срыв не убрали.
// Навигация это или висящая открывашка — видно только отсюда: каждая смена
// адреса главного кадра ПОСЛЕ первой загрузки записывается и попадает в отчёт.
// Пустой список при сорванном вызове означает, что страница никуда не уходила,
// и искать надо в самой открывашке.
const navs = [];
let navWatch = false;
page.on('framenavigated', (fr) => {
  if (!navWatch || fr !== page.mainFrame()) return;
  navs.push(String(fr.url()).slice(-80));
});
const root = path.resolve(process.cwd(), 'mini_app/index.html');
await page.goto(localOrigin ? localOrigin + '/index.html' : 'file://' + root, { waitUntil: 'load', timeout: 20000 });
await page.waitForTimeout(1200);
navWatch = true;   // первая загрузка — не навигация обхода, её не считаем

// Мерка обрезки — одним текстом и для отчёта, и для самопроверки.
const CLIPPED = () => {
  // Окно лежит ПОВЕРХ экрана и мерится вместо него: пока корнем был только
  // `.screen.show`, семьдесят одно модальное окно не мерилось вовсе — ни
  // одной находки оттуда прийти не могло.
  //
  // Корень — именно `.modal`, а не подложка `.mbg`. Подложка это flex-строка
  // во весь экран, и всё, что в неё положить, она ужимает по своей ширине:
  // самопроверка показала это прямо — заведомо широкий элемент, подставленный
  // в подложку, мерка не находила. Внутри `.modal` он находится.
  // Корень можно назначить снаружи — см. TAP_TARGETS (меню слева).
  const _f = window.__MEASURE_ROOT && document.querySelector(window.__MEASURE_ROOT);
  const _mb = document.querySelector('.mbg.show');
  const scr = _f || (_mb ? (_mb.querySelector('.modal') || _mb)
                  : document.querySelector('.screen.show'));
  const W = window.innerWidth;
  const out = [];
  if (!scr) return { n: 0, worst: [] };
  for (const el of scr.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    // Содержимое свёрнутого `<details>` браузер не рисует, но прямоугольник у
    // него есть, а `display`/`visibility` у самого элемента обычные — и обе
    // мерки числили его «на экране». Так родились восемь находок подряд вида
    // «span.sec-btn под span.tab-ico «Все →»»: все «Все →» лежат внутри
    // свёрнутых блоков главной (`details.home-fold`), и владелец их не видит
    // вовсе. Проверено 14.12.2026: у такой ссылки прямоугольник 855..889,
    // `closest('details').open === false`, `checkVisibility()` → false.
    //
    // Спрашиваем ИМЕННО свёрнутый `details`, а не общий `checkVisibility()`:
    // общий ответ оказался шире нужного и ослепил обе самопроверки — их
    // подопытные элементы он тоже счёл невидимыми, а мерка, которая не умеет
    // покраснеть, ничего не доказывает.
    const _fold = el.closest && el.closest('details');
    if (_fold && !_fold.open) continue;
    // И общий ответ браузера о видимости (находка соседней ветки): под
    // `content-visibility:hidden` прямоугольник настоящий, а нарисовано не
    // будет ничего. Оставлены ОБА условия, и самопроверки ниже обязаны
    // остаться зрячими — ради этого общий ответ однажды уже откатывали.
    if (el.checkVisibility && !el.checkVisibility()) continue;
    let scrollable = false;
    for (let a = el.parentElement; a && a !== scr; a = a.parentElement) {
      const ox = getComputedStyle(a).overflowX;
      if (ox === 'auto' || ox === 'scroll') { scrollable = true; break; }
    }
    if (scrollable) continue;
    if (r.right > W + 1) {
      out.push(el.tagName.toLowerCase() + '.' + String(el.className || '').split(' ')[0]
               + ' right=' + Math.round(r.right) + ' «' + (el.textContent || '').trim().slice(0, 28) + '»');
    }
  }
  return { n: out.length, worst: out.slice(0, 3) };
};

// Текст, который закрыт собой же приложением и до которого нельзя доскроллить.
//
// Обрезку мерили только по горизонтали. По вертикали у приложения есть полосы,
// прибитые к низу окна (`#tabbar`, `.sel-bar` над ним), и список под ними
// прокручивается ДО СВОЕГО конца, а не до низа окна: если контейнеру не дали
// запаса снизу, последние строки остаются под полосой навсегда. Прокрутка их
// не достанет — она уже в упоре.
//
// Признак берём не из геометрии полос, а из попадания точки: что лежит в
// середине элемента по `elementFromPoint`. Это ровно тот ответ, который
// получает палец владельца, и он сам разбирается и с z-index, и с
// `pointer-events:none` (тост закрывает вид, но не перехватывает касание, и
// находкой быть не должен).
//
// Мерить имеет смысл только в упоре: до прокрутки под полосой лежит половина
// списка, и это нормально. Поэтому контейнер сначала доводят до конца.
const COVERED = () => {
  const scr = document.querySelector('.screen.show');
  if (!scr) return { n: 0, worst: [], ran: false };
  const W = window.innerWidth, H = window.innerHeight;
  // Накрывающая полоса — только прибитая к НИЗУ. Первая редакция мерки этого
  // не требовала и выдала находки на 106 экранах: при прокрутке в упор строки
  // списка уезжают под липкую шапку, и это не беда, а то, ради чего шапку
  // делали липкой, — прокрутил вверх, и строка на месте. Беда ровно одна: то,
  // что не достаётся прокруткой НИ В КАКОМ положении, то есть закрытое снизу
  // в упоре. Поэтому накрывающий элемент обязан быть fixed или sticky и
  // лежать нижней половиной окна.
  //
  // Чего мерка не мерит и не обещает: наложения без прикрепления (z-index
  // внутри самого экрана) — они прокруткой меняются, и разбор им нужен свой.
  const pinnedBottom = (node) => {
    for (let a = node; a && a !== document.body; a = a.parentElement) {
      const st = getComputedStyle(a);
      if (st.position === 'fixed' || st.position === 'sticky') {
        return a.getBoundingClientRect().bottom > H / 2;
      }
    }
    return false;
  };
  const out = [];
  for (const el of scr.querySelectorAll('*')) {
    if (el.children.length) continue;                 // только листья
    const txt = (el.textContent || '').trim();
    if (!txt) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 6) continue;
    // Вне окна — не находка: это просто непрокрученная часть списка.
    if (r.bottom <= 0 || r.top >= H || r.right <= 0 || r.left >= W) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    // Содержимое свёрнутого `<details>` браузер не рисует, но прямоугольник у
    // него есть, а `display`/`visibility` у самого элемента обычные — и обе
    // мерки числили его «на экране». Так родились восемь находок подряд вида
    // «span.sec-btn под span.tab-ico «Все →»»: все «Все →» лежат внутри
    // свёрнутых блоков главной (`details.home-fold`), и владелец их не видит
    // вовсе. Проверено 14.12.2026: у такой ссылки прямоугольник 855..889,
    // `closest('details').open === false`, `checkVisibility()` → false.
    //
    // Спрашиваем ИМЕННО свёрнутый `details`, а не общий `checkVisibility()`:
    // общий ответ оказался шире нужного и ослепил обе самопроверки — их
    // подопытные элементы он тоже счёл невидимыми, а мерка, которая не умеет
    // покраснеть, ничего не доказывает.
    const _fold = el.closest && el.closest('details');
    if (_fold && !_fold.open) continue;
    // И общий ответ браузера о видимости (находка соседней ветки): под
    // `content-visibility:hidden` прямоугольник настоящий, а нарисовано не
    // будет ничего. Оставлены ОБА условия, и самопроверки ниже обязаны
    // остаться зрячими — ради этого общий ответ однажды уже откатывали.
    if (el.checkVisibility && !el.checkVisibility()) continue;
    const x = Math.min(Math.max(r.left + r.width / 2, 1), W - 2);
    const y = Math.min(Math.max(r.top + r.height / 2, 1), H - 2);
    const top = document.elementFromPoint(x, y);
    if (!top || top === el || el.contains(top) || top.contains(el)) continue;
    if (!pinnedBottom(top)) continue;
    // Тост накрывает по замыслу и уходит сам через несколько секунд — это не
    // «не достаётся прокруткой». В режиме английской ошибки он висит почти
    // постоянно (каждый запрос — пятисотка), и без этого исключения находка
    // приходит на каждом экране с тостом, то есть сообщает о режиме обхода, а
    // не о вёрстке. Текст самого тоста читает мерка английского.
    if (top.closest && top.closest('#toast')) continue;
    // То же и с подложкой модального окна (`.mbg`: position:fixed, inset:0,
    // z-index 200). Она накрывает страницу ПО ЗАМЫСЛУ — ради этого её и
    // сделали, — и закрытое ею достаётся не прокруткой, а закрытием окна.
    // 14.12.2026, слияние с канонной веткой: без этого исключения обход по
    // 316 открывашкам дал 66 «находок» одной формы («button.hdr-burger под
    // div.mbg «☰»» на каждом экране, где открылось окно), то есть отчёт
    // сообщал о режиме обхода, а не о вёрстке — ровно случай «десятки находок
    // одной формы в зрелом коде = сломан измеритель» из CLAUDE.md. Исключение
    // УЗКОЕ: накрытое самим окном (`.modal` внутри подложки) по-прежнему
    // находка, потому что это настоящее наложение внутри открытого окна.
    if (top.closest && top.closest('.mbg') && !(el.closest && el.closest('.mbg')))
      continue;
    // И нативное модальное окно `<dialog open>` (`#resourceActions`): браузер
    // поднимает его в top layer поверх ВСЕЙ страницы, то есть накрытие —
    // определение модального окна, а не дефект вёрстки. Отсюда приходили
    // находки вида «div.hdr-title под h2. «Итоги»»: заголовок окна накрывал
    // шапку, и выглядело это так, будто её перекрыл обычный h2 экрана.
    // Исключение такое же узкое: накрытое ВНУТРИ самого окна — находка.
    const _dlg = top.closest && top.closest('dialog[open]');
    if (_dlg && !(el.closest && el.closest('dialog[open]'))) continue;
    // Геометрия в самой находке: без неё каждый разбор начинается с щупа в
    // браузере. «низ» — нижний край закрытого, «накрыт с» — верх накрывающего,
    // «запас» — собственный нижний отступ прокручиваемого ящика.
    const pb = Math.round(parseFloat(getComputedStyle(scr).paddingBottom) || 0);
    const tr = top.getBoundingClientRect();
    out.push(el.tagName.toLowerCase() + '.' + String(el.className || '').split(' ')[0]
             + ' под ' + top.tagName.toLowerCase() + '.'
             + String(top.className || '').split(' ')[0]
             + ' «' + txt.slice(0, 28) + '»'
             + ` [низ ${Math.round(r.bottom)}, накрыт с ${Math.round(tr.top)},`
             + ` запас ${pb}, положение ${getComputedStyle(el).position}]`);
  }
  return { n: out.length, worst: out.slice(0, 3), ran: true };
};

// Довести прокручиваемые ящики экрана до упора: мерка закрытого текста имеет
// смысл только там.
//
// Ящик ищем по факту (`scrollHeight > clientHeight`), а не по классу. Первая
// редакция брала `.sb` внутри экрана — на вкладках прокручивается не он, и
// присваивание `scrollTop` чужому элементу молча ничего не делает. Мерка тогда
// снималась НЕ в упоре, и обычные строки в начале списка, честно уходящие под
// нижнюю панель, выглядели находкой: два экрана «с находками» были ложью, и
// снимок состояния показал это сразу — список стоял в самом верху.
//
// Поэтому ящик не только крутится, но и отчитывается, дошёл ли до конца.
const SCROLL_END = () => {
  const scr = document.querySelector('.screen.show');
  if (!scr) return { ran: false, atEnd: false, boxes: 0 };
  // Ящик — тот, который МОЖНО прокрутить: переполнение само по себе ещё не
  // прокрутка. На экране массовой публикации `div.field` переполнен на семь
  // пикселей при `overflow:visible`, прокрутить его нельзя, и отчёт честно, но
  // бесполезно сообщал «прокрутка не дошла до конца» на ровном месте.
  const scrolls = (el) => {
    const oy = getComputedStyle(el).overflowY;
    return oy === 'auto' || oy === 'scroll' || oy === 'overlay';
  };
  const cands = [scr, document.scrollingElement, ...scr.querySelectorAll('*')]
    .filter(el => el && el.scrollHeight - el.clientHeight > 4
                  && (el === document.scrollingElement || scrolls(el)));
  // Крутим ДВАЖДЫ и между проходами отдаём приложению событие 'scroll'.
  //
  // Присваивание scrollTop не вызывает обработчик, который ждёт приложение:
  // плавающая кнопка «наверх» показывается и выдаёт экрану запас снизу именно
  // по этому событию. Без него мерка снималась в вёрстке БЕЗ запаса, и
  // появлялись находки «button.ux-top закрывает последнюю строку» там, где в
  // браузере не закрыто ничего (проверено на s-audience-analytics: класс
  // ux-topspace стоит, запас 124px, пересечения с кнопкой нет). Детектор,
  // дающий находку на заведомо здоровом примере, чинится сам, а не код.
  //
  // Второй проход обязателен: запас снизу УДЛИНЯЕТ содержимое на свою высоту,
  // и после одного прохода прокрутка оказывается короче конца ровно на неё —
  // тогда мерка закрытого текста не снимается вовсе («прокрутка не дошла»).
  for (let pass = 0; pass < 2; pass++) {
    for (const el of cands) {
      el.scrollTop = el.scrollHeight;
      if (!pass) {
        try { el.dispatchEvent(new Event('scroll', { bubbles: true })); } catch (_) {}
      }
    }
  }
  const stuck = cands.filter(
    el => el.scrollTop + el.clientHeight < el.scrollHeight - 4);
  // Какой именно ящик не доехал — часть ответа, а не подробность: без имени
  // строка «прокрутка не дошла» не говорит, чинить мерку или приложение.
  return {
    ran: true, atEnd: stuck.length === 0, boxes: cands.length,
    stuck: stuck.slice(0, 2).map(el => el.tagName.toLowerCase() + '.'
      + String(el.className || '').split(' ')[0]
      + ' ' + Math.round(el.scrollTop) + '/' + Math.round(el.scrollHeight - el.clientHeight)),
  };
};

// Сколько осмысленного текста показал экран, не считая его шапки и нижней
// навигации. Ноль означает ровно то, что видит владелец: пустоту без единого
// слова — ни «пусто», ни «ошибка», ни кнопки.
// Сколько на экране ДЕЙСТВИЙ: кнопок, полей, ссылок, строк с onclick.
//
// Жалоба владельца (28.09.2026): «слишком много экранов, которые только
// отображают какие-то числа или количество или вообще ничего толком не
// отображает, и в них всё не кликабельно, ничего не настраивается, не
// выбирается». Мерка отвечает на неё числом.
//
// Считаем САМЫЙ ВНЕШНИЙ кликабельный элемент цепочки: вложенный span внутри
// кнопки — не отдельное действие. Возврат «назад» и бургер в счёт не идут —
// они есть у каждого экрана; остальная шапка идёт, там живут «+ Создать» и
// «⟳».
const ACTIONS = () => {
  const scr = document.querySelector('.screen.show');
  if (!scr) return { acts: 0, chars: 0, id: null, none: true };
  const isAct = (n) => {
    if (n.closest('.hdr')) {
      const cls = String(n.className || '');
      if (/(^|\s)(back|hdr-burger)(\s|$)/.test(cls)) return false;
      if (n.closest('.back, .hdr-burger')) return false;
      if (/^(‹|←|◀️?)$/.test((n.textContent || '').trim())) return false;
    }
    const t = n.tagName;
    if (t === 'BUTTON' || t === 'INPUT' || t === 'SELECT' || t === 'TEXTAREA') return true;
    if (t === 'A' && n.getAttribute('href')) return true;
    if (n.hasAttribute('onclick')) return true;
    return /(^|\s)(btn|chip|seg-opt|tap|toggle|switch)(\s|$)/.test(String(n.className || ''));
  };
  let acts = 0;
  for (const n of scr.querySelectorAll('*')) {
    const cs = getComputedStyle(n);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    // Кнопка в свёрнутой `<details>` не нажимается, пока не развернут, —
    // в счёт действий экрана она не идёт (`content-visibility: hidden`).
    if (n.checkVisibility && !n.checkVisibility()) continue;
    if (!isAct(n)) continue;
    let outer = true;
    for (let p = n.parentElement; p && p !== scr; p = p.parentElement) if (isAct(p)) { outer = false; break; }
    if (outer) acts++;
  }
  let chars = 0;
  let sample = '';
  for (const el of scr.children) {
    if (el.classList && (el.classList.contains('hdr') || el.classList.contains('nav'))) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    const t = (el.innerText || el.textContent || '').trim();
    chars += t.length;
    if (sample.length < 220) sample += (sample ? ' ' : '') + t;
  }
  // Экран в состоянии ОШИБКИ обход не видел: что на нём, неизвестно, и ни
  // «мёртвый», ни «тонкий» про него сказать нельзя. Признак берём у разметки,
  // а не у текста: `errHtml()` рисует `.err-msg`, а `empty('⚠️', …)` ставит
  // этот значок в `.empty-ico` — текст сообщения при этом любой, в том числе
  // пришедший с сервера.
  const erred = !!scr.querySelector('.err-msg')
    || [...scr.querySelectorAll('.empty-ico')]
         .some((e) => (e.textContent || '').indexOf('⚠️') >= 0);
  // СПОКОЙНОЕ пустое состояние — тоже не приговор экрану: `empty()` без значка
  // ошибки значит «показывать нечего», и действий на таком экране мало
  // законно. Из тридцати четырёх «почти мёртвых» такими оказались почти все:
  // заглушка не дала списка, экран честно сказал «Нет диалогов», а отчёт
  // позвал разбираться с его вёрсткой.
  // Начало текста экрана. Без него «1 действие, 54 знака» одинаково выглядит у
  // экрана, которому правда нечего показать, и у экрана, который заглушка
  // оставила пустым: приговор по одним числам вынести нельзя.
  const blank = !erred && !!scr.querySelector('.empty');
  // Строк на экране. «Пустое состояние» у экрана с НЕСКОЛЬКИМИ списками
  // ничего не значило: расписание рассылок рисует три списка, пустым был
  // только один (аналитика), и весь экран уходил в «показывать нечего» —
  // то есть не мерился, хотя расписание и A/B-блок на нём были. Пустым
  // экран считается, когда ни одной строки на нём нет.
  const rows = scr.querySelectorAll('.li, .row, tr, .s2col, .kpi-card').length;
  return { acts, chars, id: scr.id, erred, blank, rows,
           sample: sample.replace(/\s+/g, ' ').slice(0, 220) };
};

// Призыв к действию из `empty()` считается действием экрана.
const cta_ = (r) => !!(r && r.cta);

const MUTE = () => {
  const scr = document.querySelector('.screen.show');
  if (!scr) return { len: 0, id: null, none: true };
  let n = 0;
  for (const el of scr.children) {
    if (el.classList && (el.classList.contains('hdr') || el.classList.contains('nav'))) continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    n += (el.innerText || el.textContent || '').trim().length;
  }
  return { len: n, id: scr.id };
};

// Следы машинного происхождения, вылезшие в текст для человека. Список —
// литералы, а не догадка о «латинице»: каждое попадание наверняка беда, а
// ложных находок такой список не даёт. Пропустить он может, и пусть: ложная
// находка здесь дороже пропущенной — её закроют списком исключений.
// Английская ФРАЗА на экране. Признак — служебные слова, а не перечень
// «плохих»: ни одно новое имя канала, поля или хоста не заставит сюда
// дописывать исключения. Одного слова мало — им бывает название канала или
// имя поля; фраза это два служебных слова либо одно плюс латиница вокруг.
// Тот же признак, что в tests/test_the_visible_text_is_not_in_english.py, но
// там он читает РАЗМЕТКУ, а здесь — то, что реально нарисовано в ответ на
// ошибку сервера. Разметку статическая проверка уже держит; этот путь — нет.
const ENGLISH = () => {
  // Корень — окно, если оно открыто, и экран иначе: ровно как у мерки
  // обрезки, которая этому уже научена. Внутри `.modal`, а не в подложке
  // `.mbg`: подложка — flex-строка во весь экран.
  const _mb = document.querySelector('.mbg.show');
  const scr = _mb ? (_mb.querySelector('.modal') || _mb)
                  : document.querySelector('.screen.show');
  if (!scr) return { hits: [] };
  // Тост — ГЛАВНОЕ место, где владелец видит текст ошибки, и он лежит ВНЕ
  // `.screen` (`<div id="toast">` рядом с ним). Первая редакция мерки читала
  // только экран, отчитывалась «английского нет» на 207 экранах и была при
  // этом слепа именно к тосту: самопроверка кладёт строку в экран, поэтому
  // зелёная самопроверка ничего про тост не говорила.
  // Видимость тоста берём по его СОБСТВЕННОМУ признаку — классу `show`,
  // которым его показывает `toast()`. По computed opacity нельзя: на #toast
  // висит `transition:opacity .25s`, и сразу после добавления класса
  // вычисленная прозрачность ещё 0. Именно на это мерка и попалась: первая
  // редакция фильтровала по opacity и отчитывалась «английского нет», будучи
  // слепой к тосту; самопроверка это и показала словом «в тосте=false».
  const extra = [document.getElementById('toast')]
    .filter(el => el && el.classList.contains('show'));
  const MARK = /(?<![A-Za-z])(the|and|with|without|for|you|your|are|not|this|that|have|has|was|were|from|must|cannot|could|should|would|will|please|required|require|invalid|allowed|failed|unable|already|does|too|than|while|when|which|there|their|been|being|only|every|wait|seconds|minutes|retry|again|expired|unknown|missing|exists|denied|refused|closed|timeout|connect|connection|privileges|peer)(?![A-Za-z])/gi;
  // Имена собственные — не английская фраза. «Это внутренний отбор Infragram, а
  // не Telegram For You» и «Подключите свой кошелёк через TON Connect» уходили
  // в находки целиком из-за названий: в «For You» два служебных слова разом, а
  // «TON Connect» даёт слово-признак и три латинских слова. Вырезаем названия
  // ДО разбора — из настоящей английской фразы они не выпадут: там признаки
  // есть и помимо них.
  const NAMES = /\b(Telegram For You|TON Connect|TON Space|Bitrix24|Infragram|Telegram|Instagram|WhatsApp|Bitrix|TON|SSL|DNS|API|CRM|SMS|URL|HTTPS?|IP|ID)\b/g;
  // Ник — не фраза. `@my_shop_with_a_very_long_name1` содержит `with`, и три
  // ника подряд в списке аккаунтов давали «АНГЛИЙСКИЙ» на экране, где русский
  // текст безупречен: мерка читала чужое имя как английскую речь. Чинится
  // мерка, а не экран — переименовать ник владельца нельзя.
  const HANDLES = /@[A-Za-z0-9_.]+/g;
  // КОДЫ ОШИБОК ТELEGRAM (PEER_FLOOD, FLOOD_WAIT, CHAT_WRITE_FORBIDDEN) —
  // тоже не речь: это слово самого Telegram, и экран показывает его РЯДОМ с
  // русским объяснением (WEBHOOK_WHY в mini_app/bot_delivery.js). Убрать код
  // значит отнять у владельца строку, по которой ищется ответ; оставить —
  // получать находку на каждой карточке ошибки. Вырезаем до разбора: в
  // настоящей английской фразе признаки есть и помимо них.
  const CODES = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g;
  const t = [scr, ...extra].map(el => el.innerText || '').join('  ')
    .replace(/\s+/g, ' ').replace(HANDLES, ' ').replace(CODES, ' ')
    .replace(NAMES, ' ');
  const hits = [];
  for (const chunk of t.split(/(?<=[.!?·|])\s+|\s{2,}/)) {
    const marks = new Set((chunk.match(MARK) || []).map(w => w.toLowerCase()));
    const words = (chunk.match(/[A-Za-z]{2,}/g) || []).length;
    // Слова-признаки печатаем рядом с куском: без них подсказка «АНГЛИЙСКИЙ 1»
    // на строке без единого английского слова не поддаётся проверке — кусок
    // режется по девяноста знакам, а зацепка может быть дальше.
    if (marks.size >= 2 || (marks.size && words >= 3)) {
      hits.push('[' + [...marks].join(',') + '] ' + chunk.trim().slice(0, 90));
    }
  }
  // `toast` в ответе — это ЗНАМЕНАТЕЛЬ ветки тоста. Без него «английского нет»
  // не отличить от «во время замера тоста ни разу не было»: тост живёт 5
  // секунд на ошибке, обход меряет через 120–220 мс после открытия, и это
  // надо показывать числом, а не выводить из таймингов.
  return { hits, id: scr.id, toast: extra.some(el => el.id === 'toast') };
};

// Мёртвая кнопка: в `onclick` названа функция, которой в window нет вовсе.
// Вёрстку это не ломает, текст на экране правильный, и ни одна прежняя мерка
// такую кнопку не видит — а нажатие не делает ничего (в консоли
// «foo is not defined», которую владелец не открывает). Проверяется и экран,
// и окно: корень тот же, что у остальных мерок.
//
// Имя берётся ТОЛЬКО там, где перед ним нет точки: `UI.call(...)` — свойство
// объекта, его существование так не проверить, а `tg.HapticFeedback?.x()` и
// подавно. Ключевые слова и то, что вызывается как метод, отсеиваются, иначе
// мерка завалит отчёт находками о `if (` и `typeof`.
const DEAD_HANDLERS = () => {
  const _mb = document.querySelector('.mbg.show');
  const scr = _mb ? (_mb.querySelector('.modal') || _mb)
                  : document.querySelector('.screen.show');
  if (!scr) return { hits: [] };
  const KW = new Set(['if', 'for', 'while', 'switch', 'catch', 'return', 'typeof',
                      'function', 'new', 'delete', 'void', 'await', 'in', 'of',
                      'else', 'do', 'try', 'throw', 'case', 'this', 'Number',
                      'String', 'Boolean', 'Array', 'Object', 'JSON', 'Math',
                      'Date', 'RegExp', 'Promise', 'Set', 'Map', 'parseInt',
                      'parseFloat', 'encodeURIComponent', 'decodeURIComponent',
                      'isNaN', 'alert', 'confirm', 'prompt', 'event']);
  const seen = new Set();
  const hits = [];
  const nodes = [scr, ...scr.querySelectorAll('*')];
  for (const el of nodes) {
    for (const attr of ['onclick', 'onchange', 'oninput', 'onsubmit', 'onkeydown']) {
      const code = el.getAttribute && el.getAttribute(attr);
      if (!code) continue;
      for (const m of code.matchAll(/(^|[^.\w$'"`])([A-Za-z_$][\w$]*)\s*\(/g)) {
        const name = m[2];
        if (KW.has(name) || seen.has(name)) continue;
        seen.add(name);
        if (typeof window[name] !== 'function') {
          hits.push(name + '() в ' + attr + ' у '
            + (el.id ? '#' + el.id : el.className || el.tagName).toString().slice(0, 40));
        }
      }
    }
  }
  return { hits };
};

// Нечитаемый текст: контраст цвета надписи с её НАСТОЯЩИМ фоном (первый
// непрозрачный фон вверх по дереву) ниже 3:1. Отдельной функцией, а не
// телом вызова на месте: иначе её нечем проверить на себе, а мерка,
// которую нельзя проверить, молчит одинаково и когда чисто, и когда слепа.
// Два узла с одним id: `getElementById` отдаёт ПЕРВЫЙ, и экран, нарисовавший
// свой узел вторым, пишет в чужой — ошибка уходит в скрытый экран, кнопка
// гаснет не та. Разметка этого не показывает: экраны мини-аппа все лежат в
// документе сразу, а дубли приходят из разных модулей и из JS.
//
// Мерка смотрит НАСТОЯЩИЙ документ в конце обхода, когда все экраны уже
// нарисованы: так отпадает догадка «это две ветки одного экрана, вместе они
// не бывают» — если узлы в документе вместе, значит бывают.
// MINIAPP_TAP=1 — мелкое нажимаемое место: кнопка, ссылка или поле, чья
// нарисованная коробка меньше порога. Палец не попадает, и промах на телефоне
// выглядит как «приложение не отвечает».
//
// Порог — 24, нижняя граница WCAG 2.2 (2.5.8, уровень AA), а НЕ 44 из
// рекомендаций Apple. Проверено прогоном: по 44 жалуются 249 экранов из 258 —
// это весь язык оформления приложения (кнопки 34-42, чипы 32-42), и такой
// признак не находка, а шум. По 24 ловится ровно то, во что действительно
// нельзя попасть.
function TAP_TARGETS() {
  // Корень можно назначить снаружи: меню слева (`#navDrawer`) — не экран и не
  // окно, значит ни одна мерка его не видела, а в широкой раскладке оно стоит
  // на экране всегда и именно им владелец ходит по разделам.
  const _f = window.__MEASURE_ROOT && document.querySelector(window.__MEASURE_ROOT);
  const _mb = document.querySelector('.mbg.show');
  const scr = _f || (_mb ? (_mb.querySelector('.modal') || _mb)
                  : document.querySelector('.screen.show'));
  if (!scr) return [];
  const SEL = 'button,a[href],input,select,textarea,summary,[onclick],[role="button"],[role="tab"]';
  const out = [];
  for (const el of scr.querySelectorAll(SEL)) {
    if (el.disabled) continue;
    if (el.checkVisibility && !el.checkVisibility()) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || +cs.opacity < 0.3) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const MIN = Number(window.__TAP_MIN) || 24;
    if (r.width >= MIN && r.height >= MIN) continue;
    // Вложенное нажимаемое место: если нажимается и родитель, и он крупный,
    // палец всё равно попадает — это одна цель, а не маленькая.
    //
    // `label` здесь наравне с кнопками, и это не поблажка: нажатие по подписи
    // переключает её поле, то есть настоящая цель — вся строка. Без этого
    // мерка обвиняла каждую галочку в списках выбора аккаунтов и каналов
    // (`<label class="chk-row">` с галочкой внутри), а попасть по ним можно.
    const host = el.parentElement && el.parentElement.closest(SEL + ',label');
    if (host) {
      const hr = host.getBoundingClientRect();
      if (hr.width >= MIN && hr.height >= MIN) continue;
    }
    // Ссылка внутри предложения — исключение самого правила (WCAG 2.2, 2.5.8,
    // «Inline»): её высоту задаёт строка текста вокруг, и увеличить цель
    // нельзя, не разорвав абзац. Касается только настоящих `<a>`: `span` с
    // `onclick` — это кнопка, притворившаяся текстом, и исключение не её.
    if (el.tagName === 'A' && cs.display.indexOf('inline') === 0
        && el.parentElement && (el.parentElement.textContent || '').trim().length
           > (el.textContent || '').trim().length) continue;
    // Подпись рядом, а не вокруг: `<label for="…">` переключает поле так же.
    if (el.id) {
      const lab = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lab) {
        const lr = lab.getBoundingClientRect();
        if (lr.width >= MIN && lr.height >= MIN) continue;
      }
    }
    // Тип поля — часть находки: «input «»» не говорит читателю ничего, а
    // починка у галочки, переключателя и ползунка разная.
    out.push(Math.round(r.width) + '×' + Math.round(r.height) + ' '
      + el.tagName.toLowerCase()
      + (el.type ? '[' + el.type + ']' : '')
      + (el.className && typeof el.className === 'string'
         ? '.' + el.className.split(' ')[0] : '')
      + ' «' + (el.textContent || '').trim().slice(0, 18) + '»');
  }
  return out;
}

function DOUBLE_IDS() {
  const byId = new Map();
  for (const el of document.querySelectorAll('[id]')) {
    const k = el.id;
    if (!k) continue;
    if (!byId.has(k)) byId.set(k, []);
    byId.get(k).push(el);
  }
  const out = [];
  for (const [k, els] of byId) {
    if (els.length < 2) continue;
    // Где лежит каждый: по имени экрана или окна видно, чьи узлы столкнулись.
    const where = els.map((e) => {
      const host = e.closest('.screen, .mbg');
      return (host && host.id) || e.parentElement && e.parentElement.tagName.toLowerCase() || '?';
    });
    out.push(k + ' ×' + els.length + ' (' + [...new Set(where)].slice(0, 4).join(', ') + ')');
  }
  return out;
}

function LOW_CONTRAST() {
      const P = (c) => { const m = String(c).match(/rgba?\(([^)]+)\)/); if (!m) return null; const v = m[1].split(',').map(Number); return { r: v[0], g: v[1], b: v[2], a: v.length > 3 ? v[3] : 1 }; };
      const L = (c) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
      const over = (top, bot) => ({ r: top.r * top.a + bot.r * (1 - top.a), g: top.g * top.a + bot.g * (1 - top.a), b: top.b * top.a + bot.b * (1 - top.a), a: 1 });
      const bgOf = (el) => { const st = []; for (let e = el; e; e = e.parentElement) { const cs = getComputedStyle(e); if (cs.backgroundImage && cs.backgroundImage !== 'none' && !cs.backgroundImage.startsWith('radial')) return null; const c = P(cs.backgroundColor); if (c && c.a > 0) { st.push(c); if (c.a >= 0.99) break; } } let base = P(getComputedStyle(document.body).backgroundColor) || { r: 255, g: 255, b: 255, a: 1 }; for (let i = st.length - 1; i >= 0; i--) base = over(st[i], base); return base; };
      // Тот же корень, что у остальных мерок: при открытом окне мерить надо
      // его, а не экран под ним. С корнем `.screen.show` все 82 окна обхода
      // оставались непромеренными, и выглядело это как «нечитаемого нет».
      // Корень можно назначить снаружи — см. TAP_TARGETS.
      const _f = window.__MEASURE_ROOT && document.querySelector(window.__MEASURE_ROOT);
      const _mb = document.querySelector('.mbg.show');
      const scr = _f || (_mb ? (_mb.querySelector('.modal') || _mb)
                      : document.querySelector('.screen.show'));
      if (!scr) return [];
      const out = [];
      for (const el of scr.querySelectorAll('*')) {
        if (!el.childNodes.length || ![...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim().length > 1)) continue;
        const r = el.getBoundingClientRect(); if (!r.width || !r.height || r.bottom < 0 || r.top > innerHeight) continue;
        const cs = getComputedStyle(el); if (cs.visibility === 'hidden' || +cs.opacity < 0.3) continue;
        if (el.checkVisibility && !el.checkVisibility()) continue; // нутро свёрнутой `<details>` не нарисовано — контраст мерить не на чем
        const fg = P(cs.color), bg = bgOf(el); if (!fg || !bg) continue;
        const f = over(fg, bg); const a = L(f), b = L(bg); const k = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        if (k < 3) out.push(k.toFixed(2) + ' ' + el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : '') + ' «' + el.textContent.trim().slice(0, 30) + '» ' + cs.color + ' на ' + `rgb(${bg.r|0},${bg.g|0},${bg.b|0})`);
      }
      return out.slice(0, 6);
}

const GIBBERISH = () => {
  // Корень — окно, если открыто. Прежняя редакция читала только экран, и все
  // семьдесят одно окно оставались без мерки машинного текста: проход по
  // окнам звал одну мерку обрезки. `undefined` в окне владелец видит так же
  // хорошо, как на экране, а в окнах он вводит данные.
  const _mb = document.querySelector('.mbg.show');
  const scr = _mb ? (_mb.querySelector('.modal') || _mb)
                  : document.querySelector('.screen.show');
  if (!scr) return { hits: [] };
  const bad = ['undefined', 'NaN', '[object Object]', 'TypeError', 'ReferenceError',
               'Failed to fetch', 'Internal Server Error'];
  const t = (scr.innerText || '').replace(/\s+/g, ' ');
  const hits = [];
  for (const b of bad) {
    const i = t.indexOf(b);
    if (i >= 0) hits.push(b + ' « ' + t.slice(Math.max(0, i - 24), i + b.length + 16).trim() + ' »');
  }
  return { hits, id: scr.id };
};

// Самопроверка мерки машинного текста. Подсказок стало ноль — и ровно с этой
// минуты «подсказок нет» перестало что-либо означать: мерка могла ослепнуть
// тем же способом, каким ослепла мерка в окнах (корень не тот, текст не
// читается). Кладём на экран заведомо машинное слово и требуем его найти.
async function gibberishSelfCheck() {
  return page.evaluate((src) => {
    const gib = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const base = gib().hits.length;
    const bad = document.createElement('div');
    bad.textContent = 'заведомо undefined в тексте';
    scr.appendChild(bad);
    const caught = gib().hits.length > base;
    bad.remove();
    const restored = gib().hits.length === base;
    return { ran: true, caught, restored, base };
  }, GIBBERISH.toString());
}

// Самопроверка мерки мёртвых кнопок: подставляем кнопку с заведомо
// несуществующим обработчиком и убеждаемся, что она найдена, а живая — нет.
// Без второго направления мерка, находящая ВСЁ, тоже выглядела бы рабочей.
async function deadHandlerSelfCheck() {
  return page.evaluate((src) => {
    const dead = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const base = dead().hits.length;
    const bad = document.createElement('button');
    // Имя ЛАТИНИЦЕЙ: мерка берёт имена по `[A-Za-z_$][\w$]*`, и кириллическое
    // имя она не видит по построению — первая же самопроверка на этом и
    // сработала, объявив мерку слепой. Обработчики в приложении латиницей.
    bad.setAttribute('onclick', 'noSuchHandler7(1)');
    scr.appendChild(bad);
    const caught = dead().hits.length > base;
    bad.remove();
    const live = document.createElement('button');
    // `back` есть у приложения всегда: это кнопка «назад» каждого экрана.
    live.setAttribute('onclick', 'back()');
    scr.appendChild(live);
    const quiet = dead().hits.length === base;
    live.remove();
    const restored = dead().hits.length === base;
    return { ran: true, caught, quiet, restored, base };
  }, DEAD_HANDLERS.toString());
}

async function tapSelfCheck() {
  return page.evaluate((src) => {
    const tap = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const base = tap().length;
    // Заведомо непопадаемая цель: 10×10 поверх окна (мерка смотрит только
    // видимую часть). Своего нажимаемого родителя у неё нет — иначе она
    // законно считалась бы частью крупной цели.
    const bad = document.createElement('button');
    bad.style.cssText = 'position:fixed;top:10px;left:10px;z-index:9999;'
      + 'width:10px;height:10px;padding:0;min-width:0;min-height:0';
    bad.textContent = '.';
    scr.appendChild(bad);
    const caught = tap().length > base;
    bad.remove();
    // И обратная сторона: крупную цель мерка трогать не должна.
    const live = document.createElement('button');
    live.style.cssText = 'position:fixed;top:10px;left:10px;z-index:9999;'
      + 'width:60px;height:60px';
    live.textContent = 'ок';
    scr.appendChild(live);
    const quiet = tap().length === base;
    live.remove();
    return { ran: true, caught, quiet, restored: tap().length === base, base };
  }, TAP_TARGETS.toString());
}

async function contrastSelfCheck() {
  return page.evaluate((src) => {
    const low = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const base = low().length;
    // Заведомо нечитаемая надпись: серый по серому даёт около 1,3:1. Фон задаём
    // ЯВНО и непрозрачным — мерка идёт вверх по дереву до первого непрозрачного
    // фона, и без него она мерила бы по карточке, где этот серый читается.
    const bad = document.createElement('div');
    // Поверх окна: мерка берёт только то, что сейчас в видимой части, а
    // подвешенный в конец экрана `div` уезжает под нижний край, и первая
    // самопроверка объявила мерку слепой именно поэтому.
    bad.style.cssText = 'position:fixed;top:10px;left:10px;z-index:9999;'
      + 'padding:4px;background:#808080;color:#8a8a8a';
    bad.textContent = 'заведомо нечитаемая надпись';
    scr.appendChild(bad);
    const caught = low().length > base;
    bad.remove();
    // И обратная сторона: заведомо читаемую надпись мерка трогать не должна,
    // иначе её находки ничего не значат.
    const live = document.createElement('div');
    live.style.cssText = 'position:fixed;top:10px;left:10px;z-index:9999;'
      + 'padding:4px;background:#000000;color:#ffffff';
    live.textContent = 'заведомо читаемая надпись';
    scr.appendChild(live);
    const quiet = low().length === base;
    live.remove();
    return { ran: true, caught, quiet, restored: low().length === base, base };
  }, LOW_CONTRAST.toString());
}

async function selfCheck() {
  return page.evaluate((src) => {
    const clipped = new Function('return (' + src + ')()');
    const _mb = document.querySelector('.mbg.show');
    const scr = _mb ? (_mb.querySelector('.modal') || _mb)
                    : document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const bad = document.createElement('div');
    bad.style.cssText = 'width:900px;height:20px';
    bad.textContent = 'заведомо широкий элемент';
    scr.appendChild(bad);
    const caught = clipped().n > 0;
    bad.remove();
    const clean = clipped().n;
    const old = document.documentElement.scrollWidth > window.innerWidth;
    return { ran: true, caught, clean, old };
  }, CLIPPED.toString());
}

// Самопроверка мерки закрытого текста. Кладём на экран строку и прибиваем
// поверх неё полосу, как это делает `.sel-bar`, — мерка обязана её найти.
// Иначе «закрытого текста нет» ниже не значит ничего.
// Прокрутка в упор — ДВАЖДЫ, с паузой. Упор меняет саму страницу: на конце
// списка появляется кнопка «наверх», и обработчик прокрутки добавляет экрану
// запас под неё. Обработчик вызывается не в том же такте, что присвоение
// `scrollTop`, поэтому первый проход возвращал «доехали», а к моменту мерки
// ящик уже снова был не в упоре — ровно на высоту нового запаса. Так появились
// три находки «закрыто под кнопкой наверх» уже ПОСЛЕ того, как запас завели:
// чинилось приложение, а врала мерка.
// Два прохода с паузой оказались слабее нужного: макет оседает не за один
// такт, и «доехали» со второго прохода тоже бывало промежуточным. Поэтому
// въезд в упор остался ОДИН на весь обход — `scrollSettled`, который крутит,
// пока высота содержимого растёт (14.12.2026, слияние двух веток: двери было
// две, и правка одной не трогала вторую).
async function scrollToEnd() {
  return scrollSettled(page);
}

// Окно прокручивается ВНУТРИ СЕБЯ: `.modal{max-height:85vh;overflow-y:auto}`.
// Экран обход доводит до упора, а окно не доводил ни разу, и мерка контраста
// отбрасывает всё, что сейчас не в окне (`r.bottom < 0 || r.top > innerHeight`).
// То есть у каждого длинного окна хвост не мерился вовсе — а именно в окнах
// владелец вводит данные, и там больше всего подписей мелким шрифтом.
const MODAL_SCROLL = () => {
  const mb = document.querySelector('.mbg.show');
  if (!mb) return { ran: false };
  const el = mb.querySelector('.modal') || mb;
  const over = el.scrollHeight - el.clientHeight;
  if (over <= 1) return { ran: true, overflow: false, over: 0 };
  el.scrollTop = el.scrollHeight;
  return { ran: true, overflow: true, over,
           atEnd: el.scrollHeight - el.clientHeight - el.scrollTop <= 2 };
};

async function scrollModalToEnd() {
  const r = await page.evaluate((src) => new Function('return (' + src + ')()')(),
    MODAL_SCROLL.toString());
  if (r.overflow) await page.waitForTimeout(80);
  return r;
}

// Самопроверка мерки контраста в хвосте окна. Она проверяет обе стороны сразу
// и ровно то, ради чего прокрутка появилась: подложенная нечитаемая строка в
// конце окна НЕ должна находиться до прокрутки и ОБЯЗАНА находиться в упоре.
// Если бы она находилась и до прокрутки, прокрутка была бы лишней; если не
// находится и после, мерка хвоста окна не видит.
async function modalContrastSelfCheck() {
  return page.evaluate((src) => {
    const low = new Function('return (' + src + ')()');
    const mb = document.querySelector('.mbg.show');
    if (!mb) return { ran: false };
    const el = mb.querySelector('.modal') || mb;
    const bad = document.createElement('div');
    bad.style.cssText = 'background:#808080;color:#8a8a8a;padding:4px';
    // Метка стоит ПЕРВЫМ словом: находка печатает только первые 30 знаков
    // текста, и метка в конце фразы в неё не попадала — самопроверка
    // объявляла мерку слепой, хотя слепой была она сама.
    bad.textContent = 'xvostOkna заведомо нечитаемая строка';
    el.appendChild(bad);
    // Приписанная строка сама делает окно длиннее окна экрана — иначе ниже
    // сгиба её не окажется и проверять будет нечего.
    bad.style.marginTop = (window.innerHeight + 40) + 'px';
    el.scrollTop = 0;
    const has = () => low().some((h) => h.indexOf('xvostOkna') >= 0);
    const before = has();
    el.scrollTop = el.scrollHeight;
    const after = has();
    bad.remove();
    el.scrollTop = 0;
    return { ran: true, below: !before, caught: after };
  }, LOW_CONTRAST.toString());
}

async function coveredSelfCheck() {
  // Сначала в упор, как и всякий замер этой меркой. Иначе фон самопроверки
  // считается на непрокрученном экране и показывает находки, которых нет:
  // в режиме пустых данных он печатал «своих находок на экране: 3», тогда как
  // весь обход на тех же данных не нашёл ни одной. Число, которое ничего не
  // значит, стоит рядом с числами, которые значат, — и выглядит так же.
  await scrollToEnd();
  await page.waitForTimeout(80);
  return page.evaluate((src) => {
    const covered = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    // Три замера, а не два. Сравнивать «с полосой» с нулём нельзя: на экране
    // бывают и настоящие находки. Сравнивать с фоном БЕЗ подопытной строки
    // тоже мало — на 320 подопытное место само лежит под настоящей полосой, и
    // строка там закрыта независимо от нашей. Поэтому: фон, фон со строкой,
    // и только потом строка под полосой.
    const base = covered().n;
    const line = document.createElement('div');
    // `position:fixed` внутри экрана НЕ привязан к окну: у `.screen` своё
    // преобразование (слайд-анимация), и оно становится содержащим блоком —
    // подопытная строка уезжала за край (замерено: прямоугольник −4484..−4460
    // при окне 844), то есть никогда не попадала под полосу. Самопроверка при
    // этом показывала «найдено=true», потому что полоса накрывала ДРУГОЕ, уже
    // имевшееся на экране место. Считаем координату в системе самого экрана:
    // 220 пикселей над нижним краем окна.
    line.style.cssText = 'position:absolute;left:20px;width:180px;height:24px;z-index:1';
    line.style.top = Math.round(scr.scrollTop + window.innerHeight - 220) + 'px';
    line.textContent = 'заведомо закрытая строка';
    scr.appendChild(line);
    const withLine = covered().n;
    const bar = document.createElement('div');
    bar.style.cssText = 'position:fixed;left:0;right:0;bottom:180px;height:60px;'
      + 'background:#123;z-index:999';
    document.body.appendChild(bar);
    const caught = covered().n > withLine;
    bar.remove();
    line.remove();
    // Всё снято — находок должно стать ровно столько же, сколько было.
    const restored = covered().n === base;
    return { ran: true, caught, restored, base };
  }, COVERED.toString());
}

// Упор прокрутки берётся НЕ с одного прохода: содержимое экрана дорастает уже
// после прокрутки (ленивые блоки главной, догрузка списков, запас снизу под
// плавающую кнопку), и замер, снятый сразу, видит хвост, до которого просто
// ещё не докрутили. Так родилась находка «span.sec-btn под span.tab-ico «Все
// →»» на главной: в браузере на том же окне (390×844) при осевшем содержимом
// `.sb` честно держит запас 74px, полоса начинается на 786, содержимое
// кончается на 770 — закрытого нет ничего. Проверено руками 14.12.2026.
//
// Поэтому: крутим, ждём, крутим снова — пока высота содержимого растёт, и
// находку засчитываем только если она пережила ВТОРОЙ замер на осевшем
// макете. Один замер — это замер момента, а не вёрстки.
async function scrollSettled(page) {
  let se = null, prev = -1;
  for (let round = 0; round < 4; round++) {
    se = await page.evaluate((src) => new Function('return (' + src + ')()')(), SCROLL_END.toString());
    await page.waitForTimeout(120);
    const h = await page.evaluate(() => {
      const scr = document.querySelector('.screen.show');
      return scr ? scr.scrollHeight + (document.scrollingElement ? document.scrollingElement.scrollHeight : 0) : 0;
    });
    if (h === prev) break;
    prev = h;
  }
  return se || { ran: false, atEnd: false, boxes: 0, stuck: [] };
}

// Замер закрытого текста на осевшем макете, подтверждённый повтором.
async function measureCovered(page) {
  const se = await scrollSettled(page);
  if (!se.atEnd) return { cv: { n: 0, worst: [], stuck: true }, se };
  const first = await page.evaluate((src) => new Function('return (' + src + ')()')(), COVERED.toString());
  if (!first.n) return { cv: first, se };
  await page.waitForTimeout(200);
  await scrollSettled(page);
  const second = await page.evaluate((src) => new Function('return (' + src + ')()')(), COVERED.toString());
  // Пережившие оба замера — и есть находка; остальное было состоянием момента.
  const stay = (second.worst || []).filter(w => (first.worst || []).includes(w));
  return { cv: { n: Math.min(first.n, second.n), worst: stay.length ? stay : (second.worst || []) }, se };
}

let selScreens = 0;                // на скольких экранах удалось выделить строки
const scrollStuck = [];            // где прокрутка не дошла до упора

// Полоса действий над выделением (`.sel-bar`) лежит поверх списка и
// показывается, только когда что-то выделено. Пока обход ничего не выделял,
// самый вероятный случай закрытого текста мерке был не виден. Нажимаем ту же
// ссылку «Все», что и владелец: показать полосу руками через `display` значило
// бы померить состояние, в котором приложение не бывает.
//
// Зовётся и из прохода по открывашкам, и из прохода по вкладкам. Первый раз
// проход стоял только в открывашках, и знаменатель это показал: полос
// выделения в разметке три, а сработала одна — две другие живут на вкладках
// «Аккаунты» и «Боты», куда проход по открывашкам не заходит.
async function coveredWithSelection() {
  // Нажатия «Все» мало: полоса показывается не от выделения, а от РЕЖИМА
  // выбора, который включает отдельная кнопка. Пока проход жал только «Все»,
  // знаменатель говорил «выделили на двух экранах», а полоса не появлялась ни
  // разу — то есть мерить было нечего, а выглядело как мерили.
  const shown = await page.evaluate(() => {
    const scr = document.querySelector('.screen.show');
    if (!scr) return false;
    const vis = (el) => !!el && el.getBoundingClientRect().height > 4;
    if (!scr.querySelector('.sel-bar')) return false;
    if (!vis(scr.querySelector('.sel-bar'))) {
      // По ИМЕНИ обработчика, а не по тексту кнопки. Текст искали как
      // «…Выбрать» в конце — и знаменатель показал «2» при трёх полосах:
      // у каналов кнопка называется «☑️ Выбрать каналы». Подбирать условие
      // под надписи значит ждать следующей надписи; режим выбора включает
      // функция, и имя у неё одно на все три экрана.
      const on = [...scr.querySelectorAll('[onclick]')].find(
        e => /toggle\w*SelMode\(/.test(e.getAttribute('onclick') || ''));
      if (on) on.click();
    }
    const all = [...scr.querySelectorAll('.sel-bar-link')]
      .find(e => (e.textContent || '').trim() === 'Все');
    if (all) all.click();
    return vis(scr.querySelector('.sel-bar'));
  });
  // Считаем экраны, где полоса ДЕЙСТВИТЕЛЬНО показалась, а не где нашлась
  // ссылка: знаменатель, считающий нажатия, не знает, что из них вышло.
  if (!shown) return null;
  selScreens++;
  await page.waitForTimeout(140);
  const se = await scrollToEnd();
  await page.waitForTimeout(80);
  const sv = se.atEnd
    ? await page.evaluate((src) => new Function('return (' + src + ')()')(), COVERED.toString())
    : { n: 0, worst: [] };
  if (!se.atEnd) scrollStuck.push('выделение');
  if (process.env.MINIAPP_SHOT_DIR) {
    // Снимок именно этого состояния: находку «закрыто при выделении» иначе
    // нечем посмотреть — обычные снимки обхода сняты до нажатия «Все».
    const id = await page.evaluate(() => {
      const el = document.querySelector('.screen.show');
      return el ? el.id : 'none';
    });
    await page.screenshot({ path: path.join(process.env.MINIAPP_SHOT_DIR, `sel_${id}.png`) });
  }
  return sv.n ? `ЗАКРЫТО ПРИ ВЫДЕЛЕНИИ ${sv.n}: ` + sv.worst.join(' ; ') : null;
}

// Четыре экрана обход не показывал — и не потому, что они сломаны. Их
// открывашка требует состояния, которое в живом приложении оставляет
// ПРЕДЫДУЩИЙ экран: выбранный бот, отмеченные подарки, загруженный список
// сегментов. Вызов «с нуля» упирается в `if (!CUR_BOT) return;` — экран
// честно не открывается, и обход честно его не считает.
//
// Затравка ставит ровно то состояние, которое ставит приложение, и ничего
// больше: подделывать здесь ДАННЫЕ экрана нельзя — мерка мерила бы подделку.
// Переменные объявлены через `let` на верхнем уровне, то есть в window их нет;
// присваивание без объявления попадает в то самое связывание.
//
// Если затравка перестанет работать (переменную переименовали), экран снова
// пропадёт из охвата — поэтому ниже на каждую затравку есть самопроверка: не
// открылся засеянный экран — отчёт кричит, а не возвращается молча к прежним
// «не показано: 4».
const SEED = {
  openArScreen: () => { CUR_BOT = { id: 1, name: 'Бот' }; },
  giftsTransferStart: () => {
    GIFT_ROWS = [{ id: 1, stars_cost: 50, title: 'Подарок' }];
    GIFT_SEL = new Set([0]);
  },
  openAudSegment: () => {
    _AUD_SEGMENTS = [{ key: 'a', name: 'Сегмент А' }, { key: 'b', name: 'Сегмент Б' }];
  },
  // Списки имущества пользователя открываются с экрана пользователя и помнят,
  // о КОМ речь, в ADM_UD_ID. Без затравки открывашка законно выходит сразу, и
  // обход числил бы экран непоказанным — не найдя в нём ни находки, ни данных.
  openAdminUserAssets: () => { ADM_UD_ID = 1001; },
  // Правка контакта открывается с его карточки и помнит, о КОМ речь, в
  // CURRENT_CONTACT_ID. Без затравки открывашка законно выходит сразу, и
  // экран правки не показывался ни разу: ни одной мерки по нему не было.
  editContact: () => { CURRENT_CONTACT_ID = '00000000-0000-4000-8000-000000000001'; },
  // Правка цели живёт на экране цели и читает уже загруженную цель из GP.goal.
  // Заглушка отдаёт на любой URL один и тот же общий объект, и `progress` в нём
  // нет — без затравки обход сообщал «THREW: reading 'current'», то есть
  // находку о себе, а не о приложении.
  gpEditGoal: () => {
    GP.goal = {
      id: 1, name: 'Рост канала', state_ru: 'Идём по плану', status: 'live',
      deadline_ru: '20 января',
      progress: { current: 1200, baseline: 900, target: 2000, remaining: 800,
                  days_left: 24, need_per_day: 34, pace: 31, pct: 60, state: 'ok',
                  verdict: 'Темп держится.' },
      today: [], history: [],
    };
  },
};

if (sweepMode) {
  // Строка списка — либо `имя`, либо `имя|аргумент`. Второй вид — ПРОБНЫЙ
  // вызов: функция требует id сущности, заглушка отдаёт одни и те же данные на
  // любой URL, поэтому экран детали рисуется при любом id. Падение такого
  // вызова — не находка, а непокрытый экран: он виден в строке охвата.
  const fns = fs.readFileSync(sweepList, 'utf8').split('\n').map(s => s.trim()).filter(Boolean)
    .map(line => {
      // `имя[|1…][ s-экран]`. Хвост после пробела — экран, который открывашка
      // показывает своим `push`; без него обход засчитывал ЛЮБОЙ появившийся
      // экран, в том числе чужой.
      const [call, want] = line.split(/\s+/);
      const [name, ...args] = call.split('|');
      return { name, args, want: want || null, probe: args.length > 0 };
    });
  const sc = await selfCheck();
  console.log(`самопроверка мерки: заведомо обрезанный элемент найден=${sc.caught}`
    + ` | прежняя мерка (scrollWidth) его видит=${sc.old}`);
  if (!sc.caught) {
    console.log('МЕРКА СЛЕПА — «обрезки нет» ниже ничего не означает');
    process.exitCode = 2;
  }
  if (emptyMode) {
    // Мерка немоты тоже обязана показать, что видит. Прячем у показанного
    // экрана всё, кроме шапки, и она должна насчитать ноль знаков.
    const ms = await page.evaluate((src) => {
      const mute = new Function('return (' + src + ')()');
      const scr = document.querySelector('.screen.show');
      if (!scr) return { ran: false };
      const hid = [];
      for (const el of scr.children) {
        if (el.classList && el.classList.contains('hdr')) continue;
        hid.push([el, el.style.display]); el.style.display = 'none';
      }
      const silent = mute().len === 0;
      hid.forEach(([el, d]) => { el.style.display = d; });
      return { ran: true, silent, back: mute().len };
    }, MUTE.toString());
    console.log(`самопроверка мерки немоты: заведомо немой экран найден=${ms.silent}`
      + ` | текст вернулся=${ms.back > 0}`);
    if (!ms.silent || !(ms.back > 0)) {
      console.log('МЕРКА НЕМОТЫ СЛЕПА — «немых экранов нет» ничего не означает');
      process.exitCode = 2;
    }
  }
  // Мерка действий тоже обязана показать, что видит: гасим у показанного
  // экрана все действия и требуем ноль, потом возвращаем и требуем больше
  // нуля. Без этого «мёртвых экранов нет» не значит ничего.
  const as_ = await page.evaluate((src) => {
    const act = new Function('return (' + src + ')()');
    const scr = document.querySelector('.screen.show');
    if (!scr) return { ran: false };
    const before = act().acts;
    const hid = [];
    for (const n of scr.querySelectorAll('button, input, select, textarea, a[href], [onclick], .btn, .chip, .seg-opt, .tap, .toggle, .switch')) {
      hid.push([n, n.style.display]); n.style.display = 'none';
    }
    const silent = act().acts === 0;
    hid.forEach(([n, d]) => { n.style.display = d; });
    return { ran: true, silent, before, back: act().acts };
  }, ACTIONS.toString());
  console.log(`самопроверка мерки действий: экран без действий найден=${as_.silent}`
    + ` | действия вернулись=${as_.back > 0} (было ${as_.before})`);
  if (!as_.ran || !as_.silent || !(as_.back > 0)) {
    console.log('МЕРКА ДЕЙСТВИЙ СЛЕПА — «мёртвых экранов нет» ничего не означает');
    process.exitCode = 2;
  }
  // Ответчик на своё окно ввода обязан показать, что он живой: иначе «находок
  // нет» не отличить от «окно ни разу не появилось», а разница в том, прошла
  // ли мерка через функции, которые спрашивают название.
  const ap_ = await page.evaluate(() => {
    const bg = document.createElement('div');
    bg.className = 'mbg show';
    bg.innerHTML = '<div class="modal"><input id="_apf" class="input-l" type="text">'
      + '<button id="_apo">ОК</button></div>';
    let pressed = false;
    document.body.appendChild(bg);
    bg.querySelector('#_apo').addEventListener('click', () => { pressed = true; });
    return new Promise(res => setTimeout(() => {
      const value = (document.getElementById('_apf') || {}).value || '';
      try { document.body.removeChild(bg); } catch (_) {}
      res({ pressed, value });
    }, 120));
  });
  console.log(`самопроверка ответчика на своё окно ввода: «ОК» нажата=${ap_.pressed}`
    + ` | значение подставлено=${Boolean(ap_.value)}`);
  if (!ap_.pressed) {
    console.log('ОТВЕТЧИК НА ОКНО ВВОДА МОЛЧИТ — «НЕ ВЕРНУЛАСЬ» у функций '
      + 'с вопросом ничего не означает');
    process.exitCode = 2;
  }
  // Признак состояния ошибки тоже обязан показать, что видит: кладём на экран
  // разметку ошибки и требуем признак, снимаем — и требуем его отсутствия.
  //
  // Проверяем НЕ на живом экране, а на своей пустой площадке. В режиме сбоя
  // (MINIAPP_FAIL) живой экран сам в состоянии ошибки — всё отвечает
  // пятисоткой, — и третий корень («спокойная пустота отличена от ошибки»)
  // проваливался всегда: `erred` находит `.err-msg` в любом месте экрана, и
  // чужая разметка ошибки, уже лежавшая там, перебивала подложенную
  // спокойную пустоту. Отчёт писал «ПРИЗНАК ОШИБКИ СЛЕП», то есть объявлял
  // негодной мерку — а негодной была площадка. Ровно в том режиме, ради
  // которого признак и нужен (кто промолчал в ответ на сбой), самопроверка
  // не значила ничего.
  const es_ = await page.evaluate((src) => {
    const act = new Function('return (' + src + ')()');
    const real = document.querySelector('.screen.show');
    if (!real) return { ran: false };
    // ACTIONS читает `.screen.show`, поэтому площадку надо не просто создать,
    // а сделать единственной показанной — и вернуть всё как было.
    real.classList.remove('show');
    const scr = document.createElement('div');
    scr.className = 'screen show';
    scr.id = 's-selfcheck-erred';
    document.body.appendChild(scr);
    const finish = (r) => {
      scr.remove();
      real.classList.add('show');
      return r;
    };
    const base = act().erred;
    const baseBlank = act().blank;
    if (base || baseBlank) {
      // Пустая площадка ни ошибкой, ни пустотой быть не может. Если может —
      // мерка читает что-то вне экрана, и дальше проверять нечего.
      return finish({ ran: true, base, dirty: true });
    }
    const box = document.createElement('div');
    box.className = 'err-msg';
    box.innerHTML = '<div class="err-msg-ico">⚠️</div><div class="err-msg-txt">проверка</div>';
    scr.appendChild(box);
    const caught = act().erred;
    box.remove();
    // Второй корень — спокойное пустое состояние со значком ошибки: именно так
    // показывают ошибку детальные экраны.
    const emp = document.createElement('div');
    emp.className = 'empty';
    emp.innerHTML = '<div class="empty-ico">⚠️</div><div class="empty-txt">проверка</div>';
    scr.appendChild(emp);
    const caughtEmpty = act().erred;
    emp.remove();
    // Третий корень — СПОКОЙНОЕ пустое состояние: та же разметка, но значок не
    // ошибки. Признак обязан назвать её пустотой и НЕ назвать ошибкой, иначе
    // «пустых экранов нет» и «ошибок нет» оба ничего не значат.
    const calm = document.createElement('div');
    calm.className = 'empty';
    calm.innerHTML = '<div class="empty-ico">💬</div><div class="empty-txt">проверка</div>';
    scr.appendChild(calm);
    const r3 = act();
    const caughtBlank = r3.blank && !r3.erred;
    calm.remove();
    return finish({ ran: true, base, caught, caughtEmpty, caughtBlank,
                    restored: act().erred === base && act().blank === baseBlank });
  }, ACTIONS.toString());
  // Признак «сказал о сбое своими словами» тоже обязан показать, что видит:
  // фраза сервера на чистой площадке должна находиться, а без неё — нет.
  // Без этого «сбой нигде не скрыт» значило бы ровно столько же, сколько
  // прежнее «ошибок нет» в режиме, где мерка была слепа.
  if (failMode) {
    const ps_ = await page.evaluate(({ tsrc, phrase }) => {
      const txt = new Function('return (' + tsrc + ')()');
      const real = document.querySelector('.screen.show');
      if (!real) return { ran: false };
      real.classList.remove('show');
      const scr = document.createElement('div');
      scr.className = 'screen show';
      document.body.appendChild(scr);
      const fin = (r) => { scr.remove(); real.classList.add('show'); return r; };
      const base = txt().text.indexOf(phrase) >= 0;
      const d = document.createElement('div');
      d.textContent = 'что-то ' + phrase + ' и дальше';
      scr.appendChild(d);
      const found = txt().text.indexOf(phrase) >= 0;
      d.remove();
      return fin({ ran: true, base, found, gone: txt().text.indexOf(phrase) < 0 });
    }, { tsrc: SCREEN_TEXT.toString(), phrase: FAIL_PHRASE });
    // Список слов о сбое обязан ловить чужие формулировки и НЕ ловить
    // спокойную пустоту: иначе он не смягчает приговор, а отменяет его.
    const ownWords = ['Не удалось загрузить', 'Категории недоступны',
                      'Список не подтверждён'].every(saidFail);
    const calmQuiet = ['Пока ничего нет', 'Нет данных', 'Показывать нечего',
                       'Проблемных ресурсов нет', 'Попыток не было'].every((t) => !saidFail(t));
    console.log(`самопроверка слов о сбое: фраза сервера найдена=${ps_.found}`
      + ` | после снятия её нет=${ps_.gone} (своё состояние ${ps_.base})`
      + ` | чужие слова о неудаче ловятся=${ownWords}`
      + ` | спокойная пустота не ловится=${calmQuiet}`);
    if (!ps_.ran || !ps_.found || !ps_.gone || ps_.base || !ownWords || !calmQuiet) {
      console.log('ПРИЗНАК СЛОВ О СБОЕ СЛЕП — «сбой нигде не скрыт» ничего не означает');
      process.exitCode = 2;
    }
  }
  console.log(`самопроверка признака ошибки: разметка ошибки найдена=${es_.caught}`
    + ` | пустое состояние со значком найдено=${es_.caughtEmpty}`
    + ` | спокойная пустота отличена от ошибки=${es_.caughtBlank}`
    + ` | после снятия столько же=${es_.restored} (своё состояние ${es_.base})`);
  if (es_.dirty) {
    console.log('ПЛОЩАДКА САМОПРОВЕРКИ НЕ ЧИСТА — признак читает что-то вне экрана');
  }
  if (!es_.ran || es_.dirty || !es_.caught || !es_.caughtEmpty || !es_.caughtBlank
      || !es_.restored) {
    console.log('ПРИЗНАК ОШИБКИ СЛЕП — «экранов с ошибкой нет» ничего не означает');
    process.exitCode = 2;
  }
  const dhs = await deadHandlerSelfCheck();
  console.log(`самопроверка мерки мёртвых кнопок: заведомо мёртвая найдена=${dhs.caught}`
    + ` | живая не найдена=${dhs.quiet}`
    + ` | после снятия столько же=${dhs.restored} (своё состояние ${dhs.base})`);
  if (!dhs.ran || !dhs.caught || !dhs.quiet || !dhs.restored || dhs.base) {
    console.log('МЕРКА МЁРТВЫХ КНОПОК СЛЕПА — «мёртвых кнопок нет» ничего не означает');
    process.exitCode = 2;
  }
  if (process.env.MINIAPP_TAP) {
    const ts = await tapSelfCheck();
    console.log(`самопроверка мерки мелких целей: заведомо мелкая найдена=${ts.caught}`
      + ` | крупная не найдена=${ts.quiet}`
      + ` | после снятия столько же=${ts.restored} (своё состояние ${ts.base})`);
    if (!ts.ran || !ts.caught || !ts.quiet || !ts.restored) {
      console.log('МЕРКА МЕЛКИХ ЦЕЛЕЙ СЛЕПА — «мелких нет» ничего не означает');
      process.exitCode = 2;
    }
  }
  if (process.env.MINIAPP_CONTRAST) {
    const cs = await contrastSelfCheck();
    console.log(`самопроверка мерки контраста: заведомо нечитаемая найдена=${cs.caught}`
      + ` | читаемая не найдена=${cs.quiet}`
      + ` | после снятия столько же=${cs.restored} (своё состояние ${cs.base})`);
    if (!cs.ran || !cs.caught || !cs.quiet || !cs.restored) {
      console.log('МЕРКА КОНТРАСТА СЛЕПА — «нечитаемого текста нет» ничего не означает');
      process.exitCode = 2;
    }
  }
  const gs = await gibberishSelfCheck();
  console.log(`самопроверка мерки машинного текста: заведомо машинное слово`
    + ` найдено=${gs.caught} | после снятия подсказок столько же=${gs.restored}`);
  if (!gs.caught || !gs.restored) {
    console.log('МЕРКА МАШИННОГО ТЕКСТА СЛЕПА — «подсказок нет» ничего не означает');
    process.exitCode = 2;
  }
  {
    // Мерка английского работает во ВСЕХ режимах (в режиме английской ошибки —
    // находкой, иначе подсказкой), поэтому и доказывать, что она видит, она
    // обязана во всех: иначе «английского нет» значит ровно столько же,
    // сколько прежнее «h-overflow: OK», то есть ничего. Кладём на экран
    // заведомо английскую фразу.
    const es = await page.evaluate((src) => {
      const en = new Function('return (' + src + ')()');
      const scr = document.querySelector('.screen.show');
      const toast = document.getElementById('toast');
      if (!scr || !toast) return { ran: false };
      const base = en().hits.length;
      const PHRASE = 'the account is not allowed to do that';
      // Корень первый — экран.
      const bad = document.createElement('div');
      bad.textContent = PHRASE;
      scr.appendChild(bad);
      const onScreen = en().hits.length > base;
      bad.remove();
      // Корень второй — ТОСТ, ровно так, как его показывает `toast()`:
      // своим текстом и классом `show`. Из-за него мерка и была слепа.
      const hadShow = toast.classList.contains('show');
      const hadHtml = toast.innerHTML;
      toast.innerHTML = '<span class="toast-msg"></span>';
      toast.firstChild.textContent = PHRASE;
      toast.classList.add('show');
      const inToast = en().hits.length > base;
      toast.innerHTML = hadHtml;
      if (!hadShow) toast.classList.remove('show');
      return { ran: true, caught: onScreen, inToast,
               restored: en().hits.length === base, base };
    }, ENGLISH.toString());
    console.log(`самопроверка мерки английского: заведомо английская фраза`
      + ` найдена на экране=${es.caught} | в тосте=${es.inToast}`
      + ` | после снятия столько же=${es.restored}`
      + ` | своих находок: ${es.base}`);
    if (!es.caught || !es.inToast || !es.restored) {
      console.log('МЕРКА АНГЛИЙСКОГО СЛЕПА — «английского нет» ничего не означает');
      process.exitCode = 2;
    }
  }
  const cs = await coveredSelfCheck();
  console.log(`самопроверка мерки закрытого текста: заведомо закрытая строка`
    + ` найдена=${cs.caught} | после снятия находок столько же=${cs.restored}`
    + ` | своих находок на экране: ${cs.base}`);
  if (!cs.caught || !cs.restored) {
    console.log('МЕРКА ЗАКРЫТОГО ТЕКСТА СЛЕПА — «закрытого нет» ничего не означает');
    process.exitCode = 2;
  }
  const report = [];
  const acts = new Map();      // экран → сколько на нём действий
  const seen = new Set();          // какие экраны обход ДЕЙСТВИТЕЛЬНО показал
  const mute = [];                 // открывашки, не открывшие ничего
  const probeDead = [];            // то же, но у вызовов с подставленным id
  const hints = [];                // машинный текст: подсказка, не находка
  // Знаменатель мерки скрытого сбоя: скольким открывашкам пятисотка вообще
  // досталась, и скольким из них она досталась незамеченной. Без него «сбой
  // никто не скрыл» не отличить от «пятисоток никому не отдали» — а после
  // перехода на метку по открывашке ошибиться здесь стало куда легче:
  // достаточно не поставить метку, и находок не будет никогда.
  let gotFail = 0, hidFailTotal = 0;
  const seedDead = [];             // затравка есть, а экран всё равно не открылся
  const torn = [];                 // вызовы, на которых обход сорвался (перезагрузка страницы)
  let probesShown = 0, probesTotal = 0;
  for (const { name: fn, args, want, probe } of fns) {
    live = [];
    if (probe) probesTotal++;
    // Какой экран показан ДО вызова. Без этого «показалось 57 из 57» было
    // неправдой: упавшая открывашка оставляет на виду прежний экран, и в
    // зачёт шёл он. Числитель, который считает чужую работу своей, не лучше
    // отсутствующего знаменателя.
    const beforeId = await page.evaluate(() => {
      const el = document.querySelector('.screen.show');
      return el ? el.id : null;
    });
    // Пробный вызов пробует подставленный id, а БЕЗ аргументов — только если
    // с ним экран не открылся. Порядок именно такой, и он важен в обе стороны.
    // Единственный параметр открывашки — не всегда id: у целого семейства
    // (openNarrative, openNewUsers, openPresencePacks и ещё с десяток) он
    // зовётся `keep` и значит «догрузить страницу, экран не открывать» —
    // подставленная туда единица экран не откроет, и спасает вызов без
    // аргументов. Но обратный порядок ломает семейство, где id ОБЯЗАТЕЛЕН:
    // `openOpDetail()` без него тоже «открывает» экран — с заголовком
    // «Операция #undefined» и телом «не найдена». Экран засчитан, а показали
    // мы пустышку. Поэтому сначала id, и только потом — без него.
    // Имя открывашки кладём В СТРАНИЦУ до вызова: подменённый fetch метит им
    // каждую отданную пятисотку, и находка считает только свои. Общий счётчик
    // тоже обнуляем — он остаётся знаменателем «страница вообще получала
    // пятисотки».
    // Только MINIAPP_FAIL: мерка скрытого сбоя живёт под `if (failMode &&
    // opened)` и в режиме английской ошибки не работает НАМЕРЕННО. Там признак
    // «сказал о сбое» ничего бы не значил: тело ошибки по-английски, слова
    // `saidFail` русские, и любой экран, честно показавший английскую фразу,
    // числился бы скрывшим сбой. Этот случай ловит мерка английского, и ловит
    // как находку. Попытка включить метку «и там тоже» дала строку знаменателя
    // с нулём и код возврата 2 на пустом месте — мерка отчитывалась о замере,
    // которого в этом режиме нет.
    if (failMode) {
      await page.waitForTimeout(150);
      await page.evaluate((f) => { window.__failServed = 0; window.__sweepFn = f; }, fn);
    }
    if (SEED[fn]) await page.evaluate(SEED[fn]);
    const attempts = probe ? [args, []] : [[]];
    let r = {};
    for (const a of attempts) {
      // Вызов открывашки — в try: если страница перезагрузится в середине
      // (так делал ретрай SDK Телеграма), Playwright рушит ВЕСЬ прогон, и
      // отчёта нет вообще. Сорванный вызов — это один непокрытый экран, он
      // виден в строке охвата; терять из-за него остальные двести нельзя.
      try {
        // Потолок ждём ВНУТРИ страницы, а не снаружи: открывашка, которая не
        // возвращается (висящий `await api(...)`), оставляет обещание
        // неразрешённым, и Playwright рано или поздно сообщает «Resulting
        // promise was garbage collected» — то есть рушит ВЕСЬ прогон из-за
        // одного экрана, и выглядит это как перезагрузка страницы, хотя
        // никакой навигации не было. Такой экран — находка сама по себе:
        // пользователь остался бы на спиннере навсегда. Поэтому ждём
        // ограниченно и возвращаем `hung`, а не висим.
        r = await page.evaluate(async ({ name, a, ms }) => {
          if (typeof window[name] !== 'function') return { missing: true };
          let timer = null;
          const capped = new Promise((res) => { timer = setTimeout(() => res({ hung: ms }), ms); });
          const call = (async () => {
            try { await window[name](...a); return {}; }
            catch (e) { return { threw: String(e && e.message || e).slice(0, 160) }; }
          })();
          try { return await Promise.race([call, capped]); }
          finally { clearTimeout(timer); }
        }, { name: fn, a, ms: OPENER_MS });
      } catch (e) {
        r = { threw: 'обход сорвался: ' + String(e && e.message || e).slice(0, 120) };
        torn.push(fn);
        break;
      }
      await page.waitForTimeout(120);
      const now = await page.evaluate(() => {
        const el = document.querySelector('.screen.show');
        return el ? el.id : null;
      });
      // Открылся ИМЕННО свой экран — хватит. Чужой не годится: с
      // подставленным id `openSalesManager(1)` уходит сразу в редактор
      // менеджера, и на этом обход прежде останавливался, засчитав попытку и
      // оставив `s-sales` непокрытым. Теперь такая попытка не считается
      // удачной, и следом пробуется вызов без аргументов.
      if (now && now !== beforeId && (!want || now === want)) break;
      await page.evaluate(() => { try { while (typeof STACK !== 'undefined' && STACK.length) back(); } catch (_) {} });
    }
    await page.waitForTimeout(220);
    // MINIAPP_SHOT_DIR — снимок каждого экрана обхода. Отчёт говорит, ЧТО
    // обрезано, а посмотреть, как это выглядит, иначе нечем: экраны обхода не
    // вкладки, и одиночный режим их не открывает.
    if (process.env.MINIAPP_SHOT_DIR) {
      await page.screenshot({ path: path.join(process.env.MINIAPP_SHOT_DIR, `miniapp_${fn}.png`) });
    }
    // MINIAPP_CONTRAST=1 — нечитаемый текст: контраст цвета текста с его
    // настоящим фоном (первый непрозрачный фон вверх по дереву) ниже 3:1.
    // Нужен, чтобы проверять ОБЕ темы: цвет, прописанный под тёмный фон, на
    // светлой теме почти исчезает, а снимок уменьшенным этого не покажет.
    let lowContrast = [];
    const smallTap = [];
    if (process.env.MINIAPP_CONTRAST) {
      lowContrast = await page.evaluate((s) => new Function('return (' + s + ')()')(),
        LOW_CONTRAST.toString());
    }
    if (process.env.MINIAPP_TAP) {
      const tt = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        TAP_TARGETS.toString());
      for (const h of tt) if (smallTap.indexOf(h) < 0) smallTap.push(h);
    }
    const m = await page.evaluate((src) => new Function('return (' + src + ')()')(), CLIPPED.toString());
    // В упоре прокрутки — и только там — имеет смысл спрашивать, не закрыт ли
    // хвост списка полосой, прибитой к низу окна.
    const se = await scrollToEnd();
    await page.waitForTimeout(80);
    // Мерка контраста видит только то, что сейчас в видимой части окна, а до
    // прокрутки это лишь первый экран. Второй замер — в упоре прокрутки: иначе
    // нечитаемая надпись ниже сгиба не попадала в мерку вовсе.
    if (process.env.MINIAPP_CONTRAST) {
      const more = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        LOW_CONTRAST.toString());
      for (const h of more) if (lowContrast.indexOf(h) < 0) lowContrast.push(h);
    }
    if (process.env.MINIAPP_TAP) {
      const tt = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        TAP_TARGETS.toString());
      for (const h of tt) if (smallTap.indexOf(h) < 0) smallTap.push(h);
    }
    // Не дошли до упора — мерка закрытого текста не имеет смысла, и молчать об
    // этом нельзя: «находок нет» и «мерить было негде» выглядят одинаково.
    // `se` уже получен выше тем же `scrollToEnd()` (он и есть `scrollSettled`);
    // здесь берём только находки, иначе имя объявлялось бы дважды.
    const { cv } = await measureCovered(page);
    if (cv.stuck) scrollStuck.push(fn + ' [' + (se.stuck || []).join(' ; ') + ']');
    const shownId = await page.evaluate(() => {
      const el = document.querySelector('.screen.show');
      return el ? el.id : null;
    });
    const opened = shownId && shownId !== beforeId && (!want || shownId === want);
    if (opened) { seen.add(shownId); if (probe) probesShown++; }
    // Что именно осталось на виду — часть находки, а не подробность: «экран
    // не сменился» одинаково звучит и когда открывашка ничего не сделала, и
    // когда она открыла экран, который уже был показан.
    else if (!probe) mute.push(`${fn} (${beforeId}→${shownId})`);
    // Пробный вызов, не открывший свой экран, прежде не попадал НИКУДА:
    // строка охвата показывала «101 из 102 попыток», а какая именно
    // сорвалась — не говорил никто. Экран при этом уходил в «не показано
    // экранов», то есть выглядел непокрытым без причины.
    else probeDead.push(`${fn} (${beforeId}→${shownId})`);
    // Отдельным `if`, а НЕ веткой `else if` выше: вставленный между `if` и
    // `else` оператор перевешивает `else` на себя, и список немых открывашек
    // начинает собирать как раз те, что отработали. Проверено на себе.
    if (SEED[fn] && !opened) seedDead.push(fn);
    // Действия считаем только у своего открывшегося экрана и только в
    // обычном режиме: в пустом и в режиме ошибки экран пуст законно.
    // Пробные вызовы тоже мерим: 85 экранов детали из 207 оставались без
    // замера вовсе, и «мёртвый один» считалось по 123 экранам из 207.
    // Условие здесь — `opened`, то есть на виду оказался ИМЕННО свой экран.
    if (opened && !emptyMode) {
      const ac = await page.evaluate((src) => new Function('return (' + src + ')()')(), ACTIONS.toString());
      const prev = acts.get(shownId);
      if (!prev || prev.acts < ac.acts) {
        // Отличаем «делать нечего» от «заглушка не накормила»: если в коде
        // открывашки действий не видно вовсе — это свойство экрана, а если
        // видно, а на экране их нет — это непокрытый данными экран, и звать
        // на работу по нему нельзя.
        // Исходник открывашки И вызванных ею функций приложения — на один
        // уровень вглубь. Без этого признак слеп там, где действие рисует
        // помощник: `openAdminActions` зовёт `moreBtn()`, кнопка приходит
        // оттуда, и экран попадал в «мёртвые» по ошибке. Отчёт, зовущий на
        // работу, которой нет, — та же ложь, что пропущенная беда.
        const src = await page.evaluate((n) => {
          const own = String(window[n] || '');
          let all = own;
          // Кнопка ОБЩЕГО помощника — не действие экрана. `empty()` и
          // `errHtml()` сами рисуют «← Назад»/«↺ Повторить», поэтому при
          // чтении на уровень вглубь признак срабатывал у любого экрана,
          // который их зовёт, — то есть почти у всех. Экраны-витрины
          // (`s-audience`, `s-nodethreads`, `s-invacc`: числа, график и
          // список с `cursor:default`, ни одного своего действия) попадали не
          // в «мёртвые», а в «не накормлены заглушкой», и жалоба владельца от
          // 28.09 на них не показывала. Диалоги туда же: `toast`,
          // `askConfirm`, `confirmDelete` — чужая разметка.
          const CHROME = new Set(['empty', 'errHtml', 'toast', 'askConfirm',
                                  'confirmDelete', 'modernizeIcons']);
          const seen = new Set([n]);
          for (const m of own.matchAll(/\b([A-Za-z_$][\w$]*)\s*\(/g)) {
            const k = m[1];
            if (seen.has(k) || CHROME.has(k)) continue;
            seen.add(k);
            if (typeof window[k] === 'function') all += '\n' + String(window[k]);
          }
          // Призыв к действию, переданный в `empty()` четвёртым аргументом
          // (`{label, fn}`), — действие ИМЕННО экрана, и он виден в своём же
          // исходнике.
          const cta = /empty\([^;]*\bfn\s*:/.test(own);
          return { src: all, cta };
        }, fn);
        const canAct = cta_(src)
          || /onclick|<button|class="btn|class="row tap|\bchip\b|<input|<select|<textarea/.test(src.src);
        acts.set(shownId, { fn, acts: ac.acts, chars: ac.chars, canAct,
                            erred: ac.erred, blank: ac.blank, rows: ac.rows,
                            sample: ac.sample });
      }
    }
    const problems = [];
    // Скрытый сбой считается раньше остальных находок (ниже, перед нажатиями),
    // а в отчёт идёт вместе с ними.
    const hidFail = [];
    // У пробного вызова падение значит «подставленный id не подошёл», а не
    // поломку: в находки оно не идёт, иначе отчёт утонет в шуме и перестанет
    // что-либо значить. Обрезка считается у обоих одинаково — она мерится по
    // тому, что ДЕЙСТВИТЕЛЬНО нарисовано.
    if (!probe) {
      if (r.missing) problems.push('НЕТ ФУНКЦИИ');
      if (r.threw) problems.push('THREW: ' + r.threw);
      // Открывашка не вернулась за потолок: экран показан (push прошёл), а
      // данные не пришли и ошибки нет — для пользователя это вечный спиннер.
      if (r.hung) problems.push(`НЕ ВЕРНУЛАСЬ за ${Math.round(r.hung / 1000)} с `
        + '(экран остался бы на спиннере)');
      if (live.length) problems.push(...live.slice(0, 2));
    }
    if (m.n) problems.push(`ОБРЕЗАНО ${m.n}: ` + m.worst.join(' ; '));
    if (cv.n) problems.push(`ЗАКРЫТО ${cv.n}: ` + cv.worst.join(' ; '));
    // Нечитаемый текст — НАХОДКА, а не строчка в логе: пока мерка только
    // печатала, её вывод не попадал ни в счёт находок, ни в код возврата, и
    // прогон с нечитаемым текстом выглядел как чистый.
    if (lowContrast.length) problems.push(`КОНТРАСТ ${lowContrast.length}: `
      + lowContrast.slice(0, 3).join(' ; '));
    // Мелкое нажимаемое место — находка: промах пальцем на телефоне выглядит
    // как «приложение не отвечает», и чинится он только оформлением.
    if (smallTap.length) problems.push(`МЕЛКО ${smallTap.length}: `
      + smallTap.slice(0, 3).join(' ; '));
    // Приговор о скрытом сбое — ДО нажатий. Ниже проход сам включает режим
    // выбора и жмёт «Все» (coveredWithSelection), а `chSelAll()` перерисовывает
    // список и затирает блок ошибки: находкой стал `openChannels`, который
    // ошибку показывает правильно — проверено в браузере руками. Мерка,
    // судящая экран после собственных нажатий, судит свою работу.
    if (failMode && opened) {
      // Ждём, пока экран ДОСКАЖЕТ. Открывашка асинхронна: отказ `fetch`
      // доходит до `catch` через пару микрозадач, и первая версия приговора
      // мерила экран со спиннером — находкой стал `openChannels`, который
      // ошибку показывает правильно (проверено в браузере руками). Приговор,
      // срабатывающий на собственной спешке, хуже отсутствующего: он уводит
      // разбираться с исправным экраном. Поэтому ждём до 1.2 с и выходим
      // раньше, едва экран сказал о сбое.
      // Счётчик пятисоток — ОБЩИЙ на страницу, и этого мало: поздний ответ
      // предыдущего экрана или фоновый опрос увеличивают его, а виноватым
      // выходит текущий экран. Так в находки попали `openUchAI` и
      // `openGlobalSearch` — у них в открывашке запроса нет вовсе: ассистент
      // ждёт вопроса, поиск — нажатия 🔍. Поэтому спрашиваем ещё и код: судим
      // только экран, который САМ грузит данные при открытии (`api(` в
      // открывашке или в её помощнике на один уровень вглубь — так же, как
      // это уже делает приговор о мёртвых экранах).
      // Вместе с «грузит ли при открытии» забираем и СПИСОК РУЧЕК, которые
      // код экрана называет. Одного «грузит» мало: пятисотка могла достаться
      // чужому запросу, начатому в это же окно чужим таймером. Так в находку
      // попал каталог ниши с адресом `/api/miniapp/url_ticket` — ручкой,
      // которой в его коде нет вовсе, — и форма чистки контактов, у которой
      // при открытии запроса нет ни одного. Имя ручки — единственный признак,
      // по которому своё отличается от чужого, и он берётся из кода, а не из
      // списка исключений: список закрыл бы и настоящую дыру.
      const code = await page.evaluate((n) => {
        const CHROME = new Set(['empty', 'errHtml', 'toast', 'askConfirm',
                                'confirmDelete', 'modernizeIcons', 'push',
                                'txt', 'esc', 'escJs', 'retryCall']);
        let all = String(window[n] || '');
        const seen = new Set([n]);
        for (const m of all.matchAll(/\b([A-Za-z_$][\w$]*)\s*\(/g)) {
          const k = m[1];
          if (seen.has(k) || CHROME.has(k)) continue;
          seen.add(k);
          if (typeof window[k] === 'function') all += '\n' + String(window[k]);
        }
        const paths = new Set();
        for (const m of all.matchAll(/\/api\/miniapp\/([\w-]+)/g)) paths.add(m[1]);
        return { loads: /\bapi\s*\(/.test(all), paths: [...paths] };
      }, fn);
      const loadsOnOpen = code.loads;
      let fs = null;
      for (let i = 0; i < 12; i++) {
        fs = await page.evaluate(({ src, tsrc }) => ({
          served: (window.__failByFn || {})[window.__sweepFn] || 0,
          urls: ((window.__failUrls || {})[window.__sweepFn] || []).slice(0, 4),
          ...new Function('return (' + src + ')()')(),
          text: new Function('return (' + tsrc + ')()')().text,
        }), { src: ACTIONS.toString(), tsrc: SCREEN_TEXT.toString() });
        if (fs.erred || saidFail(fs.text)) break;
        await page.waitForTimeout(100);
      }
      const said = fs.erred || saidFail(fs.text);
      if (process.env.MINIAPP_DUMP && loadsOnOpen && fs.served > 0 && !said) {  // дамп шире находки намеренно
        const dump = await page.evaluate(() => {
          const scr = document.querySelector('.screen.show');
          if (!scr) return 'нет экрана';
          const parts = [];
          for (const el of scr.children) {
            if (el.classList && (el.classList.contains('hdr') || el.classList.contains('nav'))) continue;
            parts.push('[' + (el.id || el.className || el.tagName) + '] '
              + el.innerHTML.replace(/<!--[\s\S]*?-->/g, '').slice(0, 300));
          }
          return parts.join(' ||| ').slice(0, 2000);
        });
        console.log('  DUMP ' + fn + ' >>> ' + dump.replace(/\s+/g, ' '));
      }
      // СВОИ пятисотки: те, чью ручку код этого экрана называет.
      const mine = (fs.urls || []).filter((u) => {
        const m = String(u).match(/\/api\/miniapp\/([\w-]+)/);
        return m && code.paths.indexOf(m[1]) >= 0;
      });
      if (mine.length) gotFail++;
      if (loadsOnOpen && mine.length && !said) {
        hidFail.push(`СБОЙ СКРЫТ ${fs.id}: пятисоток ${mine.length}`
          + ` (${mine.join(' ')}), ни разметки ошибки,`
          + ` ни слова о сбое`
          + (fs.blank ? ' (нарисовано спокойное «показывать нечего»)' : '')
          + ` «${String(fs.sample || '').slice(0, 90)}»`);
      }
    }
    const sel = await coveredWithSelection();
    if (sel) problems.push(sel);
    // Мёртвая кнопка — именно НАХОДКА, а не подсказка: заглушка тут ни при
    // чём, имя функции написано в разметке, и либо она есть в window, либо
    // нажатие не делает ничего.
    const dh = await page.evaluate((src) => new Function('return (' + src + ')()')(), DEAD_HANDLERS.toString());
    if (dh.hits && dh.hits.length) {
      problems.push(`МЁРТВАЯ КНОПКА ${dh.hits.length}: ` + dh.hits.slice(0, 3).join(' ; '));
    }
    const gb = await page.evaluate((src) => new Function('return (' + src + ')()')(), GIBBERISH.toString());
    // В находки это НЕ идёт — см. заголовок раздела при печати. Заглушка
    // отдаёт одну форму на 1019 маршрутов, и поле, которое на одном экране
    // число, на другом список; отличить тут беду приложения от беды заглушки
    // нельзя. Это подсказка «посмотри сюда», а не приговор.
    if (gb.hits && gb.hits.length) hints.push(fn + ' | ' + gb.hits.slice(0, 2).join(' | '));
    {
      // В режиме английской ошибки это именно НАХОДКА: разметка по-русски (её
      // держит отдельная проверка), значит английская фраза на экране пришла
      // из тела ответа и её увидел бы владелец.
      //
      // В остальных режимах — ПОДСКАЗКА, и она нужна там не меньше. Мерку
      // заводили ради английского из ответа сервера и там же её и заперли, а
      // английский приходит и в ОБЫЧНОМ режиме: на экране доставки стояла
      // дословная причина Telegram «Connection timed out» — единственная
      // строка, ради которой на экран заходят, и нечитаемая для владельца.
      // Мерка её видела и молчала, потому что режим был не тот. Находкой в
      // обычном режиме это сделать нельзя: там в разметке есть и законная
      // латиница (имена, домены), а её отличает уже другая проверка.
      const en = await page.evaluate((src) => new Function('return (' + src + ')()')(), ENGLISH.toString());
      if (en.toast) enToastSeen++;
      if (en.hits && en.hits.length) {
        (failEnMode ? problems : hints).push(
          (failEnMode ? '' : fn + ' | ') + `АНГЛИЙСКИЙ ${en.hits.length}: `
          + en.hits.slice(0, 2).join(' ; '));
      }
    }
    if (emptyMode) {
      const mu = await page.evaluate((src) => new Function('return (' + src + ')()')(), MUTE.toString());
      // Порог — НОЛЬ, и это намеренно. Пробовали сорок знаков: под них попали
      // `empty('✅','Дубликатов нет','Все контакты уникальны')` (39 знаков),
      // `empty('⚙️','Операция не найдена')` (22) и экран-форма, у которой текст
      // живёт в placeholder'ах (12). Все три работают правильно — то есть три
      // находки из пяти были ложными. Ложная находка в такой мерке дороже
      // пропущенной: в следующий раз её закроют списком исключений, и дыра
      // окажется там, где её не было. Ни одного знака — признак без толкований.
      if (mu.id && mu.len === 0) problems.push(`НЕМОЙ ЭКРАН ${mu.id}: ни одного знака`);
    }
    hidFailTotal += hidFail.length;
    if (hidFail.length) problems.unshift(...hidFail);
    if (problems.length) report.push(fn + ' | ' + problems.join(' | '));
    await page.evaluate(() => { try { while (typeof STACK !== 'undefined' && STACK.length) back(); } catch(_) {} });
    await page.waitForTimeout(60);
  }
  if (failMode) {
    console.log(`открывашек, чей СОБСТВЕННЫЙ запрос получил пятисотку: ${gotFail}`
      + ` — из них скрыли сбой: ${hidFailTotal}`);
    if (!gotFail) {
      console.log('МЕРКА СКРЫТОГО СБОЯ СЛЕПА — пятисотку не получил никто,'
        + ' «сбой никто не скрыл» ничего не означает');
      process.exitCode = 2;
    }
  }
  // ── Вкладки ────────────────────────────────────────────────────────────
  // Пять вкладок открываются не функцией-открывашкой, а навигацией, поэтому в
  // список они не попадают и до этого не мерились вовсе.
  for (const t of ['home', 'accounts', 'bots', 'broadcasts', 'more']) {
    live = [];
    await page.evaluate((x) => {
      try { while (typeof STACK !== 'undefined' && STACK.length) back(); } catch (_) {}
      if (typeof navGo === 'function') navGo(x, null);
      else if (typeof goTab === 'function') goTab(x);
    }, t);
    await page.waitForTimeout(400);
    const shownId = await page.evaluate(() => {
      const el = document.querySelector('.screen.show');
      return el ? el.id : null;
    });
    if (shownId) seen.add(shownId);
    if (process.env.MINIAPP_SHOT_DIR) {
      await page.screenshot({ path: path.join(process.env.MINIAPP_SHOT_DIR, `tab_${t}.png`) });
    }
    // Набор мерок здесь был ТРИ из шести, а вкладки — пять самых частых
    // экранов владельца: главный, аккаунты, боты, рассылки, ещё. Закрытый
    // текст, упор прокрутки, машинный текст, английский и немота на них не
    // мерились вовсе. Разъехалось оттого, что код прохода скопирован, а не
    // общий; равенство наборов теперь держит проверка
    // tests/test_the_layout_check_can_actually_fail.py.
    const m = await page.evaluate((src) => new Function('return (' + src + ')()')(), CLIPPED.toString());
    const { cv, se } = await measureCovered(page);
    if (cv.stuck) scrollStuck.push('вкладка ' + t + ' [' + (se.stuck || []).join(' ; ') + ']');
    const problems = [];
    if (live.length) problems.push(...live.slice(0, 2));
    if (m.n) problems.push(`ОБРЕЗАНО ${m.n}: ` + m.worst.join(' ; '));
    if (cv.n) problems.push(`ЗАКРЫТО ${cv.n}: ` + cv.worst.join(' ; '));
    if (process.env.MINIAPP_CONTRAST) {
      const lc = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        LOW_CONTRAST.toString());
      if (lc.length) problems.push(`КОНТРАСТ ${lc.length}: ` + lc.slice(0, 3).join(' ; '));
    }
    if (process.env.MINIAPP_TAP) {
      const tt = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        TAP_TARGETS.toString());
      if (tt.length) problems.push(`МЕЛКО ${tt.length}: ` + tt.slice(0, 3).join(' ; '));
    }
    const sel = await coveredWithSelection();
    if (sel) problems.push(sel);
    const dht = await page.evaluate((src) => new Function('return (' + src + ')()')(), DEAD_HANDLERS.toString());
    if (dht.hits && dht.hits.length) {
      problems.push(`МЁРТВАЯ КНОПКА ${dht.hits.length}: ` + dht.hits.slice(0, 3).join(' ; '));
    }
    const gb = await page.evaluate((src) => new Function('return (' + src + ')()')(), GIBBERISH.toString());
    if (gb.hits && gb.hits.length) hints.push('вкладка ' + t + ' | ' + gb.hits.slice(0, 2).join(' | '));
    {
      const en = await page.evaluate((src) => new Function('return (' + src + ')()')(), ENGLISH.toString());
      if (en.toast) enToastSeen++;
      if (en.hits && en.hits.length) {
        (failEnMode ? problems : hints).push(
          (failEnMode ? '' : 'вкладка ' + t + ' | ') + `АНГЛИЙСКИЙ ${en.hits.length}: `
          + en.hits.slice(0, 2).join(' ; '));
      }
    }
    if (emptyMode) {
      const mu = await page.evaluate((src) => new Function('return (' + src + ')()')(), MUTE.toString());
      if (mu.id && mu.len === 0) problems.push(`НЕМОЙ ЭКРАН ${mu.id}: ни одного знака`);
    }
    if (problems.length) report.push('вкладка ' + t + ' | ' + problems.join(' | '));
  }

  // ── Меню слева ─────────────────────────────────────────────────────────
  // Меню разделов (`#navDrawer`) — не экран и не окно, и мерки его не видели
  // ни разу: корнем у них всегда был `.screen.show` либо `.modal`. А ходит
  // владелец по разделам именно им, и в широкой раскладке оно стоит на экране
  // постоянно. Меряем его отдельным корнем — на телефоне открыв по ☰, на
  // широком окне оно уже открыто.
  let drawerSeen = false;
  {
    await page.evaluate(() => {
      try { buildDrawer(); markDrawerActive(); } catch (_) {}
      try { openDrawer(); } catch (_) {}
    }).catch(() => {});
    await page.waitForTimeout(250);
    const vis = await page.evaluate(() => {
      const d = document.getElementById('navDrawer');
      if (!d) return false;
      const r = d.getBoundingClientRect();
      return r.width > 40 && r.height > 40 && getComputedStyle(d).visibility !== 'hidden';
    });
    if (!vis) {
      report.push('МЕНЮ НЕ ОТКРЫЛОСЬ — мерки его не видели');
    } else {
      drawerSeen = true;
      await page.evaluate(() => { window.__MEASURE_ROOT = '#navDrawer'; });
      if (process.env.MINIAPP_CONTRAST) {
        // Самопроверка ровно того корня, которым сейчас меряем.
        const chk = await page.evaluate((src) => {
          const low = new Function('return (' + src + ')()');
          const d = document.getElementById('navDrawer');
          const bad = document.createElement('div');
          bad.style.cssText = 'background:#808080;color:#8a8a8a;padding:4px';
          bad.textContent = 'menuProba заведомо нечитаемая';
          d.insertBefore(bad, d.firstChild);
          const caught = low().some((h) => h.indexOf('menuProba') >= 0);
          bad.remove();
          return { caught };
        }, LOW_CONTRAST.toString());
        console.log('самопроверка мерки контраста в меню: заведомо нечитаемая найдена='
          + chk.caught);
        if (!chk.caught) {
          console.log('МЕРКА КОНТРАСТА НЕ ВИДИТ МЕНЮ — «нечитаемого нет» ничего не означает');
          process.exitCode = 2;
        }
        const lc = await page.evaluate((src) => new Function('return (' + src + ')()')(),
          LOW_CONTRAST.toString());
        if (lc.length) report.push(`меню | КОНТРАСТ ${lc.length}: ` + lc.slice(0, 4).join(' ; '));
      }
      if (process.env.MINIAPP_TAP) {
        const tt = await page.evaluate((src) => new Function('return (' + src + ')()')(),
          TAP_TARGETS.toString());
        if (tt.length) report.push(`меню | МЕЛКО ${tt.length}: ` + tt.slice(0, 4).join(' ; '));
      }
      const mc = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        CLIPPED.toString());
      if (mc.n) report.push(`меню | ОБРЕЗАНО ${mc.n}: ` + mc.worst.join(' ; '));
      await page.evaluate(() => {
        window.__MEASURE_ROOT = null;
        try { closeDrawer(false); } catch (_) {}
      });
      await page.waitForTimeout(150);
    }
  }

  // ── Окна ───────────────────────────────────────────────────────────────
  // Окно открывается добавлением класса `show` его подложке — JS для этого не
  // нужен. Поэтому мерится каждое, а не те, до которых удалось бы доковырять
  // открывающей функцией. Но содержимое в разметке статично НЕ у всех: часть
  // окон тело получает от JS, и у них мерки осматривают пустую коробку —
  // такие названы отдельным знаменателем ниже, иначе их молчание читается
  // как «проверено и чисто».
  const modalIds = await page.evaluate(() =>
    [...document.querySelectorAll('.mbg')].map(e => e.id).filter(Boolean));
  // Самопроверка отдельно для окон: у них свой корень, и «в окнах обрезки
  // нет» без неё значило бы ровно столько же, сколько прежнее «h-overflow:
  // OK» — то есть ничего.
  if (modalIds.length) {
    await page.evaluate((i) => document.getElementById(i).classList.add('show'), modalIds[0]);
    await page.waitForTimeout(120);
    const scm = await selfCheck();
    // Мерки текста в окнах — тоже со своей самопроверкой, и по той же причине,
    // по которой мерка английского оказалась слепа к тосту: корень не тот.
    const tcm = await page.evaluate((srcs) => {
      const gib = new Function('return (' + srcs[0] + ')()');
      const en = new Function('return (' + srcs[1] + ')()');
      const mb = document.querySelector('.mbg.show');
      const root = mb && (mb.querySelector('.modal') || mb);
      if (!root) return { ran: false };
      const g0 = gib().hits.length, e0 = en().hits.length;
      const bad = document.createElement('div');
      bad.textContent = 'заведомо undefined в окне, the field is not allowed';
      root.appendChild(bad);
      const gib1 = gib().hits.length > g0, en1 = en().hits.length > e0;
      bad.remove();
      return { ran: true, gib: gib1, en: en1,
               back: gib().hits.length === g0 && en().hits.length === e0 };
    }, [GIBBERISH.toString(), ENGLISH.toString()]);
    await page.evaluate((i) => document.getElementById(i).classList.remove('show'), modalIds[0]);
    console.log(`самопроверка мерки в окне (${modalIds[0]}): `
      + `заведомо обрезанный элемент найден=${scm.caught}`
      + ` | машинный текст найден=${tcm.gib} | английский найден=${tcm.en}`
      + ` | после снятия столько же=${tcm.back}`);
    if (!scm.caught) {
      console.log('МЕРКА СЛЕПА В ОКНАХ — «обрезки нет» по окнам ничего не означает');
      process.exitCode = 2;
    }
    if (!tcm.gib || !tcm.en || !tcm.back) {
      console.log('МЕРКИ ТЕКСТА СЛЕПЫ В ОКНАХ — по окнам они ничего не означают');
      process.exitCode = 2;
    }
  }
  // Окно, чьё тело заполняет JS, в разметке ПУСТО, и все мерки осматривают
  // пустую коробку. Находок там не будет никогда — и это неотличимо от
  // «проверено и чисто». Поэтому такие окна называются вслух отдельным
  // знаменателем: «мерки их не видели» должно быть написано, а не
  // подразумеваться.
  const modalThin = [];
  const filled = [];
  const modalLong = [];             // окна, у которых есть хвост ниже сгиба
  let modalCheck = null;            // самопроверка мерки контраста в хвосте окна
  for (const id of modalIds) {
    live = [];
    await page.evaluate((i) => document.getElementById(i).classList.add('show'), id);
    await page.waitForTimeout(120);
    {
      const body = await page.evaluate((i) => {
        const mb = document.getElementById(i);
        const root = (mb && mb.querySelector('.modal')) || mb;
        if (!root) return { len: 0, holes: [] };
        // Пустые контейнеры с собственным id — это те самые места, куда
        // пишет JS: по ним видно, что окно не статично, а недозаполнено.
        const holes = [...root.querySelectorAll('[id]')]
          .filter((e) => !e.children.length && !e.textContent.trim()
            && !/^(INPUT|TEXTAREA|SELECT|BR|IMG|HR)$/.test(e.tagName))
          .map((e) => e.id);
        return { len: root.innerText.replace(/\s+/g, ' ').trim().length, holes,
          ctrl: root.querySelectorAll('input, textarea, select').length };
      }, id);
      // Форма с полем ввода и парой слов подписи тонка законно: мерки видят
      // всё, что там есть. Недозаполнено то, где нет ни текста, ни полей.
      if (body.len < 40 && !body.ctrl) {
        // Прежде чем записать окно в непроверенные, пробуем его ЗАПОЛНИТЬ —
        // тем же приёмом, что и экраны: найти заполняющую функцию ПО КОДУ
        // (та, что зовёт `showModal('<id>')` или сама вешает `show` этой
        // подложке) и вызвать её с подставленным id. Функция берётся из
        // кода, а не из списка пар «окно — функция»: список устаревает молча
        // и ровно в ту сторону, где перестают мерить.
        const filler = await page.evaluate((i) => {
          const byShow = "showModal('" + i + "')";
          const byId = "getElementById('" + i + "')";
          for (const k of Object.keys(window)) {
            if (typeof window[k] !== 'function') continue;
            const s = String(window[k]);
            if (s.indexOf(byShow) >= 0) return k;
            if (s.indexOf(byId) >= 0 && /classList\s*\.\s*add\(\s*'show'/.test(s)) return k;
          }
          return '';
        }, id);
        if (filler) {
          filled.push(filler);
          // Два аргумента подряд, а не один: часть окон открывается по id
          // сущности (единица), часть — по uuid контакта, и такая функция с
          // единицей молча возвращается (`dkOpenCard`: DK_UUID.test(cid)).
          // Первая же попытка, что-то нарисовавшая, прекращает перебор.
          for (const arg of [1, '00000000-0000-4000-8000-000000000001']) {
            await page.evaluate(async ({ k, a }) => {
              try { await window[k](a); } catch (e) { /* заглушке хватает попытки */ }
            }, { k: filler, a: arg }).catch(() => {});
            await page.evaluate((i) => document.getElementById(i).classList.add('show'), id);
            await page.waitForTimeout(400);
            const now = await page.evaluate((i) => {
              const mb = document.getElementById(i);
              const root = (mb && mb.querySelector('.modal')) || mb;
              return root ? root.innerText.replace(/\s+/g, ' ').trim().length : 0;
            }, id);
            if (now >= 40) break;
          }
        }
        const again = await page.evaluate((i) => {
          const mb = document.getElementById(i);
          const root = (mb && mb.querySelector('.modal')) || mb;
          return root ? root.innerText.replace(/\s+/g, ' ').trim().length : 0;
        }, id);
        if (again < 40) {
          modalThin.push(id + (filler ? ' (' + filler + ' не заполнил)'
            : body.holes.length
              ? ' (JS пишет в ' + body.holes.slice(0, 3).join(', ') + ', заполняющая функция не найдена)'
              : ' (знаков ' + body.len + ', заполняющая функция не найдена)'));
        }
      }
    }
    if (process.env.MINIAPP_SHOT_DIR) {
      await page.screenshot({ path: path.join(process.env.MINIAPP_SHOT_DIR, `modal_${id}.png`) });
    }
    const m = await page.evaluate((src) => new Function('return (' + src + ')()')(), CLIPPED.toString());
    if (m.n) report.push('окно ' + id + ' | ' + `ОБРЕЗАНО ${m.n}: ` + m.worst.join(' ; '));
    // Два замера контраста: до прокрутки окна и в упоре. Складываем, потому
    // что в окне есть и то, что видно сразу, и то, что ниже его сгиба.
    const lowM = [];
    const takeM = async () => {
      const a = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        LOW_CONTRAST.toString());
      for (const h of a) if (lowM.indexOf(h) < 0) lowM.push(h);
    };
    if (process.env.MINIAPP_CONTRAST) await takeM();
    if (process.env.MINIAPP_CONTRAST && !modalCheck) {
      const c = await modalContrastSelfCheck();
      if (c.ran) modalCheck = c;
    }
    const ms = await scrollModalToEnd();
    if (ms.overflow) {
      modalLong.push(id);
      if (process.env.MINIAPP_CONTRAST) await takeM();
    }
    if (lowM.length) report.push('окно ' + id + ' | ' + `КОНТРАСТ ${lowM.length}: `
      + lowM.slice(0, 3).join(' ; '));
    if (process.env.MINIAPP_TAP) {
      const tt = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        TAP_TARGETS.toString());
      if (tt.length) report.push('окно ' + id + ' | ' + `МЕЛКО ${tt.length}: `
        + tt.slice(0, 3).join(' ; '));
    }
    // Окно лежит В ДОКУМЕНТЕ поверх экрана, то есть именно здесь узлы окна и
    // узлы экрана под ним встречаются. Замер в конце обхода этого не ловит:
    // к тому времени окна закрыты и тела их очищены.
    {
      const md = await page.evaluate((src) => new Function('return (' + src + ')()')(),
        DOUBLE_IDS.toString());
      if (md.length) {
        report.push('окно ' + id + ' | ' + `ДВА УЗЛА С ОДНИМ id ${md.length}: `
          + md.slice(0, 4).join(' ; '));
      }
    }
    const mdh = await page.evaluate((src) => new Function('return (' + src + ')()')(), DEAD_HANDLERS.toString());
    if (mdh.hits && mdh.hits.length) {
      report.push('окно ' + id + ' | ' + `МЁРТВАЯ КНОПКА ${mdh.hits.length}: `
        + mdh.hits.slice(0, 3).join(' ; '));
    }
    const mg = await page.evaluate((src) => new Function('return (' + src + ')()')(), GIBBERISH.toString());
    if (mg.hits && mg.hits.length) hints.push('окно ' + id + ' | ' + mg.hits.slice(0, 2).join(' | '));
    {
      const me = await page.evaluate((src) => new Function('return (' + src + ')()')(), ENGLISH.toString());
      if (me.hits && me.hits.length) {
        (failEnMode ? report : hints).push(
          'окно ' + id + ' | ' + `АНГЛИЙСКИЙ ${me.hits.length}: `
          + me.hits.slice(0, 2).join(' ; '));
      }
    }
    // `live` здесь обнулялся и больше НИКОГДА не читался: ошибка страницы,
    // поднятая при открытии окна, молча терялась. В проходе по экранам она
    // в находки идёт, в проходе по окнам — не шла.
    if (live.length) report.push('окно ' + id + ' | ' + live.slice(0, 2).join(' | '));
    await page.evaluate((i) => document.getElementById(i).classList.remove('show'), id);
  }

  // ── Отчёт ──────────────────────────────────────────────────────────────
  // Знаменатель называется вслух. «Находок нет» без него не значит ничего:
  // обход открывает только экраны с функцией БЕЗ аргументов, а экранов в
  // разметке больше. Пока это не печаталось, треть приложения молчала.
  const total = await page.evaluate(() =>
    [...document.querySelectorAll('.screen')].map(e => e.id).filter(Boolean));
  const missed = total.filter(i => !seen.has(i));
  // Дубли id считаются в конце, когда все экраны и окна уже нарисованы.
  const dblSelf = await page.evaluate((src) => {
    const dbl = new Function('return (' + src + ')()');
    const base = dbl().length;
    const host = document.querySelector('.screen') || document.body;
    const a = document.createElement('div'), b = document.createElement('div');
    a.id = b.id = 'zavedomoDvojnojId7';
    host.append(a, b);
    const caught = dbl().length > base;
    a.remove(); b.remove();
    const lone = document.createElement('div');
    lone.id = 'zavedomoOdinokijId7';
    host.append(lone);
    const quiet = dbl().length === base;
    lone.remove();
    return { base, caught, quiet, restored: dbl().length === base };
  }, DOUBLE_IDS.toString());
  console.log(`самопроверка мерки двойных id: заведомо двойной найден=${dblSelf.caught}`
    + ` | одиночный не найден=${dblSelf.quiet}`
    + ` | после снятия столько же=${dblSelf.restored} (своё состояние ${dblSelf.base})`);
  if (!dblSelf.caught || !dblSelf.quiet || !dblSelf.restored) {
    console.log('МЕРКА ДВОЙНЫХ ID СЛЕПА — «двойных id нет» ничего не означает');
    process.exitCode = 2;
  }
  const dbl = await page.evaluate((src) => new Function('return (' + src + ')()')(),
    DOUBLE_IDS.toString());
  if (dbl.length) {
    report.push(`ДВА УЗЛА С ОДНИМ id ${dbl.length}: ` + dbl.slice(0, 8).join(' ; '));
  }
  console.log(`экранов проверено: ${seen.size} из ${total.length} в разметке `
    // Высоту окна строка называет наравне с шириной: прогон на низком окне
    // и на обычном иначе выглядят в логе совершенно одинаково.
    // Ось прогона называется ВСЯ: окно, тема и режим данных. Два прогона по
    // разным осям иначе выглядят в логе одинаково, и «находок нет» нельзя
    // отнести к тому, что гоняли.
    + `(окно ${VW}×${VH}, тема ${process.env.MINIAPP_THEME === 'light' ? 'светлая' : 'тёмная'}`
    + `, данные ${process.env.MINIAPP_FAIL || process.env.MINIAPP_FAIL_EN ? 'сбой'
        : process.env.MINIAPP_EMPTY ? 'пустые' : 'толстые'}`
    + `, мерки ${[process.env.MINIAPP_CONTRAST ? 'контраст' : null,
                  process.env.MINIAPP_TAP ? 'цели' : null].filter(Boolean).join('+') || 'базовые'}`
    + `); окон проверено: ${modalIds.length}`
    // Сколько окон не помещаются в окно экрана: ровно их хвосты до появления
    // прокрутки не мерились никогда.
    + `, из них с хвостом ниже сгиба: ${modalLong.length}`
    + `; меню слева: ${drawerSeen ? 'проверено' : 'НЕ ПРОВЕРЕНО'}`);
  if (modalCheck) {
    console.log('самопроверка мерки контраста в хвосте окна:'
      + ` ниже сгиба не видна=${modalCheck.below}, в упоре найдена=${modalCheck.caught}`);
    if (!modalCheck.caught) {
      console.log('МЕРКА КОНТРАСТА НЕ ВИДИТ ХВОСТА ОКНА — «нечитаемого нет» ничего не означает');
      process.exitCode = 2;
    }
  }
  if (filled.length) {
    console.log(`окон, дозаполненных пробным вызовом: ${filled.length}`
      + ` — ${filled.slice(0, 14).join(' ')}`);
  }
  // Падение самой заглушки приложение показывает как «Нет соединения с
  // сервером»: находка выглядит бедой приложения, а беда в заглушке.
  const stubThrew = await page.evaluate(() => (window.__stubThrew || []).slice(0, 6));
  if (stubThrew.length) {
    console.log(`ЗАГЛУШКА УПАЛА на ${stubThrew.length} запросах — `
      + stubThrew.join(' | '));
    process.exitCode = 2;
  }
  if (modalThin.length) {
    console.log(`окон, осмотренных ПУСТЫМИ (тело вставляет JS, мерки их не`
      + ` видели): ${modalThin.length} из ${modalIds.length}`
      + ` — ${modalThin.slice(0, 14).join(' ')}`
      + (modalThin.length > 14 ? ' …' : ''));
  }
  console.log(`из них пробными вызовами с подставленным id: ${probesShown} `
    + `из ${probesTotal} попыток`);
  if (probeDead.length) {
    console.log(`пробных вызовов, НЕ открывших свой экран: ${probeDead.length}`
      + ` — ${probeDead.slice(0, 12).join(' ')}`
      + (probeDead.length > 12 ? ' …' : ''));
  }
  if (mute.length) {
    console.log(`открывашек без аргументов, НЕ открывших свой экран: ${mute.length}`
      + ` — ${mute.slice(0, 12).join(' ')}` + (mute.length > 12 ? ' …' : ''));
  }
  // Мёртвые экраны — ответ на жалобу владельца от 28.09.2026. Две строки, а
  // не одна: «делать нечего» и «данных не досталось» — разные беды, и вторая
  // моя, а не приложения.
  if (acts.size) {
    const all = [...acts.entries()].map(([id, v]) => ({ id, ...v }));
    // Экран, ответивший ошибкой, в приговоры НЕ ИДЁТ: обход его не видел.
    // Прежде такие одиннадцать лежали в «почти мёртвых» — отчёт звал на
    // работу по экранам, о которых ничего не знал, и прятал, что охват
    // неполный.
    const erred = all.filter(r => r.erred);
    const rows = all.filter(r => !r.erred);
    const dead = rows.filter(r => r.acts === 0 && !r.canAct).sort((a, b) => a.chars - b.chars);
    const unfed = rows.filter(r => r.acts === 0 && r.canAct);
    // «Пусто» и «тонко» делит ОДНО правило, иначе экран со строками и одним
    // пустым подсписком не попадал ни в одно ведро и исчезал из отчёта
    // совсем — хуже, чем попасть не в то.
    const isBlank = (r) => r.blank && !r.rows;
    const blank = rows.filter(r => isBlank(r) && r.acts <= 2);
    const thin = rows.filter(r => r.acts > 0 && r.acts <= 2 && r.chars < 400
                                  && !isBlank(r));
    console.log(`экранов с замером действий: ${rows.length} из ${total.length}`);
    console.log(`ОТВЕТИЛИ ОШИБКОЙ (замер по ним ничего не значит): ${erred.length}`
      + (erred.length ? '\n  ' + erred.map(r => `${r.id} (${r.fn}) «${r.sample}»`).join('\n  ') : ''));
    console.log(`МЁРТВЫЕ (ни одного действия, и в коде открывашки их не видно): ${dead.length}`
      + (dead.length ? ' — ' + dead.map(r => `${r.id} (${r.fn}, знаков ${r.chars})`).join(' ; ') : ''));
    console.log(`НЕ НАКОРМЛЕНЫ ЗАГЛУШКОЙ (действия в коде есть, на экране нет): ${unfed.length}`
      + (unfed.length ? ' — ' + unfed.map(r => `${r.id} (${r.fn})`).join(' ; ') : ''));
    // Образец текста нужен и здесь: «пусто» без образца — такой же приговор
    // без дела, как «1 действие, 54 знака». Ровно так я искал, почему
    // расписание рассылок осталось пустым при накормленной ручке.
    console.log(`ПУСТОЕ СОСТОЯНИЕ (показывать нечего — действий мало законно): ${blank.length}`
      + (blank.length ? '\n  ' + blank.map(r => `${r.id} (${r.fn}, действий ${r.acts}) «${r.sample}»`).join('\n  ') : ''));
    console.log(`ПОЧТИ МЁРТВЫЕ (1-2 действия, меньше 400 знаков, и не пусто): ${thin.length}`
      + (thin.length ? '\n  ' + thin.map(r => `${r.id} (${r.fn}, действий ${r.acts}, знаков ${r.chars}) «${r.sample}»`).join('\n  ') : ''));
  }
  // Сорванные вызовы — не находка приложения, а дыра в охвате, и молчать о
  // ней нельзя: отчёт без этой строки выглядит полным.
  if (torn.length) {
    console.log(navs.length
      ? `СТРАНИЦА УХОДИЛА С АДРЕСА ${navs.length} раз(а): ${navs.join(' ')}`
      : 'СТРАНИЦА НИКУДА НЕ УХОДИЛА — срыв не в навигации, ищите в открывашке');
    console.log(`ОБХОД СОРВАЛСЯ НА ВЫЗОВАХ: ${torn.length} — ${torn.join(' ')}`
      + ' (страница перезагрузилась; эти экраны не мерились)');
    process.exitCode = 2;
  }
  if (missed.length) {
    // Список печатается ЦЕЛИКОМ: именно он и говорит, куда смотреть дальше.
    // Обрезанный на двенадцати, он превращался в украшение отчёта.
    console.log(`не показано экранов: ${missed.length} — ${missed.join(' ')}`);
  }
  if (seedDead.length) {
    // Затравка сломалась — её переменную переименовали или открывашку
    // переписали. Экран при этом просто выпадает из охвата, а это ровно то
    // молчание, против которого затравка и заведена.
    console.log(`ЗАТРАВКА НЕ СРАБОТАЛА: ${seedDead.join(' ')}`
      + ' — экран не открылся, состояние ставится не тем, чем нужно');
    process.exitCode = 2;
  }
  // Знаменатель прохода с выделением. Ноль значит, что полоса действий не
  // показалась ни разу, и «закрытого при выделении нет» не значит ничего.
  console.log(`экранов, где удалось выделить строки: ${selScreens}`);
  if (scrollStuck.length) {
    console.log(`прокрутка не дошла до конца: ${scrollStuck.length}`
      + ` — ${scrollStuck.slice(0, 10).join(' ')}`
      + ' (закрытый текст там НЕ мерился)');
  }
  if (failEnMode) {
    console.log(`экранов, где во время замера висел тост: ${enToastSeen}`);
    if (!enToastSeen) {
      console.log('ВЕТКА ТОСТА НЕ ПРОВЕРЕНА — «английского нет» сказано только про экран');
      process.exitCode = 2;
    }
  }
  console.log(`с находками: ${report.length}`);
  report.forEach(r => console.log('  ' + r));
  if (hints.length) {
    console.log(`\nмашинный и английский текст на экране (ПОДСКАЗКА, не находка`
      + ` — заглушка отдаёт одну форму ответа на все маршруты и сама порождает`
      + ` часть этих мест, а часть латиницы законна: имена, домены, дословные`
      + ` слова Telegram рядом с переводом; проверять каждое вручную):`
      + ` ${hints.length}`);
    hints.forEach(h => console.log('  ' + h));
  }
  // Негодная мерка важнее находки: 1 прежде перетирала уже выставленную 2.
  if (report.length && process.exitCode !== 2) process.exitCode = 1;
  if (process.env.MINIAPP_REPORT) {
    const scrub = s => s.replace(/(Bearer\s+)\S+/gi, '$1[REDACTED]')
      .replace(/((?:token|password|secret|initData)["']?\s*[:=]\s*["']?)[^\s,;"']+/gi, '$1[REDACTED]')
      .replace(/((?:authorization|cookie|set-cookie)\s*[:=]\s*)[^\n|]+/gi, '$1[REDACTED]')
      .replace(/\b\d{6,12}:[A-Za-z0-9_-]{30,}\b/g, '[REDACTED]');
    fs.writeFileSync(process.env.MINIAPP_REPORT, JSON.stringify({
      schema: 1,
      status: process.exitCode === 2 ? 'invalid' : report.length ? 'findings' : 'clean',
      mode: failEnMode ? 'fail-en' : failMode ? 'fail' : emptyMode ? 'empty' : 'fat',
      width: VW, height: VH, theme: process.env.MINIAPP_THEME || 'dark',
      credentials: 'synthetic-only',
      coverage: { seen: [...seen].sort(), total: total.length, missed,
                  torn, seedDead, unopened: mute, probeDead, scrollStuck },
      // Только синтетические данные; дополнительно маскируем случайный
      // credential-shaped текст ошибки перед сохранением артефакта.
      findings: report.map(scrub),
      hints: hints.map(scrub),
    }, null, 2) + '\n');
  }
} else {
  if (tab !== 'home') {
    await page.evaluate((t) => { if (typeof navGo === 'function') navGo(t, null); else if (typeof goTab === 'function') goTab(t); }, tab);
    await page.waitForTimeout(1000);
  }
  const shot = path.join(outDir, `miniapp_${tab}.png`);
  await page.screenshot({ path: shot });
  const sc = await selfCheck();
  const m = await page.evaluate((src) => new Function('return (' + src + ')()')(), CLIPPED.toString());
  console.log(`screen=${tab} -> ${shot}`);
  console.log(`самопроверка мерки: заведомо обрезанный элемент найден=${sc.caught}`
    + ` | прежняя мерка (scrollWidth) его видит=${sc.old}`);
  console.log(`clipped: ${m.n === 0 ? 'OK' : 'ОБРЕЗАНО ' + m.n + ' — ' + m.worst.join(' ; ')}`);
  console.log(`js-errors: ${live.length}`);
  live.slice(0, 15).forEach(e => console.log('  ' + e));
}
await browser.close();
if (autoServer) await new Promise((ok) => autoServer.close(ok));
