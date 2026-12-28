"""«Сегодня» — отбор обещаний, которые ещё можно сдержать.

Нарушенные уже нарушены, до завтрашних есть целый день, а сегодняшний срок —
единственный, на который владелец ещё влияет. Такого отбора не было: он
видел либо всё подряд, либо срез по тому, чьё обещание.

День считается в поясе ВЛАДЕЛЬЦА: по UTC «сегодня» у киевлянина начинается
в три ночи, и вечернее обещание попало бы во «вчера».
"""
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from services.crm_promises import day_bounds

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")


def test_день_считается_по_поясу_владельца():
    kyiv = ZoneInfo("Europe/Kyiv")
    # Половина второго ночи по UTC — это уже 28-е в Киеве (UTC+2).
    a, b = day_bounds(dt.datetime(2026, 12, 28, 1, 30, tzinfo=dt.timezone.utc), kyiv)
    assert (a, b) == (dt.datetime(2026, 12, 27, 22, 0, tzinfo=dt.timezone.utc),
                      dt.datetime(2026, 12, 28, 22, 0, tzinfo=dt.timezone.utc))
    assert a.astimezone(kyiv).hour == 0 and b - a == dt.timedelta(days=1)
    # По UTC границы другие — ровно та ошибка, от которой это и защищает.
    u, _ = day_bounds(dt.datetime(2026, 12, 28, 1, 30, tzinfo=dt.timezone.utc), dt.timezone.utc)
    assert u != a


def test_отбор_берёт_только_открытые_и_только_этот_день():
    # Отбор описан в одном месте (_filters), потому что им пользуется и
    # экран, и файл обещаний: второе описание разошлось бы с первым.
    i = API.index('if due == "today":')
    block = API[i:i + 400]
    assert "p.status = 'open' AND p.due_at >=" in block
    # А границы дня берутся по поясу владельца там, где отбор собирается.
    j = API.index("where, extra = _filters(")
    around = API[j - 400:j + 400]
    assert "crm_promises.owner_tz(pool, int(uid))" in around
    assert "crm_promises.day_bounds(now, tz)" in around
    assert 'request.query.get("due")' in around
    # Число на кнопке считает база по всем обещаниям, а не по строкам экрана.
    assert '"today": today_cnt' in API
    assert "WHERE owner_id = $1 AND status = 'open' AND due_at >= $2 AND due_at < $3" in API
    assert 'log.exception("promises_list today uid=%s", uid)' in API


def test_кнопка_и_пустые_слова_не_врут():
    assert "onclick=\"promisesToday()\"" in SCREEN
    assert '>📅 Сегодня' in SCREEN
    assert "' · ' + num(d.today)" in SCREEN
    # Путь с параметром в постоянном месте: иначе храповик чтения не разберёт.
    assert "'&due=' + (_PR_DUE ? 'today' : 'all')" in SCREEN
    # Пусто под отбором и пусто вообще — разные слова, и пустота под отбором
    # честно говорит, что нарушенные могут лежать глубже.
    assert "'На сегодня сроков нет'" in SCREEN
    assert "Нарушенные при этом могут лежать — снимите отбор." in SCREEN
