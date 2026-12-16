"""Вход через зеркало не перебирает токены всех зеркал.

Дефект (services/mirror_bot.find_user_by_init_data): когда основной токен
подпись initData не подтверждал, неаутентифицированный /api/miniapp/auth
расшифровывал до 500 токенов зеркал и считал по каждому HMAC — прямо в
цикле событий и на каждый запрос с мусорной подписью. Это дешёвый способ
занять процесс чужими запросами. И зеркала после 500-го не входили вовсе
(`ORDER BY id LIMIT 500`).

Зеркало подтверждает ТОЛЬКО своего владельца (owner_id уникален,
uq_mirror_bots_owner), поэтому кандидат ровно один: зеркало того, кто
назван в initData. Подпись всё равно проверяется его токеном.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import urllib.parse

from services import mirror_bot as mb
from services.mini_app_auth import validate_init_data


def _init(token: str, uid: int) -> str:
    user = json.dumps({"id": uid, "username": "o", "first_name": "O"})
    f = {"auth_date": str(int(time.time())), "user": user, "query_id": "AA"}
    dc = "\n".join(f"{k}={v}" for k, v in sorted(f.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    f["hash"] = hmac.new(secret, dc.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(f)


def _token(i: int) -> str:
    return f"{900000 + i}:MIRROR{i:04d}" + "Z" * 30


class _Pool:
    """1000 зеркал; запрос с owner_id фильтруется, как это сделала бы база."""

    def __init__(self):
        self.rows = [{"owner_id": 10_000 + i, "token_enc": _token(i)} for i in range(1000)]

    async def fetch(self, sql, *args, **_):
        if "owner_id" in sql.split("WHERE", 1)[-1] and args:
            return [r for r in self.rows if r["owner_id"] == int(args[0])]
        return self.rows[:500] if "LIMIT 500" in sql else list(self.rows)


def _counting_decrypt(monkeypatch) -> list[str]:
    seen: list[str] = []

    def dec(enc):
        seen.append(enc)
        return enc
    monkeypatch.setattr(mb, "decrypt_token", dec)
    return seen


def test_forged_init_data_costs_at_most_one_decryption(monkeypatch):
    seen = _counting_decrypt(monkeypatch)
    forged = _init("111111:NOT-A-MIRROR" + "X" * 30, uid=10_005)
    assert asyncio.run(mb.find_user_by_init_data(_Pool(), forged, validate_init_data)) is None
    assert len(seen) <= 1, f"на один поддельный вход расшифровано {len(seen)} токенов"


def test_mirror_beyond_the_first_500_can_log_in(monkeypatch):
    _counting_decrypt(monkeypatch)
    init = _init(_token(777), uid=10_777)
    user = asyncio.run(mb.find_user_by_init_data(_Pool(), init, validate_init_data))
    assert user and user["user_id"] == 10_777


def test_init_data_without_user_is_rejected_without_queries(monkeypatch):
    seen = _counting_decrypt(monkeypatch)

    pool = _Pool()
    calls: list[str] = []
    real = pool.fetch

    async def fetch(sql, *args, **kw):
        calls.append(sql)
        return await real(sql, *args, **kw)
    pool.fetch = fetch
    assert asyncio.run(mb.find_user_by_init_data(pool, "hash=abc", validate_init_data)) is None
    assert calls == [] and seen == [], "без пользователя в initData искать зеркало нечего"
