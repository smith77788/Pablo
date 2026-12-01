"""«Рассылка по всем аккаунтам»: одна честная цифра и русский экран.

БЫЛО. Фраза владельца «рассылка по всем аккаунтам» не узнавалась ни одним
построителем и падала в «custom». Карточка плана писала «Аккаунтов: 33
(будет использовано: 33)» — число «использовано» подставлялось из
«доступно», потому что план его не знал. А исполнение считало своё:
min(33, целей // 15) при одной цели = ОДИН аккаунт, и рядом печатало
«Assign primary accounts: 1» и «Autonomous Ops: 1 primary + 0 backup».
Технические этапы по-английски ЗАМЕНЯЛИ этапы плана, внизу висело
«Выберите тип намерения» (выбрать его на карточке негде), а кнопка
«🚀 Запустить» для рассылки только открывала раздел.

СТАЛО. Есть построитель «broadcast»: «все аккаунты» = все готовые
аккаунты (тем же условием, что фильтр «🌐 Все активные аккаунты» мастера
публикации), исполнение берёт РОВНО их, а экран показывает одно число —
«в работу N из M» — по-русски.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from services import autonomous_engine, intent_planner


class _Pool:
    """Заглушка пула: 35 аккаунтов, из них 33 готовы, 12 каналов."""

    def __init__(self, total: int = 35, ready: int = 33, channels: int = 12):
        self.rows = [{"id": i + 1, "ready": i < ready} for i in range(total)]
        self.channels = channels

    async def fetch(self, query: str, *args: Any):
        if "FROM tg_accounts" in query and "AS ready" in query:
            return list(self.rows)
        return []

    async def fetchval(self, query: str, *args: Any):
        if "managed_channels" in query:
            return self.channels
        return 0

    async def fetchrow(self, query: str, *args: Any):
        if "FROM tg_accounts" in query:
            return {"cnt": len(self.rows), "avg_trust": 0.7}
        return {"cnt": 0}


@pytest.fixture(autouse=True)
def _quiet_infra(monkeypatch):
    async def _state(pool, owner_id):
        return {"pressure": {"score": 0}}

    async def _recommend(pool, owner_id, op_type, count):
        # Рекомендатель знает только ПЕРВЫЙ аккаунт — ровно так исполнение
        # раньше и получало одного.
        return [{"id": 1}][:count]

    monkeypatch.setattr(autonomous_engine, "_safe_infra_state", _state)
    monkeypatch.setattr(autonomous_engine, "_safe_recommend_accounts", _recommend)


def _contract(text: str, pool: _Pool | None = None):
    return asyncio.run(
        autonomous_engine.build_autonomous_contract(pool or _Pool(), 1, text)
    )


def _screen(contract) -> str:
    plan = contract.enriched_plan()
    return (
        intent_planner.format_plan_card(plan, contract.forecast, contract.strategy)
        + "\n"
        + autonomous_engine.format_autonomous_block(
            plan, strategy=contract.strategy, forecast=contract.forecast
        )
    )


@pytest.mark.parametrize(
    "text",
    [
        "рассылка по всем аккаунтам",
        "Сделай рассылку со всех аккаунтов",
        "разошли пост всеми моими аккаунтами",
    ],
)
def test_all_accounts_means_all_ready_accounts(text):
    assert intent_planner.classify_intent(text) == "broadcast"
    assert intent_planner.wants_all_accounts(text)
    c = _contract(text)
    assert len(c.resource_plan["primary_account_ids"]) == 33, (
        "просили все аккаунты, а исполнение назначило "
        f"{len(c.resource_plan['primary_account_ids'])}"
    )
    assert c.enriched_plan()["n_accounts_selected"] == 33


def test_the_screen_shows_one_number_of_accounts():
    screen = _screen(_contract("рассылка по всем аккаунтам"))
    assert "в работу: 33 из 35" in screen
    assert "33 в работе" in screen
    # Никакой второй цифры «в работе»: ни 1, ни 35.
    assert not re.search(r"\b1 в работе\b", screen)
    assert "будет использовано" not in screen


def test_without_all_only_a_canary_is_taken_and_the_screen_says_so():
    c = _contract("сделай рассылку в мои каналы")
    n = intent_planner.BROADCAST_CANARY_ACCOUNTS
    assert len(c.resource_plan["primary_account_ids"]) == n
    assert f"в работу: {n} из 35" in _screen(c)


def test_screen_has_no_english_or_raw_keys():
    for text in ("рассылка по всем аккаунтам", "аудит аккаунтов", "что-то непонятное"):
        screen = _screen(_contract(text))
        for bad in (
            "Autonomous Ops", "Assign", "primary", "backup", "Validate",
            "Build queue", "risk gate", "Monitor", "Strategy:", "Queue:",
            "retry_failed_items_only", "parallel", "Recovery",
        ):
            assert bad not in screen, f"на экране английское «{bad}»: {screen}"
        latin = re.findall(r"(?<![<\w/])[A-Za-z]{4,}(?![\w>])", re.sub(r"<[^>]+>", "", screen))
        assert not latin, f"на экране латиница {latin}"


def test_broadcast_does_not_promise_a_launch_it_cannot_do():
    """Тексту рассылки неоткуда взяться из одной фразы: кнопка — открыть
    мастер публикации, а не «🚀 Запустить», которое туда же и вело."""
    plan = _contract("рассылка по всем аккаунтам").enriched_plan()
    assert plan["executable"] is False
    assert plan["navigate_to"] == "mass_publish"


def test_unknown_goal_does_not_ask_to_pick_an_intent_type():
    plan = _contract("что-то непонятное").enriched_plan()
    text = " ".join(plan["steps"] + plan["risks"])
    assert "тип намерения" not in text
    assert plan["executable"] is False, (
        "непонятная цель получала «🚀 Запустить», который вёл в рассылку"
    )


def test_bot_opens_the_publish_wizard():
    from bot.callbacks import MassOpCb
    from bot.handlers import intent_engine

    cb = intent_engine._nav_callback("mass_publish")
    assert isinstance(cb, MassOpCb) and cb.action == "mass_publish"
    assert "mass_publish" in intent_engine._NAVIGATE_LABELS
