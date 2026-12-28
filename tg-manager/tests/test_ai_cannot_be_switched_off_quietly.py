"""ИИ нельзя выключить молча.

РАЗРЫВ (27.12.2026). Серия правок о личных данных за день перевела вызовы
модели в сводке CRM, боте-продавце, контроле качества продаж, выборе ответа и
памяти о людях на `local_only=True` — а локальной модели нет, и такой вызов
сразу возвращает отказ. Три вызова (прогрев чатов, «глаза» продавца, импорт
прайса по фото) убрали совсем. Ни одна дверь не пропала, поэтому геном
(deploy/scripts/functional_genome.py) ничего не заметил, хотя функции перестали
работать.

Теперь геном записывает каждый вызов ai_gateway (chat, complete,
describe_image) и жив ли он. Живой вызов, ставший мёртвым или исчезнувший, —
потеря, как пропавшая плитка; принять её можно только пометкой retired с
причиной и разрешением. На истории 27.12 сторож называет ровно эти 13 мест.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_ai", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_ai"] = fg
_spec.loader.exec_module(fg)


def _tree(tmp: pathlib.Path, body: str) -> pathlib.Path:
    (tmp / "services").mkdir(parents=True, exist_ok=True)
    (tmp / "bot").mkdir(exist_ok=True)
    (tmp / "services" / "summary.py").write_text(body, encoding="utf-8")
    return tmp


def _genome(root: pathlib.Path) -> dict:
    return {"features": {k: {"kind": "ai_call", "title": k, **v}
                         for k, v in fg._ai_calls(root).items()}}


ALIVE = """
from services import ai_gateway
async def summarize(msgs):
    return await ai_gateway.chat(msgs, task=ai_gateway.TASK_CUSTOMER)
"""
LOCAL_ONLY = ALIVE.replace("TASK_CUSTOMER)", "TASK_CUSTOMER, local_only=True)")
GATED = """
from services import ai_gateway
async def summarize(msgs):
    local = ai_gateway.local_model_available()
    if local:
        return await ai_gateway.chat(msgs, task=ai_gateway.TASK_CUSTOMER)
    return None
"""


def test_a_live_call_is_recorded_alive(tmp_path):
    g = _genome(_tree(tmp_path, ALIVE))
    assert g["features"]["ai:services/summary.py:summarize"]["dead"] is False


def test_local_only_and_a_local_model_gate_are_both_caught(tmp_path):
    before = _genome(_tree(tmp_path / "a", ALIVE))
    for body, why in ((LOCAL_ONLY, "local_only"), (GATED, "local_model_available")):
        after = _genome(_tree(tmp_path / why, body))
        lost = fg.diff(before, after, {})["lost"]
        assert len(lost) == 1 and "ИИ здесь больше не отвечает" in lost[0] and why in lost[0], lost


def test_a_removed_call_is_a_loss_and_turning_ai_back_on_is_not(tmp_path):
    alive = _genome(_tree(tmp_path / "a", ALIVE))
    gone = _genome(_tree(tmp_path / "b", "async def summarize(msgs):\n    return None\n"))
    assert fg.diff(alive, gone, {})["lost"], "вызов убрали — потеря"
    dead = _genome(_tree(tmp_path / "c", LOCAL_ONLY))
    assert fg.diff(dead, alive, {})["lost"] == [], "включить ИИ обратно — не потеря"


def test_the_genome_knows_where_ai_is_off_today():
    rec = fg.load()["features"]
    calls = {k: v for k, v in rec.items() if v["kind"] == "ai_call"}
    assert len(calls) >= 40
    assert calls["ai:services/crm_next_step.py:_suggest"]["dead"] in (True, False)
    assert all("dead" in v and "call" in v for v in calls.values())
