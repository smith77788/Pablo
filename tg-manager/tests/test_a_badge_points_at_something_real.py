"""Красная цифра на вкладке называет причину, ведёт к ней и гаснет.

РАЗРЫВ (жалоба владельца 25.11.2026). На вкладке «Разделы» висел красный «1»,
а внутри раздела не было НИЧЕГО, что этому «1» соответствовало бы: значок
считал операции в работе (pending+running), и об этом на экране не говорило
ни слова. То же на «Аккаунтах» («3») и «Сообщениях». Значок без видимого
источника читается не как подсказка, а как поломка.

Второе: значки «не пропадают». Лента уведомлений отмечала прочитанное и
гасила колокольчик, но НЕ значок вкладки — он берёт число отдельной ручкой
раз в минуту, поэтому ещё до минуты после «Прочитать всё» на «Итогах» висела
единица.

Третье и самое тонкое: значок обязан вести к ТЕМ ЖЕ строкам, которые его
дали. У аккаунтов условие значка (бан, спамблок, слетевшая сессия, мёртвый
прокси) не совпадало ни с одним срезом списка, у операций — ни с «Работают»,
ни с «Ожидают» по отдельности. Поэтому условие теперь ОДНО на счёт и на срез
(`mini_app_badges.ACCOUNTS_ATTENTION_SQL`, `status=active` у операций): иначе
значок обещает три, а список показывает два — та же ложь, только тише.
"""
from __future__ import annotations

import pathlib
import re

from tests.miniapp_source import api_function, js_function

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
TABS = (ROOT / "mini_app" / "screens" / "tab_badges.js").read_text(encoding="utf-8")
FEED = (ROOT / "mini_app" / "screens" / "notifications_feed.js").read_text(encoding="utf-8")
BADGES = (ROOT / "services" / "mini_app_badges.py").read_text(encoding="utf-8")
ACCOUNTS = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
OPS = (ROOT / "services" / "mini_app_operations.py").read_text(encoding="utf-8")


def test_every_badge_has_a_place_to_explain_itself():
    for slot in ("badgeSrc-more", "badgeSrc-accounts", "badgeSrc-broadcasts"):
        assert f'id="{slot}"' in HTML, f"нет места для объяснения значка: {slot}"


def test_the_explanation_names_the_reason_and_leads_to_it():
    for key in ("operations", "accounts", "broadcasts"):
        m = re.search(key + r":\s*\{([\s\S]{0,600}?)\n  \}", TABS)
        assert m, f"значок {key} не описан"
        block = m.group(1)
        for field in ("slot:", "text:", "hint:", "cta:", "fn:"):
            assert field in block, f"у значка {key} нет поля {field}"
        fn = re.search(r"fn:\s*'(\w+)\(", block).group(1)
        assert re.search(r"function\s+" + fn + r"\s*\(", TABS), (
            f"кнопка значка {key} ведёт в несуществующую функцию {fn}")


def test_zero_shows_nothing_at_all():
    """Ноль — это «нечего показать», а не строка «0 требуют внимания»."""
    assert re.search(r"if \(!num\) \{ box\.innerHTML = ''; return; \}", TABS), (
        "полоса-источник рисуется и при нуле — это шум, который учат не читать")


def test_reading_the_feed_clears_the_tab_badge_at_once():
    # Тело функции берём по БАЛАНСУ СКОБОК (`js_function`), а не окном в 900
    # знаков: `nfRead` подросла, окно перестало доставать до закрывающей
    # скобки, и регулярка не нашла функцию ВООБЩЕ — сторож покраснел на живом
    # и правильном коде. Измеритель, который перестаёт видеть заведомо живой
    # пример, сломан сам.
    for fn in ("nfReadAll", "nfRead"):
        body = js_function(fn)
        assert body, fn
        assert "refreshTabBadges(true)" in body, (
            f"{fn} гасит колокольчик, но не значок вкладки: он обновится только "
            f"следующим опросом, и владелец видит «значки не пропадают»")


def test_the_accounts_badge_and_its_slice_share_one_condition():
    assert "ACCOUNTS_ATTENTION_SQL" in BADGES, "условие значка не вынесено в дверь"
    assert "from services.mini_app_badges import ACCOUNTS_ATTENTION_SQL" in ACCOUNTS, (
        "срез списка аккаунтов переписывает условие значка рядом — значок и "
        "список разойдутся")
    assert 'flt == "attention"' in ACCOUNTS, "нет среза, который открывает значок"


def test_the_operations_badge_leads_to_the_same_rows_it_counted():
    assert "status IN ('pending','running')" in BADGES or "('pending','running')" in BADGES
    assert 'status_filter == "active"' in OPS, (
        "у операций нет среза «в работе» — значок вёл бы в «Работают» или "
        "«Ожидают», то есть мог открыть пустой список")
    # Условие среза СОБИРАЕТСЯ (`_status` + `AND oq.{_status}`), поэтому
    # склеенной строки в исходнике нет и быть не может: сторож, который ищет
    # её литералом, краснеет на живом и правильном коде. Проверяем ОБЕ
    # половины — саму пару статусов и то, что она попадает в WHERE с
    # префиксом таблицы.
    ops = api_function("operations")
    assert re.search(r"""_status = ["']status IN \('pending','running'\)["']""", ops), (
        "срез «в работе» перестал считать ровно pending+running — значок и "
        "список разойдутся")
    # 14.12.2026, слияние с канонной веткой: условие теперь собирается ДВУМЯ
    # именами — `_status` для счёта и `_status_where` с префиксом таблицы для
    # WHERE, — а прежняя склейка из одного имени исчезла. Сторож, искавший её
    # дословно, снова покраснел бы на живом коде. Проверяем ту же суть: у
    # условия WHERE есть префикс алиаса `oq.`, и он тот же самый.
    assert '_status_where = "AND oq.status IN (\'pending\',\'running\')"' in ops, (
        "условие среза не попадает в WHERE с префиксом oq. — срез откроет всё "
        "подряд")
    assert "opsGo('active')" in TABS, "полоса ведёт не на тот срез"
    assert "active:'в работе'" in HTML, (
        "срез без русской подписи объяснит пустой список сырым ключом «active»")
