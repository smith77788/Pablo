"""Запись известного пароля 2FA без смены его в Telegram.

Эталон — TeleRaptor «Изменение параметров аккаунтов → 2фа»: владелец знает
действующий пароль, а у нас он не записан. Infragram сверяет пароль с Telegram
до записи, поэтому здесь сервер Telegram подменён НАСТОЯЩЕЙ серверной половиной
SRP (как её считает MTProto: v = g^x, B = k·v + g^b, проверка M1). Клиентская
половина — настоящая `telethon.password.compute_check`, которую зовёт код.
Неверный пароль не проходит проверку математически, а не потому, что заглушка
сравнила строки.

Маршрутные проверки идут на живом Postgres (INFRAGRAM_TEST_DSN), с настоящим
шифрованием пароля и журналом `operation_audit`.
"""
from __future__ import annotations

import importlib.util
import os
import secrets
import sys
import types as _pytypes
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import account_manager as am
from services import profile_setter_engine as pse

# conftest подменяет весь telethon лёгкой заглушкой. Клиентская половина SRP
# должна быть НАСТОЯЩЕЙ, поэтому исходник telethon/password.py грузится здесь
# отдельно, с настоящей telethon/crypto/factorization.py и минимальными
# TL-типами (dataclass'ы с теми же полями, что у telethon.tl.types).


@dataclass
class Algo:
    salt1: bytes
    salt2: bytes
    g: int
    p: bytes


@dataclass
class Password:
    has_password: bool
    current_algo: object = None
    srp_B: bytes = b""
    srp_id: int = 0


@dataclass
class InputCheckPasswordSRP:
    srp_id: int
    A: bytes
    M1: bytes


class GetPasswordRequest:
    """account.getPassword — без полей."""


@dataclass
class GetPasswordSettingsRequest:
    password: InputCheckPasswordSRP = field(default=None)


class PasswordHashInvalidError(Exception):
    pass


class FloodWaitError(Exception):
    def __init__(self, seconds: int):
        super().__init__(f"wait {seconds}")
        self.seconds = seconds


def _real_telethon_file(rel: str) -> str:
    for base in sys.path:
        cand = os.path.join(base, "telethon", rel)
        if os.path.isfile(cand):
            return cand
    pytest.skip("пакет telethon не установлен — настоящий SRP недоступен")


def _load_real_srp():
    spec = importlib.util.spec_from_file_location(
        "_real_factorization", _real_telethon_file("crypto/factorization.py"))
    fact = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fact)
    src = open(_real_telethon_file("password.py"), encoding="utf-8").read()
    src = src.replace("from .crypto import factorization\n", "")
    src = src.replace("from .tl import types\n", "")
    tl = _pytypes.SimpleNamespace(
        PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow=Algo,
        InputCheckPasswordSRP=InputCheckPasswordSRP,
        account=_pytypes.SimpleNamespace(Password=Password),
    )
    mod = _pytypes.ModuleType("_real_telethon_password")
    mod.factorization = fact
    mod.types = tl
    exec(compile(src, "telethon/password.py", "exec"), mod.__dict__)
    return mod


tpw = _load_real_srp()

# Простое число и g, которые Telegram отдаёт в account.getPassword.
_P = int.from_bytes(bytes.fromhex(
    "c71caeb9c6b1c9048e6c522f70f13f73980d40238e3e21c14934d037563d930f"
    "48198a0aa7c14058229493d22530f4dbfa336f6e0ac925139543aed44cce7c37"
    "20fd51f69458705ac68cd4fe6b6b13abdc9746512969328454f18faf8c595f64"
    "2477fe96bb2a941d5bcd1d4ac8cc49880708fa9b378e3c4f3a9060bee67cf9a4"
    "a4a695811051907e162753b56b0f6b410dba74d8a84b2a14b3144e0ef1284754"
    "fd17ed950d5965b4b9dd46582db1178d169c6bc465b0d6ff9ca3928fef5b9ae4"
    "e418fc15e83ebea0f87fa9ff5eed70050ded2849f47bf959d956850ce929851f"
    "0d8115f635b105ee2e4e15d04b2454bf6f4fadf034b10403119cd8e3b92fcc5b"), "big")
