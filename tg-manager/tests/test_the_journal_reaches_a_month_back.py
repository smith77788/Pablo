"""Журнал виден на всю глубину хранения, а не только за неделю.

Уборка держит строки завершённых операций 30 суток
(db_maintenance._prune_operation_log), а экран брал ровно неделю: операция
двухнедельной давности в базе ЕСТЬ, а на экране её нет — и владелец думает,
что журнал стёрся (docs/INTENT.md, пункт 8).

Дольше месяца не обещаем: там уже правда ничего нет.
"""
from pathlib import Path

from services.operation_evidence import AUDIT_DAYS, AUDIT_WINDOWS, audit_days
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "operation_evidence.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "action_log.js").read_text(encoding="utf-8")
MARKUP = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def test_в_запрос_уходит_только_разрешённое_число():
    assert AUDIT_WINDOWS == (7, 30) and AUDIT_DAYS == 7
    assert audit_days("30") == 30 and audit_days(30) == 30
    # Чужое значение — умолчание, а не отказ и не подстановка в SQL.
    for junk in (None, "", "1; DROP TABLE operation_log", 999, -1, 7.5, object()):
        assert audit_days(junk) == 7, junk


def test_окно_подставляется_в_запрос_через_проверку():
    i = SRC.index("async def audit_page(")
    body = SRC[i:i + 600]
    assert "days = audit_days(days)" in body, "в текст запроса уходит только проверенное"
    assert "interval '{days} days'" in SRC


def test_обе_двери_принимают_окно_и_ответ_его_называет():
    page = api_function("audit_trail")
    assert 'audit_days(request.query.get("days"))' in page
    assert "audit_page(pool, uid, limit, offset, q, verdict, days)" in page
    assert '"days": days,' in page, "экран должен знать, за какое окно ему ответили"
    csv = api_function("audit_csv_file")
    assert 'audit_days(request.query.get("days"))' in csv, "файл берёт то же окно"


def test_экран_переключает_окно_и_не_врёт_пустотой():
    assert "let AL_DAYS = 7;" in SCREEN
    assert "days:AL_DAYS" in SCREEN, "окно уходит в запрос списка"
    assert "+ '&days=' + encodeURIComponent(AL_DAYS)" in SCREEN, "и в файл"
    assert "function alDays(d)" in SCREEN and "(Number(d) === 30) ? 30 : 7" in SCREEN
    assert '<div id="alDaysSeg"></div>' in MARKUP, "переключателю нужно место в разметке"
    assert "txt('alDaysSeg', _alDaysSeg());" in SCREEN
    # Пустота называет окно и зовёт глубже, а под месяцем честно говорит, что
    # дальше ничего нет.
    assert "'За месяц нет совпадений'" in SCREEN
    assert "Дольше месяца журнал не хранится." in SCREEN
    assert "'Показать за месяц'" in SCREEN
    assert "AL_DAYS === 30 ? 'Совпадений за месяц' : 'Совпадений за неделю'" in SCREEN
