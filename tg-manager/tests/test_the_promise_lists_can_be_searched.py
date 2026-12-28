"""По обещаниям и желаниям можно искать — и ищет база, а не экран.

Списки идут страницами по пятьдесят. Владелец помнит «Соколов» или «счёт», а
не номер страницы, и без поиска нужное обещание приходилось пролистывать.
Отбор показанных строк тут не годится вовсе: «нет среди пятидесяти» читалось
бы как «нет вовсе» (docs/INTENT.md, пункты 8 и 9).

Слова человека идут в запрос ПАРАМЕТРОМ: это данные, а не кусок SQL.
"""
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def test_запрос_обрезан_и_идёт_параметром():
    assert "QUERY_MAX = 64" in API
    i = API.index("def _needle(")
    body = API[i:i + 600]
    assert '.strip().lstrip("@")[:QUERY_MAX]' in body
    # Ни одного места, где запрос склеивают с текстом SQL.
    assert "ILIKE '%" not in API, "подстановка в текст запроса — дыра"
    assert 'extra.append(f"%{needle}%")' in API


def test_обещания_ищутся_по_человеку_и_по_словам():
    i = API.index("def _filters(")
    body = API[i:API.index("def setup_routes(")]
    assert "needle: str = \"\"" in body
    for col in ("c.display_name", "c.first_name", "c.last_name", "c.username", "p.text"):
        assert col + " ILIKE $" in body, col
    # Один и тот же отбор идёт и в список, и в файл.
    assert "_filters(only, request.query.get(\"due\"), day_from, day_to, needle)" in API
    assert "_needle(request))" in API


def test_счёт_в_файле_умеет_соединение_с_контактами():
    src = api_function("promises_csv")
    i = src.index("SELECT COUNT(*) FROM crm_promises p")
    assert "LEFT JOIN unified_contacts c" in src[i:i + 400], \
        "отбор ищет по имени клиента — без соединения запрос просто упадёт"


def test_желания_ищутся_по_товару_и_по_человеку():
    src = api_function("wishes_list")
    assert "w.item ILIKE $2" in src
    assert "c.display_name ILIKE $2" in src
    assert "*args)" in src, "значения уходят параметрами"
    assert '"q": needle,' in src


def test_экран_спрашивает_сервер_и_не_врёт_пустотой():
    assert "function promisesSearch(v)" in SCREEN
    assert "oninput=\"promisesSearch(this.value)\"" in SCREEN
    # Запрос всегда на одном месте адреса, даже пустой.
    assert "return '&q=' + encodeURIComponent(_PR_Q);" in SCREEN
    assert SCREEN.count("+ _prQs());") == 2, "и обещания, и желания"
    # Пауза, а не чтение на каждую букву.
    assert "}, 400);" in SCREEN
    # Пусто под поиском — не «обещаний нет».
    assert "'Ничего не нашлось'" in SCREEN
    assert "Искали по всем обещаниям" in SCREEN
    assert "Искали по всем желаниям" in SCREEN
    assert "{label: 'Очистить поиск', fn: \"promisesSearch('')\"}" in SCREEN
    # Новый отбор читается со своего начала, а не с пятой страницы.
    i = SCREEN.index("function promisesSearch(v)")
    assert "_PR_OFF = 0;" in SCREEN[i:i + 400] and "_WSH_OFF = 0;" in SCREEN[i:i + 400]