_G = 3


class SrpServer:
    """Серверная сторона проверки пароля 2FA, как её делает Telegram."""

    def __init__(self, password: str | None):
        self.password = password
        self.algo = Algo(salt1=secrets.token_bytes(32), salt2=secrets.token_bytes(16),
                         g=_G, p=_P.to_bytes(256, "big"))
        self.srp_id = secrets.randbits(62)
        self.settings_calls = 0
        if password is not None:
            x = int.from_bytes(tpw.compute_hash(self.algo, password), "big")
            self.v = pow(_G, x, _P)

    def password_info(self) -> Password:
        if self.password is None:
            return Password(has_password=False)
        p_h = tpw.num_bytes_for_hash(self.algo.p)
        k = int.from_bytes(tpw.sha256(p_h, tpw.big_num_for_hash(_G)), "big")
        while True:
            self.b = int.from_bytes(secrets.token_bytes(256), "big")
            self.B = (k * self.v + pow(_G, self.b, _P)) % _P
            if tpw.is_good_mod_exp_first(self.B, _P):
                break
        return Password(has_password=True, current_algo=self.algo,
                        srp_B=self.B.to_bytes(256, "big"), srp_id=self.srp_id)

    def check(self, srp) -> bool:
        self.settings_calls += 1
        assert srp.srp_id == self.srp_id
        A = int.from_bytes(srp.A, "big")
        a_h, b_h = tpw.big_num_for_hash(A), tpw.big_num_for_hash(self.B)
        u = int.from_bytes(tpw.sha256(a_h, b_h), "big")
        S = pow(A * pow(self.v, u, _P) % _P, self.b, _P)
        K = tpw.sha256(tpw.big_num_for_hash(S))
        p_h, g_h = tpw.num_bytes_for_hash(self.algo.p), tpw.big_num_for_hash(_G)
        m1 = tpw.sha256(tpw.xor(tpw.sha256(p_h), tpw.sha256(g_h)),
                        tpw.sha256(self.algo.salt1), tpw.sha256(self.algo.salt2),
                        a_h, b_h, K)
        return m1 == srp.M1


class FakeTelegram:
    """Клиент Telethon: отвечает на две нужные функции через SrpServer."""

    def __init__(self, server: SrpServer, flood: int = 0):
        self.server, self.flood = server, flood
        self.calls: list[str] = []
        self.disconnected = False

    async def connect(self):
        return None

    def disconnect(self):
        self.disconnected = True

    async def __call__(self, req):
        self.calls.append(type(req).__name__)
        if isinstance(req, GetPasswordRequest):
            return self.server.password_info()
        if isinstance(req, GetPasswordSettingsRequest):
            if self.flood:
                raise FloodWaitError(self.flood)
            if not self.server.check(req.password):
                raise PasswordHashInvalidError()
            return object()
        raise AssertionError(f"неожиданный запрос {req!r}")


def _install(monkeypatch, server: SrpServer, flood: int = 0) -> list[FakeTelegram]:
    """Код зовёт telethon.password.compute_check и два TL-запроса через
    заглушку conftest — подставляем туда настоящий SRP и наши запросы."""
    import telethon.password as stub_pw
    import telethon.tl.functions.account as stub_acc
    monkeypatch.setattr(stub_pw, "compute_check", tpw.compute_check, raising=False)
    monkeypatch.setattr(stub_acc, "GetPasswordRequest", GetPasswordRequest, raising=False)
    monkeypatch.setattr(stub_acc, "GetPasswordSettingsRequest",
                        GetPasswordSettingsRequest, raising=False)
    made: list[FakeTelegram] = []

    def make_client(session_string, device=None, *a, **k):
        c = FakeTelegram(server, flood)
        made.append(c)
        return c
    monkeypatch.setattr(am, "_make_client", make_client)
    return made


# ── Движок: сверка без изменений на аккаунте ──────────────────────────────────

