"""Обещания видно по всем клиентам сразу, а не по одному в карточке.

Реестр обещаний («пришлём счёт до пятницы», «оплачу в понедельник») живёт в
services/crm_promises и показывался только внутри карточки одного клиента.
Владелец с сотней клиентов так не узнаёт, где горит: в «Итогах» появляется
«Наши обещания просрочены: 3», а идти с этим было некуда.
"""
import datetime as dt
from pathlib import Path

from services.mini_app_promises import SHOW, name_of, overdue_days, who_is_ours

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")


def test_чьё_обещание_различается_строго():
    assert who_is_ours("us") is True
    assert who_is_ours("client") is False
    # Неизвестное чужим не считаем своим: «мы не прислали счёт» и «клиент не
    # заплатил» требуют разных действий.
    assert who_is_ours("") is False
    assert who_is_ours(None) is False


def test_имя_клиента_не_выдумывается():
    assert name_of({"first_name": "Иван", "last_name": "Петров"}) == "Иван Петров"
    assert name_of({"display_name": "Ромашка"}) == "Ромашка"
    assert name_of({"username": "@ivan"}) == "@ivan"
    assert name_of({"username": "ivan"}) == "@ivan"
    # Имени нет — так и сказано, а не подставлено «Клиент №17».
    assert name_of({}) == "клиент без имени"
    # Имя важнее ника, как и в напоминаниях бота.
    assert name_of({"first_name": "Иван", "username": "ivan"}) == "Иван"


def test_просрочка_считается_в_полных_днях():
    now = dt.datetime.now(dt.timezone.utc)
    assert overdue_days(now - dt.timedelta(days=3, hours=1), now) == 3
    # Срок сегодня — ноль дней, а не «не просрочено»: день ещё идёт.
    assert overdue_days(now - dt.timedelta(hours=2), now) == 0
    # Срок в будущем просрочкой не считается.
    assert overdue_days(now + dt.timedelta(days=1), now) is None
    assert overdue_days(None, now) is None


def test_ручка_берёт_нарушено_из_реестра_и_скоупит_по_владельцу():
    assert "crm_promises" in API
    assert "p.owner_id = $1" in API, "скоуп по владельцу обязателен"
    assert "crm_promises.promise_view" in API, "«нарушено» считает реестр, не ручка"
    # Берём на одну строку больше потолка, чтобы честно сказать «показаны первые».
    assert "LIMIT {SHOW + 1}" in API and SHOW == 50


def test_экран_есть_плитка_и_дверь():
    assert '<div class="screen" id="s-promises">' in HTML
    assert '<script src="screens/promises.js"></script>' in HTML
    # Экран без плитки в каталоге «Все функции» недоступен нигде.
    assert 'onclick="openPromises()"' in HTML
    assert "'Обещания':'" in HTML, "у плитки нет описания в каталоге"
    sections = (ROOT / "services" / "task_sections.py").read_text(encoding="utf-8")
    assert '"Обещания"' in sections, "плитки нет в карте разделов"
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/promises" in snap, "маршрут не в слепке"


def test_экран_говорит_правду_о_срезе_и_о_потолке():
    # Пусто под срезом и пусто вообще — разные вещи и разные слова.
    assert "В этом срезе обещаний нет" in SCREEN and "Обещаний пока нет" in SCREEN
    # Клиенту отсюда ничего не уходит — экран об этом говорит прямо.
    assert "Клиенту отсюда ничего не уходит" in SCREEN
    # Список обрезан — экран это признаёт и даёт дойти до хвоста страницами.
    assert "'Показаны ' + num(off + 1) + '–' + num(off + n)" in SCREEN
    assert "Ещё ' + num(d.show) + ' →" in SCREEN
    # Срез всегда в одном месте запроса, даже пустой: путь, склеенный по
    # условию, не сопоставить с ручкой.
    assert "'/api/miniapp/promises?who=' + encodeURIComponent(_PR_WHO)" in SCREEN
    # Ошибка даёт путь назад (храповик экранов).
    assert "errHtml(errRu(e), 'loadPromises()')" in SCREEN
    # Текст обещания — слова человека, то есть данные: только через esc().
    assert "esc(String(p.text || '').slice(0, 200))" in SCREEN


