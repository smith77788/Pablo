"""Карточка операции, которая хранит только ссылку на свой объект, не пуста.

Прогрев в чате, активность в своих ресурсах, сетка контента, скан ниши и
передача подарков ставятся с params вида {"session_id": 7}. Всё, что владелец
настроил, — в строке объекта, и вкладка «Параметры» писала «Параметров для
показа нет» (жалоба владельца 24.12.2026 на экраны операций). Теперь карточка
читает строку объекта со скоупом владельца и показывает её настройки.
"""
from __future__ import annotations

from services import op_params_view as pv


def test_every_reference_op_points_at_its_own_table_with_safe_columns():
    for op, (key, table, fields) in pv.REF_VIEWS.items():
        assert key.endswith("_id") and table.isidentifier(), op
        for col, label, kind in fields:
            assert col.isidentifier() and label, (op, col)
            assert not pv._secret(col), f"{op}: секретная колонка {col} на экране"
        cols = {c for c, _l, _k in fields}
        assert not cols & {"payment_method_id", "payment_source", "session_str"}, op


def test_lookup_takes_only_a_positive_id_from_params():
    assert pv.ref_lookup("chat_warmup", {"session_id": 7, "scheduled": True}) == (
        "chat_warmup_sessions",
        ("chat_ref", "mode", "intensity", "account_ids", "messages_sent"), 7)
    assert pv.ref_lookup("chat_warmup", {"session_id": "x"}) is None
    assert pv.ref_lookup("chat_warmup", {"session_id": 0}) is None
    assert pv.ref_lookup("mass_publish", {"session_id": 7}) is None
    assert pv.ref_lookup("chat_warmup", "не словарь") is None


def test_the_objects_settings_read_like_a_human_wrote_them():
    row = {"name": "Утро", "resource_refs": ["@a", "@b"], "account_ids": [31, 32],
           "current_day": 0, "target_days": 14, "daily_actions": 8}
    view = pv.describe_ref("resource_activity", row, {31: "Xfbcpax"})
    rows = {r["label"]: r["value"] for r in view}
    assert rows["Ресурсы"] == "2: @a, @b"
    assert rows["Аккаунты"] == "2: Xfbcpax, #32"
    # Ноль — это ноль, а не «все», как у лимитов.
    assert rows["Пройдено дней"] == "0" and rows["Всего дней"] == "14"
    assert pv.ref_account_ids("resource_activity", row) == {31, 32}
    gift = {r["label"]: r["value"] for r in pv.describe_ref(
        "gift_transfer", {"name": "НГ", "recipient_username": "anna", "total_gifts": 3})}
    assert gift["Получатель"] == "@anna" and gift["Подарков"] == "3"
    assert pv.describe_ref("chat_warmup", None) == []


def test_the_card_route_reads_the_object_for_the_owner(monkeypatch):
    from tests.test_the_operation_card_says_what_was_launched import _Pool, _get

    seen: list = []

    class WarmupPool(_Pool):
        async def fetchrow(self, sql, *args):
            if "FROM chat_warmup_sessions" in sql:
                seen.append((sql, args))
                return {"chat_ref": "@club", "mode": "reply", "intensity": "low",
                        "account_ids": [31], "messages_sent": 12}
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="chat_warmup",
                           _params={"session_id": 7, "scheduled": True}, _result={})
            return row

        async def fetch(self, sql, *args):
            if "FROM tg_accounts" in sql:
                return [{"id": 31, "first_name": "Xfbcpax", "username": None,
                         "phone": None, "acc_status": "active"}]
            return await super().fetch(sql, *args)

    status, body = _get(monkeypatch, "/api/miniapp/operation/5", WarmupPool())
    assert status == 200, body
    assert seen and "WHERE id=$1 AND owner_id=$2" in seen[0][0] and seen[0][1] == (7, 777), (
        "объект операции читается без скоупа владельца")
    params = {r["label"]: r["value"] for r in body["params_view"]}
    assert params["Чат"] == "@club" and params["Аккаунты"] == "1: Xfbcpax", params
    assert [e["name"] for e in body["executors"] if e["chosen"]] == ["Xfbcpax"]