@pytest.mark.asyncio
async def test_right_password_is_confirmed_by_srp(monkeypatch):
    srv = SrpServer("Пароль-продавца 42")
    made = _install(monkeypatch, srv)
    res = await pse.verify_2fa_password("s", {}, "Пароль-продавца 42")
    assert res == {"ok": True, "has_password": True, "valid": True}
    # Только чтение: ни одного запроса, меняющего пароль.
    assert made[0].calls == ["GetPasswordRequest", "GetPasswordSettingsRequest"]
    assert made[0].disconnected


@pytest.mark.asyncio
async def test_wrong_password_fails_the_math_not_a_string_compare(monkeypatch):
    srv = SrpServer("right")
    _install(monkeypatch, srv)
    res = await pse.verify_2fa_password("s", {}, "Right")
    assert res == {"ok": True, "has_password": True, "valid": False}
    assert srv.settings_calls == 1


@pytest.mark.asyncio
async def test_account_without_password_is_reported_and_not_checked(monkeypatch):
    srv = SrpServer(None)
    made = _install(monkeypatch, srv)
    res = await pse.verify_2fa_password("s", {}, "anything")
    assert res == {"ok": True, "has_password": False, "valid": False}
    assert made[0].calls == ["GetPasswordRequest"]


@pytest.mark.asyncio
async def test_flood_wait_is_a_named_reason_not_a_wrong_password(monkeypatch):
    _install(monkeypatch, SrpServer("x"), flood=37)
    res = await pse.verify_2fa_password("s", {}, "x")
    assert res["ok"] is False
    assert "37" in res["error"] and "подождать" in res["error"]


@pytest.mark.asyncio
async def test_empty_password_never_touches_telegram(monkeypatch):
    made = _install(monkeypatch, SrpServer("x"))
    res = await pse.verify_2fa_password("s", {}, "")
    assert res["ok"] is False and not made


# ── Маршрут: запись, счётчик попыток, код Infragram ──────────────────────────

OWNER = 9718977
OTHER = 9718978
KEY = "synthetic-known-2fa-key"


async def _route(monkeypatch, pool, pin_ok: bool = True):
    from services import mini_app_accounts, mini_app_api, owner_guard
    from services.mini_app_auth import make_token
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)

    async def has_pin(_pool, _uid):
        return True
    monkeypatch.setattr(owner_guard, "has_pin", has_pin)
    seen = []

    async def gate(request, _pool, uid, *, mandatory=False):
        seen.append(mandatory)
        return None if pin_ok else web.json_response({"need_pin": True}, status=403)
    # setup_routes берёт require_owner_pin из mini_app_api при регистрации.
    monkeypatch.setattr(mini_app_api, "require_owner_pin", gate)
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    hdr = {"Authorization": f"Bearer {make_token(OWNER, KEY)}"}
    return app, hdr, seen


async def _account(pool, owner=OWNER) -> int:
    from services.token_vault import encrypt_plaintext_token
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, twofa_on, "
        "twofa_mismatch_at) VALUES ($1, $2, $3, TRUE, TRUE, now()) RETURNING id",
        owner, f"7999{secrets.randbelow(10**7):07d}",
        encrypt_plaintext_token("synthetic-session"))


def _dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    return dsn


