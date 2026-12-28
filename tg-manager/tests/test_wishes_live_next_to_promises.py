"""Желания клиентов видно рядом с обещаниями — вкладкой, а не вторым экраном.

Обещания и ожидания — один вопрос «что мы кому должны». Разводить их по
разным дверям значило бы заставить владельца помнить, в какой смотреть;
замысел продукта (docs/INTENT.md, пункт 6) прямо велит делать на том, что
уже есть, не плодя экраны.

«Ждёт» — не наше предположение, а флаг: человек САМ просил сообщить, когда
товар появится. Остальные просто спрашивали, и догонять их нечем.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def test_желания_это_вкладка_а_не_новый_экран():
    assert "promisesTab(" in SCREEN and "_PR_TAB" in SCREEN
    assert "🧾 Просят товар" in SCREEN
    # Отдельного экрана у желаний нет: ни разметки, ни файла, ни плитки.
    assert 'id="s-wishes"' not in HTML
    assert not (ROOT / "mini_app" / "screens" / "wishes.js").exists()
    assert "openWishes()" not in HTML


def test_ручка_желаний_скоупит_и_считает_ожидающих():
    assert 'add_get("/api/miniapp/wishes"' in API
    assert "w.owner_id = $1 AND w.status = 'open'" in API, "скоуп и только открытые"
    # «Ждёт» — это флаг notify, а не догадка.
    assert '"waiting": bool(r["notify"])' in API
    assert 'request.query.get("waiting")' in API
    # Группы спроса берутся из реестра, а не считаются заново.
    assert "crm_promises.wish_groups(pool, int(uid), limit=5)" in API


def test_желание_закрывает_человек_и_только_своё():
    assert 'add_post("/api/miniapp/wishes/{wish_id}/status"' in API
    # Два перехода: привезли или больше не ждём. Автозакрытия нет.
    assert 'status not in ("done", "dropped")' in API
    assert "crm_promises.set_wish_status(pool, int(uid), wid, status)" in API
    # Чужое и несуществующее отвечают одинаково.
    assert "Желание не найдено" in API
    # Пятисотки не молчат.
    assert 'log.exception("wishes_list uid=%s", uid)' in API
    assert 'log.exception("wish_status uid=%s id=%s", uid, wid)' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/wishes" in snap
    assert "POST /api/miniapp/wishes/{wish_id}/status" in snap


def test_экран_не_выдаёт_спрашивавших_за_ожидающих():
    assert "просил сообщить" in SCREEN and "сообщить не просил" in SCREEN
    # Пусто под отбором и пусто вообще — разные слова.
    assert "Сообщить никто не просил" in SCREEN and "Желаний пока нет" in SCREEN
    # Слова клиента — данные: товар и цитата только через esc().
    assert "esc(w.item || 'без названия')" in SCREEN
    assert "esc(String(w.quote).slice(0, 160))" in SCREEN
    # Ошибка даёт путь назад.
    assert "errHtml(errRu(e), 'loadWishes()')" in SCREEN
