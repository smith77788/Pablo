"""Пара «.session + .json»: устройство из .json доходит до подключения и аккаунта.

Что было. Импорт `.session` читал только схему Telethon и игнорировал `.json`
продавца. Pyrogram-файл отклонялся как «некорректный .session», хотя экран
обещал «Telethon/Pyrogram». Проверочное подключение шло со случайным
устройством, и оно же сохранялось в аккаунт: Telegram видел тот же ключ с
другого телефона.

Файлы `.session` здесь — настоящие базы SQLite в схемах Telethon и Pyrogram.
Telegram подменён клиентом-заглушкой: проверяется, С ЧЕМ импорт подключается.
"""
from __future__ import annotations

import base64
import io
import json
import sqlite3
import struct
import zipfile

import pytest

from services import account_manager as am
from services import session_files as sf

AUTH_KEY = bytes((i * 13 + 5) % 256 for i in range(256))

JSON = {
    "session_file": "79990001122",
    "phone": "+7 999 000-11-22",
    "user_id": 7001,
    "app_id": 2040,
    "app_hash": "b18441a1ff607e10a989891a5462e627",
    "device": "Samsung SM-G991B",
    "sdk": "SDK 33",
    "app_version": "10.14.5 (4750)",
    "lang_pack": "ru",
    "system_lang_pack": "ru-ru",
    "twoFA": "s3cret-pass",
}


def _db_bytes(tmp_path, name, ddl, insert, row) -> bytes:
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.execute(ddl)
    conn.execute(insert, row)
    conn.commit()
    conn.close()
    return path.read_bytes()


def telethon_session(tmp_path, dc=2, server="149.154.167.51", key=AUTH_KEY) -> bytes:
    return _db_bytes(
        tmp_path, f"t{dc}.session",
        "CREATE TABLE sessions (dc_id integer primary key, server_address text, "
        "port integer, auth_key blob, takeout_id integer)",
        "INSERT INTO sessions VALUES (?,?,?,?,?)", (dc, server, 443, key, None))


def pyrogram_session(tmp_path, dc=4, key=AUTH_KEY, test_mode=0) -> bytes:
    return _db_bytes(
        tmp_path, f"p{dc}.session",
        "CREATE TABLE sessions (dc_id INTEGER PRIMARY KEY, api_id INTEGER, "
        "test_mode INTEGER, auth_key BLOB, date INTEGER NOT NULL, user_id INTEGER, "
        "is_bot INTEGER)",
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
        (dc, 2040, test_mode, key, 0, 7001, 0))


def _unpack(ss: str):
    raw = base64.urlsafe_b64decode(ss[1:])
    return struct.unpack(">B4sH256s", raw)


def test_telethon_and_pyrogram_files_give_the_same_key(tmp_path):
    t = sf.read_session_sqlite(telethon_session(tmp_path))
    p = sf.read_session_sqlite(pyrogram_session(tmp_path))
    assert (t.flavor, p.flavor) == ("telethon", "pyrogram")
    dc, ip, port, key = _unpack(p.string_session())
    assert (dc, bytes(ip), port, key) == (4, bytes([149, 154, 167, 91]), 443, AUTH_KEY)
    assert p.api_id == 2040 and p.user_id == 7001
    dc, ip, _, key = _unpack(t.string_session())
    assert dc == 2 and bytes(ip) == bytes([149, 154, 167, 51]) and key == AUTH_KEY


@pytest.mark.parametrize("make,why", [
    (lambda tp: b"not sqlite at all", "SQLite"),
    (lambda tp: telethon_session(tp, key=b"short"), "256"),
    (lambda tp: pyrogram_session(tp, test_mode=1), "тестовых"),
    (lambda tp: telethon_session(tp, dc=9), "дата-центр"),
])
def test_bad_session_files_are_refused_in_russian(tmp_path, make, why):
    with pytest.raises(sf.SessionFileError) as e:
        sf.read_session_sqlite(make(tmp_path))
    assert why in str(e.value)