def test_карточки_итогов_ведут_на_этот_экран():
    dash = (ROOT / "services" / "mini_app_dashboard.py").read_text(encoding="utf-8")
    assert dash.count('"screen": "promises"') == 2, "обе карточки ведут к обещаниям"
    body = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text(encoding="utf-8")
    assert "promises: () => (typeof openPromises === 'function') && openPromises()," in body


def test_обещание_закрывает_человек_и_только_своё():
    """Из экрана можно закрыть, снять и подтвердить срок — и ничего больше.

    Автозакрытия в реестре нет нарочно: «сделано» решает владелец. Чужое
    обещание тронуть нельзя, и по ответу нельзя узнать, есть ли оно у соседа.
    """
    assert 'add_post("/api/miniapp/promises/{promise_id}/status"' in API
    # Три перехода и ни одного больше: остальные статусы реестра выдумывать
    # приложению незачем.
    assert 'status not in ("open", "done", "cancelled")' in API
    # Смену статуса делает реестр — там же, где её делает карточка клиента.
    assert "crm_promises.set_status(pool, int(uid), pid, status)" in API
    # Чужое и несуществующее отвечают одинаково.
    assert "Обещание не найдено" in API and '404' in API
    assert "promiseSet(" in SCREEN
    # Ошибку экран показывает, а не глотает: иначе владелец решит, что сделано.
    assert "toast('⚠️ ' + errRu(e));" in SCREEN
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/promises/{promise_id}/status" in snap


def test_видно_откуда_обещание_и_на_чём_оно_основано():
    """Обещание, найденное ИИ, показывается вместе с цитатой из переписки.

    Владелец вправе не верить разбору на слово: по цитате видно, на чём ИИ
    основал обещание. Цитата — слова человека, то есть данные, и экранируется.
    Цитаты не сохранилось — так и сказано, а не подставлен текст обещания.
    """
    assert "🤖 нашёл ИИ в переписке" in SCREEN
    assert "✍️ записано руками" in SCREEN
    assert "цитаты не сохранилось" in SCREEN
    assert "esc(String(p.quote).slice(0, 160))" in SCREEN
    # Ручка отдаёт и источник, и цитату — иначе показывать нечего.
    assert '"source"' in (ROOT / "services" / "crm_promises.py").read_text(encoding="utf-8")
    assert "crm_promises.promise_view" in API


def test_плитка_обещаний_показывает_своё_число():
    """Каталог «Все функции» нужен, чтобы решить, КУДА идти.

    Просроченное важнее общего счёта: «12 обещаний» не говорит, горит ли
    что-нибудь сейчас. Ноль просроченных при ждущих — тоже ответ, и он
    печатается словами, а не пустым местом.
    """
    counters = (ROOT / "mini_app" / "screens" / "catalog_counters.js").read_text(encoding="utf-8")
    assert "promises: 'm-promises-val'," in counters, "плитке некуда писать число"
    assert "' просрочено'" in counters and "' ждут срока'" in counters
    assert "'обещаний нет'" in counters
    assert 'id="m-promises-val"' in HTML
    cat = (ROOT / "services" / "mini_app_catalog.py").read_text(encoding="utf-8")
    assert '("promises", """SELECT COUNT(*) FILTER (' in cat
    # Скоуп по владельцу — в самом запросе, как у всех счётчиков каталога.
    assert "FROM crm_promises WHERE owner_id=$1" in cat
    # Условие «нарушено» — то же самое, что у реестра и карточек «Итогов».
    assert "status='open' AND due_at IS NOT NULL AND due_at < NOW()" in cat
