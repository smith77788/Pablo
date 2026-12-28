"""Поиск во «Входящих» спрашивает базу, а не загруженную сотню.

Экран показывает сто разговоров из тридцати тысяч и писал «Ничего не
найдено» — у владельца это читается как «такого человека нет вовсе». Слияние
разговоров и так идёт по ВСЕМ источникам и всем разговорам владельца, так
что честный отбор стоил только того, чтобы его туда поставить
(docs/INTENT.md, пункты 3 и 8).

Текст последнего сообщения лежит шифром и расшифровывается только ради
поиска: иначе «найти по слову из переписки» было бы обещанием, которого
продукт не держит.
"""
from pathlib import Path

from services.unified_inbox import QUERY_MAX, search_threads

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_crm.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")


def test_ищет_по_имени_нику_id_и_тексту():
    rows = [
        {"name": "Иван Петров", "username": "ivan"},
        {"name": "", "username": "kolya77"},
        {"peer_user_id": 991122, "last_text": "когда счёт?"},
        {"name": "Шифр", "last_text_enc": "E"},
        {"name": "Чужой", "last_text": "ничего"},
    ]
    names = lambda res: [r.get("name") or r.get("username") or r.get("peer_user_id") for r in res]
    assert names(search_threads(rows, "петров")) == ["Иван Петров"]
    assert names(search_threads(rows, "@kolya")) == ["kolya77"], "ник ищется и с собакой"
    assert names(search_threads(rows, "9911")) == [991122], "по id тоже"
    assert names(search_threads(rows, "счёт")) == [991122]
    # Шифр раскрывается ровно ради поиска, и только если дали чем.
    assert names(search_threads(rows, "оплата", lambda e: "оплата завтра")) == ["Шифр"]
    assert names(search_threads(rows, "оплата")) == []
    # Пустой запрос — не отбор: список остаётся целым.
    assert len(search_threads(rows, "  ")) == len(rows)


def test_ё_и_е_для_ищущего_одно_слово():
    rows = [{"name": "Пётр"}]
    assert search_threads(rows, "петр") == rows
    assert search_threads(rows, "Пётр") == rows


def test_сломанный_шифр_не_ломает_поиск():
    def boom(_enc):
        raise ValueError("ключ не тот")

    rows = [{"name": "Иван", "last_text_enc": "E"}]
    assert search_threads(rows, "иван", boom) == rows, "по имени всё равно находит"
    assert search_threads(rows, "счёт", boom) == []


def test_длинный_запрос_обрезан():
    assert QUERY_MAX == 64
    rows = [{"name": "а" * 80}]
    assert search_threads(rows, "а" * 200) == rows


def test_отбор_стоит_в_общем_пути_чтения_и_ответ_о_нём_говорит():
    i = UI.index("async def list_threads(")
    body = UI[i:UI.index("async def _none(")]
    assert "query: str | None = None" in body
    assert "await asyncio.to_thread(search_threads, picked, needle, _decrypt)" in body, \
        "расшифровка в потоке: цикл событий держит бота и исполнителя"
    assert '"query": needle,' in body
    # Счёт среза и «есть ещё» считаются ПОСЛЕ поиска, иначе строка «показано
    # 100 из 30 000» звала бы догружать то, что под поиск не подходит.
    assert body.index('await asyncio.to_thread(search_threads') < body.index('"shown_total": len(picked)')
    assert 'query=request.query.get("q")' in API


def test_экран_спрашивает_сервер_и_не_врёт_о_месте_поиска():
    assert "+ '&q=' + encodeURIComponent(_ibQuery));" in SCREEN
    assert SCREEN.count("+ '&q=' + encodeURIComponent(") >= 3, \
        "запрос едет и в первом чтении, и в догрузке, и в самом поиске"
    assert "Поиск идёт по всем ' + num(_ibShownTotal)" in SCREEN
    assert "Поиск идёт по загруженным" not in SCREEN, "старая оговорка стала неправдой"
    # Пауза, а не чтение на каждую букву.
    assert "setTimeout(function () { _ibSearchTimer = null; _ibSearchNow(); }, 400)" in SCREEN
    # Чужой ответ на экране — та же ложь, что поиск по загруженному.
    assert "if (!_ibListIsCurrent(epoch) || asked !== _ibQuery) return;" in SCREEN
    assert "'Ничего не найдено среди всех ' + num(_ibShownTotal)" in SCREEN
