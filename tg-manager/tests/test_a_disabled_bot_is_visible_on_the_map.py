"""Карта сети: выключенный бот выглядел рабочим.

РАЗРЫВ. Список ботов на карте строится из `/api/miniapp/topology/links`, а в
ЕГО ответе поля «включён» нет вовсе (SELECT берёт bot_id, username,
first_name и число подписчиков). Поэтому бот с `is_active=false` рисовался
ровно как рабочий: имя, значок, число подписчиков. Выключенный бот не
отдаёт ошибку — он молчит, и заметить это владелец мог только по пустым
итогам рассылки, которую по нему запустил.

Поле есть РОВНО в одном месте продукта: `/api/miniapp/topology/nodes`
(`"active": b['is_active']`), и эту ручку не звал никто. У аккаунтов значок
«выключен» на той же карте стоял с самого начала — то есть расхождение было
не в замысле, а в том, что половину данных забыли спросить.

Честность важнее полноты: узлы приходят вторым рейсом и капнуты пятьюдесятью
ботами, а их сбой — это «про выключенность не знаем», а не «всё работает».
Значок ставится только по явному `false`; сбой запроса узлов карту не роняет.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "mini_app" / "screens" / "infra.js").read_text(encoding="utf-8")
PARSER = (ROOT / "services" / "mini_app_parser.py").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", SRC)
    assert m, f"функция {name} не найдена"
    return m.group(0)


def _node(js: str):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_BOTS = [
    {"bot_id": 11, "label": "@live_bot", "subscribers": 120},
    {"bot_id": 22, "label": "@off_bot", "subscribers": 7},
    {"bot_id": 33, "label": "@unknown_bot", "subscribers": 3},
]


def _render(bot_active: dict) -> str:
    js = (
        "let TOPO = {bots: " + json.dumps(_BOTS) + ", accounts: [], q: '',"
        " view: 'bots', open: {}, botActive: " + json.dumps(bot_active) + "};\n"
        "let out = '';\n"
        "const esc = s => String(s === null || s === undefined ? '' : s);\n"
        "const num = n => String(n);\n"
        "const plural = (n, a, b, c) => a;\n"
        "const empty = () => '[empty]';\n"
        "const txt = (id, h) => { out = h; };\n"
        "const _chName = c => '';\n"
        + _fn("_topoRender")
        + "_topoRender();\nconsole.log(JSON.stringify(out));"
    )
    return _node(js)


def test_the_only_route_that_knows_is_asked():
    body = _fn("openTopology")
    assert "/api/miniapp/topology/nodes" in body, (
        "узлы не запрашиваются — «включён» взять больше негде")
    assert "'nodes'" in body or '"nodes"' in body


def test_a_disabled_bot_is_marked_and_says_what_it_costs():
    out = _render({"22": False})
    off = out[out.index("@off_bot"):]
    assert "выключен" in off[:200], off[:300]
    assert "не идут" in off[:400], "значок есть, а чем это обходится — не сказано"
    live = out[out.index("@live_bot"):out.index("@off_bot")]
    assert "выключен" not in live, "рабочий бот помечен выключенным"


def test_an_unknown_bot_is_not_called_disabled():
    """Узлы капнуты 50 ботами: «нет записи» значит «не знаем», а не «выключен»."""
    out = _render({"22": False})
    unknown = out[out.index("@unknown_bot"):]
    assert "выключен" not in unknown, unknown[:300]


def test_a_failed_nodes_request_does_not_break_the_map():
    body = _fn("openTopology")
    assert ".catch(() => null)" in body, (
        "сбой узлов уронил бы всю карту вместе со связями")
    # И ни один бот тогда не помечен: пустой botActive — это «не знаем».
    assert _render({}).count("выключен") == 0


def test_the_insight_counts_only_bots_known_to_be_off():
    js = (
        "let TOPO = {bots: " + json.dumps(_BOTS) + ", accounts: ["
        "{acc_id: 1, label: 'acc', channels: [], is_active: true}],"
        " orphans: 0, channelLinks: 0, botActive: {\"22\": false}};\n"
        "let out = '';\n"
        "const esc = s => String(s === null || s === undefined ? '' : s);\n"
        "const num = n => String(n);\n"
        "const plural = (n, a, b, c) => a;\n"
        "const txt = (id, h) => { out = h; };\n"
        + _fn("_topoInsights")
        + "_topoInsights();\nconsole.log(JSON.stringify(out));"
    )
    out = _node(js)
    assert "Выключенные боты" in out, out
    assert ">1 " in out or "1 бот" in out, out


def test_the_links_route_still_has_no_such_field():
    """Если поле появится в /links, второй рейс перестанет быть нужен."""
    body = PARSER[PARSER.index("async def topology_links"):]
    body = body[:body.index("async def organism_pulse")]
    assert "b.is_active" not in body, (
        "у /links появилось поле «включён» — читайте его оттуда и уберите "
        "второй запрос узлов")
