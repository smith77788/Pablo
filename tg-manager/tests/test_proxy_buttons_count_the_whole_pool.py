"""Числа на кнопках пула прокси считаются по ВСЕМУ парку, а не по странице.

Экран пула печатал «🛟 Failover (резерв: N)» и «🚚 Переселить с мёртвых (N)»,
а считал эти числа тремя `items.filter(...)` по ЗАГРУЖЕННОЙ странице. Ручка
отдаёт максимум 1000 прокси, значит у владельца с парком больше потолка числа
на кнопках были меньше правды. Хуже числа — видимость: кнопка переселения
показывается условием `deadCount && liveCount`, то есть при мёртвых прокси за
потолком страницы её могло не быть ВОВСЕ, и о простаивающих аккаунтах владелец
не узнавал.

Сервер при этом уже считал всё правильно: `counts` в ответе — отдельный
запрос-агрегат по всему парку, рядом с которым стоит комментарий «иначе плитки
на экране пула утверждали бы то, чего не проверяли». Плитки его читали,
кнопки — нет.

Отдельно проверяется откат: если агрегат недоступен (лаг миграции, сервер
тогда отдаёт только total), экран обязан считать по странице, а не печатать
пустое место.
"""
from __future__ import annotations

import json
import re
import subprocess

from tests.miniapp_source import miniapp_html

HTML = miniapp_html()


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"функция {name} не найдена"
    i = HTML.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[i:j + 1]
    raise AssertionError(name)


BODY = _fn("loadProxies")


def test_the_server_counts_the_whole_pool():
    from tests.miniapp_source import api_function

    h = api_function("proxies")
    assert "FILTER (WHERE COALESCE(is_backup, FALSE)) AS backup" in h, (
        "сервер больше не считает резервные по всему парку")
    assert "FILTER (WHERE is_alive IS FALSE) AS dead" in h, (
        "сервер больше не считает мёртвые по всему парку")
    assert '"counts": counts' in h, "агрегат не доходит до экрана"


def test_the_buttons_read_the_aggregate():
    assert "d.counts" in BODY, "кнопки не читают агрегат по парку"
    for name in ("backupCount", "deadCount", "liveCount"):
        m = re.search(rf"const {name} = (.+?);", BODY, re.S)
        assert m, name
        assert "_pc." in m.group(1), (
            f"{name} считается по странице, а не по парку: {m.group(1)[:80]}")


def test_the_page_is_still_the_fallback():
    """Агрегат мог не прийти — тогда страница честнее пустоты."""
    for name in ("backupCount", "deadCount", "liveCount"):
        m = re.search(rf"const {name} = (.+?);", BODY, re.S)
        assert "items.filter" in m.group(1), (
            f"{name} без отката на страницу: при лаге миграции кнопка соврёт нулём")


def test_the_numbers_on_a_stand():
    """Стенд: тот же код на заведомых числах — парк больше страницы.

    Страница отдала 2 прокси (оба живые, ни одного резервного), а парк — 1500,
    из них 40 мёртвых и 10 резервных. Кнопки обязаны назвать парк.
    """
    i = BODY.index("const _pc =")
    j = BODY.index("const failoverBar")
    code = BODY[i:j]
    stand = """
      function calc(d, items) {
      __CODE__
      return [backupCount, deadCount, liveCount];
      }
      const whole = calc(__WHOLE__, __ITEMS__);
      const noAgg = calc(__NOAGG__, __ITEMS__);
      console.log(JSON.stringify([whole, noAgg]));
    """.replace("__CODE__", code).replace(
        "__WHOLE__", json.dumps({"counts": {"total": 1500, "alive": 1450,
                                            "dead": 40, "backup": 10}})
    ).replace("__NOAGG__", json.dumps({"counts": {"total": 1500}})
    ).replace("__ITEMS__", json.dumps([{"is_alive": True, "is_backup": False},
                                       {"is_alive": True, "is_backup": False}]))
    out = subprocess.run(["node", "-e", stand], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    whole, no_agg = json.loads(out.stdout)
    assert whole == [10, 40, 1450], f"кнопки назвали не парк: {whole}"
    assert no_agg == [0, 0, 2], f"откат на страницу сломан: {no_agg}"
