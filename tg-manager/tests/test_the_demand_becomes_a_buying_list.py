"""Спрос выгружается списком закупки, а не только показывается.

Экран показывает 50 записей и пять самых частых товаров: этого хватает
глазами, но не хватает, чтобы собрать заказ поставщику. Файл отдаёт весь
открытый спрос по товарам, крупный первым (docs/INTENT.md, пункт 7: отчёт
по операции файлом, и пункт 9: массовый рычаг).
"""
import datetime as dt
from pathlib import Path

from services import crm_promises

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")

ROW = {"item": "синее платье", "people": 3, "n": 4, "waiting": 2,
       "top_price": 4500.0, "first_at": dt.datetime(2026, 12, 1),
       "last_at": dt.datetime(2026, 12, 20)}


def test_в_файле_то_что_нужно_закупщику():
    text = crm_promises.demand_csv([ROW]).decode("utf-8-sig")
    head, line = text.strip().splitlines()
    assert head.split(";") == ["Товар", "Людей просят", "Записей", "Ждут сообщения",
                              "Готовы платить, максимум", "Первый раз", "Последний раз"]
    assert line == "синее платье;3;4;2;4500.00;2026-12-01;2026-12-20"
    # BOM: Excel без него читает кириллицу кракозябрами.
    assert crm_promises.demand_csv([ROW]).startswith(b"\xef\xbb\xbf")


def test_обрезка_не_молчит():
    # Товаров больше, чем строк: закупщик должен это видеть, а не считать,
    # что весь спрос перед ним.
    text = crm_promises.demand_csv([ROW], 3).decode("utf-8-sig")
    assert "… и ещё 2 товаров: в файле первые 1 по числу покупателей" in text
    # Ровно столько, сколько есть — никакой лишней строки.
    assert "и ещё" not in crm_promises.demand_csv([ROW], 1).decode("utf-8-sig")
    assert "и ещё" not in crm_promises.demand_csv([ROW]).decode("utf-8-sig")


def test_потолок_виден_в_обработчике():
    assert "DEMAND_SHOW = 500" in API
    assert "demand_rows(pool, int(uid), limit=DEMAND_SHOW)" in API
    assert "demand_total(pool, int(uid))" in API
    assert "demand_csv(rows, total)" in API


def test_пустые_поля_не_выдумываются():
    thin = dict(ROW, top_price=None, first_at=None, last_at=None)
    line = crm_promises.demand_csv([thin]).decode("utf-8-sig").strip().splitlines()[1]
    assert line == "синее платье;3;4;2;;;"


def test_формула_из_переписки_не_исполнится_в_excel():
    # Товар — слова человека: «=HYPERLINK(...)» в ячейке Excel выполняется.
    text = crm_promises.demand_csv([dict(ROW, item="=2+5")]).decode("utf-8-sig")
    assert "\n=2+5;" not in text and ";=2+5;" not in text


def test_спрос_считается_по_людям_и_по_владельцу():
    src = (ROOT / "services" / "crm_promises.py").read_text(encoding="utf-8")
    i = src.index("async def demand_rows")
    sql = src[i:i + 1200]
    assert "COUNT(DISTINCT contact_id) AS people" in sql, "четыре записи одного человека — это один покупатель"
    assert "WHERE owner_id = $1 AND status = 'open'" in sql
    assert "COUNT(*) FILTER (WHERE notify) AS waiting" in sql
    assert "ORDER BY COUNT(DISTINCT contact_id) DESC" in sql


def test_выгрузка_доступна_и_отвечает_честно():
    assert 'add_get("/api/miniapp/wishes.csv", wishes_csv)' in API
    assert '"Требуется вход в Infragram", 401' in API
    assert '"Спроса пока нет: собирать нечего", 404' in API
    assert 'log.exception("wishes_csv uid=%s", uid)' in API
    assert 'filename="infragram-demand.csv"' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/wishes.csv" in snap
    # Кнопка есть только когда есть что выгружать, и идёт через пропуск на один
    # путь, а не через токен сессии в строке запроса.
    assert "onclick=\"wishesCsv()\"" in SCREEN
    assert "openTicketLink('/api/miniapp/wishes.csv'" in SCREEN
    assert "const buy = (d.items || []).length" in SCREEN
