"""Импорт строк сессий в мини-аппе принимает настоящие строки Telethon.

Telethon кодирует StringSession «URL-безопасным» base64 (telethon/sessions/
string.py: base64.urlsafe_b64encode) — в строке есть «-» и «_». Проверка формата
ждала обычный base64 [A-Za-z0-9+/=] и отвечала «неизвестный формат» почти на
любую настоящую сессию: в 352 случайных символах хоть один «-» или «_» бывает
с вероятностью ≈ 0,99999. Найдено сквозным сценарием R5 на двойнике Telegram.
"""
from __future__ import annotations

import base64
import ipaddress
import random
import struct

import pytest

from services.session_importer import detect_format, extract_session_string


def _telethon_string(seed: int, *, ipv6: bool = False) -> str:
    rnd = random.Random(seed)
    ip = ipaddress.ip_address("2001:b28:f23d:f001::a" if ipv6 else "149.154.167.51").packed
    raw = struct.pack(f">B{len(ip)}sH256s", 2, ip, 443, bytes(rnd.getrandbits(8) for _ in range(256)))
    return "1" + base64.urlsafe_b64encode(raw).decode("ascii")


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("ipv6", [False, True])
def test_real_telethon_string_session_is_recognised(seed, ipv6):
    s = _telethon_string(seed, ipv6=ipv6)
    assert detect_format(s) == "string_session", s[:40]
    assert extract_session_string("  " + s + "\n", "string_session") == s


def test_urlsafe_alphabet_actually_occurs_in_the_samples():
    # Иначе тест выше ничего не доказывает.
    assert any(("-" in _telethon_string(i)) or ("_" in _telethon_string(i)) for i in range(20))


@pytest.mark.parametrize("junk", [
    "", "hello", "1" + "A" * 50, "1" + "A" * 200 + " space", "1" + "A" * 200 + "é",
    "1" + "A" * 200 + ";DROP", "1" + "A" * 200 + "\n" + "B" * 10,
])
def test_non_session_text_is_still_unknown(junk):
    assert detect_format(junk) == "unknown"
