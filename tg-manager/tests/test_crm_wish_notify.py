"""«Появилось»: сообщение тем, кто ждёт товар и просил сообщить."""
from __future__ import annotations

import pathlib

from services import crm_wish_notify as W

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_draft_names_the_item():
    assert "«платье M»" in W.draft("платье M")


def test_only_clients_who_wrote_to_the_bot_are_reachable():
    ok, no_bot = W.split([{"wish_id": 1, "bot_id": 5}, {"wish_id": 2, "bot_id": None}])
    assert [r["wish_id"] for r in ok] == [1] and no_bot == 1


def test_rules_are_in_the_sql_and_code():
    sql = W._RECIPIENTS_SQL
    # Только просившие сообщить, открытые, и бот именно этого владельца.
    assert "w.status = 'open' AND w.notify" in sql
    assert sql.count("b.added_by = w.owner_id") == 2
    src = (ROOT / "services/crm_wish_notify.py").read_text(encoding="utf-8")
    # Закрыть до отправки (второе нажатие не шлёт), вернуть при неудаче.
    assert src.index("RETURNING id") < src.index("bot_api.send_message(")
    assert "SET status = 'open'" in src and "html.escape(text)" in src


def test_ui_sends_only_after_confirm():
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    i = js.index("async function wishTell(")
    assert js.index("'Отправить ' + n", i) < js.index("method: 'POST'", i)
    assert "w.notify ? [{value: 'tell'" in js


def test_drop_queue_first_by_order():
    """Дроп с очередью (Д3): партия из 2 — пишем первым двум по очереди."""
    from services.crm_wish_notify import split
    rows = [{"wish_id": 1, "bot_id": 5}, {"wish_id": 2, "bot_id": None},
            {"wish_id": 3, "bot_id": 5}, {"wish_id": 4, "bot_id": 5}]
    ok, no_bot = split(rows, 2)
    assert [r["wish_id"] for r in ok] == [1, 3] and no_bot == 1
    assert [r["wish_id"] for r in split(rows)[0]] == [1, 3, 4]
    assert [r["wish_id"] for r in split(rows, 0)[0]] == [1, 3, 4]


def test_queue_order_is_by_request_time():
    from services.crm_wish_notify import _RECIPIENTS_SQL
    assert "ORDER BY q.wish_id" in _RECIPIENTS_SQL
