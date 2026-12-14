"""Окно записи: изменения — только в течение часа после подписи Telegram.

initData годится для входа сутки, но перехваченная строка входа не должна
сутки давать право что-то менять. Токен несёт подписанный срок окна записи;
после него чтение работает, а изменяющий запрос получает 401 init_data_stale.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.parse

from services import mini_app_auth as A

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "1234567890:AAH-test-write-window-signing-key"


def _init_data(auth_date: int, uid: int = 42) -> str:
    fields = {"auth_date": str(auth_date), "user": json.dumps({"id": uid})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", KEY.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


def test_window_is_one_hour():
    assert A.WRITE_WINDOW == 3600
    assert A.INIT_DATA_MAX_AGE == 86400, "вход по initData по-прежнему сутки"


def test_validate_returns_auth_date():
    ad = int(time.time()) - 10
    assert A.validate_init_data(_init_data(ad), KEY)["auth_date"] == ad


def test_fresh_login_can_write_stale_cannot():
    now = int(time.time())
    fresh = A.make_token(42, KEY, sid="s1", write_until=A.write_deadline(now - 60))
    stale = A.make_token(42, KEY, sid="s1", write_until=A.write_deadline(now - 3700))
    assert A.token_write_expired(fresh, KEY) is False
    assert A.token_write_expired(stale, KEY) is True
    # Чтение со старым входом работает: токен валиден.
    assert A.parse_token_sid(stale, KEY) == (42, "s1")
    assert A.parse_token(stale, KEY) == 42


def test_stale_initdata_still_logs_in_but_cannot_write():
    ad = int(time.time()) - 5 * 3600
    user = A.validate_init_data(_init_data(ad), KEY)
    assert user, "вход по initData младше суток остаётся"
    tok = A.make_token(user["user_id"], KEY, sid="s", write_until=A.write_deadline(user["auth_date"]))
    assert A.token_write_expired(tok, KEY) is True


def test_window_cannot_be_forged_or_extended():
    tok = A.make_token(42, KEY, sid="s1", write_until=A.write_deadline(int(time.time()) - 7200))
    uid, ts, sid, wu, sig = tok.split(":")
    forged = ":".join([uid, ts, sid, "w" + str(int(time.time()) + 99999), sig])
    assert A.parse_token(forged, KEY) is None
    dropped = ":".join([uid, ts, sid, sig])
    assert A.parse_token(dropped, KEY) is None, "срез окна ломает подпись"


def test_future_auth_date_does_not_extend_window():
    now = int(time.time())
    assert A.write_deadline(now + 300, now=now) == now + 3600
    assert A.write_deadline(0, now=now) == 3600, "без даты окно закрыто"


def test_token_without_window_keeps_old_behaviour():
    assert A.token_write_expired(A.make_token(42, KEY, sid="s1"), KEY) is False
    assert A.token_write_expired(A.make_token(42, KEY), KEY) is False
    assert A.token_write_expired("garbage", KEY) is False


def test_session_issuers_set_the_window_and_middleware_checks_it():
    src = open(os.path.join(ROOT, "services", "mini_app_api.py"), encoding="utf-8").read()
    assert 'write_until=write_deadline(user.get("auth_date") or 0)' in src
    assert "write_until=write_deadline(int(time.time()))" in src, "обмен токена устройства"
    mw = src[src.index("async def write_window_middleware"):]
    mw = mw[:mw.index("app.middlewares.append(write_window_middleware)")]
    assert '("GET", "HEAD", "OPTIONS")' in mw
    assert "token_write_expired(" in mw and "init_data_stale" in mw and "status=401" in mw
