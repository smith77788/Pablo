"""session → tdata: архив открывается тем, кто читает формат Telegram Desktop.

Две стороны, обе по поведению, а не по тексту кода:

1. Нативный читатель Infragram (``tdata_converter.convert_tdata``) на папке в
   НАСТОЯЩЕМ формате TDesktop. До исправления он не понимал её вовсе:
   зашифрованный файл аккаунта лежит в QByteArray-обёртке (длина ‖ байты), а
   ключ авторизации записан сырыми 256 байтами без префикса — читатель искал
   «QByteArray длины 256» и не находил ничего. Импорт tdata держался только на
   opentele, которого нет на Windows и который на папке с несколькими
   аккаунтами уходит в бесконечную рекурсию (opentele-tg 1.15.3, сеттер api).
2. opentele — независимая реализация того же формата (её и использует
   прод-импорт) — в ОТДЕЛЬНОМ процессе, потому что в процессе pytest telethon
   заглушён conftest'ом. Это и есть проверка, что выгрузка не «согласована
   сама с собой», а читается чужим кодом.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from services.tdata_converter import convert_tdata
from services.tdata_writer import (
    TdataAccount,
    account_from_string_session,
    build_tdata_files,
    data_name,
    file_part,
    tdata_zip,
    write_tdata,
)

K1 = bytes(range(256))
K2 = bytes(reversed(range(256)))


def _session_key(ss: str) -> tuple[int, bytes]:
    raw = base64.urlsafe_b64decode(ss[1:] + "=" * (-len(ss[1:]) % 4))
    return raw[0], raw[7:]


def test_file_names_match_telegram_desktop():
    assert [file_part(data_name(i)) for i in range(3)] == [
        "D877F783D5D3EF8C", "A7FDF864FBC10B77", "F8806DD0C461824F"]


def test_native_reader_reads_genuine_layout(tmp_path):
    """Регрессия: без точного разбора convert_tdata возвращал []."""
    write_tdata(str(tmp_path / "tdata"), [TdataAccount(2, K1, 7012345678)])
    out = convert_tdata(str(tmp_path / "tdata"))
    assert len(out) == 1
    assert out[0]["user_id"] == 7012345678 and out[0]["dc_id"] == 2
    assert _session_key(out[0]["session_str"]) == (2, K1)


def test_several_accounts_and_a_unicode_passcode(tmp_path):
    accs = [TdataAccount(4, K1, 111), TdataAccount(1, K2, 9_000_000_000_000)]
    write_tdata(str(tmp_path / "tdata"), accs, passcode="пароль")
    out = convert_tdata(str(tmp_path / "tdata"), "пароль")
    assert [(o["dc_id"], o["user_id"]) for o in out] == [(4, 111), (1, 9_000_000_000_000)]
    assert [_session_key(o["session_str"])[1] for o in out] == [K1, K2]
    with pytest.raises(ValueError):
        convert_tdata(str(tmp_path / "tdata"), "не тот")


def test_string_session_survives_the_round_trip():
    from services.tdata_converter import _build_string_session
    ss = _build_string_session(5, "91.108.56.130", 443, K2)
    acc = account_from_string_session(ss, 42)
    assert (acc.dc_id, acc.auth_key, acc.user_id) == (5, K2, 42)


@pytest.mark.parametrize("acc,msg", [
    (TdataAccount(9, K1, 1), "дата-центр"),
    (TdataAccount(2, K1[:100], 1), "Ключ"),
    (TdataAccount(2, K1, 0), "id"),
])
def test_bad_input_is_refused_in_russian(acc, msg):
    with pytest.raises(ValueError) as exc:
        build_tdata_files([acc])
    assert msg in str(exc.value)


def test_zip_holds_a_tdata_folder():
    import io
    import zipfile
    names = zipfile.ZipFile(io.BytesIO(tdata_zip([TdataAccount(2, K1, 5)]))).namelist()
    assert set(names) == {"tdata/key_datas", "tdata/D877F783D5D3EF8Cs",
                          "tdata/D877F783D5D3EF8C/maps"}


_REFERENCE = textwrap.dedent("""
    import json, sys
    from opentele.td import TDesktop
    path, pc = sys.argv[1], sys.argv[2]
    td = TDesktop(path, passcode=pc) if pc else TDesktop(path)
    print(json.dumps({"loaded": td.isLoaded(), "n": td.accountsCount,
        "accs": [{"uid": a.UserId, "dc": int(a.MainDcId),
                  "key": bytes(a.authKey.key).hex()} for a in td.accounts]}))
""")


def _reference_python() -> str | None:
    exe = shutil.which("python3.12") or sys.executable
    probe = subprocess.run([exe, "-I", "-c", "import opentele.td, telethon"],
                           capture_output=True, timeout=60)
    return exe if probe.returncode == 0 else None


@pytest.mark.parametrize("passcode", ["", "s3cret"])
def test_reference_reader_opens_the_export(tmp_path, passcode):
    exe = _reference_python()
    if exe is None:
        pytest.skip("opentele с настоящим telethon в окружении не установлен")
    write_tdata(str(tmp_path / "tdata"), [TdataAccount(4, K1, 7012345678)], passcode)
    script = tmp_path / "ref.py"
    script.write_text(_REFERENCE, encoding="utf-8")
    res = subprocess.run([exe, "-I", str(script), str(tmp_path / "tdata"), passcode],
                         capture_output=True, text=True, timeout=120,
                         cwd=str(tmp_path), env={"PATH": os.environ.get("PATH", "")})
    assert res.returncode == 0, res.stderr[-800:]
    got = json.loads(res.stdout.strip().splitlines()[-1])
    assert got["loaded"] is True and got["n"] == 1
    assert got["accs"] == [{"uid": 7012345678, "dc": 4, "key": K1.hex()}]
