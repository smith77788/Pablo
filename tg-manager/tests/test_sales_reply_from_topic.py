"""Сообщение владельца в теме уведомлений уходит клиенту от имени менеджера продаж."""
import asyncio

from services import sales_desk as sd


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


class Pool:
    def __init__(self, key=None, rows=(), conn=None):
        self.key, self.rows, self.conn, self.sent = key, list(rows), conn, []

    async def fetchval(self, q, *a):
        return self.key

    async def fetch(self, q, *a):
        return self.rows

    async def fetchrow(self, q, *a):
        if "account_business_bot" in q:
            return {"connection_id": self.conn} if self.conn else None
        return None

    async def execute(self, q, *a):
        return "OK"


class Bot:
    def __init__(self):
        self.calls = []

    async def send_message(self, **kw):
        self.calls.append(kw)


def test_только_темы_торговли_и_магазинов():
    assert run(sd.topic_targets(Pool(key=None), 1, 1, 5)) is None
    assert run(sd.topic_targets(Pool(key="c:ops"), 1, 1, 5)) is None
    rows = [{"bot_id": -12, "customer_chat_id": 77, "username": "eva", "first_name": None}]
    assert run(sd.topic_targets(Pool(key="c:sales", rows=rows), 1, 1, 5)) == rows
    assert run(sd.topic_targets(Pool(key="p:acc:shop", rows=[]), 1, 1, 5)) == []


def test_ответ_клиенту_аккаунта_через_бизнес_бота(monkeypatch):
    seen = []

    async def staff(pool, b, u, text, who=None):
        seen.append((b, u, text))

    monkeypatch.setattr(sd, "on_staff_reply", staff)
    bot = Bot()
    assert run(sd.deliver_staff_text(Pool(conn="BC1"), None, bot, 1, -12, 77, "Адрес неверный")) is None
    assert bot.calls == [{"chat_id": 77, "text": "Адрес неверный", "parse_mode": None,
                          "business_connection_id": "BC1"}]
    assert seen == [(-12, 77, "Адрес неверный")]


def test_без_бизнес_бота_не_пишем_с_аккаунта():
    bot = Bot()
    assert run(sd.deliver_staff_text(Pool(conn=None), None, bot, 1, -12, 77, "x")) == sd.NO_ROUTE_TEXT
    assert bot.calls == []


def test_подпись_клиента():
    assert sd.target_label({"bot_id": -3, "customer_chat_id": 5, "username": "eva"}) == "@eva · аккаунт"
    assert sd.target_label({"bot_id": 9, "customer_chat_id": 5}) == "ID 5"


def test_тема_сделки_знает_клиента():
    assert sd.parse_deal_key("p:deal:-12:77") == (-12, 77)
    assert sd.parse_deal_key("p:acc:shop") is None and sd.parse_deal_key("c:sales") is None
    assert sd.deal_project(-12, 77, "@eva · аккаунт") == {"key": "deal:-12:77", "title": "@eva · аккаунт"}
    got = run(sd.topic_targets(Pool(key="p:deal:-12:77"), 1, 1, 5))
    assert [(t["bot_id"], t["customer_chat_id"]) for t in got] == [(-12, 77)]


def test_название_темы_сделки():
    from services import notify_topics as nt
    name, _ = nt.topic_name("p:deal:-12:77", {"title": "@eva · аккаунт"})
    assert name == "💬 @eva · аккаунт"


def test_вернуть_менеджеру_на_аккаунте_проверяет_владельца_аккаунта():
    seen = []

    class P:
        async def fetchrow(self, q, *a):
            seen.append((q, a))
            return {"id": 1}

    assert run(sd.return_to_bot(P(), 7, -42, 555)) is True
    q, a = seen[0]
    assert "tg_accounts" in q and "managed_bots" not in q
    assert a == (7, 42, -42, 555)


def test_карточка_аккаунта_всегда_даёт_вернуть_менеджеру():
    import pathlib
    src = pathlib.Path(__file__).resolve().parent.parent.joinpath(
        "services", "account_sales.py").read_text(encoding="utf-8")
    assert 'text="↩️ Вернуть менеджеру"' in src and 'action="ret", b=account_key' in src


def test_пульт_мини_аппа_видит_и_аккаунты():
    from services import mini_app_sales_desk as D
    assert "a.owner_id = $1" in D._ACC_SQL and "d.bot_id < 0" in D._ACC_SQL
    v = D.row_view({"bot_id": -42, "customer_chat_id": 5, "bot_username": "shop_acc",
                    "history": [{"role": "user", "content": "есть доставка?"}]}, 7)
    assert v["bot_id"] == -42 and v["bot"].endswith("· аккаунт") and v["last"] == "есть доставка?"


def test_забрать_диалог_аккаунта_проверяет_владельца():
    seen = []

    class P:
        async def fetchrow(self, q, *a):
            seen.append((q, a))
            return {"id": 1}

    assert run(sd.take_dialog(P(), 7, -42, 555)) is True
    q, a = seen[0]
    assert "tg_accounts" in q and "managed_bots" not in q and a == (7, 42, -42, 555)


def test_ответ_из_мини_аппа_через_бизнес_бота_без_aiogram(monkeypatch):
    from services import bot_api
    calls = []

    async def fake_call(http, token, method, **kw):
        calls.append((method, kw))
        return {"ok": True}

    monkeypatch.setattr(bot_api, "_call", fake_call)
    why = run(sd.deliver_staff_text(Pool(conn="bc1"), None, None, 7, -42, 555, "Привет"))
    assert why is None and calls[0][0] == "sendMessage"
    assert calls[0][1]["business_connection_id"] == "bc1" and calls[0][1]["chat_id"] == 555
