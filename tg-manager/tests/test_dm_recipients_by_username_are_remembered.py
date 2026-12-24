"""Получатель рассылки, заданный только @username, не теряется в журналах.

СЛУЧАЙ (24.12.2026, кампания «Сашка санек», операция №2549). Свой список из
190 получателей — все @username, без числового id. Журнал кампании ключевал
цель по tg_user_id, и у всех таких получателей он был 0: уникальный индекс
дедупа держал одну строку на всех. Итог на экранах:

  * отчёт «Дошло 4», а в «Исходах» и «По аккаунтам» — 1, в ленте «Пользователь 0»;
  * повторный прогон (дневной лимит, пауза, деплой) не узнавал уже получивших
    и писал им второй раз — прямая дорога к жалобам на спам и бану аккаунта;
  * экран операции читал operation_log, куда рассылка не писала ничего:
    «по журналу завершено 0», пустые «Цели», «Параметров для показа нет».

Здесь — чистые части исправления и запрос аудитории на заглушке. Поведение
индексов на живой базе — в test_dm_username_recipients_on_a_live_database_postgres.py.
"""
from __future__ import annotations

import asyncio

from services import dm_engine


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _DoneRowsPool:
    """Заглушка: журнал кампании уже знает этих получателей."""

    def __init__(self, rows):
        self.rows = rows
        self.queries: list[str] = []

    async def fetch(self, sql, *args):
        self.queries.append(sql)
        return self.rows


def _import_campaign(items):
    return {"id": 6, "owner_id": 1, "target_type": "import_list", "target_id": None,
            "params": {"import_list": items}}


def test_an_import_list_recipient_by_username_is_not_written_twice():
    """Главная поломка: после рестарта список шёл с начала по тем же людям."""
    items = [{"user_id": 0, "username": "Anna"}, {"user_id": 0, "username": "bob"},
             {"user_id": 0, "username": "carl"}, {"user_id": 555, "username": None}]
    pool = _DoneRowsPool([{"tg_user_id": 0, "uname": "anna"},
                          {"tg_user_id": 555, "uname": None}])
    targets = _run(dm_engine._get_targets(pool, _import_campaign(items)))
    assert [t["username"] for t in targets] == ["bob", "carl"], (
        "получатель, которому журнал уже записал отправку по @username, снова в "
        "очереди: он получит то же сообщение второй раз")


def test_a_username_with_an_at_sign_is_stored_bare():
    assert dm_engine.log_username(" @Anna ") == "Anna"
    assert dm_engine.log_username("") is None
    assert dm_engine.log_username(None) is None


def test_the_operation_journal_names_the_recipient_not_zero():
    assert dm_engine.dm_target_label(0, "anna") == "@anna"
    assert dm_engine.dm_target_label(783215441, None) == "783215441"
    assert dm_engine.dm_target_label(0, None) != "0"


def test_every_send_outcome_lands_in_the_operation_screen_vocabulary():
    """Статус и код итога строки — из словарей экрана операции, а не свои."""
    from services import op_status, outcome_codes

    known_codes = {o.code for o in outcome_codes.CATALOGUE}
    for kind in ("sent", "blocked", "skip", "unconfirmed", "flood", "peer_flood",
                 "auth", "retry", "что-то новое"):
        op_id, step, target, status, message, acc, outcome = dm_engine.dm_journal_row(
            2549, 7, 0, "anna", kind, 31, "UserPrivacyRestrictedError")
        assert (op_id, step, target, acc) == (2549, 7, "@anna", 31)
        assert status in op_status._LOG_TO_TARGET, (kind, status)
        assert outcome in known_codes, (kind, outcome)
        assert message and message[0].isalpha()
    assert dm_engine.dm_journal_row(1, 1, 5, None, "sent", 2)[3] == "ok"
    # Таймаут — исход неизвестен, а не успех и не ошибка: экран просит сверить.
    status = dm_engine.dm_journal_row(1, 1, 5, None, "unconfirmed", 2)[3]
    assert op_status._LOG_TO_TARGET[status] == "needs_check"


def test_the_send_loop_writes_the_operation_journal_on_every_outcome():
    """Экран операции читает operation_log — каждый исход обязан туда попасть."""
    import inspect

    src = inspect.getsource(dm_engine.run_campaign)
    for kind in ('"sent"', '"flood"', "status, result", '"skip"', '"unconfirmed"'):
        assert f"await _journal(target, acc[\"id\"], {kind}" in src, kind
    assert "INSERT INTO operation_log" in src and "acc_id" in src


def test_old_records_skip_only_the_first_recipients_without_id():
    targets = [{"user_id": 0, "username": "a"}, {"user_id": 9, "username": None},
               {"user_id": 0, "username": "b"}, {"user_id": 0, "username": "c"},
               {"user_id": 0, "username": "d"}]
    kept, skipped = dm_engine.apply_legacy_username_skip(targets, 2)
    assert skipped == 2
    assert [t.get("username") or t["user_id"] for t in kept] == [9, "c", "d"], (
        "пропущены не первые получатели без id — порядок списка нарушен, и "
        "кому-то из уже получивших напишем второй раз")
    kept, skipped = dm_engine.apply_legacy_username_skip(targets, 0, skip_all=True)
    assert skipped == 4 and [t["user_id"] for t in kept] == [9]
    assert dm_engine.apply_legacy_username_skip(targets, 0) == (targets, 0)


