"""Пароль 2FA из файла в папке аккаунта (services/twofa_hint.py).

Владелец кладёт пароль строкой «2fa: …» рядом с tdata или .session; импорт
сохраняет его у этого аккаунта, и автозащита заводит запасной ключ сама.
"""
import io
import os
import zipfile

import pytest

from services import twofa_hint as th


@pytest.mark.parametrize("line,want", [
    ("2fa: Secret123", "Secret123"),
    ("2FA=Secret123", "Secret123"),
    ("2fa Secret123", "Secret123"),
    ("twofa - Secret123", "Secret123"),
    ("Пароль 2FA: пар оль", "пар оль"),
    ('  "2fa": "Secret123",', "Secret123"),
    ("2fa: нет", None),
    ("2fa: true", None),
    ("phone: +100", None),
])
def test_marked_line(line, want):
    assert th.find_in_text("phone: +100\n" + line + "\n") == want


def test_file_named_2fa_holds_password_alone():
    assert th.find_in_text("Secret123\n", file_stem="2fa") == "Secret123"
    assert th.find_in_text("Secret123\n", file_stem="notes") is None


def test_binary_is_skipped():
    assert th.find_in_files({"key_datas": b"\x00\x01 2fa: x"}) is None


def test_tdata_parent_folder_used_only_when_it_holds_one_account(tmp_path):
    ex = tmp_path / "ex"
    a, b = ex / "acc1" / "tdata", ex / "acc2" / "tdata"
    a.mkdir(parents=True), b.mkdir(parents=True)
    (ex / "acc1" / "info.txt").write_text("phone: 1\n2fa: Pa55\n", encoding="utf-8")
    roots = [str(a), str(b)]
    assert th.find_for_tdata(str(a), str(ex), roots) == "Pa55"
    # Соседнему аккаунту чужой пароль не достаётся.
    assert th.find_for_tdata(str(b), str(ex), roots) is None


def test_shared_parent_is_not_scanned(tmp_path):
    ex = tmp_path / "ex"
    a, b = ex / "tdata", ex / "tdata_2"
    a.mkdir(parents=True), b.mkdir(parents=True)
    (ex / "2fa.txt").write_text("Pa55", encoding="utf-8")
    # Обе папки tdata лежат в одном родителе — файл в нём ничей.
    dirs = th.account_dirs_for_tdata(str(a), str(ex), [str(a), str(b)])
    assert dirs == [str(a)]


def test_nothing_outside_the_archive(tmp_path):
    (tmp_path / "2fa.txt").write_text("Pa55", encoding="utf-8")
    ex = tmp_path / "ex"
    ex.mkdir()
    # tdata в корне архива: родитель — уже вне архива, его не читаем.
    assert th.account_dirs_for_tdata(str(ex), str(ex), [str(ex)]) == [str(ex)]


def test_session_pair_zip_attaches_password_from_its_folder(monkeypatch):
    import asyncio
    from services import account_manager as am

    seen = {}

    async def fake_import(session, name, companion):
        seen[name] = True
        return "S" + name, {"phone": name}

    monkeypatch.setattr(am, "import_from_session_file", fake_import)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a/acc1.session", b"one")
        z.writestr("a/readme.txt", "2fa: Pa55\n")
        z.writestr("b/acc2.session", b"two")
        z.writestr("b/acc3.session", b"three")
        z.writestr("b/pass.txt", "2fa: Other\n")
        z.writestr("b/acc3.txt", "2FA = Own3\n")
    res = asyncio.run(am.import_session_pairs_from_zip(buf.getvalue()))
    by = {info["phone"]: info.get("twofa_password") for _s, info in res["accounts"]}
    assert by == {"acc1": "Pa55", "acc2": None, "acc3": "Own3"}
