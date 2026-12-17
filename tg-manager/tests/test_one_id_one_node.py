"""Один id — один узел: `getElementById` отдаёт ПЕРВЫЙ подходящий.

Экраны мини-аппа все лежат в документе сразу, а окно открывается поверх экрана,
не убирая его. Значит два узла с одним id встречаются легко, и тогда экран,
нарисовавший свой узел вторым, пишет в ЧУЖОЙ: сообщение об ошибке уходит в
скрытый экран, гаснет не та кнопка, очищается не то поле. Ни разметка, ни
синтаксис этого не показывают.

Живые столкновения на 17.12.2026: `plErr` у планировщика и у библиотеки
заготовок, `csErr` у настроек канала и у окна отложенных публикаций. Оба
переименованы.

Здесь правило простое и без исключений: id, написанный в одном модуле экрана,
в другом модуле не пишется. Повтор внутри ОДНОГО модуля правилом не запрещён —
это обычно тот же узел, нарисованный заново (`accQrStartBtn` в
`account_login.js` перерисовывает кнопку, объявленную в разметке) — его ловит
обход, прямо в живом документе: deploy/scripts/render_miniapp.mjs, DOUBLE_IDS.
"""
from __future__ import annotations

import collections
import pathlib
import re

MINI = pathlib.Path(__file__).resolve().parent.parent / "mini_app"
SWEEP = MINI.parent / "deploy" / "scripts" / "render_miniapp.mjs"
# `id="x"` и `id=\"x\"` — второй вид встречается в строковых шаблонах.
_ID = re.compile(r"""id=\\?["']([A-Za-z][\w:.-]*)\\?["']""")


def _modules() -> dict[str, pathlib.Path]:
    out = {p.name: p for p in sorted((MINI / "screens").glob("*.js"))}
    out["bot_delivery.js"] = MINI / "bot_delivery.js"
    return out


def _by_id() -> dict[str, set[str]]:
    where: dict[str, set[str]] = collections.defaultdict(set)
    for name, path in _modules().items():
        for m in _ID.finditer(path.read_text(encoding="utf-8")):
            where[m.group(1)].add(name)
    return where


def test_the_check_sees_the_ids_at_all():
    """Пустая мерка не даёт находок, и это неотличимо от «проверено и чисто»."""
    where = _by_id()
    assert len(where) >= 400, len(where)
    assert len(_modules()) >= 100, sorted(_modules())
    assert "prlErr" in where and "cschErr" in where, (
        "переименованные id пропали — мерка смотрит не туда")


def test_no_id_is_written_by_two_different_screens():
    shared = {k: sorted(v) for k, v in _by_id().items() if len(v) > 1}
    assert not shared, (
        "один id пишут разные экраны — `getElementById` отдаст чужой узел:\n"
        + "\n".join(f"  {k}: {', '.join(v)}" for k, v in sorted(shared.items())))


def test_the_run_looks_for_two_nodes_with_one_id_in_the_live_document():
    """Статическое правило не покрывает повтор внутри одного модуля, поэтому
    обход меряет то же самое в настоящем документе — и обязан проверять себя.

    Мерка стоит ДВАЖДЫ: при каждом открытом окне (окно лежит поверх экрана, и
    узлы встречаются именно там) и в конце обхода, когда нарисованы все экраны.
    """
    src = SWEEP.read_text(encoding="utf-8")
    assert "function DOUBLE_IDS() {" in src, "мерка двойных id пропала"
    assert "ДВА УЗЛА С ОДНИМ id" in src, "находка больше не называется"
    assert "МЕРКА ДВОЙНЫХ ID СЛЕПА" in src, (
        "«двойных id нет» снова ничего не означает")
    assert "zavedomoDvojnojId7" in src and "zavedomoOdinokijId7" in src, (
        "самопроверка проверяет одно направление: мерка, находящая ВСЁ, тоже "
        "выглядела бы рабочей")
    assert src.count("DOUBLE_IDS.toString()") >= 3, (
        "замер только в одном месте: при открытом окне и в конце обхода — "
        "это разные состояния документа")
