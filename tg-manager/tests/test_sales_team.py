"""Команда продаж: кому идёт заявка, кто кого приглашает, проводка в боте.

Жизненный цикл на базе — tests/test_sales_team_postgres.py.
"""
from __future__ import annotations

import os

from services import sales_team as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 100


def _m(uid, role, on=True):
    return {"user_id": uid, "role": role, "on_shift": on}


def test_без_команды_заявка_владельцу():
    assert st.pick_recipients(OWNER, [], "handoff") == [OWNER]
    assert st.pick_recipients(OWNER, [_m(1, "manager", on=False)], "order") == [OWNER]


def test_заявка_тем_кто_на_смене_с_нужной_ролью():
    team = [_m(1, "admin"), _m(2, "manager"), _m(3, "operator"), _m(4, "manager", on=False)]
    assert st.pick_recipients(OWNER, team, "handoff") == [1, 2, 3]
    assert st.pick_recipients(OWNER, team, "order") == [1, 2], "заказы не для операторов"
    only_ops = [_m(3, "operator")]
    assert st.pick_recipients(OWNER, only_ops, "order") == [OWNER], \
        "некому принять заказ — владельцу"


def test_сообщение_взятого_диалога_только_взявшему():
    team = [_m(2, "manager"), _m(3, "operator")]
    assert st.pick_recipients(OWNER, team, "message", assigned_user_id=3) == [3]
    assert st.pick_recipients(OWNER, team, "message", assigned_user_id=OWNER) == [OWNER]
    # взявшего убрали из команды — снова всем на смене
    assert st.pick_recipients(OWNER, team, "message", assigned_user_id=99) == [2, 3]


def test_напоминание_эскалирует_к_админам_и_владельцу():
    team = [_m(1, "admin", on=False), _m(3, "operator")]
    got = st.pick_recipients(OWNER, team, "remind", assigned_user_id=3)
    assert got[0] == 3 and set(got) == {3, 1, OWNER} and len(got) == 3


def test_кто_кого_приглашает():
    assert st.can_invite("owner", "admin")
    assert st.can_invite("admin", "manager") and st.can_invite("admin", "operator")
    assert not st.can_invite("admin", "admin")
    assert not st.can_invite("manager", "operator")
    assert not st.can_invite(None, "operator")
    assert not st.can_invite("owner", "boss")


def test_ссылка_приглашения():
    assert st.invite_link("MEXAHI3MBOT", "abc") == "https://t.me/MEXAHI3MBOT?start=team_abc"


def test_проводка_в_боте():
    main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    i = main.index("dp.include_router(sales_team_handler.router)")
    assert i < main.index("dp.include_router(start.router)"), \
        "приглашение ловится раньше общего /start"
    h = open(os.path.join(ROOT, "bot", "handlers", "sales_team.py"), encoding="utf-8").read()
    # Меню команд ограничено 13 пунктами: /team работает, но в меню не стоит.
    assert 'Command("team")' in h
    for action in ("menu", "inv", "rm", "shift"):
        assert f'TeamCb.filter(F.action == "{action}")' in h
    deal = open(os.path.join(ROOT, "bot", "handlers", "deal_from_message.py"),
                encoding="utf-8").read()
    assert "sales_team.bot_owner_for(" in deal, "«В сделку» работает и у команды"
