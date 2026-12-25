"""Предстартовая проверка инвайта говорит «запускать нечем», а не прячет ноль.

Сервер считает `can_launch` с первого дня, и ни один экран его не читал. При
нуле пригодных аккаунтов владелец видел «🛡 Пригодно аккаунтов: 0 из 12» среди
пяти других чисел, нажимал «Запустить» и узнавал о невозможности из отказа.
Ноль в ряду чисел не читается как «нельзя»: читается только вердикт.

Причина называется по тем же счётчикам, что уже приехали (аккаунтов нет / все
под риск-пульсом / битые прокси), а ЗАПУСКУ проверка не мешает — предстартовая
проверка в этом продукте не предохранитель, отказ приходит с сервера, и
блокировать кнопку по ней значило бы завести второе правило рядом с первым.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _fn() -> str:
    src = (ROOT / "mini_app" / "screens" / "invite.js").read_text(encoding="utf-8")
    start = src.index("async function loadInvitePreflight")
    return src[start: src.index("\nasync function ", start + 10)]


def test_the_server_still_decides_whether_a_launch_is_possible():
    api = (ROOT / "services" / "mini_app_invite.py").read_text(encoding="utf-8")
    assert '"can_launch": usable > 0' in api


def test_the_screen_reads_the_verdict_and_prints_it():
    fn = _fn()
    assert "d.can_launch === false" in fn, "вердикт читается строго: undefined — не отказ"
    assert "Запускать нечем" in fn
    assert "var(--red)" in fn


def test_the_verdict_names_what_to_do():
    fn = _fn()
    for why in ("Аккаунтов нет вовсе", "под риск-пульсом", "битые прокси"):
        assert why in fn, why
    # Причина берётся из уже приехавших счётчиков, второго запроса нет.
    assert "a.quarantined" in fn and "a.proxy_broken" in fn and "a.total" in fn


def test_the_verdict_does_not_block_the_launch():
    """Проверка не предохранитель: кнопку она не выключает."""
    fn = _fn()
    assert "disabled" not in fn
    assert not re.search(r"return;\s*//\s*нельзя", fn)


def test_a_healthy_fleet_sees_no_verdict():
    """Пустая строка под полным флотом — иначе вердикт учат не читать."""
    fn = _fn()
    assert "let verdict = ''" in fn
    assert fn.index("let verdict = ''") < fn.index("d.can_launch === false")