class _LegacyPool:
    def __init__(self, legacy_rows, attempts):
        self.legacy_rows, self.attempts = legacy_rows, attempts
        self.saved = None

    async def fetchval(self, sql, *args):
        if "EXISTS" in sql:
            return self.legacy_rows > 0
        if "operation_audit" in sql:
            return self.attempts
        return self.legacy_rows

    async def execute(self, sql, *args):
        self.saved = args


def test_old_records_are_counted_from_above_and_saved_once():
    camp = {"id": 6, "owner_id": 1, "sent_count": 4, "fail_count": 0, "params": {}}
    pool = _LegacyPool(legacy_rows=1, attempts=7)
    assert _run(dm_engine.legacy_username_done(pool, camp)) == 7
    assert pool.saved == (6, dm_engine.LEGACY_USERNAME_KEY, 7), (
        "оценка не сохранена: следующий прогон пересчитал бы её уже со своими "
        "попытками")
    # Счётчики кампании и пропуски из журнала — нижняя граница, если попыток
    # в аудите меньше.
    assert _run(dm_engine.legacy_username_done(_LegacyPool(3, 2), camp)) == 7
    # Сохранённая оценка не пересчитывается.
    camp2 = dict(camp, params={dm_engine.LEGACY_USERNAME_KEY: 11})
    pool2 = _LegacyPool(1, 99)
    assert _run(dm_engine.legacy_username_done(pool2, camp2)) == 11 and pool2.saved is None
    # Новые кампании старой записи не имеют — пропуска нет.
    assert _run(dm_engine.legacy_username_done(_LegacyPool(0, 5), camp)) is None


def test_the_operation_card_shows_what_the_campaign_sends():
    """«Параметров для показа нет» у операции рассылки — уже неправда."""
    from services import op_params_view

    view = op_params_view.describe_dm_campaign({
        "name": "Сашка санек", "text_template": "Привет, {name}!",
        "target_type": "import_list", "total_targets": 190,
        "params": '{"import_list": [{"user_id": 0, "username": "anna"}, '
                  '{"user_id": 42}], "per_account_daily": 25, "pace": "slow", '
                  '"account_ids": [31], "session_str": "SECRET"}',
    }, {31: "Xfbcpax"}, 30)
    rows = {r["label"]: r["value"] for r in view}
    assert rows["Текст"] == "Привет, {name}!"
    assert rows["Аудитория"] == "свой список"
    assert rows["Список"] == "2: @anna, 42"
    assert rows["Получателей"] == "190"
    assert rows["Лимит ЛС в день на аккаунт"] == "25"
    assert rows["Темп"] == "медленно"
    assert rows["Отправители"] == "1: Xfbcpax"
    assert "SECRET" not in repr(view)
    fleet = {r["label"]: r["value"] for r in op_params_view.describe_dm_campaign(
        {"name": "x", "text_template": "t", "target_type": "contacts", "params": {}},
        {}, 30)}
    assert fleet["Отправители"] == "весь живой флот"
    assert "30" in fleet["Лимит ЛС в день на аккаунт"]
    assert op_params_view.describe_dm_campaign(None) == []


def test_the_operation_card_reads_the_campaign_for_a_dm_operation():
    import inspect

    from services import mini_app_operations

    src = inspect.getsource(mini_app_operations)
    assert "describe_dm_campaign(" in src
    assert "FROM dm_campaigns WHERE id=$1 AND owner_id=$2" in src, (
        "кампания для карточки операции читается без скоупа владельца")


def test_the_report_does_not_call_an_old_record_user_zero():
    from services import mini_app_dm

    rows = [{"tg_user_id": 0, "username": None, "name": None},
            {"tg_user_id": 0, "username": "anna", "name": None},
            {"tg_user_id": 5, "username": None, "name": None}]
    mini_app_dm._label_unknown_recipients(rows)
    assert rows[0]["name"] == mini_app_dm.UNKNOWN_RECIPIENT
    assert rows[1]["name"] is None and rows[2]["name"] is None


def test_the_dm_operation_card_returns_campaign_params_and_senders(monkeypatch):
    """Через настоящий маршрут: карточка операции №… рассылки не пуста."""
    from tests.test_the_operation_card_says_what_was_launched import _Pool, _get

    class DmPool(_Pool):
        async def fetchrow(self, sql, *args):
            if "FROM dm_campaigns WHERE id=$1 AND owner_id=$2" in sql:
                assert args == (6, 777), "кампания читается без скоупа владельца"
                return {"id": 6, "name": "Сашка санек", "text_template": "Привет",
                        "target_type": "import_list", "total_targets": 190,
                        "params": '{"import_list": [{"user_id": 0, "username": "anna"}],'
                                  ' "account_ids": [31]}'}
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="dm_campaign", _params={"campaign_id": 6}, _result={})
            return row

        async def fetch(self, sql, *args):
            if "FROM tg_accounts" in sql:
                return [{"id": 31, "first_name": "Xfbcpax", "username": None,
                         "phone": None, "acc_status": "active"}]
            return await super().fetch(sql, *args)

    status, body = _get(monkeypatch, "/api/miniapp/operation/5", DmPool())
    assert status == 200, body
    params = {row["label"]: row["value"] for row in body["params_view"]}
    assert params["Текст"] == "Привет" and params["Список"] == "1: @anna", params
    assert params["Отправители"] == "1: Xfbcpax"
    chosen = [e for e in body["executors"] if e["chosen"]]
    assert [e["name"] for e in chosen] == ["Xfbcpax"], (
        "отправители кампании не дошли до вкладки «Исполнители»")
