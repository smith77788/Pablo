"""ТЗ 05, Replay: «compare with previous run».

Итог завершённой операции («Что получилось?») говорит, как прошёл прошлый
прогон той же работы и что изменилось: доля выполненного, ошибки,
длительность. Прошлый прогон — предок по повтору или копии, иначе прошлая
операция того же типа и названия этого же владельца. Сравнение — строки
итога с сервера, мини-апп не растёт.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import op_screen

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def _op(done, failed, total, mins):
    return {"lifecycle": "done" if not failed else "partial", "total_items": total,
            "targets": {"total": total, "states": [{"key": "done", "n": done},
                                                   {"key": "failed", "n": failed}]},
            "started_at": T0.isoformat(),
            "finished_at": (T0 + timedelta(minutes=mins)).isoformat()}


def _prev(done, err, total, mins):
    return {"id": 77, "total_items": total, "done_items": done, "err_cnt": err,
            "created_at": T0 - timedelta(days=1), "started_at": T0 - timedelta(days=1),
            "finished_at": T0 - timedelta(days=1) + timedelta(minutes=mins)}


def test_outcome_names_the_previous_run_and_what_changed():
    lines = op_screen.extras(_op(95, 5, 100, 20), {}, prev=_prev(80, 20, 100, 40))["outcome"]["lines"]
    text = " ".join(lines)
    assert "Прошлый прогон — операция №77" in text
    assert "выполнено 80 из 100, ошибок 20" in text
    assert "доля выполненного выше на 15 п.п." in text
    assert "ошибок меньше на 15" in text
    assert "шло 20 мин против 40 мин" in text


def test_worse_run_is_said_plainly():
    text = " ".join(op_screen.compare_prev(_op(50, 50, 100, 30), _prev(90, 10, 100, 30)))
    assert "ниже на 40 п.п." in text and "ошибок больше на 40" in text
    assert "шло" not in text  # длительность та же — о ней не говорим


def test_same_result_says_so():
    assert op_screen.compare_prev(_op(10, 0, 10, 5), _prev(10, 0, 10, 5))[-1] == \
        "Сейчас: так же, как в прошлый раз."


def test_no_previous_run_adds_nothing():
    base = op_screen.extras(_op(10, 0, 10, 5), {})["outcome"]["lines"]
    assert not any("Прошлый прогон" in l for l in base)
    assert op_screen.compare_prev(_op(10, 0, 10, 5), None) == []


def test_running_operation_has_no_outcome_to_compare():
    d = _op(1, 0, 10, 5)
    d["lifecycle"] = "running"
    assert op_screen.extras(d, {}, prev=_prev(10, 0, 10, 5))["outcome"] is None


def test_status_handler_finds_the_previous_run_in_the_owners_scope():
    src = (ROOT / "services" / "mini_app_operations.py").read_text(encoding="utf-8")
    body = src[src.index("async def _prev_run("):src.index("async def _dm_campaign_for_op(")]
    assert "q.owner_id=$1" in body and "q.id<>$2" in body and "q.op_type=$3" in body
    assert "finished_at IS NOT NULL" in body and "q.created_at < $4" in body
    for link in ("retry_of_op", "cloned_from_op"):
        assert link in body
    assert "prev=await _prev_run(uid, op_id, d, _psc)" in src
