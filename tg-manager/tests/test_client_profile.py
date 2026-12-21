"""Профиль, который клиент носит с собой (services/client_profile).

Сверяется: разбор «Имя: …» берёт только известные поля, бизнес без
доступа не видит ничего, закрытие и удаление срабатывают сразу, по
умолчанию бот на /profile молчит, а кнопку жмёт только сам клиент.
"""
import asyncio
import os

from services import client_profile as cp


def test_parse_takes_only_known_fields():
    got = cp.parse("Имя: Анна\nТелефон = +380 00 000\nПаспорт: 1234\nразмер: M; Город:Киев")
    assert got == {"name": "Анна", "phone": "+380 00 000", "size": "M", "city": "Киев"}
    assert cp.parse("просто привет") == {}
    assert len(cp.parse("Пожелания: " + "я" * 500)["note"]) == cp.VALUE_MAX


def test_clean_drops_unknown_keys():
    assert cp.clean('{"name": "А", "card": "4242"}') == {"name": "А"}


def test_command_forms():
    assert cp.is_command("/profile") and cp.is_command("Мой профиль") and cp.is_command("/profile@shop_bot")
    assert not cp.is_command("/profiles") and not cp.is_command("профиль товара")


def test_card_escapes_and_switches_button():
    t = cp.card_text({"name": "<b>Анна</b>"}, shared=False)
    assert "&lt;b&gt;" in t and "не видит" in t
    grant = cp.card_markup(False)["inline_keyboard"][1][0]["callback_data"]
    revoke = cp.card_markup(True)["inline_keyboard"][1][0]["callback_data"]
    assert (grant, revoke) == ("cp:grant", "cp:revoke")


def test_prompt_line_only_with_data():
    assert cp.prompt_line({}) is None
    assert "Размер: M" in cp.prompt_line({"size": "M"})


def test_off_by_default_touches_nothing(monkeypatch):
    monkeypatch.delenv("CLIENT_PROFILE_ENABLED", raising=False)
    assert cp.enabled() is False
    assert asyncio.run(cp.on_message(None, None, "t", 1, 2, 3, "/profile")) is False
    assert asyncio.run(cp.on_button(None, None, "t", 1, 2, 3, "cp:grant")) is None


class _Pool:
    def __init__(self, editing=False, data=None, shared=False):
        self.editing, self.data, self.shared, self.executed = editing, data, shared, []

    async def fetchval(self, q, *a):
        if "editing_until > NOW()" in q:
            return 1 if self.editing else None
        if "client_profile_grants" in q:
            return 1 if self.shared else None
        return None

    async def fetchrow(self, q, *a):
        return {"data": self.data or {}} if "FROM client_profiles" in q else None

    async def execute(self, q, *a):
        self.executed.append((q, a))


def _sent(monkeypatch):
    from services import bot_api
    sent = []

    async def send(http, token, chat_id, text, reply_markup=None):
        sent.append((chat_id, text, reply_markup))
        return True, None

    async def allows(pool, bot_id):
        return True

    monkeypatch.setattr(bot_api, "send_message", send)
    monkeypatch.setattr(cp, "bot_allows", allows)
    monkeypatch.setenv("CLIENT_PROFILE_ENABLED", "1")
    return sent


def test_command_shows_card(monkeypatch):
    sent = _sent(monkeypatch)
    assert asyncio.run(cp.on_message(_Pool(data={"name": "Анна"}), None, "t", 1, 2, 100, "/profile"))
    (chat, text, kb), = sent
    assert chat == 100 and "Анна" in text and kb


def test_edit_saves_fields_and_plain_text_leaves_edit_mode(monkeypatch):
    sent = _sent(monkeypatch)
    pool = _Pool(editing=True)
    assert asyncio.run(cp.on_message(pool, None, "t", 1, 2, 100, "Размер: L"))
    q, a = pool.executed[0]
    assert "data || $2::jsonb" in q and '"size": "L"' in a[1]
    pool2 = _Pool(editing=True)
    assert asyncio.run(cp.on_message(pool2, None, "t", 1, 2, 100, "а есть синие?")) is False
    assert "editing_until = NULL" in pool2.executed[0][0]
    assert sent


def test_revoke_and_delete_act_at_once(monkeypatch):
    _sent(monkeypatch)
    pool = _Pool()
    asyncio.run(cp.on_button(pool, None, "t", 1, 2, 100, "cp:revoke"))
    assert "revoked_at = NOW()" in pool.executed[0][0] and pool.executed[0][1] == (100, 2)
    pool = _Pool()
    asyncio.run(cp.on_button(pool, None, "t", 1, 2, 100, "cp:delete"))
    qs = [q for q, _ in pool.executed]
    assert any("DELETE FROM client_profile_grants" in q for q in qs)
    assert any("DELETE FROM client_profiles" in q for q in qs)


def test_business_without_grant_sees_nothing():
    class Pool:
        async def fetchrow(self, q, *a):
            assert "revoked_at IS NULL" in q and "g.owner_id = $2" in q
            return None

    assert asyncio.run(cp.shared_with(Pool(), 2, 100)) == {}


def test_only_the_presser_acts_for_themselves():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "auto_responder.py"), encoding="utf-8").read()
    i = src.index("_cprof.on_button(")
    block = src[src.rindex('startswith("cp:")', 0, i):i]
    assert 'cbq.get("from")' in block and "int(_cbchat) == int(_cp_uid)" in block


def test_owner_switch_is_required(monkeypatch):
    from services import bot_sales_persona
    monkeypatch.setenv("CLIENT_PROFILE_ENABLED", "1")

    async def persona(pool, bot_id):
        return {"id": 1, "client_profile_enabled": False}

    monkeypatch.setattr(bot_sales_persona, "get_persona_for_bot", persona)
    assert asyncio.run(cp.on_message(_Pool(), None, "t", 1, 2, 100, "/profile")) is False


def test_offer_after_deal_once_with_button(monkeypatch):
    sent = _sent(monkeypatch)

    class Pool:
        def __init__(self, claimed):
            self.claimed = claimed

        async def fetchval(self, q, *a):
            assert "offered_at IS NULL" in q and "data = '{}'::jsonb" in q
            return self.claimed

    assert asyncio.run(cp.offer_after_deal(Pool(1), None, "t", 1, 100)) is True
    (_, text, kb), = sent
    assert kb["inline_keyboard"][0][0]["callback_data"] == "cp:edit" and "один раз" in text
    assert asyncio.run(cp.offer_after_deal(Pool(None), None, "t", 1, 100)) is False
    assert len(sent) == 1