async def _clean(pool):
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])
    await pool.execute("DELETE FROM operation_audit WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])


@pytest.mark.asyncio
async def test_route_saves_a_verified_password_and_clears_the_mismatch(monkeypatch):
    from services.token_vault import decrypt_token
    srv = SrpServer("seller-pass")
    _install(monkeypatch, srv)
    async with asyncpg.create_pool(_dsn(), min_size=1, max_size=3) as pool:
        await _clean(pool)
        try:
            acc = await _account(pool)
            app, hdr, seen = await _route(monkeypatch, pool)
            async with TestClient(TestServer(app)) as c:
                async with c.post(f"/api/miniapp/account/{acc}/twofa_known", headers=hdr,
                                  json={"password": " seller-pass "}) as r:
                    body = await r.json()
                    assert r.status == 200, body
                    assert r.headers["Cache-Control"] == "no-store, private"
            assert body == {"ok": True, "saved": True}
            assert seen == [True], "код Infragram обязателен"
            row = await pool.fetchrow(
                "SELECT twofa_enc, twofa_on, twofa_mismatch_at FROM tg_accounts WHERE id=$1", acc)
            assert row["twofa_enc"] and row["twofa_enc"] != "seller-pass"
            assert decrypt_token(row["twofa_enc"]) == "seller-pass"
            assert row["twofa_on"] is True and row["twofa_mismatch_at"] is None
            audit = await pool.fetch(
                "SELECT action, target, result, account_id FROM operation_audit WHERE owner_id=$1",
                OWNER)
            assert [dict(a) for a in audit] == [{"action": "twofa_known", "target": f"account:{acc}",
                                                 "result": "success", "account_id": None}]
        finally:
            await _clean(pool)


@pytest.mark.asyncio
async def test_wrong_passwords_are_not_saved_and_the_fourth_try_is_refused(monkeypatch):
    srv = SrpServer("right")
    made = _install(monkeypatch, srv)
    async with asyncpg.create_pool(_dsn(), min_size=1, max_size=3) as pool:
        await _clean(pool)
        try:
            acc = await _account(pool)
            app, hdr, _ = await _route(monkeypatch, pool)
            async with TestClient(TestServer(app)) as c:
                for left in (2, 1, 0):
                    async with c.post(f"/api/miniapp/account/{acc}/twofa_known", headers=hdr,
                                      json={"password": "wrong"}) as r:
                        body = await r.json()
                        assert r.status == 400, body
                        assert f"Осталось попыток в этот час: {left}" in body["error"]
                tried = len(made)
                async with c.post(f"/api/miniapp/account/{acc}/twofa_known", headers=hdr,
                                  json={"password": "right"}) as r:
                    assert r.status == 429, await r.text()
                assert len(made) == tried, "после лимита Telegram не трогаем"
            row = await pool.fetchrow(
                "SELECT twofa_enc, twofa_mismatch_at FROM tg_accounts WHERE id=$1", acc)
            assert row["twofa_enc"] is None and row["twofa_mismatch_at"] is not None
        finally:
            await _clean(pool)


@pytest.mark.asyncio
async def test_no_password_on_account_is_a_conflict_and_nothing_is_written(monkeypatch):
    _install(monkeypatch, SrpServer(None))
    async with asyncpg.create_pool(_dsn(), min_size=1, max_size=3) as pool:
        await _clean(pool)
        try:
            acc = await _account(pool)
            app, hdr, _ = await _route(monkeypatch, pool)
            async with TestClient(TestServer(app)) as c:
                async with c.post(f"/api/miniapp/account/{acc}/twofa_known", headers=hdr,
                                  json={"password": "x"}) as r:
                    assert r.status == 409, await r.text()
            assert await pool.fetchval("SELECT twofa_enc FROM tg_accounts WHERE id=$1", acc) is None
        finally:
            await _clean(pool)


@pytest.mark.asyncio
async def test_without_confirmed_pin_and_for_foreign_account_nothing_happens(monkeypatch):
    made = _install(monkeypatch, SrpServer("right"))
    async with asyncpg.create_pool(_dsn(), min_size=1, max_size=3) as pool:
        await _clean(pool)
        try:
            mine = await _account(pool)
            foreign = await _account(pool, OTHER)
            app, hdr, _ = await _route(monkeypatch, pool, pin_ok=False)
            async with TestClient(TestServer(app)) as c:
                async with c.post(f"/api/miniapp/account/{mine}/twofa_known", headers=hdr,
                                  json={"password": "right"}) as r:
                    assert r.status == 403, await r.text()
                async with c.post(f"/api/miniapp/account/{foreign}/twofa_known", headers=hdr,
                                  json={"password": "right"}) as r:
                    assert r.status == 400, await r.text()
            assert not made, "без кода и для чужого аккаунта к Telegram не подключаемся"
            assert await pool.fetchval(
                "SELECT count(*) FROM tg_accounts WHERE id = ANY($1::int[]) AND twofa_enc IS NOT NULL",
                [mine, foreign]) == 0
        finally:
            await _clean(pool)
