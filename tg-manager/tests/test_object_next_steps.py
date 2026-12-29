"""«Что дальше» на карточках аккаунта и канала (services/object_next).

Шаги выбираются по состоянию самого объекта и только открывают штатные окна
модулей. Здесь — что шаг появляется ровно тогда, когда его причина правдива,
что неизвестное не превращается в ноль, и что каждое окно, в которое шаг ведёт,
существует в мини-аппе.
"""
import ast
import os
import re

from services import object_next as on
from services.mini_app_object_next import parse_ref

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "mini_app")


def _ids(steps):
    return [s["id"] for s in steps]


def _fresh_channel(**kw):
    f = {"type": "channel", "members": 12, "role": "owner", "blocked": False,
         "posts_published": 0, "autopost": 0, "va_enabled": False}
    f.update(kw)
    return f


def test_empty_channel_gets_first_post_invite_and_autopost():
    steps = on.channel_steps(-1001, _fresh_channel())
    assert _ids(steps) == ["ch_first_post", "ch_invite", "ch_autopost"]
    assert "12 участников" in steps[1]["reason"]
    assert steps[1]["fn"] == "openMassInviteForChannel" and steps[1]["args"] == [-1001]
    assert steps[2]["args"] == [[-1001]]  # автопостинг принимает список каналов


def test_working_channel_is_offered_only_what_it_lacks():
    steps = on.channel_steps(-1001, _fresh_channel(members=5000, posts_published=40, autopost=1))
    assert _ids(steps) == ["ch_va"]


def test_unknown_counters_do_not_become_zero():
    steps = on.channel_steps(-1001, _fresh_channel(
        members=5000, posts_published=None, autopost=None, va_enabled=None))
    assert steps == []


def test_member_role_and_blocked_channel_get_nothing():
    assert on.channel_steps(-1001, _fresh_channel(role="member")) == []
    assert on.channel_steps(-1001, _fresh_channel(role="unknown")) == []
    assert on.channel_steps(-1001, _fresh_channel(blocked=True)) == []


def test_group_is_offered_audience_collection_not_channel_posting():
    steps = on.channel_steps(-1002, _fresh_channel(type="supergroup", members=300))
    assert _ids(steps) == ["ch_parse"]
    assert "300 участников" in steps[0]["reason"]
    small = on.channel_steps(-1002, _fresh_channel(type="supergroup", members=8))
    assert _ids(small) == ["ch_invite"]
    assert "в группе 8 участников" in small[0]["reason"]


def test_account_without_own_ip_and_channels():
    steps = on.account_steps(7, {"is_active": True, "acc_status": "active",
                                 "transport": "shared", "channel_ids": [],
                                 "can_create_channel": True})
    assert _ids(steps) == ["acc_proxy", "acc_new_channel"]
    assert steps[0]["args"] == [7, None]


def test_account_on_ipv6_or_live_proxy_is_not_told_to_get_a_proxy():
    for transport in ("ipv6", "proxy", None):
        steps = on.account_steps(7, {"is_active": True, "acc_status": "active",
                                     "transport": transport, "channel_ids": None})
        assert steps == []


def test_dead_proxy_is_offered_a_replacement():
    steps = on.account_steps(7, {"is_active": True, "acc_status": "active",
                                 "transport": "proxy_dead", "proxy_id": 31, "channel_ids": None})
    assert steps[0]["label"] == "🌐 Сменить прокси" and steps[0]["args"] == [7, 31]


def test_account_channels_without_autopost_get_autopost_for_all_of_them():
    steps = on.account_steps(7, {"is_active": True, "acc_status": "active", "transport": "proxy",
                                 "channel_ids": [-1001, -1002], "autopost_channels": 0})
    assert _ids(steps) == ["acc_autopost"]
    assert steps[0]["args"] == [[-1001, -1002]]
    assert "2 канала" in steps[0]["reason"]
    busy = on.account_steps(7, {"is_active": True, "acc_status": "active", "transport": "proxy",
                                "channel_ids": [-1001], "autopost_channels": 1})
    assert busy == []