def test_json_fields_are_mapped_and_junk_is_dropped():
    m = sf.parse_session_json(json.dumps(JSON).encode())
    assert m.device == {"device_model": "Samsung SM-G991B", "system_version": "SDK 33",
                        "app_version": "10.14.5 (4750)", "lang_code": "ru",
                        "system_lang_code": "ru-ru"}
    assert (m.api_id, m.twofa, m.phone, m.user_id) == (2040, "s3cret-pass", "79990001122", 7001)
    junk = sf.parse_session_json(json.dumps({
        "lang_pack": "android", "device": "x" * 500, "app_hash": "nothex",
        "twoFA": {"a": 1}, "sdk": "Android 13"}))
    assert junk.device == {"system_version": "Android 13"}
    assert set(junk.ignored) == {"lang_pack", "device", "app_hash", "twoFA"}
    assert junk.api_hash is None and junk.twofa is None
    for bad in (b"[1,2]", b"{oops", b"\xff\xfe\x00"):
        with pytest.raises(sf.SessionFileError):
            sf.parse_session_json(bad)


def test_pairs_are_matched_by_name_and_by_session_file_field():
    pairs, orphans = sf.pair_session_files({
        "batch/a.session": b"A", "batch/a.json": b"{}",
        "b.session": b"B",
        "other.json": json.dumps({"session_file": "b.session"}).encode(),
        "lonely.json": b"{}",
        "__MACOSX/batch/._a.session": b"junk",
    })
    got = {p.name: (p.session, p.companion) for p in pairs}
    assert got == {"a": (b"A", b"{}"),
                   "b": (b"B", json.dumps({"session_file": "b.session"}).encode())}
    assert orphans == ["lonely.json"]


class _Me:
    id, phone, first_name, username = 7001, "79990001122", "Ира", "ira"


class _FakeClient:
    async def connect(self):
        return None

    async def is_user_authorized(self):
        return True

    async def get_me(self):
        return _Me()

    async def disconnect(self):
        return None


@pytest.fixture
def seen(monkeypatch):
    calls = []

    def fake_make_client(session_string, device=None, *a, **k):
        calls.append((session_string, dict(device or {})))
        return _FakeClient()
    monkeypatch.setattr(am, "_make_client", fake_make_client)
    return calls


@pytest.mark.asyncio
async def test_the_json_device_is_used_for_the_import_connection(tmp_path, seen, monkeypatch):
    monkeypatch.setenv("TG_API_POOL", "")
    ss, info = await am.import_from_session_file(
        pyrogram_session(tmp_path), "79990001122.session", json.dumps(JSON).encode())
    (_, used), = seen
    for k, v in sf.parse_session_json(json.dumps(JSON)).device.items():
        assert used[k] == v and info[k] == v, k
    assert info["twofa_password"] == "s3cret-pass"
    # Приложения из .json нет в пуле — оно не подставляется, а api_id в
    # аккаунт не пишется: иначе аккаунт ходил бы под чужим app_hash.
    assert "api_hash" not in used and "api_id" not in info
    assert _unpack(ss)[3] == AUTH_KEY


@pytest.mark.asyncio
async def test_the_json_app_is_used_when_the_operator_pool_has_it(tmp_path, seen, monkeypatch):
    monkeypatch.setenv("TG_API_POOL", "2040:b18441a1ff607e10a989891a5462e627,9:aa")
    _, info = await am.import_from_session_file(
        telethon_session(tmp_path), "x.session", json.dumps(JSON).encode())
    (_, used), = seen
    assert (used["api_id"], used["api_hash"]) == (2040, "b18441a1ff607e10a989891a5462e627")
    assert info["api_id"] == 2040


@pytest.mark.asyncio
async def test_a_pyrogram_file_alone_imports(tmp_path, seen):
    """Регресс: раньше — «Файл не является корректным .session файлом»."""
    ss, info = await am.import_from_session_file(pyrogram_session(tmp_path), "p.session")
    assert _unpack(ss)[0] == 4 and info["tg_user_id"] == 7001
    assert info["device_model"]          # сгенерированное устройство, как раньше


@pytest.mark.asyncio
async def test_zip_of_pairs_imports_each_with_its_own_device(tmp_path, seen):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.session", telethon_session(tmp_path))
        z.writestr("a.json", json.dumps(JSON))
        z.writestr("b.session", pyrogram_session(tmp_path))
        z.writestr("b.json", json.dumps({**JSON, "device": "Pixel 7"}))
        z.writestr("broken.session", b"nope")
        z.writestr("readme.txt", "ignored")
    res = await am.import_session_pairs_from_zip(buf.getvalue())
    assert res["found"] == 3 and len(res["accounts"]) == 2
    assert sorted(i["device_model"] for _, i in res["accounts"]) == ["Pixel 7", "Samsung SM-G991B"]
    assert len(res["errors"]) == 1 and res["errors"][0].startswith("broken:")
    with pytest.raises(ValueError):
        await am.import_session_pairs_from_zip(b"PK\x03\x04garbage")
