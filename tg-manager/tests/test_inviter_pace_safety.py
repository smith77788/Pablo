"""Регресс: бот-инвайтер прокидывает ban-safety параметры (pace + лимит).

Инвайт — самая баноопасная операция. mini-app давал pace/max_invites/
per_account_limit, а бот ставил mass_invite ТОЛЬКО с batch_size → бот-инвайты шли
неограниченно на нормальном темпе. Теперь бот спрашивает темп и ставит потолок
на аккаунт. Проверяем всю цепочку: кнопки → хендлер → params → исполнитель.
"""
from __future__ import annotations

import os
from tests.worker_source import worker_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_pace_buttons_offered():
    h = _read("bot/handlers/mass_inviter.py")
    # темп выбирается кнопками setpace (после — шаг объёма), затем confirm
    assert 'InviterCb(action="setpace", item="slow")' in h
    assert 'InviterCb(action="setpace", item="normal")' in h
    assert 'InviterCb(action="setpace", item="fast")' in h


def test_confirm_reads_pace_from_state():
    h = _read("bot/handlers/mass_inviter.py")
    assert "callback_data: InviterCb" in h
    # темп сохраняется в FSM на шаге setpace и читается на confirm
    assert "await state.update_data(inv_pace=pace)" in h
    assert 'pace = data.get("inv_pace"' in h


def test_params_include_pace_and_per_account_limit():
    h = _read("bot/handlers/mass_inviter.py")
    assert '"pace": pace' in h
    # лимит на аккаунт теперь из выбора объёма (не хардкод), а потолок
    # безопасности 50 держит исполнитель (см. test ниже).
    assert '"per_account_limit": _per_acc_limit' in h
    assert '"one_pass": _one_pass' in h


def test_safety_ceiling_enforced_in_executor():
    ow = worker_source()
    # даже при ручном/прогрессивном объёме потолок 50 держится в _acc_budget
    assert "_INVITE_LIMIT_CEILING" in ow


def test_executor_honors_pace_and_per_account_limit():
    ow = worker_source()
    seg = ow[ow.index("async def _exec_mass_invite"):ow.index("async def _exec_bulk_set_profile")]
    # темп реально влияет на паузу между батчами
    assert 'params.get("pace")' in seg
    assert '_batch_delay' in seg and '_pace_mult' in seg
    # лимит на аккаунт реально обрезает работу аккаунта
    assert 'params.get("per_account_limit")' in seg
    assert '_per_acc_limit' in seg


def test_pace_multiplier_values_sane():
    ow = worker_source()
    # slow медленнее normal, fast быстрее — иначе выбор темпа бессмыслен
    seg = ow[ow.index("async def _exec_mass_invite"):ow.index("async def _exec_bulk_set_profile")]
    assert '"slow": 2.5' in seg and '"normal": 1.0' in seg and '"fast": 0.5' in seg