def test_dead_or_disabled_account_gets_no_growth_steps():
    base = {"transport": "shared", "channel_ids": [], "can_create_channel": True}
    assert on.account_steps(7, {**base, "is_active": True, "acc_status": "spamblock"}) == []
    assert on.account_steps(7, {**base, "is_active": True, "acc_status": "banned"}) == []
    assert on.account_steps(7, {**base, "is_active": False, "acc_status": "active"}) == []


def test_never_more_than_three_steps():
    steps = on.account_steps(7, {"is_active": True, "acc_status": "active", "transport": "shared",
                                 "channel_ids": [1], "autopost_channels": 0})
    assert len(steps) <= on.MAX_STEPS
    assert len(on.channel_steps(-1, _fresh_channel())) <= on.MAX_STEPS


def _bot(**kw):
    f = {"is_active": True, "name": "@shop_bot", "subscribers": 0, "funnels": 0,
         "sales_persona": False, "broadcasts_30d": 0}
    f.update(kw)
    return f


def test_new_bot_gets_links_funnel_and_manager():
    steps = on.bot_steps(55, _bot())
    assert _ids(steps) == ["bot_links", "bot_funnel", "bot_manager"]
    assert steps[1]["args"] == [55, "@shop_bot"]


def test_bot_with_subscribers_and_silence_gets_a_broadcast_to_them():
    steps = on.bot_steps(55, _bot(subscribers=340, funnels=2, sales_persona=True))
    assert _ids(steps) == ["bot_broadcast"]
    assert steps[0]["args"] == [55, "@shop_bot", 340]
    assert on.bot_steps(55, _bot(subscribers=340, funnels=2, sales_persona=True, broadcasts_30d=3)) == []


def test_paused_or_unread_bot_gets_no_guesses():
    assert on.bot_steps(55, _bot(is_active=False)) == []
    unread = _bot(subscribers=None, funnels=None, sales_persona=None, broadcasts_30d=None)
    assert on.bot_steps(55, unread) == []


def test_parse_ref_takes_only_exact_ids():
    assert parse_ref("account", "7") == 7
    assert parse_ref("channel", "-1001234567890") == -1001234567890
    assert parse_ref("bot", "7") == 7
    for kind, raw in [("account", "0"), ("account", "-7"), ("account", "007"), ("account", "2147483648"),
                      ("channel", "1e3"), ("channel", "١٢"), ("channel", ""), ("bot", "-7"), ("contact", "7")]:
        assert parse_ref(kind, raw) is None, (kind, raw)


def _step_functions() -> set[str]:
    tree = ast.parse(open(os.path.join(ROOT, "services", "object_next.py"), encoding="utf-8").read())
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_step":
            fn = node.args[3]
            assert isinstance(fn, ast.Constant), "имя окна шага должно быть строкой в коде"
            out.add(fn.value)
    return out


def test_every_step_opens_a_real_miniapp_window():
    names = _step_functions()
    assert names, "шаги не найдены"
    code = ""
    for folder in (APP, os.path.join(APP, "screens")):
        for name in os.listdir(folder):
            if name.endswith((".js", ".html")):
                code += open(os.path.join(folder, name), encoding="utf-8").read()
    for fn in names:
        assert re.search(r"(?:^|\n)\s*(?:async\s+)?function\s+" + fn + r"\s*\(", code), (
            f"шаг ведёт в {fn}(), а такой функции в мини-аппе нет")


def test_every_card_mounts_the_block():
    accounts = open(os.path.join(APP, "screens", "app_accounts.js"), encoding="utf-8").read()
    channels = open(os.path.join(APP, "screens", "app_channels.js"), encoding="utf-8").read()
    opener = open(os.path.join(APP, "screens", "accounts_list.js"), encoding="utf-8").read()
    bots = open(os.path.join(APP, "screens", "bot_detail.js"), encoding="utf-8").read()
    assert 'id="acdNext"' in accounts and 'id="chdNext"' in channels and 'id="bdNext"' in bots
    assert "m.default('account'" in opener and "m.default('channel'" in channels
    assert "m.default('bot'" in bots
    module = open(os.path.join(APP, "object_next.js"), encoding="utf-8").read()
    assert "/api/miniapp/object/" in module
    assert "innerHTML" not in module  # подписи — данные сервера, только textContent
