"""Обещания уходят с экрана файлом — и с тем же отбором, что на экране.

Экран хорош, пока обещаний полсотни. Дальше владельцу надо разложить их по
дням, отдать помощнику или распечатать на утро, а для этого нужен файл
(docs/INTENT.md, пункт 7: отчёт по операции).

Главная ловушка такого файла — разойтись с экраном: нажал «Сегодня»,
скачал — а в файле весь список. Поэтому отбор описан в одном месте и экран
с файлом берут его оттуда.
"""
from pathlib import Path

from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
PURE = (ROOT / "services" / "crm_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def test_дверь_есть_и_она_читающая():
    assert "/api/miniapp/promises.csv" in api_routes()


def test_файл_берёт_тот_же_отбор_и_не_молчит_об_обрезке():
    src = api_function("promises_csv")
    assert "_filters(" in src, "отбор описан один раз, иначе файл разойдётся с экраном"
    assert "request.query.get(\"who\")" in src and "request.query.get(\"due\")" in src
    assert "p.owner_id = $1" in src, "чужие обещания в файл не попадают"
    # Потолок свой, и он виден вызывающему, а не спрятан в чужой подписи.
    assert "LIMIT {PROMISE_EXPORT}" in src
    assert "SELECT COUNT(*) FROM crm_promises" in src, "всего строк — чтобы сказать об обрезке"
    assert "crm_promises.promises_csv(items, total)" in src
    assert 'log.exception("promises_csv uid=%s", uid)' in src, "пятисотка не молчит"
    assert "Обещаний по этому отбору нет" in src


def test_в_файле_подписи_экрана_и_метка_юникода():
    i = PURE.index("def promises_csv(")
    body = PURE[i:i + 2200]
    assert "WHO_LABELS.get(" in body, "«Мы»/«Клиент» — те же слова, что на экране"
    assert "STATUS_LABELS.get(" in body
    assert 'delimiter=";"' in body, "Excel в России читает точку с запятой"
    assert 'encode("utf-8-sig")' in body, "без BOM Excel показал бы кракозябры"
    assert "и ещё " in body and "обещаний: в файле первые" in body


def test_кнопка_на_экране_шлёт_отбор_в_том_же_месте():
    assert "onclick=\"promisesCsv()\"" in SCREEN
    i = SCREEN.index("function promisesCsv()")
    body = SCREEN[i:i + 400]
    assert "'/api/miniapp/promises.csv?who=' + encodeURIComponent(_PR_WHO)" in body
    assert "+ '&due=' + (_PR_DUE ? 'today' : 'all')" in body
