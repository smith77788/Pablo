"""Причину молчания бота владелец читает по-русски, а секреты из неё вырезаны.

Telegram называет причину последней неудачной доставки своими словами и только
по-английски: «Connection timed out», «Wrong response from the webhook: 502 Bad
Gateway», «SSL error …». Это единственная строка на экране доставки, ради
которой на него и заходят, — и именно она была нечитаемой для владельца, по
условию не читающего по-английски.

Перевод ставится НАД исходной строкой, а не вместо неё: причин у Telegram
немного, но список заведомо неполный, и незнакомую причину надо показать как
есть, а не подменить общими словами — иначе теряется единственная зацепка.

Отдельно закреплено то, что было в файле до перевода и не имело ни одного
теста: из текста ошибки вырезается адрес вебхука (в нём бывает секрет) и токен
бота. Показать их на экране — значит выдать доступ к боту любому, кто заглянет
через плечо или получит скриншот.
"""
from __future__ import annotations

import json
import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "mini_app", "bot_delivery.js")


def _piece(head: str, tail: str = "\n}") -> str:
    src = open(SRC, encoding="utf-8").read()
    i = src.index(head)
    return src[i:src.index(tail, i) + len(tail)]


def _run(expr_per_input: str, inputs: list[str]) -> list[str]:
    js = (
        _piece("const WEBHOOK_WHY = [", "\n];")
        + "\n" + _piece("function explainError(value) {")
        + "\n" + _piece("function safeError(value) {")
        + "\nconst inputs = " + json.dumps(inputs) + ";"
        + f"\nprocess.stdout.write(JSON.stringify(inputs.map(v => {expr_per_input})));"
    )
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


KNOWN = [
    "Connection timed out",
    "Read timeout expired",
    "Connection refused",
    "Wrong response from the webhook: 502 Bad Gateway",
    "Wrong response from the webhook: 500 Internal Server Error",
    "SSL error {error:0A000102:SSL routines::unsupported protocol}",
    "Failed to resolve host: no address associated with hostname",
    "Too many requests: retry after 12",
    "Unauthorized",
]


def test_every_usual_reason_is_explained_in_russian():
    said = _run("explainError(v)", KNOWN)
    for raw, ru in zip(KNOWN, said):
        assert ru, f"причина «{raw}» осталась без объяснения по-русски"
        assert any("а" <= ch.lower() <= "я" for ch in ru), (
            f"объяснение причины «{raw}» не по-русски: {ru}")


def test_the_code_and_the_delay_are_carried_into_the_explanation():
    """Число из причины обязано попасть в объяснение, иначе оно бесполезно."""
    said = _run("explainError(v)", [
        "Wrong response from the webhook: 502 Bad Gateway",
        "Too many requests: retry after 12",
    ])
    assert "502" in said[0], f"код ответа приёмника потерялся: {said[0]}"
    assert "12" in said[1], f"срок повтора потерялся: {said[1]}"


def test_an_unknown_reason_is_not_replaced_by_general_words():
    said = _run("explainError(v)", [
        "Webhook was deleted by the user",
        "Totally new reason nobody has seen",
    ])
    assert said == ["", ""], (
        "незнакомая причина подменяется объяснением — владелец получит слова "
        f"не о своей беде: {said}")


def test_the_address_and_the_token_never_reach_the_screen():
    shown = _run("safeError(v)", [
        "Wrong response from the webhook: https://xn--e1afmkfd.xn--p1ai/hook/s3cr3t-path 502",
        "Unauthorized for 123456789:AAFakeTokenValue-abcdefghijklmno",
    ])
    assert "https://" not in shown[0] and "s3cr3t-path" not in shown[0], (
        f"адрес вебхука остался в тексте ошибки: {shown[0]}")
    assert "AAFakeTokenValue" not in shown[1], (
        f"токен бота остался в тексте ошибки: {shown[1]}")
    assert "[адрес скрыт]" in shown[0] and "[токен скрыт]" in shown[1], (
        "вырезанное место ничем не отмечено: владелец не поймёт, что строка "
        "неполная")


def _host(pairs: list[list[str]]) -> list[str]:
    """`typedHost` на парах «что ввели, что отдал URL.host»."""
    js = (_piece("function typedHost(raw, host) {")
          + "\nconst pairs = " + json.dumps(pairs) + ";"
          + "\nprocess.stdout.write(JSON.stringify("
            "pairs.map(p => typedHost(p[0], p[1]))));")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_owner_reads_his_own_domain_and_not_its_punycode():
    """«Приёмник: xn--e1afmkfd.xn--p1ai» — это не адрес, это шифр.

    Строку «Приёмник» на экране доставки читают ровно затем, чтобы убедиться,
    что обновления уходят туда, куда задумано. `URL.host` отдаёт домен в
    punycode, и владелец, вписавший «пример.рф», своего сервера в этой строке
    не узнаёт. Живой случай нашёл обход мини-аппа: экран вебхука показывал
    `xn--e1afmkfd.xn--p1ai` при адресе `https://пример.рф/telegram/вебхук`.

    Разбирать punycode в браузере нечем, поэтому юникодное написание берётся
    из самого адреса — оттуда, где владелец его и ввёл. Латинский домен так
    остаётся нормализованным: его отдаёт `URL.host`, и подменять его сырой
    строкой (с большими буквами, с хвостом) незачем.
    """
    said = _host([
        ["https://пример.рф/telegram/вебхук", "xn--e1afmkfd.xn--p1ai"],
        ["https://пример.рф:8443/hook", "xn--e1afmkfd.xn--p1ai:8443"],
        ["https://example.com/hook", "example.com"],
        ["https://EXAMPLE.com/hook", "example.com"],
    ])
    assert said == ["пример.рф", "пример.рф:8443", "example.com", "example.com"], said


def test_the_login_and_a_fake_domain_never_pass_for_the_receiver():
    """Юникод в логине настоящим доменом не делает.

    В authority логин и пароль стоят ДО «@», и в них бывает секрет: на экран
    они не идут никогда. Из того же устройства следует и защита от подмены —
    `https://пример.рф@evil.com/` отдаёт «evil.com», то есть тот самый хост,
    куда запрос и уйдёт.

    Невидимые знаки и переключатели направления письма отбрасываются вместе со
    всем юникодным написанием: ими домен маскируют под чужой, а пользы от них
    на этом экране нет.
    """
    said = _host([
        ["https://логин:пароль@пример.рф/hook", "xn--e1afmkfd.xn--p1ai"],
        ["https://пример.рф@evil.com/hook", "evil.com"],
        ["https://при\u202eмер.рф/hook", "xn--ascii-form"],
        ["https://при мер.рф/hook", "xn--ascii-form"],
    ])
    assert said == ["пример.рф", "evil.com", "xn--ascii-form", "xn--ascii-form"], said
