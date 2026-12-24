"""Проверка данных клиента для заказа: телефон, адрес и обещание позвать человека.

Раньше заказ принимал любой «номер» из 10–15 цифр и любой адрес, который
модель вписала в служебный блок, а фраза «передам менеджеру» в ответе ничего
не делала. Здесь простые проверки без ИИ: сомнительное не принимаем, а
переспрашиваем, и обещание передать человеку становится настоящей передачей.
"""
from __future__ import annotations

import re
from typing import Optional

_PHONE_RE = re.compile(r"(?:\+?\d[\d\-\s()]{7,}\d)")
_ADDR_WORD = re.compile(r"[a-zа-яё]{2,}", re.I)
# Шуточные и заглушки: «ул. Пушкина, дом Колотушкина», «тест», «123».
_FAKE_ADDR = re.compile(r"колотушкин|\bтест\w*\b|\btest\b|\bфывa?\b|\bqwerty\b|\basdf\b", re.I)
_PROMISE = re.compile(
    r"\b(передам|передаю|переведу|перевожу|подключу|подключаю|соединю|соединяю|позову|зову)\b"
    r"[^.!?\n]{0,40}\b(менеджер\w*|специалист\w*|оператор\w*|коллег\w*|человек\w*|администратор\w*)",
    re.I)
# «Оператор уже спешит к вам», «менеджер сейчас ответит» — то же обещание другими
# словами (живая проверка 24.12.2026: клиенту так написали, а не позвали никого).
_COMING = re.compile(
    r"\b(менеджер\w*|специалист\w*|оператор\w*|коллег\w*|администратор\w*)\b"
    r"[^.!?\n]{0,25}\b(спешит|идёт|идет|бежит|подключ\w*|скоро ответ\w*|сейчас ответ\w*|"
    r"сейчас напишет|скоро напишет)",
    re.I)
_NUMBERISH = re.compile(r"^\+?[\d\s\-()]+$")


def _sequence(d: str) -> bool:
    """Подряд идущие цифры («1234567890», «9876543210»). ЧИСТАЯ."""
    steps = {(int(b) - int(a)) % 10 for a, b in zip(d, d[1:])}
    return steps in ({1}, {9})


def plausible_phone(raw: str) -> Optional[str]:
    """Номер как его написал клиент, если он похож на настоящий, иначе None. ЧИСТАЯ.

    10–15 цифр; не одна цифра подряд и не «123456789…»; номера стран с
    известной длиной (Россия и Казахстан на 7 или 8 — 11 цифр, Украина 380 и
    Беларусь 375 — 12) должны быть этой длины."""
    s = (raw or "").strip()
    if s.count("+") > 1 or (s.count("(") != s.count(")")):
        return None
    d = re.sub(r"\D", "", s)
    if not 10 <= len(d) <= 15 or len(set(d)) <= 2 or _sequence(d):
        return None
    if d[:3] in ("380", "375") and len(d) != 12:
        return None
    if d[0] in "78" and d[:3] not in ("380", "375") and len(d) not in (10, 11):
        return None
    if len(d) == 11 and d[0] in "78" and d[1] == "0":
        return None
    return s


def find_phone(text: str) -> tuple[Optional[str], bool]:
    """(номер, был_ли_похожий_на_номер_мусор). ЧИСТАЯ."""
    seen_bad = False
    for m in _PHONE_RE.finditer(text or ""):
        cand = m.group(0).strip()
        ok = plausible_phone(cand)
        if ok:
            return ok, False
        if len(re.sub(r"\D", "", cand)) >= 7:
            seen_bad = True
    return None, seen_bad


def plausible_address(text: str) -> bool:
    """Адрес, по которому можно везти: есть слово и номер дома, без заглушек. ЧИСТАЯ."""
    t = (text or "").strip()
    if not 6 <= len(t) <= 200 or _FAKE_ADDR.search(t):
        return False
    if _PICKUP.search(t):
        return True
    return bool(re.search(r"\d", t)) and len(_ADDR_WORD.findall(t)) >= 1


_PICKUP = re.compile(r"самовывоз|заберу|сам заберу|pickup", re.I)

BAD_PHONE_NOTE = ("Похоже, в номере опечатка. Пришлите, пожалуйста, телефон полностью, "
                  "например +7 900 123-45-67.")
BAD_ADDRESS_NOTE = "Уточните, пожалуйста, адрес полностью: город, улица и номер дома."


def promises_handoff(reply: str) -> bool:
    """Ответ обещает передать клиента человеку («передам менеджеру»). ЧИСТАЯ."""
    return bool(_PROMISE.search(reply or "") or _COMING.search(reply or ""))


def looks_like_number(text: str) -> bool:
    """Сообщение — одни цифры (и знаки номера), от трёх цифр: «911», «12345». ЧИСТАЯ."""
    t = (text or "").strip()
    return bool(_NUMBERISH.match(t)) and len(re.sub(r"\D", "", t)) >= 3
