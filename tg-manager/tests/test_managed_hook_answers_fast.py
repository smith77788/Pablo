"""Вебхук подключённого бота отвечает Telegram, не дожидаясь всего разбора.

Разбор обновления — авто-ответы, воронки, ИИ-ответ, релей оператору — это
походы в Bot API и к модели: секунды, а с ИИ до потолка клиента в 30 с. Пока
ответ ждал разбор целиком, это время шло в задержки HTTP всего сервиса (p99
в 30 с при пустом процессоре), а Telegram, не дождавшись, повторял то же
обновление. Теперь короткий разбор успевает в окно, длинный дорабатывает в
фоне под тем же замком бота — порядок обновлений не меняется.
"""
from __future__ import annotations

import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import auto_responder
from services import managed_bot_webhooks as mbw

TOKEN = "123456789:AAEhBP0av28bGtUcLzZ2Dz5UudzRo7PkLg0"


class _Pool:
    async def fetchrow(self, *a):
        return {"token": TOKEN}


async def _client():
    app = web.Application()
    mbw.add_routes(app, _Pool())
    c = TestClient(TestServer(app))
    await c.start_server()
    return c


def _hdr():
    return {"X-Telegram-Bot-Api-Secret-Token": mbw._make_secret(TOKEN)}


async def test_slow_update_is_answered_within_budget_and_still_processed(monkeypatch):
    monkeypatch.setattr(mbw, "_INLINE_BUDGET_S", 0.05)
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda t: t)
    seen: list[int] = []
    # «ИИ-ответ», который не кончится, пока тест его не отпустит. Раньше
    # разбор спал 0,5 с, а ответ сравнивался с 0,4 с по часам: любая пауза
    # цикла от соседей по процессу (сборка мусора после тяжёлых тестов,
    # чужой поток) роняла тест, хотя ответ разбора не ждал. Теперь проверяем
    # само свойство: ответ пришёл, а разбор ещё не закончен.
    release = asyncio.Event()

    async def slow(pool, http, bot_id, token, main_bot=None, updates=None):
        await release.wait()
        seen.extend(int(u["update_id"]) for u in updates)

    monkeypatch.setattr(auto_responder, "_process_bot", slow)
    c = await _client()
    try:
        try:
            r = await asyncio.wait_for(
                c.post("/tgbot/hook/77", json={"update_id": 1}, headers=_hdr()), timeout=10)
        except TimeoutError:
            raise AssertionError("ответ ждал весь разбор: за 10 с ответа нет") from None
        assert r.status == 200
        assert seen == [], "ответ пришёл только после разбора"
        release.set()
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.02)
        assert seen == [1], "разбор, отпущенный в фон, не доработал"
    finally:
        await c.close()


async def test_background_updates_of_one_bot_keep_their_order(monkeypatch):
    monkeypatch.setattr(mbw, "_INLINE_BUDGET_S", 0.0)
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda t: t)
    seen: list[int] = []

    async def slow(pool, http, bot_id, token, main_bot=None, updates=None):
        uid = int(updates[0]["update_id"])
        await asyncio.sleep(0.2 if uid == 1 else 0.0)
        seen.append(uid)

    monkeypatch.setattr(auto_responder, "_process_bot", slow)
    c = await _client()
    try:
        for uid in (1, 2, 3):
            assert (await c.post("/tgbot/hook/78", json={"update_id": uid},
                                 headers=_hdr())).status == 200
        for _ in range(100):
            if len(seen) == 3:
                break
            await asyncio.sleep(0.02)
        assert seen == [1, 2, 3], f"обновления одного бота разобраны не по порядку: {seen}"
    finally:
        await c.close()


async def test_fast_update_is_processed_before_the_answer(monkeypatch):
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda t: t)
    seen: list[int] = []

    async def fast(pool, http, bot_id, token, main_bot=None, updates=None):
        seen.extend(int(u["update_id"]) for u in updates)

    monkeypatch.setattr(auto_responder, "_process_bot", fast)
    c = await _client()
    try:
        r = await c.post("/tgbot/hook/79", json={"update_id": 5}, headers=_hdr())
        assert r.status == 200 and seen == [5]
    finally:
        await c.close()
