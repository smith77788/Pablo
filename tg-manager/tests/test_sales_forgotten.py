"""«Забытые деньги» (services/sales_forgotten): кто спросил цену и не получил ответа.

Сверяется обещание владельцу: найден только тот, кто правда ждёт, ответ собран из его
прайса, ничего не уходит без нажатия и одному человеку не уходит дважды.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import sales_forgotten as sf

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
OWN, OTHER = 990_746_001, 990_746_002
NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def _chat(*msgs, peer=1):
    return {"peer": peer, "name": "Анна", "messages": [
        {"direction": d, "at": NOW - timedelta(hours=h), "text": t} for d, h, t in msgs]}


# ── Кого считать забытым ─────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Сколько стоит торт?", "почём медовик", "какая цена?", "Хочу купить", "есть в наличии?", "Можно заказать на завтра?",
    "Есть свободные места на субботу?", "How much is it?"])
def test_вопрос_о_покупке(text):
    assert sf.is_ask(text)


@pytest.mark.parametrize("text", [
    "Привет, как дела?", "Ваш заказ доставлен", "Предлагаем продвижение, цена низкая", "куплю рекламу у вас",
    "Код подтверждения 1234, цена услуги 0", "спасибо", ""])
def test_не_вопрос_о_покупке(text):
    assert not sf.is_ask(text)


def test_ждёт_тот_кому_не_ответили():
    got, = sf.find([_chat(("out", 90, "Привет"), ("in", 50, "Сколько стоит торт?"), ("in", 49, "Ау"))], NOW)
    assert got["ask"] == "Сколько стоит торт?"


@pytest.mark.parametrize("chat", [
    _chat(("in", 50, "Сколько стоит?"), ("out", 49, "1500")),       # ответили
    _chat(("in", 0.5, "Сколько стоит?")),                            # спросил только что
    _chat(("in", 24 * 120, "Сколько стоит?")),                       # четыре месяца назад
    _chat(("in", 50, "Сколько стоит?"), ("out", 49, "1500"), ("in", 48, "Спасибо")),
    _chat(),
])
def test_не_забыт(chat):
    assert sf.find([chat], NOW) == []


# ── Готовый ответ ────────────────────────────────────────────────────────────

GOODS = [{"name": "Торт Медовик", "price_cents": 150000, "currency": "RUB", "is_active": True},
         {"name": "Торт Наполеон", "price_cents": 170000, "currency": "RUB", "is_active": True}]


def test_ответ_называет_цену_и_магазин():
    text = sf.reply_text("Анна Петрова", "Сколько стоит медовик?", GOODS, "https://t.me/b?start=s-x")
    assert text.startswith("Здравствуйте, Анна!") and "Медовик" in text and "1" in text and "500" in text
    assert "Наполеон" not in text and "https://t.me/b?start=s-x" in text


def test_без_прайса_цена_не_выдумана():
    text = sf.reply_text("🔥VIP🔥", "Сколько стоит медовик?", [], "")
    assert text.startswith("Здравствуйте!") and "актуален" in text and not any(c.isdigit() for c in text)


def test_имя_и_вопрос_клиента_экранированы():
    lead = {"id": 1, "name": "<b>x", "ask": "<a href=1>цена", "asked_at": NOW, "account_id": 5, "username": ""}
    text, rows = sf.card(lead, "ответ", 0, NOW)
    assert "&lt;b&gt;x" in text and "<a href" not in text
    assert rows[0][0]["callback"] == "fm:s:1"


@pytest.mark.parametrize("days,word", [(0, "сегодня"), (1, "вчера"), (3, "3 дня назад"), (11, "11 дней назад"),
                                       (21, "21 день назад")])
def test_давность(days, word):
    assert sf.ago(NOW - timedelta(days=days), NOW) == word


# ── Чтение аккаунта ──────────────────────────────────────────────────────────

def test_читаются_только_личные_чаты_без_ответа():
    now = datetime.now(timezone.utc)

    def dlg(n, *, out=False, user=True, bot=False):
        return SimpleNamespace(id=n, name=f"Клиент {n}", is_user=user, input_entity=n,
                               entity=SimpleNamespace(bot=bot, username=None, access_hash=7),
                               message=SimpleNamespace(out=out, date=now - timedelta(hours=5)))

    class Client:
        asked: list = []

        def iter_dialogs(self, **_kw):
            async def gen():
                for d in (dlg(1), dlg(2, out=True), dlg(3, bot=True), dlg(-4, user=False)):
                    yield d
            return gen()

        async def get_messages(self, peer, limit):
            self.asked.append(peer)
            return [SimpleNamespace(out=False, date=now - timedelta(hours=5), message="Сколько стоит?")]

    client = Client()
    chats = asyncio.run(sf._read(client, now))
    assert client.asked == [1]
    assert [x["peer"] for x in sf.find(chats, now)] == [1]


# ── База и отправка ──────────────────────────────────────────────────────────

def _run(body):
    import asyncpg

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)

        async def clean():
            for table in ("sales_forgotten", "vault_messages"):
                await pool.execute(f"DELETE FROM {table} WHERE owner_id = ANY($1::bigint[])", [OWN, OTHER])
        try:
            await clean()
            await body(pool)
        finally:
            await clean()
            await pool.close()
    asyncio.run(go())


def _lead(peer=11, at=None):
    return {"peer": peer, "name": "Анна", "username": "", "access_hash": 7, "ask": "Сколько стоит торт?",
            "at": at or datetime.now(timezone.utc) - timedelta(days=2)}


async def _one(pool):
    return await pool.fetchrow("SELECT * FROM sales_forgotten WHERE owner_id=$1", OWN)


def _stub_account(monkeypatch, send):
    from database import db
    from services import account_console, lead_desk

    async def acc(_pool, _id, owner):
        return {"id": 5, "session_str": "x"} if owner == OWN else None
    monkeypatch.setattr(db, "get_account_for_telethon", acc)
    monkeypatch.setattr(lead_desk, "_listener_client", lambda _i: None)
    monkeypatch.setattr(account_console, "send_text", send)


@pg
def test_хранилище_отдаёт_только_ждущих():
    from services.token_vault import encrypt_plaintext_token

    async def body(pool):
        async def msg(chat, n, direction, hours, text):
            await pool.execute(
                "INSERT INTO vault_messages(owner_id, chat_id, msg_id, direction, peer_name, text_enc, msg_date) "
                "VALUES($1,$2,$3,$4,'Анна',$5, now() - make_interval(hours => $6))",
                OWN, chat, n, direction, encrypt_plaintext_token(text), hours)
        await msg(11, 1, "in", 50, "Сколько стоит торт?")
        await msg(12, 2, "in", 50, "Сколько стоит торт?")
        await msg(12, 3, "out", 49, "1500")
        await msg(-13, 4, "in", 50, "Сколько стоит торт?")
        assert await sf.scan_vault(pool, OWN) == 1
        row = await _one(pool)
        assert row["peer_id"] == 11 and "торт" not in row["ask_enc"]
        assert "не получили ответа: 1" in await sf.summary(pool, OWN)
        assert await sf.show(pool, OTHER) is None
    _run(body)


@pg
def test_одному_человеку_уходит_один_раз(monkeypatch):
    sent = []

    async def send(_s, _acc, peer, text, _hash, _pool):
        await asyncio.sleep(0.05)
        sent.append((peer, text))
        return {"ok": True}
    _stub_account(monkeypatch, send)

    async def body(pool):
        await sf.save(pool, OWN, [_lead()], 5)
        lead = (await _one(pool))["id"]
        assert await sf.send(pool, OTHER, lead)                     # чужой владелец
        assert sent == []
        res = await asyncio.gather(sf.send(pool, OWN, lead), sf.send(pool, OWN, lead))
        assert sorted(map(bool, res)) == [False, True] and len(sent) == 1
        await sf.save(pool, OWN, [_lead(at=(await _one(pool))["asked_at"])], 5)
        assert await sf.show(pool, OWN) is None                     # повторный поиск не возвращает отвеченного
        await sf.save(pool, OWN, [_lead(at=datetime.now(timezone.utc) - timedelta(hours=2))], 5)
        assert await sf.show(pool, OWN)                             # спросил снова — снова ждёт
    _run(body)


@pg
@pytest.mark.parametrize("code,status", [("network", "skipped"), ("flood", "new")])
def test_после_обрыва_второй_раз_не_шлём(monkeypatch, code, status):
    async def send(*_a):
        return {"ok": False, "code": code, "error": "Не вышло."}
    _stub_account(monkeypatch, send)

    async def body(pool):
        await sf.save(pool, OWN, [_lead()], 5)
        why = await sf.send(pool, OWN, (await _one(pool))["id"])
        assert why.startswith("Не вышло.") and ("Проверьте в чате" in why) == (code == "network")
        assert (await _one(pool))["status"] == status
    _run(body)


@pg
def test_суточный_потолок_и_удаление_старого(monkeypatch):
    async def send(*_a):
        raise AssertionError("потолок не сработал")
    _stub_account(monkeypatch, send)

    async def body(pool):
        await sf.save(pool, OWN, [_lead(peer=100 + i) for i in range(sf.SENDS_PER_DAY)], 5)
        await pool.execute("UPDATE sales_forgotten SET status='sent', acted_at=now() WHERE owner_id=$1", OWN)
        await sf.save(pool, OWN, [_lead()], 5)
        lead = await pool.fetchval("SELECT id FROM sales_forgotten WHERE owner_id=$1 AND status='new'", OWN)
        assert "завтра" in await sf.send(pool, OWN, lead)
        await pool.execute("UPDATE sales_forgotten SET created_at=now() - INTERVAL '31 days' WHERE owner_id=$1", OWN)
        await sf.cleanup(pool)
        assert await _one(pool) is None
    _run(body)
